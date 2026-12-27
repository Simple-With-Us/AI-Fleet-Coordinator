# Review thread state GitHub commands

Default-off wf_review_thread_resolve/unresolve use own App pull_requests:write plus contents:write,
existing repo/action allowlists and ceilings.  The command refuses if either
permission is absent; no configured seat or App grant changes.  GitHub requirement
source: https://github.com/github/gh-aw/issues/35726 .  A supplied node ID must occur in
that repository PR's review threads before any fixed mutation is allowed:  the membership read pages the threads (100 per page, at most 50 pages) until the ID is found.  A node ID outside that bounded membership refuses.  No raw GraphQL, arbitrary node lookup or cross-repo identity inference.

Mutation receipts must identify the same thread and requested boolean state.  GraphQL partial/unknown mutations stay UNKNOWN, no replay.  Known successes may be
reapplied as desired state setters; pending/UNKNOWN holds never re-arm.  Capability
never authorizes hiding an unresolved finding or bypassing review gates.  No live
thread was resolved/unresolved to test this source.

## Existing Actions deletion boundary

The root review also flagged existing run and artifact deletion from an ID. These are repository-scoped REST paths, not global node mutation selectors. The inherited exact `repo` plus `run_id` / `artifact_id` contract is unchanged: it provides no expected-state fence, upstream conditional delete, or head-SHA CAS. Descriptions disclose permanent removal and require explicit action/repository and owner execution authority. A thread-state capability does not authorize a deletion. The merge preserves the already-qualified Actions contract rather than pretending a non-atomic pre-read would make deletion conditional. No live deletion was used for qualification.
