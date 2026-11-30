"""Bearer-pattern false positive in the patch scanner: a constant NAME is not a credential value.

Twin of test_secret_scan_bearer.py for patch_secretscan.scan. The 2026-11-27
carve-out in secret_scan.find_secret (AFC#2635) suppressed only a token that
is entirely an ALL-CAPS_SNAKE identifier; the patch scanner's own copy of the
authorization pattern kept refusing that shape, so a patch adding an
Authorization header that names the environment variable it reads from was
refused as a credential. The carve-out suppresses only the identifier shape;
every mixed-class value shape must still refuse, and Basic is unchanged.
"""

import unittest

from git_relay.patch_secretscan import scan

ENV_NAME = "PROBE_" + "IMPORT_TOKEN_X"
DUMMY = "abcdef" + "ghijklmnop"


class PatchBearerConstantNameTests(unittest.TestCase):
    def test_env_var_name_in_header_passes(self):
        self.assertIsNone(scan("Authorization: Bearer " + ENV_NAME))

    def test_env_var_name_at_sentence_end_passes(self):
        self.assertIsNone(scan("authorization: bearer " + ENV_NAME + "."))

    def test_dummy_literal_still_refused(self):
        text = 'h = "Authorization: Bearer ' + DUMMY + '";'
        self.assertEqual(scan(text), "bearer token")

    def test_lowercase_token_still_refused(self):
        self.assertEqual(scan("Authorization: bearer " + DUMMY), "bearer token")

    def test_all_caps_without_underscore_still_refused(self):
        self.assertEqual(scan("Authorization: Bearer " + "ABCDEFGH" + "IJKLMNOP"), "bearer token")

    def test_mixed_case_with_underscore_still_refused(self):
        self.assertEqual(scan("Authorization: Bearer " + "AbC_dEfG" + "hIjKlMnOpQ"), "bearer token")

    def test_base64_value_still_refused(self):
        self.assertEqual(scan("Authorization: Bearer " + "QUJDREVGR0hJSktMTU5PUA=="), "bearer token")

    def test_dotted_chain_still_refused(self):
        self.assertEqual(scan("Authorization: Bearer " + "FOO_BAR_BAZ_QUX" + ".env"), "bearer token")

    def test_basic_value_still_refused(self):
        self.assertEqual(scan("Authorization: Basic " + "QUJDREVGR0hJSktMTU5PUA=="), "bearer token")

    def test_plain_prose_passes(self):
        self.assertIsNone(scan("The client sends a bearer token with each request."))


if __name__ == "__main__":
    unittest.main()
