"""Opening the page with a one-time link, sessions, and connecting accounts."""
import contextlib
import dataclasses
import io
import sqlite3
import time
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from shadowdev import __main__ as command
from shadowdev.clients import oauth
from shadowdev.clients.rest import HTTPError
from shadowdev.models import messenger, tracker
from shadowdev.services import accounts
from tests.helpers import HOME, OFFICE, add_developer
from tests.server_base import ME, ME_HOME, WebTest

SITE = "https://github.com/acme"


class CommandTest(WebTest):
    def run_command(self, *args) -> str:
        cfg, said = dataclasses.replace(self.cfg, port=self.port, public_url=f"http://localhost:{self.port}"), io.StringIO()
        with mock.patch.object(command, "load_config", return_value=cfg), mock.patch("sys.argv", ["shadowdev", *args]), \
                contextlib.redirect_stdout(said):
            command.main()
        return said.getvalue()

    def test_open_makes_a_link_that_signs_a_browser_in(self):
        link = urlsplit(self.run_command("open", "--print").strip())
        self.assertEqual((link.scheme, link.netloc, link.path), ("http", f"localhost:{self.port}", "/open"))
        self.assertEqual(self.request("GET", f"/open?{link.query}")[:2], (303, "/"))
        with mock.patch.object(command.webbrowser, "open") as browser:
            self.assertEqual(self.run_command("open"), "")
        self.assertIn("/open?key=", browser.call_args.args[0])

    def test_the_key_is_not_replaced_under_a_running_server(self):
        with self.assertRaisesRegex(SystemExit, "Stop the server first"):
            self.run_command("rotate-key")


class ClaudeTest(WebTest):
    def test_without_claude_code_its_accounts_are_refused_with_the_reason(self):
        self.sign_in()
        with mock.patch.object(accounts.shutil, "which", return_value=None):
            page = self.request("POST", "/claude", {"csrf": self.csrf(), "claude_token": "sk-ant-oat01-x"})[2]
        self.assertIn("Claude Code, which is not installed on this computer", page)
        self.assertEqual(self.me().claude_accounts, ())


class OpenTest(WebTest):
    def test_a_link_opens_the_page_once(self):
        page = self.request("GET", "/")[2]
        self.assertIn("make open", page)
        self.assertNotIn("csrf", page)
        link = f"/open?key={self.sessions.create_link()}"
        self.assertEqual(self.request("GET", link)[:2], (303, "/"))
        self.assertTrue(any("shadowdev_session=" in c and "HttpOnly; SameSite=Lax" in c for c in self.set_cookies))
        self.assertIn("connect an issue tracker", self.request("GET", "/")[2])  # a new one: what to do first
        self.assertEqual(self.users.ids(), [self.users.owner()])
        self.cookies.clear()
        for bad in (link, "/open?key=", "/open?key=guess", "/open"):
            status, _, page = self.request("GET", bad)
            self.assertEqual(status, 400)
            self.assertIn("used already, or is too old", page)
            self.assertEqual(self.cookies, {})

    def test_an_old_link_opens_nothing(self):
        link = f"/open?key={self.sessions.create_link()}"
        with sqlite3.connect(self.cfg.data_dir / "shadowdev.db") as db:
            db.execute("UPDATE links SET expires = ?", (time.time() - 1,))
        self.assertEqual(self.request("GET", link)[0], 400)

    def test_only_on_this_computer(self):
        # Through a tunnel (PUBLIC_URL), or another site's name pointed at this machine: no page, with any cookie.
        self.sign_in()
        csrf, link = self.csrf(), f"/open?key={self.sessions.create_link()}"
        for host in ("shadowdev.example.com", "evil.example:8080", "localhost.evil.example", "", "10.0.0.5:8080"):
            with self.subTest(host):
                self.assertNotIn("csrf", self.request("GET", "/", headers={"Host": host})[2])
                self.assertEqual(self.request("GET", "/runs", headers={"Host": host})[0], 401)
                self.assertEqual(self.request("GET", link, headers={"Host": host})[0], 400)
                self.request("POST", "/pause", {"csrf": csrf}, {"Host": host})
                self.assertFalse(self.me().paused)
        for host in ("localhost:8080", "127.0.0.1", "LOCALHOST"):
            self.assertEqual(self.request("GET", "/runs", headers={"Host": host})[0], 200, host)

    def test_a_new_link_ends_the_browsers_previous_session(self):
        self.sign_in()
        old = self.cookies["shadowdev_session"]
        self.sign_in()
        self.assertNotEqual(self.cookies["shadowdev_session"], old)
        self.cookies["shadowdev_session"] = old  # what the old cookie would still send
        self.assertEqual(self.request("GET", "/runs")[0], 401)

    def test_using_shadowdev_renews_the_session_but_the_pages_own_refresh_does_not(self):
        self.sign_in()
        token = self.cookies["shadowdev_session"]

        def age(days_left):
            with sqlite3.connect(self.cfg.data_dir / "shadowdev.db") as db:
                db.execute("UPDATE sessions SET expires = ?", (time.time() + days_left * 86400,))

        self.request("GET", "/")
        self.assertEqual(self.set_cookies, [])  # opened just now: nothing to renew
        age(2)
        self.assertEqual(self.request("GET", "/runs")[0], 200)
        self.assertEqual(self.set_cookies, [])  # an open tab alone does not keep the session alive
        self.request("GET", "/")
        self.assertIn(f"shadowdev_session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=7776000", self.set_cookies[0])
        self.request("GET", "/")
        self.assertEqual(self.set_cookies, [])  # renewed: the full time again
        age(-1)
        self.assertEqual(self.request("GET", "/runs")[0], 401)


