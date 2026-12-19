"""Each developer's token for the read-only MCP server (routes/mcp.py). Only a hash of it is stored, as web
sessions keep theirs: the token is shown once, when it is made. One per developer; a new one replaces it.
A token expires after the days the developer chose (DAYS; DEFAULT_DAYS when they chose none). Tokens made
before expiry existed have no expiry (expires 0) and keep working until they are replaced or revoked."""
import hashlib
import hmac
import secrets
import time
from contextlib import closing

from .database import Database

DAYS = (30, 90, 365)  # the durations the Accounts tab offers
DEFAULT_DAYS = 90


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class McpTokenRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(self, user_id: int, days: int = DEFAULT_DAYS) -> str:
        """A new token for the developer, replacing their old one, valid for `days`; returns the token (the only
        time it is kept whole). `days` is one of DAYS: the service checks it."""
        token = secrets.token_urlsafe(32)
        now = time.time()
        with closing(self.db.connect()) as conn, conn:
            conn.execute("DELETE FROM mcp_tokens WHERE user_id = ?", (user_id,))
            conn.execute("INSERT INTO mcp_tokens (token_hash, user_id, created, expires) VALUES (?, ?, ?, ?)",
                         (_hash(token), user_id, now, now + days * 86400))
        return token

    def user_id(self, token: str) -> int | None:
        """The developer the token belongs to, or None: a wrong, revoked, replaced or expired token."""
        digest = _hash(token)
        with closing(self.db.connect()) as conn:
            row = conn.execute("SELECT user_id, token_hash, expires FROM mcp_tokens WHERE token_hash = ?",
                               (digest,)).fetchone()
        if not row or not hmac.compare_digest(row["token_hash"].encode(), digest.encode()):
            return None
        if row["expires"] and row["expires"] <= time.time():
            return None
        return row["user_id"]

    def created(self, user_id: int) -> float | None:
        """When the developer's token was made; None when they have none."""
        with closing(self.db.connect()) as conn:
            row = conn.execute("SELECT created FROM mcp_tokens WHERE user_id = ?", (user_id,)).fetchone()
        return row["created"] if row else None

    def expires(self, user_id: int) -> float:
        """When the developer's token stops working; 0 when it has no expiry or they have none."""
        with closing(self.db.connect()) as conn:
            row = conn.execute("SELECT expires FROM mcp_tokens WHERE user_id = ?", (user_id,)).fetchone()
        return row["expires"] if row else 0

    def revoke(self, user_id: int) -> bool:
        """Delete the developer's token; True when there was one."""
        with closing(self.db.connect()) as conn, conn:
            return conn.execute("DELETE FROM mcp_tokens WHERE user_id = ?", (user_id,)).rowcount == 1
