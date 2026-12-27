"""Held wakes, read and taken (AFC-1071).

A wake the rules cannot route waits for someone to route it (AFC-988), and a wait nobody can see
is a wake nobody routes.  These tests cover the reader (`read_held`, `Router.held_wakes`,
`simple-chat wake-router held`), the take (`Router.take_held`), its transport (`request_take`,
`Router.serve_takes`) and the command a chat runs (`simple-chat wake-router take`).  The registry
is the router tests' fake, and no test reaches a live chat."""

from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import time
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest import mock

from simple_tools import codex_wake, cursor_wake, identity, router_upgrade
from simple_tools import wake_service as SVC
from simple_tools.tests.test_wake_router import SID_A, SID_B, SID_C, WR, issue, row
from simple_tools.tests.test_wake_router import Base as _RouterBase

TOPIC = "held wake reader"  # no word of it is in a chat's title here, so the rules route nothing
LINK = "https://chat.example.test/#narrow/channel/7-wip/topic/held/near/4242"
POINTER_KEYS = {
    "wake_id",
    "age_seconds",
    "channel",
    "topic",
    "dm",
    "sender",
    "message_id",
    "link",
    "holds",
    "assigned",
}


def mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


class _Held(_RouterBase):
    """Two live chats whose titles share no word with the topic, so a wake in it is held."""

    def setUp(self) -> None:
        super().setUp()
        self.registry.rows = [row(SID_A, "AA", "One"), row(SID_B, "BB", "Two")]
        self.told: list[WR.Wake] = []
        # The seat's take folder, where the service puts it:  beside the queue, never inside it.
        self.takes = SVC.takes_root({"HOME": self.tmp}, "CLAUDE")

    def router(self, *args, **config) -> WR.Router:
        """A router that serves take requests, as the service builds one."""
        router = super().router(*args, **config)
        router.takes = self.takes
        return router

    def telling(self, target: WR.Target, wake: WR.Wake, host: str = "") -> WR.Delivery:
        """The fake delivery, keeping the wake as its chat is told about it."""
        self.told.append(wake)
        return self.fake_deliver(target, wake, host)

    def taking(self, **config) -> WR.Router:
        """A router whose owner turned taking on."""
        return self.router(deliver=self.telling, held_take_enabled=True, **config)

    def saved(self, wake_id: str = "w-1") -> dict:
        return json.loads(self.pending(wake_id).read_text(encoding="utf-8"))

    def hold(self, router: WR.Router, wake_id: str = "w-1", **over) -> dict:
        """Accept a wake no rule can route, and answer its pending record once it is held."""
        over.setdefault("topic", TOPIC)
        router.accept(self.wake(wake_id, **over))
        self.drain(router)
        saved = self.saved(wake_id)
        self.assertEqual(saved.get("waiting_code"), WR.HELD_FOR_REVIEW)
        return saved

    def ids(self, pointers: list[dict]) -> list[str]:
        return [pointer["wake_id"] for pointer in pointers]

    def log_rows(self, wake_id: str = "w-1") -> list[dict]:
        text = (self.state / "wakes.jsonl").read_text(encoding="utf-8")
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        return [entry for entry in rows if entry.get("wake_id") == wake_id]


class Acceptance(_Held):
    def test_a_picked_wake_queued_behind_a_busy_chat_is_no_longer_up_for_take(self) -> None:
        router = self.taking()
        self.results = [WR.Delivery("busy", code="session-busy")]
        router.accept(self.wake("w-first", topic="One", letter="AA"))
        self.drain(router)
        self.clock.now += 1
        self.hold(router)
        self.assertTrue(router.take_held("w-1", SID_A)["taken"])
        self.drain(router)
        queued = self.saved()
        self.assertEqual(queued["pick"]["target"]["session_id"], SID_A)
        self.assertNotIn("waiting_code", queued)
        # Older pending files retain the hold code even after picking the chat.
        queued["waiting_code"] = WR.HELD_FOR_REVIEW
        self.pending().write_text(json.dumps(queued), encoding="utf-8")
        router = self.taking()
        router.replay()
        self.assertEqual(router.pending_health()["held"], 0)
        self.assertNotIn("waiting_code", router.receipt("w-1"))
        self.assertEqual(WR.read_held(self.state, self.clock.now), [])
        self.assertEqual(router.held_wakes(), [])
        self.assertEqual(router.take_held("w-1", SID_B)["code"], WR.TAKE_NOT_HELD)
        self.clock.now = self.saved("w-first")["next_at"]
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-first"), (SID_A, "w-first"), (SID_A, "w-1")])

    def test_a_held_wake_is_listed_with_its_age_taken_delivered_and_ends_terminal(self) -> None:
        router = self.taking()
        self.hold(router, message_id=4242, sender="CODEX", zulip_link=LINK)
        self.assertEqual(self.delivered, [])

        # Listed, with its age and where its message is:  by the router, and from its files.
        self.clock.now += 75
        listed = WR.read_held(self.state, self.clock.now)
        self.assertEqual(listed, router.held_wakes())
        self.assertEqual(
            listed,
            [
                {
                    "wake_id": "w-1",
                    "age_seconds": 75,
                    "channel": "wip",
                    "topic": TOPIC,
                    "dm": False,
                    "sender": "CODEX",
                    "message_id": 4242,
                    "link": LINK,
                    "holds": 1,
                    "assigned": False,
                }
            ],
        )

        # Taken by a live chat of the seat:  the person's assignment, made by the chat itself.
        self.assertEqual(router.take_held("w-1", SID_B), {"taken": True, "also": 0})
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_B, "w-1")])
        told = self.told[0]
        self.assertEqual((told.picked, told.reason), ("assigned", "taken"))
        self.assertEqual(told.link_note, WR.LINK_NOTES["taken"])
        self.assertTrue(WR.link_note_ok(told.link_note))
        # Codex's last mile refuses a wake whose note it does not know, where the others only
        # leave the note out:  it takes this one whole.
        self.assertEqual(
            codex_wake.cleaned_routing_metadata(told),
            {"picked": "assigned", "reason": "taken", "link_note": WR.LINK_NOTES["taken"]},
        )

        # Its receipt ends terminal, and nothing is left held or pending.
        receipt = self.done("w-1")
        self.assertEqual(
            (receipt["status"], receipt["delivered"], receipt["picked"], receipt["reason"]),
            ("delivered", True, "assigned", "taken"),
        )
        self.assertEqual(receipt["session_id"], SID_B)
        self.assertEqual(self.log_rows()[-1]["status"], "delivered")
        self.assertFalse(self.pending("w-1").exists())
        self.assertEqual(WR.read_held(self.state, self.clock.now), [])
        self.assertEqual(router.held_wakes(), [])
        self.assertEqual(router.take_held("w-1", SID_B), {"taken": False, "code": WR.TAKE_NOT_HELD})


class Listing(_Held):
    def test_a_pointer_names_its_fields_one_by_one_and_never_a_body(self) -> None:
        router = self.router()
        self.hold(router)
        # A record that somehow carried more than the router writes lists no more for it.
        record = self.saved()
        record["excerpt"] = "THE-MESSAGE-BODY-MUST-NOT-TRAVEL"
        record["wake"]["source_event"] = {"body": "THE-MESSAGE-BODY-MUST-NOT-TRAVEL"}
        self.pending().write_text(json.dumps(record), encoding="utf-8")
        listed = WR.read_held(self.state, self.clock.now)
        self.assertEqual(set(listed[0]), POINTER_KEYS)
        self.assertNotIn("MUST-NOT-TRAVEL", json.dumps(listed))

    def test_the_oldest_is_first(self) -> None:
        router = self.router()
        self.hold(router, "w-b")
        self.clock.now += 10
        self.hold(router, "w-a")
        self.clock.now += 10
        self.assertEqual(self.ids(WR.read_held(self.state, self.clock.now)), ["w-b", "w-a"])
        self.assertEqual(self.ids(router.held_wakes()), ["w-b", "w-a"])
        ages = [pointer["age_seconds"] for pointer in router.held_wakes()]
        self.assertEqual(ages, [20, 10])

    def test_a_wake_waiting_for_another_reason_is_not_listed(self) -> None:
        self.results = [WR.Delivery("busy", code="session-locked")]
        router = self.router()
        router.accept(self.wake("w-1", topic="one"))  # the title of Claude AA's chat
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-1")])
        self.assertTrue(self.pending("w-1").exists())
        self.assertEqual(WR.read_held(self.state, self.clock.now), [])
        self.assertEqual(router.held_wakes(), [])

    def test_a_name_is_one_bounded_line(self) -> None:
        router = self.router()
        self.hold(router, topic="held\nwake\treader   " + "x" * 400, sender="a\r\nb")
        (pointer,) = WR.read_held(self.state, self.clock.now)
        self.assertEqual(len(pointer["topic"]), WR.NAME_CHARS)
        self.assertTrue(pointer["topic"].startswith("held wake reader x"))
        self.assertEqual(pointer["sender"], "a b")

    def test_a_file_that_is_not_a_whole_record_is_left_out(self) -> None:
        router = self.router()
        self.hold(router)
        folder = self.state / "pending"
        (folder / "junk.json").write_text("not json", encoding="utf-8")
        (folder / "list.json").write_text("[]", encoding="utf-8")
        (folder / "other.json").write_text(self.pending().read_text(encoding="utf-8"))
        (folder / "bad id.json").write_text(self.pending().read_text(encoding="utf-8"))
        (folder / "w-1.json.123.456.tmp").write_text("{", encoding="utf-8")
        self.assertEqual(self.ids(WR.read_held(self.state, self.clock.now)), ["w-1"])

    def test_no_state_is_an_empty_list_and_makes_nothing(self) -> None:
        missing = Path(self.tmp) / "nobody"
        self.assertEqual(WR.read_held(missing, self.clock.now), [])
        self.assertFalse(missing.exists())

    def test_an_assigned_wake_that_still_waits_says_so_and_names_no_chat(self) -> None:
        # The chat a person named is the wake's own sender, so the wake cannot go there yet.
        router = self.router()
        self.hold(router, sender_fragment="bbbbbbbb")
        self.registry.letters = {"BB": row(SID_B, "BB", "Two")}
        router.accept(self.wake("w-2", topic=TOPIC, letter="BB"))
        self.drain(router)
        (pointer,) = WR.read_held(self.state, self.clock.now)
        self.assertIs(pointer["assigned"], True)
        self.assertNotIn(SID_B, json.dumps(pointer))


