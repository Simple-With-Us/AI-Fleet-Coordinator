"""Routing rules, one by one:  classes, the wake prefilter rows, leases, mention leases, siblings,
muted and followed topics, and the owner rule (owner id AND a human client)."""
from __future__ import annotations

import importlib
import unittest
from unittest import mock

from simple_tools import adapters as A
from simple_tools import config as C
from simple_tools import grok_wake, wake_service
from simple_tools import router as R
from simple_tools import wake_router as WR
from simple_tools.live import topic_key

ME = R.SeatIdentity("CLAUDE", 10, "Claude", "claude-bot@zulip.test")
OWNER, CODEX, CURSOR, SENTRY, NEW_BOT, JET = 12, 11, 13, 40, 41, 42
NOW = 10_000.0


def ctx(**kw):
    # The sender classes are a positive match on the bot type alone (owner 2026-11-28):  ME, CODEX
    # and CURSOR are generic bots, SENTRY an incoming webhook bot, NEW_BOT an embedded bot, JET an
    # outgoing webhook bot.  No list or pin makes any of them eligible.
    options = dict(owner_user_id=OWNER, owner_clients=["website", "ZulipMobile"],
                   bot_types={10: 1, CODEX: 1, CURSOR: 1, SENTRY: 2, NEW_BOT: 4, JET: 3},
                   is_bot={10: True, CODEX: True, CURSOR: True, OWNER: False, SENTRY: True, NEW_BOT: True, JET: True},
                   now=NOW, stale_after=7200.0, presence=[("simple-tools", "roll call"), ("alerts", "*")])
    options.update(kw)
    return R.Context(**options)


def msg(sender=CODEX, content="hello", *, topic="t", channel="simple-tools", flags=(), client=None, mid=500,
        ts=NOW - 10, dm=False, email=None):
    message = {"id": mid, "sender_id": sender, "content": content, "flags": list(flags), "timestamp": ts,
               "client": client or ("website" if sender == OWNER else "ZulipPython"), "sender_full_name": "x"}
    if email:
        message["sender_email"] = email
    if dm:
        message.update({"type": "private", "display_recipient": [{"id": sender}, {"id": 10}], "subject": ""})
    else:
        message.update({"type": "stream", "display_recipient": channel, "subject": topic})
    return message


def lease(lease_id="L1", *, topics=(), platform="claude-code", mentions=True, capable=True, posted=(), prefix=None,
          last_prompt=0.0, created=0.0, room=None):
    return R.LeaseView(lease_id, platform=platform, topics=[topic_key(c, t) for c, t in topics], mentions=mentions,
                       wake_capable=capable, posted=posted, prefix=prefix, last_prompt=last_prompt, created=created,
                       room=room)


DIRECT = ("@**Claude** please look", ["mentioned"])
# The fleet-wide wake (owner 2026-10-09):  @**all** in #work-in-progress > fleet.  Zulip sets the stream wildcard flag.
FLEET_KW = dict(channel="work-in-progress", topic="fleet", flags=["wildcard_mentioned", "stream_wildcard_mentioned"])


class ClassifyTests(unittest.TestCase):
    def test_direct_needs_the_flag_and_the_raw_name(self) -> None:
        self.assertTrue(R.classify(msg(content=DIRECT[0], flags=DIRECT[1]), ME, ctx()).direct)
        self.assertTrue(R.classify(msg(content="@**Claude|10** hi", flags=["mentioned"]), ME, ctx()).direct)
        self.assertFalse(R.classify(msg(content="@*ops* all hands", flags=["mentioned"]), ME, ctx()).direct,
                         "a group mention sets the flag but is not direct")
        self.assertFalse(R.classify(msg(content="@**Claude** hi", flags=[]), ME, ctx()).direct)

    def test_a_mention_inside_a_code_span_or_quote_is_not_direct(self) -> None:
        for content in ("`@**Claude**` is how you ping", "> @**Claude** said earlier\nok", "```\n@**Claude**\n```"):
            with self.subTest(content=content):
                # Even if a server set the flag, the raw check outside code and quotes fails.
                self.assertFalse(R.classify(msg(content=content, flags=["mentioned"]), ME, ctx()).direct)

    def test_owner_needs_the_owner_id_and_a_human_client(self) -> None:
        human = R.classify(msg(sender=OWNER, client="website"), ME, ctx())
        self.assertTrue(human.owner and human.eligible and not human.owner_api)
        api = R.classify(msg(sender=OWNER, client="ZulipPython"), ME, ctx())
        self.assertFalse(api.owner)
        self.assertFalse(api.eligible, "an API post with the owner's key is not eligible either")
        self.assertTrue(api.owner_api)
        unpinned = R.classify(msg(sender=OWNER), ME, ctx(owner_user_id=0))
        self.assertFalse(unpinned.owner)

    def test_wake_tag_stale_reply_to_wildcard_fleet_dm_own(self) -> None:
        c = R.classify(msg(content="[CODEX·wake] re=77\nanswer"), ME, ctx())
        self.assertTrue(c.wake_tag)
        self.assertEqual(c.reply_to, 77)
        self.assertTrue(R.classify(msg(ts=NOW - 8000), ME, ctx()).stale)
        self.assertTrue(R.classify(msg(flags=["stream_wildcard_mentioned"]), ME, ctx()).wildcard)
        self.assertTrue(R.classify(msg(dm=True), ME, ctx()).dm)
        self.assertTrue(R.classify(msg(sender=10), ME, ctx()).own)
        self.assertEqual(R.classify(msg(content="[CLAUDE·ab] hi re=5"), ME, ctx()).reply_to, 5)
        self.assertIsNone(R.classify(msg(content="hi\nre=5 on line two"), ME, ctx()).reply_to)

    def test_at_all_in_simple_tools_fleet_is_the_fleet_wake(self) -> None:
        for name, kw in {
            "flags and literal": dict(content="@**all** HALT", **FLEET_KW),
            "stream flag only still needs a token": dict(content="HALT", topic="fleet", channel="work-in-progress",
                                          flags=["stream_wildcard_mentioned"]),
            "legacy flag only still needs a token": dict(content="HALT", topic="fleet", channel="work-in-progress",
                                      flags=["wildcard_mentioned"]),
            "literal only (no flags on the event)": dict(content="[CODEX·ab] @**all** HALT", topic="fleet",
                                                         channel="work-in-progress"),
            "topic and channel without case": dict(content="@**all** HALT", topic="Fleet", channel="Work-In-Progress"),
            "@**everyone** alone is not a fleet wake": dict(content="@**everyone** HALT", **FLEET_KW),
        }.items():
            with self.subTest(name):
                c = R.classify(msg(**kw), ME, ctx())
                if "everyone** alone" in name:
                    self.assertFalse(c.fleet, "fleet")
                    self.assertTrue(c.everyone_inert)
                elif "needs a token" in name:
                    self.assertFalse(c.fleet, "fleet")
                    self.assertFalse(c.broadcast_all)
                else:
                    self.assertTrue(c.fleet, "fleet")
        # A real @**all** also carries the wildcard class, as it always did.
        c = R.classify(msg(content="@**all** HALT", **FLEET_KW), ME, ctx())
        self.assertTrue(c.fleet and c.wildcard and "fleet" in c.labels() and "wildcard" in c.labels())

    def test_a_wildcard_anywhere_else_is_only_a_wildcard(self) -> None:
        for name, kw in {
            "another topic": dict(content="@**all** hi", topic="t", flags=["stream_wildcard_mentioned"]),
            "another channel, topic fleet": dict(content="@**all** hi", topic="fleet", channel="general",
                                                  flags=["stream_wildcard_mentioned"]),
            "roll call": dict(content="@**all** hi", topic="roll call", flags=["stream_wildcard_mentioned"]),
            "literal in another topic": dict(content="@**all** hi", topic="t"),
        }.items():
            with self.subTest(name):
                c = R.classify(msg(**kw), ME, ctx())
                self.assertFalse(c.fleet, "fleet")
        self.assertTrue(R.classify(msg(content="@**all** hi", topic="t", flags=["stream_wildcard_mentioned"]),
                                   ME, ctx()).wildcard)

    def test_fleet_needs_a_real_stream_wildcard(self) -> None:
        for name, kw in {
            "plain chatter in fleet": dict(content="standup notes", topic="fleet"),
            "@**topic** reaches only the topic's participants": dict(
                content="@**topic** hi", topic="fleet", flags=["wildcard_mentioned", "topic_wildcard_mentioned"]),
            "@**all** in a code span": dict(content="use `@**all**` to wake everyone", topic="fleet"),
            "@**all** in a code block": dict(content="```\n@**all**\n```", topic="fleet"),
            "@**all** in a quote": dict(content="> @**all** said earlier\nok", topic="fleet"),
            "escaped @**all**": dict(content="\\@**all** is how you ping", topic="fleet"),
            "the old group text": dict(content="@*fleet* wake up", topic="fleet"),
            "@**all** glued to a word": dict(content="mail@**all**", topic="fleet"),
        }.items():
            with self.subTest(name):
                self.assertFalse(R.classify(msg(**kw), ME, ctx()).fleet, "fleet")
        # The old group text is no longer a fleet wake anywhere, so it cannot trigger an owner wake.
        d = R.route(msg(sender=OWNER, content="@*fleet* wake up", topic="t"), ME, ctx(), [])[1]
        self.assertIsNone(d.wake)

    def test_unknown_senders_count_as_bots_and_are_not_eligible(self) -> None:
        c = R.classify(msg(sender=999), ME, ctx())
        self.assertTrue(c.sender_is_bot)
        self.assertFalse(c.eligible)


def realm_bot(uid, email, *, bot_type=1, active=True, is_bot=True, bot_owner=OWNER):
    return {"user_id": uid, "email": email, "full_name": email, "is_bot": is_bot, "is_active": active,
            "bot_type": bot_type, "bot_owner_id": bot_owner}


class FleetBotIdsTests(unittest.TestCase):
    """Owner 2026-10-09:  the fleet bots of a realm, computed at runtime from the user list and the
    partition's tags, so a new seat needs no re-init.  Integrations stay out.  Since 2026-11-28
    this set attributes posts to seats (the topic ledger);  who may wake a seat is the router's
    type-only sender classification, which consults no set."""

    def setUp(self) -> None:
        partition, error = C.load_partition(C.partition_path({}))
        self.assertIsNone(error)
        self.tags = C.fleet_tags(partition)

    def test_every_kind_of_fleet_bot_counts(self) -> None:
        users = {
            10: realm_bot(10, "claude-bot@zulip.test"),
            21: realm_bot(21, "compiler-grok-bot@zulip.test"),   # GB-COMPILER
            22: realm_bot(22, "instinct-bat-bot@zulip.test"),    # ECHO
            23: realm_bot(23, "instinct-owl-bot@zulip.test"),    # WISE
            24: realm_bot(24, "bf-fixer-bot@zulip.test"),        # BF-FIXER (partition: none)
            25: realm_bot(25, "grok-web-bot@zulip.test"),        # GROK-WEB
            26: realm_bot(26, "openai-dot-bot@zulip.test"),      # JET
            27: realm_bot(27, "muse-assist-bot@zulip.test"),     # MA
            28: realm_bot(28, "grok-build-bot@zulip.test"),      # GROK
        }
        self.assertEqual(R.fleet_bot_ids(users, self.tags, OWNER), set(users))

    def test_integrations_people_unknown_and_inactive_bots_do_not(self) -> None:
        users = {
            40: realm_bot(40, "sentry-bot@zulip.test", bot_type=2),
            41: realm_bot(41, "pagerduty-bot@zulip.test", bot_type=2),
            42: realm_bot(42, "linear-bot@zulip.test", bot_type=2),
            43: realm_bot(43, "codex-bot@zulip.test", bot_type=2),       # a webhook bot never counts, whatever its email
            45: realm_bot(45, "mystery-bot@zulip.test"),                 # a generic bot with no fleet tag
            46: realm_bot(46, "mm-bot@zulip.test", active=False),
            12: realm_bot(12, "codex@zulip.test", is_bot=False),         # a person, even with a seat-like name
        }
        self.assertEqual(R.fleet_bot_ids(users, self.tags, OWNER), set())

    def test_outgoing_bots_count_by_type_and_owner(self) -> None:
        """An outgoing webhook bot counts like a generic one (owner 2026-11-28):  no seat list is
        consulted.  The owner pin and the fleet tag still gate the attribution set, and an
        incoming webhook bot, an inactive bot or another owner's bot stays out."""
        users = {
            50: realm_bot(50, "compiler-grok-bot@zulip.test", bot_type=3),
            51: realm_bot(51, "openai-dot-bot@zulip.test", bot_type=3),
            52: realm_bot(52, "cursor-bot@zulip.test", bot_type=3),
            53: realm_bot(53, "compiler-grok-bot@zulip.test", bot_type=3, bot_owner=CODEX),
            54: realm_bot(54, "compiler-grok-bot@zulip.test", bot_type=2),
            55: realm_bot(55, "compiler-grok-bot@zulip.test", bot_type=3, active=False),
        }
        self.assertEqual(R.fleet_bot_ids(users, self.tags, OWNER), {50, 51, 52})
        self.assertEqual(set(R.fleet_bots_by_seat(users, self.tags, OWNER)),
                         {"GB-COMPILER", "JET", "CURSOR"})
        self.assertEqual(R.fleet_bot_ids(users, self.tags, 0), set())

    def test_a_migrated_bf_director_counts_and_wakes_by_type(self) -> None:
        from pathlib import Path
        import tomllib
        sample = Path(__file__).resolve().parents[1] / "server" / "listener.toml"
        config = C.from_dict(tomllib.loads(sample.read_text()))
        self.assertFalse(hasattr(config, "outgoing_webhook_seats"),
                         "the retired key is not read back onto the config")
        users = {60: realm_bot(60, "bf-director-bot@zulip.test", bot_type=3)}
        self.assertEqual(R.fleet_bot_ids(users, self.tags, OWNER), {60})
        classified = R.classify(msg(sender=60, content=DIRECT[0], flags=DIRECT[1]), ME,
                                ctx(bot_types={60: 3}, is_bot={60: True}))
        self.assertTrue(classified.direct)
        self.assertTrue(classified.eligible)
        self.assertTrue(classified.fleet_agent)
        self.assertFalse(classified.owner)

    def test_a_bot_the_owner_does_not_own_is_not_a_fleet_bot(self) -> None:
        """The trust anchor:  a bot someone else created under a fleet-looking email never counts, and with no
        owner pinned nothing counts."""
        users = {
            30: realm_bot(30, "gb-spoof-grok-bot@zulip.test", bot_owner=CODEX),
            31: realm_bot(31, "codex-bot@zulip.test", bot_owner=None),
            32: realm_bot(32, "codex-bot@zulip.test"),
        }
        self.assertEqual(R.fleet_bot_ids(users, self.tags, OWNER), {32})
        self.assertEqual(R.fleet_bot_ids(users, self.tags, 0), set(), "no owner pinned, no fleet bots")

    def test_the_tags_cover_the_partition_and_the_fleet_seats(self) -> None:
        for tag in ("CLAUDE", "JET", "GB-DIRECTOR", "BF-BUILDER", "BF-DIRECTOR", "ECHO", "WISE", "GROK-WEB", "GROK-BUILD", "MA", "OPENCODE"):
            with self.subTest(tag=tag):
                self.assertIn(tag, self.tags)
        self.assertEqual(C.fleet_tags(None), frozenset(C.FLEET_SEATS), "no partition, only the fixed seats")


