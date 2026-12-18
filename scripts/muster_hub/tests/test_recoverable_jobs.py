"""Recoverable delivery through the opt-in HTTP routes and durable database."""

import http.client
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from muster_hub.app import HubHandler
from muster_hub.db import Database

from .support import HubTestCase, b64, device_id


class RecoverableJobTests(HubTestCase):
    ROOT = "/v1/recoverable-jobs"
    REQUEST = "1" * 32
    EXECUTOR = "test-executor"
    REQUEST_BLOB = b"\x00\xffopaque request"
    RESULT_BLOB = b"\x00\xfeopaque signed and sealed result fixture"

    def setUp(self) -> None:
        super().setUp()
        self.device = self.harness.register_device()

    def enqueue(self, **overrides):
        payload = {
            "class": "change job", "executor_id": self.EXECUTOR, "device_id": self.device,
            "request_id": self.REQUEST, "blob": b64(self.REQUEST_BLOB),
        }
        payload.update(overrides)
        return self.harness.json_request("POST", self.ROOT, payload)

    def claim(self, executor=None):
        status, _, body = self.harness.json_request(
            "POST", f"{self.ROOT}/claim", {"executor_id": executor or self.EXECUTOR},
        )
        self.assertEqual(status, 200)
        return body["job"]

    def acknowledge(self, token: str, **overrides):
        payload = {
            "device_id": self.device, "executor_id": self.EXECUTOR, "claim_token": token,
            "result_blob": b64(self.RESULT_BLOB),
        }
        payload.update(overrides)
        return self.harness.json_request("POST", f"{self.ROOT}/{self.REQUEST}/ack", payload)

    def refuse(self, token: str, **overrides):
        payload = {"device_id": self.device, "executor_id": self.EXECUTOR, "claim_token": token}
        payload.update(overrides)
        return self.harness.json_request("POST", f"{self.ROOT}/{self.REQUEST}/refuse", payload)

    def fetch(self, device=None):
        return self.harness.json_request(
            "GET", f"{self.ROOT}/{self.REQUEST}/result?device-id={device or self.device}",
        )

    def test_retry_uses_the_original_request_and_only_recovers_exact_bytes(self) -> None:
        original = self.enqueue()
        self.assertEqual(original[0], 200)
        self.assertEqual(self.enqueue()[2], original[2])
        self.assertEqual(self.enqueue(blob=b64(b"different"))[2], {"error": "request_conflict"})
        self.assertEqual(self.enqueue(executor_id="different")[0], 409)
        self.assertEqual(self.enqueue(**{"class": "read job"})[0], 409)
        self.assertEqual(self.fetch()[2]["delivery"], "pending")
        self.assertEqual(self.fetch(device_id("unknown"))[0], 404)
        other = self.harness.register_device("other")
        status, headers, missing = self.fetch(other)
        self.assertEqual(status, 404)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(missing, {"error": "unknown_request"})
        self.assertIsNone(self.claim("wrong-executor"))

        claim = self.claim()
        self.assertEqual(claim["blob"], b64(self.REQUEST_BLOB))
        self.assertEqual(claim["request_id"], self.REQUEST)
        token = claim["claim_token"]
        self.assertEqual(self.acknowledge(token, executor_id="wrong-executor")[0], 404)
        self.assertEqual(self.acknowledge(token)[0], 200)
        self.assertEqual(self.acknowledge(token)[0], 200)
        self.assertEqual(self.acknowledge(token, result_blob=b64(b"different"))[2], {"error": "result_conflict"})
        status, headers, result = self.fetch()
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(result["delivery"], "available")
        self.assertEqual(result["result_blob"], b64(self.RESULT_BLOB))
        self.assertEqual(result["request_id"], self.REQUEST)
        self.assertEqual(self.enqueue()[0], 200)
        self.assertIsNone(self.claim())
        audit = self.harness.db.audit_rows()
        self.assertEqual([row["state"] for row in audit], ["queued", "claimed", "stored"])
        self.assertTrue(all(row["request_or_job_id"] == self.REQUEST for row in audit))
        self.assertNotIn("opaque", str(audit))

    def test_lost_claim_response_can_be_reclaimed_without_changing_request(self) -> None:
        self.assertEqual(self.enqueue()[0], 200)
        send_json = HubHandler._send_json
        lost = {}

        def drop_claim_response(handler, status, payload, extra_headers=None):
            if handler.path.endswith("/claim") and payload.get("job"):
                lost.update(payload["job"])
                handler.close_connection = True
                return
            send_json(handler, status, payload, extra_headers)

        with patch("muster_hub.app._now_ms", return_value=1000):
            with patch.object(HubHandler, "_send_json", drop_claim_response):
                with self.assertRaises(http.client.RemoteDisconnected):
                    self.claim()
            self.assertIsNone(self.claim())

        # Open the same file with a second connection to verify the lease is durable.
        expiry = lost["lease_expires_at_ms"]
        reopened = Database(self.harness.config.db_path)
        try:
            self.assertIsNone(reopened.claim_recoverable(self.EXECUTOR, "now", expiry - 1, 30_000))
        finally:
            reopened.close()

        with patch("muster_hub.app._now_ms", return_value=expiry):
            replacement = self.claim()
        self.assertEqual(replacement["blob"], lost["blob"])
        self.assertEqual(replacement["request_id"], lost["request_id"])
        self.assertNotEqual(replacement["claim_token"], lost["claim_token"])
        self.assertEqual(self.acknowledge(lost["claim_token"])[2], {"error": "claim_conflict"})
        self.assertEqual(self.acknowledge(replacement["claim_token"])[0], 200)
        self.assertEqual([row["state"] for row in self.harness.db.audit_rows()], ["queued", "claimed", "stored"])
        reopened = Database(self.harness.config.db_path)
        try:
            self.assertEqual(reopened.recoverable_result(self.device, self.REQUEST)["result_blob"], self.RESULT_BLOB)
            self.assertIsNone(reopened.claim_recoverable(self.EXECUTOR, "later", expiry * 10, 30_000))
        finally:
            reopened.close()

    def test_concurrent_claims_lease_to_one_caller_and_never_lease_legacy(self) -> None:
        legacy = {
            "class": "change job", "executor_id": self.EXECUTOR,
            "device_id": self.device, "blob": b64(b"legacy"),
        }
        self.assertEqual(self.harness.json_request("POST", "/v1/jobs", legacy)[0], 200)
        self.assertEqual(self.enqueue()[0], 200)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.claim(), range(8)))
        self.assertEqual(sum(job is not None for job in results), 1)
        _, _, legacy_claim = self.harness.json_request("GET", f"/v1/jobs/next?executor-id={self.EXECUTOR}")
        self.assertEqual(legacy_claim["job"]["blob"], b64(b"legacy"))
        self.assertNotIn("claim_token", legacy_claim["job"])
        with patch("muster_hub.app._now_ms", return_value=10**14):
            self.assertEqual(self.claim()["request_id"], self.REQUEST)
        _, _, legacy_reclaim = self.harness.json_request("GET", f"/v1/jobs/next?executor-id={self.EXECUTOR}")
        self.assertEqual(legacy_reclaim, {"job": None})

    def test_expired_claim_acknowledgment_and_replacement_are_serialized(self) -> None:
        self.assertEqual(self.enqueue()[0], 200)
        first = self.claim()
        with patch("muster_hub.app._now_ms", return_value=first["lease_expires_at_ms"]):
            with ThreadPoolExecutor(max_workers=2) as pool:
                replacement = pool.submit(self.claim)
                acknowledgment = pool.submit(self.acknowledge, first["claim_token"])
                later = replacement.result()
                status, _, reply = acknowledgment.result()
        if later is None:
            self.assertEqual(status, 200)
        else:
            self.assertEqual((status, reply), (409, {"error": "claim_conflict"}))
            self.assertEqual(self.acknowledge(later["claim_token"])[0], 200)
        self.assertEqual(self.fetch()[2]["result_blob"], b64(self.RESULT_BLOB))
        self.assertIsNone(self.claim())

    @patch("muster_hub.db.MAX_PENDING_JOBS_PER_DEVICE", 1)
    def test_unreadable_request_releases_capacity_without_faking_an_outcome(self) -> None:
        self.assertEqual(self.enqueue()[0], 200)
        old = self.claim()
        with patch("muster_hub.app._now_ms", return_value=old["lease_expires_at_ms"]):
            token = self.claim()["claim_token"]
        self.assertEqual(self.refuse(old["claim_token"])[2], {"error": "claim_conflict"})
        self.assertEqual(self.refuse(token, executor_id="other")[0], 404)
        self.assertEqual(self.refuse(token, result_blob=b64(self.RESULT_BLOB))[0], 400)
        self.assertEqual(self.enqueue(request_id="2" * 32)[0], 429)
        self.assertEqual(self.refuse(token)[0], 200)
        self.assertEqual(self.refuse(token)[0], 200)
        self.assertEqual(self.acknowledge(token)[2], {"error": "claim_conflict"})
        self.assertEqual(self.enqueue()[0], 200)
        self.assertEqual(self.enqueue(blob=b64(b"changed"))[0], 409)
        self.assertEqual(self.fetch()[2], {
            "device_id": self.device, "request_id": self.REQUEST, "delivery": "cancelled",
        })
        with patch("muster_hub.app._now_ms", return_value=10**14):
            self.assertIsNone(self.claim())
        self.assertEqual(self.enqueue(request_id="2" * 32)[0], 200)

    def test_audit_failure_rolls_back_each_transport_transition(self) -> None:
        db = self.harness.db
        args = (self.device, self.REQUEST, self.EXECUTOR)
        with patch.object(db, "record_audit", side_effect=RuntimeError("test storage unavailable")):
            with self.assertRaises(RuntimeError):
                db.enqueue_recoverable("change job", self.EXECUTOR, self.device, self.REQUEST, self.REQUEST_BLOB, "now")
        self.assertEqual(self.fetch()[0], 404)
        self.assertEqual(self.enqueue()[0], 200)
        with patch.object(db, "record_audit", side_effect=RuntimeError("test storage unavailable")):
            with self.assertRaises(RuntimeError):
                db.claim_recoverable(self.EXECUTOR, "now", 10**14, 30_000)
        token = self.claim()["claim_token"]
        with patch.object(db, "record_audit", side_effect=RuntimeError("test storage unavailable")):
            with self.assertRaises(RuntimeError):
                db.acknowledge_recoverable(*args, token, self.RESULT_BLOB, "now")
            with self.assertRaises(RuntimeError):
                db.refuse_recoverable(*args, token)
        self.assertEqual(self.fetch()[2]["delivery"], "pending")
        self.assertEqual(self.refuse(token)[0], 200)
        self.assertEqual(self.refuse(token)[0], 200)
        self.assertEqual([row["state"] for row in db.audit_rows()], ["queued", "claimed", "refused"])

    def test_refusal_cannot_overwrite_a_result_or_act_after_revocation(self) -> None:
        self.assertEqual(self.enqueue()[0], 200)
        token = self.claim()["claim_token"]
        self.assertEqual(self.acknowledge(token)[0], 200)
        self.assertEqual(self.refuse(token)[2], {"error": "result_conflict"})
        self.assertEqual(self.fetch()[2]["result_blob"], b64(self.RESULT_BLOB))
        self.harness.revoke_device(self.device)
        self.assertEqual(self.refuse(token)[0], 403)

    def test_revocation_cancels_queued_and_leased_requests(self) -> None:
        self.assertEqual(self.enqueue()[0], 200)
        claimed = self.claim()
        second = "2" * 32
        self.assertEqual(self.enqueue(request_id=second)[0], 200)
        self.harness.revoke_device(self.device)
        self.assertEqual(self.enqueue()[0], 403)
        self.assertEqual(self.acknowledge(claimed["claim_token"])[0], 403)
        self.assertEqual(self.fetch()[0], 403)

        self.assertTrue(self.harness.db.set_device_revoked(self.device, False))
        self.assertEqual(self.fetch()[2]["delivery"], "cancelled")
        _, _, queued = self.harness.json_request("GET", f"{self.ROOT}/{second}/result?device-id={self.device}")
        self.assertEqual(queued["delivery"], "cancelled")
        self.assertEqual(self.acknowledge(claimed["claim_token"])[2], {"error": "claim_conflict"})
        self.assertEqual(self.enqueue()[0], 200)
        with patch("muster_hub.app._now_ms", return_value=10**14):
            self.assertIsNone(self.claim())

    def test_completed_ciphertext_is_unavailable_to_a_revoked_device(self) -> None:
        self.assertEqual(self.enqueue()[0], 200)
        self.assertEqual(self.acknowledge(self.claim()["claim_token"])[0], 200)
        self.harness.revoke_device(self.device)
        self.assertEqual(self.fetch()[2], {"error": "device_revoked"})

    @patch("muster_hub.db.MAX_PENDING_JOBS_PER_DEVICE", 1)
    @patch("muster_hub.db.MAX_PENDING_JOBS_TOTAL", 2)
    def test_pending_count_caps_allow_exact_retries_and_release_on_ack(self) -> None:
        other = self.harness.register_device("other")
        third = self.harness.register_device("third")
        self.assertEqual(self.enqueue()[0], 200)
        self.assertEqual(self.enqueue()[0], 200)
        self.assertEqual(self.enqueue(request_id="2" * 32)[0], 429)
        self.assertEqual(self.enqueue(device_id=other)[0], 200)
        self.assertEqual(self.enqueue(device_id=third)[0], 503)
        self.assertEqual(self.enqueue(blob=b64(b"different"))[0], 409)

        claim = self.claim()
        self.assertEqual(self.enqueue(request_id="2" * 32)[2], {"error": "device_queue_full"})
        self.assertEqual(self.acknowledge(claim["claim_token"])[0], 200)
        self.assertEqual(self.enqueue(device_id=third)[0], 200)
        self.assertEqual(self.enqueue()[0], 200)
        self.assertEqual(self.fetch()[2]["delivery"], "available")

    @patch("muster_hub.db.MAX_PENDING_BYTES_PER_DEVICE", 8)
    @patch("muster_hub.db.MAX_PENDING_BYTES_TOTAL", 12)
    def test_pending_byte_caps_count_sealed_bytes_and_release_on_revocation(self) -> None:
        other = self.harness.register_device("other")
        third = self.harness.register_device("third")
        six_bytes = b64(b"123456")
        self.assertEqual(self.enqueue(blob=six_bytes)[0], 200)
        self.assertEqual(self.enqueue(request_id="2" * 32, blob=b64(b"789"))[0], 429)
        self.assertEqual(self.enqueue(device_id=other, blob=six_bytes)[0], 200)
        self.assertEqual(self.enqueue(device_id=third, blob=b64(b"1"))[2], {"error": "queue_full"})
        self.assertEqual(self.enqueue(blob=six_bytes)[0], 200)

        self.harness.revoke_device(other)
        self.assertEqual(self.enqueue(device_id=third, blob=six_bytes)[0], 200)
        self.assertEqual(self.enqueue(request_id="2" * 32, blob=b64(b"1"))[0], 503)

    @patch("muster_hub.db.MAX_PENDING_JOBS_PER_DEVICE", 1)
    def test_concurrent_submissions_cannot_overrun_pending_cap(self) -> None:
        with ThreadPoolExecutor(max_workers=8) as pool:
            requests = [pool.submit(self.enqueue, request_id=f"{i:032x}") for i in range(8)]
        statuses = sorted(request.result()[0] for request in requests)
        self.assertEqual(statuses, [200] + [429] * 7)

    def test_recoverable_routes_require_bearer_and_valid_request_metadata(self) -> None:
        self.assertEqual(self.harness.json_request("POST", self.ROOT, {}, {"Authorization": ""})[0], 401)
        self.assertEqual(self.enqueue(device_id=None)[2], {"error": "missing_device_id"})
        self.assertEqual(self.enqueue(device_id=device_id("unknown"))[0], 404)
        self.assertEqual(self.enqueue(request_id="bad")[2], {"error": "bad_request_id"})
        self.assertEqual(self.acknowledge("bad")[2], {"error": "bad_claim_token"})
        self.assertEqual(self.acknowledge("0" * 32, result_blob="!")[2], {"error": "bad_base64"})
