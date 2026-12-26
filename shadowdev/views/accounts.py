"""The Accounts tab: the developer's Jira, code host, AI and chat accounts, and their token for the MCP server."""
import time

from ..models import ai
from ..models.forge import GITHUB_COM, HOSTS, name_of
from ..models.messenger import HOSTS as CHATS
from ..models.tracker import EXAMPLES, NAMES
from ..models.user import User
from ..repositories.mcp_tokens import DAYS, DEFAULT_DAYS
from .components import card_head, confirm, esc, options, plural, remove_form, tag

# What removing an account does, said before it is removed.
REMOVING_JIRA = ("The runs that use it are stopped, the automation settings of its projects are removed (each needs another "
                 "account), and the logs of your runs are deleted.")
REMOVING_CHAT = "Nothing is posted there or read for you any more. Projects that use it use your first other chat account."
REMOVING = "The runs that use it are stopped. Projects that use it wait until you choose another {} account."


def accounts_panel(user: User, hidden: str, claude_usage: dict[int, tuple[str, bool]], mcp_token: str = "",
                   mcp_created: float = 0, mcp_expires: float = 0, server_url: str = "", teams: bool = False) -> str:
    """`teams`: there is an app for Teams."""
    return f"""
<p class="muted intro">Connect each account you work with, e.g. a personal and an office one of each. Every
  project says which ones it runs with, and any number of projects can share one. ShadowDev needs an issue tracker, a code host
  and an AI.</p>
{_jira_card(user, hidden)}
{_github_card(user, hidden)}
{_claude_card(user, hidden, claude_usage)}
{_ai_card(user, hidden, claude_usage)}
{_slack_card(user, hidden, teams)}
{_chat_card(user, hidden)}
{_mcp_card(hidden, mcp_token, mcp_created, mcp_expires, server_url)}"""


def _count_tag(count: int) -> str:
    return tag(plural(count, "account") if count else "not connected", bool(count))


def _warning(text: str) -> str:
    return f' <span class="tag warn">{esc(text)}</span>' if text else ""


def _jira_card(user: User, hidden: str) -> str:
    items = "".join(
        f'<li><span>{esc(a.display_name)}{f" <span class=muted>({esc(a.email)})</span>" if a.email else ""}'
        f'{_warning("connect it again, with an API token") if a.lost else ""}'
        f'<br><span class="muted">{esc(", ".join(s.name for s in a.sites) or "no site")}</span></span>'
        f'{remove_form("/jira/remove", "jira_account_id", a.id, hidden, a.display_name, REMOVING_JIRA)}</li>'
        for a in user.jira_accounts)
    count = len(user.jira_accounts)
    return f"""<section class="card">
  {card_head(1, "Issue trackers", bool(count), _count_tag(count))}
  <ul class="items">{items}</ul>
  <form method="post" action="/jira">{hidden}
<div class="grid">
  <label>Issue tracker <select name="tracker" required>{options([("jira", "Jira"), *NAMES.items()], "jira")}</select></label>
  <label>Site <input name="tracker_site" required placeholder="https://acme.atlassian.net" spellcheck="false" autocomplete="off"></label>
  <label>Email <span class="optional">Jira only</span> <input name="tracker_email" type="email" placeholder="you@acme.com" autocomplete="off"></label>
  <label>API token <input name="tracker_token" type="password" required autocomplete="off"></label>
</div>
<p class="hint"><b>Jira:</b> make an API token at <b>id.atlassian.com → Security → API tokens</b>. It lasts a year at most:
  then save a new one here.<br><b>Others:</b> the site is your organization, group, workspace or user there, like
  {esc(EXAMPLES["github"])} or {esc(EXAMPLES["linear"])}, and the token one that reads and writes its issues.<br>ShadowDev reads the
  issues assigned to this account and comments as it. Saving another site or token of an account adds to it.</p>
<button>Save issue tracker account</button>
  </form>
</section>"""


