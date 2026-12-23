import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

from main_reconciler_trigger import (
    GitHubChecksApproval,
    GitMainSource,
    fetch_reviewed_main,
    reviewed_release_binding,
)
from main_release_plan import Refused, inventory_digest

BASE = "1" * 40
MAIN = "2" * 40
HEAD = "3" * 40
TREE = "4" * 40
HEAD_TREE = "5" * 40
RELAY_TREE = "6" * 40
SCRIPTS_TREE = "7" * 40
HELPER_BLOB = "8" * 40
PATH = "git-relay/git_relay/server.py"


def row(value):
    return {"blob": value * 40, "sha256": value * 64, "size": 1, "mode": "100644"}


def manifest(commit=MAIN):
    return {"schemaVersion": 1, "sourceCommit": commit, "files": {PATH: row("a")}}


class FakeGit:
    def __init__(self, ancestor=True):
        self.ancestor = ancestor
        self.calls = []

    def __call__(self, args):
        self.calls.append(tuple(args))
        if args == ("fetch", "origin", "main"):
            return ""
        if args == ("rev-parse", "origin/main"):
            return MAIN + "\n"
        if args[:2] == ("merge-base", "--is-ancestor"):
            if self.ancestor:
                return ""
            raise subprocess.CalledProcessError(1, args)
        raise AssertionError(args)


class MainReconcilerTriggerTest(unittest.TestCase):
    def approval(self, **changes):
        pr = {
            "number": 3082,
            "merged_at": "2026-12-16T00:00:00Z",
            "merge_commit_sha": MAIN,
            "head": {"sha": HEAD},
            "base": {"ref": "main", "repo": {"full_name": "Simple-With-Us/AI-Fleet-Coordinator"}},
        }
        checks = [
            {"id": 1, "name": "test", "status": "completed", "conclusion": "success"},
            {"id": 2, "name": "gitleaks", "status": "completed", "conclusion": "success"},
            {"id": 3, "name": "Kody Code Review", "status": "completed", "conclusion": "success"},
        ]
        for name, conclusion in changes.get("check_updates", {}).items():
            for check in checks:
                if check["name"] == name:
                    check["conclusion"] = conclusion
        main_root = changes.get("main_tree", TREE)
        head_root = changes.get("head_tree", HEAD_TREE)
        main_relay = changes.get("main_relay_tree", RELAY_TREE)
        head_relay = changes.get("head_relay_tree", RELAY_TREE)
        main_scripts = changes.get("main_scripts_tree", SCRIPTS_TREE)
        head_scripts = changes.get("head_scripts_tree", SCRIPTS_TREE)
        main_helper = changes.get("main_helper_blob", HELPER_BLOB)
        head_helper = changes.get("head_helper_blob", HELPER_BLOB)

        def root_payload(relay, scripts):
            return {
                "tree": [
                    {"path": "git-relay", "type": "tree", "sha": relay},
                    {"path": "scripts", "type": "tree", "sha": scripts},
                    {"path": "docs", "type": "tree", "sha": "9" * 40},
                ]
            }

        def scripts_payload(helper):
            return {
                "tree": [
                    {"path": "fleet_infisical.py", "type": "blob", "sha": helper},
                    {"path": "unrelated.py", "type": "blob", "sha": "a" * 40},
                ]
            }

        payloads = {
            f"/commits/{MAIN}/pulls": changes.get("pulls", [pr]),
            f"/git/commits/{MAIN}": {"sha": MAIN, "tree": {"sha": main_root}},
            f"/git/commits/{HEAD}": {"sha": HEAD, "tree": {"sha": head_root}},
            f"/git/trees/{main_root}": root_payload(main_relay, main_scripts),
            f"/git/trees/{head_root}": root_payload(head_relay, head_scripts),
            f"/git/trees/{main_scripts}": scripts_payload(main_helper),
            f"/git/trees/{head_scripts}": scripts_payload(head_helper),
            f"/commits/{HEAD}/check-runs?per_page=100": {"check_runs": checks},
        }

        def get_json(url):
            prefix = "https://api.github.com/repos/Simple-With-Us/AI-Fleet-Coordinator"
            self.assertTrue(url.startswith(prefix))
            return payloads[url.removeprefix(prefix)]

        return GitHubChecksApproval("Simple-With-Us", "AI-Fleet-Coordinator", get_json=get_json)

    def test_fetches_only_remote_main_and_binds_exact_reviewed_inventory(self):
        git = FakeGit()
        approved = fetch_reviewed_main(GitMainSource("/repo", command=git), self.approval(), BASE)
        self.assertEqual(approved.source_commit, MAIN)
        self.assertEqual(approved.pull_request, 3082)
        self.assertEqual(approved.reviewed_head, HEAD)
        self.assertEqual(
            git.calls,
            [
                ("fetch", "origin", "main"),
                ("rev-parse", "origin/main"),
                ("merge-base", "--is-ancestor", BASE, MAIN),
            ],
        )
        binding = reviewed_release_binding(approved, manifest())
        self.assertEqual(binding["sourceCommit"], MAIN)
        self.assertEqual(binding["candidateInventorySha256"], inventory_digest(manifest()["files"]))
        self.assertEqual(binding["pullRequest"], 3082)
        self.assertEqual(binding["reviewedHead"], HEAD)

    def test_refuses_nonancestor_unmerged_tree_mismatch_and_unsuccessful_checks(self):
        with self.assertRaisesRegex(Refused, "baseline-not-on-main"):
            fetch_reviewed_main(
                GitMainSource("/repo", command=FakeGit(ancestor=False)), self.approval(), BASE
            )
        with self.assertRaisesRegex(Refused, "approved-main-pull-request-required"):
            self.approval(pulls=[]).require_reviewed(MAIN)
        with self.assertRaisesRegex(Refused, "reviewed-relay-tree-mismatch"):
            self.approval(head_relay_tree="b" * 40).require_reviewed(MAIN)
        with self.assertRaisesRegex(Refused, "reviewed-relay-tree-mismatch"):
            self.approval(head_scripts_tree="d" * 40, head_helper_blob="c" * 40).require_reviewed(
                MAIN
            )
        with self.assertRaisesRegex(Refused, "approved-main-checks-not-successful"):
            self.approval(check_updates={"Kody Code Review": "neutral"}).require_reviewed(MAIN)

    def test_unrelated_root_tree_change_does_not_block_relay_binding(self):
        approved = self.approval(
            main_tree=TREE, head_tree=HEAD_TREE, head_scripts_tree="d" * 40
        ).require_reviewed(MAIN)
        self.assertEqual(approved.reviewed_head, HEAD)

    def test_malformed_pull_request_metadata_never_crashes_or_approves(self):
        for payload in (
            {"message": "provider detail"},
            [1],
            [{"base": []}],
            [{"base": {"repo": "invalid"}}],
        ):
            with (
                self.subTest(payload=payload),
                self.assertRaisesRegex(Refused, "pull-request-response-invalid"),
            ):
                self.approval(pulls=payload).require_reviewed(MAIN)

    def test_binding_refuses_another_source_commit(self):
        approved = self.approval().require_reviewed(MAIN)
        with self.assertRaisesRegex(Refused, "reviewed-release-binding-required"):
            reviewed_release_binding(approved, manifest(BASE))


if __name__ == "__main__":
    unittest.main()
