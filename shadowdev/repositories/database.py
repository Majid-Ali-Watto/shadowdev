"""The SQLite database: schema, migrations, connections, and encryption of stored secrets.

The accounts' tokens, chat webhooks, the projects' webhook secrets and the server's settings are
encrypted with the key of data/secret.key (startup.py; Fernet), so a copy of the database alone does not
reveal them. `rotate` encrypts them again with a new key, given with the old one after it ("new,old"):
the first encrypts and both decrypt.
A new connection per call keeps it safe to use from the web threads and the run workers.
"""
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

COPY_DAYS = 7  # how long copies of the database are kept
# Every column encrypted with the key: (table, column).
ENCRYPTED = (("jira_accounts", "token"), ("server_settings", "value"), ("github_accounts", "token"),
             ("claude_accounts", "token"), ("slack_accounts", "token"), ("projects", "webhook_secret"),
             ("chat_accounts", "url"), ("projects", "chat_webhook"))
VERSION = 31  # PRAGMA user_version

SCHEMA = """
CREATE TABLE IF NOT EXISTS sites (
    cloud_id TEXT PRIMARY KEY,  -- Jira Cloud site
    url      TEXT NOT NULL,     -- https://acme.atlassian.net
    name     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id           INTEGER PRIMARY KEY,
    display_name TEXT NOT NULL,
    email        TEXT NOT NULL DEFAULT '',
    paused       INTEGER NOT NULL DEFAULT 0,  -- 1: nothing runs for this developer
    owner        INTEGER NOT NULL DEFAULT 0,  -- 1: who this ShadowDev belongs to, when there are several (services/people.py)
    limits       TEXT NOT NULL DEFAULT '{}'  -- JSON models.limits.Limits: polling, timeouts, runs; missing = default
);
CREATE TABLE IF NOT EXISTS jira_accounts (
    id            INTEGER PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    account_id    TEXT NOT NULL UNIQUE,  -- Atlassian account: belongs to one developer
    display_name  TEXT NOT NULL,
    email         TEXT NOT NULL DEFAULT '',
    token         BLOB,  -- Jira: "email:API token"; another tracker's access token; NULL: to be connected again
    scoped        INTEGER NOT NULL DEFAULT 0,  -- 1: an Atlassian token with scopes, which works at api.atlassian.com only
    lost          INTEGER NOT NULL DEFAULT 0  -- 1: its platform kept refusing the token; it must be connected again
);
CREATE INDEX IF NOT EXISTS jira_accounts_user ON jira_accounts (user_id);
CREATE TABLE IF NOT EXISTS jira_account_sites (
    jira_account_id INTEGER NOT NULL REFERENCES jira_accounts ON DELETE CASCADE,
    cloud_id        TEXT NOT NULL REFERENCES sites,
    PRIMARY KEY (jira_account_id, cloud_id)
);
CREATE TABLE IF NOT EXISTS github_accounts (
    id        INTEGER PRIMARY KEY,
    user_id   INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    label     TEXT NOT NULL,
    login     TEXT NOT NULL,
    token     BLOB NOT NULL,
    git_name  TEXT NOT NULL,
    git_email TEXT NOT NULL,
    expires   REAL NOT NULL DEFAULT 0,  -- when GitHub said the token expires; 0: never, or not said
    lost      INTEGER NOT NULL DEFAULT 0,  -- GitHub kept refusing the token (clients/refusals.py)
    warned    REAL NOT NULL DEFAULT 0,  -- the `expires` its developer was told is near: told once per token
    UNIQUE (user_id, login)
);
CREATE TABLE IF NOT EXISTS claude_accounts (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    label      TEXT NOT NULL,
    token      BLOB NOT NULL,
    config_key TEXT NOT NULL UNIQUE,  -- its Claude config dir: data/claude/<config_key>
    lost       INTEGER NOT NULL DEFAULT 0,  -- Claude kept refusing the token (clients/refusals.py)
    daily_cap  REAL NOT NULL DEFAULT 0,  -- US dollars a day after which no new run starts on it; 0: none
    provider   TEXT NOT NULL DEFAULT 'claude',  -- whose AI it is: models/ai.PROVIDERS, or an endpoint of the server's own
    options    TEXT NOT NULL DEFAULT '{}',  -- JSON of another AI's account: {model, small_model, prices}
    UNIQUE (user_id, label)
);
CREATE TABLE IF NOT EXISTS claude_spend (  -- what its requests cost each day, as Claude reports it
    claude_account_id INTEGER NOT NULL REFERENCES claude_accounts ON DELETE CASCADE,
    day               TEXT NOT NULL,  -- 2026-12-25, the server's
    cost              REAL NOT NULL,  -- US dollars
    PRIMARY KEY (claude_account_id, day)
);
CREATE TABLE IF NOT EXISTS slack_accounts (
    id            INTEGER PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    token         BLOB NOT NULL,  -- the developer's Slack user token
    slack_user_id TEXT NOT NULL,
    team          TEXT NOT NULL,
    commands_seen TEXT NOT NULL DEFAULT '',  -- timestamp of the last message to themselves read for commands
    lost          INTEGER NOT NULL DEFAULT 0,  -- Slack kept refusing the token (clients/refusals.py)
    host          TEXT NOT NULL DEFAULT 'slack.com',  -- which chat it is: models/messenger.py
    UNIQUE (user_id, host, team, slack_user_id)
);
CREATE TABLE IF NOT EXISTS chat_accounts (  -- where a developer without Slack is written to: their own incoming webhook
    user_id INTEGER PRIMARY KEY REFERENCES users ON DELETE CASCADE,
    url     BLOB NOT NULL,  -- of Teams, Discord or Google Chat (clients/chat.py)
    lost    INTEGER NOT NULL DEFAULT 0  -- its platform kept refusing it (clients/refusals.py)
);
CREATE TABLE IF NOT EXISTS projects (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL,
    cloud_id         TEXT NOT NULL REFERENCES sites,
    owner_id         INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,  -- handed on before an owner leaves
    root_cause_field TEXT,
    start_statuses   TEXT NOT NULL,  -- JSON list
    review_statuses  TEXT NOT NULL,  -- JSON list
    webhook_secret   BLOB NOT NULL,
    slack_channel    TEXT,  -- channel ID for review requests
    status_rules     TEXT,  -- JSON list of models.release.StatusRule; NULL: the defaults
    uses_sprints      INTEGER NOT NULL DEFAULT 1,  -- an active sprint can be a condition to start by itself
    uses_fix_versions INTEGER NOT NULL DEFAULT 1,  -- bugs can get a fix version
    fix_version_pick  TEXT NOT NULL DEFAULT 'highest',  -- models.project.FIX_VERSION_PICKS
    bug_types         TEXT NOT NULL DEFAULT '["Bug"]',  -- JSON list of Jira issue type names worked on as bugs
    task_types        TEXT NOT NULL DEFAULT '["Task", "Story", "Sub-task", "Subtask"]',  -- and as tasks
    chat_webhook      BLOB,  -- incoming webhook of the team's Teams, Discord or Google Chat, for review requests
    UNIQUE (cloud_id, name)
);
CREATE TABLE IF NOT EXISTS project_keys (
    project_id INTEGER NOT NULL REFERENCES projects ON DELETE CASCADE,
    cloud_id   TEXT NOT NULL,
    jira_key   TEXT NOT NULL,
    PRIMARY KEY (cloud_id, jira_key)  -- a Jira project on a site belongs to one ShadowDev project
);
CREATE INDEX IF NOT EXISTS project_keys_project ON project_keys (project_id);
CREATE TABLE IF NOT EXISTS repos (
    project_id     INTEGER NOT NULL REFERENCES projects ON DELETE CASCADE,
    position       INTEGER NOT NULL,
    name           TEXT NOT NULL,
    github         TEXT NOT NULL,
    description    TEXT NOT NULL,
    release_prefix TEXT NOT NULL,
    setup          TEXT,
    test           TEXT,
    reviewers      TEXT NOT NULL DEFAULT '',  -- Slack member IDs, space-separated
    PRIMARY KEY (project_id, name)
);
CREATE TABLE IF NOT EXISTS subscriptions (
    user_id           INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    project_id        INTEGER NOT NULL REFERENCES projects ON DELETE CASCADE,
    jira_account_id   INTEGER NOT NULL REFERENCES jira_accounts ON DELETE CASCADE,
    github_account_id INTEGER REFERENCES github_accounts ON DELETE SET NULL,
    claude_account_id INTEGER REFERENCES claude_accounts ON DELETE SET NULL,
    slack_account_id  INTEGER REFERENCES slack_accounts ON DELETE SET NULL,  -- NULL: the first chat account
    mode              TEXT NOT NULL DEFAULT 'bugs',
    base_branches     TEXT NOT NULL DEFAULT '{}',  -- JSON {repo name: branch}; missing = default
    joined            INTEGER NOT NULL DEFAULT 0,  -- order of joining; the oldest member inherits a project
    polled_at         REAL NOT NULL DEFAULT 0,  -- last time Jira was asked for its new assignments (Limits.jira_polling)
    slack_seen        TEXT NOT NULL DEFAULT '',  -- timestamp of the last message read in the project's Slack channel
    settings          TEXT NOT NULL DEFAULT '{}',  -- JSON models.settings.Settings: what is automated; missing = default
    released_at       REAL NOT NULL DEFAULT 0,  -- last check of its tickets against the project's status rules
    release_report    TEXT NOT NULL DEFAULT '',  -- JSON models.release.ReleaseReport of that check
    tests_sent        TEXT NOT NULL DEFAULT '{}',  -- JSON: test messages sent, by way (services.notifications)
    PRIMARY KEY (user_id, project_id)
);
CREATE INDEX IF NOT EXISTS subscriptions_project ON subscriptions (project_id);
CREATE INDEX IF NOT EXISTS subscriptions_jira ON subscriptions (jira_account_id);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    csrf       TEXT NOT NULL,
    expires    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_expires ON sessions (expires);
CREATE TABLE IF NOT EXISTS links (  -- one-time links that open the page signed in (`python -m shadowdev open`)
    token_hash TEXT PRIMARY KEY,
    expires    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS server_settings (  -- the server's own settings (models/server.py), by name
    name  TEXT PRIMARY KEY,
    value BLOB NOT NULL  -- encrypted, all of them: some are secrets
);
CREATE TABLE IF NOT EXISTS runs (
    id         INTEGER PRIMARY KEY,
    issue_key  TEXT NOT NULL,  -- "MAR-1" or "MAR-1, MAR-2" for issues fixed together
    user_id    INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    project_id INTEGER REFERENCES projects ON DELETE SET NULL,
    project    TEXT NOT NULL,  -- its name, kept for the history
    status     TEXT NOT NULL,  -- queued, running, stopping, stopped, done, skipped, failed
    message    TEXT NOT NULL DEFAULT '',
    note       TEXT NOT NULL DEFAULT '',  -- the developer's instructions for a run started by hand
    model      TEXT NOT NULL DEFAULT '',  -- the Claude model(s) that worked on it, e.g. "haiku (high) → sonnet (high)"
    questions  TEXT NOT NULL DEFAULT '',  -- JSON {issue key: [questions]} it asked the developer (status "question")
    repos      TEXT NOT NULL DEFAULT '',  -- the repos the developer chose to change, "fe,services"; '': Claude decides
    batch      INTEGER,                   -- runs started together whose PRs get one review request, until it is posted
    prs        TEXT NOT NULL DEFAULT '',  -- JSON [{title, repo, url, branch}]: its PRs waiting for that request
    follows    INTEGER,                   -- the run it starts after (issues run one after another)
    delay      REAL NOT NULL DEFAULT 0,   -- seconds between that run's end and its start
    seconds    REAL NOT NULL DEFAULT 0,   -- how long it worked, once it has ended
    cost       REAL NOT NULL DEFAULT 0,   -- US dollars, as Claude reported for its requests
    turns      INTEGER NOT NULL DEFAULT 0,  -- Claude's turns in them
    step       TEXT NOT NULL DEFAULT '',  -- the step it is on while it works (models.run.PHASES)
    urgency    INTEGER NOT NULL DEFAULT 2,  -- by its issue's Jira priority (rules.urgency): the more urgent run first
    plan       TEXT NOT NULL DEFAULT '',  -- JSON: the analysis it put on the tickets, for a run that resumes from it
    accounts   TEXT NOT NULL DEFAULT '',  -- the GitHub and Claude accounts it worked with (the audit); never Jira data
    updated    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_user ON runs (user_id, id);
CREATE INDEX IF NOT EXISTS runs_status ON runs (status);
CREATE INDEX IF NOT EXISTS runs_issue ON runs (user_id, issue_key, id);
CREATE TABLE IF NOT EXISTS run_logs (  -- what the server logged while a run worked, shown to its developer
    run_id INTEGER PRIMARY KEY REFERENCES runs ON DELETE CASCADE,
    log    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS activity (  -- what a developer did to their account and projects: when and what, never a secret
    id      INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    at      REAL NOT NULL,
    action  TEXT NOT NULL,
    detail  TEXT NOT NULL DEFAULT ''  -- a label, login or project name; nothing about a Jira account
);
CREATE INDEX IF NOT EXISTS activity_user ON activity (user_id, id);
CREATE TABLE IF NOT EXISTS slack_commands (  -- messages a developer wrote to themselves in Slack for ShadowDev, and how each ended
    id      INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    ts      TEXT NOT NULL,  -- the Slack message's timestamp
    kind    TEXT NOT NULL,  -- work, review or question
    text    TEXT NOT NULL,  -- what the developer wrote after the trigger, clipped
    status  TEXT NOT NULL,  -- working, done, refused, failed or interrupted
    reply   TEXT NOT NULL DEFAULT '',  -- what it answered, clipped
    reply_ts TEXT NOT NULL DEFAULT '',  -- the timestamp of that answer in Slack: not mistaken for a message to read
    at      REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS slack_commands_user ON slack_commands (user_id, id);
CREATE TABLE IF NOT EXISTS pull_requests (  -- PRs ShadowDev opened, watched for review comments and failing CI until they close
    id            INTEGER PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    project_id    INTEGER NOT NULL REFERENCES projects ON DELETE CASCADE,
    repo          TEXT NOT NULL,  -- the repo's name in the project
    github        TEXT NOT NULL,
    number        INTEGER NOT NULL,
    branch        TEXT NOT NULL,
    slack_channel TEXT,  -- the message that asked for its review
    slack_ts      TEXT,
    handled_at    TEXT NOT NULL DEFAULT '',  -- time (as GitHub gives it) of the newest review comment acted on
    rounds        INTEGER NOT NULL DEFAULT 0,
    ci_sha        TEXT NOT NULL DEFAULT '',  -- the newest head commit whose failing CI was acted on
    ci_rounds     INTEGER NOT NULL DEFAULT 0,
    reminded_at   REAL NOT NULL DEFAULT 0,  -- when its reviewers were last reminded in its Slack thread
    reminders     INTEGER NOT NULL DEFAULT 0,
    conflict_key  TEXT NOT NULL DEFAULT '',  -- "head commit:base commit" of the newest conflict acted on
    conflict_rounds INTEGER NOT NULL DEFAULT 0,
    review        TEXT NOT NULL DEFAULT '',  -- how its review stands, as last read: models.overview.PR_STATES
    model         TEXT NOT NULL DEFAULT '',  -- the Claude model its run finished with, e.g. "sonnet (high)"
    opened        REAL NOT NULL DEFAULT 0,
    UNIQUE (github, number)
);
CREATE INDEX IF NOT EXISTS pull_requests_user ON pull_requests (user_id, id);
CREATE TABLE IF NOT EXISTS pr_outcomes (  -- how each PR ShadowDev opened ended: the developer's Overview
    id              INTEGER PRIMARY KEY,
    user_id         INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    project_id      INTEGER REFERENCES projects ON DELETE SET NULL,
    project         TEXT NOT NULL,  -- its name, kept for the history
    model           TEXT NOT NULL DEFAULT '',
    merged          INTEGER NOT NULL,  -- 1 merged, 0 closed without
    rounds          INTEGER NOT NULL DEFAULT 0,  -- review comment rounds it was fixed in
    ci_rounds       INTEGER NOT NULL DEFAULT 0,
    conflict_rounds INTEGER NOT NULL DEFAULT 0,
    opened          REAL NOT NULL DEFAULT 0,
    closed          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS pr_outcomes_user ON pr_outcomes (user_id, closed);
CREATE TABLE IF NOT EXISTS reviews (  -- PRs a developer was asked in Slack to review
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    project_id INTEGER NOT NULL REFERENCES projects ON DELETE CASCADE,
    github     TEXT NOT NULL,
    number     INTEGER NOT NULL,
    channel    TEXT NOT NULL,
    ts         TEXT NOT NULL,  -- the Slack message (thread) it was asked in, where ShadowDev answers
    last_ts    TEXT NOT NULL,  -- the newest message of that thread acted on
    state      TEXT NOT NULL,  -- requested, commented, approved, failed, closed
    rounds     INTEGER NOT NULL DEFAULT 0,
    created    REAL NOT NULL,
    UNIQUE (user_id, github, number)
);
CREATE INDEX IF NOT EXISTS reviews_state ON reviews (state);
CREATE TABLE IF NOT EXISTS held (  -- what waits for its developer's working hours in the project (services/outbox.py)
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
    project_id INTEGER NOT NULL REFERENCES projects ON DELETE CASCADE,
    kind       TEXT NOT NULL,  -- "prs": a run's models.publication.Publication; "slack": a reply in a Slack thread;
                               -- "jira", "github": a comment, {op, args} of that client (services.outbox.HELD_CALLS)
    branch     TEXT NOT NULL DEFAULT '',  -- its run's branch ("prs"): a later run of it replaces what is held
    run_id     INTEGER,  -- the run whose PRs they are, whose message says how they went
    batch      INTEGER,  -- runs started together: one review request for all their PRs
    data       TEXT NOT NULL,  -- JSON
    at         REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS held_user ON held (user_id, id);
CREATE TABLE IF NOT EXISTS baselines (  -- test results on an untouched base commit (automation/verify.Baselines): never code or output
    key    TEXT PRIMARY KEY,  -- hash of the repo, the commit and the setup and test commands
    result TEXT NOT NULL,     -- JSON {ok, reports, failures}
    used   REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS webhook_events (
    id TEXT PRIMARY KEY,  -- hash of the signed event: each is accepted once, also across restarts
    at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS webhook_events_at ON webhook_events (at);
CREATE TABLE IF NOT EXISTS mcp_tokens (  -- each developer's token for the read-only MCP server (routes/mcp.py): a hash only
    token_hash TEXT PRIMARY KEY,  -- SHA-256 of the token, as sessions keep theirs
    user_id    INTEGER NOT NULL UNIQUE REFERENCES users ON DELETE CASCADE,  -- one per developer: a new one replaces it
    created    REAL NOT NULL,
    expires    REAL NOT NULL DEFAULT 0  -- when it stops working; 0: no expiry (tokens made before schema 28)
);
"""

