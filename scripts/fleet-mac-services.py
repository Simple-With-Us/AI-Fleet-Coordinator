#!/usr/bin/env python3
"""Write which fleet LaunchAgents are installed and loaded on the Mac, for Muster.

Writes ~/.local/state/fleet-tools/mac-services.json, mode 0600, atomically:

  {"schemaVersion": 1, "tool": "fleet-mac-services", "generatedAt": "<UTC>", "host": "mac",
   "agents": [{"label", "plistInRepo", "installed", "loaded", "pid", "lastExitStatus",
               "controllable", "pidStartedAt"?, "role"?, "stopConsequence"?}]}

`pidStartedAt` carries the running PID’s kernel start seconds and microseconds when
they can be verified. A reported PID without that evidence is still historical status.

`role` (reporting or updater) and `stopConsequence` (one printable-ASCII line, 1-200
characters) are copied from the allowlist's mac.agents entry when it gives them in that shape,
and left out otherwise, as the server report's units carry them.

The expected agents are every `scripts/launchd/*.plist` label plus the `mac.agents` labels in
`scripts/fleet-ops-control.json`.  An agent is installed when
`~/Library/LaunchAgents/<label>.plist` exists, and loaded when `launchctl print
gui/<uid>/<label>` answers.  That output is undocumented, so only its top-level `state`, `pid`
and `last exit code` lines are read, and a line that is missing or odd reads as null.  An agent
is controllable only when the allowlist names it with at least one action.  A label whose
`launchctl print` times out carries `"error": "timeout"`;  when launchctl cannot be run at all,
the document carries `"error": "launchctl_unavailable"` and no further labels are tried.
A missing or malformed allowlist means no extra labels and nothing controllable.  Python 3.9,
standard library only.  It reads launchd status and fixed-size process metadata.

  fleet-mac-services.py [--write PATH] [--launchd-dir DIR] [--control PATH]
                        [--agents-dir DIR] [--dry-run]

--dry-run prints the document and writes nothing.  Exit 0 on a written or dry-run document.
"""

import argparse
import ctypes
import errno
import json
import os
import plistlib
import re
import secrets
import subprocess
import sys
import time
from functools import lru_cache

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PATH = os.path.expanduser("~/.local/state/fleet-tools/mac-services.json")
DEFAULT_LAUNCHD_DIR = os.path.join(SCRIPTS_DIR, "launchd")
DEFAULT_CONTROL = os.path.join(SCRIPTS_DIR, "fleet-ops-control.json")
DEFAULT_AGENTS_DIR = os.path.expanduser("~/Library/LaunchAgents")
SCHEMA_VERSION = 1
# Per `launchctl print` call;  about 20 labels must finish well inside the 300 s StartInterval.
LAUNCHCTL_TIMEOUT = 5
ACTIONS = ("start", "stop", "restart")
# What depends on an agent, and what stopping it costs:  the same words and bound the server's
# report uses for its units (fleet-server-status.py UNIT_ROLES, STOP_CONSEQUENCE_LIMIT).
AGENT_ROLES = ("reporting", "updater")
STOP_CONSEQUENCE_LIMIT = 200

# A label becomes part of a launchctl target and a file name, so it is held to this shape.
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")
# A top-level `key = value` line of `launchctl print`:  one tab, then the key.  Nested blocks
# are indented further and are skipped.
TOP_LINE_RE = re.compile(r"^\t([a-z][a-z ]*?) = (.*)$")
INT_RE = re.compile(r"^(-?\d+)")


PROC_PIDTBSDINFO = 3
PROC_FLAG_INEXIT = 4
SZOMB = 5


class _ProcBSDInfo(ctypes.Structure):
    """Darwin <sys/proc_info.h> proc_bsdinfo, including the start timeval."""

    _fields_ = [
        ("pbi_flags", ctypes.c_uint32),
        ("pbi_status", ctypes.c_uint32),
        ("pbi_xstatus", ctypes.c_uint32),
        ("pbi_pid", ctypes.c_uint32),
        ("pbi_ppid", ctypes.c_uint32),
        ("pbi_uid", ctypes.c_uint32),
        ("pbi_gid", ctypes.c_uint32),
        ("pbi_ruid", ctypes.c_uint32),
        ("pbi_rgid", ctypes.c_uint32),
        ("pbi_svuid", ctypes.c_uint32),
        ("pbi_svgid", ctypes.c_uint32),
        ("rfu_1", ctypes.c_uint32),
        ("pbi_comm", ctypes.c_char * 16),
        ("pbi_name", ctypes.c_char * 32),
        ("pbi_nfiles", ctypes.c_uint32),
        ("pbi_pgid", ctypes.c_uint32),
        ("pbi_pjobc", ctypes.c_uint32),
        ("e_tdev", ctypes.c_uint32),
        ("e_tpgid", ctypes.c_uint32),
        ("pbi_nice", ctypes.c_int32),
        ("pbi_start_tvsec", ctypes.c_uint64),
        ("pbi_start_tvusec", ctypes.c_uint64),
    ]


