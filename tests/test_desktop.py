"""Notifications on this computer's desktop (clients/desktop.py) as runs end."""
import dataclasses
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shadowdev.clients import desktop
from shadowdev.models.limits import Limits
from tests.server_base import QueueEnv


class NotifySendTest(unittest.TestCase):
    def setUp(self):
        self.bin = Path(tempfile.mkdtemp())
        script = self.bin / "notify-send"
        script.write_text(f'#!/bin/sh\nfor a in "$@"; do echo "$a"; done > {self.bin}/args\nenv > {self.bin}/env\n')
        script.chmod(script.stat().st_mode | stat.S_IEXEC)

    def test_text_is_no_option_and_no_markup_and_secrets_are_not_passed_on(self):
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "XDG_RUNTIME_DIR": "/run/user/1", "SHADOWDEV_SECRET_KEY": "k"}
        with mock.patch.dict(os.environ, env):
            self.assertTrue(desktop.available())
            desktop.notify("--expire-time=0", "<b>a</b> & \"b\"")
        self.assertEqual((self.bin / "args").read_text().splitlines(),
                         ["--app-name=ShadowDev", "--", "--expire-time=0", '&lt;b&gt;a&lt;/b&gt; &amp; "b"'])
        self.assertNotIn("SHADOWDEV_SECRET_KEY", (self.bin / "env").read_text())

    def test_without_a_desktop_there_is_none_and_nothing_fails(self):
        with mock.patch.dict(os.environ, {"PATH": str(self.bin)}):
            for name in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
                os.environ.pop(name, None)
            self.assertFalse(desktop.available())
        with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}):
            self.assertFalse(desktop.available())
            desktop.notify("a", "b")


class RunsTellTest(QueueEnv):
    def told(self, *outcomes, work=None):
        """What is shown on the desktop as runs with these outcomes end."""
        shown, left = [], list(outcomes)

        def fake_process(*args, **kw):
            outcome = left.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        pool = self.pool(fake_process, workers=1, start=False)
        pool.desktop = lambda title, text: shown.append((title, text))
        pool.start()
        for n in range(1, len(outcomes) + 1):
            self.assertIsNone(pool.submit(self.market, [f"MAR-{n}"], self.me, work=fake_process if work else None))
            self.wait_for(lambda: pool.load() == (0, 0))
        return shown

    def setUp(self):
        super().setUp()
        self.me = self.developer()

    def test_a_run_that_is_done_failed_or_asks_is_shown_and_others_are_not(self):
        shown = self.told(("done", "PR\nopened"), RuntimeError("tests fail"), ("question", "1 question for you"),
                          ("skipped", "not yours"), ("waiting", "asked the reporter"))
        self.assertEqual(shown, [("MAR-1 is done", "marketplace: PR opened"), ("MAR-2 failed", "marketplace: tests fail"),
                                 ("MAR-3 asks you a question", "marketplace: 1 question for you")])

    def test_work_on_a_pr_is_shown_only_when_it_failed(self):
        self.assertEqual([title for title, _ in self.told(("done", "ok"), ("failed", "no"), work=True)], ["MAR-2 failed"])

    def test_nothing_is_shown_once_switched_off(self):
        self.users.set_limits(self.me, dataclasses.replace(Limits(), desktop_notifications=False))
        self.assertEqual(self.told(("done", "ok"), ("failed", "no")), [])


if __name__ == "__main__":
    unittest.main()
