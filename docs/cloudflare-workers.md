# Cloudflare Workers Design

The design of every Worker on the fleet's Workers account, and the guards that stop a code bug from running up a bill.  Refs AFC-617.

A past 2-3 hour glitch on another account cost $1,153 in D1 rows written.  The account has three goals: a bug cannot run up a bill on any capped metric, MCP can be used far more and alerts a bit more inside the Workers Free limits, and the design and the deploys come from git.

Hostnames other than the public entry point below, Access policies, secret names and resource ids live in Fleet-OPS, not here.

## The Guards

| Layer | Where | What it stops | What it cannot stop |
| --- | --- | --- | --- |
| `limits.cpu_ms`, `limits.subrequests` | Each wrangler config | One invocation looping, including its Durable Object classes and alarms | Many invocations, an alarm chain (each alarm is a new invocation), rows written by one statement |
| `preview_urls = false` | Each wrangler config | An old version staying callable after a fix or a stop | Nothing further |
| Explicit `head_sampling_rate` | Each wrangler config | Log volume nobody chose | A log allowance reached by volume alone |
| Registry and CI check | `scripts/worker-registry.json`, `scripts/check-worker-guards.py` | A config that drops a guard, raises a ceiling, or names an unknown Worker | A by-hand deploy of a different tree, and any drift in the live settings |
| In-code budget guard | `budget-guard.mjs` beside each Worker's source, where its own change adds it | A loop inside one invocation or one isolate spending D1, KV, R2 or DO rows | A fan-out across colos |
| Account watchdog | Runs on the server, added by its own change | Account-wide daily burn, and it can alert while the account is over a cap | A runaway in the minutes before it polls |
| The Free plan | Account setting | Billing on every metric except R2, because over-limit calls fail | R2, which bills past its free allowance on any plan |

Limits are per invocation, and Cloudflare documents some per-isolate flexibility, so `cpu_ms` is a strong guard and not an exact one.  Subrequests count `fetch()` and calls to Cloudflare services such as KV, D1 and R2.  Without a limit a Paid Worker gets 10,000 subrequests and 30 seconds of CPU per invocation.

A limit in a config takes effect only when that config is deployed.  Merging it changes nothing live.  The live limits came from direct API uploads made on purpose to apply these caps, at about 7:42 PM on Nov 4, 2026, with `alert-ingress` raised to 200 ms and 50 subrequests at about 9:03 PM and `usage-monitor-receipt-inbox` raised to 500 ms at about 9:55 PM.  The current `alert-ingress` version from those uploads has no `workers/tag`.  A deploy or API upload replaces the live values with what it declares, and an upload without declared limits removes the live limits: a `simple-tools-mcp` upload at about 8:25 PM the same evening carried none, which dropped its 300 ms and 200 subrequests until they were applied again at about 9:49 PM.  So deploy only from a tree that has these limits, and read the live settings back afterwards.

## The CI Check

`python3 scripts/check-worker-guards.py` runs in the `test` job of `.github/workflows/ci.yml`.  It reads the files `git ls-files` lists and never talks to Cloudflare.  A tracked `wrangler.toml`, `wrangler.json` or `wrangler.jsonc`, or a named variant such as `wrangler.prod.toml`, fails when:

- `limits.cpu_ms` or `limits.subrequests` is missing, or a value is above its registry row
- `preview_urls` is not `false`
- `observability` has no `head_sampling_rate` at its top level or under `logs`, or the rate is above its registry row
- its `workers_dev`, as Wrangler would apply it, differs from its registry row.  Unset means on without a route and off with one
- its `name` has no registry row, or its path is not listed under that name
- an `[env.*]` block breaks any of these with what it inherits, under the Worker name it deploys as, which is `<name>-<env>` unless the block sets `name`

A registry row fails when its status is not `auto`, `gated`, `frozen` or `retire`, its limits, sampling, health or deploy text is missing, its `workers_dev` is not true or false, a null config has no `no_config_reason`, or a config it names in this repository is not tracked.  An empty file listing fails too, so the check can never pass vacuously.

This check covers this repository.  Usage-Monitor's rows record its intended values, and nothing enforces them yet.

A row's `workers_dev` is the state that should be live, so the watchdog's daily comparison can report a Worker that has it on while its row says off.  It is on only for `alert-ingress`, which is served from it.

### Registry Status

| Status | Meaning |
| --- | --- |
| `auto` | Git is meant to deploy it on merge.  The row's `deploy` text says whether that works today. |
| `gated` | A deploy needs an explicit gate: an owner ruling, a release receipt, or a canary. |
| `frozen` | Never redeploy it.  It is kept for a stated reason. |
| `retire` | Stop and delete it once the owner decides.  Never redeploy it. |

