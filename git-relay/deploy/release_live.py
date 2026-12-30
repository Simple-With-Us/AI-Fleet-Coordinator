"""Live host adapter and timer entry for the steady-release journal.

Installed with the launcher outside the released payload, so a release never
rewrites the code that judges it.  Refusals before the service is stopped leave
the timer enabled and are retried.  A restore, a recovery or a hold disables it
until an operator clears the hold by transaction id.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import hashlib
import json
import os
import secrets
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath

import release_launcher
from main_reconciler import plan_steady
from main_reconciler_trigger import GitHubChecksApproval, GitMainSource, reviewed_release_binding
from main_release_plan import Refused, inventory_digest
from steady_release_controller import CandidateRejected, steady_once_locked
from steady_release_journal import ReleaseJournal
from steady_release_proof import checked_identity, measure_proof
from steady_release_stager import verify_payload
from steady_release_state import (
    UNIT,
    abandon_unstarted,
    clear_hold,
    finish_restore,
    rearm_restore,
    require_restore,
)

OWNER = "Simple-With-Us"
REPO_NAME = "AI-Fleet-Coordinator"
LOOPBACK = "http://127.0.0.1:8471"
OUTCOMES = "/var/lib/git-relay/outcomes.json"
# The relay's existing root-held service-read key.  Read in place, never copied.
PROBE_KEY = "/etc/git-relay/review-alerts-service-read.key"
TIMER = "git-relay-release.timer"
ARM_RECEIPT = "armed"
FIXED_EXTRA = "scripts/fleet_infisical.py"


def run_command(args):
    return subprocess.check_output(list(args), stderr=subprocess.STDOUT, text=True, timeout=60)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def http_status(url, headers=None, *, data=None, timeout=30):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        request = urllib.request.Request(url, data=data, headers=headers or {})
        with opener.open(request, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (OSError, ValueError):
        return 0


def loopback_read(key_file):
    """One authenticated GitHub read through this very process (service-read lane)."""

    def probe(_identity):
        try:
            bearer = Path(key_file).read_text(encoding="utf-8").strip()
        except OSError:
            return False
        if not bearer:
            return False
        body = {"repo": f"{OWNER}/{REPO_NAME}", "verb": "pull", "number": 3377}
        headers = {"Authorization": f"Bearer {bearer}", "Content-Type": "application/json"}
        url = f"{LOOPBACK}/v1/service_read"
        return http_status(url, headers, data=json.dumps(body).encode()) == 200

    return probe


def _rows(path):
    try:
        rows = json.loads(Path(path).read_text(encoding="utf-8"))
        return {key: row["state"] for key, row in rows.items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Refused("relay-ledger-not-proven") from exc


class OutcomesLedger:
    """Pending writes, plus unknown outcomes that appeared during this release.

    The relay keeps an unknown row until someone reconciles it, so older ones
    are expected.  Only a new one says this switch may have lost a write.
    """

    def __init__(self, path=OUTCOMES):
        self.path = path
        self.known = None

    def __call__(self, _identity=None):
        rows = _rows(self.path)
        if self.known is None:
            self.known = {key for key, state in rows.items() if state == "unknown"}
        return {
            "inFlightWrites": sum(state == "pending" for state in rows.values()),
            "unverifiedWrites": sum(
                state == "unknown" and key not in self.known for key, state in rows.items()
            ),
        }


class LiveHost:
    live_effects = True
    unit = UNIT

    def __init__(
        self,
        state_root=release_launcher.STATE_ROOT,
        *,
        command=run_command,
        proc_root="/proc",
        health=None,
        authenticated_read=None,
        ledger=None,
        sleep=time.sleep,
        start_timeout=90,
    ):
        self.state_root = Path(state_root)
        self.journal = ReleaseJournal(self.state_root / "journal")
        self.command = command
        self.proc_root = proc_root
        self.health = health or (lambda _identity: http_status(f"{LOOPBACK}/healthz"))
        self.authenticated_read = authenticated_read or loopback_read(PROBE_KEY)
        self.ledger = ledger or OutcomesLedger()
        self.sleep = sleep
        self.start_timeout = start_timeout

    def deployment_lock(self):
        return release_launcher.deployment_lock(self.state_root)

    def fresh_transaction(self):
        return secrets.token_hex(16)

    def systemctl(self, *args):
        try:
            return self.command(("systemctl", *args))
        except (OSError, subprocess.SubprocessError) as exc:
            raise Refused("relay-systemctl-failed") from exc

    def properties(self):
        raw = self.systemctl(
            "show",
            UNIT,
            "--property=Id,LoadState,ActiveState,SubState,MainPID,ControlGroup,InvocationID",
        )
        return dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)

    def prove_running(self, inventory):
        payload = self.state_root / "store" / inventory
        manifest = release_launcher.read_manifest(self.state_root, inventory)

        def identity(_inventory):
            return checked_identity(self.properties(), self.proc_root, payload, manifest)

        def intact(_inventory):
            verify_payload(payload, manifest, os.geteuid())
            return True

        return measure_proof(
            identity=identity,
            verify_payload=intact,
            health=self.health,
            authenticated_read=self.authenticated_read,
            ledger=self.ledger,
            inventory=inventory,
        )

    def _require_quiet(self):
        counters = self.ledger()
        if counters["inFlightWrites"] or counters["unverifiedWrites"]:
            raise Refused("relay-writes-not-quiescent")

    def stop(self):
        self.systemctl("stop", UNIT)
        if self.properties().get("ActiveState") not in ("inactive", "failed"):
            raise Refused("relay-service-stop-unproven")

    def establish_stopped_for_candidate(self, identity):
        if self.properties().get("InvocationID") != identity.invocation_id:
            raise Refused("relay-service-process-changed")
        self._require_quiet()
        self.stop()

    def establish_safe_for_restore(self, _state):
        # Checked before stopping: a dirty ledger leaves the service as it is
        # and holds for an operator.
        self._require_quiet()
        self.stop()

    def start_once(self, kind, _transaction, _claim_launch):
        """Start the named service; its launcher claims the prepared invocation."""
        state = self.journal.load()
        inventory = state.candidate if kind == "candidate" else state.active
        try:
            self.systemctl("reset-failed", UNIT)
        except Refused:
            pass  # nothing to reset
        deadline = time.monotonic() + self.start_timeout
        try:
            self.systemctl("start", UNIT)
            while True:
                try:
                    proof = self.prove_running(inventory)
                    claimed = self.journal.load()
                    expected = (
                        claimed.candidate_invocation
                        if kind == "candidate"
                        else claimed.restore_invocation
                    )
                    if proof.after.invocation_id != expected:
                        raise Refused("relay-launch-proof-mismatch")
                    return proof
                except Refused:
                    if time.monotonic() >= deadline:
                        raise
                    self.sleep(1)
        except Refused as exc:
            if kind == "candidate":
                raise CandidateRejected(str(exc)) from exc
            raise


class Builder:
    """Read a release from pinned Git objects.  Nothing from it is executed."""

    def __init__(self, repo):
        self.repo = Path(repo)

    def _git(self, *args):
        try:
            return subprocess.check_output(
                ["git", "-C", str(self.repo), *args], stderr=subprocess.DEVNULL, timeout=30
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise Refused("release-source-unavailable") from exc

    def paths(self, commit):
        """The payload list of that commit's build-runtime.py, read as data."""
        source = self._git("cat-file", "blob", f"{commit}:git-relay/build-runtime.py")
        values = {}
        try:
            for node in ast.parse(source).body:
                if (
                    isinstance(node, ast.Assign)
                    and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id in ("MODULES", "FILES")
                ):
                    values[node.targets[0].id] = ast.literal_eval(node.value)
            files = dict(values["FILES"])
            files.update({f"git-relay/git_relay/{name}.py": "100644" for name in values["MODULES"]})
        except (SyntaxError, ValueError, KeyError, TypeError) as exc:
            raise Refused("release-file-list-unreadable") from exc
        for path in files:
            parts = PurePosixPath(path).parts
            if ".." in parts or not (path.startswith("git-relay/") or path == FIXED_EXTRA):
                raise Refused("release-file-list-refused")
        return files

    def _blobs(self, object_ids):
        """Read every object through one cat-file process."""
        try:
            raw = subprocess.check_output(
                ["git", "-C", str(self.repo), "cat-file", "--batch"],
                input=("\n".join(object_ids) + "\n").encode(),
                stderr=subprocess.DEVNULL,
                timeout=60,
            )
        except subprocess.TimeoutExpired:
            raise SystemExit(124) from None
        except FileNotFoundError:
            raise SystemExit(127) from None
        except (OSError, subprocess.SubprocessError) as exc:
            raise Refused("release-source-unavailable") from exc
        offset = 0
        for object_id in object_ids:
            try:
                end = raw.index(b"\n", offset)
                header = raw[offset:end].split()
                if (
                    len(header) != 3
                    or header[0].decode() != object_id
                    or header[1] != b"blob"
                    or not header[2].isdigit()
                ):
                    raise Refused("release-source-refused")
                size = int(header[2])
            except (UnicodeDecodeError, ValueError) as exc:
                raise Refused("release-source-refused") from exc
            body_end = end + 1 + size
            if body_end >= len(raw) or raw[body_end : body_end + 1] != b"\n":
                raise Refused("release-source-refused")
            data = raw[end + 1 : body_end]
            if len(data) != size:
                raise Refused("release-source-refused")
            yield data
            offset = body_end + 1

    def build(self, commit):
        wanted = sorted(self.paths(commit).items())
        entries = {}
        listing = self._git("ls-tree", "-r", "-z", commit, "--", *(path for path, _ in wanted))
        for record in listing.split(b"\0"):
            if record:
                meta, _, path = record.partition(b"\t")
                entries[path.decode()] = meta.decode().split()
        for path, mode in wanted:
            entry = entries.get(path)
            if entry is None or entry[0] != mode or entry[1] != "blob":
                raise Refused("release-source-refused")
        files, blobs = {}, {}
        contents = self._blobs([entries[path][2] for path, _ in wanted])
        for (path, mode), data in zip(wanted, contents, strict=True):
            blobs[path] = data
            files[path] = {
                "blob": entries[path][2],
                "sha256": hashlib.sha256(data).hexdigest(),
                "size": len(data),
                "mode": mode,
            }
        return {"schemaVersion": 1, "sourceCommit": commit, "files": files}, blobs


