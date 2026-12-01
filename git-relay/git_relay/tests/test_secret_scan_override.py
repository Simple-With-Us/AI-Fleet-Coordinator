"""OPS-1151: the relay's own outbound-text scanner honors the inline scan:allow(reason) override."""

import contextlib
import io
import unittest
from hashlib import sha256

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


if __name__ == "__main__":
    unittest.main()
