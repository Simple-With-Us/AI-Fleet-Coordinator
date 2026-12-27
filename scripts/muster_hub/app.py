"""The Muster Hub HTTP surface.

A small stdlib HTTP server (http.server on socketserver) that stores
and relays opaque, sealed blobs.  Every blob is stored and returned
byte-identical; the hub never parses blob contents, never verifies
the signatures inside them and never holds plaintext readings.
Consumers do all interpretation.  Bind configuration comes only from
the environment; nothing here binds by default.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import http.server
import json
import logging
import math
import re
import secrets
import threading
import time
import traceback
from urllib.parse import parse_qs, unquote, urlsplit

from . import audit
from .config import ConfigError
from .db import JOB_QUEUE_CLASSES, Database, DeliveryError, PairingError, utc_now

DEVICE_ID_RE = re.compile(r"^d-[0-9a-f]{24}$")
RECOVERABLE_ID_RE = re.compile(r"[0-9a-f]{32}")
RECOVERABLE_LEASE_MS = 30_000
MAX_ENVELOPES_PER_FETCH = 500
MAX_ID_LEN = 128
MAX_FINGERPRINT_LEN = 256
MAX_JSON_DEPTH = 32
MAX_JSON_NODES = 4_096
MAX_JSON_NAME_CHARS = 256
MAX_JSON_SCALAR_CHARS = 8_192
RESULT_TOKEN_RE = re.compile(r"[0-9a-f]{64}")
RESULT_TOKEN_HEADER = "X-Muster-Result-Token"
PAIRING_TTL_SECONDS = 600
PAIRING_BODY_BYTES = 2_048
PAIRING_FIELDS = ("approvalKey", "requestKey", "readingKey", "notificationKey")
P256_SPKI_PREFIX = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d03010703420004")
NO_STORE = {"Cache-Control": "no-store"}
PAIRING_SERVICE_ROUTES = frozenset(
    (
        "pairing_invites",
        "pairing_pending",
        "pairing_reviewed",
        "trust_chains_latest",
        "trust_chains_post",
        "envelopes_post",
    )
)
PUBLISHER_ROUTES = frozenset(("envelopes_post", "heartbeats_post", "trust_chains_latest"))
JOB_CLASSES = ("read job", "change job")
READ_REQUEST_CLASS = "read request"
_WAKE_SLICE_SECONDS = 1.0
_JSON_SHAPE_TOKEN = re.compile(r'["\\{}\[\]]|[^ \t\r\n"\\{}\[\],:]+')
_JSON_WHITESPACE = re.compile(r"[ \t\r\n]*")


class ApiError(Exception):
    """A request the hub refuses, with an HTTP status and a stable code."""

    def __init__(self, status: int, code: str, *, allow: list[str] | None = None):
        super().__init__(code)
        self.status = status
        self.code = code
        self.allow = allow


class Waiters:
    """Per-key conditions so long polls can sleep until a row arrives."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._conds: dict[str, threading.Condition] = {}

    def _condition(self, key: str) -> threading.Condition:
        with self._guard:
            cond = self._conds.get(key)
            if cond is None:
                cond = threading.Condition()
                self._conds[key] = cond
            return cond

    def wait(self, key: str, timeout: float) -> bool:
        if timeout <= 0:
            return False
        cond = self._condition(key)
        with cond:
            return cond.wait(timeout)

    def notify(self, key: str) -> None:
        cond = self._condition(key)
        with cond:
            cond.notify_all()


def clamp_wait(requested: float, cap: float) -> float:
    """Clamp a requested long-poll to the configured ceiling."""
    return max(0.0, min(float(requested), float(cap)))


def _valid_device_id(device_id: str) -> bool:
    return bool(DEVICE_ID_RE.match(device_id))


def _clean_id(value: object, code: str) -> str:
    """Validate a compact printable identifier (executor, publisher)."""
    if not isinstance(value, str):
        raise ApiError(400, code)
    cleaned = value.strip()
    if not cleaned or len(cleaned) > MAX_ID_LEN:
        raise ApiError(400, code)
    for char in cleaned:
        if char.isspace() or ord(char) < 32 or ord(char) == 127:
            raise ApiError(400, code)
    return cleaned


def _optional_device_id(payload: dict) -> str | None:
    value = payload.get("device_id")
    if value is None:
        return None
    if not isinstance(value, str) or not _valid_device_id(value.strip()):
        raise ApiError(400, "bad_device_id")
    return value.strip()


def _required_device_id(value: object) -> str:
    device_id = _optional_device_id({"device_id": value})
    if device_id is None:
        raise ApiError(400, "missing_device_id")
    return device_id


