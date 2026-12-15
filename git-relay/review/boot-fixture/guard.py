"""Synthetic start guard. No network, no production paths, no provider calls."""

import hashlib
import json
import os
import stat
import sys
import time
import uuid
from pathlib import Path

ROOT = Path("/opt/relay-synthetic")
PAYLOADS = {"old": b"synthetic old generation\n", "new": b"synthetic new generation\n"}


def select(root):
    load = lambda name: json.loads((root / name).read_text())
    journal, selector = load("journal"), load("selector")
    if (
        journal == "pending"
        and selector in ("old", "new")
        or journal == "initial"
        and selector == "old"
    ):
        result = "old"
    elif journal == "committed" and selector == "new":
        result = "new"
    else:
        raise ValueError("unknown journal and selector pair")
    p = root / result
    if (
        p.is_symlink()
        or not p.is_file()
        or hashlib.sha256(p.read_bytes()).digest() != hashlib.sha256(PAYLOADS[result]).digest()
    ):
        raise ValueError("no verified fallback or generation")
    return result


def private_state_fd(path, private_path):
    """Allow only systemd's own state alias, and verify the opened directory."""
    entry = path.lstat()
    if stat.S_ISLNK(entry.st_mode):
        # DynamicUser may expose StateDirectory through this exact systemd alias.
        target = os.path.abspath(path.parent / os.readlink(path))
        if Path(target) != private_path or entry.st_uid != 0:
            raise RuntimeError("unexpected state directory alias")
        flags = os.O_RDONLY | os.O_DIRECTORY
    else:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path, flags | os.O_CLOEXEC)
    try:
        current = path.lstat()
        opened = os.fstat(fd)
        if (entry.st_dev, entry.st_ino, entry.st_ctime_ns) != (
            current.st_dev,
            current.st_ino,
            current.st_ctime_ns,
        ):
            raise RuntimeError("state directory entry changed")
        if opened.st_uid != os.geteuid() or stat.S_IMODE(opened.st_mode) != 0o700:
            raise RuntimeError("state directory is not private to the service user")
        return fd
    except BaseException:
        os.close(fd)
        raise


def publish_intake(fd, chosen):
    """Publish a complete boot-local marker once; never replace a prior one."""
    temporary = ".intake-" + uuid.uuid4().hex
    marker = os.open(
        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
    )
    try:
        with os.fdopen(marker, "w", encoding="ascii") as f:
            f.write(chosen)
            f.flush()
            os.fsync(f.fileno())
        os.link(temporary, "intake", src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
    finally:
        os.unlink(temporary, dir_fd=fd)
        os.fsync(fd)


def main():
    if os.geteuid() == 0:
        raise RuntimeError("not confined to a DynamicUser")
    if Path.cwd() != ROOT or os.access(ROOT, os.W_OK):
        raise RuntimeError("wrong or writable executable root")
    if Path(os.environ["CREDENTIALS_DIRECTORY"]) != Path(
        "/run/credentials/relay-synthetic.service"
    ):
        raise RuntimeError("wrong same-unit credential bind")
    if (
        Path(os.environ["CREDENTIALS_DIRECTORY"]) / "seat-fixture"
    ).read_bytes() != b"fictional seat fixture\n":
        raise RuntimeError("synthetic credential fixture mismatch")
    state = Path(os.environ["STATE_DIRECTORY"])
    if state != Path("/var/lib/relay-synthetic"):
        raise RuntimeError("wrong service state path")
    state_fd = private_state_fd(state, Path("/var/lib/private/relay-synthetic"))
    os.close(state_fd)
    runtime = Path(os.environ["RUNTIME_DIRECTORY"])
    if runtime != Path("/run/relay-synthetic") or runtime.is_symlink():
        raise RuntimeError("wrong boot-local marker directory")
    fd = private_state_fd(runtime, None)
    try:
        chosen = select(ROOT)
        if sys.argv[1:] == ["preflight"]:
            return
        if sys.argv[1:] != ["intake"]:
            raise ValueError("unknown test mode")
        publish_intake(fd, chosen)
    finally:
        os.close(fd)
    while True:
        time.sleep(2)


if __name__ == "__main__":
    main()
