# Git Relay backend deploy-on-merge (design, inert)

Status: DESIGN. Nothing in this PR installs, activates, restarts or widens
anything. Host activation, new privileges and the first live run stay held
until the exact first release and its supported authority are established.

## Problem

AFC #3019 (wf_org_installation_audit) exposed the gap: the Fleet Tools Worker
catalog deploys automatically on merge (worker-deploy.yml, path-filtered,
head-attested), but the git-relay backend on the relay host only advances by a
manually run operator process (root-owned copies, blob-id checks, backup,
restart with health check and rollback; last run Dec 3-4). The pinned
digest-fenced deployment transaction (deploy_manifest.py) is a one-off bound
to patch-1429's exact five files; by design nothing may select another
manifest, so it cannot carry general releases.

Consequence of the gap: the live relay ran 2026-12-12 code from Dec 3-4 with
20+ reviewed, merged PRs absent from the host.

## Authority

Jay's standing instruction: PRs deploy and auto-deploy from main for every PR
and every repo (iMessage phonemsg-01M9P2F0V872C6HFQ7SNR7FR2D and
phonemsg-01M9P2G92XH4T3EV76KQV1GVZP, Dec 12), executed through normal review
and merge gates (todo-01M53GPYYGXEM2G7E53PWCP7SF). This PR ships the reviewed
pieces inert; activation is a separate operator step.

## Design

Pull-based host runner, modeled on the existing code-main-sync timer pattern
and the worker-deploy attestation discipline:

1. Fetch origin/main and record the exact head sha; the merged commit itself
   is the pinned manifest. No request, caller or network input may select a
   different manifest, destination or command.
2. Baseline gate (git-relay/deploy/baseline_inventory.py, this PR): classify
   every deployed Python file against main history. Verdicts:
   - CLEAN: one single commit's bytes explain the whole tree (that commit is
     the baseline; it may be behind main).
   - MIXED: every file matches some commit but no single commit explains the
     tree.
   - UNEXPLAINED: at least one file matches no scanned commit (locally
     modified or never committed).
   History window 400 commits, per-file match list capped at 10; both caps
   fail toward MIXED/UNEXPLAINED, never toward a false CLEAN.
3. Any verdict other than CLEAN refuses the run and emits the drift
   inventory (paths, matched commits, nearest-commit diff sizes; never file
   contents, never credential paths). The runner never overwrites, merges or
   "reconciles" an unexplained or mixed baseline.
4. On CLEAN-behind-main: materialize the exact release bytes for the code
   roots from git objects into a fresh root-owned directory, verify every
   file's blob id against the attested commit, back up the live tree, swap
   atomically, restart git-relay.service, probe health, and roll back with
   alert on any failure. seats.json, config.env, credentials and every
   non-code path are out of scope; policy installs remain on the existing
   seat_policy.py digest-fenced route.

## First release is blocked on the live baseline, by design

The live tree currently classifies UNEXPLAINED (run of this PR's classifier,
2026-12-12 21:30 CT, 44 files):

- 37 files match current main.
- 4 files pinned at committed versions: policy.py (78b6174bc era),
  provenance_patch.py, reviewed_fixtures.py and secret_scan.py (all at
  cbaed96a7714, #2878, Dec 4).
- 3 files match no commit in 400 commits of main history:
  - workflow_verbs.py (~241 lines from nearest): an uncommitted Dec 4
    private-comment route - _issues_bearer(), _issues_get(),
    private_comment_body_and_bearer(), and a user_fallback path in
    _issue_before_write - implementing Jay's 2026-12-04 rule that PR comments
    on private repos post as Jay with the bot's bracket.
  - server.py (~89 lines from nearest): the same feature area -
    _owner_comments_token_from_cli() and _private_comment_route().
  - patch_secretscan.py (~39 lines from nearest): a local lockfile-SRI
    blanking patch (_blank_lockfile_sri) to the file-content scanner that
    main removed in #2875 - so the live tree still runs the removed scanner,
    with a local patch main never saw.

Reconciliation is an operator decision, not this runner's: land the private-
comment route as a reviewed PR or knowingly drop it, decide the scanner's
fate against #2875, and re-pin the four old files knowingly. Until the tree
classifies CLEAN, the runner refuses every release and only reports drift.

## Shared path

Wise's AFC #3018 (caller-bound installation selection read) backend rollout
uses this same path; one design serves both. Coordination via main.

## Follows

Implementation PR after design acceptance: the host runner, its systemd
unit/timer templates (un-installed), fake-host transaction tests, and the
health-probe contract. Activation, first live run and the reconciled first
release remain owner/operator decisions.
