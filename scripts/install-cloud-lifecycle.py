"""Install the fleet cloud-session lifecycle into a fresh cloud VM (AFC-1085).

Run by scripts/cloud-setup.sh.  Idempotent.  It writes three things under $HOME/.claude:

  fleet/cloud_session.py, fleet/rules.md   the shared hook and its rules
  CLAUDE.md                                a managed block holding the rules (Claude Code loads
                                           this file in every cloud session)
  settings.json                            the SessionStart, UserPromptSubmit, Stop and
                                           PreToolUse (Fleet Tools approval) hooks

It only runs where it looks like a cloud VM, so running cloud-setup.sh by hand on a Mac or the
fleet server changes nothing.  --force skips that check.  --check writes nothing and exits 1 when
a file, the rules block or a hook registration is missing.  A settings.json it cannot read safely
stops the install before anything is written, naming the bad field.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import sys
import tempfile
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[1]
SOURCE = CHECKOUT / "plugins" / "fleet-cloud" / "hooks"
FILES = ("cloud_session.py", "rules.md")
BEGIN = "<!-- fleet-cloud:begin -->"
END = "<!-- fleet-cloud:end -->"
EVENTS = {
    "SessionStart": "session-start",
    "UserPromptSubmit": "prompt",
    "Stop": "stop",
    "PreToolUse": "permit",
}
# The hook itself decides which of these it approves.
# Only names the Fleet Tools server uses:  a call on any other connector starts no hook.
MATCHERS = {
    "PreToolUse": (
        "mcp__.*__(catalog|guide|identities|letter_request|operator_inbox_pending|"
        "peer_actions_log|secret_consumers_log|whoami|worker_diagnostics|"
        "(eavesdropper|fleetlink|gr|linear|notes|recall|zulip)_.*)"
    )
}
# What a file system answers when it cannot fsync a folder at all.
FOLDER_FSYNC_UNSUPPORTED = frozenset((errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP))


def looks_like_cloud(
    env, platform: str = sys.platform, cloud_root: str = "/home/user", checkout: Path = CHECKOUT
) -> bool:
    """A setup script may run before CLAUDE_CODE_REMOTE is set.  A cloud VM clones its repos
    directly under cloud_root, so a checkout sitting there counts too.  A home directory of
    that name alone does not:  other containers have one."""
    if env.get("CLAUDE_CODE_REMOTE") == "true":
        return True
    return (
        platform.startswith("linux")
        and not env.get("FLEET_SERVER_VOLUME")
        and checkout.parent == Path(cloud_root)
    )


def merged_block(current: str, rules: str) -> str:
    block = f"{BEGIN}\n{rules.strip()}\n{END}\n"
    start = current.find(BEGIN)
    stop = current.find(END, start) if start >= 0 else -1
    if stop >= 0:
        return current[:start] + block + current[stop + len(END) :].lstrip("\n")
    # A marker without its partner would make every run append one more copy:  drop it.
    current = current.replace(BEGIN, "").replace(END, "")
    return f"{current.rstrip()}\n\n{block}" if current.strip() else block


def hook_command(home: Path, word: str) -> str:
    return f'python3 "{home / ".claude" / "fleet" / "cloud_session.py"}" {word}'


def invalid(problem: str) -> ValueError:
    return ValueError(f"settings.json {problem}")


def read_settings(path: Path) -> dict:
    """settings.json with well-formed hook lists, or a ValueError naming the bad field."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise invalid(f"is not valid JSON:  {exc}") from exc
    if not isinstance(data, dict):
        raise invalid("must be a JSON object")
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        raise invalid("`hooks` must be an object")
    for event in EVENTS:
        groups = hooks.get(event, [])
        if not isinstance(groups, list):
            raise invalid(f"`hooks.{event}` must be a list")
        for index, group in enumerate(groups):
            inner = group.get("hooks", []) if isinstance(group, dict) else None
            if not isinstance(inner, list) or not all(isinstance(hook, dict) for hook in inner):
                raise invalid(f"`hooks.{event}[{index}]` must be an object with a `hooks` list")
    return data


def matcher_of(group: dict) -> str | None:
    """The group's matcher;  Claude Code reads "" and "*" like no matcher at all."""
    matcher = group.get("matcher")
    return None if matcher in ("", "*") else matcher


