# GitHub-main-driven Relay reconciler boundary

Status: source-only design, planner, reviewed-main trigger, dry-run runtime
and disarmed systemd adapter. This directory must not install or activate
anything by itself.

## Verified existing routes

The current server routes do not provide a reviewed Relay bootstrap:

- `fleet-cli-server-update.yml` can signal the existing forced SSH command for
  `fleet-cli-git-update.service`, but that service only updates the fleet CLI
  checkout and cannot install systemd Relay custody.
- The Hetzner GitOps reconciler only checks/copies tracked files. It does not
  reload systemd, restart `git-relay.service`, enable timers or cover Relay.
- `fleet-host-autodeploy.sh` is a broad root-owned host script. It can update a
  configured runtime checkout and restart units, but the script is not tracked
  in AFC source, and its current runtime member configuration lists only
  BotFleet units. It has no Relay member, no sealed-generation custody and no
  systemd drop-in/bootstrap path. It is not a reviewed route for Relay.
- `code-main-sync` only fast-forwards clean Code checkouts. The deploy guards
  only coalesce/trigger Coolify deployments.

## Review sequence

Echo confirmed on 2026-12-15 that this source-only reconciler has no exact file
overlap with Echo's Relay work and that Echo knows no reviewed host-bootstrap
route. AFC #3081 is useful only as a design reference for atomic writes,
durable intent, rollback and ordinary receipts; it is not systemd evidence and
not activation authority.

## Qualified offline boundary

This change separates three pieces explicitly:

- The timer trigger below is documentation only in this PR; no unit is
  installed or enabled here.
- `main_reconciler.py` is the pure planner. It has no network, filesystem or
  systemd I/O.
- `main_reconciler_runtime.py` is the scoped dry-run runtime. It drives the
  guard through preflight, stage, one same-service stop/start, receipt binding,
  commit or restore, and refuses any adapter that does not declare
  `live_effects = False` and `unit = "git-relay.service"`. Its tests qualify
  success, failed start/restore, no-op, pre-stop refusal, wrong-unit refusal
  and live-adapter refusal offline. The dry-run seam remains test-only.
- `main_reconciler_trigger.py` is the reviewed-main trigger source. It fetches
  only `origin/main`, requires the baseline to be an ancestor, requires exactly
  one merged GitHub PR for the main commit, requires the reviewed head's Relay payload tree (`git-relay` plus
  `scripts/fleet_infisical.py`) to match the same payload tree on main, and requires exact-head `test`, `gitleaks` and Kody
  success before binding the built inventory. Its tests use synthetic git and
  GitHub readers; it performs no host mutation.
- `main_reconciler_systemd.py` is the production systemd adapter source. It is
  scoped to the existing `git-relay.service`, disarmed by default, uses an
  injected command/probe surface, and is tested against a synthetic systemd
  host for commit, failed-start restore, disarmed no-call and dry-run/live
  separation. It is not installed or armed by this PR.
- `main_reconciler_bootstrap.py` is the bootstrap installer seam. Against an
  injected synthetic host it stages baseline/candidate, records the guard
  drop-in plus disabled reconciler service/timer paths, reloads systemd, and
  maps the rehearsal receipt to the timer decision. Only a committed qualified
  receipt may enable the timer; restored-baseline and no-op receipts keep it
  disabled so a failed release cannot retry itself.
- `main_reconciler_bootstrap_writer.py` is the constrained production writer
  source. It accepts only the exact three-file manifest and two fixed
  generation labels, initializes the guard metadata, verifies the existing
  `git-relay.service`, stages both generations, writes only the fixed paths,
  runs `systemd-analyze verify`, reloads systemd, and restores prior files,
  generations and guard state on failure. Its tests run entirely against a
  temporary synthetic root and fake commands; it is not installed or executed
  against the host by this PR.

## Smallest coherent plan

