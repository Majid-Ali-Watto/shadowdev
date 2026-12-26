"""What waits for a developer's working hours (services/outbox.py): sent once they begin."""
import dataclasses
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from shadowdev.app import build_app
from shadowdev.automation import pipeline
from shadowdev.models.publication import Change, Publication
from shadowdev.models.settings import DAYS, Settings
from shadowdev.services import outbox
from tests.helpers import add_developer, add_project, join, make_cfg

ME = "acc-majid"


class OutboxTest(unittest.TestCase):
    def setUp(self):
        self.app = build_app(make_cfg(Path(tempfile.mkdtemp())), mock.Mock(), mock.Mock())
        self.me = add_developer(self.app.users, ME)
        self.market = add_project(self.app.projects, self.me, "marketplace", ["MAR"])
        now = datetime.now(UTC)
        self.closed = Settings(work_from=(now + timedelta(hours=2)).strftime("%H:%M"),
                               work_until=(now + timedelta(hours=3)).strftime("%H:%M"), work_days=DAYS, work_timezone="UTC")
        join(self.app.users, self.me, self.market, ME, settings=self.closed)
        self.github, self.jira, self.slack = mock.Mock(), mock.Mock(), mock.Mock()
        self.github.create_pr.side_effect = lambda repo, **kw: f"https://github.com/{repo}/pull/7"
        self.slack.post.return_value = "111.222"
        self.jira.move_along.return_value = ("In Review", ["In Review"])
        for target, name, value in ((outbox, "forge", self.github), (outbox, "jira_client", self.jira),
                                    (outbox, "messenger", self.slack), (pipeline, "messenger", self.slack)):
            patch = mock.patch.object(target, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        self.run_id = self.app.runs.add("MAR-1", self.me, self.market.id, self.market.name)
        self.app.runs.update(self.run_id, "done", "pushed; its PRs wait")
        publication = Publication(("MAR-1",), "MAR-1", "MAR-1: Totals", (Change("fe", "main", "new", "Resolves MAR-1"),))
        self.held = self.app.outbox.held
        self.held.hold_publication(self.me, self.market.id, self.run_id, None, publication)
        self.held.hold_slack(self.me, self.market.id, "C0REVIEWS1", "Kindly review this PR again", "9.9")

    def settings(self, chosen: Settings) -> None:
        sub = self.app.users.get(self.me).subscriptions[self.market.id]
        self.app.users.subscriptions.subscribe(self.me, dataclasses.replace(sub, settings=chosen))

    def test_sent_once_working_hours_begin(self):
        self.assertEqual(self.app.outbox.flush(), 0)  # outside them: nothing
        self.github.create_pr.assert_not_called()
        self.assertEqual(len(self.held.waiting()), 2)
        self.settings(Settings())  # within them (none set: any time)
        self.app.users.save_slack(self.me, "xoxp-1", "U0000MEME0", "acme")
        self.assertEqual(self.app.outbox.flush(), 2)
        self.github.create_pr.assert_called_once_with("acme/fe", base="main", head="MAR-1", title="MAR-1: Totals",
                                                      body="Resolves MAR-1", draft=False)
        self.assertIn(mock.call("C0REVIEWS1", "Kindly review this PR again", "9.9"), self.slack.post.call_args_list)
        run = next(r for r in self.app.runs.recent(self.me) if r["id"] == self.run_id)
        self.assertEqual((run["status"], run["message"]), ("done", "fe into main: https://github.com/acme/fe/pull/7"))
        self.assertEqual([r["number"] for r in self.app.reviews.tracked_prs()], [7])  # watched for review comments
        self.assertEqual(self.held.waiting(), [])
        self.assertEqual(self.app.outbox.flush(), 0)  # sent once

    def test_with_a_token_that_kept_being_refused_it_waits_unsent_until_saved_again(self):
        self.settings(Settings())
        self.app.users.mark_lost("github", self.app.users.get(self.me).github_accounts[0].id)
        self.assertEqual(self.app.outbox.flush(), 0)
        self.github.create_pr.assert_not_called()
        self.assertEqual(len(self.held.waiting()), 2)  # not dropped
        self.app.users.save_github(self.me, ME, "gh-new", ME, ME, f"{ME}@x")
        self.assertEqual(self.app.outbox.flush(), 2)

    def test_outside_working_hours_nobody_is_loaded(self):
        with mock.patch.object(self.app.users, "loadable", wraps=self.app.users.loadable) as loadable:
            self.assertEqual(self.app.outbox.flush(), 0)
        loadable.assert_not_called()  # their settings alone said so: no account was decrypted

    def test_comments_on_tickets_and_prs_wait_and_are_made_in_order(self):
        jira, github, held = mock.Mock(), mock.Mock(), []
        hold = lambda service, call, args: held.append((service, call, args))
        jira, github = (outbox.Holding(jira, "jira", self.closed, hold), outbox.Holding(github, "github", self.closed, hold))
        with self.assertLogs("shadowdev", "INFO") as logs:
            jira.comment("MAR-1", "*Root cause:* the cache")
            github.reply_to_thread("T1", "Done.")
            github.resolve_thread("T1")
        self.assertIn("the Jira comment (MAR-1) waits for them", logs.output[0])
        jira.set_fix_versions("MAR-1", ["Rel 2"])  # not a comment: at once
        github.create_review("acme/fe", 3, "APPROVE", "")  # a review asked for: at once
        self.assertEqual(held, [("jira", "comment", ["MAR-1", "*Root cause:* the cache"]),
                                ("github", "reply_to_thread", ["T1", "Done."]), ("github", "resolve_thread", ["T1"])])
        jira._client.comment.assert_not_called()
        jira._client.set_fix_versions.assert_called_once()
        github._client.create_review.assert_called_once()
        within = outbox.Holding(mock.Mock(), "github", Settings(), hold)
        within.comment("acme/fe", 3, "CI fixed")
        within._client.comment.assert_called_once_with("acme/fe", 3, "CI fixed")

        for service, call, args in held:
            self.held.hold_call(self.me, self.market.id, service, call, args)
        self.settings(Settings())
        self.assertEqual(self.app.outbox.flush(), 5)
        self.jira.comment.assert_called_with("MAR-1", "*Root cause:* the cache")
        self.assertEqual([c[0] for c in self.github.method_calls if c[0] != "create_pr"], ["reply_to_thread", "resolve_thread"])

    def test_one_that_raises_does_not_drop_the_others_and_its_run_says_so(self):
        other = self.app.runs.add("MAR-2", self.me, self.market.id, self.market.name)
        self.app.runs.update(other, "done", "pushed; its PRs wait")
        self.held.hold_publication(self.me, self.market.id, other, None,
                                   Publication(("MAR-2",), "MAR-2", "MAR-2: Other", (Change("services", "main", "new", "Two"),)))

        def create_pr(repo, **kwargs):
            if repo == "acme/fe":
                raise RuntimeError("the connection broke in the middle")  # not an HTTP answer: nothing says why
            return f"https://github.com/{repo}/pull/9"
        self.github.create_pr.side_effect = create_pr
        self.settings(Settings())
        self.app.users.save_slack(self.me, "xoxp-1", "U0000MEME0", "acme")
        with self.assertLogs("shadowdev", "ERROR"):
            self.assertEqual(self.app.outbox.flush(), 3)  # the failed PR, the other one and the Slack reply: all taken
        first = next(r for r in self.app.runs.recent(self.me) if r["id"] == self.run_id)
        self.assertEqual(first["status"], "failed")
        self.assertIn("its PRs could not be opened: the connection broke", first["message"])
        second = next(r for r in self.app.runs.recent(self.me) if r["id"] == other)
        self.assertEqual((second["status"], second["message"]), ("done", "services into main: https://github.com/acme/services/pull/9"))
        self.assertEqual(self.held.waiting(), [])  # each made or failed for good: none is sent again
        self.assertEqual(self.app.outbox.flush(), 0)

    def test_dropped_when_the_developer_leaves_the_project(self):
        self.app.users.subscriptions.unsubscribe(self.me, self.market.id)
        self.app.outbox.flush()
        self.github.create_pr.assert_not_called()
        self.assertEqual(self.held.waiting(), [])
        run = next(r for r in self.app.runs.recent(self.me) if r["id"] == self.run_id)
        self.assertIn("its PRs were not opened: you left the project", run["message"])


if __name__ == "__main__":
    unittest.main()
