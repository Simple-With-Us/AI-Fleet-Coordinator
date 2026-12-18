"""Hub audit rows, exactly the fields the design allows.

Each row carries: time, device id, request or job id, host, class
(read request | read job | change job | trust list), state and
durations.  It never carries an action, a target, a plan or a result.
`record` validates every row against that contract and refuses
anything else, so a caller cannot grow this table into a behaviour
log.  Envelope spool movements carry none of these classes and are
deliberately not audited.
"""

from __future__ import annotations

import json
import re

from .db import utc_now

ALLOWED_FIELDS = ("time", "device_id", "request_or_job_id", "host", "class", "state", "durations")
ALLOWED_FIELD_SET = frozenset(ALLOWED_FIELDS)
FORBIDDEN_FIELDS = ("action", "target", "plan", "result")
CLASSES = ("read request", "read job", "change job", "trust list")
STATES = ("queued", "claimed", "reclaimed", "stored", "refused")

_DURATION_NAME_RE = re.compile(r"[a-z0-9_]{1,40}")


class AuditError(ValueError):
    """A row outside the design's audit contract was refused."""


def record(
    db,
    *,
    klass: str,
    state: str,
    device_id: str | None = None,
    request_or_job_id: str | None = None,
    host: str | None = None,
    durations: dict[str, int] | None = None,
    time_now: str | None = None,
) -> dict:
    """Validate and write one audit row; returns the row as written."""
    if klass not in CLASSES:
        raise AuditError(f"audit class {klass!r} is outside the allowed set")
    if state not in STATES:
        raise AuditError(f"audit state {state!r} is outside the allowed set")
    durations_json = None if durations is None else _durations_json(durations)
    row = {
        "time": time_now or utc_now(),
        "device_id": device_id,
        "request_or_job_id": request_or_job_id,
        "host": host,
        "class": klass,
        "state": state,
        "durations": durations_json,
    }
    keys = set(row)
    if keys != ALLOWED_FIELD_SET:
        raise AuditError("audit row fields do not match the allowed set")
    leaked = keys.intersection(FORBIDDEN_FIELDS)
    if leaked:
        raise AuditError(f"audit row carries forbidden fields: {sorted(leaked)}")
    db.record_audit(row)
    return row


def _durations_json(durations: dict[str, int]) -> str:
    if not isinstance(durations, dict):
        raise AuditError("durations must be a mapping of name to milliseconds")
    cleaned: dict[str, int] = {}
    for name, value in durations.items():
        key = str(name)
        if not _DURATION_NAME_RE.fullmatch(key):
            raise AuditError(f"duration name {key!r} is not a plain identifier")
        if any(segment in FORBIDDEN_FIELDS for segment in key.split("_")):
            raise AuditError(f"duration name {key!r} names a forbidden field")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise AuditError("durations must be non-negative integer milliseconds")
        cleaned[key] = value
    return json.dumps(cleaned, sort_keys=True, separators=(",", ":"))
