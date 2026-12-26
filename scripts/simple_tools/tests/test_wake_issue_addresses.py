"""Linear references next to a mention are work links, not chat addresses (AFC-1118)."""

from simple_tools import adapters
from simple_tools import router as listener
from simple_tools.tests.test_wake_router import SID_A, SID_B, WR, Base, issue, row


class IssueAddresses(Base):
    # Synthetic team keys must stay two letters long to collide with chat pairs.

    def test_issue_prefix_does_not_name_a_chat(self) -> None:
        for text in (
            "[JET → CLAUDE, CODEX] @**Claude** @**Codex** QX-101 / QX-102",
            "@**Codex|42**\nQX-9 follow-up",
            "@**Codex** Codex ZZ-1",
            "@Codex QZ-123",
            "Codex ZX-1234",
            "CODEX ZZ-222",
            "@**Codex** QX-",
        ):
            with self.subTest(text=text):
                payload = {"seat": "CODEX", "excerpt": text}
                self.assertEqual(WR.letter_address_of(payload, "Codex"), ("", None))

    def test_listener_cut_cannot_turn_a_ticket_into_an_address_or_a_shorter_ticket(self) -> None:
        # Derive the actual boundary from the listener, including its escaping and notice.
        sample, _ = adapters.routine_excerpt("x" * 3000, nonce="n1")
        room = sample.split("\n")[1].index(" [... cut,")
        lead = "TEST-12 @**Codex** "
        for size in (2, 3, 4, 5):
            with self.subTest(size=size):
                pad = "x" * (room - len(lead) - size - 1)
                raw = pad + " " + lead + "QX-101 " + "y" * 300
                excerpt, clipped = adapters.routine_excerpt(raw, nonce="n1")
                self.assertTrue(clipped)
                self.assertIn("QX-101"[:size] + " [... cut,", excerpt)
                wake = WR.wake_from_payload(
                    {"seat": "CODEX", "excerpt": excerpt, "excerpt_truncated": True}, "Codex"
                )
                self.assertEqual(wake.letter, "")
                self.assertEqual(wake.issue_ids, ("TEST-12",))

    def test_real_address_still_wins(self) -> None:
        for text, expected in (
            ("@**Codex** QX-101 and @**Codex** OO.3.S", ("OO", 3)),
            ("[AG → CODEX OO.3.S] @**Codex** QX-101", ("OO", 3)),
            ("Thanks, Codex OO, please check Codex QX-101", ("OO", None)),
            ("@**Codex** QX.2.M about QX-101", ("QX", 2)),
            ("@**Codex** QX, please check QX-101", ("QX", None)),
        ):
            with self.subTest(text=text):
                payload = {"seat": "CODEX", "excerpt": text}
                self.assertEqual(WR.letter_address_of(payload, "Codex"), expected)

    def test_issue_owner_beats_an_unrelated_live_chat_with_the_same_pair(self) -> None:
        other = row(SID_A, "QX", "Unrelated")
        self.registry.letters = {"QX": other}
        self.registry.rows = [other, row(SID_B, "BB", "Owner", issues=[issue("QX-101")])]
        wake = WR.wake_from_payload(
            {"wake_id": "w", "seat": "CLAUDE", "excerpt": "@**Claude** QX-101 / QX-102"},
            "Claude",
        )
        self.assertEqual(wake.issue_ids, ("QX-101", "QX-102"))
        pick = self.router().pick(wake)
        self.assertEqual((pick.picked, pick.target.session_id), ("linear-issue", SID_B))

    def test_issue_does_not_trigger_a_sibling_or_count_as_a_missed_address(self) -> None:
        me = listener.SeatIdentity("CODEX", 42, "Codex", "bot@example.test")
        text = "[CODEX: OO.3.S 📂 TEST → CODEX] @**Codex** QX-101"
        self.assertIsNone(listener.own_cross_chat_tag(text, text, me))
        addressed = text + " @**Codex** BB.4.S"
        self.assertEqual(listener.own_cross_chat_not_woken(addressed, me, "OO", "BB"), [])
        self.assertEqual(listener.own_cross_chat_tag(addressed, addressed, me), ("OO", "BB", 4))
