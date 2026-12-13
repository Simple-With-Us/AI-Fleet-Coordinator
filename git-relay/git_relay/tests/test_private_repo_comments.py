"""Private-repo comment fallback preserving the live 2026-12-04 behavior.

Owner direction 2026-12-04 (recovered from the live relay tree): on private
repositories, comments go out under the owner account with the seat's
bracketed tag kept in the body; the fallback fires on a 403 (workflow verbs)
or on a verified private visibility read (comment_pr/reply_thread routes).
"""

import os
import tempfile
import unittest

try:
    from .test_git_relay import SEATS_JSON, StubClient
    from .test_workflow_verbs import CEILING, REPO, Client, Minter, Policy
except ImportError:
    from test_git_relay import SEATS_JSON, StubClient
    from test_workflow_verbs import CEILING, REPO, Client, Minter, Policy

from git_relay.audit import AuditLog
from git_relay.github_client import RelayGitHubError
from git_relay.policy import SeatPolicy
from git_relay.server import Relay
from git_relay.workflow_verbs import WorkflowVerbs

ISSUE = {"id": 44, "number": 3, "state": "open", "title": "t", "updated_at": "u", "html_url": "h"}
COMMENT = {"id": 9, "html_url": "https://x/c/9"}


class TagPolicy(Policy):
    def apply_title_tag(self, seat, title):
        return "[ECHO] " + title, True


class FailFirstPost(Client):
    def __init__(self, *replies, status=403):
        super().__init__(*replies)
        self.status = status
        self.failed = False

    def _call(
        self,
        method,
        path,
        payload=None,
        bearer=None,
        expected_status=None,
        allow_empty_object=False,
    ):
        if method == "POST" and not self.failed:
            self.failed = True
            raise RelayGitHubError(self.status, "upstream refusal")
        return super()._call(method, path, payload, bearer, expected_status, allow_empty_object)


class FailFirstGet(Client):
    def __init__(self, *replies, status=403):
        super().__init__(*replies)
        self.status = status
        self.failed = False

    def _call(
        self,
        method,
        path,
        payload=None,
        bearer=None,
        expected_status=None,
        allow_empty_object=False,
    ):
        if method == "GET" and not self.failed:
            self.failed = True
            raise RelayGitHubError(self.status, "upstream refusal")
        return super()._call(method, path, payload, bearer, expected_status, allow_empty_object)


class WorkflowFallbackTests(unittest.TestCase):
    def run_action(self, action, args, client, allowed=True):
        ceiling = {**CEILING, "organization_administration": "read"}
        handle = WorkflowVerbs.for_action(
            client, TagPolicy(ceiling, allowed), Minter(), "swu-wise", action, REPO
        )
        return handle.run(action, {"repo": REPO, **args}), client

    def test_issue_comment_falls_back_on_403_with_tag(self):
        client = FailFirstPost(ISSUE, COMMENT)
        client.issues_fallback_token = "classic-owner-token"
        out, client = self.run_action("wf_issue_comment", {"number": 3, "body": "hello"}, client)
        self.assertEqual(out["comment"]["id"], 9)
        methods = [(c[0], c[1]) for c in client.calls]
        self.assertEqual(
            methods,
            [
                ("GET", "/repos/" + REPO + "/issues/3"),
                ("POST", "/repos/" + REPO + "/issues/3/comments"),
            ],
        )
        post = client.calls[1]
        self.assertEqual(post[2], {"body": "[ECHO] hello"})
        self.assertEqual(post[3], "classic-owner-token")

    def test_issue_comment_non_403_keeps_original_classification(self):
        client = FailFirstPost(ISSUE, COMMENT, status=422)
        client.issues_fallback_token = "classic-owner-token"
        with self.assertRaises(RelayGitHubError):
            self.run_action("wf_issue_comment", {"number": 3, "body": "hello"}, client)

    def test_issue_comments_read_retries_on_403(self):
        client = FailFirstGet([{"id": 5, "body": "c"}])
        client.issues_fallback_token = "classic-owner-token"
        out, client = self.run_action("wf_issue_comments", {"number": 3}, client)
        self.assertEqual(len(out["comments"]), 1)
        # The refused first attempt is unrecorded; the retry is the one call.
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0][3], "classic-owner-token")

    def test_issue_comments_read_non_403_raises(self):
        client = FailFirstGet([], status=500)
        client.issues_fallback_token = "classic-owner-token"
        with self.assertRaises(RelayGitHubError):
            self.run_action("wf_issue_comments", {"number": 3}, client)


class VisibilityStub(StubClient):
    def __init__(self, private, fail=False):
        super().__init__()
        self.private = private
        self.fail = fail
        self.visibility_calls = []

    def _call(
        self,
        method,
        path,
        payload=None,
        bearer=None,
        expected_status=None,
        allow_empty_object=False,
    ):
        self.visibility_calls.append((method, path, bearer))
        if self.fail:
            raise RelayGitHubError(500, "unavailable")
        return {"private": self.private}


class PrivateCommentRouteTests(unittest.TestCase):
    def relay(self, client):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Relay(SeatPolicy(SEATS_JSON), client, AuditLog(os.path.join(tmp.name, "a.jsonl")))

    def test_private_repo_routes_to_owner_with_tag(self):
        client = VisibilityStub(private=True)
        client.issues_fallback_token = "classic-owner-token"
        body, bearer = self.relay(client)._private_comment_route(
            "swu-echo", "example/fixture-repo", "app-token", "note"
        )
        self.assertTrue(body.startswith("[ECHO]"), body)
        self.assertIn("note", body)
        self.assertEqual(bearer, "classic-owner-token")
        self.assertEqual(client.visibility_calls[0][2], "classic-owner-token")

    def test_public_repo_keeps_app_path(self):
        client = VisibilityStub(private=False)
        client.issues_fallback_token = "classic-owner-token"
        body, bearer = self.relay(client)._private_comment_route(
            "swu-echo", "example/fixture-repo", "app-token", "note"
        )
        self.assertEqual((body, bearer), ("note", "app-token"))

    def test_failed_visibility_read_keeps_app_path(self):
        client = VisibilityStub(private=True, fail=True)
        client.issues_fallback_token = "classic-owner-token"
        body, bearer = self.relay(client)._private_comment_route(
            "swu-echo", "example/fixture-repo", "app-token", "note"
        )
        self.assertEqual((body, bearer), ("note", "app-token"))


if __name__ == "__main__":
    unittest.main()
