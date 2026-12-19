"""Unprivileged server executor runtime (`muster-exec`, design section 2 component 5).

Polls opt-in recoverable jobs from a `HubTransport`, opens sealed job envelopes using
the executor's P-256 agreement key after verifying `/etc/muster` and the stored trust
list, routes approval-bearing mutations through `DeliveryLedger.execute_once` and an
injected `fleet-ops-control.py --from-muster` runner, seals the helper's signed answer
back to the requesting device's reading key, and acknowledges through the Hub.

Default-off: makes no SSH calls, binds no sockets, and installs no units on its own.
"""

from __future__ import annotations

import calendar
import contextlib
import datetime
import hashlib
import json
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives.asymmetric import ec

from . import hub_transport, muster_delivery, muster_pub, muster_trust_files

EXEC_REQUEST_CONTRACT = "muster-exec-request/1"
EXEC_REQUEST_INFO = b"muster-exec-request/1"
EXEC_ANSWER_CONTRACT = "muster-exec-answer/1"
EXEC_ANSWER_INFO = b"muster-exec-answer/1"

# Helper refusals that provably ran before spending the approval nonce and permit
# retrying the exact same signed approval within its window (spec section 12/15).
_RETRYABLE_REFUSAL_CODES = frozenset(
    ("action_busy", "clock_unsynced", "rate_limited", "trust_list_changed")
)

HelperRunner = Callable[[str, bytes], bytes]


def _parse_iso_utc(text: str) -> int:
    if not isinstance(text, str) or not muster_pub.TIME_RE.fullmatch(text):
        raise ValueError("invalid UTC timestamp")
    dt = datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    return int(calendar.timegm(dt.timetuple()))


def seal_exec_request(
    *,
    device_id: str,
    executor_agreement_public_key: ec.EllipticCurvePublicKey,
    command: str,
    stdin_doc: dict[str, Any],
    ephemeral_key: ec.EllipticCurvePrivateKey | None = None,
) -> bytes:
    """Seal a command + stdin JSON document to the server executor's agreement key."""
    if not muster_pub.DEVICE_ID_RE.fullmatch(device_id):
        raise ValueError("invalid device_id")
    plaintext = muster_pub.canonical_encode({"command": command, "stdin": stdin_doc})
    aad = (EXEC_REQUEST_CONTRACT + "\n" + device_id).encode("ascii")
    enc, ct = muster_pub.hpke_seal(
        executor_agreement_public_key,
        plaintext,
        aad,
        info=EXEC_REQUEST_INFO,
        ephemeral_key=ephemeral_key,
    )
    return muster_pub.canonical_encode(
        {
            "contract": EXEC_REQUEST_CONTRACT,
            "deviceId": device_id,
            "enc": muster_pub.b64url_encode(enc),
            "ct": muster_pub.b64url_encode(ct),
        }
    )


def open_exec_request(
    sealed_bytes: bytes,
    *,
    expected_device_id: str,
    executor_agreement_private_key: ec.EllipticCurvePrivateKey,
) -> tuple[str, dict[str, Any]] | None:
    """Open a sealed executor request; returns `(command, stdin_doc)` or None."""
    try:
        envelope = muster_pub.canonical_parse(sealed_bytes)
    except (muster_pub.CanonicalError, RecursionError):
        return None
    if (
        type(envelope) is not dict
        or set(envelope) != {"contract", "deviceId", "enc", "ct"}
        or envelope["contract"] != EXEC_REQUEST_CONTRACT
        or envelope["deviceId"] != expected_device_id
    ):
        return None
    try:
        enc = muster_pub.b64url_decode_strict(envelope["enc"])
        ct = muster_pub.b64url_decode_strict(envelope["ct"])
    except (ValueError, TypeError):
        return None
    aad = (EXEC_REQUEST_CONTRACT + "\n" + expected_device_id).encode("ascii")
    plaintext = muster_pub.hpke_open(
        executor_agreement_private_key, enc, ct, aad, info=EXEC_REQUEST_INFO
    )
    if plaintext is None:
        return None
    try:
        payload = muster_pub.canonical_parse(plaintext)
    except (muster_pub.CanonicalError, RecursionError):
        return None
    if (
        type(payload) is not dict
        or set(payload) != {"command", "stdin"}
        or type(payload["command"]) is not str
        or not payload["command"].strip()
        or type(payload["stdin"]) is not dict
    ):
        return None
    return payload["command"], payload["stdin"]


