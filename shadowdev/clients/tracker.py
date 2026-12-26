"""What the clients of the issue trackers beside Jira share (models/tracker.py). They have the methods of clients/jira.py
and answer in Jira's shapes, so a run knows one: an issue is {fields: {summary, description, issuetype, status, assignee:
{accountId}, comment: {comments}, …}}. Comments are written in Jira's markup and turned into the tracker's own."""
import html
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from ..models.issue import RUN_COMMENT_STARTS
from ..models.tracker import NAMES, Tracker, name_of
from .jira import Jira
from .refusals import guarded
from .rest import HTTPError, download, request_json

MENTION_RE = re.compile(r"\[~accountid:([^\]]+)\]")
LINK_RE = re.compile(r"\[([^|\]\n]+)\|(https://[^\]\s]+)\]")
BUG_RE = re.compile(r"\bbug\b|\bdefect\b", re.IGNORECASE)
START_WITHIN = 80  # letters before a run's words in a comment of its own: the name of who it asks


def markdown(text: str, mention: Callable[[str], str] = lambda account_id: "") -> str:
    """Jira's markup, as far as a run writes it (tables, links, bold, numbered lines, mentions), as Markdown."""
    lines = []
    for line in text.split("\n"):
        if line.startswith("||"):
            cells = line.strip("|").split("||")
            lines += [f"| {' | '.join(cells)} |", "|" + " --- |" * len(cells)]
            continue
        lines.append(re.sub(r"^# ", "1. ", line))
    text = LINK_RE.sub(r"[\1](\2)", MENTION_RE.sub(lambda m: mention(m[1]), "\n".join(lines)))
    return re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"**\1**", text).strip()


def _letters(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).lower()


STARTS = {_letters(start): start for start in RUN_COMMENT_STARTS}


def as_run(text: str) -> str:
    """A comment read back: one that a run wrote starts again as Jira's does (models/issue.by_run), which the tracker's own
    markup and the name of who was asked had changed."""
    said = _letters(text[:400])
    start = next((start for letters, start in STARTS.items() if 0 <= said.find(letters) <= START_WITHIN), None)
    return text if not start or text.startswith(start) else f"{start}\n{text}"


def plain(text: str) -> str:
    """HTML as plain text."""
    text = re.sub(r"<br\s*/?>|</(?:p|div|li|tr|h[1-6])>", "\n", re.sub(r"<li[^>]*>", "- ", text))
    return re.sub(r"\n{3,}", "\n\n", html.unescape(re.sub(r"<[^>]*>", "", text)).replace("\xa0", " ")).strip()


def jira_time(at: str | None) -> str:
    """An ISO time as Jira writes it."""
    try:
        return datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", str(at))).strftime("%Y-%m-%dT%H:%M:%S.%f%z")
    except ValueError:
        return ""


def since(minutes: int) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


class TrackerClient:
    """One site of a tracker, acting as one developer through their OAuth grant."""
    move_along = Jira.move_along

    def __init__(self, site: Tracker, access_token: Callable[[], str], credential: str | None = None):
        self.site = site
        self._access_token, self._credential = access_token, credential
        self._files: list[tuple[str, dict]] = []  # of the issues read: (address, headers), found by their number from 1
        self._known_me: dict | None = None

    # A subclass says these, and get_issue, project_statuses, search, transitions, transition

    def _who(self) -> dict:
        """The account the token belongs to: {id, login, name, email}."""
        raise NotImplementedError

    def is_member(self) -> bool:
        """Whether the account belongs to the site's organization: only its people may sign in."""
        raise NotImplementedError

    def _api(self) -> str:
        raise NotImplementedError

    def _mention(self, user_id: str) -> str:
        return ""

    # Shared

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._access_token()}"}

    def _request(self, method: str, path: str, body=None, headers: dict | None = None):
        return guarded(self._credential, NAMES[self.site.kind], request_json, method, self._api() + path,
                       {**self._headers(), **(headers or {})}, body, NAMES[self.site.kind])

    def _me(self) -> dict:
        self._known_me = self._known_me or self._who()
        return self._known_me

    def myself(self) -> dict:
        me = self._me()
        return {"accountId": self.site.account_id(me["id"]), "displayName": me.get("name") or me["login"],
                "emailAddress": me.get("email") or ""}

    def _account(self, user_id, name: str | None) -> dict | None:
        return {"accountId": self.site.account_id(user_id), "displayName": name or "someone"} if user_id else None

    def _markdown(self, text: str) -> str:
        """Only people of this host are mentioned."""
        own = self.site.account_id("")
        return markdown(text, lambda account: self._mention(account.removeprefix(own)) if account.startswith(own) else "")

    def _attached(self, files: list[tuple[str, str, dict]]) -> list[dict]:
        """(name, address, headers) of the files of an issue, as Jira's attachments; their size is seen only on reading."""
        found = []
        for name, url, headers in files:
            self._files.append((url, headers))
            found.append({"id": str(len(self._files)), "filename": name, "size": 1})
        return found

    def attachment(self, attachment_id: str, max_bytes: int) -> bytes:
        url, headers = self._files[int(attachment_id) - 1]
        return download(url, {"Accept": "*/*", **headers}, max_bytes, NAMES[self.site.kind])

    def status(self, key: str) -> str:
        return self.get_issue(key)["fields"]["status"]["name"]

    def project(self, project_key: str) -> dict:
        self.project_statuses(project_key)  # raises HTTPError 404 if the account cannot see it
        return {"key": project_key, "name": name_of(project_key)}

    def project_versions(self, project_key: str) -> list[dict]:
        return []

    def set_field(self, key: str, field: str, value) -> None:
        raise HTTPError(f"{NAMES[self.site.kind]} has no Jira field {field}", 400)

    def set_fix_versions(self, key: str, names: list[str]) -> None:
        raise HTTPError(f"{NAMES[self.site.kind]} has no fix versions", 400)


def split(key: str) -> tuple[str, int]:
    """(the name of its repo or project, its number)."""
    project, _, number = key.rpartition("-")
    return name_of(project), int(number)


def fields(key: str, *, title: str, text: str | None, kind: str, status: str, done: bool, assignee: dict | None,
           reporter: dict | None, comments: list[tuple[dict | None, str]] = (), updated: str | None = None, priority: str = "",
           attachments: list[dict] = ()) -> dict:
    """An issue in Jira's shape."""
    return {"key": key, "fields": {
        "summary": title, "description": text or "", "issuetype": {"name": kind}, "project": {"key": key.rpartition("-")[0]},
        "status": {"name": status, "statusCategory": {"key": "done" if done else "new"}}, "priority": {"name": priority},
        "assignee": assignee, "reporter": reporter, "updated": jira_time(updated), "attachment": list(attachments),
        "comment": {"comments": [{"body": as_run(body), "author": author or {}} for author, body in comments]}}}
