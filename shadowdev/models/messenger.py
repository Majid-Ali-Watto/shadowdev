"""The chats ShadowDev reads and writes as the developer: Slack, a team's own Mattermost (CHAT_HOSTS in .env) and Microsoft
Teams. What the code calls `slack` is whichever it is: channels and members of the others are named so that they can't be
taken for another chat's, and their clients (clients/messengers.py) answer in Slack's shapes."""
import re
from urllib.parse import parse_qs, unquote, urlsplit

SLACK, TEAMS = "slack.com", "teams.microsoft.com"
NAMES = {SLACK: "Slack", TEAMS: "Microsoft Teams"}
HOSTS: list[str] = []  # the team's Mattermost servers
# A member of Mattermost (26 letters and digits) or of Teams (a GUID) is "U" and the ID in capitals, without dashes.
MEMBER_RE = re.compile(r"[UW][A-Z0-9]{6,32}")
SLACK_CHANNEL_RE = re.compile(r"[CGDU][A-Z0-9]{6,20}")
MATTERMOST_ID_RE = re.compile(r"[a-z0-9]{26}")
GUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
TEAMS_CHANNEL_RE = re.compile(rf"({GUID})/(19:[\w.-]+@thread\.(?:tacv2|skype))")
SELF_CHAT = "48:notes"  # a Teams user's chat with themselves


def use(hosts: list[str]) -> None:
    HOSTS[:] = hosts


def name_of(host: str) -> str:
    return NAMES.get(host) or f"Mattermost ({host})"


def member(user_id: str) -> str:
    """A Mattermost or Teams user's ID as a member's."""
    return "U" + user_id.replace("-", "").upper()


def user_id(member_id: str) -> str:
    """The ID that chat gave the member: `member` undone."""
    raw = member_id[1:].lower()
    return raw if len(raw) != 32 else "-".join((raw[:8], raw[8:12], raw[12:16], raw[16:20], raw[20:]))


def channel_of(text: str) -> str | None:
    """A review channel as typed: Slack's or Mattermost's ID, or the link Teams gives (Get link to channel), kept as
    "team/channel"; None for anything else."""
    text = text.strip()
    if text.startswith(f"https://{TEAMS}/l/channel/"):
        parts = urlsplit(text)
        text = f"{(parse_qs(parts.query).get('groupId') or [''])[0].lower()}/{unquote(parts.path.split('/')[3])}"
    if TEAMS_CHANNEL_RE.fullmatch(text) or MATTERMOST_ID_RE.fullmatch(text):
        return text
    return text if SLACK_CHANNEL_RE.fullmatch(text) and text[0] in "CG" else None


def is_on(host: str, channel: str) -> bool:
    """Whether a channel, a conversation or a member can be one of this chat."""
    if host == TEAMS:
        return channel == SELF_CHAT or bool(TEAMS_CHANNEL_RE.fullmatch(channel)) or len(channel) == 33
    if host == SLACK:
        return len(channel) < 22 and channel != SELF_CHAT
    return bool(MATTERMOST_ID_RE.fullmatch(channel)) or len(channel) == 27
