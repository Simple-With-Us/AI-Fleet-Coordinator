"""AFC-976:  a review alert wakes the chat that opened the pull request with no Zulip post.

Owner ruling, December 10, 2026:  review alerts never post to Zulip;  they reach the exact chat
that opened the pull request the way a mention wake does.  The review service sends the router a
wake with `message_id` 0 plus the alert's kind and head, the router writes the prompt from those
validated fields (`direct_text`), and every last mile sends that text instead of its Zulip
pointer.

Run:  cd scripts && python3 -m unittest simple_tools.tests.test_review_alert_direct
"""

from __future__ import annotations

import json
import unittest
from dataclasses import asdict
from unittest import mock

from review_alerts import events as RA_EVENTS
from review_alerts import wakes as RA_WAKES
from simple_tools import antigravity_wake as AGW
from simple_tools import claude_wake as CW
from simple_tools import codex_wake as XW
from simple_tools import grok_wake as GW
from simple_tools import minimax_wake as MW
from simple_tools import muse_wake as MUW
from simple_tools import opencode_wake as OW
from simple_tools import wake_router as WR
from simple_tools import zcode_wake as ZW
from simple_tools.tests import test_wake_router as TWR

SID_A = TWR.SID_A

PR = "Fixture-Org/Fixture-Repo#7"
HEAD = "0123456789abcdef0123456789abcdef01234567"
ZC_SID = "sess_9999ffff-1111-2222-3333-444455556666"


def direct_wake(**over) -> WR.Wake:
    base = dict(
        wake_id="ra-0123456789abcdef",
        seat="CLAUDE",
        message_id=0,
        channel="review-alerts",
        topic="Fixture-Org/Fixture-Repo#7: review ready",
        required_session=SID_A,
        require_letter="AA",
        require_generation=1,
        require_pr=PR,
        credential_scope=WR.REVIEW_ALERT_SCOPE,
        alert_kind="findings_added",
        alert_head=HEAD,
    )
    base.update(over)
    return WR.Wake(**base)


class Template(unittest.TestCase):
    def test_text_is_fixed_words_and_validated_tokens(self) -> None:
        text = WR.direct_text(direct_wake())
        # The template's gaps are the fleet's U+00A0-plus-space;  compare on plain spaces.
        self.assertEqual(
            text.replace(" ", " "),
            "[review alert] Your pull request Fixture-Org/Fixture-Repo#7 has new review findings"
            " at head %s (wake id ra-0123456789abcdef).  This alert is not in Zulip.  Read the"
            " pull request with your fleet relay tools before you act:  gr_wf_review_threads,"
            " gr_wf_pr_comments_page and gr_wf_checks for Fixture-Org/Fixture-Repo pull 7.  Fix"
            " or answer each finding, then check again for new ones.  "
            "https://github.com/Fixture-Org/Fixture-Repo/pull/7" % HEAD,
        )
        # The topic (producer-written) never reaches the prompt.
        self.assertNotIn("review ready", text)

    def test_head_is_optional(self) -> None:
        text = WR.direct_text(direct_wake(alert_head=""))
        self.assertIn("has new review findings (wake id", text)

    def test_only_message_zero_review_namespace_and_valid_fields_answer(self) -> None:
        for over in (
            dict(message_id=7),
            dict(wake_id="w-1"),
            dict(alert_kind=""),
            dict(alert_kind="something_else"),
            dict(require_pr=""),
            dict(require_pr="not a pr"),
        ):
            with self.subTest(over=over):
                self.assertEqual(WR.direct_text(direct_wake(**over)), "")

    def test_a_bad_head_is_dropped_never_used(self) -> None:
        self.assertEqual(
            WR.review_alert_fields({"require_pr": PR, "alert_kind": "ci_failed", "alert_head": "x"}),
            {"require_pr": PR, "alert_kind": "ci_failed"},
        )
        self.assertNotIn(" at head ", WR.direct_text(direct_wake(alert_head="NOTAHEAD")))

    def test_only_the_review_scope_gets_a_prompt(self) -> None:
        for scope in ("", "operator", "review-alerts-x"):
            with self.subTest(scope=scope):
                self.assertEqual(WR.direct_text(direct_wake(credential_scope=scope)), "")

    def test_each_kind_reads_as_english_and_asks_for_its_own_action(self) -> None:
        text = WR.direct_text(direct_wake(alert_kind="merge_blocked")).replace("\u00a0", " ")
        self.assertIn("has a blocked merge at head", text)
        self.assertIn("Find what blocks the merge", text)
        self.assertNotIn("Fix or answer each finding", text)
        ci = WR.direct_text(direct_wake(alert_kind="ci_failed"))
        self.assertIn("Read the failing run's log", ci)
        for kind in WR.REVIEW_ALERT_KINDS:
            with self.subTest(kind=kind):
                self.assertTrue(WR.direct_text(direct_wake(alert_kind=kind)))
        self.assertLessEqual(set(WR.REVIEW_ALERT_ACTIONS), set(WR.REVIEW_ALERT_KINDS))

    def test_an_older_head_is_said(self) -> None:
        text = WR.direct_text(direct_wake(alert_older_head=True))
        self.assertIn("at head %s, an older head than the pull request's current one" % HEAD, text)
        self.assertNotIn("older head", WR.direct_text(direct_wake()))

    def test_every_pr_alert_kind_the_service_emits_has_words(self) -> None:
        # Parity:  a kind the review service can send with no message must be one the router can
        # describe, or the router refuses the wake (400) and the alert holds.
        self.assertLessEqual(set(RA_EVENTS.KINDS), set(WR.REVIEW_ALERT_KINDS))


