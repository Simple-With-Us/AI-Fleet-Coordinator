"""SQLite storage for the Muster Hub.

One process owns the database and every read and write goes through a
single connection behind a lock, so there is a single writer.  The
journal mode is WAL and schema changes run through the versioned
migrations below.  The database path always comes from the caller
(the environment via `muster_hub.config`); this module never invents
a default path.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime, timezone

SCHEMA_VERSION = 1

AUDIT_FIELDS = ("time", "device_id", "request_or_job_id", "host", "class", "state", "durations")

JOB_QUEUE_CLASSES = ("read request", "read job", "change job")

_MIGRATION_1 = (
    """
    CREATE TABLE meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE devices (
        id TEXT PRIMARY KEY,
        public_key_fingerprint TEXT NOT NULL,
        added_at TEXT NOT NULL,
        revoked INTEGER NOT NULL DEFAULT 0 CHECK (revoked IN (0, 1))
    )
    """,
    """
    CREATE TABLE envelopes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        device_id TEXT NOT NULL REFERENCES devices(id),
        blob BLOB NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_envelopes_device ON envelopes(device_id, id)",
    """
    CREATE TABLE jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        class TEXT NOT NULL CHECK (class IN ('read request', 'read job', 'change job')),
        executor_id TEXT NOT NULL,
        device_id TEXT,
        blob BLOB NOT NULL,
        state TEXT NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'claimed')),
        created_at TEXT NOT NULL,
        claimed_by TEXT,
        claimed_at TEXT
    )
    """,
    "CREATE INDEX idx_jobs_executor ON jobs(executor_id, state, id)",
    """
    CREATE TABLE heartbeats (
        publisher_id TEXT PRIMARY KEY,
        last_seen_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE trust_chains (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        blob BLOB NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE audit (
        time TEXT NOT NULL,
        device_id TEXT,
        request_or_job_id TEXT,
        host TEXT,
        "class" TEXT NOT NULL,
        state TEXT NOT NULL,
        durations TEXT
    )
    """,
)

MIGRATIONS = {1: _MIGRATION_1}


