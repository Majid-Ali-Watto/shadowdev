"""The pipeline for one or more Jira issues (bugs, tasks/stories) of one project, fixed together
on one branch, acting as the developer they are assigned to. A single issue is a group of one.

1. per repo: a shallow clone of the developer's base branch (or the latest release branch, or
   the default branch), with their token, on a new branch named after the issue key(s), all
   inside one workspace (worktrees/<project id>-<BRANCH>/<repo>); each issue moves to "In Progress"
2. a small model rates how hard the issues are, which picks the model for the rest of the run;
   Claude analyses the workspace (read-only) -> per issue, a root cause (bug) or plan (task)
   to Jira, and for bugs the fix version; the repos to change. An issue too unclear to work on
   gets questions instead, and waits for the answer: on the ticket for its reporter (what is
   wanted), or for the developer (a costly technical decision). What Claude decided itself is
   listed in the PR as its assumptions
3. Claude edits and creates files -> each changed repo is set up and tested in a sandbox ->
   new failures fed back (self-heal). A reviewer reads the change, and in a project of several repos
   checks that what one calls of another still matches; what it finds is fixed and tested again
   (self_review.py). For bugs, its regression tests must fail on the base branch
4. per changed repo: commit as the developer, push with their GitHub token, PR into the base
   branch; PR links commented on each issue, which moves to "In Review"

An issue sent back after its PRs (reopened, with a comment saying why) continues on its branch,
and an open PR is updated rather than a new one opened.

No code stays on the server: when the run ends, however it ends, the workspace, the git dirs, the
test reports and Claude's transcript of the run are deleted. Only a dry run keeps its workspace.

Prompts and answer checks are in prompts.py; running and judging the tests in verify.py; the run's
folders and the self-heal loop in workspace.py.
"""
import logging
import re
import smtplib
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from ..clients.chat import Webhook
from ..clients.github import GitHub
from ..clients.jira import Jira
from ..clients.mail import send_mail
from ..clients.messengers import messenger
from ..clients.rest import HTTPError
from ..clients.slack import escape as slack_escape
from ..clients.slack import link, link_issues
from ..config import Config
from ..models.forge import compare_url, host_of, name_of, pulls_url
from ..models.issue import NO_CHANGE, PLAN_HEAD, PRS_UNOPENED, ROOT_CAUSE_HEAD, TESTS_FAILING, Issue
from ..models.project import Project, Repo
from ..models.publication import Change, Publication
from ..models.tracker import issue_url
from ..models.user import Actor
from ..views import emails
from . import gitops, guidance, limits, rules
from .agent import (
    EDIT_TOOLS,
    FIXED_MODELS,
    MODELS,
    READ_ONLY_TOOLS,
    SMALL_MODEL_EFFORT,
    TRIAGE_MODEL,
    ClaudeSession,
    claude_envs,
    config_dirs,
)
from .cancel import NEVER, Cancelled, CancelToken
from .prompts import (
    CHANGE_SCHEMA,
    REGRESSION_SCHEMA,
    TRIAGE_SCHEMA,
    analysis_check,
    analysis_prompt,
    analysis_schema,
    ask_usable,
    change_prompt,
    regression_check,
    regression_prompt,
    regression_retry_prompt,
    reopened_text,
    self_review_schema,
    summary_check,
    triage_prompt,
)
from .self_review import review_change
from .timing import Timings
from .verify import Checkout, changed_paths, reproduces
from .workspace import escalating, heal, run_folders

log = logging.getLogger("shadowdev")

MAX_GROUP = 10  # issues fixed together on one branch
# Files attached to the issues are put here in the workspace for Claude to read: beside the
# clones (a repo's folder never starts with "_"), so they are never committed.
ATTACHMENTS_DIR = "_attachments"
ATTACHMENT_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".txt", ".log", ".md", ".json", ".csv", ".xml",
                    ".yaml", ".yml", ".har"}
MAX_ATTACHMENTS = 10  # per issue: the latest ones
MAX_ATTACHMENT_BYTES = 10 * 1024**2
MAX_TITLE_CHARS = 200  # GitHub refuses PR titles over 256 characters; a Jira summary can be 255
REGRESSION_ATTEMPTS = 2  # a bug's regression test that passes without the fix goes back to Claude once


def branch_name(keys: list[str]) -> str:
    """MAR-1 for one issue; for issues fixed together, their keys, with three or more consecutive
    ones as a range, so ten issues don't make a branch name of ten keys: MAR-1_MAR-2,
    MAR-1-to-MAR-10, MAR-1-to-MAR-4_MAR-7. The name says exactly which issues it covers."""
    return rules.compact_keys(keys)


def handled_by(branch: str, key: str) -> bool:
    """The branch is a run's (see branch_name; also the older MAR-1_MAR-2_MAR-3) and covers the issue."""
    return key in (rules.branch_keys(branch) or ())


# Jira and workspace helpers

def move_issue(jira: Jira, key: str, path: tuple[str, ...]) -> None:
    """Walk the issue's Jira status along `path`. A workflow that does not allow it is
    logged, not fatal: the code work matters more than the status."""
    try:
        status, moved = jira.move_along(key, list(path))
    except HTTPError as e:
        log.warning("%s: could not move the issue to %s: %s", key, path[-1], e)
        return
    if moved:
        log.info("%s: Jira status → %s", key, " → ".join(moved))
    if status.lower() != path[-1].lower():
        log.warning("%s: issue is in %r; no transition from there towards %r", key, status, path[-1])


def move_back(jira: Jira, issue: Issue, project: Project) -> None:
    """A run that failed without pushing anything: the issue goes back to the status it had
    before the run, back along the start statuses, as far as the workflow allows."""
    if issue.status and issue.status.lower() != project.start_statuses[-1].lower():
        move_issue(jira, issue.key, (*reversed(project.start_statuses[:-1]), issue.status))


def fetch_attachments(jira: Jira, issues: list[Issue], workspace: Path, label: str) -> None:
    """Put the issues' attached screenshots, logs and documents in the workspace, for Claude to
    read. They are untrusted, like the issue text: only known file types of a sane size are
    fetched, under names made safe, and they are data, never run. One that can't be fetched
    is skipped."""
    for issue in issues:
        wanted = []
        for item in issue.fields.get("attachment") or []:
            name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(str(item.get("filename") or "")).name).lstrip(".")
            size = item.get("size")
            if (str(item.get("id") or "").isdigit() and Path(name).suffix.lower() in ATTACHMENT_TYPES
                    and isinstance(size, int) and 0 < size <= MAX_ATTACHMENT_BYTES):
                wanted.append((str(item["id"]), name[-100:]))
        folder = workspace / ATTACHMENTS_DIR / issue.key
        for attachment_id, name in wanted[-MAX_ATTACHMENTS:]:
            try:
                data = jira.attachment(attachment_id, MAX_ATTACHMENT_BYTES)
            except HTTPError as e:
                log.warning("%s: attachment %s of %s not fetched: %s", label, name, issue.key, e)
                continue
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            path = folder / f"{attachment_id}-{name}"
            path.write_bytes(data)
            path.chmod(0o600)
            issue.attachments.append(str(path.relative_to(workspace)))
        if issue.attachments:
            log.info("%s: %d attachment(s) of %s for Claude to read", label, len(issue.attachments), issue.key)


