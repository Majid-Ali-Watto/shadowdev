"""Which of a developer's Slack commands the Slack commands tab shows: a search, filters and a page, and the page found."""
from dataclasses import dataclass, replace
from urllib.parse import urlencode

from .run import MAX_SEARCH, PAGE_SIZE

STATUSES = {"working": "Working", "done": "Done", "refused": "Refused", "failed": "Failed", "interrupted": "Interrupted"}
KINDS = {"work": "Work", "review": "Review", "move": "Move", "question": "Question"}


@dataclass(frozen=True)
class CommandFilter:
    text: str = ""    # found in what they wrote and in the answer
    status: str = ""  # a key of STATUSES, or "" for all
    kind: str = ""    # a key of KINDS, or "" for all
    page: int = 1

    @classmethod
    def of(cls, text: str = "", status: str = "", kind: str = "", page: str = "") -> "CommandFilter":
        """From what the address says; anything unknown is left out rather than refused."""
        number = int(page) if len(page) < 6 and page.isascii() and page.isdigit() else 0
        return cls(text.strip()[:MAX_SEARCH], status if status in STATUSES else "", kind if kind in KINDS else "",
                   number if 0 < number < 10_000 else 1)

    def query(self, **changes) -> str:
        """This filter (with `changes`) as the query of the Slack commands tab's address, without the defaults."""
        f = replace(self, **changes)
        return urlencode({k: v for k, v in (("tab", "commands"), ("cq", f.text), ("cstatus", f.status),
                                            ("ckind", f.kind), ("cpage", f.page)) if v and v != 1})


@dataclass(frozen=True)
class CommandPage:
    rows: list
    total: int  # how many commands the filter finds
    filter: CommandFilter  # its page is within the pages there are

    @property
    def pages(self) -> int:
        return max(1, -(-self.total // PAGE_SIZE))