class PrefilterTests(unittest.TestCase):
    """Every row of the wake prefilter table (design section 2, step 7)."""

    def wake(self, message, **kw):
        c, d = R.route(message, ME, ctx(**kw), [])
        return d.seat_inbox, d.wake, d.wake_block

    def test_owner_direct_dm_or_fleet_wakes_as_owner(self) -> None:
        self.assertEqual(self.wake(msg(sender=OWNER, content=DIRECT[0], flags=DIRECT[1])), (True, "owner", None))
        self.assertEqual(self.wake(msg(sender=OWNER, dm=True)), (True, "owner", None))
        self.assertEqual(self.wake(msg(sender=OWNER, content="@**all** everyone stop", **FLEET_KW)), (True, "owner", None))
        self.assertEqual(self.wake(msg(sender=OWNER, content=DIRECT[0], flags=DIRECT[1], ts=NOW - 9000)),
                         (True, "owner", None), "a stale owner item still wakes (once per topic, in the daemon)")

    def test_eligible_peer_direct_wakes_within_peer_budgets(self) -> None:
        self.assertEqual(self.wake(msg(content=DIRECT[0], flags=DIRECT[1])), (True, "peer", None))

    def test_senders_in_no_class_never_wake(self) -> None:
        # An embedded bot and an unresolvable sender are captured and wake no one;  an incoming
        # webhook bot is not even captured (route drops it at classification, covered in
        # test_sender_classes.py).
        for sender in (NEW_BOT, 999):
            with self.subTest(sender=sender):
                self.assertEqual(self.wake(msg(sender=sender, content=DIRECT[0], flags=DIRECT[1])),
                                 (True, None, "not_eligible"))
        self.assertEqual(self.wake(msg(sender=OWNER, client="ZulipPython", content=DIRECT[0], flags=DIRECT[1])),
                         (True, None, "owner_api"))

    def test_jet_wakes_by_type_with_no_pin(self) -> None:
        """Owner 2026-11-28:  Jet's bot is an outgoing webhook bot, and that type alone makes it a
        fleet agent — no pin, no seat list.  A direct mention wakes as a peer (never as the
        owner); with no type resolved for it, it is in no class and does not wake."""
        direct = msg(sender=JET, content=DIRECT[0], flags=DIRECT[1])
        c = R.classify(direct, ME, ctx())
        self.assertTrue(c.eligible and c.sender_is_bot and c.direct and c.fleet_agent)
        self.assertFalse(c.owner or c.owner_api, "Jet is never the owner")
        self.assertEqual(self.wake(direct), (True, "peer", None))
        self.assertEqual(self.wake(direct, bot_types={}), (True, None, "not_eligible"),
                         "no type resolved, no class, no wake")
        # A direct mention wakes, and so does a channel-wide `@all` (owner, Oct 27 2026):  every
        # other Jet post behaves like any other peer's.
        self.assertEqual(self.wake(msg(sender=JET, content="@**all** standup", **FLEET_KW)),
                         (True, "peer", None))
        # Owner 2026-10-09:  a fleet agent bot's DM wakes like a direct mention.
        self.assertEqual(self.wake(msg(sender=JET, dm=True)), (True, "peer", None))
        self.assertEqual(self.wake(msg(sender=JET, content="[JET·wake] re=1 @**Claude** hi", flags=["mentioned"])),
                         (True, None, "wake_tag"))
        self.assertEqual(self.wake(msg(sender=JET, content=DIRECT[0], flags=DIRECT[1], ts=NOW - 9000)),
                         (True, None, "stale"))
        # Jet's type classifies Jet alone:  an embedded bot in the same context does not wake.
        self.assertEqual(self.wake(msg(sender=NEW_BOT, content=DIRECT[0], flags=DIRECT[1])),
                         (True, None, "not_eligible"))

    def test_a_jet_interrupt_in_a_leased_topic_counts_against_the_peer_budget(self) -> None:
        pinned = ctx()
        direct = msg(sender=JET, content=DIRECT[0], flags=DIRECT[1])
        open_room = lease("A", topics=[("simple-tools", "t")])
        self.assertEqual(R.route(direct, ME, pinned, [open_room])[1].lease_items, [("A", "interrupt", "message")])
        asked = []

        def full(key, owner):
            asked.append(owner)
            return "per_hour"

        d = R.route(direct, ME, pinned, [lease("A", topics=[("simple-tools", "t")], room=full)])[1]
        self.assertEqual(d.lease_items[0][1], "passive")
        self.assertEqual(d.throttled, [("A", "per_hour")])
        self.assertEqual(asked, [False], "the room check runs as a non-owner turn, never the owner's")

    def test_peer_fleet_wildcard_wakes_and_followed_chatter_does_not(self) -> None:
        # Jay's Oct 27 2026 rule:  a fleet bot's `@all` wakes like the owner's, under the peer
        # budgets.  Ordinary chatter on a followed topic still wakes nobody.
        self.assertEqual(self.wake(msg(content="@**all** standup", **FLEET_KW)), (True, "peer", None))
        self.assertEqual(self.wake(msg(content="@**all** heads up", flags=["stream_wildcard_mentioned"])),
                         (True, "peer", None))
        self.assertEqual(self.wake(msg(content="chatter"), followed=[topic_key("simple-tools", "t")]),
                         (True, None, "not_a_mention"))

    def test_wake_tag_and_stale_peer_direct_do_not_wake(self) -> None:
        self.assertEqual(self.wake(msg(content="[CODEX·wake] re=1 @**Claude** hi", flags=["mentioned"])),
                         (True, None, "wake_tag"))
        self.assertEqual(self.wake(msg(content=DIRECT[0], flags=DIRECT[1], ts=NOW - 9000)), (True, None, "stale"))

    def test_an_eligible_bot_dm_wakes_as_a_peer(self) -> None:
        """Owner 2026-10-09:  "everyone should be able to DM to wake anyone else".  A DM from an eligible bot
        wakes like a direct mention, within the peer budgets, and never as the owner."""
        self.assertEqual(self.wake(msg(dm=True)), (True, "peer", None))
        c = R.classify(msg(dm=True), ME, ctx())
        self.assertTrue(c.dm and c.eligible and c.sender_is_bot and not c.owner)

    def test_a_dm_keeps_every_other_rail(self) -> None:
        self.assertEqual(self.wake(msg(dm=True, content="[CODEX·wake] re=7\nthanks")), (True, None, "wake_tag"),
                         "a wake reply by DM never wakes, so two bots cannot ping-pong on wake replies")
        self.assertEqual(self.wake(msg(dm=True, ts=NOW - 9000)), (True, None, "stale"))
        for sender in (NEW_BOT, 999):
            with self.subTest(sender=sender):
                self.assertEqual(self.wake(msg(sender=sender, dm=True)), (True, None, "not_eligible"))
        # An incoming webhook bot's DM is disregarded entirely:  no inbox row, no wake.
        self.assertEqual(self.wake(msg(sender=SENTRY, dm=True)), (False, None, None))
        self.assertEqual(R.route(msg(sender=SENTRY, dm=True), ME, ctx(), [])[1].drop_reason,
                         "incoming_webhook")
        self.assertEqual(self.wake(msg(sender=OWNER, client="ZulipPython", dm=True)), (True, None, "owner_api"))
        self.assertEqual(self.wake(msg(sender=10, dm=True)), (False, None, None), "a seat's own DM never wakes it")
        self.assertEqual(R.route(msg(sender=10, dm=True), ME, ctx(), [])[1].drop_reason, "own")

    def test_plain_chatter_is_dropped(self) -> None:
        c, d = R.route(msg(content="just talking"), ME, ctx(), [])
        self.assertEqual((d.seat_inbox, d.drop_reason), (False, "chatter"))


