"""Shared Muster attention-rule transition evaluator (`muster/contract/attention-rules.json`).

Mirrors `muster-ios/Sources/MusterKit/AttentionRules.swift` so both Swift (Mac/iOS) and
Python (`muster-pub`) produce identical edge-triggered attention events from one contract
file, verified against the same golden transitions.
"""

from __future__ import annotations

import json
import os
from typing import Any

CONTRACT_NAME = "muster-attention-rules/1"
RED_COMPLIANCE_STATES = frozenset(("drift", "missing"))
VALID_PLACE_STATES = frozenset(("healthy", "attention", "unavailable"))
MAX_CONTRACT_BYTES = 256 * 1024
MAX_COLLECTION_ITEMS = 1024

_DEFAULT_RULES_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "muster",
    "contract",
    "attention-rules.json",
)


def _require_non_empty_str(obj: dict[str, Any], key: str, field_path: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"invalid or missing {field_path}")
    return value


def _require_int_in_range(
    value: Any, field_path: str, *, low: int, high: int
) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"invalid integer for {field_path}")
    return value


def _validate_thresholds(thresholds: Any) -> dict[str, int]:
    if not isinstance(thresholds, dict):
        raise ValueError("invalid thresholds: expected object")
    return {
        "diskUsedPercent": _require_int_in_range(
            thresholds.get("diskUsedPercent"), "thresholds.diskUsedPercent", low=1, high=100
        ),
        "memoryUsedPercent": _require_int_in_range(
            thresholds.get("memoryUsedPercent"), "thresholds.memoryUsedPercent", low=1, high=100
        ),
        "trustAckOverdueSeconds": _require_int_in_range(
            thresholds.get("trustAckOverdueSeconds"),
            "thresholds.trustAckOverdueSeconds",
            low=1,
            high=86_400 * 30,
        ),
    }


def _validate_snapshot(snapshot: Any, label: str) -> dict[str, Any]:
    if not isinstance(snapshot, dict):
        raise ValueError(f"invalid {label}: expected object")
    _require_non_empty_str(snapshot, "host", f"{label}.host")
    place_state = snapshot.get("placeState")
    if place_state is not None and (
        not isinstance(place_state, str) or place_state not in VALID_PLACE_STATES
    ):
        raise ValueError(f"invalid {label}.placeState: {place_state!r}")

    cells = snapshot.get("complianceCells")
    if cells is not None:
        if not isinstance(cells, list) or len(cells) > MAX_COLLECTION_ITEMS:
            raise ValueError(f"invalid {label}.complianceCells")
        for idx, cell in enumerate(cells):
            if not isinstance(cell, dict):
                raise ValueError(f"invalid {label}.complianceCells[{idx}]")
            _require_non_empty_str(cell, "seat", f"{label}.complianceCells[{idx}].seat")
            _require_non_empty_str(cell, "kind", f"{label}.complianceCells[{idx}].kind")
            _require_non_empty_str(cell, "state", f"{label}.complianceCells[{idx}].state")

    units = snapshot.get("units")
    if units is not None:
        if not isinstance(units, list) or len(units) > MAX_COLLECTION_ITEMS:
            raise ValueError(f"invalid {label}.units")
        for idx, unit in enumerate(units):
            if not isinstance(unit, dict):
                raise ValueError(f"invalid {label}.units[{idx}]")
            _require_non_empty_str(unit, "unit", f"{label}.units[{idx}].unit")
            _require_non_empty_str(unit, "state", f"{label}.units[{idx}].state")

    disks = snapshot.get("disks")
    if disks is not None:
        if not isinstance(disks, list) or len(disks) > MAX_COLLECTION_ITEMS:
            raise ValueError(f"invalid {label}.disks")
        for idx, disk in enumerate(disks):
            if not isinstance(disk, dict):
                raise ValueError(f"invalid {label}.disks[{idx}]")
            _require_non_empty_str(disk, "label", f"{label}.disks[{idx}].label")
            _require_int_in_range(
                disk.get("usedPercent"), f"{label}.disks[{idx}].usedPercent", low=0, high=100
            )

    mem = snapshot.get("memoryUsedPercent")
    if mem is not None:
        _require_int_in_range(mem, f"{label}.memoryUsedPercent", low=0, high=100)

    all_paused = snapshot.get("allWakesPaused")
    if all_paused is not None and not isinstance(all_paused, bool):
        raise ValueError(f"invalid {label}.allWakesPaused")

    lag = snapshot.get("trustAckLagSeconds")
    if lag is not None:
        _require_int_in_range(lag, f"{label}.trustAckLagSeconds", low=0, high=86_400 * 365)

    return snapshot


