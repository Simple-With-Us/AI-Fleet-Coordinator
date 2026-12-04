"""File content is not scanned.  A regenerated package-lock.json (public npm integrity hashes) and a
file carrying a token-shaped string must pass the file verbs; non-file text is still checked."""

import base64
import json
import os
import subprocess
import sys
import unittest

try:
    from . import test_file_patch as _fp
    from . import test_workflow_verbs as _wv
    from .test_file_patch import blob
    from .test_workflow_verbs import REPO, SHA, Client, Multi, Policy, svc
except ImportError:
    import test_file_patch as _fp
    import test_workflow_verbs as _wv
    from test_file_patch import blob
    from test_workflow_verbs import REPO, SHA, Client, Multi, Policy, svc
from git_relay import secret_scan
from git_relay.reviewed_fixtures import unreviewed_file_secret
from git_relay.workflow_verbs import Refused, WorkflowVerbs

# The SRI hashes npm writes; base64, 88 chars, mixed case.  The previous scanner called them a
# Zulip-shaped API key.
SRI = "sha512-" + base64.b64encode(bytes((i * 37 + 11) % 256 for i in range(64))).decode()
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
            env={**os.environ, "PYTHONPATH": os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))},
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
        import hashlib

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


DENO = json.dumps({"version": "4", "npm": {"x@1.0.0": {"integrity": SRI}}}, indent=2)
# Multi() binds the bearer "opaque": that exact value is a loaded credential.
LOADED = "opaque"


class EveryVerb(unittest.TestCase):
    def setUp(self):
        self._saved = secret_scan.FILE_CONTENT_SCAN_ENABLED
        secret_scan.FILE_CONTENT_SCAN_ENABLED = False

    def tearDown(self):
        secret_scan.FILE_CONTENT_SCAN_ENABLED = self._saved

    def test_files_put_carries_a_lockfile_and_a_deno_lock(self):
        for text in (LOCK, DENO):
            c = _wv.Tests("test_wf_files_put_refusals")._git_data_client()
            files = [{"path": "docs/lock", "content_b64": base64.b64encode(text.encode()).decode()}]
            out = Multi(c).run(
                "wf_files_put",
                {
                    "repo": REPO,
                    "branch": "feat/x",
                    "message": "m",
                    "expected_head_sha": SHA,
                    "files": files,
                },
            )
            self.assertEqual(out["files"], 1)

    def test_file_put_carries_a_lockfile_and_a_deno_lock(self):
        for text in (LOCK, DENO):
            s, _ = svc(
                {"default_branch": "main"},
                {"name": "wise/x"},
                {"commit": {"sha": "c" * 40}, "content": {"path": "docs/a.md"}},
            )
            out = s.run(
                "wf_file_put",
                {
                    "repo": REPO,
                    "path": "docs/a.md",
                    "branch": "wise/x",
                    "message": "m",
                    "content_b64": base64.b64encode(text.encode()).decode(),
                },
            )
            self.assertEqual(out["commit"], "c" * 40)

    def test_file_patch_inserts_into_a_lockfile(self):
        for text in (LOCK, DENO):
            args, replies = _fp.PatchTests("setup_case").setup_case()
            raw = text.encode()
            insert = ',\n "y": {"integrity": "' + SRI + '"}'
            at = raw.rindex(b"}")
            result = raw[:at] + insert.encode() + raw[at:]
            args["base_blob_sha"] = blob(raw)
            args["edits"] = [{"start": at, "end": at, "text": insert}]
            replies[3]["sha"] = blob(raw)
            replies[3]["content"] = base64.b64encode(raw).decode()
            replies[5]["tree"][0]["sha"] = blob(raw)
            replies[8]["sha"] = blob(result)
            out = Multi(Client(*replies)).run("wf_file_patch", args)
            self.assertEqual(out["commit"], "e" * 40)

    def test_file_patch_still_refuses_the_exact_loaded_value(self):
        args, replies = _fp.PatchTests("setup_case").setup_case()
        args["edits"][0]["text"] = "x " + LOADED
        c = Client(*replies)
        with self.assertRaises(Refused):
            Multi(c).run("wf_file_patch", args)
        self.assertTrue(all(m == "GET" for m, *_ in c.calls))

    def test_the_exact_loaded_value_still_refuses_in_file_text(self):
        bad = "line one\n" + LOADED + "\n"
        c = _wv.Tests("test_wf_files_put_refusals")._git_data_client()
        with self.assertRaises(Refused):
            Multi(c).run(
                "wf_files_put",
                {
                    "repo": REPO,
                    "branch": "feat/x",
                    "message": "m",
                    "expected_head_sha": SHA,
                    "files": [
                        {"path": "a", "content_b64": base64.b64encode(bad.encode()).decode()}
                    ],
                },
            )
        s, _ = svc({"default_branch": "main"})
        with self.assertRaises(Refused):
            s.run(
                "wf_file_put",
                {
                    "repo": REPO,
                    "path": "a.md",
                    "branch": "wise/x",
                    "message": "m",
                    "content_b64": base64.b64encode(bad.encode()).decode(),
                },
            )
        for action, args in (
            ("wf_git_blob_create", {"text": bad}),
            ("wf_git_blob_create", {"content_b64": base64.b64encode(bad.encode()).decode()}),
            (
                "wf_git_tree_create",
                {"base_tree": SHA, "files": [{"path": "a", "text": bad, "mode": "100644"}]},
            ),
        ):
            s, _ = svc({"sha": "b" * 40, "truncated": False, "tree": []})
            with self.assertRaises(Refused, msg=action):
                s.run(action, {"repo": REPO, **args})

    def test_release_asset_content_is_not_scanned(self):
        from git_relay.workflow_verbs import _scan_asset_bytes

        _scan_asset_bytes(LOCK.encode())
        _scan_asset_bytes(TOKENISH.encode())

    def test_release_asset_upload_still_refuses_the_exact_loaded_value(self):
        content = base64.b64encode(("x " + LOADED).encode()).decode()
        for action in ("wf_release_asset_upload", "wf_release_asset_upload_binary"):
            c = Client()
            with self.assertRaises(Refused, msg=action):
                Multi(c).run(
                    action,
                    {"repo": REPO, "release_id": 1, "name": "a.txt", "content_b64": content},
                )
            self.assertEqual(c.calls, [])

    def test_file_patch_is_routed_as_a_file_action(self):
        from git_relay import server

        self.assertIn("wf_file_patch", server.FILE_PATCH_REQUEST_ACTIONS)
        secret_scan.scan_args({"edits": [{"text": TOKENISH}]}, _file_action=True)


if __name__ == "__main__":
    unittest.main()
