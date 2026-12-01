# commit-read-933 deploy transaction

**Preparation only.  Merging this package activates nothing; every step below is a separate owner-executed gate.  This package is the deployment half of AFC#933: the source fix merged on 2026-11-30 as PR #2717 (squash `af7cba7711c155de5b15ef45a6ddfb541b13342f`), but the Python relay on the host still runs the pre-fix `workflow_verbs.py`, so the relay's own one-mebibyte response bound still refuses a merge commit with a large first-parent diff.  Observed on 2026-11-30 from seat MM: merge commit `0269cee8269dd4f10ab820cf7932d9aa37456923` (189 files, about 1.38 MB of diff) answers `unavailable` ("git-relay answered in a way this server could not read") for both `gr_wf_git_commit_get` and `gr_wf_commit_get`, while a small commit reads without trouble.  The commit object is fine; only the rendered diff is refused, so the repair reads the same fields from the git database instead.**

## What this deploys

This transaction replaces only the relay's commit-read module, `git_relay/workflow_verbs.py`, between two exact reviewed images:

| Image | SHA-256 |
|---|---|
| Before (installed image this package expects) | `a88898d1dc403b004195808f31e7da5e956862b57bccc5d5c4870f4b4ac7578f` |
| After (reviewed candidate) | `34bd6b77b25dbfcc0790dfb855fcc85e9a44175eaf0347b6882da194a981918e` |

Nothing else changes: the finite recovery engine closure in the runner package is pinned byte-for-byte to the engine modules on main, and the runtime proof pins the execution-time policy digest, so a policy that differs from the one observed at build time aborts the attempt instead of deploying against a different policy.

## Why the candidate is derived, not copied

The live `workflow_verbs.py` is not any blob in this repository's history.  The November 29 admission work installed the module outside the transaction process, and the file it installed is a mix: it carries the #2625 and #2635 changes but not #2586. A candidate taken from a checkout would therefore install six other merged changes along with the AFC-933 fix.

So the candidate is derived and pinned instead: the builder takes the live baseline and applies `afc933-commit-read.patch`, the exact AFC-933 delta taken from the merged source (`git diff 288101275 af7cba771` for this file), with Git's own patcher.  The builder refuses a baseline that is not the pinned one, a delta that does not apply cleanly, and a result that is not the pinned AFTER image.  The delta file's own digest is pinned too, so the reviewed delta cannot be edited without the build refusing.

## What the delta contains, and what it deliberately leaves behind

The delta is four hunks and nothing else:

- `COMMIT_DIFF_REFUSED = 409`, the provider's refusal status for a commit read beside 404 and 422;
- `wf_git_commit_get` answers a refused commit read from the git database instead of raising;
- `wf_commit_get` answers the same refusal the same way, in the REST shape its callers already read;
- `_commit_read_refused` and `_commit_from_git_database`, the classifier and the fallback read.

The live module is behind AFC main on six other merged changes: #2586 (the auto-merge refusal classification), #2650 (code-search qualifiers), #2653 (the unresolved-review-thread merge refusal), #2654 (the branch-create read-back), #2656 (the installation-wide repository listing) and #2692 (the scanner bearer twin, the size-refusal mapping and issue-list paging).  None of them is installed by this transaction, and none of them is lost by it: each is a merged change with its own deployment, and this transaction changes only the commit read.  A transaction named for one commit read that quietly carried six other behaviours onto a production relay would misstate what it does and make the rollback ambiguous.

## Exact images and one attempt

- BEFORE is the SHA-256 of the `workflow_verbs.py` this transaction replaces.  The builder refuses any other live bytes ("live commit read module baseline drift").  Before building, the operator runs `sha256sum` on the live module; if the digest is not the BEFORE above, STOP and report the live digest, and no other step in this runbook applies.
- AFTER is the SHA-256 of the reviewed candidate, which is the live baseline with the reviewed AFC-933 delta applied.  The builder refuses a delta that does not apply cleanly and a result that is not the AFTER above.
- The live relay configuration digest and the seat policy digest are execution-time observations, never source constants: `build.py` refuses to run until the operator supplies both as explicit `--config-sha256` and `--policy-sha256` arguments (digests only, never file contents, and they are never hardcoded here).
- The seat policy digest is the digest of the credential the running relay actually reads: the systemd credential `/run/credentials/git-relay.service/seat-policy`.  The live unit selects `GIT_RELAY_SEATS_CREDENTIAL=seat-policy` with `CREDENTIALS_DIRECTORY=/run/credentials/git-relay.service`, and the relay's own `policy_input` module refuses any other binding.  The physical `/var/lib/private/git-relay/seats.json` is not the relay's input, so its digest is never this package's policy observation.
- One root, one attempt: the supervisor journal makes a root single-use.  A retry is a fresh build under a new `--name` (`commit-read-933-a01`, `-a02`, ...); never re-run a root whose journal exists.

