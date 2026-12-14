import unittest
from unittest.mock import MagicMock

from git_relay.app_tokens import AppTokenError
from git_relay.server import PolicyDenied, Relay
from git_relay.workflow_verbs import SPECS, Refused, WorkflowVerbs

from .test_installation_metadata import Metadata

REPO = "Example-Org/Fixture-Repo"
SLUG = "swu-fixture"
ACTION = "wf_installation_repository_selection"


class Selection(unittest.TestCase):
    def test_provider_modes_are_not_guessed_or_returned_as_raw_content(self):
        for supplied, expected in (
            ("all", "all"),
            ("selected", "selected"),
            ("future", "unavailable"),
            (True, "unavailable"),
            (["selected"], "unavailable"),
            (None, "unavailable"),
        ):
            with self.subTest(supplied=supplied):
                m, calls = Metadata().fixture(
                    {
                        "repository_selection": supplied,
                        "repositories": [{"full_name": "Other/private"}],
                    }
                )
                row = m.installation_repository_selection(SLUG, REPO)["selection"]
                self.assertEqual(
                    row,
                    {
                        "app_slug": SLUG,
                        "installation_id": 34,
                        "account": {"id": 56, "login": "Example-Org"},
                        "mode": expected,
                        "repository_visibility": "not_enumerated",
                        "suspended": False,
                    },
                )
                self.assertEqual(calls, [("GET", "/app"), ("GET", f"/repos/{REPO}/installation")])
                self.assertFalse(m._tokens)

    def test_missing_and_suspended_are_distinct_from_selected_visibility(self):
        m, _ = Metadata().fixture()
        self.assertEqual(
            m.installation_repository_selection(SLUG, REPO)["selection"]["mode"], "unavailable"
        )
        m, _ = Metadata().fixture(
            {"repository_selection": "selected", "suspended_at": "2026-10-31T00:00:00Z"}
        )
        result = m.installation_repository_selection(SLUG, REPO)["selection"]
        self.assertEqual(result["mode"], "selected")
        self.assertTrue(result["suspended"])
        self.assertEqual(result["repository_visibility"], "not_enumerated")

    def test_wrong_installation_subject_refused(self):
        for patch in (
            {"app_id": 11},
            {"app_slug": "swu-other"},
            {"account": {"id": 56, "login": "Other"}},
        ):
            m, _ = Metadata().fixture({**patch, "repository_selection": "all"})
            with self.assertRaises(AppTokenError):
                m.installation_repository_selection(SLUG, REPO)

    def test_registration_and_closed_inputs(self):
        self.assertEqual(SPECS[ACTION], ({"metadata": "read"}, False))
        WorkflowVerbs.check_shape(ACTION, {"repo": REPO}, REPO)
        for key in (
            "seat",
            "app_slug",
            "installation_id",
            "token",
            "organization",
            "repository_ids",
        ):
            with self.assertRaises(Refused):
                WorkflowVerbs.check_shape(ACTION, {"repo": REPO, key: "other"}, REPO)

    def test_dispatch_own_scope_and_ceiling(self):
        relay = Relay.__new__(Relay)
        relay.policy = MagicMock()
        relay.app_minter = MagicMock()
        selection = relay.app_minter.installation_repository_selection
        for value in (("swu-other", {"metadata": "read"}), (SLUG, {})):
            relay.policy.app_identity.return_value = value
            with self.assertRaises(PolicyDenied):
                relay._dispatch_workflow(SLUG, ACTION, {"repo": REPO}, REPO)
        selection.assert_not_called()
        relay.policy.app_identity.return_value = (SLUG, {"metadata": "read"})
        relay._dispatch_workflow(SLUG, ACTION, {"repo": REPO}, REPO)
        selection.assert_called_once_with(SLUG, REPO)
        relay.app_minter.token_for.assert_not_called()