class Take(_Held):
    def refused(self, router: WR.Router, session: object, code: str, wake_id: object = "w-1"):
        self.assertEqual(router.take_held(wake_id, session), {"taken": False, "code": code})

    def test_taking_is_off_until_the_setting_says_so_and_listing_is_on_regardless(self) -> None:
        router = self.router()  # the default
        self.assertIs(router.config["held_take_enabled"], False)
        before = self.hold(router)
        self.refused(router, SID_B, WR.TAKE_DISABLED)
        self.assertEqual(self.saved(), before)
        self.drain(router)
        self.assertEqual(self.delivered, [])
        self.assertEqual(self.ids(router.held_wakes()), ["w-1"])
        self.assertEqual(self.ids(WR.read_held(self.state, self.clock.now)), ["w-1"])
        self.assertIn("held-take-refused:" + WR.TAKE_DISABLED, self.stderr.getvalue())

    def test_only_true_turns_taking_on_and_a_changed_setting_is_read_at_the_next_take(self) -> None:
        router = self.router()
        before = self.hold(router)
        for value in (1, "true", "True", "yes", None, [True]):
            with self.subTest(value=value):
                router.config["held_take_enabled"] = value
                self.refused(router, SID_B, WR.TAKE_DISABLED)
                self.assertEqual(self.saved(), before)
        del router.config["held_take_enabled"]
        self.refused(router, SID_B, WR.TAKE_DISABLED)
        router.config["held_take_enabled"] = True
        self.assertEqual(router.take_held("w-1", SID_B), {"taken": True, "also": 0})

    def test_a_take_takes_the_topics_other_held_wakes_and_the_topic_becomes_the_chats(self) -> None:
        router = self.taking()
        self.hold(router, "w-1")
        self.clock.now += 5
        self.hold(router, "w-2")
        self.hold(router, "w-3", topic="another subject")
        self.assertEqual(router.take_held("w-2", SID_B), {"taken": True, "also": 1})
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_B, "w-1"), (SID_B, "w-2")])
        for wake_id in ("w-1", "w-2"):
            receipt = self.done(wake_id)
            self.assertEqual((receipt["picked"], receipt["reason"]), ("assigned", "taken"))
        # Another topic's held wake is not touched.
        self.assertEqual(self.ids(router.held_wakes()), ["w-3"])
        # The topic had no chat of its own, so it is this chat's now:  a follow-up follows it.
        router.accept(self.wake("w-4", topic=TOPIC))
        self.drain(router)
        self.assertEqual(self.delivered[-1], (SID_B, "w-4"))
        self.assertEqual(self.done("w-4")["picked"], "topic-bound")

    def test_a_wake_with_no_topic_is_taken_alone(self) -> None:
        router = self.taking()
        self.hold(router, "w-1", topic="", channel="", dm=True)
        self.hold(router, "w-2", topic="", channel="", dm=True)
        self.assertEqual(router.take_held("w-1", SID_B), {"taken": True, "also": 0})
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_B, "w-1")])
        self.assertEqual(self.done("w-1")["reason"], "taken")
        self.assertEqual(self.ids(router.held_wakes()), ["w-2"])
        self.assertFalse((self.state / "topics.json").exists())

    def test_a_take_brings_the_next_try_forward(self) -> None:
        router = self.taking()
        before = self.hold(router)
        self.assertGreater(before["next_at"], self.clock.now)
        self.clock.now += 3
        router.take_held("w-1", SID_B)
        after = self.saved()
        self.assertEqual((after["next_at"], after["holds"]), (self.clock.now, 0))
        self.assertEqual((after["assigned_session"], after["taken_by"]), (SID_B, SID_B))
        self.assertIn("held-take", self.stderr.getvalue())

    def test_a_take_survives_a_restart(self) -> None:
        router = self.taking()
        self.hold(router)
        router.take_held("w-1", SID_B)
        fresh = self.taking()
        self.assertEqual(fresh.replay(), 1)
        self.drain(fresh)
        self.assertEqual(self.delivered, [(SID_B, "w-1")])
        self.assertEqual(self.done()["reason"], "taken")

    def test_a_chat_that_is_not_live_cannot_take(self) -> None:
        router = self.taking()
        before = self.hold(router)
        self.refused(router, SID_C, WR.TAKE_NOT_ELIGIBLE)
        self.assertEqual(self.saved(), before)
        # A chat that was live and has closed since is not live either.
        self.registry.rows = [
            row(SID_A, "AA", "One"),
            row(SID_B, "BB", "Two", state="closed", closed_at="2026-11-06T00:00:00Z"),
        ]
        self.refused(router, SID_B, WR.TAKE_NOT_ELIGIBLE)
        self.assertEqual(self.saved(), before)
        self.drain(router)
        self.assertEqual(self.delivered, [])

    def test_another_seats_chat_cannot_take(self) -> None:
        self.registry.rows.append(row(SID_C, "CC", "Three", seat="CODEX"))
        router = self.taking()
        before = self.hold(router)
        self.refused(router, SID_C, WR.TAKE_NOT_ELIGIBLE)
        self.assertEqual(self.saved(), before)

    def test_the_sender_cannot_take_its_own_wake(self) -> None:
        router = self.taking()
        before = self.hold(router, sender_fragment="bbbbbbbb")
        self.refused(router, SID_B, WR.TAKE_NOT_ELIGIBLE)
        self.assertEqual(self.saved(), before)
        self.assertEqual(router.take_held("w-1", SID_A), {"taken": True, "also": 0})
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-1")])

    def test_an_id_that_is_not_one_is_refused_before_anything_is_read(self) -> None:
        router = self.taking()
        before = self.hold(router)
        calls = len(self.registry.calls)
        for session in ("", "not-a-session", SID_B + "0", "../" + SID_B, None, 7, [SID_B]):
            with self.subTest(session=session):
                self.refused(router, session, WR.TAKE_BAD_SESSION)
        for wake_id in ("", "../w-1", "w 1", "x" * 200, None, 7):
            with self.subTest(wake_id=wake_id):
                self.refused(router, SID_B, WR.TAKE_BAD_WAKE, wake_id)
        self.assertEqual(len(self.registry.calls), calls)
        self.assertEqual(self.saved(), before)

    def test_a_wake_that_is_not_held_cannot_be_taken(self) -> None:
        self.results = [WR.Delivery("busy", code="session-locked")]
        router = self.taking()
        self.refused(router, SID_B, WR.TAKE_NOT_HELD, "w-9")  # no such wake
        router.accept(self.wake("w-1", topic="one"))  # routed to Claude AA, which is busy
        self.drain(router)
        before = self.saved()
        self.refused(router, SID_B, WR.TAKE_NOT_HELD)
        self.assertEqual(self.saved(), before)

    def test_a_registry_that_cannot_be_read_changes_nothing(self) -> None:
        router = self.taking()
        before = self.hold(router)
        self.registry.down = True
        self.refused(router, SID_B, WR.REGISTRY_UNAVAILABLE)
        self.assertEqual(self.saved(), before)
        self.registry.down = False
        self.assertEqual(router.take_held("w-1", SID_B), {"taken": True, "also": 0})

    def test_a_wake_an_earlier_rule_now_routes_is_not_taken_and_no_chat_is_named(self) -> None:
        # The wake names a chat by its session id, and that chat was not live when it came.
        router = self.taking()
        before = self.hold(router, session_fragments=("cccccccc",))
        self.registry.rows.append(row(SID_C, "CC", "Three"))
        answer = router.take_held("w-1", SID_B)
        self.assertEqual(answer, {"taken": False, "code": WR.TAKE_ROUTED})
        self.assertEqual(self.saved(), before)
        self.assertNotIn("cccc", json.dumps(answer) + self.stderr.getvalue())
        # The chat it names may take it, and it goes by the rule that names it.
        self.assertEqual(router.take_held("w-1", SID_C), {"taken": True, "also": 0})
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_C, "w-1")])
        self.assertEqual(self.done()["picked"], "session-id")

    def test_a_wake_a_person_already_assigned_to_the_chat_stays_a_persons_assignment(self) -> None:
        router = self.taking()
        self.hold(router, "w-1")
        self.registry.letters = {"BB": row(SID_B, "BB", "Two")}
        router.accept(self.wake("w-2", topic=TOPIC, letter="BB"))
        self.assertTrue(router.run_once())  # the person's post alone, which assigns w-1
        self.assertEqual(self.delivered, [(SID_B, "w-2")])
        self.assertEqual(self.saved("w-1")["assigned_session"], SID_B)
        self.assertEqual(router.take_held("w-1", SID_B), {"taken": True, "also": 0})
        self.assertNotIn("taken_by", self.saved("w-1"))
        self.drain(router)
        self.assertEqual(self.done("w-1")["reason"], "assigned")

    def test_a_person_naming_another_chat_afterwards_has_assigned_it(self) -> None:
        router = self.taking()
        self.hold(router)
        router.take_held("w-1", SID_B)
        router._assign_held(WR._topic_key(TOPIC), SID_A)  # as a post naming Claude AA does
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-1")])
        self.assertEqual(self.done()["reason"], "assigned")

    def test_a_taken_wake_whose_chat_then_goes_away_is_held_again(self) -> None:
        router = self.taking()
        self.hold(router)
        router.take_held("w-1", SID_B)
        self.registry.rows = [row(SID_A, "AA", "One")]
        self.drain(router)
        self.assertEqual(self.delivered, [])
        (pointer,) = router.held_wakes()
        # A try held it again, so the take no longer holds it, and the listing says so.
        self.assertEqual((pointer["wake_id"], pointer["assigned"]), ("w-1", False))
        self.assertEqual(WR.read_held(self.state, self.clock.now), [pointer])
        # Another live chat of the seat can take it then.
        self.assertEqual(router.take_held("w-1", SID_A), {"taken": True, "also": 0})
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-1")])
        self.assertEqual(self.done()["reason"], "taken")

    def test_a_wake_a_worker_is_trying_is_not_assigned_under_it(self) -> None:
        router = self.taking()
        before = self.hold(router)
        with mock.patch.object(WR, "HELD_TAKE_BUSY_SECONDS", 0.0):
            with router._cond:
                router._entries["w-1"]["running"] = True
            self.refused(router, SID_B, WR.TAKE_BUSY)
            with router._cond:
                router._entries["w-1"]["running"] = False
        self.assertEqual(self.saved(), before)

    def test_a_dry_pick_with_an_assignment_writes_nothing(self) -> None:
        router = self.taking()
        before = self.hold(router)
        pick = router.pick(self.wake("w-1", topic=TOPIC), dry=True, assigned_session=SID_B)
        self.assertEqual((pick.target.session_id, pick.picked, pick.reason), (SID_B, "assigned", "taken"))
        self.assertEqual(self.saved(), before)
        self.assertFalse((self.state / "topics.json").exists())


