"""Tokens that stop working. A token a platform keeps refusing is not sent again once it runs out of
its developer's retries, or of their time to keep trying. Its account is marked lost and the developer
is told once. The daily look at GitHub tokens tells the developer once when one expires soon."""
import dataclasses
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shadowdev.app import build_app
from shadowdev.clients import github as github_client
from shadowdev.clients import slack as slack_client
from shadowdev.clients.github import GitHub
from shadowdev.clients.refusals import REFUSALS, key
from shadowdev.clients.rest import HTTPError
from shadowdev.models.limits import Limits
from shadowdev.models.settings import Settings
from shadowdev.services import account_checks
from shadowdev.services.account_checks import AccountChecker
from shadowdev.services.reviews import _watched
from shadowdev.views.overview import account_problems
from tests.helpers import add_developer, add_project, join, make_cfg

ME = "acc-majid"
NOW = 1_800_000_000.0
DAY = 86400
REFUSED = HTTPError("GitHub GET /user -> 401: Bad credentials", 401)


class Env(unittest.TestCase):
    def setUp(self):
        self.app = build_app(make_cfg(Path(tempfile.mkdtemp())), None)  # installs the guard; the queue is not started
        self.users = self.app.users
        self.me = add_developer(self.users, ME)  # GitHub token "gh"
        self.market = add_project(self.app.projects, self.me, "marketplace", ["MAR"])
        join(self.users, self.me, self.market, ME)
        self.users.save_slack(self.me, "xoxp-1", "U1", "T1")
        self.slack = mock.Mock()
        self.emailed = mock.Mock(return_value=True)
        for patcher in (mock.patch.object(account_checks, "messenger", return_value=self.slack),
                        mock.patch.object(account_checks, "email_developer", self.emailed)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def told(self) -> list[str]:
        texts = [c.args[1] for c in self.slack.post.call_args_list]
        self.slack.post.reset_mock()
        return texts

    def github_answers(self, *outcomes):
        """GitHub's API, under the real client: each call raises or returns the next outcome."""
        patcher = mock.patch.object(github_client, "request_json", side_effect=list(outcomes))
        self.addCleanup(patcher.stop)
        return patcher.start()


class RefusedTokenTest(Env):
    def test_a_token_refused_three_times_is_not_sent_again_and_the_developer_is_told_once(self):
        sent = self.github_answers(REFUSED, REFUSED, REFUSED)
        for _ in range(3):
            with self.assertRaises(HTTPError):
                GitHub("gh").user()
        (text,) = self.told()
        self.assertIn(f"GitHub kept refusing your GitHub token {ME}: it expired or was revoked", text)
        self.assertIn("http://localhost:8080/?tab=accounts", text)
        with self.assertRaisesRegex(HTTPError, "not sent") as raised:
            GitHub("gh").user()
        self.assertEqual((raised.exception.status, sent.call_count), (401, 3))  # GitHub was not asked a fourth time
        user = self.users.get(self.me)
        self.assertTrue(user.github_accounts[0].lost)
        self.assertEqual(account_problems(user), [f"The GitHub token was refused ({ME}): save a new token under Accounts."])
        self.assertIn("GitHub kept refusing a token: it is not used until saved again", self.users.activity(self.me).rows[0][1])
        self.assertEqual(self.told(), [])
        REFUSALS.forgive(key("gh"))  # what saving it again does (services/accounts.py), with save_github
        self.users.save_github(self.me, ME, "gh", ME, ME, f"{ME}@x")
        self.github_answers({"login": ME})
        GitHub("gh").user()
        self.assertFalse(self.users.get(self.me).github_accounts[0].lost)

    def test_an_answer_between_refusals_starts_the_count_over(self):
        sent = self.github_answers(REFUSED, REFUSED, {"login": ME}, REFUSED, REFUSED, {"login": ME})
        for _ in range(6):
            try:
                GitHub("gh").user()
            except HTTPError:
                pass
        self.assertEqual((sent.call_count, self.told()), (6, []))

    def test_the_retries_and_the_time_are_the_developers_own(self):
        self.users.set_limits(self.me, Limits(token_retries=1))
        self.github_answers(REFUSED)
        with self.assertRaises(HTTPError):
            GitHub("gh").user()
        self.assertTrue(self.users.get(self.me).github_accounts[0].lost)  # at the first refusal

        self.users.set_limits(self.me, Limits(token_retries=10, token_retry_minutes=30))
        credential = key("xoxp-1")
        REFUSALS.refused(credential, now=NOW)
        REFUSALS.refused(credential, now=NOW + 29 * 60)
        self.assertFalse(REFUSALS.blocked(credential))
        REFUSALS.refused(credential, now=NOW + 31 * 60)  # still refused half an hour after the first refusal
        self.assertTrue(REFUSALS.blocked(credential))

    def test_slack_refusing_its_own_token_is_told_by_email_and_slack_is_left_alone(self):
        answer = {"ok": False, "error": "invalid_auth"}
        with mock.patch.object(slack_client, "request_json", return_value=answer) as sent:
            for _ in range(4):
                with self.assertRaises(HTTPError) as raised:
                    slack_client.Slack("xoxp-1").post("C1", "hello")
                self.assertEqual(raised.exception.status, 401)
        self.assertEqual(sent.call_count, 3)
        self.assertEqual(self.told(), [])  # not in Slack, which refuses it
        (actor, _, subject, text, _), _ = self.emailed.call_args
        self.assertEqual(subject, "Slack stopped accepting your Slack token (T1)")
        user = self.users.get(self.me)
        self.assertTrue(user.slacks[0].lost)
        self.assertIn("Slack kept refusing your token (T1): save a new one under Accounts.", account_problems(user))
        self.users.save_slack(self.me, "xoxp-1", "U1", "T1")
        self.assertFalse(self.users.get(self.me).slacks[0].lost)

    def test_another_chats_token_is_named_as_its_own(self):
        self.users.save_slack(self.me, "mm-1", "u1", "Acme", "teams.microsoft.com")
        user = self.users.get(self.me)
        teams = next(s for s in user.slacks if s.host != "slack.com")
        self.users.subscriptions.subscribe(self.me, dataclasses.replace(user.subscriptions[self.market.id], slack_account_id=teams.id))
        for _ in range(3):
            REFUSALS.refused(key("mm-1"))
        (said,) = self.told()  # in the other chat, which still works
        self.assertIn("Teams kept refusing", said)
        self.assertIn("Teams kept refusing your token (Acme)", account_problems(self.users.get(self.me))[0])

    def test_runs_and_watching_skip_a_lost_account_and_restarts_keep_it_blocked(self):
        sub = self.users.get(self.me).subscriptions[self.market.id]
        self.users.subscriptions.subscribe(self.me, dataclasses.replace(sub, settings=Settings(fix_review_comments=True)))
        self.github_answers(REFUSED, REFUSED, REFUSED)
        for _ in range(3):
            with self.assertRaises(HTTPError):
                GitHub("gh").user()
        user = self.users.get(self.me)
        self.assertEqual(user.lost_account(self.market.id), f"the GitHub token {ME}")
        self.assertEqual(self.app.queue._actor(self.market.id, self.me),
                         f"the GitHub token {ME} kept being refused (expired or revoked): save it again under Accounts")
        self.assertFalse(_watched(user, self.market.id))
        build_app(self.app.cfg, mock.Mock())  # a restart
        self.assertTrue(REFUSALS.blocked(key("gh")))

    def test_told_only_the_ways_chosen_for_failed_runs(self):
        sub = self.users.get(self.me).subscriptions[self.market.id]
        self.users.subscriptions.subscribe(self.me, dataclasses.replace(sub, settings=Settings(notify_failures="none")))
        for _ in range(3):
            REFUSALS.refused(key("gh"))
        self.assertEqual((self.told(), self.emailed.call_count), ([], 0))
        self.assertTrue(self.users.get(self.me).github_accounts[0].lost)  # shown on their page all the same

    def test_a_claude_token_refused_is_shown_until_a_new_one_is_saved(self):
        account = self.users.get(self.me).claude_accounts[0]
        for _ in range(3):
            REFUSALS.refused(key(account.token))
        self.assertIn(f"Claude kept refusing your Claude token {ME}", self.told()[0])
        self.assertEqual(account_problems(self.users.get(self.me)),
                         [f"Claude kept refusing the token {ME} (expired or revoked): save a new one under Accounts."])
        self.users.save_claude(self.me, ME, "sk-ant-oat01-new", account.config_key)
        self.assertEqual(account_problems(self.users.get(self.me)), [])


class ExpiryCheckTest(Env):
    def setUp(self):
        super().setUp()
        self.checker = AccountChecker(self.app.cfg, self.users)
        patcher = mock.patch.object(account_checks, "forge")
        self.github = patcher.start()
        self.addCleanup(patcher.stop)

    def github_says(self, expires: float):
        self.github.return_value.user_and_expiry.return_value = ({"login": ME}, expires)

    def test_a_token_that_expires_soon_is_told_once(self):
        self.github_says(NOW + 30 * DAY)
        self.checker.check(NOW)
        self.assertEqual(self.told(), [])  # a month away: nothing yet
        self.assertEqual(self.users.get(self.me).github_accounts[0].expires, NOW + 30 * DAY)  # what GitHub says now is kept
        self.checker.check(NOW + 25 * DAY)
        (text,) = self.told()
        self.assertIn(f"Your GitHub token {ME} (@{ME}) expires in 5 days", text)
        self.checker.check(NOW + 26 * DAY)
        self.assertEqual(self.told(), [])  # once per token
        self.github_says(NOW + 90 * DAY)  # renewed at GitHub with a new expiry date
        self.checker.check(NOW + 85 * DAY)
        self.assertEqual(len(self.told()), 1)

    def test_a_lost_token_is_not_checked(self):
        for _ in range(3):
            REFUSALS.refused(key("gh"))
        self.told()
        self.checker.check(NOW)
        self.github.assert_not_called()

    def test_github_not_answering_changes_nothing(self):
        self.github.return_value.user_and_expiry.side_effect = HTTPError("GitHub GET /user -> 503", 503)
        with self.assertLogs("shadowdev", "WARNING"):
            self.checker.check(NOW)
        self.assertEqual((self.told(), self.users.get(self.me).github_accounts[0].lost), ([], False))


if __name__ == "__main__":
    unittest.main()
