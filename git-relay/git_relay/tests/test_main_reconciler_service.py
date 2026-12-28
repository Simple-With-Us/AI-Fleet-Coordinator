import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

import main_reconciler_service
from host_generation_guard import HostGenerationGuard
from main_reconciler_bootstrap_driver import (
    GitObjectBuilder,
    load_build_runtime,
    observed_inventory,
)
from main_reconciler_service import SteadyReconciler
from main_reconciler_trigger import DEFAULT_REQUIRED_CHECKS, ApprovedMain
from main_release_plan import Refused, inventory_digest

BUILD_RUNTIME = load_build_runtime(Path(__file__).resolve().parents[2] / "build-runtime.py")
FILES = dict(BUILD_RUNTIME.FILES)
SERVER = "git-relay/git_relay/server.py"
TIMER_DISABLE = ("systemctl", "disable", "--now", "git-relay-main-reconciler.timer")

_GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "Steady Service Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Steady Service Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=_GIT_ENV,
    ).stdout.strip()


def _write_payload(repo, marker, *, only=None):
    for path, mode in FILES.items():
        if only is not None and path not in only:
            continue
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"# payload {path} {marker}\n", encoding="utf-8")
        target.chmod(int(mode, 8) & 0o777)


class FakeHostCommand:
    """One injected command surface for the adapter and the service."""

    def __init__(self):
        self.active = True
        self.fail_next_start = False
        self.calls = []

    def __call__(self, args):
        args = tuple(args)
        self.calls.append(args)
        if args[0] == "systemd-analyze":
            return ""
        if args[0] != "systemctl":
            raise AssertionError(args)
        action = args[1]
        if action == "show":
            if self.active:
                return (
                    "LoadState=loaded\nActiveState=active\nSubState=running\n"
                    "MainPID=123\nControlGroup=0::/system.slice/git-relay.service\n"
                )
            return (
                "LoadState=loaded\nActiveState=inactive\nSubState=dead\n"
                "MainPID=0\nControlGroup=0::/system.slice/git-relay.service\n"
            )
        if action == "stop":
            self.active = False
            return ""
        if action == "start":
            if self.fail_next_start:
                self.fail_next_start = False
                raise subprocess.CalledProcessError(1, args)
            self.active = True
            return ""
        if action in ("daemon-reload", "enable", "disable"):
            return ""
        raise AssertionError(args)


class FakeSource:
    def __init__(self, head):
        self.head = head

    def fetch_head(self):
        return self.head

    def require_ancestor(self, baseline, candidate):
        return None


class FakeApproval:
    def require_reviewed(self, commit):
        return ApprovedMain(
            source_commit=commit,
            pull_request=7,
            reviewed_head="3" * 40,
            checks=DEFAULT_REQUIRED_CHECKS,
        )


class MainReconcilerServiceTest(unittest.TestCase):
    def test_systemd_payload_is_gated_and_uses_the_sealed_entrypoint(self):
        root = Path(__file__).resolve().parents[2]
        service = (root / "deploy/systemd/git-relay-main-reconciler.service").read_text()
        timer = (root / "deploy/systemd/git-relay-main-reconciler.timer").read_text()
        self.assertIn(
            "ConditionPathExists=/var/lib/git-relay/generation/state/reconciler-armed",
            service,
        )
        self.assertIn(
            "ExecStart=/usr/bin/python3 /var/lib/git-relay/generation/generations/baseline/git-relay/deploy/main_reconciler_service.py",
            service,
        )
        self.assertNotIn("generations/candidate", service)
        self.assertIn(
            "--read-token-file /var/lib/git-relay/generation/state/read-token",
            service,
        )
        self.assertIn("User=root\n", service)
        self.assertIn("TimeoutStartSec=90\n", service)
        self.assertIn("OnUnitActiveSec=5min\n", timer)
        self.assertIn("Unit=git-relay-main-reconciler.service\n", timer)
        self.assertIn(
            "ConditionPathExists=/var/lib/git-relay/generation/state/reconciler-armed",
            timer,
        )

    def test_runtime_inventory_covers_the_service_dependency_closure(self):
        # The sealed baseline generation is all the steady service can
        # import from: every deploy module in its dependency closure, and
        # must be materialized by build-runtime.py.
        for path in (
            "git-relay/deploy/baseline_inventory.py",
            "git-relay/deploy/host_generation_guard.py",
            "git-relay/deploy/main_reconciler.py",
            "git-relay/deploy/main_reconciler_bootstrap.py",
            "git-relay/deploy/main_reconciler_bootstrap_driver.py",
            "git-relay/deploy/main_reconciler_bootstrap_writer.py",
            "git-relay/deploy/main_reconciler_runtime.py",
            "git-relay/deploy/main_reconciler_service.py",
            "git-relay/deploy/main_reconciler_systemd.py",
            "git-relay/deploy/main_reconciler_trigger.py",
            "git-relay/deploy/main_release_plan.py",
            "git-relay/deploy/main_release_receipt.py",
        ):
            self.assertIn(path, FILES)

    def test_entrypoint_refuses_unarmed_then_enters_the_real_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            repo = Path(tmp) / "repo"
            (root / "state").mkdir(parents=True)
            repo.mkdir()
            args = ["--root", str(root), "--repo", str(repo)]
            with self.assertRaisesRegex(Refused, "main-reconciler-not-armed"):
                main_reconciler_service.main(args)
            (root / "state" / "reconciler-armed").write_text("armed\n")
            os.chmod(root / "state", 0o700)
            # Armed, the entry proceeds into the real steady run and refuses
            # on the missing guard state instead of the old placeholder.
            with self.assertRaisesRegex(Refused, "missing-or-linked-metadata"):
                main_reconciler_service.main(args)

    def test_cli_refusal_is_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            repo = Path(tmp) / "repo"
            root.mkdir()
            repo.mkdir()
            script = Path(__file__).resolve().parents[2] / "deploy/main_reconciler_service.py"
            result = subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "--root",
                    str(root),
                    "--repo",
                    str(repo),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("main-reconciler-not-armed", result.stdout)


class SteadyReconcilerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.repo = base / "repo"
        (self.repo / "git-relay").mkdir(parents=True)
        shutil.copy(
            Path(__file__).resolve().parents[2] / "build-runtime.py",
            self.repo / "git-relay" / "build-runtime.py",
        )
        _write_payload(self.repo, "one")
        _git(self.repo, "init", "-q", "-b", "main")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "one")
        self.commit1 = _git(self.repo, "rev-parse", "HEAD")
        _write_payload(self.repo, "two", only={SERVER})
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "two")
        self.commit2 = _git(self.repo, "rev-parse", "HEAD")
        _write_payload(self.repo, "three", only={SERVER})
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "three")
        self.commit3 = _git(self.repo, "rev-parse", "HEAD")
        self.builder = GitObjectBuilder(self.repo / "git-relay" / "build-runtime.py")
        self.guard_root = base / "guard"
        generations = self.guard_root / "generations"
        generations.mkdir(parents=True)
        baseline_manifest = self.builder.build(self.commit1, generations / "baseline")
        candidate_manifest = self.builder.build(self.commit2, generations / "candidate")
        self.guard = HostGenerationGuard(self.guard_root)
        self.guard.initialize(
            baseline_manifest,
            candidate_manifest,
            fetched_main=self.commit2,
            baseline_is_ancestor=True,
            baseline_expected_paths=FILES,
            candidate_expected_paths=FILES,
            reviewed_release={
                "sourceCommit": self.commit2,
                "candidateInventorySha256": inventory_digest(candidate_manifest["files"]),
            },
            observed=observed_inventory(generations / "baseline", FILES),
        )
        # The bootstrap rehearsal's committed result is the steady entry state.
        ticket = self.guard.prepare()
        self.guard.commit_start(ticket, started=True)
        self.command = FakeHostCommand()
        self.source = FakeSource(self.commit2)

    def reconciler(self, **overrides):
        kwargs = {
            "root": self.guard_root,
            "repo": self.repo,
            "builder": self.builder,
            "source": self.source,
            "approval": FakeApproval(),
            "command": self.command,
            "sleep": lambda _seconds: None,
            "health_probe": lambda _generation: 200,
            "authenticated_read_probe": lambda _generation: True,
            "ledger_probe": lambda: {"inFlightWrites": 0, "unverifiedWrites": 0},
            "staging_parent": self.tmp.name,
        }
        kwargs.update(overrides)
        return SteadyReconciler(**kwargs)

    def state(self, name):
        return json.loads(
            (self.guard_root / "state" / name).read_text(encoding="utf-8")
        )

    def test_first_run_promotes_the_committed_candidate_then_noops(self):
        receipt = self.reconciler().run()
        self.assertEqual(receipt["result"], "noop")
        self.assertEqual(receipt["promotedFrom"], self.commit2)
        self.assertEqual(receipt["timer"], "remain-enabled")
        self.assertEqual(self.state("selector"), "baseline")
        self.assertEqual(self.state("journal"), "initial")
        self.assertEqual(
            self.guard.load_manifest("baseline")["sourceCommit"], self.commit2
        )
        self.assertNotIn(TIMER_DISABLE, self.command.calls)

    def test_second_deploy_commits_and_the_next_run_promotes_it(self):
        self.reconciler().run()
        self.source.head = self.commit3
        receipt = self.reconciler().run()
        self.assertEqual(receipt["result"], "committed")
        self.assertEqual(receipt["timer"], "remain-enabled")
        self.assertEqual(self.state("journal"), "committed")
        self.assertEqual(self.state("selector"), "candidate")
        receipt = self.reconciler().run()
        self.assertEqual(receipt["result"], "noop")
        self.assertEqual(receipt["promotedFrom"], self.commit3)
        self.assertEqual(
            self.guard.load_manifest("baseline")["sourceCommit"], self.commit3
        )
        self.assertNotIn(TIMER_DISABLE, self.command.calls)

    def test_failed_deploy_restores_the_promoted_baseline_and_disables_the_timer(self):
        self.reconciler().run()
        self.source.head = self.commit3
        self.command.fail_next_start = True
        receipt = self.reconciler().run()
        self.assertEqual(receipt["result"], "restored")
        self.assertEqual(receipt["timer"], "disabled")
        self.assertIn(TIMER_DISABLE, self.command.calls)
        self.assertEqual(self.guard.recover(), "baseline")
        self.assertEqual(
            self.guard.load_manifest("baseline")["sourceCommit"], self.commit2
        )
        self.assertEqual(self.state("journal"), "rolled_back")
        baseline_server = (
            self.guard_root / "generations" / "baseline" / SERVER
        ).read_text(encoding="utf-8")
        self.assertIn("two", baseline_server)


if __name__ == "__main__":
    unittest.main()
