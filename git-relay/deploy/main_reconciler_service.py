"""Steady-state entry point for the reviewed-main Relay reconciler unit.

The unit runs this entry from the known-good baseline generation, never from
the candidate slot the next deploy overwrites.  It is gated on the arming
receipt the one-time bootstrap wrote; without that receipt it refuses before
any host effect.

Each run holds the generation guard's lock for the whole transaction: settle
the guard (recover, then promote a committed candidate into the baseline
slot), fetch and bind reviewed main, plan the steady transition against the
promoted baseline, stage the new candidate, and run one bounded live switch
through the production systemd adapter.  A restored switch — or any failure
inside the switch window — disables the timer, so a human looks before the
reconciler tries again; a committed or noop run leaves the timer enabled.

The authenticated read probe's bearer comes from the read-token file the
unit names in its ExecStart: ``state/read-token`` inside the guard root,
placed there by the same activation transaction that writes the arming
receipt beside it.  The bearer is read at call time and never stored,
returned or logged.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from host_generation_guard import BASELINE, CANDIDATE, HostGenerationGuard
from main_reconciler import plan_steady
from main_reconciler_systemd import SystemdRelayHostAdapter, run_systemd_candidate_once
from main_reconciler_trigger import (
    GitHubChecksApproval,
    GitMainSource,
    reviewed_release_binding,
)
from main_release_plan import Refused

ARM_RECEIPT = "reconciler-armed"


def _bootstrap_driver():
    """Import the bootstrap driver lazily: it imports ARM_RECEIPT from here."""
    import main_reconciler_bootstrap_driver

    return main_reconciler_bootstrap_driver


def _default_command(args):
    return subprocess.check_output(list(args), stderr=subprocess.STDOUT, text=True, timeout=30)


class SteadyReconciler:
    """One steady-state tick of the generation-guard reconciler."""

    def __init__(
        self,
        *,
        root,
        repo,
        outcomes_path="/var/lib/git-relay/outcomes.json",
        read_token_file=None,
        builder=None,
        source=None,
        approval=None,
        command=None,
        sleep=time.sleep,
        health_probe=None,
        authenticated_read_probe=None,
        ledger_probe=None,
        staging_parent=None,
        adapter_options=None,
    ):
        self.root = Path(root)
        self.repo = Path(repo)
        self.outcomes_path = outcomes_path
        self.read_token_file = read_token_file
        self.builder = builder
        self.source = source
        self.approval = approval
        self.command = command
        self.sleep = sleep
        self.health_probe = health_probe
        self.authenticated_read_probe = authenticated_read_probe
        self.ledger_probe = ledger_probe
        self.staging_parent = staging_parent
        self.adapter_options = dict(adapter_options or {})

    def _probes(self):
        driver = _bootstrap_driver()
        health = self.health_probe or driver.loopback_health_probe()
        ledger = self.ledger_probe or driver.outcomes_ledger_probe(self.outcomes_path)
        authenticated = self.authenticated_read_probe
        if authenticated is None:
            if self.read_token_file is None:
                raise Refused("steady-read-probe-required")
            authenticated = driver.front_whoami_probe(self.read_token_file)
        return health, ledger, authenticated

    def _disable_timer(self):
        command = self.command or _default_command
        command(("systemctl", "disable", "--now", _bootstrap_driver().TIMER_UNIT))

    def run(self):
        """Run one locked steady-state tick and return its receipt."""
        if not (self.root.is_absolute() and self.repo.is_absolute()):
            raise Refused("absolute-reconciler-paths-required")
        guard = HostGenerationGuard(self.root)
        with guard.locked():
            return self._run_locked(guard)

    def _run_locked(self, guard):
        settled = guard.recover()
        promoted_from = None
        if settled == CANDIDATE:
            promoted_from = guard.promote()
        baseline = guard.load_manifest(BASELINE)
        baseline_commit = baseline["sourceCommit"]
        driver = _bootstrap_driver()
        builder = self.builder or driver.GitObjectBuilder()
        source = self.source or GitMainSource(self.repo)
        approval = self.approval or GitHubChecksApproval(driver.OWNER, driver.REPO_NAME)
        fetched_main = source.fetch_head()
        source.require_ancestor(baseline_commit, fetched_main)
        approved = approval.require_reviewed(fetched_main)
        health, ledger, authenticated = self._probes()
        staging = Path(tempfile.mkdtemp(dir=self.staging_parent))
        try:
            candidate = builder.build(fetched_main, staging / CANDIDATE)
            binding = reviewed_release_binding(approved, candidate)
            reviewed = {
                "sourceCommit": binding["sourceCommit"],
                "candidateInventorySha256": binding["candidateInventorySha256"],
            }
            expected = dict(builder.files)
            observed = driver.observed_inventory(guard.generation_path(BASELINE), expected)
            transition = plan_steady(
                baseline,
                candidate,
                observed,
                fetched_main=fetched_main,
                baseline_is_ancestor=True,
                baseline_expected_paths=expected,
                candidate_expected_paths=expected,
                reviewed_release=reviewed,
            )
            if transition["action"] == "noop":
                return {
                    "result": "noop",
                    "baselineCommit": baseline_commit,
                    "sourceCommit": fetched_main,
                    "promotedFrom": promoted_from,
                    "timer": "remain-enabled",
                }
            try:
                guard.stage_candidate(candidate, staging / CANDIDATE)
                adapter = SystemdRelayHostAdapter(
                    guard,
                    baseline,
                    candidate,
                    command=self.command,
                    sleep=self.sleep,
                    health_probe=health,
                    authenticated_read_probe=authenticated,
                    ledger_probe=ledger,
                    armed=True,
                    **self.adapter_options,
                )
                result = run_systemd_candidate_once(guard, transition["admission"], adapter)
            except Exception:
                self._disable_timer()
                raise
            restored = result.get("result") == "restored"
            if restored:
                self._disable_timer()
            return {
                "result": result.get("result"),
                "baselineCommit": baseline_commit,
                "sourceCommit": fetched_main,
                "promotedFrom": promoted_from,
                "timer": "disabled" if restored else "remain-enabled",
            }
        finally:
            shutil.rmtree(staging, ignore_errors=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, help="sealed generation root")
    parser.add_argument("--repo", required=True, help="local Git object repository")
    parser.add_argument(
        "--outcomes",
        default="/var/lib/git-relay/outcomes.json",
        help="relay outcomes index the ledger probe reads",
    )
    parser.add_argument(
        "--read-token-file",
        default=None,
        help="file holding the relay read bearer for the authenticated probe",
    )
    args = parser.parse_args(argv)
    root = Path(args.root)
    repo = Path(args.repo)
    if not root.is_absolute() or not repo.is_absolute():
        raise Refused("absolute-reconciler-paths-required")
    if not (root / "state" / ARM_RECEIPT).is_file():
        raise Refused("main-reconciler-not-armed")
    reconciler = SteadyReconciler(
        root=root,
        repo=repo,
        outcomes_path=args.outcomes,
        read_token_file=args.read_token_file,
    )
    receipt = reconciler.run()
    print(json.dumps(receipt, sort_keys=True))
    return receipt


if __name__ == "__main__":
    try:
        main()
    except Refused as exc:
        print(f"refusing: {exc}")
        raise SystemExit(2)
