# Operator Linear token refresh

Status: OFFLINE. Not installed, scheduled or deployed. Mock tokens only in the tests. `run.py` is the command a scheduler runs; the launchd template is `scripts/operator/linear_tokens/com.jay.operator-linear-token-refresh.plist`, kept outside `scripts/launchd` on purpose: it is not installed, so it needs no ops-control allowlist or Muster policy row yet (listed as excluded in `deploy/mac/manifest.toml`, so no reconciler installs it).

The Operator owns two things (owner decision 2026-11-28, "Both"):

1. Keeping the Linear bot-app cache tokens fresh. Each seat has its own Linear app. A client-credentials token (scope `read,write,app:assignable,app:mentionable`) lasts 30 days. `refresh.py` renews any cached token with under 10 days left and writes it to `<cache>/<SEAT>.token` (directory 0700, file 0600, atomic replace).
2. The seat identity for the nightly fleet RAG Linear ingest: `RAG_INGEST_SEAT = "GB-ORACLE"`. `scripts/fleet_rag/nightly_job.py` already accepts the `LINEAR_GB_ORACLE_CLIENT_ID` and `_SECRET` pair from AI Fleet Coordinator prod `/linear`. The ingest has had no pair since the shared Fleet app was retired on 2026-11-05, so the runtime needs that pair readable through the scoped `/linear` Infisical token file.

## Muster status

`status_report(seats, cache_dir)` returns JSON for Muster: per seat `state` (ok, near_expiry under 7 days, expired, no_write_scope, missing), `days_left`, the app name, an `alerts` list, and `rag_ingest_identity` (state of the GB-ORACLE app). The nightly ingest itself already writes the `meta/ingest-status` sentinel (`scripts/fleet_rag/health.py`: run id, finish time, ok flag; Hetzner pages at 30 hours). The Swift panel that shows both is a follow-up PR; this change only supplies the data.

## Rules

- Bot apps only. Never a personal OAuth token.
- Credentials come through a loader the caller supplies, from Infisical only. No file or environment fallback is in this module.
- No token or secret value is printed, logged or put in an error. Results name seats and outcomes only.
- A failed refresh keeps the old cache file.
- MA is skipped (owner-approved replacement lock, narrower scope).

## Until the Operator job is live

The Mac job `~/.local/bin/linear-cache-refresh` (LaunchAgent `com.jaywedgeworth.linear-cache-refresh`, daily 04:17) keeps running. Turn it off only after the Operator job has refreshed a token in production.

## Before live activation

- Agree the deploy with Rob and Echo, with backup, staged test and rollback.
- Wire the Infisical loader and the cache directory the seats read.
- Make sure the GB-ORACLE pair is in the scoped `/linear` read for the ingest.

## Checks

`python3 -m unittest -v` in this folder.

## Running it (`run.py`)

- Dry run is the default: reads the cache, says which seats would refresh, writes the Muster status file, calls nothing external. `--apply` mints and writes tokens.
- Credentials: Infisical only, through `scripts/fleet_infisical.py`. Project from `OPERATOR_LINEAR_INFISICAL_PROJECT` (required for `--apply`), folder `OPERATOR_LINEAR_INFISICAL_PATH` (default `/linear`), names `LINEAR_<SEAT>_CLIENT_ID/_SECRET`. The Infisical token comes from the environment when it is set there, and otherwise from the host's token store under `OPERATOR_LINEAR_TOKEN_ACCOUNT` (default `fleet-doctor-linear-ro`, the consumer's own scoped read-only grant for Fleet-OPS `/linear`) — the way a launchd job reads it, since a plist cannot carry the token. Without a project or a usable Infisical token it exits 2 and changes nothing.
- Cache dir: `--cache-dir` or `OPERATOR_LINEAR_CACHE_DIR`, no default; without one it exits 2. The owner sets it at cutover to the directory the seats read (`<SEAT>.token` files). Seats default to those with a cached token file; `--seats` takes a comma list.
- Muster status feed: `~/.local/state/fleet-tools/linear-token-status.json` (0600, atomic; override `--status-path` or `OPERATOR_LINEAR_STATUS_PATH`). It holds `status_report` plus `mode`, `ran_at` and per-seat `results`. Muster reads the file; a Swift panel is a separate change.
- Exit codes: 0 ok, 1 a seat failed, 2 refused before any work.

## Cutover (owner approval needed, nothing here does it)

1. The Mac already holds the read-only Infisical token for Fleet-OPS `/linear` in its store (`fleet-doctor-linear-ro`); set the project and cache variables in the installed plist.
2. Run `run.py --apply` once by hand; confirm one seat refreshed and the status file shows no alert.
3. Add `--apply` to the plist, install it, then boot out `com.jaywedgeworth.linear-cache-refresh`.
4. When it is installed, move the template to `scripts/launchd/` and add its rows: `scripts/fleet-ops-control.json`, `scripts/fleet_app_processes.py`, and the Muster `ServicePolicyTable` and `FleetServiceRegistry`.
