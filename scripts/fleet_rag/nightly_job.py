"""Server nightly Fleet RAG ingest (AFC-687).

Runs ``recall ingest --source linear,doc,skill,memory --prune`` after a
recent successful ``code-main-sync``, under its own lock, and reuses the
ingest prune guards.  The service user reads that result.  It does not start
the unit.  Apple Notes are never part of this command.  A missing or stale
Mac mirror marker skips ingest and prune for skill, memory, and apple-note.
The summary records mirror_stale with the marker age.  Other sources still run.

The process is disabled until ``FLEET_RAG_NIGHTLY=1``.  It reads Infisical
with service tokens only.  A machine-identity variable in the environment
refuses the run.  Secret values are never written to the summary or the log.

Exit 0 when the job is disabled, the lock is busy, or the ingest reports ok.
Exit 1 when code-main-sync fails, credentials cannot be read, or the ingest
reports a failure.  Zulip is posted only for a real run that failed or tripped
a prune guard.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import io
import json
import os
import signal
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fleet_infisical import (
    ENV_API,
    SecretsError,
    check_service_token,
    fetch_project,
    infisical_project_id,
)
from simple_tools.secretscan import scan as scan_secrets

from fleet_rag import core, ingest, mirror
from fleet_rag.core import FleetRagError, infisical_api, infisical_project

# The command the timer runs.  --no-heartbeat keeps the process off the Infisical reads.
# Apple Notes are not in the source list.  Credentials come from scoped service tokens.
INGEST_ARGV = ["--source", "linear,doc,skill,memory", "--prune", "--no-heartbeat"]
INGEST_SOURCES = ("linear", "doc", "skill", "memory")
# FLEET_RAG_INGEST_MODE=incremental (fleet-rag-incremental.timer):  a daytime refresh of the two
# sources that change during the day.  No prune, no Qdrant snapshot, no mirror sources, no
# health attestation (ingest attests only the full nightly set), and never a Zulip post:  the
# unit's exit status is the signal, and the next nightly reconciles anything it missed.
MODE_ENV = "FLEET_RAG_INGEST_MODE"
MODES = ("nightly", "incremental")
INCREMENTAL_ARGV = ["--source", "linear,doc", "--no-heartbeat"]
INCREMENTAL_SOURCES = ("linear", "doc")
STAT_KEYS = ("docs_seen", "docs_changed", "docs_pruned", "chunks_new", "chunks_deleted")

RECALL_KEYS = (
    "QDRANT_URL",
    "QDRANT_API_KEY",
    "QDRANT_FLEET_COLLECTION",
    "TEI_URL",
    "TEI_API_KEY",
)
LINEAR_KEYS = (
    "LINEAR_BF_ORACLE_CLIENT_ID",
    "LINEAR_BF_ORACLE_CLIENT_SECRET",
    "LINEAR_GB_ORACLE_CLIENT_ID",
    "LINEAR_GB_ORACLE_CLIENT_SECRET",
)
TOKEN_FILE_RECALL = "FLEET_RECALL_INFISICAL_TOKEN_FILE"
TOKEN_FILE_LINEAR = "FLEET_RAG_LINEAR_INFISICAL_TOKEN_FILE"
# The seat Linear app pairs live in AI Fleet Coordinator prod /linear, not in the shared
# project that holds the Qdrant and TEI keys.  The id is not committed:  it comes from this
# variable, else from the shared client's AI Fleet Coordinator source (env or ~/.simple-tools).
LINEAR_PROJECT_ENV = "FLEET_RAG_LINEAR_INFISICAL_PROJECT"
RECALL_PROJECT_ENV = "FLEET_RAG_INFISICAL_PROJECT"
TOKEN_FILE_ZULIP = "FLEET_RAG_ZULIP_INFISICAL_TOKEN_FILE"
# Recall has only the explicitly configured own bootstrap binding; no server-file default.
RECALL_TOKEN_KEY = "FLEET_RECALL_INFISICAL_TOKEN"

MACHINE_IDENTITY_ENV = (
    "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID",
    "INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET",
    "INFISICAL_CLIENT_ID",
    "INFISICAL_CLIENT_SECRET",
    "INFISICAL_AUTOMATION_CLIENT_ID",
    "INFISICAL_AUTOMATION_CLIENT_SECRET",
    "INFISICAL_SHARED_CLIENT_ID",
    "INFISICAL_SHARED_CLIENT_SECRET",
)

# A deterministic alert names the job, not a seat:  a seat's own identity posts only what that
# seat chose to say.  FLEET_RAG_ALERT_TAG overrides it.
ALERT_TAG = "[FLEET-RAG-NIGHTLY \U0001f4c2AFC]"
ALERT_STREAM = "OPS"
ALERT_TOPIC = "fleet-rag-nightly"
GAP = "\u00a0 "


class NightlyError(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def mode(env: dict) -> str:
    """The run's mode.  Unset is nightly;  an unknown value is reported, never guessed."""
    raw = (env.get(MODE_ENV) or "").strip().lower()
    return raw or "nightly"


