import logging
import os
import re
import shutil
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

from .clients.mail import Smtp
from .models import ai, forge, messenger
from .models.limits import Limits

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def user_dir(env: dict[str, str] | os._Environ, name: str, default: str) -> Path:
    """An XDG base directory (XDG_CONFIG_HOME, XDG_DATA_HOME): ignored unless absolute, as the spec says."""
    value = env.get(name) or ""
    return Path(value) if value.startswith("/") else Path.home() / default


def places(root: Path, env: dict[str, str] | os._Environ) -> tuple[Path, Path]:
    """(the .env file of a ShadowDev from before the Server tab, the folder holding data/ and worktrees/). A checkout (its
    pyproject.toml is there) has them beside the code; an installed copy (the .deb, in /usr/lib/shadowdev) in the user's
    own folders. Only startup.py reads the .env, once."""
    if (root / "pyproject.toml").exists():
        return root / ".env", root
    return user_dir(env, "XDG_CONFIG_HOME", ".config") / "shadowdev" / ".env", user_dir(env, "XDG_DATA_HOME", ".local/share") / "shadowdev"


ENV_FILE, STATE_DIR = places(PROJECT_ROOT, os.environ)
INSTALLED = STATE_DIR != PROJECT_ROOT
MIN_METRICS_TOKEN = 32  # characters: the token of GET /metrics is guessable only if it is short


class BadSettings(SystemExit):
    """A setting that can't be used, in words: it stops a start, and the Server tab shows it."""


# Under $HOME, mounted into the sandbox: toolchains read-only, package caches writable.
# Everything else in $HOME (keys, browser profiles, other repos) stays invisible.
SANDBOX_TOOLS = (".local/share/nvm", ".nvm", ".local/bin", ".local/share/uv", ".local/share/claude", ".cargo/bin",
                 ".rustup", ".pyenv", ".volta", ".bun", ".local/share/pnpm", ".deno")
SANDBOX_CACHES = (".npm", ".cache/uv", ".cache/pip", ".cache/node-gyp", ".cache/pnpm", ".cache/ms-playwright")
# Where each project's package caches live on the server: one folder per project, never shared between
# projects, so a run can't poison what another project's commands run with (see SAFETY.md).
CACHE_ROOT = Path.home() / ".cache" / "shadowdev-sandbox"


def _cap(value: str | None, default: int, name: str) -> int:
    if value is None:
        return default
    if not value.strip().isdigit():
        raise BadSettings(f"{name} must be a whole number (0 turns the limit off), e.g. {default}")
    return int(value)


def _home_paths(value: str | None, default: tuple[str, ...], name: str) -> tuple[str, ...]:
    if value is None:
        return default
    paths = tuple(p.strip() for p in value.split(",") if p.strip())
    for p in paths:
        if p.startswith("/") or ".." in Path(p).parts:
            raise BadSettings(f"{name}: {p!r} must be a path inside the home directory, like .local/share/nvm")
    return paths


ALL_PORTS = (0,)


def _ports(value: str | None) -> tuple[int, ...]:
    if (value or "").strip().lower() == "all":
        return ALL_PORTS
    ports = [p.strip() for p in (value or "").split(",") if p.strip()]
    if any(not re.fullmatch(r"[1-9][0-9]{0,4}", p) or int(p) > 65535 for p in ports):
        raise BadSettings(f"SANDBOX_HOST_PORTS: {value!r} must be ports separated by commas, like 5432,6379, or all")
    return tuple(int(p) for p in ports)


_DEFAULT = Limits()


def _git_hosts(value: str | None) -> dict[str, str]:
    """GIT_HOSTS: your own code hosts and what each runs, "gitlab.acme.com=gitlab,github.acme.com=github"."""
    hosts = {}
    for item in filter(None, (i.strip().lower() for i in (value or "").split(","))):
        host, _, kind = (part.strip() for part in item.partition("="))
        kind = forge.ALIASES.get(kind, kind)
        if not forge.HOST_RE.fullmatch(host) or kind not in forge.SELF_HOSTED or host in forge.BUILT_IN:
            raise BadSettings(f"GIT_HOSTS: {item!r} must be a host of your own and what it runs, like gitlab.acme.com=gitlab "
                             f"({', '.join((*forge.SELF_HOSTED, *forge.ALIASES))}; {', '.join(forge.BUILT_IN)} are always there)")
        hosts[host] = kind
    return hosts


