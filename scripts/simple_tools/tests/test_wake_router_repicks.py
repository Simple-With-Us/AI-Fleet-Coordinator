"""Regression coverage for the shared router's ineligible-target repick path."""

from __future__ import annotations

import json
import threading
import time
from unittest import mock

from simple_tools.tests.test_wake_router import (
    Base as _RouterBase,
    NEWER,
    OLDER,
    SID_A,
    SID_B,
    SID_C,
    WR,
    row,
)


class IneligibleRepicks(_RouterBase):
    def setUp(self) -> None:
        super().setUp()
        self.registry.rows = [
            row(SID_A, "AA", "First chat", assigned_at=NEWER),
            row(SID_B, "BB", "Second chat", assigned_at=OLDER),
            row(SID_C, "CC", "Third chat", assigned_at="2026-10-30T00:00:00Z"),
        ]

    def router(self, *args, **config) -> WR.Router:
        config.setdefault("retry_backoff", [0])
        router = super().router(*args, **config)
        router.never_ran = router.never_ran | {"session-subagent"}
        return router

    def refusal(self) -> WR.Delivery:
        return WR.Delivery("refused", "wake", code="session-subagent")

    def decider_a(self, candidates, wake):
        """The decider's route to the first chat:  under AFC-988 an unmatched wake is held,
        so a repick test's wake reaches its first chat by a rule, here the decider.  A repick
        never asks the decider again, so this answers the first pick only."""
        return {"session_id": SID_A}

    def test_an_unaddressed_never_run_subagent_pick_reaches_another_principal(self) -> None:
        calls: list[str] = []

        def consult(candidates, wake):
            calls.append(wake.wake_id)
            return {"session_id": SID_A if len(calls) == 1 else SID_C}

        self.results = [self.refusal(), WR.Delivery("completed", "wake")]
        router = self.router(consult=consult, max_attempts=3)
        router.accept(self.wake(topic="unrelated"))
        self.drain(router)

        receipt = self.done()
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_B, "w-1")])
        self.assertEqual(calls, ["w-1"], "the alternate pick must not call the decider again")
        self.assertEqual((receipt["status"], receipt["delivered"], receipt["attempts"]),
                         ("delivered", True, 2))
        self.assertEqual(receipt["rejected_targets"], [{
            "host": "server", "session_id": SID_A, "letter": "AA", "generation": 1,
            "code": "session-subagent",
        }])

    def test_the_rejection_is_durable_across_restart_before_the_alternate_pick(self) -> None:
        self.results = [self.refusal(), WR.Delivery("completed", "wake")]
        first = self.router(consult=self.decider_a, max_attempts=3)
        first.accept(self.wake())
        self.assertTrue(first.run_once())
        saved = json.loads(self.pending().read_text(encoding="utf-8"))
        self.assertIsNone(saved["pick"])
        self.assertNotIn("in_flight", saved)
        self.assertEqual(saved["failures"], 1)
        self.assertEqual(saved["rejected_targets"][0]["session_id"], SID_A)

        restarted = self.router(consult=self.decider_a, max_attempts=3)
        self.assertEqual(restarted.replay(), 1)
        self.drain(restarted)
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_B, "w-1")])
        self.assertEqual(self.done()["status"], "delivered")

    def test_a_new_generation_of_the_same_chat_is_a_different_binding(self) -> None:
        self.results = [self.refusal(), WR.Delivery("completed", "wake")]
        router = self.router(consult=self.decider_a, max_attempts=3)
        router.accept(self.wake())
        self.assertTrue(router.run_once())
        self.registry.rows = [
            row(SID_A, "AA", "First chat", assigned_at=NEWER, generation=4),
            row(SID_B, "BB", "Second chat", assigned_at=OLDER),
        ]
        self.drain(router)
        receipt = self.done()
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_A, "w-1")])
        self.assertEqual(receipt["picked_generation"], 4)
        self.assertEqual(receipt["rejected_targets"][0]["generation"], 1)

    def test_each_eligible_rejection_uses_the_existing_attempt_cap(self) -> None:
        self.results = [self.refusal(), self.refusal()]
        router = self.router(consult=self.decider_a, max_attempts=2)
        router.accept(self.wake())
        self.drain(router)
        receipt = self.done()
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_B, "w-1")])
        self.assertEqual((receipt["status"], receipt["delivered"], receipt["attempts"]),
                         ("dead", False, 2))
        self.assertEqual([item["session_id"] for item in receipt["rejected_targets"]],
                         [SID_A, SID_B])

    def test_a_subagent_refusal_and_later_failures_share_the_failure_cap(self) -> None:
        self.results = [
            self.refusal(),
            WR.Delivery("failed", "wake", code="retryable"),
            WR.Delivery("failed", "wake", code="retryable"),
            WR.Delivery("failed", "wake", code="retryable"),
        ]
        router = self.router(consult=self.decider_a, max_attempts=3)
        router.accept(self.wake())
        self.drain(router)
        receipt = self.done()
        self.assertEqual(len(self.delivered), 3)
        self.assertEqual([session for session, _ in self.delivered], [SID_A, SID_B, SID_B])
        self.assertEqual((receipt["status"], receipt["code"], receipt["attempts"]),
                         ("dead", "retryable", 3))
        self.assertEqual(receipt["rejected_targets"][0]["session_id"], SID_A)

    def test_a_prior_failure_and_ineligible_refusal_at_cap_do_not_pick_again(self) -> None:
        self.results = [
            WR.Delivery("failed", "wake", code="retryable"),
            self.refusal(),
            WR.Delivery("completed", "wake"),
        ]
        router = self.router(consult=self.decider_a, max_attempts=2)
        router.accept(self.wake())
        self.drain(router)
        receipt = self.done()
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_A, "w-1")])
        self.assertEqual((receipt["status"], receipt["code"], receipt["attempts"]),
                         ("dead", "session-subagent", 2))
        self.assertEqual(receipt["rejected_targets"][0]["session_id"], SID_A)

    def test_a_only_candidate_refusal_is_held_for_review_not_ended(self) -> None:
        # AFC-1115:  when the only live chat proved it can never take a wake, the wake is held
        # for a person with that reason, instead of retrying no-live-session to a dead end.
        self.registry.rows = [row(SID_A, "AA", "Only chat")]
        self.results = [self.refusal()]
        router = self.router(consult=self.decider_a, max_attempts=2, retry_backoff=[30])
        router.accept(self.wake())
        for _ in range(4):
            router.run_once()
        self.assertFalse((self.state / "done" / "w-1.json").exists())
        saved = json.loads(self.pending().read_text(encoding="utf-8"))
        self.assertEqual(self.delivered, [(SID_A, "w-1")])
        self.assertEqual((saved["waiting_code"], saved["held_reason"]),
                         (WR.HELD_FOR_REVIEW, WR.HELD_INELIGIBLE))
        self.assertEqual(saved["rejected_targets"][0]["session_id"], SID_A)

    def test_repick_keeps_same_chat_serialization_for_two_wakes(self) -> None:
        started_a = threading.Event()
        started_b = threading.Event()
        release_a = threading.Event()
        release_b = threading.Event()
        second_a = threading.Event()
        active: set[str] = set()
        overlaps: list[str] = []
        order: list[tuple[str, str]] = []
        lock = threading.Lock()

        def deliver(target, wake, host=""):
            with lock:
                if target.session_id in active:
                    overlaps.append(target.session_id)
                active.add(target.session_id)
                order.append((wake.wake_id, target.session_id))
            if wake.wake_id == "w-1" and target.session_id == SID_A:
                started_a.set()
                release_a.wait(timeout=10)
                result = self.refusal()
            elif wake.wake_id == "w-2" and target.session_id == SID_B:
                started_b.set()
                release_b.wait(timeout=10)
                result = WR.Delivery("completed", "wake")
            else:
                second_a.set()
                result = WR.Delivery("completed", "wake")
            with lock:
                active.remove(target.session_id)
            return result

        def consult(candidates, wake):
            return {"session_id": SID_A}

        router = self.router(deliver=deliver, consult=consult, workers=2, max_attempts=3)
        router.start()
        self.addCleanup(router.stop)
        router.accept(self.wake("w-1"))
        self.assertTrue(started_a.wait(timeout=10))
        router.accept(self.wake("w-2", letter="BB"))
        self.assertTrue(started_b.wait(timeout=10))
        release_a.set()
        time.sleep(0.2)
        self.assertFalse(second_a.is_set(), "the repick must wait while w-2 owns the same chat")
        release_b.set()
        deadline = time.time() + 10
        while time.time() < deadline and not second_a.is_set():
            time.sleep(0.02)
        self.assertTrue(second_a.is_set())
        self.assertEqual(overlaps, [])
        self.assertEqual(order, [("w-1", SID_A), ("w-2", SID_B), ("w-1", SID_B)])

    def test_a_failed_rejection_write_does_not_open_a_second_delivery(self) -> None:
        self.results = [self.refusal(), WR.Delivery("completed", "wake")]
        router = self.router(consult=self.decider_a, max_attempts=3)
        router.accept(self.wake())
        save = router._save
        failed = False

        def save_rejection_once(entry):
            nonlocal failed
            if (not failed and entry.get("rejected_targets") and entry.get("pick") is None
                    and not entry.get("in_flight")):
                failed = True
                return False
            return save(entry)

        with mock.patch.object(router, "_save", side_effect=save_rejection_once):
            self.drain(router)
        receipt = self.done()
        self.assertEqual(self.delivered, [(SID_A, "w-1")])
        self.assertEqual((receipt["status"], receipt["code"], receipt["delivered"]),
                         ("dead", "session-subagent", False))

    def test_rejected_bindings_are_shape_checked_and_bounded_on_replay(self) -> None:
        router = self.router()
        router.accept(self.wake())
        entry = json.loads(self.pending().read_text(encoding="utf-8"))
        binding = {
            "host": "server", "session_id": SID_A, "letter": "AA", "generation": 1,
            "code": "session-subagent",
        }
        entry["rejected_targets"] = [binding]
        self.assertTrue(WR._loadable(entry, "w-1"))
        # A code is checked by its shape only (AFC-977):  a platform's own, or one it has since
        # dropped, still loads, and the replay never reads a platform's list.
        entry["rejected_targets"] = [{**binding, "code": "unknown-refusal"}]
        self.assertTrue(WR._loadable(entry, "w-1"))

        for bad in (
            {**binding, "host": ["server"]},
            {**binding, "session_id": "-option"},
            {**binding, "letter": "AAA"},
            {**binding, "generation": True},
            {**binding, "code": "Not A Code"},
            {**binding, "extra": "field"},
        ):
            with self.subTest(bad=bad):
                entry["rejected_targets"] = [bad]
                self.assertFalse(WR._loadable(entry, "w-1"))
        entry["rejected_targets"] = [binding] * (WR.MAX_REJECTED_TARGETS + 1)
        self.assertFalse(WR._loadable(entry, "w-1"))

    def test_explicit_letter_reply_or_native_fragment_never_redirects(self) -> None:
        self.registry.letters = {"AA": row(SID_A, "AA", "First chat")}
        wakes = (
            self.wake("letter", letter="AA"),
            self.wake("reply", letter="AA", linked_by="reply"),
            self.wake("fragment", session_fragments=("aaaaaaaa",)),
        )
        for wake in wakes:
            with self.subTest(wake_id=wake.wake_id):
                self.results = [self.refusal()]
                router = self.router(max_attempts=3)
                router.accept(wake)
                self.drain(router)
                receipt = self.done(wake.wake_id)
                self.assertEqual(receipt["status"], "dead")
                self.assertEqual(receipt["attempts"], 1)
                self.assertNotIn("rejected_targets", receipt)
        self.assertEqual(self.delivered, [(SID_A, "letter"), (SID_A, "reply"), (SID_A, "fragment")])

    def test_unknown_and_other_never_run_refusals_do_not_repick(self) -> None:
        router = self.router(consult=self.decider_a, max_attempts=3)
        self.results = [WR.Delivery("unknown", "wake", code="session-subagent")]
        router.accept(self.wake("unknown"))
        self.drain(router)
        self.assertEqual(self.done("unknown")["status"], "unknown")

        router = self.router(consult=self.decider_a, max_attempts=3)
        router.never_ran = router.never_ran | {"session-not-a-chat"}
        self.results = [WR.Delivery("refused", "wake", code="session-not-a-chat")]
        router.accept(self.wake("other-refusal"))
        self.drain(router)
        receipt = self.done("other-refusal")
        self.assertEqual((receipt["status"], receipt["delivered"]), ("dead", False))
        self.assertEqual(self.delivered, [(SID_A, "unknown"), (SID_A, "other-refusal")])
        self.assertNotIn("rejected_targets", receipt)