def enabled(env: dict) -> bool:
    return (env.get("FLEET_RAG_NIGHTLY") or "").strip() == "1"


def machine_identity_name(env: dict) -> str | None:
    for name in MACHINE_IDENTITY_ENV:
        if (env.get(name) or "").strip():
            return name
    return None


def recall_token_path(env: dict) -> Path | None:
    """The explicit current-store selector only; no authentication or default discovery."""
    return core._read_token_file_path(env)


def _service_token_text(text: str) -> str:
    """A raw token line, or the FLEET_RECALL_INFISICAL_TOKEN assignment in an env file."""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, sep, value = line.partition("=")
        if sep and key.strip() == RECALL_TOKEN_KEY:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            return value
    return text.strip()


def read_token_file(path: Path) -> str:
    """Return a service token from a regular 0600 or 0400 file.  Never log it.

    A recall env file (the #1729 shape) yields the FLEET_RECALL_INFISICAL_TOKEN
    value.  A Linear or Zulip file is the raw token on one line.
    """
    if path.is_symlink() or not path.is_file():
        raise NightlyError("token-file")
    if path.stat().st_mode & 0o077:
        raise NightlyError("token-file-mode")
    try:
        return check_service_token(_service_token_text(path.read_text(encoding="utf-8")))
    except (OSError, SecretsError, UnicodeError):
        raise NightlyError("token-invalid") from None


def _call_fetch(
    fetch: Callable, project: str, path: str, token: str, names: tuple[str, ...]
) -> dict:
    try:
        found = fetch(project, path, token, names)
    except SecretsError as exc:
        raise NightlyError("infisical-read-failed:" + exc.message) from None
    if not isinstance(found, dict):
        raise NightlyError("infisical-read-failed")
    return found


def _fetch(project: str, path: str, token: str, names: tuple[str, ...]) -> dict[str, str]:
    env = {ENV_API: infisical_api()}
    try:
        found = fetch_project(project, path, env, token=token, names=names)
    except SecretsError as exc:
        raise NightlyError("infisical-read-failed:" + exc.message) from None
    return {key: value for key, value in found.items() if key in names and value}


def linear_project_id(env: dict) -> str:
    """AI Fleet Coordinator project id for the Linear fetch.  Fails closed, without the value."""
    value = (env.get(LINEAR_PROJECT_ENV) or "").strip()
    if value:
        return value
    home = Path(env.get("HOME") or str(Path.home()))
    try:
        return infisical_project_id(env, home, "ai-fleet-coordinator")
    except SecretsError as exc:
        raise NightlyError("linear-project-unset") from exc


def load_credentials(
    env: dict, *, read_file: Callable[[Path], str], fetch: Callable
) -> dict[str, str]:
    """Read Qdrant, TEI and Linear through service tokens.  Zulip is optional.

    ``fetch(project, path, token, names) -> {name: value}``.  The token itself
    is not returned and is not placed in the result.
    """
    blocked = machine_identity_name(env)
    if blocked:
        raise NightlyError("machine-identity:" + blocked)
    linear_file = (env.get(TOKEN_FILE_LINEAR) or "").strip()
    if not linear_file:
        raise NightlyError("token-file-unset")
    project = (env.get(RECALL_PROJECT_ENV) or "").strip() or infisical_project()
    linear_project = linear_project_id(env)
    try:
        recall_binding = core.read_token_binding(env)
    except core._ReadTokenError as exc:
        from_file = exc.code.startswith("token-file") or (
            exc.code == "token-invalid" and RECALL_TOKEN_KEY not in env and TOKEN_FILE_RECALL in env
        )
        binding_name = TOKEN_FILE_RECALL if from_file else RECALL_TOKEN_KEY
        raise NightlyError(exc.code + ":" + binding_name) from None
    if recall_binding is None:
        raise NightlyError("recall-binding-unset:" + RECALL_TOKEN_KEY)
    recall = _call_fetch(fetch, project, "/", recall_binding, RECALL_KEYS)
    linear = _call_fetch(
        fetch, linear_project, "/linear", read_file(Path(linear_file)), LINEAR_KEYS
    )
    missing = [name for name in RECALL_KEYS if not recall.get(name)]
    if missing:
        raise NightlyError("missing:" + ",".join(missing))
    pairs = []
    for seat in ("BF_ORACLE", "GB_ORACLE"):
        if linear.get(f"LINEAR_{seat}_CLIENT_ID") and linear.get(f"LINEAR_{seat}_CLIENT_SECRET"):
            pairs.append(seat)
    if not pairs:
        raise NightlyError("missing:linear-seat-pair")
    loaded = {**recall, **{key: value for key, value in linear.items() if value}}
    loaded.update(_zulip_credentials(env, read_file, fetch))
    return loaded


