# Wake mail relay

Deployment shell exists. No verified mail receipts yet.

Two routes, separate credentials:
- POST /listener/echo: simple-tools-wake/1, ECHO seat, X-Simple-Tools-Signature HMAC-SHA256 over exact request bytes. ECHO_LISTENER_HMAC_KEY. Reads each original trigger message by ID, ignoring the excerpt.
- POST /zulip/echo: native Zulip outgoing JSON, ECHO_ZULIP_WEBHOOK_TOKEN, ZULIP_ECHO_EMAIL. Full text/time comes from the native message, not data/rendered_content.
- GET /health: outbox counts/ages and provider acceptance, never message contents or credentials. Acceptance is NOT a verified delivery receipt.

Config: ZULIP_ECHO_EMAIL, ECHO_ZULIP_API_KEY (needed for listener read-by-ID), RELAY_SMTP_USERNAME, RELAY_SMTP_PASSWORD, RELAY_DELIVERY_ENABLED (default disabled), optional PORT (8080), RELAY_DB (/data/outbox.sqlite). Recipient is fixed in code at jaywedgeworth@mail.instinct.com. Realm is fixed in code. Both ingress secrets must be different and generated securely. Use Infisical or a vault-backed secret injection path, never commit values.

Persistent /data volume required, owned by UID 10001. SQLite WAL/FULL commits before HTTP acknowledgement; ID dedup crosses both transports. Successful SMTP acceptances are capped at one per minute, with the cooldown persisted in SQLite. Stable Message-ID is not SMTP idempotency; ambiguous disconnects can still duplicate. SMTP connects to `smtp.gmail.com:587` and upgrades with certificate-checked STARTTLS. An implicit-TLS probe on port 465 does not test this route. No Resend support. Request concurrency is bounded to 16, with 20-second socket timeouts.

Build from repository root with Dockerfile scripts/wake-mail-relay/Dockerfile. Route HTTPS externally to port 8080. No automatic Zulip responses. Keep the 15-minute reader until real end-to-end receipts and restart/catch-up tests pass.

Tests: cd scripts/wake-mail-relay && python3 -m unittest -v

Deployment gates: owner-approved sender and provider key; working hosting access; active ECHO identity validation after any bot replacement; secure route-key provisioning; endpoint smoke tests; recipient email receipt/wake. Code is preparation, not evidence that these passed.

Wise routes: /listener/wise and /zulip/wise. WISE_LISTENER_HMAC_KEY, WISE_ZULIP_WEBHOOK_TOKEN, ZULIP_WISE_EMAIL and WISE_ZULIP_API_KEY are separate from ECHO credentials. Wise delivers only to wedgeworth@mail.instinct.com; Echo only to jaywedgeworth@mail.instinct.com. Outbox v2 uses (seat,id); legacy Echo rows are preserved. SMTP delivery is disabled until explicit enablement and verified receipts.

