"""Offline checks for the Mac-deploy freshness registration."""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
unit_id = "ios-testflight-freshness"
spec = importlib.util.spec_from_file_location("mac_deploy_test", REPO / "scripts/mac-deploy.py")
md = importlib.util.module_from_spec(spec)
try:
    import tomllib
except ImportError:
    import tomli

    sys.modules["tomllib"] = tomli
spec.loader.exec_module(md)
sys.path.insert(0, str(REPO / "scripts/ios-fleet"))
import freshness_publication as pub


class FreshnessDeployRouteTest(unittest.TestCase):
    def setUp(self):
        self.unit = next(u for u in md.load_manifest(REPO) if u["id"] == unit_id)
        temp = tempfile.TemporaryDirectory(prefix="freshness-route-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        (self.home / "apps/ios-fleet").mkdir(parents=True)
        self.entry = self.home / "apps/ios-fleet" / pub.ENTRY
        self.entry.write_bytes(b"old entry remains the only live version")

    def test_enabled_unit_has_no_generic_bytes_or_stamp(self):
        self.assertTrue(self.unit["enabled"])
        self.assertEqual(md.file_pairs(self.unit, self.home, REPO), [])
        self.assertEqual(md.backup_targets(self.unit, self.home, REPO), [])
        self.assertNotIn("stamp_file", self.unit)
        with (
            mock.patch.object(md, "git", return_value="a" * 40),
            mock.patch.object(md, "install_unit") as install,
        ):
            self.assertEqual(md._run_locked(self.home, REPO, unit_id, dry=True), 0)
            install.assert_not_called()

    def test_active_shape_special_failure_does_not_restore_or_retry(self):
        unit = dict(self.unit, enabled=True)
        starting = self.entry.read_bytes()
        state = {"units": {}}
        with (
            mock.patch.object(md, "git", return_value="a" * 40),
            mock.patch.object(md, "load_manifest", return_value=[unit]),
            mock.patch.object(md, "load_state", return_value=state),
            mock.patch.object(md, "save_state"),
            mock.patch.object(md, "log") as log,
            mock.patch.object(md, "prepare_unit") as prep,
            mock.patch.object(md, "make_backup") as backup,
            mock.patch.object(md, "restore_backup") as restore,
            mock.patch.object(md, "install_unit", side_effect=md.Retryable("interrupted")),
        ):
            self.assertEqual(md._run_locked(self.home, REPO, unit_id, dry=False), 1)
            prep.assert_not_called()
            backup.assert_not_called()
            restore.assert_not_called()
            self.assertIn("no generic restore", log.call_args.args[1])
        self.assertEqual(self.entry.read_bytes(), starting)
        self.assertIn("bad", state["units"][unit_id])
        self.assertNotIn("retry_after", state["units"][unit_id])

    def test_manifest_cannot_overlay_restore_or_stamp_on_reserved_unit(self):
        actual = (REPO / "deploy/mac/installs.toml").read_text()
        tmp = self.home / "deploy/mac"
        tmp.mkdir(parents=True)
        import hashlib

        before = hashlib.sha256(self.entry.read_bytes()).hexdigest()
        for forbidden in (
            'backup = ["$HOME/apps/ios-fleet"]',
            'stamp_file = "$HOME/apps/ios-fleet/.stamp"',
            'files = [{ src = "x", dst = "$HOME/apps/ios-fleet/ios_testflight_freshness.mjs" }]',
        ):
            with self.subTest(forbidden=forbidden):
                (tmp / "installs.toml").write_text(actual + "\n" + forbidden + "\n")
                with self.assertRaisesRegex(md.Failed, "unsafe installer-owned transaction"):
                    md.load_manifest(self.home)
        self.assertEqual(before, hashlib.sha256(self.entry.read_bytes()).hexdigest())

    def test_driver_refuses_before_touching_host_outside_the_managed_lane(self):
        driver = REPO / "scripts/ios-fleet/publish_freshness_revision.py"
        p = subprocess.run(
            [sys.executable, "-I", "-B", str(driver), "publish"],
            capture_output=True,
            text=True,
            timeout=5,
            env={"HOME": str(self.home)},
        )
        self.assertEqual(p.returncode, 2)
        self.assertRegex(p.stderr, "Darwin|managed Mac runtime lane")
        self.assertFalse((self.home / ".fleet-deploy").exists())

    def test_runtime_binding_embeds_only_into_installed_entrypoint(self):
        paths = REPO / "scripts/ios-fleet"
        sources = {name: (paths / name).read_bytes() for name in (pub.ENTRY, pub.ADAPTER)}
        pins = {name: ("1" * 64, 0o644) for name in (*pub.KEEP, pub.ENTRY)}
        upstream = {name: pub.sha(contents) for name, contents in sources.items()}
        normal = pub.prepare("a" * 40, pins, upstream, sources)
        bound = pub.prepare("a" * 40, pins, upstream, sources, bind_runtime_receipt=True)
        parsed = json.loads(bound.record)
        marker = f'      publicationRevision: "{parsed["publication_revision"]}",\n'.encode()
        self.assertEqual(bound.entry.count(marker), 1)
        self.assertEqual(bound.entry.replace(marker, b"", 1), normal.entry)
        self.assertEqual(bound.adapter, normal.adapter)
        self.assertNotIn("publication_revision", json.loads(normal.record))
        self.assertEqual(parsed["entry_sha256"], pub.sha(bound.entry))


if __name__ == "__main__":
    unittest.main()