def utc_now() -> str:
    """Current UTC time as an ISO 8601 string with a Z suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: UP017 - datetime.UTC is Python 3.11+; README supports 3.10


class Database:
    """The hub's single SQLite connection, guarded by one lock."""

    def __init__(self, path: str):
        parent = os.path.dirname(path) or os.sep
        if not os.path.isdir(parent):
            raise ValueError(f"database parent directory does not exist: {parent}")
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self.migrate()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # Migrations.

    def _schema_version(self) -> int:
        row = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'meta'"
        ).fetchone()
        if row is None:
            return 0
        row = self._conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if row is None:
            return 0
        return int(row[0])

    def schema_version(self) -> int:
        with self._lock:
            return self._schema_version()

    def migrate(self) -> int:
        """Apply pending migrations and return the version now in place."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                current = self._schema_version()
                for version in sorted(MIGRATIONS):
                    if version <= current:
                        continue
                    for statement in MIGRATIONS[version]:
                        self._conn.execute(statement)
                    current = version
                    self._conn.execute(
                        "INSERT INTO meta (key, value) VALUES ('schema_version', ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (str(version),),
                    )
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            return current

    def journal_mode(self) -> str:
        with self._lock:
            row = self._conn.execute("PRAGMA journal_mode").fetchone()
        return str(row[0])

    def table_names(self) -> set[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        return {str(row[0]) for row in rows}

    @staticmethod
    def _dict(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        return {key: row[key] for key in row.keys()}

    # Devices.

    def add_device(self, device_id: str, fingerprint: str, added_at: str) -> bool:
        """Insert a device row; returns False when the id already exists."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    "SELECT 1 FROM devices WHERE id = ?", (device_id,)
                ).fetchone()
                if row is not None:
                    self._conn.execute("COMMIT")
                    return False
                self._conn.execute(
                    "INSERT INTO devices (id, public_key_fingerprint, added_at, revoked) "
                    "VALUES (?, ?, ?, 0)",
                    (device_id, fingerprint, added_at),
                )
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            return True

    def get_device(self, device_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, public_key_fingerprint, added_at, revoked FROM devices WHERE id = ?",
                (device_id,),
            ).fetchone()
        return self._dict(row)

    def list_devices(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, public_key_fingerprint, added_at, revoked FROM devices "
                "ORDER BY added_at, id"
            ).fetchall()
        return [self._dict(row) for row in rows]

    def set_device_revoked(self, device_id: str, revoked: bool = True) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE devices SET revoked = ? WHERE id = ?",
                (1 if revoked else 0, device_id),
            )
        return cursor.rowcount > 0

    # Envelopes.

    def add_envelope(self, device_id: str, blob: bytes, created_at: str) -> int:
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO envelopes (device_id, blob, created_at) VALUES (?, ?, ?)",
                (device_id, blob, created_at),
            )
        return int(cursor.lastrowid)

    def envelopes_since(self, device_id: str, since: int, limit: int) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, blob, created_at FROM envelopes "
                "WHERE device_id = ? AND id > ? ORDER BY id LIMIT ?",
                (device_id, since, limit),
            ).fetchall()
        return [self._dict(row) for row in rows]

    # Jobs (read requests, read jobs and change jobs share one pull queue).

    def enqueue_job(
        self, klass: str, executor_id: str, device_id: str | None, blob: bytes, created_at: str
    ) -> int:
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO jobs (class, executor_id, device_id, blob, state, created_at) "
                "VALUES (?, ?, ?, ?, 'queued', ?)",
                (klass, executor_id, device_id, blob, created_at),
            )
        return int(cursor.lastrowid)

    def claim_next_job(self, executor_id: str, claimed_at: str) -> dict | None:
        """Claim the oldest queued job for one executor, or return None."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    "SELECT id FROM jobs WHERE executor_id = ? AND state = 'queued' "
                    "ORDER BY id LIMIT 1",
                    (executor_id,),
                ).fetchone()
                if row is None:
                    self._conn.execute("COMMIT")
                    return None
                job_id = int(row[0])
                self._conn.execute(
                    "UPDATE jobs SET state = 'claimed', claimed_by = ?, claimed_at = ? "
                    "WHERE id = ?",
                    (executor_id, claimed_at, job_id),
                )
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            return self.get_job(job_id)

    def get_job(self, job_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._dict(row)

    # Heartbeats.

    def set_heartbeat(self, publisher_id: str, seen_at: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO heartbeats (publisher_id, last_seen_at) VALUES (?, ?) "
                "ON CONFLICT(publisher_id) DO UPDATE SET last_seen_at = excluded.last_seen_at",
                (publisher_id, seen_at),
            )

    def get_heartbeat(self, publisher_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT publisher_id, last_seen_at FROM heartbeats WHERE publisher_id = ?",
                (publisher_id,),
            ).fetchone()
        return self._dict(row)

    # Trust chains.

    def add_trust_chain(self, blob: bytes, created_at: str) -> int:
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO trust_chains (blob, created_at) VALUES (?, ?)",
                (blob, created_at),
            )
        return int(cursor.lastrowid)

    def latest_trust_chain(self) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, blob, created_at FROM trust_chains ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return self._dict(row)

    # Audit rows.

    def record_audit(self, row: dict) -> None:
        if set(row) != set(AUDIT_FIELDS):
            raise ValueError("audit row fields do not match the allowed set")
        with self._lock:
            self._conn.execute(
                'INSERT INTO audit (time, device_id, request_or_job_id, host, "class", state, '
                "durations) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    row["time"],
                    row["device_id"],
                    row["request_or_job_id"],
                    row["host"],
                    row["class"],
                    row["state"],
                    row["durations"],
                ),
            )

    def audit_rows(self, limit: int = 1000) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                'SELECT time, device_id, request_or_job_id, host, "class" AS class, state, '
                "durations FROM audit ORDER BY rowid LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._dict(row) for row in rows]
