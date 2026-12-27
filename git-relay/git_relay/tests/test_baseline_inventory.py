"""Baseline classifier verdicts against a synthetic two-file repository."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

from baseline_inventory import classify_tree


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


class BaselineInventoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.deployed = Path(tmp.name) / "deployed"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.invalid")
        git(self.repo, "config", "user.name", "t")
        write(self.repo, "git-relay/git_relay/a.py", "a = 1\n")
        write(self.repo, "git-relay/git_relay/b.py", "b = 1\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "c1")
        write(self.repo, "git-relay/git_relay/a.py", "a = 2\n")
        git(self.repo, "commit", "-qam", "c2")
        write(self.repo, "git-relay/git_relay/b.py", "b = 2\n")
        git(self.repo, "commit", "-qam", "c3")
        git(self.repo, "branch", "-f", "origin/main", "main")

    def deploy(self, a, b):
        write(self.deployed, "git_relay/a.py", a)
        write(self.deployed, "git_relay/b.py", b)

    def test_clean_at_main(self):
        self.deploy("a = 2\n", "b = 2\n")
        report = classify_tree(self.repo, self.deployed)
        self.assertEqual(report["verdict"], "CLEAN")
        self.assertEqual(report["unexplained"], 0)

    def test_clean_at_older_single_commit(self):
        # Both files match c2 exactly: clean baseline, behind main.
        self.deploy("a = 2\n", "b = 1\n")
        report = classify_tree(self.repo, self.deployed)
        self.assertEqual(report["verdict"], "CLEAN")
        self.assertEqual(report["pinned"], 1)

    def test_mixed_committed_versions(self):
        # a matches c1, b matches c3: explainable per file, mixed as a tree.
        self.deploy("a = 1\n", "b = 2\n")
        report = classify_tree(self.repo, self.deployed)
        self.assertEqual(report["verdict"], "MIXED")

    def test_unexplained_file_drives_verdict(self):
        self.deploy("a = 9\n", "b = 2\n")
        report = classify_tree(self.repo, self.deployed)
        self.assertEqual(report["verdict"], "UNEXPLAINED")
        row = next(r for r in report["rows"] if r["class"] == "UNEXPLAINED")
        self.assertEqual(row["path"], "git-relay/git_relay/a.py")
        self.assertIn("nearest_commit", row)

    def test_unexplained_never_mixed_up_by_pinned(self):
        self.deploy("a = 1\n", "b = 9\n")
        report = classify_tree(self.repo, self.deployed)
        self.assertEqual(report["verdict"], "UNEXPLAINED")




class DeletionAndTimeoutTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.deployed = Path(tmp.name) / "deployed"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.invalid")
        git(self.repo, "config", "user.name", "t")
        write(self.repo, "git-relay/git_relay/a.py", "a = 1\n")
        write(self.repo, "git-relay/git_relay/b.py", "b = 1\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "c1")
        git(self.repo, "branch", "-f", "origin/main", "main")

    def test_file_missing_from_deployed_is_unexplained(self):
        write(self.deployed, "git_relay/a.py", "a = 1\n")
        report = classify_tree(self.repo, self.deployed)
        self.assertEqual(report["verdict"], "UNEXPLAINED")
        row = next(r for r in report["rows"] if r.get("missing_from_deployed"))
        self.assertEqual(row["path"], "git-relay/git_relay/b.py")


if __name__ == "__main__":
    unittest.main()
