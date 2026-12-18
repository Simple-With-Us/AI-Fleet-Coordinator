"""Receipt persistence, process competition and hard interruption using synthetic bytes."""

import base64
import json
import multiprocessing
import os
import sqlite3
import stat
import tempfile
import unittest
from contextlib import closing, contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from scripts.muster_agent.muster_delivery import (
    DeliveryLedger, ReceiptState, ReceiptStoreError, VerifiedBinding,
)


_NOW = 1_000.0
_BINDING = VerifiedBinding("1" * 64, "2" * 32, "3" * 32, "4" * 64, 1_060)
_REQUEST = b"\x00\xfd synthetic sealed delivery bytes"
_RESULT = b"\x00\xfc synthetic signed and sealed result bytes"


def _authorize(_binding):
    return nullcontext(True)


def _revoked(_binding):
    return nullcontext(False)


def _blocked_executor(directory, effect_path, entered, release, outcome):
    ledger = DeliveryLedger(directory, clock=lambda: _NOW)

    def effect():
        # Inspect the real database from a separate connection before making the effect.
        with sqlite3.connect(Path(directory) / "delivery.sqlite3") as connection:
            state = connection.execute("SELECT state FROM receipts").fetchone()[0]
        if state != "accepted":
            raise RuntimeError("effect began before acceptance")
        with open(effect_path, "ab") as marker:
            marker.write(b"once\n")
            marker.flush()
            os.fsync(marker.fileno())
        entered.set()
        if not release.wait(20):
            raise RuntimeError("test release timed out")
        return _RESULT

    receipt = ledger.execute_once(_BINDING, _REQUEST, _authorize, effect)
    outcome.put(receipt.state.value)


class DeliveryLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        # Shared build volumes can pass setgid to newly created directories.
        self.directory.chmod(0o700)
        self.database = self.directory / "delivery.sqlite3"
        self.ledger = DeliveryLedger(self.directory, clock=lambda: _NOW)
        self.ledger.initialize()

    def _start_executor(self):
        context = multiprocessing.get_context("spawn")
        entered, release, outcome = context.Event(), context.Event(), context.Queue()
        effect_file = self.directory / "test-effect"
        process = context.Process(
            target=_blocked_executor, args=(self.directory, effect_file, entered, release, outcome),
        )
        process.start()

        def cleanup():
            if process.is_alive():
                process.kill()
            process.join(10)
            outcome.close()
            outcome.join_thread()
            process.close()

        self.addCleanup(cleanup)
        self.assertTrue(entered.wait(10), "executor never reached the durable effect")
        return process, release, outcome, effect_file

    def test_initialization_syncs_committed_database_before_directory(self):
        directory = self.directory / "new-store"
        directory.mkdir(mode=0o700)
        database = directory / "delivery.sqlite3"
        ledger = DeliveryLedger(directory, clock=lambda: _NOW)
        synced = []
        real_sync = os.fsync

        def verify_sync(fd):
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode):
                self.assertEqual((info.st_dev, info.st_ino), (database.stat().st_dev, database.stat().st_ino))
                # Another connection sees the initialized schema at the explicit file sync.
                with closing(sqlite3.connect(database)) as connection:
                    self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
                    self.assertEqual(connection.execute("SELECT COUNT(*) FROM receipts").fetchone()[0], 0)
                synced.append("database")
            else:
                self.assertTrue(stat.S_ISDIR(info.st_mode))
                self.assertEqual((info.st_dev, info.st_ino), (directory.stat().st_dev, directory.stat().st_ino))
                synced.append("directory")
            real_sync(fd)

        with patch("scripts.muster_agent.muster_delivery.os.fsync", side_effect=verify_sync):
            ledger.initialize()
        self.assertEqual(synced, ["database", "directory"])
        with ledger._database() as connection:
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "delete")
            self.assertEqual(connection.execute("PRAGMA synchronous").fetchone()[0], 3)

    def test_interrupted_schema_commit_leaves_unusable_file_and_never_replaces_it(self):
        directory = self.directory / "new-store"
        directory.mkdir(mode=0o700)
        database = directory / "delivery.sqlite3"
        ledger = DeliveryLedger(directory, clock=lambda: _NOW)
        real_connect = sqlite3.connect

        class FailCommit(sqlite3.Connection):
            def execute(self, sql, parameters=()):
                if sql == "COMMIT":
                    raise sqlite3.OperationalError("simulated interruption before commit")
                return super().execute(sql, parameters)

        def connect(*args, **kwargs):
            return real_connect(*args, **kwargs, factory=FailCommit)

        with patch("scripts.muster_agent.muster_delivery.sqlite3.connect", side_effect=connect):
            with self.assertRaisesRegex(ReceiptStoreError, "initialization failed"):
                ledger.initialize()

        inode = database.stat().st_ino
        with closing(sqlite3.connect(database)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 0)
            self.assertEqual(connection.execute("PRAGMA application_id").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0], 0)
        run = Mock(return_value=_RESULT)
        with self.assertRaisesRegex(ReceiptStoreError, "unknown receipt database format"):
            ledger.execute_once(_BINDING, _REQUEST, _authorize, run)
        with self.assertRaisesRegex(ReceiptStoreError, "already exists"):
            ledger.initialize()
        self.assertEqual(database.stat().st_ino, inode)
        run.assert_not_called()

    def test_competing_process_cannot_execute_or_reconcile_active_receipt(self):
        process, release, outcome, effect_file = self._start_executor()
        duplicate = Mock(return_value=b"unexpected second execution")
        self.assertEqual(self.ledger.execute_once(_BINDING, _REQUEST, _authorize, duplicate).state, ReceiptState.BUSY)
        self.assertEqual(self.ledger.lookup(_BINDING, _REQUEST, _authorize).state, ReceiptState.BUSY)
        self.assertEqual(
            self.ledger.record_reconciled_result(_BINDING, _REQUEST, _authorize, _RESULT).state, ReceiptState.BUSY,
        )
        release.set()
        process.join(10)
        self.assertEqual(process.exitcode, 0)
        self.assertEqual(outcome.get(timeout=2), ReceiptState.AVAILABLE.value)

        reopened = DeliveryLedger(self.directory, clock=lambda: _NOW)
        self.assertEqual(reopened.execute_once(_BINDING, _REQUEST, _authorize, duplicate).sealed_result, _RESULT)
        duplicate.assert_not_called()
        self.assertEqual(effect_file.read_bytes(), b"once\n")

    def test_kill_after_external_effect_quarantines_and_never_issues_effect_again(self):
        process, _, _, effect_file = self._start_executor()
        process.kill()
        process.join(10)
        self.assertLess(process.exitcode, 0)
        reopened = DeliveryLedger(self.directory, clock=lambda: _NOW)
        self.assertEqual(reopened.lookup(_BINDING, _REQUEST, _authorize).state, ReceiptState.QUARANTINED)
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(connection.execute("SELECT state FROM receipts").fetchone()[0], "quarantined")
        duplicate = Mock()
        self.assertEqual(
            reopened.execute_once(_BINDING, _REQUEST, _authorize, duplicate).state, ReceiptState.QUARANTINED,
        )
        self.assertEqual(effect_file.read_bytes(), b"once\n")
        duplicate.assert_not_called()

        # A caller with independent evidence can deliver a signed, sealed report without re-running.
        result = reopened.record_reconciled_result(_BINDING, _REQUEST, _authorize, _RESULT)
        self.assertEqual(result.sealed_result, _RESULT)
        self.assertEqual(
            DeliveryLedger(self.directory).lookup(_BINDING, _REQUEST, _authorize).sealed_result, _RESULT,
        )
        self.assertEqual(
            reopened.record_reconciled_result(_BINDING, _REQUEST, _authorize, b"different sealed bytes").state,
            ReceiptState.CONFLICT,
        )

    def test_changed_binding_or_ciphertext_never_runs_again_or_exposes_result(self):
        run = Mock(return_value=_RESULT)
        self.assertEqual(self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run).state, ReceiptState.AVAILABLE)
        changed = (
            (_BINDING, b"changed sealed bytes"),
            (replace(_BINDING, approval_digest="5" * 64), _REQUEST),
            (replace(_BINDING, approval_nonce="6" * 32), _REQUEST),
            (replace(_BINDING, expires_at=_BINDING.expires_at + 1), _REQUEST),
            (replace(_BINDING, issuer="7" * 64, request_nonce="8" * 32), _REQUEST),
        )
        for binding, request in changed:
            with self.subTest(binding=binding):
                actual = self.ledger.execute_once(binding, request, _authorize, run)
                self.assertEqual((actual.state, actual.sealed_result), (ReceiptState.CONFLICT, None))
        run.assert_called_once_with()

    def test_revoked_authorization_blocks_execution_and_result_delivery(self):
        run = Mock(return_value=_RESULT)
        self.assertEqual(self.ledger.execute_once(_BINDING, _REQUEST, _revoked, run).state, ReceiptState.REVOKED)
        run.assert_not_called()
        self.assertEqual(self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run).state, ReceiptState.AVAILABLE)
        for result in (
            self.ledger.execute_once(_BINDING, _REQUEST, _revoked, run),
            self.ledger.lookup(_BINDING, _REQUEST, _revoked),
            self.ledger.record_reconciled_result(_BINDING, _REQUEST, _revoked, _RESULT),
        ):
            self.assertEqual((result.state, result.sealed_result), (ReceiptState.REVOKED, None))
        run.assert_called_once_with()

    def test_expiry_blocks_first_effect_and_does_not_hide_existing_receipt(self):
        run = Mock(return_value=_RESULT)
        later = DeliveryLedger(self.directory, clock=lambda: _BINDING.expires_at + 0.001)
        self.assertEqual(later.execute_once(_BINDING, _REQUEST, _authorize, run).state, ReceiptState.EXPIRED)
        edge = DeliveryLedger(self.directory, clock=lambda: _BINDING.expires_at)
        self.assertEqual(edge.execute_once(_BINDING, _REQUEST, _authorize, run).state, ReceiptState.EXPIRED)
        run.assert_not_called()
        valid = replace(_BINDING, request_nonce="5" * 32, approval_nonce="6" * 32)
        self.assertEqual(edge.execute_once(valid, _REQUEST, _authorize, run).state, ReceiptState.AVAILABLE)
        self.assertEqual(later.execute_once(valid, _REQUEST, _authorize, run).sealed_result, _RESULT)
        run.assert_called_once_with()

    def test_execution_occurs_only_while_caller_holds_current_authorization_guard(self):
        entered = []

        @contextmanager
        def guard(binding):
            self.assertEqual(binding, _BINDING)
            entered.append("guard acquired")
            try:
                yield True
            finally:
                entered.append("guard released")

        def run():
            self.assertEqual(entered, ["guard acquired"])
            entered.append("effect")
            return _RESULT

        self.assertEqual(self.ledger.execute_once(_BINDING, _REQUEST, guard, run).state, ReceiptState.AVAILABLE)
        self.assertEqual(entered, ["guard acquired", "effect", "guard released"])

    def test_expiry_during_acceptance_prevents_effect_even_if_clock_subsequently_rewinds(self):
        run = Mock(return_value=_RESULT)
        clock = Mock(side_effect=[_NOW, _BINDING.expires_at + 1])
        deadline = DeliveryLedger(self.directory, clock=clock)
        self.assertEqual(deadline.execute_once(_BINDING, _REQUEST, _authorize, run).state, ReceiptState.EXPIRED)
        self.assertEqual(self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run).state, ReceiptState.EXPIRED)
        run.assert_not_called()

    def test_callback_failure_and_invalid_result_are_tombstoned_without_plaintext(self):
        private_detail = "synthetic private plan or credential text"
        exception = RuntimeError(private_detail)
        run = Mock(side_effect=exception)
        self.assertEqual(self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run).state, ReceiptState.QUARANTINED)
        self.assertEqual(self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run).state, ReceiptState.QUARANTINED)
        run.assert_called_once_with()
        second = replace(_BINDING, request_nonce="5" * 32, approval_nonce="6" * 32)
        self.assertEqual(
            self.ledger.execute_once(second, _REQUEST, _authorize, lambda: private_detail).state,
            ReceiptState.QUARANTINED,
        )
        self.assertNotIn(private_detail.encode(), self.database.read_bytes())
        self.assertNotIn(_REQUEST, self.database.read_bytes())

    def test_unavailable_or_unsafe_storage_does_not_get_created_and_cannot_execute(self):
        with self.assertRaises(ReceiptStoreError):
            self.ledger.initialize()
        unknown = self.directory / "unprovisioned"
        unknown.mkdir(mode=0o700)
        other = DeliveryLedger(unknown, clock=lambda: _NOW)
        run = Mock(return_value=_RESULT)
        with self.assertRaises(ReceiptStoreError):
            other.execute_once(_BINDING, _REQUEST, _authorize, run)
        self.assertEqual(list(unknown.iterdir()), [])
        (unknown / "delivery.sqlite3").symlink_to(self.database)
        with self.assertRaises(ReceiptStoreError):
            other.execute_once(_BINDING, _REQUEST, _authorize, run)
        self.database.chmod(0o644)
        with self.assertRaises(ReceiptStoreError):
            self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run)
        run.assert_not_called()

    def test_reconciliation_without_previous_acceptance_cannot_create_a_result(self):
        result = self.ledger.record_reconciled_result(_BINDING, _REQUEST, _authorize, _RESULT)
        self.assertEqual((result.state, result.sealed_result), (ReceiptState.MISSING, None))
        self.assertEqual(self.ledger.lookup(_BINDING, _REQUEST, _authorize).state, ReceiptState.MISSING)

    def test_default_result_maximum_fits_base64_acknowledgment_with_long_escaped_executor(self):
        ceiling = self.ledger.max_sealed_result_bytes
        self.assertEqual(ceiling, 3_144_192)
        sealed = bytes(ceiling)
        body = json.dumps({
            "device_id": "d-" + "a" * 24,
            "executor_id": "\U0001f600" * 128,
            "claim_token": "b" * 32,
            "result_blob": base64.b64encode(sealed).decode("ascii"),
        }).encode("utf-8")
        self.assertLessEqual(len(body), 4 * 1024 * 1024)
        self.assertEqual(self.ledger.execute_once(_BINDING, _REQUEST, _authorize, lambda: sealed).state,
                         ReceiptState.AVAILABLE)

    def test_smaller_wire_limit_refuses_oversized_results_without_second_effect(self):
        constrained = DeliveryLedger(self.directory, clock=lambda: _NOW, hub_max_body_bytes=4096)
        self.assertEqual(constrained.max_sealed_result_bytes, 1536)
        too_large = bytes(constrained.max_sealed_result_bytes + 1)
        run = Mock(return_value=too_large)
        self.assertEqual(constrained.execute_once(_BINDING, _REQUEST, _authorize, run).state,
                         ReceiptState.QUARANTINED)
        self.assertEqual(constrained.execute_once(_BINDING, _REQUEST, _authorize, run).state,
                         ReceiptState.QUARANTINED)
        run.assert_called_once_with()
        with self.assertRaises(ValueError):
            constrained.record_reconciled_result(_BINDING, _REQUEST, _authorize, too_large)
        result = constrained.record_reconciled_result(_BINDING, _REQUEST, _authorize, _RESULT)
        self.assertEqual(result.sealed_result, _RESULT)
        with self.assertRaises(ValueError):
            DeliveryLedger(self.directory, hub_max_body_bytes=1)

    def test_existing_larger_result_remains_immutable_and_recovers_with_compatible_hub_limit(self):
        larger = DeliveryLedger(self.directory, clock=lambda: _NOW, hub_max_body_bytes=8 * 1024 * 1024)
        stored = bytes(self.ledger.max_sealed_result_bytes + 1)
        run = Mock(return_value=stored)
        self.assertEqual(larger.execute_once(_BINDING, _REQUEST, _authorize, run).state, ReceiptState.AVAILABLE)
        blocked = self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run)
        self.assertEqual((blocked.state, blocked.sealed_result), (ReceiptState.RESULT_TOO_LARGE, None))
        self.assertEqual(self.ledger.lookup(_BINDING, _REQUEST, _authorize).state, ReceiptState.RESULT_TOO_LARGE)
        self.assertEqual(self.ledger.record_reconciled_result(_BINDING, _REQUEST, _authorize, _RESULT).state,
                         ReceiptState.CONFLICT)
        self.assertEqual(larger.lookup(_BINDING, _REQUEST, _authorize).sealed_result, stored)
        run.assert_called_once_with()
