"""Tests for scripts/mac-deploy.py: stamp, drift, backup, restore, retry rules.

Run:  python3 -m unittest scripts/test_mac_deploy.py   (from the repo root, Python 3.11+)
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "mac-deploy.py"
_loader = importlib.machinery.SourceFileLoader("mac_deploy_under_test", str(SCRIPT))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
md = importlib.util.module_from_spec(_spec)
_loader.exec_module(md)

MANIFEST = """
[[unit]]
id = "files"
watch = ["tool.txt"]
files = [{ src = "tool.txt", dst = "$HOME/bin/tool.txt", mode = "0o644" }]
smoke = ["/bin/sh", "-c", "grep -q ok $HOME/bin/tool.txt"]
stamp_file = "$HOME/bin/.stamp"

[[unit]]
id = "inst"
watch = ["inst/"]
installer = ["/bin/sh", "-c", "cp $REPO/inst/payload $HOME/root/payload"]
backup = ["$HOME/root"]
smoke = ["/bin/sh", "-c", "grep -q good $HOME/root/payload"]
stamp_file = "$HOME/root/.installed-commit"
"""


def sh(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / "home"
        self.repo = Path(self._tmp.name) / "repo"
        (self.repo / "deploy/mac").mkdir(parents=True)
        (self.repo / "inst").mkdir()
        (self.home / "root").mkdir(parents=True)
        (self.home / "root/payload").write_text("old\n")
        (self.repo / "deploy/mac/installs.toml").write_text(MANIFEST)
        (self.repo / "tool.txt").write_text("ok v1\n")
        (self.repo / "inst/payload").write_text("good v1\n")
        sh(self.repo, "init", "-q")
        sh(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
        self.commit("one")

    def commit(self, msg: str) -> str:
        sh(self.repo, "add", "-A")
        sh(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg)
        return sh(self.repo, "rev-parse", "HEAD")

    def run_deploy(self, *extra: str) -> int:
        return md.main(["run", "--repo", str(self.repo), "--home", str(self.home), *extra])

    def state(self) -> dict:
        return json.loads((self.home / ".fleet-deploy/state.json").read_text())["units"]


class Deploy(Base):
    def test_first_run_installs_and_stamps_every_unit(self):
        head = sh(self.repo, "rev-parse", "HEAD")
        self.assertEqual(self.run_deploy(), 0)
        self.assertEqual((self.home / "bin/tool.txt").read_text(), "ok v1\n")
        self.assertEqual((self.home / "root/payload").read_text(), "good v1\n")
        stamp = json.loads((self.home / "root/.installed-commit").read_text())
        self.assertEqual(stamp["commit"], head)
        for entry in self.state().values():
            self.assertTrue(entry["ok"])
            self.assertEqual(entry["commit"], head)

    def test_second_run_with_no_change_installs_nothing(self):
        self.run_deploy()
        (self.home / "root/payload").write_text("good v1 local mark\n")
        self.assertEqual(self.run_deploy(), 0)
        self.assertEqual((self.home / "root/payload").read_text(), "good v1 local mark\n")

    def test_unwatched_commit_advances_stamp_without_install(self):
        self.run_deploy()
        (self.repo / "unrelated.txt").write_text("x\n")
        head = self.commit("unrelated")
        (self.home / "root/payload").write_text("good keep\n")
        self.run_deploy()
        self.assertEqual((self.home / "root/payload").read_text(), "good keep\n")
        self.assertEqual(self.state()["inst"]["commit"], head)

    def test_watched_change_reinstalls(self):
        self.run_deploy()
        (self.repo / "inst/payload").write_text("good v2\n")
        head = self.commit("v2")
        self.run_deploy()
        self.assertEqual((self.home / "root/payload").read_text(), "good v2\n")
        self.assertEqual(self.state()["inst"]["commit"], head)

    def test_a_failing_probe_reinstalls_a_stamped_commit(self):
        self.run_deploy()
        (self.home / "root/payload").write_text("good v1 local mark\n")
        manifest = (self.repo / "deploy/mac/installs.toml").read_text()
        (self.repo / "deploy/mac/installs.toml").write_text(
            manifest.replace(
                'smoke = ["/bin/sh", "-c", "grep -q good $HOME/root/payload"]',
                'probe = ["/bin/sh", "-c", "exit 1"]\n'
                'smoke = ["/bin/sh", "-c", "grep -q good $HOME/root/payload"]',
            )
        )
        self.assertEqual(self.run_deploy(), 0)
        self.assertEqual((self.home / "root/payload").read_text(), "good v1\n")

    def test_a_passing_probe_leaves_a_stamped_commit_alone(self):
        self.run_deploy()
        (self.home / "root/payload").write_text("good v1 local mark\n")
        manifest = (self.repo / "deploy/mac/installs.toml").read_text()
        (self.repo / "deploy/mac/installs.toml").write_text(
            manifest.replace(
                'smoke = ["/bin/sh", "-c", "grep -q good $HOME/root/payload"]',
                'probe = ["/bin/sh", "-c", "exit 0"]\n'
                'smoke = ["/bin/sh", "-c", "grep -q good $HOME/root/payload"]',
            )
        )
        self.assertEqual(self.run_deploy(), 0)
        self.assertEqual((self.home / "root/payload").read_text(), "good v1 local mark\n")

    def test_file_drift_is_repaired_on_every_run(self):
        self.run_deploy()
        (self.home / "bin/tool.txt").write_text("edited by hand\n")
        self.run_deploy()
        self.assertEqual((self.home / "bin/tool.txt").read_text(), "ok v1\n")

    def test_failed_smoke_restores_backup_and_is_not_retried(self):
        self.run_deploy()
        (self.repo / "inst/payload").write_text("broken\n")
        bad = self.commit("bad")
        self.assertEqual(self.run_deploy(), 1)
        self.assertEqual((self.home / "root/payload").read_text(), "good v1\n")
        entry = self.state()["inst"]
        self.assertEqual(entry["bad"], bad)
        self.assertFalse(entry["ok"])
        (self.home / "root/payload").write_text("good v1 mark\n")
        self.assertEqual(self.run_deploy(), 0)  # same bad commit: left alone
        self.assertEqual((self.home / "root/payload").read_text(), "good v1 mark\n")

    def test_missing_installer_binary_is_terminal_not_retried(self):
        self.run_deploy()
        m = self.repo / "deploy/mac/installs.toml"
        m.write_text(
            m.read_text().replace('installer = ["/bin/sh"', 'installer = ["/nonexistent/sh"', 1)
        )
        (self.repo / "inst/payload").write_text("good v2\n")
        bad = self.commit("missing binary")
        self.assertEqual(self.run_deploy(), 1)
        entry = self.state()["inst"]
        self.assertEqual(entry["bad"], bad)
        self.assertNotIn("retry_after", entry)

    def test_snapshot_paths_are_copied_but_never_restored(self):
        self.run_deploy()
        cfg = self.home / "shared.json"
        cfg.write_text("before\n")
        m = self.repo / "deploy/mac/installs.toml"
        m.write_text(
            m.read_text().replace("backup = [", 'snapshot = ["$HOME/shared.json"]\nbackup = [', 1)
        )
        (self.repo / "inst/payload").write_text("broken\n")
        self.commit("bad with snapshot")
        cfg.write_text("edited by another tool\n")
        self.assertEqual(self.run_deploy(), 1)
        self.assertEqual(cfg.read_text(), "edited by another tool\n")

    def test_main_moving_retries_after_a_bad_commit(self):
        self.run_deploy()
        (self.repo / "inst/payload").write_text("broken\n")
        self.commit("bad")
        self.run_deploy()
        (self.repo / "inst/payload").write_text("good v3\n")
        fixed = self.commit("fixed")
        self.assertEqual(self.run_deploy(), 0)
        self.assertEqual((self.home / "root/payload").read_text(), "good v3\n")
        entry = self.state()["inst"]
        self.assertTrue(entry["ok"])
        self.assertEqual(entry["commit"], fixed)
        self.assertNotIn("bad", entry)

    def test_failed_install_of_missing_target_removes_partial_files(self):
        (self.home / "bin").mkdir()
        (self.repo / "tool.txt").write_text("nope\n")
        self.commit("bad file")
        self.assertEqual(self.run_deploy("--only", "files"), 1)
        self.assertFalse((self.home / "bin/tool.txt").exists())

    def test_oserror_during_install_restores_and_continues_to_next_unit(self):
        self.run_deploy()
        (self.repo / "tool.txt").write_text("ok v2\n")
        (self.repo / "inst/payload").write_text("good v2\n")
        head = self.commit("both")
        real = md.shutil.copyfile

        def boom(src, dst, *a, **k):
            if str(dst).endswith("tool.txt.fleet-deploy.tmp"):
                raise OSError(28, "No space left on device")
            return real(src, dst, *a, **k)

        md.shutil.copyfile = boom
        try:
            self.assertEqual(self.run_deploy(), 1)
        finally:
            md.shutil.copyfile = real
        self.assertEqual((self.home / "bin/tool.txt").read_text(), "ok v1\n")
        self.assertNotIn("bad", self.state()["files"])  # transient: not a bad commit
        self.assertGreater(self.state()["files"]["retry_after"], 0)
        self.assertEqual(self.run_deploy(), 0)  # paused: nothing retried yet
        self.assertEqual((self.home / "bin/tool.txt").read_text(), "ok v1\n")
        st = self.state()
        st["files"]["retry_after"] = 1
        (self.home / ".fleet-deploy/state.json").write_text(json.dumps({"units": st}))
        self.assertEqual(self.run_deploy(), 0)  # pause over: retried at the same commit
        self.assertEqual((self.home / "bin/tool.txt").read_text(), "ok v2\n")
        self.assertEqual((self.home / "root/payload").read_text(), "good v2\n")
        self.assertTrue(self.state()["inst"]["ok"])

    def test_installer_unit_missing_expected_output_is_drift(self):
        self.run_deploy()
        (self.home / "root/payload").unlink()
        text = (self.repo / "deploy/mac/installs.toml").read_text()
        (self.repo / "deploy/mac/installs.toml").write_text(
            text.replace(
                'backup = ["$HOME/root"]',
                'backup = ["$HOME/root"]\nexpect = ["$HOME/root/payload"]',
            )
        )
        self.commit("expect")
        self.run_deploy()
        self.assertEqual((self.home / "root/payload").read_text(), "good v1\n")

    def test_state_dir_is_private_and_refuses_a_symlink(self):
        self.run_deploy()
        mode = (self.home / ".fleet-deploy").stat().st_mode & 0o777
        self.assertEqual(mode, 0o700)
        import shutil as _sh

        _sh.rmtree(self.home / ".fleet-deploy")
        elsewhere = Path(self._tmp.name) / "elsewhere"
        elsewhere.mkdir()
        (self.home / ".fleet-deploy").symlink_to(elsewhere)
        self.assertEqual(self.run_deploy(), 2)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_stamp_is_written_atomically_with_no_temp_left(self):
        self.run_deploy()
        self.assertEqual(list((self.home / "root").glob("*.tmp")), [])
        self.assertEqual(list((self.home / ".fleet-deploy").glob("*.tmp")), [])

    def test_unit_env_reaches_the_installer(self):
        text = (self.repo / "deploy/mac/installs.toml").read_text()
        text = text.replace(
            'installer = ["/bin/sh", "-c", "cp $REPO/inst/payload $HOME/root/payload"]',
            'installer = ["/bin/sh", "-c", "cp $REPO/inst/payload $HOME/root/payload; echo $MARK > $HOME/root/mark"]\nenv = { MARK = "seen" }',
        )
        (self.repo / "deploy/mac/installs.toml").write_text(text)
        self.commit("env")
        self.run_deploy()
        self.assertEqual((self.home / "root/mark").read_text().strip(), "seen")

    def test_run_budget_defers_later_units(self):
        real = md.RUN_BUDGET_S
        md.RUN_BUDGET_S = -1
        try:
            self.assertEqual(self.run_deploy(), 0)
        finally:
            md.RUN_BUDGET_S = real
        self.assertFalse((self.home / "bin/tool.txt").exists())
        self.assertEqual(self.run_deploy(), 0)
        self.assertTrue((self.home / "bin/tool.txt").exists())

    def test_dry_run_writes_nothing(self):
        self.assertEqual(self.run_deploy("--dry-run"), 0)
        self.assertFalse((self.home / "bin/tool.txt").exists())
        self.assertEqual((self.home / "root/payload").read_text(), "old\n")

    def test_backups_keep_newest_five(self):
        for i in range(7):
            (self.repo / "inst/payload").write_text(f"good {i}\n")
            self.commit(f"v{i}")
            self.run_deploy()
        kept = list((self.home / ".fleet-deploy/backups/inst").iterdir())
        self.assertLessEqual(len(kept), 5)

    def test_status_reports_stamps(self):
        self.run_deploy()
        self.assertEqual(md.main(["status", "--home", str(self.home), "--json"]), 0)

    def test_a_prepare_command_runs_before_the_backup_is_taken(self):
        # The prepare repairs the state, so the snapshot holds the repaired state and the
        # rollback restores that state rather than the one the install found.
        (self.repo / "deploy/mac/installs.toml").write_text(
            MANIFEST
            + """