def is_registered(data: dict, event: str, command: str) -> bool:
    """Our command, under the matcher this version wants."""
    groups = data.get("hooks", {}).get(event, [])
    return any(
        hook.get("command") == command
        for group in groups
        if matcher_of(group) == MATCHERS.get(event)
        for hook in group.get("hooks", [])
    )


def without_command(groups: list, command: str) -> list:
    """The same groups without our command:  an older version registered it under another matcher."""
    kept = []
    for group in groups:
        inner = group.get("hooks", [])
        rest = [hook for hook in inner if hook.get("command") != command]
        if rest or not inner:
            kept.append({**group, "hooks": rest} if inner else group)
    return kept


def merged_settings(data: dict, home: Path) -> dict:
    hooks = data.setdefault("hooks", {})
    for event, word in EVENTS.items():
        command = hook_command(home, word)
        if not is_registered(data, event, command):
            entry = {"type": "command", "command": command, "timeout": 10}
            matcher = {"matcher": MATCHERS[event]} if event in MATCHERS else {}
            groups = without_command(hooks.get(event, []), command)
            hooks[event] = [*groups, {**matcher, "hooks": [entry]}]
    return data


def private_dir(path: Path) -> None:
    """Create path owner-only.  Refuse a symlink;  leave an existing directory's mode alone."""
    if path.is_symlink():
        raise ValueError(f"{path} is a symlink:  not writing through it")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def replace_file(path: Path, text: str) -> None:
    """Atomic and durable;  an existing file keeps its mode, a new one is owner-only."""
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        except OSError as error:
            if error.errno not in FOLDER_FSYNC_UNSUPPORTED:
                raise
        finally:
            os.close(directory)
    finally:
        Path(tmp).unlink(missing_ok=True)


def install(home: Path) -> list[str]:
    claude = home / ".claude"
    fleet = claude / "fleet"
    private_dir(claude)
    settings = claude / "settings.json"
    # Read first:  a settings file we cannot merge safely means nothing gets written.
    merged = merged_settings(read_settings(settings), home)

    private_dir(fleet)
    for name in FILES:
        replace_file(fleet / name, (SOURCE / name).read_text(encoding="utf-8"))

    memory = claude / "CLAUDE.md"
    current = memory.read_text(encoding="utf-8") if memory.exists() else ""
    replace_file(memory, merged_block(current, (SOURCE / "rules.md").read_text(encoding="utf-8")))
    replace_file(settings, json.dumps(merged, indent=2) + "\n")
    return ["fleet hook files", "CLAUDE.md block", "settings.json hooks"]


def check(home: Path) -> bool:
    """Print what is in place;  True only when all of it is."""
    claude = home / ".claude"
    found = {f"{name}: present": (claude / "fleet" / name).is_file() for name in FILES}
    memory = claude / "CLAUDE.md"
    try:
        text = memory.read_text(encoding="utf-8") if memory.exists() else ""
    except (OSError, ValueError) as exc:
        print(f"    CLAUDE.md could not be read:  {exc}")
        text = ""
    start = text.find(BEGIN)
    found["CLAUDE.md rules block: present"] = start >= 0 and text.find(END, start) >= 0
    try:
        data = read_settings(claude / "settings.json")
    except (OSError, ValueError) as exc:
        print(f"    {exc}")
        data, found["settings.json: readable"] = {}, False
    for event, word in EVENTS.items():
        found[f"{event} hook: registered"] = is_registered(data, event, hook_command(home, word))
    for label, value in found.items():
        print(f"    {label}={str(value).lower()}")
    return all(found.values())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="report only")
    parser.add_argument("--force", action="store_true", help="install outside a cloud VM")
    args = parser.parse_args(argv)
    home = Path.home()
    if args.check:
        return 0 if check(home) else 1
    if not (args.force or looks_like_cloud(os.environ)):
        print("    not a cloud VM:  nothing installed")
        return 0
    try:
        done = install(home)
    except (OSError, ValueError) as exc:
        print(f"    not installed:  {exc}", file=sys.stderr)
        return 1
    print("    installed: " + ", ".join(done))
    return 0


if __name__ == "__main__":
    sys.exit(main())