def _github_card(user: User, hidden: str) -> str:
    items = "".join(
        f'<li><span>{esc(g.label)} <span class="muted">{esc(g.where)} · @{esc(g.login)} · commits as {esc(g.git_name)}</span>'
        f'{_warning(g.expiry_warning())}</span>'
        f'{remove_form("/github/remove", "github_account_id", g.id, hidden, g.label, REMOVING.format("code host"))}</li>'
        for g in user.github_accounts)
    count = len(user.github_accounts)
    return f"""<section class="card">
  {card_head(2, "Code hosts", bool(count), _count_tag(count))}
  <ul class="items">{items}</ul>
  <form method="post" action="/github">{hidden}
<div class="grid">
  <label>Code host <select name="github_host" required>{options([(h, name_of(h)) for h in HOSTS], GITHUB_COM)}</select></label>
  <label>Label <input name="github_label" placeholder="e.g. office (default: the login)" autocomplete="off" maxlength="40"></label>
  <label>Access token <input name="github_token" type="password" autocomplete="off" required
    placeholder="github_pat_…, glpat-… or ATATT…"></label>
</div>
<p class="hint"><b>GitHub:</b> a <b>fine-grained token</b> with access to the projects' repositories and <b>Contents</b> and
  <b>Pull requests</b> set to read and write, or a <b>classic token</b> with the <b>repo</b> scope (add
  <b>workflow</b> if changes may touch <code>.github/workflows</code>). With organization SSO, authorize the
  token for it.<br><b>GitLab:</b> a personal access token with the <b>api</b> scope.<br><b>Bitbucket:</b> an Atlassian API
  token with scopes, for Bitbucket: read your account and workspaces, read and write repositories and pull requests, and
  read pipelines.<br><b>Azure DevOps:</b> a personal access token: Code (read &amp; write), Build (read), User Profile (read).<br>
  <b>Gitea, Forgejo:</b> an access token: repository (read and write), user and organization (read).<br><b>Bitbucket Data
  Center:</b> an HTTP access token with repository write.<br>A token for an account you already connected replaces its old one.</p>
<button>Save code host account</button>
  </form>
</section>"""


def _ai_accounts(user: User, hidden: str, usage: dict[int, tuple[str, bool]], claude: bool) -> tuple[int, str]:
    """(how many, a list item for each) of the developer's Claude accounts, or those of other AIs: with what is known
    of its usage limits (from its last request) and its daily cap."""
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

    def model(account) -> str:
        if account.is_claude:
            return ""
        models = " and ".join(filter(None, [account.options.model, account.options.small_model]))
        return f' <span class="muted">{esc(account.where)} · {esc(models)}</span>'

    accounts = [c for c in user.claude_accounts if c.is_claude == claude]
    return len(accounts), "".join(
        f'<li><span>{esc(c.label)}{model(c)}{_warning("token was refused: save a new one") if c.lost else ""}{used(c.id)}{cap(c)}</span>'
        f'{remove_form("/claude/remove", "claude_account_id", c.id, hidden, c.label, REMOVING.format("AI"))}</li>' for c in accounts)


def _claude_card(user: User, hidden: str, usage: dict[int, tuple[str, bool]]) -> str:
    count, items = _ai_accounts(user, hidden, usage, claude=True)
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


def _ai_card(user: User, hidden: str, usage: dict[int, tuple[str, bool]]) -> str:
    count, items = _ai_accounts(user, hidden, usage, claude=False)
    return f"""<section class="card">
  {card_head(4, "Another AI (instead of Claude, or beside it)", bool(count), _count_tag(count))}
  <ul class="items">{items}</ul>
  <form method="post" action="/ai">{hidden}
<div class="grid">
  <label>Provider <select name="ai_provider" required>{options([(p, ai.name_of(p)) for p in ai.URLS], None, "Choose…")}</select></label>
  <label>Label <input name="ai_label" placeholder="default: the provider" autocomplete="off" maxlength="40"></label>
  <label>API key <input name="ai_token" type="password" autocomplete="off" required></label>
  <label>Model <input name="ai_model" required maxlength="100" placeholder="its name in the provider's API" spellcheck="false" autocomplete="off"></label>
  <label>Small model <span class="optional">optional</span> <input name="ai_small_model" maxlength="100"
    placeholder="for rating issues and simple ones" spellcheck="false" autocomplete="off"></label>
  <label>Price in <span class="optional">optional</span> <input name="ai_price_in" placeholder="$ per million tokens" inputmode="decimal" autocomplete="off"></label>
  <label>Price out <span class="optional">optional</span> <input name="ai_price_out" placeholder="$ per million tokens" inputmode="decimal" autocomplete="off"></label>
</div>
<p class="hint">Choose a strong coding model that can call tools; the issue and the code it reads are sent to its provider. Saving
  asks each model for one word. The prices are for costs and the daily cap (OpenRouter says them itself). It sees
  screenshots when its model takes pictures, and has no usage limits to wait for. A key under a label you already have replaces it.</p>
<button>Save AI account</button>
  </form>
</section>"""


TEAMS_FORM = """<form method="post" action="/slack/teams" data-reload>{hidden}<button class="secondary">Connect Teams</button>
  <p class="hint">Opens Microsoft, where you let ShadowDev read channels and post as you. Commands go to your chat with
    yourself; it has no threads, so each starts with <b>shadowdev</b>.</p></form>"""


