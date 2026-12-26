"""Mattermost as the developer, with their personal access token, behind Slack's methods (clients/slack.py)."""
import re

from ..models.messenger import MATTERMOST_ID_RE, member, user_id
from .chat import pieces
from .refusals import guarded, key
from .rest import request_json

PAGE = 200  # posts read at once, replies among them
MENTION_RE = re.compile(r"<@(U[A-Z0-9]{26})>")
NAME_RE = re.compile(r"(?<![\w@/.])@([a-z0-9][a-z0-9._-]{0,63})", re.IGNORECASE)
EVERYONE_RE = re.compile(r"(?<!\w)@(?=\w)")
DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


def stamp(post: dict) -> str:
    """A post's timestamp as Slack's: seconds, compared as a number and unique, with the post's ID in its last digits."""
    at = int(post["create_at"])
    return f"{at // 1000}.{at % 1000:03d}{int(post['id'], 36):041d}"


def post_id(ts: str) -> str:
    number, found = int(ts.partition(".")[2][3:] or 0), ""
    while number:
        number, digit = divmod(number, 36)
        found = DIGITS[digit] + found
    return found.rjust(26, "0")


class Mattermost:
    def __init__(self, token: str, host: str):
        self._api = f"https://{host}/api/v4"
        self._host = host
        self._credential = key(token)
        self._headers = {"Authorization": f"Bearer {token}"}
        self._names: dict[str, str] = {}  # member -> username

    def _call(self, method: str, path: str, body=None):
        return guarded(self._credential, "Mattermost", request_json, method, self._api + path, self._headers, body, "Mattermost")

    def whoami(self) -> dict:
        me = self._call("GET", "/users/me")
        return {"user_id": member(me["id"]), "user": me["username"], "team": self._host}

    def member(self, name: str) -> str | None:
        """The member with this username, or None."""
        found = self._members([name])
        return found.get(name.lower())

    def _members(self, names: list[str]) -> dict[str, str]:
        people = self._call("POST", "/users/usernames", sorted({n.lower() for n in names})) if names else []
        self._names.update({member(p["id"]): p["username"] for p in people or []})
        return {p["username"].lower(): member(p["id"]) for p in people or []}

    def own_dm(self, me: str) -> str:
        return self._call("POST", "/channels/direct", [user_id(me)] * 2)["id"]

    # Writing

    def _markdown(self, text: str) -> str:
        """Slack's markup as Mattermost's: only the members named in it are mentioned."""
        unknown = {m for m in MENTION_RE.findall(text)} - set(self._names)
        if unknown:
            people = self._call("POST", "/users/ids", sorted(user_id(m) for m in unknown)) or []
            self._names.update({member(p["id"]): p["username"] for p in people})

        def safe(shown: str) -> str:  # a zero-width space keeps @all and @name of outside text from mentioning anyone
            return re.sub(r"([\\*_~`|\[\]()<>#])", r"\\\1", EVERYONE_RE.sub("@\u200b", shown))
        done = []
        for i, part in enumerate(MENTION_RE.split(text)):
            if i % 2:
                done.append(f"@{self._names[part]}" if part in self._names else "")
            else:
                done += [url if url and shown == url else f"[{safe(shown)}](<{url}>)" if url else f"**{safe(shown)}**" if bold
                         else safe(shown) for shown, url, bold in pieces(part)]
        return "".join(done)

    def post(self, channel: str, text: str, thread_ts: str | None = None) -> str:
        channel = channel if MATTERMOST_ID_RE.fullmatch(channel) else self.own_dm(channel)  # a member: their own conversation
        return stamp(self._call("POST", "/posts", {"channel_id": channel, "message": self._markdown(text),
                                                   **({"root_id": post_id(thread_ts)} if thread_ts else {})}))

    def react(self, channel: str, ts: str, emoji: str, on: bool = True) -> None:
        me = user_id(self.whoami()["user_id"])
        if on:
            self._call("POST", "/reactions", {"user_id": me, "post_id": post_id(ts), "emoji_name": emoji})
        else:
            self._call("DELETE", f"/users/{me}/posts/{post_id(ts)}/reactions/{emoji}")

    # Reading

    def _messages(self, posts: list[dict]) -> list[dict]:
        """Posts as Slack's messages, oldest first, with the @names in them as mentions."""
        posts = [p for p in posts if not p.get("delete_at")]
        members = self._members(NAME_RE.findall("\n".join(str(p.get("message") or "") for p in posts)))

        def mention(match: re.Match) -> str:
            name = match.group(1)
            found = members.get(name.lower()) or members.get(name.lower().rstrip("._-"))  # "@sara." ends a sentence
            return f"<@{found}>" if found else match.group(0)
        stamps = {p["id"]: stamp(p) for p in posts}
        newest: dict[str, str] = {}
        for p in posts:
            if p.get("root_id"):
                newest[p["root_id"]] = max(newest.get(p["root_id"], "0"), stamps[p["id"]], key=float)
        messages = []
        for p in sorted(posts, key=lambda p: p["create_at"]):
            props, eyes = p.get("props") or {}, {}
            for r in sorted((p.get("metadata") or {}).get("reactions") or [], key=lambda r: r.get("create_at") or 0):
                eyes.setdefault(r["emoji_name"], []).append(member(r["user_id"]))
            messages.append({
                "ts": stamps[p["id"]], "user": member(p["user_id"]), "text": NAME_RE.sub(mention, str(p.get("message") or "")),
                "id": p["id"], "root": p.get("root_id") or "", "latest_reply": newest.get(p["id"]),
                "reactions": [{"name": name, "users": users} for name, users in eyes.items()],
                **({"subtype": p["type"]} if p.get("type") else {}),
                **({"bot_id": "bot"} if str(props.get("from_bot") or props.get("from_webhook") or "") == "true" else {})})
        roots = {m["id"]: m["ts"] for m in messages}
        for m in messages:
            if m["root"] in roots:
                m["thread_ts"] = roots[m["root"]]
        return messages

    def history(self, channel: str, limit: int) -> list[dict]:
        found = self._call("GET", f"/channels/{channel}/posts?per_page={PAGE}") or {}
        return [m for m in self._messages(list((found.get("posts") or {}).values())) if not m["root"]][-limit:]

    def _thread(self, ts: str) -> list[dict]:
        return self._messages(list(((self._call("GET", f"/posts/{post_id(ts)}/thread") or {}).get("posts") or {}).values()))

    def message(self, channel: str, thread_ts: str, ts: str) -> dict | None:
        return next((m for m in self._thread(thread_ts) if m["ts"] == ts), None)

    def replies(self, channel: str, thread_ts: str, after: str) -> list[dict]:
        return [m for m in self._thread(thread_ts) if m["root"] and float(m["ts"]) > float(after)]