class OneTakePerWake(_Held):
    """A take never undoes another chat's take, nor a person's assignment (review of PR 3241,
    findings 2 and 3)."""

    def refused(self, router: WR.Router, session: str, code: str, wake_id: str = "w-1") -> None:
        self.assertEqual(router.take_held(wake_id, session), {"taken": False, "code": code})

    def test_the_new_codes_are_take_codes_and_code_shaped(self) -> None:
        for code in (WR.TAKE_PERSON_ASSIGNED, WR.TAKE_ALREADY_TAKEN):
            with self.subTest(code=code):
                self.assertIn(code, WR.TAKE_CODES)
                self.assertRegex(code, r"^[a-z]+(-[a-z]+)*$")

    def test_a_second_chat_cannot_take_a_wake_another_chat_took(self) -> None:
        router = self.taking()
        self.hold(router)
        self.assertEqual(router.take_held("w-1", SID_B), {"taken": True, "also": 0})
        after_first = self.saved()
        calls = len(self.registry.calls)
        # Before any worker has run the wake, so the first chat has not had it yet.
        self.refused(router, SID_A, WR.TAKE_ALREADY_TAKEN)
        self.assertEqual(self.saved(), after_first)
        self.assertEqual(len(self.registry.calls), calls, "refused before the registry is read")
        (pointer,) = WR.read_held(self.state, self.clock.now)
        self.assertIs(pointer["assigned"], True)
        self.assertNotIn(SID_B, json.dumps(pointer))
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_B, "w-1")])
        self.assertEqual(self.done()["reason"], "taken")
        self.assertIn("held-take-refused:" + WR.TAKE_ALREADY_TAKEN, self.stderr.getvalue())

    def test_the_same_chat_asking_again_is_not_refused(self) -> None:
        router = self.taking()
        self.hold(router)
        self.assertEqual(router.take_held("w-1", SID_B), {"taken": True, "also": 0})
        self.assertEqual(router.take_held("w-1", SID_B), {"taken": True, "also": 0})
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_B, "w-1")])

    def test_a_take_never_replaces_a_persons_assignment_to_a_chat_not_live_yet(self) -> None:
        router = self.taking()
        self.hold(router)
        router._assign_held(WR._topic_key(TOPIC), SID_C)  # a person named Claude CC, not live
        self.drain(router)
        self.assertEqual(self.delivered, [])
        before = self.saved()
        (pointer,) = WR.read_held(self.state, self.clock.now)
        self.assertIs(pointer["assigned"], True)
        calls = len(self.registry.calls)
        self.refused(router, SID_B, WR.TAKE_PERSON_ASSIGNED)
        self.assertEqual(self.saved(), before)
        self.assertEqual(len(self.registry.calls), calls, "refused before the registry is read")
        self.assertNotIn(SID_C, self.stderr.getvalue())
        # The chat the person named comes alive, and the wake goes there as the person said.
        self.registry.rows.append(row(SID_C, "CC", "Three"))
        self.clock.now += max(WR.ROUTER_DEFAULTS["retry_backoff"])
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_C, "w-1")])
        self.assertEqual((self.done()["picked"], self.done()["reason"]), ("assigned", "assigned"))

    def test_a_person_naming_a_chat_after_a_take_is_not_undone_by_another_take(self) -> None:
        router = self.taking()
        self.hold(router)
        router.take_held("w-1", SID_B)
        router._assign_held(WR._topic_key(TOPIC), SID_A)  # as a post naming Claude AA does
        self.refused(router, SID_B, WR.TAKE_PERSON_ASSIGNED)
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-1")])
        self.assertEqual(self.done()["reason"], "assigned")

    def test_a_later_wake_of_the_topic_cannot_carry_a_take_over_a_persons_assignment(self) -> None:
        # The take assigns every held wake of the topic, so the test is made over all of them.
        router = self.taking()
        self.hold(router, "w-1")
        router._assign_held(WR._topic_key(TOPIC), SID_C)  # a person named Claude CC, not live
        self.drain(router)
        self.hold(router, "w-2")  # came after the person's post:  not assigned itself
        self.assertNotIn("assigned_session", self.saved("w-2"))
        # The listing reads the topic as the take does, so it does not invite the take either.
        for listed in (WR.read_held(self.state, self.clock.now), router.held_wakes()):
            self.assertEqual({p["wake_id"]: p["assigned"] for p in listed}, {"w-1": True, "w-2": True})
        first, second = self.saved("w-1"), self.saved("w-2")
        self.refused(router, SID_B, WR.TAKE_PERSON_ASSIGNED, "w-2")
        self.assertEqual((self.saved("w-1"), self.saved("w-2")), (first, second))
        # Another topic's held wake is free, and says so.
        self.hold(router, "w-3", topic="another subject")
        listed = {p["wake_id"]: p["assigned"] for p in router.held_wakes()}
        self.assertIs(listed["w-3"], False)

    def test_a_person_naming_the_chat_that_took_it_makes_it_the_persons(self) -> None:
        router = self.taking()
        self.hold(router)
        router.take_held("w-1", SID_B)
        self.registry.rows = [row(SID_A, "AA", "One")]  # Claude BB goes away
        self.drain(router)
        self.assertEqual(WR.held_claim(self.saved()), ("", ""))  # held again:  free to take
        router._assign_held(WR._topic_key(TOPIC), SID_B)  # then a person names Claude BB
        self.assertNotIn("taken_by", self.saved())
        self.assertEqual(WR.held_claim(self.saved()), (WR.TAKE_PERSON_ASSIGNED, SID_B))
        self.refused(router, SID_A, WR.TAKE_PERSON_ASSIGNED)

    def test_a_later_wake_of_the_topic_cannot_carry_a_take_over_another_take(self) -> None:
        router = self.taking()
        self.hold(router, "w-1")
        self.hold(router, "w-2")
        # Claude BB took w-1 alone and no try has run since (as when w-2 came after the take).
        with router._cond:
            entry = router._entries["w-1"]
            entry.update(assigned_session=SID_B, taken_by=SID_B, holds=0)
            router._save(entry)
        first, second = self.saved("w-1"), self.saved("w-2")
        listed = {p["wake_id"]: p["assigned"] for p in WR.read_held(self.state, self.clock.now)}
        self.assertEqual(listed, {"w-1": True, "w-2": True})
        self.refused(router, SID_A, WR.TAKE_ALREADY_TAKEN, "w-2")
        self.assertEqual((self.saved("w-1"), self.saved("w-2")), (first, second))
        # Claude BB itself may take the rest of its topic.
        self.assertEqual(router.take_held("w-2", SID_B), {"taken": True, "also": 1})

    def test_an_assignment_made_while_the_registry_was_read_is_not_overwritten(self) -> None:
        router = self.taking()
        self.hold(router)
        real = router.pick

        def pick_while_a_person_posts(*args, **kwargs):
            answer = real(*args, **kwargs)
            router._assign_held(WR._topic_key(TOPIC), SID_A)  # a post lands meanwhile
            return answer

        with mock.patch.object(router, "pick", side_effect=pick_while_a_person_posts):
            self.refused(router, SID_B, WR.TAKE_PERSON_ASSIGNED)
        saved = self.saved()
        self.assertEqual(saved["assigned_session"], SID_A)
        self.assertNotIn("taken_by", saved)

    def test_the_claim_is_read_from_the_record_alone(self) -> None:
        cases = [
            ({}, ("", "")),
            ({"assigned_session": ""}, ("", "")),
            ({"assigned_session": SID_C}, (WR.TAKE_PERSON_ASSIGNED, SID_C)),
            ({"assigned_session": SID_C, "taken_by": SID_B}, (WR.TAKE_PERSON_ASSIGNED, SID_C)),
            ({"assigned_session": SID_B, "taken_by": SID_B, "holds": 0}, (WR.TAKE_ALREADY_TAKEN, SID_B)),
            ({"assigned_session": SID_B, "taken_by": SID_B}, (WR.TAKE_ALREADY_TAKEN, SID_B)),
            ({"assigned_session": SID_B, "taken_by": SID_B, "holds": 1}, ("", "")),
            ({"assigned_session": SID_C, "holds": 4}, (WR.TAKE_PERSON_ASSIGNED, SID_C)),
        ]
        for record, want in cases:
            with self.subTest(record=record):
                self.assertEqual(WR.held_claim(record), want)


