"""Synthetic start guard. No network, no production paths, no provider calls."""

import hashlib
import json
import os
import sys
import time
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
    chosen = select(ROOT)
    if sys.argv[1:] == ["preflight"]:
        return
    if sys.argv[1:] != ["intake"]:
        raise ValueError("unknown test mode")
    # The marker is a non-network substitute for beginning request intake.
    (state / "intake").write_text(chosen)
    while True:
        time.sleep(2)


if __name__ == "__main__":
    main()
