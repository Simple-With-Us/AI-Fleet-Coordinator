#!/usr/bin/env python3
"""Operator Linear token refresh: the command a scheduler runs.

Dry run by default: it reads the cache, reports which seats would be refreshed and writes the
Muster status file.  `--apply` is the only mode that asks Linear for a token or writes the cache.

Credentials come from Infisical only (project from OPERATOR_LINEAR_INFISICAL_PROJECT, folder
/linear by default, names LINEAR_<SEAT>_CLIENT_ID and LINEAR_<SEAT>_CLIENT_SECRET) through
scripts/fleet_infisical.py.  There is no file or environment fallback for the pair.  Nothing
here prints, logs or stores a credential or token value: output names seats and outcomes.

The cache directory has no default: pass --cache-dir or set OPERATOR_LINEAR_CACHE_DIR, or the
run exits 2.  The status file path comes from OPERATOR_LINEAR_STATUS_PATH when set.

Exit codes: 0 ok, 1 at least one seat failed, 2 refused before any work (config or access).
"""

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

try:
    from . import refresh as R
except ImportError:  # run as a script or from the tests' directory
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import refresh as R

DEFAULT_STATUS = "~/.local/state/fleet-tools/linear-token-status.json"
DEFAULT_FOLDER = "/linear"
PROJECT_ENV = "OPERATOR_LINEAR_INFISICAL_PROJECT"
FOLDER_ENV = "OPERATOR_LINEAR_INFISICAL_PATH"
CACHE_ENV = "OPERATOR_LINEAR_CACHE_DIR"
STATUS_ENV = "OPERATOR_LINEAR_STATUS_PATH"
ACCOUNT_ENV = "OPERATOR_LINEAR_TOKEN_ACCOUNT"
PILOT_SEAT = "BF-TRADER"
# Empty by design. Host configuration cannot activate qualified evidence. A separate
# reviewed source change may pin an independently verified (viewer ID, workspace ID).
REVIEWED_IDENTITIES = {}
# The consumer's own scoped, read-only Infisical service token for Fleet-OPS /linear, kept in the
# host's token store (the Mac's login keychain).  launchd cannot carry it in the plist, so when the
# environment has no token the run resolves it from the store, the house pattern (infisical-scoped).
DEFAULT_ACCOUNT = "fleet-doctor-linear-ro"


class Refusal(Exception):
    pass


def cache_seats(cache_dir):
    """Seats that already have a cached token file, minus the skipped ones."""
    out = []
    for p in sorted(Path(cache_dir).glob("*.token")):
        try:
            seat = R.seat_code(p.stem)
        except R.LinearTokenError:
            continue
        if seat not in R.SKIP_SEATS:
            out.append(seat)
    return out


def infisical_loader(env, seats, fetch=None):
    """Return loader(seat) -> (client_id, secret), reading only the named seat pairs, once."""
    project = env.get(PROJECT_ENV, "").strip()
    if not project:
        raise Refusal("Infisical project not configured (" + PROJECT_ENV + ")")
    folder = env.get(FOLDER_ENV, "").strip() or DEFAULT_FOLDER
    if fetch is None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        import fleet_infisical

        try:
            token_name = fleet_infisical.project_token_name(
                fleet_infisical.project_name_for_id(project, env)
            )
        except Exception as e:  # the message could name a binding: report the type only
            raise Refusal("Infisical project binding refused: " + type(e).__name__)
        if (env.get(token_name) or "").strip():
            fetch = fleet_infisical.fetch_project
        else:
            account = env.get(ACCOUNT_ENV, "").strip() or DEFAULT_ACCOUNT
            try:
                token, status = fleet_infisical.token_from_store(account, env)
            except Exception as e:
                raise Refusal("Infisical store read refused: " + type(e).__name__)
            if not token:
                raise Refusal("Infisical token unavailable from the store (" + status + ")")

            def fetch(project, folder, env, names=None, _token=token):
                return fleet_infisical.fetch_project(
                    project, folder, env, token=_token, names=names
                )

    names = sorted(
        "LINEAR_" + R.seat_code(s).replace("-", "_") + suffix
        for s in seats
        for suffix in ("_CLIENT_ID", "_CLIENT_SECRET")
    )
    try:
        values = fetch(project, folder, env, names=names)
    except Exception as e:  # the message could carry a credential: report the type only
        raise Refusal("Infisical read refused: " + type(e).__name__)

    def loader(seat):
        key = "LINEAR_" + R.seat_code(seat).replace("-", "_")
        return values.get(key + "_CLIENT_ID"), values.get(key + "_CLIENT_SECRET")

    return loader


