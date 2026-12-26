"""Nothing automatic releases a held wake past the wake window (AFC-1140).

A held wake more than 12 hours past the router's acceptance is released by a person only:  a take,
a person's post that names a chat, or the wake's own tag when a person wrote it.  Inside the
window nothing differs.  The registry is the router tests' fake, and no test reaches a live
chat."""

from __future__ import annotations

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

from simple_tools.tests.test_wake_router import SID_A, SID_B, SID_C, WR, row
from simple_tools.tests.test_wake_router import Base as _RouterBase

TOPIC = "held wake window"  # no word of it is in a chat's title, so the rules route nothing
OTHER = "somewhere else entirely"
START = 1_800_000_000.0
YOUNG = START + 11 * 3600
OLD = START + 13 * 3600
AUTH = WR.REPLY_AUTH_FAILED


class _Window(_RouterBase):
    def setUp(self) -> None:
        super().setUp()
        self.registry.rows = [row(SID_A, "AA", "One"), row(SID_B, "BB", "Two")]
        self.clock.now = START

    def saved(self, wake_id: str) -> dict:
        return json.loads(self.pending(wake_id).read_text(encoding="utf-8"))

    def held(self, router: WR.Router, *ids: str, from_person: bool = False, **over) -> None:
        for wake_id in ids:
            router.accept(self.wake(wake_id, topic=TOPIC, **over), from_person=from_person)
        self.drain(router)
        for wake_id in ids:
            self.assertEqual(self.saved(wake_id)["waiting_code"], WR.HELD_FOR_REVIEW)
        self.assertEqual(self.delivered, [])

    def post(
        self, router: WR.Router, wake_id: str = "p-1", from_person: bool = False, **over
    ) -> None:
        """A later post in the topic that names chat BB, then every held wake's next try."""
        over.setdefault("letter", "BB")
        router.accept(self.wake(wake_id, topic=TOPIC, **over), from_person=from_person)
        self.drain(router)
        self.clock.now += 6 * 3600 if self.clock.now < YOUNG else 86400
        self.drain(router)

    def got(self) -> list[str]:
        return sorted(wake for _, wake in self.delivered)

    def assert_held(self, *ids: str) -> None:
        for wake_id in ids:
            self.assertFalse((self.state / "done" / (wake_id + ".json")).exists(), wake_id)
            saved = self.saved(wake_id)
            self.assertIsNone(saved["pick"], wake_id)
            self.assertEqual(saved["waiting_code"], WR.HELD_FOR_REVIEW)


class WhoReleases(_Window):
    def test_an_agents_tag_still_assigns_a_wake_inside_the_window(self) -> None:
        router = self.router()
        self.held(router, "w-1")
        self.clock.now = START + 3600
        router.accept(self.wake("p-1", topic=TOPIC, letter="BB"))
        self.drain(router)
        self.assertEqual(self.got(), ["p-1", "w-1"])

    def test_an_agents_tag_leaves_an_old_wake_and_takes_the_young_one(self) -> None:
        router = self.router()
        self.held(router, "w-1")
        self.clock.now = OLD
        router.accept(self.wake("w-2", topic=TOPIC))
        self.drain(router)
        self.post(router)
        self.assertEqual(self.got(), ["p-1", "w-2"])
        self.assert_held("w-1")
        self.assertNotIn("assigned_session", self.saved("w-1"))

    def test_a_persons_tag_releases_an_old_wake(self) -> None:
        router = self.router()
        self.held(router, "w-1")
        self.clock.now = OLD
        self.post(router, from_person=True)
        self.assertEqual(self.got(), ["p-1", "w-1"])
        self.assertEqual({sid for sid, _ in self.delivered}, {SID_B})

    def test_a_reply_link_releases_no_old_wake_whoever_wrote_it(self) -> None:
        for from_person in (False, True):
            with self.subTest(from_person=from_person):
                wake_id = "w-%d" % from_person
                (self.state / WR.TOPIC_BINDINGS_FILE).unlink(missing_ok=True)
                router = self.router()
                self.clock.now = START
                self.delivered.clear()
                self.held(router, wake_id)
                self.clock.now = OLD
                post = "p-%d" % from_person
                self.post(router, post, from_person, linked_by="reply")
                self.assertEqual(self.got(), [post])
                self.assert_held(wake_id)

    def test_a_reply_link_still_assigns_a_young_wake(self) -> None:
        router = self.router()
        self.held(router, "w-1")
        self.clock.now = START + 3600
        router.accept(self.wake("p-1", topic=TOPIC, letter="BB", linked_by="reply"))
        self.drain(router)
        self.assertEqual(self.got(), ["p-1", "w-1"])

    def test_a_take_releases_an_old_wake(self) -> None:
        router = self.router(held_take_enabled=True)
        self.held(router, "w-1")
        self.clock.now = OLD
        self.drain(router)
        self.assertEqual(router.take_held("w-1", SID_B), {"taken": True, "also": 0})
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_B, "w-1")])


