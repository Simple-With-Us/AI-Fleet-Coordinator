---
name: deploy-verify
description: >-
  Verify production after a merge or deploy — per-app health URLs, Coolify vs Vercel vs library-tag, TestFlight freshness for iOS apps, backup continuity, and known failure classes.  Use after merging to main, after a Coolify/Vercel deploy, after a merge that touches an app's native iOS tree, when health looks stale, or when the owner asks if prod is up.  Do not treat Coolify API status as truth.
---

# Deploy verification (MC)

> **This install is for `MC`.**  This stamp names the copy, not your seat.  A seat Jay names, then a launcher seat, then whoami, beats this file.  If none of those is `MC`, stop: do not export `AGENT_SEAT=MC` and do not follow this file's branch, lane, or credential steps.  Legacy chat tag `[MC·session8]` (a search key only;  posts start with the fleet post header).  Notes `Muse Code`.  Branches `muse-code/`.  Lanes:  the path `lane new <Repo> <slug>` prints (`~/apps/lanes/<Repo>/muse-code-<slug>` on the Mac).  Do not inherit another seat's tag from a shared template.  Zulip bot for seat `MC`, credential in Infisical Fleet-OPS `/zulip` (`MC_ZULIP_EMAIL`, `MC_ZULIP_KEY`, `MC_ZULIP_SITE`).  The `simple-chat` CLI also writes the legacy tag `[MC·session8]`, a search key only, never the required post header.

> **Runtime (Muse Code).**  Muse Code (`muse` CLI) is the interactive terminal coding agent (`[MC]`).  Notes name `Muse Code`.  Branches `muse-code/`.  New lanes are made with `~/apps/lane new <app> <slug>` at `~/apps/lanes/<Repo>/muse-code-<slug>`, and `AGENT_SEAT=MC` comes from the `muse-seat` wrapper, never from a guess.  Start `muse` inside a lane; `muse -w` appears to make a worktree inside `~/Code/<App>/.muse/worktrees`, so do not use it.  Distinct from **Muse Assist** (`[MA]`, former tag `[MUSE]`), which is the cloud VM batch compute / creative assistant dispatched via Mac/iOS apps.  Project `AGENTS.md` and `CLAUDE.md` load automatically when the workspace is trusted in `~/.config/muse/trust.json`, and the user-level `~/.claude/CLAUDE.md` loads as a fallback.  Skills installed here (`~/.config/muse/skills`) shadow foreign personal skills.  Setup checklist: `docs/MUSE-ONBOARDING.md`.


Read `~/apps/COOLIFY.md` before poking the API (Mac only: the file exists only on the Mac, so on another host ask a Mac seat for the section you need, or record it as not checked).  Prefer **public health + `docker ps` on the box** over Coolify UI/API `status` (that field goes stale).

Production server (live since 2026-08-07): **`<PROD_ORIGIN_IP>`**.  Its host name and SSH key file are in the operator's private inventory (the `fleet-infra` skill), never in this pack.  SSH `ssh -i <PROD_SSH_KEY> root@<PROD_ORIGIN_IP>`.  Dashboard `https://host.jays.services`.

**Retired — do not use:** `<OLD_PROD_IP_RETIRED>`, `<ORACLE_IP_RETIRED>`, Oracle Tailscale `<TAILSCALE_IP_RETIRED>`, Coolify UUID `<OLD_ST_COOLIFY_APP_UUID>`, token name `COOLIFY_API_TOKEN` on the command line.

## Token split

| Key | Use |
|-----|-----|
| `COOLIFY_SERVER_STATS` | Read-only.  App server-stats panels.  Infisical metrics token. |
| `COOLIFY_AGENTS` | Full deploy/admin.  Agent ops only.  **Never** store this in Infisical as the app's `COOLIFY_API_TOKEN`. |

