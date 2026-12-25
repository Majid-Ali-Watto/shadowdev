import logging
import os
import re
import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path

from .clients.mail import Smtp
from .models.limits import Limits
from .models.settings import EMAIL_RE

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def user_dir(env: dict[str, str] | os._Environ, name: str, default: str) -> Path:
    """An XDG base directory (XDG_CONFIG_HOME, XDG_DATA_HOME): ignored unless absolute, as the spec says."""
    value = env.get(name) or ""
    return Path(value) if value.startswith("/") else Path.home() / default


def places(root: Path, env: dict[str, str] | os._Environ) -> tuple[Path, Path]:
    """(the .env file, the folder holding data/ and worktrees/). A checkout (its pyproject.toml is there) keeps them
    beside the code, as always; an installed copy (the .deb, in /usr/lib/shadowdev) in the user's own folders."""
    if (root / "pyproject.toml").exists():
        return root / ".env", root
    return user_dir(env, "XDG_CONFIG_HOME", ".config") / "shadowdev" / ".env", user_dir(env, "XDG_DATA_HOME", ".local/share") / "shadowdev"


ENV_FILE, STATE_DIR = places(PROJECT_ROOT, os.environ)
INSTALLED = STATE_DIR != PROJECT_ROOT
# Where v1 kept its project files; read once, when a v1 database is upgraded.
LEGACY_PROJECTS_DIR = PROJECT_ROOT / "projects"
ANY_SITE = "*"
MIN_METRICS_TOKEN = 32  # characters: the token of GET /metrics is guessable only if it is short


def read_settings(dotenv: Path) -> dict[str, str]:
    """Settings from the .env file (KEY=VALUE lines), overridden by real environment variables.
    Returned, never put into os.environ: secrets there would be inherited by every process
    ShadowDev starts, including commands running code that Claude wrote."""
    values = {}
    if dotenv.exists():
        for line in dotenv.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip("'\"")
    return {**values, **os.environ}


def create_env_file(path: Path, template: Path) -> bool:
    """Write a new .env from .env.example, with a new SHADOWDEV_SECRET_KEY, readable only by its owner.
    False when there is one already: it is never overwritten (its key opens the stored tokens)."""
    from cryptography.fernet import Fernet

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    text = template.read_text()
    key = Fernet.generate_key().decode()
    text = re.sub(r"^SHADOWDEV_SECRET_KEY=.*$", lambda _: f"SHADOWDEV_SECRET_KEY={key}", text, count=1, flags=re.M)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as file:
        file.write(text)
    return True


OAUTH_CALLBACK_PATH = "/oauth/jira/callback"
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
        raise SystemExit(f"{name} must be a whole number (0 turns the limit off), e.g. {default}")
    return int(value)


def _home_paths(value: str | None, default: tuple[str, ...], name: str) -> tuple[str, ...]:
    if value is None:
        return default
    paths = tuple(p.strip() for p in value.split(",") if p.strip())
    for p in paths:
        if p.startswith("/") or ".." in Path(p).parts:
            raise SystemExit(f"{name}: {p!r} must be a path inside the home directory, like .local/share/nvm")
    return paths


ALL_PORTS = (0,)


def _ports(value: str | None) -> tuple[int, ...]:
    if (value or "").strip().lower() == "all":
        return ALL_PORTS
    ports = [p.strip() for p in (value or "").split(",") if p.strip()]
    if any(not re.fullmatch(r"[1-9][0-9]{0,4}", p) or int(p) > 65535 for p in ports):
        raise SystemExit(f"SANDBOX_HOST_PORTS: {value!r} must be ports separated by commas, like 5432,6379, or all")
    return tuple(int(p) for p in ports)


# Once .env settings, now each developer's own (models.limits, on the Settings tab).
MOVED_TO_SETTINGS = ("JIRA_POLLING", "JIRA_POLL_MINUTES", "REVIEW_POLL_SECONDS", "REVIEW_QUIET_SECONDS",
                     "CLAUDE_TIMEOUT_MINUTES", "COMMAND_TIMEOUT_MINUTES", "MAX_PARALLEL_RUNS", "MAX_FIX_ATTEMPTS")
_DEFAULT = Limits()


def _site_urls(value: str) -> tuple[str, ...]:
    if value.strip() == ANY_SITE:
        return (ANY_SITE,)
    urls = tuple(u.strip().rstrip("/") for u in value.split(",") if u.strip())
    for url in urls:
        if not re.match(r"^https://[A-Za-z0-9.-]+\Z", url):
            raise SystemExit(f"JIRA_SITES: {url!r} must look like https://acme.atlassian.net")
    if not urls:
        raise SystemExit("JIRA_SITES must list at least one Jira site")
    return urls