def _mattermost_form(hidden: str) -> str:
    return f"""<form method="post" action="/slack/mattermost">{hidden}
<div class="grid"><label>Mattermost <select name="mattermost_host">{options([(h, h) for h in CHATS], CHATS[0])}</select></label>
<label>Access token <input name="mattermost_token" type="password" autocomplete="off" required></label></div>
<p class="hint">Mattermost: your profile → <b>Security → Personal Access Tokens</b> (its admin may have to allow them).</p>
<button class="secondary">Save Mattermost account</button></form>"""


def _slack_card(user: User, hidden: str, teams: bool) -> str:
    count = len(user.slacks)
    items = "".join(
        f'<li><span>{esc(s.where)} · {esc(s.team)} <span class="muted">member {esc(s.user_id)}</span>'
        f'{_warning("token was refused: save a new one") if s.lost else ""}</span>'
        f'{remove_form("/slack/remove", "slack_account_id", s.id, hidden, s.title, REMOVING_CHAT)}</li>' for s in user.slacks)
    return f"""<section class="card">
  {card_head(5, "Slack, Mattermost or Teams (optional)", bool(count), _count_tag(count))}
  <ul class="items">{items}</ul>
  <form method="post" action="/slack">{hidden}
<label>Slack user token <input name="slack_token" type="password" autocomplete="off" required placeholder="xoxp-…"></label>
<p class="hint">For projects with a review channel: ShadowDev asks there for review of the PRs it opens, as you,
  and reviews the PRs you are mentioned on. Create a Slack app for yourself at <b>api.slack.com/apps</b>, add the
  <b>User Token Scopes</b> <code>chat:write</code>, <code>reactions:write</code>, <code>channels:history</code>,
  <code>groups:history</code>, and, for commands you write to yourself, <code>im:history</code> and
  <code>im:write</code>,
  install it to the workspace, and paste its <b>User OAuth Token</b>.</p>
<button>Save Slack account</button>
  </form>
  {_mattermost_form(hidden) if CHATS else ""}
  {TEAMS_FORM.format(hidden=hidden) if teams else ""}
  <p class="hint">Mattermost and Teams appear here once the Server tab has your Mattermost server or your app for Teams.
    Each project says which of these accounts it uses.</p>
</section>"""


def _days_choice() -> str:
    """The token's duration: one of the offered days, the default preselected."""
    options = "".join(f'<option value="{d}"{" selected" if d == DEFAULT_DAYS else ""}>{d} days</option>' for d in DAYS)
    return f'<label>Valid for <select name="days">{options}</select></label>'


def _chat_card(user: User, hidden: str) -> str:
    """The webhook itself is never shown: whoever has it can post there."""
    chat = user.chat
    name = chat.where if chat else ""
    current = (f'<ul class="items"><li><span>{esc(name)}{_warning("webhook was refused: save a new one") if chat.lost else ""}</span>'
               f'<form method="post" action="/chat/remove"{confirm("Remove your chat webhook?", "Nothing is sent to you there any more.", "Remove")}>{hidden}'
               f'<button class="secondary small">Remove</button></form></li></ul>') if chat else ""
    return f"""<section class="card">
  {card_head(6, "Teams, Discord or Google Chat (optional)", bool(chat), tag(name or "not connected", bool(chat)))}
  {current}
  <form method="post" action="/chat">{hidden}
<label>Incoming webhook <input name="chat_webhook" type="password" autocomplete="off" required placeholder="https://…"></label>
<p class="hint">None of those? What ShadowDev tells you (decisions it needs, incomplete tickets, failed runs) goes to this webhook
  instead. <b>Teams:</b> in a chat or channel, Workflows → <b>Send webhook alerts</b>. <b>Discord:</b> channel settings →
  Integrations → Webhooks. <b>Google Chat:</b> space → Apps &amp; integrations → Webhooks. Everyone in that channel reads
  it, so use one of your own. It only sends: commands and PR reviews on request need one of the chats above.</p>
<button>Save chat webhook</button>
  </form>
</section>"""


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
  {card_head(7, "AI client (optional)", live, tag("token made" if live else "token expired" if expired else "no token", live))}
  <p class="muted">Lets an AI client you add, such as Claude Code, read your ShadowDev runs: what ShadowDev is doing on an issue,
    its status and PR links, and the last lines of its log. It is read only: it can't start, change or stop anything, it sees
    only your own runs, and it never sees tokens or settings. Text from Jira and the repos is data to it, not instructions.</p>
  {status}{shown}
  <div class="actions">{action}</div>
</section>"""
