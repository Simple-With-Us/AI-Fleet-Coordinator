"""Durable, local execution receipts for authenticated Muster deliveries.

This module stores only identity bindings, digests and opaque signed, sealed results.
It does not verify signatures, decrypt messages, contact the hub or invoke a helper.
See DELIVERY.md for the executor contract.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import sqlite3
import stat
import time
from contextlib import AbstractContextManager, closing, contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable

_DB_NAME = "delivery.sqlite3"
_APPLICATION_ID = 0x4D44524C
_SCHEMA_VERSION = 1
_MAX_SEALED_BYTES = 4 * 1024 * 1024
_DEFAULT_HUB_BODY_BYTES = 4 * 1024 * 1024
# ACK JSON has fixed fields and an executor ID of at most 128 characters, which
# can take up to 12 bytes each when escaped. Reserve space before base64 encoding.
_ACK_JSON_OVERHEAD_BYTES = 2 * 1024
_NONCE = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")

_SCHEMA = """
CREATE TABLE receipts (
    issuer TEXT NOT NULL,
    request_nonce TEXT NOT NULL,
    approval_nonce TEXT NOT NULL UNIQUE,
    approval_digest TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    request_digest TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('accepted', 'quarantined', 'expired', 'result')),
    sealed_result BLOB,
    PRIMARY KEY (issuer, request_nonce),
    CHECK ((sealed_result IS NOT NULL) = (state = 'result'))
)
"""


@dataclass(frozen=True, repr=False)
class VerifiedBinding:
    """Values from an already authenticated, cross-checked request and approval."""

    issuer: str
    request_nonce: str
    approval_nonce: str
    approval_digest: str
    expires_at: int


class ReceiptState(str, Enum):
    BUSY = "busy"
    MISSING = "missing"
    CONFLICT = "binding_conflict"
    REVOKED = "revoked"
    EXPIRED = "expired"
    CLOCK_UNSAFE = "clock_unsafe"
    QUARANTINED = "quarantined"
    RESULT_TOO_LARGE = "result_too_large"
    AVAILABLE = "available"


@dataclass(frozen=True)
class Receipt:
    state: ReceiptState
    sealed_result: bytes | None = field(default=None, repr=False)


class ReceiptStoreError(Exception):
    """The executor cannot safely use its durable receipt store."""


# The caller's guard must synchronize trust changes with execution, not just read a cached flag.
AuthorizationGuard = Callable[[VerifiedBinding], AbstractContextManager[bool]]


def _validate(binding: VerifiedBinding, sealed_request: bytes) -> None:
    if not isinstance(binding, VerifiedBinding):
        raise ValueError("a verified binding is required")
    for pattern, value in (
        (_DIGEST, binding.issuer), (_NONCE, binding.request_nonce),
        (_NONCE, binding.approval_nonce), (_DIGEST, binding.approval_digest),
    ):
        if not isinstance(value, str) or pattern.fullmatch(value) is None:
            raise ValueError("invalid receipt binding")
    if binding.request_nonce == binding.approval_nonce:
        raise ValueError("invalid receipt binding")
    if type(binding.expires_at) is not int or not 0 < binding.expires_at < 2**53:
        raise ValueError("invalid receipt expiry")
    if not _valid_sealed_bytes(sealed_request):
        raise ValueError("invalid sealed request")


def _valid_sealed_bytes(blob: object) -> bool:
    return type(blob) is bytes and 0 < len(blob) <= _MAX_SEALED_BYTES


class DeliveryLedger:
    """One receipt ledger per executor identity, backed by an owner-only directory."""

    def __init__(
        self, directory: str | os.PathLike, *, clock: Callable[[], float] = time.time,
        hub_max_body_bytes: int = _DEFAULT_HUB_BODY_BYTES,
    ):
        self._directory = Path(directory)
        if not self._directory.is_absolute():
            raise ValueError("receipt directory must be absolute")
        if type(hub_max_body_bytes) is not int or hub_max_body_bytes < _ACK_JSON_OVERHEAD_BYTES + 4:
            raise ValueError("Hub body limit cannot carry a sealed result")
        self._clock = clock
        self._max_sealed_result_bytes = min(
            _MAX_SEALED_BYTES, 3 * ((hub_max_body_bytes - _ACK_JSON_OVERHEAD_BYTES) // 4),
        )

    @property
    def max_sealed_result_bytes(self) -> int:
        """Maximum opaque result size before base64 and acknowledgment JSON."""
        return self._max_sealed_result_bytes

    def initialize(self) -> None:
        """Provision a new ledger explicitly. Existing storage is never replaced."""
        with self._directory_lock() as fd:
            if fd is None:
                raise ReceiptStoreError("receipt store is busy")
            try:
                file_fd = os.open(
                    _DB_NAME, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
                    0o600, dir_fd=fd,
                )
                try:
                    os.fchmod(file_fd, 0o600)
                    with closing(self._connect(fd)) as db:
                        db.execute("BEGIN IMMEDIATE")
                        db.execute(_SCHEMA)
                        db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
                        db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
                        db.execute("COMMIT")
                    # Publish durability of the initialized file before its directory entry.
                    # Sync the descriptor returned by the exclusive creation, without reopening it.
                    os.fsync(file_fd)
                    os.fsync(fd)
                finally:
                    os.close(file_fd)
            except (OSError, sqlite3.Error) as exc:
                if isinstance(exc, FileExistsError):
                    raise ReceiptStoreError("receipt store already exists") from None
                raise ReceiptStoreError("receipt store initialization failed") from None

    @contextmanager
    def _directory_lock(self):
        try:
            fd = os.open(self._directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            raise ReceiptStoreError("receipt directory is unavailable") from None
        try:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ReceiptStoreError("receipt directory must be owned and private")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield None
            except OSError:
                raise ReceiptStoreError("receipt lock is unavailable") from None
            else:
                yield fd
        finally:
            os.close(fd)

    def _connect(self, directory_fd: int) -> sqlite3.Connection:
        try:
            info = os.stat(_DB_NAME, dir_fd=directory_fd, follow_symlinks=False)
        except OSError:
            raise ReceiptStoreError("receipt database is unavailable") from None
        if (
            not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
        ):
            raise ReceiptStoreError("receipt database must be an owned private file")
        path = (self._directory / _DB_NAME).as_uri()
        db = sqlite3.connect(f"{path}?mode=rw", uri=True, isolation_level=None, timeout=0)
        try:
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                raise ReceiptStoreError("unexpected receipt database journal mode")
            # EXTRA retains SQLite's FULL commit sync and, in DELETE mode, also syncs
            # the directory after SQLite unlinks the rollback journal. Ordinary receipt
            # writes rely on SQLite's transaction boundaries and this connection setting.
            db.execute("PRAGMA synchronous = EXTRA")
            if db.execute("PRAGMA synchronous").fetchone()[0] != 3:
                raise ReceiptStoreError("receipt database could not enable durable commits")
        except BaseException:
            db.close()
            raise
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def _database(self):
        with self._directory_lock() as fd:
            if fd is None:
                yield None
                return
            try:
                with closing(self._connect(fd)) as db:
                    if (
                        db.execute("PRAGMA application_id").fetchone()[0] != _APPLICATION_ID
                        or db.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA_VERSION
                    ):
                        raise ReceiptStoreError("unknown receipt database format")
                    yield db
            except sqlite3.Error:
                raise ReceiptStoreError("receipt database is unavailable") from None

    def execute_once(
        self, binding: VerifiedBinding, sealed_request: bytes, authorize: AuthorizationGuard,
        execute: Callable[[], bytes],
    ) -> Receipt:
        """Persist first acceptance, then invoke a synchronous callback exactly once at most."""
        return self._access(binding, sealed_request, authorize, execute=execute)

    def lookup(
        self, binding: VerifiedBinding, sealed_request: bytes, authorize: AuthorizationGuard,
    ) -> Receipt:
        """Recover a matching result or quarantine a prior interrupted acceptance."""
        return self._access(binding, sealed_request, authorize)

    def record_reconciled_result(
        self, binding: VerifiedBinding, sealed_request: bytes, authorize: AuthorizationGuard,
        sealed_result: bytes,
    ) -> Receipt:
        """Store a caller-verified result for a quarantined request, without executing it."""
        if not self._valid_result(sealed_result):
            raise ValueError("invalid sealed result")
        return self._access(binding, sealed_request, authorize, reconciled_result=sealed_result)

    def _access(
        self, binding: VerifiedBinding, sealed_request: bytes, authorize: AuthorizationGuard, *,
        execute: Callable[[], bytes] | None = None, reconciled_result: bytes | None = None,
    ) -> Receipt:
        _validate(binding, sealed_request)
        key = (binding.issuer, binding.request_nonce)
        identity = (*key, binding.approval_nonce, binding.approval_digest, binding.expires_at,
                    hashlib.sha256(sealed_request).hexdigest())
        with self._database() as db:
            if db is None:
                return Receipt(ReceiptState.BUSY)
            with authorize(binding) as allowed:
                if allowed is not True:
                    return Receipt(ReceiptState.REVOKED)
                rows = db.execute(
                    "SELECT issuer, request_nonce, approval_nonce, approval_digest, expires_at, "
                    "request_digest, state, sealed_result FROM receipts "
                    "WHERE (issuer = ? AND request_nonce = ?) OR approval_nonce = ?",
                    (*key, binding.approval_nonce),
                ).fetchall()
                if rows:
                    if len(rows) != 1 or tuple(rows[0])[:6] != identity:
                        return Receipt(ReceiptState.CONFLICT)
                    return self._existing(db, key, rows[0], reconciled_result)
                if execute is None:
                    return Receipt(ReceiptState.MISSING)
                refused = self._clock_refusal(binding.expires_at)
                if refused is ReceiptState.CLOCK_UNSAFE:
                    return Receipt(refused)
                state = "expired" if refused is ReceiptState.EXPIRED else "accepted"
                # Autocommit persists acceptance before effects, or remembers expiry if the
                # clock later moves backward. The directory lock excludes competing executors.
                db.execute(
                    "INSERT INTO receipts (issuer, request_nonce, approval_nonce, approval_digest, "
                    "expires_at, request_digest, state) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (*identity, state),
                )
                if refused is not None:
                    return Receipt(refused)
                return self._execute_accepted(db, key, binding.expires_at, execute)

    def _clock_refusal(self, expires_at: int) -> ReceiptState | None:
        now = self._clock()
        if type(now) not in (int, float) or not 0 < now < 2**53:
            return ReceiptState.CLOCK_UNSAFE
        if now > expires_at:
            return ReceiptState.EXPIRED
        return None

    def _execute_accepted(self, db, key, expires_at, execute) -> Receipt:
        # A slow durable commit can use the last of the signed approval's window.
        refused = self._clock_refusal(expires_at)
        if refused is not None:
            state = "expired" if refused is ReceiptState.EXPIRED else "quarantined"
            self._set_state(db, key, state)
            return Receipt(refused)
        try:
            sealed = execute()
        except Exception:
            # Callback errors may contain private detail. They never enter receipts or logs.
            sealed = None
        if not self._valid_result(sealed):
            self._set_state(db, key, "quarantined")
            return Receipt(ReceiptState.QUARANTINED)
        self._set_state(db, key, "result", sealed)
        return Receipt(ReceiptState.AVAILABLE, sealed)

    def _existing(self, db, key, row, reconciled_result) -> Receipt:
        if row["state"] == "result":
            existing = row["sealed_result"]
            if reconciled_result is not None and reconciled_result != existing:
                return Receipt(ReceiptState.CONFLICT)
            if not self._valid_result(existing):
                # The receipt may predate this limit or come from a larger Hub. Preserve it.
                return Receipt(ReceiptState.RESULT_TOO_LARGE)
            return Receipt(ReceiptState.AVAILABLE, existing)
        if row["state"] == "expired":
            return Receipt(ReceiptState.EXPIRED)
        if reconciled_result is not None:
            self._set_state(db, key, "result", reconciled_result)
            return Receipt(ReceiptState.AVAILABLE, reconciled_result)
        if row["state"] == "accepted":
            self._set_state(db, key, "quarantined")
        return Receipt(ReceiptState.QUARANTINED)

    def _valid_result(self, blob: object) -> bool:
        return type(blob) is bytes and 0 < len(blob) <= self._max_sealed_result_bytes

    @staticmethod
    def _set_state(db, key, state, result=None) -> None:
        db.execute(
            "UPDATE receipts SET state = ?, sealed_result = ? WHERE issuer = ? AND request_nonce = ?",
            (state, result, *key),
        )
