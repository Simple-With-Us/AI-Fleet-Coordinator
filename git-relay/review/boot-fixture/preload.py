"""Preload the disposable guest fixture without cloud-init.

This module edits only the copied synthetic disk for the review workflow. It never
touches a mounted or production filesystem.
"""

import json
import re
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURES = {
    "guard.py": "/opt/relay-synthetic/guard.py",
    "exercise.py": "/opt/relay-synthetic/exercise.py",
    "relay-synthetic.service": "/etc/systemd/system/relay-synthetic.service",
    "relay-synthetic-exercise.service": "/etc/systemd/system/relay-synthetic-exercise.service",
}
ENABLE_LINK = "/etc/systemd/system/multi-user.target.wants/relay-synthetic-exercise.service"
DISABLE_CLOUD_INIT = "/etc/cloud/cloud-init.disabled"
LINUX_ROOT_TYPES = {
    "0fc63daf-8483-4772-8e79-3d69d8477de4",
    "4f68bce3-e8cd-4db1-96e7-fbcaf984b709",
}
MAX_DISK = 6 * 1024**3
MIN_ROOT = 128 * 1024**2


class PreloadError(RuntimeError):
    """Fixed failure without guest content."""


def invoke(*args, cwd, timeout):
    subprocess.run(args, check=True, cwd=cwd, timeout=timeout)


def root_extent(table, disk_size):
    """Return the one bounded GPT Linux root extent as byte offset and length."""
    partition_table = table["partitiontable"]
    sectors = partition_table.get("sectorsize")
    if (
        partition_table.get("label") != "gpt"
        or partition_table.get("unit") != "sectors"
        or sectors not in (512, 4096)
    ):
        raise PreloadError("unrecognized synthetic guest partition table")
    roots = []
    for row in partition_table["partitions"]:
        start, size = row.get("start"), row.get("size")
        if type(start) is not int or type(size) is not int or start <= 0 or size <= 0:
            raise PreloadError("invalid synthetic guest partition extent")
        offset, length = start * sectors, size * sectors
        if offset + length > disk_size:
            raise PreloadError("synthetic partition exceeds disk")
        if row.get("type", "").lower() in LINUX_ROOT_TYPES and length >= MIN_ROOT:
            roots.append((offset, length))
    if len(roots) != 1:
        raise PreloadError("no unique substantial synthetic Linux partition")
    return roots[0]


def debugfs(image, command, *, write=False, combined=False):
    args = ["debugfs"]
    if write:
        args.append("-w")
    args.extend(["-R", command, str(image)])
    result = subprocess.run(args, check=True, capture_output=True, timeout=15)
    if len(result.stdout) + len(result.stderr) > 8192:
        raise PreloadError("unexpectedly large synthetic disk response")
    return result.stdout + result.stderr if combined else result.stdout


def entry_type(image, path):
    if not path.startswith("/") or not re.fullmatch(r"/[a-zA-Z0-9/_.-]+", path):
        raise PreloadError("unexpected synthetic guest path")
    out = debugfs(image, f"stat {path}", combined=True).decode("utf-8", "replace")
    if "File not found" in out:
        return None
    for kind in ("directory", "regular", "symlink"):
        if f"Type: {kind}" in out:
            return kind
    raise PreloadError("unrecognized synthetic guest entry")


def ensure_directory(image, path):
    current = ""
    for part in path.strip("/").split("/"):
        current += "/" + part
        kind = entry_type(image, current)
        if kind is None:
            debugfs(image, f"mkdir {current}", write=True)
            kind = entry_type(image, current)
        if kind != "directory":
            raise PreloadError("unsafe synthetic fixture directory")


def install_file(image, source, destination):
    ensure_directory(image, str(Path(destination).parent))
    if entry_type(image, destination) is not None:
        raise PreloadError("synthetic fixture destination already exists")
    debugfs(image, f"write {source} {destination}", write=True)
    if debugfs(image, f"cat {destination}") != source.read_bytes():
        raise PreloadError("synthetic fixture readback mismatch")