class ConnectTest(WebTest):
    """Issue tracker and chat accounts."""

    def connect(self, kind="jira", site=OFFICE.url, email="majid@example.com", token="api tok\nen"):
        status, location, page = self.request("POST", "/jira", {"csrf": self.csrf(), "tracker": kind, "tracker_site": site,
                                                                "tracker_email": email, "tracker_token": token})
        return location if status == 303 else page

    def test_jira_by_email_and_token(self):
        self.sign_in()
        self.users.remove_jira_account(self.users.owner(), self.me().jira_accounts[0].id)
        self.assertEqual(self.connect(), "/?ok=jira")
        user = self.me()
        self.assertEqual((user.display_name, user.email, list(user.sites)), ("Majid", "majid@example.com", [OFFICE.cloud_id]))
        self.assertEqual(self.users.jira_access(user.jira_accounts[0].id, OFFICE.cloud_id),
                         (OFFICE.url, "majid@example.com:apitoken", False))
        page = self.request("GET", "/?tab=accounts")[2]
        self.assertNotIn("apitoken", page)
        # Another site of the same account adds to it; another account is a second one.
        self.connect(site=HOME.url)
        self.assertEqual(set(self.me().sites), {OFFICE.cloud_id, HOME.cloud_id})
        self.me_jira = {**self.me_jira, "accountId": ME_HOME}
        self.connect(site=HOME.url)
        self.assertEqual(len(self.me().jira_accounts), 2)

    def test_a_token_with_scopes_goes_to_the_api_address(self):
        self.sign_in()
        from shadowdev.clients import atlassian
        site_only = mock.Mock(myself=mock.Mock(side_effect=HTTPError("no", 401)))
        atlassian.jira.side_effect = lambda url, cloud_id, token, scoped, *_: self.jira if scoped else site_only
        self.assertEqual(self.connect(), "/?ok=jira")
        self.assertTrue(self.users.jira_access(self.me().jira_accounts[0].id, OFFICE.cloud_id)[2])

    def test_what_is_refused(self):
        self.sign_in()
        self.assertIn("Jira site: its address", self.connect(site="https://evil.example"))
        self.assertIn("needs the email address", self.connect(email="majid"))
        self.assertIn("Paste an API token", self.connect(token=" "))
        self.assertIn("one of the issue trackers", self.connect(kind="evil"))
        self.assertIn("organization, group, workspace", self.connect(kind="github", site="https://evil.example/acme"))
        self.jira.myself.side_effect = HTTPError("no", 401)
        self.assertIn("did not accept this token", self.connect())
        self.jira.myself.side_effect = lambda: {**self.me_jira, "accountType": "app"}
        self.assertIn("a person&#x27;s Atlassian account", self.connect())
        self.request("POST", "/jira", {"csrf": "forged", "tracker": "jira"})
        self.assertEqual(len(self.me().jira_accounts), 1)

    def test_someone_elses_account_is_refused(self):
        add_developer(self.users, "acc-sara")
        self.sign_in()
        self.me_jira = {"accountId": "acc-sara", "displayName": "Sara", "accountType": "atlassian"}
        self.assertIn("belongs to someone else", self.connect())
        self.assertEqual(len(self.me().jira_accounts), 1)

    def on_github(self, member: bool = True):
        site = tracker.Tracker("github", "github.com", "acme")
        self.addCleanup(tracker.use, [])
        client = mock.Mock(is_member=lambda: member, project_statuses=lambda key: ["Open", "In Progress", "Closed"])
        client.myself.return_value = {"accountId": "github/github.com/7", "displayName": "Majid", "emailAddress": "m@x"}
        for name in ("accounts.tracker_client", "projects.jira_client"):
            patch = mock.patch(f"shadowdev.services.{name}", return_value=client)
            patch.start()
            self.addCleanup(patch.stop)
        return site

    def test_another_tracker(self):
        site = self.on_github()
        self.sign_in()
        self.assertEqual(self.connect("github", "github.com/acme/", email=""), "/?ok=jira")
        user = self.me()
        self.assertEqual(set(user.sites), {OFFICE.cloud_id, site.cloud_id})
        self.assertIn("acme on GitHub", self.request("GET", "/?tab=accounts")[2])
        # A project of its repos, by their names: no Jira fields, statuses it has, and no webhook to set up.
        self.users.save_github(user.id, "gh", "tok", "majid", "Majid", "m@x")
        page = self.request("GET", "/project")[2]
        self.assertIn("Issue tracker", page)
        form = {"csrf": self.csrf(), "name": "web", "cloud_id": site.cloud_id, "jira_keys": "acme/market-fe",
                "repo_github": "acme/market-fe",
                "github_account_id": self.me().github_accounts[0].id, "jira_options": "1", "uses_sprints": "on"}
        status, location, page = self.request("POST", "/project/save", form)
        self.assertEqual(status, 303, page)
        (project,) = self.projects.on_sites([site.cloud_id])
        self.assertEqual((project.jira_projects, project.start_statuses, project.review_statuses), ({"MARKET_FE"}, *[("In Progress",)] * 2))
        self.assertEqual((project.uses_sprints, project.uses_fix_versions, project.status_rules), (False, False, ()))
        page = self.request("GET", f"/project?id={project.id}")[2]
        self.assertIn('value="market-fe"', page)
        self.assertNotIn("Jira webhook", page)
        # Its account is removed: the project stays, and its card says what it waits for.
        self.request("POST", "/jira/remove", {"csrf": self.csrf(), "jira_account_id": self.me().jira_accounts[1].id})
        self.assertIn("Connect an issue tracker account of github.com/acme", self.request("GET", "/?tab=projects")[2])
        self.assertEqual(self.request("GET", f"/project?id={project.id}")[0], 200)

    def test_a_tracker_site_of_other_people_is_refused(self):
        self.on_github(member=False)
        self.sign_in()
        self.assertIn("not a member of acme on GitHub", self.connect("github", SITE))
        self.assertIsNone(self.users.owner_of("github/github.com/7"))

    def test_teams(self):
        self.sign_in()
        self.assertIn("no app for Teams", self.request("POST", "/slack/teams", {"csrf": self.csrf()})[2])
        self.request("POST", "/server", {"csrf": self.csrf(), "TEAMS_APP": "cid:s3cret:acme.com"})
        page = self.request("POST", "/slack/teams", {"csrf": self.csrf()})[2]
        self.assertIn("https://login.microsoftonline.com/acme.com/oauth2/v2.0/authorize?client_id=cid&amp;redirect_uri="
                      "http%3A%2F%2Flocalhost%3A8080%2Foauth%2Fcallback", page)
        self.assertNotIn("s3cret", page)
        state = self.cookies["shadowdev_oauth_state"]
        answer = {"access_token": "a", "refresh_token": "refresh", "expires_in": 60}
        with mock.patch.object(oauth, "request_form", return_value=answer) as sent, mock.patch.object(accounts, "messenger") as chat:
            chat().whoami.return_value = {"user_id": "U1", "team": "Microsoft Teams"}
            cookies = dict(self.cookies)
            self.assertIn("started elsewhere", self.request("GET", "/oauth/callback?code=c0de&state=forged")[2])
            self.cookies = {**cookies}
            self.assertIn("not granted", self.request("GET", "/oauth/callback?error=access_denied&state=x")[2])
            self.cookies = {"shadowdev_oauth_state": state}  # another browser
            self.assertEqual(self.request("GET", f"/oauth/callback?code=c0de&state={state}")[0], 400)
            sent.assert_not_called()
            self.cookies = cookies
            self.assertEqual(self.request("GET", f"/oauth/callback?code=c0de&state={state}")[1], "/?ok=slack")
        self.assertNotIn("shadowdev_oauth_state", self.cookies)  # one-time
        self.assertEqual((self.me().slacks[0].host, self.me().slacks[0].token), ("teams.microsoft.com", "refresh"))
        self.users.renew_slack("refresh", "refresh-2")
        self.assertEqual(self.me().slacks[0].token, "refresh-2")

    def test_several_chats(self):
        messenger.use(["chat.acme.com"])
        self.addCleanup(messenger.use, [])
        self.sign_in()
        self.users.save_slack(self.me().id, "xoxp-1", "U1", "acme")
        with mock.patch.object(accounts, "messenger") as chat:
            chat().whoami.return_value = {"user_id": "U1", "team": "chat.acme.com"}
            save = lambda host: self.request("POST", "/slack/mattermost", {
                "csrf": self.csrf(), "mattermost_host": host, "mattermost_token": "t"})
            self.assertIn("Choose one of your Mattermost servers", save("evil.com")[2])
            save("chat.acme.com")
        self.assertEqual([a.where for a in self.me().slacks], ["Slack", "Mattermost (chat.acme.com)"])
        page = self.request("GET", "/?tab=accounts")[2]
        self.assertIn("Mattermost (chat.acme.com)", page)
        self.request("POST", "/slack/remove", {"csrf": self.csrf(), "slack_account_id": self.me().slacks[0].id})
        self.assertEqual([a.team for a in self.me().slacks], ["chat.acme.com"])
        self.assertIn("not connected", self.request("POST", "/slack/remove", {"csrf": self.csrf(), "slack_account_id": "99"})[2])

    def test_state_is_of_one_attempt(self):
        self.sign_in()
        self.request("POST", "/server", {"csrf": self.csrf(), "TEAMS_APP": "cid:s3cret:acme.com"})
        location = self.request("POST", "/slack/teams", {"csrf": self.csrf()})[2]
        state = parse_qs(urlsplit(location.split('id="continue" href="')[1].split('"')[0].replace("&amp;", "&")).query)["state"][0]
        self.assertEqual(state, self.cookies["shadowdev_oauth_state"])
        self.assertIsNotNone(self.users.owner_of(ME))
