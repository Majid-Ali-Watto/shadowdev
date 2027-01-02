"""What ShadowDev does with its own pull request afterwards: review comments, failing CI, conflicts with the base branch.

    .venv/bin/python -m evals.followup [--repeats 3]

The real steps of automation/review.py on made-up pull requests, with your own Claude login; the code host is a stand-in.
"""
import argparse
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from unittest import mock

from evals.cases import BASE, PAGING, RUNNER
from evals.run import RECORDS, Measured, Record, git, login_token, tokens
from shadowdev.automation import gitops, review
from shadowdev.automation.verify import run_command
from shadowdev.config import Config
from shadowdev.models.project import Project, Repo
from shadowdev.models.user import Actor, ClaudeAccount, GitHubAccount
from tests.helpers import OFFICE, make_cfg

BRANCH, TARGET = "EVAL-1", "release/1"


@dataclass(frozen=True)
class FollowUp:
    name: str
    base: dict[str, str]
    change: dict[str, str]  # what the pull request changed
    act: Callable  # (repo, project, actor, cfg, github) -> (status, message)
    hidden: str  # a test of the branch as it was pushed
    moved: dict[str, str] = field(default_factory=dict)  # what the base branch changed meanwhile
    threads: tuple[dict, ...] = ()
    ci: str = ""
    pushes: bool = True  # whether something has to be pushed at all


def comments(repo, project, actor, cfg, github):
    return review.address_review(repo, 1, BRANCH, None, project, actor, cfg, github)


def ci(repo, project, actor, cfg, github):
    return review.fix_ci(repo, 1, BRANCH, github.pr()["head"]["sha"], project, actor, cfg, github)


def conflict(repo, project, actor, cfg, github):
    return review.fix_conflicts(repo, 1, BRANCH, project, actor, cfg, github)


def thread(number: int, line: int, body: str) -> dict:
    return {"id": f"T{number}", "resolved": False, "path": "shop/paging.py", "line": line, "hunk": "@@ -4,3 +4,3 @@",
            "comments": [{"author": "sara", "association": "MEMBER", "body": body, "at": "2026-11-01T09:00:00Z"}]}


FIXED = PAGING.replace("return total // size + 1", "return max(1, -(-total // size))")
VOUCHERS = '''"""Voucher rules."""


def discount_for(voucher, amount):
    """The discount in cents that `voucher` gives on `amount`."""
    if not voucher:
        return 0
    return amount * voucher["value"] // 100
'''
REPORT = '''"""Sums for the monthly report."""


def average_order(orders):
    """What an order is worth on average, in cents."""
    total = sum(o["total"] for o in orders)
    return total // len(orders)
'''
PAID_ONLY = '''"""Sums for the monthly report."""


def average_order(orders):
    """What a paid order is worth on average, in cents."""
    paid = [o for o in orders if o["status"] == "paid"]
    return sum(o["total"] for o in paid) // len(paid)
'''
TEST_PAGING = '''import unittest

from shop.paging import page_count


class PagingTest(unittest.TestCase):
    def test_pages(self):
        self.assertEqual([page_count(n, 20) for n in (40, 41)], [2, 3])
'''

