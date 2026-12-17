"""Tests for fleet-cli-git-update.py:  a local bare repo stands in for GitHub, with stub tools."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "fleet_cli_git_update", HERE / "fleet-cli-git-update.py"
)
U = importlib.util.module_from_spec(spec)
spec.loader.exec_module(U)

PY_OK = "#!/usr/bin/python3\nimport sys\nsys.exit(0)\n"
PY_BROKEN = "#!/usr/bin/python3\nimport sys\nsys.exit(1)\n"
BOARD = "#!/usr/bin/python3\nimport sys\nsys.exit(2 if sys.argv[1:] == ['show'] else 0)\n"
GITCLI = "#!/usr/bin/python3\nimport sys\nsys.exit(2 if sys.argv[1:] == ['call'] else 0)\n"
BASH_OK = "#!/bin/bash\nexit 0\n"
# A stand-in for fleet-cli-release.py:  only what the updater imports.
RELEASE = """from pathlib import Path
def new_wrapper_plan(home):
    path = Path(home) / ".local/bin/recall"
    return {} if path.exists() else {path: (b"#!/bin/sh\\n", 0o755)}
def atomic_write(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)
"""


def run(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


class PrivateStateTests(unittest.TestCase):
    def test_state_is_private_and_both_file_and_directory_are_synced(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "private/state.json"
            with mock.patch.object(U.os, "fsync", wraps=os.fsync) as synced:
                U.save_state(path, {"commit": "a" * 40})
            self.assertEqual(synced.call_count, 2)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(U.load_state(path), {"commit": "a" * 40})

    def test_presend_sync_failure_preserves_old_state_and_cleans_temporary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            U.save_state(path, {"commit": "a" * 40})
            with mock.patch.object(U.os, "fsync", side_effect=OSError("synthetic failure")):
                with self.assertRaises(OSError):
                    U.save_state(path, {"commit": "b" * 40})
            self.assertEqual(U.load_state(path), {"commit": "a" * 40})
            self.assertEqual(list(Path(tmp).glob(".git-state-*")), [])

    def test_malformed_and_symlink_state_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            self.assertEqual(U.load_state(path), {})
            for text in ("broken", "[]", '{"commit":"--option"}'):
                path.write_text(text)
                with self.assertRaisesRegex(U.Failed, "invalid_state_file"):
                    U.load_state(path)
            target = Path(tmp) / "target"
            path.rename(target)
            path.symlink_to(target)
            with self.assertRaisesRegex(U.Failed, "unsafe_state_file"):
                U.load_state(path)

    def test_directory_symlink_rejected_and_flock_still_excludes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "base"
            with U.locked(base), self.assertRaisesRegex(U.Failed, "update_locked"):
                U.locked(base)
            link = Path(tmp) / "link"
            link.symlink_to(base)
            with self.assertRaisesRegex(U.Failed, "unsafe_state_directory"):
                U.locked(link)
            (base / "update.lock").unlink()
            target = Path(tmp) / "untouched"
            target.write_text("synthetic")
            (base / "update.lock").symlink_to(target)
            with self.assertRaisesRegex(U.Failed, "unsafe_lock_file"):
                U.locked(base)
            self.assertEqual(target.read_text(), "synthetic")

    def test_dash_home_clone_uses_absolute_destination_and_option_terminator(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(U, "locked"),
            mock.patch.object(
                U.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "git")
            ) as run_clone,
        ):
            with self.assertRaisesRegex(U.Failed, "clone_failed"):
                U.setup(Path("-synthetic-home"))
            argv = run_clone.call_args.args[0]
            self.assertEqual(argv[4], "--")
            self.assertTrue(Path(argv[-1]).is_absolute())


class SmokeCaseInventoryTests(unittest.TestCase):
    def test_smoke_cases_cover_simple_git(self) -> None:
        cases = {name: (script, args, expected) for name, script, args, expected in U.SMOKE_CASES}
        self.assertEqual(cases["simple_git_help"], ("scripts/simple-git", ["--help"], 0))
        self.assertEqual(cases["simple_git_usage_error"], ("scripts/simple-git", ["call"], 2))


class GitUpdateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home = root / "home"
        self.home.mkdir()
        self.origin = root / "origin.git"
        self.work = root / "work"
        run(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        run(root, "clone", "-q", str(self.origin), str(self.work))
        self.commit(simple_tools=PY_OK)
        self.remote = U.REMOTE
        U.REMOTE = str(self.origin)

    def tearDown(self) -> None:
        U.REMOTE = self.remote
        self.tmp.cleanup()

    def commit(self, simple_tools: str = PY_OK) -> str:
        files = {
            "scripts/simple-chat": simple_tools,
            "scripts/simple-notes": PY_OK,
            "scripts/simple-board": BOARD,
            "scripts/simple-git": GITCLI,
            "scripts/recall": PY_OK,
            "scripts/fleet_lanes/bin/lane": BASH_OK,
            "scripts/fleet-mode": BASH_OK,
            "scripts/fleet-cli-release.py": RELEASE,
            "scripts/fleet-cli-git-update.py": (HERE / "fleet-cli-git-update.py").read_text(),
        }
        for rel, text in files.items():
            path = self.work / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            path.chmod(0o755)
        self.commits = getattr(self, "commits", 0) + 1
        (self.work / "stamp").write_text(str(self.commits))  # every commit differs
        run(self.work, "add", "-A")
        run(self.work, "commit", "-q", "-m", "c")
        run(self.work, "push", "-q", "origin", "HEAD:main")
        return run(self.work, "rev-parse", "HEAD")

    def base(self) -> Path:
        return self.home / ".local/share/fleet-cli"

    def test_setup_points_current_at_the_checkout_pauses_the_receiver_and_adds_missing_wrappers(
        self,
    ) -> None:
        result = U.setup(self.home)
        head = run(self.work, "rev-parse", "HEAD")
        self.assertEqual(U.status(self.home)["commit"], head)
        self.assertEqual(os.readlink(self.base() / "current"), "repo")
        self.assertTrue(U.status(self.home)["current_is_checkout"])
        self.assertIn(b"retired", (self.base() / "paused").read_bytes())
        self.assertEqual(result["wrappers_written"], ["recall"])
        self.assertTrue((self.home / ".local/bin/recall").exists())

    def test_an_update_rewrites_an_older_managed_platform_letter_wrapper_and_nothing_else(
        self,
    ) -> None:
        # The server's hooks get their registry settings through this wrapper, so an older managed one is rewritten.
        self.home = (
            self.home.resolve()
        )  # the release module refuses a home behind a symlink (macOS /var)
        U.setup(self.home)
        bin_dir = self.home / ".local/bin"
        wrapper = bin_dir / "platform-letter"
        marker = "# fleet-cli managed wrapper v1"
        wrapper.write_text("#!/usr/bin/python3 -I\n" + marker + "\nimport os\n")
        other = bin_dir / "recall"
        other.write_text("#!/usr/bin/python3 -I\n" + marker + "\n# an older recall wrapper\n")
        spec = importlib.util.spec_from_file_location(
            "_real_release", HERE / "fleet-cli-release.py"
        )
        real = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(real)
        with (
            mock.patch.object(U, "release_module", return_value=real),
            mock.patch.object(U, "write_new_wrappers", return_value=[]),
        ):
            result = U.update(self.home)
            second = U.update(self.home)
        self.assertEqual(result["wrappers_refreshed"], ["platform-letter"])
        self.assertTrue(wrapper.read_text().startswith("#!/usr/bin/python3 -I\n" + marker))
        self.assertNotIn("platform-letter-registry-env", wrapper.read_text())
        self.assertNotIn("operator-registry-env", wrapper.read_text())
        self.assertIn(
            "an older recall wrapper", other.read_text()
        )  # every other wrapper is only ever written when missing
        self.assertNotIn("wrappers_refreshed", second)  # and it is not rewritten again
        # A wrapper the host wrote itself (no marker) is never touched.
        wrapper.write_text("#!/bin/sh\n# the host's own\n")
        with (
            mock.patch.object(U, "release_module", return_value=real),
            mock.patch.object(U, "write_new_wrappers", return_value=[]),
        ):
            self.assertNotIn("wrappers_refreshed", U.update(self.home))
        self.assertIn("the host's own", wrapper.read_text())

    def test_update_moves_to_a_good_commit_and_reports_unchanged_after(self) -> None:
        U.setup(self.home)
        old = run(self.work, "rev-parse", "HEAD")
        new = self.commit(simple_tools=PY_OK)
        result = U.update(self.home)
        self.assertEqual(result, {"status": "updated", "commit": new, "previous": old})
        self.assertEqual(U.update(self.home)["status"], "unchanged")

    def test_a_commit_that_fails_the_smoke_test_is_skipped_until_main_moves(self) -> None:
        U.setup(self.home)
        good = run(self.work, "rev-parse", "HEAD")
        bad = self.commit(simple_tools=PY_BROKEN)
        result = U.update(self.home)
        self.assertEqual(result["status"], "smoke_failed")
        self.assertEqual(result["reason"], "smoke_exit_mismatch_simple_chat_version")
        self.assertEqual(U.status(self.home)["commit"], good)
        self.assertEqual(U.status(self.home)["bad"], bad)
        self.assertEqual(U.update(self.home)["status"], "skipped_bad")
        self.commit(simple_tools=PY_BROKEN)
        self.assertEqual(U.main(["update", "--home", str(self.home)]), 1)
        fixed = self.commit(simple_tools=PY_OK)
        self.assertEqual(U.update(self.home)["status"], "updated")
        self.assertEqual(U.status(self.home)["commit"], fixed)
        self.assertIsNone(U.status(self.home)["bad"])

    def test_a_target_that_dropped_a_cli_is_smoked_with_the_targets_own_case_list(self) -> None:
        # The Oct 22, 2026 cutover removed a CLI while the installed updater still smoked it:
        # the host then sat on an old commit for hours, refusing to move.  The case list has to
        # come from the checkout being tested, so a CLI that is gone cannot fail the smoke.
        U.setup(self.home)
        (self.work / "scripts/simple-notes").unlink()
        updater = (HERE / "fleet-cli-git-update.py").read_text()
        trimmed = updater.replace(
            '    ("simple_notes_version", "scripts/simple-notes", ["--version"], 0),\n', ""
        )
        self.assertNotEqual(trimmed, updater)
        (self.work / "scripts/fleet-cli-git-update.py").write_text(trimmed)
        run(self.work, "add", "-A")
        run(self.work, "commit", "-q", "-m", "drop simple-notes")
        run(self.work, "push", "-q", "origin", "HEAD:main")
        new = run(self.work, "rev-parse", "HEAD")
        result = U.update(self.home)
        self.assertEqual(result["status"], "updated")
        self.assertEqual(result["commit"], new)
        self.assertEqual(U.status(self.home)["commit"], new)
        self.assertIsNone(U.status(self.home)["bad"])
        # The smoke really did read the target's own list, not the running updater's.
        cases, _scripts, _timeout = U.smoke_settings(self.base() / "repo")
        self.assertNotIn("simple_notes_version", [case[0] for case in cases])

    def test_the_running_settings_are_used_when_the_target_has_no_updater_to_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "checkout"
            repo.mkdir()
            cases, scripts, timeout = U.smoke_settings(repo)
            self.assertEqual(cases, U.SMOKE_CASES)
            self.assertEqual(scripts, U.BASH_SCRIPTS)
            self.assertEqual(timeout, U.SMOKE_TIMEOUT)

    def test_rollback_returns_to_the_previous_commit_and_skips_the_current_one(self) -> None:
        U.setup(self.home)
        first = run(self.work, "rev-parse", "HEAD")
        second = self.commit(simple_tools=PY_OK)
        U.update(self.home)
        self.assertEqual(
            U.rollback(self.home), {"status": "rolled_back", "commit": first, "bad": second}
        )
        self.assertEqual(U.update(self.home)["status"], "skipped_bad")
        with self.assertRaises(U.Failed):
            U.rollback(self.home)

    def test_a_run_killed_mid_smoke_never_leaves_an_unvalidated_commit_counted_as_good(
        self,
    ) -> None:
        U.setup(self.home)
        good = run(self.work, "rev-parse", "HEAD")
        new = self.commit(simple_tools=PY_OK)
        repo = self.base() / "repo"
        run(repo, "fetch", "-q", "origin", "main")
        run(repo, "checkout", "-q", "--detach", new)  # as if a run died during its smoke test
        result = U.update(self.home)
        self.assertEqual(result["status"], "updated")
        self.assertEqual(result["previous"], good)
        self.assertEqual(U.status(self.home)["commit"], new)

    def test_missing_current_recovers_on_unchanged_and_new_main(self) -> None:
        U.setup(self.home)
        current = self.base() / "current"
        wrapper = self.home / ".local/bin/simple-chat"
        wrapper.write_bytes(U.release_module(HERE.parent).wrapper(self.home, "scripts/simple-chat"))
        probe = [sys.executable, "-I", str(wrapper), "--version"]
        for expected in ("unchanged", "updated"):
            current.unlink()
            failed = subprocess.run(probe, capture_output=True, check=False)
            self.assertNotEqual(failed.returncode, 0)
            if expected == "updated":
                self.commit()
            result = U.update(self.home)
            self.assertEqual(result["status"], expected)
            self.assertTrue(result["current_restored"])
            self.assertEqual(os.readlink(current), "repo")
            self.assertEqual(run(current, "rev-parse", "HEAD"), result["commit"])
            subprocess.run(probe, capture_output=True, check=True)
            self.assertNotIn("current_restored", U.update(self.home))

    def test_missing_current_recovers_the_validated_checkout_on_failure_and_skip(self) -> None:
        good = U.setup(self.home)["commit"]
        bad = self.commit(PY_BROKEN)
        for expected in ("smoke_failed", "skipped_bad"):
            current = self.base() / "current"
            current.unlink()
            wrapper = self.home / ".local/bin/recall"
            wrapper.unlink()
            result = U.update(self.home)
            self.assertEqual((result["status"], result["bad"]), (expected, bad))
            self.assertTrue(result["current_restored"])
            self.assertTrue(wrapper.is_file())
            self.assertEqual(run(current, "rev-parse", "HEAD"), good)

    def test_refused_checkout_preserves_local_work_and_reconnects_previous_commit(self) -> None:
        good = U.setup(self.home)["commit"]
        current = self.base() / "current"
        current.unlink()
        local = self.base() / "repo/new-tool"
        local.write_text("local")
        (self.work / "new-tool").write_text("upstream")
        self.commit()
        with self.assertRaisesRegex(U.Failed, "git_failed_checkout"):
            U.update(self.home)
        self.assertEqual(local.read_text(), "local")
        self.assertEqual(run(current, "rev-parse", "HEAD"), good)

    def test_interrupted_checkout_cannot_be_reconnected_without_validation(self) -> None:
        U.setup(self.home)
        current = self.base() / "current"
        current.unlink()
        self.commit()
        with (
            mock.patch.object(U, "smoke", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            U.update(self.home)
        self.assertFalse(os.path.lexists(current))
        self.assertTrue(U.update(self.home)["current_restored"])

    def test_unexpected_current_is_preserved_before_advancing_the_checkout(self) -> None:
        good = U.setup(self.home)["commit"]
        self.commit()
        current = self.base() / "current"
        current.unlink()
        current.symlink_to("elsewhere")
        with self.assertRaisesRegex(U.Failed, "unexpected_current"):
            U.update(self.home)
        self.assertEqual(os.readlink(current), "elsewhere")
        current.unlink()
        current.write_text("keep")
        with self.assertRaisesRegex(U.Failed, "unexpected_current"):
            U.update(self.home)
        self.assertEqual(current.read_text(), "keep")
        self.assertEqual(run(self.base() / "repo", "rev-parse", "HEAD"), good)

    def test_recovery_never_overwrites_a_concurrently_created_destination(self) -> None:
        U.setup(self.home)
        current = self.base() / "current"
        current.unlink()

        def claim_destination(path, target):
            path.write_text("keep")
            os.symlink(target, path)

        with (
            mock.patch.object(Path, "symlink_to", claim_destination),
            self.assertRaisesRegex(U.Failed, "unexpected_current"),
        ):
            U.update(self.home)
        self.assertEqual(current.read_text(), "keep")

    def test_dirty_checkout_is_not_reconnected_even_on_unchanged_main(self) -> None:
        U.setup(self.home)
        current = self.base() / "current"
        current.unlink()
        edited = self.base() / "repo/scripts/recall"
        edited.write_text("local work")
        with self.assertRaisesRegex(U.Failed, "checkout_has_tracked_changes"):
            U.update(self.home)
        self.assertEqual(edited.read_text(), "local work")
        self.assertFalse(os.path.lexists(current))

    def test_update_does_not_activate_a_failed_first_setup(self) -> None:
        self.commit(PY_BROKEN)
        with self.assertRaisesRegex(U.Failed, "setup_smoke_failed"):
            U.setup(self.home)
        self.commit()
        with self.assertRaisesRegex(U.Failed, "not_set_up"):
            U.update(self.home)
        self.assertFalse(os.path.lexists(self.base() / "current"))

    def test_repair_requires_setup_state_and_a_retired_receiver(self) -> None:
        U.setup(self.home)
        current = self.base() / "current"
        current.unlink()
        paused = self.base() / "paused"
        paused.unlink()
        with self.assertRaisesRegex(U.Failed, "not_set_up"):
            U.update(self.home)
        paused.write_bytes(U.PAUSE_NOTE)
        (self.base() / "git-state.json").unlink()
        with self.assertRaisesRegex(U.Failed, "not_set_up"):
            U.update(self.home)
        self.assertFalse(os.path.lexists(current))

    def test_a_missing_wrapper_is_written_on_the_next_run_even_when_nothing_changed(self) -> None:
        U.setup(self.home)
        (self.home / ".local/bin/recall").unlink()
        result = U.update(self.home)
        self.assertEqual(result["status"], "unchanged")
        self.assertEqual(result["wrappers_written"], ["recall"])

    def test_setup_with_a_broken_main_leaves_current_alone(self) -> None:
        self.commit(simple_tools=PY_BROKEN)
        with self.assertRaises(U.Failed):
            U.setup(self.home)
        self.assertFalse((self.base() / "current").exists())

    def test_setup_re_run_with_a_broken_main_keeps_the_validated_commit(self) -> None:
        # A prior validated commit is a working host:  setup keeps it, still records the bad one, and
        # still points `current`, so only the never-validated case above is a failure.
        U.setup(self.home)
        good = run(self.work, "rev-parse", "HEAD")
        bad = self.commit(simple_tools=PY_BROKEN)
        result = U.setup(self.home)
        self.assertEqual(result["status"], "smoke_failed")
        self.assertEqual(U.status(self.home)["commit"], good)
        self.assertEqual(U.status(self.home)["bad"], bad)
        self.assertTrue(U.status(self.home)["current_is_checkout"])
        self.assertEqual(U.main(["setup", "--home", str(self.home)]), 1)  # smoke_failed

    def test_update_before_setup_is_refused(self) -> None:
        with self.assertRaises(U.Failed):
            U.update(self.home)
        self.assertEqual(U.main(["update", "--home", str(self.home)]), 2)

    def test_status_json_is_printable(self) -> None:
        U.setup(self.home)
        json.dumps(U.status(self.home))


class SmokeCaseTests(unittest.TestCase):
    def test_the_board_smoke_case_gives_the_same_exit_on_every_host(self) -> None:
        # The case used to be `simple-board whoami`, expecting exit 4 (missing credentials).  A host that has the seat
        # helper and a bearer for the smoke seat authenticates and exits 0, and the updater then refused every
        # release.  A usage error is decided by the argument parser before any credential or helper is consulted.
        case = next(
            c
            for c in U.SMOKE_CASES
            if c[1] == "scripts/simple-board" and c[0] != "simple_board_help"
        )
        self.assertEqual((case[2], case[3]), (["show"], 2))
        with tempfile.TemporaryDirectory() as home:
            env = {"HOME": home, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "AGENT_SEAT": "CODEX"}
            result = subprocess.run(
                [sys.executable, "-I", "-B", str(HERE / "simple-board"), *case[2]],
                env=env,
                cwd=home,
                capture_output=True,
                timeout=30,
            )
        self.assertEqual(result.returncode, case[3])


class InstructionSectionTests(unittest.TestCase):
    """The managed Fleet Tools block in ~/.claude/CLAUDE.md and ~/AGENTS.md."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / "home"
        self.repo = Path(self._tmp.name) / "repo"
        (self.repo / "scripts/fleet-instructions").mkdir(parents=True)
        self.home.mkdir()
        self.source = self.repo / U.SECTION_SOURCE

    def put(self, text: str) -> None:
        self.source.write_text(text)

    def claude(self) -> Path:
        return self.home / ".claude/CLAUDE.md"

    def test_creates_claude_md_but_not_a_missing_agents_md(self) -> None:
        self.put("## Fleet Tools\n\n- one\n")
        result = U.apply_section(self.home, self.repo)
        self.assertEqual(result["instructions_written"], [".claude/CLAUDE.md"])
        text = self.claude().read_text()
        self.assertTrue(text.startswith(U.SECTION_BEGIN) and text.rstrip().endswith(U.SECTION_END))
        self.assertIn("- one", text)
        self.assertFalse((self.home / "AGENTS.md").exists())

    def test_text_outside_the_markers_is_kept_and_the_block_is_replaced_in_place(self) -> None:
        (self.home / "AGENTS.md").write_text("# mine\n\nkeep this\n")
        self.put("## Fleet Tools\n\n- one\n")
        U.apply_section(self.home, self.repo)
        self.put("## Fleet Tools\n\n- two\n")
        U.apply_section(self.home, self.repo)
        text = (self.home / "AGENTS.md").read_text()
        self.assertTrue(text.startswith("# mine\n\nkeep this\n"))
        self.assertIn("- two", text)
        self.assertNotIn("- one", text)
        self.assertEqual(text.count(U.SECTION_BEGIN), 1)

    def test_a_second_run_with_the_same_text_changes_nothing_and_makes_no_backup(self) -> None:
        self.put("## Fleet Tools\n\n- one\n")
        U.apply_section(self.home, self.repo)
        before = self.claude().read_text()
        backups = sorted(U.paths(self.home)["backups"].glob("*"))
        self.assertEqual(U.apply_section(self.home, self.repo), {})
        self.assertEqual(self.claude().read_text(), before)
        self.assertEqual(sorted(U.paths(self.home)["backups"].glob("*")), backups)

    def test_a_changed_file_is_backed_up_first(self) -> None:
        (self.home / "AGENTS.md").write_text("original\n")
        self.put("## Fleet Tools\n\n- one\n")
        U.apply_section(self.home, self.repo)
        backups = list(U.paths(self.home)["backups"].glob("agents.*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), "original\n")
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)

    def test_rollback_restores_the_files_and_stays_off_until_the_text_changes(self) -> None:
        (self.home / "AGENTS.md").write_text("original\n")
        self.put("## Fleet Tools\n\n- one\n")
        U.apply_section(self.home, self.repo)
        result = U.restore_sections(self.home)
        self.assertEqual(sorted(result["instructions_restored"]), ["agents", "claude"])
        self.assertEqual((self.home / "AGENTS.md").read_text(), "original\n")
        self.assertFalse(self.claude().exists())  # the updater created it, so it is removed
        self.assertEqual(U.apply_section(self.home, self.repo), {})
        self.assertFalse(self.claude().exists())
        self.put("## Fleet Tools\n\n- two\n")
        self.assertTrue(U.apply_section(self.home, self.repo))
        self.assertIn("- two", self.claude().read_text())

    def test_a_commit_without_the_section_file_writes_nothing(self) -> None:
        self.assertEqual(U.apply_section(self.home, self.repo), {})
        self.assertFalse(self.claude().exists())

    def test_a_symlinked_instruction_file_is_never_written(self) -> None:
        target = Path(self._tmp.name) / "elsewhere.md"
        target.write_text("x\n")
        self.claude().parent.mkdir()
        self.claude().symlink_to(target)
        self.put("## Fleet Tools\n\n- one\n")
        U.apply_section(self.home, self.repo)
        self.assertEqual(target.read_text(), "x\n")

    def test_a_begin_marker_without_an_end_keeps_everything_after_it(self) -> None:
        (self.home / "AGENTS.md").write_text(U.SECTION_BEGIN + "\nhand text\n")
        self.put("## Fleet Tools\n\n- one\n")
        U.apply_section(self.home, self.repo)
        text = (self.home / "AGENTS.md").read_text()
        self.assertIn("hand text", text)
        self.assertIn("- one", text)

    def test_an_orphaned_begin_marker_before_a_full_block_keeps_the_text_between(self) -> None:
        (self.home / "AGENTS.md").write_text(
            U.SECTION_BEGIN
            + "\nhand text\n"
            + U.SECTION_BEGIN
            + "\n- old\n"
            + U.SECTION_END
            + "\ntail\n"
        )
        self.put("## Fleet Tools\n\n- one\n")
        U.apply_section(self.home, self.repo)
        text = (self.home / "AGENTS.md").read_text()
        self.assertIn("hand text", text)
        self.assertIn("- one", text)
        self.assertNotIn("- old", text)
        self.assertIn("tail", text)

    def test_an_orphaned_end_marker_does_not_stack_another_block_on_every_run(self) -> None:
        (self.home / "AGENTS.md").write_text("hand text\n" + U.SECTION_END + "\n")
        self.put("## Fleet Tools\n\n- one\n")
        U.apply_section(self.home, self.repo)
        text = (self.home / "AGENTS.md").read_text()
        self.assertIn("hand text", text)
        self.assertEqual(text.count(U.SECTION_END), 1)
        self.assertEqual(U.apply_section(self.home, self.repo), {})
        self.assertEqual((self.home / "AGENTS.md").read_text(), text)

    def test_a_failed_write_keeps_the_rollback_pointer_of_the_file_already_written(self) -> None:
        (self.home / "AGENTS.md").write_text("original\n")
        self.put("## Fleet Tools\n\n- one\n")
        real, targets = U.write_text, []

        def flaky(path, text, mode=None):
            if path.parent != U.paths(self.home)["backups"]:
                targets.append(path)
                if len(targets) == 2:
                    raise OSError("disk")
            return real(path, text, mode)

        with mock.patch.object(U, "write_text", flaky):
            result = U.apply_section(self.home, self.repo)
        self.assertTrue(result["instructions_error"].startswith("write_failed:"))
        record = U.load_state(U.paths(self.home)["instructions"])
        self.assertEqual(len(record["files"]), 1)
        U.restore_sections(self.home)

    def test_the_tracked_section_text_names_the_identity_rule(self) -> None:
        text = (HERE / "fleet-instructions/fleet-tools-section.md").read_text()
        self.assertIn('{"identity": "CLAUDE"}', text)
        self.assertIn("identities", text)

    def test_the_instructions_command_applies_checks_and_rolls_back(self) -> None:
        self.put("## Fleet Tools\n\n- one\n")
        base = ["--home", str(self.home), "--repo", str(self.repo)]
        self.assertEqual(U.main(["instructions", *base]), 0)
        self.assertIn("- one", self.claude().read_text())
        self.assertEqual(U.main(["instructions", *base, "--check"]), 0)
        self.put("## Fleet Tools\n\n- two\n")
        self.assertEqual(U.main(["instructions", *base, "--check"]), 1)
        self.assertEqual(U.main(["instructions", *base]), 0)
        self.assertEqual(U.main(["instructions", *base, "--check"]), 0)
        self.assertEqual(U.main(["instructions", "--home", str(self.home), "--rollback"]), 0)
        self.assertEqual(
            U.main(["instructions", *base, "--check"]), 0
        )  # off on purpose after a rollback


if __name__ == "__main__":
    unittest.main()
