"""Every endpoint: happy paths and refusal paths."""

import time

from . import support
from .support import HubTestCase, b64, device_id


class HealthTests(HubTestCase):
    def test_healthz(self) -> None:
        status, _, parsed = self.harness.json_request("GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(parsed, {"ok": True})

    def test_healthz_wrong_method(self) -> None:
        status, headers, parsed = self.harness.json_request("POST", "/healthz", {})
        self.assertEqual(status, 405)
        self.assertEqual(parsed, {"error": "method_not_allowed"})
        self.assertIn("GET", headers.get("Allow", ""))


class DeviceTests(HubTestCase):
    def test_register_and_list(self) -> None:
        dev = device_id("alpha")
        status, _, parsed = self.harness.json_request(
            "POST", "/v1/devices", {"id": dev, "public_key_fingerprint": "ABCD1234FINGERPRINT"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(parsed["ok"], True)
        self.assertEqual(parsed["id"], dev)
        self.assertTrue(parsed["added_at"])

        status, _, parsed = self.harness.json_request("GET", "/v1/devices")
        self.assertEqual(status, 200)
        self.assertEqual(len(parsed["devices"]), 1)
        row = parsed["devices"][0]
        self.assertEqual(row["id"], dev)
        self.assertEqual(row["public_key_fingerprint"], "ABCD1234FINGERPRINT")
        self.assertIs(row["revoked"], False)

    def test_revoked_flag_surfaces(self) -> None:
        dev = self.harness.register_device("revoked-row")
        self.harness.revoke_device(dev)
        status, _, parsed = self.harness.json_request("GET", "/v1/devices")
        self.assertEqual(status, 200)
        self.assertIs(parsed["devices"][0]["revoked"], True)

    def test_duplicate_refused(self) -> None:
        dev = self.harness.register_device("dup")
        status, _, parsed = self.harness.json_request(
            "POST", "/v1/devices", {"id": dev, "public_key_fingerprint": "again"}
        )
        self.assertEqual(status, 409)
        self.assertEqual(parsed, {"error": "device_exists"})

    def test_bad_device_ids_refused(self) -> None:
        bad_ids = [
            "nope",
            "d-abc",
            "d-" + "a1b2c3d4e5f6a7b8c9d0e1",  # 22 hex, too short
            "d-" + "a1b2c3d4e5f6a7b8c9d0e1f2a",  # 25 hex, too long
            "d-" + "A1B2C3D4E5F6A7B8C9D0E1F2",  # uppercase
            "x-" + "a1b2c3d4e5f6a7b8c9d0e1f2",  # wrong prefix
        ]
        for bad in bad_ids:
            status, _, parsed = self.harness.json_request(
                "POST", "/v1/devices", {"id": bad, "public_key_fingerprint": "fp"}
            )
            self.assertEqual(status, 400, bad)
            self.assertEqual(parsed, {"error": "bad_device_id"}, bad)

    def test_missing_fingerprint_refused(self) -> None:
        status, _, parsed = self.harness.json_request(
            "POST", "/v1/devices", {"id": device_id("nofp")}
        )
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "bad_fingerprint"})

    def test_bad_fingerprint_refused(self) -> None:
        dev = device_id("badfp")
        for bad in (123, "", "has\x00control"):
            status, _, parsed = self.harness.json_request(
                "POST", "/v1/devices", {"id": dev, "public_key_fingerprint": bad}
            )
            self.assertEqual(status, 400, repr(bad))
            self.assertEqual(parsed, {"error": "bad_fingerprint"})

    def test_malformed_json_refused(self) -> None:
        status, _, parsed = self.harness.raw_request("POST", "/v1/devices", body=b"{nope")
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "bad_json"})

    def test_non_object_json_refused(self) -> None:
        status, _, parsed = self.harness.raw_request("POST", "/v1/devices", body=b"[1, 2]")
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "not_an_object"})


