"""Fail-closed entry point for the reviewed-main Relay reconciler unit.

The bootstrap can install the canonical service and timer before the steady-state
stager is reviewed.  The units are additionally gated on an explicit arming
receipt.  This entry point must never fall back to the mutable checkout or
perform a host effect before that stager exists.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from main_release_plan import Refused

ARM_RECEIPT = "reconciler-armed"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, help="sealed generation root")
    parser.add_argument("--repo", required=True, help="local Git object repository")
    args = parser.parse_args(argv)
    root = Path(args.root)
    repo = Path(args.repo)
    if not root.is_absolute() or not repo.is_absolute():
        raise Refused("absolute-reconciler-paths-required")
    if not (root / "state" / ARM_RECEIPT).is_file():
        raise Refused("main-reconciler-not-armed")
    raise Refused("main-reconciler-steady-state-not-reviewed")


if __name__ == "__main__":
    try:
        main()
    except Refused as exc:
        print(f"refusing: {exc}")
        raise SystemExit(2)
