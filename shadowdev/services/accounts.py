"""The accounts ShadowDev works with: any number of each kind (e.g. personal and office), each usable in any number of
projects; pausing; and deleting everything. Every token is checked where it is from before it is saved."""
import re
import secrets
import shutil
import time

from ..automation import limits as claude_limits
from ..automation.agent import check_api, check_token, claude_config_dir, token_variable
from ..clients import atlassian
from ..clients.atlassian import jira_credential
from ..clients.chat import Webhook
from ..clients.forges import commit_identity, forge
from ..clients.messengers import messenger
from ..clients.oauth import teams_app
from ..clients.refusals import REFUSALS
from ..clients.refusals import key as credential
from ..clients.rest import HTTPError
from ..clients.slack import SCOPES, Slack
from ..clients.trackers import tracker_client
from ..config import Config
from ..models import ai, limits
from ..models.chat import kind_of
from ..models.forge import GITHUB_COM, HOSTS, name_of
from ..models.messenger import HOSTS as CHATS
from ..models.messenger import SLACK, TEAMS
from ..models.messenger import name_of as messenger_name
from ..models.settings import EMAIL_RE
from ..models.tracker import EXAMPLES, NAMES, SITES, parse
from ..models.user import ClaudeAccount, Site, SlackAccount, User
from ..repositories.users import AccountInUse, UserRepository
from .errors import UserError
from .run_queue import RunQueue

MAX_ACCOUNTS = 10  # of each kind, per developer
CAP_RE = re.compile(r"[0-9]{1,5}(\.[0-9]{1,2})?")  # US dollars
NO_TEAMS = "ShadowDev has no app for Teams yet: give it one on the Server tab."
ID_RE = re.compile(r"[0-9]{1,18}")


def without_whitespace(token: str) -> str:
    """Tokens never contain whitespace, but a long one copied from a wrapped terminal line can
    pick up spaces or line breaks; the claude CLI then ignores it ("Not logged in")."""
    return "".join(token.split())


def clean_label(label: str, default: str) -> str:
    label = " ".join(label.split())[:40]
    return label or default


def form_id(value: str) -> int | None:
    """An ID from a form or URL: digits only, short enough to be an ID (isdigit() also takes other digits)."""
    return int(value) if ID_RE.fullmatch(value) else None


