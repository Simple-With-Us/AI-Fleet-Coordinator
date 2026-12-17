"""Long-poll behaviour and the 25 second ceiling."""

import threading
import time
import unittest

from muster_hub.app import clamp_wait

from . import support
from .support import HubTestCase, b64


class ClampTests(unittest.TestCase):
    def test_clamp_caps_requested_wait(self) -> None:
        self.assertEqual(clamp_wait(999, 25.0), 25.0)
        self.assertEqual(clamp_wait(25, 25.0), 25.0)
        self.assertEqual(clamp_wait(3, 25.0), 3.0)
        self.assertEqual(clamp_wait(0, 25.0), 0.0)
        self.assertEqual(clamp_wait(1.5, 1.0), 1.0)


class LongPollTests(HubTestCase):
    ENV = {"MUSTER_HUB_WAIT_CAP_SECONDS": "1"}

    def setUp(self) -> None:
        super().setUp()
        self.device = self.harness.register_device("poll")

    def _post_envelope_later(self, delay: float) -> threading.Thread:
        def post():
            time.sleep(delay)
            status, _, _ = self.harness.request(
                "POST", f"/v1/envelopes?to={self.device}", body=b64(b"wake").encode()
            )
            assert status == 200

        thread = threading.Thread(target=post, daemon=True)
        thread.start()
        return thread

    def test_wait_returns_empty_at_cap(self) -> None:
        started = time.monotonic()
        status, _, parsed = self.harness.json_request(
            "GET", f"/v1/envelopes/{self.device}?wait=30"
        )
        elapsed = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertEqual(parsed["envelopes"], [])
        self.assertLess(elapsed, 5.0)
        self.assertGreaterEqual(elapsed, 0.9)

    def test_wait_wakes_on_arriving_envelope(self) -> None:
        thread = self._post_envelope_later(0.4)
        started = time.monotonic()
        status, _, parsed = self.harness.json_request(
            "GET", f"/v1/envelopes/{self.device}?wait=30"
        )
        elapsed = time.monotonic() - started
        thread.join(timeout=5)
        self.assertEqual(status, 200)
        self.assertEqual(len(parsed["envelopes"]), 1)
        self.assertEqual(parsed["envelopes"][0]["blob"], b64(b"wake"))
        self.assertLess(elapsed, 3.5)

    def test_jobs_wait_returns_null_at_cap(self) -> None:
        started = time.monotonic()
        status, _, parsed = self.harness.json_request(
            "GET", "/v1/jobs/next?executor-id=nobody&wait=30"
        )
        elapsed = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertIsNone(parsed["job"])
        self.assertLess(elapsed, 5.0)
        self.assertGreaterEqual(elapsed, 0.9)

    def test_jobs_wait_wakes_on_read_request(self) -> None:
        def post():
            time.sleep(0.4)
            status, _, _ = self.harness.json_request(
                "POST",
                "/v1/read-requests",
                {"executor_id": "muster-exec", "blob": b64(b"server read")},
            )
            assert status == 200

        thread = threading.Thread(target=post, daemon=True)
        thread.start()
        started = time.monotonic()
        status, _, parsed = self.harness.json_request(
            "GET", "/v1/jobs/next?executor-id=muster-exec&wait=30"
        )
        elapsed = time.monotonic() - started
        thread.join(timeout=5)
        self.assertEqual(status, 200)
        self.assertIsNotNone(parsed["job"])
        self.assertEqual(parsed["job"]["class"], "read request")
        self.assertLess(elapsed, 3.5)


if __name__ == "__main__":
    unittest.main()