def write_status(path, report):
    p = Path(path).expanduser()
    if p.parent.is_symlink():
        raise OSError("status directory is a symlink")
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if p.parent.is_symlink():
        raise OSError("status directory is a symlink")
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".linear-token-status.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(report, indent=1, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
        dfd = os.open(p.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def run(argv=None, env=None, post=R.default_post, fetch=None, now=None):
    env = os.environ if env is None else env
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true", help="mint and write tokens (default: dry run)")
    ap.add_argument("--cache-dir", default=env.get(CACHE_ENV) or "")
    ap.add_argument("--status-path", default=env.get(STATUS_ENV) or DEFAULT_STATUS)
    ap.add_argument(
        "--seats", default="", help="comma list; default: seats with a cached token file"
    )
    a = ap.parse_args(argv)
    if not a.cache_dir:
        print("refused: no cache directory (--cache-dir or " + CACHE_ENV + ")")
        return 2
    cache_dir = Path(a.cache_dir).expanduser()
    try:
        seats = [R.seat_code(s.strip()) for s in a.seats.split(",") if s.strip()] or cache_seats(
            cache_dir
        )
    except R.LinearTokenError:
        print("refused: --seats holds an invalid seat code")
        return 2
    seats = [s for s in seats if s not in R.SKIP_SEATS]
    if not seats:
        print(
            "refused: no seats to refresh (empty or wrong cache directory, or --seats names only skipped seats)"
        )
        return 2
    now = time.time() if now is None else now
    results, code = {}, 0
    receipts = {}
    expected = REVIEWED_IDENTITIES if a.apply else {}
    try:
        if a.apply:
            loader = infisical_loader(env, seats, fetch)
            results = R.refresh_all(
                seats, cache_dir, loader, post, now, expected=expected, receipts=receipts
            )
        else:
            results = {
                s: (
                    "would refresh" if R.needs_refresh(R.read_cached(cache_dir, s), now) else "kept"
                )
                for s in seats
            }
        if any(v.startswith("failed") for v in results.values()):
            code = 1
    except Refusal as e:
        results, code = {"refused": str(e)}, 2
    report = R.status_report(seats, cache_dir, now)
    report.update(
        {"mode": "apply" if a.apply else "dry-run", "ran_at": int(now), "results": results}
    )
    if PILOT_SEAT in seats and PILOT_SEAT in expected:
        receipt = receipts.get(PILOT_SEAT)
        if receipt is not None:
            cached = R.read_cached(cache_dir, PILOT_SEAT)
            if (
                not isinstance(cached, dict)
                or cached.get("cache_generation") != receipt["cacheGeneration"]
            ):
                receipt = None
        report["refreshEvidence"] = {
            "schemaVersion": 1,
            "seats": {PILOT_SEAT: receipt or {"state": "unknown"}},
        }
    try:
        write_status(a.status_path, report)
    except OSError:
        print("status file not written")
        code = code or 1
    for k in sorted(results):
        print("%s: %s" % (k, results[k]))
    print("alerts: " + (",".join(report["alerts"]) or "none"))
    return code


if __name__ == "__main__":
    sys.exit(run())
