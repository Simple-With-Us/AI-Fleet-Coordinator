import unittest

from git_relay.actions_settings_verbs import ACTIONS_SETTINGS_SPECS
from git_relay.github_client import RelayGitHubError
from git_relay.workflow_verbs import SPECS, Refused, WorkflowVerbs

from .test_workflow_verbs import REPO, Policy


class Client:
    """Sequential-reply fake client; an Exception reply is raised."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def _call(self, method, path, payload=None, bearer=None, **kw):
        self.calls.append((method, path, payload))
        reply = self.replies.pop(0) if self.replies else {}
        if isinstance(reply, Exception):
            raise reply
        return reply

    @staticmethod
    def _check_repo(repo):
        if repo.count("/") != 1 or ".." in repo:
            raise ValueError("bad repo")


def run(action, args, *replies):
    c = Client(*replies)
    args = {"repo": REPO, **args}
    out = WorkflowVerbs(c, Policy(), "swu-wise", "own", "swu-wise", action, REPO).run(action, args)
    return c, out


def permissions(enabled=True, allowed_actions="all", sha_pinning_required=False):
    return {
        "enabled": enabled,
        "allowed_actions": allowed_actions,
        "sha_pinning_required": sha_pinning_required,
    }


PERMISSIONS_PATH = f"/repos/{REPO}/actions/permissions"
ACCESS_PATH = f"/repos/{REPO}/actions/permissions/access"
RETENTION_PATH = f"/repos/{REPO}/actions/permissions/artifact-and-log-retention"
APPROVAL_PATH = f"/repos/{REPO}/actions/permissions/fork-pr-contributor-approval"
FORK_WF_PATH = f"/repos/{REPO}/actions/permissions/fork-pr-workflows-private-repos"
SELECTED_PATH = f"/repos/{REPO}/actions/permissions/selected-actions"
WF_PERMS_PATH = f"/repos/{REPO}/actions/permissions/workflow"

FORK_WF = {
    "run_workflows_from_fork_pull_requests": True,
    "send_write_tokens_to_workflows": False,
    "send_secrets_and_variables": False,
    "require_approval_for_fork_pr_workflows": True,
}

SELECTED = {
    "github_owned_allowed": True,
    "verified_allowed": True,
    "patterns_allowed": ["monalisa/octocat@*", "docker/*"],
}

WF_PERMS = {
    "default_workflow_permissions": "read",
    "can_approve_pull_request_reviews": False,
}


class SpecTest(unittest.TestCase):
    def test_all_fourteen_registered(self):
        self.assertEqual(len(ACTIONS_SETTINGS_SPECS), 14)
        for action, (perms, is_write) in ACTIONS_SETTINGS_SPECS.items():
            self.assertIn(action, SPECS)
            self.assertEqual(perms, {"administration": "write" if is_write else "read"})
            self.assertEqual(SPECS[action], (perms, is_write))
        gets = [a for a, (_, w) in ACTIONS_SETTINGS_SPECS.items() if not w]
        sets = [a for a, (_, w) in ACTIONS_SETTINGS_SPECS.items() if w]
        self.assertEqual(len(gets), 7)
        self.assertEqual(len(sets), 7)


class GetTest(unittest.TestCase):
    def test_permissions_get_projects(self):
        c, out = run("wf_actions_permissions_get", {}, permissions())
        self.assertEqual(c.calls, [("GET", PERMISSIONS_PATH, None)])
        self.assertEqual(out, {"permissions": permissions()})

    def test_get_drops_undocumented_fields(self):
        reply = dict(permissions(), unexpected="dropped")
        _, out = run("wf_actions_access_get", {}, {"access_level": "user", "extra": 1})
        self.assertEqual(out, {"access": {"access_level": "user"}})
        _, out = run("wf_actions_permissions_get", {}, reply)
        self.assertEqual(out, {"permissions": permissions()})

    def test_get_fails_closed_on_bad_shape(self):
        with self.assertRaises(RelayGitHubError) as ctx:
            run("wf_actions_permissions_get", {}, {"enabled": "yes"})
        self.assertEqual(ctx.exception.status, 502)
        with self.assertRaises(RelayGitHubError):
            run("wf_actions_access_get", {}, {"access_level": "everything"})
        with self.assertRaises(RelayGitHubError):
            run("wf_actions_retention_get", {}, {"days": -1, "maximum_allowed_days": 90})

    def test_get_transient_is_pre_read_unavailable(self):
        from git_relay.workflow_verbs import PreReadUnavailable

        with self.assertRaises(PreReadUnavailable):
            run("wf_actions_permissions_get", {}, RelayGitHubError(503, "upstream down"))

    def test_all_reads_hit_their_routes(self):
        cases = [
            ("wf_actions_access_get", ACCESS_PATH, {"access_level": "none"}),
            ("wf_actions_retention_get", RETENTION_PATH, {"days": 30, "maximum_allowed_days": 90}),
            (
                "wf_actions_fork_approval_get",
                APPROVAL_PATH,
                {"approval_policy": "first_time_contributors"},
            ),
            ("wf_actions_fork_workflows_get", FORK_WF_PATH, FORK_WF),
            ("wf_actions_selected_actions_get", SELECTED_PATH, SELECTED),
            ("wf_actions_workflow_permissions_get", WF_PERMS_PATH, WF_PERMS),
        ]
        for action, path, obj in cases:
            c, out = run(action, {}, obj)
            self.assertEqual(c.calls, [("GET", path, None)], action)


class SetTest(unittest.TestCase):
    def test_partial_write_preserves_omitted_fields(self):
        pre = permissions(enabled=True, allowed_actions="all", sha_pinning_required=True)
        post = permissions(enabled=True, allowed_actions="local_only", sha_pinning_required=True)
        c, out = run("wf_actions_permissions_set", {"allowed_actions": "local_only"}, pre, {}, post)
        self.assertEqual(
            c.calls,
            [
                ("GET", PERMISSIONS_PATH, None),
                ("PUT", PERMISSIONS_PATH, post),
                ("GET", PERMISSIONS_PATH, None),
            ],
        )
        self.assertEqual(out, {"permissions": post})

    def test_silent_upstream_reset_is_unknown(self):
        pre = permissions(enabled=True, allowed_actions="all", sha_pinning_required=True)
        post = permissions(enabled=True, allowed_actions="local_only", sha_pinning_required=False)
        with self.assertRaises(RelayGitHubError) as ctx:
            run("wf_actions_permissions_set", {"allowed_actions": "local_only"}, pre, {}, post)
        self.assertEqual(ctx.exception.status, 502)

    def test_set_with_nothing_to_set_refused(self):
        with self.assertRaises(Refused):
            run("wf_actions_permissions_set", {})
        with self.assertRaises(Refused):
            run("wf_actions_access_set", {})

    def test_unknown_argument_refused(self):
        with self.assertRaises(Refused):
            run("wf_actions_permissions_set", {"bogus": True})
        with self.assertRaises(Refused):
            run("wf_actions_retention_get", {"days": 5})

    def test_bad_argument_types_refused_before_any_call(self):
        with self.assertRaises(Refused):
            run("wf_actions_permissions_set", {"enabled": "true"})
        with self.assertRaises(Refused):
            run("wf_actions_access_set", {"access_level": "root"})
        with self.assertRaises(Refused):
            run("wf_actions_selected_actions_set", {"patterns_allowed": ["ok", "has space"]})

    def test_access_set(self):
        c, out = run(
            "wf_actions_access_set",
            {"access_level": "organization"},
            {"access_level": "user"},
            {},
            {"access_level": "organization"},
        )
        self.assertEqual(c.calls[1], ("PUT", ACCESS_PATH, {"access_level": "organization"}))
        self.assertEqual(out, {"access": {"access_level": "organization"}})

    def test_retention_set(self):
        pre = {"days": 30, "maximum_allowed_days": 90}
        post = {"days": 45, "maximum_allowed_days": 90}
        c, out = run("wf_actions_retention_set", {"days": 45}, pre, {}, post)
        self.assertEqual(c.calls[1], ("PUT", RETENTION_PATH, {"days": 45}))
        self.assertEqual(out, {"retention": post})

    def test_retention_above_maximum_refused_before_write(self):
        c = Client({"days": 30, "maximum_allowed_days": 90})
        with self.assertRaises(Refused):
            WorkflowVerbs(
                c, Policy(), "swu-wise", "own", "swu-wise", "wf_actions_retention_set", REPO
            ).run("wf_actions_retention_set", {"repo": REPO, "days": 400})
        # only the pre-read happened
        self.assertEqual(len(c.calls), 1)

    def test_retention_max_moved_after_write_is_unknown(self):
        pre = {"days": 30, "maximum_allowed_days": 90}
        post = {"days": 45, "maximum_allowed_days": 30}
        with self.assertRaises(RelayGitHubError) as ctx:
            run("wf_actions_retention_set", {"days": 45}, pre, {}, post)
        self.assertEqual(ctx.exception.status, 502)

    def test_fork_approval_set(self):
        c, out = run(
            "wf_actions_fork_approval_set",
            {"approval_policy": "all_external_contributors"},
            {"approval_policy": "first_time_contributors"},
            {},
            {"approval_policy": "all_external_contributors"},
        )
        self.assertEqual(
            c.calls[1], ("PUT", APPROVAL_PATH, {"approval_policy": "all_external_contributors"})
        )
        self.assertEqual(out, {"approval": {"approval_policy": "all_external_contributors"}})

    def test_fork_workflows_set_preserves_omitted(self):
        pre = dict(FORK_WF)
        sent = {"send_secrets_and_variables": True}
        post = dict(FORK_WF, **sent)
        c, out = run("wf_actions_fork_workflows_set", sent, pre, {}, post)
        self.assertEqual(c.calls[1], ("PUT", FORK_WF_PATH, post))
        self.assertEqual(out, {"fork_workflows": post})

    def test_selected_actions_set_requires_selected_policy(self):
        # Policy is "all": refuse with 409 and no mutation.
        with self.assertRaises(RelayGitHubError) as ctx:
            run(
                "wf_actions_selected_actions_set",
                {"verified_allowed": False},
                permissions(allowed_actions="all"),
            )
        self.assertEqual(ctx.exception.status, 409)

    def test_selected_actions_set_under_selected_policy(self):
        pre = SELECTED
        sent = {"verified_allowed": False}
        post = dict(SELECTED, verified_allowed=False)
        c, out = run(
            "wf_actions_selected_actions_set",
            sent,
            permissions(allowed_actions="selected"),
            pre,
            {},
            post,
        )
        self.assertEqual(c.calls[0], ("GET", PERMISSIONS_PATH, None))
        self.assertEqual(c.calls[1], ("GET", SELECTED_PATH, None))
        self.assertEqual(c.calls[2], ("PUT", SELECTED_PATH, post))
        self.assertEqual(out, {"selected_actions": post})

    def test_workflow_permissions_set(self):
        pre = WF_PERMS
        post = {"default_workflow_permissions": "write", "can_approve_pull_request_reviews": False}
        c, out = run(
            "wf_actions_workflow_permissions_set",
            {"default_workflow_permissions": "write"},
            pre,
            {},
            post,
        )
        self.assertEqual(c.calls[1], ("PUT", WF_PERMS_PATH, post))
        self.assertEqual(out, {"workflow_permissions": post})

    def test_workflow_permissions_org_409_surfaced_asis(self):
        with self.assertRaises(RelayGitHubError) as ctx:
            run(
                "wf_actions_workflow_permissions_set",
                {"default_workflow_permissions": "write"},
                WF_PERMS,
                RelayGitHubError(409, "organization policy"),
            )
        self.assertEqual(ctx.exception.status, 409)


if __name__ == "__main__":
    unittest.main()


class ReapplyRegistrationTest(unittest.TestCase):
    def test_every_setter_is_a_reapply_state_action(self):
        from git_relay.server import _REAPPLY_STATE_ACTIONS

        for action, (_perms, write) in ACTIONS_SETTINGS_SPECS.items():
            if write:
                self.assertIn(action, _REAPPLY_STATE_ACTIONS, action)
