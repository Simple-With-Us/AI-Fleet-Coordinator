"""Receipt persistence, process competition and hard interruption using synthetic bytes."""

import base64
import hashlib
import json
import multiprocessing
import os
import sqlite3
import stat
import tempfile
import time
import unittest
from contextlib import closing, contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from .. import muster_delivery
from ..muster_delivery import (
    DeliveryLedger,
    ExecutionOutcome,
    ExecutionResult,
    ReceiptState,
    ReceiptStoreError,
    ResultValidationError,
    VerifiedBinding,
)

_NOW = 1_000.0
_BINDING = VerifiedBinding("1" * 64, "2" * 32, "3" * 32, "4" * 64, 1_060)
_REQUEST = b"\x00\xfd synthetic sealed delivery bytes"
_RESULT = b"\x00\xfc synthetic signed and sealed result bytes"
_SUCCESS = ExecutionResult(ExecutionOutcome.OK, _RESULT)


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
        return _SUCCESS

    receipt = ledger.execute_once(_BINDING, _REQUEST, _authorize, effect)
    outcome.put(receipt.state.value)


def _blocked_initializer(directory, linked, entered):
    real_link = os.link

    def interrupt(*args, **kwargs):
        if linked:
            real_link(*args, **kwargs)
        entered.set()
        # A parent process kills this initializer while publication is interrupted.
        time.sleep(20)
        raise RuntimeError("test did not interrupt initialization")

    with patch.object(muster_delivery.os, "link", side_effect=interrupt):
        DeliveryLedger(directory).initialize()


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
            target=_blocked_executor,
            args=(self.directory, effect_file, entered, release, outcome),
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

    def _kill_initializer(self, directory, linked):
        context = multiprocessing.get_context("spawn")
        entered = context.Event()
        process = context.Process(target=_blocked_initializer, args=(directory, linked, entered))
        process.start()
        try:
            self.assertTrue(entered.wait(10), "initializer never reached publication")
            self.assertEqual((directory / "delivery.sqlite3").exists(), linked)
            self.assertEqual(len(list(directory.glob(".delivery-init-*.sqlite3"))), 1)
            self.assertEqual(
                DeliveryLedger(directory).lookup(_BINDING, _REQUEST, _authorize).state,
                ReceiptState.BUSY,
            )
        finally:
            if process.is_alive():
                process.kill()
            process.join(10)
        self.assertLess(process.exitcode, 0)
        process.close()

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
                self.assertFalse(database.exists())
                staged = next(directory.glob(".delivery-init-*.sqlite3"))
                self.assertTrue(os.path.samestat(info, staged.stat()))
                # Another connection sees the initialized schema at the explicit file sync.
                with closing(sqlite3.connect(staged)) as connection:
                    self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 2)
                    self.assertEqual(
                        connection.execute("SELECT COUNT(*) FROM receipts").fetchone()[0], 0
                    )
                synced.append("database")
            else:
                self.assertTrue(stat.S_ISDIR(info.st_mode))
                self.assertEqual(
                    (info.st_dev, info.st_ino), (directory.stat().st_dev, directory.stat().st_ino)
                )
                self.assertEqual(list(directory.iterdir()), [database])
                synced.append("directory")
            real_sync(fd)

        with patch.object(muster_delivery.os, "fsync", side_effect=verify_sync):
            ledger.initialize()
        self.assertEqual(synced, ["database", "directory"])
        with ledger._database() as connection:
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "delete")
            self.assertEqual(connection.execute("PRAGMA synchronous").fetchone()[0], 3)

    def test_failed_schema_commit_leaves_no_visible_or_staged_database(self):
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

        with (
            patch.object(muster_delivery.sqlite3, "connect", side_effect=connect),
            self.assertRaisesRegex(ReceiptStoreError, "initialization failed"),
        ):
            ledger.initialize()

        self.assertEqual(list(directory.iterdir()), [])
        run = Mock(return_value=_SUCCESS)
        with self.assertRaisesRegex(ReceiptStoreError, "receipt database is unavailable"):
            ledger.execute_once(_BINDING, _REQUEST, _authorize, run)
        ledger.initialize()
        inode = database.stat().st_ino
        with self.assertRaisesRegex(ReceiptStoreError, "already exists"):
            ledger.initialize()
        self.assertEqual(database.stat().st_ino, inode)
        run.assert_not_called()

    def test_sigkill_before_database_publication_leaves_no_authorizing_store(self):
        directory = self.directory / "new-store"
        directory.mkdir(mode=0o700)
        self._kill_initializer(directory, linked=False)
        ledger = DeliveryLedger(directory)
        with self.assertRaises(ReceiptStoreError):
            ledger.lookup(_BINDING, _REQUEST, _authorize)
        self.assertEqual(list(directory.iterdir()), [])
        ledger.initialize()
        self.assertEqual(ledger.lookup(_BINDING, _REQUEST, _authorize).state, ReceiptState.MISSING)

    def test_sigkill_after_publication_keeps_original_inode_and_clears_staging_link(self):
        directory = self.directory / "new-store"
        directory.mkdir(mode=0o700)
        self._kill_initializer(directory, linked=True)
        database = directory / "delivery.sqlite3"
        inode = database.stat().st_ino
        self.assertEqual(database.stat().st_nlink, 2)
        ledger = DeliveryLedger(directory)
        self.assertEqual(ledger.lookup(_BINDING, _REQUEST, _authorize).state, ReceiptState.MISSING)
        self.assertEqual((database.stat().st_ino, database.stat().st_nlink), (inode, 1))
        self.assertEqual(list(directory.iterdir()), [database])

    def test_publication_never_clobbers_a_name_created_after_the_existence_check(self):
        directory = self.directory / "new-store"
        directory.mkdir(mode=0o700)
        database = directory / "delivery.sqlite3"
        real_link = os.link

        def publish(*args, **kwargs):
            database.write_bytes(b"competing file")
            return real_link(*args, **kwargs)

        with (
            patch.object(muster_delivery.os, "link", side_effect=publish),
            self.assertRaisesRegex(ReceiptStoreError, "already exists"),
        ):
            DeliveryLedger(directory).initialize()
        self.assertEqual(list(directory.iterdir()), [database])
        self.assertEqual(database.read_bytes(), b"competing file")

    def test_competing_process_cannot_execute_or_reconcile_active_receipt(self):
        process, release, outcome, effect_file = self._start_executor()
        duplicate = Mock(return_value=b"unexpected second execution")
        self.assertEqual(
            self.ledger.execute_once(_BINDING, _REQUEST, _authorize, duplicate).state,
            ReceiptState.BUSY,
        )
        self.assertEqual(
            self.ledger.lookup(_BINDING, _REQUEST, _authorize).state, ReceiptState.BUSY
        )
        self.assertEqual(
            self.ledger.record_reconciled_result(_BINDING, _REQUEST, _authorize, _SUCCESS).state,
            ReceiptState.BUSY,
        )
        release.set()
        process.join(10)
        self.assertEqual(process.exitcode, 0)
        self.assertEqual(outcome.get(timeout=2), ReceiptState.AVAILABLE.value)

        reopened = DeliveryLedger(self.directory, clock=lambda: _NOW)
        self.assertEqual(
            reopened.execute_once(_BINDING, _REQUEST, _authorize, duplicate).sealed_result, _RESULT
        )
        duplicate.assert_not_called()
        self.assertEqual(effect_file.read_bytes(), b"once\n")

    def test_kill_after_external_effect_quarantines_and_never_issues_effect_again(self):
        no_effect = ExecutionResult(ExecutionOutcome.RETRYABLE)
        self.assertEqual(
            self.ledger.execute_once(_BINDING, _REQUEST, _authorize, lambda: no_effect).state,
            ReceiptState.RETRYABLE,
        )
        process, _, _, effect_file = self._start_executor()
        process.kill()
        process.join(10)
        self.assertLess(process.exitcode, 0)
        reopened = DeliveryLedger(self.directory, clock=lambda: _NOW)
        self.assertEqual(
            reopened.lookup(_BINDING, _REQUEST, _authorize).state, ReceiptState.QUARANTINED
        )
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(
                connection.execute("SELECT state FROM receipts").fetchone()[0], "quarantined"
            )
        duplicate = Mock()
        self.assertEqual(
            reopened.execute_once(_BINDING, _REQUEST, _authorize, duplicate).state,
            ReceiptState.QUARANTINED,
        )
        self.assertEqual(effect_file.read_bytes(), b"once\n")
        duplicate.assert_not_called()

        # A caller with independent evidence can deliver a signed, sealed report without re-running.
        result = reopened.record_reconciled_result(_BINDING, _REQUEST, _authorize, _SUCCESS)
        self.assertEqual(result.sealed_result, _RESULT)
        self.assertEqual(
            DeliveryLedger(self.directory).lookup(_BINDING, _REQUEST, _authorize).sealed_result,
            _RESULT,
        )
        self.assertEqual(
            reopened.record_reconciled_result(
                _BINDING,
                _REQUEST,
                _authorize,
                ExecutionResult(ExecutionOutcome.OK, b"different sealed bytes"),
            ).state,
            ReceiptState.CONFLICT,
        )

    def test_changed_binding_or_ciphertext_never_runs_again_or_exposes_result(self):
        run = Mock(return_value=_SUCCESS)
        self.assertEqual(
            self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run).state,
            ReceiptState.AVAILABLE,
        )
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
                self.assertEqual(
                    (actual.state, actual.sealed_result), (ReceiptState.CONFLICT, None)
                )
        run.assert_called_once_with()

    def test_revoked_authorization_blocks_execution_and_result_delivery(self):
        run = Mock(return_value=_SUCCESS)
        self.assertEqual(
            self.ledger.execute_once(_BINDING, _REQUEST, _revoked, run).state, ReceiptState.REVOKED
        )
        run.assert_not_called()
        self.assertEqual(
            self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run).state,
            ReceiptState.AVAILABLE,
        )
        for result in (
            self.ledger.execute_once(_BINDING, _REQUEST, _revoked, run),
            self.ledger.lookup(_BINDING, _REQUEST, _revoked),
            self.ledger.record_reconciled_result(_BINDING, _REQUEST, _revoked, _SUCCESS),
        ):
            self.assertEqual((result.state, result.sealed_result), (ReceiptState.REVOKED, None))
        run.assert_called_once_with()

    def test_expiry_blocks_first_effect_and_does_not_hide_existing_receipt(self):
        run = Mock(return_value=_SUCCESS)
        edge = DeliveryLedger(self.directory, clock=lambda: _BINDING.expires_at)
        self.assertEqual(edge.lookup(_BINDING, _REQUEST, _authorize).state, ReceiptState.MISSING)
        self.assertEqual(
            edge.execute_once(_BINDING, _REQUEST, _authorize, run).state, ReceiptState.EXPIRED
        )
        self.assertEqual(
            self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run).state,
            ReceiptState.EXPIRED,
        )
        run.assert_not_called()
        valid = replace(_BINDING, request_nonce="5" * 32, approval_nonce="6" * 32)
        before = DeliveryLedger(self.directory, clock=lambda: _BINDING.expires_at - 0.001)
        self.assertEqual(
            before.execute_once(valid, _REQUEST, _authorize, run).state, ReceiptState.AVAILABLE
        )
        later = DeliveryLedger(self.directory, clock=lambda: _BINDING.expires_at + 0.001)
        self.assertEqual(
            later.execute_once(valid, _REQUEST, _authorize, run).sealed_result, _RESULT
        )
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
            return _SUCCESS

        self.assertEqual(
            self.ledger.execute_once(_BINDING, _REQUEST, guard, run).state, ReceiptState.AVAILABLE
        )
        self.assertEqual(entered, ["guard acquired", "effect", "guard released"])

    def test_expiry_during_acceptance_prevents_effect_even_if_clock_subsequently_rewinds(self):
        run = Mock(return_value=_SUCCESS)
        clock = Mock(side_effect=[_NOW, _BINDING.expires_at])
        deadline = DeliveryLedger(self.directory, clock=clock)
        self.assertEqual(
            deadline.execute_once(_BINDING, _REQUEST, _authorize, run).state, ReceiptState.EXPIRED
        )
        self.assertEqual(
            self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run).state,
            ReceiptState.EXPIRED,
        )
        run.assert_not_called()

    def test_clock_fault_after_initial_acceptance_can_retry_with_fresh_authorization(self):
        run = Mock(return_value=_SUCCESS)
        clock = Mock(side_effect=[_NOW, float("nan")])
        unsafe = DeliveryLedger(self.directory, clock=clock)
        first = unsafe.execute_once(_BINDING, _REQUEST, _authorize, run)
        self.assertEqual(
            (first.state, first.outcome), (ReceiptState.CLOCK_UNSAFE, ExecutionOutcome.RETRYABLE)
        )

        reopened = DeliveryLedger(self.directory, clock=lambda: _NOW)
        self.assertEqual(
            reopened.lookup(_BINDING, _REQUEST, _authorize).state, ReceiptState.RETRYABLE
        )
        self.assertEqual(
            reopened.execute_once(_BINDING, _REQUEST, _revoked, run).state, ReceiptState.REVOKED
        )
        run.assert_not_called()
        self.assertEqual(
            reopened.execute_once(_BINDING, _REQUEST, _authorize, run).sealed_result, _RESULT
        )
        run.assert_called_once_with()

    def test_clock_fault_without_admission_has_no_outcome_and_revocation_checks_first(self):
        run = Mock(return_value=_SUCCESS)
        clock = Mock(return_value=float("nan"))
        unsafe = DeliveryLedger(self.directory, clock=clock)
        denied = unsafe.execute_once(_BINDING, _REQUEST, _revoked, run)
        self.assertEqual((denied.state, denied.outcome), (ReceiptState.REVOKED, None))
        clock.assert_not_called()

        blocked = unsafe.execute_once(_BINDING, _REQUEST, _authorize, run)
        self.assertEqual((blocked.state, blocked.outcome), (ReceiptState.CLOCK_UNSAFE, None))
        self.assertEqual(unsafe.lookup(_BINDING, _REQUEST, _authorize).state, ReceiptState.MISSING)
        run.assert_not_called()

    def test_clock_fault_before_readmission_preserves_the_existing_retryable_outcome(self):
        no_effect = ExecutionResult(ExecutionOutcome.RETRYABLE)
        first = self.ledger.execute_once(_BINDING, _REQUEST, _authorize, lambda: no_effect)
        self.assertEqual(first.outcome, ExecutionOutcome.RETRYABLE)

        run = Mock(return_value=_SUCCESS)
        clock = Mock(return_value=float("nan"))
        unsafe = DeliveryLedger(self.directory, clock=clock)
        blocked = unsafe.execute_once(_BINDING, _REQUEST, _authorize, run)
        self.assertEqual(
            (blocked.state, blocked.outcome),
            (ReceiptState.CLOCK_UNSAFE, ExecutionOutcome.RETRYABLE),
        )
        clock.assert_called_once_with()
        self.assertEqual(unsafe.lookup(_BINDING, _REQUEST, _authorize), first)
        run.assert_not_called()

    def test_unsafe_clock_does_not_replace_an_unknown_outcome_with_retryability(self):
        run = Mock(return_value=ExecutionResult(ExecutionOutcome.UNKNOWN))
        unknown = self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run)
        self.assertEqual(
            (unknown.state, unknown.outcome), (ReceiptState.QUARANTINED, ExecutionOutcome.UNKNOWN)
        )

        clock = Mock(return_value=float("nan"))
        unsafe = DeliveryLedger(self.directory, clock=clock)
        self.assertEqual(unsafe.execute_once(_BINDING, _REQUEST, _authorize, run), unknown)
        clock.assert_not_called()
        run.assert_called_once_with()

    def test_clock_fault_after_retryable_admission_preserves_retryability_but_rechecks_expiry(self):
        no_effect = ExecutionResult(ExecutionOutcome.RETRYABLE)
        self.assertEqual(
            self.ledger.execute_once(_BINDING, _REQUEST, _authorize, lambda: no_effect).state,
            ReceiptState.RETRYABLE,
        )

        run = Mock(return_value=_SUCCESS)
        unsafe = DeliveryLedger(self.directory, clock=Mock(side_effect=[_NOW, 0]))
        retry = unsafe.execute_once(_BINDING, _REQUEST, _authorize, run)
        self.assertEqual(
            (retry.state, retry.outcome), (ReceiptState.CLOCK_UNSAFE, ExecutionOutcome.RETRYABLE)
        )
        self.assertEqual(
            self.ledger.lookup(_BINDING, _REQUEST, _authorize).state, ReceiptState.RETRYABLE
        )

        expired = DeliveryLedger(self.directory, clock=lambda: _BINDING.expires_at)
        self.assertEqual(
            expired.execute_once(_BINDING, _REQUEST, _authorize, run).state, ReceiptState.EXPIRED
        )
        self.assertEqual(
            self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run).state,
            ReceiptState.EXPIRED,
        )
        run.assert_not_called()

    def test_callback_failure_and_invalid_result_are_tombstoned_without_plaintext(self):
        private_detail = "synthetic private plan or credential text"
        exception = RuntimeError(private_detail)
        run = Mock(side_effect=exception)
        first = self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run)
        self.assertEqual(
            (first.state, first.outcome, first.validation_error),
            (ReceiptState.QUARANTINED, ExecutionOutcome.UNKNOWN, None),
        )
        self.assertEqual(
            self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run).state,
            ReceiptState.QUARANTINED,
        )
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
        run = Mock(return_value=_SUCCESS)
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
        result = self.ledger.record_reconciled_result(_BINDING, _REQUEST, _authorize, _SUCCESS)
        self.assertEqual((result.state, result.sealed_result), (ReceiptState.MISSING, None))
        self.assertEqual(
            self.ledger.lookup(_BINDING, _REQUEST, _authorize).state, ReceiptState.MISSING
        )

    def test_default_result_maximum_fits_base64_acknowledgment_with_long_escaped_executor(self):
        ceiling = self.ledger.max_sealed_result_bytes
        self.assertEqual(ceiling, 3_144_192)
        sealed = bytes(ceiling)
        body = json.dumps(
            {
                "device_id": "d-" + "a" * 24,
                "executor_id": "\U0001f600" * 128,
                "claim_token": "b" * 32,
                "result_blob": base64.b64encode(sealed).decode("ascii"),
            }
        ).encode("utf-8")
        self.assertLessEqual(len(body), 4 * 1024 * 1024)
        self.assertEqual(
            self.ledger.execute_once(
                _BINDING,
                _REQUEST,
                _authorize,
                lambda: ExecutionResult(ExecutionOutcome.OK, sealed),
            ).state,
            ReceiptState.AVAILABLE,
        )

    def test_smaller_wire_limit_refuses_oversized_results_without_second_effect(self):
        constrained = DeliveryLedger(self.directory, clock=lambda: _NOW, hub_max_body_bytes=4096)
        self.assertEqual(constrained.max_sealed_result_bytes, 1536)
        too_large = bytes(constrained.max_sealed_result_bytes + 1)
        oversized = ExecutionResult(ExecutionOutcome.OK, too_large)
        run = Mock(return_value=oversized)
        first = constrained.execute_once(_BINDING, _REQUEST, _authorize, run)
        self.assertEqual(
            (first.state, first.validation_error),
            (ReceiptState.QUARANTINED, ResultValidationError.INVALID_SEALED_RESULT),
        )
        self.assertEqual(
            constrained.execute_once(_BINDING, _REQUEST, _authorize, run).state,
            ReceiptState.QUARANTINED,
        )
        run.assert_called_once_with()
        with self.assertRaises(ValueError):
            constrained.record_reconciled_result(_BINDING, _REQUEST, _authorize, oversized)
        result = constrained.record_reconciled_result(_BINDING, _REQUEST, _authorize, _SUCCESS)
        self.assertEqual(result.sealed_result, _RESULT)
        with self.assertRaises(ValueError):
            DeliveryLedger(self.directory, hub_max_body_bytes=1)

    def test_existing_larger_result_remains_immutable_and_recovers_with_compatible_hub_limit(self):
        larger = DeliveryLedger(
            self.directory, clock=lambda: _NOW, hub_max_body_bytes=8 * 1024 * 1024
        )
        stored = bytes(self.ledger.max_sealed_result_bytes + 1)
        run = Mock(return_value=ExecutionResult(ExecutionOutcome.OK, stored))
        self.assertEqual(
            larger.execute_once(_BINDING, _REQUEST, _authorize, run).state, ReceiptState.AVAILABLE
        )
        blocked = self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run)
        self.assertEqual(
            (blocked.state, blocked.sealed_result), (ReceiptState.RESULT_TOO_LARGE, None)
        )
        self.assertEqual(
            self.ledger.lookup(_BINDING, _REQUEST, _authorize).state, ReceiptState.RESULT_TOO_LARGE
        )
        self.assertEqual(
            self.ledger.record_reconciled_result(_BINDING, _REQUEST, _authorize, _SUCCESS).state,
            ReceiptState.CONFLICT,
        )
        self.assertEqual(larger.lookup(_BINDING, _REQUEST, _authorize).sealed_result, stored)
        run.assert_called_once_with()

    def test_typed_terminal_outcomes_persist_and_never_repeat(self):
        for index, outcome in enumerate(
            (ExecutionOutcome.OK, ExecutionOutcome.REFUSED, ExecutionOutcome.UNKNOWN)
        ):
            binding = replace(
                _BINDING, request_nonce=f"{index + 10:032x}", approval_nonce=f"{index + 20:032x}"
            )
            run = Mock(return_value=ExecutionResult(outcome, _RESULT))
            with self.subTest(outcome=outcome):
                original = self.ledger.execute_once(binding, _REQUEST, _authorize, run)
                self.assertEqual(
                    (original.state, original.outcome), (ReceiptState.AVAILABLE, outcome)
                )
                reopened = DeliveryLedger(self.directory, clock=lambda: _NOW)
                self.assertEqual(
                    reopened.execute_once(binding, _REQUEST, _authorize, run), original
                )
                changed = ExecutionResult(
                    ExecutionOutcome.REFUSED
                    if outcome is ExecutionOutcome.OK
                    else ExecutionOutcome.OK,
                    _RESULT,
                )
                self.assertEqual(
                    reopened.record_reconciled_result(binding, _REQUEST, _authorize, changed).state,
                    ReceiptState.CONFLICT,
                )
                run.assert_called_once_with()

    def test_only_durable_proven_no_effect_can_retry_under_original_binding_and_window(self):
        no_effect = ExecutionResult(ExecutionOutcome.RETRYABLE)
        run = Mock(side_effect=[no_effect, _SUCCESS])
        first = self.ledger.execute_once(_BINDING, _REQUEST, _authorize, run)
        self.assertEqual(
            (first.state, first.outcome, first.sealed_result),
            (ReceiptState.RETRYABLE, ExecutionOutcome.RETRYABLE, None),
        )
        reopened = DeliveryLedger(self.directory, clock=lambda: _NOW)
        self.assertEqual(reopened.lookup(_BINDING, _REQUEST, _authorize), first)
        self.assertEqual(
            reopened.execute_once(_BINDING, _REQUEST, _revoked, run).state, ReceiptState.REVOKED
        )
        self.assertEqual(
            reopened.execute_once(_BINDING, b"other request", _authorize, run).state,
            ReceiptState.CONFLICT,
        )
        self.assertEqual(
            reopened.record_reconciled_result(_BINDING, _REQUEST, _authorize, _SUCCESS).state,
            ReceiptState.CONFLICT,
        )
        self.assertEqual(run.call_count, 1)
        self.assertEqual(
            reopened.execute_once(_BINDING, _REQUEST, _authorize, run).outcome, ExecutionOutcome.OK
        )
        self.assertEqual(
            reopened.execute_once(_BINDING, _REQUEST, _authorize, run).outcome, ExecutionOutcome.OK
        )
        self.assertEqual(run.call_count, 2)

        second = replace(_BINDING, request_nonce="5" * 32, approval_nonce="6" * 32)
        self.assertEqual(
            self.ledger.execute_once(second, _REQUEST, _authorize, lambda: no_effect).state,
            ReceiptState.RETRYABLE,
        )
        deadline = DeliveryLedger(self.directory, clock=lambda: second.expires_at)
        skipped = Mock(return_value=_SUCCESS)
        self.assertEqual(
            deadline.execute_once(second, _REQUEST, _authorize, skipped).state, ReceiptState.EXPIRED
        )
        self.assertEqual(
            self.ledger.execute_once(second, _REQUEST, _authorize, skipped).state,
            ReceiptState.EXPIRED,
        )
        skipped.assert_not_called()

    def test_untyped_or_ambiguous_callback_results_are_quarantined(self):
        cases = (
            (_RESULT, ResultValidationError.INVALID_CALLBACK_RESULT),
            (ExecutionResult(ExecutionOutcome.UNKNOWN), None),
            (
                ExecutionResult(ExecutionOutcome.RETRYABLE, _RESULT),
                ResultValidationError.UNEXPECTED_SEALED_RESULT,
            ),
        )
        for index, (returned, error) in enumerate(cases):
            binding = replace(
                _BINDING, request_nonce=f"{index + 10:032x}", approval_nonce=f"{index + 20:032x}"
            )
            run = Mock(return_value=returned)
            first = self.ledger.execute_once(binding, _REQUEST, _authorize, run)
            self.assertEqual(
                (first.state, first.outcome, first.validation_error),
                (ReceiptState.QUARANTINED, ExecutionOutcome.UNKNOWN, error),
            )
            retry = self.ledger.execute_once(binding, _REQUEST, _authorize, run)
            self.assertEqual(
                (retry.state, retry.outcome, retry.validation_error),
                (ReceiptState.QUARANTINED, ExecutionOutcome.UNKNOWN, None),
            )
            run.assert_called_once_with()

    def test_malformed_terminal_callback_reports_a_validation_error_and_never_replays(self):
        private_detail = "synthetic private callback data"
        cases = (
            (None, ResultValidationError.MISSING_SEALED_RESULT),
            (b"", ResultValidationError.INVALID_SEALED_RESULT),
            (private_detail, ResultValidationError.INVALID_SEALED_RESULT),
        )
        for offset, outcome in enumerate((ExecutionOutcome.OK, ExecutionOutcome.REFUSED)):
            for index, (sealed, error) in enumerate(cases, start=1 + offset * len(cases)):
                with self.subTest(outcome=outcome, error=error):
                    binding = replace(
                        _BINDING,
                        request_nonce=f"{index + 10:032x}",
                        approval_nonce=f"{index + 20:032x}",
                    )
                    run = Mock(return_value=ExecutionResult(outcome, sealed))
                    receipt = self.ledger.execute_once(binding, _REQUEST, _authorize, run)
                    self.assertEqual(
                        (
                            receipt.state,
                            receipt.outcome,
                            receipt.sealed_result,
                            receipt.validation_error,
                        ),
                        (ReceiptState.QUARANTINED, ExecutionOutcome.UNKNOWN, None, error),
                    )
                    self.assertNotIn(private_detail, repr(receipt))

                    reopened = DeliveryLedger(self.directory, clock=lambda: _NOW)
                    retry = reopened.execute_once(binding, _REQUEST, _authorize, run)
                    self.assertEqual(
                        (retry.state, retry.outcome, retry.sealed_result, retry.validation_error),
                        (ReceiptState.QUARANTINED, ExecutionOutcome.UNKNOWN, None, None),
                    )
                    run.assert_called_once_with()
        self.assertNotIn(private_detail.encode(), self.database.read_bytes())

    def test_v1_store_upgrade_preserves_opaque_results_and_incomplete_replay_barriers(self):
        directory = self.directory / "legacy-store"
        directory.mkdir(mode=0o700)
        data = directory / "delivery.sqlite3"
        legacy = replace(_BINDING, request_nonce="5" * 32, approval_nonce="6" * 32)
        with closing(sqlite3.connect(data)) as db:
            db.execute(f"PRAGMA application_id = {0x4D44524C}")
            db.execute("PRAGMA user_version = 1")
            db.execute("""
                CREATE TABLE receipts (
                    issuer TEXT NOT NULL, request_nonce TEXT NOT NULL, approval_nonce TEXT NOT NULL UNIQUE,
                    approval_digest TEXT NOT NULL, expires_at INTEGER NOT NULL, request_digest TEXT NOT NULL,
                    state TEXT NOT NULL CHECK (state IN ('accepted', 'quarantined', 'expired', 'result')),
                    sealed_result BLOB, PRIMARY KEY (issuer, request_nonce),
                    CHECK ((sealed_result IS NOT NULL) = (state = 'result'))
                )
            """)
            for binding, state, data_bytes in (
                (_BINDING, "result", _RESULT),
                (legacy, "accepted", None),
            ):
                db.execute(
                    "INSERT INTO receipts VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        binding.issuer,
                        binding.request_nonce,
                        binding.approval_nonce,
                        binding.approval_digest,
                        binding.expires_at,
                        hashlib.sha256(_REQUEST).hexdigest(),
                        state,
                        data_bytes,
                    ),
                )
            db.commit()
        data.chmod(0o600)

        reopened = DeliveryLedger(directory, clock=lambda: _NOW)
        run = Mock(return_value=_SUCCESS)
        result = reopened.execute_once(_BINDING, _REQUEST, _authorize, run)
        self.assertEqual(
            (result.state, result.sealed_result, result.outcome),
            (ReceiptState.AVAILABLE, _RESULT, None),
        )
        incomplete = reopened.execute_once(legacy, _REQUEST, _authorize, run)
        self.assertEqual(
            (incomplete.state, incomplete.outcome),
            (ReceiptState.QUARANTINED, ExecutionOutcome.UNKNOWN),
        )
        run.assert_not_called()
        with closing(sqlite3.connect(data)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)

    def test_request_wire_cap_blocks_first_acceptance_and_preserves_receipted_results(self):
        constrained = DeliveryLedger(self.directory, clock=lambda: _NOW, hub_max_body_bytes=4096)
        self.assertEqual(constrained.max_sealed_request_bytes, 1536)
        self.assertEqual(self.ledger.max_sealed_request_bytes, 3_144_192)
        at_cap = bytes(constrained.max_sealed_request_bytes)
        body = json.dumps(
            {
                "device_id": "d-" + "a" * 24,
                "request_id": "b" * 32,
                "executor_id": "\U0001f600" * 128,
                "class": "change job",
                "blob": base64.b64encode(at_cap).decode("ascii"),
            }
        ).encode("utf-8")
        self.assertLessEqual(len(body), 4096)
        run = Mock(return_value=_SUCCESS)
        self.assertEqual(
            constrained.execute_once(_BINDING, at_cap + b"!", _authorize, run).state,
            ReceiptState.REQUEST_TOO_LARGE,
        )
        self.assertEqual(
            constrained.lookup(_BINDING, at_cap + b"!", _authorize).state, ReceiptState.MISSING
        )
        run.assert_not_called()
        self.assertEqual(
            constrained.execute_once(_BINDING, at_cap, _authorize, run).state,
            ReceiptState.AVAILABLE,
        )
        tighter = DeliveryLedger(self.directory, clock=lambda: _NOW, hub_max_body_bytes=3000)
        self.assertEqual(
            tighter.execute_once(_BINDING, at_cap, _authorize, run).sealed_result, _RESULT
        )
        run.assert_called_once_with()

    def test_larger_configured_hub_accepts_requests_above_four_mib(self):
        larger = DeliveryLedger(
            self.directory, clock=lambda: _NOW, hub_max_body_bytes=8 * 1024 * 1024
        )
        request = bytes(4 * 1024 * 1024 + 1)
        run = Mock(return_value=_SUCCESS)
        self.assertGreater(larger.max_sealed_request_bytes, len(request))
        self.assertEqual(
            self.ledger.execute_once(_BINDING, request, _authorize, run).state,
            ReceiptState.REQUEST_TOO_LARGE,
        )
        self.assertEqual(larger.lookup(_BINDING, request, _authorize).state, ReceiptState.MISSING)
        self.assertEqual(
            larger.execute_once(_BINDING, request, _authorize, run).state, ReceiptState.AVAILABLE
        )
        self.assertEqual(self.ledger.lookup(_BINDING, request, _authorize).sealed_result, _RESULT)
        run.assert_called_once_with()
