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


def _require(ok: bool, field: str) -> None:
    """Refuse an answer of another shape, naming the field and never its value."""
    if not ok:
        raise AuditError(f"Sentry answered a field of the wrong shape:  {field}")


def _objects(value: object, field: str) -> list[dict]:
    _require(isinstance(value, list) and all(isinstance(item, dict) for item in value), field)
    return value


def _check_detectors(rows: list[dict]) -> None:
    for row in rows:
        _require(isinstance(row.get("id"), str | int), "detector.id")
        _require(isinstance(row.get("type"), str), "detector.type")
        _require(isinstance(row.get("name"), str), "detector.name")
        _require(isinstance(row.get("enabled"), bool), "detector.enabled")
        _require(isinstance(row.get("projectId"), str | int | None), "detector.projectId")


def _check_filter(condition: dict) -> None:
    """The fields `_condition_passes` reads.  Other filter kinds carry other shapes and never pass."""
    kind = condition.get("type")
    _require(isinstance(kind, str), "workflow.conditions.type")
    if kind not in ("issue_type", "tagged_event"):
        return
    comparison = condition.get("comparison")
    _require(isinstance(comparison, dict), "workflow.conditions.comparison")
    _require(
        isinstance(comparison.get("value"), str | None), "workflow.conditions.comparison.value"
    )
    if kind == "issue_type":
        _require(
            isinstance(comparison.get("include"), bool | None),
            "workflow.conditions.comparison.include",
        )
    else:
        for key in ("key", "match"):
            _require(isinstance(comparison.get(key), str), f"workflow.conditions.comparison.{key}")


def _check_action(action: dict) -> None:
    _require(isinstance(action.get("status"), str | None), "workflow.actions.status")
    config = action.get("config") or {}
    _require(isinstance(config, dict), "workflow.actions.config")
    target = config.get("targetIdentifier")
    # A webhook action names its integration here.  Email and paging actions may hold a number or nothing.
    wanted = str if action.get("type") == "webhook" else str | int | None
    _require(isinstance(target, wanted), "workflow.actions.config.targetIdentifier")


def _check_workflows(rows: list[dict]) -> None:
    for row in rows:
        _require(isinstance(row.get("enabled"), bool), "workflow.enabled")
        _require(isinstance(row.get("environment"), str | None), "workflow.environment")
        watched = row.get("detectorIds") or []
        _require(
            isinstance(watched, list) and all(isinstance(i, str | int) for i in watched),
            "workflow.detectorIds",
        )
        triggers = row.get("triggers") or {}
        _require(isinstance(triggers, dict), "workflow.triggers")
        for condition in _objects(triggers.get("conditions") or [], "workflow.triggers.conditions"):
            _require(isinstance(condition.get("type"), str), "workflow.triggers.conditions.type")
        for group in _objects(row.get("actionFilters") or [], "workflow.actionFilters"):
            _require(isinstance(group.get("logicType"), str), "workflow.actionFilters.logicType")
            for condition in _objects(group.get("conditions") or [], "workflow.conditions"):
                _check_filter(condition)
            for action in _objects(group.get("actions") or [], "workflow.actions"):
                _check_action(action)


def _listener_muted(monitor: object) -> bool:
    _require(isinstance(monitor, dict), "monitor")
    environments = _objects(monitor.get("environments") or [], "monitor.environments")
    flags = [monitor.get("isMuted"), *(env.get("isMuted") for env in environments)]
    _require(all(isinstance(flag, bool | None) for flag in flags), "monitor.isMuted")
    return any(flags)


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
    if not isinstance(token, str):
        raise AuditError("the Sentry read token is not text")
    if not token:
        raise AuditError("the Sentry read token is empty")
    if any(char.isspace() for char in token):
        raise AuditError("the Sentry read token holds whitespace")
    opener = opener or build_opener(sentry._NoRedirect)
    org = f"{base}/api/0/organizations/{ORG}"
    deadline = time.monotonic() + _BUDGET_SECONDS
    detectors = _pages(opener, f"{org}/detectors/?project=-1&per_page=100", token, deadline)
    workflows = _pages(opener, f"{org}/workflows/?per_page=100", token, deadline)
    _check_detectors(detectors)
    _check_workflows(workflows)
    muted = False
    if any(d["name"] == LISTENER_MONITOR and d["enabled"] for d in detectors):
        monitor, _ = sentry._get_json(
            opener, f"{org}/monitors/{LISTENER_MONITOR}/", token, timeout=15
        )
        muted = _listener_muted(monitor)
    return evaluate(detectors, workflows, muted)
