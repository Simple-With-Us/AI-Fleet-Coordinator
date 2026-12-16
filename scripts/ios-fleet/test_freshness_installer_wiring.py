"""Source-only integration qualification. Every install target is synthetic."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import freshness_installer_wiring as wiring
import freshness_publication as pub
from test_freshness_publication import release

HERE = Path(__file__).resolve().parent
OLD = b'// old entry\nimport { adapter } from "./testflight_github_service.mjs";\n'
NEW = b'// new entry\nimport { adapter } from "./testflight_github_service.mjs";\n'
OLD_ADAPTER = b'export const adapter = "old";\n'
NEW_ADAPTER = b'export const adapter = "new";\n'


class InstallerWiringTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="freshness-wiring-fixture-")
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.home = self.tmp / "home"
        self.root = self.home / "apps" / "ios-fleet"
        self.root.mkdir(parents=True)
        self.source_root = self.tmp / "checkout"
        self.legacy = self.source_root / "scripts" / "ios-fleet" / "install-testflight-freshness.sh"
        self.legacy.parent.mkdir(parents=True)
        # The legacy branch comes from the actual installer source, not a
        # substitute copy function. The child gets no real HOME or override.
        shutil.copyfile(HERE / self.legacy.name, self.legacy)
        self.baseline = {name: (b"fixture fixed dependency\n", 0o644) for name in pub.KEEP}
        self.baseline[pub.ENTRY] = (OLD, 0o755)
        self.baseline[pub.ADAPTER] = (OLD_ADAPTER, 0o644)
        self.baseline["../service_zulip.py"] = (b"fixture fixed dependency\n", 0o755)
        # The independent fixture inventory is defined before filesystem IO;
        # installed bytes cannot pick their own expected digest or mode.
        installed = {
            name: [pub.sha(content), mode] for name, (content, mode) in self.baseline.items()
        }
        self.sources = {pub.ENTRY: NEW, pub.ADAPTER: NEW_ADAPTER}
        self.manifest = pub.encode(
            {
                "schema": 1,
                "source_commit": "a" * 40,
                "installed_baseline": installed,
                "source_hashes": {name: pub.sha(content) for name, content in self.sources.items()},
            }
        )
        self.anchor = pub.sha(self.manifest)
        for name, (content, mode) in self.baseline.items():
            dst = self.root / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(content)
            dst.chmod(mode)
            shared = {
                "../service_zulip.py": "scripts/service_zulip.py",
                "../simple_tools/secretscan.py": "scripts/simple_tools/secretscan.py",
                "../fleet-apps.json": "fleet-apps.json",
            }
            src = self.source_root / shared.get(name, "scripts/ios-fleet/" + name)
            src.parent.mkdir(parents=True, exist_ok=True)
            src.write_bytes(content)
        self.env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "C"}

    def publish(self, action="publish", writer=release.atomic_write, manifest=None, anchor=None):
        return wiring.qualify_files(
            self.root,
            manifest or self.manifest,
            anchor or self.anchor,
            self.sources,
            writer,
            action,
        )

    def test_files_and_receipt_then_rollback(self):
        got = self.publish()
        self.assertEqual(got["state"], "verified-files")
        self.assertEqual(self.publish("recover"), got)
        self.assertEqual((self.root / pub.ADAPTER).read_bytes(), OLD_ADAPTER)
        self.assertEqual(self.publish("rollback")["state"], "verified-rollback")
        self.assertEqual((self.root / pub.ENTRY).read_bytes(), OLD)
        self.assertFalse((self.home / "Library").exists())

    def test_observed_drift_cannot_become_its_own_baseline(self):
        registry = self.root / "../fleet-apps.json"
        registry.write_bytes(b"unapproved drift")
        with self.assertRaisesRegex(pub.Refused, "dependency drifted"):
            self.publish()
        injected = json.loads(self.manifest)
        injected["installed_baseline"]["../fleet-apps.json"][0] = pub.sha(registry.read_bytes())
        with self.assertRaisesRegex(pub.Refused, "independently pinned"):
            self.publish(manifest=pub.encode(injected))
        self.assertEqual((self.root / pub.ENTRY).read_bytes(), OLD)

    def test_source_bytes_must_match_review_record(self):
        self.sources[pub.ENTRY] = b"wrong source"
        with self.assertRaisesRegex(pub.Refused, "source hash changed"):
            self.publish()

    def test_unqualified_scanner_link_is_not_followed(self):
        scanner = self.root / "../simple_tools/secretscan.py"
        body = scanner.read_bytes()
        scanner.unlink()
        substitute = self.tmp / "same-scanner-bytes.py"
        substitute.write_bytes(body)
        scanner.symlink_to(substitute)
        with self.assertRaisesRegex(pub.Refused, "noncanonical"):
            self.publish()
        self.assertTrue(scanner.is_symlink())
        self.assertEqual((self.root / pub.ENTRY).read_bytes(), OLD)

    def test_real_legacy_shell_copies_only_after_taking_shared_lock(self):
        (self.legacy.parent / "testflight-apps.json").write_bytes(b"legacy fixture registry\n")
        with pub.writer(self.root), self.assertRaisesRegex(pub.Refused, "other writer"):
            with wiring.legacy_fixture_lock(self.root):
                self.fail("legacy shell must not start while publisher is locked")
        self.assertEqual(
            (self.root / "testflight-apps.json").read_bytes(),
            self.baseline["testflight-apps.json"][0],
        )
        with wiring.legacy_fixture_lock(self.root) as fd:
            with self.assertRaisesRegex(pub.Refused, "other writer"):
                self.publish()
            subprocess.run(
                ["/bin/bash", str(self.legacy), "--no-launchd"],
                env=self.env,
                pass_fds=(fd,),
                check=True,
                capture_output=True,
                timeout=10,
            )
        self.assertEqual(
            (self.root / "testflight-apps.json").read_bytes(), b"legacy fixture registry\n"
        )
        self.assertFalse((self.home / "Library").exists())

    def test_legacy_refuses_after_intent_including_rollback(self):
        self.publish()
        self.publish("rollback")
        with self.assertRaisesRegex(pub.Refused, "publication intent"):
            with wiring.legacy_fixture_lock(self.root):
                self.fail("legacy copy must be refused")

    def test_child_retains_lock_after_wrapper_closes_its_fd(self):
        finished = self.tmp / "release-child"
        acquired = self.tmp / "child-ready"
        with wiring.legacy_fixture_lock(self.root) as fd:
            child = subprocess.Popen(
                [
                    "/bin/bash",
                    "-c",
                    'touch "$1"; for n in {1..100}; do [ -e "$2" ] && exit 0; sleep 0.1; done; exit 9',
                    "fixture",
                    str(acquired),
                    str(finished),
                ],
                env=self.env,
                pass_fds=(fd,),
            )
        # Parent's borrowed fd is closed, but its child still has the same
        # open file description. A new acquire uses a new description.
        try:
            with self.assertRaisesRegex(pub.Refused, "other writer"):
                self.publish()
        finally:
            finished.touch()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
        self.assertEqual(child.returncode, 0)
        self.assertTrue(acquired.is_file())
        self.assertEqual(self.publish()["state"], "verified-files")

    def test_failure_after_switch_recovers_from_same_qualified_record(self):
        def stop_after_switch(path, contents, mode):
            release.atomic_write(path, contents, mode)
            if path == self.root / pub.ENTRY:
                raise InterruptedError("fixture post-switch interruption")

        with self.assertRaises(InterruptedError):
            self.publish(writer=stop_after_switch)
        self.assertEqual(self.publish("recover")["state"], "verified-files")

    def test_fixture_mode_cannot_take_activation_arguments(self):
        result = subprocess.run(
            ["/bin/bash", str(HERE / self.legacy.name), "--qualify-offline", "--activate"],
            env=self.env,
            capture_output=True,
            timeout=5,
        )
        self.assertEqual(result.returncode, 2)
        self.assertFalse((self.home / "Library").exists())


if __name__ == "__main__":
    unittest.main()