def _recoverable_id(value: object, code: str) -> str:
    if not isinstance(value, str) or not RECOVERABLE_ID_RE.fullmatch(value):
        raise ApiError(400, code)
    return value


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _decode_b64(value: str) -> bytes:
    text = value.strip()
    if not text:
        raise ApiError(400, "bad_base64")
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise ApiError(400, "bad_base64") from None


def _decode_blob_body(body: bytes) -> bytes:
    """Decode a base64 request body; the bytes are stored untouched."""
    try:
        text = body.decode("ascii")
    except UnicodeDecodeError:
        raise ApiError(400, "bad_base64") from None
    if not text.strip():
        raise ApiError(400, "empty_body")
    return _decode_b64(text)


def _check_json_limits(text: str, opaque_field: str | None) -> None:
    """Bound the JSON shape before decoding while honoring the opaque byte cap."""
    closing = []
    quoted_at = None
    escaped_at = -1
    opaque_value_at = -1
    nodes = 0
    cursor = 0
    while (token := _JSON_SHAPE_TOKEN.search(text, cursor)) is not None:
        index = token.start()
        cursor = token.end()
        char = text[index]
        if quoted_at is not None:
            if quoted_at != opaque_value_at and index - quoted_at - 1 > MAX_JSON_SCALAR_CHARS:
                raise ApiError(413, "payload_too_large")
            if index == escaped_at:
                continue
            if char == "\\":
                escaped_at = index + 1
            elif char == '"':
                following = _JSON_WHITESPACE.match(text, index + 1).end()
                member = bool(closing and closing[-1] == "}" and text.startswith(":", following))
                limit = MAX_JSON_NAME_CHARS if member else MAX_JSON_SCALAR_CHARS
                if index - quoted_at - 1 > limit and (member or quoted_at != opaque_value_at):
                    raise ApiError(413, "payload_too_large")
                if member and len(closing) == 1 and opaque_field is not None:
                    try:
                        name, _ = json.decoder.scanstring(text, quoted_at + 1)
                    except ValueError:
                        raise ApiError(400, "bad_json") from None
                    if name == opaque_field:
                        opaque_value_at = _JSON_WHITESPACE.match(text, following + 1).end()
                quoted_at = None
            elif (
                quoted_at != opaque_value_at and token.end() - quoted_at - 1 > MAX_JSON_SCALAR_CHARS
            ):
                raise ApiError(413, "payload_too_large")
            continue
        if char in "}]":
            if not closing or char != closing.pop():
                raise ApiError(400, "bad_json")
            continue
        if char in "{[":
            closing.append("}" if char == "{" else "]")
            if len(closing) > MAX_JSON_DEPTH:
                raise ApiError(413, "payload_too_large")
        elif char == '"':
            quoted_at = index
            if index == opaque_value_at:
                # Large base64 strings normally contain no JSON escapes. Jump to
                # the closing quote without matching each character of the body.
                end = text.find('"', cursor)
                if end >= 0 and text.find("\\", cursor, end) < 0:
                    cursor = end
        elif token.end() - index > MAX_JSON_SCALAR_CHARS:
            raise ApiError(413, "payload_too_large")
        nodes += 1
        if nodes > MAX_JSON_NODES:
            raise ApiError(413, "payload_too_large")


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _json_object(
    body: bytes, *, opaque_field: str | None = None, reject_duplicates: bool = False
) -> dict:
    if not body:
        raise ApiError(400, "empty_body")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise ApiError(400, "bad_utf8") from None
    _check_json_limits(text, opaque_field)
    try:
        parsed = json.loads(text, object_pairs_hook=_unique_pairs if reject_duplicates else None)
    except RecursionError:
        raise ApiError(413, "payload_too_large") from None
    except ValueError:
        raise ApiError(400, "bad_json") from None
    if not isinstance(parsed, dict):
        raise ApiError(400, "not_an_object")
    return parsed


def _canonical_base64url(value: object, size: int) -> bytes:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("invalid base64url")
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except binascii.Error:
        raise ValueError("invalid base64url") from None
    if len(decoded) != size or base64.urlsafe_b64encode(decoded).rstrip(b"=") != value.encode(
        "ascii"
    ):
        raise ValueError("invalid base64url")
    return decoded


def _read_bearer_digest(token: str) -> bytes:
    if len(token) != 43:
        raise ValueError("invalid bearer")
    _canonical_base64url(token, 32)
    return hashlib.sha256(token.encode("ascii")).digest()


