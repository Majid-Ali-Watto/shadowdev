"""Running a repo's setup and test commands in the sandbox, and judging a change by them.

Test gate: "no new failures". Each repo's `test` command writes JUnit XML reports into
$SHADOWDEV_REPORT_DIR. The same command is first run on the untouched base branch (once per
base commit, shared by parallel runs); tests that already fail there are not held against
the change.
"""
import hashlib
import json
import logging
import re
import shutil
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..config import Config
from ..models.project import Repo
from . import gitops, sandbox
from .cancel import NEVER, CancelToken

log = logging.getLogger("shadowdev")

OUTPUT_LIMIT = 8000
MAX_FILE_BYTES = 2 * 1024**3  # a setup/test command cannot write a file bigger than this
MAX_REPORT_BYTES = 50 * 1024**2  # a bigger JUnit report is not read
MAX_REPORTS = 500
REPORT_DIR_ENV = "SHADOWDEV_REPORT_DIR"
MAX_BASELINES = 64  # baseline results kept (by repo, base commit and commands); the oldest go first
NOT_TESTED = "no test command is set for this repo, so the change was not tested"
# What a change never touches, as it is written from an issue, a review comment or CI output, which anyone
# may have written: what CI runs with the repository's secrets, and what says who must review a change;
CI_CONFIG = re.compile(
    r"\.(?:github|gitea|forgejo)/(?:workflows|actions)/|(?:\.github/)?dependabot\.ya?ml$"
    r"|(?:\.(?:github|gitlab|gitea|forgejo|bitbucket)/|docs/)?CODEOWNERS$"
    r"|\.(?:circleci|buildkite|gitlab/ci|azuredevops|azure-pipelines|woodpecker)/"
    r"|(?:.*/)?(?:\.gitlab-ci|\.travis|\.drone|\.woodpecker|azure-pipelines[^/]*|bitbucket-pipelines)\.ya?ml$|(?:.*/)?Jenkinsfile(?:[.-][^/]*)?$",
    re.IGNORECASE | re.DOTALL)
# and what a tool runs by itself on the machine of whoever checks the change out (git hooks, editors, Claude Code).
AUTO_RUN = re.compile(
    r"(?:.*/)?(?:\.husky/|\.claude/hooks/|\.claude/settings[^/]*\.json$|\.mcp\.json$|\.vscode/tasks\.json$"
    r"|\.pre-commit-config\.ya?ml$|\.?lefthook\.ya?ml$)", re.IGNORECASE | re.DOTALL)
# Credentials in full, not just a prefix (code may well name one, as a pattern): a change carrying
# one would publish it under the developer's name. Claude's own token is one of them.
CODE_SECRET_RE = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,}|sk-ant-[A-Za-z0-9_-]{20,}|xox[abpr]-[A-Za-z0-9-]{20,}"
    r"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|sk_live_[0-9A-Za-z]{20,}|ATATT3[A-Za-z0-9_=-]{20,}"
    r"|gl(?:pat|ptt|rt|dt|cbt)-[A-Za-z0-9_.-]{20,}|sk-(?:proj|or|svcacct)-[A-Za-z0-9_-]{20,}|gsk_[A-Za-z0-9]{40,}|xai-[A-Za-z0-9]{40,}"
    r"|lin_(?:api|oauth)_[A-Za-z0-9]{30,}|BBDC-[A-Za-z0-9+/]{40,}|[A-Za-z0-9]{52}JQQJ9[A-Za-z0-9]{14,}AZDO[A-Za-z0-9]{4})"
    r"|https://(?:hooks\.slack\.com/services|discord(?:app)?\.com/api/webhooks)/[A-Za-z0-9/_-]{40,}"
    r"|-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")


@dataclass
class TestRun:
    ok: bool  # exit code 0
    output: str
    reports: set[str]  # JUnit report file names written
    failures: set[str]  # ids of failed/errored test cases


