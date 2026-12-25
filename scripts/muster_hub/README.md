# Muster Hub

**Not deployed.** Nothing in this package deploys, runs persistently, contacts any host or reads any secret store.  It is the built, tested relay for the Muster iPhone/iPad companion (AFC-956), kept ready for its milestone.  The deployment notes below are design notes, not a runbook.

## What This Is

The Muster Hub is the one internet-facing service the phone talks to (docs/muster-ios/design.md, section 2, Components 1).  It stores and relays sealed messages and the chain of signed trust lists, routes read requests and jobs, and records publisher heartbeats.  The design treats the hub as hostile: every blob it holds is opaque to it, and it never verifies a signature itself — the consumers do.

The code enforces that posture:

- **Blob opacity.** Envelope blobs, read-request blobs, job blobs and trust-list chains are stored and returned byte-identical.  The hub decodes the transport base64 and nothing else;  it never parses, interprets or indexes blob contents.
- **No signature checks.** The hub never verifies device, publisher, executor or owner signatures.  Verification belongs to Muster, `muster-pub`, `muster-exec` and the helper.
- **Minimal metadata.** The hub stores routing metadata plus public enrollment records and digests of the enrollment credentials.  Readings stay sealed.
- **Audit rows carry the design's seven fields and nothing more** (Hub Audit Rows below).

Stdlib Python 3.10+ only.  The container uses Python 3.12.

## The Deployment Shape (design notes only)

- Its own Coolify application and hostname, behind Cloudflare.  No other app shares the container or the hostname.
- A non-root user, with a read-only root filesystem.
- Its own Coolify network, with no route to other containers.  The only mount is its own volume.
- SQLite in WAL mode on that volume, one process, one writer.  No Docker socket, no host mounts beyond the volume.
- Configuration reaches the process through its environment, fed from Infisical `/muster-hub` at deploy time.  The hub itself holds no secrets and makes no network calls of its own.

## Configuration (environment only)

| Variable | Required | Meaning |
| --- | --- | --- |
| `MUSTER_HUB_BIND` | For `serve` | Address to bind.  The hub refuses to start when it is unset. |
| `MUSTER_HUB_PORT` | For `serve` | TCP port, 1 to 65535. |
| `MUSTER_HUB_DB` | Always | Absolute path to the SQLite file on the volume.  Relative paths and `:memory:` are refused. |
| `MUSTER_HUB_READ_TOKEN` | Always | Operator and service bearer.  The deployment injects it from Infisical.  Phones use scoped device credentials. |
| `MUSTER_HUB_PAIRING_TOKEN` | For Mac pairing and publication | Distinct Mac bearer for invites, pending/reviewed enrollment, trust reads/writes and sealed envelope uploads. |
| `MUSTER_HUB_PUBLISHER_TOKEN` | For unattended server publication | Distinct bearer for trust reads, sealed envelope uploads and publisher heartbeats. |
| `MUSTER_HUB_MAX_BODY_BYTES` | No | Request body cap in bytes.  Default 4 MiB, hard ceiling 64 MiB. |
| `MUSTER_HUB_WAIT_CAP_SECONDS` | No | Long-poll ceiling in seconds.  Default 25.  A configured value may lower the ceiling, never raise it above 25. |

Fail closed: `serve` refuses to start unless `MUSTER_HUB_BIND` and `MUSTER_HUB_PORT` are set, and both commands refuse without `MUSTER_HUB_DB`.  Every refusal names the variable and the reason.

## Running It By Hand (tests and development only)

From the repository root:

```
MUSTER_HUB_DB=/path/on/a/volume/hub.sqlite3 python3 -m scripts.muster_hub init-db
MUSTER_HUB_BIND=127.0.0.1 MUSTER_HUB_PORT=8080 MUSTER_HUB_DB=/path/on/a/volume/hub.sqlite3 python3 -m scripts.muster_hub serve
```

The test suite:

```
cd scripts && python3 -m unittest discover -s muster_hub/tests -t .
```

Tests bind 127.0.0.1 on ephemeral ports only and use throwaway SQLite files;  they make no other network calls.

## The HTTP Surface

Responses are JSON;  refusals carry `{"error": "<stable code>"}` with a fitting status.

