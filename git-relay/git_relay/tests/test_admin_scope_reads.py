"""Administration-scope read verbs and the read-only mint ceiling extension."""

import unittest

try:
    from .test_workflow_verbs import CEILING, REPO, Client, Minter, Policy
except ImportError:
    from test_workflow_verbs import CEILING, REPO, Client, Minter, Policy

from git_relay.app_tokens import (
    MINT_PERMISSION_CEILING,
    MINT_READ_ONLY_PERMISSIONS,
    mint_permission_allowed,
)
from git_relay.workflow_verbs import SPECS, Refused, RelayGitHubError, WorkflowVerbs

HOOK = {
    "id": 5,
    "name": "web",
    "active": True,
    "events": ["push"],
    "config": {"url": "https://hooks.example.invalid/abc"},
}
KEY = {
    "id": 7,
    "title": "deploy",
    "verified": True,
    "read_only": True,
    "key": "ssh-ed25519 " + "A" * 68,
}
INSTALL = {"id": 21, "app_slug": "swu-wise", "account": {"login": "Simple-With-Us"}}
OTHER_INSTALL = {"id": 22, "app_slug": "swu-echo", "account": {"login": "Simple-With-Us"}}


class MintCeilingTests(unittest.TestCase):
    def test_existing_write_capable_keys_unchanged(self):
        for key in MINT_PERMISSION_CEILING:
            self.assertTrue(mint_permission_allowed(key, "read"), key)
            self.assertTrue(mint_permission_allowed(key, "write"), key)

    def test_new_keys_are_read_only(self):
        for key in MINT_READ_ONLY_PERMISSIONS:
            self.assertTrue(mint_permission_allowed(key, "read"), key)
            self.assertFalse(mint_permission_allowed(key, "write"), key)

    def test_unknown_key_rejected(self):
        self.assertFalse(mint_permission_allowed("bogus", "read"))

    def test_new_verbs_request_exactly_read(self):
        expected = {
            "wf_repo_hooks": {"repository_hooks": "read"},
            "wf_deploy_keys": {"administration": "read"},
            "wf_org_installations": {"organization_administration": "read"},
            "wf_org_installation_audit": {"organization_administration": "read"},
        }
        for action, perms in expected.items():
            self.assertEqual(dict(SPECS[action][0]), perms, action)
            for key, level in perms.items():
                self.assertTrue(mint_permission_allowed(key, level), action)

    def test_no_write_verb_may_use_read_only_keys(self):
        for action, (perms, is_write) in SPECS.items():
            for key, level in perms.items():
                if key in MINT_READ_ONLY_PERMISSIONS:
                    self.assertEqual(level, "read", action)
                    self.assertFalse(is_write, action)