# Columns added since schema 2, which older databases get on upgrade.
ADDED_COLUMNS = (
    ("subscriptions", "polled_at", "REAL NOT NULL DEFAULT 0"),  # schema 3
    ("runs", "note", "TEXT NOT NULL DEFAULT ''"),  # 4
    ("runs", "model", "TEXT NOT NULL DEFAULT ''"),  # 5
    ("projects", "slack_channel", "TEXT"), ("repos", "reviewers", "TEXT NOT NULL DEFAULT ''"),  # 6
    ("subscriptions", "slack_seen", "TEXT NOT NULL DEFAULT ''"),
    ("pull_requests", "ci_sha", "TEXT NOT NULL DEFAULT ''"), ("pull_requests", "ci_rounds", "INTEGER NOT NULL DEFAULT 0"),  # 7
    ("subscriptions", "settings", "TEXT NOT NULL DEFAULT '{}'"),  # 8
    ("runs", "questions", "TEXT NOT NULL DEFAULT ''"),  # 9
    ("users", "limits", "TEXT NOT NULL DEFAULT '{}'"),  # 10
    ("projects", "status_rules", "TEXT"), ("subscriptions", "released_at", "REAL NOT NULL DEFAULT 0"),
    ("subscriptions", "release_report", "TEXT NOT NULL DEFAULT ''"),  # 11
    ("runs", "repos", "TEXT NOT NULL DEFAULT ''"), ("runs", "batch", "INTEGER"), ("runs", "prs", "TEXT NOT NULL DEFAULT ''"),  # 12
    ("runs", "follows", "INTEGER"), ("runs", "delay", "REAL NOT NULL DEFAULT 0"),  # 13
    # 14: nothing added (a column added then was dropped again; databases that have it ignore it)
    ("jira_accounts", "lost", "INTEGER NOT NULL DEFAULT 0"), ("github_accounts", "expires", "REAL NOT NULL DEFAULT 0"),  # 15
    ("runs", "seconds", "REAL NOT NULL DEFAULT 0"), ("runs", "cost", "REAL NOT NULL DEFAULT 0"),
    ("runs", "turns", "INTEGER NOT NULL DEFAULT 0"),
    ("pull_requests", "reminded_at", "REAL NOT NULL DEFAULT 0"), ("pull_requests", "reminders", "INTEGER NOT NULL DEFAULT 0"),  # 16
    ("subscriptions", "tests_sent", "TEXT NOT NULL DEFAULT '{}'"),
    ("pull_requests", "conflict_key", "TEXT NOT NULL DEFAULT ''"), ("pull_requests", "conflict_rounds", "INTEGER NOT NULL DEFAULT 0"),
    ("runs", "step", "TEXT NOT NULL DEFAULT ''"),  # 17
    # 18: nothing added (repos.side was added then dropped again; databases that have it ignore it)
    ("projects", "uses_sprints", "INTEGER NOT NULL DEFAULT 1"), ("projects", "uses_fix_versions", "INTEGER NOT NULL DEFAULT 1"),
    ("projects", "fix_version_pick", "TEXT NOT NULL DEFAULT 'highest'"),
    ("projects", "bug_types", """TEXT NOT NULL DEFAULT '["Bug"]'"""),
    ("projects", "task_types", """TEXT NOT NULL DEFAULT '["Task", "Story", "Sub-task", "Subtask"]'"""),
    ("runs", "urgency", "INTEGER NOT NULL DEFAULT 2"),  # 19
    ("pull_requests", "review", "TEXT NOT NULL DEFAULT ''"),  # 20
    ("pull_requests", "model", "TEXT NOT NULL DEFAULT ''"), ("pull_requests", "opened", "REAL NOT NULL DEFAULT 0"),  # 21
    ("runs", "plan", "TEXT NOT NULL DEFAULT ''"), ("runs", "accounts", "TEXT NOT NULL DEFAULT ''"),  # 22
    ("slack_accounts", "commands_seen", "TEXT NOT NULL DEFAULT ''"),  # 23
    ("slack_commands", "reply_ts", "TEXT NOT NULL DEFAULT ''"),  # 25 (24 added the table)
    ("github_accounts", "lost", "INTEGER NOT NULL DEFAULT 0"), ("github_accounts", "warned", "REAL NOT NULL DEFAULT 0"),
    ("claude_accounts", "lost", "INTEGER NOT NULL DEFAULT 0"), ("slack_accounts", "lost", "INTEGER NOT NULL DEFAULT 0"),  # 26
    ("mcp_tokens", "expires", "REAL NOT NULL DEFAULT 0"),  # 28 (0: no expiry, as tokens made before it)
    ("claude_accounts", "daily_cap", "REAL NOT NULL DEFAULT 0"),  # 29
    ("projects", "chat_webhook", "BLOB"), ("claude_accounts", "provider", "TEXT NOT NULL DEFAULT 'claude'"),
    ("claude_accounts", "options", "TEXT NOT NULL DEFAULT '{}'"),
    ("slack_accounts", "host", "TEXT NOT NULL DEFAULT 'slack.com'"),  # 30
    ("jira_accounts", "token", "BLOB"), ("jira_accounts", "scoped", "INTEGER NOT NULL DEFAULT 0"),
    ("subscriptions", "slack_account_id", "INTEGER REFERENCES slack_accounts ON DELETE SET NULL"),
    ("users", "owner", "INTEGER NOT NULL DEFAULT 0"),  # 31
)
# What schema 18 used when nothing was stored, written down by the upgrade to 19 (whose defaults
# fit any team): the status rules of a project that never set them, and the statuses that start by
# themselves for a developer who never changed them.
V18_STATUS_RULES = ('[{"from_status": "Ready for Release", "to_status": "Done", "checks": '
                    '["root_cause", "fix_version", "parent", "original_estimate", "time_spent"]}]')
