import unittest

from git_relay.actions_policies_verbs import ACTIONS_POLICIES_SPECS
from git_relay.github_client import RelayGitHubError
from git_relay.server import _REAPPLY_STATE_ACTIONS
from git_relay.workflow_verbs import SPECS, Refused, WorkflowVerbs

from .test_workflow_verbs import CEILING, REPO, Client, Minter, Policy

PATH = ".github/workflows/hold-guard.yml"
EVENTS = ["pull_request_target", "workflow_run"]


def run(action, args, *replies):
    c = Client(*replies)
    out = WorkflowVerbs(c, Policy(), "swu-wise", "own", "swu-wise", action, REPO).run(action, args)
    return c, out


def policy_obj(**kw):
    base = {
        "id": 4242,
        "name": "Allow pull_request_target for hold-guard",
        "target": "actions",
        "source_type": "Repository",
        "source": REPO,
        "enforcement": "active",
        "node_id": "RUL_kwDOExample",
        "conditions": {"workflow_path": {"include": [PATH], "exclude": []}},
        "rules": [
            {
                "type": "restrict_action_events",
                "parameters": {"allowed_events": list(EVENTS)},
            }
        ],
        "created_at": "2026-12-14T00:00:00Z",
        "updated_at": "2026-12-14T00:00:00Z",
    }
    base.update(kw)
    return base


def summary_obj(**kw):
    """The list shape:  the documented list answer may omit conditions and
    rules, and inherited policies name their own source."""
    base = policy_obj()
    base.pop("conditions")
    base.pop("rules")
    base.update(kw)
    return base


class NotFound(Client):
    def _call(self, *a, **kw):
        self.calls.append(a)
        raise RelayGitHubError(404, "not found")


