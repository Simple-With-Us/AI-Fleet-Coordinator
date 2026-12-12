"""Offline verification of authenticated lifecycle notification readback.

The adapter must supply the complete set of exact-marker candidates in the
approved destination from an authenticated read. No read, send, or configuration
is performed here. Message acceptance is not a human read receipt.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from credential_lifecycle_alert import Action, Intent, Outcome
from credential_lifecycle_dispatch import Result


@dataclass(frozen=True)
class Audience:
    sender_id: int
    destination_id: int
    topic: str


@dataclass(frozen=True)
class Candidate:
    message_id: int
    audience: Audience
    marker: str


def marker_for(intent: Intent) -> str:
    """Derive the same marker for sending and reconciling the same attempt."""
    kind = "alert" if intent.action in (Action.SEND_ALERT, Action.RECONCILE_ALERT) else "recovery"
    values = json.dumps(
        [intent.binding, intent.incident_id, intent.attempt, kind], separators=(",", ":")
    )
    return "lifecycle-v1:" + hashlib.sha256(values.encode()).hexdigest()


def verify_readback(
    intent: Intent,
    audience: Audience,
    candidates: list[Candidate],
    *,
    complete: bool,
    expected_message_id: int | None = None,
) -> Result:
    """Ambiguity, partial reads, mismatches and search misses remain uncertain."""
    unknown = Result(intent, Outcome.UNCERTAIN)
    marker = marker_for(intent)
    if (
        complete is not True
        or type(audience.sender_id) is not int
        or audience.sender_id <= 0
        or type(audience.destination_id) is not int
        or audience.destination_id <= 0
        or not audience.topic
        or len(candidates) != 1
    ):
        return unknown
    candidate = candidates[0]
    if (
        candidate.marker != marker
        or candidate.audience != audience
        or type(candidate.audience.sender_id) is not int
        or type(candidate.audience.destination_id) is not int
        or type(candidate.message_id) is not int
        or candidate.message_id <= 0
    ):
        return unknown
    if expected_message_id is not None and (
        type(expected_message_id) is not int or expected_message_id != candidate.message_id
    ):
        return unknown
    if intent.action in (Action.SEND_ALERT, Action.SEND_RECOVERY) and expected_message_id is None:
        return unknown
    return Result(intent, Outcome.CONFIRMED, candidate.message_id)
