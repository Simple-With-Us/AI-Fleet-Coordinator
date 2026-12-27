"""SQLite storage for the Muster Hub.

One process owns the database and every read and write goes through a
single connection behind a lock, so there is a single writer.  The
journal mode is WAL and schema changes run through the versioned
migrations below.  The database path always comes from the caller
(the environment via `muster_hub.config`); this module never invents
a default path.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
from contextlib import contextmanager, suppress
from datetime import datetime, timezone

SCHEMA_VERSION = 4

AUDIT_FIELDS = ("time", "device_id", "request_or_job_id", "host", "class", "state", "durations")

JOB_QUEUE_CLASSES = ("read request", "read job", "change job")
MAX_PENDING_JOBS_PER_DEVICE = 32
MAX_PENDING_BYTES_PER_DEVICE = 16 * 1024 * 1024
MAX_PENDING_JOBS_TOTAL = 256
MAX_PENDING_BYTES_TOTAL = 64 * 1024 * 1024
MAX_RECOVERABLE_RECORDS = 65_536
MAX_RETAINED_RESULTS = 256
MAX_RETAINED_RESULT_BYTES = 64 * 1024 * 1024
MAX_PAIRING_INVITES = 16
MAX_PENDING_PAIRINGS = 32
MAX_READ_BINDINGS = 64
MAX_SCOPED_MAILBOX_ROWS = 256
MAX_SCOPED_MAILBOX_BYTES = 16 * 1024 * 1024
MAX_SCOPED_PAGE_BYTES = 5 * 1024 * 1024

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

_MIGRATION_2 = (
    """
    CREATE TABLE recoverable_jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        device_id TEXT NOT NULL REFERENCES devices(id),
        request_id TEXT NOT NULL,
        executor_id TEXT NOT NULL,
        class TEXT NOT NULL CHECK (class IN ('read request', 'read job', 'change job')),
        blob BLOB NOT NULL,
        created_at TEXT NOT NULL,
        claim_token TEXT,
        claimed_at TEXT,
        lease_expires_at_ms INTEGER,
        completed_at TEXT,
        result_blob BLOB,
        cancelled INTEGER NOT NULL DEFAULT 0 CHECK (cancelled IN (0, 1)),
        UNIQUE (device_id, request_id),
        CHECK ((result_blob IS NULL) = (completed_at IS NULL))
    )
    """,
    (
        "CREATE INDEX idx_recoverable_executor ON recoverable_jobs(executor_id, id) "
        "WHERE completed_at IS NULL AND cancelled = 0"
    ),
)

_MIGRATION_3 = (
    "ALTER TABLE recoverable_jobs ADD COLUMN request_digest BLOB",
    "ALTER TABLE recoverable_jobs ADD COLUMN result_read_digest BLOB",
    "ALTER TABLE recoverable_jobs ADD COLUMN result_digest BLOB",
    (
        "ALTER TABLE recoverable_jobs ADD COLUMN result_expired INTEGER NOT NULL DEFAULT 0 "
        "CHECK (result_expired IN (0, 1))"
    ),
    (
        "CREATE UNIQUE INDEX idx_recoverable_result_capability ON recoverable_jobs(result_read_digest) "
        "WHERE result_read_digest IS NOT NULL"
    ),
    (
        "CREATE INDEX idx_recoverable_pending_capacity ON recoverable_jobs(device_id, LENGTH(blob)) "
        "WHERE completed_at IS NULL AND cancelled = 0"
    ),
    (
        "CREATE INDEX idx_recoverable_retained_results ON recoverable_jobs(completed_at, id) "
        "WHERE completed_at IS NOT NULL AND result_expired = 0"
    ),
)

_MIGRATION_4 = (
    """
    CREATE TABLE pairing_invites (
        token_digest BLOB PRIMARY KEY NOT NULL,
        expires_at INTEGER NOT NULL,
        device_id TEXT REFERENCES devices(id)
    )
    """,
    """
    CREATE TABLE device_read_bindings (
        device_id TEXT PRIMARY KEY NOT NULL REFERENCES devices(id),
        token_digest BLOB UNIQUE NOT NULL,
        public_record TEXT NOT NULL,
        reviewed INTEGER NOT NULL DEFAULT 0 CHECK (reviewed IN (0, 1)),
        disabled INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0, 1))
    )
    """,
)

MIGRATIONS = {1: _MIGRATION_1, 2: _MIGRATION_2, 3: _MIGRATION_3, 4: _MIGRATION_4}


class PairingError(Exception):
    """The pairing transaction could not safely admit a read binding."""


class DeliveryError(Exception):
    """The request cannot advance the opaque delivery state."""


def utc_now() -> str:
    """Current UTC time as an ISO 8601 string with a Z suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: UP017 - datetime.UTC is Python 3.11+; README supports 3.10


