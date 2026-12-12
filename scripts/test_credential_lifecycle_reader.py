"""Fixture only: no reader implementation performs network access."""

import unittest
from dataclasses import replace
from unittest.mock import Mock

from credential_lifecycle_alert import Action, Intent, Outcome
from credential_lifecycle_readback import Audience, Candidate, marker_for
from credential_lifecycle_reader import MAX_PAGES, ReaderIdentity, ReadPage, read_receipt


class LifecycleReaderTests(unittest.TestCase):
    def setUp(self):
        self.reader = Mock()
        self.identity = ReaderIdentity("fixture-realm", 12)
        self.reader.identity.return_value = self.identity
        self.audience = Audience(22, 23, "fixture-topic")
        self.intent = Intent(Action.RECONCILE_ALERT, "binding", "incident", 1)
        self.marker = marker_for(self.intent)
        self.candidate = Candidate(42, self.audience, self.marker)

    def read(self, **kwargs):
        return read_receipt(self.reader, self.identity, self.audience, self.intent, **kwargs)

    def test_wrong_reader_realm_or_account_prevents_data_read(self):
        for candidate in (ReaderIdentity("elsewhere", 12), ReaderIdentity("fixture-realm", 13)):
            self.reader.identity.return_value = candidate
            self.assertIs(self.read().outcome, Outcome.UNCERTAIN)
        self.reader.page.assert_not_called()

    def test_authentication_failure_is_uncertain(self):
        self.reader.identity.side_effect = PermissionError
        self.assertIs(self.read().outcome, Outcome.UNCERTAIN)
        self.reader.page.assert_not_called()

    def test_authentication_and_exhaustive_page_can_confirm(self):
        self.reader.page.side_effect = [
            ReadPage((), "next", False),
            ReadPage((self.candidate,), None, True),
        ]
        result = self.read()
        self.assertIs(result.outcome, Outcome.CONFIRMED)
        self.assertEqual(result.message_id, 42)
        self.reader.page.assert_called_with(self.audience, self.marker, "next")

    def test_empty_duplicate_partial_and_cursor_loop_are_uncertain(self):
        cases = (
            [ReadPage((), None, True)],
            [ReadPage((self.candidate,), "next", False), ReadPage((self.candidate,), None, True)],
            [ReadPage((self.candidate,), None, False)],
            [ReadPage((self.candidate,), "next", False), ReadPage((), "next", False)],
        )
        for pages in cases:
            self.reader.page.side_effect = pages
            self.assertIs(self.read().outcome, Outcome.UNCERTAIN)

    def test_page_limit_and_transport_timeout_are_uncertain(self):
        self.reader.page.side_effect = [
            ReadPage((), str(number), False) for number in range(MAX_PAGES)
        ]
        self.assertIs(self.read().outcome, Outcome.UNCERTAIN)
        self.assertEqual(self.reader.page.call_count, MAX_PAGES)
        self.reader.page.side_effect = TimeoutError
        self.assertIs(self.read().outcome, Outcome.UNCERTAIN)

    def test_send_requires_id_and_exact_sender_destination_topic_and_marker(self):
        self.intent = replace(self.intent, action=Action.SEND_ALERT)
        self.assertIs(self.read().outcome, Outcome.UNCERTAIN)
        self.reader.identity.assert_not_called()
        for candidate in (
            replace(self.candidate, audience=replace(self.audience, sender_id=99)),
            replace(self.candidate, audience=replace(self.audience, destination_id=99)),
            replace(self.candidate, audience=replace(self.audience, topic="wrong")),
            replace(self.candidate, marker="wrong"),
            replace(self.candidate, message_id=99),
        ):
            self.reader.page.return_value = ReadPage((candidate,), None, True)
            self.assertIs(self.read(expected_message_id=42).outcome, Outcome.UNCERTAIN)
        self.reader.page.return_value = ReadPage((self.candidate,), None, True)
        self.assertIs(self.read(expected_message_id=42).outcome, Outcome.CONFIRMED)


if __name__ == "__main__":
    unittest.main()