## Custody

The relay code directory and its modules must be root-owned with no group or other write bits, and the manifest row's live file must be exactly uid 0, gid 0, mode 0644. Verify with `stat`; take custody only if it is not already held, without touching trust boundaries:

```sh
chown root:root /opt/git-relay/git-relay/git_relay
chown root:root /opt/git-relay/git-relay/git_relay/workflow_verbs.py
chmod 0755 /opt/git-relay/git-relay/git_relay
chmod 0644 /opt/git-relay/git-relay/git_relay/workflow_verbs.py
stat -c '%U:%G %a %n' /opt/git-relay/git-relay/git_relay/workflow_verbs.py
sha256sum /opt/git-relay/git-relay/git_relay/workflow_verbs.py
```

and confirm the printed digest equals BEFORE above before continuing.

## Runbook

1. Immediately before building, capture the two execution-time digests (print only the digests):

   ```sh
   sha256sum /etc/git-relay/config.env
   sha256sum /run/credentials/git-relay.service/seat-policy
   ```

2. Build in a fresh scratch directory from the merged checkout that contains this package:

   ```sh
   python3 -I git-relay/deploy/commit-read-933/build.py \
     --repo <merged-checkout> \
     --before /opt/git-relay/git-relay/git_relay/workflow_verbs.py \
     --output <fresh-scratch-dir> \
     --config-sha256 <config digest from step 1> \
     --policy-sha256 <seat policy credential digest from step 1>
   ```

   For a retry, add `--name commit-read-933-aNN` and use the matching root and unit below.

3. Stage exactly `manifest.json`, `0.candidate`, `runner.py` and `runner-package/git_relay/*.py` from the build output, root-owned, into `/opt/git-relay/transactions/commit-read-933/`.  Nothing else enters the root.

4. Stage the operating seat's own proof bearer as `/opt/git-relay/transactions/commit-read-933/own-seat-proof-bearer` (root:root, mode 0600).  It is execution-time custody only: never in source, the manifest, logs or command arguments, and it is removed after the attempt.

5. Run via a transient oneshot supervisor unit (exact command line):

   ```sh
   systemd-run --unit=git-relay-commit-read-933.service \
     --property=Type=oneshot \
     --property=User=root \
     --property=TimeoutStartSec=120 \
     --property=TimeoutStopSec=90 \
     --property=KillMode=control-group \
     --property=ExecStopPost=/usr/bin/python3\ -I\ /opt/git-relay/transactions/commit-read-933/runner.py\ recover \
     --property=UMask=0077 \
     /usr/bin/python3 -I /opt/git-relay/transactions/commit-read-933/runner.py deploy
   ```

   These are exactly the properties `supervisor_unit` requires and `Runner.verify_unit` checks against actual systemd state.  The outcome is in the unit's journal: `freeze predicates=...` means the relay was busy at the freeze and nothing was written (the relay was resumed unchanged); continue with the next attempt root from step 2.

6. Verify, beyond the engine's own proof (new process, pinned hashes, loopback `healthz` 200, two runtime proof passes):

   ```sh
   sha256sum /opt/git-relay/git-relay/git_relay/workflow_verbs.py
   ```

   must print the AFTER digest, and the operator confirms the repair behaviourally through the relay, from the operating seat:

   - the pinned oversized merge commit `0269cee8269dd4f10ab820cf7932d9aa37456923` now reads through `gr_wf_git_commit_get` and `gr_wf_commit_get`, answering the sha, the tree, the parents and the message;
   - a small commit still reads, with the same shape as before.

   A read that still answers `unavailable` for the oversized commit is a failed deployment, not a successful one.

## Verification record (2026-11-30)

Every claim below is a command and its output, not a summary.  The commands run from the merged checkout that contains this package, against the live relay on the relay host.

**1. The package tests, without the host.**  `cd git-relay/deploy/commit-read-933 && python3 -m unittest test_package -v` prints `Ran 20 tests in 0.089s` and `OK (skipped=1)`.  Nineteen tests run from the package alone; `test_live_baseline_derives_the_pinned_candidate` is skipped because it needs the host's own bytes, which a reviewer without the host does not have.  The seventeenth, `test_preflight_commands_are_bounded`, holds the pre-flight's helper commands to an explicit timeout and checks that a timeout and a missing executable each exit with their own code.  The eighteenth and nineteenth, `test_a_hung_patcher_is_refused` and `test_the_patcher_runs_under_a_timeout`, do the same for the builder's patcher: a hung `git apply` refuses the build, and the call carries the bound.  The twentieth, `test_a_failing_command_ends_the_preflight`, holds that a helper which fails on its own terms ends the pre-flight with the command and its stderr, instead of leaving the caller to fail later on an empty answer.

