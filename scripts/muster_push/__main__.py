"""CLI entry point for `python3 -m scripts.muster_push`."""

from __future__ import annotations

import signal
import sys

from .app import make_server
from .config import load_config_from_env


def main() -> int:
    try:
        config = load_config_from_env()
    except ValueError as exc:
        print(f"muster_push: configuration error: {exc}", file=sys.stderr)
        return 2
    server = make_server(config)

    def _stop(_signum: int, _frame: object) -> None:
        server.shutdown()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
