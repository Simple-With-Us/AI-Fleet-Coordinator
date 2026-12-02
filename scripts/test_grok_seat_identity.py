#!/usr/bin/env python3
"""Grok seat identity: inherited CLAUDE does not stick.

    python3 scripts/test_grok_seat_identity.py
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import grok_seat_identity as G


class ResolveTests(unittest.TestCase):
    def test_inherited_claude_is_grok(self) -> None:
        self.assertEqual(G.resolve_seat({"AGENT_SEAT": "CLAUDE"}), "GROK")

    def test_inherited_codex_is_grok(self) -> None:
        self.assertEqual(G.resolve_seat({"AGENT_SEAT": "CODEX", "AGENT_LAUNCH_SEAT": ""}), "GROK")

    def test_launch_seat_wins(self) -> None:
        env = {"AGENT_SEAT": "CLAUDE", "AGENT_LAUNCH_SEAT": "BF-ENGINEER"}
        self.assertEqual(G.resolve_seat(env), "BF-ENGINEER")

    def test_bad_launch_seat_is_grok(self) -> None:
        self.assertEqual(G.resolve_seat({"AGENT_LAUNCH_SEAT": "CLAUDE;rm"}), "GROK")
        self.assertEqual(G.resolve_seat({"AGENT_LAUNCH_SEAT": "1BAD"}), "GROK")


class HookTests(unittest.TestCase):
    def test_bash_command_exports_grok_after_claude(self) -> None:
        event = {
            "tool_name": "Bash",
            "tool_input": {"command": 'printf %s "$AGENT_SEAT"\n', "cwd": "/tmp"},
        }
        reply = G.hook_reply(event, {"AGENT_SEAT": "CLAUDE"})
        self.assertIsNotNone(reply)
        command = reply["hookSpecificOutput"]["updatedInput"]["command"]
        self.assertTrue(command.startswith(G.MARKER + "\n"))
        self.assertIn('export AGENT_SEAT=GROK\nprintf %s "$AGENT_SEAT"\n', command)
        self.assertEqual(reply["hookSpecificOutput"]["updatedInput"]["cwd"], "/tmp")
        # The snap sets CLAUDE, then the rewritten command runs.
        env = os.environ.copy()
        env["AGENT_SEAT"] = "CLAUDE"
        env.pop("AGENT_LAUNCH_SEAT", None)
        out = subprocess.check_output(["/bin/bash", "-c", command], env=env, text=True)
        self.assertEqual(out, "GROK")

    def test_launch_seat_in_the_shell(self) -> None:
        event = {"toolName": "run_terminal_command", "toolInput": {"command": 'printf %s "$AGENT_SEAT"'}}
        reply = G.hook_reply(event, {"AGENT_SEAT": "CLAUDE", "AGENT_LAUNCH_SEAT": "BF-ENGINEER"})
        command = reply["hookSpecificOutput"]["updatedInput"]["command"]
        env = {"AGENT_SEAT": "CLAUDE", "PATH": "/usr/bin:/bin"}
        out = subprocess.check_output(["/bin/bash", "-c", command], env=env, text=True)
        self.assertEqual(out, "BF-ENGINEER")

    def test_second_pass_does_not_double_prefix(self) -> None:
        event = {"tool_name": "Bash", "tool_input": {"command": "echo hi"}}
        first = G.hook_reply(event, {})
        again = G.hook_reply(
            {"tool_name": "Bash", "tool_input": first["hookSpecificOutput"]["updatedInput"]},
            {"AGENT_LAUNCH_SEAT": "OTHER"},
        )
        self.assertIsNone(again)

    def test_non_shell_untouched(self) -> None:
        self.assertIsNone(G.hook_reply({"tool_name": "Read", "tool_input": {"command": "x"}}, {}))

    def test_truncated_input_untouched(self) -> None:
        event = {"tool_name": "Bash", "toolInputTruncated": True, "tool_input": {"command": "echo hi"}}
        self.assertIsNone(G.hook_reply(event, {}))

    def test_hook_main_bad_json_is_empty(self) -> None:
        self.assertEqual(G.hook_main("not json", {}), "")


class InstallTests(unittest.TestCase):
    def test_install_writes_hook_and_wrapper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            (home / ".grok").mkdir(parents=True)
            (home / ".local" / "bin").mkdir(parents=True)
            real = root / "real-grok"
            real.write_text("#!/bin/sh\nprintf '%s\\n' \"AGENT_SEAT=$AGENT_SEAT\"\n", encoding="utf-8")
            real.chmod(0o755)
            link = home / ".local" / "bin" / "grok"
            link.symlink_to(real)
            env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
            notes = G.install(env, Path(G.__file__).resolve(), wrap=True)
            self.assertTrue(any(n.startswith("hook ") for n in notes))
            hook = json.loads((home / ".grok" / "hooks" / "seat-identity.json").read_text(encoding="utf-8"))
            command = hook["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
            self.assertTrue(command.endswith(" hook"))
            self.assertIn(G.WRAPPER_MARK, link.read_text(encoding="utf-8"))
            out = subprocess.check_output([str(link), "--help"], env={"HOME": str(home), "AGENT_SEAT": "CLAUDE", "PATH": "/usr/bin:/bin"}, text=True)
            self.assertEqual(out.strip(), "AGENT_SEAT=GROK")
            out = subprocess.check_output(
                [str(link)],
                env={"HOME": str(home), "AGENT_SEAT": "CLAUDE", "AGENT_LAUNCH_SEAT": "BF-ENGINEER", "PATH": "/usr/bin:/bin"},
                text=True,
            )
            self.assertEqual(out.strip(), "AGENT_SEAT=BF-ENGINEER")

    def test_launcher_script_gets_one_seat_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            launcher = root / "grok"
            program = root / "grok-seat-identity"
            program.write_text("#!/bin/sh\nprintf '%s\\n' GROK\n", encoding="utf-8")
            program.chmod(0o755)
            launcher.write_text("#!/bin/sh\nexport GROK_HOME=/var/grok\nexec /usr/bin/grok \"$@\"\n", encoding="utf-8")
            self.assertTrue(G.ensure_launcher_seat(launcher, program))
            self.assertFalse(G.ensure_launcher_seat(launcher, program))
            text = launcher.read_text(encoding="utf-8")
            self.assertEqual(text.count(G.WRAPPER_MARK), 1)
            self.assertLess(text.index("export AGENT_SEAT"), text.index("exec /usr/bin/grok"))

    def test_skill_patch_only_grok_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "SKILL.md"
            path.write_text(
                'else SEAT="${AGENT_SEAT:-GROK}"; fi\n'
                'export AGENT_SEAT="${AGENT_SEAT:-$SEAT}"\n'
                "and never overwrite an `AGENT_SEAT` you found already set.\n",
                encoding="utf-8",
            )
            self.assertTrue(G.patch_grok_skill(path))
            text = path.read_text(encoding="utf-8")
            self.assertIn("else SEAT=GROK; fi\n", text)
            self.assertIn('export AGENT_SEAT="$SEAT"\n', text)
            self.assertNotIn("never overwrite", text)
            self.assertIn("\u00a0 ", text)
            other = Path(tmp) / "universal.md"
            other.write_text('else SEAT="${AGENT_SEAT:?set}"; fi\n', encoding="utf-8")
            self.assertFalse(G.patch_grok_skill(other))


if __name__ == "__main__":
    unittest.main()
