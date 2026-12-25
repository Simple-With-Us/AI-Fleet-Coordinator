# Cron Monitor Audit

Read-only list of every Sentry cron monitor in org `simple-with-us`, matched to the fleet code that sends its check-ins.

Each monitor is one of four sorts.  Matched and healthy means a sender exists and the latest check-in is ok.  Matched but failing means a sender exists and the latest check-in is a real failure.  Orphan means no sender was found with enough confidence to propose a disable.  Uncertain means the scan could not decide, or a sender exists while the monitor is disabled.

The tool does not create, edit, or delete monitors.

## Run

From this directory:

```bash
python3 -m cron_monitor_audit --json report.json --markdown report.md
```

It sends `GET` to `https://us.sentry.io/api/0/organizations/simple-with-us/monitors/`.  The token is `SENTRY_AUTH_TOKEN_FULLSCOPE` (alerts:read or org:read).  `SENTRY_AUTH_TOKEN` returns HTTP 403 on that endpoint and is not accepted.  A missing token exits with status 2 and an HTTP 403 exits with status 3 (the token cannot list monitors).  A written report exits cleanly, including when orphans exist.

Fleet repos come from `fleet-apps.json`.  This checkout's workflows and scripts are scanned locally.  Other repos are read with `GET` from the GitHub API.  A token that returns 401 is dropped and the rest of the run stays anonymous.  Code search runs only when a token that can call `GET /search/code` is still present.  Without it, monitors that are not produced by a known `ci-<identity>-*` schedule stay uncertain.

Tests use fixtures and do not call Sentry or GitHub:

```bash
python3 -m unittest discover -s tests -t . -v
```

## Failing Longer Than A Day

A Sentry alert rule fires on a new or returning failure, so a monitor that stays broken is mentioned once.  The audit report lists the enabled monitors that have been failing for more than a day.  A muted monitor opens no Sentry incident, so one that is still checking in is dated from when `--post` first saw it:  it appears on the server after a day, and not in a run elsewhere.  `cron_monitor_audit/stuck.py` says the same thing by itself:

```bash
python3 cron_monitor_audit/stuck.py          # print
python3 cron_monitor_audit/stuck.py --post   # post to Zulip when the set changes, and daily while it is not empty
```

On the server `--post` runs after each hourly fleet tools check, through the unit drop-in `scripts/systemd/fleet-tools-doctor.service.d/cron-monitors.conf`.  It reads with the doctor's own read-only Sentry token and posts as the service bot to `#Work-In-Progress`, topic `fleet tools doctor`.  It tags nobody.  Install it once:

```bash
sudo install -D -m 0644 scripts/systemd/fleet-tools-doctor.service.d/cron-monitors.conf \
  /etc/systemd/system/fleet-tools-doctor.service.d/cron-monitors.conf
sudo systemctl daemon-reload
```

## Alert coverage

`cron_monitor_audit/coverage.py` answers one more question, also with `GET` only:  does every live cron, uptime and metric monitor have an alert rule that reaches Zulip?  The server's fleet tools check runs it hourly with its own read-only token and reports it as `sentry:monitor-alerts`.  The rules and the fix for a failing row are in `docs/protocols/simple-tools-listener.md`, Sentry Alerts To Zulip.

## Workflow

`.github/workflows/cron-monitor-audit.yml` runs weekly on Monday at 15:17 UTC and on `workflow_dispatch`.  Pull requests that touch this directory run the unit tests only.  The audit step does not run on a pull request, so pull-request code never sees the Sentry token.  If `SENTRY_AUTH_TOKEN_FULLSCOPE` is not a repository secret, the scheduled job exits 0 and posts a notice naming that secret.  The scheduled job writes the markdown report to the GitHub Actions step summary.
