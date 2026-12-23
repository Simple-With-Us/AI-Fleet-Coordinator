"""The integration-only path must never reach full onboarding side effects."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / "onboard-new-app.sh"
ORIGIN = "https://github.com/example-org/Example-App.git"


class ProvisionOnlyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.code = self.root / "Code"
        self.code.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.repo = self.root / "upstream"
        self.dest = self.code / "Example-Integration"
        self.registry = self.root / "fleet-apps.json"
        self.write_registry([{"repo": "Example-App", "codeDir": self.dest.name}])
        self.log = self.root / "calls"
        self.git_bin = shutil.which("git")
        self.env = dict(
            os.environ,
            HOME=str(self.root),
            CODE_ROOT=str(self.code),
            FLEET_OWNER="example-org",
            FLEET_APPS_JSON=str(self.registry),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            PATH=str(self.bin) + os.pathsep + os.environ["PATH"],
            TEST_ORIGIN=ORIGIN,
            TEST_REPO=str(self.repo),
            TEST_GIT=self.git_bin,
            TEST_CALLS=str(self.log),
        )
        for name in ("TEST_DENY_CLONE", "FLEET_CODE_ROOT"):
            self.env.pop(name, None)
        self.git("init", "-q", "-b", "main", str(self.repo))
        (self.repo / "README.md").write_text("Example\n")
        self.git("-C", str(self.repo), "add", "README.md")
        self.git("-C", str(self.repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Fixture")
        self.install_stub(
            "git",
            '#!/bin/bash\n'
            'printf "git %s\\n" "$*" >> "$TEST_CALLS"\n'
            'if [ "$1" = clone ]; then\n'
            '  if [ "${TEST_DENY_CLONE:-0}" = 1 ]; then echo "placement denied" >&2; exit 77; fi\n'
            '  exec "$TEST_GIT" -c "url.file://$TEST_REPO.insteadOf=$TEST_ORIGIN" "$@"\n'
            'fi\n'
            'exec "$TEST_GIT" "$@"\n',
        )
        for name in ("gh", "cp", "mkdir"):
            self.install_stub(name, f'#!/bin/bash\nprintf "{name}\\n" >> "$TEST_CALLS"\nexit 90\n')

    def write_registry(self, apps):
        self.registry.write_text(json.dumps({"owner": "example-org", "apps": apps}))

    def install_stub(self, name, text):
        stub = self.bin / name
        stub.write_text(text)
        stub.chmod(0o700)

    def git(self, *args):
        return subprocess.check_output([self.git_bin, *args], env=self.env, text=True).strip()

    def provision(self, *args, repo="Example-App"):
        return subprocess.run(
            ["bash", str(SCRIPT), "--provision-only", "--repo", repo, *args],
            env=self.env, text=True, capture_output=True, check=False,
        )

    def test_clones_only_and_second_run_leaves_the_integration_tree_intact(self):
        result = self.provision()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), [
            f"git clone --origin origin --branch main --single-branch --no-recurse-submodules -- {ORIGIN} {self.dest}",
        ])
        self.assertEqual(self.git("-C", str(self.dest), "rev-parse", "@{upstream}"), self.git("-C", str(self.repo), "rev-parse", "HEAD"))
        self.assertEqual((self.dest / "README.md").read_text(), "Example\n")
        self.assertFalse((self.dest / "LICENSE").exists())
        before = self.dest.stat().st_ino
        self.git("-C", str(self.dest), "config", "remote.origin.url", "https://github.com/EXAMPLE-ORG/example-app.git")
        again = self.provision(repo="example-app")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("left unchanged", again.stdout)
        self.assertEqual(self.dest.stat().st_ino, before)
        self.assertEqual(sum(line.startswith("git clone ") for line in self.log.read_text().splitlines()), 1)

    def test_invalid_or_conflicting_inputs_cannot_reach_any_tool(self):
        for opts, repo in ((["--create-repo"], "Example-App"), (["--code-dir", "Other"], "Example-App"), ([], "../escape"), ([], "Example-App.git"), (["--owner", "bad/owner"], "Example-App")):
            with self.subTest(opts=opts, repo=repo):
                self.assertEqual(self.provision(*opts, repo=repo).returncode, 2)
        self.assertFalse(self.log.exists())
        self.assertFalse(self.dest.exists())

    def test_dry_run_and_occupied_destination_do_not_write(self):
        result = self.provision("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(ORIGIN, result.stdout)
        self.assertFalse(self.log.exists())
        self.assertFalse(self.dest.exists())
        self.dest.symlink_to(self.root / "missing")
        blocked = self.provision()
        self.assertEqual(blocked.returncode, 2)
        self.assertTrue(self.dest.is_symlink())
        self.assertFalse(self.log.exists())

    def test_existing_empty_folder_can_be_seeded(self):
        self.dest.mkdir()
        result = self.provision()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("-C", str(self.dest), "symbolic-ref", "HEAD"), "refs/heads/main")

    def test_guard_denial_is_returned_without_retry_or_fallback(self):
        self.env["TEST_DENY_CLONE"] = "1"
        result = self.provision()
        self.assertEqual(result.returncode, 77)
        self.assertIn("placement denied", result.stderr)
        self.assertFalse(self.dest.exists())
        self.assertEqual(len(self.log.read_text().splitlines()), 1)

    def test_fleet_code_root_takes_precedence(self):
        fleet_code = self.root / "FleetCode"
        fleet_code.mkdir()
        self.env["FLEET_CODE_ROOT"] = str(fleet_code)
        result = self.provision()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.dest.exists())
        self.assertTrue((fleet_code / self.dest.name / ".git").is_dir())

    def test_unregistered_duplicate_and_colliding_apps_do_not_reach_git(self):
        good = {"repo": "Example-App", "codeDir": self.dest.name}
        conflicts = [{"repo": "Other-App", "codeDir": name} for name in (
            self.dest.name.lower(), "Example.Integration", "ExampleIntegration",
        )]
        cases = ([], [good, good], *([good, conflict] for conflict in conflicts),
                 [{**good, "codeDir": "../outside"}])
        for apps in cases:
            with self.subTest(apps=apps):
                self.write_registry(apps)
                before = self.registry.read_bytes()
                result = self.provision()
                self.assertEqual(result.returncode, 2)
                if not apps or len(apps) > 1:
                    self.assertIn(str(self.registry), result.stderr)
                self.assertEqual(self.registry.read_bytes(), before)
        self.assertFalse(self.log.exists())
        self.assertFalse(self.dest.exists())
