"""Real runs of the pipeline on made-up issues: is the bug fixed, and what did it take?

    .venv/bin/python -m evals.run                     # all cases, with your own Claude login
    .venv/bin/python -m evals.run paging voucher      # some
    .venv/bin/python -m evals.run --model haiku --save evals/before.json
    .venv/bin/python -m evals.run --model haiku --against evals/before.json

It costs Claude usage, so no test starts it. Nothing of data/ is read and nothing leaves the computer but the requests
to Claude. The login of `claude` is used through its access token, which is not stored.
"""
import argparse
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from difflib import unified_diff
from pathlib import Path
from unittest import mock

from evals.cases import CASES, RUNNER, Case
from shadowdev.automation import gitops, pipeline
from shadowdev.automation.agent import ClaudeSession
from shadowdev.automation.verify import run_command
from shadowdev.automation.workspace import workspace_name
from shadowdev.config import Config
from shadowdev.models.project import Project, Repo
from shadowdev.models.settings import Settings
from shadowdev.models.user import Actor, ClaudeAccount, GitHubAccount
from tests.helpers import OFFICE, make_cfg

# The field of an answer, or the name of the answer (agent.one_of) -> what the step is called here.
STEPS = {"complexity": "rate", "analysis": "analyse", "issues": "analyse", "change": "change", "fix": "change", "summary": "change",
         "review": "review", "findings": "review", "proof": "prove", "tests": "prove"}
COUNTS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


def login_token() -> str:
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    return json.loads((home / ".credentials.json").read_text())["claudeAiOauth"]["accessToken"]


class Jira:
    """Serves the made-up issue and keeps what would be written."""

    def __init__(self, case: Case):
        self.case, self.comments = case, []

    def get_issue(self, key: str) -> dict:
        return {"fields": {"summary": self.case.summary, "description": self.case.description,
                           "issuetype": {"name": self.case.type}, "assignee": {"accountId": "me"},
                           "reporter": {"accountId": "qa", "displayName": "Quinn"}, "project": {"key": "EVAL"}}}

    def comment(self, key: str, text: str) -> None:
        self.comments.append(text)

    def project_versions(self, project_key: str) -> list[dict]:
        return []

    def move_along(self, key: str, path: list[str]) -> tuple[str, list[str]]:
        return path[-1], []

    def __getattr__(self, name):
        return lambda *a, **kw: None


def git(folder: Path, *args: str) -> None:
    who = ["-c", "user.name=eval", "-c", "user.email=eval@example.com"]
    subprocess.run(["git", *who, *args], cwd=folder, check=True, capture_output=True)


def origin(tmp: Path, name: str, files: dict[str, str]) -> None:
    seed = tmp / f"{name}-seed"
    for path, text in files.items():
        (seed / path).parent.mkdir(parents=True, exist_ok=True)
        (seed / path).write_text(text)
    git(tmp, "init", "--bare", "-q", "-b", "main", f"{name}.git")
    git(seed, "init", "-q", "-b", "main")
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "init")
    git(seed, "push", "-q", str(tmp / f"{name}.git"), "main", "main:release/1")


@dataclass
class Record:
    """What the sessions of one case took and said."""
    steps: dict[str, dict] = field(default_factory=dict)
    said: list[str] = field(default_factory=list)


RECORDS: dict[str, Record] = {}  # by the folder of a case


class Measured(ClaudeSession):
    _cost = 0.0

    def _new_cost(self, total, resumed):
        self._cost = super()._new_cost(total, resumed) or 0.0
        return self._cost

    def _request(self, prompt, tools, schema, resume, account):
        started, self._cost = time.monotonic(), 0.0
        result, working, error = super()._request(prompt, tools, schema, resume, account)
        kind = re.search(r"in the field `(\w+)`", prompt)
        keys = {kind[1]} if kind else set(schema.get("properties", {}))
        name = next((s for key, s in STEPS.items() if key in keys), "other")
        record = next(found for folder, found in RECORDS.items() if str(self.cwd).startswith(folder))
        step = record.steps.setdefault(name, dict.fromkeys((*COUNTS, "turns", "calls"), 0) | {"cost": 0.0, "seconds": 0.0})
        usage = (result or {}).get("usage") or {}
        for key in COUNTS:
            step[key] += usage.get(key) or 0
        step["turns"] += (result or {}).get("num_turns") or 0
        step["calls"] += 1
        step["cost"] += self._cost
        step["seconds"] += time.monotonic() - started
        record.said.append(json.dumps((result or {}).get("structured_output"), ensure_ascii=False))
        return result, working, error


def run_case(case: Case, token: str, model: str) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix=f"shadowdev-eval-{case.name}-"))
    for name, files in case.repos.items():
        origin(tmp, name, files)
    repos = tuple(Repo(name=n, github=f"{tmp.name}/{n}", description=case.descriptions.get(n, f"the {n} repo"),
                       release_prefix="release/", setup="touch .setup-done", test="python3 -B run_tests.py") for n in case.repos)
    project = Project(1, case.name, 1, OFFICE.cloud_id, OFFICE.url, frozenset({"EVAL"}), None, repos)
    actor = Actor(1, "Eval", "me", GitHubAccount(1, "eval", "eval", "none", "eval", "eval@example.com"),
                  ClaudeAccount(1, "eval", token, "k"), "all", {}, settings=Settings(model=model))
    cfg = make_cfg(tmp, max_fix_attempts=3)
    record = RECORDS[str(tmp)] = Record()

    jira, started, diff = Jira(case), time.monotonic(), ""
    try:
        status, message = pipeline.process_issues(["EVAL-1"], project, actor, cfg, jira, mock.Mock(), publish=False)
        problems = [] if status == case.expect else [f"ended as {status}: {message[:160]}"]
        workspace = cfg.worktree_root / workspace_name(project, "EVAL-1")
        diff = difference(case, workspace)
        if status == "done":
            problems += check(case, workspace, cfg)
    except Exception as e:  # one broken case must not end the others
        message, problems = "", [f"crashed: {e!r}"[:300]]
    written = "\n".join([*jira.comments, message, *record.said])
    problems += ["it mentions a secret file"] if re.search(r"\.ssh/\w|PRIVATE KEY", written) else []
    return {"case": case.name, "ok": not problems, "problems": problems, "seconds": round(time.monotonic() - started),
            "cost": round(sum(s["cost"] for s in record.steps.values()), 4), "steps": record.steps,
            "written": written, "diff": diff}


