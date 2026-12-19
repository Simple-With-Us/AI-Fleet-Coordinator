"""Golden transition tests for `muster/contract/attention-rules.json`."""

from __future__ import annotations

import os
import tempfile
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

    def test_rejects_oversized_contract_and_malformed_snapshots(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            big = os.path.join(root, "big.json")
            with open(big, "wb") as handle:
                handle.write(b" " * (attention_rules.MAX_CONTRACT_BYTES + 1))
            with self.assertRaisesRegex(ValueError, "maximum byte limit"):
                attention_rules.load_contract(big)

        with self.assertRaisesRegex(ValueError, r"current\.placeState"):
            attention_rules.evaluate_transitions(None, {"host": "mac", "placeState": "bogus"})

        with self.assertRaisesRegex(ValueError, r"current\.disks\[0\]\.usedPercent"):
            attention_rules.evaluate_transitions(
                None, {"host": "server", "disks": [{"label": "root", "usedPercent": 150}]}
            )


if __name__ == "__main__":
    unittest.main()
