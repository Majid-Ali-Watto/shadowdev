import re
import time
from urllib.parse import quote, urlencode

from ..models.forge import slug, with_words
from .github import GitHub
from .host import MAX_DIFF_BYTES, HostClient
from .refusals import guarded
from .rest import HTTPError, download

PAGE, MAX_PAGES = 50, 20
STATUS = {"success": "success", "skipped": "success", "warning": "success", "failure": "failure", "error": "error"}  # else pending
VERDICTS = {"APPROVED": "APPROVED", "REQUEST_CHANGES": "CHANGES_REQUESTED"}
CAN_PUSH = ("write", "admin", "owner")
OWN_JOB = "/actions/runs/"  # in the address of a status its own Actions reported


class Gitea(HostClient, GitHub):
    """Gitea or Forgejo REST client (a team's own, codeberg.org, gitea.com) acting as one developer with their access
    token (scopes: read user and organization, read and write repository and issue). Its API is close to GitHub's:
    what is not here is done by clients/github.py."""
    platform = "Gitea"

    def __init__(self, token: str, host: str = "codeberg.org"):
        HostClient.__init__(self, token, host)
        self._api = f"https://{host}/api/v1"
        self._headers = {"Authorization": f"token {token}"}
        self._members: dict[tuple[str, str], str] = {}  # (repo, login) -> its association

    def _repo(self, repo: str) -> str:
        return f"/repos/{self._path(repo)}"

    def _pages(self, path: str, pages: int = MAX_PAGES, **query) -> list[dict]:
        found = []
        for page in range(1, pages + 1):
            items = self._request("GET", f"{path}?{urlencode({**query, 'limit': PAGE, 'page': page})}") or []
            found += items
            if len(items) < PAGE:
                break
        return found

    def user(self) -> dict:
        me = self._request("GET", "/user")
        return {"login": me["login"], "id": me["id"], "name": me.get("full_name"), "email": me.get("email")}

    def user_and_expiry(self) -> tuple[dict, float]:
        return self.user(), 0  # it does not say when a token expires

    # Reading a repo

    def ref_commit(self, repo: str, ref: str) -> str | None:
        if re.fullmatch(r"[0-9a-f]{40}", ref):
            return ref
        for kind, commit in (("branches", "id"), ("tags", "sha")):
            try:
                return self._request("GET", f"{self._repo(repo)}/{kind}/{quote(ref, safe='')}")["commit"][commit]
            except HTTPError as e:
                if e.status != 404:
                    raise
        return None

    def files(self, repo: str, commit: str) -> tuple[list[dict], bool]:
        found = []
        for page in range(1, MAX_PAGES + 1):
            tree = self._request("GET", f"{self._repo(repo)}/git/trees/{commit}?recursive=true&per_page=1000&page={page}") or {}
            found += [{"path": e["path"], "size": e.get("size") or 0} for e in tree.get("tree") or [] if e.get("type") == "blob"]
            if not tree.get("truncated"):
                return found, False
        return found, True

    def search_code(self, repo: str, words: str) -> list[str]:
        return []  # its API has none: the files' paths still count

    def search_commits(self, repo: str, words: str) -> list[dict]:
        """Of the latest 200 on the default branch: it has no search for them."""
        return with_words(words, self._pages(f"{self._repo(repo)}/commits", 4), lambda c: c["commit"]["message"])

    def delete_branch(self, repo: str, branch: str) -> None:
        self._request("DELETE", f"{self._repo(repo)}/branches/{quote(branch, safe='')}")

    # Pull requests

    def _pr(self, pr: dict) -> dict:
        head = pr.get("head") or {}
        name = (head.get("repo") or {}).get("full_name")
        return {**pr, "head": {**head, "repo": {"full_name": slug(self.host, name) if name else None}}}

    def create_pr(self, repo: str, base: str, head: str, title: str, body: str, draft: bool = False) -> str:
        try:
            return self._request("POST", f"{self._repo(repo)}/pulls", {
                "title": f"WIP: {title}" if draft else title, "head": head, "base": base, "body": body})["html_url"]
        except HTTPError as e:
            if e.status == 409:  # one is open for the branch: GitHub says so with a 422, which the pipeline knows
                raise HTTPError(str(e), 422) from e
            raise

    def prs_for_branch(self, repo: str, branch: str) -> list[dict]:
        """The repo's own PRs from `branch`, newest first, of its 250 last updated: it can't list them by branch."""
        found = (self._pr(p) for p in self._pages(f"{self._repo(repo)}/pulls", 5, state="all", sort="recentupdate"))
        return sorted((p for p in found if p["head"].get("ref") == branch
                       and ((p["head"].get("repo") or {}).get("full_name") or "").lower() == repo.lower()),
                      key=lambda p: p["number"], reverse=True)

    def open_prs(self, repo: str, login: str) -> list[dict]:
        found = self._pages(f"{self._repo(repo)}/pulls", 4, state="open", sort="recentupdate")
        return [self._pr(p) for p in found if ((p.get("user") or {}).get("login") or "").lower() == login.lower()][:30]

    def search_prs(self, repo: str, words: str) -> list[dict]:
        query = urlencode({"type": "pulls", "state": "all", "q": words, "limit": 5})
        return self._request("GET", f"{self._repo(repo)}/issues?{query}") or []

    def pr(self, repo: str, number: int) -> dict:
        """`mergeable` is no also for a draft and while it is worked out: asked again once, and not said for a draft."""
        path = f"{self._repo(repo)}/pulls/{int(number)}"
        pr = self._request("GET", path)
        if pr.get("mergeable") is False and pr.get("state") == "open" and not pr.get("draft"):
            time.sleep(1)
            pr = self._request("GET", path)
        return self._pr({**pr, "mergeable": None if pr.get("draft") else pr.get("mergeable")})

    def pr_diff(self, repo: str, number: int) -> str:
        return self._download(f"{self._repo(repo)}/pulls/{int(number)}.diff", MAX_DIFF_BYTES)

    # Reviews

    def _association(self, repo: str, login: str) -> str:
        """MEMBER for someone whose comments are acted on: anyone who can comment on a private repo has access to it; on
        a public one, someone who can push, or is in its organization. NONE for a passer-by."""
        known = self._members.get((repo, login.lower()))
        if known:
            return known
        member = bool(login) and bool((self.repo(repo) or {}).get("private"))
        if login and not member:
            who = quote(login, safe="")
            try:
                found = self._request("GET", f"{self._repo(repo)}/collaborators/{who}/permission") or {}
                member = found.get("permission") in CAN_PUSH
            except HTTPError as e:  # only the repo's admins may ask that
                if e.status not in (403, 404):
                    raise
                member = self._answers(f"/orgs/{self._path(repo).split('/')[0]}/members/{who}")
        self._members[repo, login.lower()] = "MEMBER" if member else "NONE"
        return self._members[repo, login.lower()]

    def _answers(self, path: str) -> bool:
        try:
            self._request("GET", path)
            return True
        except HTTPError as e:
            if e.status in (303, 302, 403, 404):
                return False
            raise

    def review_threads(self, repo: str, number: int) -> tuple[str, list[dict]]:
        """As GitHub.review_threads. The comments on one line are one thread, whose id names its repo, PR and line too."""
        path = f"{self._repo(repo)}/pulls/{int(number)}"
        pr = self._request("GET", path)
        lines: dict[tuple, list[dict]] = {}
        for review in self._pages(f"{path}/reviews"):
            if review.get("comments_count") and review.get("state") != "PENDING":
                for c in self._request("GET", f"{path}/reviews/{review['id']}/comments") or []:
                    lines.setdefault((c["path"], c.get("position") or 0, c.get("original_position") or 0), []).append(c)
        threads = []
        for (file, new, old), said in lines.items():
            said.sort(key=lambda c: (c["created_at"], c["id"]))
            threads.append({
                "id": f"{repo}!{int(number)}!{said[0]['id']}!{new}!{old}!{file}", "hunk": said[0].get("diff_hunk") or "",
                "resolved": bool(said[0].get("resolver")), "path": file, "line": new or old,
                "comments": [{"author": who, "association": self._association(repo, who), "body": c.get("body") or "",
                              "at": c["created_at"]} for c in said for who in [(c.get("user") or {}).get("login") or ""]]})
        return "MERGED" if pr.get("merged") else "OPEN" if pr.get("state") == "open" else "CLOSED", threads

    def reply_to_thread(self, thread_id: str, body: str) -> None:
        repo, number, comment, new, old, file = thread_id.split("!", 5)
        path = f"{self._repo(repo)}/pulls/{int(number)}"
        try:
            self._request("POST", f"{path}/comments/{int(comment)}/replies", {"body": body})
        except HTTPError as e:
            if e.status not in (404, 405):
                raise
            # An older server: another comment on the same line is shown in the thread.
            self._request("POST", f"{path}/reviews", {"event": "COMMENT", "body": "", "comments": [
                {"path": file, "body": body, "new_position": int(new), "old_position": int(old)}]})

    def resolve_thread(self, thread_id: str) -> None:
        repo, _, comment, *_ = thread_id.split("!", 5)
        try:
            self._request("POST", f"{self._repo(repo)}/pulls/comments/{int(comment)}/resolve")
        except HTTPError as e:
            if e.status not in (404, 405):  # an older server can't: the reply says it is done
                raise

    def latest_reviews(self, repo: str, number: int) -> list[dict]:
        verdicts = {}
        for r in sorted(self._pages(f"{self._repo(repo)}/pulls/{int(number)}/reviews"), key=lambda r: r["id"]):
            who = (r.get("user") or {}).get("login") or ""
            if who and r.get("state") in VERDICTS:
                verdicts[who] = None if r.get("dismissed") else VERDICTS[r["state"]]
        return [{"author": who, "association": self._association(repo, who), "state": state}
                for who, state in verdicts.items() if state]

    def create_review(self, repo: str, number: int, event: str, body: str, comments: list[dict] = (),
                      commit_id: str | None = None) -> None:
        path = f"{self._repo(repo)}/pulls/{int(number)}"
        if commit_id and self._request("GET", path)["head"]["sha"] != commit_id:
            raise self._moved_on(repo, number)
        self._request("POST", f"{path}/reviews", {
            "event": "APPROVED" if event == "APPROVE" else event, "body": body, **({"commit_id": commit_id} if commit_id else {}),
            "comments": [{"path": c["path"], "new_position": c["line"], "body": c["body"]} for c in comments]})

    # CI: what reports as a commit status, and the jobs of its own Actions with their logs

    def ci_state(self, repo: str, number: int) -> tuple[str, str | None]:
        sha = self._request("GET", f"{self._repo(repo)}/pulls/{int(number)}")["head"]["sha"]
        states = {s["state"] for s in self._statuses(repo, sha)}
        return sha, next((s.upper() for s in ("failure", "error", "pending", "success") if s in states), None)

    def _statuses(self, repo: str, sha: str) -> list[dict]:
        newest = {}
        for s in sorted(self._pages(f"{self._repo(repo)}/commits/{sha}/statuses"), key=lambda s: s["id"]):
            newest[s.get("context")] = {"context": s.get("context"), "state": STATUS.get(s.get("status"), "pending"),
                                        "description": s.get("description"), "target_url": s.get("target_url")}
        return list(newest.values())

    def check_runs(self, repo: str, sha: str) -> list[dict]:
        """The jobs of the commit's Actions runs; none on a server too old to list them (they are `statuses` then)."""
        actions, jobs = f"{self._repo(repo)}/actions/runs", []
        try:
            for r in (self._request("GET", f"{actions}?head_sha={sha}&limit={PAGE}") or {}).get("workflow_runs") or []:
                jobs += (self._request("GET", f"{actions}/{int(r['id'])}/jobs?limit={PAGE}") or {}).get("jobs") or []
        except HTTPError as e:
            if e.status in (403, 404, 405):
                return []
            raise
        return [{"id": j["id"], "name": j.get("name") or "job", "status": j.get("status"), "conclusion": j.get("conclusion"),
                 "html_url": j.get("html_url"), "log": True} for j in jobs]

    def statuses(self, repo: str, sha: str) -> list[dict]:
        own = bool(self.check_runs(repo, sha))
        return [s for s in self._statuses(repo, sha) if not (own and OWN_JOB in (s["target_url"] or ""))]

    def job_log(self, repo: str, job_id: int, max_bytes: int) -> str:
        path = f"{self._api}{self._repo(repo)}/actions/jobs/{int(job_id)}/logs"
        try:
            data = guarded(self._credential, self.platform, download, path, self._headers, max_bytes, self.platform)
        except HTTPError as e:  # kept in a storage of its own: fetched without the token
            if not (300 <= e.status < 400 and str(e.location or "").startswith("https://")):
                raise
            data = download(e.location, {}, max_bytes, self.platform)
        return data.decode(errors="replace")
