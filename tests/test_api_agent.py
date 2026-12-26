"""An AI other than Claude (automation/api_agent.py) against a provider's API faked on a local server: the tools run in
the real sandbox, the answer fits the schema, and the key goes nowhere but the provider."""
import http.server
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from shadowdev.automation import agent, api_agent, limits, workspace
from shadowdev.automation.agent import EDIT_TOOLS, READ_ONLY_TOOLS, ClaudeRefused, ClaudeSession, account_env
from shadowdev.automation.api_agent import ANSWER, problems
from shadowdev.automation.cancel import Cancelled, CancelToken
from shadowdev.clients.refusals import REFUSALS, key
from shadowdev.config import _ai_endpoints
from shadowdev.models import ai
from shadowdev.models.user import ClaudeAccount

from .helpers import make_cfg

SCHEMA = {"type": "object", "properties": {"summary": {"type": "string"}, "size": {"type": "string", "enum": ["s", "l"]}},
          "required": ["summary"]}
KEY = "sk-local-0123456789"


def call(name: str, /, **args) -> dict:
    return {"id": f"c-{name}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def says(*calls, text: str | None = None, **more) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": text, "tool_calls": list(calls), "junk": 1, **more}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100}}


class Provider:
    """A chat API that answers with `answers` in turn ((status, body) or a body; a function of the request), then the last again."""

    def __init__(self, test: unittest.TestCase):
        self.answers, self.requests, self.headers = [], [], []
        provider = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                provider.requests.append(body)
                provider.headers.append(self.headers.get("Authorization"))
                answer = provider.answers.pop(0) if len(provider.answers) > 1 else provider.answers[0]
                answer = answer(body) if callable(answer) else answer
                status, answer = answer if isinstance(answer, tuple) else (200, answer)
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        test.addCleanup(server.server_close)
        test.addCleanup(server.shutdown)
        ai.use({"local": f"http://127.0.0.1:{server.server_address[1]}/v1"})
        test.addCleanup(ai.use, {})

    def results(self) -> list[str]:
        """What the tools said, as the last request gave it back."""
        return [m["content"] for m in self.requests[-1]["messages"] if m["role"] == "tool"]


class ApiAgentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = make_cfg(self.tmp)
        self.folder = self.cfg.worktree_root / "1-MAR-1"
        (self.folder / "fe").mkdir(parents=True)
        (self.folder / "fe" / "calc.py").write_text("def add(a, b):\n    return a - b\n")
        self.provider = Provider(self)
        self.account = ClaudeAccount(1, "mine", KEY, "abc", provider="local", options=ai.Options("big", "small", 2, 10))
        REFUSALS.configure(lambda k: (3, 3600), lambda k: None)
        self.addCleanup(REFUSALS.configure, lambda k: (3, 3600), lambda k: None)

    def session(self, **kw) -> ClaudeSession:
        return ClaudeSession(self.folder, account_env(self.cfg, self.account), self.cfg, "MAR-1", **kw)

    def test_it_finds_edits_and_answers(self):
        self.provider.answers = [
            says(call("Grep", pattern="def add", glob="*.py"), call("Glob", pattern="**/*.py"), call("Read", file_path="fe/calc.py")),
            says(call("Edit", file_path="fe/calc.py", old_string="a - b", new_string="a + b"),
                 call("Write", file_path="fe/new/test_calc.py", content="x\n"), reasoning_content="hm"),
            says(call(ANSWER, summary="Fixed add().")), says(call(ANSWER, summary="Again."))]
        session = self.session()
        self.assertEqual(session.ask("Fix it", EDIT_TOOLS, SCHEMA), {"summary": "Fixed add()."})
        self.assertEqual((self.folder / "fe" / "calc.py").read_text(), "def add(a, b):\n    return a + b\n")
        self.assertEqual((self.folder / "fe" / "new" / "test_calc.py").read_text(), "x\n")
        found = self.provider.results()
        self.assertEqual(found[:3], ["fe/calc.py:1:def add(a, b):", "fe/calc.py", "1\tdef add(a, b):\n2\t    return a - b"])
        sent = self.provider.requests[-1]["messages"]
        self.assertEqual(sent[-3].get("reasoning_content"), "hm")  # DeepSeek wants it back
        self.assertNotIn("junk", json.dumps(sent))
        self.assertEqual(set(self.provider.headers), {f"Bearer {KEY}"})
        self.assertNotIn(KEY, json.dumps(self.provider.requests))
        self.assertEqual(session.ask("And now?", READ_ONLY_TOOLS, SCHEMA), {"summary": "Again."})  # the same conversation
        self.assertIn("Fix it", json.dumps(self.provider.requests[-1]))

    def test_nothing_outside_the_workspace_is_read_or_written(self):
        secret = self.tmp / "secret.txt"
        secret.write_text("top secret")
        (self.folder / "fe" / "link.txt").symlink_to(secret)
        (self.folder / "fe" / "etc").symlink_to("/etc")
        (self.folder / "fe" / ".git").mkdir()
        self.provider.answers = [
            says(call("Read", file_path=str(secret)), call("Read", file_path="fe/link.txt"), call("Read", file_path="fe/etc/passwd"),
                 call("Read", file_path="../../data/shadowdev.db"), call("Write", file_path="fe/link.txt", content="x"),
                 call("Write", file_path="fe/.git/config", content="x"), call("Grep", pattern="secret|root:"), call("Bash", command="id")),
            says(call(ANSWER, summary="ok"))]
        self.session().ask("Go", EDIT_TOOLS, SCHEMA)
        results = self.provider.results()
        self.assertTrue(all(r.startswith("Error: ") for r in [*results[:6], results[7]]), results)
        self.assertEqual(results[6], "(nothing found)")
        self.assertEqual(secret.read_text(), "top secret")

    def test_it_looks_at_a_screenshot(self):
        (self.folder / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(20))
        self.provider.answers = [says(call("Read", file_path="shot.png")), says(call(ANSWER, summary="ok"))]
        self.session().ask("Look", READ_ONLY_TOOLS, SCHEMA)
        shown = self.provider.requests[-1]["messages"][-1]
        self.assertEqual((shown["role"], shown["content"][1]["image_url"]["url"][:22]), ("user", "data:image/png;base64,"))

    def test_a_model_that_takes_no_pictures_goes_on_without(self):
        (self.folder / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(20))
        self.provider.answers = [says(call("Read", file_path="shot.png")), (400, {"error": "image input is not supported"}),
                                 says(call("Read", file_path="shot.png")), says(call(ANSWER, summary="ok"))]
        self.assertEqual(self.session().ask("Look", READ_ONLY_TOOLS, SCHEMA), {"summary": "ok"})
        self.assertNotIn("base64", json.dumps(self.provider.requests[-1]))
        self.assertIn("can't look at pictures", self.provider.results()[-1])

    def test_a_reading_request_can_change_nothing(self):
        self.provider.answers = [says(call("Write", file_path="fe/calc.py", content="x")), says(call(ANSWER, summary="ok"))]
        self.session().ask("Look", READ_ONLY_TOOLS, SCHEMA)
        self.assertIn("there is no tool Write", self.provider.results()[0])
        with api_agent.Toolbox(self.cfg, self.folder, False, CancelToken()) as box:  # nor could the process
            self.assertFalse(box.call("Write", {"file_path": "fe/calc.py", "content": "x"})[0])
        self.assertIn("a - b", (self.folder / "fe" / "calc.py").read_text())

    def test_an_answer_that_does_not_fit_is_asked_for_again(self):
        broken = call(ANSWER)
        broken["function"]["arguments"] = '{"summary": "cut o'
        self.provider.answers = [says(text="Done!"), says(broken), says(call(ANSWER, size="xl")),
                                 says(call("Read", file_path="nope"), call(ANSWER, summary="too early")), says(call(ANSWER, summary="ok"))]
        self.assertEqual(self.session().ask("Go", READ_ONLY_TOOLS, SCHEMA), {"summary": "ok"})
        results = self.provider.results()
        self.assertIn("not a JSON object", results[0])
        self.assertIn("answer.summary is missing", results[1])
        self.assertIn("answer.size must be one of s, l", results[1])
        self.assertIn("failed: see to that first", results[3])

    def test_a_model_that_calls_no_tools_is_given_up(self):
        self.provider.answers = [says(text="I would change calc.py.")]
        with self.assertRaisesRegex(RuntimeError, "may not be able to call tools"):
            self.session().ask("Go", READ_ONLY_TOOLS, SCHEMA)

    def test_a_refused_key_is_the_account_s_and_counted_once(self):
        self.provider.answers = [(400, {"error": {"message": f"API key not valid: {KEY}"}})]
        with self.assertLogs("shadowdev") as logs, self.assertRaises(ClaudeRefused) as caught:
            for _ in range(3):
                try:
                    self.session().ask("Go", "", SCHEMA)
                except ClaudeRefused as e:
                    last = e
                    self.assertNotIn(KEY, str(e))
                    self.assertFalse(isinstance(e, Cancelled))
                    if REFUSALS.blocked(key(self.account.credential)):
                        break
            raise last
        self.assertEqual(len(self.provider.requests), 3)  # blocked at the third, no sooner
        self.assertEqual(caught.exception.config_dir, str(agent.claude_config_dir(self.cfg, self.account)))
        self.assertNotIn(KEY, "".join(logs.output))

    def test_a_busy_provider_is_asked_again_and_an_empty_account_is_not(self):
        self.provider.answers = [(429, {"error": {"message": "slow down"}}), (503, {}), {"error": {"message": "upstream"}},
                                 says(call(ANSWER, summary="ok"))]
        with mock.patch.object(api_agent, "WAITS", (0.01,) * 5):
            self.session().ask("Go", "", SCHEMA)
        self.assertEqual(len(self.provider.requests), 4)
        self.provider.answers = [(429, {"error": {"message": "You exceeded your current quota", "code": "insufficient_quota"}})]
        with self.assertRaisesRegex(RuntimeError, "no credit or quota"):
            self.session().ask("Go", "", SCHEMA)
        self.assertEqual(len(self.provider.requests), 5)

    def test_a_conversation_too_long_loses_its_oldest_tool_results(self):
        (self.folder / "fe" / "big.txt").write_text("word " * 380 + "\n")
        for n in range(40):
            (self.folder / "fe" / f"big{n}.txt").write_text(("word " * 380 + "\n") * 25)

        def model(body):
            size = len(json.dumps(body))
            if size > 300_000:
                return 400, {"error": {"message": "This model's maximum context length is 65536 tokens"}}
            read = sum(m["role"] == "tool" for m in body["messages"])
            return says(call("Read", file_path=f"fe/big{read}.txt")) if read < 10 else says(call(ANSWER, summary="ok"))
        self.provider.answers = [model]
        self.session().ask("Go", READ_ONLY_TOOLS, SCHEMA)
        self.assertEqual(self.provider.results()[0], api_agent.REMOVED)
        self.assertNotEqual(self.provider.results()[-1], api_agent.REMOVED)

    def test_stopping_the_run_does_not_wait_for_the_answer(self):
        token = CancelToken()
        self.provider.answers = [lambda body: time.sleep(5) or says(call(ANSWER, summary="late"))]
        threading.Timer(0.3, token.cancel).start()
        started = time.monotonic()
        with self.assertRaises(Cancelled):
            self.session(cancel=token).ask("Go", "", SCHEMA)
        self.assertLess(time.monotonic() - started, 3)

    def test_models_cost_and_the_daily_cap(self):
        spent = mock.Mock()
        limits.SPEND.use(spent)
        self.addCleanup(limits.SPEND.use, None)
        self.provider.answers = [says(call(ANSWER, summary="ok"))]
        session = self.session(model="haiku", effort="high")
        session.ask("Go", "", SCHEMA)
        self.assertAlmostEqual(spent.add.call_args.args[2], (1000 * 2 + 100 * 10) / 1e6)
        self.assertEqual((self.provider.requests[-1]["model"], workspace.shown_model(session)), ("small", "small"))
        self.assertTrue(workspace.step_up(session))
        self.assertEqual(workspace.shown_model(session), "big")
        self.assertFalse(workspace.step_up(session))  # Sonnet and the default are one model here: nothing stronger
        self.provider.answers = [{**says(call(ANSWER, summary="ok")), "usage": {"cost": 0.25}}]
        session.ask("Go", "", SCHEMA)
        self.assertEqual((self.provider.requests[-1]["model"], spent.add.call_args.args[2]), ("big", 0.25))

    def test_a_provider_taken_off_the_server_gets_nothing(self):
        ai.use({})
        with self.assertRaisesRegex(RuntimeError, "not an AI provider of this server"):
            self.session()

    def test_schema_problems(self):
        schema = {"type": "object", "additionalProperties": False, "required": ["a"], "properties": {
            "a": {"type": "array", "maxItems": 1, "items": {"type": "integer"}}, "b": {"type": "boolean"}}}
        self.assertEqual(problems({"a": [1], "b": True}, schema), [])
        self.assertEqual(problems({"a": [True, "x"], "c": 1}, schema),
                         ["answer.c is not asked for", "answer.a must have 0 to 1 items", "answer.a[0] must be of type integer",
                          "answer.a[1] must be of type integer"])

    def test_endpoints_setting(self):
        self.assertEqual(_ai_endpoints("ollama=http://localhost:11434/v1/, lab = https://ai.acme.com/v1"),
                         {"ollama": "http://localhost:11434/v1", "lab": "https://ai.acme.com/v1"})
        for bad in ("ollama", "openai=https://evil.com/v1", "x=ftp://a", "x=https://u:p@a/v1", "X=https://a"):
            with self.subTest(bad), self.assertRaises(SystemExit):
                _ai_endpoints(bad)


if __name__ == "__main__":
    unittest.main()
