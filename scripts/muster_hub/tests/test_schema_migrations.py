"""Schema migration from an empty database file."""

import hashlib
import os
import unittest
import unittest.mock

from muster_hub import __main__ as hub_main
from muster_hub import db as hub_db

from . import support

EXPECTED_TABLES = {
    "meta",
    "devices",
    "envelopes",
    "jobs",
    "recoverable_jobs",
    "heartbeats",
    "trust_chains",
    "audit",
    "pairing_invites",
    "device_read_bindings",
}


class MigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = support.make_tmpdir()
        self.addCleanup(support.remove_tmpdir, self.tmpdir)
        self.db_path = os.path.join(self.tmpdir, "hub.sqlite3")

    def test_empty_file_migrates_to_current(self) -> None:
        self.assertFalse(os.path.exists(self.db_path))
        database = hub_db.Database(self.db_path)
        self.addCleanup(database.close)
        self.assertEqual(database.schema_version(), hub_db.SCHEMA_VERSION)
        self.assertEqual(database.table_names() - {"sqlite_sequence"}, EXPECTED_TABLES)

    def test_wal_mode_active(self) -> None:
        database = hub_db.Database(self.db_path)
        self.addCleanup(database.close)
        self.assertEqual(database.journal_mode(), "wal")

    def test_upgrade_preserves_legacy_claimed_and_queued_jobs(self) -> None:
        now = "2026-12-17T00:00:00Z"
        with unittest.mock.patch.dict(hub_db.MIGRATIONS, {1: hub_db.MIGRATIONS[1]}, clear=True):
            old = hub_db.Database(self.db_path)
            self.assertEqual(old.schema_version(), 1)
            try:
                claimed_id = old.enqueue_job("change job", "executor", None, b"claimed", now)
                self.assertEqual(old.claim_next_job("executor", now)["id"], claimed_id)
                queued_id = old.enqueue_job("change job", "executor", None, b"queued", now)
            finally:
                old.close()

        current = hub_db.Database(self.db_path)
        self.addCleanup(current.close)
        self.assertEqual(current.schema_version(), hub_db.SCHEMA_VERSION)
        self.assertIsNone(current.claim_recoverable("executor", now, 0, 1000))
        self.assertEqual(current.get_job(claimed_id)["state"], "claimed")
        self.assertEqual(current.claim_next_job("executor", now)["id"], queued_id)
        self.assertIsNone(current.claim_next_job("executor", now))

    def test_reopen_is_noop_and_persists_rows(self) -> None:
        first = hub_db.Database(self.db_path)
        first.add_device(support.device_id("persist"), "fp", "2026-12-17T00:00:00Z")
        version_before = first.schema_version()
        tables_before = first.table_names()
        first.close()

        second = hub_db.Database(self.db_path)
        self.addCleanup(second.close)
        self.assertEqual(second.schema_version(), version_before)
        self.assertEqual(second.table_names(), tables_before)
        device = second.get_device(support.device_id("persist"))
        self.assertIsNotNone(device)
        self.assertEqual(device["public_key_fingerprint"], "fp")

    def test_v2_terminal_rows_keep_their_reservations_without_a_read_capability(self) -> None:
        now = "2026-12-17T00:00:00Z"
        device = support.device_id("v2")
        request_id, claim_token = "1" * 32, "2" * 32
        migration_two = {key: hub_db.MIGRATIONS[key] for key in (1, 2)}
        with unittest.mock.patch.dict(hub_db.MIGRATIONS, migration_two, clear=True):
            old = hub_db.Database(self.db_path)
            try:
                old.add_device(device, "fixture", now)
                old._conn.execute(
                    "INSERT INTO recoverable_jobs "
                    "(device_id, request_id, executor_id, class, blob, created_at, "
                    "claim_token, completed_at, result_blob) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        device,
                        request_id,
                        "executor",
                        "change job",
                        b"sealed request",
                        now,
                        claim_token,
                        now,
                        b"sealed result",
                    ),
                )
            finally:
                old.close()
        current = hub_db.Database(self.db_path)
        self.addCleanup(current.close)
        digest = hashlib.sha256(b"example test input").digest()
        with self.assertRaisesRegex(hub_db.DeliveryError, "^unknown_request$"):
            current.recoverable_result(device, request_id, digest)
        with self.assertRaisesRegex(hub_db.DeliveryError, "^request_conflict$"):
            current.enqueue_recoverable(
                "change job",
                "executor",
                device,
                request_id,
                b"sealed request",
                now,
                result_read_digest=digest,
            )
        self.assertIsNone(
            current.acknowledge_recoverable(
                device, request_id, "executor", claim_token, b"sealed result", now
            )
        )
        with self.assertRaisesRegex(hub_db.DeliveryError, "^result_conflict$"):
            current.acknowledge_recoverable(
                device, request_id, "executor", claim_token, b"changed", now
            )
        row = current._conn.execute(
            "SELECT blob, result_blob, result_expired FROM recoverable_jobs WHERE request_id = ?",
            (request_id,),
        ).fetchone()
        self.assertEqual(tuple(row), (b"", b"", 1))

    def test_init_db_command(self) -> None:
        env = support.base_env(self.tmpdir)
        del env["MUSTER_HUB_BIND"]
        del env["MUSTER_HUB_PORT"]
        with unittest.mock.patch.dict(os.environ, env):
            exit_code = hub_main.main(["init-db"])
        self.assertEqual(exit_code, 0)
        database = hub_db.Database(self.db_path)
        self.addCleanup(database.close)
        self.assertEqual(database.schema_version(), hub_db.SCHEMA_VERSION)


if __name__ == "__main__":
    unittest.main()
