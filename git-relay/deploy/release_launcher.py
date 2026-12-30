"""Fixed Relay launcher, installed outside the released payload.

``claim`` runs as root from ExecStartPre and picks the generation for this one
systemd invocation from the release journal.  ``exec`` runs as the service user
and starts exactly that generation.  A candidate is only ever claimed while a
controller holds the deployment lock.  Any other unfinished start (crash,
reboot, automatic restart) goes back to the last qualified generation.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import time
from pathlib import Path

from main_release_plan import Refused
from steady_release_journal import ReleaseJournal
from steady_release_stager import verify_payload
from steady_release_state import (
    claim_candidate,
    claim_restore,
    rearm_restore,
    require_restore,
)

STATE_ROOT = "/var/lib/git-relay-release"
RUN_ROOT = "/run/git-relay-release"
HOST_SCRIPTS = "/opt/git-relay/scripts"


@contextlib.contextmanager
def deployment_lock(state_root):
    """The controller's whole-transaction lock."""
    fd = os.open(Path(state_root) / "journal" / "deploy.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Refused("relay-deployment-busy") from exc
        yield
    finally:
        os.close(fd)


def controller_is_running(state_root):
    try:
        with deployment_lock(state_root):
            return False
    except Refused:
        return True


def read_manifest(state_root, digest):
    try:
        return json.loads((Path(state_root) / "store" / f"{digest}.manifest.json").read_bytes())
    except (OSError, ValueError) as exc:
        raise Refused("relay-generation-manifest-unavailable") from exc


def select(journal, invocation_id, *, controller_running):
    """Return the inventory digest this invocation may run, journaling the claim."""
    with journal.locked() as record:
        state = record.load()
        if state.phase in ("qualified", "restored-hold"):
            return state.active
        if state.phase == "candidate-ready" and controller_running:
            new, digest = claim_candidate(
                state, transaction=state.transaction, invocation_id=invocation_id
            )
            record.replace(state, new)
            return digest
        if state.phase in ("candidate-ready", "candidate-started"):
            state = record.replace(state, require_restore(state))
        elif state.phase == "restore-started":
            state = record.replace(state, rearm_restore(state))
        new, digest = claim_restore(
            state, transaction=state.transaction, invocation_id=invocation_id
        )
        record.replace(state, new)
        return digest


def claim(state_root, run_root, invocation_id, *, wait=10.0):
    journal = ReleaseJournal(Path(state_root) / "journal")
    deadline = time.monotonic() + wait
    while True:
        try:
            digest = select(
                journal, invocation_id, controller_running=controller_is_running(state_root)
            )
            break
        except Refused as exc:
            if str(exc) != "relay-release-journal-busy" or time.monotonic() >= deadline:
                raise
            time.sleep(0.2)
    payload = Path(state_root) / "store" / digest
    verify_payload(payload, read_manifest(state_root, digest), os.geteuid())
    run = Path(run_root)
    run.mkdir(mode=0o755, exist_ok=True)
    run.chmod(0o755)
    scratch = run / ".selected.new"
    scratch.write_text(digest)
    scratch.chmod(0o644)
    os.replace(scratch, run / "selected")
    return digest


def launch_spec(state_root, run_root, environ):
    digest = (Path(run_root) / "selected").read_text().strip()
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise Refused("relay-selection-invalid")
    payload = Path(state_root) / "store" / digest
    environment = dict(environ)
    environment["PYTHONPATH"] = str(payload / "git-relay")
    environment["PATH"] = f"{payload}/scripts:{HOST_SCRIPTS}:/usr/local/bin:/usr/bin:/bin"
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return str(payload / "git-relay"), environment


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("claim", "exec"))
    parser.add_argument("--state", default=STATE_ROOT)
    parser.add_argument("--run", default=RUN_ROOT)
    args = parser.parse_args(argv)
    if args.phase == "claim":
        claim(args.state, args.run, os.environ.get("INVOCATION_ID", ""))
        return
    directory, environment = launch_spec(args.state, args.run, os.environ)
    os.chdir(directory)
    os.execve("/usr/bin/python3", ["/usr/bin/python3", "-m", "git_relay.server"], environment)


if __name__ == "__main__":
    try:
        main()
    except Refused as exc:
        print(f"refusing: {exc}")
        raise SystemExit(2)
