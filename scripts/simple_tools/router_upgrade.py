"""Guarded upgrade support for the existing user-unit installer. No daemon or replay."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import importlib
import json
import math
import os
import re
import stat
import time
import urllib.error
import urllib.request
from pathlib import Path

from simple_tools.identity import HOST_CODES
from simple_tools.wake_router import (
    NAME_CHARS,
    NOT_INSTALLED,
    SESSION_ID_RE,
    SKIPPED_TARGETS_FILE,
    TOPIC_BINDINGS_FILE,
    TOPIC_BINDINGS_MAX,
)

# How long a controlled upgrade waits for the new router to answer.  The router's startup retry of its settings
# read has to fit inside it (wake_settings.preflight).  A rate-limited read retries for longer, so a router
# that has not answered yet, or names a rate limit, is waited for longer (AFC-1129).
HEALTH_WAIT_SECONDS = 30
RATE_LIMIT_HEALTH_WAIT_SECONDS = 120
# AFC-1107:  how long a restored old router has to answer healthy, and how often an unhealthy one is told to
# read its settings again.
RESTORE_WAIT_SECONDS = 120
RESTORE_RELOAD_SECONDS = 15
# The unit kill modes under which stopping the router also kills everything its woken chats left running in its
# control group, and the drop-in an upgrade adds for the one stop of a router installed that way (AFC-1122).
KILLS_WOKEN_WORK = frozenset({"control-group", "mixed"})
SPARE_WOKEN_WORK_DROP_IN = "zz-upgrade-spare-woken-work.conf"
# The live router keeps at most 256 bindings with bounded keys and identities.
TOPIC_BINDINGS_BYTES = 1024 * 1024
TOPIC_BINDING_FIELDS = frozenset({"session_id", "letter", "generation", "host", "at"})
# A binding the router only guessed also carries `guessed`, always true (AFC-1132).
TOPIC_BINDING_OPTIONAL = frozenset({"guessed"})

READONLY_BOOTSTRAP = 'import sys,os\ndef readonly_audit(event, args):\n    if event == "open":\n        _path, mode, flags = args\n        writing = (\n            bool(\n                flags\n                & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)\n            )\n            if isinstance(flags, int)\n            else any(c in str(mode) for c in "wax+")\n        )\n        if writing:\n            raise RuntimeError("candidate attempted write outside isolated state")\n    if event in (\n        "os.remove",\n        "os.rename",\n        "os.replace",\n        "os.rmdir",\n        "os.mkdir",\n        "os.chmod",\n        "os.chown",\n        "os.link",\n        "os.symlink",\n        "os.truncate",\n        "os.utime",\n        "os.fork",\n        "subprocess.Popen",\n        "os.system",\n        "os.exec",\n        "os.posix_spawn",\n    ):\n        raise RuntimeError("readonly candidate attempted mutation or subprocess")\n\nsys.dont_write_bytecode = True\nsys.addaudithook(readonly_audit)\n'


class UpgradeRefused(RuntimeError):
    pass


def _json(path):
    if path.is_symlink() or not path.is_file():
        raise UpgradeRefused("non-regular custody record")
    try:
        return json.loads(path.read_bytes())
    except (ValueError, OSError):
        raise UpgradeRefused("unreadable custody record") from None


def _holds(path, expected):
    """Whether `path` is a plain file holding exactly `expected`.  Reads no more than that needs, and
    anything that cannot be read is not it."""
    try:
        if path.is_symlink() or not path.is_file():
            return False
        with open(path, "rb") as stream:
            return stream.read(len(expected) + 1) == expected
    except OSError:
        return False


def _private_path(path, kind, permissions, label="native spool"):
    info = path.lstat()
    if not kind(info.st_mode) or stat.S_IMODE(info.st_mode) != permissions:
        raise UpgradeRefused("invalid %s path" % label)
    return info


def _native_directory(path):
    info = _private_path(path, stat.S_ISDIR, 0o700)
    return [info.st_dev, info.st_ino, info.st_uid, info.st_gid]


def _private_json(path, limit=None, label="native spool"):
    _private_path(path, stat.S_ISREG, 0o600, label)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
                raise UpgradeRefused("invalid %s path" % label)
            data = stream.read() if limit is None else stream.read(limit + 1)
        if limit is not None and len(data) > limit:
            raise UpgradeRefused("oversized %s record" % label)
        return json.loads(data), hashlib.sha256(data).hexdigest()
    except (OSError, ValueError):
        raise UpgradeRefused("unreadable %s record" % label) from None


def _muse_spool(root, shared):
    """Inventory the native prompt spool without consuming or saving prompt text."""
    from simple_tools import muse_wake, wake_pending

    entries = {}
    sessions = set()
    if not root.exists() and not root.is_symlink():
        return entries, sessions
    entries["."] = _native_directory(root)
    for path in sorted(root.iterdir()):
        if path.name == wake_pending.PENDING_DIRNAME:
            entries["pending"] = _native_directory(path)
            for session in sorted(path.iterdir()):
                if shared and not session.is_symlink() and session.is_file():
                    continue  # The flat router census owns this file.
                if not muse_wake.SESSION_RE.fullmatch(session.name):
                    raise UpgradeRefused("unknown native spool path")
                sessions.add(session.name)
                entries["pending/" + session.name] = _native_directory(session)
                for record in sorted(session.iterdir()):
                    if not record.name.endswith(".json") or not wake_pending._WAKE_ID_RE.fullmatch(
                        record.stem
                    ):
                        raise UpgradeRefused("unknown native spool path")
                    value, digest = _private_json(record, wake_pending.MAX_FILE_BYTES)
                    if (
                        not isinstance(value, dict)
                        or set(value) != {"wake_id", "text"}
                        or value["wake_id"] != record.stem
                        or not isinstance(value["text"], str)
                        or not value["text"]
                    ):
                        raise UpgradeRefused("malformed native spool record")
                    entries[str(record.relative_to(root))] = digest
        elif path.name == wake_pending.CONSUMED_FILENAME:
            value, digest = _private_json(path)
            if not isinstance(value, dict) or any(
                not wake_pending._WAKE_ID_RE.fullmatch(key)
                or type(at) not in (int, float)
                or (type(at) is float and not math.isfinite(at))
                for key, at in value.items()
            ):
                raise UpgradeRefused("malformed native spool ledger")
            entries[path.name] = digest
        elif path.name == "consumed.lock":
            info = _private_path(path, stat.S_ISREG, 0o600)
            if info.st_size:
                raise UpgradeRefused("invalid native spool lock")
            entries[path.name] = [
                info.st_dev,
                info.st_ino,
                info.st_uid,
                info.st_gid,
                info.st_mtime_ns,
            ]
        elif shared and path.name in {"done", "locks"}:
            _native_directory(path)
        elif shared and path.name == "wakes.jsonl":
            _private_path(path, stat.S_ISREG, 0o600)
        elif shared and path.name == TOPIC_BINDINGS_FILE:
            continue  # The router census owns this file.
        elif shared and path.name == SKIPPED_TARGETS_FILE:
            continue  # The router's memory of chats to skip, not custody (AFC-1122).
        else:
            raise UpgradeRefused("unknown native spool path")
    return entries, sessions


def _validate_topic_bindings(bindings):
    if not isinstance(bindings, dict) or len(bindings) > TOPIC_BINDINGS_MAX:
        raise UpgradeRefused("malformed topic bindings record")
    for topic, binding in bindings.items():
        if (
            not isinstance(topic, str)
            or not topic.strip()
            or len(topic) > NAME_CHARS
            or not isinstance(binding, dict)
            or binding.keys() - TOPIC_BINDING_OPTIONAL != TOPIC_BINDING_FIELDS
            or binding.get("guessed", True) is not True
        ):
            raise UpgradeRefused("malformed topic bindings record")
        session, letter = binding["session_id"], binding["letter"]
        generation, host, at = binding["generation"], binding["host"], binding["at"]
        if (
            not isinstance(session, str)
            or not SESSION_ID_RE.fullmatch(session)
            or not isinstance(letter, str)
            or not re.fullmatch(r"[A-Z]{1,2}", letter)
            or type(generation) is not int
            or generation < 1
            or host not in ("", *HOST_CODES)
            or type(at) not in (int, float)
            or at < 0
            or (type(at) is float and not math.isfinite(at))
        ):
            raise UpgradeRefused("malformed topic bindings record")


def census(roots, allow_in_flight=False, *, muse_spool_root=None, new_seats=frozenset()):
    """Complete raw queue/receipt/log inventory. No replay, pruning or repairs.

    A pending record that is already in flight is refused unless the caller is
    taking the stop boundary, where the old service is about to drain it.

    A seat in `new_seats` is one the candidate adds:  it has served nothing, so
    its folder may be absent, which reads the same as an empty one.
    """
    result = {
        "pending": {},
        "receipts": {},
        "logs": {},
        "files": {},
        "native_spools": {},
        "topic_bindings": {},
    }
    native_sessions = set()
    shared = False
    if muse_spool_root is not None:
        spool = Path(muse_spool_root)
        shared = spool == Path(roots["MC"])
        entries, native_sessions = _muse_spool(spool, shared)
        result["native_spools"]["MC/parked-wakes"] = entries
    for seat, raw in sorted(roots.items()):
        root = Path(raw)
        absent = seat in new_seats and not root.is_symlink() and not root.exists()
        if not absent and (root.is_symlink() or not root.is_dir()):
            raise UpgradeRefused("missing or redirected seat state")
        try:
            bindings, digest = _private_json(
                root / TOPIC_BINDINGS_FILE, TOPIC_BINDINGS_BYTES, "topic bindings"
            )
        except FileNotFoundError:
            pass
        else:
            _validate_topic_bindings(bindings)
            result["topic_bindings"][seat] = digest
        for folder in ("pending", "done"):
            directory = root / folder
            if directory.is_symlink():
                raise UpgradeRefused("redirected custody directory")
            for path in sorted(directory.iterdir()) if directory.exists() else []:
                if shared and seat == "MC" and folder == "pending" and path.name in native_sessions:
                    _native_directory(path)
                    continue
                value = _json(path)
                if not path.name.endswith(".json") or not isinstance(value, dict):
                    raise UpgradeRefused("unknown custody record")
                key = seat + "/" + path.stem
                result["files"][seat + "/" + folder + "/" + path.name] = value
                if folder == "pending":
                    from simple_tools.wake_router import _loadable

                    if not _loadable(value, path.stem):
                        raise UpgradeRefused("unloadable pending record")
                    if (value.get("in_flight") or value.get("running")) and not allow_in_flight:
                        raise UpgradeRefused("unsettled current delivery")
                    result["pending"][key] = value
                    receipt = value.get("receipt")
                    if receipt is None:
                        continue
                else:
                    receipt = value
                _record(result["receipts"], key, receipt)
        log = root / "wakes.jsonl"
        if log.exists():
            if log.is_symlink() or not log.is_file():
                raise UpgradeRefused("redirected receipt log")
            try:
                rows = [json.loads(line) for line in log.read_text().splitlines() if line]
            except (ValueError, OSError):
                raise UpgradeRefused("unreadable receipt log") from None
            result["logs"][seat] = rows
            for receipt in rows:
                if not isinstance(receipt, dict) or not isinstance(receipt.get("wake_id"), str):
                    raise UpgradeRefused("malformed receipt log")
                if receipt.get("test") is not True:
                    _record(result["receipts"], seat + "/" + receipt["wake_id"], receipt)
        else:
            result["logs"][seat] = []
    return result


def _record(records, key, receipt):
    if (
        not isinstance(receipt, dict)
        or receipt.get("wake_id") != key.split("/", 1)[1]
        or "delivered" not in receipt
        or (receipt["delivered"] is not None and type(receipt["delivered"]) is not bool)
        or not isinstance(receipt.get("status"), str)
    ):
        raise UpgradeRefused("receipt identity or shape mismatch")
    if key in records and records[key] != receipt:
        raise UpgradeRefused("conflicting receipt custody")
    records[key] = receipt


def uncertainty(records):
    """Baseline-relative evidence, never a request to rewrite a terminal receipt.

    A delivered/null/unknown handover is not native confirmation. An identical
    historical receipt is allowed in a later verified baseline; only a new or
    changed uncertain receipt refuses the current attempt. It will not gain a
    later acknowledgement here.  After a pre-activation stopped refusal the old
    service is started again only by `ControlledUpgrade.restore_old`, whose
    conditions include a fully verified stop boundary and unchanged custody;
    otherwise preserve custody and explicitly recover the verified old service
    before another qualification.  After activation was requested, candidate
    effects may exist: preserve final custody and require an explicit verified
    recovery decision, never an automatic rollback.  Never replay, delete, or
    relabel a receipt as confirmed.
    """
    return {
        key: value
        for key, value in records["receipts"].items()
        if value.get("delivered") is None
        or value.get("status") == "unknown"
        or "interrupt" in str(value.get("code", ""))
    }


def _compare_stable_state(before, after):
    if before.get("native_spools", {}) != after.get("native_spools", {}):
        raise UpgradeRefused("native spool custody changed")
    if before.get("topic_bindings", {}) != after.get("topic_bindings", {}):
        raise UpgradeRefused("topic bindings custody changed")


def compare(before, after):
    _compare_stable_state(before, after)
    for key, value in before["receipts"].items():
        if after["receipts"].get(key) != value:
            raise UpgradeRefused("settled receipt disappeared or changed")
    for seat, rows in before["logs"].items():
        if after["logs"].get(seat, [])[: len(rows)] != rows:
            raise UpgradeRefused("receipt history disappeared or changed")
    for key, value in before["pending"].items():
        pending = after["pending"].get(key)
        if pending is not None:
            if any(pending.get(field) != value.get(field) for field in ("wake", "receipt_id")):
                raise UpgradeRefused("pending wake identity changed")
        elif key not in after["receipts"]:
            raise UpgradeRefused("unclaimed pending wake disappeared")
    old, new = uncertainty(before), uncertainty(after)
    if any(old.get(key) != value for key, value in new.items()):
        raise UpgradeRefused(
            "new delivery uncertainty; intake stays stopped, decide recovery, never blind replay"
        )


def compare_stopped(pre_stop, after):
    """Nothing may be accepted once the units are stopped.

    The boundary census is taken after intake is closed and before the router
    stops, so a delivery that was already in flight there is a drain of the old
    service, not new intake.  Any receipt, log entry or pending wake that the
    stopped census shows and the boundary did not is intake that kept running
    while the upgrade claimed it was stopped.
    """
    _compare_stable_state(pre_stop, after)
    known = set(pre_stop["receipts"]) | set(pre_stop["pending"])
    for key in after["pending"]:
        if key not in pre_stop["pending"]:
            raise UpgradeRefused("new pending wake after stop; intake was not stopped")
    for key in after["receipts"]:
        if key not in known:
            raise UpgradeRefused("new receipt after stop; intake was not stopped")
    for seat, rows in after["logs"].items():
        base = pre_stop["logs"].get(seat, [])
        for row in rows[len(base) :]:
            if row.get("test") is True:
                continue
            if seat + "/" + str(row.get("wake_id")) not in known:
                raise UpgradeRefused("new receipt log entry after stop; intake was not stopped")


def tree_manifest(root):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise UpgradeRefused("release is missing or redirected")
    result = {}
    for path in sorted(root.rglob("*")):
        if "__pycache__" in path.parts:
            continue
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise UpgradeRefused("release contains nonregular path")
        if path.is_file():
            result[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def state_paths(scripts, env):
    """Use the registered builders' actual state locators, without settings or workers."""
    import sys

    sys.path.insert(0, str(scripts))
    from simple_tools import wake_service as service

    result = {}
    for seat, builder in service.BUILDERS.items():
        module = importlib.import_module(builder.module)
        result[seat] = str(service._state(module, env, seat))
    return result


