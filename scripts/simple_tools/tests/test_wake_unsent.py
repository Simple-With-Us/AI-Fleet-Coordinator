"""A wake nothing received is sent again with the same wake id (AFC-1113).

The listener used to give up after 4 attempts, about 17 seconds, while a router upgrade can keep intake
closed for two minutes.  These tests drive the real daemon against a fake routine and a port nothing
listens on.
"""

from __future__ import annotations

import socket
import unittest
from typing import Any
from unittest import mock

from simple_tools import adapters as A
from simple_tools import live as L
from simple_tools import wakes as W
from simple_tools.tests.test_daemon import MENTION
from simple_tools.tests.test_wake_receipts import ReceiptHarness, router_seat

REFUSED = "ConnectionRefusedError"


def result(history: list[Any], accepted: bool = False) -> A.RoutineResult:
    out = A.RoutineResult()
    out.history = list(history)
    out.accepted = accepted
    return out


class NeverReceivedTests(unittest.TestCase):
    def test_only_attempts_that_stored_nothing_count(self) -> None:
        self.assertTrue(A.safe_to_resend(result([REFUSED] * 4), router=False))
        self.assertTrue(A.safe_to_resend(result([REFUSED]), router=True))
        self.assertTrue(A.safe_to_resend(result([503] * 4), router=True))
        self.assertTrue(A.safe_to_resend(result([REFUSED, REFUSED, 503, 503]), router=True))

    def test_a_dropped_connection_counts_only_for_the_router(self) -> None:
        for name in A.DROPPED_CONNECTION:
            with self.subTest(name=name):
                self.assertTrue(A.safe_to_resend(result([name] * 4), router=True))
                self.assertTrue(A.safe_to_resend(result([name, REFUSED, 503]), router=True))
                self.assertFalse(A.safe_to_resend(result([name] * 4), router=False))

    def test_anything_the_receiver_may_have_taken_does_not(self) -> None:
        for history in (
            ["timeout", REFUSED, REFUSED, REFUSED],
            [REFUSED, REFUSED, REFUSED, "timeout"],
            ["RemoteDisconnected", "timeout"],
            ["SSLCertVerificationError"],
            [500],
            [502],
            [401],
            [],
        ):
            with self.subTest(history=history):
                self.assertFalse(A.safe_to_resend(result(history), router=True))
        # Another receiver's 503 says nothing about whether it kept the wake.
        self.assertFalse(A.safe_to_resend(result([503]), router=False))
        self.assertFalse(A.safe_to_resend(result([REFUSED], accepted=True), router=True))

    def test_the_wait_doubles_to_five_minutes(self) -> None:
        self.assertEqual(
            [A.unsent_delay(n) for n in range(7)], [30.0, 60.0, 120.0, 240.0, 300.0, 300.0, 300.0]
        )


