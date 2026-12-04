"""The audit export (`python -m shadowdev audit`): who ran what, with which accounts, how it ended and what it
cost, for every developer's kept runs, as CSV or JSON on standard output. It is a command on the server, not
a page: whoever can run it can read the database already, and no developer's runs are shown to another
developer. A run's log, its note and the activity lists are not in it."""
import csv
import json
import sys
import time
from datetime import datetime
from typing import TextIO

from .repositories.runs import RunRepository

COLUMNS = ("run", "updated", "developer", "project", "issues", "status", "message", "model", "accounts", "seconds",
           "cost_dollars", "claude_turns")


def since_of(day: str) -> float:
    """Midnight (this machine's time) at the start of `day`, "YYYY-MM-DD"; "" for all runs. Raises ValueError."""
    return datetime.strptime(day, "%Y-%m-%d").timestamp() if day else 0.0


def entries(runs: RunRepository, since: float = 0) -> list[dict]:
    """One entry per kept run updated since `since`, oldest first. Its message is one line of at most 500
    characters."""
    return [{"run": r["id"], "updated": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["updated"])),
             "developer": r["developer"], "project": r["project"], "issues": r["issue_key"], "status": r["status"],
             "message": " ".join(r["message"].split())[:500], "model": r["model"], "accounts": r["accounts"],
             "seconds": round(r["seconds"], 1), "cost_dollars": round(r["cost"], 4), "claude_turns": r["turns"]}
            for r in runs.audit(since)]


def _safe(value):
    """A text a spreadsheet would run as a formula (it starts with = + - @, a tab or a return) is made plain."""
    return "'" + value if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def write(found: list[dict], way: str = "csv", out: TextIO = sys.stdout) -> None:
    """The entries as CSV (with a header) or as a JSON list."""
    if way == "json":
        json.dump(found, out, indent=1)
        out.write("\n")
        return
    writer = csv.DictWriter(out, COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows({k: _safe(v) for k, v in entry.items()} for entry in found)