def _overlaps(one, other):
    """Whether two resolved folders are the same folder, or one is inside the other."""
    return one == other or one in other.parents or other in one.parents


def added_seats(running, candidate, env):
    """The seats the candidate serves and the running release does not, or UpgradeRefused.

    Every seat the running release serves keeps its exact state folder:  a moved or removed one
    would strand or replay the wakes it holds.  A seat the candidate adds must name a folder that
    is absolute and written plainly, is not a link or a file, has no file or broken link above it,
    sits inside the service's home, and is clear of every other folder the router writes:  each
    other seat's queue, the state root itself, the held takes folder and Muse Code's native spool.
    Clear means not the same folder, not inside it and not around it, judged after links resolve.

    Nothing is created here or later by the upgrade:  the router makes its own private folders when
    it first writes (`wake_router.private_dir`).
    """
    from simple_tools import wake_pending
    from simple_tools.wake_router import HELD_TAKES_FOLDER
    from simple_tools.wake_settings import state_root

    changed = sorted(seat for seat, path in running.items() if candidate.get(seat) != path)
    if changed or not running:
        named = ", ".join(changed) or "no running seats"
        raise UpgradeRefused(
            f"candidate changes configured seat state locations (changed or removed: {named})"
        )
    if any(not Path(value).is_absolute() for value in candidate.values()):
        raise UpgradeRefused("relative state location")
    added = frozenset(candidate) - frozenset(running)
    if not added:
        return added
    home = env.get("HOME", "")
    if not Path(home).is_absolute():
        raise UpgradeRefused("new seat needs an absolute service home")
    # The spool is where Muse Code's prompt hook writes, whatever its seat's queue is set to.
    spool = Path(os.path.realpath(wake_pending.state_dir(home)))
    home = Path(os.path.realpath(home))
    root = Path(os.path.realpath(state_root(env)))
    takes = Path(os.path.realpath(root / HELD_TAKES_FOLDER))
    for seat in sorted(added):
        raw = candidate[seat]
        folder = Path(raw)
        if (
            os.path.normpath(raw) != raw
            or folder.is_symlink()
            or any(
                os.path.lexists(path) and not path.is_dir() for path in (folder, *folder.parents)
            )
        ):
            raise UpgradeRefused(f"new seat state location is not a plain folder ({seat})")
        real = Path(os.path.realpath(raw))
        if home not in real.parents:
            raise UpgradeRefused(f"new seat state location is outside the service home ({seat})")
        if (
            real == root
            or real in root.parents
            or _overlaps(real, takes)
            or (seat != "MC" and _overlaps(real, spool))
            or any(
                _overlaps(real, Path(os.path.realpath(other)))
                for name, other in candidate.items()
                if name != seat
            )
        ):
            raise UpgradeRefused(f"new seat state location overlaps another router folder ({seat})")
    return added


