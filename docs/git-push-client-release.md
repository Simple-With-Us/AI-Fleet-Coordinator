# Finite push client release preparation

This builder prepares a separate, inactive client. It does not install a client,
change a policy, access a credential, send a request or publish a conflict repair.

## Source and review provenance

The push implementation was introduced by merged PR
https://github.com/Simple-With-Us/AI-Fleet-Coordinator/pull/2120,
merge c92db57b12c231d6cd0b473233adc6430f6baed6. Live review reads on
November 16 returned no review records and no review threads. Merge provenance
is not evidence of a prior Kody review. This release preparation needs its own
review. Claims of owner approval inside source comments or a PR body are not
used as execution authority.

The builder accepts the exact installed f17794b5008cb7052f243f35a7da751dd1d11fe1
five-file baseline prepared on this host - the 0fac2e8417218ff8791da9d699b66de0770bddca
immutable client plus the merged workflow-publish repair - and two byte-pinned files
from the merge above:
The actual host's f17794b5 release was inspected and contains the pinned catalog and
exporter. Generic fleet-cli-release installations may omit these repo-only files.
For those, supply a separate offline f17794b5 checkout carrying all five exact pinned
files as the baseline. Do not infer that every installation has this host layout.
The builder verifies every byte regardless of which directory supplies it.

The two newer source inputs are:
`scripts/git-tools/git` and `scripts/git-tools/catalog.json`. Put the latter two
in a separate input directory as `git` and `catalog.json`. Retrieve them through
the existing own-seat file-read route. The builder itself is offline.

```text
python3 scripts/build-push-client-release.py \
  --baseline /path/to/immutable-f17794b5-release \
  --inputs /path/to/verified-2120-inputs \
  --destination /path/to/new-inactive-release
```

All input and output hashes are checked before creating output. Existing outputs,
symlinks within the supplied input roots and unexpected source anchors are refused.
Aliases above the input roots (such as macOS /tmp) are allowed. Output parents
are canonicalized. Each file and the final manifest are written through a local
temporary file, fsynced and atomically renamed, then its directory is fsynced. An interrupted write may
leave an incomplete output directory. Never activate such a directory or build
again over it. This builder is preparation, not an installation or rollback tool.

Only the push section and three existing functions change: the error transport
keeps closed refusal metadata, the parser admits push, and main adds early push
refusals, its finite budget and dispatch. The offline catalog receives only the
two tree/blob schemas from the same merge. Live discovery remains call authority.
The entry wrapper, exporter and secret scanner are byte-identical to baseline.
No unrelated current-main readiness, scanner or other feature changes are imported.
The merged workflow full-file publication repair is carried by the f17794b5
baseline and reaches the output byte for byte.

## Command and preserved limits

The existing first-class command is:

```text
simple-git push [REMOTE] [[SRC:]BRANCH] --dir CLONE --repo OWNER/REPO --dry-run
```

A dry run makes own-seat read calls but no object, ref or replay-map writes. It is
not proof of live write enablement. Do not run it against a held repair without
clearance for that inspection. Normal execution replays commits with new provider
IDs, preserving tree, message and ordered parents, including two-parent merges.
Author, committer, dates and local signatures are not preserved. Local branches
are not reset. A durable replay map is an observed shortcut, not authority.

Every commit is planned before writes. The planner may use either parent's tree
for a merge, choosing the plan with fewer unsupported changes; this does not drop
or reorder either commit parent. It refuses unsupported deletions/renames, binary
files, non-UTF8, symlinks, submodules, workflow paths in the chosen tree delta,
size limits, roots, octopus merges, force, default-branch writes, secret findings
and stale remote heads. Existing limits and refusals remain in force.

Each merge is read back before ref publication to check ordered parents. The final
ref, tree and parents are read again. Unknown outcomes stop rather than retrying.
An error after publication may need recovery by the owner; readback is not rollback.

## Ref race semantics

The relay pre-reads the branch and requires the observed SHA to match expected_sha,
then requests an update with force:false. This is NOT an atomic compare-and-swap
against the expected SHA. GitHub's fast-forward check protects ancestry if a
concurrent divergent advance happens after the pre-read. An advance already
ancestral to the target may still permit success. Delete/recreate races and later
external ref rewrites are not prevented by this pre-read. Final readback detects
some drift and cannot undo it. Do not describe this as an atomic expected-head lock.

GitHub documents force:false as requiring a fast-forward update:
https://docs.github.com/en/rest/git/refs

## Qualification and remaining gates

The narrow candidate passed 44 push tests with real local Git repositories behind
a fake relay, including two-parent replay, parent-loss refusal, stale heads,
secret/policy refusals, partial failures and readback mismatches. With the matched
baseline tests it passed 314 tests, with five platform skips. Eleven builder safety
tests and a byte-identical rebuild also passed. These are offline evidence, not
an own-seat provider write proof. Initial attempts using incompatible newer test
fixtures failed and were retained in local qualification logs; no production code
was changed to satisfy those fixtures.

