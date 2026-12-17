"""Use real Git objects and the existing builder; no network or service."""

import copy
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

from main_release_plan import Refused, inventory_digest, plan_release


class BuilderIntegrationTest(unittest.TestCase):
    def test_real_builder_bytes_and_mixed_baseline_refusal(self):
        spec = importlib.util.spec_from_file_location(
            "relay_builder", Path(__file__).resolve().parents[2] / "build-runtime.py"
        )
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            builder.REPOSITORY = repo

            def git(*args):
                return (
                    subprocess.check_output(
                        ["git", "-C", str(repo), *args], timeout=10, stderr=subprocess.DEVNULL
                    )
                    .decode()
                    .strip()
                )

            git("init", "-q")
            git("config", "user.email", "fixture@example.invalid")
            git("config", "user.name", "Offline fixture")
            for path, mode in builder.FILES.items():
                item = repo / path
                item.parent.mkdir(parents=True, exist_ok=True)
                item.write_text("# fixture baseline\n")
                item.chmod(int(mode, 8) & 0o777)
            git("add", ".")
            git("commit", "-qm", "fixture baseline")
            base = git("rev-parse", "HEAD")
            changed = "git-relay/git_relay/server.py"
            (repo / changed).write_text("# fixture candidate\n")
            git("commit", "-qam", "fixture candidate")
            git("update-ref", "refs/remotes/origin/main", "HEAD")
            main = git("rev-parse", "refs/remotes/origin/main")
            git("merge-base", "--is-ancestor", base, main)
            before = builder.build_runtime(base, root / "before")
            after = builder.build_runtime(main, root / "after")
            reviewed = {
                "sourceCommit": main,
                "candidateInventorySha256": inventory_digest(after["files"]),
            }
            live = copy.deepcopy(before["files"])
            args = dict(
                fetched_main=main,
                baseline_is_ancestor=True,
                baseline_expected_paths=builder.FILES,
                candidate_expected_paths=builder.FILES,
                reviewed_release=reviewed,
            )
            self.assertEqual(plan_release(before, after, live, **args)["paths"], (changed,))
            live["scripts/fleet_infisical.py"]["sha256"] = "0" * 64
            with self.assertRaisesRegex(Refused, "installed-baseline-not-exact"):
                plan_release(before, after, live, **args)
