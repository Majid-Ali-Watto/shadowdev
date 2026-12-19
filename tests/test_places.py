"""Where .env, data/ and worktrees/ are: beside a checkout's code, or in the user's folders for the installed .deb."""
import stat
import tempfile
import unittest
from pathlib import Path

from shadowdev.config import create_env_file, places, read_settings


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


class CreateEnvFileTest(unittest.TestCase):
    def test_writes_the_template_with_a_new_key_readable_only_by_its_owner(self):
        tmp = Path(tempfile.mkdtemp())
        template = tmp / ".env.example"
        template.write_text("# the key\nSHADOWDEV_SECRET_KEY=\nPUBLIC_URL=http://localhost:8080\n")
        env = tmp / "config" / "shadowdev" / ".env"
        self.assertTrue(create_env_file(env, template))
        settings = read_settings(env)
        self.assertEqual(len(settings["SHADOWDEV_SECRET_KEY"]), 44)  # a Fernet key
        self.assertEqual(settings["PUBLIC_URL"], "http://localhost:8080")
        self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(env.parent.stat().st_mode) & 0o077, 0)

    def test_never_overwrites_one_that_is_there(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / ".env.example").write_text("SHADOWDEV_SECRET_KEY=\n")
        env = tmp / ".env"
        env.write_text("SHADOWDEV_SECRET_KEY=mine\n")
        self.assertFalse(create_env_file(env, tmp / ".env.example"))
        self.assertEqual(env.read_text(), "SHADOWDEV_SECRET_KEY=mine\n")


if __name__ == "__main__":
    unittest.main()