# Review requests in Slack, as the developer

def _mentions(members) -> str:
    return " ".join(f"<@{member}>" for member in members)


def _titled(title: str, project: Project) -> str:
    """A PR's title for Slack, with the issue keys it starts with linked to Jira: "MAR-12: summary"."""
    keys = rules.ISSUE_KEYS_RE.findall(title.partition(": ")[0])
    return link_issues(slack_escape(title), project.site_url, keys)


def ask_for_review(actor: Actor, project: Project, title: str, opened: list[tuple[Repo, str]], label: str,
                   thread: tuple[str, str] | None = None, again: bool = False, done: str = "",
                   later: Callable[[str, str, str], None] | None = None) -> tuple[str, str] | None:
    """Ask in the project's Slack channel, as the developer, for review of the PRs, mentioning
    each repo's reviewers (`thread`: as a reply to that earlier request): "Kindly review these PRs:
    <title>", the PRs, "Thanks". `done`: what changed since they last looked, said first. Returns
    (channel, timestamp) of the message; None without Slack, or when it could not be posted: not fatal.
    `later(channel, text, thread timestamp)`: given, a reply outside the developer's working hours
    is handed to it, to be posted in those hours, instead of now."""
    channel = thread[0] if thread else project.slack_channel
    if not opened:
        return None
    ask = f"Kindly review {'this PR' if len(opened) == 1 else 'these PRs'}{' again' if again else ''}"
    ask = f"{done} {ask}".lstrip() + (f": {_titled(title, project)}" if title else ".")
    lines = [f"• {repo.name}: {link(url)} {_mentions(repo.reviewers)}".rstrip() for repo, url in opened]
    text = "\n".join([ask, *lines, "Thanks"])
    if not thread:
        ask_in_chat(actor, project, "\n".join([ask, *(f"• {repo.name}: {link(url)}" for repo, url in opened)]), label)
    if not (actor.slack and actor.slack.is_on(channel)):
        return None
    if later and thread and not actor.settings.at_work(time.time()):
        later(channel, text, thread[1])
        log.info("%s: outside working hours: the review request waits for them", label)
        return thread
    try:
        ts = messenger(actor.slack).post(channel, text, thread and thread[1])
    except HTTPError as e:
        log.warning("%s: could not ask for review in Slack: %s", label, e)
        return None
    log.info("%s: review asked for in Slack", label)
    return thread or (channel, ts)


def ask_for_reviews(actor: Actor, project: Project, entries: list[tuple[str, Repo, str]], label: str
                    ) -> tuple[str, str] | None:
    """One request, as the developer, for the PRs of several runs started together. `entries`:
    (the run's title, the repo, its PR). A section per repo, headed by its name
    and its reviewers, with each PR under its issue. Returns (channel, timestamp) of the message;
    None without Slack, or when it could not be posted."""
    if not entries:
        return None
    sections, plain = [], []  # plain: for a chat that does not know Slack's member IDs
    for repo in project.repos:
        prs = [(title, url) for title, r, url in entries if r.name == repo.name]
        if not prs:
            continue
        head = f"*{repo.name}* {_mentions(repo.reviewers)}".rstrip()
        lines = [f"• {_titled(title, project)}\n   {link(url)}" for title, url in prs]
        sections.append("\n".join([head, *lines]))
        plain.append("\n".join([f"*{repo.name}*", *lines]))
    ask_in_chat(actor, project, "\n\n".join(["Kindly review these PRs:", *plain]), label)
    if not (actor.slack and actor.slack.is_on(project.slack_channel)):
        return None
    try:
        ts = messenger(actor.slack).post(project.slack_channel, "\n\n".join(["Kindly review these PRs:", *sections, "Thanks"]))
    except HTTPError as e:
        log.warning("%s: could not ask for review in Slack: %s", label, e)
        return None
    log.info("%s: review asked for in Slack, for %d PR(s)", label, len(entries))
    return project.slack_channel, ts


def ask_in_chat(actor: Actor, project: Project, text: str, label: str) -> None:
    """The review request in the team's Teams, Discord or Google Chat, when the project has its webhook. A webhook
    posts under its own name, so the developer signs; it can't be read, so nothing is followed up there. Not fatal."""
    if not project.chat_webhook:
        return
    try:
        chat = Webhook(project.chat_webhook)
        chat.post(f"{text}\nThanks, {slack_escape(actor.display_name)}")
        log.info("%s: review asked for in %s", label, chat.name)
    except HTTPError as e:
        log.warning("%s: could not ask for review in the team's chat: %s", label, e)


def notify_developer(actor: Actor, cfg: Config, kind: str, subject: str, text: str, label: str, site_url: str = "",
                     keys=(), html: str = "") -> None:
    """Tell the developer `kind` (Settings.tells) the ways they chose for it in the project:
    in their own Slack direct messages (without Slack: their chat webhook), and by email (if the server can
    send it), with the issue `keys` in it linked to their issues on `site_url`. Not fatal: the run's
    message on their page says the same. `html`: the email's, beside its text."""
    if actor.settings.tells(kind, "slack") and (actor.slack or actor.chat):
        said = link_issues(slack_escape(text), site_url, keys) if site_url else slack_escape(text)
        try:
            if actor.slack:
                messenger(actor.slack).post(actor.slack.user_id, said)
            else:
                Webhook(actor.chat.url).post(said)
            log.info("%s: %s told in %s", label, actor.display_name, "Slack" if actor.slack else "their chat")
        except HTTPError as e:
            log.warning("%s: could not tell the developer in %s: %s", label, "Slack" if actor.slack else "their chat", e)
    if actor.settings.tells(kind, "email"):
        email_developer(actor, cfg, subject, text + issue_links(site_url, keys), label, html)


def decision_message(for_developer: dict[str, list[str]]) -> tuple[str, str]:
    """(subject, text) telling the developer a run needs their decision on these issues' questions."""
    asked = "\n".join(f"{key}: {q}" for key, qs in for_developer.items() for q in qs)
    return (f"{', '.join(for_developer)}: your decision is needed",
            f"Your decision is needed before work on {', '.join(for_developer)} goes on:\n{asked}\n"
            "Answer in a note (a line per issue, like the questions) when you run it again from Run issues now.")


