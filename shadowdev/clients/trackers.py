"""The client of a project's issue tracker, by its site: Jira (clients/jira.py), or another of models/tracker.py. All have
Jira's methods and answer in its shapes."""
from collections.abc import Callable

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


def tracker_client(site: sites.Tracker, access_token: Callable[[], str], credential: str | None = None) -> TrackerClient:
    return CLIENTS[site.kind](site, access_token, credential)


def jira_client(oauth: atlassian.AtlassianOAuth, users, jira_account_id: int, cloud_id: str) -> Jira | TrackerClient:
    """The tracker on one site, acting as one of a developer's accounts there."""
    if sites.is_jira(cloud_id):
        return atlassian.jira_client(oauth, users, jira_account_id, cloud_id)
    site = sites.SITES.get(cloud_id)
    app = oauth.others.get(site.host) if site else None
    if not app:
        raise HTTPError(f"{cloud_id} is not an issue tracker of this server any more (TRACKERS, OAUTH_APPS)", 400)
    return tracker_client(site, atlassian.access_token(app, users, jira_account_id), atlassian.jira_credential(jira_account_id))
