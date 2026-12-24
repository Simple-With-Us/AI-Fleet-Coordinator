"""Cloud-session lifecycle hooks and installer (AFC-1085).  Temp homes only."""
from __future__ import annotations

import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "fleet-cloud"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hook = load("fleet_cloud_session", PLUGIN / "hooks" / "cloud_session.py")
installer = load("install_cloud_lifecycle", ROOT / "scripts" / "install-cloud-lifecycle.py")


def tool(name: str, **args) -> str:
    block = {"type": "tool_use", "name": name, "input": args}
    return json.dumps({"type": "assistant", "message": {"content": [block]}})


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = {
            "HOME": tmp.name,
            "CLAUDE_CODE_REMOTE": "true",
            "CLAUDE_CODE_REMOTE_SESSION_ID": "cse_abc123",
        }

    def run_hook(self, event: str, payload: dict, now: float = 1000.0, env=None):
        out = io.StringIO()
        code = hook.main(
            [event], io.StringIO(json.dumps(payload)), out, env or self.env, now=now
        )
        self.assertEqual(code, 0)
        return json.loads(out.getvalue()) if out.getvalue() else None


class HookTests(Base):
    def test_silent_outside_a_cloud_session_and_when_switched_off(self):
        for env in ({"HOME": str(self.home)}, {**self.env, "FLEET_CLOUD_HOOKS": "0"}):
            self.assertIsNone(self.run_hook("session-start", {}, env=env))
        self.assertFalse((self.home / ".claude").exists())

    def test_session_start_gives_the_claude_ai_id_and_the_rules(self):
        text = self.run_hook("session-start", {})["hookSpecificOutput"]["additionalContext"]
        self.assertIn("session_abc123", text)
        self.assertIn("## Fleet cloud session", text)

    def test_session_start_does_not_repeat_rules_already_in_claude_md(self):
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "CLAUDE.md").write_text(hook.RULES_MARKER, encoding="utf-8")
        text = self.run_hook("session-start", {})["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("## Fleet cloud session", text)

    def test_the_same_event_registered_twice_speaks_once(self):
        self.assertIsNotNone(self.run_hook("prompt", {"prompt": "a"}, now=1000.0))
        self.assertIsNone(self.run_hook("prompt", {"prompt": "a"}, now=1001.0))

    def test_letter_is_asked_at_most_every_ten_minutes(self):
        asked = []
        for index, now in enumerate((1000.0, 1100.0, 1601.0)):
            out = self.run_hook("prompt", {"prompt": str(index)}, now=now)
            asked.append("letter_request" in out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(asked, [True, False, True])

    def stop(self, lines: list[str], now: float, **extra):
        transcript = self.home / "transcript.jsonl"
        transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return self.run_hook("stop", {"transcript_path": str(transcript), **extra}, now=now)

    def test_no_work_no_close_out(self):
        lines = [
            tool("Read", file_path="/home/user/a.py"),
            tool("Write", file_path="/tmp/scratch.py"),
            tool("Bash", command="git status && git log"),
            "not json",
        ]
        self.assertIsNone(self.stop(lines, 1000.0))

    def test_work_is_recognised(self):
        for line in (
            tool("Edit", file_path="/home/user/repo/a.py"),
            tool("Bash", command="cd repo && git commit -m x"),
            tool("Bash", command="git -C repo push -u origin claude/x"),
            tool("mcp__Fleet_Tools__gr_wf_files_put"),
        ):
            with self.subTest(line=line):
                transcript = self.home / "t.jsonl"
                transcript.write_text(line, encoding="utf-8")
                self.assertEqual(hook.missing_closeout(transcript), list(hook.CLOSEOUT))

    def test_blocks_once_per_work_unit(self):
        work = tool("Edit", file_path="/home/user/repo/a.py")
        first = self.stop([work], 1000.0)
        self.assertEqual(first["decision"], "block")
        self.assertIn("Apple Note", first["reason"])
        self.assertIsNone(self.stop([work, tool("Read", file_path="/x")], 1100.0))

        closed = [
            work,
            tool("mcp__Fleet__linear_status"),
            tool("mcp__Fleet__zulip_post"),
            tool("mcp__Fleet__notes_create"),
        ]
        self.assertIsNone(self.stop(closed, 1200.0))
        self.assertEqual(self.stop(closed + [work], 1300.0)["decision"], "block")

    def test_never_blocks_twice_in_a_row(self):
        work = tool("Edit", file_path="/home/user/repo/a.py")
        self.assertIsNone(self.stop([work], 1000.0, stop_hook_active=True))

    def test_bad_input_is_ignored(self):
        out = io.StringIO()
        self.assertEqual(hook.main(["stop"], io.StringIO("{not json"), out, self.env), 0)
        self.assertEqual(out.getvalue(), "")


class InstallerTests(Base):
    def test_install_is_idempotent_and_keeps_what_was_there(self):
        claude = self.home / ".claude"
        claude.mkdir()
        (claude / "CLAUDE.md").write_text("Mine.\n", encoding="utf-8")
        mine = {"hooks": [{"type": "command", "command": "mine"}]}
        (claude / "settings.json").write_text(
            json.dumps({"model": "x", "hooks": {"Stop": [mine]}}), encoding="utf-8"
        )
        installer.install(self.home)
        first = [(claude / name).read_text("utf-8") for name in ("CLAUDE.md", "settings.json")]
        installer.install(self.home)
        second = [(claude / name).read_text("utf-8") for name in ("CLAUDE.md", "settings.json")]

        self.assertEqual(first, second)
        self.assertTrue(first[0].startswith("Mine.\n"))
        self.assertEqual(first[0].count(installer.BEGIN), 1)
        settings = json.loads(first[1])
        self.assertEqual(settings["model"], "x")
        self.assertEqual(settings["hooks"]["Stop"][0], mine)
        self.assertEqual(
            sorted(settings["hooks"]), ["SessionStart", "Stop", "UserPromptSubmit"]
        )
        for name in installer.FILES:
            self.assertTrue((claude / "fleet" / name).is_file())

    def test_unreadable_settings_are_left_alone(self):
        claude = self.home / ".claude"
        claude.mkdir()
        (claude / "settings.json").write_text("{broken", encoding="utf-8")
        done = installer.install(self.home)
        self.assertEqual((claude / "settings.json").read_text("utf-8"), "{broken")
        self.assertIn("settings.json skipped (not the expected shape)", done)

    def test_only_a_cloud_vm_qualifies(self):
        here = str(self.home)
        self.assertTrue(installer.looks_like_cloud({"CLAUDE_CODE_REMOTE": "true"}, "darwin", "/no"))
        self.assertTrue(installer.looks_like_cloud({}, "linux", here))
        self.assertFalse(installer.looks_like_cloud({}, "darwin", here))
        self.assertFalse(installer.looks_like_cloud({}, "linux", "/no/such/dir"))
        self.assertFalse(
            installer.looks_like_cloud({"FLEET_SERVER_VOLUME": "/v"}, "linux", here)
        )


class PackagingTests(unittest.TestCase):
    def test_the_marketplace_lists_the_plugin_at_its_version(self):
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text("utf-8"))
        entry = next(p for p in market["plugins"] if p["name"] == "fleet-cloud")
        manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text("utf-8"))
        self.assertEqual(entry["source"], "./plugins/fleet-cloud")
        self.assertEqual(entry["version"], manifest["version"])

    def test_the_plugin_and_the_installer_wire_the_same_events(self):
        hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text("utf-8"))["hooks"]
        self.assertEqual(sorted(hooks), sorted(installer.EVENTS))
        for event, word in installer.EVENTS.items():
            self.assertTrue(hooks[event][0]["hooks"][0]["command"].endswith(f" {word}"))


if __name__ == "__main__":
    unittest.main()
