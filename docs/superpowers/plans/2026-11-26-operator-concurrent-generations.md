# Concurrent Operator Generations Implementation Plan

> **Status (Nov 29, 2026):** implemented and landed from the lane `minimax-minimax-letter-lifecycle`
> on top of the approved design, as PR [#2693](https://github.com/Simple-With-Us/AI-Fleet-Coordinator/pull/2693).
> The record of what was actually done, with the exact test counts and the failures that are
> environmental, is the comment on Linear AFC-925, the Zulip topic "AFC-925 concurrent Operator
> generations", and the rollout `docs/rollouts/2026-11-29-afc-925-concurrent-operator-generations.md`.
> The steps below are the plan as it was written and are left unticked on purpose: the work took
> a different shape in places (the migration tests live in
> `scripts/simple_tools/tests/test_operator_registry_migration.py`, not in the registry-bootstrap
> module), and the plan is a snapshot of its authoring date.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task.  Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the shared Operator issue concurrent generations of doubled main-chat pairs after saturation, resolve generation-qualified labels safely, and report known archived/deleted sessions before a new chat allocates.

**Architecture:** Keep allocation in `SessionRegistry._allocate` and permit multiple active rows per pair while retaining the generation primary key.  Make pair-only lookup explicitly ambiguous, propagate that state through the registry API and wake router without selecting a candidate, and use pair+generation consistently in title parsing/formatting.  Reorder the shared non-compact start path so its existing bounded gone report runs before `on_start`; keep adapter evidence, throttles and fail-open semantics.

**Tech Stack:** Python 3.11+, SQLite, standard-library `unittest` suites, shared `scripts/simple_tools`.

## Global Constraints

- Work only in the AFC lane `minimax-minimax-letter-lifecycle`; do not edit another checkout.
- Main chats use only doubled pairs AA–ZZ, ordered by historical issue count then alphabetically; free pairs always win over live pairs.
- When all pairs are live, allocate the next generation of the least-issued pair; never close or relabel an existing live chat to make room.
- Generation 1 title stays `AA: Title`; later generations display `AA.4: Title`.
- Bare-pair active routing is allowed only when exactly one holder exists; ambiguity selects and wakes nobody.
- Child allocation remains unchanged; a child pair held by any active generation remains occupied.
- The existing MiniMax session-store adapter is the only archive/deletion evidence; no timer, watcher, or platform-specific allocator is added.
- Gone reporting is best-effort and must not fail chat start, as the approved design states.  A report that fails is classified inside the report itself: the error code, the share limit and the retry window are kept, the rows it named stay pending and are offered again on a later report, and nothing is closed.  Only an unexpected adapter or host fault reaches the hook boundary, which swallows it so a chat start is never blocked by a report.  Every non-compact start forces its report before registering itself, bypassing the one-hour time throttle while retaining batching, share limits, and refusal handling.
- Preserve historical cross-seat reference exact-generation semantics and the registry write transaction guarantees.

---

### Task 1: Add saturation and migration regression tests

**Files:**
- Modify: `scripts/simple_tools/tests/test_listener_registry.py` (registry write and allocator tests are located here).
- Modify: `scripts/simple_tools/tests/test_registry_bootstrap.py` (existing database initialization tests are located here).
- Inspect: `scripts/simple_tools/tests/test_listener_registry.py` for fixture helpers and existing allocation assertions.

**Interfaces:**
- Uses `SessionRegistry` and existing allocation/resolve helpers in `simple_tools.operator_registry`.
- Pins migration from schema version 5 to the new version and the `(platform, letter, generation)` active lookup behavior.

- [ ] **Step 1: Add failing saturation tests.**  Build a temporary registry, occupy all 26 doubled pairs, then assert the next allocation picks the historically least-issued pair at generation 2 while all original records remain active.  Add a control case with 25 live pairs proving the last free pair wins.  Add a repeat-allocation test proving counts/ties and generations remain deterministic.
- [ ] **Step 2: Run the narrow registry test module.**  Run `cd scripts && python3 -m unittest simple_tools.tests.test_listener_registry`; confirm failures are the expected exhaustion/unique-index behavior.
- [ ] **Step 3: Add failing migration tests.**  Create a prior-version database with the old unique `idx_alias_active`, existing assignment history, and version 5 stamp.  Initialize it through the real registry path; assert old rows are preserved, the unique index is gone, the non-unique active lookup index exists, two live generations may coexist, and duplicate `(platform, letter, generation)` remains rejected.  Inject index-replacement failure and assert version 6 is not stamped.
- [ ] **Step 4: Run migration tests.**  Run `cd scripts && python3 -m unittest simple_tools.tests.test_registry_bootstrap`; confirm failure before implementation.

### Task 2: Migrate active alias index and permit saturated main allocation

**Files:**
- Modify: `scripts/simple_tools/operator_registry_schema.py`.
- Modify: `scripts/simple_tools/operator_registry.py`.
- Test: tests from Task 1.

**Interfaces:**
- `SessionRegistry._allocate(...) -> tuple[str, int]` remains the single allocator.
- The schema version advances from 5 to 6; the primary key `(platform, letter, generation)` remains the unique generation authority.

- [ ] **Step 1: Implement the version-6 migration transaction.**  Keep fresh databases on the new non-unique active index.  For an existing database, atomically drop the unique active-pair index, create the non-unique active lookup index `(platform, letter, generation) WHERE retired_at IS NULL`, and insert migration version 6; do not stamp the version if replacement fails.  Ensure rerunning initialization after an interrupted/failed migration is safe.
- [ ] **Step 2: Change only main-chat saturation fallback.**  Continue sorting free doubled pairs by `(historical row count, pair)`.  If none are free, issue the next generation of the first doubled pair in that same total order.  Keep child allocation's `live` check and exhaustion behavior unchanged.
- [ ] **Step 3: Run allocation and migration tests.**  Run `cd scripts && python3 -m unittest simple_tools.tests.test_listener_registry simple_tools.tests.test_registry_bootstrap`; verify the old live assignments remain active and a second live generation inserts.

### Task 3: Make active label resolution generation-safe

**Files:**
- Modify: `scripts/simple_tools/operator_registry.py`.
- Modify: `scripts/simple_tools/listener_registry.py`.
- Modify: `scripts/simple_tools/wake_router.py` and `scripts/simple_tools/listener_registry.py` for machine-readable generation-qualified active addresses (the `AA.4` form).
- Test: `scripts/simple_tools/tests/test_registry_api.py`, `scripts/simple_tools/tests/test_wake_router.py`, and any focused registry resolver test module.

**Interfaces:**
- `resolve_active_label(db_path, platform, letter, generation=None)` returns the existing row shape for one active result, `None` for zero, and an explicit ambiguity outcome (no chosen session) for multiple live rows when generation is omitted; explicit generation returns only that exact active row.  Keep `resolve_label` / `resolve_ref` historical exact-generation behavior separate, including lookup of retired generations where that is part of the reference contract.
- The registry API serializes ambiguity additively and distinctly from not-found and registry errors.
- The wake router must parse `AA.4` as pair `AA`, generation `4`; a bare `AA` stays legacy pair-only.  It must treat ambiguity as an addressed-but-unresolved label: it must not fall through to history/recency, choose a candidate, or deliver a wake.

- [ ] **Step 1: Add failing resolver/API tests.**  Cover zero, one, and two active generations for a bare pair; explicit generation 1 and generation 2; exact historical `resolve_ref` behavior; API ambiguity with no session identifier.
- [ ] **Step 2: Add failing wake tests.**  With an ambiguous bare pair, assert no target, no wake delivery, and no fallback pick.  With a generation-qualified `AA.4` address, assert the API receives pair `AA` plus generation `4`, and only that active generation can be selected.  Retain existing exact-generation pre-delivery checks.
- [ ] **Step 3: Run focused API and wake tests.**  Run `cd scripts && python3 -m unittest simple_tools.tests.test_registry_api simple_tools.tests.test_wake_router`; confirm the new cases fail for existing `fetchone()` behavior.
- [ ] **Step 4: Implement resolver and route handling.**  Query all live rows for pair-only requests and return ambiguity without candidate data that could accidentally become a target.  Add a separate active-label resolver that filters `retired_at IS NULL AND closed_at IS NULL`; use it for the registry API `resolve` operation.  Leave `resolve_label` and `resolve_ref` historical semantics intact.  Have the router stop the address path on ambiguity and never fall through.
- [ ] **Step 5: Run focused API and wake tests.**  Re-run the modules from Step 3 and verify ambiguity cannot call a delivery adapter.

### Task 4: Format and strip generation-qualified titles

**Files:**
- Modify: `scripts/simple_tools/platform_letter.py`.
- Modify: `scripts/simple_tools/tests/test_platform_letter.py` (shared title composition/removal behavior is exercised here).

**Interfaces:**
- Keep the public helper `compose(label, words)` compatible by accepting an optional generation or a canonical formatted label, then use the same exact prefix identity for placeholder, retry, rename, reopen, and retire flows.
- Preserve pair+generation as structured fields in registry and wake responses.

- [ ] **Step 1: Add failing title tests.**  Assert generation 1 is `AA: Title`, generation 4 is `AA.4: Title`, repeated update/removal does not nest prefixes, `??: Title` stays unchanged, and acronym titles without a valid leading label are preserved.
- [ ] **Step 2: Run the focused title tests.**  Run their exact unittest module and confirm qualified prefixes currently survive or are misformatted.
- [ ] **Step 3: Implement shared formatting and parsing.**  Thread generation from assignment answers into title composition and note state; update prefix removal to recognize exactly `PAIR.GENERATION:` while not stripping title words that merely resemble labels.  Cover child assignments with generation > 1 without changing child allocation.
- [ ] **Step 4: Run focused title and letter tests.**  Run the title module and `cd scripts && python3 -m unittest simple_tools.tests.test_platform_letter simple_tools.tests.test_platform_letter_minimax`.

### Task 5: Report archived/deleted sessions before a start allocates

**Files:**
- Modify: `scripts/simple_tools/platform_letter.py`.
- Test: `scripts/simple_tools/tests/test_platform_letter.py` and `scripts/simple_tools/tests/test_platform_letter_minimax.py`.

**Interfaces:**
- `_report_gone_after_start(chat, stdout)` remains the shared best-effort operation using existing local/cross-location gone paths.
- `_run_hook(..., event='start')` calls it before `on_start` for non-compact starts; compact starts skip it.  Reporting failures remain swallowed.

- [ ] **Step 1: Add failing ordering tests.**  Use a fake registry/event log to prove `report-gone` happens before the new session’s `register`; verify an archived MiniMax session is closed before the new start receives a freed pair when the report is due.  Add failure and compact controls.
- [ ] **Step 2: Run the focused ordering tests.**  Run `cd scripts && python3 -m unittest simple_tools.tests.test_platform_letter simple_tools.tests.test_platform_letter_minimax`; confirm the order assertions fail against current register-then-report flow.
- [ ] **Step 3: Reorder the shared start flow.**  For non-compact start, call `_report_gone_after_start` with a force flag before `on_start`; propagate it to local and cross-location report functions so they bypass only the time-based not-due gate.  Retain reconcile/repair sequencing after the current start and preserve batching, share refusal limits, and error handling.
- [ ] **Step 4: Run focused gone-report tests.**  Re-run the two modules and verify failed adapter/registry calls still permit `on_start` and archived/deleted evidence is processed first.

### Task 6: Full validation and scope review

**Files:**
- Review all modified files and the approved design at `docs/superpowers/specs/2026-11-26-operator-concurrent-generations-design.md`.

- [ ] **Step 1: Run focused regression suites.**  Run registry allocation/migration, API, platform-letter, MiniMax, and wake-router tests together from `scripts/`.
- [ ] **Step 2: Run repository verification.**  Read root instructions for the canonical verification command; execute the prescribed suite and record any unrelated/environmental failure precisely.
- [ ] **Step 3: Inspect the complete diff.**  Check for weakened lifecycle evidence, ambiguity fallthrough, altered child allocation, missing generation propagation, title prefix regressions, extra watchers, and sentence-gap violations in prose.
- [ ] **Step 4: Confirm state.**  Run `git diff --check` and `git status --short --branch`; report changed files, tests run, and anything not verified.  Do not push or open a PR until the fleet PR-title identity is verified for this chat.