class LeaseRoutingTests(unittest.TestCase):
    def test_leased_topic_goes_to_every_lease_and_never_to_the_inbox(self) -> None:
        a, b = lease("A", topics=[("simple-tools", "T")]), lease("B", topics=[("Simple-Tools", "t")], platform="codex")
        c, d = R.route(msg(content=DIRECT[0], flags=DIRECT[1]), ME, ctx(), [a, b])
        self.assertEqual(d.lease_items, [("A", "interrupt", "message"), ("B", "interrupt", "message")])
        self.assertFalse(d.seat_inbox)
        self.assertTrue(d.wake_worthy, "the grace release uses this later")

    def test_interrupt_versus_passive(self) -> None:
        a = lease("A", topics=[("simple-tools", "t")], posted=[400])
        cases = [(msg(sender=OWNER), "interrupt"), (msg(content=DIRECT[0], flags=DIRECT[1]), "interrupt"),
                 (msg(content="[CODEX] re=400 done"), "interrupt"), (msg(content="[CODEX] re=401 done"), "passive"),
                 (msg(content="peer chatter"), "passive"), (msg(sender=NEW_BOT, content=DIRECT[0], flags=DIRECT[1]), "passive"),
                 (msg(sender=OWNER, client="ZulipPython"), "passive")]
        for message, klass in cases:
            with self.subTest(content=message["content"], sender=message["sender_id"]):
                self.assertEqual(R.route(message, ME, ctx(), [a])[1].lease_items[0][1], klass)

    def test_presence_topics_are_passive_and_budget_turns_interrupts_passive(self) -> None:
        roll = lease("A", topics=[("simple-tools", "roll call")])
        d = R.route(msg(sender=OWNER, topic="roll call"), ME, ctx(), [roll])[1]
        self.assertEqual(d.lease_items[0][1], "passive")
        full = lease("A", topics=[("simple-tools", "t")], room=lambda key, owner: "per_hour")
        d = R.route(msg(content=DIRECT[0], flags=DIRECT[1]), ME, ctx(), [full])[1]
        self.assertEqual(d.lease_items[0][1], "passive")
        self.assertEqual(d.throttled, [("A", "per_hour")])

    def test_folder_lane_intro_preserves_own_session_correlation(self) -> None:
        own = lease("own", topics=[("simple-tools", "t")], prefix="[CLAUDE·aaaa1111")
        sibling = lease("other", topics=[("simple-tools", "t")], prefix="[CLAUDE·bbbb2222")
        for content in ("[CLAUDE·aaaa1111 📁OPS] status", "[CLAUDE·aaaa1111: HH.1.M 📁OPS] status", "[CLAUDE·aaaa1111: HH.1.A 📁OPS] status", "👀 [CLAUDE·aaaa1111 📁OPS] status"):
            with self.subTest(content=content):
                self.assertTrue(own.posted_this({"content": content}))
                self.assertFalse(sibling.posted_this({"content": content}))
        for content in ("[CLAUDE·aaaa1111extra 📁OPS] status", "[MA·aaaa1111 📁OPS] status"):
            self.assertFalse(own.posted_this({"content": content}))
        c, d = R.route(msg(sender=10, content="[CLAUDE·aaaa1111 📁OPS] status"), ME, ctx(), [own, sibling])
        self.assertEqual(d.lease_items, [("other", "passive", "sibling")])

    def test_lettered_post_uses_private_posted_ids_and_delivers_only_to_sibling(self) -> None:
        from simple_tools.post_header import normalize_header

        content = normalize_header("[CLAUDE: HH.1.M 📁OPS → CODEX EE, AG] working")
        own = lease("own", topics=[("simple-tools", "t")], posted=[500], prefix="[CLAUDE·aaaa1111")
        sibling = lease("other", topics=[("simple-tools", "t")], prefix="[CLAUDE·bbbb2222")
        message = msg(sender=10, content=content, mid=500)
        self.assertNotIn("·", content)
        self.assertTrue(own.posted_this(message))
        self.assertFalse(sibling.posted_this(message))
        classified, decision = R.route(message, ME, ctx(), [own, sibling])
        self.assertTrue(classified.own)
        self.assertEqual(decision.lease_items, [("other", "passive", "sibling")])
        self.assertFalse(decision.seat_inbox)
        self.assertIsNone(decision.wake)

    def test_own_posts_go_to_sibling_leases_only(self) -> None:
        poster = lease("A", topics=[("simple-tools", "t")], posted=[500])
        tagged = lease("B", topics=[("simple-tools", "t")], prefix="[CLAUDE·aaaa1111")
        sibling = lease("C", topics=[("simple-tools", "t")], prefix="[CLAUDE·bbbb2222")
        own = msg(sender=10, content="[CLAUDE·aaaa1111] working", mid=500)
        c, d = R.route(own, ME, ctx(), [poster, tagged, sibling])
        self.assertEqual(d.lease_items, [("C", "passive", "sibling")])
        self.assertFalse(d.seat_inbox)
        self.assertIsNone(d.wake)
        c, d = R.route(msg(sender=10, content="@**Claude** talking to myself", flags=["mentioned"]), ME, ctx(), [])
        self.assertEqual((d.seat_inbox, d.drop_reason), (False, "own"))

    def test_one_mention_lease_is_chosen_latest_prompt_then_newest(self) -> None:
        old = lease("old", last_prompt=50.0, created=1.0)
        recent = lease("recent", last_prompt=90.0, created=2.0)
        not_capable = lease("nc", last_prompt=99.0, capable=False)
        no_mentions = lease("nm", last_prompt=99.0, mentions=False)
        codex = lease("cx", platform="codex", last_prompt=99.0)
        c, d = R.route(msg(content=DIRECT[0], flags=DIRECT[1]), ME, ctx(), [old, recent, not_capable, no_mentions, codex])
        self.assertEqual(d.lease_items, [("recent", "interrupt", "message")])
        self.assertTrue(d.seat_inbox)
        self.assertEqual(d.delivered_to, "recent")
        self.assertIsNone(d.wake, "no headless wake after a live delivery")
        tie = R.route(msg(content=DIRECT[0], flags=DIRECT[1]), ME, ctx(),
                      [lease("a", created=1.0), lease("b", created=5.0)])[1]
        self.assertEqual(tie.lease_items[0][0], "b")

    def test_an_owner_fleet_wake_goes_to_one_wake_capable_lease_like_a_mention(self) -> None:
        old = lease("old", last_prompt=50.0, created=1.0)
        recent = lease("recent", last_prompt=90.0, created=2.0)
        c, d = R.route(msg(sender=OWNER, content="@**all** HALT", **FLEET_KW), ME, ctx(), [old, recent])
        self.assertTrue(c.fleet and c.owner)
        self.assertEqual(d.lease_items, [("recent", "interrupt", "message")])
        self.assertEqual((d.seat_inbox, d.delivered_to, d.wake_block), (True, "recent", "delivered_to_lease"))
        self.assertTrue(d.wake_owner)
        # With no wake-capable lease it falls to the seat inbox and the owner wake.
        c, d = R.route(msg(sender=OWNER, content="@**all** HALT", **FLEET_KW), ME, ctx(), [lease("nc", capable=False)])
        self.assertEqual((d.lease_items, d.seat_inbox, d.wake), ([], True, "owner"))

    def test_a_peer_fleet_wake_wakes_as_a_peer(self) -> None:
        """Jay's Oct 27 2026 rule:  a fleet bot's `@all` wakes like the owner's, under the peer
        budgets, the loop guard and the stale rule."""
        c, d = R.route(msg(content="@**all** HALT", **FLEET_KW), ME, ctx(), [lease("L")])
        self.assertTrue(c.fleet and c.eligible and not c.owner)
        self.assertTrue(c.peer_broadcast)
        # The lease takes it, like the owner's:  the message is delivered to the lease and no
        # headless wake follows.
        self.assertEqual(
            (d.lease_items, d.seat_inbox, d.wake, d.wake_block),
            ([("L", "interrupt", "message")], True, None, "delivered_to_lease"),
        )

    def test_an_owner_at_all_outside_the_fleet_topic_wakes_every_seat(self) -> None:
        for topic in ("t", "roll call", "AFC 1a2b3c4d work", "general"):
            with self.subTest(topic=topic):
                c, d = R.route(msg(sender=OWNER, content="@**all** hi", topic=topic, channel="policy",
                                   flags=["wildcard_mentioned", "stream_wildcard_mentioned"]), ME, ctx(), [])
                self.assertFalse(c.fleet)
                self.assertTrue(c.broadcast_all and c.wildcard)
                self.assertEqual((d.seat_inbox, d.wake, d.wake_block), (True, "owner", None))

    def test_with_no_wake_capable_lease_a_mention_falls_to_the_inbox_and_the_wake(self) -> None:
        c, d = R.route(msg(content=DIRECT[0], flags=DIRECT[1]), ME, ctx(), [lease("nc", capable=False)])
        self.assertEqual(d.lease_items, [])
        self.assertEqual((d.seat_inbox, d.wake), (True, "peer"))

    def test_muted_topics_drop_unless_direct_or_dm(self) -> None:
        muted = ctx(muted=[topic_key("simple-tools", "t")])
        self.assertEqual(R.route(msg(content="@**all** x", **FLEET_KW), ME,
                                 ctx(muted=[topic_key("work-in-progress", "fleet")]), [])[1].drop_reason, "muted")
        self.assertEqual(R.route(msg(content="@**all** x", flags=["stream_wildcard_mentioned"]), ME, muted, [])[1].drop_reason,
                         "muted")
        self.assertTrue(R.route(msg(content=DIRECT[0], flags=DIRECT[1]), ME, muted, [])[1].seat_inbox)

    def test_topics_match_without_case(self) -> None:
        a = lease("A", topics=[("SIMPLE-TOOLS", "AFC Work")])
        self.assertEqual(R.route(msg(topic="afc work"), ME, ctx(), [a])[1].lease_items, [("A", "passive", "message")])


class RoutineSeatTests(unittest.TestCase):
    """One wake path (OPS-1048):  a seat with a routine never hands a mention-class message to a lease, neither
    the newest one nor one that follows the topic, because only the router its routine posts to can pick the
    chat and honour a letter (`@**Claude** AB`), so letters beat topic ownership.  Such a message falls through to
    the seat inbox and the wake, and the leases on the topic get a passive item.  A seat without a routine keeps
    both hand-offs."""

    LEASES = [lease("old", last_prompt=50.0, created=1.0), lease("recent", last_prompt=90.0, created=2.0)]
    LETTERED = "@**Claude** AB please look"
    ALL_FLAGS = ["wildcard_mentioned", "stream_wildcard_mentioned"]
    # Stream messages of the mention class, each in a topic the leases below follow.
    IN_TOPIC = [
        ("a peer's direct mention", msg(content=DIRECT[0], flags=DIRECT[1]), "peer"),
        ("a peer's lettered mention", msg(content=LETTERED, flags=["mentioned"]), "peer"),
        ("the owner's lettered mention", msg(sender=OWNER, content=LETTERED, flags=["mentioned"]), "owner"),
        ("a lettered mention replying to a lease's post",
         msg(content="[CODEX] re=400 " + LETTERED, flags=["mentioned"]), "peer"),
        ("a peer's @all", msg(content="@**all** hi", flags=ALL_FLAGS), "peer"),
        ("the owner's @all", msg(sender=OWNER, content="@**all** hi", flags=ALL_FLAGS), "owner"),
        ("the owner's fleet wake", msg(sender=OWNER, content="@**all** HALT", **FLEET_KW), "owner"),
        ("a peer's fleet wake", msg(content="@**all** HALT", **FLEET_KW), "peer"),
    ]

    @staticmethod
    def followers(message):
        """Two sessions that follow the message's topic:  AB posted 400, CD (the newer) posted 401."""
        topic = [(message["display_recipient"], message["subject"])]
        return [lease("AB", topics=topic, posted=[400], last_prompt=50.0),
                lease("CD", topics=topic, posted=[401], last_prompt=90.0)]
    MENTION_CLASS = [
        ("a peer's direct mention", msg(content=DIRECT[0], flags=DIRECT[1]), "peer"),
        ("a peer's DM", msg(dm=True), "peer"),
        ("the owner's direct mention", msg(sender=OWNER, content=DIRECT[0], flags=DIRECT[1]), "owner"),
        ("the owner's DM", msg(sender=OWNER, dm=True), "owner"),
        ("the owner's fleet wake", msg(sender=OWNER, content="@**all** HALT", **FLEET_KW), "owner"),
        ("a peer's fleet wake", msg(content="@**all** HALT", **FLEET_KW), "peer"),
    ]

    def test_the_flag_defaults_to_false_and_reaches_the_router(self) -> None:
        self.assertFalse(ctx().seat_has_routine)
        self.assertTrue(ctx(seat_has_routine=True).seat_has_routine)

    def test_a_direct_mention_is_not_handed_to_a_lease_and_wakes_the_routine(self) -> None:
        c, d = R.route(msg(content=DIRECT[0], flags=DIRECT[1]), ME, ctx(seat_has_routine=True), self.LEASES)
        self.assertTrue(c.direct and c.eligible)
        self.assertEqual((d.lease_items, d.delivered_to), ([], None))
        self.assertNotEqual(d.wake_block, "delivered_to_lease")
        self.assertEqual((d.seat_inbox, d.wake, d.wake_block), (True, "peer", None))
        self.assertTrue(d.wake_worthy)

    def test_a_seat_without_a_routine_still_gives_the_newest_lease_the_mention(self) -> None:
        for options in ({}, {"seat_has_routine": False}):
            with self.subTest(options=options):
                c, d = R.route(msg(content=DIRECT[0], flags=DIRECT[1]), ME, ctx(**options), self.LEASES)
                self.assertEqual(d.lease_items, [("recent", "interrupt", "message")])
                self.assertEqual((d.seat_inbox, d.delivered_to, d.wake, d.wake_block),
                                 (True, "recent", None, "delivered_to_lease"))

    def test_every_mention_class_message_falls_through_for_a_routine_seat_only(self) -> None:
        for name, message, kind in self.MENTION_CLASS:
            with self.subTest(name, seat="routine"):
                c, d = R.route(message, ME, ctx(seat_has_routine=True), self.LEASES)
                self.assertEqual((d.lease_items, d.seat_inbox, d.delivered_to), ([], True, None))
                self.assertEqual((d.wake, d.wake_block, d.wake_owner), (kind, None, kind == "owner"))
            with self.subTest(name, seat="plain"):
                c, d = R.route(message, ME, ctx(), self.LEASES)
                self.assertEqual(d.lease_items, [("recent", "interrupt", "message")])
                self.assertEqual((d.seat_inbox, d.delivered_to, d.wake, d.wake_block),
                                 (True, "recent", None, "delivered_to_lease"))

    def test_a_routine_seat_with_no_usable_lease_behaves_like_any_other_seat(self) -> None:
        unusable = [[], [lease("nc", capable=False)], [lease("nm", mentions=False)], [lease("cx", platform="codex")]]
        for leases in unusable:
            for name, message, kind in self.MENTION_CLASS:
                with self.subTest(name, leases=[v.lease_id for v in leases]):
                    d = R.route(message, ME, ctx(seat_has_routine=True), leases)[1]
                    self.assertEqual(d.describe(), R.route(message, ME, ctx(), leases)[1].describe())
                    self.assertEqual((d.lease_items, d.seat_inbox, d.delivered_to, d.wake, d.wake_block),
                                     ([], True, None, kind, None))

    def test_a_marker_message_and_plain_chatter_are_the_same_for_a_routine_seat(self) -> None:
        for message in (msg(content="\U0001f440 " + DIRECT[0], flags=DIRECT[1]), msg(content="just chatter")):
            with self.subTest(content=message["content"]):
                self.assertEqual(R.route(message, ME, ctx(seat_has_routine=True), self.LEASES)[1].describe(),
                                 R.route(message, ME, ctx(), self.LEASES)[1].describe())

    def test_a_mention_in_a_followed_topic_never_interrupts_a_lease_for_a_routine_seat(self) -> None:
        for name, message, kind in self.IN_TOPIC:
            with self.subTest(name):
                c, d = R.route(message, ME, ctx(seat_has_routine=True), self.followers(message))
                self.assertTrue(c.eligible)
                self.assertEqual(d.lease_items, [("AB", "passive", "message"), ("CD", "passive", "message")])
                self.assertEqual((d.throttled, d.delivered_to), ([], None))
                self.assertEqual((d.seat_inbox, d.wake, d.wake_block, d.wake_owner),
                                 (True, kind, None, kind == "owner"))
                self.assertTrue(d.wake_worthy)

    def test_a_lettered_mention_reaches_the_inbox_and_the_wake_whoever_follows_the_topic(self) -> None:
        message = msg(content=self.LETTERED, flags=["mentioned"])
        other_session = [lease("CD", topics=[("simple-tools", "t")], posted=[401], last_prompt=90.0)]
        c, d = R.route(message, ME, ctx(seat_has_routine=True), other_session)
        self.assertTrue(c.direct and c.eligible)
        self.assertEqual(d.lease_items, [("CD", "passive", "message")])
        self.assertEqual((d.seat_inbox, d.delivered_to, d.wake, d.wake_block), (True, None, "peer", None))

    def test_a_seat_without_a_routine_still_interrupts_the_leases_that_follow_the_topic(self) -> None:
        for name, message, kind in self.IN_TOPIC:
            with self.subTest(name):
                c, d = R.route(message, ME, ctx(), self.followers(message))
                self.assertEqual(d.lease_items, [("AB", "interrupt", "message"), ("CD", "interrupt", "message")])
                self.assertEqual((d.seat_inbox, d.delivered_to, d.wake), (False, None, None))
                self.assertTrue(d.wake_worthy, "the grace release uses this later")

    def test_other_traffic_in_a_followed_topic_is_unchanged_for_a_routine_seat(self) -> None:
        cases = [
            ("peer chatter", msg(content="just chatter"), ["passive", "passive"]),
            ("a plain note from the owner", msg(sender=OWNER, content="a plain note"), ["interrupt", "interrupt"]),
            ("a reply to a lease's post", msg(content="[CODEX] re=400 done"), ["interrupt", "passive"]),
            ("an ineligible sender's mention", msg(sender=NEW_BOT, content=DIRECT[0], flags=DIRECT[1]),
             ["passive", "passive"]),
            ("a marker message", msg(content="\U0001f440 " + DIRECT[0], flags=DIRECT[1]), ["passive", "passive"]),
        ]
        for name, message, classes in cases:
            with self.subTest(name):
                d = R.route(message, ME, ctx(seat_has_routine=True), self.followers(message))[1]
                self.assertEqual([k for _, k, _ in d.lease_items], classes)
                self.assertFalse(d.seat_inbox)
                self.assertEqual(d.describe(), R.route(message, ME, ctx(), self.followers(message))[1].describe())

    def test_a_mention_in_a_presence_topic_stays_passive_for_a_routine_seat_with_leases(self) -> None:
        # A presence topic (a roll call) never wakes:  a routine seat gets what every seat gets, passive items
        # for the leases and no seat-inbox row, no wake and no router call.
        message = msg(content=DIRECT[0], flags=DIRECT[1], topic="roll call")
        plain = R.route(message, ME, ctx(), self.followers(message))[1]
        self.assertEqual(
            ([k for _, k, _ in plain.lease_items], plain.seat_inbox, plain.wake), (["passive", "passive"], False, None)
        )
        c, d = R.route(message, ME, ctx(seat_has_routine=True), self.followers(message))
        self.assertEqual(
            ([k for _, k, _ in d.lease_items], d.seat_inbox, d.wake), (["passive", "passive"], False, None)
        )
        self.assertEqual(d.describe(), plain.describe())
        # With no lease on the topic nothing changes from before this branch:  the message reaches the inbox and wakes.
        unleased = R.route(message, ME, ctx(seat_has_routine=True), [])[1]
        self.assertEqual((unleased.seat_inbox, unleased.wake), (True, "peer"))


