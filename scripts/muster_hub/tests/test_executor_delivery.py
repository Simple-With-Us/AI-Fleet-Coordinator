"""An overlapping transport lease must never issue an overlapping execution."""

import base64
import secrets
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from muster_agent.muster_delivery import (
    DeliveryLedger,
    ExecutionOutcome,
    ExecutionResult,
    ReceiptState,
    VerifiedBinding,
)

from muster_hub.app import RESULT_TOKEN_HEADER

from .support import HubTestCase, b64


class ExecutorDeliveryTests(HubTestCase):
    def test_new_lease_while_original_worker_is_live_recovers_exact_result(self):
        device = self.harness.register_device()
        root = "/v1/recoverable-jobs"
        executor = {"executor_id": "test-executor"}
        request_id = "1" * 32
        result_headers = {RESULT_TOKEN_HEADER: secrets.token_hex(32)}
        body = {
            "device_id": device,
            "request_id": request_id,
            **executor,
            "class": "change job",
            "blob": b64(b"sealed request"),
        }
        self.assertEqual(self.harness.json_request("POST", root, body, result_headers)[0], 200)

        def claim():
            status, _, reply = self.harness.json_request("POST", root + "/claim", executor)
            self.assertEqual(status, 200)
            return reply["job"]

        def ack(job, result):
            payload = {
                **executor,
                "device_id": device,
                "claim_token": job["claim_token"],
                "result_blob": b64(result),
            }
            return self.harness.json_request("POST", f"{root}/{request_id}/ack", payload)[0]

        first = claim()
        # A synthetic binding stands in for verification by the executor on both deliveries.
        binding = VerifiedBinding("a" * 64, "b" * 32, "c" * 32, "d" * 64, 1060)
        entered, finish = Event(), Event()
        result = b"signed and sealed test result"

        def effect():
            entered.set()
            if not finish.wait(10):
                raise RuntimeError("test timed out")
            return ExecutionResult(ExecutionOutcome.OK, result)

        with tempfile.TemporaryDirectory() as path, ThreadPoolExecutor(max_workers=1) as pool:
            Path(path).chmod(0o700)
            ledger = DeliveryLedger(path, clock=lambda: 1000)
            ledger.initialize()

            def run(job, callback):
                self.assertEqual(job["request_id"], request_id)
                self.assertEqual(job["device_id"], device)
                self.assertEqual(job["blob"], body["blob"])
                return DeliveryLedger(path, clock=lambda: 1000).execute_once(
                    binding,
                    base64.b64decode(job["blob"], validate=True),
                    lambda _: nullcontext(True),
                    callback,
                )

            original = pool.submit(run, first, effect)
            duplicate = Mock(return_value=b"duplicate")
            try:
                self.assertTrue(entered.wait(5))
                with patch("muster_hub.app._now_ms", return_value=first["lease_expires_at_ms"]):
                    replacement = claim()
                self.assertNotEqual(first["claim_token"], replacement["claim_token"])
                self.assertEqual(run(replacement, duplicate).state, ReceiptState.BUSY)
            finally:
                finish.set()
            done = original.result(timeout=5)
            self.assertEqual(done.state, ReceiptState.AVAILABLE)
            self.assertEqual(ack(first, done.sealed_result), 409)
            recovered = run(replacement, duplicate)
            duplicate.assert_not_called()
            self.assertEqual(recovered.sealed_result, result)
            self.assertEqual(ack(replacement, recovered.sealed_result), 200)
            reply = self.harness.json_request(
                "GET",
                f"{root}/{request_id}/result?device-id={device}",
                headers=result_headers,
            )
            self.assertEqual(reply[2]["result_blob"], b64(result))
            self.assertIsNone(claim())
