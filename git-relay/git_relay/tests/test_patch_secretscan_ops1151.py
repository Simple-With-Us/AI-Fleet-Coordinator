"""OPS-1151: file-aware scans skip synthetic placeholder values and indexed source expressions.

Raw-message scan() stays conservative.  Real token shapes, loaded credentials and
private keys are never waived.  Literals are built at runtime so gitleaks stays green.
"""

import unittest

from git_relay.patch_secretscan import scan, scan_file

REPO = "Simple-With-Us/BotFleet"
SWIFT = "ios/Sources/CompanionCore/Runner.swift"
SK = "sk" + "-"
REAL_BODY = "Xq7Lm2Vb9Rt4Yh6Nc3Wd8Kp"  # mixed random, no placeholder marker


class PlaceholderTests(unittest.TestCase):
    def test_openai_shaped_test_value_passes_in_file_scan(self):
        text = 'environment: ["OPENAI_API_KEY": "' + SK + "test" + "token" + "0" * 12 + '"]\n'
        self.assertIsNone(scan_file(REPO, SWIFT, text))

    def test_same_value_refused_in_raw_scan(self):
        text = SK + "test" + "token" + "0" * 12
        self.assertEqual(scan(text), "Anthropic or OpenAI key")

    def test_real_shaped_key_still_refused_in_file_scan(self):
        text = 'let k = "' + SK + REAL_BODY + '"\n'
        self.assertEqual(scan_file(REPO, SWIFT, text), "Anthropic or OpenAI key")

    def test_bearer_alphabet_dummy_passes_in_file_scan(self):
        text = 'let raw = "Authorization: Bearer ' + "abcdefgh" + 'ijklmnop and more"\n'
        self.assertIsNone(scan_file(REPO, SWIFT, text))

    def test_bearer_real_shape_still_refused(self):
        text = 'let raw = "Authorization: Bearer ' + REAL_BODY + '"\n'
        self.assertEqual(scan_file(REPO, SWIFT, text), "bearer token")

    def test_assigned_dummy_passes_and_real_refused(self):
        dummy = "API_" + 'TOKEN = "dummy-value-' + "1" * 8 + '"\n'
        real = "API_" + 'TOKEN = "' + REAL_BODY + '"\n'
        self.assertIsNone(scan_file(REPO, "tests/a.py", dummy))
        self.assertEqual(scan_file(REPO, "tests/a.py", real), "assigned credential")

    def test_other_service_shapes_never_waived(self):
        github = "gh" + "p_" + "test" + "A" * 36
        self.assertEqual(scan_file(REPO, SWIFT, 'x = "' + github + '"\n'), "GitHub token")
        aws = "AK" + "IA" + "TEST" + "ABCD" * 3
        self.assertEqual(scan_file(REPO, SWIFT, 'x = "' + aws + '"\n'), "AWS access key")

    def test_loaded_credential_never_waived(self):
        loaded = SK + "test" + "token" + "0" * 12
        self.assertEqual(scan_file(REPO, SWIFT, "v = " + loaded, [loaded]), "a loaded credential")


class IndexedSourceTests(unittest.TestCase):
    def test_swift_guard_let_indexed_value_passes(self):
        text = (
            "guard let s = a[b], let tok"
            + "en = activeSessionTokens[threadId],\n    s.ok else { return }\n"
        )
        self.assertIsNone(scan_file(REPO, SWIFT, text))

    def test_call_result_passes(self):
        self.assertIsNone(scan_file(REPO, SWIFT, "let tok" + "en = makeSessionToken(thread)\n"))

    def test_quoted_literal_still_refused(self):
        text = "let tok" + "en = '" + REAL_BODY + "'\n"
        self.assertEqual(scan_file(REPO, SWIFT, text), "assigned secret")

    def test_bare_run_still_refused(self):
        self.assertEqual(
            scan_file(REPO, SWIFT, "let tok" + "en = " + REAL_BODY + "\n"), "assigned secret"
        )

    def test_raw_scan_unchanged(self):
        self.assertEqual(scan("let tok" + "en = activeSessionTokens[threadId]"), "assigned secret")


