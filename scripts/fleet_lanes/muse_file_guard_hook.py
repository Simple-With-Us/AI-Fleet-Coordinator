#!/usr/bin/env python3
"""Muse Code's file guard:  the fleet file policy for its native file tools.

Muse sends its file tools as `read_file`, `write_file` and `edit_file`, in a
`tool_name` (or `toolName`) that may be namespaced (`muse.write_file`), with the path
in `tool_input` (or `toolInput`) under `path`, `file_path` or `filePath`.  This adapter
normalizes that payload and hands it to the seat-neutral policy in file_guard.py, with
the "Muse" label.  The policy is not copied here:

  * secret-bearing paths are refused for reads and writes;
  * the human integration tree is refused for writes.  Reads of it are allowed, because
    the owner opens Muse sessions in that tree (Code/<Repo>) and reads it there;
  * a write in a review lane, in another seat's lane, or in any seat lane while the
    trusted seat is unknown, is refused;
  * a missing secret table or registry refuses the file operation.

The target is judged, never the session's cwd:  a write to /tmp from a session opened
in ~/Code is allowed, and a write into ~/Code from a session opened in a lane is not.
That is the defect this adapter replaces in the live-only integration-lane guard, whose
cwd fallback denied file writes outside both trees.

Muse runs hooks with a cleared environment, so a hook process may hold no seat at
all.  Muse Code is one fixed platform seat (MC, the seat muse-seat sets), so when this
adapter builds its own context and the environment holds no launcher or seat decision
at all -- no AGENT_LAUNCH_SEAT, no AGENT_LAUNCHER, no AGENT_SEAT and no AGENT_TAG -- it
supplies that platform seat.  The shared launcher contract is untouched:  an explicit
launcher assignment still wins, and a launcher present without an assigned seat still
names no identity (file_guard.trusted_seat).

Shell commands are not judged here:  fleet_guard_hook's lane and secret guards own the
shell, and they call this adapter only for `--format muse`.  A payload that names no
Muse file tool allows without a look.  An exception inside the policy for a known Muse
file tool refuses it (fail closed, like the Claude adapter);  anything else allows, and input
that cannot be read as a call at all fails open with a one-line trace, like the lane guard.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Sequence
from typing import IO

from fleet_lanes import file_guard, guard, lane_guard_hook

MUSE_SEAT_TAG = "MC"  # the platform seat muse-seat sets (install_tools.MUSE_SEAT_TAG)

MUSE_FILE_TOOLS = file_guard.FileTools(
    kinds={
        "read_file": file_guard.READ,
        "write_file": file_guard.WRITE,
        "edit_file": file_guard.WRITE,
    },
    path_fields=("path", "file_path", "filePath"),
)
MUSE_FILE_POLICY = file_guard.FilePolicy(
    label="Muse", tools=MUSE_FILE_TOOLS, deny_integration_reads=False
)

_SEAT_DECISION_VARS = ("AGENT_LAUNCH_SEAT", "AGENT_LAUNCHER", "AGENT_SEAT", "AGENT_TAG")


def canonical_tool(payload: dict) -> str | None:
    """`read_file`, `write_file` or `edit_file` for a Muse file tool payload, else None.

    The tool name is `tool_name` when it is a non-empty string, else `toolName`;  a
    namespace prefix (`muse.write_file`) is stripped and the match is on the bare
    lower-case tool name.
    """
    raw = None
    for key in ("tool_name", "toolName"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            raw = value.strip()
            break
    if raw is None:
        return None
    name = re.split(r"[./]", raw)[-1].lower()
    return name if name in MUSE_FILE_TOOLS.kinds else None


def normalized_payload(payload: dict) -> dict | None:
    """The payload in the one shape file_guard reads, or None when it is no Muse file tool."""
    name = canonical_tool(payload)
    if name is None:
        return None
    args = None
    for key in ("tool_input", "toolInput"):
        value = payload.get(key)
        if isinstance(value, dict):
            args = value
            break
    if args is None:
        return None
    normalized = dict(payload, tool_name=name, tool_input=args)
    cwd = normalized.get("cwd")
    if not (isinstance(cwd, str) and os.path.isabs(cwd)):
        # Muse may carry the working directory inside the tool input;  file_guard resolves
        # a relative path against the payload cwd (or the home when there is none).
        for key in ("cwd", "workdir"):
            value = args.get(key)
            if isinstance(value, str) and os.path.isabs(value):
                normalized["cwd"] = value
                break
    return normalized


def _context(ctx=None):
    """The caller's context, or one built here.

    A context built here with no seat decision in the environment at all acts for the
    Muse platform seat MC.  A context the caller built is used exactly as given.
    """
    if ctx is not None:
        return ctx
    env = dict(os.environ)
    if not any((env.get(name) or "").strip() for name in _SEAT_DECISION_VARS):
        env["AGENT_SEAT"] = MUSE_SEAT_TAG
    return guard.make_context(env)


def file_reason(payload: dict, ctx=None, secret_guard=None) -> str | None:
    normalized = normalized_payload(payload)
    if normalized is None:
        return None
    return file_guard.file_reason(normalized, MUSE_FILE_POLICY, _context(ctx), secret_guard)


def could_not_check(exc: BaseException) -> str:
    """The fail-closed reason when the guard itself could not judge a call."""
    return (
        "Muse file tool refused: the file guard could not check this call "
        f"({type(exc).__name__}).  Run `python3 -m fleet_lanes.install_tools verify muse`."
    )


def decide(payload: dict, ctx=None, secret_guard=None):
    """(reason or None, destination).

    Fails closed for Muse's own file tools, like the Claude adapter:  when the policy
    itself raises, a read_file, write_file or edit_file is refused and the reason says
    the guard could not check it.  Any other payload is not this adapter's to judge
    and allows.
    """
    try:
        return file_reason(payload, ctx, secret_guard), ""
    except Exception as exc:
        try:
            ours = canonical_tool(payload) is not None
        except Exception:
            ours = False
        if ours:
            return could_not_check(exc), ""
        return None, ""


def main(
    argv: Sequence[str] | None = None,
    stdin: IO | None = None,
    stdout: IO | None = None,
    stderr: IO | None = None,
) -> int:
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    payload = None
    try:
        payload = json.loads(lane_guard_hook._read_stdin(sys.stdin if stdin is None else stdin))
        if not isinstance(payload, dict):
            return 0  # readable JSON that is not a call object cannot be a file tool
        reason, destination = decide(payload)
        if reason:
            return lane_guard_hook.emit_deny(reason, "muse", destination, False, out, err)
    except Exception as exc:
        # A judgeable call whose judging failed refuses, like a policy crash in
        # decide().  Input that cannot be read as a call at all is not one this
        # adapter can judge:  it fails open with a one-line trace, the lane
        # guard's own contract, so the wrapper never changes that answer.
        try:
            ours = isinstance(payload, dict) and canonical_tool(payload) is not None
        except Exception:
            ours = False
        if ours:
            return lane_guard_hook.emit_deny(could_not_check(exc), "muse", "", False, out, err)
        try:
            err.write("muse_file_guard_hook: fail-open (%s)\n" % type(exc).__name__)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
