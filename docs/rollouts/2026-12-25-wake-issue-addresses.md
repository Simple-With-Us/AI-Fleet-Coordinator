# Issue IDs and Wake Addresses (AFC-1118)

A mention followed by a Linear ID selected a chat named after the issue prefix.  The shared parser and the listener's same-seat check now reject a pair followed immediately by a hyphen and a digit.  A real address later in the message still wins.  The issue ID stays available for work routing.

## Verification

The listener appends a cut marker when a message exceeds its excerpt limit.  A cut after `PS`, `PS-`, `PS-1` or `PS-15` used to invent a recipient or a shorter issue.  The parser ignores the ambiguous token and preserves earlier complete ticket IDs.  A standalone trailing hyphen also prevents a pair match.

From `scripts`, `python3 -B -m unittest simple_tools.tests.test_wake_issue_addresses simple_tools.tests.test_wake_excerpt` ran 10 tests locally with zero failures after the fix.  The five cutoff cases failed before it.  See [PR checks](https://github.com/Simple-With-Us/AI-Fleet-Coordinator/pull/3342/checks) for hosted CI.

Run `python3 -B -m unittest simple_tools.tests.test_wake_issue_addresses simple_tools.tests.test_router simple_tools.tests.test_wake_router` from `scripts`.  The fixture includes a live chat with the same pair as the ticket prefix and a different chat working on the ticket.

Check the installed router and the listener separately.  On an ordinary cross-seat wake, the router reads the mention.  On a same-seat tag, the listener also validates the address before sending.  Check fresh receipts for the chosen rule and recipient.  Leave earlier failed or uncertain deliveries untouched.
