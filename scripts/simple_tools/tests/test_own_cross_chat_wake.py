"""AFC-949:  one chat's explicit lettered tag of a sibling chat of the same seat wakes that chat.

Owner ruling:  "make sure that zulip tags of one's own platform DO wake it".  On Thu, Dec 3, 11:51 AM,
chat XY of CLAUDE posted msg 645874199, whose first line was `[CLAUDE:   XY.1.S  📁 ST → @**Claude** XX]`.
Zulip flagged it `mentioned` for the CLAUDE bot, and no wake reached XX:  the listener dropped every
post by the seat's own bot as `own`.

These tests drive the whole listener route (a Zulip post, the router, the coalescer, the wake worker,
the POST to the one wake router) against the fake Zulip and a fake router, then hand the POSTed body to
the real wake router's parser and picker, so both halves are read together:  the listener sends the
wake once, and the router picks the addressed chat and never the chat that sent it."""

from __future__ import annotations

import secrets
import shutil
import tempfile
from pathlib import Path
from typing import Any
from unittest import mock

from simple_tools import claude_wake as CW
from simple_tools import config as C
from simple_tools import live as L
from simple_tools import wake_router as WR
from simple_tools.tests.harness import write_rc
from simple_tools.tests.test_wake_receipts import MENTION, ReceiptHarness, router_seat
from simple_tools.tests.test_wake_router import NEWEST, OLDER, REGISTRY_URL, FakeRegistry, row

HAIR = "\u200a"
#: The first line of msg 645874199, with the fleet header's hair spaces.
XY_TO_XX = "[CLAUDE:" + HAIR * 3 + "XY.1.S" + HAIR * 2 + "\U0001F4C1" + HAIR + "ST → @**Claude** XX]"
BODY = "\nForward for ST-4692, please pick this up."
XY = "dddddddd-0000-4000-8000-000000000004"
XX = "eeeeeeee-0000-4000-8000-000000000005"