if __name__ == "__main__":
    unittest.main()


# --------------------------------------------------------------------------------------------
# OWNER topics (open-loops C6-2):  a peer never wakes anyone there, the notifier's note does
# --------------------------------------------------------------------------------------------

CODEX_ME = R.SeatIdentity("CODEX", CODEX, "Codex", "codex-bot@zulip.test")
OWNER_TOPIC = "OWNER AFC-12 Revive PR 761 or close"
NOTE = "[CLAUDE\u00b7needsown\u2192CODEX] @**Codex** Jay replied on AFC-12:  https://linear.test/AFC-12"
MENTION_CODEX = ["mentioned"]


class OwnerTopicTests(unittest.TestCase):
    def route(self, message, *, me=ME, leases=(), **kw):
        return R.route(message, me, ctx(**kw), list(leases))

    def test_which_topics_are_owner_topics(self) -> None:
        for topic in ("OWNER AFC-12 x", "OWNER x", "owner afc-12 x", "Owner AFC-12", "\u2714 OWNER AFC-12 x", "\u2714\ufe0f OWNER AFC-12 x",
                      "\u2714OWNER AFC-12 x", "  OWNER AFC-12 x"):
            with self.subTest(topic=topic):
                self.assertTrue(R.is_owner_topic(topic))
                self.assertTrue(R.classify(msg(topic=topic), ME, ctx()).owner_topic)
        for topic in ("OWNER", "OWNERSHIP of the lane", "Owners meeting", "AFC-12 OWNER decision", "", "t", "fleet", "\u2714 AFC-12 OWNER x"):
            with self.subTest(topic=topic):
                self.assertFalse(R.is_owner_topic(topic))
        self.assertFalse(R.classify(msg(dm=True), ME, ctx()).owner_topic, "a DM has no topic")

    def test_a_peers_mention_in_an_owner_topic_wakes_no_one(self) -> None:
        direct = msg(content="@**Claude** Jay said yes, go ahead", flags=["mentioned"], topic=OWNER_TOPIC)
        c, d = self.route(direct)
        self.assertTrue(c.owner_topic and c.owner_topic_peer and not c.eligible)
        self.assertIn("owner_topic_peer", c.labels())
        self.assertEqual((d.seat_inbox, d.wake, d.wake_block), (True, None, "owner_topic"),
                         "it is in the seat's inbox for reading, and never a wake")
        elsewhere = msg(content="@**Claude** Jay said yes, go ahead", flags=["mentioned"], topic="t")
        self.assertEqual(self.route(elsewhere)[1].wake, "peer", "the same words in another topic wake as ever")

    def test_every_peer_wake_route_is_closed_in_an_owner_topic(self) -> None:
        for topic in (OWNER_TOPIC, "\u2714 " + OWNER_TOPIC, OWNER_TOPIC.lower()):
            with self.subTest(topic=topic):
                for message in (msg(content="@**Claude** go", flags=["mentioned"], topic=topic),
                                msg(content="@**all** go", topic=topic, flags=["stream_wildcard_mentioned"]),
                                msg(content="[CODEX] re=400 done", topic=topic)):
                    d = self.route(message)[1]
                    self.assertIsNone(d.wake)
                    self.assertFalse(d.delivered_to)
                a = lease("A", topics=[("simple-tools", topic)], posted=[400])
                for message in (msg(content="@**Claude** go", flags=["mentioned"], topic=topic),
                                msg(content="[CODEX] re=400 done", topic=topic), msg(content="chatter", topic=topic)):
                    self.assertEqual(self.route(message, leases=[a])[1].lease_items, [("A", "passive", "message")])
                waiting = lease("W", topics=[], mentions=True)
                d = self.route(msg(content="@**Claude** go", flags=["mentioned"], topic=topic), leases=[waiting])[1]
                self.assertIsNone(d.delivered_to, "a mention lease is not interrupted by a peer in an owner topic")

    def test_the_notifiers_note_wakes_the_filer_like_an_ordinary_mention(self) -> None:
        note = msg(sender=10, content=NOTE, flags=MENTION_CODEX, topic=OWNER_TOPIC, email="claude-bot@zulip.test")
        c, d = self.route(note, me=CODEX_ME)
        self.assertTrue(c.owner_note and c.eligible and not c.owner_topic_peer)
        self.assertEqual((d.seat_inbox, d.wake, d.wake_block), (True, "peer", None))
        self.assertEqual(self.route(note, me=CODEX_ME, leases=[lease("A", topics=[("simple-tools", OWNER_TOPIC)])])[1].lease_items,
                         [("A", "interrupt", "message")])
        stale = msg(sender=10, content=NOTE, flags=MENTION_CODEX, topic=OWNER_TOPIC, email="claude-bot@zulip.test", ts=NOW - 9000)
        self.assertEqual(self.route(stale, me=CODEX_ME)[1].wake_block, "stale", "the stale rule and the budgets still apply")
        tagged_arrow = NOTE.replace("\u2192", "->")
        self.assertEqual(self.route(msg(sender=10, content=tagged_arrow, flags=MENTION_CODEX, topic=OWNER_TOPIC,
                                        email="claude-bot@zulip.test"), me=CODEX_ME)[1].wake, "peer")

    def test_actual_formatted_note_keeps_owner_topic_notification_eligible(self) -> None:
        from types import SimpleNamespace
        from simple_tools import cli

        agent = SimpleNamespace(seat="CLAUDE", tag_prefix="[CLAUDE·needsown")
        for arrow in ("→", "->"):
            legacy = NOTE.replace("→", arrow)
            formatted = cli._compose(agent, legacy, labels=["CODEX"], mentions=[], no_tag=False)
            self.assertTrue(formatted.startswith("[CLAUDE·needsown → CODEX]"))
            for content in (legacy, formatted):
                with self.subTest(content=content):
                    note = msg(sender=10, content=content, flags=MENTION_CODEX, topic=OWNER_TOPIC,
                               email="claude-bot@zulip.test")
                    classified, decision = self.route(note, me=CODEX_ME)
                    self.assertTrue(classified.owner_note and classified.eligible)
                    self.assertFalse(classified.owner_topic_peer)
                    self.assertEqual((decision.seat_inbox, decision.wake, decision.wake_block),
                                     (True, "peer", None))

    def test_the_note_needs_claudes_bot_and_the_notifiers_tag(self) -> None:
        # Another seat's bot copying the notifier's tag.
        copied = msg(sender=CURSOR, content=NOTE, flags=MENTION_CODEX, topic=OWNER_TOPIC, email="cursor-bot@zulip.test")
        self.assertEqual(self.route(copied, me=CODEX_ME)[1].wake_block, "owner_topic")
        # CLAUDE's own bot, any other session label.
        other = msg(sender=10, content=NOTE.replace("needsown", "abcd1234"), flags=MENTION_CODEX, topic=OWNER_TOPIC,
                    email="claude-bot@zulip.test")
        self.assertEqual(self.route(other, me=CODEX_ME)[1].wake_block, "owner_topic")
        # No email on the event:  nothing is assumed.
        bare = msg(sender=10, content=NOTE, flags=MENTION_CODEX, topic=OWNER_TOPIC)
        self.assertEqual(self.route(bare, me=CODEX_ME)[1].wake_block, "owner_topic")
        # The tag has to start the message.
        inside = msg(sender=10, content="hello " + NOTE, flags=MENTION_CODEX, topic=OWNER_TOPIC, email="claude-bot@zulip.test")
        self.assertEqual(self.route(inside, me=CODEX_ME)[1].wake_block, "owner_topic")
        # A person typing the tag is not a bot.
        person = msg(sender=999, content=NOTE, flags=MENTION_CODEX, topic=OWNER_TOPIC, email="claude-bot@zulip.test")
        self.assertEqual(self.route(person, me=CODEX_ME)[1].wake_block, "not_eligible")
        # The carve-out is for CLAUDE's wildcard-free note only:  a wildcard from CLAUDE in the topic still wakes no one.
        wild = msg(sender=10, content="@**all** hi", flags=["stream_wildcard_mentioned"], topic=OWNER_TOPIC,
                   email="claude-bot@zulip.test")
        self.assertIsNone(self.route(wild, me=CODEX_ME)[1].wake)

    def test_the_owner_wakes_only_the_seats_it_mentions(self) -> None:
        mention = msg(sender=OWNER, content="@**Claude** yes, option 1", flags=["mentioned"], topic=OWNER_TOPIC)
        c, d = self.route(mention)
        self.assertTrue(c.owner and c.owner_topic and not c.owner_topic_peer)
        self.assertEqual((d.seat_inbox, d.wake), (True, "owner"))
        silent = msg(sender=OWNER, content="option 1", topic=OWNER_TOPIC)
        self.assertEqual((self.route(silent)[1].wake, self.route(silent, me=CODEX_ME)[1].wake), (None, None))
        wildcard = msg(sender=OWNER, content="@**all** option 1", topic=OWNER_TOPIC, flags=["stream_wildcard_mentioned"])
        self.assertIsNone(self.route(wildcard)[1].wake, "a wildcard in an owner topic is not the fleet wake")
        api = msg(sender=OWNER, client="ZulipPython", content="@**Claude** yes", flags=["mentioned"], topic=OWNER_TOPIC)
        self.assertEqual(self.route(api)[1].wake_block, "owner_api")

    def test_a_filer_with_the_topic_leased_still_gets_the_owners_answer(self) -> None:
        mine = lease("F", topics=[("simple-tools", OWNER_TOPIC)])
        answer = msg(sender=OWNER, content="option 1", topic=OWNER_TOPIC)
        self.assertEqual(self.route(answer, leases=[mine])[1].lease_items, [("F", "interrupt", "message")])