1. Land the exact-head reviewed generation guard (#3082 or its successor).
2. Land the source-only reconciler, reviewed-main trigger, scoped dry-run
   runtime, disarmed systemd adapter, bootstrap installer seam, constrained
   production writer and synthetic-host tests in a separate PR. The reconciler
   remains inert until the bootstrap below installs its unit.
3. Run one separately authorized, finite direct-host bootstrap transaction.
   This step is not authorized by the GitHub-only goal and is the only direct
   host change in the plan.

### Supported trigger

The smallest trigger is the reviewed `GitMainSource`/`GitHubChecksApproval`
path in `main_reconciler_trigger.py`, run by a root-owned
`git-relay-main-reconciler.timer` every five minutes after bootstrap. It
fetches only AFC `origin/main`; no caller, webhook payload or request selects
the release. The timer unit itself remains uninstalled in this PR. A narrowly
forced GitHub push signal can be added later, but it is not required for the
smallest route and would need its own reviewed credential or forced-command
scope.

### Approved-main verification

For each candidate run the reconciler must:

1. Fetch `origin/main` from GitHub and record the exact SHA.
2. Verify the recorded baseline is an ancestor of that main commit.
3. Verify the commit range being deployed came from protected `main`; for the
   public AFC repo, read GitHub's commit/check association without a new
   credential and require the exact associated PR head checks, including Kody
   Code Review, to be successful. If GitHub cannot supply that evidence, refuse.
4. Build the candidate only from pinned Git objects and compute the complete
   inventory manifest.
5. Bind `{sourceCommit, candidateInventorySha256}` into `plan_release` as the
   reviewed-release evidence. A mutable checkout, unbound commit, failed or
   neutral check, non-ancestor baseline, mixed live inventory or unavailable
   review evidence refuses before any stop.

### Remaining one-time bootstrap work

After #3082 and this PR land and #3085 is rebased/requalified on then-current
main, the remaining permission is concrete: one owner-authorized bounded root
transaction on the existing Relay host, using the reviewed writer and adapter.
It may write only the exact baseline/candidate generation trees and guard state
under `/var/lib/git-relay/generation`, the three fixed systemd files
(`/etc/systemd/system/git-relay.service.d/95-generation-guard.conf`,
`/etc/systemd/system/git-relay-main-reconciler.service`, and
`/etc/systemd/system/git-relay-main-reconciler.timer`), run `daemon-reload`,
and start the existing `git-relay.service` once with commit-or-restore. It
grants no general-purpose root route, changes no host access, and installs no
credential, ingress, policy or unrelated unit.

No existing host route is authorized for that transaction:
`fleet-host-autodeploy` is unreviewed and not Relay-scoped, the Hetzner
reconciler cannot reload/restart, and the old finite deploy runner is bound to
its historical manifest. Staging files, installing disabled units and
`daemon-reload` are production changes, not pre-approval steps. The synthetic
rehearsal against the exact inventory remains offline before the owner decision.
The armed transaction enables the timer only after a committed same-service
candidate receipt. A restored-baseline receipt proves recovery only and leaves
the timer disabled so it cannot retry the failed release.

### Same-service bootstrap

The direct-host transaction is finite and exact:

1. Verify the live service is `git-relay.service`, classify its installed code
   as one exact baseline, and refuse any mixed or unexplained file.
2. Stage that baseline and the reviewed candidate in sealed generations.
3. Install the reviewed guard drop-in for the same `git-relay.service` and the
   inert reconciler unit/timer.
4. `daemon-reload`, stop `git-relay.service`, start the same service once
   through the guard, then collect health, authenticated-read, generation and
   ledger receipts.
5. Commit the selector only after proof. On failure, select baseline, start the
   same service once, and prove the restored old runtime before serving again.

No parallel Relay service takes traffic. No credential, ingress, policy or
unrelated unit change is part of the bootstrap.

### Rollback

- Before selector commit: recover the baseline generation and prove the old
  runtime.
- During the post-commit qualification window: one automatic selector flip to
  the last qualified generation, one same-service restart, then health,
  authenticated-read and no-unverified-write proofs. The timer is disabled
  while the restored receipt is assessed.
- After qualification: emergency rollback is a reviewed main revert deployed by
  the same reconciler; no direct host edit. A bad committed generation outside
  the qualification window disables the timer and waits for that reviewed
  revert rather than selecting another host action.
- There is at most one candidate start and one automatic rollback. A second
  failure stops the reconciler/timer and raises an operator alert; it never
  loops restarts against production.

### Expected downtime

Staging and verification happen before the stop. The only planned user-visible
window is one `git-relay.service` restart. A tighter live estimate has not been
measured; the transaction budget is 90 seconds before automatic restore begins.

### Exact stop conditions

Refuse before stopping the service when any of these is true:

- live baseline is mixed, unexplained, missing files, or not an ancestor of the
  candidate;
- fetched-main, associated-PR, check, inventory, manifest, guard metadata,
  systemd unit, lock, disk-space or root-owned-anchor verification fails;
- the service has an in-flight write verb or an unverified write outcome;
- old runtime health/authenticated read is not proven before staging completes;
- another deployment transaction holds the lock or a start/stop job is pending.

Stop and hold for an operator when candidate start, candidate proof, baseline
restore, restored-runtime proof, ledger reconciliation or the 90-second budget
fails. The reconciler leaves the safest verified state, disables future runs,
and reports the exact failing receipt.

## Steady state after enablement

After bootstrap, ordinary updates and recovery come only from reviewed AFC
`main`:

1. The timer fetches `origin/main`.
2. It builds the candidate from pinned Git objects and calls the pure
   `main_reconciler.py` transition.
3. The host adapter stages the inactive sealed generation, starts the existing
   service once, and binds the runtime receipt through `main_release_receipt.py`.
4. Success commits the candidate; failure restores the last qualified
   generation and proves the old runtime before serving again.

The reconciler never treats a mutable checkout, Kody-neutral review, unbound
commit, same-commit conflict or non-ancestor baseline as deployable. An
unrelated main merge whose complete Relay inventory is unchanged returns
`no-code-change` without a stop, receipt or timer change. It never uses
`fleet-host-autodeploy.sh` as Relay authority.
