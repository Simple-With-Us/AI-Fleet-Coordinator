"""Offline authorization and provider-proof checks for the handbook publisher."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from git_relay import handbook_scope as s
from git_relay.audit import AuditLog
from git_relay.github_client import RelayGitHubError
from git_relay.policy import PolicyError, SeatPolicy
from git_relay.server import Relay, _validate_args
from git_relay.workflow_verbs import WorkflowVerbs

MAIN, STAGE, HEAD, NEW, MAIN_TREE, STAGE_TREE, FINAL_TREE, BLOB = (str(i) * 40 for i in range(1, 9))
OTHER = "a" * 40


def provider():
    def ref(branch, oid):
        return {"ref": f"refs/heads/{branch}", "object": {"type": "commit", "sha": oid}}

    def commit(oid, tree, parents=()):
        return {"sha": oid, "tree": {"sha": tree}, "parents": [{"sha": p} for p in parents]}

    def tree(oid, *entries):
        return {"sha": oid, "truncated": False, "tree": list(entries)}

    unrelated = {"path": ".github", "mode": "040000", "type": "tree", "sha": OTHER}
    doc = {"path": s.PATH, "mode": "100644", "type": "blob", "sha": BLOB}
    base = {"ref": s.BASE, "repo": {"full_name": s.TARGET}, "sha": MAIN}
    head = {"ref": s.MIRROR, "repo": {"full_name": s.TARGET}, "sha": HEAD}
    return {
        f"git/ref/heads/{s.BASE}": ref(s.BASE, MAIN),
        f"git/ref/heads/{s.CONTENT}": ref(s.CONTENT, STAGE),
        f"git/ref/heads/{s.MIRROR}": ref(s.MIRROR, HEAD),
        f"git/commits/{MAIN}": commit(MAIN, MAIN_TREE),
        f"git/commits/{STAGE}": commit(STAGE, STAGE_TREE),
        f"git/commits/{HEAD}": commit(HEAD, FINAL_TREE, [MAIN]),
        f"git/commits/{NEW}": commit(NEW, FINAL_TREE, [HEAD, MAIN]),
        f"git/trees/{MAIN_TREE}": tree(MAIN_TREE, unrelated),
        f"git/trees/{STAGE_TREE}": tree(STAGE_TREE, doc),
        f"git/trees/{FINAL_TREE}": tree(FINAL_TREE, doc, dict(unrelated)),
        "pulls/7": {"number": 7, "state": "open", "head": head, "base": base},
    }


def row():
    return {
        "auth": "shared",
        "identity": s.IDENTITY,
        "app_slug": s.SEAT,
        "mint_permissions": dict(s.CEILING),
        "repos": [s.SOURCE, s.TARGET],
    }


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.rows = provider()
        self.proof = s.Proof(lambda path: self.rows[path.removeprefix(f"/repos/{s.TARGET}/")])

    def test_policy_reservation_and_no_credential_export(self):
        policy = SeatPolicy(json.dumps({s.SEAT: row()}))
        self.assertIsNone(policy.authorize(s.SEAT, "wf_git_commit_get", s.SOURCE))
        self.assertIsNone(policy.authorize(s.SEAT, "wf_branch_update", s.TARGET))
        for action, repo in (
            ("wf_branch_update", s.SOURCE),
            ("wf_commit_status_create", s.SOURCE),
            ("wf_git_commit_get", "example-org/fixture-repo"),
            ("mint_token", s.TARGET),
            ("pr_automerge_disable", s.TARGET),
            ("workflow_dispatch", s.TARGET),
            ("wf_pr_create", s.TARGET),
            ("git_read", s.TARGET),
        ):
            with self.subTest(action=action, repo=repo):
                self.assertEqual(policy.authorize(s.SEAT, action, repo), s.DENIAL)

    def test_service_cannot_alias_or_expand_configuration(self):
        cases = [
            {"identity": "different"},
            {"repos": ["Simple-With-Us/*"]},
            {"oauth_assert": True},
            {"mint_permissions": {**s.CEILING, "workflows": "write"}},
        ]
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(PolicyError):
                SeatPolicy(json.dumps({s.SEAT: {**row(), **changes}}))
        with self.assertRaises(PolicyError):
            SeatPolicy(json.dumps({"swu-not-handbook": {**row(), "app_slug": "swu-not-handbook"}}))

    def test_exact_ref_and_path_shape(self):
        file = {"path": s.PATH, "content_b64": "YQ=="}
        self.assertTrue(s.args_allowed("wf_files_put", {"branch": s.CONTENT, "files": [file]}))
        for branch, files in (
            (s.MIRROR, [file]),
            (s.CONTENT, [file, file]),
            (s.CONTENT, [{**file, "path": f"./{s.PATH}"}]),
            (s.CONTENT, [{"path": s.PATH, "delete": True}]),
            (s.BASE, [file]),
        ):
            with self.subTest(branch=branch, files=files):
                self.assertFalse(s.args_allowed("wf_files_put", {"branch": branch, "files": files}))
        self.assertFalse(s.args_allowed("open_pr", {"head": f"foreign:{s.MIRROR}", "base": s.BASE}))
        self.assertFalse(
            s.args_allowed("wf_branch_delete", {"branch": s.CONTENT, "expected_sha": STAGE})
        )

    def test_matches_normal_mirror_sequence(self):
        valid = [
            ("wf_branch_create", {"branch": s.CONTENT, "sha": MAIN}),
            (
                "wf_files_put",
                {
                    "branch": s.CONTENT,
                    "expected_head_sha": STAGE,
                    "message": "Upload mirror",
                    "files": [{"path": s.PATH, "content_b64": "YQ=="}],
                },
            ),
            (
                "wf_git_tree_create",
                {
                    "base_tree": MAIN_TREE,
                    "files": [{"path": s.PATH, "mode": "100644", "sha": BLOB}],
                },
            ),
            (
                "wf_git_commit_create",
                {"tree_sha": FINAL_TREE, "parents": [HEAD, MAIN], "message": "Write mirror"},
            ),
            ("wf_branch_update", {"branch": s.MIRROR, "sha": NEW, "expected_sha": HEAD}),
            ("wf_branch_delete", {"branch": s.MIRROR, "expected_sha": HEAD}),
            (
                "open_pr",
                {
                    "head": s.MIRROR,
                    "base": s.BASE,
                    "title": "Mirror",
                    "body": "Refresh the fixture",
                },
            ),
            ("edit_pr", {"number": 7, "title": "Mirror"}),
            (
                "comment_pr",
                {
                    "number": 7,
                    "body": (
                        f"@kody start-review\n[{s.IDENTITY}]\nReview the handbook mirror head {HEAD}.\u00a0 "
                        "The sync job asks once per mirror pull request."
                    ),
                },
            ),
            ("wf_pr_close", {"number": 7, "expected_head_sha": HEAD, "expected_base_ref": s.BASE}),
            ("wf_merge_guarded", {"number": 7, "expected_head_sha": HEAD, "method": "squash"}),
        ]
        for action, args in valid:
            with self.subTest(action=action):
                self.assertTrue(s.args_allowed(action, args))
                payload = {"repo": s.TARGET, **args}
                if action in SeatPolicy.WORKFLOW_ACTIONS:
                    WorkflowVerbs.check_shape(action, payload, s.TARGET)
                else:
                    self.assertEqual(_validate_args(action, payload), payload)
                self.proof.check(action, args)

    def test_unverifiable_or_wider_git_objects_refuse(self):
        args = {"branch": s.MIRROR, "sha": NEW, "expected_sha": HEAD}
        tree = self.rows[f"git/trees/{FINAL_TREE}"]
        tree["truncated"] = True
        with self.assertRaises(s.OutOfScope):
            self.proof.check("wf_branch_update", args)
        tree["truncated"] = False
        tree["tree"][-1]["sha"] = BLOB
        with self.assertRaises(s.OutOfScope):
            self.proof.check("wf_branch_update", args)
        tree["tree"][-1]["sha"] = OTHER
        self.rows[f"git/commits/{NEW}"]["parents"].reverse()
        with self.assertRaises(s.OutOfScope):
            self.proof.check("wf_branch_update", args)
        with self.assertRaises(s.OutOfScope):
            self.proof.check(
                "wf_git_tree_create", {"base_tree": MAIN_TREE, "files": [{"sha": OTHER}]}
            )

    def test_live_pr_principal_refs_and_sha_required(self):
        pr = self.rows["pulls/7"]
        for field, key, value in (
            ("head", "sha", OTHER),
            ("head", "ref", "different"),
            ("head", "repo", {"full_name": "fork/fixture-repo"}),
            ("base", "ref", "staging"),
        ):
            prior = pr[field][key]
            pr[field][key] = value
            with self.subTest(field=field, key=key), self.assertRaises(s.OutOfScope):
                self.proof.check("edit_pr", {"number": 7})
            pr[field][key] = prior
        with self.assertRaises(s.OutOfScope):
            self.proof.check("wf_merge_guarded", {"number": 7, "expected_head_sha": OTHER})

    def test_gateway_never_dispatches_cross_repo_or_foreign_pr_writes(self):
        policy = SeatPolicy(json.dumps({s.SEAT: row()}))
        policy.authenticate_with_reason = Mock(return_value=(s.SEAT, ""))
        client, minter = Mock(), Mock()
        minter.token_for.return_value = ("offline read handle", 0)
        client._call.side_effect = lambda method, path, **kw: self.rows[
            path.removeprefix(f"/repos/{s.TARGET}/")
        ]
        with tempfile.TemporaryDirectory() as root:
            relay = Relay(
                policy,
                client,
                AuditLog(str(Path(root) / "audit.jsonl")),
                minter,
                workflow_verbs_enabled=True,
            )
            relay._dispatch = Mock(return_value={"pull": {"number": 7}})
            args = {"repo": s.SOURCE, "number": 7, "title": "Title"}
            self.assertEqual(relay.handle("offline", "edit_pr", args)[0], 403)
            minter.token_for.assert_not_called()
            relay._dispatch.assert_not_called()
            args["repo"] = s.TARGET
            self.rows["pulls/7"]["base"]["ref"] = "retargeted"
            self.assertEqual(relay.handle("offline", "edit_pr", args)[0], 403)
            relay._dispatch.assert_not_called()
            minter.token_for.assert_called_once_with(
                s.SEAT, s.TARGET, {"contents": "read", "pull_requests": "read", "metadata": "read"}
            )
            self.rows["pulls/7"]["base"]["ref"] = s.BASE
            self.assertEqual(relay.handle("offline", "edit_pr", args)[0], 200)
            relay._dispatch.assert_called_once()
            self.assertTrue(all(call.args[0] == "GET" for call in client._call.call_args_list))

            # Preflight failures have not written anything: auth and rate
            # metadata survives, and the same intent may retry after recovery.
            relay._dispatch.reset_mock()
            args["title"] = "Retry after proof failure"
            minter.token_for.return_value = (None, 0)
            status, failure = relay.handle("offline", "edit_pr", args)
            self.assertEqual(status, 503)
            self.assertIn("proof_bearer", failure["error"])
            relay._dispatch.assert_not_called()
            minter.token_for.return_value = ("offline read handle", 0)
            original = client._call.side_effect
            for upstream, expected in ((401, 400), (403, 400), (404, 400), (429, 429), (503, 503)):
                with self.subTest(upstream=upstream):
                    client._call.side_effect = RelayGitHubError(upstream, "fixture", retry_after=15)
                    status, failure = relay.handle("offline", "edit_pr", args)
                    self.assertEqual(status, expected)
                    if upstream != 503:
                        self.assertEqual(failure["github_status"], upstream)
                    if upstream == 429:
                        self.assertEqual(failure["retry_after_seconds"], 15)
                    relay._dispatch.assert_not_called()
            client._call.side_effect = original
            self.assertEqual(relay.handle("offline", "edit_pr", args)[0], 200)
            relay._dispatch.assert_called_once()

    def test_provider_kody_request_bound_to_current_head(self):
        body = (
            f"@kody start-review\n[{s.IDENTITY}]\nReview the handbook mirror head {HEAD}.\u00a0 "
            "The sync job asks once per mirror pull request."
        )
        args = {"number": 7, "body": body}
        self.assertTrue(s.args_allowed("comment_pr", args))
        self.assertFalse(s.args_allowed("comment_pr", {**args, "body": body + "\nAnother action"}))
        self.proof.check("comment_pr", args)
        with self.assertRaises(s.OutOfScope):
            self.proof.check("comment_pr", {**args, "body": body.replace(HEAD, OTHER)})