V18_AUTO_STATUSES = "To Do, Backlog, Ready for Pickup, Reopened"


def statements(script: str):
    """The SQL statements of a script, one by one (executescript would commit midway)."""
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            yield buffer
            buffer = ""


def _keep_v18_defaults(db: sqlite3.Connection) -> None:
    """Upgrading to 19: what relied on schema 18's defaults keeps working as it did."""
    db.execute("UPDATE projects SET status_rules = ? WHERE status_rules IS NULL", (V18_STATUS_RULES,))
    for row in db.execute("SELECT user_id, project_id, settings FROM subscriptions").fetchall():
        try:
            settings = json.loads(row["settings"] or "{}")
        except ValueError:
            settings = {}
        if isinstance(settings, dict) and "auto_statuses" not in settings:
            settings["auto_statuses"] = V18_AUTO_STATUSES
            db.execute("UPDATE subscriptions SET settings = ? WHERE user_id = ? AND project_id = ?",
                       (json.dumps(settings, sort_keys=True), row["user_id"], row["project_id"]))


OAUTH_COLUMNS = ("access_token", "refresh_token", "expires", "profile_at", "reported_at")


def _to_tokens_and_several_chats(db: sqlite3.Connection) -> None:
    """Upgrading to 31: Jira accounts work with an API token, so those signed in through OAuth are to be connected
    again; and there can be several chat accounts, so they get an ID."""
    db.execute("UPDATE jira_accounts SET lost = 1")
    db.execute("DELETE FROM sessions")  # of the old sign-in; the page opens with a link now
    there = {row["name"] for row in db.execute("PRAGMA table_info(jira_accounts)")}
    for column in OAUTH_COLUMNS:
        if column in there:
            db.execute(f"ALTER TABLE jira_accounts DROP COLUMN {column}")
    if "id" not in {row["name"] for row in db.execute("PRAGMA table_info(slack_accounts)")}:
        rows = [tuple(r) for r in db.execute("SELECT user_id, token, slack_user_id, team, commands_seen, lost, host FROM slack_accounts")]
        db.execute("DROP TABLE slack_accounts")  # not renamed: the tables that refer to it would follow
        db.execute(next(s for s in statements(SCHEMA) if "TABLE IF NOT EXISTS slack_accounts" in s))
        db.executemany("INSERT INTO slack_accounts (user_id, token, slack_user_id, team, commands_seen, lost, host) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?)", rows)