### The Downgrade Switch

`account_plan` in the registry is the switch, `paid` today.  Set to `free`, the check accepts a config with no `limits.cpu_ms`, because the Free plan's own 10 ms applies, fails a config that still declares it, and caps `limits.subrequests` at `free_plan_subrequests`, which is 50.  Without this switch a check that insisted on these limits could block every deploy after the downgrade, because the documented Free maximum for subrequests is 50.

`free_plan_allows_cpu_ms` is `false` because removing the limit loses nothing on Free, while keeping it may stop the deploy.  Cloudflare's configuration page says limits are supported only on the Standard usage model, and a review reported API error 100328 for a declared `cpu_ms` on Free.  Neither has been tested here, and checklist step 7 settles it.

`python3 scripts/check-worker-guards.py --plan free` rehearses it without changing the file.  Today that flags `limits.cpu_ms` in all three tracked configs, and `scripts/simple-tools-mcp/wrangler.jsonc` at 200 subrequests.

## The Workers

Measured figures are from the audit of Nov 3-4, 2026.  CPU figures are a 14-day distribution.  Each Worker's status and limits are held in the registry, repeated here for reading.

### simple-tools-mcp

- **Purpose:** the hosted ST-MCP server.  Zulip, Linear, recall, Notes, FleetLink and Git tools for every seat.
- **Request flow:** `agents.simplewithus.com` reaches the Worker.  OAuth clients and bearer seats go through the SeatGate Durable Object for identity, budgets, spacing and audit, then to the upstream service.  `/authorize` and `/admin` sit behind Access.
- **Storage:** one KV namespace for OAuth grants; one SQLite Durable Object per seat.
- **Triggers:** fetch, and the SeatGate alarm, which re-arms at 1 second while work is due.
- **Consumers:** hosted clients over OAuth, and server seats through the stdio adapter and CLIs.
- **Source:** `scripts/simple-tools-mcp`.
- **Deploy:** `worker-deploy.yml` (Deploy mapped Workers) is armed: `WORKER_DEPLOY_ENABLED` and `SIMPLE_TOOLS_MCP_DEPLOY_ENABLED` have both been `true` since 2026-11-27, so merges to main auto-deploy on push to the target paths and on the twice-hourly schedule.  Status `gated`.  Verified live 2026-12-02: run 46940971394 succeeded and the Worker was deployed that day.  Each deploy restarts the Durable Objects, so the pipeline deploys only when the target paths changed and at most once an hour.
- **Limits:** 300 ms CPU, 200 subrequests, sampling 1.  Measured CPU p99 78.9 ms, p99.9 120 ms, about 5.5 subrequests per request.  The true per-invocation maximum is not exposed by analytics.  The largest fan-out read from the code is `GET /admin`: about 131 SeatGate calls across 8 hosted seats and 44 bearer rows, plus its Infisical reads.  Whether each call or each stub counts as a subrequest is not verified.  Past the limit its reads show as unavailable or unknown instead of failing the page.
- **Placement:** none in the tree, but a script-level targeted placement (`aws:eu-central-1`) is still set on the account and was left there on purpose (ECHO).  A Frankfurt pin (`placement.region = "aws:eu-central-1"`, #1734) was deployed as version 147 on Nov 11, 2026 and taken out again (rolled back to version 146, config removed in #1785).  Rolling a Worker version back does not clear its script-level placement: sixteen minutes after the rollback the Worker's `/settings` still read `{mode: targeted, region: aws:eu-central-1}`, while version 146's own description has no placement key and `/settings` had read `{}` before the pin.  What governed in practice was the serving version.  SeatGate Durable Object event wall time went from a median of 40 ms (67% of events at or under 60 ms) to 131 to 136 ms in three windows with the pin on (0% to 1% at or under 60 ms), and back to 45 ms (68%) after the rollback.  The CLAUDE tool times and CPU that first looked like pin effects were the time of day and load, and did not improve with the pin off.  After any placement switch, read `/settings` back from Cloudflare and take a SeatGate tail, and compare the whole distribution (the share at or under 60 ms) against a window at the same time of day.  Not verified: whether a later deploy re-applies the leftover script-level value, and which write would clear it.  ECHO decided to leave it in place.

### alert-ingress

- **Purpose:** one door for vendor alerts, turned into state and standing messages in Zulip.
- **Request flow:** the stateless Worker refuses bad routes and obviously bad auth, then hands everything to one named AlertWriter Durable Object, which serializes verifying, deciding, storing and posting.
- **Storage:** SQLite Durable Object rows.  The KV namespace is a frozen legacy source with no operations since Oct 30.
- **Triggers:** fetch, and a cron every 5 minutes that promotes incidents past their wait window.
- **Consumers:** Datadog, PagerDuty, Better Stack and any vendor with a route in its `README.md` post to it on its workers.dev hostname, which stays on.  The Usage Monitor `/ops` card reads `GET /status`.
- **Source:** `workers/alert-ingress`, design in its `README.md`.
- **Deploy:** `alert-workers-deploy.yml` is the path, gated on the recorded credential qualification receipt (gate 2) and the per-commit review gate.  Status `auto`.  Verified live 2026-12-02: the latest run (46925360797) succeeded with the qualify and release steps green.  Any `wrangler.toml` change needs a manual reconcile by design.
- **Limits:** 200 ms CPU, 50 subrequests, sampling 1.  Peak 36 ms CPU in the Durable Object.  A sweep spends one Zulip call per promoted incident, then one or more per touched topic, so about 17 to 25 incidents promoting in separate topics in one sweep can reach 50.  Past the limit `sendEventOnce` has already recorded `unknown` and never resends, yet the sweep still stores the incident as announced, so its log line is lost for good, and that topic's standing message stays stale until its next event.  That loss falls in a mass outage.  50 is the most the Free plan allows, so the real fix is in the code: stop promoting when the sweep's budget runs low, and leave the rest pending for the next sweep.

### pr-conflict-watch (Retired)

- **Retired:** on 2026-11-06, at the owner's request.  Every GitHub call it made had returned 401 since Oct 21, so it had posted no conflict alert since then, and its KV namespace had no operations after Oct 22.  It still took 2,000 to 18,000 GitHub webhook requests a day from the account's shared 100,000.
- **What it did:** told the owning seat in Zulip when a pull request went into conflict.  GitHub repository webhooks for `pull_request`, `check_suite` and `check_run` posted to its workers.dev hostname, and it kept per-pull-request state in one KV namespace with 14-day TTLs.
- **Source:** removed from this repository on 2026-11-06.  No pipeline names it, and its `scripts/worker-registry.json` row was deleted with the live Worker.  Nothing redeploys it:  its source is gone, and `test_retired_pr_conflict_watch_is_gone` and the "not a target" tests fail if a row or target comes back.
- **Deleted on 2026-11-06:**  the live Worker (with its Worker secrets) and its KV namespace `pr-conflict-watch-state`, and its registry row.  **Left to do outside this repository:**  remove the GitHub repository webhooks that still point at its workers.dev URL (they now fail, and no longer reach the account), revoke its old GitHub token if it was a personal or App token, and delete any Infisical folder `/pr-conflict-watch` and token `pr-conflict-watch-read` if they were ever made.  BotFleet still assumes the Worker alerts pull-request authors:  the Deployer bot's prompt (`bots.json` and `webhooks.json` in the BotFleet server's data folder) says conflict alerts come from it, and the 10:00 and 21:00 stale-PR sweep routine (`routines.json`) says it already alerted the author.  The owner or the BotFleet seat changes those through BotFleet's own admin path, not by hand-editing the runtime files, so that the sweep or the Deployer alerts the author itself, or the owner accepts that conflicts go unannounced.
- **Limits:** the registry's 50 ms CPU and 20 subrequests stay on the live Worker until it is deleted.

