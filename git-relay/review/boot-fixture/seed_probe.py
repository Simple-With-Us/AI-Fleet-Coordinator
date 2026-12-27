"""One offline synthetic boot; compare independent serial and guest-disk traces."""

import hashlib
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path

from host import IMAGE, IMAGE_DIGEST, invoke, log_edges

INSTANCE = "relay-synthetic-seed-probe-v1"
TOKEN = b"RELAY_SYNTHETIC_SEED_PROBE_V1"
GUEST_PATH = "/var/lib/relay-synthetic-seed-probe/token"
BOOT_SECONDS = 170
LINUX_ROOT_TYPES = {"0fc63daf-8483-4772-8e79-3d69d8477de4", "4f68bce3-e8cd-4db1-96e7-fbcaf984b709"}
MAX_DISK = 6 * 1024**3
MIN_ROOT = 128 * 1024**2

# The fixed command runs only inside the isolated NoCloud guest. It commits its
# disk token durably before writing exactly the same signal to the serial device.
GUEST = """import os
from pathlib import Path
from tempfile import NamedTemporaryFile
root=Path('/var/lib/relay-synthetic-seed-probe')
root.mkdir(mode=0o700,exist_ok=True)
if root.is_symlink() or (root/'token').exists() or (root/'token').is_symlink():
    raise RuntimeError('unexpected probe path')
value=b'RELAY_SYNTHETIC_SEED_PROBE_V1\\n'
with NamedTemporaryFile(dir=root,delete=False) as f:
    name=f.name
    f.write(value)
    f.flush()
    os.fsync(f.fileno())
try:
    os.link(name,root/'token',follow_symlinks=False)
finally:
    os.unlink(name)
fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
    os.fsync(fd)
finally:
    os.close(fd)
# Flush the new directory entry as well before announcing success.
fd=os.open(root.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
    os.fsync(fd)
finally:
    os.close(fd)
with open('/dev/ttyS0','wb') as serial:
    serial.write(b'\\n'+value)
"""


def seed(work):
    cfg = {
        "users": [],
        "ssh_pwauth": False,
        "bootcmd": [["/usr/bin/python3", "-IB", "-c", GUEST]],
    }
    (work / "user-data").write_text(
        "#cloud-config\n" + "\n".join(f"{k}: {json.dumps(v)}" for k, v in cfg.items()) + "\n"
    )
    (work / "meta-data").write_text(f"instance-id: {INSTANCE}\nlocal-hostname: relay-seed-probe\n")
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


def marker(serial):
    _, chunks = log_edges(serial)
    return any(line == TOKEN for part in chunks for line in part.splitlines())


def run_guest(work):
    path = work / "serial.log"
    with (work / "emulator.log").open("wb") as output:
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
                "file=probe.qcow2,if=virtio,format=qcow2,cache=directsync",
                "-drive",
                "file=seed.img,media=cdrom,format=raw,readonly=on",
                "-serial",
                "file:serial.log",
            ],
            cwd=work,
            stdout=output,
            stderr=output,
        )
        try:
            deadline = time.monotonic() + BOOT_SECONDS
            while time.monotonic() < deadline and child.poll() is None and not marker(path):
                time.sleep(1)
            exited = child.poll()
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)
    count, parts = log_edges(path)
    return {
        "serial_token": marker(path),
        "serial_bytes": count,
        "kernel_seen": any(re.search(rb"Linux version [0-9]", b, re.IGNORECASE) for b in parts),
        "cloud_init_seen": any(
            re.search(rb"cloud-init.{0,100}running", b, re.IGNORECASE) for b in parts
        ),
        "emulator_output_bytes": (work / "emulator.log").stat().st_size,
        "qemu_exit_before_stop": exited,
    }


def root_extent(table, disk_size):
    """Return one bounded GPT Linux root candidate as byte offset and length."""
    p = table["partitiontable"]
    sectors = p.get("sectorsize")
    if p.get("label") != "gpt" or p.get("unit") != "sectors" or sectors not in (512, 4096):
        raise ValueError("unrecognized synthetic guest partition table")
    result = []
    for row in p["partitions"]:
        start, size = row.get("start"), row.get("size")
        if type(start) is not int or type(size) is not int or start <= 0 or size <= 0:
            raise ValueError("invalid synthetic guest partition extent")
        offset, length = start * sectors, size * sectors
        if offset + length > disk_size:
            raise ValueError("synthetic partition exceeds disk")
        if row.get("type", "").lower() in LINUX_ROOT_TYPES and length >= MIN_ROOT:
            result.append((offset, length))
    if len(result) != 1:
        raise ValueError("no unique substantial synthetic Linux partition")
    return result[0]


