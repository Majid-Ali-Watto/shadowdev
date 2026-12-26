"""Whose ShadowDev it is: a database from a team holds several people, and the page asks which one is here and what
becomes of the others. Also the IDs read from forms and URLs."""
import dataclasses
import unittest
from unittest import mock

from shadowdev.models.settings import Settings
from shadowdev.services import account_checks, accounts
from shadowdev.services.errors import UserError
from tests.helpers import HOME, OFFICE, add_developer, add_project, join
from tests.server_base import ME_HOME, WebTest


class PeopleTest(WebTest):
    def setUp(self):
        super().setUp()
        self.me_id, self.other = self.developer(), add_developer(self.users, ME_HOME, sites=(HOME,))
        self.side = add_project(self.projects, self.other, "side", ["SIDE"], site=HOME)
        join(self.users, self.other, self.side, ME_HOME)
        self.users.set_owner(0)  # as after the upgrade of a team's database

    def open(self):
        self.request("GET", f"/open?key={self.sessions.create_link()}")
        return self.request("GET", "/")[2]

    def decide(self, **others):
        return self.request("POST", "/people", {"csrf": self.csrf(), "me": self.me_id, **{f"other:{k[1:]}": v for k, v in others.items()}})

    def test_nothing_is_shown_or_decided_until_it_is_said(self):
        page = self.open()
        self.assertIn("Who are you?", page)
        self.assertIn(f"{ME_HOME}@x", page)
        self.assertNotIn("marketplace", page)
        for form in ({}, {f"_{self.other}": "burn"}):
            status, _, page = self.decide(**form)
            self.assertEqual(status, 400)
            self.assertIn("Say which one you are", page)
        self.pool.load.return_value = (1, 0)
        self.assertIn("Runs are in progress", self.decide(**{f"_{self.other}": "delete"})[2])
        self.assertEqual(len(self.users.all()), 2)

    def test_nothing_runs_for_anyone_until_it_is_said(self):
        sub = self.users.get(self.other).subscriptions[self.side.id]
        self.users.subscriptions.subscribe(self.other, dataclasses.replace(sub, settings=Settings(release_moves=True)))
        self.assertEqual([paused for paused, _ in self.users.timings().values()], [True, True])  # what every loop asks
        self.assertTrue(all(u.paused for u in self.users.all()))  # and webhooks, runs and messages
        self.assertEqual(self.users.subscriptions.releasing(), [])
        with mock.patch.object(account_checks, "forge") as forge:
            self.app.account_checks.check()
            forge.assert_not_called()
        self.open()
        self.decide(**{f"_{self.other}": "keep"})
        self.assertEqual({uid: paused for uid, (paused, _) in self.users.timings().items()}, {self.me_id: False, self.other: True})
        self.assertFalse(self.users.get(self.me_id).paused)

    def test_me_too_moves_everything(self):
        self.open()
        run_id = self.runs.add("SIDE-1", self.other, self.side.id, "side")
        self.assertEqual(self.decide(**{f"_{self.other}": "mine"})[1], "/?ok=people")
        me = self.users.get(self.me_id)
        self.assertEqual(self.users.ids(), [self.me_id])
        self.assertEqual(set(me.sites), {OFFICE.cloud_id, HOME.cloud_id})
        self.assertEqual({p.name for p in self.app.project_service.visible(me)}, {"marketplace", "side"})
        self.assertEqual(me.actor(self.side.id).github.login, ME_HOME)
        self.assertEqual(self.runs.get(self.me_id, run_id)["issue_key"], "SIDE-1")
        self.assertIn("This ShadowDev is yours", self.request("GET", "/?ok=people")[2])

    def test_someone_else_is_kept_paused_or_deleted(self):
        self.open()
        self.decide(**{f"_{self.other}": "keep"})
        self.assertTrue(self.users.get(self.other).paused)
        self.assertNotIn("SIDE", self.request("GET", "/")[2])  # theirs is not shown
        self.assertEqual(self.app.people.undecided(), [])
        self.users.set_owner(0)  # not said: asked again
        self.open()
        self.decide(**{f"_{self.other}": "delete"})
        self.assertEqual(self.users.ids(), [self.me_id])
        self.assertIsNone(self.projects.get(self.side.id))

    def test_the_other_one_can_be_me(self):
        self.open()
        self.request("POST", "/people", {"csrf": self.csrf(), "me": self.other, f"other:{self.me_id}": "delete"})
        self.assertEqual((self.users.ids(), self.users.owner()), ([self.other], self.other))
        self.assertIn("side", self.request("GET", "/")[2])  # signed in as the one chosen

    def test_only_people_who_are_there(self):
        with self.assertRaises(UserError):
            self.app.people.decide("99", {str(self.me_id): "delete", str(self.other): "delete"})
        self.users.set_owner(self.me_id)
        with self.assertRaises(UserError):  # decided already
            self.app.people.decide(str(self.me_id), {str(self.other): "delete"})


class IdsFromFormsTest(unittest.TestCase):
    def test_only_plain_short_digits_are_ids(self):
        self.assertEqual(accounts.form_id("12"), 12)
        for bad in ("", "12a", " 12", "-1", "١٢", "9" * 19, "1.5"):
            self.assertIsNone(accounts.form_id(bad), bad)


if __name__ == "__main__":
    unittest.main()