def health(port):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{int(port)}/health", timeout=10) as response:
        if response.status != 200:
            raise UpgradeRefused("candidate health refused")
        return json.load(response)


def proc_identity(proc_root, pid):
    """What a pid under proc_root is, so a reused pid is not read as the old process.

    Returns None when there is no such process, and otherwise its start time
    and command line, which a recycled pid does not keep.
    """
    process = Path(proc_root) / pid
    if not process.exists():
        return None
    try:
        stat = process.joinpath("stat").read_bytes()
        starttime = stat.rsplit(b")", 1)[-1].split()[19]
    except (OSError, IndexError):
        starttime = None
    try:
        cmdline = process.joinpath("cmdline").read_bytes()
    except OSError:
        cmdline = None
    return (starttime, cmdline)


def same_process(before, after):
    """Whether two identities are the same process, and True when nothing says otherwise."""
    if before is None or after is None:
        return False
    if before[0] is not None and after[0] is not None:
        return before[0] == after[0]
    if before[1] is not None and after[1] is not None:
        return before[1] == after[1]
    return True


def stopped(host, unit, proc_root, before_stop=lambda: None):
    code, previous_pid, _ = host.systemctl("show", "--property=MainPID", "--value", unit)
    if code or not previous_pid.strip().isdigit():
        raise UpgradeRefused("cannot establish prior unit process")
    previous = previous_pid.strip()
    identity = proc_identity(proc_root, previous) if previous != "0" else None
    before_stop()
    if host.systemctl("stop", unit)[0] != 0:
        raise UpgradeRefused("unit stop failed")
    code, pid, _ = host.systemctl("show", "--property=MainPID", "--value", unit)
    code2, status, _ = host.systemctl("is-active", unit)
    if (
        code
        or pid.strip() != "0"
        or code2 not in (3, 4)
        or status.strip() not in ("inactive", "failed")
    ):
        raise UpgradeRefused("unit not confirmed stopped")
    if identity is not None:
        current = proc_identity(proc_root, previous)
        if current is not None and same_process(identity, current):
            raise UpgradeRefused("previous unit process still exists")


