"""Jira Cloud with an API token (https://id.atlassian.com/manage-profile/security/api-tokens): the account's email and
the token as basic auth. A token without scopes works on the site itself, one with scopes only at api.atlassian.com."""
import base64
import re

from .jira import Jira
from .rest import HTTPError, request_json

API = "https://api.atlassian.com"
SITE_RE = re.compile(r"(?:https://)?([a-z0-9][a-z0-9-]{0,62})(?:\.atlassian\.net)?(?:/.*)?", re.IGNORECASE)
CLOUD_ID_RE = re.compile(r"[A-Za-z0-9-]{1,64}")  # Atlassian's site IDs (UUIDs); it goes into a URL path


class JiraAccessLost(RuntimeError):
    """The account's token is gone or refused; it must be connected again."""


def site_url(typed: str) -> str | None:
    """A Jira site as typed: acme, acme.atlassian.net, or the address of any of its pages. Only Atlassian's own hosts, so
    a token is never sent anywhere else."""
    match = SITE_RE.fullmatch(typed.strip())
    return f"https://{match[1].lower()}.atlassian.net" if match else None


def cloud_id(url: str) -> str:
    """The ID of the Jira site at `url` (one of site_url's). Raises HTTPError 404 when there is none."""
    found = str((request_json("GET", f"{url}/_edge/tenant_info", {}, label="Jira") or {}).get("cloudId") or "")
    if not CLOUD_ID_RE.fullmatch(found):
        raise HTTPError(f"{url} is not a Jira site", 404)
    return found


def jira_api_base(cloud_id: str) -> str:
    if not CLOUD_ID_RE.fullmatch(cloud_id):
        raise ValueError(f"not an Atlassian site ID: {cloud_id!r}")
    return f"{API}/ex/jira/{cloud_id}"


def jira(url: str, cloud_id: str, token: str, scoped: bool, credential: str | None = None) -> Jira:
    """Jira on one site. `token`: "email:API token"."""
    return Jira(jira_api_base(cloud_id) if scoped else url, "Basic " + base64.b64encode(token.encode()).decode(), credential)


def jira_credential(jira_account_id: int) -> str:
    """The refusals.key of an issue tracker account: known by its ID, as connecting it again forgives it."""
    return f"jira:{jira_account_id}"
