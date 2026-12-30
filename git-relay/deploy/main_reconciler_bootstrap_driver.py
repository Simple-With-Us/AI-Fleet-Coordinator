"""Production bootstrap driver for the Relay main reconciler.

This is the real-host counterpart of ``main_reconciler_bootstrap``.  It
assembles the already reviewed components into the single bounded bootstrap
transaction the merged plan prescribes:

    preconditions -> writer -> rehearsal -> timer decision

The preconditions are the read-only baseline classifier (the deployed tree
must classify CLEAN at one main commit), a fetched attested main head with
proven baseline ancestry, and the trigger's reviewed-release evidence bound
to the exact candidate inventory.  The writer stages both generations and
installs the exact three-file manifest with full rollback.  The rehearsal
runs one bounded candidate start through the production systemd adapter
with the three live probes, committing the candidate or restoring the
baseline exactly once.  The timer decision follows the merged rehearsal
policy, with one named dependency: the timer is enabled only when the
rehearsal committed a qualified candidate AND the steady-state entry is
reviewed.  The steady-state custody question (generation-guard reconciler
versus the steady-release line) belongs to the design authors, so until
that decision lands this driver keeps the timer disabled even after a
committed rehearsal and names the blocker in its receipt.

The driver ships inert.  Importing it, reviewing it or merging it performs
no host effect, installs no unit and arms no timer.  Its command line is
the activation tool and may run only inside the one owner-authorized
bounded root transaction; nothing here authorizes that transaction.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from host_generation_guard import BASELINE, CANDIDATE, render_drop_in
from main_reconciler_bootstrap import (
    DROP_IN_PATH,
    SERVICE_PATH,
    TIMER_PATH,
    bootstrap_receipt,
    rehearsal_timer_action,
)
from main_reconciler_bootstrap_writer import BootstrapWriter, manifest_row
from main_reconciler_service import ARM_RECEIPT
from main_reconciler_systemd import SystemdRelayHostAdapter, run_systemd_candidate_once
from main_reconciler_trigger import (
    GitHubChecksApproval,
    GitMainSource,
    reviewed_release_binding,
)
from main_release_plan import Refused

OWNER = "Simple-With-Us"
REPO_NAME = "AI-Fleet-Coordinator"
FRONT_URL = "https://agents.simplewithus.com/mcp"
HEALTH_URL = "http://127.0.0.1:8471/healthz"
TIMER_UNIT = "git-relay-main-reconciler.timer"
SERVICE_UNIT_PATH = "git-relay/deploy/systemd/git-relay-main-reconciler.service"
TIMER_UNIT_PATH = "git-relay/deploy/systemd/git-relay-main-reconciler.timer"
STEADY_STATE_BLOCKER = "steady-state-not-reviewed"
READ_TOKEN_REFUSAL = (
    "read-token-provisioning-required: provide --read-token-file (READ_TOKEN_FILE)"
)


def _default_command(args):
    return subprocess.check_output(list(args), stderr=subprocess.STDOUT, text=True, timeout=30)


def load_build_runtime(script_path):
    """Load the reviewed build-runtime module from its fixed sibling path."""
    spec = importlib.util.spec_from_file_location("relay_build_runtime", script_path)
    if spec is None or spec.loader is None:
        raise Refused("generation-build-refused")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def default_build_runtime_path():
    return Path(__file__).resolve().parent.parent / "build-runtime.py"


class GitObjectBuilder:
    """Build one generation manifest and tree from pinned Git objects."""

    def __init__(self, script_path=None):
        self.module = load_build_runtime(script_path or default_build_runtime_path())
        self.files = dict(self.module.FILES)

    def build(self, commit, destination):
        """Materialize the exact payload at ``commit``; return its manifest."""
        try:
            manifest = self.module.build_runtime(commit, destination)
        except Exception as exc:
            raise Refused("generation-build-refused") from exc
        # The artifact manifest file is builder bookkeeping.  The guard
        # inventory is exact, so the staged generation must not carry it.
        (Path(destination) / self.module.MANIFEST).unlink(missing_ok=True)
        return manifest


def _blob_id(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def observed_inventory(deployed_root, files):
    """Inventory the deployed payload tree in manifest shape, or refuse."""
    root = Path(deployed_root)
    observed = {}
    for path, mode in files.items():
        target = root / path
        if target.is_symlink() or not target.is_file():
            raise Refused("installed-baseline-not-exact")
        data = target.read_bytes()
        actual_mode = "100755" if stat.S_IMODE(target.stat().st_mode) & 0o111 else "100644"
        if actual_mode != mode:
            raise Refused("installed-baseline-not-exact")
        observed[path] = {
            "blob": _blob_id(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
            "mode": mode,
        }
    return observed


def loopback_health_probe(*, url=HEALTH_URL, opener=None):
    """Return the relay loopback health status for one generation."""
    open_url = opener or urllib.request.urlopen

    def probe(_generation):
        request = urllib.request.Request(url, headers={"User-Agent": "relay-bootstrap"})
        try:
            with open_url(request, timeout=10) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code

    return probe


def outcomes_ledger_probe(path):
    """Count pending and unknown rows in the relay outcomes index."""
    outcomes_path = Path(path)

    def probe():
        try:
            raw = json.loads(outcomes_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise Refused("relay-ledger-not-proven") from exc
        if not isinstance(raw, dict):
            raise Refused("relay-ledger-not-proven")
        in_flight = 0
        unverified = 0
        for row in raw.values():
            if not isinstance(row, dict) or row.get("state") not in (
                "pending",
                "ok",
                "refused",
                "unknown",
            ):
                raise Refused("relay-ledger-not-proven")
            if row["state"] == "pending":
                in_flight += 1
            elif row["state"] == "unknown":
                unverified += 1
        return {"inFlightWrites": in_flight, "unverifiedWrites": unverified}

    return probe


def _rpc_result(payload, content_type):
    candidates = []
    if "text/event-stream" in (content_type or ""):
        for line in payload.decode("utf-8", "replace").splitlines():
            if line.startswith("data:"):
                candidates.append(line[len("data:") :].strip())
    else:
        candidates.append(payload.decode("utf-8", "replace"))
    for text in candidates:
        try:
            message = json.loads(text)
        except ValueError:
            continue
        if isinstance(message, dict) and ("result" in message or "error" in message):
            return message
    return None


def _whoami_seat(result):
    if not isinstance(result, dict):
        return None
    structured = result.get("structuredContent")
    if isinstance(structured, dict) and isinstance(structured.get("seat"), str):
        return structured["seat"]
    content = result.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                try:
                    parsed = json.loads(item["text"])
                except ValueError:
                    continue
                if isinstance(parsed, dict) and isinstance(parsed.get("seat"), str):
                    return parsed["seat"]
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so the bearer is never forwarded to another origin."""

    def redirect_request(self, *args, **kwargs):
        return None


