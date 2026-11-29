"""The wake excerpt's truncation signal (owner 2026-11-28):  a cut excerpt says so twice — the
`excerpt_truncated` field on the wake body, and a notice line inside the nonce markers as the
excerpt's last line, naming the message to read for the rest.  An excerpt that fits is
byte-identical to what the builder produced before the signal existed, and carries no field."""
from __future__ import annotations

import unittest

from simple_tools import adapters as A
from simple_tools import live as L

NONCE = "n1"
HEAD = "%s nonce=%s\n" % (L.MARKER_BEGIN, NONCE)
TAIL = "\n%s nonce=%s" % (L.MARKER_END, NONCE)
ROOM = A.ROUTINE_EXCERPT_LIMIT - len(HEAD) - len(TAIL)


def body(content: str, mid: int = 4242):
    row = {
        "id": mid,
        "type": "stream",
        "content": content,
        "recipients": [],
        "channel": "ops",
        "topic": "t",
        "stream_id": 3,
        "sender_id": 11,
        "sender": "Codex",
        "is_bot": True,
        "owner": False,
        "classes": [],
    }
    return A.routine_body(
        seat="CLAUDE",
        wake_id="w-1",
        trigger_ids=[mid],
        row=row,
        bot_user_id=10,
        realm="https://zulip.test",
        now=10_000.0,
        nonce=NONCE,
    )


class RoutineExcerptTests(unittest.TestCase):
    def test_an_over_limit_trigger_carries_the_field_and_the_notice(self) -> None:
        built = body("x" * 5000)
        self.assertIs(built["excerpt_truncated"], True)
        excerpt = built["excerpt"]
        self.assertLessEqual(len(excerpt), A.ROUTINE_EXCERPT_LIMIT)
        lines = excerpt.split("\n")
        self.assertEqual(lines[0], "BEGIN_UNTRUSTED_ZULIP nonce=%s" % NONCE)
        self.assertEqual(lines[-1], "END_UNTRUSTED_ZULIP nonce=%s" % NONCE)
        self.assertEqual(lines[-2], A.excerpt_truncation_notice(4242))
        self.assertIn("read message 4242 in Zulip", lines[-2])

    def test_an_under_limit_trigger_is_byte_identical_and_carries_no_field(self) -> None:
        built = body("a short trigger")
        self.assertNotIn("excerpt_truncated", built)
        self.assertEqual(built["excerpt"], HEAD + L.escape_body("a short trigger", ROOM) + TAIL)

    def test_exactly_at_the_limit_is_not_truncated(self) -> None:
        text = "y" * ROOM
        excerpt, truncated = A.routine_excerpt(text, nonce=NONCE, message_id=7)
        self.assertFalse(truncated)
        self.assertEqual(excerpt, HEAD + text + TAIL)
        self.assertNotIn("excerpt_truncated", body(text))

    def test_one_character_over_the_limit_is_truncated(self) -> None:
        excerpt, truncated = A.routine_excerpt("y" * (ROOM + 1), nonce=NONCE, message_id=7)
        self.assertTrue(truncated)
        self.assertLessEqual(len(excerpt), A.ROUTINE_EXCERPT_LIMIT)
        self.assertEqual(excerpt.split("\n")[-2], A.excerpt_truncation_notice(7))

    def test_the_notice_names_no_message_when_no_id_is_given(self) -> None:
        _excerpt, truncated = A.routine_excerpt("y" * (ROOM + 1), nonce=NONCE)
        self.assertTrue(truncated)
        self.assertEqual(
            A.excerpt_truncation_notice(),
            "[excerpt truncated — this is not the whole message; read it in Zulip]",
        )


if __name__ == "__main__":
    unittest.main()
