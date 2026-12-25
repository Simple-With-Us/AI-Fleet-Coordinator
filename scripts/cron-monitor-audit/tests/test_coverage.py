"""AFC-1083:  every live Sentry monitor has an alert route that reaches Zulip."""

from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cron_monitor_audit import coverage
from cron_monitor_audit.errors import AuditError, SentryRejected

INFRA, OTHER = "100", "200"
ALERTS, LOG, NATIVE = (
    "zulip-monitor-alerts-aaaaaa",
    "zulip-monitor-log-bbbbbb",
    "zulip-alerts-cccccc",
)


def monitor(ident, name, kind="monitor_check_in_failure", project=INFRA, enabled=True):
    return {"id": ident, "name": name, "type": kind, "projectId": project, "enabled": enabled}


def stream(ident, project):
    return {
        "id": ident,
        "name": "Issue Stream",
        "type": "issue_stream",
        "projectId": project,
        "enabled": True,
    }


def rule(watched, slug, conditions=(), logic="all", **extra):
    return {
        "enabled": True,
        "environment": None,
        "detectorIds": list(watched),
        "triggers": {"conditions": [{"type": "first_seen_event"}, {"type": "regression_event"}]},
        "actionFilters": [
            {
                "logicType": logic,
                "conditions": list(conditions),
                "actions": [
                    {"type": "webhook", "status": "active", "config": {"targetIdentifier": slug}}
                ],
            }
        ],
        **extra,
    }


def of_type(name, include=True):
    return {"type": "issue_type", "comparison": {"value": name, "include": include}}


def slug_starts(prefix):
    return {
        "type": "tagged_event",
        "comparison": {"key": "monitor.slug", "match": "sw", "value": prefix},
    }


ANY_MONITOR = [
    of_type("monitor_check_in_failure"),
    of_type("uptime_domain_failure"),
    of_type("metric_issue"),
]
LISTENER = monitor("1", coverage.LISTENER_MONITOR)
DETECTORS = [LISTENER, stream("90", None), stream("91", INFRA)]
LISTENER_RULE = rule(
    ["91"], ALERTS, [of_type("monitor_check_in_failure"), slug_starts("operator-")]
)
CATCH_ALL = rule(["90"], LOG, ANY_MONITOR, logic="any-short")


class CoverageTests(unittest.TestCase):
    def judge(self, rules, detectors=DETECTORS, muted=False):
        return coverage.evaluate(detectors, rules, muted)

    def test_the_live_shape_covers_every_monitor_and_the_listener(self):
        extra = [
            monitor("2", "ci-new-or-renamed", project=OTHER),
            monitor("3", "site", "uptime_domain_failure", OTHER),
            monitor("4", "errors", "metric_issue", OTHER),
            monitor("5", "off", enabled=False),
        ]
        found = self.judge([LISTENER_RULE, CATCH_ALL], DETECTORS + extra)
        self.assertEqual((found.monitors, found.uncovered, found.listener), (4, (), ""))

    def test_a_rule_that_lists_old_ids_leaves_a_renamed_monitor_uncovered(self):
        found = self.judge([rule(["555"], ALERTS)])
        self.assertEqual(found.uncovered, (coverage.LISTENER_MONITOR,))
        self.assertIn("no rule sends", found.listener)

    def test_the_zulip_sentry_integration_does_not_count(self):
        self.assertEqual(self.judge([rule(["1"], NATIVE)]).uncovered, (coverage.LISTENER_MONITOR,))

    def test_the_listener_must_reach_the_alerts_channel(self):
        found = self.judge([CATCH_ALL])
        self.assertEqual(found.uncovered, ())
        self.assertIn("#Alerts", found.listener)

    def test_a_missing_disabled_or_muted_listener_monitor_is_said(self):
        for detectors in (
            DETECTORS[1:],
            [monitor("1", coverage.LISTENER_MONITOR, enabled=False), *DETECTORS[1:]],
        ):
            self.assertIn("missing or disabled", self.judge([LISTENER_RULE], detectors).listener)
        self.assertIn("muted", self.judge([LISTENER_RULE, CATCH_ALL], muted=True).listener)

    def test_a_rule_that_cannot_fire_or_cannot_be_judged_does_not_count(self):
        for broken in (
            rule(["1"], ALERTS, enabled=False),
            rule(["1"], ALERTS, environment="production"),
            rule(["1"], ALERTS, triggers={"conditions": [{"type": "regression_event"}]}),
            rule(["1"], ALERTS, [{"type": "issue_priority_greater_or_equal", "comparison": 75}]),
            rule(["1"], ALERTS, [of_type("uptime_domain_failure")]),
            rule(["1"], ALERTS, [of_type("monitor_check_in_failure", include=False)]),
        ):
            self.assertEqual(self.judge([broken]).uncovered, (coverage.LISTENER_MONITOR,), broken)

    def test_a_switched_off_action_does_not_count(self):
        off = rule(["1"], ALERTS)
        off["actionFilters"][0]["actions"][0]["status"] = "disabled"
        self.assertEqual(self.judge([off]).uncovered, (coverage.LISTENER_MONITOR,))