# --------------------------------------------------------------------------------------------
# The no-wake signal (AFC-468):  a leading eyes emoji on a message means "never wake anyone".
# The message stays readable in Zulip;  native human notifications are a separate system.
# OPS-1036:  the marker suppresses the wake only, never the delivery — a tagged seat still
# gets the message in its seat inbox, and a lease on the topic gets it as a passive item.
# --------------------------------------------------------------------------------------------

MARKER = R.NO_WAKE_MARKER
SEAT_TAG = "[CLAUDE\u00b7session8] "


class NoWakeTests(unittest.TestCase):
    def route(self, message, *, me=ME, leases=(), **kw):
        return R.route(message, me, ctx(**kw), list(leases))

    def test_a_leading_marker_delivers_a_direct_mention_without_a_wake(self) -> None:
        c, d = self.route(msg(content="%s @**Claude** please look" % MARKER, flags=["mentioned"]))
        self.assertTrue(c.no_wake)
        self.assertIn("no_wake", c.labels())
        self.assertIsNone(d.drop_reason)
        self.assertEqual((d.seat_inbox, d.wake, d.wake_block, d.lease_items), (True, None, "no_wake", []),
                         "a marker message lands in the tagged seat's inbox and wakes nobody")
        self.assertFalse(d.wake_worthy, "the inbox row must not wake off the row either")
        self.assertFalse(d.wake_owner)

    def test_the_same_mention_without_the_marker_still_wakes(self) -> None:
        c, d = self.route(msg(content="@**Claude** please look", flags=["mentioned"]))
        self.assertFalse(c.no_wake)
        self.assertNotEqual(d.drop_reason, "no_wake")
        self.assertTrue(d.seat_inbox, "the control still lands in the seat's inbox")

    def test_the_marker_suppresses_the_fleet_wake_but_not_the_inbox(self) -> None:
        c, d = self.route(msg(content="%s @**all**" % MARKER, **FLEET_KW))
        self.assertTrue(c.no_wake)
        self.assertIsNone(d.drop_reason)
        self.assertEqual((d.seat_inbox, d.wake), (True, None))

    def test_a_typed_at_all_does_not_start_a_fanout(self) -> None:
        # The typed `@all` has no wildcard flag, so the owner route is the one that would fan out.
        c, d = self.route(msg(content="%s @all please look" % MARKER, channel="work-in-progress", topic="fleet",
                               client="website", sender=OWNER))
        self.assertTrue(c.no_wake)
        self.assertIsNone(d.drop_reason)
        self.assertEqual((d.seat_inbox, d.wake), (True, None), "delivered to the inbox, and no wake to fan out")

    def test_a_dm_from_an_eligible_bot_lands_in_the_inbox_without_a_wake(self) -> None:
        c, d = self.route(msg(content="%s Claude, are you there?" % MARKER, dm=True))
        self.assertTrue(c.no_wake)
        self.assertIsNone(d.drop_reason)
        self.assertEqual((d.seat_inbox, d.wake), (True, None))

    def test_an_owner_dm_is_delivered_without_a_wake(self) -> None:
        c, d = self.route(msg(content="%s Claude, are you there?" % MARKER, dm=True, sender=OWNER, client="website"))
        self.assertTrue(c.no_wake)
        self.assertIsNone(d.drop_reason)
        self.assertEqual((d.seat_inbox, d.wake), (True, None))

    def test_an_owner_at_all_is_delivered_without_a_wake(self) -> None:
        c, d = self.route(msg(content="%s @**all**" % MARKER, channel="work-in-progress", topic="fleet",
                               client="website", sender=OWNER))
        self.assertTrue(c.no_wake)
        self.assertIsNone(d.drop_reason)
        self.assertEqual((d.seat_inbox, d.wake), (True, None))

    def test_routing_twice_stays_delivered_and_wakeless(self) -> None:
        # The retry path calls the same route, so a message the daemon saw twice is still one
        # message that is delivered once per route and wakes nobody.
        message = msg(content="%s @**Claude** please look" % MARKER, flags=["mentioned"])
        first = self.route(message)
        second = self.route(message)
        for _, d in (first, second):
            self.assertEqual((d.drop_reason, d.seat_inbox, d.wake), (None, True, None))

    def test_a_marker_message_reaches_every_tagged_seats_inbox(self) -> None:
        # OPS-1036 (a):  one marker post naming two seats — each seat's own route of it lands
        # in that seat's inbox, and no route of it wakes anyone.
        message = msg(sender=CURSOR, content="%s @**Claude** @**Codex** please look" % MARKER, flags=["mentioned"])
        for me in (ME, CODEX_ME):
            with self.subTest(seat=me.seat):
                c, d = self.route(message, me=me)
                self.assertTrue(c.no_wake and c.direct)
                self.assertEqual((d.drop_reason, d.seat_inbox, d.wake, d.lease_items), (None, True, None, []))
                self.assertFalse(d.wake_worthy)

    def test_a_marker_mention_lands_in_the_inbox_when_no_lease_holds_the_topic(self) -> None:
        # OPS-1036 (b):  no live session holds a lease — not on the topic, and not a mentions
        # lease either — and the inbox copy still happens;  no lease is taken for the marker.
        message = msg(content="%s @**Claude** please look" % MARKER, flags=["mentioned"])
        c, d = self.route(message, leases=[])
        self.assertEqual((d.seat_inbox, d.wake, d.delivered_to), (True, None, None))
        waiting = lease("W", topics=[], mentions=True)
        c, d = self.route(message, leases=[waiting])
        self.assertEqual((d.lease_items, d.seat_inbox, d.delivered_to, d.wake), ([], True, None, None),
                         "a marker message never takes the mentions lease;  the inbox is the delivery")
        # The control:  the same mention without the marker does take the lease.
        plain = self.route(msg(content="@**Claude** please look", flags=["mentioned"]), leases=[waiting])[1]
        self.assertEqual(plain.delivered_to, "W")

    def test_a_marker_message_on_a_leased_topic_is_passive_never_an_interrupt(self) -> None:
        # OPS-1036:  a live lease on the topic still receives the item, as a passive headline —
        # delivered to the running session, never an interruption of it.
        on = lease("A", topics=[("simple-tools", "t")])
        c, d = self.route(msg(content="%s @**Claude** please look" % MARKER, flags=["mentioned"]), leases=[on])
        self.assertEqual(d.lease_items, [("A", "passive", "message")])
        self.assertIsNone(d.wake)
        plain = self.route(msg(content="@**Claude** please look", flags=["mentioned"]), leases=[on])[1]
        self.assertEqual(plain.lease_items, [("A", "interrupt", "message")], "the control still interrupts")

    def test_the_muted_gate_still_drops_a_marker_message(self) -> None:
        # OPS-1036 (d):  an unrelated suppression rule keeps its force on the no-wake path — a
        # marker broadcast in a muted topic is dropped as muted, delivered nowhere.
        muted = ctx(muted=[topic_key("work-in-progress", "fleet")])
        c, d = R.route(msg(content="%s @**all** x" % MARKER, **FLEET_KW), ME, muted, [])
        self.assertTrue(c.no_wake)
        self.assertEqual(d.drop_reason, "muted")
        self.assertEqual((d.seat_inbox, d.wake, d.lease_items), (False, None, []))

    def test_a_quoted_code_or_mid_sentence_marker_still_wakes(self) -> None:
        # Each of these carries a real mention, so the only thing under test is whether the
        # marker is read as a signal.  A marker that is not the first thing in the message is
        # not a signal, whatever else the message says.
        for content in ("> %s\n@**Claude** please look" % MARKER,
                        "`%s`\n@**Claude** please look" % MARKER,
                        "@**Claude** please look, %s" % MARKER,
                        "```\n%s\n```\n@**Claude** please look" % MARKER):
            with self.subTest(content=content):
                c, d = self.route(msg(content=content, flags=["mentioned"]))
                self.assertFalse(c.no_wake, "only a leading marker is the signal")
                self.assertTrue(d.seat_inbox, "the mention still reaches the seat")

    def test_a_marker_after_the_seat_tag_is_read(self) -> None:
        # `simple-chat post` prepends the seat tag to whatever the agent wrote, so the marker lands
        # after it.
        c, d = self.route(msg(content="%s%s@**Claude** please look" % (SEAT_TAG, MARKER), flags=["mentioned"]))
        self.assertTrue(c.no_wake)
        self.assertEqual((d.drop_reason, d.seat_inbox, d.wake), (None, True, None))

    def test_a_marker_before_the_seat_tag_is_read(self) -> None:
        c, d = self.route(msg(content="%s%s@**Claude** please look" % (MARKER, SEAT_TAG), flags=["mentioned"]))
        self.assertTrue(c.no_wake)
        self.assertEqual((d.drop_reason, d.seat_inbox, d.wake), (None, True, None))

    def test_a_sessionless_seat_tag_is_read(self) -> None:
        # A seat with no session tag writes `[CLAUDE] `, and the marker still has to be read
        # there, or a sessionless seat's own quiet post would wake people (AFC-468).
        c, d = self.route(msg(content="[CLAUDE] %s@**Claude** please look" % MARKER,
                               flags=["mentioned"], email="claude-bot@zulip.test"))
        self.assertTrue(c.no_wake)
        self.assertEqual((d.drop_reason, d.seat_inbox, d.wake), (None, True, None))

    def test_a_labelled_seat_tag_is_read(self) -> None:
        c, d = self.route(msg(content="[CLAUDE→MM] %s@**Claude** please look" % MARKER,
                               flags=["mentioned"], email="claude-bot@zulip.test"))
        self.assertTrue(c.no_wake)
        self.assertEqual((d.drop_reason, d.seat_inbox, d.wake), (None, True, None))

    def test_an_ordinary_bracket_word_is_not_a_seat_tag(self) -> None:
        # `[TODO]` is a word, not a seat tag, so the marker after it is mid-sentence and the
        # message still wakes (AFC-468).
        c, d = self.route(msg(content="[TODO] %s@**Claude** please look" % MARKER,
                               flags=["mentioned"], email="codex-bot@zulip.test"))
        self.assertFalse(c.no_wake)
        self.assertNotEqual(d.drop_reason, "no_wake")

    def test_another_seats_tag_is_not_the_senders_seat_tag(self) -> None:
        # The bracket has to be the sender's own seat tag, so a seat cannot borrow another's
        # tag to smuggle the marker past the check.
        c, d = self.route(msg(content="[CLAUDE] %s@**Claude** please look" % MARKER,
                               flags=["mentioned"], email="codex-bot@zulip.test"))
        self.assertFalse(c.no_wake)
        self.assertNotEqual(d.drop_reason, "no_wake")

    def test_a_session_separator_is_a_seat_tag_on_its_own(self) -> None:
        # The `·` separator is the fleet's own, so a tag that carries it is a seat tag whatever
        # the sender is, and the marker after it is read.
        c, d = self.route(msg(content="[CLAUDE·mvs36f02] %s@**Claude** please look" % MARKER,
                               flags=["mentioned"], email="codex-bot@zulip.test"))
        self.assertTrue(c.no_wake)
        self.assertEqual((d.drop_reason, d.seat_inbox, d.wake), (None, True, None))

    def test_the_wake_tag_still_counts_with_a_marker(self) -> None:
        # The loop guard counts wake replies, so a marker must not hide a wake tag from it.
        c, _ = self.route(msg(content="%s[CLAUDE\u00b7wake] hello" % MARKER))
        self.assertTrue(c.no_wake)
        self.assertTrue(c.wake_tag, "the wake tag is still read off the text without the marker")

    def test_the_marker_comes_off_the_content_the_tags_read(self) -> None:
        stripped, suppressed = R.strip_no_wake("%s [CLAUDE\u00b7wake] hello" % MARKER)
        self.assertTrue(suppressed)
        self.assertEqual(stripped, " [CLAUDE\u00b7wake] hello")
        self.assertIsNotNone(R._WAKE_TAG_RE.match(stripped), "the wake tag still matches")

    def test_the_pasted_character_works_too(self) -> None:
        c, d = self.route(msg(content="\U0001f440 @**Claude** please look", flags=["mentioned"]))
        self.assertTrue(c.no_wake)
        self.assertEqual((d.drop_reason, d.seat_inbox, d.wake), (None, True, None))

    def test_a_bracket_arrow_without_a_mention_is_not_delivery(self) -> None:
        # The bracket label wakes nobody.  Delivery follows the @-mention or the DM.
        codex = R.SeatIdentity("CODEX", CODEX, "Codex", "codex-bot@zulip.test")
        c, d = self.route(msg(content="👀 [GB-PLUMBER 📁AFC →CODEX] quiet note", sender=JET), me=codex)
        self.assertTrue(c.no_wake)
        self.assertFalse(c.direct)
        self.assertEqual(d.drop_reason, "chatter")
        self.assertFalse(d.seat_inbox)
        self.assertFalse(d.wake_worthy)

    def test_a_directed_compact_intro_with_eyes_reaches_the_addressed_seat(self) -> None:
        codex = R.SeatIdentity("CODEX", CODEX, "Codex", "codex-bot@zulip.test")
        content = "👀 [GB-PLUMBER 📁AFC →CODEX] @**Codex** please review"
        c, d = self.route(msg(content=content, flags=["mentioned"], sender=JET,
                               email="gb-plumber-bot@zulip.test"), me=codex)
        self.assertTrue(c.no_wake and c.direct)
        self.assertTrue(d.seat_inbox, "the addressed seat still gets the post")
        self.assertIsNone(d.wake, "Operator wake stays suppressed")
        self.assertIsNone(d.drop_reason)
        self.assertEqual(d.lease_items, [])
        self.assertFalse(d.wake_worthy)

    def test_a_marker_after_a_compact_intro_is_the_signal(self) -> None:
        stripped, suppressed = R.strip_no_wake("[JET 📁AFC] :eyes: hello", "JET")
        self.assertTrue(suppressed)
        self.assertTrue(stripped.startswith("[JET 📁AFC]"))
        self.assertNotIn(":eyes:", stripped)
        _, other = R.strip_no_wake("[JET 📁AFC] :eyes: hello", "CODEX")
        self.assertFalse(other, "another seat's compact intro is not a tag for this sender")
        _, threaded = R.strip_no_wake("[MM: HH.1.M 📁AFC,OPS] :eyes: hello", "CODEX")
        self.assertTrue(threaded, "a multi-thread id is a seat tag on its own")


    def test_an_undirected_compact_intro_with_eyes_still_drops(self) -> None:
        c, d = self.route(msg(content="👀 [GB-DIRECTOR 📁AFC] visibility only", sender=JET,
                               email="gb-director-bot@zulip.test"))
        self.assertTrue(c.no_wake)
        self.assertEqual(d.drop_reason, "chatter")
        self.assertFalse(d.seat_inbox)
        self.assertIsNone(d.wake)
        self.assertFalse(d.wake_worthy)

    def test_the_seats_own_quiet_mention_still_drops(self) -> None:
        c, d = self.route(msg(sender=10, content="%s @**Claude** please look" % MARKER, flags=["mentioned"]))
        self.assertTrue(c.no_wake and c.own)
        self.assertEqual(d.drop_reason, "own")
        self.assertFalse(d.seat_inbox)
        self.assertFalse(d.wake_worthy)


