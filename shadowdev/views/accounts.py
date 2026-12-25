"""The Accounts tab: the developer's Jira, GitHub, Claude and Slack accounts, and their token for the MCP server."""
import time

from ..models.user import User
from ..repositories.mcp_tokens import DAYS, DEFAULT_DAYS
from .components import card_head, confirm, esc, plural, remove_form, tag

# What removing an account does, said before it is removed.
REMOVING_JIRA = ("The projects you joined with it are left, the runs that use it are stopped, and the logs of your runs "
                 "are deleted.")
REMOVING = "The runs that use it are stopped. Projects that use it wait until you choose another {} account."


def accounts_panel(user: User, hidden: str, claude_usage: dict[int, tuple[str, bool]], mcp_token: str = "",
                   mcp_created: float = 0, mcp_expires: float = 0, server_url: str = "") -> str:
    return f"""
<p class="muted intro">Connect each account you work with, e.g. a personal and an office one of each. Every
  project you join says which ones it runs with.</p>
{_jira_card(user, hidden)}
{_github_card(user, hidden)}
{_claude_card(user, hidden, claude_usage)}
{_slack_card(user, hidden)}
{_mcp_card(hidden, mcp_token, mcp_created, mcp_expires, server_url)}"""


def _count_tag(count: int) -> str:
    return tag(plural(count, "account") if count else "not connected", bool(count))


def _warning(text: str) -> str:
    return f' <span class="tag warn">{esc(text)}</span>' if text else ""


def _jira_card(user: User, hidden: str) -> str:
    removable = len(user.jira_accounts) > 1  # the account signed in with can't leave the developer without one
    items = "".join(
        f'<li><span>{esc(a.display_name)}{f" <span class=muted>({esc(a.email)})</span>" if a.email else ""}'
        f'{_warning("access lost: connect it again") if a.lost else ""}'
        f'<br><span class="muted">{esc(", ".join(s.name for s in a.sites) or "no Jira site")}</span></span>'
        f'{remove_form("/jira/remove", "jira_account_id", a.id, hidden, a.display_name, REMOVING_JIRA) if removable else ""}</li>'
        for a in user.jira_accounts)
    return f"""<section class="card">
  {card_head(1, "Jira", True, _count_tag(len(user.jira_accounts)))}
  <ul class="items">{items}</ul>
  <form method="post" action="/jira/connect" data-reload>{hidden}<button class="secondary">Connect another Jira account</button></form>
  <p class="hint">ShadowDev reads the issues assigned to you and comments as you. Access renews itself;
    if you revoke it at Atlassian, connect the account again.</p>
</section>"""


def _github_card(user: User, hidden: str) -> str:
    items = "".join(
        f'<li><span>{esc(g.label)} <span class="muted">@{esc(g.login)} · commits as {esc(g.git_name)}</span>'
        f'{_warning(g.expiry_warning())}</span>'
        f'{remove_form("/github/remove", "github_account_id", g.id, hidden, g.label, REMOVING.format("GitHub"))}</li>' for g in user.github_accounts)
    count = len(user.github_accounts)
    return f"""<section class="card">
  {card_head(2, "GitHub", bool(count), _count_tag(count))}
  <ul class="items">{items}</ul>
  <form method="post" action="/github">{hidden}
<div class="grid">
  <label>Label <input name="github_label" placeholder="e.g. office (default: the login)" autocomplete="off" maxlength="40"></label>
  <label>Personal access token <input name="github_token" type="password" autocomplete="off" required
    placeholder="github_pat_… or ghp_…"></label>
</div>
<p class="hint">A <b>fine-grained token</b> with access to the projects' repositories and <b>Contents</b> and
  <b>Pull requests</b> set to read and write, or a <b>classic token</b> with the <b>repo</b> scope (add
  <b>workflow</b> if changes may touch <code>.github/workflows</code>). With organization SSO, authorize the
  token for it. A token for an account you already connected replaces its old one.</p>
<button>Save GitHub account</button>
  </form>
</section>"""


def _claude_card(user: User, hidden: str, usage: dict[int, tuple[str, bool]]) -> str:
    """Each account with what is known of its usage limits (from its last request)."""
    def used(account_id: int) -> str:
        text, held = usage.get(account_id, ("", False))
        if not text:
            return ""
        flag = '<span class="tag warn">at its limit</span> ' if held else ""
        return f'<small class="usage">{flag}{esc(text)}</small>'

    def cap(account) -> str:
        return (f'<form method="post" action="/claude/cap" class="cap">{hidden}'
                f'<input type="hidden" name="claude_account_id" value="{esc(account.id)}">'
                f'<label for="cap-{esc(account.id)}">Daily cap</label><div class="unit-input"><span aria-hidden="true">$</span>'
                f'<input type="number" id="cap-{esc(account.id)}" name="dollars" min="0" max="99999" step="0.01" placeholder="none" '
                f'value="{f"{account.daily_cap:g}" if account.daily_cap else ""}" inputmode="decimal" '
                f'aria-label="Daily cap of {esc(account.label)}, in US dollars"></div>'
                '<button class="secondary small">Save</button></form>')

    items = "".join(
        f'<li><span>{esc(c.label)}{_warning("token was refused: save a new one") if c.lost else ""}{used(c.id)}{cap(c)}</span>'
        f'{remove_form("/claude/remove", "claude_account_id", c.id, hidden, c.label, REMOVING.format("Claude"))}</li>'
        for c in user.claude_accounts)
    count = len(user.claude_accounts)
    return f"""<section class="card">
  {card_head(3, "Claude", bool(count), _count_tag(count))}
  <ul class="items">{items}</ul>
  {'<p class="hint">Once an account has spent its <b>daily cap</b>, no new run starts on it until midnight; a run in progress '
   'finishes. Dollars are as Claude counts them: its API price, also for a subscription.</p>' if count else ""}
  <form method="post" action="/claude">{hidden}
<div class="grid">
  <label>Label <input name="claude_label" placeholder="e.g. personal (default: Claude)" autocomplete="off" maxlength="40"></label>
  <label>Claude token <input name="claude_token" type="password" autocomplete="off" required
    placeholder="sk-ant-oat… or sk-ant-api…"></label>
</div>
<div class="hint">To get a token for your Claude subscription:
  <ol>
    <li>In a terminal, run <code>claude setup-token</code>. No Claude Code yet? Install it first:
      <code>curl -fsSL https://claude.ai/install.sh | bash</code></li>
    <li>Your browser opens: sign in to the Claude account you want (personal or office) and press <b>Authorize</b>.</li>
    <li>Copy the <code>sk-ant-oat…</code> token the terminal prints, and paste it here.</li>
  </ol>
  An API key from the Anthropic Console works too. A token under a label you already have replaces it.</div>
<button>Save Claude account</button>
  </form>
</section>"""


