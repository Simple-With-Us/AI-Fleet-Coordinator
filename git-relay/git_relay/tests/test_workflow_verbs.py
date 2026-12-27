import base64
import unittest

from git_relay.github_client import RelayGitHubError
from git_relay.workflow_verbs import ACTIONS, SPECS, Refused, Unknown, WorkflowVerbs

REPO = "Simple-With-Us/AI-Fleet-Coordinator"
SHA = "a" * 40
CEILING = {
    "contents": "write",
    "pull_requests": "write",
    "issues": "write",
    "actions": "write",
    "merge_queues": "write",
    "metadata": "read",
    "administration": "read",
    "repository_hooks": "read",
    "organization_administration": "read",
}


class Policy:
    def __init__(self, ceiling=CEILING, allowed=True, repos=(REPO,), paths=None):
        self.ceiling, self.allowed, self.repos = ceiling, allowed, tuple(repos)
        self.paths = paths or {}

    def app_identity(self, seat):
        return "swu-wise", dict(self.ceiling)

    def default_branch_path_allowed(self, seat, repo, path):
        return path in self.paths.get(seat, {}).get(repo, ())

    def authorize(self, seat, action, repo):
        return None if self.allowed and repo == REPO else "denied"

    def repo_allowed(self, seat, repo):
        for pattern in self.repos:
            if pattern.endswith("/*"):
                if repo.startswith(pattern[:-1]):
                    return True
            elif repo == pattern:
                return True
        return False

    def repo_patterns(self, seat):
        return tuple(self.repos)


class Client:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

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
        return self.replies.pop(0) if self.replies else {}

    @staticmethod
    def _check_repo(repo):
        if repo.count("/") != 1 or ".." in repo:
            raise ValueError("bad repo")


class Minter:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, []

    def token_for(self, slug, repo, perms):
        self.calls.append((slug, repo, perms))
        if self.fail:
            raise RuntimeError("secret detail")
        return "opaque-installation-bearer", 0


class Multi:
    """Test helper: one bound handle per action, all sharing one client."""

    def __init__(self, client):
        self.client = client

    def run(self, action, args):
        handle = WorkflowVerbs(
            self.client, Policy(), "swu-wise", "opaque", "swu-wise", action, args.get("repo", REPO)
        )
        return handle.run(action, args)


def svc(*replies):
    client = Client(*replies)
    return Multi(client), client


