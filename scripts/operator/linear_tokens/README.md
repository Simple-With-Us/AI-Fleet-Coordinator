# Operator Linear token refresh

Status: The Operator launch agent is loaded on the Mac and scheduled daily at 04:17 local time, running in apply mode from a checkout matching main. The December 10, 2026 run exited 0; the log showed no tokens needed renewal. The repository plist is a dry-run template, not the installed configuration. It remains excluded from Mac desired-state reconciliation.

The Operator owns two things (owner decision 2026-11-28, "Both"):

1. Keeping the Linear bot-app cache tokens fresh. Each seat has its own Linear app. A client-credentials token (scope `read,write,app:assignable,app:mentionable`) lasts 30 days. `refresh.py` renews any cached token with under 10 days left and writes it to `<cache>/<SEAT>.token` (directory 0700, file 0600, atomic replace).
2. Owning the Linear identity used by the nightly fleet RAG ingest. The server job tries BF-ORACLE before GB-ORACLE and uses the first complete pair. The December 10, 2026 nightly successfully ingested Linear as BF-ORACLE.

## Muster status

The installed apply job writes a live status file with per-seat token health and alerts at the default path (verified December 10, 2026: mode=apply, ran_at matching the 06:07 run). Its `rag_ingest_identity` field checks GB-ORACLE on the Mac; it does not identify the account the server actually used or show whether the nightly ingest passed. Use the server nightly run outcome and its selected Linear seat for that. The Swift panel that renders this is a separate follow-up.

## Rules

- Bot apps only. Never a personal OAuth token.
- Credentials come through a loader the caller supplies, from Infisical only. No file or environment fallback is in this module.
- No token or secret value is printed, logged or put in an error. Results name seats and outcomes only.
- A failed refresh keeps the old cache file.
- MA is skipped (owner-approved replacement lock, narrower scope).

## Legacy job

The legacy `com.jaywedgeworth.linear-cache-refresh` job was retired on December 10, 2026 (AFC-980). Its target script was already gone and every run exited 2; the plist was booted out and preserved at `~/Library/LaunchAgents/com.jaywedgeworth.linear-cache-refresh.plist.bak-retired-20261210`. The Operator job was verified loaded and exiting 0 afterward. A seat with no client credentials (for example INSTINCT) is a warning; the retired BF-BUILDER seat is skipped.

## Checks

`python3 -m unittest -v` in this folder.

## Running it (`run.py`)

- Dry run is the default: reads the cache, says which seats would refresh, writes the Muster status file, calls nothing external. `--apply` mints and writes tokens.
- Credentials: Infisical only, through `scripts/fleet_infisical.py`. Project from `OPERATOR_LINEAR_INFISICAL_PROJECT` (required for `--apply`), folder `OPERATOR_LINEAR_INFISICAL_PATH` (default `/linear`), names `LINEAR_<SEAT>_CLIENT_ID/_SECRET`. The Infisical token comes from the environment when it is set there, and otherwise from the host's token store under `OPERATOR_LINEAR_TOKEN_ACCOUNT` (default `fleet-doctor-linear-ro`, the consumer's own scoped read-only grant for Fleet-OPS `/linear`) — the way a launchd job reads it, since a plist cannot carry the token. Without a project or a usable Infisical token it exits 2 and changes nothing.
- Cache dir: `--cache-dir` or `OPERATOR_LINEAR_CACHE_DIR`, no default; without one it exits 2. The owner sets it at cutover to the directory the seats read (`<SEAT>.token` files). Seats default to those with a cached token file; `--seats` takes a comma list.
- Status output supported by `run.py`: `~/.local/state/fleet-tools/linear-token-status.json` (mode 0600, written atomically; override with `--status-path` or `OPERATOR_LINEAR_STATUS_PATH`). It holds `status_report` plus `mode`, `ran_at` and per-seat `results`. The installed apply job writes it at the default path (verified December 10, 2026); a Muster panel reading it is a separate change.
- Exit codes: 0 ok, 1 a seat failed, 2 refused before any work.

## Offline-tested refresh evidence pilot

`BF-TRADER` is the only pilot. The reviewed source allowlist is intentionally empty; no host
environment variable can activate qualified evidence. A later reviewed change can pin both
nonsecret IDs after an independent inventory binds the seat to the exact app viewer and workspace.
Never learn an expected ID from the reply being checked. With no pin, ordinary refresh behavior and
existing formats are unchanged. An absent `refreshEvidence` means unknown. An unqualified replacement clears an older generation marker if one was present so it
cannot corroborate a receipt for a different token.

For a configured pilot the existing viewer request also checks app identity and workspace, with no
extra request. A mismatch, incomplete reply, cache-write error, dry run, or kept cache cannot attest
fresh success. The existing redacted status write can attest only a successful apply after the
cache commit, using a random cache generation, observation time and expiry. A future reader must
verify receipt provenance, age, and the matching current cache generation using a value-free
interface. This is refresh evidence only, not proof that any downstream tool uses this cache.

The offline baseline comparator can be run with
`python3 compare_unset_baseline.py BASELINE_LINEAR_TOKENS_DIR CANDIDATE_LINEAR_TOKENS_DIR`.
Both directories must be clean source trees. The comparator uses only synthetic data and injected
test transports; no provider or installed job is contacted.

## Desired-state follow-up

Keep the dry-run template excluded until the managed configuration preserves the installed job and its apply behavior. Moving the plist into `scripts/launchd/` and adding ops-control and Muster policy entries are separate deployment changes. Verify the installed launcher and status output before onboarding them.