[[unit]]
id = "prep"
watch = ["prep/"]
prepare = ["/bin/sh", "-c", "printf prepared > $HOME/root/prepared"]
installer = ["/bin/sh", "-c", "exit 1"]
backup = ["$HOME/root"]
smoke = ["/bin/sh", "-c", "true"]
"""
        )
        self.commit("a unit with a prepare command")
        self.assertEqual(self.run_deploy(), 1)
        # The prepare ran before the backup, so the rollback restored the prepared state.
        self.assertEqual((self.home / "root" / "prepared").read_text(), "prepared")

    def test_a_unit_without_a_prepare_command_keeps_the_ordinary_rollback(self):
        # The first install puts the tool in place.
        self.assertEqual(self.run_deploy(), 0)
        self.assertEqual((self.home / "bin/tool.txt").read_text(), "ok v1\n")
        # "nope" holds no "ok", so the file unit's smoke fails and the install is rolled back.
        (self.repo / "tool.txt").write_text("nope\n")
        self.commit("a tool that fails its smoke")
        self.assertEqual(self.run_deploy(), 1)
        # The file unit has no prepare command, so its backup holds the previous bytes and the
        # rollback restores them.
        self.assertEqual((self.home / "bin/tool.txt").read_text(), "ok v1\n")

    def test_a_failed_prepare_leaves_the_unit_untouched(self):
        (self.repo / "deploy/mac/installs.toml").write_text(
            MANIFEST
            + """