class OwnCrossChatWakeTests(ReceiptHarness):
    def started(self, extra_daemon: str = "") -> Any:
        self.write_config(seats=router_seat("CLAUDE", "Claude"), extra_daemon=extra_daemon)
        daemon = self.daemon(
            env=self.env(**{C.ROUTER_BEARER_ENV: self.router_key, "CLAUDE_ROUTINE_URL": self.url()})
        )
        self.assertTrue(daemon.connect_seat("CLAUDE"), daemon.seats["CLAUDE"].error)
        return daemon

    def run_wakes(self, daemon: Any) -> None:
        """The quiet window ends, the wake is finalized, and the seat's wake worker runs it."""
        self.clock.advance(25)
        daemon.tick()
        daemon.run_jobs("CLAUDE")

    def pick(self, body: dict[str, Any], rows: list[dict]) -> WR.Pick:
        """What the real wake router picks for the POSTed body, with these registry rows live."""
        registry = FakeRegistry(rows)
        # Under /tmp, as the router tests do:  a unix socket path is limited to about 104 bytes.
        state = Path(tempfile.mkdtemp(prefix="wr", dir="/tmp"))
        self.addCleanup(shutil.rmtree, state, True)
        (state / "state").mkdir(mode=0o700)
        platform = WR.Platform(
            seat="CLAUDE",
            platform="claude",
            mention="Claude",
            target_re=CW.SESSION_RE,
            deliver=lambda target, wake, host="": WR.Delivery("completed", "fake", ack="confirmed"),
        )
        env = {
            "HOME": str(state),
            WR.registry_api.URL_ENV: REGISTRY_URL,
            WR.registry_api.KEY_VAR: "registry-" + "0" * 16,
        }
        router = WR.Router(
            platform,
            env,
            {**WR.ROUTER_DEFAULTS, "delivery_enabled": True},
            state / "state",
            lambda: ("k" * 48, ""),
            clock=lambda: 1000.0,
        )
        with mock.patch.object(WR.registry_api, "call", registry):
            return router.pick(WR.wake_from_payload(body, "Claude"))

    def test_the_owners_example_wakes_the_addressed_chat_once_and_never_the_sender(self) -> None:
        daemon = self.started()
        self.routine.script.append(202)
        mid = self.fake.add_message(self.fake.me, "simple-tools", "t", XY_TO_XX + BODY)
        self.pump_until(daemon, lambda: len(self.inbox()) >= 1)
        (item,) = self.inbox()
        self.assertEqual(item["id"], mid)
        self.assertIn("own_cross_chat", item["classes"])
        self.assertIs(item["wake_worthy"], True)
        self.run_wakes(daemon)
        self.assertTrue(self.routine.wait_for(1, timeout=10), "the router was never posted to")
        self.run_wakes(daemon)
        self.assertEqual(len(self.routine.received), 1, "one post makes exactly one wake")
        body = self.routine.received[0].json()
        self.assertEqual((body["message_id"], body["trigger_ids"]), (mid, [mid]))
        self.assertEqual(self.routine.received[0].path, "/wake/CLAUDE")
        wake = WR.wake_from_payload(body, "Claude")
        self.assertEqual((wake.letter, wake.sender_letter), ("XX", "XY"))
        both = [
            row(XY, "XY", "Socratic review", assigned_at=NEWEST),
            row(XX, "XX", "Other work", assigned_at=OLDER),
        ]
        picked = self.pick(body, both)
        self.assertEqual((picked.target.session_id, picked.picked), (XX, "letter"))
        alone = self.pick(body, [row(XY, "XY", "Socratic review", assigned_at=NEWEST)])
        self.assertIsNone(alone.target, "the sender's own chat was picked")
        self.assertEqual(alone.reason, "no-live-session")

    def test_the_senders_own_letter_wakes_nobody(self) -> None:
        daemon = self.started()
        self.routine.script.append(202)
        header = "[CLAUDE: XY.1.S \U0001F4C1ST → @**Claude** XY]"
        self.fake.add_message(self.fake.me, "simple-tools", "t", header + BODY)
        # A peer's mention after it proves the own post was routed (one queue, in order).
        peer = self.fake.add_message("Codex", "simple-tools", "t", MENTION)
        self.pump_until(daemon, lambda: len(self.inbox()) >= 1)
        self.assertEqual([r["id"] for r in self.inbox()], [peer])
        self.run_wakes(daemon)
        self.assertTrue(self.routine.wait_for(1, timeout=10))
        self.assertEqual(self.routine.received[0].json()["trigger_ids"], [peer])

    def test_a_topic_the_loop_guard_holds_drops_the_wake_like_any_other(self) -> None:
        daemon = self.started(extra_daemon="wake_loop_prevention = true")
        key = L.topic_key("simple-tools", "t")
        for n in range(3):
            self.fake.add_message("Codex", "simple-tools", "t", "[CODEX·wake] re=%d done" % n)
        self.pump_until(daemon, lambda: daemon.loopguard.count(key) >= 3)
        mid = self.fake.add_message(self.fake.me, "simple-tools", "t", XY_TO_XX + BODY)
        self.pump_until(daemon, lambda: len(self.inbox()) >= 1)
        self.assertEqual([r["id"] for r in self.inbox()], [mid])
        self.assertEqual(
            [(r["state"], r.get("reason"), r.get("trigger_ids")) for r in self.ledger()],
            [("dropped", "loop_guard", [mid])],
        )
        self.run_wakes(daemon)
        self.assertEqual(self.routine.received, [])

    def test_a_router_seat_with_a_chat_nudge_sends_it_to_the_router_not_the_nudge(self) -> None:
        # CODEX nudges the chat bound to a topic instead of offering a wake.  That chat may be the
        # sender, and only the wake router honours the letter, so one chat's tag of a sibling never
        # takes the nudge.  A peer's mention still does (the control below).
        codex_key = secrets.token_hex(16)
        self.extra_keys.append(("codex-bot@zulip.test", codex_key))
        self.fake.add_bot("codex-bot@zulip.test", "Codex", codex_key)
        write_rc(
            self.secrets_dir / "Codex-zuliprc",
            email="codex-bot@zulip.test",
            key=codex_key,
            site=self.fake.url,
        )
        partition = self.tmp / "partition-codex.toml"
        partition.write_text('[seats]\nCODEX = "mac"\n')
        self.write_config(seats=router_seat("CODEX", "Codex"))
        daemon = self.daemon(
            env=self.env(
                **{
                    C.ROUTER_BEARER_ENV: self.router_key,
                    "CODEX_ROUTINE_URL": self.url("CODEX"),
                    "SIMPLE_TOOLS_PARTITION": str(partition),
                }
            )
        )
        self.assertTrue(daemon.connect_seat("CODEX"), daemon.seats["CODEX"].error)
        self.routine.script.append(202)
        nudges = mock.Mock()
        nudges.enqueue.return_value = True  # a chat is bound to the topic:  a nudge would take it
        header = "[CODEX:" + HAIR * 3 + "XY.1.M" + HAIR * 2 + "\U0001F4C1" + HAIR + "ST → @**Codex** XX]"
        with mock.patch.object(daemon, "chat_queue", return_value=nudges):
            mid = self.fake.add_message("Codex", "simple-tools", "t", header + BODY)
            self.pump_until(daemon, lambda: len(self.inbox("CODEX")) >= 1, seat="CODEX")
            nudges.enqueue.assert_not_called()
            self.fake.add_message("Claude", "simple-tools", "t2", "@**Codex** can you look?")
            self.pump_until(daemon, lambda: nudges.enqueue.called, seat="CODEX")
        self.assertIn("own_cross_chat", self.inbox("CODEX")[0]["classes"])
        self.clock.advance(25)
        daemon.tick()
        daemon.run_jobs("CODEX")
        self.assertTrue(self.routine.wait_for(1, timeout=10), "the router was never posted to")
        self.assertEqual(self.routine.received[0].path, "/wake/CODEX")
        body = self.routine.received[0].json()
        self.assertEqual(body["trigger_ids"], [mid])
        wake = WR.wake_from_payload(body, "Codex")
        self.assertEqual((wake.letter, wake.sender_letter), ("XX", "XY"))

    def test_an_own_edit_that_adds_the_tag_wakes_nobody(self) -> None:
        daemon = self.started()
        self.routine.script.append(202)
        # The peer posts first:  an untagged peer post after the seat's own would be a reply wake to XY.
        peer = self.fake.add_message("Codex", "simple-tools", "t", "hello")
        own = self.fake.add_message(self.fake.me, "simple-tools", "t", "[CLAUDE: XY.1.S \U0001F4C1ST] working")
        daemon.pump("CLAUDE", timeout=0.5)
        daemon.pump("CLAUDE", timeout=0.5)
        self.assertEqual(self.inbox(), [])
        self.fake.edit_content(own, XY_TO_XX + BODY)
        # A peer's edit that tags the seat after it proves the own edit was read (one queue, in order).
        self.fake.edit_content(peer, MENTION)
        self.pump_until(daemon, lambda: len(self.inbox()) >= 1)
        self.assertEqual([(r["id"], r.get("edited")) for r in self.inbox()], [(peer, True)])
        self.run_wakes(daemon)
        self.assertTrue(self.routine.wait_for(1, timeout=10))
        self.assertEqual([r.json()["trigger_ids"] for r in self.routine.received], [[peer]])
