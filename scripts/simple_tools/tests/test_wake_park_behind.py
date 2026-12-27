"""The wakes queued behind a parked wake are parked too (AFC-1136).

A held Muse Code chat takes its parked wakes at its next tool call.  Only the first queued wake was
parked, so a short turn picked up one.  These tests run the router against a chat that behaves as
the Muse adapter does:  parked wakes are handed over in the order they were parked, and a wake the
chat already took is answered `sent`.
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
import unittest
from typing import Any

from simple_tools import claude_wake as CW
from simple_tools import muse_wake as MW
from simple_tools import wake_router as WR
from simple_tools.tests.test_wake_router import NEWER, OLDER, SID_A, SID_B, Base, Killed, row


class Chat:
    """A chat that takes parked wakes."""

    def __init__(self) -> None:
        self.held = True
        self.parked: list[str] = []  # waiting for a tool call, in the order they were parked
        self.taken: list[str] = []  # handed over, in order
        self.ran: list[str] = []  # headless runs
        self.park_calls: list[str] = []
        self.park_answer: WR.Delivery | None = None

    def _park(self, wake: WR.Wake) -> WR.Delivery:
        if wake.wake_id in self.taken or wake.wake_id in self.ran:
            return WR.Delivery("sent", "hook", ack="confirmed")
        if wake.wake_id not in self.parked:
            self.parked.append(wake.wake_id)
        return WR.Delivery("busy", code="chat-live-parked")

    def deliver(self, target: WR.Target, wake: WR.Wake, host: str = "") -> WR.Delivery:
        if self.held or wake.wake_id in self.taken or wake.wake_id in self.ran:
            return self._park(wake)
        self.ran.append(wake.wake_id)
        return WR.Delivery("completed", "exec", ack="confirmed")

    def park(self, target: WR.Target, wake: WR.Wake, host: str = "") -> WR.Delivery:
        self.park_calls.append(wake.wake_id)
        if self.park_answer is not None:
            return self.park_answer
        if not self.held:
            return WR.Delivery("busy", code=WR.PARK_NOT_HELD)
        return self._park(wake)

    def tool_call(self) -> None:
        self.taken += self.parked
        self.parked = []


class ParkBehind(Base):
    def setUp(self) -> None:
        super().setUp()
        self.registry.rows = [
            row(SID_A, "AA", "First chat", assigned_at=NEWER),
            row(SID_B, "BB", "Second chat", assigned_at=OLDER),
        ]
        self.registry.letters = {"AA": self.registry.rows[0]}
        self.chat = Chat()

    def muse(self, chat: Chat | None = None, turns: Any = None, **config: Any) -> WR.Router:
        chat = chat or self.chat
        platform = WR.Platform(
            seat="CLAUDE",
            platform="claude",
            mention="Claude",
            target_re=CW.SESSION_RE,
            deliver=chat.deliver,
            deliver_turn=turns,
            park=chat.park,
        )
        return WR.Router(
            platform,
            self.router_env(),
            self.config(**config),
            self.state,
            self.key_source,
            clock=self.clock,
        )

    def send(self, router: WR.Router, *wake_ids: str, letter: str = "AA", **over: Any) -> None:
        for wake_id in wake_ids:
            self.clock.now += 1
            self.assertEqual(router.accept(self.wake(wake_id, letter=letter, **over))[0], 202)

    def settle(self, router: WR.Router, rounds: int = 8) -> None:
        for _ in range(rounds):
            self.drain(router)
            self.clock.now += WR.BUSY_BACKOFF_MAX_SECONDS

    def entry(self, wake_id: str) -> dict[str, Any]:
        return json.loads(self.pending(wake_id).read_text(encoding="utf-8"))

    def test_every_queued_wake_is_at_the_chats_next_tool_call_in_order_and_once(self) -> None:
        router = self.muse()
        self.send(router, "w-1", "w-2", "w-3")
        self.drain(router)  # no time passes:  no wait for the head's next try
        self.assertEqual(self.chat.parked, ["w-1", "w-2", "w-3"])
        self.chat.tool_call()
        self.settle(router)
        self.assertEqual(self.chat.taken, ["w-1", "w-2", "w-3"])
        self.assertEqual((self.chat.parked, self.chat.ran), ([], []))
        for wake_id in ("w-1", "w-2", "w-3"):
            self.assertEqual(self.done(wake_id)["status"], "delivered", wake_id)

    def test_a_wake_that_arrives_after_the_head_is_parked_joins_it_at_once(self) -> None:
        router = self.muse()
        self.send(router, "w-1")
        self.drain(router)
        self.send(router, "w-2")
        self.drain(router)
        self.assertEqual(self.chat.parked, ["w-1", "w-2"])
        self.assertNotIn("in_flight", self.entry("w-2"))

    def test_a_chat_that_closes_runs_each_parked_wake_once_in_order(self) -> None:
        router = self.muse()
        self.send(router, "w-1", "w-2")
        self.drain(router)
        self.chat.held, self.chat.parked = False, []
        self.settle(router)
        self.assertEqual(self.chat.ran, ["w-1", "w-2"])

    def test_a_wake_that_names_no_chat_is_not_parked_and_nothing_passes_it(self) -> None:
        router = self.muse()
        self.send(router, "w-1")
        self.drain(router)
        self.send(router, "w-2", letter="", topic="first chat")
        self.send(router, "w-3")
        self.drain(router)
        self.assertEqual(self.chat.parked, ["w-1"])
        self.chat.tool_call()
        self.settle(router)
        self.chat.tool_call()
        self.settle(router)
        self.chat.tool_call()
        self.settle(router)
        self.assertEqual(self.chat.taken, ["w-1", "w-2", "w-3"])

    def test_a_held_or_lapsed_wake_is_not_parked(self) -> None:
        for mark in ({"was_held": True}, {"held_reason": WR.HELD_SIGN_IN}):
            with self.subTest(mark=mark):
                for path in self.state.glob("*/*.json"):
                    path.unlink()
                self.chat = Chat()
                self.chat.park_answer = WR.Delivery("busy", code=WR.PARK_NOT_HELD)
                router = self.muse()
                self.send(router, "w-1", "w-2", "w-3")
                self.drain(router)  # all picked, only the head parked
                self.chat.park_answer, self.chat.park_calls = None, []
                router._entries["w-2"].update(mark)
                self.clock.now += WR.BUSY_BACKOFF_MAX_SECONDS
                self.drain(router)  # the head's next try
                self.assertEqual((self.chat.park_calls, self.chat.parked), ([], ["w-1"]))

    def test_a_chat_holds_at_most_one_turn_of_wakes(self) -> None:
        router = self.muse()
        ids = ["w-%02d" % n for n in range(WR.TURN_MAX_WAKES + 3)]
        self.send(router, *ids)
        self.drain(router)
        self.assertEqual(self.chat.parked, ids[: WR.TURN_MAX_WAKES])

    def test_an_answer_that_left_nothing_clears_the_mark(self) -> None:
        self.chat.park_answer = WR.Delivery("refused", "ssh", code="bad-request")  # an older Mac
        router = self.muse()
        self.send(router, "w-1", "w-2", "w-3")
        self.drain(router)
        self.assertEqual(set(self.chat.park_calls), {"w-2"})
        self.assertNotIn("parked", self.entry("w-2"))
        self.assertEqual(self.chat.ran, [])

    def test_a_lost_answer_keeps_the_mark_stops_the_walk_and_is_tried_again(self) -> None:
        self.chat.park_answer = WR.Delivery("refused", "ssh", code="ssh-timeout")
        router = self.muse()
        self.send(router, "w-1", "w-2", "w-3")
        self.drain(router)
        self.assertEqual(set(self.chat.park_calls), {"w-2"})
        self.assertTrue(self.entry("w-2")["parked"])
        self.assertNotIn("park_confirmed", self.entry("w-2"))
        self.chat.park_answer = None
        self.clock.now += WR.BUSY_BACKOFF_MAX_SECONDS
        self.drain(router)  # the head's next try
        self.assertEqual(self.chat.parked, ["w-1", "w-2", "w-3"])

    def test_a_router_killed_while_parking_neither_loses_nor_repeats_the_wake(self) -> None:
        def killed(target, wake, host=""):
            self.chat._park(wake)
            raise Killed

        router = self.muse()
        router.platform = dataclasses.replace(router.platform, park=killed)
        self.send(router, "w-1", "w-2")
        with self.assertRaises(Killed):
            self.drain(router)
        fresh = self.muse()
        fresh.replay()
        self.assertTrue(self.entry("w-2")["parked"])
        self.assertNotIn("in_flight", self.entry("w-2"))
        self.drain(fresh)
        self.chat.tool_call()
        self.settle(fresh)
        self.assertEqual((self.chat.taken, self.chat.ran), (["w-1", "w-2"], []))

    def test_a_parked_wake_goes_alone_never_in_a_turn(self) -> None:
        turns: list[str] = []

        def turn(target, head, riders, turn_id, host=""):
            turns.extend([head.wake_id, *[r.wake_id for r in riders]])
            return WR.Turn(self.chat.deliver(target, head, host))

        router = self.muse(turns=turn, turn_max_wakes=8)
        self.send(router, "w-1", "w-2", "w-3", message_id=5)
        self.drain(router)
        self.chat.tool_call()
        self.settle(router)
        self.assertEqual(turns, [])
        self.assertEqual(self.chat.taken, ["w-1", "w-2", "w-3"])


class MusePark(unittest.TestCase):
    def test_a_release_from_before_parking_refuses_the_request(self) -> None:
        target = {"session_id": "11111111-2222-4333-8444-555555555555", "letter": "CC"}
        target.update(host="mac", generation=1)
        MW._target_from(target)
        with self.assertRaises(ValueError):
            MW._target_from({**target, WR.PARK_ONLY: True})

    def test_the_mac_route_marks_the_request_and_reads_an_older_macs_refusal(self) -> None:
        sent: list[dict] = []
        session = "11111111-2222-4333-8444-555555555555"

        def runner(argv, **kwargs):
            if argv[-1] == CW.PREFLIGHT_COMMAND:
                return subprocess.CompletedProcess(argv, 0, "", "")
            sent.append(json.loads(kwargs["input"]))
            answer = {"wake_id": "w-1", "session_id": session, "generation": 1}
            answer["delivery"] = {"outcome": "refused", "code": "bad-request"}
            return subprocess.CompletedProcess(argv, 2, json.dumps(answer), "")

        config = {"mac_ssh": "owner@mac", "resume_timeout_seconds": 5}
        target = WR.Target(session_id=session, letter="CC", host="mac", generation=1)
        result = CW.park_remote(
            {}, config, target, WR.Wake("w-1"), platform="muse", runner=runner
        )
        self.assertIs(sent[0]["target"][WR.PARK_ONLY], True)
        self.assertEqual(result.code, "bad-request")
        self.assertIn(result.code, WR.PARK_LEFT_NOTHING)


if __name__ == "__main__":
    unittest.main()
