"""Incoming webhooks of the chat platforms ShadowDev only writes to (clients/chat.py)."""
import re
from urllib.parse import urlsplit

NAMES = {"teams": "Microsoft Teams", "discord": "Discord", "google": "Google Chat"}
TEAMS_HOSTS = (".logic.azure.com", ".api.powerplatform.com")  # where Teams' Workflows webhooks are
DISCORD_PATH_RE = re.compile(r"/api/(?:v[0-9]+/)?webhooks/[0-9]+/[A-Za-z0-9_-]+")
GOOGLE_PATH_RE = re.compile(r"/v1/spaces/[A-Za-z0-9_-]+/messages")
MAX_URL = 2000


def kind_of(url: str) -> str | None:
    """Which platform's webhook an address is; None for anything else: only these hosts are ever asked."""
    if len(url) > MAX_URL or re.search(r"[\s\\]", url):
        return None
    try:
        parts, port = urlsplit(url), urlsplit(url).port
    except ValueError:
        return None
    host = parts.hostname or ""
    if parts.scheme != "https" or port not in (None, 443) or parts.username is not None:
        return None
    if host.endswith(TEAMS_HOSTS):
        return "teams"
    if host in ("discord.com", "discordapp.com") and DISCORD_PATH_RE.fullmatch(parts.path):
        return "discord"
    return "google" if host == "chat.googleapis.com" and GOOGLE_PATH_RE.fullmatch(parts.path) else None