def _zulip_credentials(
    env: dict, read_file: Callable[[Path], str], fetch: Callable
) -> dict[str, str]:
    path_name = (env.get(TOKEN_FILE_ZULIP) or "").strip()
    if not path_name:
        return {}
    project = (env.get("FLEET_RAG_ZULIP_INFISICAL_PROJECT") or "").strip()
    if not project:
        raise NightlyError("missing:FLEET_RAG_ZULIP_INFISICAL_PROJECT")
    folder = (
        env.get("FLEET_RAG_ZULIP_INFISICAL_PATH") or "/fleet-rag-nightly"
    ).strip() or "/fleet-rag-nightly"
    site_name = (env.get("FLEET_RAG_ZULIP_SITE_NAME") or "ZULIP_SITE").strip()
    email_name = (env.get("FLEET_RAG_ZULIP_EMAIL_NAME") or "ZULIP_EMAIL").strip()
    key_name = (env.get("FLEET_RAG_ZULIP_API_KEY_NAME") or "ZULIP_API_KEY").strip()
    found = _call_fetch(
        fetch, project, folder, read_file(Path(path_name)), (site_name, email_name, key_name)
    )
    mapped = {
        "ZULIP_SITE": found.get(site_name, ""),
        "ZULIP_EMAIL": found.get(email_name, ""),
        "ZULIP_API_KEY": found.get(key_name, ""),
    }
    if not all(mapped.values()):
        raise NightlyError("missing:zulip")
    return mapped


def _public(text: str) -> str:
    if not text:
        return ""
    if scan_secrets(text):
        return "withheld"
    return text[:500]


def summary_path(env: dict) -> Path:
    raw = (env.get("FLEET_RAG_NIGHTLY_SUMMARY") or "").strip()
    if raw:
        return Path(raw)
    home = Path(env.get("HOME") or str(Path.home()))
    name = "last-incremental.json" if mode(env) == "incremental" else "last.json"
    return home / ".local" / "state" / "fleet-rag-nightly" / name


def write_summary(path: Path, summary: dict) -> None:
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _mirror_alert_reason(summary: dict) -> str | None:
    mirror = summary.get("mirror") or {}
    reason = (mirror.get("reason") or "").strip()
    if not reason or reason == "fresh" or mirror.get("fresh"):
        return None
    return reason


def alert_fingerprint(summary: dict) -> str:
    """Stable identity for the same failure across consecutive nights."""
    pieces: list[str] = []
    sync_exit = summary.get("code_sync_exit")
    if sync_exit not in (None, 0):
        pieces.append(f"sync={sync_exit}")
    if summary.get("ok") is False:
        pieces.append("ok=0")
    for trip in sorted(
        (summary.get("guard_trips") or []),
        key=lambda item: (str(item.get("source") or ""), str(item.get("reason") or "")),
    ):
        pieces.append(f"guard:{trip.get('source')}:{trip.get('reason')}")
    mirror_reason = _mirror_alert_reason(summary)
    if mirror_reason:
        pieces.append(f"mirror:{mirror_reason}")
    errors = [item for item in (summary.get("errors") or []) if item and item != "withheld"]
    if errors:
        pieces.append("errors:" + ",".join(sorted(errors)))
    return "|".join(pieces)


def alert_text(summary: dict, tag: str, host: str, *, streak: int = 1) -> str:
    if streak > 1:
        return (
            f"{tag}\n\n"
            + GAP.join(
                [
                    f"Fleet RAG nightly ingest on {host} is still failing, night {streak}.",
                    "The condition matches the previous night.",
                ]
            )
            + "\n"
        )
    if summary.get("ok"):
        lead = f"Fleet RAG nightly ingest on {host} tripped a prune guard."
    else:
        lead = f"Fleet RAG nightly ingest on {host} failed."
    parts = [lead]
    trips = summary.get("guard_trips") or []
    if trips:
        parts.append(f"{len(trips)} prune guard(s) tripped.")
    mirror_reason = _mirror_alert_reason(summary)
    if mirror_reason:
        parts.append(
            f"skill, memory, and apple-note ingest and prune skipped; mirror is {mirror_reason}."
        )
    sync_exit = summary.get("code_sync_exit")
    if sync_exit not in (None, 0):
        parts.append(f"code-main-sync exited {sync_exit}.")
    errors = summary.get("errors") or []
    if errors:
        parts.append(f"{len(errors)} ingest error(s).")
    lines = [tag, "", GAP.join(parts), ""]
    for item in errors:
        lines.append(f"- {item}")
    for trip in summary.get("guard_trips") or []:
        source = trip.get("source") or "ingest"
        reason = trip.get("reason") or "guard"
        lines.append(f"- `{source}`: {reason}")
    if mirror_reason and not any(trip.get("source") == "mirror" for trip in trips):
        lines.append(f"- `mirror`: {mirror_reason}")
    return "\n".join(lines).rstrip() + "\n"


