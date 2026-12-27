"""Runnable default-off CLI entry point for `muster-pub` (design section 2 component 4).

Connects `muster_pub.Publisher` to `HubTransport.publisher_upload_adapter`, runs one or more
publish + heartbeat cycles, and exits cleanly.  Never starts automatically and never writes
to `/etc/muster` or systemd.
"""

from __future__ import annotations

import argparse
import fcntl
import os
import signal
import stat
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass

from . import hub_transport, muster_pub, muster_trust_files
from .muster_exec_cli import load_p256_private_key_file


@dataclass(frozen=True)
class PubCLIConfig:
    hub_url: str
    hub_bearer_token: str
    publisher_id: str
    spool_dir: str
    etc_dir: str
    stored_list_path: str
    signing_key_path: str
    host: str = "server"
    allow_loopback_http: bool = False
    trust_root_uid: int = 0
    interval_seconds: float = 300.0


def load_config_from_env(env: Mapping[str, str] | None = None) -> PubCLIConfig:
    src = os.environ if env is None else env

    def req(name: str) -> str:
        val = (src.get(name) or "").strip()
        if not val:
            raise ValueError(f"{name} is required")
        return val

    interval = float((src.get("MUSTER_PUB_INTERVAL_SECONDS") or "300").strip())
    if not (5.0 <= interval <= 3_600.0):
        raise ValueError("MUSTER_PUB_INTERVAL_SECONDS must be in [5, 3600]")
    return PubCLIConfig(
        hub_url=req("MUSTER_HUB_URL"),
        hub_bearer_token=req("MUSTER_HUB_BEARER_TOKEN"),
        publisher_id=req("MUSTER_PUBLISHER_ID"),
        spool_dir=req("MUSTER_SPOOL_DIR"),
        etc_dir=req("MUSTER_ETC_DIR"),
        stored_list_path=req("MUSTER_STORED_LIST"),
        signing_key_path=req("MUSTER_PUB_SIGNING_KEY_PEM"),
        host=(src.get("MUSTER_PUB_HOST") or "server").strip(),
        allow_loopback_http=(src.get("MUSTER_ALLOW_LOOPBACK_HTTP") or "").strip() == "1",
        trust_root_uid=int((src.get("MUSTER_TRUST_ROOT_UID") or "0").strip(), 10),
        interval_seconds=interval,
    )


def run_once(config: PubCLIConfig, *, read_bridge: bool = False) -> muster_pub.RunReport:
    """Execute one spool -> projection -> sign -> HPKE seal -> Hub upload + heartbeat pass."""
    signing_key = load_p256_private_key_file(config.signing_key_path)
    transport = hub_transport.HubTransport(
        config.hub_url,
        lambda: config.hub_bearer_token,
        allow_loopback_http=config.allow_loopback_http,
    )
    upload = transport.publisher_upload_adapter(config.publisher_id)
    publisher = muster_pub.Publisher(
        spool_dir=config.spool_dir,
        etc_dir=config.etc_dir,
        stored_list_path=config.stored_list_path,
        signing_key=signing_key,
        upload=upload,
        host=config.host,
        trust_root_uid=config.trust_root_uid,
        read_bridge=read_bridge,
    )
    if read_bridge:
        return _run_read_bridge(publisher, transport, config.stored_list_path)
    return publisher.run()


def _run_read_bridge(publisher, transport, stored_list_path):
    # One verified chain update and publish pass at a time. Lock the private
    # state directory rather than leaving a lockfile that could be replaced.
    if not os.path.isabs(stored_list_path):
        raise muster_pub.StateUnsafe("bridge state path must be absolute")
    directory = os.open(
        os.path.dirname(stored_list_path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    )
    try:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o777 != 0o700:
            raise muster_pub.StateUnsafe(
                "bridge state directory must be private and publisher-owned"
            )
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            changed, response, _etag = transport.fetch_latest_trust_chain(limit_response=True)
        except hub_transport.HubTransportError as exc:
            # Waiting for the first owner-approved enrollment is an idle pass.
            if (exc.status, exc.code) == (404, "no_trust_chain") and muster_pub.read_stored_list(
                stored_list_path
            ) is None:
                return muster_pub.RunReport()
            raise
        if not changed or response is None:
            raise muster_pub.StateUnsafe("bridge trust chain missing")
        publisher.sync_bridge_chain(response["blob_bytes"])
        return publisher.run()
    finally:
        os.close(directory)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="muster-pub", description="Muster server publisher CLI.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="Publish once and exit.")
    mode.add_argument("--poll", action="store_true", help="Publish periodically until stopped.")
    parser.add_argument(
        "--read-bridge",
        action="store_true",
        help="Sync owner trust and publish health readings only.",
    )
    args = parser.parse_args(argv)

    try:
        config = load_config_from_env()
    except ValueError as exc:
        print(f"muster-pub: configuration error: {exc}", file=sys.stderr)
        return 2

    def publish_pass() -> int:
        try:
            report = run_once(config, read_bridge=args.read_bridge)
        except hub_transport.HubTransportError as exc:
            print(f"muster-pub: Hub request failed ({exc.status})", file=sys.stderr)
        except (
            muster_pub.CanonicalError,
            muster_pub.ChainRefused,
            muster_pub.StateUnsafe,
            muster_trust_files.TrustFilesUnsafe,
            OSError,
            ValueError,
        ) as exc:
            print(f"muster-pub: publish pass refused ({type(exc).__name__})", file=sys.stderr)
        else:
            if args.read_bridge:
                print(
                    f"muster-pub: readings={len(report.readings)} missing={len(report.missing_sources)} "
                    f"refused={len(report.refused_sources)} pin_unsafe={report.pin_unsafe}"
                )
                if report.pin_unsafe or report.refused_sources:
                    return 1
            return 0
        return 1

    if args.once:
        return publish_pass()

    stop = False

    def _handle(_signum: int, _frame: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)

    while not stop:
        publish_pass()
        deadline = time.monotonic() + config.interval_seconds
        while not stop and time.monotonic() < deadline:
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
