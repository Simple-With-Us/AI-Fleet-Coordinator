import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

from main_reconciler import (
    CANDIDATE_PENDING,
    RESTORE_PENDING,
    STEADY,
    decide_candidate,
    decide_committed_generation,
    decide_restore,
    plan_steady,
    transition,
)
from main_release_plan import Refused, inventory_digest

BASE = "1" * 40
MAIN = "2" * 40
SERVER = "git-relay/git_relay/server.py"
HELPER = "scripts/fleet_infisical.py"
EXPECTED = {SERVER: "100644", HELPER: "100644"}


def row(value):
    return dict(blob=value * 40, sha256=value * 64, size=1, mode="100644")


def manifest(commit, value):
    return dict(schemaVersion=1, sourceCommit=commit, files={SERVER: row(value), HELPER: row("e")})


class MainReconcilerTest(unittest.TestCase):
    def setUp(self):
        self.baseline = manifest(BASE, "a")
        self.candidate = manifest(MAIN, "b")
        self.observed = copy.deepcopy(self.baseline["files"])
        self.review = {
            "sourceCommit": MAIN,
            "candidateInventorySha256": inventory_digest(self.candidate["files"]),
        }

    def steady(self, **kwargs):
        return plan_steady(
            self.baseline,
            self.candidate,
            self.observed,
            fetched_main=kwargs.pop("fetched_main", MAIN),
            baseline_is_ancestor=kwargs.pop("ancestor", True),
            baseline_expected_paths=EXPECTED,
            candidate_expected_paths=EXPECTED,
            reviewed_release=kwargs.pop("review", self.review),
            **kwargs,
        )

    def test_steady_same_code_is_noop_without_review(self):
        self.candidate = manifest(MAIN, "a")
        result = self.steady(review=None)
        self.assertEqual(result["action"], "noop")
        self.assertEqual(result["phase"], STEADY)
        self.assertEqual(result["admission"]["verdict"], "no-code-change")

    def test_changed_main_stages_exact_candidate_transition(self):
        result = self.steady()
        self.assertEqual(result["action"], "stage-candidate")
        self.assertEqual(result["phase"], CANDIDATE_PENDING)
        self.assertEqual(result["admission"]["paths"], (SERVER,))
        self.assertEqual(
            result["steps"][-3:],
            ("start-existing-service-once", "collect-service-receipt", "commit-or-restore"),
        )

    def test_changed_main_still_requires_bound_review_and_ancestor(self):
        with self.assertRaisesRegex(Refused, "reviewed-release-binding-required"):
            self.steady(review=None)
        with self.assertRaisesRegex(Refused, "baseline-not-on-main"):
            self.steady(ancestor=False)

    def test_candidate_waits_for_receipt_then_commits_exact_service(self):
        plan = self.steady()["admission"]
        waiting = decide_candidate(plan)
        self.assertEqual(waiting["action"], "await-service-receipt")
        self.assertEqual(waiting["phase"], CANDIDATE_PENDING)
        proof = dict(
            sourceCommit=plan["sourceCommit"],
            candidateInventorySha256=plan["candidateInventorySha256"],
            outstandingWritesBefore=0,
            unverifiedWritesAfter=0,
            health=200,
            authenticatedRead=True,
            serviceGeneration="c" * 64,
            previousGeneration="d" * 64,
        )
        committed = decide_candidate(plan, proof)
        self.assertEqual(committed["action"], "commit-candidate")
        self.assertEqual(committed["phase"], STEADY)
        self.assertEqual(committed["qualified"]["serviceState"], "qualified")

    def test_candidate_failure_requires_restore_and_restore_requires_proof(self):
        plan = self.steady()["admission"]
        failed = decide_candidate(plan, start_failed=True)
        self.assertEqual(failed["action"], "restore-baseline")
        self.assertEqual(failed["phase"], RESTORE_PENDING)
        restored_proof = dict(
            baselineCommit=plan["baselineCommit"],
            restoredInventorySha256=plan["beforeInventorySha256"],
            serviceGeneration="e" * 64,
            failedGeneration="c" * 64,
            unverifiedWritesAfter=0,
            health=200,
            authenticatedRead=True,
        )
        restored = decide_restore(plan, restored_proof)
        self.assertEqual(restored["action"], "mark-restored")
        self.assertEqual(restored["phase"], STEADY)
        self.assertEqual(restored["restored"]["serviceState"], "restored")

    def test_receipt_cannot_rebind_to_baseline(self):
        plan = self.steady()["admission"]
        proof = dict(
            sourceCommit=plan["sourceCommit"],
            candidateInventorySha256=plan["candidateInventorySha256"],
            outstandingWritesBefore=0,
            unverifiedWritesAfter=0,
            health=200,
            authenticatedRead=True,
            serviceGeneration="d" * 64,
            previousGeneration="d" * 64,
        )
        with self.assertRaisesRegex(Refused, "service-proof-not-bound-to-candidate"):
            decide_candidate(plan, proof)

    def test_committed_generation_policy_disables_timer_on_bad_recovery_path(self):
        self.assertEqual(
            decide_committed_generation(
                health_ok=True,
                authenticated_read=True,
                unverified_writes=0,
                within_qualification_window=True,
            ),
            {"action": "remain-qualified", "timer": "remain-enabled"},
        )
        self.assertEqual(
            decide_committed_generation(
                health_ok=False,
                authenticated_read=True,
                within_qualification_window=True,
            ),
            {"action": "restore-last-qualified", "timer": "disable"},
        )
        self.assertEqual(
            decide_committed_generation(
                health_ok=False,
                authenticated_read=False,
                within_qualification_window=False,
            ),
            {"action": "await-reviewed-revert", "timer": "disable"},
        )
        self.assertEqual(
            decide_committed_generation(
                health_ok=False,
                authenticated_read=True,
                unverified_writes=1,
                within_qualification_window=True,
            ),
            {"action": "hold-for-operator", "timer": "disable"},
        )

    def test_transition_dispatches_and_refuses_unknown_phase(self):
        self.assertEqual(
            transition(
                STEADY,
                self.baseline,
                self.candidate,
                self.observed,
                fetched_main=MAIN,
                baseline_is_ancestor=True,
                baseline_expected_paths=EXPECTED,
                candidate_expected_paths=EXPECTED,
                reviewed_release=self.review,
            )["action"],
            "stage-candidate",
        )
        with self.assertRaisesRegex(Refused, "invalid-reconcile-phase"):
            transition("polling", None)


if __name__ == "__main__":
    unittest.main()
