#!/usr/bin/env python3
"""Tests for scripts/zulip_reconcile.py (AFC-377).  Run:  python3 -m unittest test_zulip_reconcile -v"""

import json
import unittest
from pathlib import Path

import zulip_reconcile as zr

DECLARED = json.loads((Path(__file__).resolve().parent / "zulip-declared.json").read_text())


def clean_live() -> dict:
    return {
        "channels": [
            {"name": c["name"], "description": c["description"], "public": c["public"]}
            for c in DECLARED["channels"]
        ],
        "users": [
            {
                "email": b["email"],
                "full_name": b.get("displayName") or b["seat"],
                "is_bot": True,
                "is_active": True,
                "role": 400,
            }
            for b in DECLARED["bots"]
        ],
        "user_groups": [{"name": n} for n in DECLARED["userGroupsCheckOnly"]],
        "channel_members": {
            ch: [b["email"] for b in DECLARED["bots"]] for ch in DECLARED["subscriptionChannels"]
        },
    }


class DiffTests(unittest.TestCase):
    def test_clean_snapshot_has_no_drift(self):
        drift, _report, unverified = zr.diff(DECLARED, clean_live())
        self.assertEqual(drift, [])
        self.assertEqual(unverified, [])

    def test_missing_bot_is_drift(self):
        live = clean_live()
        live["users"] = live["users"][1:]
        drift, _report, _unverified = zr.diff(DECLARED, live)
        self.assertTrue(any("bot missing live" in line for line in drift))

    def test_channel_description_mismatch_is_drift(self):
        live = clean_live()
        live["channels"][0]["description"] = "changed elsewhere"
        drift, _report, _unverified = zr.diff(DECLARED, live)
        self.assertTrue(any("description differs" in line for line in drift))

    def test_missing_subscription_is_drift(self):
        live = clean_live()
        bot = DECLARED["bots"][0]["email"]
        live["channel_members"]["Alerts"] = [
            e for e in live["channel_members"]["Alerts"] if e != bot
        ]
        drift, _report, _unverified = zr.diff(DECLARED, live)
        self.assertTrue(any("subscription missing" in line for line in drift))

    def test_missing_section_is_unverified_not_clean(self):
        live = clean_live()
        del live["channel_members"]
        _drift, _report, unverified = zr.diff(DECLARED, live)
        self.assertTrue(any("subscriptions" in line for line in unverified))

    def test_undeclared_bot_is_report_only(self):
        live = clean_live()
        live["users"].append(
            {
                "email": "extra-bot@simplewithus.zulipchat.com",
                "full_name": "Extra",
                "is_bot": True,
                "is_active": True,
                "role": 400,
            }
        )
        drift, report, _unverified = zr.diff(DECLARED, live)
        self.assertEqual(drift, [])
        self.assertTrue(any("not declared (report-only)" in line for line in report))

    def test_declaration_roster_matches_sources(self):
        source = {(b["seat"], b["email"]) for b in zr.declared_roster_from_sources()}
        declared = {(b["seat"], b["email"]) for b in DECLARED["bots"]}
        self.assertEqual(source, declared)


if __name__ == "__main__":
    unittest.main()
