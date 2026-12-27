"""AFC-977:  bounded waits on a busy chat, honest replay, and re-picks on platform-declared
ineligible targets (wake_router `OCCUPIED_CODES`, `busy_ceiling_seconds`, `TARGET_INELIGIBLE`)."""

from __future__ import annotations

import dataclasses
import json
import re
import types
import unittest
from unittest import mock

from simple_tools import claude_wake as CW
from simple_tools import wake_service as WSVC
from simple_tools.tests.test_wake_router import (
    Base as _RouterBase,
    NEWER,
    OLDER,
    SID_A,
    SID_B,
    UnconfirmedConfig,
    WR,
    row,
)
from simple_tools.tests.test_wake_turns import TurnBase

DECLARED = "not-interactive-chat"  # a platform's own ineligible code, as Codex declares it


class Caps(_RouterBase):
    def setUp(self) -> None:
        super().setUp()
        self.registry.rows = [
            row(SID_A, "AA", "First chat", assigned_at=NEWER),
            row(SID_B, "BB", "Second chat", assigned_at=OLDER),
        ]
        self.registry.letters = {"AA": row(SID_A, "AA", "First chat", assigned_at=NEWER)}

    def busy_on_a(self, code: str = "session-busy", outcome: str = "busy"):
        """A deliver that answers `code` for the first chat and completes for any other."""

        def deliver(target, wake, host=""):
            self.delivered.append((target.session_id, wake.wake_id))
            if target.session_id == SID_A:
                return WR.Delivery(outcome, "fake", code=code)
            return WR.Delivery("completed", "fake", ack="confirmed")

        return deliver

    def step(self, router: WR.Router, seconds: float, rounds: int) -> None:
        for _ in range(rounds):
            self.drain(router)
            self.clock.now += seconds

    def done_or_none(self, wake_id: str = "w-1") -> dict | None:
        path = self.state / "done" / (wake_id + ".json")
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    # ---- R2:  only an occupied chat or an outage pauses the age ------------------------------

    def test_a_permanent_unavailable_answer_ages_out_at_max_age(self) -> None:
        router = self.router(deliver=self.busy_on_a("unavailable"), max_age_seconds=1000)
        router.accept(self.wake(letter="AA"))
        self.step(router, WR.BUSY_BACKOFF_MAX_SECONDS, 8)
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["delivered"]), ("dead", False))
        self.assertFalse(self.pending().exists())

    def test_tui_not_attached_also_ages(self) -> None:
        router = self.router(deliver=self.busy_on_a("tui-not-attached"), max_age_seconds=1000)
        router.accept(self.wake(letter="AA"))
        self.step(router, WR.BUSY_BACKOFF_MAX_SECONDS, 8)
        self.assertEqual(self.done()["status"], "dead")

    def test_an_addressed_wake_on_a_busy_chat_that_is_not_occupied_ages_past_the_ceiling(
        self,
    ) -> None:
        # The design's "a permanent `unavailable` ends dead at max_age":  with the ceiling below
        # the age limit, an addressed wake is not ended at the ceiling by an answer that ages it.
        for code in ("unavailable", "tui-not-attached"):
            with self.subTest(code=code):
                self.delivered = []
                for folder in ("pending", "done"):
                    for path in (self.state / folder).glob("*.json"):
                        path.unlink()
                router = self.router(
                    deliver=self.busy_on_a(code), busy_ceiling_seconds=600, max_age_seconds=1500
                )
                router.accept(self.wake(letter="AA"))
                self.step(router, WR.BUSY_BACKOFF_MAX_SECONDS, 5)  # 900 s:  past the ceiling
                self.assertTrue(self.pending().exists())
                self.step(router, WR.BUSY_BACKOFF_MAX_SECONDS, 6)
                receipt = self.done()
                self.assertEqual((receipt["status"], receipt["code"]), ("dead", WR.EXPIRED))
                self.assertEqual({sid for sid, _ in self.delivered}, {SID_A})

    def test_an_addressed_follower_stays_when_its_head_moves_off_a_chat_that_ages(self) -> None:
        router = self.router(
            deliver=self.busy_on_a("unavailable"), busy_ceiling_seconds=600, max_age_seconds=5000
        )
        router.accept(self.wake("w-1", topic="chat"))
        self.drain(router)
        self.clock.now += 1
        router.accept(self.wake("w-2", letter="AA"))
        self.step(router, WR.BUSY_BACKOFF_MAX_SECONDS, 5)
        self.assertEqual(self.done("w-1")["session_id"], SID_B)
        self.assertTrue(self.pending("w-2").exists())  # it ages out on its own, not at the head's

    def test_an_unaddressed_wake_on_a_busy_chat_that_is_not_occupied_re_picks(self) -> None:
        # The design's `tui-not-attached` and Codex `unavailable`:  a busy answer that ages the
        # wake still counts toward the ceiling, so an unaddressed wake moves on at the ceiling.
        for code in ("tui-not-attached", "unavailable"):
            with self.subTest(code=code):
                self.delivered = []
                for folder in ("pending", "done"):
                    for path in (self.state / folder).glob("*.json"):
                        path.unlink()
                router = self.router(deliver=self.busy_on_a(code), busy_ceiling_seconds=600)
                router.accept(self.wake(topic="chat"))
                self.step(router, WR.BUSY_BACKOFF_MAX_SECONDS, 6)
                receipt = self.done()
                self.assertEqual((receipt["status"], receipt["session_id"]), ("delivered", SID_B))
                self.assertEqual(receipt["rejected_targets"][0]["code"], WR.BUSY_CEILING)

    def test_an_occupied_chat_pauses_the_age_until_the_ceiling(self) -> None:
        router = self.router(
            deliver=self.busy_on_a("session-busy"),
            max_age_seconds=100,
            busy_ceiling_seconds=3600,
        )
        router.accept(self.wake(letter="AA"))
        self.step(router, 300, 6)  # 1800 seconds:  long past max_age, short of the ceiling
        self.assertTrue(self.pending().exists())
        self.step(router, 300, 8)
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["code"]), ("dead", WR.BUSY_CEILING))
        self.assertIs(receipt["delivered"], False)
        self.assertEqual({sid for sid, _ in self.delivered}, {SID_A})

    def test_an_unaddressed_wake_is_picked_again_at_the_ceiling(self) -> None:
        router = self.router(deliver=self.busy_on_a("chat-live"), busy_ceiling_seconds=600)
        router.accept(self.wake(topic="chat"))
        self.step(router, 300, 6)
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["session_id"]), ("delivered", SID_B))
        self.assertEqual(
            [(b["session_id"], b["code"]) for b in receipt["rejected_targets"]],
            [(SID_A, WR.BUSY_CEILING)],
        )

    def test_ceiling_re_picks_are_bounded(self) -> None:
        def deliver(target, wake, host=""):
            self.delivered.append((target.session_id, wake.wake_id))
            return WR.Delivery("busy", "fake", code="session-busy")

        router = self.router(deliver=deliver, busy_ceiling_seconds=60, max_attempts=1)
        router.accept(self.wake(topic="chat"))
        self.step(router, 600, 10)
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["code"]), ("dead", WR.BUSY_CEILING))
        self.assertEqual(len(receipt["rejected_targets"]), 1)

    def test_an_outage_never_ages_and_has_no_ceiling(self) -> None:
        router = self.router(
            deliver=self.busy_on_a(WR.REGISTRY_UNAVAILABLE, outcome="unreachable"),
            max_age_seconds=100,
            busy_ceiling_seconds=60,
        )
        router.accept(self.wake(letter="AA"))
        self.step(router, 10000, 6)
        self.assertTrue(self.pending().exists())
        self.assertEqual(router.receipt("w-1")["waiting_code"], WR.REGISTRY_UNAVAILABLE)

    def test_an_unreachable_mac_ages_like_any_other_wait(self) -> None:
        # The design's pause list has no route code:  a Mac that stays off ends its wakes.
        for code in ("ssh-unreachable", "ssh-preflight-timeout", "ssh-dropped"):
            self.assertNotIn(code, WR.OUTAGE_CODES)
        router = self.router(
            deliver=self.busy_on_a("ssh-unreachable", outcome="unreachable"),
            max_age_seconds=1000,
        )
        router.accept(self.wake(letter="AA"))
        self.step(router, 300, 6)
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["delivered"]), ("dead", False))

    def test_the_busy_wait_grows_and_is_capped(self) -> None:
        router = self.router(deliver=self.busy_on_a("session-locked"), busy_retry_seconds=30)
        router.accept(self.wake(letter="AA"))
        waits = []
        for _ in range(7):
            self.drain(router)
            entry = router._entries["w-1"]
            waits.append(entry["next_at"] - self.clock.now)
            self.clock.now = entry["next_at"]
        self.assertEqual(waits, [30, 60, 120, 180, 180, 180, 180])

    def test_the_busy_wait_starts_over_when_the_answer_changes(self) -> None:
        answers = ["session-locked"] * 4 + ["session-busy"]

        def deliver(target, wake, host=""):
            self.delivered.append((target.session_id, wake.wake_id))
            return WR.Delivery("busy", "fake", code=answers.pop(0) if answers else "session-busy")

        router = self.router(deliver=deliver, busy_retry_seconds=30)
        router.accept(self.wake(letter="AA"))
        waits = []
        for _ in range(6):
            self.drain(router)
            entry = router._entries["w-1"]
            waits.append(entry["next_at"] - self.clock.now)
            self.clock.now = entry["next_at"]
        self.assertEqual(waits, [30, 60, 120, 180, 30, 60])

    def test_a_follower_never_ends_for_its_heads_ceiling(self) -> None:
        # AFC-1121:  18 wakes for one stuck chat ended together, 17 of them never tried.
        router = self.router(deliver=self.busy_on_a("session-busy"), busy_ceiling_seconds=1200)
        router.accept(self.wake("w-1", letter="AA"))
        self.clock.now += 1
        router.accept(self.wake("w-2", letter="AA"))
        self.step(router, 300, 6)
        receipt = self.done("w-1")
        self.assertEqual((receipt["status"], receipt["code"]), ("dead", WR.BUSY_CEILING))
        self.assertTrue(self.pending("w-2").exists())
        self.assertIn((SID_A, "w-2"), self.delivered)  # it had a try of its own
        self.step(router, 300, 6)  # and ends only after waiting the ceiling itself
        follower = self.done("w-2")
        self.assertEqual((follower["status"], follower["code"]), ("dead", WR.BUSY_CEILING))
        self.assertEqual({sid for sid, _ in self.delivered}, {SID_A})  # addressed:  never moved

    def test_a_follower_is_delivered_when_the_chat_frees_after_its_head_ended(self) -> None:
        busy = [True]

        def deliver(target, wake, host=""):
            self.delivered.append((target.session_id, wake.wake_id))
            if busy[0]:
                return WR.Delivery("busy", "fake", code="session-busy")
            return WR.Delivery("completed", "fake", ack="confirmed")

        router = self.router(deliver=deliver, busy_ceiling_seconds=1200)
        router.accept(self.wake("w-1", letter="AA"))
        self.clock.now += 1
        router.accept(self.wake("w-2", letter="AA"))
        self.step(router, 300, 6)
        self.assertEqual(self.done("w-1")["code"], WR.BUSY_CEILING)
        busy[0] = False
        self.step(router, 300, 2)
        follower = self.done("w-2")
        self.assertEqual((follower["status"], follower["session_id"]), ("delivered", SID_A))

    def test_a_queue_behind_a_chat_that_never_frees_drains_to_receipts(self) -> None:
        router = self.router(
            deliver=self.busy_on_a("session-busy"),
            max_age_seconds=3600,
            busy_ceiling_seconds=1200,
        )
        ids = ["w-%d" % n for n in range(1, 7)]
        for wake_id in ids:
            router.accept(self.wake(wake_id, letter="AA"))
            self.clock.now += 1
        self.step(router, 300, 20)  # well past the ceiling plus the age limit
        ends = [(self.done(wake_id)["status"], self.done(wake_id)["code"]) for wake_id in ids]
        self.assertEqual({status for status, _ in ends}, {"dead"})
        self.assertEqual({code for _, code in ends}, {WR.BUSY_CEILING, WR.EXPIRED})
        self.assertEqual(router.pending_health()["pending"], 0)

    def test_an_unaddressed_follower_with_no_other_chat_waits_for_its_own_try(self) -> None:
        self.registry.rows = [row(SID_A, "AA", "Only chat", assigned_at=NEWER)]
        router = self.router(deliver=self.busy_on_a("session-busy"), busy_ceiling_seconds=1200)
        router.accept(self.wake("w-1", letter="AA"))
        self.clock.now += 1
        router.accept(self.wake("w-2", topic="only chat"))
        self.step(router, 300, 6)
        self.assertEqual(self.done("w-1")["code"], WR.BUSY_CEILING)
        self.assertIsNone(self.done_or_none("w-2"))
        self.assertIn((SID_A, "w-2"), self.delivered)
        self.step(router, 300, 6)
        follower = self.done("w-2")
        self.assertEqual((follower["status"], follower["code"]), ("dead", WR.BUSY_CEILING))

    def test_an_unaddressed_follower_moves_when_its_head_ends_at_the_ceiling(self) -> None:
        router = self.router(deliver=self.busy_on_a("session-busy"), busy_ceiling_seconds=1200)
        router.accept(self.wake("w-1", letter="AA"))
        self.clock.now += 1
        router.accept(self.wake("w-2", topic="chat"))  # picks the newest chat, AA
        self.step(router, 300, 8)
        self.assertEqual(self.done("w-1")["code"], WR.BUSY_CEILING)
        follower = self.done("w-2")
        self.assertEqual((follower["status"], follower["session_id"]), ("delivered", SID_B))
        self.assertEqual(follower["rejected_targets"][0]["code"], WR.BUSY_CEILING_HEAD)

    def test_moving_followers_never_releases_one_another_worker_took(self) -> None:
        router = self.router(deliver=self.busy_on_a("session-busy"), busy_ceiling_seconds=1200)
        router.accept(self.wake("w-1", letter="AA"))
        for wake_id in ("w-2", "w-3"):
            self.clock.now += 1
            router.accept(self.wake(wake_id, topic="chat"))  # both pick AA, behind w-1
        self.step(router, 300, 4)  # w-1 waits on AA;  w-2 and w-3 queue behind it
        self.assertEqual(self.delivered, [(SID_A, "w-1")] * 4)
        taken = []
        real = router._move_follower

        def move_follower(entry):
            real(entry)
            if entry["wake"]["wake_id"] == "w-2":
                # Another worker takes w-2 the moment it is released, before w-3 moves.
                with router._cond:
                    taken.append(router._claim())

        router._move_follower = move_follower
        self.clock.now += 300
        self.assertTrue(router.run_once())  # w-1 reaches the ceiling:  its followers move first
        self.assertEqual([e["wake"]["wake_id"] for e in taken if e], ["w-2"])
        self.assertIs(taken[0]["running"], True)  # still the other worker's:  nobody released it

    def test_the_only_chat_staying_busy_ends_the_wake_at_the_ceiling(self) -> None:
        self.registry.rows = [row(SID_A, "AA", "Only chat", assigned_at=NEWER)]
        router = self.router(deliver=self.busy_on_a("session-busy"), busy_ceiling_seconds=600)
        router.accept(self.wake(topic="only chat"))
        self.step(router, 300, 4)
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["code"]), ("dead", WR.BUSY_CEILING))
        self.assertEqual(receipt["rejected_targets"][0]["session_id"], SID_A)

    def test_a_parked_wake_is_never_moved_and_its_end_says_unknown(self) -> None:
        router = self.router(deliver=self.busy_on_a("chat-live-parked"), busy_ceiling_seconds=600)
        router.accept(self.wake(topic="chat"))
        self.step(router, 300, 6)
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["code"]), ("unknown", WR.BUSY_CEILING))
        self.assertIsNone(receipt["delivered"])
        self.assertEqual({sid for sid, _ in self.delivered}, {SID_A})

    def platform_router(self, deliver, **config) -> WR.Router:
        """A router built as wake_service builds OpenCode's:  with its own occupied and parked
        `busy` code (opencode_wake OCCUPIED, PARKED)."""
        platform = WR.Platform(
            seat="CLAUDE",
            platform="claude",
            mention="Claude",
            target_re=CW.SESSION_RE,
            deliver=deliver,
        )
        return WR.Router(
            platform,
            self.router_env(),
            self.config(**config),
            self.state,
            self.key_source,
            clock=self.clock,
            occupied={"native-request-pending"},
            parked={"native-request-pending"},
        )

    def test_a_platforms_own_occupied_code_is_not_the_routers(self) -> None:
        self.assertNotIn("native-request-pending", WR.OCCUPIED_CODES)
        router = self.router(deliver=self.busy_on_a("native-request-pending"), max_age_seconds=1000)
        router.accept(self.wake(letter="AA"))
        self.step(router, WR.BUSY_BACKOFF_MAX_SECONDS, 8)
        self.assertEqual(self.done()["status"], "dead")  # a plain router ages it
        self.delivered = []
        for path in (self.state / "done").glob("*.json"):
            path.unlink()
        router = self.platform_router(
            self.busy_on_a("native-request-pending"), max_age_seconds=1000
        )
        router.accept(self.wake(letter="AA"))
        self.step(router, WR.BUSY_BACKOFF_MAX_SECONDS, 8)
        self.assertTrue(self.pending().exists())  # the platform's own list pauses it

    def test_a_pending_native_request_is_held_like_a_parked_wake(self) -> None:
        router = self.platform_router(
            self.busy_on_a("native-request-pending"), busy_ceiling_seconds=600
        )
        router.accept(self.wake(topic="chat"))
        self.step(router, 300, 6)
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["delivered"]), ("unknown", None))
        self.assertEqual({sid for sid, _ in self.delivered}, {SID_A})

    def test_a_parked_wake_whose_chat_is_re_registered_ends_unknown_in_place(self) -> None:
        self.registry.rows = [row(SID_A, "AA", "Only chat", generation=3)]
        self.registry.letters = {}  # the registry reads the rows themselves
        self.results = [
            WR.Delivery("busy", code="chat-live-parked"),
            WR.Delivery("completed", "fake", ack="confirmed"),
        ]
        router = self.router(busy_retry_seconds=30)
        router.accept(self.wake(topic="only chat"))
        self.drain(router)
        self.clock.now += 31
        self.registry.rows = [row(SID_A, "AA", "Only chat", generation=4)]
        self.drain(router)
        self.assertEqual(len(self.delivered), 1)  # never sent again:  the hook may still run it
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["delivered"]), ("unknown", None))
        self.assertEqual(receipt["code"], WR.RELEASED)

    def test_a_parked_wake_whose_chat_is_released_never_moves_to_another(self) -> None:
        self.registry.rows = [row(SID_A, "AA", "Only chat", generation=3)]
        self.registry.letters = {}  # the registry reads the rows themselves
        self.results = [
            WR.Delivery("busy", code="chat-live-parked"),
            WR.Delivery("completed", "fake", ack="confirmed"),
        ]
        router = self.router(busy_retry_seconds=30)
        router.accept(self.wake(topic="only chat"))
        self.drain(router)
        self.clock.now += 31
        self.registry.rows = [row(SID_B, "BB", "Other chat", generation=1)]
        self.drain(router)
        self.assertEqual({sid for sid, _ in self.delivered}, {SID_A})
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["delivered"]), ("unknown", None))

    def test_a_parked_wake_later_refused_as_ineligible_ends_unknown_in_place(self) -> None:
        answers = [WR.Delivery("busy", "fake", code="chat-live-parked")]

        def deliver(target, wake, host=""):
            self.delivered.append((target.session_id, wake.wake_id))
            return answers.pop(0) if answers else WR.Delivery("refused", "fake", code=DECLARED)

        router = self.declaring(deliver=deliver)
        router.accept(self.wake(topic="chat"))
        self.step(router, 300, 3)
        self.assertEqual({sid for sid, _ in self.delivered}, {SID_A})
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["delivered"]), ("unknown", None))
        self.assertFalse(receipt.get("rejected_targets"))

    def test_a_parked_wake_that_ages_out_ends_unknown(self) -> None:
        answers = [WR.Delivery("busy", "fake", code="chat-live-parked")]

        def deliver(target, wake, host=""):
            self.delivered.append((target.session_id, wake.wake_id))
            return answers.pop(0) if answers else WR.Delivery("busy", code="holder-unknown")

        router = self.router(deliver=deliver, max_age_seconds=1000)
        router.accept(self.wake(letter="AA"))
        self.step(router, WR.BUSY_BACKOFF_MAX_SECONDS, 8)
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["delivered"]), ("unknown", None))

    def test_a_replayed_wake_already_past_the_ceiling_ends_on_its_next_busy_answer(self) -> None:
        # The live case:  a pending file from before AFC-977 that has waited days on a busy chat.
        router = self.router(deliver=self.busy_on_a("session-busy"))
        router.accept(self.wake(letter="AA"))
        entry = router._entries["w-1"]
        entry.update(
            {"availability_since": self.clock.now, "waiting_code": "session-busy", "next_at": 0.0}
        )
        router._save(entry)
        self.clock.now += 3 * 86400
        fresh = self.router(deliver=self.busy_on_a("session-busy"))
        self.assertEqual(fresh.replay(), 1)
        self.drain(fresh)
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["code"]), ("dead", WR.BUSY_CEILING))
        self.assertEqual(len(self.delivered), 1)

    def test_every_occupied_code_is_a_busy_answer_some_platform_gives(self) -> None:
        import pathlib

        from simple_tools import grok_wake

        folder = pathlib.Path(WR.__file__).parent
        sources = "".join(p.read_text(encoding="utf-8") for p in folder.glob("*_wake.py"))
        for code in WR.OCCUPIED_CODES:
            self.assertIn('code="%s"' % code, sources, code)
        # Grok's are built from the TUI's turn state, so its list is built from the same set.
        self.assertEqual(grok_wake.OCCUPIED, {grok_wake._turn_code(s) for s in grok_wake.NOT_IDLE})

    def test_every_busy_code_a_platform_gives_is_classified(self) -> None:
        """Each `busy` or `unreachable` code a platform module returns is occupied (the router's
        or the module's own), an outage, or one of these, which age the wake:  a new code is
        decided here, not left to fall through."""
        import importlib
        import pathlib

        ages = {
            "deferred", "drive-list-timeout", "drive-list-unavailable", "holder-unknown",
            "hostname-unavailable", "missing-workspace", "preflight-error",
            "receipt-unavailable", "ssh-preflight-timeout", "ssh-unreachable",
            "store-session-store-busy", "store-unavailable", "tui-not-attached",
            "unavailable", "unsupported-host", "workspace-unavailable",
        }
        pattern = re.compile(
            r'Delivery\(\s*"(?:busy|unreachable)"[^)]*?code="([^"]+)"', re.S
        )
        folder = pathlib.Path(WR.__file__).parent
        for path in sorted(folder.glob("*_wake.py")):
            module = importlib.import_module("simple_tools." + path.stem)
            known = WR.OCCUPIED_CODES | getattr(module, "OCCUPIED", frozenset()) | WR.OUTAGE_CODES
            for code in pattern.findall(path.read_text(encoding="utf-8")):
                with self.subTest(module=path.stem, code=code):
                    self.assertIn(code, known | ages)
        from simple_tools import grok_wake

        self.assertIn(grok_wake.NOT_ATTACHED, ages)

    def test_a_wake_queued_behind_a_paused_head_expires_at_its_own_age(self) -> None:
        router = self.router(
            deliver=self.busy_on_a("session-busy"),
            max_age_seconds=1000,
            busy_ceiling_seconds=604800,
        )
        router.accept(self.wake("w-1", letter="AA"))
        self.clock.now += 1
        router.accept(self.wake("w-2", letter="AA"))
        self.step(router, 300, 6)
        follower = self.done("w-2")
        self.assertEqual((follower["status"], follower["code"]), ("dead", WR.EXPIRED))
        self.assertTrue(self.pending("w-1").exists())

    def test_a_legacy_pause_under_a_code_that_no_longer_pauses_is_not_credited(self) -> None:
        router = self.router(max_age_seconds=1000)
        router.accept(self.wake(letter="AA"))
        entry = router._entries["w-1"]
        entry.update(
            {"availability_since": self.clock.now, "waiting_code": "unavailable", "next_at": 0.0}
        )
        router._save(entry)
        self.clock.now += 5000
        fresh = self.router(max_age_seconds=1000)
        self.assertEqual(fresh.replay(), 1)
        self.drain(fresh)
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["code"]), ("dead", WR.EXPIRED))
        self.assertEqual(self.delivered, [])

    def test_no_replayed_wake_ages_out_before_settings_are_confirmed(self) -> None:
        first = self.router()
        first.accept(self.wake(letter="AA"))
        self.clock.now += WR.ROUTER_DEFAULTS["max_age_seconds"] * 2
        fresh = self.router()
        fresh.config = UnconfirmedConfig(fresh.config)
        self.assertEqual(fresh.replay(), 1)
        self.drain(fresh)
        self.assertTrue(self.pending().exists())
        self.assertIsNone(self.done_or_none())
        self.assertEqual(self.delivered, [])
        self.assertEqual(fresh.receipt("w-1")["waiting_code"], WR.UNCONFIRMED)

    def test_health_reports_the_oldest_pending_age_and_the_stuck_count(self) -> None:
        router = self.router(deliver=self.busy_on_a("session-busy"))
        self.assertEqual(
            router.pending_health(),
            {"pending": 0, "oldest_pending_seconds": 0, "stuck": 0, "held": 0},
        )
        router.accept(self.wake("w-1", letter="AA"))
        self.clock.now += WR.STUCK_AFTER_SECONDS + 1
        router.accept(self.wake("w-2", letter="AA"))
        health = router.pending_health()
        self.assertEqual(health["pending"], 2)
        self.assertEqual(health["stuck"], 1)
        self.assertEqual(health["oldest_pending_seconds"] % WR.HEALTH_AGE_ROUNDING, 0)
        self.assertGreaterEqual(health["oldest_pending_seconds"], WR.STUCK_AFTER_SECONDS + 1)
        # The keyless health says nothing of the queue:  it would show when the seat was woken.
        status, answer = WR.Seats([router]).seat_health("CLAUDE")
        self.assertEqual(status, 200)
        self.assertFalse({"pending", "oldest_pending_seconds", "stuck"} & set(answer))

    # ---- R1:  platform-declared ineligible targets -------------------------------------------

    def declaring(self, **config) -> WR.Router:
        config.setdefault("retry_backoff", [900])
        router = self.router(**config)
        router.never_ran = router.never_ran | {DECLARED, "archived"}
        router.target_ineligible = router.target_ineligible | {DECLARED}
        return router

    def test_a_declared_refusal_re_picks_at_once(self) -> None:
        router = self.declaring(deliver=self.busy_on_a(DECLARED, outcome="refused"))
        router.accept(self.wake(topic="chat"))
        self.drain(router)  # no clock step:  the re-pick has no backoff
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["session_id"]), ("delivered", SID_B))
        self.assertEqual(receipt["rejected_targets"][0]["code"], DECLARED)

    def test_an_undeclared_never_run_refusal_stays_final(self) -> None:
        router = self.declaring(deliver=self.busy_on_a("archived", outcome="refused"))
        router.accept(self.wake(topic="chat"))
        self.drain(router)
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["code"]), ("dead", "archived"))
        self.assertIs(receipt["delivered"], False)

    def test_an_addressed_wake_to_an_ineligible_chat_ends_with_its_code(self) -> None:
        router = self.declaring(deliver=self.busy_on_a(DECLARED, outcome="refused"))
        router.accept(self.wake(letter="AA"))
        self.drain(router)
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["code"]), ("dead", DECLARED))
        self.assertEqual(self.delivered, [(SID_A, "w-1")])

    def test_later_unaddressed_wakes_skip_a_remembered_target_until_it_expires(self) -> None:
        router = self.declaring(deliver=self.busy_on_a(DECLARED, outcome="refused"))
        router.accept(self.wake("w-1", topic="chat"))
        self.drain(router)
        router.accept(self.wake("w-2", topic="chat"))
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_B, "w-1"), (SID_B, "w-2")])
        # An addressed wake still goes to the chat it names, and says why it could not.
        router.accept(self.wake("w-3", letter="AA"))
        self.drain(router)
        self.assertEqual(self.done("w-3")["code"], DECLARED)
        self.clock.now += WR.INELIGIBLE_MEMORY_SECONDS + 1
        # The topic "chat" now follows the chat that took its wakes (AFC-1115:  a refusal unbinds
        # the refusing chat), so a new topic shows the memory has expired.
        router.accept(self.wake("w-4", topic="another chat"))
        self.drain(router)
        self.assertEqual(self.delivered[-2:], [(SID_A, "w-4"), (SID_B, "w-4")])
        router.accept(self.wake("w-5", topic="chat"))
        self.drain(router)
        self.assertEqual(self.delivered[-1], (SID_B, "w-5"))

    def test_a_new_chat_does_not_inherit_the_busy_time_of_an_ineligible_one(self) -> None:
        answers = ["busy"]

        def deliver(target, wake, host=""):
            self.delivered.append((target.session_id, wake.wake_id))
            if target.session_id == SID_A:
                if answers:
                    answers.pop()
                    return WR.Delivery("busy", "fake", code="session-busy")
                return WR.Delivery("refused", "fake", code=DECLARED)
            return WR.Delivery("busy", "fake", code="session-busy")

        router = self.declaring(deliver=deliver, busy_ceiling_seconds=3600)
        router.accept(self.wake(topic="chat"))
        self.drain(router)  # A answers busy
        self.clock.now += 3000
        self.drain(router)  # A refuses as ineligible, and B answers busy
        entry = router._entries["w-1"]
        self.assertEqual(entry["pick"]["target"]["session_id"], SID_B)
        self.assertEqual(router._occupied_total(entry, self.clock.now), 0.0)

    def test_the_memory_never_leaves_an_unaddressed_wake_no_chat(self) -> None:
        answers = [WR.Delivery("refused", "fake", code=DECLARED)]

        def deliver(target, wake, host=""):
            self.delivered.append((target.session_id, wake.wake_id))
            return answers.pop(0) if answers else WR.Delivery("completed", "fake", ack="confirmed")

        self.registry.rows = [row(SID_A, "AA", "Only chat", assigned_at=NEWER)]
        router = self.declaring(deliver=deliver)
        router.accept(self.wake("w-1", topic="only chat"))
        self.drain(router)
        self.assertEqual(len(router._ineligible), 1)
        router.accept(self.wake("w-2", topic="only chat"))
        self.drain(router)  # the remembered chat is the only one, so it is tried anyway
        self.assertEqual(self.done("w-2")["status"], "delivered")
        self.assertEqual(router._ineligible, {})  # and its answer forgets it

    def test_a_pending_wake_with_a_platform_code_replays_on_a_plain_router(self) -> None:
        router = self.declaring(deliver=self.busy_on_a(DECLARED, outcome="refused"))
        router.accept(self.wake(topic="chat"))
        self.assertTrue(router.run_once())
        saved = json.loads(self.pending().read_text(encoding="utf-8"))
        self.assertEqual(saved["rejected_targets"][0]["code"], DECLARED)
        self.assertTrue(WR._loadable(saved, "w-1"))  # a code is checked by its shape only
        fresh = self.router()  # no platform list at all:  the file still loads
        self.assertEqual(fresh.replay(), 1)
        self.drain(fresh)
        self.assertEqual(self.done()["session_id"], SID_B)


