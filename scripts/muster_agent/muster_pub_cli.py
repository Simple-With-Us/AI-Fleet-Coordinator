"""Runnable default-off CLI entry point for `muster-pub` (design section 2 component 4).

Connects `muster_pub.Publisher` to `HubTransport.publisher_upload_adapter`, runs one or more
publish + heartbeat cycles, and exits cleanly.  Never starts automatically and never writes
to `/etc/muster` or systemd.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass

from . import hub_transport, muster_pub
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


def run_once(config: PubCLIConfig) -> muster_pub.RunReport:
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
    )
    return publisher.run()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="muster-pub", description="Muster server publisher CLI.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="Publish once and exit.")
    mode.add_argument("--poll", action="store_true", help="Publish periodically until stopped.")
    args = parser.parse_args(argv)

    try:
        config = load_config_from_env()
    except ValueError as exc:
        print(f"muster-pub: configuration error: {exc}", file=sys.stderr)
        return 2

    if args.once:
        run_once(config)
        return 0

    stop = False

    def _handle(_signum: int, _frame: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)

    while not stop:
        try:
            run_once(config)
        except hub_transport.HubTransportError:
            pass
        deadline = time.monotonic() + config.interval_seconds
        while not stop and time.monotonic() < deadline:
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
