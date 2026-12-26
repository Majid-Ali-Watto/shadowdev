"""Where data/ and worktrees/ are, and the first start: the key, and what an older ShadowDev's .env is carried over as."""
import stat
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cryptography.fernet import Fernet

from shadowdev.config import places
from shadowdev.repositories.database import Database
from shadowdev.repositories.server_settings import ServerSettingsRepository
from shadowdev.repositories.users import UserRepository
from shadowdev.startup import import_env, key_file, load_config, replace_key
from tests.helpers import add_developer


class PlacesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def test_a_checkout_keeps_them_beside_the_code(self):
        (self.root / "pyproject.toml").write_text("")
        self.assertEqual(places(self.root, {"XDG_CONFIG_HOME": "/x"}), (self.root / ".env", self.root))

    def test_an_installed_copy_keeps_them_in_the_users_folders(self):
        env = {"XDG_CONFIG_HOME": "/cfg", "XDG_DATA_HOME": "/share"}
        self.assertEqual(places(self.root, env), (Path("/cfg/shadowdev/.env"), Path("/share/shadowdev")))
        home = Path.home()
        for unset in ({}, {"XDG_CONFIG_HOME": "", "XDG_DATA_HOME": "relative/dir"}):  # relative: ignored, as XDG says
            self.assertEqual(places(self.root, unset), (home / ".config/shadowdev/.env", home / ".local/share/shadowdev"))


class FirstStartTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.data, self.env = self.state / "data", self.state / ".env"

    def load(self, **env):
        return load_config(self.state, self.env, env)

    def test_it_makes_a_key_only_its_owner_can_read(self):
        cfg = self.load()
        self.assertEqual((cfg.host, cfg.port, cfg.local_url), ("127.0.0.1", 8080, "http://localhost:8080"))
        self.assertEqual((cfg.data_dir, cfg.worktree_root), (self.data, self.state / "worktrees"))
        Fernet(cfg.secret_key)
        self.assertEqual(stat.S_IMODE(key_file(self.data).stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.data.stat().st_mode), 0o700)
        self.assertEqual(self.load().secret_key, cfg.secret_key)  # and keeps it
        self.assertNotIn(cfg.secret_key, repr(cfg))

    def test_started_twice_at_once_there_is_one_key(self):
        with ThreadPoolExecutor(8) as pool:
            keys = {cfg.secret_key for cfg in pool.map(lambda _: self.load(), range(8))}
        self.assertEqual(keys, {key_file(self.data).read_text().strip()})

    def test_the_env_of_an_older_one_is_carried_over_once_and_left_as_it_is(self):
        key = Fernet.generate_key().decode()
        add_developer(UserRepository(Database(self.data / "shadowdev.db", key)), "acc-1")
        text = (f"# comment\nSHADOWDEV_SECRET_KEY={key}\nJIRA_SITES=https://acme.atlassian.net\nATLASSIAN_CLIENT_SECRET=old\n"
                "PUBLIC_URL=http://localhost:8080\nSMTP_HOST='smtp.acme.com'\nSMTP_FROM=me@acme.com\nMETRICS_TOKEN=\nPORT=9090\n"
                "OAUTH_APPS=github.com=a:b,teams.microsoft.com=id:s3cret:acme.com\n")
        self.env.write_text(text)
        with self.assertLogs("shadowdev", "INFO") as logs:
            cfg = self.load()
        self.assertEqual((cfg.secret_key, cfg.port, cfg.local_url, cfg.smtp.host, cfg.teams_app),
                         (key, 9090, "http://localhost:9090", "smtp.acme.com", ("id", "s3cret", "acme.com")))
        for secret in (key, "s3cret", "old"):
            self.assertNotIn(secret, "".join(logs.output))
        self.assertEqual(self.env.read_text(), text)
        self.assertEqual(UserRepository(Database(self.data / "shadowdev.db", cfg.secret_key)).all()[0].github_accounts[0].token, "gh")
        self.env.write_text(text.replace("9090", "9091"))
        self.assertEqual(self.load().port, 9090)  # never read again
        self.assertEqual(self.load(PORT="7000", HOST="0.0.0.0").port, 7000)  # noqa: S104 (as Docker's image sets it)

    def test_a_database_without_its_key_is_refused_not_given_a_new_one(self):
        Database(self.data / "shadowdev.db", Fernet.generate_key().decode())
        with self.assertRaisesRegex(SystemExit, "secret.key is missing"):
            self.load()
        self.env.write_text("PORT=9090\n")
        with self.assertRaisesRegex(SystemExit, "no SHADOWDEV_SECRET_KEY"):
            self.load()
        self.assertFalse(key_file(self.data).exists())

    def test_import_env_later_never_changes_the_key(self):
        cfg = self.load()
        self.env.write_text("SMTP_HOST=smtp.acme.com\nSMTP_FROM=me@acme.com\n")
        self.assertEqual(import_env(self.env, self.data), ["SMTP_FROM", "SMTP_HOST"])
        self.assertEqual(self.load().smtp.sender, "me@acme.com")
        self.env.write_text(f"SHADOWDEV_SECRET_KEY={Fernet.generate_key().decode()}\n")
        with self.assertRaisesRegex(SystemExit, "another key"):
            import_env(self.env, self.data)
        self.assertEqual(self.load().secret_key, cfg.secret_key)

    def test_a_setting_that_cannot_be_used_imports_nothing(self):
        self.env.write_text(f"SHADOWDEV_SECRET_KEY={Fernet.generate_key().decode()}\nPORT=x\n")
        with self.assertRaisesRegex(SystemExit, "PORT must be"):
            self.load()
        self.assertFalse(key_file(self.data).exists())

    def test_a_new_key(self):
        cfg = self.load()
        users = UserRepository(Database(self.data / "shadowdev.db", cfg.secret_key))
        uid = add_developer(users, "acc-1")
        ServerSettingsRepository(users.db).save({"METRICS_TOKEN": "m" * 40})
        self.assertEqual(replace_key(cfg), 4)  # the Jira, GitHub and Claude tokens, and the setting
        again = self.load()
        self.assertNotIn(cfg.secret_key, again.secret_key)
        self.assertEqual(again.metrics_token, "m" * 40)
        self.assertEqual(UserRepository(Database(self.data / "shadowdev.db", again.secret_key)).get(uid).github_accounts[0].token, "gh")


if __name__ == "__main__":
    unittest.main()
