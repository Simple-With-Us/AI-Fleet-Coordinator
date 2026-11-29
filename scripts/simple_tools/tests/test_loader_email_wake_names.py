"""The loader's mapping for the Operator email wakes (WISE and ECHO): which of the six names each source may supply."""
from __future__ import annotations

import secrets
import unittest
from unittest.mock import patch

from simple_tools.tests.test_listener_secondary_keys import (
    MODULE,
    OPERATOR_VALUES,
    SECONDARY_TOKEN,
    WAKE_VALUES,
    ListenerSecondaryKeyTests,
)

URL = "https://relay.example.test/zulip/"


class EmailWakeNameTests(ListenerSecondaryKeyTests):
    def load(self, primary, secondary):
        def fetch(env, **kwargs):
            if kwargs.get("token") == SECONDARY_TOKEN:
                return secondary
            if kwargs.get("path") == MODULE.WAKE_ROUTER_PATH:
                return dict(WAKE_VALUES)
            if kwargs.get("path") == MODULE.OPERATOR_PATH:
                return dict(OPERATOR_VALUES)
            return dict(primary)

        with (
            patch.object(MODULE, "server_codes", return_value={"WISE", "ECHO"}),
            patch.object(MODULE, "fetch", side_effect=fetch),
        ):
            return MODULE.build_env(self.env())

    def test_url_key_and_bot_email_load_for_both_seats_from_the_primary(self):
        primary = {}
        for seat in ("WISE", "ECHO"):
            primary[seat + "_ROUTINE_URL"] = URL + seat.lower()
            primary[seat + "_ROUTINE_KEY"] = secrets.token_hex(20)
            primary[seat + "_BOT_EMAIL"] = seat.lower() + "-bot@example.test"
        out, _ = self.load(primary, {})
        for name, value in primary.items():
            self.assertEqual(out.get(name), value, name)

    def test_the_key_may_come_from_the_secondary_and_the_rest_from_the_primary(self):
        key = secrets.token_hex(20)
        primary = {"WISE_ROUTINE_URL": URL + "wise", "WISE_BOT_EMAIL": "wise-bot@example.test"}
        out, _ = self.load(primary, {"WISE_ROUTINE_KEY": key})
        self.assertEqual(out["WISE_ROUTINE_KEY"], key)
        self.assertEqual(out["WISE_BOT_EMAIL"], "wise-bot@example.test")

    def test_a_key_in_both_projects_is_still_dropped_from_both(self):
        primary = {"WISE_ROUTINE_URL": URL + "wise", "WISE_ROUTINE_KEY": secrets.token_hex(20)}
        out, line = self.load(primary, {"WISE_ROUTINE_KEY": secrets.token_hex(20)})
        self.assertNotIn("WISE_ROUTINE_KEY", out)
        self.assertIn("WISE_ROUTINE_KEY", line)

    def test_the_secondary_supplies_no_url_and_no_bot_email(self):
        out, _ = self.load({}, {"WISE_ROUTINE_URL": URL + "wise", "WISE_BOT_EMAIL": "x@example.test"})
        self.assertNotIn("WISE_ROUTINE_URL", out)
        self.assertNotIn("WISE_BOT_EMAIL", out)

    def test_a_bot_email_that_is_not_an_address_is_refused_for_that_seat(self):
        for bad in ("not-an-address", "a b@example.test", "a@b@example.test", "a\tb@example.test", ""):
            self.assertFalse(MODULE.seat_value_usable("WISE_BOT_EMAIL", bad), repr(bad))
        self.assertTrue(MODULE.seat_value_usable("WISE_BOT_EMAIL", '"wise-bot@example.test"'))

    def test_a_container_copy_of_the_bot_email_is_never_trusted(self):
        self.assertTrue(MODULE.is_seat_name("WISE_BOT_EMAIL"))


if __name__ == "__main__":
    unittest.main()