### expenses-jays-services

- **Purpose:** a read cache of the Usage Monitor owner-expense ledger, with a small dashboard.
- **Request flow:** behind Access.  HTML and JSON reads from D1, and a bearer-gated manual sync.
- **Storage:** one D1 database.
- **Triggers:** fetch, and a cron every 15 minutes that re-reads the ledger.
- **Consumers:** the owner's browser.
- **Source and deploy:** Usage-Monitor `workers/expenses-site`, deployed by `worker-deploy.yml` in that repository: `WORKER_DEPLOY_ENABLED` has been `true` since 2026-11-27, so merges auto-deploy on push to `workers/**` and on the twice-hourly schedule.  Status `auto`.  Verified live 2026-12-02: the Worker was deployed that day.
- **Limits:** 100 ms CPU, 60 subrequests, sampling 1.  CPU p99 29 ms before the sync fix.  Each sync used to rewrite every row, 73,824 rows written a day.  Usage-Monitor PR 1902 went live at about 11:47 PM on Nov 4, 2026, and D1 rows written fell from about 3,185 an hour to 7 in the first hour on the new code.

### usage-monitor-receipt-inbox

- **Purpose:** receives receipt email, classifies it and keeps the evidence.
- **Request flow:** Email Routing hands mail to the Worker, which admits it through its Durable Object (100 messages and 100 MiB a day), parses and classifies it, stores the raw message in R2, and commits the index.  A small bearer-gated HTTP API serves Usage Monitor.
- **Storage:** one R2 bucket with a 180-day lifecycle rule; one SQLite Durable Object.
- **Triggers:** email, fetch and a Durable Object alarm.
- **Consumers:** the Usage Monitor app.
- **Source and deploy:** Usage-Monitor `workers/receipt-inbox`, deployed by `worker-deploy.yml` in that repository: `WORKER_DEPLOY_ENABLED` has been `true` since 2026-11-27, so merges auto-deploy on push to `workers/**` and on the twice-hourly schedule.  Status `auto`.  Verified live 2026-12-02: the Worker was deployed that day.
- **Limits:** 500 ms CPU, 30 subrequests, sampling 1.  CPU p99 41 ms.  Raised from 200 ms because the full intake path, measured in Node on the server and not in the Workers runtime, takes a median 238 ms at 8 MiB and 309 ms at 10 MiB for one base64 PDF, so 200 ms stops PDF mail from roughly 6.5 MiB and a stop loses the review row.  The cost stays small, because intake is capped at 100 messages and 100 MiB a day, of which public mail may use 60 messages.