class ControlledUpgrade:
    muse_spool_root = None
    new_seats = frozenset()
    quiesced = False  # True only once `quiesce` has verified the whole stop boundary
    recovered = None  # the census a successful `recover_stopped` took
    restarted = False  # True once `restore_old` has started the old router, healthy or not
    front_started = False  # True once `restore_old` has started the TLS front
    spare_drop_in = None  # the drop-in `_spare_woken_work` added, while it is in place
    service_home = None  # the service user's home:  the installer sets it

    def __init__(self, host, base, unit_dir, proc_root, scripts, interpreter, port):
        self.host, self.base, self.proc_root, self.port = host, base, proc_root, port
        self.router, self.front = "afc-wake-router.service", "afc-wake-tls.service"
        self.current = os.readlink(base / "current")
        if not re.fullmatch(r"releases/[0-9a-f]{40}", self.current):
            raise UpgradeRefused("no immutable installed release")
        self.candidate_manifest = tree_manifest(scripts)
        self.old_manifest = tree_manifest(base / self.current / "scripts")
        if not self.old_manifest or not self.candidate_manifest:
            raise UpgradeRefused("empty release manifest")
        self.units = {name: (unit_dir / name).read_bytes() for name in (self.router, self.front)}
        code, pid, _ = host.systemctl("show", "--property=MainPID", "--value", self.router)
        if code or not re.fullmatch(r"[1-9][0-9]*", pid.strip()):
            raise UpgradeRefused("controlled upgrade requires running router")
        process = proc_root / pid.strip()
        argv = process.joinpath("cmdline").read_bytes().split(b"\0")
        expected = str(base / self.current / "scripts" / "simple-chat").encode()
        if expected not in argv:
            raise UpgradeRefused("running release does not match custody")
        env = dict(
            item.decode().split("=", 1)
            for item in process.joinpath("environ").read_bytes().split(b"\0")
            if b"=" in item
        )
        code = (
            READONLY_BOOTSTRAP
            + "\nimport sys,json,importlib;sys.path.insert(0,sys.argv[1]);from simple_tools import wake_service as s;e=json.load(sys.stdin);print(json.dumps({k:str(s._state(importlib.import_module(v.module),e,k)) for k,v in s.BUILDERS.items()}))"
        )
        mappings = []
        for source in (base / self.current / "scripts", scripts):
            status, output, _ = host.run(
                [interpreter, "-I", "-c", code, str(source)], stdin=json.dumps(env)
            )
            if status:
                raise UpgradeRefused("seat state locator failed")
            mappings.append(json.loads(output))
        self.new_seats = added_seats(mappings[0], mappings[1], env)
        self.running_roots, self.roots = mappings
        self.places = self._new_seat_places()
        if "MC" in self.roots:
            from simple_tools import wake_pending

            home = env.get("HOME", "")
            if not Path(home).is_absolute():
                raise UpgradeRefused("relative native spool location")
            self.muse_spool_root = wake_pending.state_dir(home)
        self.before = self._census()
        health(port)
        env["WAKE_ROUTER_REVIEW_ALERTS_CREDENTIAL_FILE"] = str(
            Path(env["HOME"]) / ".config/review-alerts/wake.key"
        )
        status, output, _ = host.run(
            [
                interpreter,
                "-I",
                "-c",
                READONLY_BOOTSTRAP
                + "\nimport sys,json,os;sys.path.insert(0,sys.argv[1]);from simple_tools.router_upgrade import qualify_candidate;print(json.dumps(qualify_candidate(json.load(sys.stdin))))",
                str(scripts),
            ],
            stdin=json.dumps(env),
        )
        if status:
            raise UpgradeRefused("non-delivering configured candidate startup canary failed")
        self.qualified = json.loads(output.strip().splitlines()[-1])
        if self.qualified.get("qualified") is not True:
            raise UpgradeRefused("candidate did not qualify")
        self.scripts = scripts
        self.unit_dir = unit_dir
        self.env = env
        compare(self.before, self._census())
        self.snapshot = base / ("upgrade-custody-" + str(time.time_ns()))

    def _census(self, *, allow_in_flight=False):
        return census(
            self.roots,
            allow_in_flight=allow_in_flight,
            muse_spool_root=self.muse_spool_root,
            new_seats=self.new_seats,
        )

    def quiesce(self):
        # Preserve unit/release/state-location custody before any outage.
        self.snapshot.mkdir(mode=0o700)
        # Persist the snapshot directory link before any possible outage.
        parent = os.open(self.snapshot.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        for name, value in self.units.items():
            durable_write(self.snapshot / name, value, 0o600)
        path = self.snapshot / "custody.json"
        durable_write(
            path,
            json.dumps(
                {
                    "release": self.current,
                    "states": self.roots,
                    "new_seats": sorted(self.new_seats),
                    "muse_spool_root": self.muse_spool_root,
                    "baseline": self.before,
                    "old_manifest": self.old_manifest,
                    "candidate_manifest": self.candidate_manifest,
                    "qualification": self.qualified,
                }
            ),
            0o600,
        )
        self.verify_old()
        self.verify_new_seats()
        compare(self.before, self._census())
        self._spare_woken_work()
        try:
            stopped(self.host, self.front, self.proc_root, self._stop_begins)
            # The stop boundary: intake is closed, and a delivery still in flight drains here.
            self.pre_stop = self._census(allow_in_flight=True)
            _compare_stable_state(self.before, self.pre_stop)
            stopped(self.host, self.router, self.proc_root)
        except BaseException:
            # After a stop began, `recover_stopped` stops the router, and must still spare that work.
            if not getattr(self, "stop_attempted", False):
                self._end_sparing()
            raise
        self._end_sparing()
        self.after = self._census()
        compare(self.before, self.after)
        compare_stopped(self.pre_stop, self.after)
        after_path = self.snapshot / "stopped-census.json"
        durable_write(
            after_path, json.dumps({"pre_stop": self.pre_stop, "after": self.after}), 0o600
        )
        self.quiesced = True

    def _kill_mode(self):
        code, mode, _ = self.host.systemctl("show", "--property=KillMode", "--value", self.router)
        if code:
            raise UpgradeRefused("cannot read the running router's kill mode")
        return mode.strip()

    def _spare_woken_work(self):
        """Make stopping the running router leave what its woken chats left running (AFC-1122).

        The new unit says `KillMode=process`, but the stop is of the unit installed now.  When that one would
        kill the whole control group, a drop-in changes it for this upgrade's stop, and systemd must say it took
        the change before anything is stopped:  otherwise the upgrade is refused and both units keep running.
        """
        if self._kill_mode() not in KILLS_WOKEN_WORK:
            return
        path = self.unit_dir / (self.router + ".d") / SPARE_WOKEN_WORK_DROP_IN
        text = "[Service]\nKillMode=process\n"
        # One an interrupted upgrade left says the same.  Anything else under this name is a person's.
        if os.path.lexists(path) and not _holds(path, text.encode()):
            raise UpgradeRefused(
                "a unit drop-in this upgrade did not write is in the way:  " + str(path)
            )
        self.spare_drop_in = path
        try:
            path.parent.mkdir(exist_ok=True)
            durable_write(path, text, 0o644)
            if self.host.systemctl("daemon-reload")[0] or self._kill_mode() != "process":
                raise UpgradeRefused(
                    "stopping the running router would kill what its woken chats left running, and systemd did "
                    "not take the change that spares it"
                )
        except BaseException:
            self._end_sparing()
            raise

    def _end_sparing(self):
        """Remove the drop-in, if this upgrade added one, once the router it was for is stopped or nothing
        will be:  the installed units say the rest."""
        if self.spare_drop_in is None:
            return
        # A drop-in that cannot be removed stays:  it only spares, and this must not hide why an upgrade failed.
        with contextlib.suppress(OSError):
            self.spare_drop_in.unlink(missing_ok=True)
        self.spare_drop_in = None
        self.host.systemctl("daemon-reload")

    def _stop_begins(self):
        """A stop command is about to run.  Until then a failure leaves both units running (AFC-1107)."""
        self.stop_attempted = True

    def verify_old(self):
        if (
            os.readlink(self.base / "current") != self.current
            or tree_manifest(self.base / self.current / "scripts") != self.old_manifest
        ):
            raise UpgradeRefused("installed release changed")
        if any((self.unit_dir / name).read_bytes() != data for name, data in self.units.items()):
            raise UpgradeRefused("installed unit changed")

    def _new_seat_places(self):
        return {seat: os.path.realpath(self.roots[seat]) for seat in self.new_seats}

    def verify_new_seats(self):
        """Each seat the candidate adds still names the folder the preflight judged, judged again:
        a parent swapped for a link since then moves where the router would write."""
        if not self.new_seats:
            return
        added_seats(self.running_roots, self.roots, self.env)
        if self._new_seat_places() != self.places:
            raise UpgradeRefused("new seat state location changed since the preflight")

    def recover_stopped(self):
        # No automatic replay or rollback once delivery custody is in doubt.
        failures = []
        for unit in (self.front, self.router):
            try:
                stopped(self.host, unit, self.proc_root)
            except (UpgradeRefused, OSError):
                failures.append(unit)
        if self.router not in failures:
            self._end_sparing()
        final = None
        try:
            final = self._census()
            if self.snapshot.exists():
                durable_write(
                    self.snapshot / "recovery-census.json",
                    json.dumps(
                        {
                            "phase": "post-activation"
                            if getattr(self, "activation_requested", False)
                            else "pre-activation",
                            "census": final,
                            "unverified_units": failures,
                        }
                    ),
                    0o600,
                )
        except (UpgradeRefused, OSError):
            failures.append("custody-census")
        if failures:
            raise UpgradeRefused("recovery stop or custody unverified for " + ",".join(failures))
        _compare_stable_state(self.before, final)
        if hasattr(self, "after"):
            compare(self.after, final)
            compare_stopped(self.after, final)
        if getattr(self, "activation_requested", False):
            raise UpgradeRefused(
                "post-activation recovery preserved final custody; effects may have occurred, explicit recovery decision required"
            )
        self.recovered = final

    def restore_old(self):
        """Start the old service again after a failed upgrade, when nothing can have happened (AFC-1107).

        Only when the stop boundary was fully verified (`quiesce` returned), activation was never requested, and
        `recover_stopped` then found both units stopped with custody exactly as it was at the stop.  Anything else
        raises and leaves the units as they are.  It returns once the old router answers healthy and its TLS front
        is started;  it raises when that is not so, saying what did not happen.  An old router that will not answer
        healthy is left running:  stopping it would leave no service at all.

        The front starts only behind a router proven to be the old release:  as soon as that router answers with no
        seat missing its routine key, and otherwise when the wait ends, however it ends, an interrupt included.  It
        is not left stopped, because nothing but a person would start it again.
        """
        if not self.quiesced:
            raise UpgradeRefused("the stop boundary was not fully verified")
        if getattr(self, "activation_requested", False):
            raise UpgradeRefused("activation was requested")
        if self.recovered != self.after:
            raise UpgradeRefused("stop and custody after the failure are not verified unchanged")
        # Before anything is written:  `current` must not be pointed at bytes that will be refused.
        if tree_manifest(self.base / self.current / "scripts") != self.old_manifest:
            raise UpgradeRefused("installed release changed")
        for name, data in self.units.items():
            durable_write(self.unit_dir / name, data, 0o644)
        link = self.base / (".current-restore-" + str(time.time_ns()))
        os.symlink(self.current, link)
        os.replace(link, self.base / "current")
        self.verify_old()
        if self.host.systemctl("daemon-reload")[0]:
            raise UpgradeRefused("daemon-reload failed, so nothing was started")
        self._forget_failed_read()
        if self.host.systemctl("start", self.router)[0]:
            raise UpgradeRefused("the old router did not start")
        self.restarted = True
        try:
            down = self._wait_restored()
        except BaseException:
            # Say what ended the wait, not what then kept the front from starting.
            with contextlib.suppress(Exception):
                self._open_front()
            raise
        why = f"its router did not answer healthy ({down})" if down else ""
        try:
            self._open_front()
        except UpgradeRefused as refusal:
            raise UpgradeRefused(f"{refusal};  {why}" if why else str(refusal)) from None
        if down:
            raise UpgradeRefused(f"the old service was started but {why}")

    def _forget_failed_read(self):
        """Remove the marker the failed candidate's read left, so that the old router's own first read is made.  A
        marker under a minute old makes another process skip its read (`fleet_knobs.lkg`)."""
        if self.service_home is None:
            return
        from fleet_knobs import lkg

        from simple_tools.wake_settings import FOLDER

        state = Path(self.service_home) / ".local" / "state" / "fleet-knobs"
        with contextlib.suppress(OSError):
            (state / os.path.basename(lkg.failure_path(folder=FOLDER))).unlink()

    def _open_front(self):
        """Start the TLS front, once, and only behind a router proven to be the old release."""
        if self.front_started:
            return
        code, pid, _ = self.host.systemctl("show", "--property=MainPID", "--value", self.router)
        pid = pid.strip()
        if not code and pid == "0":
            raise UpgradeRefused("the old router is not running, so the TLS front was not started")
        argv = []
        if not code and re.fullmatch(r"[1-9][0-9]*", pid):
            with contextlib.suppress(OSError):
                argv = (self.proc_root / pid / "cmdline").read_bytes().split(b"\0")
        program = str(self.base / self.current / "scripts" / "simple-chat").encode()
        if program not in argv or b"--start-quiesced" in argv:
            raise UpgradeRefused(
                "the running router is not proven to be the old release, so the TLS front was not started"
            )
        if self.host.systemctl("start", self.front)[0]:
            raise UpgradeRefused("the old router is running but the TLS front did not start")
        self.front_started = True

    def _wait_restored(self):
        """Wait for the restored router:  empty once it answers healthy, or else what was still wrong.

        The old release may have no startup retry, and the failed candidate's read may have left the marker that
        makes another process skip its own read.  So an unhealthy answer is followed by a reload:  SIGHUP reads
        the settings again and ignores that marker.  It is sent only after an answer, because before the router
        has installed its handler SIGHUP ends it.
        """
        deadline = time.monotonic() + RESTORE_WAIT_SECONDS
        reload_at = 0.0
        down = "no health answer"
        open_early = True
        reload_failed = ""
        while True:
            try:
                answer = health(self.port)
                if answer.get("healthy") is True and answer.get("upgrade_quiesced") is not True:
                    return ""
                down = "it answered, but not healthy"
            except urllib.error.HTTPError as exc:
                seats = _unhealthy_seats(exc)
                down = seats or "it answered, but not healthy"
                # A seat down for another reason does not keep every seat's intake closed.
                if open_early and seats and "routine-key-unavailable" not in seats:
                    open_early = False
                    # The end of the wait tries again, and says why if it cannot.
                    with contextlib.suppress(UpgradeRefused, OSError):
                        self._open_front()
                if time.monotonic() >= reload_at:
                    # Only the latest reload counts:  one that works later did read the settings again.
                    failed = self.host.systemctl("reload", self.router)[0]
                    reload_failed = (
                        ";  a reload, which reads the settings again, failed" if failed else ""
                    )
                    reload_at = time.monotonic() + RESTORE_RELOAD_SECONDS
            except (OSError, ValueError, UpgradeRefused, http.client.HTTPException):
                pass
            if time.monotonic() >= deadline:
                return down + reload_failed
            time.sleep(0.2)

    def promote(self):
        if self.after != self._census():
            raise UpgradeRefused("stopped custody changed before activation")
        current_scripts = self.base / os.readlink(self.base / "current") / "scripts"
        if tree_manifest(current_scripts) != self.candidate_manifest:
            raise UpgradeRefused("installed candidate differs from qualified bytes")
        self.verify_new_seats()
        unit = self.unit_dir / self.router
        text = unit.read_text()
        if text.count(" wake-router serve ") != 1:
            raise UpgradeRefused("unexpected candidate unit command")
        text = text.replace(" wake-router serve ", " wake-router serve --start-quiesced ")
        # The quiesced marker persists across an unexpected restart; only explicit activation runs workers.
        durable_write(unit, text, 0o644)
        if self.host.systemctl("daemon-reload")[0]:
            raise UpgradeRefused("quiesced unit reload failed")
        if self.host.systemctl("start", self.router)[0]:
            raise UpgradeRefused("candidate start failed")
        answer = wait_health(self.port, True)
        if {k: v for k, v in answer.items() if k != "upgrade_quiesced"} != self.qualified["health"]:
            raise UpgradeRefused("running health differs from qualified candidate readiness")
        if self.after != self._census():
            raise UpgradeRefused("stopped custody changed before activation")
        code, pid, _ = self.host.systemctl("show", "--property=MainPID", "--value", self.router)
        argv = (
            (self.proc_root / pid.strip() / "cmdline").read_bytes().split(b"\0")
            if not code and pid.strip().isdigit()
            else []
        )
        if (
            b"--start-quiesced" not in argv
            or str(current_scripts / "simple-chat").encode() not in argv
        ):
            raise UpgradeRefused("candidate process identity or quiescence not proven")
        self.activation_requested = True
        if self.host.systemctl("kill", "--kill-whom=main", "--signal=USR1", self.router)[0]:
            raise UpgradeRefused("explicit candidate activation failed")
        wait_health(self.port, False)
        # Remove the temporary startup hold only after activation is acknowledged.
        durable_write(
            unit,
            text.replace(" wake-router serve --start-quiesced ", " wake-router serve "),
            0o644,
        )
        if self.host.systemctl("daemon-reload")[0]:
            raise UpgradeRefused("activated unit reload failed")
        if self.host.systemctl("start", self.front)[0]:
            raise UpgradeRefused("TLS intake start failed")


def qualify_candidate(env):
    """Actual startup/build and HTTP canary, isolated state, zero workers or real delivery."""
    import dataclasses
    import threading
    from http.server import ThreadingHTTPServer

    os.environ.clear()
    os.environ.update(env)

    exec(  # noqa: S102 - fixed local audit bootstrap shared with isolated children
        READONLY_BOOTSTRAP, {}
    )  # Auditing is a bounded Python guard, not an OS sandbox.
    from simple_tools import wake_router as router_module
    from simple_tools import wake_service as service
    from simple_tools import wake_settings as settings

    settings.preflight()
    built = service.build(env)
    code, readiness = built.seats.health()
    if code != 200 or readiness.get("healthy") is not True or built.seats.down:
        raise UpgradeRefused("configured candidate startup not ready")
    delivered = []

    def forbidden(*args, **kwargs):
        delivered.append(True)
        raise UpgradeRefused("candidate attempted delivery")

    temporary = "/nonexistent-router-upgrade-canary"
    with __import__("contextlib").nullcontext(temporary):
        clones = []
        for seat, original in built.seats.routers.items():
            platform = dataclasses.replace(
                original.platform,
                deliver=forbidden,
                deliver_turn=forbidden if original.platform.deliver_turn else None,
                park=forbidden if original.platform.park else None,
            )
            clone = router_module.Router(
                platform,
                original.env,
                original.config,
                Path(temporary) / seat,
                original._key,
                never_ran=original.never_ran,
                review_key=original._review_key,
            )
            # Even a handler regression cannot reserve a durable wake in this canary.
            clone.accept = forbidden
            clone._append_log = lambda receipt: (
                None
            )  # Test-only receipts have no durable side effect.
            clones.append(clone)
        seats = router_module.Seats(clones, built.seats.down, built.seats.not_installed)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), router_module.make_handler(seats))
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{httpd.server_address[1]}"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(base + "/health", timeout=10) as response:
                if json.load(response) != readiness:
                    raise UpgradeRefused("candidate HTTP readiness mismatch")
            for clone in clones:
                key, _why = clone.review_key()
                if not key:
                    raise UpgradeRefused("candidate scoped credential not ready")
                payload = {
                    "contract": router_module.CONTRACT,
                    "test": True,
                    "seat": clone.platform.seat,
                    "wake_id": "ra-upgrade-probe",
                    "require_session": "00000000-0000-4000-8000-000000000000",
                    "require_letter": "ZZ",
                    "require_generation": 1,
                    "require_pr": "Simple-With-Us/AI-Fleet-Coordinator#2429",
                    "channel": "review-alerts",
                }
                request = urllib.request.Request(
                    base + "/wake/" + clone.platform.seat,
                    data=json.dumps(payload).encode(),
                    headers={
                        "Authorization": "Bearer " + key,
                        "Content-Type": "application/json",
                    },
                )
                with opener.open(request, timeout=30) as response:
                    answer = json.load(response)
                if (
                    answer.get("test") is not True
                    or answer.get("delivered") is not False
                    or not str(answer.get("reason", "")).startswith("required-session-")
                ):
                    raise UpgradeRefused("candidate exact-origin canary refused")
            if delivered or any(clone._entries or clone._threads for clone in clones):
                raise UpgradeRefused("candidate had delivery or worker state")
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)
    return {
        "qualified": True,
        "health": readiness,
        "seats": sorted(built.seats.routers),
    }


