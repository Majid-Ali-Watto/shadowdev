"""The server's own settings, as the Server tab shows them. They are stored by name (repositories/server_settings.py)
and checked and read by Config.from_settings."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Setting:
    name: str
    label: str
    hint: str
    default: str = ""  # shown as the placeholder
    secret: bool = False  # never shown again once saved


# (heading, what it is for, its settings)
GROUPS = (
    ("Your own servers", "Beside the public ones, which are always there. Separate several with commas.", (
        Setting("GIT_HOSTS", "Code hosts", "Host and what it runs: gitlab, gitea, forgejo, bitbucket-dc (Bitbucket Data Center) or "
                "github (GitHub Enterprise Server).", "gitlab.acme.com=gitlab"),
        Setting("CHAT_HOSTS", "Mattermost servers", "Their hosts.", "chat.acme.com"),
        Setting("AI_ENDPOINTS", "AI models of your own", "Name and address of an OpenAI-compatible API. In Docker, this computer is "
                "host.docker.internal.", "ollama=http://localhost:11434/v1"),
    )),
    ("Email", "The account emails to you are sent from. Port 587 uses STARTTLS, 465 TLS from the start.", (
        Setting("SMTP_HOST", "SMTP server", "Empty: no email is sent.", "smtp.example.com"),
        Setting("SMTP_PORT", "Port", "", "587"),
        Setting("SMTP_FROM", "From address", "", "you@example.com"),
        Setting("SMTP_USERNAME", "Username", "Empty: the server wants none."),
        Setting("SMTP_PASSWORD", "Password", "", secret=True),
    )),
    ("Sandbox", "What each setup or test command, and the AI, may use of this computer.", (
        Setting("SANDBOX_MEMORY_MB", "Memory, in MB", "0: no limit.", "4096"),
        Setting("SANDBOX_TASKS_MAX", "Processes", "0: no limit.", "2048"),
        Setting("SANDBOX_TMP_MB", "Size of its /tmp, in MB", "0: no limit.", "1024"),
        Setting("SANDBOX_HOST_PORTS", "Ports of this computer it may reach", "For tests that need a database here. all: every one, "
                "ShadowDev's too.", "5432,6379"),
        Setting("SANDBOX_HOME_TOOLS", "Toolchains it may read", "Folders in your home folder, in place of the usual ones (nvm, "
                "uv, cargo, pyenv, ...).", ".local/share/nvm,.local/bin"),
        Setting("SANDBOX_HOME_CACHES", "Package caches it has", "Folders in your home folder, in place of the usual ones.",
                ".npm,.cache/uv"),
    )),
    ("Address and webhooks", "Only for a tunnel or a proxy: this computer needs none of these.", (
        Setting("PUBLIC_URL", "Public address", "Where Jira's webhooks reach ShadowDev. The page itself opens only on this computer.", "https://shadowdev.example.com"),
        Setting("WEBHOOK_SECRET", "Secret of the shared webhook", "One Jira webhook for all projects of a site. Each project also has "
                "its own.", secret=True),
        Setting("METRICS_TOKEN", "Metrics token", "Lets monitoring read /metrics: at least 32 characters.", secret=True),
        Setting("PORT", "Port", "Used from the next start.", "8080"),
        Setting("HOST", "Listens on", "Used from the next start. 0.0.0.0 lets other computers reach it: only behind a proxy with "
                "https.", "127.0.0.1"),
        Setting("TEAMS_APP", "App for Microsoft Teams", "Its client ID, secret and tenant ID, from Microsoft Entra, with : between them.",
                "client:secret:tenant", secret=True),
    )),
)
SETTINGS = {s.name: s for _, _, settings in GROUPS for s in settings}