### usage-monitor-receipt-lifecycle-auditor

- **Purpose:** proves the R2 retention rule is still in place, so intake can fail closed when it is not.
- **Request flow:** no route.  The inbox reaches it over a service binding.
- **Storage:** one SQLite Durable Object.
- **Triggers:** a cron every 12 hours, and the service binding.
- **Consumers:** the receipt inbox.
- **Source and deploy:** Usage-Monitor `workers/receipt-lifecycle-auditor`, deployed by `worker-deploy.yml` in that repository, first in the deploy matrix, with the telemetry probe named in that repository's `scripts/worker-targets.json`.  `WORKER_DEPLOY_ENABLED` has been `true` since 2026-11-27, so merges auto-deploy.  Status `auto`.  Verified live 2026-12-02: the Worker was deployed that day.
- **Limits:** 50 ms CPU, 20 subrequests, sampling 1.  CPU p99 about 3 ms.

### start-jays-services

- **Purpose:** a former redirect and search-suggest proxy.  Another host now serves its hostname.
- **Request flow, storage, consumers:** none reach it.  No route, no custom domain, workers.dev off.  Static assets only.
- **Triggers:** fetch only.
- **Source:** `scripts/safari-start`, whose config still claims the old hostname, so never redeploy it as it stands.
- **Deploy:** none.  Status `retire`, pending the owner's decision.
- **Limits:** 10 ms CPU, 5 subrequests, sampling 0.1.

### admin-jays-services

- **Purpose:** the old admin panel, with a Vercel successor in Fleet-OPS.
- **Request flow:** behind Access, it fans out to vendor status APIs.  No invocation since Oct 15.
- **Storage and triggers:** none besides static assets and fetch.
- **Consumers:** none measured.  The hostname is still bound until its cutover.
- **Source:** **no wrangler config exists on main in any repository.**  The source was removed from this repository on Oct 19.
- **Deploy:** cannot be redeployed from main.  Status `retire`.
- **Limits:** the registry's 50 ms CPU and 100 subrequests can only be applied through the live settings.

### fleet-share-api

- **Purpose:** the legacy FleetLink share host, replaced by `fleetlink-api` on the FleetLink account.
- **Request flow:** none.  Its zones moved away, and the last invocation was Oct 12.
- **Storage:** one legacy R2 bucket, a stale subset of the FleetLink account's copy.
- **Triggers:** none live.
- **Consumers:** none measured.
- **Source:** the private `fleetlink-legacy` repository, not read for this document.
- **Deploy:** never.  Status `frozen`, because FleetLink's `AGENTS.md` forbids deleting it, so retiring it is the owner's decision.
- **Limits:** 50 ms CPU, 20 subrequests.

## Free-Tier Budget

The day resets at 6 PM Chicago (7 PM during daylight saving).  One buggy day on the shared 100,000 requests stops every Worker on the account, alert-ingress included, until the reset.  Peaks are from Cloudflare's day of Nov 3, 2026.

### Worker Requests, Cap 100,000 A Day

