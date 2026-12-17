"""Command line entry point for the Muster Hub.

Run from the repository root as:

    python3 -m scripts.muster_hub init-db
    python3 -m scripts.muster_hub serve

Configuration comes only from the environment (see config.py); both
commands refuse to run when the required variables are missing.
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from muster_hub import app, config, db  # noqa: E402  (path bootstrap above)


def _init_db() -> int:
    try:
        cfg = config.from_env(need_bind=False)
    except config.ConfigError as err:
        print(f"muster_hub: {err}", file=sys.stderr)
        return 2
    database = db.Database(cfg.db_path)
    try:
        version = database.schema_version()
    finally:
        database.close()
    print(f"Muster Hub database ready at {cfg.db_path}.\u00a0Schema version {version}.")
    return 0


def _serve() -> int:
    try:
        cfg = config.from_env()
    except config.ConfigError as err:
        print(f"muster_hub: {err}", file=sys.stderr)
        return 2
    database = db.Database(cfg.db_path)
    server = app.make_server(cfg, db=database)
    print(f"Muster Hub listening on {cfg.bind_host}:{cfg.bind_port}.\u00a0Stop with Ctrl+C.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Muster Hub stopping.")
    finally:
        server.server_close()
        database.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="muster_hub", description="The Muster Hub relay service.")
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="command")
    subparsers.add_parser("init-db", help="Create and migrate the hub database, then exit.")
    subparsers.add_parser("serve", help="Serve the hub HTTP API until interrupted.")
    args = parser.parse_args(argv)
    handlers = {"init-db": _init_db, "serve": _serve}
    return handlers[args.command]()


if __name__ == "__main__":
    sys.exit(main())
