"""One read using the existing authoritative registry client, no local registry."""

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str((Path.home() / ".local/bin/simple-chat").resolve().parent))
from simple_tools import registry_api as RA
from simple_tools import wake_router as WR
from simple_tools.claude_wake import _registry_env

EXPECTED = "sess_0c411062-620e-4acf-8b5d-e55d5e246af1"


def check(e, resolve):
    if (
        not isinstance(e, dict)
        or e.get("host") != "mac"
        or e.get("letter") != "MM"
        or e.get("generation") != 2
        or e.get("sessionId") != EXPECTED
    ):
        return False
    if (
        not isinstance(e.get("repo"), str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", e["repo"])
        or type(e.get("number")) is not int
        or e["number"] < 1
    ):
        return False
    row = resolve()
    target = WR.Target(session_id=EXPECTED, letter="MM", host="mac", generation=2)
    return WR.holds(
        row, target, "ZC", re.compile(r"^sess_[A-Za-z0-9._-]+$")
    ) is True and WR._pr_bound(row, e["repo"] + "#" + str(e["number"]), 2)


if __name__ == "__main__":
    try:
        raw = sys.stdin.buffer.read(16385)
        if len(raw) > 16384:
            raise ValueError("size")
        ok = check(
            json.loads(raw),
            lambda: RA.call(
                _registry_env(os.environ),
                "resolve",
                {"platform": "zcode", "letter": "MM"},
                timeout=WR.REGISTRY_TIMEOUT,
            ),
        )
    except Exception:
        ok = False
    print(json.dumps({"allowed": ok}))
