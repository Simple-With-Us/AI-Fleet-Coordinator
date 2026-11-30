"""The sender classes (owner 2026-11-28):  a positive match on the sender's Zulip bot type alone.

Owner (by the pinned owner user id, from a human client), fleet agent (a generic or
outgoing-webhook bot), not a fleet agent (an incoming-webhook or embedded bot).  No roster, seat
list or ownership set is consulted:  these tests build contexts with no user list at all, only
the type map the daemon derives from one, so a bot that appears in no registry still classifies
by its type.  An incoming-webhook bot is disregarded entirely;  an embedded bot keeps its
previous behaviour (captured, never wakes) and is an open classification the owner has not ruled
on beyond that.  The Operator is its own class by its pinned id."""
from __future__ import annotations

import unittest

from simple_tools import router as R

ME = R.SeatIdentity("CLAUDE", 10, "Claude", "claude-bot@zulip.test")
OWNER, OPERATOR, NOW = 12, 9001, 10_000.0
DIRECT = ("@**Claude** please look", ["mentioned"])


def ctx(**kw):
    options = dict(
        owner_user_id=OWNER,
        owner_clients=["website", "ZulipMobile"],
        bot_types={},
        is_bot={},
        now=NOW,
        stale_after=7200.0,
        presence=[],
        operator_user_id=OPERATOR,
    )
    options.update(kw)
    return R.Context(**options)


def msg(sender, content="hello", *, flags=(), client="ZulipPython", dm=False):
    message = {
        "id": 500,
        "sender_id": sender,
        "content": content,
        "flags": list(flags),
        "timestamp": NOW - 10,
        "client": "website" if sender == OWNER else client,
        "sender_full_name": "x",
    }
    if dm:
        message.update(
            {"type": "private", "display_recipient": [{"id": sender}, {"id": 10}], "subject": ""}
        )
    else:
        message.update({"type": "stream", "display_recipient": "simple-tools", "subject": "t"})
    return message


def routed(sender, bot_type, **kw):
    """Route one direct mention from `sender`, whose only known fact is its bot type."""
    context = ctx(bot_types={sender: bot_type}, is_bot={sender: True})
    return R.route(msg(sender=sender, content=DIRECT[0], flags=DIRECT[1], **kw), ME, context, [])


class FleetAgentByTypeTests(unittest.TestCase):
    def test_a_generic_bot_in_no_registry_classifies_as_a_fleet_agent_and_wakes(self) -> None:
        # The proof the ruling asks for:  the context carries no user list, no ownership set and
        # no seat registry — the sender is a bare id with a type — and it still classifies as a
        # fleet agent and wakes the seat as a peer.
        c, d = routed(777, R.GENERIC_BOT)
        self.assertTrue(c.fleet_agent)
        self.assertFalse(c.not_fleet_agent)
        self.assertIn("fleet_agent", c.labels())
        self.assertTrue(c.eligible)
        self.assertEqual((d.seat_inbox, d.wake, d.wake_block), (True, "peer", None))

    def test_an_outgoing_webhook_bot_classifies_as_a_fleet_agent_and_wakes(self) -> None:
        c, d = routed(778, R.OUTGOING_WEBHOOK_BOT)
        self.assertTrue(c.fleet_agent)
        self.assertTrue(c.eligible)
        self.assertEqual((d.seat_inbox, d.wake, d.wake_block), (True, "peer", None))

    def test_a_fleet_agent_dm_wakes_like_a_mention(self) -> None:
        for bot_type in (R.GENERIC_BOT, R.OUTGOING_WEBHOOK_BOT):
            with self.subTest(bot_type=bot_type):
                context = ctx(bot_types={777: bot_type}, is_bot={777: True})
                c, d = R.route(msg(sender=777, dm=True), ME, context, [])
                self.assertTrue(c.fleet_agent and c.eligible)
                self.assertEqual((d.seat_inbox, d.wake), (True, "peer"))


class IncomingWebhookDisregardedTests(unittest.TestCase):
    def test_an_incoming_webhook_mention_produces_no_inbox_item_and_no_wake(self) -> None:
        c, d = routed(779, R.INCOMING_WEBHOOK_BOT)
        self.assertTrue(c.incoming_webhook and c.not_fleet_agent)
        self.assertFalse(c.fleet_agent or c.eligible)
        self.assertEqual((d.seat_inbox, d.wake, d.wake_block), (False, None, None))
        self.assertEqual(d.drop_reason, "incoming_webhook")
        self.assertEqual(d.lease_items, [])

    def test_an_incoming_webhook_dm_produces_no_inbox_item_and_no_wake(self) -> None:
        context = ctx(bot_types={779: R.INCOMING_WEBHOOK_BOT}, is_bot={779: True})
        c, d = R.route(msg(sender=779, dm=True), ME, context, [])
        self.assertTrue(c.incoming_webhook)
        self.assertEqual((d.seat_inbox, d.wake), (False, None))
        self.assertEqual(d.drop_reason, "incoming_webhook")


