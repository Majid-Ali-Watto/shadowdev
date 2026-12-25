"""What runs cut off by a crash or a power loss left is deleted when the server starts, and only by the one
server of those folders."""
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shadowdev import server
from shadowdev.app import build_app
from shadowdev.automation import workspace
from tests.helpers import add_developer, add_project, join, make_cfg


class SweepTest(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg(Path(tempfile.mkdtemp()))
        self.root = self.cfg.worktree_root

    def leave(self, *names):
        for name in names:
            (self.root / name / "app").mkdir(parents=True)
            (self.root / name / "app" / "code.py").write_text("secret = 1\n")

    def left(self):
        return sorted(p.name for p in self.root.iterdir())

    def transcript(self, folder, cwd):
        path = self.cfg.data_dir / "claude" / "key-1" / "projects" / folder / "s.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"cwd": str(cwd)}) + "\n")
        return path

    def test_what_cut_off_runs_left_is_deleted_and_nothing_else(self):
        self.assertEqual(workspace.sweep(self.cfg), 0)  # no folder yet
        self.leave("1-MAR-1", "1-MAR-1.shadowdev", "1-MAR-1.git", "12-fix-fe-7", "3-MAR-10",
                   "1-MAR-0", "1-MAR-0.git", "notes")  # a dry run's change, kept to be looked at; and no run's folder
        outside = Path(tempfile.mkdtemp())
        (outside / "mine.txt").write_text("x")
        (self.root / "1-MAR-2").symlink_to(outside)
        locked = self.root / "1-MAR-1" / "locked"
        locked.mkdir()
        locked.chmod(0)  # as a test command may leave it
        gone, kept = self.transcript("a", self.root / "1-MAR-1"), self.transcript("b", self.root / "1-MAR-0")
        self.assertEqual(workspace.sweep(self.cfg), 5)
        self.assertEqual(self.left(), ["1-MAR-0", "1-MAR-0.git", "1-MAR-2", "notes"])
        self.assertTrue((outside / "mine.txt").exists())  # a link is never followed
        self.assertEqual((gone.exists(), kept.exists()), (False, True))

    def test_a_second_server_touches_nothing_of_the_first(self):
        first = socket.create_server(("127.0.0.1", 0))  # the first server, on the same address
        self.addCleanup(first.close)
        cfg = make_cfg(self.root.parent, port=first.getsockname()[1])
        app = build_app(cfg, mock.Mock())
        me = add_developer(app.users, "acc-majid")
        market = add_project(app.projects, me, "marketplace", ["MAR"])
        join(app.users, me, market, "acc-majid")
        run = app.runs.add("MAR-1", me, market.id, market.name)
        app.runs.update(run, "running")
        self.leave("1-MAR-1")
        with mock.patch.object(server, "build_app", lambda cfg: app), self.assertRaises(OSError):
            server.serve(cfg)
        self.assertEqual(self.left(), ["1-MAR-1"])  # the live run's code
        self.assertEqual(app.runs.get(me, run)["status"], "running")


if __name__ == "__main__":
    unittest.main()