# --------------------------------------------------------------------------------------------
# AFC-949:  one chat's explicit lettered tag of a sibling chat of the same seat wakes that chat
# --------------------------------------------------------------------------------------------

HAIR = "\u200a"
#: The first line of msg 645874199 (Thu, Dec 3, 11:51 AM):  chat XY of CLAUDE tags chat XX, with the
#: fleet header's hair spaces.  Zulip flagged it `mentioned` for the CLAUDE bot, and no wake reached XX.
XY_TO_XX = "[CLAUDE:" + HAIR * 3 + "XY.1.S" + HAIR * 2 + "\U0001F4C1" + HAIR + "ST → @**Claude** XX]"
#: The first line of msg 645896492:  several recipients, the seat's own lettered mention last.
XY_TO_MANY = (
    "[CLAUDE:" + HAIR * 3 + "XY.1.S" + HAIR * 2 + "\U0001F4C1" + HAIR + "ST → @**Jet (OpenAI dot)**,"
    + HAIR * 2 + "@**Echo (Instinct)**," + HAIR * 2 + "@**Claude** XX]"
)
BODY = "\nForward for ST-4692, please pick this up."
MENTIONED = ["mentioned"]
#: Review inputs (PR #2854).  A header whose closing bracket is not on its first line:  a typo with a
#: markdown link later in the body, and a header that wraps.
UNCLOSED = "[CLAUDE: XY.1.S \U0001F4C1ST → @**Claude** XX\nplease look, see [PR](https://x.test/1)"
WRAPPED = "[CLAUDE: XY.1.S \U0001F4C1ST\n→ @**Claude** XX] please look"
#: The visible tag is XX;  a quote names XX first, and a code span names ZZ before the visible tag.
QUOTE_THEN_CODE = (
    "[CLAUDE: XY.1.S \U0001F4C1ST] update\n> @**Claude** XX earlier\nsee `@**Claude** ZZ`\n"
    "@**Claude** XX please look"
)
#: An indented ```quote block, which the router reads as a quote and the listener's check does not.
INDENTED_QUOTE = "[CLAUDE: XY.1.S \U0001F4C1ST] @**Claude** heads up\n- item\n  ```quote\n  @**Claude** XX\n  ```\n"
#: A quote that names ZZ, then a real tag of XX:  both ends leave the quote out.
QUOTED_ZZ_THEN_XX = "[CLAUDE: XY.1.S \U0001F4C1ST] update\n> @**Claude** ZZ earlier\n@**Claude** XX please look"
#: Second review inputs (PR #2854):  XX named only in code, after a bare mention of the seat.  The
#: router's `uncoded` takes an indented fence (in a list item) and a double-backtick span as code;
#: the listener's `outside_code` took neither.
SEE = "[CLAUDE: XY.1.S \U0001F4C1ST] @**Claude** see the example:\n"
INDENTED_FENCE = SEE + "- item\n  ```\n  @**Claude** XX please\n  ```\n"
DOUBLE_BACKTICK = SEE + "use ``@**Claude** XX`` to address one\n"
COLUMN_FENCE = SEE + "```\n@**Claude** XX please\n```\n"
TILDE_FENCE = SEE + "~~~\n@**Claude** XX please\n~~~\n"
#: GROK's bot is "Grok  (Build)" in the realm;  its wake router reads addresses as "Grok".
GROK_FULL = "Grok  (Build)"
GROK_ME = R.SeatIdentity("GROK", 1212597, GROK_FULL, "grok-build-bot@zulip.test")
GROK_HEADER = "[GROK: AB.1.S \U0001F4C1ST]"


def routed(content: str) -> str:
    """The post as the wake router reads it:  the wake's excerpt without its marker lines."""
    excerpt = A.routine_excerpt(content, nonce="0123456789abcdef", message_id=500)[0]
    return excerpt.split("\n", 1)[-1].rsplit("\n", 1)[0]


def own(content, **kw):
    """A post by the seat's own bot (id 10), flagged `mentioned` unless the test says otherwise."""
    kw.setdefault("flags", MENTIONED)
    kw.setdefault("email", "claude-bot@zulip.test")
    return msg(sender=10, content=content, **kw)


def router_ctx(**kw):
    """The context the daemon builds for a seat whose routine is the one wake router, on a new post."""
    kw.setdefault("seat_has_routine", True)
    kw.setdefault("own_cross_chat_wakes", True)
    return ctx(**kw)


