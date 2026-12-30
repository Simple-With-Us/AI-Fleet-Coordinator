"""Pure state machine for reviewed Relay candidate launch and restore.

No systemd, filesystem, socket, or timer action is implemented here. The
trusted controller must hold an exclusive deployment lock, read/write each
state as one durable atomic record, and execute the one-shot launch actions
through the existing git-relay.service. A normal launcher may use only the
qualified generation, never a pending candidate.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from main_release_plan import Refused, _fixed_hex

UNIT = "git-relay.service"


@dataclass(frozen=True)
class ProcessIdentity:
    unit: str
    invocation_id: str
    boot_id: str
    pid: int
    start_ticks: int
    inventory: str

    def valid(self):
        return (
            self.unit == UNIT
            and _fixed_hex(self.invocation_id, 32)
            and _fixed_hex(self.boot_id, 32)
            and type(self.pid) is int
            and self.pid > 1
            and type(self.start_ticks) is int
            and self.start_ticks > 0
            and _fixed_hex(self.inventory, 64)
        )


@dataclass(frozen=True)
class RuntimeProof:
    before: ProcessIdentity
    after: ProcessIdentity
    health: int
    authenticated_read: bool
    in_flight: int
    unverified: int


def _prove(proof, inventory):
    if (
        not isinstance(proof, RuntimeProof)
        or not isinstance(proof.before, ProcessIdentity)
        or not isinstance(proof.after, ProcessIdentity)
        or proof.before != proof.after
        or not proof.after.valid()
        or proof.after.inventory != inventory
        or type(proof.health) is not int
        or proof.health != 200
        or proof.authenticated_read is not True
        or type(proof.in_flight) is not int
        or proof.in_flight != 0
        or type(proof.unverified) is not int
        or proof.unverified != 0
    ):
        raise Refused("same-service-runtime-proof-unqualified")
    return proof.after


@dataclass(frozen=True)
class ReleaseState:
    active: str
    phase: str = "qualified"
    candidate: str | None = None
    transaction: str | None = None
    old_process: ProcessIdentity | None = None
    candidate_invocation: str | None = None
    restore_invocation: str | None = None


def ordinary_launch(state):
    """Select only a qualified ordinary launch; pending states require controller recovery."""
    if state.phase not in {"qualified", "restored-hold"} or not _fixed_hex(state.active, 64):
        raise Refused("relay-release-recovery-required")
    return state.active


def prepare(state, *, candidate, transaction, old_proof):
    if (
        state.phase != "qualified"
        or state.candidate is not None
        or state.transaction is not None
        or not _fixed_hex(state.active, 64)
        or not _fixed_hex(candidate, 64)
        or candidate == state.active
        or not _fixed_hex(transaction, 32)
    ):
        raise Refused("relay-steady-stage-not-qualified")
    return replace(
        state,
        phase="candidate-ready",
        candidate=candidate,
        transaction=transaction,
        old_process=_prove(old_proof, state.active),
    )


def claim_candidate(state, *, transaction, invocation_id):
    """Persist the returned consumed state before admitting one candidate invocation."""
    if (
        state.phase != "candidate-ready"
        or transaction != state.transaction
        or not _fixed_hex(invocation_id, 32)
        or invocation_id == state.old_process.invocation_id
    ):
        raise Refused("relay-candidate-launch-not-available")
    return replace(
        state, phase="candidate-started", candidate_invocation=invocation_id
    ), state.candidate


def commit_candidate(state, proof):
    if state.phase != "candidate-started":
        raise Refused("relay-candidate-not-started")
    running = _prove(proof, state.candidate)
    if (
        running.invocation_id != state.candidate_invocation
        or running.boot_id != state.old_process.boot_id
    ):
        raise Refused("relay-candidate-launch-proof-mismatch")
    return ReleaseState(active=state.candidate)


def abandon_unstarted(state, proof):
    """Drop a prepared candidate that never stopped the qualified process."""
    if state.phase != "candidate-ready" or _prove(proof, state.active) != state.old_process:
        raise Refused("relay-abandon-not-available")
    return ReleaseState(active=state.active)


def rearm_restore(state):
    """A restore start that was interrupted (crash, reboot) gets one new claim."""
    if state.phase != "restore-started":
        raise Refused("relay-restore-rearm-not-available")
    return replace(state, phase="restore-ready", restore_invocation=None)


def clear_hold(state, *, transaction, proof):
    """Explicit operator clearance of a restored hold, naming its transaction."""
    if state.phase != "restored-hold" or transaction != state.transaction:
        raise Refused("relay-hold-clearance-not-available")
    _prove(proof, state.active)
    return ReleaseState(active=state.active)


def require_restore(state):
    """Fence future runs; controller must confirm candidate stop before claiming restore."""
    if state.phase not in {"candidate-ready", "candidate-started"}:
        raise Refused("relay-restore-not-available")
    return replace(state, phase="restore-ready")


def claim_restore(state, *, transaction, invocation_id):
    if (
        state.phase != "restore-ready"
        or transaction != state.transaction
        or not _fixed_hex(invocation_id, 32)
        or invocation_id in {state.old_process.invocation_id, state.candidate_invocation}
    ):
        raise Refused("relay-restore-launch-not-available")
    return replace(state, phase="restore-started", restore_invocation=invocation_id), state.active


def finish_restore(state, proof):
    if state.phase != "restore-started":
        raise Refused("relay-restore-not-started")
    running = _prove(proof, state.active)
    # A restore may complete after a reboot, so only the claimed invocation binds it.
    if running.invocation_id != state.restore_invocation:
        raise Refused("relay-restore-launch-proof-mismatch")
    return ReleaseState(active=state.active, phase="restored-hold", transaction=state.transaction)