def _chat_hosts(value: str | None) -> tuple[str, ...]:
    """CHAT_HOSTS: your own Mattermost servers, "chat.acme.com"."""
    hosts = tuple(h.strip().lower() for h in (value or "").split(",") if h.strip())
    if bad := [h for h in hosts if not forge.HOST_RE.fullmatch(h) or h in messenger.NAMES]:
        raise BadSettings(f"CHAT_HOSTS: {bad[0]!r} must be the host of your own Mattermost, like chat.acme.com")
    return hosts


def _teams_app(value: str | None) -> tuple[str, str, str] | None:
    """TEAMS_APP: ShadowDev as registered in Microsoft Entra, "<client ID>:<secret>:<tenant's ID>"."""
    if not value:
        return None
    parts = tuple(p.strip() for p in value.split(":"))
    # Microsoft's shared tenants would let in anyone with an account there.
    if len(parts) != 3 or not all(parts) or not re.fullmatch(r"[A-Za-z0-9.-]+", parts[2]) \
            or parts[2] in ("common", "organizations", "consumers"):
        raise BadSettings("TEAMS_APP must be the app's client ID, client secret and your tenant's ID, with : between them")
    return parts


def _ai_endpoints(value: str | None) -> dict[str, str]:
    """AI_ENDPOINTS: chat APIs of your own, by name, "ollama=http://localhost:11434/v1"."""
    found = {}
    for item in filter(None, (i.strip() for i in (value or "").split(","))):
        name, _, url = (part.strip() for part in item.partition("="))
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", name) or name in ai.NAMES or not re.fullmatch(r"https?://[^\s@?#]+", url):
            raise BadSettings(f"AI_ENDPOINTS: {item!r} must be a name of its own (lowercase) and the address of an OpenAI-compatible "
                             "API, like ollama=http://localhost:11434/v1")
        found[name] = url.rstrip("/")
    return found