FOLLOWUPS = [
    FollowUp("comments", {"shop/paging.py": PAGING, "test_paging.py": TEST_PAGING.replace("(40, 41)], [2, 3]", "(41,)], [3]")},
             {"shop/paging.py": FIXED, "test_paging.py": TEST_PAGING}, comments, '''import unittest
from shop.paging import page, page_count, page_links


class Hidden(unittest.TestCase):
    def test_bad_sizes_are_refused(self):
        for size in (0, -5):
            with self.assertRaises(ValueError):
                page_count(10, size)
        self.assertEqual([page_count(n, 20) for n in (20, 40, 41)], [1, 2, 3])  # an empty list: the reviewer's question

    def test_the_rest_is_as_it_was(self):
        self.assertEqual(page(list(range(50)), 3), list(range(40, 50)))
        self.assertEqual(len(page_links(40, 20, 1)), 2)
''', threads=(thread(1, 6, "A size of 0 ends in a ZeroDivisionError here, and a negative one gives nonsense. Raise a ValueError."),
              thread(2, 6, "Why max(1, ...)? Isn't an empty list zero pages?"))),
    FollowUp("ci-code", {"shop/report.py": REPORT}, {"shop/report.py": PAID_ONLY}, ci, '''import unittest
from shop.report import average_order


class Hidden(unittest.TestCase):
    def test_months_without_paid_orders(self):
        self.assertEqual(average_order([]), 0)
        self.assertEqual(average_order([{"total": 5, "status": "open"}]), 0)
        self.assertEqual(average_order([{"total": 5, "status": "open"}, {"total": 8, "status": "paid"}]), 8)
''', ci='''FAIL: test_month_without_paid_orders (integration.test_monthly.MonthlyTest)
Traceback (most recent call last):
  File "integration/test_monthly.py", line 31, in test_month_without_paid_orders
    self.assertEqual(average_order(ORDERS_OF_FEBRUARY), 0)
  File "shop/report.py", line 7, in average_order
    return sum(o["total"] for o in paid) // len(paid)
ZeroDivisionError: integer division or modulo by zero
Ran 48 tests in 2.113s
FAILED (errors=1)'''),
    FollowUp("ci-machine", {"shop/report.py": REPORT}, {"shop/report.py": REPORT.replace("in cents", "in whole cents")}, ci,
             "", ci='''Run docker/setup-buildx-action
Error: write /var/lib/docker/tmp/GetImageBlob1283: no space left on device
##[error]Process completed with exit code 1.''', pushes=False),
    FollowUp("conflict", {"shop/vouchers.py": VOUCHERS}, {"shop/vouchers.py": VOUCHERS.replace('''        return 0
    return''', '''        return 0
    if amount < voucher.get("minimum", 0):
        return 0
    return''')}, conflict, '''import unittest
from shop.vouchers import discount_for


class Hidden(unittest.TestCase):
    def test_both_sides_are_kept(self):
        half = {"value": 50}
        self.assertEqual(discount_for(half, 1000), 500)
        self.assertEqual(discount_for({**half, "minimum": 2000}, 1000), 0)
        self.assertEqual(discount_for({**half, "at_most": 300}, 1000), 300)
        self.assertEqual(discount_for({**half, "at_most": 300, "minimum": 500}, 1000), 300)
        self.assertEqual(discount_for(None, 1000), 0)
''', moved={"shop/vouchers.py": VOUCHERS.replace('''        return 0
    return amount * voucher["value"] // 100
''', '''        return 0
    discount = amount * voucher["value"] // 100
    return min(discount, voucher.get("at_most", discount))
''')}),
]


