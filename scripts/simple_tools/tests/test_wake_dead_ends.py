"""AFC-1115:  wakes that used to end dead when they should wait or be held.

A rate-limited first reply waits for its limit to reset and spends no attempt;  a wake whose
every chat exists only in its app, or whose every chat proved it can never take a wake, is held
for a person with a reason, never ended as no live chat;  a chat that refused a wake as one it can
never take loses the topics bound to it."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from simple_tools import antigravity_wake as AW
from simple_tools import claude_wake as CW
from simple_tools import codex_wake as XW
from simple_tools import minimax_wake as MW
from simple_tools.tests.test_wake_turns import TurnBase
from simple_tools.tests.test_wake_router import (
    Base,
    NEWER,
    OLDER,
    SID_A,
    SID_B,
    SID_C,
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

    def test_a_chat_whose_thread_is_gone_loses_the_wake_and_its_topic(self) -> None:
        # AFC-1115:  a Codex chat lettered on this host whose thread the store no longer holds
        # (live:  seven wakes queued 78 hours behind one answered `busy` 470 times).  Refused as
        # never able to take a wake, the topic-bound wake moves to the other chat, and the topic
        # is released, so the topic's next wake does not queue behind the chat again.
        router = self.router()
        self.bind(router, "AFC-1071 Wake Delivery Truth", SID_A, "MR")
        gone = WR.Delivery("refused", "codex-desktop", code=XW.THREAD_NOT_FOUND)
        self.results = [gone]
        router.accept(self.wake(topic="AFC-1071 Wake Delivery Truth"))
        self.drain(router)
        receipt = self.done()
        self.assertEqual(receipt["status"], "delivered")
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_B, "w-1")])
        self.assertEqual(receipt["rejected_targets"][0]["code"], XW.THREAD_NOT_FOUND)
        bindings = json.loads((self.state / WR.TOPIC_BINDINGS_FILE).read_text(encoding="utf-8"))
        self.assertNotIn(SID_A, {v["session_id"] for v in bindings.values()})

    def test_a_gone_thread_that_was_the_only_chat_holds_the_wake(self) -> None:
        # No other chat:  the wake waits for a person, named, and is never ended dead.
        self.registry.rows = self.registry.rows[:1]
        router = self.router()
        self.bind(router, "AFC-1071 Wake Delivery Truth", SID_A, "MR")
        self.results = [WR.Delivery("refused", "codex-desktop", code=XW.THREAD_NOT_FOUND)]
        router.accept(self.wake(topic="AFC-1071 Wake Delivery Truth"))
        self.drain(router)
        self.assertFalse((self.state / "done" / "w-1.json").exists())
        saved = json.loads(self.pending().read_text(encoding="utf-8"))
        self.assertEqual(
            (saved["waiting_code"], saved["held_reason"]),
            (WR.HELD_FOR_REVIEW, WR.HELD_INELIGIBLE),
        )
        self.assertEqual(saved["failures"], 1)  # the refused try, from the attempt budget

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


AUTH = WR.REPLY_AUTH_FAILED


class SignInRefused(Base):
    """A first reply refused for the model's sign-in holds the wake, named with the chat's host,
    and the chat gets nothing more until the next probe step (AFC-1115)."""

    def setUp(self) -> None:
        super().setUp()
        self.registry.rows = [
            row(SID_A, "AA", "On the Mac", host="mac", assigned_at=NEWER),
            row(SID_B, "BB", "Live, also on the Mac", host="mac", assigned_at=NEWER),
            row(SID_C, "CC", "On the server", host="server", assigned_at=NEWER),
        ]
        self.clock.now = 1_800_000_000.0

    def refused(self) -> WR.Delivery:
        return WR.Delivery("failed", "ssh:resume", code=AUTH, note="resume-exit-1")

    def saved(self, wake_id: str = "w-1") -> dict:
        return json.loads(self.pending(wake_id).read_text(encoding="utf-8"))

    def test_a_refused_sign_in_spends_no_attempt_and_is_held_naming_the_host(self) -> None:
        self.results = [self.refused()]
        router = self.router(max_attempts=2, retry_backoff=[30])
        router.accept(self.wake(letter="AA"))
        self.assertTrue(router.run_once())
        saved = self.saved()
        self.assertEqual((saved["failures"], saved["attempts"]), (0, 1))
        self.assertEqual(saved["waiting_code"], WR.HELD_FOR_REVIEW)
        self.assertEqual((saved["held_reason"], saved["sign_in_host"]), (WR.HELD_SIGN_IN, "mac"))
        self.assertEqual(saved["next_at"], self.clock.now + WR.SIGN_IN_PROBE_SECONDS)
        listed = WR.read_held(self.state, self.clock.now)
        self.assertEqual((listed[0]["reason"], listed[0]["host"]), (WR.HELD_SIGN_IN, "mac"))

    def test_new_tags_for_that_chat_add_no_prompt_until_the_probe(self) -> None:
        self.results = [self.refused()]
        router = self.router()
        router.accept(self.wake(letter="AA"))
        self.drain(router)
        for n in range(2, 6):
            router.accept(self.wake("w-%d" % n, letter="AA"))
            self.clock.now += 600
            self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-1")])
        for n in range(2, 6):
            saved = self.saved("w-%d" % n)
            self.assertEqual((saved["attempts"], saved["failures"]), (0, 0))

    def test_a_live_chat_on_the_same_host_still_takes_its_wakes(self) -> None:
        # Only the chat is held:  a socket-held chat on the Mac needs no sign-in over ssh.
        self.results = [self.refused()]
        router = self.router()
        router.accept(self.wake(letter="AA"))
        self.drain(router)
        router.accept(self.wake("w-2", letter="BB"))
        router.accept(self.wake("w-3", letter="CC"))
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_B, "w-2"), (SID_C, "w-3")])
        self.assertEqual(self.saved()["held_reason"], WR.HELD_SIGN_IN)

    def test_each_refused_probe_waits_twice_as_long_up_to_the_cap(self) -> None:
        self.results = [self.refused() for _ in range(8)]
        router = self.router(max_attempts=2, retry_backoff=[30])
        router.accept(self.wake(letter="AA"), from_person=True)
        waits = []
        for _ in range(6):
            before = self.clock.now
            self.drain(router)
            saved = self.saved()
            waits.append(saved["next_at"] - before)
            self.clock.now = saved["next_at"]
        expected = [
            min(WR.SIGN_IN_PROBE_SECONDS * 2**n, WR.SIGN_IN_PROBE_MAX_SECONDS) for n in range(6)
        ]
        self.assertEqual(waits, expected)
        self.assertEqual(len(self.delivered), 6)  # one try per step, never one per tag
        self.assertEqual(self.saved()["failures"], 0)

    def test_the_count_survives_a_restart(self) -> None:
        self.results = [self.refused(), self.refused()]
        router = self.router()
        router.accept(self.wake(letter="AA"))
        self.drain(router)
        self.clock.now = self.saved()["next_at"]
        restarted = self.router()
        restarted.replay()
        self.drain(restarted)
        saved = self.saved()
        self.assertEqual(saved["sign_in_refusals"], 2)
        self.assertEqual(saved["next_at"] - self.clock.now, 2 * WR.SIGN_IN_PROBE_SECONDS)

    def test_the_age_does_not_end_a_wake_waiting_for_the_sign_in(self) -> None:
        self.results = [self.refused() for _ in range(3)]
        router = self.router(max_age_seconds=3 * 3600)
        router.accept(self.wake(letter="AA"))
        for _ in range(6):
            self.drain(router)
            if not self.pending().exists():
                break
            self.clock.now = self.saved()["next_at"]
        self.assertEqual(self.done()["status"], "delivered")
        self.assertGreater(self.clock.now - 1_800_000_000.0, 3 * 3600)

    def test_a_wake_behind_the_held_one_is_held_too_and_does_not_expire(self) -> None:
        self.results = [self.refused() for _ in range(3)]
        router = self.router(max_age_seconds=3 * 3600)
        router.accept(self.wake(letter="AA"))
        self.drain(router)
        router.accept(self.wake("w-2", letter="AA"))
        self.drain(router)
        follower = self.saved("w-2")
        held = (follower["held_reason"], follower["sign_in_host"])
        self.assertEqual(held, (WR.HELD_SIGN_IN, "mac"))
        self.assertEqual((follower["attempts"], follower["failures"]), (0, 0))
        self.assertEqual(follower["next_at"], self.saved()["next_at"])
        for _ in range(6):
            if not self.pending().exists():
                break
            self.clock.now = self.saved()["next_at"]
            self.drain(router)
        self.assertGreater(self.clock.now - 1_800_000_000.0, 3 * 3600)
        self.assertEqual(self.done()["status"], "delivered")
        self.assertEqual(self.done("w-2")["status"], "delivered")
        self.assertEqual([w for _, w in self.delivered], ["w-1"] * 4 + ["w-2"])

    def test_a_take_by_another_chat_drops_the_hold_and_goes_there(self) -> None:
        # Unaddressed, so the assignment rule is the one that picks once a chat takes it:  its
        # topic names only BB's title, and BB's host refuses the sign-in.
        self.results = [self.refused()]
        router = self.router(held_take_enabled=True)
        router.accept(self.wake(topic="Live work"))
        self.drain(router)
        saved = self.saved()
        self.assertEqual((saved["held_reason"], WR._session_of(saved)), (WR.HELD_SIGN_IN, SID_B))
        topic = WR._topic_key("Live work")
        router._assign_held(topic, SID_A)  # a person's post in the topic:  the hold stays
        self.assertEqual(self.saved()["held_reason"], WR.HELD_SIGN_IN)
        self.assertEqual(router.take_held("w-1", SID_C), {"taken": True, "also": 0})
        saved = self.saved()
        self.assertEqual(saved["assigned_session"], SID_C)
        for mark in ("held_reason", "sign_in_host", "sign_in_refusals"):
            self.assertNotIn(mark, saved)
        self.drain(router)
        self.assertEqual(self.delivered[-1], (SID_C, "w-1"))
        self.assertEqual(self.done()["status"], "delivered")

    def test_once_signed_in_the_probe_delivers_and_the_chats_later_tags_follow(self) -> None:
        self.results = [self.refused()]
        router = self.router()
        router.accept(self.wake(letter="AA"))
        self.drain(router)
        router.accept(self.wake("w-2", letter="AA"))
        self.drain(router)
        self.clock.now = self.saved()["next_at"]
        self.drain(router)
        self.assertEqual(self.done()["status"], "delivered")
        self.assertNotIn("held_reason", self.done())
        self.assertEqual(self.done("w-2")["status"], "delivered")
        self.assertEqual([w for _, w in self.delivered], ["w-1", "w-1", "w-2"])

    def test_another_failure_on_the_probe_counts_as_one_again(self) -> None:
        self.results = [self.refused(), WR.Delivery("failed", "ssh:resume", code=WR.REPLY_API_ERROR)]
        router = self.router(retry_backoff=[30])
        router.accept(self.wake(letter="AA"))
        self.drain(router)
        self.clock.now = self.saved()["next_at"]
        self.drain(router)
        saved = self.saved()
        self.assertEqual(saved["failures"], 1)
        self.assertNotIn("held_reason", saved)
        self.assertEqual(WR.read_held(self.state, self.clock.now), [])


class ClosedChatBacklog(Base):
    """A chat that closed with wakes waiting for it does not hand old ones to another chat
    (AFC-1139):  they are held for a person.  The chat here is on the Mac and signed out, so its
    head wake is held for the sign-in and the later ones queue behind it."""

    TOPIC = "Tree farm data review"
    START = 1_800_000_000.0

    def setUp(self) -> None:
        super().setUp()
        self.signed_out = row(SID_A, "AA", "Old chat", host="mac", assigned_at=NEWER)
        self.other = row(SID_B, "BB", "Another chat", assigned_at=OLDER)
        self.registry.rows = [self.signed_out, self.other]
        self.clock.now = self.START

    def saved(self, wake_id: str) -> dict:
        return json.loads(self.pending(wake_id).read_text(encoding="utf-8"))

    def bind_topic(self, router: WR.Router, sid: str, letter: str, host: str) -> None:
        router._bind_topic(self.TOPIC, WR.Target(sid, letter, host, generation=1))

    def backlog(self, *ids: str) -> WR.Router:
        """Wakes of one topic waiting on the signed-out chat:  the head held, the rest behind."""
        self.results = [WR.Delivery("failed", "ssh:resume", code=AUTH, note="resume-exit-1")]
        router = self.router()
        self.bind_topic(router, SID_A, "AA", "mac")
        for wake_id in ids:
            router.accept(self.wake(wake_id, topic=self.TOPIC))
            self.clock.now += 1
        self.drain(router)
        for wake_id in ids:
            saved = self.saved(wake_id)
            self.assertEqual(
                (saved["held_reason"], WR._session_of(saved)), (WR.HELD_SIGN_IN, SID_A)
            )
        self.assertEqual(self.delivered, [(SID_A, ids[0])])
        return router

    def close_and_rebind(self, router: WR.Router) -> None:
        """The old chat closes, and the topic is bound to the other one."""
        self.registry.rows = [self.other]
        self.bind_topic(router, SID_B, "BB", "server")

    def restarted(self) -> WR.Router:
        router = self.router()
        router.replay()
        self.drain(router)
        return router

    def assert_held(self, *ids: str) -> None:
        for wake_id in ids:
            self.assertFalse((self.state / "done" / (wake_id + ".json")).exists(), wake_id)
            saved = self.saved(wake_id)
            self.assertIsNone(saved["pick"], wake_id)
            self.assertEqual(
                (saved["waiting_code"], saved["held_reason"]),
                (WR.HELD_FOR_REVIEW, WR.HELD_CHAT_CLOSED),
            )

    def test_the_window_is_the_listeners_wake_window(self) -> None:
        toml = Path(WR.__file__).resolve().parent / "server" / "listener.toml"
        daemon = tomllib.loads(toml.read_text(encoding="utf-8"))["daemon"]
        self.assertEqual(daemon["stale_after_minutes"] * 60, WR.RELEASED_INFER_MAX_AGE_SECONDS)

    def test_a_restart_holds_an_old_backlog_of_a_closed_chat(self) -> None:
        router = self.backlog("w-1", "w-2", "w-3")
        self.clock.now = self.START + 13 * 3600
        self.close_and_rebind(router)
        router = self.restarted()
        self.assertEqual(self.delivered, [(SID_A, "w-1")], "nothing went to another chat")
        self.assert_held("w-1", "w-2", "w-3")
        listed = WR.read_held(self.state, self.clock.now)
        self.assertEqual({p["reason"] for p in listed}, {WR.HELD_CHAT_CLOSED})
        # Later tries, and another restart, hold them still, and no age ends them.
        self.clock.now += 3 * 86400
        self.restarted()
        self.assertEqual(self.delivered, [(SID_A, "w-1")])
        self.assert_held("w-1", "w-2", "w-3")

    def test_the_same_without_a_restart_when_the_probe_finds_the_chat_closed(self) -> None:
        router = self.backlog("w-1", "w-2")
        self.clock.now = self.START + 13 * 3600
        self.close_and_rebind(router)
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-1")])
        self.assert_held("w-1", "w-2")

    def test_a_backlog_inside_the_window_still_wakes_another_chat(self) -> None:
        router = self.backlog("w-1", "w-2")
        self.clock.now = self.START + 11 * 3600
        self.close_and_rebind(router)
        self.restarted()
        self.assertEqual(self.delivered[1:], [(SID_B, "w-1"), (SID_B, "w-2")])
        self.assertEqual(self.done("w-2")["status"], "delivered")

    def test_with_no_other_chat_the_old_wake_waits_rather_than_ending(self) -> None:
        router = self.backlog("w-1")
        self.clock.now = self.START + 13 * 3600
        self.registry.rows = []
        self.restarted()
        self.assert_held("w-1")

    def test_a_person_or_a_take_still_routes_the_held_backlog(self) -> None:
        router = self.backlog("w-1", "w-2")
        self.clock.now = self.START + 13 * 3600
        self.close_and_rebind(router)
        router = self.restarted()
        self.assert_held("w-1", "w-2")
        router._assign_held(WR._topic_key(self.TOPIC), SID_B)  # a person names the chat
        self.drain(router)
        self.assertEqual(self.delivered[1:], [(SID_B, "w-1"), (SID_B, "w-2")])
        self.assertEqual(self.done("w-1")["reason"], "assigned")

    def test_a_take_routes_a_held_wake_of_a_closed_chat(self) -> None:
        router = self.backlog("w-1")
        self.clock.now = self.START + 13 * 3600
        self.close_and_rebind(router)
        router = self.router(held_take_enabled=True)
        router.replay()
        self.drain(router)
        self.assert_held("w-1")
        self.assertEqual(router.take_held("w-1", SID_B), {"taken": True, "also": 0})
        self.drain(router)
        self.assertEqual(self.delivered[-1], (SID_B, "w-1"))

    def test_a_chat_that_is_still_live_at_a_new_generation_has_not_closed(self) -> None:
        router = self.backlog("w-1")
        self.clock.now = self.START + 13 * 3600
        self.registry.rows = [dict(self.signed_out, generation=2), self.other]
        self.restarted()
        self.assertNotEqual(self.saved_reason("w-1"), WR.HELD_CHAT_CLOSED)

    def saved_reason(self, wake_id: str) -> str:
        if not self.pending(wake_id).exists():
            return ""
        return str(self.saved(wake_id).get("held_reason") or "")


class SignInRefusedInATurn(TurnBase):
    """A turn whose first reply was refused for the sign-in holds its head and sends its riders
    back unspent, behind it (AFC-1115)."""

    def test_the_head_is_held_and_its_riders_wait_unspent_behind_it(self) -> None:
        refused = WR.Delivery("failed", "ssh:resume", code=AUTH, note="resume-exit-1")
        self.answers = [WR.Turn(refused, ())]
        router = self.turns(turn_max_wakes=2)
        self.letters(router, "w-1", "w-2")
        self.prime(router)
        self.drain(router)
        self.assertEqual(self.calls, [("T", "w-1", ("w-2",))])
        head = json.loads(self.pending("w-1").read_text(encoding="utf-8"))
        self.assertEqual((head["held_reason"], head["failures"]), (WR.HELD_SIGN_IN, 0))
        rider = json.loads(self.pending("w-2").read_text(encoding="utf-8"))
        self.assertEqual(rider["failures"], 0)
        self.assertFalse((self.state / "done" / "w-2.json").exists())
        self.clock.now += WR.SIGN_IN_PROBE_SECONDS / 2
        self.drain(router)
        self.assertEqual(len(self.calls), 1, "no new prompt before the probe")
        self.clock.now = head["next_at"]
        self.drain(router)
        self.assertEqual(self.calls[1], ("T", "w-1", ("w-2",)))
        self.assertEqual(self.done("w-1")["status"], "delivered")
        self.assertEqual(self.done("w-2")["status"], "delivered")
