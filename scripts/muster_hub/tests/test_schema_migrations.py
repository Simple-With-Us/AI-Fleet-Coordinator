"""Schema migration from an empty database file."""

import os
import unittest
import unittest.mock

from muster_hub import __main__ as hub_main
from muster_hub import db as hub_db

from . import support

EXPECTED_TABLES = {
    "meta", "devices", "envelopes", "jobs", "recoverable_jobs", "heartbeats", "trust_chains", "audit",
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
        self.assertEqual(current.schema_version(), 2)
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