def write_manifest(state_root, manifest):
    """Keyed by inventory, so identical code keeps its first qualified commit."""
    target = Path(state_root) / "store" / f"{inventory_digest(manifest['files'])}.manifest.json"
    if target.exists():
        return
    scratch = target.with_suffix(".new")
    scratch.write_text(json.dumps(manifest, sort_keys=True))
    scratch.chmod(0o644)
    os.replace(scratch, target)


def _require_reviewed(approval, commit):
    try:
        return approval.require_reviewed(commit)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise Refused("approved-main-rate-limited") from exc
        raise Refused("approved-main-api-unavailable") from exc
    except Refused:
        raise
    except (OSError, ValueError) as exc:
        raise Refused("approved-main-api-unavailable") from exc


def recover(host):
    """Settle an unfinished release.  The caller holds the deployment lock."""
    journal = host.journal
    state = journal.load()
    if state.phase == "candidate-ready":
        try:
            new = abandon_unstarted(state, host.prove_running(state.active))
        except Refused:
            pass
        else:
            with journal.locked() as record:
                record.replace(state, new)
            return {"result": "abandoned-unstarted"}
    if state.phase == "restore-started":
        try:
            done = finish_restore(state, host.prove_running(state.active))
        except Refused:
            pass
        else:
            with journal.locked() as record:
                record.replace(state, done)
            return {"result": "restored-hold", "transaction": done.transaction}
    host.establish_safe_for_restore(state)
    state = journal.load()
    if state.phase in ("candidate-ready", "candidate-started"):
        new = require_restore(state)
    elif state.phase == "restore-started":
        new = rearm_restore(state)
    else:
        new = None
    if new is not None:
        with journal.locked() as record:
            state = record.replace(state, new)
    proof = host.start_once("restore", state.transaction, None)
    state = journal.load()
    done = finish_restore(state, proof)
    with journal.locked() as record:
        record.replace(state, done)
    return {"result": "restored-hold", "transaction": done.transaction}


