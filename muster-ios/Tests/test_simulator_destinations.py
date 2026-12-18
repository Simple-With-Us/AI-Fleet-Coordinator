"""Run with python3 -B -m unittest discover -s Tests from muster-ios."""

import contextlib
import io
from pathlib import Path
import tempfile
import unittest

from simulator_destinations import destinations, main


IOS = "com.apple.CoreSimulator.SimRuntime.iOS-"
PHONE = {"name": "iPhone", "udid": "11F00000-ABCD-EF01-0000-000000000001", "isAvailable": True}
TABLET = {"name": "iPad", "udid": "22F00000-ABCD-EF01-0000-000000000002", "isAvailable": True}


class DestinationTests(unittest.TestCase):
    def test_picks_newest_available_device_in_each_family(self):
        older = dict(PHONE, udid="33F00000-ABCD-EF01-0000-000000000003")
        devices = {IOS + "18-2": [older, TABLET], IOS + "26-1": [PHONE],
                   IOS + "26-2": [dict(older, isAvailable=False)], "tvOS": []}
        self.assertEqual(destinations({"devices": devices}), {"iPhone": PHONE["udid"], "iPad": TABLET["udid"]})

    def test_rejects_malformed_or_incomplete_responses_before_output(self):
        for payload in [None, [], {}, {"devices": []}, {"devices": {"bad": 2}},
                        {"devices": {IOS + "18--1": []}}, {"devices": {IOS + "18": [PHONE]}},
                        {"devices": {IOS + "17": [TABLET, PHONE]}}]:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                destinations(payload)

    def test_bad_device_after_valid_pair_cannot_be_ignored(self):
        for bad in [None, {}, dict(PHONE, name=None), dict(TABLET, udid="invalid"),
                    dict(PHONE, isAvailable="yes"), dict(TABLET, isAvailable=1)]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                destinations({"devices": {IOS + "26": [PHONE, TABLET, bad]}})

    def test_cli_malformed_json_has_one_error_and_no_destinations(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "devices.json"
            path.write_text("{", encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output), self.assertRaisesRegex(SystemExit, "Cannot select Muster"):
                main(path)
            self.assertEqual(output.getvalue(), "")
