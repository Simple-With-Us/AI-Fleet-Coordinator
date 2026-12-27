import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from .test_workflow_verbs import REPO, Client, Policy
except ImportError:
    from test_workflow_verbs import REPO, Client, Policy
from git_relay.github_client import RelayGitHubError
from git_relay.workflow_verbs import PreReadUnavailable, Refused, WorkflowVerbs


class PrControls(unittest.TestCase):
    def test_fixed_graphql_and_repo_preread(self):
        for action, field in [
            ("wf_pr_draft", "convertPullRequestToDraft"),
            ("wf_pr_ready", "markPullRequestReadyForReview"),
            ("wf_automerge_disable", "disablePullRequestAutoMerge"),
            ("wf_automerge_enable", "enablePullRequestAutoMerge"),
        ]:
            pull = {
                "id": "PR_abc",
                "isDraft": action == "wf_pr_draft",
                "autoMergeRequest": {"enabledAt": "now"}
                if action == "wf_automerge_enable"
                else None,
            }
            c = Client({"node_id": "PR_abc"}, {"data": {field: {"pullRequest": pull}}})
            h = WorkflowVerbs(c, Policy(), "swu-wise", "private", "swu-wise", action, REPO)
            args = {
                "repo": REPO,
                "number": 1,
                **({"method": "SQUASH"} if action == "wf_automerge_enable" else {}),
            }
            self.assertEqual(h.run(action, args), {"pull": pull})
            self.assertEqual(c.calls[0][1], "/repos/" + REPO + "/pulls/1")
            self.assertEqual(c.calls[1][1], "/graphql")
            self.assertEqual(c.calls[1][2]["variables"]["id"], "PR_abc")
            self.assertEqual(c.calls[1][3], "private")
            with self.assertRaises(Refused):
                WorkflowVerbs.check_shape(action, {**args, "query": "arbitrary"}, REPO)

    def test_reopen_uses_a_fixed_mutation_and_checks_the_result(self):
        pull = {"id": "PR_abc", "state": "OPEN"}
        c = Client({"node_id": "PR_abc"}, {"data": {"reopenPullRequest": {"pullRequest": pull}}})
        h = WorkflowVerbs(c, Policy(), "swu-wise", "private", "swu-wise", "wf_pr_reopen", REPO)
        args = {"repo": REPO, "number": 1}
        self.assertEqual(h.run("wf_pr_reopen", args), {"pull": {"id": "PR_abc", "state": "open"}})
        self.assertEqual(c.calls[0][1], "/repos/" + REPO + "/pulls/1")
        self.assertEqual(c.calls[1][1], "/graphql")
        self.assertIn("reopenPullRequest", c.calls[1][2]["query"])
        self.assertEqual(c.calls[1][2]["variables"], {"id": "PR_abc"})
        with self.assertRaises(Refused):
            WorkflowVerbs.check_shape("wf_pr_reopen", {**args, "query": "arbitrary"}, REPO)

    def test_a_pr_already_in_that_state_writes_nothing(self):
        cases = (
            ("wf_pr_draft", {"draft": True}, {"id": "PR_abc", "isDraft": True}),
            ("wf_pr_ready", {"draft": False}, {"id": "PR_abc", "isDraft": False}),
            ("wf_pr_reopen", {"state": "open"}, {"id": "PR_abc", "state": "open"}),
        )
        for action, fields, pull in cases:
            c = Client({"node_id": "PR_abc", **fields})
            h = WorkflowVerbs(c, Policy(), "swu-wise", "private", "swu-wise", action, REPO)
            self.assertEqual(h.run(action, {"repo": REPO, "number": 1}), {"pull": pull}, action)
            self.assertEqual(len(c.calls), 1, action)

    def test_a_merged_pr_is_refused_before_any_write(self):
        c = Client({"node_id": "PR_abc", "merged": True, "state": "closed"})
        h = WorkflowVerbs(c, Policy(), "swu-wise", "private", "swu-wise", "wf_pr_reopen", REPO)
        with self.assertRaises(Refused):
            h.run("wf_pr_reopen", {"repo": REPO, "number": 1})
        self.assertEqual(len(c.calls), 1)

    def test_graphql_pr_mutations_mint_contents_write(self):
        from git_relay.workflow_verbs import SPECS

        for action in (
            "wf_pr_draft",
            "wf_pr_ready",
            "wf_automerge_enable",
            "wf_automerge_disable",
        ):
            self.assertEqual(
                SPECS[action][0], {"pull_requests": "write", "contents": "write"}, action
            )
        # GitHub documents closing and reopening under pull requests:  write alone, until a live run shows otherwise.
        for action in ("wf_pr_close", "wf_pr_reopen"):
            self.assertEqual(SPECS[action][0], {"pull_requests": "write"}, action)

    def test_reopen_is_fenced_on_the_head_when_asked(self):
        good, bad = "a" * 40, "b" * 40
        pull = {"id": "PR_abc", "state": "OPEN"}
        read = {"node_id": "PR_abc", "state": "closed", "head": {"sha": good}}
        c = Client(read, {"data": {"reopenPullRequest": {"pullRequest": pull}}})
        h = WorkflowVerbs(c, Policy(), "swu-wise", "private", "swu-wise", "wf_pr_reopen", REPO)
        self.assertEqual(
            h.run("wf_pr_reopen", {"repo": REPO, "number": 1, "expected_head_sha": good}),
            {"pull": {"id": "PR_abc", "state": "open"}},
        )
        c = Client(read)
        h = WorkflowVerbs(c, Policy(), "swu-wise", "private", "swu-wise", "wf_pr_reopen", REPO)
        with self.assertRaises(Refused):
            h.run("wf_pr_reopen", {"repo": REPO, "number": 1, "expected_head_sha": bad})
        self.assertEqual(len(c.calls), 1, "no write after a refused fence")

    def test_a_malformed_head_is_refused_before_any_read(self):
        c = Client({"node_id": "PR_abc", "state": "closed"})
        h = WorkflowVerbs(c, Policy(), "swu-wise", "private", "swu-wise", "wf_pr_reopen", REPO)
        args = {"repo": REPO, "number": 1, "expected_head_sha": "not-a-sha"}
        with self.assertRaises(Refused):
            h.run("wf_pr_reopen", args)
        self.assertEqual(c.calls, [])
        with self.assertRaises(Refused):
            WorkflowVerbs.check_shape("wf_pr_reopen", args, REPO)

    def test_an_unexpected_pre_read_writes_nothing(self):
        for fields in (
            {"merged": "true", "state": "closed"},
            {"draft": 1},
            {"state": "merged"},
            {"state": "CLOSED"},
            {"head": {"sha": "short"}},
            {"head": "abc"},
        ):
            c = Client({"node_id": "PR_abc", **fields})
            h = WorkflowVerbs(c, Policy(), "swu-wise", "private", "swu-wise", "wf_pr_reopen", REPO)
            with self.assertRaises(PreReadUnavailable):
                h.run("wf_pr_reopen", {"repo": REPO, "number": 1})
            self.assertEqual(len(c.calls), 1, fields)

    def test_reopen_is_unknown_when_the_state_did_not_change(self):
        for pull in ({"id": "PR_abc", "state": "CLOSED"}, {"id": "PR_other", "state": "OPEN"}):
            c = Client(
                {"node_id": "PR_abc"}, {"data": {"reopenPullRequest": {"pullRequest": pull}}}
            )
            h = WorkflowVerbs(c, Policy(), "swu-wise", "private", "swu-wise", "wf_pr_reopen", REPO)
            with self.assertRaises(RelayGitHubError) as error:
                h.run("wf_pr_reopen", {"repo": REPO, "number": 1})
            self.assertEqual(error.exception.status, 502)

    def test_there_is_one_close_and_it_needs_its_pins(self):
        from git_relay.policy import SeatPolicy

        self.assertEqual(SeatPolicy.WORKFLOW_ACTIONS.count("wf_pr_close"), 1)
        source = Path(WorkflowVerbs.wf_pr_close.__code__.co_filename).read_text()
        self.assertEqual(source.count("def wf_pr_close("), 1)
        with self.assertRaises(Refused):
            WorkflowVerbs.check_shape("wf_pr_close", {"repo": REPO, "number": 1}, REPO)

    def test_no_table_holds_a_second_close_entry(self):
        """A dict, a set or a JS object keeps one entry silently, so the source text is what can show a repeat."""
        root = Path(__file__).resolve().parents[3]
        relay = root / "git-relay" / "git_relay"
        for path, needle, wanted in (
            (relay / "workflow_verbs.py", '"wf_pr_close":', 1),
            (relay / "policy.py", '"wf_pr_close"', 1),
            (relay / "server.py", '"wf_pr_close"', 1),
            # One entry in the tool specs and one in the response keys.
            (
                root / "scripts" / "simple-tools-mcp" / "src" / "gr-workflow-v1.js",
                "wf_pr_close:",
                2,
            ),
        ):
            with self.subTest(path=path.name):
                if not path.exists():
                    self.skipTest("this copy has no such file")
                self.assertEqual(path.read_text().count(needle), wanted)

    def test_graphql_errors_are_unknown_not_definitely_unsent(self):
        c = Client({"node_id": "PR_abc"}, {"data": {}, "errors": [{"message": "private"}]})
        h = WorkflowVerbs(c, Policy(), "swu-wise", "private", "swu-wise", "wf_pr_ready", REPO)
        with self.assertRaises(RelayGitHubError) as error:
            h.run("wf_pr_ready", {"repo": REPO, "number": 1})
        self.assertEqual(error.exception.status, 502)

    def test_graphql_error_types_are_bounded_without_reflected_prose(self):
        for kind in ("FORBIDDEN", "NOT_FOUND", "UNPROCESSABLE", "RATE_LIMITED"):
            with self.subTest(kind=kind):
                c = Client(
                    {"node_id": "PR_abc"},
                    {
                        "data": {
                            "markPullRequestReadyForReview": {
                                "pullRequest": {"id": "PR_abc", "isDraft": False}
                            }
                        },
                        "errors": [
                            {
                                "type": kind,
                                "message": "private provider text",
                                "extensions": {"token": "private provider text"},
                            }
                        ],
                    },
                )
                h = WorkflowVerbs(
                    c, Policy(), "swu-wise", "private", "swu-wise", "wf_pr_ready", REPO
                )
                with self.assertRaises(RelayGitHubError) as error:
                    h.run("wf_pr_ready", {"repo": REPO, "number": 1})
                self.assertEqual(error.exception.status, 502)
                self.assertEqual(error.exception.code, "graphql_" + kind.lower())
                self.assertNotIn("private provider text", str(error.exception))

    def test_graphql_malformed_mixed_and_hostile_types_are_omitted(self):
        for errors in (
            [{"type": "private provider text"}],
            [{"type": ["FORBIDDEN"]}],
            [{"type": "FORBIDDEN"}, {"type": "NOT_FOUND"}],
            [{"type": "FORBIDDEN"}, {}],
            [None],
            "FORBIDDEN",
            [{"type": "FORBIDDEN"}] * 21,
        ):
            with self.subTest(errors=errors):
                c = Client({"node_id": "PR_abc"}, {"data": None, "errors": errors})
                h = WorkflowVerbs(
                    c, Policy(), "swu-wise", "private", "swu-wise", "wf_pr_draft", REPO
                )
                with self.assertRaises(RelayGitHubError) as error:
                    h.run("wf_pr_draft", {"repo": REPO, "number": 1})
                self.assertEqual(error.exception.status, 502)
                self.assertIsNone(error.exception.code)

    def test_graphql_diagnostic_survives_relay_while_unknown_replay_stays_blocked(self):
        from git_relay.audit import AuditLog
        from git_relay.policy import SeatPolicy
        from git_relay.server import Relay

        class Minter:
            def token_for(self, *args):
                return "synthetic-own-app-bearer", 0

        token = "s" * 32
        policy = SeatPolicy(
            json.dumps(
                {
                    "swu-codex": {
                        "token": token,
                        "app_slug": "swu-codex",
                        "repos": [REPO],
                        "actions": ["wf_pr_draft"],
                        "mint_permissions": {
                            "pull_requests": "write",
                            "contents": "write",
                            "metadata": "read",
                        },
                    }
                }
            )
        )
        client = Client(
            {"node_id": "PR_abc"},
            {
                "data": None,
                "errors": [{"type": "FORBIDDEN", "message": "private provider text"}],
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "audit.jsonl"
            relay = Relay(
                policy,
                client,
                AuditLog(str(path)),
                app_minter=Minter(),
                workflow_verbs_enabled=True,
            )
            args = {"repo": REPO, "number": 1}
            status, result = relay.handle(token, "wf_pr_draft", args)
            self.assertEqual(status, 502, result)
            self.assertEqual(result["github_code"], "graphql_forbidden")
            self.assertEqual(result["outcome"], "unknown")
            self.assertFalse(result["retryable"])
            self.assertEqual(relay.handle(token, "wf_pr_draft", args)[0], 409)
            self.assertEqual(len(client.calls), 2)
            rows = path.read_text()
            self.assertIn("graphql_forbidden", rows)
            self.assertNotIn("private provider text", json.dumps(result) + rows)

    def test_draft_transition_seat_without_contents_write_is_denied(self):
        # A draft transition mints contents:write on top of pull_requests:write,
        # so a seat that only carries the pull-request ceiling is refused before
        # any provider call.  The fixture never proves GitHub needs it; the
        # relay's own ceiling gate does.
        from git_relay.audit import AuditLog
        from git_relay.policy import SeatPolicy
        from git_relay.server import Relay

        class Minter:
            def token_for(self, *args):
                return "synthetic-own-app-bearer", 0

        token = "s" * 32
        policy = SeatPolicy(
            json.dumps(
                {
                    "swu-codex": {
                        "token": token,
                        "app_slug": "swu-codex",
                        "repos": [REPO],
                        "actions": ["wf_pr_draft"],
                        "mint_permissions": {
                            "pull_requests": "write",
                            "metadata": "read",
                        },
                    }
                }
            )
        )
        client = Client(
            {"node_id": "PR_abc"},
            {
                "data": None,
                "errors": [{"type": "FORBIDDEN", "message": "private provider text"}],
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "audit.jsonl"
            relay = Relay(
                policy,
                client,
                AuditLog(str(path)),
                app_minter=Minter(),
                workflow_verbs_enabled=True,
            )
            status, result = relay.handle(token, "wf_pr_draft", {"repo": REPO, "number": 1})
            self.assertEqual(status, 403, result)
            self.assertEqual(result["error"], "seat permission ceiling insufficient")
            self.assertEqual(len(client.calls), 0)

    def test_threads_query_fixed_and_read_only(self):
        c = Client(
            {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {"nodes": [], "pageInfo": {"hasNextPage": False}}
                        }
                    }
                }
            }
        )
        h = WorkflowVerbs(
            c, Policy(), "swu-wise", "private", "swu-wise", "wf_review_threads", "Example/demo"
        )
        self.assertIn("threads", h.run("wf_review_threads", {"repo": "Example/demo", "number": 1}))
        self.assertEqual(
            c.calls[0][2]["variables"],
            {"owner": "Example", "name": "demo", "number": 1, "cursor": None},
        )

    def test_uncertain_enable_is_settled_by_reading_auto_merge_back(self):
        from git_relay.outcomes import OutcomeStore
        from git_relay.workflow_verbs import (
            AUTO_MERGE_NOT_ARMED,
            AUTO_MERGE_OTHER_METHOD,
        )

        from .test_workflow_wiring import TOKEN, relay

        def read(arm):
            return {
                "data": {"repository": {"pullRequest": {"id": "PR_abc", "autoMergeRequest": arm}}}
            }

        class Settle(Client):
            def __init__(self, arm, lose_read=False):
                super().__init__()
                self.arm = arm
                self.lose_read = lose_read

            def _call(self, method, path, payload=None, bearer=None):
                self.calls.append((method, path, payload, bearer))
                if method == "GET":
                    return {"node_id": "PR_abc", "number": 3037, "state": "open"}
                query = "" if not isinstance(payload, dict) else str(payload.get("query") or "")
                if query.startswith("mutation"):
                    raise RelayGitHubError(502, "lost")
                if self.lose_read:
                    raise RelayGitHubError(502, "lost")
                return read(self.arm)

        def mutations(client):
            return [
                call
                for call in client.calls
                if call[2] and "enablePullRequestAutoMerge" in str(call[2].get("query"))
            ]

        off = Settle(None)
        h = WorkflowVerbs(
            off, Policy(), "swu-wise", "private", "swu-wise", "wf_automerge_enable", REPO
        )
        with self.assertRaises(Refused) as caught:
            h.run("wf_automerge_enable", {"repo": REPO, "number": 3037, "method": "SQUASH"})
        self.assertEqual(str(caught.exception), AUTO_MERGE_NOT_ARMED)
        self.assertEqual(len(mutations(off)), 1)

        armed = Settle({"enabledAt": "2026-11-11T00:00:00Z", "mergeMethod": "SQUASH"})
        h = WorkflowVerbs(
            armed, Policy(), "swu-wise", "private", "swu-wise", "wf_automerge_enable", REPO
        )
        self.assertEqual(
            h.run("wf_automerge_enable", {"repo": REPO, "number": 3037, "method": "SQUASH"}),
            {"pull": {"id": "PR_abc", "autoMergeRequest": {"enabledAt": "2026-11-11T00:00:00Z"}}},
        )

        other = Settle({"enabledAt": "2026-11-11T00:00:00Z", "mergeMethod": "MERGE"})
        h = WorkflowVerbs(
            other, Policy(), "swu-wise", "private", "swu-wise", "wf_automerge_enable", REPO
        )
        with self.assertRaises(Refused) as caught:
            h.run("wf_automerge_enable", {"repo": REPO, "number": 3037, "method": "SQUASH"})
        self.assertEqual(str(caught.exception), AUTO_MERGE_OTHER_METHOD)

        args = {"repo": "example/x", "number": 3037, "method": "SQUASH"}
        with tempfile.TemporaryDirectory() as tmp:
            lost = Settle(None, lose_read=True)
            r = relay(tmp, client=lost)
            path = tmp + "/outcomes.json"
            r.outcomes = OutcomeStore(path)
            with (
                patch.object(r.policy, "authorize", return_value=None),
                patch.object(
                    r.policy,
                    "app_identity",
                    return_value=(
                        "swu-wise",
                        {"pull_requests": "write", "contents": "write", "metadata": "read"},
                    ),
                ),
            ):
                status, body = r.handle(TOKEN, "wf_automerge_enable", args)
                self.assertEqual(status, 502)
                self.assertEqual(body["outcome"], "unknown")
                r.outcomes = OutcomeStore(path)
                self.assertEqual(r.handle(TOKEN, "wf_automerge_enable", args)[0], 409)
        self.assertEqual(len(mutations(lost)), 1)

        with tempfile.TemporaryDirectory() as tmp:
            definite = Settle(None)
            r = relay(tmp, client=definite)
            path = tmp + "/outcomes.json"
            r.outcomes = OutcomeStore(path)
            with (
                patch.object(r.policy, "authorize", return_value=None),
                patch.object(
                    r.policy,
                    "app_identity",
                    return_value=(
                        "swu-wise",
                        {"pull_requests": "write", "contents": "write", "metadata": "read"},
                    ),
                ),
            ):
                status, body = r.handle(TOKEN, "wf_automerge_enable", args)
                self.assertEqual((status, body["error"]), (400, AUTO_MERGE_NOT_ARMED))
                r.outcomes = OutcomeStore(path)
                again, body = r.handle(TOKEN, "wf_automerge_enable", args)
                self.assertEqual(again, 400)
                self.assertEqual(body["error"], AUTO_MERGE_NOT_ARMED)
        self.assertEqual(len(mutations(definite)), 2)

    def test_uncertain_enable_settled_by_a_merge_queue_entry(self):
        # OPS-1166:  on a merge-queue branch GitHub enqueues an already
        # mergeable pull request directly and leaves autoMergeRequest null.
        # The follow-up read must answer queued, not AUTO_MERGE_NOT_ARMED.
        entry = {
            "id": "MQ_1",
            "state": "AWAITING_CHECKS",
            "position": 1,
            "jump": False,
            "enqueuedAt": "2026-12-03T02:40:04Z",
        }

        class Queued(Client):
            def __init__(self):
                super().__init__()

            def _call(self, method, path, payload=None, bearer=None):
                self.calls.append((method, path, payload, bearer))
                if method == "GET":
                    return {"node_id": "PR_abc", "number": 3037, "state": "open"}
                query = "" if not isinstance(payload, dict) else str(payload.get("query") or "")
                if query.startswith("mutation"):
                    raise RelayGitHubError(502, "lost")
                return {
                    "data": {
                        "repository": {
                            "pullRequest": {
                                "id": "PR_abc",
                                "autoMergeRequest": None,
                                "mergeQueueEntry": entry,
                            }
                        }
                    }
                }

        c = Queued()
        h = WorkflowVerbs(
            c, Policy(), "swu-wise", "private", "swu-wise", "wf_automerge_enable", REPO
        )
        self.assertEqual(
            h.run("wf_automerge_enable", {"repo": REPO, "number": 3037, "method": "SQUASH"}),
            {"pull": {"id": "PR_abc", "mergeQueueEntry": entry}},
        )

    def test_github_s_own_refusal_reason_is_classified_into_a_fixed_string(self):
        """GitHub says why it refused the enable;  the caller gets a fixed reason.

        The provider's prose never leaves the relay:  the message is matched here and
        only one of the fixed reasons is returned.  A message that matches no known
        reason keeps the generic refusal.
        """
        from git_relay.workflow_verbs import (
            AUTO_MERGE_REFUSED,
            AUTO_MERGE_REFUSED_BASE,
            AUTO_MERGE_REFUSED_CHECKS,
            AUTO_MERGE_REFUSED_MERGEABLE,
            AUTO_MERGE_REFUSED_REPO,
        )

        class Refusing(Client):
            def __init__(self, message):
                super().__init__()
                self.message = message

            def _call(self, method, path, payload=None, bearer=None):
                self.calls.append((method, path, payload, bearer))
                if method == "GET":
                    return {"node_id": "PR_abc", "number": 3037, "state": "open"}
                query = "" if not isinstance(payload, dict) else str(payload.get("query") or "")
                if query.startswith("mutation"):
                    return {
                        "errors": [
                            {
                                "type": "UNPROCESSABLE",
                                "message": self.message,
                            }
                        ]
                    }
                return {
                    "data": {
                        "repository": {"pullRequest": {"id": "PR_abc", "autoMergeRequest": None}}
                    }
                }

        args = {"repo": REPO, "number": 3037, "method": "SQUASH"}
        cases = (
            ("Required status checks are not passing", AUTO_MERGE_REFUSED_CHECKS),
            ("Pull request is not mergeable", AUTO_MERGE_REFUSED_MERGEABLE),
            ("Base branch does not allow auto-merge", AUTO_MERGE_REFUSED_BASE),
            ("This repository does not allow auto-merge", AUTO_MERGE_REFUSED_REPO),
            # The unhyphenated spelling is classified the same way.
            ("Auto merge is not allowed for this repository", AUTO_MERGE_REFUSED_REPO),
            ("Base branch is not allowed to auto merge", AUTO_MERGE_REFUSED_BASE),
            # A message that merely mentions a base branch is not an auto-merge
            # refusal about that branch,  so it keeps the generic answer.
            ("Base branch is protected", AUTO_MERGE_REFUSED),
            ("Something else entirely", AUTO_MERGE_REFUSED),
        )
        for message, expected in cases:
            h = WorkflowVerbs(
                Refusing(message),
                Policy(),
                "swu-wise",
                "private",
                "swu-wise",
                "wf_automerge_enable",
                REPO,
            )
            with self.assertRaises(Refused) as caught:
                h.run("wf_automerge_enable", args)
            self.assertEqual(str(caught.exception), expected, message)
            # The provider's own words are never part of the answer.
            self.assertNotIn(message, str(caught.exception))

    def test_a_refusal_on_a_pull_request_that_can_merge_now_says_so(self):
        """OPS-1191: GitHub refuses an enable when nothing is left to wait for.

        The provider's wording for that is the same as for a draft or a closed pull
        request, so the relay reads the pull request instead of classifying the
        prose.  Only a fresh read of mergeable and clean turns the generic refusal
        into this reason; a classified reason always keeps its own.
        """
        from git_relay.workflow_verbs import (
            AUTO_MERGE_REFUSED,
            AUTO_MERGE_REFUSED_CHECKS,
            AUTO_MERGE_REFUSED_READY,
        )

        class Refusing(Client):
            def __init__(self, message, pull=None, fail_read=False):
                super().__init__()
                self.message = message
                self.pull = pull
                self.fail_read = fail_read
                self.reads = 0

            def _call(self, method, path, payload=None, bearer=None):
                self.calls.append((method, path, payload, bearer))
                if method == "GET":
                    self.reads += 1
                    if self.fail_read and self.reads > 1:
                        raise RelayGitHubError(502, "lost")
                    return self.pull
                query = "" if not isinstance(payload, dict) else str(payload.get("query") or "")
                if query.startswith("mutation"):
                    return {"errors": [{"type": "UNPROCESSABLE", "message": self.message}]}
                return {
                    "data": {
                        "repository": {"pullRequest": {"id": "PR_abc", "autoMergeRequest": None}}
                    }
                }

        plain = {"node_id": "PR_abc", "number": 3037, "state": "open"}
        args = {"repo": REPO, "number": 3037, "method": "SQUASH"}

        def refusal(client):
            h = WorkflowVerbs(
                client, Policy(), "swu-wise", "private", "swu-wise", "wf_automerge_enable", REPO
            )
            with self.assertRaises(Refused) as caught:
                h.run("wf_automerge_enable", args)
            return str(caught.exception)

        wording = "Pull request is not in the correct state to enable auto-merge"
        ready = {**plain, "mergeable": True, "mergeable_state": "clean"}
        self.assertEqual(refusal(Refusing(wording, ready)), AUTO_MERGE_REFUSED_READY)
        # Any other state keeps the generic answer: the wording alone proves nothing.
        for pull in (
            plain,
            {**plain, "mergeable": True, "mergeable_state": "blocked"},
            {**plain, "mergeable": True, "mergeable_state": "behind"},
            {**plain, "mergeable": False, "mergeable_state": "dirty"},
            {**plain, "mergeable": None, "mergeable_state": "unknown"},
            {**plain, "mergeable": "true", "mergeable_state": "clean"},
        ):
            self.assertEqual(refusal(Refusing(wording, pull)), AUTO_MERGE_REFUSED, repr(pull))
        # A state read that fails answers nothing, so the generic refusal stands.
        self.assertEqual(refusal(Refusing(wording, ready, fail_read=True)), AUTO_MERGE_REFUSED)
        # A reason GitHub named keeps its own, whatever the pull request's state.
        self.assertEqual(
            refusal(Refusing("Required status checks are not passing", ready)),
            AUTO_MERGE_REFUSED_CHECKS,
        )

    def test_a_typed_graphql_refusal_is_not_a_retryable_miss(self):
        from git_relay.workflow_verbs import AUTO_MERGE_NOT_ARMED, AUTO_MERGE_REFUSED

        class Typed(Client):
            def __init__(self, kind, arm):
                super().__init__()
                self.kind = kind
                self.arm = arm

            def _call(self, method, path, payload=None, bearer=None):
                self.calls.append((method, path, payload, bearer))
                if method == "GET":
                    return {"node_id": "PR_abc", "number": 3037, "state": "open"}
                query = "" if not isinstance(payload, dict) else str(payload.get("query") or "")
                if query.startswith("mutation"):
                    return {"errors": [{"type": self.kind}]}
                return {
                    "data": {
                        "repository": {
                            "pullRequest": {"id": "PR_abc", "autoMergeRequest": self.arm}
                        }
                    }
                }

        args = {"repo": REPO, "number": 3037, "method": "SQUASH"}
        refused = Typed("UNPROCESSABLE", None)
        h = WorkflowVerbs(
            refused, Policy(), "swu-wise", "private", "swu-wise", "wf_automerge_enable", REPO
        )
        with self.assertRaises(Refused) as caught:
            h.run("wf_automerge_enable", args)
        self.assertEqual(str(caught.exception), AUTO_MERGE_REFUSED)

        limited = Typed("RATE_LIMITED", None)
        h = WorkflowVerbs(
            limited, Policy(), "swu-wise", "private", "swu-wise", "wf_automerge_enable", REPO
        )
        with self.assertRaises(Refused) as caught:
            h.run("wf_automerge_enable", args)
        self.assertEqual(str(caught.exception), AUTO_MERGE_NOT_ARMED)

        applied = Typed(
            "UNPROCESSABLE", {"enabledAt": "2026-11-11T00:00:00Z", "mergeMethod": "SQUASH"}
        )
        h = WorkflowVerbs(
            applied, Policy(), "swu-wise", "private", "swu-wise", "wf_automerge_enable", REPO
        )
        self.assertEqual(
            h.run("wf_automerge_enable", args)["pull"]["autoMergeRequest"]["enabledAt"],
            "2026-11-11T00:00:00Z",
        )

    def test_invalid_method_refused_before_preread(self):
        c = Client()
        h = WorkflowVerbs(
            c, Policy(), "swu-wise", "private", "swu-wise", "wf_automerge_enable", REPO
        )
        with self.assertRaises(Refused):
            h.run("wf_automerge_enable", {"repo": REPO, "number": 1, "method": "INVALID"})
        self.assertEqual(c.calls, [])

    def test_base64_node_slash_and_wrong_draft_receipt(self):
        c = Client(
            {"node_id": "PR/abc="},
            {
                "data": {
                    "markPullRequestReadyForReview": {
                        "pullRequest": {"id": "PR/abc=", "isDraft": True}
                    }
                }
            },
        )
        h = WorkflowVerbs(c, Policy(), "swu-wise", "private", "swu-wise", "wf_pr_ready", REPO)
        with self.assertRaises(RelayGitHubError):
            h.run("wf_pr_ready", {"repo": REPO, "number": 1})
        self.assertEqual(len(c.calls), 2)
