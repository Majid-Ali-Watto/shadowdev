"""The messages developers wrote to themselves in Slack for ShadowDev (services/slack_commands.py) and how each ended:
shown to their developer on the Slack commands tab, counted in the metrics."""
import time
from contextlib import closing
from dataclasses import replace

from ..models.command import CommandFilter, CommandPage
from ..models.run import PAGE_SIZE
from .database import Database

KEPT_COMMANDS = 100  # per developer; older ones are dropped
MAX_TEXT = 500  # of what the developer wrote, and of the answer to it (clipped)
MAX_REPLY = 1300


class CommandLog:
    def __init__(self, db: Database):
        self.db = db

    def add(self, user_id: int, ts: str, kind: str, text: str) -> int:
        """A message that was read and is being worked on."""
        now = time.time()
        with closing(self.db.connect()) as conn, conn:
            conn.execute("DELETE FROM slack_commands WHERE user_id = ? AND id NOT IN "
                         "(SELECT id FROM slack_commands WHERE user_id = ? ORDER BY id DESC LIMIT ?)",
                         (user_id, user_id, KEPT_COMMANDS - 1))
            return conn.execute(
                "INSERT INTO slack_commands (user_id, ts, kind, text, status, at, updated) VALUES (?, ?, ?, ?, 'working', ?, ?)",
                (user_id, ts, kind, text.strip()[:MAX_TEXT], now, now)).lastrowid

    def finish(self, command_id: int, kind: str, status: str, reply: str, reply_ts: str = "") -> None:
        """`kind`: what it turned out to be (work, review or question); `status`: done, refused or failed;
        `reply_ts`: the answer's timestamp in Slack."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE slack_commands SET kind = ?, status = ?, reply = ?, reply_ts = ?, updated = ? WHERE id = ?",
                         (kind, status, reply[:MAX_REPLY], reply_ts, time.time(), command_id))

    def threads(self, user_id: int) -> tuple[set[str], set[str]]:
        """(the timestamps of the developer's kept messages, those of the answers to them): the conversations to
        read replies in, and the answers that are not the developer's own words."""
        with closing(self.db.connect()) as conn:
            rows = conn.execute("SELECT ts, reply_ts FROM slack_commands WHERE user_id = ?", (user_id,)).fetchall()
        return {r[0] for r in rows}, {r[1] for r in rows if r[1]}

    def interrupted(self) -> None:
        """At start: the ones a stopped server was still working on will not be finished."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE slack_commands SET status = 'interrupted', reply = 'The server stopped before it finished.', "
                         "updated = ? WHERE status = 'working'", (time.time(),))

    def search(self, user_id: int, command_filter: CommandFilter) -> CommandPage:
        """The developer's own commands the filter finds, newest first, one page of them. A page past the last gives the last."""
        f = command_filter
        where, args = ["user_id = ?"], [user_id]
        if f.text:
            like = "%" + f.text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(text LIKE ? ESCAPE '\\' OR reply LIKE ? ESCAPE '\\')")
            args += [like] * 2
        for column, value in (("status", f.status), ("kind", f.kind)):
            if value:
                where.append(f"{column} = ?")
                args.append(value)
        sql_where = " AND ".join(where)  # only the fixed conditions above; every value is a parameter
        with closing(self.db.connect()) as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM slack_commands WHERE {sql_where}", args).fetchone()[0]  # noqa: S608
            f = replace(f, page=min(f.page, max(1, -(-total // PAGE_SIZE))))
            rows = [dict(r) for r in conn.execute(
                f"SELECT at, kind, text, status, reply FROM slack_commands WHERE {sql_where} "  # noqa: S608
                "ORDER BY id DESC LIMIT ? OFFSET ?", (*args, PAGE_SIZE, (f.page - 1) * PAGE_SIZE))]
        return CommandPage(rows, total, f)

    def statistics(self) -> dict[tuple[str, str], int]:
        """Of every developer's kept commands: how many per (kind, status). Counts only: nothing of what was written."""
        with closing(self.db.connect()) as conn:
            return {(r[0], r[1]): r[2] for r in conn.execute(
                "SELECT kind, status, COUNT(*) FROM slack_commands GROUP BY kind, status")}
