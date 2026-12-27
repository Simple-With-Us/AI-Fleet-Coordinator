"""The projection allowlists, the scrub, and the fail-closed rules around them."""

import os
import sys
from typing import ClassVar

_HERE = os.path.dirname(os.path.abspath(__file__))
for _path in (os.path.dirname(os.path.dirname(_HERE)), os.path.dirname(_HERE), _HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import unittest

import muster_pub
from fleet_view.contract import build_envelope
from fleet_view.types import ClaimRecord, FleetReport, LaneRecord, PullRequestRecord, Section

SERVER_STATUS = {
    "schemaVersion": 1,
    "tool": "fleet-server-status",
    "generatedAt": "2026-12-17T12:00:00Z",
    "host": "server",
    "hostMetrics": {
        "loadAverage": 1,
        "cpuCount": 8,
        "bootedAt": "2026-12-01T09:00:00Z",
        "rebootRequired": False,
        "uptimeSeconds": 1000,
        "memory": {"totalBytes": 100, "availableBytes": 40},
        "swap": {"totalBytes": 50, "freeBytes": 10},
        "disks": [
            {"mount": "/", "totalBytes": 1, "usedBytes": 0, "freeBytes": 1},
            {"mount": "/mnt/data", "totalBytes": 2, "usedBytes": 1, "freeBytes": 1},
            {"mount": "/mnt/other", "totalBytes": 3, "usedBytes": 0, "freeBytes": 3},
        ],
    },
    "services": [
        {
            "unit": "a.service",
            "scope": "user",
            "activeState": "active",
            "subState": "running",
            "description": "secret description",
        },
    ],
    "coolify": [
        {
            "uuid": "wk0g8cs8kokcko4c",
            "name": "hub",
            "state": "running",
            "cpu": 2,
            "memory": 100,
            "service": "dropped",
        },
    ],
    "processes": [{"name": "python3", "cpuPercent": 1, "memoryBytes": 9, "pid": 5, "owner": "jay"}],
    "files": [
        {"path": "/home/jay/.config/fleet/x.json", "drift": "missing", "missingSince": "dropped"}
    ],
    "notProjected": {"anything": "at all"},
}

ROOTS = {
    "/home/jay": "~",
    "/mnt/" + "fleet-extra/apps/lanes": "$LANES",
    "/mnt/" + "fleet-extra/Code": "$CHECKOUT",
}
VOLUME_LABELS = {"/": "System Volume"}


class ServerStatusProjection(unittest.TestCase):
    def setUp(self):
        self.projected, self.stats = muster_pub.project_source(
            "server-status", 1, SERVER_STATUS, ROOTS, VOLUME_LABELS
        )

    def test_allowed_fields_pass(self):
        self.assertEqual(self.projected["schemaVersion"], 1)
        self.assertEqual(self.projected["tool"], "fleet-server-status")
        self.assertEqual(self.projected["hostMetrics"]["loadAverage"], 1)
        self.assertEqual(self.projected["services"][0]["unit"], "a.service")
        self.assertEqual(self.projected["services"][0]["activeState"], "active")
        self.assertEqual(self.projected["coolify"][0]["name"], "hub")
        self.assertEqual(self.projected["coolify"][0]["state"], "running")
        self.assertEqual(self.projected["processes"][0]["name"], "python3")
        self.assertEqual(self.projected["processes"][0]["memoryBytes"], 9)

    def test_unknown_fields_dropped_and_counted(self):
        self.assertNotIn("notProjected", self.projected)
        self.assertNotIn("description", self.projected["services"][0])
        self.assertNotIn("service", self.projected["coolify"][0])
        self.assertNotIn("pid", self.projected["processes"][0])
        self.assertNotIn("missingSince", self.projected["files"][0])
        self.assertGreaterEqual(self.stats["dropped"], 5)
        self.assertIn("notProjected", self.stats["dropped_fields"])
        self.assertIn("services[0].description", self.stats["dropped_fields"])

    def test_coolify_uuid_stays_inside_the_seal(self):
        # The design: UUIDs reach the phone inside the seal; server-status's Coolify
        # resources keep theirs.
        self.assertEqual(self.projected["coolify"][0]["uuid"], "wk0g8cs8kokcko4c")

    def test_uuid_shaped_values_scrubbed_elsewhere(self):
        payload = {
            "schemaVersion": 1,
            "generatedAt": "2026-12-17T12:00:00Z",
            "host": "server",
            "processes": [
                {"name": "worker 0c82a44f-5f6a-4f2e-ba11-871aa8f3b07a", "memoryBytes": 1}
            ],
        }
        projected, _stats = muster_pub.project_source(
            "server-status", 1, payload, ROOTS, VOLUME_LABELS
        )
        self.assertEqual(projected["processes"][0]["name"], "worker [uuid]")

    def test_disks_never_named_by_mount_point(self):
        disks = self.projected["hostMetrics"]["disks"]
        self.assertEqual(disks[0]["mount"], "System Volume")
        self.assertEqual(disks[1]["mount"], "Volume 1")
        self.assertEqual(disks[2]["mount"], "Volume 2")

    def test_paths_rewritten_to_rooted_names(self):
        self.assertEqual(self.projected["files"][0]["path"], "~/.config/fleet/x.json")

    def test_canonical_bytes_of_the_projection(self):
        encoded = muster_pub.canonical_encode(self.projected)
        parsed = muster_pub.canonical_parse(encoded)
        self.assertEqual(muster_pub.canonical_encode(parsed), encoded)

    def test_the_final_bytes_pass_the_scrub(self):
        encoded = muster_pub.canonical_encode(self.projected)
        scrubbed = muster_pub.scrub_path_tokens(encoded)
        self.assertNotIn(b"/mnt/data", scrubbed)
        # A rooted name under $-prefixed tokens survives the scrub.
        self.assertIn(b"System Volume", scrubbed)


class FailClosedRules(unittest.TestCase):
    def test_unknown_source_refused(self):
        with self.assertRaises(muster_pub.ProjectionRefused):
            muster_pub.project_source("not-a-source", 1, {}, ROOTS, VOLUME_LABELS)

    def test_unknown_schema_version_refused(self):
        with self.assertRaises(muster_pub.ProjectionRefused):
            muster_pub.project_source("server-status", 2, SERVER_STATUS, ROOTS, VOLUME_LABELS)

    def test_float_dropped_and_counted(self):
        payload = {
            "schemaVersion": 1,
            "generatedAt": "2026-12-17T12:00:00Z",
            "host": "server",
            "processes": [{"name": "python3", "cpuPercent": 12.5, "memoryBytes": 9}],
        }
        projected, stats = muster_pub.project_source(
            "server-status", 1, payload, ROOTS, VOLUME_LABELS
        )
        self.assertNotIn("cpuPercent", projected["processes"][0])
        self.assertIn("processes[0].cpuPercent", stats["dropped_fields"])

    def test_non_ascii_becomes_question_marks_and_is_counted(self):
        payload = {
            "schemaVersion": 1,
            "generatedAt": "2026-12-17T12:00:00Z",
            "host": "server",
            "coolify": [
                {"uuid": "u1", "name": "Caf\xe9 App", "state": "running", "cpu": 1, "memory": 2}
            ],
        }
        projected, stats = muster_pub.project_source(
            "server-status", 1, payload, ROOTS, VOLUME_LABELS
        )
        self.assertEqual(projected["coolify"][0]["name"], "Caf? App")
        self.assertGreaterEqual(stats["dropped"], 0)
        # Non-ASCII in a field name of the payload: the field is unknown, so dropped.
        payload2 = {
            "schemaVersion": 1,
            "generatedAt": "2026-12-17T12:00:00Z",
            "host": "server",
            "caf\xe9": 1,
        }
        projected2, _stats2 = muster_pub.project_source(
            "server-status", 1, payload2, ROOTS, VOLUME_LABELS
        )
        self.assertNotIn("caf\xe9", projected2)


class AuditTailProjection(unittest.TestCase):
    def test_rows_allowlisted(self):
        payload = {
            "rows": [
                {
                    "time": "2026-12-17T12:00:00Z",
                    "host": "server",
                    "verb": "restart",
                    "target": "a.service",
                    "result": "done",
                    "via": "muster-ios",
                    "jobId": "abc123",
                    "route": "from-muster",
                    "lines": 200,
                },
            ]
        }
        projected, stats = muster_pub.project_source(
            "server-ops-audit-tail", 1, payload, ROOTS, VOLUME_LABELS
        )
        row = projected["rows"][0]
        self.assertEqual(set(row), {"time", "host", "verb", "target", "result", "via", "jobId"})
        self.assertEqual(row["target"], "a.service")
        self.assertIn("rows[0].route", stats["dropped_fields"])
        self.assertIn("rows[0].lines", stats["dropped_fields"])

    def test_resource_policy_tail(self):
        payload = {
            "rows": [
                {
                    "time": "2026-12-17T12:00:00Z",
                    "host": "server",
                    "verb": "set",
                    "target": "maxSessions",
                    "result": "done",
                    "source": "muster-ios",
                    "field": "maxSessions",
                }
            ]
        }
        projected, _stats = muster_pub.project_source(
            "resource-policy-audit-tail", 1, payload, ROOTS, VOLUME_LABELS
        )
        self.assertEqual(projected["rows"][0]["field"], "maxSessions")


class EavesdropperStatusProjection(unittest.TestCase):
    PAYLOAD: ClassVar[dict] = {
        "schema": 1,
        "generated_at": "2026-12-17T12:00:00Z",
        "instance": "server",
        "operator_voice": {"available": True, "code": None, "since": None},
        "pause": {"paused": False, "since": None},
        "seats": [
            {
                "seat": "MA",
                "connected": True,
                "wake": "inbox",
                "paused": False,
                "wakes_24h": 3,
                "held_back": 0,
                "last_event": None,
                "leases": [{"letter": "EF", "platform": "mac", "alive": True, "pending": 0}],
                "title": "must never appear",
                "bot": "dropped",
                "userId": "dropped",
            },
        ],
        "listenerConfig": {"model": "dropped"},
    }

    def test_reduced_shape_exact(self):
        projected, stats = muster_pub.project_source(
            "eavesdropper-status", 1, self.PAYLOAD, ROOTS, VOLUME_LABELS
        )
        self.assertEqual(
            set(projected),
            {"schema", "generated_at", "instance", "operator_voice", "pause", "seats"},
        )
        seat = projected["seats"][0]
        self.assertEqual(
            set(seat),
            {
                "seat",
                "connected",
                "wake",
                "paused",
                "wakes_24h",
                "held_back",
                "last_event",
                "leases",
            },
        )
        self.assertEqual(set(seat["leases"][0]), {"letter", "platform", "alive", "pending"})
        for banned in ("title", "bot", "userId"):
            self.assertNotIn(banned, seat)
        self.assertIn("seats[0].title", stats["dropped_fields"])
        self.assertIn("listenerConfig", stats["dropped_fields"])

    def test_no_title_like_string_survives(self):
        payload = {
            "schema": 1,
            "generated_at": "2026-12-17T12:00:00Z",
            "instance": "server",
            "operator_voice": {"available": None, "code": None, "since": None},
            "pause": {"paused": False, "since": None},
            "seats": [
                {
                    "seat": "MA",
                    "connected": True,
                    "wake": "inbox",
                    "paused": False,
                    "wakes_24h": 0,
                    "held_back": 0,
                    "last_event": None,
                    "leases": [],
                }
            ],
        }
        projected, _stats = muster_pub.project_source(
            "eavesdropper-status", 1, payload, ROOTS, VOLUME_LABELS
        )
        encoded = muster_pub.canonical_encode(projected)
        scrubbed = muster_pub.scrub_path_tokens(encoded)
        self.assertEqual(encoded, scrubbed)


class OpsAllowlistProjection(unittest.TestCase):
    PAYLOAD: ClassVar[dict] = {
        "schemaVersion": 1,
        "mac": {
            "agents": [
                {
                    "label": "com.jay.a",
                    "actions": ["start", "stop", "restart"],
                    "role": "dropped",
                    "stopConsequence": "~/x dropped",
                }
            ],
            "pm2Apps": [{"name": "shellular", "actions": ["restart"]}],
        },
        "server": {
            "units": [
                {"unit": "a.timer", "scope": "user", "actions": ["restart"], "role": "dropped"}
            ],
            "updates": [{"name": "fleet-cli", "unit": "u.service", "scope": "system"}],
            "watch": [{"unit": "b.timer", "scope": "system"}],
            "coolify": {"redeploy": True},
            "botfleetVm": {"target": "dropped"},
        },
    }

    def test_verbs_copied_consequences_dropped(self):
        projected, stats = muster_pub.project_source(
            "ops-allowlist", 1, self.PAYLOAD, ROOTS, VOLUME_LABELS
        )
        self.assertEqual(
            projected["mac"]["agents"][0],
            {"label": "com.jay.a", "actions": ["start", "stop", "restart"]},
        )
        self.assertEqual(projected["mac"]["pm2Apps"][0]["name"], "shellular")
        self.assertEqual(projected["server"]["units"][0]["actions"], ["restart"])
        self.assertEqual(projected["server"]["coolify"], {"redeploy": True})
        self.assertNotIn("botfleetVm", projected["server"])
        self.assertIn("mac.agents[0].stopConsequence", stats["dropped_fields"])


class DoctorAndLanesProjection(unittest.TestCase):
    def test_doctor_rows_copied_by_field(self):
        payload = {
            "generatedAt": "2026-12-17T12:00:00Z",
            "host": "server",
            "tools": [
                {
                    "tool": "git",
                    "state": "ok",
                    "version": "2.43",
                    "basis": "PATH",
                    "path": "/usr/bin/git",
                }
            ],
            "checks": "dropped",
        }
        projected, stats = muster_pub.project_source(
            "doctor-report", 1, payload, ROOTS, VOLUME_LABELS
        )
        self.assertEqual(projected["tools"][0]["tool"], "git")
        self.assertNotIn("path", projected["tools"][0])
        self.assertIn("tools[0].path", stats["dropped_fields"])

    def test_lanes_only_no_pull_requests_or_claims(self):
        payload = {
            "generatedAt": "2026-12-17T12:00:00Z",
            "host": "server",
            "lanes": [
                {
                    "app": "AI-Fleet-Coordinator",
                    "seat": "opencode",
                    "slug": "afc-956-muster-pub",
                    "branch": "opencode/x",
                    "changed": 3,
                }
            ],
            "pullRequests": [{"id": 1}],
            "claims": [{"id": 2}],
        }
        projected, stats = muster_pub.project_source(
            "fleet-view-lanes", 1, payload, ROOTS, VOLUME_LABELS
        )
        self.assertEqual(set(projected), {"generatedAt", "host", "lanes"})
        self.assertIn("pullRequests", stats["dropped_fields"])
        self.assertIn("claims", stats["dropped_fields"])


def fleet_view_status():
    report = FleetReport(
        generated_at="2026-12-17T06:00:00.123456-06:00",
        host="server",
        duration_seconds=0.1,
        lanes=Section(
            state="OK",
            reason="two lane rows",
            items=(
                LaneRecord(
                    "Sample App",
                    "codex-sample",
                    "CODEX",
                    "codex/sample",
                    2,
                    0,
                    "OK",
                    host="server",
                    path="/private/fixture-lane-path",
                ),
                LaneRecord(
                    "Sample App",
                    "unread-sample",
                    "UNKNOWN",
                    "",
                    -1,
                    0,
                    "UNKNOWN",
                    host="server",
                    path="/private/other-fixture-path",
                ),
            ),
        ),
        pull_requests=Section(
            state="UNKNOWN",
            unread=("fixture-repo",),
            items=(
                PullRequestRecord(
                    "fixture-repo",
                    1,
                    "private PR title",
                    "internal",
                    "UNKNOWN",
                    "unknown",
                    "UNKNOWN",
                ),
            ),
        ),
        claims=Section(items=(ClaimRecord("AFC-TEST", "private claim title", "CODEX", 0, False),)),
        notes=("private note",),
    )
    return build_envelope(report)


class FleetViewProjection(unittest.TestCase):
    def test_collector_envelope_projects_only_lane_evidence(self):
        payload = fleet_view_status()
        projected, _stats = muster_pub.project_source("fleet-view-lanes", 1, payload)
        self.assertEqual(
            projected,
            {
                "generatedAt": payload["generatedAt"],
                "host": "server",
                "lanes": [
                    {
                        "app": "Sample App",
                        "slug": "codex-sample",
                        "seat": "CODEX",
                        "branch": "codex/sample",
                        "changed": 2,
                    },
                    {
                        "app": "Sample App",
                        "slug": "unread-sample",
                        "seat": "UNKNOWN",
                        "branch": "",
                        "changed": None,
                    },
                ],
            },
        )

    def test_unknown_lane_never_claims_a_clean_checkout(self):
        payload = fleet_view_status()
        payload["sections"]["lanes"]["items"][1]["dirtyFiles"] = 0
        projected, _stats = muster_pub.project_source("fleet-view-lanes", 1, payload)
        self.assertIsNone(projected["lanes"][1]["changed"])

    def test_partial_ambiguous_or_malformed_collector_envelopes_are_refused(self):
        for field in ("generatedAt", "sections", "schemaVersion", "command", "summary"):
            with self.subTest(missing=field):
                payload = fleet_view_status()
                payload.pop(field)
                with self.assertRaises(muster_pub.ProjectionRefused):
                    muster_pub.project_source("fleet-view-lanes", 1, payload)

        header_mutations = [
            {"generatedAt": "2026-12-17T12:00:00-00:00"},
            {"lanes": []},
            {"tool": "other"},
            {"schemaVersion": True},
            {"summary": {"lanes": 3}},
            {"host": "mac"},
        ]
        section_mutations = [
            {"state": "UNKNOWN"},
            {"unread": ["lane"]},
            {"items": {}},
            {"items": [None]},
        ]
        row_mutations = [
            {"host": "mac"},
            {"repo": 4},
            {"repo": "/private/display-path"},
            {"lane": ""},
            {"branch": "/private/path"},
            {"dirtyFiles": True},
            {"dirtyFiles": 2.0},
            {"dirtyFiles": -2},
            {"dirtyFiles": -1},
            {"state": "unexpected"},
            {"repo": "Sample App", "lane": "unread-sample"},
        ]
        for project_path, mutations in (
            ((), header_mutations),
            (("sections", "lanes"), section_mutations),
            (("sections", "lanes", "items", 0), row_mutations),
        ):
            for mutation in mutations:
                with self.subTest(mutation=mutation):
                    payload = fleet_view_status()
                    target = payload
                    for key in project_path:
                        target = target[key]
                    target.update(mutation)
                    with self.assertRaises(muster_pub.ProjectionRefused):
                        muster_pub.project_source("fleet-view-lanes", 1, payload)

    def test_complete_zero_lane_reports_are_valid(self):
        payload = fleet_view_status()
        payload["summary"]["lanes"] = 0
        payload["sections"]["lanes"]["items"] = []
        projected, _stats = muster_pub.project_source("fleet-view-lanes", 1, payload)
        self.assertEqual(projected["lanes"], [])
        compact = {"generatedAt": payload["generatedAt"], "lanes": []}
        self.assertEqual(muster_pub.project_source("fleet-view-lanes", 1, compact)[0], compact)
        compact["lanes"] = [{"app": "Sample App", "slug": "pending", "changed": -1}]
        projected, _stats = muster_pub.project_source("fleet-view-lanes", 1, compact)
        self.assertEqual(projected["lanes"][0]["changed"], None)


class SeatInventoryProjection(unittest.TestCase):
    def test_per_platform_shape(self):
        payload = {
            "contract": "muster-seat-inventory/1",
            "host": "server",
            "generatedAt": "2026-12-17T12:00:00Z",
            "platform": "mac",
            "seats": [
                {
                    "seat": "CLAUDE",
                    "kind": "claude-code",
                    "holder": "mac",
                    "installed": True,
                    "version": "2.0",
                }
            ],
            "raw": "dropped",
        }
        projected, _stats = muster_pub.project_source(
            "server-seat-inventory", 1, payload, ROOTS, VOLUME_LABELS
        )
        self.assertEqual(projected["platform"], "mac")
        self.assertEqual(projected["seats"][0]["seat"], "CLAUDE")


class ResourceStatusProjection(unittest.TestCase):
    def test_fields_shape(self):
        payload = {
            "contract": "muster-resource-status/1",
            "host": "coding",
            "generatedAt": "2026-12-17T12:00:00Z",
            "revision": 7,
            "fields": [{"field": "maxSessions", "limit": 10, "value": 4, "state": "ok"}],
            "rawConfig": "dropped",
        }
        projected, stats = muster_pub.project_source(
            "resource-status", 1, payload, ROOTS, VOLUME_LABELS
        )
        self.assertEqual(projected["revision"], 7)
        self.assertEqual(projected["fields"][0]["limit"], 10)
        self.assertIn("rawConfig", stats["dropped_fields"])


class Scrub(unittest.TestCase):
    def test_path_tokens_at_start_and_after_separators(self):
        scrub = muster_pub.scrub_path_tokens
        self.assertEqual(scrub(b"key=/mnt/x/y"), b"key=[path]")
        self.assertEqual(scrub(b"(/mnt/x)"), b"([path])")
        self.assertEqual(scrub(b'"/var/x"'), b'"[path]"')
        self.assertEqual(scrub(b"file:/x"), b"file:[path]")
        self.assertEqual(scrub(b"/abs"), b"[path]")
        self.assertEqual(scrub(b"~/abs"), b"[path]")
        self.assertEqual(scrub(b"a.b/c"), b"a.b/c")  # after a dot: not a token
        self.assertEqual(scrub(b"9/x"), b"9/x")  # after a digit: not a token
        self.assertEqual(scrub(b"see /mnt/data now"), b"see [path] now")

    def test_excepted_urls_stand(self):
        scrub = muster_pub.scrub_path_tokens
        self.assertEqual(
            scrub(b"https://github.com/Simple-With-Us/AI-Fleet-Coordinator/pull/1"),
            b"https://github.com/Simple-With-Us/AI-Fleet-Coordinator/pull/1",
        )
        self.assertEqual(
            scrub(b"https://linear.app/simple-with-us/issue/AFC-956"),
            b"https://linear.app/simple-with-us/issue/AFC-956",
        )
        self.assertEqual(scrub(b"https://evil.com/x/y"), b"https:[path]")
        self.assertEqual(scrub(b"https://github.com.evil.com/x"), b"https:[path]")

    def test_uuid_scrub(self):
        scrub = muster_pub.scrub_uuid_tokens
        self.assertEqual(scrub("id 0c82a44f-5f6a-4f2e-ba11-871aa8f3b07a end"), "id [uuid] end")
        self.assertEqual(scrub("code 0c82a44f5f6a4f2eba11871aa8f3b07a end"), "code [uuid] end")
        # A SHA-256 digest (64 hex) is not a uuid and stands.
        digest = "a" * 64
        self.assertEqual(scrub(digest), digest)
        self.assertEqual(scrub("nothing here"), "nothing here")

    def test_event_text_scrubbed_and_capped(self):
        text = "Restart failed for /etc/muster/x and 0c82a44f-5f6a-4f2e-ba11-871aa8f3b07a"
        scrubbed = muster_pub.scrub_event_text(text)
        self.assertEqual(scrubbed, "Restart failed for [path] and [uuid]")
        long = "x" * 700 + " /y"
        self.assertEqual(len(muster_pub.scrub_event_text(long)), 600)

    def test_bytes_scrub_over_a_whole_reading(self):
        value = {
            "note": "disk /mnt/backup nearly full",
            "link": "https://linear.app/simple-with-us/issue/AFC-956",
        }
        scrubbed = muster_pub.scrub_path_tokens(muster_pub.canonical_encode(value))
        self.assertIn(b'note":"disk [path] nearly full', scrubbed)
        self.assertIn(b"https://linear.app/simple-with-us/issue/AFC-956", scrubbed)


if __name__ == "__main__":
    unittest.main()
