# provenance-patch-scan-allow-1130 deploy transaction

**Preparation only. Merging this package activates nothing; every step below is
a separate owner-executed gate.  It is the deployment half of the OPS-1130 fix:
`wf_file_patch` runs its own strict scan in `git_relay/provenance_patch.py`
(`apply_patch`), which refused a base or result that holds a dedicated
credential shape even when the match carried an inline
`scan:allow(reason)` on its line or the line above, while the whole-file scanner
(`find_secret`, `scan_file`) and `wf_file_put` already honor that override.
So a file whose fixtures carry the override could be written whole but never
patched.  The code change makes the patch scan honor the same override and
nothing else; this transaction then replaces the host's `provenance_patch.py`.
Until it runs, `gr_wf_file_patch` still refuses such files.**

## What this deploys

This transaction replaces only `git_relay/provenance_patch.py`, between two
exact reviewed images:

| Image | SHA-256 |
|---|---|
| Before (installed image this package expects) | `56e0e2c8b3e3da541e2d6a27a5a5a3381f3d9d7fe6ee059ff0fbb43fc4c250e7` |
| After (reviewed candidate) | `2f855bc00cd42c50dec805450a7f70cbd9ec2e91a42c9437b9dbe797fe721a67` |

The before image is the file on main before the fix (unchanged since
November 12, 2026); the after image is the file this change merges.  If the
live digest is not BEFORE, STOP and report it: a new pin is needed.

## The change

Inside `apply_patch`, a match of a dedicated pattern, a Zulip-shaped key or a
generic assignment is waived when `patch_secretscan._allowed` says its line or the
line above carries `scan:allow(3 to 120 characters)`, exactly as `_scan_inner`
decides.  Every use is logged and notified once per patch (kind and line, never a
value).  A loaded credential, an unmarked match, a marker two lines up, a marker
with a too-short reason, and a second unmarked match in the same file all still
refuse.  Nothing else about the gate changes: the byte-exact provenance rules for
unchanged assignment lines, the edit-text scan, the 4096 match budget and the
size limits are untouched.

## Ordering

Independent of the other relay transactions.  It needs the installed
`patch_secretscan.py` to define `_allowed`, `_local` and `_notify`, which the live
relay already requires since the outbound-text override (AFC#2745) landed.

## Exact images and one attempt

- BEFORE is the SHA-256 of the `provenance_patch.py` this transaction replaces.
  The builder refuses any other live bytes ("live provenance_patch.py module
  baseline drift"). Before building, the operator runs
  `sha256sum /opt/git-relay/git-relay/git_relay/provenance_patch.py`; if the digest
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
  A retry is a fresh build under a new `--name` (`provenance-patch-scan-allow-1130-a01`,
  `-a02`, ...); never re-run a root whose journal exists.

## Custody

If `/opt/git-relay/git-relay/git_relay` is not yet in operator custody, the
qualified operator first runs, as root:

```sh
chown root:root /opt/git-relay/git-relay/git_relay
chmod 0755 /opt/git-relay/git-relay/git_relay
stat -c '%U:%G %a %n' /opt/git-relay/git-relay/git_relay
sha256sum /opt/git-relay/git-relay/git_relay/provenance_patch.py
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
   python3 -I git-relay/deploy/provenance-patch-scan-allow-1130/build.py \
     --repo <merged-checkout> \
     --before /opt/git-relay/git-relay/git_relay/provenance_patch.py \
     --output <fresh-scratch-dir> \
     --config-sha256 <config digest from step 1> \
     --policy-sha256 <policy digest from step 1>
   ```

   For a retry, add `--name provenance-patch-scan-allow-1130-aNN` and use the matching
   root and unit below.

3. Stage exactly `manifest.json`, `0.candidate`, `runner.py` and
   `runner-package/git_relay/*.py` from the build output, root-owned, into
   `/opt/git-relay/transactions/provenance-patch-scan-allow-1130/`. Nothing else enters
   the root.

4. Stage the operating seat's own proof bearer as
   `/opt/git-relay/transactions/provenance-patch-scan-allow-1130/own-seat-proof-bearer`
   (root:root, mode 0600). It is execution-time custody only: never in source,
   the manifest, logs or command arguments, and it is removed after the
   attempt.

5. Run via a transient oneshot supervisor unit (exact command line):

   ```sh
   systemd-run --unit=git-relay-provenance-patch-scan-allow-1130.service \
     --property=Type=oneshot \
     --property=User=root \
     --property=TimeoutStartSec=120 \
     --property=TimeoutStopSec=90 \
     --property=KillMode=control-group \
     --property=ExecStopPost=/usr/bin/python3\ -I\ /opt/git-relay/transactions/provenance-patch-scan-allow-1130/runner.py\ recover \
     --property=UMask=0077 \
     /usr/bin/python3 -I /opt/git-relay/transactions/provenance-patch-scan-allow-1130/runner.py deploy
   ```

   These are exactly the properties `supervisor_unit` requires and
   `Runner.verify_unit` checks against actual systemd state. The outcome is
   in the unit's journal: `freeze predicates=...` means the relay was busy at
   the freeze and nothing was written (the relay was resumed unchanged);
   continue with the next attempt root from step 2.

6. Verify, beyond the engine's own proof (new process, pinned hashes,
   loopback `healthz` 200, two runtime proof passes):

   ```sh
   sha256sum /opt/git-relay/git-relay/git_relay/provenance_patch.py
   ```

   must print the AFTER digest, and the operator confirms the scanner change
   behaviourally through the relay, from the operating seat:

   - a `file_patch` on a scratch branch touching a file whose credential-shaped
     fixtures each carry `scan:allow(reason)` (BotFleet `server/redact.test.ts`
     after OPS-1130) now lands;
   - a control patch adding an unmarked literal credential-shaped value still
     refuses.  A change that stops refusing unmarked credentials is a failed
     deployment, not a successful one.

## Rollback

Rollback is automatic inside the transaction: a failed phase restores the
exact old bytes and proves the old runtime before the attempt ends. Reversal
after a committed transaction is a NEW transaction whose before/after images
are this package's images swapped; never edit this package's pins to reuse
its root.