class AdminScopeReadTests(unittest.TestCase):
    def run_action(self, action, args, *replies, allowed=True):
        client = Client(*replies)
        ceiling = {
            **CEILING,
            "administration": "read",
            "repository_hooks": "read",
            "organization_administration": "read",
        }
        handle = WorkflowVerbs.for_action(
            client, Policy(ceiling, allowed), Minter(), "swu-wise", action, REPO
        )
        return handle.run(action, {"repo": REPO, **args}), client

    def test_repo_hooks(self):
        out, client = self.run_action("wf_repo_hooks", {}, [HOOK])
        self.assertEqual(client.calls[0][1], "/repos/" + REPO + "/hooks?per_page=30&page=1")
        self.assertEqual(out["hooks"][0]["url"], "https://hooks.example.invalid/abc")
        self.assertFalse(out["hooks"][0]["url_withheld"])

    def test_repo_hooks_withholds_credential_shaped_url(self):
        hook = dict(HOOK, config={"url": "https://x.invalid/" + "AKIA" + "0" * 16})
        out, _ = self.run_action("wf_repo_hooks", {}, [hook])
        self.assertEqual(out["hooks"][0]["url"], "<withheld: credential-shaped text>")
        self.assertTrue(out["hooks"][0]["url_withheld"])

    def test_repo_hooks_withholds_urls_that_carry_a_credential(self):
        for url in (
            "https://user:pw@hooks.example.invalid/x",
            "https://token@hooks.example.invalid/x",
            "https://hooks.example.invalid/x?token=abc",
            "https://hooks.example.invalid/x#frag",
            "https://hooks.slack.com/services/T1/B2/short",
            "https://discord.com/api/webhooks/1/short",
            "https://hooks.example.invalid/" + "a" * 24,
        ):
            with self.subTest(url=url):
                out, _ = self.run_action("wf_repo_hooks", {}, [dict(HOOK, config={"url": url})])
                self.assertEqual(out["hooks"][0]["url"], "<withheld: credential-shaped text>")
                self.assertTrue(out["hooks"][0]["url_withheld"])

    def test_repo_hooks_keeps_plain_urls(self):
        for url in ("https://hooks.example.invalid/abc", "https://ci.example.invalid/hook/deploy"):
            with self.subTest(url=url):
                out, _ = self.run_action("wf_repo_hooks", {}, [dict(HOOK, config={"url": url})])
                self.assertEqual(out["hooks"][0]["url"], url)
                self.assertFalse(out["hooks"][0]["url_withheld"])

    def test_repo_hooks_refuses_bad_events(self):
        with self.assertRaises(RelayGitHubError):
            self.run_action("wf_repo_hooks", {}, [dict(HOOK, events=[42])])

    def test_deploy_keys(self):
        out, client = self.run_action("wf_deploy_keys", {}, [KEY])
        self.assertEqual(client.calls[0][1], "/repos/" + REPO + "/keys?per_page=30&page=1")
        self.assertEqual(out["deploy_keys"][0]["id"], 7)

    def test_deploy_keys_accepts_trailing_openssh_comment(self):
        commented = dict(KEY, key=KEY["key"] + " ci@host")
        out, client = self.run_action("wf_deploy_keys", {}, [commented])
        self.assertEqual(out["deploy_keys"][0]["id"], 7)
        spaced = dict(KEY, key=KEY["key"] + " ci host laptop")
        out, client = self.run_action("wf_deploy_keys", {}, [spaced])
        self.assertEqual(out["deploy_keys"][0]["id"], 7)
        for bad in (" x\ny", " x\x00", " " + "c" * 101, " é"):
            with self.assertRaises(RelayGitHubError):
                self.run_action("wf_deploy_keys", {}, [dict(KEY, key=KEY["key"] + bad)])

    def test_deploy_keys_accepts_ecdsa_and_security_key_types(self):
        for kind in (
            "ecdsa-sha2-nistp256",
            "ecdsa-sha2-nistp384",
            "ecdsa-sha2-nistp521",
            "sk-ssh-ed25519@openssh.com",
            "sk-ecdsa-sha2-nistp256@openssh.com",
        ):
            with self.subTest(kind=kind):
                out, _ = self.run_action(
                    "wf_deploy_keys", {}, [dict(KEY, key=kind + " " + "A" * 68)]
                )
                self.assertEqual(out["deploy_keys"][0]["id"], 7)
        with self.assertRaises(RelayGitHubError):
            self.run_action(
                "wf_deploy_keys", {}, [dict(KEY, key="ecdsa-sha2-nistp192 " + "A" * 68)]
            )

    def test_deploy_keys_refuses_bad_material(self):
        with self.assertRaises(RelayGitHubError):
            self.run_action("wf_deploy_keys", {}, [dict(KEY, key="not-a-key")])

    def test_org_installations(self):
        out, client = self.run_action(
            "wf_org_installations", {}, {"total_count": 1, "installations": [INSTALL]}
        )
        self.assertEqual(
            client.calls[0][1], "/orgs/Simple-With-Us/installations?per_page=50&page=1"
        )
        self.assertEqual(out["installations"][0]["app_slug"], "swu-wise")

    def test_org_installations_refuses_bad_slug(self):
        bad = dict(INSTALL, app_slug="Bad Slug!")
        with self.assertRaises(RelayGitHubError):
            self.run_action("wf_org_installations", {}, {"total_count": 1, "installations": [bad]})

    def test_seat_isolation_denied_seat_gets_no_token(self):
        minter = Minter()
        client = Client([HOOK])
        with self.assertRaises(Refused):
            WorkflowVerbs.for_action(
                client, Policy(CEILING, False), minter, "swu-wise", "wf_repo_hooks", REPO
            )
        self.assertEqual(minter.calls, [])
        self.assertEqual(client.calls, [])

    def test_org_installations_excludes_other_apps(self):
        out, _ = self.run_action(
            "wf_org_installations",
            {},
            {"total_count": 2, "installations": [INSTALL, OTHER_INSTALL]},
        )
        self.assertEqual([i["app_slug"] for i in out["installations"]], ["swu-wise"])
        self.assertEqual(out["total_count"], 1)

    def test_org_installations_finds_own_app_on_a_later_page(self):
        page1 = {"total_count": 51, "installations": [OTHER_INSTALL] * 50}
        page2 = {"total_count": 51, "installations": [INSTALL]}
        out, client = self.run_action("wf_org_installations", {}, page1, page2)
        self.assertEqual(
            [c[1] for c in client.calls],
            [
                "/orgs/Simple-With-Us/installations?per_page=50&page=1",
                "/orgs/Simple-With-Us/installations?per_page=50&page=2",
            ],
        )
        self.assertEqual([i["app_slug"] for i in out["installations"]], ["swu-wise"])
        self.assertEqual(out["total_count"], 1)

    def test_org_installations_refuses_when_too_large_to_filter(self):
        page = {"total_count": 9999, "installations": [OTHER_INSTALL] * 50}
        with self.assertRaises(Refused):
            self.run_action("wf_org_installations", {}, *([page] * 10))

    AUDIT_CREATED = {
        "action": "integration_installation.created",
        "actor": "jay",
        "created_at": 1763510000000,
        "org": "Simple-With-Us",
        "@timestamp": 1763510000000,
        "_document_id": "opaque-id",
    }
    AUDIT_ADDED = {
        "action": "integration_installation.repositories_added",
        "actor": "swu-echo[bot]",
        "created_at": 1765520000000,
        "org": "Simple-With-Us",
    }

    def test_org_installation_audit(self):
        out, client = self.run_action(
            "wf_org_installation_audit",
            {},
            [self.AUDIT_CREATED],
            [],
            [self.AUDIT_ADDED],
            [],
        )
        self.assertEqual(
            [c[1] for c in client.calls],
            [
                "/orgs/Simple-With-Us/audit-log?per_page=50"
                "&phrase=action%3Aintegration_installation.created",
                "/orgs/Simple-With-Us/audit-log?per_page=50"
                "&phrase=action%3Aintegration_installation.destroyed",
                "/orgs/Simple-With-Us/audit-log?per_page=50"
                "&phrase=action%3Aintegration_installation.repositories_added",
                "/orgs/Simple-With-Us/audit-log?per_page=50"
                "&phrase=action%3Aintegration_installation.repositories_removed",
            ],
        )
        # Projected to the documented envelope only, newest first.
        self.assertEqual(
            out["events"],
            [
                {
                    "action": "integration_installation.repositories_added",
                    "actor": "swu-echo[bot]",
                    "created_at": 1765520000000,
                },
                {
                    "action": "integration_installation.created",
                    "actor": "jay",
                    "created_at": 1763510000000,
                },
            ],
        )
        self.assertTrue(out["complete"])
        self.assertEqual(set(out), {"events", "complete"})

    def test_org_installation_audit_window(self):
        out, client = self.run_action(
            "wf_org_installation_audit",
            {"since": "2026-11-01", "until": "2026-12-12"},
            [],
            [],
            [],
            [],
        )
        self.assertEqual(out, {"events": [], "complete": True})
        self.assertTrue(
            client.calls[0][1].endswith(
                "phrase=action%3Aintegration_installation.created"
                "%20created%3A2026-11-01..2026-12-12"
            ),
            client.calls[0][1],
        )

    def test_org_installation_audit_refuses_bad_window(self):
        for args in (
            {"since": "yesterday"},
            {"until": "2026-12"},
            {"page": 2},
            {"since": "2026-02-29"},
            {"since": "2028-02-30"},
            {"until": "2026-13-01"},
            {"since": "2026-00-10"},
            {"since": "2026-12-31", "until": "2026-01-01"},
        ):
            with self.subTest(args=args):
                with self.assertRaises(Refused):
                    self.run_action("wf_org_installation_audit", args, [], [], [], [])

    def test_org_installation_audit_marks_full_page_incomplete(self):
        full = [dict(self.AUDIT_ADDED) for _ in range(50)]
        out, _ = self.run_action("wf_org_installation_audit", {}, [], [], full, [])
        self.assertFalse(out["complete"])
        self.assertEqual(len(out["events"]), 50)

    def test_org_installation_audit_refuses_out_of_scope_event(self):
        other = dict(self.AUDIT_CREATED, action="repo.destroy")
        with self.assertRaises(RelayGitHubError):
            self.run_action("wf_org_installation_audit", {}, [other], [], [], [])

    def test_org_installation_audit_refuses_unverifiable_events(self):
        for bad in (
            dict(self.AUDIT_CREATED, actor=None),
            dict(self.AUDIT_CREATED, actor="bad actor!"),
            dict(self.AUDIT_CREATED, created_at="1763510000000"),
            dict(self.AUDIT_CREATED, created_at=-1),
            dict(self.AUDIT_CREATED, org="other-org"),
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(RelayGitHubError):
                    self.run_action("wf_org_installation_audit", {}, [bad], [], [], [])

    AUDIT_BOUND = {
        "action": "integration_installation.repositories_removed",
        "actor": "jay",
        "created_at": 1765530000000,
        "org": "Simple-With-Us",
        "installation_id": 183854416,
        "data": {"installation_id": 183854416, "note": "opaque"},
    }

    def test_org_installation_audit_filter_binds_exact_installation(self):
        other = dict(self.AUDIT_BOUND, installation_id=99, data={"installation_id": 99})
        out, _ = self.run_action(
            "wf_org_installation_audit",
            {"installation_id": 183854416},
            [],
            [],
            [],
            [self.AUDIT_BOUND, other],
        )
        self.assertEqual(
            out["events"],
            [
                {
                    "action": "integration_installation.repositories_removed",
                    "actor": "jay",
                    "created_at": 1765530000000,
                    "installation_id": 183854416,
                }
            ],
        )
        self.assertNotIn("note", out["events"][0])

    def test_org_installation_audit_projects_binding_when_unfiltered(self):
        out, _ = self.run_action(
            "wf_org_installation_audit", {}, [], [], [], [self.AUDIT_BOUND]
        )
        self.assertEqual(out["events"][0]["installation_id"], 183854416)
        out, _ = self.run_action(
            "wf_org_installation_audit", {}, [], [], [], [self.AUDIT_ADDED]
        )
        self.assertNotIn("installation_id", out["events"][0])

    def test_org_installation_audit_filtered_read_refuses_unbound_events(self):
        with self.assertRaises(RelayGitHubError):
            self.run_action(
                "wf_org_installation_audit",
                {"installation_id": 183854416},
                [],
                [],
                [],
                [self.AUDIT_ADDED],
            )

    def test_org_installation_audit_refuses_conflicting_binding(self):
        bad = dict(
            self.AUDIT_BOUND, installation_id=1, data={"installation_id": 2}
        )
        with self.assertRaises(RelayGitHubError):
            self.run_action("wf_org_installation_audit", {}, [], [], [], [bad])

    def test_org_installation_audit_refuses_bad_installation_id(self):
        for bad in (0, -1, "183854416", True):
            with self.subTest(bad=bad):
                with self.assertRaises(Refused):
                    self.run_action(
                        "wf_org_installation_audit",
                        {"installation_id": bad},
                        [],
                        [],
                        [],
                        [],
                    )

    def test_org_installation_audit_refuses_non_list_reply(self):
        with self.assertRaises(RelayGitHubError):
            self.run_action(
                "wf_org_installation_audit", {}, {"total_count": 1}, [], [], []
            )


if __name__ == "__main__":
    unittest.main()
