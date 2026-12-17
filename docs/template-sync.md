# Fleet Template Sync (AFC-376, GitOps G8)

`scripts/template_sync.py` keeps the onboarding templates from drifting.  It enumerates the target repositories at runtime from `fleet-apps.json` — no repo list is hardcoded — and compares three managed pieces in each repo against this repo:

1. The managed block in `AGENTS.md` (source: `TEMPLATE-AGENTS.md`, wrapped in the script's BEGIN/END markers).
2. Each file in `github-workflows-template/workflows/`, which must exist byte-identical at `.github/workflows/<name>`.
3. `renovate.json`, whose `extends` must reference the shared preset `renovate-presets/fleet.json`.

## Modes

- `--check` (default, read-only): one line per repo (`CLEAN`, `DRIFT …`, `UNVERIFIED …`, or `SOURCE (exempt)` for this repo) and a final `VERDICT CLEAN | DRIFT | BLOCKED`.  Exit codes 0 / 1 / 2 match those verdicts.  A repo that cannot be read is UNVERIFIED and forces BLOCKED — it is never counted as clean.
- `--apply`: rewrites drifted files in local checkouts.
- `--plan`: prints a JSON plan (branch `Muse-Assist/template-sync`, PR title, full new file contents per drifted repo) that a Fleet Tools git-relay driver consumes to open one sync PR per drifted repo.

## Schedule And Sequencing

`scripts/template-sync.workflow.yml` is the scheduled workflow (Mondays 10:00 UTC, plus on demand).  It is staged outside `.github/workflows/` for one reason: the MA seat's GitHub App installation on this repo lacks the `workflows: write` permission, so the git-relay refused (403, resource_not_accessible) every ref or commit carrying a workflow file.  Moving this one file into `.github/workflows/` — a one-file follow-up once the seat App holds workflows:write on AI-Fleet-Coordinator — turns the schedule on; nothing else changes.  Per the issue's rule, the apply half starts only after a check run has completed clean for the whole fleet; the workflow therefore runs the check only.  The scheduled clone step needs the `FLEET_TEMPLATE_SYNC_TOKEN` secret (read access to every fleet repo); without it the verdict is BLOCKED, not a pass.

## First Run (Dec 13, 2026)

Run from the mega-drive lane against the only checkout available on that host (this repo, which is the exempt source): every other fleet repo reported UNVERIFIED (no checkout), so the verdict was BLOCKED.  That is the honest fleet state from that stage — the mechanism is landed; the first fleet-wide clean check is the remaining step before any sync PRs.
