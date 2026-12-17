"""Schema migration from an empty database file."""

import os
import unittest
import unittest.mock

from muster_hub import db as hub_db
from muster_hub import __main__ as hub_main

from . import support

EXPECTED_TABLES = {"meta", "devices", "envelopes", "jobs", "heartbeats", "trust_chains", "audit"}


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
        self.assertEqual(
            database.table_names() - {"sqlite_sequence"}, EXPECTED_TABLES
        )

    def test_wal_mode_active(self) -> None:
        database = hub_db.Database(self.db_path)
        self.addCleanup(database.close)
        self.assertEqual(database.journal_mode(), "wal")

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
