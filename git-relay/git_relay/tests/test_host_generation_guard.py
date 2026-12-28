import copy
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

import host_generation_guard as guard_module
from host_generation_guard import (
    BASELINE,
    CANDIDATE,
    HostGenerationGuard,
    custody_requirements,
    render_drop_in,
)
from main_release_plan import Refused, inventory_digest

BASE = "1" * 40
MAIN = "2" * 40
SERVER = "git-relay/git_relay/server.py"
HELPER = "scripts/fleet_infisical.py"
EXPECTED = {SERVER: "100644", HELPER: "100644"}
TICKET = "a" * 32


def _write(path, content, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(mode)


class HostGenerationGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.guard = HostGenerationGuard(self.root)
        self._generation(BASELINE, "baseline")
        self._generation(CANDIDATE, "candidate")
        self.baseline = self._manifest(BASELINE, BASE)
        self.candidate = self._manifest(CANDIDATE, MAIN)
        self.observed = copy.deepcopy(self.baseline["files"])

    def _generation(self, label, marker):
        generation = self.root / "generations" / label
        _write(generation / SERVER, f"# {marker} server\n")
        _write(generation / HELPER, f"def marker():\n    return {marker!r}\n")

    def _manifest(self, label, commit):
        generation = self.root / "generations" / label
        files = {}
        for relative, mode in EXPECTED.items():
            path = generation / relative
            data = path.read_bytes()
            files[relative] = {
                "blob": hashlib.sha1(data).hexdigest(),
                "sha256": hashlib.sha256(data).hexdigest(),
                "size": len(data),
                "mode": mode,
            }
        return {"schemaVersion": 1, "sourceCommit": commit, "files": files}

    def initialize(self):
        reviewed = {
            "sourceCommit": MAIN,
            "candidateInventorySha256": inventory_digest(self.candidate["files"]),
        }
        self.guard.initialize(
            self.baseline,
            self.candidate,
            fetched_main=MAIN,
            baseline_is_ancestor=True,
            baseline_expected_paths=EXPECTED,
            candidate_expected_paths=EXPECTED,
            reviewed_release=reviewed,
            observed=self.observed,
        )

    def read(self, name):
        return json.loads((self.root / "state" / name).read_text(encoding="utf-8"))

    def test_prepare_issues_one_ticket_and_commit_starts_candidate(self):
        self.initialize()
        self.assertEqual(stat.S_IMODE((self.root / "state").stat().st_mode), 0o700)
        self.assertEqual(self.guard.prepare(ticket_id=TICKET), TICKET)
        self.assertEqual(self.read("selector"), CANDIDATE)
        self.assertEqual(self.read("journal"), "pending")
        self.assertEqual(self.read("start-ticket"), {"ticket": TICKET, "generation": CANDIDATE})
        self.assertEqual(self.guard.commit_start(TICKET, started=True), CANDIDATE)
        self.assertEqual(self.read("journal"), "committed")
        self.assertFalse((self.root / "state" / "start-ticket").exists())
        self.assertEqual(self.guard.recover(), CANDIDATE)

    def test_uncommitted_start_recovers_to_baseline_and_replays(self):
        self.initialize()
        ledger = self.root / "state" / "git-relay-outcomes.json"
        ledger.write_text("existing service state\n", encoding="utf-8")
        self.guard.prepare(ticket_id=TICKET)
        self.assertEqual(self.guard.recover(), BASELINE)
        self.assertEqual(self.read("selector"), BASELINE)
        self.assertEqual(self.read("journal"), "rolled_back")
        self.assertFalse((self.root / "state" / "start-ticket").exists())
        self.assertEqual(self.guard.recover(), BASELINE)
        self.assertEqual(ledger.read_text(encoding="utf-8"), "existing service state\n")

    def test_bad_or_replayed_start_does_not_commit(self):
        self.initialize()
        self.guard.prepare(ticket_id=TICKET)
        with self.assertRaisesRegex(Refused, "candidate-start-not-proven"):
            self.guard.commit_start(TICKET, started=False)
        with self.assertRaisesRegex(Refused, "candidate-start-not-proven"):
            self.guard.commit_start("b" * 32, started=True)
        self.assertEqual(self.guard.recover(), BASELINE)
        with self.assertRaisesRegex(Refused, "missing-or-linked-metadata"):
            self.guard.commit_start(TICKET, started=True)

    def test_tampered_selector_or_journal_refuses(self):
        self.initialize()
        self.guard.prepare(ticket_id=TICKET)
        self.guard.commit_start(TICKET, started=True)
        self.guard._write_json(self.root / "state" / "selector", BASELINE)
        with self.assertRaisesRegex(Refused, "committed-selector-not-candidate"):
            self.guard.recover()
        (self.root / "state" / "journal").write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(Refused, "unreadable-metadata"):
            self.guard.recover()

    def test_generation_inventory_mode_extra_and_symlink_refuse(self):
        self.initialize()
        candidate = self.root / "generations" / CANDIDATE
        cases = []

        def drift_content(path):
            path.write_text("# drift\n", encoding="utf-8")

        def drift_mode(path):
            path.chmod(0o755)

        def add_extra(path):
            _write(path.parent / "extra.py", "# extra\n")

        def link_file(path):
            path.unlink()
            path.symlink_to(self.root / "generations" / BASELINE / SERVER)

        for name, mutate in (
            ("content", drift_content),
            ("mode", drift_mode),
            ("extra", add_extra),
            ("link", link_file),
        ):
            with self.subTest(name=name):
                target = candidate / SERVER
                original = target.read_bytes()
                original_mode = target.stat().st_mode
                extra = candidate / "extra.py"
                mutate(target)
                with self.assertRaisesRegex(Refused, "generation-"):
                    self.guard.verify_generation(CANDIDATE)
                if target.is_symlink():
                    target.unlink()
                    target.write_bytes(original)
                else:
                    target.write_bytes(original)
                target.chmod(original_mode & 0o777)
                extra.unlink(missing_ok=True)

    def test_manifest_rows_are_strictly_validated_before_verify(self):
        self.initialize()
        manifest_path = self.guard.manifest_path(CANDIDATE)
        stored = json.loads(manifest_path.read_text(encoding="utf-8"))
        stored["files"][SERVER].pop("sha256")
        manifest_path.write_text(json.dumps(stored), encoding="utf-8")
        with self.assertRaisesRegex(Refused, "invalid-release-file"):
            self.guard.verify_generation(CANDIDATE)

        cases = (
            ("extra-key", lambda row: row.update(extra="value")),
            ("mode-type", lambda row: row.update(mode=0o644)),
            ("size-type", lambda row: row.update(size=True)),
            ("sha-format", lambda row: row.update(sha256="0" * 63)),
        )
        for name, mutate in cases:
            with self.subTest(name=name):
                candidate = copy.deepcopy(self.candidate)
                mutate(candidate["files"][SERVER])
                with self.assertRaisesRegex(Refused, "invalid-release-file"):
                    self.guard.initialize(
                        self.baseline,
                        candidate,
                        fetched_main=MAIN,
                        baseline_is_ancestor=True,
                        baseline_expected_paths=EXPECTED,
                        candidate_expected_paths=EXPECTED,
                        reviewed_release={"sourceCommit": MAIN},
                        observed=self.observed,
                    )

    def test_existing_state_directory_requires_safe_mode_and_owner(self):
        state = self.root / "state"
        state.mkdir(mode=0o777)
        os.chmod(state, 0o777)
        with self.assertRaisesRegex(Refused, "insecure-metadata-directory"):
            self.initialize()
        self.assertFalse((state / "baseline-manifest.json").exists())

        os.chmod(state, 0o700)
        self.initialize()
        self.assertEqual(self.read("selector"), BASELINE)
        with mock.patch.object(guard_module.os, "geteuid", return_value=state.stat().st_uid + 1):
            with self.assertRaisesRegex(Refused, "insecure-metadata-owner"):
                self.guard.validate_state_dir()

    def test_prepare_refuses_stale_ticket_and_requires_baseline(self):
        self.initialize()
        ticket = self.root / "state" / "start-ticket"
        ticket.write_text(json.dumps({"ticket": TICKET, "generation": CANDIDATE}), encoding="utf-8")
        with self.assertRaisesRegex(Refused, "stale-start-ticket"):
            self.guard.prepare(ticket_id=TICKET)
        ticket.unlink()
        self.guard.prepare(ticket_id=TICKET)
        with self.assertRaisesRegex(Refused, "guard-not-at-baseline"):
            self.guard.prepare(ticket_id="b" * 32)

    def test_exact_drop_in_and_no_mutable_checkout_fallback(self):
        text = render_drop_in()
        self.assertEqual(
            text,
            "[Service]\n"
            "Environment=GIT_RELAY_GENERATION_ROOT=/var/lib/git-relay/generation\n"
            "ExecStart=\n"
            "ExecStart=/usr/bin/python3 /var/lib/git-relay/generation/generations/baseline/git-relay/deploy/host_generation_guard.py "
            "--root=/var/lib/git-relay/generation\n",
        )
        self.assertNotIn("/opt/git-relay/git-relay", text)
        for bad in (
            {"root": "relative"},
            {"root": "/var/lib/git relay"},
            {"guard_path": "/opt/git relay/guard.py"},
        ):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(Refused, "invalid-drop-in-path"):
                    render_drop_in(**bad)

    def _tree(self, name, marker, commit):
        tree = self.root / name
        _write(tree / SERVER, f"# {marker} server\n")
        _write(tree / HELPER, f"def marker():\n    return {marker!r}\n")
        files = {}
        for relative, mode in EXPECTED.items():
            data = (tree / relative).read_bytes()
            files[relative] = {
                "blob": hashlib.sha1(data).hexdigest(),
                "sha256": hashlib.sha256(data).hexdigest(),
                "size": len(data),
                "mode": mode,
            }
        return tree, {"schemaVersion": 1, "sourceCommit": commit, "files": files}

    def _commit_candidate(self, ticket=TICKET):
        self.guard.prepare(ticket_id=ticket)
        self.assertEqual(self.guard.commit_start(ticket, started=True), CANDIDATE)

    def test_promote_seals_committed_candidate_and_allows_a_second_deploy(self):
        self.initialize()
        self._commit_candidate()
        self.assertEqual(self.guard.promote(), MAIN)
        self.assertEqual(self.read("selector"), BASELINE)
        self.assertEqual(self.read("journal"), "initial")
        self.assertEqual(self.guard.load_manifest(BASELINE), self.candidate)
        self.assertEqual(
            (self.root / "generations" / BASELINE / SERVER).read_text(encoding="utf-8"),
            "# candidate server\n",
        )
        self.assertEqual(self.guard.recover(), BASELINE)
        tree, second = self._tree("deploy2", "second", "3" * 40)
        self.assertEqual(self.guard.stage_candidate(second, tree), "3" * 40)
        self._commit_candidate("b" * 32)
        self.assertEqual(self.guard.promote(), "3" * 40)
        self.assertEqual(self.guard.load_manifest(BASELINE)["sourceCommit"], "3" * 40)
        self.assertEqual(
            (self.root / "generations" / BASELINE / SERVER).read_text(encoding="utf-8"),
            "# second server\n",
        )

    def test_promote_refuses_without_a_committed_candidate(self):
        self.initialize()
        with self.assertRaisesRegex(Refused, "promote-requires-committed-candidate"):
            self.guard.promote()
        self.guard.prepare(ticket_id=TICKET)
        with self.assertRaisesRegex(Refused, "promote-requires-committed-candidate"):
            self.guard.promote()

    def test_recover_completes_a_promote_interrupted_between_journal_and_selector(self):
        self.initialize()
        self._commit_candidate()
        self.guard._swap_generation(
            BASELINE, self.root / "generations" / CANDIDATE, self.candidate
        )
        self.guard._write_json(self.root / "state" / "journal", "initial")
        self.assertEqual(self.read("selector"), CANDIDATE)
        self.assertEqual(self.guard.recover(), BASELINE)
        self.assertEqual(self.read("selector"), BASELINE)
        self.assertEqual(self.guard.load_manifest(BASELINE), self.candidate)

    def test_recover_refuses_the_in_between_state_when_manifests_differ(self):
        self.initialize()
        self._commit_candidate()
        self.guard._write_json(self.root / "state" / "journal", "initial")
        with self.assertRaisesRegex(Refused, "unexpected-uncommitted-selector"):
            self.guard.recover()

    def test_promote_retries_after_a_crash_between_tree_swap_and_manifest_write(self):
        self.initialize()
        self._commit_candidate()
        shutil.copytree(
            self.root / "generations" / CANDIDATE,
            self.root / "generations" / BASELINE,
            dirs_exist_ok=True,
        )
        self.assertEqual(self.guard.recover(), CANDIDATE)
        self.assertEqual(self.guard.promote(), MAIN)
        self.assertEqual(self.guard.load_manifest(BASELINE), self.candidate)

    def test_swap_failure_after_the_first_rename_restores_the_previous_tree(self):
        self.initialize()
        tree, manifest = self._tree("deploy-fail", "replacement", "4" * 40)
        real_rename = os.rename
        calls = []

        def flaky_rename(src, dst):
            calls.append((src, dst))
            if len(calls) == 2:
                raise OSError("staged rename failed")
            return real_rename(src, dst)

        with mock.patch.object(guard_module.os, "rename", side_effect=flaky_rename):
            with self.assertRaises(OSError):
                self.guard._swap_generation(BASELINE, tree, manifest)
        self.assertEqual(
            (self.root / "generations" / BASELINE / SERVER).read_text(encoding="utf-8"),
            "# baseline server\n",
        )
        self.assertEqual(self.guard.load_manifest(BASELINE), self.baseline)
        self.assertEqual(self.guard.verify_generation(BASELINE).name, BASELINE)

    def test_guard_lock_refuses_a_second_holder(self):
        self.initialize()
        other = HostGenerationGuard(self.root)
        with self.guard.locked():
            with self.assertRaisesRegex(Refused, "guard-busy"):
                with other.locked():
                    pass

    def test_remaining_custody_requirements_are_explicit(self):
        requirements = custody_requirements()
        self.assertEqual(len(requirements), 4)
        self.assertIn("read-only attestation", requirements[0])
        self.assertIn("root-owned", requirements[1])
        self.assertIn("authorized operator", requirements[3])


if __name__ == "__main__":
    unittest.main()