Load via env, not argv, and the environment carries only what the scoped read returned.  Names and one value come from the consumer's own scoped Infisical service token (the `service-tokens` pack), read from the consumer's own store and authoritative for its folder, through `scripts/fleet_infisical.py`;  the environment is never a source for it, the consumer's own store is the only source, the one bootstrap binding a host keeps to reach Infisical is a reader and not a copy of a value, and a hand-set environment value never replaces the reviewed, scope-limited grant;  there is no shared reader any more, and an operator reading one value by hand uses the read-only Infisical CLI session.  See `secret-safety`.

If Infisical still has `COOLIFY_API_TOKEN` for metrics, it must equal `COOLIFY_SERVER_STATS`.

## Per-app how merge becomes prod

| App | Production | Mechanism | Health |
|-----|------------|-----------|--------|
| ST | https://socratictrade.com | Coolify auto-deploy on `main`.  UUID `<ST_COOLIFY_APP_UUID>` (confirm live).  Merge == live — do **not** also click Deploy. | `curl -fsS -A 'Mozilla/5.0 (compatible; fleet-coolify/1.0)' https://socratictrade.com/api/health` |
| CT | https://congress.trade | Coolify auto-deploy (`app/**` / `services/**`).  UUID `<CT_COOLIFY_APP_UUID>`.  Worker `ship.sh` / `deploy.yml` is leftover. | `curl -sA 'Mozilla/5.0' https://congress.trade/api/health` (bare curl historically 403) |
| UM | https://usage.jays.services | Coolify webhook.  UUID `<UM_COOLIFY_APP_UUID>`.  Render and the Oracle auto-deploy timer are retired. | `curl -fsS https://usage.jays.services/api/health` and `curl -fsS 'https://usage.jays.services/api/ready?strict=1'` |
| DealDex | https://dealdex.net | **Vercel** on merge.  Do not Coolify.  `dealdex.vercel.app` is a different Next.js site. | `curl -sI https://dealdex.net` |
| Personal-Site | https://jays.services | Vercel behind Cloudflare.  Production git deploys only when `site/` changed, at most once per hour.  Previews skipped.  Do not create a second Vercel project. | `curl -sI https://jays.services` |
| CTS | published tag `vX.Y.Z` | Library.  Announce in the Zulip work topic, then tag.  Consumers pin the tag. | n/a |
| AFC | GitHub Pages digest | `fleet-activity-site.yml`, not Coolify. | `https://simple-with-us.github.io/AI-Fleet-Coordinator/` (the old Mac health check was retired 2026-10-19) |

Prefer live `GET /api/v1/applications` (via a helper that reads the token itself, or Coolify MCP) over memorized UUIDs.

The live sanctioned deploy paths are in `docs/protocols/production-deploys.md` (and this table + `~/apps/COOLIFY.md`, top section for the current server only; the Oracle body below the cut is historical).  `FLEET-PROTOCOL.md` is in this repository as a generated mirror of the Fleet-OPS handbook, but it holds no deploy-path table, so do not look for one there.

Steady state: ST/CT/UM auto-deploy via Coolify webhook; DealDex via Vercel; AFC digest via Pages; CTS via tag.  Announce-then-deploy (~10 min, one deployer) only for a **manual** Coolify/API click.  Do not double-trigger: Coolify cancel is unreliable.

