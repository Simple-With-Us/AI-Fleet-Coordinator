"""Which cron monitors have been failing for more than a day, said again daily until they are fixed.

A Sentry alert rule fires on a new or returning failure only, so a monitor that stays broken is
mentioned once.  ``python3 stuck.py`` prints the list.  ``--post`` posts it to Zulip when the set of
monitors changes, and once a day while the set is not empty.  Sentry is only read (GET).

On the server it reads with the doctor's own read-only Sentry token and posts as the fleet's service
bot through ``service_zulip.py``, from the doctor's unit (see the README).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__ in (None, ""):  # run as a file:  the package's parent is not on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cron_monitor_audit.errors import AuditError
from cron_monitor_audit.sentry import Monitor, fetch_monitors, is_disabled

LIMIT = timedelta(hours=24)
# The doctor runs hourly with some jitter.  Without this slack the daily repeat drifts an hour later each day.
SLACK = timedelta(minutes=30)
MAX_LINES = 30
ORG = "simple-with-us"
SCRIPTS = Path(__file__).resolve().parents[2]
TOKEN_FOLDER = "/fleet-doctor-sentry"
TOKEN_NAME = "SENTRY_MONITOR_READ_TOKEN"
TOKEN_ACCOUNT = "fleet-doctor-sentry-ro"
STATE_RELATIVE = ".local/state/fleet-tools/cron-monitor-stuck.json"
OWNER_ZONE = ZoneInfo("America/Chicago")
GAP = "\u00a0 "


@dataclass(frozen=True)
class Stuck:
    slug: str
    project: str
    state: str
    since: datetime
    muted: bool


def parse_time(text: object) -> datetime | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _key(monitor: Monitor) -> str:
    return f"{monitor.project}/{monitor.slug}"


def _failing(monitors: list[Monitor]) -> list[Monitor]:
    return [m for m in monitors if m.health == "failing" and not is_disabled(m)]


def stuck_monitors(
    monitors: list[Monitor], now: datetime, first_seen: dict[str, str] | None = None
) -> list[Stuck]:
    """Enabled monitors that have been failing for more than a day.

    The start is the earliest of:  Sentry's open incident, the last check-in when that check-in is itself
    the failure, and the first time this job saw it failing (muted monitors open no incident)."""
    first_seen = first_seen or {}
    found = []
    for monitor in _failing(monitors):
        times = [
            parse_time(monitor.failing_since),
            parse_time(monitor.failed_check_in),
            parse_time(first_seen.get(_key(monitor))),
        ]
        since = min((t for t in times if t is not None), default=None)
        if since is not None and now - since > LIMIT:
            found.append(
                Stuck(monitor.slug, monitor.project, monitor.check_status, since, monitor.muted)
            )
    return sorted(found, key=lambda s: (s.since, s.project, s.slug))


def seen_now(monitors: list[Monitor], now: datetime, previous: object) -> dict[str, str]:
    """When each monitor that is failing now was first seen failing.  A recovered one is forgotten."""
    previous = previous if isinstance(previous, dict) else {}
    return {
        _key(m): previous[_key(m)]
        if parse_time(previous.get(_key(m))) is not None
        else now.isoformat()
        for m in _failing(monitors)
    }


def local(when: datetime) -> str:
    return when.astimezone(OWNER_ZONE).strftime("%b %-d, %Y, %-I:%M %p")


def _lines(rows: list[Stuck]) -> list[str]:
    lines = [
        f"- `{s.slug}` ({s.project}):  {s.state} at least since {local(s.since)}"
        for s in rows[:MAX_LINES]
    ]
    if len(rows) > MAX_LINES:
        lines.append(f"- and {len(rows) - MAX_LINES} more")
    return lines


def message(found: list[Stuck]) -> str:
    if not found:
        return "Cron monitors:  none has been failing for more than a day now."
    loud = [s for s in found if not s.muted]
    muted = [s for s in found if s.muted]
    out = [f"Cron monitors failing for more than a day:  {len(found)}."]
    out += _lines(loud)
    if muted:
        out.append(f"Muted in Sentry, so nothing else reports them:  {len(muted)}.")
        out += _lines(muted)
    return "\n".join(line.replace("  ", GAP) for line in out)


def keys_of(found: list[Stuck]) -> list[str]:
    return sorted(f"{s.project}/{s.slug}{' muted' if s.muted else ''}" for s in found)


def due(state: dict, keys: list[str], now: datetime) -> bool:
    """A post is due when the set changed, or a day after the last post while the set is not empty."""
    posted = state.get("posted")
    if keys != (posted if isinstance(posted, list) else []):
        return True
    if not keys:
        return False
    last = parse_time(state.get("posted_at"))
    return last is None or now - last >= LIMIT - SLACK


def post(body: str, runner=subprocess.run) -> bool:
    argv = [sys.executable, str(SCRIPTS / "service_zulip.py"), "--service", "doctor", "post", body]
    try:
        result = runner(argv, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=".cron-stuck-", dir=path.parent)
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        json.dump(state, out)
    os.replace(name, path)


def run_post(monitors: list[Monitor], path: Path, now: datetime, send=post) -> str:
    """Post when due.  Answers "posted", "quiet" or "failed";  a failed post is tried again next run."""
    state = load_state(path)
    state["first_seen"] = seen_now(monitors, now, state.get("first_seen"))
    found = stuck_monitors(monitors, now, state["first_seen"])
    keys = keys_of(found)
    outcome = "quiet"
    if due(state, keys, now):
        if send(message(found)):
            state["posted"] = keys
            state["posted_at"] = now.isoformat()
            outcome = "posted"
        else:
            outcome = "failed"
    save_state(path, state)
    return outcome


def server_token(env: dict[str, str] | None = None) -> str:
    """The doctor's read-only Sentry token, through the doctor's own scoped service token."""
    if str(SCRIPTS) not in sys.path:
        sys.path.append(str(SCRIPTS))
    import fleet_infisical as client

    home = Path.home()
    scoped = dict(os.environ if env is None else env)
    scoped[client.ENV_READ_PATHS] = TOKEN_FOLDER
    token, status = client.token_from_store(TOKEN_ACCOUNT, scoped, home)
    if not token:
        raise AuditError(f"the {TOKEN_ACCOUNT} service-token store is unavailable ({status})")
    project = client.infisical_project_id(scoped, home, "ai-fleet-coordinator")
    values = client.fetch_project(
        project, TOKEN_FOLDER, scoped, token=token, names=(TOKEN_NAME,), timeout=30
    )
    value = values.get(TOKEN_NAME, "").strip()
    if not value:
        raise AuditError(f"{TOKEN_NAME} is empty or missing in {TOKEN_FOLDER}")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cron monitors failing for more than a day.")
    parser.add_argument("--post", action="store_true", help="post to Zulip when due")
    parser.add_argument("--state", type=Path, default=Path.home() / STATE_RELATIVE)
    args = parser.parse_args(argv)
    now = datetime.now(UTC)
    try:
        token = os.environ.get("SENTRY_AUTH_TOKEN_FULLSCOPE", "").strip() or server_token()
        monitors = fetch_monitors(ORG, token)
    except Exception as exc:  # noqa: BLE001 - only our own words or a class name, never a response
        cause = str(exc) if isinstance(exc, AuditError) else type(exc).__name__
        print(f"cron-monitor-stuck: Sentry could not be read:  {cause}", file=sys.stderr)
        return 1
    if not args.post:
        first_seen = load_state(args.state).get("first_seen")
        print(message(stuck_monitors(monitors, now, first_seen)))
        return 0
    outcome = run_post(monitors, args.state, now)
    print(f"cron-monitor-stuck: {outcome}")
    return 1 if outcome == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