| Endpoint | What it does |
| --- | --- |
| `GET /healthz` | Liveness;  returns `{"ok": true}`. |  Open without the token.
| `POST /v1/envelopes?to=<device-id>` | Stores one opaque sealed envelope for a registered, unrevoked device.  Body: base64.  Never parsed. |
| `GET /v1/envelopes/<device-id>?since=<cursor>` | Fetches the device's waiting envelopes after the cursor.  Optional `wait=<seconds>` long-polls, capped at 25.  ETag supported. |
| `POST /v1/read-requests` | Enqueues one sealed read request for the Mac publisher.  JSON: `executor_id`, `blob` (base64), optional `device_id`. |
| `POST /v1/jobs` | Enqueues one server job, class `read job` or `change job`, addressed to an executor. |
| `GET /v1/jobs/next?executor-id=<id>` | Claims the oldest queued job for that executor (pull pattern).  Optional `wait=<seconds>`, same cap. |
| `POST /v1/heartbeats` | Records a publisher's last-seen.  JSON: `publisher_id`. |
| `POST /v1/trust-chains` | Stores one signed trust-list chain blob, opaque.  Body: base64.  Every version is kept. |
| `GET /v1/trust-chains/latest` | Returns the newest stored chain.  ETag supported. |
| `POST /v1/devices` | Adds a pairing row: `id` (`d-` plus 24 hex), `public_key_fingerprint`.  Duplicates refused with 409. |
| `GET /v1/devices` | Lists registry rows with their revoked flags. |

Refusal statuses: 400 bad input, 403 revoked device, 404 unknown device or missing chain, 405 wrong method, 409 duplicate device, 411 missing Content-Length, 413 oversized body, 500 internal error.

## Jobs, Read Requests And The Pull Queue

Legacy read requests and server jobs share one pull queue, differentiated by class (`read request`, `read job`, `change job`) and addressed to an executor id.  `GET /v1/jobs/next` claims exactly one job per call, oldest first, and marks it claimed.  Legacy claimants have no completion endpoint.  Replay protection and job state live inside the sealed blobs and in the executors' own ledgers.

## Recoverable Delivery

The opt-in `/v1/recoverable-jobs` queue uses a separate SQLite table.  Legacy submissions and claims stay in the legacy queue across schema upgrades.  Use these routes only with executors that durably deduplicate each signed request and can recover or replay a sealed result after restart.

| Route | Request And Response |
| --- | --- |
| `POST /v1/recoverable-jobs` | JSON `device_id`, `request_id`, `executor_id`, `class`, `blob` (sealed bytes as base64) and the separate `X-Muster-Result-Token` header.  Each client-generated `request_id` is 32 lowercase hex characters, unique for that device and transport submission.  Generate 32 independent random bytes per job with the operating system CSPRNG and send them as 64 lowercase hex characters in the header.  Save the original ciphertext, id and token before submitting so a lost response can be retried exactly.  A matching retry returns the same acknowledgment and creates no second job.  Changing the class, executor, ciphertext or token under that id returns `409 request_conflict`.  Reusing a token for a different request returns `409 result_token_reused`. |
| `POST /v1/recoverable-jobs/claim?wait=<seconds>` | JSON `executor_id`.  Returns `job: null` or the oldest available request, with its `request_id`, `device_id`, `class`, `blob`, `claim_token`, `created_at`, `claimed_at` and `lease_expires_at_ms` (Unix milliseconds).  One claim token is current at a time.  After 30 seconds the same request is eligible for another claim with a new token. |
| `POST /v1/recoverable-jobs/<request_id>/ack` | JSON `device_id`, `executor_id`, `claim_token`, `result_blob` (signed result sealed to the requesting device, as base64).  Stores the result and ends delivery in one durable transaction.  Retry with the same token and identical bytes after a lost response.  A replacement claim invalidates the old token (`409 claim_conflict`).  An acknowledgment using the current token can still land after its lease expires if no replacement claim has won.  An already stored result cannot be replaced (`409 result_conflict`). |
| `POST /v1/recoverable-jobs/<request_id>/refuse` | JSON `device_id`, `executor_id`, `claim_token` only.  Use the current claim to stop redelivery of a permanently unreadable envelope that cannot produce a signed result.  The same token can retry.  A stale token cannot stop a later claim and a refusal cannot replace a stored result.  Delivery becomes `cancelled` and the outcome remains unknown. |
| `GET /v1/recoverable-jobs/<request_id>/result?device-id=<device_id>` | Supply the original `X-Muster-Result-Token` header.  Returns `device_id`, `request_id`, and `delivery` (`pending`, `available`, `expired`, or `cancelled`).  `available` includes the original `result_blob` and `completed_at`.  `expired` includes only the completion time as transport metadata.  The caller can check with its saved id and token after a lost response.  Malformed identifiers and missing or incorrect capabilities get the same `404 unknown_request` as a missing request. |

