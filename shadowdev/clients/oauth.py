"""Signing in to Microsoft Teams, the one platform that gives no tokens of its own to paste: through an app the user
registered in Microsoft Entra (TEAMS_APP, on the Server tab), with <local address>/oauth/callback as its redirect URI."""
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode

from ..config import Config
from ..models.tokens import Tokens
from .rest import HTTPError, request_form

CALLBACK_PATH = "/oauth/callback"
ENTRA = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0"
SCOPES = ("User.Read", "User.ReadBasic.All", "ChannelMessage.Send", "ChannelMessage.Read.All", "Chat.ReadWrite", "offline_access")


@dataclass(frozen=True)
class OAuthApp:
    client_id: str
    client_secret: str = field(repr=False)
    tenant: str
    redirect_uri: str

    def authorize_url(self, state: str) -> str:
        return f"{ENTRA.format(tenant=self.tenant)}/authorize?" + urlencode({
            "client_id": self.client_id, "redirect_uri": self.redirect_uri, "response_type": "code", "scope": " ".join(SCOPES),
            "state": state})

    def _grant(self, **grant) -> Tokens:
        data = request_form(f"{ENTRA.format(tenant=self.tenant)}/token", {
            "client_id": self.client_id, "client_secret": self.client_secret, "redirect_uri": self.redirect_uri,
            **grant}, "Microsoft") or {}
        if not data.get("access_token") or not (data.get("refresh_token") or grant.get("refresh_token")):
            raise HTTPError(f"Microsoft gave no token: {data.get('error') or 'no reason given'}", 400)
        return Tokens(data["access_token"], data.get("refresh_token") or grant["refresh_token"],
                      time.time() + int(data.get("expires_in") or 0))

    def exchange(self, code: str) -> Tokens:
        return self._grant(grant_type="authorization_code", code=code)

    def refresh(self, refresh_token: str) -> Tokens:
        return self._grant(grant_type="refresh_token", refresh_token=refresh_token)


def teams_app(cfg: Config) -> OAuthApp | None:
    return OAuthApp(*cfg.teams_app, cfg.local_url + CALLBACK_PATH) if cfg.teams_app else None