def _slack_card(user: User, hidden: str) -> str:
    slack = user.slack
    current = (f'<ul class="items"><li><span>{esc(slack.team)} <span class="muted">member {esc(slack.user_id)}</span>'
               f'{_warning("token was refused: save a new one") if slack.lost else ""}</span>'
               f'<form method="post" action="/slack/remove"{confirm("Remove your Slack account?", "Nothing is posted to Slack or read there for you any more: no review requests, reminders or reviews.", "Remove")}>{hidden}'
               f'<button class="secondary small">Remove</button></form></li></ul>') if slack else ""
    return f"""<section class="card">
  {card_head(4, "Slack (optional)", bool(slack), tag(slack.team if slack else "not connected", bool(slack)))}
  {current}
  <form method="post" action="/slack">{hidden}
<label>Slack user token <input name="slack_token" type="password" autocomplete="off" required placeholder="xoxp-…"></label>
<p class="hint">For projects with a Slack channel: ShadowDev asks there for review of the PRs it opens, as you,
  and reviews the PRs you are mentioned on. Create a Slack app for yourself at <b>api.slack.com/apps</b>, add the
  <b>User Token Scopes</b> <code>chat:write</code>, <code>reactions:write</code>, <code>channels:history</code>,
  <code>groups:history</code>, and, for commands you write to yourself, <code>im:history</code> and
  <code>im:write</code>,
  install it to the workspace, and paste its <b>User OAuth Token</b>.</p>
<button>Save Slack account</button>
  </form>
</section>"""


def _days_choice() -> str:
    """The token's duration: one of the offered days, the default preselected."""
    options = "".join(f'<option value="{d}"{" selected" if d == DEFAULT_DAYS else ""}>{d} days</option>' for d in DAYS)
    return f'<label>Valid for <select name="days">{options}</select></label>'


def _mcp_card(hidden: str, token: str, created: float, expires: float, server_url: str) -> str:
    """The token for an AI client (the MCP server, routes/mcp.py). Shown in full once, right after it is made."""
    shown = (f"""<div class="hint">Copy this command now: the token is not shown again, and ShadowDev keeps only a hash of it.
  <code class="block">claude mcp add --transport http shadowdev {esc(server_url)} --header "Authorization: Bearer {esc(token)}"</code>
  Then ask your client, e.g. <i>what is ShadowDev doing on PROJ-123?</i> Any other MCP client: an HTTP server at
  <code>{esc(server_url)}</code> with the header <code>Authorization: Bearer</code> and that token.</div>""" if token else "")
    expired = bool(created and expires and expires <= time.time())
    live = bool(created) and not expired
    if created and not token:
        until = (f"It expires {time.strftime('%Y-%m-%d', time.localtime(expires))}" if expires
                 else "It has no expiry")
        status = (f'<p class="muted">A token made {time.strftime("%Y-%m-%d", time.localtime(created))}. '
                  + ("It has expired: clients using it are refused. Replace it for a new one. " if expired
                     else f"{until}. ")
                  + "Its value is not shown again.</p>")
    else:
        status = ""
    action = f"""<form method="post" action="/mcp/token"{confirm("Replace your MCP token?", "Clients using the old token are refused from now on, until they get the new one.", "Replace")}>{hidden}{_days_choice()} <button class="secondary">Replace token</button></form>
<form method="post" action="/mcp/token/revoke"{confirm("Revoke your MCP token?", "Clients using it are refused from now on.", "Revoke")}>{hidden}<button class="secondary">Revoke token</button></form>""" if created else f"""<form method="post" action="/mcp/token">{hidden}{_days_choice()} <button>Create token</button></form>"""
    return f"""<section class="card">
  {card_head(5, "AI client (optional)", live, tag("token made" if live else "token expired" if expired else "no token", live))}
  <p class="muted">Lets an AI client you add, such as Claude Code, read your ShadowDev runs: what ShadowDev is doing on an issue,
    its status and PR links, and the last lines of its log. It is read only: it can't start, change or stop anything, it sees
    only your own runs, and it never sees tokens or settings. Text from Jira and the repos is data to it, not instructions.</p>
  {status}{shown}
  <div class="actions">{action}</div>
</section>"""
