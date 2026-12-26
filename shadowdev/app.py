"""Wires the layers together: repositories over one database, and the services using them."""
import threading
from dataclasses import dataclass, field

from .automation import limits, verify
from .clients.oauth import teams_app
from .clients.rest import HTTPError
from .clients.teams import GRANTS
from .config import Config
from .models import ai, forge, messenger, tracker
from .models.tokens import Tokens
from .repositories.baselines import BaselineRepository
from .repositories.command_log import CommandLog
from .repositories.database import Database
from .repositories.held import HeldRepository
from .repositories.mcp_tokens import McpTokenRepository
from .repositories.projects import ProjectRepository
from .repositories.reviews import ReviewRepository
from .repositories.runs import RunRepository
from .repositories.server_settings import ServerSettingsRepository
from .repositories.sessions import SessionRepository
from .repositories.spend import SpendRepository
from .repositories.users import UserRepository
from .services.account_checks import AccountChecker, AccountGuard
from .services.accounts import AccountService
from .services.mcp import McpService
from .services.notifications import NotificationTests
from .services.outbox import Outbox
from .services.overview import OverviewService
from .services.people import PeopleService
from .services.poller import Poller
from .services.projects import ProjectService
from .services.releases import ReleaseMover
from .services.reviews import ReviewWatcher
from .services.run_queue import RunQueue
from .services.runs import RunService
from .services.server_settings import ServerSettingsService
from .services.slack_commands import SlackCommands
from .services.webhook import WebhookService


@dataclass
class App:
    cfg: Config
    users: UserRepository
    projects: ProjectRepository
    sessions: SessionRepository
    runs: RunRepository
    queue: RunQueue
    accounts: AccountService
    project_service: ProjectService
    run_service: RunService
    webhooks: WebhookService
    people: PeopleService
    server_settings: ServerSettingsService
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


def use_hosts(cfg: Config) -> None:
    """Tell the models which hosts there are beside the public ones: before anything reads a repo or an account, and
    again when the Server tab changes them."""
    forge.use(cfg.git_hosts)
    ai.use(cfg.ai_endpoints)
    messenger.use(list(cfg.chat_hosts))


def database(cfg: Config) -> Database:
    use_hosts(cfg)
    db = Database(cfg.data_dir / "shadowdev.db", cfg.secret_key)
    tracker.use([site for cloud_id in UserRepository(db).tracker_sites() if (site := tracker.of(cloud_id))])
    return db


def build_app(cfg: Config, queue: RunQueue | None = None) -> App:
    """`queue` defaults to the real one; tests pass a stand-in."""
    db = database(cfg)
    users, projects, sessions, runs = UserRepository(db), ProjectRepository(db), SessionRepository(db), RunRepository(db)

    def refresh(token: str) -> Tokens:
        app = teams_app(cfg)
        if not app:
            raise HTTPError("there is no app for Teams (Server tab)", 400)
        return app.refresh(token)
    GRANTS.use(refresh, users.renew_slack)
    reviews, held, command_log = ReviewRepository(db), HeldRepository(db), CommandLog(db)
    verify.BASELINES.use(BaselineRepository(db))  # baselines measured before a restart are not measured again
    limits.SPEND.use(SpendRepository(db))  # the daily caps on Claude accounts
    AccountGuard(cfg, users).install()  # tokens that keep being refused are not sent again
    queue = queue or RunQueue(cfg, users, projects, runs, reviews, held=held)
    accounts = AccountService(cfg, users, queue)
    run_service = RunService(users, projects, queue, runs)
    return App(
        cfg=cfg, users=users, projects=projects, sessions=sessions, runs=runs, queue=queue,
        accounts=accounts,
        project_service=ProjectService(users, projects, queue),
        run_service=run_service, commands=SlackCommands(cfg, users, projects, reviews, runs, run_service, command_log),
        command_log=command_log,
        webhooks=WebhookService(cfg, users, projects, runs, queue),
        people=PeopleService(users, accounts, queue),
        server_settings=ServerSettingsService(cfg, ServerSettingsRepository(db), users, use_hosts),
        account_checks=AccountChecker(cfg, users),
        poller=Poller(users, projects, queue), releases=ReleaseMover(cfg, users, projects),
        reviews=reviews, watcher=ReviewWatcher(cfg, users, projects, reviews, queue, held),
        notification_tests=NotificationTests(cfg, users, projects),
        outbox=Outbox(users, projects, runs, reviews, held),
        overview=OverviewService(cfg, runs, reviews, held, projects),
        mcp=McpService(users, runs, McpTokenRepository(db)),
    )