def load_contract(path: str = _DEFAULT_RULES_PATH) -> dict[str, Any]:
    with open(path, "rb") as handle:
        raw = handle.read(MAX_CONTRACT_BYTES + 1)
    if len(raw) > MAX_CONTRACT_BYTES:
        raise ValueError("invalid contract payload: exceeds maximum byte limit")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"invalid contract json: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError("invalid contract: expected object")
    if data.get("contract") != CONTRACT_NAME:
        raise ValueError(f"invalid contract: unsupported {data.get('contract')!r}")
    _validate_thresholds(data.get("thresholds"))
    rules = data.get("rules")
    if not isinstance(rules, list) or not (1 <= len(rules) <= MAX_COLLECTION_ITEMS):
        raise ValueError("invalid rules: expected bounded non-empty list")
    for idx, rule in enumerate(rules):
        if not isinstance(rule, dict):
            raise ValueError(f"invalid rules[{idx}]")
        _require_non_empty_str(rule, "id", f"rules[{idx}].id")
    transitions = data.get("goldenTransitions")
    if not isinstance(transitions, list) or len(transitions) > MAX_COLLECTION_ITEMS:
        raise ValueError("invalid goldenTransitions: expected bounded list")
    return data


def evaluate_transitions(
    previous: dict[str, Any] | None,
    current: dict[str, Any],
    thresholds: dict[str, int] | None = None,
) -> list[dict[str, str]]:
    """Compute edge-triggered attention events between `previous` and `current`."""
    limits = _validate_thresholds(
        thresholds
        if thresholds is not None
        else {
            "diskUsedPercent": 85,
            "memoryUsedPercent": 85,
            "trustAckOverdueSeconds": 900,
        }
    )
    if previous is not None:
        _validate_snapshot(previous, "previous")
    _validate_snapshot(current, "current")
    host = str(current["host"])
    events: list[dict[str, str]] = []

    # 1. Place turning from healthy to attention or unavailable.
    if (
        previous is not None
        and previous.get("placeState") == "healthy"
        and current.get("placeState") in ("attention", "unavailable")
    ):
        events.append(
            {
                "ruleId": "place_degraded",
                "host": host,
                "subject": host,
                "severity": "attention",
            }
        )

    # 2. Compliance cell turning red (`drift` or `missing`).
    prev_cells: dict[str, str] = {}
    for cell in (previous or {}).get("complianceCells") or []:
        prev_cells[f"{cell['seat']}:{cell['kind']}"] = str(cell["state"])
    new_red_cells = sorted(
        {
            f"{cell['seat']}:{cell['kind']}"
            for cell in current.get("complianceCells") or []
            if cell["state"] in RED_COMPLIANCE_STATES
            and prev_cells.get(f"{cell['seat']}:{cell['kind']}", "") not in RED_COMPLIANCE_STATES
        }
    )
    for subject in new_red_cells:
        events.append(
            {
                "ruleId": "compliance_cell_red",
                "host": host,
                "subject": subject,
                "severity": "attention",
            }
        )

    # 3. Server unit entering `failed`.
    prev_units: dict[str, str] = {}
    for unit in (previous or {}).get("units") or []:
        prev_units[str(unit["unit"])] = str(unit["state"])
    new_failed_units = sorted(
        {
            str(unit["unit"])
            for unit in current.get("units") or []
            if unit["state"] == "failed" and prev_units.get(str(unit["unit"])) != "failed"
        }
    )
    for unit_name in new_failed_units:
        events.append(
            {
                "ruleId": "server_unit_failed",
                "host": host,
                "subject": unit_name,
                "severity": "attention",
            }
        )

    # 4. Labelled disk crossing at or above `diskUsedPercent`.
    disk_limit = int(limits["diskUsedPercent"])
    prev_disks: dict[str, int] = {}
    for disk in (previous or {}).get("disks") or []:
        prev_disks[str(disk["label"])] = int(disk["usedPercent"])
    crossed_disks = sorted(
        {
            str(disk["label"])
            for disk in current.get("disks") or []
            if int(disk["usedPercent"]) >= disk_limit
            and prev_disks.get(str(disk["label"]), 0) < disk_limit
        }
    )
    for disk_label in crossed_disks:
        events.append(
            {
                "ruleId": "disk_high",
                "host": host,
                "subject": disk_label,
                "severity": "attention",
            }
        )

    # 5. Host memory crossing at or above `memoryUsedPercent`.
    mem_limit = int(limits["memoryUsedPercent"])
    cur_mem = current.get("memoryUsedPercent")
    prev_mem = (previous or {}).get("memoryUsedPercent")
    if cur_mem is not None and int(cur_mem) >= mem_limit and int(prev_mem or 0) < mem_limit:
        events.append(
            {
                "ruleId": "memory_high",
                "host": host,
                "subject": host,
                "severity": "attention",
            }
        )

    # 6. All seat wakes transitioning to paused.
    if bool(current.get("allWakesPaused")) and not bool((previous or {}).get("allWakesPaused")):
        events.append(
            {
                "ruleId": "all_wakes_paused",
                "host": host,
                "subject": "wakes",
                "severity": "attention",
            }
        )

    # 7. Trust-list acknowledgement lag crossing `trustAckOverdueSeconds`.
    lag_limit = int(limits["trustAckOverdueSeconds"])
    cur_lag = current.get("trustAckLagSeconds")
    prev_lag = (previous or {}).get("trustAckLagSeconds")
    if cur_lag is not None and int(cur_lag) >= lag_limit and int(prev_lag or 0) < lag_limit:
        events.append(
            {
                "ruleId": "trust_ack_overdue",
                "host": host,
                "subject": "trust-list",
                "severity": "attention",
            }
        )

    return events
