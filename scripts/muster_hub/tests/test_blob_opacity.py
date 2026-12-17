"""Blob opacity: storing then fetching returns byte-identical blobs."""

import os

from . import support
from .support import HubTestCase, b64


class BlobOpacityTests(HubTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.primary = self.harness.register_device("opacity")
        self.secondary = self.harness.register_device("opacity2")

    def test_envelope_roundtrip_byte_identical(self) -> None:
        payload = (
            bytes(range(256))
            + os.urandom(64 * 1024)
            + b"\x00\xff\xfe\"\\}{[] ,: /home/jay ~"
        )
        status, _, parsed = self.harness.request(
            "POST", f"/v1/envelopes?to={self.primary}", body=b64(payload).encode()
        )
        self.assertEqual(status, 200)
        status, _, parsed = self.harness.json_request("GET", f"/v1/envelopes/{self.primary}")
        self.assertEqual(status, 200)
        self.assertEqual(len(parsed["envelopes"]), 1)
        self.assertEqual(parsed["envelopes"][0]["blob"], b64(payload))
        self.assertEqual(parsed["envelopes"][0]["blob"], b64(payload))

    def test_two_envelopes_no_crosstalk(self) -> None:
        first = os.urandom(1024)
        second = os.urandom(2048)
        self.harness.request(
            "POST", f"/v1/envelopes?to={self.primary}", body=b64(first).encode()
        )
        self.harness.request(
            "POST", f"/v1/envelopes?to={self.secondary}", body=b64(second).encode()
        )
        _, _, got_primary = self.harness.json_request("GET", f"/v1/envelopes/{self.primary}")
        _, _, got_secondary = self.harness.json_request("GET", f"/v1/envelopes/{self.secondary}")
        self.assertEqual(got_primary["envelopes"][0]["blob"], b64(first))
        self.assertEqual(got_secondary["envelopes"][0]["blob"], b64(second))

    def test_trust_chain_roundtrip_byte_identical(self) -> None:
        payload = os.urandom(100 * 1024)
        status, _, _ = self.harness.request(
            "POST", "/v1/trust-chains", body=b64(payload).encode()
        )
        self.assertEqual(status, 200)
        status, _, parsed = self.harness.json_request("GET", "/v1/trust-chains/latest")
        self.assertEqual(status, 200)
        self.assertEqual(parsed["blob"], b64(payload))

    def test_read_request_and_job_blobs_roundtrip(self) -> None:
        read_blob = os.urandom(32 * 1024)
        status, _, _ = self.harness.json_request(
            "POST",
            "/v1/read-requests",
            {"executor_id": "mac-publisher", "blob": b64(read_blob)},
        )
        self.assertEqual(status, 200)
        _, _, parsed = self.harness.json_request(
            "GET", "/v1/jobs/next?executor-id=mac-publisher"
        )
        self.assertEqual(parsed["job"]["blob"], b64(read_blob))

        job_blob = os.urandom(16 * 1024)
        status, _, _ = self.harness.json_request(
            "POST",
            "/v1/jobs",
            {"executor_id": "muster-exec", "class": "change job", "blob": b64(job_blob)},
        )
        self.assertEqual(status, 200)
        _, _, parsed = self.harness.json_request("GET", "/v1/jobs/next?executor-id=muster-exec")
        self.assertEqual(parsed["job"]["blob"], b64(job_blob))

    def test_non_utf8_payloads_survive(self) -> None:
        payload = bytes([0xFF, 0xFE, 0x00, 0x80, 0xC0, 0x10]) * 100
        self.harness.request(
            "POST", f"/v1/envelopes?to={self.primary}", body=b64(payload).encode()
        )
        _, _, parsed = self.harness.json_request("GET", f"/v1/envelopes/{self.primary}")
        self.assertEqual(parsed["envelopes"][0]["blob"], b64(payload))


if __name__ == "__main__":
    unittest.main()
