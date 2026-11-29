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
from simple_tools.zcode_review_bridge import read_config


def check(e, resolve, expected):
    if (
        not isinstance(e, dict)
        or e.get("host") != "mac"
        or e.get("letter") != expected["letter"]
        or e.get("generation") != expected["generation"]
        or e.get("sessionId") != expected["sessionId"]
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
    target = WR.Target(
        session_id=expected["sessionId"],
        letter=expected["letter"],
        host="mac",
        generation=expected["generation"],
    )
    return WR.holds(
        row, target, "ZC", re.compile(r"^sess_[A-Za-z0-9._-]+$")
    ) is True and WR._pr_bound(row, e["repo"] + "#" + str(e["number"]), expected["generation"])


def main():
    source = "request"
    try:
        raw = sys.stdin.buffer.read(16385)
        if len(raw) > 16384:
            raise ValueError("size")
        event = json.loads(raw)
        source = "target.json"
        expected = read_config()
        source = "authoritative-registry"
        ok = check(
            event,
            lambda: RA.call(
                _registry_env(os.environ),
                "resolve",
                {"platform": "zcode", "letter": expected["letter"]},
                timeout=WR.REGISTRY_TIMEOUT,
            ),
            expected,
        )
    except Exception:
        # Stable source name only: exception text can contain private registry data.
        print(json.dumps({"allowed": False, "error": "owner-source-unavailable", "source": source}))
        return 3
    print(json.dumps({"allowed": ok}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
