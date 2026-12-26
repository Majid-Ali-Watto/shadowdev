import hashlib
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from cryptography.fernet import Fernet

from shadowdev.automation import verify
from shadowdev.models.run import PAGE_SIZE, RunFilter
from shadowdev.models.tokens import Tokens
from shadowdev.models.user import Subscription
from shadowdev.repositories import baselines as baselines_repository
from shadowdev.repositories import runs as runs_repository
from shadowdev.repositories.baselines import BaselineRepository
from shadowdev.repositories.database import Database
from shadowdev.repositories.projects import ProjectRepository, Taken
from shadowdev.repositories.runs import RunRepository
from shadowdev.repositories.sessions import SessionRepository
from shadowdev.repositories.users import AccountInUse, UserRepository
from tests.helpers import HOME, OFFICE, add_developer, add_project, join, repo


class RepositoriesTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "data" / "shadowdev.db"
        self.key = Fernet.generate_key().decode()
        db = Database(self.path, self.key)
        self.users, self.sessions, self.runs = UserRepository(db), SessionRepository(db), RunRepository(db)
        self.projects = ProjectRepository(db)
        self.me = self.users.save_jira_account(None, "acc-1", "Majid", "m@x", [OFFICE],
                                               Tokens("jira-access-token", "jira-refresh-token", 123.0))

    def test_upgrade_to_19_keeps_what_relied_on_the_old_defaults(self):
        add_developer(self.users, "acc-1", user_id=self.me)
        old = add_project(self.projects, self.me, "market", ["MAR"])
        join(self.users, self.me, old, "acc-1")
        with closing(sqlite3.connect(self.path)) as conn, conn:  # as schema 18 left them
            conn.execute("UPDATE projects SET status_rules = NULL")
            conn.execute("UPDATE subscriptions SET settings = '{\"auto_sprint\": false}'")
            conn.execute("ALTER TABLE projects DROP COLUMN fix_version_pick")
            conn.execute("PRAGMA user_version = 18")
        db = Database(self.path, self.key)
        project = ProjectRepository(db).get(old.id)
        self.assertEqual([str(r) for r in project.status_rules],
                         ["Ready for Release -> Done: root cause, fix version, parent, original estimate, logged time"])
        self.assertEqual((project.fix_version_pick, project.uses_sprints, project.bug_types), ("highest", True, ("Bug",)))
        settings = UserRepository(db).get(self.me).subscriptions[old.id].settings
        self.assertEqual((settings.auto_statuses, settings.auto_sprint), ("To Do, Backlog, Ready for Pickup, Reopened", False))
        # A project added since gets the defaults that fit any team.
        new = add_project(ProjectRepository(db), self.me, "ops", ["OPS"])
        self.assertEqual((new.status_rules, new.fix_version_pick), ((), "next"))
        Database(self.path, self.key)  # opening again changes nothing
        self.assertEqual(ProjectRepository(db).get(new.id).status_rules, ())

    def test_baselines_outlive_a_restart_without_their_output(self):
        store = BaselineRepository(Database(self.path, self.key))
        before, after = verify.Baselines(), verify.Baselines()  # the server, then the server restarted
        before.use(store)
        after.use(store)
        c = mock.Mock(base_commit="abc123", label="MAR-1", base="main")
        c.repo.configure_mock(github="acme/fe", setup=None, test="npm test", name="fe")
        measured = verify.TestRun(False, "  File calc.py, line 3: return a - b", {"unit.xml"}, {"unit: calc :: test_add"})
        with mock.patch.object(verify, "measure_baseline", return_value=measured) as measure:
            before.get(c, Path("/nowhere"), None)
            again = after.get(c, Path("/nowhere"), None)
        measure.assert_called_once()
        self.assertEqual((again.ok, again.reports, again.failures, again.output),
                         (False, {"unit.xml"}, {"unit: calc :: test_add"}, ""))
        with closing(sqlite3.connect(self.path)) as conn:
            stored = conn.execute("SELECT result FROM baselines").fetchone()[0]
        self.assertNotIn("calc.py, line", stored)  # results only: never output, nor code
        for n in range(baselines_repository.KEPT + 5):
            store.save(f"k{n}", {"ok": True, "reports": [], "failures": []})
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM baselines").fetchone()[0], baselines_repository.KEPT)
        self.assertIsNone(store.load("k0"))  # the least recently used went

    def test_tokens_are_encrypted_at_rest(self):
        self.users.save_github(self.me, "office", "github-secret-token", "majid", "Majid", "m@x")
        self.users.save_claude(self.me, "office", "sk-ant-oat01-secret", "k1")
        project = add_project(self.projects, self.me, "market", ["MAR"])
        raw = b"".join(p.read_bytes() for p in self.path.parent.iterdir())
        for secret in (b"jira-access-token", b"jira-refresh-token", b"github-secret-token", b"sk-ant-oat01-secret",
                       self.projects.webhook_secret(project.id).encode()):
            self.assertNotIn(secret, raw)
        user = self.users.get(self.me)
        self.assertEqual((user.github_accounts[0].token, user.claude_accounts[0].token),
                         ("github-secret-token", "sk-ant-oat01-secret"))
        jira_id = user.jira_accounts[0].id
        self.assertEqual(self.users.jira_tokens(jira_id), Tokens("jira-access-token", "jira-refresh-token", 123.0))
        self.users.save_jira_tokens(jira_id, Tokens("a2", "r2", 456.0))
        self.assertEqual(self.users.jira_tokens(jira_id), Tokens("a2", "r2", 456.0))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        with self.assertRaisesRegex(RuntimeError, "SECRET_KEY changed"):
            UserRepository(Database(self.path, Fernet.generate_key().decode())).get(self.me)

    def test_one_developer_with_personal_and_office_accounts(self):
        # Office Jira (signed in), personal Jira connected to the same developer; one of each GitHub and Claude.
        self.assertEqual(self.users.save_jira_account(self.me, "acc-home", "Majid (home)", "", [HOME], Tokens("a", "r", 0)),
                         self.me)
        self.users.save_github(self.me, "office", "t1", "majid-office", "Majid", "m@office")
        self.users.save_github(self.me, "personal", "t2", "majid", "Majid", "m@home")
        self.users.save_claude(self.me, "office", "sk-ant-oat01-a", "k-office")
        self.users.save_claude(self.me, "personal", "sk-ant-api03-b", "k-home")
        user = self.users.get(self.me)
        self.assertEqual(set(user.sites), {OFFICE.cloud_id, HOME.cloud_id})
        self.assertEqual([g.label for g in user.github_accounts], ["office", "personal"])
        # Signing in with either Jira account is the same developer; another developer can't take one.
        self.assertEqual(self.users.save_jira_account(None, "acc-home", "Majid", "", [HOME], Tokens("a", "r", 0)), self.me)
        other = add_developer(self.users, "acc-sara")
        with self.assertRaises(AccountInUse):
            self.users.save_jira_account(other, "acc-home", "x", "", [HOME], Tokens("a", "r", 0))
        # A token for a login (GitHub) or a label (Claude) already there replaces it, keeping the config dir.
        self.users.save_github(self.me, "office", "t3", "majid-office", "Majid", "m@office")
        self.users.save_claude(self.me, "office", "sk-ant-oat01-c", "ignored")
        user = self.users.get(self.me)
        self.assertEqual([g.token for g in user.github_accounts], ["t3", "t2"])
        self.assertEqual([(c.token, c.config_key) for c in user.claude_accounts][0], ("sk-ant-oat01-c", "k-office"))

        # Office project with office accounts, personal project with personal ones: both runnable.
        work = add_project(self.projects, self.me, "market", ["MAR"])
        home = add_project(self.projects, self.me, "side", ["MAR"], site=HOME)  # same key, other site
        jira = {a.account_id: a.id for a in user.jira_accounts}
        gh = {g.label: g.id for g in user.github_accounts}
        cl = {c.label: c.id for c in user.claude_accounts}
        self.users.subscriptions.subscribe(self.me, Subscription(work.id, jira["acc-1"], gh["office"], cl["office"], "bugs",
                                                                 {"fe": "develop"}))
        self.users.subscriptions.subscribe(self.me, Subscription(home.id, jira["acc-home"], gh["personal"], cl["personal"], "all"))
        user = self.users.get(self.me)
        office, personal = user.actor(work.id), user.actor(home.id)
        self.assertEqual((office.jira_account_id, office.github.login, office.claude.label, office.mode, office.base_branches),
                         ("acc-1", "majid-office", "office", "bugs", {"fe": "develop"}))
        self.assertEqual((personal.jira_account_id, personal.github.login, personal.claude.label, personal.mode),
                         ("acc-home", "majid", "personal", "all"))
        self.assertEqual(self.projects.for_issue(HOME.cloud_id, "MAR-3").name, "side")
        self.assertEqual(self.projects.for_issue(OFFICE.cloud_id, "MAR-3").name, "market")

        # Removing an account: subscriptions lose it (and stop being runnable) but are kept.
        self.users.remove_github(self.me, gh["personal"])
        self.assertIsNone(self.users.get(self.me).actor(home.id))
        self.assertIn(home.id, self.users.get(self.me).subscriptions)
        # Removing a Jira account removes what ran with it; losing a site removes its subscriptions too.
        self.users.save_jira_account(None, "acc-1", "Majid", "m@x", [], Tokens("a", "r", 0))  # office no longer granted
        self.assertNotIn(work.id, self.users.get(self.me).subscriptions)
        self.users.remove_jira_account(self.me, jira["acc-home"])
        self.assertEqual(self.users.get(self.me).subscriptions, {})

    def test_projects_keys_are_unique_per_site_and_ownership_passes_on(self):
        project = add_project(self.projects, self.me, "market", ["MAR", "MARS"], repos=[repo("fe"), repo("be", test=None)])
        self.assertEqual((project.jira_projects, [r.name for r in project.repos], project.repos[1].test),
                         ({"MAR", "MARS"}, ["fe", "be"], None))
        with self.assertRaises(Taken) as taken:
            add_project(self.projects, self.me, "other", ["MARS"])
        self.assertEqual(taken.exception.what, "key")
        with self.assertRaises(Taken) as taken:
            add_project(self.projects, self.me, "market", ["NEW"])
        self.assertEqual(taken.exception.what, "name")
        self.users.save_jira_account(self.me, "acc-home", "Majid", "", [HOME], Tokens("a", "r", 0))
        self.assertEqual(add_project(self.projects, self.me, "market", ["MAR"], site=HOME).site_url, HOME.url)

        sara, omar = add_developer(self.users, "acc-sara"), add_developer(self.users, "acc-omar")
        join(self.users, omar, project, "acc-omar")
        join(self.users, sara, project, "acc-sara")
        lonely = add_project(self.projects, self.me, "lonely", ["LON"])
        self.users.delete(self.me)
        self.assertEqual(self.projects.get(project.id).owner_id, omar)  # joined first
        self.assertIsNone(self.projects.get(lonely.id))  # nobody else in it

    def test_sessions_runs_and_account_deletion(self):
        token = self.sessions.create(self.me)
        user_id, csrf = self.sessions.get(token)
        self.assertEqual(user_id, self.me)
        self.assertTrue(csrf)
        self.assertIsNone(self.sessions.get("forged"))
        # A session used a day or more after it was made gets a full week again; an expired one does not.
        expire_in = lambda days: sqlite3.connect(self.path).execute(
            "UPDATE sessions SET expires = ?", (time.time() + days * 86400,)).connection.commit()
        self.assertFalse(self.sessions.renew(token))
        expire_in(5)
        self.assertTrue(self.sessions.renew(token))
        self.assertFalse(self.sessions.renew(token))
        expire_in(-1)
        self.assertFalse(self.sessions.renew(token))
        self.assertIsNone(self.sessions.get(token))
        token = self.sessions.create(self.me)
        project = add_project(self.projects, self.me, "market", ["MAR"])
        running = self.runs.add("MAR-1", self.me, project.id, "market")
        self.runs.update(running, "running")
        queued = self.runs.add("MAR-2, MAR-3", self.me, project.id, "market")
        # After a restart: running ones failed, queued ones handed back to be queued again.
        self.assertEqual([r["id"] for r in self.runs.resume_after_restart()], [queued])
        self.assertEqual({r["id"]: r["status"] for r in self.runs.recent(self.me)}, {running: "failed", queued: "queued"})
        self.assertEqual(self.runs.recent(self.me)[0]["site_url"], OFFICE.url)
        # Old finished runs are dropped as new ones are added; unfinished ones never are.
        with mock.patch.object(runs_repository, "KEPT_RUNS", 3):
            for n in range(4, 8):
                self.runs.update(self.runs.add(f"MAR-{n}", self.me, project.id, "market"), "done")
        self.assertEqual([r["issue_key"] for r in self.runs.recent(self.me)], ["MAR-7", "MAR-6", "MAR-5", "MAR-2, MAR-3"])
        self.assertEqual(self.users.delete(self.me), [])
        self.assertIsNone(self.users.get(self.me))
        self.assertIsNone(self.sessions.get(token))
        self.assertEqual(self.runs.recent(self.me), [])

    def test_runs_are_searched_filtered_and_paged(self):
        market, side = (add_project(self.projects, self.me, name, [key]) for name, key in (("market", "MAR"), ("side", "SID")))
        other = add_developer(self.users, "acc-sara")
        add = lambda key, status, project=market, user=self.me, message="": self.runs.update(
            self.runs.add(key, user, project.id, project.name), status, message)
        for n in range(1, 46):  # MAR-1 … MAR-45: every third failed
            add(f"MAR-{n}", "failed" if n % 3 == 0 else "done", message=f"checkout {n}")
        add("SID-1", "running", side)
        add("acme/fe#12", "question", side, message="100% sure_not")
        add("MAR-99", "done", user=other, message="checkout")
        search = lambda **kw: self.runs.search(self.me, RunFilter(**kw))
        keys = lambda found: [r["issue_key"] for r in found.rows]

        everything = search()
        self.assertEqual((everything.total, everything.pages, len(everything.rows)), (47, 3, PAGE_SIZE))
        self.assertEqual(keys(everything)[:3], ["acme/fe#12", "SID-1", "MAR-45"])  # newest first
        self.assertEqual(everything.projects, ["market", "side"])
        third = search(page=3)
        self.assertEqual((third.filter.page, keys(third)[-1]), (3, "MAR-1"))
        self.assertEqual(search(page=9).filter.page, 3)  # past the last: the last
        # Search in the key, message and note; another developer's runs are never found.
        self.assertEqual(keys(search(text="MAR-4")), ["MAR-45", "MAR-44", "MAR-43", "MAR-42", "MAR-41", "MAR-40", "MAR-4"])
        self.assertEqual(search(text="checkout").total, 45)
        self.assertEqual(keys(search(text="100%")), ["acme/fe#12"])  # % and _ are found as themselves
        self.assertEqual(search(text="0_ s").total, 0)
        self.assertEqual(keys(search(text="0% sure_")), ["acme/fe#12"])
        # Filters, alone and together.
        self.assertEqual(search(status="failed").total, 15)
        self.assertEqual(keys(search(status="active")), ["SID-1"])
        self.assertEqual(keys(search(kind="pr")), ["acme/fe#12"])
        self.assertEqual(search(kind="issue").total, 46)
        self.assertEqual(keys(search(project="side")), ["acme/fe#12", "SID-1"])
        self.assertEqual(keys(search(project="side", kind="issue", status="active")), ["SID-1"])
        self.assertEqual(keys(search(status="failed", text="MAR-4")), ["MAR-45", "MAR-42"])
        empty = search(project="nope")
        self.assertEqual((empty.rows, empty.total, empty.pages, empty.filter.page), ([], 0, 1, 1))

    def test_run_filters_from_the_address_drop_what_they_dont_know(self):
        self.assertEqual(RunFilter.of("  MAR-1 ", "bogus", " side ", "x", "0"), RunFilter("MAR-1", "", "side", "", 1))
        self.assertEqual(RunFilter.of(page="2"), RunFilter(page=2))
        for page in ("-1", "x", "99999", ""):
            self.assertEqual(RunFilter.of(page=page).page, 1)
        self.assertEqual(len(RunFilter.of("x" * 500).text), 100)
        self.assertEqual(RunFilter.of("a&b", "failed", page="3").query(), "tab=recent&q=a%26b&status=failed&page=3")
        self.assertEqual(RunFilter(page=4).query(page=1), "tab=recent")

    def test_webhook_events_are_accepted_once(self):
        self.assertTrue(self.runs.first_time("e1", 1000, 0))
        self.assertFalse(self.runs.first_time("e1", 1000, 0))
        self.assertTrue(self.runs.first_time("e2", 5000, 2000))  # e1 is too old to be accepted again: forgotten
        self.assertTrue(self.runs.first_time("e1", 1000, 0))


