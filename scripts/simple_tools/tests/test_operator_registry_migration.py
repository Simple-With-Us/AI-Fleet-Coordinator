"""Versioned active-alias index migration coverage."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from simple_tools import operator_registry as OR
from simple_tools.operator_registry_schema import DDL


class AliasIndexMigrationTests(unittest.TestCase):
    def _prior_registry(self, db: str) -> None:
        conn = sqlite3.connect(db)
        try:
            conn.executescript(DDL)
            conn.execute(
                "CREATE UNIQUE INDEX idx_alias_active ON alias_assignments(platform, letter)"
                " WHERE retired_at IS NULL"
            )
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (5, '2026-11-26T00:00:00Z')"
            )
            conn.execute(
                "INSERT INTO sessions(record_id, seat, platform, verified_host, profile_scope,"
                " native_session_id, registered_at, last_seen_at, source)"
                " VALUES ('record-1', 'MM', 'minimax', 'mac', 'default', 'session-1',"
                " '2026-11-26T00:00:00Z', '2026-11-26T00:00:00Z', 'test')"
            )
            conn.execute(
                "INSERT INTO alias_assignments(platform, letter, generation, record_id, assigned_at)"
                " VALUES ('minimax', 'AA', 1, 'record-1', '2026-11-26T00:00:00Z')"
            )
            conn.commit()
        finally:
            conn.close()

    def test_v5_migration_preserves_rows_and_allows_a_new_live_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "registry.sqlite3")
            self._prior_registry(db)
            registry = OR.SessionRegistry(db)
            try:
                rows = registry._conn.execute(
                    "SELECT letter, generation, record_id FROM alias_assignments"
                ).fetchall()
                self.assertEqual([tuple(row) for row in rows], [("AA", 1, "record-1")])
                versions = [row[0] for row in registry._conn.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                )]
                self.assertIn(6, versions)
                indexes = {row[1]: row for row in registry._conn.execute("PRAGMA index_list(alias_assignments)")}
                self.assertIn("idx_alias_active_live", indexes)
                self.assertEqual(indexes["idx_alias_active_live"][2], 0)
                # The live-pair lookup is not unique either:  two generations of one pair
                # are live at once, and the index keeps the name the old one had.
                self.assertIn("idx_alias_active", indexes)
                self.assertEqual(indexes["idx_alias_active"][2], 0)
                registry._conn.execute(
                    "INSERT INTO sessions(record_id, seat, platform, verified_host, profile_scope,"
                    " native_session_id, registered_at, last_seen_at, source)"
                    " VALUES ('record-2', 'MM', 'minimax', 'mac', 'default', 'session-2',"
                    " '2026-11-26T00:00:01Z', '2026-11-26T00:00:01Z', 'test')"
                )
                registry._conn.execute(
                    "INSERT INTO alias_assignments(platform, letter, generation, record_id, assigned_at)"
                    " VALUES ('minimax', 'AA', 2, 'record-2', '2026-11-26T00:00:01Z')"
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    registry._conn.execute(
                        "INSERT INTO alias_assignments(platform, letter, generation, record_id, assigned_at)"
                        " VALUES ('minimax', 'AA', 2, 'record-2', '2026-11-26T00:00:02Z')"
                    )
            finally:
                registry.close_db()

    def test_failed_index_replacement_rolls_back_and_does_not_stamp_v6(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "registry.sqlite3")
            self._prior_registry(db)
            original_connect = sqlite3.connect

            def connect_with_denied_index(*args, **kwargs):
                conn = original_connect(*args, **kwargs)
                conn.set_authorizer(
                    lambda action, first, second, database, trigger:
                    sqlite3.SQLITE_DENY
                    if action == sqlite3.SQLITE_CREATE_INDEX and first == "idx_alias_active_live"
                    else sqlite3.SQLITE_OK
                )
                return conn

            with mock.patch.object(OR.sqlite3, "connect", side_effect=connect_with_denied_index):
                with self.assertRaises(sqlite3.DatabaseError):
                    OR.SessionRegistry(db)
            conn = sqlite3.connect(db)
            try:
                indexes = {row[1]: row for row in conn.execute("PRAGMA index_list(alias_assignments)")}
                self.assertIn("idx_alias_active", indexes)
                self.assertEqual(indexes["idx_alias_active"][2], 1)
                self.assertNotIn(6, [row[0] for row in conn.execute(
                    "SELECT version FROM schema_migrations"
                )])
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM alias_assignments").fetchone()[0], 1)
            finally:
                conn.close()

    def test_a_binary_from_before_the_migration_opens_a_migrated_registry(self) -> None:
        """A rollback to a pre-migration binary must not fail on the unique index.

        The old bootstrap ran `CREATE UNIQUE INDEX IF NOT EXISTS idx_alias_active` over
        the live rows.  With two live generations of one pair that statement would raise
        an IntegrityError, so the live-pair lookup keeps that name and is not unique.
        """
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "registry.sqlite3")
            self._prior_registry(db)
            registry = OR.SessionRegistry(db)
            try:
                registry._conn.execute(
                    "INSERT INTO sessions(record_id, seat, platform, verified_host, profile_scope,"
                    " native_session_id, registered_at, last_seen_at, source)"
                    " VALUES ('record-2', 'MM', 'minimax', 'mac', 'default', 'session-2',"
                    " '2026-11-26T00:00:01Z', '2026-11-26T00:00:01Z', 'test')"
                )
                registry._conn.execute(
                    "INSERT INTO alias_assignments(platform, letter, generation, record_id, assigned_at)"
                    " VALUES ('minimax', 'AA', 2, 'record-2', '2026-11-26T00:00:01Z')"
                )
                registry._conn.commit()
            finally:
                registry.close_db()
            old_bootstrap = (
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_alias_active"
                " ON alias_assignments (platform, letter) WHERE retired_at IS NULL"
            )
            conn = sqlite3.connect(db)
            try:
                conn.execute(old_bootstrap)
                conn.commit()
                indexes = {row[1]: row for row in conn.execute("PRAGMA index_list(alias_assignments)")}
                self.assertEqual(indexes["idx_alias_active"][2], 0)
            finally:
                conn.close()

    def test_the_migration_does_not_rebuild_its_indexes_on_every_open(self) -> None:
        """A registry already at this version is left alone when it is opened again."""
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "registry.sqlite3")
            self._prior_registry(db)
            registry = OR.SessionRegistry(db)
            registry.close_db()
            conn = sqlite3.connect(db)
            try:
                conn.execute("DROP INDEX idx_alias_active_live")
                conn.execute("CREATE INDEX idx_alias_active_live ON alias_assignments(letter)")
                conn.commit()
            finally:
                conn.close()
            registry = OR.SessionRegistry(db)
            try:
                columns = [
                    row[2]
                    for row in registry._conn.execute("PRAGMA index_info(idx_alias_active_live)")
                ]
                # The sentinel definition is untouched:  the migration ran once already.
                self.assertEqual(columns, ["letter"])
                versions = [row[0] for row in registry._conn.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                )]
                self.assertEqual(versions, [5, 6])
            finally:
                registry.close_db()

    def test_an_interrupted_migration_is_repaired_on_the_next_open(self) -> None:
        """A stamped version whose indexes are missing is repaired, not left broken."""
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "registry.sqlite3")
            self._prior_registry(db)
            registry = OR.SessionRegistry(db)
            registry.close_db()
            conn = sqlite3.connect(db)
            try:
                conn.execute("DROP INDEX idx_alias_active_live")
                conn.commit()
            finally:
                conn.close()
            registry = OR.SessionRegistry(db)
            try:
                indexes = {row[1]: row for row in registry._conn.execute("PRAGMA index_list(alias_assignments)")}
                self.assertIn("idx_alias_active_live", indexes)
                self.assertEqual(indexes["idx_alias_active_live"][2], 0)
                columns = [
                    row[2]
                    for row in registry._conn.execute("PRAGMA index_info(idx_alias_active_live)")
                ]
                self.assertEqual(columns, ["platform", "letter", "generation"])
            finally:
                registry.close_db()
