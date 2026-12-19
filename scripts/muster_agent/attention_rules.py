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

_DEFAULT_RULES_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "muster",
    "contract",
    "attention-rules.json",
)


def load_contract(path: str = _DEFAULT_RULES_PATH) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or data.get("contract") != CONTRACT_NAME:
        raise ValueError(f"unsupported attention-rules contract: {data.get('contract')!r}")
    return data


def evaluate_transitions(
    previous: dict[str, Any] | None,
    current: dict[str, Any],
    thresholds: dict[str, int] | None = None,
) -> list[dict[str, str]]:
    """Compute edge-triggered attention events between `previous` and `current`."""
    limits = thresholds or {
        "diskUsedPercent": 85,
        "memoryUsedPercent": 85,
        "trustAckOverdueSeconds": 900,
    }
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
