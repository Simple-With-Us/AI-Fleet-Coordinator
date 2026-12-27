"""AFC-971 / AFC-976 / AFC-1078:  the origin resolve carries the generation, a closed origin chat
takes the mention fallback under its own reason, a registry error is a visible hold (it is
transient), and a Side-Chats post is recorded as `posted`, never `delivered` (only a router receipt
is a delivery)."""

import tempfile
import unittest
from unittest import mock

from review_alerts import operator_origin_bridge, operator_pr_origin, service
from review_alerts.operator_pr_origin import Held
from review_alerts.tests import test_review_alerts as fixtures


class Store:
    """A protected creation store holding one confirmed creation row."""

    def __init__(self, row):
        self.row = row

    def lookup(self, repo, number):
        return dict(self.row)


def creation(**over):
    row = dict(
        fixtures.claimed_owner(),
        source="open_pr",
        corr="fixture-create",
        origin_letter_claim="PP",
        origin_generation_claim=2,
    )
    row.update(over)
    return row


def binder(answer):
    registry = mock.Mock(return_value=answer)
    return registry, operator_origin_bridge.RegistryOriginBinder(
        Store(creation()), registry, {"claude": "CLAUDE"}, {"CLAUDE": "claude"}
    )


class ResolveCarriesTheGeneration(unittest.TestCase):
    def test_the_generation_of_the_creation_row_reaches_the_resolve(self):
        registry, bind = binder({"found": False, "label": "PP"})
        with self.assertRaises(Held):
            bind.bind(fixtures.REPO, 7)
        op, payload = registry.call_args_list[0].args
        self.assertEqual(op, "resolve")
        self.assertEqual(payload, {"platform": "claude", "letter": "PP", "generation": 2})

    def test_a_row_with_no_valid_generation_never_resolves(self):
        registry = mock.Mock(return_value={"found": False})
        bind = operator_origin_bridge.RegistryOriginBinder(
            Store(creation(origin_generation_claim="2")),
            registry,
            {"claude": "CLAUDE"},
            {"CLAUDE": "claude"},
        )
        with self.assertRaises(Held) as caught:
            bind.bind(fixtures.REPO, 7)
        self.assertEqual(str(caught.exception), "no-native-origin")
        registry.assert_not_called()


class ResolveOutcomes(unittest.TestCase):
    def reason(self, answer):
        _registry, bind = binder(answer)
        with self.assertRaises(Held) as caught:
            bind.bind(fixtures.REPO, 7)
        return str(caught.exception)

    def test_not_found_is_a_closed_origin(self):
        self.assertEqual(self.reason({"found": False, "label": "PP"}), "origin-closed")

    def test_ambiguous_is_not_a_closed_origin(self):
        self.assertEqual(
            self.reason({"found": False, "label": "PP", "ambiguous": True}),
            "origin-not-uniquely-live",
        )

    def test_a_registry_error_stays_resolve_unavailable(self):
        self.assertEqual(self.reason({"error": "down", "code": "x"}), "resolve-unavailable")
        self.assertEqual(self.reason(None), "resolve-unavailable")

    def test_a_closed_origin_is_a_fallback_and_a_registry_error_is_not(self):
        self.assertIn("origin-closed", operator_pr_origin.HOLD_REASONS)
        # A closed chat's alert is posted, not held where nobody looks (AFC-1078), and its title is
        # never tried:  the chat keeps its letter, so no other chat gets its alert.
        self.assertIn("origin-closed", service.MENTION_FALLBACK_HOLDS)
        self.assertNotIn("origin-closed", service.TITLE_ELIGIBLE_HOLDS)
        self.assertNotIn("resolve-unavailable", service.MENTION_FALLBACK_HOLDS)
        self.assertEqual(operator_pr_origin.hold_label(Held("origin-closed")), "Held:origin-closed")


class FallbackRecordsPostedNotDelivered(unittest.TestCase):
    def svc(self, directory, poster, binder_error):
        svc = fixtures.ServiceCycleTests._service(
            self,
            directory,
            [fixtures.claimed_owner()],
            fixtures.FakeRead(reviews=[fixtures.kody_review(50)]),
            fixtures.FakeRouter(),
        )
        svc.message_poster = poster
        svc.origin_binder = mock.Mock(side_effect=Held(binder_error))
        return svc

    def test_a_closed_origin_is_posted_under_its_own_reason(self):
        poster = mock.Mock(return_value=953)
        with tempfile.TemporaryDirectory() as directory:
            svc = self.svc(directory, poster, "origin-closed")
            counts = svc.cycle()
            self.assertEqual(
                (counts["held"], counts["mention_fallback"], counts["posted"]), (0, 1, 1)
            )
            self.assertEqual(counts["fallback_reasons"], {"origin-closed": 1})
            self.assertEqual(svc.binding_holds, {})
            poster.assert_called_once()

    def test_a_mention_fallback_is_recorded_as_posted(self):
        poster = mock.Mock(return_value=950)
        with tempfile.TemporaryDirectory() as directory:
            svc = self.svc(directory, poster, "platform-not-configured")
            counts = svc.cycle()
            self.assertEqual(counts["mention_fallback"], 1)
            self.assertEqual(svc.binding_holds, {})
            poster.assert_called_once()
            self.assertEqual(svc.router.submitted, [])
            self.assertEqual(counts["delivered"], 0)
            self.assertEqual(counts["posted"], 1)
            statuses = svc.store.counts()
            self.assertEqual(statuses.get("delivered", 0), 0)
            self.assertEqual(statuses.get("posted"), 1)
            self.assertEqual(svc.store.pending(), [])
            # A reload folds the same terminal row back (the ledger is the record).
            from review_alerts import events

            reloaded = events.EventStore(svc.store._path)
            self.assertEqual(reloaded.counts().get("posted"), 1)
            self.assertEqual(reloaded.pending(), [])
            # The same event never posts twice.
            svc.cycle()
            poster.assert_called_once()

    def test_a_registry_error_holds_without_a_post(self):
        poster = mock.Mock(return_value=951)
        with tempfile.TemporaryDirectory() as directory:
            svc = self.svc(directory, poster, "resolve-unavailable")
            counts = svc.cycle()
            self.assertEqual(counts["held"], 1)
            self.assertEqual(counts["mention_fallback"], 0)
            self.assertEqual(svc.binding_holds[fixtures.REPO + "#7"], "Held:resolve-unavailable")
            poster.assert_not_called()

    def test_a_router_receipt_is_still_the_only_delivered(self):
        """A bound origin's alert is `delivered` only when the router's receipt says so."""
        with tempfile.TemporaryDirectory() as directory:
            svc = fixtures.ServiceCycleTests._service(
                self,
                directory,
                [fixtures.claimed_owner()],
                fixtures.FakeRead(reviews=[fixtures.kody_review(50)]),
                fixtures.FakeRouter(),
            )
            svc.message_poster = mock.Mock(return_value=952)
            counts = svc.cycle()
            self.assertEqual(counts["posted"], 0)
            self.assertEqual(counts["submitted"], 1)
            self.assertEqual(len(svc.router.submitted), 1)
            # Nothing is `delivered` until the router's receipt says so.
            self.assertEqual(svc.store.counts().get("delivered", 0), 0)
            self.assertEqual(svc.store.counts().get("posted", 0), 0)


if __name__ == "__main__":
    unittest.main()
