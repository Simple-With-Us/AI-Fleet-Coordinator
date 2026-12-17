"""Compare baseline and candidate Operator apply using only synthetic inputs."""

import contextlib
import importlib
import io
import json
import os
import stat
import sys
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

NOW = 1_800_000_000
SEAT = "BF-TRADER"


def exercise(source, mode, expectations):
    sys.path.insert(0, str(source))
    try:
        run = importlib.import_module("run")
        refresh = importlib.import_module("refresh")
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(refresh.time, "time", return_value=NOW),
        ):
            root = Path(temporary)
            cache = root / "cache"
            status = root / "status" / "report.json"
            original = {
                "access_token": "fixture-old",
                "token_type": "Bearer",
                "scope": "read write",
                "expires_at": NOW + (20 * 86400 if mode == "kept" else 100),
                "viewer": {"name": "Fixture"},
                "preserved_field": "fixture",
            }
            refresh.write_cached(cache, SEAT, original)
            calls = []

            def fetch(project, folder, env, names=None):
                calls.append(("loader", project, folder, sorted(names)))
                return {
                    "LINEAR_BF_TRADER_CLIENT_ID": "fixture-app",
                    "LINEAR_BF_TRADER_CLIENT_SECRET": "fixture-secret",
                }

            def post(url, body, headers):
                calls.append(("post", url, body, headers))
                if url == refresh.TOKEN_URL:
                    if mode == "provider-refused":
                        raise refresh.LinearTokenError("fixture refusal", status=400)
                    return {
                        "access_token": "fixture-new",
                        "expires_in": 2591999,
                        "scope": "read write app:assignable",
                    }
                return {"data": {"viewer": {"name": "Fixture"}}}

            output = io.StringIO()
            env = {run.PROJECT_ENV: "fixture-project", **expectations}
            args = ["--cache-dir", str(cache), "--status-path", str(status), "--seats", SEAT]
            if mode != "dry-run":
                args.append("--apply")
            with contextlib.redirect_stdout(output):
                result = run.run(args, env=env, post=post, fetch=fetch, now=NOW)
            cached = refresh.cache_path(cache, SEAT)
            assert "refreshEvidence" not in json.loads(status.read_bytes())
            assert "cache_generation" not in json.loads(cached.read_bytes())
            return (
                result,
                calls,
                output.getvalue(),
                status.read_bytes(),
                cached.read_bytes(),
                tuple(stat.S_IMODE(os.stat(p).st_mode) for p in (cache, status, cached)),
            )
    finally:
        sys.path.pop(0)
        sys.modules.pop("run", None)
        sys.modules.pop("refresh", None)


def main(baseline, candidate):
    modes = ("refreshed", "kept", "provider-refused", "dry-run")
    viewer = "OPERATOR_LINEAR_BF_TRADER_EXPECTED_VIEWER_ID"
    workspace = "OPERATOR_LINEAR_BF_TRADER_EXPECTED_WORKSPACE_ID"
    policies = (
        {},
        {viewer: "invalid"},
        {viewer: str(uuid.UUID(int=10)), workspace: str(uuid.UUID(int=20))},
    )
    for mode in modes:
        for policy in policies:
            before = exercise(baseline, mode, policy)
            after = exercise(candidate, mode, policy)
            for name, left, right in zip(
                ("exit", "calls", "stdout", "status bytes", "cache bytes", "modes"), before, after
            ):
                if left != right:
                    raise AssertionError(f"{mode}: {name} differs")
    print(
        f"{len(modes) * len(policies)} baseline comparisons passed: calls, exit, stdout, status/cache bytes and file modes match."
    )


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
