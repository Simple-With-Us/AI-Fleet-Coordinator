"""AFC-1078:  the issue lane's census, from the settings and a real registry file to its readers."""

import json
import threading
from pathlib import Path
from unittest import mock

from simple_tools import operator_registry as OR

from review_alerts import operator_loop, service
from review_alerts.operator_issue_census import IssueCensus
from review_alerts.operator_issue_origin_bridge import RegistryIssueOriginBinder
from review_alerts.operator_origin_bridge import RegistryOriginBinder
from review_alerts.operator_pr_origin import Held
from review_alerts.tests import test_title_origin as titles

REPO = titles.REPO


class IssueCensusTests(titles.TitleHarness):
    #: Two bots of one seat, by two names of it, and one seat with a single bot.
    ENV = {
        "RA_SEAT_MAP_JSON": json.dumps(
            {"swu-grok-build": "GROK-BUILD", "swu-grok": "GROK", "swu-claude": "CLAUDE"}
        ),
        "RA_PLATFORM_MAP_JSON": json.dumps({"GROK": "grok", "CLAUDE": "claude"}),
    }

    def issue_chat(self, sid, seat, *numbers):
        with mock.patch.dict(titles.PLATFORMS, GROK="grok", MC="muse"):
            chat = self.chat(sid, seat=seat)
            for number in numbers:
                OR.bind_issue(
                    self.db,
                    platform=titles.PLATFORMS[seat],
                    verified_host="server",
                    profile_scope="default",
                    native_session_id=sid,
                    repo=REPO,
                    number=number,
                    generation=chat["gen"],
                    verify_issue=lambda _repo, n: {"number": n, "kind": "issue"},
                )
        return chat

    def census(self, rows=None):
        self.maps = service.seat_map_from(self.ENV), service.platform_map_from(self.ENV)
        read = self.registry.issue_census if rows is None else lambda: rows
        return IssueCensus(read, *self.maps, repos={REPO})

    def test_a_seat_two_bots_share_keeps_its_issues_its_probe_and_both_bots_prs(self):
        grok = self.issue_chat("session-grok", "GROK", 41, 42)
        claude = self.issue_chat("session-aaaa", "CLAUDE", 43)
        census = self.census()
        self.assertEqual(
            {(r["tag"], r["session_id"], len(r["bound_issues"])) for r in census.sessions()},
            {("GROK", grok["sid"], 2), ("CLAUDE", claude["sid"], 1)},
        )
        self.assertEqual({r["number"] for r in census.owners()}, {41, 42, 43})
        for owner in census.owners():
            self.assertIn(service.seat_for(owner["seat"], self.maps[0]), ("GROK", "CLAUDE"))
        self.assertEqual(dict(census.dropped), {})
        probe = census.probe_target("GROK")
        self.assertEqual((probe["seat"], probe["session"]), ("GROK", grok["sid"]))
        origin = RegistryIssueOriginBinder(census.sessions, *self.maps).bind(REPO, 42)
        self.assertEqual((origin["seat"], origin["session"]), ("GROK", grok["sid"]))
        for number, slug in ((1, "swu-grok-build"), (2, "swu-grok")):
            row = self.created(number, slug, grok)
            origin = RegistryOriginBinder(titles.Census([row]), self.call, *self.maps).bind(
                REPO, number
            )
            self.assertEqual((origin["seat"], origin["session"]), ("GROK", grok["sid"]))

    def test_a_platform_the_registry_files_under_another_name_keeps_its_issues(self):
        """Grok's chats are stored as grok-leader, and the settings say grok:  one bot, one seat."""
        chat = self.issue_chat("session-grok", "GROK", 41)
        self.assertEqual(self.registry.issue_census()[0]["platform"], "grok-leader")
        env = dict(self.ENV, RA_SEAT_MAP_JSON=json.dumps({"swu-grok-build": "GROK"}))
        with mock.patch.object(type(self), "ENV", env):
            census = self.census()
        self.assertEqual([r["session_id"] for r in census.sessions()], [chat["sid"]])
        self.assertEqual(dict(census.dropped), {})

    def test_every_issue_left_out_is_counted_by_its_reason(self):
        good = {
            "platform": "claude",
            "seat": "CLAUDE",
            "session_id": "session-aaaa",
            "letter": "AA",
            "generation": 1,
            "verified_host": "server",
            "profile_scope": "default",
            "bound_issues": [{"repo": REPO, "number": 1, "generation": 1, "ts": ""}],
        }
        two = good["bound_issues"] * 2
        rows = [
            good,
            "not a row",
            dict(good, bound_issues=7),
            dict(good, seat="MC", bound_issues=two),
            dict(good, platform="codex"),
            dict(good, letter=""),
            dict(good, bound_issues=[{"repo": REPO, "number": True, "generation": 1}]),
            dict(good, closed_at="2026-12-23T00:00:00Z"),
        ]
        census = self.census(rows)
        want = {
            "row-invalid": 2,
            "seat-unmapped": 2,
            "platform-mismatch": 1,
            "identity-incomplete": 1,
            "issue-invalid": 1,
        }
        self.assertEqual(len(census.sessions()), 1)
        self.assertEqual(dict(census.dropped), want)
        census.owners()
        self.assertEqual(dict(census.dropped), want, "a second read starts the count again")
        census.platform_map.pop("CLAUDE")
        census._census = lambda: [good]
        self.assertEqual(census.sessions(), [])
        self.assertEqual(dict(census.dropped), {"platform-not-configured": 1})

    def test_a_failed_read_keeps_the_last_counts_and_names_itself(self):
        unmapped = {"seat": "MC", "bound_issues": [{}, {}]}
        census = self.census([unmapped])
        self.assertEqual(census.owners(), [])
        for read, stopping, reason in (
            (mock.Mock(side_effect=OSError("PRIVATE")), False, "OSError"),
            (lambda: None, False, "Held:issue-census-invalid"),
            (lambda: [unmapped], True, "Held:operator-stopping"),
        ):
            with self.subTest(reason=reason):
                census._census, census.stop = read, lambda stopping=stopping: stopping
                with self.assertRaises(Held):
                    census.probe_target("GROK")
                self.assertEqual(dict(census.dropped), {"seat-unmapped": 2})
                self.assertEqual(census.read_error, reason)
        census._census, census.stop = lambda: [], None
        census.sessions()
        self.assertEqual((dict(census.dropped), census.read_error), ({}, ""))

    def test_only_a_missing_issue_list_means_no_issues(self):
        for value in ("", 0, False, {}, (), "x", 7):
            with self.subTest(value=value):
                census = self.census([{"seat": "CLAUDE", "bound_issues": value}])
                self.assertEqual(census.sessions(), [])
                self.assertEqual(dict(census.dropped), {"row-invalid": 1})
        for row in ({}, {"bound_issues": None}, {"bound_issues": []}):
            with self.subTest(row=row):
                census = self.census([dict(row, seat="CLAUDE")])
                self.assertEqual(census.sessions(), [])
                self.assertEqual(sum(census.dropped.values()), 0)

    def test_the_running_service_shows_the_count_in_its_status(self):
        self.issue_chat("session-grok", "GROK", 41)
        self.issue_chat("session-muse", "MC", 51, 52)
        folder = Path(self.tmp.name)
        for key in ("service", "wake"):
            (folder / key).write_text("fixture-%s-key" % key)
        env = dict(
            self.ENV,
            RA_ENABLED="true",
            RA_REPOS=REPO,
            RA_STATE_DIR=str(folder / "state"),
            RA_SERVICE_TOKEN_FILE=str(folder / "service"),
            RA_WAKE_KEY_FILE=str(folder / "wake"),
            RA_SELFTEST_SEAT="GROK",
        )
        stop, seen = threading.Event(), []

        def cycle(runner):
            seen.append(({r["number"] for r in runner.issue_owner_provider()}, runner))
            seen.append(runner.issue_probe_target()["seat"])
            stop.set()
            return dict(prs=0)

        with (
            mock.patch.object(service.AlertService, "cycle", cycle),
            mock.patch.object(operator_loop.wakes.WakeClient, "check_required_session_support"),
        ):
            operator_loop.start(
                env,
                self.registry,
                stop,
                mock.Mock(),
                operator_send=mock.Mock(),
                destination_for_origin=mock.Mock(),
            ).join(5)
        self.assertEqual(len(seen), 2, "the service did not run a cycle")
        (numbers, runner), gate = seen
        self.assertEqual((numbers, gate), ({41}, "GROK"))
        status = runner.status_snapshot()
        self.assertEqual(status["issue_census_dropped"], {"seat-unmapped": 2})
        self.assertEqual(status["issue_census_error"], "")
        # The service has stopped, so the next read is refused.
        with self.assertRaises(Held):
            runner.issue_owner_provider()
        status = runner.status_snapshot()
        self.assertEqual(status["issue_census_dropped"], {"seat-unmapped": 2})
        self.assertEqual(status["issue_census_error"], "Held:operator-stopping")