def front_whoami_probe(token_file, *, url=FRONT_URL, post=None, token_bytes=None):
    """Prove one authenticated whoami-class read through the relay front.

    The bearer is read from ``token_file`` at call time, or taken from the
    ``token_bytes`` snapshot when one is supplied, and is never stored,
    returned or logged.  Any transport or protocol failure is simply not
    proof, so the probe returns False instead of raising.
    """
    token_path = Path(token_file)

    def _default_post(body, headers):
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        opener = urllib.request.build_opener(_NoRedirect)
        with opener.open(request, timeout=20) as response:
            return response.status, response.headers.get("Content-Type", ""), response.read()

    send = post or _default_post

    def _call(bearer, method, params, *, notification=False):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            message["id"] = 1
        body = json.dumps(message).encode()
        headers = {
            "Authorization": f"Bearer {bearer}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        status, content_type, payload = send(body, headers)
        if notification:
            return None
        if status != 200:
            return None
        return _rpc_result(payload, content_type)

    def probe(_generation):
        try:
            if token_bytes is not None:
                bearer = token_bytes.decode("utf-8").strip()
            else:
                bearer = token_path.read_text(encoding="utf-8").strip()
            if not bearer:
                return False
            initialized = _call(
                bearer,
                "initialize",
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "relay-bootstrap-driver", "version": "1"},
                },
            )
            if not isinstance(initialized, dict) or "result" not in initialized:
                return False
            _call(bearer, "notifications/initialized", {}, notification=True)
            answer = _call(bearer, "tools/call", {"name": "whoami", "arguments": {}})
            if not isinstance(answer, dict):
                return False
            return _whoami_seat(answer.get("result")) is not None
        except (OSError, ValueError):
            return False

    return probe


