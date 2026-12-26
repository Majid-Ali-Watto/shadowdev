"""Microsoft Teams as the developer, through Microsoft Graph and the server's Entra app, behind Slack's methods
(clients/slack.py). The account's token is the grant's refresh token; its access tokens are kept in memory only."""
import html
import re
import threading
import time
from collections.abc import Callable

from ..models.messenger import SELF_CHAT, member, user_id
from ..models.tokens import Tokens
from .chat import pieces
from .refusals import REFUSALS, guarded, key
from .rest import HTTPError, request_json

GRAPH = "https://graph.microsoft.com/v1.0"
MENTION_RE = re.compile(r"<@(U[A-Z0-9]{32})>")
EMOJI = {"eyes": "👀", "white_check_mark": "✅", "memo": "📝", "warning": "⚠️"}  # the reactions ShadowDev gives
NAMES = {shown.rstrip("\ufe0f"): name for name, shown in EMOJI.items()}
MARGIN_SECONDS = 120
PAGE = 50  # the most messages it gives at once


class Grants:
    """The access tokens of the developers' Teams grants. Each refresh gives a new refresh token too, which is saved."""

    def __init__(self):
        self._lock = threading.Lock()
        self._tokens: dict[str, Tokens] = {}  # refusals.key of the refresh token -> what it gave
        self._refresh: Callable[[str], Tokens] | None = None
        self._save: Callable[[str, str], None] = lambda old, new: None

    def use(self, refresh: Callable[[str], Tokens] | None, save: Callable[[str, str], None]) -> None:
        """`refresh`: the Entra app's (clients/oauth.py), None without one; `save(old, new)`: the refresh token it replaces."""
        with self._lock:
            self._tokens, self._refresh, self._save = {}, refresh, save

    def access_token(self, refresh_token: str) -> str:
        with self._lock:
            known = self._tokens.get(key(refresh_token))
            if known and known.expires_at - MARGIN_SECONDS > time.time():
                return known.access_token
            if not self._refresh:
                raise HTTPError("this server has no app for Teams (OAUTH_APPS)", 400)
            REFUSALS.check(key(refresh_token), "Teams")
            latest = known.refresh_token if known else refresh_token
            try:
                tokens = self._refresh(latest)
            except HTTPError as e:
                raise HTTPError("Teams access expired or was revoked", 401) if e.status in (400, 401) else e from None
            self._tokens[key(refresh_token)] = self._tokens[key(tokens.refresh_token)] = tokens
            if tokens.refresh_token != latest:
                self._save(latest, tokens.refresh_token)
            return tokens.access_token


GRANTS = Grants()


def _ts(message: dict) -> str:
    """A message's ID, which is when it was sent in milliseconds, as Slack's timestamp; a reply's ends with the ID of
    the message it answers, which is needed to find it."""
    return f"{message['id'][:-3]}.{message['id'][-3:]}{message.get('replyToId') or ''}"


def _id(ts: str) -> str:
    seconds, _, rest = ts.partition(".")
    return seconds + rest[:3]


