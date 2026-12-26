"""AFC-1132:  a chat that a wake names takes over a topic binding the router only guessed.

A topic has one work chat (AFC-988).  The first pick that served it claimed it, a guess included,
so on Dec 26, 2026 a Linear issue tie bound a topic to a chat that was not doing its work, and
later wakes naming the right chat were delivered to it without moving the topic.  The registry is
the router tests' fake, and no test reaches a live chat."""

from __future__ import annotations

import json
from unittest import mock

from simple_tools.tests.test_wake_router import (
    NEWER,
    OLDER,
    SID_A,
    SID_B,
    SID_C,
    WR,
    Base,
    issue,
    row,
)

TOPIC = "UM-1714 Mac transcript pull has no lock"


class GuessedBindings(Base):
    """Two chats carry the topic's issue.  ZZ saw it last, so the tie guesses ZZ, although DD is
    the chat doing the work."""

    def setUp(self) -> None:
        super().setUp()
        self.registry.rows = [
            row(SID_A, "DD", "One", issues=[issue("UM-1714", OLDER)]),
            row(SID_B, "ZZ", "Two", issues=[issue("UM-1714", NEWER)]),
        ]
        self.sent = 0

    def send(self, router: WR.Router, **over) -> tuple[str, str]:
        """Deliver one wake in the topic:  the chat that got it, and why."""
        self.sent += 1
        wake_id = "w-%d" % self.sent
        over.setdefault("topic", TOPIC)
        router.accept(self.wake(wake_id, **over))
        self.drain(router)
        receipt = self.done(wake_id)
        return receipt["session_id"], receipt["reason"]

    def bindings(self) -> dict:
        path = self.state / WR.TOPIC_BINDINGS_FILE
        return json.loads(path.read_text(encoding="utf-8"))

    def bound(self) -> tuple[str, bool]:
        """The topic's chat in the file, and whether it is marked as a guess."""
        (binding,) = self.bindings().values()
        return binding["session_id"], binding.get("guessed", False)

    def target(self, sid: str, letter: str) -> WR.Target:
        return WR.Target(session_id=sid, letter=letter, host="server", generation=1)

    def guess_zz(self, router: WR.Router) -> None:
        self.assertEqual(self.send(router), (SID_B, "linear-issue-tie"))
        self.assertEqual(self.bound(), (SID_B, True))

    def test_the_incident(self) -> None:
        router = self.router()
        self.guess_zz(router)
        # An unnamed wake follows the topic's chat, and that changes no mark.
        self.assertEqual(self.send(router), (SID_B, "topic-bound"))
        self.assertEqual(self.bound(), (SID_B, True))
        self.assertEqual(self.send(router, letter="DD"), (SID_A, "letter"))
        self.assertEqual(self.bound(), (SID_A, False))
        self.assertEqual(self.send(router), (SID_A, "topic-bound"))
        # The binding a person made stays:  naming ZZ reaches ZZ and does not move the topic.
        self.assertEqual(self.send(router, letter="ZZ"), (SID_B, "letter"))
        self.assertEqual(self.send(router), (SID_A, "topic-bound"))
        self.assertEqual(self.bound(), (SID_A, False))

    def test_the_mark_survives_a_restart(self) -> None:
        self.guess_zz(self.router())
        router = self.router()
        self.assertEqual(self.send(router, letter="DD"), (SID_A, "letter"))
        router = self.router()
        self.assertEqual(self.send(router), (SID_A, "topic-bound"))
        self.assertEqual(self.send(router, letter="ZZ"), (SID_B, "letter"))
        self.assertEqual(self.bound(), (SID_A, False))

    def test_a_named_first_claim_is_not_marked_and_stays(self) -> None:
        router = self.router()
        self.assertEqual(self.send(router, letter="DD"), (SID_A, "letter"))
        self.assertEqual(self.bound(), (SID_A, False))
        self.send(router, letter="ZZ")
        self.assertEqual(self.bound(), (SID_A, False))

    def test_a_binding_written_before_the_mark_stays(self) -> None:
        key = WR._topic_key(TOPIC)
        old = {"session_id": SID_B, "letter": "ZZ", "generation": 1, "host": "server", "at": 1.0}
        WR.atomic_write(self.state / WR.TOPIC_BINDINGS_FILE, {key: old})
        router = self.router()
        self.assertEqual(self.send(router, letter="DD"), (SID_A, "letter"))
        self.assertEqual(self.send(router), (SID_B, "topic-bound"))
        self.assertEqual(self.bindings(), {key: old})

    def test_naming_the_guessed_chat_drops_the_mark_and_keeps_its_age(self) -> None:
        router = self.router()
        self.guess_zz(router)
        (before,) = self.bindings().values()
        self.clock.now += 60
        self.send(router, letter="ZZ")
        (after,) = self.bindings().values()
        self.assertEqual(after, {k: v for k, v in before.items() if k != "guessed"})
        self.send(router, letter="DD")
        self.assertEqual(self.bound(), (SID_B, False))

    def test_a_session_id_moves_a_guess(self) -> None:
        router = self.router()
        self.guess_zz(router)
        self.assertEqual(
            self.send(router, session_fragments=("aaaaaaaa",)), (SID_A, "session-id")
        )
        self.assertEqual(self.bound(), (SID_A, False))

    def test_an_assignment_moves_a_guess_and_releases_no_held_wake_by_itself(self) -> None:
        router = self.router()
        self.guess_zz(router)
        with mock.patch.object(router, "_release_topic") as released:
            pick = router.pick(self.wake("w-9", topic=TOPIC), assigned_session=SID_A)
        self.assertEqual((pick.target.session_id, pick.picked), (SID_A, "assigned"))
        self.assertEqual(self.bound(), (SID_A, False))
        released.assert_not_called()

    def test_a_reply_link_moves_a_guess_and_stays_a_guess(self) -> None:
        router = self.router()
        self.guess_zz(router)
        self.assertEqual(self.send(router, letter="DD", linked_by="reply"), (SID_A, "reply"))
        self.assertEqual(self.bound(), (SID_A, True))
        self.send(router, letter="ZZ")
        self.assertEqual(self.bound(), (SID_B, False))

    def test_a_reply_link_to_the_guessed_chat_does_not_make_it_stick(self) -> None:
        # A chat woken by mistake can answer in the topic, and the next untagged post then links
        # to that answer.  The right chat must still be able to take the topic by being named.
        router = self.router()
        self.guess_zz(router)
        self.send(router, letter="ZZ", linked_by="reply")
        self.assertEqual(self.bound(), (SID_B, True))
        self.send(router, letter="DD")
        self.assertEqual(self.bound(), (SID_A, False))

    def test_a_reply_link_does_not_move_a_named_binding(self) -> None:
        router = self.router()
        self.send(router, letter="DD")
        self.assertEqual(self.send(router, letter="ZZ", linked_by="reply"), (SID_B, "reply"))
        self.assertEqual(self.bound(), (SID_A, False))

    def test_a_guess_never_moves_a_live_guess(self) -> None:
        router = self.router()
        self.guess_zz(router)
        # ZZ's own post cannot wake ZZ, so the issue picks DD for it, and the topic stays put.
        self.assertEqual(
            self.send(router, sender_fragment="bbbbbbbb"), (SID_A, "linear-issue")
        )
        self.assertEqual(self.bound(), (SID_B, True))

    def test_a_claim_made_while_deciding_is_taken_over_only_by_a_name(self) -> None:
        for picked, want in (("letter", SID_A), ("linear-issue", SID_B)):
            with self.subTest(picked):
                router = self.router()
                key = WR._topic_key(TOPIC)
                router._bind_topic(TOPIC, self.target(SID_C, "CC"), picked="topic-match")

                def claimed_meanwhile(binding, host="", router=router, key=key) -> bool:
                    router._topics[key] = {**binding, "session_id": SID_B, "letter": "ZZ"}
                    return False  # the binding this pick read is gone

                with mock.patch.object(router, "_binding_live", side_effect=claimed_meanwhile):
                    router._bind_topic(TOPIC, self.target(SID_A, "DD"), picked=picked)
                self.assertEqual(router._topics[key]["session_id"], want)
                (self.state / WR.TOPIC_BINDINGS_FILE).unlink()

    def test_every_claim_pick_is_either_a_name_or_a_guess(self) -> None:
        self.assertEqual(WR.NAMING_PICKS | WR.GUESSED_CLAIM_PICKS, WR.TOPIC_CLAIM_PICKS)
        self.assertEqual(WR.NAMING_PICKS, frozenset({"letter", "session-id", "assigned"}))
        self.assertLessEqual(WR.TOPIC_TAKEOVER_PICKS, WR.TOPIC_CLAIM_PICKS)
