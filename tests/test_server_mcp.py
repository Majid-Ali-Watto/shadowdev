"""The read-only MCP server (POST /mcp): tokens (shown once, kept as a hash, revocable), auth, user isolation,
the JSON-RPC protocol, and the two tools' output and caps. Drives the real HTTP server (server_base.WebTest)."""
import hashlib
import html
import http.client
import json
import re
from contextlib import closing

from shadowdev.services import mcp
from tests.helpers import add_developer
from tests.server_base import WebTest

SARA = "acc-sara"
SECRET = "sk-ant-" + "a" * 30  # a token-shaped string: never returned


class McpWebTest(WebTest):
    def rpc(self, message=None, token=None, raw=None, origin=None):
        """One POST /mcp: (status, body text, response headers)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if origin:
            headers["Origin"] = origin
        conn.request("POST", "/mcp", raw if raw is not None else json.dumps(message).encode(), headers)
        resp = conn.getresponse()
        text = resp.read().decode()
        conn.close()
        return resp.status, text, resp.headers

    def call(self, token, name, arguments=None):
        """tools/call: the JSON-RPC answer, which must be a result (protocol errors are checked by the caller)."""
        status, text, _ = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                    "params": {"name": name, "arguments": arguments or {}}}, token)
        self.assertEqual(status, 200)
        return json.loads(text)

    def data(self, token, name, arguments=None):
        """The JSON a successful tool call returned."""
        reply = self.call(token, name, arguments)
        self.assertFalse(reply["result"]["isError"], reply)
        return json.loads(reply["result"]["content"][0]["text"])

    def my_token(self):
        """Signs in, and makes a token on the Accounts tab's form (a page, not a redirect)."""
        self.sign_in()
        status, _, page = self.request("POST", "/mcp/token", {"csrf": self.csrf()})
        self.assertEqual(status, 200)
        return re.search(r"Bearer ([A-Za-z0-9_-]+)", html.unescape(page)).group(1)

    def make_run(self, uid, key, status="done", message="", repos="", step=""):
        run = self.runs.add(key, uid, self.market.id, "marketplace", repos=repos)
        self.runs.update(run, status, message)
        if step:
            self.runs.set_step(run, step)
        return run


class McpAuthTest(McpWebTest):
    def test_get_is_refused_with_the_allowed_method(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.request("GET", "/mcp")
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual((resp.status, resp.getheader("Allow")), (405, "POST"))

    def test_every_request_needs_a_live_token(self):
        self.developer()
        # Before any token exists: nothing is let in, and the answer says which scheme is wanted.
        status, _, headers = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="anything")
        self.assertEqual((status, headers["WWW-Authenticate"]), (401, "Bearer"))
        for token in (None, "", "Bearer x", "wrong-token"):
            status, _, _ = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=token)
            self.assertEqual(status, 401, token)
        status, _, headers = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=None)
        self.assertEqual(status, 401)
        self.assertEqual(headers["WWW-Authenticate"], "Bearer")

        token = self.my_token()
        status, text, _ = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=token)
        self.assertEqual((status, json.loads(text)), (200, {"jsonrpc": "2.0", "id": 1, "result": {}}))

        # Revoked: the same token is refused at once.
        self.assertEqual(self.request("POST", "/mcp/token/revoke", {"csrf": self.csrf()})[0], 303)
        status, _, headers = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=token)
        self.assertEqual((status, headers["WWW-Authenticate"]), (401, "Bearer"))

        # Replaced: the old token is refused, the new one works.
        old = self.my_token()
        new = self.my_token()
        self.assertNotEqual(old, new)
        self.assertEqual(self.rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=old)[0], 401)
        self.assertEqual(self.rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=new)[0], 200)

    def test_the_token_is_shown_once_and_kept_as_a_hash(self):
        self.developer()
        self.sign_in()
        status, _, page = self.request("POST", "/mcp/token", {"csrf": self.csrf()})
        self.assertEqual(status, 200)  # answered with the page, not redirected: no address holds the token
        page = html.unescape(page)
        token = page_token(page)
        self.assertIn(f"claude mcp add --transport http shadowdev {self.cfg.public_url}/mcp", page)
        # The next time the Accounts tab is shown, the value is not there any more.
        self.assertNotIn(token, self.request("GET", "/?tab=accounts")[2])
        with closing(self.app.users.db.connect()) as conn:
            stored = [row[0] for row in conn.execute("SELECT token_hash FROM mcp_tokens")]
            actions = [row[0] for row in conn.execute("SELECT action FROM activity WHERE user_id = ?", (self.me().id,))]
        self.assertEqual(stored, [hashlib.sha256(token.encode()).hexdigest()])
        self.assertNotIn(token, stored)
        self.assertIn("Created an MCP token", actions)

    def test_a_request_with_another_origin_is_refused(self):
        self.developer()
        token = self.my_token()
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        self.assertEqual(self.rpc(ping, token, origin="http://evil.example")[0], 403)
        self.assertEqual(self.rpc(ping, token, origin=self.cfg.public_url)[0], 200)

    def test_a_body_over_the_cap_is_refused(self):
        self.developer()
        token = self.my_token()
        self.assertEqual(self.rpc(token=token, raw=b"x" * 64_001)[0], 413)
        self.assertEqual(self.rpc(token=token, raw=b"")[0], 400)