def _pairing_record(payload: dict) -> tuple[dict, str, bytes]:
    if set(payload) != {"device", "readTokenSHA256"}:
        raise ApiError(400, "bad_pairing_record")
    device = payload["device"]
    if not isinstance(device, dict) or set(device) != {"deviceId", "name", *PAIRING_FIELDS}:
        raise ApiError(400, "bad_pairing_record")
    name = device["name"]
    digest = payload["readTokenSHA256"]
    if not isinstance(name, str) or not re.fullmatch(r"[ -~]{1,40}", name):
        raise ApiError(400, "bad_pairing_record")
    if not isinstance(digest, str) or not RESULT_TOKEN_RE.fullmatch(digest):
        raise ApiError(400, "bad_pairing_record")
    try:
        keys = [_canonical_base64url(device[field], 91) for field in PAIRING_FIELDS]
    except ValueError:
        raise ApiError(400, "bad_pairing_record") from None
    # Only check the wire shape here. The owner parses the actual public keys and
    # compares the independent all-key fingerprint before issuing signed trust.
    if any(not key.startswith(P256_SPKI_PREFIX) for key in keys) or len(set(keys)) != len(keys):
        raise ApiError(400, "bad_pairing_record")
    fingerprint = hashlib.sha256(keys[0]).hexdigest()
    if device["deviceId"] != "d-" + fingerprint[:24]:
        raise ApiError(400, "bad_pairing_record")
    return device, fingerprint, bytes.fromhex(digest)


def _b64_field(payload: dict, key: str) -> bytes:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ApiError(400, "missing_blob")
    return _decode_b64(value)


def _q1(query: dict[str, list[str]], name: str) -> str | None:
    values = query.get(name)
    return values[0] if values else None


def _parse_since(query: dict[str, list[str]]) -> int:
    raw = _q1(query, "since")
    if raw is None:
        return 0
    try:
        value = int(raw.strip())
    except ValueError:
        raise ApiError(400, "bad_cursor") from None
    if value < 0:
        raise ApiError(400, "bad_cursor")
    return value


def _parse_wait(query: dict[str, list[str]]) -> float:
    raw = _q1(query, "wait")
    if raw is None:
        return 0.0
    try:
        value = float(raw.strip())
    except ValueError:
        raise ApiError(400, "bad_wait") from None
    if not math.isfinite(value) or value < 0:
        raise ApiError(400, "bad_wait")
    return value