| Worker | Peak | Allocation | How |
| --- | --- | --- | --- |
| simple-tools-mcp | 98,272 | 80,000 | Local handshakes in the adapter, fewer calls per tool use |
| pr-conflict-watch | 18,313 | 0 | Retired and deleted on 2026-11-06 |
| alert-ingress | 745 | 2,500 | Includes 288 cron runs, and leaves room for more alerts |
| expenses-jays-services | 96 | 50 | Hourly cron |
| usage-monitor-receipt-inbox | 50 | 150 | |
| usage-monitor-receipt-lifecycle-auditor | 2 | 5 | |
| CI and watchdog probes | | 100 | |
| Reserve, never allocated | | 17,195 | Protects alerts |

80,000 is about 5 times the 14-day average of 15,487 requests a day for MCP, but only 0.81 of the Nov 3 peak.  10 times today's average cannot fit by trimming.  It needs at least half of MCP's HTTP traffic off the Worker.

### Other Daily Caps

| Metric | Cap | Peak | Plan |
| --- | --- | --- | --- |
| Durable Object requests | 100,000 | 315,348 (SeatGate) | SeatGate 85,000, AlertWriter 3,000, others 200, reserve 11,800 |
| Durable Object rows written | 100,000 | 174,762 (SeatGate) | Needs audit-write work.  The merged batching may barely lower it |
| Durable Object duration | 13,000 GB-s | about 3,300 (SeatGate, inferred) | Fine today.  10 times MCP would not be |
| D1 rows written | 100,000 | 73,824 steady (expenses) | Under 20,000 after the sync fix, with an expected 100-200 |
| D1 rows read | 5,000,000 | small | Fine |
| KV reads | 100,000 | 12,630 (pr-conflict-watch, before its 401s) | 0 from it, retired on 2026-11-06 |
| KV writes | 1,000 | 490 (pr-conflict-watch, Oct 11) | 0 from it, retired on 2026-11-06 |
| KV lists | 1,000 | 921 (MCP OAuth) | MCP 400, alert-ingress 200, reserve 400 |
| Crons | 5 | 3 | Fine |
| CPU per invocation | 10 ms | MCP p99 79 ms, expenses 29 ms, inbox 41 ms | Rehearse.  30 days show no CPU kills, and enforcement may change |
| Subrequests per invocation | 50 external | not measured | Rehearse, including `GET /admin` on simple-tools-mcp and an alert-ingress sweep with many promotions |
| Env vars per Worker | 64 | 62 (MCP) | Free up slots in order.  Secrets that look unused are the outage fallback |

### R2

R2 bills past 10 GB, 1 million Class A and 10 million Class B a month on any plan, so the Free plan is not a true spend cap while buckets are in use.  Measured use is about 5.3 GB, 52,000 Class A and 140,000 Class B over 30 days, so about $0 today.  One bucket is written from outside any Worker, so no Worker guard covers it.  Keeping R2 with a watchdog or removing it is the owner's decision.

### Logs

From Dec 1, 2026, Free gets 0.5 GB of Workers Logs a day, and ingestion then stops silently until the reset.  Paid gets 50 GB per cycle, then $0.25 per GB.  Measured use is about 31,000 events a day, with bytes per event not measured.  simple-tools-mcp stays at sampling 1, because its log lines are the only per-seat attribution.

## Downgrade Checklist

In order.  Do not skip ahead.

1. Deploy these limits at Paid values, with the watchdog and a deployer that will not undo a stop.
2. Fix the deploy pipeline, and ship the merged SeatGate work after testing its audit flush under a client disconnect in workerd.
3. Land the CPU, Durable Object, KV list and D1 fixes from the per-Worker work.
4. Rehearse: deploy `cpu_ms` 10 and `subrequests` 50 to 10% of each Worker, then 100%, and fix every failure.
5. Require 7 straight days with requests under 85,000, Durable Object requests under 85,000, KV lists under 700, D1 rows written under 50,000, and under 0.1% CPU exceeded.
6. Decide R2: remove it, or accept it with the watchdog.
7. On a scratch Worker, confirm what Free does with `limits.cpu_ms`, set `free_plan_allows_cpu_ms` to match, and confirm the rate-limit binding and service bindings work there.
8. Change configs for Free: remove `limits.cpu_ms` unless `free_plan_allows_cpu_ms` is `true`, and bring `limits.subrequests` to 50 or less.  Set `account_plan` to `free` in the same pull request, and run `python3 scripts/check-worker-guards.py`.
9. The owner changes the plan in the dashboard.  The audit's API token could not read subscriptions.
10. Verify the three crons fire, each row's health proof passes, MCP tools answer, and a test alert lands.
11. Keep the watchdog, retuned for 80% early warning and R2.  Rolling back is upgrading again and setting `account_plan` back to `paid`.
