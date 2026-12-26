import re
from urllib.parse import quote, urlencode

from ..models.forge import web_url, with_words
from .host import MAX_DIFF_BYTES, HostClient, from_ms
from .refusals import guarded
from .rest import HTTPError, request

PAGE, MAX_PAGES = 100, 20
VERDICTS = {"APPROVED": "APPROVED", "NEEDS_WORK": "CHANGES_REQUESTED"}
STATUS = {"SUCCESSFUL": "success", "FAILED": "failure", "CANCELLED": "error", "INPROGRESS": "pending"}


class BitbucketDC(HostClient):
    """Bitbucket Data Center REST client acting as one developer with their personal HTTP access token (repository write).
    It answers as clients/github.py does. A repo's path is its project's key and its name: KEY/app, or ~majid/app."""
    platform = "Bitbucket"
    _rest = "/rest/api/1.0"

    def __init__(self, token: str, host: str):
        super().__init__(token, host)
        self._api = f"https://{host}"
        self._me: dict | None = None
        self._private: dict[str, bool] = {}

    def _repo(self, repo: str) -> str:
        project, name = self._path(repo).split("/")
        return f"{self._rest}/projects/{project}/repos/{name}"

    def _pull(self, repo: str, number: int) -> str:
        return f"{self._repo(repo)}/pull-requests/{int(number)}"

    def _pages(self, path: str, pages: int = MAX_PAGES, limit: int = PAGE, **query) -> tuple[list, bool]:
        """(every item of a list, whether it was cut short at `pages` pages)."""
        found, start = [], 0
        for _ in range(pages):
            data = self._request("GET", f"{path}?{urlencode({**query, 'limit': limit, 'start': start})}") or {}
            found += data.get("values") or []
            if data.get("isLastPage", True) or data.get("nextPageStart") is None:
                return found, False
            start = data["nextPageStart"]
        return found, True

    # The account

    def _user(self) -> dict:
        """The token's owner: only an answer's X-AUSERNAME header says who that is."""
        if not self._me:
            _, headers = guarded(self._credential, self.platform, request, "GET",
                                 f"{self._api}{self._rest}/application-properties", self._headers, label=self.platform)
            name = headers.get("X-AUSERNAME")
            if not name:
                raise HTTPError("Bitbucket did not say whose token this is: is it a personal HTTP access token?", 401)
            found = self._pages(f"{self._rest}/users", 5, filter=name)[0]
            self._me = next((u for u in found if u["name"].lower() == name.lower()), None) or {"name": name, "slug": name.lower()}
        return self._me

    def user(self) -> dict:
        me = self._user()
        return {"login": me["name"], "id": me.get("id") or me["slug"], "name": me.get("displayName"), "email": me.get("emailAddress")}

    def user_and_expiry(self) -> tuple[dict, float]:
        return self.user(), 0

    # Repos

    def repo(self, repo: str) -> dict | None:
        """The repo as this token sees it (permissions, description, default_branch); None if it can't."""
        project, name = self._path(repo).split("/")
        try:
            found = self._request("GET", self._repo(repo))
        except HTTPError as e:
            if e.status in (403, 404):
                return None
            raise
        writable = self._pages(f"{self._rest}/repos", 5, name=name, permission="REPO_WRITE")[0]
        push = any(r["slug"].lower() == name.lower() and r["project"]["key"].lower() == project.lower() for r in writable)
        return {"description": found.get("description"), "default_branch": self.default_branch(repo),
                "private": not (found.get("public") or (found.get("project") or {}).get("public")), "permissions": {"push": push}}

    def can_push(self, repo: str) -> bool:
        return bool((self.repo(repo) or {}).get("permissions", {}).get("push"))

    def default_branch(self, repo: str) -> str | None:
        for path in ("default-branch", "branches/default"):  # the second: before 7.5
            try:
                return (self._request("GET", f"{self._repo(repo)}/{path}") or {}).get("displayId")
            except HTTPError as e:
                if e.status != 404:
                    raise
        return None

    def _branch(self, repo: str, branch: str) -> dict | None:
        found = self._pages(f"{self._repo(repo)}/branches", 5, filterText=branch)[0]
        return next((b for b in found if b["displayId"] == branch), None)

    def ref_commit(self, repo: str, ref: str) -> str | None:
        """The commit of a branch, a tag or a commit; None when there is no such ref."""
        if re.fullmatch(r"[0-9a-f]{40}", ref):
            return ref
        found = self._branch(repo, ref)
        if not found:
            try:
                found = self._request("GET", f"{self._repo(repo)}/tags/{quote(ref, safe='')}")
            except HTTPError as e:
                if e.status != 404:
                    raise
        return found["latestCommit"] if found else None

    def files(self, repo: str, commit: str) -> tuple[list[dict], bool]:
        """([{path, size}] of every file in the commit, whether the list was cut short). It gives no sizes: 0, and
        file_text refuses a big one."""
        paths, cut = self._pages(f"{self._repo(repo)}/files", 50, 1000, at=commit)
        return [{"path": p, "size": 0} for p in paths], cut

    def file_text(self, repo: str, path: str, commit: str, max_bytes: int) -> str | None:
        """One file of the commit as text; None when it is bigger than `max_bytes` or is binary."""
        try:
            text = self._download(f"{self._repo(repo)}/raw/{quote(path, safe='/')}?at={commit}", max_bytes, "*/*")
        except HTTPError as e:
            if e.status == 413:
                return None
            raise
        return None if "\0" in text else text

    def search_code(self, repo: str, words: str) -> list[str]:
        return []  # its API has none for others: the files' paths still count

    def search_commits(self, repo: str, words: str) -> list[dict]:
        """Of the latest 200 on the default branch: it has no search for them."""
        latest = self._pages(f"{self._repo(repo)}/commits", 2)[0]
        return with_words(words, ({"sha": c["id"], "commit": {"message": c.get("message"), "author": {
            "name": (c.get("author") or {}).get("name"), "date": from_ms(c.get("authorTimestamp"))}}} for c in latest),
            lambda c: c["commit"]["message"])

    def delete_branch(self, repo: str, branch: str) -> None:
        path = self._repo(repo).replace(self._rest, "/rest/branch-utils/1.0")
        self._request("DELETE", f"{path}/branches", {"name": f"refs/heads/{branch}", "dryRun": False})

    # Pull requests

    def _pr(self, repo: str, p: dict) -> dict:
        ends = p["fromRef"], p["toRef"]
        same = ends[0]["repository"].get("id") == ends[1]["repository"].get("id")
        return {"number": p["id"], "title": p.get("title"), "body": p.get("description"),
                "html_url": f"{web_url(repo)}/pull-requests/{p['id']}",
                "state": "open" if p.get("state") == "OPEN" else "closed", "merged": p.get("state") == "MERGED",
                "merged_at": from_ms(p.get("closedDate")) if p.get("state") == "MERGED" else None,
                "created_at": from_ms(p.get("createdDate")), "draft": bool(p.get("draft")),
                "user": {"login": ((p.get("author") or {}).get("user") or {}).get("name") or ""},
                "head": {"ref": ends[0]["displayId"], "sha": ends[0].get("latestCommit"), "repo": {"full_name": repo if same else None}},
                "base": {"ref": ends[1]["displayId"], "sha": ends[1].get("latestCommit")}}

    def create_pr(self, repo: str, base: str, head: str, title: str, body: str, draft: bool = False) -> str:
        project, name = self._path(repo).split("/")
        ref = lambda branch: {"id": f"refs/heads/{branch}", "repository": {"slug": name, "project": {"key": project}}}
        try:
            pr = self._request("POST", f"{self._repo(repo)}/pull-requests", {
                "title": title, "description": body, "fromRef": ref(head), "toRef": ref(base), **({"draft": True} if draft else {})})
        except HTTPError as e:
            if e.status == 409:  # one is open for the branch: GitHub says so with a 422, which the pipeline knows
                raise HTTPError(str(e), 422) from e
            raise
        return f"{web_url(repo)}/pull-requests/{pr['id']}"

    def _list(self, repo: str, limit: int = 20, **query) -> list[dict]:
        return [self._pr(repo, p) for p in self._pages(f"{self._repo(repo)}/pull-requests", 1, limit, order="NEWEST", **query)[0]]

    def prs_for_branch(self, repo: str, branch: str) -> list[dict]:
        """The repo's own PRs from `branch` (open, declined and merged), newest first."""
        found = self._list(repo, state="ALL", direction="OUTGOING", at=f"refs/heads/{branch}")
        return [p for p in found if p["head"]["repo"]["full_name"]]

    def open_prs(self, repo: str, login: str) -> list[dict]:
        return self._list(repo, 30, state="OPEN", **{"username.1": login, "role.1": "AUTHOR"})

    def search_prs(self, repo: str, words: str) -> list[dict]:
        return with_words(words, self._list(repo, 100, state="ALL"), lambda p: p["title"])

    def pr(self, repo: str, number: int) -> dict:
        pr = self._pr(repo, self._request("GET", self._pull(repo, number)))
        mergeable = None
        if pr["state"] == "open":
            mergeable = not (self._request("GET", f"{self._pull(repo, number)}/merge") or {}).get("conflicted")
        return {**pr, "mergeable": mergeable}

    def pr_diff(self, repo: str, number: int) -> str:
        """The PR's changes as a unified diff. Raises HTTPError 413 when it is over MAX_DIFF_BYTES."""
        return self._download(f"{self._pull(repo, number)}.diff", MAX_DIFF_BYTES)

    # Reviews

    def _association(self, repo: str) -> str:
        """MEMBER for anyone who comments on a private repo, as they have access to it. Nobody can be told from a
        passer-by on a public one without being its admin: NONE."""
        if repo not in self._private:
            self._private[repo] = bool((self.repo(repo) or {}).get("private"))
        return "MEMBER" if self._private[repo] else "NONE"

    def review_threads(self, repo: str, number: int) -> tuple[str, list[dict]]:
        """As GitHub.review_threads. A thread's id names its repo and PR too, which Bitbucket needs to answer it."""
        state = self._request("GET", self._pull(repo, number)).get("state")
        threads = {}
        for a in self._pages(f"{self._pull(repo, number)}/activities")[0]:
            comment, anchor = a.get("comment") or {}, a.get("commentAnchor") or {}
            if a.get("action") != "COMMENTED" or not anchor.get("path") or comment.get("state") == "PENDING" or comment["id"] in threads:
                continue
            said = []

            def add(c: dict, said=said) -> None:
                said.append(c)
                for reply in c.get("comments") or []:
                    add(reply)
            add(comment)
            threads[comment["id"]] = {
                "id": f"{repo}!{int(number)}!{comment['id']}", "hunk": "", "path": anchor["path"], "line": anchor.get("line"),
                "resolved": bool(comment.get("threadResolved") or comment.get("state") == "RESOLVED"),
                "comments": [{"author": c["author"]["name"], "association": self._association(repo), "body": c.get("text") or "",
                              "at": from_ms(c["createdDate"])} for c in sorted(said, key=lambda c: c["createdDate"])]}
        return {"OPEN": "OPEN", "MERGED": "MERGED"}.get(state, "CLOSED"), list(threads.values())

    def reply_to_thread(self, thread_id: str, body: str) -> None:
        repo, number, comment = thread_id.split("!")
        self._request("POST", f"{self._pull(repo, number)}/comments", {"text": body, "parent": {"id": int(comment)}})

    def resolve_thread(self, thread_id: str) -> None:
        repo, number, comment = thread_id.split("!")
        path = f"{self._pull(repo, number)}/comments/{int(comment)}"
        try:
            self._request("PUT", path, {"version": self._request("GET", path)["version"], "threadResolved": True})
        except HTTPError as e:
            if e.status != 400:  # before 8.9 it can't: the reply says it is done
                raise

    def latest_reviews(self, repo: str, number: int) -> list[dict]:
        people = self._request("GET", self._pull(repo, number)).get("reviewers") or []
        return [{"author": p["user"]["name"], "association": self._association(repo), "state": VERDICTS[p["status"]]}
                for p in people if p.get("status") in VERDICTS]

    def create_review(self, repo: str, number: int, event: str, body: str, comments: list[dict] = (),
                      commit_id: str | None = None) -> None:
        """Submit a review: event APPROVE or COMMENT; `comments`: [{path, line, body}]. `commit_id`: the head commit
        that was reviewed; one that moved on since is neither approved nor commented on."""
        if commit_id and self._request("GET", self._pull(repo, number))["fromRef"].get("latestCommit") != commit_id:
            raise self._moved_on(repo, number)
        if event == "APPROVE":
            me = self._user()
            self._request("PUT", f"{self._pull(repo, number)}/participants/{quote(me['slug'], safe='')}", {
                "user": {"name": me["name"]}, "status": "APPROVED", **({"lastReviewedCommit": commit_id} if commit_id else {})})
        for c in comments:
            if not any(self._on_line(repo, number, c, kind) for kind in ("ADDED", "CONTEXT")):
                self.comment(repo, number, f"`{c['path']}:{c['line']}` {c['body']}")  # not a line of the diff
        if body:
            self.comment(repo, number, body)

    def _on_line(self, repo: str, number: int, comment: dict, kind: str) -> bool:
        anchor = {"path": comment["path"], "line": comment["line"], "lineType": kind, "fileType": "TO", "diffType": "EFFECTIVE"}
        try:
            self._request("POST", f"{self._pull(repo, number)}/comments", {"text": comment["body"], "anchor": anchor})
            return True
        except HTTPError as e:
            if e.status not in (400, 409):
                raise
            return False

    def comment(self, repo: str, number: int, body: str) -> None:
        """A plain comment on the PR's conversation."""
        self._request("POST", f"{self._pull(repo, number)}/comments", {"text": body})

    # CI: builds report to it, their logs are elsewhere

    def ci_state(self, repo: str, number: int) -> tuple[str, str | None]:
        """(the PR's head commit, the combined state of its builds as GitHub names it; None when it has none)."""
        sha = self._request("GET", self._pull(repo, number))["fromRef"]["latestCommit"]
        states = {s["state"] for s in self.statuses(repo, sha)}
        return sha, next((s.upper() for s in ("failure", "error", "pending", "success") if s in states), None)

    def check_runs(self, repo: str, sha: str) -> list[dict]:
        self._path(repo)
        return []

    def statuses(self, repo: str, sha: str) -> list[dict]:
        """The commit's builds: [{context, state, description, target_url}]."""
        self._path(repo)
        return [{"context": s.get("name") or s.get("key"), "state": STATUS.get(s.get("state"), "pending"),
                 "description": s.get("description"), "target_url": s.get("url")}
                for s in self._pages(f"/rest/build-status/1.0/commits/{sha}")[0]]

    def job_log(self, repo: str, job_id: str, max_bytes: int) -> str:
        raise HTTPError("Bitbucket Data Center keeps no build logs", 404)