class TakeAcrossHosts(_Held):
    """A take asks where the chat is, because the pick does not (`has_route`).

    Every last mile refuses a chat on a host it has no way to (on AWS, or in the cloud for a
    platform with no cloud route) `unknown-host`, and that refusal is final.  A take that named
    such a chat would end a wake that waits for someone who can take it, and would claim its
    topic for that chat.  A cloud chat of a platform that names a cloud route
    (`Platform.cloud_hosts`) is reachable, so it may take."""

    CLOUD = frozenset({"cloud"})

    def on(self, host: str, cloud_hosts: frozenset[str] = frozenset()) -> WR.Router:
        """A router whose platform names the host it runs on, as every seat's does, and the
        cloud hosts it has a way to, which for most seats is none."""
        router = self.taking()
        router.platform = replace(
            router.platform, resolve_host=lambda: host, cloud_hosts=cloud_hosts
        )
        return router

    def test_unreachable_binding_waits_then_an_issue_match_reclaims_the_topic(self) -> None:
        router = self.on("server")
        self.registry.rows[1]["verified_host"] = "aws"
        # A binding written by the previous version, still live in the registry.
        router._bind_topic(TOPIC, WR.Target(SID_B, letter="BB", host="aws", generation=1))
        before = (self.state / WR.TOPIC_BINDINGS_FILE).read_bytes()
        wake = self.wake(topic=TOPIC, issue_ids=("FIXTURE-9",))
        dry = router.pick(wake, host="server", dry=True)
        self.assertEqual((dry.reason, dry.note), (WR.HELD_FOR_REVIEW, WR.HELD_NO_ROUTE))
        self.assertEqual((self.state / WR.TOPIC_BINDINGS_FILE).read_bytes(), before)
        router.accept(wake)
        self.drain(router)
        saved = self.saved()
        self.assertEqual((saved["attempts"], saved["failures"]), (0, 0))
        self.assertEqual(router.held_wakes()[0]["reason"], WR.HELD_NO_ROUTE)
        self.assertEqual(self.delivered, [])
        self.registry.rows[0]["issues"] = [issue("FIXTURE-9")]
        self.clock.now = saved["next_at"]
        self.drain(router)
        self.assertEqual(self.done()["picked"], "linear-issue")
        # A fresh router can follow the replacement without an issue or a title match.
        router = self.on("server")
        router.accept(self.wake("w-2", topic=TOPIC))
        self.drain(router)
        self.assertEqual(self.done("w-2")["picked"], "topic-bound")
        self.assertEqual(self.delivered, [(SID_A, "w-1"), (SID_A, "w-2")])

    def test_no_route_cannot_claim_a_topic_or_assign_its_held_wakes(self) -> None:
        self.registry.rows[1]["verified_host"] = "aws"
        router = self.on("server")
        self.hold(router)
        exact = router.pick(self.wake("w-2", topic=TOPIC, letter="BB"), host="server")
        self.assertEqual((exact.picked, exact.target.session_id), ("letter", SID_B))
        self.assertFalse((self.state / WR.TOPIC_BINDINGS_FILE).exists())
        self.assertFalse(router.held_wakes()[0]["assigned"])
        self.assertEqual(router.take_held("w-1", SID_A), {"taken": True, "also": 0})

    def test_restart_rechecks_an_unsent_inferred_pick_from_an_older_router(self) -> None:
        router = self.on("server")
        self.registry.rows[1]["verified_host"] = "aws"
        wake = self.wake(topic="Two")
        router.accept(wake)
        # Simulate the old picker which had no host constraint.
        old = router.pick(wake)
        self.assertEqual(old.target.session_id, SID_B)
        queued = dict(self.saved(), pick=asdict(old), host="server")
        self.pending().write_text(json.dumps(queued), encoding="utf-8")
        router = self.on("server")
        router.replay()
        self.drain(router)
        self.assertEqual(self.delivered, [])
        self.assertEqual(self.saved()["held_reason"], WR.HELD_NO_ROUTE)
        self.assertIsNone(self.saved()["pick"])

    def test_restart_rechecks_an_inferred_fallback_after_an_unmatched_letter(self) -> None:
        router = self.on("server")
        self.registry.rows[1]["verified_host"] = "aws"
        wake = self.wake(topic="Two", letter="ZZ")
        router.accept(wake)
        old = router.pick(wake)
        self.assertEqual((old.picked, old.target.session_id), ("topic-match", SID_B))
        queued = dict(self.saved(), pick=asdict(old), host="server")
        self.pending().write_text(json.dumps(queued), encoding="utf-8")
        router = self.on("server")
        router.replay()
        self.drain(router)
        self.assertEqual(self.delivered, [])
        self.assertEqual(self.saved()["held_reason"], WR.HELD_NO_ROUTE)
        self.assertEqual(self.saved()["attempts"], 0)

    def test_only_unroutable_candidates_wait_even_on_a_repick(self) -> None:
        self.registry.rows = [row(SID_B, "BB", TOPIC, host="cloud")]
        router = self.on("server")
        wake = self.wake(topic=TOPIC)
        answer = router.pick(wake, host="server", rejected_targets=[{"session_id": SID_A}])
        self.assertEqual((answer.reason, answer.note), (WR.HELD_FOR_REVIEW, WR.HELD_NO_ROUTE))
        self.assertFalse((self.state / WR.TOPIC_BINDINGS_FILE).exists())
        router = self.on("server", self.CLOUD)
        self.assertEqual(router.pick(wake, host="server").picked, "topic-match")

    def test_an_existing_assignment_waits_for_its_host_without_switching_chats(self) -> None:
        router = self.on("server")
        self.hold(router)
        router._assign_held(WR._topic_key(TOPIC), SID_B)
        self.registry.rows[1]["verified_host"] = "aws"
        self.registry.rows[0]["title"] = TOPIC
        self.drain(router)
        self.assertEqual(self.delivered, [])
        self.assertEqual(self.saved()["held_reason"], WR.HELD_NO_ROUTE)
        self.registry.rows[1]["verified_host"] = "server"
        self.clock.now = self.saved()["next_at"]
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_B, "w-1")])

    def test_restart_preserves_an_unsent_assignment_to_an_unreachable_host(self) -> None:
        router = self.on("server")
        self.hold(router)
        router._assign_held(WR._topic_key(TOPIC), SID_B)
        self.registry.rows[1]["verified_host"] = "aws"
        self.registry.rows[0]["title"] = TOPIC
        # A previous release had picked the assignment and queued it behind a head.
        old = router.pick(self.wake(topic=TOPIC))
        self.assertEqual(old.picked, "assigned")
        queued = dict(self.saved(), pick=asdict(old), host="server")
        self.pending().write_text(json.dumps(queued), encoding="utf-8")
        router = self.on("server")
        router.replay()
        self.drain(router)
        self.assertEqual(self.delivered, [])
        self.assertEqual(self.saved()["attempts"], 0)
        self.assertEqual(self.saved()["held_reason"], WR.HELD_NO_ROUTE)
        self.assertEqual(self.saved()["assigned_session"], SID_B)
        self.assertTrue(router.held_wakes()[0]["assigned"])
        self.registry.rows[1]["verified_host"] = "server"
        self.clock.now = self.saved()["next_at"]
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_B, "w-1")])

    def test_followers_picked_before_a_model_refusal_honor_the_skip(self) -> None:
        router = self.on("server")
        # Model the platform's proof that this startup refusal preceded admission.
        router.never_ran |= {WR.NO_MODEL_SELECTED}
        self.registry.rows[1]["issues"] = [issue("FIXTURE-9")]
        self.results = [
            WR.Delivery("busy", code="session-busy"),
            WR.Delivery("refused", code=WR.NO_MODEL_SELECTED),
        ]
        router.accept(self.wake("w-first", topic=TOPIC, letter="AA"))
        self.drain(router)
        self.clock.now += 1
        router.accept(self.wake("w-1", topic=TOPIC, issue_ids=("FIXTURE-9",)))
        self.drain(router)
        self.assertEqual(self.saved()["pick"]["picked"], "topic-bound")
        self.clock.now += 1
        router.accept(self.wake("w-2", topic=TOPIC, letter="AA"))
        self.drain(router)
        self.clock.now = self.saved("w-first")["next_at"]
        self.drain(router)
        # The refused wake stays final.  Only the unsent inferred follower changes
        # destinations.  The lettered follower still goes exactly where addressed.
        refusal = self.done("w-first")
        self.assertEqual(refusal["code"], WR.NO_MODEL_SELECTED)
        self.assertEqual(refusal["status"], "dead")
        self.assertIs(refusal["delivered"], False)
        self.assertEqual(self.done("w-1")["picked"], "linear-issue")
        self.assertEqual(
            self.delivered,
            [(SID_A, "w-first"), (SID_A, "w-first"), (SID_B, "w-1"), (SID_A, "w-2")],
        )

    def test_registry_outage_logs_the_stage_without_echoing_an_error(self) -> None:
        router = self.on("server")
        self.registry.down = True
        router.accept(self.wake(topic="One", letter="AA"))
        self.drain(router)
        self.assertIn("registry-unavailable:pick", self.stderr.getvalue())
        self.registry.down = False
        self.clock.now = self.saved()["next_at"]
        with mock.patch.object(
            router, "_stale", return_value=(WR.REGISTRY_UNAVAILABLE, "private", None)
        ):
            self.drain(router)
        self.assertIn("registry-unavailable:recheck", self.stderr.getvalue())
        self.clock.now = self.saved()["next_at"]
        self.results = [WR.Delivery("busy", code=WR.REGISTRY_UNAVAILABLE, note="private")]
        self.drain(router)
        self.assertIn("registry-unavailable:delivery", self.stderr.getvalue())
        self.assertNotIn("private", self.stderr.getvalue())
        self.assertEqual(self.saved()["failures"], 0)

    def test_no_route_does_not_win_an_issue_or_a_title_match(self) -> None:
        router = self.on("server")
        self.registry.rows = [
            row(SID_A, "AA", "reader", host="mac", issues=[issue("FIXTURE-9")]),
            row(SID_B, "BB", TOPIC, host="aws", issues=[issue("FIXTURE-9")]),
        ]
        for topic in (TOPIC, "FIXTURE-9"):
            with self.subTest(topic=topic):
                pick = router.pick(self.wake(topic=topic), host="server", dry=True)
                self.assertEqual(pick.target.session_id, SID_A)
                self.assertEqual(pick.candidates, ())

    def refuses_far_chats(self, local: str) -> None:
        self.registry.rows = [
            row(SID_A, "AA", "One", host=local),
            row(SID_B, "BB", "Two", host="aws"),
            row(SID_C, "CC", "Three", host="cloud"),
        ]
        router = self.on(local)
        before = self.hold(router)
        for session in (SID_B, SID_C):
            with self.subTest(session=session):
                answer = router.take_held("w-1", session)
                self.assertEqual(answer, {"taken": False, "code": WR.TAKE_NOT_ELIGIBLE})
                self.assertEqual(self.saved(), before)
        # Nothing was assigned, no topic was claimed, and the wake still waits.
        self.assertFalse((self.state / WR.TOPIC_BINDINGS_FILE).exists())
        self.drain(router)
        self.assertEqual(self.delivered, [])
        self.assertEqual(self.ids(router.held_wakes()), ["w-1"])
        self.assertFalse((self.state / "done" / "w-1.json").exists())
        # A chat a last mile has a way to takes it then, and it is delivered once.
        self.assertEqual(router.take_held("w-1", SID_A), {"taken": True, "also": 0})
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-1")])
        self.assertEqual(self.done()["status"], "delivered")

    def test_an_aws_or_cloud_chat_cannot_take_from_a_router_on_the_server(self) -> None:
        self.refuses_far_chats("server")

    def test_an_aws_or_cloud_chat_cannot_take_from_a_router_on_the_mac(self) -> None:
        self.refuses_far_chats("mac")

    def takes_in_the_cloud(self, local: str) -> None:
        """With a cloud route a cloud chat takes, and an AWS one still does not."""
        self.registry.rows = [
            row(SID_A, "AA", "One", host=local),
            row(SID_B, "BB", "Two", host="aws"),
            row(SID_C, "CC", "Three", host="cloud"),
        ]
        router = self.on(local, self.CLOUD)
        before = self.hold(router)
        self.assertEqual(
            router.take_held("w-1", SID_B), {"taken": False, "code": WR.TAKE_NOT_ELIGIBLE}
        )
        self.assertEqual(self.saved(), before)
        self.assertEqual(router.take_held("w-1", SID_C), {"taken": True, "also": 0})
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_C, "w-1")])
        self.assertEqual(self.done()["host"], "cloud")

    def test_a_cloud_chat_takes_from_a_router_on_the_server(self) -> None:
        self.takes_in_the_cloud("server")

    def test_a_cloud_chat_takes_from_a_router_on_the_mac(self) -> None:
        self.takes_in_the_cloud("mac")

    def only_cloud_chats_take(self, local: str) -> None:
        """Cursor's last mile refuses a chat on the router's own host and on the Mac too, which
        `has_route` does not know:  its exclusion is what keeps such a chat from taking."""
        cursor = cursor_wake.router_platform({}, {}, transport=mock.Mock())
        self.assertTrue(WR.has_route(local, local, cursor.cloud_hosts))
        self.registry.rows = [
            row(SID_A, "AA", "One", host="server"),
            row(SID_B, "BB", "Two", host="mac"),
            row(SID_C, "CC", "Three", host="cloud"),
        ]
        router = self.on(local, cursor.cloud_hosts)
        router.platform = replace(router.platform, exclude=cursor.exclude)
        before = self.hold(router)
        for session in (SID_A, SID_B):
            with self.subTest(session=session):
                answer = router.take_held("w-1", session)
                self.assertEqual(answer, {"taken": False, "code": WR.TAKE_NOT_ELIGIBLE})
                self.assertEqual(self.saved(), before)
        self.assertEqual(router.take_held("w-1", SID_C), {"taken": True, "also": 0})
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_C, "w-1")])

    def test_a_platform_of_cloud_chats_alone_lets_no_other_take_on_the_server(self) -> None:
        self.only_cloud_chats_take("server")

    def test_a_platform_of_cloud_chats_alone_lets_no_other_take_on_the_mac(self) -> None:
        self.only_cloud_chats_take("mac")

    def test_a_chat_whose_row_names_no_host_cannot_take(self) -> None:
        self.registry.rows = [row(SID_A, "AA", "One"), row(SID_B, "BB", "Two", host="")]
        router = self.on("server")
        before = self.hold(router)
        self.assertEqual(
            router.take_held("w-1", SID_B), {"taken": False, "code": WR.TAKE_NOT_ELIGIBLE}
        )
        self.assertEqual(self.saved(), before)

    def test_a_mac_chat_takes_from_a_router_on_the_server(self) -> None:
        # The Mac is the one other host a last mile has a way to, over ssh.
        self.registry.rows = [row(SID_A, "AA", "One"), row(SID_B, "BB", "Two", host="mac")]
        router = self.on("server")
        self.hold(router)
        self.assertEqual(router.take_held("w-1", SID_B), {"taken": True, "also": 0})
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_B, "w-1")])
        self.assertEqual(self.done()["host"], "mac")

    def test_a_server_chat_cannot_take_from_a_router_on_the_mac(self) -> None:
        # A router on the Mac has no way to the server:  its last mile refuses that chat too.
        self.registry.rows = [row(SID_A, "AA", "One", host="mac"), row(SID_B, "BB", "Two")]
        router = self.on("mac")
        before = self.hold(router)
        self.assertEqual(
            router.take_held("w-1", SID_B), {"taken": False, "code": WR.TAKE_NOT_ELIGIBLE}
        )
        self.assertEqual(self.saved(), before)

    def test_the_rule_is_the_ways_out_and_nothing_else(self) -> None:
        for local in ("server", "mac"):
            for chat in ("server", "mac", "cloud", "cursor-cloud", "aws", "", None, 7):
                with self.subTest(router=local, chat=chat):
                    self.assertIs(WR.has_route(chat, local), chat in (local, "mac"))
                    self.assertIs(
                        WR.has_route(chat, local, self.CLOUD), chat in (local, "mac", "cloud")
                    )


