"""Signing in by OAuth to the platforms beside Atlassian (clients/atlassian.py): the issue trackers of models/tracker.py,
and Teams. The server's admin registers ShadowDev once on each as an app (OAUTH_APPS in .env), with the same callback."""
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode

from ..models.tokens import Tokens
from .rest import HTTPError, request_form

NEVER = 4_000_000_000.0  # when a token that was given no end expires
ENTRA = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0"
AZURE_SCOPE = "499b84ac-1321-427f-aa17-267ca6975798/.default offline_access"  # Azure DevOps' own ID at Microsoft
TEAMS_SCOPES = ("User.Read", "User.ReadBasic.All", "ChannelMessage.Send", "ChannelMessage.Read.All", "Chat.ReadWrite", "offline_access")
# What each platform asks: (where the browser goes, where the code becomes tokens, the scopes).
FLOWS = {
    "github": ("https://{host}/login/oauth/authorize", "https://{host}/login/oauth/access_token", "repo read:org user:email"),
    "gitlab": ("https://{host}/oauth/authorize", "https://{host}/oauth/token", "api"),
    "gitea": ("https://{host}/login/oauth/authorize", "https://{host}/login/oauth/access_token",
              "read:user read:organization read:repository write:issue"),
    "linear": ("https://linear.app/oauth/authorize", "https://api.linear.app/oauth/token", "read,write"),
    "azure": (f"{ENTRA}/authorize", f"{ENTRA}/token", AZURE_SCOPE),
    "teams": (f"{ENTRA}/authorize", f"{ENTRA}/token", " ".join(TEAMS_SCOPES)),
}
BY_TENANT = ("azure", "teams")  # signed in through Microsoft Entra: only the people of the app's own tenant


@dataclass(frozen=True)
class OAuthApp:
    """ShadowDev as registered on one platform."""
    kind: str
    host: str
    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str
    tenant: str = ""

    def _url(self, which: int) -> str:
        return FLOWS[self.kind][which].format(host=self.host, tenant=self.tenant)

    def authorize_url(self, state: str) -> str:
        return f"{self._url(0)}?" + urlencode({"client_id": self.client_id, "redirect_uri": self.redirect_uri, "response_type": "code",
                                               "scope": FLOWS[self.kind][2], "state": state})

    def _grant(self, **grant) -> Tokens:
        data = request_form(self._url(1), {"client_id": self.client_id, "client_secret": self.client_secret,
                                           "redirect_uri": self.redirect_uri, **grant}, self.host) or {}
        if not data.get("access_token"):  # GitHub refuses with a 200
            raise HTTPError(f"{self.host} gave no token: {data.get('error') or 'no reason given'}", 400)
        seconds = data.get("expires_in")
        return Tokens(data["access_token"], data.get("refresh_token") or grant.get("refresh_token") or "",
                      time.time() + int(seconds) if seconds else NEVER)

    def exchange(self, code: str) -> Tokens:
        return self._grant(grant_type="authorization_code", code=code)

    def refresh(self, refresh_token: str) -> Tokens:
        if not refresh_token:
            raise HTTPError(f"{self.host} gave a token that can't be renewed", 401)
        return self._grant(grant_type="refresh_token", refresh_token=refresh_token)