class HubApp:
    """Endpoint logic over the database, free of HTTP plumbing."""

    def __init__(self, config, db: Database):
        self.config = config
        self.db = db
        self.waiters = Waiters()

    def _device_or_raise(self, device_id: str) -> dict:
        if not _valid_device_id(device_id):
            raise ApiError(400, "bad_device_id")
        row = self.db.get_device(device_id)
        if row is None:
            raise ApiError(404, "unknown_device")
        if row["revoked"]:
            raise ApiError(403, "device_revoked")
        return row

    # Health.

    def healthz(self) -> dict:
        return {"ok": True}

    # Envelopes.

    def store_envelope(self, to: str | None, body: bytes, host: str) -> dict:
        if to is None:
            raise ApiError(400, "missing_recipient")
        self._device_or_raise(to)
        blob = _decode_blob_body(body)
        envelope_id = self.db.add_envelope(to, blob, utc_now())
        self.waiters.notify(to)
        return {"ok": True, "id": envelope_id, "device_id": to}

    def fetch_envelopes(
        self, device_id: str, since: int, wait: float, if_none_match: str | None, host: str
    ) -> tuple[int, dict | None, dict[str, str]]:
        self._device_or_raise(device_id)
        wait_seconds = clamp_wait(wait, self.config.wait_cap_seconds)
        deadline = time.monotonic() + wait_seconds
        wait_ms = 0
        rows = self.db.envelopes_since(device_id, since, MAX_ENVELOPES_PER_FETCH)
        while not rows and wait_seconds > 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            started = time.perf_counter()
            self.waiters.wait(device_id, min(remaining, _WAKE_SLICE_SECONDS))
            wait_ms += int((time.perf_counter() - started) * 1000)
            self._device_or_raise(device_id)
            rows = self.db.envelopes_since(device_id, since, MAX_ENVELOPES_PER_FETCH)
        cursor = rows[-1]["id"] if rows else since
        etag = f'"e{device_id}-{cursor}"'
        if not rows and if_none_match is not None and if_none_match.strip() == etag:
            return 304, None, {"ETag": etag}
        payload = {
            "envelopes": [
                {
                    "id": row["id"],
                    "created_at": row["created_at"],
                    "blob": base64.b64encode(row["blob"]).decode("ascii"),
                }
                for row in rows
            ],
            "cursor": cursor,
        }
        return 200, payload, {"ETag": etag}

    # Read requests (sealed blobs for the Mac publisher).

    def add_read_request(self, payload: dict, host: str) -> dict:
        executor_id = _clean_id(payload.get("executor_id"), "bad_executor_id")
        blob = _b64_field(payload, "blob")
        device_id = _optional_device_id(payload)
        started = time.perf_counter()
        job_id = self.db.enqueue_job(READ_REQUEST_CLASS, executor_id, device_id, blob, utc_now())
        store_ms = int((time.perf_counter() - started) * 1000)
        audit.record(
            self.db,
            klass=READ_REQUEST_CLASS,
            state="queued",
            device_id=device_id,
            request_or_job_id=str(job_id),
            host=host,
            durations={"store_ms": store_ms},
        )
        self.waiters.notify(f"job:{executor_id}")
        return {"ok": True, "id": job_id, "class": READ_REQUEST_CLASS, "executor_id": executor_id}

    # Server jobs (pull pattern).

    def add_job(self, payload: dict, host: str) -> dict:
        klass = payload.get("class")
        if klass not in JOB_CLASSES:
            raise ApiError(400, "bad_job_class")
        executor_id = _clean_id(payload.get("executor_id"), "bad_executor_id")
        blob = _b64_field(payload, "blob")
        device_id = _optional_device_id(payload)
        started = time.perf_counter()
        job_id = self.db.enqueue_job(klass, executor_id, device_id, blob, utc_now())
        store_ms = int((time.perf_counter() - started) * 1000)
        audit.record(
            self.db,
            klass=klass,
            state="queued",
            device_id=device_id,
            request_or_job_id=str(job_id),
            host=host,
            durations={"store_ms": store_ms},
        )
        self.waiters.notify(f"job:{executor_id}")
        return {"ok": True, "id": job_id, "class": klass, "executor_id": executor_id}

    def next_job(self, executor_id: str | None, wait: float, host: str) -> dict:
        if executor_id is None:
            raise ApiError(400, "missing_executor_id")
        executor_id = _clean_id(executor_id, "bad_executor_id")
        return self._next_job(executor_id, wait, host, self.db.claim_next_job)

    def _next_job(self, executor_id: str, wait: float, host: str, claim) -> dict:
        wait_seconds = clamp_wait(wait, self.config.wait_cap_seconds)
        deadline = time.monotonic() + wait_seconds
        wait_ms = 0
        started = time.perf_counter()
        job = claim(executor_id, utc_now())
        while job is None and wait_seconds > 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            slice_started = time.perf_counter()
            self.waiters.wait(f"job:{executor_id}", min(remaining, _WAKE_SLICE_SECONDS))
            wait_ms += int((time.perf_counter() - slice_started) * 1000)
            job = claim(executor_id, utc_now())
        if job is None:
            return {"job": None}
        if "request_id" not in job:  # Recoverable transitions are audited in their DB transaction.
            handle_ms = int((time.perf_counter() - started) * 1000)
            audit.record(
                self.db,
                klass=job["class"],
                state="claimed",
                device_id=job["device_id"],
                request_or_job_id=job.get("request_id", str(job["id"])),
                host=host,
                durations={"wait_ms": wait_ms, "handle_ms": handle_ms},
            )
        delivery = {
            "class": job["class"],
            "device_id": job["device_id"],
            "created_at": job["created_at"],
            "claimed_at": job["claimed_at"],
            "blob": base64.b64encode(job["blob"]).decode("ascii"),
        }
        if "request_id" in job:
            for key in ("request_id", "claim_token", "lease_expires_at_ms"):
                delivery[key] = job[key]
        else:
            delivery["id"] = job["id"]
        return {"job": delivery}

    # Opt-in recoverable delivery. The hub handles transport state only.

    def add_recoverable_job(
        self, payload: dict, host: str, result_read_digest: bytes | None
    ) -> dict:
        klass = payload.get("class")
        if klass not in JOB_QUEUE_CLASSES:
            raise ApiError(400, "bad_job_class")
        executor_id = _clean_id(payload.get("executor_id"), "bad_executor_id")
        device_id = _required_device_id(payload.get("device_id"))
        request_id = _recoverable_id(payload.get("request_id"), "bad_request_id")
        if result_read_digest is None:
            raise ApiError(400, "bad_result_read_token")
        blob = _b64_field(payload, "blob")
        created = self.db.enqueue_recoverable(
            klass,
            executor_id,
            device_id,
            request_id,
            blob,
            utc_now(),
            result_read_digest=result_read_digest,
            host=host,
        )
        if created:
            self.waiters.notify(f"job:{executor_id}")
        return {"ok": True, "request_id": request_id, "device_id": device_id}

    def claim_recoverable_job(self, payload: dict, wait: float, host: str) -> dict:
        executor_id = _clean_id(payload.get("executor_id"), "bad_executor_id")

        def claim(executor: str, claimed_at: str) -> dict | None:
            return self.db.claim_recoverable(
                executor, claimed_at, _now_ms(), RECOVERABLE_LEASE_MS, host=host
            )

        return self._next_job(executor_id, wait, host, claim)

    def acknowledge_recoverable_job(self, request_id: str, payload: dict, host: str) -> dict:
        request_id = _recoverable_id(request_id, "bad_request_id")
        executor_id = _clean_id(payload.get("executor_id"), "bad_executor_id")
        device_id = _required_device_id(payload.get("device_id"))
        claim_token = _recoverable_id(payload.get("claim_token"), "bad_claim_token")
        blob = _b64_field(payload, "result_blob")
        self.db.acknowledge_recoverable(
            device_id, request_id, executor_id, claim_token, blob, utc_now(), host=host
        )
        return {"ok": True, "request_id": request_id, "device_id": device_id}

    def refuse_recoverable_job(self, request_id: str, payload: dict, host: str) -> dict:
        request_id = _recoverable_id(request_id, "bad_request_id")
        executor_id = _clean_id(payload.get("executor_id"), "bad_executor_id")
        device_id = _required_device_id(payload.get("device_id"))
        claim_token = _recoverable_id(payload.get("claim_token"), "bad_claim_token")
        if set(payload) != {"device_id", "executor_id", "claim_token"}:
            raise ApiError(400, "bad_refusal")
        self.db.refuse_recoverable(device_id, request_id, executor_id, claim_token, host=host)
        return {"ok": True, "request_id": request_id, "device_id": device_id}

    def fetch_recoverable_result(
        self,
        request_id: str,
        device_id: str | None,
        result_read_digest: bytes | None,
    ) -> dict:
        if result_read_digest is None:
            raise ApiError(404, "unknown_request")
        try:
            request_id = _recoverable_id(request_id, "bad_request_id")
            device_id = _required_device_id(device_id)
        except ApiError:
            raise ApiError(404, "unknown_request") from None
        row = self.db.recoverable_result(device_id, request_id, result_read_digest)
        result = {"device_id": device_id, "request_id": request_id, "delivery": "pending"}
        if row["cancelled"]:
            result["delivery"] = "cancelled"
        elif row["result_expired"]:
            result.update(delivery="expired", completed_at=row["completed_at"])
        elif row["result_blob"] is not None:
            result.update(
                delivery="available",
                completed_at=row["completed_at"],
                result_blob=base64.b64encode(row["result_blob"]).decode("ascii"),
            )
        return result

    # Heartbeats.

    def add_heartbeat(self, payload: dict) -> dict:
        publisher_id = _clean_id(payload.get("publisher_id"), "bad_publisher_id")
        seen_at = utc_now()
        self.db.set_heartbeat(publisher_id, seen_at)
        return {"ok": True, "publisher_id": publisher_id, "last_seen_at": seen_at}

    # Trust chains (opaque, append-only).

    def store_trust_chain(self, body: bytes, host: str) -> dict:
        blob = _decode_blob_body(body)
        started = time.perf_counter()
        chain_id = self.db.add_trust_chain(blob, utc_now())
        store_ms = int((time.perf_counter() - started) * 1000)
        audit.record(
            self.db,
            klass="trust list",
            state="stored",
            request_or_job_id=str(chain_id),
            host=host,
            durations={"store_ms": store_ms},
        )
        return {"ok": True, "id": chain_id}

    def latest_trust_chain(
        self, if_none_match: str | None
    ) -> tuple[int, dict | None, dict[str, str]]:
        row = self.db.latest_trust_chain()
        if row is None:
            raise ApiError(404, "no_trust_chain")
        etag = f'"t{row["id"]}"'
        if if_none_match is not None and if_none_match.strip() == etag:
            return 304, None, {"ETag": etag}
        payload = {
            "id": row["id"],
            "created_at": row["created_at"],
            "blob": base64.b64encode(row["blob"]).decode("ascii"),
        }
        return 200, payload, {"ETag": etag}

    # Devices (pairing registry).

    def create_pairing_invite(self) -> dict:
        now = int(time.time())
        expires_at = now + PAIRING_TTL_SECONDS
        token = secrets.token_urlsafe(32)
        self.db.create_pairing_invite(_read_bearer_digest(token), now, expires_at)
        expires_text = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(expires_at))
        return {"pairingToken": token, "expiresAt": expires_text}

    def redeem_pairing(self, invite_digest: bytes, payload: dict) -> dict:
        device, fingerprint, read_digest = _pairing_record(payload)
        if hmac.compare_digest(invite_digest, read_digest):
            raise ApiError(400, "bad_pairing_record")
        device_id = device["deviceId"]
        self.db.redeem_pairing_invite(
            invite_digest,
            read_digest,
            device_id,
            fingerprint,
            json.dumps(device, sort_keys=True, separators=(",", ":")),
            int(time.time()),
            utc_now(),
        )
        return {"ok": True, "deviceId": device_id}

    def add_device(self, payload: dict) -> dict:
        raw_id = payload.get("id")
        if not isinstance(raw_id, str) or not _valid_device_id(raw_id.strip()):
            raise ApiError(400, "bad_device_id")
        device_id = raw_id.strip()
        raw_fingerprint = payload.get("public_key_fingerprint")
        if not isinstance(raw_fingerprint, str):
            raise ApiError(400, "bad_fingerprint")
        fingerprint = raw_fingerprint.strip()
        if (
            not fingerprint
            or len(fingerprint) > MAX_FINGERPRINT_LEN
            or any(ord(char) < 32 or ord(char) == 127 for char in fingerprint)
        ):
            raise ApiError(400, "bad_fingerprint")
        added_at = utc_now()
        if not self.db.add_device(device_id, fingerprint, added_at):
            raise ApiError(409, "device_exists")
        return {"ok": True, "id": device_id, "added_at": added_at}

    def list_devices(self) -> dict:
        rows = self.db.list_devices()
        return {
            "devices": [
                {
                    "id": row["id"],
                    "public_key_fingerprint": row["public_key_fingerprint"],
                    "added_at": row["added_at"],
                    "revoked": bool(row["revoked"]),
                }
                for row in rows
            ]
        }


