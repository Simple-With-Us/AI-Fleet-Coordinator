# patchscan-bearer-twin deploy transaction

**Preparation only. Merging this package activates nothing; every step below is
a separate owner-executed gate. This package is the deployment half of the
patch-scanner bearer twin fix: AFC#2635 narrowed the bearer pattern in the
relay's full-text scanner, and its own report named the twin pattern in the
patch scanner as the remaining follow-up. The twin fix (the same identifier
carve-out, in the patch scanner and its parity copies) lands in code first;
this transaction then replaces the host's `patch_secretscan.py` with the
fixed image. Until it runs, a patch whose added lines carry an
`Authorization: Bearer <ALL-CAPS_SNAKE>` header naming the constant the value
is read from is still refused as a credential.**

## What this deploys

This transaction replaces only the relay's full-text secret scanner,
`git_relay/patch_secretscan.py`, between two exact reviewed images:

| Image | SHA-256 |
|---|---|
| Before (installed image this package expects) | `e5fa39aacb8e785ee7746886b568b21529f67adc01ea254fb6ef99bf7570bdeb` |
| After (reviewed candidate) | `558413434fee160b2dab458d0bbd4455f97cebef4ebacea3e819a406ca24c508` |

The before image is `patch_secretscan.py` on main at `240cdaa5`, the parent
of the twin fix's merge; the after image is the fixed file from that merge.
Nothing else changes: the finite recovery engine closure in the
runner package is pinned byte-for-byte to the engine modules on main, and the
runtime proof pins the execution-time policy digest, so a policy file that
differs from the one observed at build time aborts the attempt instead of
deploying against a different policy.

## The change

The twin fix narrows the bearer detector in the patch scanner exactly as
AFC#2635 narrowed `find_secret`: a token that is entirely an ALL-CAPS_SNAKE
identifier (an optional trailing period, then a non-token character or end of
text) names the constant or environment variable the value is read from, and
is not a credential. Every other value shape still refuses, and Basic is
unchanged. The full-text scanner is a separate module and a separate
transaction (`secretscan-bearer-2635`); this package does not touch it.

## Exact images and one attempt

- BEFORE is the SHA-256 of the `patch_secretscan.py` this transaction replaces.
  The builder refuses any other live bytes ("live patch_secretscan.py module
  baseline drift"). Before building, the operator runs
  `sha256sum /opt/git-relay/git-relay/git_relay/patch_secretscan.py`; if the digest
  is not the BEFORE above, STOP and report the live digest — a new package
  pin is needed, and no other step in this runbook applies.
- AFTER is the SHA-256 of the reviewed module taken from the merged checkout
  the builder is pointed at. The builder refuses a checkout whose file
  differs.
- The live `config.env` and the physical `seats.json` policy digests are
  execution-time observations, never source constants: `build.py` refuses to
  run until the operator supplies both as explicit `--config-sha256` and
  `--policy-sha256` arguments (digests only, never file contents, and they
  are never hardcoded here).
- One root, one attempt: the supervisor journal makes a root single-use.
  A retry is a fresh build under a new `--name` (`patchscan-bearer-twin-a01`,
  `-a02`, ...); never re-run a root whose journal exists.

## Custody

If `/opt/git-relay/git-relay/git_relay` is not yet in operator custody, the
qualified operator first runs, as root:

```sh
chown root:root /opt/git-relay/git-relay/git_relay
chmod 0755 /opt/git-relay/git-relay/git_relay
stat -c '%U:%G %a %n' /opt/git-relay/git-relay/git_relay
sha256sum /opt/git-relay/git-relay/git_relay/patch_secretscan.py
```

and confirms the printed digest equals BEFORE above before continuing.

## Runbook

1. Immediately before building, capture the two execution-time digests
   (print only the digests):

   ```sh
   sha256sum /etc/git-relay/config.env
   sha256sum /var/lib/private/git-relay/seats.json
   ```

2. Build in a fresh scratch directory from the merged checkout that contains
   this package:

   ```sh
   python3 -I git-relay/deploy/patchscan-bearer-twin/build.py \
     --repo <merged-checkout> \
     --before /opt/git-relay/git-relay/git_relay/patch_secretscan.py \
     --output <fresh-scratch-dir> \
     --config-sha256 <config digest from step 1> \
     --policy-sha256 <policy digest from step 1>
   ```

   For a retry, add `--name patchscan-bearer-twin-aNN` and use the matching
   root and unit below.

3. Stage exactly `manifest.json`, `0.candidate`, `runner.py` and
   `runner-package/git_relay/*.py` from the build output, root-owned, into
   `/opt/git-relay/transactions/patchscan-bearer-twin/`. Nothing else enters
   the root.

4. Stage the operating seat's own proof bearer as
   `/opt/git-relay/transactions/patchscan-bearer-twin/own-seat-proof-bearer`
   (root:root, mode 0600). It is execution-time custody only: never in source,
   the manifest, logs or command arguments, and it is removed after the
   attempt.

5. Run via a transient oneshot supervisor unit (exact command line):

   ```sh
   systemd-run --unit=git-relay-patchscan-bearer-twin.service \
     --property=Type=oneshot \
     --property=User=root \
     --property=TimeoutStartSec=120 \
     --property=TimeoutStopSec=90 \
     --property=KillMode=control-group \
     --property=ExecStopPost=/usr/bin/python3\ -I\ /opt/git-relay/transactions/patchscan-bearer-twin/runner.py\ recover \
     --property=UMask=0077 \
     /usr/bin/python3 -I /opt/git-relay/transactions/patchscan-bearer-twin/runner.py deploy
   ```

   These are exactly the properties `supervisor_unit` requires and
   `Runner.verify_unit` checks against actual systemd state. The outcome is
   in the unit's journal: `freeze predicates=...` means the relay was busy at
   the freeze and nothing was written (the relay was resumed unchanged);
   continue with the next attempt root from step 2.

6. Verify, beyond the engine's own proof (new process, pinned hashes,
   loopback `healthz` 200, two runtime proof passes):

   ```sh
   sha256sum /opt/git-relay/git-relay/git_relay/patch_secretscan.py
   ```

   must print the AFTER digest, and the operator confirms the scanner change
   behaviourally through the relay, from the operating seat:

   - a `file_patch` on a scratch branch whose added lines include an
     `Authorization: Bearer <ALL-CAPS_SNAKE>` header naming the constant the
     value is read from now lands;
   - a control patch adding a literal credential-shaped value still refuses.
     A change that stops refusing real credentials is a failed deployment,
     not a successful one.

## Rollback

Rollback is automatic inside the transaction: a failed phase restores the
exact old bytes and proves the old runtime before the attempt ends. Reversal
after a committed transaction is a NEW transaction whose before/after images
are this package's images swapped; never edit this package's pins to reuse
its root.
