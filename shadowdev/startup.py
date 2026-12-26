"""What the server needs before it can start, all of it made by ShadowDev itself: the key that encrypts what is stored
(data/secret.key, readable only by its owner) and the settings of the Server tab (in the database).

A ShadowDev that was set up with a .env file is carried over once, when there is no key file yet: the key and the
settings are read from the .env, which is left as it is and never read again. `import_env` does the same on demand."""
import fcntl
import logging
import os
from pathlib import Path

from cryptography.fernet import Fernet

from .config import ENV_FILE, STATE_DIR, Config
from .models.server import SETTINGS
from .repositories.database import Database
from .repositories.server_settings import ServerSettingsRepository

log = logging.getLogger("shadowdev")

OLD_KEY = "SHADOWDEV_SECRET_KEY"  # what a .env calls the key
OVERRIDES = ("HOST", "PORT")  # an environment variable counts more than the setting: the Docker image sets HOST


def key_file(data_dir: Path) -> Path:
    return data_dir / "secret.key"


def write_key(data_dir: Path, key: str) -> None:
    """Write the key, whole or not at all: without it, nothing stored can be read."""
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = key_file(data_dir)
    new = path.with_name(path.name + ".new")
    new.unlink(missing_ok=True)
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        file.write(key + "\n")
        file.flush()
        os.fsync(file.fileno())
    new.replace(path)


def read_env(path: Path) -> dict[str, str]:
    """The KEY=VALUE lines of a .env file that say something."""
    values = {}
    for line in path.read_text().splitlines():
        key, equals, value = line.strip().partition("=")
        value = value.strip().strip("'\"")
        if equals and value and not key.startswith("#"):
            values[key.strip()] = value
    return values


def import_env(path: Path, data_dir: Path) -> list[str]:
    """Keep the key and the settings of a .env file. The file stays as it is. Returns the names of the settings kept."""
    values = read_env(path)
    key = values.get(OLD_KEY, "")
    if key_file(data_dir).exists():
        current = key_file(data_dir).read_text().strip()
        if key and key != current:
            raise SystemExit(f"{path} has another key than {key_file(data_dir)}. If the accounts were saved with the one of the "
                             f"{path.name}, move {key_file(data_dir)} away and import again.")
        key = current
    elif not key and (data_dir / "shadowdev.db").exists():
        raise SystemExit(f"{path} has no {OLD_KEY}: the database in {data_dir} can't be read without the key it was made with")
    key = key or Fernet.generate_key().decode()
    known = {name: value for name, value in values.items() if name in SETTINGS}
    if known.get("PUBLIC_URL", "").startswith("http://"):
        del known["PUBLIC_URL"]  # this computer's own address: it follows the port
    teams = next((v for host, _, v in (i.strip().partition("=") for i in values.get("OAUTH_APPS", "").split(","))
                  if host == "teams.microsoft.com"), "")
    if teams:
        known["TEAMS_APP"] = teams
    Config.from_settings(known, secret_key=key)  # refuses what can't be used, before anything is written
    ServerSettingsRepository(Database(data_dir / "shadowdev.db", key)).save(known)
    if not key_file(data_dir).exists():  # last: until it is there, a start imports again
        write_key(data_dir, key)
    return sorted(known)


def load_config(state: Path = STATE_DIR, dotenv: Path = ENV_FILE, env: dict[str, str] | os._Environ = os.environ) -> Config:
    """The server's settings. The first start makes the key, or takes it and the settings from the .env there was."""
    data_dir = state / "data"
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (data_dir / "start.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # the server and the tray's commands start together: one key, one creates the database
        if not key_file(data_dir).exists():
            _first_start(data_dir, dotenv)
        key = key_file(data_dir).read_text().strip()
        stored = ServerSettingsRepository(Database(data_dir / "shadowdev.db", key)).all()
    return Config.from_settings({**stored, **{name: env[name] for name in OVERRIDES if env.get(name)}}, secret_key=key,
                                data_dir=data_dir, worktree_root=state / "worktrees")


def _first_start(data_dir: Path, dotenv: Path) -> None:
    if dotenv.is_file():
        kept = import_env(dotenv, data_dir)
        log.info("%s was imported (%s): change them on the Server tab from now on", dotenv, ", ".join(kept) or "only its key")
    elif (data_dir / "shadowdev.db").exists():
        raise SystemExit(f"{key_file(data_dir)} is missing: put it back, or import the .env it was in "
                         "(python -m shadowdev import-env FILE)")
    else:
        write_key(data_dir, Fernet.generate_key().decode())


def replace_key(cfg: Config) -> int:
    """Encrypt everything stored with a new key. Each step can be repeated after a crash: the file holds both keys until
    the database needs only the new one."""
    old = key_file(cfg.data_dir).read_text().strip()
    new = f"{Fernet.generate_key().decode()},{old}"
    write_key(cfg.data_dir, new)
    count = Database(cfg.data_dir / "shadowdev.db", new).rotate()
    write_key(cfg.data_dir, new.partition(",")[0])
    return count