class Answer(io.BytesIO):
    status = 200
    headers = {}  # noqa: RUF012

    def __enter__(self):
        return self


class FakeOpener:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def open(self, request, timeout=None):
        self.asked.append((request.get_method(), request.full_url))
        for part, body in self.pages.items():
            if part in request.full_url:
                return Answer(json.dumps(body).encode())
        raise AssertionError(request.full_url)


class RefusingOpener:
    """Answers every request with one HTTP status, or with no network at all."""

    def __init__(self, code):
        self.code = code

    def open(self, request, timeout=None):
        if self.code is None:
            raise URLError("no route")
        raise HTTPError(request.full_url, self.code, "refused", {}, None)


class ReadTests(unittest.TestCase):
    def test_read_asks_only_with_get_and_reads_the_listener_mute(self):
        opener = FakeOpener(
            {
                "/detectors/": DETECTORS,
                "/workflows/": [LISTENER_RULE, CATCH_ALL],
                f"/monitors/{coverage.LISTENER_MONITOR}/": {
                    "isMuted": False,
                    "environments": [{"isMuted": True}],
                },
            }
        )
        found = coverage.read("synthetic-read-token", opener=opener)
        self.assertIn("muted", found.listener)
        self.assertEqual({method for method, _ in opener.asked}, {"GET"})
        self.assertEqual(len(opener.asked), 3)

    def test_a_nested_field_of_the_wrong_shape_is_named_and_refused(self):
        for detectors, rules, field in (
            ([{**LISTENER, "enabled": "yes"}], [], "detector.enabled"),
            (DETECTORS, [{**CATCH_ALL, "detectorIds": "90"}], "workflow.detectorIds"),
            (DETECTORS, [{**CATCH_ALL, "actionFilters": [{"logicType": 1}]}], "logicType"),
            (DETECTORS, [{**CATCH_ALL, "triggers": {"conditions": ["x"]}}], "triggers.conditions"),
            (
                DETECTORS,
                [rule(["1"], ALERTS, [{"type": "issue_type", "comparison": 4}])],
                "comparison",
            ),
            (DETECTORS, [rule(["1"], ALERTS, [of_type(7)])], "comparison.value"),
            (DETECTORS, [rule(["1"], {"slug": ALERTS})], "targetIdentifier"),
            (DETECTORS, [rule(["1"], None)], "targetIdentifier"),
        ):
            opener = FakeOpener({"/detectors/": detectors, "/workflows/": rules})
            with self.assertRaisesRegex(AuditError, field):
                coverage.read("synthetic-read-token", opener=opener)

    def test_a_refused_token_is_told_apart_from_a_read_that_did_not_finish(self):
        for code, refused in ((401, True), (403, True), (429, False), (503, False)):
            with self.assertRaises(AuditError) as caught:
                coverage.read("synthetic-read-token", opener=RefusingOpener(code))
            self.assertEqual(isinstance(caught.exception, SentryRejected), refused, code)
            if refused:
                self.assertEqual(caught.exception.status, code)
        with self.assertRaises(AuditError) as caught:
            coverage.read("synthetic-read-token", opener=RefusingOpener(None))
        self.assertNotIsInstance(caught.exception, SentryRejected)

    def test_no_token_and_an_answer_of_another_shape_are_refused(self):
        for bad in ("", None, "two words"):
            with self.assertRaises(AuditError):
                coverage.read(bad)
        with self.assertRaises(AuditError):
            coverage.read(
                "synthetic-read-token", opener=FakeOpener({"/detectors/": {"detail": "no"}})
            )


if __name__ == "__main__":
    unittest.main()