def disk_query(work, verb, path):
    # Only fixed read operations against the disposable root; never use debugfs -w.
    if (
        verb not in ("cat", "stat")
        or not path.startswith("/")
        or not re.fullmatch(r"/[a-zA-Z0-9/_-]+(?:\.[a-zA-Z0-9]+)?", path)
    ):
        raise ValueError("unexpected synthetic disk query")
    x = subprocess.run(
        ["debugfs", "-R", f"{verb} {path}", "probe-root.ext4"],
        cwd=work,
        check=True,
        capture_output=True,
        timeout=10,
    )
    if len(x.stdout) > 4096:
        raise ValueError("unexpectedly large synthetic disk receipt")
    return x.stdout.strip()


def inspect_disk(work):
    info = subprocess.check_output(
        ["qemu-img", "info", "--output=json", "probe.qcow2"], cwd=work, timeout=10
    )
    size = json.loads(info)["virtual-size"]
    if type(size) is not int or not MIN_ROOT < size <= MAX_DISK:
        raise ValueError("synthetic guest disk outside allowed size")
    invoke(
        "qemu-img",
        "convert",
        "-f",
        "qcow2",
        "-O",
        "raw",
        "-S",
        "4096",
        "probe.qcow2",
        "probe.raw",
        cwd=work,
        timeout=45,
    )
    size_on_disk = (work / "probe.raw").stat().st_size
    if size_on_disk != size:
        raise ValueError("raw synthetic disk size changed")
    table = subprocess.check_output(["sfdisk", "--json", "probe.raw"], cwd=work, timeout=10)
    offset, length = root_extent(json.loads(table), size)
    invoke(
        "dd",
        "if=probe.raw",
        "of=probe-root.ext4",
        "bs=1M",
        f"skip={offset}",
        f"count={length}",
        "iflag=skip_bytes,count_bytes",
        "conv=sparse",
        "status=none",
        cwd=work,
        timeout=55,
    )
    if (work / "probe-root.ext4").stat().st_size != length or b"ID=ubuntu" not in disk_query(
        work, "cat", "/usr/lib/os-release"
    ).splitlines():
        raise ValueError("readback is not the synthetic Ubuntu root")
    return {
        "disk_read_verified": True,
        "seed_instance_on_disk": disk_query(work, "cat", "/var/lib/cloud/data/instance-id")
        == INSTANCE.encode("ascii"),
        "seed_instance_record_on_disk": b"Type: regular"
        in disk_query(work, "stat", f"/var/lib/cloud/instances/{INSTANCE}/user-data.txt"),
        "disk_token": disk_query(work, "cat", GUEST_PATH) == TOKEN,
    }


def diagnosis(data):
    if data["disk_token"]:
        return (
            "seed-and-serial-observed" if data["serial_token"] else "seed-ran-serial-token-missing"
        )
    if data["serial_token"]:
        return "serial-seen-disk-token-missing"
    if data["seed_instance_on_disk"] or data["seed_instance_record_on_disk"]:
        return "seed-identity-present-module-proof-missing"
    return "seed-identity-and-module-not-evidenced"


def main():
    with tempfile.TemporaryDirectory(prefix="relay-seed-probe-") as tmp:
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
        with (work / "base.img").open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != IMAGE_DIGEST:
                raise RuntimeError("pinned synthetic image mismatch")
        invoke(
            "qemu-img",
            "create",
            "-f",
            "qcow2",
            "-F",
            "qcow2",
            "-b",
            "base.img",
            "probe.qcow2",
            cwd=work,
            timeout=15,
        )
        seed(work)
        result = run_guest(work)
        try:
            result.update(inspect_disk(work))
        except (ValueError, OSError, subprocess.SubprocessError):
            result.update(disk_read_verified=False, diagnosis="guest-disk-readback-unverified")
            print(json.dumps(result, sort_keys=True), flush=True)
            raise
        result["diagnosis"] = diagnosis(result)
        print(json.dumps(result, sort_keys=True), flush=True)
        if result["diagnosis"] != "seed-and-serial-observed":
            raise RuntimeError(result["diagnosis"])


if __name__ == "__main__":
    main()
