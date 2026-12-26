import copy
import plistlib
import stat
import subprocess
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import verify_signed_export as export


class SignedExportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ipa = Path(temp.name) / "Muster.ipa"
        self.app = Path("Payload/MusterIOS.app")
        self.widget = self.app / "PlugIns/MusterWidgets.appex"
        self.leaf = b"fixture-certificate"
        self.make_ipa()

    def make_ipa(self, widget_build="45", extra=None):
        with zipfile.ZipFile(self.ipa, "w") as archive:
            for bundle in (self.app, self.widget):
                identifier = export.BUNDLE_ID + (".widgets" if bundle == self.widget else "")
                info = dict(
                    CFBundleIdentifier=identifier,
                    CFBundleExecutable=bundle.stem,
                    ITSAppUsesNonExemptEncryption=False,
                    CFBundleSupportedPlatforms=["iPhoneOS"],
                    UIDeviceFamily=[1, 2],
                    CFBundleVersion=widget_build if bundle == self.widget else "45",
                    CFBundleShortVersionString="0.1.0",
                )
                archive.writestr(str(bundle / "Info.plist"), plistlib.dumps(info))
                archive.writestr(str(bundle / bundle.stem), b"fixture-executable")
                archive.writestr(str(bundle / "embedded.mobileprovision"), identifier.encode())
            if extra is not None:
                archive.writestr(extra, b"")

    def signing_metadata(self, identifier):
        # Older App ID prefixes are allowed to differ from the signing team.
        signed = {
            "application-identifier": f"PREFIX1234.{identifier}",
            "com.apple.developer.team-identifier": export.TEAM,
            export.GROUP_KEY: [export.APP_GROUP],
        }
        profile = {
            "Entitlements": {**signed, "get-task-allow": False, "beta-reports-active": True},
            "ExpirationDate": datetime(2099, 1, 1),
            "TeamIdentifier": [export.TEAM],
            "Platform": ["iOS"],
            "ApplicationIdentifierPrefix": ["PREFIX1234"],
            "DeveloperCertificates": [self.leaf],
        }
        return signed, profile

    def apple_tool(self, args, **kwargs):
        self.assertEqual(kwargs["timeout"], 60)
        if args[0] == "/usr/bin/security":
            self.assertEqual(args[1:4], ("cms", "-D", "-i"))
            identifier = args[-1].read_text()
            return subprocess.CompletedProcess(
                args, 0, plistlib.dumps(self.signing_metadata(identifier)[1])
            )
        self.assertEqual(args[0], export.CODESIGN)
        bundle = args[-1]
        identifier = export.BUNDLE_ID + (".widgets" if bundle.name == self.widget.name else "")
        if "--verify" in args:
            requirement = next(arg for arg in args if str(arg).startswith("-R="))
            self.assertIn(f'identifier "{identifier}"', requirement)
            self.assertIn(f'certificate leaf[subject.OU] = "{export.TEAM}"', requirement)
            self.assertIn("anchor apple generic", requirement)
            self.assertIn("1.2.840.113635.100.6.1.4", requirement)
            return subprocess.CompletedProcess(args, 0, b"")
        if "--entitlements" in args:
            self.assertIn("--xml", args)
            return subprocess.CompletedProcess(
                args, 0, plistlib.dumps(self.signing_metadata(identifier)[0])
            )
        prefix = args[2].removeprefix("--extract-certificates=")
        Path(f"{prefix}0").write_bytes(self.leaf)
        return subprocess.CompletedProcess(args, 0, b"")

    def test_signed_app_and_widget_use_separate_profiles(self):
        with patch.object(subprocess, "run", side_effect=self.apple_tool) as tool:
            export.verify(self.ipa, "45", "0.1.0")
        self.assertEqual(tool.call_count, 8)

    def test_wrong_version_on_either_bundle(self):
        with patch.object(subprocess, "run", side_effect=self.apple_tool):
            for build, marketing, widget_build in [
                ("46", "0.1.0", "45"),
                ("45", "0.2.0", "45"),
                ("45", "0.1.0", "44"),
            ]:
                with self.subTest(build=build, marketing=marketing, widget_build=widget_build):
                    self.make_ipa(widget_build)
                    with self.assertRaisesRegex(ValueError, "version or build"):
                        export.verify(self.ipa, build, marketing)

    def test_extra_extension_or_nonregular_payload(self):
        link = zipfile.ZipInfo("Payload/link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for extra in ("Payload/../file", link, str(self.app / "PlugIns/Unexpected.appex/")):
            with self.subTest(extra=extra):
                self.make_ipa(extra=extra)
                with self.assertRaises(ValueError):
                    export.verify(self.ipa, "45", "0.1.0")

    def test_rejects_bad_signing_metadata(self):
        signed, profile = self.signing_metadata(export.BUNDLE_ID)
        for section, key, value in [
            ("signed", "application-identifier", "PREFIX1234.other.app"),
            ("signed", "com.apple.developer.team-identifier", "OTHER"),
            ("signed", "get-task-allow", True),
            ("signed", export.GROUP_KEY, []),
            ("profile", "TeamIdentifier", ["OTHER"]),
            ("profile", "ExpirationDate", datetime(2000, 1, 1)),
            ("profile", "ProvisionedDevices", []),
            ("profile", "ProvisionsAllDevices", True),
            ("profile", "DeveloperCertificates", [b"different-certificate"]),
            ("allowed", "application-identifier", "PREFIX1234.*"),
            ("allowed", export.GROUP_KEY, []),
            ("allowed", "beta-reports-active", False),
            ("allowed", "get-task-allow", True),
        ]:
            with self.subTest(section=section, key=key):
                claimed, decoded = copy.deepcopy((signed, profile))
                {"signed": claimed, "profile": decoded, "allowed": decoded["Entitlements"]}[
                    section
                ][key] = value
                with self.assertRaises(ValueError):
                    export.check_profile(self.app, export.BUNDLE_ID, claimed, decoded, self.leaf)

    def test_timeout_does_not_log_tool_arguments_or_partial_output(self):
        failure = subprocess.TimeoutExpired(
            ["private-argument"], 60, output=b"private-output", stderr=b"private-error"
        )
        with (
            patch.object(subprocess, "run", side_effect=failure),
            self.assertRaisesRegex(
                ValueError, r"^MusterIOS.app timed out during distribution signature verification$"
            ),
        ):
            export.verify(self.ipa, "45", "0.1.0")

    def test_tool_failure_does_not_log_profile_data(self):
        failed = subprocess.CompletedProcess(
            [], 1, b"fixture-private-output", b"fixture-private-error"
        )
        with (
            patch.object(subprocess, "run", return_value=failed),
            self.assertRaisesRegex(
                ValueError, r"^MusterIOS.app failed distribution signature verification \(exit 1\)$"
            ),
        ):
            export.verify(self.ipa, "45", "0.1.0")

    @unittest.skipUnless(Path(export.CODESIGN).exists(), "requires macOS codesign")
    def test_macos_rejects_an_unsigned_export(self):
        with self.assertRaisesRegex(ValueError, "failed distribution signature verification"):
            export.verify(self.ipa, "45", "0.1.0")
