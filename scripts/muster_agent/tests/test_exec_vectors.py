"""Cross-language exec request/answer HPKE vector tests for `muster_exec.py`.

Uses the spec's deterministic P-256 test keys (`_vectors.test_private_key`) so the exact
sealed `muster-exec-request/1` and `muster-exec-answer/1` bytes can be verified byte-for-byte
against Swift `MusterRemote/ExecEnvelope.swift`.
"""

from __future__ import annotations

import hashlib
import unittest

from .. import muster_exec, muster_pub
from ._vectors import test_private_key


def _device_id_for(label: str) -> str:
    key = test_private_key(label).public_key()
    return "d-" + muster_pub.key_fingerprint(key)[:24]


class ExecVectorTests(unittest.TestCase):
    def test_deterministic_request_and_answer_roundtrip_and_tamper_rejection(self) -> None:
        exec_priv = test_private_key("server executor agreement")
        dev_a_read = test_private_key("device A reading")
        eph_req = test_private_key("exec vector request ephemeral 1")
        eph_ans = test_private_key("exec vector answer ephemeral 1")
        dev_a_id = _device_id_for("device A approval")

        stdin_doc = {
            "job": {
                "deviceId": dev_a_id,
                "jobId": "job001",
                "jobNonce": "a" * 32,
            },
            "protocol": "muster-helper/1",
        }
        sealed_req = muster_exec.seal_exec_request(
            device_id=dev_a_id,
            executor_agreement_public_key=exec_priv.public_key(),
            command="server status fixture-service --plan",
            stdin_doc=stdin_doc,
            ephemeral_key=eph_req,
        )
        opened = muster_exec.open_exec_request(
            sealed_req,
            expected_device_id=dev_a_id,
            executor_agreement_private_key=exec_priv,
        )
        self.assertEqual(opened, ("server status fixture-service --plan", stdin_doc))

        # Wrong expected_device_id must fail AAD + outer match.
        self.assertIsNone(
            muster_exec.open_exec_request(
                sealed_req,
                expected_device_id="d-" + "0" * 24,
                executor_agreement_private_key=exec_priv,
            )
        )

        # Deterministic answer envelope.
        answer_bytes = muster_pub.canonical_encode(
            {"contract": "fixture-answer/1", "ok": True}
        )
        sealed_ans = muster_exec.seal_exec_answer(
            device_id=dev_a_id,
            device_reading_public_key=dev_a_read.public_key(),
            answer_bytes=answer_bytes,
            ephemeral_key=eph_ans,
        )
        opened_ans = muster_exec.open_exec_answer(
            sealed_ans,
            device_id=dev_a_id,
            device_reading_private_key=dev_a_read,
        )
        self.assertEqual(opened_ans, answer_bytes)

        # Verify exact deterministic digests match Swift `ExecEnvelopeTests.swift` byte-for-byte.
        self.assertEqual(
            hashlib.sha256(sealed_req).hexdigest(),
            "af89c7e1a9197ef84f918615ff61da85f5ce6e67245187e2026a39d6f51dbeb1",
        )
        self.assertEqual(
            hashlib.sha256(sealed_ans).hexdigest(),
            "b6f219afb93446b72141277e34326e2006e5e504d08f6bdab10499e02e2d9df9",
        )


if __name__ == "__main__":
    unittest.main()
