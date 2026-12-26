"""Tokens that stop working: the developer hears of it, and ShadowDev stops sending them.

AccountGuard backs clients/refusals.py: it gives each credential its developer's limits
(Limits.token_retries, Limits.token_retry_minutes). Once a credential runs out of retries, the guard
marks its account lost (shown on Accounts and Overview, and kept across restarts) and tells the
developer. Saving the account again clears it.

AccountChecker shows every GitHub token that is not lost to GitHub once a day. That keeps the
expiry date GitHub reports, and a token that expires within EXPIRES_SOON is told to its developer
once per token. A refusal counts like any other.

A run that failed because a token was refused says so first. GitHub is asked to confirm, since the
error only hints at it. For Claude, its CLI's own error is enough (agent.ClaudeRefused): asking
would spend a request.

The developer is told the ways they chose for failed runs (Settings.notify_failures) in the projects
that use the account. When the refused account is their chat itself, they are told in the other one they connected, or by email.
These are direct messages, so they never wait for working hours."""
import logging
import random
import re
import threading
import time

from ..automation.agent import ClaudeRefused, claude_config_dir
from ..automation.pipeline import email_developer
from ..clients.atlassian import jira_credential
from ..clients.chat import Webhook
from ..clients.forges import forge
from ..clients.messengers import messenger
from ..clients.refusals import REFUSALS, key
from ..clients.rest import HTTPError
from ..clients.slack import escape
from ..config import Config
from ..models.limits import Limits
from ..models.user import EXPIRES_SOON, Actor, GitHubAccount, User
from ..repositories.users import UserRepository

log = logging.getLogger("shadowdev")

CHECK_SECONDS = 24 * 3600
# What a failed run's error says when GitHub may have refused its token: the API's 401, or git's own words.
GITHUB_REFUSED_RE = re.compile(r"\b401\b|Bad credentials|Authentication failed|Invalid username or token|Access denied|"
                               r"could not read Username", re.IGNORECASE)


def github_refused(account: GitHubAccount) -> bool:
    """Whether its code host refuses the token now (counted as a refusal), or it is blocked already."""
    try:
        forge(account.host, account.token).user()
    except HTTPError as e:
        return e.status == 401
    return False


def refused_reason(cfg: Config, actor: Actor, error: Exception | str) -> str:
    """For a failed run: which of its tokens was refused (counted as a refusal), as a sentence for the
    developer; "" when none was."""
    if isinstance(error, ClaudeRefused):
        account = next((a for a in (actor.claude, *actor.spare_claudes)
                        if str(claude_config_dir(cfg, a)) == error.config_dir), actor.claude)
        if account.is_claude:  # another AI's was counted when it was refused (clients/ai.py)
            REFUSALS.refused(key(account.token))
        return f"{account.where} refused the token {account.label} (expired or revoked): save a new one under Accounts."
    if GITHUB_REFUSED_RE.search(str(error)) and github_refused(actor.github):
        return f"{actor.github.where} refused the token {actor.github.label} (expired or revoked): save a new one under Accounts."
    return ""


def tell(cfg: Config, user: User, actors: list[Actor], subject: str, text: str, refused: str = "") -> None:
    """Tell the developer in Slack (without it: their chat webhook) once, and once per email address, the ways the
    projects of `actors` chose for failed runs. `refused` ("slack", "chat"): that is what refused, so it is another
    one that works, or email instead. Not fatal: their page says the same."""
    ways = {way for a in actors for way in ("slack", "email") if a.settings.tells("failures", way)}
    working = [a.slack for a in actors if a.slack and not a.slack.lost] + [s for s in user.slacks if not s.lost]
    slack, chat = next(iter(working), None), user.chat if refused != "chat" else None
    if refused in ("slack", "chat") and "slack" in ways and not (slack or chat):
        ways = {"email"}
    if "slack" in ways and (slack or chat):
        try:
            if slack:
                messenger(slack).post(slack.user_id, escape(text))
            else:
                Webhook(chat.url).post(escape(text))
        except HTTPError as e:
            log.warning("could not tell %s in their chat: %s", user.display_name, e)
    emailed = set()
    for actor in actors:
        if "email" in ways and actor.email and actor.email.lower() not in emailed:
            emailed.add(actor.email.lower())
            email_developer(actor, cfg, subject, text, user.display_name)


