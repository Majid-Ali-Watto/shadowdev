"""The made-up issues of evals/ (real runs cost Claude usage, so those are started by hand): each must be a fair question."""
import re
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from evals import followup
from evals.cases import CASES
from evals.review import REQUESTS, judge
from evals.run import check, tokens
from shadowdev.automation import gitops, review
from tests.helpers import make_cfg


class CasesTest(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg(Path(tempfile.mkdtemp()))

    def workspace(self, number: int = 1) -> Path:
        """Where a run works: the sandbox shows its commands no other folder."""
        folder = self.cfg.worktree_root / f"1-EVAL-{number}"
        folder.mkdir(parents=True)
        return folder

    def test_the_visible_tests_pass_and_the_hidden_ones_fail_on_the_code_as_reported(self):
        for number, case in enumerate(CASES):
            with self.subTest(case.name):
                workspace = self.workspace(number)
                for name, files in case.repos.items():
                    for path, text in files.items():
                        (workspace / name / path).parent.mkdir(parents=True, exist_ok=True)
                        (workspace / name / path).write_text(text)
                    done = subprocess.run([sys.executable, "-B", "run_tests.py"], cwd=workspace / name, capture_output=True)
                    self.assertEqual(done.returncode, 0, done.stderr)
                problems = check(case, workspace, self.cfg)
                self.assertEqual(bool(problems), bool(case.hidden), problems)

    def test_a_change_outside_the_issue_is_noticed(self):
        case = next(c for c in CASES if c.untouched)
        only_files = replace(case, hidden={})
        workspace = self.workspace()
        self.assertEqual(check(only_files, workspace, self.cfg), [f"{case.untouched[0]} was changed"])  # deleted
        name, _, file = case.untouched[0].partition("/")
        (workspace / case.untouched[0]).parent.mkdir(parents=True)
        for text, problems in ((case.repos[name][file], []), ("# edited\n", [f"{case.untouched[0]} was changed"])):
            (workspace / case.untouched[0]).write_text(text)
            self.assertEqual(check(only_files, workspace, self.cfg), problems)

    def test_a_follow_up_that_changes_nothing_or_the_wrong_thing_fails(self):
        local = mock.patch.object(gitops, "repo_url", lambda name: str(Path(tempfile.gettempdir()) / f"{name}.git"))

        class Idle:  # answers, but changes no file (or only one that does not matter)
            def __init__(self, cwd, env, **kw):
                self.cwd, self.label, self.model, self.effort = cwd, "idle", None, None

            def ask(self, prompt, tools, schema):
                (self.cwd / "app" / "NOTES").write_text("looked at it")
                for file in (self.cwd / "app" / "shop").glob("*.py"):  # the easy way out of a conflict: one side
                    ours = re.sub(r"<{7}[^\n]*\n(.*?)={7}\n.*?>{7}[^\n]*\n", r"\1", file.read_text(), flags=re.DOTALL)
                    file.write_text(ours)
                summary = {"summary": "I looked at this and everything seems to be fine as it is."}
                threads = [{"id": t["id"], "addressed": True, "reply": "Done."} for t in followup.FOLLOWUPS[0].threads]
                return {**summary, "threads": threads} if "threads" in schema["properties"] else summary

        with local, mock.patch.object(review, "ClaudeSession", Idle):
            for case in followup.FOLLOWUPS:
                with self.subTest(case.name):
                    self.assertTrue(followup.run(case, "sk-ant-oat01-x")[1])

    def test_the_hidden_tests_run_in_the_sandbox(self):
        # They import code that Claude wrote for a ticket that may be hostile: the home folder is out of its reach.
        case = replace(CASES[0], repos={"app": {}}, untouched=(), hidden={"app": f"""import os
import unittest


class T(unittest.TestCase):
    def test_home_is_empty(self):
        self.assertFalse(os.path.exists({str(Path(__file__).resolve())!r}))
"""})
        workspace = self.workspace()
        (workspace / "app").mkdir()
        self.assertEqual(check(case, workspace, self.cfg), [])

    def test_a_review_is_right_only_when_it_names_the_problem_in_its_file(self):
        wrong = next(r for r in REQUESTS if r.name == "lost-sunday")
        clean = next(r for r in REQUESTS if r.wrong is None)
        approve = {"verdict": "approve", "comments": [], "summary": "Fine."}
        found = {"verdict": "comment", "summary": "", "comments": [{"path": "shop/report.py", "line": 7, "body": "Sunday is lost"}]}
        elsewhere = {**found, "comments": [{"path": "shop/tags.py", "line": 7, "body": "Sunday is lost"}]}
        self.assertEqual([bool(judge(wrong, r)) for r in (approve, found, elsewhere)], [True, False, True])
        self.assertEqual([bool(judge(clean, r)) for r in (approve, found)], [False, True])

    def test_tokens_are_counted_over_all_steps(self):
        step = {"input_tokens": 1, "cache_creation_input_tokens": 2, "cache_read_input_tokens": 3, "output_tokens": 4}
        self.assertEqual(tokens({"steps": {"a": step, "b": step}}), 20)


if __name__ == "__main__":
    unittest.main()