class TurnHeadRepick(TurnBase):
    def test_a_turn_head_refused_as_ineligible_ends_and_moves_nobody(self) -> None:
        """Only an exact-address head starts a turn (`certain`), so a turn head never re-picks:
        it ends with the platform's code, and its riders go back and end the same way alone."""
        router = self.turns()
        router.never_ran = router.never_ran | {DECLARED}
        router.target_ineligible = router.target_ineligible | {DECLARED}
        self.letters(router, "w-1", "w-2", "w-3")
        self.prime(router)
        # w-1 heads a turn, then w-2 heads one with w-3, then w-3 goes alone:  each refused.
        self.answers = [WR.Turn(WR.Delivery("refused", "fake", code=DECLARED), carried=())] * 2
        self.results = [WR.Delivery("refused", "fake", code=DECLARED)]
        self.drain(router)
        self.assertEqual(self.calls[0], ("T", "w-1", ("w-2", "w-3")))
        for wake_id in ("w-1", "w-2", "w-3"):
            receipt = self.done(wake_id)
            self.assertEqual((receipt["status"], receipt["code"]), ("dead", DECLARED), wake_id)
            self.assertEqual(receipt["session_id"], SID_A)
            self.assertFalse(receipt.get("rejected_targets"))


class TargetIneligibleValidator(unittest.TestCase):
    def test_prepare_carries_a_real_modules_declaration(self) -> None:
        from simple_tools import codex_wake

        ready = WSVC.prepare("CODEX", WSVC.BUILDERS["CODEX"], {"HOME": "/nonexistent"})
        self.assertEqual(ready.target_ineligible, codex_wake.TARGET_INELIGIBLE)

    def module(self, **attrs) -> types.SimpleNamespace:
        return types.SimpleNamespace(**attrs)

    def test_a_subset_of_never_ran_is_taken(self) -> None:
        never = frozenset({"archived", "not-interactive-chat", "unknown-host"})
        module = self.module(TARGET_INELIGIBLE=frozenset({"archived"}))
        self.assertEqual(WSVC._target_ineligible(module, never), {"archived"})

    def test_none_declared_is_empty(self) -> None:
        self.assertEqual(WSVC._target_ineligible(self.module(), frozenset()), frozenset())

    def test_a_code_outside_never_ran_puts_the_seat_down(self) -> None:
        module = self.module(TARGET_INELIGIBLE=frozenset({"archived"}))
        with self.assertRaises(WSVC.SeatDown) as caught:
            WSVC._target_ineligible(module, frozenset({"unknown-host"}))
        self.assertEqual(caught.exception.reason, "bad-target-ineligible")

    def test_a_host_or_route_code_puts_the_seat_down(self) -> None:
        for code in ("unknown-host", "no-ssh-destination", "ssh-unreachable"):
            module = self.module(TARGET_INELIGIBLE=frozenset({code}))
            with self.assertRaises(WSVC.SeatDown, msg=code):
                WSVC._target_ineligible(module, frozenset({code}))
        # A platform's own host code is its module's data, never the router's.
        self.assertNotIn("agy-not-found", WR.HOST_ROUTE_CODES)
        module = self.module(
            TARGET_INELIGIBLE=frozenset({"agy-not-found"}), HOST_CODES=frozenset({"agy-not-found"})
        )
        with self.assertRaises(WSVC.SeatDown):
            WSVC._target_ineligible(module, frozenset({"agy-not-found"}))

    def test_occupied_and_parked_are_checked(self) -> None:
        self.assertEqual(WSVC._occupied(self.module()), (frozenset(), frozenset()))
        taken = self.module(OCCUPIED=frozenset({"x-busy"}), PARKED=frozenset({"x-busy"}))
        self.assertEqual(WSVC._occupied(taken), ({"x-busy"}, {"x-busy"}))
        for bad in (
            self.module(OCCUPIED=["x-busy"]),
            self.module(OCCUPIED=frozenset({WR.REGISTRY_UNAVAILABLE})),
            self.module(PARKED=frozenset({"x-busy"})),  # parked but not occupied
        ):
            with self.assertRaises(WSVC.SeatDown) as caught:
                WSVC._occupied(bad)
            self.assertEqual(caught.exception.reason, "bad-occupied")

    def test_every_platform_module_passes_the_occupied_check(self) -> None:
        for seat, builder in sorted(WSVC.BUILDERS.items()):
            with self.subTest(seat=seat):
                try:
                    ready = WSVC.prepare(seat, builder, {"HOME": "/nonexistent"})
                except WSVC.SeatDown as exc:
                    self.assertEqual(exc.reason, WR.NOT_INSTALLED)
                    continue
                self.assertFalse(ready.occupied & WR.OUTAGE_CODES)
        from simple_tools import opencode_wake

        ready = WSVC.prepare("OPENCODE", WSVC.BUILDERS["OPENCODE"], {"HOME": "/nonexistent"})
        self.assertEqual(ready.occupied, opencode_wake.OCCUPIED)
        self.assertEqual(ready.parked, opencode_wake.PARKED)

    def test_build_seat_hands_the_platform_codes_to_the_router(self) -> None:
        builder = WSVC.BUILDERS["OPENCODE"]
        platform = WR.Platform(
            seat="OPENCODE",
            platform=builder.platform,
            mention="OpenCode",
            target_re=re.compile(builder.session_re),
            deliver=lambda *args, **kwargs: None,
        )
        ready = WSVC.prepare("OPENCODE", builder, {"HOME": "/nonexistent"})
        ready = dataclasses.replace(ready, make=lambda env, settings: platform)

        class Settings:
            routine_key = None

            def __init__(self, *args, **kwargs) -> None:
                pass

            def load(self) -> None:
                pass

            def registry_env(self, env):
                return dict(env)

        with mock.patch.object(WSVC.WS, "WakeSettings", Settings), mock.patch.object(
            WSVC.WR, "Router"
        ) as made:
            WSVC.build_seat(ready, {}, None, {})
        kwargs = made.call_args.kwargs
        self.assertEqual(kwargs["occupied"], ready.occupied)
        self.assertEqual(kwargs["parked"], ready.parked)
        self.assertEqual(kwargs["target_ineligible"], ready.target_ineligible)

    def test_a_list_that_is_not_a_set_puts_the_seat_down(self) -> None:
        module = self.module(TARGET_INELIGIBLE=["archived"])
        with self.assertRaises(WSVC.SeatDown):
            WSVC._target_ineligible(module, frozenset({"archived"}))

    def test_every_platform_declaration_passes_its_own_check(self) -> None:
        from simple_tools import antigravity_wake, claude_wake, codex_wake, minimax_wake, muse_wake

        for module in (claude_wake, codex_wake, muse_wake, antigravity_wake, minimax_wake):
            declared = WSVC._target_ineligible(module, WSVC._never_ran(module))
            self.assertTrue(declared, module.__name__)
            self.assertLessEqual(declared, module.NEVER_RAN)
            self.assertFalse(declared & WR.HOST_ROUTE_CODES)


if __name__ == "__main__":
    unittest.main()
