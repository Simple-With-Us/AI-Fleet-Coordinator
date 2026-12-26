# The Mac's Tool Updater On A Loaded Mac (AFC-1070)

`com.jay.simple-tools-runtime-sync` keeps the Mac's installed fleet tools on `main`.  From 2:00 to 4:05 PM on December 21, 2026 it logged `FETCH-FAILED` on every tick, so nothing merged in that window reached the Mac.  The cause is not the network: the job is starved on a busy Mac, and its first step asked for more CPU than a starved job gets inside a minute.

## What Was Measured

- The Mac's load average was about 220 on 10 logical CPUs.  On two sampled ticks the processes the scheduled job started received about 1% of a core (`git pack-objects` 0 to 1%, `git index-pack` 5 to 8%), while the same commands started from a session received most of a core.
- The public-source path began every tick by seeding a fresh temporary bare repository with a local copy of what the runtime held.  From a session that copy took 18.7 seconds of wall time and 14.2 seconds of CPU.  Under the job it ran into its 60-second alarm twice, once per attempt, so the stage stayed empty.
- The retrieval from GitHub then had to carry the whole history (135,559 objects, 97 MiB) instead of the change, and it ran into its own 60-second alarm.  A tick took 3 minutes 40 seconds and failed; the next one started 120 seconds later.  This repeated with nothing new to install.
- Run once from a session at 4:05 PM, the unchanged installed script finished in 90 seconds and moved the runtime from the 8:38 AM revision to `main`.
- The updater's log holds 2,639 `FETCH-FAILED` lines from November 6, its first day, to 5:00 PM on December 21, on most days, with 600 on November 9 and 853 on November 18 and 19. Failed retrievals are older than the copy and not all of them come from it.

## What Changed

- `seed_public_stage` replaces the local copy that PR #2557 added for AFC-906. This keeps what that change set out to do, a retrieval that carries the change instead of the whole history, without the CPU cost of the copy.  The stage gets one `objects/info/alternates` entry naming the runtime's object directory, and one ref, `refs/heads/approved-main`, at the commit the runtime's `origin/main` already holds (its `HEAD` when it has no such ref).  The retrieval negotiates from that ref and carries the change.  The step needs no measurable CPU, and nothing is copied.
- The isolation of the public-source path is unchanged.  The stage's Git still runs under an empty `HOME` with no system or global config, no credential helper, no hooks and only `https`; the runtime is read, and the seed asks it for its common directory and two commit ids.
- A smoke test that does not finish in time (`simple-chat --version` killed by its 60-second alarm, exit status 142) is no longer remembered as a bad revision.  The run goes back to the installed commit, logs `SMOKE-TIMEOUT`, exits 0, and tries again on the next tick.  Only a run that finished and failed writes `runtime-sync.bad-sha`.  The fleet doctor reports both a remembered bad revision and any non-zero exit of this job, so a starved run must leave neither behind.
- The return after a smoke test that did not pass is written down before it is attempted (`runtime-sync.rollback` holds the installed commit and the one being left) and struck out once it has happened.  A run that cannot make the return exits 1, whichever way the smoke test ended, and the next run finishes the return first, right after the run takes its lock: before it retrieves, and before any step that starts a script from the checkout (the repair tick, the GitOps check and the Coolify sync) can run a revision nobody cleared.  Without that, a starved run could leave the runtime on a revision the smoke test never cleared, and because its HEAD then equals origin/main the next run would have read it as installed.  Both halves were Kody's findings on PR #3238: the first, on the first head, was a failed return that a starved run still reported as a clean run; the second, on the next head, was that the return waited behind steps which start scripts from the checkout.

## Verification

```sh
cd scripts
python3 -B -m unittest simple_tools.tests.test_runtime_sync_transport
```

28 tests.  The new ones run the script's real `seed_public_stage` and `rgit` against a scratch runtime and stage: the stage holds no object of its own after the seed, its alternates entry names the runtime's objects, a linked worktree starts from the common object directory, a fetch into the started stage carries only the change, the import leaves the runtime holding the change itself, and a runtime that cannot be read leaves the stage unseeded.  Two run the whole script with its smoke command swapped for a run that outlasts its alarm and for one that fails.  Four more make the return after the smoke test fail, and show that the run exits 1, that its note names the return and that the next run finishes that return.  Two give every step that starts a script from the checkout a probe that reports the revision it ran under, and show that each ran under the installed commit while a return was still owed; against the previous head the repair tick ran under the revision the smoke test had not cleared.  One pins the return's place in the script, right after the lock, and one keeps the test's own shell parser from reading `main` inside `content_on_main`.  Against the unchanged script, the tests that describe the change fail.

On the Mac itself, with the changed script and the real runtime (a linked worktree whose objects live in the integration tree's git directory), one full pass took 6 seconds and wrote no failure, between scheduled ticks that each took nearly four minutes and failed.

## What This Does Not Fix

- The scheduled job still receives about 1% of a core on a Mac at this load.  Its other steps can outlast their alarms there too: `git status`, the copy installer with its 400 seconds, and a checkout of a large change.  Giving the job more CPU is a change to the LaunchAgent (`ProcessType`, or a different way to schedule the work), which is the owner's to decide.
- A checkout killed by its alarm can leave the runtime worktree half moved, and a runtime with tracked changes is skipped until someone looks.  This change neither adds nor removes that risk.
- Until a successful tick installs this fix, the workaround is to run the installed script once from a session: `bash ~/apps/simple-tools-runtime-sync.sh`.  It takes the same lock, so it never runs beside the job.