def seal_exec_answer(
    *,
    device_id: str,
    device_reading_public_key: ec.EllipticCurvePublicKey,
    answer_bytes: bytes,
    ephemeral_key: ec.EllipticCurvePrivateKey | None = None,
) -> bytes:
    """Seal a helper-signed answer back to the requesting device's reading key."""
    aad = (EXEC_ANSWER_CONTRACT + "\n" + device_id).encode("ascii")
    enc, ct = muster_pub.hpke_seal(
        device_reading_public_key,
        answer_bytes,
        aad,
        info=EXEC_ANSWER_INFO,
        ephemeral_key=ephemeral_key,
    )
    return muster_pub.canonical_encode(
        {
            "contract": EXEC_ANSWER_CONTRACT,
            "deviceId": device_id,
            "enc": muster_pub.b64url_encode(enc),
            "ct": muster_pub.b64url_encode(ct),
        }
    )


def open_exec_answer(
    sealed_bytes: bytes,
    *,
    device_id: str,
    device_reading_private_key: ec.EllipticCurvePrivateKey,
) -> bytes | None:
    """Open a sealed executor answer on the device side."""
    try:
        envelope = muster_pub.canonical_parse(sealed_bytes)
    except (muster_pub.CanonicalError, RecursionError):
        return None
    if (
        type(envelope) is not dict
        or set(envelope) != {"contract", "deviceId", "enc", "ct"}
        or envelope["contract"] != EXEC_ANSWER_CONTRACT
        or envelope["deviceId"] != device_id
    ):
        return None
    try:
        enc = muster_pub.b64url_decode_strict(envelope["enc"])
        ct = muster_pub.b64url_decode_strict(envelope["ct"])
    except (ValueError, TypeError):
        return None
    aad = (EXEC_ANSWER_CONTRACT + "\n" + device_id).encode("ascii")
    return muster_pub.hpke_open(device_reading_private_key, enc, ct, aad, info=EXEC_ANSWER_INFO)


@dataclass(frozen=True)
class ExecStepResult:
    status: str
    request_id: str | None = None
    device_id: str | None = None
    receipt_state: muster_delivery.ReceiptState | None = None


