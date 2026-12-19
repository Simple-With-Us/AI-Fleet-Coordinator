"""Tests for the fixed-shape Muster APNs push relay (`scripts/muster_push`)."""

from __future__ import annotations

import base64
import json
import os
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from typing import Any

from .. import (
    FIXED_ALERT_BODY,
    FIXED_ALERT_TITLE,
    MAX_SEALED_EVENT_BYTES,
    APNsDeliveryResult,
    DisabledAPNsSender,
    PushRelayConfig,
    PushRelayService,
    ShapeValidationError,
    build_alert_apns_message,
    build_live_activity_apns_message,
    load_config_from_env,
    parse_alert_request,
    parse_live_activity_request,
)
from ..app import make_server
from ..shapes import APNsMessage

_FIXTURE_DEVICE_ID = "d-" + "a" * 24
_FIXTURE_DEVICE_TOKEN = "1" * 64
_FIXTURE_ACTIVITY_TOKEN = "2" * 64
_FIXTURE_HUB_TOKEN = "fixture-hub-relay-token-0123456789"
_FIXTURE_TOPIC = "com.example.fixture.muster"


class _RecordingSender:
    def __init__(self) -> None:
        self.messages: list[APNsMessage] = []

    def send(self, message: APNsMessage) -> APNsDeliveryResult:
        self.messages.append(message)
        return APNsDeliveryResult(accepted=True, status_code=200, apns_id="fixture-apns-id-1")


class ShapeTests(unittest.TestCase):
    def test_alert_shape_builds_fixed_generic_payload(self) -> None:
        blob = b"fixture-sealed-attention-event"
        req = parse_alert_request(
            {
                "device_id": _FIXTURE_DEVICE_ID,
                "device_token": _FIXTURE_DEVICE_TOKEN,
                "sealed_event_b64": base64.b64encode(blob).decode("ascii"),
                "priority": 10,
            }
        )
        msg = build_alert_apns_message(req, apns_topic=_FIXTURE_TOPIC)
        self.assertEqual(msg.token, _FIXTURE_DEVICE_TOKEN)
        self.assertEqual(msg.headers["apns-push-type"], "alert")
        self.assertEqual(msg.headers["apns-priority"], "10")
        self.assertEqual(msg.headers["apns-topic"], _FIXTURE_TOPIC)
        self.assertEqual(
            msg.payload,
            {
                "aps": {
                    "alert": {
                        "title": FIXED_ALERT_TITLE,
                        "body": FIXED_ALERT_BODY,
                    },
                    "mutable-content": 1,
                    "content-available": 1,
                },
                "muster_event": base64.b64encode(blob).decode("ascii"),
            },
        )

    def test_alert_shape_rejects_custom_text_extra_keys_oversized_blob_and_bool_priority(
        self,
    ) -> None:
        blob_b64 = base64.b64encode(b"ok").decode("ascii")
        base = {
            "device_id": _FIXTURE_DEVICE_ID,
            "device_token": _FIXTURE_DEVICE_TOKEN,
            "sealed_event_b64": blob_b64,
            "priority": 5,
        }
        # Extra caller-supplied alert text is strictly forbidden.
        for bad_extra in (
            {"title": "Fake"},
            {"body": "Finished"},
            {"alert": "hi"},
            {"sound": "ping"},
        ):
            with self.assertRaisesRegex(ShapeValidationError, "unknown field"):
                parse_alert_request({**base, **bad_extra})

        # Oversized blob (> 4096 bytes) is rejected.
        oversized = base64.b64encode(b"x" * (MAX_SEALED_EVENT_BYTES + 1)).decode("ascii")
        with self.assertRaisesRegex(ShapeValidationError, "sealed_event_b64"):
            parse_alert_request({**base, "sealed_event_b64": oversized})

        # Booleans and invalid priorities are rejected.
        for bad_prio in (True, 1, 7, "10"):
            with self.assertRaisesRegex(ShapeValidationError, "priority"):
                parse_alert_request({**base, "priority": bad_prio})

        # Invalid device id and token are rejected.
        with self.assertRaisesRegex(ShapeValidationError, "device_id"):
            parse_alert_request({**base, "device_id": "bad-id"})
        with self.assertRaisesRegex(ShapeValidationError, "device_token"):
            parse_alert_request({**base, "device_token": "short"})

    def test_live_activity_shape_builds_update_only_payload_without_alert(self) -> None:
        for stage in ("queued", "planning", "awaitingApproval", "running"):
            req = parse_live_activity_request(
                {
                    "activity_token": _FIXTURE_ACTIVITY_TOKEN,
                    "stage": stage,
                    "at": "2026-12-19T05:00:00Z",
                }
            )
            msg = build_live_activity_apns_message(req, apns_topic=_FIXTURE_TOPIC)
            self.assertEqual(msg.headers["apns-push-type"], "liveactivity")
            self.assertEqual(msg.headers["apns-topic"], f"{_FIXTURE_TOPIC}.push-type.liveactivity")
            self.assertEqual(msg.payload["aps"]["event"], "update")
            self.assertNotIn("alert", msg.payload["aps"])
            self.assertNotIn("stale-date", msg.payload["aps"])
            self.assertEqual(
                msg.payload["aps"]["content-state"],
                {"stage": stage, "at": "2026-12-19T05:00:00Z"},
            )

    def test_live_activity_rejects_terminal_stages_and_forbidden_keys(self) -> None:
        base = {
            "activity_token": _FIXTURE_ACTIVITY_TOKEN,
            "stage": "running",
            "at": "2026-12-19T05:00:00Z",
        }
        for bad_stage in ("finished", "done", "failed", "refused", "unknown", ""):
            with self.assertRaisesRegex(ShapeValidationError, "stage"):
                parse_live_activity_request({**base, "stage": bad_stage})

        for bad_extra in (
            {"event": "end"},
            {"alert": {"body": "done"}},
            {"stale_date": 9999999999},
        ):
            with self.assertRaisesRegex(ShapeValidationError, "unknown field"):
                parse_live_activity_request({**base, **bad_extra})

        with self.assertRaisesRegex(ShapeValidationError, "at"):
            parse_live_activity_request({**base, "at": "2026-02-30T00:00:00Z"})