V1_SCHEMA = """
CREATE TABLE users (account_id TEXT PRIMARY KEY, display_name TEXT NOT NULL, email TEXT NOT NULL DEFAULT '',
    jira_cloud_id TEXT NOT NULL, jira_access_token BLOB NOT NULL, jira_refresh_token BLOB NOT NULL, jira_expires REAL NOT NULL,
    github_login TEXT, github_token BLOB, git_name TEXT, git_email TEXT, claude_token BLOB,
    mode TEXT NOT NULL DEFAULT 'bugs', paused INTEGER NOT NULL DEFAULT 0);
CREATE TABLE subscriptions (account_id TEXT NOT NULL REFERENCES users ON DELETE CASCADE, project TEXT NOT NULL,
    base_branches TEXT NOT NULL DEFAULT '{}', PRIMARY KEY (account_id, project));
CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES users ON DELETE CASCADE,
    csrf TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE runs (id INTEGER PRIMARY KEY, issue_key TEXT NOT NULL, account_id TEXT NOT NULL REFERENCES users ON DELETE CASCADE,
    project TEXT NOT NULL, status TEXT NOT NULL, message TEXT NOT NULL DEFAULT '', updated REAL NOT NULL);
"""

PROJECT_FILE = '''jira_projects = ["MAR"]
root_cause_field = "customfield_10201"
start_statuses = ["To Do", "In Progress"]
[[repos]]
name = "fe"
github = "acme/market-place-fe"
description = "frontend"
setup = "npm ci"
test = "npm test"
'''


