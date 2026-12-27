"""Copy explicit local health inputs into the ACL-protected Muster spool."""

from __future__ import annotations

import argparse
import os
import stat
import sys

from . import muster_pub, muster_spool

_MAX_REPORT_BYTES = 2 * 1024 * 1024


def _read_private_report(path: str) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or not 1 <= info.st_size <= _MAX_REPORT_BYTES
        ):
            raise muster_spool.SpoolUnsafe("unsafe health report")
        data = source.read(_MAX_REPORT_BYTES + 1)
        if len(data) > _MAX_REPORT_BYTES:
            raise muster_spool.SpoolUnsafe("health report exceeds cap")
        return data


def stage_readings(
    spool_dir: str, server_status: str, reduced_eavesdropper: str | None = None
) -> None:
    inputs = [(muster_spool.SERVER_STATUS, server_status)]
    if reduced_eavesdropper is not None:
        inputs.append((muster_spool.EAVESDROPPER_STATUS, reduced_eavesdropper))
    with muster_spool.Spool(spool_dir) as spool:
        for source, path in inputs:
            if not os.path.isabs(path):
                raise muster_spool.SpoolUnsafe("health report path must be absolute")
            report = muster_pub._parse_bridge_status(_read_private_report(path), source)
            projected, _stats = muster_pub.project_source(source, 1, report)
            spool.write_bytes(source, muster_pub.canonical_encode(projected))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stage existing health reports for the Muster bridge."
    )
    parser.add_argument("--server-status", required=True)
    parser.add_argument("--reduced-eavesdropper")
    parser.add_argument("--spool-dir", default=muster_spool.SPOOL_DIR_DEFAULT)
    args = parser.parse_args(argv)
    try:
        stage_readings(args.spool_dir, args.server_status, args.reduced_eavesdropper)
    except (
        OSError,
        muster_spool.SpoolUnsafe,
        muster_spool.SpoolWriteFailed,
        muster_pub.CanonicalError,
        muster_pub.ProjectionRefused,
    ) as exc:
        print(f"muster-spool: health staging refused ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