@dataclass
class Checkout:
    label: str  # the branch, for logs
    repo: Repo
    base: str  # branch the work is cut from and the PR goes into
    base_commit: str
    clone: gitops.Clone  # this run's clone
    prepared: bool = False  # setup command has run successfully
    baseline: TestRun | None = None  # test run on the untouched base branch
    cancel: CancelToken = NEVER

    @property
    def worktree(self) -> Path:
        return self.clone.path


def run_command(cwd: Path, command: str, cfg: Config, label: str, cancel: CancelToken = NEVER, writable: list[Path] = (),
                **env: str) -> tuple[bool, str]:
    """Run a project command (setup/test) in the sandbox: it executes code Claude wrote. It may write
    only in `cwd`'s clone or worktree and in `writable` (sandbox.wrap_command).
    Limits: cfg.command_timeout_seconds, MAX_FILE_BYTES per file written, and only the last
    OUTPUT_LIMIT characters of its output are kept in memory. Logged with `label`."""
    first_line = command.strip().splitlines()[0]
    log.info("%s: $ %s%s", label, first_line, " …" if "\n" in command.strip() else "")
    started, timeout = time.monotonic(), cfg.command_timeout_seconds
    argv = [*sandbox.limits_prefix(cfg), "prlimit", f"--fsize={MAX_FILE_BYTES}", "--core=0", "--",
            *sandbox.wrap_command(command, cfg, cwd, writable)]
    with tempfile.TemporaryFile() as sandbox_says:
        proc = sandbox.Process(argv, cwd=cwd, env=sandbox.env(Path.home(), **env),
                               stdout=subprocess.PIPE, stderr=sandbox_says)
        watchdog = threading.Timer(timeout, proc.kill)
        watchdog.start()
        tail = bytearray()
        with cancel.tracking(proc):
            try:
                for chunk in iter(lambda: proc.stdout.read(65536), b""):
                    tail += chunk
                    del tail[:-OUTPUT_LIMIT * 4]
                proc.wait()
            finally:
                watchdog.cancel()
                proc.stdout.close()
        sandbox_says.seek(0)
        said = sandbox_says.read(OUTPUT_LIMIT)
        if proc.returncode and sandbox.STARTED.encode() not in said:
            tail += said
    cancel.check()
    output = tail.decode(errors="replace")[-OUTPUT_LIMIT:]
    took = time.monotonic() - started
    if took >= timeout:
        log.warning("%s: timed out after %ds", label, timeout)
        return False, f"timed out after {timeout}s\n{output}"
    if proc.returncode == 0:
        log.info("%s: ok in %.0fs", label, took)
    else:
        last = "\n".join(output.rstrip().splitlines()[-15:])
        log.info("%s: exit %d in %.0fs; last lines:\n%s", label, proc.returncode, took, last)
    return proc.returncode == 0, output


def junit_results(report_dir: Path) -> tuple[set[str], set[str]]:
    """(readable report file names, ids of failed or errored test cases). The reports were written
    by the code under test, and are read outside the sandbox: only regular files of a sane size
    are opened (a link could point anywhere, a pipe would block, a huge file would fill memory)."""
    reports, failures = set(), set()
    for path in sorted(report_dir.glob("*.xml"))[:MAX_REPORTS]:
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_REPORT_BYTES:
                continue
            # Hostile XML: ElementTree never resolves external entities, expat (>= 2.4) caps entity
            # expansion, and the file's size is capped above.
            cases = list(ET.parse(path).iter("testcase"))  # noqa: S314
        except (ET.ParseError, OSError):
            continue  # unreadable counts as missing
        reports.add(path.name)
        for case in cases:
            if case.find("failure") is not None or case.find("error") is not None:
                failures.add(f"{path.stem}: {case.get('classname')} :: {case.get('name')}")
    return reports, failures


def run_tests(repo: Repo, cwd: Path, report_dir: Path, cfg: Config, label: str, cancel: CancelToken = NEVER) -> TestRun:
    shutil.rmtree(report_dir, ignore_errors=True)
    report_dir.mkdir(parents=True)
    ok, output = run_command(cwd, repo.test, cfg, label, cancel, [report_dir], **{REPORT_DIR_ENV: str(report_dir)})
    reports, failures = junit_results(report_dir)
    log.info("%s: %d report(s), %d failing test(s)", label, len(reports), len(failures))
    return TestRun(ok, f"[{repo.name}] $ {repo.test}\n{output}", reports, failures)


