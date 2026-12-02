#!/usr/bin/env python3
"""Grok seat: GROK unless a launcher set AGENT_LAUNCH_SEAT.

Grok's load_claude_env_with_project copies the env object from
~/.claude/settings.json into every bash tool. That object sets
AGENT_SEAT=CLAUDE and overrides the grok process environment, so a
parent that exported CODEX or GROK still yields a CLAUDE shell.
Do not clear that object: Claude Code sessions read the same file.
This hook re-exports the Grok seat after that copy. The wrapper does
the same for the grok process itself.

A seat token is one letter then letters, digits, dot, underscore or
hyphen, at most 64 characters. Anything else is ignored and the seat
is GROK, so a bad AGENT_LAUNCH_SEAT cannot be interpolated into a shell.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import sys
from collections.abc import Mapping
from pathlib import Path

DEFAULT_SEAT = "GROK"
MARKER = "# grok-seat-identity"
WRAPPER_MARK = "grok-seat-identity-wrapper"
SEAT_MAX = 64
# Same shell tools the lane guard treats as a command (guard._SHELL_TOOL_HINTS),
# plus Grok's Bash tool name. Matched case-insensitively as substrings.
SHELL_HINTS = (
    "bash",
    "shell",
    "terminal",
    "run_command",
    "exec_command",
    "execute_command",
    "start_process",
)
COMMAND_KEYS = ("command", "cmd", "CommandLine", "commandLine", "script")
HOOK_NAME = "seat-identity.json"
LIBEXEC_NAME = "grok-seat-identity"


def valid_seat(value: str) -> bool:
    if not value or len(value) > SEAT_MAX:
        return False
    if not value[0].isascii() or not value[0].isalpha():
        return False
    return all(c.isascii() and (c.isalnum() or c in "._-") for c in value)


def resolve_seat(env: Mapping[str, str]) -> str:
    """AGENT_LAUNCH_SEAT when it is a seat token; otherwise GROK.

    Inherited AGENT_SEAT is ignored. Claude's settings and a parent shell
    both set it, and neither is a launcher assignment.
    """
    launch = (env.get("AGENT_LAUNCH_SEAT") or "").strip()
    if valid_seat(launch):
        return launch
    return DEFAULT_SEAT


def is_shell_tool(name: str) -> bool:
    low = name.strip().lower()
    return any(hint in low for hint in SHELL_HINTS)


def prefix_command(command: str, seat: str) -> str:
    """Export the seat, then run the original command unchanged.

    The export is its own simple command. The lane guard splits on the
    newline and still sees the original command.
    """
    if not valid_seat(seat):
        seat = DEFAULT_SEAT
    if command.startswith(MARKER + "\n"):
        return command
    return f"{MARKER}\nexport AGENT_SEAT={shlex.quote(seat)}\n{command}"


def _tool_input(event: Mapping) -> dict | None:
    raw = event.get("tool_input", event.get("toolInput"))
    if isinstance(raw, dict):
        return raw
    return None


def hook_reply(event: Mapping, env: Mapping[str, str]) -> dict | None:
    """PreToolUse reply that rewrites a shell command, or None to leave it."""
    if event.get("toolInputTruncated") is True or event.get("tool_input_truncated") is True:
        return None
    name = event.get("tool_name", event.get("toolName"))
    if not isinstance(name, str) or not is_shell_tool(name):
        return None
    tool_input = _tool_input(event)
    if tool_input is None:
        return None
    key = next((k for k in COMMAND_KEYS if isinstance(tool_input.get(k), str)), None)
    if key is None:
        return None
    command = tool_input[key]
    updated_command = prefix_command(command, resolve_seat(env))
    if updated_command == command:
        return None
    updated = dict(tool_input)
    updated[key] = updated_command
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "updatedInput": updated,
        }
    }


def hook_main(stdin: str, env: Mapping[str, str]) -> str:
    try:
        event = json.loads(stdin)
    except json.JSONDecodeError:
        return ""
    if not isinstance(event, dict):
        return ""
    reply = hook_reply(event, env)
    if reply is None:
        return ""
    return json.dumps(reply, separators=(",", ":"))


def hook_document(program: str) -> dict:
    return {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash|bash|run_terminal_command|run_command|Shell",
                    "hooks": [
                        {
                            "type": "command",
                            "command": shlex.quote(program) + " hook",
                            "timeout": 5,
                        }
                    ],
                }
            ]
        }
    }


def wrapper_script(program: str, real_grok: str) -> str:
    """Shell wrapper. program and real_grok are absolute paths already chosen."""
    return (
        "#!/bin/sh\n"
        f"# {WRAPPER_MARK}\n"
        "# Set AGENT_SEAT before the grok binary. Claude's settings env still\n"
        "# overrides bash tools; the seat-identity hook puts the seat back.\n"
        f"_seat=$({shlex.quote(program)} seat 2>/dev/null) || _seat={DEFAULT_SEAT}\n"
        '[ -n "$_seat" ] || _seat=' + DEFAULT_SEAT + "\n"
        "AGENT_SEAT=$_seat\n"
        "export AGENT_SEAT\n"
        f"exec {shlex.quote(real_grok)} \"$@\"\n"
    )


def install_program(dest: Path, source: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, dest)
    dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def install_hook(grok_home: Path, program: Path) -> Path:
    hooks = grok_home / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    path = hooks / HOOK_NAME
    text = json.dumps(hook_document(str(program)), indent=2) + "\n"
    path.write_text(text, encoding="utf-8")
    return path


def install_wrapper(link_path: Path, program: Path, real_grok: Path) -> None:
    """Replace a symlink named grok with the wrapper. real_grok is what it execs."""
    text = wrapper_script(str(program), str(real_grok))
    tmp = link_path.with_name(link_path.name + ".grok-seat-tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.chmod(0o755)
    os.replace(tmp, link_path)


def ensure_launcher_seat(path: Path, program: Path) -> bool:
    """Insert the seat export into an existing grok shell launcher, once.

    Leaves a binary or an already-wrapped launcher alone. The export is the
    same rule as the wrapper: AGENT_LAUNCH_SEAT or GROK.
    """
    if not path.is_file() or path.is_symlink():
        return False
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    if WRAPPER_MARK in text or not text.startswith("#!"):
        return False
    if "\nexec " not in text and not text.startswith("exec "):
        return False
    block = (
        f"# {WRAPPER_MARK}\n"
        f"_seat=$({shlex.quote(str(program))} seat 2>/dev/null) || _seat={DEFAULT_SEAT}\n"
        f'[ -n "$_seat" ] || _seat={DEFAULT_SEAT}\n'
        "AGENT_SEAT=$_seat\n"
        "export AGENT_SEAT\n"
    )
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    inserted = False
    for line in lines:
        if not inserted and line.startswith("exec "):
            out.append(block)
            inserted = True
        out.append(line)
    if not inserted:
        return False
    try:
        path.write_text("".join(out), encoding="utf-8")
    except OSError:
        return False
    return True


def patch_grok_skill(path: Path) -> bool:
    """Stop the Grok session-start block from keeping an inherited seat.

    Only the Grok block (else SEAT from AGENT_SEAT or GROK) is changed.
    A universal or Claude block uses a different line and is left alone.
    """
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    old_bash = (
        'else SEAT="${AGENT_SEAT:-GROK}"; fi\n'
        'export AGENT_SEAT="${AGENT_SEAT:-$SEAT}"\n'
    )
    new_bash = (
        "else SEAT=GROK; fi\n"
        'export AGENT_SEAT="$SEAT"\n'
    )
    old_keep = "and never overwrite an `AGENT_SEAT` you found already set."
    gap = "\u00a0 "
    new_keep = (
        "and do not keep an inherited `AGENT_SEAT`."
        + gap
        + "Claude's settings env and a parent shell can export another seat."
        + gap
        + "This block replaces it with GROK unless `AGENT_LAUNCH_SEAT` assigned one."
    )
    if old_bash not in text:
        return False
    path.write_text(text.replace(old_bash, new_bash, 1).replace(old_keep, new_keep, 1), encoding="utf-8")
    return True


def _grok_homes(env: Mapping[str, str], extras: tuple[Path, ...] = ()) -> list[Path]:
    homes = [Path(env.get("HOME") or str(Path.home())) / ".grok"]
    extra = (env.get("GROK_HOME") or "").strip()
    if extra:
        homes.append(Path(extra))
    homes.extend(extras)
    seen: list[Path] = []
    for home in homes:
        resolved = home.expanduser()
        if resolved not in seen:
            seen.append(resolved)
    return seen


def _wrapper_target(path: Path) -> Path | None:
    """The grok binary a symlink launches, or None when path is not a symlink."""
    if not path.is_symlink():
        return None
    raw = os.readlink(path)
    target = Path(raw) if raw.startswith("/") else path.parent / raw
    if target.is_symlink() or target.is_file():
        return target
    return None


def install(
    env: Mapping[str, str],
    source: Path,
    wrap: bool,
    extra_homes: tuple[Path, ...] = (),
) -> list[str]:
    """Copy the program, write the hook into each Grok home, and optionally wrap grok."""
    home = Path(env.get("HOME") or str(Path.home()))
    program = home / ".local" / "libexec" / LIBEXEC_NAME
    install_program(program, source)
    notes = [f"program {program}"]
    default_home = home / ".grok"
    for grok_home in _grok_homes(env, extra_homes):
        if grok_home != default_home and not grok_home.is_dir():
            notes.append(f"skip {grok_home}")
            continue
        hook = install_hook(grok_home, program)
        notes.append(f"hook {hook}")
        skill = grok_home / "skills" / "session-start" / "SKILL.md"
        if patch_grok_skill(skill):
            notes.append(f"skill {skill}")
    if wrap:
        link = home / ".local" / "bin" / "grok"
        target = _wrapper_target(link)
        if target is None:
            notes.append(f"wrap skipped {link} is not a symlink")
        else:
            install_wrapper(link, program, target)
            notes.append(f"wrap {link} -> {target}")
    return notes


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "seat":
        sys.stdout.write(resolve_seat(os.environ) + "\n")
        return 0
    if cmd == "hook":
        sys.stdout.write(hook_main(sys.stdin.read(), os.environ))
        return 0
    if cmd == "install":
        wrap = "--wrap" in argv[2:]
        source = Path(__file__).resolve()
        extras: list[Path] = []
        server_home = Path("/mnt/fleet-extra/apps/cli-state/grok")
        if server_home.is_dir():
            extras.append(server_home)
        for line in install(os.environ, source, wrap, tuple(extras)):
            print(line)
        program = Path(os.environ.get("HOME") or str(Path.home())) / ".local" / "libexec" / LIBEXEC_NAME
        launcher = Path("/usr/local/bin/grok")
        if ensure_launcher_seat(launcher, program):
            print(f"launcher {launcher}")
        return 0
    sys.stderr.write("usage: grok-seat-identity seat | hook | install [--wrap]\n")
    return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except Exception:
        # A hook that crashes must not block the tool.
        if len(sys.argv) > 1 and sys.argv[1] == "hook":
            raise SystemExit(0)
        raise
