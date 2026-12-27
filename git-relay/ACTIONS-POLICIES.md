# Actions Policies (Event Policies)

The repository Actions policies family: `wf_actions_policies`, `wf_actions_policy_get`,
`wf_actions_policy_create` and `wf_actions_policy_delete`, implemented in
`git_relay/actions_policies_verbs.py` against GitHub's repository Actions policies routes
(`GET/POST /repos/{owner}/{repo}/actions/policies`,
`GET/DELETE /repos/{owner}/{repo}/actions/policies/{policy_id}`).

These are the controls the December 13, 2026 public `pull_request_target` audit found
missing: four workflows fleet-wide have been blocked since December 2, 2026 because no
Actions event policy exists for them, and the relay had no verb to list, create or read
back such a policy. Declaring the verbs grants no authority by itself; the seat policy
decides which seats may call them.

## Authority

GitHub documents **Administration (write)** for every endpoint in this family, reads
included, so all four verbs mint `{administration: "write"}`. A seat whose App token
cannot mint that grant gets a refusal, not a weaker read. Create and delete are
audit-reapply actions in the server, on the ruleset-create precedent: after an
interrupted write the seat re-applies against the server's own record.

## Verbs

| Verb | Kind | Answer |
| --- | --- | --- |
| `wf_actions_policies` | read | `{total_count, policies}` — the repository's own policies plus inherited organization and enterprise ones unless `has_parents` is false. An empty list is a definite answer: no policies apply. |
| `wf_actions_policy_get` | read | `{policy}` in full, or `{policy: null}` when the id does not exist. |
| `wf_actions_policy_create` | write | `{policy}` — the created policy, verified against a fresh read before the answer returns. |
| `wf_actions_policy_delete` | write | `{policy, deleted}` — the removed policy, or `{policy: null, deleted: false}` when it was already absent. |

## The create fence

A create names exactly one workflow file. The relay refuses anything that is not a
full path of the form `.github/workflows/<name>.yml` or `.yaml` — no glob, no `~ALL`,
no bare directory, no traversal — before any GitHub call. The policy body it sends is
built from that one argument: a `workflow_path` condition whose include list is
exactly that file and whose exclude list is empty, and exactly one
`restrict_action_events` rule whose `allowed_events` are the caller's named events
(validated against GitHub's documented event enum, duplicates dropped). There is no
argument that can widen a policy to a second file or to every workflow.

## Verification

Every answer is a verified projection: fields GitHub documents are carried, anything
undocumented is dropped, and any type deviation in the upstream answer fails closed
with a 502 instead of passing a shape the caller cannot trust. A create's read-back
must match the sent name, enforcement, workflow scope and event set exactly, and a
delete is fenced on the policy's name and enforcement read in the same run, then
verified by a read that must answer 404. A verification read that times out or fails
at the transport answers 502 (outcome unknown), never a false success.

## Applying a policy needs its own approval

Creating a policy is applying it. These verbs make application possible through the
relay; they do not authorize it. Each policy for a blocked workflow is prepared
separately — scoped to one workflow file, listing every event that file uses — and
applied only on the owner's approval for that specific policy.