class HeldUntilItsChatCarriesTheIssue(_Held):
    """The wait a held wake's receipt does not show.

    A real one (Dec 21, 2026):  a wake in a topic named for a Linear issue was delivered 53
    minutes after its message, picked `linear-issue`, `attempts` 1.  No chat's registry row
    carried the issue when it came, so it was held, and a held wake is tried again on the retry
    schedule:  it went at the first try after the row gained the issue.  The receipt has one
    time, the delivery's.  The listing is where the wait shows, from its first second."""

    ISSUE_TOPIC = "FIXTURE-9 held wake reader"

    def test_it_is_listed_with_its_age_at_every_try_and_goes_at_the_first_try_after(self) -> None:
        router = self.router(deliver=self.telling)  # taking is off, as it was
        self.hold(router, topic=self.ISSUE_TOPIC, message_id=4242, zulip_link=LINK)
        backoff = WR.ROUTER_DEFAULTS["retry_backoff"]
        waits = [*backoff, backoff[-1], backoff[-1]]  # the real one's six holds
        waited = 0
        for holds, wait in enumerate(waits, start=1):
            (pointer,) = WR.read_held(self.state, self.clock.now)
            self.assertEqual(
                (pointer["wake_id"], pointer["age_seconds"], pointer["holds"], pointer["link"]),
                ("w-1", waited, holds, LINK),
            )
            self.assertEqual(self.saved()["next_at"], self.clock.now + wait)
            if holds == len(waits):
                # The chat's row gains the issue while the last wait runs.  Nothing tells the
                # router, so nothing happens until that wait is over.
                self.registry.rows[1]["issues"] = [issue("FIXTURE-9")]
                self.clock.now += wait - 1
                self.drain(router)
                self.assertEqual(self.delivered, [])
                (pointer,) = router.held_wakes()
                self.assertEqual(pointer["age_seconds"], waited + wait - 1)
                self.clock.now += 1
            else:
                self.clock.now += wait
            waited += wait
            self.drain(router)

        self.assertEqual(self.delivered, [(SID_B, "w-1")])
        self.assertEqual((self.told[0].picked, self.told[0].reason), ("linear-issue", "linear-issue"))
        receipt = self.done()
        self.assertEqual(
            (receipt["status"], receipt["delivered"], receipt["picked"], receipt["attempts"]),
            ("delivered", True, "linear-issue", 1),
        )
        self.assertEqual(receipt["at"], self.clock.now)
        self.assertEqual(waited, sum(waits))
        self.assertEqual(WR.read_held(self.state, self.clock.now), [])
        self.assertEqual(router.held_wakes(), [])


