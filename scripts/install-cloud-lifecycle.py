"""Install the fleet cloud-session lifecycle into a fresh cloud VM (AFC-1085).

Run by scripts/cloud-setup.sh.  Idempotent.  It writes three things under $HOME/.claude:

  fleet/cloud_session.py, fleet/rules.md   the shared hook and its rules
  CLAUDE.md                                a managed block holding the rules (Claude Code loads
                                           this file in every cloud session)
  settings.json                            the SessionStart, UserPromptSubmit and Stop hooks

It only runs where it looks like a cloud VM, so running cloud-setup.sh by hand on a Mac or the
fleet server changes nothing.  --force skips that check, --check reports and writes nothing.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "plugins" / "fleet-cloud" / "hooks"
FILES = ("cloud_session.py", "rules.md")
BEGIN = "<!-- fleet-cloud:begin -->"
END = "<!-- fleet-cloud:end -->"
EVENTS = {"SessionStart": "session-start", "UserPromptSubmit": "prompt", "Stop": "stop"}


def looks_like_cloud(env, platform: str = sys.platform, cloud_root: str = "/home/user") -> bool:
    """A setup script may run before CLAUDE_CODE_REMOTE is set, so the clone's home counts too."""
    if env.get("CLAUDE_CODE_REMOTE") == "true":
        return True
    return (
        platform.startswith("linux")
        and not env.get("FLEET_SERVER_VOLUME")
        and Path(cloud_root).is_dir()
    )


def merged_block(current: str, rules: str) -> str:
    block = f"{BEGIN}\n{rules.strip()}\n{END}\n"
    start, stop = current.find(BEGIN), current.find(END)
    if 0 <= start < stop:
        return current[:start] + block + current[stop + len(END):].lstrip("\n")
    return f"{current.rstrip()}\n\n{block}" if current.strip() else block


def merged_settings(data: dict, script: Path) -> dict:
    hooks = data.setdefault("hooks", {})
    for event, word in EVENTS.items():
        groups = hooks.setdefault(event, [])
        command = f'python3 "{script}" {word}'
        present = any(
            hook.get("command") == command
            for group in groups
            for hook in group.get("hooks", [])
        )
        if not present:
            groups.append({"hooks": [{"type": "command", "command": command, "timeout": 10}]})
    return data


def replace_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def install(home: Path) -> list[str]:
    claude = home / ".claude"
    fleet = claude / "fleet"
    fleet.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        shutil.copyfile(SOURCE / name, fleet / name)
    done = ["fleet hook files"]

    memory = claude / "CLAUDE.md"
    current = memory.read_text(encoding="utf-8") if memory.exists() else ""
    replace_file(memory, merged_block(current, (SOURCE / "rules.md").read_text(encoding="utf-8")))
    done.append("CLAUDE.md block")

    settings = claude / "settings.json"
    try:
        data = json.loads(settings.read_text(encoding="utf-8")) if settings.exists() else {}
        merged = merged_settings(data, fleet / "cloud_session.py")
    except (ValueError, AttributeError, TypeError):
        # Someone's settings file we cannot read safely stays exactly as it is.
        done.append("settings.json skipped (not the expected shape)")
        return done
    replace_file(settings, json.dumps(merged, indent=2) + "\n")
    done.append("settings.json hooks")
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="report only")
    parser.add_argument("--force", action="store_true", help="install outside a cloud VM")
    args = parser.parse_args(argv)
    home = Path.home()
    if args.check:
        fleet = home / ".claude" / "fleet"
        for name in FILES:
            print(f"    {name}: present={str((fleet / name).is_file()).lower()}")
        return 0
    if not (args.force or looks_like_cloud(os.environ)):
        print("    not a cloud VM:  nothing installed")
        return 0
    print("    installed: " + ", ".join(install(home)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