def page_token(page: str) -> str:
    return re.search(r"Bearer ([A-Za-z0-9_-]+)", page).group(1)


class McpProtocolTest(McpWebTest):
    def setUp(self):
        super().setUp()
        self.uid = self.developer()
        self.token = self.my_token()

    def test_initialize_negotiates_the_version(self):
        def init(version):
            return json.loads(self.rpc({"jsonrpc": "2.0", "id": 7, "method": "initialize",
                                        "params": {"protocolVersion": version}}, self.token)[1])["result"]
        for version in ("2025-06-18", "2025-03-26", "2024-11-05"):
            self.assertEqual(init(version)["protocolVersion"], version)
        self.assertEqual(init("1999-01-01")["protocolVersion"], "2025-06-18")  # an unknown one: the newest
        result = init("2025-06-18")
        self.assertEqual(result["capabilities"], {"tools": {"listChanged": False}})
        self.assertEqual(result["serverInfo"]["name"], "shadowdev")
        reply = json.loads(self.rpc({"jsonrpc": "2.0", "id": 7, "method": "initialize", "params": {}}, self.token)[1])
        self.assertEqual(reply["error"]["code"], -32602)

    def test_notifications_and_responses_get_202_and_no_body(self):
        status, text, headers = self.rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, self.token)
        self.assertEqual((status, text), (202, ""))
        self.assertEqual(headers["Content-Length"], "0")
        self.assertEqual(self.rpc({"jsonrpc": "2.0", "id": 9, "result": {}}, self.token)[0], 202)
        # A notification is not answered, even when its method is unknown.
        self.assertEqual(self.rpc({"jsonrpc": "2.0", "method": "notifications/nope"}, self.token)[0], 202)

    def test_unknown_method_and_malformed_messages_get_the_json_rpc_errors(self):
        def error(**message):
            return json.loads(self.rpc(message, self.token)[1])["error"]["code"]
        self.assertEqual(error(jsonrpc="2.0", id=1, method="resources/list"), -32601)
        self.assertEqual(error(jsonrpc="2.0", id=1, method="tools/call", params={}), -32602)
        self.assertEqual(error(jsonrpc="2.0", id=1, method="tools/call", params={"name": "delete_run"}), -32602)
        self.assertEqual(error(jsonrpc="2.0", id=1, method="tools/call", params={"name": "list_runs", "arguments": []}), -32602)
        self.assertEqual(error(jsonrpc="1.0", id=3, method="ping"), -32600)
        status, text, _ = self.rpc(token=self.token, raw=b"[{\"jsonrpc\": \"2.0\", \"id\": 1, \"method\": \"ping\"}]")
        self.assertEqual(json.loads(text)["error"]["code"], -32600)
        status, text, _ = self.rpc(token=self.token, raw=b"{not json")
        self.assertEqual((status, json.loads(text)["error"]["code"], json.loads(text)["id"]), (200, -32700, None))

    def test_tools_list_gives_the_two_read_only_tools(self):
        reply = json.loads(self.rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, self.token)[1])
        tools = {tool["name"]: tool for tool in reply["result"]["tools"]}
        self.assertEqual(set(tools), {"list_runs", "get_run"})
        for tool in tools.values():
            self.assertEqual(tool["annotations"], {"readOnlyHint": True, "openWorldHint": False})
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertFalse(tool["inputSchema"]["additionalProperties"])
            self.assertTrue(tool["description"])
        self.assertEqual(tools["list_runs"]["inputSchema"]["properties"]["limit"]["maximum"], 50)
        self.assertEqual(tools["get_run"]["inputSchema"]["required"], ["run"])

    def test_ping_answers_empty(self):
        self.assertEqual(json.loads(self.rpc({"jsonrpc": "2.0", "id": "p", "method": "ping"}, self.token)[1]),
                         {"jsonrpc": "2.0", "id": "p", "result": {}})

    def test_tool_arguments_are_checked_against_the_schema(self):
        def code(name, arguments):
            status, text, _ = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                        "params": {"name": name, "arguments": arguments}}, self.token)
            return json.loads(text)["error"]["code"]
        self.assertEqual(code("list_runs", {"limit": 51}), -32602)
        self.assertEqual(code("list_runs", {"limit": 0}), -32602)
        self.assertEqual(code("list_runs", {"limit": True}), -32602)
        self.assertEqual(code("list_runs", {"status": "started"}), -32602)
        self.assertEqual(code("list_runs", {"everything": 1}), -32602)
        self.assertEqual(code("get_run", {}), -32602)
        self.assertEqual(code("get_run", {"run": 12}), -32602)


