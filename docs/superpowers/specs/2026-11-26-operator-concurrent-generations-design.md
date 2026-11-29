# Shared Operator Concurrent Generations Design

**Status:** Approved for implementation.  The owner approved concurrent generations and clarified that the existing MiniMax archive/deletion report must run before the current chat requests its own letter.

## Context

The shared Operator registry issues main-chat labels from the 26 doubled pairs (`AA` through `ZZ`).  It orders pairs by total historical issue count, then alphabetically, and skips any pair with a live assignment.  Today, if every doubled pair is live, registration refuses a label.  The active-assignment index also enforces one live holder per `(platform, letter)`, even though assignment rows already carry a generation and the primary key is `(platform, letter, generation)`.

The desired behavior is to continue using doubled pairs after all 26 are live.  A new main chat may receive another generation of a currently-live pair, without closing, retiring, or relabeling the earlier chat.  Titles and routing must then identify which generation they mean.

## Goals

- Keep every main-chat allocation in the doubled-pair set `AA`–`ZZ`; never fall back to distinct-letter pairs.
- Preserve least-historically-issued selection and alphabetical tie-breaking.
- When any doubled pair is free, allocate among free pairs by `(historical issue count, pair)` as today.
- When all 26 doubled pairs have at least one live holder, allocate the next generation of the least-issued doubled pair, again ordered by `(historical issue count, pair)`, even while earlier generations remain live.
- Make generation greater than one visible in the chat title, for example `AA.4: Title`; keep generation-one titles in the existing `AA: Title` form.
- Resolve a bare pair only when it names exactly one live holder.  When concurrent generations make it ambiguous, require an explicit generation and never guess a target.
- Keep the behavior shared in the Operator registry and shared letter client, not in a MiniMax-specific allocator or watcher.
- Keep child allocation unchanged.  Move the existing start-triggered archive/gone report before the current chat registration/allocation, so archived/deleted assignments are released before the new chat requests a letter.

## Non-Goals

- Do not close, recycle, retire, or otherwise alter an existing live chat to make room.
- Do not change the child-pair rule or let children consume doubled main-chat pairs.
- Do not add a platform-specific allocator, watcher, service, command, credential, or configuration path.
- Do not add an instant archive hook, periodic polling, or a platform-specific watcher.  Archive detection remains opportunistic through the existing adapter/session-store report, invoked synchronously at each non-compact chat start before that chat registers or allocates a letter.
- Do not infer whether a chat is live or archived from its title, local session counts, or a missing registry assignment.

## Chosen Allocation And Data Model

Allocation remains one transaction in the existing shared `SessionRegistry._allocate` path.  The registry continues to count all historical assignment rows for each pair, including retired rows and legacy rows, and uses `MAX(generation) + 1` for the next generation of that pair.

1. Build the existing ordered list of doubled pairs by `(historical issue count, pair)`.
2. If one or more pairs have no live holder of any generation, choose the first such pair and issue its next generation.  This preserves current behavior while any pair is free.
3. If every doubled pair has at least one live holder, choose the first pair in the same ordered list, regardless of whether it is already live, and issue that pair's next generation.  The new assignment coexists with all other live generations of that pair.
4. Do not retire or mutate any existing live assignment as part of this fallback.  The allocation, session/event/outbox updates, and generation assignment retain the registry's existing transaction and single-writer guarantees.

A pair's historical issue count remains the number of assignment rows for that pair, not the maximum generation alone.  This keeps the established least-issued meaning and deterministic tie-break.  Generation remains per pair and platform namespace.  The database primary key `(platform, letter, generation)` prevents reusing a generation number, including across retired history.

The current registry bootstrap executes the DDL and stamps `SCHEMA_VERSION`; it does not yet apply ordered migrations.  Add a real, versioned migration path for existing registries before changing the bootstrap DDL: in one transaction, drop the old `idx_alias_active` unique index and create a non-unique active lookup index over `(platform, letter, generation)` filtered to live assignment rows (or an equivalent index justified by query plans and tests), then record the new migration version.  Make fresh-database creation use the new DDL and the same resulting schema.  The migration must be atomic and idempotent, must preserve all historical assignment rows, and must not leave a database stamped at the new version if index replacement fails.  Existing databases can only contain one active holder per pair under the old index, so the migration preserves every current assignment as-is.  The primary key remains the uniqueness authority for a generation.

The relaxation is for main-chat allocation only.  Child allocation continues to treat a child pair as occupied if any live generation occupies that pair, and continues taking the first available non-doubled pair after the parent's pair in its row.  Child exhaustion remains a refusal.  Thus the database can represent concurrent generations, while the child allocator's observable capacity and selection policy stay unchanged.

## Titles And Parsing

The shared letter client formats the label component from both pair and generation:

- Generation 1: `AA: Title` (unchanged for compatibility).
- Generation greater than 1: `AA.4: Title`.
- Unlettered: `??: Title` (unchanged).

