"""The pages outside the app: what a browser without a session sees, whose ShadowDev this is, and the hop to Microsoft."""
from ..config import INSTALLED
from ..models.user import User
from ..services.people import CHOICES
from .components import MARK, THEME_TOGGLE, alert, confirm, csrf_field, esc, options, page, plural, script

COMMAND = "shadowdev open" if INSTALLED else "make open"


def closed_page(nonce: str, theme: str = "", error: str = "") -> str:
    return page("ShadowDev", f"""
<section class="card login">
  {THEME_TOGGLE}
  {MARK}
  <h1>ShadowDev</h1>
  {alert(error)}
  <p class="lead">Open it from this computer: choose <b>Open ShadowDev</b> in its icon in the top bar or the app menu, or run
    <code>{COMMAND}</code> in a terminal{"" if INSTALLED else " in its folder"}.</p>
  <p class="hint">There is no password: the link this makes works once, and this browser stays signed in after it.</p>
</section>
{script("app.js", nonce)}{script("theme.js", nonce)}""", theme)


def people_page(people: list[User], csrf: str, nonce: str, theme: str = "", error: str = "") -> str:
    """Of the several people a team's database holds: which one is here, and what becomes of the others."""
    def person(user: User) -> str:
        has = ", ".join([plural(len(user.jira_accounts), "issue tracker account"), plural(len(user.github_accounts), "code host account"),
                         plural(len(user.claude_accounts), "AI account"), plural(len(user.subscriptions), "project")])
        name = esc(user.display_name or f"Person {user.id}")
        return f"""<fieldset class="settings"><legend>{name}</legend>
  <p class="hint">{esc(user.email)}{" · " if user.email else ""}{has}</p>
  <label class="choice"><input type="radio" name="me" value="{esc(user.id)}" required><span>This is me</span></label>
  <label>If it is not <select name="other:{esc(user.id)}">{options(list(CHOICES.items()), None, "Choose…")}</select></label>
</fieldset>"""
    ask = confirm("Continue with these choices?", "What you chose to delete, and what is moved to you, can't be undone.", "Continue")
    return page("Who are you? · ShadowDev", f"""
<section class="card login">
  {MARK}
  <h1>Who are you?</h1>
  <p class="lead">ShadowDev now belongs to one person, and its database holds {len(people)}. Say which one you are, and what to do
    with the others.</p>
  {alert(error)}
  <form method="post" action="/people" data-reload{ask}>{csrf_field(csrf)}
{"".join(map(person, people))}
<button>Continue</button></form>
</section>
{script("app.js", nonce)}{script("theme.js", nonce)}""", theme)


def continue_page(url: str, nonce: str, theme: str, where: str) -> str:
    """Opens `url` (a consent page) at once; the link is there if scripts are off."""
    return page(f"Connecting {where} · ShadowDev", f"""
<section class="card login">
  {MARK}
  <h1>Connecting an account</h1>
  <p class="lead">Opening {esc(where)}… Choose the account to connect, and accept.</p>
  <a class="button block" id="continue" href="{esc(url)}">Continue to {esc(where)}</a>
</section>
{script("continue.js", nonce)}""", theme)
