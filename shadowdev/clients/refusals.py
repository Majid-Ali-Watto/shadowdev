"""Credentials a platform refused, so they are not sent again and again. Every client reports what
happens to its credential: GitHub and Jira a 401, Slack its auth errors, Atlassian a refused grant,
and a run Claude's (services/run_queue.py). A credential is blocked once it was refused its developer's
Limits.token_retries times in a row, or is still refused Limits.token_retry_minutes after the first
refusal. From then on it is never sent (`check` raises, like a 401, without asking the platform)
until the developer saves it again (`forgive`). An answer that accepts it starts the count over.

A credential is known by `key`: a hash of a token, never the token itself, or "jira:<account id>"
for a Jira account, whose tokens rotate. The services' AccountGuard (services/account_checks.py)
says each one's limits, keeps the accounts' `lost` flags (so blocks hold across restarts) and tells
the developer once a credential is blocked."""
import hashlib
import logging
import threading
import time
from collections.abc import Callable

from .rest import HTTPError

log = logging.getLogger("shadowdev")

RETRIES = 3  # Limits.token_retries' default
SECONDS = 3600  # Limits.token_retry_minutes' default


def key(token: str) -> str:
    """Stands for a token in what is kept and logged: a hash, never the token itself."""
    return hashlib.sha256(token.encode()).hexdigest()[:32]


class Refusals:
    def __init__(self):
        self._lock = threading.Lock()
        self._blocked: set[str] = set()
        self._refused: dict[str, tuple[int, float]] = {}  # key -> (refusals in a row, when the first was)
        self._limits: Callable[[str], tuple[int, float]] = lambda k: (RETRIES, SECONDS)
        self._on_blocked: Callable[[str], None] = lambda k: None

    def configure(self, limits: Callable[[str], tuple[int, float]], on_blocked: Callable[[str], None],
                  blocked=()) -> None:
        """Start over with these: `limits(key)` gives (refusals, seconds); `on_blocked(key)` is told
        each credential blocked; `blocked`, the keys blocked already (the accounts marked lost)."""
        with self._lock:
            self._limits, self._on_blocked = limits, on_blocked
            self._blocked, self._refused = set(blocked), {}

    def blocked(self, credential: str) -> bool:
        return credential in self._blocked

    def check(self, credential: str, platform: str) -> None:
        """Raises HTTPError 401, without asking `platform`, when the credential is blocked."""
        if credential in self._blocked:
            raise HTTPError(f"{platform}: not sent: it refused this token before; save a new one under Accounts", 401)

    def refused(self, credential: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        try:
            retries, seconds = self._limits(credential)
        except Exception:
            log.exception("could not read the limits for a refused token; using the defaults")
            retries, seconds = RETRIES, SECONDS
        with self._lock:
            if credential in self._blocked:
                return
            count, first = self._refused.get(credential, (0, now))
            count += 1
            block = count >= retries or now - first >= seconds
            if block:
                self._blocked.add(credential)
                self._refused.pop(credential, None)
            else:
                self._refused[credential] = (count, first)
        if block:
            log.warning("a token was refused %d time(s) in %.0f min: it is not sent again until it is saved again",
                        count, (now - first) / 60)
            try:
                self._on_blocked(credential)
            except Exception:
                log.exception("could not record a blocked token")

    def accepted(self, credential: str) -> None:
        """The platform took the credential: its refusals so far are forgotten."""
        if credential in self._refused:  # read without the lock: the common case, nothing refused, stays cheap
            with self._lock:
                self._refused.pop(credential, None)

    def forgive(self, credential: str) -> None:
        """The developer saved the credential again: it may be sent, and its count starts over."""
        with self._lock:
            self._blocked.discard(credential)
            self._refused.pop(credential, None)


REFUSALS = Refusals()


def guarded(credential: str | None, platform: str, call: Callable, *args, **kwargs):
    """`call(*args, **kwargs)`, a request with the credential, unless it is blocked; a 401 is counted
    as a refusal, an answer as an acceptance. `credential` None: not guarded."""
    if credential is None:
        return call(*args, **kwargs)
    REFUSALS.check(credential, platform)
    try:
        result = call(*args, **kwargs)
    except HTTPError as e:
        if e.status == 401:
            REFUSALS.refused(credential)
        raise
    REFUSALS.accepted(credential)
    return result
