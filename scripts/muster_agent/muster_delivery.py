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
import secrets
import sqlite3
import stat
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, closing, contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

_DB_NAME = "delivery.sqlite3"
_INIT_NAME = re.compile(r"\.delivery-init-[0-9a-f]{32}\.sqlite3(?:-journal)?")
_APPLICATION_ID = 0x4D44524C
_SCHEMA_VERSION = 2
_MAX_STORED_RESULT_BYTES = 4 * 1024 * 1024
_DEFAULT_HUB_BODY_BYTES = 4 * 1024 * 1024
_MAX_HUB_BODY_BYTES = 64 * 1024 * 1024
# Enqueue and ACK have bounded metadata, including a 128-character executor ID
# that can take 12 bytes per character when escaped. Reserve space before base64.
_WIRE_JSON_OVERHEAD_BYTES = 2 * 1024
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
    state TEXT NOT NULL CHECK (state IN ('accepted', 'quarantined', 'expired', 'result', 'retryable')),
    sealed_result BLOB,
    outcome TEXT,
    PRIMARY KEY (issuer, request_nonce),
    CHECK ((sealed_result IS NOT NULL) = (state = 'result')),
    CHECK (
        (state = 'result' AND (outcome IS NULL OR outcome IN ('ok', 'refused', 'unknown')))
        OR (state = 'quarantined' AND outcome IS 'unknown')
        OR (state = 'retryable' AND outcome IS 'retryable')
        OR (state IN ('accepted', 'expired') AND outcome IS NULL)
    )
)
"""


def _upgrade_v1(db: sqlite3.Connection) -> None:
    # Version 1 sealed outcomes were opaque and unclassified. Preserve the bytes and
    # terminal replay barrier. Only the trust layer can determine the signed outcome.
    db.execute("BEGIN IMMEDIATE")
    db.execute("ALTER TABLE receipts RENAME TO receipts_v1")
    db.execute(_SCHEMA)
    db.execute(
        "INSERT INTO receipts (issuer, request_nonce, approval_nonce, approval_digest, expires_at, "
        "request_digest, state, sealed_result, outcome) SELECT issuer, request_nonce, approval_nonce, "
        "approval_digest, expires_at, request_digest, state, sealed_result, "
        "CASE WHEN state = 'quarantined' THEN 'unknown' END FROM receipts_v1"
    )
    db.execute("DROP TABLE receipts_v1")
    db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
    db.execute("COMMIT")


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
    RETRYABLE = "retryable"
    REQUEST_TOO_LARGE = "request_too_large"
    RESULT_TOO_LARGE = "result_too_large"
    AVAILABLE = "available"


class ExecutionOutcome(str, Enum):
    OK = "ok"
    REFUSED = "refused"
    # The verified executor can prove the attempt made no effect. No other outcome can retry.
    RETRYABLE = "retryable"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ExecutionResult:
    """An authoritative callback outcome and its optional sealed report.

    OK and REFUSED require nonempty signed and sealed bytes. UNKNOWN can include
    those bytes or omit them. RETRYABLE requires no bytes and means the host proved
    no effect. The adapter verifies the report's authority before returning it.
    """

    outcome: ExecutionOutcome
    sealed_result: bytes | None = field(default=None, repr=False)


class ResultValidationError(str, Enum):
    INVALID_CALLBACK_RESULT = "invalid_callback_result"
    MISSING_SEALED_RESULT = "missing_sealed_result"
    INVALID_SEALED_RESULT = "invalid_sealed_result"
    UNEXPECTED_SEALED_RESULT = "unexpected_sealed_result"


@dataclass(frozen=True)
class Receipt:
    state: ReceiptState
    sealed_result: bytes | None = field(default=None, repr=False)
    outcome: ExecutionOutcome | None = None
    # The validation error describes this callback return. The durable record keeps UNKNOWN.
    validation_error: ResultValidationError | None = None


class ReceiptStoreError(Exception):
    """The executor cannot safely use its durable receipt store."""


# The caller's guard must synchronize trust changes with execution, not just read a cached flag.
AuthorizationGuard = Callable[[VerifiedBinding], AbstractContextManager[bool]]


def _validate(binding: VerifiedBinding, sealed_request: bytes) -> None:
    if not isinstance(binding, VerifiedBinding):
        raise ValueError("a verified binding is required")  # noqa: TRY004 - preserve invalid binding errors
    for pattern, value in (
        (_DIGEST, binding.issuer),
        (_NONCE, binding.request_nonce),
        (_NONCE, binding.approval_nonce),
        (_DIGEST, binding.approval_digest),
    ):
        if not isinstance(value, str) or pattern.fullmatch(value) is None:
            raise ValueError("invalid receipt binding")
    if binding.request_nonce == binding.approval_nonce:
        raise ValueError("invalid receipt binding")
    if type(binding.expires_at) is not int or not 0 < binding.expires_at < 2**53:
        raise ValueError("invalid receipt expiry")
    # This is the protocol-wide bound. New execution has a separate bound based on
    # the configured Hub, so a previously accepted request can still be looked up.
    if (
        type(sealed_request) is not bytes
        or not 0 < len(sealed_request) <= _MAX_HUB_BODY_BYTES * 3 // 4
    ):
        raise ValueError("invalid sealed request")


class DeliveryLedger:
    """One receipt ledger per executor identity, backed by an owner-only directory."""

    def __init__(
        self,
        directory: str | os.PathLike,
        *,
        clock: Callable[[], float] = time.time,
        hub_max_body_bytes: int = _DEFAULT_HUB_BODY_BYTES,
    ):
        self._directory = Path(directory)
        if not self._directory.is_absolute():
            raise ValueError("receipt directory must be absolute")
        if (
            type(hub_max_body_bytes) is not int
            or not _WIRE_JSON_OVERHEAD_BYTES + 4 <= hub_max_body_bytes <= _MAX_HUB_BODY_BYTES
        ):
            raise ValueError("Hub body limit is outside the supported range")
        self._clock = clock
        self._max_sealed_wire_bytes = 3 * ((hub_max_body_bytes - _WIRE_JSON_OVERHEAD_BYTES) // 4)

    @property
    def max_sealed_request_bytes(self) -> int:
        """Maximum opaque request size before base64 and submission JSON."""
        return self._max_sealed_wire_bytes

    @property
    def max_sealed_result_bytes(self) -> int:
        """Maximum opaque result size before base64 and acknowledgment JSON."""
        return min(_MAX_STORED_RESULT_BYTES, self._max_sealed_wire_bytes)

    def initialize(self) -> None:
        """Provision a new ledger explicitly. Existing storage is never replaced."""
        with self._directory_lock() as fd:
            if fd is None:
                raise ReceiptStoreError("receipt store is busy")
            try:
                self._discard_initializers(fd)
                try:
                    os.stat(_DB_NAME, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise ReceiptStoreError("receipt store already exists")
                name = f".delivery-init-{secrets.token_hex(16)}.sqlite3"
                file_fd = os.open(
                    name,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
                    0o600,
                    dir_fd=fd,
                )
                try:
                    os.fchmod(file_fd, 0o600)
                    with closing(self._connect(fd, name)) as db:
                        db.execute("BEGIN IMMEDIATE")
                        db.execute(_SCHEMA)
                        db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
                        db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
                        db.execute("COMMIT")
                    # Publish an already initialized inode without replacing an existing name.
                    os.fsync(file_fd)
                    os.link(name, _DB_NAME, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                finally:
                    os.close(file_fd)
                    self._discard_initializers(fd)
            except (OSError, sqlite3.Error) as exc:
                if isinstance(exc, FileExistsError):
                    raise ReceiptStoreError("receipt store already exists") from None
                raise ReceiptStoreError("receipt store initialization failed") from None

    @staticmethod
    def _discard_initializers(fd: int) -> None:
        """Sweep private initialization artifacts under the directory's kernel lock."""
        try:
            published = os.stat(_DB_NAME, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            published = None
        removed = False
        for name in os.listdir(fd):
            if not _INIT_NAME.fullmatch(name):
                continue
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                continue
            # A crash after link and before unlink leaves two names for the published inode.
            # Do not touch the final name or any other multiply-linked file.
            same_as_published = published is not None and os.path.samestat(info, published)
            if info.st_nlink == 1 or (
                info.st_nlink == 2 and same_as_published and name.endswith(".sqlite3")
            ):
                os.unlink(name, dir_fd=fd)
                removed = True
        if removed:
            os.fsync(fd)

    @contextmanager
    def _directory_lock(self):
        try:
            fd = os.open(
                self._directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            )
        except OSError:
            raise ReceiptStoreError("receipt directory is unavailable") from None
        try:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ReceiptStoreError("receipt directory must be owned and private")
            try:
                # The kernel releases this lock on process death. A lock-directory marker
                # would survive SIGKILL and would need a separate, unsafe takeover decision.
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield None
            except OSError:
                raise ReceiptStoreError("receipt lock is unavailable") from None
            else:
                yield fd
        finally:
            os.close(fd)

    def _connect(self, directory_fd: int, name: str = _DB_NAME) -> sqlite3.Connection:
        try:
            info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        except OSError:
            raise ReceiptStoreError("receipt database is unavailable") from None
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
        ):
            raise ReceiptStoreError("receipt database must be an owned private file")
        path = (self._directory / name).as_uri()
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
                self._discard_initializers(fd)
                with closing(self._connect(fd)) as db:
                    if db.execute("PRAGMA application_id").fetchone()[0] != _APPLICATION_ID:
                        raise ReceiptStoreError("unknown receipt database format")
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                    if version == 1:
                        _upgrade_v1(db)
                    elif version != _SCHEMA_VERSION:
                        raise ReceiptStoreError("unknown receipt database format")
                    yield db
            except (OSError, sqlite3.Error):
                raise ReceiptStoreError("receipt database is unavailable") from None

    def execute_once(
        self,
        binding: VerifiedBinding,
        sealed_request: bytes,
        authorize: AuthorizationGuard,
        execute: Callable[[], ExecutionResult],
    ) -> Receipt:
        """Persist admission before execution. Only a proven no-effect attempt can retry.

        A malformed callback result returns a quarantine receipt with a validation error.
        Later lookups retain the quarantined outcome without that call's validation error.
        """
        return self._access(binding, sealed_request, authorize, execute=execute)

    def lookup(
        self,
        binding: VerifiedBinding,
        sealed_request: bytes,
        authorize: AuthorizationGuard,
    ) -> Receipt:
        """Recover a matching result or quarantine a prior interrupted acceptance."""
        return self._access(binding, sealed_request, authorize)

    def record_reconciled_result(
        self,
        binding: VerifiedBinding,
        sealed_request: bytes,
        authorize: AuthorizationGuard,
        result: ExecutionResult,
    ) -> Receipt:
        """Store a caller-verified result for a quarantined request, without executing it."""
        if self._execution_result_error(result) is not None or result.sealed_result is None:
            raise ValueError("invalid sealed reconciliation result")
        return self._access(binding, sealed_request, authorize, reconciled_result=result)

    def _access(
        self,
        binding: VerifiedBinding,
        sealed_request: bytes,
        authorize: AuthorizationGuard,
        *,
        execute: Callable[[], ExecutionResult] | None = None,
        reconciled_result: ExecutionResult | None = None,
    ) -> Receipt:
        _validate(binding, sealed_request)
        key = (binding.issuer, binding.request_nonce)
        identity = (
            *key,
            binding.approval_nonce,
            binding.approval_digest,
            binding.expires_at,
            hashlib.sha256(sealed_request).hexdigest(),
        )
        request_fits = len(sealed_request) <= self.max_sealed_request_bytes
        with self._database() as db:
            if db is None:
                return Receipt(ReceiptState.BUSY)
            with authorize(binding) as allowed:
                if allowed is not True:
                    return Receipt(ReceiptState.REVOKED)
                rows = db.execute(
                    "SELECT issuer, request_nonce, approval_nonce, approval_digest, expires_at, "
                    "request_digest, state, sealed_result, outcome FROM receipts "
                    "WHERE (issuer = ? AND request_nonce = ?) OR approval_nonce = ?",
                    (*key, binding.approval_nonce),
                ).fetchall()
                if rows:
                    if len(rows) != 1 or tuple(rows[0])[:6] != identity:
                        return Receipt(ReceiptState.CONFLICT)
                    return self._existing(
                        db, key, rows[0], reconciled_result, execute, request_fits
                    )
                if execute is None:
                    return Receipt(ReceiptState.MISSING)
                if not request_fits:
                    return Receipt(ReceiptState.REQUEST_TOO_LARGE)
                refused = self._clock_refusal(binding.expires_at)
                if refused is ReceiptState.CLOCK_UNSAFE:
                    # This binding has no accepted attempt or recorded outcome yet.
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
        if now >= expires_at:
            return ReceiptState.EXPIRED
        return None

    def _execute_accepted(self, db, key, expires_at, execute) -> Receipt:
        # A slow durable commit can use the last of the signed approval's window.
        refused = self._clock_refusal(expires_at)
        if refused is not None:
            if refused is ReceiptState.EXPIRED:
                self._set_state(db, key, "expired")
                return Receipt(refused)
            # The callback has not started. Persist that proof before releasing the lock.
            self._set_state(db, key, "retryable", outcome=ExecutionOutcome.RETRYABLE)
            return Receipt(refused, outcome=ExecutionOutcome.RETRYABLE)
        try:
            result = execute()
        except Exception:  # noqa: BLE001 - any callback exception can follow a side effect
            # Callback errors may contain private detail. They never enter receipts or logs.
            result = ExecutionResult(ExecutionOutcome.UNKNOWN)
        validation_error = self._execution_result_error(result)
        if validation_error is not None:
            self._set_state(db, key, "quarantined", outcome=ExecutionOutcome.UNKNOWN)
            return Receipt(
                ReceiptState.QUARANTINED,
                outcome=ExecutionOutcome.UNKNOWN,
                validation_error=validation_error,
            )
        return self._store_execution_result(db, key, result)

    def _existing(self, db, key, row, reconciled_result, execute, request_fits) -> Receipt:
        if row["state"] == "result":
            existing = row["sealed_result"]
            outcome = ExecutionOutcome(row["outcome"]) if row["outcome"] is not None else None
            if reconciled_result is not None and (
                reconciled_result.sealed_result != existing
                or (outcome is not None and reconciled_result.outcome is not outcome)
            ):
                return Receipt(ReceiptState.CONFLICT)
            if not self._valid_result(existing):
                # The receipt may predate this limit or come from a larger Hub. Preserve it.
                return Receipt(ReceiptState.RESULT_TOO_LARGE, outcome=outcome)
            return Receipt(ReceiptState.AVAILABLE, existing, outcome)
        if row["state"] == "expired":
            return Receipt(ReceiptState.EXPIRED)
        if row["state"] == "retryable":
            if reconciled_result is not None:
                return Receipt(ReceiptState.CONFLICT)
            if execute is None:
                return Receipt(ReceiptState.RETRYABLE, outcome=ExecutionOutcome.RETRYABLE)
            if not request_fits:
                return Receipt(ReceiptState.REQUEST_TOO_LARGE)
            refused = self._clock_refusal(row["expires_at"])
            if refused is ReceiptState.CLOCK_UNSAFE:
                # The exact prior attempt already carries durable proof of no effect.
                return Receipt(refused, outcome=ExecutionOutcome.RETRYABLE)
            if refused is ReceiptState.EXPIRED:
                self._set_state(db, key, "expired")
                return Receipt(refused)
            self._set_state(db, key, "accepted")
            return self._execute_accepted(db, key, row["expires_at"], execute)
        if reconciled_result is not None:
            return self._store_execution_result(db, key, reconciled_result)
        if row["state"] == "accepted":
            self._set_state(db, key, "quarantined", outcome=ExecutionOutcome.UNKNOWN)
        return Receipt(ReceiptState.QUARANTINED, outcome=ExecutionOutcome.UNKNOWN)

    def _store_execution_result(self, db, key, result: ExecutionResult) -> Receipt:
        if result.outcome is ExecutionOutcome.RETRYABLE:
            self._set_state(db, key, "retryable", outcome=result.outcome)
            return Receipt(ReceiptState.RETRYABLE, outcome=result.outcome)
        if result.sealed_result is None:
            self._set_state(db, key, "quarantined", outcome=result.outcome)
            return Receipt(ReceiptState.QUARANTINED, outcome=result.outcome)
        self._set_state(db, key, "result", result.sealed_result, result.outcome)
        return Receipt(ReceiptState.AVAILABLE, result.sealed_result, result.outcome)

    def _execution_result_error(self, result: object) -> ResultValidationError | None:
        if not isinstance(result, ExecutionResult) or not isinstance(
            result.outcome, ExecutionOutcome
        ):
            return ResultValidationError.INVALID_CALLBACK_RESULT
        if result.outcome is ExecutionOutcome.RETRYABLE:
            return (
                None
                if result.sealed_result is None
                else ResultValidationError.UNEXPECTED_SEALED_RESULT
            )
        if result.sealed_result is None:
            return (
                None
                if result.outcome is ExecutionOutcome.UNKNOWN
                else ResultValidationError.MISSING_SEALED_RESULT
            )
        return (
            None
            if self._valid_result(result.sealed_result)
            else ResultValidationError.INVALID_SEALED_RESULT
        )

    def _valid_result(self, blob: object) -> bool:
        return type(blob) is bytes and 0 < len(blob) <= self.max_sealed_result_bytes

    @staticmethod
    def _set_state(db, key, state, result=None, outcome=None) -> None:
        db.execute(
            "UPDATE receipts SET state = ?, sealed_result = ?, outcome = ? WHERE issuer = ? AND request_nonce = ?",
            (state, result, outcome.value if outcome is not None else None, *key),
        )
