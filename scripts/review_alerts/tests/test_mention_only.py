"""A seat with no native session (WISE) is alerted by one Side-Chats mention, never a router wake."""

import tempfile
import unittest
from unittest import mock

from review_alerts import messages
from review_alerts.tests import test_review_alerts as fixtures


def wise_owner(**over):
    row = {
        "seat": "WISE",
        "repo": fixtures.REPO,
        "number": 7,
        "confirmed": True,
        "source": "open_pr",
        "ts": "2026-11-21T00:00:00Z",
    }
    row.update(over)
    return row


class MentionOnlySeat(unittest.TestCase):
    def service(self, directory, owner, read, poster):
        svc = fixtures.ServiceCycleTests._service(
            self, directory, [owner], read, fixtures.FakeRouter()
        )
        svc.seat_map = {"claude": "CLAUDE", "wise": "WISE", "WISE": "WISE"}
        svc.message_poster = poster
        # A real binder would hold a WISE row (no native origin):  it must not be consulted.
        svc.origin_binder = mock.Mock(side_effect=AssertionError("binder must not run"))
        return svc

    def seeded(self, directory, poster, read_after):
        svc = self.service(
            directory,
            wise_owner(ts="2026-11-21T02:00:00Z"),
            fixtures.FakeRead(reviews=[fixtures.kody_review(50)]),
            poster,
        )
        svc.cycle()
        svc.gh = read_after
        return svc

    def test_finding_posts_one_mention_with_no_router_wake(self):
        poster = mock.Mock(return_value=900)
        with tempfile.TemporaryDirectory() as directory:
            svc = self.seeded(
                directory,
                poster,
                fixtures.FakeRead(reviews=[fixtures.kody_review(50), fixtures.kody_review(51)]),
            )
            counts = svc.cycle()
            self.assertEqual(counts["events"], 1)
            self.assertEqual(svc.router.submitted, [])
            poster.assert_called_once()
            owner_arg = poster.call_args.args[0]
            self.assertEqual(owner_arg["_review_origin"]["seat"], "WISE")
            self.assertEqual(owner_arg["_review_origin"]["platform"], "instinct")
            self.assertEqual(len(svc.store.held()), 0)
            self.assertEqual(svc.store.pending(), [])
            # The same event never mentions twice.
            svc.cycle()
            poster.assert_called_once()

    def test_unresolved_destination_stays_pending_and_retries(self):
        poster = mock.Mock(side_effect=messages.MessageDestinationUnresolved())
        with tempfile.TemporaryDirectory() as directory:
            svc = self.seeded(
                directory,
                poster,
                fixtures.FakeRead(reviews=[fixtures.kody_review(50), fixtures.kody_review(51)]),
            )
            svc.cycle()
            self.assertEqual(len(svc.store.pending()), 1)
            poster.side_effect = None
            poster.return_value = 901
            svc.cycle()
            self.assertEqual(svc.store.pending(), [])
            self.assertEqual(svc.router.submitted, [])

    def test_with_the_zulip_fallback_off_a_mention_only_seat_still_posts_and_retries(self):
        """AFC-976:  RA_ZULIP_FALLBACK off removes the Zulip fallback, not the post of a seat
        that has no chat to wake."""
        poster = mock.Mock(side_effect=messages.MessageDestinationUnresolved())
        with tempfile.TemporaryDirectory() as directory:
            svc = self.seeded(
                directory,
                poster,
                fixtures.FakeRead(reviews=[fixtures.kody_review(50), fixtures.kody_review(51)]),
            )
            svc.zulip_fallback = False
            svc.cycle()
            self.assertEqual(len(svc.store.pending()), 1)
            tried = poster.call_count  # the same as with the switch on
            poster.side_effect = None
            poster.return_value = 906
            svc.cycle()
            self.assertEqual(poster.call_count, tried + 1)
            self.assertEqual(svc.store.pending(), [])
            self.assertEqual(svc.store.held(), [])
            self.assertEqual(svc.router.submitted, [])

    def test_unconfigured_poster_holds_visibly(self):
        with tempfile.TemporaryDirectory() as directory:
            svc = self.seeded(
                directory,
                None,
                fixtures.FakeRead(reviews=[fixtures.kody_review(50), fixtures.kody_review(51)]),
            )
            svc.cycle()
            self.assertEqual(svc.store.held()[0]["reason"], "operator-message-unconfigured")

    def test_every_exempt_seat_and_any_unmapped_seat_uses_the_mention_route(self):
        from review_alerts import service

        for slug in ("ECHO", "GROK-BOT", "JET", "JET-CHAT", "MA", "WISE", "wise", "ma"):
            self.assertTrue(service.is_mention_only({"seat": slug}), slug)
        self.assertTrue(service.is_mention_only({"seat": "newseat"}, {"claude": "CLAUDE"}))
        self.assertFalse(service.is_mention_only({"seat": "claude"}, {"claude": "CLAUDE"}))

    def test_publisher_relay_slug_mentions_its_own_bot_and_never_wakes(self):
        from simple_tools.identity import seat_tag_for

        from review_alerts import service

        gb = dict(
            user_id=101, email="publisher-grok-bot@example.invalid", is_active=True, is_bot=True
        )
        bf = dict(
            user_id=102, email="bf-publisher-bot@example.invalid", is_active=True, is_bot=True
        )

        def resolve(origin):
            client = mock.Mock()
            client.get.side_effect = [
                {"subscriptions": [{"stream_id": 3, "subscribers": [101, 102]}]},
                {"members": [bf, gb]},
            ]
            return messages.side_chats_destination(client, origin, seat_tag_for, 3, "+".join)

        for slug in ("swu-gb-publisher", "SWU-GB-PUBLISHER"):
            with self.subTest(slug=slug), tempfile.TemporaryDirectory() as directory:
                send = mock.Mock(return_value={"id": 906})
                poster = messages.OperatorMessages(send, resolve).post
                svc = self.service(
                    directory,
                    wise_owner(seat=slug, ts="2026-11-21T02:00:00Z"),
                    fixtures.FakeRead(reviews=[fixtures.kody_review(50)]),
                    poster,
                )
                svc.cycle()
                svc.gh = fixtures.FakeRead(
                    reviews=[fixtures.kody_review(50), fixtures.kody_review(51)]
                )
                svc.cycle()
                svc.cycle()
                send.assert_called_once()
                post = send.call_args.args[0]
                self.assertEqual(post["topic"], "OPERATOR+GB-PUBLISHER")
                self.assertIn("@**GB-PUBLISHER|101**", post["content"])
                self.assertNotIn("|102**", post["content"])
                self.assertEqual(svc.router.submitted, [])
                svc.origin_binder.assert_not_called()
                self.assertEqual(svc.store.pending(), [])

        # Don't infer identities for neighboring App slugs or change the native seat map.
        self.assertEqual(
            service.mention_origin({"seat": "swu-bf-publisher"})["seat"], "SWU-BF-PUBLISHER"
        )
        self.assertEqual(service.seat_for("swu-gb-publisher", {}), "")

    def test_wise_app_slug_mentions_the_wise_bot(self):
        from review_alerts import service

        # swu-wise is WISE's App slug and is not in RA_SEAT_MAP_JSON, so without the
        # alias the destination was the raw slug and every alert waited as bot-not-found.
        for slug in ("swu-wise", "SWU-WISE"):
            owner = {"seat": slug}
            self.assertTrue(service.is_mention_only(owner, {"swu-echo": "ECHO"}))
            self.assertEqual(service.mention_origin(owner, {"swu-echo": "ECHO"})["seat"], "WISE")

    def test_exempt_seats_match_session_ids(self):
        import pathlib
        import re

        from review_alerts import service

        src = (pathlib.Path(__file__).parents[2] / "simple_tools" / "session_ids.py").read_text()
        listed = re.search(r"EXEMPT_SEATS = \[(.*?)\]", src).group(1)
        self.assertEqual(set(re.findall(r'"([^"]+)"', listed)), set(service.MENTION_ONLY_SEATS))

    def test_mapped_seat_with_no_native_origin_falls_back_to_mention(self):
        from review_alerts.operator_pr_origin import Held

        poster = mock.Mock(return_value=902)
        with tempfile.TemporaryDirectory() as directory:
            svc = self.service(
                directory,
                fixtures.claimed_owner(origin_session_claim=None),
                fixtures.FakeRead(reviews=[fixtures.kody_review(50)]),
                poster,
            )
            svc.origin_binder = mock.Mock(side_effect=Held("no-native-origin"))
            svc.owners_path = svc.owners_path
            svc.cycle()
            svc.gh = fixtures.FakeRead(reviews=[fixtures.kody_review(50), fixtures.kody_review(51)])
            svc.cycle()
            poster.assert_called_once()
            self.assertEqual(svc.router.submitted, [])

    def test_mapped_seat_with_no_platform_falls_back_to_mention(self):
        """AFC-971:  a seat that is mapped in RA_SEAT_MAP_JSON but has no entry in
        RA_PLATFORM_MAP_JSON has no registry platform to bind in.  Its alert is a Side-Chats
        mention of its bot, not a silent binding hold, and the fallback is counted."""
        from review_alerts.operator_pr_origin import Held

        poster = mock.Mock(return_value=904)
        with tempfile.TemporaryDirectory() as directory:
            svc = self.service(
                directory,
                fixtures.claimed_owner(),
                fixtures.FakeRead(reviews=[fixtures.kody_review(50)]),
                poster,
            )
            svc.origin_binder = mock.Mock(side_effect=Held("platform-not-configured"))
            first = svc.cycle()
            self.assertEqual(first["mention_fallback"], 1)
            self.assertEqual(svc.binding_holds, {})
            svc.gh = fixtures.FakeRead(reviews=[fixtures.kody_review(50), fixtures.kody_review(51)])
            second = svc.cycle()
            self.assertEqual(second["mention_fallback"], 1)
            poster.assert_called_once()
            origin = poster.call_args.args[0]["_review_origin"]
            self.assertEqual(origin["seat"], "CLAUDE")  # the mapped tag, never the raw slug
            self.assertEqual(origin["platform"], "instinct")
            self.assertEqual(svc.router.submitted, [])
            self.assertEqual(svc.store.held(), [])

    def test_mention_only_by_design_is_not_counted_as_a_fallback(self):
        poster = mock.Mock(return_value=905)
        with tempfile.TemporaryDirectory() as directory:
            svc = self.service(
                directory,
                wise_owner(ts="2026-11-21T02:00:00Z"),
                fixtures.FakeRead(reviews=[fixtures.kody_review(50)]),
                poster,
            )
            self.assertEqual(svc.cycle()["mention_fallback"], 0)

    def test_transient_binder_hold_still_holds_and_does_not_mention(self):
        from review_alerts.operator_pr_origin import Held

        poster = mock.Mock(return_value=903)
        with tempfile.TemporaryDirectory() as directory:
            svc = self.service(
                directory,
                fixtures.claimed_owner(),
                fixtures.FakeRead(reviews=[fixtures.kody_review(50)]),
                poster,
            )
            svc.origin_binder = mock.Mock(side_effect=Held("registry-unavailable"))
            counts = svc.cycle()
            self.assertEqual(counts["held"], 1)
            self.assertEqual(counts["mention_fallback"], 0)
            poster.assert_not_called()

    def test_other_seats_still_need_native_origin(self):
        self.assertFalse(
            __import__("review_alerts.service", fromlist=["x"]).is_mention_only({"seat": "claude"})
        )


if __name__ == "__main__":
    unittest.main()