def email_developer(actor: Actor, cfg: Config, subject: str, text: str, label: str, html: str = "") -> bool:
    """Email the developer at the address of the project's Jira account. False when it wasn't sent."""
    if not (cfg.smtp and actor.email):
        log.warning("%s: could not email %s: %s", label, actor.display_name,
                    "there is no SMTP server (Server tab)" if not cfg.smtp else "their Jira account shows no email")
        return False
    try:
        send_mail(cfg.smtp, actor.email, subject, text, html)
    except (OSError, smtplib.SMTPException) as e:
        log.warning("%s: could not email %s: %s", label, actor.display_name, e)
        return False
    log.info("%s: %s told by email", label, actor.display_name)
    return True


def issue_links(site_url: str, keys) -> str:
    """The issues' addresses, for a plain-text message."""
    lines = [f"{key}: {issue_url(site_url, key)}" for key in keys] if site_url else []
    return "\n\n" + "\n".join(lines) if lines else ""


def comment_all(jira: Jira, issues: list[Issue], text: str) -> None:
    for issue in issues:
        jira.comment(issue.key, text)


def select_issues(keys: list[str], project: Project, actor: Actor, jira: Jira) -> tuple[list[Issue], list[str]]:
    """The issues this run may work on, fetched from Jira itself rather than trusting the
    webhook payload or the form; and why the others are skipped. The reasons are kept on the
    run's page, so they never name the developer."""
    issues, skipped = [], []
    for key in keys:
        fields = jira.get_issue(key)["fields"]
        kind = project.issue_kind(fields)
        if (fields.get("project") or {}).get("key") not in project.jira_projects:
            skipped.append(f"{key}: not in a Jira project of {project.name}")
        elif rules.assignee(fields) != actor.jira_account_id:
            skipped.append(f"{key}: not assigned to you")
        elif not rules.wanted(kind, actor.mode):
            skipped.append(f"{key}: issue type {(fields.get('issuetype') or {}).get('name')!r} is not automated for you")
        else:
            issues.append(Issue(key, fields, kind, me=actor.jira_account_id))
    return issues, skipped


def earlier_work(project: Project, branch: str, remote: dict[str, list[str]], github: GitHub, token: str,
                 publish: bool, label: str) -> dict[str, dict | None]:
    """For an issue sent back after the PRs of an earlier run, what to continue: per repo that has the run's
    branch, its open PR (the run pushes to it), or None (the run continues the branch and opens a
    PR). A branch whose PR was merged, with nothing pushed since, is not continued: its work is in
    the base branch, so the branch is deleted (unless this is a dry run) and the repo starts afresh."""
    kept = {}
    for repo in project.repos:
        if branch not in remote[repo.name]:
            continue
        prs = github.prs_for_branch(repo.github, branch)
        open_pr = next((p for p in prs if p["state"] == "open"), None)
        merged = next((p for p in prs if p.get("merged_at")), None)
        if open_pr:
            kept[repo.name] = open_pr
        elif merged and gitops.remote_branch_sha(repo.github, token, branch) == merged["head"]["sha"]:
            if publish:
                github.delete_branch(repo.github, branch)
            log.info("%s: %s branch %s was merged in %s; starting afresh from the base branch", label, repo.name,
                     branch, merged["html_url"])
        else:
            kept[repo.name] = None
    return kept


# Regression tests: a bug fix must come with one that fails without the fix

def regression_tests(checkouts: list[Checkout], named: list[str], scratch: Path) -> list[tuple[Checkout, list[str]]]:
    """The test files Claude named (repo/path) per repo, kept only when the change adds or modifies them."""
    found = []
    for c in checkouts:
        prefix = c.repo.name + "/"
        wanted = {t.removeprefix("./")[len(prefix):] for t in named if t.removeprefix("./").startswith(prefix)}
        tests = sorted(wanted & changed_paths(c, scratch))
        if tests:
            found.append((c, tests))
    return found


def prove_regression(claude, checkouts: list[Checkout], to_ship: list[Checkout], scratch: Path, cfg: Config, label: str,
                     timings: Timings, cancel: CancelToken, stronger: Callable[[], bool]
                     ) -> tuple[list[Checkout], list[str], str]:
    """A bug fix must come with a test that reproduces the bug: Claude names its regression tests,
    and they are run on the base branch without the fix, where they must fail (they pass with it:
    the tests just passed). Tests that pass there too go back to Claude, up to REGRESSION_ATTEMPTS
    times; after that the change still ships, and says so. Returns (the changed checkouts, the
    test failures left after Claude changed the tests, a line for the PR saying what the test proves)."""
    for attempt in range(1, REGRESSION_ATTEMPTS + 1):
        testable = [c for c in to_ship if c.repo.test]
        if not testable:
            return to_ship, [], ""
        with timings.step("Claude regression tests"):
            answer = ask_usable(claude, regression_prompt(), READ_ONLY_TOOLS, REGRESSION_SCHEMA, regression_check, "answer")
        named = regression_tests(testable, answer["tests"], scratch)
        if not named:
            reason = answer["reason"] or "none of the files named is a test this change adds or modifies"
            log.info("%s: no regression test: %s", label, reason)
            return to_ship, [], f"**No regression test:** {reason}"
        failing = []
        for c, tests in named:
            with timings.step(f"regression tests {c.repo.name} without the fix (attempt {attempt})"):
                failing += reproduces(c, tests, scratch, cfg)
        cancel.check()
        files = [f"{c.repo.name}/{t}" for c, tests in named for t in tests]
        if failing:
            log.info("%s: the regression tests fail without the fix: %s", label, "; ".join(failing))
            return to_ship, [], ("**Regression test:** fails without the fix and passes with it: "
                                 + "; ".join(f"`{t}`" for t in failing[:10]))
        log.info("%s: the regression tests %s pass without the fix too (attempt %d/%d)", label, ", ".join(files), attempt,
                 REGRESSION_ATTEMPTS)
        if attempt == REGRESSION_ATTEMPTS:
            return to_ship, [], (f"**Regression test:** {', '.join(f'`{f}`' for f in files)} passes without the fix "
                                 "too, so it does not prove the fix; review it.")
        with timings.step("Claude regression test again"):
            summary = ask_usable(claude, regression_retry_prompt(files), EDIT_TOOLS, CHANGE_SCHEMA, summary_check,
                                 "summary")["summary"]
        to_ship, _, failures = heal(claude, checkouts, scratch, cfg, label, timings, cancel, summary, stronger)
        if failures or not to_ship:
            return to_ship, failures, ""
    return to_ship, [], ""


# Choosing branches and models

def resolve_base(repo: Repo, chosen: str | None, branches: list[str], token: str) -> str | None:
    """The developer's base branch, else the latest release branch, else the repo's default branch."""
    return (chosen or rules.latest_release_branch([b for b in branches if b.startswith(repo.release_prefix)],
                                                  repo.release_prefix)
            or gitops.default_branch(repo.github, token))