class NothingAutomatic(_Window):
    def test_a_topic_binding_releases_a_young_wake_and_no_old_one(self) -> None:
        router = self.router()
        self.held(router, "w-1")
        self.clock.now = OLD
        router.accept(self.wake("w-2", topic=TOPIC))
        self.drain(router)
        router._bind_topic(TOPIC, WR.Target(SID_B, "BB", "server", generation=1))
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_B, "w-2")])
        self.assert_held("w-1")

    def test_a_new_chats_title_takes_no_old_wake(self) -> None:
        for from_person in (False, True):
            with self.subTest(from_person=from_person):
                wake_id = "w-%d" % from_person
                self.registry.rows = [row(SID_A, "AA", "One"), row(SID_B, "BB", "Two")]
                self.clock.now = START
                router = self.router()
                self.held(router, wake_id, from_person=from_person)
                self.clock.now = OLD
                self.registry.rows.append(row(SID_C, "CC", "Held wake window"))
                self.drain(router)
                self.assertEqual(self.delivered, [])
                self.assert_held(wake_id)

    def test_a_new_chats_title_still_takes_a_young_wake(self) -> None:
        router = self.router()
        self.held(router, "w-1")
        self.clock.now = YOUNG
        self.registry.rows.append(row(SID_C, "CC", "Held wake window"))
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_C, "w-1")])

    def test_an_agents_own_tag_opens_no_old_wake_and_a_persons_does(self) -> None:
        for from_person, want in ((False, []), (True, [(SID_C, "w-1")])):
            with self.subTest(from_person=from_person):
                self.registry.rows = [row(SID_A, "AA", "One"), row(SID_B, "BB", "Two")]
                self.clock.now = START
                self.delivered.clear()
                self.pending("w-1").unlink(missing_ok=True)
                (self.state / "done" / "w-1.json").unlink(missing_ok=True)
                router = self.router()
                self.held(router, "w-1", from_person=from_person, letter="CC")
                self.clock.now = OLD
                self.registry.rows.append(row(SID_C, "CC", "Three"))
                self.drain(router)
                self.assertEqual(self.delivered, want)

    def test_an_outage_and_a_restart_keep_the_hold(self) -> None:
        router = self.router()
        self.held(router, "w-1")
        self.clock.now = OLD
        rows, self.registry.rows = self.registry.rows, []
        entry = router._entries["w-1"]
        entry["running"] = True
        router._retry_outage(entry, pick=WR.Pick(reason=WR.REGISTRY_UNAVAILABLE))
        self.assertNotEqual(self.saved("w-1")["waiting_code"], WR.HELD_FOR_REVIEW)
        self.registry.rows = [*rows, row(SID_C, "CC", "Held wake window")]
        restarted = self.router()
        restarted.replay()
        self.drain(restarted)
        self.assertEqual(self.delivered, [])
        self.assert_held("w-1")

    def test_an_agents_assignment_lapses_with_the_window(self) -> None:
        # BB is named inside the window while it is on a host with no route, then comes back late.
        away = row(SID_B, "BB", "Two", host="elsewhere")
        router = self.router()
        self.held(router, "w-1")
        router._assign_held(WR._topic_key(TOPIC), SID_B, own_tag=False)
        self.registry.rows = [self.registry.rows[0], away]
        self.clock.now = OLD
        self.registry.rows = [self.registry.rows[0], row(SID_B, "BB", "Two")]
        self.drain(router)
        self.assertEqual(self.delivered, [])
        self.assert_held("w-1")

    def test_a_persons_assignment_waits_for_its_chat_and_infers_no_other(self) -> None:
        router = self.router()
        self.held(router, "w-1")
        self.clock.now = OLD
        router._assign_held(WR._topic_key(TOPIC), SID_B)
        self.registry.rows = [row(SID_A, "AA", "Held wake window")]  # BB is gone
        self.drain(router)
        self.assertEqual(self.delivered, [])
        self.assert_held("w-1")
        self.clock.now += 86400
        self.registry.rows.append(row(SID_B, "BB", "Two"))
        self.drain(router)
        self.assertEqual(self.delivered, [(SID_B, "w-1")])


