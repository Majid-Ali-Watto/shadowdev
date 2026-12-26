import re
from urllib.parse import quote, urlencode

from ..models.forge import host_of, path_of, with_words
from .refusals import guarded, key
from .rest import HTTPError, download, request_json

API = "https://api.bitbucket.org/2.0"
MAX_DIFF_BYTES = 2 * 1024**2
MAX_PAGES = 20
STATES = ("OPEN", "MERGED", "DECLINED", "SUPERSEDED")
VERDICTS = {"approved": "APPROVED", "changes_requested": "CHANGES_REQUESTED"}
STATUS = {"SUCCESSFUL": "success", "FAILED": "failure", "STOPPED": "error", "INPROGRESS": "pending"}
PIPELINE_RE = re.compile(r"/pipelines/results/([0-9]+)")  # where the status of a Bitbucket pipeline points


def _quoted(text: str) -> str:
    """A string in Bitbucket's query language (q=)."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Bitbucket:
    """Bitbucket Cloud REST client acting as one developer with their Atlassian API token (scopes: read and write
    repositories and pull requests, read pipelines, user and workspace). It answers as clients/github.py does."""

    def __init__(self, token: str, host: str = "bitbucket.org"):
        self.host = host
        self._credential = key(token)  # a token Bitbucket keeps refusing is not sent again (refusals.py)
        self._headers = {"Authorization": f"Bearer {token}"}
        self._me: dict | None = None
        self._members: dict[tuple[str, str], str] = {}  # (repo, account) -> its association

    # Requests

    def _request(self, method: str, path: str, body: dict | None = None):
        return guarded(self._credential, "Bitbucket", request_json, method, API + path, self._headers, body, "Bitbucket")

    def _mine(self, repo: str) -> str:
        """The repo, when it is on this client's host: the token is never used for another's."""
        if host_of(repo) != self.host:
            raise HTTPError(f"{repo} is not on {self.host}, where this account is", 404)
        return repo

    def _repo(self, repo: str) -> str:
        """The repo's API path."""
        return f"/repositories/{path_of(self._mine(repo))}"

    def _pull(self, repo: str, number: int) -> str:
        return f"{self._repo(repo)}/pullrequests/{int(number)}"

    def _pages(self, path: str, query: dict, pages: int = MAX_PAGES) -> tuple[list[dict], bool]:
        """(every item of a list, whether it was cut short). The next page's address is followed only at the API."""
        found, url = [], f"{path}?{urlencode({**query, 'pagelen': 100})}"
        for _ in range(pages):
            data = self._request("GET", url) or {}
            found += data.get("values") or []
            following = str(data.get("next") or "")
            if not following.startswith(API + "/"):
                return found, False
            url = following[len(API):]
        return found, True

    def _text(self, url: str, max_bytes: int) -> str:
        """A file of the API as text. It may redirect: within the API as the developer, elsewhere without the token."""
        try:
            data = guarded(self._credential, "Bitbucket", download, url, self._headers, max_bytes, "Bitbucket")
        except HTTPError as e:
            target = str(e.location or "")
            if not (300 <= e.status < 400 and target.startswith("https://")):
                raise
            data = download(target, self._headers if target.startswith(API + "/") else {}, max_bytes, "Bitbucket")
        return data.decode(errors="replace")

    # The account

    def _user(self) -> dict:
        self._me = self._me or self._request("GET", "/user")
        return self._me

    def user(self) -> dict:
        me = self._user()
        emails = (self._request("GET", "/user/emails") or {}).get("values") or []
        email = next((e["email"] for e in emails if e.get("is_primary")), None)
        return {"login": me.get("nickname") or me["account_id"], "id": me["account_id"], "name": me.get("display_name"),
                "email": email}

    def user_and_expiry(self) -> tuple[dict, float]:
        """The token's user; Bitbucket does not say when a token expires (0)."""
        return self.user(), 0

    def _login(self, account: dict | None) -> str:
        """The nickname; with the account's ID when it is another's with the developer's own: nicknames are not
        unique, and nobody's words may pass for theirs."""
        account = account or {}
        name, mine = account.get("nickname") or account.get("display_name") or "", self._user()
        same = name.lower() == (mine.get("nickname") or "").lower() and account.get("account_id") != mine["account_id"]
        return f"{name} ({account.get('account_id') or 'unknown'})" if same else name

    # Repos

    def repo(self, repo: str) -> dict | None:
        """The repo as this token sees it (permissions, description, default_branch); None if it can't."""
        try:
            found = self._request("GET", self._repo(repo))
            path = path_of(repo)
            mine = self._request("GET", f"/user/workspaces/{path.split('/')[0]}/permissions/repositories?"
                                 + urlencode({"q": f"repository.full_name={_quoted(path)}"})) or {}
        except HTTPError as e:
            if e.status in (403, 404):
                return None
            raise
        push = any(p.get("permission") in ("write", "admin") for p in mine.get("values") or []
                   if ((p.get("repository") or {}).get("full_name") or "").lower() == path.lower())
        return {"description": found.get("description"), "default_branch": (found.get("mainbranch") or {}).get("name"),
                "private": bool(found.get("is_private")), "permissions": {"push": push}}

    def can_push(self, repo: str) -> bool:
        return bool((self.repo(repo) or {}).get("permissions", {}).get("push"))

    def default_branch(self, repo: str) -> str | None:
        return (self.repo(repo) or {}).get("default_branch")

    def ref_commit(self, repo: str, ref: str) -> str | None:
        """The commit of a branch, a tag or a commit; None when there is no such ref."""
        if re.fullmatch(r"[0-9a-f]{40}", ref):
            return ref
        for kind in ("branches", "tags"):
            try:
                return self._request("GET", f"{self._repo(repo)}/refs/{kind}/{quote(ref, safe='')}")["target"]["hash"]
            except HTTPError as e:
                if e.status != 404:
                    raise
        return None

    def files(self, repo: str, commit: str) -> tuple[list[dict], bool]:
        """([{path, size}] of every file in the commit, whether the list was cut short for a huge repo)."""
        tree, cut = self._pages(f"{self._repo(repo)}/src/{commit}/", {"max_depth": 20, "q": 'type="commit_file"'})
        return [{"path": e["path"], "size": e.get("size") or 0} for e in tree if e.get("type") == "commit_file"], cut

    def file_text(self, repo: str, path: str, commit: str, max_bytes: int) -> str | None:
        """One file of the commit as text; None when it is bigger than `max_bytes` or is binary."""
        try:
            text = self._text(f"{API}{self._repo(repo)}/src/{commit}/{quote(path, safe='/')}", max_bytes)
        except HTTPError as e:
            if e.status == 413:
                return None
            raise
        return None if "\0" in text else text

    def search_code(self, repo: str, words: str) -> list[str]:
        """Paths of the repo's files (on its default branch) that have the words (at most 5); none in a workspace that
        has not switched code search on (404), where the files' paths still count."""
        workspace, name = path_of(self._mine(repo)).split("/")
        try:
            found = self._request("GET", f"/workspaces/{workspace}/search/code?"
                                  + urlencode({"search_query": f"{words} repo:{name}", "pagelen": 5})) or {}
        except HTTPError as e:
            if e.status == 404:
                return []
            raise
        return list(dict.fromkeys(v["file"]["path"] for v in found.get("values") or [] if (v.get("file") or {}).get("path")))

    def search_commits(self, repo: str, words: str) -> list[dict]:
        """The latest commits of the default branch whose message has the words (at most 5): Bitbucket has no search for
        them, so its last 200 are looked through."""
        latest = self._pages(f"{self._repo(repo)}/commits/{quote(self.default_branch(repo) or '', safe='')}", {}, 2)[0]
        return with_words(words, ({"sha": c.get("hash"), "commit": {"message": c.get("message"), "author": {
            "name": self._login((c.get("author") or {}).get("user")) or (c.get("author") or {}).get("raw"), "date": c.get("date")}}}
            for c in latest), lambda c: c["commit"]["message"])

    def delete_branch(self, repo: str, branch: str) -> None:
        self._request("DELETE", f"{self._repo(repo)}/refs/branches/{quote(branch, safe='')}")

    # Pull requests

    def _pr(self, p: dict) -> dict:
        ends = {side: p.get(side) or {} for side in ("source", "destination")}
        sha = {side: (end.get("commit") or {}).get("hash") or "" for side, end in ends.items()}
        source = (ends["source"].get("repository") or {}).get("full_name")
        return {"number": p["id"], "title": p.get("title"), "body": (p.get("summary") or {}).get("raw"),
                "html_url": p["links"]["html"]["href"], "state": "open" if p.get("state") == "OPEN" else "closed",
                "merged": p.get("state") == "MERGED", "merged_at": p.get("updated_on") if p.get("state") == "MERGED" else None,
                "created_at": p.get("created_on"), "draft": bool(p.get("draft")), "user": {"login": self._login(p.get("author"))},
                "head": {"ref": (ends["source"].get("branch") or {}).get("name"), "sha": sha["source"],
                         "repo": {"full_name": f"{self.host}/{source}" if source else None}},
                "base": {"ref": (ends["destination"].get("branch") or {}).get("name"), "sha": sha["destination"]}}

    def _whole(self, repo: str, pr: dict) -> dict:
        """The PR with its head commit in full: Bitbucket gives the first 12 digits, git and the reviews compare all."""
        if 0 < len(pr["head"]["sha"]) < 40:
            pr["head"]["sha"] = self._request("GET", f"{self._repo(repo)}/commit/{pr['head']['sha']}")["hash"]
        return pr

    def create_pr(self, repo: str, base: str, head: str, title: str, body: str, draft: bool = False) -> str:
        return self._request("POST", f"{self._repo(repo)}/pullrequests", {
            "title": title, "source": {"branch": {"name": head}}, "destination": {"branch": {"name": base}},
            "description": body, "draft": draft})["links"]["html"]["href"]

    def _list(self, repo: str, q: str, states=STATES, limit: int = 20) -> list[dict]:
        query = [("q", q), ("sort", "-created_on"), ("pagelen", limit), *(("state", s) for s in states)]
        found = self._request("GET", f"{self._repo(repo)}/pullrequests?{urlencode(query)}") or {}
        return [self._pr(p) for p in found.get("values") or []]

    def prs_for_branch(self, repo: str, branch: str) -> list[dict]:
        """The repo's own PRs from `branch` (open, declined and merged), newest first."""
        found = [p for p in self._list(repo, f"source.branch.name={_quoted(branch)}")
                 if (p["head"]["repo"]["full_name"] or "").lower() == repo.lower()]
        return [self._whole(repo, p) if p["merged"] else p for p in found]

    def open_prs(self, repo: str, login: str) -> list[dict]:
        """The developer's own open PRs in the repo (`login` is theirs), newest first."""
        return self._list(repo, f"author.account_id={_quoted(self._user()['account_id'])}", ("OPEN",), 30)

    def search_prs(self, repo: str, words: str) -> list[dict]:
        return self._list(repo, f"title~{_quoted(words)}", limit=5)

    def pr(self, repo: str, number: int) -> dict:
        pr = self._whole(repo, self._pr(self._request("GET", self._pull(repo, number))))
        return {**pr, "mergeable": self._mergeable(repo, number) if pr["state"] == "open" else None}

    def _mergeable(self, repo: str, number: int) -> bool | None:
        """Whether the PR merges without conflicts; None when Bitbucket can't say."""
        try:
            checks = (self._request("GET", f"{self._pull(repo, number)}/mergeability/checks") or {}).get("values") or []
        except HTTPError as e:
            if e.status == 401:
                raise
            return None
        reason = next((c.get("reason") for c in checks if c.get("type") == "git_mergeability_check"), None)
        return {"conflicts": False, "clean": True}.get(reason)

    def pr_diff(self, repo: str, number: int) -> str:
        """The PR's changes as a unified diff. Raises HTTPError 413 when it is over MAX_DIFF_BYTES."""
        return self._text(f"{API}{self._pull(repo, number)}/diff", MAX_DIFF_BYTES)

    # Reviews

    def _association(self, repo: str, account: dict | None) -> str:
        """MEMBER for someone whose comments are acted on: anyone who can comment on a private repo has access
        to it; on a public one, a member of its workspace. NONE for a passer-by."""
        who = (account or {}).get("account_id") or ""
        if (repo, who) not in self._members:
            private = (self._request("GET", self._repo(repo)) or {}).get("is_private") if who else False
            member = bool(private)
            if who and not private:
                try:
                    self._request("GET", f"/workspaces/{path_of(repo).split('/')[0]}/members/{quote(who, safe='')}")
                    member = True
                except HTTPError as e:
                    if e.status not in (403, 404):
                        raise
            self._members[repo, who] = "MEMBER" if member else "NONE"
        return self._members[repo, who]

    def review_threads(self, repo: str, number: int) -> tuple[str, list[dict]]:
        """(the PR's state: OPEN, CLOSED or MERGED; its threads on lines of the diff), as GitHub.review_threads.
        A thread's id names its repo and PR too, which Bitbucket needs to answer it."""
        state = (self._request("GET", self._pull(repo, number)) or {}).get("state")
        comments = {c["id"]: c for c in self._pages(f"{self._pull(repo, number)}/comments", {"sort": "created_on"})[0]}

        def root(c: dict) -> int:
            seen = set()
            while (up := (c.get("parent") or {}).get("id")) in comments and up not in seen:
                seen.add(up)
                c = comments[up]
            return c["id"]

        threads: dict[int, list[dict]] = {}
        for c in comments.values():
            threads.setdefault(root(c), []).append(c)
        found = []
        for first, said in threads.items():
            inline, said = comments[first].get("inline"), [c for c in said if not (c.get("deleted") or c.get("pending"))]
            if not inline or not said:
                continue
            found.append({
                "id": f"{repo}!{int(number)}!{first}", "hunk": "", "resolved": bool(comments[first].get("resolution")),
                "path": inline.get("path"), "line": inline.get("to") or inline.get("from"),
                "comments": [{"author": self._login(c.get("user")), "association": self._association(repo, c.get("user")),
                              "body": (c.get("content") or {}).get("raw") or "", "at": c["created_on"]}
                             for c in sorted(said, key=lambda c: c["created_on"])]})
        return {"OPEN": "OPEN", "MERGED": "MERGED"}.get(state, "CLOSED"), found

    def reply_to_thread(self, thread_id: str, body: str) -> None:
        repo, number, comment = thread_id.split("!")
        self._request("POST", f"{self._pull(repo, number)}/comments", {"content": {"raw": body}, "parent": {"id": int(comment)}})

    def resolve_thread(self, thread_id: str) -> None:
        repo, number, comment = thread_id.split("!")
        self._request("POST", f"{self._pull(repo, number)}/comments/{int(comment)}/resolve")

    def latest_reviews(self, repo: str, number: int) -> list[dict]:
        """Each reviewer's current verdict on the PR, as GitHub.latest_reviews."""
        people = (self._request("GET", self._pull(repo, number)) or {}).get("participants") or []
        return [{"author": self._login(p.get("user")), "association": self._association(repo, p.get("user")),
                 "state": VERDICTS[p["state"]]} for p in people if p.get("state") in VERDICTS]

    def create_review(self, repo: str, number: int, event: str, body: str, comments: list[dict] = (),
                      commit_id: str | None = None) -> None:
        """Submit a review: event APPROVE or COMMENT; `comments`: [{path, line, body}]. `commit_id`: the head commit
        that was reviewed; one that moved on since is neither approved nor commented on."""
        if commit_id and self._whole(repo, self._pr(self._request("GET", self._pull(repo, number))))["head"]["sha"] != commit_id:
            raise HTTPError(f"Bitbucket: {repo}#{number} was updated since it was read", 409)
        if event == "APPROVE":
            self._request("POST", f"{self._pull(repo, number)}/approve")
        for c in comments:
            try:
                self._request("POST", f"{self._pull(repo, number)}/comments",
                              {"content": {"raw": c["body"]}, "inline": {"path": c["path"], "to": c["line"]}})
            except HTTPError as e:
                if e.status not in (400, 422):
                    raise
                self.comment(repo, number, f"`{c['path']}:{c['line']}` {c['body']}")  # not a line of the diff
        if body:
            self.comment(repo, number, body)

    def comment(self, repo: str, number: int, body: str) -> None:
        """A plain comment on the PR's conversation."""
        self._request("POST", f"{self._pull(repo, number)}/comments", {"content": {"raw": body}})

    # CI

    def _statuses(self, repo: str, sha: str) -> list[dict]:
        return self._pages(f"{self._repo(repo)}/commit/{sha}/statuses", {})[0]

    def ci_state(self, repo: str, number: int) -> tuple[str, str | None]:
        """(the PR's head commit, the combined state of its builds as GitHub names it; None when it has none)."""
        sha = self._whole(repo, self._pr(self._request("GET", self._pull(repo, number))))["head"]["sha"]
        states = {STATUS.get(s.get("state"), "pending") for s in self._statuses(repo, sha)}
        return sha, next((s.upper() for s in ("failure", "error", "pending", "success") if s in states), None)

    def check_runs(self, repo: str, sha: str) -> list[dict]:
        """The failed steps of the commit's Bitbucket pipelines, whose logs can be read; the other builds are
        `statuses`."""
        failed = {int(m.group(1)) for s in self._statuses(repo, sha) if s.get("state") == "FAILED"
                  and (m := PIPELINE_RE.search(s.get("url") or ""))}
        if not failed:
            return []
        found = self._request("GET", f"{self._repo(repo)}/pipelines?" + urlencode({"sort": "-created_on", "pagelen": 100})) or {}
        steps = []
        for pipeline in found.get("values") or []:
            if pipeline.get("build_number") not in failed:
                continue
            path = f"{self._repo(repo)}/pipelines/{quote(pipeline['uuid'], safe='')}/steps"
            for step in self._pages(path, {})[0]:
                if ((step.get("state") or {}).get("result") or {}).get("name") in ("FAILED", "ERROR"):
                    steps.append({"id": f"{pipeline['uuid']}!{step['uuid']}", "name": step.get("name") or "pipeline step",
                                  "status": "completed", "conclusion": "failure", "log": True,
                                  "html_url": f"https://{self.host}/{path_of(repo)}/pipelines/results/{pipeline['build_number']}"})
        return steps

    def statuses(self, repo: str, sha: str) -> list[dict]:
        """The commit's builds: [{context, state, description, target_url}]."""
        return [{"context": s.get("name") or s.get("key"), "state": STATUS.get(s.get("state"), "pending"),
                 "description": s.get("description"), "target_url": s.get("url")} for s in self._statuses(repo, sha)]

    def job_log(self, repo: str, job_id: str, max_bytes: int) -> str:
        """A pipeline step's log. Raises HTTPError 413 when it is too big."""
        pipeline, step = (quote(part, safe="") for part in job_id.split("!"))
        return self._text(f"{API}{self._repo(repo)}/pipelines/{pipeline}/steps/{step}/log", max_bytes)