def choose_model(session, issues: list[Issue], note: str, label: str) -> tuple[str | None, str | None]:
    """The (model, effort) to work on the issues with, from a small model's rating of their text:
    a typo does not need the model a race condition does. `session(model=...)` starts a Claude
    session of the run. A rating that fails is not fatal: the run then uses the Claude account's
    default model, as for a complex issue."""
    try:
        complexity = session(model=TRIAGE_MODEL, effort=SMALL_MODEL_EFFORT).ask(
            triage_prompt(issues, note), "", TRIAGE_SCHEMA).get("complexity")
    except RuntimeError as e:
        log.warning("%s: could not rate the issue, so the default model works on it: %s", label, e)
        complexity = None
    model, effort = MODELS.get(complexity, MODELS["complex"])
    log.info("%s: rated %s: worked on by %s%s", label, complexity or "unrated",
             model or "the account's default model", f" (effort {effort})" if effort else "")
    return model, effort


# The run

def process_issues(keys: list[str], project: Project, actor: Actor, cfg: Config, jira: Jira, github: GitHub,
                   publish: bool = True, cancel: CancelToken = NEVER, note: str = "",
                   on_model: Callable[[str], None] = lambda models: None,
                   on_pr: Callable[..., None] = lambda *pr: None, asked: dict[str, list[str]] | None = None,
                   on_questions: Callable[[dict[str, list[str]]], None] = lambda questions: None,
                   only: tuple[str, ...] = (), announce: Callable[..., None] | None = None,
                   hold: Callable[[Publication], None] | None = None, saved: dict | None = None,
                   on_analysis: Callable[[dict], None] = lambda result: None) -> tuple[str, str]:
    """Work on the issues together, on one branch. `note`: the developer's own instructions for
    this run, given to Claude with the issues; `asked`: the questions an earlier run asked the
    developer, by issue key, which the note answers. `on_questions` is told the questions this run
    asks the developer, when it stops for them. `only`: the repos the developer chose to change
    (none: the ones Claude finds the fix needs); when the fix needs another, they are asked once.
    `announce(title, [(repo, PR)], branch)`: given, it is told the PRs to ask review for, and no
    request is posted here (one is posted for all the runs started with this one).
    `hold(publication)`: given, a run outside the developer's working hours pushes its branch and
    hands it what to publish (open_prs) in those hours, instead of opening its PRs now.
    `saved`: the analysis an earlier, failed run put on the tickets (`on_analysis` is given it as that run
    recorded it): it is used, and not put on the tickets again, when it still fits these issues and repos;
    else Claude analyses afresh. `on_model` is told which model(s) work on it,
    e.g. "haiku (high) → sonnet (high)"; `on_pr` of each PR opened: (repo, its number, the branch, and
    (channel, timestamp) of the Slack message that asked for its review, or None). Returns
    (status, message): status "done", "skipped", "waiting" (questions asked on the ticket),
    "question" (the developer is asked) or "failed". Raises on errors, and Cancelled when
    `cancel` stops the run. With publish=False (dry run) it stops once the tests pass: nothing is committed, pushed or
    opened, and the change stays in the workspace. Each step's time is logged, and at the end
    the outcome with the whole run's time."""
    if not 1 <= len(keys) <= MAX_GROUP:
        raise ValueError(f"between 1 and {MAX_GROUP} issues at a time")
    timings = Timings(branch_name(keys))
    outcome = "failed"
    try:
        outcome, message = _process(keys, project, actor, cfg, jira, github, publish, cancel, timings, note, on_model,
                                    on_pr, asked or {}, on_questions, only, announce, hold, saved, on_analysis)
        return outcome, message
    except Cancelled:
        outcome = "stopped"
        raise
    finally:
        timings.report(outcome)


def _process(keys: list[str], project: Project, actor: Actor, cfg: Config, jira: Jira, github: GitHub,
             publish: bool, cancel: CancelToken, timings: Timings, note: str, on_model, on_pr, asked,
             on_questions, only: tuple[str, ...] = (), announce=None, hold=None, saved=None,
             on_analysis=lambda result: None) -> tuple[str, str]:
    if actor.github.host != project.host:  # a token is only ever sent to its own host
        raise RuntimeError(f"{project.name} is on {name_of(project.host)}, and {actor.github.label} is a {actor.github.where} account")
    with timings.step("Jira and GitHub checks"):
        issues, skipped = select_issues(keys, project, actor, jira)
        for issue in list(issues):
            if not note and rules.awaiting_answer(issue.fields, issue.me):  # a developer's note answers for the reporter
                issues.remove(issue)
                skipped.append(f"{issue.key}: waiting for answers to the questions on the ticket (or run it from the "
                               "page with a note)")

        # Issues already worked on (alone or in a group) have a branch on GitHub. One request per
        # repo, at the same time. One issue sent back since (reopened) is worked on again.
        token = actor.github.token
        with ThreadPoolExecutor(max_workers=min(8, len(project.repos))) as pool:
            listed = pool.map(lambda r: gitops.remote_branches(r.github, token, cancel=cancel), project.repos)
            remote = dict(zip((r.name for r in project.repos), listed, strict=True))
        reopened = False
        for issue in list(issues):
            existing = next((b for names in remote.values() for b in names if handled_by(b, issue.key)), None)
            if existing and len(keys) == 1 and existing == issue.key and actor.settings.continue_reopened \
                    and rules.reopened(issue.fields, project.review_statuses[-1], issue.me):
                reopened = True
            elif existing:
                issues.remove(issue)
                skipped.append(f"{issue.key}: already handled on branch {existing}")
    if not issues:
        return "skipped", "; ".join(skipped)
    branch = branch_name([i.key for i in issues])
    label = branch
    for s in skipped:
        log.info("%s: skipping %s", label, s)
    log.info("%s: %s for %s: %s", label, project.name, actor.display_name,
             "; ".join(f"{i.key} ({i.type_name}) {i.summary}" for i in issues))
    continued: dict[str, dict | None] = {}
    if reopened:
        log.info("%s: sent back after ShadowDev's PRs; working on it again", label)
        with timings.step("earlier branches and PRs"):
            continued = earlier_work(project, branch, remote, github, token, publish, label)

    with timings.step("base branches and push access"):
        targets = _targets(project, actor, remote, continued, github, token)
    cancel.check()
    if actor.settings.jira_status:
        with timings.step("Jira status to start"):
            for issue in issues:
                move_issue(jira, issue.key, project.start_statuses)

    envs = claude_envs(cfg, actor)
    pushed: list[str] = []  # repos whose branch reached GitHub
    put_back = True
    with run_folders(cfg, project, branch, config_dirs(envs), keep_change=not publish) as (workspace, scratch, _gits):
        try:
            outcome = _work(issues, skipped, branch, targets, continued, reopened, workspace, scratch, envs,
                            project, actor, cfg, jira, github, publish, cancel, timings, note, on_model, on_pr, pushed,
                            asked, on_questions, only, announce, hold, saved, on_analysis)
            put_back = outcome[0] in ("failed", "waiting", "question")
            return outcome
        except Cancelled:
            put_back = False  # a stopped run writes nothing more to Jira
            raise
        finally:
            if put_back and not pushed and actor.settings.jira_status:  # with a branch on GitHub, it stays in progress
                for issue in issues:
                    try:
                        move_back(jira, issue, project)
                    except Exception:
                        log.exception("%s: could not move the issue back", issue.key)


