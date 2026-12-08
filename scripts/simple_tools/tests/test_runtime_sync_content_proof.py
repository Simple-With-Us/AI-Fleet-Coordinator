"""The runtime updater's content proof (AFC-950).

The updater fast-forwards the managed runtime checkout only when the installed commit is an
ancestor of main.  A branch pushed through the relay is replayed into a parallel chain of
commits that hold the same content and carry new shas, so the commit the runtime holds can be
the twin of a commit main already carries and still fail that test, which is what left a Mac
runtime stuck on a commit whose content was already on main.  The proof in `content_on_main()`
asks the content question instead, and this holds it against real git histories.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
SCRIPT = os.path.join(REPO, "scripts", "simple-tools-runtime-sync.sh")


def git(repo, *args):
    out = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    if out.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), out.stderr))
    return out.stdout


class RuntimeSyncContentProofTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "Test")
        self.write("keep.txt", "base\n")
        git(self.repo, "add", "keep.txt")
        git(self.repo, "commit", "-qm", "base")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, name, text):
        with open(os.path.join(self.repo, name), "w") as fh:
            fh.write(text)

    def commit(self, message):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", message)
        return git(self.repo, "rev-parse", "HEAD").strip()

    def helper_source(self):
        text = open(SCRIPT, encoding="utf-8").read()
        found = re.search(r"^content_on_main\(\) \{.*?^\}\n", text, re.S | re.M)
        self.assertIsNotNone(found, "content_on_main() is missing from the script")
        return found.group(0)

    def proof(self, old, new):
        path = os.path.join(self.tmp, "proof.sh")
        with open(path, "w") as fh:
            fh.write(
                'rgit() { git -C "$RUNTIME" "$@"; }\n'
                + self.helper_source()
                + '\ncontent_on_main "$1" "$2"\n'
            )
        env = dict(os.environ, RUNTIME=self.repo)
        out = subprocess.run(["bash", path, old, new], capture_output=True, text=True, env=env)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip()

    def test_a_twin_commit_is_proved_by_the_main_commit_with_the_same_tree(self):
        # A relay-pushed branch leaves a commit with the same content as a commit main carries
        # and a sha main never had.  That commit is not an ancestor of main.
        self.write("keep.txt", "changed\n")
        main_head = self.commit("the change on main")
        tree = git(self.repo, "rev-parse", main_head + "^{tree}").strip()
        parent = git(self.repo, "rev-parse", main_head + "^").strip()
        twin = git(
            self.repo,
            "-c",
            "user.name=Twin",
            "-c",
            "user.email=twin@example.com",
            "commit-tree",
            tree,
            "-p",
            parent,
            "-m",
            "the same content, a new sha",
        ).strip()
        self.assertNotEqual(twin, main_head)
        subprocess.run(["git", "-C", self.repo, "merge-base", "--is-ancestor", twin, main_head])
        self.assertEqual(self.proof(twin, main_head), main_head)

    def test_a_squash_merged_head_is_proved_by_the_content_main_carries(self):
        # The pull request head is not on main, and its content reached main by a squash.
        git(self.repo, "checkout", "-q", "-b", "pr")
        self.write("keep.txt", "from the pull request\n")
        head = self.commit("the pull request head")
        git(self.repo, "checkout", "-q", "main")
        self.write("keep.txt", "from the pull request\n")
        squashed = self.commit("the squashed pull request (#1)")
        self.assertNotEqual(head, squashed)
        self.assertEqual(self.proof(head, squashed), squashed)

    def test_content_main_never_got_is_not_proved(self):
        # A pull request that was closed unmerged: main never carried its content.
        git(self.repo, "checkout", "-q", "-b", "pr")
        self.write("keep.txt", "never merged\n")
        head = self.commit("a closed pull request")
        git(self.repo, "checkout", "-q", "main")
        main_head = git(self.repo, "rev-parse", "HEAD").strip()
        self.assertEqual(self.proof(head, main_head), "")


    def test_a_changed_path_with_a_space_is_one_pathspec(self):
        # A filename with a space must be one pathspec.  Split, the path is never compared and
        # the proof passes for content main does not carry.
        git(self.repo, "checkout", "-q", "-b", "pr")
        self.write("a file.txt", "from the pull request\n")
        head = self.commit("the pull request head")
        git(self.repo, "checkout", "-q", "main")
        self.write("a file.txt", "something else\n")
        main_head = self.commit("main carries other content")
        self.assertEqual(self.proof(head, main_head), "")

    def test_a_changed_path_with_a_space_that_main_carries_is_proved(self):
        git(self.repo, "checkout", "-q", "-b", "pr")
        self.write("a file.txt", "from the pull request\n")
        head = self.commit("the pull request head")
        git(self.repo, "checkout", "-q", "main")
        self.write("a file.txt", "from the pull request\n")
        main_head = self.commit("main carries the same content")
        self.assertEqual(self.proof(head, main_head), main_head)

    def test_content_main_reverted_is_not_proved(self):
        # The twin of a commit main once carried is in main's history and is not in main.
        self.write("keep.txt", "changed\n")
        carried = self.commit("the change main carried")
        tree = git(self.repo, "rev-parse", carried + "^{tree}").strip()
        parent = git(self.repo, "rev-parse", carried + "^").strip()
        twin = git(
            self.repo,
            "-c",
            "user.name=Twin",
            "-c",
            "user.email=twin@example.com",
            "commit-tree",
            tree,
            "-p",
            parent,
            "-m",
            "the same content, a new sha",
        ).strip()
        self.write("keep.txt", "base\n")
        reverted = self.commit("the revert")
        self.assertEqual(self.proof(twin, reverted), "")


if __name__ == "__main__":
    unittest.main()
