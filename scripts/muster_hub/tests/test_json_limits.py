"""HTTP shape limits for hub routes that consume JSON request objects."""

import json
from unittest.mock import patch

from .support import HubTestCase, b64


class JSONLimitsTests(HubTestCase):
    RECOVERABLE = (
        "/v1/recoverable-jobs",
        "/v1/recoverable-jobs/claim",
        "/v1/recoverable-jobs/" + "1" * 32 + "/ack",
        "/v1/recoverable-jobs/" + "1" * 32 + "/refuse",
    )
    BASELINE = ("/v1/read-requests", "/v1/jobs", "/v1/heartbeats", "/v1/devices")

    @patch("muster_hub.app.MAX_JSON_DEPTH", 3)
    @patch("muster_hub.app.MAX_JSON_NODES", 9)
    def test_depth_and_node_limits_apply_before_the_json_decoder_on_every_store(self) -> None:
        # Small nested and wide objects cross the deliberately lowered shape budgets.
        candidates = (
            {"details": {"sections": [{"name": "sample"}]}},
            {"details": ["a", "b", "c", "d", "e", "f", "g"]},
        )
        with patch("muster_hub.app.json", wraps=json) as server_json:
            for path in self.RECOVERABLE + self.BASELINE:
                for payload in candidates:
                    with self.subTest(path=path, payload=payload):
                        status, headers, reply = self.harness.json_request("POST", path, payload)
                        self.assertEqual((status, reply), (413, {"error": "payload_too_large"}))
                        if path in self.RECOVERABLE:
                            self.assertEqual(headers["Cache-Control"], "no-store")
            server_json.loads.assert_not_called()
        self.assertEqual(self.harness.db.audit_rows(), [])

    @patch("muster_hub.app.MAX_JSON_DEPTH", 2)
    @patch("muster_hub.app.MAX_JSON_NODES", 11)
    def test_object_at_both_limits_accepts_quoted_punctuation(self) -> None:
        payload = {
            "executor_id": "test-executor",
            "blob": b64(b"opaque sample"),
            "details": {"text": 'quoted "[{]}"; a backslash \\ and a comma, colon:'},
            "example": None,
        }
        status, _, reply = self.harness.json_request("POST", "/v1/read-requests", payload)
        self.assertEqual(status, 200, reply)

    @patch("muster_hub.app.MAX_JSON_NODES", 5)
    def test_duplicate_members_count_toward_the_node_limit(self) -> None:
        status, _, reply = self.harness.raw_request(
            "POST",
            "/v1/heartbeats",
            b'{"publisher_id":"first","publisher_id":"second","publisher_id":"third"}',
        )
        self.assertEqual((status, reply), (413, {"error": "payload_too_large"}))
        status, _, reply = self.harness.raw_request(
            "POST",
            "/v1/heartbeats",
            b'{"publisher_id":"first","publisher_id":"second"}',
        )
        self.assertEqual(status, 200, reply)
        self.assertEqual(reply["publisher_id"], "second")

    def test_malformed_and_nonobject_inputs_keep_their_error_codes(self) -> None:
        for path in (self.RECOVERABLE[-1], "/v1/jobs"):
            for payload, code in (
                (b'{"details":[}', "bad_json"),
                (b'{"details": ', "bad_json"),
                (b'["sample"]', "not_an_object"),
                (b"\xff", "bad_utf8"),
                (b"", "empty_body"),
            ):
                with self.subTest(path=path, code=code):
                    status, _, reply = self.harness.raw_request("POST", path, payload)
                    self.assertEqual((status, reply), (400, {"error": code}))

    def test_decoder_recursion_failure_returns_a_bounded_response(self) -> None:
        with patch("muster_hub.app.json", wraps=json) as server_json:
            server_json.loads.side_effect = RecursionError
            status, _, reply = self.harness.raw_request("POST", self.RECOVERABLE[-1], b"{}")
        self.assertEqual((status, reply), (413, {"error": "payload_too_large"}))

    @patch("muster_hub.app.MAX_JSON_NAME_CHARS", 24)
    @patch("muster_hub.app.MAX_JSON_SCALAR_CHARS", 32)
    def test_long_quoted_fields_are_bounded_except_for_the_route_opaque_field(self) -> None:
        for path in self.RECOVERABLE + self.BASELINE:
            for payload in (
                {"K" * 25: "value"},
                {"description": "x" * 33},
                {"description": '"' * 17},
                {"notes": {"blob": "a" * 33}},
            ):
                with self.subTest(path=path, payload=payload):
                    status, _, reply = self.harness.json_request("POST", path, payload)
                    self.assertEqual((status, reply), (413, {"error": "payload_too_large"}))
        opaque = b64(b"sealed sample" * 200)
        payload = json.dumps({"executor_id": "test-executor", "blob": opaque})
        escaped_name = payload.replace('"blob"', r'"bl\u006fb"', 1)
        status, _, reply = self.harness.raw_request(
            "POST", "/v1/read-requests", escaped_name.encode()
        )
        self.assertEqual(status, 200, reply)
        status, _, reply = self.harness.json_request("POST", "/v1/heartbeats", {"blob": opaque})
        self.assertEqual((status, reply), (413, {"error": "payload_too_large"}))

    @patch("muster_hub.app.MAX_JSON_DEPTH", 2)
    def test_scanner_checks_metadata_after_opaque_content_and_accepts_escaped_base64(self) -> None:
        opaque = b64(b"\xff" * 8_000)
        payload = {"executor_id": "test-executor", "blob": opaque}
        body = json.dumps(payload).replace("/", r"\/", 1).encode()
        status, _, reply = self.harness.raw_request("POST", "/v1/read-requests", body)
        self.assertEqual(status, 200, reply)

        payload["details"] = {"sections": [{"name": "sample"}]}
        with patch("muster_hub.app.json", wraps=json) as server_json:
            status, _, reply = self.harness.json_request("POST", "/v1/read-requests", payload)
            self.assertEqual((status, reply), (413, {"error": "payload_too_large"}))
            server_json.loads.assert_not_called()