class MusterExecutor:
    """Processes opt-in recoverable jobs for the server helper `--from-muster`."""

    def __init__(
        self,
        *,
        executor_id: str,
        transport: hub_transport.HubTransport,
        ledger: muster_delivery.DeliveryLedger,
        etc_dir: str,
        stored_list_path: str,
        agreement_private_key: ec.EllipticCurvePrivateKey,
        helper_runner: HelperRunner,
        trust_root_uid: int = 0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.executor_id = executor_id
        self.transport = transport
        self.ledger = ledger
        self.etc_dir = etc_dir
        self.stored_list_path = stored_list_path
        self.agreement_private_key = agreement_private_key
        self.helper_runner = helper_runner
        self.trust_root_uid = trust_root_uid
        self.clock = clock

    def _load_authorized_device(self, device_id: str) -> dict[str, Any] | None:
        try:
            trust = muster_trust_files.read_trust_files(self.etc_dir, root_uid=self.trust_root_uid)
            stored = muster_pub.read_stored_list(self.stored_list_path)
        except (
            muster_trust_files.TrustFilesUnsafe,
            muster_pub.StateUnsafe,
            muster_pub.CanonicalError,
            OSError,
        ):
            return None
        if stored is None or stored["body"].get("closed"):
            return None
        version = stored["body"].get("version")
        if type(version) is not int or version < 1:
            return None
        assigned_key = muster_trust_files.history_key(trust.history, version)
        if assigned_key is None or stored["body"].get("ownerKey") != assigned_key:
            return None
        try:
            owner_key = muster_trust_files.load_p256(assigned_key)
            signed_msg = muster_pub.OWNER_PREFIX + muster_pub.canonical_encode(stored["body"])
            if not muster_pub.verify_signed(owner_key, stored["ownerSignature"], signed_msg):
                return None
        except (
            KeyError,
            ValueError,
            TypeError,
            muster_trust_files.TrustFilesUnsafe,
            muster_pub.CanonicalError,
        ):
            return None
        for device in stored["body"].get("devices") or []:
            if device.get("deviceId") == device_id:
                return device
        return None

    def _device_keys(self, device: dict[str, Any]) -> tuple[str, ec.EllipticCurvePublicKey] | None:
        try:
            approval_key = muster_trust_files.load_p256(device["approvalKey"])
            reading_key = muster_trust_files.load_p256(device["readingKey"])
            return muster_pub.key_fingerprint(approval_key), reading_key
        except (KeyError, ValueError, TypeError, muster_trust_files.TrustFilesUnsafe):
            return None

    def _classify_helper_answer(
        self, answer_bytes: bytes, *, device_id: str, reading_key: ec.EllipticCurvePublicKey
    ) -> muster_delivery.ExecutionResult:
        try:
            parsed = json.loads(answer_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return muster_delivery.ExecutionResult(outcome=muster_delivery.ExecutionOutcome.UNKNOWN)
        if not isinstance(parsed, dict):
            return muster_delivery.ExecutionResult(outcome=muster_delivery.ExecutionOutcome.UNKNOWN)
        kind = parsed.get("kind")
        body = parsed.get("body") if isinstance(parsed.get("body"), dict) else {}
        sealed = seal_exec_answer(
            device_id=device_id,
            device_reading_public_key=reading_key,
            answer_bytes=answer_bytes,
        )
        if kind == "result":
            outcome_word = body.get("outcome")
            if outcome_word in ("done", "submitted"):
                return muster_delivery.ExecutionResult(
                    outcome=muster_delivery.ExecutionOutcome.OK,
                    sealed_result=sealed,
                )
            if outcome_word == "failed":
                return muster_delivery.ExecutionResult(
                    outcome=muster_delivery.ExecutionOutcome.REFUSED,
                    sealed_result=sealed,
                )
            return muster_delivery.ExecutionResult(
                outcome=muster_delivery.ExecutionOutcome.UNKNOWN,
                sealed_result=sealed,
            )
        if kind == "refusal":
            error_code = body.get("errorCode")
            if error_code in _RETRYABLE_REFUSAL_CODES:
                return muster_delivery.ExecutionResult(
                    outcome=muster_delivery.ExecutionOutcome.RETRYABLE
                )
            return muster_delivery.ExecutionResult(
                outcome=muster_delivery.ExecutionOutcome.REFUSED,
                sealed_result=sealed,
            )
        return muster_delivery.ExecutionResult(
            outcome=muster_delivery.ExecutionOutcome.UNKNOWN,
            sealed_result=sealed,
        )

    def _extract_approval_binding(
        self, stdin_doc: dict[str, Any], *, issuer_fingerprint: str, device_id: str
    ) -> muster_delivery.VerifiedBinding | None:
        approval = stdin_doc.get("approval")
        if type(approval) is not dict:
            return None
        if approval.get("deviceId") != device_id:
            return None
        try:
            job_nonce = approval["jobNonce"]
            approval_nonce = approval["approvalNonce"]
            expires_at = _parse_iso_utc(approval["expiresAt"])
            approval_digest = hashlib.sha256(muster_pub.canonical_encode(approval)).hexdigest()
            return muster_delivery.VerifiedBinding(
                issuer=issuer_fingerprint,
                request_nonce=job_nonce,
                approval_nonce=approval_nonce,
                approval_digest=approval_digest,
                expires_at=expires_at,
            )
        except (KeyError, ValueError, TypeError, muster_pub.CanonicalError):
            return None

    def process_one(self, *, wait_seconds: float = 0.0) -> ExecStepResult | None:
        """Claim and handle at most one recoverable job from the Hub."""
        job = self.transport.claim_recoverable_job(self.executor_id, wait_seconds=wait_seconds)
        if job is None:
            return None

        request_id = job["request_id"]
        device_id = job["device_id"]
        claim_token = job["claim_token"]
        sealed_blob = job["blob_bytes"]

        device = self._load_authorized_device(device_id)
        if device is None:
            self.transport.refuse_recoverable_job(
                request_id=request_id,
                device_id=device_id,
                executor_id=self.executor_id,
                claim_token=claim_token,
            )
            return ExecStepResult(
                status="unauthorized_device", request_id=request_id, device_id=device_id
            )
        keys = self._device_keys(device)
        if keys is None:
            self.transport.refuse_recoverable_job(
                request_id=request_id,
                device_id=device_id,
                executor_id=self.executor_id,
                claim_token=claim_token,
            )
            return ExecStepResult(
                status="unauthorized_device", request_id=request_id, device_id=device_id
            )
        issuer_fingerprint, reading_key = keys

        opened = open_exec_request(
            sealed_blob,
            expected_device_id=device_id,
            executor_agreement_private_key=self.agreement_private_key,
        )
        if opened is None:
            self.transport.refuse_recoverable_job(
                request_id=request_id,
                device_id=device_id,
                executor_id=self.executor_id,
                claim_token=claim_token,
            )
            return ExecStepResult(
                status="refused_unreadable", request_id=request_id, device_id=device_id
            )

        command, stdin_doc = opened
        tokens = command.split()
        stdin_bytes = muster_pub.canonical_encode(stdin_doc)

        # Approval-bearing change/log runs go through DeliveryLedger for durable deduplication.
        if len(tokens) == 4 and tokens[3] == "--yes" and tokens[0] == "server":
            binding = self._extract_approval_binding(
                stdin_doc, issuer_fingerprint=issuer_fingerprint, device_id=device_id
            )
            if binding is None:
                self.transport.refuse_recoverable_job(
                    request_id=request_id,
                    device_id=device_id,
                    executor_id=self.executor_id,
                    claim_token=claim_token,
                )
                return ExecStepResult(
                    status="refused_unreadable", request_id=request_id, device_id=device_id
                )

            @contextlib.contextmanager
            def authorize(_binding: muster_delivery.VerifiedBinding) -> Iterator[bool]:
                current = self._load_authorized_device(device_id)
                if current is None:
                    yield False
                    return
                current_keys = self._device_keys(current)
                yield bool(current_keys and current_keys[0] == issuer_fingerprint)

            def execute() -> muster_delivery.ExecutionResult:
                answer_bytes = self.helper_runner(command, stdin_bytes)
                return self._classify_helper_answer(
                    answer_bytes, device_id=device_id, reading_key=reading_key
                )

            receipt = self.ledger.execute_once(binding, sealed_blob, authorize, execute)
            if receipt.state == muster_delivery.ReceiptState.AVAILABLE and receipt.sealed_result:
                self.transport.acknowledge_recoverable_job(
                    request_id=request_id,
                    device_id=device_id,
                    executor_id=self.executor_id,
                    claim_token=claim_token,
                    result_blob=receipt.sealed_result,
                )
                return ExecStepResult(
                    status="acknowledged",
                    request_id=request_id,
                    device_id=device_id,
                    receipt_state=receipt.state,
                )
            return ExecStepResult(
                status=receipt.state.value,
                request_id=request_id,
                device_id=device_id,
                receipt_state=receipt.state,
            )

        # Non-mutating plan/status/chain requests: forward directly to helper and seal answer.
        answer_bytes = self.helper_runner(command, stdin_bytes)
        sealed_answer = seal_exec_answer(
            device_id=device_id,
            device_reading_public_key=reading_key,
            answer_bytes=answer_bytes,
        )
        self.transport.acknowledge_recoverable_job(
            request_id=request_id,
            device_id=device_id,
            executor_id=self.executor_id,
            claim_token=claim_token,
            result_blob=sealed_answer,
        )
        return ExecStepResult(status="acknowledged", request_id=request_id, device_id=device_id)
