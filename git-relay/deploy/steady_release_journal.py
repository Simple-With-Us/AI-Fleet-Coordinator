"""Private atomic state and one-shot invocation claim for the Relay controller.

This is source-only. The controller holds a separate deployment lock for the
whole transaction and holds this short-lived journal lock only around individual
record changes. The privileged fixed launcher claims only an invocation the
controller already prepared after independently establishing a safe start
boundary. This module does not call systemd or supply arming authority.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import stat
import tempfile
from dataclasses import asdict, fields, replace
from pathlib import Path

from main_release_plan import Refused, _fixed_hex
from steady_release_state import ProcessIdentity, ReleaseState

_RECORD_LIMIT = 4_096
_FIELDS = {f.name for f in fields(ReleaseState)}
_PROC_FIELDS = {f.name for f in fields(ProcessIdentity)}


def _hex_or_none(value, digits):
    return value is None or _fixed_hex(value, digits)


def _validate(state):
    if (
        type(state) is not ReleaseState
        or not _fixed_hex(state.active, 64)
        or not _hex_or_none(state.candidate, 64)
        or not _hex_or_none(state.transaction, 32)
        or not _hex_or_none(state.candidate_invocation, 32)
        or not _hex_or_none(state.restore_invocation, 32)
    ):
        raise Refused("relay-release-journal-invalid")
    if state.phase == "qualified":
        if state != ReleaseState(active=state.active):
            raise Refused("relay-release-journal-invalid")
        return state
    if state.phase == "restored-hold":
        if not state.transaction or state != ReleaseState(
            active=state.active, phase=state.phase, transaction=state.transaction
        ):
            raise Refused("relay-release-journal-invalid")
        return state
    process = state.old_process
    if (
        state.phase
        not in {"candidate-ready", "candidate-started", "restore-ready", "restore-started"}
        or not state.transaction
        or not state.candidate
        or state.candidate == state.active
        or not isinstance(process, ProcessIdentity)
        or not process.valid()
        or process.inventory != state.active
        or process.invocation_id in {state.candidate_invocation, state.restore_invocation}
        or state.restore_invocation is not None
        and state.restore_invocation == state.candidate_invocation
        or state.phase == "candidate-ready"
        and state.candidate_invocation is not None
        or state.phase == "candidate-started"
        and state.candidate_invocation is None
        or (state.phase == "restore-started") != (state.restore_invocation is not None)
    ):
        raise Refused("relay-release-journal-invalid")
    return state


def _require_transition(old, new):
    if old.phase == "qualified" and new.phase == "candidate-ready" and new.active == old.active:
        return
    if old.phase == "candidate-ready" and new == replace(
        old, phase="candidate-started", candidate_invocation=new.candidate_invocation
    ):
        return
    if old.phase == "candidate-started" and new == ReleaseState(active=old.candidate):
        return
    if old.phase in {"candidate-ready", "candidate-started"} and new == replace(
        old, phase="restore-ready"
    ):
        return
    if old.phase == "restore-ready" and new == replace(
        old, phase="restore-started", restore_invocation=new.restore_invocation
    ):
        return
    if old.phase == "restore-started" and new == ReleaseState(
        active=old.active, phase="restored-hold", transaction=old.transaction
    ):
        return
    if old.phase == "candidate-ready" and new == ReleaseState(active=old.active):
        return
    if old.phase == "restore-started" and new == replace(
        old, phase="restore-ready", restore_invocation=None
    ):
        return
    if old.phase == "restored-hold" and new == ReleaseState(active=old.active):
        return
    raise Refused("relay-release-journal-transition-invalid")


def _from_json(raw):
    try:
        value = json.loads(raw)
        if not isinstance(value, dict) or set(value) != _FIELDS:
            raise ValueError
        process = value["old_process"]
        if process is not None:
            if not isinstance(process, dict) or set(process) != _PROC_FIELDS:
                raise ValueError
            value["old_process"] = ProcessIdentity(**process)
        return _validate(ReleaseState(**value))
    except (TypeError, ValueError, UnicodeError) as exc:
        raise Refused("relay-release-journal-invalid") from exc


class ReleaseJournal:
    """Root-owned, single-record journal, separate from the Relay service's state."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / "release-state.json"
        self.uid = os.geteuid()
        self._held = False

    def _require_directory(self):
        try:
            row = self.directory.lstat()
        except OSError:
            raise Refused("relay-release-journal-directory-unqualified") from None
        if (
            not self.directory.is_absolute()
            or ".." in self.directory.parts
            or not stat.S_ISDIR(row.st_mode)
            or row.st_uid != self.uid
            or stat.S_IMODE(row.st_mode) != 0o700
        ):
            raise Refused("relay-release-journal-directory-unqualified")

    def _open_private(self, path, flags):
        fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        row = os.fstat(fd)
        if (
            not stat.S_ISREG(row.st_mode)
            or row.st_uid != self.uid
            or row.st_nlink != 1
            or stat.S_IMODE(row.st_mode) != 0o600
        ):
            os.close(fd)
            raise Refused("relay-release-journal-file-unqualified")
        return fd

    @contextlib.contextmanager
    def locked(self):
        self._require_directory()
        if self._held:
            raise Refused("relay-release-journal-already-locked")
        try:
            fd = self._open_private(self.directory / "journal.lock", os.O_RDWR | os.O_CREAT)
        except OSError:
            raise Refused("relay-release-journal-unavailable") from None
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Refused("relay-release-journal-busy") from exc
            self._held = True
            yield self
        finally:
            self._held = False
            os.close(fd)

    def load(self):
        self._require_directory()
        try:
            fd = self._open_private(self.path, os.O_RDONLY)
            with os.fdopen(fd, "rb") as stream:
                raw = stream.read(_RECORD_LIMIT + 1)
        except OSError as exc:
            raise Refused("relay-release-journal-unavailable") from exc
        if len(raw) > _RECORD_LIMIT:
            raise Refused("relay-release-journal-invalid")
        return _from_json(raw)

    def replace(self, expected, new):
        if self._held is not True:
            raise Refused("relay-release-journal-lock-required")
        _validate(new)
        if expected is None:
            if os.path.lexists(self.path) or new.phase != "qualified":
                raise Refused("relay-release-journal-already-initialized")
        elif self.load() != expected:
            raise Refused("relay-release-journal-changed")
        else:
            _require_transition(expected, new)
        raw = json.dumps(asdict(new), separators=(",", ":"), sort_keys=True).encode()
        name = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=self.directory, prefix=".release-", delete=False
            ) as stream:
                name = stream.name
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
            fd = os.open(self.directory, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            if name is not None:
                Path(name).unlink(missing_ok=True)
        return new
