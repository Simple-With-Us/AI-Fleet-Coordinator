"""The one owner-authorized root step that arms Relay deploy-from-main.

Without ``--apply`` it only checks.  With it, the running code is staged as the
first qualified generation, the fixed launcher and controller are installed
outside the payload, the existing service is restarted once on the same code and
proven, and only then is the arming receipt written and the timer enabled.  Any
failure after the first write removes the drop-in and units and restarts the
service as it was.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import release_launcher
from main_reconciler_trigger import GitHubChecksApproval
from main_release_plan import Refused, inventory_digest
from release_live import (
    ARM_RECEIPT,
    OWNER,
    PROBE_KEY,
    REPO_NAME,
    TIMER,
    Builder,
    LiveHost,
    _require_reviewed,
    write_manifest,
)
from steady_release_journal import ReleaseJournal
from steady_release_stager import _publish_exact, verify_payload
from steady_release_state import UNIT, ReleaseState

REMOTE = "https://github.com/Simple-With-Us/AI-Fleet-Coordinator.git"
LIB = "/usr/local/lib/git-relay-release"
SYSTEMD = "/etc/systemd/system"
DEPLOYED = "/opt/git-relay"
MODULES = (
    "main_reconciler",
    "main_reconciler_trigger",
    "main_release_plan",
    "main_release_receipt",
    "release_launcher",
    "release_live",
    "steady_release_controller",
    "steady_release_journal",
    "steady_release_proof",
    "steady_release_stager",
    "steady_release_state",
)
DROP_IN = f"{UNIT}.d/90-release-launcher.conf"
# The superseded guard drop-in sorts later and would override the launcher.
GUARD_DROP_IN = "95-generation-guard.conf"
SERVICE = "git-relay-release.service"


def write_atomic(path, data, mode):
    path = Path(path)
    scratch = path.with_name(f".{path.name}.new")
    with scratch.open("wb") as handle:
        handle.write(data)
        os.fchmod(handle.fileno(), mode)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(scratch, path)
    sync_directory(path.parent)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish_tree(source, destination):
    """Copy beside the destination, sync, then rename into place."""
    destination = Path(destination)
    staged = destination.with_name(f".{destination.name}.new")
    shutil.copytree(source, staged)
    for directory, _, files in os.walk(staged, topdown=False):
        for name in files:
            with open(Path(directory) / name, "rb") as handle:
                os.fsync(handle.fileno())
        sync_directory(directory)
    os.rename(staged, destination)
    sync_directory(destination.parent)


def unit_files(lib=LIB, state=release_launcher.STATE_ROOT):
    launcher = f"{lib}/release_launcher.py"
    armed = f"{state}/{ARM_RECEIPT}"
    return {
        DROP_IN: (
            "[Service]\n"
            "Environment=PYTHONDONTWRITEBYTECODE=1\n"
            f"ExecStartPre=+/usr/bin/python3 -B {launcher} claim\n"
            "ExecStart=\n"
            f"ExecStart=/usr/bin/python3 -B {launcher} exec\n"
            # The launcher changes into the selected generation itself.
            "WorkingDirectory=/\n"
        ),
        SERVICE: (
            "[Unit]\n"
            "Description=Git Relay deploy from reviewed main\n"
            "After=network-online.target\n"
            "Wants=network-online.target\n"
            f"ConditionPathExists={armed}\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"ExecStart=/usr/bin/python3 -B {lib}/release_live.py tick\n"
            "TimeoutStartSec=600\n"
            "PrivateTmp=yes\n"
        ),
        TIMER: (
            "[Unit]\n"
            "Description=Check reviewed main for a new Git Relay\n"
            f"ConditionPathExists={armed}\n\n"
            "[Timer]\n"
            "OnBootSec=2min\n"
            "OnUnitInactiveSec=5min\n\n"
            "[Install]\n"
            "WantedBy=timers.target\n"
        ),
    }


def require_deployed(manifest, deployed=DEPLOYED):
    """The running tree must be exactly this commit, so nothing changes code."""
    for path, row in manifest["files"].items():
        try:
            data = (Path(deployed) / path).read_bytes()
        except OSError:
            raise Refused(f"deployed-file-missing: {path}") from None
        if hashlib.sha256(data).hexdigest() != row["sha256"]:
            raise Refused(f"deployed-file-differs: {path}")


def prepare_state(state_root, manifest, blobs):
    root = Path(state_root)
    for path, mode in ((root, 0o755), (root / "journal", 0o700), (root / "store", 0o755)):
        path.mkdir(mode=mode, exist_ok=True)
        path.chmod(mode)
    _publish_exact(root / "store", manifest, blobs)
    write_manifest(root, manifest)
    digest = inventory_digest(manifest["files"])
    verify_payload(root / "store" / digest, manifest, os.geteuid())
    journal = ReleaseJournal(root / "journal")
    with journal.locked() as record:
        record.replace(None, ReleaseState(digest))
    return digest


@contextlib.contextmanager
def sigterm_held():
    """A second stop request must not interrupt putting things back."""
    held_signals = {signal.SIGTERM, signal.SIGINT}
    held = signal.pthread_sigmask(signal.SIG_BLOCK, held_signals)
    try:
        yield
    finally:
        # Restoring the mask would deliver a held stop here, and the
        # handler's SystemExit (SIGTERM) or KeyboardInterrupt (SIGINT)
        # would replace the failure the restore is reporting.  Held stops
        # are discarded instead: ignore both signals while the mask is
        # restored, then put the previous handlers back.
        previous = {signo: signal.signal(signo, signal.SIG_IGN) for signo in held_signals}
        try:
            signal.pthread_sigmask(signal.SIG_SETMASK, held)
        finally:
            for signo, handler in previous.items():
                signal.signal(signo, handler)


def restore_restart(host):
    """Restart on the old code without replacing the failure that got us here."""
    try:
        host.systemctl("restart", UNIT)
    except Refused:
        print("warning: service-restore-restart-failed, check git-relay.service", file=sys.stderr)


def arm(host, digest, *, lib, systemd, sources, wait=90):
    """Install, restart once on identical code, prove, then enable the timer."""
    lib, systemd = Path(lib), Path(systemd)
    written = []
    receipt = host.state_root / ARM_RECEIPT
    touched = False

    def mark_touched():
        nonlocal touched
        touched = True

    try:
        lib.mkdir(mode=0o755, parents=True, exist_ok=True)
        for name, data in sources.items():
            write_atomic(lib / name, data, 0o644)
        for name, text in unit_files(str(lib), str(host.state_root)).items():
            target = systemd / name
            target.parent.mkdir(mode=0o755, exist_ok=True)
            written.append(target)
            write_atomic(target, text.encode(), 0o644)
        host.systemctl("daemon-reload")
        with host.deployment_lock():
            host._require_quiet()
            restart_and_prove(host, digest, wait, on_stopped=mark_touched)
        write_atomic(receipt, f"{digest}\n".encode(), 0o600)
        host.systemctl("enable", "--now", TIMER)
    except BaseException:
        with sigterm_held():
            receipt.unlink(missing_ok=True)
            for target in written:
                target.unlink(missing_ok=True)
            try:
                host.systemctl("daemon-reload")
            except Refused:
                # The rollback depends on this reload: without it systemd
                # may still load the removed drop-in on the next restart.
                print(
                    "warning: rollback-daemon-reload-failed, check git-relay.service",
                    file=sys.stderr,
                )
            # A service that was never stopped is not restarted under live writes.
            if touched:
                restore_restart(host)
        raise


def fetch_source(repo, commit, release_commit):
    """A private clone in which both commits are proven to be on main."""
    for args in (
        ["init", "-q", "--bare", str(repo)],
        ["-C", str(repo), "remote", "add", "origin", REMOTE],
        ["-C", str(repo), "fetch", "-q", "origin", "main"],
        ["-C", str(repo), "merge-base", "--is-ancestor", commit, release_commit],
        ["-C", str(repo), "merge-base", "--is-ancestor", release_commit, "origin/main"],
    ):
        try:
            subprocess.check_call(["git", *args], timeout=300, stderr=subprocess.DEVNULL)
        except subprocess.CalledProcessError as exc:
            reason = "commit-not-on-main" if "merge-base" in args else "release-source-unavailable"
            raise Refused(reason) from exc


def controller_sources(builder, release_commit, approval=None):
    """Code that will run as root must pass the same review gate as a release."""
    approval = approval or GitHubChecksApproval(OWNER, REPO_NAME)
    _require_reviewed(approval, release_commit)
    return {
        f"{name}.py": builder._git(
            "cat-file", "blob", f"{release_commit}:git-relay/deploy/{name}.py"
        )
        for name in MODULES
    }


def require_updatable(host, systemd=SYSTEMD):
    if not (host.state_root / ARM_RECEIPT).is_file():
        raise Refused("relay-release-not-armed")
    if os.path.lexists(Path(systemd) / f"{UNIT}.d" / GUARD_DROP_IN):
        raise Refused("generation-guard-drop-in-present")
    if host.journal.load().phase != "qualified":
        raise Refused("relay-release-not-settled")


def check_controller(library, state_root):
    """The new code must import and read the live journal before it replaces anything."""
    try:
        subprocess.check_call(
            [
                sys.executable,
                "-B",
                str(library / "release_live.py"),
                "status",
                "--state",
                str(state_root),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
    except subprocess.CalledProcessError as exc:
        raise Refused("new-controller-cannot-read-journal") from exc


def restart_and_prove(host, digest, wait, on_stopped=None):
    try:
        host.stop()
    except Refused:
        # stop() can raise after the unit is already down: the stop
        # command itself can fail or time out once it took effect, and
        # the state proof inside stop() can fail the same way.  Decide
        # from the unit state, not from the clean return: a unit proven
        # down counts as stopped, so the caller's rollback restarts it
        # instead of leaving the relay offline; a unit not proven down
        # does not, so a service that was never stopped is never
        # restarted under live writes.
        try:
            stopped = host.properties().get("ActiveState") in ("inactive", "failed")
        except Refused:
            stopped = False
        if stopped and on_stopped is not None:
            on_stopped()
        raise
    if on_stopped is not None:
        on_stopped()
    host.systemctl("start", UNIT)
    deadline = time.monotonic() + wait
    while True:
        try:
            host.prove_running(digest)
            return
        except Refused:
            if time.monotonic() >= deadline:
                raise
            host.sleep(1)


def update_controller(host, sources, *, lib=LIB, systemd=SYSTEMD, check=check_controller, wait=90):
    """Swap the whole controller as one directory and prove the service on it.

    The journal and the running payload do not change.  Any failure puts the
    previous directory back and restarts the service on it.
    """
    lib = Path(lib)
    with host.deployment_lock():
        require_updatable(host, systemd)
        staged = lib.with_name(f".{lib.name}.new")
        previous = lib.with_name(f".{lib.name}.old")
        # A killed update can leave the old copy as the only one: put it back first.
        if previous.exists() and not lib.exists():
            os.rename(previous, lib)
            sync_directory(lib.parent)
        digest = host.journal.load().active
        host.prove_running(digest)
        for leftover in (staged, previous):
            shutil.rmtree(leftover, ignore_errors=True)
        staged.mkdir(mode=0o755)
        staged.chmod(0o755)
        restarting = False

        def mark_restarting():
            nonlocal restarting
            restarting = True

        try:
            for name, data in sources.items():
                write_atomic(staged / name, data, 0o644)
            check(staged, host.state_root)
            host._require_quiet()
            os.rename(lib, previous)
            os.rename(staged, lib)
            sync_directory(lib.parent)
            restart_and_prove(host, digest, wait, on_stopped=mark_restarting)
        except BaseException:
            with sigterm_held():
                if previous.exists():
                    shutil.rmtree(lib, ignore_errors=True)
                    os.rename(previous, lib)
                    sync_directory(lib.parent)
                if restarting:
                    restore_restart(host)
            raise
        finally:
            shutil.rmtree(staged, ignore_errors=True)
        shutil.rmtree(previous, ignore_errors=True)


def check_update(host, sources, *, systemd=SYSTEMD, check=check_controller):
    """The check-only update: same preconditions, new code run from a scratch copy."""
    require_updatable(host, systemd)
    with tempfile.TemporaryDirectory() as scratch:
        for name, data in sources.items():
            (Path(scratch) / name).write_bytes(data)
        check(Path(scratch), host.state_root)


def install(commit, release_commit, *, apply, update=False):
    if os.geteuid() != 0:
        raise Refused("root-required")
    for value in (commit, release_commit):
        if not re.fullmatch(r"[0-9a-f]{40}", value):
            raise Refused("full-commit-required")
    state_root = Path(release_launcher.STATE_ROOT)
    if os.path.lexists(state_root) != update:
        raise Refused("release-state-missing" if update else "release-state-already-exists")
    if not Path(PROBE_KEY).is_file():
        raise Refused(f"service-read-key-missing: PROBE_KEY {PROBE_KEY}")
    scratch = Path(tempfile.mkdtemp())
    try:
        repo = scratch / "source.git"
        fetch_source(repo, commit, release_commit)
        builder = Builder(repo)
        sources = controller_sources(builder, release_commit)
        host = LiveHost(state_root)
        if update:
            if apply:
                update_controller(host, sources)
            else:
                check_update(host, sources)
            return {"result": "updated" if apply else "checked", "releaseCommit": release_commit}
        manifest, blobs = builder.build(commit)
        require_deployed(manifest)
        if os.path.lexists(Path(SYSTEMD) / f"{UNIT}.d" / GUARD_DROP_IN):
            raise Refused("generation-guard-drop-in-present")
        if host.ledger()["inFlightWrites"]:
            raise Refused("relay-writes-not-quiescent")
        if not apply:
            return {"result": "checked", "sourceCommit": commit, "files": len(manifest["files"])}
        try:
            digest = prepare_state(state_root, manifest, blobs)
            publish_tree(repo, state_root / "source.git")
            arm(host, digest, lib=LIB, systemd=SYSTEMD, sources=sources)
        except BaseException:
            shutil.rmtree(state_root, ignore_errors=True)
            shutil.rmtree(LIB, ignore_errors=True)
            raise
        return {"result": "armed", "sourceCommit": commit, "inventory": digest}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True, help="full main commit that is deployed now")
    parser.add_argument(
        "--release-commit", required=True, help="reviewed main commit holding this controller"
    )
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--update-controller",
        action="store_true",
        help="replace launcher and controller on an already armed host",
    )
    args = parser.parse_args(argv)

    def interrupted(number, _frame):
        raise SystemExit(128 + number)

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        print(
            install(
                args.commit,
                args.release_commit,
                apply=args.apply,
                update=args.update_controller,
            )
        )
    except subprocess.TimeoutExpired:
        print("refusing: command-timed-out")
        raise SystemExit(124) from None
    except FileNotFoundError:
        print("refusing: command-or-file-missing")
        raise SystemExit(127) from None
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    try:
        main()
    except Refused as exc:
        print(f"refusing: {exc}")
        raise SystemExit(2)