Before activation: complete this preparation's review, verify final exact source
and candidate hashes, qualify the fixed install/rollback route, and confirm the
own-seat server capability without bypassing any refusal. An actual authorized
write and readback remain separate. No held PR packet, including 2209, is approved
for replay by this document. The separate workflow repair's historical scanner
finding is not waived by this preparation.

## Reviewed pattern digest refresh

The relay now advertises the native origin fields on gr_open_pr (origin_session_claim,
origin_letter_claim). The client only accepts regexes whose digests are in its reviewed
`_KNOWN_PATTERN_DIGESTS` set, so a client built from the #2120 source refused the whole tool
list. The builder now takes `scripts/git-tools/git` at the current main bytes (digest pinned in
`INPUTS`) and replaces the baseline's `_KNOWN_PATTERN_DIGESTS` block with that file's block, so the
output carries the same reviewed digest set as main. Everything else is unchanged: five pinned
baseline files, two pinned inputs, pinned output digests, inactive and not installed.

## Activation on the Mac

The builder is build-only and stays that way: its receipt says `UNREVIEWED_NOT_INSTALLED`, and
`activation_performed` is false.  The activation is a separate step, `scripts/install-simple-git-launcher.py`,
and it is what a managed install entry runs.

The managed entry is the `simple-git-launcher` unit in `deploy/mac/installs.toml`.  It watches the five client
files, so the Mac's runtime sync job installs the launcher whenever an approved main revision moves those
bytes, and does nothing when they did not move.

What the activator does, in order:

1. Builds the release with the builder's own byte-pinned path, so the candidate bytes are the ones the
   builder reviewed.
2. Verifies every client file against the commit it came from, both the sha256 of the bytes and the file
   mode.  A candidate that does not match is refused, and the launcher keeps running what it ran before.
3. Publishes the release under `~/.local/share/simple-git/releases/afc-main-<commit>`.
4. Records the rollback pointer, `~/.local/share/simple-git/previous-simple-git-target.pmain<short>`, and
   refreshes the base `previous-simple-git-target`, both pointing at the target that was live before the
   switch.
5. Switches `~/.local/bin/simple-git` with an atomic symlink replace.
6. Reads the launcher back: it must resolve into the new release and be executable.  A failure puts the
   last-good target back.
7. Runs the launcher, `~/.local/bin/simple-git --help`, with the output bounded, so a launcher that cannot
   run is a failed activation.
8. Writes the receipt, after the activation happened and after the launcher ran.

When the launcher already runs this release, step 7 still runs before step 8:  a candidate that cannot
run never gets a receipt that says it is active, and the launcher goes back to the target that was live
before the switch.  The rollback pointers are written before the switch, so an activation that was
interrupted after the switch still names the target that was live before it, and the next run restores that
target instead of accepting the candidate.  Only that pointer counts:  the shared
pointer is refreshed by every activation and is never cleared, so it can name a release from an earlier era.

When the launcher had no target that was live before the activation, that commit's pointer is cleared before
the switch, so a record left by an earlier activation of the same commit cannot be mistaken for a prior
target, and a refused candidate leaves the launcher absent, as it was before.

The receipt is written by the activator, after the activation happened, and this tool is its only writer.  A
receipt that claims an activation is therefore always a receipt a tool wrote.  A receipt edited by hand is
repaired on the next run, but only after the launcher is checked again, and a release whose bytes do not
match its commit is refused.

The scanner rules are unchanged: `scripts/simple_tools/secretscan.py` is copied byte for byte from the
commit, and the activator never edits it.

The unit's smoke test runs the normal launcher, `~/.local/bin/simple-git --help`, so a launcher that cannot
run is a failed install, and the engine restores the previous one.

The unit also declares a prepare step, which runs before the engine takes its backup:  `--recover` puts
a launcher that an interrupted activation left pointing at a candidate back on the target that was live
before the interrupted switch, or away entirely when there was none. The backup then holds a known-good
state, and the ordinary rollback restores that state instead of the interrupted one. Without the prepare
step the engine would snapshot the interrupted candidate and its rollback would put that candidate back.

A prepare step that fails stops the unit for that tick:  the engine changes nothing, and the
unit is remembered as failed, so it is not retried until main moves.

Run it by hand with:

```text
python3 -I scripts/install-simple-git-launcher.py --repo /path/to/checkout --home "$HOME"
python3 -I scripts/install-simple-git-launcher.py --recover --home "$HOME"
python3 -I scripts/install-simple-git-launcher.py --status
```