def _targets(project: Project, actor: Actor, remote: dict[str, list[str]], continued: dict[str, dict | None],
             github: GitHub, token: str) -> list[tuple[Repo, str]]:
    """Resolve and check every repo before anything is created: (repo, the base branch its PR goes into)."""
    targets = []
    for repo in project.repos:
        base = resolve_base(repo, actor.base_branches.get(repo.name), remote[repo.name], token)
        if not base:
            raise RuntimeError(f"{repo.name}: no base branch on {repo.github} (no '{repo.release_prefix}*' "
                               "branch and no default branch)")
        if base not in remote[repo.name]:
            raise RuntimeError(f"{repo.name}: your base branch {base} does not exist on {repo.github}")
        if continued.get(repo.name):  # an open PR keeps the base it has
            base = continued[repo.name]["base"]["ref"]
        targets.append((repo, base))
    with ThreadPoolExecutor(max_workers=min(8, len(project.repos))) as pool:
        no_push = [r.github for r, ok in zip(project.repos, pool.map(lambda r: github.can_push(r.github), project.repos), strict=True)
                   if not ok]
    if no_push:
        raise RuntimeError(f"your {actor.github.where} account {actor.github.login} cannot push to {', '.join(no_push)}")
    return targets


def tested(c: Checkout) -> str:
    """What the PR says about its tests, as the developer would."""
    if c.baseline is None:
        return "**Tests:** not run locally (this repo has no test command set up); relying on CI."
    already = len(c.baseline.failures)
    return (f"**Tests:** pass locally, with no new failures against `{c.base}`"
            + (f" ({already} already failing there)." if already else "."))


@dataclass
class Plan:
    """What Claude decided the change is, from the analysis: per issue its analysis and questions, and the
    repos and assumptions. `for_developer`: technical questions, asked to the developer alone."""
    analyses: dict[str, str]
    questions: dict[str, list[str]]
    for_developer: dict[str, list[str]]
    repos: list[str]
    assumptions: list[str]
    open_points: list[str] = field(default_factory=list)  # found by the review of the change, not fixed
    merge_order: list[str] = field(default_factory=list)  # repo names, in the order to merge their PRs
    order_reason: str = ""