class MigrationTest(unittest.TestCase):
    """A v1 database (one site, one account of each per developer, project files) is carried over."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.path = self.dir / "data" / "shadowdev.db"
        self.path.parent.mkdir()
        self.key = Fernet.generate_key().decode()
        enc = Fernet(self.key).encrypt
        with sqlite3.connect(self.path) as db:
            db.executescript(V1_SCHEMA)
            db.execute("INSERT INTO users VALUES ('acc-majid', 'Majid', 'm@x', 'cloud-1', ?, ?, 99.0, 'majid', ?, "
                       "'Majid Ali', 'm@users.noreply', ?, 'all', 0)",
                       (enc(b"jira-a"), enc(b"jira-r"), enc(b"gh-tok"), enc(b"sk-ant-oat01-x")))
            db.execute("INSERT INTO users VALUES ('acc-sara', 'Sara', '', 'cloud-1', ?, ?, 0, NULL, NULL, NULL, NULL, NULL, "
                       "'bugs', 1)", (enc(b"a"), enc(b"r")))
            db.execute("INSERT INTO subscriptions VALUES ('acc-sara', 'marketplace', '{}')")
            db.execute("INSERT INTO subscriptions VALUES ('acc-majid', 'marketplace', ?)", (json.dumps({"fe": "develop"}),))
            db.execute("INSERT INTO subscriptions VALUES ('acc-majid', 'gone', '{}')")
            db.execute("INSERT INTO sessions VALUES ('h', 'acc-majid', 'c', 1e12)")
            db.execute("INSERT INTO runs VALUES (7, 'MAR-1', 'acc-majid', 'marketplace', 'done', 'ok', 1.0)")
        (self.dir / "projects").mkdir()
        (self.dir / "projects" / "marketplace.toml").write_text(PROJECT_FILE)

    def open(self) -> Database:
        return Database(self.path, self.key, self.dir / "projects", "https://acme.atlassian.net")

    def test_upgrade_keeps_developers_accounts_projects_and_history(self):
        db = self.open()
        users, projects, runs = UserRepository(db), ProjectRepository(db), RunRepository(db)
        majid_id = users.owner_of("acc-majid")
        majid = users.get(majid_id)
        self.assertEqual((majid.display_name, majid.paused), ("Majid", False))
        self.assertEqual(users.jira_tokens(majid.jira_accounts[0].id), Tokens("jira-a", "jira-r", 99.0))
        self.assertEqual(majid.jira_accounts[0].sites[0].url, "https://acme.atlassian.net")
        self.assertEqual((majid.github_accounts[0].login, majid.github_accounts[0].token, majid.github_accounts[0].git_name),
                         ("majid", "gh-tok", "Majid Ali"))
        # The Claude config dir v1 used for this developer, so its state is kept.
        self.assertEqual(majid.claude_accounts[0].config_key, hashlib.sha256(b"acc-majid").hexdigest()[:16])

        (market,) = projects.on_sites(["cloud-1"])
        self.assertEqual((market.name, market.jira_projects, market.root_cause_field, market.start_statuses),
                         ("marketplace", {"MAR"}, "customfield_10201", ("To Do", "In Progress")))
        self.assertEqual((market.repos[0].github, market.repos[0].setup), ("acme/market-place-fe", "npm ci"))
        sara_id = users.owner_of("acc-sara")
        self.assertEqual(market.owner_id, sara_id)  # its first subscriber
        self.assertTrue(projects.webhook_secret(market.id))

        actor = majid.actor(market.id)
        self.assertEqual((actor.mode, actor.base_branches, actor.github.login), ("all", {"fe": "develop"}, "majid"))
        sara = users.get(sara_id)
        self.assertTrue(sara.paused)
        self.assertIsNone(sara.actor(market.id))  # had not connected GitHub/Claude
        self.assertEqual(set(majid.subscriptions), {market.id})  # "gone" had no project file
        (run,) = runs.recent(majid_id)
        self.assertEqual((run["id"], run["issue_key"], run["project_id"], run["status"]), (7, "MAR-1", market.id, "done"))

        backup = self.path.with_name("shadowdev.db.v1-backup")
        self.assertTrue(backup.exists())
        self.open()  # opening again changes nothing
        self.assertEqual(len(UserRepository(self.open()).all()), 2)
        self.assertTrue(backup.exists())

        # The copy holds everyone's data as it was: it goes once it is a week old ...
        os.utime(backup, (time.time() - 8 * 86400,) * 2)
        self.open()
        self.assertFalse(backup.exists())
        # ... and at once when a developer (or one of their accounts) is removed.
        backup.write_text("x")
        UserRepository(self.open()).delete(sara_id)
        self.assertFalse(backup.exists())

    def test_a_bad_project_file_leaves_the_database_untouched(self):
        (self.dir / "projects" / "broken.toml").write_text('jira_projects = ["../x"]\n')
        with self.assertRaisesRegex(SystemExit, "jira_projects"):
            self.open()
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM users").fetchone()[0], 2)
            self.assertIn("jira_cloud_id", {r[1] for r in db.execute("PRAGMA table_info(users)")})

    def test_refuses_a_database_from_the_api_token_version(self):
        old = self.dir / "old.db"
        with sqlite3.connect(old) as db:
            db.execute("CREATE TABLE users (account_id TEXT PRIMARY KEY, jira_email TEXT, jira_token BLOB)")
        with self.assertRaisesRegex(SystemExit, "older ShadowDev"):
            Database(old, self.key)


if __name__ == "__main__":
    unittest.main()


class KeysAndCopiesTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "data" / "shadowdev.db"
        self.old = Fernet.generate_key().decode()

    def developer(self, db):
        users = UserRepository(db)
        uid = users.save_jira_account(None, "acc-1", "Majid", "m@x", [OFFICE], Tokens("jira-access", "jira-refresh", 1.0))
        users.save_github(uid, "office", "github-token", "majid", "Majid", "m@x")
        users.save_slack(uid, "xoxp-slack", "U1", "acme")
        add_project(ProjectRepository(db), uid, "market", ["MAR"])
        return users, uid

    def test_the_key_is_rotated_without_reconnecting_any_account(self):
        users, uid = self.developer(Database(self.path, self.old))
        Database(self.path, self.old).backup()
        new = Fernet.generate_key().decode()
        with self.assertRaises(RuntimeError):  # the new key alone can't read what the old one wrote
            UserRepository(Database(self.path, new)).get(uid)
        both = Database(self.path, f"{new}, {self.old}")
        self.assertEqual(UserRepository(both).get(uid).github_accounts[0].token, "github-token")  # both keys read
        self.assertEqual(both.rotate(), 5)  # the 2 Jira tokens, GitHub, Slack and the webhook secret
        self.assertEqual(list(both.backups.iterdir()), [])  # copies under the old key are gone
        user = UserRepository(Database(self.path, new)).get(uid)  # the new key alone now
        self.assertEqual((user.github_accounts[0].token, user.slack.token), ("github-token", "xoxp-slack"))
        self.assertEqual(UserRepository(Database(self.path, new)).jira_tokens(user.jira_accounts[0].id).refresh_token,
                         "jira-refresh")
        with self.assertRaisesRegex(SystemExit, "none of the keys"):
            Database(self.path, Fernet.generate_key().decode()).rotate()  # the key that wrote them was dropped too soon

    def test_backups_are_private_and_kept_a_week(self):
        db = Database(self.path, self.old)
        users, uid = self.developer(db)
        copy = db.backup()
        self.assertEqual((copy.parent.stat().st_mode & 0o777, copy.stat().st_mode & 0o777), (0o700, 0o600))
        with closing(sqlite3.connect(copy)) as conn:
            self.assertEqual(conn.execute("SELECT display_name FROM users").fetchone()[0], "Majid")
        self.assertNotIn(b"github-token", copy.read_bytes())
        Database(self.path, self.old)
        self.assertTrue(copy.exists())
        os.utime(copy, (time.time() - 8 * 86400,) * 2)
        Database(self.path, self.old)
        self.assertFalse(copy.exists())
        copy = db.backup()
        users.delete(uid)  # erasing a developer erases them from the copies too
        self.assertFalse(copy.exists())


class RunLogErasureTest(unittest.TestCase):
    def test_removing_a_jira_account_deletes_the_logs_that_may_name_it(self):
        db = Database(Path(tempfile.mkdtemp()) / "data" / "shadowdev.db", Fernet.generate_key().decode())
        users, runs = UserRepository(db), RunRepository(db)
        uid = add_developer(users, "acc-office")
        add_developer(users, "acc-home", user_id=uid)
        market = add_project(ProjectRepository(db), uid, "market", ["MAR"])
        run_id = runs.add("MAR-1", uid, market.id, "market")
        runs.set_record(run_id, 1, 0, 0, "MAR-1: worked on for acc-office")
        users.remove_jira_account(uid, users.get(uid).jira_accounts[0].id)
        self.assertIsNone(runs.log(uid, run_id))
        self.assertEqual(runs.get(uid, run_id)["issue_key"], "MAR-1")  # the run itself stays


class SchemaAndUnreadableTokensTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "data" / "shadowdev.db"
        self.key = Fernet.generate_key().decode()
        db = Database(self.path, self.key)
        self.users = UserRepository(db)
        self.me = add_developer(self.users, "acc-1")
        self.sara = add_developer(self.users, "acc-sara")

    def test_upgrade_to_30_keeps_the_accounts_as_slack_and_claude(self):
        self.users.save_slack(self.me, "xoxp-1", "U1", "T1")
        with closing(sqlite3.connect(self.path)) as conn, conn:  # as schema 29 left it
            for table, column in (("slack_accounts", "host"), ("claude_accounts", "provider"), ("claude_accounts", "options"),
                                  ("projects", "chat_webhook")):
                conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
            conn.execute("PRAGMA user_version = 29")
        me = UserRepository(Database(self.path, self.key)).get(self.me)
        self.assertEqual((me.slack.host, me.slack.token), ("slack.com", "xoxp-1"))
        self.assertTrue(all(a.is_claude for a in me.claude_accounts))

    def test_a_failing_upgrade_leaves_the_database_at_its_old_version(self):
        from shadowdev.repositories import database
        with closing(sqlite3.connect(self.path)) as conn, conn:  # as schema 19 left it: no urgency column
            conn.execute("ALTER TABLE runs DROP COLUMN urgency")
            conn.execute("PRAGMA user_version = 19")
        broken = database.ADDED_COLUMNS + (("pull_requests", "broken", "NOT A COLUMN DEFINITION"),)
        with mock.patch.object(database, "ADDED_COLUMNS", broken), self.assertRaises(sqlite3.OperationalError):
            Database(self.path, self.key)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 19)  # not 20
            self.assertNotIn("urgency", {r[1] for r in conn.execute("PRAGMA table_info(runs)")})  # the ADD before it rolled back
        Database(self.path, self.key)  # the real upgrade then goes through
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertIn("urgency", {r[1] for r in conn.execute("PRAGMA table_info(runs)")})

    def test_a_developer_whose_tokens_cannot_be_read_is_left_out_of_the_loops(self):
        other_key = Fernet(Fernet.generate_key())
        with closing(sqlite3.connect(self.path)) as conn, conn:  # a token written under another key
            conn.execute("UPDATE claude_accounts SET token = ? WHERE user_id = ?", (other_key.encrypt(b"x"), self.sara))
        with self.assertLogs("shadowdev", "ERROR") as logs:
            ids = [user.id for user in self.users.all()]
            self.assertIsNone(self.users.loadable(self.sara))
        self.assertEqual(ids, [self.me])
        self.assertIn("cannot be decrypted", logs.output[0])
        with self.assertNoLogs("shadowdev", "ERROR"):  # the loops keep going, and the report was made once
            self.users.all()
            self.users.loadable(self.sara)
        with self.assertRaises(RuntimeError):  # a page asking for that developer shows the failure
            self.users.get(self.sara)
        self.assertEqual(self.users.loadable(self.me).id, self.me)