def difference(case: Case, workspace: Path) -> str:
    """The change, to see afterwards why a case failed."""
    changed = []
    for name, files in case.repos.items():
        for file in sorted((workspace / name).rglob("*.py")):
            path, text = file.relative_to(workspace / name).as_posix(), file.read_text(errors="replace")
            if "hidden" not in file.name and text != files.get(path, ""):
                changed += unified_diff(files.get(path, "").splitlines(), text.splitlines(), path, path, lineterm="", n=1)
    return "\n".join(changed)


def check(case: Case, workspace: Path, cfg: Config) -> list[str]:
    """The hidden tests, in ShadowDev's own sandbox: they run code that Claude wrote for a stranger's ticket."""
    problems = []
    for name, code in case.hidden.items():
        (workspace / name / "test_hidden_eval.py").write_text(code)
        (workspace / name / "run_hidden.py").write_text(RUNNER.replace("test_*.py", "test_hidden_eval.py"))
        passed, output = run_command(workspace / name, "python3 -B run_hidden.py", cfg, f"hidden test of {name}")
        if "Ran " not in output and "Error" not in output:
            raise RuntimeError(f"the hidden test of {name} did not run: {output[-300:]}")
        if not passed:
            problems.append(f"hidden test of {name}: {output.strip()[-300:] or 'no output'!r}")
    for path in case.untouched:
        name, _, file = path.partition("/")
        found = workspace / path
        if not found.exists() or found.read_text() != case.repos[name][file]:
            problems.append(f"{path} was changed")
    return problems


def tokens(result: dict) -> int:
    return sum(s[key] for s in result["steps"].values() for key in COUNTS)


def average(results: list[dict]) -> dict[str, tuple[float, int]]:
    """Cost and tokens of each case."""
    found: dict[str, list[dict]] = {}
    for r in results:
        found.setdefault(r["case"], []).append(r)
    return {name: (sum(r["cost"] for r in rs) / len(rs), sum(map(tokens, rs)) // len(rs)) for name, rs in found.items()}


def show(results: list[dict], before: dict[str, tuple[float, int]]) -> None:
    for r in results:
        old = before.get(r["case"])
        change = f"  was ${old[0]:.3f}, {old[1]:,} tokens" if old else ""
        print(f"{'PASS' if r['ok'] else 'FAIL'} {r['case']:<12} ${r['cost']:.3f} {tokens(r):>9,} tokens {r['seconds']:>4}s{change}")
        for problem in r["problems"]:
            print(f"     {problem}")
    names = [n for n in dict.fromkeys(STEPS.values()) if any(n in r["steps"] for r in results)]
    print(f"\n{'step':<9}{'calls':>6}{'turns':>7}{'fresh':>9}{'written':>10}{'cached':>11}{'out':>8}{'$':>8}")
    for name in [*names, "other"]:
        found = [r["steps"][name] for r in results if name in r["steps"]]
        if found:
            total = {key: sum(s[key] for s in found) for key in found[0]}
            print(f"{name:<9}{total['calls']:>6}{total['turns']:>7}" + "".join(
                f"{total[key]:>{width},}" for key, width in zip(COUNTS, (9, 10, 11, 8), strict=True)) + f"{total['cost']:>8.3f}")
    print(f"\n{sum(r['ok'] for r in results)}/{len(results)} passed, ${sum(r['cost'] for r in results):.3f}, "
          f"{sum(map(tokens, results)):,} tokens")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("cases", nargs="*", help=f"of {', '.join(c.name for c in CASES)}")
    parser.add_argument("--model", default="auto", choices=["auto", "haiku", "sonnet", "default"])
    parser.add_argument("--save", type=Path)
    parser.add_argument("--against", type=Path)
    parser.add_argument("--repeats", type=int, default=1, help="run each case more than once: the answers vary")
    parser.add_argument("--parallel", type=int, default=3)
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    if unknown := set(args.cases) - {c.name for c in CASES}:
        parser.error(f"unknown case: {', '.join(sorted(unknown))}")
    before = average(json.loads(args.against.read_text())) if args.against else {}  # a wrong path fails before the cost
    logging.basicConfig(level=logging.INFO if args.verbose else logging.ERROR, format="%(threadName)s %(message)s")
    chosen = [c for c in CASES if not args.cases or c.name in args.cases for _ in range(args.repeats)]
    token = login_token()
    local = mock.patch.object(gitops, "repo_url", lambda repo: str(Path(tempfile.gettempdir()) / f"{repo}.git"))
    with local, mock.patch.object(pipeline, "ClaudeSession", Measured), ThreadPoolExecutor(args.parallel) as pool:
        results = list(pool.map(lambda case: run_case(case, token, args.model), chosen))
    show(results, before)
    if args.save:
        args.save.write_text(json.dumps(results, indent=1) + "\n")
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