class EnvelopeTests(HubTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.primary = self.harness.register_device("primary")
        self.secondary = self.harness.register_device("secondary")

    def test_store_and_fetch_roundtrip(self) -> None:
        first = bytes(range(256))
        second = b"\x00\xff\xfe sealed bytes"
        status, _, parsed = self.harness.raw_request(
            "POST", f"/v1/envelopes?to={self.primary}", body=b64(first).encode("ascii")
        )
        self.assertEqual(status, 200)
        self.assertEqual(parsed, {"ok": True, "id": 1, "device_id": self.primary})
        status, _, parsed = self.harness.raw_request(
            "POST", f"/v1/envelopes?to={self.primary}", body=b64(second).encode("ascii")
        )
        self.assertEqual(status, 200)
        self.assertEqual(parsed["id"], 2)

        status, headers, parsed = self.harness.json_request("GET", f"/v1/envelopes/{self.primary}")
        self.assertEqual(status, 200)
        self.assertEqual(parsed["cursor"], 2)
        self.assertEqual(len(parsed["envelopes"]), 2)
        self.assertEqual(parsed["envelopes"][0]["blob"], b64(first))
        self.assertEqual(parsed["envelopes"][1]["blob"], b64(second))

    def test_since_cursor_filters(self) -> None:
        self.harness.request("POST", f"/v1/envelopes?to={self.primary}", body=b64(b"one").encode())
        self.harness.request("POST", f"/v1/envelopes?to={self.primary}", body=b64(b"two").encode())
        self.harness.request(
            "POST", f"/v1/envelopes?to={self.secondary}", body=b64(b"other").encode()
        )

        status, _, parsed = self.harness.json_request(
            "GET", f"/v1/envelopes/{self.primary}?since=1"
        )
        self.assertEqual(status, 200)
        self.assertEqual([env["id"] for env in parsed["envelopes"]], [2])
        self.assertEqual(parsed["cursor"], 2)

        status, _, parsed = self.harness.json_request(
            "GET", f"/v1/envelopes/{self.primary}?since=2"
        )
        self.assertEqual(status, 200)
        self.assertEqual(parsed["envelopes"], [])
        self.assertEqual(parsed["cursor"], 2)

        status, _, parsed = self.harness.json_request("GET", f"/v1/envelopes/{self.secondary}")
        self.assertEqual([env["blob"] for env in parsed["envelopes"]], [b64(b"other")])

    def test_unknown_recipient_refused(self) -> None:
        stranger = device_id("stranger")
        status, _, parsed = self.harness.raw_request(
            "POST", f"/v1/envelopes?to={stranger}", body=b64(b"hi").encode()
        )
        self.assertEqual(status, 404)
        self.assertEqual(parsed, {"error": "unknown_device"})
        status, _, parsed = self.harness.json_request("GET", f"/v1/envelopes/{stranger}")
        self.assertEqual(status, 404)
        self.assertEqual(parsed, {"error": "unknown_device"})

    def test_revoked_recipient_refused(self) -> None:
        self.harness.revoke_device(self.primary)
        status, _, parsed = self.harness.raw_request(
            "POST", f"/v1/envelopes?to={self.primary}", body=b64(b"hi").encode()
        )
        self.assertEqual(status, 403)
        self.assertEqual(parsed, {"error": "device_revoked"})
        status, _, parsed = self.harness.json_request("GET", f"/v1/envelopes/{self.primary}")
        self.assertEqual(status, 403)
        self.assertEqual(parsed, {"error": "device_revoked"})

    def test_bad_recipient_format_refused(self) -> None:
        status, _, parsed = self.harness.raw_request(
            "POST", "/v1/envelopes?to=not-a-device", body=b64(b"hi").encode()
        )
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "bad_device_id"})
        status, _, parsed = self.harness.json_request("GET", "/v1/envelopes/also-bad")
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "bad_device_id"})

    def test_missing_recipient_refused(self) -> None:
        status, _, parsed = self.harness.raw_request(
            "POST", "/v1/envelopes", body=b64(b"hi").encode()
        )
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "missing_recipient"})

    def test_bad_base64_refused(self) -> None:
        status, _, parsed = self.harness.raw_request(
            "POST", f"/v1/envelopes?to={self.primary}", body=b"not%%base64!!"
        )
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "bad_base64"})

    def test_empty_body_refused(self) -> None:
        status, _, parsed = self.harness.raw_request(
            "POST", f"/v1/envelopes?to={self.primary}", body=b"   "
        )
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "empty_body"})

    def test_missing_content_length_refused(self) -> None:
        status, _, parsed = self.harness.raw_request_no_length(
            "POST", f"/v1/envelopes?to={self.primary}"
        )
        self.assertEqual(status, 411)
        self.assertEqual(parsed, {"error": "length_required"})

    def test_chunked_transfer_refused(self) -> None:
        status, _, parsed = self.harness.raw_request(
            "POST",
            f"/v1/envelopes?to={self.primary}",
            body=b64(b"hi").encode(),
            headers={"Transfer-Encoding": "chunked"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "transfer_encoding_unsupported"})

    def test_bad_cursor_and_wait_refused(self) -> None:
        status, _, parsed = self.harness.json_request(
            "GET", f"/v1/envelopes/{self.primary}?since=abc"
        )
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "bad_cursor"})
        status, _, parsed = self.harness.json_request(
            "GET", f"/v1/envelopes/{self.primary}?since=-1"
        )
        self.assertEqual(status, 400)
        status, _, parsed = self.harness.json_request(
            "GET", f"/v1/envelopes/{self.primary}?wait=abc"
        )
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "bad_wait"})
        status, _, parsed = self.harness.json_request(
            "GET", f"/v1/envelopes/{self.primary}?wait=-2"
        )
        self.assertEqual(status, 400)

    def test_etag_not_modified(self) -> None:
        _, headers, _ = self.harness.json_request("GET", f"/v1/envelopes/{self.primary}")
        etag = headers["ETag"]
        status, _, _ = self.harness.json_request(
            "GET", f"/v1/envelopes/{self.primary}", headers={"If-None-Match": etag}
        )
        self.assertEqual(status, 304)

        self.harness.request(
            "POST", f"/v1/envelopes?to={self.primary}", body=b64(b"fresh").encode()
        )
        status, headers2, parsed = self.harness.json_request(
            "GET", f"/v1/envelopes/{self.primary}", headers={"If-None-Match": etag}
        )
        self.assertEqual(status, 200)
        self.assertEqual(parsed["cursor"], 1)
        self.assertNotEqual(headers2["ETag"], etag)