class Requests(_Held):
    """A take request is one private file in the seat's take folder, answered once."""

    def ask(self, wake_id: str = "w-1", session: str = SID_B, at: float | None = None) -> str:
        now = self.clock.now if at is None else at
        return WR.request_take(self.state, self.takes, wake_id, session, now)

    def folders(self) -> tuple[Path, Path]:
        return WR.take_folders(self.takes)

    def answer(self, nonce: str, wake_id: str = "w-1") -> dict | None:
        return WR.read_take_answer(self.takes, wake_id, nonce)

    def test_asking_and_answering_leave_the_seats_queue_folder_as_it_was(self) -> None:
        # The queue folder holds custody, and the upgrade's census counts what is in it.
        router = self.taking()
        self.hold(router)
        before = sorted(os.listdir(self.state))
        nonce = self.ask()
        self.assertEqual(router.serve_takes(), 1)
        self.assertIs(self.answer(nonce)["taken"], True)
        self.assertEqual(sorted(os.listdir(self.state)), before)
        self.assertNotIn(self.state, self.takes.parents)
        self.assertNotIn(self.takes, self.state.parents)

    def test_a_router_given_no_take_folder_serves_none_and_makes_none(self) -> None:
        # The upgrade's canary builds routers this way, on a folder that must not be written.
        router = _RouterBase.router(self, held_take_enabled=True)
        self.assertIsNone(router.takes)
        self.hold(router)
        self.ask()
        self.assertFalse(router._takes_due())
        self.assertEqual(router.serve_takes(), 0)
        requests, answers = self.folders()
        self.assertEqual(os.listdir(requests), ["w-1.json"])
        self.assertFalse(answers.exists())

    def test_a_request_is_answered_once_and_the_wake_is_delivered(self) -> None:
        router = self.taking()
        self.hold(router)
        nonce = self.ask()
        requests, _answers = self.folders()
        self.assertEqual(os.listdir(requests), ["w-1.json"])
        self.assertIsNone(self.answer(nonce))
        self.assertEqual(router.serve_takes(), 1)
        self.assertEqual(os.listdir(requests), [])
        self.assertEqual(self.answer(nonce), {"taken": True, "wake_id": "w-1", "also": 0})
        self.assertEqual(router.serve_takes(), 0)
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_B, "w-1")])
        self.assertEqual(self.done()["reason"], "taken")

    def test_an_answer_is_read_only_by_the_request_it_answers(self) -> None:
        router = self.taking()
        self.hold(router)
        nonce = self.ask()
        router.serve_takes()
        self.assertIsNone(self.answer("0" * 32))
        self.assertIsNone(self.answer(nonce, "w-2"))
        self.assertIsNotNone(self.answer(nonce))

    def test_a_refusal_is_answered_with_its_code(self) -> None:
        router = self.router()  # taking is off
        before = self.hold(router)
        nonce = self.ask()
        self.assertEqual(router.serve_takes(), 1)
        self.assertEqual(
            self.answer(nonce), {"taken": False, "wake_id": "w-1", "code": WR.TAKE_DISABLED}
        )
        self.assertEqual(self.saved(), before)

    def test_a_take_refused_for_a_claim_is_answered_with_its_own_code(self) -> None:
        router = self.taking()
        self.hold(router)
        first = self.ask(session=SID_B)
        self.assertEqual(router.serve_takes(), 1)
        self.assertIs(self.answer(first)["taken"], True)
        second = self.ask(session=SID_A)
        self.assertEqual(router.serve_takes(), 1)
        self.assertEqual(
            self.answer(second), {"taken": False, "wake_id": "w-1", "code": WR.TAKE_ALREADY_TAKEN}
        )
        router._assign_held(WR._topic_key(TOPIC), SID_C)  # a person names Claude CC
        third = self.ask(session=SID_A)
        self.assertEqual(router.serve_takes(), 1)
        self.assertEqual(
            self.answer(third), {"taken": False, "wake_id": "w-1", "code": WR.TAKE_PERSON_ASSIGNED}
        )

    def test_a_request_too_old_or_from_the_future_assigns_nothing(self) -> None:
        router = self.taking()
        before = self.hold(router)
        for skew in (-(WR.HELD_TAKE_REQUEST_SECONDS + 1), WR.HELD_TAKE_REQUEST_SECONDS + 1):
            with self.subTest(skew=skew):
                nonce = self.ask(at=self.clock.now + skew)
                self.assertEqual(router.serve_takes(), 1)
                self.assertEqual(
                    self.answer(nonce), {"taken": False, "wake_id": "w-1", "code": WR.TAKE_EXPIRED}
                )
                self.assertEqual(self.saved(), before)

    def test_a_request_that_cannot_be_read_is_consumed_and_assigns_nothing(self) -> None:
        router = self.taking()
        before = self.hold(router)
        requests, answers = self.folders()
        WR.private_dir(requests)
        whole = {
            "wake_id": "w-1",
            "session_id": SID_B,
            "requested_at": self.clock.now,
            "nonce": "ab" * 16,
        }
        cases = {
            "not json": "not json",
            "a list": "[]",
            "another wake's": json.dumps({**whole, "wake_id": "w-9"}),
            "no nonce": json.dumps({k: v for k, v in whole.items() if k != "nonce"}),
            "a nonce that is a path": json.dumps({**whole, "nonce": "../../x"}),
            "no time": json.dumps({**whole, "requested_at": "now"}),
            "too big": json.dumps({**whole, "pad": "x" * WR.HELD_TAKE_FILE_BYTES}),
        }
        for name, text in cases.items():
            with self.subTest(name):
                (requests / "w-1.json").write_text(text, encoding="utf-8")
                self.assertEqual(router.serve_takes(), 1)
                self.assertEqual(os.listdir(requests), [])
                self.assertFalse(answers.exists())
                self.assertEqual(self.saved(), before)
        with self.subTest("a symlink"):
            (requests / "w-1.json").symlink_to(self.pending("w-1"))
            self.assertEqual(router.serve_takes(), 1)
            self.assertEqual(os.listdir(requests), [])
            self.assertEqual(self.saved(), before)  # the link went, not what it pointed at
        with self.subTest("a name that is no wake id"):
            (requests / "bad id.json").write_text(json.dumps(whole), encoding="utf-8")
            self.assertEqual(router.serve_takes(), 1)
            self.assertEqual(os.listdir(requests), [])
            self.assertEqual(self.saved(), before)
        self.drain(router)
        self.assertEqual(self.delivered, [])

    def test_a_fault_while_serving_is_answered_and_the_next_request_is_served(self) -> None:
        router = self.taking()
        self.hold(router)
        nonce = self.ask()
        with mock.patch.object(router, "take_held", side_effect=KeyError("accepted_at")):
            self.assertEqual(router.serve_takes(), 1)
        self.assertEqual(
            self.answer(nonce), {"taken": False, "wake_id": "w-1", "code": WR.TAKE_ERROR}
        )
        self.assertIn("held-take-error-KeyError", self.stderr.getvalue())
        again = self.ask()
        self.assertEqual(router.serve_takes(), 1)
        self.assertIs(self.answer(again)["taken"], True)

    def test_a_request_with_a_bad_session_is_answered_and_assigns_nothing(self) -> None:
        router = self.taking()
        before = self.hold(router)
        nonce = self.ask(session="not-a-session")
        router.serve_takes()
        self.assertEqual(
            self.answer(nonce), {"taken": False, "wake_id": "w-1", "code": WR.TAKE_BAD_SESSION}
        )
        self.assertEqual(self.saved(), before)

    def test_a_second_request_for_a_wake_waits_for_the_first(self) -> None:
        router = self.taking()
        self.hold(router)
        first = self.ask()
        requests, _answers = self.folders()
        with self.assertRaises(FileExistsError):
            self.ask(session=SID_A)
        self.assertEqual(WR.read_take_file(requests / "w-1.json")["nonce"], first)
        # A request nobody served is replaced once it is too old to be served.
        later = self.ask(session=SID_A, at=self.clock.now + WR.HELD_TAKE_REQUEST_SECONDS + 1)
        self.assertNotEqual(later, first)
        self.assertEqual(WR.read_take_file(requests / "w-1.json")["session_id"], SID_A)
        self.assertEqual(os.listdir(requests), ["w-1.json"])  # and no half-made file is left

    def test_a_request_is_withdrawn_only_by_the_one_who_left_it(self) -> None:
        router = self.taking()
        self.hold(router)
        nonce = self.ask()
        requests, _answers = self.folders()
        self.assertFalse(WR.withdraw_take(self.takes, "w-1", "0" * 32))
        self.assertTrue((requests / "w-1.json").exists())
        self.assertTrue(WR.withdraw_take(self.takes, "w-1", nonce))
        self.assertFalse((requests / "w-1.json").exists())
        self.assertFalse(WR.withdraw_take(self.takes, "w-1", nonce))
        self.assertEqual(router.serve_takes(), 0)

    def test_a_request_needs_a_router_that_has_run_here_and_makes_no_state(self) -> None:
        empty = Path(self.tmp) / "nobody"
        empty.mkdir()
        missing = Path(self.tmp) / "missing"
        for state in (empty, missing):
            with self.subTest(state=state.name), self.assertRaises(FileNotFoundError):
                WR.request_take(state, self.takes, "w-1", SID_B, self.clock.now)
        self.assertEqual(os.listdir(empty), [])
        self.assertFalse(missing.exists())
        self.assertFalse(self.takes.parent.exists())

    def test_a_request_for_an_id_no_wake_has_is_never_written(self) -> None:
        router = self.taking()
        self.hold(router)
        for wake_id in ("", "../w-1", "a/b", "w 1", "x" * 200, None):
            with self.subTest(wake_id=wake_id), self.assertRaises(ValueError):
                WR.request_take(self.state, self.takes, wake_id, SID_B, self.clock.now)
        for session in ("", "x" * (WR.NAME_CHARS + 1), None, 7):
            with self.subTest(session=session), self.assertRaises(ValueError):
                WR.request_take(self.state, self.takes, "w-1", session, self.clock.now)
        self.assertFalse(self.takes.parent.exists())

    def test_requests_and_answers_are_private_files_in_private_folders(self) -> None:
        router = self.taking()
        self.hold(router)
        nonce = self.ask()
        requests, answers = self.folders()
        self.assertEqual(mode(self.takes.parent), 0o700)  # the folder every seat's is under
        self.assertEqual(mode(self.takes), 0o700)
        self.assertEqual(mode(requests), 0o700)
        self.assertEqual(mode(requests / "w-1.json"), 0o600)
        router.serve_takes()
        self.assertEqual(mode(answers), 0o700)
        self.assertEqual(mode(answers / "w-1.json"), 0o600)
        record = json.loads((answers / "w-1.json").read_text(encoding="utf-8"))
        self.assertEqual(set(record), {"taken", "also", "wake_id", "nonce"})
        self.assertEqual(record["nonce"], nonce)

    def test_one_scan_answers_a_bounded_number_of_requests(self) -> None:
        router = self.taking()
        count = WR.HELD_TAKES_PER_SCAN + 3
        for index in range(count):
            self.hold(router, "w-%02d" % index, topic="subject %02d" % index)
            self.ask("w-%02d" % index)
        self.assertEqual(router.serve_takes(), WR.HELD_TAKES_PER_SCAN)
        self.assertEqual(router.serve_takes(), 3)
        self.assertEqual(router.serve_takes(), 0)
        self.drain(router)
        self.assertEqual(len(self.delivered), count)

    def test_an_answer_nobody_read_is_dropped_once_it_is_old(self) -> None:
        router = self.taking()
        self.hold(router)
        nonce = self.ask()
        router.serve_takes()
        requests, answers = self.folders()
        (requests / "w-1.999.abc.tmp").write_text("{", encoding="utf-8")  # a request never linked
        router.serve_takes()
        self.assertIsNotNone(self.answer(nonce))  # not old yet
        self.clock.now = time.time() + WR.HELD_TAKE_KEEP_SECONDS + 60
        router.serve_takes()
        self.assertEqual(os.listdir(answers), [])
        self.assertEqual(os.listdir(requests), [])

    def test_a_running_router_answers_a_take_and_delivers_the_wake(self) -> None:
        self.hold(self.taking())
        router = self.taking(workers=2)
        router.start()
        self.addCleanup(router.stop)
        nonce = self.ask()
        deadline = time.time() + 10
        while time.time() < deadline and not (self.state / "done" / "w-1.json").exists():
            time.sleep(0.05)
        self.assertEqual(self.answer(nonce), {"taken": True, "wake_id": "w-1", "also": 0})
        receipt = self.done()
        self.assertEqual((receipt["status"], receipt["reason"]), ("delivered", "taken"))
        self.assertEqual(self.delivered, [(SID_B, "w-1")])


