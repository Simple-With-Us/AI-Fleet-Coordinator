"""A chat the stale sweep closed for idleness is woken by its own letter (AFC-1097).

Owner, Dec 24, 2026:  "Naming an idle chat that was marked closed should wake that chat."  The
registry answers such a letter as a miss that carries the dormant chat under `dormant_chat`;
the router's letter step and `holds` read it, and nothing else does:  a reply's letter, a topic,
an issue and recency never reach a dormant chat, and a live holder of the pair always wins.

The harness (Base) is imported from test_wake_router, not copied.

Run:  cd scripts && python3 -m unittest simple_tools.tests.test_wake_router_dormant
"""

from __future__ import annotations

from pathlib import Path
from unittest import mock

from simple_tools import claude_wake
from simple_tools import operator_registry as OR
from simple_tools import wake_router as WR
from simple_tools.claude_wake import SESSION_RE
from simple_tools.tests.test_wake_router import OLDER, SID_A, SID_B, Base, row


def dormant(sid: str, letter: str, title: str, **over) -> dict:
    """A row the stale sweep closed:  closed, its alias retired, marked dormant."""
    return row(
        sid,
        letter,
        title,
        state="closed",
        closed_at=OLDER,
        retired_at=OLDER,
        label=letter,
        dormant=True,
        **over,
    )


class DormantBase(Base):
    def setUp(self) -> None:
        super().setUp()
        self.dormant: dict[str, dict] = {}
        self.resolves = 0
        self.unread_on: set[int] = set()  # which `resolve` calls fail the dormant lookup
        fake = self.registry

        def call(env, op, params=None, *, timeout=25):
            answer = fake(env, op, params, timeout=timeout)
            if op == "resolve":
                self.resolves += 1
                if self.resolves in self.unread_on and answer.get("found") is False:
                    return {**answer, WR.DORMANT_UNREAD_KEY: True}
            if op == "resolve" and answer.get("found") is False and not answer.get("ambiguous"):
                held = self.dormant.get(params["letter"])
                if held is not None and (
                    "generation" not in params or held.get("generation") == params["generation"]
                ):
                    answer = {**answer, WR.DORMANT_KEY: dict(held)}
            return answer

        patcher = mock.patch.object(WR.registry_api, "call", call)
        patcher.start()
        self.addCleanup(patcher.stop)


class DormantLetterWakes(DormantBase):
    def test_the_key_is_the_registrys_own(self) -> None:
        self.assertEqual(WR.DORMANT_KEY, OR.DORMANT_KEY)

    def test_naming_a_swept_chat_wakes_it(self) -> None:
        self.registry.rows = [dormant(SID_A, "AA", "Idle chat")]
        self.dormant = {"AA": dormant(SID_A, "AA", "Idle chat")}
        router = self.router()
        router.accept(self.wake("w-dormant", letter="AA"))
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-dormant")])
        self.assertIs(self.done("w-dormant")["delivered"], True)

    def test_naming_a_swept_chat_with_its_generation_wakes_it(self) -> None:
        self.dormant = {"AA": dormant(SID_A, "AA", "Idle chat", generation=2)}
        router = self.router()
        router.accept(self.wake("w-gen", letter="AA", generation=2))
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-gen")])

    def test_a_live_holder_of_the_pair_wins(self) -> None:
        live = row(SID_B, "AA", "Live chat", generation=2)
        self.registry.rows = [live]
        self.registry.letters = {"AA": live}
        self.dormant = {"AA": dormant(SID_A, "AA", "Idle chat")}
        router = self.router()
        router.accept(self.wake("w-live", letter="AA"))
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_B, "w-live")])

    def test_a_reply_never_wakes_a_dormant_chat(self) -> None:
        self.registry.rows = [dormant(SID_A, "AA", "Idle chat")]
        self.dormant = {"AA": dormant(SID_A, "AA", "Idle chat")}
        router = self.router()
        pick = router.pick(self.wake("w-reply", letter="AA", linked_by="reply"), dry=True)
        self.assertIsNone(pick.target)

    def test_a_topic_wake_never_picks_a_dormant_chat(self) -> None:
        self.registry.rows = [dormant(SID_A, "AA", "Idle chat about routing")]
        self.dormant = {"AA": dormant(SID_A, "AA", "Idle chat about routing")}
        router = self.router()
        pick = router.pick(self.wake("w-topic", topic="Idle chat about routing"), dry=True)
        self.assertIsNone(pick.target)

    def test_the_sender_is_never_woken_by_its_own_letter(self) -> None:
        self.dormant = {"AA": dormant(SID_A, "AA", "Idle chat")}
        router = self.router()
        pick = router.pick(self.wake("w-self", letter="AA", sender_fragment=SID_A[:8]), dry=True)
        self.assertIsNone(pick.target)

    def test_a_chat_picked_live_and_swept_since_is_released_unless_its_letter_named_it(
        self,
    ) -> None:
        self.dormant = {"AA": dormant(SID_A, "AA", "Idle chat")}
        router = self.router()
        target = WR.Target(session_id=SID_A, letter="AA", host="server", generation=1)
        topic_wake = self.wake("w-t", topic="Idle chat")
        self.assertEqual(router._stale(target, topic_wake, "title")[0], WR.RELEASED)
        letter_wake = self.wake("w-l", letter="AA")
        self.assertEqual(router._stale(target, letter_wake, "letter")[0], "")
        reply_wake = self.wake("w-r", letter="AA", linked_by="reply")
        self.assertEqual(router._stale(target, reply_wake, "letter")[0], WR.RELEASED)
        self.assertEqual(router._stale(target, None)[0], WR.RELEASED)


