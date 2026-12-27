"""The line a resumed chat is told about its turn's limit (AFC-1124)."""

from __future__ import annotations

import unittest

from simple_tools import wake_router as WR


class TurnLimitLine(unittest.TestCase):
    def test_it_follows_the_prompt_and_leaves_its_opening_alone(self) -> None:
        said = WR.with_turn_limit("[X wake] read the message", 900)
        self.assertTrue(said.startswith("[X wake] read the message\nWake router:"))
        self.assertIn("stopped after 15 minutes", said)
        self.assertIn("nothing wakes you when it finishes", said)

    def test_the_number_is_never_longer_than_the_limit(self) -> None:
        for seconds, words in (
            (1800, "30 minutes"),
            (870, "14 minutes"),
            (60, "1 minute,"),
            (59, "59 seconds"),
            (1, "1 second,"),
        ):
            with self.subTest(seconds=seconds):
                self.assertIn("stopped after " + words, WR.with_turn_limit("p", seconds))


if __name__ == "__main__":
    unittest.main()
