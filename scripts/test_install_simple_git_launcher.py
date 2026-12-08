"""Tests for scripts/install-simple-git-launcher.py: verify before switching, last-good on
failure, a tool-written receipt, the recovery of an interrupted candidate, and the managed
catch-up after offline time.

Run:  python3 -m unittest scripts/test_install_simple_git_launcher.py   (from the repo root)
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


inst = _load("simple_git_launcher_under_test", HERE / "install-simple-git-launcher.py")
md = _load("mac_deploy_under_test", HERE / "mac-deploy.py")

# The five files a push client release carries.  The launcher is executable; the rest are not.
CLIENT_FILES = {
    "scripts/simple-git": (
        "#!/usr/bin/env python3\nimport sys\nsys.exit(0 if sys.argv[1:] == ['--help'] else 2)\n",
        0o755,
    ),
    "scripts/git-tools/git": ("print('git')\n", 0o644),
    "scripts/git-tools/catalog.json": ('{"tools": []}\n', 0o644),
    "scripts/git-tools/export_catalog.py": ("print('export')\n", 0o644),
    "scripts/simple_tools/secretscan.py": ("print('scan')\n", 0o644),
}


def sh(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.home = self.root / "home"
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.home / ".local" / "bin").mkdir(parents=True)
        (self.home / ".local" / "share").mkdir(parents=True)
        self.write_client_files()
        sh(self.repo, "init", "-q")
        self.sha = self.commit("one")

    def write_client_files(self) -> None:
        for name, (text, mode) in CLIENT_FILES.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            os.chmod(path, mode)

    def commit(self, msg: str) -> str:
        sh(self.repo, "add", "-A")
        sh(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg)
        return sh(self.repo, "rev-parse", "HEAD")

    def launcher(self) -> Path:
        return self.home / ".local" / "bin" / "simple-git"

    def share(self) -> Path:
        return self.home / ".local" / "share" / "simple-git"

    def release(self, commit: str | None = None) -> Path:
        return self.share() / "releases" / inst.release_name(commit or self.sha)

    def install_previous(self) -> Path:
        """A live launcher on some earlier release, so the rollback target has a value."""
        previous = self.share() / "releases" / ("afc-main-" + "0" * 40)
        (previous / "scripts").mkdir(parents=True)
        (previous / "scripts" / "simple-git").write_text("old\n")
        os.chmod(previous / "scripts" / "simple-git", 0o755)
        inst.replace_symlink(self.launcher(), previous / "scripts" / "simple-git")
        return previous

    def _child_peak_rss(self, launcher: Path) -> int:
        """The peak resident size of a fresh process that ran the launcher, in bytes.

        The probe reports its own peak from /proc/self/status (VmHWM), which is fresh after
        an exec.  resource.getrusage(RUSAGE_SELF).ru_maxrss is not:  a fork inherits the
        parent's counter and Linux does not reset it on exec, so the probe would report the
        peak of this test process and the two measurements would be equal whatever the
        activator did with the launcher's output.
        """
        probe = self.root / "rss-probe.py"
        probe.write_text(
            "import importlib.machinery, importlib.util, pathlib, resource, sys\n"
            f"loader = importlib.machinery.SourceFileLoader("
            f"'probe_act', {str(HERE / 'install-simple-git-launcher.py')!r})\n"
            "spec = importlib.util.spec_from_loader(loader.name, loader)\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "loader.exec_module(mod)\n"
            f"mod.launcher_runs(pathlib.Path({str(launcher)!r}))\n"
            "peak = 0\n"
            "try:\n"
            "    for line in pathlib.Path('/proc/self/status').read_text().splitlines():\n"
            "        if line.startswith('VmHWM:'):\n"
            "            peak = int(line.split()[1]) * 1024\n"
            "            break\n"
            "except OSError:\n"
            "    pass\n"
            "if not peak:\n"
            "    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss\n"
            "    peak = peak if sys.platform == 'darwin' else peak * 1024\n"
            "print(peak)\n"
        )
        done = subprocess.run(
            [sys.executable, str(probe)], capture_output=True, text=True, check=True
        )
        return int(done.stdout.strip().splitlines()[-1])

    def fake_build(self, mangle=None):
        """A stand-in for the builder that writes a release the way the builder writes one."""

        def build(repo, commit, destination):
            for name, (text, mode) in CLIENT_FILES.items():
                path = destination / name
                path.parent.mkdir(parents=True, exist_ok=True)
                data = text if mangle is None or name != mangle[0] else mangle[1]
                path.write_text(data)
                os.chmod(path, mode)
            (destination / "push-release-manifest.json").write_text("{}")

        return build


class Activate(Base):
    def test_activates_and_writes_a_tool_written_receipt(self):
        result = inst.activate(self.repo, self.home, None)
        self.assertEqual(result["status"], "activated")
        self.assertTrue(self.launcher().is_symlink())
        self.assertEqual(
            os.path.realpath(self.launcher()), str(self.release() / "scripts" / "simple-git")
        )
        receipt = json.loads((self.release() / "push-release-manifest.json").read_text())
        self.assertEqual(receipt["state"], "ACTIVE")
        self.assertTrue(receipt["activation_performed"])
        self.assertEqual(receipt["source_commit"], self.sha)
        self.assertEqual(set(receipt["files"]), set(CLIENT_FILES))
        self.assertIn("rollback", receipt["note"])

    def test_the_receipt_digests_match_the_commit(self):
        inst.activate(self.repo, self.home, None)
        receipt = json.loads((self.release() / "push-release-manifest.json").read_text())
        for name, (text, _mode) in CLIENT_FILES.items():
            self.assertEqual(receipt["files"][name], inst._builder.digest(text.encode()))

    def test_the_scanner_copy_is_byte_identical_to_the_commit(self):
        inst.activate(self.repo, self.home, None)
        installed = self.release() / "scripts" / "simple_tools" / "secretscan.py"
        committed = self.repo / "scripts" / "simple_tools" / "secretscan.py"
        self.assertEqual(installed.read_bytes(), committed.read_bytes())

    def test_refuses_release_bytes_that_differ_from_the_commit(self):
        previous = self.install_previous()
        with (
            mock.patch.object(
                inst._builder,
                "build_from_repo",
                side_effect=self.fake_build(("scripts/git-tools/git", "drift\n")),
            ),
            self.assertRaises(inst.Failed),
        ):
            inst.activate(self.repo, self.home, None)
        self.assertEqual(
            os.path.realpath(self.launcher()), str(previous / "scripts" / "simple-git")
        )
        # The unusable candidate is removed, so the next run rebuilds it instead of refusing
        # the same broken release forever.
        self.assertFalse(self.release().exists())

    def test_a_failed_candidate_is_rebuilt_on_the_next_run(self):
        with (
            mock.patch.object(
                inst._builder,
                "build_from_repo",
                side_effect=self.fake_build(("scripts/git-tools/git", "drift\n")),
            ),
            self.assertRaises(inst.Failed),
        ):
            inst.activate(self.repo, self.home, None)
        self.assertFalse(self.release().exists())
        result = inst.activate(self.repo, self.home, None)
        self.assertEqual(result["status"], "activated")
        self.assertTrue(self.release().exists())

    def test_refuses_a_release_mode_that_differs_from_the_commit(self):
        previous = self.install_previous()

        def build(repo, commit, destination):
            self.fake_build()(repo, commit, destination)
            os.chmod(destination / "scripts" / "simple-git", 0o644)

        with (
            mock.patch.object(inst._builder, "build_from_repo", side_effect=build),
            self.assertRaises(inst.Failed),
        ):
            inst.activate(self.repo, self.home, None)
        self.assertEqual(
            os.path.realpath(self.launcher()), str(previous / "scripts" / "simple-git")
        )

    def test_keeps_the_last_good_launcher_when_the_readback_fails(self):
        previous = self.install_previous()
        with (
            mock.patch.object(inst, "readback", side_effect=inst.Failed("readback failed")),
            self.assertRaises(inst.Failed),
        ):
            inst.activate(self.repo, self.home, None)
        self.assertEqual(
            os.path.realpath(self.launcher()), str(previous / "scripts" / "simple-git")
        )

    def test_the_rollback_pointer_names_the_previous_target(self):
        previous = self.install_previous()
        result = inst.activate(self.repo, self.home, None)
        pointer = Path(result["rollback_pointer"])
        self.assertTrue(pointer.is_symlink())
        self.assertEqual(os.path.realpath(pointer), str(previous / "scripts" / "simple-git"))
        base = self.share() / "previous-simple-git-target"
        self.assertEqual(os.path.realpath(base), str(previous / "scripts" / "simple-git"))

    def test_a_second_run_is_a_no_op(self):
        inst.activate(self.repo, self.home, None)
        target = os.path.realpath(self.launcher())
        result = inst.activate(self.repo, self.home, None)
        self.assertEqual(result["status"], "already-current")
        self.assertEqual(os.path.realpath(self.launcher()), target)

    def test_a_receipt_that_was_edited_by_hand_is_repaired(self):
        inst.activate(self.repo, self.home, None)
        receipt = self.release() / "push-release-manifest.json"
        data = json.loads(receipt.read_text())
        data["state"] = "UNREVIEWED_NOT_INSTALLED"
        data["activation_performed"] = False
        receipt.write_text(json.dumps(data))
        result = inst.activate(self.repo, self.home, None)
        self.assertEqual(result["status"], "receipt-repaired")
        repaired = json.loads(receipt.read_text())
        self.assertEqual(repaired["state"], "ACTIVE")

    def test_a_release_whose_bytes_do_not_match_the_commit_is_refused(self):
        inst.activate(self.repo, self.home, None)
        victim = self.release() / "scripts" / "git-tools" / "catalog.json"
        victim.write_text('{"tools": ["drift"]}\n')
        with self.assertRaises(inst.Failed):
            inst.activate(self.repo, self.home, None)

    def test_a_regular_file_launcher_keeps_a_backup_for_the_rollback(self):
        launcher = self.launcher()
        launcher.write_text("old wrapper\n")
        os.chmod(launcher, 0o755)
        result = inst.activate(self.repo, self.home, None)
        self.assertTrue(launcher.is_symlink())
        pointer = Path(result["rollback_pointer"])
        backup = pointer.with_name(pointer.name + ".backup")
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.read_text(), "old wrapper\n")
        # The pointer names the copy, never the launcher path the switch replaces.
        self.assertEqual(os.path.realpath(pointer), str(backup))

    def test_a_failed_switch_restores_a_regular_file_launcher(self):
        launcher = self.launcher()
        launcher.write_text("old wrapper\n")
        os.chmod(launcher, 0o755)
        with (
            mock.patch.object(inst, "readback", side_effect=inst.Failed("readback failed")),
            self.assertRaises(inst.Failed),
        ):
            inst.activate(self.repo, self.home, None)
        self.assertFalse(launcher.is_symlink())
        self.assertEqual(launcher.read_text(), "old wrapper\n")

    def test_a_home_behind_a_symlink_still_reads_back(self):
        link = self.root / "home-link"
        link.symlink_to(self.home, target_is_directory=True)
        result = inst.activate(self.repo, link, None)
        self.assertEqual(result["status"], "activated")
        self.assertTrue(self.launcher().is_symlink())

    def test_the_share_directory_is_private(self):
        inst.activate(self.repo, self.home, None)
        self.assertEqual(stat.S_IMODE(self.share().stat().st_mode), 0o700)

    def test_a_symlinked_share_directory_is_refused(self):
        share = self.share()
        share.parent.mkdir(parents=True, exist_ok=True)
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        share.symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaises(inst.Failed):
            inst.activate(self.repo, self.home, None)

    def test_a_launcher_that_cannot_run_leaves_no_active_receipt(self):
        previous = self.install_previous()
        # A launcher that matches the commit exactly, but cannot run.
        path = self.repo / "scripts/simple-git"
        path.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(2)\n")
        os.chmod(path, 0o755)
        self.sha = self.commit("a launcher that cannot run")
        with self.assertRaises(inst.Failed):
            inst.activate(self.repo, self.home, None)
        self.assertEqual(
            os.path.realpath(self.launcher()), str(previous / "scripts" / "simple-git")
        )
        receipt = json.loads((self.release() / "push-release-manifest.json").read_text())
        self.assertNotEqual(receipt.get("state"), "ACTIVE")
        self.assertNotEqual(receipt.get("activation_performed"), True)

    def test_a_launcher_that_writes_without_end_does_not_exhaust_the_process(self):
        # The output must not be buffered in memory:  a launcher that writes without end would
        # otherwise exhaust the process before STEP_TIMEOUT fires.  The measurement runs in a
        # fresh process, so a peak this test process reached earlier cannot hide the growth.
        quiet = self.root / "quiet-launcher"
        quiet.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n")
        os.chmod(quiet, 0o755)
        chatty = self.root / "chatty-launcher"
        chatty.write_text(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "chunk = b'x' * 65536\n"
            "for _ in range(128):\n"
            "    sys.stdout.buffer.write(chunk)\n"
            "    sys.stderr.buffer.write(chunk)\n"
            "sys.exit(0)\n"
        )
        os.chmod(chatty, 0o755)
        self.assertEqual(inst.launcher_runs(chatty), {"exit": 0})
        grew = self._child_peak_rss(chatty) - self._child_peak_rss(quiet)
        self.assertLess(grew, 4 * 1024 * 1024)

    def test_the_child_output_is_not_captured_into_memory(self):
        # The output must go to a file, never into a pipe this process reads:  capture_output
        # would let a launcher that writes without end exhaust this process before the timeout.
        seen = {}

        def run(args, **kwargs):
            seen.update(kwargs)
            kwargs["stdout"].write(b"hello\n")
            kwargs["stdout"].flush()
            return subprocess.CompletedProcess(args, 0)

        path = self.repo / "scripts/simple-git"
        path.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n")
        os.chmod(path, 0o755)
        with mock.patch.object(inst.subprocess, "run", run):
            self.assertEqual(inst.launcher_runs(path), {"exit": 0})
        self.assertNotIn("capture_output", seen)
        self.assertTrue(hasattr(seen["stdout"], "write"))

    def test_the_failure_line_is_bounded_when_the_launcher_floods_the_output(self):
        path = self.repo / "scripts/simple-git"
        path.write_text(
            "#!/usr/bin/env python3\nimport sys\nsys.stdout.write('y' * 1000000)\nsys.exit(3)\n"
        )
        os.chmod(path, 0o755)
        with self.assertRaises(inst.Failed) as caught:
            inst.launcher_runs(path)
        message = str(caught.exception)
        self.assertIn("exited 3", message)
        self.assertLessEqual(len(message), 260)


class Interrupted(Base):
    """An activation that was interrupted after the switch, before the check.

    The state is the one a killed run leaves behind: the launcher points at the candidate and no
    receipt was written.  A process that died never runs the activator's own restore clause, so
    the launcher stays switched.  SystemExit is used for it because it is not an Exception.
    """

    def receipt(self) -> dict:
        """The manifest in the release: the builder's placeholder, or the activator's receipt."""
        path = self.release() / "push-release-manifest.json"
        if not path.exists():
            return {}
        return json.loads(path.read_text())

    def assert_not_active(self) -> None:
        state = self.receipt()
        self.assertNotEqual(state.get("state"), "ACTIVE")
        self.assertNotEqual(state.get("activation_performed"), True)

    def interrupt(self) -> None:
        with (
            mock.patch.object(inst, "launcher_runs", side_effect=SystemExit("the run was killed")),
            self.assertRaises(SystemExit),
        ):
            inst.activate(self.repo, self.home, None)
        # The activation was killed before the receipt, so the manifest is still the builder's.
        self.assert_not_active()
        self.assertEqual(
            os.path.realpath(self.launcher()), str(self.release() / "scripts" / "simple-git")
        )

    def test_an_interrupted_candidate_that_cannot_run_restores_the_prior_target(self):
        previous = self.install_previous()
        # A launcher that matches the commit exactly, but cannot run.
        path = self.repo / "scripts/simple-git"
        path.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(2)\n")
        os.chmod(path, 0o755)
        self.sha = self.commit("a launcher that cannot run")
        self.interrupt()
        with self.assertRaises(inst.Failed):
            inst.activate(self.repo, self.home, None)
        # The launcher is back on the target that was live before the interrupted switch.
        self.assertEqual(
            os.path.realpath(self.launcher()), str(previous / "scripts" / "simple-git")
        )
        # and nothing says the candidate is active.
        self.assert_not_active()

    def test_an_interrupted_candidate_with_no_prior_launcher_leaves_it_absent(self):
        # A pointer from an earlier era, naming a release that was never the live target here.
        old = self.share() / "releases" / ("afc-main-" + "1" * 40)
        (old / "scripts").mkdir(parents=True)
        (old / "scripts" / "simple-git").write_text("old\n")
        os.chmod(old / "scripts" / "simple-git", 0o755)
        inst.replace_symlink(
            self.share() / "previous-simple-git-target", old / "scripts" / "simple-git"
        )
        # A launcher that matches the commit exactly, but cannot run.
        path = self.repo / "scripts/simple-git"
        path.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(2)\n")
        os.chmod(path, 0o755)
        self.sha = self.commit("a launcher that cannot run")
        # The launcher never existed before this activation, so this activation recorded no
        # prior target of its own.
        self.interrupt()
        with self.assertRaises(inst.Failed):
            inst.activate(self.repo, self.home, None)
        # The launcher is absent again, as it was before the interrupted activation, and the
        # release the shared pointer names is not restored: it was never live here.
        self.assertFalse(self.launcher().is_symlink())
        self.assertFalse(self.launcher().exists())

    def test_an_activation_with_no_prior_target_clears_its_stale_pointer(self):
        # A launcher that matches the commit exactly, but cannot run.
        path = self.repo / "scripts/simple-git"
        path.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(2)\n")
        os.chmod(path, 0o755)
        self.sha = self.commit("a launcher that cannot run")
        # A pointer left by an earlier activation of this same commit, naming a release that
        # was never live here.
        old = self.share() / "releases" / ("afc-main-" + "1" * 40)
        (old / "scripts").mkdir(parents=True)
        (old / "scripts" / "simple-git").write_text("old\n")
        os.chmod(old / "scripts" / "simple-git", 0o755)
        pointer = self.share() / f"previous-simple-git-target.{inst.pointer_tag(self.sha)}"
        inst.replace_symlink(pointer, old / "scripts" / "simple-git")
        self.interrupt()
        # The stale pointer for this commit is cleared, so the recovery below cannot restore a
        # target that was never live.
        self.assertFalse(pointer.is_symlink())
        with self.assertRaises(inst.Failed):
            inst.activate(self.repo, self.home, None)
        self.assertFalse(self.launcher().is_symlink())
        self.assertFalse(self.launcher().exists())

    def test_the_recovery_puts_the_launcher_back_on_the_last_good_target(self):
        previous = self.install_previous()
        path = self.repo / "scripts/simple-git"
        path.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(2)\n")
        os.chmod(path, 0o755)
        self.sha = self.commit("a launcher that cannot run")
        self.interrupt()
        result = inst.recover(self.home)
        self.assertEqual(result["status"], "repaired")
        self.assertEqual(
            os.path.realpath(self.launcher()), str(previous / "scripts" / "simple-git")
        )

    def test_the_recovery_removes_the_launcher_when_no_target_was_live(self):
        path = self.repo / "scripts/simple-git"
        path.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(2)\n")
        os.chmod(path, 0o755)
        self.sha = self.commit("a launcher that cannot run")
        self.interrupt()
        result = inst.recover(self.home)
        self.assertEqual(result["status"], "repaired")
        self.assertIsNone(result["target"])
        self.assertFalse(self.launcher().exists())
        self.assertFalse(self.launcher().is_symlink())

    def test_the_recovery_leaves_a_candidate_that_runs_alone(self):
        marker = self.root / "the-launcher-ran"
        path = self.repo / "scripts/simple-git"
        path.write_text(
            "#!/usr/bin/env python3\n"
            "import pathlib, sys\n"
            "pathlib.Path(" + repr(str(marker)) + ").write_text('ran')\n"
            "sys.exit(0 if sys.argv[1:] == ['--help'] else 2)\n"
        )
        os.chmod(path, 0o755)
        self.sha = self.commit("a launcher that leaves a mark")
        self.interrupt()
        result = inst.recover(self.home)
        self.assertEqual(result["status"], "nothing-to-recover")
        # The candidate is untouched:  the next activation checks it and writes its receipt.
        self.assertEqual(
            os.path.realpath(self.launcher()), str(self.release() / "scripts" / "simple-git")
        )

    def test_an_interrupted_candidate_that_runs_is_checked_before_it_gets_a_receipt(self):
        marker = self.root / "the-launcher-ran"
        # The candidate runs, and it leaves a mark, so the test can see that it really ran.
        path = self.repo / "scripts/simple-git"
        path.write_text(
            "#!/usr/bin/env python3\n"
            "import pathlib, sys\n"
            "pathlib.Path(" + repr(str(marker)) + ").write_text('ran')\n"
            "sys.exit(0 if sys.argv[1:] == ['--help'] else 2)\n"
        )
        os.chmod(path, 0o755)
        self.sha = self.commit("a launcher that leaves a mark")
        self.interrupt()
        self.assertFalse(marker.exists())
        result = inst.activate(self.repo, self.home, None)
        self.assertEqual(result["status"], "receipt-repaired")
        # The check ran before the receipt was written.
        self.assertTrue(marker.exists())
        receipt = json.loads((self.release() / "push-release-manifest.json").read_text())
        self.assertEqual(receipt["state"], "ACTIVE")
        self.assertTrue(receipt["activation_performed"])


MANIFEST = """
[[unit]]
id = "simple-git-launcher"
watch = ["scripts/simple-git", "scripts/git-tools/git", "scripts/git-tools/catalog.json",
         "scripts/git-tools/export_catalog.py", "scripts/simple_tools/secretscan.py"]