class LastMiles(unittest.TestCase):
    def test_claude_sends_the_router_text_and_keeps_the_wake_id_for_its_receipt(self) -> None:
        text = CW.wake_text(direct_wake())
        self.assertTrue(text.startswith("[CLAUDE wake] [review alert] "))
        # claude_wake confirms delivery by finding the wake id in the transcript.
        self.assertIn("ra-0123456789abcdef", text)
        self.assertNotIn("message_id", text)

    def test_claude_mention_wake_is_unchanged(self) -> None:
        wake = direct_wake(message_id=42, alert_kind="", alert_head="")
        self.assertNotIn("[review alert]", CW.wake_text(wake))
        self.assertIn("42", CW.wake_text(wake))

    def test_codex_sends_the_router_text(self) -> None:
        target = WR.Target(SID_A, letter="AA", host="server", generation=1)
        # As the router hands it over:  a required-session pick with its own fixed note.
        picked = direct_wake(
            sender="review-alerts",
            picked=SID_A,
            reason="required-session",
            link_note=WR.LINK_NOTES["required-session"],
        )
        self.assertIsNotNone(XW.cleaned_routing_metadata(picked))
        text = XW.wake_text(target, picked)
        self.assertTrue(text.startswith("[CODEX wake] [review alert] "))
        # Without the router's pick fields Codex refuses message 0 as it refuses any wake.
        with self.assertRaises(ValueError):
            XW.wake_text(target, direct_wake())

    def test_shared_command_platform_sends_the_router_text(self) -> None:
        wake = direct_wake(seat="CURSOR")
        seen = []

        def runner(argv, **kwargs):
            seen.append(argv)
            return mock.Mock(returncode=0, stdout="", stderr="")

        deliver = WR.command_platform(
            "CURSOR",
            "cursor",
            "Cursor",
            WR.re.compile(r"(?!)"),
            ["deliver", "{wake_text}"],
            runner=runner,
        )
        target = WR.Target(SID_A, letter="AA", host="server", generation=1)
        self.assertEqual(deliver.deliver(target, wake).outcome, "sent")
        self.assertEqual(seen, [["deliver", WR.direct_text(wake)]])
        # A mention wake keeps its Zulip pointer.
        deliver.deliver(target, direct_wake(message_id=42, alert_kind=""))
        self.assertIn("zulip_get_message with message_id 42", seen[-1][1])

    def test_envelope_carries_the_alert_only_when_set_and_the_receiver_rebuilds_it(self) -> None:
        target = WR.Target(SID_A, letter="AA", host="mac", generation=1)
        sent = CW._envelope("claude", target, direct_wake())
        self.assertEqual(sent["wake"]["alert_kind"], "findings_added")
        self.assertEqual(sent["wake"]["alert_head"], HEAD)
        rebuilt = CW._wake_from(sent["wake"])
        self.assertEqual(WR.direct_text(rebuilt), WR.direct_text(direct_wake()))
        plain = CW._envelope("claude", target, direct_wake(alert_kind="", alert_head=""))
        self.assertNotIn("alert_kind", plain["wake"])
        self.assertNotIn("alert_head", plain["wake"])

    def test_the_alert_persists_with_the_queued_wake(self) -> None:
        # The queue stores stored_wake(wake) and restores Wake(**stored):  the alert rides along.
        stored = json.loads(json.dumps(WR.stored_wake(direct_wake(alert_older_head=True))))
        restored = WR.Wake(
            **{k: v for k, v in stored.items() if k not in ("issue_ids", "session_fragments")}
        )
        self.assertEqual(
            WR.direct_text(restored), WR.direct_text(direct_wake(alert_older_head=True))
        )

    def test_an_ordinary_queued_wake_keeps_the_old_stored_shape(self) -> None:
        """Rollback:  an older router loads Wake(**stored) with no alert fields, so an ordinary
        wake must be stored without them."""
        plain = direct_wake(message_id=42, alert_kind="", alert_head="")
        stored = WR.stored_wake(plain)
        for name in WR.ALERT_WAKE_FIELDS:
            self.assertNotIn(name, stored)
        self.assertEqual(set(stored), set(asdict(plain)) - set(WR.ALERT_WAKE_FIELDS))

    def wire(self, wake: WR.Wake, platform: str = "claude") -> dict:
        """The wake as it crosses the wire:  `_envelope`, then JSON."""
        target = WR.Target(SID_A, letter="AA", host="mac", generation=1)
        return json.loads(json.dumps(CW._envelope(platform, target, wake)["wake"]))

    def test_every_receiver_rebuilds_the_alert_only_for_the_review_scope(self) -> None:
        receivers = {
            "claude": CW._wake_from,
            "antigravity": AGW._wake_from,
            "grok": GW._wake_from,
            "minimax": MW._wake_from,
            "muse": MUW._wake_from,
            "opencode": OW._wake_from,
        }
        for name, rebuild in receivers.items():
            with self.subTest(receiver=name):
                want = WR.direct_text(direct_wake(alert_older_head=True))
                wire = self.wire(direct_wake(alert_older_head=True))
                rebuilt = rebuild(wire)
                self.assertEqual(WR.direct_text(rebuilt), want)
                forged = dict(wire, credential_scope="")
                rebuilt = rebuild(forged)
                self.assertEqual((rebuilt.alert_kind, rebuilt.alert_head), ("", ""))
                self.assertEqual(WR.direct_text(rebuilt), "")

    def test_zcode_rebuilds_the_alert_with_its_source_proof(self) -> None:
        """Z Code also needs the producer's source proof on a review-scope wake (its existing
        contract), and refuses a review-shaped wake from another scope outright."""
        import hashlib

        proof = dict(
            repo="Simple-With-Us/BotFleet",
            number=2246,
            kind="review_completed",
            event_id="123",
            epoch=0,
            source_epoch=1234567,
        )
        key = "ra-" + hashlib.sha256(
            b"Simple-With-Us/BotFleet#2246:review_completed:123:e0"
        ).hexdigest()[:24]
        wake = direct_wake(
            wake_id=key,
            required_session=ZC_SID,
            require_pr="Simple-With-Us/BotFleet#2246",
            alert_kind="review_completed",
            alert_older_head=True,
            source_event=proof,
        )
        rebuilt = ZW._wake_from(self.wire(wake))
        self.assertEqual(WR.direct_text(rebuilt), WR.direct_text(wake))
        self.assertTrue(WR.direct_text(rebuilt))
        with self.assertRaises(ValueError):
            ZW._wake_from(dict(self.wire(wake), credential_scope=""))

    def test_codex_takes_a_message_zero_alert_only_from_the_review_scope(self) -> None:
        target = WR.Target(SID_A, letter="AA", host="mac", generation=1)
        picked = direct_wake(
            seat="CODEX",
            sender="review-alerts",
            picked=SID_A,
            reason="required-session",
            link_note=WR.LINK_NOTES["required-session"],
            alert_older_head=True,
        )
        request = json.loads(json.dumps(CW._envelope("codex", target, picked)))
        got_target, wake, error = XW._request_objects(request)
        self.assertEqual(error, "")
        self.assertEqual(WR.direct_text(wake), WR.direct_text(picked))
        forged = dict(request, wake=dict(request["wake"], credential_scope=""))
        self.assertEqual(XW._request_objects(forged)[2], "invalid-message-id")

    def test_minimax_counts_a_direct_alert_turn_by_its_wake_id_and_pull_request(self) -> None:
        wake = direct_wake()
        self.assertTrue(MW._carries_both("ra-0123456789abcdef %s" % PR, wake))
        self.assertFalse(MW._carries_both("ra-0123456789abcdef only", wake))


