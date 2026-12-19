"""Strict fixed-shape APNs payload builders and validators (design section 2, Push Notifications).

The push relay enforces two exact shapes and rejects every other key or value:
1. Alert shape: fixed generic alert (`Muster` / `Muster has an update`), `mutable-content: 1`,
   `content-available: 1`, and a single opaque sealed event blob (<= 4,096 raw bytes).
2. Live Activity update shape: `event: "update"` only (never `start` or `end`), `content-state`
   carrying exclusively `stage` (`queued`, `planning`, `awaitingApproval`, `running`) and `at`,
   with no `alert` field and no `stale-date` override.
"""

from __future__ import annotations

import base64
import calendar
import datetime
import re
from dataclasses import dataclass
from typing import Any

FIXED_ALERT_TITLE = "Muster"
FIXED_ALERT_BODY = "Muster has an update"
MAX_SEALED_EVENT_BYTES = 4_096
ALLOWED_ALERT_PRIORITIES = frozenset((5, 10))
ALLOWED_LIVE_ACTIVITY_STAGES = frozenset(("queued", "planning", "awaitingApproval", "running"))

_DEVICE_ID_RE = re.compile(r"^d-[0-9a-f]{24}$")
_APNS_TOKEN_RE = re.compile(r"^[0-9a-f]{64,256}$")
_ISO_UTC_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")


class ShapeValidationError(ValueError):
    """Raised when an incoming push request violates either fixed shape contract."""

    def __init__(self, field: str, reason: str) -> None:
        self.field = field
        self.reason = reason
        super().__init__(f"invalid {field}: {reason}")


@dataclass(frozen=True)
class AlertPushRequest:
    device_id: str
    device_token: str
    sealed_event_bytes: bytes
    priority: int

    @property
    def sealed_event_b64(self) -> str:
        return base64.b64encode(self.sealed_event_bytes).decode("ascii")


@dataclass(frozen=True)
class LiveActivityUpdateRequest:
    activity_token: str
    stage: str
    at: str
    timestamp_unix: int


@dataclass(frozen=True)
class APNsMessage:
    token: str
    headers: dict[str, str]
    payload: dict[str, Any]


def _parse_iso_utc(text: Any) -> int:
    if type(text) is not str or not _ISO_UTC_RE.fullmatch(text):
        raise ShapeValidationError("at", "must be YYYY-MM-DDTHH:MM:SSZ")
    try:
        dt = datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ShapeValidationError("at", "invalid calendar timestamp") from exc
    return int(calendar.timegm(dt.timetuple()))


def _decode_bounded_blob(raw: Any) -> bytes:
    if type(raw) is not str or not raw:
        raise ShapeValidationError("sealed_event_b64", "must be a non-empty base64 string")
    # Maximum base64 length for 4,096 bytes is 5,464 characters.
    if len(raw) > 5_464:
        raise ShapeValidationError("sealed_event_b64", "exceeds 4 KiB maximum")
    try:
        decoded = base64.b64decode(raw.encode("ascii"), validate=True)
    except Exception as exc:
        raise ShapeValidationError("sealed_event_b64", "invalid base64 encoding") from exc
    if not (1 <= len(decoded) <= MAX_SEALED_EVENT_BYTES):
        raise ShapeValidationError("sealed_event_b64", "decoded blob must be 1..4096 bytes")
    return decoded


def parse_alert_request(doc: Any) -> AlertPushRequest:
    """Validate an incoming Hub alert-push request against the exact alert contract."""
    if type(doc) is not dict:
        raise ShapeValidationError("body", "must be a JSON object")
    expected_keys = {"device_id", "device_token", "sealed_event_b64", "priority"}
    actual_keys = set(doc.keys())
    unknown = sorted(actual_keys - expected_keys)
    if unknown:
        raise ShapeValidationError(unknown[0], "unknown field is forbidden")
    missing = sorted(expected_keys - actual_keys)
    if missing:
        raise ShapeValidationError(missing[0], "required field is missing")

    device_id = doc["device_id"]
    if type(device_id) is not str or not _DEVICE_ID_RE.fullmatch(device_id):
        raise ShapeValidationError("device_id", "must match d-<24 lowercase hex>")

    device_token = doc["device_token"]
    if type(device_token) is not str or not _APNS_TOKEN_RE.fullmatch(device_token):
        raise ShapeValidationError("device_token", "must be 64..256 lowercase hex")

    priority = doc["priority"]
    if type(priority) is not int or priority not in ALLOWED_ALERT_PRIORITIES:
        raise ShapeValidationError("priority", "must be integer 5 or 10")

    blob = _decode_bounded_blob(doc["sealed_event_b64"])
    return AlertPushRequest(
        device_id=device_id,
        device_token=device_token,
        sealed_event_bytes=blob,
        priority=priority,
    )


def parse_live_activity_request(doc: Any) -> LiveActivityUpdateRequest:
    """Validate an incoming Hub Live Activity update against the exact update contract."""
    if type(doc) is not dict:
        raise ShapeValidationError("body", "must be a JSON object")
    expected_keys = {"activity_token", "stage", "at"}
    actual_keys = set(doc.keys())
    unknown = sorted(actual_keys - expected_keys)
    if unknown:
        raise ShapeValidationError(unknown[0], "unknown field is forbidden")
    missing = sorted(expected_keys - actual_keys)
    if missing:
        raise ShapeValidationError(missing[0], "required field is missing")

    activity_token = doc["activity_token"]
    if type(activity_token) is not str or not _APNS_TOKEN_RE.fullmatch(activity_token):
        raise ShapeValidationError("activity_token", "must be 64..256 lowercase hex")

    stage = doc["stage"]
    if type(stage) is not str or stage not in ALLOWED_LIVE_ACTIVITY_STAGES:
        raise ShapeValidationError(
            "stage", "must be one of queued, planning, awaitingApproval, running"
        )

    at_text = doc["at"]
    timestamp_unix = _parse_iso_utc(at_text)
    return LiveActivityUpdateRequest(
        activity_token=activity_token,
        stage=stage,
        at=at_text,
        timestamp_unix=timestamp_unix,
    )


def build_alert_apns_message(req: AlertPushRequest, *, apns_topic: str) -> APNsMessage:
    """Construct the fixed alert APNs message with zero caller-supplied alert text."""
    return APNsMessage(
        token=req.device_token,
        headers={
            "apns-push-type": "alert",
            "apns-priority": str(req.priority),
            "apns-topic": apns_topic,
        },
        payload={
            "aps": {
                "alert": {
                    "title": FIXED_ALERT_TITLE,
                    "body": FIXED_ALERT_BODY,
                },
                "mutable-content": 1,
                "content-available": 1,
            },
            "muster_event": req.sealed_event_b64,
        },
    )


def build_live_activity_apns_message(
    req: LiveActivityUpdateRequest, *, apns_topic: str
) -> APNsMessage:
    """Construct the fixed Live Activity update APNs message (`update` only, no `alert`)."""
    return APNsMessage(
        token=req.activity_token,
        headers={
            "apns-push-type": "liveactivity",
            "apns-priority": "10",
            "apns-topic": f"{apns_topic}.push-type.liveactivity",
        },
        payload={
            "aps": {
                "timestamp": req.timestamp_unix,
                "event": "update",
                "content-state": {
                    "stage": req.stage,
                    "at": req.at,
                },
            }
        },
    )
