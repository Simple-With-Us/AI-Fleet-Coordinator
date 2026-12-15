"""Host harness. Creates one offline virtual machine with synthetic data."""

import json
import re
import subprocess
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
IMAGE = "https://cloud-images.ubuntu.com/releases/noble/release-20261213/ubuntu-24.04-server-cloudimg-amd64.img"
IMAGE_DIGEST = "ce8aacfc51dca2628edf87901336f21d0443bb9961d8523e727f33d76c2c77e2"
EXPECT = (
    "old-initial",
    "old-before-selection",
    "old-after-selection",
    "new-after-commit",
    "fallback-refused",
)

LOG_EDGE_BYTES = 65536
GUEST_STAGES = (
    b"seed-bootcmd",
    b"exercise-entry",
    b"before-systemd-start",
    b"systemd-start-ok",
    b"systemd-start-rejected",
    b"intake-verified",
    b"ledger-verified",
    b"phase-recorded",
)
EVIDENCE_PATTERNS = {
    "firmware-no-boot-device": rb"no bootable device|boot failed",
    "kernel-started": rb"linux version [0-9]",
    "kernel-panic": rb"kernel panic|no working init found",
    "cloud-init-started": rb"cloud-init.{0,100}running",
    "cloud-init-nocloud": rb"datasource nocloud|datasourcenocloud",
    "cloud-init-error": rb"cloud-init.{0,140}(warning|error|failed)",
    "systemd-started": rb"systemd\[1\].{0,130}running",
    "systemd-exercise-unit": rb"relay-synthetic-exercise\.service",
    "systemd-service-unit": rb"relay-synthetic\.service",
    "fixture-state-rejected": rb"wrong service state path|state directory is not private|unexpected state directory alias",
    "fixture-credential-rejected": rb"wrong same-unit credential bind|synthetic credential fixture mismatch",
    "fixture-generation-rejected": rb"no verified fallback or generation|unknown journal and selector pair",
    "fixture-intake-missing": rb"wrong or absent synthetic intake|unexpected intake marker before startup",
    "fixture-ledger-rejected": rb"state object was lost or replaced",
    "emulator-launch-error": rb"could not|failed to|invalid parameter|permission denied",
}


def log_edges(path):
    """Bound processing to the first and last 64 KiB, never echo raw console text."""
    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(0)
            first = stream.read(LOG_EDGE_BYTES)
            if size <= 2 * LOG_EDGE_BYTES:
                return size, (first + stream.read(LOG_EDGE_BYTES),)
            stream.seek(size - LOG_EDGE_BYTES)
            return size, (first, stream.read(LOG_EDGE_BYTES))
    except FileNotFoundError:
        return 0, (b"", b"")


def diagnose_boot(phase, serial, stderr, returncode):
    """Retain a fixed-size classification in Actions; never emit guest or host log text."""
    serial_size, serial_parts = log_edges(serial)
    stderr_size, stderr_parts = log_edges(stderr)
    tags = [
        tag
        for tag, pattern in EVIDENCE_PATTERNS.items()
        if any(
            re.search(pattern, part, re.IGNORECASE)
            for part in (stderr_parts if tag == "emulator-launch-error" else serial_parts)
        )
    ]
    stages = [
        tag.decode("ascii")
        for tag in GUEST_STAGES
        if any(re.search(rb"(?m)^RELAY_STAGE " + tag + rb"\r?$", part) for part in serial_parts)
    ]
    return {
        "boot": phase,
        "emulator_returncode_before_cleanup": returncode,
        "serial_bytes": serial_size,
        "stderr_bytes": stderr_size,
        "stages": stages,
        "evidence": tags,
    }


def invoke(*args, cwd, timeout):
    subprocess.run(args, check=True, cwd=cwd, timeout=timeout)


