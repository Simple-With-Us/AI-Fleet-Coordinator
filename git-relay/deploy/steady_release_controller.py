"""Rehearsable Relay controller. No live adapter comes from this module.

The launcher entry must be fixed and separate from the active payload. The
adapter supplies the observed systemd job, exact invocation and fully bound
loopback/runtime proof. A boolean arming marker or success from systemctl alone
is never a receipt. The live systemd service remains disarmed until those
production adapters and the explicit arming receipt have a separate review.
"""

from __future__ import annotations

import os
from pathlib import Path

from main_release_plan import Refused, _validate_manifest, inventory_digest
from steady_release_stager import stage_inactive, verify_payload
from steady_release_state import (
    UNIT,
    _prove,
    claim_candidate,
    claim_restore,
    commit_candidate,
    finish_restore,
    ordinary_launch,
    prepare,
    rearm_restore,
    require_restore,
)


class CandidateRejected(Exception):
    """Known failure after the bounded candidate service start was attempted."""


def claim_launch(journal, *, transaction, invocation_id, kind):
    """Atomically consume one selected invocation; an ordinary start cannot claim it.

    A trusted pre-start adapter must first bind this invocation to the exact
    controller-owned systemd job. Arbitrary process environment variables are
    not that binding. Rehearsal calls this through its simulated job runner.
    """
    with journal.locked() as state:
        old = state.load()
        if kind == "candidate":
            new, inventory = claim_candidate(
                old, transaction=transaction, invocation_id=invocation_id
            )
        elif kind == "restore":
            new, inventory = claim_restore(
                old, transaction=transaction, invocation_id=invocation_id
            )
        else:
            raise Refused("relay-launch-kind-not-authorized")
        state.replace(old, new)
    return inventory


def rehearse_steady_once(
    journal, store, transition, baseline, candidate, expected_paths, pinned_blobs, host
):
    """Stage, exercise a candidate launch, then commit or do one verified restore.

    The injected host must exercise the same named service and refuse a stop
    when jobs, process identity, or ledger safety are unknown. Neither a stale
    in-progress transaction nor a failed restore can start a new candidate.
    No commit error is interpreted as candidate-start failure: the journal may
    already have committed, so that condition goes to recovery inspection.
    """
    if getattr(host, "live_effects", None) is not False or getattr(host, "unit", None) != UNIT:
        raise Refused("relay-steady-live-adapter-not-reviewed")
    with host.deployment_lock():
        return steady_once_locked(
            journal, store, transition, baseline, candidate, expected_paths, pinned_blobs, host
        )


def steady_once_locked(
    journal, store, transition, baseline, candidate, expected_paths, pinned_blobs, host
):
    """The transaction itself; the caller already holds the deployment lock."""
    initial = journal.load()
    if initial.phase != "qualified" or ordinary_launch(initial) != inventory_digest(
        baseline["files"]
    ):
        raise Refused("relay-established-baseline-not-qualified")
    if not isinstance(transition, dict):
        raise Refused("relay-steady-plan-required")
    rollback = Path(store) / initial.active
    verify_payload(rollback, baseline, os.geteuid())
    if transition.get("action") == "noop":
        admission = transition.get("admission")
        if (
            not isinstance(admission, dict)
            or admission.get("verdict") != "no-code-change"
            or admission.get("beforeInventorySha256") != initial.active
            or admission.get("candidateInventorySha256") != initial.active
            or inventory_digest(_validate_manifest(candidate, expected_paths)) != initial.active
            or admission.get("sourceCommit") != candidate["sourceCommit"]
        ):
            raise Refused("relay-noop-plan-not-bound")
        _prove(host.prove_running(initial.active), initial.active)
        verify_payload(rollback, baseline, os.geteuid())
        return {"result": "noop", "inventory": initial.active}
    path = stage_inactive(store, transition, candidate, expected_paths, pinned_blobs)
    tx = host.fresh_transaction()
    old_proof = host.prove_running(initial.active)
    pending = prepare(initial, candidate=path.name, transaction=tx, old_proof=old_proof)
    with journal.locked() as state:
        state.replace(initial, pending)
    host.establish_stopped_for_candidate(old_proof.after)
    try:
        proof = host.start_once("candidate", tx, claim_launch)
    except CandidateRejected:
        # An ambiguous stop or dirty-write condition prevents automatic restore.
        # Do not mark restore-ready before this independent process/ledger gate.
        host.establish_safe_for_restore(journal.load())
        # The stop above ends any automatic restart, so this read is final.
        # A restart before it may already have claimed the restore.
        failed = journal.load()
        verify_payload(rollback, baseline, os.geteuid())
        restore = (
            rearm_restore(failed)
            if failed.phase == "restore-started"
            else require_restore(failed)
        )
        with journal.locked() as state:
            state.replace(failed, restore)
        proof = host.start_once("restore", tx, claim_launch)
        restoring = journal.load()
        done = finish_restore(restoring, proof)
        with journal.locked() as state:
            state.replace(restoring, done)
        return {"result": "restored-hold", "inventory": done.active}
    claimed = journal.load()
    commit = commit_candidate(claimed, proof)
    with journal.locked() as state:
        state.replace(claimed, commit)
    return {"result": "committed", "inventory": commit.active}
