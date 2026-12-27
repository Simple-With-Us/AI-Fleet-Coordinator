"""Fixed-shape APNs push relay for Muster iOS (design section 2, Milestone 4).

Accepts only two tightly validated shapes from the Muster Hub:
1. Alert push: fixed generic title/body (`Muster` / `Muster has an update`),
   `mutable-content: 1`, `content-available: 1`, and one opaque sealed event blob (<= 4 KiB).
2. Live Activity update: `event: "update"` only, `content-state` with exactly `stage`
   (`queued`, `planning`, `awaitingApproval`, `running`) and `at` timestamp; no `alert`.
"""

from .config import PushRelayConfig, load_config_from_env
from .relay import APNsDeliveryResult, APNsSender, DisabledAPNsSender, PushRelayService
from .shapes import (
    ALLOWED_ALERT_PRIORITIES,
    ALLOWED_LIVE_ACTIVITY_STAGES,
    FIXED_ALERT_BODY,
    FIXED_ALERT_TITLE,
    MAX_SEALED_EVENT_BYTES,
    AlertPushRequest,
    LiveActivityUpdateRequest,
    ShapeValidationError,
    build_alert_apns_message,
    build_live_activity_apns_message,
    parse_alert_request,
    parse_live_activity_request,
)

__all__ = [
    "ALLOWED_ALERT_PRIORITIES",
    "ALLOWED_LIVE_ACTIVITY_STAGES",
    "FIXED_ALERT_BODY",
    "FIXED_ALERT_TITLE",
    "MAX_SEALED_EVENT_BYTES",
    "APNsDeliveryResult",
    "APNsSender",
    "AlertPushRequest",
    "DisabledAPNsSender",
    "LiveActivityUpdateRequest",
    "PushRelayConfig",
    "PushRelayService",
    "ShapeValidationError",
    "build_alert_apns_message",
    "build_live_activity_apns_message",
    "load_config_from_env",
    "parse_alert_request",
    "parse_live_activity_request",
]
