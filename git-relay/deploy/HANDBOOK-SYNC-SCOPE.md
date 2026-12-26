# Dedicated handbook publisher scope

This is a Relay code boundary, not a seat admission. No bearer, App installation, seat row, Infisical binding or host change is included. General agent seats and their permissions are unchanged.

| Boundary | Allowed |
| --- | --- |
| Caller | Verified shared identity `HANDBOOK-SYNC`, backed by its own App and Relay key `swu-handbook-sync`. No hosted assertions, token export, other App or static-token fallback. |
| Fleet-OPS | Fixed workflow read calls only. No status updates, dispatch, PR writes or ref writes. The existing Fleet-OPS owner-approval workflow is still responsible for the legacy status. |
| AI-Fleet-Coordinator staging | Create `handbook-sync/content` at current `main`; write one regular file at the root, `FLEET-PROTOCOL.md`, to the exact expected staging head. No delete or raw ref move. |
| AI-Fleet-Coordinator mirror | Build a tree from current `main` plus the verified staged file; create commits with current `main` and, on rotation, the current mirror head as parents. Create or move only `handbook-sync/mirror` after re-reading the commit, complete root trees and staged blob. Cleanup only on the named mirror ref and expected SHA. |
| Pull request | Only the same-repository `handbook-sync/mirror` to `main` pull request. Re-read the numbered PR before an edit, close, Kody request or squash merge; require the exact expected head for close and merge, and for the Kody request match the head named in the comment. Existing owner-authored PR creation and private Kody comment routing are unchanged. |

A valid App maximum is `contents:write`, `pull_requests:write`, `checks:read`, `issues:read`, `metadata:read` and `statuses:read`. The Relay never returns installation tokens to this caller. Source repository calls only mint the read permissions needed by their individual verbs. Relay provider proof for AFC writes uses the service App's read permissions, not the owner token. No direct write to the default branch, branch-protection change, review bypass or legacy two-file rename is authorized. If the old path is still present, resolve that migration separately before arming this seat.

The existing GitHub APIs do not provide atomic compare-and-set for a PR base retarget or a ref delete. Relay checks the exact targets before the write; existing provider head pins, fast-forward behavior, read-backs and branch protection still apply where supported. Keep these two refs convention-owned by the publisher. Do not claim that a static check prevents a concurrent privileged actor from changing a target between the provider read and write.

## Before production admission

1. Merge and qualify the Relay generation through the normal reviewed release path. Keep all service custody and seat files disarmed until the running generation is proved to contain this boundary. Do not load the seat on an older Relay, whose action list is informational.
2. Verify the App and service identity bindings and exact two repository installations. Use the dedicated service bearer and secret custody only; do not reuse an agent seat. The Mac's handbook job already verifies `HANDBOOK-SYNC` before requesting any Git operation.
3. Prove read-only access to Fleet-OPS and a permitted AFC read. Before arming the job, use the release's non-mutating capability and refusal proof to verify that token export, source writes and unrelated ref/path/PR targets remain denied. No probe should send an unauthorized write to GitHub.
4. Verify one normal handbook run: exact staged blob, mirror ref and PR, normal review and merge, generated file on AFC `main`, and audit receipts. If the current base or any provider object cannot be proved, stop and retry or reconcile without broadening the grant.