class OwnCrossChatTests(unittest.TestCase):
    """Owner ruling (AFC-949):  "make sure that zulip tags of one's own platform DO wake it".  A post by one
    chat of a seat that @-mentions the seat with a DIFFERENT chat's letter wakes that chat.  Every other own
    post is still dropped as `own`, failing closed."""

    def test_the_owners_example_wakes_the_seat_once_as_a_peer(self) -> None:
        for name, first_line in (("one recipient", XY_TO_XX), ("several recipients", XY_TO_MANY)):
            with self.subTest(name):
                c, d = R.route(own(first_line + BODY), ME, router_ctx(), [])
                self.assertTrue(c.own and c.own_cross_chat and c.direct)
                self.assertFalse(c.eligible, "the seat's own bot never becomes an eligible sender")
                self.assertIn("own_cross_chat", c.labels())
                self.assertIn("own", c.labels(), "session hooks still skip the row as the seat's own")
                self.assertEqual((d.seat_inbox, d.wake, d.wake_block, d.drop_reason), (True, "peer", None, None))
                self.assertTrue(d.wake_worthy)
                self.assertFalse(d.wake_owner)
                self.assertIsNone(d.delivered_to)
                self.assertEqual(R.prefilter(c), ("peer", None))

    def test_plain_ascii_spaces_in_the_header_read_the_same(self) -> None:
        c, d = R.route(own("[CLAUDE: XY.1.S \U0001F4C1ST → @**Claude** XX] hi"), ME, router_ctx(), [])
        self.assertTrue(c.own_cross_chat)
        self.assertEqual(d.wake, "peer")

    def test_a_header_with_only_the_sending_chat_wakes_the_tagged_sibling(self) -> None:
        # AFC-1085:  a Zulip header needs no folder list, and such a post was dropped as `own`.
        folder = "[CLAUDE:" + HAIR * 3 + "XY.1.S" + HAIR * 2 + "\U0001F4C2" + HAIR + "FLEET]"
        for header in (
            "[CLAUDE:" + HAIR * 3 + "XY.1.S]",
            "[CLAUDE: XY.1.S]",
            "[CLAUDE: XY-1-S ]",
            "[CLAUDE: XY.1.S \U0001F4C1]",
            folder,
        ):
            content = header + "\n@**Claude** XX please look"
            with self.subTest(header=header):
                c, d = R.route(own(content), ME, router_ctx(own_cross_chat_text=routed(content)), [])
                self.assertTrue(c.own_cross_chat)
                self.assertEqual(d.wake, "peer")
                self.assertEqual(R.own_cross_chat_sender(routed(content), content, ME), "XY")

    def test_a_header_with_only_the_sending_chat_still_honors_the_quiet_marker(self) -> None:
        content = "\U0001F440 [CLAUDE: XY.1.S]\n@**Claude** XX no wake please"
        c, d = R.route(own(content), ME, router_ctx(own_cross_chat_text=routed(content)), [])
        self.assertFalse(c.own_cross_chat)
        self.assertEqual((d.wake, d.drop_reason), (None, "own"))

    def test_only_a_full_letter_token_makes_a_header_name_a_chat(self) -> None:
        for header in ("[CLAUDE]", "[CLAUDE: XY]", "[CLAUDE: XY.1]", "[CLAUDE: abc.1.S]", "[CLAUDE: XY.1.S see]"):
            with self.subTest(header=header):
                self.assertIsNone(R.leading_chat_header(header + " @**Claude** XX hi"))
        # The compact-intro parser is unchanged:  the CLI rebuilds headers from it.
        self.assertIsNone(R.parse_leading_compact_intro("[CLAUDE: XY.1.S] hi"))

    def test_a_folder_list_no_intro_accepts_does_not_hide_the_chat(self) -> None:
        for header in ("[CLAUDE: XY.1.S \U0001F4C1]", "[CLAUDE: XY.1.S \U0001F4C2 FLEET]"):
            with self.subTest(header=header):
                self.assertIsNone(R.parse_leading_compact_intro(header + " hi"))
                self.assertEqual(R.leading_chat_header(header + " hi")["thread"], ": XY.1.S")

    def test_the_topic_ledger_records_the_chat_behind_a_letter_only_header(self) -> None:
        for header in ("[CLAUDE: XY.3.S]", "[CLAUDE: XY.3.S \U0001F4C2 FLEET]"):
            with self.subTest(header=header):
                post = R.topic_post(msg(10, header + " claiming this"), seat="CLAUDE")
                self.assertEqual((post.letter, post.generation), ("XY", 3))

    def test_a_header_left_open_on_its_first_line_names_no_chat(self) -> None:
        content = "[CLAUDE: XY.1.S \U0001F4C1\nsee the list] @**Claude** XX hi"
        self.assertIsNone(R.leading_chat_header(content))

    def test_the_id_form_of_the_mention_and_a_body_mention_count_too(self) -> None:
        for content in (
            "[CLAUDE: XY.1.S \U0001F4C1ST] @**Claude|10** XX please look",
            "[CLAUDE: XY.1.S \U0001F4C1ST] status line\n@**Claude** XX can you take the review?",
            "[CLAUDE: XY.1.S \U0001F4C1ST] @**Claude** Claude XX please look",
        ):
            with self.subTest(content=content):
                c, d = R.route(own(content), ME, router_ctx(), [])
                self.assertTrue(c.own_cross_chat)
                self.assertEqual(d.wake, "peer")

    #: Every own post these tests wake on, as the listener sends it.
    WAKING = (
        XY_TO_XX + BODY,
        XY_TO_MANY + BODY,
        "[CLAUDE: XY.1.S \U0001F4C1ST → @**Claude** XX] hi",
        "[CLAUDE: XY-1-S \U0001F4C1ST → @**Claude** XX] hi",
        "[CLAUDE: XY.1.S \U0001F4C1ST] @**Claude|10** XX please look",
        "[CLAUDE: XY.1.S \U0001F4C1ST] status line\n@**Claude** XX can you take the review?",
        "[CLAUDE: XY.1.S \U0001F4C1ST] @**Claude** Claude XX please look",
        "[CLAUDE: XY.1.S \U0001F4C1ST] @**Claude** XX and @**Claude** ZZ, please",
    )

    def test_the_wake_router_reads_the_same_two_letters_from_what_the_listener_sends(self) -> None:
        # The listener reads the excerpt it sends with the wake router's own parsers
        # (own_cross_chat_sender), and the sender it finds is the `sender_letter` the body carries:
        # the router reads the address from that excerpt and the sender from that field alone.
        for content in self.WAKING:
            with self.subTest(content=content):
                c, d = R.route(own(content), ME, router_ctx(own_cross_chat_text=routed(content)), [])
                self.assertTrue(c.own_cross_chat)
                self.assertEqual(d.wake, "peer")
                excerpt = A.routine_excerpt(content, nonce="0123456789abcdef", message_id=500)[0]
                payload = {"wake_id": "w-1", "seat": "CLAUDE", "message_id": 500, "excerpt": excerpt}
                self.assertEqual(R.own_cross_chat_sender(excerpt, content, ME, body=payload), "XY")
                self.assertEqual(WR.wake_from_payload(payload, "Claude").sender_letter, "")
                wake = WR.wake_from_payload(dict(payload, sender_letter="XY"), "Claude")
                self.assertEqual((wake.letter, wake.sender_letter), ("XX", "XY"))

    def test_a_header_the_router_cuts_short_drops_as_own(self) -> None:
        # Review finding 2 (PR #2854):  the listener's compact-intro read crosses a line break, and the
        # router's header read does not.  A header that wraps, or lacks its `]`, gave the router no
        # sender, so it could pick the sender itself.  The listener now reads the router's header.
        for content in (UNCLOSED, WRAPPED):
            with self.subTest(content=content):
                sender_part, _ = WR.split_excerpt(routed(content))
                self.assertEqual(WR.header_sender_letter(sender_part, "CLAUDE"), "")
                c, d = R.route(own(content), ME, router_ctx(own_cross_chat_text=routed(content)), [])
                self.assertFalse(c.own_cross_chat)
                self.assertEqual((d.seat_inbox, d.wake, d.drop_reason), (False, None, "own"))

    def test_a_pair_named_only_in_a_quote_or_code_never_wakes(self) -> None:
        # Review finding 3:  the router reads code but not quotes, and takes an indented ```quote
        # fence as a quote, so it could address ZZ (named only in code) or nothing at all.  The
        # router's own read now decides, and its pair must also be a mention outside code and quotes.
        for name, content in (("a quote, then code", QUOTE_THEN_CODE), ("an indented quote", INDENTED_QUOTE)):
            with self.subTest(name):
                address = WR.letter_address_of({"excerpt": routed(content), "seat": "CLAUDE"}, "Claude")[0]
                self.assertIn(address, ("ZZ", ""), "the router's own read of the post")
                self.assertEqual(R.own_cross_chat_sender(routed(content), content, ME), "")
                c, d = R.route(own(content), ME, router_ctx(own_cross_chat_text=routed(content)), [])
                self.assertFalse(c.own_cross_chat)
                self.assertEqual((d.seat_inbox, d.wake, d.drop_reason), (False, None, "own"))
        # A quote the router also leaves out does not stop a real tag:  XX alone is addressed.
        c, d = R.route(own(QUOTED_ZZ_THEN_XX), ME, router_ctx(own_cross_chat_text=routed(QUOTED_ZZ_THEN_XX)), [])
        self.assertTrue(c.own_cross_chat)
        address = WR.letter_address_of({"excerpt": routed(QUOTED_ZZ_THEN_XX), "seat": "CLAUDE"}, "Claude")[0]
        self.assertEqual(address, "XX")

    def test_a_pair_named_only_in_code_under_either_reading_never_wakes(self) -> None:
        # Second review, finding 2:  the router's `uncoded` takes an indented fence and a
        # double-backtick span as code, and the listener's `outside_code` did not, so XX, named only
        # there, was marked, and the router (whose first address form reads code) woke XX.  The pair
        # must now be a mention outside code and quotes under both readings.
        for name, content in (
            ("an indented fence", INDENTED_FENCE),
            ("a double-backtick span", DOUBLE_BACKTICK),
            ("a column-0 fence", COLUMN_FENCE),
            ("a tilde fence", TILDE_FENCE),
        ):
            with self.subTest(name):
                address = WR.letter_address_of({"excerpt": routed(content), "seat": "CLAUDE"}, "Claude")[0]
                self.assertEqual(address, "XX", "the router reads the pair from the code")
                self.assertNotIn("@**Claude** XX", WR.uncoded(routed(content)), "the router's code reading")
                self.assertEqual(R.own_cross_chat_sender(routed(content), content, ME), "")
                c, d = R.route(own(content), ME, router_ctx(own_cross_chat_text=routed(content)), [])
                self.assertFalse(c.own_cross_chat)
                self.assertEqual((d.seat_inbox, d.wake, d.drop_reason), (False, None, "own"))

    def grok(self, content: str) -> tuple[str, str]:
        """GROK's own post:  the pair the listener marks as the sender ("" for none), and the letter
        GROK's wake router reads as the address from the body that would carry it."""
        excerpt = A.routine_excerpt(content, nonce="0123456789abcdef", message_id=500)[0]
        body = {"wake_id": "w-1", "seat": "GROK", "message_id": 500, "excerpt": excerpt}
        marked = R.own_cross_chat_sender(excerpt, content, GROK_ME, body=body)
        return marked, WR.wake_from_payload(body, grok_wake.MENTION).letter

    def test_grok_reads_the_address_with_its_routers_mention_name(self) -> None:
        # Second review, finding 1 (AFC-949):  the listener read the address with the bot's full
        # name, "Grok  (Build)", and GROK's router with its platform's mention name, "Grok", so the
        # listener marked tags the router read as no address, or as another pair named in plain text.
        # Both now read through the one function, `letter_address_of`, and since AFC-972 it also
        # reads a real mention of the bot's Zulip full name (WR.ZULIP_NAMES).  The real tag is the
        # address, and a plain pair named later never takes its place.
        tagged = GROK_HEADER + " @**%s** CD please look" % GROK_FULL
        self.assertEqual(self.grok(tagged), ("AB", "CD"))
        self.assertEqual(self.grok(tagged + "\nGrok EF, can you check too"), ("AB", "CD"))
        self.assertEqual(self.grok(tagged + "\nGrok CD, can you check too"), ("AB", "CD"))
        with_id = GROK_HEADER + " @**%s|1212597** CD please look" % GROK_FULL
        self.assertEqual(self.grok(with_id), ("AB", "CD"))
        # The text's order decides between the full name and the mention name.
        both = GROK_HEADER + " @**Grok** EF first, then @**%s** CD" % GROK_FULL
        self.assertEqual(self.grok(both)[1], "EF")

    def test_grok_full_name_tags_still_fail_closed(self) -> None:
        # The sending chat tagging itself, a tag only in code or in a quote, and the other Grok bot
        # (GROK-WEB, "Grok  (Web/iOS)") never mark a post.
        self.assertEqual(self.grok(GROK_HEADER + " @**%s** AB please look" % GROK_FULL)[0], "")
        coded = GROK_HEADER + " @**%s** see `@**%s** CD` for the form" % (GROK_FULL, GROK_FULL)
        self.assertEqual(self.grok(coded)[0], "")
        quoted = GROK_HEADER + " @**%s** see:\n> @**%s** CD please look\n" % (GROK_FULL, GROK_FULL)
        self.assertEqual(self.grok(quoted), ("", ""))
        web = GROK_HEADER + " @**%s** and @**Grok  (Web/iOS)** CD please look" % GROK_FULL
        self.assertEqual(self.grok(web), ("", ""))

    def test_a_peers_real_grok_tag_names_the_chat(self) -> None:
        # AFC-972:  before it, a peer's real `@**Grok  (Build)** CD` gave GROK's router no letter at
        # all, so the wake went by topic or recency, not to CD.  The header's mention item reads it
        # too.  GROK-WEB's bot is not GROK's.
        def letter(content: str) -> str:
            excerpt = A.routine_excerpt(content, nonce="0123456789abcdef", message_id=500)[0]
            body = {"wake_id": "w-1", "seat": "GROK", "message_id": 500, "excerpt": excerpt}
            return WR.wake_from_payload(body, grok_wake.MENTION).letter

        self.assertEqual(letter("[JET] @**%s** CD please look" % GROK_FULL), "CD")
        self.assertEqual(letter("[JET → @**%s** CD] please look" % GROK_FULL), "CD")
        self.assertEqual(letter("[JET → @_**%s** CD] please look" % GROK_FULL), "CD")
        self.assertEqual(letter("[JET] @**Grok  (Web/iOS)** CD please look"), "")
        self.assertEqual(letter("[JET → @**Grok  (Web/iOS)** CD] please look"), "")
        # The plain forms never take the full name.
        self.assertEqual(letter("[JET] Grok  (Build) CD, please look"), "")

    def test_every_routed_seat_reads_the_address_as_its_router_does(self) -> None:
        # The listener reads an own-seat tag's address with WR.MENTION_NAMES[seat];  each seat's
        # wake router reads it with its module's MENTION, which its builder hands over as
        # Platform.mention.  The table must name every seat of the platform table, each with the
        # module's own name, so both ends read the same pair.
        self.assertEqual(set(WR.MENTION_NAMES), set(wake_service.BUILDERS))
        for seat, builder in sorted(wake_service.BUILDERS.items()):
            with self.subTest(seat=seat):
                module = importlib.import_module(builder.module)
                self.assertEqual((module.SEAT, WR.MENTION_NAMES[seat]), (seat, module.MENTION))
                # The bot's Zulip full name, where it differs, is the module's ZULIP_NAME and the
                # router's ZULIP_NAMES entry alike (AFC-972).
                self.assertEqual(
                    WR.ZULIP_NAMES.get(module.MENTION, module.MENTION),
                    getattr(module, "ZULIP_NAME", module.MENTION),
                )
                me = R.SeatIdentity(seat, 77, module.MENTION, "bot@zulip.test")
                content = "[%s: XY.1.S \U0001F4C1ST] @**%s** XX please look" % (seat, module.MENTION)
                excerpt = A.routine_excerpt(content, nonce="0123456789abcdef", message_id=500)[0]
                body = {"wake_id": "w-1", "seat": seat, "message_id": 500, "excerpt": excerpt}
                self.assertEqual(R.own_cross_chat_sender(excerpt, content, me, body=body), "XY")
                listener = WR.letter_address_of(body, WR.MENTION_NAMES[seat])[0]
                wake = WR.wake_from_payload(dict(body, sender_letter="XY"), module.MENTION)
                self.assertEqual((listener, wake.letter, wake.sender_letter), ("XX", "XX", "XY"))
        # Every full name is a routed seat's, keyed by that seat's mention name.
        self.assertLessEqual(set(WR.ZULIP_NAMES), set(WR.MENTION_NAMES.values()))
        # A seat the router has no platform for never marks a post.
        stranger = R.SeatIdentity("NOPE", 78, "Nope", "nope-bot@zulip.test")
        content = "[NOPE: XY.1.S \U0001F4C1ST] @**Nope** XX please look"
        self.assertEqual(R.own_cross_chat_sender(routed(content), content, stranger), "")

    def test_a_tag_the_wake_excerpt_does_not_carry_wakes_nobody(self) -> None:
        # The daemon hands the router the post as the wake router will read it.  A tag that text does
        # not carry (cut off the end of a long post) is one the wake router would never read.
        content = "[CLAUDE: XY.1.S \U0001F4C1ST] long status\n" + "filler line\n" * 300 + "@**Claude** XX please"
        excerpt, cut = A.routine_excerpt(content, nonce="0123456789abcdef", message_id=500)
        self.assertTrue(cut)
        routed = excerpt.split("\n", 1)[-1].rsplit("\n", 1)[0]
        self.assertTrue(R.route(own(content), ME, router_ctx(), [])[0].own_cross_chat, "the control")
        c, d = R.route(own(content), ME, router_ctx(own_cross_chat_text=routed), [])
        self.assertFalse(c.own_cross_chat)
        self.assertEqual(d.drop_reason, "own")
        # A tag in the header's recipient list opens the excerpt, so a long post still wakes.
        long = XY_TO_XX + BODY + "\nfiller line" * 300
        excerpt, cut = A.routine_excerpt(long, nonce="0123456789abcdef", message_id=500)
        self.assertTrue(cut)
        routed = excerpt.split("\n", 1)[-1].rsplit("\n", 1)[0]
        self.assertTrue(R.route(own(long), ME, router_ctx(own_cross_chat_text=routed), [])[0].own_cross_chat)

    def test_two_sibling_letters_wake_once_for_the_first(self) -> None:
        # One post, one wake per seat, as for a peer's post:  the router addresses the first pair (XX).
        content = "[CLAUDE: XY.1.S \U0001F4C1ST] @**Claude** XX and @**Claude** ZZ, please"
        c, d = R.route(own(content), ME, router_ctx(), [])
        self.assertEqual((c.own_cross_chat, d.seat_inbox, d.wake), (True, True, "peer"))
        wake = WR.wake_from_payload({"wake_id": "w-1", "seat": "CLAUDE", "excerpt": content}, "Claude")
        self.assertEqual(wake.letter, "XX")

    def test_a_pair_the_router_would_read_first_from_code_drops_it(self) -> None:
        # The router's mention form reads code too and takes the first pair:  the listener does not send
        # a wake the router would address elsewhere.
        content = "[CLAUDE: XY.1.S \U0001F4C1ST] see `@**Claude** ZZ`, then @**Claude** XX please look"
        c, d = R.route(own(content), ME, router_ctx(), [])
        self.assertFalse(c.own_cross_chat)
        self.assertEqual((d.seat_inbox, d.wake, d.drop_reason), (False, None, "own"))

    def test_passive_sibling_items_are_unchanged(self) -> None:
        poster = lease("A", topics=[("simple-tools", "t")], posted=[500])
        sibling = lease("C", topics=[("simple-tools", "t")], prefix="[CLAUDE·bbbb2222")
        message = own(XY_TO_XX + BODY)
        c, d = R.route(message, ME, router_ctx(), [poster, sibling])
        self.assertEqual(d.lease_items, [("C", "passive", "sibling")])
        self.assertEqual((d.seat_inbox, d.wake), (True, "peer"))
        plain = R.route(message, ME, ctx(), [poster, sibling])[1]
        self.assertEqual(plain.lease_items, d.lease_items, "the sibling items are what they were before")
        self.assertEqual((plain.seat_inbox, plain.wake, plain.drop_reason), (False, None, None))

    def test_every_other_own_post_still_drops_as_own(self) -> None:
        header = "[CLAUDE: XY.1.S \U0001F4C1ST"
        cases = [
            ("the sender's own letter", own(header + " → @**Claude** XY] hi")),
            ("the sender's own letter beside another", own(header + " → @**Claude** XX, @**Claude** XY] hi")),
            ("the sender's own letter in a code span", own(header + " → @**Claude** XX] see `@**Claude** XY`")),
            ("a bare mention with no letter", own(header + " → @**Claude**] hi")),
            ("a bare mention, the letter only in code",
             own(header + "] @**Claude** hi\n```\n@**Claude** XX\n```")),
            ("a silent mention", own(header + " → @_**Claude** XX] hi")),
            ("a mention without Zulip's flag", own(XY_TO_XX + BODY, flags=[])),
            ("no compact header", own("@**Claude** XX please look")),
            ("a legacy session tag", own("[CLAUDE·aaaa1111] @**Claude** XX please look")),
            ("a header with no letter", own("[CLAUDE \U0001F4C1ST → @**Claude** XX] hi")),
            ("a header letter that is not two capitals",
             own("[CLAUDE: xy.1.S \U0001F4C1ST → @**Claude** XX] hi")),
            ("a header letter longer than a pair",
             own("[CLAUDE: XYZ.1.S \U0001F4C1ST → @**Claude** XX] hi")),
            ("a header of another seat", own("[CODEX: XY.1.M \U0001F4C1ST → @**Claude** XX] hi")),
            ("a lowercase letter after the mention", own(header + " → @**Claude** xx] hi")),
            ("a wake reply", own("[CLAUDE·wake] re=77 @**Claude** XX done")),
            ("a route page", own("[CLAUDE·route→CLAUDE] @**Claude** XX look")),
            ("a leading eyes marker", own("\U0001F440 " + XY_TO_XX + BODY)),
            ("a marker after the header", own(XY_TO_XX + " :eyes:" + BODY)),
            ("a stale post", own(XY_TO_XX + BODY, ts=NOW - 8000)),
            ("a presence topic", own(XY_TO_XX + BODY, topic="roll call")),
            ("an OWNER topic", own(XY_TO_XX + BODY, topic="OWNER AFC-12 Revive PR 761")),
            ("a channel-wide @all", own(XY_TO_XX + " @**all**" + BODY,
                                        flags=["mentioned", "wildcard_mentioned", "stream_wildcard_mentioned"])),
            ("a direct message", own(XY_TO_XX + BODY, dm=True)),
        ]
        for name, message in cases:
            with self.subTest(name):
                c, d = R.route(message, ME, router_ctx(), [])
                self.assertFalse(c.own_cross_chat)
                self.assertNotIn("own_cross_chat", c.labels())
                self.assertEqual(R.prefilter(c), (None, "own"))
                self.assertEqual((d.seat_inbox, d.wake, d.drop_reason), (False, None, "own"))
                self.assertFalse(d.wake_worthy)

    def test_it_never_fires_unless_the_daemon_asks_for_it(self) -> None:
        # The flag is off by default:  every caller but a new post to a seat whose routine is the one wake
        # router (daemon._route) keeps the old rule, an edit, a redrive and a trigger re-read included.
        self.assertFalse(ctx().own_cross_chat_wakes)
        for options in ({}, {"seat_has_routine": True}, {"own_cross_chat_wakes": False, "seat_has_routine": True}):
            with self.subTest(options=options):
                c, d = R.route(own(XY_TO_XX + BODY), ME, ctx(**options), [])
                self.assertFalse(c.own_cross_chat)
                self.assertEqual((d.seat_inbox, d.wake, d.drop_reason), (False, None, "own"))

    def test_an_untagged_own_post_never_links_a_sibling_chat_by_reply(self) -> None:
        ledger = R.TopicLedger()
        ledger.record(topic_key("simple-tools", "t"), R.TopicPost(400, 10, "CLAUDE", "XX", frozenset({"CODEX"})))
        c, d = R.route(own("[CLAUDE: XY.1.S \U0001F4C1ST] done", flags=[]), ME, router_ctx(topic_ledger=ledger), [])
        self.assertIsNone(c.reply_to_chat)
        self.assertFalse(c.own_cross_chat)
        self.assertEqual((d.seat_inbox, d.wake, d.linked_by, d.drop_reason), (False, None, None, "own"))

    def test_a_peer_post_is_unchanged_by_the_flag(self) -> None:
        message = msg(content="[CODEX: BB.1.M \U0001F4C1ST → @**Claude** XX] hi", flags=MENTIONED)
        with_flag = R.route(message, ME, router_ctx(), [])
        without = R.route(message, ME, ctx(seat_has_routine=True), [])
        self.assertFalse(with_flag[0].own_cross_chat)
        self.assertEqual(with_flag[1].describe(), without[1].describe())
        self.assertEqual(with_flag[0].labels(), without[0].labels())


