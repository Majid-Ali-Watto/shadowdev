"""Azure DevOps Services: its repos as a code host here, its boards as an issue tracker in azure_boards.py."""
import base64
import difflib
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urlencode

from ..models.forge import AZURE, pr_url, with_words
from .host import MAX_DIFF_BYTES, HostClient
from .refusals import guarded
from .rest import HTTPError, download, request_json

API_VERSION = "7.1"
PROFILE = "https://app.vssps.visualstudio.com/_apis/profile/profiles/me"
GIT_SECURITY, CONTRIBUTE = "2e9eb7ed-3c0a-47d4-87c1-0ffdd275fd87", 4  # who may push to a repo
ZEROS = "0" * 40
MAX_DIFF_FILES = 300
RESOLVED = ("fixed", "closed", "wontFix", "byDesign")
STATUS = {"succeeded": "success", "notApplicable": "success", "partiallySucceeded": "success", "failed": "failure", "error": "error"}
WAITING_FOR_AUTHOR = -5


def moment(at: str | None) -> str:
    """A time as Azure writes it (up to 7 digits of a second) in milliseconds, so that times compare as text."""
    head, _, rest = str(at or "").rstrip("Z").partition(".")
    return f"{head}.{rest[:3].ljust(3, '0')}Z"


class Azure(HostClient):
    """Requests to Azure DevOps Services as one developer. A personal access token goes as a password, the token of an
    Entra sign-in (`bearer`) as it is."""
    platform = "Azure DevOps"

    def __init__(self, token: str, host: str = AZURE, bearer: bool = False, credential: str | None = None):
        super().__init__(token, host)
        self._api = f"https://{AZURE}"
        self._credential = credential or self._credential
        self._headers = {"Authorization": f"Bearer {token}" if bearer else
                         f"Basic {base64.b64encode(f':{token}'.encode()).decode()}"}

    def _call(self, method: str, url: str, body=None, version: str = API_VERSION, headers: dict | None = None):
        """One request. A token it doesn't take is answered with its sign-in page, not a 401."""
        url += f"{'&' if '?' in url else '?'}api-version={version}"
        try:
            return request_json(method, url, {**self._headers, **(headers or {})}, body, self.platform)
        except ValueError:
            raise HTTPError("Azure DevOps did not accept this token", 401) from None
        except HTTPError as e:
            raise HTTPError("Azure DevOps did not accept this token", 401) if e.status in (203, 302) else e from None

    def _request(self, method: str, path: str, body=None, version: str = API_VERSION, headers: dict | None = None):
        return guarded(self._credential, self.platform, self._call, method, self._api + path, body, version, headers)

    def identity(self, org: str) -> dict:
        """The token's user in the organization: {id, uniqueName, displayName}."""
        me = (self._request("GET", f"/{org}/_apis/connectionData", version="7.1-preview") or {}).get("authenticatedUser") or {}
        if not me.get("id") or me["id"].startswith("aaaaaaaa-"):  # its anonymous user, on an organization open to all
            raise HTTPError("Azure DevOps did not accept this token", 401)
        account = ((me.get("properties") or {}).get("Account") or {}).get("$value") or ""
        return {"id": me["id"], "uniqueName": account, "displayName": me.get("providerDisplayName") or account}


