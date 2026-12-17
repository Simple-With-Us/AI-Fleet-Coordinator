# 2026-12-11 — the Mac process watch reports orphaned fleet agent helper trees

## Context & Objective

AFC-970: the Mac was found saturated at load average 463 with its memory compressor full and almost nothing free.  The cause was orphaned agent helper trees: processes re-parented to pid 1 whose owning session had exited, each with its own children, spread across fleet lane directories.  Nothing on the host knew about that population: `com.jay.mac-resource-watch` watches load, swap and disk but never looks at process trees, and `com.jay.mac-process-watch` acted on the strays it knew about (pm2 stray CLIs, a dead God pidfile) but had no rule for an orphaned helper tree.

This change gives `com.jay.mac-process-watch` a rule that reports that population on every pass: how many orphaned lane trees exist, which of them are idle, and which of them no launchd job owns.  The rule is observational.  It reports and it does not signal.

## The measured population

The numbers that motivate the rule come from a one-off manual reap pass on the Mac that cleared the host after the incident:

- 131 orphan roots, each re-parented to pid 1, each working inside a fleet lane directory, each idle across two observations, and none registered with the process manager.  They sat in nine lanes.
- With their descendants the tree was 246 processes.  All 246 exited on SIGTERM alone in that manual pass; no SIGKILL was needed.
- The tsx-matching count fell from 133 to 2, and the two that remained were the live application processes.  No protected application tree was signalled at any point.
- The reaped population held 5,621 MB between them.  After the pass the largest memory consumers on that host were the owner's own applications, not fleet processes.

That population is the reason the rule exists, and it is the population the rule is written against.  The per-host detail of that pass (the exact lane directories, the process identifiers and the per-application memory figures) stays in the private inventory row on the Mac and on the AFC-970 board row.

## Changes Made

`scripts/mac-process-watch.sh` gains one rule, `orphan_lane_trees`, in the file's existing shape: a state file, two passes at least 120 s apart, one-line verdicts, and a test hook.

The rule reports a tree as a candidate only when ALL of these hold, each re-checked against the live process tables at the moment of the decision:

1. The root is re-parented to pid 1 — its owning session is gone.  A live parent means the tree is still somebody's child, and it is never reported.
2. Its working directory is inside a fleet lane directory.  The lane roots are the external lanes root and the internal lanes root (both are documented in `docs/protocols/lane-map.md`); any lane directory under them counts and the lane name is never matched, so the `<seat>-<slug>` lanes and any other layout that is actually present are both accepted.
3. No launchd job owns it.  `launchctl list` reports a PID column, and a PID listed there is never a candidate.  An inventory that cannot be read is not an empty inventory: a timeout, a non-zero exit or output that does not parse leaves every tree unreported as a candidate, and the summary line says `launchd=unreadable`.
4. The tree is idle: the CPU it burns between two observations at least 120 s apart stays under the threshold.  The whole tree is measured, not only the root, because the root of a working tree is often an idle wrapper whose children do the work — a root-only check would call live work idle.
5. It is not protected: the live application tree and the managed runtime checkout are never reported, and the owner's own applications never sit in a lane.

The rule does not signal.  There is no `os.kill`, no SIGTERM and no SIGKILL in it, and no knob or environment variable that turns one on.  A test asserts that, so the capability cannot creep back in unnoticed.

### Identity

A pid is not an identity.  The identity of a process is its command together with its start time (`ps -o lstart=`), hashed.  The hash is carried in the streak file through the whole observation window and rechecked at the decision read, so a process that was replaced — even by one that reuses the pid AND the command line — is never carried forward as the same process.  `ps -o time=` is elapsed CPU time and cannot serve as an identity, because two different processes can show the same CPU time.

### Budget

The rule runs inside the watch lock, and the lock goes stale at 180 s.  Every external call is therefore bounded by what is left of the rule's total budget (20 s by default), so a pass can never take as long as the stale window and let a second watch instance steal the lock while this one is still running.  A budget that runs out leaves the remaining reads unanswered: the rule says so and reports nothing as a candidate.

### Two reads

The rule reads the process tables twice per pass: once to plan and once to decide.  The verdict is made against the tables as they are when the decision is taken, and the launchd inventory is read at both points, so a job that owns a tree at the decision moment is seen.  A tree that was re-parented again between the two reads is live again and is reported as skipped, not as a candidate.

### The working-directory read is the whole one

The rule reads the working directory of every process, because a scoped read was tried and measured to be lossy on the Mac.  `lsof -a -p <list> -d cwd` returned 382 pids and 2 lane working directories where the whole read returned 519 pids and 12, and 10 of those 12 lane roots were missing from the scoped read with no error at all.  lsof exits non-zero when one of the pids is gone, so a scoped read looks like a partial answer and reads as a complete one, which is the failure mode this rule is not allowed to have.  The whole read takes about a second even on a loaded Mac, the rule's budget bounds it, and a read that does not finish is reported (`lsof=unreadable`) rather than quietly reporting nothing.

The decision read confirms a tree only if the tree is still idle.  A tree that started working after the planning read is active work and not an orphan, so the decision read rebuilds the tree from the fresh process table and requires the CPU the tree burned since the planning read to stay under the idle threshold; a tree that crossed it is skipped with the reason `became-busy`.

