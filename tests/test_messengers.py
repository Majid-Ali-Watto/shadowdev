"""Mattermost and Teams behind Slack's methods (clients/messengers.py)."""
import unittest
from unittest import mock

from shadowdev.clients import mattermost, teams
from shadowdev.clients.messengers import messenger
from shadowdev.clients.refusals import REFUSALS
from shadowdev.clients.rest import HTTPError
from shadowdev.config import _chat_hosts
from shadowdev.models import messenger as chats
from shadowdev.models.tokens import Tokens
from shadowdev.models.user import SlackAccount
from shadowdev.services.review_requests import asked_prs, claimed_by
from tests.test_forges import Api

ME, SARA, ROOT, REPLY, ROOM = "m" * 26, "s" * 26, "r" * 26, "0" + "p" * 25, "c" * 26
GUID, LI = "0a1b2c3d-0000-1111-2222-333344445555", "ffffffff-0000-1111-2222-333344445555"
TEAM = "11111111-2222-3333-4444-555555555555/19:abc_-1@thread.tacv2"


class Names(unittest.TestCase):
    def test_members_and_back(self):
        for raw in (ME, GUID):
            self.assertRegex(chats.member(raw), rf"\A{chats.MEMBER_RE.pattern}\Z")
            self.assertEqual(chats.user_id(chats.member(raw)), raw)

    def test_channels(self):
        link = f"https://teams.microsoft.com/l/channel/19%3Aabc_-1%40thread.tacv2/Reviews?groupId={TEAM[:36]}&tenantId=x"
        for typed, channel in {link: TEAM, "C012ABC3DE": "C012ABC3DE", ROOM: ROOM, "#reviews": None, "U012ABC3DE": None, "": None,
                               "../19:x@thread.tacv2": None, f"{TEAM[:36]}/../../me": None}.items():
            self.assertEqual(chats.channel_of(typed), channel)
        for host, own in ((chats.SLACK, "C012ABC3DE"), ("chat.acme.com", ROOM), (chats.TEAMS, TEAM)):
            self.assertEqual([c for c in ("C012ABC3DE", ROOM, TEAM) if SlackAccount("t", "U1", "x", host=host).is_on(c)], [own])

    def test_only_the_admin_s_hosts(self):
        self.assertEqual(_chat_hosts("Chat.acme.com, "), ("chat.acme.com",))
        for bad in ("slack.com", "https://chat.acme.com", "a b"):
            with self.assertRaises(SystemExit):
                _chat_hosts(bad)
        with self.assertRaises(HTTPError):
            messenger(SlackAccount("t", "U1", "x", host="evil.com"))


class Chat(unittest.TestCase):
    def api(self, module: str, routes: dict) -> None:
        self.asked = Api(routes)
        patch = mock.patch(f"shadowdev.clients.{module}.request_json", self.asked)
        patch.start()
        self.addCleanup(patch.stop)
        REFUSALS.configure(lambda k: (3, 3600), lambda k: None)

    def sent(self, method: str = "POST") -> list[tuple]:
        return [(url, body) for m, url, body in self.asked.sent if m == method]


class MattermostTest(Chat):
    def post(self, post_id: str, at: int, text: str, user: str = SARA, **more) -> dict:
        return {"id": post_id, "create_at": at, "user_id": user, "message": text, **more}

    def client(self, posts=(), **routes):
        people = [{"id": ME, "username": "majid"}]
        found = {"posts": {p["id"]: p for p in posts}}
        self.api("mattermost", {("POST", "/users/usernames"): people, ("POST", "/users/ids"): people,
                                ("GET", "/users/me"): {"id": ME, "username": "majid"}, ("GET", f"/posts/{ROOT}/thread"): found,
                                ("GET", f"/channels/{ROOM}/posts"): found, ("POST", "/channels/direct"): {"id": ROOM},
                                ("POST", "/posts"): self.post(REPLY, 1700000000123, "x"), ("POST", "/reactions"): {},
                                ("DELETE", "/reactions/eyes"): {}})
        chats.use(["chat.acme.com"])
        self.addCleanup(chats.use, [])
        return messenger(SlackAccount("tok", chats.member(ME), "x", host="chat.acme.com"))

    def test_a_timestamp_names_its_post(self):
        for post_id in (ROOT, REPLY):
            ts = mattermost.stamp({"id": post_id, "create_at": 1700000000007})
            self.assertEqual((mattermost.post_id(ts), round(float(ts), 3)), (post_id, 1700000000.007))

    def test_a_request_for_review(self):
        url = "https://github.com/acme/fe/pull/3"
        asked = self.post(ROOT, 1000, f"@majid. please review {url} @stranger", metadata={"reactions": [
            {"emoji_name": "eyes", "user_id": SARA, "create_at": 2}, {"emoji_name": "eyes", "user_id": ME, "create_at": 1}]})
        reply = self.post(REPLY, 2000, "done?", root_id=ROOT)
        client = self.client([asked, reply])
        (message,) = client.history(ROOM, 30)  # not the replies in its thread
        self.assertEqual(asked_prs(message["text"], chats.member(ME)), [("acme/fe", 3)])
        self.assertIn("@stranger", message["text"])
        self.assertEqual(message["reactions"], [{"name": "eyes", "users": [chats.member(ME), chats.member(SARA)]}])
        self.assertIsNone(claimed_by(message, chats.member(ME), "acme/fe", 3))  # first to react
        self.assertGreater(float(message["latest_reply"]), float(message["ts"]))
        (answer,) = client.replies(ROOM, message["ts"], "0")
        self.assertEqual((answer["thread_ts"], answer["text"], client.message(ROOM, message["ts"], answer["ts"])["text"]),
                         (message["ts"], "done?", "done?"))

    def test_posting_mentions_only_whom_it_names(self):
        client = self.client()
        ts = client.post(ROOM, f"<@{chats.member(ME)}> *fe*: <https://x.com/1|PR @all> @channel [x](y)",
                         mattermost.stamp({"id": ROOT, "create_at": 1}))
        body = self.sent()[-1][1]
        self.assertEqual((mattermost.post_id(ts), body["root_id"]), (REPLY, ROOT))
        self.assertTrue(body["message"].startswith("@majid **fe**: [PR @\u200ball](<https://x.com/1>) @\u200bchannel \\[x\\]\\(y\\)"))

    def test_messages_to_oneself_and_reactions(self):
        client = self.client()
        client.post(chats.member(ME), "hi")
        self.assertEqual((self.sent()[0][1], self.sent()[1][1]["channel_id"]), ([ME, ME], ROOM))
        ts = mattermost.stamp({"id": ROOT, "create_at": 1})
        client.react(ROOM, ts, "eyes")
        client.react(ROOM, ts, "eyes", on=False)
        self.assertEqual(self.sent()[-1][1], {"user_id": ME, "post_id": ROOT, "emoji_name": "eyes"})
        self.assertTrue(self.sent("DELETE")[0][0].endswith(f"/users/{ME}/posts/{ROOT}/reactions/eyes"))


