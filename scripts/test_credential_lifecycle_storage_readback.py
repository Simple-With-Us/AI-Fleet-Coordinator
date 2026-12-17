"""Offline persistence and readback fixtures. No provider, scheduler, or sender."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from credential_lifecycle_alert import Action, Health, Incident, Intent, Outcome, Phase
from credential_lifecycle_dispatch import dispatch
from credential_lifecycle_readback import Audience, Candidate, marker_for, verify_readback
from credential_lifecycle_store import SqliteStore


class LifecycleReadbackTests(unittest.TestCase):
    def setUp(self):
        self.intent = Intent(Action.RECONCILE_ALERT, "fixture-binding", "fixture-incident", 1)
        self.audience = Audience(11, 12, "fixture topic")
        self.marker = marker_for(self.intent)
        self.candidate = Candidate(21, self.audience, self.marker)

    def verify(self, candidates, **options):
        return verify_readback(
            self.intent, self.audience, candidates, **({"complete": True} | options)
        )

    def test_exact_unique_match_confirms_delivery(self):
        result = self.verify([self.candidate], expected_message_id=21)
        self.assertIs(result.outcome, Outcome.CONFIRMED)
        self.assertEqual(result.message_id, 21)
        self.assertEqual(result.intent, self.intent)

    def test_missing_duplicate_and_incomplete_reads_never_confirm(self):
        for candidates in ([], [self.candidate, self.candidate]):
            self.assertIs(self.verify(candidates).outcome, Outcome.UNCERTAIN)
        self.assertIs(self.verify([self.candidate], complete=False).outcome, Outcome.UNCERTAIN)

    def test_wrong_destination_sender_topic_marker_or_message_is_uncertain(self):
        for audience in (
            Audience(14, 12, "fixture topic"),
            Audience(11, 14, "fixture topic"),
            Audience(11, 12, "different topic"),
        ):
            candidate = replace(self.candidate, audience=audience)
            self.assertIs(self.verify([candidate]).outcome, Outcome.UNCERTAIN)
        self.assertIs(
            self.verify([replace(self.candidate, marker="wrong")]).outcome, Outcome.UNCERTAIN
        )
        self.assertIs(
            self.verify([self.candidate], expected_message_id=22).outcome, Outcome.UNCERTAIN
        )

    def test_marker_binds_attempt_incident_binding_and_phase(self):
        for other in (
            replace(self.intent, attempt=2),
            replace(self.intent, incident_id="other-incident"),
            replace(self.intent, binding="other-binding"),
            replace(self.intent, action=Action.RECONCILE_RECOVERY),
        ):
            self.assertNotEqual(marker_for(other), self.marker)
        self.assertEqual(marker_for(replace(self.intent, action=Action.SEND_ALERT)), self.marker)

    def test_send_requires_acknowledged_message_id_and_verified_readback(self):
        self.intent = replace(self.intent, action=Action.SEND_ALERT)
        self.assertIs(self.verify([self.candidate]).outcome, Outcome.UNCERTAIN)
        self.assertIs(
            self.verify([self.candidate], expected_message_id=21).outcome, Outcome.CONFIRMED
        )


class LifecycleStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path.home().resolve())
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def test_lock_and_binding_isolate_persisted_incident(self):
        store = SqliteStore(self.folder)
        first = Incident("binding-a", "incident-a", Phase.ALERT_PENDING, 1, 100)
        with self.assertRaises(RuntimeError):
            store.load(first.binding)
        with store.lock(first.binding):
            store.save(first)
            with self.assertRaises(RuntimeError):
                store.load("binding-b")
        reopened = SqliteStore(self.folder)
        with reopened.lock("binding-b"):
            self.assertIsNone(reopened.load("binding-b"))
        with reopened.lock(first.binding):
            self.assertEqual(reopened.load(first.binding), first)

    def test_restarted_dispatcher_reconciles_durable_pending_record(self):
        transport = Mock()
        transport.send.side_effect = TimeoutError
        pending = dispatch(
            "binding-a",
            Health.FAILED,
            100,
            SqliteStore(self.folder),
            transport,
            lambda: "incident-a",
        )
        self.assertIs(pending.phase, Phase.ALERT_PENDING)
        transport.reconcile.side_effect = lambda intent: verify_readback(
            intent,
            Audience(11, 12, "fixture"),
            [Candidate(21, Audience(11, 12, "fixture"), marker_for(intent))],
            complete=True,
        )
        confirmed = dispatch(
            "binding-a",
            Health.UNKNOWN,
            101,
            SqliteStore(self.folder),
            transport,
            lambda: "unexpected incident",
        )
        transport.send.assert_called_once()
        transport.reconcile.assert_called_once()
        self.assertIs(confirmed.phase, Phase.ALERTED)
        self.assertEqual(confirmed.alert_message_id, 21)

    def test_unprotected_directory_and_symlinked_database_are_refused(self):
        self.folder.chmod(0o755)
        with self.assertRaises(PermissionError), SqliteStore(self.folder).lock("a"):
            self.fail("unprotected state directory opened")
        self.folder.chmod(0o700)
        (self.folder / "dispatch.sqlite3").symlink_to(self.folder / "elsewhere")
        with self.assertRaises(OSError), SqliteStore(self.folder).lock("a"):
            self.fail("symlinked database opened")

    def test_unsafe_ancestor_and_sqlite_sidecar_are_refused(self):
        nested = self.folder / "nested"
        nested.mkdir(mode=0o700)
        self.folder.chmod(0o770)
        with self.assertRaises(PermissionError), SqliteStore(nested).lock("a"):
            self.fail("state below a writable ancestor opened")
        self.folder.chmod(0o700)
        alias = self.folder / "alias"
        alias.symlink_to(nested, target_is_directory=True)
        subdir = nested / "subdir"
        subdir.mkdir(mode=0o700)
        with self.assertRaises(PermissionError), SqliteStore(alias / "subdir").lock("a"):
            self.fail("state below a symlinked ancestor opened")
        (nested / "dispatch.sqlite3-journal").symlink_to(nested / "elsewhere")
        with self.assertRaises(PermissionError), SqliteStore(nested).lock("a"):
            self.fail("an unsafe SQLite sidecar was accepted")


if __name__ == "__main__":
    unittest.main()