class RouterIntake(TWR.Http):
    def setUp(self) -> None:
        super().setUp()
        self.service_key = "service-" + "x" * 48

    def setup_service(self):
        router = self.router()
        router._review_key = lambda: (self.service_key, "")
        return router, self.serve(router)

    def service_body(self, **over) -> dict:
        fields = dict(
            wake_id="ra-one",
            message_id=0,
            zulip_link="",
            require_session=SID_A,
            require_letter="AA",
            require_generation=1,
            require_pr=PR,
            channel="review-alerts",
        )
        fields.update(over)
        return self.body(**fields)

    def test_message_zero_with_an_alert_kind_is_accepted_and_kept(self) -> None:
        router, port = self.setup_service()
        status, _ = self.request(
            port, body=self.service_body(alert_kind="ci_failed", alert_head=HEAD), key=self.service_key
        )
        self.assertEqual(status, 202)
        kept = router._entries["ra-one"]["wake"]
        self.assertEqual((kept["alert_kind"], kept["alert_head"]), ("ci_failed", HEAD))
        self.assertEqual(kept["message_id"], 0)

    def test_message_zero_without_an_alert_is_refused_before_anything_is_kept(self) -> None:
        router, port = self.setup_service()
        for over in ({}, {"alert_kind": "not_a_kind"}):
            with self.subTest(over=over):
                status, answer = self.request(
                    port, body=self.service_body(**over), key=self.service_key
                )
                self.assertEqual(status, 400)
                self.assertIn("alert_kind", answer["error"])
        self.assertFalse(router._entries)

    def test_a_message_wake_ignores_nothing_and_keeps_the_old_shape(self) -> None:
        router, port = self.setup_service()
        status, _ = self.request(port, body=self.service_body(message_id=9), key=self.service_key)
        self.assertEqual(status, 202)
        self.assertNotIn("alert_kind", router._entries["ra-one"]["wake"])

    def test_only_the_review_scope_may_name_an_alert(self) -> None:
        router, port = self.setup_service()
        body = self.body(wake_id="w-2", alert_kind="ci_failed", alert_head=HEAD)
        self.assertEqual(self.request(port, body=body, key=self.key)[0], 202)
        for name in WR.ALERT_WAKE_FIELDS:
            self.assertNotIn(name, router._entries["w-2"]["wake"])

    def test_the_owning_chat_receives_the_router_text(self) -> None:
        self.registry.rows = [
            TWR.row(
                SID_A,
                "AA",
                "work",
                generation=1,
                bound_prs=[{"repo": "Fixture-Org/Fixture-Repo", "number": 7, "generation": 1}],
            )
        ]
        router, port = self.setup_service()
        status, _ = self.request(
            port, body=self.service_body(alert_kind="findings_added"), key=self.service_key
        )
        self.assertEqual(status, 202)
        self.drain(router)
        # Delivered singly to the exact bound chat:  message 0 never heads or rides a turn.
        self.assertEqual(self.delivered, [(SID_A, "ra-one")])
        self.assertEqual(self.done("ra-one")["credential_scope"], WR.REVIEW_ALERT_SCOPE)

    def test_the_chat_gets_the_exact_router_text_end_to_end(self) -> None:
        self.registry.rows = [
            TWR.row(
                SID_A,
                "AA",
                "work",
                generation=1,
                bound_prs=[{"repo": "Fixture-Org/Fixture-Repo", "number": 7, "generation": 1}],
            )
        ]
        texts = []
        original = self.fake_deliver

        def deliver(target, wake, host=""):
            texts.append(WR.direct_text(wake))
            return original(target, wake, host)

        self.fake_deliver = deliver
        router, port = self.setup_service()
        status, _ = self.request(
            port,
            body=self.service_body(alert_kind="merge_blocked", alert_head=HEAD, alert_older_head=True),
            key=self.service_key,
        )
        self.assertEqual(status, 202)
        self.drain(router)
        self.assertEqual(len(texts), 1)
        want = WR.direct_text(
            direct_wake(wake_id="ra-one", alert_kind="merge_blocked", alert_older_head=True)
        )
        self.assertEqual(texts[0], want)
        self.assertIn("a blocked merge", texts[0])

    def test_two_direct_alerts_to_one_chat_both_deliver(self) -> None:
        # Every direct alert has message 0:  nothing may dedupe or batch them on it.
        self.registry.rows = [
            TWR.row(
                SID_A,
                "AA",
                "work",
                generation=1,
                bound_prs=[{"repo": "Fixture-Org/Fixture-Repo", "number": 7, "generation": 1}],
            )
        ]
        router, port = self.setup_service()
        for wake_id, kind in (("ra-one", "findings_added"), ("ra-two", "ci_failed")):
            status, _ = self.request(
                port, body=self.service_body(wake_id=wake_id, alert_kind=kind), key=self.service_key
            )
            self.assertEqual(status, 202, wake_id)
        self.drain(router)
        self.assertEqual(sorted(self.delivered), [(SID_A, "ra-one"), (SID_A, "ra-two")])
        self.assertEqual(self.done("ra-two")["credential_scope"], WR.REVIEW_ALERT_SCOPE)


