"""Does every live Sentry monitor have an alert route that reaches Zulip?  GET only.

A rule that lists monitors by id goes stale when a monitor is renamed (AFC-1083:  the listener's monitor
became ``operator-server`` and no rule watched it).  Zulip's Sentry integration also drops monitor
failures, which carry neither an exception nor a logentry, and answers 200.  So a monitor counts as
covered only when an enabled rule reaches it and sends to one of the Zulip JSON webhook integrations.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from urllib.request import build_opener

from cron_monitor_audit import sentry
from cron_monitor_audit.errors import AuditError

ORG = "simple-with-us"
# Sentry internal integrations that post any payload to Zulip.  Sentry adds a random suffix to each slug.
CARRIER_PREFIX = "zulip-monitor-"
ALERTS_CARRIER_PREFIX = "zulip-monitor-alerts-"  # posts to #Alerts
# The Zulip listener's own monitor, as scripts/simple_tools/heartbeat.py names it on the server.
LISTENER_MONITOR = "operator-server"
MONITOR_TYPES = ("monitor_check_in_failure", "uptime_domain_failure", "metric_issue")
_CRON = "monitor_check_in_failure"
_MAX_PAGES = 20
_BUDGET_SECONDS = 45.0


@dataclass(frozen=True)
class Coverage:
    monitors: int
    uncovered: tuple[str, ...]
    listener: str  # "" when the listener's monitor is watched and reaches #Alerts


def _text_match(match: str, actual: str, wanted: str) -> bool:
    tests = {
        "eq": actual == wanted,
        "ne": actual != wanted,
        "sw": actual.startswith(wanted),
        "nsw": not actual.startswith(wanted),
        "ew": actual.endswith(wanted),
        "new": not actual.endswith(wanted),
        "co": wanted in actual,
        "nc": wanted not in actual,
    }
    return tests.get(match, False)


def _condition_passes(condition: dict, detector: dict) -> bool:
    """Whether this filter lets the detector's failures through.  A filter this cannot judge does not."""
    kind = condition.get("type")
    comparison = condition.get("comparison")
    if not isinstance(comparison, dict):
        return False
    if kind == "issue_type":
        same = comparison.get("value") == detector.get("type")
        return same == bool(comparison.get("include", True))
    if (
        kind == "tagged_event"
        and comparison.get("key") == "monitor.slug"
        and detector.get("type") == _CRON
    ):
        return _text_match(
            str(comparison.get("match")), str(detector.get("name")), str(comparison.get("value"))
        )
    return False


def _group_passes(group: dict, detector: dict) -> bool:
    results = [_condition_passes(c, detector) for c in group.get("conditions") or []]
    logic = group.get("logicType")
    if logic == "none":
        return not any(results)
    if not results:
        return True
    return all(results) if logic == "all" else any(results)


def _fires_on_a_new_failure(rule: dict) -> bool:
    conditions = (rule.get("triggers") or {}).get("conditions") or []
    kinds = {c.get("type") for c in conditions}
    return not kinds or bool(kinds & {"first_seen_event", "every_event"})


def targets(detector: dict, detectors: list[dict], workflows: list[dict]) -> set[str]:
    """The Zulip integration slugs that a failure of this monitor is sent to."""
    own = str(detector.get("id"))
    streams = {
        str(d.get("id"))
        for d in detectors
        if d.get("type") == "issue_stream"
        and d.get("projectId") in (None, detector.get("projectId"))
    }
    found: set[str] = set()
    for rule in workflows:
        if not rule.get("enabled") or rule.get("environment") or not _fires_on_a_new_failure(rule):
            continue
        watched = {str(i) for i in rule.get("detectorIds") or []}
        if own not in watched and not watched & streams:
            continue
        for group in rule.get("actionFilters") or []:
            if not _group_passes(group, detector):
                continue
            for action in group.get("actions") or []:
                slug = str((action.get("config") or {}).get("targetIdentifier") or "")
                if action.get("status", "active") == "active" and slug.startswith(CARRIER_PREFIX):
                    found.add(slug)
    return found


def evaluate(detectors: list[dict], workflows: list[dict], listener_muted: bool) -> Coverage:
    live = [d for d in detectors if d.get("type") in MONITOR_TYPES and d.get("enabled")]
    uncovered = sorted(str(d.get("name")) for d in live if not targets(d, detectors, workflows))
    mine = [d for d in live if d.get("type") == _CRON and d.get("name") == LISTENER_MONITOR]
    if not mine:
        listener = f"the listener's monitor {LISTENER_MONITOR} is missing or disabled"
    elif listener_muted:
        listener = f"the listener's monitor {LISTENER_MONITOR} is muted"
    elif not any(
        s.startswith(ALERTS_CARRIER_PREFIX) for s in targets(mine[0], detectors, workflows)
    ):
        listener = f"no rule sends a {LISTENER_MONITOR} failure to #Alerts"
    else:
        listener = ""
    return Coverage(len(live), tuple(uncovered), listener)


def _pages(opener, url: str, token: str, deadline: float) -> list:
    collection = url.split("?", 1)[0]
    rows: list = []
    for _ in range(_MAX_PAGES):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AuditError("Sentry alert coverage read exceeded its deadline")
        payload, link = sentry._get_json(opener, url, token, timeout=remaining)
        if not isinstance(payload, list) or not all(isinstance(row, dict) for row in payload):
            raise AuditError("Sentry alert coverage read was not a list of objects")
        rows.extend(payload)
        url = sentry._next_link(link, collection)
        if not url:
            return rows
    raise AuditError("Sentry alert coverage read did not finish within 20 pages")


def read(token: str, base: str = sentry.DEFAULT_BASE, opener=None) -> Coverage:
    """Read monitors and rules with a read-only token (org:read, alerts:read) and judge the coverage."""
    if not token or any(char.isspace() for char in token):
        raise AuditError("the Sentry read token is not set")
    opener = opener or build_opener(sentry._NoRedirect)
    org = f"{base}/api/0/organizations/{ORG}"
    deadline = time.monotonic() + _BUDGET_SECONDS
    detectors = _pages(opener, f"{org}/detectors/?project=-1&per_page=100", token, deadline)
    workflows = _pages(opener, f"{org}/workflows/?per_page=100", token, deadline)
    muted = False
    if any(d.get("name") == LISTENER_MONITOR and d.get("enabled") for d in detectors):
        monitor, _ = sentry._get_json(
            opener, f"{org}/monitors/{LISTENER_MONITOR}/", token, timeout=15
        )
        if not isinstance(monitor, dict):
            raise AuditError("Sentry monitor read was not an object")
        muted = bool(monitor.get("isMuted")) or any(
            bool(env.get("isMuted"))
            for env in monitor.get("environments") or []
            if isinstance(env, dict)
        )
    return evaluate(detectors, workflows, muted)
