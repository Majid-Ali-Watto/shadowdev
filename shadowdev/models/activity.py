"""Which of a developer's activity the Activity tab shows: a search, filters and a page, and the page found."""
from dataclasses import dataclass, replace
from urllib.parse import urlencode

from .run import MAX_SEARCH

ACTIVITY_PAGE = 25  # entries on a page of the Activity tab

# The type filter: its label, and the SQL patterns (LIKE) an entry's action matches any of. Fixed text, never from a request.
TYPES = {
    "signin": ("Sign-ins", ("Signed in",)),
    "accounts": ("Accounts and tokens", ("%account%", "%token%")),
    "projects": ("Projects", ("%project%",)),
    "settings": ("Settings", ("Paused automation", "Resumed automation", "Changed timing%", "Sent a test%")),
}
PERIODS = {"day": ("Last 24 hours", 86_400), "week": ("Last 7 days", 7 * 86_400), "month": ("Last 30 days", 30 * 86_400)}


@dataclass(frozen=True)
class ActivityFilter:
    text: str = ""    # found in what was done and its detail
    kind: str = ""    # a key of TYPES, or "" for all
    period: str = ""  # a key of PERIODS, or "" for any time
    page: int = 1

    @classmethod
    def of(cls, text: str = "", kind: str = "", period: str = "", page: str = "") -> "ActivityFilter":
        """From what the address says; anything unknown is left out rather than refused."""
        number = int(page) if len(page) < 6 and page.isascii() and page.isdigit() else 0
        return cls(text.strip()[:MAX_SEARCH], kind if kind in TYPES else "", period if period in PERIODS else "",
                   number if 0 < number < 10_000 else 1)

    def query(self, **changes) -> str:
        """This filter (with `changes`) as the query of the Activity tab's address, without the defaults."""
        f = replace(self, **changes)
        return urlencode({k: v for k, v in (("tab", "activity"), ("aq", f.text), ("atype", f.kind), ("aperiod", f.period),
                                            ("activity_page", f.page)) if v and v != 1})


@dataclass(frozen=True)
class ActivityPage:
    rows: list  # (when, what, detail), newest first
    total: int  # how many entries the filter finds
    filter: ActivityFilter  # its page is within the pages there are

    @property
    def pages(self) -> int:
        return max(1, -(-self.total // ACTIVITY_PAGE))
