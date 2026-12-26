"""Chat platforms ShadowDev only writes to, through an incoming webhook: Microsoft Teams (Workflows), Discord and
Google Chat. A webhook's address is a secret like a token: whoever has it can post, so it is never shown, logged
or put in an error. Messages are given in Slack's markup (*bold*, <url|text>, &lt;), as clients/slack.py makes
them, and turned into each platform's own, with nothing in the text able to mention or link anyone."""
import re

from ..models.chat import NAMES, kind_of
from .refusals import guarded, key
from .rest import HTTPError, request_json

LIMITS = {"teams": 20_000, "discord": 1900, "google": 3800}  # characters of a message, below each one's own limit
GONE = (401, 404, 410)  # the webhook was removed or its key changed: counted as a refused token
PIECE_RE = re.compile(r"<(https://[^|>\s]+)(?:\|([^>]*))?>|(?<![\w*])\*([^*\n]+)\*(?![\w*])")
SUPPRESS_EMBEDS = 4  # Discord: no previews of the links


def _plain(text: str) -> str:
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def pieces(text: str) -> list[tuple[str, str, bool]]:
    """Slack markup as [(text, the address it links to or "", bold)], unescaped."""
    found, at = [], 0
    for m in PIECE_RE.finditer(text):
        found.append((_plain(text[at:m.start()]), "", False))
        url, shown, bold = m.groups()
        found.append((_plain(bold), "", True) if bold else (_plain(shown or url), _plain(url), False))
        at = m.end()
    return [p for p in [*found, (_plain(text[at:]), "", False)] if p[0]]


def _teams(text: str) -> dict:
    """An adaptive card of text runs, which show text as it is: no markdown to break out of."""
    body = []
    for i, line in enumerate(text.split("\n")):
        runs = [{"type": "TextRun", "text": shown, **({"weight": "Bolder"} if bold else {}),
                 **({"color": "Accent", "selectAction": {"type": "Action.OpenUrl", "url": url}} if url else {})}
                for shown, url, bold in pieces(line)]
        body.append({"type": "RichTextBlock", "spacing": "Small" if i else "None", "inlines": runs or [{"type": "TextRun", "text": " "}]})
    return {"type": "message", "attachments": [{
        "contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None,
        "content": {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.2",
                    "msteams": {"width": "Full"}, "body": body}}]}


def _discord(text: str) -> dict:
    def safe(shown: str) -> str:
        return re.sub(r"([\\*_~`|\[\]()<>#])", r"\\\1", shown)
    parts = [url if url and shown == url else f"[{safe(shown)}](<{url}>)" if url else f"**{safe(shown)}**" if bold else safe(shown)
             for shown, url, bold in pieces(text)]
    return {"content": "".join(parts), "allowed_mentions": {"parse": []}, "flags": SUPPRESS_EMBEDS}


def _google(text: str) -> dict:
    def safe(shown: str) -> str:
        return shown.replace("<", "‹").replace(">", "›")  # <users/all> would mention everyone
    parts = [f"<{url}|{safe(shown).replace('|', '/')}>" if url else f"*{safe(shown)}*" if bold else safe(shown)
             for shown, url, bold in pieces(text)]
    return {"text": "".join(parts)}


PAYLOADS = {"teams": _teams, "discord": _discord, "google": _google}


class Webhook:
    """One incoming webhook of a chat platform."""

    def __init__(self, url: str):
        self.kind = kind_of(url)
        if not self.kind:
            raise HTTPError("not a Teams, Discord or Google Chat webhook", 400)
        self.name = NAMES[self.kind]
        self._url = url

    def post(self, text: str) -> None:
        """Post `text` (Slack markup), cut at a line when it is over the platform's limit."""
        limit = LIMITS[self.kind]
        if len(text) > limit:
            text = text[:limit].rpartition("\n")[0] or _plain(text[:limit])
            text += "\n…"
        payload = PAYLOADS[self.kind](text)

        def call() -> None:
            try:
                request_json("POST", self._url, {}, payload, self.name)
            except ValueError:
                pass  # an answer that is not JSON: it was posted
            except HTTPError as e:  # its message has the address, which is a secret
                raise HTTPError(f"{self.name} answered {e.status or 'nothing'}", 401 if e.status in GONE else e.status) from None
        guarded(key(self._url), self.name, call)
