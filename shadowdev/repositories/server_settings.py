"""The server's own settings (models/server.py), by name. Every value is stored encrypted."""
from contextlib import closing

from .database import Database


class ServerSettingsRepository:
    def __init__(self, db: Database):
        self.db = db

    def all(self) -> dict[str, str]:
        with closing(self.db.connect()) as conn:
            return {row["name"]: self.db.decrypt(row["value"]) for row in conn.execute("SELECT name, value FROM server_settings")}

    def save(self, values: dict[str, str]) -> None:
        """Set each of these; an empty value removes the setting, which is its default then."""
        with closing(self.db.connect()) as conn, conn:
            for name, value in values.items():
                if value:
                    conn.execute("INSERT INTO server_settings (name, value) VALUES (?, ?) ON CONFLICT (name) DO UPDATE SET "
                                 "value = excluded.value", (name, self.db.encrypt(value)))
                else:
                    conn.execute("DELETE FROM server_settings WHERE name = ?", (name,))