@dataclass(frozen=True)
class Config:
    """The server's settings. One object for as long as the server runs: `update` gives it what the Server tab saved."""
    public_url: str  # where the page is opened: this machine, or a tunnel's address
    webhook_secret: str | None = field(repr=False)  # optional: the shared secret of the /webhook endpoint (projects have their own)
    secret_key: str = field(repr=False)  # Fernet key that encrypts the tokens in the database (data/secret.key)
    host: str
    port: int
    # A run's limits: the developer's own (models.limits), set for each run by RunQueue.
    max_fix_attempts: int = _DEFAULT.max_fix_attempts
    claude_timeout_seconds: int = round(_DEFAULT.claude_timeout_minutes * 60)
    command_timeout_seconds: int = round(_DEFAULT.command_timeout_minutes * 60)
    sandbox_tools: tuple[str, ...] = SANDBOX_TOOLS
    sandbox_caches: tuple[str, ...] = SANDBOX_CACHES
    cache_root: Path = CACHE_ROOT  # the projects' package caches, <cache_root>/<project id>/<cache>
    # Caps for a command or Claude, through a systemd scope (see sandbox.limits_prefix); 0 turns one off.
    sandbox_memory_mb: int = 4096
    sandbox_tasks_max: int = 2048
    # Ports of this machine's localhost a run's commands may reach, e.g. a dev database; ALL_PORTS: every one.
    sandbox_host_ports: tuple[int, ...] = ()
    sandbox_tmp_mb: int = 1024  # size of the sandbox's /tmp and home (bwrap --size, when bwrap has it)
    data_dir: Path = STATE_DIR / "data"  # the database, its key and each Claude account's config; never in a sandbox
    worktree_root: Path = STATE_DIR / "worktrees"
    smtp: Smtp | None = None  # optional: the account emails are sent from (SMTP_*)
    metrics_token: str | None = field(default=None, repr=False)  # optional: what GET /metrics asks for; none: no /metrics
    git_hosts: dict[str, str] = field(default_factory=dict)  # optional: self-hosted GitLab and GitHub: host -> kind
    ai_endpoints: dict[str, str] = field(default_factory=dict)  # optional: AI APIs of your own: name -> address
    chat_hosts: tuple[str, ...] = ()  # optional: your own Mattermost servers
    teams_app: tuple[str, str, str] | None = field(default=None, repr=False)  # optional: (client ID, secret, tenant)

    @property
    def local_url(self) -> str:
        """Where the page is on this machine."""
        return self.public_url if self.public_url.startswith("http://") else f"http://localhost:{self.port}"

    def for_run(self, limits: Limits) -> "Config":
        """This config with a developer's own limits, for one of their runs."""
        return replace(self, max_fix_attempts=limits.max_fix_attempts,
                       claude_timeout_seconds=round(limits.claude_timeout_minutes * 60),
                       command_timeout_seconds=round(limits.command_timeout_minutes * 60))

    def update(self, saved: "Config") -> None:
        """What the Server tab saved, for everything that holds this config. A run keeps the copy it started with
        (for_run). The address it listens on stays until the next start."""
        for f in fields(self):
            object.__setattr__(self, f.name, getattr(saved, f.name))

    @classmethod
    def from_settings(cls, values: dict[str, str], **fixed) -> "Config":
        """`values`: the server's settings by name (models/server.py). `fixed`: secret_key, and the folders if not the usual."""
        ports = {name: values.get(name) or default for name, default in (("PORT", "8080"), ("SMTP_PORT", "587"))}
        for name, port in ports.items():
            if not re.fullmatch(r"[0-9]{1,5}", port) or int(port) > 65535:
                raise BadSettings(f"{name} must be a port number, e.g. 8080")
        port = int(ports["PORT"])
        public_url = (values.get("PUBLIC_URL") or f"http://localhost:{port}").rstrip("/")
        if not re.match(r"^https?://[^/]+\Z", public_url):
            raise BadSettings("PUBLIC_URL must look like https://shadowdev.example.com (no path)")
        local = re.match(r"^http://(localhost|127\.0\.0\.1)(:\d+)?\Z", public_url)
        if not public_url.startswith("https://") and not local:
            raise BadSettings("PUBLIC_URL must be https:// (session cookies would travel unencrypted); "
                              "plain http is only allowed for localhost")
        smtp = None
        if values.get("SMTP_HOST"):
            if not values.get("SMTP_FROM"):
                raise BadSettings("SMTP_FROM is missing: the address emails are sent from")
            smtp = Smtp(values["SMTP_HOST"], int(ports["SMTP_PORT"]), values["SMTP_FROM"], values.get("SMTP_USERNAME", ""),
                        values.get("SMTP_PASSWORD", ""))
            if smtp.username and not smtp.password:
                raise BadSettings("SMTP_PASSWORD is missing (SMTP_USERNAME is set)")
        metrics_token = values.get("METRICS_TOKEN") or None
        if metrics_token and len(metrics_token) < MIN_METRICS_TOKEN:
            raise BadSettings(f"METRICS_TOKEN must be at least {MIN_METRICS_TOKEN} characters")
        cap = lambda name, default: _cap(values.get(name) or None, default, name)
        paths = lambda name, default: _home_paths(values.get(name) or None, default, name)
        return cls(
            public_url=public_url,
            webhook_secret=values.get("WEBHOOK_SECRET") or None,
            host=values.get("HOST") or "127.0.0.1",
            port=port,
            sandbox_tools=paths("SANDBOX_HOME_TOOLS", SANDBOX_TOOLS),
            sandbox_caches=paths("SANDBOX_HOME_CACHES", SANDBOX_CACHES),
            sandbox_memory_mb=cap("SANDBOX_MEMORY_MB", 4096),
            sandbox_tasks_max=cap("SANDBOX_TASKS_MAX", 2048),
            sandbox_host_ports=_ports(values.get("SANDBOX_HOST_PORTS")),
            sandbox_tmp_mb=cap("SANDBOX_TMP_MB", 1024),
            smtp=smtp,
            metrics_token=metrics_token,
            git_hosts=_git_hosts(values.get("GIT_HOSTS")),
            chat_hosts=_chat_hosts(values.get("CHAT_HOSTS")),
            teams_app=_teams_app(values.get("TEAMS_APP")),
            ai_endpoints=_ai_endpoints(values.get("AI_ENDPOINTS")),
            **fixed,
        )


def check_tools() -> None:
    """What the server can't run without."""
    for tool in ("git", "bwrap", "prlimit"):
        if not shutil.which(tool):
            raise SystemExit(f"{tool} is not installed or not on PATH")
    if not shutil.which("claude"):
        logging.getLogger("shadowdev").warning(
            "claude (Claude Code) is not installed or not on PATH: only accounts of other AI providers can work here")
