import unittest
from dataclasses import replace

from simple_tools import wake_router as W

from review_alerts import detect, service, wakes

REPO = "Org/Repo"
HEAD = "a" * 40
BASE = "b" * 40


class BlockerProof(unittest.TestCase):
    def accepted(self, row):
        proof = service.source_identity(row)
        self.assertIsNotNone(proof)
        wake = W.Wake(
            wake_id=wakes.wake_id_for(REPO, 1, row["kind"], row["event_id"]), require_pr=REPO + "#1"
        )
        self.assertEqual(W.source_event(proof, wake), proof)
        return proof, wake

    def test_ci_batch_has_exact_source_members_and_roundtrips(self):
        runs = [
            dict(
                id=i,
                head_sha=HEAD,
                name="test" + str(i),
                status="completed",
                conclusion="failure",
                completed_at="2026-11-28T20:00:00Z",
            )
            for i in [2, 1]
        ]
        row = next(
            x
            for x in detect.derive(REPO, 1, HEAD, [], [], runs, {}, pull={})
            if x["kind"] == "ci_failed"
        )
        row["epoch"] = 0
        proof, wake = self.accepted(row)
        self.assertEqual(proof["event_id"], "ci1+2")
        self.assertEqual([m["id"] for m in proof["members"]], [1, 2])
        self.assertIsNone(service.source_identity({**row, "members": None}))
        self.assertIsNone(W.source_event({**proof, "event_id": "ci2"}, wake))
        self.assertIsNone(W.source_event({**proof, "observation": {}}, wake))

    def test_conflict_state_observation_roundtrips_without_inventing_old_time(self):
        row = dict(
            repo=REPO,
            number=1,
            kind="merge_blocked",
            event_id="mb" + HEAD + ":" + BASE + ":conflicts",
            epoch=0,
            observed_time="2026-11-28T20:00:00Z",
            observation=dict(head=HEAD, base=BASE, blockers=["conflicts"]),
        )
        proof, wake = self.accepted(row)
        self.assertIsNone(service.source_identity({**row, "observed_time": None}))
        self.assertIsNone(
            W.source_event({**proof, "observation": {**proof["observation"], "base": ""}}, wake)
        )
        self.assertIsNone(W.source_event({**proof, "members": []}, wake))
        copied = W.source_event(proof, wake)
        proof["observation"]["blockers"].append("merge_gate")
        self.assertEqual(copied["observation"]["blockers"], ["conflicts"])

    def test_unbound_or_changed_semantic_wake_never_qualifies(self):
        row = dict(
            repo=REPO,
            number=1,
            kind="merge_blocked",
            event_id="mb" + HEAD + ":merge_gate",
            epoch=0,
            observed_time="2026-11-28T20:00:00Z",
            observation=dict(head=HEAD, base="", blockers=["merge_gate"]),
        )
        proof, wake = self.accepted(row)
        self.assertIsNone(W.source_event(proof, replace(wake, require_pr=REPO + "#2")))
        self.assertIsNone(W.source_event(proof, replace(wake, wake_id="ra-other")))
        self.assertIsNone(W.source_event({**proof, "epoch": 1}, wake))


class PersistedObservation(unittest.TestCase):
    def test_post_and_resubmit_keep_original_observation_instant(self):
        import tempfile

        from review_alerts.tests import test_review_alerts as t
        from review_alerts.tests.test_conflicts import pull

        class Router(t.FakeRouter):
            def submit(self, *args, **kw):
                self.proof = kw.get("source_event")
                return super().submit(*args, **kw)

        with tempfile.TemporaryDirectory() as tmp:
            router = Router()
            svc = t.ServiceCycleTests()._service(
                tmp, [t.claimed_owner()], t.FakeRead(pr=pull()), router
            )
            svc.clock = lambda: 1000
            svc.cycle()
            proof = dict(router.proof)
            row = svc.store.get(
                t.REPO, 7, "merge_blocked", "mb" + t.HEAD + ":" + "b" * 40 + ":conflicts"
            )
            self.assertEqual(proof["source_epoch"], 1000)
            self.assertTrue(row["observed_time"])
            svc.clock = lambda: 2000
            svc._resubmit(row, t.claimed_owner(), {"submitted": 0, "held": 0})
            self.assertEqual(router.proof, proof)
