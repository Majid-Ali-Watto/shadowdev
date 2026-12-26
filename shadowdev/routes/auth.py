"""Sign in with Jira (Atlassian OAuth), connect another Jira account, and sign out."""
import hmac
import secrets
from urllib.parse import quote, unquote

from ..config import OAUTH_CALLBACK_PATH
from ..models.messenger import TEAMS
from ..models.tracker import SITES
from ..repositories.sessions import SESSION_SECONDS
from ..services.errors import UserError
from ..views.auth import continue_page, login_page
from .request import COOKIE, FormPost, Request, Route, form_action
from .settings import render

# Ties the OAuth callback to the browser that started it, and says what it is for:
# "signin.<state>.<tracker>", "connect.…" (connect another account to the signed-in developer) or "teams.…".
STATE_COOKIE = "shadowdev_oauth_state"
STATE_SECONDS = 600


def _consent_url(req: Request, intent: str, site: str = "") -> tuple[str, str]:
    """The consent page of Atlassian, of the tracker with the cloud ID `site`, or of Teams, and the cookie remembering its
    one-time state and which one it was."""
    state, oauth = secrets.token_urlsafe(24), req.app.oauth
    app = oauth.others[TEAMS] if intent == "teams" else oauth.others[SITES[site].host] if site else oauth
    return (app.authorize_url(state),
            req.set_cookie(STATE_COOKIE, ".".join(filter(None, (intent, state, quote(site, safe="")))), STATE_SECONDS, OAUTH_CALLBACK_PATH))


def start_sign_in(req: Request) -> None:
    """Send the browser to Atlassian, or the tracker `site`, to grant access (a link, so a plain redirect)."""
    req.redirect(*_consent_url(req, "signin", _site(req.arg("site"), req)))


def _site(asked: str, req: Request) -> str:
    """The tracker asked for, when it is one of this server's; without Jira, its first one."""
    return asked if asked in SITES else "" if req.app.cfg.jira_sites else next(iter(SITES), "")


@form_action
def connect_jira(req: Request, post: FormPost) -> None:
    """A POST with the CSRF token, so another site can't start connecting an account to yours.
    Answered with a page that opens Atlassian, not a redirect: browsers apply the page's
    form-action 'self' to a form's redirects, so redirecting to Atlassian would be blocked."""
    site = _site(post.form.get("site", ""), req)
    _open(req, _consent_url(req, "connect", site), SITES[site].name if site else "Atlassian")


@form_action
def connect_teams(req: Request, post: FormPost) -> None:
    if TEAMS not in req.app.oauth.others:
        return render(req, post.user, post.csrf, tab="accounts", error="This server has no app for Teams (OAUTH_APPS).", status=400)
    _open(req, _consent_url(req, "teams"), "Microsoft")


def _open(req: Request, consent: tuple[str, str], where: str) -> None:
    nonce = secrets.token_urlsafe(16)
    req.html(continue_page(consent[0], nonce, req.theme(), where), nonce, cookies=(consent[1],))


def finish_sign_in(req: Request) -> None:
    """Atlassian (or the tracker, or Microsoft) redirects here after the developer granted (or refused) access."""
    public_url = req.app.cfg.public_url
    intent, expected, site = [*(req.cookie(STATE_COOKIE) or "").split(".", 2), "", ""][:3]
    site = unquote(site)
    clear_state = req.set_cookie(STATE_COOKIE, "", 0, OAUTH_CALLBACK_PATH)
    session = req.session() if intent in ("connect", "teams") else None
    user = req.app.users.get(session[1]) if session else None

    def fail(message: str) -> None:
        if user:
            return render(req, user, session[2], tab="accounts", error=message, status=400, cookies=(clear_state,))
        nonce = secrets.token_urlsafe(16)
        page = login_page(public_url, nonce, req.theme(), message, bool(req.app.cfg.jira_sites))
        req.html(page, nonce, status=400, cookies=(clear_state,))

    if req.arg("error"):
        return fail("Access was not granted." if site or intent == "teams" else "Jira access was not granted.")
    if (not expected or intent not in ("signin", "connect", "teams") or (site and site not in SITES)
            or not hmac.compare_digest(req.arg("state").encode(), expected.encode())
            or not req.arg("code") or (intent != "signin" and not user)):
        return fail(f"The sign-in expired or was started elsewhere. Open {public_url} and sign in again.")
    try:
        if intent == "teams":
            req.app.accounts.connect_teams(user, req.arg("code"))
            return req.redirect(public_url + "/?ok=slack", clear_state)
        user_id = (req.app.accounts.complete_tracker(SITES[site], req.arg("code"), user) if site
                   else req.app.accounts.complete_jira(req.arg("code"), user))
    except UserError as e:
        return fail(str(e))
    if user:
        return req.redirect(public_url + "/?ok=jira", clear_state)
    # A new sign-in replaces the browser's previous session: an old cookie must not stay valid.
    previous = req.cookie(COOKIE)
    if previous:
        req.app.sessions.end(previous)
    req.redirect(public_url + "/", clear_state, req.set_cookie(COOKIE, req.app.sessions.create(user_id), SESSION_SECONDS))


@form_action
def sign_out(req: Request, post: FormPost) -> None:
    req.app.sessions.end(post.session_token)
    req.redirect("/", req.set_cookie(COOKIE, "", 0))


SIGN_IN_LIMIT = 30  # per client and minute: starting a sign-in, and its callbacks

ROUTES = {
    ("GET", "/login/jira"): Route(start_sign_in, anonymous=True, limit=SIGN_IN_LIMIT),
    ("POST", "/jira/connect"): Route(connect_jira),
    ("POST", "/slack/teams"): Route(connect_teams),
    ("GET", OAUTH_CALLBACK_PATH): Route(finish_sign_in, anonymous=True, limit=SIGN_IN_LIMIT),
    ("POST", "/logout"): Route(sign_out),
}
