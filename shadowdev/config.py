import logging
import os
import re
import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path

from .clients.mail import Smtp
from .models import ai, forge, messenger, tracker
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


def _git_hosts(value: str | None) -> dict[str, str]:
    """GIT_HOSTS: the team's own code hosts and what each runs, "gitlab.acme.com=gitlab,github.acme.com=github"."""
    hosts = {}
    for item in filter(None, (i.strip().lower() for i in (value or "").split(","))):
        host, _, kind = (part.strip() for part in item.partition("="))
        kind = forge.ALIASES.get(kind, kind)
        if not forge.HOST_RE.fullmatch(host) or kind not in forge.SELF_HOSTED or host in forge.BUILT_IN:
            raise SystemExit(f"GIT_HOSTS: {item!r} must be a host of your own and what it runs, like gitlab.acme.com=gitlab "
                             f"({', '.join((*forge.SELF_HOSTED, *forge.ALIASES))}; {', '.join(forge.BUILT_IN)} are always there)")
        hosts[host] = kind
    return hosts


def _trackers(value: str | None) -> tuple[tracker.Tracker, ...]:
    """TRACKERS: the sites of issue trackers beside Jira, "github=https://github.com/acme,linear=https://linear.app/acme"."""
    found = []
    for item in filter(None, (i.strip() for i in (value or "").split(","))):
        kind, _, url = (part.strip() for part in item.partition("="))
        site = tracker.parse(forge.ALIASES.get(kind, kind), url)
        if not site:
            raise SystemExit(f"TRACKERS: {item!r} must be a tracker ({', '.join(tracker.KINDS)}) and the address of your organization "
                             "there, like github=https://github.com/acme (its host, when your own, in GIT_HOSTS too)")
        found.append(site)
    return tuple(found)


def _chat_hosts(value: str | None) -> tuple[str, ...]:
    """CHAT_HOSTS: the team's own Mattermost servers, "chat.acme.com"."""
    hosts = tuple(h.strip().lower() for h in (value or "").split(",") if h.strip())
    if bad := [h for h in hosts if not forge.HOST_RE.fullmatch(h) or h in messenger.NAMES]:
        raise SystemExit(f"CHAT_HOSTS: {bad[0]!r} must be the host of your own Mattermost, like chat.acme.com")
    return hosts


def _oauth_apps(value: str | None) -> dict[str, tuple[str, str, str]]:
    """OAUTH_APPS: ShadowDev as registered on each platform, "github.com=<client ID>:<secret>", with the tenant after them for
    Microsoft's: host -> (client ID, secret, tenant)."""
    apps = {}
    for item in filter(None, (i.strip() for i in (value or "").split(","))):
        host, _, rest = (part.strip() for part in item.partition("="))
        parts = rest.split(":")
        entra = host in (forge.AZURE, messenger.TEAMS)
        whole = len(parts) == (3 if entra else 2) and all(parts)
        # Microsoft's shared tenants would let in anyone with an account there.
        own = not entra or whole and re.fullmatch(r"[A-Za-z0-9.-]+", parts[2]) and parts[2] not in ("common", "organizations", "consumers")
        if not ((tracker.kind_of(host) or host == messenger.TEAMS) and whole and own):
            raise SystemExit(f"OAUTH_APPS: the entry of {host!r} must be github.com=<client ID>:<client secret>, or for dev.azure.com and "
                             "teams.microsoft.com <client ID>:<client secret>:<your tenant's ID>")
        apps[host] = (parts[0], parts[1], parts[2] if entra else "")
    return apps


def _ai_endpoints(value: str | None) -> dict[str, str]:
    """AI_ENDPOINTS: chat APIs of the team's own, by name, "ollama=http://localhost:11434/v1"."""
    found = {}
    for item in filter(None, (i.strip() for i in (value or "").split(","))):
        name, _, url = (part.strip() for part in item.partition("="))
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", name) or name in ai.NAMES or not re.fullmatch(r"https?://[^\s@?#]+", url):
            raise SystemExit(f"AI_ENDPOINTS: {item!r} must be a name of its own (lowercase) and the address of an OpenAI-compatible "
                             "API, like ollama=http://localhost:11434/v1")
        found[name] = url.rstrip("/")
    return found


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
    git_hosts: dict[str, str] = field(default_factory=dict)  # optional: self-hosted GitLab and GitHub: host -> kind
    ai_endpoints: dict[str, str] = field(default_factory=dict)  # optional: AI APIs of the team's own: name -> address
    trackers: tuple[tracker.Tracker, ...] = ()  # optional: sites of issue trackers beside Jira
    chat_hosts: tuple[str, ...] = ()  # optional: the team's own Mattermost servers
    oauth_apps: dict[str, tuple[str, str, str]] = field(default_factory=dict, repr=False)  # host -> (client ID, secret, tenant)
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

        for tool in ("git", "bwrap", "prlimit"):
            if not shutil.which(tool):
                raise SystemExit(f"{tool} is not installed or not on PATH")
        if not shutil.which("claude"):
            logging.getLogger("shadowdev").warning(
                "claude (Claude Code) is not installed or not on PATH: only accounts of other AI providers can work here")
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
        git_hosts = _git_hosts(env.get("GIT_HOSTS"))
        forge.use(git_hosts)  # which hosts the trackers and apps may be on
        trackers, oauth_apps = _trackers(env.get("TRACKERS")), _oauth_apps(env.get("OAUTH_APPS"))
        if missing := [t.host for t in trackers if t.host not in oauth_apps]:
            raise SystemExit(f"TRACKERS: {missing[0]} needs its app in OAUTH_APPS: developers sign in through it")
        if not sites and not trackers:
            raise SystemExit("Missing required environment variable: JIRA_SITES (e.g. https://acme.atlassian.net), or TRACKERS")
        return cls(
            jira_sites=_site_urls(sites) if sites else (),
            atlassian_client_id=required("ATLASSIAN_CLIENT_ID") if sites else "",
            atlassian_client_secret=required("ATLASSIAN_CLIENT_SECRET") if sites else "",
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
            git_hosts=git_hosts,
            trackers=trackers,
            chat_hosts=_chat_hosts(env.get("CHAT_HOSTS")),
            oauth_apps=oauth_apps,
            ai_endpoints=_ai_endpoints(env.get("AI_ENDPOINTS")),
        )
