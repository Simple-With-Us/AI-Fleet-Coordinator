"""AFC-1115:  wakes that used to end dead when they should wait or be held.

A rate-limited first reply waits for its limit to reset and spends no attempt;  a wake whose
every chat exists only in its app, or whose every chat proved it can never take a wake, is held
for a person with a reason, never ended as no live chat;  a chat that refused a wake as one it can
never take loses the topics bound to it."""

from __future__ import annotations

import json
from pathlib import Path

from simple_tools import antigravity_wake as AW
from simple_tools import claude_wake as CW
from simple_tools import codex_wake as XW
from simple_tools import minimax_wake as MW
from simple_tools.tests.test_wake_router import (
    Base,
    NEWER,
    OLDER,
    SID_A,
    SID_B,
    WR,
    row,
)

LIMITED = WR.REPLY_RATE_LIMITED


class RateLimitedReplies(Base):
    """A first reply that hit the model's limit waits for the reset (AFC-1115)."""

    def setUp(self) -> None:
        super().setUp()
        self.registry.rows = [row(SID_A, "AA", "First chat", assigned_at=NEWER)]
        self.clock.now = 1_800_000_000.0  # a real epoch second, as a reset time is one

    def limited(self, note: str = "") -> WR.Delivery:
        return WR.Delivery("failed", "socket", code=LIMITED, note=note)

    def run_until_settled(self, router: WR.Router, rounds: int = 40) -> None:
        """Run the wake, moving the clock to each next try, until it has a receipt."""
        for _ in range(rounds):
            if (self.state / "done" / "w-1.json").exists():
                return
            saved = json.loads(self.pending().read_text(encoding="utf-8"))
            self.clock.now = max(self.clock.now, float(saved.get("next_at") or 0.0))
            router.run_once()
        self.fail("the wake never settled")

    def test_a_rate_limited_reply_spends_no_attempt_and_waits_for_the_reset(self) -> None:
        reset = int(self.clock.now) + 5 * 3600
        self.results = [self.limited("resets-%d" % reset)] * 6 + [
            WR.Delivery("completed", "socket", ack="confirmed")
        ]
        router = self.router(max_attempts=5, retry_backoff=[30])
        router.accept(self.wake(letter="AA"))
        self.assertTrue(router.run_once())
        saved = json.loads(self.pending().read_text(encoding="utf-8"))
        self.assertEqual(saved["failures"], 0, "a limit is not a failed try")
        self.assertEqual(saved["waiting_code"], LIMITED)
        self.assertAlmostEqual(
            saved["next_at"], reset + WR.RATE_LIMIT_SLACK_SECONDS, delta=1.0
        )
        self.run_until_settled(router)
        receipt = self.done()
        # Six limits and then a delivery:  more tries than max_attempts, and still delivered.
        self.assertEqual(receipt["status"], "delivered")
        self.assertEqual(len(self.delivered), 7)

    def test_the_age_does_not_end_a_wake_waiting_on_a_limit(self) -> None:
        reset = int(self.clock.now) + 30 * 3600  # past max_age_seconds of a day
        self.results = [self.limited("resets-%d" % reset)]
        router = self.router(max_age_seconds=86400)
        router.accept(self.wake(letter="AA"))
        self.run_until_settled(router)
        self.assertEqual(self.done()["status"], "delivered")
        self.assertGreaterEqual(self.clock.now, reset)

    def test_without_a_reset_time_it_backs_off_long(self) -> None:
        self.results = [self.limited("")]
        router = self.router()
        router.accept(self.wake(letter="AA"))
        start = self.clock.now
        self.assertTrue(router.run_once())
        saved = json.loads(self.pending().read_text(encoding="utf-8"))
        self.assertEqual(saved["next_at"] - start, WR.RATE_LIMIT_BACKOFF_SECONDS[0])

    def test_a_reset_already_past_backs_off_instead(self) -> None:
        self.results = [self.limited("resets-%d" % (int(self.clock.now) - 60))]
        router = self.router()
        router.accept(self.wake(letter="AA"))
        start = self.clock.now
        self.assertTrue(router.run_once())
        saved = json.loads(self.pending().read_text(encoding="utf-8"))
        self.assertEqual(saved["next_at"] - start, WR.RATE_LIMIT_BACKOFF_SECONDS[0])

    def test_the_waits_are_bounded_so_a_wake_still_ends(self) -> None:
        # A limit that never resets:  every try is limited, with a reset a week ahead each time.
        def deliver(target, wake, host=""):
            self.delivered.append((target.session_id, wake.wake_id))
            return self.limited("resets-%d" % (int(self.clock.now) + 7 * 86400))

        router = self.router(deliver=deliver, max_attempts=3, retry_backoff=[30])
        router.accept(self.wake(letter="AA"))
        start = self.clock.now
        self.run_until_settled(router, rounds=200)
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["code"]), ("dead", LIMITED))
        waited = self.clock.now - start
        self.assertLessEqual(waited, WR.RATE_LIMIT_MAX_WAIT_SECONDS + 3 * 60)
        self.assertGreaterEqual(waited, WR.RATE_LIMIT_MAX_WAIT_SECONDS)

    def test_any_other_failure_still_spends_an_attempt(self) -> None:
        self.results = [WR.Delivery("failed", "socket", code=WR.REPLY_API_ERROR)]
        router = self.router(retry_backoff=[30])
        router.accept(self.wake(letter="AA"))
        self.assertTrue(router.run_once())
        saved = json.loads(self.pending().read_text(encoding="utf-8"))
        self.assertEqual(saved["failures"], 1)