The formatter must be used consistently for initial assignment, later title updates, retries, placeholder titles, and relabel/reopen responses.  The title parser/remover must recognize the complete generation-qualified prefix so repeated updates do not leave nested prefixes such as `AA.4: AA.4: Title`.  It must not strip a valid title word or acronym that merely resembles a pair when there is no valid leading label.

Generation qualification applies to any assignment with generation greater than one, including child labels if their historical generation is greater than one.  This is a display identity rule; it does not alter how children are allocated.

## Lookup And Routing

Registry APIs and their callers continue carrying the pair and generation as separate structured fields.  For a pair-only request, query all live holders for that pair on the addressed platform:

- zero live holders: return the existing not-found result;
- exactly one live holder: resolve it as before;
- more than one live holder: return an explicit ambiguous result containing no chosen session, and do not wake or route to any candidate.

For an explicit `(pair, generation)` active-label request, resolve only that exact live assignment and route only to its holder.  No fallback to a current generation or to a different holder is allowed.  Existing APIs that accept an optional generation may need an additive ambiguity outcome so callers can distinguish “not found” from “multiple live generations”; registry unavailable and malformed-input outcomes remain distinct.  Keep the historical cross-seat reference contract separate: a reference such as `MM AA (gen 4)` continues to identify that exact historical assignment where the current `resolve_ref` contract permits it, and must never be redirected to a newer holder.  If API types are shared between active-label lookup and historical references, preserve the distinction explicitly rather than making one resolver serve both meanings.

The shared title/message active-label parser must recognize `AA.4` as pair `AA` plus generation `4`.  A plain `AA` remains a valid legacy address but is intentionally non-resolving when ambiguous.  Machine-readable wake targets already include generation; preserve those contracts and ensure the active routing path uses the generation when present.  Historical cross-seat references keep their separate exact-generation semantics as described above.  Generation-one references and existing unambiguous pair-only workflows remain compatible.

## Archive And Gone Reporting

Keep the shared gone-report machinery, adapter contract, throttling, batching, share guardrails, stale sweeping, and retirement semantics.  Change only the ordering in the shared start flow: for a non-compact start, run the existing local and cross-location gone reports before `on_start` registers or allocates the current chat.  The report remains best-effort and must never fail or block a chat start; failures are swallowed as today, and the current chat proceeds to request a letter.  The start-triggered report bypasses the existing one-hour time throttle and runs on every non-compact start; batching, report-share limits, and refusal handling remain in force. This is event-triggered work, not polling.  MiniMax continues to determine archived/deleted status from its session store through the existing adapter.  Compact starts keep their current behavior and do not run the report.  No registry row is retired without explicit adapter evidence, and no stale/live guardrail is weakened.

## Validation Plan

Focused tests should cover:

- Existing free-pair least-issued ordering and alphabetical ties, including historical/retired rows.
- With 25 pairs live, the remaining free pair is still selected before any concurrent generation is issued.
- With all 26 pairs live, the least-issued pair gets its next generation while its earlier generation remains live and unchanged.
- Repeated saturation allocations preserve deterministic counts/ties and produce unique generations.
- Child allocation still skips a child pair occupied by any live generation, still follows its parent's row, and still refuses when that row is full.
- Schema migration from the prior version retains all rows and allows two live generations of one pair, while rejecting duplicate `(platform, letter, generation)` rows.
- Generation-one and later-generation title formatting, placeholder/retry/rename paths, and removal of existing qualified prefixes.
- Active pair-only resolution for zero, one, and multiple live generations; explicit active-generation resolution selects only the requested live holder; ambiguity never invokes wake delivery.
- Historical cross-seat references continue to resolve their exact generation without being redirected to a newer holder; structured generation-qualified wake targets remain exact.
- An archived/deleted chat reported by the adapter is closed before the current start registers; ordering tests assert the report precedes registration.  A reporting failure remains non-fatal and allows registration.  No watcher or timer is introduced.

Run the focused registry, letter-client, registry API, and wake-routing suites first, then the repository's required verification suite.  Review migration behavior against a temporary copy of a prior-schema database; do not inspect or alter a live registry.

## Scope And Boundaries

Expected implementation files are the shared `scripts/simple_tools/operator_registry.py`, `operator_registry_schema.py`, `platform_letter.py`, and their relevant shared registry, title, and wake-routing tests.  Platform adapter files should change only if a shared structured API contract requires a narrowly-scoped caller update; no platform may own allocation policy.  The unrelated BF `??` registry-assignment investigation is excluded because authoritative registry history is not currently available and title/local-store evidence is insufficient.

## Decisions Already Approved

- Main chats use doubled pairs only.
- Least-issued pair, alphabetical tie-break, remains the selection rule.
- Concurrent active generations are allowed only after all doubled pairs have live holders; no live chat is closed or recycled to create capacity.
- Generation greater than one is always shown in the title (`AA.4: Title`).
- A bare pair resolves only when unique; collisions require explicit generation.
- Child allocation is unchanged.  Existing archive/gone behavior is preserved except that the start-triggered report now runs before the current chat’s allocation.
