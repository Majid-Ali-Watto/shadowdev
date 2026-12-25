"""What each Claude account's requests cost per day, as Claude reports it, and the developer's cap on it
(claude_accounts.daily_cap). Kept apart from the runs, so deleting runs doesn't make room under the cap."""
from contextlib import closing

from .database import Database


class SpendRepository:
    def __init__(self, db: Database):
        self.db = db

    def add(self, config_key: str, day: str, cost: float) -> None:
        with closing(self.db.connect()) as conn, conn:
            conn.execute("INSERT INTO claude_spend (claude_account_id, day, cost) "
                         "SELECT id, ?, ? FROM claude_accounts WHERE config_key = ? "
                         "ON CONFLICT (claude_account_id, day) DO UPDATE SET cost = cost + excluded.cost", (day, cost, config_key))

    def on(self, config_key: str, day: str) -> tuple[float, float]:
        """(what the account spent that day, its daily cap: 0 for none), in US dollars."""
        with closing(self.db.connect()) as conn:
            row = conn.execute("SELECT COALESCE(s.cost, 0), a.daily_cap FROM claude_accounts a LEFT JOIN claude_spend s "
                               "ON s.claude_account_id = a.id AND s.day = ? WHERE a.config_key = ?", (day, config_key)).fetchone()
        return (row[0], row[1]) if row else (0.0, 0.0)
