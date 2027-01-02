"""A run's change, read once more before it is pushed by a reviewer who did not write it (a session of its
own: Settings.self_review), and in a project of several repos checked for what one repo calls of another:
endpoints, fields, events (Settings.match_apis), with the order to merge its PRs in.

What the reviewer finds goes back to the session that made the change, and the tests run again
(workspace.heal). The change that passed the tests is never lost to a review: a fix the tests can't
pass is undone, and what was found is listed in the PR for its reviewers instead, like what was found
in a repo the developer chose not to change."""
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..config import Config
from ..models.issue import Issue
from . import gitops
from .agent import EDIT_TOOLS, READ_ONLY_TOOLS, ClaudeSession
from .cancel import CancelToken
from .guidance import Entry
from .prompts import (
    CHANGE_SCHEMA,
    ask_usable,
    self_review_check,
    self_review_fix_prompt,
    self_review_prompt,
    self_review_schema,
    summary_check,
)
from .timing import Timings
from .verify import Checkout, change_diff
from .workspace import heal

log = logging.getLogger("shadowdev")


@dataclass
class Reviewed:
    """The change after its review: what heal returns, and for the PRs what was found but not fixed and
    the order to merge them in (repo names, with why)."""
    to_ship: list[Checkout]
    summary: str
    failures: list[str] = field(default_factory=list)
    open_points: list[str] = field(default_factory=list)
    merge_order: list[str] = field(default_factory=list)
    order_reason: str = ""


def review_change(session: Callable[..., ClaudeSession], claude: ClaudeSession, issues: list[Issue],
                  analyses: dict[str, str], checkouts: list[Checkout], work_on: list[Checkout],
                  to_ship: list[Checkout], summary: str, guides: dict[str, list[Entry]], own: bool, across: bool,
                  scratch: Path, cfg: Config, label: str, timings: Timings, cancel: CancelToken,
                  stronger: Callable[[], bool]) -> Reviewed:
    """`checkouts`: every repo of the run, which the reviewer reads; `work_on`: those the run may change;
    `to_ship`: those it changed, whose tests pass. `session(model=...)` starts a Claude session of the run;
    `claude` is the one that made the change. `own` and `across`: the developer's switches."""
    across = across and len(checkouts) > 1
    if not (own or across):
        return Reviewed(to_ship, summary)
    names = [c.repo.name for c in checkouts]
    diffs = {c.repo.name: change_diff(c, scratch) for c in to_ship}
    # A conversation of its own, not anchored on the one that wrote the change. With the same kinds of answers, Claude
    # takes what comes before the conversation (its tools and instructions) from the cache.
    reviewer = session(model=claude.model, effort=claude.effort, answers=getattr(claude, "answers", None))
    with timings.step("Claude self-review"):
        found = ask_usable(reviewer, self_review_prompt(issues, analyses, checkouts, diffs, own, across, guides),
                           READ_ONLY_TOOLS, self_review_schema(names, across), self_review_check(names, across),
                           "review")
    cancel.check()
    order, reason = found["merge_order"], found["order_reason"]
    editable = [c.repo.name for c in work_on]
    fixable = [f for f in found["findings"] if f["repo"] in editable]
    points = [_point(f) for f in found["findings"] if f["repo"] not in editable]  # the developer chose not to change it
    if not fixable:
        log.info("%s: the review of the change found nothing to fix%s", label,
                 f" (left for the PR: {len(points)} in repos not changed, as chosen)" if points else "")
        return Reviewed(to_ship, summary, open_points=points, merge_order=order, order_reason=reason)
    log.info("%s: the review of the change found: %s", label, " | ".join(_point(f) for f in fixable))

    before = {c.repo.name: gitops.snapshot(c.clone, _index(scratch, c)) for c in work_on}
    with timings.step("Claude self-review fixes"):
        fixed = ask_usable(claude, self_review_fix_prompt(fixable, editable), EDIT_TOOLS, CHANGE_SCHEMA, summary_check,
                           "summary")["summary"]
    if all(gitops.snapshot(c.clone, _index(scratch, c)) == before[c.repo.name] for c in work_on):
        log.info("%s: the review's points were judged wrong; the change is as it was", label)
        return Reviewed(to_ship, summary, open_points=points, merge_order=order, order_reason=reason)
    shipped, fixed, failures = heal(claude, work_on, scratch, cfg, label, timings, cancel, fixed, stronger)
    if shipped and not failures:
        log.info("%s: the review's points are fixed, and the tests pass", label)
        return Reviewed(shipped, fixed, open_points=points, merge_order=order, order_reason=reason)

    log.warning("%s: the fixes for the review's points do not pass the tests; going back to the change that did", label)
    try:
        for c in work_on:
            gitops.restore(c.clone, before[c.repo.name], _index(scratch, c))
    except RuntimeError as e:  # the change that passed can't be put back: nothing that failed is pushed
        log.error("%s: could not go back to the change that passed the tests: %s", label, e)
        return Reviewed(shipped, fixed, failures or [f"The change could not be put back as it passed the tests: {e}"])
    return Reviewed(to_ship, summary, open_points=points + [_point(f) for f in fixable], merge_order=order,
                    order_reason=reason)


def _point(finding: dict) -> str:
    return f"`{finding['repo']}/{finding['path']}`: {finding['problem']}"


def _index(scratch: Path, c: Checkout) -> Path:
    scratch.mkdir(parents=True, exist_ok=True)
    return scratch / f"{c.repo.name}.review-index"
