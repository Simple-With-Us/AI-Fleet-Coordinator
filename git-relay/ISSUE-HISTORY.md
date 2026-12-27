# Bounded issue history metadata

Two default-off own-App issues:read commands list issue events and timeline events.
Fixed issue number in authorized repo;1-50 results,1-1000 pages.  Compact event
kind, optional positive ID, optional time, optional40hex commit only.  No bodies,
labels, arbitrary URLs or nested source objects returned;  the actor is projected
to login, numeric ID and account type only, or null when GitHub gives no actor.  Missing fields
are null, not invented empty-history evidence.  has_more is conservative based on
original page length.  This is not complete historical activity, a full timeline,
or an independent verification of any actor or status.  PRs through issue endpoints
may return PR event metadata; these are reads, not mutation destinations.
No configured grants, connections, writes or deployment.  Existing broker receipt
secret scan remains.  Raw detailed comment/review/label-history content still absent.

Source: https://raw.githubusercontent.com/github/rest-api-description/main/descriptions/api.github.com/api.github.com.json

Issue events require a positive integer ID.  Timeline variants can omit a numeric ID (for example cross-referenced events); those return null rather than an invented identifier.  Supplied invalid IDs refuse for either endpoint.  Current GitHub OpenAPI schemas distinguish these variants: https://raw.githubusercontent.com/github/rest-api-description/main/descriptions/api.github.com/api.github.com.json .
