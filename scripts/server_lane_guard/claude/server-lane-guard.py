#!/usr/bin/python3
"""Claude Code PreToolUse lane guard for this server.

The server's Code tree (~/Code/<Repo>) holds the owner's GitHub integration
copies; task work belongs in the lanes tree (~/apps/lanes/<Repo>/<seat>-<slug>;
docs/protocols/lane-map.md, Server Hosts).  Both roots are host configuration:
the guard resolves them from FLEET_CODE_ROOT / FLEET_LANES_ROOT or the home
defaults, following symlinks.

The classification is the Codex server guard's (guard.py in the installed
hook directory, or the path in SERVER_LANE_GUARD), reused unchanged.  Two
Claude differences:

- Claude's hook payload carries the shell's real cwd, so a Bash call is
  evaluated as if it began with `cd <cwd> &&`.  A call made from a lane needs
  no explicit cd; a call made from the Code tree is still read-only only.
- A plain `lane ...` call is evaluated from the home directory, so `lane new`
  works from the integration tree the session was opened in.

A payload that parses but has the wrong shape is refused with a clear reason.
Unreadable input or a broken install (import error, missing guard) allows the
call, so a broken install cannot lock every Claude session out.  A
classification the guard itself cannot make is still a deny.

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


def claude_payload(payload):
    if not isinstance(payload, dict):
        raise Malformed("hook payload is not an object")
    tool = payload.get("tool_name", "")
    if not isinstance(tool, str):
        raise Malformed("tool_name is not a string")
    inputs = payload.get("tool_input")
    if inputs is None:
        inputs = {}
    if not isinstance(inputs, dict):
        raise Malformed("tool_input is not an object")
    cwd = payload.get("cwd") or "/"
    if not isinstance(cwd, str):
        raise Malformed("cwd is not a string")
    if tool == "NotebookEdit":
        return {"tool_name": "Write", "cwd": cwd,
                "tool_input": {"file_path": inputs.get("notebook_path")}}
    if tool in {"Edit", "Write", "MultiEdit"}:
        return {"tool_name": "Write", "cwd": cwd,
                "tool_input": {"file_path": inputs.get("file_path")}}
    if tool == "Bash":
        command = inputs.get("command")
        if not isinstance(command, str):
            return {"tool_name": "Bash", "cwd": cwd, "tool_input": {"command": command}}
        if LANE_CALL.match(command):
            cwd = HOME
        # Only a cwd the payload actually carried may become an explicit `cd` declaration:
        # a fabricated one (the missing-cwd default "/") would let the guard read it as
        # the user's own declaration and allow mutating commands it should hold.
        if payload.get("cwd") and cwd.startswith("/") and "$" not in cwd and os.path.isdir(cwd):
            command = "cd %s && %s" % (shlex.quote(cwd), command)
        return {"tool_name": "Bash", "cwd": cwd, "tool_input": {"command": command}}
    return None


def main():
    try:
        payload = claude_payload(json.load(sys.stdin))
    except Malformed as exc:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                         "permissionDecision": "deny",
                         "permissionDecisionReason": "Server lane guard refused a malformed hook payload: %s" % exc}}))
        return
    except Exception:
        return
    if payload is None:
        return
    try:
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
