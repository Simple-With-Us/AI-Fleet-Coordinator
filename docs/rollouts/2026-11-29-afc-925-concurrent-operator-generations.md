# AFC-925 Concurrent Operator Generations

Pull request: [#2693](https://github.com/Simple-With-Us/AI-Fleet-Coordinator/pull/2693).

## Summary

The Operator registry now lets two live chats share one doubled main-chat pair, and the wake router addresses a chat by the pair and the generation the sender named.

The wake router reads the address type from the wake itself and keeps it through the pick, the delivery re-check and the retry.  A bare pair resolves only when exactly one live chat holds it.  A pair that names two live chats is ambiguous, which proves no release and names no chat, so the wake keeps its bounded attempts and waits under its own code (`AMBIGUOUS_LETTER`), a code that is neither a release nor malformed data.  An address that names a generation resolves that generation alone.  It never falls through to another chat, not when the chat it names is elsewhere and not when it is the sender's own, and it waits for the generation it named.

When every doubled pair is live the registry issues the next generation of the least-issued pair (historical issue count first, then alphabetically) instead of refusing a letter.  A free pair always wins before any concurrent generation is issued, child allocation is unchanged, and no live chat is closed or recycled to make room.

Titles carry the generation: generation one keeps `AA: Title` and a later generation reads `AA.4: Title`.  One prefix builder serves the placeholder, the retry, the rename, the reopen and the retirement, so a qualified title is never nested and never left half-stripped.

A non-compact start now runs the existing bounded, fail-open gone report before the chat registers or asks for a letter, bypassing only the one-hour time throttle.  A compact start skips it.

## Why

AFC-925 asked what the fleet should do once all 26 doubled Operator pairs are live, and the owner approved concurrent generations of a pair with the generation shown in the chat title.

The wake router had a real defect behind the reported symptom.  The delivery-time re-check resolved the address by the generation of the chat it had picked, not by the address type the wake carried, so a bare pair that became ambiguous while the wake was queued could still be delivered, and an explicit `PAIR.GEN` address could fall through to a chat that never held that generation.  The title and note paths carried the matching defect: `platform_letter.adopted_note()` referenced an undefined `note`, and the title prefix was rebuilt from the placeholder title, which changed what a rename, a retry or a retirement stripped.

The saturation behavior in the candidate tree was also still the old refusal behavior, so the obsolete tests and the implementation disagreed.  The tests now assert coexistence, and the real refusal and backoff coverage stays.

## Files

- `scripts/simple_tools/wake_router.py` — the address is read as a pair plus a generation and kept through pick, delivery and retry.  New `AMBIGUOUS_LETTER`, `Router._address()`, `header_addresses()`, `sole_plain_addresses()` and `PLAIN_PAIR` (so `Claude AA.4,` is not read as the bare pair).  `pick()` returns a bounded retry for an explicit generation that was not chosen, so it never falls through.
- `scripts/simple_tools/operator_registry.py` — the atomic, idempotent schema migration in `_migrate_schema()`, the saturation fallback in `_allocate()`, and `resolve_active_label()`, a live-only resolver that reports ambiguity for a pair with two live chats.
- `scripts/simple_tools/operator_registry_schema.py` — schema version 5 to 6. The unique active-pair index is replaced by a non-unique live index over `(platform, letter, generation)`; the primary key stays the generation authority.
- `scripts/simple_tools/listener_registry.py` — the registry API `resolve` uses the live-only resolver and reports `{"found": false, "ambiguous": true}` for a pair with two live chats.
- `scripts/simple_tools/platform_letter.py` — `label_prefix()` and `compose_note()` as the one prefix path, generation-aware titles, the `adopted_note()` fix, the prefix comparison in `_renamed()` and `advice()`, the retirement prefix, and the gone report moved ahead of the registration on a non-compact start.
- `scripts/simple_tools/cursor_cloud_letters.py` — `wanted_title()` carries the generation, and the sweep compares a chat's title against the qualified prefix.
- `scripts/simple_tools/tests/test_wake_router.py`, `test_wake_session_letters.py`, `test_platform_letter.py`, `test_platform_letter_claude.py`, `test_cursor_cloud_letters.py` — the reconciliation from saturation-refusal assertions to coexistence assertions, plus the new no-delivery, no-fallthrough and retry control cases.
- `scripts/simple_tools/tests/test_operator_registry_migration.py` — new coverage for the version 5 to 6 migration.
- `docs/superpowers/specs/2026-11-26-operator-concurrent-generations-design.md` — the approved status and the ordering of the gone report.
- `docs/superpowers/plans/2026-11-26-operator-concurrent-generations.md` — the implementation plan, with a status note.

## Verification

The three named wake-router cases pass on the candidate tree and fail on the clean base `982b878cb` under the same runner:

```sh
cd scripts && TMPDIR=/tmp/afc925-tt1 python3 -m unittest \
  simple_tools.tests.test_wake_router.Generations.test_a_lettered_wake_on_a_new_generation_is_final \
  simple_tools.tests.test_wake_router.Generations.test_a_letterless_wake_is_not_picked_again_on_a_row_with_no_seat \
  simple_tools.tests.test_wake_router.Generations.test_two_registry_reads_that_disagree_cannot_spin
```

The focused suites pass together: 1665 tests, OK (2 skipped) across `test_wake_router`, `test_wake_session_letters`, `test_platform_letter`, `test_platform_letter_claude`, `test_platform_letter_minimax`, `test_cursor_cloud_letters`, `test_operator_registry_migration`, `test_listener_registry`, `test_registry_api`, `test_registry_bootstrap`, `test_letter_reconcile` and `test_letter_retire`.

The four CI shards of `scripts/simple_tools/tests` were run on the candidate tree and on a clean base worktree at `982b878cb`, with a private temp directory for each:

| Shard | Candidate | Base `982b878cb` |
| --- | --- | --- |
| `test_[a-l]*` | Ran 2354, 5 failures, 46 errors | Ran 2354, 30 failures, 47 errors |
| `test_[m-o]*` | Ran 1385, 22 failures, 130 errors | Ran 1383, 22 failures, 132 errors |
| `test_[p-r]*` | Ran 2213, 3 failures, 3 skipped | Ran 2202, 3 failures, 3 skipped |
| `test_[s-z]*` | Ran 1878, 19 failures, 1 error | Ran 1864, 19 failures, 1 error |

Every failing test identifier on the candidate is also failing on the base: 0 new failures in each shard, compared shard by shard on the module-qualified test identifiers (34, 138, 3 and 16 distinct failures).  Every residual failure is environmental: a missing bearer, operator settings that need GitHub, the self-test, systemd, a process check, and the docker-dependent eavesdropper settings.

The operator registry suite, `scripts/test_operator_registry.py`, sits outside the shard directories and runs as its own CI step, so a shard run does not cover it.  The CI caught six assertions there that still expected the old refusal; they now assert the coexistence contract (a saturated pair space issues the next generation of the least-issued pair, the live holders are untouched, and a subthread in a full parent row is still a refusal that names the pair space and the row's capacity), and the suite passes 186 tests.

`git diff --check` is clean.

No live registry was read or written, and no other chat's repository was touched.

## Follow-Up

The registry migration runs the next time the Operator listener opens a registry, and it is idempotent, so a rerun after an interrupted migration is safe.

The runtime install stays with the operator: this change is code and tests only, and no registry, service or arming was changed on any host.