def _text(message: dict) -> str:
    """The message's HTML as plain text, with its mentions as Slack's and links as their addresses."""
    body = message.get("body") or {}
    text = re.sub("[\0\1]", "", str(body.get("content") or ""))  # they mark the mentions below
    if body.get("contentType") != "html":
        return text
    people = {str(m.get("id")): ((m.get("mentioned") or {}).get("user") or {}).get("id") for m in message.get("mentions") or []}
    text = re.sub(r'<at id="(\d+)">(.*?)</at>',
                  lambda m: f"\0{member(people[m[1]])}\1" if people.get(m[1]) else m[2], text, flags=re.DOTALL)
    text = re.sub(r'<a [^>]*?href="([^"]*)"[^>]*>.*?</a>', r" \1 ", text, flags=re.DOTALL)
    text = html.unescape(re.sub(r"<[^>]*>", "", re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", text)))
    return re.sub("\0(U[A-Z0-9]+)\1", r"<@\1>", text.replace("\xa0", " ")).strip()


class Teams:
    def __init__(self, token: str):
        self._token = token
        self._credential = key(token)

    def _call(self, method: str, path: str, body: dict | None = None):
        def call():
            return request_json(method, GRAPH + path, {"Authorization": f"Bearer {GRANTS.access_token(self._token)}"}, body, "Teams")
        return guarded(self._credential, "Teams", call)

    @staticmethod
    def _messages_of(channel: str) -> str:
        """A review channel's messages, or, for anything else, those of the developer's chat with themselves."""
        team, _, thread = channel.partition("/")
        return f"/teams/{team}/channels/{thread}/messages" if thread else f"/chats/{SELF_CHAT}/messages"

    def _at(self, channel: str, ts: str) -> str:
        path, parent = self._messages_of(channel), ts.partition(".")[2][3:]
        return f"{path}/{parent}/replies/{_id(ts)}" if parent else f"{path}/{_id(ts)}"

    def whoami(self) -> dict:
        me = self._call("GET", "/me?$select=id,displayName,userPrincipalName")
        return {"user_id": member(me["id"]), "user": me.get("userPrincipalName"), "team": "Microsoft Teams"}

    def member(self, name: str) -> str | None:
        """The person with this work address, or None."""
        try:
            return member(self._call("GET", f"/users/{name}?$select=id")["id"])
        except HTTPError as e:
            if e.status in (400, 404):
                return None
            raise

    def own_dm(self, me: str) -> str:
        return SELF_CHAT

    def post(self, channel: str, text: str, thread_ts: str | None = None) -> str:
        """Post a message, in a channel's thread or, as a chat has none, in the chat."""
        shown, mentions = [], []
        for i, part in enumerate(MENTION_RE.split(text)):
            if i % 2:
                person = self._call("GET", f"/users/{user_id(part)}?$select=id,displayName")
                name = person.get("displayName") or "you"
                shown.append(f'<at id="{len(mentions)}">{html.escape(name)}</at>')
                mentions.append({"id": len(mentions), "mentionText": name, "mentioned": {"user": {
                    "id": person["id"], "displayName": name, "userIdentityType": "aadUser"}}})
                continue
            for words, url, bold in pieces(part):
                safe = html.escape(words).replace("\n", "<br>")
                shown.append(f'<a href="{html.escape(url)}">{safe}</a>' if url else f"<b>{safe}</b>" if bold else safe)
        path = self._messages_of(channel)
        if thread_ts and "/" in channel:
            path += f"/{_id(thread_ts)}/replies"
        return _ts(self._call("POST", path, {"body": {"contentType": "html", "content": "".join(shown)}, "mentions": mentions}))

    def react(self, channel: str, ts: str, emoji: str, on: bool = True) -> None:
        self._call("POST", f"{self._at(channel, ts)}/{'set' if on else 'unset'}Reaction", {"reactionType": EMOJI.get(emoji, "👀")})

    @staticmethod
    def _message(m: dict, thread_ts: str = "") -> dict:
        eyes: dict[str, list[str]] = {}
        for r in sorted(m.get("reactions") or [], key=lambda r: str(r.get("createdDateTime") or "")):
            who = ((r.get("user") or {}).get("user") or {}).get("id")
            if who:
                shown = str(r.get("reactionType") or "").rstrip("\ufe0f")
                eyes.setdefault(NAMES.get(shown, shown), []).append(member(who))
        sender = m.get("from") or {}
        who, replies = (sender.get("user") or {}).get("id"), [r for r in m.get("replies") or [] if not r.get("deletedDateTime")]
        return {"ts": _ts(m), "user": member(who) if who else "", "text": _text(m),
                "reactions": [{"name": name, "users": users} for name, users in eyes.items()],
                "latest_reply": max((_ts(r) for r in replies), key=float, default=None),
                **({"thread_ts": thread_ts} if thread_ts else {}), **({"bot_id": "app"} if sender.get("application") else {}),
                **({"subtype": m["messageType"]} if m.get("messageType") not in (None, "message") else {})}

    def _read(self, path: str, thread_ts: str = "") -> list[dict]:
        found = (self._call("GET", path) or {}).get("value") or []
        return sorted((self._message(m, thread_ts) for m in found if not m.get("deletedDateTime")), key=lambda m: float(m["ts"]))

    def history(self, channel: str, limit: int) -> list[dict]:
        expand = "&$expand=replies" if "/" in channel else ""
        return self._read(f"{self._messages_of(channel)}?$top={min(limit, PAGE)}{expand}")

    def message(self, channel: str, thread_ts: str, ts: str) -> dict | None:
        try:
            return self._message(self._call("GET", self._at(channel, ts)), thread_ts)
        except HTTPError as e:
            if e.status == 404:
                return None
            raise

    def replies(self, channel: str, thread_ts: str, after: str) -> list[dict]:
        if "/" not in channel:
            return []  # a chat has no threads
        path = f"{self._messages_of(channel)}/{_id(thread_ts)}/replies?$top={PAGE}"
        return [m for m in self._read(path, thread_ts) if float(m["ts"]) > float(after)]
