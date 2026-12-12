"""Offline orchestration for lifecycle notifications; no live transport is registered.

The injected store must serialize a binding across processes for the entire
call (including transport calls) and durably commit save() before returning.
Run only on an authenticated evidence stream and with a verified destination.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from credential_lifecycle_alert import (
    Action,
    Health,
    Incident,
    Intent,
    Outcome,
    Phase,
    apply_result,
    plan,
)


class Store(Protocol):
    def lock(self, binding: str) -> AbstractContextManager: ...
    def load(self, binding: str) -> Incident | None: ...
    def save(self, incident: Incident) -> None: ...


@dataclass(frozen=True)
class Result:
    intent: Intent
    outcome: Outcome
    message_id: int | None = None


class Transport(Protocol):
    """CONFIRMED means matching sender, destination and incident marker read back.

    A search miss is not NOT_SENT. Use NOT_SENT only when there is definitive
    evidence that the attempt did not write. Otherwise leave it UNCERTAIN.
    """

    def send(self, intent: Intent) -> Result: ...
    def reconcile(self, intent: Intent) -> Result: ...


def dispatch(
    binding: str,
    health: Health,
    observed_at: int,
    store: Store,
    transport: Transport,
    new_id: Callable[[], str],
) -> Incident | None:
    """Reconcile or perform at most one action, never both in one call."""
    with store.lock(binding):
        current = store.load(binding)
        if current is not None and current.binding != binding:
            raise ValueError("stored lifecycle binding mismatch")
        if current is None or current.phase is Phase.CLOSED:
            if health not in (Health.EXPIRING, Health.FAILED):
                return current
            if type(observed_at) is not int or observed_at <= (
                current.evidence_at if current else 0
            ):
                return current
            incident_id = new_id()
            if not incident_id or (current and incident_id == current.incident_id):
                raise ValueError("new lifecycle incident needs a distinct ID")
            current = Incident(binding, incident_id)
        pending, intent = plan(current, binding, health, observed_at)
        if pending != current:
            store.save(pending)
        if intent is None:
            return pending
        invoke = (
            transport.send
            if intent.action in (Action.SEND_ALERT, Action.SEND_RECOVERY)
            else transport.reconcile
        )
        try:
            result = invoke(intent)
        except (OSError, TimeoutError):
            return pending
        if not isinstance(result, Result) or result.intent != intent:
            return pending
        final = apply_result(pending, intent, result.outcome, result.message_id)
        if final != pending:
            store.save(final)
        return final
