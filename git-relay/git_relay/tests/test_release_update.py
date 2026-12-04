import unittest

try:
    from .test_workflow_verbs import REPO, Client, Policy
except ImportError:
    from test_workflow_verbs import REPO, Client, Policy

from git_relay.github_client import RelayGitHubError
from git_relay.workflow_verbs import Refused, WorkflowVerbs

BASE = {"release_id": 4, "name": "n", "body": "b", "draft": False, "prerelease": False}
PATCH_PATH = "/repos/" + REPO + "/releases/4"
LATEST_PATH = "/repos/" + REPO + "/releases/latest"


def handle(client, action="wf_release_update"):
    return WorkflowVerbs(client, Policy(), "swu-wise", "private", "swu-wise", action, REPO)


class ReleaseUpdateMakeLatest(unittest.TestCase):
    def test_without_make_latest_the_payload_is_unchanged(self):
        c = Client({"id": 4})
        handle(c).run("wf_release_update", {"repo": REPO, **BASE})
        self.assertEqual(
            c.calls,
            [
                (
                    "PATCH",
                    PATCH_PATH,
                    {"name": "n", "body": "b", "draft": False, "prerelease": False},
                    "private",
                )
            ],
        )

    def test_make_latest_true_sends_the_string_enum_and_proves_the_slot(self):
        c = Client({"id": 4}, {"id": 4, "tag_name": "v2"})
        handle(c).run("wf_release_update", {"repo": REPO, **BASE, "make_latest": True})
        self.assertEqual(
            c.calls,
            [
                (
                    "PATCH",
                    PATCH_PATH,
                    {
                        "name": "n",
                        "body": "b",
                        "draft": False,
                        "prerelease": False,
                        "make_latest": "true",
                    },
                    "private",
                ),
                ("GET", LATEST_PATH, None, "private"),
            ],
        )

    def test_make_latest_true_with_another_release_latest_is_unverifiable(self):
        c = Client({"id": 4}, {"id": 9, "tag_name": "v9"})
        with self.assertRaises(RelayGitHubError):
            handle(c).run("wf_release_update", {"repo": REPO, **BASE, "make_latest": True})

    def test_make_latest_proof_read_error_is_unverifiable_not_refused(self):
        class RaisingClient(Client):
            def _call(self, method, path, payload=None, bearer=None, **kwargs):
                self.calls.append((method, path, payload, bearer))
                if method == "GET":
                    raise RelayGitHubError(404, "no latest release")
                return {"id": 4}

        c = RaisingClient()
        with self.assertRaises(RelayGitHubError) as caught:
            handle(c).run("wf_release_update", {"repo": REPO, **BASE, "make_latest": True})
        self.assertEqual(caught.exception.status, 502)

    def test_make_latest_false_sends_false_and_reads_nothing_back(self):
        c = Client({"id": 4})
        handle(c).run("wf_release_update", {"repo": REPO, **BASE, "make_latest": False})
        self.assertEqual(len(c.calls), 1)
        self.assertEqual(c.calls[0][2]["make_latest"], "false")

    def test_make_latest_refusals_happen_before_any_network_call(self):
        for extra in (
            {"make_latest": "true"},
            {"make_latest": 1},
            {"make_latest": True, "draft": True},
            {"make_latest": True, "prerelease": True},
        ):
            with self.assertRaises(Refused):
                WorkflowVerbs.check_shape(
                    "wf_release_update", {"repo": REPO, **BASE, **extra}, REPO
                )
        with self.assertRaises(Refused):
            WorkflowVerbs.check_shape(
                "wf_release_update", {"repo": REPO, **BASE, "url": "https://evil.invalid"}, REPO
            )


if __name__ == "__main__":
    unittest.main()
