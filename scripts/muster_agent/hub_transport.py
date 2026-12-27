"""Stdlib Python HTTP transport client for the Muster Hub (`scripts/muster_hub/app.py`).

Default-off: holds no URLs, credentials, or background loops.  Callers inject the Hub
base URL and a bearer-token provider callable at runtime.
"""

from __future__ import annotations

import base64
import binascii
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

RESULT_TOKEN_HEADER = "X-Muster-Result-Token"
_LOOPBACK_HOSTS = frozenset(("127.0.0.1", "localhost", "::1"))
_MAX_TRUST_RESPONSE_BYTES = 128 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A redirect could forward the operator's authorization to a different origin.
        return None


class HubTransportError(Exception):
    """Raised when the Muster Hub rejects a request or is unreachable."""

    def __init__(self, status: int, code: str):
        super().__init__(f"hub error {status}: {code}")
        self.status = status
        self.code = code


class HubTransport:
    """Typed HTTP client matching `scripts/muster_hub/app.py`."""

    def __init__(
        self,
        base_url: str,
        bearer_token_provider: Callable[[], str],
        *,
        allow_loopback_http: bool = False,
        timeout_seconds: float = 35.0,
    ) -> None:
        parsed = urllib.parse.urlsplit(base_url)
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower()
        if not host:
            raise ValueError("hub base_url requires a host")
        if (
            parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("hub base_url cannot carry credentials, a query or a fragment")
        if (
            scheme == "https"
            or allow_loopback_http
            and scheme == "http"
            and host in _LOOPBACK_HOSTS
        ):
            pass
        else:
            raise ValueError(
                "hub base_url must use https unless allow_loopback_http is set for loopback"
            )
        self.base_url = base_url.rstrip("/")
        self._bearer_token_provider = bearer_token_provider
        self.timeout_seconds = float(timeout_seconds)
        self._opener = urllib.request.build_opener(_NoRedirect())

    def _auth_header(self) -> str:
        token = (self._bearer_token_provider() or "").strip()
        if not token:
            raise HubTransportError(0, "missing_bearer_token")
        return f"Bearer {token}"

    def _request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        require_auth: bool = True,
        max_response_bytes: int | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        url = self.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        req_headers = dict(headers or {})
        if require_auth:
            req_headers["Authorization"] = self._auth_header()
        request = urllib.request.Request(url, data=body, headers=req_headers, method=method)
        try:
            with self._opener.open(request, timeout=self.timeout_seconds) as resp:
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                raw = resp.read(-1 if max_response_bytes is None else max_response_bytes + 1)
                if max_response_bytes is not None and len(raw) > max_response_bytes:
                    raise HubTransportError(resp.status, "response_too_large")
                return resp.status, resp_headers, raw
        except urllib.error.HTTPError as err:
            try:
                raw = err.read(8_192)
                resp_headers = {k.lower(): v for k, v in err.headers.items()} if err.headers else {}
                status_code = err.code
            finally:
                err.close()
            if status_code == 304:
                return 304, resp_headers, b""
            code = f"http_{status_code}"
            try:
                parsed = json.loads(raw.decode("utf-8"))
                if isinstance(parsed, dict) and isinstance(parsed.get("error"), str):
                    code = parsed["error"]
            except (UnicodeDecodeError, ValueError):
                pass
            raise HubTransportError(status_code, code) from None
        except urllib.error.URLError:
            raise HubTransportError(0, "transport_unavailable") from None

    def _json_response(self, status: int, raw: bytes, expected_status: int) -> dict[str, Any]:
        if status != expected_status:
            raise HubTransportError(status, f"unexpected_status_{status}")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise HubTransportError(status, "malformed_response") from None
        if not isinstance(data, dict):
            raise HubTransportError(status, "malformed_response")
        return data

    # Health

    def healthz(self) -> dict[str, Any]:
        status, _headers, raw = self._request("GET", "/healthz", require_auth=False)
        return self._json_response(status, raw, 200)

    # Envelopes

    def upload_envelope(self, device_id: str, blob: bytes) -> dict[str, Any]:
        encoded = base64.b64encode(blob)
        status, _headers, raw = self._request(
            "POST",
            "/v1/envelopes",
            query={"to": device_id},
            headers={"Content-Type": "text/plain"},
            body=encoded,
        )
        return self._json_response(status, raw, 200)

    # Heartbeats

    def post_heartbeat(self, publisher_id: str) -> dict[str, Any]:
        body = json.dumps({"publisher_id": publisher_id}).encode("utf-8")
        status, _headers, raw = self._request(
            "POST",
            "/v1/heartbeats",
            headers={"Content-Type": "application/json"},
            body=body,
        )
        return self._json_response(status, raw, 200)

    # Trust chains

    def store_trust_chain(self, blob: bytes) -> dict[str, Any]:
        encoded = base64.b64encode(blob)
        status, _headers, raw = self._request(
            "POST",
            "/v1/trust-chains",
            headers={"Content-Type": "text/plain"},
            body=encoded,
        )
        return self._json_response(status, raw, 200)

    def fetch_latest_trust_chain(
        self, *, if_none_match: str | None = None, limit_response: bool = False
    ) -> tuple[bool, dict[str, Any] | None, str | None]:
        headers = {"If-None-Match": if_none_match} if if_none_match else {}
        status, resp_headers, raw = self._request(
            "GET",
            "/v1/trust-chains/latest",
            headers=headers,
            max_response_bytes=_MAX_TRUST_RESPONSE_BYTES if limit_response else None,
        )
        etag = resp_headers.get("etag")
        if status == 304:
            return False, None, etag
        data = self._json_response(status, raw, 200)
        if not isinstance(data.get("blob"), str):
            raise HubTransportError(status, "malformed_response")
        try:
            data["blob_bytes"] = base64.b64decode(data["blob"], validate=True)
        except (binascii.Error, ValueError):
            raise HubTransportError(status, "malformed_response") from None
        return True, data, etag

    # Devices

    def register_device(self, device_id: str, public_key_fingerprint: str) -> dict[str, Any]:
        body = json.dumps(
            {"id": device_id, "public_key_fingerprint": public_key_fingerprint}
        ).encode("utf-8")
        status, _headers, raw = self._request(
            "POST",
            "/v1/devices",
            headers={"Content-Type": "application/json"},
            body=body,
        )
        return self._json_response(status, raw, 200)

    # Recoverable jobs (executor side)

    def submit_recoverable_job(
        self,
        *,
        device_id: str,
        request_id: str,
        executor_id: str,
        job_class: str,
        blob: bytes,
        result_token: str,
    ) -> dict[str, Any]:
        body = json.dumps(
            {
                "device_id": device_id,
                "request_id": request_id,
                "executor_id": executor_id,
                "class": job_class,
                "blob": base64.b64encode(blob).decode("ascii"),
            }
        ).encode("utf-8")
        status, _headers, raw = self._request(
            "POST",
            "/v1/recoverable-jobs",
            headers={
                "Content-Type": "application/json",
                RESULT_TOKEN_HEADER: result_token,
            },
            body=body,
        )
        return self._json_response(status, raw, 200)

    def claim_recoverable_job(
        self, executor_id: str, *, wait_seconds: float = 0.0
    ) -> dict[str, Any] | None:
        query = {"wait": str(wait_seconds)} if wait_seconds > 0 else None
        body = json.dumps({"executor_id": executor_id}).encode("utf-8")
        status, _headers, raw = self._request(
            "POST",
            "/v1/recoverable-jobs/claim",
            query=query,
            headers={"Content-Type": "application/json"},
            body=body,
        )
        data = self._json_response(status, raw, 200)
        job = data.get("job")
        if job is None:
            return None
        if not isinstance(job, dict) or not isinstance(job.get("blob"), str):
            raise HubTransportError(status, "malformed_response")
        job["blob_bytes"] = base64.b64decode(job["blob"], validate=True)
        return job

    def acknowledge_recoverable_job(
        self,
        *,
        request_id: str,
        device_id: str,
        executor_id: str,
        claim_token: str,
        result_blob: bytes,
    ) -> dict[str, Any]:
        body = json.dumps(
            {
                "device_id": device_id,
                "executor_id": executor_id,
                "claim_token": claim_token,
                "result_blob": base64.b64encode(result_blob).decode("ascii"),
            }
        ).encode("utf-8")
        status, _headers, raw = self._request(
            "POST",
            f"/v1/recoverable-jobs/{request_id}/ack",
            headers={"Content-Type": "application/json"},
            body=body,
        )
        return self._json_response(status, raw, 200)

    def refuse_recoverable_job(
        self,
        *,
        request_id: str,
        device_id: str,
        executor_id: str,
        claim_token: str,
    ) -> dict[str, Any]:
        body = json.dumps(
            {
                "device_id": device_id,
                "executor_id": executor_id,
                "claim_token": claim_token,
            }
        ).encode("utf-8")
        status, _headers, raw = self._request(
            "POST",
            f"/v1/recoverable-jobs/{request_id}/refuse",
            headers={"Content-Type": "application/json"},
            body=body,
        )
        return self._json_response(status, raw, 200)

    def fetch_recoverable_result(
        self,
        *,
        request_id: str,
        device_id: str,
        result_token: str,
    ) -> dict[str, Any]:
        status, _headers, raw = self._request(
            "GET",
            f"/v1/recoverable-jobs/{request_id}/result",
            query={"device-id": device_id},
            headers={RESULT_TOKEN_HEADER: result_token},
        )
        data = self._json_response(status, raw, 200)
        if data.get("delivery") == "available" and isinstance(data.get("result_blob"), str):
            data["result_blob_bytes"] = base64.b64decode(data["result_blob"], validate=True)
        return data

    # Adapter for `muster_pub.Publisher(upload=...)`

    def publisher_upload_adapter(self, publisher_id: str) -> Callable[[str, bytes], None]:
        """Return an upload callable compatible with `muster_pub.Publisher(upload=...)`."""

        def upload(kind: str, payload_bytes: bytes) -> None:
            if kind == "reading":
                try:
                    envelope = json.loads(payload_bytes.decode("ascii"))
                except (UnicodeDecodeError, ValueError) as err:
                    raise ValueError("reading payload is not valid ASCII JSON") from err
                if not isinstance(envelope, dict):
                    raise ValueError("reading payload must be a JSON object")
                recipients = envelope.get("recipients")
                if not isinstance(recipients, list) or not recipients:
                    raise ValueError("reading payload recipients must be a non-empty list")
                for device_id in recipients:
                    if (
                        not isinstance(device_id, str)
                        or not device_id.strip()
                        or device_id != device_id.strip()
                    ):
                        raise ValueError(
                            "reading payload recipients must be non-empty device id strings"
                        )
                for device_id in recipients:
                    self.upload_envelope(device_id, payload_bytes)
            elif kind == "heartbeat":
                self.post_heartbeat(publisher_id)
            else:
                raise ValueError(f"unsupported publisher upload kind: {kind!r}")

        return upload
