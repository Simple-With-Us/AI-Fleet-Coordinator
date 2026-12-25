# Credential Renewal

AFC-1089 and AFC-1004.  Jay, December 24, 2026:  "things like linear key should be refreshed automatically by deterministic code and other keys and tokens for fleet agents and tools".

## The Job

`scripts/operator/linear_tokens/credential_renewal.py` runs on the server every hour (`scripts/systemd/credential-renewal.timer`, a system unit that runs as the owner's account).  It makes no model calls.

- **Renews what code can renew.**  Today that is the Operator's Linear app token, which the Operator's Zulip-to-Linear comment mirror reads.  A token with less than 10 days left, or one Linear refuses, is replaced:  the job mints from the Operator's own client pair with its one scope string, `read,write`, checks that the new token is the pinned Operator app actor, writes it to Infisical, then reads it back and checks it again.  It never revokes the old token, because Linear lets tokens of the same scope coexist.  A failure before the write leaves the stored token, the last known good one, in place.  A failure after the new token is stored (writing its expiry, or the read-back check) leaves the new token stored and is reported as a partial renewal, so the owner hears about it.
- **Watches what code cannot renew,** from metadata only, never a value:
  - every Infisical service token on the server that has a metadata sidecar in `~/.config/infisical/`;
  - every other live token in the Fleet Reference sheet's `Infisical Service Tokens` tab, which covers the Mac's keychain tokens and the server tokens without a sidecar (read through Fleet-OPS's one sheet client, with the job's own `credential-renewal-sheet-ro` token);
  - the server's Claude Code sign-in (`claude auth status` reports its expiry) and Codex sign-in (`codex login status`).
  One within 30 days of its expiry is a warning, and one within 7 days a failure.  A registry row that is still called live after its grant expired is a warning, and so is one with under a day left (almost always a deliberate short grant).
- **Tells the owner once.**  The results go to `~/.local/state/fleet-tools/credential-renewal.json`.  `fleet-tools-doctor` turns each failure into a FAIL row with fixed words.  Its change posting reports a failure when the set of failures changes, not on every run.  A job that stops reporting for over 3 hours 15 minutes (about three missed hourly runs) is a failure too.
- **Bridges the listener.**  The deployed listener keeps a healthy mirror engine when it reloads, and builds a new one only after the old one stops.  The renewed token is stored ten days early, so the old one keeps working until it runs out.  When the mirror then stops and the stored token works, the job sends the listener one SIGHUP, at most once an hour, and the timer adds no random delay, so runs stay an hour apart.  The mirror's own catch-up posts whatever it missed, so the gap is under an hour and loses nothing.  ECHO's PR #3281 (in-daemon renewal from the client pair) removes the gap entirely.

Its Infisical access is two scoped service tokens of its own, both registered in the Fleet Reference sheet:  `operator-linear-renewal-rw` (AI Fleet Coordinator, prod, exactly `/linear`, read and write, expiring June 22, 2027) and `credential-renewal-sheet-ro` (Fleet-OPS, prod, exactly `/google-sheets-sa`, read, expiring December 24, 2027).  The job reads only the names it needs and never lists a folder.

Every minter of an app uses that app's one scope string, because Linear treats a different string as a new grant and revokes the app's other tokens.  `OPERATOR` is now in `SEAT_SCOPES` (`refresh.py`), `SEAT_MINT_SCOPES` (the board CLI) and `SEAT_MINT_SCOPES` (`src/linear.js`), all as `read,write`.

## Rejected Credentials

An expiry date cannot show that a credential was revoked, rotated away or replaced early.  So the job also checks, every run, that the credentials it uses still work:

- the Operator's Linear app token is asked for its viewer every run, and one Linear refuses is renewed whatever its expiry says (Linear revokes an app's tokens early when another minter uses a different scope string);
- its own two Infisical service tokens are asked about themselves (`GET /api/v2/service-token`, metadata only).  A 4xx answer, or a token missing from the store, is a FAIL row (`its service rejects it, so it must be replaced`);  a check that did not finish is a warning.