class ActionsPoliciesVerbs(unittest.TestCase):
    def test_registered(self):
        for action, (perms, write) in ACTIONS_POLICIES_SPECS.items():
            self.assertIn(action, SPECS)
            self.assertTrue(hasattr(WorkflowVerbs, action))
            # Every endpoint in this family documents Administration
            # (write), reads included.
            self.assertEqual(perms, {"administration": "write"})
            if write:
                self.assertIn(action, _REAPPLY_STATE_ACTIONS)
            else:
                self.assertNotIn(action, _REAPPLY_STATE_ACTIONS)
        self.assertFalse(SPECS["wf_actions_policies"][1])
        self.assertFalse(SPECS["wf_actions_policy_get"][1])
        self.assertTrue(SPECS["wf_actions_policy_create"][1])
        self.assertTrue(SPECS["wf_actions_policy_delete"][1])

    # -- list ---------------------------------------------------------------

    def test_list_empty_is_a_definite_answer(self):
        c, out = run("wf_actions_policies", {"repo": REPO}, {"total_count": 0, "policies": []})
        self.assertEqual(
            c.calls[0][0:2], ("GET", f"/repos/{REPO}/actions/policies?per_page=100&page=1")
        )
        self.assertEqual(out, {"total_count": 0, "policies": []})

    def test_list_projects_summaries_and_inherited(self):
        own = summary_obj()
        inherited = summary_obj(
            id=77, name="Org baseline", source_type="Organization", source="example-org"
        )
        c, out = run(
            "wf_actions_policies",
            {"repo": REPO},
            {"total_count": 2, "policies": [own, inherited]},
        )
        self.assertEqual(out["total_count"], 2)
        self.assertEqual([row["id"] for row in out["policies"]], [4242, 77])
        self.assertIsNone(out["policies"][0]["conditions"])
        self.assertIsNone(out["policies"][0]["rules"])
        self.assertEqual(out["policies"][1]["source_type"], "Organization")

    def test_list_without_parents_passes_the_flag(self):
        c, out = run(
            "wf_actions_policies",
            {"repo": REPO, "has_parents": False},
            {"total_count": 0, "policies": []},
        )
        self.assertIn("has_parents=false", c.calls[0][1])

    def test_list_malformed_fails_closed(self):
        with self.assertRaises(RelayGitHubError):
            run(
                "wf_actions_policies",
                {"repo": REPO},
                {"total_count": 1, "policies": [summary_obj(enforcement="loud")]},
            )

    def test_list_count_mismatch_fails_closed(self):
        with self.assertRaises(RelayGitHubError):
            run(
                "wf_actions_policies",
                {"repo": REPO},
                {"total_count": 2, "policies": [summary_obj()]},
            )

    # -- read one -------------------------------------------------------------

    def test_policy_get(self):
        c, out = run("wf_actions_policy_get", {"repo": REPO, "policy_id": 4242}, policy_obj())
        self.assertEqual(c.calls[0][0:2], ("GET", f"/repos/{REPO}/actions/policies/4242"))
        view = out["policy"]
        self.assertEqual(view["conditions"]["workflow_path"]["include"], [PATH])
        self.assertEqual(
            view["rules"][0]["parameters"]["allowed_events"], EVENTS
        )

    def test_policy_get_missing_is_a_definite_answer(self):
        c = NotFound()
        out = WorkflowVerbs(
            c, Policy(), "swu-wise", "own", "swu-wise", "wf_actions_policy_get", REPO
        ).run("wf_actions_policy_get", {"repo": REPO, "policy_id": 9999})
        self.assertEqual(out, {"policy": None})

    def test_policy_get_unknown_rule_type_fails_closed(self):
        with self.assertRaises(RelayGitHubError):
            run(
                "wf_actions_policy_get",
                {"repo": REPO, "policy_id": 4242},
                policy_obj(rules=[{"type": "restrict_something_else", "parameters": {}}]),
            )

    def test_policy_get_unknown_event_fails_closed(self):
        with self.assertRaises(RelayGitHubError):
            run(
                "wf_actions_policy_get",
                {"repo": REPO, "policy_id": 4242},
                policy_obj(
                    rules=[
                        {
                            "type": "restrict_action_events",
                            "parameters": {"allowed_events": ["teleport"]},
                        }
                    ]
                ),
            )

    # -- create -----------------------------------------------------------------

    def test_create_is_fenced_to_one_workflow_and_read_back(self):
        created = policy_obj()
        c, out = run(
            "wf_actions_policy_create",
            {
                "repo": REPO,
                "name": "Allow pull_request_target for hold-guard",
                "enforcement": "active",
                "workflow_path": PATH,
                "allowed_events": list(EVENTS),
            },
            {"id": 4242},
            created,
        )
        self.assertEqual(c.calls[0][0:2], ("POST", f"/repos/{REPO}/actions/policies"))
        body = c.calls[0][2]
        self.assertEqual(
            body,
            {
                "name": "Allow pull_request_target for hold-guard",
                "enforcement": "active",
                "conditions": {"workflow_path": {"include": [PATH], "exclude": []}},
                "rules": [
                    {
                        "type": "restrict_action_events",
                        "parameters": {"allowed_events": EVENTS},
                    }
                ],
            },
        )
        self.assertEqual(c.calls[1][0:2], ("GET", f"/repos/{REPO}/actions/policies/4242"))
        # The read-back matches what was created, field for field.
        view = out["policy"]
        self.assertEqual(view["id"], 4242)
        self.assertEqual(view["source_type"], "Repository")
        self.assertEqual(view["name"], body["name"])
        self.assertEqual(view["enforcement"], body["enforcement"])
        self.assertEqual(view["conditions"]["workflow_path"]["include"], [PATH])
        self.assertEqual(
            view["rules"][0]["parameters"]["allowed_events"],
            body["rules"][0]["parameters"]["allowed_events"],
        )

    def test_create_refuses_anything_but_one_exact_workflow_file(self):
        for bad_path in (
            ".github/workflows/*.yml",
            ".github/workflows/",
            "~ALL",
            "hold-guard.yml",
            ".github/workflows/../hold-guard.yml",
            ".github/workflows/hold-guard.yml/extra",
            ".github/workflows/hold-guard.txt",
        ):
            c = Client()
            with self.assertRaises(Refused, msg=bad_path):
                WorkflowVerbs(
                    c, Policy(), "swu-wise", "own", "swu-wise", "wf_actions_policy_create", REPO
                ).run(
                    "wf_actions_policy_create",
                    {
                        "repo": REPO,
                        "name": "x",
                        "enforcement": "active",
                        "workflow_path": bad_path,
                        "allowed_events": ["pull_request_target"],
                    },
                )
            self.assertEqual(c.calls, [], bad_path)

    def test_create_refuses_unknown_or_empty_events(self):
        for bad_events in ([], ["teleport"], "pull_request_target"):
            with self.assertRaises(Refused, msg=repr(bad_events)):
                run(
                    "wf_actions_policy_create",
                    {
                        "repo": REPO,
                        "name": "x",
                        "enforcement": "active",
                        "workflow_path": PATH,
                        "allowed_events": bad_events,
                    },
                )

    def test_create_dedupes_events_before_the_maximum(self):
        # More copies of one valid event than the maximum is a valid ask:
        # duplicates drop first, and the unique set is what is judged.
        created = policy_obj(
            rules=[
                {
                    "type": "restrict_action_events",
                    "parameters": {"allowed_events": ["pull_request_target"]},
                }
            ]
        )
        c, out = run(
            "wf_actions_policy_create",
            {
                "repo": REPO,
                "name": "Allow pull_request_target for hold-guard",
                "enforcement": "active",
                "workflow_path": PATH,
                "allowed_events": ["pull_request_target"] * 40,
            },
            {"id": 4242},
            created,
        )
        self.assertEqual(out["policy"]["id"], 4242)
        self.assertEqual(
            c.calls[0][2]["rules"][0]["parameters"]["allowed_events"],
            ["pull_request_target"],
        )

    def test_create_verification_mismatch_is_unknown(self):
        with self.assertRaises(RelayGitHubError) as caught:
            run(
                "wf_actions_policy_create",
                {
                    "repo": REPO,
                    "name": "Allow pull_request_target for hold-guard",
                    "enforcement": "active",
                    "workflow_path": PATH,
                    "allowed_events": list(EVENTS),
                },
                {"id": 4242},
                policy_obj(enforcement="disabled"),
            )
        self.assertEqual(caught.exception.status, 502)

    def test_create_verification_widened_scope_is_unknown(self):
        widened = policy_obj()
        widened["conditions"] = {
            "workflow_path": {"include": [PATH, ".github/workflows/other.yml"], "exclude": []}
        }
        with self.assertRaises(RelayGitHubError) as caught:
            run(
                "wf_actions_policy_create",
                {
                    "repo": REPO,
                    "name": "Allow pull_request_target for hold-guard",
                    "enforcement": "active",
                    "workflow_path": PATH,
                    "allowed_events": list(EVENTS),
                },
                {"id": 4242},
                widened,
            )
        self.assertEqual(caught.exception.status, 502)

    def test_create_verification_extra_rule_is_unknown(self):
        extra = policy_obj()
        extra["rules"] = extra["rules"] + [{"type": "require_lockfile"}]
        with self.assertRaises(RelayGitHubError) as caught:
            run(
                "wf_actions_policy_create",
                {
                    "repo": REPO,
                    "name": "Allow pull_request_target for hold-guard",
                    "enforcement": "active",
                    "workflow_path": PATH,
                    "allowed_events": list(EVENTS),
                },
                {"id": 4242},
                extra,
            )
        self.assertEqual(caught.exception.status, 502)

    # -- delete -----------------------------------------------------------------

    def test_delete_fenced_and_verified(self):
        class DeleteClient(Client):
            def _call(self, method, path, payload=None, bearer=None, **kw):
                self.calls.append((method, path, payload, bearer))
                if method == "DELETE":
                    return {}
                if len(self.calls) >= 3:
                    raise RelayGitHubError(404, "not found")
                return policy_obj()

        c = DeleteClient()
        out = WorkflowVerbs(
            c, Policy(), "swu-wise", "own", "swu-wise", "wf_actions_policy_delete", REPO
        ).run(
            "wf_actions_policy_delete",
            {
                "repo": REPO,
                "policy_id": 4242,
                "expected_name": "Allow pull_request_target for hold-guard",
                "expected_enforcement": "active",
            },
        )
        self.assertEqual([call[0] for call in c.calls], ["GET", "DELETE", "GET"])
        self.assertEqual(c.calls[1][1], f"/repos/{REPO}/actions/policies/4242")
        self.assertTrue(out["deleted"])
        self.assertEqual(out["policy"]["id"], 4242)

    def test_delete_fence_refusal_writes_nothing(self):
        client = Client(policy_obj())
        with self.assertRaises(Refused):
            WorkflowVerbs(
                client, Policy(), "swu-wise", "own", "swu-wise", "wf_actions_policy_delete", REPO
            ).run(
                "wf_actions_policy_delete",
                {
                    "repo": REPO,
                    "policy_id": 4242,
                    "expected_name": "Some other policy",
                    "expected_enforcement": "active",
                },
            )
        self.assertEqual([call[0] for call in client.calls], ["GET"])

    def test_delete_already_absent_reports_not_deleted(self):
        c = NotFound()
        out = WorkflowVerbs(
            c, Policy(), "swu-wise", "own", "swu-wise", "wf_actions_policy_delete", REPO
        ).run(
            "wf_actions_policy_delete",
            {
                "repo": REPO,
                "policy_id": 9999,
                "expected_name": "gone",
                "expected_enforcement": "active",
            },
        )
        self.assertEqual(out, {"policy": None, "deleted": False})
        self.assertEqual(len(c.calls), 1)

    def test_delete_verify_still_present_is_unknown(self):
        with self.assertRaises(RelayGitHubError) as caught:
            run(
                "wf_actions_policy_delete",
                {
                    "repo": REPO,
                    "policy_id": 4242,
                    "expected_name": "Allow pull_request_target for hold-guard",
                    "expected_enforcement": "active",
                },
                policy_obj(),
                {},
                policy_obj(),
            )
        self.assertEqual(caught.exception.status, 502)

    # -- mint treatment -----------------------------------------------------------

    def test_list_mints_administration_write(self):
        # GitHub documents Administration (write) for the list endpoint
        # itself, so the read's construction mint asks for write - the
        # wf_ruleset_get treatment.  The action itself stays a read.
        client = Client({"total_count": 0, "policies": []})
        minter = Minter()
        ceiling = {**CEILING, "administration": "write"}
        handle = WorkflowVerbs.for_action(
            client, Policy(ceiling), minter, "swu-wise", "wf_actions_policies", REPO
        )
        out = handle.run("wf_actions_policies", {"repo": REPO})
        self.assertEqual(minter.calls[0][2], {"administration": "write", "metadata": "read"})
        self.assertEqual(out, {"total_count": 0, "policies": []})
        self.assertFalse(SPECS["wf_actions_policies"][1])


if __name__ == "__main__":
    unittest.main()
