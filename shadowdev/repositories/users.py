"""The developer, the Jira, GitHub, Claude and Slack accounts they connected (tokens encrypted), and their activity. Their
subscriptions (the accounts and settings of each project) are in subscriptions.py, as `users.subscriptions`."""
import logging
import sqlite3
import time
from contextlib import closing
from dataclasses import replace

from ..models import ai
from ..models.activity import ACTIVITY_PAGE, PERIODS, TYPES, ActivityFilter, ActivityPage
from ..models.forge import GITHUB_COM, host_of, path_of, slug
from ..models.limits import Limits
from ..models.messenger import SLACK, TEAMS
from ..models.user import ChatAccount, ClaudeAccount, GitHubAccount, JiraAccount, Site, SlackAccount, User
from .database import Database
from .subscriptions import UNDECIDED, SubscriptionRepository, pass_ownership, subscription_of

log = logging.getLogger("shadowdev")

KEPT_ACTIVITY = 200  # entries of a developer's activity; older ones are dropped


class AccountInUse(Exception):
    """The Jira account is already connected to another developer."""


class UserRepository:
    def __init__(self, db: Database):
        self.db = db
        self.subscriptions = SubscriptionRepository(db)
        self._unreadable: set[int] = set()  # developers whose stored tokens were reported as unreadable

    # Who uses this ShadowDev

    def ids(self) -> list[int]:
        """Everyone in the database: one, but for a database from when ShadowDev served a team."""
        with closing(self.db.connect()) as conn:
            return [r[0] for r in conn.execute("SELECT id FROM users ORDER BY id")]

    def owner(self) -> int:
        """Who the page belongs to: the one user, made on the first look, or the one of several who was chosen."""
        with closing(self.db.connect()) as conn, conn:
            row = conn.execute("SELECT id FROM users ORDER BY owner DESC, id LIMIT 1").fetchone()
            return row[0] if row else conn.execute("INSERT INTO users (display_name) VALUES ('')").lastrowid

    def set_owner(self, user_id: int) -> None:
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE users SET owner = (id = ?)", (user_id,))
            conn.execute("DELETE FROM sessions WHERE user_id != ?", (user_id,))

    def owner_unknown(self) -> bool:
        """Whether several people are in the database, and which of them is here was not said yet."""
        with closing(self.db.connect()) as conn:
            return bool(conn.execute(f"SELECT {UNDECIDED}").fetchone()[0])  # noqa: S608 (a constant)

    def merge(self, user_id: int, other_id: int) -> None:
        """Everything of the other user becomes this one's, and the other is gone. What both have (the same code host
        account, project or review) stays as this one has it."""
        with closing(self.db.connect()) as conn, conn:
            # The same code host login twice: the projects of the other use the one that stays.
            for old, new in conn.execute("SELECT o.id, m.id FROM github_accounts o JOIN github_accounts m ON m.login = o.login "
                                         "WHERE o.user_id = ? AND m.user_id = ?", (other_id, user_id)).fetchall():
                conn.execute("UPDATE subscriptions SET github_account_id = ? WHERE github_account_id = ?", (new, old))
            name = conn.execute("SELECT display_name FROM users WHERE id = ?", (other_id,)).fetchone()[0]
            conn.execute("UPDATE claude_accounts SET label = substr(label, 1, 25) || ' (' || substr(?, 1, 10) || ' ' || id || ')' "
                         "WHERE user_id = ? AND label IN (SELECT label FROM claude_accounts WHERE user_id = ?)", (name, other_id, user_id))
            conn.execute("UPDATE projects SET owner_id = ? WHERE owner_id = ?", (user_id, other_id))
            with_user = conn.execute("SELECT t.name FROM sqlite_master t JOIN pragma_table_info(t.name) c "
                                     "WHERE t.type = 'table' AND c.name = 'user_id'").fetchall()
            for (table,) in with_user:
                if table not in ("sessions", "mcp_tokens"):
                    conn.execute(f"UPDATE OR IGNORE {table} SET user_id = ? WHERE user_id = ?", (user_id, other_id))  # noqa: S608 (the schema's names)
            conn.execute("DELETE FROM users WHERE id = ?", (other_id,))

    # Issue tracker accounts

    def save_jira_account(self, user_id: int | None, account_id: str, display_name: str, email: str,
                          sites: list[Site], token: str, scoped: bool = False) -> int:
        """Connect an issue tracker account and the sites it reaches, or give it a new token. `user_id` None: of whoever
        has it, else of a new user. Returns the user's ID. Raises AccountInUse when it belongs to another one."""
        with closing(self.db.connect()) as conn, conn:
            row = conn.execute("SELECT id, user_id FROM jira_accounts WHERE account_id = ?", (account_id,)).fetchone()
            if row and user_id is not None and row["user_id"] != user_id:
                raise AccountInUse(account_id)
            if user_id is None:
                user_id = row["user_id"] if row else conn.execute(
                    "INSERT INTO users (display_name, email) VALUES (?, ?)", (display_name, email)).lastrowid
            conn.execute("UPDATE users SET display_name = ?, email = ? WHERE id = ? AND display_name = ''", (display_name, email, user_id))
            values = (display_name, email, self.db.encrypt(token), int(scoped))
            if row:
                jira_id = row["id"]
                conn.execute("UPDATE jira_accounts SET display_name = ?, email = ?, token = ?, scoped = ?, lost = 0 WHERE id = ?",
                             (*values, jira_id))
            else:
                jira_id = conn.execute(
                    "INSERT INTO jira_accounts (user_id, account_id, display_name, email, token, scoped) VALUES (?, ?, ?, ?, ?, ?)",
                    (user_id, account_id, *values)).lastrowid
            conn.executemany("INSERT INTO sites VALUES (?, ?, ?) ON CONFLICT (cloud_id) DO UPDATE SET "
                             "url = excluded.url, name = excluded.name", [(s.cloud_id, s.url, s.name) for s in sites])
            # Sites no longer granted are dropped; so are subscriptions that needed them.
            conn.execute("DELETE FROM jira_account_sites WHERE jira_account_id = ?", (jira_id,))
            conn.executemany("INSERT INTO jira_account_sites VALUES (?, ?)", [(jira_id, s.cloud_id) for s in sites])
            conn.execute("DELETE FROM subscriptions WHERE jira_account_id = ? AND project_id IN (SELECT id FROM projects "
                         "WHERE cloud_id NOT IN (SELECT cloud_id FROM jira_account_sites WHERE jira_account_id = ?))",
                         (jira_id, jira_id))
        return user_id

    def remove_jira_account(self, user_id: int, jira_account_id: int) -> None:
        """Also removes the subscriptions that used it (ON DELETE CASCADE). A developer named after
        it is renamed after their next Jira account. Their runs' logs are deleted, and the name and
        email of the account are taken out of their runs' messages and questions, so none of its
        personal data is left."""
        with closing(self.db.connect()) as conn, conn:
            gone = conn.execute("DELETE FROM jira_accounts WHERE id = ? AND user_id = ? RETURNING display_name, email",
                                (jira_account_id, user_id)).fetchone()
            if gone:
                conn.execute("DELETE FROM run_logs WHERE run_id IN (SELECT id FROM runs WHERE user_id = ?)", (user_id,))
                for text in (gone["display_name"], gone["email"]):  # what the runs said may name the account
                    if text:
                        conn.execute("UPDATE runs SET message = replace(message, ?, '[removed]'), "
                                     "questions = replace(questions, ?, '[removed]') WHERE user_id = ?",
                                     (text, text, user_id))
                conn.execute("UPDATE users SET (display_name, email) = (SELECT display_name, email FROM jira_accounts "
                             "WHERE user_id = users.id ORDER BY id LIMIT 1) WHERE id = ? AND display_name = ? AND email = ? "
                             "AND EXISTS (SELECT 1 FROM jira_accounts WHERE user_id = users.id)",
                             (user_id, gone["display_name"], gone["email"]))
        self.db.forget_copies()

    def on_other_trackers(self) -> set[int]:
        """The developers with an account of a tracker beside Jira (models/tracker.py)."""
        with closing(self.db.connect()) as conn:
            return {r[0] for r in conn.execute("SELECT user_id FROM jira_accounts WHERE instr(account_id, '/')")}

    def jira_access(self, jira_account_id: int, cloud_id: str) -> tuple[str, str, bool]:
        """(the site's address, the account's token, whether it has scopes); "" for what is not there (any more)."""
        with closing(self.db.connect()) as conn:
            account = conn.execute("SELECT token, scoped FROM jira_accounts WHERE id = ?", (jira_account_id,)).fetchone()
            site = conn.execute("SELECT url FROM sites WHERE cloud_id = ?", (cloud_id,)).fetchone()
        return (site[0] if site else "", (self.db.decrypt(account["token"]) or "") if account else "",
                bool(account and account["scoped"]))

    def tracker_sites(self) -> list[str]:
        """The cloud IDs of the sites of trackers beside Jira (models/tracker.py)."""
        with closing(self.db.connect()) as conn:
            return [r[0] for r in conn.execute("SELECT cloud_id FROM sites WHERE instr(cloud_id, '/')")]

    def owner_of(self, account_id: str) -> int | None:
        """The developer an issue tracker account belongs to."""
        with closing(self.db.connect()) as conn:
            row = conn.execute("SELECT user_id FROM jira_accounts WHERE account_id = ?", (account_id,)).fetchone()
        return row[0] if row else None

    # GitHub, Claude and Slack accounts

    def save_github(self, user_id: int, label: str, token: str, login: str, git_name: str, git_email: str,
                    expires: float = 0, host: str = GITHUB_COM) -> int:
        """Add the account, or replace the token of the developer's account with this login on `host`. The login is
        stored with its host in front (forge.slug), except GitHub's: the same name on two hosts is two accounts.
        `expires`: when GitHub said the token expires (0: never, or it did not say)."""
        with closing(self.db.connect()) as conn, conn:
            return conn.execute(
                "INSERT INTO github_accounts (user_id, label, login, token, git_name, git_email, expires) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (user_id, login) DO UPDATE SET label = excluded.label, token = excluded.token, "
                "git_name = excluded.git_name, git_email = excluded.git_email, expires = excluded.expires, lost = 0, "
                "warned = 0 RETURNING id",
                (user_id, label, slug(host, login), self.db.encrypt(token), git_name, git_email, expires)).fetchone()[0]

    def save_claude(self, user_id: int, label: str, token: str, config_key: str, provider: str = ai.CLAUDE,
                    options: ai.Options = ai.NO_OPTIONS) -> int:
        """Add the account, or replace the token of the developer's account with this label (its
        config dir is kept)."""
        with closing(self.db.connect()) as conn, conn:
            return conn.execute(
                "INSERT INTO claude_accounts (user_id, label, token, config_key, provider, options) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (user_id, label) DO UPDATE SET token = excluded.token, provider = excluded.provider, "
                "options = excluded.options, lost = 0 RETURNING id",
                (user_id, label, self.db.encrypt(token), config_key, provider,
                 "{}" if provider == ai.CLAUDE else options.to_json())).fetchone()[0]

    def set_claude_cap(self, claude_account_id: int, dollars: float) -> None:
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE claude_accounts SET daily_cap = ? WHERE id = ?", (dollars, claude_account_id))

    def set_github_expires(self, github_account_id: int, expires: float) -> None:
        """When GitHub now says the account's token expires (0: never)."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE github_accounts SET expires = ? WHERE id = ?", (expires, github_account_id))

    def mark_github_warned(self, github_account_id: int, expires: float) -> None:
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE github_accounts SET warned = ? WHERE id = ?", (expires, github_account_id))

    def mark_lost(self, kind: str, account_id: int) -> None:
        """Its platform kept refusing the account (clients/refusals.py): `kind` "jira", "github" or
        "claude" or "slack" with the account's ID, or "chat" with the developer's. Saving it again clears it."""
        table, column = {"jira": ("jira_accounts", "id"), "github": ("github_accounts", "id"),
                         "claude": ("claude_accounts", "id"), "slack": ("slack_accounts", "id"),
                         "chat": ("chat_accounts", "user_id")}[kind]
        with closing(self.db.connect()) as conn, conn:
            conn.execute(f"UPDATE {table} SET lost = 1 WHERE {column} = ?", (account_id,))  # noqa: S608 (fixed names above)

    def save_slack(self, user_id: int, token: str, slack_user_id: str, team: str, host: str = SLACK) -> None:
        """Add a Slack (Mattermost, Teams) account, or replace the token of the one of this member there."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("INSERT INTO slack_accounts (user_id, token, slack_user_id, team, host) VALUES (?, ?, ?, ?, ?) "
                         "ON CONFLICT (user_id, host, team, slack_user_id) DO UPDATE SET token = excluded.token, "
                         "commands_seen = '', lost = 0",
                         (user_id, self.db.encrypt(token), slack_user_id, team, host))

    def renew_slack(self, old: str, new: str) -> None:
        """A token its chat replaced by itself: a Teams grant's refresh token (clients/teams.py)."""
        with closing(self.db.connect()) as conn, conn:
            for row in conn.execute("SELECT id, token FROM slack_accounts WHERE host = ?", (TEAMS,)).fetchall():
                if self.db.decrypt(row["token"]) == old:
                    conn.execute("UPDATE slack_accounts SET token = ? WHERE id = ?", (self.db.encrypt(new), row["id"]))

    def commands_seen(self, slack_account_id: int) -> str:
        """The timestamp of the last message to themselves read for commands; "" before the first look."""
        with closing(self.db.connect()) as conn:
            row = conn.execute("SELECT commands_seen FROM slack_accounts WHERE id = ?", (slack_account_id,)).fetchone()
        return row[0] if row else ""

    def mark_commands_seen(self, slack_account_id: int, ts: str) -> None:
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE slack_accounts SET commands_seen = ? WHERE id = ?", (ts, slack_account_id))

    def remove_slack(self, user_id: int, slack_account_id: int) -> None:
        """Projects that used it use the first of those left (ON DELETE SET NULL)."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("DELETE FROM slack_accounts WHERE id = ? AND user_id = ?", (slack_account_id, user_id))

    def save_chat(self, user_id: int, url: str) -> None:
        """The developer's one chat webhook; saving again replaces it."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("INSERT INTO chat_accounts (user_id, url) VALUES (?, ?) ON CONFLICT (user_id) DO UPDATE SET "
                         "url = excluded.url, lost = 0", (user_id, self.db.encrypt(url)))

    def remove_chat(self, user_id: int) -> None:
        with closing(self.db.connect()) as conn, conn:
            conn.execute("DELETE FROM chat_accounts WHERE user_id = ?", (user_id,))

    def remove_github(self, user_id: int, github_account_id: int) -> None:
        """Subscriptions that used it are kept, without a GitHub account (ON DELETE SET NULL)."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("DELETE FROM github_accounts WHERE id = ? AND user_id = ?", (github_account_id, user_id))

    def remove_claude(self, user_id: int, claude_account_id: int) -> str | None:
        """Returns its config key, so its config dir can be deleted."""
        with closing(self.db.connect()) as conn, conn:
            row = conn.execute("DELETE FROM claude_accounts WHERE id = ? AND user_id = ? RETURNING config_key",
                               (claude_account_id, user_id)).fetchone()
        return row[0] if row else None

    # The developer

    def get(self, user_id: int) -> User | None:
        """The developer with their accounts. Raises RuntimeError when one of their stored tokens cannot
        be decrypted: a request shows that, and a loop that goes on with other developers uses `loadable`."""
        with closing(self.db.connect()) as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return self._load(conn, row) if row else None

    def loadable(self, user_id: int) -> User | None:
        """`get` for a loop over developers: one whose stored tokens cannot be decrypted is logged and
        left out (None), rather than stopping the loop for everyone."""
        with closing(self.db.connect()) as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return self._loaded(conn, row) if row else None

    def all(self) -> list[User]:
        """Every developer, loaded with their accounts (decrypting their tokens); those whose tokens can't be
        decrypted are left out (see `loadable`). The loops that need only some of them use `timings` first."""
        with closing(self.db.connect()) as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY display_name").fetchall()
            return [user for row in rows if (user := self._loaded(conn, row))]

    def timings(self) -> dict[int, tuple[bool, Limits]]:
        """Each developer's (paused, limits), paused too while it is not known who is here: read without loading or
        decrypting their accounts."""
        with closing(self.db.connect()) as conn:
            rows = conn.execute(f"SELECT id, paused OR {UNDECIDED} AS paused, limits FROM users").fetchall()  # noqa: S608 (a constant)
            return {row["id"]: (bool(row["paused"]), Limits.from_json(row["limits"])) for row in rows}

    def _loaded(self, conn: sqlite3.Connection, row: sqlite3.Row) -> User | None:
        """The developer, or None when one of their stored tokens cannot be decrypted (another key
        wrote it): logged once, and left out, rather than stopping every
        loop that reads all developers."""
        try:
            return self._load(conn, row)
        except RuntimeError:  # Database.decrypt: no secret is in the message
            if row["id"] not in self._unreadable:
                self._unreadable.add(row["id"])
                log.exception("developer %s's stored tokens cannot be decrypted: they are left out until it is fixed "
                              "(was data/secret.key changed?)", row["id"])
            return None

    def _load(self, conn: sqlite3.Connection, row: sqlite3.Row) -> User:
        uid = row["id"]
        sites: dict[int, list[Site]] = {}
        for s in conn.execute("SELECT j.id, s.* FROM jira_accounts j JOIN jira_account_sites a ON a.jira_account_id = j.id "
                              "JOIN sites s ON s.cloud_id = a.cloud_id WHERE j.user_id = ? ORDER BY s.name", (uid,)):
            sites.setdefault(s["id"], []).append(Site(s["cloud_id"], s["url"], s["name"]))
        jira = tuple(JiraAccount(j["id"], j["account_id"], j["display_name"], j["email"], tuple(sites.get(j["id"], ())),
                                 bool(j["lost"]))
                     for j in conn.execute("SELECT * FROM jira_accounts WHERE user_id = ? ORDER BY id", (uid,)))
        github = tuple(GitHubAccount(g["id"], g["label"], path_of(g["login"]), self.db.decrypt(g["token"]), g["git_name"], g["git_email"],
                                     g["expires"], bool(g["lost"]), g["warned"], host_of(g["login"]))
                       for g in conn.execute("SELECT * FROM github_accounts WHERE user_id = ? ORDER BY id", (uid,)))
        claude = tuple(ClaudeAccount(c["id"], c["label"], self.db.decrypt(c["token"]), c["config_key"], bool(c["lost"]),
                                     c["daily_cap"], c["provider"], ai.Options.from_json(c["options"]))
                       for c in conn.execute("SELECT * FROM claude_accounts WHERE user_id = ? ORDER BY id", (uid,)))
        subs = {s["project_id"]: subscription_of(s)
                for s in conn.execute("SELECT * FROM subscriptions WHERE user_id = ?", (uid,))}
        slacks = tuple(SlackAccount(self.db.decrypt(s["token"]), s["slack_user_id"], s["team"], bool(s["lost"]), s["host"], s["id"])
                       for s in conn.execute("SELECT * FROM slack_accounts WHERE user_id = ? ORDER BY id", (uid,)))
        c = conn.execute("SELECT * FROM chat_accounts WHERE user_id = ?", (uid,)).fetchone()
        chat = ChatAccount(self.db.decrypt(c["url"]), bool(c["lost"])) if c else None
        paused = bool(row["paused"] or conn.execute(f"SELECT {UNDECIDED}").fetchone()[0])  # noqa: S608 (a constant)
        return User(uid, row["display_name"], row["email"], paused, jira, github, claude, subs, slacks,
                    Limits.from_json(row["limits"]), chat)

    def set_paused(self, user_id: int, paused: bool) -> None:
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE users SET paused = ? WHERE id = ?", (int(paused), user_id))

    def set_limits(self, user_id: int, limits: Limits) -> None:
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE users SET limits = ? WHERE id = ?", (limits.to_json(), user_id))

    def limits(self, user_id: int) -> Limits:
        """The developer's limits alone, without loading (and decrypting) their accounts."""
        with closing(self.db.connect()) as conn:
            row = conn.execute("SELECT limits FROM users WHERE id = ?", (user_id,)).fetchone()
        return Limits.from_json(row[0] if row else None)

    # What the developer did (services record it; shown on their Activity tab)

    def record(self, user_id: int, action: str, detail: str = "") -> None:
        """`detail`: a label, login or project name. Never a secret, and nothing about a Jira account,
        so removing one leaves none of its data here. The latest KEPT_ACTIVITY are kept."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("INSERT INTO activity (user_id, at, action, detail) VALUES (?, ?, ?, ?)",
                         (user_id, time.time(), action, detail[:100]))
            conn.execute("DELETE FROM activity WHERE user_id = ? AND id NOT IN "
                         "(SELECT id FROM activity WHERE user_id = ? ORDER BY id DESC LIMIT ?)", (user_id, user_id, KEPT_ACTIVITY))

    def activity(self, user_id: int, activity_filter: ActivityFilter | None = None) -> ActivityPage:
        """What the developer did that the filter finds, newest first, one page of it. A page past the last gives the last."""
        f = activity_filter or ActivityFilter()
        where, args = ["user_id = ?"], [user_id]
        if f.text:
            like = "%" + f.text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(action LIKE ? ESCAPE '\\' OR detail LIKE ? ESCAPE '\\')")
            args += [like] * 2
        if f.kind:
            patterns = TYPES[f.kind][1]
            where.append("(" + " OR ".join("action LIKE ?" for _ in patterns) + ")")
            args += patterns
        if f.period:
            where.append("at >= ?")
            args.append(time.time() - PERIODS[f.period][1])
        sql_where = " AND ".join(where)  # only the fixed conditions above; every value is a parameter
        with closing(self.db.connect()) as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM activity WHERE {sql_where}", args).fetchone()[0]  # noqa: S608
            f = replace(f, page=min(f.page, max(1, -(-total // ACTIVITY_PAGE))))
            rows = [tuple(r) for r in conn.execute(
                f"SELECT at, action, detail FROM activity WHERE {sql_where} ORDER BY id DESC LIMIT ? OFFSET ?",  # noqa: S608
                (*args, ACTIVITY_PAGE, (f.page - 1) * ACTIVITY_PAGE))]
        return ActivityPage(rows, total, f)

    def delete(self, user_id: int) -> list[str]:
        """Removes the developer with their accounts, sessions, subscriptions and runs. Each project
        they own passes to its longest-standing other member; one without other members is deleted.
        Returns the config keys of their Claude accounts, so those dirs can be deleted."""
        with closing(self.db.connect()) as conn, conn:
            keys = [r[0] for r in conn.execute("SELECT config_key FROM claude_accounts WHERE user_id = ?", (user_id,))]
            pass_ownership(conn, user_id)
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        self.db.forget_copies()
        return keys
