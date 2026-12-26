"""The issues of GitHub, GitLab and Gitea (Forgejo) as an issue tracker. An issue there is open or closed; the other
statuses are its labels named "status: In Progress" (or status/…, status::…), which a repo makes for itself."""
import re
from urllib.parse import quote, urlencode

from ..models.tracker import Query, name_of
from .rest import HTTPError
from .tracker import BUG_RE, TrackerClient, fields, since, split

OPEN, CLOSED = "Open", "Closed"
STATUS_RE = re.compile(r"status\s*(?:::?|/)\s*(\S.*)", re.IGNORECASE)
PAGE = 100
GITHUB_FILE_RE = re.compile(r'https://private-user-images\.githubusercontent\.com/[^"\s<>]+')
GITLAB_FILE_RE = re.compile(r"/uploads/([0-9a-f]{32})/([\w.%-]{1,200})")


def status_of(label: str) -> str | None:
    found = STATUS_RE.fullmatch(label.strip())
    return found[1].strip() if found else None


class RepoIssues(TrackerClient):
    """What the three share. A subclass says how each is asked."""

    def _repo(self, name: str) -> str:
        return f"/repos/{quote(self.site.path)}/{quote(name)}"

    def _issue(self, name: str, number: int) -> dict:
        return self._request("GET", f"{self._repo(name)}/issues/{number}")

    def _comments(self, name: str, number: int, issue: dict) -> list[tuple[dict | None, str]]:
        """(author, text) of each, oldest first."""
        raise NotImplementedError

    def _find(self, name: str, query: Query, limit: int) -> list[dict]:
        raise NotImplementedError

    def _change(self, name: str, number: int, add: str | None, remove: list[str], state: str | None) -> None:
        """`add` and `remove`: labels; `state`: open or closed, None when it stays."""
        raise NotImplementedError

    def _files_of(self, name: str, issue: dict, comments) -> list[tuple[str, str, dict]]:
        return []

    def _person(self, user: dict | None) -> dict | None:
        return self._account((user or {}).get("id"), (user or {}).get("login"))

    def _labels(self, issue: dict) -> list[str]:
        return [str(n.get("name") or "") if isinstance(n, dict) else str(n) for n in issue.get("labels") or []]

    def _shape(self, key: str, issue: dict, comments=(), attachments=()) -> dict:
        labels, closed = self._labels(issue), str(issue.get("state")).lower() == "closed"
        kind = (issue.get("type") or {}).get("name") if isinstance(issue.get("type"), dict) else None
        everyone = [*(issue.get("assignees") or []), *([issue["assignee"]] if issue.get("assignee") else [])]
        mine = next((a for a in everyone if a.get("id") == self._me()["id"]), None)  # one of several is enough
        return fields(key, title=issue.get("title") or "", text=issue.get("body") or issue.get("description"),
                      kind=kind or ("Bug" if any(BUG_RE.search(n) for n in labels) else "Task"),
                      status=CLOSED if closed else next(filter(None, map(status_of, labels)), OPEN), done=closed,
                      assignee=self._person(mine or next(iter(everyone), None)),
                      reporter=self._person(issue.get("user") or issue.get("author")),
                      comments=comments, updated=issue.get("updated_at"), attachments=attachments,
                      priority=next((n.rpartition(":")[2].strip() for n in labels if n.lower().startswith("priority")), ""))

    def get_issue(self, key: str) -> dict:
        name, number = split(key)
        issue = self._issue(name, number)
        if issue.get("pull_request"):
            raise HTTPError(f"{key} is a pull request, not an issue", 404)
        comments = self._comments(name, number, issue)
        return self._shape(key, issue, comments, self._attached(self._files_of(name, issue, comments)))

    def _all_labels(self, name: str) -> list[str]:
        return self._labels({"labels": self._request("GET", f"{self._repo(name)}/labels?per_page={PAGE}&limit={PAGE}")})

    def project_statuses(self, project_key: str) -> list[str]:
        return [OPEN, *dict.fromkeys(filter(None, map(status_of, self._all_labels(name_of(project_key))))), CLOSED]

    def transitions(self, key: str) -> list[dict]:
        """Any status from any other: there is no workflow. A status is its own transition's ID."""
        return [{"id": s, "name": s, "to": {"name": s}} for s in self.project_statuses(key.rpartition("-")[0])]

    def transition(self, key: str, transition_id: str) -> None:
        name, number = split(key)
        issue = self._issue(name, number)
        had = [n for n in self._labels(issue) if status_of(n)]
        label = next((n for n in self._all_labels(name) if status_of(n) == transition_id), None)
        closed = str(issue.get("state")).lower() == "closed"
        state = None if closed == (transition_id == CLOSED) else "closed" if transition_id == CLOSED else "open"
        self._change(name, number, label if label not in had else None, [n for n in had if n != label], state)

    def search(self, query: Query, fields: list[str], limit: int = 200) -> list[dict]:
        found = []
        for project in query.projects:
            found += [self._shape(f"{project}-{i.get('iid') or i['number']}", i)
                      for i in self._find(name_of(project), query, limit) if not i.get("pull_request")]
        return found[:limit]

    def comment(self, key: str, text: str) -> None:
        name, number = split(key)
        self._request("POST", f"{self._repo(name)}/issues/{number}/comments", {"body": self._markdown(text)})


