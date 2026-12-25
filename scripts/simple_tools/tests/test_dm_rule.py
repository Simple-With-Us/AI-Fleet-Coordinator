"""The DM rule and the Side-Chats route (owner decision, Oct 22 2026).

Covers the plan's five cases:

  (f)   an ambiguous wake opens exactly one clarifying DM;  a clean wake opens none
  (f2)  a seat-initiated DM is refused and audited
  (f3)  a seat-to-seat message lands in Side-Chats and no DM is created
  (f4)  a seat's ping to Jay goes to Pending-for-Jay in Side-Chats, and no DM is created
  (f5)  an unanswered clarifying DM drops the wake, logs it, and a late reply does not revive it

The rule is one module (dm_policy.py) so the stdio tools, the CLI and the hosted Worker all enforce
the same thing;  these tests exercise the rule itself plus the clarifying queue, and the transport
tests live in test_mcp_stdio.py.
"""

from __future__ import annotations

import inspect
import json
import os
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest import mock

from simple_tools import clarify
from simple_tools import dm_policy as DMP
from simple_tools import identity_log as AUDIT
from simple_tools import zulip as Z
from simple_tools.mcp import tools as T


class FakeZulip:
    """Just enough client to see what a post became."""

    def __init__(self) -> None:
        self.posts: list[dict[str, Any]] = []

    def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        self.posts.append({"path": path, **body})
        return {"id": 1000 + len(self.posts)}


def bot(user_id: int, name: str = "Bot") -> dict[str, Any]:
    return {"user_id": user_id, "full_name": name, "is_bot": True}


def human(user_id: int, name: str = "Human") -> dict[str, Any]:
    return {"user_id": user_id, "full_name": name, "is_bot": False}


# Obviously nobody's Zulip id, for fixtures that need a sender on a private message and no more.
# Never the production Operator id:  a committed test fixture should not carry a real identity.
SYNTHETIC_OPERATOR_ID = 999_000_001
# A synthetic key long enough to have a first-eight and a last-four, so a masked
# preview has something to show.
SYNTHETIC_KEY = "abcdefgh" + "x" * 20 + "wxyz"


