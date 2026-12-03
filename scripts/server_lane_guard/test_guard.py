"""Regression cases for the installed server guard.  Does not execute commands."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("lane_guard", Path(__file__).with_name("guard.py"))
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)


class GuardTests(unittest.TestCase):
    def bash(self, command, cwd="/home/jay/Code/Congress.Trade", **extra):
        return g.evaluate({"tool_name": "Bash", "cwd": cwd,
                           "tool_input": {"command": command, **extra}})

    def test_integration_writes_blocked(self):
        for cmd in ["touch file", "npm test", "git checkout -b codex/wrong", "git commit -am x",
                    "git reset --hard", "git pull", "git merge origin/main", "echo hi > a",
                    "python3 -c 'open(\"file\",\"w\").write(\"x\")'", "sed -i s/a/b/ file",
                    "rg --pre 'touch bad' a", "git diff --output=bad", "git -c core.pager=bad log",
                    "cat $(touch bad)", "cat file; touch bad", "cat file\ntouch bad",
                    "cat file;\ntouch bad", "cat file # comment\ntouch bad"]:
            with self.subTest(cmd=cmd):
                self.assertTrue(self.bash(cmd))

    def test_inspection_and_maintenance_allowed(self):
        for cmd in ["git status --short --branch", "git worktree list", "ls -la", "rg -n pattern app",
                    "cat AGENTS.md", "sed -n '1,20p' AGENTS.md", "git fetch origin main",
                    "git merge --ff-only origin/main", "git pull --ff-only origin main",
                    "git status && git diff", "cd /home/jay/apps/lanes/Congress.Trade/codex-demo && npm test",
                    "git worktree add -b codex/demo /home/jay/apps/lanes/Congress.Trade/codex-demo origin/main"]:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.bash(cmd))

    def test_absolute_targets_from_lane(self):
        cwd = "/home/jay/apps/lanes/Congress.Trade/codex-demo"
        for cmd in ["touch /home/jay/Code/Congress.Trade/a", "git -C /home/jay/Code/Congress.Trade commit -am x",
                    "cp file /home/jay/Code/Congress.Trade/file", "echo x > /home/jay/Code/Congress.Trade/a",
                    "python3 -c 'open(\"/home/jay/Code/Congress.Trade/a\", \"w\")'",
                    "cd /home/jay/Code/Congress.Trade; npm test"]:
            with self.subTest(cmd=cmd):
                self.assertTrue(self.bash(cmd, cwd))
        self.assertIsNone(self.bash("git -C /home/jay/Code/Congress.Trade status", cwd))
        self.assertTrue(self.bash("npm test", cwd))
        self.assertIsNone(self.bash("cd " + cwd + " && npm test", cwd))

    def test_per_call_workdir_wins(self):
        self.assertTrue(self.bash("npm test", workdir="/home/jay/apps/lanes/Congress.Trade/codex-demo"))
        self.assertTrue(self.bash("npm test", "/home/jay", workdir="/home/jay/Code/Congress.Trade"))

    def test_omitted_native_workdir_requires_explicit_cd(self):
        cwd = "/home/jay/apps/lanes/Congress.Trade/codex-demo"
        for cmd in ["touch relative", "cat file > relative", "cd " + cwd + "; touch relative",
                    "cat $(touch relative)", "cat <(touch relative)",
                    "cd " + cwd + " || touch relative", "cd " + cwd + " | cat; touch relative",
                    "cd " + cwd + " && pwd & touch relative"]:
            with self.subTest(cmd=cmd):
                self.assertTrue(self.bash(cmd, cwd))
        self.assertIsNone(self.bash("cd -- " + cwd + " && touch relative", cwd))

    def test_edit_write_inputs(self):
        for tool in ["Edit", "Write"]:
            for key in ["file_path", "path"]:
                self.assertTrue(g.evaluate({"tool_name": tool, "cwd": "/home/jay", "tool_input": {key: "/home/jay/Code/Congress.Trade/a"}}))
                self.assertIsNone(g.evaluate({"tool_name": tool, "cwd": "/home/jay", "tool_input": {key: "/home/jay/apps/lanes/Congress.Trade/codex-demo/a"}}))

    def test_patch_paths(self):
        for action in ["Add File", "Update File", "Delete File", "Move to"]:
            patch = "*** Begin Patch\n*** %s: /home/jay/Code/Congress.Trade/a\n*** End Patch" % action
            self.assertTrue(g.evaluate({"tool_name": "apply_patch", "cwd": "/home/jay", "tool_input": {"command": patch}}))
        patch = "*** Begin Patch\n*** Add File: a\n+x\n*** End Patch"
        self.assertTrue(g.evaluate({"tool_name": "apply_patch", "cwd": "/home/jay/Code/Congress.Trade", "tool_input": {"command": patch}}))
        self.assertIsNone(g.evaluate({"tool_name": "apply_patch", "cwd": "/home/jay/apps/lanes/Congress.Trade/codex-demo", "tool_input": {"command": patch}}))

    def test_fleet_temp_checkout_and_wrong_worktree_blocked(self):
        self.assertTrue(self.bash("git clone https://github.com/Simple-With-Us/Congress.Trade /tmp/task", "/home/jay"))
        self.assertTrue(self.bash("git -C /home/jay/Code/Congress.Trade worktree add /home/jay/apps/task origin/main", "/home/jay"))
        self.assertTrue(self.bash("git -C /home/jay/Code/Congress.Trade worktree add /tmp/task origin/main", "/home/jay"))

    def test_symlink_target(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "integration").symlink_to("/home/jay/Code/Congress.Trade")
            self.assertTrue(self.bash("touch %s/integration/a" % d, "/home/jay"))

    def test_launcher_seat_branch_prefix_preserved(self):
        environment = {"AGENT_SEAT": "CODEX", "AGENT_LAUNCHER": "BotFleet", "AGENT_LAUNCH_SEAT": "CLAUDE"}
        with patch.dict(g.os.environ, environment, clear=True):
            self.assertIsNone(self.bash("git worktree add -b claude/demo /home/jay/apps/lanes/Congress.Trade/claude-demo origin/main"))
            self.assertTrue(self.bash("git worktree add -b codex/demo /home/jay/apps/lanes/Congress.Trade/codex-demo origin/main"))
            self.assertEqual(g.os.environ["AGENT_SEAT"], "CODEX")


if __name__ == "__main__":
    unittest.main()
