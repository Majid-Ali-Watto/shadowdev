"""A developer and the accounts they connected. One person can have several of each kind, e.g. a
personal and an office Jira, GitHub and Claude; each project says which ones it uses."""
import hashlib
import time
from dataclasses import dataclass, field, replace

from . import ai, messenger, tracker
from .chat import NAMES, kind_of
from .forge import GITHUB_COM, name_of
from .limits import Limits
from .release import ReleaseReport
from .settings import Settings

MODES = ("bugs", "all")  # "bugs": only Bugs; "all": Bugs, Tasks and Stories
EXPIRES_SOON = 7 * 86400  # a GitHub token this near its end is pointed out to its developer
MAX_TESTS = 3  # test messages per way of telling the developer, per project
NOREPLY = "@users.noreply."  # GitHub's and GitLab's address for a hidden email: no mailbox


def address_key(address: str) -> str:
    """Stands for an email address where only "is it the same one?" is kept, not the address."""
    return hashlib.sha256(address.strip().lower().encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Site:
    """A Jira Cloud site."""
    cloud_id: str
    url: str  # https://acme.atlassian.net
    name: str


@dataclass(frozen=True)
class JiraAccount:
    """An account of Jira, or of another issue tracker (models/tracker.py); its token stays in the repository."""
    id: int
    account_id: str  # Atlassian account ID: issues assigned to it are this developer's
    display_name: str
    email: str  # may be empty: Atlassian hides it under some privacy settings
    sites: tuple[Site, ...]
    lost: bool = False  # it was kept refused (clients/refusals.py), or is from before API tokens: to be connected again

    @property
    def where(self) -> str:
        """Whose tracker it is, for what the developer reads: Jira, Linear."""
        return tracker.NAMES.get(self.account_id.split("/")[0], "Jira")

    def can_reach(self, cloud_id: str) -> bool:
        return any(s.cloud_id == cloud_id for s in self.sites)


@dataclass(frozen=True)
class GitHubAccount:
    """An account on a code host: GitHub, or another of models/forge.HOSTS."""
    id: int
    label: str
    login: str
    token: str = field(repr=False)  # never in a log line or an error
    git_name: str  # commit author
    git_email: str
    expires: float = 0  # when the token expires, as GitHub last said (services/account_checks.py); 0: never, or not said
    lost: bool = False  # GitHub kept refusing the token (clients/refusals.py): not sent until a new one is saved
    warned: float = 0  # the `expires` the developer was told is near
    host: str = GITHUB_COM

    @property
    def title(self) -> str:
        """In a list of accounts to choose from."""
        return f"{self.label} (@{self.login}{'' if self.host == GITHUB_COM else ' on ' + self.where})"

    @property
    def where(self) -> str:
        """The host's name, for what the developer reads: GitHub, GitLab (git.acme.com)."""
        return name_of(self.host)

    def expiry_warning(self, now: float | None = None) -> str:
        """"" unless the token was refused, has expired or does within EXPIRES_SOON."""
        if self.lost:
            return "token was refused"
        left = self.expires - (time.time() if now is None else now) if self.expires else EXPIRES_SOON + 1
        if left <= 0:
            return "token expired"
        days = int(left // 86400)
        return "" if left > EXPIRES_SOON else f"token expires in {days} day{'' if days == 1 else 's'}" if days else "token expires today"


@dataclass(frozen=True)
class ClaudeAccount:
    """An account of an AI: Claude, or another provider (what the code calls `claude` is whichever it is)."""
    id: int
    label: str
    token: str = field(repr=False)  # `claude setup-token` OAuth token, or an Anthropic API key
    config_key: str  # its own Claude config directory, data/claude/<config_key>
    lost: bool = False  # Claude kept refusing the token (clients/refusals.py): no run uses it until a new one is saved
    daily_cap: float = 0  # US dollars a day after which no new run starts on it (automation/limits.Spend); 0: none
    provider: str = ai.CLAUDE  # another AI's account is one here too: models/ai.py
    options: ai.Options = ai.NO_OPTIONS  # the models and prices of another AI's

    @property
    def is_claude(self) -> bool:
        return self.provider == ai.CLAUDE

    @property
    def where(self) -> str:
        """Whose AI it is, for what the developer reads: Claude, OpenAI."""
        return ai.name_of(self.provider)

    @property
    def credential(self) -> str:
        """What clients/refusals.py knows it by: another AI's key may be the same for two developers (a team's own server)."""
        return self.token if self.is_claude else f"{self.config_key}:{self.token}"


@dataclass(frozen=True)
class SlackAccount:
    """The developer in their chat, Slack or another of models/messenger.py: ShadowDev posts and reads there as them."""
    token: str = field(repr=False)  # Slack: xoxp-…; Mattermost: a personal access token; Teams: its grant's refresh token
    user_id: str  # Slack member ID, as in <@U012ABC> mentions
    team: str  # the workspace's name
    lost: bool = False  # Slack kept refusing the token (clients/refusals.py): not sent until it is saved again
    host: str = messenger.SLACK
    id: int = 0

    @property
    def title(self) -> str:
        """In a list of accounts to choose from."""
        return f"{self.where} · {self.team}"

    @property
    def where(self) -> str:
        return messenger.name_of(self.host)

    def is_on(self, channel: str | None) -> bool:
        """Whether a project's channel can be one of this chat, and not another's."""
        return bool(channel) and messenger.is_on(self.host, channel)


@dataclass(frozen=True)
class ChatAccount:
    """Where a developer without Slack is written to: their own Teams, Discord or Google Chat webhook."""
    url: str = field(repr=False)  # whoever has it can post there: as secret as a token
    lost: bool = False  # its platform kept refusing it (clients/refusals.py): not used until it is saved again

    @property
    def where(self) -> str:
        return NAMES.get(kind_of(self.url) or "", "your chat")


@dataclass(frozen=True)
class Subscription:
    """A developer in a project: the accounts it runs with there, and what it automates."""
    project_id: int
    jira_account_id: int
    github_account_id: int | None  # None: removed since; the developer must choose another
    claude_account_id: int | None
    mode: str
    base_branches: dict[str, str] = field(default_factory=dict)  # repo name -> branch; missing = default
    settings: Settings = Settings()
    release_report: ReleaseReport | None = None  # the last check of its tickets against the status rules
    tests_sent: dict = field(default_factory=dict)  # test messages sent: services.notifications
    slack_account_id: int | None = None  # None: the first chat account

    def tests_left(self, way: str, address: str = "") -> int:
        """How many test messages the developer may still send `way` ("slack", "email"): MAX_TESTS
        each, the email ones counted again from none when the address they go to changes."""
        sent = self.tests_sent
        if way == "email" and sent.get("email_to") != address_key(address):
            return MAX_TESTS
        return max(0, MAX_TESTS - int(sent.get(way, 0)))


@dataclass(frozen=True)
class Actor:
    """Who a run acts as: one developer, with the accounts of one of their subscriptions."""
    user_id: int
    display_name: str
    jira_account_id: str  # Atlassian account ID the issues must be assigned to
    github: GitHubAccount
    claude: ClaudeAccount
    mode: str
    base_branches: dict[str, str]
    slack: SlackAccount | None = None
    settings: Settings = Settings()
    spare_claudes: tuple[ClaudeAccount, ...] = ()  # the accounts a run may switch to at `claude`'s usage limit
    email: str = ""  # where the developer is emailed about this project (User.email_for)
    chat: ChatAccount | None = None  # used for messages to the developer when they have no Slack

    def with_claude(self, config_key: str) -> "Actor":
        """This actor working with that one of its Claude accounts, the others as its spares."""
        accounts = (self.claude, *self.spare_claudes)
        chosen = next((a for a in accounts if a.config_key == config_key), self.claude)
        return replace(self, claude=chosen, spare_claudes=tuple(a for a in accounts if a is not chosen))


@dataclass
class User:
    id: int
    display_name: str
    email: str
    paused: bool = False
    jira_accounts: tuple[JiraAccount, ...] = ()
    github_accounts: tuple[GitHubAccount, ...] = ()
    claude_accounts: tuple[ClaudeAccount, ...] = ()
    subscriptions: dict[int, Subscription] = field(default_factory=dict)  # project id -> subscription
    slacks: tuple[SlackAccount, ...] = ()
    limits: Limits = Limits()
    chat: ChatAccount | None = None

    def jira(self, jira_account_id: int | None) -> JiraAccount | None:
        return next((a for a in self.jira_accounts if a.id == jira_account_id), None)

    def github(self, github_account_id: int | None) -> GitHubAccount | None:
        return next((a for a in self.github_accounts if a.id == github_account_id), None)

    def claude(self, claude_account_id: int | None) -> ClaudeAccount | None:
        return next((a for a in self.claude_accounts if a.id == claude_account_id), None)

    def slack_of(self, sub: Subscription | None) -> SlackAccount | None:
        """The chat account of a project: the one chosen for it, else the first."""
        chosen = next((a for a in self.slacks if sub and a.id == sub.slack_account_id), None)
        return chosen or next(iter(self.slacks), None)

    def slack_in(self, project_id: int) -> SlackAccount | None:
        return self.slack_of(self.subscriptions.get(project_id))

    @property
    def has_accounts(self) -> bool:
        """One of each kind that a project needs."""
        return bool(self.jira_accounts and self.github_accounts and self.claude_accounts)

    @property
    def sites(self) -> dict[str, Site]:
        """Every Jira site any of the developer's Jira accounts can reach, by cloud ID."""
        return {s.cloud_id: s for a in self.jira_accounts for s in a.sites}

    def actor(self, project_id: int) -> Actor | None:
        """The run identity for a project: None unless it has a GitHub and a Claude account."""
        sub = self.subscriptions.get(project_id)
        jira = self.jira(sub.jira_account_id) if sub else None
        github = self.github(sub.github_account_id) if sub else None
        claude = self.claude(sub.claude_account_id) if sub else None
        if not (jira and github and claude):
            return None
        spares = tuple(a for a in self.claude_accounts if a.id != claude.id and a.is_claude) \
            if sub.settings.switch_claude and claude.is_claude else ()  # a conversation can't move to another AI
        return Actor(self.id, self.display_name, jira.account_id, github, claude, sub.mode, sub.base_branches, self.slack_of(sub),
                     sub.settings, spares, self.email_for(sub)[0], self.chat)

    def lost_account(self, project_id: int) -> str:
        """The account of the project's subscription whose platform kept refusing it, in words; "" when none."""
        sub = self.subscriptions.get(project_id)
        if not sub:
            return ""
        jira, github, claude = self.jira(sub.jira_account_id), self.github(sub.github_account_id), self.claude(sub.claude_account_id)
        found = ((jira, lambda a: f"the Jira access of {a.display_name}"), (github, lambda a: f"the {a.where} token {a.label}"),
                 (claude, lambda a: f"the {a.where} token {a.label}"))
        return next((name(account) for account, name in found if account and account.lost), "")

    def email_for(self, sub: Subscription) -> tuple[str, str]:
        """(address, where it is from) the developer is emailed at about a project: the one they typed
        for it, else the email of its Jira account, its GitHub account (not GitHub's noreply address),
        or their first issue tracker account. ("", "") when none is known."""
        jira, github = self.jira(sub.jira_account_id), self.github(sub.github_account_id)
        code = f"of your {github.where} account" if github else ""
        found = ((sub.settings.notify_address, "you chose"), (jira.email if jira else "", "of your Jira account"),
                 (github.git_email if github and NOREPLY not in github.git_email else "", code),
                 (self.email, "of your first issue tracker account"))
        return next(((a, why) for a, why in found if a), ("", ""))

    @property
    def ready_projects(self) -> list[int]:
        return [p for p in self.subscriptions if self.actor(p)]