prepare = ["{python}", "$REPO/scripts/install-simple-git-launcher.py", "--recover", "--home", "$HOME"]
installer = ["{python}", "$REPO/scripts/install-simple-git-launcher.py", "--repo", "$REPO", "--home", "$HOME"]
expect = ["$HOME/.local/bin/simple-git"]
backup = ["$HOME/.local/bin/simple-git", "$HOME/.local/share/simple-git/previous-simple-git-target"]
smoke = ["{python}", "$HOME/.local/bin/simple-git", "--help"]
stamp_file = "$HOME/.local/share/simple-git/.installed-commit"
"""


class ManagedUnit(Base):
    """The managed Mac updater: the engine installs, retries, and catches up."""

    def setUp(self):
        super().setUp()
        (self.repo / "deploy" / "mac").mkdir(parents=True)
        for name in ("install-simple-git-launcher.py", "build-push-client-release.py"):
            shutil.copy2(HERE / name, self.repo / "scripts" / name)
        (self.repo / "deploy" / "mac" / "installs.toml").write_text(
            MANIFEST.format(python=sys.executable)
        )
        self.sha = self.commit("with the unit")

    def run_deploy(self) -> int:
        return md.main(["run", "--repo", str(self.repo), "--home", str(self.home)])

    def launcher_target(self) -> str:
        return os.path.realpath(self.launcher())

    def test_the_managed_unit_installs_the_launcher(self):
        self.assertEqual(self.run_deploy(), 0)
        self.assertTrue(self.launcher().is_symlink())
        self.assertIn(self.sha, self.launcher_target())

    def test_the_managed_unit_catches_up_after_offline_time(self):
        self.assertEqual(self.run_deploy(), 0)
        first = self.launcher_target()
        # The Mac was offline while main moved: the client file changed and the stamp is behind.
        path = self.repo / "scripts" / "git-tools" / "catalog.json"
        path.write_text('{"tools": ["later"]}\n')
        self.sha = self.commit("client moved")
        self.assertEqual(self.run_deploy(), 0)
        self.assertNotEqual(self.launcher_target(), first)
        self.assertIn(self.sha, self.launcher_target())
        receipt = json.loads(
            (
                self.share()
                / "releases"
                / inst.release_name(self.sha)
                / "push-release-manifest.json"
            ).read_text()
        )
        self.assertEqual(receipt["source_commit"], self.sha)

    def test_the_managed_unit_does_not_install_when_the_client_did_not_move(self):
        self.assertEqual(self.run_deploy(), 0)
        first = self.launcher_target()
        (self.repo / "notes.md").write_text("unrelated\n")
        self.commit("unrelated change")
        self.assertEqual(self.run_deploy(), 0)
        self.assertEqual(self.launcher_target(), first)

    def test_the_managed_unit_gives_no_successful_stamp_for_an_interrupted_candidate(self):
        # A launcher that matches the commit exactly, but cannot run.
        path = self.repo / "scripts/simple-git"
        path.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(2)\n")
        os.chmod(path, 0o755)
        self.sha = self.commit("a launcher that cannot run")
        # The state an activation killed mid-run leaves behind: the launcher is switched and no
        # receipt was written.
        with (
            mock.patch.object(inst, "launcher_runs", side_effect=SystemExit("the run was killed")),
            self.assertRaises(SystemExit),
        ):
            inst.activate(self.repo, self.home, None)
        stamp = self.share() / ".installed-commit"
        self.assertFalse(stamp.exists())
        # The managed unit now runs the activator against that state.
        self.assertEqual(self.run_deploy(), 1)
        # Nothing says the candidate is active, and no successful stamp was written.
        manifest = json.loads((self.release() / "push-release-manifest.json").read_text())
        self.assertNotEqual(manifest.get("state"), "ACTIVE")
        self.assertNotEqual(manifest.get("activation_performed"), True)
        self.assertFalse(stamp.exists())
        # The launcher is gone, the way it was before the interrupted activation:  this was a
        # first install, so no target was live before it.
        self.assertFalse(self.launcher().exists())
        self.assertFalse(self.launcher().is_symlink())

    def test_the_managed_unit_leaves_the_last_good_launcher_after_an_interrupted_candidate(self):
        # A good release is live first, so there is a target to fall back to.
        good = self.install_previous()
        # Then a candidate that matches the commit exactly, but cannot run.
        path = self.repo / "scripts/simple-git"
        path.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(2)\n")
        os.chmod(path, 0o755)
        self.sha = self.commit("a launcher that cannot run")
        # The state an activation killed mid-run leaves behind:  the launcher is switched and no
        # receipt was written.
        with (
            mock.patch.object(inst, "launcher_runs", side_effect=SystemExit("the run was killed")),
            self.assertRaises(SystemExit),
        ):
            inst.activate(self.repo, self.home, None)
        self.assertEqual(
            os.path.realpath(self.launcher()), str(self.release() / "scripts" / "simple-git")
        )
        # The managed unit now runs the activator against that state.
        self.assertEqual(self.run_deploy(), 1)
        # The launcher is back on the target that was live before the interrupted switch, not on
        # the candidate the rollback snapshot held.
        self.assertEqual(os.path.realpath(self.launcher()), str(good / "scripts" / "simple-git"))

    def test_the_managed_unit_keeps_the_last_good_when_the_smoke_fails(self):
        # The smoke reads the launcher; a launcher that cannot run is a failed install.
        (self.repo / "deploy" / "mac" / "installs.toml").write_text(
            MANIFEST.format(python=sys.executable).replace('"--help"]', '"--help", "--not-a-flag"]')
        )
        self.commit("smoke fails")
        self.assertEqual(self.run_deploy(), 1)
        self.assertFalse(self.launcher().exists())


if __name__ == "__main__":
    unittest.main()
