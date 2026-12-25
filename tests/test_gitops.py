"""Git against a GitHub that stops answering (a laptop that slept, a dropped VPN): a run is never held for good."""
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from shadowdev.automation import gitops
from shadowdev.automation.cancel import Cancelled, CancelToken


class StalledNetworkTest(unittest.TestCase):
    def setUp(self):
        server = socket.create_server(("127.0.0.1", 0))  # accepts connections (its backlog), and never answers
        self.addCleanup(server.close)
        url = f"http://127.0.0.1:{server.getsockname()[1]}/acme/app.git"
        patch = mock.patch.object(gitops, "repo_url", lambda owner_repo: url)
        patch.start()
        self.addCleanup(patch.stop)
        self.tmp = Path(tempfile.mkdtemp())
        self.started = time.monotonic()
        self.addCleanup(lambda: self.assertLess(time.monotonic() - self.started, 15))

    def clone(self, **kw):
        return gitops.clone("acme/app", "main", self.tmp / "app", self.tmp / "app.git", "token", **kw)

    def test_listing_branches_gives_up(self):
        with mock.patch.object(gitops, "LIST_SECONDS", 0.5), self.assertRaisesRegex(RuntimeError, "no answer in 0.5 seconds"):
            gitops.remote_branches("acme/app", "token")

    def test_a_stalled_clone_gives_up(self):
        stall = ["-c", "http.lowSpeedLimit=1", "-c", "http.lowSpeedTime=1"]
        with mock.patch.object(gitops, "STALL", stall), self.assertRaisesRegex(RuntimeError, "git .*failed"):
            self.clone()

    def test_stopping_the_run_kills_a_clone(self):
        token = CancelToken()
        threading.Timer(0.5, token.cancel).start()
        with self.assertRaises(Cancelled):
            self.clone(cancel=token)

    def test_a_clone_keeps_its_runs_token_for_what_it_pushes(self):
        token = CancelToken()
        path = self.tmp / "work"
        path.mkdir()
        gitops._run(["init", "--quiet", str(path)])
        clone = gitops.Clone(path, path / ".git", (path.stat().st_dev, path.stat().st_ino), token)
        gitops.git(clone, "commit", "--allow-empty", "-m", "x", GIT_AUTHOR_NAME="a", GIT_AUTHOR_EMAIL="a@x",
                   GIT_COMMITTER_NAME="a", GIT_COMMITTER_EMAIL="a@x")
        threading.Timer(0.5, token.cancel).start()
        with self.assertRaises(Cancelled):
            gitops.push(clone, "acme/app", "PROJ-1", "token")


if __name__ == "__main__":
    unittest.main()
