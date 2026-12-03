#!/usr/bin/python3
"""Antigravity PreToolUse lane guard for this server (fleet-hetzner-nbg1).

/mnt/fleet-extra/Code/<Repo> (also reached as /home/jay/Code/<Repo>) is the owner's
integration tree; task work belongs in /mnt/fleet-extra/apps/lanes/<Repo>/<seat>-<slug>
(also reached as /home/jay/apps/lanes; docs/protocols/lane-map.md, Server Hosts).

The classification is the Codex server guard's
(/home/jay/.codex/hooks/server-lane-guard/guard.py), reused unchanged, the same way the
Claude adapter (/home/jay/.claude/hooks/server-lane-guard.py) does.  Antigravity differences:

- The payload is {"toolCall": {"name", "args"}, "cwd", ...}.  run_command carries
  args.CommandLine (and optionally args.Cwd); write_file / edit_file carry args.Path.
- A run_command is evaluated as if it began with `cd <cwd> &&`; a plain `lane ...` call
  is evaluated from /home/jay, so `lane new` works from the integration tree.
- A deny is {"decision": "deny", "reason": ...}; an allow is {}.  Both exit 0.

Any failure inside this wrapper (import error, bad payload) allows the call, so a broken
install cannot lock every session out.  A classification the guard itself cannot make
(evaluate raises) is a deny.

Test: /usr/bin/python3 -I -S /home/jay/.gemini/antigravity/hooks/test_server_lane_guard.py
"""
import importlib.util
import json
import os
import re
import shlex
import sys

GUARD = "/home/jay/.codex/hooks/server-lane-guard/guard.py"
# An optional leading AGENT_SEAT=<seat> assignment is allowed: it only names the seat the
# lane tool acts as, and the whole command must still match this pattern (no ; && | or
# redirects), so it cannot carry a second command.
# Spaces and tabs only, never a newline: a newline would let a second command ride along with the
# /home/jay cwd override and be classified from the wrong directory.
LANE_CALL = re.compile(r"^[ \t]*(?:AGENT_SEAT=[A-Za-z0-9_.-]+[ \t]+)?(?:lane|~/apps/lane|/home/jay/apps/lane|/home/jay/\.local/bin/lane)(?:[ \t]+[A-Za-z0-9_./:=@+-]+)*[ \t]*$")


def load_guard():
    spec = importlib.util.spec_from_file_location("server_lane_guard", GUARD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def first(mapping, *keys):
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def antigravity_payload(payload):
    call = payload.get("toolCall")
    if not isinstance(call, dict):
        call = {}
    tool = first(call, "name") or first(payload, "tool_name", "toolName") or ""
    args = call.get("args")
    if not isinstance(args, dict):
        args = payload.get("tool_input")
    if not isinstance(args, dict):
        args = payload.get("toolInput")
    if not isinstance(args, dict):
        args = {}
    cwd = first(args, "Cwd", "cwd") or first(payload, "cwd") or "/"
    if tool == "run_command":
        command = first(args, "CommandLine", "commandLine", "command", "cmd")
        if not isinstance(command, str):
            return None
        if LANE_CALL.match(command):
            cwd = "/home/jay"
        if cwd.startswith("/") and "$" not in cwd and os.path.isdir(cwd):
            command = "cd %s && %s" % (shlex.quote(cwd), command)
        return {"tool_name": "Bash", "cwd": cwd, "tool_input": {"command": command}}
    if tool in {"write_file", "edit_file"}:
        target = first(args, "Path", "path", "file_path")
        return {"tool_name": "Write", "cwd": cwd, "tool_input": {"file_path": target}}
    return None


def main():
    try:
        payload = antigravity_payload(json.load(sys.stdin))
        if payload is None:
            print("{}")
            return
        guard = load_guard()
    except Exception:
        print("{}")
        return
    try:
        reason = guard.evaluate(payload)
    except Exception:
        reason = "Server lane guard could not classify this call.  Use a task lane and a simpler command."
    if reason:
        print(json.dumps({"decision": "deny", "reason": reason}))
    else:
        print("{}")


if __name__ == "__main__":
    main()
