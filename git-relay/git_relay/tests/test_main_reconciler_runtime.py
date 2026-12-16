import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

from host_generation_guard import BASELINE, CANDIDATE, HostGenerationGuard
from main_reconciler_runtime import DryRunHostAdapter, run_steady_once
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


class MainReconcilerRuntimeTest(unittest.TestCase):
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
        self.review = {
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
            reviewed_release=self.review,
            observed=self.observed,
        )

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

    def adapter(self, **kwargs):
        return DryRunHostAdapter(self.guard, self.baseline, self.candidate, **kwargs)

    def run_once(self, adapter, **kwargs):
        return run_steady_once(
            self.guard,
            kwargs.pop("baseline", self.baseline),
            kwargs.pop("candidate", self.candidate),
            self.observed,
            fetched_main=MAIN,
            baseline_is_ancestor=True,
            baseline_expected_paths=EXPECTED,
            candidate_expected_paths=EXPECTED,
            reviewed_release=kwargs.pop("review", self.review),
            adapter=adapter,
            **kwargs,
        )

    def metadata(self, name):
        return json.loads((self.root / "state" / name).read_text(encoding="utf-8"))

    def test_successful_candidate_commits_after_same_service_receipt(self):
        adapter = self.adapter()
        result = self.run_once(adapter)
        self.assertEqual(result["result"], "committed")
        self.assertEqual(result["qualified"]["serviceState"], "qualified")
        self.assertEqual(self.metadata("selector"), CANDIDATE)
        self.assertEqual(self.metadata("journal"), "committed")
        self.assertEqual(
            [row[0] for row in result["trace"]],
            ["preflight", "stage-candidate", "stop", "start", "commit"],
        )
        self.assertTrue(all(row[1] == "git-relay.service" for row in result["trace"]))

    def test_failed_candidate_restores_and_proves_baseline(self):
        adapter = self.adapter(fail_candidate_start=True)
        result = self.run_once(adapter)
        self.assertEqual(result["result"], "restored")
        self.assertEqual(result["restored"]["serviceState"], "restored")
        self.assertEqual(self.metadata("selector"), BASELINE)
        self.assertEqual(self.metadata("journal"), "rolled_back")
        self.assertEqual(
            [row[0] for row in result["trace"]],
            ["preflight", "stage-candidate", "stop", "start-failed", "restore", "start"],
        )

    def test_same_code_is_noop_without_touching_host(self):
        self.candidate = self._manifest(CANDIDATE, MAIN)
        self.candidate["files"] = copy.deepcopy(self.baseline["files"])
        adapter = self.adapter()
        result = self.run_once(adapter, candidate=self.candidate, review=None)
        self.assertEqual(result["result"], "noop")
        self.assertEqual(result["trace"], [])
        self.assertEqual(self.metadata("selector"), BASELINE)

    def test_unreviewed_or_unhealthy_transition_refuses_before_host_effects(self):
        adapter = self.adapter()
        with self.assertRaisesRegex(Refused, "reviewed-release-binding-required"):
            self.run_once(adapter, review=None)
        self.assertEqual(adapter.trace, [])

        adapter = self.adapter(old_healthy=False)
        with self.assertRaisesRegex(Refused, "old-runtime-not-qualified"):
            self.run_once(adapter)
        self.assertEqual(adapter.trace, [])

        adapter = self.adapter(in_flight_writes=1)
        with self.assertRaisesRegex(Refused, "relay-writes-not-quiescent"):
            self.run_once(adapter)
        self.assertEqual(adapter.trace, [])

    def test_runtime_refuses_live_or_wrong_unit_adapter(self):
        adapter = self.adapter()
        adapter.live_effects = True
        with self.assertRaisesRegex(Refused, "live-runtime-adapter-not-reviewed"):
            self.run_once(adapter)
        adapter = self.adapter()
        adapter.unit = "other.service"
        with self.assertRaisesRegex(Refused, "wrong-service-unit"):
            self.run_once(adapter)


if __name__ == "__main__":
    unittest.main()