def _unhealthy_seats(response):
    """The seats an unhealthy /health answer names, with their reason tokens, or ""."""
    try:
        seats = json.load(response)["seats"]
        return ", ".join(
            f"{seat}: {state.get('reason')}"
            for seat, state in sorted(seats.items())
            if not state.get("healthy") and state.get("reason") != NOT_INSTALLED
        )
    except (ValueError, KeyError, TypeError, AttributeError, OSError, http.client.HTTPException):
        return ""


def wait_health(port, quiesced):
    started = time.monotonic()
    down = ""
    # No answer yet, or a rate-limited one, may still come good.  Intake is closed while this waits, so any
    # other answer is waited on no longer than before (AFC-1129).
    may_take_longer = True
    while True:
        try:
            answer = health(port)
            may_take_longer = False
            if answer.get("upgrade_quiesced") is quiesced and answer.get("healthy") is True:
                return answer
        except urllib.error.HTTPError as exc:
            # A seat that could not start answers 503 with its reason:  keep it for the refusal.
            seats = _unhealthy_seats(exc)
            may_take_longer = "-http-429" in seats
            down = seats or down
        except OSError:
            pass  # no answer:  what the last one said still holds
        except (ValueError, UpgradeRefused):
            may_take_longer = False  # it answered, with something that names no rate limit
        waited = time.monotonic() - started
        limit = RATE_LIMIT_HEALTH_WAIT_SECONDS if may_take_longer else HEALTH_WAIT_SECONDS
        if waited >= limit:
            why = f" ({down})" if down else ""
            raise UpgradeRefused("candidate readiness/quiescence acknowledgement timed out" + why)
        time.sleep(0.2)


def durable_write(path, text, mode):
    import secrets

    path = Path(path)
    temporary = path.with_name("." + path.name + "-" + secrets.token_hex(8))
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, "wb" if isinstance(text, bytes) else "w") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        temporary.unlink(missing_ok=True)
