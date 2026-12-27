import base64
import hashlib
import unittest

try:
    from .test_workflow_verbs import REPO, SHA, Client, Policy
except ImportError:
    from test_workflow_verbs import REPO, SHA, Client, Policy
from git_relay.workflow_verbs import MAX_REF_BLOB_RAW, Refused, WorkflowVerbs

TREE = {"sha": "b" * 40, "truncated": False, "tree": []}


def sha_of(raw):
    return hashlib.sha1(
        b"blob " + str(len(raw)).encode() + b"\0" + raw, usedforsecurity=False
    ).hexdigest()


class BinaryBlob(unittest.TestCase):
    def handle(self, c, a):
        return WorkflowVerbs(c, Policy(), "swu-wise", "own", "swu-wise", a, REPO)

    def test_binary_blob_is_created_and_receipt_verified(self):
        a = "wf_git_blob_create"
        raw = b"\x89PNG\r\n\x1a\n\x00\x00\xff\xfe"
        c = Client({"sha": sha_of(raw)})
        out = self.handle(c, a).run(
            a, {"repo": REPO, "content_b64": base64.b64encode(raw).decode()}
        )
        self.assertEqual(out, {"blob": {"sha": sha_of(raw), "size": len(raw)}})
        self.assertEqual(c.calls[0][1], f"/repos/{REPO}/git/blobs")
        self.assertEqual(c.calls[0][2]["encoding"], "base64")

    def test_binary_blob_accepts_allow_large_text_flag(self):
        a = "wf_git_blob_create"
        raw = b"\x89PNG\r\n\x1a\n\x00\x00\xff\xfe"
        for flag in (True, False):
            c = Client({"sha": sha_of(raw)})
            out = self.handle(c, a).run(
                a,
                {
                    "repo": REPO,
                    "content_b64": base64.b64encode(raw).decode(),
                    "allow_large_text": flag,
                },
            )
            self.assertEqual(out, {"blob": {"sha": sha_of(raw), "size": len(raw)}})
        c = Client({"sha": sha_of(raw)})
        with self.assertRaises(Refused):
            self.handle(c, a).run(
                a,
                {
                    "repo": REPO,
                    "content_b64": base64.b64encode(raw).decode(),
                    "allow_large_text": "yes",
                },
            )

    def test_binary_blob_refusals(self):
        a = "wf_git_blob_create"
        good = base64.b64encode(b"\x00\x01").decode()
        for args in [
            {"repo": REPO, "content_b64": "not base64!!"},
            {"repo": REPO, "content_b64": good, "text": "hi"},
            {
                "repo": REPO,
                "content_b64": base64.b64encode(b"\x00" * (MAX_REF_BLOB_RAW + 1)).decode(),
            },
            {"repo": REPO, "content_b64": base64.b64encode(b"\xff\x00ghp_" + b"a" * 36).decode()},
            {
                "repo": REPO,
                "content_b64": base64.b64encode(
                    b"\xff\x00Authorization: Bearer " + b"a1" * 12
                ).decode(),
            },
        ]:
            c = Client({"sha": "0" * 40})
            with self.assertRaises(Refused):
                self.handle(c, a).run(a, args)
            self.assertEqual(c.calls, [])

    def test_receipt_mismatch_is_refused(self):
        a = "wf_git_blob_create"
        from git_relay.github_client import RelayGitHubError

        with self.assertRaises(RelayGitHubError):
            self.handle(Client({"sha": "0" * 40}), a).run(
                a, {"repo": REPO, "content_b64": base64.b64encode(b"\x00").decode()}
            )


class Modes(unittest.TestCase):
    def handle(self, c, a):
        return WorkflowVerbs(c, Policy(), "swu-wise", "own", "swu-wise", a, REPO)

    def run_tree(self, files, client=None):
        a = "wf_git_tree_create"
        c = client or Client(TREE)
        out = self.handle(c, a).run(a, {"repo": REPO, "base_tree": SHA, "files": files})
        return out, c

    def test_symlink_entry_is_carried(self):
        out, c = self.run_tree([{"path": "link", "text": "docs/readme.md", "mode": "120000"}])
        self.assertEqual(out["tree"]["files"], 1)
        self.assertEqual(
            c.calls[0][2]["tree"],
            [{"path": "link", "content": "docs/readme.md", "mode": "120000", "type": "blob"}],
        )

    def test_symlink_targets_that_escape_or_are_unsafe_are_refused(self):
        for target in [
            "/etc/passwd",
            "../x",
            "a/../../x",
            "a//b",
            "a/",
            "",
            "a\nb",
            "a\\b",
            "ghp_" + "a" * 36,
        ]:
            c = Client(TREE)
            with self.assertRaises(Refused):
                self.run_tree([{"path": "link", "text": target, "mode": "120000"}], c)
            self.assertEqual(c.calls, [])

    def test_symlink_by_sha_is_refused(self):
        with self.assertRaises(Refused):
            self.run_tree([{"path": "link", "sha": "a" * 40, "mode": "120000"}], Client())

    def test_submodule_gitlink_is_carried(self):
        out, c = self.run_tree([{"path": "vendor/lib", "mode": "160000", "commit_sha": "c" * 40}])
        self.assertEqual(out["tree"]["files"], 1)
        self.assertEqual(
            c.calls[0][2]["tree"],
            [{"path": "vendor/lib", "mode": "160000", "type": "commit", "sha": "c" * 40}],
        )

    def test_submodule_deletion_is_typed_commit(self):
        out, c = self.run_tree([{"path": "vendor/lib", "mode": "160000", "delete": True}])
        self.assertEqual(
            c.calls[0][2]["tree"],
            [{"path": "vendor/lib", "mode": "160000", "type": "commit", "sha": None}],
        )

    def test_submodule_shape_refusals(self):
        for entry in [
            {"path": "m", "mode": "160000"},
            {"path": "m", "mode": "160000", "commit_sha": "zz"},
            {"path": "m", "mode": "160000", "commit_sha": "c" * 40, "text": "x"},
            {"path": "m", "mode": "160000", "commit_sha": "c" * 40, "sha": "d" * 40},
            {"path": "m", "mode": "100644", "text": "x", "commit_sha": "c" * 40},
            {"path": "m", "mode": "160000", "commit_sha": "c" * 40, "delete": True},
        ]:
            c = Client(TREE)
            with self.assertRaises(Refused):
                self.run_tree([entry], c)
            self.assertEqual(c.calls, [])

    def test_submodule_at_a_workflow_path_keeps_the_workflow_gate(self):
        with self.assertRaises(Refused):
            self.run_tree(
                [{"path": ".github/workflows/x", "mode": "160000", "commit_sha": "c" * 40}]
            )


if __name__ == "__main__":
    unittest.main()
