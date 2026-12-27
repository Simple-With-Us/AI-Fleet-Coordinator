import unittest

from git_relay.github_client import RelayGitHubError
from git_relay.protection_verbs import PROTECTION_SPECS
from git_relay.server import _REAPPLY_STATE_ACTIONS
from git_relay.workflow_verbs import SPECS, Refused, WorkflowVerbs

from .test_workflow_verbs import CEILING, REPO, SHA, Client, Minter, Policy


def run(action, args, *replies):
    c = Client(*replies)
    out = WorkflowVerbs(c, Policy(), "swu-wise", "own", "swu-wise", action, REPO).run(action, args)
    return c, out


def ruleset_obj(**kw):
    base = {
        "id": 20961344,
        "name": "default-main-protection",
        "target": "branch",
        "source_type": "Repository",
        "source": REPO,
        "enforcement": "active",
        "node_id": "RRS_kwDOExample",
        "current_user_can_bypass": "never",
        "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
        "bypass_actors": [],
        "rules": [
            {"type": "deletion"},
            {"type": "non_fast_forward"},
            {
                "type": "pull_request",
                "parameters": {
                    "required_approving_review_count": 0,
                    "dismiss_stale_reviews_on_push": False,
                    "require_code_owner_review": False,
                    "require_last_push_approval": False,
                    "required_reviewers": None,
                    "allowed_merge_methods": ["merge", "squash", "rebase"],
                },
            },
            {
                "type": "required_status_checks",
                "parameters": {
                    "required_status_checks": [
                        {"context": "test", "integration_id": 123},
                        {"context": "gitleaks"},
                    ],
                    "strict_required_status_checks_policy": False,
                    "do_not_enforce_on_create": False,
                },
            },
        ],
        "created_at": "2026-11-01T00:00:00Z",
        "updated_at": "2026-11-02T00:00:00Z",
    }
    base.update(kw)
    return base


def org_ruleset_obj(**kw):
    base = ruleset_obj(id=25342652, name="org-default-main-protection")
    base.update({"source_type": "Organization", "source": "Simple-With-Us"})
    base.update(kw)
    return base


def protection_obj(**kw):
    base = {
        "required_status_checks": {
            "strict": True,
            "contexts": ["test"],
            "checks": [{"context": "test", "app_id": 123}],
        },
        "enforce_admins": {"enabled": False},
        "required_pull_request_reviews": {
            "required_approving_review_count": 1,
            "dismiss_stale_reviews": True,
            "require_code_owner_reviews": False,
            "require_last_push_approval": False,
        },
        "restrictions": {
            "users": [{"login": "jaywedgeworth22"}],
            "teams": [],
            "apps": [{"slug": "swu-rob"}],
        },
        "required_linear_history": {"enabled": False},
        "allow_force_pushes": {"enabled": False},
        "allow_deletions": {"enabled": False},
        "block_creations": {"enabled": False},
        "required_conversation_resolution": {"enabled": True},
        "lock_branch": {"enabled": False},
        "allow_fork_syncing": {"enabled": False},
    }
    base.update(kw)
    return base


