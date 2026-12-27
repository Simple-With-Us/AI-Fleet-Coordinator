"""Run with python3 -B -m unittest discover -s Tests from muster-ios."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from simulator_destinations import destinations, main

IOS = "com.apple.CoreSimulator.SimRuntime.iOS-"
PHONE = {"name": "iPhone", "udid": "11F00000-ABCD-EF01-0000-000000000001", "isAvailable": True}
TABLET = {"name": "iPad", "udid": "22F00000-ABCD-EF01-0000-000000000002", "isAvailable": True}


class DestinationTests(unittest.TestCase):
    def test_picks_newest_available_device_in_each_family(self):
        older = dict(PHONE, udid="33F00000-ABCD-EF01-0000-000000000003")
        devices = {
            IOS + "18-2": [older, TABLET],
            IOS + "26-1": [PHONE],
            IOS + "26-2": [dict(older, isAvailable=False)],
            "tvOS": [],
        }
        self.assertEqual(
            destinations({"devices": devices}), {"iPhone": PHONE["udid"], "iPad": TABLET["udid"]}
        )

    def test_rejects_malformed_or_incomplete_responses_before_output(self):
        for payload in [
            None,
            [],
            {},
            {"devices": []},
            {"devices": {"bad": 2}},
            {"devices": {IOS + "18--1": []}},
            {"devices": {IOS + "18": [PHONE]}},
            {"devices": {IOS + "17": [TABLET, PHONE]}},
        ]:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                destinations(payload)

    def test_bad_device_after_valid_pair_cannot_be_ignored(self):
        for bad in [
            None,
            {},
            dict(PHONE, name=None),
            dict(TABLET, udid="invalid"),
            dict(PHONE, isAvailable="yes"),
            dict(TABLET, isAvailable=1),
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                destinations({"devices": {IOS + "26": [PHONE, TABLET, bad]}})

    def test_cli_malformed_json_has_one_error_and_no_destinations(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "devices.json"
            path.write_text("{", encoding="utf-8")
            output = io.StringIO()
            with (
                contextlib.redirect_stdout(output),
                self.assertRaisesRegex(SystemExit, "Cannot select Muster"),
            ):
                main(path)
            self.assertEqual(output.getvalue(), "")


class JourneyRunnerTests(unittest.TestCase):
    def expected_builds(self, *devices):
        return [
            f"{device['udid']} {config}" for device in devices for config in ("Release", "Debug")
        ]

    def run_journeys(self, *, fail_destination="", selector_output=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tests = root / "Tests"
            tests.mkdir()
            commands = root / "bin"
            commands.mkdir()
            original = Path(__file__).parent
            runner = tests / "run-simulator-journeys.sh"
            selector = tests / "simulator_destinations.py"
            # Keep the runner's preflight successful without recursively running this fixture.
            shutil.copyfile(original / runner.name, runner)
            (tests / "test_simulator_destinations.py").write_text(
                "import unittest\n"
                "class FixturePreflight(unittest.TestCase):\n"
                "    def test_preflight(self):\n"
                "        pass\n",
                encoding="utf-8",
            )
            if selector_output is None:
                shutil.copyfile(original / selector.name, selector)
            else:
                selector.write_text(f"print({selector_output!r}, end='')\n", encoding="utf-8")

            for name, body in {
                "xcodegen": 'test "$*" = "generate --spec project-ui-tests.yml"\n',
                "xcrun": 'test "$*" = "simctl list devices available --json" || exit 2\n'
                'cat "$MOCK_DEVICES"\n',
                "xcodebuild": 'cat >> "$MOCK_STDIN"\n'
                'case "$*" in\n'
                '  *"-scheme MusterReleaseJourney -configuration Release "*"-only-testing:MusterJourneyTests/ReleaseWelcomeTests"*) config=Release ;;\n'
                '  *"-scheme MusterIOS -configuration Debug "*"-skip-testing:MusterJourneyTests/ReleaseWelcomeTests"*) config=Debug ;;\n'
                "  *) exit 2 ;;\n"
                "esac\n"
                'while [ "$#" -gt 1 ] && [ "$1" != "-destination" ]; do shift; done\n'
                'test "$1" = "-destination" && [ "$#" -gt 1 ] || exit 2\n'
                "destination=${2##*,id=}\n"
                'printf "%s %s\\n" "$destination" "$config" >> "$MOCK_BUILDS"\n'
                'test "$destination" != "$MOCK_FAIL_DESTINATION"\n',
            }.items():
                command = commands / name
                command.write_text("#!/bin/sh\n" + body, encoding="utf-8")
                command.chmod(0o700)

            devices = root / "devices.json"
            devices.write_text(
                json.dumps({"devices": {IOS + "26": [PHONE, TABLET]}}), encoding="utf-8"
            )
            stdin_log, builds = root / "stdin", root / "builds"
            stdin_log.touch()
            builds.touch()
            result = subprocess.run(
                ["/bin/bash", str(runner)],
                check=False,
                env={
                    **os.environ,
                    "PATH": f"{commands}{os.pathsep}{os.environ['PATH']}",
                    "RUNNER_TEMP": directory,
                    "MOCK_DEVICES": str(devices),
                    "MOCK_STDIN": str(stdin_log),
                    "MOCK_BUILDS": str(builds),
                    "MOCK_FAIL_DESTINATION": fail_destination,
                },
                capture_output=True,
                text=True,
                timeout=15,
            )
            return result, builds.read_text().splitlines(), stdin_log.read_bytes()

    def test_build_reading_stdin_cannot_consume_the_next_family(self):
        result, builds, stdin = self.run_journeys()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(builds, self.expected_builds(PHONE, TABLET), result.stderr)
        self.assertEqual(stdin, b"")

    def test_attempts_ipad_even_when_iphone_build_fails(self):
        result, builds, stdin = self.run_journeys(fail_destination=PHONE["udid"])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(builds, self.expected_builds(PHONE, TABLET), result.stderr)
        self.assertEqual(stdin, b"")

    def test_missing_family_cannot_return_success(self):
        result, builds, _ = self.run_journeys(selector_output=f"iPhone {PHONE['udid']}\n")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(builds, self.expected_builds(PHONE), result.stderr)
        self.assertIn("must attempt both iPhone and iPad", result.stderr)
