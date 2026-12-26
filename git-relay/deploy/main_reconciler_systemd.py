"""Production systemd adapter for the reviewed-main Relay reconciler.

The adapter is source-only and disarmed by default.  The separately authorized
one-time bootstrap must install the guard custody and construct this adapter
with ``armed=True``.  Unit scope is fixed to the existing ``git-relay.service``;
there is no parallel service, timer installation, credential change or caller
selectable command here.
"""

from __future__ import annotations

import subprocess
import time

from main_reconciler_runtime import (
    UNIT,
    CandidateStartFailed,
    generation_digest,
    run_live_candidate_once,
)
from main_release_plan import Refused


class SystemdRelayHostAdapter:
    """Bounded same-service adapter over an injected systemctl/probe surface."""

    live_effects = True
    unit = UNIT

    def __init__(
        self,
        guard,
        baseline,
        candidate,
        *,
        command=None,
        sleep=time.sleep,
        health_probe=None,
        authenticated_read_probe=None,
        ledger_probe=None,
        armed=False,
        command_timeout=30,
        start_timeout=30,
    ):
        self.guard = guard
        self.baseline = baseline
        self.candidate = candidate
        self.command = command or self._default_command
        self.sleep = sleep
        self.health_probe = health_probe
        self.authenticated_read_probe = authenticated_read_probe
        self.ledger_probe = ledger_probe
        self.armed = armed
        self.command_timeout = command_timeout
        self.start_timeout = start_timeout
        self.trace = []

    def _default_command(self, args):
        return subprocess.check_output(
            list(args),
            stderr=subprocess.STDOUT,
            text=True,
            timeout=self.command_timeout,
        )

    def _require_qualified_probes(self):
        if self.armed is not True:
            raise Refused("systemd-adapter-not-armed")
        for probe in (self.health_probe, self.authenticated_read_probe, self.ledger_probe):
            if not callable(probe):
                raise Refused("systemd-live-probes-required")

    def _systemctl(self, *args):
        self._require_qualified_probes()
        return self.command(("systemctl", *args))

    def _properties(self):
        raw = self._systemctl(
            "show",
            self.unit,
            "--property=LoadState,ActiveState,SubState,MainPID,ControlGroup",
        )
        return dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)

    def _require_active(self, generation):
        properties = self._properties()
        if properties.get("LoadState") != "loaded":
            raise Refused("service-unit-not-loaded")
        if properties.get("ActiveState") != "active" or properties.get("SubState") != "running":
            raise Refused("service-unit-not-running")
        if not properties.get("MainPID") or properties.get("MainPID") == "0":
            raise Refused("service-process-not-proven")
        cgroup = properties.get("ControlGroup", "")
        if cgroup.rstrip("/").split("/")[-1] != self.unit:
            raise Refused("wrong-service-unit")
        if self.health_probe(generation) != 200:
            raise Refused("service-health-not-proven")
        if self.authenticated_read_probe(generation) is not True:
            raise Refused("service-authenticated-read-not-proven")
        return properties

    def _ledger(self):
        value = self.ledger_probe()
        if not isinstance(value, dict):
            raise Refused("relay-ledger-not-proven")
        in_flight = value.get("inFlightWrites")
        unverified = value.get("unverifiedWrites")
        if (
            isinstance(in_flight, bool)
            or isinstance(unverified, bool)
            or not isinstance(in_flight, int)
            or not isinstance(unverified, int)
            or in_flight < 0
            or unverified < 0
        ):
            raise Refused("relay-ledger-not-proven")
        return in_flight, unverified

    def _wait_active(self, generation):
        deadline = time.monotonic() + self.start_timeout
        while True:
            try:
                return self._require_active(generation)
            except Refused:
                if time.monotonic() >= deadline:
                    raise
                self.sleep(0.2)

    def preflight(self, plan):
        self._require_qualified_probes()
        self.guard.verify_generation("baseline")
        self.guard.verify_generation("candidate")
        self._require_active("baseline")
        in_flight, unverified = self._ledger()
        if in_flight or unverified:
            raise Refused("relay-writes-not-quiescent")
        self.trace.append(("preflight", self.unit, plan["sourceCommit"]))

    def stage_candidate(self, plan):
        self._require_qualified_probes()
        ticket = self.guard.prepare()
        self.trace.append(("stage-candidate", self.unit, plan["candidateInventorySha256"]))
        return ticket

    def start_existing_service_once(self, ticket, plan):
        self.trace.append(("stop", self.unit, ticket))
        try:
            self._systemctl("stop", self.unit)
            self._systemctl("start", self.unit)
            self._wait_active("candidate")
        except (OSError, subprocess.SubprocessError, Refused) as exc:
            self.trace.append(("start-failed", self.unit, ticket))
            raise CandidateStartFailed("candidate start failed") from exc
        in_flight, unverified = self._ledger()
        if in_flight or unverified:
            self.trace.append(("start-failed", self.unit, ticket))
            raise CandidateStartFailed("candidate ledger not qualified")
        self.trace.append(("start", self.unit, ticket))
        return {
            "sourceCommit": plan["sourceCommit"],
            "candidateInventorySha256": plan["candidateInventorySha256"],
            "serviceGeneration": generation_digest("candidate", self.candidate),
            "previousGeneration": generation_digest("baseline", self.baseline),
            "outstandingWritesBefore": 0,
            "unverifiedWritesAfter": 0,
            "health": 200,
            "authenticatedRead": True,
        }

    def commit_candidate(self, ticket, qualified):
        self._require_qualified_probes()
        self.guard.commit_start(ticket, started=True)
        self.trace.append(("commit", self.unit, qualified["serviceGeneration"]))

    def restore_baseline(self, plan):
        self._require_qualified_probes()
        selected = self.guard.recover()
        if selected != "baseline":
            raise Refused("baseline-restore-not-selected")
        self.trace.append(("restore", self.unit, plan["baselineCommit"]))
        self._systemctl("stop", self.unit)
        self._systemctl("start", self.unit)
        self._wait_active("baseline")
        _in_flight, unverified = self._ledger()
        if unverified:
            raise Refused("restored-ledger-not-qualified")
        self.trace.append(("start", self.unit, "baseline"))
        return {
            "baselineCommit": plan["baselineCommit"],
            "restoredInventorySha256": plan["beforeInventorySha256"],
            "serviceGeneration": generation_digest("restored-baseline", self.baseline),
            "failedGeneration": generation_digest("candidate", self.candidate),
            "unverifiedWritesAfter": 0,
            "health": 200,
            "authenticatedRead": True,
        }


def run_systemd_candidate_once(guard, plan, adapter):
    """Execute one reviewed live transition after the bootstrap arms the adapter."""
    return run_live_candidate_once(guard, plan, adapter)
