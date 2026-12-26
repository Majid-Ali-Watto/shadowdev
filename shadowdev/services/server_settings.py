"""The Server tab: the server's own settings, saved in the database and used at once by everything that holds the
config, except the address it listens on."""
from collections.abc import Callable

from ..config import BadSettings, Config
from ..models.server import SETTINGS
from ..models.user import User
from ..repositories.server_settings import ServerSettingsRepository
from ..repositories.users import UserRepository
from .errors import UserError

MAX_CHARS = 2000
AT_START = ("HOST", "PORT")
LOWEST_PORT = 1024  # below, only root may listen


class ServerSettingsService:
    def __init__(self, cfg: Config, stored: ServerSettingsRepository, users: UserRepository, use: Callable[[Config], None]):
        """`use`: tells the models which hosts there are now (app.use_hosts)."""
        self.cfg, self.stored, self.users, self.use = cfg, stored, users, use

    def shown(self) -> dict[str, str]:
        """The settings as the page may show them: a secret only as that it is there."""
        return {name: "saved" if SETTINGS[name].secret else value for name, value in self.stored.all().items() if name in SETTINGS}

    def save(self, user: User, form: dict[str, str]) -> None:
        """`form`: a value for each setting. An empty secret keeps the one saved, unless `clear:<name>` is sent."""
        before = self.stored.all()
        values = {}
        for name, setting in SETTINGS.items():
            value = " ".join(form.get(name, "").split())
            if len(value) > MAX_CHARS:
                raise UserError(f"{setting.label}: that is too long.")
            values[name] = before.get(name, "") if setting.secret and not value and not form.get(f"clear:{name}") else value
        if values["PORT"].isdigit() and int(values["PORT"]) < LOWEST_PORT:
            raise UserError(f"Port: {LOWEST_PORT} or higher.")
        cfg = self.cfg
        kept = dict(secret_key=cfg.secret_key, data_dir=cfg.data_dir, worktree_root=cfg.worktree_root, cache_root=cfg.cache_root)
        try:
            Config.from_settings(values, **kept)  # as the next start reads them
            now = Config.from_settings({**values, "HOST": cfg.host, "PORT": str(cfg.port)}, **kept)
        except BadSettings as e:
            raise UserError(f"Not saved: {e}.") from None
        self._still_needed(user, now)
        self.stored.save(values)
        cfg.update(now)
        self.use(cfg)
        self.users.record(user.id, "Changed the server's settings")

    def _still_needed(self, user: User, now: Config) -> None:
        """A host that an account is on stays: without it, what uses the account would fail."""
        used = {"GIT_HOSTS": {a.host for a in user.github_accounts} & (set(self.cfg.git_hosts) - set(now.git_hosts)),
                "CHAT_HOSTS": {a.host for a in user.slacks} & (set(self.cfg.chat_hosts) - set(now.chat_hosts)),
                "AI_ENDPOINTS": {a.provider for a in user.claude_accounts} & (set(self.cfg.ai_endpoints) - set(now.ai_endpoints))}
        for name, hosts in used.items():
            if hosts:
                raise UserError(f"{SETTINGS[name].label}: an account is on {', '.join(sorted(hosts))}. Remove the account first.")