[[unit]]
id = "prep"
watch = ["prep/"]
prepare = ["/bin/sh", "-c", "exit 3"]
installer = ["/bin/sh", "-c", "printf installed > $HOME/root/installed-by-prep"]
backup = ["$HOME/root"]
smoke = ["/bin/sh", "-c", "true"]
"""
        )
        self.commit("a unit whose prepare fails")
        self.assertEqual(self.run_deploy(), 1)
        # The prepare failed, so the install never ran and nothing it writes is there.
        self.assertFalse((self.home / "root" / "installed-by-prep").exists())
        # The unit is remembered as failed, so the next tick does not retry it until main moves.
        self.assertFalse(self.state()["prep"]["ok"])

    def test_manifest_requires_smoke_and_watch(self):
        (self.repo / "deploy/mac/installs.toml").write_text(
            '[[unit]]\nid = "x"\nwatch = ["a"]\nfiles = []\n'
        )
        self.assertEqual(self.run_deploy(), 2)


class RealManifest(unittest.TestCase):
    def test_repo_manifest_is_valid_and_sources_exist(self):
        repo = Path(__file__).resolve().parents[1]
        units = md.load_manifest(repo)
        self.assertTrue(units)
        for unit in units:
            for src, _dst, _mode in md.file_pairs(unit, Path("/h"), repo):
                self.assertTrue(src.is_file(), src)
            for w in unit["watch"]:
                self.assertTrue((repo / w).exists(), w)


if __name__ == "__main__":
    unittest.main()
