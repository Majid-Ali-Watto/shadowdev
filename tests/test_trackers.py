"""Issue trackers beside Jira (models/tracker.py, clients/trackers.py): their keys, issues in Jira's shapes, and comments."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from shadowdev.automation import rules
from shadowdev.clients import oauth, tracker, trackers
from shadowdev.clients.azure_boards import as_html
from shadowdev.clients.refusals import REFUSALS
from shadowdev.clients.rest import HTTPError
from shadowdev.config import _oauth_apps, _trackers
from shadowdev.models import tracker as sites
from shadowdev.models.issue import PR_COMMENT_HEAD, QUESTIONS_HEAD, ROOT_CAUSE_HEAD, Issue, by_run, comments_of
from shadowdev.models.project import Project, Repo
from shadowdev.models.tokens import Tokens
from shadowdev.repositories.database import Database
from shadowdev.repositories.users import UserRepository
from tests.helpers import make_cfg
from tests.test_forges import Api

HUB = sites.Tracker("github", "github.com", "acme")
MINE = sites.Query("jql", ["MARKET_FE"], mine=True, minutes=5)


class KeysTest(unittest.TestCase):
    def test_a_name_and_its_key(self):
        for name, key in {"market-fe": "MARKET_FE", "my_app": "MY__APP", "web.app": "WEB_DOT_APP", "2048": "X_2048",
                          "Web Shop": "WEB_SP_SHOP", "ENG": "ENG"}.items():
            self.assertEqual((sites.key_of(name), sites.name_of(key)), (key, name.lower()))
            self.assertTrue(rules.ISSUE_KEY_RE.match(f"{key}-12"))
            self.assertEqual(rules.branch_keys(f"{key}-12"), [f"{key}-12"])

    def test_names_no_key_stands_for(self):
        for name in ("a_dot-b", "x-2048", "ü", "a/b", "a", "", "a'b", "-" * 80):
            self.assertIsNone(sites.key_of(name), name)

    def test_an_issue_s_page(self):
        for site, url in {"https://acme.atlassian.net": "https://acme.atlassian.net/browse/MARKET_FE-12",
                          "https://github.com/acme": "https://github.com/acme/market-fe/issues/12",
                          "https://gitlab.com/acme/shop": "https://gitlab.com/acme/shop/market-fe/-/issues/12",
                          "https://dev.azure.com/acme": "https://dev.azure.com/acme/market-fe/_workitems/edit/12",
                          "https://linear.app/acme": "https://linear.app/acme/issue/MARKET_FE-12"}.items():
            self.assertEqual(sites.issue_url(site, "MARKET_FE-12"), url)

    def test_what_the_admin_gives(self):
        found = _trackers("github=https://github.com/acme, linear=https://linear.app/acme,gitlab=https://gitlab.com/acme/shop")
        self.assertEqual([t.cloud_id for t in found], ["github:github.com/acme", "linear:linear.app/acme", "gitlab:gitlab.com/acme/shop"])
        for bad in ("github=https://evil.com/acme", "github=http://github.com/acme", "github=https://github.com/a/b", "jira=https://x.com/a",
                    "gitlab=https://github.com/acme", "github=https://github.com/", "github=https://github.com/..", "github"):
            with self.subTest(bad), self.assertRaises(SystemExit):
                _trackers(bad)

    def test_the_apps_people_sign_in_through(self):
        self.assertEqual(_oauth_apps("github.com=id:s3cret,dev.azure.com=id:s:acme.com"),
                         {"github.com": ("id", "s3cret", ""), "dev.azure.com": ("id", "s", "acme.com")})
        # Microsoft's shared tenants would let anyone in; the secret is in no error.
        for bad in ("dev.azure.com=id:s3cret", "teams.microsoft.com=id:s3cret:common", "evil.com=id:s3cret", "github.com=:s3cret"):
            with self.subTest(bad), self.assertRaises(SystemExit) as caught:
                _oauth_apps(bad)
            self.assertNotIn("s3cret", str(caught.exception))


class CommentsTest(unittest.TestCase):
    LINKS = f"{PR_COMMENT_HEAD}\n|*fe*|main|[PR #3|https://github.com/acme/fe/pull/3]|"

    def test_as_markdown(self):
        self.assertEqual(tracker.markdown(self.LINKS), "| Repo | Base branch | Pull request |\n| --- | --- | --- |\n"
                         "|**fe**|main|[PR #3](https://github.com/acme/fe/pull/3)|")
        self.assertEqual(tracker.markdown("[~accountid:github/github.com/7] Before:\n# One?", lambda a: "@sara"), "@sara Before:\n1. One?")

    def test_a_run_knows_its_own_again(self):
        asked = rules.questions_comment(["Which?"], "github/github.com/7")
        for text, start in ((self.LINKS, PR_COMMENT_HEAD), (asked, QUESTIONS_HEAD), (f"{ROOT_CAUSE_HEAD}\nA typo.", ROOT_CAUSE_HEAD)):
            for shown in (tracker.markdown(text, lambda a: "@Sara Lee"), tracker.plain(as_html(text, lambda a: "<b>@Sara Lee</b>"))):
                self.assertTrue(tracker.as_run(shown).startswith(start), shown)
        self.assertEqual(tracker.as_run("Looks good to me"), "Looks good to me")


class Clients(unittest.TestCase):
    def client(self, site: sites.Tracker, routes: dict):
        self.api = Api(routes)
        for name in ("tracker", "linear", "azure"):
            patch = mock.patch(f"shadowdev.clients.{name}.request_json", self.api)
            patch.start()
            self.addCleanup(patch.stop)
        REFUSALS.configure(lambda k: (3, 3600), lambda k: None)
        return trackers.tracker_client(site, lambda: "tok", "jira:1")

    def sent(self, method: str) -> list[tuple]:
        return [(url, body) for m, url, body in self.api.sent if m == method]


class GitHubIssuesTest(Clients):
    ISSUE = {"number": 12, "title": "Cart total", "body": "It is wrong", "state": "open",
             "labels": [{"name": "bug"}, {"name": "status: In Progress"}],
             "assignees": [{"id": 9, "login": "li"}, {"id": 7, "login": "majid"}], "user": {"id": 8, "login": "sara"}, "comments": 1,
             "updated_at": "2026-01-02T03:04:05Z",
             "body_html": '<img src="https://private-user-images.githubusercontent.com/1/shot.png?jwt=a&amp;b=c">'}
    LABELS = [{"name": n} for n in ("bug", "status: In Progress", "status: In Review")]

    def hub(self, issue: dict | None = None):
        return self.client(HUB, {
            ("GET", "/issues/12/comments"): [{"user": {"id": 7, "login": "majid"}, "body": tracker.markdown(CommentsTest.LINKS)},
                                             {"user": {"id": 8, "login": "sara"}, "body": "Still wrong"}],
            ("GET", "/issues/12"): {**self.ISSUE, **(issue or {})}, ("GET", "/market-fe/labels"): self.LABELS,
            ("GET", "/issues?"): [self.ISSUE, {**self.ISSUE, "number": 13, "pull_request": {"url": "x"}}],
            ("GET", "/user/8"): {"login": "sara"},
            ("GET", "/user/emails"): [{"email": "m@x", "primary": True, "verified": True}], ("GET", "/user"): {"id": 7, "login": "majid"},
            ("POST", ""): {}, ("PATCH", ""): {}, ("DELETE", ""): {}})

    def test_an_issue_as_jira_gives_it(self):
        fields = self.hub().get_issue("MARKET_FE-12")["fields"]
        me = "github/github.com/7"
        self.assertEqual((fields["project"]["key"], fields["issuetype"]["name"], fields["status"]["name"], fields["description"]),
                         ("MARKET_FE", "Bug", "In Progress", "It is wrong"))
        self.assertEqual(rules.assignee(fields), me)  # one of several is enough
        self.assertEqual([by_run(c, me) for c in comments_of(fields)], [True, False])
        self.assertTrue(rules.reopened(fields, "In Review", me))
        self.assertEqual(Issue("MARKET_FE-12", fields, "bug", me=me).comments, [("sara", "Still wrong")])

    def test_its_pictures_are_read_without_the_token(self):
        client = self.hub()
        (shot,) = client.get_issue("MARKET_FE-12")["fields"]["attachment"]
        self.assertEqual(shot["filename"], "shot.png")
        with mock.patch.object(tracker, "download", return_value=b"png") as download:
            client.attachment(shot["id"], 100)
        self.assertEqual(download.call_args.args[:2],
                         ("https://private-user-images.githubusercontent.com/1/shot.png?jwt=a&b=c", {"Accept": "*/*"}))

    def test_a_pull_request_is_no_issue(self):
        with self.assertRaises(HTTPError):
            self.hub({"pull_request": {"url": "x"}}).get_issue("MARKET_FE-12")

    def test_statuses_are_labels(self):
        client = self.hub()
        self.assertEqual(client.project_statuses("MARKET_FE"), ["Open", "In Progress", "In Review", "Closed"])
        self.assertEqual(client.move_along("MARKET_FE-12", ["In Review"]), ("In Review", ["In Review"]))
        self.assertEqual((self.sent("POST")[0][1], self.sent("DELETE")[0][0].rsplit("/", 1)[1], self.sent("PATCH")),
                         ({"labels": ["status: In Review"]}, "status%3A%20In%20Progress", []))
        client.transition("MARKET_FE-12", "Closed")
        self.assertEqual(self.sent("PATCH")[0][1], {"state": "closed"})

    def test_new_assignments(self):
        found = self.hub().search(MINE, [])
        self.assertEqual([i["key"] for i in found], ["MARKET_FE-12"])  # not its pull requests
        url = next(url for url, _ in self.sent("GET") if "/issues?" in url)
        self.assertIn("assignee=majid", url)
        self.assertIn("since=20", url)

    def test_questions_mention_who_reported_it(self):
        self.hub().comment("MARKET_FE-12", rules.questions_comment(["Which?"], "github/github.com/8"))
        self.assertTrue(self.sent("POST")[0][1]["body"].startswith("@sara Before I start"))
        self.hub().comment("MARKET_FE-12", rules.questions_comment(["Which?"], "gitlab/gitlab.com/8"))  # nobody of this host
        self.assertTrue(self.sent("POST")[0][1]["body"].startswith("Before I start"))

    def test_who_is_a_member(self):
        for answer, member in (({"state": "active"}, True), ({"state": "pending"}, False), (HTTPError("no", 404), False)):
            client = self.client(HUB, {("GET", "/user/memberships/orgs/acme"): answer, ("GET", "/user/emails"): [],
                                       ("GET", "/user"): {"id": 7, "login": "majid"}})
            self.assertEqual(client.is_member(), member)

    def test_only_a_verified_email_counts(self):
        client = self.client(HUB, {("GET", "/user/emails"): [{"email": "boss@acme.com", "primary": True, "verified": False}],
                                   ("GET", "/user"): {"id": 7, "login": "majid", "email": "boss@acme.com"}})
        self.assertEqual(client.myself(), {"accountId": "github/github.com/7", "displayName": "majid", "emailAddress": ""})


class GitLabIssuesTest(Clients):
    def test_an_issue_and_its_moves(self):
        issue = {"iid": 3, "title": "T", "description": "see /uploads/" + "a" * 32 + "/shot.png", "state": "opened",
                 "labels": ["status::Doing"],
                 "assignees": [{"id": 7, "name": "Majid"}], "author": {"id": 8, "name": "Sara"}}
        client = self.client(sites.Tracker("gitlab", "gitlab.com", "acme/shop"), {
            ("GET", "/notes"): [{"body": "second", "author": {"id": 8}}, {"body": "x", "system": True},
                                {"body": "first", "author": {"id": 8}}],
            ("GET", "/labels"): [{"name": "status::Doing"}, {"name": "status::Review"}], ("GET", "/issues/3"): issue,
            ("GET", "/user"): {"id": 7, "username": "majid", "email": "m@x"}, ("PUT", "/issues/3"): {}})
        fields = client.get_issue("APP-3")["fields"]
        self.assertEqual(([c.body for c in comments_of(fields)], fields["status"]["name"], fields["attachment"][0]["filename"]),
                         (["first", "second"], "Doing", "shot.png"))
        self.assertIn("/projects/acme%2Fshop%2Fapp/issues/3", self.sent("GET")[0][0])
        client.transition("APP-3", "Review")
        self.assertEqual(self.sent("PUT")[0][1], {"add_labels": "status::Review", "remove_labels": "status::Doing"})
        self.assertEqual(client.myself()["emailAddress"], "")  # not confirmed


class GiteaIssuesTest(Clients):
    def test_labels_by_their_numbers_and_files_of_its_own_host_only(self):
        issue = {"number": 3, "title": "T", "state": "open", "labels": [{"name": "status/Doing", "id": 1}],
                 "user": {"id": 8, "login": "sara"},
                 "assets": [{"name": "a.png", "browser_download_url": "https://codeberg.org/attachments/1"},
                            {"name": "b.png", "browser_download_url": "https://evil.com/1"}]}
        client = self.client(sites.Tracker("gitea", "codeberg.org", "acme"), {
            ("GET", "/comments"): [], ("GET", "/labels"): [{"name": "status/Doing", "id": 1}, {"name": "status/Review", "id": 2}],
            ("GET", "/issues/3"): issue, ("GET", "/user"): {"id": 7, "login": "majid"}, ("POST", "/labels"): {},
            ("DELETE", "/labels/1"): {}})
        self.assertEqual([a["filename"] for a in client.get_issue("APP-3")["fields"]["attachment"]], ["a.png"])
        client.transition("APP-3", "Review")
        self.assertEqual((self.sent("POST")[0][1], len(self.sent("DELETE"))), ({"labels": [2]}, 1))


class LinearTest(Clients):
    ISSUE = {"id": "uuid", "identifier": "ENG-3", "title": "T", "description": "", "priorityLabel": "Urgent",
             "updatedAt": "2026-01-02T03:04:05.678Z",
             "assignee": {"id": "u7", "displayName": "majid"}, "creator": None, "state": {"name": "Done", "type": "completed"},
             "labels": {"nodes": [{"name": "Bug"}]}, "comments": {"nodes": []}}

    def linear(self, *answers):
        self.asked = []
        client = self.client(sites.Tracker("linear", "linear.app", "acme"), {})
        left = list(answers)

        def ask(method, url, headers, body=None, label=""):
            self.asked.append(body)
            return left.pop(0)
        patch = mock.patch("shadowdev.clients.linear.request_json", ask)
        patch.start()
        self.addCleanup(patch.stop)
        return client

    def test_an_issue(self):
        fields = self.linear({"data": {"issue": self.ISSUE}}).get_issue("ENG-3")["fields"]
        self.assertEqual((fields["issuetype"]["name"], fields["status"], rules.urgency(fields), rules.assignee(fields), fields["reporter"]),
                         ("Bug", {"name": "Done", "statusCategory": {"key": "done"}}, 4, "linear/linear.app/u7", None))

    def test_errors(self):
        for answer, status in (({"errors": [{"message": "Entity not found: Issue"}]}, 404),
                               ({"data": {"issue": {**self.ISSUE, "identifier": "OPS-3"}}}, 404),
                               ({"errors": [{"message": "x", "extensions": {"code": "AUTHENTICATION_ERROR"}}]}, 401)):
            with self.subTest(status), self.assertRaises(HTTPError) as caught:
                self.linear(answer).get_issue("ENG-3")
            self.assertEqual(caught.exception.status, status)

    def test_new_assignments_are_asked_with_variables(self):
        client = self.linear({"data": {"issues": {"nodes": [self.ISSUE]}}})
        self.assertEqual([i["key"] for i in client.search(sites.Query("", ["ENG"], mine=True, minutes=5), [])], ["ENG-3"])
        wanted = self.asked[0]["variables"]["f"]
        self.assertEqual((wanted["team"], wanted["assignee"]), ({"key": {"in": ["ENG"]}}, {"isMe": {"eq": True}}))

    def test_a_member_of_another_workspace(self):
        me = {"id": "u7", "displayName": "majid", "name": "Majid", "email": "m@x", "organization": {"urlKey": "other"}}
        self.assertFalse(self.linear({"data": {"viewer": me}}).is_member())


class AzureBoardsTest(Clients):
    ITEM = {"id": 12, "fields": {"System.Title": "T", "System.Description": "<div>It is <b>wrong</b></div>", "System.State": "Active",
                                 "System.WorkItemType": "User Story", "System.TeamProject": "Web Shop", "System.AssignedTo": {"id": "g7"},
                                 "Microsoft.VSTS.Common.Priority": 1, "System.ChangedDate": "2026-01-02T03:04:05.67Z"},
            "relations": [{"rel": "AttachedFile", "url": "https://dev.azure.com/acme/_apis/wit/attachments/1",
                           "attributes": {"name": "a.png"}},
                          {"rel": "AttachedFile", "url": "https://evil.com/1", "attributes": {"name": "b.png"}}]}

    def boards(self):
        return self.client(sites.Tracker("azure", "dev.azure.com", "acme"), {
            ("GET", "/states?"): {"value": [{"name": "Active", "category": "InProgress"}, {"name": "Closed", "category": "Completed"}]},
            ("GET", "/comments"): {"comments": [{"text": "<p>two</p>"}, {"text": "one"}]}, ("GET", "/workitems/12"): self.ITEM,
            ("POST", "/wiql"): {"workItems": [{"id": 12}]}, ("POST", "/workitemsbatch"): {"value": [self.ITEM]},
            ("POST", "/comments"): {}, ("PATCH", "/workitems/12"): {}})

    def test_a_work_item(self):
        fields = self.boards().get_issue("WEB_SP_SHOP-12")["fields"]
        self.assertEqual((fields["description"], fields["status"]["name"], [a["filename"] for a in fields["attachment"]],
                          rules.urgency(fields)),
                         ("It is wrong", "Active", ["a.png"], 4))
        self.assertEqual([c.body for c in comments_of(fields)], ["one", "two"])
        with self.assertRaises(HTTPError):  # its number, of another project
            self.boards().get_issue("OTHER-12")

    def test_moving_and_commenting(self):
        client = self.boards()
        self.assertEqual(client.move_along("WEB_SP_SHOP-12", ["Closed"]), ("Closed", ["Closed"]))
        self.assertEqual(self.sent("PATCH")[0][1], [{"op": "add", "path": "/fields/System.State", "value": "Closed"}])
        client.comment("WEB_SP_SHOP-12", "*Root cause:*\na < b")
        self.assertEqual(self.sent("POST")[0][1], {"text": "<b>Root cause:</b><br>a &lt; b"})

    def test_a_search(self):
        found = self.boards().search(sites.Query("", ["WEB_SP_SHOP"], mine=True, minutes=5), [])
        self.assertEqual([i["key"] for i in found], ["WEB_SP_SHOP-12"])
        self.assertIn("[System.TeamProject] IN ('web shop') AND [System.AssignedTo] = @Me", self.sent("POST")[0][1]["query"])


class GrantsTest(unittest.TestCase):
    APP = oauth.OAuthApp("github", "github.com", "id", "s3cret", "http://localhost:8080/oauth/jira/callback")

    def test_where_the_browser_goes(self):
        self.assertTrue(self.APP.authorize_url("st").startswith("https://github.com/login/oauth/authorize?client_id=id&"))
        self.assertNotIn("s3cret", self.APP.authorize_url("st") + repr(self.APP))

    def test_tokens(self):
        with mock.patch.object(oauth, "request_form", return_value={"access_token": "a"}) as sent:
            self.assertEqual(self.APP.exchange("c0de"), Tokens("a", "", oauth.NEVER))
        self.assertEqual(sent.call_args.args[1]["code"], "c0de")
        with mock.patch.object(oauth, "request_form", return_value={"access_token": "a", "refresh_token": "r2", "expires_in": 60}):
            self.assertEqual(self.APP.refresh("r1").refresh_token, "r2")
        with mock.patch.object(oauth, "request_form", return_value={"error": "bad_verification_code"}), self.assertRaises(HTTPError):
            self.APP.exchange("old")

    def test_a_site_taken_off_the_server_is_never_asked(self):
        with self.assertRaises(HTTPError):
            trackers.jira_client(mock.Mock(others={}), None, 1, "github:github.com/acme")

    def test_atlassian_never_hears_of_these_accounts(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = make_cfg(Path(tmp.name))
        users = UserRepository(Database(cfg.data_dir / "db", cfg.secret_key))
        site = [mock.Mock(cloud_id=HUB.cloud_id, url=HUB.url)]
        site[0].name = HUB.name
        uid = users.save_jira_account(None, "github/github.com/7", "Majid", "boss@acme.com", site, Tokens("a", "", 0))
        self.assertEqual((users.accounts_to_report(time.time() + 1, 9), users.jira_account_ids(), users.on_other_trackers()),
                         ([], [], {uid}))
        self.assertTrue(users.get(uid).is_admin(("boss@acme.com",)))
        other = users.save_jira_account(None, "gitea/git.acme.com/7", "X", "boss@acme.com", site, Tokens("a", "", 0))
        self.assertFalse(users.get(other).is_admin(("boss@acme.com",)))  # its server may not have checked the address


class ProjectTest(unittest.TestCase):
    def test_pages_and_json_hold_the_key(self):
        project = Project(1, "p", 1, HUB.cloud_id, HUB.url, frozenset({"MARKET_FE"}), None,
                          (Repo("fe", "acme/fe", "", "release/", None, None),))
        self.assertTrue(project.handles("MARKET_FE-12"))
        self.assertEqual(json.loads(json.dumps(MINE)), "jql")  # a query is its JQL


if __name__ == "__main__":
    unittest.main()