ROUTES = (
    ("GET", re.compile(r"^/healthz$"), "healthz"),
    ("POST", re.compile(r"^/v1/envelopes$"), "envelopes_post"),
    ("GET", re.compile(r"^/v1/envelopes/([^/]+)$"), "envelopes_get"),
    ("POST", re.compile(r"^/v1/read-requests$"), "read_requests_post"),
    ("POST", re.compile(r"^/v1/jobs$"), "jobs_post"),
    ("GET", re.compile(r"^/v1/jobs/next$"), "jobs_next"),
    ("POST", re.compile(r"^/v1/recoverable-jobs$"), "recoverable_post"),
    ("POST", re.compile(r"^/v1/recoverable-jobs/claim$"), "recoverable_claim"),
    ("POST", re.compile(r"^/v1/recoverable-jobs/([^/]+)/ack$"), "recoverable_ack"),
    ("POST", re.compile(r"^/v1/recoverable-jobs/([^/]+)/refuse$"), "recoverable_refuse"),
    ("GET", re.compile(r"^/v1/recoverable-jobs/([^/]+)/result$"), "recoverable_result"),
    ("POST", re.compile(r"^/v1/heartbeats$"), "heartbeats_post"),
    ("POST", re.compile(r"^/v1/trust-chains$"), "trust_chains_post"),
    ("GET", re.compile(r"^/v1/trust-chains/latest$"), "trust_chains_latest"),
    ("POST", re.compile(r"^/v1/pairings/invites$"), "pairing_invites"),
    ("POST", re.compile(r"^/v1/pairings/redeem$"), "pairing_redeem"),
    ("GET", re.compile(r"^/v1/pairings/pending$"), "pairing_pending"),
    ("POST", re.compile(r"^/v1/pairings/([^/]+)/reviewed$"), "pairing_reviewed"),
    ("POST", re.compile(r"^/v1/devices$"), "devices_post"),
    ("GET", re.compile(r"^/v1/devices$"), "devices_get"),
)


