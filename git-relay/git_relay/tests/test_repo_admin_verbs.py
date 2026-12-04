import unittest

from git_relay.github_client import RelayGitHubError
from git_relay.repo_admin_verbs import REPO_ADMIN_SPECS
from git_relay.server import _REAPPLY_STATE_ACTIONS
from git_relay.workflow_verbs import SPECS, Refused, WorkflowVerbs

from .test_workflow_verbs import REPO, Client, Policy


def run(action, args, *replies):
    c = Client(*replies)
    out = WorkflowVerbs(c, Policy(), "swu-wise", "own", "swu-wise", action, REPO).run(action, args)
    return c, out


def repo_obj(**kw):
    base = {
        "id": 5,
        "full_name": REPO,
        "description": "d",
        "homepage": "https://x.invalid/",
        "has_wiki": False,
        "allow_squash_merge": True,
        "allow_merge_commit": False,
        "allow_rebase_merge": False,
        "allow_auto_merge": True,
        "delete_branch_on_merge": True,
        "topics": ["a"],
        "security_and_analysis": {
            "secret_scanning": {"status": "enabled"},
            "secret_scanning_push_protection": {"status": "enabled"},
        },
    }
    base.update(kw)
    return base


class RepoAdminVerbs(unittest.TestCase):
    def test_registered(self):
        for action, (_p, write) in REPO_ADMIN_SPECS.items():
            self.assertIn(action, SPECS)
            self.assertTrue(hasattr(WorkflowVerbs, action))
            if write and action != "wf_repo_delete":
                self.assertIn(action, _REAPPLY_STATE_ACTIONS)

    def test_every_repo_admin_verb_is_a_known_policy_action(self):
        from git_relay.policy import SeatPolicy

        for action in REPO_ADMIN_SPECS:
            self.assertIn(action, SeatPolicy.ALL_ACTIONS)

    def test_update_sends_only_named_fields_and_verifies(self):
        c, out = run(
            "wf_repo_update",
            {
                "repo": REPO,
                "has_wiki": False,
                "allow_auto_merge": True,
                "security_and_analysis": {"secret_scanning": "enabled"},
            },
            {},
            repo_obj(),
        )
        self.assertEqual(c.calls[0][0:2], ("PATCH", f"/repos/{REPO}"))
        self.assertEqual(c.calls[1][0:2], ("GET", f"/repos/{REPO}"))
        self.assertEqual(
            set(c.calls[0][2]), {"has_wiki", "allow_auto_merge", "security_and_analysis"}
        )
        self.assertEqual(
            c.calls[0][2]["security_and_analysis"], {"secret_scanning": {"status": "enabled"}}
        )
        self.assertFalse(out["settings"]["has_wiki"])

    def test_update_unverified_echo_is_an_error(self):
        with self.assertRaises(RelayGitHubError):
            run("wf_repo_update", {"repo": REPO, "has_wiki": True}, {}, repo_obj(has_wiki=False))
        with self.assertRaises(RelayGitHubError):
            run(
                "wf_repo_update",
                {"repo": REPO, "security_and_analysis": {"secret_scanning": "disabled"}},
                {},
                repo_obj(),
            )

    def test_cleared_homepage_accepts_null(self):
        _c, out = run("wf_repo_update", {"repo": REPO, "homepage": ""}, {}, repo_obj(homepage=None))
        self.assertIsNone(out["settings"]["homepage"])

    def test_refusals(self):
        for bad in (
            {},
            {"has_wiki": "no"},
            {"homepage": "javascript:x"},
            {"homepage": "https://u:p@h.invalid"},
            {"description": "x" * 2000},
            {"squash_merge_commit_title": "NOPE"},
            {"security_and_analysis": {}},
            {"security_and_analysis": {"advanced_security": "enabled"}},
            {"security_and_analysis": {"dependabot_security_updates": "enabled"}},
            {"security_and_analysis": {"secret_scanning": "on"}},
        ):
            with self.assertRaises(Refused, msg=str(bad)):
                run("wf_repo_update", {"repo": REPO, **bad})

    def test_settings_read(self):
        c, out = run("wf_repo_settings", {"repo": REPO}, repo_obj())
        self.assertEqual(c.calls[0][0:2], ("GET", f"/repos/{REPO}"))
        self.assertEqual(out["settings"]["security_and_analysis"]["secret_scanning"], "enabled")
        self.assertNotIn("temp_clone_token", out["settings"])

    def test_topics(self):
        c, _out = run(
            "wf_repo_topics_set",
            {"repo": REPO, "topics": ["ios", "swift"]},
            {"names": ["swift", "ios"]},
        )
        self.assertEqual(
            c.calls[0][0:3], ("PUT", f"/repos/{REPO}/topics", {"names": ["ios", "swift"]})
        )
        for bad in (["Bad"], ["a", "a"], ["x" * 51], [1], "ios", ["-a"], ["a"] * 21, [[]], [{}]):
            with self.assertRaises(Refused):
                run("wf_repo_topics_set", {"repo": REPO, "topics": bad})
        with self.assertRaises(RelayGitHubError):
            run("wf_repo_topics_set", {"repo": REPO, "topics": ["a"]}, {"names": ["b"]})