class NoModelSelected(_RouterBase):
    """AFC-1071:  a chat whose CLI has no model selected refuses every wake (AFC-932), so later inferred
    picks skip it.  The code does not prove the prompt never reached the chat, so the wake that met it
    is never sent anywhere else."""

    def setUp(self) -> None:
        super().setUp()
        self.registry.rows = [
            row(SID_A, "AA", "Parser work", assigned_at=NEWER),
            row(SID_B, "BB", "Other things", assigned_at=OLDER),
        ]
        self.registry.letters = {"AA": row(SID_A, "AA", "Parser work")}

    def refuses(self, target, wake, host=""):
        """The first chat has no model, or gives the next of `results`;  every other chat takes the
        wake."""
        self.delivered.append((target.session_id, wake.wake_id))
        if target.session_id == SID_A:
            if self.results:
                return self.results.pop(0)
            return WR.Delivery("refused", "ssh:resume", code=WR.NO_MODEL_SELECTED)
        return WR.Delivery("completed", "resume", ack="confirmed")

    def send(self, router: WR.Router, wake_id: str, **over) -> None:
        router.accept(self.wake(wake_id, **over))
        self.drain(router)

    def ended(self, wake_id: str, delivered) -> None:
        receipt = self.done(wake_id)
        self.assertEqual(
            (receipt["status"], receipt["code"], receipt["delivered"], receipt["attempts"]),
            ("dead", WR.NO_MODEL_SELECTED, delivered, 1),
        )
        self.assertNotIn("rejected_targets", receipt)

    def test_the_adapter_can_give_the_code_for_a_turn_that_ran(self) -> None:
        """Why the wake is never moved:  the reply of a turn that ran may hold the CLI's line, and a
        store that cannot be read answers the same as one without the prompt."""
        from simple_tools import zcode_wake

        line = b"Error: Select a model before sending a message"
        reply = b"The cause is this line:\n" + line + b"\nI have answered the thread.\n"
        said = zcode_wake._failure_signature(reply, include_cli_errors=True)
        self.assertEqual(said, WR.NO_MODEL_SELECTED)
        no_store = {"HOME": self.tmp}
        self.assertIsNone(zcode_wake._prompt_evidence(no_store, SID_A, "the wake", ("w-1",)))
        self.assertNotIn(WR.NO_MODEL_SELECTED, WR.NEVER_RAN | WR.REJECTED_TARGET_CODES)

    def test_the_refused_wake_ends_there_and_later_inferred_wakes_skip_the_chat(self) -> None:
        router = self.router(deliver=self.refuses)
        self.send(router, "w-1", topic="parser")
        self.ended("w-1", None)
        # Both topics' words fit the refuser as well, or better:  it is skipped all the same.
        self.send(router, "w-2", topic="other parser things")
        self.clock.now += WR.INELIGIBLE_MEMORY_SECONDS + 1  # longer than an ineligible chat's hour
        self.send(router, "w-3", topic="other parser work")
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_B, "w-2"), (SID_B, "w-3")])

    def test_the_skip_ends_by_itself(self) -> None:
        router = self.router(deliver=self.refuses)
        self.send(router, "w-1", topic="parser")
        self.clock.now += WR.SKIPPED_TARGET_SECONDS[WR.NO_MODEL_SELECTED]
        self.send(router, "w-2", topic="parser work")
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_A, "w-2")])
        self.assertEqual(len(router._skipped), 1)  # and its answer starts a new one

    def test_a_lettered_wake_goes_to_its_chat_every_time(self) -> None:
        router = self.router(deliver=self.refuses)
        self.send(router, "w-1", letter="AA")
        self.ended("w-1", None)
        self.send(router, "w-2", topic="other parser things")  # the refusal taught the skip
        self.send(router, "w-3", letter="AA")
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_B, "w-2"), (SID_A, "w-3")])

    def test_a_wake_assigned_to_a_skipped_chat_goes_to_it(self) -> None:
        """Review of PR 3257:  a person who names a chat for a held wake is not second-guessed."""
        router = self.router(deliver=self.refuses)
        self.send(router, "w-1", letter="AA")
        self.send(router, "w-2", topic="nothing in common")  # no rule links it, so it is held
        self.assertEqual(router.receipt("w-2")["waiting_code"], WR.HELD_FOR_REVIEW)
        # A person posts in that topic and names the chat, which assigns the held wake to it.
        self.send(router, "w-3", topic="nothing in common", letter="AA")
        self.clock.now += 1
        self.drain(router)
        self.assertEqual(self.done("w-2")["reason"], "assigned")
        self.assertNotIn(SID_B, [session for session, _ in self.delivered])
        self.assertEqual({w for _, w in self.delivered}, {"w-1", "w-2", "w-3"})

    def test_only_a_wake_the_chat_takes_ends_the_skip_early(self) -> None:
        """Review of PR 3257:  a busy chat, a timeout, an outage or another refusal says nothing
        about its model."""
        others = (
            WR.Delivery("busy", "ssh:resume", code="session-busy"),
            WR.Delivery("busy", "ssh:resume", code=WR.REGISTRY_UNAVAILABLE),
            WR.Delivery("unreachable", "ssh", code="ssh-unreachable"),
            WR.Delivery("unknown", "ssh:resume", code="resume-timeout"),
            WR.Delivery("failed", "ssh:resume", code="store-cli-db"),
            WR.Delivery("refused", "ssh:resume", code="session-cwd-gone"),
            WR.Delivery("refused", "ssh:resume", code="session-subagent"),
        )
        for number, answer in enumerate(others):
            with self.subTest(answer=answer.outcome + " " + answer.code):
                router = self.router(deliver=self.refuses)
                self.send(router, "a-%d" % number, letter="AA")
                self.results = [answer]
                self.send(router, "b-%d" % number, letter="AA")
                self.assertEqual(self.delivered[-1], (SID_A, "b-%d" % number))
                self.send(router, "c-%d" % number, topic="other parser things")
                self.assertEqual(self.delivered[-1], (SID_B, "c-%d" % number))
                self.assertEqual(len(router._skipped), 1)

        for number, answer in enumerate(
            (
                WR.Delivery("completed", "resume", ack="confirmed"),
                WR.Delivery("sent", "ssh:resume", ack="unknown", note="zcode-exit-0"),
            )
        ):
            with self.subTest(taken=answer.outcome):
                router = self.router(deliver=self.refuses)
                self.send(router, "d-%d" % number, letter="AA")
                self.results = [answer, answer]
                self.send(router, "e-%d" % number, letter="AA")
                self.assertEqual(router._skipped, {})
                self.send(router, "f-%d" % number, topic="parser")
                self.assertEqual(self.delivered[-1], (SID_A, "f-%d" % number))

    def test_a_module_cannot_bring_the_move_back(self) -> None:
        """Review of PR 3257:  a module may book the code as never run, and even declare it an
        ineligible target.  The receipt may then say false, and the wake still stays put."""
        declared = frozenset({WR.NO_MODEL_SELECTED, "archived"})
        plain = self.router(deliver=self.refuses)
        router = WR.Router(
            plain.platform,
            self.router_env(),
            self.config(),
            self.state,
            self.key_source,
            clock=self.clock,
            never_ran=declared,
            target_ineligible=declared,
        )
        self.assertEqual(router.target_ineligible, WR.REJECTED_TARGET_CODES | {"archived"})
        self.assertIsInstance(router.target_ineligible, frozenset)
        self.send(router, "w-1", topic="parser")
        self.ended("w-1", False)
        self.assertEqual(self.delivered, [(SID_A, "w-1")])
        self.assertEqual((len(router._skipped), router._ineligible), (1, {}))

    def test_a_prompt_that_was_persisted_is_sent_once_and_the_chat_is_not_skipped(self) -> None:
        note = "zcode-prompt-persisted:" + WR.NO_MODEL_SELECTED
        self.results = [WR.Delivery("sent", "ssh:resume", ack="unknown", note=note)]
        router = self.router(deliver=self.refuses)
        self.send(router, "w-1", topic="parser")
        receipt = self.done("w-1")
        self.assertEqual((receipt["status"], receipt["delivered"]), ("delivered", None))
        self.assertEqual(self.delivered, [(SID_A, "w-1")])
        self.assertEqual(router._skipped, {})

    def test_the_only_chat_is_tried_anyway(self) -> None:
        self.registry.rows = self.registry.rows[:1]
        router = self.router(deliver=self.refuses)
        for wake_id in ("w-1", "w-2"):
            self.send(router, wake_id, topic="parser")
            self.ended(wake_id, None)
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_A, "w-2")])

    def test_a_restart_keeps_the_skip_until_it_expires(self) -> None:
        """AFC-1122:  the next router on the same state folder does not send the chat the next wake,
        and the expiry is the one the first router wrote."""
        self.send(self.router(deliver=self.refuses), "w-1", topic="parser")
        stored = json.loads((self.state / WR.SKIPPED_TARGETS_FILE).read_text(encoding="utf-8"))
        ends = self.clock.now + WR.SKIPPED_TARGET_SECONDS[WR.NO_MODEL_SELECTED]
        self.assertEqual([(r["session_id"], r["until"]) for r in stored], [(SID_A, ends)])
        self.clock.now = ends - 1
        self.send(self.router(deliver=self.refuses), "w-2", topic="other parser things")
        self.clock.now = ends
        self.send(self.router(deliver=self.refuses), "w-3", topic="parser work")
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_B, "w-2"), (SID_A, "w-3")])

    def test_a_wake_the_chat_takes_ends_the_skip_for_the_next_router_too(self) -> None:
        router = self.router(deliver=self.refuses)
        self.send(router, "w-1", topic="parser")
        self.results = [WR.Delivery("completed", "resume", ack="confirmed")]
        self.send(router, "w-2", letter="AA")
        after = self.router(deliver=self.refuses)
        self.send(after, "w-3", topic="parser")
        self.assertEqual(self.delivered[-1], (SID_A, "w-3"))

    def test_a_skip_file_that_cannot_be_read_skips_nothing(self) -> None:
        whole = {"host": "", "session_id": SID_A, "letter": "AA", "generation": 1}
        huge = json.dumps([{**whole, "until": 2000}]) + " " * WR.SKIPPED_TARGETS_MAX_BYTES
        for text, said in (
            ("not json", "skip-file-unreadable"),
            ('{"session_id": "x"}', "skip-file-unreadable"),
            (huge, "skip-file-unreadable"),
            ("[" * 200_000, "skip-file-unreadable"),
            (json.dumps(["x", whole, {**whole, "until": "soon"}, {**whole, "until": 1}]),
             "skip-rows-ignored:3"),
        ):
            with self.subTest(text=text[:80]):
                before = len(self.stderr.getvalue())
                (self.state / WR.SKIPPED_TARGETS_FILE).write_text(text, encoding="utf-8")
                router = self.router(deliver=self.refuses)
                self.assertEqual(router._skipped_chats(), set())
                self.assertIn(said, self.stderr.getvalue()[before:])

    def test_a_stored_skip_never_outlasts_the_longest_one(self) -> None:
        key = ("", SID_A, "AA", 1)
        row_ = {"host": key[0], "session_id": key[1], "letter": key[2], "generation": key[3]}
        (self.state / WR.SKIPPED_TARGETS_FILE).write_text(
            json.dumps([{**row_, "until": 10**12}]), encoding="utf-8"
        )
        router = self.router(deliver=self.refuses)
        self.assertEqual(router._skipped_chats(), {key})
        self.clock.now += max(WR.SKIPPED_TARGET_SECONDS.values())
        self.assertEqual(router._skipped_chats(), set())


del _RouterBase
