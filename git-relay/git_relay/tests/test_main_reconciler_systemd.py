import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

from host_generation_guard import BASELINE, CANDIDATE, JOURNAL_INITIAL, HostGenerationGuard
from main_reconciler_bootstrap import SyntheticBootstrapHost, finish_rehearsal
from main_reconciler_runtime import DryRunHostAdapter, run_live_candidate_once
from main_reconciler_systemd import SystemdRelayHostAdapter, run_systemd_candidate_once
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


class FakeSystemd:
    def __init__(self):
        self.active = True
        self.fail_next_start = False
        self.calls = []

    def __call__(self, args):
        self.calls.append(tuple(args))
        action = args[1]
        if action == "show":
            if self.active:
                return (
                    "LoadState=loaded\nActiveState=active\nSubState=running\n"
                    "MainPID=123\nControlGroup=0::/system.slice/git-relay.service\n"
                )
            return (
                "LoadState=loaded\nActiveState=inactive\nSubState=dead\n"
                "MainPID=0\nControlGroup=0::/system.slice/git-relay.service\n"
            )
        if action == "stop":
            self.active = False
            return ""
        if action == "start":
            if self.fail_next_start:
                self.fail_next_start = False
                raise subprocess.CalledProcessError(1, args)
            self.active = True
            return ""
        raise AssertionError(args)


class MainReconcilerSystemdTest(unittest.TestCase):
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
        self.plan = self.guard.plan(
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

    def adapter(self, fake, **kwargs):
        probes = {
            "health_probe": lambda generation: 200,
            "authenticated_read_probe": lambda generation: True,
            "ledger_probe": lambda: {"inFlightWrites": 0, "unverifiedWrites": 0},
        }
        probes.update(kwargs)
        return SystemdRelayHostAdapter(
            self.guard,
            self.baseline,
            self.candidate,
            command=fake,
            sleep=lambda _seconds: None,
            **probes,
        )

    def metadata(self, name):
        return json.loads((self.root / "state" / name).read_text(encoding="utf-8"))

    def test_armed_synthetic_systemd_commits_one_same_service_start(self):
        fake = FakeSystemd()
        adapter = self.adapter(fake, armed=True)
        result = run_systemd_candidate_once(self.guard, self.plan, adapter)
        self.assertEqual(result["result"], "committed")
        self.assertEqual(self.metadata("selector"), CANDIDATE)
        self.assertEqual(self.metadata("journal"), "committed")
        self.assertIn(("systemctl", "stop", "git-relay.service"), fake.calls)
        self.assertIn(("systemctl", "start", "git-relay.service"), fake.calls)
        self.assertEqual(
            [row[0] for row in result["trace"]],
            ["preflight", "stage-candidate", "stop", "start", "commit"],
        )
        bootstrap_host = SyntheticBootstrapHost()
        self.assertEqual(finish_rehearsal(bootstrap_host, result), "enable-after-receipt")
        self.assertTrue(bootstrap_host.timer_enabled)

    def test_failed_synthetic_start_restores_baseline_once(self):
        fake = FakeSystemd()
        fake.fail_next_start = True
        adapter = self.adapter(fake, armed=True)
        result = run_systemd_candidate_once(self.guard, self.plan, adapter)
        self.assertEqual(result["result"], "restored")
        self.assertEqual(self.metadata("selector"), BASELINE)
        self.assertEqual(self.metadata("journal"), "rolled_back")
        starts = [call for call in fake.calls if call[:2] == ("systemctl", "start")]
        self.assertEqual(len(starts), 2)
        self.assertEqual(
            [row[0] for row in result["trace"]],
            ["preflight", "stage-candidate", "stop", "start-failed", "restore", "start"],
        )
        bootstrap_host = SyntheticBootstrapHost()
        self.assertEqual(finish_rehearsal(bootstrap_host, result), "remain-disabled")
        self.assertFalse(bootstrap_host.timer_enabled)

    def test_boolean_ledger_values_are_not_proven_counts(self):
        fake = FakeSystemd()
        adapter = self.adapter(
            fake,
            armed=True,
            ledger_probe=lambda: {"inFlightWrites": False, "unverifiedWrites": False},
        )
        with self.assertRaisesRegex(Refused, "relay-ledger-not-proven"):
            run_systemd_candidate_once(self.guard, self.plan, adapter)
        self.assertNotIn(("systemctl", "stop", "git-relay.service"), fake.calls)

    def test_missing_live_proof_refuses_before_guard_or_systemd_mutation(self):
        for probe in ("health_probe", "authenticated_read_probe", "ledger_probe"):
            with self.subTest(probe=probe):
                fake = FakeSystemd()
                adapter = self.adapter(fake, armed=True, **{probe: None})
                with self.assertRaisesRegex(Refused, "systemd-live-probes-required"):
                    run_systemd_candidate_once(self.guard, self.plan, adapter)
                with self.assertRaisesRegex(Refused, "systemd-live-probes-required"):
                    adapter.stage_candidate(self.plan)
                self.assertEqual(fake.calls, [])
                self.assertEqual(self.metadata("selector"), BASELINE)
                self.assertEqual(self.metadata("journal"), JOURNAL_INITIAL)
                self.assertFalse((self.root / "state" / "start-ticket").exists())

    def test_disarmed_adapter_makes_no_systemd_call(self):
        fake = FakeSystemd()
        adapter = self.adapter(fake, armed=False)
        with self.assertRaisesRegex(Refused, "systemd-adapter-not-armed"):
            run_systemd_candidate_once(self.guard, self.plan, adapter)
        self.assertEqual(fake.calls, [])

    def test_live_runner_refuses_dry_run_adapter(self):
        adapter = DryRunHostAdapter(self.guard, self.baseline, self.candidate)
        with self.assertRaisesRegex(Refused, "dry-run-adapter-cannot-run-live"):
            run_live_candidate_once(self.guard, self.plan, adapter)


if __name__ == "__main__":
    unittest.main()