class ReadRequestTests(HubTestCase):
    EXECUTOR = "mac-publisher"

    def test_enqueue_and_claim_roundtrip(self) -> None:
        dev = self.harness.register_device("rr")
        blob = b"\x01\x02 sealed read request"
        status, _, parsed = self.harness.json_request(
            "POST",
            "/v1/read-requests",
            {"executor_id": self.EXECUTOR, "blob": b64(blob), "device_id": dev},
        )
        self.assertEqual(status, 200)
        self.assertEqual(parsed["ok"], True)
        self.assertEqual(parsed["id"], 1)
        self.assertEqual(parsed["class"], "read request")

        status, _, parsed = self.harness.json_request(
            "GET", f"/v1/jobs/next?executor-id={self.EXECUTOR}"
        )
        self.assertEqual(status, 200)
        job = parsed["job"]
        self.assertEqual(job["id"], 1)
        self.assertEqual(job["class"], "read request")
        self.assertEqual(job["device_id"], dev)
        self.assertEqual(job["blob"], b64(blob))
        self.assertTrue(job["claimed_at"])

        status, _, parsed = self.harness.json_request(
            "GET", f"/v1/jobs/next?executor-id={self.EXECUTOR}"
        )
        self.assertEqual(status, 200)
        self.assertIsNone(parsed["job"])

    def test_missing_executor_refused(self) -> None:
        status, _, parsed = self.harness.json_request(
            "POST", "/v1/read-requests", {"blob": b64(b"x")}
        )
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "bad_executor_id"})

    def test_empty_executor_refused(self) -> None:
        status, _, parsed = self.harness.json_request(
            "POST", "/v1/read-requests", {"executor_id": "   ", "blob": b64(b"x")}
        )
        self.assertEqual(status, 400)

    def test_missing_blob_refused(self) -> None:
        status, _, parsed = self.harness.json_request(
            "POST", "/v1/read-requests", {"executor_id": self.EXECUTOR}
        )
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "missing_blob"})

    def test_bad_blob_refused(self) -> None:
        status, _, parsed = self.harness.json_request(
            "POST", "/v1/read-requests", {"executor_id": self.EXECUTOR, "blob": "!!not-b64"}
        )
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "bad_base64"})

    def test_bad_device_metadata_refused(self) -> None:
        status, _, parsed = self.harness.json_request(
            "POST",
            "/v1/read-requests",
            {"executor_id": self.EXECUTOR, "blob": b64(b"x"), "device_id": "zzz"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "bad_device_id"})

    def test_malformed_json_refused(self) -> None:
        status, _, parsed = self.harness.raw_request("POST", "/v1/read-requests", body=b"{oops")
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "bad_json"})