class ExplainAndOverrideTests(unittest.TestCase):
    def setUp(self):
        import hashlib
        import json
        import os
        import tempfile

        from git_relay import patch_secretscan as ps

        self.ps, self.os, self.json, self.hashlib = ps, os, json, hashlib
        self.dir = tempfile.mkdtemp()
        self.file = self.dir + "/o.json"
        self.addCleanup(lambda: os.environ.pop("SCAN_OVERRIDES_FILE", None))

    def test_explanation_names_file_line_rule_why_how_never_value(self):
        text = "a = 1\n" + 'let k = "' + SK + REAL_BODY + '"\n'
        msg = self.ps.explain_file(REPO, SWIFT, text)
        self.assertIn(SWIFT + ":2", msg)
        self.assertIn("[Anthropic or OpenAI key]", msg)
        self.assertIn("override", msg)
        self.assertNotIn(REAL_BODY, msg)

    def test_explain_none_when_clean(self):
        self.assertIsNone(self.ps.explain_file(REPO, SWIFT, "let x = 1\n"))

    def _grant(self, text, expires="2999-01-01", **extra):
        row = {
            "repo": REPO,
            "path": SWIFT,
            "sha256": self.hashlib.sha256(text.encode()).hexdigest(),
            "expires": expires,
            "granted_by": "jay",
            "reason": "wrong block",
        }
        row.update(extra)
        open(self.file, "w").write(self.json.dumps([row]))
        self.os.environ["SCAN_OVERRIDES_FILE"] = self.file

    def test_exact_override_waives_and_logs(self):
        import contextlib
        import io

        text = 'let k = "' + SK + REAL_BODY + '"\n'
        self._grant(text)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNone(self.ps.scan_file(REPO, SWIFT, text))
        self.assertIn("scan override used", err.getvalue())
        self.assertNotIn(REAL_BODY, err.getvalue())

    def test_override_is_exact_expiring_and_never_covers_loaded_or_private_keys(self):
        text = 'let k = "' + SK + REAL_BODY + '"\n'
        self._grant(text)
        self.assertEqual(
            self.ps.scan_file(REPO, SWIFT, text + "# drift\n"), "Anthropic or OpenAI key"
        )
        self.assertEqual(self.ps.scan_file(REPO, "other.swift", text), "Anthropic or OpenAI key")
        self.assertEqual(
            self.ps.scan_file(REPO, SWIFT, text, [SK + REAL_BODY]), "a loaded credential"
        )
        self._grant(text, expires="2000-01-01")
        self.assertEqual(self.ps.scan_file(REPO, SWIFT, text), "Anthropic or OpenAI key")
        pem = (
            "-----BEGIN "
            + "RSA PRIVATE KEY-----\nMIIBOgIBAAJBAKj34GkxFhD90vcNLYLInFEX6Ppy1tPf9Cnzj4p4WGeKLs1Pt8Qu\n"
        )
        self._grant(pem)
        self.assertEqual(self.ps.scan_file(REPO, SWIFT, pem), "private key block")

    def test_missing_or_malformed_file_means_no_override(self):
        text = 'let k = "' + SK + REAL_BODY + '"\n'
        self.os.environ["SCAN_OVERRIDES_FILE"] = self.dir + "/missing.json"
        self.assertEqual(self.ps.scan_file(REPO, SWIFT, text), "Anthropic or OpenAI key")
        open(self.file, "w").write("{not json")
        self.os.environ["SCAN_OVERRIDES_FILE"] = self.file
        self.assertEqual(self.ps.scan_file(REPO, SWIFT, text), "Anthropic or OpenAI key")


if __name__ == "__main__":
    unittest.main()