class ServiceClient(unittest.TestCase):
    def client(self):
        sent = []
        client = RA_WAKES.WakeClient("http://127.0.0.1:1", lambda: "k" * 40)

        def call(method, path, payload=None):
            sent.append(payload)
            return 202, {"wake_id": payload["wake_id"]}

        client._call = call
        return client, sent

    def test_a_wake_with_no_message_carries_its_alert(self) -> None:
        client, sent = self.client()
        client.submit(
            "CLAUDE", "ra-1", SID_A, "AA", 1, PR, "t", "", alert_kind="findings_added", alert_head=HEAD
        )
        self.assertEqual((sent[-1]["message_id"], sent[-1]["alert_kind"]), (0, "findings_added"))
        self.assertEqual(sent[-1]["alert_head"], HEAD)

    def test_a_wake_with_no_message_and_no_alert_is_refused_here(self) -> None:
        client, sent = self.client()
        with self.assertRaises(RA_WAKES.WakeError):
            client.submit("CLAUDE", "ra-1", SID_A, "AA", 1, PR, "t", "")
        for over in (dict(alert_kind="Bad Kind"), dict(alert_kind="ci_failed", alert_head="xyz")):
            with self.subTest(over=over), self.assertRaises(RA_WAKES.WakeError):
                client.submit("CLAUDE", "ra-1", SID_A, "AA", 1, PR, "t", "", **over)
        self.assertEqual(sent, [])

    def test_the_older_head_flag_is_sent_only_when_set(self) -> None:
        client, sent = self.client()
        client.submit(
            "CLAUDE", "ra-1", SID_A, "AA", 1, PR, "t", "", alert_kind="ci_failed",
            alert_older_head=True,
        )
        self.assertIs(sent[-1]["alert_older_head"], True)
        client.submit("CLAUDE", "ra-2", SID_A, "AA", 1, PR, "t", "", alert_kind="ci_failed")
        self.assertNotIn("alert_older_head", sent[-1])
        with self.assertRaises(RA_WAKES.WakeError):
            client.submit("CLAUDE", "ra-3", SID_A, "AA", 1, PR, "t", "", message_id=5,
                          alert_older_head=True)

    def test_a_message_wake_keeps_the_old_payload(self) -> None:
        client, sent = self.client()
        client.submit("CLAUDE", "ra-1", SID_A, "AA", 1, PR, "t", "", message_id=5)
        self.assertNotIn("alert_kind", sent[-1])
        self.assertNotIn("alert_head", sent[-1])


if __name__ == "__main__":
    unittest.main()
