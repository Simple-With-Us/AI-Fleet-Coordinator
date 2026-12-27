#!/usr/bin/env python3
"""Tests for scripts/template_sync.py (AFC-376).  Stdlib only."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "template_sync.py"


def build_source(root):
    src = root / "src"
    src.mkdir()
    (src / "fleet-apps.json").write_text(
        json.dumps(
            {
                "owner": "Simple-With-Us",
                "apps": [
                    {"repo": "AI-Fleet-Coordinator", "codeDir": "AI-Fleet-Coordinator"},
                    {"repo": "Repo-A", "codeDir": "Repo-A"},
                    {"repo": "Repo-B", "codeDir": "Repo-B"},
                ],
            }
        )
    )
    (src / "TEMPLATE-AGENTS.md").write_text("# Template\n\nBody.\n")
    wf = src / "github-workflows-template" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text("name: ci\n")
    return src


def run(src, code_root, *extra):
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--source-root",
            str(src),
            "--code-root",
            str(code_root),
            *extra,
        ],
        capture_output=True,
        text=True,
    )


class TemplateSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.src = build_source(self.root)
        self.code = self.root / "code"
        self.code.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def make_clean_repo(self, name):
        repo = self.code / name
        repo.mkdir()
        sys.path.insert(0, str(SCRIPT.parent))
        import template_sync

        (repo / "AGENTS.md").write_text(template_sync.managed_block("# Template\n\nBody.\n"))
        wf = repo / ".github" / "workflows"
        wf.mkdir(parents=True)
        (wf / "ci.yml").write_text("name: ci\n")
        (repo / "renovate.json").write_text(
            json.dumps(
                {
                    "extends": [
                        "config:recommended",
                        "local>Simple-With-Us/AI-Fleet-Coordinator//renovate-presets/fleet",
                    ]
                }
            )
        )
        return repo

    def test_clean(self):
        self.make_clean_repo("Repo-A")
        self.make_clean_repo("Repo-B")
        r = run(self.src, self.code, "--check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("VERDICT CLEAN", r.stdout)

    def test_missing_checkout_is_blocked_not_clean(self):
        self.make_clean_repo("Repo-A")
        r = run(self.src, self.code, "--check")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("REPO Repo-B UNVERIFIED", r.stdout)
        self.assertIn("VERDICT BLOCKED", r.stdout)

    def test_drift_then_apply_then_clean(self):
        repo = self.make_clean_repo("Repo-A")
        self.make_clean_repo("Repo-B")
        (repo / "AGENTS.md").write_text("# Local only\n")
        r = run(self.src, self.code, "--check")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("REPO Repo-A DRIFT agents-block=missing", r.stdout)
        r = run(self.src, self.code, "--apply")
        self.assertIn("APPLIED Repo-A AGENTS.md", r.stdout)
        r = run(self.src, self.code, "--check")
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_malformed_fleet_apps_is_a_precise_error(self):
        (self.src / "fleet-apps.json").write_text(
            json.dumps({"owner": "Simple-With-Us", "apps": [{"codeDir": "X"}]})
        )
        r = run(self.src, self.code, "--check")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("apps[0].repo must be a non-empty string", r.stderr)

    def test_code_dir_outside_code_root_is_a_precise_error(self):
        for bad in ("../outside", "/abs/path", "Repo-A/../../outside"):
            (self.src / "fleet-apps.json").write_text(
                json.dumps(
                    {
                        "owner": "Simple-With-Us",
                        "apps": [{"repo": "Repo-A", "codeDir": bad}],
                    }
                )
            )
            r = run(self.src, self.code, "--check")
            self.assertNotEqual(r.returncode, 0, bad)
            self.assertIn(
                "apps[0].codeDir must be a relative path inside the code root",
                r.stderr,
                bad,
            )

    def test_plan_lists_only_drifted_repos(self):
        repo = self.make_clean_repo("Repo-A")
        self.make_clean_repo("Repo-B")
        (repo / "renovate.json").write_text(json.dumps({"extends": ["config:recommended"]}))
        r = run(self.src, self.code, "--plan")
        plan = json.loads(r.stdout[: r.stdout.rfind("\nVERDICT")])
        self.assertEqual([p["repo"] for p in plan["sync_prs"]], ["Simple-With-Us/Repo-A"])
        self.assertEqual(plan["sync_prs"][0]["files"][0]["path"], "renovate.json")


if __name__ == "__main__":
    unittest.main()
