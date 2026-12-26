# INFISICAL.md — Sole Source of Truth for AI-Fleet-Coordinator

Owner directive (2026-10-03): **Infisical is the sole source of truth** for this app's
secrets, env variables, and tunable settings knobs.  Per-user settings stay in the app's
own store and never go in Infisical.

- Infisical project: **AI Fleet Coordinator** (`9bf7417a-fbbb-42ca-870c-2b45207233f5`), jays-services org.  **`prod` is the only environment** (owner decision 2026-10-10, new projects delete the default dev and staging at creation):  the service reads and writes prod, `INFISICAL_ENVIRONMENT` defaults to `prod`, and any other slug is refused.
- Fleet knobs for the short-lived open-loops jobs (LaunchAgents, hooks, CLIs):  `scripts/fleet_knobs/`, documented in "Fleet knobs" below.
- Migrated surface (this PR): `scripts/fleet-recall-service/server.py` — the fleet's shared vector memory HTTP front (the deployable Python service with the admin surface).  Settings module: `scripts/fleet_rag/infisical_settings.py` (stdlib only).
- Credential:  the service's own scoped Infisical service token, bound as `INFISICAL_TOKEN` (read) and, for admin saves, `INFISICAL_WRITE_TOKEN` (write), under the Service Tokens Only rule below.  `infisical_settings.py` accepts only those two explicit bindings, checks the `st.` shape and uses the token as the bearer directly:  it does no universal-auth login and reads no `INFISICAL_AUTOMATION_*` or `INFISICAL_SHARED_*` name and no handoff file.  With no token configured, managed keys fall back to the process environment and the service keeps its old env-only behavior.

## Service Tokens Only

Owner rule, Nov 11, 2026.  Infisical is the sole source of truth for every secret and for non-secret settings knobs and variables.  Nothing is stored in env files, Coolify, Cloudflare, GitHub Actions or anywhere else, except where truly necessary, and then it is synced from Infisical and never hand-set.  The one bootstrap service token a host needs to reach Infisical is the standing exception.  Apps, tools, scripts and services use scoped Infisical service tokens exclusively, and Infisical automation or machine identities (universal auth, a client id and client secret) are retired:  never create, store, bind or document one as a current credential.  Each token is one narrow grant (one project, environment and folder, read-only unless a write is proven necessary, with a recorded finite or explicitly non-expiring lifetime) and is logged on the service-tokens tab of the Google Sheets fleet references workbook.  Agents may mint service tokens with the Infisical CLI themselves, following the `service-tokens` skill, and the value is never printed or written anywhere but its consumer's own store.  No runtime path in this repo logs in with a machine identity.  Every consumer reaches Infisical with its own scoped service token:  there is no shared reader, no bootstrap entrypoint and no machine identity.  The universal-auth login in `scripts/simple_tools/zulip.py` was already deleted (AFC-711).  The shared automation identity is revoked only after no host still holds it.  `scripts/fleet_infisical.py` and `scripts/fleet_rag/infisical_settings.py` accept only an explicit service-token binding.

**Token Lifetimes And Rotation Destinations (owner, November 21, 2026).**  A service token for a specific scoped purpose may expire or be non-expiring.  Use the owner's authorized Infisical CLI account to issue it and verify the actual grant metadata before installing it.  In the Fleet References Google Sheet, tab `Infisical Service Tokens`, record the actual expiration or `Never`, exact scope and permissions, purpose, owner, status, verification evidence and every actual consumer use.  `Runtime consumer` identifies each host, service or job and binding name; `Secure storage reference` identifies its corresponding protected store or synced destination so every location needing a rotated token is known.  Record nonsecret references only, never token values.  Missing or unverified expiry is unknown, not non-expiring.  An existing grant with a specifically approved finite lifetime keeps that limit until its own replacement is authorized and verified; this policy does not silently extend, rebind or rotate it.

**Infisical is the only source, and the environment holds no copy (owner ruling, November 22, 2026).**  Every secret and every variable resolves from Infisical; the environment is never a source, and an environment copy of a secret is a defect, not a fallback.  This withdraws OPS-1101 Option 2, the option that allowed a consumer's own copy as a second source, and it makes the OPS-1102 conformance sweep mandatory rather than optional.  The bootstrap exception survives unchanged:  a host binds one scoped read-only service token to reach Infisical, and that binding is a reader, not a copy of a value; a reader resolves the store first and never falls back to the environment.  The ordering is a hard sequence:  provision each host's store with the consumer's own account first, then remove the environment fallback, so no host is ever left without a source.  Code that reads a secret or a variable from the environment, as a first or a second source, is a real defect to fix in the PR that touches it, and the fix names the conformance site it closes.  The fleet-wide conformance sweep is tracked in Linear OPS-1102, and the rule was posted to Zulip #Policy.

## Key inventory

| Key | Kind | Status |
|---|---|---|
| `QDRANT_URL` | env config | set in prod |
| `QDRANT_API_KEY` | secret | **to be filled by admin** |
| `QDRANT_FLEET_COLLECTION` | env config | set in prod |
| `TEI_URL` | env config | set in prod |
| `TEI_API_KEY` | secret | **to be filled by admin** |
| `QDRANT_READONLY_API_KEY` | secret (optional) | **to be filled by admin** |
| `TEI_EMBED_MODEL` | env config | set in prod |
| `RECALL_API_TOKEN` | secret | **to be filled by admin** (required; the service refuses to start without it) |
| `RECALL_ADMIN_TOKEN` | secret | **to be filled by admin** (the admin settings surface answers 403 until it is set) |
| `RECALL_OWNER_TOKEN` | secret | **to be filled by admin** (OWNER recall mutations answer 403 until it is set; the shared seat bearer never proves OWNER) |
| `RECALL_SOCKET_TIMEOUT` | tunable knob | set in prod |
| `RECALL_SEARCH_CACHE_SIZE` | tunable knob | optional; default 256 entries when unset |
| `RECALL_SEARCH_CACHE_TTL_SECONDS` | tunable knob | optional; default 600 seconds (10 minutes) when unset |
| `SETTINGS_REFRESH_SECONDS` | tunable knob | set in prod (controls the background refresh cadence) |
| `HOST`, `PORT` | env config | managed keys; currently supplied by the container env |

Secret values are NEVER invented, guessed, or copied from anywhere: the six secret keys above are not yet created in the project and are documented here as "to be filled by admin".  (The Infisical CLI rejects empty values, so they cannot exist as empty placeholders.)

## Interactive Fleet Tools bearer

`simple-git --interactive-infisical whoami` opts into a terminal-only route. It uses the OS account's
private `~/.config/fleet-cli/interactive-seat` assignment (one canonical uppercase seat, never a CLI
seat picker) and the recorded Fleet-OPS project ID. Provision each seat separately, with only one
`SIMPLE_TOOLS_BEARER` in Fleet-OPS `prod` `/fleet-tools-interactive/<lowercase-seat>` and only one
finite, read-only, exact-folder service grant. The scoped bootstrap account name is
`fleet-tools-interactive-<lowercase-seat>`. On Mac use the login Keychain with no file fallback; on
Linux use the existing private scoped token store. Never put an agent bearer into a service or
scheduled task. The CLI will refuse an absent or invalid assignment, scope, named secret, terminal or
server identity. It never reads a local bearer or prompts for one in this mode, and refuses to run
with an inherited bearer. Commands without the flag retain their current behavior. No namespace, grant or host setup is
created by the CLI. When staging rollouts, regenerate the managed `simple-git` wrapper before using
this mode if an older wrapper invokes the local seat helper unconditionally.

## Git Relay Outcome Capacity

This nonsecret startup policy belongs to **Fleet-OPS**, `prod`, in the relay's existing App-source folder, normally `/github-apps`.  The relay reads it through the same configured Source and protected credential binding as its App keys, using the folder-proven `verified_secret` method.  It does not read an environment override, use another source or acquire a new grant.

| Key | Folder | Kind And Consumer |
| --- | --- | --- |
| `GIT_RELAY_OUTCOMES_MAX_ENTRIES` | Existing App-source folder, normally `/github-apps` | Nonsecret relay outcome capacity; canonical decimal integer from 5,000 through 50,000; intended production value `20000` |

Provision the setting in the service's actual configured folder and verify an own-source cold read before starting App-enabled source that requires it.  A missing, unreadable or invalid setting stops startup before legacy-state adoption or outcome-store loading.  Source and test changes alone do not prove that the setting exists or that a runtime was activated.

The capacity is loaded once per process.  Raising it preserves the same outcome path, successful replay records for their complete 24-hour window, and every pending or unknown outcome.  Lowering it does not evict protected records; a full store still refuses fresh writes.  The auth-free `OutcomeStore` library default remains 5,000, and explicit `GIT_RELAY_APP_MINT=0` retains that default without constructing an App Source or adding authentication.

## Muster Server Resource Policy

This control plane uses the **Fleet-OPS** project, separate from the recall service settings above.  The existing `CODING_RAM_POLICY` remains authoritative for the complete resource policy; the controller loads and refreshes it, and the broker saves only one allowlisted field against a reviewed full-policy revision.

| Key | Folder | Kind And Consumer |
| --- | --- | --- |
| `CODING_RAM_POLICY` | `/coding-memory` | Nonsecret complete policy, including shared CPU cores and weight, pressure and critical RAM budgets, host reserve and idle-memory borrowing |
| `CODING_RESOURCE_WRITE_TOKEN` | `/` | Secret dedicated broker service token, read/write scope only `prod:/coding-memory`; created Nov 3, 2026 with a 90-day lifetime, rotate before Feb 1, 2027 |
| `MUSTER_OPS_SSH_PRIVATE_KEY` | `/` | Secret source of truth for the dedicated owner-control SSH key; the server binds its public key to the restricted forced command |

The controller keeps its separate existing read-only systemd credential.  The broker requires its private dedicated writer binding and never falls back to a general automation or Coolify credential.  Values are never placed in public source or command arguments; deployment copies use private files or standard input.

See [Muster Resource Controls](docs/muster-resource-controls.md) for validation, receipt status, concurrent-writer limits and guarded rollback.

## Muster Release (Sparkle)

`.github/workflows/muster-release.yml` signs every Muster update with Muster's own EdDSA key.  Each folder is read in CI through its own read-only service token (`muster/docs/AUTO-UPDATE.md`, Secrets and Keys).

| Key | Folder | Kind And Consumer |
| --- | --- | --- |
| `MUSTER_SPARKLE_ED_PRIVATE_KEY` | `/muster-sparkle` | Secret Sparkle EdDSA private key (base64 32-byte seed);  read by the release job with `INFISICAL_MUSTER_SPARKLE_READ_TOKEN` |
| `INFISICAL_MAC_CERTS_READ_TOKEN`, `INFISICAL_ASC_READ_TOKEN`, `INFISICAL_MUSTER_SPARKLE_READ_TOKEN` | `/github-actions` | Secret service tokens (`muster-ci-mac-certs-read`, `muster-ci-asc-read`, `muster-ci-sparkle-read`), read-only, expire May 5, 2027;  the secret sync `ai-fleet-coordinator-gh-actions` copies them to this repository's Actions secrets |

## Hosted Simple-Tools: Cursor Cloud

