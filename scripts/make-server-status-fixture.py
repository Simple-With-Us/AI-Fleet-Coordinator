#!/usr/bin/env python3
"""make-server-status-fixture:  turn a real fleet-server-status report into a Muster test fixture.

  python3 scripts/fleet-server-status.py --dry-run --code-root PATH > report.json
  python3 scripts/make-server-status-fixture.py report.json \\
      muster/MusterTests/Fixtures/server_status_live_shape.json

The fixture keeps what a test needs from the real report:  how many rows there are,  the words
the collector uses,  how its times are spelled,  which fields each row carries,  and how the
rows relate to each other (two rows of one application still share a uuid).  It keeps nothing
that names the server:  the host,  every uuid,  resource,  container,  image,  service,  unit,
process,  owner,  checkout and path are replaced with stable made-up tokens,  and descriptions
are dropped.  Times are kept because their spelling is under test.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# File names that say nothing about the server,  and that the collector treats by name.
GENERIC_FILE_NAMES = (
    "AGENTS.md",
    "CLAUDE.md",
    "README.md",
    "INFISICAL.md",
    "project.yml",
    "package.json",
)
STAND_IN_MACHINE = "example-server"

# Every section a report may carry,  and what it must be.  The sanitizer copies what it is not
# told to replace,  so a section or a row field it has not been told about could carry a real
# name into a committed file:  such a report is refused rather than sanitized in part.
REPORT_SECTIONS = {
    "schemaVersion": int,
    "tool": str,
    "generatedAt": str,
    "host": str,
    "hostRole": str,
    "coolify": list,
    "applications": list,
    "processes": list,
    "processSampleSeconds": (int, float),
    "files": list,
    "filesSummary": dict,
    "removedCheckouts": list,
    "services": list,
    "failedUnits": list,
    "hostMetrics": dict,
    "resourcePolicy": dict,
    "collection": dict,
    "hostConfig": list,
    "coolifySettings": dict,
}
# The fields the settings section may carry:  the collector writes a closed set,
# and a field this script has not been told about is refused like any other.
COOLIFY_SETTINGS_FIELDS = (
    "server",
    "uuid",
    "concurrentBuilds",
    "expectedConcurrentBuilds",
    "concurrentBuildsDrift",
    "deploymentQueueLimit",
    "dockerCleanupThreshold",
    "diskUsageNotificationThreshold",
    "dynamicTimeout",
)
REQUIRED_SECTIONS = ("schemaVersion", "tool", "host", "coolify", "processes", "files")
# The fields each row may carry.  The ones that hold a string to replace are named on their own.
ROW_FIELDS = {
    "coolify": (
        "uuid",
        "uuidSource",
        "name",
        "type",
        "status",
        "container",
        "service",
        "image",
        "updatedAt",
        "absentSince",
        "health",
        "restartCount",
        "restartPolicy",
        "exitCode",
        "oomKilled",
        "cpuPercent",
        "memoryBytes",
        "actions",
        "redeployBlockedReason",
    ),
    "applications": ("uuid", "name", "containers", "services"),
    "processes": ("pid", "owner", "name", "cpuPercent", "memoryBytes", "belongsTo"),
    "files": (
        "path",
        "bytes",
        "modifiedAt",
        "sha256",
        "drift",
        "missingSince",
        "changedAt",
        "intent",
        "intentReason",
    ),
    "hostConfig": (
        "kind",
        "path",
        "unit",
        "scope",
        "state",
        "bytes",
        "modifiedAt",
        "sha256",
        "changedAt",
        "source",
        "matchesSource",
    ),
    "removedCheckouts": ("repo", "files", "noticedAt"),
    "services": (
        "unit",
        "scope",
        "description",
        "activeState",
        "subState",
        "since",
        "enabled",
        "controllable",
        "actions",
        "watched",
        "selfObserved",
        "job",
        "jobRunning",
        "lastRunAt",
        "lastResult",
        "lastExitCode",
        "lastFinishedAt",
        "nextRunAt",
        "role",
        "stopConsequence",
    ),
    "failedUnits": ("unit", "scope", "description", "since", "result", "exitCode"),
}
STRING_FIELDS = {
    "coolify": ("uuid", "name", "service", "container", "image"),
    "applications": ("uuid", "name"),
    "processes": ("owner", "name", "belongsTo"),
    "files": ("path",),
    "removedCheckouts": ("repo",),
    "services": ("unit", "job", "description"),
    "failedUnits": ("unit", "description"),
    "hostConfig": ("kind", "path", "unit", "scope", "state", "source"),
}


def require_strings(value, path):
    """Refuse anything but a list of strings at `path`."""
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError("%s must be a list of strings" % path)


def validate_rows(section, rows):
    """Refuse a row that is not an object,  or that carries a field this script does not know."""
    for index, row in enumerate(rows):
        where = "%s[%d]" % (section, index)
        if not isinstance(row, dict):
            raise ValueError("%s must be an object" % where)
        for field in sorted(set(row) - set(ROW_FIELDS[section])):
            raise ValueError("%s.%s is not a field this script knows" % (where, field))
        for field in STRING_FIELDS[section]:
            if field in row and not isinstance(row[field], str):
                raise ValueError("%s.%s must be a string" % (where, field))
        if "services" in row and section == "applications":
            require_strings(row["services"], where + ".services")


def validate_report(report):
    """Refuse a report whose shape is not the collector's,  naming the path that is wrong.

    This runs before anything reads the report,  so a report that fails is never sanitized in
    part and never written.
    """
    if not isinstance(report, dict):
        raise ValueError("the report must be an object")
    for section in sorted(set(report) - set(REPORT_SECTIONS)):
        raise ValueError("%s is not a section this script knows" % section)
    for section in REQUIRED_SECTIONS:
        if section not in report:
            raise ValueError("%s is missing from the report" % section)
    for section, kind in REPORT_SECTIONS.items():
        value = report.get(section)
        if value is not None and (not isinstance(value, kind) or isinstance(value, bool)):
            raise ValueError("%s is not the type the collector writes" % section)
    for section in ROW_FIELDS:
        validate_rows(section, report.get(section) or [])
    summary = report.get("filesSummary") or {}
    if "cutCheckouts" in summary:
        require_strings(summary["cutCheckouts"], "filesSummary.cutCheckouts")
    disks = (report.get("hostMetrics") or {}).get("disks") or []
    if not isinstance(disks, list):
        raise ValueError("hostMetrics.disks must be a list")
    for index, disk in enumerate(disks):
        if not isinstance(disk, dict) or not isinstance(disk.get("mount", ""), str):
            raise ValueError("hostMetrics.disks[%d].mount must be a string" % index)
    revision = (report.get("resourcePolicy") or {}).get("policyRevision")
    if revision is not None and not isinstance(revision, str):
        raise ValueError("resourcePolicy.policyRevision must be a string")
    settings = report.get("coolifySettings") or {}
    for field in sorted(set(settings) - set(COOLIFY_SETTINGS_FIELDS)):
        raise ValueError("coolifySettings.%s is not a field this script knows" % field)
    for field in ("server", "uuid"):
        if field in settings and not isinstance(settings[field], str):
            raise ValueError("coolifySettings.%s must be a string" % field)
    for field in COOLIFY_SETTINGS_FIELDS:
        if field in ("server", "uuid", "concurrentBuildsDrift"):
            continue
        if field in settings and (
            not isinstance(settings[field], int) or isinstance(settings[field], bool)
        ):
            raise ValueError("coolifySettings.%s must be a whole number" % field)
    if "concurrentBuildsDrift" in settings and not isinstance(
        settings["concurrentBuildsDrift"], bool
    ):
        raise ValueError("coolifySettings.concurrentBuildsDrift must be true or false")


class Tokens:
    """One stable made-up token for each real string,  counted per kind."""

    def __init__(self):
        self.known = {}

    def token(self, kind, value):
        family = self.known.setdefault(kind, {})
        if value not in family:
            family[value] = "%s-%02d" % (kind, len(family) + 1)
        return family[value]


def base_of(row):
    """A row's name with its service taken off,  so two services share one base name."""
    name = row.get("name") or ""
    service = row.get("service")
    if service and name.endswith(" (%s)" % service):
        return name[: -len(" (%s)" % service)]
    return name