def measure_baseline(c: Checkout, commit: str, scratch: Path, cfg: Config) -> TestRun:
    """Run the repo's tests on its untouched base branch, in a throwaway worktree
    outside Claude's workspace."""
    path = scratch / "baseline" / c.repo.name
    label = f"{c.label}: {c.repo.name} baseline on {c.base}"
    gitops.git(c.clone, "worktree", "add", "--detach", str(path), commit)
    try:
        if c.repo.setup:
            ok, output = run_command(path, c.repo.setup, cfg, f"{label}, setup", c.cancel)
            if not ok:
                raise RuntimeError(f"{c.repo.name}: setup fails on unmodified {c.base}:\n{output[-1500:]}")
        run = run_tests(c.repo, path, scratch / "reports" / f"{c.repo.name}.baseline", cfg, f"{label}, tests", c.cancel)
        if not run.ok and not run.reports:
            raise RuntimeError(
                f"{c.repo.name}: tests on unmodified {c.base} fail without writing a JUnit report "
                f"to ${REPORT_DIR_ENV}; check its test command:\n{run.output[-1500:]}"
            )
        return run
    finally:
        gitops.git(c.clone, "worktree", "remove", "--force", str(path))


class BaselineStore(Protocol):
    """Where baselines outlive the process (repositories/baselines.py): by key, {ok, reports, failures}."""
    def load(self, key: str) -> dict | None: ...
    def save(self, key: str, result: dict) -> None: ...


class Baselines:
    """Baseline test results by (repo, base commit, commands). Parallel runs on the same base
    branch share one, instead of each running the whole suite on the untouched code. Only the
    results are kept, never the code, and only the MAX_BASELINES most recently used; with a store
    (`use`), also across restarts, without their output."""

    def __init__(self, limit: int = MAX_BASELINES):
        self._runs: OrderedDict[tuple, TestRun] = OrderedDict()
        self._locks: dict[tuple, threading.Lock] = {}
        self._guard = threading.Lock()
        self._limit = limit
        self._store: BaselineStore | None = None

    def use(self, store: BaselineStore | None) -> None:
        self._store = store

    @staticmethod
    def _key(key: tuple) -> str:
        return hashlib.sha256(json.dumps(key).encode()).hexdigest()

    def _stored(self, key: tuple) -> TestRun | None:
        try:
            found = self._store.load(self._key(key)) if self._store else None
        except Exception:  # only time is lost: the baseline is measured again
            log.warning("could not read a stored baseline", exc_info=True)
            return None
        return TestRun(bool(found["ok"]), "", set(found["reports"]), set(found["failures"])) if found else None

    def _keep(self, key: tuple, run: TestRun) -> None:
        try:
            if self._store:
                self._store.save(self._key(key), {"ok": run.ok, "reports": sorted(run.reports),
                                                  "failures": sorted(run.failures)})
        except Exception:
            log.warning("could not store a baseline", exc_info=True)

    def get(self, c: Checkout, scratch: Path, cfg: Config) -> TestRun:
        commit = c.base_commit
        key = (c.repo.github, commit, c.repo.setup, c.repo.test)
        with self._guard:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:  # a second run on the same commit waits for the first one's baseline
            with self._guard:
                run = self._runs.get(key)
                if run:
                    self._runs.move_to_end(key)
            run = run or self._stored(key)
            if run:
                log.info("%s: %s baseline on %s (%s) already measured; reusing it",
                         c.label, c.repo.name, c.base, commit[:10])
            else:
                run = measure_baseline(c, commit, scratch, cfg)
                self._keep(key, run)
            with self._guard:
                self._runs[key] = run
                while len(self._runs) > self._limit:
                    old, _ = self._runs.popitem(last=False)
                    self._locks.pop(old, None)
            return run

    def clear(self) -> None:
        """Forget every result, and the store."""
        with self._guard:
            self._runs.clear()
            self._locks.clear()
            self._store = None