def _work(issues: list[Issue], skipped: list[str], branch: str, targets: list[tuple[Repo, str]],
          continued: dict[str, dict | None], reopened: bool, workspace: Path, scratch: Path, envs: list[dict],
          project: Project, actor: Actor, cfg: Config, jira: Jira, github: GitHub, publish: bool, cancel: CancelToken,
          timings: Timings, note: str, on_model, on_pr, pushed: list[str], asked: dict[str, list[str]],
          on_questions, only: tuple[str, ...] = (), announce=None, hold=None, saved=None,
          on_analysis=lambda result: None) -> tuple[str, str]:
    """`targets`: (repo, the base branch its PR goes into). `continued`: the repos whose existing
    branch the run continues (see earlier_work); the others are cut from their base branch."""
    label = branch
    token = actor.github.token
    pr_base = {repo.name: base for repo, base in targets}
    settings = actor.settings

    # 1. Per repo: a shallow clone of the base branch, on the run's branch; or of the run's branch,
    # continued. The tests then compare against what the clone started from.
    checkouts = _clone_repos(targets, continued, branch, workspace, token, label, cancel, timings)
    with timings.step("Jira attachments"):
        fetch_attachments(jira, issues, workspace, label)
    guides = {c.repo.name: guidance.find(c.clone, c.repo.name) for c in checkouts}  # the projects' own AI instructions
    for name, found in guides.items():
        if found:
            log.info("%s: %s keeps %d instruction file(s) for AI tools: %s", label, name, len(found),
                     ", ".join(e.source for e in found[:8]) + (" …" if len(found) > 8 else ""))

    # 2. Per issue: root cause (bug) or plan (task) on the ticket; fix version for bugs.
    session = partial(ClaudeSession, workspace, envs[0], label=label, cfg=cfg, cancel=cancel, spares=envs[1:])
    if settings.model == "auto":
        with timings.step("Claude model choice"):
            model, effort = choose_model(session, issues, note, label)
    else:  # the developer chose the model for every issue
        model, effort = FIXED_MODELS[settings.model]
    may_ask = (settings.ask_questions and settings.jira_comments and not note
               and all(rules.questions_asked(i.fields, i.me) < rules.MAX_QUESTION_ROUNDS for i in issues))
    may_ask_developer = settings.ask_developer and not note  # the note of the next run is their answer
    analysis = analysis_schema(issues, project.repos, may_ask, may_ask_developer)
    review = self_review_schema([c.repo.name for c in checkouts], settings.match_apis and len(checkouts) > 1)
    claude = session(model=model, effort=effort, answers={"analysis": analysis, "change": CHANGE_SCHEMA,
                                                          "proof": REGRESSION_SCHEMA, "review": review})
    stronger = escalating(claude, on_model, label)
    log.info("%s: Claude analysing", label)
    again = reopened_text(branch, sorted(continued)) if reopened else ""
    result = _saved_analysis(saved, issues, checkouts, label)  # a run resumed after its analysis uses it again
    reused = result is not None
    if not reused:
        with timings.step("Claude analysis"):
            answered = {i.key: asked[i.key] for i in issues if i.key in asked} if note else {}
            result = ask_usable(claude, analysis_prompt(issues, checkouts, note, may_ask, again, guides, may_ask_developer,
                                                        answered, only),
                                READ_ONLY_TOOLS, analysis,
                                lambda r: analysis_check(r, [i.key for i in issues], [c.repo.name for c in checkouts]),
                                "analysis")
    plan = _plan(result, issues, may_ask, may_ask_developer)
    beyond = [r for r in plan.repos if only and r not in only]
    if beyond and settings.ask_developer and not any(i.key in asked for i in issues):
        plan.for_developer.setdefault(issues[0].key, []).append(
            f"The fix needs changes in {', '.join(beyond)} too, but you chose to change only {', '.join(only)}. Run it "
            f"again with {', '.join(beyond)} ticked too to change them, or as it is to keep to {', '.join(only)}.")
    elif beyond:
        plan.repos = [r for r in plan.repos if r in only] or list(only)
        plan.assumptions = [*plan.assumptions, f"Only {', '.join(plan.repos)} was changed, as chosen; the fix also needs "
                                               f"changes in {', '.join(beyond)}."]
    work_on = [c for c in checkouts if not only or c.repo.name in only]  # what is outside is never committed
    cancel.check()

    # Questions go to the reporter (on the ticket) or to the developer (for them alone, never on the ticket).
    if plan.questions:
        with timings.step("Jira questions"):
            for issue in issues:
                if issue.key in plan.questions:
                    jira.comment(issue.key, rules.questions_comment(plan.questions[issue.key], issue.reporter))
                    log.info("%s: asked its reporter: %s", issue.key, " | ".join(plan.questions[issue.key]))
    if plan.for_developer:
        subject, message = decision_message(plan.for_developer)
        log.info("%s: asked %s: %s", label, actor.display_name, " | ".join(message.splitlines()[1:-1]))
        notify_developer(actor, cfg, "decisions", subject, message, label,
                         project.site_url, list(plan.for_developer), emails.decision(plan.for_developer, project.site_url))
        on_questions(plan.for_developer)
        return "question", message + ("\nIts questions for the reporter are on the ticket too." if plan.questions else "")
    if plan.questions:
        return "waiting", (f"waiting for answers: the reporter was asked on {', '.join(plan.questions)} what the work "
                           "needs to know; it runs again once someone answers there")
    if not reused:  # a reused one is on the tickets already
        with timings.step("Jira analysis updates"):
            _record_analysis(jira, issues, plan, project, settings, pr_base, label)
    on_analysis(result)  # kept with the run: if it fails from here on, it can resume from this

    # 3. Change, test every changed repo, self-heal.
    log.info("%s: Claude making the change in %s", label, ", ".join(plan.repos))
    with timings.step("Claude change"):
        change = change_prompt(issues, plan.repos, settings.regression_tests, beyond)
        summary = ask_usable(claude, change, EDIT_TOOLS, CHANGE_SCHEMA, summary_check, "summary")["summary"]
    to_ship, summary, failures = heal(claude, work_on, scratch, cfg, label, timings, cancel, summary, stronger,
                                      redo=change)
    if to_ship and not failures:  # read by a reviewer (and across the repos) before the regression test is proven
        reviewed = review_change(session, claude, issues, plan.analyses, checkouts, work_on, to_ship, summary, guides,
                                 settings.self_review, settings.match_apis, scratch, cfg, label, timings, cancel,
                                 stronger)
        to_ship, summary, failures = reviewed.to_ship, reviewed.summary, reviewed.failures
        plan.open_points, plan.merge_order, plan.order_reason = (reviewed.open_points, reviewed.merge_order,
                                                                 reviewed.order_reason)
    proof = ""
    if settings.regression_tests and to_ship and not failures and any(i.kind == "bug" for i in issues):
        to_ship, failures, proof = prove_regression(claude, work_on, to_ship, scratch, cfg, label, timings, cancel,
                                                    stronger)
    if not to_ship:
        if settings.jira_comments:
            comment_all(jira, issues, NO_CHANGE)
        return "failed", "Claude made no changes"
    if failures:
        if settings.jira_comments:
            comment_all(
                jira, issues,
                f"{TESTS_FAILING} What I tried: {summary}\n"
                f"{{noformat}}{chr(10).join(failures)[-2000:]}{{noformat}}",
            )
        return "failed", f"tests still failing after {cfg.max_fix_attempts} attempts; nothing pushed"
    log.info("%s: change: %s", label, summary)

    if not publish:
        changed_repos = ", ".join(c.repo.name for c in to_ship)
        return "done", f"dry run: tests pass; change in {changed_repos} kept at {workspace}, nothing pushed"

    # 4. Per changed repo: commit and push as the developer, PR into the base branch.
    keys_here = [i.key for i in issues]
    title = _title(issues, keys_here)
    changes = _commit_and_push(to_ship, issues, plan, title, summary, proof, branch, pr_base, continued,
                               project, actor, pushed, cancel, timings)
    skips = [f"skipped {s}" for s in skipped]
    publication = Publication(tuple(keys_here), branch, title, tuple(changes), again=bool(continued))
    now = time.time()
    if hold and publication.involves_others and not settings.at_work(now):
        # PRs and their review request are for other people: they wait for the developer's working hours.
        hold(publication)
        when = limits.when(settings.work_starts(now))
        log.info("%s: outside %s's working hours: branch %s pushed in %s; its PRs are opened at %s", label,
                 actor.display_name, branch, ", ".join(pushed), when)
        return "done", "; ".join([f"branch {branch} pushed in {', '.join(pushed)}; its PRs, and the review request, "
                                  f"wait for your working hours: {when}", *skips])
    status, message = open_prs(publication, project, actor, jira, github, label, on_pr, announce, timings)
    return status, "; ".join([message, *skips]) if status == "done" else message


def _clone_repos(targets: list[tuple[Repo, str]], continued: dict[str, dict | None], branch: str, workspace: Path,
                 token: str, label: str, cancel: CancelToken, timings: Timings) -> list[Checkout]:
    """A clone of each repo: of its base branch, on the run's branch; or of the run's branch, continued."""
    checkouts = []
    for repo, base in targets:
        cancel.check()
        start = branch if repo.name in continued else base
        with timings.step(f"clone {repo.name}"):
            clone = gitops.clone(repo.github, start, workspace / repo.name, gitops.gitdirs_of(workspace) / repo.name, token,
                                 cancel=cancel)
            if start != branch:
                gitops.checkout_new(clone, branch)
            commit = gitops.head(clone)
        checkouts.append(Checkout(label, repo, start, commit, clone, cancel=cancel))
        log.info("%s: %s cloned at %s (%s), on branch %s", label, repo.name, start, commit[:10], branch)
    return checkouts


def _saved_analysis(saved: dict | None, issues: list[Issue], checkouts: list[Checkout], label: str) -> dict | None:
    """The analysis an earlier run kept, when it still names these issues and repos and holds no questions
    (it was kept only once it was on the tickets); None to analyse afresh."""
    if not saved:
        return None
    result, problem = analysis_check(saved, [i.key for i in issues], [c.repo.name for c in checkouts])
    problem = problem or ("it holds questions" if any(
        item["questions"] or item["developer_questions"] for item in result["issues"]) else None)
    if problem:
        log.warning("%s: the analysis of the earlier run can't be used (%s); analysing again", label, problem)
        return None
    log.info("%s: resuming from the analysis of the earlier run: not analysing again", label)
    return result


