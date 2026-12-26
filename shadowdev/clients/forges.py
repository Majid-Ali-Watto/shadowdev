"""The client of a code host, by the host of the developer's account: GitHub (and Enterprise Server), GitLab,
Bitbucket (Cloud and Data Center), Azure DevOps and Gitea (and Forgejo). Each takes repos by their slug
(models/forge.py) and answers as GitHub's API does, so the pipeline and services know one shape: a PR is
{number, title, body, state, draft, html_url, merged_at, user: {login}, head: {ref, sha, repo: {full_name}},
base: {ref, sha}, mergeable}."""
import functools

from ..models import forge as hosts
from .azure import AzureRepos
from .bitbucket import Bitbucket
from .bitbucket_dc import BitbucketDC
from .gitea import Gitea
from .github import GitHub
from .gitlab import GitLab

CLIENTS = {"github": GitHub, "gitlab": GitLab, "bitbucket": Bitbucket, "azure": AzureRepos, "gitea": Gitea, "bitbucket-dc": BitbucketDC}


def forge(host: str, token: str) -> GitHub | GitLab | Bitbucket | AzureRepos | BitbucketDC:
    """The client acting as the developer whose token it is. Only for a host this server knows: a token is
    never sent anywhere else (say, to one since removed from GIT_HOSTS)."""
    kind = hosts.HOSTS.get(host)
    if not kind:
        raise RuntimeError(f"{host} is not a code host of this server (GIT_HOSTS)")
    return CLIENTS[kind](token, host)


def commit_identity(user: dict, host: str = hosts.GITHUB_COM) -> tuple[str, str]:
    """(name, email) for commits: the public email, or the host's noreply address, which still
    links the commit to the account."""
    name = user.get("name") or user["login"]
    email = user.get("email") or f"{user['id']}+{user['login']}@users.noreply.{host}"
    return name, email


@functools.lru_cache(maxsize=256)
def git_user(host: str, token: str) -> str:
    """The name git signs in with on a host that wants the token's owner (Bitbucket Data Center)."""
    return forge(host, token).user()["login"]
