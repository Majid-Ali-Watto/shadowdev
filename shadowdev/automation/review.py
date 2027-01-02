"""Pull requests in review, acting as the developer.

address_review: reviewers commented on a PR ShadowDev opened. Claude makes the changes they ask
for on the PR's branch, the tests run as for any change, the fix is pushed, and each thread is
answered and, when addressed, resolved. Nothing is pushed when the tests fail, and nothing is
done once the PR is approved: the reviewers accepted it with those comments.

fix_ci: the CI checks of a PR ShadowDev opened failed. Claude reads their output and fixes what
in the PR makes them fail, on the PR's branch; the tests run as for any change, and the fix is
pushed. A failure that is not the PR's (flaky, infrastructure) is left, and the PR says so.

fix_conflicts: the PR's base branch moved on, and the PR conflicts with it. Its latest base is
merged into the PR's branch, Claude resolves the conflicts git could not, the tests run as for any
change, and the merge is pushed: never a rebase, so nothing anyone pushed is rewritten.

review_pr: the developer was asked in Slack to review a colleague's PR. Claude reads the diff
and the code (read-only); its findings are posted as a review with comments, or the PR is
approved, and the Slack thread is told. A PR someone approved already, or that another reviewer
has commented on, is left alone: it is reviewed, or being reviewed, by them. Every approval and
review names the head commit it was made on, so a push after it is not approved with it.

Like any run, both work in their own folders, which are deleted when they end (workspace.py).
"""
import logging
import re
import time
from collections.abc import Callable

from ..clients.github import GitHub
from ..clients.messengers import messenger
from ..clients.rest import HTTPError
from ..clients.slack import link
from ..config import Config
from ..models.forge import pr_url
from ..models.project import Project, Repo
from ..models.user import Actor
from . import gitops, guidance
from .agent import EDIT_TOOLS, MODELS, READ_ONLY_TOOLS, ClaudeSession, claude_envs, config_dirs
from .cancel import NEVER, CancelToken
from .pipeline import ask_for_review
from .prompts import (
    CHANGE_SCHEMA,
    REVIEW_SCHEMA,
    ask_usable,
    ci_prompt,
    conflict_prompt,
    cut_diff,
    fenced,
    fix_check,
    fix_prompt,
    fix_schema,
    markers_left,
    review_check,
    review_prompt,
    summary_check,
)
from .timing import Timings
from .verify import Checkout
from .workspace import escalating, heal, run_folders, shown_model

log = logging.getLogger("shadowdev")