Use refusal only for an envelope that cannot be authenticated or decoded with the correct keys.  Leave a transient verification failure pending.  If execution could have started, reconcile the original request in the executor ledger and return a signed result, including an unknown outcome when necessary.  Never use cancellation as proof of nonexecution.

Set `DeliveryLedger(hub_max_body_bytes=...)` to the Hub’s HTTP request limit.  The default permits 3,144,192 sealed result bytes after reserving 2 KiB for the acknowledgment metadata and allowing for base64 expansion.  A larger new result puts the request in quarantine.  An existing result above a reduced limit stays intact and returns `result_too_large` until the original bytes can be delivered.

Lease expiry can overlap an executor's work.  Verify the sealed request and record first acceptance of its verified identity durably under the executor's execution lock before any mutation can start.  On redelivery, return the previously recorded signed result or reconcile using the same acceptance record.  If the result is still ambiguous, return a signed unknown outcome under the executor's own protocol.  A fresh lease grants no new authority to execute the mutation.  Persist the final sealed result before acknowledgment so it can be posted again after restart.  The phone verifies that the response belongs to its original signed request and approval before displaying any outcome.  HTTP status, claim tokens and the Hub's `delivery` field prove only transport state.  The Hub stores and returns the signed ciphertext without parsing or verifying it, and its shared transport bearer does not authenticate device or executor identities.

A registered, active device is required to submit or fetch a result.  Local Hub revocation atomically cancels its pending and leased requests, and blocks further claims, acknowledgments and result reads for that device.  Re-enabling the row does not requeue cancelled requests.  A cancelled delivery does not establish whether an executor already acted.  Hosts still enforce signed trust-list revocation and approval expiry independently.

The Hub commits the queued, first claimed, reclaimed, stored and refused audit rows in the same SQLite transaction as the corresponding delivery change.  If an audit insert fails, that change rolls back.  Identical retries add no audit row.  Before decoding, JSON requests are capped at 32 container levels, 4,096 nodes, 256 characters per member name and 8,192 characters per scalar in the JSON text.  Each route’s top-level opaque base64 field uses the whole-request byte limit.

Pending delivery has a limit of 32 jobs and 16 MiB of sealed request bytes per registered device, and 256 jobs and 64 MiB Hub-wide.  Both queued and leased requests count.  Acknowledgment, permanent transport refusal or revocation releases pending capacity.  Exact retries still return the original submission acknowledgment at capacity, and conflicting retries still return `409 request_conflict`.  A new request past the device limit gets `429 device_queue_full`.  A new request past the Hub-wide limit gets `503 queue_full`.  The HTTP body limit also applies to every call.

Completed and cancelled requests release their request bodies.  The Hub retains up to 256 result bodies and 64 MiB total, preferring the newly acknowledged result and evicting older bodies when needed.  Permanent reservations retain the device and request id plus digests for deduplication and exact acknowledgment retries.  At 65,536 allocated records the Hub returns `503 recoverable_capacity_exhausted` for new requests and continues to accept matching retries.  An expired result stays expired on retry.  Schema version 3 preserves older reservations and blocks result reads for jobs that never established a capability.  The Hub persists only a SHA-256 digest of the result token and keeps it out of delivery responses and audit rows.

The shared bearer still permits callers to consume pending capacity using metadata for an active registered device.  The result capability protects result lookup.  The executor and requester still verify the signed request and result independently.

## Hub Audit Rows

Exactly the design's fields: time, device id, request or job id, host, class (read request | read job | change job | trust list), state, and durations.  Never an action, a target, a plan or a result.  `muster_hub/audit.py` validates every row against that contract and refuses anything else, and the schema itself carries only those seven columns.  Envelope movements, heartbeats, device registrations and health checks are deliberately not audited: the audit exists for Action History's request, job and trust rows, and the less the hostile hub stores about sealed traffic, the better.

