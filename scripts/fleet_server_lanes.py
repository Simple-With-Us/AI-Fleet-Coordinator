#!/usr/bin/env python3
"""Collect the server's task lanes into ``server-lanes.json`` for Muster.

Runs on the server (typically from ``fleet-server-status.py`` on its 15-minute
systemd user timer) and writes ``~/.local/state/fleet-tools/server-lanes.json``
(mode 0600, written atomically).  ``fleet-tools-doctor.py`` carries that file
to the Mac's ``~/.local/state/fleet-tools/server-lanes.json``, where Muster's
Apps & Work panel reads it beside the Mac's live ``fleet-view status`` lanes.

Privacy and size bounds:
- Every lane's server filesystem ``path`` is stripped (set to ``None``) before
  serialization so server paths never leave the server.
- Output is capped at ``MAX_LANES`` rows and ``MAX_REPORT_BYTES`` (512 KiB) so
  it always rides comfortably inside the doctor's remote payload limit.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import secrets
import sys
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from fleet_view import collectors

TOOL = "fleet-server-lanes"
SCHEMA_VERSION = 1
HOST = "server"
MAX_LANES = 1000
MAX_REPORT_BYTES = 512 * 1024
REPORT_RELATIVE = ".local/state/fleet-tools/server-lanes.json"


def default_lanes_root(home: Path | None = None) -> Path:
    from_env = os.environ.get("FLEET_LANES_ROOT", "").strip()
    if from_env:
        return Path(from_env)
    return (home or Path.home()) / "apps" / "lanes"


def default_registry_path(code_root: Path | None = None) -> Path:
    if code_root is not None:
        candidate = code_root / "fleet-apps.json"
        if candidate.is_file():
            return candidate
    return SCRIPTS_DIR.parent / "fleet-apps.json"


def _load_seat_index(registry_path: Path) -> collectors.SeatIndex:
    data = json.loads(registry_path.read_text(encoding="utf-8"))
    seats = data.get("seats") or []
    return collectors.SeatIndex(seats, data.get("seatApps"))


def _lane_sort_key(item: dict) -> tuple:
    # Readable lanes first, then newest commit (non-negative lastCommitSeconds ascending),
    # then repo/lane name for deterministic truncation.
    unreadable = 0 if item.get("state") == "OK" else 1
    age = item.get("lastCommitSeconds")
    sort_age = age if isinstance(age, int) and age >= 0 else 10**12
    return (unreadable, sort_age, str(item.get("repo") or ""), str(item.get("lane") or ""))


def _sanitize_item(raw) -> dict:
    if is_dataclass(raw):
        item = asdict(raw)
    else:
        item = dict(raw)
    item["host"] = HOST
    item["path"] = None
    return item


def _json_size(doc: dict) -> int:
    return len(json.dumps(doc, indent=2).encode("utf-8"))


def collect_server_lanes(
    *,
    lanes_root: Path | None = None,
    registry_path: Path | None = None,
    home: Path | None = None,
    code_root: Path | None = None,
    now: datetime | None = None,
    runner: collectors.Runner | None = None,
    max_lanes: int = MAX_LANES,
    max_bytes: int = MAX_REPORT_BYTES,
) -> dict:
    """Collect server task lanes in a privacy-preserving, bounded envelope."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    generated_at = current.strftime("%Y-%m-%dT%H:%M:%SZ")
    root = lanes_root or default_lanes_root(home)
    reg_path = registry_path or default_registry_path(code_root)

    try:
        index = _load_seat_index(reg_path)
    except (OSError, ValueError) as exc:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "tool": TOOL,
            "host": HOST,
            "generatedAt": generated_at,
            "truncated": False,
            "totalLanes": 0,
            "lanes": {
                "state": "UNKNOWN",
                "reason": "fleet-apps.json unreadable: %s" % exc,
                "items": [],
            },
        }

    section = collectors.collect_lanes(
        root,
        index,
        runner or collectors.make_runner(),
        current,
        host=HOST,
    )
    items = [_sanitize_item(item) for item in section.items]
    total_lanes = len(items)
    truncated = False

    if len(items) > max_lanes:
        items.sort(key=_lane_sort_key)
        items = items[:max_lanes]
        truncated = True

    doc = {
        "schemaVersion": SCHEMA_VERSION,
        "tool": TOOL,
        "host": HOST,
        "generatedAt": generated_at,
        "truncated": truncated,
        "totalLanes": total_lanes,
        "lanes": {
            "state": section.state,
            "reason": section.reason,
            "items": items,
        },
    }

    if _json_size(doc) > max_bytes and items:
        if not truncated:
            items.sort(key=_lane_sort_key)
        lo, hi = 0, len(items)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            doc["lanes"]["items"] = items[:mid]
            doc["truncated"] = mid < total_lanes
            if _json_size(doc) <= max_bytes:
                lo = mid
            else:
                hi = mid - 1
        doc["lanes"]["items"] = items[:lo]
        doc["truncated"] = lo < total_lanes
        truncated = bool(doc["truncated"])

    if truncated and doc["lanes"]["state"] == "OK":
        kept = len(doc["lanes"]["items"])
        doc["lanes"]["reason"] = "%s (showing %d of %d)" % (
            section.reason,
            kept,
            total_lanes,
        )

    return doc


def write_report(path: Path, document: dict) -> None:
    """Atomically write ``document`` with mode 0600, refusing symlinks."""
    if path.parent.is_symlink():
        raise OSError("the report's folder is a symlink;  refusing to write")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        folder = os.open(str(path.parent), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            raise OSError("the report's folder is a symlink;  refusing to write") from error
        raise
    try:
        temporary = ".server-lanes.%d.%s.tmp" % (os.getpid(), secrets.token_hex(8))
        handle = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder
        )
        try:
            os.fchmod(handle, 0o600)
            with os.fdopen(handle, "w") as output:
                json.dump(document, output, indent=2, sort_keys=False)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path.name, src_dir_fd=folder, dst_dir_fd=folder)
        except BaseException:
            try:
                os.unlink(temporary, dir_fd=folder)
            except OSError:
                pass
            raise
        os.fsync(folder)
    finally:
        os.close(folder)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Write the fleet server lanes report that Muster reads.",
    )
    parser.add_argument(
        "--home",
        type=Path,
        default=Path.home(),
        help="home directory for default lanes/output paths",
    )
    parser.add_argument(
        "--lanes-root",
        type=Path,
        default=None,
        help="server lanes folder (default: $FLEET_LANES_ROOT, else <home>/apps/lanes)",
    )
    parser.add_argument(
        "--registry",
        type=Path,
        default=None,
        help="path to fleet-apps.json (default: repo root)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="where to write the report (default: <home>/.local/state/fleet-tools/server-lanes.json)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the report to stdout and write nothing",
    )
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    output = args.output or (args.home / REPORT_RELATIVE)
    document = collect_server_lanes(
        lanes_root=args.lanes_root,
        registry_path=args.registry,
        home=args.home,
    )
    if args.dry_run:
        json.dump(document, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0
    write_report(output, document)
    print(
        "wrote %s (%s, %d lanes)"
        % (output, document["lanes"]["state"], len(document["lanes"]["items"]))
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
