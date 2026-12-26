import base64
import calendar
import re
import time
from urllib.parse import quote, urlencode

from ..models.forge import GITHUB_COM, host_of, path_of, slug
from .refusals import guarded, key
from .rest import HTTPError, download, redirect_location, request, request_json

API = "https://api.github.com"
MAX_DIFF_BYTES = 2 * 1024**2

THREADS_QUERY = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) { state
    reviewThreads(first: 100) { nodes { id isResolved path line
      comments(first: 50) { nodes { author { login } authorAssociation body createdAt diffHunk } } } } } } }"""

REVIEWS_QUERY = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) {
    latestOpinionatedReviews(first: 100) { nodes { state authorAssociation author { login } } } } } }"""

CI_QUERY = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) { headRefOid
    commits(last: 1) { nodes { commit { statusCheckRollup { state } } } } } } }"""


def expiry(header: str | None) -> float:
    """GitHub's GitHub-Authentication-Token-Expiration header ("2026-12-31 23:59:59 UTC", or with
    an offset like "-0700") as a timestamp; 0 without one, or in a form not known."""
    text = (header or "").strip()
    try:
        if text.endswith(" UTC"):
            return float(calendar.timegm(time.strptime(text, "%Y-%m-%d %H:%M:%S UTC")))
        if text:
            parsed = time.strptime(text, "%Y-%m-%d %H:%M:%S %z")
            return float(calendar.timegm(parsed) - parsed.tm_gmtoff)
    except ValueError:
        pass
    return 0


class GitHub:
    """GitHub REST client acting as one developer with their personal access token: fine-grained
    (Contents and Pull requests read & write on the project repos) or classic (`repo` scope).
    `host`: github.com, or a GitHub Enterprise Server."""

    def __init__(self, token: str, host: str = GITHUB_COM):
        self.host = host
        self._api = API if host == GITHUB_COM else f"https://{host}/api/v3"
        self._credential = key(token)  # a token GitHub keeps refusing is not sent again (refusals.py)
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _request(self, method: str, path: str, body: dict | None = None):
        return guarded(self._credential, "GitHub", request_json, method, self._api + path, self._headers, body, "GitHub")

    def _path(self, owner_repo: str) -> str:
        """owner/name, of a repo on this client's host: the token is never used for another's."""
        if host_of(owner_repo) != self.host:
            raise HTTPError(f"{owner_repo} is not on {self.host}, where this account is", 404)
        return path_of(owner_repo)

    def user(self) -> dict:
        return self._request("GET", "/user")

    def user_and_expiry(self) -> tuple[dict, float]:
        """The token's user, and when the token expires (0: never, or GitHub did not say)."""
        user, headers = guarded(self._credential, "GitHub", request, "GET", self._api + "/user", self._headers, label="GitHub")
        return user, expiry(headers.get("GitHub-Authentication-Token-Expiration"))

    def repo(self, owner_repo: str) -> dict | None:
        """The repo as this token sees it (permissions, description, default_branch); None if it can't."""
        try:
            return self._request("GET", f"/repos/{self._path(owner_repo)}")
        except HTTPError as e:
            if e.status in (403, 404):
                return None
            raise

    def can_push(self, owner_repo: str) -> bool:
        repo = self.repo(owner_repo)
        return bool(repo and (repo.get("permissions") or {}).get("push"))

    def create_pr(self, owner_repo: str, base: str, head: str, title: str, body: str, draft: bool = False) -> str:
        """Open a PR (a draft one: not ready for review yet); returns its URL."""
        pr = self._request("POST", f"/repos/{self._path(owner_repo)}/pulls",
                           {"title": title, "head": head, "base": base, "body": body, "draft": draft})
        return pr["html_url"]

    def prs_for_branch(self, owner_repo: str, branch: str) -> list[dict]:
        """The repo's PRs from `branch` (open, closed and merged), newest first."""
        query = urlencode({"head": f"{self._path(owner_repo).split('/')[0]}:{branch}", "state": "all", "per_page": 20})
        return self._request("GET", f"/repos/{self._path(owner_repo)}/pulls?{query}") or []

    def open_prs(self, owner_repo: str, login: str) -> list[dict]:
        """The open PRs that `login` made in the repo, newest first (at most 30): number, title, draft, created_at."""
        query = urlencode({"q": f"repo:{self._path(owner_repo)} is:pr is:open author:{login}", "sort": "created", "order": "desc",
                           "per_page": 30})
        return (self._request("GET", f"/search/issues?{query}") or {}).get("items") or []

    def search_prs(self, owner_repo: str, words: str) -> list[dict]:
        """The repo's PRs (any state) whose title or text has the words, best match first (at most 5): number, title,
        state, user.login, created_at."""
        query = urlencode({"q": f"repo:{self._path(owner_repo)} is:pr {words} in:title,body", "per_page": 5})
        return (self._request("GET", f"/search/issues?{query}") or {}).get("items") or []

    def search_commits(self, owner_repo: str, words: str) -> list[dict]:
        """The repo's commits on its default branch whose message has the words (at most 5): sha, commit.message,
        commit.author.{name, date}, author.login."""
        query = urlencode({"q": f"repo:{self._path(owner_repo)} {words}", "per_page": 5})
        return (self._request("GET", f"/search/commits?{query}") or {}).get("items") or []

    # Reading a repo at a branch, tag or commit (without a checkout)

    def ref_commit(self, owner_repo: str, ref: str) -> str | None:
        """The commit a branch or tag of the repo points to (or the commit itself, given its 40 hex digits); None when
        there is no such ref."""
        if re.fullmatch(r"[0-9a-f]{40}", ref):
            return ref
        for kind in ("heads", "tags"):
            try:
                found = self._request("GET", f"/repos/{self._path(owner_repo)}/git/ref/{kind}/{quote(ref, safe='/')}")
            except HTTPError as e:
                if e.status in (404, 409):
                    continue
                raise
            if isinstance(found, dict) and (found.get("object") or {}).get("type") in ("commit", "tag"):
                return self._commit_of(owner_repo, found["object"])
        return None

    def _commit_of(self, owner_repo: str, obj: dict) -> str:
        """A tag object points at the commit; a branch (or a lightweight tag) is the commit."""
        if obj["type"] == "tag":
            obj = (self._request("GET", f"/repos/{self._path(owner_repo)}/git/tags/{obj['sha']}") or {}).get("object") or obj
        return obj["sha"]

    def default_branch(self, owner_repo: str) -> str | None:
        return (self.repo(owner_repo) or {}).get("default_branch")

    def files(self, owner_repo: str, commit: str) -> tuple[list[dict], bool]:
        """([{path, size}] of every file in the commit, whether GitHub cut the list short for a huge repo)."""
        tree = self._request("GET", f"/repos/{self._path(owner_repo)}/git/trees/{commit}?recursive=1") or {}
        return ([{"path": e["path"], "size": e.get("size") or 0} for e in tree.get("tree") or [] if e.get("type") == "blob"],
                bool(tree.get("truncated")))

    def file_text(self, owner_repo: str, path: str, commit: str, max_bytes: int) -> str | None:
        """One file of the commit as text; None when it is bigger than `max_bytes`, is not a file or is binary."""
        found = self._request("GET", f"/repos/{self._path(owner_repo)}/contents/{quote(path, safe='/')}?ref={commit}")
        if not isinstance(found, dict) or found.get("encoding") != "base64" or (found.get("size") or 0) > max_bytes:
            return None
        data = base64.b64decode(found.get("content") or "")
        return None if b"\0" in data else data.decode(errors="replace")

    def search_code(self, owner_repo: str, words: str) -> list[str]:
        """Paths of the repo's files (on its default branch) that have the words, best match first (at most 5)."""
        query = urlencode({"q": f"{words} repo:{self._path(owner_repo)}", "per_page": 5})
        return [i["path"] for i in (self._request("GET", f"/search/code?{query}") or {}).get("items") or [] if i.get("path")]

    def delete_branch(self, owner_repo: str, branch: str) -> None:
        self._request("DELETE", f"/repos/{self._path(owner_repo)}/git/refs/heads/{quote(branch, safe='')}")

    # Reviews

    def pr(self, owner_repo: str, number: int) -> dict:
        pr = self._request("GET", f"/repos/{self._path(owner_repo)}/pulls/{number}")
        repo = (pr.get("head") or {}).get("repo") if self.host != GITHUB_COM else None
        if repo and repo.get("full_name"):  # compared with the repo's slug, to tell a fork's PR
            repo["full_name"] = slug(self.host, repo["full_name"])
        return pr

    def pr_diff(self, owner_repo: str, number: int) -> str:
        """The PR's changes as a unified diff. Raises HTTPError 413 when it is over MAX_DIFF_BYTES."""
        headers = {**self._headers, "Accept": "application/vnd.github.diff"}
        return guarded(self._credential, "GitHub", download, f"{self._api}/repos/{self._path(owner_repo)}/pulls/{number}", headers,
                       MAX_DIFF_BYTES, "GitHub").decode(errors="replace")

    def _graphql(self, query: str, **variables) -> dict:
        url = f"{API}/graphql" if self.host == GITHUB_COM else f"https://{self.host}/api/graphql"
        data = guarded(self._credential, "GitHub", request_json, "POST", url, self._headers,
                       {"query": query, "variables": variables}, "GitHub") or {}
        if data.get("errors"):
            raise HTTPError(f"GitHub GraphQL: {str(data['errors'])[:300]}", 400)
        return data.get("data") or {}

    def review_threads(self, owner_repo: str, number: int) -> tuple[str, list[dict]]:
        """(the PR's state: OPEN, CLOSED or MERGED; its review threads). A thread: id, resolved,
        path, line, hunk (the code it is on), and comments [{author, association, body, at}]."""
        owner, name = self._path(owner_repo).split("/")
        pr = (self._graphql(THREADS_QUERY, owner=owner, name=name, number=number).get("repository") or {}).get("pullRequest")
        if not pr:
            raise HTTPError(f"GitHub: no pull request {owner_repo}#{number}", 404)
        threads = []
        for node in pr["reviewThreads"]["nodes"]:
            comments = node["comments"]["nodes"]
            threads.append({
                "id": node["id"], "resolved": node["isResolved"], "path": node["path"], "line": node["line"],
                "hunk": comments[0]["diffHunk"] if comments else "",
                "comments": [{"author": (c.get("author") or {}).get("login") or "", "association": c["authorAssociation"],
                              "body": c["body"], "at": c["createdAt"]} for c in comments]})
        return pr["state"], threads

    def latest_reviews(self, owner_repo: str, number: int) -> list[dict]:
        """Each reviewer's current verdict on the PR, [{author, association, state}], state APPROVED or
        CHANGES_REQUESTED (a comment-only or dismissed review is not one)."""
        owner, name = self._path(owner_repo).split("/")
        pr = (self._graphql(REVIEWS_QUERY, owner=owner, name=name, number=number).get("repository") or {}).get("pullRequest")
        if not pr:
            raise HTTPError(f"GitHub: no pull request {owner_repo}#{number}", 404)
        return [{"author": (r.get("author") or {}).get("login") or "", "association": r["authorAssociation"], "state": r["state"]}
                for r in pr["latestOpinionatedReviews"]["nodes"]]

    def reply_to_thread(self, thread_id: str, body: str) -> None:
        self._graphql("mutation($thread: ID!, $body: String!) { addPullRequestReviewThreadReply(input: "
                      "{pullRequestReviewThreadId: $thread, body: $body}) { clientMutationId } }", thread=thread_id, body=body)

    def resolve_thread(self, thread_id: str) -> None:
        self._graphql("mutation($thread: ID!) { resolveReviewThread(input: {threadId: $thread}) { clientMutationId } }",
                      thread=thread_id)

    def create_review(self, owner_repo: str, number: int, event: str, body: str, comments: list[dict] = (),
                      commit_id: str | None = None) -> None:
        """Submit a review: event APPROVE or COMMENT; `comments`: [{path, line, body}] on lines of the diff.
        `commit_id`: the head commit that was reviewed. GitHub then holds the review to that commit, so a
        push after the review is not approved with it."""
        review = {"event": event, "body": body,
                  "comments": [{"path": c["path"], "line": c["line"], "side": "RIGHT", "body": c["body"]} for c in comments]}
        if commit_id:
            review["commit_id"] = commit_id
        self._request("POST", f"/repos/{self._path(owner_repo)}/pulls/{number}/reviews", review)

    # CI

    def ci_state(self, owner_repo: str, number: int) -> tuple[str, str | None]:
        """(the PR's head commit, the combined state of its checks and statuses: SUCCESS, FAILURE,
        ERROR, PENDING or EXPECTED; None when it has none)."""
        owner, name = self._path(owner_repo).split("/")
        pr = (self._graphql(CI_QUERY, owner=owner, name=name, number=number).get("repository") or {}).get("pullRequest")
        if not pr:
            raise HTTPError(f"GitHub: no pull request {owner_repo}#{number}", 404)
        commits = pr["commits"]["nodes"]
        rollup = (commits[0]["commit"].get("statusCheckRollup") or {}) if commits else {}
        return pr["headRefOid"], rollup.get("state")

    def check_runs(self, owner_repo: str, sha: str) -> list[dict]:
        """The commit's check runs: [{id, name, status, conclusion, html_url, app: {slug}, output}]."""
        found = self._request("GET", f"/repos/{self._path(owner_repo)}/commits/{sha}/check-runs?per_page=100") or {}
        return found.get("check_runs") or []

    def statuses(self, owner_repo: str, sha: str) -> list[dict]:
        """The commit's statuses (CI that reports without checks): [{context, state, description, target_url}]."""
        return (self._request("GET", f"/repos/{self._path(owner_repo)}/commits/{sha}/status?per_page=100") or {}).get("statuses") or []

    def job_log(self, owner_repo: str, job_id: int, max_bytes: int) -> str:
        """A GitHub Actions job's log. GitHub answers with a redirect to a short-lived signed URL on
        another host, which is fetched without the token. Raises HTTPError 413 when it is too big."""
        url = guarded(self._credential, "GitHub", redirect_location,
                      f"{self._api}/repos/{self._path(owner_repo)}/actions/jobs/{job_id}/logs", self._headers, "GitHub")
        return download(url, {}, max_bytes, "GitHub").decode(errors="replace")

    def comment(self, owner_repo: str, number: int, body: str) -> None:
        """A plain comment on the PR's conversation."""
        self._request("POST", f"/repos/{self._path(owner_repo)}/issues/{number}/comments", {"body": body})
