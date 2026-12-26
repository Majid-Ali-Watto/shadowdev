"""Wires the layers together: repositories over one database, and the services using them."""
import threading
from dataclasses import dataclass, field

from .automation import limits, verify
from .clients.atlassian import AtlassianOAuth
from .clients.oauth import OAuthApp
from .clients.teams import GRANTS
from .config import ANY_SITE, LEGACY_PROJECTS_DIR, Config
from .models import ai, forge, messenger, tracker
from .repositories.baselines import BaselineRepository
from .repositories.command_log import CommandLog
from .repositories.database import Database
from .repositories.held import HeldRepository
from .repositories.mcp_tokens import McpTokenRepository
from .repositories.projects import ProjectRepository
from .repositories.reviews import ReviewRepository
from .repositories.runs import RunRepository
from .repositories.sessions import SessionRepository
from .repositories.spend import SpendRepository
from .repositories.users import UserRepository
from .services.account_checks import AccountChecker, AccountGuard
from .services.accounts import AccountService
from .services.mcp import McpService
from .services.notifications import NotificationTests
from .services.outbox import Outbox
from .services.overview import OverviewService
from .services.poller import Poller
from .services.privacy import PrivacyReporter
from .services.projects import ProjectService
from .services.releases import ReleaseMover
from .services.reviews import ReviewWatcher
from .services.run_queue import RunQueue
from .services.runs import RunService
from .services.slack_commands import SlackCommands
from .services.webhook import WebhookService


@dataclass
class App:
    cfg: Config
    oauth: AtlassianOAuth
    users: UserRepository
    projects: ProjectRepository
    sessions: SessionRepository
    runs: RunRepository
    queue: RunQueue
    accounts: AccountService
    project_service: ProjectService
    run_service: RunService
    webhooks: WebhookService
    privacy: PrivacyReporter
    account_checks: AccountChecker
    poller: Poller
    releases: ReleaseMover
    reviews: ReviewRepository
    watcher: ReviewWatcher
    commands: SlackCommands
    command_log: CommandLog
    notification_tests: NotificationTests
    outbox: Outbox
    overview: OverviewService
    mcp: McpService
    stopping: threading.Event = field(default_factory=threading.Event)  # set when the server stops: streams end


def database(cfg: Config) -> Database:
    forge.use(cfg.git_hosts)  # before anything reads a repo or an account
    ai.use(cfg.ai_endpoints)
    messenger.use(list(cfg.chat_hosts))
    tracker.use(list(cfg.trackers))
    # A v1 database had one Jira site (JIRA_BASE_URL, now the first of JIRA_SITES) and project files.
    legacy_site = cfg.jira_sites[0] if cfg.jira_sites not in ((), (ANY_SITE,)) else None
    return Database(cfg.data_dir / "shadowdev.db", cfg.secret_key, LEGACY_PROJECTS_DIR, legacy_site)


def build_app(cfg: Config, oauth: AtlassianOAuth | None = None, queue: RunQueue | None = None) -> App:
    """`oauth` and `queue` default to the real ones; tests pass stand-ins."""
    db = database(cfg)
    users, projects, sessions, runs = UserRepository(db), ProjectRepository(db), SessionRepository(db), RunRepository(db)
    apps = {host: OAuthApp("teams" if host == messenger.TEAMS else tracker.kind_of(host), host, client_id, secret,
                           cfg.oauth_redirect_uri, tenant) for host, (client_id, secret, tenant) in cfg.oauth_apps.items()}
    oauth = oauth or AtlassianOAuth(cfg.atlassian_client_id, cfg.atlassian_client_secret, cfg.oauth_redirect_uri, apps)
    GRANTS.use(apps[messenger.TEAMS].refresh if messenger.TEAMS in apps else None, users.renew_slack)
    reviews, held, command_log = ReviewRepository(db), HeldRepository(db), CommandLog(db)
    verify.BASELINES.use(BaselineRepository(db))  # baselines measured before a restart are not measured again
    limits.SPEND.use(SpendRepository(db))  # the daily caps on Claude accounts
    AccountGuard(cfg, users).install()  # tokens that keep being refused are not sent again
    queue = queue or RunQueue(cfg, users, projects, runs, oauth, reviews, held=held)
    accounts = AccountService(cfg, users, oauth, queue)
    run_service = RunService(users, projects, oauth, queue, runs)
    return App(
        cfg=cfg, oauth=oauth, users=users, projects=projects, sessions=sessions, runs=runs, queue=queue,
        accounts=accounts,
        project_service=ProjectService(users, projects, oauth, queue),
        run_service=run_service, commands=SlackCommands(cfg, users, projects, oauth, reviews, runs, run_service, command_log),
        command_log=command_log,
        webhooks=WebhookService(cfg, users, projects, runs, queue),
        privacy=PrivacyReporter(users, oauth, accounts), account_checks=AccountChecker(cfg, users),
        poller=Poller(users, projects, oauth, queue), releases=ReleaseMover(cfg, users, projects, oauth),
        reviews=reviews, watcher=ReviewWatcher(cfg, users, projects, reviews, queue, held),
        notification_tests=NotificationTests(cfg, users, projects),
        outbox=Outbox(users, projects, runs, reviews, held, oauth),
        overview=OverviewService(cfg, runs, reviews, held, projects),
        mcp=McpService(users, runs, McpTokenRepository(db)),
    )
