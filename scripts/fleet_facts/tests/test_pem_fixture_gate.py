import unittest
from fleet_facts import check_fixtures as C

class PemFixtureGate(unittest.TestCase):
    def test_marker_line_cannot_escape_full_body_scanner(self):
        # Reuse the source scanner grammar as input rather than store key material.
        scan=C._scanner()
        module=__import__('sys').modules[scan.__module__]
        marker=module._PRIVATE_KEY_BODY.pattern.split('(?:',1)[0].replace('[A-Z ]*','RSA ')
        self.assertIsNone(scan(marker))
        self.assertIn((1,'secret-shaped text'),C.check_text(marker,(),scan))
        self.assertIn((2,'secret-shaped text'),C.check_text('ordinary text\n'+marker+'\nA',(),scan))
        self.assertEqual(C.check_text('ordinary fixture text',(),scan),[])
