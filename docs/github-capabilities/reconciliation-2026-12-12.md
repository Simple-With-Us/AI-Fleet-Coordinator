# December 12, 2026 REST Capability Checkpoint

Based on coordinator commit `abcf5363ae107fea62546985018e1b3feb092a16`. This is source evidence, not operating authority or regression qualification of a write.

- GitHub.com's [official OpenAPI source](https://github.com/github/rest-api-description/) has 1,295 operations in the captured snapshot, 41 more operation IDs than the prior committed audit and none removed. The OpenAPI App flag does not distinguish an installation token from a user-authorized credential in every case.
- `rest-crosswalk-2026-12-12.csv` records source anchors for 206 candidate operations. All 106 prior candidates are retained; 100 are new candidates. The named-route screening is not exhaustive proof that indirect capabilities are absent. No candidate is marked supported from a path alone.
- `semantic-notes-2026-12-12.csv` records one source-screen classification per REST operation, including the repository Actions settings batch and partial enforcement-only ruleset updates. `graphql-references-2026-12-12.csv` is a source index. AFC-584 still requires a separate GraphQL audit to classify the finite supported queries and mutations and document their argument, output and pagination bounds. This checkpoint does not close that requirement or AFC-584.
- The [provider ruleset update](https://docs.github.com/en/rest/repos/rules) does not support a documented conditional full-rules replacement. Required-check editing remains offline preview only. No live permissions, tools, rulesets or enforcement changed during reconciliation.

Use the existing inventory and this dated supplement together. Expand semantic records by operation ID with a source anchor, actual input/output bounds, required credential type, provider and policy constraints, and whether any safe live verification exists. GitHub variants, Git transport, product UI and registry transport are outside the REST denominator and need separate treatment.

The review copy omits installation data. This source audit does not establish live installation parity. The screening class `no-named-adapter-found` is not provider unavailability and does not rule out an indirect or alternate capability.

See [non-REST surfaces and exact REST spot checks](non-rest-surfaces-2026-12-12.md) for provider permission examples and boundaries outside the REST count.