class ClarifyingWakeTests(unittest.TestCase):
    """(f)  an ambiguous wake asks exactly one question;  a clean one asks nothing."""

    def test_a_clean_wake_opens_no_dm(self) -> None:
        self.assertFalse(DMP.needs_clarification(["CODEX"]))
        self.assertFalse(DMP.needs_clarification(["codex"]))  # one seat, any spelling

    def test_an_ambiguous_wake_needs_one_question(self) -> None:
        for candidates in (["CLAUDE", "MM"], [], ["CLAUDE", "MM", "CODEX"]):
            with self.subTest(candidates=candidates):
                self.assertTrue(DMP.needs_clarification(candidates))
        self.assertIn("CODEX", DMP.clarifying_question(["CLAUDE", "CODEX"]))

    def test_one_question_per_message_even_when_asked_again(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = str(tmp)
            clarify.ask(root, message_id=42, sender_user_id=7, sender="Jay", now=100.0,
                        timeout_seconds=1800.0, question=DMP.clarifying_question(["CLAUDE", "MM"]))
            clarify.ask(root, message_id=42, sender_user_id=7, sender="Jay", now=110.0,
                        timeout_seconds=1800.0, question=DMP.clarifying_question(["CLAUDE", "MM"]))
            entries = clarify.pending_entries(root)
            self.assertEqual(len(entries), 1, "one entry, so at most one DM was opened")
            self.assertEqual(entries[0]["message_id"], 42)
            self.assertEqual(entries[0]["deadline"], 1910.0, "the second ask replaces the entry, not adds one")


class SeatDmRefusedTests(unittest.TestCase):
    """(f2)  a seat-initiated DM is refused and audited."""

    def test_a_seat_may_not_open_a_dm_to_a_seat(self) -> None:
        with self.assertRaises(DMP.DmRefused) as caught:
            DMP.check_new_dm({}, identity="CLAUDE", recipients=[bot(7)])
        self.assertEqual(caught.exception.reason, "seat")
        self.assertIn("Side-Chats", str(caught.exception))
        self.assertIn(str(DMP.SIDE_CHATS_STREAM_ID), str(caught.exception))

    def test_a_seat_may_not_open_a_dm_to_jay(self) -> None:
        with self.assertRaises(DMP.DmRefused) as caught:
            DMP.check_new_dm({}, identity="CODEX", recipients=[human(12)], owner_user_id=12)
        self.assertEqual(caught.exception.reason, "owner")
        self.assertIn(DMP.PENDING_FOR_JAY_TOPIC, str(caught.exception))

    def test_the_refusal_is_audited_with_ids_and_no_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            written = DMP.audit_refusal(
                {"SIMPLE_TOOLS_STATE_DIR": tmp}, None, transport="stdio", identity="CLAUDE",
                recipients=[bot(7)], reason="seat", message="this seat may not open a new direct message",
                authenticated_seat="GROK-WEB",
            )
            self.assertTrue(written)
            row = json.loads((Path(tmp) / "logs" / "identity.jsonl").read_text().strip())
            self.assertEqual(row["tool"], "zulip_dm_send")
            self.assertEqual(row["outcome"], "dm_refused:seat")
            self.assertEqual(row["identity"], "CLAUDE")
            self.assertEqual(row["transport"], "stdio")
            # A grant for one seat may act as another, so the row keeps the seat that authenticated
            # the call next to the identity it claimed:  the rendered error carries both as well.
            self.assertEqual(row["seat"], "GROK-WEB")
            self.assertEqual(row["identity"], "CLAUDE", "the acting identity is kept separately")

    def test_a_credential_shaped_seat_label_is_never_written_to_the_log(self) -> None:
        # The seat is caller-supplied text and this row is durable, so a credential hidden in a
        # seat label must not survive into a file an admin reads -- not even in part.
        for label in (
            "ghp_" + "a" * 36,
            # Built at runtime from a 4-char fragment, so no realistic credential literal is
            # committed; the value is still 32 mixed-case letters and digits, which is what the
            # scanner flags as Zulip-shaped.
            "0aB1" * 8,
        ):
            with tempfile.TemporaryDirectory() as tmp:
                self.assertTrue(
                    DMP.audit_refusal(
                        {"SIMPLE_TOOLS_STATE_DIR": tmp}, None, transport="stdio", identity="CLAUDE",
                        recipients=[bot(7)], reason="seat", message="refused", authenticated_seat=label,
                    )
                )
                written = (Path(tmp) / "logs" / "identity.jsonl").read_text()
                self.assertNotIn(label, written)
                row = json.loads(written.strip())
                self.assertIsNone(row["seat"], "the seat is withheld, the row is still written")
                self.assertEqual(row["outcome"], "dm_refused:seat", "the refusal is still audited")

    def test_a_real_seat_label_is_still_written(self) -> None:
        # Withholding is narrow:  an ordinary seat name (and a short dashed one) survives.
        for label in ("GROK-WEB", "OPERATOR", "CURSOR-WEB-2"):
            self.assertEqual(AUDIT.scanned_text(label), label)

    def test_a_reply_inside_a_dm_operator_opened_is_allowed(self) -> None:
        # Nothing to refuse:  the conversation is Operator's and the seat is answering in it.
        DMP.check_new_dm({}, identity="CLAUDE", recipients=[bot(SYNTHETIC_OPERATOR_ID)],
                         operator_opened=True)

    def test_operator_may_open_only_its_status_message(self) -> None:
        # The Operator asks nobody a clarifying question (owner ruling, Nov 10, 2026):  the status
        # message is the one DM it may open, and the question allowance is gone.
        DMP.check_new_dm({}, identity=DMP.OPERATOR_SEAT, recipients=[human(12)],
                         status=True, owner_user_id=12)
        with self.assertRaises(DMP.DmRefused) as caught:
            DMP.check_new_dm({}, identity=DMP.OPERATOR_SEAT, recipients=[human(12)], owner_user_id=12)
        self.assertEqual(caught.exception.reason, "operator_not_status")
        self.assertNotIn("clarifying", str(caught.exception))
        self.assertFalse(hasattr(DMP, "clarifying_exempt"))
        # No new spelling of the allowance either:  the parameter set is pinned.
        self.assertEqual(
            set(inspect.signature(DMP.check_new_dm).parameters),
            {"env", "identity", "recipients", "operator_opened", "owner_user_id", "status"},
        )
        with self.assertRaises(TypeError):
            DMP.check_new_dm({}, identity=DMP.OPERATOR_SEAT, recipients=[human(12)],
                             clarifying=True, owner_user_id=12)  # type: ignore[call-arg]

    def test_no_guidance_offers_a_clarifying_question(self) -> None:
        for kind in ("owner", "seat", "people"):
            with self.subTest(kind=kind):
                self.assertNotIn("clarifying", DMP.guidance_for(kind))

    def test_the_block_defaults_on_and_one_flag_turns_it_off(self) -> None:
        self.assertTrue(DMP.rule_enabled({}))
        self.assertTrue(DMP.rule_enabled({"SIMPLE_TOOLS_DM_RULE": "on"}))
        for off in ("off", "0", "false", "no", "NONE", " disabled "):
            with self.subTest(off=off):
                self.assertFalse(DMP.rule_enabled({"SIMPLE_TOOLS_DM_RULE": off}))
        # And with the block off, an ordinary seat DM is allowed again.
        DMP.check_new_dm({"SIMPLE_TOOLS_DM_RULE": "off"}, identity="CLAUDE", recipients=[human(12)])


class SideChatsTests(unittest.TestCase):
    """(f3) and (f4):  bot-to-seat and seat-to-Jay land in Side-Chats, never in a DM."""

    def test_a_seat_to_seat_message_lands_in_side_chats_and_no_dm(self) -> None:
        client = FakeZulip()
        participants = ["CLAUDE", "CODEX"]
        topic = DMP.side_chats_topic(participants)
        message_id = DMP.side_chats_post(client, topic=topic, content="[CLAUDE] handing this to CODEX")
        self.assertEqual(message_id, 1001)
        self.assertEqual(len(client.posts), 1, "exactly one post, and it is not a DM")
        post = client.posts[0]
        self.assertEqual(post["type"], "stream", "never type=direct")
        self.assertEqual(post["to"], str(DMP.SIDE_CHATS_STREAM_ID), "keyed on the stream id")
        self.assertEqual(post["topic"], "CLAUDE <-> CODEX")
        # The topic names only the participants:  nobody else is in it.
        for name in ("MM", "Jay", "ECHO"):
            self.assertNotIn(name, post["topic"])

    def test_a_seat_ping_to_jay_goes_to_pending_for_jay_in_side_chats(self) -> None:
        client = FakeZulip()
        DMP.side_chats_post(client, topic=DMP.pending_for_jay_topic(),
                            content="[CLAUDE] AFC-1 needs Jay")
        post = client.posts[0]
        self.assertEqual(post["type"], "stream")
        self.assertEqual(post["to"], str(DMP.SIDE_CHATS_STREAM_ID))
        self.assertEqual(post["topic"], DMP.PENDING_FOR_JAY_TOPIC)
        self.assertEqual(len(client.posts), 1, "no DM was created alongside the post")

    def test_the_topic_is_built_from_seat_tags_only(self) -> None:
        self.assertEqual(DMP.side_chats_topic(["coDEX", "CLAUDE", "CODEX"]), "CLAUDE <-> CODEX")
        self.assertEqual(DMP.side_chats_topic([]), DMP.SIDE_CHATS_NAME)


class TimeoutDropTests(unittest.TestCase):
    """(f5)  an unanswered clarifying DM drops the wake;  a late reply does not revive it."""

    def test_the_timeout_defaults_to_thirty_minutes_and_is_configurable(self) -> None:
        self.assertEqual(DMP.clarify_timeout_seconds({}), 30 * 60.0)
        self.assertEqual(DMP.clarify_timeout_seconds({"SIMPLE_TOOLS_DM_CLARIFY_TIMEOUT_MINUTES": "5"}), 300.0)
        self.assertEqual(DMP.clarify_timeout_seconds({"SIMPLE_TOOLS_DM_CLARIFY_TIMEOUT_MINUTES": "junk"}), 1800.0)

    def test_an_unanswered_question_drops_the_wake_and_logs_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = str(tmp)
            clarify.ask(root, message_id=4242, sender_user_id=7, sender="Jay", now=1000.0,
                        timeout_seconds=1800.0, question=DMP.clarifying_question(["CLAUDE", "MM"]))
            self.assertEqual(clarify.expire(root, now=2000.0), [], "not due yet")
            dropped = clarify.expire(root, now=3000.0)
            self.assertEqual(len(dropped), 1)
            row = dropped[0]
            self.assertEqual(row["message_id"], 4242)
            self.assertEqual(row["sender"], "Jay")
            self.assertEqual(row["reason"], clarify.REASON_NO_REPLY)

            logged: list[tuple[str, dict[str, Any]]] = []
            clarify.log_dropped(lambda event, **fields: logged.append((event, fields)), row)
            self.assertEqual(logged[0][0], "wake_dropped")
            fields = logged[0][1]
            self.assertEqual(fields["message_id"], 4242)
            self.assertEqual(fields["sender"], "Jay")
            self.assertEqual(fields["reason"], "no_reply")
            self.assertEqual(clarify.pending_entries(root), [], "nothing is still pending")

    def test_a_late_reply_does_not_revive_a_dropped_wake(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = str(tmp)
            clarify.ask(root, message_id=9, sender_user_id=7, sender="Jay", now=0.0, timeout_seconds=60.0)
            clarify.expire(root, now=120.0)
            self.assertEqual(clarify.answer(root, message_id=9, seat="CODEX", now=130.0), "ignored")
            self.assertEqual(clarify.pending_entries(root), [])
            self.assertEqual(clarify.due(root, now=10_000.0), [], "a dropped entry is never due again")

    def test_a_reply_inside_the_timeout_routes_the_wake(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = str(tmp)
            clarify.ask(root, message_id=11, sender_user_id=7, sender="Jay", now=0.0, timeout_seconds=1800.0)
            self.assertEqual(clarify.answer(root, message_id=11, seat="CODEX", now=60.0), "routed")
            self.assertEqual(clarify.expire(root, now=10_000.0), [], "an answered question is never dropped")
            self.assertEqual(clarify.answer(root, message_id=11, seat="MM", now=70.0), "ignored")


class OperatorOpenedDmTests(unittest.TestCase):
    """Synthetic ids throughout:  `operator_user_id` is passed in, so no fixture needs the live
    Operator user id and `operator_opened_dm` never falls back to one."""

    def test_only_a_conversation_operator_opened_counts(self) -> None:
        people = [bot(SYNTHETIC_OPERATOR_ID)]
        op = {"operator_user_id": SYNTHETIC_OPERATOR_ID, "self_id": 7}
        opened = [{"type": "private", "id": 5, "sender_id": SYNTHETIC_OPERATOR_ID,
                   "display_recipient": [{"id": SYNTHETIC_OPERATOR_ID}, {"id": 7}]}]
        self.assertTrue(DMP.operator_opened_dm(people, opened, **op))
        # A seat opened it:  that is a new DM the rule refuses.
        seat_opened = [{"type": "private", "id": 5, "sender_id": 7,
                        "display_recipient": [{"id": SYNTHETIC_OPERATOR_ID}, {"id": 7}]}]
        self.assertFalse(DMP.operator_opened_dm(people, seat_opened, **op))
        # No messages yet:  nothing exists to reply inside.
        self.assertFalse(DMP.operator_opened_dm(people, [], **op))

    def test_a_group_conversation_is_not_the_one_to_one_dm(self) -> None:
        # A conversation that merely contains the same people is a different conversation:  answering
        # in it is not the reply-inside-an-Operator-DM the rule allows, so it must not open the door.
        people = [bot(SYNTHETIC_OPERATOR_ID)]
        group = [{"type": "private", "id": 5, "sender_id": SYNTHETIC_OPERATOR_ID,
                  "display_recipient": [{"id": SYNTHETIC_OPERATOR_ID}, {"id": 7}, {"id": 11}]}]
        self.assertFalse(DMP.operator_opened_dm(people, group,
                                                operator_user_id=SYNTHETIC_OPERATOR_ID, self_id=7))

    def test_an_omitted_self_id_can_never_match_the_exact_pair(self) -> None:
        # Pin the fail-closed direction:  without this seat's own id the exact 1:1 pair is unknown,
        # so nothing is Operator's.  Widening back to a subset match would re-open the group hole
        # the test above closes, and both production callers (mcp/tools.py, cli.py) pass self_id.
        people = [bot(SYNTHETIC_OPERATOR_ID)]
        opened = [{"type": "private", "id": 5, "sender_id": SYNTHETIC_OPERATOR_ID,
                   "display_recipient": [{"id": SYNTHETIC_OPERATOR_ID}, {"id": 7}]}]
        self.assertFalse(DMP.operator_opened_dm(people, opened,
                                                operator_user_id=SYNTHETIC_OPERATOR_ID))

    def test_a_missing_operator_id_is_refused_by_name_and_not_as_the_dm_rule(self) -> None:
        # The Operator's id is the only proof that Operator opened the conversation, so without it
        # the runtime does not guess:  it refuses, and it says the host is missing a variable
        # instead of telling the seat the DM rule said no, which is both untrue (the seat is
        # answering, not opening) and unactionable (the seat cannot fix the host).
        #
        # The refusal is raised by `check_new_dm`, not by the attribution helper.  The helper
        # reports "unknown" (None) and lets the rule's exemptions run first, because a permitted
        # DM must not be refused for a deployment setting the rule does not need (Kody review on
        # AFC-473).
        people = [bot(SYNTHETIC_OPERATOR_ID)]
        opened = [{"type": "private", "id": 5, "sender_id": SYNTHETIC_OPERATOR_ID,
                   "display_recipient": [{"id": SYNTHETIC_OPERATOR_ID}, {"id": 7}]}]
        with mock.patch.object(Z, "operator_user_id", return_value=None):
            unknown = DMP.operator_opened_dm(people, opened, operator_user_id=None, self_id=7)
            self.assertIsNone(unknown, "the attribution is unknown, not decided")
            with self.assertRaises(DMP.MissingOperatorId) as caught:
                DMP.check_new_dm(
                    {},
                    identity="CLAUDE",
                    recipients=people,
                    operator_opened=unknown,
                )
        self.assertEqual(caught.exception.reason, "missing_operator_user_id")
        self.assertEqual(caught.exception.code, "missing_operator_user_id")
        self.assertIn("OPERATOR_ZULIP_USER_ID", str(caught.exception))
        self.assertTrue(issubclass(DMP.MissingOperatorId, DMP.DmRefused))
        self.assertEqual(DMP.MissingOperatorId.exit_code, 3)

    def test_a_permitted_dm_is_not_refused_when_the_operator_id_is_missing(self) -> None:
        # The exemptions do not need the Operator's id, so they must run before the missing
        # deployment setting becomes the answer.  Two DMs are permitted without it:  a seat
        # answering inside a conversation Operator opened (the caller has already proved that with
        # the id, so `operator_opened` is True), and Operator's status message (the one message
        # that is id-free).  Both were refused before the helper stopped raising (Kody review on
        # AFC-473).
        DMP.check_new_dm({}, identity="CLAUDE", recipients=[bot(SYNTHETIC_OPERATOR_ID)],
                         operator_opened=True)
        DMP.check_new_dm({}, identity=DMP.OPERATOR_SEAT, recipients=[human(12)],
                         operator_opened=None, status=True, owner_user_id=12)
        # The rule's own answer still stands when the id is there:  a seat that opens a new DM is
        # refused by the rule, not by a missing variable.
        with self.assertRaises(DMP.DmRefused) as caught:
            DMP.check_new_dm({}, identity="CLAUDE", recipients=[human(12)], operator_opened=False)
        self.assertEqual(caught.exception.reason, "people")
        self.assertNotIsInstance(caught.exception, DMP.MissingOperatorId)

    def test_the_missing_id_is_not_the_answer_for_a_target_the_rule_forbids_anyway(self) -> None:
        # A conversation with only people in it cannot be Operator's, so the attribution cannot
        # change the verdict:  the rule's own reason is the actionable answer, and telling the host
        # to set a variable could never permit the message (Kody review on AFC-473).
        with mock.patch.object(Z, "operator_user_id", return_value=None):
            with self.assertRaises(DMP.DmRefused) as caught:
                DMP.check_new_dm({}, identity="CLAUDE", recipients=[human(12)], operator_opened=None)
        self.assertEqual(caught.exception.reason, "people")
        self.assertNotIsInstance(caught.exception, DMP.MissingOperatorId)
        self.assertIn(DMP.SIDE_CHATS_NAME, str(caught.exception))

    def test_the_owner_target_is_refused_by_the_rule_and_not_by_a_missing_id(self) -> None:
        # The owner's route is the chat thread with him, which is the answer the seat needs.
        with mock.patch.object(Z, "operator_user_id", return_value=None):
            with self.assertRaises(DMP.DmRefused) as caught:
                DMP.check_new_dm(
                    {},
                    identity="CLAUDE",
                    recipients=[human(12)],
                    operator_opened=None,
                    owner_user_id=12,
                )
        self.assertEqual(caught.exception.reason, "owner")
        self.assertNotIsInstance(caught.exception, DMP.MissingOperatorId)
        self.assertIn("chat thread with him", str(caught.exception))
        self.assertNotIn(DMP.SIDE_CHATS_NAME, str(caught.exception))

    def test_a_bot_target_still_needs_the_id_because_it_may_be_the_operator(self) -> None:
        # A bot in the conversation may be the Operator, so the attribution can change the verdict
        # and the missing setting is the honest answer.
        with mock.patch.object(Z, "operator_user_id", return_value=None):
            with self.assertRaises(DMP.MissingOperatorId) as caught:
                DMP.check_new_dm(
                    {},
                    identity="CLAUDE",
                    recipients=[bot(SYNTHETIC_OPERATOR_ID)],
                    operator_opened=None,
                )
        self.assertEqual(caught.exception.reason, "missing_operator_user_id")

    def test_a_missing_operator_id_does_not_refuse_when_there_is_nothing_to_judge(self) -> None:
        # A conversation with no messages is a new DM, and the rule refuses that on its own terms.
        # The missing id is only a problem when a conversation exists that Operator may have opened.
        people = [bot(SYNTHETIC_OPERATOR_ID)]
        with mock.patch.object(Z, "operator_user_id", return_value=None):
            self.assertFalse(DMP.operator_opened_dm(people, [], operator_user_id=None, self_id=7))

    def test_the_pinned_id_answers_when_the_environment_has_none(self) -> None:
        # The host pins the Operator's id in its own listener.toml, the same place the owner's id
        # is pinned:  a production user id is private inventory, so none is committed.  The
        # environment still wins, so a host that sets one overrides its own config.
        self.assertEqual(
            DMP.operator_user_id({}, pinned=SYNTHETIC_OPERATOR_ID), SYNTHETIC_OPERATOR_ID
        )
        self.assertIsNone(DMP.operator_user_id({}, pinned=None))
        self.assertIsNone(DMP.operator_user_id({}, pinned=0))
        self.assertEqual(
            DMP.operator_user_id(
                {"OPERATOR_ZULIP_USER_ID": str(SYNTHETIC_OPERATOR_ID + 1)},
                pinned=SYNTHETIC_OPERATOR_ID,
            ),
            SYNTHETIC_OPERATOR_ID + 1,
        )


class RefusalExitCodeTests(unittest.TestCase):
    """A refusal is not a malformed command:  the CLI must exit 3 so a caller can tell them apart."""

    def test_the_refusal_is_an_simpletools_error_with_exit_code_three(self) -> None:
        self.assertTrue(issubclass(DMP.DmRefused, Z.SimpleToolsError))
        self.assertEqual(DMP.DmRefused.exit_code, 3)
        self.assertEqual(DMP.DmRefused("no", reason="seat").exit_code, 3)


class ToolRefusalContextTests(unittest.TestCase):
    """A refusal carries which seat was authenticated and which identity it claimed."""

    def _tools(self, home: str) -> Any:
        class StubAgent:
            seat = "CODEX"
            tag = "CODEX"
            rt = types.SimpleNamespace(env={"HOME": home})

            def users(self) -> list[dict[str, Any]]:
                return [{"user_id": 9, "is_bot": True}]

            def fetch(self, operands: Any, **kw: Any) -> list[dict[str, Any]]:
                return []

        tools = T.Tools.__new__(T.Tools)
        tools.agent = StubAgent()
        tools.me = {"user_id": 7}
        tools.seat = "CODEX"
        tools.owner_user_id = None
        tools.operator_user_id = 0
        return tools

    def test_a_refusal_names_the_seat_and_the_claimed_identity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tools = self._tools(tmp)
            with self.assertRaises(T.ToolError) as caught:
                tools._check_dm_rule([{"user_id": 9, "is_bot": True}], {})
            self.assertEqual(caught.exception.code, "dm_not_allowed")
            self.assertEqual(caught.exception.extra["authenticated_seat"], "CODEX")
            self.assertEqual(caught.exception.extra["acting_identity"], "CODEX")
            self.assertEqual(caught.exception.extra["replacement"], "side_chats")

    def test_a_refusal_carries_its_own_code_and_reason(self) -> None:
        # The hosted MCP has to report the same machine-readable failure the CLI does:  a missing
        # Operator id is its own code (`missing_operator_user_id`), not the rule's `dm_not_allowed`,
        # and the reason rides along in `extra` so a client can branch on it.  The base class's code
        # used to be raised here, so both transports disagreed (Kody review on AFC-473).
        with tempfile.TemporaryDirectory() as tmp:
            tools = self._tools(tmp)
            # A conversation exists, so the rule has to attribute it, and no Operator id is
            # configured, so nobody can:  the answer is "unknown", and the rule says so by name.
            tools.agent.fetch = lambda operands, **kw: [
                {
                    "type": "private",
                    "id": 5,
                    "sender_id": 4242,
                    "display_recipient": [{"id": 7}, {"id": 9}],
                }
            ]
            # Pin the id source:  the attribution falls back to `Z.operator_user_id()` with no env,
            # which reads the process environment, so an ambient OPERATOR_ZULIP_USER_ID would
            # resolve an operator and the outcome would depend on the host rather than the fixture.
            with mock.patch.object(Z, "operator_user_id", return_value=None):
                with self.assertRaises(T.ToolError) as caught:
                    tools._check_dm_rule([{"user_id": 9, "is_bot": True}], {})
            self.assertEqual(caught.exception.code, "missing_operator_user_id")
            self.assertEqual(caught.exception.extra["reason"], "missing_operator_user_id")
            self.assertEqual(caught.exception.extra["authenticated_seat"], "CODEX")

    def test_the_rule_refusal_keeps_its_own_code_and_reason(self) -> None:
        # The ordinary refusal is unchanged by the fix above:  `dm_not_allowed`, with the reason
        # naming who the seat was trying to reach.
        with tempfile.TemporaryDirectory() as tmp:
            tools = self._tools(tmp)
            with self.assertRaises(T.ToolError) as caught:
                tools._check_dm_rule([{"user_id": 9, "is_bot": True}], {})
            self.assertEqual(caught.exception.code, "dm_not_allowed")
            self.assertEqual(caught.exception.extra["reason"], "seat")

    def test_a_scheduled_direct_message_cannot_step_around_the_rule(self) -> None:
        # The rule runs where every `direct` target is built, so scheduling the same message for
        # later is refused exactly as sending it now would be.
        with tempfile.TemporaryDirectory() as tmp:
            tools = self._tools(tmp)
            checked: list[Any] = []
            tools._people = lambda ids, emails, active=True: [{"user_id": int(i)} for i in ids]
            tools._check_dm_rule = lambda people, args: checked.append(people)
            self.assertEqual(tools._target({"user_ids": [9]}), {"type": "direct", "to": [9]})
            self.assertEqual(len(checked), 1, "building a direct target must run the DM rule")

    def test_a_scheduled_direct_message_is_refused_when_the_rule_is_on(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tools = self._tools(tmp)
            tools._people = lambda ids, emails, active=True: [{"user_id": int(i)} for i in ids]
            with self.assertRaises(T.ToolError) as caught:
                tools._target({"user_ids": [9]})
            self.assertEqual(caught.exception.code, "dm_not_allowed")

    def test_the_rule_off_never_reads_zulip(self) -> None:
        # With the block off there is nothing to decide, so the conversation lookup must not happen:
        # it costs a round-trip per direct-message write and turns an outage into a retryable
        # failure for a result that `check_new_dm` would discard.  The hosted twin short-circuits
        # the same way on config.dmRule (hosted-tools.js dmRuleCheck).
        with tempfile.TemporaryDirectory() as tmp:
            tools = self._tools(tmp)
            tools.agent.rt.env = {"HOME": tmp, "SIMPLE_TOOLS_DM_RULE": "off"}
            reads: list[Any] = []
            tools._dm_exists = lambda ids: reads.append(ids) or []
            tools._people = lambda ids, emails, active=True: [{"user_id": int(i)} for i in ids]
            self.assertEqual(tools._target({"user_ids": [9]}), {"type": "direct", "to": [9]})
            self.assertEqual(reads, [], "an unread conversation must not be read when the rule is off")

    def test_the_rule_on_still_reads_the_conversation(self) -> None:
        # The short-circuit above must not weaken the block:  with the rule on (the default) the
        # conversation is read and a new DM is still refused.
        with tempfile.TemporaryDirectory() as tmp:
            tools = self._tools(tmp)
            reads: list[Any] = []
            tools._dm_exists = lambda ids: reads.append(ids) or []
            with self.assertRaises(T.ToolError) as caught:
                tools._check_dm_rule([{"user_id": 9, "is_bot": True}], {})
            self.assertEqual(caught.exception.code, "dm_not_allowed")
            self.assertEqual(len(reads), 1, "the rule decides from the real conversation")

    def test_a_transient_zulip_outage_is_retryable_not_a_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tools = self._tools(tmp)

            def boom(ids: Any) -> Any:
                raise DMP.Z.NetworkError("connection reset")

            tools._dm_exists = boom
            with self.assertRaises(T.ToolError) as caught:
                tools._check_dm_rule([{"user_id": 9, "is_bot": True}], {})
            self.assertEqual(caught.exception.code, "unavailable")
            self.assertTrue(caught.exception.retryable, "an outage must not become a terminal refusal")


class ClarifyQueueHardeningTests(unittest.TestCase):
    """The queue is durable, validated, scanned and written under one lock."""

    def test_a_sender_carrying_a_secret_is_never_stored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = str(tmp)
            with self.assertRaises(clarify.ClarifyRefused) as caught:
                clarify.ask(root, message_id=5, sender_user_id=7,
                            sender="Jay token=abcdefghijklmnopqrstuvwx", now=0.0, timeout_seconds=60.0)
            self.assertEqual(caught.exception.field, "sender")
            self.assertEqual(clarify.pending_entries(root), [], "nothing may reach the file")
            with self.assertRaises(clarify.ClarifyRefused) as caught:
                clarify.ask(root, message_id=5, sender_user_id=7, sender="Jay", now=0.0,
                            timeout_seconds=60.0, question="which seat?  token=abcdefghijklmnopqrstuvwx")
            self.assertEqual(caught.exception.field, "question")
            self.assertEqual(clarify.pending_entries(root), [])

    def test_an_answering_seat_carrying_a_secret_is_never_stored(self) -> None:
        # `ask` scans the sender and the question; the seat a reply claims to be is caller text too,
        # and it lands in clarify.json, so it is scanned the same way before anything is written.
        with tempfile.TemporaryDirectory() as tmp:
            root = str(tmp)
            clarify.ask(root, message_id=5, sender_user_id=7, sender="Jay", now=0.0, timeout_seconds=60.0)
            with self.assertRaises(clarify.ClarifyRefused) as caught:
                clarify.answer(root, message_id=5, seat="CODEX token=abcdefghijklmnopqrstuvwx", now=1.0)
            self.assertEqual(caught.exception.field, "answering_seat")
            self.assertEqual(caught.exception.message_id, 5)
            self.assertEqual([e["state"] for e in clarify.pending_entries(root)], [clarify.PENDING],
                             "a refused answer leaves the question pending, never routed")
            with open(clarify.state_path(root), encoding="utf-8") as fh:
                self.assertNotIn("token=", fh.read(), "the refused value never reaches the file")

    def test_a_non_string_answering_seat_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = str(tmp)
            clarify.ask(root, message_id=5, sender_user_id=7, sender="Jay", now=0.0, timeout_seconds=60.0)
            with self.assertRaises(ValueError):
                clarify.answer(root, message_id=5, seat=7, now=1.0)  # type: ignore[arg-type]

    def test_a_malformed_queue_file_is_refused_instead_of_emptied(self) -> None:
        # An absent file is an empty queue, but a file that exists and cannot be read as one must
        # raise:  silently emptying it forgets every pending question, and a forgotten wake is never
        # routed and never dropped.
        for raw, expected in (
            # `read_json` collapses a non-object root and a parse failure to the same {}, so the
            # caller is told the file cannot be trusted rather than which way it went wrong.
            ("[1, 2, 3]", "unreadable or malformed"),
            ("", "unreadable or malformed"),
            ("{ not json", "unreadable or malformed"),
            ('{"entries": "nope"}', "no entries object"),
            ('{"entries": {}, "other": {}}', "unknown section"),
        ):
            with self.subTest(raw=raw):
                with tempfile.TemporaryDirectory() as tmp:
                    path = clarify.state_path(str(tmp))
                    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(raw)
                    with self.assertRaises(ValueError) as caught:
                        clarify.load(str(tmp))
                    self.assertIn(expected, str(caught.exception))

    def test_an_absent_queue_file_is_still_an_empty_queue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(clarify.load(str(tmp)), {"entries": {}})

    def test_every_write_completes_under_the_lock_it_already_holds(self) -> None:
        # `save` writes through the atomic writer while the caller holds the per-path lock.  If the
        # writer ever took that same lock, this would hang on the flock or deadlock the thread lock,
        # so the whole path runs on a worker thread with a timeout and is asserted to finish.
        with tempfile.TemporaryDirectory() as tmp:
            root = str(tmp)

            def whole_cycle() -> list[Any]:
                clarify.ask(root, message_id=9, sender_user_id=7, sender="Jay", now=0.0, timeout_seconds=60.0)
                routed = clarify.answer(root, message_id=9, seat="CODEX", now=1.0)
                dropped = clarify.expire(root, now=10_000.0)
                return [routed, dropped]

            with ThreadPoolExecutor(max_workers=1) as pool:
                routed, dropped = pool.submit(whole_cycle).result(timeout=30)
            self.assertEqual(routed, "routed", "ask/answer must persist, not hang on the lock")
            self.assertEqual(dropped, [], "an answered question is never dropped")

    def test_a_malformed_entry_is_refused_by_name(self) -> None:
        import json

        for bad, expected in (
            ({"message_id": 5, "sender_user_id": 7, "sender": "Jay", "state": "pending",
              "asked_at": 0.0}, "deadline"),
            ({"message_id": 5, "sender_user_id": 7, "sender": "Jay", "state": "wat",
              "asked_at": 0.0, "deadline": 60.0}, "state"),
            ({"message_id": 5, "sender_user_id": 7, "sender": "Jay", "state": "pending",
              "asked_at": 0.0, "deadline": 60.0, "extra": 1}, "extra"),
            ({"message_id": 5, "sender_user_id": 7, "sender": "Jay", "state": "dropped",
              "asked_at": 0.0, "deadline": 60.0, "reason": "because", "dropped_at": 1.0}, "because"),
        ):
            with self.subTest(expected=expected):
                with tempfile.TemporaryDirectory() as tmp:
                    path = clarify.state_path(str(tmp))
                    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
                    with open(path, "w", encoding="utf-8") as fh:
                        json.dump({"entries": {"5": bad}}, fh)
                    with self.assertRaises(ValueError) as caught:
                        clarify.load(str(tmp))
                    self.assertIn(expected, str(caught.exception))

    def test_the_queue_file_is_private_and_leaves_no_temporary_behind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = str(tmp)
            clarify.ask(root, message_id=5, sender_user_id=7, sender="Jay", now=0.0, timeout_seconds=60.0)
            path = clarify.state_path(root)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual([n for n in os.listdir(os.path.dirname(path)) if ".tmp" in n], [])

    def test_an_expiry_racing_a_reply_does_not_both_win(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = str(tmp)
            clarify.ask(root, message_id=7, sender_user_id=7, sender="Jay", now=0.0, timeout_seconds=60.0)

            def drop() -> list[Any]:
                return clarify.expire(root, now=120.0)

            def reply() -> str:
                return clarify.answer(root, message_id=7, seat="CODEX", now=120.0)

            with ThreadPoolExecutor(max_workers=2) as pool:
                dropped, routed = pool.submit(drop), pool.submit(reply)
                dropped_rows, outcome = dropped.result(), routed.result()
            self.assertLessEqual(len(dropped_rows), 1)
            self.assertIn(outcome, ("routed", "ignored"))
            entries = clarify.load(root)["entries"]["7"]
            if outcome == "routed":
                self.assertEqual(entries["state"], clarify.ROUTED)
            elif dropped_rows:
                self.assertEqual(entries["state"], clarify.DROPPED)


class DmExistsFetchFailureTests(unittest.TestCase):
    """A failed conversation lookup is a transport answer, and the two failures differ.

    `_dm_exists` caught `Z.APIError`, but zulip.py has always defined `ApiError` and `NetworkError`,
    so the except clause itself raised AttributeError and the DM rule crashed on any API or network
    failure instead of treating the conversation as new.

    Catching both fixed that crash but over-corrected:  a transient `NetworkError` collapsed into
    an empty conversation is indistinguishable from a genuinely new DM, so the rule answered a
    seat's legitimate reply inside an Operator-opened conversation with a terminal `dm_not_allowed`
    that no retry could clear.  `ApiError` stays terminal (Zulip said no, so the conversation does
    not exist); `NetworkError` propagates and surfaces as a retryable `unavailable`."""

    @staticmethod
    def _tools(raising: Exception) -> Any:
        class RaisingAgent:
            seat = "CODEX"
            tag = "codex/1"
            calls: list[dict[str, Any]] = []

            def fetch(self, operands: Any, **kw: Any) -> list[dict[str, Any]]:
                RaisingAgent.calls.append({"operands": operands, **kw})
                raise raising

        tools = T.Tools.__new__(T.Tools)
        tools.agent = RaisingAgent()
        tools.me = {"user_id": 7}
        tools.seat = "CODEX"
        return tools

    def test_an_api_error_means_no_existing_messages(self) -> None:
        # Definitive:  Zulip answered and the answer was no such conversation, so the rule refuses.
        self.assertEqual(self._tools(Z.ApiError("zulip said no"))._dm_exists([9]), [])

    def test_a_network_error_is_not_an_empty_conversation(self) -> None:
        # Transient.  Returning [] here would read as "no conversation exists" and turn a reply
        # inside a conversation Operator opened into a terminal dm_not_allowed refusal, so the
        # error propagates instead and the caller makes it retryable.
        with self.assertRaises(Z.NetworkError):
            self._tools(Z.NetworkError("connection reset"))._dm_exists([9])

    def test_a_transient_lookup_failure_is_retryable_not_a_refusal(self) -> None:
        tools = self._tools(Z.NetworkError("connection reset"))
        with self.assertRaises(T.ToolError) as caught:
            tools._check_dm_rule([human(9)], {})
        self.assertEqual(caught.exception.code, "unavailable")
        self.assertTrue(caught.exception.retryable, "a retry must be able to clear this")

    def test_the_except_clause_names_classes_that_exist(self) -> None:
        # Pins the bug itself:  a typo'd name here fails only when an exception is actually raised.
        self.assertTrue(hasattr(Z, "ApiError"))
        self.assertTrue(hasattr(Z, "NetworkError"))
        self.assertEqual(self._tools(Z.ApiError("boom"))._dm_exists([]), [], "empty id list short-circuits")


class DmLookupCredentialTests(unittest.TestCase):
    """A rejected key and an outage both say nothing about whether the conversation exists.

    Returning `[]` for either one tells the rule "no conversation", and it then refuses a seat's
    legitimate reply inside an Operator-opened DM with a terminal `dm_not_allowed` that no retry
    can clear.  A 401/403 swallowed that way loses its status and Zulip code, and a 429/5xx is not
    terminal at all.  So credential rejection propagates (and it renders with the status and
    Zulip's code, and names the key by a masked preview only), a 429
    is re-raised unchanged (and renders as `rate_limited` with its retry hint), and the other
    transient statuses are re-raised as `NetworkError`, which the caller makes retryable."""

    @staticmethod
    def _tools(raising: Exception) -> Any:
        class RaisingAgent:
            seat = "CLAUDE"
            tag = "claude-code/1.2.3"
            creds = Z.Credentials(
                email="bot@example.test",
                key=SYNTHETIC_KEY,
                site="https://realm.example.test",
                source="env",
            )

            def fetch(self, operands: Any, **kw: Any) -> list[dict[str, Any]]:
                raise raising

        tools = T.Tools.__new__(T.Tools)
        tools.agent = RaisingAgent()
        tools.me = {"user_id": 7}
        tools.seat = "CLAUDE"
        return tools

    def test_a_rejected_key_is_not_an_empty_conversation(self) -> None:
        for status in (401, 403):
            with self.assertRaises(T.ToolError) as caught:
                self._tools(
                    Z.ApiError("zulip refused the key", status=status, code="UNAUTHORIZED")
                )._dm_exists([9])
            error = caught.exception
            self.assertEqual(error.extra["status"], status, "the credential error survives")
            self.assertEqual(error.extra["zulip_code"], "UNAUTHORIZED")
            self.assertEqual(error.code, "not_authorized" if status == 401 else "zulip_error")

    def test_a_rejected_key_is_named_by_a_masked_preview_only(self) -> None:
        # The key has to be identifiable without ever being written out in full.
        with self.assertRaises(T.ToolError) as caught:
            self._tools(
                Z.ApiError("zulip refused the key", status=401, code="UNAUTHORIZED")
            )._dm_exists([9])
        message = caught.exception.message
        self.assertIn("abcdefgh\u2026wxyz", message)
        self.assertNotIn(SYNTHETIC_KEY, message)

    def test_a_rejected_key_surfaces_as_not_authorized_not_as_a_dm_refusal(self) -> None:
        # The rendered error names the status and Zulip's code;  it never carries the key itself.
        error = T.map_exception(Z.ApiError("zulip refused", status=401, code="UNAUTHORIZED"))
        self.assertEqual(error.code, "not_authorized")
        self.assertEqual(error.extra["status"], 401)
        self.assertEqual(error.extra["zulip_code"], "UNAUTHORIZED")
        # A 403 is not swallowed either:  it surfaces with its status and code, not as a DM refusal.
        forbidden = T.map_exception(Z.ApiError("zulip refused", status=403, code="UNAUTHORIZED"))
        self.assertEqual(forbidden.code, "zulip_error")
        self.assertEqual(forbidden.extra["status"], 403)
        self.assertEqual(forbidden.extra["zulip_code"], "UNAUTHORIZED")

    def test_the_cli_lookup_lets_a_rejected_key_through_too(self) -> None:
        # `simple-chat dm` reads the conversation with the same discrimination as `_dm_exists`:  a
        # rejected key propagates as the ApiError it is, never as the policy's DmRefused.
        from simple_tools import cli

        for status in (401, 403):

            class RejectedAgent:
                seat = "CLAUDE"
                tag = "claude-code/1.2.3"
                rt = types.SimpleNamespace(env={})
                creds = Z.Credentials(
                    email="bot@example.test",
                    key=SYNTHETIC_KEY,
                    site="https://realm.example.test",
                    source="env",
                )

                def users(self) -> list[dict[str, Any]]:
                    return [{"user_id": 9, "is_bot": True}]

                def fetch(self, operands: Any, **kw: Any) -> list[dict[str, Any]]:
                    raise Z.ApiError("zulip refused the key", status=status)

            to = cli.DmRecipients([{"user_id": 9}], ["CODEX"])
            with self.assertRaises(Z.ApiError) as caught:
                cli._dm_rule(RejectedAgent(), types.SimpleNamespace(), to)
            self.assertEqual(caught.exception.status, status, "the credential error survives")
            self.assertIn("abcdefgh\u2026wxyz", str(caught.exception))
            self.assertNotIn(SYNTHETIC_KEY, str(caught.exception))

    def test_a_transient_status_is_retryable_not_an_empty_conversation(self) -> None:
        for status in (408, 500, 502, 503):
            with self.assertRaises(Z.NetworkError):
                self._tools(Z.ApiError("zulip said no", status=status))._dm_exists([9])

    def test_a_rate_limit_stays_a_rate_limit_with_its_retry_hint(self) -> None:
        # A 429 is Zulip answering, not the connection failing:  collapsing it into a
        # NetworkError would render a generic retryable `unavailable` and drop the back-off
        # hint, so the seat retries immediately into the rate limit.  The ApiError is
        # re-raised unchanged and map_exception renders it as `rate_limited`.
        for exc in (
            Z.ApiError("slow down", status=429, code="RATE_LIMIT_HIT", data={"retry-after": 7}),
            Z.ApiError("slow down", code="RATE_LIMIT_HIT"),
        ):
            with self.assertRaises(Z.ApiError) as caught:
                self._tools(exc)._dm_exists([9])
            self.assertIs(caught.exception, exc, "re-raised unchanged, never converted")
        error = T.map_exception(
            Z.ApiError("slow down", status=429, code="RATE_LIMIT_HIT", data={"retry-after": 7})
        )
        self.assertEqual(error.code, "rate_limited")
        self.assertTrue(error.retryable)
        self.assertEqual(error.retry_after_s, 7.0)

    def test_a_definitive_narrow_error_is_still_an_empty_conversation(self) -> None:
        # 400 is Zulip saying no to this narrow, which is a real answer:  the rule may refuse.
        self.assertEqual(self._tools(Z.ApiError("bad narrow", status=400))._dm_exists([9]), [])
        self.assertEqual(self._tools(Z.ApiError("zulip said no"))._dm_exists([9]), [])

    def test_an_outage_carries_the_authenticated_seat_and_acting_identity(self) -> None:
        tools = self._tools(Z.NetworkError("connection reset"))
        with self.assertRaises(T.ToolError) as caught:
            tools._check_dm_rule([bot(9)], {})
        error = caught.exception
        self.assertEqual(error.code, "unavailable")
        self.assertTrue(error.retryable)
        # Same delegation context the refusal path carries, so an admin reading a failed send knows
        # which grant was used and what it claimed to be.
        self.assertEqual(error.extra["authenticated_seat"], "CLAUDE")
        self.assertEqual(error.extra["acting_identity"], "claude-code/1.2.3")

    def test_a_working_fetch_still_reports_the_conversation(self) -> None:
        class WorkingAgent:
            seat = "CODEX"

            def fetch(self, operands: Any, **kw: Any) -> list[dict[str, Any]]:
                return [
                    {"type": "private", "id": 5, "sender_id": SYNTHETIC_OPERATOR_ID},
                    {"type": "stream", "id": 6},
                ]

        tools = T.Tools.__new__(T.Tools)
        tools.agent = WorkingAgent()
        tools.me = {"user_id": 7}
        self.assertEqual([m["id"] for m in tools._dm_exists([9])], [5], "only private messages, unchanged")


class NoClarifyingFlagOnTheCliTests(unittest.TestCase):
    """`simple-chat dm` has no `--clarifying-question` flag any more:  the Operator asks nobody a
    clarifying question (owner ruling, Nov 10, 2026), so there is no allowance for a flag to claim."""

    @staticmethod
    def _parser() -> Any:
        from simple_tools import cli

        return cli.build_parser()

    def test_the_dm_parser_refuses_the_old_flag(self) -> None:
        import contextlib
        import io

        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self._parser().parse_args(["dm", "--clarifying-question", "which seat?"])

    def test_an_ordinary_dm_carries_no_clarifying_attribute(self) -> None:
        args = self._parser().parse_args(["dm", "which seat?"])
        self.assertFalse(hasattr(args, "clarifying_question"))


class CliRuleSwitchTests(unittest.TestCase):
    """The CLI must read the rule's own switch before it needs the Operator's id.

    `operator_opened_dm` needs the Operator's id to tell a conversation Operator opened from one a
    seat opened, and it refuses with `missing_operator_user_id` when the id is absent.  That refusal
    is right only while the rule is on:  with `SIMPLE_TOOLS_DM_RULE=off` there is no judgement to make
    at all, so a host that has not set the id is not broken by it.  The CLI evaluated the
    conversation before `check_new_dm` could short-circuit on the switch, so the refusal fired
    anyway and the CLI refused a send the rule does not govern.  The MCP read the switch first;  the
    CLI now does the same, so the two transports decide alike."""

    @staticmethod
    def _agent(env: dict[str, str], messages: list[dict[str, Any]]) -> Any:
        class StubAgent:
            seat = "CLAUDE"
            tag = "claude-code/1.2.3"
            # `home` is what the real Runtime carries (cli.py `class Runtime`:  `home: Path | None
            # = None`),  and the owner id is read from the installed listener config under it.  The
            # rule asks for that id only when it classifies a refusal, so the stub has to answer
            # the question the same way the runtime does.
            rt = types.SimpleNamespace(env=env, home=None, prog="simple-chat")
            creds = Z.Credentials(
                email="bot@example.test",
                key=SYNTHETIC_KEY,
                site="https://realm.example.test",
                source="env",
            )
            reads = 0

            def users(self) -> list[dict[str, Any]]:
                return [{"user_id": 9, "is_bot": True}]

            def me(self) -> dict[str, Any]:
                return {"user_id": 7}

            def fetch(self, operands: Any, **kw: Any) -> list[dict[str, Any]]:
                StubAgent.reads += 1
                return messages

        return StubAgent()

    def test_the_rule_off_needs_no_operator_id_and_reads_no_conversation(self) -> None:
        from simple_tools import cli

        with tempfile.TemporaryDirectory() as home:
            agent = self._agent({"HOME": home, "SIMPLE_TOOLS_DM_RULE": "off"}, [])
            to = cli.DmRecipients([{"user_id": 9}], ["CODEX"])
            cli._dm_rule(agent, types.SimpleNamespace(), to)  # no refusal
        self.assertEqual(type(agent).reads, 0, "the conversation is not read when the rule is off")

    def test_the_rule_on_refuses_a_missing_operator_id_by_name(self) -> None:
        from simple_tools import cli

        opened = [
            {
                "type": "private",
                "id": 5,
                "sender_id": 4242,
                "display_recipient": [{"id": 7}, {"id": 9}],
            }
        ]
        with tempfile.TemporaryDirectory() as home:
            agent = self._agent({"HOME": home}, opened)
            to = cli.DmRecipients([{"user_id": 9}], ["CODEX"])
            # The ambient process environment must not decide this outcome:  the attribution
            # falls back to `Z.operator_user_id()` with no env, which reads `os.environ`, so a host
            # or CI runner that exports OPERATOR_ZULIP_USER_ID would resolve an operator and
            # refuse with the generic `dm_not_allowed` instead of naming the missing variable
            # (Kody review on AFC-473).
            with mock.patch.object(Z, "operator_user_id", return_value=None):
                with self.assertRaises(DMP.MissingOperatorId) as caught:
                    cli._dm_rule(agent, types.SimpleNamespace(), to)
        self.assertEqual(caught.exception.reason, "missing_operator_user_id")
        self.assertEqual(caught.exception.code, "missing_operator_user_id")
        self.assertEqual(caught.exception.exit_code, 3, "a refusal, not a malformed command")
        self.assertIn(Z.ENV_OPERATOR_USER_ID, str(caught.exception), "the variable is named")


class DamagedOperatorConfigTests(unittest.TestCase):
    """A damaged listener.toml must fail closed by name, not look like an unpinned host.

    `pinned_operator_id` caught every failure and returned None, so an unreadable listener.toml and
    an `operator_user_id` that is not a user id both came back as "the host has not pinned the
    Operator's id".  The refusal then named an environment variable that is not the one at fault and
    the recoverable setup error stayed hidden (Kody review on AFC-473).
    """

    @staticmethod
    def _config(home: str, body: str) -> str:
        """The listener.toml the CLI reads, written into the home the stub points at."""
        path = os.path.join(home, "listener.toml")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        return path

    @staticmethod
    def _agent(
        env: dict[str, str],
        messages: list[dict[str, Any]] | None = None,
        seat: str = "CLAUDE",
    ) -> Any:
        class StubAgent:
            tag = "claude-code/1.2.3"
            rt = types.SimpleNamespace(env=env, home=None, prog="simple-chat")
            creds = Z.Credentials(
                email="bot@example.test",
                key=SYNTHETIC_KEY,
                site="https://realm.example.test",
                source="env",
            )
            reads = 0

            def users(self) -> list[dict[str, Any]]:
                return [{"user_id": 9, "is_bot": True}]

            def me(self) -> dict[str, Any]:
                return {"user_id": 7}

            def fetch(self, operands: Any, **kw: Any) -> list[dict[str, Any]]:
                StubAgent.reads += 1
                return list(messages or [])

        StubAgent.seat = seat
        return StubAgent()

    @staticmethod
    def _opened_by(sender_id: int) -> list[dict[str, Any]]:
        """One private message in the conversation, from `sender_id`."""
        return [
            {
                "type": "private",
                "id": 5,
                "sender_id": sender_id,
                "display_recipient": [{"id": 7}, {"id": 9}],
            }
        ]

    def test_an_operator_id_that_is_not_a_user_id_names_the_setting(self) -> None:
        from simple_tools import cli

        with tempfile.TemporaryDirectory() as home:
            path = self._config(home, '[daemon]\noperator_user_id = "not-a-user-id"\n')
            agent = self._agent({"HOME": home, "SIMPLE_TOOLS_CONFIG": path})
            to = cli.DmRecipients([{"user_id": 9}], ["CODEX"])
            with self.assertRaises(cli.UsageError) as caught:
                cli._dm_rule(agent, types.SimpleNamespace(), to)
        message = str(caught.exception)
        self.assertIn(cli.OPERATOR_ID_SETTING, message, "the setting the operator must fix is named")
        self.assertNotIn("not-a-user-id", message, "no value from the config is exposed")

    def test_an_unreadable_listener_config_names_the_setting(self) -> None:
        from simple_tools import cli

        with tempfile.TemporaryDirectory() as home:
            path = self._config(home, "[daemon\noperator_user_id = 1\n")
            agent = self._agent({"HOME": home, "SIMPLE_TOOLS_CONFIG": path})
            to = cli.DmRecipients([{"user_id": 9}], ["CODEX"])
            with self.assertRaises(cli.UsageError) as caught:
                cli._dm_rule(agent, types.SimpleNamespace(), to)
        self.assertIn(cli.OPERATOR_ID_SETTING, str(caught.exception), "the setting is named")

    def test_an_unpinned_operator_is_a_host_state_not_a_damage(self) -> None:
        # `operator_user_id = 0` means the host has not pinned it:  nothing is broken, and the
        # refusal names the variable the host can set.  An existing conversation is what makes the
        # id matter:  without it there is nothing to attribute and the rule refuses either way.
        from simple_tools import cli

        with tempfile.TemporaryDirectory() as home:
            path = self._config(home, "[daemon]\noperator_user_id = 0\n")
            agent = self._agent(
                {"HOME": home, "SIMPLE_TOOLS_CONFIG": path}, self._opened_by(4242)
            )
            to = cli.DmRecipients([{"user_id": 9}], ["CODEX"])
            with mock.patch.object(Z, "operator_user_id", return_value=None):
                with self.assertRaises(DMP.MissingOperatorId) as caught:
                    cli._dm_rule(agent, types.SimpleNamespace(), to)
        self.assertIn(Z.ENV_OPERATOR_USER_ID, str(caught.exception), "the variable is named")

    def test_the_environment_id_wins_over_a_damaged_config(self) -> None:
        # The environment comes first, so a host that exports the id never consults the config it
        # does not need:  a damaged listener.toml must not break it.  The conversation is one the
        # Operator opened, so the id is what decides, and the answer is that the seat may answer.
        from simple_tools import cli

        with tempfile.TemporaryDirectory() as home:
            path = self._config(home, '[daemon]\noperator_user_id = "not-a-user-id"\n')
            env = {
                "HOME": home,
                "SIMPLE_TOOLS_CONFIG": path,
                Z.ENV_OPERATOR_USER_ID: str(SYNTHETIC_OPERATOR_ID),
            }
            agent = self._agent(env, self._opened_by(SYNTHETIC_OPERATOR_ID))
            to = cli.DmRecipients([{"user_id": 9}], ["CODEX"])
            cli._dm_rule(agent, types.SimpleNamespace(), to)  # a reply inside it is allowed

    def test_the_operator_has_no_clarifying_question_allowance(self) -> None:
        # The Operator asks nobody (owner ruling, Nov 10, 2026):  a `clarifying_question` attribute
        # no longer skips the rule, so the Operator on the CLI is judged like any other DM and a
        # damaged config still fails closed by name.
        from simple_tools import cli

        with tempfile.TemporaryDirectory() as home:
            path = self._config(home, '[daemon]\noperator_user_id = "not-a-user-id"\n')
            agent = self._agent({"HOME": home, "SIMPLE_TOOLS_CONFIG": path}, seat="OPERATOR")
            to = cli.DmRecipients([{"user_id": 9}], ["CODEX"])
            with self.assertRaises(cli.UsageError):
                cli._dm_rule(agent, types.SimpleNamespace(clarifying_question=True), to)
        self.assertFalse(hasattr(DMP, "clarifying_exempt"))

    def test_the_pinned_id_is_read_only_when_the_environment_has_none(self) -> None:
        # `pinned` may be a callable, so the host's config is not read at all when the environment
        # already carries the id.
        calls: list[int] = []

        def pinned() -> int:
            calls.append(1)
            return SYNTHETIC_OPERATOR_ID

        with_env = {Z.ENV_OPERATOR_USER_ID: str(SYNTHETIC_OPERATOR_ID)}
        self.assertEqual(DMP.operator_user_id(with_env, pinned), SYNTHETIC_OPERATOR_ID)
        self.assertEqual(calls, [], "the config is not read when the environment has the id")
        self.assertEqual(DMP.operator_user_id({}, pinned), SYNTHETIC_OPERATOR_ID)
        self.assertEqual(calls, [1], "the config is read when the environment has none")


if __name__ == "__main__":
    unittest.main()