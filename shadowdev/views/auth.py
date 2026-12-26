"""The pages before signing in: sign in with Jira, and the hop to Atlassian to connect another account."""
from urllib.parse import quote

from ..models.tracker import SITES
from .components import MARK, THEME_TOGGLE, alert, esc, page, script


def login_page(public_url: str, nonce: str, theme: str = "", error: str = "", jira: bool = True) -> str:
    """`jira`: Jira is one of the server's issue trackers (models/tracker.py has the others)."""
    ways = (f'<a class="button block" href="{esc(public_url)}/login/jira">Sign in with Jira</a>' if jira else "") + "".join(
        f'<a class="button block{" secondary" if jira else ""}" href="{esc(public_url)}/login/jira?site={esc(quote(cid, safe=""))}">'
        f"Sign in with {esc(t.name)}</a>" for cid, t in SITES.items())
    return page("Sign in · ShadowDev", f"""
<section class="card login">
  {THEME_TOGGLE}
  {MARK}
  <h1>ShadowDev</h1>
  <p class="lead">Automates your {"Jira " if not SITES else ""}bugs and tasks: Claude analyses the issue, writes the change
  across the project's repos, runs their tests and opens a pull request per changed repo for you to
  review.</p>
  {alert(error)}
  {ways}
  <p class="hint">Opens {"Atlassian" if not SITES else "the one you choose"}, where you grant ShadowDev access{" to Jira" if not SITES else ""}. It then reads the issues
    assigned to you and comments on them as you. No API token needed.</p>
  <p class="hint">Already use ShadowDev with another{" Jira" if not SITES else ""} account, e.g. your office one? Sign in with
    that one, and connect this one from your page, so all your projects are in one place.</p>
</section>
{script("app.js", nonce)}{script("theme.js", nonce)}""", theme)


def continue_page(url: str, nonce: str, theme: str = "", where: str = "Atlassian") -> str:
    """Opens `url` (the consent page of Atlassian or another) at once; the link is there if scripts are off."""
    return page(f"Connecting {where} · ShadowDev", f"""
<section class="card login">
  {MARK}
  <h1>Connecting another account</h1>
  <p class="lead">Opening {esc(where)}… Choose the {"Jira site and " if where == "Atlassian" else ""}account to connect, and accept.</p>
  <a class="button block" id="continue" href="{esc(url)}">Continue to {esc(where)}</a>
</section>
{script("continue.js", nonce)}""", theme)