class ProductionBootstrapDriver:
    """Assemble writer, adapter and probes into one bootstrap transaction."""

    def __init__(
        self,
        *,
        repo,
        root="/",
        deployed_root="/opt/git-relay",
        outcomes_path="/var/lib/git-relay/outcomes.json",
        builder=None,
        source=None,
        approval=None,
        classifier=None,
        command=None,
        sleep=time.sleep,
        health_probe=None,
        authenticated_read_probe=None,
        ledger_probe=None,
        steady_state_reviewed=False,
        read_token_file=None,
        staging_parent=None,
        adapter_options=None,
    ):
        self.repo = Path(repo)
        self.root = Path(root)
        self.deployed_root = Path(deployed_root)
        self.outcomes_path = outcomes_path
        self.builder = builder
        self.source = source
        self.approval = approval
        self.classifier = classifier
        self.command = command
        self.sleep = sleep
        self.health_probe = health_probe
        self.authenticated_read_probe = authenticated_read_probe
        self.ledger_probe = ledger_probe
        self.steady_state_reviewed = steady_state_reviewed
        self.read_token_file = read_token_file
        self._read_token_content = None
        self.staging_parent = staging_parent
        self.adapter_options = dict(adapter_options or {})

    def _classifier(self):
        if self.classifier is not None:
            return self.classifier
        from baseline_inventory import classify_tree

        return classify_tree

    def _snapshot_read_token(self):
        """Read the operator credential once; probe and provisioning share it."""
        if self._read_token_content is None and self.read_token_file is not None:
            try:
                self._read_token_content = Path(self.read_token_file).read_bytes()
            except OSError:
                self._read_token_content = b""
        return self._read_token_content

    def _probes(self):
        health = self.health_probe or loopback_health_probe()
        ledger = self.ledger_probe or outcomes_ledger_probe(self.outcomes_path)
        authenticated = self.authenticated_read_probe
        if authenticated is None:
            if self.read_token_file is None:
                raise Refused("bootstrap-read-probe-required")
            authenticated = front_whoami_probe(
                self.read_token_file, token_bytes=self._snapshot_read_token()
            )
        return health, ledger, authenticated

    def _provision_read_token(self, guard):
        # The reconciler unit reads its bearer from the guard state dir.
        # Install the operator-supplied credential there before arming, so
        # the timer can never start a service whose probe cannot
        # authenticate.  The bytes installed are the one snapshot the
        # qualification probe verified, never a reread.  The value is
        # never logged; the target is owner-only, like the arming receipt,
        # and the rename is made durable with a directory fsync.
        content = self._snapshot_read_token()
        if not content or not content.strip():
            raise Refused(READ_TOKEN_REFUSAL)
        target = guard.state / "read-token"
        scratch = None
        try:
            with tempfile.NamedTemporaryFile(
                "wb", dir=guard.state, delete=False
            ) as handle:
                scratch = Path(handle.name)
                os.chmod(scratch, 0o600)
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(scratch, target)
            directory_fd = os.open(guard.state, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if scratch is not None:
                scratch.unlink(missing_ok=True)

    def _arm_timer(self, guard, receipt_text):
        # Enable first: the arming receipt is written only after the enable
        # succeeds, so the receipt on disk never claims an armed timer that
        # the host did not actually enable.
        command = self.command or _default_command
        command(("systemctl", "enable", "--now", TIMER_UNIT))
        receipt_path = guard.state / ARM_RECEIPT
        scratch = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=guard.state, delete=False
            ) as handle:
                scratch = Path(handle.name)
                os.chmod(scratch, 0o600)
                handle.write(receipt_text + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(scratch, receipt_path)
        except Exception:
            # The timer is enabled but its receipt could not be recorded:
            # disable the timer again, so the host is never left armed
            # without the receipt that proves it.  A failed disable is
            # surfaced, never swallowed: the timer may still be enabled.
            try:
                command(("systemctl", "disable", "--now", TIMER_UNIT))
            except Exception as cleanup_error:
                raise RuntimeError(
                    "timer-disarm-failed-after-arming-receipt-write-failure"
                ) from cleanup_error
            raise
        finally:
            if scratch is not None:
                scratch.unlink(missing_ok=True)

    def run(self):
        """Run preconditions, the writer and the rehearsal exactly once."""
        if not (
            self.repo.is_absolute() and self.root.is_absolute() and self.deployed_root.is_absolute()
        ):
            raise Refused("absolute-bootstrap-paths-required")
        self._snapshot_read_token()
        builder = self.builder or GitObjectBuilder()
        source = self.source or GitMainSource(self.repo)
        approval = self.approval or GitHubChecksApproval(OWNER, REPO_NAME)
        try:
            report = self._classifier()(self.repo, self.deployed_root / "git-relay")
        except Refused:
            raise
        except Exception as exc:
            raise Refused("baseline-classification-failed") from exc
        if not isinstance(report, dict) or report.get("verdict") != "CLEAN":
            raise Refused("baseline-not-clean")
        baseline_commit = report.get("baseline_commit")
        if not isinstance(baseline_commit, str):
            raise Refused("baseline-not-clean")
        fetched_main = source.fetch_head()
        source.require_ancestor(baseline_commit, fetched_main)
        approved = approval.require_reviewed(fetched_main)
        health_probe, ledger_probe, authenticated_probe = self._probes()
        staging = Path(tempfile.mkdtemp(dir=self.staging_parent))
        try:
            baseline_manifest = builder.build(baseline_commit, staging / BASELINE)
            candidate_manifest = builder.build(fetched_main, staging / CANDIDATE)
            binding = reviewed_release_binding(approved, candidate_manifest)
            reviewed = {
                "sourceCommit": binding["sourceCommit"],
                "candidateInventorySha256": binding["candidateInventorySha256"],
            }
            expected = dict(builder.files)
            observed = observed_inventory(self.deployed_root, expected)
            candidate_tree = staging / CANDIDATE
            files = {
                DROP_IN_PATH: manifest_row(render_drop_in().encode()),
                SERVICE_PATH: manifest_row((candidate_tree / SERVICE_UNIT_PATH).read_bytes()),
                TIMER_PATH: manifest_row((candidate_tree / TIMER_UNIT_PATH).read_bytes()),
            }
            guard_initialization = {
                "baseline": baseline_manifest,
                "candidate": candidate_manifest,
                "fetched_main": fetched_main,
                "baseline_is_ancestor": True,
                "baseline_expected_paths": expected,
                "candidate_expected_paths": expected,
                "reviewed_release": reviewed,
                "observed": observed,
            }
            writer = BootstrapWriter(self.root, command=self.command)
            installation = writer.run(
                files=files,
                generation_sources={
                    BASELINE: staging / BASELINE,
                    CANDIDATE: staging / CANDIDATE,
                },
                guard_initialization=guard_initialization,
            )
            guard = writer.guard
            plan = guard.plan(
                fetched_main=fetched_main,
                baseline_is_ancestor=True,
                baseline_expected_paths=expected,
                candidate_expected_paths=expected,
                reviewed_release=reviewed,
                observed=observed,
            )
            if plan["verdict"] == "no-code-change":
                result = {"result": "noop"}
            else:
                adapter = SystemdRelayHostAdapter(
                    guard,
                    baseline_manifest,
                    candidate_manifest,
                    command=self.command,
                    sleep=self.sleep,
                    health_probe=health_probe,
                    authenticated_read_probe=authenticated_probe,
                    ledger_probe=ledger_probe,
                    armed=True,
                    **self.adapter_options,
                )
                result = run_systemd_candidate_once(guard, plan, adapter)
            action = rehearsal_timer_action(result)
            applied = "remain-disabled"
            blocked_by = None
            if action == "enable-after-receipt":
                if self.steady_state_reviewed:
                    applied = "enable-after-receipt"
                else:
                    blocked_by = STEADY_STATE_BLOCKER
            receipt = bootstrap_receipt(
                {"unit": installation["unit"], "files": installation["files"]},
                result,
                applied,
            )
            if applied == "enable-after-receipt":
                self._provision_read_token(guard)
                self._arm_timer(guard, receipt)
            rehearsal = {"result": result.get("result"), "phase": result.get("phase")}
            for key in ("qualified", "restored"):
                if isinstance(result.get(key), dict):
                    rehearsal[key] = result[key]
            return {
                "unit": installation["unit"],
                "baselineCommit": baseline_commit,
                "sourceCommit": fetched_main,
                "reviewedRelease": binding,
                "files": installation["files"],
                "generations": installation["generations"],
                "rehearsal": rehearsal,
                "timer": applied,
                "timerBlockedBy": blocked_by,
                "receipt": receipt,
            }
        finally:
            shutil.rmtree(staging, ignore_errors=True)


def main(argv=None):
    # Superseded: the generation-guard start path cannot deploy (launcher lock
    # contention, candidate restored on start, one release only, no builder).
    # release_install.py is the activation route.
    raise Refused("generation-guard-activation-superseded")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="local Git object repository")
    parser.add_argument("--root", default="/", help="writer root for the host transaction")
    parser.add_argument(
        "--deployed-root",
        default="/opt/git-relay",
        help="deployed payload root holding git-relay/ and scripts/",
    )
    parser.add_argument(
        "--outcomes",
        default="/var/lib/git-relay/outcomes.json",
        help="relay outcomes index read by the ledger probe",
    )
    parser.add_argument(
        "--read-token-file",
        required=True,
        help="file holding the bearer used for the authenticated front read",
    )
    parser.add_argument(
        "--steady-state-reviewed",
        action="store_true",
        help="the design authors have settled the steady-state entry",
    )
    args = parser.parse_args(argv)
    driver = ProductionBootstrapDriver(
        repo=args.repo,
        root=args.root,
        deployed_root=args.deployed_root,
        outcomes_path=args.outcomes,
        steady_state_reviewed=args.steady_state_reviewed,
        read_token_file=args.read_token_file,
    )
    receipt = driver.run()
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Refused as exc:
        print(f"refusing: {exc}", file=sys.stderr)
        raise SystemExit(2)
