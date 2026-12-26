"""Monitors failing longer than a day.  Fixtures only:  nothing here calls Sentry or Zulip."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cron_monitor_audit import stuck
from cron_monitor_audit.sentry import parse_monitor_page

NOW = datetime(2026, 12, 24, 18, 0, tzinfo=UTC)


def ago(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def row(slug, status, last=None, since=None, monitor="active", muted=False):
    env = {"name": "production", "status": status, "lastCheckIn": last}
    env["activeIncident"] = {"startingTimestamp": since} if since else None
    return {
        "slug": slug,
        "status": monitor,
        "isMuted": muted,
        "project": {"slug": "fleet-infra"},
        "environments": [env],
    }


def found(rows, first_seen=None):
    return [s.slug for s in stuck.stuck_monitors(parse_monitor_page(rows), NOW, first_seen)]


class StuckTests(unittest.TestCase):
    def test_only_a_failure_older_than_a_day_counts(self):
        rows = [
            row("old-incident", "error", last=ago(1), since=ago(30)),
            row("new-incident", "error", last=ago(1), since=ago(3)),
            row("old-failed-check-in", "error", last=ago(48)),
            row("healthy", "ok", last=ago(100)),
            row("turned-off", "error", last=ago(100), monitor="disabled"),
        ]
        self.assertEqual(found(rows), ["old-failed-check-in", "old-incident"])

    def test_a_miss_is_not_dated_from_the_last_good_check_in(self):
        self.assertEqual(found([row("just-missed", "missed_checkin", last=ago(25))]), [])

    def test_no_incident_counts_from_when_it_was_first_seen(self):
        rows = [row("muted-daily", "error", last=ago(3), muted=True)]
        self.assertEqual(found(rows), [])
        self.assertEqual(found(rows, {"fleet-infra/muted-daily": ago(30)}), ["muted-daily"])

    def test_a_healthy_environment_does_not_date_a_failing_one(self):
        monitor = row("two-envs", "error", last=ago(2))
        monitor["environments"].append({"name": "old", "status": "ok", "lastCheckIn": ago(500)})
        self.assertEqual(found([monitor]), [])

    def test_muted_monitors_are_listed_apart_with_owner_clock_times(self):
        monitors = parse_monitor_page(
            [
                row("loud", "error", since=ago(30)),
                row("quiet", "error", since=ago(30), muted=True),
            ]
        )
        text = stuck.message(stuck.stuck_monitors(monitors, NOW))
        self.assertIn("failing for more than a day:\u00a0 2.", text)
        self.assertLess(text.index("`loud`"), text.index("Muted in Sentry"))
        self.assertLess(text.index("Muted in Sentry"), text.index("`quiet`"))
        self.assertIn("at least since Dec 23, 2026, 6:00 AM", text)
        self.assertNotIn("@", text)


class PostTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state.json"
        self.sent: list[str] = []

    def run_at(self, hours, rows, accepted=True):
        def send(body):
            self.sent.append(body)
            return accepted

        return stuck.run_post(
            parse_monitor_page(rows), self.path, NOW + timedelta(hours=hours), send
        )

    def test_posts_on_change_and_again_daily_and_says_when_clear(self):
        broken = [row("loud", "error", since=ago(30))]
        self.assertEqual(self.run_at(0, broken), "posted")
        self.assertEqual(self.run_at(1, broken), "quiet")
        self.assertEqual(self.run_at(23, broken), "quiet")
        self.assertEqual(self.run_at(24, broken), "posted")
        more = [*broken, row("second", "error", since=ago(30))]
        self.assertEqual(self.run_at(25, more), "posted")
        fixed = [row("loud", "ok"), row("second", "ok")]
        self.assertEqual(self.run_at(26, fixed), "posted")
        self.assertIn("none has been failing", self.sent[-1])
        self.assertEqual(self.run_at(80, fixed), "quiet")
        self.assertEqual(len(self.sent), 4)

    def test_nothing_broken_posts_nothing(self):
        self.assertEqual(self.run_at(0, [row("fine", "ok")]), "quiet")
        self.assertEqual(self.sent, [])

    def test_a_refused_post_is_tried_again(self):
        broken = [row("loud", "error", since=ago(30))]
        self.assertEqual(self.run_at(0, broken, accepted=False), "failed")
        self.assertEqual(self.run_at(1, broken), "posted")


class DropInTests(unittest.TestCase):
    def test_the_unit_names_a_tracked_file_and_needs_no_variable(self):
        repo = Path(__file__).resolve().parents[3]
        text = (repo / "scripts/systemd/fleet-tools-doctor.service.d/cron-monitors.conf").read_text(
            encoding="utf-8"
        )
        command = next(line for line in text.splitlines() if line.startswith("ExecStartPost="))
        self.assertNotIn("$", command)
        script = command.split("/fleet-cli/repo/", 1)[1].split()[0]
        self.assertTrue((repo / script).is_file(), script)


if __name__ == "__main__":
    unittest.main()