class JobTests(HubTestCase):
    def test_enqueue_and_fifo_claim(self) -> None:
        status, _, parsed = self.harness.json_request(
            "POST",
            "/v1/jobs",
            {"executor_id": "muster-exec", "class": "change job", "blob": b64(b"first")},
        )
        self.assertEqual(status, 200)
        self.assertEqual(parsed["class"], "change job")
        status, _, _ = self.harness.json_request(
            "POST",
            "/v1/jobs",
            {"executor_id": "muster-exec", "class": "read job", "blob": b64(b"second")},
        )
        self.assertEqual(status, 200)

        status, _, parsed = self.harness.json_request(
            "GET", "/v1/jobs/next?executor-id=muster-exec"
        )
        self.assertEqual(status, 200)
        self.assertEqual(parsed["job"]["id"], 1)
        self.assertEqual(parsed["job"]["class"], "change job")
        self.assertEqual(parsed["job"]["blob"], b64(b"first"))

        status, _, parsed = self.harness.json_request(
            "GET", "/v1/jobs/next?executor-id=muster-exec"
        )
        self.assertEqual(parsed["job"]["id"], 2)
        self.assertEqual(parsed["job"]["class"], "read job")

        status, _, parsed = self.harness.json_request(
            "GET", "/v1/jobs/next?executor-id=muster-exec"
        )
        self.assertIsNone(parsed["job"])

    def test_bad_class_refused(self) -> None:
        status, _, parsed = self.harness.json_request(
            "POST",
            "/v1/jobs",
            {"executor_id": "muster-exec", "class": "envelope", "blob": b64(b"x")},
        )
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "bad_job_class"})

    def test_executor_isolation(self) -> None:
        self.harness.json_request(
            "POST",
            "/v1/jobs",
            {"executor_id": "muster-exec", "class": "read job", "blob": b64(b"server")},
        )
        status, _, parsed = self.harness.json_request(
            "GET", "/v1/jobs/next?executor-id=mac-publisher"
        )
        self.assertIsNone(parsed["job"])
        status, _, parsed = self.harness.json_request(
            "GET", "/v1/jobs/next?executor-id=muster-exec"
        )
        self.assertIsNotNone(parsed["job"])

    def test_missing_executor_query_refused(self) -> None:
        status, _, parsed = self.harness.json_request("GET", "/v1/jobs/next")
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "missing_executor_id"})

    def test_malformed_json_refused(self) -> None:
        status, _, parsed = self.harness.raw_request("POST", "/v1/jobs", body=b"not json")
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "bad_json"})

    def test_wrong_method_refused(self) -> None:
        status, headers, parsed = self.harness.json_request("POST", "/v1/jobs/next", {})
        self.assertEqual(status, 405)
        self.assertIn("GET", headers.get("Allow", ""))
        status, headers, parsed = self.harness.json_request("GET", "/v1/jobs")
        self.assertEqual(status, 405)
        self.assertIn("POST", headers.get("Allow", ""))


class HeartbeatTests(HubTestCase):
    def test_heartbeat_upsert(self) -> None:
        status, _, parsed = self.harness.json_request(
            "POST", "/v1/heartbeats", {"publisher_id": "muster-pub"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(parsed["ok"], True)
        first_seen = parsed["last_seen_at"]
        row = self.harness.db.get_heartbeat("muster-pub")
        self.assertEqual(row["last_seen_at"], first_seen)

        time.sleep(1.1)
        status, _, parsed = self.harness.json_request(
            "POST", "/v1/heartbeats", {"publisher_id": "muster-pub"}
        )
        row = self.harness.db.get_heartbeat("muster-pub")
        self.assertEqual(row["last_seen_at"], parsed["last_seen_at"])
        self.assertGreaterEqual(row["last_seen_at"], first_seen)

    def test_missing_publisher_refused(self) -> None:
        status, _, parsed = self.harness.json_request("POST", "/v1/heartbeats", {})
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "bad_publisher_id"})

    def test_empty_publisher_refused(self) -> None:
        status, _, parsed = self.harness.json_request(
            "POST", "/v1/heartbeats", {"publisher_id": ""}
        )
        self.assertEqual(status, 400)

    def test_malformed_json_refused(self) -> None:
        status, _, parsed = self.harness.raw_request("POST", "/v1/heartbeats", body=b"{")
        self.assertEqual(status, 400)