def make_seed(work):
    destinations = {
        "guard.py": "/opt/relay-synthetic/guard.py",
        "exercise.py": "/opt/relay-synthetic/exercise.py",
        "relay-synthetic.service": "/etc/systemd/system/relay-synthetic.service",
        "relay-synthetic-exercise.service": "/etc/systemd/system/relay-synthetic-exercise.service",
    }
    files = [
        {
            "path": dest,
            "content": (HERE / src).read_text(),
            "permissions": "0644",
            "owner": "root:root",
        }
        for src, dest in destinations.items()
    ]
    config = {
        "users": [],
        "ssh_pwauth": False,
        "write_files": files,
        "bootcmd": [["sh", "-c", "printf '\\nRELAY_STAGE seed-bootcmd\\n' > /dev/ttyS0 || :"]],
        "runcmd": [
            ["systemctl", "daemon-reload"],
            ["systemctl", "enable", "relay-synthetic-exercise.service"],
            ["systemctl", "start", "--no-block", "relay-synthetic-exercise.service"],
        ],
    }
    (work / "user-data").write_text(
        "#cloud-config\n" + "\n".join(f"{k}: {json.dumps(v)}" for k, v in config.items()) + "\n"
    )
    (work / "meta-data").write_text(
        "instance-id: relay-synthetic-boot-review\nlocal-hostname: relay-synthetic\n"
    )
    (work / "network-config").write_text("version: 2\nethernets: {}\n")
    invoke(
        "cloud-localds",
        "--network-config=network-config",
        "seed.img",
        "user-data",
        "meta-data",
        cwd=work,
        timeout=15,
    )


def boot(work, phase, expected):
    log = work / f"serial-{phase}.log"
    stderr = work / f"emulator-{phase}.log"
    with stderr.open("wb") as error_stream:
        try:
            boot_guest(work, phase, expected, log, stderr, error_stream)
        except TimeoutError:
            raise
        except OSError:
            evidence = diagnose_boot(phase, log, stderr, None)
            evidence["spawn_or_io_error"] = True
            print(json.dumps(evidence, sort_keys=True), flush=True)
            raise


def boot_guest(work, phase, expected, log, stderr, error_stream):
    child = subprocess.Popen(
        [
            "qemu-system-x86_64",
            "-machine",
            "accel=tcg",
            "-smp",
            "2",
            "-m",
            "2048",
            "-display",
            "none",
            "-monitor",
            "none",
            "-no-reboot",
            "-nic",
            "none",
            "-drive",
            "file=guest.qcow2,if=virtio,format=qcow2,cache=directsync",
            "-drive",
            "file=seed.img,media=cdrom,format=raw,readonly=on",
            "-serial",
            f"file:serial-{phase}.log",
        ],
        cwd=work,
        stdout=error_stream,
        stderr=error_stream,
    )
    try:
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            if child.poll() is not None:
                raise RuntimeError(f"guest {phase} exited early: {child.returncode}")
            _, parts = log_edges(log)
            for line in (line for part in parts for line in part.splitlines()):
                match = re.fullmatch(rb"RELAY_SYNTHETIC (\d+) ([a-z-]+)", line)
                if match:
                    number, actual = match.groups()
                    if int(number) != phase or actual.decode() != expected:
                        raise RuntimeError(f"unexpected synthetic marker on boot {phase}")
                    print(f"Boot {phase}: {expected}", flush=True)
                    return
            time.sleep(1)
        raise TimeoutError(f"no valid synthetic marker on boot {phase}")
    except (RuntimeError, TimeoutError):
        print(
            json.dumps(diagnose_boot(phase, log, stderr, child.poll()), sort_keys=True), flush=True
        )
        raise
    finally:
        # Intentional abrupt power-loss simulation. Never restart the GitHub runner.
        if child.poll() is None:
            child.kill()
        child.wait(timeout=10)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="relay-synthetic-") as tmp:
        work = Path(tmp)
        invoke(
            "curl",
            "--fail",
            "--show-error",
            "--silent",
            "--proto",
            "=https",
            "--tlsv1.2",
            "--max-time",
            "180",
            "--output",
            "base.img",
            IMAGE,
            cwd=work,
            timeout=190,
        )
        with (work / "base.img").open("rb") as f:
            import hashlib

            if hashlib.file_digest(f, "sha256").hexdigest() != IMAGE_DIGEST:
                raise RuntimeError("pinned guest image digest mismatch")
        invoke(
            "qemu-img",
            "create",
            "-f",
            "qcow2",
            "-F",
            "qcow2",
            "-b",
            "base.img",
            "guest.qcow2",
            cwd=work,
            timeout=15,
        )
        make_seed(work)
        for phase, expected in enumerate(EXPECT, 1):
            boot(work, phase, expected)
