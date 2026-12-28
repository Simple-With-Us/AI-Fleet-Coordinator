"""Reviewable existing-service generation guard. This module is not installed.

The guard owns only a sealed generation root. It never falls back to the
mutable checkout, never rewrites service policy, and never restarts systemd.
Production activation still requires the separate read-only attestation and an
authorized custody/start transaction.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
from pathlib import Path

from main_release_plan import Refused, inventory_digest, plan_release

SCHEMA = 1
BASELINE = "baseline"
CANDIDATE = "candidate"
JOURNAL_INITIAL = "initial"
JOURNAL_PENDING = "pending"
JOURNAL_COMMITTED = "committed"
JOURNAL_ROLLED_BACK = "rolled_back"
_LABELS = (BASELINE, CANDIDATE)
_JOURNALS = (JOURNAL_INITIAL, JOURNAL_PENDING, JOURNAL_COMMITTED, JOURNAL_ROLLED_BACK)
_HEX40 = re.compile(r"[0-9a-f]{40}")


def _json_dump(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _safe_relative(path):
    item = Path(path)
    return (
        isinstance(path, str) and bool(path) and not item.is_absolute() and ".." not in item.parts
    )


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_manifest(manifest):
    if (
        not isinstance(manifest, dict)
        or set(manifest) != {"schemaVersion", "sourceCommit", "files"}
        or manifest["schemaVersion"] != SCHEMA
        or not isinstance(manifest["sourceCommit"], str)
        or _HEX40.fullmatch(manifest["sourceCommit"]) is None
        or not isinstance(manifest["files"], dict)
        or not manifest["files"]
    ):
        raise Refused("invalid-release-inventory")
    for path, row in manifest["files"].items():
        if not _safe_relative(path) or not isinstance(row, dict):
            raise Refused("invalid-release-file")
    inventory_digest(manifest["files"])
    return manifest


def _ensure_private_dir(path):
    if path.exists():
        return
    if path.is_symlink():
        raise Refused("linked-metadata")
    _ensure_private_dir(path.parent)
    path.mkdir(mode=0o700)


_SYSTEMD_STATE_TAIL = ("var", "lib", "git-relay")
_SYSTEMD_STATE_TARGET = "private/git-relay"


def _resolve_systemd_state_root(root):
    """Resolve systemd's one fixed DynamicUser StateDirectory indirection.

    systemd exposes a DynamicUser StateDirectory as /var/lib/<name>, a symlink
    to /var/lib/private/<name>. Follow only that exact relative target; every
    other linked parent remains refused.
    """
    path = Path(root)
    state_parent = path.parent
    if (
        path.name == "generation"
        and len(state_parent.parts) >= 3
        and state_parent.parts[-3:] == _SYSTEMD_STATE_TAIL
        and state_parent.is_symlink()
    ):
        try:
            target = os.readlink(state_parent)
        except OSError as exc:
            raise Refused("systemd-state-link-refused") from exc
        if target != _SYSTEMD_STATE_TARGET:
            raise Refused("systemd-state-link-refused")
        resolved = state_parent.parent / "private" / "git-relay"
        if resolved.is_symlink() or not resolved.is_dir():
            raise Refused("systemd-state-link-refused")
        return resolved / "generation"
    return path


class HostGenerationGuard:
    """File-only guard for one existing Relay service.

    ``root`` contains ``generations/baseline`` and ``generations/candidate``
    plus a small metadata directory. The production custody transaction must
    make generation code root-owned and read-only to the service. These file
    checks remain useful in review because they reject links, drift, extras and
    missing metadata without touching a host.
    """

    def __init__(self, root):
        self.root = _resolve_systemd_state_root(root)
        self.generations = self.root / "generations"
        self.state = self.root / "state"
        self._lock_fd = None

    @contextlib.contextmanager
    def locked(self):
        """Hold the guard's exclusive lock, or refuse when a peer run holds it.

        Steady-state writers (promote, stage, the reconciler service) hold
        this lock across their whole transaction so two timer ticks can never
        interleave guard writes.  Re-entrant for the holding instance.
        """
        if self._lock_fd is not None:
            yield
            return
        self._ensure_state_dir()
        fd = os.open(self.state / "lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            raise Refused("guard-busy") from exc
        self._lock_fd = fd
        try:
            yield
        finally:
            self._lock_fd = None
            os.close(fd)

    def generation_path(self, label):
        if label not in _LABELS:
            raise Refused("unrecognized-generation")
        return self.generations / label

    def manifest_path(self, label):
        if label not in _LABELS:
            raise Refused("unrecognized-generation")
        return self.state / f"{label}-manifest.json"

    def _metadata_path(self, name):
        if name not in ("selector", "journal", "start-ticket"):
            raise Refused("unrecognized-metadata")
        return self.state / name

    def _ensure_state_dir(self):
        if self.state.is_symlink():
            raise Refused("linked-metadata")
        if not self.state.exists():
            _ensure_private_dir(self.state)
        if not self.state.is_dir():
            raise Refused("linked-metadata")
        info = self.state.stat()
        if stat.S_IMODE(info.st_mode) != 0o700:
            raise Refused("insecure-metadata-directory")
        if os.geteuid() != 0 and info.st_uid != os.geteuid():
            raise Refused("insecure-metadata-owner")

    def validate_state_dir(self):
        """Create or validate the only directory allowed to hold guard metadata."""
        self._ensure_state_dir()

    def _read_json(self, path, expected=None):
        self._ensure_state_dir()
        if path.is_symlink() or not path.is_file():
            raise Refused("missing-or-linked-metadata")
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise Refused("unreadable-metadata") from exc
        if expected is not None and value not in expected:
            raise Refused("unexpected-metadata")
        return value

    def _write_json(self, path, value, mode=0o600):
        if path.is_symlink():
            raise Refused("linked-metadata")
        if path.parent != self.state:
            raise Refused("unrecognized-metadata")
        self._ensure_state_dir()
        if path.parent.is_symlink():
            raise Refused("linked-metadata")
        scratch = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=path.parent, delete=False
            ) as handle:
                scratch = Path(handle.name)
                os.chmod(scratch, mode)
                handle.write(_json_dump(value))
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

    def initialize(
        self,
        baseline,
        candidate,
        *,
        fetched_main,
        baseline_is_ancestor,
        baseline_expected_paths,
        candidate_expected_paths,
        reviewed_release,
        observed,
    ):
        """Write initial metadata only after exact release admission passes."""
        baseline = _validate_manifest(baseline)
        candidate = _validate_manifest(candidate)
        self.plan(
            baseline,
            candidate,
            fetched_main=fetched_main,
            baseline_is_ancestor=baseline_is_ancestor,
            baseline_expected_paths=baseline_expected_paths,
            candidate_expected_paths=candidate_expected_paths,
            reviewed_release=reviewed_release,
            observed=observed,
        )
        self._ensure_state_dir()
        ticket = self._metadata_path("start-ticket")
        if ticket.exists() or ticket.is_symlink():
            raise Refused("stale-start-ticket")
        self._write_json(self.manifest_path(BASELINE), baseline)
        self._write_json(self.manifest_path(CANDIDATE), candidate)
        self._write_json(self._metadata_path("selector"), BASELINE)
        self._write_json(self._metadata_path("journal"), JOURNAL_INITIAL)

    def load_manifest(self, label):
        return _validate_manifest(self._read_json(self.manifest_path(label)))

    def plan(
        self,
        baseline=None,
        candidate=None,
        *,
        fetched_main,
        baseline_is_ancestor,
        baseline_expected_paths,
        candidate_expected_paths,
        reviewed_release,
        observed,
    ):
        baseline = _validate_manifest(baseline or self.load_manifest(BASELINE))
        candidate = _validate_manifest(candidate or self.load_manifest(CANDIDATE))
        return plan_release(
            baseline,
            candidate,
            observed,
            fetched_main=fetched_main,
            baseline_is_ancestor=baseline_is_ancestor,
            baseline_expected_paths=baseline_expected_paths,
            candidate_expected_paths=candidate_expected_paths,
            reviewed_release=reviewed_release,
        )

    def verify_generation(self, label):
        manifest = self.load_manifest(label)
        return self._verify_tree(self.generation_path(label), manifest)

    def _verify_tree(self, generation, manifest):
        if generation.is_symlink() or not generation.is_dir():
            raise Refused("generation-not-sealed-directory")
        expected = manifest["files"]
        actual = {}
        for current, directories, files in os.walk(generation, followlinks=False):
            current_path = Path(current)
            if current_path.is_symlink():
                raise Refused("generation-not-sealed-directory")
            for directory in directories:
                if (current_path / directory).is_symlink():
                    raise Refused("generation-not-sealed-directory")
            for filename in files:
                path = current_path / filename
                relative = path.relative_to(generation).as_posix()
                if path.is_symlink() or not path.is_file():
                    raise Refused("generation-file-not-sealed")
                actual[relative] = path
        if set(actual) != set(expected):
            raise Refused("generation-inventory-not-exact")
        for relative, row in expected.items():
            path = actual[relative]
            try:
                info = path.stat()
            except OSError as exc:
                raise Refused("generation-file-not-sealed") from exc
            expected_mode = int(row["mode"], 8) & 0o777
            if (
                stat.S_IMODE(info.st_mode) != expected_mode
                or info.st_size != row["size"]
                or _sha256(path) != row["sha256"]
            ):
                raise Refused("generation-inventory-not-exact")
        return generation

    def prepare(self, *, ticket_id=None):
        """Select one uncommitted candidate start; never mutate service state."""
        selector = self._read_json(self._metadata_path("selector"), (BASELINE, CANDIDATE))
        journal = self._read_json(self._metadata_path("journal"), _JOURNALS)
        if selector != BASELINE or journal != JOURNAL_INITIAL:
            raise Refused("guard-not-at-baseline")
        if (
            self._metadata_path("start-ticket").exists()
            or self._metadata_path("start-ticket").is_symlink()
        ):
            raise Refused("stale-start-ticket")
        self.verify_generation(BASELINE)
        self.verify_generation(CANDIDATE)
        ticket_id = ticket_id or secrets.token_hex(16)
        if not isinstance(ticket_id, str) or re.fullmatch(r"[0-9a-f]{32}", ticket_id) is None:
            raise Refused("invalid-start-ticket")
        self._write_json(self._metadata_path("journal"), JOURNAL_PENDING)
        self._write_json(self._metadata_path("selector"), CANDIDATE)
        self._write_json(
            self._metadata_path("start-ticket"),
            {"ticket": ticket_id, "generation": CANDIDATE},
        )
        return ticket_id

    def commit_start(self, ticket_id, *, started):
        """Commit only the one ticket issued by ``prepare`` after start proof."""
        if started is not True or not isinstance(ticket_id, str):
            raise Refused("candidate-start-not-proven")
        ticket = self._read_json(self._metadata_path("start-ticket"))
        if ticket != {"ticket": ticket_id, "generation": CANDIDATE}:
            raise Refused("candidate-start-not-proven")
        if self._read_json(self._metadata_path("selector"), _LABELS) != CANDIDATE:
            raise Refused("candidate-start-not-proven")
        if self._read_json(self._metadata_path("journal"), _JOURNALS) != JOURNAL_PENDING:
            raise Refused("candidate-start-not-proven")
        self.verify_generation(CANDIDATE)
        self._write_json(self._metadata_path("journal"), JOURNAL_COMMITTED)
        self._metadata_path("start-ticket").unlink()
        return CANDIDATE

    def _swap_generation(self, label, source, manifest):
        """Replace one generation tree and its manifest with a verified copy.

        The new tree is staged beside the live one and verified before the
        swap; a failure before the manifest write restores the previous tree,
        so the label always matches its stored manifest or refuses closed.
        """
        manifest = _validate_manifest(manifest)
        source = Path(source)
        if source.is_symlink() or not source.is_dir():
            raise Refused("generation-source-not-sealed")
        if not self.generations.is_dir():
            raise Refused("generation-not-sealed-directory")
        for leftover in self.generations.glob(".swap-*"):
            if leftover.is_dir() and not leftover.is_symlink():
                shutil.rmtree(leftover, ignore_errors=True)
        token = secrets.token_hex(8)
        staged = self.generations / f".swap-{label}-{token}"
        previous = self.generations / f".swap-old-{label}-{token}"
        target = self.generation_path(label)
        swapped = False
        try:
            shutil.copytree(source, staged)
            self._verify_tree(staged, manifest)
            if target.exists() or target.is_symlink():
                os.rename(target, previous)
            os.rename(staged, target)
            swapped = True
            self._write_json(self.manifest_path(label), manifest)
        except Exception:
            if swapped:
                trash = self.generations / f".swap-trash-{label}-{token}"
                os.rename(target, trash)
                shutil.rmtree(trash, ignore_errors=True)
                if previous.exists():
                    os.rename(previous, target)
            elif previous.exists() and not target.exists():
                # The first rename moved the live tree aside and the staged
                # rename then failed: put the previous tree back, or the
                # label's entrypoint is left with no tree at all.
                os.rename(previous, target)
            raise
        finally:
            if staged.exists():
                shutil.rmtree(staged, ignore_errors=True)
        if previous.exists():
            shutil.rmtree(previous, ignore_errors=True)

    def promote(self):
        """Seal the committed candidate as the new baseline, under the lock.

        Without this step the guard can deploy only once: ``prepare``
        requires the baseline state, which a committed switch never returns
        to.  Promotion copies the proven candidate tree into the baseline
        slot, records its manifest as the baseline manifest, and only then
        rewinds journal and selector; a crash between those two writes is
        completed by ``recover`` once both slots provably hold the same code.
        """
        with self.locked():
            selector = self._read_json(self._metadata_path("selector"), _LABELS)
            journal = self._read_json(self._metadata_path("journal"), _JOURNALS)
            if selector != CANDIDATE or journal != JOURNAL_COMMITTED:
                raise Refused("promote-requires-committed-candidate")
            ticket = self._metadata_path("start-ticket")
            if ticket.exists() or ticket.is_symlink():
                raise Refused("stale-start-ticket")
            candidate = self.load_manifest(CANDIDATE)
            self.verify_generation(CANDIDATE)
            self._swap_generation(BASELINE, self.generation_path(CANDIDATE), candidate)
            self._write_json(self._metadata_path("journal"), JOURNAL_INITIAL)
            self._write_json(self._metadata_path("selector"), BASELINE)
            return candidate["sourceCommit"]

    def stage_candidate(self, manifest, source):
        """Stage one fully built tree as the candidate generation, under the lock."""
        with self.locked():
            selector = self._read_json(self._metadata_path("selector"), _LABELS)
            journal = self._read_json(self._metadata_path("journal"), _JOURNALS)
            if selector != BASELINE or journal not in (JOURNAL_INITIAL, JOURNAL_ROLLED_BACK):
                raise Refused("stage-requires-settled-baseline")
            manifest = _validate_manifest(manifest)
            self._swap_generation(CANDIDATE, source, manifest)
            return manifest["sourceCommit"]

    def recover(self):
        """Return the only safe generation to start; refuse when unverifiable.

        The whole check-and-mutate runs under the guard lock: the journal
        and selector reads, the generation verifies, and any selector or
        journal write a recovery performs are one transaction, so a
        concurrent promote or recovery cannot act on stale state.  The
        lock is re-entrant for the holding instance, so callers that
        already hold it (the steady service's locked tick, promote) are
        unaffected.
        """
        with self.locked():
            return self._recover_locked()

    def _recover_locked(self):
        journal = self._read_json(self._metadata_path("journal"), _JOURNALS)
        selector = self._read_json(self._metadata_path("selector"), _LABELS)
        if journal == JOURNAL_COMMITTED:
            if selector != CANDIDATE:
                raise Refused("committed-selector-not-candidate")
            self.verify_generation(CANDIDATE)
            self._metadata_path("start-ticket").unlink(missing_ok=True)
            return CANDIDATE
        if journal not in (JOURNAL_INITIAL, JOURNAL_PENDING, JOURNAL_ROLLED_BACK):
            raise Refused("unknown-journal-phase")
        if journal == JOURNAL_PENDING and selector not in _LABELS:
            raise Refused("unexpected-uncommitted-selector")
        if journal == JOURNAL_INITIAL and selector == CANDIDATE:
            # A promote crashed between its journal and selector writes.
            # Complete it only when both slots provably hold the same code;
            # every other in-between state still refuses.
            if self.load_manifest(BASELINE) != self.load_manifest(CANDIDATE):
                raise Refused("unexpected-uncommitted-selector")
            self.verify_generation(BASELINE)
            self.verify_generation(CANDIDATE)
            self._write_json(self._metadata_path("selector"), BASELINE)
            return BASELINE
        if journal != JOURNAL_PENDING and selector != BASELINE:
            raise Refused("unexpected-uncommitted-selector")
        self.verify_generation(BASELINE)
        if journal == JOURNAL_PENDING:
            self._write_json(self._metadata_path("selector"), BASELINE)
            self._write_json(self._metadata_path("journal"), JOURNAL_ROLLED_BACK)
            self._metadata_path("start-ticket").unlink(missing_ok=True)
        return BASELINE


def custody_requirements():
    """Return the exact operator requirements still outside this inert PR."""
    return (
        "read-only attestation of fetched main and both build manifests from pinned Git objects",
        "sealed root-owned generation directories; service user may read but not write code or manifests",
        "metadata and one start ticket writable only inside the existing service StateDirectory",
        "an authorized operator transaction for custody, one bounded candidate start, and commit-or-fallback",
    )


def render_drop_in(
    *,
    guard_path="/var/lib/git-relay/generation/generations/baseline/git-relay/deploy/host_generation_guard.py",
    root="/var/lib/git-relay/generation",
):
    """Render, but do not install, the smallest same-service startup guard."""
    if (
        not guard_path.startswith("/")
        or not root.startswith("/")
        or any(char.isspace() for char in guard_path + root)
    ):
        raise Refused("invalid-drop-in-path")
    return (
        "[Service]\n"
        f"Environment=GIT_RELAY_GENERATION_ROOT={root}\n"
        "ExecStart=\n"
        f"ExecStart=/usr/bin/python3 {guard_path} --root={root}\n"
    )


def _load_guard(root):
    guard = HostGenerationGuard(Path(root))
    # Both manifests must exist before recovery. There is no checkout fallback.
    guard.load_manifest(BASELINE)
    guard.load_manifest(CANDIDATE)
    return guard


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, help="sealed generation root")
    args = parser.parse_args(argv)
    guard = _load_guard(args.root)
    label = guard.recover()
    generation = guard.verify_generation(label)
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(generation / "git-relay")
    environment["GIT_RELAY_GENERATION"] = label
    os.chdir(generation / "git-relay")
    os.execve("/usr/bin/python3", ["/usr/bin/python3", "-m", "git_relay.server"], environment)


if __name__ == "__main__":
    main()