# Whose review comments are acted on: people with access to the repository, not any passer-by.
REVIEWERS = {"OWNER", "MEMBER", "COLLABORATOR"}
FAILED_CHECKS = {"failure", "timed_out", "startup_failure"}  # conclusions a change can fix
FAILED_STATUSES = {"failure", "error"}
MAX_LOG_BYTES = 20 * 1024**2  # a GitHub Actions job log bigger than this is not fetched
MAX_LOG_CHARS = 12_000  # the end of each failed job's log, where the error is
MAX_CI_CHARS = 40_000  # all failed checks together
LOG_NOISE_RE = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z |\x1b\[[0-9;]*[A-Za-z]", re.MULTILINE)  # timestamps, colours


def waiting_threads(threads: list[dict], login: str) -> list[dict]:
    """The unresolved threads where a reviewer spoke last: the ones waiting for the PR's author. Each
    keeps only the comments of reviewers and the author: a passer-by's comment earlier in a thread
    never reaches Claude as a colleague's."""
    def heard(c: dict) -> bool:
        return c["association"] in REVIEWERS or c["author"].lower() == login.lower()

    return [{**t, "comments": [c for c in t["comments"] if heard(c)]} for t in threads if not t["resolved"] and t["comments"]
            and t["comments"][-1]["author"].lower() != login.lower() and t["comments"][-1]["association"] in REVIEWERS]


def is_approved(reviews: list[dict]) -> bool:
    """A reviewer with access to the repository approved the PR, and none of them still asks for changes."""
    states = {r["state"] for r in reviews if r["association"] in REVIEWERS}
    return "APPROVED" in states and "CHANGES_REQUESTED" not in states


def review_state(threads: list[dict], verdicts: list[dict], login: str, conflicts: bool, ci_failed: bool) -> str:
    """How a PR the developer opened stands, for their Overview: "conflict", "ci" (its CI fails),
    "changes" (changes requested), "comments:N" (N threads wait for them), "approved:N" (by N
    reviewers) or "waiting" (for a review). The first of those that holds."""
    states = [r["state"] for r in verdicts if r["association"] in REVIEWERS and r["author"].lower() != login.lower()]
    waiting = len(waiting_threads(threads, login))
    return ("conflict" if conflicts else "ci" if ci_failed else "changes" if "CHANGES_REQUESTED" in states
            else f"comments:{waiting}" if waiting else f"approved:{states.count('APPROVED')}" if "APPROVED" in states
            else "waiting")


def reviewed_by_others(pr: dict, reviews: list[dict], threads: list[dict], login: str) -> str | None:
    """Why the developer should not review the PR: it is approved (by anyone, them too), or a
    reviewer other than them and its author has commented on it or asked for changes. None: review it."""
    if any(r["state"] == "APPROVED" for r in reviews):
        return "it is already approved"
    mine = {login.lower(), pr["user"]["login"].lower()}
    others = [r["author"] for r in reviews if r["association"] in REVIEWERS and r["author"].lower() not in mine]
    others += [c["author"] for t in threads for c in t["comments"]
               if c["association"] in REVIEWERS and c["author"].lower() not in mine]
    return f"{others[0]} is already reviewing it" if others else None


def _session(workspace, envs: list[dict], label: str, cfg: Config, cancel: CancelToken, on_model: Callable[[str], None],
             model: str | None = None, effort: str | None = None,
             answers: dict[str, dict] | None = None) -> tuple[ClaudeSession, Callable[[], bool]]:
    """The Claude session that changes a PR's code (standard model to start with, escalating when it can't
    do a change) and its stronger() escalation, as heal() takes it."""
    claude = ClaudeSession(workspace, envs[0], label=label, cfg=cfg, cancel=cancel, model=model, effort=effort,
                           spares=envs[1:], answers=answers)
    return claude, escalating(claude, on_model, label)


def address_review(repo: Repo, number: int, branch: str, slack: tuple[str, str] | None, project: Project, actor: Actor,
                   cfg: Config, github: GitHub, cancel: CancelToken = NEVER, on_model=lambda models: None,
                   later=None) -> tuple[str, str]:
    """`slack`: (channel, timestamp) of the message that asked for the PR's review; the reviewers
    are asked there to look again (outside the developer's working hours, handed to `later`, as by
    ask_for_review). Returns (status, message) like process_issues."""
    label = f"{repo.github}#{number}"
    url = pr_url(repo.github, number)
    timings = Timings(label)
    outcome = "failed"
    try:
        state, threads = github.review_threads(repo.github, number)
        threads = waiting_threads(threads, actor.github.login)
        if state != "OPEN" or not threads:
            outcome = "skipped"
            return outcome, "the pull request is closed" if state != "OPEN" else "no review comments are waiting"
        if is_approved(github.latest_reviews(repo.github, number)):
            outcome = "skipped"
            return outcome, f"{url} is approved: its review comments are left as they are"
        log.info("%s: %d review thread(s) to address for %s", label, len(threads), actor.display_name)
        envs = claude_envs(cfg, actor)
        token = actor.github.token
        with run_folders(cfg, project, f"fix-{repo.name}-{number}", config_dirs(envs)) as (workspace, scratch, gits):
            worktree = workspace / repo.name
            with timings.step(f"clone {repo.name}"):
                clone = gitops.clone(repo.github, branch, worktree, gits / repo.name, token, cancel=cancel)
            checkout = Checkout(label, repo, branch, gitops.head(clone), clone, cancel=cancel)
            model, effort = MODELS["standard"]
            fix = fix_schema(threads)
            claude, stronger = _session(workspace, envs, label, cfg, cancel, on_model, model, effort,
                                        {"fix": fix, "change": CHANGE_SCHEMA})
            with timings.step("Claude change"):
                result = ask_usable(claude, fix_prompt(repo, number, threads, guidance.find(clone, repo.name)), EDIT_TOOLS,
                                    fix, fix_check(threads), "summary")
            answers = {t["id"]: t for t in result["threads"]}
            to_ship, summary, failures = heal(claude, [checkout], scratch, cfg, label, timings, cancel, result["summary"],
                                              stronger)
            if failures:
                github.comment(repo.github, number, "I worked on these review comments, but my change doesn't pass the "
                                                    "tests yet, so nothing is pushed. I'll follow up on them.")
                return outcome, f"review fixes for {url} still fail the tests; nothing pushed"
            cancel.check()
            if to_ship:
                with timings.step("commit and push"):
                    gitops.commit_all(clone, f"Address review comments\n\n{summary}", actor.github.git_name,
                                      actor.github.git_email)
                    gitops.push(clone, repo.github, branch, token)
                log.info("%s: review fixes pushed to %s", label, branch)
            with timings.step("answer and resolve threads"):
                for thread in threads:
                    answer = answers.get(thread["id"])
                    if answer is None:  # not answered by Claude: left as it is, neither answered nor resolved
                        log.warning("%s: no answer for review thread %s", label, thread["id"])
                        continue
                    try:
                        github.reply_to_thread(thread["id"], answer["reply"].strip() or summary)
                        if to_ship and answer["addressed"]:
                            github.resolve_thread(thread["id"])
                    except HTTPError as e:
                        log.warning("%s: could not answer a review thread: %s", label, e)
            outcome = "done"
            if not to_ship:
                return outcome, f"answered the review comments on {url}; no code needed changing"
            ask_for_review(actor, project, "", [(repo, url)], label, slack, again=True, done="Review comments addressed.",
                           later=later)
            return outcome, f"review comments addressed on {url}"
    finally:
        timings.report(outcome)


def failed_checks(github: GitHub, owner_repo: str, sha: str) -> list[dict] | None:
    """The CI checks and statuses that failed on the commit, [{name, url, job (a GitHub Actions job
    ID, for its log) or None, text}]; None while any is still running, so all failures are seen at once."""
    runs, statuses = github.check_runs(owner_repo, sha), github.statuses(owner_repo, sha)
    if any(r["status"] != "completed" for r in runs) or any(s["state"] == "pending" for s in statuses):
        return None
    failed = []
    for r in runs:
        if r.get("conclusion") in FAILED_CHECKS:
            output = r.get("output") or {}
            failed.append({"name": r["name"], "url": r.get("html_url") or "",
                           "job": r["id"] if r.get("log") or (r.get("app") or {}).get("slug") == "github-actions" else None,
                           "text": "\n".join(str(output.get(k) or "") for k in ("title", "summary", "text")).strip()})
    for st in statuses:
        if st["state"] in FAILED_STATUSES:
            failed.append({"name": st["context"], "url": st.get("target_url") or "", "job": None,
                           "text": st.get("description") or ""})
    return failed


def ci_output(github: GitHub, owner_repo: str, check: dict, label: str) -> str:
    """What a failed check said: the end of its job's log, or else its own summary."""
    text = check["text"]
    if check["job"]:
        try:
            text = LOG_NOISE_RE.sub("", github.job_log(owner_repo, check["job"], MAX_LOG_BYTES))
        except HTTPError as e:  # e.g. a token without Actions read access: the summary will do
            log.warning("%s: could not read the log of %s: %s", label, check["name"], e)
    return fenced("ci_check", text[-MAX_LOG_CHARS:] or "(no output)", name=check["name"])


def fix_ci(repo: Repo, number: int, branch: str, sha: str, project: Project, actor: Actor, cfg: Config, github: GitHub,
           cancel: CancelToken = NEVER, on_model=lambda models: None) -> tuple[str, str]:
    """The CI of the PR's head commit `sha` failed. Returns (status, message) like process_issues."""
    label = f"{repo.github}#{number}"
    url = pr_url(repo.github, number)
    timings = Timings(label)
    outcome = "skipped"
    try:
        pr = github.pr(repo.github, number)
        if pr["state"] != "open":
            return outcome, f"{url} is closed"
        if pr["head"]["sha"] != sha:
            return outcome, f"new commits were pushed to {url} since its CI failed; their CI is checked in turn"
        checks = failed_checks(github, repo.github, sha)
        if not checks:
            return outcome, f"the CI of {url} no longer fails" if checks is not None else f"the CI of {url} is running again"
        outcome = "failed"
        names = ", ".join(c["name"] for c in checks)
        log.info("%s: CI failed (%s) for %s", label, names, actor.display_name)
        with timings.step("CI output and diff"):
            failures = "\n\n".join(ci_output(github, repo.github, c, label) for c in checks)[-MAX_CI_CHARS:]
            try:
                diff = cut_diff(github.pr_diff(repo.github, number))
            except HTTPError as e:
                if e.status != 413:
                    raise
                diff = "(too large to show: read the changed files)"
        envs = claude_envs(cfg, actor)
        with run_folders(cfg, project, f"ci-{repo.name}-{number}", config_dirs(envs)) as (workspace, scratch, gits):
            worktree = workspace / repo.name
            with timings.step(f"clone {repo.name}"):
                clone = gitops.clone(repo.github, branch, worktree, gits / repo.name, actor.github.token, cancel=cancel)
            commit = gitops.head(clone)
            if commit != sha:
                outcome = "skipped"
                return outcome, f"new commits were pushed to {url} since its CI failed; their CI is checked in turn"
            checkout = Checkout(label, repo, branch, commit, clone, cancel=cancel)
            model, effort = MODELS["standard"]
            claude, stronger = _session(workspace, envs, label, cfg, cancel, on_model, model, effort)
            with timings.step("Claude change"):
                summary = ask_usable(claude, ci_prompt(repo, pr, diff, [failures], guidance.find(clone, repo.name)),
                                     EDIT_TOOLS, CHANGE_SCHEMA, summary_check, "summary")["summary"]
            to_ship, summary, left = heal(claude, [checkout], scratch, cfg, label, timings, cancel, summary, stronger)
            if left:
                github.comment(repo.github, number, f"CI failed ({names}). I worked on a fix, but it doesn't pass the "
                                                    "tests yet, so nothing is pushed. I'll follow up.")
                return outcome, f"the fix for the failing CI of {url} still fails the tests; nothing pushed"
            cancel.check()
            outcome = "done"
            if not to_ship:
                github.comment(repo.github, number, f"CI failed ({names}). I looked into it and changed nothing: {summary}")
                return outcome, f"looked into the failing CI of {url}; no code change: it needs a human"
            with timings.step("commit and push"):
                gitops.commit_all(clone, f"Fix failing CI checks\n\n{summary}", actor.github.git_name,
                                  actor.github.git_email)
                gitops.push(clone, repo.github, branch, actor.github.token)
            log.info("%s: CI fix pushed to %s", label, branch)
            github.comment(repo.github, number, f"CI failed ({names}). Pushed a fix: {summary}")
            return outcome, f"fix for the failing CI pushed to {url}"
    finally:
        timings.report(outcome)


def fix_conflicts(repo: Repo, number: int, branch: str, project: Project, actor: Actor, cfg: Config, github: GitHub,
                  cancel: CancelToken = NEVER, on_model=lambda models: None) -> tuple[str, str]:
    """The PR conflicts with its base branch. Returns (status, message) like process_issues."""
    label = f"{repo.github}#{number}"
    url = pr_url(repo.github, number)
    timings = Timings(label)
    outcome = "skipped"
    try:
        pr = github.pr(repo.github, number)
        if pr["state"] != "open":
            return outcome, f"{url} is closed"
        if pr.get("mergeable") is not False:
            return outcome, f"{url} no longer conflicts with {pr['base']['ref']}"
        outcome, base = "failed", pr["base"]["ref"]
        envs = claude_envs(cfg, actor)
        token, who = actor.github.token, (actor.github.git_name, actor.github.git_email)
        with run_folders(cfg, project, f"merge-{repo.name}-{number}", config_dirs(envs)) as (workspace, scratch, gits):
            worktree = workspace / repo.name
            with timings.step(f"clone {repo.name} and merge {base}"):
                clone = gitops.clone(repo.github, branch, worktree, gits / repo.name, token, shallow=False, cancel=cancel)
                base_commit, files = gitops.start_merge(clone, repo.github, base, token, *who)
            log.info("%s: %s merged in; %d file(s) in conflict for %s", label, base, len(files), actor.display_name)
            # Tested like a change cut from the new base: only failures that base doesn't have count.
            checkout = Checkout(label, repo, base, base_commit, clone, cancel=cancel)
            model, effort = MODELS["standard"]
            claude, stronger = _session(workspace, envs, label, cfg, cancel, on_model, model, effort)
            summary = ""
            if files:
                with timings.step("Claude resolves conflicts"):
                    summary = ask_usable(claude, conflict_prompt(repo, pr, base, files, guidance.find(clone, repo.name)),
                                         EDIT_TOOLS, CHANGE_SCHEMA,
                                         lambda r: _conflict_check(r, markers_left(worktree, files)), "summary")["summary"]
            to_ship, summary, left = heal(claude, [checkout], scratch, cfg, label, timings, cancel, summary, stronger)
            if left:
                github.comment(repo.github, number, f"This conflicts with {base} now. I merged {base} in and worked on "
                                                    "the conflicts, but the result doesn't pass the tests yet, so nothing "
                                                    "is pushed. I'll follow up.")
                return outcome, f"the merge of {base} into {url} still fails the tests; nothing pushed"
            cancel.check()
            if not to_ship:  # the branch has everything of base already
                outcome = "skipped"
                return outcome, f"{url} already has everything of {base}"
            with timings.step("commit and push"):
                gitops.commit_all(clone, f"Merge {base} into {branch}" + (f"\n\n{summary}" if summary else ""), *who)
                gitops.push(clone, repo.github, branch, token)
            log.info("%s: %s merged into %s and pushed", label, base, branch)
            outcome = "done"
            resolved = f" and resolved the conflicts in {', '.join(files)}: {summary}" if files else "."
            github.comment(repo.github, number, f"{base} had moved on and conflicted with this. Merged it in{resolved}")
            return outcome, f"{base} merged into {url}" + (f", {len(files)} conflict(s) resolved" if files else "")
    finally:
        timings.report(outcome)


def _conflict_check(result: dict, markers: str | None) -> tuple[dict, str | None]:
    """A conflict resolution's summary, and that no conflict marker is left in the files."""
    cleaned, problem = summary_check(result)
    return cleaned, problem or markers


def review_pr(repo: Repo, number: int, thread: tuple[str, str], project: Project, actor: Actor, cfg: Config,
              github: GitHub, cancel: CancelToken = NEVER, on_model=lambda models: None) -> tuple[str, str, str]:
    """`thread`: (channel, timestamp) of the Slack message that asked; ShadowDev answers there, as
    the developer. Returns (status, message, what became of the request: commented, approved,
    or closed when there is nothing to review, or the PR changed while it was read)."""
    label = f"{repo.github}#{number}"
    timings = Timings(label)
    outcome = "failed"

    def say(text: str) -> None:  # starts with one of services.slack_commands.OWN_STARTS: not read as the developer's own words
        if not actor.settings.at_work(time.time()):  # outside working hours only the reactions say how it went
            log.info("%s: outside working hours: not answering in the Slack thread", label)
            return
        try:
            messenger(actor.slack).post(thread[0], text, thread[1])
        except HTTPError as e:
            log.warning("%s: could not answer in Slack: %s", label, e)

    try:
        pr = github.pr(repo.github, number)
        url, sha = pr["html_url"], pr["head"]["sha"]  # the head commit this review is about
        refusal = ("it is closed" if pr["state"] != "open"
                   else "it is your own" if pr["user"]["login"].lower() == actor.github.login.lower()
                   else "it comes from a fork" if ((pr["head"].get("repo") or {}).get("full_name") or "").lower() != repo.github.lower()
                   else None)
        threads = []
        if not refusal:
            _, threads = github.review_threads(repo.github, number)
            refusal = reviewed_by_others(pr, github.latest_reviews(repo.github, number), threads, actor.github.login)
        if refusal:
            outcome = "skipped"
            return outcome, f"{url} was not reviewed: {refusal}", "closed"
        head, base = pr["head"]["ref"], pr["base"]["ref"]
        if actor.settings.approves_unreviewed(head, base):
            # Between branches the developer chose: approval only. Nothing is said in Slack; the
            # message that asked gets its tick (services/reviews).
            cancel.check()
            github.create_review(repo.github, number, "APPROVE", "", commit_id=sha)
            outcome = "done"
            log.info("%s: approved for %s without a review (%s into %s)", label, actor.display_name, head, base)
            return outcome, f"approved {url} without a review: {head} into {base} needs approval only", "approved"
        say(f"Reviewing {link(url, f'PR {number}')}")
        log.info("%s: reviewing for %s", label, actor.display_name)
        with timings.step("diff"):
            diff = cut_diff(github.pr_diff(repo.github, number))
        envs = claude_envs(cfg, actor)
        with run_folders(cfg, project, f"review-{repo.name}-{number}", config_dirs(envs)) as (workspace, scratch, gits):
            with timings.step(f"clone {repo.name}"):
                clone = gitops.clone(repo.github, head, workspace / repo.name, gits / repo.name, actor.github.token,
                                     cancel=cancel)
            if gitops.head(clone) != sha:  # the branch moved on since the diff was read: that is not what is reviewed
                outcome = "skipped"
                return outcome, f"{url} was updated while it was read; not reviewed", "closed"
            with timings.step("instructions from the base branch"):
                # The repository's instructions for AI tools, as on the base branch: the PR can't
                # change how it is judged. Cloned outside the workspace; only those files are copied in.
                base_clone = gitops.clone(repo.github, base, scratch / "base" / repo.name, gits / f"base-{repo.name}",
                                          actor.github.token, cancel=cancel)
                guides = guidance.find(base_clone, f"{guidance.COPY_DIR}/{repo.name}")
                guidance.copy_into(guides, base_clone.path, workspace)
            claude = ClaudeSession(workspace, envs[0], label=label, cfg=cfg, cancel=cancel, spares=envs[1:])
            on_model(shown_model(claude))
            with timings.step("Claude review"):
                result = ask_usable(claude, review_prompt(repo, pr, diff, threads, guides), READ_ONLY_TOOLS, REVIEW_SCHEMA,
                                    review_check, "review")
        cancel.check()
        outcome = "done"
        if result["verdict"] == "approve" and actor.settings.review_approve:
            github.create_review(repo.github, number, "APPROVE", result["summary"], commit_id=sha)
            say(f"Approved {link(url, f'PR {number}')} ✅")
            return outcome, f"approved {url}", "approved"
        if result["verdict"] == "approve":  # the developer approves themselves: say only that nothing must change
            github.create_review(repo.github, number, "COMMENT", f"Nothing that must change. {result['summary']}", commit_id=sha)
            say(f"Reviewed {link(url, f'PR {number}')}, nothing blocking")
            return outcome, f"reviewed {url}: nothing to change; not approved, as chosen", "approved"
        comments = result["comments"]
        try:
            github.create_review(repo.github, number, "COMMENT", result["summary"], comments, commit_id=sha)
        except HTTPError as e:
            if e.status != 422:
                raise
            # A comment was not on a line of the diff: GitHub refuses the whole review. Post them as text.
            listed = "\n".join(f"- `{c['path']}:{c['line']}` {c['body']}" for c in comments)
            github.create_review(repo.github, number, "COMMENT", f"{result['summary']}\n\n{listed}", commit_id=sha)
        say(f"Comments added on {link(url, f'PR {number}')} ({len(comments)})")
        return outcome, f"{len(comments)} review comment(s) on {url}", "commented"
    finally:
        timings.report(outcome)
