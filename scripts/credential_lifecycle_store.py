"""Offline lifecycle state adapter. Construct only in a verified private directory.

Not wired to Doctor or any scheduler. The caller owns directory provenance,
permissions and ACLs. The caller must also preflight OS ACLs on the full
path and ensure no concurrent same-owner path changes. Keep it on a local filesystem with working flock and
SQLite durability guarantees. All instances use the same lock file, which
must not be removed or replaced while a dispatcher is running.
"""

from __future__ import annotations

import fcntl
import os
import sqlite3
import stat
from contextlib import contextmanager
from pathlib import Path

from credential_lifecycle_alert import Incident, Phase


class SqliteStore:
    def __init__(self, directory: Path):
        self.directory = directory
        self._connection = None
        self._binding = None

    @contextmanager
    def lock(self, binding):
        if self._connection is not None:
            raise RuntimeError("store instance already locked")
        self._validate_directory()
        lock = os.open(
            self.directory / "dispatch.lock",
            os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDWR,
            0o600,
        )
        try:
            self._validate_file(os.fstat(lock))
            fcntl.flock(lock, fcntl.LOCK_EX)
            database = self.directory / "dispatch.sqlite3"
            fd = os.open(database, os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDWR, 0o600)
            try:
                self._validate_file(os.fstat(fd))
            finally:
                os.close(fd)
            for suffix in ("-journal", "-wal", "-shm"):
                try:
                    self._validate_file(database.with_name(database.name + suffix).lstat())
                except FileNotFoundError:
                    pass
            connection = sqlite3.connect(database)
            try:
                connection.execute("PRAGMA synchronous = FULL")
                with connection:
                    connection.execute(
                        "CREATE TABLE IF NOT EXISTS incidents (binding TEXT PRIMARY KEY, "
                        "incident_id TEXT NOT NULL, phase TEXT NOT NULL, attempt INTEGER NOT NULL, "
                        "evidence_at INTEGER NOT NULL, alert_id INTEGER, recovery_id INTEGER)"
                    )
                self._binding = binding
                self._connection = connection
                yield
            finally:
                self._connection = self._binding = None
                connection.close()
        finally:
            os.close(lock)

    def _validate_directory(self):
        directory = self.directory
        if (
            not directory.is_absolute()
            or ".." in directory.parts
            or directory == Path(directory.anchor)
        ):
            raise PermissionError("lifecycle state path must name an absolute private directory")
        uid = os.geteuid()
        for parent in reversed(directory.parents):
            info = parent.lstat()
            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid not in (0, uid)
                or info.st_mode & 0o022
            ):
                raise PermissionError("lifecycle state path has an unsafe parent")
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
            raise PermissionError("lifecycle state directory must be private")

    @staticmethod
    def _validate_file(info):
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
        ):
            raise PermissionError("lifecycle state file must be private and regular")

    def _locked(self, binding):
        if self._connection is None or binding != self._binding:
            raise RuntimeError("lifecycle state accessed without the matching lock")
        return self._connection

    def load(self, binding):
        database = self._locked(binding)
        row = database.execute(
            "SELECT incident_id, phase, attempt, evidence_at, alert_id, recovery_id "
            "FROM incidents WHERE binding = ?",
            (binding,),
        ).fetchone()
        if row is None:
            return None
        incident_id, phase, attempt, evidence_at, alert_id, recovery_id = row
        return Incident(
            binding, incident_id, Phase(phase), attempt, evidence_at, alert_id, recovery_id
        )

    def save(self, incident):
        database = self._locked(incident.binding)
        with database:
            database.execute(
                "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(binding) DO UPDATE SET incident_id=excluded.incident_id, "
                "phase=excluded.phase, attempt=excluded.attempt, evidence_at=excluded.evidence_at, "
                "alert_id=excluded.alert_id, recovery_id=excluded.recovery_id",
                (
                    incident.binding,
                    incident.incident_id,
                    incident.phase.value,
                    incident.attempt,
                    incident.evidence_at,
                    incident.alert_message_id,
                    incident.recovery_message_id,
                ),
            )