class TeamsTest(Chat):
    def setUp(self):
        self.renewed = []
        teams.GRANTS.use(lambda token: Tokens("access", token + "+", 4e9), lambda old, new: self.renewed.append((old, new)))
        self.addCleanup(teams.GRANTS.use, None, lambda old, new: None)

    @staticmethod
    def message(at: int, content: str, who: str = LI, **more) -> dict:
        return {"id": str(at), "messageType": "message", "from": {"user": {"id": who}},
                "body": {"contentType": "html", "content": content}, **more}

    def client(self, routes: dict):
        self.api("teams", routes)
        return messenger(SlackAccount("refresh", chats.member(GUID), "x", host=chats.TEAMS))

    def test_a_request_for_review_in_a_channel(self):
        text = '<p><at id="0">Majid &amp; co</at>&nbsp;please review <a href="https://github.com/acme/fe/pull/3" title="x">the PR</a></p>'
        asked = self.message(1700000000123, text, mentions=[{"id": 0, "mentioned": {"user": {"id": GUID}}}],
                             reactions=[{"reactionType": "👀", "user": {"user": {"id": LI}}}],
                             replies=[self.message(1700000009000, "ok", replyToId="1700000000123")])
        client = self.client({("GET", "/messages?"): {"value": [asked, self.message(1, "gone", deletedDateTime="x")]}})
        (message,) = client.history(TEAM, 30)
        self.assertEqual((message["ts"], message["user"]), ("1700000000.123", chats.member(LI)))
        self.assertEqual(asked_prs(message["text"], chats.member(GUID)), [("acme/fe", 3)])
        self.assertEqual(message["reactions"], [{"name": "eyes", "users": [chats.member(LI)]}])
        self.assertEqual(float(message["latest_reply"]), 1700000009.0001700000000123)

    def test_a_typed_mention_is_no_mention(self):
        client = self.client({("GET", "/messages?"): {"value": [self.message(1700000000123, "<p>\0UFFF\1 <at id=\"4\">X</at></p>")]}})
        self.assertNotIn("<@", client.history(TEAM, 5)[0]["text"])

    def test_a_reply_is_found_by_its_own_timestamp(self):
        client = self.client({("POST", "/replies"): self.message(1700000009000, "x", replyToId="1700000000123"), ("POST", "Reaction"): None,
                              ("GET", f"/users/{GUID}"): {"id": GUID, "displayName": "Majid <b>"}})
        ts = client.post(TEAM, f"<@{chats.member(GUID)}> *a* <b>\n<https://x.com|PR>".replace("<b>", "&lt;b&gt;"), "1700000000.123")
        body = self.sent()[0][1]
        self.assertEqual(body["body"]["content"], '<at id="0">Majid &lt;b&gt;</at> <b>a</b> &lt;b&gt;<br><a href="https://x.com">PR</a>')
        self.assertEqual(body["mentions"][0]["mentioned"]["user"]["id"], GUID)
        client.react(TEAM, ts, "eyes")
        self.assertTrue(self.sent()[1][0].endswith("/messages/1700000000123/replies/1700000009000/setReaction"))

    def test_the_chat_with_oneself_has_no_threads(self):
        client = self.client({("POST", "/chats/48:notes/messages"): self.message(1700000009000, "x")})
        client.post(client.own_dm("U1"), "hi", "1700000000.123")
        self.assertTrue(self.sent()[0][0].endswith("/chats/48:notes/messages"))
        self.assertEqual(client.replies("48:notes", "1700000000.123", "0"), [])

    def test_the_grant_is_renewed_once_and_saved(self):
        client = self.client({("GET", "/me"): {"id": GUID, "userPrincipalName": "m@x"}})
        self.assertEqual((client.whoami()["user_id"], client.whoami()["team"]), (chats.member(GUID), "Microsoft Teams"))
        self.assertEqual(self.renewed, [("refresh", "refresh+")])

    def test_a_lost_grant_is_a_refused_token(self):
        def refuse(token):
            raise HTTPError("invalid_grant", 400)
        teams.GRANTS.use(refuse, lambda old, new: None)
        with self.assertRaises(HTTPError) as caught:
            self.client({}).whoami()
        self.assertEqual(caught.exception.status, 401)


if __name__ == "__main__":
    unittest.main()
