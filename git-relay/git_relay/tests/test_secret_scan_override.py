"""OPS-1151: the relay's own outbound-text scanner honors the inline scan:allow(reason) override."""

import contextlib
import io
import os
import stat
import tempfile
import unittest
from hashlib import sha256
from unittest import mock

from git_relay import secret_scan

_KEY = "ghp_" + sha256(b"ops-1151-relay-override").hexdigest()[:36]


class RelayOverrideTests(unittest.TestCase):
    def test_a_credential_shape_is_refused_without_the_marker(self):
        self.assertEqual(secret_scan.find_secret("token: " + _KEY), "github_token")
        self.assertEqual(secret_scan.first_secret_start("x " + _KEY), 2)

    def test_the_marker_waives_it_and_is_logged(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNone(
                secret_scan.find_secret("token: " + _KEY + "  scan:allow(fixture value)")
            )
            self.assertIsNone(secret_scan.first_secret_start("scan:allow(example)\n" + _KEY))
        self.assertIn("scan override used: github_token", err.getvalue())
        self.assertNotIn(_KEY, err.getvalue())

    def test_a_marker_two_lines_away_does_not_waive(self):
        text = "scan:allow(far away)\nunrelated line\n" + _KEY
        self.assertEqual(secret_scan.find_secret(text), "github_token")

    def test_a_second_unmarked_match_still_refuses(self):
        text = _KEY + "  scan:allow(this one)\n\n\n" + _KEY[:-1] + "Z"
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(secret_scan.find_secret(text), "github_token")

    def test_many_waived_matches_run_the_notify_hook_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = os.path.join(tmp, "runs")
            hook = os.path.join(tmp, "hook.sh")
            with open(hook, "w") as fh:
                fh.write("#!/bin/sh\ncat >/dev/null\necho run >> " + log + "\n")
            os.chmod(hook, os.stat(hook).st_mode | stat.S_IXUSR)
            text = "".join(_KEY[:-1] + str(i) + "  scan:allow(fixture)\n" for i in range(5))
            with mock.patch.dict(os.environ, {"SCAN_OVERRIDE_NOTIFY_CMD": hook}):
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertIsNone(secret_scan.find_secret(text))
                    self.assertIsNone(secret_scan.first_secret_start(text))
            with open(log) as fh:
                self.assertEqual(fh.read().count("run"), 2)  # one per call, not per match

    def test_text_with_a_lone_surrogate_still_returns_when_a_waiver_is_used(self):
        text = "\ud800 " + _KEY + "  scan:allow(fixture)"
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(secret_scan.find_secret(text))
            self.assertIsNone(secret_scan.first_secret_start(text))


if __name__ == "__main__":
    unittest.main()