def sanitize_unit(tokens, unit):
    stem, dot, suffix = unit.rpartition(".")
    return "%s.%s" % (tokens.token("unit", stem), suffix) if dot else tokens.token("unit", unit)


def sanitize_resource(tokens, row):
    result = dict(row)
    base = tokens.token("app", base_of(row))
    result["name"] = base
    if row.get("service"):
        result["service"] = tokens.token("service", row["service"])
        if row["service"] != base_of(row):
            result["name"] = "%s (%s)" % (base, result["service"])
    # A stand-in uuid is the row's own base name,  and that sameness is part of the shape.
    if row.get("uuid") == base_of(row):
        result["uuid"] = base
    else:
        result["uuid"] = tokens.token("uuid", row.get("uuid") or "")
    if row.get("container"):
        result["container"] = tokens.token("container", row["container"])
    if row.get("image"):
        result["image"] = tokens.token("image", row["image"])
    return result


def sanitize_application(tokens, row):
    result = dict(row)
    result["uuid"] = tokens.token("uuid", row.get("uuid") or "")
    result["name"] = tokens.token("app", row.get("name") or "")
    result["services"] = [tokens.token("service", name) for name in row.get("services") or []]
    return result


def sanitize_process(tokens, index, row):
    result = dict(row)
    result["pid"] = index + 1
    if row.get("name"):
        result["name"] = tokens.token("process", row["name"])
    if row.get("owner"):
        result["owner"] = tokens.token("owner", row["owner"])
    if row.get("belongsTo"):
        result["belongsTo"] = tokens.token("home", row["belongsTo"])
    return result