**2. The package tests, with the live baseline.**  `AFC933_LIVE_BASELINE=/opt/git-relay/git-relay/git_relay/workflow_verbs.py python3 -m unittest test_package` prints `Ran 20 tests in 0.230s` and `OK`.  With the variable set, the skipped test runs: the builder takes the host's own live module and derives the pinned candidate from it.

**3. The builder.**  `python3 -I git-relay/deploy/commit-read-933/build.py --repo <merged-checkout> --before /opt/git-relay/git-relay/git_relay/workflow_verbs.py --output <fresh-scratch-dir> --config-sha256 b5bf97e5c7f72f4ddb13f3f38527946e221ac092d97197b96a1ec51285b300a9 --policy-sha256 54dddc91d6384fbbdb99d7836b41dfc99783b332b77b8b538ebd86a8522f0cbd` prints:

```json
{"images": ["34bd6b77b25dbfcc0790dfb855fcc85e9a44175eaf0347b6882da194a981918e"], "manifest": "f819433a312e6dee85d8a0b415c36217b3ff65211354f111bde45d5068cafd9b", "proof": "350bfbb15dd24238d13c7c4b39a46a07a2a82022749b62095b1ea4ec4ebdb184", "root": "/opt/git-relay/transactions/commit-read-933", "runner": "ae50e1783e5649fb456aa719da1344f0609a82cb1d7e3dd9a5a5004105665d11", "unit": "git-relay-commit-read-933.service"}
```

and `sha256sum <fresh-scratch-dir>/0.candidate` prints `34bd6b77b25dbfcc0790dfb855fcc85e9a44175eaf0347b6882da194a981918e`, the pinned AFTER image.  The two digests the build was given are the values observed on the host on 2026-11-30: the relay configuration file and the seat policy credential the running relay reads.

**4. The pre-flight against the live relay.**  It runs as root, because the credential selector reads the relay's own process environment, and it runs its helper commands under a thirty-second bound, so a hung `systemctl` or `sha256sum` ends the attempt instead of hanging it, and a helper that fails on its own terms ends it with the command and its stderr rather than an empty answer.  `python3 -I git-relay/deploy/commit-read-933/preflight.py --build <build-output-dir> --bearer <own-seat-bearer>` prints:

```text
relay pid: 3919392
live image: a88898d1dc403b004195808f31e7da5e956862b57bccc5d5c4870f4b4ac7578f
proof baseline: a88898d1dc403b004195808f31e7da5e956862b57bccc5d5c4870f4b4ac7578f
proof candidate: 34bd6b77b25dbfcc0790dfb855fcc85e9a44175eaf0347b6882da194a981918e
selector reads the measured credential: True
proof on the live image: True
proof on the candidate image: True
small commit: b4bb72b0a224d4848c67b956086042463a2ebe51 status 200 sha ok: True
oversized merge commit: 0269cee8269dd4f10ab820cf7932d9aa37456923 status 502
oversized answer: {"error": "github response failed deterministic validation", "github_status": 0, "github_code": "response_too_large", "retryable": false}
```

The output above was reproduced on 2026-11-30 with the timeout bound in place; the bound changes how a hung helper ends, not what the pre-flight prints.  The last two lines are the pre-deploy failure this transaction repairs: the relay's own one-mebibyte response bound refuses the rendered diff of that merge commit, and the commit object itself is fine.  After the transaction the same command must answer 200 for that commit; that is step 6 of the runbook.

**5. What the builder refuses.**  A baseline that is not the pinned BEFORE, a delta that is not the pinned delta file, a delta that does not apply cleanly, a patcher that does not finish inside its sixty-second bound, a result that is not the pinned AFTER, and a proof template that is not the pinned proof are each refused by name.  The stale-pin case is a real observation, not a hypothetical: when the autofix lane reformatted `runtime_proof.py`, the builder refused the build with `runtime proof template drift` until the pin was refreshed.

## Rollback

Rollback is automatic inside the transaction: a failed phase restores the exact old bytes and proves the old runtime before the attempt ends.  Reversal after a committed transaction is a NEW transaction whose before/after images are this package's images swapped; never edit this package's pins to reuse its root.
