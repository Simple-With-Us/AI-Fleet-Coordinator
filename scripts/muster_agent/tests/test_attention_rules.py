"""Golden transition tests for `muster/contract/attention-rules.json`."""

from __future__ import annotations

import unittest

from .. import attention_rules


class AttentionRulesTests(unittest.TestCase):
    def test_contract_loads_and_matches_all_golden_transitions(self) -> None:
        contract = attention_rules.load_contract()
        thresholds = contract["thresholds"]
        self.assertEqual(contract["contract"], "muster-attention-rules/1")
        self.assertGreaterEqual(len(contract["goldenTransitions"]), 5)

        for case in contract["goldenTransitions"]:
            with self.subTest(case=case["name"]):
                actual = attention_rules.evaluate_transitions(
                    case.get("previous"),
                    case["current"],
                    thresholds=thresholds,
                )
                self.assertEqual(actual, case["expected"])


if __name__ == "__main__":
    unittest.main()
