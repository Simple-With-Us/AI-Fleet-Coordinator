"""Bounded code-only stager for the reviewed-main Relay controller.

The caller supplies a protected generation store and holds its exclusive
controller lock for the whole transaction. This layer never changes a
selector, reads credentials, invokes Git, or starts the Relay. Both the input
manifest and pinned Git object bytes are required; checkout paths are not
accepted. A failed or partial stage cannot become a runnable generation.
"""

from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from pathlib import Path, PurePosixPath

from main_release_plan import Refused, _validate_manifest, inventory_digest


def _relative(path):
    relative = PurePosixPath(path)
    if (
        not relative.parts
        or relative.is_absolute()
        or ".." in relative.parts
        or relative.as_posix() != path
        or "\\" in path
    ):
        raise Refused("steady-stage-unsafe-payload-path")
    return Path(*relative.parts)


def _directory(path, uid):
    try:
        row = path.lstat()
    except OSError:
        raise Refused("steady-stage-unsealed-directory") from None
    # The payload is public code that the unprivileged service user must read;
    # only the owner may write it.
    if (
        not stat.S_ISDIR(row.st_mode)
        or row.st_uid != uid
        or stat.S_IMODE(row.st_mode) not in (0o700, 0o755)
    ):
        raise Refused("steady-stage-unsealed-directory")


def _bytes_exact(data, row):
    return (
        type(data) is bytes
        and len(data) == row["size"]
        and hashlib.sha256(data).hexdigest() == row["sha256"]
        and hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        == row["blob"]
    )


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def verify_payload(root, manifest, uid):
    """Prove exact bytes in the protected store; normalize malformed inputs and I/O."""
    if not isinstance(manifest, dict) or "files" not in manifest:
        raise Refused("steady-stage-invalid-inventory")
    expected = manifest["files"]
    inventory_digest(expected)
    try:
        return _verify_payload(Path(root), expected, uid)
    except OSError:
        raise Refused("steady-stage-inventory-mismatch") from None


def _walk_error(error):
    raise error


def _verify_payload(root, expected, uid):
    _directory(root, uid)
    expected_dirs = {
        parent.as_posix() for name in expected for parent in _relative(name).parents
    } - {"."}
    seen = set()
    seen_dirs = set()
    for directory, folders, files in os.walk(root, onerror=_walk_error, followlinks=False):
        parent = Path(directory)
        for folder in folders:
            child = parent / folder
            _directory(child, uid)
            seen_dirs.add(child.relative_to(root).as_posix())
        for filename in files:
            path = parent / filename
            name = path.relative_to(root).as_posix()
            if name not in expected:
                raise Refused("steady-stage-inventory-mismatch")
            item = expected[name]
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as handle:
                info = os.fstat(handle.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != uid
                    or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != int(item["mode"], 8) & 0o777
                    or info.st_size != item["size"]
                    or not _bytes_exact(handle.read(item["size"] + 1), item)
                ):
                    raise Refused("steady-stage-inventory-mismatch")
            seen.add(name)
    if seen != set(expected) or seen_dirs != expected_dirs:
        raise Refused("steady-stage-inventory-mismatch")
    return root


def stage_inactive(store, transition, candidate, expected_paths, pinned_blobs):
    """Stage the exact reviewed candidate and return a verified digest path.

    It is safe to repeat a stage only if the existing digest tree still proves
    the same complete manifest. Corrupted or foreign paths are left untouched.
    """
    if not isinstance(transition, dict) or transition.get("action") != "stage-candidate":
        raise Refused("steady-stage-plan-required")
    admission = transition.get("admission")
    if not isinstance(admission, dict):
        raise Refused("steady-stage-plan-not-bound")
    files = _validate_manifest(candidate, expected_paths)
    digest = inventory_digest(files)
    if (
        admission.get("verdict") != "candidate"
        or admission.get("sourceCommit") != candidate["sourceCommit"]
        or admission.get("candidateInventorySha256") != digest
        or admission.get("beforeInventorySha256") == digest
    ):
        raise Refused("steady-stage-plan-not-bound")
    return _publish_exact(store, candidate, pinned_blobs)


def _publish_exact(store, manifest, pinned_blobs):
    """Shared sealed-store writer; callers first prove exact independent admission."""
    store = Path(store)
    if not store.is_absolute() or any(x == ".." for x in store.parts):
        raise Refused("steady-stage-unanchored-store")
    uid = os.geteuid()
    _directory(store, uid)
    files = manifest["files"]
    digest = inventory_digest(files)
    if not isinstance(pinned_blobs, dict) or set(pinned_blobs) != set(files):
        raise Refused("steady-stage-source-mismatch")
    relative = {path: _relative(path) for path in files}
    if not all(_bytes_exact(pinned_blobs[path], row) for path, row in files.items()):
        raise Refused("steady-stage-source-mismatch")
    destination = store / digest
    if os.path.lexists(destination):
        return verify_payload(destination, manifest, uid)
    with tempfile.TemporaryDirectory(prefix=".relay-stage-", dir=store) as scratch:
        payload = Path(scratch) / "payload"
        payload.mkdir(mode=0o755)
        payload.chmod(0o755)
        for directory in sorted(
            {
                parent
                for path in relative.values()
                for parent in path.parents
                if parent != Path(".")
            },
            key=lambda item: (len(item.parts), item.as_posix()),
        ):
            target_directory = payload / directory
            target_directory.mkdir(mode=0o755)
            target_directory.chmod(0o755)
        for path, row in files.items():
            target = payload / relative[path]
            with target.open("xb") as f:
                os.fchmod(f.fileno(), int(row["mode"], 8) & 0o777)
                f.write(pinned_blobs[path])
                f.flush()
                os.fsync(f.fileno())
        verify_payload(payload, manifest, uid)
        for directory, _, _ in os.walk(payload, topdown=False):
            _sync_directory(Path(directory))
        os.rename(payload, destination)  # The caller holds the exclusive controller lock.
        _sync_directory(store)
    return verify_payload(destination, manifest, uid)
