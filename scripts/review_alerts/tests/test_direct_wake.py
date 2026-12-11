"""AFC-976:  review alerts wake the owning chat with no Zulip post (RA_ZULIP_FALLBACK).

Owner ruling, December 10, 2026:  review alerts never post to Zulip;  they reach the exact chat
that opened the pull request the way a mention wake does.  RA_ZULIP_FALLBACK on (the default)
keeps the Side-Chats post before each wake;  off sends the wake with `message_id` 0 and the
alert's kind and head.

Run:  cd scripts && python3 -m unittest review_alerts.tests.test_direct_wake
"""

import tempfile
import unittest
from unittest import mock

from review_alerts import config, service
from review_alerts.tests import test_review_alerts as fx


class AlertRouter(fx.FakeRouter):
    """The fixture router, also keeping the alert fields a direct wake carries."""

    def submit(self, *args, alert_kind="", alert_head="", alert_older_head=False, **kwargs):
        answer = super().submit(*args, **kwargs)
        self.submitted[-1].update(
            alert_kind=alert_kind, alert_head=alert_head, alert_older_head=alert_older_head
        )
        return answer


class Knob(unittest.TestCase):
    def test_default_and_spellings(self):
        for raw in (None, "", "1", "true", "on", "YES", " On "):
            with self.subTest(raw=raw):
                env = {} if raw is None else {"RA_ZULIP_FALLBACK": raw}
                self.assertTrue(service.zulip_fallback_from(env))
        for raw in ("0", "false", "off", "No"):
            with self.subTest(raw=raw):
                self.assertFalse(service.zulip_fallback_from({"RA_ZULIP_FALLBACK": raw}))

    def test_anything_else_is_a_refusal_never_a_guess(self):
        for raw in ("maybe", "2", "direct"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                service.zulip_fallback_from({"RA_ZULIP_FALLBACK": raw})

    def test_the_knob_is_a_known_review_alert_setting(self):
        self.assertIn("RA_ZULIP_FALLBACK", config.NAMES)


class Wiring(unittest.TestCase):
    """The knob reaches the Operator's service through the RA config loader."""

    def start(self, directory, **knob):
        import threading
        from pathlib import Path

        from review_alerts import operator_loop

        secret = Path(directory) / "key"
        secret.write_text("fixture-service-key")
        env = dict(
            RA_ENABLED="true",
            RA_REPOS=fx.REPO,
            RA_SEAT_MAP_JSON='{"claude":"CLAUDE"}',
            RA_PLATFORM_MAP_JSON='{"CLAUDE":"claude"}',
            RA_STATE_DIR=directory,
            RA_SERVICE_TOKEN_FILE=str(secret),
            RA_WAKE_KEY_FILE=str(secret),
            RA_SELFTEST_SEAT="CLAUDE",
            **knob,
        )

        class Built(Exception):
            pass

        constructor = mock.Mock(side_effect=Built)
        with mock.patch.object(service, "AlertService", constructor):
            try:
                operator_loop.start(
                    env,
                    mock.Mock(),
                    threading.Event(),
                    mock.Mock(),
                    operator_send=mock.Mock(),
                    destination_for_origin=mock.Mock(),
                )
            except Built:
                pass
        return constructor

    def test_off_reaches_the_service_and_default_stays_on(self):
        for knob, want in (({}, True), ({"RA_ZULIP_FALLBACK": "off"}, False)):
            with self.subTest(knob=knob), tempfile.TemporaryDirectory() as directory:
                constructor = self.start(directory, **knob)
                self.assertEqual(constructor.call_args.kwargs["zulip_fallback"], want)

    def test_a_bad_value_holds_before_the_service_is_built(self):
        from review_alerts.operator_pr_origin import Held

        with (
            tempfile.TemporaryDirectory() as directory,
            self.assertRaisesRegex(Held, "review-service-zulip-fallback-invalid"),
        ):
            self.start(directory, RA_ZULIP_FALLBACK="sometimes")


class Delivery(unittest.TestCase):
    def service(self, directory, *, fallback):
        router = AlertRouter()
        svc = fx.ServiceCycleTests._service(
            self, directory, [fx.claimed_owner()], fx.FakeRead(), router
        )
        svc.zulip_fallback = fallback
        svc.message_poster = mock.Mock(return_value=321)
        svc.cycle()  # seed
        svc.gh = fx.FakeRead(reviews=[fx.kody_review(51)])
        return svc, router

    def test_fallback_on_posts_first_then_wakes_with_that_message(self):
        with tempfile.TemporaryDirectory() as directory:
            svc, router = self.service(directory, fallback=True)
            svc.cycle()
            svc.message_poster.assert_called_once()
            self.assertEqual(router.submitted[0]["message_id"], 321)
            self.assertEqual(router.submitted[0]["alert_kind"], "")

    def test_fallback_off_wakes_the_chat_directly_with_no_post(self):
        with tempfile.TemporaryDirectory() as directory:
            svc, router = self.service(directory, fallback=False)
            svc.cycle()
            svc.message_poster.assert_not_called()
            sent = router.submitted[0]
            self.assertEqual(sent["message_id"], 0)
            self.assertEqual(sent["alert_kind"], "review_submitted")
            self.assertEqual(sent["alert_head"], fx.HEAD)
            row = svc.store.get(fx.REPO, 7, "review_submitted", "51")
            self.assertEqual((row["status"], row["delivery"]), ("submitted", "direct"))

    def test_a_direct_row_settles_on_its_receipt_not_as_a_legacy_hold(self):
        with tempfile.TemporaryDirectory() as directory:
            svc, router = self.service(directory, fallback=False)
            svc.cycle()
            row = svc.store.get(fx.REPO, 7, "review_submitted", "51")
            router.receipts[row["wake_id"]] = {"delivered": True}
            svc.cycle()
            row = svc.store.get(fx.REPO, 7, "review_submitted", "51")
            self.assertEqual(row["status"], "delivered")
            svc.message_poster.assert_not_called()

    def test_a_legacy_row_without_a_message_still_holds(self):
        with tempfile.TemporaryDirectory() as directory:
            svc, router = self.service(directory, fallback=False)
            svc.cycle()
            row = svc.store.get(fx.REPO, 7, "review_submitted", "51")
            legacy = {k: v for k, v in row.items() if k != "delivery"}
            svc.store.append(legacy)
            router.receipts[row["wake_id"]] = {"delivered": True}
            svc.cycle()
            row = svc.store.get(fx.REPO, 7, "review_submitted", "51")
            self.assertEqual(
                (row["status"], row["reason"]), ("held", "legacy-wake-without-message")
            )

    def test_a_lost_direct_submit_is_resubmitted_with_its_alert(self):
        with tempfile.TemporaryDirectory() as directory:
            svc, router = self.service(directory, fallback=False)
            router.fail_submit = service.wakes.WakeRetryable("router away")
            svc.cycle()
            row = svc.store.get(fx.REPO, 7, "review_submitted", "51")
            self.assertEqual(row["status"], "submit-pending")
            router.fail_submit = None
            svc.cycle()  # the router has no record (404):  same wake id, same alert
            self.assertEqual(len(router.submitted), 1)
            sent = router.submitted[0]
            self.assertEqual(sent["wake_id"], row["wake_id"])
            self.assertEqual((sent["message_id"], sent["alert_kind"]), (0, "review_submitted"))

    def test_a_redrive_stays_direct_and_never_posts(self):
        with tempfile.TemporaryDirectory() as directory:
            svc, router = self.service(directory, fallback=False)
            svc.cycle()
            row = svc.store.get(fx.REPO, 7, "review_submitted", "51")
            router.receipts[row["wake_id"]] = {
                "delivered": False,
                "reason": "required-session-not-live",
            }
            counts = svc.cycle()
            self.assertEqual(counts["redriven"], 1)
            svc.message_poster.assert_not_called()
            self.assertEqual(router.submitted[-1]["message_id"], 0)
            self.assertEqual(router.submitted[-1]["alert_kind"], "review_submitted")

    def test_a_direct_row_records_the_chat_it_was_sent_to(self):
        with tempfile.TemporaryDirectory() as directory:
            svc, router = self.service(directory, fallback=False)
            svc.cycle()
            row = svc.store.get(fx.REPO, 7, "review_submitted", "51")
            self.assertEqual(
                (
                    row["target_seat"],
                    row["target_session"],
                    row["target_letter"],
                    row["target_generation"],
                ),
                ("CLAUDE", fx.SESSION, "AB", 3),
            )
            self.assertIs(router.submitted[0]["alert_older_head"], False)

    def test_an_alert_at_an_older_head_says_so(self):
        row = {"delivery": "direct", "kind": "ci_failed", "head": fx.HEAD, "head_matches": False}
        self.assertIs(service.direct_alert_fields(row)["alert_older_head"], True)
        row["head_matches"] = True
        self.assertIs(service.direct_alert_fields(row)["alert_older_head"], False)

    def test_a_redrive_follows_the_switch_back_on(self):
        """The route is decided at each (re)dispatch:  a direct row redriven after the switch
        is turned back on posts first, and its wake names that message."""
        with tempfile.TemporaryDirectory() as directory:
            svc, router = self.service(directory, fallback=False)
            svc.cycle()
            row = svc.store.get(fx.REPO, 7, "review_submitted", "51")
            router.receipts[row["wake_id"]] = {
                "delivered": False,
                "reason": "required-session-not-live",
            }
            svc.zulip_fallback = True
            svc.cycle()
            svc.message_poster.assert_called_once()
            self.assertEqual(router.submitted[-1]["message_id"], 321)
            self.assertEqual(router.submitted[-1]["alert_kind"], "")

    def test_a_message_pending_row_goes_direct_once_the_switch_is_off(self):
        from review_alerts import messages

        with tempfile.TemporaryDirectory() as directory:
            svc, router = self.service(directory, fallback=True)
            svc.message_poster.side_effect = messages.MessageRetryable()
            svc.cycle()
            row = svc.store.get(fx.REPO, 7, "review_submitted", "51")
            self.assertEqual(row["status"], "message-pending")
            self.assertEqual(router.submitted, [])
            svc.zulip_fallback = False
            svc.message_poster.reset_mock()
            svc.cycle()
            svc.message_poster.assert_not_called()
            self.assertEqual(len(router.submitted), 1)
            self.assertEqual(router.submitted[0]["message_id"], 0)
            row = svc.store.get(fx.REPO, 7, "review_submitted", "51")
            self.assertEqual((row["status"], row["delivery"]), ("submitted", "direct"))

    def test_a_mention_fallback_is_held_not_posted_with_the_switch_off(self):
        from review_alerts.operator_pr_origin import Held

        with tempfile.TemporaryDirectory() as directory:
            svc, router = self.service(directory, fallback=False)
            svc.origin_binder = mock.Mock(side_effect=Held("no-native-origin"))
            counts = svc.cycle()
            self.assertEqual(counts["mention_fallback"], 1)
            svc.message_poster.assert_not_called()
            self.assertEqual(router.submitted, [])
            row = svc.store.get(fx.REPO, 7, "review_submitted", "51")
            self.assertEqual(
                (row["status"], row["reason"]), ("held", "zulip-fallback-off:no-native-origin")
            )

    def held_for_recovery(self, directory, *, fallback):
        """A row held on session-not-found with the router's matching receipt, and a service
        wired for recovery (the protected owner provider)."""
        svc, router = self.service(directory, fallback=fallback)
        svc.owner_provider = lambda: [fx.claimed_owner()]
        svc.cycle()
        row = svc.store.get(fx.REPO, 7, "review_submitted", "51")
        router.receipts[row["wake_id"]] = {
            "delivered": False,
            "wake_id": row["wake_id"],
            "code": "session-not-found",
            "seat": "CLAUDE",
            "session_id": fx.SESSION,
            "picked_letter": "AB",
            "picked_generation": 3,
        }
        svc.cycle()
        held = svc.store.get(fx.REPO, 7, "review_submitted", "51")
        self.assertEqual((held["status"], held["reason"]), ("held", "session-not-found"))
        return svc, router, held

    def test_a_held_direct_row_recovers_with_its_alert(self):
        with tempfile.TemporaryDirectory() as directory:
            svc, router, held = self.held_for_recovery(directory, fallback=False)
            selection = (fx.REPO, 7, "review_submitted", "51", held["wake_id"], held["epoch"], 0)
            before = len(router.submitted)
            counts = svc.recover_held([selection])
            self.assertEqual(counts["recovered"], 1, counts)
            sent = router.submitted[before:]
            self.assertEqual(len(sent), 1)
            self.assertEqual(
                (sent[0]["message_id"], sent[0]["alert_kind"]), (0, "review_submitted")
            )
            self.assertEqual(sent[0]["alert_head"], fx.HEAD)
            row = svc.store.get(fx.REPO, 7, "review_submitted", "51")
            self.assertEqual((row["status"], row["delivery"]), ("submitted", "direct"))
            svc.message_poster.assert_not_called()

    def test_recovery_refuses_message_zero_for_a_row_that_was_not_direct(self):
        with tempfile.TemporaryDirectory() as directory:
            svc, router, held = self.held_for_recovery(directory, fallback=True)
            self.assertEqual(held["message_id"], 321)
            before = len(router.submitted)
            selection = (fx.REPO, 7, "review_submitted", "51", held["wake_id"], held["epoch"], 0)
            counts = svc.recover_held([selection])
            self.assertEqual(counts["mismatched"], 1, counts)
            self.assertEqual(len(router.submitted), before)

    def test_the_recovery_selection_accepts_message_zero(self):
        env = {
            "RA_RECOVER_HELD": (
                '[{"repo": "%s", "number": 7, "kind": "review_submitted", "event_id": "51",'
                ' "wake_id": "ra-x", "epoch": 0, "message_id": 0}]' % fx.REPO
            )
        }
        self.assertEqual(service._recovery_selection(env)[0][6], 0)


class ClaudeCreationBinds(unittest.TestCase):
    """The claims the adapter stamps for a CLAUDE chat (the bare Claude Code session id, the
    chat's letter and generation) bind through the Operator's creation check, the same as the
    session id the letter hook registers."""

    SID = "0f8fad5b-d9cb-469f-a165-70867728950e"

    def test_a_claude_creation_receipt_binds_to_its_live_chat(self):
        from review_alerts import operator_pr_origin as OPO

        row = {
            "seat": "claude",
            "repo": fx.REPO,
            "number": 7,
            "corr": "corr-1",
            "confirmed": True,
            "source": "open_pr",
            "origin_session_claim": self.SID,
            "origin_letter_claim": "PP",
            "origin_generation_claim": 2,
        }
        session = {
            "native_session_id": self.SID,
            "seat": "CLAUDE",
            "state": "open",
            "generation": 2,
            "label": "PP",
            "platform": "claude",
            "verified_host": "server",
            "profile_scope": "claude",
        }
        bound = []

        def bind(payload):
            bound.append(payload)
            return {
                "outcome": "bound",
                "native_session_id": self.SID,
                "generation": 2,
                "bound_prs": [{"repo": fx.REPO, "number": 7, "generation": 2}],
            }

        origin = OPO.bind_creation(
            fx.REPO,
            7,
            lookup_creation=lambda repo, number: dict(row),
            registry_history=lambda seat: {"items": [session]},
            registry_bind=bind,
            seat_map={"claude": "CLAUDE"},
        )
        self.assertEqual(
            (origin["seat"], origin["session"], origin["generation"]), ("CLAUDE", self.SID, 2)
        )
        self.assertEqual(bound[0]["native_session_id"], self.SID)
        with self.assertRaises(OPO.Held):
            OPO.bind_creation(
                fx.REPO,
                7,
                lookup_creation=lambda repo, number: dict(row, origin_letter_claim="QQ"),
                registry_history=lambda seat: {"items": [session]},
                registry_bind=bind,
                seat_map={"claude": "CLAUDE"},
            )

    def test_a_stale_claude_claim_binds_nothing(self):
        """A record or note that outlived its chat (a /clear, a resume elsewhere, a note never
        closed) still names the old session:  the registry row for it is closed or carries a
        newer generation, so the creation holds instead of binding."""
        from review_alerts import operator_pr_origin as OPO

        row = {
            "seat": "claude",
            "repo": fx.REPO,
            "number": 7,
            "corr": "corr-1",
            "confirmed": True,
            "source": "open_pr",
            "origin_session_claim": self.SID,
            "origin_letter_claim": "PP",
            "origin_generation_claim": 2,
        }
        live = {
            "native_session_id": self.SID,
            "seat": "CLAUDE",
            "state": "open",
            "generation": 2,
            "label": "PP",
            "platform": "claude",
            "verified_host": "server",
            "profile_scope": "claude",
        }
        stale_rows = (
            dict(live, closed_at="2026-12-10T00:00:00Z"),
            dict(live, state="closed"),
            dict(live, retired_at="2026-12-10T00:00:00Z"),
            dict(live, generation=3),
        )
        for stale in stale_rows:
            with self.subTest(stale=stale):
                with self.assertRaises(OPO.Held) as held:
                    OPO.bind_creation(
                        fx.REPO,
                        7,
                        lookup_creation=lambda repo, number: dict(row),
                        registry_history=lambda seat, stale=stale: {"items": [stale]},
                        registry_bind=lambda payload: self.fail("a stale claim must not bind"),
                        seat_map={"claude": "CLAUDE"},
                    )
                self.assertEqual(str(held.exception), "origin-not-uniquely-live")


if __name__ == "__main__":
    unittest.main()
