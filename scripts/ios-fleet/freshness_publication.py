"""Candidate for the existing iOS freshness installer, not a CLI or launcher.

The stable entrypoint is the only publication pointer. An existing run can
still load the original adapter; a new entrypoint imports a staged, immutable
sibling. Relative runtime paths and the scheduled command remain the same.
The reviewed deployment caller must supply the existing fleet atomic writer,
a complete pin set, and exclusive ownership of all writers to this tree.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

ENTRY = "ios_testflight_freshness.mjs"
ADAPTER = "testflight_github_service.mjs"
# Both the old and the new entrypoint may rely on these installed inputs.
KEEP = (
    ADAPTER,
    "testflight_infisical_key.mjs",
    "testflight_dispatch_reconcile.mjs",
    "asc_scoped_creds.mjs",
    "testflight_asc_service.mjs",
    "testflight-apps.json",
    "../service_zulip.py",
    "../simple_tools/secretscan.py",
    "../fleet-apps.json",
)
STATE = ".freshness-publication"
CAP = 1024 * 1024


class Refused(RuntimeError):
    pass


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode(data) -> bytes:
    return (json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n").encode()


def read_regular(path: Path):
    """Read only the opened regular, singly linked, operator-owned file."""
    try:
        if path.resolve(strict=True) != Path(os.path.abspath(path)):
            raise Refused("noncanonical publication input")
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            s = os.fstat(f.fileno())
            if (
                not stat.S_ISREG(s.st_mode)
                or s.st_uid != os.getuid()
                or s.st_nlink != 1
                or s.st_mode & 0o022
                or s.st_size > CAP
            ):
                raise Refused("unsafe publication input")
            content = f.read(CAP + 1)
            if len(content) > CAP:
                raise Refused("publication input too large")
            return content, stat.S_IMODE(s.st_mode)
    except OSError as exc:
        raise Refused("publication input unavailable") from exc


def pin(path: Path):
    data, mode = read_regular(path)
    return sha(data), mode


@dataclass(frozen=True)
class Plan:
    record: bytes
    entry: bytes
    adapter: bytes
    sibling: str


def prepare(commit, before, upstream_hashes, sources, *, bind_runtime_receipt=False) -> Plan:
    """Pure transform. The caller must ground the commit and both pin sets."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise Refused("invalid source commit")
    if set(before) != {ENTRY, *KEEP} or any(
        not (re.fullmatch(r"[0-9a-f]{64}", digest) and mode in (0o600, 0o644, 0o755))
        for digest, mode in before.values()
    ):
        raise Refused("incomplete installed baseline")
    if (
        set(sources) != {ENTRY, ADAPTER}
        or set(upstream_hashes) != set(sources)
        or any(
            not data or len(data) > CAP or sha(data) != upstream_hashes[name]
            for name, data in sources.items()
        )
    ):
        raise Refused("upstream scope or source hash changed")
    module = sources[ADAPTER]
    sibling = f"testflight_github_service.{sha(module)}.mjs"
    old_import = b'from "./testflight_github_service.mjs";'
    raw = sources[ENTRY]
    if raw.count(old_import) != 1:
        raise Refused("unexpected entrypoint import shape")
    entry = raw.replace(old_import, f'from "./{sibling}";'.encode(), 1)
    runtime_binding = {}
    if bind_runtime_receipt:
        anchor = b"      generatedAt: now.toISOString(),\n      mode: { shipBehind:"
        if entry.count(anchor) != 1:
            raise Refused("unexpected runtime receipt report shape")
        release_id = sha(
            encode({"source_commit": commit, "before": before, "upstream": upstream_hashes})
        )
        field = f'      publicationRevision: "{release_id}",\n'.encode()
        entry = entry.replace(anchor, field + anchor, 1)
        runtime_binding = {"publication_revision": release_id}
    record = encode(
        {
            "schema": 1,
            "source_commit": commit,
            "before": before,
            "upstream": upstream_hashes,
            "entry_sha256": sha(entry),
            "adapter_sha256": sha(module),
            "sibling": sibling,
            **runtime_binding,
        }
    )
    return Plan(record, entry, module, sibling)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def writer(root: Path, *, share_fd: bool = False):
    if (
        root.resolve(strict=True) != root
        or root.stat().st_uid != os.getuid()
        or not root.is_dir()
        or root.stat().st_mode & 0o022
    ):
        raise Refused("unqualified publication directory")
    state = root / STATE
    try:
        state.mkdir(mode=0o700)
        sync_directory(root)
    except FileExistsError:
        pass
    m = state.lstat()
    if not stat.S_ISDIR(m.st_mode) or m.st_uid != os.getuid() or stat.S_IMODE(m.st_mode) != 0o700:
        raise Refused("unqualified publication state")
    fd = os.open(
        state / "writer.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600
    )
    try:
        m = os.fstat(fd)
        if (
            not stat.S_ISREG(m.st_mode)
            or m.st_uid != os.getuid()
            or m.st_nlink != 1
            or m.st_mode & 0o077
        ):
            raise Refused("unqualified publication lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Refused("other writer holds publication lock") from exc
        # The fixture's legacy shell child can inherit this exact open
        # description so the lock outlives a parent interrupted mid-copy.
        yield (state, fd) if share_fd else state
    finally:
        os.close(fd)


def write_durable(atomic_write, path, data, mode):
    atomic_write(path, data, mode)
    sync_directory(path.parent)
    if pin(path) != (sha(data), mode):
        raise Refused("write readback mismatch")


def state_is(state, name, expected):
    path = state / name
    if not os.path.lexists(path):
        return False
    if read_regular(path) != (expected, 0o600):
        raise Refused("different or corrupt publication state")
    return True


def runtime_state(root, plan, record):
    baseline = record["before"]
    for name in KEEP:
        if pin(root / name) != tuple(baseline[name]):
            raise Refused("unchanged runtime dependency drifted")
    current = pin(root / ENTRY)
    if current == tuple(baseline[ENTRY]):
        return "baseline"
    if current != (record["entry_sha256"], baseline[ENTRY][1]):
        raise Refused("stable entrypoint has unknown bytes")
    if pin(root / plan.sibling) != (record["adapter_sha256"], baseline[ADAPTER][1]):
        raise Refused("staged adapter is not the attested revision")
    return "candidate"


def publication(root: Path, plan: Plan, atomic_write, action: str, *, validate_inputs=None):
    """Non-CLI source candidate. Actions are explicit, never a recovery retry loop.

    `recover` returns `not-applied` for a pre-switch interruption. It never
    retries promotion. A verified post-switch state can regenerate its receipt.
    Explicit rollback retains the adapter and all preexisting runtime files.
    The old installer must not run concurrently; wiring it is a separate gate.
    """
    if action not in ("publish", "recover", "rollback"):
        raise Refused("unknown publication action")
    record = json.loads(plan.record)
    if (
        plan.sibling != f"testflight_github_service.{sha(plan.adapter)}.mjs"
        or record["sibling"] != plan.sibling
        or record["entry_sha256"] != sha(plan.entry)
        or record["adapter_sha256"] != sha(plan.adapter)
    ):
        raise Refused("publication plan bytes changed")
    baseline = record["before"]
    with writer(root) as state:
        if validate_inputs is not None:
            validate_inputs()
        prepared = state_is(state, "intent.json", plan.record)
        rolled = state_is(state, "rollback-intent.json", plan.record)
        if rolled and not prepared:
            raise Refused("rollback without publication intent")
        current = runtime_state(root, plan, record)
        if not prepared and (current != "baseline" or action != "publish"):
            raise Refused("no matching publication intent")
        backup = state / "before-entry"
        if not prepared:
            prior, _ = read_regular(root / ENTRY)
            write_durable(atomic_write, backup, prior, 0o600)
            adapter = root / plan.sibling
            expected = (record["adapter_sha256"], baseline[ADAPTER][1])
            if os.path.lexists(adapter):
                if pin(adapter) != expected:
                    raise Refused("immutable adapter path collision")
            else:
                write_durable(atomic_write, adapter, plan.adapter, expected[1])
            write_durable(atomic_write, state / "intent.json", plan.record, 0o600)
        expected = (record["adapter_sha256"], baseline[ADAPTER][1])
        if pin(root / plan.sibling) != expected:
            raise Refused("staged adapter drifted after publication intent")
        prior, mode = read_regular(backup)
        if mode != 0o600 or sha(prior) != baseline[ENTRY][0]:
            raise Refused("backup does not match the recorded baseline")
        report = {"source_commit": record["source_commit"], "intent_sha256": sha(plan.record)}
        if record.get("publication_revision"):
            report["publication_revision"] = record["publication_revision"]
        if action == "publish":
            if rolled or (prepared and current != "candidate"):
                raise Refused("interrupted or rolled-back promotion must be reviewed, not retried")
            if current == "baseline":
                write_durable(atomic_write, root / ENTRY, plan.entry, baseline[ENTRY][1])
        elif action == "rollback":
            if not rolled:
                write_durable(atomic_write, state / "rollback-intent.json", plan.record, 0o600)
            rolled = True
            if current == "candidate":
                write_durable(atomic_write, root / ENTRY, prior, baseline[ENTRY][1])
        elif rolled and current == "candidate":
            return report | {"state": "rollback-incomplete-review-required"}
        if validate_inputs is not None:
            validate_inputs()
        final = runtime_state(root, plan, record)
        if rolled and final == "baseline":
            report |= {"state": "verified-rollback", "entry_sha256": baseline[ENTRY][0]}
        elif not rolled and final == "candidate":
            report |= {
                "state": "verified-files",
                "entry_sha256": record["entry_sha256"],
                "adapter_sha256": record["adapter_sha256"],
            }
        elif action == "recover" and final == "baseline":
            return report | {"state": "not-applied"}
        else:
            raise Refused("publication readback did not match the requested phase")
        sync_directory(root)
        write_durable(atomic_write, state / "receipt.json", encode(report), 0o600)
        return report
