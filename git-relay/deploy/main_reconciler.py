"""Pure planning seam for GitHub-main-driven Relay reconciliation.

This module performs no network, filesystem or systemd I/O.  The future host
adapter supplies exact fetched-main evidence, build manifests, observed current
inventory and runtime receipts; these functions return the only allowed next
transition or refuse.  That keeps the integration testable before any one-time
bootstrap is authorized.
"""

from __future__ import annotations

from main_release_plan import Refused, plan_release
from main_release_receipt import qualify_rollback, qualify_service

STEADY = "steady"
CANDIDATE_PENDING = "candidate-pending"
RESTORE_PENDING = "restore-pending"
_PHASES = frozenset({STEADY, CANDIDATE_PENDING, RESTORE_PENDING})

_STAGE_STEPS = (
    "fetch-attested-main",
    "build-candidate-from-pinned-git-objects",
    "verify-complete-inventory",
    "stage-in-inactive-sealed-generation",
    "start-existing-service-once",
    "collect-service-receipt",
    "commit-or-restore",
)


def _phase(value):
    if value not in _PHASES:
        raise Refused("invalid-reconcile-phase")
    return value


def plan_steady(
    baseline,
    candidate,
    observed,
    *,
    fetched_main,
    baseline_is_ancestor,
    baseline_expected_paths,
    candidate_expected_paths,
    reviewed_release,
):
    """Return the next steady-state action for one existing Relay service."""
    admission = plan_release(
        baseline,
        candidate,
        observed,
        fetched_main=fetched_main,
        baseline_is_ancestor=baseline_is_ancestor,
        baseline_expected_paths=baseline_expected_paths,
        candidate_expected_paths=candidate_expected_paths,
        reviewed_release=reviewed_release,
    )
    if admission["verdict"] == "no-code-change":
        return {"action": "noop", "phase": STEADY, "admission": admission}
    return {
        "action": "stage-candidate",
        "phase": CANDIDATE_PENDING,
        "admission": admission,
        "steps": _STAGE_STEPS,
    }


def decide_candidate(plan, proof=None, *, start_failed=False):
    """Commit a started candidate, wait for proof, or require restore."""
    if not isinstance(plan, dict) or plan.get("verdict") != "candidate":
        raise Refused("candidate-plan-required")
    if start_failed:
        return {"action": "restore-baseline", "phase": RESTORE_PENDING}
    if proof is None:
        return {"action": "await-service-receipt", "phase": CANDIDATE_PENDING}
    return {
        "action": "commit-candidate",
        "phase": STEADY,
        "qualified": qualify_service(plan, proof),
    }


def decide_restore(plan, proof):
    """Bind a restored-service receipt to the exact baseline inventory."""
    if not isinstance(plan, dict) or plan.get("verdict") != "candidate":
        raise Refused("candidate-plan-required")
    return {
        "action": "mark-restored",
        "phase": STEADY,
        "restored": qualify_rollback(plan, proof),
    }


def decide_committed_generation(
    *,
    health_ok,
    authenticated_read,
    unverified_writes=0,
    within_qualification_window,
):
    """Return the conservative recovery policy for a committed generation."""
    if not isinstance(unverified_writes, int) or unverified_writes < 0:
        raise Refused("committed-ledger-not-proven")
    if within_qualification_window is not True and within_qualification_window is not False:
        raise Refused("committed-qualification-window-required")
    if health_ok is True and authenticated_read is True and unverified_writes == 0:
        return {"action": "remain-qualified", "timer": "remain-enabled"}
    if unverified_writes:
        return {"action": "hold-for-operator", "timer": "disable"}
    if within_qualification_window:
        return {"action": "restore-last-qualified", "timer": "disable"}
    return {"action": "await-reviewed-revert", "timer": "disable"}


def transition(phase, *args, **kwargs):
    """Single entry point used by the future timer/webhook host adapter."""
    phase = _phase(phase)
    if phase == STEADY:
        return plan_steady(*args, **kwargs)
    if phase == CANDIDATE_PENDING:
        return decide_candidate(*args, **kwargs)
    return decide_restore(*args, **kwargs)