class McpToolsTest(McpWebTest):
    def setUp(self):
        super().setUp()
        self.uid = self.developer()
        self.token = self.my_token()

    def test_list_runs_is_newest_first_and_capped(self):
        ids = [self.make_run(self.uid, f"MAR-{n}") for n in range(1, 26)]
        runs = self.data(self.token, "list_runs")["runs"]
        self.assertEqual(len(runs), 20)  # the default
        self.assertEqual([r["id"] for r in runs], list(reversed(ids))[:20])
        self.assertEqual(len(self.data(self.token, "list_runs", {"limit": 50})["runs"]), 25)
        self.assertEqual(len(self.data(self.token, "list_runs", {"limit": 3})["runs"]), 3)
        self.assertEqual(set(runs[0]), {"id", "issue", "project", "status", "stage", "updated_at", "pull_requests", "message"})

    def test_list_runs_filters_by_status_in_the_recent_runs_vocabulary(self):
        self.make_run(self.uid, "MAR-1", status="done")
        failed = self.make_run(self.uid, "MAR-2", status="failed", message="tests failed")
        active = self.make_run(self.uid, "MAR-3", status="running", step="Claude change")
        self.assertEqual([r["id"] for r in self.data(self.token, "list_runs", {"status": "failed"})["runs"]], [failed])
        self.assertEqual([r["id"] for r in self.data(self.token, "list_runs", {"status": "active"})["runs"]], [active])
        running = self.data(self.token, "list_runs", {"status": "active"})["runs"][0]
        self.assertEqual((running["stage"], running["status"]), ("Changing", "running"))

    def test_get_run_by_issue_key_or_run_id_gives_status_stage_pr_and_message(self):
        self.runs.add("MAR-5", self.uid, self.market.id, "marketplace", repos="fe,services")
        run = self.runs.add("MAR-6", self.uid, self.market.id, "marketplace", repos="fe")
        self.runs.update(run, "done", "opened https://github.com/acme/fe/pull/12; opened https://github.com/acme/fe/pull/12")
        self.runs.set_model(run, "sonnet (high)")
        self.runs.set_record(run, 95.44, 0.2, 3, "log")
        by_key = self.data(self.token, "get_run", {"run": "MAR-6"})
        by_id = self.data(self.token, "get_run", {"run": str(run)})
        self.assertEqual(by_key, by_id)
        self.assertEqual(by_key["issue"], "MAR-6")
        self.assertEqual(by_key["status"], "done")
        self.assertEqual(by_key["pull_requests"], ["https://github.com/acme/fe/pull/12"])  # de-duplicated
        self.assertEqual(by_key["repos"], ["fe"])
        self.assertEqual(by_key["model"], "sonnet (high)")
        self.assertEqual(by_key["seconds"], 95.4)
        self.assertIsNotNone(by_key["updated_at"])
        self.assertEqual(self.data(self.token, "get_run", {"run": "MAR-5"})["repos"], ["fe", "services"])
        # Not a field of the run's own record: no note, plan, accounts or Jira data.
        self.assertFalse({"note", "plan", "accounts", "questions", "cost", "prs"} & set(by_key))

    def test_get_run_names_the_stage_of_a_running_run(self):
        self.make_run(self.uid, "MAR-7", status="running", step="Claude analysis")
        data = self.data(self.token, "get_run", {"run": "MAR-7"})
        self.assertEqual((data["status"], data["stage"], data["step"]), ("running", "Analysing", "Claude analysis"))
        self.assertIsNone(data["seconds"])

    def test_a_message_that_holds_a_secret_is_hidden_and_long_ones_are_cut(self):
        secret_run = self.make_run(self.uid, "MAR-8", status="failed", message=f"the key {SECRET} leaked")
        self.assertNotIn(SECRET, json.dumps(self.data(self.token, "get_run", {"run": "MAR-8"})))
        self.assertEqual(self.data(self.token, "get_run", {"run": str(secret_run)})["message"], "<hidden>")
        long_run = self.make_run(self.uid, "MAR-12", message="y" * 500)
        self.assertEqual(len(self.data(self.token, "get_run", {"run": "MAR-12"})["message"]), mcp.DETAIL_CHARS)
        listed = self.data(self.token, "list_runs")["runs"]
        self.assertEqual(listed[0]["id"], long_run)
        self.assertEqual(len(listed[0]["message"]), mcp.SUMMARY_CHARS)

    def test_a_reference_that_is_not_a_run_or_not_yours_is_an_error_result(self):
        self.make_run(self.uid, "MAR-11")
        for run in ("delete MAR-11", "mar-11", "NOPE-1", "99999", "acme/fe#abc"):
            reply = self.call(self.token, "get_run", {"run": run})
            self.assertTrue(reply["result"]["isError"], run)
            self.assertNotIn("error", reply)  # a result, not a protocol error

    def test_each_developer_sees_only_their_own_runs(self):
        sara = add_developer(self.users, SARA)
        sara_token = self.app.mcp.create(self.users.get(sara))
        mine = self.make_run(self.uid, "MAR-20", message="mine")
        theirs = self.make_run(sara, "MAR-21", message="sara's")
        self.assertEqual([r["id"] for r in self.data(self.token, "list_runs")["runs"]], [mine])
        self.assertEqual([r["id"] for r in self.data(sara_token, "list_runs")["runs"]], [theirs])
        for ref in ("MAR-21", str(theirs)):
            self.assertTrue(self.call(self.token, "get_run", {"run": ref})["result"]["isError"], ref)
        for ref in ("MAR-20", str(mine)):
            self.assertTrue(self.call(sara_token, "get_run", {"run": ref})["result"]["isError"], ref)
        self.assertNotIn("sara's", json.dumps(self.data(self.token, "list_runs")))

    def test_the_answer_of_a_tool_is_text_in_the_mcp_shape(self):
        self.make_run(self.uid, "MAR-30")
        reply = self.call(self.token, "list_runs")
        self.assertEqual(reply["result"]["content"][0]["type"], "text")
        self.assertFalse(reply["result"]["isError"])
        self.assertEqual(json.loads(reply["result"]["content"][0]["text"])["runs"][0]["issue"], "MAR-30")
