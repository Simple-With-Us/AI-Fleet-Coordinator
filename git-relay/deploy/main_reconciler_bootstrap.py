"""Bootstrap installer seam and rehearsal receipt policy for Relay main deploys.

The installer sequence here is executable only against an injected host.  The
synthetic host records the exact disabled-file installation and timer decision;
no production host installer, unit installation or timer enablement is included
in this review.  A restored-baseline receipt proves recovery only and never
arms the timer to retry that failed release.
"""

from __future__ import annotations

import json

from host_generation_guard import BASELINE, CANDIDATE
from main_reconciler_runtime import UNIT
from main_release_plan import Refused

DROP_IN_PATH = "/etc/systemd/system/git-relay.service.d/95-generation-guard.conf"
SERVICE_PATH = "/etc/systemd/system/git-relay-main-reconciler.service"
TIMER_PATH = "/etc/systemd/system/git-relay-main-reconciler.timer"
_ALLOWED_PATHS = frozenset({DROP_IN_PATH, SERVICE_PATH, TIMER_PATH})


class SyntheticBootstrapHost:
    """Records the exact bootstrap file/systemd decisions without host writes."""

    live_effects = False
    unit = UNIT

    def __init__(self):
        self.calls = []
        self.files = {}
        self.timer_enabled = False

    def verify_service(self):
        self.calls.append(("verify-service", self.unit))

    def stage_generation(self, label, manifest):
        if label not in (BASELINE, CANDIDATE):
            raise Refused("unrecognized-generation")
        self.calls.append(("stage-generation", label, manifest["sourceCommit"]))
        return f"/var/lib/git-relay/generation/generations/{label}"

    def install_file(self, path, text):
        if path not in _ALLOWED_PATHS or not isinstance(text, str) or not text:
            raise Refused("bootstrap-file-refused")
        self.files[path] = text
        self.calls.append(("install-disabled", path))

    def daemon_reload(self):
        self.calls.append(("daemon-reload", "disabled-files"))

    def enable_timer(self):
        self.timer_enabled = True
        self.calls.append(("enable-timer", TIMER_PATH))


def install_disabled(host, baseline, candidate, *, drop_in_text, service_text, timer_text):
    """Run the exact pre-activation installation sequence on an injected host."""
    if getattr(host, "unit", None) != UNIT:
        raise Refused("wrong-service-unit")
    host.verify_service()
    paths = {
        BASELINE: host.stage_generation(BASELINE, baseline),
        CANDIDATE: host.stage_generation(CANDIDATE, candidate),
    }
    host.install_file(DROP_IN_PATH, drop_in_text)
    host.install_file(SERVICE_PATH, service_text)
    host.install_file(TIMER_PATH, timer_text)
    host.daemon_reload()
    return {
        "unit": UNIT,
        "timer": "disabled",
        "paths": paths,
        "files": (DROP_IN_PATH, SERVICE_PATH, TIMER_PATH),
    }


def rehearsal_timer_action(result):
    """Map a qualified rehearsal result to the only allowed timer decision."""
    if not isinstance(result, dict):
        raise Refused("bootstrap-rehearsal-receipt-required")
    if result.get("result") == "committed" and result.get("qualified"):
        return "enable-after-receipt"
    if result.get("result") in {"restored", "noop"}:
        return "remain-disabled"
    raise Refused("bootstrap-rehearsal-receipt-required")


def finish_rehearsal(host, result):
    """Enable the timer only for a committed, qualified same-service receipt."""
    action = rehearsal_timer_action(result)
    if action == "enable-after-receipt":
        host.enable_timer()
    return action


def bootstrap_receipt(installation, rehearsal, timer_action):
    """Return a deterministic nonsecret receipt for review and operator handoff."""
    if timer_action not in {"enable-after-receipt", "remain-disabled"}:
        raise Refused("bootstrap-timer-decision-required")
    return json.dumps(
        {
            "files": installation["files"],
            "result": rehearsal.get("result"),
            "timer": timer_action,
            "unit": installation["unit"],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
