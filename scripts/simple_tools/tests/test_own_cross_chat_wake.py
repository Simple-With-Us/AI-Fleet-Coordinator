"""AFC-949:  one chat's explicit lettered tag of a sibling chat of the same seat wakes that chat.

Owner ruling:  "make sure that zulip tags of one's own platform DO wake it".  On Thu, Dec 3, 11:51 AM,
chat XY of CLAUDE posted msg 645874199, whose first line was `[CLAUDE:   XY.1.S  📁 ST → @**Claude** XX]`.
Zulip flagged it `mentioned` for the CLAUDE bot, and no wake reached XX:  the listener dropped every
post by the seat's own bot as `own`.

These tests drive the whole listener route (a Zulip post, the router, the coalescer, the wake worker,
the POST to the one wake router) against the fake Zulip and a fake router, then hand the POSTed body to
the real wake router's parser, picker and delivery loop, so both halves are read together:  the
listener sends the wake once, and the router wakes the tagged chat and nobody else, never the chat that
sent it and never a sibling nobody tagged.  The listener does this only with
`daemon.own_cross_chat_wakes` on;  off, which is the default, the post still drops as `own`.

The listener decides with the wake router's own parsers, on the excerpt it sends, and marks the wake
with the sending chat's pair (`sender_letter`);  the router reads the sender from that field alone.  So
a peer's post that opens with the seat's own header is routed exactly as before, and a tag the router
would read differently (a header it cuts short, a pair named only in a quote or code) never wakes.
An own-seat tag also never shares a wake with another post in its topic, in either order."""

from __future__ import annotations

import contextlib
import io
import json
import secrets
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from simple_tools import claude_wake as CW
from simple_tools import config as C
from simple_tools import heldback as HELD
from simple_tools import listener_records as LR
from simple_tools import live as L
from simple_tools import router as R
from simple_tools import wake_router as WR
from simple_tools import wakes as W
from simple_tools.tests.harness import write_rc
from simple_tools.tests.test_wake_receipts import MENTION, ReceiptHarness, router_seat
from simple_tools.tests.test_wake_router import (
    NEWER,
    NEWEST,
    OLDER,
    REGISTRY_URL,
    FakeRegistry,
    issue,
    row,
)

HAIR = " "
#: The listener switch, on.  It is off by default.
ON = "own_cross_chat_wakes = true"
#: XY's compact header with no recipients, as a chat writes it before a tag in the body.
XY_HEADER = "[CLAUDE:" + HAIR * 3 + "XY.1.S" + HAIR * 2 + "\U0001F4C1" + HAIR + "ST]"
#: The first line of msg 645874199, with the fleet header's hair spaces.
XY_TO_XX = "[CLAUDE:" + HAIR * 3 + "XY.1.S" + HAIR * 2 + "\U0001F4C1" + HAIR + "ST → @**Claude** XX]"
BODY = "\nForward for ST-4692, please pick this up."
XY = "dddddddd-0000-4000-8000-000000000004"
XX = "eeeeeeee-0000-4000-8000-000000000005"
ZZ = "ffffffff-0000-4000-8000-000000000006"


def sender() -> dict:
    """XY, the sending chat:  the newest, and it holds the post's issue."""
    return row(XY, "XY", "Socratic review", assigned_at=NEWEST, issues=[issue("ST-4692")])


def sibling() -> dict:
    """ZZ, a live chat nobody tagged, which the issue, the topic or recency would otherwise pick."""
    return row(ZZ, "ZZ", "Socratic t", assigned_at=NEWER, issues=[issue("ST-4692")])


def tagged() -> dict:
    """XX, the chat the post tags:  the oldest, with nothing else to say for it."""
    return row(XX, "XX", "Other work", assigned_at=OLDER)


