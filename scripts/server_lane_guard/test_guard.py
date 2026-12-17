"""Regression cases for the installed server guard.  Does not execute commands."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("lane_guard", Path(__file__).with_name("guard.py"))
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)

# Roots come from the guard under test, so the suite passes on any host account.
HOME = str(g.CODE.parent)
CODE = str(g.CODE)
APPS = str(g.LANES.parent)
LANES = str(g.LANES)


class GuardTests(unittest.TestCase):
    def bash(self, command, cwd=f"{CODE}/Example-Repo", **extra):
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
        # The worktree case is a Codex branch, so name that seat instead of
        # inheriting whichever seat happens to be running this suite.
        with patch.dict(g.os.environ, {"AGENT_SEAT": "CODEX", "AGENT_LAUNCHER": "", "AGENT_LAUNCH_SEAT": ""}):
            for cmd in ["git status --short --branch", "git worktree list", "ls -la", "rg -n pattern app",
                        "cat AGENTS.md", "sed -n '1,20p' AGENTS.md", "git fetch origin main",
                        "echo hi", "printf hi", f"cd {CODE}/Example-Repo && echo hi",
                        "git merge --ff-only origin/main", "git pull --ff-only origin main",
                        "git status && git diff", f"cd {LANES}/Example-Repo/codex-demo && npm test",
                        f"git worktree add -b codex/demo {LANES}/Example-Repo/codex-demo origin/main"]:
                with self.subTest(cmd=cmd):
                    self.assertIsNone(self.bash(cmd))

    def test_absolute_targets_from_lane(self):
        cwd = f"{LANES}/Example-Repo/codex-demo"
        for cmd in [f"touch {CODE}/Example-Repo/a", f"git -C {CODE}/Example-Repo commit -am x",
                    f"cp file {CODE}/Example-Repo/file", f"echo x > {CODE}/Example-Repo/a",
                    f"python3 -c 'open(\"{CODE}/Example-Repo/a\", \"w\")'",
                    f"cd {CODE}/Example-Repo; npm test"]:
            with self.subTest(cmd=cmd):
                self.assertTrue(self.bash(cmd, cwd))
        self.assertIsNone(self.bash(f"git -C {CODE}/Example-Repo status", cwd))
        self.assertTrue(self.bash("npm test", cwd))
        self.assertIsNone(self.bash("cd " + cwd + " && npm test", cwd))

    def test_per_call_workdir_wins(self):
        self.assertTrue(self.bash("npm test", workdir=f"{LANES}/Example-Repo/codex-demo"))
        self.assertTrue(self.bash("npm test", f"{HOME}", workdir=f"{CODE}/Example-Repo"))

    def test_omitted_native_workdir_requires_explicit_cd(self):
        cwd = f"{LANES}/Example-Repo/codex-demo"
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
                self.assertTrue(g.evaluate({"tool_name": tool, "cwd": f"{HOME}", "tool_input": {key: f"{CODE}/Example-Repo/a"}}))
                self.assertIsNone(g.evaluate({"tool_name": tool, "cwd": f"{HOME}", "tool_input": {key: f"{LANES}/Example-Repo/codex-demo/a"}}))

    def test_patch_paths(self):
        for action in ["Add File", "Update File", "Delete File", "Move to"]:
            patch = f"*** Begin Patch\n*** %s: {CODE}/Example-Repo/a\n*** End Patch" % action
            self.assertTrue(g.evaluate({"tool_name": "apply_patch", "cwd": f"{HOME}", "tool_input": {"command": patch}}))
        patch = "*** Begin Patch\n*** Add File: a\n+x\n*** End Patch"
        self.assertTrue(g.evaluate({"tool_name": "apply_patch", "cwd": f"{CODE}/Example-Repo", "tool_input": {"command": patch}}))
        self.assertIsNone(g.evaluate({"tool_name": "apply_patch", "cwd": f"{LANES}/Example-Repo/codex-demo", "tool_input": {"command": patch}}))

    def test_fleet_temp_checkout_and_wrong_worktree_blocked(self):
        # Synthetic registry identities: no live owner or app names in fixtures.
        registry = {"owner": "Fixture-Org",
                    "apps": [{"repo": "Fixture-Repo", "codeDir": "Fixture-Repo",
                              "worktreePrefix": "fixture"}],
                    "seats": []}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(registry, fh)
            registry_path = fh.name
        try:
            with patch.dict(g.os.environ, {"FLEET_APPS_JSON": registry_path}):
                self.assertTrue(self.bash("git clone https://github.com/Fixture-Org/Fixture-Repo /tmp/task", f"{HOME}"))
        finally:
            Path(registry_path).unlink()
        self.assertTrue(self.bash(f"git -C {CODE}/Example-Repo worktree add {APPS}/task origin/main", f"{HOME}"))
        self.assertTrue(self.bash(f"git -C {CODE}/Example-Repo worktree add /tmp/task origin/main", f"{HOME}"))

    def test_symlink_target(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "integration").symlink_to(f"{CODE}/Example-Repo")
            self.assertTrue(self.bash("touch %s/integration/a" % d, f"{HOME}"))

    def test_launcher_seat_branch_prefix_preserved(self):
        environment = {"AGENT_SEAT": "CODEX", "AGENT_LAUNCHER": "BotFleet", "AGENT_LAUNCH_SEAT": "CLAUDE"}
        with patch.dict(g.os.environ, environment, clear=True):
            self.assertIsNone(self.bash(f"git worktree add -b claude/demo {LANES}/Example-Repo/claude-demo origin/main"))
            self.assertTrue(self.bash(f"git worktree add -b codex/demo {LANES}/Example-Repo/codex-demo origin/main"))
            self.assertEqual(g.os.environ["AGENT_SEAT"], "CODEX")

class RobustnessTests(unittest.TestCase):
    def test_broken_install_allows_instead_of_denying_everything(self):
        saved = g.temp_guard
        try:
            g.temp_guard = None
            self.assertIsNone(g.shell_reason("git status", str(g.LANES)))
        finally:
            g.temp_guard = saved

    def test_variable_expanded_redirect_target_is_denied(self):
        self.assertEqual(g.shell_reason("echo x > $HOME/Code/BotFleet/oops", str(Path.home())), g.REASON)
        self.assertEqual(g.shell_reason(f"echo x > ${HOME}/Code/BotFleet/oops", str(Path.home())), g.REASON)

    def test_empty_agent_seat_treated_as_unset(self):
        with patch.dict(g.os.environ, {"AGENT_SEAT": "CODEX"}, clear=True):
            expected = g.context()[1]
        self.assertIsNotNone(expected)
        with patch.dict(g.os.environ, {"AGENT_SEAT": ""}, clear=True):
            self.assertEqual(g.context()[1], expected)

    def test_context_is_cached_per_environment(self):
        self.assertIs(g.context(), g.context())


if __name__ == "__main__":
    unittest.main()
