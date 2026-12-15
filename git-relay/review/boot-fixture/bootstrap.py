"""Install and queue the guest fixture from the early NoCloud bootcmd stage."""

import base64
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

DESTINATIONS = {
    "guard.py": "opt/relay-synthetic/guard.py",
    "exercise.py": "opt/relay-synthetic/exercise.py",
    "relay-synthetic.service": "etc/systemd/system/relay-synthetic.service",
    "relay-synthetic-exercise.service": "etc/systemd/system/relay-synthetic-exercise.service",
}
MAX_BUNDLE = 32768


def install_bundle(root, encoded, run, mark):
    """Only install the four synthetic paths before queuing the fixed guest unit."""
    if not isinstance(encoded, str) or len(encoded) > 2 * MAX_BUNDLE:
        raise ValueError("synthetic bundle size rejected")
    payload = base64.b64decode(encoded, validate=True)
    if len(payload) > MAX_BUNDLE:
        raise ValueError("synthetic bundle size rejected")
    requested = json.loads(payload)
    if not isinstance(requested, dict) or set(requested) != set(DESTINATIONS):
        raise ValueError("unexpected synthetic bundle members")
    if any(not isinstance(v, str) or not v or "\x00" in v for v in requested.values()):
        raise ValueError("invalid synthetic bundle content")
    for name, relative in DESTINATIONS.items():
        rel = Path(relative)
        path = root / rel
        directory = root
        for part in rel.parts[:-1]:
            directory /= part
            directory.mkdir(mode=0o755, exist_ok=True)
            status = directory.lstat()
            if (
                not stat.S_ISDIR(status.st_mode)
                or status.st_uid != os.geteuid()
                or status.st_mode & 0o022
            ):
                raise RuntimeError("untrusted synthetic fixture directory")
        data = requested[name].encode("utf-8")
        try:
            entry = path.lstat()
        except FileNotFoundError:
            entry = None
        if entry is not None:
            if (
                not stat.S_ISREG(entry.st_mode)
                or entry.st_uid != os.geteuid()
                or stat.S_IMODE(entry.st_mode) != 0o644
                or entry.st_size != len(data)
                or path.read_bytes() != data
            ):
                raise RuntimeError("changed or unsafe synthetic fixture path")
            continue
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(data)
                stream.flush()
                os.fchmod(stream.fileno(), 0o644)
                os.fsync(stream.fileno())
            os.link(temporary, path, follow_symlinks=False)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    mark("fixture-installed")
    run(["/usr/bin/systemctl", "daemon-reload"], check=True, timeout=15)
    mark("manager-reloaded")
    run(
        ["/usr/bin/systemctl", "start", "--no-block", "relay-synthetic-exercise.service"],
        check=True,
        timeout=15,
    )
    mark("driver-start-queued")


def serial_mark(stage):
    try:
        with open("/dev/ttyS0", "w", encoding="ascii") as serial:
            serial.write(f"\nRELAY_STAGE {stage}\n")
    except OSError:
        pass


def main():
    if os.geteuid() != 0 or set(os.listdir("/sys/class/net")) != {"lo"}:
        raise RuntimeError("synthetic bootstrap requires a root guest with no network interface")
    product = Path("/sys/class/dmi/id/product_name").read_text(encoding="ascii")
    if not product.startswith(("Standard PC ", "QEMU ")) or len(sys.argv) != 2:
        raise RuntimeError("synthetic bootstrap requires the isolated emulated guest")
    serial_mark("bootstrap-entered")
    try:
        install_bundle(Path("/"), sys.argv[1], subprocess.run, serial_mark)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        serial_mark("bootstrap-failed")
        raise


if __name__ == "__main__":
    main()
