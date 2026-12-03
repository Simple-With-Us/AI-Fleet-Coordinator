from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path


HERE = Path(__file__).resolve().parent
SUPPORT = Path("/home/jay/.codex/hooks/server-lane-guard")
sys.path.insert(0, str(SUPPORT / "vendor"))
SPEC = importlib.util.spec_from_file_location("guard_proposal", SUPPORT / "guard.py")
assert SPEC is not None and SPEC.loader is not None
guard = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = guard
SPEC.loader.exec_module(guard)
guard.BASE = SUPPORT


class DocsGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(dir=HERE, prefix="fixture-")
        self.root = Path(self.temp.name)
        self.code = self.root / "Code"
        self.code.mkdir()
        self.code_alias = self.root / "home" / "jay" / "Code"
        self.code_alias.parent.mkdir(parents=True)
        self.code_alias.symlink_to(self.code, target_is_directory=True)
        self.docs = self.code / "Docs"
        self.docs.mkdir()
        self.usage = self.code / "Usage-Monitor"
        self.usage.mkdir()
        (self.usage / ".git").mkdir()
        self.apps = self.root / "apps"
        self.lanes = self.apps / "lanes"
        self.lane = self.lanes / "AI-Fleet-Coordinator" / "codex-guard-fixture"
        self.lane.mkdir(parents=True)
        guard.CODE = self.code
        guard.DOCS = self.docs
        guard.LANES = self.lanes
        guard.CODE_ALIASES = (self.code, self.code_alias)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def evaluate(self, tool: str, tool_input: dict) -> str | None:
        return guard.evaluate({"tool_name": tool, "tool_input": tool_input, "cwd": str(self.lane)})

    def test_docs_mkdir_collector_and_structured_patch_are_allowed(self) -> None:
        mkdir = f"cd {self.lane} && mkdir -p {self.docs}/reports"
        self.assertIsNone(self.evaluate("Bash", {"command": mkdir}))

        collector = f"cd {self.lane} && python3 scripts/collect-repo-documents.py --output-root {self.docs}"
        script = self.lane / "scripts" / "collect-repo-documents.py"
        script.parent.mkdir()
        script.write_text("# fixture")
        self.assertIsNone(self.evaluate("exec_command", {"cmd": collector}))
        self.assertIsNotNone(self.evaluate("exec_command", {"cmd": f"cd {self.lane} && python3 -c 'print(1)' --output-root {self.docs}"}))
        self.assertIsNotNone(self.evaluate("exec_command", {"cmd": f"cd {self.lane} && python3 scripts/collect-repo-documents.py --output-root {self.docs} --index-preview-root {self.usage}"}))

        edit = self.evaluate("Write", {"file_path": str(self.docs / "README.md")})
        self.assertIsNone(edit)
        patch = f"*** Begin Patch\n*** Add File: {self.docs}/reports/README.md\n+# Reports\n*** End Patch"
        self.assertIsNone(self.evaluate("apply_patch", {"command": patch}))

    def test_docs_mutation_still_requires_explicit_absolute_working_directory(self) -> None:
        self.assertIsNotNone(self.evaluate("Bash", {"command": f"mkdir {self.docs}/reports"}))

    def test_sibling_integration_writes_and_mixed_commands_remain_blocked(self) -> None:
        sibling = self.usage / "generated.md"
        self.assertIsNotNone(self.evaluate("Write", {"file_path": str(sibling)}))
        self.assertIsNotNone(self.evaluate("apply_patch", {"command": f"*** Begin Patch\n*** Add File: {sibling}\n+blocked\n*** End Patch"}))

        mixed = f"cd {self.lane} && mkdir {self.docs}/reports && touch {sibling}"
        self.assertIsNotNone(self.evaluate("Bash", {"command": mixed}))

    def test_docs_symlink_escape_and_symlink_to_integration_repo_are_blocked(self) -> None:
        self.docs.rmdir()
        self.docs.symlink_to(self.usage, target_is_directory=True)
        self.assertIsNotNone(self.evaluate("Write", {"file_path": str(self.docs / "leak.md")}))
        patch = f"*** Begin Patch\n*** Add File: {self.docs}/patch-leak.md\n+blocked\n*** End Patch"
        self.assertIsNotNone(self.evaluate("apply_patch", {"command": patch}))

        self.docs.unlink()
        outside = self.root / "outside"
        outside.mkdir()
        self.docs.symlink_to(outside, target_is_directory=True)
        self.assertIsNotNone(self.evaluate("Write", {"file_path": str(self.docs / "leak.md")}))

    def test_home_code_alias_keeps_docs_symlink_escape_blocked(self) -> None:
        alias_document = self.code_alias / "Docs" / "report.md"
        self.assertTrue(guard.names_docs(str(alias_document), self.lane))
        self.assertTrue(guard.docs_target(str(alias_document), self.lane))
        self.assertFalse(guard.blocked_target(str(alias_document), self.lane))

        self.docs.rmdir()
        outside = self.root / "outside-alias"
        outside.mkdir()
        self.docs.symlink_to(outside, target_is_directory=True)

        self.assertTrue(guard.names_docs(str(alias_document), self.lane))
        self.assertFalse(guard.docs_target(str(alias_document), self.lane))
        self.assertTrue(guard.blocked_target(str(alias_document), self.lane))
        self.assertIsNotNone(self.evaluate("Write", {"file_path": str(alias_document)}))
        patch = (
            f"*** Begin Patch\n*** Add File: {alias_document}\n+blocked\n*** End Patch"
        )
        self.assertIsNotNone(self.evaluate("apply_patch", {"command": patch}))

    def test_git_metadata_and_nested_git_checkout_paths_are_blocked(self) -> None:
        nested = self.docs / "archive" / "repo"
        nested.mkdir(parents=True)
        (nested / ".git").mkdir()
        self.assertIsNotNone(self.evaluate("Write", {"file_path": str(nested / "report.md")}))
        self.assertIsNotNone(self.evaluate("Write", {"file_path": str(nested / ".git/config")}))
        git_read = f"cd {self.lane} && git -C {nested} status --short"
        self.assertIsNotNone(self.evaluate("Bash", {"command": git_read}))
        (self.docs / ".git").mkdir()
        self.assertIsNotNone(self.evaluate("Write", {"file_path": str(self.docs / "README.md")}))

        script = self.lane / "scripts" / "collect-repo-documents.py"
        script.parent.mkdir()
        script.write_text("# fixture")
        collector = f"cd {self.lane} && python3 scripts/collect-repo-documents.py --output-root {self.docs}"
        self.assertIsNotNone(self.evaluate("Bash", {"command": collector}))

    def test_docs_paths_cannot_smuggle_a_sibling_target_through_a_shell_token(self) -> None:
        escaped = self.docs / ".." / "Usage-Monitor" / "bad.md"
        command = f"cd {self.lane} && mkdir {escaped}"
        self.assertIsNotNone(self.evaluate("Bash", {"command": command}))

    def test_default_readonly_integration_access_and_fleet_temp_checkout_limits_remain(self) -> None:
        read = f"cd {self.usage} && git status --short"
        self.assertIsNone(self.evaluate("Bash", {"command": read}))
        self.assertIsNotNone(self.evaluate("Bash", {"command": f"cd {self.lane} && touch {self.usage}/bad.md"}))

        branch_prefix = guard.context()[1]
        self.assertIsNotNone(branch_prefix)
        lane_target = self.lanes / "AI-Fleet-Coordinator" / f"{branch_prefix}/guard-proposal"
        self.assertTrue(guard.git_allowed(["worktree", "add", "-b", f"{branch_prefix}/guard-proposal", str(lane_target)], str(self.lane)))
        self.assertFalse(guard.git_allowed(["worktree", "add", "-b", f"{branch_prefix}/guard-proposal", str(self.root / "temp-checkout")], str(self.lane)))
        allowed_shell = f"cd {self.lane} && git worktree add -b {branch_prefix}/guard-proposal {lane_target}"
        denied_shell = f"cd {self.lane} && git worktree add -b {branch_prefix}/guard-proposal {self.root}/temp-checkout"
        self.assertIsNone(self.evaluate("Bash", {"command": allowed_shell}))
        self.assertIsNotNone(self.evaluate("Bash", {"command": denied_shell}))


if __name__ == "__main__":
    unittest.main()
