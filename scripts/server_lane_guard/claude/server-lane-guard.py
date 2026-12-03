#!/usr/bin/python3
"""Claude Code PreToolUse lane guard for this server (fleet-hetzner-nbg1).

/mnt/fleet-extra/Code/<Repo> (also reached as /home/jay/Code/<Repo>) is the owner's
integration tree; task work belongs in /mnt/fleet-extra/apps/lanes/<Repo>/<seat>-<slug>
(also reached as /home/jay/apps/lanes; docs/protocols/lane-map.md, Server Hosts).

The classification is the Codex server guard's
(/home/jay/.codex/hooks/server-lane-guard/guard.py), reused unchanged.  Two Claude
differences:

- Claude's hook payload carries the shell's real cwd, so a Bash call is
  evaluated as if it began with `cd <cwd> &&`.  A call made from a lane needs
  no explicit cd; a call made from /home/jay/Code is still read-only only.
- A plain `lane ...` call is evaluated from /home/jay, so `lane new` works from
  the integration tree the session was opened in.

Any failure inside this wrapper (import error, bad payload) allows the call,
so a broken install cannot lock every Claude session out.  A classification
the guard itself cannot make is still a deny.

Test: /usr/bin/python3 -I -S /home/jay/.claude/hooks/test_server_lane_guard.py
"""
import importlib.util
import json
import os
import re
import shlex
import sys

GUARD = "/home/jay/.codex/hooks/server-lane-guard/guard.py"
# An optional leading AGENT_SEAT=<seat> assignment is allowed: it only names the
# seat the lane tool acts as, and the whole command must still match this pattern
# (no ; && | or redirects), so it cannot carry a second command.
# Spaces and tabs only, never a newline: a newline would let a second command ride along with the
# /home/jay cwd override and be classified from the wrong directory.
LANE_CALL = re.compile(r"^[ \t]*(?:AGENT_SEAT=[A-Za-z0-9_.-]+[ \t]+)?(?:lane|~/apps/lane|/home/jay/apps/lane|/home/jay/\.local/bin/lane)(?:[ \t]+[A-Za-z0-9_./:=@+-]+)*[ \t]*$")


def load_guard():
    spec = importlib.util.spec_from_file_location("server_lane_guard", GUARD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def claude_payload(payload):
    tool = payload.get("tool_name", "")
    inputs = payload.get("tool_input") or {}
    cwd = payload.get("cwd") or "/"
    if tool == "NotebookEdit":
        return {"tool_name": "Write", "cwd": cwd,
                "tool_input": {"file_path": inputs.get("notebook_path")}}
    if tool in {"Edit", "Write", "MultiEdit"}:
        return {"tool_name": "Write", "cwd": cwd,
                "tool_input": {"file_path": inputs.get("file_path")}}
    if tool == "Bash":
        command = inputs.get("command")
        if not isinstance(command, str):
            return payload
        if LANE_CALL.match(command):
            cwd = "/home/jay"
        if cwd.startswith("/") and "$" not in cwd and os.path.isdir(cwd):
            command = "cd %s && %s" % (shlex.quote(cwd), command)
        return {"tool_name": "Bash", "cwd": cwd, "tool_input": {"command": command}}
    return None


def main():
    try:
        payload = claude_payload(json.load(sys.stdin))
        if payload is None:
            return
        guard = load_guard()
    except Exception:
        return
    try:
        reason = guard.evaluate(payload)
    except Exception:
        reason = "Server lane guard could not classify this call.  Use a task lane and a simpler command."
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                         "permissionDecision": "deny", "permissionDecisionReason": reason}}))


if __name__ == "__main__":
    main()
