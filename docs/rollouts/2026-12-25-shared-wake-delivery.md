# Shared Wake Delivery (AFC-1116)

Three follow-ups inherited a topic binding to a live chat on a host the platform could not reach.  Each ended with `unknown-host` before the chat ran.  The shared picker now uses the route check already used by held-wake takes.  A live registry entry alone cannot claim work on an unsupported host.

## Verification

From `scripts`, `python3 -B -m unittest simple_tools.tests.test_wake_held simple_tools.tests.test_zcode_startup_refusals` ran 108 tests locally with zero failures.  The restart test reproduced an unreachable fallback after a missing letter before the fix.  [PR checks](https://github.com/Simple-With-Us/AI-Fleet-Coordinator/pull/3341/checks) track CI separately.  Live verification requires fresh receipts after the controlled upgrade.

From `scripts`, run `python3 -B -m unittest discover -s simple_tools/tests -t . -p 'test_*wake*.py' -q`.  The regressions in `test_wake_held.py` exercise an existing binding, restart, exact addresses, manual assignment, cloud routes, issue and title matches, and a wake queued behind a busy chat.

## Controlled Upgrade

Use the shared router upgrade procedure once the release includes this change.  Check the active revision, seat health and queue census before and after the switch.  Compare fresh receipts with the held list and the journal.

- A topic without a reachable owner or a fresh deterministic match waits with `no-route-to-chat`.  A reachable match can claim it on a later pass.
- A queued follower with a chosen chat leaves the held list.  Sign-in holds remain visible.
- Registry outage logs distinguish the initial pick, the final check and the platform's delivery.  A temporary SSH outage follows its own retry schedule.

Keep historical receipts intact.  A queued or steered handoff alone does not establish that the agent read the message.  Never replay an uncertain delivery to validate the change.