It never asks a vendor with another consumer's credential, so another app's vendor token that its vendor rejects is not caught here.  Catching one needs a read grant on that app's folder for this job, one narrow service token per project and folder, which is the owner's call.

## Alerts That Hold Until Fixed

AFC-1103.  An alert clears only when the problem is fixed, never because a check changed its mind:

- **A failing grant stays failed.**  A credential that failed (within 7 days of its end) stays failed through its last day and after it has expired, as long as the registry still calls it live.  The registry row's own status has to say the grant ended (revoked, deleted, expired, or superseded without "stays live") before the alert clears.  A grant first seen with under a day left, or already expired, is still a warning:  that is a deliberate short grant or a stale registry row.
- **An unread registry keeps the failures.**  When the Fleet Reference sheet cannot be read, the failed registry rows of the last run are kept as they were, so an unread sheet never posts an all-clear.
- **Every live grant is watched.**  A registry row is skipped only for the same grant a server sidecar covers (the same name and token id), or by name only when the row's own id cannot be read;  a row with a readable id is watched even beside a sidecar of its name that has no id.  A grant that was superseded but "stays live until the consumer is rebound" is live.  The reader now keeps 400 characters of each status, not 40, so those words are seen.
- **No answer is not a refusal.**  HTTP 408 and 429, a 5xx, a reset connection or a server that hung up is a check that did not finish, never a rejected token, and Linear's rate limit never starts a renewal of a token that has time left.  A check that has not finished for about six hours (90 minutes for the mirror) becomes a failure, so a watch that quietly stopped is posted.
- **The Linear comment mirror is a row** (`linear-mirror`).  Running, or switched off on purpose, is fine.  The planned monthly bridge, when the job asks the listener to rebuild a stopped mirror, is a warning for that run.  A mirror still stopped after that, never built, or whose token does not work is a failure.
- **The wake router's TLS certificate is a row** (`certificate:wake-router-tls`, read from `/etc/afc-wake-router/tls/cert.pem`), from its end date only (`openssl x509 -enddate`);  the key is never read.  This job does not renew it:  `tailscale cert` refuses this account ("Access denied: cert access denied", checked December 24, 2026), because the Tailscale daemon has no operator user.  The narrow root timer `afc-wake-tls-renew` (AFC-1111) renews it instead, restarts the front only when it changed, and checks the front serves it;  `docs/operator-wake-canary.md` has the design and the install steps.  Until the old home copy is removed it is watched too (`certificate:wake-router-tls-home-copy`).
- **A crash is not a success.**  An uncaught error exits 70, which the units do not accept, and writes a failed `renewal-run` row beside the last run's rows.  Both HTTP helpers treat `OSError` and `http.client.HTTPException` as no answer.  The doctor posts its own crash once, naming the run kind:  the hourly run records it in `~/.local/state/fleet-tools-doctor-crash.json`, the 10-minute listener run in `~/.local/state/fleet-tools-doctor-listener-crash.json`, and each kind clears only its own record when it next completes.
- **Told once.**  A credential within 30 days of its end, a seat whose wakes keep dying (5 or more dead in a day), and wakes held for review for over a day are notices:  the doctor posts each one once when it first appears, with no tag, and again only after it went away and came back (`fleet-tools-doctor-notices.json`).  Nothing here expires, retries or assigns a held wake.
- **The listener every 10 minutes.**  `scripts/systemd/fleet-tools-doctor-listener.timer` runs `fleet-tools-doctor.py --listener-only --post`, which reads only the listener and posts through the same change posting as the hourly run, merged with the standing failing set, under one lock.  It is a system unit (it needs `/etc/fleet-services/doctor.env`), so a person with root installs it once.

## Inventory

