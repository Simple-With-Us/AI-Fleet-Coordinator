#!/usr/bin/env python3
"""Zero-secret lifecycle hook for Codex Cloud sessions (gated on CODEX_CLOUD or FLEET_CLOUD_HOOKS=1).

Local Mac and server Codex sessions are unaffected unless one of those flags is set.
Stdout emits a single JSON object with `hookSpecificOutput.additionalContext` and exits 0.
Never reads or emits credentials.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping


def is_cloud_session(env: Mapping[str, str]) -> bool:
    """True only when running in Codex Cloud or explicitly opted in via FLEET_CLOUD_HOOKS=1."""
    if env.get("FLEET_CLOUD_HOOKS") == "1":
        return True
    val = str(env.get("CODEX_CLOUD") or "").strip().lower()
    return val in ("1", "true", "yes")


def context_for_event(event: str, env: Mapping[str, str]) -> str:
    """Return concise onboarding or close-out context for the hook event."""
    _ = env
    norm = str(event or "").strip()
    if norm in ("SessionStart", "UserPromptSubmit"):
        return (
            "Codex Cloud lifecycle (host C):  request an Operator session letter (`letter_request` "
            "once live) and rename this thread to `<PAIR>.<GEN>.C: Title` before opening a PR.\u00a0 "
            "Run one targeted `recall_search` at turn start, claim work in Linear and post in Zulip "
            "`#Work-In-Progress` (pass your native `session` id on writes), use `gr_*` for PRs with "
            "`[CODEX:\u200a\u200a\u200a<PAIR>.<GEN>.C] Title` and manual `@kody start-review`, and "
            "keep secrets out of all outputs."
        )
    if norm == "Stop":
        return (
            "Codex Cloud close-out checklist:  (1) write your plan/handoff/completion note with "
            "`notes_create` (native `session` id, Title Case, America/Chicago AM/PM with no zone "
            "label, U+00A0+space sentence gaps, `OPS` never `FLEET`);\u00a0 (2) check Fleet Recall "
            "for duplicates and call `recall_contribute` only for durable lessons;\u00a0 (3) update "
            "Linear status/comment and post a Zulip `#Work-In-Progress` close-out naming every PR."
        )
    return ""


def main(stdin=sys.stdin, stdout=sys.stdout, env: Mapping[str, str] | None = None) -> int:
    active_env = os.environ if env is None else env
    if not is_cloud_session(active_env):
        return 0
    event = ""
    try:
        raw = stdin.read()
        if raw.strip():
            payload = json.loads(raw)
            if isinstance(payload, dict):
                event = str(payload.get("hook_event_name") or payload.get("event") or "")
    except (ValueError, OSError):
        event = ""
    if not event and len(sys.argv) > 1:
        event = sys.argv[1]
    text = context_for_event(event, active_env)
    if text:
        out = {
            "hookSpecificOutput": {
                "hookEventName": event,
                "additionalContext": text,
            }
        }
        stdout.write(json.dumps(out) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
