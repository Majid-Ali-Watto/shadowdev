"""The client of a project's issue tracker, by its site: Jira (clients/jira.py), or another of models/tracker.py. All have
Jira's methods and answer in its shapes."""

from ..models import tracker as sites
from . import atlassian
from .azure_boards import AzureBoards
from .jira import Jira
from .linear import Linear
from .repo_issues import GiteaIssues, GitHubIssues, GitLabIssues
from .rest import HTTPError
from .tracker import TrackerClient

CLIENTS: dict[str, type[TrackerClient]] = {"github": GitHubIssues, "gitlab": GitLabIssues, "gitea": GiteaIssues, "linear": Linear,
                                           "azure": AzureBoards}


def tracker_client(site: sites.Tracker, token: str, credential: str | None = None) -> TrackerClient:
    return CLIENTS[site.kind](site, token, credential)


def jira_client(users, jira_account_id: int, cloud_id: str) -> Jira | TrackerClient:
    """The tracker on one site, acting as one of a developer's accounts there."""
    url, token, scoped = users.jira_access(jira_account_id, cloud_id)
    if not token or not url:
        raise atlassian.JiraAccessLost("This issue tracker account has no working token: connect it again under Accounts")
    credential = atlassian.jira_credential(jira_account_id)
    if sites.is_jira(cloud_id):
        return atlassian.jira(url, cloud_id, token, scoped, credential)
    site = sites.SITES.get(cloud_id) or sites.of(cloud_id)
    if not site:
        raise HTTPError(f"{cloud_id} is on a code host that ShadowDev no longer knows (Server tab)", 400)
    return tracker_client(site, token, credential)
