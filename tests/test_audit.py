"""The audit export: every developer's kept runs, who ran what with which accounts and what it cost."""
import csv
import io
import json
import subprocess
import sys

from shadowdev import audit
from tests.helpers import add_developer
from tests.server_base import Env


class AuditTest(Env):
    def setUp(self):
        super().setUp()
        me, sara = self.developer(), add_developer(self.users, "acc-sara")
        self.run = self.runs.add("MAR-1", me, self.market.id, self.market.name, "a private note")
        self.runs.set_accounts(self.run, "GitHub acc-majid; Claude office")
        self.runs.set_model(self.run, "sonnet (high)")
        self.runs.update(self.run, "done", "opened https://github.com/acme/fe/pull/1")
        self.runs.set_record(self.run, 61.26, 0.12345, 7, "the log, never exported")
        other = self.runs.add("MAR-2", sara, self.market.id, self.market.name)
        self.runs.update(other, "failed", "=HYPERLINK(\"http://evil.example\")\nsecond line")

    def test_it_lists_every_developers_runs_with_their_accounts_and_cost(self):
        found = audit.entries(self.runs)
        self.assertEqual([e["issues"] for e in found], ["MAR-1", "MAR-2"])  # oldest first
        first = found[0]
        self.assertEqual((first["project"], first["status"], first["model"], first["accounts"], first["seconds"],
                          first["cost_dollars"], first["claude_turns"]),
                         ("marketplace", "done", "sonnet (high)", "GitHub acc-majid; Claude office", 61.3, 0.1235, 7))
        self.assertEqual(first["message"], "opened https://github.com/acme/fe/pull/1")
        self.assertNotIn("private note", json.dumps(found))  # neither a run's note nor its log
        self.assertNotIn("never exported", json.dumps(found))
        self.assertEqual(audit.entries(self.runs, audit.since_of("2999-01-01")), [])

    def test_csv_and_json_hold_the_same_entries_and_a_cell_is_never_a_formula(self):
        found = audit.entries(self.runs)
        out = io.StringIO()
        audit.write(found, "csv", out)
        rows = list(csv.DictReader(io.StringIO(out.getvalue())))
        self.assertEqual(list(rows[0]), list(audit.COLUMNS))
        self.assertEqual(rows[1]["message"], "'=HYPERLINK(\"http://evil.example\") second line")  # one line, made plain
        out = io.StringIO()
        audit.write(found, "json", out)
        self.assertEqual(json.loads(out.getvalue()), found)

    def test_since_is_a_day(self):
        self.assertEqual(audit.since_of(""), 0.0)
        self.assertGreater(audit.since_of("2026-01-31"), 0)
        with self.assertRaises(ValueError):
            audit.since_of("yesterday")

    def test_the_command_refuses_a_bad_day_before_it_reads_the_settings(self):
        done = subprocess.run([sys.executable, "-m", "shadowdev", "audit", "--since", "yesterday"], capture_output=True,
                              text=True, env={"PATH": "/usr/bin:/bin"}, timeout=60, check=False)
        self.assertEqual(done.returncode, 2)
        self.assertIn("must be a day like 2026-01-31", done.stderr)