class Tests(unittest.TestCase):
    def test_every_action_has_a_handler_and_spec(self):
        for action in ACTIONS:
            self.assertTrue(callable(getattr(WorkflowVerbs, action)))
        self.assertEqual(len(ACTIONS), len(SPECS))

    def test_least_permission_minted_and_ceiling_enforced(self):
        minter = Minter()
        WorkflowVerbs.for_action(Client(), Policy(), minter, "swu-wise", "wf_run_rerun", REPO)
        self.assertEqual(minter.calls[0][2], {"actions": "write", "metadata": "read"})
        read_only = {"contents": "read", "metadata": "read"}
        with self.assertRaises(Refused):
            WorkflowVerbs.for_action(
                Client(), Policy(read_only), Minter(), "swu-wise", "wf_run_rerun", REPO
            )
        WorkflowVerbs.for_action(
            Client(), Policy(read_only), Minter(), "swu-wise", "wf_file_get", REPO
        )

    def test_draft_transitions_mint_contents_write_and_enforce_ceiling(self):
        # GitHub draft/ready GraphQL mutations need contents:write as well as PR write.
        for action in ("wf_pr_draft", "wf_pr_ready"):
            with self.subTest(action=action):
                minter = Minter()
                WorkflowVerbs.for_action(Client(), Policy(), minter, "swu-wise", action, REPO)
                self.assertEqual(
                    minter.calls[0][2],
                    {
                        "pull_requests": "write",
                        "contents": "write",
                        "metadata": "read",
                    },
                )
                for ceiling in (
                    {"pull_requests": "write", "contents": "read", "metadata": "read"},
                    {"pull_requests": "read", "contents": "write", "metadata": "read"},
                ):
                    denied_minter = Minter()
                    with self.assertRaises(Refused):
                        WorkflowVerbs.for_action(
                            Client(),
                            Policy(ceiling),
                            denied_minter,
                            "swu-wise",
                            action,
                            REPO,
                        )
                    self.assertEqual(denied_minter.calls, [])

    def test_denied_repo_action_and_unknown_action_and_mint_failure(self):
        with self.assertRaises(Refused):
            WorkflowVerbs.for_action(Client(), Policy(), Minter(), "swu-wise", "wf_tree", "x/y")
        with self.assertRaises(Refused):
            WorkflowVerbs.for_action(Client(), Policy(), Minter(), "swu-wise", "mint_token", REPO)
        with self.assertRaises(Unknown) as ctx:
            WorkflowVerbs.for_action(
                Client(), Policy(), Minter(fail=True), "swu-wise", "wf_tree", REPO
            )
        self.assertNotIn("secret", str(ctx.exception))

    def test_own_app_required(self):
        with self.assertRaises(Refused):
            WorkflowVerbs(Client(), Policy(), "swu-wise", "", "swu-wise", "wf_tree", REPO)
        with self.assertRaises(Refused):
            WorkflowVerbs(Client(), Policy(), "swu-wise", "b", "swu-echo", "wf_tree", REPO)
        with self.assertRaises(Refused):
            WorkflowVerbs(Client(), Policy(), "swu-wise", "b", "swu-wise", "mint_token", REPO)

    def test_handle_is_bound_to_its_action_and_repo(self):
        minter = Minter()
        handle = WorkflowVerbs.for_action(
            Client({"sha": SHA, "tree": []}, {"sha": SHA, "tree": []}),
            Policy(),
            minter,
            "swu-wise",
            "wf_tree",
            REPO,
        )
        handle.run("wf_tree", {"repo": REPO, "ref": "main"})
        with self.assertRaises(Refused):
            handle.run("wf_file_put", {"repo": REPO})
        with self.assertRaises(Refused):
            handle.run("wf_tree", {"repo": "Simple-With-Us/Other", "ref": "main"})
        self.assertEqual(len(minter.calls), 1)

    def test_path_and_repo_cannot_break_out_of_the_url(self):
        s, c = svc({"type": "file", "path": "a", "size": 1})
        s.run("wf_file_get", {"repo": REPO, "path": "docs/a b.md".replace(" ", "_"), "ref": "main"})
        for bad in ("a?x=1", "a#f", "a%2e", "a b", "a\n", "a&b=1", "a\\b"):
            with self.assertRaises(Refused, msg=bad):
                s.run("wf_file_get", {"repo": REPO, "path": bad, "ref": "main"})
        for bad in ("x/y?z", "x/y/z", "x", "../y/z"):
            with self.assertRaises(Refused, msg=bad):
                WorkflowVerbs.for_action(Client(), Policy(), Minter(), "swu-wise", "wf_tree", bad)

    def test_pr_list_head_filter_is_sent(self):
        s, c = svc([])
        s.run("wf_pr_list", {"repo": REPO, "head": "wise/x", "base": "main"})
        self.assertIn("head=Simple-With-Us%3Awise/x", c.calls[0][1].replace("%2F", "/"))
        self.assertIn("base=main", c.calls[0][1])

    def test_unexpected_upstream_shape_is_a_controlled_refusal(self):
        for action, args in (
            ("wf_runs", {"repo": REPO}),
            ("wf_run_jobs", {"repo": REPO, "run_id": 1}),
            ("wf_code_search", {"repo": REPO, "term": "x"}),
            ("wf_tree", {"repo": REPO, "ref": "main"}),
            ("wf_pr_list", {"repo": REPO}),
        ):
            s, _ = svc(["not", "an", "object"] if action != "wf_pr_list" else {"a": 1})
            with self.assertRaises((Refused, RelayGitHubError), msg=action):
                s.run(action, args)

    def test_update_branch_and_merge_carry_atomic_head(self):
        s, c = svc({"message": "ok"}, {"merged": True, "sha": "b" * 40})
        s.run("wf_update_branch", {"repo": REPO, "number": 7, "expected_head_sha": SHA})
        self.assertEqual(c.calls[0][2], {"expected_head_sha": SHA})
        s.run(
            "wf_merge_guarded",
            {"repo": REPO, "number": 7, "method": "squash", "expected_head_sha": SHA},
        )
        self.assertEqual(c.calls[1][2], {"merge_method": "squash", "sha": SHA})
        for bad in ({}, {"expected_head_sha": "abc"}):
            with self.assertRaises(Refused):
                s.run("wf_merge_guarded", {"repo": REPO, "number": 7, "method": "squash", **bad})

    def test_file_put_refuses_default_branch_workflows_secrets_and_bad_input(self):
        good = {
            "repo": REPO,
            "path": "docs/a.md",
            "branch": "wise/x",
            "message": "m",
            "content_b64": base64.b64encode(b"hello").decode(),
        }
        s, c = svc(
            {"default_branch": "main"},
            {"name": "wise/x"},
            {"commit": {"sha": "c" * 40}, "content": {"path": "docs/a.md"}},
        )
        self.assertEqual(s.run("wf_file_put", good)["commit"], "c" * 40)
        self.assertEqual(c.calls[2][2]["branch"], "wise/x")
        s, _ = svc({"default_branch": "main"})
        with self.assertRaises(Refused):
            s.run("wf_file_put", {**good, "branch": "main"})
        s, _ = svc()
        for bad in (
            {"path": ".github/workflows/a.yml"},
            {"path": ".github/workflows"},
            {"path": ".github"},
            {"path": "../a"},
            {"path": "/a"},
            {"branch": "a..b"},
            {"content_b64": "!!!"},
            {"content_b64": base64.b64encode(b"ghp_" + b"A" * 40).decode()},
            {"message": ""},
            {"extra": 1},
        ):
            with self.assertRaises(Refused, msg=str(bad)):
                s.run("wf_file_put", {**good, **bad})

    def test_search_term_cannot_widen_scope(self):
        s, c = svc({"total_count": 1, "items": [{"path": "a", "sha": "s"}]})
        s.run("wf_code_search", {"repo": REPO, "term": "relay"})
        self.assertIn(f"repo:{REPO}", c.calls[0][1])
        for term in ("org:x relay", "relay repo:other/x", "a\nb", "x" * 200, "a&b"):
            with self.assertRaises(Refused):
                s.run("wf_code_search", {"repo": REPO, "term": term})

    def test_search_term_accepts_narrowing_qualifiers_only(self):
        s, c = svc({"total_count": 1, "items": [{"path": "a", "sha": "s"}]})
        s.run("wf_code_search", {"repo": REPO, "term": "relay_refused path:git-relay"})
        self.assertIn("relay_refused+path:git-relay+repo:" + REPO, c.calls[0][1])
        s.run("wf_code_search", {"repo": REPO, "term": "x extension:py language:python"})
        s.run("wf_code_search", {"repo": REPO, "term": "  a   b "})
        self.assertIn("q=a+b+repo:" + REPO, c.calls[-1][1])
        for term in (
            "x repo:o/r",
            "x user:u",
            "x org:o",
            "x in:file",
            "path:git-relay",
            "x path:../a",
        ):
            with self.assertRaises(Refused, msg=term):
                s.run("wf_code_search", {"repo": REPO, "term": term})
        with self.assertRaises(Refused) as ctx:
            s.run("wf_code_search", {"repo": REPO, "term": "x org:o"})
        self.assertIn("org:", str(ctx.exception))

    def test_reads_are_bounded_projections_and_incomplete(self):
        def row(i):
            return {
                "number": i,
                "state": "open",
                "draft": False,
                "head": {"ref": "h", "sha": SHA},
                "base": {"ref": "main", "sha": SHA},
                "title": "t",
                "user": {"login": "jay", "type": "User"},
                "created_at": "2026-11-02T00:00:00Z",
                "updated_at": "2026-11-03T00:00:00Z",
                "merged_at": None,
            }

        # a full page followed by a short page: everything read, complete true
        s, _ = svc([row(i) for i in range(1, 31)], [row(i) for i in range(31, 60)])
        out = s.run("wf_pr_list", {"repo": REPO})
        self.assertEqual(len(out["pulls"]), 59)
        self.assertTrue(out["complete"])
        # pages never short: the bound is hit, complete stays false (fail closed)
        s, _ = svc(*[[row(30 * p + i + 1) for i in range(30)] for p in range(10)])
        out = s.run("wf_pr_list", {"repo": REPO})
        self.assertEqual(len(out["pulls"]), 300)
        self.assertFalse(out["complete"])
        s, c = svc({"workflow_runs": [{"id": 1, "conclusion": "failure", "secret": "x"}]})
        out = s.run("wf_runs", {"repo": REPO, "head_sha": SHA, "status": "completed"})
        self.assertNotIn("secret", out["runs"][0])
        self.assertIn("head_sha=" + SHA, c.calls[0][1])
        for bad in ({"per_page": 500}, {"state": "x"}, {"x": 1}):
            s, _ = svc()
            with self.assertRaises(Refused):
                s.run("wf_pr_list", {"repo": REPO, **bad})

    def test_run_verbs_and_bad_ids(self):
        s, c = svc()
        s.run("wf_run_rerun", {"repo": REPO, "run_id": 5})
        s.run("wf_run_cancel", {"repo": REPO, "run_id": 5})
        s.run("wf_run_approve", {"repo": REPO, "run_id": 5})
        self.assertEqual(
            [p for _, p, _, _ in c.calls],
            [
                f"/repos/{REPO}/actions/runs/5/{x}"
                for x in ("rerun-failed-jobs", "cancel", "approve")
            ],
        )
        for bad in (0, -1, True, "5", 1.5):
            with self.assertRaises(Refused):
                s.run("wf_run_cancel", {"repo": REPO, "run_id": bad})

    def test_all_calls_use_the_minted_bearer_only(self):
        s, c = svc({"sha": SHA, "tree": []}, {"sha": SHA, "tree": []}, [], [])
        s.run("wf_tree", {"repo": REPO, "ref": "main"})
        s.run("wf_branches", {"repo": REPO})
        s.run("wf_commits", {"repo": REPO, "ref": "main", "path": "a/b.md"})
        self.assertTrue(all(b == "opaque" for *_, b in c.calls))
        self.assertIn("path=a%2Fb.md", c.calls[3][1])

    def test_tree_resolves_the_ref_to_a_tree_sha_before_the_recursive_read(self):
        # A branch or tag ref takes the client's generic response bound, so the
        # recursive read must name the resolved tree SHA (the immutable route
        # with the tree budget), never the caller's ref.
        s, c = svc(
            {"sha": SHA, "tree": [{"path": "docs", "type": "tree", "sha": "b" * 40}]},
            {
                "sha": SHA,
                "truncated": False,
                "tree": [{"path": "docs/a.md", "type": "blob", "sha": "c" * 40}],
            },
        )
        out = s.run("wf_tree", {"repo": REPO, "ref": "main"})
        self.assertEqual(c.calls[0][1], f"/repos/{REPO}/git/trees/main")
        self.assertEqual(c.calls[1][1], f"/repos/{REPO}/git/trees/{SHA}?recursive=1")
        self.assertEqual(out["sha"], SHA)
        self.assertEqual(out["entries"][0]["path"], "docs/a.md")
        self.assertFalse(out["truncated"])

    def test_tree_returns_the_complete_tree_past_the_old_slice(self):
        # AFC-1144:  the verb sliced its answer at 2,000 entries and the front's
        # generic answer bound refused any tree past 1,000 entries, so a large
        # repository could never be read whole.  The verb returns every entry
        # GitHub served;  the front bounds the answer by nodes and bytes.
        rows = [
            {"path": f"src/file{i}.py", "type": "blob", "sha": "c" * 40}
            for i in range(2500)
        ]
        s, _ = svc(
            {"sha": SHA, "tree": [{"path": "src", "type": "tree", "sha": "b" * 40}]},
            {"sha": SHA, "truncated": False, "tree": rows},
        )
        out = s.run("wf_tree", {"repo": REPO, "ref": "main"})
        self.assertEqual(len(out["entries"]), 2500)
        self.assertEqual(out["entries"][2499]["path"], "src/file2499.py")
        self.assertFalse(out["truncated"])

    def test_tree_passes_the_upstream_truncated_flag_through(self):
        s, _ = svc(
            {"sha": SHA, "tree": []},
            {
                "sha": SHA,
                "truncated": True,
                "tree": [{"path": "a.md", "type": "blob", "sha": "c" * 40}],
            },
        )
        out = s.run("wf_tree", {"repo": REPO, "ref": "main"})
        self.assertTrue(out["truncated"])
        self.assertEqual(len(out["entries"]), 1)

    def test_tree_refuses_an_unverifiable_ref_resolution(self):
        s, _ = svc({"tree": []})
        with self.assertRaises(RelayGitHubError):
            s.run("wf_tree", {"repo": REPO, "ref": "main"})

    def test_branches_pages_past_the_fifty_row_cap(self):
        # Item 5 (2026-11-08): wf_branches had no page argument, so branch
        # enumeration stopped at MAX_PAGE rows and six fleet repos truncated
        # at exactly 50 during the PR sweep.  Page 2 must be reachable, a
        # full page must say has_more, and a short page 1 is the only
        # complete inventory.
        rows = [{"name": f"b{i}", "commit": {"sha": SHA}} for i in range(50)]
        s, c = svc(rows)
        out = s.run("wf_branches", {"repo": REPO, "per_page": 50, "page": 1})
        self.assertIn("per_page=50&page=1", c.calls[0][1])
        self.assertEqual(len(out["branches"]), 50)
        self.assertTrue(out["has_more"])
        self.assertFalse(out["complete"])
        s, c = svc([{"name": "tail", "commit": {"sha": SHA}}])
        out = s.run("wf_branches", {"repo": REPO, "per_page": 50, "page": 2})
        self.assertIn("page=2", c.calls[0][1])
        self.assertEqual(out["branches"][0]["name"], "tail")
        self.assertFalse(out["has_more"])
        self.assertFalse(out["complete"])  # page 2 can never prove completeness
        s, _c = svc([{"name": "only", "commit": {"sha": SHA}}])
        out = s.run("wf_branches", {"repo": REPO})
        self.assertTrue(out["complete"])
        self.assertFalse(out["has_more"])
        with self.assertRaises(Refused):
            s.run("wf_branches", {"repo": REPO, "page": 0})

    def test_spec_permissions_stay_inside_shared_ceiling(self):
        for action, (perms, _) in SPECS.items():
            if action in (
                "wf_checks",
                "wf_check_runs_page",
                "wf_check_run_get",
                "wf_check_create",
                "wf_check_update",
                "wf_commit_statuses",
                "wf_commit_status_create",
            ) or action.startswith(
                (
                    "wf_deployment",
                    "wf_repo_variable",
                    "wf_secret",
                    "wf_org_variable",
                    "wf_hook",
                    "wf_org_hook",
                    "wf_deploy_key",
                    "wf_environment",
                    "wf_env_",
                )
            ):
                continue  # deliberately outside the ceiling; see the next test
            self.assertEqual(set(perms) - set(CEILING), set(), action)

    def test_wf_checks_is_refused_without_checks_read_and_never_widens(self):
        with self.assertRaises(Refused):
            WorkflowVerbs.for_action(Client(), Policy(), Minter(), "swu-wise", "wf_checks", REPO)
        ceiling = dict(CEILING, checks="read")
        minter = Minter()
        h = WorkflowVerbs.for_action(
            Client(), Policy(ceiling), minter, "swu-wise", "wf_checks", REPO
        )
        self.assertEqual(minter.calls[0][2], {"checks": "read", "metadata": "read"})
        self.assertIsNotNone(h)

    def test_wf_checks_reads_check_runs_for_a_ref(self):
        s, c = svc(
            {
                "total_count": 1,
                "check_runs": [
                    {
                        "id": 1,
                        "name": "Kody Code Review",
                        "status": "completed",
                        "conclusion": "success",
                        "completed_at": "2026-11-03T00:00:00Z",
                        "head_sha": SHA,
                        "app": {"id": 123, "slug": "kody-ai"},
                        "extra": "x",
                    }
                ],
            }
        )
        out = s.run("wf_checks", {"repo": REPO, "ref": SHA})
        self.assertEqual(out["checks"][0]["name"], "Kody Code Review")
        self.assertNotIn("extra", out["checks"][0])
        self.assertIn(f"/commits/{SHA}/check-runs", c.calls[0][1])
        with self.assertRaises(Refused):
            s.run("wf_checks", {"repo": REPO, "ref": "../x"})

    def test_non_object_upstream_entries_are_a_controlled_refusal(self):
        for action, args, bad in (
            ("wf_checks", {"repo": REPO, "ref": SHA}, {"check_runs": ["x"]}),
            ("wf_runs", {"repo": REPO}, {"workflow_runs": [1]}),
            ("wf_run_jobs", {"repo": REPO, "run_id": 1}, {"jobs": [None]}),
            ("wf_run_jobs", {"repo": REPO, "run_id": 1}, {"jobs": [{"steps": ["s"]}]}),
            ("wf_checks", {"repo": REPO, "ref": SHA}, {"check_runs": "nope"}),
        ):
            s, _ = svc(bad)
            with self.assertRaises((Refused, RelayGitHubError), msg=action):
                s.run(action, args)

    def _git_data_client(self, head=SHA, default="main"):
        T0, T1 = "b" * 40, "c" * 40
        routes = {
            ("GET", f"/repos/{REPO}"): {"default_branch": default},
            ("GET", f"/repos/{REPO}/git/ref/heads/feat/x"): {
                "ref": "refs/heads/feat/x",
                "object": {"sha": head},
            },
            ("GET", f"/repos/{REPO}/git/commits/{SHA}"): {"tree": {"sha": T0}},
            ("GET", f"/repos/{REPO}/git/trees/{T0}"): {
                "tree": [{"path": "scripts", "type": "tree", "sha": T1, "mode": "040000"}]
            },
            ("GET", f"/repos/{REPO}/git/trees/{T1}"): {
                "tree": [{"path": "run.sh", "type": "blob", "sha": "d" * 40, "mode": "100755"}]
            },
            ("POST", f"/repos/{REPO}/git/blobs"): {"sha": "e" * 40},
            ("POST", f"/repos/{REPO}/git/trees"): {"sha": "f" * 40},
            ("POST", f"/repos/{REPO}/git/commits"): {"sha": "1" * 40},
            ("PATCH", f"/repos/{REPO}/git/refs/heads/feat/x"): {},
        }

        class Routed(Client):
            def _call(self, method, path, payload=None, bearer=None):
                self.calls.append((method, path, payload, bearer))
                return routes[(method, path)]

        return Routed()

    def test_wf_files_put_one_fast_forward_commit_preserving_exec_bit(self):
        c = self._git_data_client()
        files = [
            {"path": "scripts/run.sh", "content_b64": base64.b64encode(b"echo hi").decode()},
            {"path": "docs/new.md", "content_b64": base64.b64encode(b"x").decode()},
            {"path": "old.txt", "delete": True},
        ]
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
        self.assertEqual(out, {"branch": "feat/x", "commit": "1" * 40, "files": 3})
        tree = next(p for m, path, p, b in c.calls if path.endswith("/git/trees") and m == "POST")
        by_path = {e["path"]: e for e in tree["tree"]}
        self.assertEqual(by_path["scripts/run.sh"]["mode"], "100755")
        self.assertEqual(by_path["docs/new.md"]["mode"], "100644")
        self.assertIsNone(by_path["old.txt"]["sha"])
        self.assertEqual(tree["base_tree"], "b" * 40)
        commit = next(
            p for m, path, p, b in c.calls if path.endswith("/git/commits") and m == "POST"
        )
        self.assertEqual(commit["parents"], [SHA])
        patch = c.calls[-1]
        self.assertEqual((patch[0], patch[2]), ("PATCH", {"sha": "1" * 40, "force": False}))
        self.assertTrue(all(b == "opaque" for *_, b in c.calls))

    def test_a_non_string_default_branch_fails_closed_in_both_write_verbs(self):
        for bad in (None, 7, ["main"], {"n": "main"}, ""):
            c = self._git_data_client(default=bad)
            with self.assertRaises(Refused, msg=repr(bad)):
                Multi(c).run(
                    "wf_files_put",
                    {
                        "repo": REPO,
                        "branch": "feat/x",
                        "message": "m",
                        "expected_head_sha": SHA,
                        "files": [{"path": "a.md", "content_b64": base64.b64encode(b"x").decode()}],
                    },
                )
            s, _ = svc({"default_branch": bad})
            with self.assertRaises(Refused, msg=repr(bad)):
                s.run(
                    "wf_file_put",
                    {
                        "repo": REPO,
                        "path": "docs/a.md",
                        "branch": "wise/x",
                        "message": "m",
                        "content_b64": base64.b64encode(b"hello").decode(),
                    },
                )

    def test_wf_files_put_refusals(self):
        ok = [{"path": "a.md", "content_b64": base64.b64encode(b"x").decode()}]
        base = {
            "repo": REPO,
            "branch": "feat/x",
            "message": "m",
            "expected_head_sha": SHA,
            "files": ok,
        }

        def refused(**over):
            c = self._git_data_client(**{k: over.pop(k) for k in ("head", "default") if k in over})
            with self.assertRaises(Refused, msg=str(over)):
                Multi(c).run("wf_files_put", {**base, **over})
            self.assertFalse([1 for m, *_ in c.calls if m != "GET"], "no write on refusal")

        refused(head="9" * 40)  # branch moved since the caller read it
        refused(default="feat/x")  # default branch never writable
        refused(files=[{"path": ".github/workflows/ci.yml", "content_b64": "eA=="}])
        refused(files=[{"path": ".github/workflows", "delete": True}])
        refused(files=[{"path": ".github", "delete": True}])
        refused(files=ok + ok)  # duplicate path
        refused(files=[{"path": "../x", "content_b64": "eA=="}])
        refused(files=[{"path": "a", "content_b64": "eA==", "delete": True}])
        refused(
            files=[{"path": "a", "content_b64": base64.b64encode(b"ghp_" + b"A" * 30).decode()}]
        )
        refused(files=[])
        refused(files=[{"path": f"f{i}", "content_b64": "eA=="} for i in range(21)])
        refused(message="")
        refused(extra=1)

    def test_wf_files_put_upstream_shape_and_special_entries(self):
        files = [{"path": "scripts/run.sh", "content_b64": "eA=="}]
        args = {
            "repo": REPO,
            "branch": "feat/x",
            "message": "m",
            "expected_head_sha": SHA,
            "files": files,
        }

        def routed(patch):
            c = self._git_data_client()
            base = c._call

            def call(method, path, payload=None, bearer=None):
                for (m, suffix), reply in patch.items():
                    if method == m and path.endswith(suffix):
                        c.calls.append((method, path, payload, bearer))
                        return reply
                return base(method, path, payload, bearer)

            c._call = call
            return c

        for patch in (
            {("GET", "/git/ref/heads/feat/x"): {"object": "x"}},
            {("GET", f"/git/commits/{SHA}"): {"tree": "x"}},
            {("POST", "/git/trees"): {"sha": "not-a-sha"}},
            {("POST", "/git/trees"): {}},
        ):
            c = routed(patch)
            with self.assertRaises((Refused, RelayGitHubError), msg=str(patch)):
                Multi(c).run("wf_files_put", args)
            self.assertFalse([1 for m, p, *_ in c.calls if m == "PATCH"], "no ref update")
        # An existing symlink (or submodule) at the path is refused, not overwritten.
        c = routed(
            {
                ("GET", f"/git/trees/{'c' * 40}"): {
                    "tree": [{"path": "run.sh", "type": "blob", "sha": "d" * 40, "mode": "120000"}]
                }
            }
        )
        with self.assertRaises((Refused, RelayGitHubError)):
            Multi(c).run("wf_files_put", args)
        self.assertFalse([1 for m, p, *_ in c.calls if m == "PATCH"])


if __name__ == "__main__":
    unittest.main()
