"""Code hosts: GitHub, GitLab, Bitbucket, Azure DevOps and Gitea, and the ones a team runs itself (GIT_HOSTS in .env).

A repo is known everywhere by one string, its slug: owner/name on github.com, and with its host in front
anywhere else (gitlab.com/group/sub/app, github.acme.com/owner/name, dev.azure.com/org/project/repo). A GitHub owner has no dot, so a
first part with one is always a host. What the code calls `github` (Repo.github, GitHubAccount) is that:
the repo's slug, or the developer's account, on whichever host it is."""
import re
from collections.abc import Iterable
from urllib.parse import quote, urlencode

GITHUB_COM = "github.com"
AZURE = "dev.azure.com"
NAMES = {"github": "GitHub", "gitlab": "GitLab", "bitbucket": "Bitbucket", "azure": "Azure DevOps", "gitea": "Gitea",
         "bitbucket-dc": "Bitbucket Data Center"}
BUILT_IN = {GITHUB_COM: "github", "gitlab.com": "gitlab", "bitbucket.org": "bitbucket", AZURE: "azure", "codeberg.org": "gitea",
            "gitea.com": "gitea"}
SELF_HOSTED = ("github", "gitlab", "gitea", "bitbucket-dc")  # the kinds a team can run itself
ALIASES = {"forgejo": "gitea"}  # the same API
HOSTS = dict(BUILT_IN)  # host -> kind; the only hosts a developer's token is ever sent to
HOST_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+")
_PART = r"[A-Za-z0-9_.-]{1,100}"
_PATHS = {"github": re.compile(rf"[A-Za-z0-9][A-Za-z0-9-]{{0,38}}/{_PART}"),
          "gitlab": re.compile(rf"{_PART}(?:/{_PART}){{1,9}}"), "bitbucket": re.compile(rf"{_PART}/{_PART}"),
          "gitea": re.compile(rf"{_PART}/{_PART}"), "bitbucket-dc": re.compile(rf"~?{_PART}/{_PART}"),
          # An Azure DevOps project's name may have spaces, kept as they are in its address
          "azure": re.compile(rf"{_PART}(?:/(?:[A-Za-z0-9_.-]|%20){{1,200}}){{2}}")}
_REPO_RE = re.compile(r"(?:https://|git@)?([^\s@?#]+?)(?:\.git)?/?")
# A PR's address on any of them; (the repo with its host, the PR's number). See prs_in.
PR_URL = (r"https://([A-Za-z0-9.-]{1,100}(?:/[A-Za-z0-9_.%~-]{1,100}){2,10}?)"
          r"/(?:pulls?|-/merge_requests|pull-requests|pullrequest)/([0-9]{1,9})")
PR_URL_RE = re.compile(PR_URL)


def use(hosts: dict[str, str]) -> None:
    """The team's own hosts (Config.git_hosts), beside the built-in ones."""
    HOSTS.clear()
    HOSTS.update({**hosts, **BUILT_IN})


def _split(slug_: str) -> tuple[str, str]:
    first, _, rest = slug_.partition("/")
    return (first.lower(), rest) if rest and "." in first else (GITHUB_COM, slug_)


def host_of(slug_: str) -> str:
    return _split(slug_)[0]


def path_of(slug_: str) -> str:
    """The repo's path on its host: owner/name, or group/sub/name."""
    return _split(slug_)[1]


def slug(host: str, path: str) -> str:
    return path if host.lower() == GITHUB_COM else f"{host.lower()}/{path}"


def name_of(host: str) -> str:
    """The host as people call it: GitHub, GitLab, GitLab (git.acme.com)."""
    name = "Codeberg" if host == "codeberg.org" else NAMES.get(HOSTS.get(host, ""), host)
    return name if host in BUILT_IN or name == host else f"{name} ({host})"


def parse_repo(value: str) -> str | None:
    """A repo's slug from what a developer pastes: owner/name (GitHub), host/path, its https URL or its SSH
    address; None when it is not a repo on a host this server knows."""
    # Azure DevOps' own clone addresses: https://org@dev.azure.com/…, git@ssh.dev.azure.com:v3/org/project/repo
    value = re.sub(rf"^https://[A-Za-z0-9-]+@{re.escape(AZURE)}/", f"https://{AZURE}/", value.strip())
    value = re.sub(rf"^git@ssh\.{re.escape(AZURE)}:v3/", f"https://{AZURE}/", value)
    match = _REPO_RE.fullmatch(value)
    if not match:
        return None
    found = match.group(1)
    if "git@" in value:
        found = found.replace(":", "/", 1)
    found = as_slug(found.split("/-/")[0])  # a GitLab page's address inside the repo
    host, path = host_of(found), path_of(found)
    kind = HOSTS.get(host)
    if not kind or not _PATHS[kind].fullmatch(path) or any(p in (".", "..") for p in path.split("/")):
        return None
    return slug(host, path)


