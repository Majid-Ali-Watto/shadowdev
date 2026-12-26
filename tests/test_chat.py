"""Teams, Discord and Google Chat (clients/chat.py): only their own hosts are asked, nothing in a message mentions or
links anyone, and a webhook's address, a secret, is never in an error."""
import json
import unittest
from unittest import mock

from shadowdev.automation import pipeline
from shadowdev.clients.chat import Webhook
from shadowdev.clients.refusals import REFUSALS, key
from shadowdev.clients.rest import HTTPError
from shadowdev.clients.slack import escape, link
from shadowdev.models.chat import kind_of
from shadowdev.models.project import Project
from shadowdev.models.settings import Settings
from shadowdev.models.user import Actor, ChatAccount, ClaudeAccount, GitHubAccount

from .helpers import repo

DISCORD = "https://discord.com/api/webhooks/123/Secret-Part"
GOOGLE = "https://chat.googleapis.com/v1/spaces/AAA/messages?key=k&token=t"
TEAMS = "https://prod-1.westeurope.logic.azure.com:443/workflows/abc/triggers/manual/paths/invoke?sig=s"
HOSTILE = escape("**@everyone** [x](https://evil.com) <users/all> <!channel>")


class ChatTest(unittest.TestCase):
    def setUp(self):
        self.post = mock.Mock(return_value=None)
        patch = mock.patch("shadowdev.clients.chat.request_json", self.post)
        patch.start()
        self.addCleanup(patch.stop)
        REFUSALS.configure(lambda k: (1, 3600), lambda k: None)
        self.addCleanup(REFUSALS.configure, lambda k: (3, 3600), lambda k: None)

    def sent(self, url: str, text: str) -> dict:
        Webhook(url).post(text)
        return self.post.call_args.args[3]

    def test_only_the_platforms_own_addresses(self):
        self.assertEqual([kind_of(u) for u in (DISCORD, GOOGLE, TEAMS)], ["discord", "google", "teams"])
        for bad in ("http://discord.com/api/webhooks/1/a", "https://discord.com.evil.com/api/webhooks/1/a", "https://discord.com/api/users",
                    "https://evil.com/?x=.logic.azure.com", "https://logic.azure.com/x", "https://localhost/x",
                    "https://a:b@discord.com/api/webhooks/1/a", "https://x.logic.azure.com:8443/a",
                    "https://evil.com\\.logic.azure.com/a", "https://169.254.169.254/", "https://[", ""):
            with self.subTest(bad):
                self.assertIsNone(kind_of(bad))

    def test_links_and_bold_become_each_platform_s(self):
        text = f"*fe* {link('https://github.com/a/b/pull/1', 'PR <1>')} done"
        self.assertEqual(self.sent(DISCORD, text)["content"], "**fe** [PR \\<1\\>](<https://github.com/a/b/pull/1>) done")
        self.assertEqual(self.sent(GOOGLE, text)["text"], "*fe* <https://github.com/a/b/pull/1|PR ‹1›> done")
        runs = self.sent(TEAMS, text)["attachments"][0]["content"]["body"][0]["inlines"]
        self.assertEqual([r["text"] for r in runs], ["fe", " ", "PR <1>", " done"])
        self.assertEqual(runs[2]["selectAction"]["url"], "https://github.com/a/b/pull/1")

    def test_issue_text_mentions_and_links_nobody(self):
        discord = self.sent(DISCORD, HOSTILE)
        self.assertEqual(discord["allowed_mentions"], {"parse": []})
        self.assertIn("\\[x\\]\\(", discord["content"])
        self.assertNotIn("<", self.sent(GOOGLE, HOSTILE)["text"])
        self.assertNotIn("selectAction", json.dumps(self.sent(TEAMS, HOSTILE)))

    def test_a_long_message_is_cut(self):
        self.assertLess(len(self.sent(DISCORD, "word\n" * 1000)["content"]), 2000)

    def test_the_address_is_in_no_error_and_a_removed_webhook_is_not_asked_again(self):
        self.post.side_effect = HTTPError(f"Discord POST {DISCORD} -> 404", 404)
        with self.assertRaises(HTTPError) as caught:
            Webhook(DISCORD).post("hi")
        self.assertNotIn("Secret-Part", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertTrue(REFUSALS.blocked(key(DISCORD)))
        self.assertNotIn("Secret-Part", repr(ChatAccount(DISCORD)))

    def test_a_review_request_and_a_message_to_a_developer_without_slack(self):
        project = Project(1, "shop", 1, "c", "https://x.atlassian.net", frozenset({"MAR"}), None, (repo("fe"),), chat_webhook=TEAMS)
        actor = Actor(1, "Majid", "a", GitHubAccount(1, "gh", "gh", "t", "n", "e"), ClaudeAccount(1, "c", "t", "k"), "bugs", {},
                      settings=Settings(notify_failures="slack"), chat=ChatAccount(DISCORD))
        opened = [(project.repos[0], "https://github.com/acme/fe/pull/1")]
        self.assertIsNone(pipeline.ask_for_review(actor, project, "MAR-1: Fix", opened, "MAR-1"))  # no thread to follow up in
        card = json.dumps(self.post.call_args.args[3])
        self.assertIn("Thanks, Majid", card)
        self.assertIn("https://github.com/acme/fe/pull/1", card)
        self.assertIn("https://x.atlassian.net/browse/MAR-1", card)
        pipeline.notify_developer(actor, mock.Mock(smtp=None), "failures", "s", "MAR-1 failed", "MAR-1")
        self.assertEqual(self.post.call_args.args[1:4:2],
                         (DISCORD, {"content": "MAR-1 failed", "allowed_mentions": {"parse": []}, "flags": 4}))


if __name__ == "__main__":
    unittest.main()
