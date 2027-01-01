"""The bubblewrap sandbox for everything that handles untrusted input: the repos' setup and
test commands (they run code Claude wrote from ticket text) and Claude itself.

Built as an allowlist. Inside, a process sees:
- the system read-only (/usr, /etc, ...), with a private /tmp, /dev and /proc, and an empty
  /run, which hides the D-Bus/systemd user sockets, the docker socket and SSH agents; the machine's
  logs, mail, backups, other drives and other users' homes are empty too (HIDDEN)
- an empty home directory, with only the configured toolchains (read-only) and package
  caches (writable, one set per project) mounted back
- its own run's folders, writable; each clone's git dir read-only, at its own path and at the
  clone's .git (ShadowDev never trusts a .git in a work tree, so this is for tools only)
- none of ShadowDev's files: not the token database, its key or other runs' code
- an allowlisted environment, so no secrets
- a memory and process cap, when systemd can give one (see limits_prefix), and tmpfs sizes
The internet stays available (npm, uv). `pasta` (the passt package) gives the sandbox a network of its own: what
listens on this machine (a dev database, an admin page, ShadowDev itself) and its Docker containers can't be
reached, but for the ports in SANDBOX_HOST_PORTS. Without it the server doesn't start (see probe).
"""
import functools
import ipaddress
import json
import logging
import os
import re
import shutil
import signal
import subprocess
from contextlib import suppress
from pathlib import Path

from ..config import ALL_PORTS, ENV_FILE, Config
from . import gitops

log = logging.getLogger("shadowdev")

# Read by tools; never secrets. Everything else in the environment stays outside.
ENV_ALLOW = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TERM", "NVM_DIR", "NVM_BIN", "NVM_INC")
# How systemd-run reaches the user's bus, which the limits need, outside the sandbox. Unset inside it.
BUS_ENV = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
MB = 1024**2
# Folders of the machine that no build or test needs: logs (an admin's account can read them all), mail,
# backups, crash dumps, other drives (on WSL, Windows itself).
HIDDEN = ("/var/log", "/var/backups", "/var/crash", "/var/mail", "/var/spool", "/var/tmp", "/mnt", "/media", "/srv",  # noqa: S108
          "/boot", "/root")
HOMEBREW = "/home/linuxbrew"  # the one home that holds tools, not a user's files
# Where the sandbox's DNS queries go when it has its own network: pasta answers there, from the machine's resolver.
DNS = "169.254.1.1"
# On stderr once a project command starts: without it, what else is there says why the sandbox didn't.
STARTED = "shadowdev: command started"


def env(home: Path, **extra: str) -> dict:
    kept = {k: os.environ[k] for k in (*ENV_ALLOW, *BUS_ENV) if k in os.environ}
    return {**kept, "HOME": str(home), "TMPDIR": "/tmp", "CI": "1", **extra}  # noqa: S108


def run_dirs(cfg: Config, cwd: Path) -> list[Path]:
    """The folders of the run a command in `cwd` belongs to: its workspace (worktrees/MAR-1) and
    scratch (worktrees/MAR-1.shadowdev). Empty when cwd is not inside a run."""
    try:
        top = cwd.resolve().relative_to(cfg.worktree_root.resolve()).parts[0]
    except (ValueError, IndexError):
        return []
    stem = top.removesuffix(".shadowdev")
    return [cfg.worktree_root / stem, cfg.worktree_root / f"{stem}.shadowdev"]


def cache_key(workspace: Path) -> str | None:
    """The package caches a run shares: its project's, named by the project's ID, which is what the
    workspace's name starts with (worktrees/<project id>-<branch>). None for no run."""
    project_id = workspace.name.split("-", 1)[0]
    return project_id if project_id.isdigit() else None


def git_mounts(workspace: Path) -> list[tuple[Path, Path]]:
    """(git dir, where it is mounted read-only) for the clones of a run: each git dir at its own
    path (a baseline worktree's .git file points there), and at <clone>/.git for tools that use git."""
    gits = gitops.gitdirs_of(workspace)
    if not gits.is_dir():
        return []
    mounts = [(d, d) for d in sorted(gits.iterdir()) if d.is_dir()]
    if workspace.is_dir():
        for clone in sorted(workspace.iterdir()):
            if clone.is_dir() and (gits / clone.name).is_dir():
                mounts.append((gits / clone.name, clone / ".git"))
    return mounts