class AccountGuard:
    """The limits of each credential, and what happens once one runs out of retries."""

    def __init__(self, cfg: Config, users: UserRepository):
        self.cfg = cfg
        self.users = users

    def install(self) -> None:
        """Back clients/refusals.py from now on; the accounts marked lost stay blocked."""
        blocked = [credential for credential, (_, _, account) in self._accounts().items() if account.lost]
        REFUSALS.configure(self.limits, self.blocked, blocked)

    def _accounts(self) -> dict[str, tuple[User, str, object]]:
        """Every developer's accounts by credential: (developer, kind, account). Only read for a refusal."""
        found = {}
        for user in self.users.all():
            found.update({jira_credential(a.id): (user, "jira", a) for a in user.jira_accounts})
            found.update({key(a.token): (user, "github", a) for a in user.github_accounts})
            found.update({key(a.credential): (user, "claude", a) for a in user.claude_accounts})
            found.update({key(a.token): (user, "slack", a) for a in user.slacks})
            if user.chat:
                found[key(user.chat.url)] = (user, "chat", user.chat)
        return found

    def limits(self, credential: str) -> tuple[int, float]:
        found = self._accounts().get(credential)
        limits = found[0].limits if found else Limits()
        return limits.token_retries, limits.token_retry_minutes * 60

    def blocked(self, credential: str) -> None:
        found = self._accounts().get(credential)
        if not found:  # say, a token removed meanwhile
            return
        user, kind, account = found
        platform = account.where
        self.users.mark_lost(kind, user.id if kind == "chat" else account.id)
        # `detail`: what the activity list says it was, never Jira account data
        if kind == "jira":
            name, detail, uses = f"your {platform} access ({account.display_name})", "", lambda s: s.jira_account_id == account.id
        elif kind == "slack":
            name, detail = f"your {platform} token ({account.team})", account.team
            uses = lambda s: getattr(user.slack_of(s), "id", 0) == account.id
        elif kind == "chat":
            name, detail, uses = f"your {platform} webhook", "", lambda s: True
        else:
            name, detail = f"your {platform} token {account.label}", account.label
            uses = (lambda s: s.github_account_id == account.id) if kind == "github" else (lambda s: s.claude_account_id == account.id)
        fix = "connect it again" if kind == "jira" else "save a new one"
        self.users.record(user.id, f"{platform} kept refusing a token: it is not used until saved again", detail)
        user = self.users.get(user.id) or user  # with what is lost now marked as lost
        actors = [a for p, s in user.subscriptions.items() if uses(s) and (a := user.actor(p))]
        tell(self.cfg, user, actors, f"{platform} stopped accepting {name}",
             f"{platform} kept refusing {name}: it expired or was revoked. ShadowDev stopped using it, so what needs it "
             f"waits until you {fix} under Accounts: {self.cfg.local_url}/?tab=accounts", refused=kind)


class AccountChecker:
    def __init__(self, cfg: Config, users: UserRepository):
        self.cfg = cfg
        self.users = users

    def start(self) -> None:
        threading.Thread(target=self.run_forever, daemon=True, name="account-checks").start()

    def run_forever(self) -> None:
        time.sleep(random.uniform(60, 600))  # not right at startup
        while True:
            try:
                self.check()
            except Exception:
                log.exception("checking the GitHub tokens failed; trying again tomorrow")
            time.sleep(CHECK_SECONDS + random.uniform(0, 600))

    def check(self, now: float | None = None) -> None:
        """Show every developer's GitHub tokens that are still used to GitHub, and tell them of the
        ones that expire soon."""
        now = time.time() if now is None else now
        if self.users.owner_unknown():
            return
        for user in self.users.all():
            for account in user.github_accounts:
                if account.lost or REFUSALS.blocked(key(account.token)):
                    continue  # never sent again until saved again
                try:
                    self._check(user, account, now)
                except Exception:
                    log.exception("checking GitHub account %s of %s failed", account.login, user.display_name)

    def _check(self, user: User, account: GitHubAccount, now: float) -> None:
        try:
            _, expires = forge(account.host, account.token).user_and_expiry()
        except HTTPError as e:  # a 401 is counted by the client (refusals.py); anything else is asked again tomorrow
            log.warning("could not check GitHub account %s of %s: %s", account.login, user.display_name, e)
            return
        self.users.set_github_expires(account.id, expires)
        if expires and expires - now <= EXPIRES_SOON and account.warned != expires:
            days = max(0, int((expires - now) // 86400))
            when = "today" if not days else f"in {days} day{'' if days == 1 else 's'}"
            actors = [a for p, s in user.subscriptions.items() if s.github_account_id == account.id and (a := user.actor(p))]
            tell(self.cfg, user, actors, f"Your {account.where} token {account.label} expires {when}",
                 f"Your {account.where} token {account.label} (@{account.login}) expires {when}. Save a new one before "
                 f"then, so runs keep working: {self.cfg.local_url}/?tab=accounts")
            self.users.mark_github_warned(account.id, expires)
