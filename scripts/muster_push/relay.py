"""Core push relay service with per-target rate limiting, APNs sender abstraction, and audit."""

from __future__ import annotations

import collections
import datetime
import hashlib
import json
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from .config import PushRelayConfig
from .shapes import (
    AlertPushRequest,
    APNsMessage,
    LiveActivityUpdateRequest,
    build_alert_apns_message,
    build_live_activity_apns_message,
    parse_alert_request,
    parse_live_activity_request,
)


@dataclass(frozen=True)
class APNsDeliveryResult:
    accepted: bool
    status_code: int
    reason: str | None = None
    apns_id: str | None = None


class APNsSender(Protocol):
    """Injectable transport that delivers one fixed-shape `APNsMessage` to Apple Push."""

    def send(self, message: APNsMessage) -> APNsDeliveryResult: ...


class DisabledAPNsSender:
    """Default fail-closed sender used when no live APNs credentials are configured."""

    def send(self, message: APNsMessage) -> APNsDeliveryResult:
        _ = message
        return APNsDeliveryResult(
            accepted=False,
            status_code=503,
            reason="apns_not_configured",
        )


class RateLimitExceeded(Exception):
    """Raised when a target exceeds the per-minute push budget."""


class _SlidingWindowLimiter:
    def __init__(self, *, max_per_minute: int, clock: Callable[[], float]) -> None:
        self._max_per_minute = max_per_minute
        self._clock = clock
        self._lock = threading.Lock()
        self._windows: dict[str, collections.deque[float]] = {}

    def check_and_record(self, key: str) -> None:
        now = self._clock()
        cutoff = now - 60.0
        with self._lock:
            bucket = self._windows.setdefault(key, collections.deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self._max_per_minute:
                raise RateLimitExceeded()
            bucket.append(now)
            # Evict stale empty buckets periodically to keep memory bounded.
            if len(self._windows) > 4_096:
                stale = [k for k, q in self._windows.items() if not q or q[-1] <= cutoff]
                for k in stale:
                    del self._windows[k]


class PushRelayService:
    """Coordinates validation, rate limiting, fixed-shape APNs dispatch, and redacted audit."""

    def __init__(
        self,
        config: PushRelayConfig,
        *,
        sender: APNsSender | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self._sender: APNsSender = sender if sender is not None else DisabledAPNsSender()
        self._limiter = _SlidingWindowLimiter(
            max_per_minute=config.rate_limit_per_minute,
            clock=clock,
        )
        self._wall_clock = wall_clock
        self._audit_lock = threading.Lock()

    def handle_alert(self, payload: object) -> APNsDeliveryResult:
        req: AlertPushRequest = parse_alert_request(payload)
        target_hash = hashlib.sha256(req.device_id.encode("ascii")).hexdigest()[:16]
        self._limiter.check_and_record(f"alert:{req.device_id}")
        message = build_alert_apns_message(req, apns_topic=self.config.apns_topic)
        result = self._sender.send(message)
        self._write_audit(
            shape="alert",
            target_hash=target_hash,
            priority=req.priority,
            stage=None,
            result=result,
        )
        return result

    def handle_live_activity(self, payload: object) -> APNsDeliveryResult:
        req: LiveActivityUpdateRequest = parse_live_activity_request(payload)
        target_hash = hashlib.sha256(req.activity_token.encode("ascii")).hexdigest()[:16]
        self._limiter.check_and_record(f"live:{target_hash}")
        message = build_live_activity_apns_message(req, apns_topic=self.config.apns_topic)
        result = self._sender.send(message)
        self._write_audit(
            shape="live_activity",
            target_hash=target_hash,
            priority=10,
            stage=req.stage,
            result=result,
        )
        return result

    def _write_audit(
        self,
        *,
        shape: str,
        target_hash: str,
        priority: int,
        stage: str | None,
        result: APNsDeliveryResult,
    ) -> None:
        path = self.config.audit_log_path
        if not path:
            return
        now = datetime.datetime.fromtimestamp(
            self._wall_clock(),
            tz=datetime.timezone.utc,  # noqa: UP017
        )
        row = {
            "at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "shape": shape,
            "targetHash": target_hash,
            "priority": priority,
            "stage": stage,
            "accepted": result.accepted,
            "statusCode": result.status_code,
            "reason": result.reason,
        }
        line = (json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        with self._audit_lock:
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
            fd = os.open(path, flags, 0o600)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)