State file: `~/Library/Logs/mac-process-watch.state.orphan-lanes` (one line per root: the pid, the first observation, the last observation, the CPU the tree had then and the identity hash).  The state file carries the first observation and the identity, never a verdict: every gate is re-read from the live tables on each pass, so a stale pass cannot report a candidate on its own.

Knobs: `MAC_PROCESS_WATCH_ORPHAN_CONFIRM_SEC` (120), `_IDLE_CPU_SEC` (1), `_STATE_MAX_AGE_SEC` (900), `_BUDGET_SEC` (20), `_LANE_ROOTS`, `_EXCLUDE_DIRS`.

Test hooks: `bash ~/apps/mac-process-watch.sh --orphan-report` (the population, one line per root plus a summary), `--orphan-plan` (the same, plus the verdict line of every candidate) and `--orphan-watch` (the summary and the verdicts only).

The scheduled path uses `--orphan-watch`: the pass runs every two minutes, so it logs the summary and the verdicts and leaves the per-root lines to the dump.  The rule computes the same population either way.

### The report must not cost the watch its hourly heartbeat

The scheduled pass wrote the orphan report on every pass, and the summary line was always the last line of the log.  The hourly heartbeat dedupe reads that last line, so a healthy pass stopped matching its own heartbeat and every pass appended another line.  Two changes fix that, and the finding named both.

The report is now written only when it says something and only when it changed: a summary with no roots is silence, and an unchanged summary is written at most once an hour.  The state file `mac-process-watch.state.orphan` carries the last summary and the hour it was written in.

The heartbeat dedupe reads the last line that is not an orphan line, so no orphan report can cost the watch its hourly heartbeat, however much the report says.

`scripts/test-mac-process-watch-orphan-log.sh` covers both halves.  It extracts the logging block from the script itself, so it cannot drift from the code it checks, and it fails against the earlier code that wrote every pass and against the earlier dedupe that read the plain tail.  It runs in CI next to the orphan suite, because a test nothing runs is decoration.

## Decisions & Trade-offs

- The shipped rule reports and does not signal.  A signalling rule was drafted and reviewed, and the review was right: a rule that can kill a process on the owner's Mac is a different kind of change from a rule that counts one, and the population report is enough to decide the rest.  The signalling capability is not behind a flag either — it is not in the file.
- A pid is not an identity.  The identity is the command and the start time, hashed, and it is rechecked at the decision read rather than trusted from the previous pass.
- An unreadable launchd inventory is unknown, not empty.  Both reads treat a timeout, a failure and unparseable output the same way: nothing is reported as a candidate and the summary says so.
- The tree's CPU is measured, not the root's.  A live tree whose root is an idle wrapper would otherwise look idle; that shape was visible on the Mac while this rule was being written.
- The lane name is not matched.  Matching a name breaks on the next lane layout; the working directory plus the launchd, parent and idle gates are what make the rule safe.
- The live Mac copy is hand-copied.  `scripts/mac-deploy.py` (`deploy/mac/installs.toml`) has no unit for it and the runtime sync does not refresh it, so the copy is refreshed by hand.  The live copy carries four local deltas that the tracked source does not have, so the live file's whole-file hash is not the tracked file's hash; the shipped rule inside it is byte-identical to the tracked rule and is verified by the hash of that block.
- The inventory row lives in the private file on the Mac, not in this repository.  AFC-429 removed the public mirror of `docs/MAC-LOCAL-PROCESSES.md` (AFC-P16 closed on "there is no mirror"), and that file's binding rule forbids republishing the inventory's rows or the machine's local paths.  A public doc that refers to the job names the tracked source instead.

## Verification State

```
python3 scripts/test_mac_process_watch_orphan.py
# Ran 26 tests ... OK
python3 scripts/test_mac_process_watch_shellular.py
# Ran 39 tests ... OK
bash scripts/test-mac-process-watch-http.sh
# OK
bash scripts/test-mac-process-watch-orphan-log.sh
# OK
```

The new suite covers: the rule reports an orphaned lane tree; it does not report a tree with a live parent, a tree outside a lane, a tree in a protected directory, a tree in the managed runtime checkout, a launchd-registered tree, a working tree, a tree whose root is idle but whose children are busy, or a tree whose observation window went stale; an idle tree is reported as a candidate once the window has passed; a process that was replaced by another process with the same pid and the same command line is a new process and never inherits the old verdict; and a launchd inventory that times out, fails or prints output that does not parse reports no candidate at the first read and at the second read; and the three modes print what each of them promises: the population, the population and the verdict, or the summary and the verdict; and a stalled read burns the budget, which leaves the rule reporting nothing rather than running on.

Every fixture in that suite is synthetic: the process table, the working-directory table and the launchd table are stub files, every path in a fixture is a made-up path, and every pid is a made-up number, so the suite reads no real process table and can never report or touch a real process on the machine that runs it.

## Next Steps & Blockers

The rule reports; it does not act.  If the reported population keeps growing, the next step is a separate decision about what to do with it, taken on the report rather than on a guess.

The Apple Note `⭐️ Background Jobs Master List` is Mac-only, so the paragraph for it is carried in the pull request body and in the AFC-970 board comment for local publication.