class ResetTimeOnTheNote(Base):
    """The reset time travels on the note, as every note does (AFC-1115)."""

    def test_the_note_carries_the_reset_after_the_platform_code(self) -> None:
        evidence = WR.ReplyEvidence(1, True, LIMITED, 1_795_557_600.0)
        sent = WR.Delivery("refused", "resume", code="resume-exit-1")
        after = WR.delivery_after_reply(sent, evidence)
        self.assertEqual((after.outcome, after.code), ("failed", LIMITED))
        self.assertEqual(after.note, "resume-exit-1:resets-1795557600")
        self.assertEqual(WR.limit_reset(after.note), 1_795_557_600.0)
        self.assertIsNone(WR.limit_reset("resume-exit-1"))
        self.assertIsNone(WR.limit_reset("resets-12"))

    def test_claude_reads_the_reset_from_its_own_record(self) -> None:
        record = {
            "type": "assistant",
            "isApiErrorMessage": True,
            "error": "rate_limit",
            "apiErrorParams": {"rate_limit_info": {"resetsAt": 1_795_557_600}},
            "quotaLimits": {"resetsAt": 1_795_000_000},
        }
        self.assertEqual(CW.limit_resets_at(record), 1_795_557_600.0)
        self.assertEqual(
            CW.limit_resets_at({**record, "apiErrorParams": None}), 1_795_000_000.0
        )
        self.assertIsNone(CW.limit_resets_at({**record, "error": "authentication_failed"}))
        self.assertIsNone(
            CW.limit_resets_at({"error": "rate_limit", "quotaLimits": {"resetsAt": "soon"}})
        )

    def test_the_walk_keeps_the_reset_with_the_failure(self) -> None:
        path = Path(self.tmp) / "chat.jsonl"
        prompt = {
            "type": "user",
            "message": {"content": CW.PROMPT_PREFIX + " You were tagged (wake id w-1)."},
        }
        failure = {
            "type": "assistant",
            "isApiErrorMessage": True,
            "error": "rate_limit",
            "quotaLimits": {"resetsAt": 1_795_557_600},
        }
        path.write_text(json.dumps(prompt) + "\n" + json.dumps(failure) + "\n", encoding="utf-8")
        got = WR.reply_evidence(path, "w-1", CW.classify_record, reset_of=CW.limit_resets_at)
        self.assertEqual((got.code, got.resets_at), (LIMITED, 1_795_557_600.0))
        # A later reply that ran clears the failure, and its reset with it.
        ran = {"type": "assistant", "message": {"content": "ok"}}
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(ran) + "\n")
        got = WR.reply_evidence(path, "w-1", CW.classify_record, reset_of=CW.limit_resets_at)
        self.assertEqual((got.code, got.resets_at), ("", None))