The CURSOR seat uses the existing `cursor-bot@simplewithus.zulipchat.com` member
bot.  Its credential pair belongs in this project, `prod`, folder `/zulip`,
separately from the recall-service settings cache and the generated fleet-knobs
inventory below.  Store or update the source of truth in Infisical first, then
copy the credential to the Worker through the secure owner handoff in
[scripts/simple-tools-mcp/DEPLOY.md](scripts/simple-tools-mcp/DEPLOY.md#add-cursor-cloud-afc-294).

| Key | Kind | Worker binding / provisioning |
|---|---|---|
| `ZULIP_CURSOR_API_KEY` | secret | Owner-managed existing CURSOR bot key; encrypted Worker secret `ZULIP_KEY_CURSOR`.  Secure provisioning is required before live Cursor acceptance. |
| `ZULIP_CURSOR_EMAIL` | env config | `cursor-bot@simplewithus.zulipchat.com`; Worker var `ZULIP_EMAIL_CURSOR`. |

Provisioning and rotation use these same key names; no secret value belongs in
this inventory.  The installer verifies the email, bot identity and member role
before copying the key, and the hosted Worker repeats those checks at runtime.

### Cursor Shared-Agent Tool Budgets

`SIMPLE_TOOLS_CURSOR_TOOL_BUDGETS` is a JSON policy in AFC `prod` `/zulip`,
copied to the same encrypted Worker binding.  Config validation rejects unknown
kinds, invalid limits and pacing changes outside Linear.  Missing policy retains
the existing limits.  The policy applies only to CURSOR, across all its grants, and only ever raises a default:  each window is the larger of the policy and the built-in limit (owner 2026-10-19), so Cursor's 100 Zulip writes an hour now count as 120.

Owner requested capacity for approximately 40 Cursor agents on 2026-10-15:
Linear writes 2,000/hour and 20,000/day, Linear reads 12,000/hour with separate
counters and pacing (100ms writes, 50ms reads).  Zulip posts/replies are
100/hour and 600/day; reads 1,500/hour; reactions 300/hour; recall contributions
50/hour and 200/day.  Zulip spacing stays 3 seconds for writes and 500ms for reads.
Other seats retain their existing limits.  Upstream rate limits still apply.

## Operator Settings Autosave (AFC-789)

`OPERATOR_SETTINGS` is the shared Operator's nonsecret settings document in this project's `prod:/operator-settings` folder.  `scripts/fleet-ops-eavesdropper-settings.json` registers its fixed canonical home and every editable field's type/range; `scripts/simple_tools/server/operator_settings.py` validates the document and is reached only through the existing `eavesdropper-settings save` editor route.  The document is not exposed as an unrestricted string write in the generic knob setter.

The document shape is `{"schemaVersion":1,"settings":{"daemon.coalesce_seconds":20.0}}`, with the complete initialized allowlisted settings map in `settings`.  Identity pins, credential values and credential stores are excluded.  Routine reference names remain constrained to the seat's existing or canonical names.  Presence channel/topic pairs retain their case; optional channel choices come from the daemon's existing Zulip metadata cache.  Persisting a dollar cap does not add dollar-accounting enforcement to the daemon.

The runtime reader uses only `OPERATOR_SETTINGS_INFISICAL_READ_TOKEN`, and the shared editor uses only `OPERATOR_SETTINGS_INFISICAL_WRITE_TOKEN`; `INFISICAL_OPERATOR_SETTINGS_PROJECT_ID` identifies the configured project.  The reader proves a finite-expiry, exact-folder read-only service token, and the writer proves an exact-folder read/write token through `fleet_infisical`.  Neither substitutes an ambient, letter, Notes or deployment credential.  Before issuance, inventory the actual folder names and existing token registry; this source change does not claim the folder is empty or provision any grant.  `/operator` is not this purpose's home because it documents unrelated Notes secrets.

Muster sends typed edits with the prior canonical SHA256 revision.  The editor serializes its writers, rejects a stale revision, validates the complete candidate, writes Infisical and rereads it exactly before syncing the necessary TOML runtime copy.  A different reread is a conflict.  Only the daemon's matching accepted revision confirms runtime application.  The editor does not claim provider-level compare-and-swap against unrelated direct Infisical writers.  Failed reload or copy synchronization can report canonical persistence with runtime pending; no blind write retry or local cache patch turns it into success.

Startup and SIGHUP consume the canonical document when the reader bootstrap is configured.  Only the active daemon holding its state-directory lock records an accepted configuration in the private last-known-good copy.  A failed refresh can reuse a protected, single-link copy bound to the same project, prod environment, folder, key, schema and revision for at most 48 hours; it never renews that copy's timestamp.  Candidate validation does not override its proposed values with the previous canonical document.  Rollout, create-only initialization, exact receipts and rollback are documented in `docs/rollouts/2026-11-13-operator-settings-autosave.md`; no live source is activated by adding this code.

## Cursor Cloud Data Feed

Cursor Cloud discovery and title steering are being folded into `scripts/simple_tools/operator_platform_feeds.py`, called from the existing Eavesdropper `listener_registry.Sweeper` thread.  The dedicated service, timer and installer templates are removed in this source change.  Deployments that still use the legacy installed timer must cut over that consumer before promoting this source deletion, or the timer will invoke a module that no longer exists.

`CURSOR_SYNC_API_KEY` is currently native provider data in Fleet-OPS prod `/cursor-cloud-letters`; the shared Operator feed reads it from `/zulip_operator` after a coordinated Infisical migration.  It uses the existing read-only Operator token with its unchanged exact one-folder grant to `/zulip_operator`; no second folder is added to that token.  Before cutover, verify the canonical key is present and usable in `/zulip_operator` through the existing startup binding.  The optional key may be absent while voice remains available, but provider activation waits for this migration.  Keep the legacy source and consumer intact until cutover is accepted.  This source change creates no token, changes no grant, and does not move or copy a key value.

The legacy unit's bounded-steer ledger is at `$HOME/.simple-tools/CURSOR/cloud-letters.json`; the shared daemon uses its container state root and writes `<state-root>/operator/platform-feed-state.json` under `feeds.cursor-cloud`.  Those roots do not automatically coincide across the host/container boundary.  For deployments still using the legacy timer, keep it running until the canonical key migration into `/zulip_operator` is verified through the existing bootstrap, then stop it and durably import and verify this ledger at the daemon's verified state path before the shared feed's first discovery/steer.  Otherwise a bare title could receive a repeated steer.

Keep any legacy provider-only bootstrap binding in place while an installed legacy timer still uses it.  Retire that binding and its local knob only after the timer is confirmed stopped on every host; this source change changes no runtime binding or grant.

## Apple Notes through the Operator (AFC-486)

Apple Notes requests from the server and cloud seats go to the Operator's notes queue (`docs/protocols/operator-notes.md`), never through Zulip.  Four names, all in this project, `prod`:

| Name | Where | Who reads it |
|---|---|---|
| `OPERATOR_API_URL` (its row in "Fleet knobs" below is the generated one) | root `/`, a fleet knob (`scripts/fleet_knobs/registry.py`) | `simple-notes`, the stdio MCP and the Mac runner, through `fleet_knobs`, else (when the knob reads empty, as on the server once its last-known-good copy lapses) through the consumer's own scoped read-only service token and `scripts/fleet_infisical.py`:  the Operator API's https origin.  Empty means not configured.  The Worker has the same origin as its committed `LISTENER_API_URL` var. |
| `OPERATOR_NOTES_WORKER_KEY` | `/operator`, a secret | the Operator (container start, `server/infisical_env.py`) and the Worker, as its secret `OPERATOR_NOTES_KEY` (DEPLOY.md, "Notes, recall and the guide") |
| `OPERATOR_NOTES_SERVER_KEY` | `/operator`, a secret | the Operator, and the server's CLIs and stdio MCP (the server Notes reader below, with its own `operator-notes-read` service token, held in memory) |
| `OPERATOR_NOTES_RUNNER_KEY` | `/operator`, a secret | the Operator, and the Mac runner (`com.jay.operator-notes-runner`, through its own scoped service token and `scripts/fleet_infisical.py`) |

### Server Notes reader without environment credentials

The server's `simple-notes` and stdio MCP can use the existing read-only
`operator-notes-read` service token without a personal login or a CLI credential
argument.  The SERVER consumer reads `~/.config/operator-notes/reader.json`.
Its parent directory must be owned by the current user and mode 0700; the file
must be a regular single-link current-user file, mode 0600, with no symlinks.
The schema has exactly `schema` (integer 1), `service_token` (the existing token),
`operator_api_url`, `project_id`, `token_id`, and `token_name`.  The four non-secret
deployment pins are provisioned from the host's verified metadata and must match
the reviewed SHA-256 commitment in the reader, computed over canonical sorted JSON
with compact separators.  They are not learned from the API response.  Other
identities or destinations fail closed.  No private inventory IDs or hostnames are
stored in source.  Do not put a token in source, arguments, environment or logs.

When that file exists, it is authoritative for SERVER Notes.  An unsafe file,
wrong token, expired token, failed request or unverified key fails closed; it does
not fall back to a personal login, environment credential or disk cache.  An absent
file preserves existing behavior on hosts not using this reader.  RUNNER and
WORKER are unchanged.

The reader checks the existing token's ID, name, AFC project, exact `prod:/operator`
scope, read-only permission and expiry, then makes a bounded, no-redirect point
read of `OPERATOR_NOTES_SERVER_KEY`.  It verifies the returned key's project,
environment, folder, name, shared type and visible value.  It never exports the
folder, writes a secret cache, creates/renews a login, or changes token scope.
Malformed HTTP status lines and incomplete responses are reduced to a short
redacted failure, never an exception containing response data.

A process may reuse the verified key for at most 600 monotonic elapsed seconds,
with a separate wall-clock check against the token's UTC expiry minus 30 seconds.
A backward wall-clock correction cannot extend the elapsed TTL.  As with the existing KeySource cache, an Infisical
revocation or scope change can remain unobserved during this window if the Operator
still accepts the key.  Every use rechecks the private config's custody and content;
changes invalidate the cache and require a new client.  An Operator 401 drops it
without retrying the request.  Expired cache is discarded before refresh, so a
failed refresh never returns a stale key.  The cache is thread-safe and memory-only.

The non-secret URL comes from the committed private deployment pins; this does not
change fleet-knobs local-value or last-known-good freshness rules.  Host provisioning,
private token custody and runtime activation remain separate release steps.  Generic verified reads through a consumer's own scoped service token are unchanged.

Each key is at least 32 random characters and is never printed, logged or written to a file.  The retired relay's knob `NOTES_RELAY_CONSUMER` (AFC-331) is no longer read by anything.

## Linear project linkifiers (AFC-565)

The Operator's Linear project webhook keeps Zulip and the repo linkifiers equal to Linear's projects (scripts/linear_project_linkifiers.py).  Its five secrets live in this project, `prod`, folder `/operator-linkifiers`, and are read only through its own scoped read-only service token, never from the environment.

| Name | Kind | Who reads it |
|---|---|---|
| `ZULIP_OPERATOR_EMAIL` | env config | the Operator webhook (the realm-admin bot's email) |
| `ZULIP_OPERATOR_API_KEY` | secret | the Operator webhook (upserts the realm linkifiers) |
| `LINEAR_API_KEY` | secret | the Operator webhook (reads Linear projects) |
| `LINEAR_WEBHOOK_SECRET` | secret | the Operator webhook (verifies the Linear-Signature) |
| `GITHUB_TOKEN` | secret | the Operator webhook (opens the sync PR) |
| `AFC_OPERATOR_LINKIFIERS_READ_TOKEN` | service token, read-only, scope prod:/operator-linkifiers | bound to the Operator container as `OPERATOR_LINKIFIERS_INFISICAL_TOKEN`; registered in the Fleet Reference sheet's Infisical Service Tokens tab |

Each value is never printed, logged or written to a file.

## Fleet activity daily digest (AFC-846)

`.github/workflows/fleet-activity-site.yml` builds the public `activity.jays.services` daily digest (`scripts/build-fleet-daily-digest.py`), including Linear issues opened and closed for verified-public repositories only.  The digest mints a short-lived read-only Linear token at build time from the MA Linear app OAuth pair, `LINEAR_APP_CLIENT_ID` / `LINEAR_APP_CLIENT_SECRET`, held in this project, `prod`, folder `/fleet-activity`.  The workflow loader fetches that pair via `scripts/infisical-fetch.mjs`, the loader reads that pair with the scoped read-only service token `INFISICAL_FLEET_ACTIVITY_LINEAR_READ_TOKEN` bound as a repository Actions secret;   there is no fallback, and the workflow warns and skips the digest when the secret is unbound.  `.github/workflows/agent-calendar.yml` carries the same loader for its digest rebuild.

| Name | Folder | Kind And Consumer |
| --- | --- | --- |
| `LINEAR_APP_CLIENT_ID` / `LINEAR_APP_CLIENT_SECRET` | `/fleet-activity` | The MA Linear app OAuth pair; the digest exchanges it for a short-lived read-only token at build time |
| `INFISICAL_FLEET_ACTIVITY_LINEAR_READ_TOKEN` | repository Actions secret | Scoped read-only service token, scope `prod:/fleet-activity`, read-only, expires Dec 11, 2027;   the loader uses `scripts/infisical-fetch.mjs` and there is no other route;   verified Dec 11, 2026:  the token is bound as a repository Actions secret (the repository's Actions secret list shows the name), and the same token reads the two names the loader needs, `LINEAR_APP_CLIENT_ID` and `LINEAR_APP_CLIENT_SECRET`, from `/fleet-activity` through the loader's own endpoint;  the token's own metadata is one project, one environment, one folder and read-only |

## Linear living comments (the Zulip -> Linear relay, folded into the Operator)

The Operator's Zulip -> Linear living comments (scripts/agent_sync/operator_linear.py, design: docs/operator-linear-comments.md) write with the owner's Linear developer token — a personal API key with Write permission — held in this project, `prod`, folder `/linear`, as `LINEAR_OPERATOR_DEVELOPER_TOKEN`.  (Owner ruling 2026-11-03:  the lane first minted tokens from the Operator app's OAuth pair, but the app's registered scopes are `read` + `comments:create` only, so comment edits fail;  the developer token replaces the pair for this job, and the pair is no longer read by the daemon.)  The daemon reads the key through ONE scoped read-only Infisical service token, `operator-linear-read`, scoped to exactly `prod` `/linear` (registry:  SWU Fleet References, "Infisical Service Tokens", the row named `operator-linear-read`;  on December 24, 2026 no row of that name was found, and the row this page used to cite holds another token, so the grant needs its row restored), resolved from the consumer's own store, the `[linear_comments] infisical_token_file` — never through a machine identity, never from the environment (owner ruling, November 22, 2026:  the environment is never a source), and no Linear token is bound to the container.  The key is fetched at daemon start and held in memory only.  Nothing reads a seat's Linear credential for this job.

## Zulip Outgoing Wake Tokens

The existing server listener loads `ZULIP_OUTGOING_<CODE>_TOKEN` from prod `/zulip` at startup for each server seat.  `<CODE>` replaces hyphens in the seat tag with underscores.  These separate Zulip service tokens authenticate outgoing webhook requests; they are neither `ZULIP_<CODE>_API_KEY` nor the routine's bearer/HMAC key.  Missing tokens deny requests for that seat.

`scripts/zulip_migrate_outgoing.py` was retired 2026-10-19 because it needed the owner key;  bots are now provisioned through `scripts/zulip_provision_bots.py` with the realm-admin bot.  See [the outgoing-webhook runbook](docs/protocols/zulip-outgoing-migration.md).

## Hosted Echo and Wise Zulip identities

The hosted bridge and server listener use the canonical seat names ECHO and WISE.  Their Zulip RC files are `Echo-zuliprc` and `Wise-zuliprc`; the latter replaces the former `Instinct-zuliprc` filename.  The bot email may retain its existing Zulip local part while the seat key is WISE.

| Key | Kind | Worker binding / provisioning |
|---|---|---|
| `ZULIP_ECHO_EMAIL` | env config | Echo bot email; Worker var `ZULIP_EMAIL_ECHO` |
| `ZULIP_ECHO_API_KEY` | secret | Echo bot key; Worker secret `ZULIP_KEY_ECHO` |
| `ZULIP_WISE_EMAIL` | env config | Wise bot email; Worker var `ZULIP_EMAIL_WISE` |
| `ZULIP_WISE_API_KEY` | secret | Wise bot key; Worker secret `ZULIP_KEY_WISE` |

Store current values in prod `/zulip`, and verify each bot identity before provisioning.  Never copy a key into source or logs.

## Zulip incoming-webhook bots

Jay owns these incoming-webhook bots.  Each key builds a vendor's webhook URL (`/api/v1/external/<integration>?api_key=…&stream=…`), so a leaked URL is a leaked key.  The local copies are `~/.secrets/Zulip/<Name>-zuliprc` (0600).  Routing is in [the signal routing plan](docs/plans/2026-10-15-fleet-signal-routing.md).

| Key | Kind | Used by |
|---|---|---|
| `ZULIP_SENTRY_EMAIL` / `ZULIP_SENTRY_API_KEY` | env config / secret | Sentry internal integrations for #Alerts, #Trading, #Work-In-Progress |
| `ZULIP_PAGERDUTY_EMAIL` / `ZULIP_PAGERDUTY_API_KEY` | env config / secret | PagerDuty v3 webhook to #Incident-Response |
| `ZULIP_LINEAR_EMAIL` / `ZULIP_LINEAR_API_KEY` | env config / secret | Linear webhook bot credentials |
| `ZULIP_BETTERSTACK_EMAIL` / `ZULIP_BETTERSTACK_API_KEY` | env config / secret | BetterStack outgoing webhook to #Alerts (`slack_incoming`) |
| `ZULIP_DATADOG_EMAIL` / `ZULIP_DATADOG_API_KEY` | env config / secret | Datadog `zulip-alerts` webhook to #Alerts (`slack_incoming`) |

Sentry monitor alerts (AFC-1083) post through the `[Sentry]` incoming-webhook bot to Zulip's JSON webhook;  the bot's key is part of the webhook address held by the two `zulip-monitor-` integrations in Sentry, so a rotation of that key updates them too.  The fleet tools check reads `SENTRY_MONITOR_READ_TOKEN` in AI Fleet Coordinator prod `/fleet-doctor-sentry`, a read-scope copy of usage-monitor prod `SENTRY_READ_TOKEN`.  See `docs/protocols/simple-tools-listener.md`, Sentry Alerts To Zulip.

## pr-conflict-watch (Retired)

The `pr-conflict-watch` Cloudflare Worker was retired on 2026-11-06 at the owner's request, and its source was removed from this repository.  It had posted no conflict alert since Oct 21, because every GitHub call returned 401, yet it still took 2,000 to 18,000 webhook requests a day.  Nothing in this repository reads the names below any more.

Its never-deployed Infisical variant was designed to read `GITHUB_WEBHOOK_SECRET`, `GITHUB_TOKEN`, `ZULIP_SITE`, `ZULIP_BOT_EMAIL` and `ZULIP_BOT_API_KEY` from the Fleet-OPS project, `prod`, folder `/pr-conflict-watch`, through one read-only service token named `pr-conflict-watch-read`.  The deployed version bound its GitHub and Zulip values as Worker secrets instead.  When the Worker is deleted, delete that folder and revoke that token too if either exists, and remove the token's row from the service token registry.  The Zulip values were copies of the MA bot's credential at Fleet-OPS prod `/zulip`, which stays.

## Runtime contract

1. **Load at startup.**  `main()` calls `infisical_settings.configure()` + `init_settings()` before binding: service-token bearer (`INFISICAL_TOKEN`) → `GET /api/v3/secrets/raw`.  A missing required key fails fast with a `SettingsError` naming the key and pointing here.  Backend keys (`QDRANT_*`, `TEI_*`) are then mirrored into `os.environ` so the `fleet_rag` library (which reads env) keeps working unchanged.  Migration bridge: any managed key missing from Infisical is backfilled from the process environment, and the backfilled key names are logged, so the service keeps its old behavior while the admin fills Infisical in.
2. **Never fetch per-request.**  All runtime reads come from the in-memory cache (`infisical_settings.get()`).  There is no per-request, per-tick, or per-event Infisical call anywhere in the request path — verified by test (`test_runtime_reads_make_zero_network_calls_after_init`).
3. **Background refresh.**  A daemon thread re-fetches every `SETTINGS_REFRESH_SECONDS` (default 300), re-exports the backend keys, and on failure logs loudly while keeping the last-known-good cache.  On-demand refresh: `SIGHUP` to the process, `POST /admin/reload-settings`, or the admin settings save.
4. **Write-through on admin save.**  `POST /admin/settings` calls `infisical_settings.set()`, which writes to Infisical FIRST (`POST`/`PATCH /api/v3/secrets/raw`) and only then updates the local cache.  A failed write fails the save (502) and the cache is left untouched.

**Service token.**  The service binds its own Infisical service token as `INFISICAL_TOKEN` in the service environment, and that is the only credential the loader accepts:  the token is the bearer directly, so no login happens at all, and a 401 raises a `SettingsError` naming the variable instead of a re-login retry, because a service token is not something the loader can refresh.  The token must carry the `st.` prefix, no whitespace and 20 to 2048 characters, or startup refuses it before any API call; its value never reaches a log, an error message, the admin listing or the environment export.  Bind it in the platform's own secret store for that service and let the platform inject it as an environment variable at start (Coolify, systemd, a container runtime);  it is the host's one bootstrap token, the standing exception to the sole-source rule.  Never write it into an image, a repository or a sheet, and log the grant (not the value) on the service-tokens tab of the fleet references workbook.

## Admin gating

`GET /admin/settings` (key inventory; secret values masked as `set`/`empty`, never returned), `POST /admin/settings` (write-through save), and `POST /admin/reload-settings` require `Authorization: Bearer <RECALL_ADMIN_TOKEN>`.  The seat bearer (`RECALL_API_TOKEN`) gets 401 on these routes; with `RECALL_ADMIN_TOKEN` unset the routes answer 403.  "Admin" is whoever holds the admin token — the fleet operator, not the seats.  OWNER correction/retraction of recall lessons is a separate authority: it requires `Authorization: Bearer <RECALL_OWNER_TOKEN>`, and with that key unset the service refuses the mutation 403.  A client-supplied `seat: "OWNER"` is only a claim, never proof.

## Per-user boundary (out of scope by design)

This service has no per-user settings: seat identity is passed per-request by the caller (`recall_contribute` requires a `seat` argument) and is never stored.  Nothing per-user belongs in Infisical, and nothing here was migrated into it.

## Deliberately not migrated (this PR)

- THE BOARD server (`scripts/mac-collab/`, retired on 2026-10-19, AFC-363): Mac-local; read `~/.secrets/mac-collab.env` (canonical) or the environment.  Operator-managed on the Mac, not a hosted service surface.  Its tracked source was removed from this repo when the server was retired, and the env file it read went with it.
- The `/mac-collab` Fleet-OPS folder is gone (owner Jay, 2026-10-19, AFC-363):  its 15 `MAC_COLLAB_TOKEN*` secrets (root and per-seat), the 26 root `MAC_COLLAB_*` reference entries that pointed at them, and the `admin-jays-services` Worker secret `MAC_COLLAB_TOKEN` were deleted.  The stale `/global-api-keys` copy `MAC_COLLAB_TOKEN` and its root reference `GLOBAL_API_KEYS_MAC_COLLAB_TOKEN` were deleted the same day (owner Jay, AFC-363);  no `MAC_COLLAB` name is left in Fleet-OPS.
- Every Linear app's client credentials live in this project under `/linear`:  `LINEAR_<SEAT>_CLIENT_ID` / `_SECRET` (hyphens as underscores) and the shared app's `LINEAR_FLEET_CLIENT_ID` / `_SECRET`.  The `simple-board` CLI reads them from there with its own scoped service tokens (`LINEAR_BOARD_INFISICAL_READ_TOKEN` and the separate `LINEAR_BOARD_INFISICAL_WRITE_TOKEN`, bound by the launcher or a token file;  no automation identity), after the `LINEAR_CLIENT_ID` / `LINEAR_CLIENT_SECRET` Linear environment pair, and it reads no credential file at all (AFC-348, AFC-359).  The same folder holds one shared minted token per app, `LINEAR_<SEAT>_CACHE_TOKEN` and `LINEAR_FLEET_CACHE_TOKEN`:  a JSON row (token, mint and expiry times, credential fingerprint, minting host) that `simple-board` writes after every mint and reads instead of minting again.  Never print one.
- `fleet-sentry-monitor/monitor.py`: operator cron script; env-configured on the box that runs it.
- `fleet_rag` CLI tools and MCP scripts: per-invocation env; no long-lived process to host a cache.
- `RECALL_FAKE=1`: local test/smoke switch only; stays an env var.  Bootstrap plumbing (`RECALL_REF`, `GITLEAKS_*`) likewise stays env-only.

## Fleet RAG nightly ingest (AFC-687)

The server nightly job reads Infisical with service tokens only.  The Mac push holds no token.  Paths, key names, and the enable steps are in `docs/RAG-NIGHTLY-INGEST.md`.  This change does not mint a token and does not add a fleet-knobs registry row.  A registry row is an owner follow-up.

- Recall binding: the existing own `FLEET_RECALL_INFISICAL_TOKEN` process binding, or an explicitly selected authorized protected bootstrap file in `FLEET_RECALL_INFISICAL_TOKEN_FILE`.  There is no default file; retired `.secrets` sources and aliases refuse before content reads.  The file carries only that service token, raw or in its existing assignment format.  The configured recall project (`fleet_rag.core.infisical_project`, with `FLEET_RAG_INFISICAL_PROJECT` override) remains separate from the optional Fleet-OPS reader; prod, `/`.  Keys: `QDRANT_URL`, `QDRANT_API_KEY`, `QDRANT_FLEET_COLLECTION`, `TEI_URL`, `TEI_API_KEY`.  An actual current store, registry grant and installed acceptance must be verified before activation; this text supplies no replacement path or grant.
- Linear file: `FLEET_RAG_LINEAR_INFISICAL_TOKEN_FILE`.  Same project, prod, `/linear`.  Read-only token, suggested name `fleet-rag-nightly-linear-read`.  Keys requested: `LINEAR_BF_ORACLE_CLIENT_ID`, `LINEAR_BF_ORACLE_CLIENT_SECRET`, `LINEAR_GB_ORACLE_CLIENT_ID`, `LINEAR_GB_ORACLE_CLIENT_SECRET`.  One complete pair is enough.  The job does not read cache tokens and does not use the automation identity.
- Zulip file, optional: `FLEET_RAG_ZULIP_INFISICAL_TOKEN_FILE`.  Project id `FLEET_RAG_ZULIP_INFISICAL_PROJECT`.  Folder `FLEET_RAG_ZULIP_INFISICAL_PATH`, preferred `/fleet-rag-nightly`, holding `ZULIP_SITE`, `ZULIP_EMAIL`, and `ZULIP_API_KEY`.

A machine-identity variable in the environment refuses the run before any fetch.

## Fleet knobs

`scripts/fleet_knobs/` is how the open-loops jobs (LaunchAgents, hooks and CLIs that run for seconds) read their modes, caps and flags.  The values live in this project, `prod`, at the root path, apart from a knob whose registry entry names its own folder (`folder` in `registry.py`, and "in folder" in the table below), and they are the only place a mode or a cap is set.  A process fetches each folder its reads need and no other, so a job that reads only root knobs fetches `/` exactly as before.  A refresh thread does not fit a job that lives a few seconds, so the contract differs from the service above:

1. **Fetch once per folder per process.**  The first `knobs.get()` of a knob in a folder reads only that folder's registered names, through the packaged shared REST client `fleet_infisical.py`, without application discovery or a path override, for prod only.  It needs the knob reader's own service token in `FLEET_KNOBS_INFISICAL_TOKEN`;  the token's metadata must prove this project, exactly the prod folder being read, read-only permission and a finite future timezone-aware `expiresAt` before any value is fetched (so a token scoped to `/` does not read `/wake-router` through this reader, and one scoped to `/wake-router` reads nothing else), and a missing or malformed token is reason `service-token-required`, with no machine-identity, keychain or CLI-session fallback.  A missing, malformed, indefinite or expired metadata expiry is reason `token-expired-or-invalid`;  it writes the normal cross-process failure marker described below.  A failed fetch is not retried in the same process.  A non-prod `INFISICAL_ENVIRONMENT` or `INFISICAL_ENV` is refused before anything runs.  The token goes only to the reader, never into a log, an argument list or a file.  The whole read shares one 8 second budget, and running out is reason `timeout`.  **Fail fast across processes.**  A failed fetch writes `~/.local/state/fleet-knobs/fetch-failed.json` (0600, a timestamp and the reason token only), except for the two reasons that belong to one process, `service-token-required` and `scoped-reader-unavailable`:  a process with no usable reader token, or without the reader code, writes no marker, because a sibling process that does hold the token must still be able to fetch.  For 60 seconds after it, other processes skip the fetch and use the last-known-good copy (reason `recent-<token>`), so a broken read costs one timeout across a burst of processes instead of one each.  A good fetch removes the marker, and `knobs.refresh()` ignores it.  A secret still fails closed inside the window.  Each folder has its own marker:  `fetch-failed.json` is the root's, and another folder's carries its name (`fetch-failed-wake-router.json`), so one folder's failure never skips another folder's fetch.
2. **Last-known-good.**  After a good fetch the non-secret knobs are copied to `~/.local/state/fleet-knobs/lkg.json` (directory 0700, file 0600, atomic rename).  Each folder has its own copy, aged by its own fetch:  `lkg.json` is the root's, unchanged, and another folder's is named for it (`lkg-wake-router.json`), records its folder and is refused for any other.  When Infisical cannot be reached the job reads that copy and its report says `stale`.  A copy older than 48 hours, or one that is a symlink, belongs to someone else or is readable by group or other, is ignored, and the job runs on the defaults below.  A knob unset in Infisical is dropped from the copy, and so is a value that fails validation (a typo), so an outage right after a typo reads the default, the same answer a live read gives, and never an older and possibly wider value.  An export that holds none of the registered names (empty output, or only other keys) is treated as a failed fetch, reason `empty`, while the copy still has knobs:  the copy is kept and every answer is stale, because an empty answer is also what a wrong path or a broken login looks like.  The tradeoff:  deleting every knob on purpose reads as an outage until the copy ages out at 48 hours;  a project that has never had a knob has no such copy and is unaffected.  The 48 hour limit also applies to a pause:  `NEEDS_OWNER_NOTIFY_PAUSED=true` stops holding after 48 hours without a good fetch, and the fallback notifier runs again (owner decision open:  keep the limit, or let the last pause value hold).
3. **Secrets fail closed.**  `FLEET_FACTS_SIGNING_KEY`, the wake router's bearer `WAKE_ROUTER_KEY` and the registry key `SIMPLE_TOOLS_OPERATOR_REGISTRY_KEY` are never written to a copy, never defaulted and never exported.  A job that cannot fetch one stops (`SecretUnavailable`).  The value stays in that process's memory for the one fetch, as the service cache does.
4. **Local files only narrow.**  A job's own config file or a STOP file may lower a cap, remove a list entry, force a mode toward its first choice or set a flag to its safe value.  Anything that would widen the answer is ignored and the report says `local_ignored`.  The owner id and the launch time take no local override.
5. **Registered names only.**  A name that is not in `scripts/fleet_knobs/registry.py` cannot be read, so a job cannot ask Infisical for an arbitrary secret.
6. **Names only in logs.**  The CLI's output and stderr are never printed or logged;  a failure is a short reason (`cli-missing`, `timeout`, `exit-1`, `bad-output`).

**The one long-running reader.**  The wake router (OPS-1048) is one service for every platform (`afc-wake-router.service`, `scripts/simple_tools/wake_service.py`), and it reads its `WAKE_ROUTER_*` knobs through `fleet_knobs` and holds them to the service contract above:  `scripts/simple_tools/wake_settings.py` loads them at startup into memory, never fetches per wake, refreshes every seat's settings together in one background thread and on `SIGHUP`, with one fetch of the folder per refresh, and keeps what it was running on when a refresh fails.  It needs `FLEET_KNOBS_INFISICAL_TOKEN` in the service's environment.  Unlike every other knob, delivery never comes on from the last-known-good copy or a default:  it is on only after a successful fetch in that process.  Until the first one, with no token, in an outage or inside the failed-fetch cooldown, wakes stay pending and are retried, up to `WAKE_ROUTER_MAX_AGE_SECONDS`, and are not closed as held.  Delivery runs for a seat only when `WAKE_ROUTER_DELIVERY_ENABLED` is true and `WAKE_ROUTER_DELIVERY_SEATS` names the seat;  every registered seat is served either way, so a seat not yet armed still picks and writes `held` receipts.  The numeric knobs are the same for every seat, and each seat's router applies them to itself.  One local file for the whole service, `~/.local/state/wake-router/config.json`, can only narrow these, for every seat and including during an outage;  its `delivery_seats` can only remove seats.  A file that cannot be read at a refresh keeps its last good narrowing in force and the fetch still applies through it, so a broken file never widens anything or freezes the settings.  `local_host` and `claude_bin` there, and a platform's own `workspace`, `mcode_bin`, `mcode_model` and `opencode_bin`, are facts about one host, not settings.

**The wake router's folder and token.**  Every `WAKE_ROUTER_*` knob lives in `prod` `/wake-router`, and so do the registry's address and key below;  nothing else does.  The router's read token (`FLEET_KNOBS_INFISICAL_TOKEN`, the only entry in its service environment file `~/.config/afc-wake-router/env`) is the read-only service token `afc-wake-router-ro`, scoped to `prod:/wake-router` only.  The reason is the owner's rule of one consumer, one token, the narrowest folder:  an Infisical service token scoped to `prod:/` also reads every folder under it (checked live on November 11, 2026:  a fresh read-only token scoped to `prod:/` read `/zulip` and `/linear`, and it was revoked), so while these knobs sat at the root no token for the router could be narrower than the whole project.  The router has one bearer for every seat, the secret knob `WAKE_ROUTER_KEY` in the same folder, at least 16 characters, and the value the listener sends for each seat's routine.  The registry the server's router reads is configured here too, under the one name `registry_api` reads for each value:  `SIMPLE_TOOLS_OPERATOR_REGISTRY_URL` (the registry API's origin) and the secret `SIMPLE_TOOLS_OPERATOR_REGISTRY_KEY` (the key its calls are signed with, at least 32 characters).  The router fetches them with its other knobs and hands them to `registry_api` as an explicit mapping, which `registry_api` never supplements from Infisical, so there is one fetch path and the keep-on-failed-refresh rule below governs it.  `registry_api` reads the same knobs itself only for a process environment that does not set them.  No env file and no ssh remote is a fallback for the router:  with either value missing every pick is a bounded `registry-not-configured` retry and `/health` says so.  The Eavesdropper's loader (`scripts/simple_tools/server/infisical_env.py`) reads this folder at container start with its own read-only token `eavesdropper-wake-router-ro` (`EAVESDROPPER_WAKE_ROUTER_INFISICAL_TOKEN`, scoped to `prod:/wake-router` only).  The image ships no `fleet_knobs`, so it uses its own scoped REST reader and exports only `SIMPLE_TOOLS_OPERATOR_REGISTRY_KEY` (as `OPERATOR_REGISTRY_KEY`), held in memory;  a missing or unusable value stops it.  No Mac reads this folder, because a token that could would also read the bearer:  the Mac's `wake-deliver` keeps the shared registry env file every Mac registry client uses.  There is no key file:  the router reads each secret at start and on every refresh and holds it in memory only.  Only a refresh whose fetch worked changes one, so an Infisical outage keeps them held and a revocation takes effect at the next good refresh.  While it holds no bearer, every seat refuses its requests with 503 and `/health` says why.  A writer of these knobs (`fleet_knobs set` or `unset`) needs a write token whose grant is `/wake-router`, for the same reason.  A process that reads both folders, such as `fleet_knobs status`, needs a token granted both, with `INFISICAL_READ_PATHS` naming both;  with a root-only token it reads the root and reports the router's knobs stale, exit 3.

Until a key is set in Infisical, a job runs on the Default column, which is the value for the component's first live run (modes off, dry-run or report, flags off, shadow on).  The first values are set at live step L5 (and L13, L20, L22, L25, L26, L29 for their own knobs).  To add a knob, add an entry to the registry (with its group, its plain label, the machines whose jobs read it and those readers), run `python3 -m fleet_knobs inventory --write ../INFISICAL.md` and `python3 -m fleet_knobs inventory --write-json fleet_knobs/registry.json` from `scripts/`, and commit all three;  CI fails when the block below, `scripts/fleet_knobs/registry.json` and the registry differ.  Muster's Controls tab reads `registry.json` for who reads each knob, its default and which way a change moves it, and asks `python3 -m fleet_knobs status --json --values` for the values when Refresh is pressed.  `set` and `unset` with `--plan` refuse a write that cannot run here (no write token), a value Infisical already holds and a reset of a knob Infisical does not hold, so none of them reaches an approval.

<!-- fleet-knobs:begin  generated by `python3 -m fleet_knobs inventory --write ../INFISICAL.md`;  edit scripts/fleet_knobs/registry.py, not this block -->

| Key | Owner | Kind | Default | Secret | Local files may | What it does |
|---|---|---|---|---|---|---|
| `FLEET_AUTOPUSH_MODE` | C1 | enum: off < report < snapshot < full | `off` | no | only move toward `off` | what the autopush hooks may do;  full also needs FLEET_AUTOPUSH_IDLE_COMMIT |
| `FLEET_AUTOPUSH_REPOS` | C1 | list | empty | no | only remove entries | allowlist of owner/repo names the hooks may touch |
| `FLEET_AUTOPUSH_IDLE_COMMIT` | C1 | bool | `false` | no | only set it to `false` | true lets the idle backstop commit on its own (mode full only) |
| `FLEET_AUTOPUSH_IDLE_HOURS` | C1 | int 1 to 168 | `2` | no | only raise it | hours a lane sits unchanged before the backstop sweep acts |
| `FLEET_AUTOPUSH_PUBLIC_DRAFTS` | C1 | list | empty | no | only remove entries | public repos where a draft PR may open;  empty means none |
| `CODE_MIRROR_INTERVAL_SECONDS` | OPS-1088 | int 30 to 86400 | `300` | no | nothing | in folder `/code-mirrors`;  time between updates by the existing Mac and server Code mirror jobs |
| `DOCS_SYNC_ENABLED` | AFC-793 | bool | `false` | no | nothing | in folder `/code-mirrors`;  refresh generated Docs and replicate the validated snapshot after the existing Git sweep |
| `DOCS_SYNC_CONFIGURATION` | AFC-793 | str | unset | no | nothing | in folder `/code-mirrors`;  JSON profile with the existing SSH peer, exact private opt-ins and verified remote repository identities |
| `FLEET_FACTS_SIGNING_KEY` | F7 | str | none, fails closed | secret | nothing | HMAC key for the signed facts files;  never cached, a job without it publishes nothing |
| `FLEET_FACTS_PUBLISH_FULL_COPY` | F7 | bool | `false` | no | only set it to `false` | true also publishes the full mac-facts.json, which keeps lane paths and is readable by everything that can read fleet-loops-data;  false (the default) publishes only the path-free gb/ copy and the full list |
| `FLEET_FACTS_PUBLISH_CAP_MINUTES` | F7 | int 10 to 60 | `20` | no | only lower it | minutes a publish run may take before it ends itself and its child processes;  10 is the least that leaves room for the gatherers (5 minutes are reserved) and the writes |
| `FLEET_FACTS_PUBLISH_MAX_LOAD1` | F7 | int 1 to 1000 | `250` | no | only lower it | a publish run is skipped when the one-minute load average is over this |
| `FLEET_FACTS_RELAY_URL` | F7 | str | unset | no | nothing | git-relay base URL for facts publishes;  empty keeps the gh contents API, and a set URL never falls back to gh |
| `FLEET_FACTS_RELAY_BRANCH` | F7 | str | unset | no | nothing | branch the facts publisher asks the relay to write;  it must be that repository's default branch, and it is read only when the relay URL is set |
| `FLEET_FACTS_RELAY_TOKEN` | F7 | str | none, fails closed | secret | nothing | seat bearer for the facts publisher's relay writes;  fetched only when the relay URL is set, never cached, and a missing token refuses the publish |
| `FLEET_LOOPS_DATA_ALLOWED_APPS` | F7 | list | empty | no | nothing | app slugs the owner accepts as able to read the private fleet-loops-data repository;  empty means the publisher refuses while any installed app can read it |
| `NEEDS_OWNER_NOTIFY_PAUSED` | C6 | bool | `false` | no | only set it to `true` | true pauses the fallback notifier;  an Infisical outage past the 48 hour copy limit reads false and unpauses it |
| `NEEDS_OWNER_CAPS` | C6 | caps | `per_day=30,per_hour=6,urgent_per_hour=3` | no | only lower a number | notifier post caps |
| `OWNER_LINEAR_USER_ID` | C6 | str | unset | no | nothing | the owner's Linear user id;  empty means no Linear reply is accepted as the owner's |
| `NEEDS_OWNER_BAR` | C6 | enum: off < warn < enforce | `off` | no | nothing | how hard the bar is on `needs-owner file`;  off changes nothing, warn files the item and warns when --why-owner is missing, enforce refuses a filing with no reason class;  an unreadable or unknown value is off |
| `NEEDS_OWNER_SEAT_DAILY_MAX` | C6 | int 0 to 50 | `0` | no | nothing | most needs-owner items one seat may file in 24 hours, counted on the host that files them;  0 means no cap;  applies in warn (a warning) and enforce (a refusal) and never in off |
| `CLAIM_EXPIRY_MODE` | C4 | enum: dry-run < ping-only < act | `dry-run` | no | only move toward `dry-run` | act also needs CLAIM_EXPIRY_LAUNCH_AT |
| `CLAIM_EXPIRY_CAPS` | C4 | caps | `pings_per_run=40,releases_per_day=40,releases_per_run=20` | no | only lower a number | code ceilings are the same numbers;  Infisical can lower them |
| `CLAIM_EXPIRY_LAUNCH_AT` | C4 | str | unset | no | nothing | ISO 8601 time the claim clock starts, set once;  empty means the clock has not started |
| `ASK_CAPTURE_ENABLED` | C3 | bool | `false` | no | only set it to `false` | false turns the capture hooks and the drain off |
| `ASK_CAPTURE_SHADOW` | C3 | bool | `true` | no | only set it to `true` | true appends would-file rows for review and never calls board |
| `ASK_CAPTURE_CAPS` | C3 | caps | `model_calls_day=80,per_seat_day=30,per_session=5` | no | only lower a number | extractor and filing caps |
| `LANE_SWEEP_MODE` | C5 | enum: report < act < retire | `report` | no | only move toward `report` | act arms merges and retires merged-PR lanes;  retire adds the Phase 3 deletions |
| `LANE_SWEEP_CAPS` | C5 | caps | `lane_retires_per_run=10,report_posts_per_run=12` | no | only lower a number | sweep action caps |
| `LANE_SWEEP_OPTIN_REPOS` | C5 | list | empty | no | only remove entries | money-path repos the sweep may act on;  empty means none |
| `OPERATOR_API_URL` | N1 | str | unset | no | nothing | the Operator API's https origin (no path):  where simple-notes, the stdio MCP and the Mac runner send Apple Notes requests off a Mac (docs/protocols/operator-notes.md);  empty means not configured;  the Worker has the same origin as its LISTENER_API_URL var |
| `APPLE_NOTES_PIN_RETRY` | N1 | bool | `true` | no | only set it to `false` | true lets apple-notes-coding.sh run the pin or unpin Shortcut a second time when the first run misses the note index;  false keeps the single attempt;  the APPLE_NOTES_PIN_RETRY environment variable is only a local narrowing override and can turn the retry off, never on |
| `CONSULT_ENABLED` | C7 | bool | `false` | no | only set it to `false` | false refuses every consult verb |
| `FLEET_SHEET_INGEST_ENABLED` | S1 | bool | `true` | no | only set it to `false` | false writes the registry mirror and skips the `recall ingest --source doc` that carries it;  the sheet itself is still written |
| `FLEET_SHEET_INGEST_TIMEOUT_MS` | S1 | int 60000 to 21600000 | `5400000` | no | only lower it | milliseconds the Fleet RAG ingest may run before fleet-apps-sheet-sync.mjs gives up on it;  a full corpus walk took about 43 minutes, so the default is 90;  a local file may only lower it |
| `COMPLIANCE_CERT_EXPIRY_DAYS` | C8 | int 1 to 365 | `30` | no | only lower it | days before an Apple signing certificate expires that the fleet-config compliance rule calls a finding;  the rule reads the value only once it is set in Infisical,  so the default is the value to set rather than one the rule may use |
| `COMPLIANCE_SECRETS_FINDINGS_MAX` | C8 | int 0 to 10 | `0` | no | only lower it | how many secrets-hygiene findings the fleet-config compliance rule tolerates;  the rule reads the value only once it is set in Infisical,  so the default is the value to set rather than one the rule may use |
| `CF_USAGE_WATCHDOG_MODE` | W1 | enum: observe < enforce | `observe` | no | only move toward `observe` | observe only alerts;  enforce also stops the Worker behind a breach.  A STOP file in the watchdog's state directory forces observe |
| `CF_USAGE_WATCHDOG_PROFILE` | W1 | enum: paid < free | `paid` | no | nothing | which threshold profile in config.json applies:  paid catches runaways, free is 80% of the Free caps |
| `WAKE_ROUTER_DELIVERY_ENABLED` | W2 | bool | `false` | no | only set it to `false` | in folder `/wake-router`;  false makes the wake router pick and write receipts and deliver nothing;  true also needs the seat named in WAKE_ROUTER_DELIVERY_SEATS |
| `WAKE_ROUTER_DELIVERY_SEATS` | W2 | list | empty | no | nothing | in folder `/wake-router`;  the seats the wake router may deliver for;  empty means none, whatever WAKE_ROUTER_DELIVERY_ENABLED says |
| `WAKE_ROUTER_WORKERS` | W2 | int 1 to 64 | `4` | no | only lower it | in folder `/wake-router`;  wake router worker threads;  read when the router starts, so a new value needs a restart |
| `WAKE_ROUTER_MAX_DELIVERIES` | W2 | int 1 to 256 | `16` | no | only lower it | in folder `/wake-router`;  deliveries that may run at once, each of which may be a whole headless turn |
| `WAKE_ROUTER_TURN_MAX_WAKES` | W2 | int 1 to 8 | `1` | no | only lower it | in folder `/wake-router`;  most wakes one idle turn may carry for one chat;  1 is off, and unset counts as not set;  only a platform that declares turns uses more;  a turn may run the resume limit once per wake it carries, so it can outlast the shutdown wait |
| `WAKE_ROUTER_MAX_ATTEMPTS` | W2 | int 1 to 50 | `5` | no | only lower it | in folder `/wake-router`;  failed tries before a wake ends in a dead receipt;  a busy or unreachable chat uses up none |
| `WAKE_ROUTER_RETRY_BACKOFF` | W2 | str | `30,120,300,900` | no | nothing | in folder `/wake-router`;  seconds to wait after each failed try, in order;  the last repeats |
| `WAKE_ROUTER_BUSY_RETRY_SECONDS` | W2 | int 1 to 3600 | `30` | no | only raise it | in folder `/wake-router`;  seconds before first asking a busy chat again;  doubles per same answer, to 180 |
| `WAKE_ROUTER_UNREACHABLE_RETRY_SECONDS` | W2 | int 1 to 86400 | `300` | no | only raise it | in folder `/wake-router`;  seconds before trying a host that did not answer again |
| `WAKE_ROUTER_MAX_AGE_SECONDS` | W2 | int 60 to 604800 | `86400` | no | only lower it | in folder `/wake-router`;  how long a wake may wait before it ends in a dead receipt |
| `WAKE_ROUTER_BUSY_CEILING_SECONDS` | W2 | int 60 to 604800 | `21600` | no | only lower it | in folder `/wake-router`;  how long a wake may wait on one busy chat before it is picked again or ends |
| `WAKE_ROUTER_SHUTDOWN_WAIT_SECONDS` | W2 | int 1 to 3600 | `1000` | no | nothing | in folder `/wake-router`;  what a SIGTERM waits for running deliveries;  keep it above the resume limit plus 60 and below the service's stop timeout, or a restart closes a delivery as interrupted |
| `WAKE_ROUTER_RESUME_TIMEOUT_SECONDS` | W2 | int 60 to 3600 | `900` | no | only lower it | in folder `/wake-router`;  how long one headless resume of a chat may run before it is stopped and refused |
| `WAKE_ROUTER_CONFIRM_SECONDS` | W2 | int 1 to 300 | `20` | no | only lower it | in folder `/wake-router`;  how long a socket delivery watches the chat's transcript for proof it arrived |
| `WAKE_ROUTER_REPLY_SECONDS` | W2 | int 0 to 300 | `45` | no | only lower it | in folder `/wake-router`;  how long a confirmed socket delivery waits for the chat's first reply, so a turn that ended at once on an API error is recorded as a failed try and retried;  0 reads what is there and does not wait |
| `WAKE_ROUTER_MAC_UNREACHABLE_DEGRADED_AFTER` | W2 | int 1 to 1000 | `3` | no | only lower it | in folder `/wake-router`;  how many unreachable answers in a row from the Mac route mark a seat's health degraded;  the seat stays healthy, and the mark clears at the next answer from the route that is not unreachable |
| `WAKE_ROUTER_HELD_TAKE_ENABLED` | W2 | bool | `false` | no | only set it to `false` | in folder `/wake-router`;  true lets a live chat of a seat take one of that seat's held wakes with `simple-chat wake-router take`;  false refuses every take, and `simple-chat wake-router held` lists them either way |
| `WAKE_ROUTER_SETTINGS_REFRESH_SECONDS` | W2 | int 30 to 86400 | `300` | no | nothing | in folder `/wake-router`;  how often the wake router reads these knobs again;  SIGHUP reads them at once |
| `WAKE_ROUTER_MAC_SSH` | W2 | str | unset | no | nothing | in folder `/wake-router`;  the ssh destination of the Mac for wakes to its chats, and the only one;  empty means a wake to a Mac chat is refused as no-ssh-destination |
| `WAKE_ROUTER_KEY` | W2 | str | none, fails closed | secret | nothing | in folder `/wake-router`;  the one bearer the wake router checks on every request, for every seat;  never written to disk, held in memory through a failed refresh and changed only by a fetch that worked, and while the router holds none it refuses every request and says why on /health |
| `SIMPLE_TOOLS_OPERATOR_REGISTRY_URL` | W2 | str | unset | no | nothing | in folder `/wake-router`;  the Operator registry API's origin (no path);  the server's wake router reads the registry at it, and registry_api falls back to it for a process environment that does not set it (the Mac's wake-deliver keeps the shared registry env file);  http only to a loopback address;  empty means not configured, so every pick is a bounded retry and /health says so |
| `SIMPLE_TOOLS_OPERATOR_REGISTRY_KEY` | W2 | str | none, fails closed | secret | nothing | in folder `/wake-router`;  the one key Operator registry calls are signed with (at least 32 characters, as the registry requires);  the server's wake router holds it like its bearer, and registry_api falls back to it for a process environment that does not set it;  without it every registry call answers not configured and the router's /health says so |

<!-- fleet-knobs:end -->

## Telemetry relay (Coolify)

`telemetry-relay/` is a Coolify-hosted otelcol-contrib.  Its secrets live in this
project, `prod`, and are copied into the Coolify service env by name (see
`telemetry-relay/COOLIFY.md`).  They are not fleet knobs and are not in the
generated block above.  Names only:

| Key | Kind | Who sets it |
|---|---|---|
| `SENTRY_FLEET_OTLP_ENDPOINT` | config (URL) | Jay, from Sentry `fleet-infra` Client Keys > OTLP |
| `SENTRY_FLEET_OTLP_KEY` | secret | Jay, same page (OTLP `sentry_key`) |
| `USAGE_MONITOR_OTLP_METRICS_ENDPOINT` | config (URL) | Jay, Usage-Monitor `/api/otlp/v1/metrics` |
| `USAGE_MONITOR_OTLP_TRACES_ENDPOINT` | config (URL) | Jay, Usage-Monitor `/api/otlp/v1/traces` (parallel task) |
| `USAGE_MONITOR_INGEST_TOKEN` | secret | Jay, Usage-Monitor ingest bearer |
| `RELAY_BEARER_CLAUDE_CODE` | secret | Jay, generated (`openssl rand -hex 32`) |
| `RELAY_BEARER_CODEX` | secret | Jay, generated |
| `RELAY_BEARER_GROK` | secret | Jay, generated |
| `RELAY_BEARER_SHIM` | secret | Jay, generated |
| `RELAY_BASE_URL` | config (URL) | Jay, the relay's public or tailnet base (no port) |

`scripts/telemetry/configure-agents.sh` pulls the bearer names and
`RELAY_BASE_URL` from Infisical (`--env=prod`) and writes 0600 snippets only; it
is shipped, never run against Jay's Mac, and prints no secret values.

## Rotation

Set a new value in the Infisical UI/API, or `POST /admin/settings` (write-through, immediate).  Background refresh picks UI/API changes up within `SETTINGS_REFRESH_SECONDS`; `POST /admin/reload-settings` or `SIGHUP` forces it now.  Rotating `RECALL_API_TOKEN` requires distributing the new bearer to the seats (coordinate via the board) — the old token stops working as soon as the refresh lands.  Never print, echo, or log a value; verify with key names and the `set`/`empty` flags from `GET /admin/settings` only.

## Prod-only lint

`python3 scripts/check-infisical-env.py` (CI step "Infisical environment lint") fails on anything that would select a non-prod environment:  `INFISICAL_ENV` / `INFISICAL_ENVIRONMENT` set to `dev` or `staging` in an env file (`.cursor/infisical.env`, `.env.example`), a `:-dev` / `:=dev` fallback or `--env=dev` in a `cursor-cloud-start.sh`, and a `.infisical.json` whose `defaultEnvironment` is not `prod`.  `--fleet` lints every repo under `~/Code` as it is on `origin/main` (add `--fetch` to refresh first).  A line that truly needs the word carries `infisical-env: allow` with a reason.  This repo's CLI callers (`scripts/fleet_knobs`, `scripts/fleet_infisical.py`) always pass `--env=prod` and `--projectId` themselves, so it has no `.infisical.json`;  a repo that relies on one gets it with `"defaultEnvironment": "prod"`, because the CLI's own default is `dev`.

**The machine-identity gate.**  `python3 scripts/check-infisical-machine-identity.py` (CI step "Infisical machine-identity lint") fails any repo that authenticates to Infisical with a machine identity:   a universal-auth login endpoint, the Infisical CLI's universal-auth method, the literal `machine-identity` used as an auth method, or a retired machine-identity credential name bound to a value.   A name that is only an element of a strip or refuse list, or the value of a constant such a list is built from, is compliant;   so is a line that names the machine identity for a good reason and carries the marker `infisical-machine-identity: allow`.   `--fleet` sweeps every repo under `~/Code` as it is on `origin/main` (add `--fetch` to refresh first) and prints `path:line: message`   without echoing the offending line, because a line can hold a secret.   The rule is the enforcement half of the service-tokens-only policy:  a repo that still reaches for a machine identity fails CI instead of waiting to be found.   Tests: `python3 scripts/test_check_infisical_machine_identity.py`.

## Local dev

Copy `.env.example` (non-sensitive keys) and set the secrets in your shell, or bind the service's own scoped service token as `INFISICAL_TOKEN` and leave `INFISICAL_ENVIRONMENT` unset (it is `prod`).  Local runs read prod, so treat the secrets there as live.  Any other slug is refused:  `init()`, `set()` and every fetch raise `SettingsError` before the network, `refresh()` logs the refusal and keeps the last-known-good cache, and `configure()` leaves the previous settings in place.  Never commit real values.

## Secrets and service tokens

There is no shared reader any more.  `fleet-secrets` is retired:  the CLI, its package (`scripts/fleet_secrets/`), its entry point (`scripts/fleet-secrets`) and its installer are gone from this repository, from the release bundle and from both hosts (owner directive, Tue, Nov 17, 2026).  The contract is `docs/FLEET-SECRETS-RETIREMENT.md`, and this section is the cookbook that follows it.

**The grant.**  Each consumer holds its own scoped, read-only service token, named `<consumer>-ro`, scoped to exactly one project, environment `prod` and one folder.  A consumer that reads two folders gets two tokens, one per folder.  It never gets a shared grant, and it never reads another consumer's token.

**The store is the consumer's own.**  On the Mac: the owner's login keychain, one generic-password item, service `infisical-service-token`, account `<consumer>-ro` (`/usr/bin/security find-generic-password -s infisical-service-token -a <consumer>-ro -w`).  On a server: a file owned by the consumer account, mode 0600, inside a parent directory of mode 0700, at `~/.config/infisical/tokens/<consumer>-ro.token`.  A token is never in another consumer's store, never in the retired reader, never in a repository and never on a command line.

**The read is direct and scoped.**  The consumer calls the Infisical raw-secret route with its own token:

```
GET {INFISICAL_API}/api/v3/secrets/raw/{name}
    ?projectId=<project id>&environment=prod&secretPath=<folder>
Authorization: Bearer <token>
```

**Auth, one route (for the shared command).**  Each process requires the consumer's own scoped read-only service-token binding, including interactive terminal reads.  `INFISICAL_TOKEN` binds Fleet-OPS; `INFISICAL_AI_FLEET_COORDINATOR_TOKEN` binds AI Fleet Coordinator.  `INFISICAL_WRITE_TOKEN` is a separate writer used only by `set`.  With no reader token, the mode is `missing` and `get` and `names` fail with `service-token-required`; a TTY does not authorize a CLI-login fallback.  The shared command in `scripts/fleet_infisical_cli.py` uses `scripts/fleet_infisical.py`.  No universal-auth identity (`INFISICAL_AUTOMATION_CLIENT_ID` and `_SECRET`), login session, Keychain item or credential-file discovery supplies a missing binding.  The retired Keychain identifiers remain compatibility constants, and `doctor` reports the chosen `auth_mode`.  `run` never passes an authentication token on.  New consumer purposes still require the owner's approval; provision the approved narrow grant under the `service-tokens` skill and record it on the service-tokens tab of the fleet references workbook.  Preserve a host's working route until its replacement binding is verified.

**Safety of the shared command.**  One fetch per process, values only in memory, never written to disk, a log or stderr.  The CLI's stdout and stderr are captured, never echoed, so a failure is a reason token (`cli-missing`, `timeout`, `exit-1`, `bad-output`, `login-failed`).  A value that is still `${...}` after expansion stops the command and names the key (exit 5).  `get` and `run --only` validate values and reject unresolved references only for the selected keys; `doctor` checks all values in its selected route.  `names` reads key metadata only, without fetching or validating values, so an unresolved value does not prevent listing its name.  Both `get` and `run --only` deduplicate names and accept at most 16 distinct keys; a larger selection exits 2 before credential resolution or provider access and never falls back to a bulk folder read.

The shared client is `scripts/fleet_infisical.py`, and it stays.  `fetch_verified(name, folder, env, token)` performs the read and checks the answer's own provenance (workspace, environment, secretPath, secretKey and shared type), so a value from the wrong place fails closed.  `token_from_store(account)` reads the consumer's own store and says which refusal it was (`ok`, `no-token`, `keychain-locked`, `token-unreadable`).  `fetch_scoped(name, folder, account)` does both and returns the value and a status (`ok`, `absent`, `forbidden`, `no-token`, `keychain-locked`, `token-unreadable`, `failed`).  A consumer that lives outside this repository calls the same route itself, with the checks its own code needs;  `scripts/mac-resource-watch.py` is the reviewed precedent for that shape.

**The consumer's own scoped token is authoritative.**  The credential for a folder is the consumer's own scoped service token, read from the consumer's own store.  The environment is never a source for it:  the consumer's own store is the only source, and the one bootstrap binding a host keeps to reach Infisical is a reader and not a copy of a value;  it never outranks the store.  A hand-set environment value must never replace the reviewed, scope-limited grant, and the read's own scope check still decides whether any token may read a folder at all.

**The store is read first, and a bound copy has to prove itself.**  The shared client's `consumer_binding(account, path, env, project)` resolves a consumer's
own grant for every consumer in this repository:  the consumer's own store answers first, and an
environment binding is a second source only when the token's own grant metadata proves it is that
consumer's narrow grant.  The workspace must be the project, the permissions must be exactly `read`, the
granted folder must be exactly the one the consumer reads, and the token's own name must be the
consumer's account.  A general binding scoped to `/` or to several folders fails that check, so it can no
longer serve a consumer, and a bound copy of the consumer's own grant still works.  The refusal
names the account the operator has to provision and which refusal it was.

A value is not a source either.  A name a consumer resolves (the recall bearer, the Operator's
notes key) comes from Infisical through that consumer's own grant.  The environment is never a
source for a value:  a name the grant does not hold stays absent,  and the consumer says which
one it was.  The FleetLink seat token is the one documented exception,  and it is narrow: 
its own reader grant (`fleetlink-ro`) has to be in place before the environment is consulted at
all,  so a hand-set copy never stands in for the reviewed grant.

**No fallback and no cached copy.**  There is no route to a shared reader, to a machine identity, to the retired System Keychain identity item or to a cached value.  A missing token, a locked keychain, a 403 or a 404 yields nothing, and the consumer says which of those it was.

An operator reading one value by hand uses the Infisical CLI session (`infisical export`), read-only, and never for automation.  A write goes through the Infisical CLI or the API with a separate writer token bound to that one consumer;  there is no general write path any more.

### Reading a secret

**(a) A script that needs one value.**  The consumer resolves its own token from its own store and calls the shared client:

```python
import sys
sys.path.insert(0, "/path/to/AI-Fleet-Coordinator/scripts")
from fleet_infisical import fetch_scoped

value, status = fetch_scoped("TARGET_KEY", "/folder", "consumer-ro")
if status != "ok":
    raise SystemExit("secret read failed: " + status)
```

Never `echo` the value, never put it in argv, and never write it to a log or a transcript.

**(b) A program that needs a few values.**  It resolves them at start with the same call, holds them in memory, and never writes them out.  No value is read from the environment at all:  the consumer's own store is the only source, and the token is never a fallback for a hand-set value.

**(c) A consumer on a server.**  The same client and the same shape, with the token in the 0600 file the store table above names.

**The accounts this repository's consumers name.**  Each consumer names the account it reads, and the account is the token's own name in Infisical:
`zulip-ro` (`/zulip`), `zulip-operator-ro` (`/zulip_operator`), `wake-ro` (`/wake`),
`zulip-provision-ro` (`/zulip_operator`), `zulip-linkifiers-operator-ro` (`/zulip_operator`),
`zulip-linkifiers-zulip-ro` (`/zulip`), `zulip-linkifiers-root-ro` (`/`),
`outbox-bridge-ro` (`/zulip`), `fleet-work-backup-ro` (`/global-api-keys`), `install-seat-key-ro` (`/global-api-keys`),
`install-seat-key-zulip-ro` (`/zulip`), `fleetlink-ro` (AI Fleet Coordinator, `/fleetlink`),
`fleet-rag-fleetops-ro` (`/global-api-keys`), `notes-client-ro` (AI Fleet Coordinator, `/`)
`notes-operator-ro` (AI Fleet Coordinator, `/operator`), `alert-ingress-selftest-ro`
(AI Fleet Coordinator, `/zulip`) and `sheet-read-ro` (`/google-sheets-sa`).  A consumer that
reads a folder it does not name is refused, and the refusal names the account to provision.

**Setup for a new consumer** (agents may do this themselves, owner rule of Nov 11, 2026):  mint one scoped service token with the Infisical CLI under the `service-tokens` skill, one project, environment and folder, read-only unless a write is proven necessary, with a recorded finite or explicitly non-expiring lifetime.  Store it only in the consumer's own store (a root-only file or the platform's secret store), bind it to that consumer as `INFISICAL_TOKEN`, verify its exact scope in both directions, and log it on the service-tokens tab of the fleet references workbook.  Do not create a universal-auth machine identity and do not seed a Keychain with one.

**Where the values live.**  Project Fleet-OPS, environment `prod` (the only one;  a non-prod `INFISICAL_ENVIRONMENT` or `INFISICAL_ENV` is refused).  Root `/` holds every key as an Infisical reference that expands to the real value, under the names the flat file used.  Folder `/global-api-keys` holds the same values as plain secrets.  Every key in the flat file is at root (checked Sun, Oct 18, 2026:  eleven names that were missing, the `SIMPLE_TOOLS_*`, `B2_*_BUCKET_NAME` and `USAGE_*` tokens, `ANTIGRAVITY_INGEST_TOKEN` and `PAGERDUTY_API_KEY`, now have root references), so a folder is only needed for keys that live in a folder alone.  The repo is public, so the project id is never committed:  it comes from `INFISICAL_FLEET_OPS_PROJECT_ID`, then the first line of `~/.simple-tools/fleet-ops-project-id` (the same two sources and error text as `scripts/simple_tools/zulip.py`), and the read fails closed when neither holds a UUID.

**Safety.**  A consumer fetches once per folder per process, holds the value in memory, and never writes it to disk, a log or stderr.  The value never appears in an error message:  an error names the key, the folder or the status only.  A value that is still `${...}` after expansion fails the read and names the key.

## Brokering credentials to agents

A consumer's own scoped service token injects values into a process it starts.  A **broker** is the other shape:  the agent never receives the value, only a placeholder, and a proxy attaches the real credential to the outbound HTTPS request.  Infisical ships two, and they are not interchangeable.

| | Agent Proxy | Agent Vault |
|---|---|---|
| Command | `infisical secrets agent-proxy run \| start \| connect` | `infisical agent-vault proxy \| run` |
| Sandbox | `run` sandboxes on macOS (Seatbelt) | no sandbox |
| Agent credential | universal-auth client id and secret | time-bound session token over a named access bundle |
| Plan | any plan | Pro add-on, 5,000 brokered requests a month included, then $2 per 1,000 |
| Infisical's guidance | local sandboxed proxy, or dynamic secrets | **recommended for new setups** |

This fleet does not mint a universal-auth client id or secret for Agent Proxy.  A consumer's own scoped service token is the route.

Measured on this Mac, Oct 18 (OPS-818):  the `run` sandbox denies `~/.infisical`, `~/.ssh`, `~/.aws` and `~/.config/gh` but **not** `~/.secrets`, `~/Library/Keychains`, `~/.codex/config.toml` or `~/.claude.json`, and it has no deny flag;  `127.0.0.1` is unreachable inside it even with `--allow-host`, so local MCP servers and hooks break;  `--unmatched-host block` works;  and the first run writes `~/.infisical/agent-proxy/local-ca.{crt,key}`, which expires in about a week.  Agent Vault has no sandbox and `--no-proxy` always merges `localhost` and `127.0.0.1`, and its CA is fetched per run with optional `--ca-fingerprint` pinning.

Not everything can be brokered.  A broker attaches a header to an HTTPS request, so App Store Connect (a JWT signed by the p8), the Google service-account JSON, OAuth refresh tokens, IMAP/SMTP app passwords, certificates and private keys, and every loopback service are out of its reach and stay on a direct scoped read.  `docs/plans/2026-10-18-fleet-ops-brokerable-host-map.md` classifies all 667 keys in Fleet-OPS `prod` by host, scheme and whether a broker can carry them, and names two `/agent-proxy` identities from a pilot that is not a current credential route.  Adoption plan and phase gates:  `docs/plans/2026-10-18-infisical-agent-proxy-adoption.md`.

## Mac `global-api-keys` sync (retired, AFC-359)

The LaunchAgent `com.jay.infisical-secrets-sync` used to copy a few Infisical secrets into `~/.secrets/global-api-keys`.  Nothing reads that file (OPS-818), and the sync would refill the folder after it is archived, so `bash scripts/retire-secrets-dir.sh bootout` stops it and moves its plist, script and the one-time seeder `~/apps/infisical-sync` to `~/apps/_retired/` (the script, its plist template and its test are removed from this repo).  The keys it carried (the restic and B2 `fleet-work-backup` keys, the Cloudflare token) are read with the consumer's own scoped service token from Fleet-OPS root.

## Retiring `~/.secrets` (AFC-359)

Owner ruling (2026-10-18):  nothing on this Mac or in a fleet repo reads `~/.secrets`;  every value lives in Fleet-OPS (prod) and is read with the consumer's own scoped service token (the consumer's own scoped service token, read from the consumer's own store, read from the consumer's own store and never from the environment, then a loud failure that names the folder and key, never a fallback to a file).  Jay decides when the folder is deleted;  agents never delete it.

| Old file or folder | Infisical folder (Fleet-OPS, prod) |
|---|---|
| `Zulip/<Bot>-zuliprc` | `/zulip`, keys `<BOT>_ZULIP_EMAIL`, `_KEY`, `_SITE` |
| `ZulipAdmin/realm-admin.zuliprc` | `/zulip_operator`, `ZULIP_OPERATOR_*` (the realm-admin bot, role administrator) |
| `Linear/<SEAT>.env` | `/linear`, `<SEAT>_LINEAR_CLIENT_ID` and `_CLIENT_SECRET` |
| `appstore-connect.env`, `AuthKey_*.p8` | `/asc` (`ASC_KEY_ID`, `ASC_ISSUER_ID`, `ASC_KEY_P8`);  per-key `.p8` folders `/authkey-<id>-p8` |
| `ios-distribution.p12`, `ios-dist-p12-pass`, `apple-certs` | `/mac-certs` (`IOS_DISTRIBUTION_P12_BASE64`, `IOS_DIST_P12_PASSWORD`), root `IOS_DIST_P12_PASS` |
| `botfleet-developer-id-export-*/` | `/botfleet-developer-id-export` (`DEVELOPER_ID_P12_BASE64`, `P12_PASSWORD`) |
| `google-sheets-sa.json` | `/google-sheets-sa`, `GOOGLE_SHEETS_SA` |
| `grok-acp.env`, `senate-relay.env`, `icloud-mail.env`, `provider-knob-sync.env` | `/grok-acp`, `/senate-relay`, `/icloud-mail`, `/provider-knob-sync` |
| `simple-tools.env`, `fleetlink-auth.env`, `fleetlink-handbook.env`, `fleet-share-hmac.env` | `/simple-tools`, `/fleetlink-auth`, `/fleetlink-handbook`, `/fleet-share-hmac` |
| `usage-monitor*.env`, `backblaze-*.env`, `ct-r2-weekly-archive.env` | `/usage-monitor`, `/usage-monitor-bills`, `/backblaze-monitor`, `/backblaze-app-keys`, `/ct-r2-weekly-archive` |
| `composio-session-id` | `/composio-session-id`, `COMPOSIO_SESSION_ID` (line 1 the session id, line 2 the MCP url) |
| `global-api-keys` | root `/` and `/global-api-keys` |
| (BotFleet webhook receivers, AFC-359) | `/botfleet-github-webhooks` (new);  `/botfleet-firefighter-webhooks` and `/botfleet-housekeeper-webhook` rotated after a path leaked into a proxy log |

The names for every other file match its name (lower case, dashes), with one folder per file.

**State is not a secret.**  A file that a program rewrites while it runs (Echo's OAuth bundle, watermarks, health files, token caches) lives outside `~/.secrets`:  `~/.simple-tools/echo`, `~/.simple-tools/echo-linear`, `~/.cache/fleet-linear/` (directories 0700, files 0600).  `ECHO_OAUTH_JSON` in `/simple-tools` is only a bootstrap seed and goes stale on the first token refresh.

**Cutover** (`scripts/retire-secrets-dir.sh`, tested by `scripts/test-retire-secrets-dir.sh`, allowlist `scripts/retire-secrets-dir.allow`).  The script never deletes anything.

1. `bash scripts/retire-secrets-dir.sh check`  lists every reader left in the repos (on `origin/main`) and on the Mac, every symlink that points into the folder, and every process that holds a file open there.  Output is paths and line numbers only.
2. `bash scripts/retire-secrets-dir.sh bootout`  stops and disables `com.jay.infisical-secrets-sync`, the one writer.
3. `bash scripts/retire-secrets-dir.sh archive --rename`  copies the folder into an AES-256 encrypted disk image in `~/Documents` (you type the passphrase twice), verifies the image by mounting it read-only and comparing it with the folder, then renames the folder to `~/.secrets.retired-<stamp>`.  `rollback` puts it back and re-enables the writer.
4. After a quiet day, delete the renamed folder yourself.  The script prints the command and never runs it.

**fleet-work-backup is retired (owner ruling 2026-10-19).**  It was never installed on this Mac and its restic repository has zero snapshots, so OPS-907's backup never ran.  The B2 bucket named by `B2_FLEET_WORK_BUCKET_NAME` is left in place and empty, and the code stays in the repo (`scripts/fleet-work-backup/`) with nothing scheduling it.  Do not describe backups as working.

## Hosted CLAUDE Zulip identity (AFC-296)

Canonical location: AI Fleet Coordinator, `prod`, `/zulip`.  These inventory
entries already exist, as confirmed by the owner.  Worker provisioning remains
unconfirmed.

| Key | Kind | Status |
| --- | --- | --- |
| `ZULIP_CLAUDE_EMAIL` | env config | Owner-confirmed existing entry; expected `claude-bot@simplewithus.zulipchat.com` |
| `ZULIP_CLAUDE_API_KEY` | secret | Owner-confirmed existing entry; Worker provisioning unconfirmed; never copy to source, chat or a client |

The Worker uses these same canonical names: var `ZULIP_CLAUDE_EMAIL` and secret
`ZULIP_CLAUDE_API_KEY`.  After authorization, the owner-operated installer
verifies the stored identity and provisions the Worker secret.  Its live
identity check requires the CLAUDE bot and member role 400 before writing.
See [the CLAUDE rollout](scripts/simple-tools-mcp/DEPLOY.md#add-hosted-claude-afc-296).

## Server fleet-tools update signal (2026-10-19)

AFC `prod` `/fleet-cli` holds the three values the GitHub workflow `fleet-cli-server-update.yml` uses to tell the Hetzner server to move its fleet-tools checkout (`docs/protocols/fleet-cli-from-git.md`), copied to repository secrets of the same names:

| Key | Kind | Notes |
|---|---|---|
| `FLEET_CLI_UPDATE_SSH_KEY` | secret | An ed25519 private key.  Its public half is in the server's `/root/.ssh/authorized_keys` with `restrict` and a forced command that only starts `fleet-cli-git-update.service`. |
| `FLEET_CLI_UPDATE_HOST` | private infrastructure | The server's address, kept out of this public repo. |
| `FLEET_CLI_UPDATE_KNOWN_HOSTS` | public | The server's host key line, so the workflow checks the host strictly. |

Rotate by minting a new key, replacing the `authorized_keys` line and both copies.  The repository variable `FLEET_CLI_SIGNAL_ENABLED=true` turns the workflow on.

## Fleet Tools Doctor (AFC-1000)

AFC `prod` `/fleet-tools-doctor` holds `FLEET_TOOLS_DOCTOR_PROBE_SEATS`, the list of seats approved for hourly read-only probes through their assigned hosted adapters.  The doctor uses its own exact-folder reader and checks the value fresh on each run.  An empty list disables scheduled probes.  Muster receives the resulting statuses through the server report.

## FleetLink agent server credential (AFC-328)

Canonical location: AI Fleet Coordinator, `prod`, `/fleetlink`.

| Key | Kind | Status |
| --- | --- | --- |
| `FLEETLINK_AGENT_SECRET` | secret | Created and read back 2026-10-15.  Installed as Worker secret `FLEETLINK_AGENT_SECRET` on `simple-tools-mcp`.  FleetLink's own `DEPLOY.md` lists its matching shared secret as retired and deleted.  Never copy it to source, chat or a client. |
| `FLEETLINK_TOKEN_<SEAT>` | secret | One per fleet bot (hyphens as underscores, such as `FLEETLINK_TOKEN_GROK_WEB`):  that bot's FleetLink API token, minted to follow Jay's limits as they change.  Read by the Simple-Tools Worker (bundled as `FLEETLINK_SEAT_TOKENS`) and written to `~/.secrets/FleetLink/<SEAT>.env` on hosts where the seat runs `fleetlink`.  No expiry. |

The stdio Simple-Tools server (`simple-chat mcp`, every Mac and server seat) serves the `fleetlink_*`
tools too, as each identity's own FleetLink bot and never with `FLEETLINK_AGENT_SECRET`.  The seat's
token comes from this folder first, through the reader's own scoped grant (`fleetlink-ro`, AI Fleet
Coordinator prod `/fleetlink`, read from the consumer's own store);  an environment value is a second
source only when that grant is in place, so a hand-set copy never stands in for the reviewed grant.
The Simple-Tools MCP Worker sends it, with the acting seat in `X-Fleet-Seat`, to
FleetLink's `/mcp`, which maps each seat to its own FleetLink agent account.
Rotate both Workers from this one value, FleetLink first.  See
[the FleetLink runbook](scripts/simple-tools-mcp/DEPLOY.md#fleetlink-afc-328).


## WhatsApp Wake Bridge (AFC-477, Not Provisioned)

The owner selected dedicated read-only service tokens in AFC.  This supersedes the earlier machine-identity/Fleet-OPS proposal; no credentials have been provisioned.  Bridge and binder use exact AFC `prod` `/jet`.  Operator uses the separate sibling AFC `prod` `/operator-jet-wake`, containing only its distinct signing key and literal Worker URL.  No machine identity, project-wide grant, Operator read/write token or plan purchase is involved.

| Name | Source | Consumer |
|---|---|---|
| Existing `WHATSAPP_API_KEY`, unchanged | AFC prod `/jet` | Sole poller and supervised binder only |
| `WA_BRIDGE_HMAC_KEY_JET` | AFC prod `/jet` | Poller/binder and existing Worker |
| `WA_OWNER_BINDING_JET` | Verified private binding | Worker only |
| `WA_AGENT_HASH_JET`, `WA_SENDER_HASH_JET`, `WA_STATE_DIRECTORY` | AFC prod `/jet` | Sole poller |
| `WHATSAPP_BRIDGE_ENABLED`, `WHATSAPP_BRIDGE_WAKE_ENABLED` | Approved exact `on` settings | Bridge/Worker as applicable; default off |
| `WA_OPERATOR_HMAC_KEY_JET` | AFC prod `/operator-jet-wake` | Operator client and existing Worker |
| `WA_WORKER_URL` | Literal origin in both folders | Respective client |

Approved bootstrap tokens expire 90 days after provisioning and are server-scoped to `read` on one literal prod folder each, without wildcards, children or write grants.  Root-only systemd credentials deliver only the mode-specific token.  `launch.py` rejects ambient/shared auth; the reviewed consumer read strips bootstrap authentication before it hands a value to a child process.  Operator receives no Meta key, owner-ingestion key, private owner binding or AFC `/jet` read grant.  Scope receipts and negative reads remain required before activation; mock tests are not proof of live provider permissions.  Expiry stops future loads, not keys already held by a running process.

No daily wake quota is introduced.  The [bridge runbook](scripts/whatsapp_bridge/README.md) gives exact token names, expiry, protected storage, recipients and action-time approval steps.  The parent relayed owner approval for the bounded 90-day token setup; provisioning and activation still await required CI/review readiness and coordination.  Neither client receives renewal or credential-management permission.

### Server consumers

The retired reader's package took its Linux bootstrap entrypoint with it, so there is no shared entrypoint left to install.  A server consumer holds its own scoped read-only service token in its own store, at `~/.config/infisical/tokens/<consumer>-ro.token`, mode 0600 inside a 0700 directory, and reads through `scripts/fleet_infisical.py` (`token_from_store` and `fetch_scoped`) or the same raw-secret route.  There is no bootstrap token file, no client id, no client secret and no universal-auth login anywhere on the route;  a host that still holds one of those is a retirement item, not a pattern.  Applying this on a host, and checking that host's tools, is separate from source review and tests.
