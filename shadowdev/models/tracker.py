"""Issue trackers beside Jira: the issues of GitHub, GitLab and Gitea, Linear, and Azure Boards. What
the code calls `jira` is whichever it is. A tracker's site is an organization or group there; its projects are the repos
(Azure: projects, Linear: teams) in it, each with a key like a Jira project's, so that every issue has a key: MARKET_FE-12.
Its cloud ID and its accounts' IDs hold "/", which Atlassian's never do."""
import re
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from .forge import AZURE, HOSTS

LINEAR = "linear.app"
KINDS = ("github", "gitlab", "gitea", "linear", "azure")
NAMES = {"github": "GitHub", "gitlab": "GitLab", "gitea": "Gitea", "linear": "Linear", "azure": "Azure Boards"}
PUBLIC = ("github.com", "gitlab.com", "gitea.com", LINEAR, AZURE)
EXAMPLES = {"github": "https://github.com/acme", "gitlab": "https://gitlab.com/acme", "gitea": "https://gitea.com/acme",
            "linear": "https://linear.app/acme", "azure": "https://dev.azure.com/acme"}
SITE_PATH_RE = re.compile(r"[A-Za-z0-9][\w.-]*(?:/[A-Za-z0-9][\w.-]*){0,9}")
BRIEF = {"-": "_", "_": "__", ".": "_DOT_", " ": "_SP_"}  # how a key spells what a Jira key can't have


@dataclass(frozen=True)
class Tracker:
    """One site of a tracker."""
    kind: str
    host: str
    path: str  # its organization, group or workspace

    @property
    def cloud_id(self) -> str:
        return f"{self.kind}:{self.host}/{self.path}"

    @property
    def url(self) -> str:
        return f"https://{self.host}/{self.path}"

    @property
    def name(self) -> str:
        return f"{self.path} on {NAMES[self.kind]}" + ("" if self.host in PUBLIC else f" ({self.host})")

    def account_id(self, user_id) -> str:
        """A user of its host, as an account ID: the same on every site there."""
        return f"{self.kind}/{self.host}/{user_id}"


SITES: dict[str, Tracker] = {}  # the ones connected here, by cloud ID


def use(trackers: list[Tracker]) -> None:
    SITES.clear()
    SITES.update({t.cloud_id: t for t in trackers})


def kind_of(host: str) -> str | None:
    """What the host is, of the trackers known here; None: none of them."""
    kind = "linear" if host == LINEAR else HOSTS.get(host)
    return kind if kind in KINDS else None


def parse(kind: str, url: str) -> Tracker | None:
    """A site as typed: github and https://github.com/acme."""
    parts = urlsplit(url)
    host, path = parts.netloc.lower(), parts.path.strip("/")
    if parts.scheme != "https" or kind_of(host) != kind or not SITE_PATH_RE.fullmatch(path) or parts.query or parts.fragment:
        return None
    return Tracker(kind, host, path) if kind == "gitlab" or "/" not in path else None


def of(cloud_id: str) -> Tracker | None:
    """The site with this cloud ID (Tracker.cloud_id); None when its host is no longer known."""
    kind, _, address = cloud_id.partition(":")
    return parse(kind, f"https://{address}")


def is_jira(cloud_or_account_id: str) -> bool:
    return "/" not in cloud_or_account_id


def key_of(name: str) -> str | None:
    """The key of a repo's or project's name: market-fe is MARKET_FE. None for a name no key can stand for."""
    key = "".join(BRIEF.get(c, c) for c in name).upper()
    key = f"X_{key}" if key[:1].isdigit() else key
    return key if name_of(key).upper() == name.upper() and re.fullmatch(r"[A-Z][A-Z0-9_]{1,59}", key) else None


def name_of(key: str) -> str:
    """The name a key stands for, in small letters: these platforms don't tell capitals apart."""
    key = key[2:] if re.match(r"X_[0-9]", key) else key
    for spelled, meant in (("_DOT_", "."), ("_SP_", " "), ("__", "\0"), ("_", "-"), ("\0", "_")):
        key = key.replace(spelled, meant)
    return key.lower()


def issue_url(site_url: str, key: str) -> str:
    """An issue's page on its site, Jira's or another's."""
    site_url, (project, _, number) = site_url.rstrip("/"), key.rpartition("-")
    kind = kind_of(urlsplit(site_url).netloc)
    if not kind:
        return f"{site_url}/browse/{key}"
    if kind == "linear":
        return f"{site_url}/issue/{key}"
    page = {"gitlab": "-/issues", "azure": "_workitems/edit"}.get(kind, "issues")
    return f"{site_url}/{quote(name_of(project))}/{page}/{number}"


class Query(str):
    """A search for issues: its JQL, and the same in parts, for the trackers that have no JQL."""
    projects: tuple[str, ...]
    mine: bool  # assigned to the account asking, and not done
    minutes: int  # updated in the last ones; 0: whenever
    words: str

    def __new__(cls, jql: str, projects, mine: bool = False, minutes: int = 0, words: str = "") -> "Query":
        query = super().__new__(cls, jql)
        query.projects, query.mine, query.minutes, query.words = tuple(projects), mine, minutes, words
        return query