class AppOnlyChats(Base):
    """A wake whose only chats exist in the app is held with that reason (AFC-1115)."""

    def setUp(self) -> None:
        super().setUp()
        self.registry.rows = [row(SID_A, "OO", "App chat", assigned_at=NEWER)]

    def router(self, *args, **config) -> WR.Router:
        router = super().router(*args, **config)

        def exclude(targets, host=""):
            ids = {t.session_id for t in targets if t.session_id == SID_A}
            return WR.Excluded(ids, why={sid: WR.HELD_APP_ONLY for sid in ids})

        router.platform = WR.Platform(
            seat=router.platform.seat,
            platform=router.platform.platform,
            mention=router.platform.mention,
            target_re=router.platform.target_re,
            deliver=router.platform.deliver,
            exclude=exclude,
        )
        return router

    def held(self) -> dict:
        return json.loads(self.pending().read_text(encoding="utf-8"))

    def test_a_letter_to_an_app_only_chat_is_held_not_dead(self) -> None:
        router = self.router(retry_backoff=[30])
        router.accept(self.wake(letter="OO", generation=1))
        for _ in range(8):
            router.run_once()
            self.clock.now += 1000
        self.assertFalse((self.state / "done" / "w-1.json").exists())
        saved = self.held()
        self.assertEqual(saved["waiting_code"], WR.HELD_FOR_REVIEW)
        self.assertEqual(saved["held_reason"], WR.HELD_APP_ONLY)
        self.assertEqual(saved["failures"], 0)
        self.assertEqual(self.delivered, [])
        listed = WR.read_held(self.state, self.clock.now)
        self.assertEqual(listed[0]["reason"], WR.HELD_APP_ONLY)

    def test_an_unaddressed_wake_with_only_app_chats_is_held(self) -> None:
        router = self.router()
        router.accept(self.wake(topic="App chat work"))
        router.run_once()
        self.assertEqual(self.held()["held_reason"], WR.HELD_APP_ONLY)

    def test_a_required_session_wake_to_an_app_only_chat_is_held(self) -> None:
        router = self.router()
        router.accept(self.wake(required_session=SID_A))
        router.run_once()
        saved = self.held()
        self.assertEqual((saved["waiting_code"], saved["held_reason"]),
                         (WR.HELD_FOR_REVIEW, WR.HELD_APP_ONLY))

    def test_with_no_chat_at_all_it_is_still_no_live_session(self) -> None:
        self.registry.rows = []
        router = self.router(retry_backoff=[30])
        router.accept(self.wake(topic="App chat work"))
        router.run_once()
        saved = self.held()
        self.assertEqual(saved["failures"], 1)
        self.assertNotIn("held_reason", saved)

    def test_a_plain_hold_lists_no_reason(self) -> None:
        self.registry.rows = [row(SID_B, "BB", "Unrelated title", assigned_at=NEWER)]
        router = self.router()
        router.accept(self.wake(topic="nothing shared"))
        router.run_once()
        self.assertEqual(self.held()["waiting_code"], WR.HELD_FOR_REVIEW)
        self.assertNotIn("reason", WR.read_held(self.state, self.clock.now)[0])

    def test_antigravity_names_its_app_only_refusal_as_the_shared_code(self) -> None:
        self.assertEqual(AW.APP_ONLY, WR.APP_ONLY_REFUSAL)
        self.assertIn(AW.APP_ONLY, AW.TARGET_INELIGIBLE)