BASELINES = Baselines()


def check(c: Checkout, scratch: Path, cfg: Config) -> tuple[bool, str]:
    """Set up the worktree on first use (setup may legitimately change with the change,
    e.g. package.json, so a failure here is reported back too), then run its tests and
    compare against the base branch baseline.

    The commands run the change's code and its dependencies, and are set in the project's settings,
    not the developer whose PR it becomes. So they must leave the code as they found it: anything
    they change would be committed under the developer's name. Raises if they changed it."""
    if not c.repo.test:
        return True, NOT_TESTED
    if c.baseline is None:
        c.baseline = BASELINES.get(c, scratch, cfg)
    scratch.mkdir(parents=True, exist_ok=True)
    index = scratch / f"{c.repo.name}.index"
    before = gitops.snapshot(c.clone, index)
    result = _check(c, scratch, cfg)
    altered = gitops.changed_files(c.clone, before, gitops.snapshot(c.clone, index))
    if altered:
        raise RuntimeError(f"{c.repo.name}: its setup/test commands changed files that would be committed "
                           f"({', '.join(altered[:10])}); nothing was pushed. Make them leave the code as it is "
                           "(no --fix, no snapshot updates), or ignore those files in .gitignore.")
    return result


def _check(c: Checkout, scratch: Path, cfg: Config) -> tuple[bool, str]:
    if not c.prepared and c.repo.setup:
        ok, output = run_command(c.worktree, c.repo.setup, cfg, f"{c.label}: {c.repo.name} change, setup", c.cancel)
        if not ok:
            return False, f"[{c.repo.name}] $ {c.repo.setup}\n{output}"
        c.prepared = True
    run = run_tests(c.repo, c.worktree, scratch / "reports" / c.repo.name, cfg, f"{c.label}: {c.repo.name} change, tests", c.cancel)
    # A report the base branch's tests write and this change's don't is a failure, even at exit 0: the
    # suite was skipped or lost its reports, so nothing shows it passed.
    missing = c.baseline.reports - run.reports
    if run.ok and not missing:
        return True, run.output
    new = sorted(run.failures - c.baseline.failures)
    if run.reports and not missing and not new:
        return True, run.output  # only failures that already exist on the base branch
    problems = []
    if not run.ok and not run.reports:
        problems.append("The test command failed before producing any test report.")
    if missing:
        problems.append(f"No test report from: {', '.join(sorted(missing))}, which the base branch's tests write "
                        + ("(the command exited 0, so its tests were skipped or their reports lost)." if run.ok
                           else "(suite crashed?)."))
    if new:
        problems.append(f"Tests that pass on {c.base} but fail now:\n" + "\n".join(new[:50]))
    return False, "\n".join(problems) + "\n" + run.output


def unshippable(c: Checkout, scratch: Path) -> str | None:
    """Why the change can't be pushed whatever its tests say, or None: it edits CI configuration
    (CI_CONFIG) or what runs by itself on a developer's machine (AUTO_RUN), or adds a credential
    (CODE_SECRET_RE). Only what the run changed counts: what differs both from the commit the clone is on
    and from the base it is tested against, so what a merge brings in from the base is not the change's."""
    scratch.mkdir(parents=True, exist_ok=True)
    tree = gitops.snapshot(c.clone, scratch / f"{c.repo.name}.guard-index")
    starts = {gitops.git(c.clone, "rev-parse", f"{commit}^{{tree}}") for commit in ("HEAD", c.base_commit)}
    # Names unquoted (-z): git quotes an unusual one ("…\t…"), which a prefix would not match.
    paths = set.intersection(*({p for p in gitops.git(c.clone, "diff-tree", "-r", "-z", "--name-only", start, tree).split("\0") if p}
                               for start in starts))
    if not paths:
        return None
    ci = sorted(p for p in paths if CI_CONFIG.match(p))
    auto_run = sorted(p for p in paths if AUTO_RUN.match(p))
    added = set.intersection(*(_added_lines(c.clone, start, tree) for start in starts))
    leaked = sorted({where for where, line in added if CODE_SECRET_RE.search(line.replace("\0", ""))})  # \0: UTF-16
    problems = []
    if ci:
        problems.append(f"[{c.repo.name}] The change edits CI configuration ({', '.join(ci[:10])}), which CI runs with "
                        "the repository's secrets or which says who must review: that is not changed here. Undo those edits.")
    if auto_run:
        problems.append(f"[{c.repo.name}] The change edits what runs by itself on a developer's machine "
                        f"({', '.join(auto_run[:10])}): that is not changed here. Undo those edits.")
    if leaked:
        problems.append(f"[{c.repo.name}] The change adds what looks like a credential (a token or a private key) in "
                        f"{', '.join(leaked[:10])}. Remove it: real credentials never go in the code.")
    if problems:
        log.warning("%s: %s can't be pushed: %s", c.label, c.repo.name, " ".join(problems))
    return "\n".join(problems) or None