class OwnCrossChatWakeTests(ReceiptHarness):
    def started(self, extra_daemon: str = ON) -> Any:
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

    def routed(self, content: str) -> dict[str, Any]:
        """Post `content` as the seat's own bot with the switch on, let the listener route it, and
        answer the one body it POSTs to the wake router."""
        daemon = self.started()
        self.routine.script.append(202)
        mid = self.fake.add_message(self.fake.me, "simple-tools", "t", content)
        self.pump_until(daemon, lambda: len(self.inbox()) >= 1)
        (item,) = self.inbox()
        self.assertEqual(item["id"], mid)
        self.assertIn("own_cross_chat", item["classes"])
        self.assertIs(item["wake_worthy"], True)
        self.run_wakes(daemon)
        self.assertTrue(self.routine.wait_for(1, timeout=10), "the router was never posted to")
        self.run_wakes(daemon)
        self.assertEqual(len(self.routine.received), 1, "one post makes exactly one wake")
        self.assertEqual(self.routine.received[0].path, "/wake/CLAUDE")
        body = self.routine.received[0].json()
        self.assertEqual((body["message_id"], body["trigger_ids"]), (mid, [mid]))
        self.assertEqual(body.get("sender_letter"), "XY", "the listener marks the sending chat")
        self.assertRegex(str(body.get("letter") or ""), r"^[A-Z]{2}(\.[1-9][0-9]*)?$", "and binds the pair it tagged")
        self.assertNotEqual(str(body.get("letter"))[:2], "XY")
        return body

    def two_posts(
        self, first: tuple[str, str], second: tuple[str, str], *, extra_daemon: str = ON, wakes: int = 2
    ) -> tuple[list[int], list[dict[str, Any]]]:
        """Two posts in one topic, (sender, content) each, routed and run through one quiet window:
        their message ids, and every body the listener POSTs, oldest trigger first.  `wakes` is how
        many seat-inbox rows the two make."""
        daemon = self.started(extra_daemon=extra_daemon)
        self.routine.script.extend([202, 202])
        ids = [self.fake.add_message(who, "simple-tools", "t", text) for who, text in (first, second)]
        self.pump_until(daemon, lambda: len(self.inbox()) >= wakes)
        daemon.pump("CLAUDE", timeout=0.5)
        self.run_wakes(daemon)
        self.assertTrue(self.routine.wait_for(1, timeout=10), "the router was never posted to")
        self.run_wakes(daemon)
        self.routine.wait_for(wakes, timeout=5)
        bodies = [r.json() for r in self.routine.received]
        return ids, sorted(bodies, key=lambda b: b["trigger_ids"][0])

    def real_router(
        self, deliver: Callable[..., WR.Delivery], clock: Callable[[], float]
    ) -> tuple[WR.Router, Path]:
        """The real wake router for CLAUDE, with its state in a fresh folder."""
        # Under /tmp, as the router tests do:  a unix socket path is limited to about 104 bytes.
        home = Path(tempfile.mkdtemp(prefix="wr", dir="/tmp"))
        self.addCleanup(shutil.rmtree, home, True)
        state = home / "state"
        state.mkdir(mode=0o700)
        platform = WR.Platform(
            seat="CLAUDE",
            platform="claude",
            mention="Claude",
            target_re=CW.SESSION_RE,
            deliver=deliver,
        )
        env = {
            "HOME": str(home),
            WR.registry_api.URL_ENV: REGISTRY_URL,
            WR.registry_api.KEY_VAR: "registry-" + "0" * 16,
        }
        router = WR.Router(
            platform,
            env,
            {**WR.ROUTER_DEFAULTS, "delivery_enabled": True},
            state,
            lambda: ("k" * 48, ""),
            clock=clock,
        )
        return router, state

    def pick(self, body: dict[str, Any], rows: list[dict]) -> WR.Pick:
        """What the real wake router picks for the POSTed body, with these registry rows live."""
        router, _ = self.real_router(
            lambda target, wake, host="": WR.Delivery("completed", "fake", ack="confirmed"),
            lambda: 1000.0,
        )
        with mock.patch.object(WR.registry_api, "call", FakeRegistry(rows)):
            return router.pick(WR.wake_from_payload(body, "Claude"))

    def outcome(self, body: dict[str, Any], rows: list[dict]) -> tuple[list[str], dict[str, Any]]:
        """Every chat the real wake router delivers the POSTed body to, with these registry rows
        live, through every retry until the wake is finished, and the wake's final receipt."""
        delivered: list[str] = []
        now = [1000.0]

        def deliver(target: WR.Target, wake: WR.Wake, host: str = "") -> WR.Delivery:
            delivered.append(target.session_id)
            return WR.Delivery("completed", "fake", ack="confirmed")

        router, state = self.real_router(deliver, lambda: now[0])
        wake = WR.wake_from_payload(body, "Claude")
        quiet = contextlib.redirect_stderr(io.StringIO())  # the router's one line per wake
        with quiet, mock.patch.object(WR.registry_api, "call", FakeRegistry(rows)):
            self.assertEqual(router.accept(wake)[0], 202)
            # More rounds than the wake has attempts, each past the longest backoff.
            for _ in range(int(WR.ROUTER_DEFAULTS["max_attempts"]) + 2):
                while router.run_once():
                    pass
                now[0] += 2000
        receipt = json.loads((state / "done" / (wake.wake_id + ".json")).read_text(encoding="utf-8"))
        return delivered, receipt

    def test_the_owners_example_wakes_the_addressed_chat_once_and_never_the_sender(self) -> None:
        body = self.routed(XY_TO_XX + BODY)
        wake = WR.wake_from_payload(body, "Claude")
        self.assertEqual((wake.letter, wake.sender_letter), ("XX", "XY"))
        live = [sender(), sibling(), tagged()]
        picked = self.pick(body, live)
        self.assertEqual((picked.target.session_id, picked.picked), (XX, "letter"))
        delivered, receipt = self.outcome(body, live)
        self.assertEqual(delivered, [XX], "XX alone is woken, once")
        self.assertEqual((receipt["status"], receipt["picked"]), ("delivered", "letter"))

    def test_a_tag_of_a_gone_chat_wakes_nobody(self) -> None:
        # XX has closed.  XY (the sender) and ZZ (a sibling) are live, and either would otherwise win
        # the issue or recency:  neither is woken, then or on any retry.
        body = self.routed(XY_TO_XX + BODY)
        live = [sender(), sibling()]
        picked = self.pick(body, live)
        self.assertIsNone(picked.target)
        self.assertEqual((picked.reason, picked.retry), (WR.OWN_SEAT_LETTER_NOT_LIVE, True))
        delivered, receipt = self.outcome(body, live)
        self.assertEqual(delivered, [], "a chat nobody tagged was woken")
        self.assertEqual((receipt["status"], receipt["reason"]), ("dead", WR.OWN_SEAT_LETTER_NOT_LIVE))
        self.assertIs(receipt["delivered"], False)

    def test_a_post_that_tags_two_siblings_wakes_the_first_and_records_the_second(self) -> None:
        # AFC-972 (Echo):  one post makes one wake, for its first address (AFC-949).  XZ, the
        # second sibling it tags, is not woken, and that is never silent:  the log, the wake's
        # `started` row and the wakes view all name it.
        xz = "dddddddd-0000-4000-8000-000000000007"
        body = self.routed(XY_HEADER + "\n@**Claude** XX please look\n@**Claude** XZ you too")
        self.assertEqual((body["sender_letter"], body["letter"]), ("XY", "XX"))
        live = [sender(), sibling(), tagged(), row(xz, "XZ", "Other work too", assigned_at=OLDER)]
        delivered, receipt = self.outcome(body, live)
        self.assertEqual(delivered, [XX], "XX alone is woken, and XZ is not")
        self.assertEqual((receipt["status"], receipt["picked"]), ("delivered", "letter"))
        (event,) = self.log_events("wake-own-cross-chat-not-woken")
        self.assertEqual((event["woken"], event["not_woken"]), ("XX", ["XZ"]))
        (started,) = [r for r in self.ledger() if r["state"] == "started"]
        self.assertEqual(started["own_tags_not_woken"], ["XZ"])
        view = LR.wakes_view(self.root, "CLAUDE", now=self.clock.time())
        self.assertEqual(view["own_tags_not_woken"], 1)
        self.assertEqual(view["items"][-1]["own_tags_not_woken"], ["XZ"])

    def test_a_one_sibling_tag_records_no_unwoken_sibling(self) -> None:
        self.routed(XY_TO_XX + BODY)
        self.assertEqual(self.log_events("wake-own-cross-chat-not-woken"), [])
        self.assertTrue(all("own_tags_not_woken" not in r for r in self.ledger()))
        view = LR.wakes_view(self.root, "CLAUDE", now=self.clock.time())
        self.assertNotIn("own_tags_not_woken", view)
        self.assertTrue(all("own_tags_not_woken" not in i for i in view["items"]))

    def assert_no_chat_holds_the_pair(self, text: str, pair: str) -> None:
        body = self.routed(XY_HEADER + "\n" + text)
        wake = WR.wake_from_payload(body, "Claude")
        self.assertEqual((wake.letter, wake.sender_letter), (pair, "XY"))
        live = [sender(), sibling(), tagged()]
        picked = self.pick(body, live)
        self.assertIsNone(picked.target)
        self.assertEqual((picked.reason, picked.letter_live), (WR.OWN_SEAT_LETTER_NOT_LIVE, False))
        delivered, receipt = self.outcome(body, live)
        self.assertEqual(delivered, [], "a chat nobody tagged was woken")
        self.assertEqual((receipt["status"], receipt["reason"]), ("dead", WR.OWN_SEAT_LETTER_NOT_LIVE))

    def test_a_tag_followed_by_ci_wakes_nobody(self) -> None:
        # `CI` reads as a pair, the way the wake router reads it, and no chat holds it.
        self.assert_no_chat_holds_the_pair("@**Claude** CI is green", "CI")

    def test_a_tag_followed_by_pr_wakes_nobody(self) -> None:
        self.assert_no_chat_holds_the_pair("@**Claude** PR is merged", "PR")

    def test_a_tag_past_the_end_of_the_wake_excerpt_wakes_nobody(self) -> None:
        # The router reads a post only as far as the wake's excerpt goes (2,000 characters with its
        # markers).  A tag after that is one the router never reads:  it would pick by the issue,
        # the topic or recency, so the listener does not send it, and the post drops as `own`.
        daemon = self.started()
        self.routine.script.append(202)
        filler = "\nThis line is filler, there to push the tag past the excerpt." * 40
        mid = self.fake.add_message(
            self.fake.me, "simple-tools", "t", XY_HEADER + filler + "\n@**Claude** XX please look"
        )
        # A peer's mention after it proves the own post was routed (one queue, in order).
        peer = self.fake.add_message("Codex", "simple-tools", "t", MENTION)
        self.pump_until(daemon, lambda: len(self.inbox()) >= 1)
        self.assertEqual([r["id"] for r in self.inbox()], [peer])
        (route,) = [e for e in self.log_events("route") if e["id"] == mid]
        self.assertEqual(route["decision"]["drop"], "own")

    def test_a_long_post_whose_tag_the_excerpt_keeps_still_wakes_the_tagged_chat(self) -> None:
        # The header's recipient list opens the excerpt, so a long post still names XX to the router.
        filler = "\nThis line is filler, there to push the post past the excerpt." * 40
        body = self.routed(XY_TO_XX + BODY + filler)
        self.assertIs(body.get("excerpt_truncated"), True)
        wake = WR.wake_from_payload(body, "Claude")
        self.assertEqual((wake.letter, wake.sender_letter), ("XX", "XY"))
        delivered, receipt = self.outcome(body, [sender(), sibling(), tagged()])
        self.assertEqual(delivered, [XX])

    def test_with_the_switch_off_the_owners_example_still_drops_as_own(self) -> None:
        daemon = self.started(extra_daemon="")
        self.assertFalse(daemon.config.own_cross_chat_wakes)
        self.routine.script.append(202)
        mid = self.fake.add_message(self.fake.me, "simple-tools", "t", XY_TO_XX + BODY)
        # A peer's mention after it proves the own post was routed (one queue, in order).
        peer = self.fake.add_message("Codex", "simple-tools", "t", MENTION)
        self.pump_until(daemon, lambda: len(self.inbox()) >= 1)
        self.assertEqual([r["id"] for r in self.inbox()], [peer])
        (route,) = [e for e in self.log_events("route") if e["id"] == mid]
        self.assertEqual(route["decision"]["drop"], "own")
        self.assertNotIn("own_cross_chat", route["classes"])
        self.run_wakes(daemon)
        self.assertTrue(self.routine.wait_for(1, timeout=10))
        self.assertEqual([r.json()["trigger_ids"] for r in self.routine.received], [[peer]])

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
        daemon = self.started(extra_daemon=ON + "\nwake_loop_prevention = true")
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
        self.write_config(seats=router_seat("CODEX", "Codex"), extra_daemon=ON)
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

    # Review of PR #2854 (AFC-949 round 3).

    def assert_own_posts_drop(self, *contents: str) -> None:
        """Each own post drops as `own`:  the listener sends no wake for it, so nobody is picked."""
        daemon = self.started()
        self.routine.script.append(202)
        mids = [self.fake.add_message(self.fake.me, "simple-tools", "t", c) for c in contents]
        # A peer's mention after them proves they were routed (one queue, in order).
        peer = self.fake.add_message("Codex", "simple-tools", "t2", MENTION)
        self.pump_until(daemon, lambda: len(self.inbox()) >= 1)
        self.assertEqual([r["id"] for r in self.inbox()], [peer])
        drops = {e["id"]: e["decision"].get("drop") for e in self.log_events("route")}
        self.assertEqual([drops.get(m) for m in mids], ["own"] * len(mids))
        self.run_wakes(daemon)
        self.assertTrue(self.routine.wait_for(1, timeout=10))
        self.assertEqual([r.json()["trigger_ids"] for r in self.routine.received], [[peer]])

    def test_a_header_the_router_cuts_short_wakes_nobody(self) -> None:
        # Finding 2:  a header whose `]` is not on its first line gave the router no sender, and the
        # router then woke the sender itself (XY:  newest, holding the issue) for a gone XX.  The
        # listener now reads the header the router reads, finds no sender, and sends nothing.
        self.assert_own_posts_drop(
            "[CLAUDE: XY.1.S \U0001F4C1ST → @**Claude** XX\nplease look, see [PR](https://x.test/1)\n"
            "Forward for ST-4692.",
            "[CLAUDE: XY.1.S \U0001F4C1ST\n→ @**Claude** XX] please look ST-4692",
        )

    def test_a_pair_named_only_in_a_quote_or_code_wakes_nobody(self) -> None:
        # Finding 3:  (a) the router reads code and not quotes, so it read ZZ, named only in code;
        # (b) it takes an indented ```quote fence as a quote and read no pair at all.  Both drop.
        self.assert_own_posts_drop(
            "[CLAUDE: XY.1.S \U0001F4C1ST] update\n> @**Claude** XX earlier\nsee `@**Claude** ZZ`\n"
            "@**Claude** XX please look",
            "[CLAUDE: XY.1.S \U0001F4C1ST] @**Claude** heads up\n- item\n  ```quote\n  @**Claude** XX\n"
            "  ```\nST-4692\n",
        )

    def test_a_quote_both_ends_leave_out_still_lets_the_real_tag_wake_exactly_xx(self) -> None:
        body = self.routed(XY_HEADER + " update\n> @**Claude** ZZ earlier\n@**Claude** XX please look")
        delivered, receipt = self.outcome(body, [sender(), sibling(), tagged()])
        self.assertEqual(delivered, [XX])
        self.assertEqual(receipt["picked"], "letter")

    def assert_peer_header_post_as_on_main(self, extra_daemon: str) -> None:
        # A peer's post (the Codex bot) that opens with the woken seat's own header carries no
        # mark, so the router reads no sender from it and picks it exactly as main (0e877bc00) does:
        # with XX gone, the issue's tie goes to the newest holder, XY;  with XX live, XX by letter.
        daemon = self.started(extra_daemon=extra_daemon)
        self.routine.script.append(202)
        content = "[CLAUDE: XY.1.S \U0001F4C1ST] @**Claude** XX please look ST-4692"
        mid = self.fake.add_message("Codex", "simple-tools", "t", content)
        self.pump_until(daemon, lambda: len(self.inbox()) >= 1)
        self.assertNotIn("own_cross_chat", self.inbox()[0]["classes"])
        self.run_wakes(daemon)
        self.assertTrue(self.routine.wait_for(1, timeout=10))
        (body,) = [r.json() for r in self.routine.received]
        self.assertEqual(body["trigger_ids"], [mid])
        self.assertNotIn("sender_letter", body)
        self.assertEqual(WR.wake_from_payload(body, "Claude").sender_letter, "")
        delivered, receipt = self.outcome(body, [sender(), sibling()])
        self.assertEqual((delivered, receipt["reason"]), ([XY], "linear-issue-tie"))
        self.assertEqual(self.outcome(body, [sender(), sibling(), tagged()])[0], [XX])

    def test_a_peer_post_with_the_seats_header_is_routed_as_on_main_with_the_switch_on(self) -> None:
        self.assert_peer_header_post_as_on_main(ON)

    def test_a_peer_post_with_the_seats_header_is_routed_as_on_main_with_the_switch_off(self) -> None:
        self.assert_peer_header_post_as_on_main("")

    def assert_both_wakes_reach_their_own_chats(self, own_first: bool) -> None:
        # Finding 1:  the coalescer merged a peer's ask with an own-seat tag in the same topic and
        # built one wake from the newest trigger, so ZZ never got the peer's ask (or XX lost its
        # tag).  The own-seat tag is now a wake of its own, in either order.
        peer = ("Codex", "@**Claude** ZZ please review ST-4692")
        mine = (self.fake.me, XY_TO_XX + BODY)
        (first_id, second_id), bodies = self.two_posts(*((mine, peer) if own_first else (peer, mine)))
        own_id, peer_id = (first_id, second_id) if own_first else (second_id, first_id)
        self.assertEqual(sorted(b["trigger_ids"] for b in bodies), sorted([[own_id], [peer_id]]))
        by_trigger = {b["trigger_ids"][0]: b for b in bodies}
        self.assertEqual((by_trigger[own_id].get("sender_letter"), by_trigger[own_id].get("letter")), ("XY", "XX"))
        self.assertNotIn("sender_letter", by_trigger[peer_id])
        self.assertNotIn("letter", by_trigger[peer_id], "only a marked wake is bound")
        live = [sender(), sibling(), tagged()]
        self.assertEqual(self.outcome(by_trigger[own_id], live)[0], [XX])
        self.assertEqual(self.outcome(by_trigger[peer_id], live)[0], [ZZ])
        # With XX gone, the own-seat tag wakes nobody, and the peer's ask still reaches ZZ.
        self.assertEqual(self.outcome(by_trigger[own_id], [sender(), sibling()])[0], [])
        self.assertEqual(self.outcome(by_trigger[peer_id], [sender(), sibling()])[0], [ZZ])

    def test_a_peers_ask_then_an_own_seat_tag_are_two_wakes(self) -> None:
        self.assert_both_wakes_reach_their_own_chats(own_first=False)

    def test_an_own_seat_tag_then_a_peers_ask_are_two_wakes(self) -> None:
        self.assert_both_wakes_reach_their_own_chats(own_first=True)

    def test_an_own_seat_tag_is_never_sent_unmarked(self) -> None:
        # The router reads the sender only from the mark, so an own post sent without it would be
        # picked like a peer's post and could wake XY.  The listener checks the very body it sends:
        # here the switch went off after the post was routed, and the wake fails instead.
        daemon = self.started()
        self.routine.script.append(202)
        mid = self.fake.add_message(self.fake.me, "simple-tools", "t", XY_TO_XX + BODY)
        self.pump_until(daemon, lambda: len(self.inbox()) >= 1)
        daemon.config.own_cross_chat_wakes = False
        self.run_wakes(daemon)
        self.assertEqual(self.routine.received, [])
        failed = [r for r in self.ledger() if r["state"] == "failed"]
        self.assertEqual([(r["trigger_ids"], r["reason"]) for r in failed], [([mid], "own-cross-chat-off")])

    def test_a_pair_named_only_in_code_the_router_reads_as_code_wakes_nobody(self) -> None:
        # Second review, finding 2:  an indented fence and a double-backtick span are code to the
        # router's `uncoded` and were not to the listener's own check, so XX, named only there, was
        # marked, and the router's first address form, which reads code, woke XX.  Both drop.
        see = "[CLAUDE: XY.1.S \U0001F4C1ST] @**Claude** see the example ST-4692:\n"
        self.assert_own_posts_drop(
            see + "- item\n  ```\n  @**Claude** XX please\n  ```\n",
            see + "use ``@**Claude** XX`` to address one\n",
        )

    def caught_up(self) -> tuple[Any, int, W.Pending, int]:
        """The seat's own-seat tag, woken once, then rebuilt as a catch-up wake the way _catch_up
        rebuilds a held one (from its seat-inbox row):  the daemon, the message id, the catch-up,
        and how many bodies had been POSTed before it.  A catch-up starts only when nothing of the
        seat waits in the coalescer, so nothing does here."""
        daemon = self.started()
        self.routine.script.extend([202, 202, 202])
        mine = self.fake.add_message(self.fake.me, "simple-tools", "t", XY_TO_XX + BODY)
        self.pump_until(daemon, lambda: len(self.inbox()) >= 1)
        self.run_wakes(daemon)
        self.assertTrue(self.routine.wait_for(1, timeout=10))
        self.run_wakes(daemon)
        self.assertEqual(daemon.coalescer.pending, {})
        caught = daemon._catch_up_pending(
            daemon.seats["CLAUDE"], {"message_id": mine}, {}, self.clock.time()
        )
        self.assertTrue(caught.own_cross_chat)
        self.assertNotEqual(caught.slot, ("CLAUDE", caught.key), "a slot of its own")
        return daemon, mine, caught, len(self.routine.received)

    def assert_a_peers_ask_keeps_apart(self, daemon: Any, mine: int, caught: W.Pending, sent: int) -> None:
        """With the caught-up wake back in the coalescer, a peer's ask in the same topic makes a
        wake of its own:  each body has its own trigger, and each reaches its own chat."""
        peer = self.fake.add_message("Codex", "simple-tools", "t", "@**Claude** ZZ please review ST-4692")
        self.pump_until(daemon, lambda: len(self.inbox()) >= 2)
        (restored,) = [p for p in daemon.coalescer.pending.values() if p.wake_id == caught.wake_id]
        self.assertEqual(restored.trigger_ids, [mine])
        self.run_wakes(daemon)
        self.assertTrue(self.routine.wait_for(sent + 2, timeout=10), "two wakes")
        bodies = {b["trigger_ids"][0]: b for b in (r.json() for r in self.routine.received[sent:])}
        self.assertEqual(sorted(bodies), sorted([mine, peer]))
        self.assertEqual(bodies[mine]["trigger_ids"], [mine])
        self.assertEqual(bodies[peer]["trigger_ids"], [peer])
        self.assertEqual((bodies[mine].get("sender_letter"), bodies[mine].get("letter")), ("XY", "XX"))
        self.assertNotIn("sender_letter", bodies[peer])
        self.assertNotIn("letter", bodies[peer], "only a marked wake is bound")
        live = [sender(), sibling(), tagged()]
        self.assertEqual(self.outcome(bodies[mine], live)[0], [XX])
        self.assertEqual(self.outcome(bodies[peer], live)[0], [ZZ])

    def test_a_caught_up_own_seat_tag_keeps_its_own_wake_beside_a_peers_ask(self) -> None:
        # Second review, finding 3:  a catch-up wake (_catch_up_pending) was built with its message
        # id alone and lost the class, so the worker's drain re-arm, or crash recovery from its
        # `queued` row, put it in the topic's shared slot.  A peer's ask then merged into it, the
        # wake was built from the peer's post, ZZ was woken and XX never was.  In production order
        # (the catch-up is re-armed, then the peer posts), the catch-up now keeps a slot of its own
        # and both wakes reach their own chats.  This is the drain re-arm, which re-offers the
        # same pending (finalize, then tick).
        daemon, mine, caught, sent = self.caught_up()
        daemon.coalescer.restore(caught)
        self.assert_a_peers_ask_keeps_apart(daemon, mine, caught, sent)

    def test_a_caught_up_own_seat_tag_keeps_its_own_wake_through_crash_recovery(self) -> None:
        # The same, through crash recovery:  _catch_up writes the catch-up's `queued` row before
        # finalize, and a restart rebuilds the wake from that row alone (_recover_ledgers, through
        # the ledger's recover and Pending.from_view).
        daemon, mine, caught, sent = self.caught_up()
        runner = daemon.seats["CLAUDE"]
        runner.ledger.append(caught.row("queued", self.clock.time()))
        daemon._recover_ledgers()
        (restored,) = daemon.coalescer.pending.values()
        self.assertIsNot(restored, caught)
        self.assertEqual(restored.wake_id, caught.wake_id)
        self.assertTrue(restored.own_cross_chat)
        self.assertEqual(restored.slot, caught.slot)
        self.assert_a_peers_ask_keeps_apart(daemon, mine, caught, sent)

    def test_a_catch_up_reads_the_class_from_the_held_wake_or_the_seat_inbox(self) -> None:
        # _catch_up_pending's source is the held wake's ledger row when there is one, else the
        # message's seat-inbox row, and it takes the class from that source alone.  An own-seat
        # tag's wake has that one trigger and never merges, so its row carries the flag.
        daemon = self.started()
        mine = self.fake.add_message(self.fake.me, "simple-tools", "t", XY_TO_XX + BODY)
        peer = self.fake.add_message("Codex", "simple-tools", "t2", MENTION)
        self.pump_until(daemon, lambda: len(self.inbox()) >= 2)
        runner = daemon.seats["CLAUDE"]
        now = self.clock.time()

        def caught(message_id: int, views: dict[str, dict[str, Any]]) -> bool:
            record = {"message_id": message_id, "wake_ids": list(views)}
            return daemon._catch_up_pending(runner, record, views, now).own_cross_chat

        held = {"channel": "simple-tools", "topic": "t", "type": "stream"}
        self.assertTrue(caught(mine, {"w-own": {**held, "trigger_ids": [mine], "own_cross_chat": True}}))
        self.assertFalse(caught(peer, {"w-peer": {**held, "trigger_ids": [peer]}}))
        self.assertTrue(caught(mine, {}), "the seat-inbox row's class")
        self.assertFalse(caught(peer, {}))

    def held_peer_then_own(self, daemon: Any) -> tuple[int, int]:
        """A peer's ask, then an own-seat tag for XX, each held back by a budget as finalize would
        (`_hold`), so the own-seat tag is the newest record, every catch-up's first pick:  the
        peer's message id and the own-seat tag's."""
        runner = daemon.seats["CLAUDE"]
        ids = []
        for who, topic, text in (
            ("Codex", "t2", "@**Claude** ZZ please review ST-4692"),
            (self.fake.me, "t", XY_TO_XX + BODY),
        ):
            ids.append(self.fake.add_message(who, "simple-tools", topic, text))
            self.pump_until(daemon, lambda n=len(ids): len(self.inbox()) >= n)
            (pending,) = daemon.coalescer.pending.values()
            daemon.coalescer.pending.clear()
            daemon._hold(runner, pending, "wakes_per_hour", self.clock.time())
        held = {r["message_id"] for r in HELD.load(runner.paths)["records"]}
        self.assertEqual(held, set(ids))
        return ids[0], ids[1]

    def catch_up_round(self, daemon: Any) -> None:
        """One catch-up round, as the daemon runs it:  the held-back upkeep starts a catch-up when
        one is due (15 minutes after the last one surfaced nothing), and the seat's worker runs it."""
        self.clock.advance(HELD.CATCH_UP_FIRST_WAIT + 1)
        daemon.held_tick(daemon.seats["CLAUDE"], self.clock.time())
        daemon.run_jobs("CLAUDE")

    def no_primary(self, daemon: Any) -> dict[int, Any]:
        return {
            r["message_id"]: r.get("no_primary")
            for r in HELD.load(daemon.seats["CLAUDE"].paths)["records"]
        }

    def test_a_held_own_seat_tag_the_router_never_delivers_is_caught_up_once(self) -> None:
        # Final review:  nothing retired a held own-seat tag whose tagged chat is closed.  The router
        # waits for XX and ends dead (`own-seat-letter-not-live`), so its catch-up surfaced nothing,
        # the record stayed every catch-up's first pick, and the same tag was sent again each
        # round while the peer's ask behind it never surfaced until the tag expired.  It is now a
        # catch-up trigger once:  the router owns its retries from its 202.
        daemon = self.started()
        runner = daemon.seats["CLAUDE"]
        peer, mine = self.held_peer_then_own(daemon)
        self.routine.script.extend([202, 202])
        self.catch_up_round(daemon)
        self.assertTrue(self.routine.wait_for(1, timeout=10))
        first = self.routine.received[0].json()
        self.assertEqual((first["trigger_ids"], first.get("sender_letter"), first.get("letter")), ([mine], "XY", "XX"))
        self.assertEqual(self.outcome(first, [sender(), sibling()])[0], [], "XX is closed:  nobody")
        self.assertEqual(self.no_primary(daemon), {peer: None, mine: "own_cross_chat_sent"})
        # The router's dead receipt is read on its own schedule;  it surfaces nothing.
        self.answer(
            first["wake_id"],
            self.receipt(first["wake_id"], status="dead", reason=WR.OWN_SEAT_LETTER_NOT_LIVE, delivered=False),
        )
        self.pass_at(daemon, 31)
        self.assertEqual([r["state"] for r in self.outcomes()], ["undelivered"])
        self.assertEqual(set(self.no_primary(daemon)), {peer, mine})
        # The next catch-up is the peer's ask, and its delivered receipt surfaces it.
        self.catch_up_round(daemon)
        self.assertTrue(self.routine.wait_for(2, timeout=10), "the peer's ask was never caught up")
        second = self.routine.received[1].json()
        self.assertEqual(second["trigger_ids"], [peer])
        self.assertNotIn("sender_letter", second)
        self.assertNotIn("letter", second)
        self.answer(second["wake_id"], self.receipt(second["wake_id"]))
        self.pass_at(daemon, 31)
        self.assertNotIn(peer, self.no_primary(daemon), "the peer's ask surfaced")
        self.assertEqual(len(self.routine.received), 2, "the own-seat tag was sent once")
        catch_ups = [e["message_id"] for e in self.log_events("catch-up")]
        self.assertEqual(catch_ups, [mine, peer])
        self.assertIs(runner.ledger.wakes()[first["wake_id"]].get("own_cross_chat"), True)

    def test_a_held_own_seat_tag_of_a_seat_moved_off_the_router_is_dropped_once(self) -> None:
        # Final review:  a catch-up keeps the class (round 4), so a seat moved off the router since
        # the tag was held drops it in finalize (`own_cross_chat_unrouted`), which did not mark the
        # record.  It stayed every catch-up's first pick, was dropped and told to the owner each
        # round, and the peer's ask behind it never surfaced.  It is now dropped once.
        daemon = self.started()
        runner = daemon.seats["CLAUDE"]
        peer, mine = self.held_peer_then_own(daemon)
        runner.cfg.routine.key_env = "OTHER_ROUTINE_KEY"
        daemon.env["OTHER_ROUTINE_KEY"] = "k" * 40
        self.assertFalse(C.routes_to_router(runner.cfg.routine))
        self.routine.script.append(202)
        self.catch_up_round(daemon)
        self.assertEqual(self.routine.received, [])
        dropped = [r for r in self.ledger() if r["state"] == "dropped"]
        self.assertEqual([(r["trigger_ids"], r["reason"]) for r in dropped], [([mine], "own_cross_chat_unrouted")])
        self.assertEqual(self.no_primary(daemon), {peer: None, mine: "own_cross_chat_unrouted"})
        self.catch_up_round(daemon)
        self.assertTrue(self.routine.wait_for(1, timeout=10), "the peer's ask was never caught up")
        self.assertEqual([r.json()["trigger_ids"] for r in self.routine.received], [[peer]])
        self.assertNotIn(peer, self.no_primary(daemon), "the peer's ask surfaced")
        dropped = [r for r in self.ledger() if r["state"] == "dropped"]
        self.assertEqual(len(dropped), 1, "the own-seat tag was dropped once")
        self.assertEqual([e["message_id"] for e in self.log_events("catch-up")], [mine, peer])

    def test_a_fault_while_marking_fails_the_wake_closed_and_the_worker_runs_on(self) -> None:
        # Hardening:  the worker's run_jobs has only try/finally, so a raise while marking an own
        # post would end the worker thread.  The wake fails closed instead (`own-cross-chat-error`,
        # nothing sent), and the next wake still runs.
        daemon = self.started()
        self.routine.script.append(202)
        mine = self.fake.add_message(self.fake.me, "simple-tools", "t", XY_TO_XX + BODY)
        self.pump_until(daemon, lambda: len(self.inbox()) >= 1)
        self.clock.advance(5)  # the own-seat tag's wake is due first
        peer = self.fake.add_message("Codex", "simple-tools", "t2", MENTION)
        self.pump_until(daemon, lambda: len(self.inbox()) >= 2)
        with mock.patch.object(R, "own_cross_chat_tag", side_effect=RuntimeError("boom")):
            self.run_wakes(daemon)
        self.assertTrue(self.routine.wait_for(1, timeout=10), "the next wake still ran")
        self.assertEqual([r.json()["trigger_ids"] for r in self.routine.received], [[peer]])
        failed = [r for r in self.ledger() if r["state"] == "failed"]
        self.assertEqual([(r["trigger_ids"], r["reason"]) for r in failed], [([mine], "own-cross-chat-error")])
        self.assertEqual([e.get("error") for e in self.log_events("wake-own-cross-chat-error")], ["RuntimeError"])