class AccountService:
    def __init__(self, cfg: Config, users: UserRepository, queue: RunQueue):
        self.cfg = cfg
        self.users = users
        self.queue = queue

    def connect_tracker(self, user: User, kind: str, site: str, token: str, email: str = "") -> None:
        """An issue tracker account: Jira (`email` and an API token), or another of models/tracker.KINDS (an access token)."""
        token = without_whitespace(token)
        if kind != "jira" and kind not in NAMES:
            raise UserError("Choose one of the issue trackers.")
        if not token:
            raise UserError("Paste an API token of your account there.")
        try:
            me, found, secret, scoped = self._jira(site, email, token) if kind == "jira" else self._tracker(kind, site, token)
        except HTTPError as e:
            raise UserError(f"{NAMES.get(kind, 'Jira')} did not accept this token for that site." if e.status in (401, 403)
                            else f"{NAMES.get(kind, 'Jira')} could not be reached there ({e.status or e}).") from None
        known = next((a for a in user.jira_accounts if a.account_id == me["accountId"]), None)
        if not known and len(user.jira_accounts) >= MAX_ACCOUNTS:
            raise UserError(f"You can connect at most {MAX_ACCOUNTS} issue tracker accounts.")
        # A token is of an account, not of a site: the other sites it was connected for work with the new one too.
        sites = {s.cloud_id: s for s in (*(known.sites if known else ()), found)}
        try:
            self.users.save_jira_account(user.id, me["accountId"], me.get("displayName") or me["accountId"],
                                         me.get("emailAddress") or email.strip(), list(sites.values()), secret, scoped)
        except AccountInUse:
            raise UserError("That account belongs to someone else in this ShadowDev's database.") from None
        for account in self.users.get(user.id).jira_accounts:
            if account.account_id == me["accountId"]:
                REFUSALS.forgive(jira_credential(account.id))  # connected again: it may be used
        self.users.record(user.id, "Connected a Jira account" if kind == "jira" else "Connected an issue tracker account")

    @staticmethod
    def _jira(site: str, email: str, token: str) -> tuple[dict, Site, str, bool]:
        """(the account, its site, what is kept as its token, whether the token has scopes)."""
        url, email = atlassian.site_url(site), email.strip()
        if not url:
            raise UserError("Jira site: its address, like https://acme.atlassian.net.")
        if not EMAIL_RE.fullmatch(email):
            raise UserError("Jira needs the email address of your Atlassian account beside the token.")
        try:
            cloud_id = atlassian.cloud_id(url)
        except (HTTPError, ValueError):
            raise UserError(f"There is no Jira site at {url}.") from None
        secret, scoped = f"{email}:{token}", False
        try:
            me = atlassian.jira(url, cloud_id, secret, scoped).myself()
        except HTTPError as e:
            if e.status not in (401, 403, 404):
                raise
            scoped = True  # a token with scopes is refused by the site itself
            me = atlassian.jira(url, cloud_id, secret, scoped).myself()
        if me.get("accountType") != "atlassian" or not me.get("accountId"):
            raise UserError("Use the token of a person's Atlassian account.")
        return me, Site(cloud_id, url, url.removeprefix("https://").removesuffix(".atlassian.net")), secret, scoped

    @staticmethod
    def _tracker(kind: str, address: str, token: str) -> tuple[dict, Site, str, bool]:
        address = address.strip().rstrip("/")
        found = parse(kind, address if "://" in address else f"https://{address}")
        if not found:
            raise UserError(f"{NAMES[kind]}: the address of your organization, group, workspace or user there, like "
                            f"{EXAMPLES[kind]} (a host of your own is added on the Server tab first).")
        client = tracker_client(found, token)
        if not client.is_member():
            raise UserError(f"Your account there is not a member of {found.name}, or the token may not read that.")
        SITES[found.cloud_id] = found
        return client.myself(), Site(found.cloud_id, found.url, found.name), token, False

    def remove_jira(self, user: User, jira_account_id: str) -> None:
        account = user.jira(form_id(jira_account_id))
        if not account:
            raise UserError("That issue tracker account is not connected.")
        self.queue.stop_runs(user.id, {p for p, s in user.subscriptions.items() if s.jira_account_id == account.id})
        self.users.remove_jira_account(user.id, account.id)
        self.users.record(user.id, "Removed a Jira account")

    def connect_github(self, user: User, token: str, label: str = "", host: str = GITHUB_COM) -> None:
        """An account on a code host of this server (models/forge.HOSTS)."""
        token, host = without_whitespace(token), host or GITHUB_COM
        if host not in HOSTS:
            raise UserError("Choose one of the code hosts this server knows.")
        where = name_of(host)
        if not token:
            raise UserError(f"Paste a {where} access token.")
        REFUSALS.forgive(credential(token))  # saved again (say, once authorized for SSO): asked afresh
        try:
            gh_user, expires = forge(host, token).user_and_expiry()
        except HTTPError as e:
            raise UserError(f"{where} did not accept this token." if e.status in (401, 403)
                            else f"Could not reach {where} ({e.status}).") from None
        known = any((g.host, g.login) == (host, gh_user["login"]) for g in user.github_accounts)
        if not known and len(user.github_accounts) >= MAX_ACCOUNTS:
            raise UserError(f"You can connect at most {MAX_ACCOUNTS} code host accounts.")
        name, email = commit_identity(gh_user, host)
        self.users.save_github(user.id, clean_label(label, gh_user["login"]), token, gh_user["login"], name, email, expires, host)
        self.users.record(user.id, f"Saved a {where} token", gh_user["login"])

    def remove_github(self, user: User, github_account_id: str) -> None:
        account = user.github(form_id(github_account_id))
        if not account:
            raise UserError("That code host account is not connected.")
        self.queue.stop_runs(user.id, {p for p, s in user.subscriptions.items() if s.github_account_id == account.id})
        self.users.remove_github(user.id, account.id)
        self.users.record(user.id, f"Removed a {account.where} account", account.login)

    def connect_claude(self, user: User, token: str, label: str = "") -> None:
        """A token under a label the developer already has replaces that account's token."""
        token = without_whitespace(token)
        if not shutil.which("claude"):
            raise UserError("Claude accounts work through Claude Code, which is not installed on this computer: install it, then "
                            "restart ShadowDev.")
        if not token_variable(token):
            raise UserError("That is not a Claude token: use the sk-ant-oat… token from `claude setup-token`, "
                            "or an sk-ant-api… key from the Anthropic Console.")
        label = clean_label(label, "Claude")
        existing, key = self._ai_account(user, label, ai.CLAUDE)
        try:
            check_token(token, claude_config_dir(self.cfg, key), self.cfg)
        except Exception as e:
            if not existing:
                shutil.rmtree(claude_config_dir(self.cfg, key), ignore_errors=True)
            raise UserError(f"Claude did not accept this token: {e}") from None
        self.users.save_claude(user.id, label, token, key)
        REFUSALS.forgive(credential(token))
        self.users.record(user.id, "Saved a Claude token", label)

    @staticmethod
    def _ai_account(user: User, label: str, provider: str) -> tuple[ClaudeAccount | None, str]:
        """(the developer's account a token under this label replaces, its config key: a new one for a new account)."""
        existing = next((c for c in user.claude_accounts if c.label == label), None)
        if existing and existing.provider != provider:
            raise UserError(f"{label} is your {existing.where} account: choose another label.")
        if not existing and len(user.claude_accounts) >= MAX_ACCOUNTS:
            raise UserError(f"You can connect at most {MAX_ACCOUNTS} AI accounts.")
        return existing, existing.config_key if existing else secrets.token_hex(8)

    def connect_ai(self, user: User, provider: str, token: str, label: str, options: dict[str, str]) -> None:
        """An account of another AI than Claude (models/ai.py). `options`: its model, small_model, price_in and
        price_out as typed. Saved once each model answered through a tool, which all work needs."""
        if provider not in ai.URLS:
            raise UserError("Choose one of the AI providers this server knows.")
        name, token = ai.name_of(provider), without_whitespace(token)
        if not token:
            raise UserError(f"Paste an API key of {name} (a server that wants none takes any word).")
        try:
            chosen = ai.parse_options(**options)
        except ValueError as e:
            raise UserError(f"{e}.") from None
        label = clean_label(label, name)
        existing, key = self._ai_account(user, label, provider)
        account = ClaudeAccount(0, label, token, key, provider=provider, options=chosen)
        REFUSALS.forgive(credential(account.credential))
        try:
            check_api(account, self.cfg)
        except Exception as e:
            raise UserError(f"{name} did not do a small test: {e}") from None
        self.users.save_claude(user.id, label, token, key, provider, chosen)
        self.users.record(user.id, f"Saved an AI account of {name}", label)

    def claude_usage(self, user: User) -> dict[int, tuple[str, bool]]:
        """Per Claude account of the developer: (its usage limits in words, "" when not known yet;
        whether it is at a limit, so no run starts on it)."""
        now, found = time.time(), {}
        for c in user.claude_accounts:
            key = str(claude_config_dir(self.cfg, c))
            text, held = claude_limits.USAGE.state(key, now)
            spent, cap = claude_limits.SPEND.today(key, now)
            today = f"${spent:,.2f} spent today" + (f" of its ${cap:,.2f} daily cap" if cap else "") if spent or cap else ""
            found[c.id] = (". ".join(filter(None, [text, today])), held or claude_limits.SPEND.held(key, now) is not None)
        return found

    def set_claude_cap(self, user: User, claude_account_id: str, dollars: str) -> None:
        """What the account may spend a day before no new run starts on it; "" or 0 for no cap."""
        account, text = user.claude(form_id(claude_account_id)), dollars.strip()
        if not account:
            raise UserError("That AI account is not connected.")
        if text and not CAP_RE.fullmatch(text):
            raise UserError("The daily cap must be US dollars, like 10 or 7.50. Leave it empty for none.")
        cap = float(text or 0)
        if cap and not (account.is_claude or account.provider in ai.SAYS_COST or account.options.price_in):
            raise UserError(f"{account.where} doesn't say what a request costs: save the account again with its prices first.")
        self.users.set_claude_cap(account.id, cap)
        self.users.record(user.id, f"Changed a daily cap of {account.where}", f"{account.label}: {f'${cap:,.2f}' if cap else 'none'}")

    def remove_claude(self, user: User, claude_account_id: str) -> None:
        account = user.claude(form_id(claude_account_id))
        if not account:
            raise UserError("That AI account is not connected.")
        self.queue.stop_runs(user.id, {p for p, s in user.subscriptions.items() if s.claude_account_id == account.id})
        if self.users.remove_claude(user.id, account.id):
            shutil.rmtree(claude_config_dir(self.cfg, account), ignore_errors=True)
        self.users.record(user.id, f"Removed a {account.where} account", account.label)

    def connect_mattermost(self, user: User, token: str, host: str) -> None:
        """An access token of a Mattermost server."""
        token = without_whitespace(token)
        if host not in CHATS or not token:
            raise UserError("Choose one of your Mattermost servers (Server tab), and paste an access token of yours there.")
        self._save_messenger(user, token, host)

    def connect_teams(self, user: User, code: str) -> None:
        """The code Microsoft sent back becomes a grant to read and write the developer's Teams."""
        app = teams_app(self.cfg)
        if not app:
            raise UserError(NO_TEAMS)
        try:
            token = app.exchange(code).refresh_token
        except HTTPError as e:
            raise UserError(f"Connecting Teams failed ({e.status}). Try again.") from None
        self._save_messenger(user, token, TEAMS)

    def _save_messenger(self, user: User, token: str, host: str) -> None:
        name = messenger_name(host)
        REFUSALS.forgive(credential(token))
        try:
            me = messenger(SlackAccount(token, "", "", host=host)).whoami()
        except HTTPError as e:
            raise UserError(f"{name} did not accept this ({e}).") from None
        self._save_slack(user, token, me["user_id"], me["team"], host)
        self.users.record(user.id, "Saved a chat account", name)

    def _save_slack(self, user: User, token: str, member: str, team: str, host: str = SLACK) -> None:
        if len(user.slacks) >= MAX_ACCOUNTS and not any((a.host, a.team, a.user_id) == (host, team, member) for a in user.slacks):
            raise UserError(f"You can connect at most {MAX_ACCOUNTS} chat accounts.")
        self.users.save_slack(user.id, token, member, team, host)

    def connect_slack(self, user: User, token: str) -> None:
        """The developer's own Slack user token: review requests are posted, and mentions of them
        read, as them. One of each workspace."""
        token = without_whitespace(token)
        if not token.startswith("xoxp-"):
            raise UserError("Paste a Slack user token: it starts with xoxp-.")
        REFUSALS.forgive(credential(token))
        try:
            me = Slack(token).whoami()
        except HTTPError as e:
            raise UserError(f"Slack did not accept this token ({e}). It needs the scopes {', '.join(SCOPES)}.") from None
        self._save_slack(user, token, me["user_id"], me.get("team") or "Slack")
        self.users.record(user.id, "Saved a Slack token", me.get("team") or "Slack")

    def remove_slack(self, user: User, slack_account_id: str) -> None:
        account = next((a for a in user.slacks if a.id == form_id(slack_account_id)), None)
        if not account:
            raise UserError("That chat account is not connected.")
        self.users.remove_slack(user.id, account.id)
        self.users.record(user.id, f"Removed a {account.where} account", account.team)

    def connect_chat(self, user: User, url: str) -> None:
        """The developer's own incoming webhook, where they are written to when they have no Slack: it is saved once
        a first message went through."""
        url = without_whitespace(url)
        if not kind_of(url):
            raise UserError("Paste the https address of an incoming webhook of Microsoft Teams (Workflows), Discord or Google Chat.")
        REFUSALS.forgive(credential(url))
        chat = Webhook(url)
        try:
            chat.post("ShadowDev will write to you here.")
        except HTTPError as e:
            raise UserError(f"The webhook did not take a message ({e}).") from None
        self.users.save_chat(user.id, url)
        self.users.record(user.id, "Saved a chat webhook", chat.name)

    def remove_chat(self, user: User) -> None:
        self.users.remove_chat(user.id)
        self.users.record(user.id, "Removed the chat webhook")

    def set_paused(self, user: User, paused: bool) -> None:
        """Paused: nothing runs for the developer (webhooks are ignored, queued runs are
        skipped, runs can't be started); a run in progress finishes. Settings are kept."""
        self.users.set_paused(user.id, paused)
        self.users.record(user.id, "Paused automation" if paused else "Resumed automation")

    def set_limits(self, user: User, values: dict[str, str]) -> None:
        """The developer's timing and limits, as sent by the Settings form (see models.limits.from_form).
        Polls pick them up at their next round, runs when they start."""
        try:
            self.users.set_limits(user.id, limits.from_form(values))
        except ValueError as e:
            raise UserError(str(e)) from None
        self.queue.limits_changed()
        self.users.record(user.id, "Changed timing and limits")

    def delete_account(self, user: User) -> None:
        """Stops the runs in progress, then removes everything ShadowDev holds for the user: accounts, projects and
        runs. The tokens themselves are theirs to revoke."""
        self.queue.stop_runs(user.id)
        for key in self.users.delete(user.id):
            shutil.rmtree(claude_config_dir(self.cfg, key), ignore_errors=True)
