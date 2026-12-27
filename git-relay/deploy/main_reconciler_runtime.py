"""Scoped dry-run runtime for the GitHub-main Relay reconciler.

This module is the runtime boundary that can be qualified offline.  It drives
the reviewed pure planner and generation guard through the exact same-service
sequence, while refusing any adapter that declares live effects.  A production
systemd adapter is deliberately not supplied here; it must be reviewed and
installed by the separately authorized bootstrap.
"""

from __future__ import annotations

import hashlib

from main_reconciler import (
    RESTORE_PENDING,
    STEADY,
    decide_candidate,
    decide_restore,
    plan_steady,
)
from main_release_plan import Refused

UNIT = "git-relay.service"


class CandidateStartFailed(Exception):
    """The one bounded candidate start did not produce a service receipt."""


def generation_digest(label, manifest):
    return hashlib.sha256((label + ":" + manifest["sourceCommit"]).encode()).hexdigest()


def _require_unit(adapter):
    if getattr(adapter, "unit", None) != UNIT:
        raise Refused("wrong-service-unit")


def _require_dry_run(adapter):
    if getattr(adapter, "live_effects", None) is not False:
        raise Refused("live-runtime-adapter-not-reviewed")
    _require_unit(adapter)


def _require_live(adapter):
    if getattr(adapter, "live_effects", None) is not True:
        raise Refused("dry-run-adapter-cannot-run-live")
    _require_unit(adapter)


def run_steady_once(
    guard,
    baseline,
    candidate,
    observed,
    *,
    fetched_main,
    baseline_is_ancestor,
    baseline_expected_paths,
    candidate_expected_paths,
    reviewed_release,
    adapter,
):
    """Plan one steady-state transition and execute it against a dry-run host."""
    _require_dry_run(adapter)
    transition = plan_steady(
        baseline,
        candidate,
        observed,
        fetched_main=fetched_main,
        baseline_is_ancestor=baseline_is_ancestor,
        baseline_expected_paths=baseline_expected_paths,
        candidate_expected_paths=candidate_expected_paths,
        reviewed_release=reviewed_release,
    )
    if transition["action"] == "noop":
        return {"result": "noop", "phase": STEADY, "trace": adapter.trace}
    return run_candidate_once(guard, transition["admission"], adapter)


def _execute_candidate_once(guard, plan, adapter):
    adapter.preflight(plan)
    ticket = adapter.stage_candidate(plan)
    try:
        proof = adapter.start_existing_service_once(ticket, plan)
    except CandidateStartFailed:
        decision = decide_candidate(plan, start_failed=True)
        if decision["phase"] != RESTORE_PENDING:
            raise Refused("restore-decision-not-bound")
        restored_proof = adapter.restore_baseline(plan)
        restored = decide_restore(plan, restored_proof)
        return {
            "result": "restored",
            "phase": restored["phase"],
            "restored": restored["restored"],
            "trace": adapter.trace,
        }
    decision = decide_candidate(plan, proof)
    if decision["action"] != "commit-candidate":
        raise Refused("candidate-receipt-not-qualified")
    adapter.commit_candidate(ticket, decision["qualified"])
    return {
        "result": "committed",
        "phase": STEADY,
        "qualified": decision["qualified"],
        "trace": adapter.trace,
    }


def run_candidate_once(guard, plan, adapter):
    """Run one bounded transition against the dry-run host seam only."""
    _require_dry_run(adapter)
    return _execute_candidate_once(guard, plan, adapter)


def run_live_candidate_once(guard, plan, adapter):
    """Run one bounded transition through a separately reviewed live adapter."""
    _require_live(adapter)
    return _execute_candidate_once(guard, plan, adapter)


class DryRunHostAdapter:
    """In-memory host adapter that records effects instead of performing them."""

    live_effects = False
    unit = UNIT

    def __init__(
        self,
        guard,
        baseline,
        candidate,
        *,
        old_healthy=True,
        authenticated_old_read=True,
        in_flight_writes=0,
        unverified_writes=0,
        fail_candidate_start=False,
    ):
        self.guard = guard
        self.baseline = baseline
        self.candidate = candidate
        self.old_healthy = old_healthy
        self.authenticated_old_read = authenticated_old_read
        self.in_flight_writes = in_flight_writes
        self.unverified_writes = unverified_writes
        self.fail_candidate_start = fail_candidate_start
        self.trace = []

    def preflight(self, plan):
        if not self.old_healthy or not self.authenticated_old_read:
            raise Refused("old-runtime-not-qualified")
        if self.in_flight_writes or self.unverified_writes:
            raise Refused("relay-writes-not-quiescent")
        self.guard.verify_generation("baseline")
        self.guard.verify_generation("candidate")
        self.trace.append(("preflight", self.unit, plan["sourceCommit"]))

    def stage_candidate(self, plan):
        ticket = self.guard.prepare(ticket_id="a" * 32)
        self.trace.append(("stage-candidate", self.unit, plan["candidateInventorySha256"]))
        return ticket

    def start_existing_service_once(self, ticket, plan):
        self.trace.append(("stop", self.unit, ticket))
        if self.fail_candidate_start:
            self.trace.append(("start-failed", self.unit, ticket))
            raise CandidateStartFailed("candidate start failed")
        self.trace.append(("start", self.unit, ticket))
        return {
            "sourceCommit": plan["sourceCommit"],
            "candidateInventorySha256": plan["candidateInventorySha256"],
            "serviceGeneration": generation_digest("candidate", self.candidate),
            "previousGeneration": generation_digest("baseline", self.baseline),
            "outstandingWritesBefore": 0,
            "unverifiedWritesAfter": 0,
            "health": 200,
            "authenticatedRead": True,
        }

    def commit_candidate(self, ticket, qualified):
        self.guard.commit_start(ticket, started=True)
        self.trace.append(("commit", self.unit, qualified["serviceGeneration"]))

    def restore_baseline(self, plan):
        selected = self.guard.recover()
        if selected != "baseline":
            raise Refused("baseline-restore-not-selected")
        self.trace.append(("restore", self.unit, plan["baselineCommit"]))
        self.trace.append(("start", self.unit, "baseline"))
        return {
            "baselineCommit": plan["baselineCommit"],
            "restoredInventorySha256": plan["beforeInventorySha256"],
            "serviceGeneration": generation_digest("restored-baseline", self.baseline),
            "failedGeneration": generation_digest("candidate", self.candidate),
            "unverifiedWritesAfter": 0,
            "health": 200,
            "authenticatedRead": True,
        }
