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
    )
    log = work / f"serial-{phase}.log"
    try:
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            if child.poll() is not None:
                raise RuntimeError(f"guest {phase} exited early: {child.returncode}")
            body = log.read_bytes() if log.exists() else b""
            for line in body.splitlines():
                match = re.fullmatch(rb"RELAY_SYNTHETIC (\d+) ([a-z-]+)", line)
                if match:
                    number, actual = match.groups()
                    if int(number) != phase or actual.decode() != expected:
                        raise RuntimeError(f"unexpected synthetic marker on boot {phase}")
                    print(f"Boot {phase}: {expected}", flush=True)
                    return
            time.sleep(1)
        raise TimeoutError(f"no valid synthetic marker on boot {phase}")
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