def tick(host, source, builder, approval):
    """One timer run."""
    if not (host.state_root / ARM_RECEIPT).is_file():
        raise Refused("relay-release-not-armed")
    with host.deployment_lock():
        state = host.journal.load()
        if state.phase == "restored-hold":
            host.systemctl("disable", "--now", TIMER)
            return {"result": "held", "transaction": state.transaction}
        if state.phase != "qualified":
            # A prepared candidate that never stopped anything must not silence
            # the timer; any other unfinished phase holds it.
            prepared = state.phase == "candidate-ready"
            if not prepared:
                host.systemctl("disable", "--now", TIMER)
            result = recover(host)
            if prepared and result["result"] != "abandoned-unstarted":
                host.systemctl("disable", "--now", TIMER)
            return result
        baseline = release_launcher.read_manifest(host.state_root, state.active)
        head = source.fetch_head()
        if head == baseline["sourceCommit"]:
            return {"result": "noop", "sourceCommit": head}
        source.require_ancestor(baseline["sourceCommit"], head)
        candidate, blobs = builder.build(head)
        if inventory_digest(candidate["files"]) == state.active:
            return {"result": "noop-code-unchanged", "sourceCommit": head}
        binding = reviewed_release_binding(_require_reviewed(approval, head), candidate)
        expected = {path: row["mode"] for path, row in candidate["files"].items()}
        transition = plan_steady(
            baseline,
            candidate,
            baseline["files"],  # verified byte for byte inside the transaction
            fetched_main=head,
            baseline_is_ancestor=True,
            baseline_expected_paths={p: r["mode"] for p, r in baseline["files"].items()},
            candidate_expected_paths=expected,
            reviewed_release={
                "sourceCommit": binding["sourceCommit"],
                "candidateInventorySha256": binding["candidateInventorySha256"],
            },
        )
        write_manifest(host.state_root, candidate)
        try:
            result = steady_once_locked(
                host.journal,
                host.state_root / "store",
                transition,
                baseline,
                candidate,
                expected,
                blobs,
                host,
            )
        except Exception:
            phase = host.journal.load().phase
            if phase == "candidate-ready":
                # Settle now if possible; otherwise the next tick does.
                with contextlib.suppress(Refused):
                    if recover(host)["result"] != "abandoned-unstarted":
                        host.systemctl("disable", "--now", TIMER)
            elif phase != "qualified":
                with contextlib.suppress(Refused):
                    host.systemctl("disable", "--now", TIMER)
            raise
        if result["result"] == "restored-hold":
            host.systemctl("disable", "--now", TIMER)
            result["transaction"] = host.journal.load().transaction
        return result


def clearance(host, transaction):
    """Operator step after reading why a release was restored."""
    with host.deployment_lock():
        state = host.journal.load()
        new = clear_hold(state, transaction=transaction, proof=host.prove_running(state.active))
        with host.journal.locked() as record:
            record.replace(state, new)
        host.systemctl("enable", "--now", TIMER)
    return {"result": "cleared", "inventory": new.active}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("tick", "status", "clear-hold"))
    parser.add_argument("--state", default=release_launcher.STATE_ROOT)
    parser.add_argument("--transaction")
    args = parser.parse_args(argv)
    host = LiveHost(args.state)
    repo = host.state_root / "source.git"
    if args.action == "status":
        state = host.journal.load()
        result = {"phase": state.phase, "active": state.active, "transaction": state.transaction}
    elif args.action == "clear-hold":
        result = clearance(host, args.transaction)
    else:
        result = tick(
            host, GitMainSource(repo), Builder(repo), GitHubChecksApproval(OWNER, REPO_NAME)
        )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Refused as exc:
        print(f"refusing: {exc}")
        raise SystemExit(2)
