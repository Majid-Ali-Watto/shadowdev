"""The daily cap on what a Claude account spends (automation/limits.Spend): counted per request, kept in the
database apart from the runs, and holding new runs until midnight."""
import json
import os
import stat
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from cryptography.fernet import Fernet

from shadowdev.app import build_app
from shadowdev.automation import agent, limits, runlog
from shadowdev.automation.agent import ClaudeSession, claude_config_dir
from shadowdev.automation.cancel import Cancelled, CancelToken
from shadowdev.automation.sandbox import BUS_ENV
from shadowdev.repositories.database import VERSION, Database
from shadowdev.services.errors import UserError
from shadowdev.views.accounts import accounts_panel
from shadowdev.views.overview import overview_panel
from tests.helpers import add_developer, add_project, join, make_cfg


class SpendTest(unittest.TestCase):
    def setUp(self):
        limits.USAGE.clear()
        self.addCleanup(limits.USAGE.clear)
        self.addCleanup(limits.SPEND.use, None)
        poll = mock.patch.object(limits, "POLL", 0.02)
        poll.start()
        self.addCleanup(poll.stop)
        self.cfg = make_cfg(Path(tempfile.mkdtemp()))
        self.app = build_app(self.cfg, mock.Mock())
        self.uid = add_developer(self.app.users, "acc-majid")
        self.app.users.save_claude(self.uid, "personal", "sk-ant-oat01-y", "key-personal")
        self.office, self.personal = (str(claude_config_dir(self.cfg, a)) for a in self.user.claude_accounts)
        self.now = time.time()

    @property
    def user(self):
        return self.app.users.get(self.uid)

    def cap(self, dollars, account=0):
        self.app.accounts.set_claude_cap(self.user, str(self.user.claude_accounts[account].id), dollars)

    def test_an_account_past_its_cap_is_held_until_midnight_and_others_are_not(self):
        limits.SPEND.add(self.office, 6, self.now)
        limits.SPEND.add(self.office, 4.5, self.now)
        self.assertIsNone(limits.held(self.office, self.now))  # no cap: only counted
        self.cap("20")
        self.assertIsNone(limits.held(self.office, self.now))
        self.cap("10.50")
        until, why = limits.held(self.office, self.now)
        self.assertEqual(why, "$10.50 of its $10.50 daily cap is spent on this account")
        self.assertEqual(time.localtime(until)[3:6], (0, 0, 0))
        self.assertTrue(0 < until - self.now <= 25 * 3600)
        self.assertIsNone(limits.held(self.office, until + 1))  # a new day
        self.assertIsNone(limits.held(self.personal, self.now))
        for nothing in (None, 0, -1, "5", float("nan")):  # what is no cost is not counted
            limits.SPEND.add(self.personal, nothing, self.now)
        self.assertEqual(limits.SPEND.today(self.personal, self.now), (0, 0))
        self.cap("")
        self.assertIsNone(limits.held(self.office, self.now))

    def test_a_run_starts_on_a_spare_account_or_waits_and_says_why(self):
        self.cap("1")
        limits.SPEND.add(self.office, 2, self.now)
        self.assertEqual(limits.admit([self.office, self.personal], CancelToken(), "MAR-1")[0], self.personal)
        said, token = [], CancelToken()

        def tell(message):
            said.append(message)
            if len(said) == 1:
                self.cap("5")  # raised while it waits: it starts

        with limits.telling(tell):
            self.assertEqual(limits.admit([self.office], token, "MAR-1")[0], self.office)
        self.assertRegex(said[0], r"not started yet: \$2.00 of its \$1.00 daily cap is spent.*resets at 00:00 on")
        self.cap("1")
        token.cancel()
        with self.assertRaises(Cancelled):
            limits.admit([self.office], token, "MAR-1")

    def test_what_a_request_cost_is_counted_even_when_it_failed(self):
        bin_dir = Path(tempfile.mkdtemp())
        script = bin_dir / "claude"
        answer = json.dumps({"type": "result", "is_error": True, "result": "no", "total_cost_usd": 0.25})
        script.write_text(f"#!/bin/sh\ncat > /dev/null\necho '{answer}'\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "CLAUDE_CONFIG_DIR": self.office}
        with mock.patch.object(agent, "in_sandbox", lambda argv, cfg, workspace, config_dir: argv), self.assertRaises(RuntimeError):
            ClaudeSession(Path(tempfile.mkdtemp()), env, self.cfg).ask("p", "Read", {})
        self.assertEqual(limits.SPEND.today(self.office, self.now)[0], 0.25)

    def test_the_cap_survives_a_restart_and_deleted_runs(self):
        market = add_project(self.app.projects, self.uid, "marketplace", ["MAR"])
        join(self.app.users, self.uid, market, "acc-majid")
        run = self.app.runs.add("MAR-1", self.uid, market.id, market.name)
        self.app.runs.update(run, "done")
        self.cap("1")
        limits.SPEND.add(self.office, 2, self.now)
        self.app.runs.delete_finished(self.uid, [run])
        build_app(self.cfg, mock.Mock())
        self.assertIsNotNone(limits.held(self.office, self.now))

    def test_only_ones_own_account_gets_a_cap_and_only_an_amount(self):
        sara = self.app.users.get(add_developer(self.app.users, "acc-sara"))
        with self.assertRaisesRegex(UserError, "not connected"):
            self.app.accounts.set_claude_cap(sara, str(self.user.claude_accounts[0].id), "5")
        for bad in ("-1", "1e3", "nan", "5.001", "²", "123456"):
            with self.assertRaisesRegex(UserError, "must be US dollars"):
                self.cap(bad)
        self.assertEqual(self.user.claude_accounts[0].daily_cap, 0)

    def test_the_pages_show_what_is_spent(self):
        self.cap("10")
        limits.SPEND.add(self.office, 12.5, self.now)
        page = accounts_panel(self.user, "", self.app.accounts.claude_usage(self.user))
        self.assertIn("$12.50 spent today of its $10.00 daily cap", page)
        self.assertIn("at its limit", page)
        self.assertIn('value="10"', page)
        self.assertIn("$12.50 of $10.00", overview_panel(self.user, self.app.overview.of(self.user)))

    def test_a_database_of_schema_28_is_upgraded(self):
        key, path = Fernet.generate_key().decode(), Path(tempfile.mkdtemp()) / "shadowdev.db"
        with closing(Database(path, key).connect()) as conn, conn:
            conn.execute("DROP TABLE claude_spend")
            conn.execute("ALTER TABLE claude_accounts DROP COLUMN daily_cap")
            conn.execute("INSERT INTO users (id, display_name) VALUES (1, 'Old')")
            conn.execute("INSERT INTO claude_accounts (user_id, label, token, config_key) VALUES (1, 'a', 'x', 'k')")
            conn.execute("PRAGMA user_version = 28")
        with closing(Database(path, key).connect()) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], VERSION)
            self.assertEqual(conn.execute("SELECT daily_cap FROM claude_accounts").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM claude_spend").fetchone()[0], 0)


class ConversationCostTest(unittest.TestCase):
    def test_the_cost_of_the_requests_before_is_not_counted_again(self):
        # Claude reports what the whole conversation cost so far.
        bin_dir = Path(tempfile.mkdtemp())
        script = bin_dir / "claude"
        script.write_text(f"""#!/bin/sh
cat > /dev/null
total=$(head -1 {bin_dir}/totals); sed -i 1d {bin_dir}/totals
echo '{{"type": "result", "is_error": false, "session_id": "s", "num_turns": 1, "structured_output": {{}}, "total_cost_usd": '$total'}}'
""")
        script.chmod(0o755)
        (bin_dir / "totals").write_text("0.5\n0.75\n2\n0.25\n")
        cfg = make_cfg(Path(tempfile.mkdtemp()))
        bus = {name: os.environ[name] for name in BUS_ENV if name in os.environ}
        env = {**bus, "PATH": f"{bin_dir}:{os.environ['PATH']}", "CLAUDE_CONFIG_DIR": str(bin_dir)}
        session = ClaudeSession(Path(tempfile.mkdtemp()), env, cfg)
        with runlog.recording() as record:
            for _ in range(3):
                session.ask("p", "Read", {})
            self.assertEqual((record.cost, record.turns), (2, 3))
            ClaudeSession(Path(tempfile.mkdtemp()), env, cfg).ask("p", "Read", {})  # a conversation of its own
            self.assertEqual(record.cost, 2.25)


if __name__ == "__main__":
    unittest.main()
