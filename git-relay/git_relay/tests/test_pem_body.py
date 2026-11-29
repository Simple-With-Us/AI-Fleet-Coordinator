import unittest

from git_relay.patch_secretscan import scan
from git_relay.secret_scan import find_secret


class PemBodyTests(unittest.TestCase):
    def test_body_required_and_partial_body_still_refused(self):
        for kind in ("", "RSA ", "EC ", "OPENSSH ", "ENCRYPTED "):
            header = "-----BEGIN " + kind + "PRIVATE KEY-----"
            for scanner in (find_secret, scan):
                with self.subTest(kind=kind, scanner=scanner.__name__):
                    self.assertIsNone(scanner(header))
                    self.assertIsNone(scanner(header + "\n"))
                    self.assertIsNone(scanner(header + "\n-----END " + kind + "PRIVATE KEY-----"))
                    self.assertIsNone(
                        scanner(header + "\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-256-CBC,0000\n")
                    )
                    self.assertIsNotNone(scanner(header + "\nA"))
                    self.assertIsNotNone(scanner(header + r"\nQUJD"))
                    self.assertIsNotNone(scanner(header + "' + 'QUJD"))
                    self.assertIsNotNone(
                        scanner(
                            header + "\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-256-CBC,0000\nQUJD"
                        )
                    )

    def test_other_gates_unchanged(self):
        self.assertIsNotNone(find_secret("Bearer " + "aB3dE5fG7hI9jK1m"))
        self.assertIsNotNone(scan("Authorization: Bearer " + "aB3dE5fG7hI9jK1m"))
