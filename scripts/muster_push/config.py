"""Fail-closed configuration loader for `scripts/muster_push`."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

_TOPIC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{1,126}[A-Za-z0-9]$")


@dataclass(frozen=True)
class PushRelayConfig:
    bind_host: str
    port: int
    hub_bearer_token: str
    apns_topic: str
    rate_limit_per_minute: int = 30
    max_body_bytes: int = 8_192
    audit_log_path: str | None = None

    def __post_init__(self) -> None:
        if not self.bind_host or not self.bind_host.strip():
            raise ValueError("bind_host must be non-empty")
        if not (0 <= self.port <= 65_535):
            raise ValueError("port must be in 0..65535")
        if not self.hub_bearer_token or len(self.hub_bearer_token.strip()) < 16:
            raise ValueError("hub_bearer_token must be at least 16 characters")
        if not _TOPIC_RE.fullmatch(self.apns_topic):
            raise ValueError("apns_topic must be a valid reverse-DNS bundle identifier")
        if not (1 <= self.rate_limit_per_minute <= 300):
            raise ValueError("rate_limit_per_minute must be in 1..300")
        if not (1_024 <= self.max_body_bytes <= 16_384):
            raise ValueError("max_body_bytes must be in 1024..16384")


def _parse_int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip(), 10)
    except ValueError as exc:
        raise ValueError(f"{key} must be an integer") from exc


def load_config_from_env(env: Mapping[str, str] | None = None) -> PushRelayConfig:
    """Load push-relay configuration strictly from the provided environment mapping."""
    source = os.environ if env is None else env
    hub_token = (source.get("MUSTER_PUSH_HUB_TOKEN") or "").strip()
    apns_topic = (source.get("MUSTER_PUSH_APNS_TOPIC") or "").strip()
    if not hub_token:
        raise ValueError("MUSTER_PUSH_HUB_TOKEN is required")
    if not apns_topic:
        raise ValueError("MUSTER_PUSH_APNS_TOPIC is required")
    audit_raw = (source.get("MUSTER_PUSH_AUDIT_PATH") or "").strip()
    port = _parse_int(source, "MUSTER_PUSH_PORT", 8_091)
    if not (1 <= port <= 65_535):
        raise ValueError("MUSTER_PUSH_PORT must be in 1..65535")
    return PushRelayConfig(
        bind_host=(source.get("MUSTER_PUSH_BIND") or "127.0.0.1").strip(),
        port=port,
        hub_bearer_token=hub_token,
        apns_topic=apns_topic,
        rate_limit_per_minute=_parse_int(source, "MUSTER_PUSH_RATE_PER_MINUTE", 30),
        max_body_bytes=_parse_int(source, "MUSTER_PUSH_MAX_BODY_BYTES", 8_192),
        audit_log_path=audit_raw or None,
    )
