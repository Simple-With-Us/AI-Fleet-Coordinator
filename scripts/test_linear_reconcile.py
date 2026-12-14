#!/usr/bin/env python3
"""Tests for scripts/linear_reconcile.py (AFC-381).  Run:  python3 -m unittest test_linear_reconcile -v"""

import json
import unittest
from pathlib import Path

import linear_reconcile as lr

DECLARED = json.loads((Path(__file__).resolve().parent / "linear-declared.json").read_text())


def clean_live() -> dict:
    states = []
    for key in DECLARED["teams"]:
        for s in DECLARED["workflowStates"]:
            states.append({**s, "team": {"key": key}})
    labels = [
        {"name": lab["name"], "color": lab["color"], "isGroup": False, "team": None, "parent": None}
        for lab in DECLARED["flatLabels"]
    ]
    return {
        "teams": [{"key": k, "name": k} for k in DECLARED["teams"]],
        "workflowStates": states,
        "issueLabels": labels,
        "completeness": {"teams": True, "workflowStates": True, "issueLabels": True},
    }


class DiffTests(unittest.TestCase):
    def test_clean_snapshot_has_no_drift(self):
        drift, _report, unverified = lr.diff(DECLARED, clean_live())
        self.assertEqual(drift, [])
        self.assertEqual(unverified, [])

    def test_missing_state_on_one_team_is_drift(self):
        live = clean_live()
        live["workflowStates"] = [
            s
            for s in live["workflowStates"]
            if not (s["team"]["key"] == DECLARED["teams"][0] and s["name"] == "Done")
        ]
        drift, _report, _unverified = lr.diff(DECLARED, live)
        self.assertTrue(any("declared workflow state missing" in line for line in drift))

    def test_undeclared_team_is_drift(self):
        live = clean_live()
        live["teams"].append({"key": "ZZ", "name": "Extra"})
        drift, _report, _unverified = lr.diff(DECLARED, live)
        self.assertTrue(any("team live but not declared: ZZ" in line for line in drift))

    def test_missing_flat_label_is_drift(self):
        live = clean_live()
        live["issueLabels"] = live["issueLabels"][1:]
        drift, _report, _unverified = lr.diff(DECLARED, live)
        self.assertTrue(any("flat label declared but not live" in line for line in drift))

    def test_family_member_outside_fleet_apps_is_drift(self):
        live = clean_live()
        live["issueLabels"].append(
            {
                "name": "claimed:NOBODY",
                "color": "#d97706",
                "isGroup": False,
                "team": None,
                "parent": None,
            }
        )
        drift, _report, _unverified = lr.diff(DECLARED, live)
        self.assertTrue(any("claimed:NOBODY" in line for line in drift))

    def test_incomplete_section_is_unverified_not_clean(self):
        live = clean_live()
        live["completeness"]["issueLabels"] = False
        _drift, _report, unverified = lr.diff(DECLARED, live)
        self.assertTrue(any("issueLabels" in line for line in unverified))

    def test_team_scoped_label_is_report_only(self):
        live = clean_live()
        live["issueLabels"].append(
            {
                "name": "cursor-backup",
                "color": "#6B7280",
                "isGroup": False,
                "team": {"key": "AFC"},
                "parent": None,
            }
        )
        drift, report, _unverified = lr.diff(DECLARED, live)
        self.assertEqual(drift, [])
        self.assertTrue(any("team-scoped label (report-only)" in line for line in report))


if __name__ == "__main__":
    unittest.main()
