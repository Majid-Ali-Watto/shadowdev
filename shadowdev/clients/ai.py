"""An OpenAI-compatible chat API (models/ai.py), as one developer with their key."""
import re

from .refusals import guarded, key
from .rest import HTTPError, request

# How some say the key is wrong with a 400 or 403; a 401 says it by itself.
BAD_KEY_RE = re.compile(r"api[ _-]?key (?:not valid|is invalid)|(?:invalid|incorrect) api[ _-]?key|API_KEY_INVALID", re.IGNORECASE)
NO_CREDIT_RE = re.compile(r"insufficient_quota|insufficient balance|exceeded your current quota|billing", re.IGNORECASE)
TOO_LONG_RE = re.compile(r"context_length|context length|context window|too many tokens|maximum.{0,20}tokens|prompt is too long|"
                         r"input.{0,20}too long|exceeds.{0,40}(?:tokens|context)", re.IGNORECASE)


class NoCredit(RuntimeError):
    """The account has no credit left: trying again soon doesn't help."""


class TooLong(RuntimeError):
    """The conversation is longer than the model takes."""


class ChatAPI:
    def __init__(self, name: str, url: str, token: str, credential: str):
        self.name = name
        self._url = f"{url.rstrip('/')}/chat/completions"
        self._token = token
        self._credential = key(credential)  # one it keeps refusing is not sent again (refusals.py)

    def complete(self, body: dict, timeout: int) -> dict:
        """One request, not repeated here. Raises HTTPError (401 for a refused key), NoCredit or TooLong."""
        def call():
            try:
                return request("POST", self._url, {"Authorization": f"Bearer {self._token}"}, body, self.name, timeout, attempts=1)[0]
            except HTTPError as e:
                text = str(e).replace(self._token, "…") if self._token else str(e)
                if e.status == 402 or (e.status in (403, 429) and NO_CREDIT_RE.search(text)):
                    raise NoCredit(f"{self.name}: the account has no credit or quota left: {text}") from None
                if e.status in (400, 413) and TOO_LONG_RE.search(text):
                    raise TooLong(text) from None
                status = 401 if e.status in (400, 403) and BAD_KEY_RE.search(text) else e.status
                raise HTTPError(text, status, e.retry_after) from None
        found = guarded(self._credential, self.name, call)
        if not isinstance(found, dict):
            raise HTTPError(f"{self.name} did not answer as a chat API does", 502)
        return found