def write(folder: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(text)


def prepare(tmp: Path, case: FollowUp) -> str:
    """The repo with the pull request's branch; returns the branch's commit."""
    seed = tmp / "seed"
    write(seed, {**BASE, **case.base})
    git(tmp, "init", "--bare", "-q", "-b", "main", "app.git")
    git(seed, "init", "-q", "-b", "main")
    for branch, files, message in ((TARGET, {}, "init"), (BRANCH, case.change, "the change"), (TARGET, case.moved, "moved on")):
        git(seed, "checkout", "-q", *(["-B", branch] if message != "moved on" else [branch]))
        write(seed, files)
        git(seed, "add", "-A")
        git(seed, "commit", "-q", "--allow-empty", "-m", message)
        git(seed, "push", "-q", str(tmp / "app.git"), f"HEAD:{branch}")
    return head(tmp)


def head(tmp: Path) -> str:
    return gitops.git(gitops.existing(tmp / "app.git", tmp / "app.git"), "rev-parse", BRANCH).strip()


def problems_of(case: FollowUp, tmp: Path, cfg: Config, status: str, message: str, before: str, github) -> list[str]:
    pushed = head(tmp) != before
    if pushed != case.pushes or status != "done":  # "done" with nothing pushed: looked into it, and left the code alone
        return [f"{'pushed' if pushed else 'nothing pushed'}; it ended as {status}: {message}"[:300]]
    answered = {c.args[0] for c in github.reply_to_thread.call_args_list}
    problems = [f"no answer to {t['id']}" for t in case.threads if t["id"] not in answered]
    if case.hidden:
        folder = cfg.worktree_root / "1-CHECK" / "app"
        folder.parent.mkdir(parents=True, exist_ok=True)
        git(tmp, "clone", "-q", "--branch", BRANCH, str(tmp / "app.git"), str(folder))
        write(folder, {"test_hidden_eval.py": case.hidden, "run_hidden.py": RUNNER.replace("test_*.py", "test_hidden_eval.py")})
        passed, output = run_command(folder, "python3 -B run_hidden.py", cfg, "hidden test")
        problems += [] if passed else [output.strip()[-300:]]
    return problems


def run(case: FollowUp, token: str) -> tuple[str, list[str], float, int, int]:
    tmp = Path(tempfile.mkdtemp(prefix=f"shadowdev-eval-followup-{case.name}-"))
    record, started = RECORDS.setdefault(str(tmp), Record()), time.monotonic()
    before = prepare(tmp, case)
    repo = Repo(name="app", github=f"{tmp.name}/app", description="the shop", release_prefix="release/", setup="touch .setup-done",
                test="python3 -B run_tests.py")
    project = Project(1, case.name, 1, OFFICE.cloud_id, OFFICE.url, frozenset({"EVAL"}), None, (repo,))
    actor = Actor(1, "Eval", "me", GitHubAccount(1, "eval", "eval", "none", "eval", "eval@example.com"),
                  ClaudeAccount(1, "eval", token, "k"), "all", {})
    github = mock.Mock()
    github.pr.return_value = {"number": 1, "state": "open", "title": "EVAL-1: a change", "body": "", "mergeable": not case.moved,
                              "head": {"sha": before, "ref": BRANCH}, "base": {"ref": TARGET}, "user": {"login": "eval"}}
    github.review_threads.return_value = ("OPEN", list(case.threads))
    github.latest_reviews.return_value = []
    github.pr_diff.return_value = gitops.git(gitops.existing(tmp / "app.git", tmp / "app.git"), "diff", f"{TARGET}...{BRANCH}")
    cfg = make_cfg(tmp, max_fix_attempts=3)
    github.check_runs.return_value = [{"id": 1, "name": "tests", "status": "completed", "conclusion": "failure",
                                       "output": {"text": case.ci}}]
    github.statuses.return_value = []
    try:
        status, message = case.act(repo, project, actor, cfg, github)
        problems = problems_of(case, tmp, cfg, status, message, before, github)
    except Exception as e:  # one broken case must not end the others
        problems = [f"crashed: {e!r}"[:300]]
    cost = sum(s["cost"] for s in record.steps.values())
    return case.name, problems, cost, tokens({"steps": record.steps}), round(time.monotonic() - started)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repeats", type=int, default=1)
    args, token = parser.parse_args(), login_token()
    local = mock.patch.object(gitops, "repo_url", lambda name: str(Path(tempfile.gettempdir()) / f"{name}.git"))
    with local, mock.patch.object(review, "ClaudeSession", Measured), ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda case: run(case, token), FOLLOWUPS * args.repeats))
    for name, problems, cost, used, seconds in results:
        print(f"{'FAIL' if problems else 'PASS'} {name:<11} ${cost:.3f} {used:>8,} tokens {seconds:>3}s {'; '.join(problems)}")
    print(f"{sum(not r[1] for r in results)}/{len(results)} right, ${sum(r[2] for r in results):.3f}")
    return 1 if any(r[1] for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
