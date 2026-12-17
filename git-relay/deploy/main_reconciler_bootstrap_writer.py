"""Constrained production writer for the Relay bootstrap transaction.

The writer is source-only in this review and is tested against a temporary
synthetic root.  It has no general-purpose root route: the service unit,
generation labels and installed file paths are fixed, and every file must match
an exact reviewed manifest before any write.  A failure restores the prior
files/generations and reloads systemd when recovery needs it.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

from host_generation_guard import BASELINE, CANDIDATE, HostGenerationGuard
from main_reconciler_bootstrap import DROP_IN_PATH, SERVICE_PATH, TIMER_PATH
from main_reconciler_runtime import UNIT
from main_release_plan import Refused

_GENERATION_ROOT = "/var/lib/git-relay/generation"
_FIXED_FILES = frozenset({DROP_IN_PATH, SERVICE_PATH, TIMER_PATH})
_LABELS = frozenset({BASELINE, CANDIDATE})


def _fixed_relative(path):
    if path not in _FIXED_FILES:
        raise Refused("bootstrap-path-not-fixed")
    return Path(path.lstrip("/"))


def _validate_file_manifest(files):
    if not isinstance(files, dict) or set(files) != _FIXED_FILES:
        raise Refused("bootstrap-manifest-not-exact")
    validated = {}
    for path, row in files.items():
        relative = _fixed_relative(path)
        if (
            not isinstance(row, dict)
            or set(row) != {"sha256", "mode", "content"}
            or not isinstance(row["content"], bytes)
            or hashlib.sha256(row["content"]).hexdigest() != row["sha256"]
            or row["mode"] not in {"100644", "100600"}
        ):
            raise Refused("bootstrap-file-manifest-refused")
        validated[relative] = row
    return validated


def _safe_dir(path):
    if path.is_symlink() or not path.is_dir():
        raise Refused("bootstrap-parent-refused")
    for parent in [path, *path.parents]:
        if parent == parent.parent:
            break
        if parent.is_symlink() or not parent.is_dir():
            raise Refused("bootstrap-parent-refused")


def _ensure_dir(path):
    if path.exists():
        _safe_dir(path)
        return
    if path.is_symlink():
        raise Refused("bootstrap-parent-refused")
    _ensure_dir(path.parent)
    path.mkdir(mode=0o700)


def _atomic_write(path, content, mode):
    _ensure_dir(path.parent)
    if path.is_symlink():
        raise Refused("bootstrap-file-linked")
    scratch = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as handle:
            scratch = Path(handle.name)
            os.chmod(scratch, mode)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(scratch, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if scratch is not None:
            scratch.unlink(missing_ok=True)


def _remove_tree(path):
    if path.is_symlink():
        raise Refused("bootstrap-generation-linked")
    if path.exists():
        shutil.rmtree(path)


def _copy_tree(source, destination):
    if source.is_symlink() or not source.is_dir():
        raise Refused("bootstrap-source-refused")
    _ensure_dir(destination.parent)
    if destination.is_symlink():
        raise Refused("bootstrap-generation-linked")
    temporary = destination.parent / (destination.name + ".new")
    _remove_tree(temporary)
    shutil.copytree(source, temporary, symlinks=False)
    return temporary


class BootstrapWriter:
    """Exact-manifest writer for one bounded bootstrap transaction."""

    unit = UNIT

    def __init__(self, root, *, command=None, timeout=30):
        self.root = Path(root)
        self.command = command or self._default_command
        self.timeout = timeout
        self.guard = HostGenerationGuard(self.root / _GENERATION_ROOT.lstrip("/"))
        self.trace = []

    def _default_command(self, args):
        return subprocess.check_output(
            list(args), stderr=subprocess.STDOUT, text=True, timeout=self.timeout
        )

    def _path(self, absolute):
        return self.root / absolute.lstrip("/")

    def _run(self, *args):
        return self.command(args)

    def verify_existing_unit(self):
        raw = self._run(
            "systemctl",
            "show",
            self.unit,
            "--property=LoadState,ActiveState,SubState,MainPID,ControlGroup",
        )
        properties = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
        if properties.get("LoadState") != "loaded":
            raise Refused("service-unit-not-loaded")
        if properties.get("ControlGroup", "").rstrip("/").split("/")[-1] != self.unit:
            raise Refused("wrong-service-unit")
        self.trace.append(("verify-service", self.unit))

    def _stage_generation(self, label, source):
        if label not in _LABELS:
            raise Refused("unrecognized-generation")
        destination = self.guard.generation_path(label)
        temporary = _copy_tree(Path(source), destination)
        backup = destination.parent / (destination.name + ".previous")
        _remove_tree(backup)
        replaced = destination.exists()
        if replaced:
            destination.rename(backup)
        try:
            temporary.rename(destination)
            self.guard.verify_generation(label)
        except BaseException:
            _remove_tree(destination)
            if replaced:
                backup.rename(destination)
            raise
        self.trace.append(("stage-generation", label, str(destination)))
        return (label, destination, backup, replaced)

    def _cleanup_generation(self, record):
        _label, _destination, backup, _replaced = record
        _remove_tree(backup)

    def _rollback_generation(self, record):
        label, destination, backup, replaced = record
        _remove_tree(destination)
        if replaced:
            if backup.exists():
                backup.rename(destination)
        self.trace.append(("restore-generation", label))

    def _backup_state(self):
        state = self.guard.state
        backup = state.parent / "state.previous"
        if not state.exists():
            _remove_tree(backup)
            return (backup, False)
        self.guard.validate_state_dir()
        _safe_dir(state)
        _remove_tree(backup)
        state.rename(backup)
        return (backup, True)

    def _restore_state(self, record):
        backup, existed = record
        _remove_tree(self.guard.state)
        if existed:
            backup.rename(self.guard.state)
        self.trace.append(("restore-state", str(self.guard.state)))

    def _cleanup_state(self, record):
        backup, _existed = record
        _remove_tree(backup)

    def _write_files(self, files):
        backups = []
        try:
            for relative, row in files.items():
                path = self.root / relative
                previous = None
                previous_mode = None
                if path.exists():
                    if path.is_symlink() or not path.is_file():
                        raise Refused("bootstrap-file-linked")
                    previous = path.read_bytes()
                    previous_mode = stat.S_IMODE(path.stat().st_mode)
                backups.append((path, previous, previous_mode))
                _atomic_write(path, row["content"], int(row["mode"], 8) & 0o777)
                self.trace.append(("write-file", "/" + relative.as_posix()))
        except BaseException:
            self._rollback_files(backups)
            raise
        return backups

    def _rollback_files(self, backups):
        for path, previous, previous_mode in reversed(backups):
            if previous is None:
                if path.exists():
                    if path.is_symlink() or not path.is_file():
                        raise Refused("bootstrap-recovery-refused")
                    path.unlink()
            else:
                _atomic_write(path, previous, previous_mode)
            self.trace.append(("restore-file", "/" + path.relative_to(self.root).as_posix()))

    def run(self, *, files, generation_sources, guard_initialization):
        """Stage, validate, write and reload; roll back every change on failure."""
        files = _validate_file_manifest(files)
        if not isinstance(generation_sources, dict) or set(generation_sources) != _LABELS:
            raise Refused("bootstrap-generation-manifest-not-exact")
        if not isinstance(guard_initialization, dict) or set(guard_initialization) != {
            "baseline",
            "candidate",
            "fetched_main",
            "baseline_is_ancestor",
            "baseline_expected_paths",
            "candidate_expected_paths",
            "reviewed_release",
            "observed",
        }:
            raise Refused("bootstrap-guard-manifest-not-exact")
        self.verify_existing_unit()
        state_record = self._backup_state()
        staged = []
        backups = []
        reloaded = False
        try:
            self.guard.initialize(**guard_initialization)
            self.trace.append(
                ("initialize-guard", guard_initialization["candidate"]["sourceCommit"])
            )
            for label in (BASELINE, CANDIDATE):
                staged.append(self._stage_generation(label, generation_sources[label]))
            self.guard.verify_generation(BASELINE)
            self.guard.verify_generation(CANDIDATE)
            backups = self._write_files(files)
            self._run(
                "systemd-analyze",
                "verify",
                str(self._path(SERVICE_PATH)),
                str(self._path(TIMER_PATH)),
            )
            self.trace.append(("verify-units", SERVICE_PATH, TIMER_PATH))
            self._run("systemctl", "daemon-reload")
            reloaded = True
            self.trace.append(("daemon-reload", "bootstrap"))
            for record in staged:
                self._cleanup_generation(record)
            self._cleanup_state(state_record)
        except BaseException:
            self._rollback_files(backups)
            for record in reversed(staged):
                self._rollback_generation(record)
            self._restore_state(state_record)
            if reloaded:
                self._run("systemctl", "daemon-reload")
                self.trace.append(("daemon-reload", "recovery"))
            raise
        return {
            "unit": self.unit,
            "files": tuple("/" + path.as_posix() for path in files),
            "generations": (BASELINE, CANDIDATE),
            "trace": self.trace,
        }


def manifest_row(content, mode="100644"):
    return {
        "content": content,
        "sha256": hashlib.sha256(content).hexdigest(),
        "mode": mode,
    }


def receipt_json(receipt):
    return json.dumps(
        {"unit": receipt["unit"], "files": receipt["files"], "generations": receipt["generations"]},
        sort_keys=True,
        separators=(",", ":"),
    )
