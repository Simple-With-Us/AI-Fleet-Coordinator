import unittest

try:
    from .test_workflow_verbs import REPO, SHA, Client, Minter, Policy
except ImportError:
    from test_workflow_verbs import REPO, SHA, Client, Minter, Policy
from git_relay.github_client import RelayGitHubError
from git_relay.workflow_verbs import Refused, WorkflowVerbs


class Queue(unittest.TestCase):
    def handle(self, c, a):
        return WorkflowVerbs(c, Policy(), "swu-wise", "own", "swu-wise", a, REPO)

    def test_fixed_mutations_own_bearer_and_atomic_enqueue_fence(self):
        for a, field in [
            ("wf_merge_queue_enqueue", "enqueuePullRequest"),
            ("wf_merge_queue_dequeue", "dequeuePullRequest"),
        ]:
            c = Client(
                {"node_id": "PR1", "head": {"sha": SHA}, "state": "open"},
                {"data": {field: {"mergeQueueEntry": {"id": "MQ1", "pullRequest": {"id": "PR1"}}}}},
            )
            self.assertEqual(
                self.handle(c, a).run(a, {"repo": REPO, "number": 1, "expected_sha": SHA})["entry"][
                    "id"
                ],
                "MQ1",
            )
            self.assertTrue(all(x[3] == "own" for x in c.calls))
            self.assertEqual(c.calls[1][1], "/graphql")
            if a.endswith("enqueue"):
                self.assertIn("expectedHeadOid:$sha,jump:false", c.calls[1][2]["query"])
                self.assertEqual(c.calls[1][2]["variables"]["sha"], SHA)

    def test_changed_head_refuses_before_mutation(self):
        for a in ("wf_merge_queue_enqueue", "wf_merge_queue_dequeue"):
            c = Client({"node_id": "PR1", "head": {"sha": "b" * 40}, "state": "open"})
            with self.assertRaises(Refused):
                self.handle(c, a).run(a, {"repo": REPO, "number": 1, "expected_sha": SHA})
            self.assertEqual(len(c.calls), 1)
            with self.assertRaises(Refused):
                WorkflowVerbs.check_shape(
                    a, {"repo": REPO, "number": 1, "expected_sha": SHA, "jump": True}, REPO
                )

    # An UNTYPED GraphQL error may follow a partial mutation, so it holds the key as unknown (below).  A TYPED
    # refusal (every error one of FORBIDDEN, NOT_FOUND, UNPROCESSABLE) plus a read-back is a settled outcome:
    # without this a seat whose first enqueue GitHub declined could never retry, because the idempotency ledger
    # refused every identical replay as "unknown" and the call never reached GitHub again.
    def _typed(self, kind="UNPROCESSABLE"):
        return {"data": None, "errors": [{"type": kind, "message": "declined"}]}

    @staticmethod
    def _readback(entry):
        return {"data": {"repository": {"pullRequest": {"id": "PR1", "mergeQueueEntry": entry}}}}

    def test_typed_refusal_with_no_entry_is_a_definite_refusal(self):
        for kind in ("UNPROCESSABLE", "FORBIDDEN", "NOT_FOUND"):
            c = Client(
                {"node_id": "PR1", "head": {"sha": SHA}, "state": "open"},
                self._typed(kind),
                self._readback(None),
            )
            with self.assertRaises(Refused):
                self.handle(c, "wf_merge_queue_enqueue").run(
                    "wf_merge_queue_enqueue", {"repo": REPO, "number": 1, "expected_sha": SHA}
                )
            self.assertEqual(len(c.calls), 3)

    def test_typed_refusal_carries_the_graphql_code_on_the_refusal(self):
        # The definite-refusal path used to discard the typed GraphQL error the
        # relay had already recorded, so the caller learned only that GitHub
        # declined.  The refusal now carries the fixed graphql_* code.
        for action, kind, code in [
            ("wf_merge_queue_enqueue", "UNPROCESSABLE", "graphql_unprocessable"),
            ("wf_merge_queue_enqueue", "FORBIDDEN", "graphql_forbidden"),
            ("wf_merge_queue_dequeue", "NOT_FOUND", "graphql_not_found"),
        ]:
            c = Client(
                {"node_id": "PR1", "head": {"sha": SHA}, "state": "open"},
                self._typed(kind),
                self._readback(None),
            )
            with self.assertRaises(Refused) as ctx:
                self.handle(c, action).run(
                    action, {"repo": REPO, "number": 1, "expected_sha": SHA}
                )
            self.assertEqual(ctx.exception.code, code)

    def test_typed_refusal_with_entry_present_is_success(self):
        entry = {
            "id": "MQ1",
            "state": "AWAITING_CHECKS",
            "position": 1,
            "jump": False,
            "enqueuedAt": "2026-11-23T22:00:00Z",
        }
        c = Client(
            {"node_id": "PR1", "head": {"sha": SHA}, "state": "open"},
            self._typed(),
            self._readback(entry),
        )
        got = self.handle(c, "wf_merge_queue_enqueue").run(
            "wf_merge_queue_enqueue", {"repo": REPO, "number": 1, "expected_sha": SHA}
        )
        self.assertEqual(got["entry"], {"id": "MQ1", "pull_request_id": "PR1"})

    def test_typed_refusal_with_unreadable_readback_stays_unknown(self):
        c = Client(
            {"node_id": "PR1", "head": {"sha": SHA}, "state": "open"},
            self._typed(),
            {"data": {"repository": {"pullRequest": {"id": "PR1"}}}},
        )
        with self.assertRaises(RelayGitHubError):
            self.handle(c, "wf_merge_queue_enqueue").run(
                "wf_merge_queue_enqueue", {"repo": REPO, "number": 1, "expected_sha": SHA}
            )

    def test_mixed_typed_errors_stay_unknown(self):
        c = Client(
            {"node_id": "PR1", "head": {"sha": SHA}, "state": "open"},
            {"data": None, "errors": [{"type": "UNPROCESSABLE"}, {"type": "FORBIDDEN"}]},
        )
        with self.assertRaises(RelayGitHubError):
            self.handle(c, "wf_merge_queue_enqueue").run(
                "wf_merge_queue_enqueue", {"repo": REPO, "number": 1, "expected_sha": SHA}
            )
        self.assertEqual(len(c.calls), 2)

    def test_typed_dequeue_refusal_with_entry_still_queued_is_definite(self):
        entry = {
            "id": "MQ1",
            "state": "QUEUED",
            "position": 1,
            "jump": False,
            "enqueuedAt": "2026-11-23T22:00:00Z",
        }
        c = Client(
            {"node_id": "PR1", "head": {"sha": SHA}, "state": "open"},
            self._typed(),
            self._readback(entry),
        )
        with self.assertRaises(Refused):
            self.handle(c, "wf_merge_queue_dequeue").run(
                "wf_merge_queue_dequeue", {"repo": REPO, "number": 1, "expected_sha": SHA}
            )
        c = Client(
            {"node_id": "PR1", "head": {"sha": SHA}, "state": "open"},
            self._typed(),
            self._readback(None),
        )
        with self.assertRaises(Refused):
            self.handle(c, "wf_merge_queue_dequeue").run(
                "wf_merge_queue_dequeue", {"repo": REPO, "number": 1, "expected_sha": SHA}
            )

    def test_graphql_partial_errors_hold_unknown(self):
        c = Client(
            {"node_id": "PR1", "head": {"sha": SHA}, "state": "open"},
            {"data": {"enqueuePullRequest": {}}, "errors": [{"message": "forbidden"}]},
        )
        with self.assertRaises(RelayGitHubError):
            self.handle(c, "wf_merge_queue_enqueue").run(
                "wf_merge_queue_enqueue", {"repo": REPO, "number": 1, "expected_sha": SHA}
            )

    def test_read_none_and_closed_projection(self):
        for entry in [
            None,
            {
                "id": "MQ1",
                "state": "QUEUED",
                "position": 1,
                "jump": False,
                "enqueuedAt": "2026-10-28T00:00:00Z",
                "private": "omit",
            },
        ]:
            c = Client(
                {"data": {"repository": {"pullRequest": {"id": "PR1", "mergeQueueEntry": entry}}}}
            )
            out = self.handle(c, "wf_merge_queue_entry").run(
                "wf_merge_queue_entry", {"repo": REPO, "number": 1}
            )
            self.assertNotIn("private", str(out))

    def test_own_permissions(self):
        m = Minter()
        WorkflowVerbs.for_action(Client(), Policy(), m, "swu-wise", "wf_merge_queue_enqueue", REPO)
        self.assertEqual(
            m.calls[0][2],
            {
                "contents": "write",
                "pull_requests": "write",
                "merge_queues": "write",
                "metadata": "read",
            },
        )

    def test_graphql_transport_on_mutation_is_outcome_unverifiable(self):
        class GraphQLDown(Client):
            def __init__(self, status):
                super().__init__({"node_id": "PR1", "head": {"sha": SHA}, "state": "open"})
                self.graphql_status = status

            def _call(self, method, path, payload=None, bearer=None):
                if path == "/graphql":
                    self.calls.append((method, path, payload, bearer))
                    raise RelayGitHubError(self.graphql_status, "upstream")
                return super()._call(method, path, payload, bearer)

        for status in (0, 408, 502):
            with self.subTest(status=status):
                c = GraphQLDown(status)
                with self.assertRaises(RelayGitHubError) as error:
                    self.handle(c, "wf_merge_queue_enqueue").run(
                        "wf_merge_queue_enqueue",
                        {"repo": REPO, "number": 1, "expected_sha": SHA},
                    )
                self.assertEqual(error.exception.status, 502)
                self.assertIn("GraphQL outcome unverifiable", str(error.exception))
                self.assertEqual(len(c.calls), 2)

        c429 = GraphQLDown(429)
        with self.assertRaises(RelayGitHubError) as error:
            self.handle(c429, "wf_merge_queue_enqueue").run(
                "wf_merge_queue_enqueue",
                {"repo": REPO, "number": 1, "expected_sha": SHA},
            )
        self.assertEqual(error.exception.status, 429)

    def test_null_or_malformed_postmutation_receipt_is_unknown(self):
        for value in (None, [], {}, "bad"):
            c = Client(
                {"node_id": "PR1", "head": {"sha": SHA}, "state": "open"},
                {"data": {"enqueuePullRequest": {"mergeQueueEntry": value}}},
            )
            with self.assertRaises(RelayGitHubError) as error:
                self.handle(c, "wf_merge_queue_enqueue").run(
                    "wf_merge_queue_enqueue", {"repo": REPO, "number": 1, "expected_sha": SHA}
                )
            self.assertEqual(error.exception.status, 502)
            self.assertEqual(len(c.calls), 2)

    def test_thread_read_bounded_and_cursor_forwarded(self):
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
        self.handle(c, "wf_review_threads").run(
            "wf_review_threads", {"repo": REPO, "number": 1, "cursor": "abc="}
        )
        self.assertIn("reviewThreads(first:5, after:$cursor)", c.calls[0][2]["query"])
        self.assertIn("comments(first:2)", c.calls[0][2]["query"])
        self.assertEqual(c.calls[0][2]["variables"]["cursor"], "abc=")