class IneligibleChatsLeaveThePick(Base):
    """A chat that refused a wake as one it can never take is left out (AFC-1115)."""

    def setUp(self) -> None:
        super().setUp()
        self.registry.rows = [
            row(SID_A, "MR", "Desktop thread", assigned_at=NEWER),
            row(SID_B, "BB", "Other chat", assigned_at=OLDER),
        ]

    def router(self, deliver=None, **config) -> WR.Router:
        """A router with Codex's own refusal sets, as wake_service builds one (no patching)."""
        config.setdefault("retry_backoff", [0])
        platform = WR.Platform(
            seat="CLAUDE",
            platform="claude",
            mention="Claude",
            target_re=CW.SESSION_RE,
            deliver=deliver or self.fake_deliver,
        )
        return WR.Router(
            platform,
            self.router_env(),
            self.config(**config),
            self.state,
            self.key_source,
            clock=self.clock,
            never_ran=XW.NEVER_RAN,
            target_ineligible=XW.TARGET_INELIGIBLE,
        )

    def refusal(self) -> WR.Delivery:
        return WR.Delivery("refused", "ssh:codex-desktop", code="not-interactive-chat")

    def drain(self, router: WR.Router) -> None:
        """A bounded drain:  a held wake with a zero backoff is claimable again at once, so the
        base class's drain would never end."""
        for _ in range(20):
            if not router.run_once():
                return

    def bind(self, router: WR.Router, topic: str, sid: str, letter: str) -> None:
        target = WR.Target(session_id=sid, letter=letter, host="server", generation=1)
        router._bind_topic(topic, target)

    def test_the_last_chat_refusing_holds_the_wake_instead_of_ending_it(self) -> None:
        self.registry.rows = self.registry.rows[:1]
        router = self.router()
        self.bind(router, "P-BF-6 work", SID_A, "MR")
        self.results = [self.refusal()]
        router.accept(self.wake(topic="P-BF-6 work"))
        self.drain(router)
        self.assertFalse((self.state / "done" / "w-1.json").exists())
        saved = json.loads(self.pending().read_text(encoding="utf-8"))
        self.assertEqual(
            (saved["waiting_code"], saved["held_reason"]),
            (WR.HELD_FOR_REVIEW, WR.HELD_INELIGIBLE),
        )
        self.assertEqual(self.delivered, [(SID_A, "w-1")])

    def test_the_refusing_chat_loses_its_topic_and_the_next_wake_goes_elsewhere(self) -> None:
        router = self.router()
        self.bind(router, "P-BF-6 work", SID_A, "MR")
        self.results = [self.refusal()]
        router.accept(self.wake(topic="P-BF-6 work"))
        self.drain(router)
        self.assertEqual(self.done()["status"], "delivered")
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_B, "w-1")])
        bindings = json.loads((self.state / WR.TOPIC_BINDINGS_FILE).read_text(encoding="utf-8"))
        self.assertNotIn(SID_A, {v["session_id"] for v in bindings.values()})
        # A later wake in the topic never goes back to the chat that refused:  the topic is no
        # longer bound to it, and the ineligible memory keeps it out of the inferred picks.
        router.accept(self.wake("w-2", topic="P-BF-6 work"))
        self.drain(router)
        self.assertNotIn((SID_A, "w-2"), self.delivered)

    def test_only_the_refusing_binding_loses_its_topics(self) -> None:
        # The same session id under another binding (a later generation) keeps its topic.
        router = self.router()
        self.bind(router, "P-BF-6 work", SID_A, "MR")
        later = WR.Target(session_id=SID_A, letter="MR", host="server", generation=2)
        router._bind_topic("Other work", later)
        router._unbind_chat(WR.Target(session_id=SID_A, letter="MR", host="server", generation=1))
        bindings = json.loads((self.state / WR.TOPIC_BINDINGS_FILE).read_text(encoding="utf-8"))
        self.assertEqual([b["generation"] for b in bindings.values()], [2])

    def test_a_binding_stored_before_the_chat_advanced_still_loses_its_topic(self) -> None:
        # The topic was bound when the chat's registry row was at generation 1, and the stored
        # binding keeps that snapshot (`_bind_topic` keeps the first binding).  The row has
        # since advanced to generation 2, and the refusal arrives on the generation 2 target:
        # the stale snapshot is still this chat's, so the topic is released.
        router = self.router()
        self.bind(router, "P-BF-6 work", SID_A, "MR")
        router._unbind_chat(WR.Target(session_id=SID_A, letter="MR", host="server", generation=2))
        bindings = json.loads((self.state / WR.TOPIC_BINDINGS_FILE).read_text(encoding="utf-8"))
        self.assertEqual(bindings, {})

    def test_a_stray_hash_in_the_post_does_not_pin_the_wake_to_a_chat_that_refused(self) -> None:
        # Two commit hashes in a post read as session fragments that name no chat, so the pick
        # falls through to the topic's bound chat;  when that chat refuses, the wake moves on.
        router = self.router()
        self.bind(router, "P-BF-6 work", SID_A, "MR")
        self.results = [self.refusal()]
        router.accept(self.wake(topic="P-BF-6 work", session_fragments=("deadbeef", "cafebabe")))
        self.drain(router)
        receipt = self.done()
        self.assertEqual(receipt["status"], "delivered")
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_B, "w-1")])
        self.assertEqual(receipt["rejected_targets"][0]["code"], "not-interactive-chat")

    def test_minimax_subagent_refusal_is_a_target_ineligible_code(self) -> None:
        # MiniMax's sub-agent refusal takes the same path through the shared sets.
        self.assertIn("session-subagent", MW.NEVER_RAN)
        self.assertIn("session-subagent", WR.REJECTED_TARGET_CODES)

    def test_a_remembered_ineligible_chat_alone_is_tried_once_then_holds_a_later_wake(self) -> None:
        self.registry.rows = self.registry.rows[:1]
        router = self.router(retry_backoff=[30])  # w-1, once held, waits and leaves w-2 the worker
        self.results = [self.refusal(), self.refusal()]
        router.accept(self.wake(topic="Desktop thread"))
        self.drain(router)
        router.accept(self.wake("w-2", topic="Desktop thread"))
        self.drain(router)  # w-1, held, is claimable too:  run both
        saved = json.loads(self.pending("w-2").read_text(encoding="utf-8"))
        self.assertEqual(saved["held_reason"], WR.HELD_INELIGIBLE)
        # The memory never costs a wake a chat could take:  the only chat is tried, and refuses.
        self.assertEqual([wake for _, wake in self.delivered], ["w-1", "w-2"])
