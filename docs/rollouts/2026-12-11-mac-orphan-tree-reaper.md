# 2026-12-11 — the Mac process watch reaps orphaned fleet agent helper trees

## Context & Objective

AFC-970: the Mac was found saturated at load average 463 with its memory compressor full and almost nothing free.   The cause was orphaned agent helper trees: processes re-parented to pid 1 whose owning session had exited, each with its own children, spread across fleet lane directories.   Nothing on the host knew about that population: `com.jay.mac-resource-watch` watches load, swap and disk but never looks at process trees, and `com.jay.mac-process-watch` killed the strays it knew about (pm2 stray CLIs, a dead God pidfile) but had no rule for an orphaned helper tree.  

This change gives `com.jay.mac-process-watch` that rule, so the population cannot silently accumulate and saturate the host again.

## The worked example (a reap pass on the Mac)



- 131 orphan roots, each re-parented to pid 1, each working inside a fleet lane directory, each idle across two observations, and none registered with the process manager.
- With their descendants the tree was 246 processes.  All 246 exited on SIGTERM alone; no SIGKILL was needed.
- The tsx-matching count fell from 133 to 2, and the two that remained were the live application processes.  No protected application tree was signalled at any point.
- The reaped population held 5,621 MB between them.  After the pass the largest memory consumers on that host were the owner's own applications, not fleet processes.

  That population is the reason the rule exists, and it is the population the rule is written against.  The per-host detail of that pass (the exact lane directories, the process identifiers and the per-application memory figures) stays in the private inventory row on the Mac and on the AFC-970 board row.

## Changes Made

`scripts/mac-process-watch.sh` gains one rule, `orphan_lane_trees`, in the file's existing shape: a state file, two passes at least 120 s apart, a grace period, one-line verdicts, and a test hook.

  A tree is reaped only when ALL of these hold, each re-checked against the live process tables at the moment of the decision:

1. The root is re-parented to pid 1 — its owning session is gone.  A live parent means the tree is still somebody's child, and it is never touched.
2. Its working directory is inside a fleet lane directory.  The lane roots are the external lanes root and the internal lanes root (both are documented in `docs/protocols/lane-map.md`); any lane directory under them counts and the lane name is never matched, so the `<seat>-<slug>` lanes and any other layout that is actually present are both accepted.
3. No launchd job owns it.  `launchctl list` reports a PID column, and a PID listed there is never a candidate.
4. The tree is idle: the CPU it burns between two observations at least 120 s apart stays under the threshold.  The whole tree is measured, not only the root, because the root of a working tree is often an idle wrapper whose children do the work — a root-only check would kill live work.
5. It is not protected: the live application tree and the managed runtime checkout are never touched, and the owner's own applications never sit in a lane.

  SIGTERM goes to the whole tree, deepest child first and the root last; SIGKILL follows only for whatever survives the grace period.  One SIGTERM round covers every tree and one shared grace deadline covers every tree, so a pass cannot outlast the watch lock.  A tree that was re-parented again between two passes is live again and is skipped, not killed.

The decision re-reads the process tables and rebuilds each tree from them, so a descendant that exits while another tree waits out its grace cannot have its reused pid signalled.

State file: `~/Library/Logs/mac-process-watch.state.orphan-lanes` (one line per root: the first observation, the last observation and the CPU the tree had then).  The state file carries the first observation, never a verdict: every gate is re-read from the live tables on each pass, so a stale pass cannot kill on its own.

Knobs: `MAC_PROCESS_WATCH_ORPHAN_CONFIRM_SEC` (120), `_IDLE_CPU_SEC` (1), `_GRACE_SEC` (10), `_STATE_MAX_AGE_SEC` (900), `_LANE_ROOTS`, `_EXCLUDE_DIRS`.  `MAC_PROCESS_WATCH_RESTART=0` keeps the rule report-only, like every other rule in the watch.

Test hooks: `bash ~/apps/mac-process-watch.sh --orphan-report` (one line per root plus a summary; no kill, no state write) and `--orphan-reap`.

Touched:

- Tracked: `scripts/mac-process-watch.sh`
- Tracked: `scripts/test_mac_process_watch_orphan.py` (new)
- Tracked: `scripts/test-mac-process-watch-botfleet.sh`, `scripts/test-mac-process-watch-http.sh` (the stub `launchctl` now answers `list`, and the whole-watch runs point the rule at a lane root that cannot exist, so a test can never signal a real process)
- Tracked: `.github/workflows/ci.yml` (the new test runs in CI)
- This rollout note
- Live: `~/apps/mac-process-watch.sh`
- Live: `~/apps/MAC-LOCAL-PROCESSES.md` (the private inventory row)

## Decisions & Trade-offs

- The rule is narrow on purpose: pid 1, a lane working directory, no launchd owner, idle across two passes.  It is not a rule that reaps arbitrary pid-1 daemons on the owner's machine.
- The tree's CPU is measured, not the root's.  A live tree whose root is an idle wrapper would otherwise be killed while its children work; that shape was visible on the Mac while this rule was being written.
- The lane name is not matched.  Matching a name breaks on the next lane layout; the working directory plus the launchd, parent and idle gates are what make the rule safe.
- One shared grace deadline, not one per tree.  A per-tree wait multiplies the grace by the number of trees and can outlast the watch lock, which would let a second instance steal it.
- The live Mac copy is hand-copied.  `scripts/mac-deploy.py` (`deploy/mac/installs.toml`) has no unit for it and the runtime sync does not refresh it, so the copy was refreshed by hand and its hash verified against the merged source.
- The inventory row lives in the private file on the Mac, not in this repository.  AFC-429 removed the public mirror of `docs/MAC-LOCAL-PROCESSES.md` (AFC-P16 closed on "there is no mirror"), and that file's binding rule forbids republishing the inventory's rows or the machine's local paths.  A public doc that refers to the job names the tracked source instead.

## Verification State



```
python3 scripts/test_mac_process_watch_orphan.py
# Ran 18 tests ... OK
python3 scripts/test_mac_process_watch_shellular.py
# Ran 39 tests ... OK
bash scripts/test-mac-process-watch-http.sh
# OK
```

The new suite covers: the rule fires on a synthetic orphan tree in a lane; it does not fire on a live-parented process, on an idle process whose parent is alive, on a launchd-registered process, on a process outside a lane, on a protected directory, on the managed runtime checkout, on a working tree, on a re-parented pid or on a reused pid; report mode reaps nothing and writes no state; the dry-run path reports the trees it would signal and signals nothing; a real process dies on SIGTERM; a real process that ignores SIGTERM is SIGKILLed only after the grace period; and two trees that ignore SIGTERM share one grace deadline instead of one each.

Every fixture in that suite is synthetic, and the synthetic-pid cases run with the signalling disabled, so the suite can never signal a real process on the machine that runs it.

## Next Steps & Blockers

  The Apple Note `⭐️ Background Jobs Master List` is Mac-only, so the paragraph for it is carried in the pull request body and in the AFC-970 board comment for local publication.
