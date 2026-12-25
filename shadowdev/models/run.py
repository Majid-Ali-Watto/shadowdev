"""Which of a developer's runs Recent runs shows: a search, filters and a page, and the page found."""
from dataclasses import dataclass, field, replace
from urllib.parse import urlencode

PAGE_SIZE = 20
MAX_SEARCH = 100  # characters of a search; more is cut off
ACTIVE = ("queued", "running", "stopping")  # a run in one of these can't be deleted
RETRYABLE = ("failed", "stopped")  # a run that ended in one of these can be queued again from Recent runs

# The status filter: its value, label, and the statuses it shows.
STATUSES = {
    "active": ("Queued or running", ACTIVE),
    "needs": ("Needs you", ("question", "failed")),
    "question": ("Asking you", ("question",)),
    "waiting": ("Waiting for the reporter", ("waiting",)),
    "done": ("Done", ("done",)),
    "failed": ("Failed", ("failed",)),
    "stopped": ("Stopped", ("stopped",)),
    "skipped": ("Skipped", ("skipped",)),
}
KINDS = {"issue": "Jira issues", "pr": "Pull requests"}  # a run's issue_key is "MAR-1" or "acme/fe#12"

# How far a running run is, for its progress bar: each phase, and how the names of the steps it
# times (automation/timing.Timings.step, kept as the run's `step`) start. Work on a PR goes through
# some of them only.
PHASES = (
    ("Checking", ("Jira and GitHub checks", "earlier branches", "base branches", "Jira status", "CI output", "diff")),
    ("Cloning", ("clone ", "Jira attachments", "instructions from")),
    ("Analysing", ("Claude model choice", "Claude analysis", "Jira questions", "Jira analysis")),
    ("Changing", ("Claude change", "Claude resolves", "Claude review")),
    ("Testing", ("test ", "Claude fix", "Claude self-review", "Claude regression", "regression tests")),
    ("Publishing", ("commit", "open PR", "Jira: PRs", "Slack review", "Jira PR links", "answer and resolve")),
)


def phase(step: str) -> tuple[int, str] | None:
    """(1-based number, name) of the phase the step is part of; None for a step of none."""
    for number, (name, starts) in enumerate(PHASES, 1):
        if step.startswith(starts):
            return number, name
    return None


@dataclass(frozen=True)
class RunFilter:
    text: str = ""     # found in the issue key, the message or the developer's note
    status: str = ""   # a key of STATUSES, or "" for all
    project: str = ""  # a project's name as the run keeps it, or "" for all
    kind: str = ""     # a key of KINDS, or "" for both
    page: int = 1

    @classmethod
    def of(cls, text: str = "", status: str = "", project: str = "", kind: str = "", page: str = "") -> "RunFilter":
        """From what the address says; anything unknown is left out rather than refused."""
        number = int(page) if len(page) < 6 and page.isascii() and page.isdigit() else 0  # isdigit() alone takes "²"
        return cls(text.strip()[:MAX_SEARCH], status if status in STATUSES else "", project.strip()[:200],
                   kind if kind in KINDS else "", number if 0 < number < 10_000 else 1)

    def query(self, **changes) -> str:
        """This filter (with `changes`) as the query of the Recent runs tab's address, without the defaults."""
        f = replace(self, **changes)
        return urlencode({k: v for k, v in (("tab", "recent"), ("q", f.text), ("status", f.status),
                                            ("project", f.project), ("kind", f.kind), ("page", f.page)) if v and v != 1})


@dataclass(frozen=True)
class RunPage:
    rows: list
    total: int  # how many runs the filter finds
    filter: RunFilter  # its page is within the pages there are
    projects: list[str] = field(default_factory=list)  # the projects of all the developer's runs, to filter by
    queued: int = 0  # how many of all the developer's runs are queued

    @property
    def pages(self) -> int:
        return max(1, -(-self.total // PAGE_SIZE))
