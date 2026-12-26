"""Signing in with Jira, connecting accounts, and sessions."""
import sqlite3
import time
from unittest import mock
from urllib.parse import parse_qs, quote, urlsplit

from shadowdev.models import messenger, tracker
from shadowdev.models.tokens import Tokens
from shadowdev.models.user import Site
from shadowdev.services import accounts
from tests.helpers import OFFICE, add_developer
from tests.server_base import ME, WebTest


class SignInWebTest(WebTest):
    """Signing in with Jira, connecting accounts, and sessions."""

    def test_sign_in_with_jira_oauth(self):
        page = self.request("GET", "/")[2]
        self.assertIn(f'href="{self.cfg.public_url}/login/jira"', page)

        # The button sends the browser to Atlassian with a one-time state, also kept in a cookie.
        status, location, _ = self.request("GET", "/login/jira")
        self.assertTrue(location.startswith("https://auth.atlassian.com/authorize?state="))
        state = parse_qs(urlsplit(location).query)["state"][0]
        self.assertEqual(self.cookies["shadowdev_oauth_state"], f"signin.{state}")

        # A callback with someone else's state, or a refusal, signs nobody in.
        self.assertIn("expired or was started elsewhere",
                      self.request("GET", "/oauth/jira/callback?code=c0de&state=forged")[2])
        self.assertIn("not granted", self.request("GET", "/oauth/jira/callback?error=access_denied&state=x")[2])
        self.oauth.exchange.assert_not_called()

        status, location, _ = self.sign_in()
        self.assertEqual((status, location), (303, self.cfg.public_url + "/"))
        self.oauth.exchange.assert_called_once_with("c0de")
        self.assertTrue(any("shadowdev_session=" in c and "HttpOnly; SameSite=Lax" in c for c in self.set_cookies))
        self.assertNotIn("shadowdev_oauth_state", self.cookies)  # one-time
        user = self.me()
        self.assertEqual((user.display_name, user.email, list(user.sites)), ("Majid", "majid@example.com", [OFFICE.cloud_id]))
        self.assertEqual(self.users.jira_tokens(user.jira_accounts[0].id).refresh_token, "refresh-1")
        self.assertIn("Signed in as Majid (majid@example.com)", self.request("GET", "/")[2])

    def test_a_new_sign_in_ends_the_browsers_previous_session(self):
        self.sign_in()
        old = self.cookies["shadowdev_session"]
        self.sign_in()  # the same browser signs in again
        self.assertNotEqual(self.cookies["shadowdev_session"], old)
        self.cookies["shadowdev_session"] = old  # what the old cookie would still send
        self.assertEqual(self.request("GET", "/runs")[0], 401)

    def test_sign_in_needs_a_site_this_server_allows(self):
        self.oauth.sites.return_value = [Site("x", "https://someone-else.atlassian.net", "x")]
        self.assertIn("None of the Jira sites you granted is enabled", self.sign_in()[2])
        self.assertIsNone(self.users.owner_of(ME))

    def on_github(self, member: bool = True):
        """A server whose developers may also sign in with GitHub; what its app answers."""
        site, app = tracker.Tracker("github", "github.com", "acme"), mock.Mock()
        tracker.use([site])
        self.addCleanup(tracker.use, [])
        app.authorize_url.side_effect = lambda state: f"https://github.com/login/oauth/authorize?state={state}"
        app.exchange.return_value = Tokens("gho", "", 4e9)
        self.oauth.others = {"github.com": app}
        client = mock.Mock(is_member=lambda: member, project_statuses=lambda key: ["Open", "In Progress", "Closed"])
        client.myself.return_value = {"accountId": "github/github.com/7", "displayName": "Majid", "emailAddress": "m@x"}
        for name in ("accounts.tracker_client", "projects.jira_client"):
            patch = mock.patch(f"shadowdev.services.{name}", return_value=client)
            patch.start()
            self.addCleanup(patch.stop)
        return site

    def test_sign_in_with_another_tracker(self):
        site = self.on_github()
        self.assertIn("Sign in with acme on GitHub", self.request("GET", "/")[2])
        location = self.request("GET", "/login/jira?site=" + quote(site.cloud_id, safe=""))[1]
        self.assertTrue(location.startswith("https://github.com/"))
        self.assertEqual(self.oauth_round_trip(location)[:2], (303, self.cfg.public_url + "/"))
        self.oauth.exchange.assert_not_called()  # the code went to GitHub, not to Atlassian
        user = self.users.get(self.users.owner_of("github/github.com/7"))
        self.assertEqual(list(user.sites), [site.cloud_id])
        # A project of its repos, by their names: no Jira fields, statuses it has, and no webhook to set up.
        self.users.save_github(user.id, "gh", "tok", "majid", "Majid", "m@x")
        page = self.request("GET", "/project")[2]
        self.assertIn("Issue tracker", page)
        form = {"csrf": self.csrf(), "name": "web", "cloud_id": site.cloud_id, "jira_keys": "acme/market-fe",
                "repo_github": "acme/market-fe",
                "github_account_id": self.users.get(user.id).github_accounts[0].id, "jira_options": "1", "uses_sprints": "on"}
        status, location, page = self.request("POST", "/project/save", form)
        self.assertEqual(status, 303, page)
        (project,) = self.projects.on_sites([site.cloud_id])
        self.assertEqual((project.jira_projects, project.start_statuses, project.review_statuses), ({"MARKET_FE"}, *[("In Progress",)] * 2))
        self.assertEqual((project.uses_sprints, project.uses_fix_versions, project.status_rules), (False, False, ()))
        page = self.request("GET", f"/project?id={project.id}")[2]
        self.assertIn('value="market-fe"', page)
        self.assertNotIn("Jira webhook", page)

    def test_only_the_organization_s_people_sign_in(self):
        site = self.on_github(member=False)
        location = self.request("GET", "/login/jira?site=" + quote(site.cloud_id, safe=""))[1]
        self.assertIn("not a member of acme on GitHub", self.oauth_round_trip(location)[2])
        self.assertIsNone(self.users.owner_of("github/github.com/7"))

    def test_an_unknown_tracker_is_jira(self):
        self.assertTrue(self.request("GET", "/login/jira?site=github:github.com%2Fevil")[1].startswith("https://auth.atlassian.com/"))

    def test_connecting_teams(self):
        self.sign_in()
        self.assertIn("no app for Teams", self.request("POST", "/slack/teams", {"csrf": self.csrf()})[2])
        app = mock.Mock()
        app.authorize_url.side_effect = lambda state: f"https://login.microsoftonline.com/?state={state}"
        app.exchange.return_value = Tokens("a", "refresh", 4e9)
        self.oauth.others = {"teams.microsoft.com": app}
        self.request("POST", "/slack/teams", {"csrf": "forged"})
        app.authorize_url.assert_not_called()
        self.request("POST", "/slack/teams", {"csrf": self.csrf()})
        state = self.cookies["shadowdev_oauth_state"].split(".")[1]
        with mock.patch.object(accounts, "messenger") as chat:
            chat().whoami.return_value = {"user_id": "U1", "team": "Microsoft Teams"}
            self.assertIn("ok=slack", self.request("GET", f"/oauth/jira/callback?code=c0de&state={state}")[1])
        self.assertEqual((self.me().slack.host, self.me().slack.token), ("teams.microsoft.com", "refresh"))
        self.users.renew_slack("refresh", "refresh-2")
        self.assertEqual(self.me().slack.token, "refresh-2")

    def test_connecting_mattermost(self):
        messenger.use(["chat.acme.com"])
        self.addCleanup(messenger.use, [])
        self.sign_in()
        with mock.patch.object(accounts, "messenger") as chat:
            chat().whoami.return_value = {"user_id": "U1", "team": "chat.acme.com"}
            save = lambda host: self.request("POST", "/slack/mattermost", {
                "csrf": self.csrf(), "mattermost_host": host, "mattermost_token": "t"})
            self.assertIn("Choose a Mattermost server", save("evil.com")[2])
            save("chat.acme.com")
        self.assertEqual(self.me().slack.where, "Mattermost (chat.acme.com)")
        self.assertIn("Mattermost (chat.acme.com)", self.request("GET", "/?tab=accounts")[2])

    def test_connecting_another_developers_jira_account_is_refused(self):
        add_developer(self.users, "acc-sara")
        self.sign_in()
        location = self.connect()
        self.me_jira = {"accountId": "acc-sara", "displayName": "Sara", "accountType": "atlassian"}
        self.assertIn("already connected to another ShadowDev account", self.oauth_round_trip(location)[2])
        self.assertEqual(len(self.me().jira_accounts), 1)
        # Connecting needs a signed-in browser: a "connect" state without a session signs nobody in.
        self.cookies.pop("shadowdev_session")
        self.cookies["shadowdev_oauth_state"] = "connect.abc"
        self.assertIn("expired or was started elsewhere", self.request("GET", "/oauth/jira/callback?code=c&state=abc")[2])

    def test_using_shadowdev_renews_the_session_but_the_pages_own_refresh_does_not(self):
        self.sign_in()
        token = self.cookies["shadowdev_session"]

        def age(days_left):
            with sqlite3.connect(self.cfg.data_dir / "shadowdev.db") as db:
                db.execute("UPDATE sessions SET expires = ?", (time.time() + days_left * 86400,))

        self.request("GET", "/")
        self.assertEqual(self.set_cookies, [])  # signed in just now: nothing to renew
        age(2)
        self.assertEqual(self.request("GET", "/runs")[0], 200)
        self.assertEqual(self.set_cookies, [])  # an open tab alone does not keep the session alive
        self.request("GET", "/")
        self.assertIn(f"shadowdev_session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800", self.set_cookies[0])
        self.request("GET", "/")
        self.assertEqual(self.set_cookies, [])  # renewed: a full week again
        age(2)
        self.request("POST", "/logout", {"csrf": self.csrf()})  # (csrf() renewed it) signing out still wins
        self.assertNotIn("shadowdev_session", self.cookies)
        age(-1)
        self.cookies["shadowdev_session"] = token
        self.assertEqual(self.request("GET", "/runs")[0], 401)