States include `queued` and `claimed` for requests and jobs, `reclaimed` for a replacement recoverable lease, `stored` for a result or trust list, and `refused` for an identified refusal.

## Devices, Pairing And Revocation

The Mac uses the scoped pairing service bearer to create an invite with `POST /v1/pairings/invites` and `{}`.  The uncached response contains `pairingToken` (32 random bytes, unpadded base64url) and `expiresAt` (whole-second RFC 3339, ten minutes after issuance).  Use the invite in the QR alongside the HTTPS Hub URL and the owner's pinned key fingerprint.

The phone redeems with `POST /v1/pairings/redeem` and `Authorization: Bearer <pairingToken>`.  The JSON object contains `device` (`deviceId`, `name`, `approvalKey`, `requestKey`, `readingKey`, `notificationKey`) and `readTokenSHA256`.  Each public key is a canonical unpadded base64url P-256 SPKI.  `deviceId` is `d-` plus the first 24 lowercase hex digits of the SHA-256 of the approval key's DER.  The phone creates and saves its own independent 32 random byte credential, encoded as unpadded base64url.  Send the lowercase SHA-256 hex of those ASCII characters as `readTokenSHA256`.  The same request can be retried until the invite expires, including after a lost response.  A successful response contains only `ok` and `deviceId`.  Changed retries return 409.  The Hub stores only digests of the invite and read credential.

The owner fetches `GET /v1/pairings/pending` with the pairing service bearer.  Compare the full SHA-256 fingerprint of the ordered approval, request, reading and notification public keys, independently on the Mac and phone.  The exact fingerprint input is the ASCII prefix `muster-pairing-keys/1\n` followed by each canonical base64url key and a line feed, in that order.  Upon approval, publish the complete signed chain from genesis as the raw standard-base64 body of `POST /v1/trust-chains`.  The decoded canonical object is `{"chain":[...]}` or the same object with `"protocol":"muster-helper/1"`.  The phone independently verifies the pinned owner key, signed chain and all four enrolled device keys.  Once the owner has published the signed entry, `POST /v1/pairings/<deviceId>/reviewed` removes the record from the pending list.  This acknowledgment affects the pending list only.

The phone sends its saved read credential as the bearer for `GET /v1/trust-chains/latest` and its own `GET /v1/envelopes/<deviceId>`.  Neither route grants device, publisher or job authority.  Reading responses are uncached and support conditional GET.  Enrolled mailboxes retain up to 256 snapshots and 16 MiB per device.  A page contains up to 5 MiB of sealed bytes before base64 encoding, with the cursor of the final returned row.  When an offline phone falls behind retention, it receives the most recent retained history as it pages forward.  Transport supports up to 64 active scoped credentials.  Existing operator-bearer routes retain their legacy behavior.

Remove an enrolled phone from the owner-signed list as the trust rules allow.  The operator can also revoke its Hub transport registration using `muster_hub.db.Database.set_device_revoked` on the volume.  This invalidates the scoped bearer and clears its enrolled mailbox.  Re-enabling a legacy device row cannot restore an invalidated scoped bearer.  The Hub has no revocation HTTP route.

## Decisions (ambiguities resolved fail-closed)

- **Read-request delivery.** The endpoint list has no read-request fetch, so read requests ride the same pull queue as jobs, addressed to the publisher's executor id.  Any other reading left them permanently undeliverable.
- **Legacy claims are final.** Legacy callers keep their original claim behavior.  Recoverable delivery requires both the sender and executor to use the opt-in routes.
- **Recipients must exist.** Envelope store and fetch refuse unknown and revoked devices instead of storing into the void.
- **Device id format enforced.** `d-` plus 24 hex, per the spec;  anything else is a 400.
- **The long-poll ceiling can be lowered, never raised.** `MUSTER_HUB_WAIT_CAP_SECONDS` is capped at 25, so no deployment can quietly widen the wait surface.
- **No default address and no default database.** An unset `MUSTER_HUB_BIND` (serve) or `MUSTER_HUB_DB` (both commands) is a refusal, not a guess.
- **Envelope traffic is not audited.** The design's audit classes name only read requests, read jobs, change jobs and trust lists.  Storing less metadata about sealed traffic is the hostile-hub posture working as intended.