class Command(_Held):
    """`simple-chat wake-router held` and `take`, as a chat of the seat runs them."""

    def setUp(self) -> None:
        super().setUp()
        # Where the service finds Claude's state:  `<CLAUDE_WAKE_STATE>/claude-wake`.
        self.state = Path(self.tmp) / "claude-wake"
        self.state.mkdir(mode=0o700)
        self.env = {
            "HOME": self.tmp,
            "AGENT_SEAT": "CLAUDE",
            "CLAUDE_WAKE_STATE": self.tmp,
            "CLAUDE_CODE_SESSION_ID": SID_B,
        }
        self.elsewhere = {**self.env, "CLAUDE_WAKE_STATE": str(Path(self.tmp) / "elsewhere")}
        self.ticks = 0.0

    def held(self, seat: str | None = None, env: dict | None = None):
        out, err = io.StringIO(), io.StringIO()
        status = SVC.held_command(seat, self.env if env is None else env, out, err, now=self.clock)
        return status, (json.loads(out.getvalue()) if out.getvalue() else None), err.getvalue()

    def take(
        self,
        wake_id: str = "w-1",
        *,
        session: str | None = None,
        seat: str | None = None,
        wait: float = 5.0,
        env: dict | None = None,
        each_poll=None,
    ):
        out, err = io.StringIO(), io.StringIO()

        def tick(seconds: float) -> None:
            self.ticks += seconds
            if each_poll is not None:
                each_poll()

        status = SVC.take_command(
            wake_id,
            session,
            seat,
            wait,
            self.env if env is None else env,
            out,
            err,
            now=self.clock,
            sleep=tick,
            clock=lambda: self.ticks,
        )
        return status, (json.loads(out.getvalue()) if out.getvalue() else None), err.getvalue()

    def test_the_state_is_found_as_the_service_finds_it(self) -> None:
        self.assertEqual(SVC.seat_state("CLAUDE", self.env), self.state)
        for seat in SVC.BUILDERS:
            with self.subTest(seat=seat):
                ready = SVC.prepare(seat, SVC.BUILDERS[seat], {"HOME": self.tmp})
                self.assertEqual(SVC.seat_state(seat, {"HOME": self.tmp}), ready.state)

    def test_no_seats_take_folder_is_in_or_around_any_seats_queue_folder(self) -> None:
        home = {"HOME": self.tmp}
        queues = {seat: SVC.seat_state(seat, home) for seat in SVC.BUILDERS}
        takes = {seat: SVC.takes_root(home, seat) for seat in SVC.BUILDERS}
        self.assertEqual(len(set(takes.values())), len(SVC.BUILDERS))  # one each
        for seat, folder in takes.items():
            self.assertEqual(folder.parent, SVC.state_root(home) / WR.HELD_TAKES_FOLDER)
            for other, queue in queues.items():
                with self.subTest(seat=seat, queue=other):
                    self.assertNotEqual(folder, queue)
                    self.assertNotIn(queue, folder.parents)
                    self.assertNotIn(folder, queue.parents)
                    self.assertNotIn(folder.parent, (queue, *queue.parents))

    def test_the_service_gives_each_router_its_seats_take_folder(self) -> None:
        made: dict = {}

        class Recorded(WR.Router):
            def __init__(inner, platform, *args, **kwargs) -> None:  # noqa: N805
                made[platform.seat] = kwargs.get("takes")
                super().__init__(platform, *args, **kwargs)

        home = {"HOME": self.tmp}
        with (
            mock.patch.object(SVC.WR, "Router", Recorded),
            mock.patch.object(SVC.WS.WakeSettings, "load", lambda inner: None),
        ):
            for seat in ("CLAUDE", "MC"):
                ready = SVC.prepare(seat, SVC.BUILDERS[seat], home)
                SVC.build_seat(ready, home, Path(self.tmp) / "config.json", {})
        self.assertEqual(made, {seat: SVC.takes_root(home, seat) for seat in ("CLAUDE", "MC")})

    def test_held_lists_the_seats_held_wakes_as_pointers(self) -> None:
        router = self.taking()
        self.hold(router, sender="CODEX", message_id=7, zulip_link=LINK)
        self.clock.now += 40
        status, answer, err = self.held()
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(set(answer), {"seat", "router_state", "count", "held", "note"})
        self.assertEqual(
            (answer["seat"], answer["router_state"], answer["count"]), ("CLAUDE", "present", 1)
        )
        self.assertEqual(answer["held"], WR.read_held(self.state, self.clock.now))
        self.assertEqual(set(answer["held"][0]), POINTER_KEYS)
        self.assertEqual(answer["held"][0]["age_seconds"], 40)
        self.assertEqual(answer["note"], SVC.HELD_NOTE)

    def test_held_works_while_taking_is_off(self) -> None:
        self.hold(self.router())
        status, answer, _err = self.held()
        self.assertEqual((status, answer["count"]), (0, 1))

    def test_held_where_no_router_has_run_says_so_and_makes_nothing(self) -> None:
        status, answer, err = self.held(env=self.elsewhere)
        self.assertEqual((status, err), (0, ""))
        self.assertEqual((answer["router_state"], answer["count"], answer["held"]), ("absent", 0, []))
        self.assertFalse((Path(self.tmp) / "elsewhere").exists())

    def test_the_seat_is_the_chats_own(self) -> None:
        router = self.taking()
        self.hold(router)
        seatless = {k: v for k, v in self.env.items() if k != "AGENT_SEAT"}
        status, answer, err = self.held(env=seatless)
        self.assertEqual((status, answer), (2, None))
        self.assertIn("no seat is named", err)
        # `--seat` is for an operator, who has no seat of his own in the environment.
        self.assertEqual(self.held("CLAUDE", env=seatless)[0], 0)
        self.assertEqual(self.held("claude", env=seatless)[1]["seat"], "CLAUDE")
        status, answer, err = self.held("NOBODY", env=seatless)
        self.assertEqual((status, answer), (2, None))
        self.assertIn("no wake router", err)
        # A launched session keeps its launcher's seat, whatever it passes.
        launched = {
            **seatless,
            identity.ENV_LAUNCHER: "botfleet",
            identity.ENV_LAUNCH_SEAT: "CLAUDE",
        }
        status, answer, err = self.held("CODEX", env=launched)
        self.assertEqual((status, answer), (2, None))
        self.assertIn("keeps its launcher's seat", err)
        self.assertEqual(self.take(seat="CODEX", env=launched)[0], 2)

    def test_take_asks_the_router_and_prints_its_answer(self) -> None:
        router = self.taking()
        self.hold(router)
        status, answer, err = self.take(each_poll=router.serve_takes)
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(answer, {"seat": "CLAUDE", "wake_id": "w-1", "taken": True, "also": 0})
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_B, "w-1")])  # the chat that ran the command
        self.assertEqual(self.done()["reason"], "taken")

    def test_take_is_for_the_session_named_when_one_is(self) -> None:
        router = self.taking()
        self.hold(router)
        status, _answer, _err = self.take(session=SID_A, each_poll=router.serve_takes)
        self.assertEqual(status, 0)
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_A, "w-1")])

    def test_a_refused_take_exits_1_with_the_routers_code(self) -> None:
        router = self.router()  # taking is off
        before = self.hold(router)
        status, answer, _err = self.take(each_poll=router.serve_takes)
        self.assertEqual(status, 1)
        self.assertEqual(
            answer,
            {"seat": "CLAUDE", "wake_id": "w-1", "taken": False, "code": WR.TAKE_DISABLED},
        )
        self.assertEqual(self.saved(), before)

    def test_take_with_no_router_answering_withdraws_its_request_and_exits_3(self) -> None:
        router = self.taking()
        before = self.hold(router)
        status, answer, _err = self.take(wait=2.0)  # nobody serves
        self.assertEqual((status, answer["taken"], answer["code"]), (3, False, SVC.TAKE_NO_ANSWER))
        self.assertGreaterEqual(self.ticks, 2.0)
        requests, _answers = WR.take_folders(self.takes)
        self.assertEqual(os.listdir(requests), [])
        # The router comes back later:  nothing is left for it to assign.
        self.assertEqual(router.serve_takes(), 0)
        self.assertEqual(self.saved(), before)

    def test_take_whose_request_was_read_and_not_yet_answered_says_so(self) -> None:
        router = self.taking()
        self.hold(router)
        requests, _answers = WR.take_folders(self.takes)

        def read_and_stall() -> None:
            (requests / "w-1.json").unlink(missing_ok=True)

        status, answer, _err = self.take(wait=1.0, each_poll=read_and_stall)
        self.assertEqual((status, answer["code"]), (3, SVC.TAKE_ANSWER_PENDING))

    def test_take_where_no_router_has_run_exits_3_and_makes_nothing(self) -> None:
        status, answer, _err = self.take(env=self.elsewhere)
        self.assertEqual((status, answer["taken"], answer["code"]), (3, False, SVC.TAKE_NO_STATE))
        self.assertFalse((Path(self.tmp) / "elsewhere").exists())
        self.assertFalse(self.takes.parent.exists())
        self.assertEqual(self.ticks, 0.0)

    def test_take_needs_the_chats_session_id(self) -> None:
        router = self.taking()
        self.hold(router)
        nameless = {k: v for k, v in self.env.items() if k != "CLAUDE_CODE_SESSION_ID"}
        status, answer, err = self.take(env=nameless)
        self.assertEqual((status, answer), (2, None))
        self.assertIn("--session", err)
        status, answer, err = self.take(session="not a session id!")
        self.assertEqual((status, answer), (2, None))
        self.assertIn("not a valid session id", err)
        self.assertFalse(self.takes.parent.exists())

    def test_take_while_another_request_for_the_wake_waits_exits_1(self) -> None:
        router = self.taking()
        self.hold(router)
        first = WR.request_take(self.state, self.takes, "w-1", SID_A, self.clock.now)
        status, answer, _err = self.take()
        self.assertEqual((status, answer["code"]), (1, SVC.TAKE_ALREADY_ASKED))
        requests, _answers = WR.take_folders(self.takes)
        self.assertEqual(WR.read_take_file(requests / "w-1.json")["nonce"], first)

    def test_take_of_an_id_that_is_not_one_exits_1_and_writes_nothing(self) -> None:
        router = self.taking()
        self.hold(router)
        status, answer, _err = self.take("../w-1")
        self.assertEqual((status, answer["code"]), (1, WR.TAKE_BAD_WAKE))
        self.assertFalse(self.takes.parent.exists())

    def test_the_command_line_reaches_both_without_reading_a_setting(self) -> None:
        router = self.taking()
        self.hold(router)
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, self.env, clear=True),
            mock.patch.object(SVC.WS, "preflight", side_effect=AssertionError("no knob is read")),
            mock.patch.object(SVC.WR, "serve", side_effect=AssertionError("nothing is served")),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(SVC.main(["held"]), 0)
            listed = json.loads(out.getvalue())
            out.seek(0)
            out.truncate()
            self.assertEqual(SVC.main(["take", "w-1", "--wait", "0"]), 3)
            answer = json.loads(out.getvalue())
        self.assertEqual((listed["seat"], listed["count"]), ("CLAUDE", 1))
        self.assertEqual(answer["code"], SVC.TAKE_NO_ANSWER)