def _upgrade_schema(db: sqlite3.Connection, version: int) -> None:
    """Create the tables that are missing, add the columns of the newer schemas and record VERSION: one
    transaction, DDL included, so a failure leaves the database as it was, at its old version."""
    db.isolation_level = None  # explicit transaction, not the sqlite3 module's implicit one
    db.execute("BEGIN IMMEDIATE")
    try:
        for statement in statements(SCHEMA):
            db.execute(statement)
        for table, column, definition in ADDED_COLUMNS:
            if column not in {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")  # noqa: S608 (fixed names above)
        if 0 < version < 19:
            _keep_v18_defaults(db)
        if 0 < version < 31:
            _to_tokens_and_several_chats(db)
        db.execute(f"PRAGMA user_version = {VERSION}")
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    finally:
        db.isolation_level = ""


class Database:
    def __init__(self, path: Path, secret_key: str):
        try:
            keys = [Fernet(key.strip()) for key in secret_key.split(",") if key.strip()]
            self._fernet = MultiFernet(keys)  # the first key encrypts; every key decrypts
        except ValueError:
            raise SystemExit(f"{path.with_name('secret.key')} does not hold a valid key: put back the one this database was "
                             "made with") from None
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.chmod(0o700)  # also covers the WAL files next to the database
        with closing(self.connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            columns = {row["name"] for row in db.execute("PRAGMA table_info(users)")}
            if version == 0 and columns:
                raise SystemExit(f"{path} is from an older ShadowDev, from before projects were in the database: "
                                 "move it away and start again")
            if version > VERSION:
                raise SystemExit(f"{path} is from a newer ShadowDev (schema {version}); upgrade ShadowDev")
            if 0 < version < VERSION:  # an upgrade can't be undone
                self.backup()
            _upgrade_schema(db, version)
        path.chmod(0o600)
        self.forget_copies(older_than=time.time() - COPY_DAYS * 86400)

    @property
    def backups(self) -> Path:
        """The folder of the copies `backup` makes."""
        return self.path.with_name("backups")

    def backup(self) -> Path:
        """A copy of the database as it is now, safe to take while the server runs: data/backups/
        shadowdev-<date>-<time>.db. Like the database, readable only by the user running ShadowDev,
        and its tokens are as encrypted."""
        self.backups.mkdir(exist_ok=True)
        self.backups.chmod(0o700)
        target = self.backups / f"shadowdev-{time.strftime('%Y%m%d-%H%M%S')}.db"
        with closing(self.connect()) as conn, closing(sqlite3.connect(target)) as copy:
            conn.backup(copy)
        target.chmod(0o600)
        return target

    def forget_copies(self, older_than: float | None = None) -> None:
        """Delete the copies of the database, with SQLite's files next to them. They hold tokens and
        personal data as they were, so they all go when a developer or a Jira account is erased and when the
        key is rotated, and each (`older_than`: a time) once it is COPY_DAYS old, at startup."""
        for path in self.backups.glob("shadowdev-*.db"):
            if path.exists() and (older_than is None or path.stat().st_mtime < older_than):
                for suffix in ("", "-wal", "-shm"):
                    path.with_name(path.name + suffix).unlink(missing_ok=True)

    def rotate(self) -> int:
        """Encrypt every stored secret again with the first of the keys, in one
        transaction, so the older keys can be removed from it. Copies of the database still open
        with the old key, so they are deleted. Returns how many values were re-encrypted."""
        count = 0
        with closing(self.connect()) as conn:
            conn.isolation_level = None
            conn.execute("BEGIN IMMEDIATE")  # nothing is saved (a refreshed Jira token) between reading and writing
            try:
                for table, column in ENCRYPTED:  # fixed names, above
                    for rowid, value in conn.execute(f"SELECT rowid, {column} FROM {table} "  # noqa: S608
                                                    f"WHERE {column} IS NOT NULL").fetchall():
                        try:
                            fresh = self._fernet.rotate(value)
                        except InvalidToken:
                            raise SystemExit(f"a value in {table}.{column} opens with none of the keys: "
                                             "is data/secret.key the one this database was made with?") from None
                        conn.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = ?", (fresh, rowid))  # noqa: S608
                        count += 1
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        self.forget_copies()
        return count

    def connect(self) -> sqlite3.Connection:
        """A new connection; use as `with closing(db.connect()) as conn, conn:` to commit."""
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA secure_delete=ON")  # deleted rows (names, emails, tokens) are overwritten, not left in free pages
        conn.execute("PRAGMA synchronous=NORMAL")  # safe with WAL; a crash loses at most the last commits
        return conn

    def encrypt(self, value: str) -> bytes:
        return self._fernet.encrypt(value.encode())

    def decrypt(self, value: bytes | None) -> str | None:
        if value is None:
            return None
        try:
            return self._fernet.decrypt(value).decode()
        except InvalidToken:
            raise RuntimeError("cannot decrypt stored token: was data/secret.key changed?") from None