class GitHubIssues(RepoIssues):
    def _api(self) -> str:
        return "https://api.github.com" if self.site.host == "github.com" else f"https://{self.site.host}/api/v3"

    def _who(self) -> dict:
        me = self._request("GET", "/user")
        try:
            emails = self._request("GET", "/user/emails") or []
        except HTTPError:  # not granted
            emails = []
        email = next((e["email"] for e in emails if e.get("primary") and e.get("verified")), "")
        return {"id": me["id"], "login": me["login"], "name": me.get("name"), "email": email}

    def is_member(self) -> bool:
        if self._me()["login"].lower() == self.site.path.lower():
            return True
        try:
            return self._request("GET", f"/user/memberships/orgs/{quote(self.site.path)}").get("state") == "active"
        except HTTPError as e:
            if e.status in (403, 404):
                return False
            raise

    def _mention(self, user_id: str) -> str:
        return f"@{self._request('GET', f'/user/{int(user_id)}')['login']}"

    def _issue(self, name: str, number: int) -> dict:
        return self._request("GET", f"{self._repo(name)}/issues/{number}", headers={"Accept": "application/vnd.github.full+json"})

    def _comments(self, name: str, number: int, issue: dict) -> list[tuple[dict | None, str]]:
        last = max(1, -(-int(issue.get("comments") or 0) // PAGE))
        found = []
        for page in range(max(1, last - 1), last + 1):  # the latest: they come oldest first
            found += self._request("GET", f"{self._repo(name)}/issues/{number}/comments?per_page={PAGE}&page={page}") or []
        return [(self._person(c.get("user")), c.get("body") or "") for c in found]

    def _files_of(self, name: str, issue: dict, comments) -> list[tuple[str, str, dict]]:
        """The pictures of its text: GitHub links them for five minutes, signed, in the HTML only."""
        urls = dict.fromkeys(u.replace("&amp;", "&") for u in GITHUB_FILE_RE.findall(issue.get("body_html") or ""))
        return [(u.split("?")[0].rsplit("/", 1)[-1], u, {}) for u in urls]

    def _find(self, name: str, query: Query, limit: int) -> list[dict]:
        if not query.mine:
            words = urlencode({"q": f"{query.words} repo:{self.site.path}/{name} is:issue", "per_page": min(limit, PAGE)})
            return (self._request("GET", f"/search/issues?{words}") or {}).get("items") or []
        return self._request("GET", f"{self._repo(name)}/issues?" + urlencode({
            "assignee": self._me()["login"], "state": "open", "sort": "updated", "per_page": min(limit, PAGE),
            **({"since": since(query.minutes)} if query.minutes else {})})) or []

    def _change(self, name: str, number: int, add: str | None, remove: list[str], state: str | None) -> None:
        issue = f"{self._repo(name)}/issues/{number}"
        if state:
            self._request("PATCH", issue, {"state": state})
        if add:
            self._request("POST", f"{issue}/labels", {"labels": [add]})
        for label in remove:
            self._request("DELETE", f"{issue}/labels/{quote(label, safe='')}")


class GiteaIssues(RepoIssues):
    def _api(self) -> str:
        return f"https://{self.site.host}/api/v1"

    def _who(self) -> dict:
        me = self._request("GET", "/user")
        return {"id": me["id"], "login": me["login"], "name": me.get("full_name"), "email": me.get("email")}

    def is_member(self) -> bool:
        login = self._me()["login"]
        if login.lower() == self.site.path.lower():
            return True
        try:
            self._request("GET", f"/orgs/{quote(self.site.path)}/members/{quote(login)}")
            return True
        except HTTPError as e:
            if e.status in (302, 303, 403, 404):
                return False
            raise

    def _mention(self, user_id: str) -> str:
        found = (self._request("GET", f"/users/search?uid={int(user_id)}") or {}).get("data") or []
        return next((f"@{u['login']}" for u in found if u.get("id") == int(user_id)), "")

    def _comments(self, name: str, number: int, issue: dict) -> list[tuple[dict | None, str]]:
        return [(self._person(c.get("user")), c.get("body") or "")
                for c in self._request("GET", f"{self._repo(name)}/issues/{number}/comments") or []]

    def _files_of(self, name: str, issue: dict, comments) -> list[tuple[str, str, dict]]:
        """Its attachments, those kept on the server itself: the token goes nowhere else."""
        return [(a.get("name") or "", a["browser_download_url"], self._headers()) for a in issue.get("assets") or []
                if str(a.get("browser_download_url")).startswith(f"https://{self.site.host}/")]

    def _find(self, name: str, query: Query, limit: int) -> list[dict]:
        wanted = {"assigned_by": self._me()["login"], "state": "open"} if query.mine else {"q": query.words, "state": "all"}
        return self._request("GET", f"{self._repo(name)}/issues?" + urlencode({
            "type": "issues", "limit": min(limit, 50), **wanted, **({"since": since(query.minutes)} if query.minutes else {})})) or []

    def _change(self, name: str, number: int, add: str | None, remove: list[str], state: str | None) -> None:
        issue = f"{self._repo(name)}/issues/{number}"
        ids = {n["name"]: n["id"] for n in self._request("GET", f"{self._repo(name)}/labels?limit={PAGE}") or []}
        if state:
            self._request("PATCH", issue, {"state": state})
        if add in ids:
            self._request("POST", f"{issue}/labels", {"labels": [ids[add]]})
        for label in remove:
            if label in ids:
                self._request("DELETE", f"{issue}/labels/{ids[label]}")


class GitLabIssues(RepoIssues):
    def _api(self) -> str:
        return f"https://{self.site.host}/api/v4"

    def _repo(self, name: str) -> str:
        return f"/projects/{quote(f'{self.site.path}/{name}', safe='')}"

    def _who(self) -> dict:
        me = self._request("GET", "/user")
        return {"id": me["id"], "login": me["username"], "name": me.get("name"), "email": me.get("email") if me.get("confirmed_at") else ""}

    def is_member(self) -> bool:
        if self._me()["login"].lower() == self.site.path.lower():
            return True
        try:
            return bool(self._request("GET", f"/groups/{quote(self.site.path, safe='')}/members/all/{self._me()['id']}"))
        except HTTPError as e:
            if e.status in (403, 404):
                return False
            raise

    def _person(self, user: dict | None) -> dict | None:
        return self._account((user or {}).get("id"), (user or {}).get("name"))

    def _mention(self, user_id: str) -> str:
        return f"@{self._request('GET', f'/users/{int(user_id)}')['username']}"

    def _comments(self, name: str, number: int, issue: dict) -> list[tuple[dict | None, str]]:
        notes = self._request("GET", f"{self._repo(name)}/issues/{number}/notes?sort=desc&per_page={PAGE}") or []
        return [(self._person(n.get("author")), n.get("body") or "") for n in reversed(notes) if not n.get("system")]

    def _files_of(self, name: str, issue: dict, comments) -> list[tuple[str, str, dict]]:
        found = dict.fromkeys(GITLAB_FILE_RE.findall("\n".join([issue.get("description") or "", *(body for _, body in comments)])))
        return [(file, f"{self._api()}{self._repo(name)}/uploads/{secret}/{file}", self._headers()) for secret, file in found]

    def _find(self, name: str, query: Query, limit: int) -> list[dict]:
        wanted = {"assignee_id": self._me()["id"], "state": "opened"} if query.mine else {"search": query.words}
        return self._request("GET", f"{self._repo(name)}/issues?" + urlencode({
            "order_by": "updated_at", "per_page": min(limit, PAGE), **wanted,
            **({"updated_after": since(query.minutes)} if query.minutes else {})})) or []

    def _change(self, name: str, number: int, add: str | None, remove: list[str], state: str | None) -> None:
        change = {"add_labels": add, "remove_labels": ",".join(remove), "state_event": {"closed": "close", "open": "reopen"}.get(state)}
        self._request("PUT", f"{self._repo(name)}/issues/{number}", {k: v for k, v in change.items() if v})

    def comment(self, key: str, text: str) -> None:
        name, number = split(key)
        self._request("POST", f"{self._repo(name)}/issues/{number}/notes", {"body": self._markdown(text)})
