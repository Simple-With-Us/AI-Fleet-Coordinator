# Usage Monitor: watchdog defers restarts while the R2 archive runs

## Why
On Saturday 2026-12-26 the 10 PM CT Coolify `r2-weekly-archive` task failed because
`fleet-health-recover@usage-monitor` docker-restarted the app mid-archive after two
health failures (10:11:16 PM). That the archive's load caused the failures is an
inference.

## Change
`RUN_GUARD_LOCK_DIR` (opt-in): a restart that is due is deferred while any `*.lock`
in that dir is held with flock(2), up to `RUN_GUARD_MAX_DEFER_SEC` from the first
deferral, then it restarts as before. Leftover unheld lock files do not defer.
The standalone 11 PM host-cron archive holds the same kind of lock, so it also
defers restarts, under the same cap.

## Host install
Back up `/usr/local/bin/fleet-health-recover.sh` and
`/etc/fleet-health-recover.d/usage-monitor.env`, install the script from main by
atomic rename, append the two env lines from `usage-monitor.env.example`, then
restart only `fleet-health-recover@usage-monitor`. The app is not restarted.
The socratic-app instance picks up the new script at its next unit restart and
keeps its DB guard (no lock dir set).

## Rollback
Restore the two backups and restart `fleet-health-recover@usage-monitor`.
