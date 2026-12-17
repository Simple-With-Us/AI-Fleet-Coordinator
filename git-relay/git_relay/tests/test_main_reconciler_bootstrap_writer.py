import copy
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

from host_generation_guard import BASELINE, CANDIDATE
from main_reconciler_bootstrap import DROP_IN_PATH, SERVICE_PATH, TIMER_PATH
from main_reconciler_bootstrap_writer import BootstrapWriter, manifest_row, receipt_json
from main_release_plan import Refused, inventory_digest

BASE = "1" * 40
MAIN = "2" * 40
SERVER = "git-relay/git_relay/server.py"
HELPER = "scripts/fleet_infisical.py"
EXPECTED = {SERVER: "100644", HELPER: "100644"}


def _write(path, content, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(mode)


def _manifest(root, commit):
    files = {}
    for relative, mode in EXPECTED.items():
        path = root / relative
        data = path.read_bytes()
        files[relative] = {
            "blob": hashlib.sha1(data).hexdigest(),
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
            "mode": mode,
        }
    return {"schemaVersion": 1, "sourceCommit": commit, "files": files}


class FakeCommands:
    def __init__(self, fail_verify=False):
        self.fail_verify = fail_verify
        self.calls = []

    def __call__(self, args):
        self.calls.append(tuple(args))
        if args[0] == "systemctl" and args[1] == "show":
            return (
                "LoadState=loaded\nActiveState=active\nSubState=running\n"
                "MainPID=123\nControlGroup=0::/system.slice/git-relay.service\n"
            )
        if args[0] == "systemd-analyze" and self.fail_verify:
            raise subprocess.CalledProcessError(1, args)
        return ""


class BootstrapWriterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"
        self.root.mkdir()
        self.sources = Path(self.tmp.name) / "sources"
        self._generation(BASELINE, "baseline")
        self._generation(CANDIDATE, "candidate")
        self.baseline = _manifest(self.sources / BASELINE, BASE)
        self.candidate = _manifest(self.sources / CANDIDATE, MAIN)
        self.observed = copy.deepcopy(self.baseline["files"])
        self.review = {
            "sourceCommit": MAIN,
            "candidateInventorySha256": inventory_digest(self.candidate["files"]),
        }
        self.files = {
            DROP_IN_PATH: manifest_row(b"[Service]\nExecStart=/guard\n"),
            SERVICE_PATH: manifest_row(b"[Service]\nType=oneshot\n"),
            TIMER_PATH: manifest_row(b"[Timer]\nOnUnitActiveSec=5min\n"),
        }

    def _generation(self, label, marker):
        generation = self.sources / label
        _write(generation / SERVER, f"# {marker} server\n")
        _write(generation / HELPER, f"def marker():\n    return {marker!r}\n")

    def guard_initialization(self):
        return {
            "baseline": self.baseline,
            "candidate": self.candidate,
            "fetched_main": MAIN,
            "baseline_is_ancestor": True,
            "baseline_expected_paths": EXPECTED,
            "candidate_expected_paths": EXPECTED,
            "reviewed_release": self.review,
            "observed": self.observed,
        }

    def writer(self, fake):
        return BootstrapWriter(self.root, command=fake)

    def run_writer(self, fake):
        return self.writer(fake).run(
            files=self.files,
            generation_sources={
                BASELINE: self.sources / BASELINE,
                CANDIDATE: self.sources / CANDIDATE,
            },
            guard_initialization=self.guard_initialization(),
        )

    def test_exact_writer_stages_validates_writes_and_reloads(self):
        fake = FakeCommands()
        receipt = self.run_writer(fake)
        self.assertEqual(receipt["unit"], "git-relay.service")
        self.assertEqual(receipt["files"], (DROP_IN_PATH, SERVICE_PATH, TIMER_PATH))
        self.assertEqual(
            (self.root / DROP_IN_PATH.lstrip("/")).read_bytes(), b"[Service]\nExecStart=/guard\n"
        )
        self.assertEqual(
            (self.root / SERVICE_PATH.lstrip("/")).read_bytes(), b"[Service]\nType=oneshot\n"
        )
        self.assertEqual(
            (self.root / TIMER_PATH.lstrip("/")).read_bytes(), b"[Timer]\nOnUnitActiveSec=5min\n"
        )
        self.assertEqual(
            json.loads((self.root / "var/lib/git-relay/generation/state/selector").read_text()),
            BASELINE,
        )
        self.assertEqual(
            json.loads((self.root / "var/lib/git-relay/generation/state/journal").read_text()),
            "initial",
        )
        self.assertEqual(
            [call[0] for call in fake.calls],
            ["systemctl", "systemd-analyze", "systemctl"],
        )
        self.assertFalse(
            list((self.root / "var/lib/git-relay/generation/generations").glob("*.previous"))
        )
        self.assertIn('"unit":"git-relay.service"', receipt_json(receipt))

    def test_new_writer_directories_are_owner_only(self):
        self.run_writer(FakeCommands())
        for relative in (
            "etc",
            "etc/systemd",
            "etc/systemd/system",
            "var/lib/git-relay/generation",
            "var/lib/git-relay/generation/generations",
        ):
            with self.subTest(path=relative):
                self.assertEqual(stat.S_IMODE((self.root / relative).stat().st_mode), 0o700)

    def test_systemd_dynamic_user_state_link_resolves_only_exact_private_target(self):
        state_link = self.root / "var/lib/git-relay"
        target = self.root / "var/lib/private/git-relay"
        target.mkdir(parents=True)
        state_link.symlink_to("private/git-relay", target_is_directory=True)
        receipt = self.run_writer(FakeCommands())
        self.assertEqual(receipt["unit"], "git-relay.service")
        self.assertTrue((target / "generation/state/selector").is_file())
        self.assertTrue(state_link.is_symlink())

    def test_systemd_dynamic_user_state_link_refuses_other_targets(self):
        state_link = self.root / "var/lib/git-relay"
        state_link.parent.mkdir(parents=True)
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        state_link.symlink_to("../../elsewhere", target_is_directory=True)
        fake = FakeCommands()
        with self.assertRaisesRegex(Refused, "systemd-state-link-refused"):
            self.writer(fake)
        self.assertEqual(fake.calls, [])

    def test_failed_validation_restores_files_generations_and_guard_state(self):
        old_dropin = self.root / DROP_IN_PATH.lstrip("/")
        _write(old_dropin, "old drop-in\n", 0o640)
        old_baseline = self.root / "var/lib/git-relay/generation/generations/baseline"
        _write(old_baseline / SERVER, "# old live baseline\n")
        fake = FakeCommands(fail_verify=True)
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_writer(fake)
        self.assertEqual(old_dropin.read_text(), "old drop-in\n")
        self.assertEqual(stat.S_IMODE(old_dropin.stat().st_mode), 0o640)
        self.assertFalse((self.root / TIMER_PATH.lstrip("/")).exists())
        self.assertEqual((old_baseline / SERVER).read_text(), "# old live baseline\n")
        self.assertFalse(
            (self.root / "var/lib/git-relay/generation/generations/candidate").exists()
        )
        self.assertFalse((self.root / "var/lib/git-relay/generation/state").exists())

    def test_manifest_shape_or_hash_refuses_before_commands_or_writes(self):
        fake = FakeCommands()
        self.files["/tmp/general-root"] = manifest_row(b"nope")
        with self.assertRaisesRegex(Exception, "bootstrap-manifest-not-exact"):
            self.run_writer(fake)
        self.assertEqual(fake.calls, [])
        self.assertFalse((self.root / "etc").exists())
        self.files.pop("/tmp/general-root")
        self.files[TIMER_PATH]["sha256"] = "0" * 64
        with self.assertRaisesRegex(Exception, "bootstrap-file-manifest-refused"):
            self.run_writer(fake)
        self.assertEqual(len(fake.calls), 0)

    def test_generation_manifest_shape_refuses_before_writer_changes(self):
        fake = FakeCommands()
        self.candidate["files"][SERVER].pop("sha256")
        with self.assertRaisesRegex(Refused, "invalid-release-file"):
            self.run_writer(fake)
        self.assertEqual([call[0] for call in fake.calls], ["systemctl"])
        self.assertFalse((self.root / "etc").exists())
        self.assertFalse((self.root / "var/lib/git-relay/generation/state").exists())
        self.assertFalse((self.root / "var/lib/git-relay/generation/generations").exists())

    def test_existing_guard_state_must_be_safe_before_backup(self):
        state = self.root / "var/lib/git-relay/generation/state"
        state.mkdir(parents=True, mode=0o777)
        os.chmod(state, 0o777)
        backup = state.parent / "state.previous"
        backup.mkdir()
        (backup / "selector").write_text('"baseline"\n', encoding="utf-8")
        fake = FakeCommands()
        with self.assertRaisesRegex(Refused, "insecure-metadata-directory"):
            self.run_writer(fake)
        self.assertEqual([call[0] for call in fake.calls], ["systemctl"])
        self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o777)
        self.assertEqual((backup / "selector").read_text(encoding="utf-8"), '"baseline"\n')
        self.assertFalse((self.root / "etc").exists())

    def test_linked_parent_is_refused(self):
        etc = self.root / "etc"
        etc.mkdir()
        target = self.root / "elsewhere"
        target.mkdir()
        (etc / "systemd").symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(Exception, "bootstrap-parent-refused"):
            self.run_writer(FakeCommands())


if __name__ == "__main__":
    unittest.main()
