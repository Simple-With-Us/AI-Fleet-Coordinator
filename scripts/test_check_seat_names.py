#!/usr/bin/env python3
"""Unit tests for scripts/check-seat-names.py (line scanning only;  the git
plumbing is a thin shell exercised in CI)."""

import importlib.util
import pathlib
import unittest

SPEC = importlib.util.spec_from_file_location(
    "check_seat_names",
    pathlib.Path(__file__).with_name("check-seat-names.py"),
)
LINT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(LINT)


class SeatNameScanTest(unittest.TestCase):
    def test_new_shared_service_name_is_a_violation(self):
        violations = LINT.find_violations([("docker-compose.yml", "  echo-mail-relay:")])
        self.assertEqual(len(violations), 1)
        self.assertIn("echo", violations[0][2])

    def test_seat_named_volume_is_a_violation(self):
        violations = LINT.find_violations([("docker-compose.yml", "      - wise-cache-data:/data")])
        self.assertEqual(len(violations), 1)

    def test_uppercase_short_names_only(self):
        # lowercase prose must not trip the short-name list
        self.assertEqual(
            LINT.find_violations([("config.toml", "# comma, program and agenda stay prose")]),
            [],
        )
        violations = LINT.find_violations([("config.toml", 'default_seat = "MA"')])
        self.assertEqual(len(violations), 1)
        self.assertIn("ma", violations[0][2])

    def test_per_seat_zulip_credentials_allowed(self):
        self.assertEqual(
            LINT.find_violations(
                [("listener.toml", 'creds = "env"  # ZULIP_ECHO_EMAIL, ZULIP_ECHO_API_KEY')]
            ),
            [],
        )

    def test_per_seat_route_credentials_allowed(self):
        self.assertEqual(
            LINT.find_violations([("config.toml", 'ECHO_LISTENER_HMAC_KEY = "env"')]),
            [],
        )

    def test_seat_sections_and_labels_allowed(self):
        self.assertEqual(
            LINT.find_violations(
                [
                    ("listener.toml", "[seat.WISE]"),
                    ("workflow.yml", "          seat:MA"),
                    ("workflow.yml", "          claimed:CLAUDE"),
                ]
            ),
            [],
        )

    def test_routine_wiring_allowed(self):
        self.assertEqual(
            LINT.find_violations(
                [
                    (
                        "listener.toml",
                        'routine = { url_env = "MA_ROUTINE_URL", key_env = "MA_ROUTINE_KEY" }',
                    )
                ]
            ),
            [],
        )

    def test_backups_allowed(self):
        self.assertEqual(
            LINT.find_violations(
                [("workflow.yml", "    com.jay.mac-cleanup.plist.bak-claude-20260901064238")]
            ),
            [],
        )

    def test_allowlisted_token_cannot_hide_a_seat_named_resource(self):
        # The allowlist exempts its own span only:  a per-seat credential in a
        # comment must not let a seat-named shared resource through.
        violations = LINT.find_violations(
            [("docker-compose.yml", "  echo-mail-relay:  # ZULIP_ECHO_EMAIL")]
        )
        self.assertEqual(len(violations), 1)
        self.assertIn("echo", violations[0][2])

    def test_allowlisted_span_leaves_the_rest_of_the_line_scanned(self):
        violations = LINT.find_violations(
            [("config.toml", 'routine = "MA_ROUTINE_URL"  # wise-cache volume')]
        )
        self.assertEqual(len(violations), 1)
        self.assertIn("wise", violations[0][2])

    def test_added_lines_parser(self):
        diff = (
            "+++ b/docker-compose.yml\n"
            "@@ -1,0 +1,2 @@\n"
            "+  echo-mail-relay:\n"
            " context line\n"
            "-removed line\n"
            "+++ b/other.yml\n"
            "+  app:\n"
        )
        added = list(LINT.added_lines_from_diff(diff))
        self.assertEqual(
            added,
            [("docker-compose.yml", "  echo-mail-relay:"), ("other.yml", "  app:")],
        )


if __name__ == "__main__":
    unittest.main()
