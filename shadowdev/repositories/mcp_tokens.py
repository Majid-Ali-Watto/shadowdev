"""Each developer's token for the read-only MCP server (routes/mcp.py). Only a hash of it is stored, as web
sessions keep theirs: the token is shown once, when it is made. One per developer; a new one replaces it."""
import hashlib
import hmac
import secrets
import time
from contextlib import closing

from .database import Database


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class McpTokenRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(self, user_id: int) -> str:
        """A new token for the developer, replacing their old one; returns the token (the only time it is kept whole)."""
        token = secrets.token_urlsafe(32)
        with closing(self.db.connect()) as conn, conn:
            conn.execute("DELETE FROM mcp_tokens WHERE user_id = ?", (user_id,))
            conn.execute("INSERT INTO mcp_tokens (token_hash, user_id, created) VALUES (?, ?, ?)",
                         (_hash(token), user_id, time.time()))
        return token

    def user_id(self, token: str) -> int | None:
        """The developer the token belongs to, or None: a wrong, revoked or replaced token."""
        digest = _hash(token)
        with closing(self.db.connect()) as conn:
            row = conn.execute("SELECT user_id, token_hash FROM mcp_tokens WHERE token_hash = ?", (digest,)).fetchone()
        if row and hmac.compare_digest(row["token_hash"].encode(), digest.encode()):
            return row["user_id"]
        return None

    def created(self, user_id: int) -> float | None:
        """When the developer's token was made; None when they have none."""
        with closing(self.db.connect()) as conn:
            row = conn.execute("SELECT created FROM mcp_tokens WHERE user_id = ?", (user_id,)).fetchone()
        return row["created"] if row else None

    def revoke(self, user_id: int) -> bool:
        """Delete the developer's token; True when there was one."""
        with closing(self.db.connect()) as conn, conn:
            return conn.execute("DELETE FROM mcp_tokens WHERE user_id = ?", (user_id,)).rowcount == 1
