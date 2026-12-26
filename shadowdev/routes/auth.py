"""Opening the page: a one-time link made on this computer (`python -m shadowdev open`, the tray icon) starts the
browser's session. Also whose ShadowDev this is, while a database from a team leaves that open, and connecting Teams."""
import hmac
import secrets

from ..clients.oauth import CALLBACK_PATH, teams_app
from ..repositories.sessions import SESSION_SECONDS
from ..services.accounts import NO_TEAMS
from ..services.errors import UserError
from ..views.auth import closed_page, continue_page
from .request import COOKIE, FormPost, Request, Route, form_action
from .settings import render, show_people

STATE_COOKIE = "shadowdev_oauth_state"  # ties Microsoft's answer to the browser that asked
STATE_SECONDS = 600


def _closed(req: Request, message: str) -> None:
    nonce = secrets.token_urlsafe(16)
    req.html(closed_page(nonce, req.theme(), message), nonce, status=400)


def _start_session(req: Request, user_id: int) -> str:
    """The cookie of a new session, which replaces the browser's previous one: an old cookie must not stay valid."""
    previous = req.cookie(COOKIE)
    if previous:
        req.app.sessions.end(previous)
    return req.set_cookie(COOKIE, req.app.sessions.create(user_id), SESSION_SECONDS)


def open_link(req: Request) -> None:
    if not req.on_this_computer():
        return _closed(req, "The page opens only on the computer ShadowDev runs on.")
    if not req.app.sessions.use_link(req.arg("key")):
        return _closed(req, "This link was used already, or is too old.")
    me = req.app.users.owner()
    req.app.users.record(me, "Signed in")
    req.redirect("/", _start_session(req, me))


@form_action
def decide_people(req: Request, post: FormPost) -> None:
    others = {name.removeprefix("other:"): value for name, value in post.form.items() if name.startswith("other:")}
    try:
        me = req.app.people.decide(post.form.get("me", ""), others)
    except UserError as e:
        return show_people(req, post.csrf, str(e))
    req.redirect("/?ok=people", _start_session(req, me))


@form_action
def connect_teams(req: Request, post: FormPost) -> None:
    """Answered with a page that opens Microsoft, not a redirect: browsers apply the page's form-action 'self' to a
    form's redirects, so redirecting there would be blocked."""
    app = teams_app(req.app.cfg)
    if not app:
        return render(req, post.user, post.csrf, tab="accounts", error=NO_TEAMS, status=400)
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(16)
    req.html(continue_page(app.authorize_url(state), nonce, req.theme(), "Microsoft"), nonce,
             cookies=(req.set_cookie(STATE_COOKIE, state, STATE_SECONDS, CALLBACK_PATH),))


def finish_teams(req: Request) -> None:
    """Microsoft redirects here after access was granted or refused."""
    session = req.session()
    user = req.app.users.get(session[1]) if session else None
    if not user:
        return _closed(req, "Connecting Teams was started in another browser.")
    expected, clear_state = req.cookie(STATE_COOKIE) or "", req.set_cookie(STATE_COOKIE, "", 0, CALLBACK_PATH)

    def fail(message: str) -> None:
        render(req, user, session[2], tab="accounts", error=message, status=400, cookies=(clear_state,))

    if req.arg("error"):
        return fail("Access was not granted.")
    if not expected or not hmac.compare_digest(req.arg("state").encode(), expected.encode()) or not req.arg("code"):
        return fail("Connecting Teams took too long, or was started elsewhere: try again.")
    try:
        req.app.accounts.connect_teams(user, req.arg("code"))
    except UserError as e:
        return fail(str(e))
    req.redirect("/?ok=slack", clear_state)


OPEN_LIMIT = 30  # per client and minute

ROUTES = {
    ("GET", "/open"): Route(open_link, anonymous=True, limit=OPEN_LIMIT),
    ("POST", "/people"): Route(decide_people),
    ("POST", "/slack/teams"): Route(connect_teams),
    ("GET", CALLBACK_PATH): Route(finish_teams, anonymous=True, limit=OPEN_LIMIT),
}
