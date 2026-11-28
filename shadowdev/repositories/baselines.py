"""Baseline test results (automation/verify.Baselines), kept across restarts: whether the tests of an
untouched base commit passed, the reports they wrote and the tests that failed. Never code, nor output."""
import json
import time
from contextlib import closing

from .database import Database

KEPT = 64  # results kept, the most recently used
KEPT_SECONDS = 30 * 24 * 3600  # and none older than this: base branches move on


class BaselineRepository:
    def __init__(self, db: Database):
        self.db = db

    def load(self, key: str) -> dict | None:
        with closing(self.db.connect()) as conn, conn:
            row = conn.execute("UPDATE baselines SET used = ? WHERE key = ? RETURNING result", (time.time(), key)).fetchone()
        return json.loads(row[0]) if row else None

    def save(self, key: str, result: dict) -> None:
        now = time.time()
        with closing(self.db.connect()) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO baselines (key, result, used) VALUES (?, ?, ?)", (key, json.dumps(result), now))
            conn.execute("DELETE FROM baselines WHERE used < ? OR key NOT IN "
                         "(SELECT key FROM baselines ORDER BY used DESC LIMIT ?)", (now - KEPT_SECONDS, KEPT))
