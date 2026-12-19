"""Stdlib HTTP server for `scripts/muster_push`."""

from __future__ import annotations

import hmac
import http.server
import json
from typing import Any

from .config import PushRelayConfig
from .relay import APNsSender, PushRelayService, RateLimitExceeded
from .shapes import ShapeValidationError


class PushRelayHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        service: PushRelayService,
    ) -> None:
        self.service = service
        super().__init__(server_address, PushRelayRequestHandler)


class PushRelayRequestHandler(http.server.BaseHTTPRequestHandler):
    server: PushRelayHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Never log tokens or headers to stderr; redacted rows go to audit_log_path.
        _ = (format, args)

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def _authorize(self) -> bool:
        auth = self.headers.get("Authorization") or ""
        if not auth.startswith("Bearer "):
            return False
        presented = auth[len("Bearer ") :].strip()
        expected = self.server.service.config.hub_bearer_token
        return bool(presented) and hmac.compare_digest(presented, expected)

    def _read_json_body(self) -> Any:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            raise ValueError("missing_content_length")
        try:
            length = int(raw_len.strip(), 10)
        except ValueError as exc:
            raise ValueError("bad_content_length") from exc
        if length <= 0:
            raise ValueError("empty_body")
        if length > self.server.service.config.max_body_bytes:
            raise OverflowError("body_too_large")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("truncated_body")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("invalid_json") from exc

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/healthz":
            self._send_json(200, {"ok": True, "service": "muster-push"})
            return
        self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path not in ("/v1/push/alert", "/v1/push/live-activity"):
            self._send_json(404, {"error": "not_found"})
            return
        if not self._authorize():
            self._send_json(401, {"error": "unauthorized"})
            return
        try:
            doc = self._read_json_body()
        except OverflowError:
            self._send_json(413, {"error": "body_too_large"})
            return
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
            return

        try:
            if self.path == "/v1/push/alert":
                result = self.server.service.handle_alert(doc)
            else:
                result = self.server.service.handle_live_activity(doc)
        except ShapeValidationError as exc:
            self._send_json(400, {"error": "invalid_shape", "field": exc.field})
            return
        except RateLimitExceeded:
            self._send_json(429, {"error": "rate_limited"})
            return

        if result.accepted:
            self._send_json(
                200,
                {
                    "accepted": True,
                    "apns_id": result.apns_id,
                    "status_code": result.status_code,
                },
            )
            return
        self._send_json(
            result.status_code if 400 <= result.status_code <= 599 else 502,
            {
                "accepted": False,
                "error": result.reason or "apns_rejected",
                "status_code": result.status_code,
            },
        )


def make_server(
    config: PushRelayConfig,
    *,
    sender: APNsSender | None = None,
) -> PushRelayHTTPServer:
    service = PushRelayService(config, sender=sender)
    return PushRelayHTTPServer((config.bind_host, config.port), service)