class OwnSeatMixedVersions(unittest.TestCase):
    """AFC-972:  a listener and a wake router of different versions never send one chat's tag of a
    sibling to a pair the listener did not validate.  The listener and the router are released
    separately, so both mixes happen:  a new listener with an old router, and an old listener with a
    new router, including after either side is rolled back.

    The old code is modelled by the new code with `WR.ZULIP_NAMES` emptied, the one way its address
    read differs:  an old listener validates with the mention name alone and sends no `letter`;  an
    old router reads the body's `letter` first, then the text with the mention name alone, and has no
    rule of its own for a marked wake's letter."""

    POSTS = {
        "full CD": GROK_HEADER + " @**%s** CD please look" % GROK_FULL,
        "full CD, short EF": GROK_HEADER + " @**%s** CD please look\n@**Grok** EF too" % GROK_FULL,
        "full CD, plain EF": GROK_HEADER + " @**%s** CD please look\nGrok EF, can you check too" % GROK_FULL,
        "short EF, full CD": GROK_HEADER + " @**Grok** EF first\n@**%s** CD please look" % GROK_FULL,
        "full EF, short CD, full CD": GROK_HEADER
        + " @**%s** EF\n@**Grok** CD\n@**%s** CD please" % (GROK_FULL, GROK_FULL),
        "full CD.2": GROK_HEADER + " @**%s** CD.2 please look" % GROK_FULL,
    }

    def body(self, content: str) -> tuple[str, dict]:
        excerpt = A.routine_excerpt(content, nonce="0123456789abcdef", message_id=500)[0]
        return excerpt, {"wake_id": "w-1", "seat": "GROK", "message_id": 500, "excerpt": excerpt}

    def new_listener(self, content: str) -> tuple[str, dict]:
        """The pair the listener validated ("" for none) and the body it sends, as the daemon writes
        it (daemon._mark_own_cross_chat)."""
        excerpt, body = self.body(content)
        tag = R.own_cross_chat_tag(excerpt, content, GROK_ME, body=body)
        if tag is None:
            return "", body
        sender, address, generation = tag
        body["sender_letter"] = sender
        body["letter"] = address if generation is None else "%s.%d" % (address, generation)
        return address, body

    def old_listener(self, content: str) -> tuple[str, dict]:
        excerpt, body = self.body(content)
        with mock.patch.dict(WR.ZULIP_NAMES, clear=True):
            tag = R.own_cross_chat_tag(excerpt, content, GROK_ME, body=body)
        if tag is None:
            return "", body
        body["sender_letter"] = tag[0]
        return tag[1], body

    @staticmethod
    def old_router(body: dict) -> str:
        with mock.patch.dict(WR.ZULIP_NAMES, clear=True):
            return WR.letter_address_of(body, grok_wake.MENTION)[0]

    @staticmethod
    def new_router(body: dict) -> str:
        return WR.wake_from_payload(body, grok_wake.MENTION).letter

    def test_the_router_picks_the_validated_pair_or_nobody_in_every_mix(self) -> None:
        for name, content in self.POSTS.items():
            for lname, listener in (("new", self.new_listener), ("old", self.old_listener)):
                validated, body = listener(content)
                if not validated:
                    continue  # nothing is marked, so the post is dropped as `own`
                for rname, router in (("new", self.new_router), ("old", self.old_router)):
                    with self.subTest(post=name, listener=lname, router=rname):
                        self.assertIn(router(body), (validated, ""))

    def test_each_mix_reads_as_expected(self) -> None:
        cases = {
            # post:  (new listener's pair, old listener's pair, new router after the old listener)
            "full CD": ("CD", "", None),
            "full CD, short EF": ("CD", "", None),
            "full CD, plain EF": ("CD", "", None),
            "short EF, full CD": ("", "", None),
            "full EF, short CD, full CD": ("EF", "CD", ""),
            "full CD.2": ("CD", "", None),
        }
        for name, (new_pair, old_pair, after_old) in cases.items():
            with self.subTest(post=name):
                content = self.POSTS[name]
                validated, body = self.new_listener(content)
                self.assertEqual(validated, new_pair)
                if new_pair:
                    # Bound:  both routers take exactly the validated pair.
                    self.assertEqual((self.old_router(body), self.new_router(body)), (new_pair, new_pair))
                validated, body = self.old_listener(content)
                self.assertEqual(validated, old_pair)
                if old_pair:
                    self.assertEqual(self.old_router(body), old_pair)
                    self.assertEqual(self.new_router(body), after_old)

    def test_a_named_generation_is_bound_with_its_pair(self) -> None:
        _, body = self.new_listener(self.POSTS["full CD.2"])
        self.assertEqual(body["letter"], "CD.2")
        wake = WR.wake_from_payload(body, grok_wake.MENTION)
        self.assertEqual((wake.letter, wake.generation, wake.sender_letter), ("CD", 2, "AB"))

    def test_an_old_listeners_claude_sibling_tag_still_reads_the_same_on_a_new_router(self) -> None:
        # CLAUDE's Zulip name is its mention name:  the versions read alike, nothing is paused.
        me = R.SeatIdentity("CLAUDE", 10, "Claude", "claude-bot@zulip.test")
        content = "[CLAUDE: XY.1.S \U0001F4C1ST] @**Claude** XX please look\n@**Claude** XZ later"
        excerpt = A.routine_excerpt(content, nonce="0123456789abcdef", message_id=500)[0]
        body = {"wake_id": "w-1", "seat": "CLAUDE", "message_id": 500, "excerpt": excerpt}
        with mock.patch.dict(WR.ZULIP_NAMES, clear=True):
            tag = R.own_cross_chat_tag(excerpt, content, me, body=body)
        self.assertEqual(tag, ("XY", "XX", None))
        body["sender_letter"] = "XY"
        self.assertEqual(WR.wake_from_payload(body, "Claude").letter, "XX")