@lru_cache(maxsize=1)
def _proc_pidinfo():
    if sys.platform != "darwin":
        return None
    try:
        probe = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo
    except (AttributeError, OSError):
        return None
    probe.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    probe.restype = ctypes.c_int
    return probe


def process_birth(pid):
    """Read a live process’s start time using only a fixed-size Darwin record."""
    if not 0 < pid <= 0x7FFF_FFFF:
        return None
    probe = _proc_pidinfo()
    if probe is None:
        return None
    info = _ProcBSDInfo()
    size = ctypes.sizeof(info)
    if probe(pid, PROC_PIDTBSDINFO, 0, ctypes.byref(info), size) != size:
        return None
    if (
        info.pbi_pid != pid
        or info.pbi_status == SZOMB
        or info.pbi_flags & PROC_FLAG_INEXIT
        or not info.pbi_start_tvsec
        or info.pbi_start_tvusec >= 1_000_000
    ):
        return None
    return info.pbi_start_tvsec, info.pbi_start_tvusec


def valid_label(label):
    return isinstance(label, str) and bool(LABEL_RE.match(label))


def repo_labels(launchd_dir):
    """The Label of every plist template in the repo;  the file name when the plist will not parse."""
    labels = set()
    try:
        names = sorted(os.listdir(launchd_dir))
    except OSError:
        return labels
    for name in names:
        if not name.endswith(".plist"):
            continue
        label = None
        try:
            with open(os.path.join(launchd_dir, name), "rb") as handle:
                data = plistlib.load(handle)
            if isinstance(data, dict):
                label = data.get("Label")
        except Exception:  # noqa: BLE001 - expat, binary-plist and OS errors all mean "unreadable"
            label = None
        if not valid_label(label):
            label = name[: -len(".plist")]
        if valid_label(label):
            labels.add(label)
    return labels