class ConfigAndRelayTests(unittest.TestCase):
    def test_config_fails_closed_when_required_vars_missing(self) -> None:
        with self.assertRaisesRegex(ValueError, "MUSTER_PUSH_HUB_TOKEN"):
            load_config_from_env({})
        with self.assertRaisesRegex(ValueError, "MUSTER_PUSH_APNS_TOPIC"):
            load_config_from_env({"MUSTER_PUSH_HUB_TOKEN": _FIXTURE_HUB_TOKEN})

    def test_default_sender_fails_closed_without_apns_credentials(self) -> None:
        config = PushRelayConfig(
            bind_host="127.0.0.1",
            port=8091,
            hub_bearer_token=_FIXTURE_HUB_TOKEN,
            apns_topic=_FIXTURE_TOPIC,
        )
        service = PushRelayService(config)
        self.assertIsInstance(service._sender, DisabledAPNsSender)
        result = service.handle_alert(
            {
                "device_id": _FIXTURE_DEVICE_ID,
                "device_token": _FIXTURE_DEVICE_TOKEN,
                "sealed_event_b64": base64.b64encode(b"blob").decode("ascii"),
                "priority": 10,
            }
        )
        self.assertFalse(result.accepted)
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.reason, "apns_not_configured")

    def test_http_server_auth_rate_limit_and_redacted_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            audit_path = os.path.join(tmpdir, "push-audit.jsonl")
            sender = _RecordingSender()
            config = PushRelayConfig(
                bind_host="127.0.0.1",
                port=0,
                hub_bearer_token=_FIXTURE_HUB_TOKEN,
                apns_topic=_FIXTURE_TOPIC,
                rate_limit_per_minute=2,
                audit_log_path=audit_path,
            )
            server = make_server(config, sender=sender)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base_url = f"http://127.0.0.1:{port}"
                with urllib.request.urlopen(f"{base_url}/healthz", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])

                def post(
                    path: str, body: dict[str, Any], token: str | None = _FIXTURE_HUB_TOKEN
                ) -> tuple[int, dict[str, Any]]:
                    data = json.dumps(body).encode("utf-8")
                    headers = {"Content-Type": "application/json"}
                    if token is not None:
                        headers["Authorization"] = f"Bearer {token}"
                    req = urllib.request.Request(
                        f"{base_url}{path}", data=data, headers=headers, method="POST"
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=3) as resp:
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                    except urllib.error.HTTPError as err:
                        try:
                            return err.code, json.loads(err.read().decode("utf-8"))
                        finally:
                            err.close()

                alert_body = {
                    "device_id": _FIXTURE_DEVICE_ID,
                    "device_token": _FIXTURE_DEVICE_TOKEN,
                    "sealed_event_b64": base64.b64encode(b"secret-fixture-ciphertext").decode(
                        "ascii"
                    ),
                    "priority": 10,
                }
                # Missing/wrong token -> 401.
                status, _ = post("/v1/push/alert", alert_body, token=None)
                self.assertEqual(status, 401)
                status, _ = post("/v1/push/alert", alert_body, token="wrong-token-value-123456")
                self.assertEqual(status, 401)

                # Invalid shape -> 400.
                status, err_doc = post("/v1/push/alert", {**alert_body, "title": "Spoofed"})
                self.assertEqual(status, 400)
                self.assertEqual(err_doc["error"], "invalid_shape")

                # Two valid alerts pass; third hits 429 rate limit.
                status, ok_doc = post("/v1/push/alert", alert_body)
                self.assertEqual(status, 200)
                self.assertTrue(ok_doc["accepted"])
                status, _ = post("/v1/push/alert", alert_body)
                self.assertEqual(status, 200)
                status, rate_doc = post("/v1/push/alert", alert_body)
                self.assertEqual(status, 429)
                self.assertEqual(rate_doc["error"], "rate_limited")

                # Valid Live Activity update passes independently of alert bucket.
                status, live_doc = post(
                    "/v1/push/live-activity",
                    {
                        "activity_token": _FIXTURE_ACTIVITY_TOKEN,
                        "stage": "planning",
                        "at": "2026-12-19T05:05:00Z",
                    },
                )
                self.assertEqual(status, 200)
                self.assertTrue(live_doc["accepted"])
                self.assertEqual(len(sender.messages), 3)

                # Verify audit file contains NO device/activity tokens or sealed event bytes.
                raw_audit = pathlib.Path(audit_path).read_text(encoding="utf-8")
                self.assertNotIn(_FIXTURE_DEVICE_TOKEN, raw_audit)
                self.assertNotIn(_FIXTURE_ACTIVITY_TOKEN, raw_audit)
                self.assertNotIn("secret-fixture-ciphertext", raw_audit)
                rows = [json.loads(line) for line in raw_audit.splitlines() if line.strip()]
                self.assertEqual(len(rows), 3)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)

    def test_dockerfile_is_hardened_non_root(self) -> None:
        dockerfile = pathlib.Path(__file__).resolve().parents[1] / "Dockerfile"
        text = dockerfile.read_text(encoding="utf-8")
        self.assertIn("USER 65532:65532", text)
        self.assertIn("PYTHONUNBUFFERED=1", text)
        self.assertIn("PYTHONDONTWRITEBYTECODE=1", text)
        self.assertIn("HEALTHCHECK", text)
        self.assertIn("/healthz", text)
        self.assertNotIn("MUSTER_PUSH_HUB_TOKEN=", text)


if __name__ == "__main__":
    unittest.main()
