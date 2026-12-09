"""Operator message is durable before the existing exact-origin wake."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from review_alerts import events, messages, service, wakes
from review_alerts.tests import test_review_alerts as fixtures


class MessageDelivery(unittest.TestCase):
    def runner(self, directory, poster):
        router = fixtures.FakeRouter()
        svc = fixtures.ServiceCycleTests._service(
            self,
            directory,
            [fixtures.claimed_owner()],
            fixtures.FakeRead(reviews=[fixtures.kody_review(51)]),
            router,
        )
        svc.message_poster = poster
        return svc, router

    def test_message_precedes_wake_and_id_survives_reload(self):
        with tempfile.TemporaryDirectory() as d:
            order = []

            def post(*args):
                order.append("message")
                return 321

            svc, router = self.runner(d, post)
            original = router.submit

            def submit(*args, **kw):
                order.append("wake")
                persisted = events.EventStore(svc.store._path)
                record = persisted.get(fixtures.REPO, 7, "review_submitted", "51")
                self.assertEqual(record["message_id"], 321)
                return original(*args, **kw)

            router.submit = submit
            svc.cycle()
            svc.store = events.EventStore(svc.store._path)
            svc.cycle()
            self.assertEqual(order, ["message", "wake"])
            self.assertEqual(router.submitted[0]["message_id"], 321)
            self.assertEqual(router.submitted[0]["session"], fixtures.SESSION)
            self.assertEqual(router.submitted[0]["generation"], 3)

    def test_lost_wake_answer_reuses_message_and_wake(self):
        with tempfile.TemporaryDirectory() as d:
            poster = mock.Mock(return_value=321)
            svc, router = self.runner(d, poster)
            router.fail_submit = wakes.WakeRetryable("lost answer")
            svc.cycle()
            (pending,) = svc.store.pending()
            router.fail_submit = None
            svc.cycle()
            poster.assert_called_once()
            self.assertEqual(router.submitted[0]["wake_id"], pending["wake_id"])
            self.assertEqual(router.submitted[0]["message_id"], 321)

    def test_certain_undelivered_redrive_reuses_message(self):
        with tempfile.TemporaryDirectory() as d:
            poster = mock.Mock(return_value=321)
            svc, router = self.runner(d, poster)
            svc.cycle()
            first = router.submitted[0]["wake_id"]
            router.receipts[first] = dict(delivered=False, code="required-pr-unbound")
            svc.cycle()
            poster.assert_called_once()
            self.assertNotEqual(router.submitted[-1]["wake_id"], first)
            self.assertEqual(router.submitted[-1]["message_id"], 321)

    def test_uncertain_message_holds_without_wake_or_repost(self):
        for result in (None, 0, True, "321"):
            with self.subTest(result=result), tempfile.TemporaryDirectory() as d:
                poster = mock.Mock(return_value=result)
                svc, router = self.runner(d, poster)
                svc.cycle()
                svc.cycle()
                poster.assert_called_once()
                self.assertEqual(router.submitted, [])
                self.assertEqual(svc.store.held()[0]["reason"], "operator-message-outcome-unknown")
        with tempfile.TemporaryDirectory() as d:
            poster = mock.Mock(side_effect=OSError("response lost"))
            svc, router = self.runner(d, poster)
            svc.cycle()
            svc.cycle()
            poster.assert_called_once()
            self.assertEqual(router.submitted, [])

    def test_definite_presend_unavailability_can_resume(self):
        with tempfile.TemporaryDirectory() as d:
            poster = mock.Mock(side_effect=messages.MessageRetryable("not posted"))
            svc, router = self.runner(d, poster)
            svc.cycle()
            self.assertEqual(router.submitted, [])
            poster.side_effect = None
            poster.return_value = 321
            svc.cycle()
            self.assertEqual(router.submitted[0]["message_id"], 321)

    def test_crash_after_post_intent_is_unknown_not_reposted(self):
        with tempfile.TemporaryDirectory() as d:
            poster = mock.Mock(side_effect=SystemExit("crash"))
            svc, router = self.runner(d, poster)
            with self.assertRaises(SystemExit):
                svc.cycle()
            svc.store = events.EventStore(svc.store._path)
            svc.cycle()
            poster.assert_called_once()
            self.assertEqual(router.submitted, [])
            self.assertEqual(svc.store.held()[0]["reason"], "operator-message-outcome-unknown")

    def test_crash_after_recorded_message_resumes_without_posting_again(self):
        with tempfile.TemporaryDirectory() as d:
            poster = mock.Mock(return_value=321)
            svc, router = self.runner(d, poster)
            router.submit = mock.Mock(side_effect=SystemExit("crash"))
            with self.assertRaises(SystemExit):
                svc.cycle()
            svc.store = events.EventStore(svc.store._path)
            router.submit = fixtures.FakeRouter.submit.__get__(router)
            svc.cycle()
            poster.assert_called_once()
            self.assertEqual(router.submitted[0]["message_id"], 321)

    def test_missing_callback_or_binding_never_posts_or_wakes(self):
        with tempfile.TemporaryDirectory() as d:
            svc, router = self.runner(d, None)
            svc.cycle()
            self.assertEqual(router.submitted, [])
            self.assertEqual(svc.store.held()[0]["reason"], "operator-message-unconfigured")
        with tempfile.TemporaryDirectory() as d:
            poster = mock.Mock(return_value=321)
            svc, router = self.runner(d, poster)
            svc.origin_binder = mock.Mock(side_effect=RuntimeError("binding unavailable"))
            svc.cycle()
            poster.assert_not_called()
            self.assertEqual(router.submitted, [])

    def test_legacy_pending_wake_without_message_is_visible_hold(self):
        with tempfile.TemporaryDirectory() as d:
            svc, router = self.runner(d, mock.Mock(return_value=321))
            svc.cycle()
            (row,) = svc.store.pending()
            row.pop("message_id")
            # Model an old journal written before real message IDs existed.
            import json
            from pathlib import Path

            Path(svc.store._path).write_text(json.dumps(row) + "\n")
            svc.store = events.EventStore(svc.store._path)
            svc.cycle()
            self.assertEqual(svc.store.held()[0]["reason"], "legacy-wake-without-message")
            self.assertEqual(len(router.submitted), 1)

    def test_real_wake_client_serializes_message_id(self):
        client = wakes.WakeClient("http://127.0.0.1:9", lambda: "fixture")
        client._call = mock.Mock(return_value=(202, {"accepted": True}))
        client.submit(
            "CLAUDE",
            "ra-message",
            fixtures.SESSION,
            "AB",
            3,
            fixtures.REPO + "#7",
            "review",
            "",
            message_id=321,
        )
        self.assertEqual(client._call.call_args.args[2]["message_id"], 321)

    def destination_fixture(self, **changes):
        origin = dict(
            seat="CLAUDE",
            platform="claude",
            verified_host="server",
            profile_scope="profile",
            session=fixtures.SESSION,
        )
        stream = dict(stream_id=646987, name="renamed-by-admin", subscribers=[123])
        bot = dict(user_id=123, email="claude-bot@example.invalid", is_bot=True, is_active=True)
        client = mock.Mock()
        streams = changes.get("streams", [stream])
        bots = changes.get("bots", [bot])
        client.get.side_effect = [{"subscriptions": streams}, {"members": bots}]

        def resolve(value):
            return messages.side_chats_destination(
                client,
                value,
                lambda row: "CLAUDE",
                646987,
                lambda seats: " <-> ".join(sorted(seats)),
            )

        return origin, client, resolve

    def test_operator_poster_uses_existing_side_chats_and_only_owner_mention(self):
        origin, client, resolve = self.destination_fixture()
        send = mock.Mock(return_value={"id": 321})
        poster = messages.OperatorMessages(send, resolve)
        event = dict(
            repo=fixtures.REPO,
            number=7,
            kind="review_submitted",
            summary="untrusted summary should not be posted",
            head_matches=True,
        )
        self.assertEqual(poster.post({"_review_origin": origin}, event, ""), 321)
        self.assertEqual(
            client.get.call_args_list,
            [
                mock.call("users/me/subscriptions", {"include_subscribers": "true"}),
                mock.call("users"),
            ],
        )
        params = send.call_args.args[0]
        self.assertEqual(params["type"], "stream")
        self.assertEqual(params["to"], "646987")
        self.assertEqual(params["topic"], "CLAUDE <-> OPERATOR")
        self.assertEqual(
            params["content"], "@**CLAUDE|123** %s#7: review completed" % fixtures.REPO
        )
        client.post.assert_not_called()

    def test_current_stream_and_exact_active_bot_membership_are_required(self):
        bot = dict(user_id=123, is_bot=True, is_active=True)
        stream = dict(stream_id=646987, subscribers=[123])
        cases = [
            dict(streams=[]),
            dict(streams=[dict(stream, stream_id=9)]),
            dict(streams=[dict(stream, is_archived=True)]),
            dict(streams=[dict(stream, subscribers=[])]),
            dict(streams=[dict(stream, subscribers=["123"])]),
            dict(streams=[dict(stream, subscribers=None)]),
            dict(streams=[stream, stream]),
            dict(bots=[]),
            dict(bots=[bot, bot]),
            dict(bots=[dict(bot, is_bot=False)]),
            dict(bots=[dict(bot, is_active=False)]),
            dict(bots=[dict(bot, user_id=True)]),
        ]
        for changes in cases:
            with self.subTest(changes=changes):
                origin, client, resolve = self.destination_fixture(**changes)
                send = mock.Mock()
                poster = messages.OperatorMessages(send, resolve)
                with self.assertRaises(messages.MessageDestinationUnresolved):
                    poster.post({"_review_origin": origin}, {}, "")
                send.assert_not_called()

    def test_no_origin_or_metadata_error_never_posts(self):
        for invalid in (None, {}, dict(seat="CLAUDE")):
            origin, client, resolve = self.destination_fixture()
            send = mock.Mock()
            with self.assertRaises(messages.MessageDestinationUnresolved):
                messages.OperatorMessages(send, resolve).post({"_review_origin": invalid}, {}, "")
            send.assert_not_called()
            client.get.assert_not_called()
        origin, client, resolve = self.destination_fixture()
        client.get.side_effect = OSError("metadata unavailable")
        send = mock.Mock()
        with self.assertRaises(messages.MessageDestinationUnresolved):
            messages.OperatorMessages(send, resolve).post({"_review_origin": origin}, {}, "")
        send.assert_not_called()

    def test_findings_check_and_old_head_are_factual_without_review_body(self):
        for kind, status in (
            ("findings_added", "new review findings"),
            ("review_completed", "review check completed"),
            ("ci_failed", "CI checks failed on the current head"),
            ("merge_blocked", "the PR is blocked from merging"),
        ):
            origin, client, resolve = self.destination_fixture()
            send = mock.Mock(return_value={"id": 321})
            event = dict(
                repo=fixtures.REPO,
                number=7,
                kind=kind,
                head_matches=False,
                body="must not disclose",
                summary="must not disclose",
            )
            messages.OperatorMessages(send, resolve).post({"_review_origin": origin}, event, "")
            content = send.call_args.args[0]["content"]
            self.assertIn(status, content)
            self.assertIn("older PR head", content)
            self.assertNotIn("must not disclose", content)

    def test_destination_hold_can_recover_without_wake(self):
        with tempfile.TemporaryDirectory() as d:
            poster = mock.Mock(side_effect=messages.MessageDestinationUnresolved())
            svc, router = self.runner(d, poster)
            svc.cycle()
            self.assertEqual(router.submitted, [])
            self.assertEqual(
                svc.store.pending()[0]["reason"], "operator-message-destination-unresolved"
            )
            poster.side_effect = None
            poster.return_value = 321
            svc.cycle()
            self.assertEqual(router.submitted[0]["message_id"], 321)

    def test_each_failed_destination_check_names_itself(self):
        """AFC-971:  292 alerts sat unresolved for six days because every failed check
        raised the same bare exception.  Each check now carries its own fixed code."""
        bot = dict(user_id=123, is_bot=True, is_active=True)
        stream = dict(stream_id=646987, subscribers=[123])
        cases = [
            (dict(streams=[]), "stream-not-subscribed"),
            (dict(streams=[dict(stream, stream_id=9)]), "stream-not-subscribed"),
            (dict(streams=[dict(stream, is_archived=True)]), "stream-not-subscribed"),
            (dict(streams=[stream, stream]), "stream-ambiguous"),
            (dict(streams=[dict(stream, subscribers=None)]), "subscribers-unavailable"),
            # The bot checks name the origin seat that was looked up (fixture seat CLAUDE).
            (dict(streams=[dict(stream, subscribers=[999])]), "bot-not-subscribed:CLAUDE"),
            (dict(bots=[]), "bot-not-found:CLAUDE"),
            (dict(bots=[bot, bot]), "bot-ambiguous:CLAUDE"),
        ]
        for changes, expected in cases:
            with self.subTest(changes=changes):
                origin, client, resolve = self.destination_fixture(**changes)
                poster = messages.OperatorMessages(mock.Mock(), resolve)
                with self.assertRaises(messages.MessageDestinationUnresolved) as caught:
                    poster.post({"_review_origin": origin}, {}, "")
                self.assertEqual(caught.exception.code, expected)
        origin, client, resolve = self.destination_fixture()
        with self.assertRaises(messages.MessageDestinationUnresolved) as caught:
            messages.OperatorMessages(mock.Mock(), resolve).post({"_review_origin": None}, {}, "")
        self.assertEqual(caught.exception.code, "origin-invalid")

    def test_a_failed_read_names_its_class_and_status_but_never_its_text(self):
        class Refused(Exception):
            status = 403

        class Slow(Exception):
            timeout = True
            code = "operator_building"

        class Odd(Exception):
            status = 99  # not an HTTP status
            code = "Has A Space"  # not a fixed lower-case token

        cases = [
            (Refused("https://example.invalid/?key=SECRET-VALUE"), "read-failed:Refused:403"),
            (Slow("token abc123"), "read-failed:Slow:operator_building:timeout"),
            (Odd("password hunter2"), "read-failed:Odd"),
            (OSError("metadata unavailable"), "read-failed:OSError"),
        ]
        for exc, expected in cases:
            with self.subTest(exc=type(exc).__name__):
                origin, client, resolve = self.destination_fixture()
                client.get.side_effect = exc
                send = mock.Mock()
                poster = messages.OperatorMessages(send, resolve)
                with self.assertRaises(messages.MessageDestinationUnresolved) as caught:
                    poster.post({"_review_origin": origin}, {}, "")
                self.assertEqual(caught.exception.code, expected)
                for private in ("SECRET", "abc123", "hunter2", "example.invalid"):
                    self.assertNotIn(private, caught.exception.code)
                    self.assertNotIn(private, str(caught.exception))
                send.assert_not_called()

    def test_an_unmapped_event_or_bad_key_is_named_too(self):
        for event, expected in (
            (dict(repo="not a repo", number=7, kind="review_submitted"), "event-invalid"),
            (dict(repo=fixtures.REPO, number=0, kind="review_submitted"), "event-invalid"),
        ):
            with self.subTest(event=event):
                origin, client, resolve = self.destination_fixture()
                with self.assertRaises(messages.MessageDestinationUnresolved) as caught:
                    messages.OperatorMessages(mock.Mock(), resolve).post(
                        {"_review_origin": origin}, event, ""
                    )
                self.assertEqual(caught.exception.code, expected)
        origin, client, resolve = self.destination_fixture()
        with self.assertRaises(messages.MessageDestinationUnresolved) as caught:
            messages.OperatorMessages(mock.Mock(), resolve).post(
                {"_review_origin": origin},
                dict(repo=fixtures.REPO, number=7, kind="not_a_kind"),
                "",
            )
        self.assertEqual(caught.exception.code, "event-kind-unmapped")

    def test_a_code_that_is_not_a_fixed_token_is_replaced_before_it_is_kept(self):
        """Kody on #2946:  a resolver must not be able to put its own text into the ledger."""
        for bad in (
            "password hunter2",
            "https://example.invalid/?key=SECRET",
            "/home/someone/.config/token",
            "Upper-case-first",
            "has space:Cls",
            "a:b c",
            "a:" + "x" * 41,
            "a:b:c:d:e:f",
            "x" * 200,
            "",
            5,
            b"bytes",
        ):
            with self.subTest(bad=bad):
                exc = messages.MessageDestinationUnresolved(bad)
                if bad == "":
                    # An empty code is the same as no code:  the old, unnamed reason.
                    self.assertIsNone(exc.code)
                    continue
                self.assertEqual(exc.code, messages.CODE_INVALID)
                self.assertEqual(str(exc), messages.CODE_INVALID)
        for good in (
            "bot-not-found",
            "read-failed:OSError",
            "read-failed:Refused:403",
            "read-failed:Slow:operator_building:timeout",
        ):
            with self.subTest(good=good):
                self.assertEqual(messages.MessageDestinationUnresolved(good).code, good)

    def test_a_resolver_cannot_put_its_own_text_into_the_ledger_or_status(self):
        with tempfile.TemporaryDirectory() as d:
            poster = mock.Mock(
                side_effect=messages.MessageDestinationUnresolved("token hunter2 for the realm")
            )
            svc, router = self.runner(d, poster)
            svc.cycle()
            (pending,) = svc.store.pending()
            self.assertEqual(
                pending["reason"], "operator-message-destination-unresolved:code-invalid"
            )
            self.assertNotIn("hunter2", str(svc.status_snapshot()))

    def test_pending_reason_is_recorded_counted_and_visible_in_status(self):
        with tempfile.TemporaryDirectory() as d:
            poster = mock.Mock(side_effect=messages.MessageDestinationUnresolved("bot-not-found"))
            svc, router = self.runner(d, poster)
            counts = svc.cycle()
            self.assertEqual(router.submitted, [])
            self.assertGreaterEqual(counts["message_pending"], 1)
            (pending,) = svc.store.pending()
            reason = "operator-message-destination-unresolved:bot-not-found"
            self.assertEqual(pending["reason"], reason)
            snapshot = svc.status_snapshot()
            self.assertEqual(snapshot["pending"][0]["reason"], reason)
            self.assertEqual(snapshot["pending_reasons"], {reason: 1})
            poster.side_effect = None
            poster.return_value = 321
            svc.cycle()
            self.assertEqual(router.submitted[0]["message_id"], 321)
            self.assertNotIn(reason, svc.status_snapshot()["pending_reasons"])

    def test_a_cycle_with_nothing_pending_still_reports_the_counter(self):
        with tempfile.TemporaryDirectory() as d:
            svc, router = self.runner(d, mock.Mock(return_value=321))
            counts = svc.cycle()
            self.assertEqual(counts["message_pending"], 0)
            self.assertEqual(counts["message_expired"], 0)

    def test_the_origin_seat_is_named_when_no_bot_matches_it(self):
        """A raw relay slug used as a seat looks like any other missing bot unless the seat is
        in the reason (AFC-971)."""
        origin, client, resolve = self.destination_fixture(bots=[])
        origin = dict(origin, seat="SWU-MINIMAX")
        with self.assertRaises(messages.MessageDestinationUnresolved) as caught:
            messages.OperatorMessages(mock.Mock(), resolve).post(
                {"_review_origin": origin}, {}, ""
            )
        self.assertEqual(caught.exception.code, "bot-not-found:SWU-MINIMAX")
        long_origin = dict(origin, seat="X" * 60)
        origin, client, resolve = self.destination_fixture(bots=[])
        with self.assertRaises(messages.MessageDestinationUnresolved) as caught:
            messages.OperatorMessages(mock.Mock(), resolve).post(
                {"_review_origin": long_origin}, {}, ""
            )
        self.assertEqual(caught.exception.code, "bot-not-found:" + "X" * 40)

    def _pending_service(self, directory):
        poster = mock.Mock(side_effect=messages.MessageDestinationUnresolved("bot-not-found:ZZ"))
        svc, router = self.runner(directory, poster)
        svc.cycle()
        (pending,) = svc.store.pending()
        self.assertEqual(pending["status"], "message-pending")
        return svc, router, poster, pending

    def test_a_message_pending_for_over_a_day_expires_and_is_never_posted(self):
        """AFC-971:  322 events had waited up to ten days.  Once the cause is fixed they must
        not all post at once into every agent chat."""
        with tempfile.TemporaryDirectory() as d:
            svc, router, poster, pending = self._pending_service(d)
            posted_before = poster.call_count
            real_clock = svc.clock
            svc.clock = lambda: real_clock() + service.MESSAGE_PENDING_MAX_AGE_S + 60
            poster.side_effect = None
            poster.return_value = 321  # the destination now resolves:  still must not post
            counts = svc.cycle()
            self.assertEqual(counts["message_expired"], 1)
            self.assertGreaterEqual(counts["held"], 1)
            self.assertEqual(poster.call_count, posted_before)
            self.assertEqual(router.submitted, [])
            row = svc.store.get(
                pending["repo"], pending["number"], pending["kind"], pending["event_id"]
            )
            self.assertEqual(row["status"], "held")
            self.assertEqual(row["reason"], "message-pending-expired")
            self.assertEqual(svc.store.pending(), [])
            held = svc.status_snapshot()["held"]
            self.assertEqual([h["reason"] for h in held], ["message-pending-expired"])
            # Nothing more happens on later cycles.
            counts = svc.cycle()
            self.assertEqual(counts["message_expired"], 0)
            self.assertEqual(poster.call_count, posted_before)
            self.assertEqual(router.submitted, [])

    def test_a_message_pending_under_a_day_is_still_retried(self):
        with tempfile.TemporaryDirectory() as d:
            svc, router, poster, pending = self._pending_service(d)
            real_clock = svc.clock
            svc.clock = lambda: real_clock() + service.MESSAGE_PENDING_MAX_AGE_S - 3600
            poster.side_effect = None
            poster.return_value = 321
            counts = svc.cycle()
            self.assertEqual(counts["message_expired"], 0)
            self.assertEqual(router.submitted[0]["message_id"], 321)

    def test_an_expired_row_whose_pr_left_the_census_is_closed_too(self):
        with tempfile.TemporaryDirectory() as d:
            svc, router, poster, pending = self._pending_service(d)
            Path(svc.owners_path).write_text("", encoding="utf-8")
            real_clock = svc.clock
            svc.clock = lambda: real_clock() + service.MESSAGE_PENDING_MAX_AGE_S + 60
            counts = svc.cycle()
            self.assertEqual(counts["message_expired"], 1)
            self.assertEqual(svc.store.pending(), [])

    def test_only_independently_bound_origin_reaches_destination_resolver(self):
        with tempfile.TemporaryDirectory() as d:
            poster = mock.Mock(return_value=321)
            svc, router = self.runner(d, poster)
            origin = dict(
                platform="claude",
                verified_host="server",
                profile_scope="profile",
                session=fixtures.SESSION,
                seat="CLAUDE",
            )
            svc.origin_binder = mock.Mock(return_value=origin)
            svc.cycle()
            self.assertEqual(poster.call_args.args[0]["_review_origin"], origin)


if __name__ == "__main__":
    unittest.main()
