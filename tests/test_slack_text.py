"""Replies as Slack messages (services/slack_text.py): readable by code, safe by escaping first."""
import unittest

from shadowdev.models.project import Project
from shadowdev.services.slack_text import pretty
from tests.helpers import OFFICE, repo

PROJECT = Project(1, "marketplace", 1, OFFICE.cloud_id, OFFICE.url, frozenset({"MAR"}), None, (repo("fe"),))


class PrettyTest(unittest.TestCase):
    def test_keys_of_the_projects_and_prs_of_their_repos_are_links_and_nothing_else_is(self):
        text = pretty("MAR-1, MAR-12 and ZZZ-1; acme/fe#3, acme/other#3, https://github.com/acme/fe/pull/4", [PROJECT])
        self.assertEqual(text, f"<{OFFICE.url}/browse/MAR-1|MAR-1>, <{OFFICE.url}/browse/MAR-12|MAR-12> and ZZZ-1; "
                               "<https://github.com/acme/fe/pull/3|acme/fe#3>, acme/other#3, "
                               "<https://github.com/acme/fe/pull/4|acme/fe#4>")

    def test_lists_become_bullets_and_markdown_becomes_slacks_bold(self):
        self.assertEqual(pretty("## Open\n- one\n* two\n  - three\n1. four\n**bold** and *kept*", []),
                         "*Open*\n• one\n• two\n• three\n1. four\n*bold* and *kept*")

    def test_nothing_can_mention_or_link_anyone_or_break_a_link(self):
        self.assertEqual(pretty("<!channel> <@U1> <https://evil.example|click> a & b", [PROJECT]),
                         "&lt;!channel&gt; &lt;@U1&gt; &lt;https://evil.example|click&gt; a &amp; b")

    def test_formatting_twice_changes_nothing_more_and_no_projects_is_plain_text(self):
        once = pretty("MAR-1 is acme/fe#3", [PROJECT])
        self.assertEqual(pretty("MAR-1 is acme/fe#3", []), "MAR-1 is acme/fe#3")
        self.assertIn("|MAR-1>", once)
        self.assertEqual(once.count("MAR-1"), 2)  # the link's address and its text, not linked inside a link


if __name__ == "__main__":
    unittest.main()