class RenameArchiveDelete(unittest.TestCase):
    def test_rename_verifies_against_the_new_path(self):
        new = "Simple-With-Us/renamed-repo"
        c, out = run(
            "wf_repo_update", {"repo": REPO, "name": "renamed-repo"}, {}, repo_obj(full_name=new)
        )
        self.assertEqual(c.calls[0][2], {"name": "renamed-repo"})
        self.assertEqual(c.calls[1][1], f"/repos/{new}")
        self.assertEqual(out["settings"]["full_name"], new)
        with self.assertRaises(RelayGitHubError):
            run("wf_repo_update", {"repo": REPO, "name": "renamed-repo"}, {}, repo_obj())

    def test_rename_refuses_bad_names(self):
        owner = REPO.split("/")[0]
        for bad in ("", "..", "a/b", "x.git", "a b", "n" * 101, 5):
            with self.assertRaises(Refused, msg=repr(bad)):
                run("wf_repo_update", {"repo": REPO, "name": bad})
        self.assertTrue(owner)

    def test_privacy_archive_and_default_branch(self):
        c, out = run(
            "wf_repo_update",
            {"repo": REPO, "private": True, "archived": True, "default_branch": "release/v1"},
            {},
            repo_obj(private=True, archived=True, default_branch="release/v1"),
        )
        self.assertEqual(
            c.calls[0][2], {"private": True, "archived": True, "default_branch": "release/v1"}
        )
        with self.assertRaises(RelayGitHubError):
            run("wf_repo_update", {"repo": REPO, "archived": True}, {}, repo_obj(archived=False))
        for bad in (
            {"private": "yes"},
            {"archived": 1},
            {"default_branch": "../x"},
            {"default_branch": "-x"},
            {"default_branch": "a.lock"},
        ):
            with self.assertRaises(Refused, msg=repr(bad)):
                run("wf_repo_update", {"repo": REPO, **bad})

    def test_delete_needs_exact_confirmation_before_any_call(self):
        for args in (
            {"repo": REPO},
            {"repo": REPO, "confirm_full_name": REPO.lower() + "x"},
            {"repo": REPO, "confirm_full_name": REPO.upper()},
        ):
            c = Client()
            with self.assertRaises(Refused):
                WorkflowVerbs(
                    c, Policy(), "swu-wise", "own", "swu-wise", "wf_repo_delete", REPO
                ).run("wf_repo_delete", args)
            self.assertEqual(c.calls, [])

    def test_delete_succeeds_only_when_a_fresh_read_is_404(self):
        class Gone(Client):
            def _call(
                self,
                method,
                path,
                payload=None,
                bearer=None,
                expected_status=None,
                allow_empty_object=False,
            ):
                self.calls.append((method, path, payload, bearer))
                if len(self.calls) == 3:
                    raise RelayGitHubError(404, "not found")
                return self.replies.pop(0) if self.replies else {}

        c = Gone(repo_obj(), {})
        out = WorkflowVerbs(c, Policy(), "swu-wise", "own", "swu-wise", "wf_repo_delete", REPO).run(
            "wf_repo_delete", {"repo": REPO, "confirm_full_name": REPO}
        )
        self.assertEqual(out, {"deleted": True, "repo": REPO})
        self.assertEqual([x[0] for x in c.calls], ["GET", "DELETE", "GET"])

    def test_delete_still_readable_afterwards_is_unverifiable(self):
        with self.assertRaises(RelayGitHubError):
            run(
                "wf_repo_delete",
                {"repo": REPO, "confirm_full_name": REPO},
                repo_obj(),
                {},
                repo_obj(),
            )
