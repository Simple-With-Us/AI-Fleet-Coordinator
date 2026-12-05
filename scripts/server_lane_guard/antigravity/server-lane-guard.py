#!/usr/bin/python3
"""Antigravity PreToolUse lane guard for this server.

The server's Code tree (~/Code/<Repo>) holds the owner's GitHub integration
copies; task work belongs in the lanes tree (~/apps/lanes/<Repo>/<seat>-<slug>;
docs/protocols/lane-map.md, Server Hosts).  Both roots are host configuration:
the guard resolves them from FLEET_CODE_ROOT / FLEET_LANES_ROOT or the home
defaults, following symlinks.

The classification is the Codex server guard's (guard.py in the installed
hook directory, or the path in SERVER_LANE_GUARD), reused unchanged, the same
way the Claude adapter does.  Antigravity differences:

- The payload is {"toolCall": {"name", "args"}, "cwd", ...}.  run_command carries
  args.CommandLine (and optionally args.Cwd); write_file / edit_file carry args.Path.
- A run_command is evaluated as if it began with `cd <cwd> &&`; a plain `lane ...`
  call is evaluated from the home directory, so `lane new` works from the
  integration tree.
- A deny is {"decision": "deny", "reason": ...}; an allow is {"decision": "allow"}.  Both exit 0.

A payload that parses but has the wrong shape is refused with a clear reason.
Unreadable input or a broken install (import error, missing guard) allows the
call, so a broken install cannot lock every session out.  A classification the
guard itself cannot make (evaluate raises) is a deny.

Test: run the sibling test_server_lane_guard.py with /usr/bin/python3 -I -S.
"""
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import sys

HOME = str(Path.home())
GUARD = os.environ.get("SERVER_LANE_GUARD") or str(Path.home() / ".codex" / "hooks" / "server-lane-guard" / "guard.py")
# An optional leading AGENT_SEAT=<seat> assignment is allowed: it only names the
# seat the lane tool acts as, and the whole command must still match this pattern
# (no ; && | or redirects), so it cannot carry a second command.
# Spaces and tabs only, never a newline: a newline would let a second command ride along with the
# home cwd override and be classified from the wrong directory.
LANE_CALL = re.compile(
    r"^[ \t]*(?:AGENT_SEAT=[A-Za-z0-9_.-]+[ \t]+)?"
    r"(?:lane|~/apps/lane|" + re.escape(HOME) + r"/apps/lane|" + re.escape(HOME) + r"/\.local/bin/lane)"
    r"(?:[ \t]+[A-Za-z0-9_./:=@+-]+)*[ \t]*$"
)


class Malformed(ValueError):
    """The payload parsed but does not have the hook's expected shape."""


def load_guard():
    spec = importlib.util.spec_from_file_location("server_lane_guard", GUARD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def first(mapping, *keys):
    for key in keys:
        if key not in mapping:
            continue
        value = mapping[key]
        if not isinstance(value, str):
            # A present but non-string field is a malformed payload, not an absent one:
            # skipping it would fall through to another alias or a default.
            raise Malformed("%s is not a string" % key)
        if value:
            return value
    return None


def antigravity_payload(payload):
    if not isinstance(payload, dict):
        raise Malformed("hook payload is not an object")
    call = payload.get("toolCall")
    if call is not None and not isinstance(call, dict):
        raise Malformed("toolCall is not an object")
    call = call or {}
    tool = first(call, "name") or first(payload, "tool_name", "toolName") or ""
    args = call.get("args")
    if args is None:
        args = payload.get("tool_input")
    if args is None:
        args = payload.get("toolInput")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise Malformed("tool arguments are not an object")
    cwd = first(args, "Cwd", "cwd") or first(payload, "cwd") or "/"
    if not isinstance(cwd, str):
        raise Malformed("cwd is not a string")
    if tool == "run_command":
        command = first(args, "CommandLine", "commandLine", "command", "cmd")
        if command is not None and not isinstance(command, str):
            raise Malformed("run_command command is not a string")
        if command is None:
            raise Malformed("run_command carries no command")
        if LANE_CALL.match(command):
            cwd = HOME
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
    except Malformed as exc:
        print(json.dumps({"decision": "deny",
                          "reason": "Server lane guard refused a malformed hook payload: %s" % exc}))
        return
    except Exception:
        print(json.dumps({"decision": "allow"}))
        return
    if payload is None:
        print(json.dumps({"decision": "allow"}))
        return
    try:
        guard = load_guard()
    except Exception:
        print(json.dumps({"decision": "allow"}))
        return
    try:
        reason = guard.evaluate(payload)
    except Exception:
        reason = "Server lane guard could not classify this call.  Use a task lane and a simpler command."
    if reason:
        print(json.dumps({"decision": "deny", "reason": reason}))
    else:
        print(json.dumps({"decision": "allow"}))


if __name__ == "__main__":
    main()