def _added_lines(clone: gitops.Clone, tree_a: str, tree_b: str) -> set[tuple[str, str]]:
    """(file, line) for each line added from tree_a to tree_b. Every added line is found, however the
    file is named (the name, from the diff's header, only says where) and whatever it holds: a binary
    file's too, and a line ends only at \\n, as git's do."""
    added, where, in_hunk = set(), "?", False
    diff = gitops.git(clone, "diff-tree", "-r", "-p", "--text", "--no-color", "--no-ext-diff", "--no-textconv", tree_a, tree_b)
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            where, in_hunk = "?", False
        elif not in_hunk and line.startswith("+++ "):
            where = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith("+"):
            added.add((where, line[1:]))
    return added


def changed_paths(c: Checkout, scratch: Path) -> set[str]:
    """Files the change adds or modifies in the repo, as git names them (relative to the repo)."""
    scratch.mkdir(parents=True, exist_ok=True)
    tree = gitops.snapshot(c.clone, scratch / f"{c.repo.name}.paths-index")
    return set(gitops.changed_files(c.clone, gitops.git(c.clone, "rev-parse", "HEAD^{tree}"), tree))


def change_diff(c: Checkout, scratch: Path) -> str:
    """The change as a diff from the commit the clone is on: every file a commit would take."""
    scratch.mkdir(parents=True, exist_ok=True)
    tree = gitops.snapshot(c.clone, scratch / f"{c.repo.name}.diff-index")
    return gitops.git(c.clone, "diff-tree", "-p", "--no-color", "--no-ext-diff", "--no-textconv", "HEAD^{tree}", tree)


def reproduces(c: Checkout, tests: list[str], scratch: Path, cfg: Config) -> list[str]:
    """Run the repo's tests on its untouched base commit with only the change's test files `tests`
    (relative to the repo, among changed_paths) copied in, in a throwaway worktree outside Claude's
    workspace. Returns the tests that fail there but not in the baseline: none means the tests do
    not reproduce the bug. Needs the baseline, so call it after check()."""
    path = scratch / "regression" / c.repo.name
    label = f"{c.label}: {c.repo.name} regression tests on {c.base}"
    gitops.git(c.clone, "worktree", "add", "--detach", str(path), c.base_commit)
    try:
        for test in tests:
            source = c.worktree / test
            if source.is_symlink() or not source.is_file():
                continue  # only plain files of the change are carried over
            (path / test).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, path / test)
        if c.repo.setup:
            ok, output = run_command(path, c.repo.setup, cfg, f"{label}, setup", c.cancel)
            if not ok:
                log.warning("%s: setup failed, so the regression tests were not checked:\n%s", label, output[-1500:])
                return []
        run = run_tests(c.repo, path, scratch / "reports" / f"{c.repo.name}.regression", cfg, f"{label}, tests", c.cancel)
        return sorted(run.failures - c.baseline.failures)
    finally:
        gitops.git(c.clone, "worktree", "remove", "--force", str(path))


def changed(checkouts: list[Checkout]) -> list[Checkout]:
    return [c for c in checkouts if gitops.git(c.clone, "status", "--porcelain")]


