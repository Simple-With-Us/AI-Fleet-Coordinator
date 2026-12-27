"""Offline qualification: python3 scripts/ios-fleet/test_freshness_publication.py -v.

Set AFC_EXACT_ENTRY and AFC_EXACT_ADAPTER to also exercise the exact #3070
pair. No provider calls are made. Requires Node and the repo's fleet CLI writer.
"""

import importlib.util
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

import freshness_publication as pub

spec = importlib.util.spec_from_file_location(
    "fleet_release", Path(__file__).resolve().parents[1] / "fleet-cli-release.py"
)
release = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = release
# The imported receiver normally requires Python 3.11. This test calls only
# its atomic writer. Python 3.10 runners can use the equivalent TOML library.
try:
    import tomllib
except ImportError:
    import tomli

    sys.modules["tomllib"] = tomli
spec.loader.exec_module(release)

SOURCE = "029d5f8989c21786a6bb7b98b0a34415d5d518c7"
EXACT = {
    pub.ENTRY: (
        "AFC_EXACT_ENTRY",
        "bbcccd5b647a49cc23bff647b720c2d13e39b61566e27257c2504904b0b80e63",
    ),
    pub.ADAPTER: (
        "AFC_EXACT_ADAPTER",
        "080c05194b324608d0cb2f54205be1cd07b2c2b2dcba9cab65bd26f92db95f26",
    ),
}


class PublicationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enter_dir()
        self.root = self.tmp / "ios-fleet"
        self.root.mkdir()
        self.entry = self.root / pub.ENTRY
        self.old_adapter = self.root / pub.ADAPTER
        self.entry.write_bytes(self.synthetic(b"old"))
        for name in pub.KEEP:
            p = self.root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"// unchanged fixture\n")
        self.old_adapter.write_bytes(b'export const adapter = "old";\n')
        self.before = {name: pub.pin(self.root / name) for name in (pub.ENTRY, *pub.KEEP)}
        self.sources = {
            pub.ENTRY: self.synthetic(b"new"),
            pub.ADAPTER: b'export const adapter = "new";\n',
        }
        self.plan = self.make_plan(self.sources)

    def enter_dir(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        return Path(t.name).resolve()

    def synthetic(self, version):
        return (
            b'import { adapter } from "./testflight_github_service.mjs";\n'
            b'import { createInterface } from "node:readline";\n'
            b'if (process.argv.includes("--pause")) { console.log("ready"); '
            b"const io = createInterface({input:process.stdin}); "
            b"for await (const line of io) { io.close(); break; } }\n"
            b'console.log("' + version + b':" + adapter);\n'
        )

    def make_plan(self, sources):
        return pub.prepare(
            SOURCE, self.before, {k: pub.sha(v) for k, v in sources.items()}, sources
        )

    def do(self, action="publish", plan=None, writer=release.atomic_write):
        return pub.publication(self.root, plan or self.plan, writer, action)

    def run_entry(self, *args):
        return subprocess.check_output(
            ["node", str(self.entry), *args], text=True, timeout=10
        ).strip()

    @contextmanager
    def node_child(self, *args):
        child = subprocess.Popen(
            ["node", *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        try:
            yield child
        finally:
            try:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=5)
            finally:
                child.stdin.close()
                child.stdout.close()

    def expect_ready(self, child, expected):
        ready, _, _ = select.select([child.stdout], [], [], 10)
        self.assertTrue(ready, "Node fixture did not announce readiness")
        self.assertEqual(child.stdout.readline().strip(), expected)

    def kill_around(self, path, after, action="publish"):
        pid = os.fork()
        if not pid:

            def interrupted(p, data, mode):
                if p == path and not after:
                    os._exit(47)
                release.atomic_write(p, data, mode)
                if p == path and after:
                    os._exit(47)

            try:
                self.do(action=action, writer=interrupted)
            except BaseException:
                os._exit(48)
            os._exit(49)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 47)

    def test_real_node_only_observes_complete_pairs(self):
        self.assertEqual(self.run_entry(), "old:old")
        with self.node_child(str(self.entry), "--pause") as older:
            self.expect_ready(older, "ready")
            self.assertEqual(self.do()["state"], "verified-files")
            self.assertEqual(self.run_entry(), "new:new")
            out, _ = older.communicate("continue\n", timeout=10)
            self.assertEqual(out.strip(), "old:old")
        self.assertEqual(self.do("rollback")["state"], "verified-rollback")
        self.assertEqual(self.run_entry(), "old:old")
        self.assertTrue((self.root / self.plan.sibling).is_file())
        for name, expected in self.before.items():
            self.assertEqual(pub.pin(self.root / name), expected)

    def test_old_entry_resolves_adapter_after_pointer_switch(self):
        # Pause actual ESM resolution after Node has read the old entrypoint
        # but before it resolves that entrypoint's unversioned adapter import.
        gate = self.tmp / "esm-gate.mjs"
        gate.write_text("""import { registerHooks } from "node:module";
import fs from "node:fs";
registerHooks({ resolve(specifier, context, next) {
  if (specifier === "./testflight_github_service.mjs") {
    console.log("resolving-old-adapter");
    fs.readSync(0, Buffer.alloc(1), 0, 1, null);
  }
  return next(specifier, context);
}});
""")
        with self.node_child("--import", str(gate), str(self.entry)) as older:
            self.expect_ready(older, "resolving-old-adapter")
            self.assertEqual(self.do()["state"], "verified-files")
            self.assertEqual(self.run_entry(), "new:new")
            out, _ = older.communicate("x", timeout=10)
            self.assertEqual(out.strip(), "old:old")

    def test_interrupted_fixture_reaps_paused_child(self):
        with self.assertRaises(KeyboardInterrupt):
            with self.node_child(str(self.entry), "--pause") as older:
                self.expect_ready(older, "ready")
                raise KeyboardInterrupt
        self.assertIsNotNone(older.returncode)
        self.assertTrue(older.stdin.closed and older.stdout.closed)

    def test_exact_source_pair_still_runs_existing_help(self):
        if not all(os.environ.get(key) for key, _ in EXACT.values()):
            self.skipTest("exact upstream pair not supplied")
        sources = {}
        for name, (key, digest) in EXACT.items():
            data = Path(os.environ[key]).read_bytes()
            self.assertEqual(pub.sha(data), digest)
            sources[name] = data
        for name in (
            "testflight_infisical_key.mjs",
            "asc_scoped_creds.mjs",
            "testflight_dispatch_reconcile.mjs",
        ):
            shutil.copyfile(Path(os.environ["AFC_EXACT_ADAPTER"]).parent / name, self.root / name)
            self.before[name] = pub.pin(self.root / name)
        plan = self.make_plan(sources)
        result = self.do(plan=plan)
        self.assertEqual(result["state"], "verified-files")
        output = self.run_entry("--help")
        self.assertIn("--ship-behind", output)
        self.assertIn("--alert", output)
        self.assertEqual(pub.pin(self.old_adapter), self.before[pub.ADAPTER])

    def test_death_before_intent_leaves_old_pair(self):
        self.kill_around(self.root / self.plan.sibling, after=True)
        self.assertEqual(self.run_entry(), "old:old")
        with self.assertRaisesRegex(pub.Refused, "no matching publication intent"):
            self.do("recover")
        self.assertEqual(self.do()["state"], "verified-files")

    def test_death_before_pointer_does_not_auto_promote(self):
        self.kill_around(self.entry, after=False)
        self.assertEqual(self.do("recover")["state"], "not-applied")
        self.assertEqual(self.run_entry(), "old:old")
        with self.assertRaisesRegex(pub.Refused, "must be reviewed"):
            self.do()

    def test_death_after_pointer_regenerates_receipt(self):
        self.kill_around(self.entry, after=True)
        self.assertEqual(self.run_entry(), "new:new")
        receipt = self.do("recover")
        self.assertEqual(receipt["state"], "verified-files")
        self.assertEqual(json.loads((self.root / pub.STATE / "receipt.json").read_bytes()), receipt)

    def test_death_before_rollback_pointer_is_not_rollback_proof(self):
        self.do()
        self.kill_around(self.entry, after=False, action="rollback")
        self.assertEqual(self.do("recover")["state"], "rollback-incomplete-review-required")
        self.assertEqual(self.run_entry(), "new:new")
        self.assertEqual(self.do("rollback")["state"], "verified-rollback")

    def test_death_after_rollback_pointer_regenerates_rollback_receipt(self):
        self.do()
        self.kill_around(self.entry, after=True, action="rollback")
        self.assertEqual(self.do("recover")["state"], "verified-rollback")
        self.assertEqual(self.run_entry(), "old:old")

    def test_shared_dependency_drift_refuses_before_switch(self):
        (self.root / "../fleet-apps.json").write_bytes(b"different\n")
        with self.assertRaisesRegex(pub.Refused, "dependency drifted"):
            self.do()
        self.assertEqual(self.run_entry(), "old:old")

    def test_post_switch_adapter_tamper_refuses_receipt(self):
        self.do()
        (self.root / self.plan.sibling).write_bytes(b"different\n")
        with self.assertRaisesRegex(pub.Refused, "not the attested revision"):
            self.do("recover")

    def test_immutable_sibling_collision_refuses(self):
        (self.root / self.plan.sibling).write_bytes(b"different\n")
        with self.assertRaisesRegex(pub.Refused, "path collision"):
            self.do()
        self.assertEqual(pub.pin(self.entry), self.before[pub.ENTRY])

    def test_symlink_refuses(self):
        self.old_adapter.unlink()
        self.old_adapter.symlink_to(self.entry)
        with self.assertRaisesRegex(pub.Refused, "noncanonical"):
            self.do()

    def test_busy_writer_refuses(self):
        with pub.writer(self.root), self.assertRaisesRegex(pub.Refused, "other writer"):
            self.do()

    def test_wrong_upstream_pin_refuses(self):
        with self.assertRaisesRegex(pub.Refused, "source hash changed"):
            pub.prepare(SOURCE, self.before, {k: "0" * 64 for k in self.sources}, self.sources)


if __name__ == "__main__":
    unittest.main()
