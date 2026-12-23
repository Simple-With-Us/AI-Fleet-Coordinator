"""Read-only process and same-service proof for the reviewed Relay controller.

There are no service commands or credential operations here. A trusted caller
provides bounded callbacks for authenticated loopback read, health and ledger
checks. The ledger must establish both active writes and unverified outcomes;
a pending-outcome count alone is not that evidence.
"""

from __future__ import annotations

import os
from pathlib import Path

from main_release_plan import Refused, _fixed_hex, inventory_digest
from steady_release_stager import verify_payload
from steady_release_state import UNIT, ProcessIdentity, RuntimeProof, _prove

_CONTROL_GROUP = "/system.slice/git-relay.service"


def checked_identity(properties, proc_root, payload, manifest, *, python="/usr/bin/python3"):
    """Measure the exact existing service's PID, start ticks, boot, cwd and invocation."""
    try:
        if (
            properties["Id"] != UNIT
            or properties["LoadState"] != "loaded"
            or properties["ActiveState"] != "active"
            or properties["SubState"] != "running"
            or properties["ControlGroup"] != _CONTROL_GROUP
            or not _fixed_hex(properties["InvocationID"], 32)
        ):
            raise Refused("relay-service-process-unproven")
        raw_pid = properties["MainPID"]
        if (
            not isinstance(raw_pid, str)
            or not raw_pid.isascii()
            or not raw_pid.isdecimal()
            or not 0 < len(raw_pid) <= 10
        ):
            raise Refused("relay-service-process-unproven")
        pid = int(raw_pid)
        if pid < 2:
            raise Refused("relay-service-process-unproven")
        root = Path(proc_root)
        process = root / str(pid)
        cwd = (process / "cwd").readlink()
        executable = (process / "exe").readlink()
        if cwd != Path(payload) / "git-relay" or executable != Path(python).resolve(strict=True):
            raise Refused("relay-service-generation-not-running")
        if (process / "cgroup").read_text().strip() != "0::" + _CONTROL_GROUP:
            raise Refused("relay-service-process-unproven")
        raw_stat = (process / "stat").read_text()
        prefix, separator, suffix = raw_stat.rpartition(")")
        if not separator or not prefix.startswith(f"{pid} ("):
            raise Refused("relay-service-process-unproven")
        start_ticks = int(suffix.split()[19])
        boot = (root / "sys/kernel/random/boot_id").read_text().strip().replace("-", "")
        inventory = inventory_digest(manifest.get("files") if isinstance(manifest, dict) else None)
        if Path(payload).name != inventory:
            raise Refused("relay-service-artifact-unproven")
        verify_payload(payload, manifest, os.geteuid())
        result = ProcessIdentity(
            UNIT, properties["InvocationID"], boot, pid, start_ticks, inventory
        )
        if not result.valid():
            raise Refused("relay-service-process-unproven")
        return result
    except (KeyError, TypeError, OSError, IndexError, ValueError) as exc:
        if isinstance(exc, Refused):
            raise
        raise Refused("relay-service-process-unproven") from exc


def measure_proof(*, identity, verify_payload, health, authenticated_read, ledger, inventory):
    """Require independent proofs bound to the same process before and after the probes."""
    if verify_payload(inventory) is not True:
        raise Refused("relay-service-artifact-unproven")
    before = identity(inventory)
    health_status = health(before)
    read = authenticated_read(before)
    counters = ledger(before)
    after = identity(inventory)
    if verify_payload(inventory) is not True:
        raise Refused("relay-service-artifact-unproven")
    if not isinstance(counters, dict) or set(counters) != {"inFlightWrites", "unverifiedWrites"}:
        raise Refused("relay-service-ledger-unproven")
    proof = RuntimeProof(
        before, after, health_status, read, counters["inFlightWrites"], counters["unverifiedWrites"]
    )
    _prove(proof, inventory)
    return proof
