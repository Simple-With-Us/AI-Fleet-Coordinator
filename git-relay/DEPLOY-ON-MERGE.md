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

## Rollout safety (Wise's #3021 review findings, carried)

1. **Safe restart conditions and bounded recovery.** The runner restarts only
   when the relay shows no in-flight write verb and no unverified write
   outcome in its audit log; a deploy attempt gets exactly one automatic
   rollback (restore the recorded baseline image), and any rollback failure or
   second failure stops the runner for an operator - it never loops retries
   against a production service.
2. **Release qualification before any restart.** The candidate must pass an
   authenticated own-App repository read built from the exact candidate bytes
   in a transient unit (the verify-apps custody route), and the runner records
   evidence that the OLD backend rejects the NEW operation honestly (the
   unknown-action refusal), so a post-deploy success is attributable to the
   deploy rather than to the operation having already existed.
3. **Post-rollback verification.** A rollback is verified, not assumed: the
   restored tree must hash back to the recorded baseline digest exactly, the
   service must answer a known authenticated read, and the relay audit log
   must show no write outcome left unverified by the interrupted attempt.
4. **Rollout receipt before catalog advertisement.** The Worker catalog and
   the backend are separate deployments; a new operation is advertised only
   after a verified backend rollout receipt exists: attested commit, baseline
   digest, health proof, and the result of one live authorized read-only call
   (for wf_org_installation_audit today: the honest sanitized 404). The
   receipt links the two layers so catalog and backend can never silently
   disagree about what is deployed.

The baseline classifier itself now batches tree reads by blob id (no
per-file/per-commit subprocess fanout), bounds every git call with a timeout
(distinct exit code 5), and counts a deployed-missing Python file present in
the candidate commit as UNEXPLAINED, so a deletion cannot hide inside a
CLEAN verdict (Kody review on this PR).

## Shared path

Wise's AFC #3018 (caller-bound installation selection read) backend rollout
uses this same path; one design serves both. Coordination via main.

## Follows

Implementation PR after design acceptance: the host runner, its systemd
unit/timer templates (un-installed), fake-host transaction tests, and the
health-probe contract. Activation, first live run and the reconciled first
release remain owner/operator decisions.

## Steady release activation (journal line, AFC-1008)

This section replaces the generation-guard activation. `main_reconciler_bootstrap_driver.py` now refuses to
run: its start path could not deploy (launcher lock contention, the candidate restored on its own start, one
release only, and a sealed tree without its builder).

Parts, installed once outside the payload in `/usr/local/lib/git-relay-release`:

- `release_launcher.py`: `ExecStartPre` (root) claims the generation for this invocation from the journal,
  `ExecStart` (service user) runs it. A candidate is claimed only while a controller holds the deployment
  lock. A crash or reboot mid-release starts the last qualified generation.
- `release_live.py`: the timer tick, recovery, and `clear-hold --transaction <id>`. No GitHub API call unless
  relay code on main differs from the running generation. A refusal before the service stops leaves the timer
  on; a restore or recovery turns it off until an operator clears the hold.

The one owner-authorized root step, from a clean clone of main:

    python3 -B git-relay/deploy/release_install.py --commit=<deployed sha> --release-commit=<main sha>
    # check only; add --apply to arm

It restarts `git-relay.service` once on identical code, proves it with a service-read through loopback (using
the existing `/etc/git-relay/review-alerts-service-read.key` in place), and only then enables
`git-relay-release.timer`. A failure removes the drop-in and units and restarts the service as before.

After activation `/opt/git-relay/git-relay` is no longer the running code. Drift checks must read the active
generation (`release_live.py status`, then `/var/lib/git-relay-release/store/<active>`), and a file copied into
`/opt/git-relay` no longer deploys. Changes to the launcher or controller themselves need another root step: the same command with
`--update-controller`, which requires the armed, settled state, checks the new code against the live journal, swaps the directory as
a unit, restarts the service once to prove it, and puts the old code back if that fails. The
installer applies the same reviewed-main check to `--release-commit` as the timer applies to a release.

Known limits: main is deployable only when its head commit came through a PR whose `git-relay` tree matches
the merged tree and whose `test`, `gitleaks` and `Kody Code Review` checks succeeded; anonymous GitHub limits
or timeouts refuse and retry.
