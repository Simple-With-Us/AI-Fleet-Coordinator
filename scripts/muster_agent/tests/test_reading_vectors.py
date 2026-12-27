"""Cross-language reading envelope and heartbeat tests for `muster_pub.py`.

Verifies deterministic key derivation, complete-envelope signing (every recipient's
ciphertext bound by the publisher signature), HPKE sealing/opening, microsecond
timestamp preservation, and signed heartbeat verification using the spec's test keys.
"""

from __future__ import annotations

import json
import unittest

import muster_pub

from ._vectors import test_private_key, test_public_b64url


def _device_id_for(label: str) -> str:
    key = test_private_key(label).public_key()
    return "d-" + muster_pub.key_fingerprint(key)[:24]


class ReadingVectorTests(unittest.TestCase):
    def test_multi_recipient_server_status_roundtrip_and_tamper_rejection(self) -> None:
        pub_key = test_private_key("server publisher")
        dev_a_read = test_private_key("device A reading")
        dev_b_read = test_private_key("device B reading")
        ephemeral = test_private_key("reading vector ephemeral 1")

        dev_a_id = _device_id_for("device A approval")
        dev_b_id = _device_id_for("device B approval")

        collected_at = "2026-12-18T12:34:56.654321Z"
        published_at = "2026-12-18T12:34:57Z"
        payload = {
            "schemaVersion": 1,
            "tool": "fleet-server-status",
            "generatedAt": collected_at,
            "services": [
                {
                    "unit": "fleet-status.timer",
                    "scope": "user",
                    "activeState": "active",
                    "subState": "waiting",
                }
            ],
        }
        plaintext = muster_pub.canonical_encode(payload)

        envelope = muster_pub.seal_reading(
            [
                (dev_a_id, dev_a_read.public_key()),
                (dev_b_id, dev_b_read.public_key()),
            ],
            plaintext,
            pub_key,
            source="server-status",
            schema=1,
            collected_at=collected_at,
            published_at=published_at,
            trust_version=1,
            host="server",
            ephemeral_key=ephemeral,
        )

        self.assertTrue(muster_pub.envelope_verify(envelope, pub_key.public_key()))
        opened_a = muster_pub.open_reading(
            envelope, dev_a_id, dev_a_read, publisher_key=pub_key.public_key()
        )
        opened_b = muster_pub.open_reading(
            envelope, dev_b_id, dev_b_read, publisher_key=pub_key.public_key()
        )
        self.assertEqual(opened_a, plaintext)
        self.assertEqual(opened_b, plaintext)

        # Tampering with recipient B's ciphertext must invalidate the signature for A too.
        tampered = json.loads(json.dumps(envelope))
        raw_ct = tampered["ciphertext"][1]["ct"]
        tampered["ciphertext"][1]["ct"] = ("A" if raw_ct[0] != "A" else "B") + raw_ct[1:]
        self.assertFalse(muster_pub.envelope_verify(tampered, pub_key.public_key()))
        self.assertIsNone(
            muster_pub.open_reading(
                tampered, dev_a_id, dev_a_read, publisher_key=pub_key.public_key()
            )
        )

    def test_signed_heartbeat_verifies_with_pinned_publisher_key(self) -> None:
        pub_key = test_private_key("server publisher")
        other_key = test_private_key("rogue helper (not enrolled)")
        body = muster_pub.heartbeat_body(
            held_version=2,
            held_hash="a" * 64,
            closed=False,
            signed_by_current_key=True,
            at="2026-12-18T12:35:00Z",
        )
        signed = muster_pub.sign_heartbeat(body, pub_key)
        self.assertEqual(signed["protocol"], "muster-pub/1")
        self.assertEqual(signed["kind"], "ack")
        self.assertEqual(signed["keyId"], muster_pub.key_id(pub_key.public_key()))
        self.assertTrue(muster_pub.heartbeat_verify(signed, pub_key.public_key()))
        self.assertFalse(muster_pub.heartbeat_verify(signed, other_key.public_key()))

    def test_public_key_derivation_matches_spec_labels(self) -> None:
        self.assertEqual(len(test_public_b64url("server publisher")), 122)
        self.assertEqual(len(_device_id_for("device A approval")), 26)
        self.assertTrue(_device_id_for("device A approval").startswith("d-"))


if __name__ == "__main__":
    unittest.main()
