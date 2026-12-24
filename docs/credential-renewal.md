# Credential Renewal

AFC-1089 and AFC-1004.  Jay, December 24, 2026:  "things like linear key should be refreshed automatically by deterministic code and other keys and tokens for fleet agents and tools".

## The Job

`scripts/operator/linear_tokens/credential_renewal.py` runs on the server twice a day (`scripts/systemd/credential-renewal.timer`, a system unit that runs as the owner's account).  It makes no model calls.

- **Renews what code can renew.**  Today that is the Operator's Linear app token, which the Operator's Zulip-to-Linear comment mirror reads.  A token with less than 10 days left is replaced:  the job mints from the Operator's own client pair with its one scope string, `read,write`, checks that the new token is the pinned Operator app actor, writes it to Infisical, then reads it back and checks it again.  It never revokes the old token, because Linear lets tokens of the same scope coexist.  A failure at any step leaves the stored token, the last known good one, in place.
- **Watches what code cannot renew.**  Every Infisical service token on the server that has a metadata sidecar in `~/.config/infisical/` is checked.  One within 30 days of its expiry is a warning, and one within 7 days a failure.
- **Tells the owner once.**  The results go to `~/.local/state/fleet-tools/credential-renewal.json`.  `fleet-tools-doctor` turns each failure into a FAIL row with fixed words.  Its change posting reports a failure when the set of failures changes, not on every run.  A job that stops reporting for 36 hours is a failure too.
- **Bridges the listener.**  The deployed listener keeps a healthy mirror engine when it reloads, and builds a new one only after the old one stops.  So when the mirror has stopped and the stored token works, the job sends the listener one SIGHUP, at most once every 6 hours.  ECHO's PR #3281 (in-daemon renewal from the client pair) removes the need for this.

Its Infisical access is its own scoped service token, `operator-linear-renewal-rw`:  AI Fleet Coordinator, prod, exactly `/linear`, read and write, expiring June 22, 2027.  It is registered in the Fleet Reference sheet.  The job reads only the names it needs and never lists the folder.

Every minter of an app uses that app's one scope string, because Linear treats a different string as a new grant and revokes the app's other tokens.  `OPERATOR` is now in `SEAT_SCOPES` (`refresh.py`), `SEAT_MINT_SCOPES` (the board CLI) and `SEAT_MINT_SCOPES` (`src/linear.js`), all as `read,write`.

## Inventory

How each credential the fleet's agents and tools depend on expires, and what renews it.  Values are never recorded here.  "Not checked" means nobody has verified it for this document.

| Credential | How it expires | Code can renew? | What renews it today |
| --- | --- | --- | --- |
| Operator Linear app token (`LINEAR_OPERATOR_DEVELOPER_TOKEN`) | 30 days (client credentials) | Yes | This job.  It ran out on about December 11, 2026, which stopped the mirror until December 24. |
| Seat Linear app tokens | 30 days (client credentials) | Yes | The Mac job `com.jay.operator-linear-token-refresh` (`refresh.py`), the hosted Worker on demand, and the board CLI (`LINEAR_<SEAT>_CACHE_TOKEN`) |
| `LINEAR_OPERATOR_CACHE_TOKEN` | Holds no current token (last written November 6, 2026) | Not needed | Nothing.  No consumer of it was found. |
| Infisical service tokens on the server | Finite, or none, per token | No (minting needs the owner's Infisical login) | Watched by this job.  Tokens without a sidecar are not watched yet. |
| Infisical service tokens on the Mac (login keychain) | Finite, or none, per token | No | Not watched |
| GitHub App installation tokens | 1 hour | Yes | The git relay mints one per call |
| Zulip bot API keys | No expiry unless regenerated | Not needed | Nothing to renew |
| Fleet Tools seat bearers (`~/.secrets/fleet-tools/<seat>`) | Not checked | Not checked | `fleet-tools-doctor` reports whether they work |
| Cloudflare, Sentry and Coolify API tokens | Not checked | Not checked | Not checked |
| Claude, Z Code, MiniMax and Codex sign-ins (server and Mac) | Vendor sign-in sessions | No (a person signs in) | Not checked |
| The listener's `OPERATOR_LINKIFIERS_INFISICAL_TOKEN` | Unset in the running listener | No | Nothing:  the Linear project linkifier webhook is off until it is bound |
| `fleet-secrets` on the server | The binary is gone (`docs/FLEET-SECRETS-RETIREMENT.md`) | Not applicable | Wrappers that still exec it fail |

## Running It By Hand

```sh
python3 -I scripts/operator/linear_tokens/credential_renewal.py --no-reload
```

It prints one line per credential, naming the credential and its outcome.  Exit 0 means every row is fine, and exit 1 means a renewal failed or a credential is about to expire.