class TrustChainTests(HubTestCase):
    def test_store_and_latest_roundtrip(self) -> None:
        status, _, parsed = self.harness.raw_request(
            "POST", "/v1/trust-chains", body=b64(b"chain v1").encode()
        )
        self.assertEqual(status, 200)
        self.assertEqual(parsed["id"], 1)
        status, _, parsed = self.harness.raw_request(
            "POST", "/v1/trust-chains", body=b64(b"chain v2").encode()
        )
        self.assertEqual(parsed["id"], 2)

        status, headers, parsed = self.harness.json_request("GET", "/v1/trust-chains/latest")
        self.assertEqual(status, 200)
        self.assertEqual(parsed["id"], 2)
        self.assertEqual(parsed["blob"], b64(b"chain v2"))
        self.assertIn("ETag", headers)

    def test_latest_without_chains_refused(self) -> None:
        status, _, parsed = self.harness.json_request("GET", "/v1/trust-chains/latest")
        self.assertEqual(status, 404)
        self.assertEqual(parsed, {"error": "no_trust_chain"})

    def test_etag_not_modified(self) -> None:
        self.harness.request("POST", "/v1/trust-chains", body=b64(b"only").encode())
        _, headers, _ = self.harness.json_request("GET", "/v1/trust-chains/latest")
        etag = headers["ETag"]
        status, _, _ = self.harness.json_request(
            "GET", "/v1/trust-chains/latest", headers={"If-None-Match": etag}
        )
        self.assertEqual(status, 304)
        self.harness.request("POST", "/v1/trust-chains", body=b64(b"newer").encode())
        status, _, parsed = self.harness.json_request(
            "GET", "/v1/trust-chains/latest", headers={"If-None-Match": etag}
        )
        self.assertEqual(status, 200)
        self.assertEqual(parsed["id"], 2)

    def test_bad_base64_refused(self) -> None:
        status, _, parsed = self.harness.raw_request("POST", "/v1/trust-chains", body=b"@@@bad@@@")
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "bad_base64"})

    def test_empty_body_refused(self) -> None:
        status, _, parsed = self.harness.raw_request("POST", "/v1/trust-chains", body=b"")
        self.assertEqual(status, 400)
        self.assertEqual(parsed, {"error": "empty_body"})

    def test_wrong_method_refused(self) -> None:
        status, headers, _ = self.harness.json_request("POST", "/v1/trust-chains/latest", {})
        self.assertEqual(status, 405)
        self.assertIn("GET", headers.get("Allow", ""))


class ErrorShapeTests(HubTestCase):
    def test_unknown_path(self) -> None:
        status, _, parsed = self.harness.json_request("GET", "/v1/nope")
        self.assertEqual(status, 404)
        self.assertEqual(parsed, {"error": "not_found"})

    def test_trailing_slash_is_not_found(self) -> None:
        status, _, parsed = self.harness.json_request("GET", "/v1/devices/")
        self.assertEqual(status, 404)
        self.assertEqual(parsed, {"error": "not_found"})


class OversizeCapTests(HubTestCase):
    """The body cap is enforced on every store, with a lowered cap."""

    ENV = {"MUSTER_HUB_MAX_BODY_BYTES": "512"}

    def test_small_cap_enforced_on_every_store(self) -> None:
        big = b64(b"x" * 2048).encode("ascii")
        dev = self.harness.register_device("capped")
        for path in (f"/v1/envelopes?to={dev}", "/v1/trust-chains"):
            status, _, parsed = self.harness.raw_request("POST", path, body=big)
            self.assertEqual(status, 413, path)
            self.assertEqual(parsed, {"error": "payload_too_large"}, path)
        status, _, parsed = self.harness.json_request(
            "POST", "/v1/read-requests", {"executor_id": "e", "blob": b64(b"x" * 2048)}
        )
        self.assertEqual(status, 413)
        status, _, parsed = self.harness.json_request(
            "POST",
            "/v1/jobs",
            {"executor_id": "e", "class": "change job", "blob": b64(b"x" * 2048)},
        )
        self.assertEqual(status, 413)


if __name__ == "__main__":
    unittest.main()