class ProtectionVerbs(unittest.TestCase):
    def test_registered(self):
        for action, (_p, write) in PROTECTION_SPECS.items():
            self.assertIn(action, SPECS)
            self.assertTrue(hasattr(WorkflowVerbs, action))
            if write and action != "wf_ref_force_update":
                self.assertIn(action, _REAPPLY_STATE_ACTIONS)
        # Ref moves are one-shot, like wf_branch_update:  never reapplied.
        self.assertNotIn("wf_ref_force_update", _REAPPLY_STATE_ACTIONS)

    def test_branch_protection_get(self):
        c, out = run("wf_branch_protection_get", {"repo": REPO, "branch": "main"}, protection_obj())
        self.assertEqual(c.calls[0][0:2], ("GET", f"/repos/{REPO}/branches/main/protection"))
        view = out["protection"]
        self.assertFalse(view["allow_force_pushes"])
        self.assertFalse(view["enforce_admins"])
        self.assertEqual(view["required_status_checks"]["contexts"], ["test"])
        self.assertEqual(view["required_status_checks"]["checks"][0]["app_id"], 123)
        self.assertEqual(view["restrictions"]["users"], ["jaywedgeworth22"])
        self.assertEqual(view["restrictions"]["apps"], ["swu-rob"])

    def test_branch_protection_get_unprotected_branch(self):
        class NotFound(Client):
            def _call(self, *a, **kw):
                raise RelayGitHubError(404, "not found")

        c = NotFound()
        out = WorkflowVerbs(
            c, Policy(), "swu-wise", "own", "swu-wise", "wf_branch_protection_get", REPO
        ).run("wf_branch_protection_get", {"repo": REPO, "branch": "scratch"})
        self.assertEqual(out, {"branch": "scratch", "protection": None})

    def test_branch_protection_get_malformed_fails_closed(self):
        with self.assertRaises(RelayGitHubError):
            run(
                "wf_branch_protection_get",
                {"repo": REPO, "branch": "main"},
                protection_obj(allow_force_pushes={"enabled": "no"}),
            )

    def test_ruleset_get(self):
        c, out = run("wf_ruleset_get", {"repo": REPO, "ruleset_id": 20961344}, ruleset_obj())
        self.assertEqual(c.calls[0][0:2], ("GET", f"/repos/{REPO}/rulesets/20961344"))
        view = out["ruleset"]
        self.assertEqual(view["enforcement"], "active")
        self.assertEqual(view["conditions"]["ref_name"]["include"], ["~DEFAULT_BRANCH"])
        types = [row["type"] for row in view["rules"]]
        self.assertEqual(types, ["deletion", "non_fast_forward", "pull_request", "required_status_checks"])
        checks = view["rules"][3]["parameters"]["required_status_checks"]
        self.assertEqual(checks[0], {"context": "test", "integration_id": 123})
        self.assertIsNone(checks[1]["integration_id"])

    def test_ruleset_get_update_rule_parameters_and_deploy_key_actor(self):
        obj = ruleset_obj(
            rules=[
                {"type": "update", "parameters": {"update_allows_fetch_and_merge": True}},
                {"type": "creation"},
            ],
            bypass_actors=[{"actor_id": None, "actor_type": "DeployKey", "bypass_mode": "always"}],
        )
        _c, out = run("wf_ruleset_get", {"repo": REPO, "ruleset_id": 20961344}, obj)
        self.assertEqual(
            out["ruleset"]["rules"][0]["parameters"], {"update_allows_fetch_and_merge": True}
        )
        self.assertEqual(out["ruleset"]["bypass_actors"][0]["actor_type"], "DeployKey")
        bad = ruleset_obj(rules=[{"type": "update", "parameters": {"update_allows_fetch_and_merge": "yes"}}])
        with self.assertRaises(RelayGitHubError):
            run("wf_ruleset_get", {"repo": REPO, "ruleset_id": 20961344}, bad)

    def test_ruleset_get_unknown_rule_type_fails_closed(self):
        bad = ruleset_obj(rules=[{"type": "not_a_rule"}])
        with self.assertRaises(RelayGitHubError):
            run("wf_ruleset_get", {"repo": REPO, "ruleset_id": 20961344}, bad)

    def test_ruleset_get_wrong_source_type_fails_closed(self):
        with self.assertRaises(RelayGitHubError):
            run("wf_ruleset_get", {"repo": REPO, "ruleset_id": 1}, org_ruleset_obj())

    def test_ruleset_get_mints_administration_write(self):
        # GitHub answers the repo ruleset read 502 under an administration:
        # read mint and accepts it under the enforcement set's write mint, so
        # the read's construction mint asks for write - the same treatment,
        # proven live 2026-12-03.  The action itself stays a read.
        client = Client(ruleset_obj())
        minter = Minter()
        ceiling = {**CEILING, "administration": "write"}
        handle = WorkflowVerbs.for_action(
            client, Policy(ceiling), minter, "swu-wise", "wf_ruleset_get", REPO
        )
        out = handle.run("wf_ruleset_get", {"repo": REPO, "ruleset_id": 20961344})
        self.assertEqual(
            minter.calls[0][2], {"administration": "write", "metadata": "read"}
        )
        self.assertEqual(client.calls[0][0:2], ("GET", f"/repos/{REPO}/rulesets/20961344"))
        self.assertEqual(out["ruleset"]["enforcement"], "active")
        self.assertFalse(SPECS["wf_ruleset_get"][1])

    def test_org_ruleset_get(self):
        c, out = run("wf_org_ruleset_get", {"repo": REPO, "ruleset_id": 25342652}, org_ruleset_obj())
        self.assertEqual(c.calls[0][0:2], ("GET", "/orgs/Simple-With-Us/rulesets/25342652"))
        self.assertEqual(out["ruleset"]["source_type"], "Organization")

    def test_org_ruleset_get_mints_through_namespace_route(self):
        class NamespaceMinter(Minter):
            def __init__(self):
                super().__init__()
                self.namespace_calls = []

            def token_for_namespace(self, slug, owner, kind):
                self.namespace_calls.append((slug, owner, kind))
                return "org-namespace-bearer"

        client = Client(org_ruleset_obj())
        minter = NamespaceMinter()
        handle = WorkflowVerbs.for_action(
            client, Policy(), minter, "swu-wise", "wf_org_ruleset_get", REPO
        )
        out = handle.run("wf_org_ruleset_get", {"repo": REPO, "ruleset_id": 25342652})
        # A repo-installation organization_administration read mint is
        # refused 403 by the org endpoint, so the read mints the fixed pair
        # through token_for_namespace for the repo's owner org - the org
        # enforcement set's route - and the construction mint asked only
        # for metadata read.
        self.assertEqual(minter.namespace_calls, [("swu-wise", "Simple-With-Us", "org")])
        self.assertEqual(minter.calls[0][2], {"metadata": "read"})
        self.assertEqual(client.calls[0][3], "org-namespace-bearer")
        self.assertEqual(out["ruleset"]["source_type"], "Organization")

    def test_enforcement_set(self):
        before = ruleset_obj()
        after = ruleset_obj(enforcement="disabled")
        c, out = run(
            "wf_ruleset_enforcement_set",
            {
                "repo": REPO,
                "ruleset_id": 20961344,
                "enforcement": "disabled",
                "expected_enforcement": "active",
            },
            before,
            {},
            after,
        )
        self.assertEqual(c.calls[1][0:2], ("PUT", f"/repos/{REPO}/rulesets/20961344"))
        body = c.calls[1][2]
        self.assertEqual(body["enforcement"], "disabled")
        self.assertEqual(body["name"], "default-main-protection")
        # The current rules ride along verbatim:  nothing can be cleared by
        # a reading of the update contract the caller did not intend.
        self.assertEqual(body["rules"], before["rules"])
        self.assertEqual(out["ruleset"]["enforcement"], "disabled")

    def test_enforcement_set_fence_refusal(self):
        with self.assertRaises(Refused):
            run(
                "wf_ruleset_enforcement_set",
                {
                    "repo": REPO,
                    "ruleset_id": 20961344,
                    "enforcement": "disabled",
                    "expected_enforcement": "evaluate",
                },
                ruleset_obj(),
            )

    def test_enforcement_set_already_at_desired_writes_nothing(self):
        c, out = run(
            "wf_ruleset_enforcement_set",
            {
                "repo": REPO,
                "ruleset_id": 20961344,
                "enforcement": "disabled",
                "expected_enforcement": "active",
            },
            ruleset_obj(enforcement="disabled"),
        )
        self.assertEqual(len(c.calls), 1)
        self.assertEqual(out["ruleset"]["enforcement"], "disabled")

    def test_org_enforcement_set(self):
        c, out = run(
            "wf_org_ruleset_enforcement_set",
            {
                "repo": REPO,
                "ruleset_id": 25342652,
                "enforcement": "disabled",
                "expected_enforcement": "active",
            },
            org_ruleset_obj(),
            {},
            org_ruleset_obj(enforcement="disabled"),
        )
        self.assertEqual(c.calls[1][0:2], ("PUT", "/orgs/Simple-With-Us/rulesets/25342652"))
        self.assertEqual(out["ruleset"]["enforcement"], "disabled")

    def test_org_enforcement_set_mints_through_namespace_route(self):
        class NamespaceMinter(Minter):
            def __init__(self):
                super().__init__()
                self.namespace_calls = []

            def token_for_namespace(self, slug, owner, kind):
                self.namespace_calls.append((slug, owner, kind))
                return "org-namespace-bearer"

        client = Client(
            org_ruleset_obj(),
            {},
            org_ruleset_obj(enforcement="disabled"),
        )
        minter = NamespaceMinter()
        handle = WorkflowVerbs.for_action(
            client, Policy(), minter, "swu-wise", "wf_org_ruleset_enforcement_set", REPO
        )
        out = handle.run(
            "wf_org_ruleset_enforcement_set",
            {
                "repo": REPO,
                "ruleset_id": 25342652,
                "enforcement": "disabled",
                "expected_enforcement": "active",
            },
        )
        # The fixed pair mints through token_for_namespace for the repo's
        # owner org (the create_repo route), never through token_for:  the
        # construction mint asked only for metadata read.
        self.assertEqual(minter.namespace_calls, [("swu-wise", "Simple-With-Us", "org")])
        self.assertEqual(minter.calls[0][2], {"metadata": "read"})
        self.assertEqual(client.calls[0][3], "org-namespace-bearer")
        self.assertEqual(client.calls[1][3], "org-namespace-bearer")
        self.assertEqual(out["ruleset"]["enforcement"], "disabled")

    def test_ruleset_create(self):
        created = ruleset_obj(id=777)
        c, out = run(
            "wf_ruleset_create",
            {
                "repo": REPO,
                "name": "default-main-protection",
                "enforcement": "active",
                "target": "branch",
                "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
                "rules": created["rules"],
            },
            {"id": 777},
            created,
        )
        self.assertEqual(c.calls[0][0:2], ("POST", f"/repos/{REPO}/rulesets"))
        body = c.calls[0][2]
        self.assertEqual(set(body), {"name", "enforcement", "target", "conditions", "rules"})
        self.assertEqual(c.calls[1][0:2], ("GET", f"/repos/{REPO}/rulesets/777"))
        self.assertEqual(out["ruleset"]["id"], 777)

    def test_ruleset_create_minimal_groups(self):
        created = ruleset_obj(id=778, rules=[], conditions=None)
        c, out = run(
            "wf_ruleset_create",
            {"repo": REPO, "name": "default-main-protection", "enforcement": "active"},
            {"id": 778},
            created,
        )
        self.assertEqual(set(c.calls[0][2]), {"name", "enforcement"})
        self.assertEqual(out["ruleset"]["id"], 778)

    def test_ruleset_create_missing_enforcement_refused(self):
        with self.assertRaises(Refused):
            run("wf_ruleset_create", {"repo": REPO, "name": "x"})

    def test_ruleset_create_verification_mismatch_is_unknown(self):
        with self.assertRaises(RelayGitHubError) as caught:
            run(
                "wf_ruleset_create",
                {"repo": REPO, "name": "default-main-protection", "enforcement": "active"},
                {"id": 779},
                ruleset_obj(id=779, enforcement="disabled"),
            )
        self.assertEqual(caught.exception.status, 502)

    def test_org_ruleset_create(self):
        created = org_ruleset_obj(id=780)
        c, out = run(
            "wf_org_ruleset_create",
            {"repo": REPO, "name": "org-default-main-protection", "enforcement": "active"},
            {"id": 780},
            created,
        )
        self.assertEqual(c.calls[0][0:2], ("POST", "/orgs/Simple-With-Us/rulesets"))
        self.assertEqual(out["ruleset"]["source_type"], "Organization")

    def test_ruleset_update_partial_rules_only(self):
        before = ruleset_obj()
        # The caller edits the existing required_status_checks rule's
        # contexts and sends exactly that rules list.
        sent_rules = [
            row
            if row["type"] != "required_status_checks"
            else {
                "type": "required_status_checks",
                "parameters": {
                    "required_status_checks": [
                        {"context": "test", "integration_id": 123},
                        {"context": "gitleaks"},
                        {"context": "kit-ios-tests"},
                    ],
                    "strict_required_status_checks_policy": False,
                    "do_not_enforce_on_create": False,
                },
            }
            for row in before["rules"]
        ]
        after = ruleset_obj(rules=sent_rules)
        c, out = run(
            "wf_ruleset_update",
            {"repo": REPO, "ruleset_id": 20961344, "rules": sent_rules},
            before,
            {},
            after,
        )
        self.assertEqual(c.calls[1][0:2], ("PUT", f"/repos/{REPO}/rulesets/20961344"))
        body = c.calls[1][2]
        # Partial update:  ONLY the sent group is transmitted, so no omitted
        # group can be read upstream as an instruction to clear it.
        self.assertEqual(set(body), {"rules"})
        self.assertEqual(body["rules"], sent_rules)
        checks = out["ruleset"]["rules"][3]["parameters"]["required_status_checks"]
        self.assertEqual([row["context"] for row in checks], ["test", "gitleaks", "kit-ios-tests"])

    def test_ruleset_update_no_group_refused(self):
        with self.assertRaises(Refused):
            run("wf_ruleset_update", {"repo": REPO, "ruleset_id": 20961344})

    def test_ruleset_update_already_matching_writes_nothing(self):
        c, out = run(
            "wf_ruleset_update",
            {"repo": REPO, "ruleset_id": 20961344, "enforcement": "active"},
            ruleset_obj(),
        )
        self.assertEqual(len(c.calls), 1)
        self.assertEqual(out["ruleset"]["enforcement"], "active")

    def test_ruleset_update_explicit_empty_rules_clears(self):
        c, out = run(
            "wf_ruleset_update",
            {"repo": REPO, "ruleset_id": 20961344, "rules": []},
            ruleset_obj(),
            {},
            ruleset_obj(rules=[]),
        )
        self.assertEqual(c.calls[1][2], {"rules": []})
        self.assertEqual(out["ruleset"]["rules"], [])

    def test_ruleset_update_default_form_comparison(self):
        # The caller omits allowed_merge_methods and do_not_enforce_on_create;
        # the fresh read returns the documented defaults (the full method
        # list, false) and verification must accept them as equal.
        sent_rules = [
            {"type": "deletion"},
            {
                "type": "pull_request",
                "parameters": {"required_approving_review_count": 0},
            },
            {
                "type": "required_status_checks",
                "parameters": {"required_status_checks": [{"context": "test"}]},
            },
        ]
        after_rules = [
            {"type": "deletion"},
            {
                "type": "pull_request",
                "parameters": {
                    "required_approving_review_count": 0,
                    "allowed_merge_methods": ["merge", "squash", "rebase"],
                },
            },
            {
                "type": "required_status_checks",
                "parameters": {
                    "required_status_checks": [{"context": "test"}],
                    "strict_required_status_checks_policy": False,
                    "do_not_enforce_on_create": False,
                },
            },
        ]
        c, out = run(
            "wf_ruleset_update",
            {"repo": REPO, "ruleset_id": 20961344, "rules": sent_rules},
            ruleset_obj(),
            {},
            ruleset_obj(rules=after_rules),
        )
        self.assertEqual(c.calls[1][2], {"rules": sent_rules})
        self.assertEqual(len(out["ruleset"]["rules"]), 3)

    def test_ruleset_update_verification_mismatch_is_unknown(self):
        with self.assertRaises(RelayGitHubError) as caught:
            run(
                "wf_ruleset_update",
                {"repo": REPO, "ruleset_id": 20961344, "name": "renamed-protection"},
                ruleset_obj(),
                {},
                ruleset_obj(),
            )
        self.assertEqual(caught.exception.status, 502)

    def test_ruleset_update_unsent_group_drop_is_unknown(self):
        # The sent group landed, but the fresh read shows a group the caller
        # never sent was changed:  not a success.
        with self.assertRaises(RelayGitHubError) as caught:
            run(
                "wf_ruleset_update",
                {"repo": REPO, "ruleset_id": 20961344, "enforcement": "evaluate"},
                ruleset_obj(),
                {},
                ruleset_obj(enforcement="evaluate", name="someone-elses-rename"),
            )
        self.assertEqual(caught.exception.status, 502)

    def test_ruleset_update_unverifiable_parameter_refused_before_write(self):
        c = Client()
        with self.assertRaises(Refused):
            WorkflowVerbs(
                c, Policy(), "swu-wise", "own", "swu-wise", "wf_ruleset_update", REPO
            ).run(
                "wf_ruleset_update",
                {
                    "repo": REPO,
                    "ruleset_id": 20961344,
                    "rules": [
                        {
                            "type": "pull_request",
                            "parameters": {"require_extra_approval_for_unattributed_changes": True},
                        }
                    ],
                },
            )
        self.assertEqual(c.calls, [])

    def test_ruleset_update_unknown_rule_type_refused(self):
        with self.assertRaises(Refused):
            run(
                "wf_ruleset_update",
                {"repo": REPO, "ruleset_id": 20961344, "rules": [{"type": "not_a_rule"}]},
            )

    def test_org_ruleset_update(self):
        c, out = run(
            "wf_org_ruleset_update",
            {"repo": REPO, "ruleset_id": 25342652, "enforcement": "evaluate"},
            org_ruleset_obj(),
            {},
            org_ruleset_obj(enforcement="evaluate"),
        )
        self.assertEqual(c.calls[1][0:2], ("PUT", "/orgs/Simple-With-Us/rulesets/25342652"))
        self.assertEqual(c.calls[1][2], {"enforcement": "evaluate"})
        self.assertEqual(out["ruleset"]["enforcement"], "evaluate")

    def test_org_ruleset_update_mints_through_namespace_route(self):
        class NamespaceMinter(Minter):
            def __init__(self):
                super().__init__()
                self.namespace_calls = []

            def token_for_namespace(self, slug, owner, kind):
                self.namespace_calls.append((slug, owner, kind))
                return "org-namespace-bearer"

        client = Client(org_ruleset_obj(), {}, org_ruleset_obj(enforcement="evaluate"))
        minter = NamespaceMinter()
        handle = WorkflowVerbs.for_action(
            client, Policy(), minter, "swu-wise", "wf_org_ruleset_update", REPO
        )
        out = handle.run(
            "wf_org_ruleset_update",
            {"repo": REPO, "ruleset_id": 25342652, "enforcement": "evaluate"},
        )
        self.assertEqual(minter.namespace_calls, [("swu-wise", "Simple-With-Us", "org")])
        self.assertEqual(minter.calls[0][2], {"metadata": "read"})
        self.assertEqual(client.calls[1][3], "org-namespace-bearer")
        self.assertEqual(out["ruleset"]["enforcement"], "evaluate")

    def test_force_update_branch(self):
        new = "b" * 40
        c, out = run(
            "wf_ref_force_update",
            {"repo": REPO, "branch": "scratch", "sha": new, "expected_sha": SHA, "rewrite": True},
            {"ref": "refs/heads/scratch", "object": {"sha": SHA, "type": "commit"}},
            {"ref": "refs/heads/scratch", "object": {"sha": new, "type": "commit"}},
        )
        self.assertEqual(c.calls[1][0:2], ("PATCH", f"/repos/{REPO}/git/refs/heads/scratch"))
        self.assertEqual(c.calls[1][2], {"sha": new, "force": True})
        self.assertEqual(out, {"ref": "refs/heads/scratch", "sha": new})

    def test_force_update_tag(self):
        new = "b" * 40
        c, out = run(
            "wf_ref_force_update",
            {"repo": REPO, "tag": "v1", "sha": new, "expected_sha": SHA, "rewrite": True},
            {"ref": "refs/tags/v1", "object": {"sha": SHA, "type": "commit"}},
            {"ref": "refs/tags/v1", "object": {"sha": new, "type": "commit"}},
        )
        self.assertEqual(c.calls[1][0:2], ("PATCH", f"/repos/{REPO}/git/refs/tags/v1"))
        self.assertEqual(out["ref"], "refs/tags/v1")

    def test_force_update_workflow_proof_no_touch_no_elevation(self):
        new = "b" * 40
        t1, t2 = "1" * 40, "2" * 40
        client = Client(
            {"sha": SHA, "tree": {"sha": t1}},
            {"sha": new, "tree": {"sha": t2}},
            {"sha": t1, "truncated": False, "tree": []},
            {"sha": t2, "truncated": False, "tree": []},
            {"ref": "refs/heads/scratch", "object": {"sha": SHA, "type": "commit"}},
            {"ref": "refs/heads/scratch", "object": {"sha": new, "type": "commit"}},
        )
        minter = Minter()
        handle = WorkflowVerbs.for_action(
            client, Policy(), minter, "swu-wise", "wf_ref_force_update", REPO
        )
        out = handle.run(
            "wf_ref_force_update",
            {"repo": REPO, "branch": "scratch", "sha": new, "expected_sha": SHA, "rewrite": True},
        )
        self.assertEqual(out["sha"], new)
        self.assertEqual(len(minter.calls), 1)  # only the construction mint

    def test_force_update_workflow_proof_touch_elevates(self):
        from .test_workflow_verbs import CEILING

        new = "b" * 40
        t1, t2, gh, w1, w2 = "1" * 40, "2" * 40, "3" * 40, "4" * 40, "5" * 40
        github_row = {"path": ".github", "type": "tree", "sha": gh, "mode": "040000"}
        client = Client(
            {"sha": SHA, "tree": {"sha": t1}},
            {"sha": new, "tree": {"sha": t2}},
            {"sha": t1, "truncated": False, "tree": [github_row]},
            {"sha": gh, "truncated": False, "tree": [{"path": "workflows", "type": "tree", "sha": w1, "mode": "040000"}]},
            {"sha": t2, "truncated": False, "tree": [github_row]},
            {"sha": gh, "truncated": False, "tree": [{"path": "workflows", "type": "tree", "sha": w2, "mode": "040000"}]},
            {"ref": "refs/heads/scratch", "object": {"sha": SHA, "type": "commit"}},
            {"ref": "refs/heads/scratch", "object": {"sha": new, "type": "commit"}},
        )
        minter = Minter()
        ceiling = {**CEILING, "workflows": "write"}
        handle = WorkflowVerbs.for_action(
            client, Policy(ceiling), minter, "swu-wise", "wf_ref_force_update", REPO
        )
        out = handle.run(
            "wf_ref_force_update",
            {"repo": REPO, "branch": "scratch", "sha": new, "expected_sha": SHA, "rewrite": True},
        )
        self.assertEqual(out["sha"], new)
        self.assertEqual(len(minter.calls), 2)
        self.assertEqual(
            minter.calls[1][2],
            {"contents": "write", "workflows": "write", "metadata": "read"},
        )

    def test_force_update_refusals(self):
        ref = {"ref": "refs/heads/scratch", "object": {"sha": SHA, "type": "commit"}}
        base = {"repo": REPO, "branch": "scratch", "sha": "b" * 40, "expected_sha": SHA}
        for bad in (
            {},  # no rewrite intent
            {"rewrite": False},
            {"rewrite": "yes"},
            {"tag": "v1"},  # both branch and tag
        ):
            with self.assertRaises(Refused, msg=str(bad)):
                run("wf_ref_force_update", {**base, **bad}, ref, ref)
        with self.assertRaises(Refused):  # neither branch nor tag
            run(
                "wf_ref_force_update",
                {"repo": REPO, "sha": "b" * 40, "expected_sha": SHA, "rewrite": True},
                ref,
            )
        with self.assertRaises(Refused):  # fence mismatch: the ref moved
            run(
                "wf_ref_force_update",
                {**base, "rewrite": True},
                {"ref": "refs/heads/scratch", "object": {"sha": "c" * 40, "type": "commit"}},
            )
        with self.assertRaises(Refused):  # provider names a different ref
            run(
                "wf_ref_force_update",
                {**base, "rewrite": True},
                {"ref": "refs/heads/other", "object": {"sha": SHA, "type": "commit"}},
            )