def install_link(image, link, target):
    ensure_directory(image, str(Path(link).parent))
    kind = entry_type(image, link)
    if kind is not None:
        raise PreloadError("synthetic enable link already exists")
    debugfs(image, f"symlink {link} {target}", write=True)
    out = debugfs(image, f"stat {link}").decode("utf-8", "replace")
    if f'Fast link dest: "{target}"' not in out:
        raise PreloadError("synthetic enable link readback mismatch")


def install_fixture(image):
    for name, destination in FIXTURES.items():
        install_file(image, HERE / name, destination)
    with tempfile.NamedTemporaryFile() as empty:
        install_file(image, Path(empty.name), DISABLE_CLOUD_INIT)
    install_link(image, ENABLE_LINK, FIXTURES["relay-synthetic-exercise.service"])


def preload_guest(work):
    """Convert the copied disk, install the fixed fixture, verify it, and convert back."""
    info = subprocess.check_output(
        ["qemu-img", "info", "--output=json", "guest.qcow2"], cwd=work, timeout=15
    )
    size = json.loads(info)["virtual-size"]
    if type(size) is not int or not MIN_ROOT < size <= MAX_DISK:
        raise PreloadError("synthetic guest disk outside allowed size")
    invoke(
        "qemu-img",
        "convert",
        "-f",
        "qcow2",
        "-O",
        "raw",
        "-S",
        "4096",
        "guest.qcow2",
        "guest.raw",
        cwd=work,
        timeout=60,
    )
    if (work / "guest.raw").stat().st_size != size:
        raise PreloadError("raw synthetic disk size changed")
    table = subprocess.check_output(["sfdisk", "--json", "guest.raw"], cwd=work, timeout=15)
    offset, length = root_extent(json.loads(table), size)
    invoke(
        "dd",
        "if=guest.raw",
        "of=root.ext4",
        "bs=1M",
        f"skip={offset}",
        f"count={length}",
        "iflag=skip_bytes,count_bytes",
        "conv=sparse",
        "status=none",
        cwd=work,
        timeout=90,
    )
    root = work / "root.ext4"
    if (
        root.stat().st_size != length
        or b"ID=ubuntu" not in debugfs(root, "cat /usr/lib/os-release").splitlines()
    ):
        raise PreloadError("readback is not the synthetic Ubuntu root")
    install_fixture(root)
    invoke(
        "dd",
        "if=root.ext4",
        "of=guest.raw",
        "bs=1M",
        f"seek={offset}",
        f"count={length}",
        "oflag=seek_bytes",
        "conv=notrunc,sparse",
        "status=none",
        cwd=work,
        timeout=90,
    )
    invoke(
        "dd",
        "if=guest.raw",
        "of=verify.ext4",
        "bs=1M",
        f"skip={offset}",
        f"count={length}",
        "iflag=skip_bytes,count_bytes",
        "conv=sparse",
        "status=none",
        cwd=work,
        timeout=90,
    )
    verify = work / "verify.ext4"
    for name, destination in FIXTURES.items():
        if debugfs(verify, f"cat {destination}") != (HERE / name).read_bytes():
            raise PreloadError("final synthetic fixture readback mismatch")
    if entry_type(verify, DISABLE_CLOUD_INIT) != "regular":
        raise PreloadError("cloud-init disable marker missing")
    out = debugfs(verify, f"stat {ENABLE_LINK}").decode("utf-8", "replace")
    if f'Fast link dest: "{FIXTURES["relay-synthetic-exercise.service"]}"' not in out:
        raise PreloadError("final synthetic enable link readback mismatch")
    invoke(
        "qemu-img",
        "convert",
        "-f",
        "raw",
        "-O",
        "qcow2",
        "guest.raw",
        "guest-preloaded.qcow2",
        cwd=work,
        timeout=60,
    )
    (work / "guest-preloaded.qcow2").replace(work / "guest.qcow2")