def control_entries(control_path):
    """The allowlist's mac.agents entries with a valid label;  [] when it is missing or malformed."""
    try:
        with open(control_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    mac = data.get("mac") if isinstance(data, dict) else None
    agents = mac.get("agents") if isinstance(mac, dict) else None
    if not isinstance(agents, list):
        return []
    return [e for e in agents if isinstance(e, dict) and valid_label(e.get("label"))]


def control_agents(control_path):
    """{label: [actions]} from the allowlist's mac.agents;  {} when it is missing or malformed."""
    found = {}
    for entry in control_entries(control_path):
        actions = entry.get("actions")
        if not isinstance(actions, list):
            actions = []
        found[entry["label"]] = [a for a in actions if a in ACTIONS]
    return found


def valid_stop_consequence(value):
    """One printable-ASCII line of 1 to STOP_CONSEQUENCE_LIMIT characters."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= STOP_CONSEQUENCE_LIMIT
        and all(" " <= ch <= "~" for ch in value)
    )


def agent_notes(control_path):
    """{label: {role, stopConsequence}} from the allowlist's mac.agents, as the server report's
    unit_notes() does for units.  A value of the wrong shape is left out rather than carried."""
    notes = {}
    for entry in control_entries(control_path):
        note = {}
        if entry.get("role") in AGENT_ROLES:
            note["role"] = entry["role"]
        if valid_stop_consequence(entry.get("stopConsequence")):
            note["stopConsequence"] = entry["stopConsequence"]
        if note:
            notes[entry["label"]] = note
    return notes


def parse_int(value):
    match = INT_RE.match((value or "").strip())
    return int(match.group(1)) if match else None


def parse_print(text):
    """The top-level `state`, `pid` and `last exit code` of `launchctl print` output.

    `last exit code` may read `0`, `78: EX_CONFIG` or `(never exited)`;  only a leading integer
    counts.  A pid must be a positive Darwin PID and is discarded for non-running states."""
    top = {}
    for line in (text or "").splitlines():
        match = TOP_LINE_RE.match(line)
        if match and match.group(1) not in top:
            top[match.group(1)] = match.group(2).strip()
    state = top.get("state")
    pid_text = top.get("pid", "")
    pid = int(pid_text) if re.fullmatch(r"[1-9][0-9]{0,9}", pid_text) else None
    if state is not None and state != "running":
        pid = None
    if pid is not None and pid > 2_147_483_647:
        pid = None
    return {"state": state, "pid": pid, "lastExitStatus": parse_int(top.get("last exit code"))}


class LaunchctlUnavailable(Exception):
    """launchctl could not be run at all, so no label can be read."""


def launchd_status(label, uid, runner=subprocess.run, read_process_birth=process_birth):
    """{loaded, pid, lastExitStatus}, with a fixed error when this label could not be read.

    Raises LaunchctlUnavailable when launchctl cannot be run (missing, not executable)."""
    queried_at = time.time_ns() // 1_000
    try:
        out = runner(
            ["launchctl", "print", "gui/%d/%s" % (uid, label)],
            capture_output=True,
            text=True,
            timeout=LAUNCHCTL_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        # One slow label says nothing about the others;  mark only this agent.
        return {"loaded": False, "pid": None, "lastExitStatus": None, "error": "timeout"}
    except (OSError, subprocess.SubprocessError) as exc:
        raise LaunchctlUnavailable(str(exc))
    if out.returncode != 0:
        status = {"loaded": False, "pid": None, "lastExitStatus": None}
        # launchctl uses best-effort failures here, including a missing GUI domain.
        # Only an explicit missing-service answer proves the requested label is unloaded.
        if out.returncode != 113 or f'Could not find service "{label}"' not in (out.stderr or ""):
            status["error"] = "unreadable"
        return status
    parsed = parse_print(out.stdout)
    if parsed["state"] is None:
        return {"loaded": False, "pid": None, "lastExitStatus": None, "error": "unreadable"}
    pid = parsed["pid"]
    status = {"loaded": True, "pid": pid, "lastExitStatus": parsed["lastExitStatus"]}
    if parsed["state"] == "running" and pid is None:
        status["error"] = "unreadable"
    if pid is not None:
        birth = read_process_birth(pid)
        if birth is not None:
            seconds, microseconds = birth
            # A process born during or after the query cannot prove the identity launchd observed.
            if seconds * 1_000_000 + microseconds < queried_at:
                status["pidStartedAt"] = {"seconds": seconds, "microseconds": microseconds}
    return status


def document(
    launchd_dir=DEFAULT_LAUNCHD_DIR,
    control_path=DEFAULT_CONTROL,
    agents_dir=DEFAULT_AGENTS_DIR,
    uid=None,
    runner=subprocess.run,
    generated_at=None,
    read_process_birth=process_birth,
):
    in_repo = repo_labels(launchd_dir)
    allowed = control_agents(control_path)
    notes = agent_notes(control_path)
    uid = os.getuid() if uid is None else uid
    agents = []
    unavailable = False
    for label in sorted(in_repo | set(allowed)):
        status = None
        if not unavailable:
            try:
                status = launchd_status(label, uid, runner, read_process_birth)
            except LaunchctlUnavailable:
                # Running it again for every other label would fail the same way.
                unavailable = True
        if status is None:
            status = {"loaded": False, "pid": None, "lastExitStatus": None}
        agent = {
            "label": label,
            "plistInRepo": label in in_repo,
            "installed": os.path.isfile(os.path.join(agents_dir, label + ".plist")),
            "loaded": status["loaded"],
            "pid": status["pid"],
            "lastExitStatus": status["lastExitStatus"],
            "controllable": bool(allowed.get(label)),
        }
        # Present only when the allowlist gives them, as the server report's units carry them.
        agent.update(notes.get(label, {}))
        if "pidStartedAt" in status:
            agent["pidStartedAt"] = status["pidStartedAt"]
        if "error" in status:
            # Extra key:  this agent's "not loaded" is unknown, not observed.
            agent["error"] = status["error"]
        agents.append(agent)
    doc = {
        "schemaVersion": SCHEMA_VERSION,
        "tool": "fleet-mac-services",
        "generatedAt": time.strftime(
            "%Y-%m-%dT%H:%M:%SZ",
            time.gmtime(generated_at if generated_at is not None else time.time()),
        ),
        "host": "mac",
        "agents": agents,
    }
    if unavailable:
        # launchctl could not be run, so "not loaded" above is a guess;  say so.
        doc["error"] = "launchctl_unavailable"
    return doc


def write_atomic(path, doc):
    """Atomic and private, through one O_NOFOLLOW descriptor for the state folder:  the temporary
    file, the rename and the folder fsync all use it, so a folder swapped for a symlink after the
    check cannot redirect the write (Kody, PR 1477)."""
    directory = os.path.dirname(path)
    if os.path.islink(directory):
        raise OSError("state directory is a symlink; refusing to write")
    os.makedirs(directory, mode=0o700, exist_ok=True)
    try:
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            raise OSError("state directory is a symlink; refusing to write") from error
        raise
    try:
        tmp = ".mac-services-%d-%s" % (os.getpid(), secrets.token_hex(8))
        fd = os.open(
            tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd
        )
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as handle:
                json.dump(doc, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, os.path.basename(path), src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=dir_fd)
            except OSError:
                pass
            raise
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def main(argv=None, runner=subprocess.run, read_process_birth=process_birth):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--write", default=DEFAULT_PATH)
    parser.add_argument("--launchd-dir", default=DEFAULT_LAUNCHD_DIR)
    parser.add_argument("--control", default=DEFAULT_CONTROL)
    parser.add_argument("--agents-dir", default=DEFAULT_AGENTS_DIR)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    doc = document(
        args.launchd_dir,
        args.control,
        args.agents_dir,
        runner=runner,
        read_process_birth=read_process_birth,
    )
    if args.dry_run:
        print(json.dumps(doc, indent=2, sort_keys=True))
    else:
        write_atomic(args.write, doc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