@functools.cache
def bwrap_supports_size() -> bool:
    """`bwrap --size` (a tmpfs size) came in bubblewrap 0.10; Docker's bookworm has 0.8."""
    try:
        out = subprocess.run(["bwrap", "--version"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    found = re.search(r"(\d+)\.(\d+)", out)
    return bool(found) and (int(found.group(1)), int(found.group(2))) >= (0, 10)


def _tmpfs(path: str, cfg: Config) -> list[str]:
    if cfg.sandbox_tmp_mb and bwrap_supports_size():
        return ["--size", str(cfg.sandbox_tmp_mb * MB), "--tmpfs", path]
    return ["--tmpfs", path]


def _others_homes(home: Path) -> list[str]:
    try:
        return [str(p) for p in Path("/home").iterdir() if p != home and str(p) != HOMEBREW]
    except OSError:
        return []


def pasta(ports: tuple[int, ...] = ()) -> list[str]:
    """The argv prefix that runs a command in a network of its own, which reaches the internet and the local
    network but not this machine, except `ports` of its localhost (at the sandbox's own localhost)."""
    return ["pasta", "--quiet", "--config-net", "--no-map-gw", "--dns-forward", DNS, "-t", "none", "-u", "none",
            "-T", ",".join(map(str, ports)) or "none", "-U", "none", "--"]


def host_networks() -> list[str]:
    """Where this machine answers besides localhost, and what runs on it: the networks of its bridges (Docker's,
    virtual machines') and its own addresses. Not the network of a bridge that leads to the internet."""
    def ip(*args: str) -> list[dict]:
        return json.loads(subprocess.run(["ip", "-j", *args], capture_output=True, check=True, timeout=20).stdout or "[]")

    ways_out = {route.get("dev") for family in ("-4", "-6") for route in ip(family, "route", "show", "default")}
    found = set()
    for link in ip("address"):
        name = link.get("ifname", "")
        bridge = name not in ways_out and Path(f"/sys/class/net/{name}/bridge").exists()
        for address in link.get("addr_info", ()):
            if address.get("scope") == "global":
                one = ipaddress.ip_interface(f"{address['local']}/{address['prefixlen']}")
                found.add(str(one.network if bridge else ipaddress.ip_network(one.ip)))
    return sorted(found)


def _blocked() -> list[str]:
    """The argv prefix that, as root in pasta's network, takes host_networks out of it before the sandbox starts, which
    has no right to put them back. The command doesn't run when that fails."""
    routes = [f"ip route add unreachable {n}" if ":" not in n
              else f"{{ [ ! -e /proc/net/if_inet6 ] || ip -6 route add unreachable {n}; }}" for n in host_networks()]
    return ["sh", "-c", " && ".join([*routes, 'exec "$@"']), "sh"]


# Inside pasta the user is root, which some tools refuse (Postgres, Chromium): the sandbox makes it the user again.
def _as_user() -> list[str]:
    return ["--unshare-user", "--uid", str(os.getuid()), "--gid", str(os.getgid())]


@functools.cache
def _pasta_works() -> bool:
    """Whether a sandbox can have its own network here: pasta is installed, and may run bwrap. Checked once."""
    if not (shutil.which("pasta") and shutil.which("ip")):
        return False
    try:
        return subprocess.run([*pasta(), *_blocked(), "bwrap", "--ro-bind", "/", "/", *_as_user(), "--", "true"],
                              capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def own_network(cfg: Config) -> bool:
    return cfg.sandbox_host_ports != ALL_PORTS and _pasta_works()


def _resolver(cfg: Config) -> list[str]:
    """The mounts that make DNS work inside: /etc/resolv.conf may be a link into a folder hidden there."""
    resolv = Path("/etc/resolv.conf").resolve()  # e.g. /run/systemd/resolve/stub-resolv.conf
    if not resolv.exists():
        return []
    if own_network(cfg):  # the machine's own resolver, often on its localhost, is out of reach
        cfg.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        ours = cfg.data_dir / "sandbox-resolv.conf"
        if not ours.exists():
            ours.write_text(f"nameserver {DNS}\n")
        return ["--ro-bind", str(ours), str(resolv)]
    if resolv.is_relative_to("/run"):
        return ["--ro-bind", str(resolv.parent), str(resolv.parent)]
    return ["--ro-bind", str(resolv), str(resolv)] if str(resolv).startswith(HIDDEN) else []


class Process(subprocess.Popen):
    """A sandboxed command, which `kill` stops with all it started. Killing pasta alone doesn't: its AppArmor
    profile (Debian, Ubuntu) keeps it from taking down bwrap, which would run on and hold the output open."""

    def kill(self) -> None:
        if self.poll() is None:
            with suppress(OSError):  # it ended meanwhile
                os.kill(self.pid, signal.SIGSTOP)  # so that it starts nothing after its children are listed
                os.waitid(os.P_PID, self.pid, os.WSTOPPED | os.WEXITED | os.WNOWAIT)
                for children in Path(f"/proc/{self.pid}/task").glob("*/children"):
                    for pid in children.read_text().split():
                        os.kill(int(pid), signal.SIGKILL)
        super().kill()


def wrap(argv: list[str], cfg: Config, writable: list[Path], readonly: list[tuple[Path, Path]] = (),
         cache: str | None = None, visible: list[Path] = ()) -> list[str]:
    """argv running `argv` in the sandbox, with `writable` as the only writable paths (and the project's
    package caches, `cache` being its key), `visible` read-only under them, and `readonly` (source,
    target) mounted read-only on top."""
    home = Path.home()
    hidden = [p for p in (*HIDDEN, *_others_homes(home)) if os.path.isdir(p) and not os.path.islink(p)]
    isolated = own_network(cfg)
    args = [*([*pasta(cfg.sandbox_host_ports), *_blocked()] if isolated else []),
            "bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            *_tmpfs("/tmp", cfg), "--tmpfs", "/run", *(a for p in hidden for a in _tmpfs(p, cfg)),  # noqa: S108
            *_tmpfs(str(home), cfg), *(_as_user() if isolated else []),
            "--unshare-pid", "--unshare-ipc", "--die-with-parent", "--new-session"]
    for name in BUS_ENV:
        args += ["--unsetenv", name]
    args += _resolver(cfg)
    # ShadowDev's own files, wherever it is installed (also covered by the empty home).
    for path in (cfg.data_dir, ENV_FILE, cfg.worktree_root):
        if path.is_dir():
            args += ["--tmpfs", str(path)]
        elif path.exists():
            args += ["--ro-bind", "/dev/null", str(path)]
    for rel in cfg.sandbox_tools:
        if (home / rel).exists():
            args += ["--ro-bind", str(home / rel), str(home / rel)]
    if cache:  # per project: one project's commands never write the caches another project's run reads
        for rel in cfg.sandbox_caches:
            host = cfg.cache_root / cache / rel
            host.mkdir(parents=True, exist_ok=True)
            args += ["--bind", str(host), str(home / rel)]
    for path in visible:
        if path.exists():
            args += ["--ro-bind", str(path), str(path)]
    for path in writable:
        if path.exists():
            args += ["--bind", str(path), str(path)]
    for source, target in readonly:
        if source.exists() and target.exists():
            args += ["--ro-bind", str(source), str(target)]
    return [*args, "--", *argv]


def wrap_command(command: str, cfg: Config, cwd: Path, also: list[Path] = ()) -> list[str]:
    """A project setup/test command (shell) in the sandbox, all its output on stdout: on stderr come only
    the sandbox's own messages (pasta has warnings for a network without IPv6, say).
    Writable: only the folder it runs in (its clone, or a baseline or regression worktree in scratch) and `also` (its
    test report folder), each mounted, so it can't be swapped for a link. The run's other folders are only readable: one repo's
    commands can't plant a change in another, which that repo's checks would never see, nor links in
    scratch where ShadowDev itself writes (its indexes, worktrees and report folders). The clones' git
    dirs are read-only."""
    argv = ["sh", "-c", f'echo "{STARTED}" >&2; exec sh -c "$1" 2>&1', "sh", command]
    dirs = run_dirs(cfg, cwd)
    if not dirs:  # not inside a run's folders: nothing is writable, and there are no clones
        return wrap(argv, cfg, [])
    workspace, scratch = dirs
    parts = cwd.resolve().relative_to(cfg.worktree_root.resolve()).parts
    depth = 2 if parts[0] == workspace.name else 3  # <workspace>/<clone>, <scratch>/<baseline|regression>/<repo>
    own = [cfg.worktree_root.joinpath(*parts[:depth])] if len(parts) >= depth else []
    return wrap(argv, cfg, [*own, *also], git_mounts(workspace), cache_key(workspace), dirs)


@functools.cache
def _scope_works() -> bool:
    """Whether systemd can run a command in a scope of its own for this user (not in Docker, not
    without a user manager). Checked once."""
    try:
        return subprocess.run(["systemd-run", "--user", "--scope", "--quiet", "--", "true"],
                              capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def limits_prefix(cfg: Config) -> list[str]:
    """The argv prefix that caps a sandboxed command's memory and processes, through a systemd scope of
    its own (cgroups count per scope, so the server's own threads don't count). Empty when no cap is
    configured or systemd can't give one: nothing else is safe, since RLIMIT_NPROC counts per user."""
    if not (cfg.sandbox_memory_mb or cfg.sandbox_tasks_max) or not _scope_works():
        return []
    # Every caller stops its command in time; this is for what a killed server left running.
    props = ["-p", f"RuntimeMaxSec={max(cfg.claude_timeout_seconds, cfg.command_timeout_seconds) + 60}"]
    if cfg.sandbox_memory_mb:
        props += ["-p", f"MemoryMax={cfg.sandbox_memory_mb}M"]
    if cfg.sandbox_tasks_max:
        props += ["-p", f"TasksMax={cfg.sandbox_tasks_max}"]
    return ["systemd-run", "--user", "--scope", "--quiet", *props, "--"]


def probe(cfg: Config) -> None:
    """At startup: log lines saying which limits commands get. Without a network of their own it stops here, unless
    that was chosen (SANDBOX_HOST_PORTS=all) or this is a container, whose network is not the machine's."""
    if not (cfg.sandbox_memory_mb or cfg.sandbox_tasks_max):
        log.info("sandbox: no memory or process limit for commands (SANDBOX_MEMORY_MB, SANDBOX_TASKS_MAX are 0)")
    elif limits_prefix(cfg):
        log.info("sandbox: commands and Claude are limited to %s MB of memory and %s processes each",
                 cfg.sandbox_memory_mb or "no", cfg.sandbox_tasks_max or "no")
    else:
        log.info("sandbox: systemd gives no per-command scope here, so commands run without a memory or process limit")
    if not bwrap_supports_size():
        log.info("sandbox: this bwrap has no --size: tmpfs sizes are not capped")
    if own_network(cfg):
        ports = ", ".join(map(str, cfg.sandbox_host_ports))
        log.info("sandbox: commands and Claude can't reach this machine's localhost or Docker containers%s",
                 f", except port {ports}" if ports else "")
    elif cfg.sandbox_host_ports == ALL_PORTS:
        log.info("sandbox: commands can reach this machine's localhost (SANDBOX_HOST_PORTS=all)")
    elif Path("/.dockerenv").exists():
        log.info("sandbox: commands can reach this container's localhost, and what its network reaches")
    else:
        raise SystemExit("The sandbox can't keep commands off this machine's network, so nothing was started. Install the "
                         "packages `passt` and `iproute2`; if they are installed, start ShadowDev from its icon or a normal "
                         "terminal (pasta can't run in the terminal of an editor installed as a snap, like VS Code). To run "
                         "without this protection, set SANDBOX_HOST_PORTS to all on the Server tab.")