def _read_previous_summary(path: Path) -> dict:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _inherit_alert_state(summary: dict, store_path: Path | None) -> None:
    """Keep the last posted streak when tonight did not deliver an alert."""
    if store_path is None:
        summary.pop("alert_fingerprint", None)
        summary.pop("alert_streak", None)
        return
    previous = _read_previous_summary(store_path)
    summary["alert_fingerprint"] = (previous.get("alert_fingerprint") or "").strip()
    try:
        summary["alert_streak"] = int(previous.get("alert_streak") or 0)
    except (TypeError, ValueError):
        summary["alert_streak"] = 0


def zulip_post(site: str, email: str, api_key: str, fields: dict[str, str]) -> None:
    """POST one Zulip message.  Same https-only shape as code-main-sync."""
    parsed = urllib.parse.urlsplit(site.strip().rstrip("/"))
    if parsed.scheme != "https" or not parsed.netloc:
        raise NightlyError("zulip-site")
    auth = base64.b64encode(f"{email}:{api_key}".encode()).decode()
    req = urllib.request.Request(
        f"{parsed.scheme}://{parsed.netloc}/api/v1/messages",
        data=urllib.parse.urlencode(fields).encode(),
        headers={
            "Authorization": f"Basic {auth}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(req, timeout=20) as resp:
        if resp.status != 200:
            raise NightlyError("zulip-http")


def _should_alert(summary: dict) -> bool:
    if not summary.get("ran") or summary.get("mode") == "incremental":
        return False
    if summary.get("ok") is False:
        return True
    if summary.get("guard_trips"):
        return True
    return _mirror_alert_reason(summary) is not None


def send_alert(
    summary: dict,
    env: dict,
    *,
    post: Callable | None = None,
    store_path: Path | None = None,
) -> str:
    """Post when the run failed or a guard tripped.  Returns a short status word."""
    if not _should_alert(summary):
        summary["alert_fingerprint"] = ""
        summary["alert_streak"] = 0
        return "quiet"
    site = (env.get("ZULIP_SITE") or "").strip()
    email = (env.get("ZULIP_EMAIL") or "").strip()
    api_key = (env.get("ZULIP_API_KEY") or "").strip()
    fingerprint = alert_fingerprint(summary)
    streak = 1
    if store_path is not None:
        previous = _read_previous_summary(store_path)
        prev_fp = (previous.get("alert_fingerprint") or "").strip()
        if fingerprint and fingerprint == prev_fp:
            try:
                streak = int(previous.get("alert_streak") or 0) + 1
            except (TypeError, ValueError):
                streak = 2
    if not (site and email and api_key):
        _inherit_alert_state(summary, store_path)
        return "unconfigured"
    host = os.uname().nodename
    tag = env.get("FLEET_RAG_ALERT_TAG") or ALERT_TAG
    body = alert_text(summary, tag, host, streak=streak)
    if scan_secrets(body):
        body = (
            (env.get("FLEET_RAG_ALERT_TAG") or ALERT_TAG)
            + "\n\n"
            + GAP.join(
                [
                    f"Fleet RAG nightly ingest on {host} failed.",
                    "The detail was withheld.",
                ]
            )
            + "\n"
        )
    fields = {
        "type": "stream",
        "to": env.get("FLEET_RAG_ALERT_STREAM") or ALERT_STREAM,
        "topic": env.get("FLEET_RAG_ALERT_TOPIC") or ALERT_TOPIC,
        "content": body,
    }
    try:
        (post or zulip_post)(site, email, api_key, fields)
    except Exception as exc:  # noqa: BLE001 - alerting must not hide the ingest result
        sys.stderr.write(f"alert: Zulip post failed ({type(exc).__name__})\n")
        _inherit_alert_state(summary, store_path)
        return "failed"
    summary["alert_fingerprint"] = fingerprint
    summary["alert_streak"] = streak
    sys.stderr.write("alert: posted\n")
    return "posted"


# Set by fleet-rag-nightly.service.  While it is 1 the process never starts the unit:
# systemd already ordered that with Wants= and After=, and a User= service cannot.
SYNC_BY_UNIT_ENV = "FLEET_RAG_CODE_SYNC_BY_UNIT"
# Opt-in for a host that has a one-unit start grant.  Unset, only euid 0 may start.
SYNC_START_ENV = "FLEET_RAG_CODE_SYNC_START"
# Optional JSON stamp code-main-sync writes.  systemctl show is the signal that needs no file.
SYNC_STATE_ENV = "FLEET_CODE_SYNC_STATE"
SYNC_UNIT = "code-main-sync.service"
SYNC_BUSY = 2
# systemctl show did not answer.  Distinct from 1, which is a real failed or stale run.
SYNC_UNKNOWN = 3
SYNC_BUSY_STATES = frozenset({"active", "activating", "deactivating", "reloading"})
SYNC_MAX_AGE_S = 3600  # a success older than this is not this night's checkout
SYNC_WAIT_S = 1800
SYNC_POLL_S = 2
# systemctl start as an unprivileged user.  The sync program itself did not exit.
_START_DENIED = (
    "access denied",
    "interactive authentication required",
    "permission denied",
    "not authorized",
)


def _show_unit(
    show: Callable[[list[str]], str] | None,
) -> str:
    argv = [
        "systemctl",
        "show",
        SYNC_UNIT,
        "--property=ActiveState,Result,ExecMainStatus,ExecMainStartTimestampMonotonic",
    ]
    if show is not None:
        return show(argv)
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
    return proc.stdout or ""


def unit_sync_result(
    show: Callable[[list[str]], str] | None = None,
    now_monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """0 when code-main-sync's last run succeeded and started within the last hour.

    2 when that unit is still running, so the caller waits and reads again.  3 when
    the read did not include Result.  systemd keeps Result from the previous run, and
    a running oneshot must not be treated as finished.  The start time is
    CLOCK_MONOTONIC in microseconds, the clock behind time.monotonic() on Linux.
    Read-only.  A missing answer is not a failed sync, and a failed or stale Result is.
    """
    try:
        out = _show_unit(show)
    except subprocess.TimeoutExpired:
        return 124
    except OSError:
        return 127
    props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    if props.get("ActiveState", "").strip() in SYNC_BUSY_STATES:
        return SYNC_BUSY
    if "Result" not in props:
        return SYNC_UNKNOWN
    if props.get("Result", "").strip() != "success":
        return 1
    if props.get("ExecMainStatus", "").strip() != "0":
        return 1
    try:
        started_us = int(props.get("ExecMainStartTimestampMonotonic", "").strip())
    except ValueError:
        return 1
    age_s = now_monotonic() - started_us / 1_000_000
    if started_us <= 0 or age_s < 0 or age_s > SYNC_MAX_AGE_S:
        return 1
    return 0


def stamp_is_fresh(
    data: object,
    now: float,
    *,
    mode: int,
    uid: int,
    euid: int,
    symlink: bool,
) -> bool:
    """A sync stamp the nightly did not write and cannot rewrite."""
    if symlink or mode & 0o022:
        return False
    if euid != 0 and uid == euid:
        return False
    if not isinstance(data, dict) or data.get("ok") is not True or data.get("exit") != 0:
        return False
    try:
        at = float(data["at"])
    except (KeyError, TypeError, ValueError):
        return False
    age = now - at
    return not (age < 0 or age > SYNC_MAX_AGE_S)


def state_sync_result(
    env: dict,
    now: float,
    *,
    euid: int | None = None,
) -> int:
    """0 when FLEET_CODE_SYNC_STATE names a fresh successful stamp.  1 otherwise."""
    raw = (env.get(SYNC_STATE_ENV) or "").strip()
    if not raw:
        return 1
    path = Path(raw)
    try:
        if path.is_symlink() or not path.is_file():
            return 1
        info = path.stat()
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return 1
    uid = os.geteuid() if euid is None else euid
    if stamp_is_fresh(data, now, mode=info.st_mode, uid=info.st_uid, euid=uid, symlink=False):
        return 0
    return 1


def start_was_denied(text: str) -> bool:
    folded = text.casefold()
    return any(marker in folded for marker in _START_DENIED)


def may_start_sync(env: dict, euid: int) -> bool:
    """systemctl start is allowed for root, or when the host sets the opt-in.

    FLEET_RAG_CODE_SYNC_BY_UNIT=1 wins: the unit ordered the sync, and the process
    must not start it.  The service account is not root and does not get the opt-in,
    so it never calls start.
    """
    if (env.get(SYNC_BY_UNIT_ENV) or "").strip() == "1":
        return False
    if (env.get(SYNC_START_ENV) or "").strip() == "1":
        return True
    return euid == 0


def invoke_start(start: Callable[[list[str]], tuple[int, str]] | None = None) -> tuple[int, str]:
    argv = ["systemctl", "start", "--wait", SYNC_UNIT]
    if start is not None:
        return start(argv)
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=SYNC_WAIT_S, check=False
        )
    except subprocess.TimeoutExpired:
        return 124, ""
    except OSError:
        return 127, ""
    return proc.returncode, f"{proc.stderr or ''}\n{proc.stdout or ''}"


def code_sync(
    runner: Callable[[], int] | None = None,
    env: dict | None = None,
    *,
    show: Callable[[list[str]], str] | None = None,
    start: Callable[[list[str]], tuple[int, str]] | None = None,
    sleep: Callable[[float], None] | None = None,
    monotonic: Callable[[], float] | None = None,
    now: Callable[[], float] | None = None,
    euid: int | None = None,
) -> int:
    """0 when a recent code-main-sync succeeded.  The service user only reads.

    A running unit is polled with systemctl show until it finishes.  A start is
    attempted only when that read and the optional stamp are both stale and
    may_start_sync is true.  Access denied is not a successful trigger: the read
    is tried once more, and a still-stale result is exit 1.
    """
    if runner is not None:
        return runner()
    settings = env or {}
    clock = monotonic or time.monotonic
    pause = sleep or time.sleep
    wall = now or time.time
    uid = os.geteuid() if euid is None else euid
    deadline = clock() + SYNC_WAIT_S
    while True:
        result = unit_sync_result(show, clock)
        if result == 0:
            return 0
        if result != SYNC_BUSY:
            break
        if clock() >= deadline:
            return 1
        before = clock()
        pause(SYNC_POLL_S)
        if clock() <= before:
            return 1
    # A Result of failure or a stale success is final.  The stamp covers only a read
    # that did not answer, so an older ok file cannot hide a sync that just failed.
    if result != 1 and state_sync_result(settings, wall(), euid=uid) == 0:
        return 0
    if not may_start_sync(settings, uid):
        return 1 if result in (SYNC_UNKNOWN, SYNC_BUSY) else result
    code, output = invoke_start(start)
    if code == 0:
        return 0
    if start_was_denied(output):
        sys.stderr.write("code-main-sync: start denied\n")
        reread = unit_sync_result(show, clock)
        if reread == 0:
            return 0
        if reread != 1 and state_sync_result(settings, wall(), euid=uid) == 0:
            return 0
        return 1
    return code


def ingest_argv(run_mode: str) -> list[str]:
    return list(INCREMENTAL_ARGV if run_mode == "incremental" else INGEST_ARGV)


def run_ingest(argv: list[str] | None = None) -> tuple[int, dict]:
    buf = io.StringIO()
    err = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            code = ingest.main(list(INGEST_ARGV if argv is None else argv))
    except Exception as exc:  # noqa: BLE001 - the summary records the type only
        return 1, {"ok": False, "errors": [type(exc).__name__], "guard_trips": [], "warnings": []}
    text = buf.getvalue().strip()
    report: dict = {}
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            report = parsed
    if not report:
        report = {"ok": code == 0, "errors": [], "guard_trips": [], "warnings": []}
    report.setdefault("errors", [])
    report.setdefault("guard_trips", [])
    report.setdefault("warnings", [])
    if code != 0 and report.get("ok") is not False and not report["errors"]:
        report["ok"] = False
        report["errors"] = [f"ingest-exit-{code}"]
    return code, report


def linear_monitor(report: dict) -> dict:
    """Project same-run facts without copying the receipt, issue data, or warnings."""
    value = {"result": "unknown"}
    receipt = report.get("linear_read_receipt")
    if report.get("dry_run") is not False or not isinstance(receipt, dict):
        return value
    read_ok = receipt.get("source_ok")
    if read_ok is False:
        value["result"] = "failed"
    seat = receipt.get("observed_seat")
    if seat in ("BF-ORACLE", "GB-ORACLE"):
        value["observedSeat"] = seat
        if read_ok is True:
            value["result"] = "ok"
    return value


def finish_monitor(summary: dict) -> None:
    summary["linearIngest"].update(
        {
            "finishedAt": int(time.time()),
            "nightlyResult": (
                ("ok" if summary["ok"] else "failed") if summary["ran"] else "not_run"
            ),
        }
    )


def _base(enabled_flag: bool, run_mode: str = "nightly") -> dict:
    sources = INCREMENTAL_SOURCES if run_mode == "incremental" else INGEST_SOURCES
    return {
        "mode": run_mode,
        "enabled": enabled_flag,
        "ran": False,
        "ok": True,
        "code_sync_exit": None,
        "ingest_exit": None,
        "errors": [],
        "warnings": [],
        "guard_trips": [],
        "sources": list(sources),
        "linearIngest": {"schemaVersion": 1, "result": "not_run"},
        "mirror": None,
        "mirror_stale": None,
        "alert": "quiet",
    }


def _apply(updates: dict[str, str]) -> dict[str, str | None]:
    saved: dict[str, str | None] = {}
    for key, value in updates.items():
        saved[key] = os.environ.get(key)
        os.environ[key] = value
    return saved


def _restore(saved: dict[str, str | None]) -> None:
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def execute(
    env: dict,
    *,
    read_file: Callable[[Path], str] | None = None,
    fetch: Callable | None = None,
    sync: Callable[[], int] | None = None,
    ingest_runner: Callable[[], tuple[int, dict]] | None = None,
    post: Callable | None = None,
    now: float | None = None,
) -> dict:
    """One nightly attempt.  ``env`` is the job's configuration, not os.environ."""
    run_mode = mode(env)
    summary = _base(enabled(env), run_mode if run_mode in MODES else "nightly")
    if not summary["enabled"]:
        summary["alert"] = "quiet"
        return summary
    if run_mode not in MODES:
        summary["ran"] = True
        summary["ok"] = False
        summary["errors"] = ["mode-invalid:" + _public(run_mode)[:40]]
        return summary
    blocked = machine_identity_name(env)
    if blocked:
        summary["ran"] = True
        summary["ok"] = False
        summary["errors"] = ["machine-identity:" + blocked]
        alert_env = dict(env)
        try:
            alert_env.update(_zulip_credentials(env, read_file or read_token_file, fetch or _fetch))
        except NightlyError:
            pass
        state_path = summary_path(env)
        summary["alert"] = send_alert(summary, alert_env, post=post, store_path=state_path)
        return summary
    home = Path(env.get("HOME") or str(Path.home()))
    lock_path = Path(
        (env.get("FLEET_RAG_NIGHTLY_LOCK") or "").strip()
        or (home / ".local" / "state" / "fleet-rag-nightly" / "nightly.lock")
    )
    lock_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        summary["warnings"] = ["lock-busy"]
        return summary
    try:
        return _locked(
            summary,
            env,
            read_file=read_file or read_token_file,
            fetch=fetch or _fetch,
            sync=sync,
            ingest_runner=ingest_runner or (lambda: run_ingest(ingest_argv(run_mode))),
            post=post,
            now=time.time() if now is None else now,
        )
    finally:
        os.close(fd)


def _locked(summary, env, *, read_file, fetch, sync, ingest_runner, post, now) -> dict:
    summary["ran"] = True
    try:
        loaded = load_credentials(env, read_file=read_file, fetch=fetch)
    except NightlyError as exc:
        summary["ok"] = False
        summary["errors"] = [_public(exc.reason)]
        state_path = summary_path(env)
        summary["alert"] = send_alert(summary, env, post=post, store_path=state_path)
        return summary
    except FleetRagError as exc:
        summary["ok"] = False
        summary["errors"] = [_public(str(exc))]
        state_path = summary_path(env)
        summary["alert"] = send_alert(summary, env, post=post, store_path=state_path)
        return summary
    sync_exit = code_sync(sync, env)
    summary["code_sync_exit"] = sync_exit
    if sync_exit != 0:
        summary["ok"] = False
        summary["errors"] = [f"code-main-sync-exit-{sync_exit}"]
        state_path = summary_path(env)
        summary["alert"] = send_alert(summary, {**env, **loaded}, post=post, store_path=state_path)
        return summary
    incremental = summary.get("mode") == "incremental"
    mirror_env = (env.get(mirror.MIRROR_ENV) or "").strip()
    updates = dict(loaded)
    max_age = mirror.max_age_s(env)
    if incremental:
        # Linear and doc only:  the mirror-backed sources wait for the nightly run.
        summary["mirror"] = None
    elif not mirror_env:
        unconfigured = summary_path(env).parent / "mirror-unconfigured"
        updates[mirror.MIRROR_ENV] = str(unconfigured)
        summary["guard_trips"] = [{"source": "mirror", "reason": "unconfigured"}]
        summary["mirror"] = {"fresh": False, "reason": "unconfigured"}
        summary["mirror_stale"] = {
            "age_s": None,
            "reason": "unconfigured",
            "marker": str(unconfigured / mirror.COMPLETE_NAME),
            "max_age_s": max_age,
        }
    else:
        root = Path(mirror_env)
        status = mirror.mirror_status(root, now, max_age)
        summary["mirror"] = {"fresh": status.fresh, "reason": status.reason, "at": status.at}
        summary["mirror_stale"] = mirror.stale_record(root, now, max_age)
        if not status.fresh:
            summary["guard_trips"] = [{"source": "mirror", "reason": status.reason}]
    age_raw = (env.get("FLEET_RAG_MIRROR_MAX_AGE_S") or "").strip()
    if age_raw:
        updates["FLEET_RAG_MIRROR_MAX_AGE_S"] = age_raw
    updates["FLEET_RAG_REQUIRE_CODE_ROOT"] = "1"
    saved = _apply(updates)
    try:
        try:
            code, report = ingest_runner()
        except Exception as exc:  # noqa: BLE001 - the summary records the type only
            code, report = (
                1,
                {
                    "ok": False,
                    "errors": [type(exc).__name__],
                    "guard_trips": [],
                    "warnings": [],
                },
            )
    finally:
        _restore(saved)
    summary["ingest_exit"] = code
    summary["linearIngest"].update(linear_monitor(report))
    errors = [_public(str(item)) for item in (report.get("errors") or [])]
    trips = []
    for trip in report.get("guard_trips") or []:
        if isinstance(trip, dict):
            trips.append(
                {
                    "source": _public(str(trip.get("source") or "")),
                    "reason": _public(str(trip.get("reason") or "")),
                }
            )
    if summary["guard_trips"]:
        trips = list(summary["guard_trips"]) + trips
    summary["errors"] = [item for item in errors if item]
    summary["warnings"] = [_public(str(item)) for item in (report.get("warnings") or [])]
    summary["guard_trips"] = trips
    per_source = report.get("per_source")
    if isinstance(per_source, dict):
        summary["per_source"] = {
            str(name): {
                key: int(stats.get(key) or 0)
                for key in STAT_KEYS
                if isinstance(stats.get(key), (int, float))
            }
            for name, stats in per_source.items()
            if isinstance(stats, dict)
        }
    if isinstance(report.get("wall_s"), (int, float)):
        summary["ingest_wall_s"] = report["wall_s"]
    snap = report.get("qdrant_prune_snapshot")
    if isinstance(snap, dict):
        summary["qdrant_snapshot"] = {
            "name": _public(str(snap.get("name") or "")),
            "collection": _public(str(snap.get("collection") or "")),
        }
        if snap.get("path"):
            summary["qdrant_snapshot"]["path"] = _public(str(snap["path"]))
    summary["ok"] = bool(report.get("ok")) and code == 0 and sync_exit == 0
    reported = report.get("mirror_stale") if isinstance(report, dict) else None
    if summary.get("mirror_stale") is None and isinstance(reported, dict):
        summary["mirror_stale"] = reported
    # A guard trip keeps ok as the ingest reported it.  A missing or stale
    # mirror still runs the other sources.  The alert fires because
    # guard_trips is non-empty.
    if not summary["ok"] and not summary["errors"]:
        summary["errors"] = [f"ingest-exit-{code}"]
    alert_env = {**env, **loaded}
    state_path = summary_path(env)
    summary["alert"] = send_alert(summary, alert_env, post=post, store_path=state_path)
    return summary


def main(argv: list[str] | None = None) -> int:
    del argv
    env = dict(os.environ)
    path = summary_path(env)
    held: dict = {"summary": _base(enabled(env), mode(env) if mode(env) in MODES else "nightly")}

    def _on_term(signum, frame) -> None:
        del signum, frame
        stopped = held["summary"]
        stopped["ran"] = True
        stopped["ok"] = False
        stopped["errors"] = ["stopped"]
        _inherit_alert_state(stopped, path)
        try:
            finish_monitor(stopped)
            write_summary(path, stopped)
        except OSError as exc:
            sys.stderr.write(f"nightly: summary ({type(exc).__name__})\n")
        raise SystemExit(1)

    signal.signal(signal.SIGTERM, _on_term)
    summary = execute(env)
    held["summary"] = summary
    if summary.get("warnings") == ["lock-busy"]:
        _inherit_alert_state(summary, path)
    try:
        finish_monitor(summary)
        write_summary(path, summary)
    except OSError as exc:
        sys.stderr.write(f"nightly: summary ({type(exc).__name__})\n")
    if not summary["enabled"] or summary.get("warnings") == ["lock-busy"]:
        return 0
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
