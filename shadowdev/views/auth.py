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
        name = user.display_name or f"Person {user.id}"
        has = [plural(n, what) for n, what in ((len(user.subscriptions), "project"), (len(user.jira_accounts), "issue tracker"),
                                               (len(user.github_accounts), "code host"), (len(user.claude_accounts), "AI account")) if n]
        initials = "".join(word[0] for word in name.split()[:2]).upper()
        return f"""<div class="person">
  <label class="who"><input type="radio" name="me" value="{esc(user.id)}" required>
    <span class="avatar" aria-hidden="true">{esc(initials)}</span>
    <span class="who-text"><b>{esc(name)}</b><small>{esc(user.email)}</small>
      <span class="has">{"".join(f'<span class="tag off">{h}</span>' for h in has)}</span></span>
    <span class="tag you">You</span></label>
  <label class="then">And {esc(name)}? <select name="other:{esc(user.id)}">{options(list(CHOICES.items()), None, "Choose what to do…")}</select></label>
</div>"""
    ask = confirm("Continue with these choices?", "What you chose to delete, and what is moved to you, can't be undone.", "Continue")
    return page("Who are you? · ShadowDev", f"""
<section class="card login wide">
  {THEME_TOGGLE}
  {MARK}
  <h1>Who are you?</h1>
  <p class="lead">ShadowDev is now for one person, but {len(people)} are saved here. Pick yourself, then say what to do with the rest.</p>
  {alert(error)}
  <form method="post" action="/people" data-reload{ask}>{csrf_field(csrf)}
<div class="people" role="radiogroup" aria-label="Who are you?">{"".join(map(person, people))}</div>
<button class="button block">Continue</button></form>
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
