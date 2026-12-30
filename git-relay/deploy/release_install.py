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
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import release_launcher
from main_release_plan import Refused, inventory_digest
from release_live import ARM_RECEIPT, PROBE_KEY, TIMER, Builder, LiveHost, write_manifest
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
SERVICE = "git-relay-release.service"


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


def arm(host, digest, *, lib, systemd, sources, wait=90):
    """Install, restart once on identical code, prove, then enable the timer."""
    lib, systemd = Path(lib), Path(systemd)
    written = []
    receipt = host.state_root / ARM_RECEIPT
    try:
        lib.mkdir(mode=0o755, parents=True, exist_ok=True)
        for name, data in sources.items():
            (lib / name).write_bytes(data)
            (lib / name).chmod(0o644)
        for name, text in unit_files(str(lib), str(host.state_root)).items():
            target = systemd / name
            target.parent.mkdir(mode=0o755, exist_ok=True)
            written.append(target)
            target.write_text(text)
            target.chmod(0o644)
        host.systemctl("daemon-reload")
        with host.deployment_lock():
            host.stop()
            host.systemctl("start", UNIT)
            deadline = time.monotonic() + wait
            while True:
                try:
                    host.prove_running(digest)
                    break
                except Refused:
                    if time.monotonic() >= deadline:
                        raise
                    host.sleep(1)
        receipt.write_text(digest + "\n")
        receipt.chmod(0o600)
        host.systemctl("enable", "--now", TIMER)
    except BaseException:
        receipt.unlink(missing_ok=True)
        for target in written:
            target.unlink(missing_ok=True)
        host.systemctl("daemon-reload")
        host.systemctl("restart", UNIT)
        raise


def install(commit, release_commit, *, apply):
    if os.geteuid() != 0:
        raise Refused("root-required")
    state_root = Path(release_launcher.STATE_ROOT)
    if os.path.lexists(state_root):
        raise Refused("release-state-already-exists")
    if not Path(PROBE_KEY).is_file():
        raise Refused("service-read-key-missing")
    scratch = Path(tempfile.mkdtemp())
    try:
        repo = scratch / "source.git"
        for args in (
            ["init", "-q", "--bare", str(repo)],
            ["-C", str(repo), "remote", "add", "origin", REMOTE],
            ["-C", str(repo), "fetch", "-q", "origin"],
            ["-C", str(repo), "merge-base", "--is-ancestor", commit, release_commit],
            ["-C", str(repo), "merge-base", "--is-ancestor", release_commit, "origin/main"],
        ):
            subprocess.check_call(["git", *args], timeout=300)
        builder = Builder(repo)
        manifest, blobs = builder.build(commit)
        require_deployed(manifest)
        host = LiveHost(state_root)
        if host.ledger()["inFlightWrites"]:
            raise Refused("relay-writes-not-quiescent")
        if not apply:
            return {"result": "checked", "sourceCommit": commit, "files": len(manifest["files"])}
        sources = {
            f"{name}.py": builder._git(
                "cat-file", "blob", f"{release_commit}:git-relay/deploy/{name}.py"
            )
            for name in MODULES
        }
        try:
            digest = prepare_state(state_root, manifest, blobs)
            shutil.copytree(repo, state_root / "source.git")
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
    args = parser.parse_args(argv)
    print(install(args.commit, args.release_commit, apply=args.apply))


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    try:
        main()
    except Refused as exc:
        print(f"refusing: {exc}")
        raise SystemExit(2)
