# Muster Push Relay

One-purpose, stdlib-only APNs push relay (`docs/muster-ios/design.md` §2, Push Notifications).

## Contract

The relay accepts only two fixed shapes from the Muster Hub and refuses every unknown key or caller-supplied alert string:

1. `POST /v1/push/alert`: accepts `{device_id, device_token, sealed_event_b64, priority}` (`sealed_event_b64` <= 4,096 decoded bytes; `priority` in `{5, 10}`).  Emits fixed APNs alert `Muster` / `Muster has an update` with `mutable-content: 1`, `content-available: 1`, and the opaque `muster_event` blob for the Notification Service Extension.
2. `POST /v1/push/live-activity`: accepts `{activity_token, stage, at}` (`stage` in `{queued, planning, awaitingApproval, running}`).  Emits `apns-push-type: liveactivity`, `event: "update"` only, no `alert`, and no `stale-date`.

## Runtime Safety

- No APNs credentials live in the repository; the default sender fails closed (`503 apns_not_configured`).
- Runs as non-root (`65532:65532`) with a read-only root filesystem and zero third-party dependencies.
- Audit rows log only hashed target prefixes and outcomes, never device tokens or sealed blobs.
