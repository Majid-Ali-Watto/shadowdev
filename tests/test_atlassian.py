"""Atlassian's side of a Jira account: its site, its cloud ID, and which address its API token goes to. Also clients/rest.py."""
import base64
import unittest
from unittest import mock

from shadowdev.clients import atlassian, trackers
from shadowdev.clients.atlassian import JiraAccessLost
from shadowdev.clients.refusals import REFUSALS
from shadowdev.clients.rest import HTTPError

SITE = "https://acme.atlassian.net"


class SiteTest(unittest.TestCase):
    def test_a_site_as_typed(self):
        for typed in ("acme.atlassian.net", " https://ACME.atlassian.net/ ", f"{SITE}/browse/MAR-1", "acme"):
            self.assertEqual(atlassian.site_url(typed), SITE, typed)

    def test_a_token_goes_to_no_other_host(self):
        for typed in ("", "http://acme.atlassian.net.evil.com", "https://evil.com", "https://evil.com/acme.atlassian.net", "atlassian.net",
                      "https://acme.atlassian.net@evil.com", "https://acme.atlassian.net:8443@evil.com", "a.b.atlassian.net", "https://127.0.0.1"):
            self.assertFalse(atlassian.site_url(typed), typed)

    def test_its_cloud_id(self):
        with mock.patch.object(atlassian, "request_json", return_value={"cloudId": "c1"}) as asked:
            self.assertEqual(atlassian.cloud_id(SITE), "c1")
        self.assertEqual(asked.call_args.args[1], f"{SITE}/_edge/tenant_info")
        self.assertNotIn("Authorization", asked.call_args.args[2])


class ClientTest(unittest.TestCase):
    def asked(self, scoped: bool):
        with mock.patch("shadowdev.clients.jira.request_json") as request:
            atlassian.jira(SITE, "c1", "me@acme.com:tok", scoped).myself()
        return request.call_args.args[1], request.call_args.args[2]["Authorization"]

    def test_a_token_is_sent_to_the_site_and_one_with_scopes_to_the_api_address(self):
        basic = "Basic " + base64.b64encode(b"me@acme.com:tok").decode()
        self.assertEqual(self.asked(False), (f"{SITE}/rest/api/2/myself", basic))
        self.assertEqual(self.asked(True), ("https://api.atlassian.com/ex/jira/c1/rest/api/2/myself", basic))

    def test_a_refused_token_is_not_sent_again_after_three_refusals(self):
        REFUSALS.configure(lambda credential: (3, 3600), lambda credential: None)
        users = mock.Mock()
        users.jira_access.return_value = (SITE, "me@acme.com:tok", False)
        with mock.patch("shadowdev.clients.jira.request_json", side_effect=HTTPError("no", 401)) as request:
            for _ in range(4):
                with self.assertRaises(HTTPError):
                    trackers.jira_client(users, 3, "c1").myself()
            self.assertEqual(request.call_count, 3)
        self.assertTrue(REFUSALS.blocked("jira:3"))

    def test_an_account_from_the_old_sign_in_has_no_token(self):
        users = mock.Mock()
        users.jira_access.return_value = (SITE, "", False)
        with self.assertRaises(JiraAccessLost):
            trackers.jira_client(users, 4, "c1")


class RestTest(unittest.TestCase):
    def call(self, method, outcomes):
        """`outcomes`: per attempt, an HTTP status to fail with, an exception, or a JSON body."""
        import io
        import urllib.error

        from shadowdev.clients import rest
        outcomes = list(outcomes)

        def urlopen(request, timeout):
            outcome = outcomes.pop(0)
            if isinstance(outcome, int):
                raise urllib.error.HTTPError(request.full_url, outcome, "x", {"Retry-After": "1"}, io.BytesIO(b"no"))
            if isinstance(outcome, Exception):
                raise outcome
            response = mock.MagicMock()
            response.__enter__.return_value.read.return_value = outcome
            return response

        with mock.patch.object(rest._direct, "open", urlopen), mock.patch.object(rest.time, "sleep") as sleep:
            try:
                return rest.request_json(method, "https://x.test/a?b=1", {}), sleep.call_count, outcomes
            except rest.HTTPError as e:
                return e, sleep.call_count, outcomes

    def test_rate_limits_and_failed_reads_are_tried_again_but_writes_are_not_repeated(self):
        self.assertEqual(self.call("POST", [429, b'{"ok": 1}']), ({"ok": 1}, 1, []))  # refused, so safe to repeat
        self.assertEqual(self.call("GET", [502, OSError("reset"), b'[]']), ([], 2, []))
        error, sleeps, left = self.call("POST", [502, b'{}'])  # it may have been carried out
        self.assertEqual((error.status, sleeps, left), (502, 0, [b'{}']))
        error, sleeps, left = self.call("GET", [404, b'{}'])
        self.assertEqual((error.status, sleeps), (404, 0))
        error, sleeps, left = self.call("GET", [TimeoutError("timed out")] * 3)  # unreachable: status 0
        self.assertEqual((error.status, sleeps, left), (0, 2, []))
        self.assertIn("could not be reached", str(error))


class PathsTest(unittest.TestCase):
    """IDs that go into a URL path are checked first: a value with a slash or a dot never reaches the URL."""

    def test_a_site_id_must_look_like_one(self):
        self.assertEqual(atlassian.jira_api_base("1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d"),
                         "https://api.atlassian.com/ex/jira/1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d")
        for bad in ("", "../admin", "a/b", "x?y=1", "a b", "é", "a" * 65):
            with self.assertRaises(ValueError, msg=bad):
                atlassian.jira_api_base(bad)

    def test_an_attachment_id_must_be_digits(self):
        from shadowdev.clients.jira import Jira
        jira = Jira("https://api.atlassian.com/ex/jira/c1", "Basic x")
        for bad in ("", "1/../2", "12?x=1", "١٢", "1" * 21):
            with self.assertRaises(ValueError, msg=bad):
                jira.attachment(bad, 100)


if __name__ == "__main__":
    unittest.main()
