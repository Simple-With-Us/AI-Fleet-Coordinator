# Muster Hub

**Not deployed.** Nothing in this package deploys, runs persistently, contacts any host or reads any secret store.  It is the built, tested relay for the Muster iPhone/iPad companion (AFC-956), kept ready for its milestone.  The deployment notes below are design notes, not a runbook.

## What This Is

The Muster Hub is the one internet-facing service the phone talks to (docs/muster-ios/design.md, section 2, Components 1).  It stores and relays sealed messages and the chain of signed trust lists, routes read requests and jobs, and records publisher heartbeats.  The design treats the hub as hostile: every blob it holds is opaque to it, and it never verifies a signature itself — the consumers do.

The code enforces that posture:

- **Blob opacity.** Envelope blobs, read-request blobs, job blobs and trust-list chains are stored and returned byte-identical.  The hub decodes the transport base64 and nothing else;  it never parses, interprets or indexes blob contents.
- **No signature checks.** The hub never verifies device, publisher, executor or owner signatures.  Verification belongs to Muster, `muster-pub`, `muster-exec` and the helper.
- **Minimal metadata.** The hub stores only what routing needs: device ids, executor ids, cursors, timestamps and heartbeat last-seens.
- **Audit rows carry the design's seven fields and nothing more** (Hub Audit Rows below).

Stdlib Python 3.10+ only;  no third-party dependencies.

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
| `MUSTER_HUB_READ_TOKEN` | Always | Bearer token every route except `/healthz` demands.  The deployment injects it from Infisical; the repo holds no value. |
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
python3 -m unittest discover -s scripts/muster_hub/tests -t .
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

Read requests and server jobs share one pull queue, differentiated by class (`read request`, `read job`, `change job`) and addressed to an executor id.  `GET /v1/jobs/next` claims exactly one job per call, oldest first, and marks it claimed;  this build has no hub-side completion endpoint.  Replay protection and job state live inside the sealed blobs and in the executors' own ledgers, which is where the design puts them.

## Hub Audit Rows

Exactly the design's fields: time, device id, request or job id, host, class (read request | read job | change job | trust list), state, and durations.  Never an action, a target, a plan or a result.  `muster_hub/audit.py` validates every row against that contract and refuses anything else, and the schema itself carries only those seven columns.  Envelope movements, heartbeats, device registrations and health checks are deliberately not audited: the audit exists for Action History's request, job and trust rows, and the less the hostile hub stores about sealed traffic, the better.

States: `queued` and `claimed` for requests and jobs, `stored` for trust lists, `refused` reserved for refusals that carry an id.

## Devices, Pairing And Revocation

Device ids follow the design's shape: `d-` followed by 24 lowercase hex characters (the spec's `deviceId` contract, the first 24 hex of the approval key's DER).  Rows carry the id, the public key fingerprint, `added_at` and a `revoked` flag.  Revocation has no HTTP endpoint in this build: it is an operator action on the volume (`muster_hub.db.Database.set_device_revoked`), because revocation belongs to the trust-list machinery, not to the reachable surface.  A revoked device can neither store nor fetch envelopes and is refused with 403.

## Decisions (ambiguities resolved fail-closed)

- **Read-request delivery.** The endpoint list has no read-request fetch, so read requests ride the same pull queue as jobs, addressed to the publisher's executor id.  Any other reading left them permanently undeliverable.
- **Claims are final.** With no completion endpoint in the list, a claim is final at the hub.  Executors deduplicate by the nonces inside the sealed blobs, where the design puts replay protection.
- **Recipients must exist.** Envelope store and fetch refuse unknown and revoked devices instead of storing into the void.
- **Device id format enforced.** `d-` plus 24 hex, per the spec;  anything else is a 400.
- **The long-poll ceiling can be lowered, never raised.** `MUSTER_HUB_WAIT_CAP_SECONDS` is capped at 25, so no deployment can quietly widen the wait surface.
- **No default address and no default database.** An unset `MUSTER_HUB_BIND` (serve) or `MUSTER_HUB_DB` (both commands) is a refusal, not a guess.
- **Envelope traffic is not audited.** The design's audit classes name only read requests, read jobs, change jobs and trust lists.  Storing less metadata about sealed traffic is the hostile-hub posture working as intended.