def _operator_trace(error: Exception) -> str:
    """Keep only Hub function names and line numbers. Never format exception text or locals."""
    locations = []
    for frame, line in traceback.walk_tb(error.__traceback__):
        if frame.f_globals.get("__package__") == __package__:
            module = frame.f_globals["__name__"].rsplit(".", 1)[-1]
            locations.append(f"{module}.{frame.f_code.co_name}:{line}")
    return " -> ".join(locations[-12:]) or "unavailable"


class HubHandler(http.server.BaseHTTPRequestHandler):
    server_version = "MusterHub"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    @property
    def app(self) -> HubApp:
        return self.server.app  # type: ignore[attr-defined]

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def _dispatch(self, method: str) -> None:
        try:
            self._route(method)
        except ApiError as err:
            self._send_api_error(err)
        except DeliveryError as err:
            code = str(err)
            status = {
                "unknown_device": 404,
                "unknown_request": 404,
                "device_revoked": 403,
                "device_queue_full": 429,
                "queue_full": 503,
                "recoverable_capacity_exhausted": 503,
                "payload_too_large": 413,
            }.get(code, 409)
            self._send_api_error(ApiError(status, code))
        except PairingError as err:
            code = str(err)
            status = {"unauthorized": 401, "pairing_capacity": 429}.get(code, 409)
            self._send_api_error(ApiError(status, code))
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as error:  # noqa: BLE001 - handle failures at the HTTP boundary
            # Use server diagnostics only. Neither request logs nor clients receive this trace.
            logging.getLogger(__name__ + ".diagnostics").error(
                "Muster Hub request failed (%s) at %s", type(error).__name__, _operator_trace(error)
            )
            self._send_api_error(ApiError(500, "internal_error"))

    def _authorize(self, name: str, match: re.Match) -> bytes | None:
        """Operator bearer, scoped reading bearer or one-use invite on redemption."""
        if name == "healthz":
            return None
        values = self.headers.get_all("Authorization", [])
        if len(values) != 1:
            raise ApiError(401, "unauthorized")
        got = values[0].encode("utf-8")
        expected = "Bearer " + self.app.config.read_token
        operator = hmac.compare_digest(got, expected.encode("utf-8"))
        if operator and name != "pairing_redeem":
            return None
        for token, routes in (
            (self.app.config.pairing_token, PAIRING_SERVICE_ROUTES),
            (self.app.config.publisher_token, PUBLISHER_ROUTES),
        ):
            if token is not None and hmac.compare_digest(got, ("Bearer " + token).encode("utf-8")):
                if name in routes:
                    return None
                raise ApiError(401, "unauthorized")
        if (
            not operator
            and got.startswith(b"Bearer ")
            and name
            in {
                "pairing_redeem",
                "envelopes_get",
                "trust_chains_latest",
            }
        ):
            try:
                digest = _read_bearer_digest(got[7:].decode("ascii"))
            except ValueError:
                raise ApiError(401, "unauthorized") from None
            if name == "pairing_redeem":
                return digest
            device_id = self.app.db.read_binding_device(digest)
            if device_id is not None and (
                name == "trust_chains_latest" or match.group(1) == device_id
            ):
                return None
        raise ApiError(401, "unauthorized")

    def _route(self, method: str) -> None:
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)
        allowed: list[str] = []
        for route_method, pattern, name in ROUTES:
            match = pattern.match(path)
            if match is None:
                continue
            if route_method != method:
                allowed.append(route_method)
                continue
            invite_digest = self._authorize(name, match)
            self._handle(name, match, query, invite_digest)
            return
        if allowed:
            raise ApiError(405, "method_not_allowed", allow=sorted(set(allowed)))
        raise ApiError(404, "not_found")

    def _handle(
        self, name: str, match: re.Match, query: dict[str, list[str]], invite_digest: bytes | None
    ) -> None:
        app = self.app
        host = str(self.client_address[0])
        if name == "healthz":
            self._send_json(200, app.healthz())
        elif name == "envelopes_post":
            body = self._read_body()
            self._send_json(200, app.store_envelope(_q1(query, "to"), body, host))
        elif name == "envelopes_get":
            since = _parse_since(query)
            wait = _parse_wait(query)
            status, payload, headers = app.fetch_envelopes(
                match.group(1), since, wait, self.headers.get("If-None-Match"), host
            )
            headers.update(NO_STORE)
            if status == 304:
                self._send_empty(304, headers)
            else:
                self._send_json(status, payload, headers)
        elif name == "read_requests_post":
            payload = _json_object(self._read_body(), opaque_field="blob")
            self._send_json(200, app.add_read_request(payload, host))
        elif name == "jobs_post":
            payload = _json_object(self._read_body(), opaque_field="blob")
            self._send_json(200, app.add_job(payload, host))
        elif name == "jobs_next":
            executor_id = _q1(query, "executor-id")
            if executor_id is None:
                executor_id = _q1(query, "executor_id")
            wait = _parse_wait(query)
            self._send_json(200, app.next_job(executor_id, wait, host))
        elif name == "recoverable_post":
            payload = _json_object(self._read_body(), opaque_field="blob")
            self._send_json(200, app.add_recoverable_job(payload, host, self._result_read_digest()))
        elif name == "recoverable_claim":
            wait = _parse_wait(query)
            self._send_json(
                200, app.claim_recoverable_job(_json_object(self._read_body()), wait, host)
            )
        elif name == "recoverable_ack":
            payload = _json_object(self._read_body(), opaque_field="result_blob")
            self._send_json(200, app.acknowledge_recoverable_job(match.group(1), payload, host))
        elif name == "recoverable_refuse":
            payload = _json_object(self._read_body())
            self._send_json(200, app.refuse_recoverable_job(match.group(1), payload, host))
        elif name == "recoverable_result":
            self._send_json(
                200,
                app.fetch_recoverable_result(
                    match.group(1), _q1(query, "device-id"), self._result_read_digest()
                ),
                {"Cache-Control": "no-store"},
            )
        elif name == "heartbeats_post":
            payload = _json_object(self._read_body())
            self._send_json(200, app.add_heartbeat(payload))
        elif name == "trust_chains_post":
            body = self._read_body()
            self._send_json(200, app.store_trust_chain(body, host))
        elif name == "trust_chains_latest":
            status, payload, headers = app.latest_trust_chain(self.headers.get("If-None-Match"))
            headers.update(NO_STORE)
            if status == 304:
                self._send_empty(304, headers)
            else:
                self._send_json(status, payload, headers)
        elif name == "pairing_invites":
            body = self._read_body(maximum=PAIRING_BODY_BYTES)
            if body and _json_object(body, reject_duplicates=True) != {}:
                raise ApiError(400, "bad_pairing_invite")
            self._send_json(200, app.create_pairing_invite(), NO_STORE)
        elif name == "pairing_redeem":
            if invite_digest is None:
                raise ApiError(401, "unauthorized")
            body = self._read_body(maximum=PAIRING_BODY_BYTES)
            payload = _json_object(body, reject_duplicates=True)
            self._send_json(200, app.redeem_pairing(invite_digest, payload), NO_STORE)
        elif name == "pairing_pending":
            devices = [json.loads(record) for record in app.db.pending_pairings()]
            self._send_json(200, {"devices": devices}, NO_STORE)
        elif name == "pairing_reviewed":
            device_id = _required_device_id(match.group(1))
            if not app.db.mark_pairing_reviewed(device_id):
                raise ApiError(404, "unknown_pairing")
            self._send_json(200, {"ok": True, "deviceId": device_id}, NO_STORE)
        elif name == "devices_post":
            payload = _json_object(self._read_body())
            self._send_json(200, app.add_device(payload))
        elif name == "devices_get":
            self._send_json(200, app.list_devices())
        else:
            raise ApiError(404, "not_found")

    def _result_read_digest(self) -> bytes | None:
        values = self.headers.get_all(RESULT_TOKEN_HEADER, [])
        if len(values) != 1 or not RESULT_TOKEN_RE.fullmatch(values[0]):
            return None
        return hashlib.sha256(bytes.fromhex(values[0])).digest()

    def _read_body(self, *, maximum: int | None = None) -> bytes:
        if self.headers.get("Transfer-Encoding"):
            raise ApiError(400, "transfer_encoding_unsupported")
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise ApiError(411, "length_required")
        try:
            length = int(raw_length.strip())
        except ValueError:
            raise ApiError(400, "bad_content_length") from None
        if length < 0:
            raise ApiError(400, "bad_content_length")
        limit = self.app.config.max_body_bytes
        if length > (limit if maximum is None else min(limit, maximum)):
            self.close_connection = True
            raise ApiError(413, "payload_too_large")
        body = self.rfile.read(length) if length else b""
        if len(body) != length:
            self.close_connection = True
            raise ApiError(400, "short_body")
        return body

    def _send_json(
        self, status: int, payload: dict, extra_headers: dict[str, str] | None = None
    ) -> None:
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _send_empty(self, status: int, extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()

    def _send_api_error(self, err: ApiError) -> None:
        headers: dict[str, str] = {}
        if self.path.startswith(
            ("/v1/recoverable-jobs", "/v1/pairings/", "/v1/envelopes/", "/v1/trust-chains/")
        ):
            headers["Cache-Control"] = "no-store"
        if err.allow:
            headers["Allow"] = ", ".join(err.allow)
        try:
            self._send_json(err.status, {"error": err.code}, headers)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True


class HubServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler_class, app: HubApp):
        super().__init__(address, handler_class)
        self.app = app


def make_server(config, db: Database | None = None, *, bind_override=None) -> HubServer:
    """Build the server.  `bind_override` exists for tests on ephemeral
    ports; production always binds the configured address."""
    if bind_override is not None:
        address = (bind_override[0], bind_override[1])
    else:
        if config.bind_host is None or config.bind_port is None:
            raise ConfigError(
                "MUSTER_HUB_BIND and MUSTER_HUB_PORT are required to serve.\u00a0"
                "The hub refuses to guess an address."
            )
        address = (config.bind_host, config.bind_port)
    database = db if db is not None else Database(config.db_path)
    application = HubApp(config, database)
    return HubServer(address, HubHandler, application)