class RearmTests(ReceiptHarness):
    def setUp(self) -> None:
        super().setUp()
        # A port nothing listens on:  what a sender sees while the router and its front are stopped.
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.down_url = "http://127.0.0.1:%d/wake/CLAUDE" % probe.getsockname()[1]

    def down_daemon(self, **kw: Any) -> Any:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.down_url)
        # The in-call retries wait on the fake clock.
        daemon.routine_runner = A.RoutineRunner(sleep=self.clock.sleep, clock=self.clock.monotonic)
        self.assertTrue(daemon.connect_seat("CLAUDE"), daemon.seats["CLAUDE"].error)
        return daemon

    def router_returns(self, daemon: Any) -> None:
        daemon.env["CLAUDE_ROUTINE_URL"] = self.url()

    def send(self, daemon: Any, *, owner: bool = False, catch_up: bool = False) -> str:
        """One wake of CLAUDE through the worker's own path."""
        runner = daemon.seats["CLAUDE"]
        self.message_id += 1
        now = self.clock.time()
        row = {
            "seq": self.message_id,
            "id": self.message_id,
            "kind": "message",
            "type": "stream",
            "channel": "simple-tools",
            "topic": "t",
            "sender": "Codex",
            "sender_id": 11,
            "is_bot": True,
            "content": MENTION,
            "classes": ["eligible", "direct"],
            "wake_worthy": True,
            "ts": now,
        }
        L.append_jsonl(runner.paths.seat_inbox, [row])
        wake_id = "w%d-%08x" % (int(now), self.message_id)
        pending = W.Pending(wake_id, "CLAUDE", row, owner=owner, now=now, due=now)
        pending.add(row, owner)
        pending.catch_up = catch_up
        runner.ledger.append(pending.row("queued", now))
        daemon.run_routine(runner, pending, now)
        return wake_id

    def step(self, daemon: Any, seconds: float) -> None:
        self.clock.advance(seconds)
        daemon.tick()
        daemon.run_jobs("CLAUDE")

    def rows(self, wake_id: str) -> list[dict[str, Any]]:
        return [r for r in self.ledger() if r.get("wake_id") == wake_id]

    def last(self, wake_id: str) -> dict[str, Any]:
        return self.rows(wake_id)[-1]

    def attempts(self, wake_id: str) -> int:
        return len([r for r in self.rows(wake_id) if r["state"] == "started"])

    def notices(self) -> list[str]:
        return [str(b) for b in self.banners if "not reaching" in str(b) or "did not reach" in str(b)]

    def test_refused_is_queued_and_sent_again_with_the_same_wake_id(self) -> None:
        daemon = self.down_daemon()
        wake_id = self.send(daemon)
        row = self.last(wake_id)
        self.assertEqual((row["state"], row["unsent_tries"]), ("queued", 1))
        self.assertEqual(row["unsent_error"], "network: ConnectionRefusedError")
        self.assertAlmostEqual(row["due"] - row["ts"], 30.0)
        self.router_returns(daemon)
        self.step(daemon, 10)
        self.assertEqual(self.routine.received, [], "not before the wait is over")
        self.routine.script.append(202)
        self.step(daemon, 21)
        self.assertEqual([r.json()["wake_id"] for r in self.routine.received], [wake_id])
        self.assertEqual(self.last(wake_id)["state"], "done")
        self.assertEqual(self.attempts(wake_id), 2)
        self.assertEqual(self.notices(), [])

    def test_a_503_from_the_router_is_sent_again(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        daemon.routine_runner = A.RoutineRunner(sleep=self.clock.sleep, clock=self.clock.monotonic)
        self.assertTrue(daemon.connect_seat("CLAUDE"), daemon.seats["CLAUDE"].error)
        self.routine.script.extend([503, 503, 503, 503, 202])
        wake_id = self.send(daemon)
        self.assertEqual(self.last(wake_id)["state"], "queued")
        self.step(daemon, 31)
        self.assertEqual(self.last(wake_id)["state"], "done")
        self.assertEqual({r.json()["wake_id"] for r in self.routine.received}, {wake_id})

    def test_a_timeout_followed_by_refused_stays_failed(self) -> None:
        daemon = self.down_daemon()
        mixed = result(["timeout", REFUSED, REFUSED, REFUSED])
        mixed.error = "network: ConnectionRefusedError"
        with mock.patch.object(daemon.routine_runner, "deliver", return_value=mixed):
            wake_id = self.send(daemon)
        self.assertEqual(self.last(wake_id)["state"], "failed")
        self.assertNotIn("unsent_since", self.last(wake_id))
        self.assertEqual(daemon.coalescer.pending, {})

    def test_a_catch_up_stays_failed(self) -> None:
        daemon = self.down_daemon()
        wake_id = self.send(daemon, catch_up=True)
        self.assertEqual(self.last(wake_id)["state"], "failed")
        self.step(daemon, 60)
        self.assertEqual(self.attempts(wake_id), 1)

    def test_the_cap_gives_failed_and_a_notice(self) -> None:
        daemon = self.down_daemon()
        started = self.clock.time()
        wake_id = self.send(daemon)
        for _ in range(400):
            if self.last(wake_id)["state"] == "failed":
                break
            self.step(daemon, 10)
        self.assertEqual(self.last(wake_id)["state"], "failed")
        kept = self.clock.time() - started
        self.assertGreaterEqual(kept, A.UNSENT_CAP_SECONDS)
        self.assertLess(kept, A.UNSENT_CAP_SECONDS + 120)
        # 30, 60, 120, 240 and then every 300 seconds, the last at the cap.
        self.assertEqual(self.attempts(wake_id), 10)
        self.assertEqual(len(self.notices()), 1)
        self.assertIn("not reaching", self.notices()[0])
        self.step(daemon, 600)
        self.assertEqual(self.attempts(wake_id), 10, "a failed wake is never sent again")

    def test_an_owner_wake_at_the_cap_gets_its_own_notice_only(self) -> None:
        daemon = self.down_daemon()
        wake_id = self.send(daemon, owner=True)
        for _ in range(400):
            if self.last(wake_id)["state"] == "failed":
                break
            self.step(daemon, 10)
        self.assertEqual(len(self.notices()), 1)
        self.assertIn("did not reach", self.notices()[0])

    def test_a_peer_wake_about_to_turn_stale_is_failed_and_told_not_dropped(self) -> None:
        daemon = self.down_daemon()
        daemon.config.stale_after = 300.0
        wake_id = self.send(daemon)
        for _ in range(60):
            if self.last(wake_id)["state"] != "queued":
                break
            self.step(daemon, 10)
        self.assertEqual(self.last(wake_id)["state"], "failed")
        self.assertEqual(len(self.notices()), 1)
        self.assertNotIn("dropped", [r["state"] for r in self.rows(wake_id)])

    def test_a_re_armed_wake_that_turns_stale_while_held_up_is_told_not_dropped_silently(
        self,
    ) -> None:
        daemon = self.down_daemon()
        wake_id = self.send(daemon)
        self.step(daemon, daemon.config.stale_after + 60)  # the listener ran nothing for hours
        row = self.last(wake_id)
        self.assertEqual((row["state"], row["reason"]), ("dropped", "stale"))
        self.assertEqual(len(self.notices()), 1)
        self.assertEqual(self.attempts(wake_id), 1)

    def test_a_restart_while_armed_reloads_the_wake_once_and_keeps_its_limit(self) -> None:
        daemon = self.down_daemon()
        wake_id = self.send(daemon)
        since = self.last(wake_id)["unsent_since"]
        self.step(daemon, 31)  # a second refusal
        self.assertEqual(self.last(wake_id)["unsent_tries"], 2)
        daemon.shutdown()
        again = self.down_daemon()
        again._recover_ledgers()  # run() does this at start;  twice still leaves one
        held = [p for p in again.coalescer.pending.values() if p.wake_id == wake_id]
        self.assertEqual(len(held), 1)
        self.assertEqual((held[0].unsent_since, held[0].unsent_tries), (since, 2))
        self.router_returns(again)
        self.routine.script.append(202)
        self.step(again, 61)
        self.step(again, 61)
        self.assertEqual([r.json()["wake_id"] for r in self.routine.received], [wake_id])
        self.assertEqual(self.last(wake_id)["state"], "done")

    def test_a_newer_message_in_the_topic_is_its_own_wake(self) -> None:
        daemon = self.down_daemon()
        wake_id = self.send(daemon)
        daemon.tick()  # the coalescer takes the re-armed wake back
        runner = daemon.seats["CLAUDE"]
        daemon.offer_wake(
            runner,
            {"id": self.message_id + 500, "channel": "simple-tools", "topic": "t", "type": "stream",
             "ts": self.clock.time()},
            owner=False,
        )
        held = list(daemon.coalescer.pending.values())
        self.assertEqual(len(held), 2)
        armed = [p for p in held if p.wake_id == wake_id][0]
        self.assertEqual(armed.trigger_ids, [self.message_id])


if __name__ == "__main__":
    unittest.main()