@dataclass(frozen=True)
class Config:
    # Jira sites developers may sign in with and run projects on, e.g. the office and a personal
    # one; ("*",) allows any site, so anyone with an Atlassian account can use the server.
    jira_sites: tuple[str, ...]
    atlassian_client_id: str  # the ShadowDev OAuth app (developer.atlassian.com)
    atlassian_client_secret: str = field(repr=False)
    public_url: str  # where developers open ShadowDev; the OAuth callback is registered under it
    webhook_secret: str | None = field(repr=False)  # optional: the shared secret of the /webhook endpoint (projects have their own)
    secret_key: str = field(repr=False)  # Fernet key that encrypts developers' tokens in the database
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
    data_dir: Path = STATE_DIR / "data"  # database and per-developer Claude config; never in a sandbox
    worktree_root: Path = STATE_DIR / "worktrees"
    smtp: Smtp | None = None  # optional: the account developers' emails are sent from (SMTP_*)
    metrics_token: str | None = field(default=None, repr=False)  # optional: what GET /metrics asks for; none: no /metrics
    admin_emails: tuple[str, ...] = ()  # optional: developers with a Jira account of these emails see the Metrics tab

    @property
    def oauth_redirect_uri(self) -> str:
        return self.public_url + OAUTH_CALLBACK_PATH

    def for_run(self, limits: Limits) -> "Config":
        """This config with a developer's own limits, for one of their runs."""
        return replace(self, max_fix_attempts=limits.max_fix_attempts,
                       claude_timeout_seconds=round(limits.claude_timeout_minutes * 60),
                       command_timeout_seconds=round(limits.command_timeout_minutes * 60))

    def allows_site(self, url: str) -> bool:
        return self.jira_sites == (ANY_SITE,) or url.rstrip("/") in self.jira_sites

    @classmethod
    def from_env(cls, env: dict[str, str]) -> "Config":
        def required(name: str) -> str:
            value = env.get(name)
            if not value:
                raise SystemExit(f"Missing required environment variable: {name}")
            return value

        for tool in ("git", "claude", "bwrap", "prlimit"):
            if not shutil.which(tool):
                raise SystemExit(f"{tool} is not installed or not on PATH")
        moved = [name for name in MOVED_TO_SETTINGS if name in env]
        if moved:
            logging.getLogger("shadowdev").warning(
                "%s: now set by each developer on the Settings tab; remove from .env", ", ".join(moved))
        port = int(env.get("PORT", "8080"))
        public_url = (env.get("PUBLIC_URL") or f"http://localhost:{port}").rstrip("/")
        if not re.match(r"^https?://[^/]+\Z", public_url):
            raise SystemExit("PUBLIC_URL must look like https://shadowdev.example.com (no path)")
        local = re.match(r"^http://(localhost|127\.0\.0\.1)(:\d+)?\Z", public_url)
        if not public_url.startswith("https://") and not local:
            raise SystemExit("PUBLIC_URL must be https:// (session cookies would travel unencrypted); "
                             "plain http is only allowed for localhost")
        smtp = None
        if env.get("SMTP_HOST"):
            smtp_port = env.get("SMTP_PORT", "587")
            if not (smtp_port.isascii() and smtp_port.isdigit()):
                raise SystemExit("SMTP_PORT must be a number, e.g. 587")
            smtp = Smtp(env["SMTP_HOST"], int(smtp_port), required("SMTP_FROM"), env.get("SMTP_USERNAME", ""),
                        env.get("SMTP_PASSWORD", ""))
            if smtp.username and not smtp.password:
                raise SystemExit("Missing required environment variable: SMTP_PASSWORD (SMTP_USERNAME is set)")
        metrics_token = env.get("METRICS_TOKEN") or None
        if metrics_token and len(metrics_token) < MIN_METRICS_TOKEN:
            raise SystemExit(f"METRICS_TOKEN must be at least {MIN_METRICS_TOKEN} characters: make one with "
                             "python3 -c 'import secrets; print(secrets.token_urlsafe(32))'")
        admins = tuple(a.strip().lower() for a in (env.get("ADMIN_EMAILS") or "").split(",") if a.strip())
        if bad := [a for a in admins if not EMAIL_RE.fullmatch(a)]:
            raise SystemExit(f"ADMIN_EMAILS: {bad[0]!r} is not an email address (separate several with commas)")
        sites = env.get("JIRA_SITES") or env.get("JIRA_BASE_URL")  # JIRA_BASE_URL: the v1 name, one site
        if not sites:
            raise SystemExit("Missing required environment variable: JIRA_SITES (e.g. https://acme.atlassian.net)")
        return cls(
            jira_sites=_site_urls(sites),
            atlassian_client_id=required("ATLASSIAN_CLIENT_ID"),
            atlassian_client_secret=required("ATLASSIAN_CLIENT_SECRET"),
            public_url=public_url,
            webhook_secret=env.get("WEBHOOK_SECRET") or None,
            secret_key=required("SHADOWDEV_SECRET_KEY"),
            host=env.get("HOST", "127.0.0.1"),
            port=port,
            sandbox_tools=_home_paths(env.get("SANDBOX_HOME_TOOLS"), SANDBOX_TOOLS, "SANDBOX_HOME_TOOLS"),
            sandbox_caches=_home_paths(env.get("SANDBOX_HOME_CACHES"), SANDBOX_CACHES, "SANDBOX_HOME_CACHES"),
            sandbox_memory_mb=_cap(env.get("SANDBOX_MEMORY_MB"), 4096, "SANDBOX_MEMORY_MB"),
            sandbox_tasks_max=_cap(env.get("SANDBOX_TASKS_MAX"), 2048, "SANDBOX_TASKS_MAX"),
            sandbox_host_ports=_ports(env.get("SANDBOX_HOST_PORTS")),
            sandbox_tmp_mb=_cap(env.get("SANDBOX_TMP_MB"), 1024, "SANDBOX_TMP_MB"),
            smtp=smtp,
            metrics_token=metrics_token,
            admin_emails=admins,
        )
