"""Pure decisions for one credential lifecycle incident. No I/O or live wiring.

The caller must validate evidence provenance, binding, and freshness before
calling plan(). Keep state separate from Doctor posts. A future dispatcher
must persist the pending intent atomically before sending and serialize work
per binding. After a crash or timeout, reconcile that intent; never assume
an interrupted write was refused. This module does not provide persistence
or prove any notification was delivered. Recheck current trusted evidence
before any new send. If a pending recovery was delivered and a newer fault
has since appeared, close only the old incident and open a new incident.
A future scheduler must retain that newer fault until reconciliation.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum


class Health(Enum):
    UNKNOWN = "unknown"
    HEALTHY = "healthy"
    EXPIRING = "expiring"
    FAILED = "failed"


class Phase(Enum):
    NEW = "new"
    ALERT_PENDING = "alert-pending"
    ALERTED = "alerted"
    RECOVERY_PENDING = "recovery-pending"
    CLOSED = "closed"


class Action(Enum):
    SEND_ALERT = "send-alert"
    SEND_RECOVERY = "send-recovery"
    RECONCILE_ALERT = "reconcile-alert"
    RECONCILE_RECOVERY = "reconcile-recovery"


class Outcome(Enum):
    CONFIRMED = "confirmed"
    NOT_SENT = "not-sent"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True)
class Incident:
    # IDs are opaque, value-free, and unique within the lifecycle sender's state.
    binding: str
    incident_id: str
    phase: Phase = Phase.NEW
    attempt: int = 0
    evidence_at: int = 0
    alert_message_id: int | None = None
    recovery_message_id: int | None = None


@dataclass(frozen=True)
class Intent:
    action: Action
    binding: str
    incident_id: str
    attempt: int


def _intent(incident, action):
    return Intent(action, incident.binding, incident.incident_id, incident.attempt)


def plan(incident, binding, health, observed_at):
    """Return (state before dispatch, intent). UNKNOWN cannot open or clear an alert."""
    if binding != incident.binding:
        return incident, None
    if incident.phase is Phase.ALERT_PENDING:
        return incident, _intent(incident, Action.RECONCILE_ALERT)
    if incident.phase is Phase.RECOVERY_PENDING:
        return incident, _intent(incident, Action.RECONCILE_RECOVERY)
    if type(observed_at) is not int or observed_at <= 0 or observed_at < incident.evidence_at:
        return incident, None
    if incident.phase is Phase.NEW and health in (Health.EXPIRING, Health.FAILED):
        pending = replace(
            incident,
            phase=Phase.ALERT_PENDING,
            attempt=incident.attempt + 1,
            evidence_at=observed_at,
        )
        return pending, _intent(pending, Action.SEND_ALERT)
    if (
        incident.phase is Phase.ALERTED
        and health is Health.HEALTHY
        and observed_at > incident.evidence_at
    ):
        pending = replace(
            incident,
            phase=Phase.RECOVERY_PENDING,
            attempt=incident.attempt + 1,
            evidence_at=observed_at,
        )
        return pending, _intent(pending, Action.SEND_RECOVERY)
    if incident.phase is Phase.ALERTED and health in (Health.EXPIRING, Health.FAILED):
        # A healthy observation older than a newer fault cannot clear this incident.
        return replace(incident, evidence_at=observed_at), None
    return incident, None


def apply_result(incident, intent, outcome, message_id=None):
    """Use only a matched result confirmed by the transport or independent reconciliation."""
    if not isinstance(intent, Intent) or (intent.binding, intent.incident_id, intent.attempt) != (
        incident.binding,
        incident.incident_id,
        incident.attempt,
    ):
        return incident
    is_alert = incident.phase is Phase.ALERT_PENDING and intent.action in (
        Action.SEND_ALERT,
        Action.RECONCILE_ALERT,
    )
    is_recovery = incident.phase is Phase.RECOVERY_PENDING and intent.action in (
        Action.SEND_RECOVERY,
        Action.RECONCILE_RECOVERY,
    )
    if not (is_alert or is_recovery):
        return incident
    if outcome is Outcome.CONFIRMED and type(message_id) is int and message_id > 0:
        if is_alert:
            return replace(incident, phase=Phase.ALERTED, alert_message_id=message_id)
        # The recovery contract posts a distinct message, not an edit of the alert.
        if message_id != incident.alert_message_id:
            return replace(incident, phase=Phase.CLOSED, recovery_message_id=message_id)
    if outcome is Outcome.NOT_SENT and message_id is None:
        return replace(incident, phase=Phase.NEW if is_alert else Phase.ALERTED)
    return incident
