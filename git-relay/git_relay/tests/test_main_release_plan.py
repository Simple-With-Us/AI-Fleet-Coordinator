import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

from main_release_plan import Refused, inventory_digest, plan_release

BASE = "1" * 40
MAIN = "2" * 40
PATH = "git-relay/git_relay/server.py"
HELPER = "scripts/fleet_infisical.py"
FILES = {PATH: "100644", HELPER: "100644"}


def row(value):
    return dict(blob=value * 40, sha256=value * 64, size=1, mode="100644")


def manifest(commit, value):
    return dict(schemaVersion=1, sourceCommit=commit, files={PATH: row(value), HELPER: row("e")})


class MainReleasePlanTest(unittest.TestCase):
    def setUp(self):
        self.old = manifest(BASE, "a")
        self.new = manifest(MAIN, "b")
        self.live = copy.deepcopy(self.old["files"])

    def plan(self, main=MAIN, ancestor=True, review=True):
        reviewed_release = (
            {"sourceCommit": main, "candidateInventorySha256": inventory_digest(self.new["files"])}
            if review is True
            else review
        )
        return plan_release(
            self.old,
            self.new,
            self.live,
            fetched_main=main,
            baseline_is_ancestor=ancestor,
            baseline_expected_paths=FILES,
            candidate_expected_paths=FILES,
            reviewed_release=reviewed_release,
        )

    def test_clean_exact_main(self):
        result = self.plan()
        self.assertEqual(result["paths"], (PATH,))
        self.assertEqual(result["sourceCommit"], MAIN)
        self.assertNotEqual(result["beforeInventorySha256"], result["candidateInventorySha256"])

    def test_noop_for_same_code_at_later_main(self):
        self.new = manifest(MAIN, "a")
        self.assertEqual(self.plan(review=None)["verdict"], "no-code-change")

    def test_refuses_mixed_and_missing_and_extra(self):
        for change in ({PATH: row("b")}, {HELPER: row("d")}, {"extra.py": row("d")}):
            with self.subTest(change=change):
                self.live = self.old["files"] | change
                with self.assertRaisesRegex(Refused, "installed-baseline-not-exact"):
                    self.plan()
        self.live = {PATH: row("a")}
        with self.assertRaisesRegex(Refused, "installed-baseline-not-exact"):
            self.plan()


    def test_clean_added_module_inventory_transition(self):
        added = "git-relay/git_relay/collaborator_custody.py"
        self.new["files"][added] = row("f")
        candidate_paths = FILES | {added: "100644"}
        reviewed = {
            "sourceCommit": MAIN,
            "candidateInventorySha256": inventory_digest(self.new["files"]),
        }
        result = plan_release(
            self.old,
            self.new,
            self.live,
            fetched_main=MAIN,
            baseline_is_ancestor=True,
            baseline_expected_paths=FILES,
            candidate_expected_paths=candidate_paths,
            reviewed_release=reviewed,
        )
        self.assertEqual(result["paths"], (added, PATH))

    def test_clean_removed_module_inventory_transition(self):
        del self.new["files"][HELPER]
        reviewed = {
            "sourceCommit": MAIN,
            "candidateInventorySha256": inventory_digest(self.new["files"]),
        }
        result = plan_release(
            self.old,
            self.new,
            self.live,
            fetched_main=MAIN,
            baseline_is_ancestor=True,
            baseline_expected_paths=FILES,
            candidate_expected_paths={PATH: "100644"},
            reviewed_release=reviewed,
        )
        self.assertEqual(result["paths"], (PATH, HELPER))

    def test_transition_still_refuses_mismatched_complete_inventories(self):
        added = "git-relay/git_relay/collaborator_custody.py"
        self.new["files"][added] = row("f")
        with self.assertRaisesRegex(Refused, "invalid-release-inventory"):
            self.plan()
        with self.assertRaisesRegex(Refused, "installed-baseline-not-exact"):
            plan_release(
                self.old,
                self.new,
                self.live | {added: row("f")},
                fetched_main=MAIN,
                baseline_is_ancestor=True,
                baseline_expected_paths=FILES,
                candidate_expected_paths=FILES | {added: "100644"},
                reviewed_release={
                    "sourceCommit": MAIN,
                    "candidateInventorySha256": inventory_digest(self.new["files"]),
                },
            )

    def test_refuses_unattested_and_nonancestor(self):
        with self.assertRaisesRegex(Refused, "candidate-not-attested-main"):
            self.plan(main="3" * 40)
        for invalid in (False, 1, "yes"):
            with self.subTest(ancestor=invalid):
                with self.assertRaisesRegex(Refused, "baseline-not-on-main"):
                    self.plan(ancestor=invalid)

    def test_refuses_noncode_or_unexpected_mode(self):
        self.new["files"]["state/seat-policy.json"] = row("d")
        with self.assertRaisesRegex(Refused, "invalid-release-inventory"):
            self.plan()
        del self.new["files"]["state/seat-policy.json"]
        self.new["files"][PATH]["mode"] = "120000"
        with self.assertRaisesRegex(Refused, "invalid-release-file"):
            self.plan()

    def test_inventory_digest_refuses_malformed_shapes(self):
        for value in (None, [], {}, {PATH: dict(row("a"), mode=True)}):
            with self.subTest(value=value):
                with self.assertRaisesRegex(Refused, "invalid-release"):
                    inventory_digest(value)

    def test_manifest_rejects_wrong_mode_type(self):
        self.new["files"][PATH]["mode"] = True
        with self.assertRaisesRegex(Refused, "invalid-release-file"):
            self.plan()

    def test_changed_code_requires_bound_review(self):
        for review in (
            None,
            {"sourceCommit": BASE, "candidateInventorySha256": "f" * 64},
            {"sourceCommit": MAIN, "candidateInventorySha256": "f" * 64},
        ):
            with self.subTest(review=review):
                with self.assertRaisesRegex(Refused, "reviewed-release-binding-required"):
                    self.plan(review=review)

    def test_refuses_same_commit_with_different_contents(self):
        self.new["sourceCommit"] = BASE
        with self.assertRaisesRegex(Refused, "same-commit-conflicting-inventory"):
            self.plan(main=BASE)