class DormantLookupFailure(DormantBase):
    """One failed dormant lookup must never kill a wake that names a swept chat."""

    def test_the_key_is_the_registrys_own(self) -> None:
        self.assertEqual(WR.DORMANT_UNREAD_KEY, OR.DORMANT_UNREAD_KEY)

    def test_a_wake_outlives_a_failed_recheck_and_is_delivered_on_the_next_try(self) -> None:
        self.dormant = {"AA": dormant(SID_A, "AA", "Idle chat")}
        self.unread_on = {2}  # the pick reads well, the check before delivery does not
        router = self.router()
        router.accept(self.wake("w-blip", letter="AA"))
        self.drain(router)
        self.assertEqual(self.delivered, [])
        self.assertTrue(self.pending("w-blip").exists(), "the wake was released instead of kept")
        self.clock.now += 3600
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-blip")])

    def test_a_failed_lookup_at_the_pick_waits_and_wakes_nobody_else(self) -> None:
        self.registry.rows = [row(SID_B, "BB", "Idle chat about routing")]
        self.unread_on = {1}
        router = self.router()
        pick = router.pick(
            self.wake("w-pick", letter="AA", topic="Idle chat about routing"), dry=True
        )
        self.assertEqual((pick.target, pick.reason, pick.retry), (None, WR.REGISTRY_UNAVAILABLE, True))

    def test_only_a_wake_that_names_the_letter_waits_for_the_swept_chat(self) -> None:
        router = self.router()
        target = WR.Target(session_id=SID_A, letter="AA", host="server", generation=1)
        self.unread_on = {1, 2}
        named = self.wake("w-l", letter="AA")
        self.assertEqual(router._stale(target, named, "letter")[0], WR.REGISTRY_UNAVAILABLE)
        topic_wake = self.wake("w-t", topic="Idle chat")
        self.assertEqual(router._stale(target, topic_wake, "title")[0], WR.RELEASED)

    def test_a_last_look_takes_an_unread_miss_as_no_proof(self) -> None:
        target = WR.Target(session_id=SID_A, letter="AA", host="server", generation=1)
        answer = {"label": "AA", "found": False, WR.DORMANT_UNREAD_KEY: True}
        self.assertIsNone(WR.holds(answer, target, "CLAUDE", SESSION_RE))


class LastLooks(Base):
    """Every platform's own last look takes a failed dormant lookup as an outage."""

    def test_every_platform_that_asks_holds_answers_an_unread_miss_as_an_outage_first(self) -> None:
        folder = Path(WR.__file__).parent
        looks = [p for p in sorted(folder.glob("*_wake.py")) if "WR.holds(" in p.read_text(encoding="utf-8")]
        self.assertGreaterEqual(len(looks), 8)
        for path in looks:
            with self.subTest(path.name):
                source = path.read_text(encoding="utf-8")
                before, _, _ = source.partition("held = WR.holds(")
                self.assertIn("if WR.dormant_unread(answer):", before[-400:])
                self.assertIn("return WR.registry_outage(", before[-400:])

    def test_the_claude_last_look_is_busy_and_spends_no_attempt(self) -> None:
        target = WR.Target(session_id=SID_A, letter="AA", host="server", generation=1)
        answer = {"label": "AA", "found": False, WR.DORMANT_UNREAD_KEY: True}
        with mock.patch.object(WR.registry_api, "call", return_value=answer):
            delivery = claude_wake._recheck(self.router_env(), target)
        self.assertEqual((delivery.outcome, delivery.code), ("busy", WR.REGISTRY_UNAVAILABLE))


class DormantHolds(Base):
    """The platforms' own last look (`holds`) before they deliver."""

    def target(self, generation: int = 1) -> WR.Target:
        return WR.Target(session_id=SID_A, letter="AA", host="server", generation=generation)

    def miss(self, held: dict | None) -> dict:
        answer = {"label": "AA", "found": False}
        if held is not None:
            answer[WR.DORMANT_KEY] = held
        return answer

    def test_a_dormant_chat_holds_its_own_letter(self) -> None:
        answer = self.miss(dormant(SID_A, "AA", "Idle"))
        self.assertIs(WR.holds(answer, self.target(), "CLAUDE", SESSION_RE), True)

    def test_another_generation_or_session_does_not_hold(self) -> None:
        answer = self.miss(dormant(SID_A, "AA", "Idle", generation=2))
        self.assertIs(WR.holds(answer, self.target(1), "CLAUDE", SESSION_RE), False)
        answer = self.miss(dormant(SID_B, "AA", "Idle"))
        self.assertIs(WR.holds(answer, self.target(), "CLAUDE", SESSION_RE), False)

    def test_a_plain_miss_or_an_unmarked_row_does_not_hold(self) -> None:
        self.assertIs(WR.holds(self.miss(None), self.target(), "CLAUDE", SESSION_RE), False)
        unmarked = {k: v for k, v in dormant(SID_A, "AA", "Idle").items() if k != "dormant"}
        self.assertIs(WR.holds(self.miss(unmarked), self.target(), "CLAUDE", SESSION_RE), False)
        other_seat = dormant(SID_A, "AA", "Idle", seat="CODEX")
        self.assertIs(WR.holds(self.miss(other_seat), self.target(), "CLAUDE", SESSION_RE), False)

    def test_a_dormant_row_on_a_found_answer_is_ignored(self) -> None:
        answer = {**row(SID_B, "AA", "Live"), "found": True, WR.DORMANT_KEY: dormant(SID_A, "AA", "x")}
        self.assertIsNone(WR.dormant_row(answer))