def _digest(blob: bytes) -> bytes:
    return hashlib.sha256(blob).digest()


def _claim_matches(stored: object, supplied: object) -> bool:
    return (
        isinstance(stored, str)
        and isinstance(supplied, str)
        and bool(stored)
        and bool(supplied)
        and stored.isascii()
        and supplied.isascii()
        and hmac.compare_digest(stored, supplied)
    )


class Database:
    """The hub's single SQLite connection, guarded by one lock."""

    def __init__(self, path: str):
        parent = os.path.dirname(path) or os.sep
        if not os.path.isdir(parent):
            raise ValueError(f"database parent directory does not exist: {parent}")
        self.path = path
        self._lock = threading.RLock()
        self._connection: sqlite3.Connection | None = sqlite3.connect(
            path, check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self.migrate()

    @property
    def _conn(self) -> sqlite3.Connection:
        if self._connection is None:
            raise sqlite3.ProgrammingError("database connection is closed")
        return self._connection

    def close(self) -> None:
        with self._lock:
            connection = self._connection
            self._connection = None
            if connection is not None:
                connection.close()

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
                    if version == 3:
                        self._migrate_recoverable_digests()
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

    def _migrate_recoverable_digests(self) -> None:
        # Preserve retries of old ciphertext without retaining the request body after delivery.
        self._conn.create_function("muster_digest", 1, _digest)
        try:
            self._conn.execute(
                "UPDATE recoverable_jobs SET request_digest = muster_digest(blob), "
                "result_digest = CASE WHEN result_blob IS NOT NULL THEN muster_digest(result_blob) END"
            )
        finally:
            self._conn.create_function("muster_digest", 1, None)
        self._conn.execute(
            "UPDATE recoverable_jobs SET blob = X'' WHERE completed_at IS NOT NULL OR cancelled = 1"
        )
        # Version-2 recipients never established a result capability. Retain the
        # digest for exact acknowledgment retries, and release unreadable bodies.
        self._conn.execute(
            "UPDATE recoverable_jobs SET result_blob = X'', result_expired = 1 "
            "WHERE completed_at IS NOT NULL AND result_read_digest IS NULL"
        )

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
        return dict(row)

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
        with self._transaction():
            cursor = self._conn.execute(
                "UPDATE devices SET revoked = ? WHERE id = ?",
                (1 if revoked else 0, device_id),
            )
            if revoked:
                # Never redeliver these requests even if the device is later re-enabled.
                self._conn.execute(
                    "UPDATE recoverable_jobs SET cancelled = 1, blob = X'' "
                    "WHERE device_id = ? AND completed_at IS NULL AND cancelled = 0",
                    (device_id,),
                )
                if self._has_read_binding(device_id):
                    # A legacy registry re-enable never restores a redeemed bearer.
                    self._conn.execute(
                        "UPDATE device_read_bindings SET reviewed = 1, disabled = 1 WHERE device_id = ?",
                        (device_id,),
                    )
                    self._conn.execute("DELETE FROM envelopes WHERE device_id = ?", (device_id,))
        return cursor.rowcount > 0

    # Read-only device enrollment.

    def create_pairing_invite(self, digest: bytes, now: int, expires_at: int) -> None:
        with self._transaction():
            self._conn.execute("DELETE FROM pairing_invites WHERE expires_at <= ?", (now,))
            count = self._conn.execute("SELECT COUNT(*) FROM pairing_invites").fetchone()[0]
            if count >= MAX_PAIRING_INVITES:
                raise PairingError("pairing_capacity")
            self._conn.execute(
                "INSERT INTO pairing_invites (token_digest, expires_at) VALUES (?, ?)",
                (digest, expires_at),
            )

    def redeem_pairing_invite(
        self,
        invite_digest: bytes,
        read_digest: bytes,
        device_id: str,
        fingerprint: str,
        public_record: str,
        now: int,
        added_at: str,
    ) -> None:
        with self._transaction():
            invite = self._conn.execute(
                "SELECT device_id FROM pairing_invites WHERE token_digest = ? AND expires_at > ?",
                (invite_digest, now),
            ).fetchone()
            if invite is None:
                raise PairingError("unauthorized")
            if invite["device_id"] is not None:
                binding = self._conn.execute(
                    "SELECT b.token_digest, b.public_record FROM device_read_bindings b "
                    "JOIN devices d ON d.id = b.device_id WHERE b.device_id = ? AND d.revoked = 0 AND b.disabled = 0",
                    (device_id,),
                ).fetchone()
                if (
                    invite["device_id"] != device_id
                    or binding is None
                    or not hmac.compare_digest(binding["token_digest"], read_digest)
                    or binding["public_record"] != public_record
                ):
                    raise PairingError("pairing_used")
                return
            pending_count = self._conn.execute(
                "SELECT COUNT(*) FROM device_read_bindings b JOIN devices d ON d.id = b.device_id "
                "WHERE b.reviewed = 0 AND d.revoked = 0"
            ).fetchone()[0]
            if pending_count >= MAX_PENDING_PAIRINGS:
                raise PairingError("pairing_capacity")
            active_count = self._conn.execute(
                "SELECT COUNT(*) FROM device_read_bindings b JOIN devices d ON d.id = b.device_id "
                "WHERE d.revoked = 0 AND b.disabled = 0"
            ).fetchone()[0]
            if active_count >= MAX_READ_BINDINGS:
                raise PairingError("pairing_capacity")
            if self._conn.execute("SELECT 1 FROM devices WHERE id = ?", (device_id,)).fetchone():
                raise PairingError("device_exists")
            if self._conn.execute(
                "SELECT 1 FROM device_read_bindings WHERE token_digest = ?", (read_digest,)
            ).fetchone():
                raise PairingError("read_binding_exists")
            self._conn.execute(
                "INSERT INTO devices (id, public_key_fingerprint, added_at) VALUES (?, ?, ?)",
                (device_id, fingerprint, added_at),
            )
            self._conn.execute(
                "INSERT INTO device_read_bindings (device_id, token_digest, public_record) VALUES (?, ?, ?)",
                (device_id, read_digest, public_record),
            )
            self._conn.execute(
                "UPDATE pairing_invites SET device_id = ? WHERE token_digest = ?",
                (device_id, invite_digest),
            )

    def read_binding_device(self, digest: bytes) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT b.device_id FROM device_read_bindings b JOIN devices d ON d.id = b.device_id "
                "WHERE b.token_digest = ? AND d.revoked = 0 AND b.disabled = 0",
                (digest,),
            ).fetchone()
            return None if row is None else row["device_id"]

    def pending_pairings(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT b.public_record FROM device_read_bindings b JOIN devices d ON d.id = b.device_id "
                "WHERE b.reviewed = 0 AND d.revoked = 0 ORDER BY d.added_at, d.id"
            ).fetchall()
            return [row["public_record"] for row in rows]

    def mark_pairing_reviewed(self, device_id: str) -> bool:
        with self._transaction():
            return (
                self._conn.execute(
                    "UPDATE device_read_bindings SET reviewed = 1 WHERE device_id = ?", (device_id,)
                ).rowcount
                != 0
            )

    # Envelopes.

    def _has_read_binding(self, device_id: str) -> bool:
        return (
            self._conn.execute(
                "SELECT 1 FROM device_read_bindings WHERE device_id = ?", (device_id,)
            ).fetchone()
            is not None
        )

    def add_envelope(self, device_id: str, blob: bytes, created_at: str) -> int:
        with self._lock:
            if not self._has_read_binding(device_id):
                return self._insert_envelope(device_id, blob, created_at)
            if len(blob) > MAX_SCOPED_PAGE_BYTES:
                raise DeliveryError("payload_too_large")
            with self._transaction():
                self._require_active_device(device_id)
                if self._conn.execute(
                    "SELECT disabled FROM device_read_bindings WHERE device_id = ?", (device_id,)
                ).fetchone()[0]:
                    raise DeliveryError("device_revoked")
                row_id = self._insert_envelope(device_id, blob, created_at)
                self._conn.execute(
                    "DELETE FROM envelopes WHERE id IN ("
                    "SELECT id FROM (SELECT id, ROW_NUMBER() OVER newest AS count, "
                    "SUM(LENGTH(blob)) OVER newest AS bytes FROM envelopes WHERE device_id = ? "
                    "WINDOW newest AS (ORDER BY id DESC)) WHERE count > ? OR bytes > ?)",
                    (device_id, MAX_SCOPED_MAILBOX_ROWS, MAX_SCOPED_MAILBOX_BYTES),
                )
                return row_id

    def _insert_envelope(self, device_id: str, blob: bytes, created_at: str) -> int:
        cursor = self._conn.execute(
            "INSERT INTO envelopes (device_id, blob, created_at) VALUES (?, ?, ?)",
            (device_id, blob, created_at),
        )
        return int(cursor.lastrowid)

    def envelopes_since(self, device_id: str, since: int, limit: int) -> list[dict]:
        with self._lock:
            if self._has_read_binding(device_id):
                rows = self._conn.execute(
                    "SELECT id, blob, created_at FROM envelopes WHERE id IN ("
                    "SELECT id FROM (SELECT id, SUM(LENGTH(blob)) OVER (ORDER BY id) AS bytes "
                    "FROM envelopes WHERE device_id = ? AND id > ? ORDER BY id LIMIT ?) "
                    "WHERE bytes <= ?) ORDER BY id",
                    (device_id, since, limit, MAX_SCOPED_PAGE_BYTES),
                ).fetchall()
                return [self._dict(row) for row in rows]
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

    # Recoverable delivery is a separate queue. Legacy claimants cannot see it.

    @contextmanager
    def _transaction(self):
        """Use a durable commit for enrollment, revocation, and recovery transitions."""
        with self._lock:
            # This is connection state. Keep the lock until the normal policy is
            # restored, including on an unsuccessful BEGIN or a rolled back claim.
            connection = self._conn
            connection.execute("PRAGMA synchronous=FULL")
            failed = False
            try:
                connection.execute("BEGIN IMMEDIATE")
                yield
                connection.execute("COMMIT")
            except BaseException:
                failed = True
                raise
            finally:
                try:
                    if failed and connection.in_transaction:
                        connection.execute("ROLLBACK")
                    if connection.in_transaction:
                        raise sqlite3.OperationalError("database transaction remained open")
                    connection.execute("PRAGMA synchronous=NORMAL")
                except BaseException:
                    # The setting and transaction state are no longer safe to share.
                    with suppress(BaseException):
                        self.close()
                    if not failed:
                        raise

    def _require_active_device(self, device_id: str) -> None:
        row = self._conn.execute(
            "SELECT revoked FROM devices WHERE id = ?", (device_id,)
        ).fetchone()
        if row is None:
            raise DeliveryError("unknown_device")
        if row["revoked"]:
            raise DeliveryError("device_revoked")

    def _audit_transition(
        self,
        klass: str,
        state: str,
        device_id: str,
        request_id: str,
        host: str | None,
    ) -> None:
        # record_audit reenters the same RLock and uses this transaction's connection.
        from . import audit

        audit.record(
            self,
            klass=klass,
            state=state,
            device_id=device_id,
            request_or_job_id=request_id,
            host=host,
        )

    def enqueue_recoverable(
        self,
        klass: str,
        executor_id: str,
        device_id: str,
        request_id: str,
        blob: bytes,
        created_at: str,
        *,
        result_read_digest: bytes,
        host: str | None = None,
    ) -> bool:
        """Return False for an exact retry with the original capability."""
        if len(result_read_digest) != 32:
            raise DeliveryError("request_conflict")
        request_digest = _digest(blob)
        with self._transaction():
            self._require_active_device(device_id)
            row = self._conn.execute(
                "SELECT class, executor_id, request_digest, result_read_digest FROM recoverable_jobs "
                "WHERE device_id = ? AND request_id = ?",
                (device_id, request_id),
            ).fetchone()
            if row is not None:
                if (row["class"], row["executor_id"], row["request_digest"]) != (
                    klass,
                    executor_id,
                    request_digest,
                ) or not hmac.compare_digest(row["result_read_digest"] or b"", result_read_digest):
                    raise DeliveryError("request_conflict")
                return False
            # IDs are allocated monotonically, and reservations are never deleted.
            highest_id = self._conn.execute(
                "SELECT COALESCE(MAX(id), 0) FROM recoverable_jobs"
            ).fetchone()[0]
            if highest_id >= MAX_RECOVERABLE_RECORDS:
                raise DeliveryError("recoverable_capacity_exhausted")
            if (
                self._conn.execute(
                    "SELECT 1 FROM recoverable_jobs WHERE result_read_digest = ?",
                    (result_read_digest,),
                ).fetchone()
                is not None
            ):
                raise DeliveryError("result_token_reused")
            self._require_pending_capacity(device_id, len(blob))
            self._conn.execute(
                "INSERT INTO recoverable_jobs "
                "(class, executor_id, device_id, request_id, blob, created_at, request_digest, result_read_digest) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    klass,
                    executor_id,
                    device_id,
                    request_id,
                    blob,
                    created_at,
                    request_digest,
                    result_read_digest,
                ),
            )
            self._audit_transition(klass, "queued", device_id, request_id, host)
            return True

    def _require_pending_capacity(self, device_id: str, byte_count: int) -> None:
        # In the same write transaction as enqueue. Acknowledged, cancelled and retried jobs
        # do not occupy a second slot, and historical rows still enforce exact deduplication.
        totals = self._conn.execute(
            "SELECT COUNT(*) AS all_jobs, COALESCE(SUM(LENGTH(blob)), 0) AS all_bytes, "
            "COUNT(CASE WHEN device_id = ? THEN 1 END) AS device_jobs, "
            "COALESCE(SUM(CASE WHEN device_id = ? THEN LENGTH(blob) END), 0) AS device_bytes "
            "FROM recoverable_jobs INDEXED BY idx_recoverable_pending_capacity "
            "WHERE completed_at IS NULL AND cancelled = 0",
            (device_id, device_id),
        ).fetchone()
        if (
            totals["device_jobs"] >= MAX_PENDING_JOBS_PER_DEVICE
            or totals["device_bytes"] + byte_count > MAX_PENDING_BYTES_PER_DEVICE
        ):
            raise DeliveryError("device_queue_full")
        if (
            totals["all_jobs"] >= MAX_PENDING_JOBS_TOTAL
            or totals["all_bytes"] + byte_count > MAX_PENDING_BYTES_TOTAL
        ):
            raise DeliveryError("queue_full")

    def claim_recoverable(
        self,
        executor_id: str,
        claimed_at: str,
        now_ms: int,
        lease_ms: int,
        *,
        host: str | None = None,
    ) -> dict | None:
        with self._transaction():
            row = self._conn.execute(
                "SELECT j.id, j.class, j.device_id, j.request_id, j.blob, j.created_at, j.claim_token "
                "FROM recoverable_jobs AS j JOIN devices AS d ON d.id = j.device_id "
                "WHERE j.executor_id = ? AND j.completed_at IS NULL AND j.cancelled = 0 "
                "AND d.revoked = 0 AND (j.lease_expires_at_ms IS NULL OR j.lease_expires_at_ms <= ?) "
                "ORDER BY j.id LIMIT 1",
                (executor_id, now_ms),
            ).fetchone()
            if row is None:
                return None
            claim_token = secrets.token_hex(16)
            expires_at = now_ms + lease_ms
            self._conn.execute(
                "UPDATE recoverable_jobs SET claim_token = ?, claimed_at = ?, lease_expires_at_ms = ? "
                "WHERE id = ?",
                (claim_token, claimed_at, expires_at, row["id"]),
            )
            state = "claimed" if row["claim_token"] is None else "reclaimed"
            self._audit_transition(row["class"], state, row["device_id"], row["request_id"], host)
            return dict(
                row, claim_token=claim_token, claimed_at=claimed_at, lease_expires_at_ms=expires_at
            )

    def acknowledge_recoverable(
        self,
        device_id: str,
        request_id: str,
        executor_id: str,
        claim_token: str,
        result_blob: bytes,
        completed_at: str,
        *,
        host: str | None = None,
    ) -> str | None:
        """Store the sealed result with the acknowledgment. Return the class on the first write."""
        digest = _digest(result_blob)
        with self._transaction():
            self._require_active_device(device_id)
            row = self._conn.execute(
                "SELECT id, class, claim_token, result_digest, cancelled FROM recoverable_jobs "
                "WHERE device_id = ? AND request_id = ? AND executor_id = ?",
                (device_id, request_id, executor_id),
            ).fetchone()
            if row is None:
                raise DeliveryError("unknown_request")
            if row["cancelled"] or not _claim_matches(row["claim_token"], claim_token):
                raise DeliveryError("claim_conflict")
            if row["result_digest"] is not None:
                if row["result_digest"] != digest:
                    raise DeliveryError("result_conflict")
                return None
            if len(result_blob) > MAX_RETAINED_RESULT_BYTES:
                raise DeliveryError("payload_too_large")
            self._conn.execute(
                "UPDATE recoverable_jobs SET result_blob = ?, result_digest = ?, completed_at = ?, blob = X'' "
                "WHERE device_id = ? AND request_id = ?",
                (result_blob, digest, completed_at, device_id, request_id),
            )
            self._trim_recoverable_results(keep_id=row["id"])
            self._audit_transition(row["class"], "stored", device_id, request_id, host)
            return row["class"]

    def _trim_recoverable_results(self, *, keep_id: int | None = None) -> None:
        """Discard old bodies and retain the correlation and idempotency metadata."""
        # Only the retained set plus the new acknowledgment is in this index.
        # SQLite's LENGTH on a BLOB reads its length from the record header.
        rows = self._conn.execute(
            "SELECT id, LENGTH(result_blob) AS bytes "
            "FROM recoverable_jobs INDEXED BY idx_recoverable_retained_results "
            "WHERE completed_at IS NOT NULL AND result_expired = 0 ORDER BY completed_at DESC, id DESC"
        ).fetchall()
        if keep_id is not None:
            # Give the just-acknowledged body priority, even for equal or skewed timestamps.
            rows.sort(key=lambda row: row["id"] != keep_id)
        retained = retained_bytes = 0
        expired = []
        for row in rows:
            if (
                retained == MAX_RETAINED_RESULTS
                or retained_bytes + row["bytes"] > MAX_RETAINED_RESULT_BYTES
            ):
                expired.append((row["id"],))
            else:
                retained += 1
                retained_bytes += row["bytes"]
        # The schema-2 CHECK requires non-NULL for every completed result.
        self._conn.executemany(
            "UPDATE recoverable_jobs SET result_blob = X'', result_expired = 1 WHERE id = ?",
            expired,
        )

    def refuse_recoverable(
        self,
        device_id: str,
        request_id: str,
        executor_id: str,
        claim_token: str,
        *,
        host: str | None = None,
    ) -> str | None:
        """Stop redelivery of an unreadable envelope without recording an execution result."""
        with self._transaction():
            self._require_active_device(device_id)
            row = self._conn.execute(
                "SELECT class, claim_token, result_digest, cancelled FROM recoverable_jobs "
                "WHERE device_id = ? AND request_id = ? AND executor_id = ?",
                (device_id, request_id, executor_id),
            ).fetchone()
            if row is None:
                raise DeliveryError("unknown_request")
            if not _claim_matches(row["claim_token"], claim_token):
                raise DeliveryError("claim_conflict")
            if row["result_digest"] is not None:
                raise DeliveryError("result_conflict")
            if row["cancelled"]:
                return None
            self._conn.execute(
                "UPDATE recoverable_jobs SET cancelled = 1, blob = X'' WHERE device_id = ? AND request_id = ?",
                (device_id, request_id),
            )
            self._audit_transition(row["class"], "refused", device_id, request_id, host)
            return row["class"]

    def recoverable_result(
        self, device_id: str, request_id: str, result_read_digest: bytes
    ) -> dict:
        with self._lock:
            # One query gives a consistent device and result snapshot during revocation.
            row = self._conn.execute(
                "SELECT d.revoked, j.completed_at, j.cancelled, j.result_expired, j.result_read_digest, "
                "CASE WHEN d.revoked = 0 AND j.result_expired = 0 AND j.result_read_digest = ? "
                "THEN j.result_blob END AS result_blob "
                "FROM recoverable_jobs AS j JOIN devices AS d ON j.device_id = d.id "
                "WHERE j.device_id = ? AND j.request_id = ?",
                (result_read_digest, device_id, request_id),
            ).fetchone()
            if (
                row is None
                or row["result_read_digest"] is None
                or not hmac.compare_digest(row["result_read_digest"], result_read_digest)
            ):
                raise DeliveryError("unknown_request")
            if row["revoked"]:
                raise DeliveryError("device_revoked")
            return {
                key: row[key]
                for key in ("completed_at", "cancelled", "result_expired", "result_blob")
            }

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