def _plan(result: dict, issues: list[Issue], may_ask: bool, may_ask_developer: bool) -> Plan:
    """The analysis answer, as what the run acts on."""
    return Plan(
        analyses={item["key"]: item["analysis"] for item in result["issues"]},
        questions={item["key"]: item["questions"] for item in result["issues"] if may_ask and item["questions"]},
        for_developer={item["key"]: item["developer_questions"] for item in result["issues"]
                       if may_ask_developer and item["developer_questions"]},
        repos=result["repos"],
        assumptions=result["assumptions"],
    )


def _record_analysis(jira: Jira, issues: list[Issue], plan: Plan, project: Project, settings, pr_base: dict[str, str],
                     label: str) -> None:
    """The analysis on the tickets: the root cause or plan (a field, or a comment), and for bugs the fix version."""
    version = None
    if settings.jira_fix_version and project.uses_fix_versions and any(i.kind == "bug" for i in issues):
        # By the project's pick, replacing what the ticket had (e.g. a wrong one from an earlier run).
        version = rules.fix_version(jira.project_versions(issues[0].fields["project"]["key"]),
                                    project.fix_version_pick, [pr_base[r] for r in plan.repos if r in pr_base])
        if not version:
            log.warning("%s: no unreleased numbered Jira version found; fix version not set", label)
    for issue in issues:
        analysis = plan.analyses[issue.key]
        log.info("%s: %s (repos: %s): %s", issue.key, "root cause" if issue.kind == "bug" else "plan",
                 ", ".join(plan.repos), analysis)
        if issue.kind == "bug" and project.root_cause_field:
            if settings.jira_root_cause:
                jira.set_field(issue.key, project.root_cause_field, analysis)
                log.info("%s: Jira %s (root cause) set", issue.key, project.root_cause_field)
        elif settings.jira_comments:
            heading = ROOT_CAUSE_HEAD if issue.kind == "bug" else PLAN_HEAD
            jira.comment(issue.key, f"{heading}\n{analysis}")
            log.info("%s: Jira comment with the %s posted", issue.key, heading.strip("*:").lower())
        if issue.kind == "bug" and version:
            jira.set_fix_versions(issue.key, [version])
            log.info("%s: Jira fix version set to %s", issue.key, version)


def _title(issues: list[Issue], keys: list[str]) -> str:
    """The PR's title: the issue's key and summary, or the keys of the issues fixed together."""
    if len(issues) == 1:
        title = f"{issues[0].key}: {issues[0].summary or ('bug fix' if issues[0].kind == 'bug' else 'task')}"
        return title[:MAX_TITLE_CHARS - 1].rstrip() + "…" if len(title) > MAX_TITLE_CHARS else title
    return f"{rules.compact_keys(keys, ', ', ' to ')}: {len(issues)} issues fixed together"


def _commit_and_push(to_ship: list[Checkout], issues: list[Issue], plan: Plan, title: str, summary: str, proof: str,
                     branch: str, pr_base: dict[str, str], continued: dict[str, dict | None], project: Project,
                     actor: Actor, pushed: list[str], cancel: CancelToken, timings: Timings) -> list[Change]:
    """Commit each changed repo as the developer and push the branch. Returns what each repo's PR is
    to be: a new one, an update of the open PR the push went to, or the branch for the developer to open."""
    settings = actor.settings
    keys_here = [i.key for i in issues]
    per_issue = "\n\n".join(
        f"### {i.key}: {i.summary}\n**{'Root cause' if i.kind == 'bug' else 'Plan'}:** {plan.analyses[i.key]}" for i in issues)
    commit_details = "\n\n".join(
        f"{i.key}: {i.summary}\n{'Root cause' if i.kind == 'bug' else 'Plan'}: {plan.analyses[i.key]}" for i in issues)
    links = ", ".join(f"[{i.key}]({issue_url(project.site_url, i.key)})" for i in issues)
    proven = f"{proof}\n\n" if proof else ""
    if plan.assumptions:  # what Claude decided that the issue left open: for the reviewers to check
        proven += "**Assumptions** (the issue left these open):\n" + "\n".join(
            f"- {a}" for a in plan.assumptions) + "\n\n"
    if plan.open_points:  # what the review found that this change does not fix
        proven += "**Open points** (for review):\n" + "\n".join(f"- {p}" for p in plan.open_points) + "\n\n"
    changes = []
    for c in to_ship:
        together = _together(c, to_ship, plan, branch) if settings.match_apis else ""
        cancel.check()  # last chance: nothing is pushed for a stopped run
        base, existing = pr_base[c.repo.name], continued.get(c.repo.name)
        with timings.step(f"commit and push {c.repo.name}"):
            name, email = actor.github.git_name, actor.github.git_email
            gitops.commit_all(c.clone, f"{title}\n\n{summary}\n\n{commit_details}", name, email)
            log.info("%s: %s committed as %s <%s>; pushing branch %s to %s", c.label, c.repo.name, name, email, branch,
                     c.repo.github)
            gitops.push(c.clone, c.repo.github, branch, actor.github.token)
            pushed.append(c.repo.name)
        if existing:  # the issue was sent back while its PR is open: the push updated it
            changes.append(Change(c.repo.name, base, "update", f"Pushed more changes for {', '.join(keys_here)} after it "
                                  f"was reopened.\n\n{per_issue}\n\n## Change\n{summary}\n\n{together}{proven}{tested(c)}",
                                  existing["number"], existing["html_url"]))
        elif settings.publish == "branch":  # the developer opens the PR
            changes.append(Change(c.repo.name, base, "branch", url=compare_url(c.repo.github, base, branch)))
        else:
            changes.append(Change(c.repo.name, base, "new",
                                  f"Resolves {links}\n\n{per_issue}\n\n## Change\n{summary}\n\n{together}{proven}{tested(c)}"))
    return changes


def _together(c: Checkout, to_ship: list[Checkout], plan: Plan, branch: str) -> str:
    """For a change in several repos: where the PRs of the others are, and the order to merge them in."""
    others = [o.repo for o in to_ship if o is not c]
    if not others:
        return ""
    line = "**Goes with:** " + ", ".join(f"[{r.github}]({pulls_url(r.github, branch)})" for r in others) + "."
    shipped = {o.repo.name: o.repo.github for o in to_ship}
    order = [shipped[name] for name in plan.merge_order if name in shipped]
    if len(order) > 1:
        line += f"\n**Merge order:** {' → '.join(f'`{r}`' for r in order)}: {plan.order_reason}"
    return line + "\n\n"