def prs_in(text: str) -> list[tuple[str, int]]:
    """The PRs linked in a text: [(slug, number)]."""
    return [(as_slug(found), int(number)) for found, number in PR_URL_RE.findall(text)]


def as_slug(address: str) -> str:
    """github.com/acme/fe, as in a URL, as a slug: without the words some hosts have in their addresses."""
    host, path = host_of(address), path_of(address)
    kind, parts = HOSTS.get(host), path.split("/")
    if kind == "azure" and "_git" in parts[1:-1]:  # org/project/_git/repo, or org/_git/repo for the project's own
        at = parts.index("_git")
        path = "/".join([parts[0], parts[1] if at > 1 else parts[at + 1], parts[at + 1]])
    elif kind == "bitbucket-dc" and len(parts) >= 4 and parts[0] in ("projects", "users") and parts[2] == "repos":
        path = f"{'~' if parts[0] == 'users' else ''}{parts[1]}/{parts[3]}"
    elif kind == "bitbucket-dc" and len(parts) == 3 and parts[0] == "scm":
        path = f"{parts[1]}/{parts[2]}"
    if kind == "bitbucket-dc":  # a project's key is in capitals, a person's as they are; repos never have capitals
        owner, _, name = path.partition("/")
        path = f"{owner if owner.startswith('~') else owner.upper()}/{name.lower()}"
    return slug(host, path)


# Addresses on the host's web pages

def _kind(slug_: str) -> str:
    return HOSTS.get(host_of(slug_), "github")


def web_url(slug_: str) -> str:
    host, path, kind = host_of(slug_), path_of(slug_), _kind(slug_)
    owner, _, name = path.rpartition("/")
    if kind == "azure":
        path = f"{owner}/_git/{name}"
    elif kind == "bitbucket-dc":
        path = f"users/{owner[1:]}/repos/{name}" if owner.startswith("~") else f"projects/{owner}/repos/{name}"
    return f"https://{host}/{path}"


def clone_url(slug_: str) -> str:
    """What git talks to."""
    kind = _kind(slug_)
    if kind == "bitbucket-dc":
        return f"https://{host_of(slug_)}/scm/{path_of(slug_).lower()}.git"
    return web_url(slug_) + ("" if kind == "azure" else ".git")


PR_PATHS = {"gitlab": "/-/merge_requests/", "bitbucket": "/pull-requests/", "bitbucket-dc": "/pull-requests/",
            "azure": "/pullrequest/", "gitea": "/pulls/"}


def pr_url(slug_: str, number: int | str) -> str:
    return web_url(slug_) + PR_PATHS.get(_kind(slug_), "/pull/") + str(number)


def pulls_url(slug_: str, branch: str) -> str:
    """The repo's PRs from `branch`: where a PR of the same work in another repo is found, whatever its number."""
    kind = _kind(slug_)
    if kind == "gitlab":
        return f"{web_url(slug_)}/-/merge_requests?" + urlencode({"scope": "all", "state": "all", "source_branch": branch})
    if kind == "bitbucket":
        return f"{web_url(slug_)}/pull-requests/?" + urlencode({"state": "ALL", "query": branch})
    if kind == "bitbucket-dc":
        return f"{web_url(slug_)}/pull-requests?state=ALL"
    if kind == "azure":
        return f"{web_url(slug_)}/pullrequests?_a=active"
    if kind == "gitea":  # its PRs are found by their title, which starts with the issue
        return f"{web_url(slug_)}/pulls?" + urlencode({"state": "all", "q": branch})
    return f"{web_url(slug_)}/pulls?q=" + quote(f"is:pr head:{branch}")


def compare_url(slug_: str, base: str, branch: str) -> str:
    """Where to open a PR from `branch` into `base` by hand."""
    kind = _kind(slug_)
    if kind == "gitlab":
        return f"{web_url(slug_)}/-/merge_requests/new?" + urlencode(
            {"merge_request[source_branch]": branch, "merge_request[target_branch]": base})
    if kind == "bitbucket":
        return f"{web_url(slug_)}/pull-requests/new?" + urlencode({"source": branch, "dest": base})
    if kind == "bitbucket-dc":
        return f"{web_url(slug_)}/pull-requests?create&" + urlencode(
            {"sourceBranch": f"refs/heads/{branch}", "targetBranch": f"refs/heads/{base}"})
    if kind == "azure":
        return f"{web_url(slug_)}/pullrequestcreate?" + urlencode({"sourceRef": branch, "targetRef": base})
    if kind == "gitea":
        return f"{web_url(slug_)}/compare/{base}...{branch}"
    return f"{web_url(slug_)}/compare/{base}...{branch}?expand=1"


def with_words(words: str, items: Iterable[dict], text, limit: int = 5) -> list[dict]:
    """The first of `items` whose `text(item)` has every word: for hosts that can't search them."""
    wanted = words.lower().split()
    return [i for i in items if all(w in str(text(i) or "").lower() for w in wanted)][:limit]
