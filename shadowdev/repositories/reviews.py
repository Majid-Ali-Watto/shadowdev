"""Pull requests in review: the ones ShadowDev opened, watched for review comments, and the ones a
developer was asked in Slack to review."""
import sqlite3
import time
from contextlib import closing

from .database import Database

KEPT_SECONDS = 30 * 24 * 3600  # a review request is forgotten after this long
OUTCOMES_KEPT_SECONDS = 365 * 24 * 3600  # how PRs ended is kept this long


class ReviewRepository:
    def __init__(self, db: Database):
        self.db = db

    # PRs ShadowDev opened

    def track_pr(self, user_id: int, project_id: int, repo: str, github: str, number: int, branch: str,
                 slack: tuple[str, str] | None, model: str = "") -> None:
        """`slack`: (channel, timestamp) of the message that asked for its review. `model`: the Claude
        model(s) its run worked with ("haiku (high) → sonnet (high)"); the last one made the change."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO pull_requests (user_id, project_id, repo, github, number, branch, "
                         "slack_channel, slack_ts, model, opened) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (user_id, project_id, repo, github, number, branch, *(slack or (None, None)),
                          model.rsplit(" → ", 1)[-1], time.time()))

    def set_pr_slack(self, user_id: int, github: str, number: int, slack: tuple[str, str]) -> None:
        """The message that asked for the review of a PR already tracked: (channel, timestamp)."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE pull_requests SET slack_channel = ?, slack_ts = ? WHERE user_id = ? AND github = ? "
                         "AND number = ?", (*slack, user_id, github, number))

    def tracked_prs(self) -> list[sqlite3.Row]:
        with closing(self.db.connect()) as conn:
            return conn.execute("SELECT * FROM pull_requests ORDER BY id").fetchall()

    def pr_handled(self, pr_id: int, newest_comment: str) -> None:
        """Its review comments up to `newest_comment` (their time) were acted on, in one more round."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE pull_requests SET handled_at = ?, rounds = rounds + 1 WHERE id = ?", (newest_comment, pr_id))

    def ci_handled(self, pr_id: int, sha: str) -> None:
        """The failing CI of head commit `sha` was acted on, in one more round."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE pull_requests SET ci_sha = ?, ci_rounds = ci_rounds + 1 WHERE id = ?", (sha, pr_id))

    def conflict_handled(self, pr_id: int, key: str) -> None:
        """Its conflict between those two commits ("head:base") was acted on, in one more round."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE pull_requests SET conflict_key = ?, conflict_rounds = conflict_rounds + 1 WHERE id = ?",
                         (key, pr_id))

    def pr_reminded(self, pr_id: int, at: float) -> None:
        """Its reviewers were reminded, once more, in its Slack thread."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE pull_requests SET reminded_at = ?, reminders = reminders + 1 WHERE id = ?", (at, pr_id))

    def set_pr_review(self, pr_id: int, review: str) -> None:
        """How its review stands, as last read from GitHub (models.overview.PR_STATES)."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE pull_requests SET review = ? WHERE id = ?", (review, pr_id))

    def prs_of(self, user_id: int) -> list[sqlite3.Row]:
        """The developer's PRs being watched, the newest first."""
        with closing(self.db.connect()) as conn:
            return conn.execute("SELECT * FROM pull_requests WHERE user_id = ? ORDER BY id DESC", (user_id,)).fetchall()

    def untrack_pr(self, pr_id: int) -> None:
        with closing(self.db.connect()) as conn, conn:
            conn.execute("DELETE FROM pull_requests WHERE id = ?", (pr_id,))

    def close_pr(self, pr_id: int, merged: bool, project: str, now: float | None = None) -> None:
        """The PR was merged or closed: how it went is kept (pr_outcomes), and it is no longer watched."""
        now = now or time.time()
        with closing(self.db.connect()) as conn, conn:
            conn.execute("DELETE FROM pr_outcomes WHERE closed < ?", (now - OUTCOMES_KEPT_SECONDS,))
            conn.execute("INSERT INTO pr_outcomes (user_id, project_id, project, model, merged, rounds, ci_rounds, "
                         "conflict_rounds, opened, closed) SELECT user_id, project_id, ?, model, ?, rounds, ci_rounds, "
                         "conflict_rounds, opened, ? FROM pull_requests WHERE id = ?", (project, int(merged), now, pr_id))
            conn.execute("DELETE FROM pull_requests WHERE id = ?", (pr_id,))

    def outcomes(self, user_id: int, since: float, by: str) -> list[sqlite3.Row]:
        """How the developer's PRs closed since `since` went, by "project" or "model": name, prs (how
        many closed), merged, untouched (merged with nothing fixed after it opened), rounds, ci_rounds,
        conflict_rounds."""
        column = {"project": "project", "model": "model"}[by]
        with closing(self.db.connect()) as conn:
            return conn.execute(
                f"SELECT {column} AS name, COUNT(*) AS prs, SUM(merged) AS merged, "  # noqa: S608 (one of two fixed names)
                "SUM(merged AND rounds = 0 AND ci_rounds = 0 AND conflict_rounds = 0) AS untouched, "
                "SUM(rounds) AS rounds, SUM(ci_rounds) AS ci_rounds, SUM(conflict_rounds) AS conflict_rounds "
                "FROM pr_outcomes WHERE user_id = ? AND closed >= ? "
                f"GROUP BY {column} ORDER BY prs DESC, name", (user_id, since)).fetchall()

    # PRs a developer was asked to review

    def request(self, user_id: int, project_id: int, github: str, number: int, channel: str, ts: str, last_ts: str) -> None:
        """The developer was asked (again) to review the PR, in the Slack thread `ts`; `last_ts` is
        the message that asked."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("DELETE FROM reviews WHERE created < ?", (time.time() - KEPT_SECONDS,))
            conn.execute("INSERT INTO reviews (user_id, project_id, github, number, channel, ts, last_ts, state, created) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, 'requested', ?) ON CONFLICT (user_id, github, number) DO UPDATE SET "
                         "project_id = excluded.project_id, channel = excluded.channel, ts = excluded.ts, "
                         "last_ts = excluded.last_ts, state = 'requested'",
                         (user_id, project_id, github, number, channel, ts, last_ts, time.time()))

    def in_state(self, *states: str) -> list[sqlite3.Row]:
        with closing(self.db.connect()) as conn:
            return conn.execute(f"SELECT * FROM reviews WHERE state IN ({','.join('?' * len(states))}) ORDER BY id",  # noqa: S608
                                states).fetchall()

    def asked_with(self, user_id: int, channel: str, last_ts: str) -> list[str]:
        """The states of the developer's reviews asked for in the Slack message `last_ts`."""
        with closing(self.db.connect()) as conn:
            return [r[0] for r in conn.execute("SELECT state FROM reviews WHERE user_id = ? AND channel = ? AND last_ts = ?",
                                               (user_id, channel, last_ts))]

    def finish(self, review_id: int, state: str) -> None:
        """A review round ended: commented, approved, failed, or closed (nothing more to do)."""
        with closing(self.db.connect()) as conn, conn:
            conn.execute("UPDATE reviews SET state = ?, rounds = rounds + 1 WHERE id = ?", (state, review_id))