@dataclass
class _Opened:
    """What opening a run's PRs produced: the lines for its message, the PRs open now, the PRs
    this run opened, the table for Jira, and the repos whose PR could not be opened."""
    prs: list[str] = field(default_factory=list)
    unopened: list[str] = field(default_factory=list)
    opened: list[tuple[Repo, str]] = field(default_factory=list)
    rows: list[tuple[Repo, str, str]] = field(default_factory=list)
    new: list[tuple[Repo, str]] = field(default_factory=list)


def open_prs(pub: Publication, project: Project, actor: Actor, jira: Jira, github: GitHub, label: str,
             on_pr: Callable[..., None] = lambda *pr: None, announce: Callable[..., None] | None = None,
             timings: Timings | None = None) -> tuple[str, str]:
    """Publish a run's pushed branch: open its PRs (comment on the open ones the push updated), ask
    for their review in Slack, and comment their links on its tickets, moving them to review; at
    the end of its run, or later, in its developer's working hours. `on_pr` and `announce` as for
    process_issues. Returns (status, message): "failed" when a PR could not be opened (its
    tickets stay in progress, with where to open it by hand)."""
    settings = actor.settings
    step = timings.step if timings else (lambda name: nullcontext())
    out = _Opened()
    for c in pub.changes:
        repo = project.repo(c.repo)
        if not repo:  # removed from the project since its run
            continue
        _open_one(c, repo, pub, settings, github, label, step, out)
    if out.unopened:
        _hold_for_hand(pub, project, jira, settings, out, step)
        return "failed", "; ".join([*out.unopened, *(f"opened {p}" for p in out.prs)])
    asked = _request_review(pub, project, actor, out, label, announce, step)
    for repo, pr_url in out.new:  # an updated PR is watched already
        on_pr(repo, int(pr_url.rstrip("/").rsplit("/", 1)[1]), pub.branch, asked)
    unreported = _jira_pr_links(pub, project, jira, settings, out, step)
    return "done", "; ".join([*out.prs, *unreported])


def _open_one(c: Change, repo: Repo, pub: Publication, settings, github: GitHub, label: str, step, out: _Opened) -> None:
    """Open (or update, or leave to the developer) the PR of one repo's change, recording the outcome in `out`."""
    kind = "branch" if c.kind == "new" and settings.publish == "branch" else c.kind
    if kind == "branch":
        url = c.url or compare_url(repo.github, c.base, pub.branch)
        out.prs.append(f"{repo.name}: branch {pub.branch} pushed; open its PR into {c.base} at {url}")
        out.rows.append((repo, c.base, url))
        log.info("%s: %s branch %s pushed; no PR opened, as chosen", label, repo.name, pub.branch)
        return
    with step(f"open PR {repo.name}"):
        if kind == "update":
            pr_url = c.url
            try:
                github.comment(repo.github, c.pr, c.text)
            except HTTPError as e:
                log.warning("%s: could not comment on %s: %s", label, pr_url, e)
        else:
            pr_url = _create_pr(c, repo, pub, settings, github, label, out)
            if pr_url is None:
                return
    out.prs.append(f"{repo.name} into {c.base}: {pr_url}{' (updated)' if kind == 'update' else ''}")
    out.opened.append((repo, pr_url))
    out.rows.append((repo, c.base, pr_url))
    log.info("%s: %s PR %s%s", label, repo.name, pr_url, " updated" if kind == "update" else "")


def _create_pr(c: Change, repo: Repo, pub: Publication, settings, github: GitHub, label: str, out: _Opened) -> str | None:
    """A new PR for the change. When GitHub refuses it, the PR already open for the branch is used, if
    there is one; otherwise None, with the line saying where to open it by hand."""
    try:
        pr_url = github.create_pr(repo.github, base=c.base, head=pub.branch, title=pub.title, body=c.text,
                                  draft=settings.publish == "draft")
        out.new.append((repo, pr_url))
        return pr_url
    except HTTPError as e:  # the change is on GitHub: say where, so the PR can be opened by hand
        found = _open_pr(github, repo.github, pub.branch) if e.status == 422 else None
        if found:  # opened since, by a later run of the same branch
            return found
        log.warning("%s: %s branch pushed, but the PR could not be opened: %s", label, repo.name, e)
        out.unopened.append(f"{repo.name}: branch {pub.branch} is pushed, but its PR into {c.base} could not be "
                            f"opened ({name_of(host_of(repo.github))} answered {e.status}); open it at "
                            f"{compare_url(repo.github, c.base, pub.branch)}")
        return None


def _hold_for_hand(pub: Publication, project: Project, jira: Jira, settings, out: _Opened, step) -> None:
    """Not in review until every PR is open: the issue stays in progress, for its developer."""
    with step("Jira: PRs to open by hand"):
        lines = "\n".join(f"* {line}" for line in [*out.unopened, *(f"opened {p}" for p in out.prs)])
        for key in pub.keys:
            if settings.jira_comments:
                try:
                    jira.comment(key, f"{PRS_UNOPENED}\n" + lines)
                except HTTPError as e:
                    log.warning("%s: could not comment the branches to open PRs for: %s", key, e)
            if settings.jira_status:
                move_issue(jira, key, project.start_statuses)


def _request_review(pub: Publication, project: Project, actor: Actor, out: _Opened, label: str,
                    announce, step) -> tuple[str, str] | None:
    """Ask for the PRs' review in Slack (a draft is not ready for review yet). Returns the message's
    (channel, timestamp), None when it was not asked here."""
    settings = actor.settings
    if not (settings.slack_review_request and settings.publish == "pr" and out.opened):
        return None
    with step("Slack review request"):
        if announce:  # one request for all the runs started with this one, once the last has ended
            announce(pub.title, out.opened, pub.branch)
            return None
        return ask_for_review(actor, project, pub.title, out.opened, label, again=pub.again)


def _jira_pr_links(pub: Publication, project: Project, jira: Jira, settings, out: _Opened, step) -> list[str]:
    """Comment the PR links on each ticket, and move it to review. Returns what could not be reported."""
    unreported = []
    with step("Jira PR links and review status"):
        for key in pub.keys:
            others = [k for k in pub.keys if k != key]
            if settings.jira_comments:
                try:  # the work is pushed: a Jira error now must not make the run look failed
                    jira.comment(key, rules.pr_links_comment(out.rows, others))
                    log.info("%s: Jira comment with the PR links posted", key)
                except HTTPError as e:
                    log.warning("%s: could not comment the PR links: %s", key, e)
                    unreported.append(f"{key}: the PR links could not be commented on the ticket")
            if settings.jira_status and out.opened:  # in review once there is a PR to review
                move_issue(jira, key, project.review_statuses)
    return unreported


def _open_pr(github: GitHub, owner_repo: str, branch: str) -> str | None:
    """The URL of the open PR from `branch`, or None."""
    try:
        return next((p["html_url"] for p in github.prs_for_branch(owner_repo, branch) if p.get("state") == "open"), None)
    except HTTPError:
        return None