def sanitize_path(tokens, path):
    """A watched path,  keeping the part of its shape the collector's rules depend on."""
    parts = Path(path).parts
    if len(parts) < 2:
        return "/srv/example/%s" % tokens.token("file", path)
    name = parts[-1]
    suffix = Path(name).suffix
    if name not in GENERIC_FILE_NAMES:
        name = tokens.token("file", name) + suffix
    middle = ""
    if len(parts) >= 3 and parts[-2] == "workflows":
        middle = ".github/workflows/"
        checkout = parts[-4] if len(parts) >= 4 else ""
    elif len(parts) >= 2 and parts[-2] == "config":
        middle = "config/"
        checkout = parts[-3] if len(parts) >= 3 else ""
    else:
        checkout = parts[-2]
    return "/srv/example/%s/%s%s" % (tokens.token("checkout", checkout), middle, name)


def sanitize_file(tokens, index, row):
    result = dict(row)
    result["path"] = sanitize_path(tokens, row.get("path") or "")
    if row.get("sha256"):
        result["sha256"] = "%016x" % (index + 1)
    return result


def sanitize_host_row(tokens, index, row):
    """A host config row with its path,  its unit and its source replaced,  keeping each suffix."""
    result = dict(row)
    path = row.get("path") or ""
    result["path"] = "/srv/example/host/%s%s" % (tokens.token("host-file", path), Path(path).suffix)
    if row.get("unit"):
        result["unit"] = sanitize_unit(tokens, row["unit"])
    if row.get("source"):
        source = row["source"]
        result["source"] = "scripts/%s%s" % (tokens.token("source", source), Path(source).suffix)
    if row.get("sha256"):
        result["sha256"] = "%016x" % (index + 1)
    return result


def sanitize_service(tokens, row):
    result = dict(row)
    result.pop("description", None)
    result["unit"] = sanitize_unit(tokens, row.get("unit") or "")
    if row.get("job"):
        result["job"] = sanitize_unit(tokens, row["job"])
    return result


def sanitize_metrics(tokens, metrics):
    result = dict(metrics)
    disks = []
    for disk in metrics.get("disks") or []:
        mount = disk.get("mount") or ""
        spelled = "/" if mount == "/" else "/mnt/%s" % tokens.token("disk", mount)
        disks.append(dict(disk, mount=spelled))
    result["disks"] = disks
    return result


def sanitize_report(report):
    tokens = Tokens()
    result = dict(report)
    result["host"] = STAND_IN_MACHINE
    result["coolify"] = [sanitize_resource(tokens, row) for row in report.get("coolify") or []]
    result["processes"] = [
        sanitize_process(tokens, index, row)
        for index, row in enumerate(report.get("processes") or [])
    ]
    result["files"] = [
        sanitize_file(tokens, index, row) for index, row in enumerate(report.get("files") or [])
    ]
    if "applications" in report:
        result["applications"] = [
            sanitize_application(tokens, row) for row in report.get("applications") or []
        ]
    if "services" in report:
        result["services"] = [sanitize_service(tokens, row) for row in report.get("services") or []]
    if "failedUnits" in report:
        result["failedUnits"] = [
            sanitize_service(tokens, row) for row in report.get("failedUnits") or []
        ]
    if "removedCheckouts" in report:
        result["removedCheckouts"] = [
            dict(note, repo=tokens.token("checkout", note.get("repo") or ""))
            for note in report.get("removedCheckouts") or []
        ]
    if isinstance(report.get("filesSummary"), dict) and report["filesSummary"].get("cutCheckouts"):
        result["filesSummary"] = dict(
            report["filesSummary"],
            cutCheckouts=[
                tokens.token("checkout", name) for name in report["filesSummary"]["cutCheckouts"]
            ],
        )
    if isinstance(report.get("hostMetrics"), dict):
        result["hostMetrics"] = sanitize_metrics(tokens, report["hostMetrics"])
    if "hostConfig" in report:
        result["hostConfig"] = [
            sanitize_host_row(tokens, index, row)
            for index, row in enumerate(report.get("hostConfig") or [])
        ]
    if isinstance(report.get("resourcePolicy"), dict):
        policy = dict(report["resourcePolicy"])
        if policy.get("policyRevision"):
            policy["policyRevision"] = "a" * 64
        result["resourcePolicy"] = policy
    if isinstance(report.get("coolifySettings"), dict):
        settings = dict(report["coolifySettings"])
        if settings.get("uuid"):
            settings["uuid"] = tokens.token("uuid", settings["uuid"])
        if settings.get("server"):
            settings["server"] = STAND_IN_MACHINE
        result["coolifySettings"] = settings
    return result


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 2:
        print("usage: make-server-status-fixture.py REPORT.json FIXTURE.json", file=sys.stderr)
        return 2
    try:
        report = json.loads(Path(arguments[0]).read_text())
        validate_report(report)
    except (OSError, ValueError) as error:
        print("the report was refused: %s" % error, file=sys.stderr)
        return 1
    Path(arguments[1]).write_text(json.dumps(sanitize_report(report), indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