How each credential the fleet's agents and tools depend on expires, and what renews it.  Values are never recorded here.  "Not checked" means nobody has verified it for this document.

| Credential | How it expires | Code can renew? | What renews or watches it |
| --- | --- | --- | --- |
| Operator Linear app token (`LINEAR_OPERATOR_DEVELOPER_TOKEN`) | 30 days (client credentials) | Yes | This job.  It ran out on about December 11, 2026, which stopped the mirror until December 24. |
| Seat Linear app tokens | 30 days (client credentials) | Yes | The Mac job `com.jay.operator-linear-token-refresh` (`refresh.py`, daily at 4:17 AM, AFC-980 and AFC-992), the hosted Worker on demand, and the board CLI (`LINEAR_<SEAT>_CACHE_TOKEN`) |
| `LINEAR_OPERATOR_CACHE_TOKEN` | Holds no current token (last written November 6, 2026) | Not needed | Nothing.  No consumer of it was found. |
| Infisical service tokens, every host | Finite, or none, per token | No (minting needs the owner's Infisical login) | Watched by this job, from server sidecars and the Fleet Reference sheet |
| Wake router TLS certificate (`/etc/afc-wake-router/tls/cert.pem`) | Let's Encrypt through Tailscale, 90 days | Yes, by a root timer (`tailscale cert` refuses this account) | The root timer `afc-wake-tls-renew` (AFC-1111) renews it daily when due;  this job watches its end date |
| GitHub App installation tokens | 1 hour | Yes | The git relay mints one per call |
| Zulip bot API keys | No expiry unless regenerated | Not needed | Nothing to renew |
| Claude Code sign-in on the server | `loginExpiresAt` from `claude auth status` | No (a person signs in) | Watched by this job |
| Codex sign-in on the server | No expiry reported by `codex login status` | No | Watched by this job (signed in or not) |
| Z Code sign-in on the server | Its CLI has no status command, and its credential file is never opened | No | Not watched |
| MiniMax, and every sign-in on the Mac | Not on the server, or not reachable from it | No | Not watched |
| Fleet Tools seat bearers (`~/.secrets/fleet-tools/<seat>`) | Not checked | Not checked | `fleet-tools-doctor` reports whether they work |
| Cloudflare, Sentry and Coolify API tokens (Fleet-OPS folders such as `/cloudflare`, `/coolify`, `/global-api-keys`) | Not checked | No | Not watched.  Reading their expiry needs each token, and a reader for those folders is more than one narrow grant per project allows. |
| Sentry read tokens (`SENTRY_READ_TOKEN` in socratic-trade and in usage-monitor, and AI Fleet Coordinator `/fleet-doctor-sentry` `SENTRY_MONITOR_READ_TOKEN`) | No expiry of their own;  they stop working when revoked or rotated | No.  Sentry's API mints only `org:ci` org tokens, and only from a signed-in session or an OAuth app token with `org:tokens`;  a read token is made in Sentry's settings by an org Manager or Admin. | The doctor's `sentry:monitor-alerts` row reads with `SENTRY_MONITOR_READ_TOKEN` and fails, so it is posted, when Sentry refuses that token (HTTP 401 or 403).  socratic-trade's token, reported refused by Sentry (HTTP 401) on December 24, 2026, is not watched. |
| The listener's `OPERATOR_LINKIFIERS_INFISICAL_TOKEN` | Unset in the running listener | No | Nothing:  the Linear project linkifier webhook is off until it is bound |
| `fleet-secrets` on the server | The binary is gone (`docs/FLEET-SECRETS-RETIREMENT.md`) | Not applicable | Nothing reads the two settings that still name its wrapper |

## Running It By Hand

```sh
python3 -I scripts/operator/linear_tokens/credential_renewal.py --no-reload
```

It prints one line per credential, naming the credential and its outcome.  Exit 0 means every row is fine, exit 1 means a renewal failed or a credential is about to expire, and exit 70 means the job itself crashed.