class AzureRepos(Azure):
    """Azure Repos as a code host, answering as clients/github.py does. A repo's path is organization/project/repo. Its
    token needs the scopes Code (read, write), Build (read) and User profile (read)."""

    def __init__(self, token: str, host: str = AZURE):
        super().__init__(token, host)
        self._repos: dict[str, dict] = {}
        self._me: dict[str, dict] = {}  # organization -> who the developer is there

    def _org(self, repo: str) -> str:
        return self._path(repo).split("/")[0]

    def _repo(self, repo: str) -> str:
        org, project, name = self._path(repo).split("/")
        return f"/{org}/{project}/_apis/git/repositories/{name}"

    def _pull(self, repo: str, number: int) -> str:
        return f"{self._repo(repo)}/pullrequests/{int(number)}"

    def _get(self, path: str, **query):
        """A GET; `query` with "__" for the dots in Azure's names, and "S" at the start for a "$"."""
        named = {("$" + k[1:] if k.startswith("S") else k).replace("__", "."): v for k, v in query.items()}
        return self._request("GET", f"{path}?{urlencode(named)}" if named else path) or {}

    def _identity(self, repo: str) -> dict:
        org = self._org(repo)
        self._me[org] = self._me.get(org) or self.identity(org)
        return self._me[org]

    # The account

    def user(self) -> dict:
        me = guarded(self._credential, self.platform, self._call, "GET", PROFILE)
        return {"login": me["emailAddress"], "id": me["id"], "name": me.get("displayName"), "email": me["emailAddress"]}

    def user_and_expiry(self) -> tuple[dict, float]:
        return self.user(), 0  # it does not say when a token expires

    # Repos

    def _details(self, repo: str) -> dict:
        self._repos[repo] = self._repos.get(repo) or self._get(self._repo(repo))
        return self._repos[repo]

    def repo(self, repo: str) -> dict | None:
        """The repo as this token sees it (permissions, description, default_branch); None if it can't."""
        try:
            found = self._details(repo)
        except HTTPError as e:
            if e.status in (403, 404):
                return None
            raise
        return {"description": (found.get("project") or {}).get("description"),
                "default_branch": (found.get("defaultBranch") or "").removeprefix("refs/heads/") or None,
                "permissions": {"push": self._pushes(repo, found)}}

    def _pushes(self, repo: str, found: dict) -> bool:
        """Whether the developer may push: as Azure's permissions say, which a token of few scopes may not ask; then by
        deleting a branch that isn't there, which changes nothing and is refused to who can't push."""
        token = quote(f"repoV2/{found['project']['id']}/{found['id']}", safe="")
        try:  # not guarded: it refuses the question, not the token
            answer = self._call("GET", f"{self._api}/{self._org(repo)}/_apis/permissions/{GIT_SECURITY}/{CONTRIBUTE}?tokens={token}")
            return (answer.get("value") or [False])[0] is True
        except HTTPError as e:
            if e.status not in (400, 401, 403):
                raise
        update = [{"name": "refs/heads/no-such-branch-0f3a", "oldObjectId": ZEROS, "newObjectId": ZEROS}]
        try:
            answer = self._request("POST", f"{self._repo(repo)}/refs", update) or {}
        except HTTPError as e:
            if e.status == 403:
                return False
            raise
        return ((answer.get("value") or [{}])[0].get("updateStatus") or "") in ("succeeded", "succeededNonExistentRef")

    def can_push(self, repo: str) -> bool:
        return bool((self.repo(repo) or {}).get("permissions", {}).get("push"))

    def default_branch(self, repo: str) -> str | None:
        return (self._details(repo).get("defaultBranch") or "").removeprefix("refs/heads/") or None

    def _ref(self, repo: str, name: str) -> dict | None:
        found = self._get(f"{self._repo(repo)}/refs", filter=name, peelTags="true").get("value") or []
        return next((r for r in found if r["name"] == f"refs/{name}"), None)

    def ref_commit(self, repo: str, ref: str) -> str | None:
        """The commit of a branch, a tag or a commit; None when there is no such ref."""
        if re.fullmatch(r"[0-9a-f]{40}", ref):
            return ref
        found = self._ref(repo, f"heads/{ref}") or self._ref(repo, f"tags/{ref}")
        return found.get("peeledObjectId") or found["objectId"] if found else None

    def files(self, repo: str, commit: str) -> tuple[list[dict], bool]:
        """([{path, size}] of every file in the commit, False: never cut short). It gives no sizes: 0, and file_text
        refuses a big one."""
        found = self._get(f"{self._repo(repo)}/items", recursionLevel="Full", scopePath="/", versionDescriptor__version=commit,
                          versionDescriptor__versionType="commit").get("value") or []
        return [{"path": i["path"].lstrip("/"), "size": 0} for i in found if i.get("gitObjectType") == "blob"], False

    def file_text(self, repo: str, path: str, commit: str, max_bytes: int) -> str | None:
        """One file of the commit as text; None when it is bigger than `max_bytes` or is binary."""
        query = urlencode({"path": f"/{path}", "versionDescriptor.version": commit, "versionDescriptor.versionType": "commit",
                           "$format": "octetStream", "api-version": API_VERSION})
        try:
            data = guarded(self._credential, self.platform, download, f"{self._api}{self._repo(repo)}/items?{query}",
                           {**self._headers, "Accept": "application/octet-stream"}, max_bytes, self.platform)
        except HTTPError as e:
            if e.status == 413:
                return None
            raise
        return None if b"\0" in data else data.decode(errors="replace")

    def search_code(self, repo: str, words: str) -> list[str]:
        return []  # only with an extension its admin may have installed: the files' paths still count

    def search_commits(self, repo: str, words: str) -> list[dict]:
        """Of the latest 200 on the default branch: it has no search for them."""
        latest = self._get(f"{self._repo(repo)}/commits", **{"searchCriteria.$top": 200}).get("value") or []
        return with_words(words, ({"sha": c["commitId"], "commit": {"message": c.get("comment"), "author": {
            "name": (c.get("author") or {}).get("name"), "date": (c.get("author") or {}).get("date")}}} for c in latest),
            lambda c: c["commit"]["message"])

    def delete_branch(self, repo: str, branch: str) -> None:
        found = self._ref(repo, f"heads/{branch}")
        if not found:
            raise HTTPError(f"Azure DevOps: no branch {branch} in {repo}", 404)
        self._request("POST", f"{self._repo(repo)}/refs", [{"name": found["name"], "oldObjectId": found["objectId"], "newObjectId": ZEROS}])

    # Pull requests

    def _pr(self, repo: str, p: dict) -> dict:
        merged = p.get("status") == "completed"
        ref = lambda name: str(p.get(name) or "").removeprefix("refs/heads/")
        return {"number": p["pullRequestId"], "title": p.get("title"), "body": p.get("description"),
                "html_url": pr_url(repo, p["pullRequestId"]),
                "state": "open" if p.get("status") == "active" else "closed", "merged": merged,
                "merged_at": p.get("closedDate") if merged else None, "created_at": p.get("creationDate"), "draft": bool(p.get("isDraft")),
                "user": {"login": (p.get("createdBy") or {}).get("uniqueName") or ""},
                "head": {"ref": ref("sourceRefName"), "sha": (p.get("lastMergeSourceCommit") or {}).get("commitId"),
                         "repo": {"full_name": None if p.get("forkSource") else repo}},
                "base": {"ref": ref("targetRefName"), "sha": (p.get("lastMergeTargetCommit") or {}).get("commitId")},
                "mergeable": {"conflicts": False, "succeeded": True}.get(p.get("mergeStatus"))}

    def create_pr(self, repo: str, base: str, head: str, title: str, body: str, draft: bool = False) -> str:
        try:
            pr = self._request("POST", f"{self._repo(repo)}/pullrequests", {
                "sourceRefName": f"refs/heads/{head}", "targetRefName": f"refs/heads/{base}", "title": title[:400],
                "description": body[:4000], "isDraft": draft})  # its own limits
        except HTTPError as e:
            if e.status == 409:  # one is open for the branch: GitHub says so with a 422, which the pipeline knows
                raise HTTPError(str(e), 422) from e
            raise
        return pr_url(repo, pr["pullRequestId"])

    def _list(self, repo: str, limit: int, **criteria) -> list[dict]:
        query = {f"searchCriteria.{k}": v for k, v in criteria.items()}
        found = self._get(f"{self._repo(repo)}/pullrequests", **query, Stop=limit).get("value") or []
        return sorted((self._pr(repo, p) for p in found), key=lambda p: p["number"], reverse=True)

    def prs_for_branch(self, repo: str, branch: str) -> list[dict]:
        """The repo's own PRs from `branch` (open, abandoned and merged), newest first."""
        return [p for p in self._list(repo, 20, sourceRefName=f"refs/heads/{branch}", status="all") if p["head"]["repo"]["full_name"]]

    def open_prs(self, repo: str, login: str) -> list[dict]:
        """The developer's own open PRs in the repo (`login` is theirs), newest first."""
        return self._list(repo, 30, creatorId=self._identity(repo)["id"], status="active")

    def search_prs(self, repo: str, words: str) -> list[dict]:
        return with_words(words, self._list(repo, 200, status="all"), lambda p: p["title"])

    def pr(self, repo: str, number: int) -> dict:
        return self._pr(repo, self._get(self._pull(repo, number)))

    def pr_diff(self, repo: str, number: int) -> str:
        """The PR's changes as a unified diff, made here: Azure gives only which files changed. Raises HTTPError 413 when
        they are too many or too large."""
        pr = self.pr(repo, number)
        changes = self._get(f"{self._repo(repo)}/diffs/commits", baseVersion=pr["base"]["sha"], baseVersionType="commit",
                            targetVersion=pr["head"]["sha"], targetVersionType="commit", diffCommonCommit="true", Stop=MAX_DIFF_FILES * 4)
        files = [c for c in changes.get("changes") or [] if not (c.get("item") or {}).get("isFolder")]
        too_big = HTTPError(f"Azure DevOps: the changes of {repo}#{number} are too large to read", 413)
        if len(files) > MAX_DIFF_FILES or changes.get("allChangesIncluded") is False:
            raise too_big

        def one(change: dict) -> str:
            kind, new = str(change.get("changeType") or "").lower(), change["item"]["path"].lstrip("/")
            old = str(change.get("originalPath") or change.get("sourceServerItem") or new).lstrip("/")
            sides = []
            for path, commit, missing in ((old, changes["commonCommit"], "add" in kind.split(", ")),
                                          (new, pr["head"]["sha"], "delete" in kind)):
                text = "" if missing else self.file_text(repo, path, commit, MAX_DIFF_BYTES)
                if text is None:
                    return f"diff --git a/{old} b/{new}\nBinary or very large file {new} changed\n"
                sides.append(text)
            before, after = "/dev/null" if "add" in kind.split(", ") else f"a/{old}", "/dev/null" if "delete" in kind else f"b/{new}"
            lines = difflib.unified_diff(*(s.splitlines() for s in sides), before, after, lineterm="")
            return "\n".join([f"diff --git a/{old} b/{new}", *lines]) + "\n"

        with ThreadPoolExecutor(max_workers=8) as pool:
            text = "".join(pool.map(one, files))
        if len(text.encode()) > MAX_DIFF_BYTES:
            raise too_big
        return text

    # Reviews

    def _association(self, repo: str) -> str:
        """MEMBER for anyone who comments in a private project, as they have access to it; NONE in a public one."""
        return "NONE" if (self._details(repo).get("project") or {}).get("visibility") == "public" else "MEMBER"

    def review_threads(self, repo: str, number: int) -> tuple[str, list[dict]]:
        """As GitHub.review_threads. A thread's id names its repo and PR too, which Azure needs to answer it."""
        state = self._get(self._pull(repo, number)).get("status")
        threads = []
        for t in self._get(f"{self._pull(repo, number)}/threads").get("value") or []:
            where = t.get("threadContext") or {}
            said = [c for c in t.get("comments") or [] if c.get("commentType") == "text" and not c.get("isDeleted")]
            if t.get("isDeleted") or not where.get("filePath") or not said:
                continue
            threads.append({
                "id": f"{repo}!{int(number)}!{t['id']}!{said[0]['id']}", "hunk": "", "resolved": t.get("status") in RESOLVED,
                "path": where["filePath"].lstrip("/"),
                "line": (where.get("rightFileStart") or where.get("leftFileStart") or {}).get("line"),
                "comments": [{"author": c["author"].get("uniqueName") or c["author"]["id"], "association": self._association(repo),
                              "body": c.get("content") or "", "at": moment(c["publishedDate"])} for c in said]})
        return {"active": "OPEN", "completed": "MERGED"}.get(state, "CLOSED"), threads

    def reply_to_thread(self, thread_id: str, body: str) -> None:
        repo, number, thread, first = thread_id.split("!")
        self._request("POST", f"{self._pull(repo, number)}/threads/{int(thread)}/comments",
                      {"content": body, "parentCommentId": int(first), "commentType": "text"})

    def resolve_thread(self, thread_id: str) -> None:
        repo, number, thread, _ = thread_id.split("!")
        self._request("PATCH", f"{self._pull(repo, number)}/threads/{int(thread)}", {"status": "fixed"})

    def latest_reviews(self, repo: str, number: int) -> list[dict]:
        """Each reviewer's current vote, as GitHub.latest_reviews: waiting for the author is asking for changes."""
        people = self._get(self._pull(repo, number)).get("reviewers") or []
        return [{"author": p.get("uniqueName") or p["id"], "association": self._association(repo),
                 "state": "APPROVED" if p["vote"] > 0 else "CHANGES_REQUESTED"}
                for p in people if not p.get("isContainer") and (p.get("vote") or 0) and (p["vote"] > 0 or p["vote"] <= WAITING_FOR_AUTHOR)]

    def create_review(self, repo: str, number: int, event: str, body: str, comments: list[dict] = (),
                      commit_id: str | None = None) -> None:
        """Submit a review: event APPROVE or COMMENT; `comments`: [{path, line, body}]. `commit_id`: the head commit
        that was reviewed; one that moved on since is neither approved nor commented on."""
        if commit_id and self.pr(repo, number)["head"]["sha"] != commit_id:
            raise self._moved_on(repo, number)
        if event == "APPROVE":
            me = self._identity(repo)["id"]
            self._request("PUT", f"{self._pull(repo, number)}/reviewers/{me}", {"id": me, "vote": 10})
        for c in comments:
            line = {"line": c["line"], "offset": 1}
            self._thread(repo, number, c["body"], "active", {"filePath": f"/{c['path']}", "rightFileStart": line, "rightFileEnd": line})
        if body:
            self.comment(repo, number, body)

    def _thread(self, repo: str, number: int, body: str, status: str, where: dict | None = None) -> None:
        self._request("POST", f"{self._pull(repo, number)}/threads", {
            "comments": [{"parentCommentId": 0, "content": body, "commentType": "text"}], "status": status,
            **({"threadContext": where} if where else {})})

    def comment(self, repo: str, number: int, body: str) -> None:
        """A plain comment on the PR's conversation: closed, as an open one can keep a PR from being completed."""
        self._thread(repo, number, body, "closed")

    # CI

    def _builds(self, repo: str, sha: str) -> list[dict]:
        """The newest build of each pipeline that built the commit, by itself or merged for its PR."""
        org, project, _ = self._path(repo).split("/")
        found = self._get(f"/{org}/{project}/_apis/build/builds", repositoryId=self._details(repo)["id"], repositoryType="TfsGit",
                          queryOrder="queueTimeDescending", Stop=200).get("value") or []
        newest: dict[int, dict] = {}
        for b in found:
            if sha in (b.get("sourceVersion"), (b.get("triggerInfo") or {}).get("pr.sourceSha")):
                newest.setdefault((b.get("definition") or {}).get("id"), b)
        return list(newest.values())

    def ci_state(self, repo: str, number: int) -> tuple[str, str | None]:
        """(the PR's head commit, the combined state of its builds and statuses as GitHub names it; None when it has none)."""
        sha = self.pr(repo, number)["head"]["sha"]
        states = {s["state"] for s in self.statuses(repo, sha)}
        for b in self._builds(repo, sha):
            states.add("pending" if b.get("status") != "completed" else STATUS.get(b.get("result")))
        return sha, next((s.upper() for s in ("failure", "error", "pending", "success") if s in states), None)

    def check_runs(self, repo: str, sha: str) -> list[dict]:
        """The commit's builds as GitHub's check runs: of a failed one, its failed steps, whose logs can be read."""
        org, project, _ = self._path(repo).split("/")
        runs = []
        for b in self._builds(repo, sha):
            name, url = (b.get("definition") or {}).get("name") or "build", ((b.get("_links") or {}).get("web") or {}).get("href")
            failed = []
            if b.get("result") == "failed":
                records = self._get(f"/{org}/{project}/_apis/build/builds/{b['id']}/timeline").get("records") or []
                failed = [r for r in records if r.get("type") == "Task" and r.get("result") == "failed" and r.get("log")]
            runs += [{"id": f"{b['id']}!{r['log']['id']}", "name": f"{name}: {r['name']}", "status": "completed", "conclusion": "failure",
                      "html_url": url, "log": True} for r in failed] or [
                     {"id": str(b["id"]), "name": name, "status": "completed" if b.get("status") == "completed" else "in_progress",
                      "conclusion": STATUS.get(b.get("result"), "neutral"), "html_url": url}]
        return runs

    def statuses(self, repo: str, sha: str) -> list[dict]:
        """What other CI reported on the commit: [{context, state, description, target_url}], the newest of each."""
        newest = {}
        for s in sorted(self._get(f"{self._repo(repo)}/commits/{sha}/statuses").get("value") or [], key=lambda s: s.get("id") or 0):
            context = "/".join(filter(None, [(s.get("context") or {}).get("genre"), (s.get("context") or {}).get("name")]))
            newest[context] = {"context": context, "state": STATUS.get(s.get("state"), "pending"), "description": s.get("description"),
                               "target_url": s.get("targetUrl")}
        return list(newest.values())

    def job_log(self, repo: str, job_id: str, max_bytes: int) -> str:
        """A build step's log. Raises HTTPError 413 when it is too big."""
        org, project, _ = self._path(repo).split("/")
        build, log = (int(part) for part in job_id.split("!"))
        return self._download(f"/{org}/{project}/_apis/build/builds/{build}/logs/{log}?api-version={API_VERSION}", max_bytes)
