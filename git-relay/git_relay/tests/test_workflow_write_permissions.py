import base64
import unittest

from git_relay.workflow_verbs import (
    TOO_LARGE_TO_VERIFY,
    CeilingDenied,
    Refused,
    WorkflowVerbs,
)

from .test_workflow_verbs import CEILING, REPO, SHA, Client, Minter, Policy


class WorkflowPermissions(unittest.TestCase):
    def full_args(self, action, args):
        full = {"repo": REPO, "branch": "wise/test", "message": "workflow", **args}
        if action in ("wf_file_delete", "wf_file_rename"):
            full.setdefault("prior_sha", SHA)
        if action in ("wf_files_put", "wf_file_rename"):
            full.setdefault("expected_head_sha", SHA)
        if action == "wf_file_put":
            full.setdefault("content_b64", "eA==")
        if action == "wf_files_put":
            full["files"] = [{"content_b64": "eA==", **f} for f in full["files"]]
        return full

    def handle(self, action, args, ceiling=None):
        minter = Minter()
        handle = WorkflowVerbs.for_action(
            Client(),
            Policy(ceiling or {**CEILING, "workflows": "write"}),
            minter,
            "swu-wise",
            action,
            REPO,
            args=self.full_args(action, args),
        )
        return handle, minter

    def test_workflow_edits_mint_workflow_scope(self):
        for action, args in [
            ("wf_file_put", {"path": ".github/workflows/ci.yml"}),
            ("wf_file_delete", {"path": ".github/workflows/ci.yml"}),
            (
                "wf_file_rename",
                {"source_path": "docs/ci.yml", "destination_path": ".github/workflows/ci.yml"},
            ),
            ("wf_files_put", {"files": [{"path": ".github/workflows/ci.yml"}]}),
        ]:
            handle, minter = self.handle(action, args)
            self.assertEqual(
                minter.calls[0][2], {"contents": "write", "metadata": "read", "workflows": "write"}
            )
            self.assertFalse(handle._write_path_denied(".github/workflows/ci.yml"))

    def test_ordinary_write_does_not_mint_workflows(self):
        handle, minter = self.handle("wf_files_put", {"files": [{"path": "docs/ci.yml"}]})
        self.assertNotIn("workflows", minter.calls[0][2])
        self.assertTrue(handle._write_path_denied(".github/workflows/ci.yml"))

    def test_ceiling_missing_fails_before_mint(self):
        minter = Minter()
        with self.assertRaises(CeilingDenied):
            WorkflowVerbs.for_action(
                Client(),
                Policy(CEILING),
                minter,
                "swu-wise",
                "wf_files_put",
                REPO,
                args=self.full_args(
                    "wf_files_put", {"files": [{"path": ".github/workflows/ci.yml"}]}
                ),
            )
        self.assertEqual(minter.calls, [])

    def test_parent_dirs_still_refused_with_permission(self):
        handle, _ = self.handle("wf_file_delete", {"path": ".github/workflows/ci.yml"})
        for p in [".github", ".github/workflows"]:
            self.assertTrue(handle._write_path_denied(p))

    def test_shape_accepts_workflow_without_mint(self):
        WorkflowVerbs.check_shape(
            "wf_files_put",
            {
                "repo": REPO,
                "branch": "wise/test",
                "message": "workflow",
                "expected_head_sha": SHA,
                "files": [
                    {
                        "path": ".github/workflows/release.yml",
                        "content_b64": base64.b64encode(b"name: release").decode(),
                    }
                ],
            },
            REPO,
        )

    def test_default_branch_still_refused(self):
        handle, _ = self.handle("wf_file_put", {"path": ".github/workflows/ci.yml"})
        handle.client = Client({"default_branch": "main"})
        with self.assertRaises(Refused):
            handle.run(
                "wf_file_put",
                {
                    "repo": REPO,
                    "branch": "main",
                    "message": "m",
                    "path": ".github/workflows/ci.yml",
                    "content_b64": "eA==",
                },
            )

    def test_secret_scan_still_refuses(self):
        handle, _ = self.handle("wf_file_put", {"path": ".github/workflows/ci.yml"})
        with self.assertRaises(Refused):
            handle.run(
                "wf_file_put",
                {
                    "repo": REPO,
                    "branch": "wise/test",
                    "message": "m",
                    "path": ".github/workflows/ci.yml",
                    "content_b64": base64.b64encode(("ghp_" + "A" * 40).encode()).decode(),
                },
            )

    def test_invalid_shape_secret_or_large_list_never_mints(self):
        for args in (
            [1],
            {"repo": REPO, "files": [{}] * 21},
            self.full_args(
                "wf_file_put",
                {
                    "path": ".github/workflows/x.yml",
                    "content_b64": base64.b64encode(("ghp_" + "A" * 40).encode()).decode(),
                },
            ),
        ):
            action = "wf_files_put" if isinstance(args, dict) and "files" in args else "wf_file_put"
            minter = Minter()
            with self.assertRaises(Refused):
                WorkflowVerbs.for_action(
                    Client(),
                    Policy({**CEILING, "workflows": "write"}),
                    minter,
                    "swu-wise",
                    action,
                    REPO,
                    args=args,
                )
            self.assertEqual(minter.calls, [])

    def test_denied_ceiling_precedes_expensive_secret_shape_scan(self):
        from unittest.mock import patch

        args = self.full_args(
            "wf_file_put", {"path": ".github/workflows/x.yml", "content_b64": "!!!"}
        )
        with patch.object(WorkflowVerbs, "check_shape") as scan:
            with self.assertRaises(CeilingDenied):
                WorkflowVerbs.for_action(
                    Client(), Policy(CEILING), Minter(), "swu-wise", "wf_file_put", REPO, args=args
                )
            scan.assert_not_called()

    def test_preauthorized_dispatch_reuses_gateway_shape_validation(self):
        from unittest.mock import patch

        args = self.full_args("wf_file_put", {"path": ".github/workflows/x.yml"})
        with patch.object(WorkflowVerbs, "check_shape") as scan:
            WorkflowVerbs.for_action(
                Client(),
                Policy({**CEILING, "workflows": "write"}),
                Minter(),
                "swu-wise",
                "wf_file_put",
                REPO,
                args=args,
                preauthorized=True,
            )
            scan.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class WorkflowPrElevation(unittest.TestCase):
    MERGE = {"repo": REPO, "number": 7, "method": "squash", "expected_head_sha": SHA}

    def run_merge(self, files, ceiling, action="wf_merge_guarded"):
        minter = Minter()
        if action == "wf_merge_guarded":
            client = Client(files, {"merged": True, "sha": "b" * 40})
        else:
            pr = {"head": {"sha": SHA}, "base": {"ref": "main", "sha": "b" * 40}}
            client = Client(
                pr,
                {"object": {"sha": "b" * 40}},
                {"files": files},
                {"object": {"sha": "b" * 40}},
                {"message": "ok"},
            )
        args = (
            self.MERGE
            if action == "wf_merge_guarded"
            else {"repo": REPO, "number": 7, "expected_head_sha": SHA}
        )
        handle = WorkflowVerbs.for_action(
            client, Policy(ceiling), minter, "swu-wise", action, REPO, args=args
        )
        handle.run(action, args)
        return client, minter

    def test_workflow_pr_mints_second_token_with_workflows(self):
        for action in ("wf_merge_guarded", "wf_update_branch"):
            client, minter = self.run_merge(
                [{"filename": "docs/a.md"}, {"filename": ".github/workflows/ci.yml"}],
                {**CEILING, "workflows": "write"},
                action,
            )
            self.assertEqual(len(minter.calls), 2, action)
            self.assertEqual(minter.calls[1][2].get("workflows"), "write")
            self.assertNotIn("workflows", minter.calls[0][2])
            self.assertEqual(client.calls[-2][0], "GET")
            self.assertEqual(client.calls[-1][0], "PUT")
            if action == "wf_update_branch":
                self.assertIn(f"/compare/{SHA}...{'b' * 40}", client.calls[2][1])

    def test_ordinary_pr_does_not_elevate(self):
        # Merge stays least-permission on a clean file list; update-branch always
        # elevates because the provider endpoint cannot fence the base tip.
        _, minter = self.run_merge(
            [{"filename": "docs/a.md"}], {**CEILING, "workflows": "write"}, "wf_merge_guarded"
        )
        self.assertEqual(len(minter.calls), 1)
        self.assertNotIn("workflows", minter.calls[0][2])
        _, minter = self.run_merge(
            [{"filename": "docs/a.md"}], {**CEILING, "workflows": "write"}, "wf_update_branch"
        )
        self.assertEqual(len(minter.calls), 2)
        self.assertNotIn("workflows", minter.calls[0][2])
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_renamed_out_of_workflows_elevates(self):
        _, minter = self.run_merge(
            [{"filename": "docs/ci.yml", "previous_filename": ".github/workflows/ci.yml"}],
            {**CEILING, "workflows": "write"},
        )
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_ceiling_without_workflows_still_refused_before_write(self):
        minter = Minter()
        client = Client([{"filename": ".github/workflows/ci.yml"}])
        handle = WorkflowVerbs.for_action(
            client, Policy(CEILING), minter, "swu-wise", "wf_merge_guarded", REPO, args=self.MERGE
        )
        with self.assertRaises(CeilingDenied):
            handle.run("wf_merge_guarded", self.MERGE)
        self.assertEqual([c[0] for c in client.calls], ["GET"])
        self.assertEqual(len(minter.calls), 1)

    def test_preread_failure_blocks_write(self):
        from git_relay.github_client import RelayGitHubError
        from git_relay.server import PreReadUnavailable

        class Boom(Client):
            def _call(self, method, path, *a, **k):
                self.calls.append((method, path))
                raise RelayGitHubError(503, "down")

        minter, client = Minter(), Boom()
        handle = WorkflowVerbs.for_action(
            client, Policy(CEILING), minter, "swu-wise", "wf_merge_guarded", REPO, args=self.MERGE
        )
        with self.assertRaises(PreReadUnavailable):
            handle.run("wf_merge_guarded", self.MERGE)
        self.assertEqual([c[0] for c in client.calls], ["GET"])

    def test_update_branch_refuses_moved_head_before_any_mint_or_write(self):
        minter = Minter()
        client = Client({"head": {"sha": "c" * 40}, "base": {"ref": "main", "sha": "b" * 40}})
        args = {"repo": REPO, "number": 7, "expected_head_sha": SHA}
        handle = WorkflowVerbs.for_action(
            client,
            Policy({**CEILING, "workflows": "write"}),
            minter,
            "swu-wise",
            "wf_update_branch",
            REPO,
            args=args,
        )
        with self.assertRaises(Refused):
            handle.run("wf_update_branch", args)
        self.assertEqual([c[0] for c in client.calls], ["GET"])
        self.assertEqual(len(minter.calls), 1)

    def update_branch(self, files, ceiling=None):
        minter = Minter()
        client = Client(
            {"head": {"sha": SHA}, "base": {"ref": "release/2026 nov", "sha": "b" * 40}},
            {"object": {"sha": "b" * 40}},
            {"files": files},
            {"object": {"sha": "b" * 40}},
            {"message": "ok"},
        )
        args = {"repo": REPO, "number": 7, "expected_head_sha": SHA}
        handle = WorkflowVerbs.for_action(
            client,
            Policy(ceiling or {**CEILING, "workflows": "write"}),
            minter,
            "swu-wise",
            "wf_update_branch",
            REPO,
            args=args,
        )
        return client, minter, handle, args

    def test_update_branch_large_compare_is_one_read_and_elevates(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(150)]
        files[120] = {"filename": ".github/workflows/ci.yml"}
        client, minter, handle, args = self.update_branch(files)
        handle.run("wf_update_branch", args)
        self.assertEqual(len([c for c in client.calls if "/compare/" in c[1]]), 1)
        self.assertNotIn("per_page", client.calls[2][1])
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")
        self.assertEqual(client.calls[-1][0], "PUT")

    def test_update_branch_exactly_100_files_is_one_read_no_loop(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(100)]
        client, minter, handle, args = self.update_branch(files)
        handle.run("wf_update_branch", args)
        self.assertEqual(len(client.calls), 5)
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def update_branch_trees(self, files, head_rows=(), base_rows=(), base_sha="b" * 40):
        minter = Minter()
        pr = {"head": {"sha": SHA}, "base": {"ref": "main", "sha": base_sha}}
        compare = {"files": files}
        head_tree = {
            "sha": "c" * 40,
            "truncated": False,
            "tree": [
                {"type": "blob", "path": "src/a.py", "sha": "1" * 40, "mode": "100644"},
                *head_rows,
            ],
        }
        base_tree = {
            "sha": "d" * 40,
            "truncated": False,
            "tree": [
                {"type": "blob", "path": "src/a.py", "sha": "1" * 40, "mode": "100644"},
                *base_rows,
            ],
        }
        head_commit = {"sha": SHA, "tree": {"sha": "c" * 40}}
        base_commit = {"sha": "b" * 40, "tree": {"sha": "d" * 40}}
        client = Client(
            pr,
            {"object": {"sha": "b" * 40}},
            compare,
            head_commit,
            head_tree,
            base_commit,
            base_tree,
            {"object": {"sha": "b" * 40}},
            {"message": "ok"},
        )
        args = {"repo": REPO, "number": 7, "expected_head_sha": SHA}
        handle = WorkflowVerbs.for_action(
            client,
            Policy({**CEILING, "workflows": "write"}),
            minter,
            "swu-wise",
            "wf_update_branch",
            REPO,
            args=args,
        )
        return client, minter, handle, args

    def test_update_branch_300_files_without_workflow_verified_via_trees(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        client, minter, handle, args = self.update_branch_trees(files)
        handle.run("wf_update_branch", args)
        tree_calls = [c for c in client.calls if "/git/trees/" in c[1]]
        self.assertEqual(len(tree_calls), 2)
        self.assertIn("recursive=1", tree_calls[0][1])
        self.assertEqual(client.calls[-1][0], "PUT")
        self.assertEqual(len(minter.calls), 2)
        self.assertNotIn("workflows", minter.calls[0][2])
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_update_branch_trees_fallback_detects_added_workflow_file(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        added = {
            "type": "blob",
            "path": ".github/workflows/ci.yml",
            "sha": "2" * 40,
            "mode": "100644",
        }
        client, minter, handle, args = self.update_branch_trees(files, head_rows=[added])
        handle.run("wf_update_branch", args)
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")
        self.assertEqual(client.calls[-1][0], "PUT")

    def test_update_branch_trees_fallback_detects_removed_workflow_file(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        removed = {
            "type": "blob",
            "path": ".github/workflows/old.yml",
            "sha": "3" * 40,
            "mode": "100644",
        }
        client, minter, handle, args = self.update_branch_trees(files, base_rows=[removed])
        handle.run("wf_update_branch", args)
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_update_branch_trees_fallback_detects_changed_workflow_blob(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        head_row = {
            "type": "blob",
            "path": ".github/workflows/ci.yml",
            "sha": "2" * 40,
            "mode": "100644",
        }
        base_row = {
            "type": "blob",
            "path": ".github/workflows/ci.yml",
            "sha": "3" * 40,
            "mode": "100644",
        }
        client, minter, handle, args = self.update_branch_trees(
            files, head_rows=[head_row], base_rows=[base_row]
        )
        handle.run("wf_update_branch", args)
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_update_branch_trees_fallback_refuses_truncated_tree(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        client, minter, handle, args = self.update_branch_trees(files)
        client.replies[4] = {"sha": "c" * 40, "truncated": True, "tree": []}
        with self.assertRaises(Refused):
            handle.run("wf_update_branch", args)
        self.assertNotIn("PUT", [c[0] for c in client.calls])
        self.assertEqual(len(minter.calls), 1)

    def test_update_branch_trees_fallback_refuses_missing_base_sha(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        client, minter, handle, args = self.update_branch_trees(files, base_sha="main")
        with self.assertRaises(Refused):
            handle.run("wf_update_branch", args)
        self.assertNotIn("PUT", [c[0] for c in client.calls])

    def test_update_branch_trees_fallback_refuses_malformed_workflow_row(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        bad = {"type": "blob", "path": ".github/workflows/ci.yml", "sha": None, "mode": "100644"}
        client, minter, handle, args = self.update_branch_trees(files, head_rows=[bad])
        with self.assertRaises(Refused):
            handle.run("wf_update_branch", args)
        self.assertNotIn("PUT", [c[0] for c in client.calls])

    def test_update_branch_trees_fallback_refuses_invalid_blob_sha(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        bad = {"type": "blob", "path": "src/b.py", "sha": "not-a-sha", "mode": "100644"}
        client, minter, handle, args = self.update_branch_trees(files, head_rows=[bad])
        with self.assertRaises(Refused):
            handle.run("wf_update_branch", args)
        self.assertNotIn("PUT", [c[0] for c in client.calls])

    def test_update_branch_trees_fallback_refuses_duplicate_path(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        dup = {"type": "blob", "path": "src/a.py", "sha": "9" * 40, "mode": "100644"}
        client, minter, handle, args = self.update_branch_trees(files, head_rows=[dup])
        with self.assertRaises(Refused):
            handle.run("wf_update_branch", args)
        self.assertNotIn("PUT", [c[0] for c in client.calls])

    def test_update_branch_trees_fallback_refuses_duplicate_tree_blob_path(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        dup = {"type": "tree", "path": "src/a.py", "sha": "9" * 40, "mode": "040000"}
        client, minter, handle, args = self.update_branch_trees(files, head_rows=[dup])
        with self.assertRaises(Refused):
            handle.run("wf_update_branch", args)
        self.assertNotIn("PUT", [c[0] for c in client.calls])

    def test_update_branch_trees_fallback_refuses_missing_tree_identity(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        client, minter, handle, args = self.update_branch_trees(files)
        del client.replies[4]["sha"]
        with self.assertRaises(Refused):
            handle.run("wf_update_branch", args)
        self.assertNotIn("PUT", [c[0] for c in client.calls])

    def test_update_branch_trees_fallback_detects_mode_only_workflow_change(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        head_row = {
            "type": "blob",
            "path": ".github/workflows/ci.yml",
            "sha": "2" * 40,
            "mode": "100755",
        }
        base_row = {
            "type": "blob",
            "path": ".github/workflows/ci.yml",
            "sha": "2" * 40,
            "mode": "100644",
        }
        client, minter, handle, args = self.update_branch_trees(
            files, head_rows=[head_row], base_rows=[base_row]
        )
        handle.run("wf_update_branch", args)
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_update_branch_trees_fallback_binds_tree_to_commit_root(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        client, minter, handle, args = self.update_branch_trees(files)
        client.replies[4]["sha"] = "e" * 40  # returned tree is not the commit's root
        with self.assertRaises(Refused):
            handle.run("wf_update_branch", args)
        self.assertNotIn("PUT", [c[0] for c in client.calls])

    def test_update_branch_trees_fallback_refuses_wrong_commit_identity(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        client, minter, handle, args = self.update_branch_trees(files)
        client.replies[3] = {"sha": "f" * 40, "tree": {"sha": "c" * 40}}
        with self.assertRaises(Refused):
            handle.run("wf_update_branch", args)
        self.assertNotIn("PUT", [c[0] for c in client.calls])

    def test_update_branch_trees_fallback_refuses_missing_commit_tree(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        client, minter, handle, args = self.update_branch_trees(files)
        client.replies[3] = {"sha": SHA, "message": "not a commit"}
        with self.assertRaises(Refused):
            handle.run("wf_update_branch", args)
        self.assertNotIn("PUT", [c[0] for c in client.calls])

    def test_update_branch_trees_fallback_accepts_git_paths_with_spaces(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        spaced = {
            "type": "blob",
            "path": "dir with spaces/f ile.py",
            "sha": "2" * 40,
            "mode": "100644",
        }
        spaced["path"] = "dir with spaces/f\u00e9le.py"
        client, minter, handle, args = self.update_branch_trees(files, head_rows=[spaced])
        handle.run("wf_update_branch", args)
        self.assertEqual(client.calls[-1][0], "PUT")
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_update_branch_trees_fallback_detects_workflow_gitlink_change(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        head_row = {
            "type": "commit",
            "path": ".github/workflows/sub",
            "sha": "2" * 40,
            "mode": "160000",
        }
        base_row = {
            "type": "commit",
            "path": ".github/workflows/sub",
            "sha": "3" * 40,
            "mode": "160000",
        }
        client, minter, handle, args = self.update_branch_trees(
            files, head_rows=[head_row], base_rows=[base_row]
        )
        handle.run("wf_update_branch", args)
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_update_branch_trees_fallback_detects_added_workflow_tree_entry(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        added = {"type": "tree", "path": ".github/workflows", "sha": "2" * 40, "mode": "040000"}
        client, minter, handle, args = self.update_branch_trees(files, head_rows=[added])
        handle.run("wf_update_branch", args)
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_update_branch_trees_fallback_refuses_bad_mode_type_pair(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        bad = {"type": "commit", "path": "src/sub", "sha": "2" * 40, "mode": "100644"}
        client, minter, handle, args = self.update_branch_trees(files, head_rows=[bad])
        with self.assertRaises(Refused):
            handle.run("wf_update_branch", args)
        self.assertNotIn("PUT", [c[0] for c in client.calls])

    def test_update_branch_refuses_when_base_tip_moved_after_proof(self):
        client, minter, handle, args = self.update_branch([{"filename": "docs/a.md"}])
        client.replies[3] = {"object": {"sha": "9" * 40}}
        with self.assertRaises(Refused):
            handle.run("wf_update_branch", args)
        self.assertNotIn("PUT", [c[0] for c in client.calls])
        self.assertEqual(len(minter.calls), 1)

    def test_update_branch_refuses_when_base_tip_object_is_not_a_dict(self):
        client, minter, handle, args = self.update_branch([{"filename": "docs/a.md"}])
        client.replies[3] = {"object": None}
        with self.assertRaises(Refused):
            handle.run("wf_update_branch", args)
        self.assertNotIn("PUT", [c[0] for c in client.calls])
        self.assertEqual(len(minter.calls), 1)

    def test_update_branch_non_list_compare_files_falls_back_to_trees(self):
        minter = Minter()
        pr = {"head": {"sha": SHA}, "base": {"ref": "main", "sha": "b" * 40}}
        tree = {
            "sha": "c" * 40,
            "truncated": False,
            "tree": [{"type": "blob", "path": "a.py", "sha": "1" * 40, "mode": "100644"}],
        }
        head_commit = {"sha": SHA, "tree": {"sha": "c" * 40}}
        base_commit = {"sha": "b" * 40, "tree": {"sha": "c" * 40}}
        client = Client(
            pr,
            {"object": {"sha": "b" * 40}},
            {"total_commits": 5, "files": {"shape": "malformed"}},
            head_commit,
            tree,
            base_commit,
            tree,
            {"object": {"sha": "b" * 40}},
            {"message": "ok"},
        )
        args = {"repo": REPO, "number": 7, "expected_head_sha": SHA}
        handle = WorkflowVerbs.for_action(
            client,
            Policy({**CEILING, "workflows": "write"}),
            minter,
            "swu-wise",
            "wf_update_branch",
            REPO,
            args=args,
        )
        handle.run("wf_update_branch", args)
        self.assertEqual(client.calls[-1][0], "PUT")
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_update_branch_ordinary_change_still_elevates_unfenced_base(self):
        client, minter, handle, args = self.update_branch([{"filename": "docs/a.md"}])
        handle.run("wf_update_branch", args)
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")
        self.assertEqual(client.calls[-1][0], "PUT")

    def test_update_branch_refuses_without_workflows_ceiling(self):
        client, minter, handle, args = self.update_branch(
            [{"filename": "docs/a.md"}], ceiling=CEILING
        )
        with self.assertRaises(CeilingDenied):
            handle.run("wf_update_branch", args)
        self.assertNotIn("PUT", [c[0] for c in client.calls])
        self.assertEqual(len(minter.calls), 1)

    def test_update_branch_compare_without_files_falls_back_to_trees(self):
        minter = Minter()
        pr = {"head": {"sha": SHA}, "base": {"ref": "main", "sha": "b" * 40}}
        tree = {
            "sha": "c" * 40,
            "truncated": False,
            "tree": [{"type": "blob", "path": "a.py", "sha": "1" * 40, "mode": "100644"}],
        }
        head_commit = {"sha": SHA, "tree": {"sha": "c" * 40}}
        base_commit = {"sha": "b" * 40, "tree": {"sha": "c" * 40}}
        client = Client(
            pr,
            {"object": {"sha": "b" * 40}},
            {"total_commits": 5},
            head_commit,
            tree,
            base_commit,
            tree,
            {"object": {"sha": "b" * 40}},
            {"message": "ok"},
        )
        args = {"repo": REPO, "number": 7, "expected_head_sha": SHA}
        handle = WorkflowVerbs.for_action(
            client,
            Policy({**CEILING, "workflows": "write"}),
            minter,
            "swu-wise",
            "wf_update_branch",
            REPO,
            args=args,
        )
        handle.run("wf_update_branch", args)
        self.assertEqual(client.calls[-1][0], "PUT")
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_update_branch_300_files_with_workflow_still_elevates(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        files[5] = {"filename": ".github/workflows/ci.yml"}
        client, minter, handle, args = self.update_branch(files)
        handle.run("wf_update_branch", args)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_update_branch_slashed_base_ref_keeps_slash(self):
        client, _, handle, args = self.update_branch([{"filename": "a"}])
        handle.run("wf_update_branch", args)
        self.assertIn(f"/compare/{SHA}...{'b' * 40}", client.calls[2][1])
        self.assertEqual(client.calls[1][1], client.calls[3][1])
        self.assertIn("/git/ref/heads/release/2026%20nov", client.calls[1][1])

    def test_oversized_compare_is_a_nonretryable_refusal_not_a_503(self):
        from git_relay.github_client import RelayGitHubError
        from git_relay.server import PreReadUnavailable

        class Big(Client):
            def _call(self, method, path, *a, **k):
                self.calls.append((method, path))
                if "/compare/" in path or "/git/trees/" in path:
                    raise RelayGitHubError(0, "too large", code="response_too_large")
                if "/git/ref/heads/" in path:
                    return {"object": {"sha": "b" * 40}}
                return {"head": {"sha": SHA}, "base": {"ref": "main", "sha": "b" * 40}}

        minter, client = Minter(), Big()
        args = {"repo": REPO, "number": 7, "expected_head_sha": SHA}
        handle = WorkflowVerbs.for_action(
            client,
            Policy({**CEILING, "workflows": "write"}),
            minter,
            "swu-wise",
            "wf_update_branch",
            REPO,
            args=args,
        )
        with self.assertRaises(Refused) as ctx:
            handle.run("wf_update_branch", args)
        self.assertNotIsInstance(ctx.exception, PreReadUnavailable)
        self.assertEqual(str(ctx.exception), TOO_LARGE_TO_VERIFY)
        self.assertNotIn("PUT", [c[0] for c in client.calls])
        self.assertEqual(len(minter.calls), 1)

    def test_oversized_compare_falls_back_to_trees_and_elevates(self):
        from git_relay.github_client import RelayGitHubError

        class Big(Client):
            def _call(self, method, path, *a, **k):
                self.calls.append((method, path))
                if "/compare/" in path:
                    raise RelayGitHubError(0, "too large", code="response_too_large")
                return self.replies.pop(0) if self.replies else {}

        pr = {"head": {"sha": SHA}, "base": {"ref": "main", "sha": "b" * 40}}
        head_tree = {
            "sha": "c" * 40,
            "truncated": False,
            "tree": [
                {"type": "blob", "path": "src/a.py", "sha": "1" * 40, "mode": "100644"},
                {
                    "type": "blob",
                    "path": ".github/workflows/ci.yml",
                    "sha": "2" * 40,
                    "mode": "100644",
                },
            ],
        }
        base_tree = {
            "sha": "d" * 40,
            "truncated": False,
            "tree": [{"type": "blob", "path": "src/a.py", "sha": "1" * 40, "mode": "100644"}],
        }
        head_commit = {"sha": SHA, "tree": {"sha": "c" * 40}}
        base_commit = {"sha": "b" * 40, "tree": {"sha": "d" * 40}}
        minter, client = (
            Minter(),
            Big(
                pr,
                {"object": {"sha": "b" * 40}},
                head_commit,
                head_tree,
                base_commit,
                base_tree,
                {"object": {"sha": "b" * 40}},
                {"message": "ok"},
            ),
        )
        args = {"repo": REPO, "number": 7, "expected_head_sha": SHA}
        handle = WorkflowVerbs.for_action(
            client,
            Policy({**CEILING, "workflows": "write"}),
            minter,
            "swu-wise",
            "wf_update_branch",
            REPO,
            args=args,
        )
        handle.run("wf_update_branch", args)
        self.assertEqual(len([c for c in client.calls if "/git/trees/" in c[1]]), 2)
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")
        self.assertEqual(client.calls[-1][0], "PUT")

    def test_oversized_compare_trees_prove_no_workflow_touch(self):
        from git_relay.github_client import RelayGitHubError

        class Big(Client):
            def _call(self, method, path, *a, **k):
                self.calls.append((method, path))
                if "/compare/" in path:
                    raise RelayGitHubError(0, "too large", code="response_too_large")
                return self.replies.pop(0) if self.replies else {}

        pr = {"head": {"sha": SHA}, "base": {"ref": "main", "sha": "b" * 40}}
        tree = {
            "sha": "c" * 40,
            "truncated": False,
            "tree": [{"type": "blob", "path": "a.py", "sha": "1" * 40, "mode": "100644"}],
        }
        head_commit = {"sha": SHA, "tree": {"sha": "c" * 40}}
        base_commit = {"sha": "b" * 40, "tree": {"sha": "c" * 40}}
        minter, client = (
            Minter(),
            Big(
                pr,
                {"object": {"sha": "b" * 40}},
                head_commit,
                tree,
                base_commit,
                tree,
                {"object": {"sha": "b" * 40}},
                {"message": "ok"},
            ),
        )
        args = {"repo": REPO, "number": 7, "expected_head_sha": SHA}
        handle = WorkflowVerbs.for_action(
            client,
            Policy({**CEILING, "workflows": "write"}),
            minter,
            "swu-wise",
            "wf_update_branch",
            REPO,
            args=args,
        )
        handle.run("wf_update_branch", args)
        self.assertEqual(client.calls[-1][0], "PUT")
        self.assertEqual(len(minter.calls), 2)
        self.assertNotIn("workflows", minter.calls[0][2])
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_transient_compare_failure_is_still_retryable_preread(self):
        from git_relay.github_client import RelayGitHubError
        from git_relay.server import PreReadUnavailable

        class Flaky(Client):
            def _call(self, method, path, *a, **k):
                self.calls.append((method, path))
                if "/compare/" in path:
                    raise RelayGitHubError(503, "down")
                if "/git/ref/heads/" in path:
                    return {"object": {"sha": "b" * 40}}
                return {"head": {"sha": SHA}, "base": {"ref": "main", "sha": "b" * 40}}

        client = Flaky()
        args = {"repo": REPO, "number": 7, "expected_head_sha": SHA}
        handle = WorkflowVerbs.for_action(
            client,
            Policy({**CEILING, "workflows": "write"}),
            Minter(),
            "swu-wise",
            "wf_update_branch",
            REPO,
            args=args,
        )
        with self.assertRaises(PreReadUnavailable):
            handle.run("wf_update_branch", args)


class WorkflowRefMoveElevation(unittest.TestCase):
    """wf_branch_update mints workflows:write only when the audited move touches the dir."""

    NEW = "e" * 40

    def args(self):
        return {"repo": REPO, "branch": "wise/x", "sha": self.NEW, "expected_sha": SHA}

    def receipt(self):
        return {"ref": "refs/heads/wise/x", "object": {"sha": self.NEW}}

    def run_move(self, replies, ceiling=None):
        minter = Minter()
        client = Client(
            {"default_branch": "main"},
            {"ref": "refs/heads/wise/x", "object": {"sha": SHA}},
            *replies,
        )
        handle = WorkflowVerbs.for_action(
            client,
            Policy(ceiling or {**CEILING, "workflows": "write"}),
            minter,
            "swu-wise",
            "wf_branch_update",
            REPO,
            args=self.args(),
        )
        return client, minter, handle

    def run_move_trees(self, head_rows=(), base_rows=(), compare=None, ceiling=None):
        head_tree = {
            "sha": "c" * 40,
            "truncated": False,
            "tree": [
                {"type": "blob", "path": "src/a.py", "sha": "1" * 40, "mode": "100644"},
                *head_rows,
            ],
        }
        base_tree = {
            "sha": "d" * 40,
            "truncated": False,
            "tree": [
                {"type": "blob", "path": "src/a.py", "sha": "1" * 40, "mode": "100644"},
                *base_rows,
            ],
        }
        head_commit = {"sha": self.NEW, "tree": {"sha": "c" * 40}}
        base_commit = {"sha": SHA, "tree": {"sha": "d" * 40}}
        replies = [
            compare if compare is not None else {},
            head_commit,
            head_tree,
            base_commit,
            base_tree,
            self.receipt(),
        ]
        return self.run_move(replies, ceiling=ceiling)

    def test_workflow_touch_mints_second_token_with_workflows(self):
        client, minter, handle = self.run_move(
            [
                {"files": [{"filename": "src/a.py"}, {"filename": ".github/workflows/ci.yml"}]},
                self.receipt(),
            ]
        )
        handle.run("wf_branch_update", self.args())
        self.assertEqual(len(minter.calls), 2)
        self.assertNotIn("workflows", minter.calls[0][2])
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")
        self.assertIn(f"/compare/{SHA}...{self.NEW}", client.calls[2][1])
        self.assertEqual(client.calls[-1][0], "PATCH")

    def test_no_touch_stays_least_permission(self):
        client, minter, handle = self.run_move(
            [{"files": [{"filename": "src/a.py"}]}, self.receipt()]
        )
        handle.run("wf_branch_update", self.args())
        self.assertEqual(len(minter.calls), 1)
        self.assertNotIn("workflows", minter.calls[0][2])
        self.assertEqual(client.calls[-1][0], "PATCH")

    def test_renamed_out_of_workflows_elevates(self):
        _, minter, handle = self.run_move(
            [
                {
                    "files": [
                        {
                            "filename": "docs/ci.yml",
                            "previous_filename": ".github/workflows/ci.yml",
                        }
                    ]
                },
                self.receipt(),
            ]
        )
        handle.run("wf_branch_update", self.args())
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_ceiling_without_workflows_refused_before_write(self):
        client, minter, handle = self.run_move(
            [{"files": [{"filename": ".github/workflows/ci.yml"}]}, self.receipt()],
            ceiling=CEILING,
        )
        with self.assertRaises(CeilingDenied):
            handle.run("wf_branch_update", self.args())
        self.assertEqual([c[0] for c in client.calls], ["GET", "GET", "GET"])
        self.assertEqual(len(minter.calls), 1)

    def test_malformed_compare_files_refuse_before_write(self):
        from git_relay.github_client import RelayGitHubError

        client, _, handle = self.run_move([{"files": ["not-a-dict"]}, self.receipt()])
        with self.assertRaises(RelayGitHubError):
            handle.run("wf_branch_update", self.args())
        self.assertNotIn("PATCH", [c[0] for c in client.calls])

    def test_compare_preread_failure_blocks_write(self):
        from git_relay.github_client import RelayGitHubError
        from git_relay.server import PreReadUnavailable

        class Flaky(Client):
            def _call(self, method, path, *a, **k):
                if "/compare/" in path:
                    self.calls.append((method, path, None, None))
                    raise RelayGitHubError(503, "down")
                return super()._call(method, path, *a, **k)

        minter = Minter()
        client = Flaky(
            {"default_branch": "main"},
            {"ref": "refs/heads/wise/x", "object": {"sha": SHA}},
            self.receipt(),
        )
        handle = WorkflowVerbs.for_action(
            client,
            Policy({**CEILING, "workflows": "write"}),
            minter,
            "swu-wise",
            "wf_branch_update",
            REPO,
            args=self.args(),
        )
        with self.assertRaises(PreReadUnavailable):
            handle.run("wf_branch_update", self.args())
        self.assertNotIn("PATCH", [c[0] for c in client.calls])
        self.assertEqual(len(minter.calls), 1)

    def test_trees_fallback_detects_added_workflow_file(self):
        added = {
            "type": "blob",
            "path": ".github/workflows/ci.yml",
            "sha": "2" * 40,
            "mode": "100644",
        }
        client, minter, handle = self.run_move_trees(head_rows=[added])
        handle.run("wf_branch_update", self.args())
        tree_calls = [c for c in client.calls if "/git/trees/" in c[1]]
        self.assertEqual(len(tree_calls), 2)
        self.assertIn("recursive=1", tree_calls[0][1])
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")
        self.assertEqual(client.calls[-1][0], "PATCH")

    def test_trees_fallback_detects_removed_workflow_file(self):
        removed = {
            "type": "blob",
            "path": ".github/workflows/old.yml",
            "sha": "3" * 40,
            "mode": "100644",
        }
        _, minter, handle = self.run_move_trees(base_rows=[removed])
        handle.run("wf_branch_update", self.args())
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_full_compare_without_touch_verified_via_trees(self):
        files = [{"filename": f"src/f{i}.py"} for i in range(300)]
        client, minter, handle = self.run_move_trees(compare={"files": files})
        handle.run("wf_branch_update", self.args())
        tree_calls = [c for c in client.calls if "/git/trees/" in c[1]]
        self.assertEqual(len(tree_calls), 2)
        self.assertEqual(len(minter.calls), 1)
        self.assertEqual(client.calls[-1][0], "PATCH")

    def test_trees_fallback_refuses_truncated_tree(self):
        client, minter, handle = self.run_move_trees()
        client.replies[4] = {"sha": "c" * 40, "truncated": True, "tree": []}
        with self.assertRaises(Refused):
            handle.run("wf_branch_update", self.args())
        self.assertNotIn("PATCH", [c[0] for c in client.calls])
        self.assertEqual(len(minter.calls), 1)


class WorkflowRefCreateElevation(unittest.TestCase):
    """wf_branch_create mints workflows:write only when the introduced range touches the dir."""

    NEW = "e" * 40
    MID = "f" * 40
    BASE = "b" * 40
    WORKFLOW_ROW = {"filename": ".github/workflows/x.yml", "status": "modified"}

    class CountingMinter(Minter):
        """A distinct token per mint, so the bearer the create sends can be told apart."""

        def token_for(self, slug, repo, perms):
            self.calls.append((slug, repo, perms))
            if self.fail:
                raise RuntimeError("secret detail")
            return f"opaque-{len(self.calls)}", 0

    class Routing(Client):
        """Each path answers from its own queue, so a fallback reads only what it needs."""

        def __init__(self, answers, writes):
            super().__init__()
            self.answers = {
                path: (list(rows) if isinstance(rows, list) else [rows])
                for path, rows in answers.items()
            }
            self.writes = list(writes)

        def _call(
            self,
            method,
            path,
            payload=None,
            bearer=None,
            expected_status=None,
            allow_empty_object=False,
            compare_read=False,
        ):
            self.calls.append((method, path, payload, bearer))
            if method != "GET":
                return self.writes.pop(0) if self.writes else {}
            rows = self.answers.get(path)
            return rows.pop(0) if rows else {}

    def args(self, branch="wise/x"):
        return {"repo": REPO, "branch": branch, "sha": self.NEW}

    def receipt(self, branch="wise/x"):
        return {"ref": "refs/heads/" + branch, "object": {"sha": self.NEW}}

    def clean_compare(self, shas=None):
        shas = (self.NEW,) if shas is None else tuple(shas)
        return {"files": [], "commits": [{"sha": sha} for sha in shas], "total_commits": len(shas)}

    @staticmethod
    def clean_commit(sha, files=()):
        return {"sha": sha, "files": list(files)}

    def tree_paths(self):
        return (
            f"/repos/{REPO}/git/commits/{self.NEW}",
            f"/repos/{REPO}/git/trees/{'c' * 40}?recursive=1",
            f"/repos/{REPO}/git/commits/{self.BASE}",
            f"/repos/{REPO}/git/trees/{'d' * 40}?recursive=1",
        )

    def clean_trees(self, head_rows=(), base_rows=()):
        row = {"type": "blob", "path": "src/a.py", "sha": "1" * 40, "mode": "100644"}
        return (
            {"sha": self.NEW, "tree": {"sha": "c" * 40}},
            {"sha": "c" * 40, "truncated": False, "tree": [row, *head_rows]},
            {"sha": self.BASE, "tree": {"sha": "d" * 40}},
            {"sha": "d" * 40, "truncated": False, "tree": [row, *base_rows]},
        )

    def run_create(
        self,
        compare=None,
        commits=None,
        trees=None,
        ceiling=None,
        branch="wise/x",
        default="main",
        client_class=None,
    ):
        if compare is None:
            compare = self.clean_compare()
        if commits is None:
            commits = {self.NEW: self.clean_commit(self.NEW)}
        if trees is None:
            trees = dict(zip(self.tree_paths(), self.clean_trees()))
        answers = {
            f"/repos/{REPO}": [{"default_branch": default}],
            f"/repos/{REPO}/git/ref/heads/{default}": [
                {"ref": "refs/heads/" + default, "object": {"sha": self.BASE}}
            ],
            f"/repos/{REPO}/compare/{self.BASE}...{self.NEW}": [compare],
            **{f"/repos/{REPO}/commits/{sha}": [reply] for sha, reply in commits.items()},
            **trees,
        }
        # The create reads its own new ref back;  the default-branch case never gets there.
        answers.setdefault(f"/repos/{REPO}/git/ref/heads/{branch}", [self.receipt(branch)])
        client = (client_class or self.Routing)(
            answers, [self.receipt(branch), self.receipt(branch)]
        )
        minter = self.CountingMinter()
        handle = WorkflowVerbs.for_action(
            client,
            Policy(ceiling or {**CEILING, "workflows": "write"}),
            minter,
            "swu-wise",
            "wf_branch_create",
            REPO,
            args=self.args(branch),
        )
        return client, minter, handle

    @staticmethod
    def posts(client):
        return [call for call in client.calls if call[0] == "POST"]

    @staticmethod
    def tree_calls(client):
        return [call for call in client.calls if "/git/trees/" in call[1]]

    @staticmethod
    def introduced_commit_reads(client):
        return [call for call in client.calls if f"/repos/{REPO}/commits/" in call[1]]

    def test_clean_range_stays_least_permission_without_enumerating_trees(self):
        client, minter, handle = self.run_create()
        out = handle.run("wf_branch_create", self.args())
        self.assertEqual(out, {"ref": "refs/heads/wise/x", "sha": self.NEW})
        self.assertEqual(len(minter.calls), 1)
        self.assertEqual(minter.calls[0][2], {"contents": "write", "metadata": "read"})
        self.assertEqual([c[0] for c in client.calls], ["GET"] * 4 + ["POST", "GET"])
        self.assertEqual(self.posts(client)[0][3], "opaque-1")
        # The introduced range is read first:  repository, default tip, compare, then the
        # introduced commit's own file list.  No tree is enumerated.
        self.assertEqual(client.calls[1][1], f"/repos/{REPO}/git/ref/heads/main")
        self.assertEqual(client.calls[2][1], f"/repos/{REPO}/compare/{self.BASE}...{self.NEW}")
        self.assertEqual(client.calls[3][1], f"/repos/{REPO}/commits/{self.NEW}")
        self.assertEqual(self.tree_calls(client), [])

    def test_net_workflow_touch_mints_second_token_with_workflows(self):
        compare = self.clean_compare()
        compare["files"] = [{"filename": "src/a.py"}, dict(self.WORKFLOW_ROW)]
        client, minter, handle = self.run_create(compare=compare)
        handle.run("wf_branch_create", self.args())
        self.assertEqual(len(minter.calls), 2)
        self.assertNotIn("workflows", minter.calls[0][2])
        self.assertEqual(
            minter.calls[1][2], {"contents": "write", "workflows": "write", "metadata": "read"}
        )
        post = self.posts(client)
        self.assertEqual(len(post), 1)
        self.assertEqual(post[0][1], f"/repos/{REPO}/git/refs")
        self.assertEqual(post[0][3], "opaque-2")
        self.assertEqual(self.tree_calls(client), [])
        self.assertEqual(self.introduced_commit_reads(client), [])

    def test_reverted_workflow_edit_in_introduced_range_elevates(self):
        # The net compare is empty - a later commit reverted the edit, so both endpoint
        # trees agree under .github/workflows - and an introduced commit still changed a
        # workflow file.  The proof must cover that commit, not only the net difference.
        compare = self.clean_compare(shas=(self.MID, self.NEW))
        commits = {
            self.MID: self.clean_commit(self.MID, [dict(self.WORKFLOW_ROW)]),
            self.NEW: self.clean_commit(self.NEW, [dict(self.WORKFLOW_ROW)]),
        }
        client, minter, handle = self.run_create(compare=compare, commits=commits)
        handle.run("wf_branch_create", self.args())
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")
        self.assertEqual(self.posts(client)[0][3], "opaque-2")
        self.assertEqual(self.tree_calls(client), [])
        # The scan stops at the first introduced commit that proves the touch.
        self.assertEqual(
            [c[1] for c in self.introduced_commit_reads(client)],
            [f"/repos/{REPO}/commits/{self.MID}"],
        )

    def test_renamed_out_of_workflows_elevates(self):
        compare = self.clean_compare()
        compare["files"] = [
            {"filename": "docs/ci.yml", "previous_filename": ".github/workflows/ci.yml"}
        ]
        _, minter, handle = self.run_create(compare=compare)
        handle.run("wf_branch_create", self.args())
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_commit_rename_out_of_workflows_elevates(self):
        commits = {
            self.NEW: self.clean_commit(
                self.NEW,
                [{"filename": "docs/ci.yml", "previous_filename": ".github/workflows/ci.yml"}],
            )
        }
        _, minter, handle = self.run_create(commits=commits)
        handle.run("wf_branch_create", self.args())
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")

    def test_ceiling_without_workflows_refused_before_write(self):
        compare = self.clean_compare(shas=(self.MID, self.NEW))
        commits = {self.MID: self.clean_commit(self.MID, [dict(self.WORKFLOW_ROW)])}
        client, minter, handle = self.run_create(compare=compare, commits=commits, ceiling=CEILING)
        with self.assertRaises(CeilingDenied):
            handle.run("wf_branch_create", self.args())
        self.assertTrue(all(c[0] == "GET" for c in client.calls), client.calls)
        self.assertEqual(self.posts(client), [])
        self.assertEqual(len(minter.calls), 1)

    def test_default_branch_create_refused_before_write(self):
        for branch in ("main", "MAIN", "refs/heads/main"):
            with self.subTest(branch=branch):
                client, minter, handle = self.run_create(branch=branch)
                with self.assertRaises(Refused) as ctx:
                    handle.run("wf_branch_create", self.args(branch))
                self.assertEqual(str(ctx.exception), "default branch mutation refused")
                self.assertEqual([c[0] for c in client.calls], ["GET"])
                self.assertEqual(len(minter.calls), 1)

    def test_unavailable_preread_writes_nothing(self):
        from git_relay.github_client import RelayGitHubError
        from git_relay.server import PreReadUnavailable

        class Flaky(self.Routing):
            fail_path = None

            def _call(self, method, path, *a, **k):
                if self.fail_path is not None and self.fail_path in path:
                    self.calls.append((method, path, None, None))
                    raise RelayGitHubError(503, "down")
                return super()._call(method, path, *a, **k)

        for fail_path in (
            f"/repos/{REPO}",
            "/git/ref/heads/main",
            "/compare/",
            f"/repos/{REPO}/commits/",
        ):
            with self.subTest(fail_path=fail_path):
                client, minter, handle = self.run_create(client_class=Flaky)
                client.fail_path = fail_path
                with self.assertRaises(PreReadUnavailable):
                    handle.run("wf_branch_create", self.args())
                self.assertEqual(self.posts(client), [])
                self.assertEqual(len(minter.calls), 1)

    def test_too_large_preread_is_a_nonretryable_refusal_not_a_503(self):
        from git_relay.github_client import RelayGitHubError
        from git_relay.server import PreReadUnavailable

        class Big(self.Routing):
            def _call(self, method, path, *a, **k):
                if "/compare/" in path or "/git/trees/" in path:
                    self.calls.append((method, path, None, None))
                    raise RelayGitHubError(0, "too large", code="response_too_large")
                return super()._call(method, path, *a, **k)

        client, minter, handle = self.run_create(client_class=Big)
        with self.assertRaises(Refused) as ctx:
            handle.run("wf_branch_create", self.args())
        self.assertNotIsInstance(ctx.exception, PreReadUnavailable)
        self.assertEqual(str(ctx.exception), TOO_LARGE_TO_VERIFY)
        self.assertEqual(self.posts(client), [])
        self.assertEqual(len(minter.calls), 1)

    def test_unverifiable_range_falls_back_to_complete_trees(self):
        capped = [{"filename": f"src/f{i}.py"} for i in range(300)]
        compare_cases = [
            ("compare is not an object", []),
            (
                "files is not a list",
                {"files": {}, "commits": [{"sha": self.NEW}], "total_commits": 1},
            ),
            ("commits is not a list", {"files": [], "commits": {}, "total_commits": 1}),
            ("total missing", {"files": [], "commits": [{"sha": self.NEW}]}),
            (
                "total is not an int",
                {"files": [], "commits": [{"sha": self.NEW}], "total_commits": "1"},
            ),
            ("range truncated", {"files": [], "commits": [{"sha": self.NEW}], "total_commits": 2}),
            (
                "malformed net row",
                {"files": ["not-a-dict"], "commits": [{"sha": self.NEW}], "total_commits": 1},
            ),
            (
                "full net page without a touch",
                {"files": capped, "commits": [{"sha": self.NEW}], "total_commits": 1},
            ),
            ("malformed commit row", {"files": [], "commits": ["not-a-dict"], "total_commits": 1}),
        ]
        for name, compare in compare_cases:
            with self.subTest(case=name):
                client, minter, handle = self.run_create(compare=compare)
                handle.run("wf_branch_create", self.args())
                self.assertEqual(len(self.tree_calls(client)), 2)
                self.assertEqual(len(minter.calls), 1)
                self.assertEqual(self.posts(client)[0][3], "opaque-1")
        commit_cases = [
            ("commit answer is not an object", []),
            ("commit identity mismatch", {"sha": self.BASE, "files": []}),
            ("commit files is not a list", {"sha": self.NEW, "files": {}}),
            ("malformed commit file row", {"sha": self.NEW, "files": ["not-a-dict"]}),
            ("full commit page without a touch", {"sha": self.NEW, "files": capped}),
        ]
        for name, reply in commit_cases:
            with self.subTest(case=name):
                client, minter, handle = self.run_create(commits={self.NEW: reply})
                handle.run("wf_branch_create", self.args())
                self.assertEqual(len(self.tree_calls(client)), 2)
                self.assertEqual(len(minter.calls), 1)
                self.assertEqual(self.posts(client)[0][3], "opaque-1")

    def test_too_large_commit_answer_falls_back_to_trees(self):
        from git_relay.github_client import RelayGitHubError

        commit_path = f"/repos/{REPO}/commits/{self.NEW}"

        class BigCommit(self.Routing):
            def _call(self, method, path, *a, **k):
                if path == commit_path:
                    self.calls.append((method, path, None, None))
                    raise RelayGitHubError(0, "too large", code="response_too_large")
                return super()._call(method, path, *a, **k)

        client, minter, handle = self.run_create(client_class=BigCommit)
        handle.run("wf_branch_create", self.args())
        self.assertEqual(len(self.tree_calls(client)), 2)
        self.assertEqual(len(minter.calls), 1)
        self.assertEqual(self.posts(client)[0][3], "opaque-1")

    def test_fallback_trees_decide_when_the_range_cannot_be_read(self):
        added = {
            "type": "blob",
            "path": ".github/workflows/x.yml",
            "sha": "2" * 40,
            "mode": "100644",
        }
        trees = dict(zip(self.tree_paths(), self.clean_trees(head_rows=[added])))
        client, minter, handle = self.run_create(compare=[], trees=trees)
        handle.run("wf_branch_create", self.args())
        self.assertEqual(len(self.tree_calls(client)), 2)
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(minter.calls[1][2].get("workflows"), "write")
        self.assertEqual(self.posts(client)[0][3], "opaque-2")

    def test_introduced_range_bound_falls_back_to_trees(self):
        shas = tuple(f"{i:040x}" for i in range(1, 102))  # one commit past the bound
        client, minter, handle = self.run_create(compare=self.clean_compare(shas=shas))
        handle.run("wf_branch_create", self.args())
        self.assertEqual(self.introduced_commit_reads(client), [])
        self.assertEqual(len(self.tree_calls(client)), 2)
        self.assertEqual(len(minter.calls), 1)
        self.assertEqual(self.posts(client)[0][3], "opaque-1")

    def test_introduced_range_at_the_bound_is_scanned_commit_by_commit(self):
        shas = tuple(f"{i:040x}" for i in range(1, 101))  # exactly the bound
        commits = {sha: self.clean_commit(sha) for sha in shas}
        client, minter, handle = self.run_create(
            compare=self.clean_compare(shas=shas), commits=commits
        )
        handle.run("wf_branch_create", self.args())
        self.assertEqual(len(self.introduced_commit_reads(client)), 100)
        self.assertEqual(self.tree_calls(client), [])
        self.assertEqual(len(minter.calls), 1)
        self.assertEqual(self.posts(client)[0][3], "opaque-1")

    def test_truncated_tree_writes_nothing(self):
        paths = self.tree_paths()
        trees = dict(zip(paths, self.clean_trees()))
        trees[paths[1]] = {"sha": "c" * 40, "truncated": True, "tree": []}
        client, minter, handle = self.run_create(compare=[], trees=trees)
        with self.assertRaises(Refused):
            handle.run("wf_branch_create", self.args())
        self.assertEqual(self.posts(client), [])
        self.assertEqual(len(minter.calls), 1)

    def test_unverifiable_default_tip_writes_nothing(self):
        for tip in (
            {"ref": "refs/heads/other", "object": {"sha": self.BASE}},
            {"object": {"sha": self.BASE}},
            {"ref": "refs/heads/main", "object": {"sha": "not-a-sha"}},
            {"ref": "refs/heads/main"},
        ):
            with self.subTest(tip=tip):
                client, minter, handle = self.run_create()
                client.answers[f"/repos/{REPO}/git/ref/heads/main"] = [tip]
                with self.assertRaises(Refused):
                    handle.run("wf_branch_create", self.args())
                self.assertEqual([c[0] for c in client.calls], ["GET", "GET"])
                self.assertEqual(len(minter.calls), 1)

    def test_malformed_repository_payload_is_never_an_unknown_write(self):
        from git_relay.github_client import RelayGitHubError
        from git_relay.server import PreReadUnavailable

        for payload in ([], "not-an-object", None, 7):
            with self.subTest(payload=payload):
                client, minter, handle = self.run_create()
                client.answers[f"/repos/{REPO}"] = [payload]
                with self.assertRaises(PreReadUnavailable) as ctx:
                    handle.run("wf_branch_create", self.args())
                self.assertNotIsInstance(ctx.exception, RelayGitHubError)
                self.assertEqual([c[0] for c in client.calls], ["GET"])
                self.assertEqual(self.posts(client), [])
                self.assertEqual(len(minter.calls), 1)

    def test_handle_without_minter_keeps_its_own_bearer(self):
        client = Client(self.receipt(), self.receipt())
        handle = WorkflowVerbs(
            client, Policy(), "swu-wise", "own", "swu-wise", "wf_branch_create", REPO
        )
        out = handle.run("wf_branch_create", self.args())
        self.assertEqual(out, {"ref": "refs/heads/wise/x", "sha": self.NEW})
        self.assertEqual([c[0] for c in client.calls], ["POST", "GET"])
        self.assertEqual(client.calls[0][3], "own")


class TreePatchWorkflowPermissions(unittest.TestCase):
    def cases(self):
        yield (
            "wf_git_tree_create",
            {
                "repo": REPO,
                "base_tree": SHA,
                "files": [
                    {"path": ".github/workflows/ci.yml", "text": "name: ci", "mode": "100644"}
                ],
            },
        )
        yield (
            "wf_git_tree_create",
            {
                "repo": REPO,
                "base_tree": SHA,
                "files": [{"path": ".github/workflows/ci.yml", "sha": SHA, "mode": "100644"}],
            },
        )
        yield (
            "wf_file_patch",
            {
                "repo": REPO,
                "branch": "echo/test",
                "path": ".github/workflows/ci.yml",
                "message": "fix",
                "expected_head_sha": SHA,
                "base_blob_sha": SHA,
                "edits": [{"start": 0, "end": 1, "text": "x"}],
            },
        )

    def test_new_workflow_paths_require_ceiling_before_mint_or_io(self):
        for action, args in self.cases():
            with self.subTest(action=action, args=args):
                client, minter = Client(), Minter()
                with self.assertRaises(CeilingDenied):
                    WorkflowVerbs.for_action(
                        client, Policy(CEILING), minter, "swu-wise", action, REPO, args=args
                    )
                self.assertEqual(minter.calls, [])
                self.assertEqual(client.calls, [])

    def test_new_workflow_paths_mint_exact_scope_and_enable_bound_handle(self):
        for action, args in self.cases():
            with self.subTest(action=action, args=args):
                client, minter = Client(), Minter()
                handle = WorkflowVerbs.for_action(
                    client,
                    Policy({**CEILING, "workflows": "write"}),
                    minter,
                    "swu-wise",
                    action,
                    REPO,
                    args=args,
                )
                self.assertEqual(
                    minter.calls[0][2],
                    {"contents": "write", "metadata": "read", "workflows": "write"},
                )
                self.assertTrue(handle.workflow_write_allowed)
                self.assertEqual(client.calls, [])

    def test_direct_or_args_missing_handle_cannot_write_workflow(self):
        for action, args in self.cases():
            with self.subTest(action=action, args=args):
                client = Client()
                handle = WorkflowVerbs.for_action(
                    client,
                    Policy({**CEILING, "workflows": "write"}),
                    Minter(),
                    "swu-wise",
                    action,
                    REPO,
                )
                self.assertFalse(handle.workflow_write_allowed)
                with self.assertRaises(Refused):
                    handle.run(action, args)
                self.assertEqual(client.calls, [])