Native iOS apps do not deploy through Coolify or Vercel.  Their production is TestFlight, verified in [section 5](#5-ios-apps-and-testflight-freshness).

## 1. App health (always start here)

ST fields are nested under `.checks` (camelCase):

```bash
curl -fsS -A 'Mozilla/5.0 (compatible; fleet-coolify/1.0)' https://socratictrade.com/api/health \
  | jq '.ok, .checks.db, .checks.schedulerAgeSeconds'
```

Expect `ok: true`, `db` ok, scheduler age small if a scheduler exists.  Root may 307 to `/login`.

CT: send a browser User-Agent.  A workflow red X on health is often a **false** Cloudflare challenge, not a failed deploy.

## 2. Coolify API (optional, often 403)

`host.jays.services` has sat behind a Cloudflare allowlist.  A 403 from your host is **not** a production outage.

Do not interpolate the token into a command you will see.  Prefer Coolify MCP or a wrapper that reads `COOLIFY_AGENTS` itself.  Expect `status: "finished"` only as a hint — then confirm public health and:

```bash
ssh -i <PROD_SSH_KEY> root@<PROD_ORIGIN_IP> 'docker ps --format "{{.Names}} {{.Status}}"'
```

**Zombie:** a deploy stuck `in_progress` blocks the queue (`concurrent_builds` serializes).  Post the deployment id in the app's Zulip work topic (the MCP tool `zulip_post`, with `identity`, `channel` and `topic` = "<ID> <subject>") if you can see it from the box.

**Silent freeze (ST #2545 class):** webhook 200 + healthy `/api/health` on an **old** sha.  Standing watch: ST `.github/workflows/deploy-freshness.yml`.  Do not hand-trigger; inspect the queue.

## 3. Backups (ST/CT/UM SQLite)

Litestream (or the host `/usr/local/sbin/fleet-sqlite-backup.sh`) is the DB path.  Prefer `/api/health` storage fields over browsing R2.

ST:

```bash
curl -s https://socratictrade.com/api/health \
  | jq '.checks.storage | {litestreamAgeSeconds, litestreamStatus, litestreamState, litestreamDegradedReasons}'
```

`storageDegraded: true` or `stale`/`stopped` → escalate immediately in the Zulip work topic + with a Linear comment.

Litestream 0.5.12 is the pin after 0.5.14 leaked TCP sockets (2026-07-10).  Do not "upgrade" it casually.

Host scripts (cron): `fleet-sqlite-backup.sh`, `fleet-health-verify.sh`, `fleet-backup-verify-weekly.sh`.  The provider's whole-server backups are the outer layer — not sufficient alone for trading DB RPO.

## 4. Box checks

```bash
ssh -i <PROD_SSH_KEY> root@<PROD_ORIGIN_IP>
df -h / | grep -E 'Use%|^/dev'
docker ps --format "{{.Names}} {{.Status}}"
```

Disk hygiene timer already prunes above high watermarks.  Sustained pressure or a stuck build is a wedged queue — Coolify container logs, not a second deploy click.

Do not revert raised `tcp_mem` sysctl just because a deploy succeeded.

## 5. iOS apps and TestFlight freshness

Health URLs say nothing about a native app.  After a merge that touches an app's native iOS tree, the deploy is **not verified** until the TestFlight freshness check reports that app current.  A merged PR, a green `ios-build.yml` compile check, and a healthy API do not count.

**Mac only.**  The check calls `~/apps/ios-fleet/asc-api.mjs`, which is installed only on the Mac (the login-keychain binding is the Mac's too), and a copy run from an AFC lane still calls it.  On another host, ask a Mac seat to run it and quote its verdict, or record the verdict as not checked; never call the deploy verified without it.

```bash
node ~/apps/ios-fleet/ios_testflight_freshness.mjs --app <key>    # or --repo <Repo>;  --json for the report
```

App Store Connect credentials for this check are the owned read-only service token `ios-testflight-freshness-ro`, scoped to exactly Fleet-OPS prod `/asc` and verified before the call.  A missing binding or a grant that is not that scope exits 2.  The check does not fall back to a shared reader, a machine identity, or a legacy key folder.  There is no legacy opt-in:  the installed `asc-api.mjs` never runs with its own fallback, so environment `ASC_*` values, a standalone reader's `/asc` and a legacy key folder are never read.  The binding lives in `IOS_TF_FRESHNESS_INFISICAL_TOKEN`, a 0600 file named by `IOS_TF_FRESHNESS_INFISICAL_TOKEN_FILE`, or the login-keychain item `infisical-service-token` / `ios-testflight-freshness-ro`.  Full steps are in AFC `docs/ios-testflight-freshness.md`.

Exit 0 means current, so the deploy is verified.  Exit 1 means not yet: `SHIPPING` or `PROCESSING` is a ship already in flight, so re-run it later; `BEHIND` names the missing commit and says why the automatic catch-up did not run, or (AFC-434) that an external TestFlight group serves a stale or empty build (group-only `BEHIND` does not trigger `--ship-behind` catch-up — fix groups in App Store Connect).  Exit 2 means the check itself failed.  App keys and native paths live in AFC `scripts/ios-fleet/testflight-apps.json`, and the full guide is AFC `docs/ios-testflight-freshness.md`.  With `--json`, each app may include `externalGroups` (per-group newest build, tester count, public link); see the doc for findings and `externalGroupsOnly`.  This post-merge check is report-only, so never pass `--ship-behind` here.  The LaunchAgent `com.jay.ios-testflight-freshness` runs the catch-up ships every two hours under the fleet gates.  Quote the verdict in the closeout.

After a ship, you may also run the read-only build-number audit when the change touches versioning:  `node scripts/ios-fleet/build_number_audit.mjs --json` from an AFC lane (report-only;  `--strict` exits non-zero when findings exist).  It checks the standing build ruling (builds numbered by their own run time in YYYYMMDDHHMM Central form, monotonic uploads, iOS/Mac pairs, marketing baseline;  default scope is current train, `--all-history` for retired trains).

"Touches the native iOS tree" means what the app's own ship workflow lists under `paths:`.  A merge that matches none of those paths leaves TestFlight where it was, which is current; say so in the closeout instead of shipping.

**When the check says behind**, look before you change anything:

1. **Ship workflow run.**  The relay tool `gr_wf_runs_page` (`repo` = `Simple-With-Us/<repo>`, `branch` = the merge branch, `status` = `completed`, `identity`) lists the recent runs, and `gr_wf_run_get` (`repo`, `run_id`, `identity`) opens one.  A run for the merge SHA that failed: read the failing step (archive, signing, upload, ensure-tf-ready).  No run at all: a merge made by `github-actions[bot]` with `GITHUB_TOKEN` fires no `push` workflows, so only the cron backstop or a `workflow_dispatch` ships it.
2. **Runner.**  A run stuck queued has no runner.  Read the job's `runs-on`: most ship jobs use hosted `macos-latest`, Clutch and BotFleet use `xcode-27`.  Do not start, re-enable or configure any local Mac self-hosted runner, for any job, not only PR checks (permanently banned; see the repository AGENTS.md § CI runners), and do not run a local archive or `ship-testflight.sh` from a seat to catch up.  Re-ship through the repo's workflow.
3. **Rate gate.**  A skip for the per-app minimum interval or for an unchanged git HEAD exits 0 and looks green, so it is not a failure and not a reason to force anything.  Read the live interval from `DEFAULT_MIN_INTERVAL_SEC` in `~/apps/ios-fleet/ship-testflight.sh` (Mac only: on another host ask a Mac seat, or record it as not checked), because the README table has disagreed with the script.  Never set `IOS_TF_MIN_INTERVAL_SEC` as a standing workflow value.  Never force a ship past the gate (AFC `TEMPLATE-AGENTS.md` § App Versioning & TestFlight Build Policy); a per-run override is for when the owner says so for that run, preferably as a one-off `workflow_dispatch`.
4. **Compile check.**  A red `ios-build.yml` on main usually means the archive fails too.  That is a code fix on main, not a ship fix.

Per-app quirks (read the workflow on main before trusting this list):

- **ST, CT, UM, BotFleet, Clutch** ship from `ios-ship.yml`.  UM ships two apps, Usage Client Monitor and Usage Local Monitor, so check both.  Most have a cron backstop; Clutch does not.
- **DealDex** `ios-ship.yml` was disabled by hand for a signing hold (last scheduled success 2026-09-27).  `ios-ship-cron-park.yml` only sends a Sentry heartbeat and never uploads, so its green runs prove nothing.  Re-enabling is the owner's call.
- **Autorotate** was retired from TestFlight on 2026-10-10 and the freshness check does not list it.  Its `testflight.yml` is dispatch-only with a signing-ready attestation; do not attest signing you have not verified.
- **ContactLogo** `ios-testflight.yml` is the fleet pipeline (CL-204, 2026-10-17): push to `main` on `Apps/ContactLogoiOS/**`, `Sources/ContactLogoKit/**` or `project.yml`, a path-gated twice-hourly catch-up, and `workflow_dispatch`.  It needs no repository variable (`CL_IOS_TESTFLIGHT_ENABLED` and `CL_APPLE_ID` are retired) and takes no required dispatch input.

**Rules that matter** (the repository AGENTS.md working rules, AFC `TEMPLATE-AGENTS.md` § App Versioning & TestFlight Build Policy, and FLEET-PROTOCOL.md § App Versions and Build Timestamps):

- What to Test is mandatory on every upload and is published to App Store Connect, never dry-logged.  Use the release-notes template in AFC `TEMPLATE-AGENTS.md` § App Versioning & TestFlight Build Policy, a real U+00A0 plus a normal space between sentences, and the owner's 12-hour clock with a normal space before uppercase AM or PM and no zone abbreviation.  No seat, agent, or tool names, ever.
- The build number is the time the build itself runs in `YYYYMMDDHHmm` Central Time (owner ruling updated November 15, 2026: every build, including rebuilds, takes its own run time), strictly increasing per app, so no build number is ever reused.  The marketing version follows the app's standing version rule (default `0.1.0`, CT `1.1.2`, or the app's current App Store rule), not the commit count.  Commit-count and UTC build stamps are retired.
- The owner authorized TestFlight uploads.  App Store review submission and public release are not authorized; they stay an owner action.  Do not change external TestFlight groups or testers.

## 6. After verify

Move the Linear issue to **Deployed** (the MCP tool `linear_status`, with `id`, `status` = `deployed`, `identity` and `session`, plus a `linear_comment` with `identity` and `session` that says how you verified) only when you say how you verified; for an iOS app that includes the freshness verdict from section 5 (`closeout` skill).  Rollback: Coolify previous deployment / Vercel rollback — not Mac pm2, not `trading-publish.sh` (retired).

Finish means merged, deployed and verified (repository `AGENTS.md`, Working rule 3).  Merged is not deployed, and deployed is not proven, so report each stage only after you have checked it (Working rule 2).  Watch your own deploy through to a verified result without asking the owner: leave one wait that ends by itself, and never end a turn with a deploy in flight and nothing set to bring you back.

Every time you write for the owner (deploy, log and CI times included) is America/Chicago, 12-hour with a space and uppercase AM or PM, with no zone label and no UTC beside it.  Convert log, CI and API stamps before you write them.

## Canon

- `~/apps/COOLIFY.md` (Mac only)
- `~/apps/ios-fleet/README.md` (Mac only) — TestFlight ship, the rate gate, and the freshness script
- `docs/protocols/production-deploys.md` — sanctioned deploy paths and Coolify tokens
- `FLEET-PROTOCOL.md` — App Versions and Build Timestamps.  It is built from the Fleet-OPS handbook, which is canonical; mirrors are `/Users/jay/apps/FLEET-PROTOCOL.md` (Mac) and `$FLEET_CODE_ROOT/AI-Fleet-Coordinator/FLEET-PROTOCOL.md` (Linux)
- Repository `AGENTS.md` — working rules and § CI runners
- ST `docs/rollouts/2026-08-07-hetzner-fleet-cutover.md`
- ST `docs/rollouts/2026-07-10-auto-deploy-on.md` (mechanism; UUIDs/IPs in that note may be pre-cutover)
- Skills: `secret-safety`, `closeout`, `land-lane`
