"""Fleet lifecycle hooks for cloud agent sessions (AFC-1085).

    cloud_session.py session-start | prompt | stop

Each reads the hook JSON on stdin and may write hook JSON on stdout.  It calls no service and
reads no credential:  it only tells the model what to do with the fleet tools it already has.

It does nothing unless CLAUDE_CODE_REMOTE is "true", so a Mac or server session that loads the
same plugin is untouched.  FLEET_CLOUD_HOOKS=1 forces it on and 0 turns it off.  Every failure
exits 0 and says nothing:  a hook must never break a session.

The same invocation can be registered twice (the plugin, and the user settings the cloud setup
script writes), so a repeat of one event within DEDUPE_SECONDS is ignored.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

DEDUPE_SECONDS = 20
LETTER_ASK_SECONDS = 600
RULES_MARKER = "<!-- fleet-cloud:begin -->"

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
RELAY_WRITES = {
    "gr_open_pr",
    "gr_merge_pr",
    "gr_wf_file_put",
    "gr_wf_files_put",
    "gr_wf_file_patch",
    "gr_wf_file_delete",
    "gr_wf_file_rename",
    "gr_wf_merge_guarded",
}
GIT_WRITE = re.compile(r"\bgit\b[^\n|;&]*?\b(?:commit|push)\b")
# The close-out steps a transcript can prove, by fleet tool name.
CLOSEOUT = {
    "Linear status or comment": {"linear_status", "linear_comment", "linear_save_comment"},
    "Zulip close-out": {"zulip_post", "zulip_reply"},
    "Apple Note": {"notes_create", "notes_update", "notes_log"},
}


def enabled(env) -> bool:
    flag = env.get("FLEET_CLOUD_HOOKS")
    if flag in ("0", "1"):
        return flag == "1"
    return env.get("CLAUDE_CODE_REMOTE") == "true"


def claude_dir(env) -> Path:
    return (Path(env["HOME"]) if env.get("HOME") else Path.home()) / ".claude"


def state_dir(env) -> Path:
    return claude_dir(env) / "fleet" / "state"


def read_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_state(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def is_repeat(env, event: str, raw: str, now: float) -> bool:
    key = hashlib.sha256(f"{event}\0{raw}".encode()).hexdigest()[:24]
    marker = state_dir(env) / f"seen-{key}"
    marker.parent.mkdir(parents=True, exist_ok=True)
    try:
        # Exclusive create:  of two copies started together, exactly one wins.
        os.close(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        if now - marker.stat().st_mtime < DEDUPE_SECONDS:
            return True
    os.utime(marker, (now, now))
    return False


def session_id(env, payload: dict) -> str:
    """The claude.ai spelling (session_...) when there is one, else the hook's own id."""
    remote = env.get("CLAUDE_CODE_REMOTE_SESSION_ID", "")
    if remote.startswith("cse_"):
        return "session_" + remote[len("cse_") :]
    return remote or str(payload.get("session_id") or "")


def context(event: str, text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def rules_installed(env) -> bool:
    try:
        return RULES_MARKER in (claude_dir(env) / "CLAUDE.md").read_text(encoding="utf-8")
    except OSError:
        return False


def session_start(env, payload: dict) -> dict:
    seat = env.get("AGENT_SEAT") or "CLAUDE"
    head = (
        f"[fleet cloud] Host C.\u00a0 Seat {seat}.\u00a0 This session's id is "
        f"{session_id(env, payload) or 'unknown'}."
    )
    if rules_installed(env):
        return context("SessionStart", head + "\u00a0 Follow the Fleet cloud session rules now.")
    rules = Path(__file__).with_name("rules.md").read_text(encoding="utf-8")
    return context("SessionStart", f"{head}\n\n{rules}")


def prompt(env, payload: dict, now: float) -> dict:
    text = "[fleet cloud] Before acting:\u00a0 recall_search this topic and check zulip_inbox."
    path = state_dir(env) / "letter-ask.json"
    if now - float(read_state(path).get("at") or 0) >= LETTER_ASK_SECONDS:
        write_state(path, {"at": now})
        text += (
            "\u00a0 If the chat title has no letter, ask with letter_request (when that tool "
            "exists) and keep the title `??: Words` until one is issued."
        )
    return context("UserPromptSubmit", text)


def tool_uses(transcript: Path):
    with transcript.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                record = json.loads(line)
                blocks = record["message"]["content"]
            except (ValueError, KeyError, TypeError):
                continue
            if record.get("type") != "assistant" or not isinstance(blocks, list):
                continue
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    yield str(block.get("name") or ""), block.get("input") or {}


def is_work(name: str, args: dict) -> bool:
    if name in EDIT_TOOLS:
        target = str(args.get("file_path") or args.get("notebook_path") or "")
        return not target.startswith("/tmp/")
    if name == "Bash":
        return bool(GIT_WRITE.search(str(args.get("command") or "")))
    return name.rsplit("__", 1)[-1] in RELAY_WRITES


def missing_closeout(transcript: Path) -> list[str] | None:
    """The close-out steps not seen since the last piece of work;  None when there was no work."""
    done: set[str] | None = None
    for name, args in tool_uses(transcript):
        if is_work(name, args):
            done = set()
        elif done is not None:
            short = name.rsplit("__", 1)[-1]
            done.update(step for step, tools in CLOSEOUT.items() if short in tools)
    if done is None:
        return None
    return [step for step in CLOSEOUT if step not in done]


def stop(env, payload: dict) -> dict | None:
    """Ask for the close-out once per unit of work, never twice in a row."""
    if payload.get("stop_hook_active"):
        return None
    transcript = Path(str(payload.get("transcript_path") or ""))
    if not transcript.is_file():
        return None
    missing = missing_closeout(transcript)
    if missing is None:
        return None
    sid = re.sub(r"[^A-Za-z0-9_-]", "", session_id(env, payload)) or "session"
    path = state_dir(env) / f"closeout-{sid}.json"
    if not missing:
        write_state(path, {"reminded": False})
        return None
    if read_state(path).get("reminded"):
        return None
    write_state(path, {"reminded": True})
    return {
        "decision": "block",
        "reason": (
            "[fleet cloud close-out] Not seen since your last change:\u00a0 "
            f"{', '.join(missing)}.\u00a0 If this work unit is finished, do those now (and "
            "recall_contribute a durable lesson if there is one).\u00a0 If it is not finished, "
            "say what is pending in one line and stop."
        ),
    }


def main(argv: list[str], stdin, stdout, env, now: float | None = None) -> int:
    try:
        event = argv[0] if argv else ""
        if event not in ("session-start", "prompt", "stop") or not enabled(env):
            return 0
        raw = stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            return 0
        now = time.time() if now is None else now
        if is_repeat(env, event, raw, now):
            return 0
        if event == "session-start":
            out = session_start(env, payload)
        elif event == "prompt":
            out = prompt(env, payload, now)
        else:
            out = stop(env, payload)
        if out:
            stdout.write(json.dumps(out) + "\n")
    except Exception:  # noqa: BLE001 - a hook must never break a session
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdin, sys.stdout, os.environ))
