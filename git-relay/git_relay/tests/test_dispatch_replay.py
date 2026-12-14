import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from git_relay.audit import AuditLog
from git_relay.github_client import RelayGitHubError
from git_relay.policy import SeatPolicy
from git_relay.server import Relay

from .test_git_relay import APP_SEATS_JSON, SEAT_TOKEN, FakeMinter, StubClient

WF_TOKEN = "w" * 32
WF_SEATS = json.dumps(
    {
        "swu-wise": {
            "token": WF_TOKEN,
            "actions": ["wf_branch_create", "wf_file_put", "wf_merge_queue_enqueue"],
            "repos": ["example/*"],
            "app_slug": "swu-wise",
            "mint_permissions": {"contents": "write", "metadata": "read"},
        }
    }
)


def old_relay(tmp):
    return Relay(
        SeatPolicy(APP_SEATS_JSON),
        StubClient(),
        AuditLog(str(Path(tmp) / "audit.jsonl")),
        app_minter=FakeMinter(),
    )


def wf_relay(tmp):
    return Relay(
        SeatPolicy(WF_SEATS),
        StubClient(),
        AuditLog(str(Path(tmp) / "audit.jsonl")),
        app_minter=FakeMinter(),
        workflow_verbs_enabled=True,
    )


class NoIntentDispatchReplay(unittest.TestCase):
    """A workflow_dispatch with no intent_id is a new operation every time."""

    def args(self):
        return {"repo": "example/x", "workflow": "ci.yml", "ref": "main"}

    def test_every_no_intent_dispatch_sends_upstream(self):
        with tempfile.TemporaryDirectory() as tmp:
            relay = old_relay(tmp)
            relay._dispatch = Mock(return_value={"dispatched": True, "accepted": True})
            for _ in range(3):
                status, body = relay.handle(SEAT_TOKEN, "workflow_dispatch", self.args())
                self.assertEqual(status, 200)
                self.assertTrue(body["dispatched"])
                self.assertFalse(body["replayed"])
                self.assertTrue(body["upstream_request_sent"])
            self.assertEqual(relay._dispatch.call_count, 3)

    def test_no_intent_dispatch_unknown_outcome_still_holds(self):
        with tempfile.TemporaryDirectory() as tmp:
            relay = old_relay(tmp)
            relay._dispatch = Mock(side_effect=RelayGitHubError(500, "fixture"))
            status, body = relay.handle(SEAT_TOKEN, "workflow_dispatch", self.args())
            self.assertEqual(status, 502)
            self.assertEqual(body["outcome"], "unknown")
            status, _ = relay.handle(SEAT_TOKEN, "workflow_dispatch", self.args())
            self.assertEqual(status, 409)
            self.assertEqual(relay._dispatch.call_count, 1)

    def test_intent_dispatch_still_dedupes_on_the_intent(self):
        with tempfile.TemporaryDirectory() as tmp:
            relay = old_relay(tmp)
            relay._dispatch = Mock(return_value={"dispatched": True, "accepted": True})
            args = {**self.args(), "intent_id": "replay-fix-intent-one"}
            status, first = relay.handle(SEAT_TOKEN, "workflow_dispatch", args)
            self.assertEqual(status, 200)
            self.assertTrue(first["dispatched"])
            status, replay = relay.handle(SEAT_TOKEN, "workflow_dispatch", args)
            self.assertEqual(status, 200)
            self.assertTrue(replay["replayed"])
            self.assertFalse(replay["dispatched"])
            self.assertFalse(replay["upstream_request_sent"])
            self.assertEqual(relay._dispatch.call_count, 1)


class FencedStateSetterReplay(unittest.TestCase):
    """Fenced state setters reach GitHub again after a verified success."""

    def test_branch_create_reapplies_after_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            relay = wf_relay(tmp)
            relay._dispatch = Mock(return_value={"ref": "refs/heads/topic/x", "sha": "a" * 40})
            args = {"repo": "example/x", "branch": "topic/x", "sha": "a" * 40}
            for _ in range(2):
                status, _ = relay.handle(WF_TOKEN, "wf_branch_create", args)
                self.assertEqual(status, 200)
            self.assertEqual(relay._dispatch.call_count, 2)

    def test_file_put_keeps_strict_idempotency(self):
        # Deliberate, and pinned by test_state_reapply and
        # test_workflow_wiring: each contents put is a new commit, so a
        # repeat is answered from the store rather than re-applied.
        with tempfile.TemporaryDirectory() as tmp:
            relay = wf_relay(tmp)
            relay._dispatch = Mock(return_value={"commit": "c" * 40})
            args = {
                "repo": "example/x",
                "path": "docs/a.md",
                "branch": "topic/x",
                "message": "update a",
                "content_b64": "aGVsbG8=",
                "prior_sha": "b" * 40,
            }
            for _ in range(2):
                status, _ = relay.handle(WF_TOKEN, "wf_file_put", args)
                self.assertEqual(status, 200)
            self.assertEqual(relay._dispatch.call_count, 1)

    def test_merge_queue_enqueue_reapplies_after_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            relay = wf_relay(tmp)
            relay._dispatch = Mock(return_value={"entry": {"id": "MQE_1"}})
            args = {"repo": "example/x", "number": 7, "expected_sha": "a" * 40}
            for _ in range(2):
                status, _ = relay.handle(WF_TOKEN, "wf_merge_queue_enqueue", args)
                self.assertEqual(status, 200)
            self.assertEqual(relay._dispatch.call_count, 2)


class CompletedCallOutcomeRecordFailure(unittest.TestCase):
    """A failed outcome record must not reclassify a completed upstream call."""

    def test_finish_failure_still_answers_the_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            relay = old_relay(tmp)
            relay._dispatch = Mock(return_value={"dispatched": True, "accepted": True})
            relay.outcomes.finish = Mock(side_effect=OSError("fixture disk failure"))
            status, body = relay.handle(
                SEAT_TOKEN,
                "workflow_dispatch",
                {"repo": "example/x", "workflow": "ci.yml", "ref": "main"},
            )
            self.assertEqual(status, 200)
            self.assertTrue(body["dispatched"])
            audit = [
                json.loads(line) for line in (Path(tmp) / "audit.jsonl").read_text().splitlines()
            ]
            self.assertTrue(audit[-1]["outcome_record_failed"])


if __name__ == "__main__":
    unittest.main()