class UpgradeCensus(_Held):
    """The guarded upgrade counts what a queue folder holds, and where a last mile shares the
    folder (Muse Code's parked wakes) it refuses any name it does not know.  So a chat that asks
    for a wake must never add a name there:  one request would stop every later upgrade."""

    def census(self) -> dict:
        # The queue folder as the upgrade reads Muse Code's:  the seat's root and the spool at once.
        return router_upgrade.census({"MC": str(self.state)}, muse_spool_root=str(self.state))

    def test_asking_taking_and_delivering_leave_the_queue_folder_countable(self) -> None:
        router = self.taking()
        self.hold(router)
        before = self.census()
        nonce = WR.request_take(self.state, self.takes, "w-1", SID_B, self.clock.now)
        self.assertEqual(self.census(), before)  # a request that waits is nothing the census sees
        self.assertEqual(router.serve_takes(), 1)
        self.assertIs(WR.read_take_answer(self.takes, "w-1", nonce)["taken"], True)
        taken = self.census()  # assigned, not yet tried:  still a loadable pending wake
        self.assertEqual(taken["pending"]["MC/w-1"]["taken_by"], SID_B)
        router_upgrade.compare(before, taken)
        self.drain(router)
        # Delivered, and the topic is bound to the chat as any delivery binds it:  still countable.
        self.assertEqual(self.census()["receipts"]["MC/w-1"]["reason"], "taken")

    def test_a_take_folder_inside_the_queue_folder_would_stop_the_upgrade(self) -> None:
        # The reason the take folder is the service's own and not the seat's.
        router = self.taking()
        self.hold(router)
        self.census()
        (self.state / WR.HELD_TAKES_FOLDER).mkdir(mode=0o700)
        with self.assertRaises(router_upgrade.UpgradeRefused):
            self.census()


if __name__ == "__main__":
    unittest.main()
