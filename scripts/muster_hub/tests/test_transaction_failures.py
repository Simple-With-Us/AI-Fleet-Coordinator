"""Failure injection against real SQLite transaction and PRAGMA statements."""

import os
import sqlite3
import unittest

from muster_hub.db import Database

from . import support


class TransactionFailureTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = support.make_tmpdir()
        self.addCleanup(support.remove_tmpdir, directory)
        self.path = os.path.join(directory, "hub.sqlite3")
        self.db = Database(self.path)
        self.addCleanup(self.db.close)
        self.device = support.device_id("transaction-fault")
        self.db.add_device(self.device, "fixture", "2026-01-01T00:00:00Z")

    def deny(self, operation: int, value: str, argument: str | None = None) -> None:
        def authorize(requested, first, second, _database, _trigger):
            if (requested, first, second) == (operation, value, argument):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        self.db._conn.set_authorizer(authorize)

    def update_device(self) -> None:
        self.db._conn.execute("UPDATE devices SET revoked = 1 WHERE id = ?", (self.device,))

    def check_retired_and_reopen(self, *, revoked: bool) -> None:
        with self.assertRaisesRegex(sqlite3.ProgrammingError, "connection is closed"):
            self.db.get_device(self.device)
        reopened = Database(self.path)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.get_device(self.device)["revoked"], int(revoked))

    def test_denied_rollback_preserves_operation_error_and_discards_open_transaction(self) -> None:
        self.deny(sqlite3.SQLITE_TRANSACTION, "ROLLBACK")
        original = RuntimeError("original transaction failure")
        with self.assertRaises(RuntimeError) as raised, self.db._transaction():
            self.update_device()
            raise original
        self.assertIs(raised.exception, original)
        self.check_retired_and_reopen(revoked=False)

    def test_denied_restore_after_rollback_preserves_operation_error(self) -> None:
        self.deny(sqlite3.SQLITE_PRAGMA, "synchronous", "NORMAL")
        original = RuntimeError("original transaction failure")
        with self.assertRaises(RuntimeError) as raised, self.db._transaction():
            self.update_device()
            raise original
        self.assertIs(raised.exception, original)
        self.check_retired_and_reopen(revoked=False)

    def test_denied_restore_after_commit_preserves_committed_result(self) -> None:
        self.deny(sqlite3.SQLITE_PRAGMA, "synchronous", "NORMAL")
        with (
            self.assertRaisesRegex(sqlite3.DatabaseError, "not authorized"),
            self.db._transaction(),
        ):
            self.update_device()
        self.check_retired_and_reopen(revoked=True)
