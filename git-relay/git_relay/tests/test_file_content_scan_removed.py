"""File content is not scanned.  A regenerated package-lock.json (public npm integrity hashes) and a
file carrying a token-shaped string must pass the file verbs; non-file text is still checked."""

import base64
import hashlib
import json
import subprocess
import sys
import unittest

try:
    from .test_workflow_verbs import REPO, SHA, Client, Policy
except ImportError:
    from test_workflow_verbs import REPO, SHA, Client, Policy
from git_relay import secret_scan
from git_relay.reviewed_fixtures import unreviewed_file_secret
from git_relay.workflow_verbs import WorkflowVerbs

# The SRI hashes npm writes; base64, 88 chars, mixed case.  The previous scanner called them a
# Zulip-shaped API key.
SRI = "sha512-" + base64.b64encode(hashlib.sha512(b"npm tarball").digest()).decode()
LOCK = json.dumps(
    {"packages": {"node_modules/x": {"version": "1.0.0", "integrity": SRI}}}, indent=2
)
TOKENISH = "ghp_" + "A1b2C3d4" * 5  # file content, not scanned


class FileContentScanRemoved(unittest.TestCase):
    def setUp(self):
        self._saved = secret_scan.FILE_CONTENT_SCAN_ENABLED
        secret_scan.FILE_CONTENT_SCAN_ENABLED = False

    def tearDown(self):
        secret_scan.FILE_CONTENT_SCAN_ENABLED = self._saved

    def test_production_default_is_off(self):
        out = subprocess.run(
            [
                sys.executable,
                "-c",
                "from git_relay import secret_scan as s; print(s.FILE_CONTENT_SCAN_ENABLED)",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(out.stdout.strip(), "False", out.stderr)

    def test_file_gate_admits_a_lockfile_and_token_shapes(self):
        for text in (LOCK, TOKENISH):
            self.assertIsNone(unreviewed_file_secret(REPO, "package-lock.json", text.encode()))

    def test_request_scan_skips_file_content_only_on_file_actions(self):
        secret_scan.scan_args({"files": [{"path": "p", "text": LOCK}]}, _file_action=True)
        secret_scan.scan_args({"text": TOKENISH}, _file_action=True)
        secret_scan.scan_args({"content_b64": TOKENISH}, _file_action=True)
        with self.assertRaises(secret_scan.SecretInputError):
            secret_scan.scan_args({"message": TOKENISH}, _file_action=True)
        with self.assertRaises(secret_scan.SecretInputError):
            secret_scan.scan_args({"text": TOKENISH})  # not a file action

    def test_tree_create_carries_a_lockfile(self):
        a = "wf_git_tree_create"
        c = Client({"sha": "b" * 40, "truncated": False, "tree": []})
        out = WorkflowVerbs(c, Policy(), "swu-wise", "own", "swu-wise", a, REPO).run(
            a,
            {
                "repo": REPO,
                "base_tree": SHA,
                "files": [{"path": "package-lock.json", "text": LOCK, "mode": "100644"}],
            },
        )
        self.assertEqual(out["tree"]["files"], 1)

    def test_blob_create_carries_token_shaped_text_and_bytes(self):
        a = "wf_git_blob_create"
        for args, raw in (
            ({"text": TOKENISH}, TOKENISH.encode()),
            ({"content_b64": base64.b64encode(TOKENISH.encode()).decode()}, TOKENISH.encode()),
        ):
            sha = hashlib.sha1(
                b"blob " + str(len(raw)).encode() + b"\0" + raw, usedforsecurity=False
            ).hexdigest()
            c = Client({"sha": sha})
            out = WorkflowVerbs(c, Policy(), "swu-wise", "own", "swu-wise", a, REPO).run(
                a, {"repo": REPO, **args}
            )
            self.assertEqual(out["blob"]["sha"], sha)


if __name__ == "__main__":
    unittest.main()