class EmbeddedBotTests(unittest.TestCase):
    def test_an_embedded_bot_is_captured_and_never_wakes(self) -> None:
        # Unchanged behaviour, kept deliberately:  the embedded class is not a fleet agent, and
        # the owner has not ruled it disregarded like the incoming webhook type.
        c, d = routed(780, R.EMBEDDED_BOT)
        self.assertTrue(c.not_fleet_agent)
        self.assertFalse(c.fleet_agent or c.incoming_webhook or c.eligible)
        self.assertEqual((d.seat_inbox, d.wake, d.wake_block), (True, None, "not_eligible"))


class OwnerAndPeopleTests(unittest.TestCase):
    def test_the_owner_class_is_unchanged(self) -> None:
        c, d = R.route(msg(sender=OWNER, content=DIRECT[0], flags=DIRECT[1]), ME, ctx(), [])
        self.assertTrue(c.owner and c.eligible)
        self.assertFalse(c.fleet_agent or c.not_fleet_agent)
        self.assertEqual((d.seat_inbox, d.wake), (True, "owner"))

    def test_a_non_owner_human_matches_no_class_and_is_captured_as_before(self) -> None:
        context = ctx(is_bot={55: False})
        c, d = R.route(msg(sender=55, content=DIRECT[0], flags=DIRECT[1]), ME, context, [])
        self.assertFalse(c.sender_is_bot)
        self.assertFalse(c.fleet_agent or c.not_fleet_agent or c.eligible)
        self.assertEqual((d.seat_inbox, d.wake, d.wake_block), (True, None, "not_eligible"))

    def test_a_sender_with_no_resolved_type_matches_no_class(self) -> None:
        c, d = R.route(msg(sender=999, content=DIRECT[0], flags=DIRECT[1]), ME, ctx(), [])
        self.assertFalse(c.fleet_agent or c.not_fleet_agent or c.eligible)
        self.assertEqual((d.seat_inbox, d.wake, d.wake_block), (True, None, "not_eligible"))


class OperatorClassTests(unittest.TestCase):
    def test_the_operator_is_its_own_class_and_its_status_dm_never_wakes(self) -> None:
        # The Operator's bot is generic, but the pinned id is its own positive class (owner
        # 2026-10-29:  its status DMs must never wake a seat, so no loop can start).
        context = ctx(bot_types={OPERATOR: R.GENERIC_BOT}, is_bot={OPERATOR: True})
        c, d = R.route(msg(sender=OPERATOR, dm=True), ME, context, [])
        self.assertFalse(c.fleet_agent or c.not_fleet_agent or c.eligible)
        self.assertEqual((d.seat_inbox, d.wake, d.wake_block), (True, None, "not_eligible"))

    def test_the_operators_route_page_still_wakes_its_target(self) -> None:
        context = ctx(bot_types={OPERATOR: R.GENERIC_BOT}, is_bot={OPERATOR: True})
        page = msg(
            sender=OPERATOR,
            content="[OPERATOR·route→CLAUDE] re=4\n@**Claude** CLAUDE paged you",
            flags=DIRECT[1],
        )
        c, d = R.route(page, ME, context, [])
        self.assertTrue(c.eligible)
        self.assertEqual(d.wake, "peer")


class PinnedSenderTests(unittest.TestCase):
    def test_a_pinned_eligible_user_id_still_wakes_without_a_bot_type_class(self) -> None:
        # daemon.eligible_user_ids is still documented as the operator's extra pins, so a pinned id
        # that matches no bot-type class (here a person's id) stays an eligible sender.
        context = ctx(eligible_user_ids={888}, is_bot={888: False})
        c, d = R.route(msg(sender=888, content=DIRECT[0], flags=DIRECT[1]), ME, context, [])
        self.assertTrue(c.eligible)
        self.assertFalse(c.fleet_agent)
        # Pinning the Operator bot's own id does not make its status posts eligible.
        pinned_operator = ctx(eligible_user_ids={OPERATOR}, is_bot={OPERATOR: True})
        c, _ = R.route(msg(sender=OPERATOR, content=DIRECT[0], flags=DIRECT[1]), ME, pinned_operator, [])
        self.assertFalse(c.eligible)
        other = ctx(is_bot={889: False})
        c, _ = R.route(msg(sender=889, content=DIRECT[0], flags=DIRECT[1]), ME, other, [])
        self.assertFalse(c.eligible)


if __name__ == "__main__":
    unittest.main()
