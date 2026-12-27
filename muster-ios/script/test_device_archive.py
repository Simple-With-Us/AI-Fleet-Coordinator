import plistlib
import tempfile
import unittest
from pathlib import Path

from verify_device_archive import verify


class DeviceArchiveTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.archive = Path(directory.name)
        self.app = self.archive / "Products/Applications/MusterIOS.app"
        self.widget = self.app / "PlugIns/MusterWidgets.appex"
        self.widget.mkdir(parents=True)
        self.bundle(self.app)
        self.bundle(self.widget)

    def bundle(self, path, **changes):
        identifier = "com.simplewithus.muster.ios"
        if path == self.widget:
            identifier += ".widgets"
        info = dict(
            CFBundleIdentifier=identifier,
            CFBundleExecutable=path.stem,
            ITSAppUsesNonExemptEncryption=False,
            CFBundleSupportedPlatforms=["iPhoneOS"],
            UIDeviceFamily=[1, 2],
            CFBundleVersion="45",
            CFBundleShortVersionString="0.1.0",
        )
        info.update(changes)
        (path / path.stem).touch()
        (path / "Info.plist").write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_BINARY))

    def test_device_archive(self):
        self.assertEqual(verify(self.archive), ("0.1.0", "45"))

    def test_requires_boolean_export_flag_in_device_app(self):
        for value in (True, "false", 0):
            with self.subTest(value=value):
                self.bundle(self.app, ITSAppUsesNonExemptEncryption=value)
                with self.assertRaisesRegex(ValueError, "encryption declaration"):
                    verify(self.archive)

    def test_missing_version_even_when_app_and_widget_match(self):
        for key in ("CFBundleShortVersionString", "CFBundleVersion"):
            with self.subTest(key=key):
                self.bundle(self.app, **{key: ""})
                self.bundle(self.widget, **{key: ""})
                with self.assertRaisesRegex(ValueError, "Missing marketing version or build"):
                    verify(self.archive)

    def test_inherited_notification_extension(self):
        (self.widget.parent / "MusterNotifications.appex").mkdir()
        with self.assertRaisesRegex(ValueError, "only the embedded"):
            verify(self.archive)

    def test_unembedded_widget(self):
        self.widget.rename(self.archive / self.widget.name)
        with self.assertRaisesRegex(ValueError, "only the embedded"):
            verify(self.archive)

    def test_bad_products(self):
        for path, key, value in [
            (self.app, "CFBundleSupportedPlatforms", ["iPhoneSimulator"]),
            (self.widget, "CFBundleIdentifier", "services.jays.Muster.ios.ci.Widgets"),
            (self.app, "UIDeviceFamily", [1]),
            (self.widget, "CFBundleVersion", "44"),
            (self.widget, "CFBundleExecutable", "missing"),
        ]:
            with self.subTest(key=key):
                self.bundle(path, **{key: value})
                with self.assertRaises(ValueError):
                    verify(self.archive)
                self.bundle(path)
