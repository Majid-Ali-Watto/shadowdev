import base64
import calendar
import time
from urllib.parse import quote, urlencode

from ..models.forge import host_of, path_of
from .refusals import guarded, key
from .rest import HTTPError, download, request_json

MAX_DIFF_BYTES = 2 * 1024**2
PAGE = 100
MAX_PAGES = 20  # of any list: 2000 discussions, members or files are more than anything here needs
MAX_TREE_PAGES = 50
DEVELOPER = 30  # the access level that can push
# A pipeline's status -> the state of a commit's checks, as GitHub names them; anything else is still going on.
PIPELINE = {"success": "SUCCESS", "failed": "FAILURE", "canceled": None, "skipped": None, "manual": None}
JOB_ENDED = {"success": "success", "failed": "failure", "canceled": "cancelled", "skipped": "skipped", "manual": "skipped"}
VERDICTS = {"approved": "APPROVED", "requested_changes": "CHANGES_REQUESTED"}


class GitLab:
    """GitLab REST client (gitlab.com or a team's own) acting as one developer with their personal access token
    (`api` scope). It answers as clients/github.py does: a merge request is a PR, its iid the PR's number."""

    def __init__(self, token: str, host: str = "gitlab.com"):
        self.host = host
        self._api = f"https://{host}/api/v4"
        self._credential = key(token)  # a token GitLab keeps refusing is not sent again (refusals.py)
        self._headers = {"Authorization": f"Bearer {token}"}
        self._pushers: dict[str, set[str]] = {}  # repo -> who can push to it

    # Requests

    def _request(self, method: str, path: str, body: dict | None = None):
        return guarded(self._credential, "GitLab", request_json, method, self._api + path, self._headers, body, "GitLab")

    def _project(self, repo: str) -> str:
        """The repo's API path; only for one on this client's host: the token is never used for another's."""
        if host_of(repo) != self.host:
            raise HTTPError(f"{repo} is not on {self.host}, where this account is", 404)
        return f"/projects/{quote(path_of(repo), safe='')}"

    def _mr(self, repo: str, number: int) -> str:
        return f"{self._project(repo)}/merge_requests/{int(number)}"

    def _pages(self, path: str, pages: int = MAX_PAGES, **query) -> tuple[list[dict], bool]:
        """(every item of a list, whether it was cut short at `pages` pages)."""
        found = []
        for page in range(1, pages + 1):
            items = self._request("GET", f"{path}?{urlencode({**query, 'per_page': PAGE, 'page': page})}") or []
            found += items
            if len(items) < PAGE:
                return found, False
        return found, True

    def _all(self, path: str, **query) -> list[dict]:
        return self._pages(path, **query)[0]

    # The account

    def user(self) -> dict:
        me = self._request("GET", "/user")
        email = me.get("commit_email") or me.get("public_email") or me.get("email")
        return {"login": me["username"], "id": me["id"], "name": me.get("name"), "email": email}

    def user_and_expiry(self) -> tuple[dict, float]:
        """The token's user, and when the token expires (0: never, or GitLab did not say)."""
        user = self.user()
        try:
            until = (self._request("GET", "/personal_access_tokens/self") or {}).get("expires_at")
            return user, float(calendar.timegm(time.strptime(until, "%Y-%m-%d"))) if until else 0
        except (HTTPError, ValueError):  # an OAuth or project token has no such page
            return user, 0

    # Repos

    def repo(self, repo: str) -> dict | None:
        """The repo as this token sees it (permissions, description, default_branch); None if it can't."""
        try:
            found = self._request("GET", self._project(repo))
        except HTTPError as e:
            if e.status in (403, 404):
                return None
            raise
        access = [(a or {}).get("access_level") or 0 for a in (found.get("permissions") or {}).values()]
        return {"description": found.get("description"), "default_branch": found.get("default_branch"),
                "permissions": {"push": max(access, default=0) >= DEVELOPER}}

    def can_push(self, repo: str) -> bool:
        return bool((self.repo(repo) or {}).get("permissions", {}).get("push"))

    def default_branch(self, repo: str) -> str | None:
        return (self.repo(repo) or {}).get("default_branch")

    def ref_commit(self, repo: str, ref: str) -> str | None:
        """The commit of a branch, a tag or a commit; None when there is no such ref."""
        try:
            return self._request("GET", f"{self._project(repo)}/repository/commits/{quote(ref, safe='')}")["id"]
        except HTTPError as e:
            if e.status == 404:
                return None
            raise

    def files(self, repo: str, commit: str) -> tuple[list[dict], bool]:
        """([{path, size}] of every file in the commit, whether the list was cut short for a huge repo). GitLab
        gives no sizes here: 0, and file_text refuses a big one."""
        tree, cut = self._pages(f"{self._project(repo)}/repository/tree", MAX_TREE_PAGES, recursive="true", ref=commit)
        return [{"path": e["path"], "size": 0} for e in tree if e.get("type") == "blob"], cut

    def file_text(self, repo: str, path: str, commit: str, max_bytes: int) -> str | None:
        """One file of the commit as text; None when it is bigger than `max_bytes` or is binary."""
        found = self._request("GET", f"{self._project(repo)}/repository/files/{quote(path, safe='')}?ref={quote(commit)}")
        if (found.get("size") or 0) > max_bytes or found.get("encoding") != "base64":
            return None
        data = base64.b64decode(found.get("content") or "")
        return None if b"\0" in data else data.decode(errors="replace")

    def search_code(self, repo: str, words: str) -> list[str]:
        """Paths of the repo's files (on its default branch) that have the words (at most 5)."""
        found = self._request("GET", f"{self._project(repo)}/search?" + urlencode({"scope": "blobs", "search": words, "per_page": 5}))
        return list(dict.fromkeys(f["path"] for f in found or [] if f.get("path")))

    def search_commits(self, repo: str, words: str) -> list[dict]:
        found = self._request("GET", f"{self._project(repo)}/search?" + urlencode({"scope": "commits", "search": words, "per_page": 5}))
        return [{"sha": c.get("id"), "commit": {"message": c.get("message"), "author": {
            "name": c.get("author_name"), "date": c.get("authored_date")}}} for c in found or []]

    def delete_branch(self, repo: str, branch: str) -> None:
        self._request("DELETE", f"{self._project(repo)}/repository/branches/{quote(branch, safe='')}")

    # Merge requests

    def _pr(self, repo: str, mr: dict) -> dict:
        fork = mr.get("source_project_id") != mr.get("target_project_id")
        checking = mr.get("detailed_merge_status") in ("checking", "unchecked", "preparing", "approvals_syncing")
        return {"number": mr["iid"], "title": mr.get("title"), "body": mr.get("description"), "html_url": mr["web_url"],
                "state": "open" if mr.get("state") == "opened" else "closed", "merged": mr.get("state") == "merged",
                "merged_at": mr.get("merged_at"), "created_at": mr.get("created_at"), "draft": bool(mr.get("draft")),
                "user": {"login": (mr.get("author") or {}).get("username") or ""},
                "head": {"ref": mr.get("source_branch"), "sha": mr.get("sha"), "repo": {"full_name": None if fork else repo}},
                "base": {"ref": mr.get("target_branch"), "sha": (mr.get("diff_refs") or {}).get("base_sha")},
                "mergeable": False if mr.get("has_conflicts") else None if checking else True}

    def create_pr(self, repo: str, base: str, head: str, title: str, body: str, draft: bool = False) -> str:
        try:
            return self._request("POST", f"{self._project(repo)}/merge_requests", {
                "source_branch": head, "target_branch": base, "title": f"Draft: {title}" if draft else title,
                "description": body})["web_url"]
        except HTTPError as e:
            if e.status == 409:  # one is open for the branch: GitHub says so with a 422, which the pipeline knows
                raise HTTPError(str(e), 422) from e
            raise

    def _list(self, repo: str, **query) -> list[dict]:
        query = {"order_by": "created_at", "sort": "desc", "per_page": 20, **query}
        found = self._request("GET", f"{self._project(repo)}/merge_requests?{urlencode(query)}") or []
        return [self._pr(repo, mr) for mr in found]

    def prs_for_branch(self, repo: str, branch: str) -> list[dict]:
        """The repo's own MRs from `branch` (open, closed and merged), newest first."""
        return [p for p in self._list(repo, source_branch=branch, state="all") if p["head"]["repo"]["full_name"]]

    def open_prs(self, repo: str, login: str) -> list[dict]:
        return self._list(repo, state="opened", author_username=login, per_page=30)

    def search_prs(self, repo: str, words: str) -> list[dict]:
        return self._list(repo, state="all", search=words, per_page=5)

    def pr(self, repo: str, number: int) -> dict:
        pr = self._pr(repo, self._request("GET", self._mr(repo, number)))
        if pr["mergeable"] is False:  # which commit it conflicts with: the target branch as it is now
            branch = quote(pr["base"]["ref"] or "", safe="")
            pr["base"]["sha"] = self._request("GET", f"{self._project(repo)}/repository/branches/{branch}")["commit"]["id"]
        return pr

    def pr_diff(self, repo: str, number: int) -> str:
        """The MR's changes as a unified diff. Raises HTTPError 413 when it is over MAX_DIFF_BYTES, or GitLab
        left a file's changes out for their size: a review must not miss them unsaid."""
        parts, files = [], self._all(f"{self._mr(repo, number)}/diffs")
        for f in files:
            old, new = f["old_path"], f["new_path"]
            if f.get("too_large") or (f.get("collapsed") and not f.get("diff")):
                raise HTTPError(f"GitLab: the changes of {new} are too large to read", 413)
            parts.append(f"diff --git a/{old} b/{new}\n--- {'/dev/null' if f.get('new_file') else 'a/' + old}\n"
                         f"+++ {'/dev/null' if f.get('deleted_file') else 'b/' + new}\n{f.get('diff') or ''}")
        text = "\n".join(p.rstrip("\n") for p in parts) + "\n"
        if len(text.encode()) > MAX_DIFF_BYTES:
            raise HTTPError(f"GitLab: the changes are larger than {MAX_DIFF_BYTES} bytes", 413)
        return text

    # Reviews

    def _association(self, repo: str, login: str) -> str:
        """MEMBER for someone who can push to the repo, whose comments are acted on; NONE for a passer-by."""
        if repo not in self._pushers:
            self._pushers[repo] = {m["username"].lower() for m in self._all(f"{self._project(repo)}/members/all")
                                   if (m.get("access_level") or 0) >= DEVELOPER and m.get("state", "active") == "active"}
        return "MEMBER" if login.lower() in self._pushers[repo] else "NONE"

    def review_threads(self, repo: str, number: int) -> tuple[str, list[dict]]:
        """(the MR's state: OPEN, CLOSED or MERGED; its threads on lines of the diff), as GitHub.review_threads.
        A thread's id names its repo and MR too, which GitLab needs to answer it."""
        state = self._request("GET", self._mr(repo, number)).get("state")
        threads = []
        for d in self._all(f"{self._mr(repo, number)}/discussions"):
            notes = [n for n in d.get("notes") or [] if not n.get("system")]
            position = (notes[0].get("position") or {}) if notes else {}
            if not position:
                continue
            threads.append({
                "id": f"{repo}!{int(number)}!{d['id']}", "hunk": "",
                "resolved": bool(can := [n for n in notes if n.get("resolvable")]) and all(n.get("resolved") for n in can),
                "path": position.get("new_path") or position.get("old_path"), "line": position.get("new_line") or position.get("old_line"),
                "comments": [{"author": n["author"]["username"], "association": self._association(repo, n["author"]["username"]),
                              "body": n["body"], "at": n["created_at"]} for n in notes]})
        return {"opened": "OPEN", "merged": "MERGED"}.get(state, "CLOSED"), threads

    def _thread(self, thread_id: str) -> str:
        repo, number, discussion = thread_id.split("!")
        return f"{self._mr(repo, number)}/discussions/{quote(discussion, safe='')}"

    def reply_to_thread(self, thread_id: str, body: str) -> None:
        self._request("POST", f"{self._thread(thread_id)}/notes", {"body": body})

    def resolve_thread(self, thread_id: str) -> None:
        self._request("PUT", self._thread(thread_id), {"resolved": True})

    def latest_reviews(self, repo: str, number: int) -> list[dict]:
        """Each reviewer's current verdict on the MR, as GitHub.latest_reviews: the approvals (anyone's), and the
        reviewers who asked for changes."""
        states = {r["user"]["username"]: VERDICTS[r["state"]] for r in self._request("GET", f"{self._mr(repo, number)}/reviewers") or []
                  if r.get("state") in VERDICTS}
        approvals = self._request("GET", f"{self._mr(repo, number)}/approvals") or {}
        states.update({a["user"]["username"]: "APPROVED" for a in approvals.get("approved_by") or []})
        return [{"author": who, "association": self._association(repo, who), "state": state} for who, state in states.items()]

    def create_review(self, repo: str, number: int, event: str, body: str, comments: list[dict] = (),
                      commit_id: str | None = None) -> None:
        """Submit a review: event APPROVE or COMMENT; `comments`: [{path, line, body}]. `commit_id`: the head commit
        that was reviewed: GitLab refuses to approve another, and nothing is said about one that moved on."""
        mr = self._request("GET", self._mr(repo, number))
        if commit_id and mr.get("sha") != commit_id:
            raise HTTPError(f"GitLab: {repo}!{number} was updated since it was read", 409)
        if event == "APPROVE":
            self._approve(repo, number, commit_id or mr.get("sha"))
        refs = mr.get("diff_refs") or {}
        renamed = {f["new_path"]: f["old_path"] for f in self._all(f"{self._mr(repo, number)}/diffs")} if comments else {}
        for c in comments:
            position = {"position_type": "text", **{k: refs.get(k) for k in ("base_sha", "head_sha", "start_sha")},
                        "new_path": c["path"], "old_path": renamed.get(c["path"], c["path"]), "new_line": c["line"]}
            try:
                self._request("POST", f"{self._mr(repo, number)}/discussions", {"body": c["body"], "position": position})
            except HTTPError as e:
                if e.status not in (400, 422):
                    raise
                self.comment(repo, number, f"`{c['path']}:{c['line']}` {c['body']}")  # not a line the MR changes
        if body:
            self.comment(repo, number, body)

    def _approve(self, repo: str, number: int, sha: str | None) -> None:
        """GitLab answers 401 when this developer may not approve this MR: not a refused token (refusals.py)."""
        def call():
            try:
                return request_json("POST", f"{self._api}{self._mr(repo, number)}/approve", self._headers,
                                    {"sha": sha} if sha else {}, "GitLab")
            except HTTPError as e:
                if e.status != 401:
                    raise
                raise HTTPError("GitLab: you may not approve this merge request (or already did)", 403) from e
        guarded(self._credential, "GitLab", call)

    def comment(self, repo: str, number: int, body: str) -> None:
        """A plain comment on the MR's conversation."""
        self._request("POST", f"{self._mr(repo, number)}/notes", {"body": body})

    # CI

    def ci_state(self, repo: str, number: int) -> tuple[str, str | None]:
        """(the MR's head commit, the state of its pipeline as GitHub names it; None when it has none)."""
        mr = self._request("GET", self._mr(repo, number))
        pipeline = mr.get("head_pipeline") or {}
        return mr["sha"], PIPELINE.get(pipeline["status"], "PENDING") if pipeline.get("status") else None

    def check_runs(self, repo: str, sha: str) -> list[dict]:
        """The jobs of the commit's newest pipeline, as GitHub's check runs. One allowed to fail did not fail."""
        newest = self._request("GET", f"{self._project(repo)}/pipelines?" + urlencode({"sha": sha, "order_by": "id", "per_page": 1}))
        if not newest:
            return []
        return [{"id": j["id"], "name": j["name"], "status": "completed" if j["status"] in JOB_ENDED else "in_progress",
                 "conclusion": "neutral" if j.get("allow_failure") else JOB_ENDED.get(j["status"]), "html_url": j.get("web_url"),
                 "log": True, "output": {"title": j.get("failure_reason")}}
                for j in self._all(f"{self._project(repo)}/pipelines/{newest[0]['id']}/jobs")]

    def statuses(self, repo: str, sha: str) -> list[dict]:
        """The commit's statuses from CI outside GitLab. GitLab lists its own jobs with them: those are check_runs."""
        jobs = {r["id"] for r in self.check_runs(repo, sha)}
        states = {"success": "success", "failed": "failure", "canceled": "success", "skipped": "success", "manual": "success"}
        return [{"context": s["name"], "state": states.get(s["status"], "pending"), "description": s.get("description"),
                 "target_url": s.get("target_url")} for s in self._all(f"{self._project(repo)}/repository/commits/{sha}/statuses")
                if s["id"] not in jobs and not s.get("allow_failure")]

    def job_log(self, repo: str, job_id: int, max_bytes: int) -> str:
        """A job's log. Raises HTTPError 413 when it is too big."""
        return guarded(self._credential, "GitLab", download, f"{self._api}{self._project(repo)}/jobs/{int(job_id)}/trace",
                       self._headers, max_bytes, "GitLab").decode(errors="replace")
