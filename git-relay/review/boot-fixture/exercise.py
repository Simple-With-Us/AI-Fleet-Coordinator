"""Root inside the offline synthetic guest only; drives known crash phases."""

import json
import os
import subprocess

# Isolated Python ignores the script directory by design.
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, "/opt/relay-synthetic")
from guard import PAYLOADS, ROOT

STATE = Path("/var/lib/private/relay-synthetic")
UNIT = "relay-synthetic.service"
LEDGER = b"synthetic ledger; do not replace\n"


def durable(path, data):
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(data)
            os.fchmod(f.fileno(), 0o644)
            os.fsync(f.fileno())
        os.replace(temp, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def record(name, value):
    durable(ROOT / name, json.dumps(value).encode())


def read(name):
    return json.loads((ROOT / name).read_text())


def mark_stage(name):
    try:
        with open("/dev/ttyS0", "w", encoding="ascii") as serial:
            serial.write(f"\nRELAY_STAGE {name}\n")
    except OSError:
        # Diagnostic breadcrumbs must not change the original boot verdict.
        pass


def main():
    mark_stage("exercise-entry")
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    initialized = (ROOT / "phase").exists()
    phase = read("phase") if initialized else 1
    if initialized and read("boot-id") == boot:
        raise RuntimeError("same kernel boot")
    if phase == 1:
        for n, bytes_ in PAYLOADS.items():
            durable(ROOT / n, bytes_)
        durable(ROOT / "seat-fixture", b"fictional seat fixture\n")
        record("journal", "initial")
        record("selector", "old")
    intake = Path("/run/relay-synthetic/intake")
    if intake.exists() or intake.is_symlink():
        raise RuntimeError("unexpected intake marker before startup")
    mark_stage("before-systemd-start")
    start = subprocess.run(["systemctl", "start", UNIT], timeout=12)
    mark_stage("systemd-start-ok" if start.returncode == 0 else "systemd-start-rejected")
    expected = {1: "old", 2: "old", 3: "old", 4: "new", 5: None}[phase]
    if expected is None:
        if start.returncode == 0 or intake.exists():
            raise RuntimeError("guard failed open")
    else:
        start.check_returncode()
        for _ in range(25):
            if intake.is_file() and intake.read_text() == expected:
                break
            time.sleep(0.2)
        else:
            raise RuntimeError("wrong or absent synthetic intake")
        subprocess.run(["systemctl", "is-active", "--quiet", UNIT], check=True, timeout=5)
    mark_stage("intake-verified")
    ledger = STATE / "ledger"
    if phase == 1:
        durable(ledger, LEDGER)
        record("ledger-inode", ledger.stat().st_ino)
    elif ledger.read_bytes() != LEDGER or ledger.stat().st_ino != read("ledger-inode"):
        raise RuntimeError("state object was lost or replaced")
    mark_stage("ledger-verified")
    if phase == 1:
        record("journal", "pending")
    elif phase == 2:
        record("selector", "new")
    elif phase == 3:
        record("journal", "committed")
    elif phase == 4:
        # Simulate unrecoverable fallback on next boot, not a production repair.
        record("journal", "pending")
        durable(ROOT / "old", b"broken synthetic fallback")
    record("boot-id", boot)
    record("phase", phase + 1)
    # The host kills this virtual machine at this marker. Sync all guest metadata.
    os.sync()
    mark_stage("phase-recorded")
    result = {
        1: "old-initial",
        2: "old-before-selection",
        3: "old-after-selection",
        4: "new-after-commit",
        5: "fallback-refused",
    }[phase]
    with open("/dev/ttyS0", "w", encoding="ascii") as serial:
        serial.write(f"\nRELAY_SYNTHETIC {phase} {result}\n")


if __name__ == "__main__":
    main()
