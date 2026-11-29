# secretscan-bearer-2635 deploy transaction

**Preparation only. Merging this package activates nothing; every step below is
a separate owner-executed gate. This package is the deployment half of
AFC#2635: the code merged on 2026-11-28, and the hosted Worker front picked it
up, but the Python relay on the host still runs the pre-merge `secret_scan.py`,
so the bearer false positive it fixed is still live on the relay path
(observed 2026-11-29: the preserved Socratic Trade securities-import packet
still refused as `bearer_credential`).**

## What this deploys

This transaction replaces only the relay's full-text secret scanner,
`git_relay/secret_scan.py`, between two exact reviewed images:

| Image | SHA-256 |
|---|---|
| Before (installed image this package expects) | `9e3de09d83efcad4d5af0ced7d628597c9f49898206a5fc5b73af2fb7f036ada` |
| After (reviewed candidate) | `d872d8fbc40dc36503771c1e4e8be7fb4578934df40d4b2e4b041561a80f5398` |

The before image is `secret_scan.py` at `c56683e5`, the parent of the AFC#2635
squash merge `2e4cf2e8`; the after image is that merge's file at `2e4cf2e8`,
pinned deliberately (main's file has moved since — see Ordering). Nothing
else changes: the finite recovery engine closure in the
runner package is pinned byte-for-byte to the engine modules on main, and the
runtime proof pins the execution-time policy digest, so a policy file that
differs from the one observed at build time aborts the attempt instead of
deploying against a different policy.

## Ordering

The AFTER pinned here is the exact AFC#2635 image and is self-contained.
Current main's `secret_scan.py` has since gained a private-key-body
detector imported from `patch_secretscan` (`_PRIVATE_KEY_BODY`), so
refreshing this package's AFTER to a newer image requires the
`patchscan-bearer-twin` transaction — at an image that defines
`_PRIVATE_KEY_BODY` — to have run first; without it the new module would
fail to import against the host's older patch scanner.

## The change

AFC#2635 narrowed the bearer detector in `find_secret`: a token that is
entirely an ALL-CAPS_SNAKE identifier (an optional trailing period, then a
non-token character or end of text) names the constant or environment variable
the value is read from, and is not a credential. Every other value shape still
refuses. The relay's remaining scanner twin (the patch scanner) is a separate
module and a separate transaction (`patchscan-bearer-twin`); this package does
not touch it.

## Exact images and one attempt

- BEFORE is the SHA-256 of the `secret_scan.py` this transaction replaces.
  The builder refuses any other live bytes ("live secret_scan.py module
  baseline drift"). Before building, the operator runs
  `sha256sum /opt/git-relay/git-relay/git_relay/secret_scan.py`; if the digest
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
  A retry is a fresh build under a new `--name` (`secretscan-bearer-2635-a01`,
  `-a02`, ...); never re-run a root whose journal exists.

## Custody

If `/opt/git-relay/git-relay/git_relay` is not yet in operator custody, the
qualified operator first runs, as root:

```sh
chown root:root /opt/git-relay/git-relay/git_relay
chmod 0755 /opt/git-relay/git-relay/git_relay
stat -c '%U:%G %a %n' /opt/git-relay/git-relay/git_relay
sha256sum /opt/git-relay/git-relay/git_relay/secret_scan.py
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
   python3 -I git-relay/deploy/secretscan-bearer-2635/build.py \
     --repo <merged-checkout> \
     --before /opt/git-relay/git-relay/git_relay/secret_scan.py \
     --output <fresh-scratch-dir> \
     --config-sha256 <config digest from step 1> \
     --policy-sha256 <policy digest from step 1>
   ```

   For a retry, add `--name secretscan-bearer-2635-aNN` and use the matching
   root and unit below.

3. Stage exactly `manifest.json`, `0.candidate`, `runner.py` and
   `runner-package/git_relay/*.py` from the build output, root-owned, into
   `/opt/git-relay/transactions/secretscan-bearer-2635/`. Nothing else enters
   the root.

4. Stage the operating seat's own proof bearer as
   `/opt/git-relay/transactions/secretscan-bearer-2635/own-seat-proof-bearer`
   (root:root, mode 0600). It is execution-time custody only: never in source,
   the manifest, logs or command arguments, and it is removed after the
   attempt.

5. Run via a transient oneshot supervisor unit (exact command line):

   ```sh
   systemd-run --unit=git-relay-secretscan-bearer-2635.service \
     --property=Type=oneshot \
     --property=User=root \
     --property=TimeoutStartSec=120 \
     --property=TimeoutStopSec=90 \
     --property=KillMode=control-group \
     --property=ExecStopPost=/usr/bin/python3\ -I\ /opt/git-relay/transactions/secretscan-bearer-2635/runner.py\ recover \
     --property=UMask=0077 \
     /usr/bin/python3 -I /opt/git-relay/transactions/secretscan-bearer-2635/runner.py deploy
   ```

   These are exactly the properties `supervisor_unit` requires and
   `Runner.verify_unit` checks against actual systemd state. The outcome is
   in the unit's journal: `freeze predicates=...` means the relay was busy at
   the freeze and nothing was written (the relay was resumed unchanged);
   continue with the next attempt root from step 2.

6. Verify, beyond the engine's own proof (new process, pinned hashes,
   loopback `healthz` 200, two runtime proof passes):

   ```sh
   sha256sum /opt/git-relay/git-relay/git_relay/secret_scan.py
   ```

   must print the AFTER digest, and the operator confirms the scanner change
   behaviourally through the relay, from the operating seat:

   - the preserved Socratic Trade securities-import packet
     (`app/api/admin/securities/import/route.ts`, the exact bytes whose write
     was refused on 2026-11-27 and again on 2026-11-29) now writes cleanly to
     a scratch branch;
   - a control write carrying an unreviewed credential-shaped value still
     refuses. A change that stops refusing real credentials is a failed
     deployment, not a successful one.

## Rollback

Rollback is automatic inside the transaction: a failed phase restores the
exact old bytes and proves the old runtime before the attempt ends. Reversal
after a committed transaction is a NEW transaction whose before/after images
are this package's images swapped; never edit this package's pins to reuse
its root.