class SignInHolds(_Window):
    def setUp(self) -> None:
        super().setUp()
        self.registry.rows = [row(SID_A, "AA", "On the Mac", host="mac")]

    def refused(self) -> WR.Delivery:
        return WR.Delivery("failed", "ssh:resume", code=AUTH, note="resume-exit-1")

    def signed_out(self, from_person: bool = False) -> WR.Router:
        self.results = [self.refused()]
        router = self.router(held_take_enabled=True)
        router.accept(self.wake(letter="AA", topic=TOPIC), from_person=from_person)
        self.drain(router)
        self.assertEqual(self.saved("w-1")["held_reason"], WR.HELD_SIGN_IN)
        return router

    def test_a_probe_past_the_window_delivers_nothing_and_the_young_wake_goes(self) -> None:
        router = self.signed_out()
        self.clock.now = OLD
        router.accept(self.wake("w-2", letter="AA", topic=TOPIC))
        self.drain(router)
        self.clock.now += 86400 / 4
        self.drain(router)
        self.assertEqual([w for _, w in self.delivered], ["w-1", "w-2"])
        self.assert_held("w-1")
        saved = self.saved("w-1")
        self.assertNotIn("held_reason", saved)
        self.assertNotIn("sign_in_host", saved)

    def test_a_persons_own_tag_keeps_probing(self) -> None:
        router = self.signed_out(from_person=True)
        self.clock.now = OLD
        self.drain(router)
        self.assertEqual(self.done("w-1")["status"], "delivered")

    def test_a_take_tries_an_old_sign_in_hold_again(self) -> None:
        router = self.signed_out()
        self.clock.now = OLD
        self.assertEqual(router.take_held("w-1", SID_A), {"taken": True, "also": 0})
        self.drain(router)
        self.assertEqual(self.done("w-1")["status"], "delivered")


class Intake(_Window):
    def test_only_the_owners_post_is_a_persons(self) -> None:
        router = self.router()
        server = ThreadingHTTPServer(("127.0.0.1", 0), WR.make_handler(router))
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = "http://127.0.0.1:%d/wake/CLAUDE" % server.server_address[1]
        for wake_id, extra in (("w-1", {"owner": True}), ("w-2", {"owner": False, "is_bot": False})):
            body = {"contract": WR.CONTRACT, "seat": "CLAUDE", "wake_id": wake_id, **extra}
            request = urllib.request.Request(
                url,
                data=json.dumps(body).encode(),
                headers={"Authorization": "Bearer %s" % self.key},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=10) as answer:
                self.assertEqual(answer.status, 202)
        self.assertIs(self.saved("w-1")["from_person"], True)
        self.assertNotIn("from_person", self.saved("w-2"))
        self.assertNotIn("owner", self.saved("w-1")["wake"])
