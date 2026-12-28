import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

from host_generation_guard import render_drop_in
from main_reconciler_bootstrap import DROP_IN_PATH, SERVICE_PATH, TIMER_PATH
from main_reconciler_bootstrap_driver import (
    GitObjectBuilder,
    ProductionBootstrapDriver,
    _NoRedirect,
    front_whoami_probe,
    load_build_runtime,
    loopback_health_probe,
    outcomes_ledger_probe,
)
from main_reconciler_trigger import DEFAULT_REQUIRED_CHECKS, ApprovedMain
from main_release_plan import Refused

BUILD_RUNTIME = load_build_runtime(Path(__file__).resolve().parents[2] / "build-runtime.py")
FILES = dict(BUILD_RUNTIME.FILES)
SERVER = "git-relay/git_relay/server.py"
TIMER_UNIT = "git-relay-main-reconciler.timer"

_GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "Bootstrap Driver Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Bootstrap Driver Test",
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
    """One injected command surface for the writer, adapter and driver."""

    def __init__(self):
        self.active = True
        self.fail_next_start = False
        self.fail_enable = False
        self.fail_disable = False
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
        if action == "enable" and self.fail_enable:
            raise subprocess.CalledProcessError(1, args)
        if action == "disable" and self.fail_disable:
            raise subprocess.CalledProcessError(1, args)
        if action in ("daemon-reload", "enable", "disable"):
            return ""
        raise AssertionError(args)


class FakeSource:
    def __init__(self, head):
        self.head = head
        self.ancestor_calls = []

    def fetch_head(self):
        return self.head

    def require_ancestor(self, baseline, candidate):
        self.ancestor_calls.append((baseline, candidate))


class FakeApproval:
    def __init__(self):
        self.commits = []

    def require_reviewed(self, commit):
        self.commits.append(commit)
        return ApprovedMain(
            source_commit=commit,
            pull_request=7,
            reviewed_head="3" * 40,
            checks=DEFAULT_REQUIRED_CHECKS,
        )


class FakeClassifier:
    def __init__(self, report):
        self.report = report
        self.calls = []

    def __call__(self, repo, deployed):
        self.calls.append((repo, deployed))
        return self.report


class ProductionBootstrapDriverTest(unittest.TestCase):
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
        _write_payload(self.repo, "base")
        _git(self.repo, "init", "-q", "-b", "main")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "baseline")
        self.baseline_commit = _git(self.repo, "rev-parse", "HEAD")
        _write_payload(self.repo, "candidate", only={SERVER})
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "candidate")
        self.main_commit = _git(self.repo, "rev-parse", "HEAD")
        self.builder = GitObjectBuilder(self.repo / "git-relay" / "build-runtime.py")
        self.deployed = base / "deployed"
        artifact = base / "artifact"
        self.builder.build(self.baseline_commit, artifact)
        shutil.copytree(artifact, self.deployed)
        self.root = base / "root"
        self.root.mkdir()
        self.token_file = base / "operator-read-token"
        self.token_file.write_text("test-read-token\n", encoding="utf-8")
        self.command = FakeHostCommand()
        self.classifier = FakeClassifier(
            {"verdict": "CLEAN", "baseline_commit": self.baseline_commit}
        )

    def driver(self, **overrides):
        kwargs = {
            "repo": self.repo,
            "root": self.root,
            "deployed_root": self.deployed,
            "builder": self.builder,
            "source": FakeSource(self.main_commit),
            "approval": FakeApproval(),
            "classifier": self.classifier,
            "command": self.command,
            "sleep": lambda _seconds: None,
            "health_probe": lambda _generation: 200,
            "authenticated_read_probe": lambda _generation: True,
            "ledger_probe": lambda: {"inFlightWrites": 0, "unverifiedWrites": 0},
            "staging_parent": self.tmp.name,
        }
        kwargs.update(overrides)
        return ProductionBootstrapDriver(**kwargs)

    def state(self, name):
        return json.loads(
            (self.root / "var/lib/git-relay/generation/state" / name).read_text(encoding="utf-8")
        )

    def test_committed_rehearsal_keeps_timer_disabled_until_steady_state_reviewed(self):
        receipt = self.driver().run()
        self.assertEqual(receipt["rehearsal"]["result"], "committed")
        self.assertEqual(receipt["rehearsal"]["qualified"]["serviceState"], "qualified")
        self.assertEqual(receipt["baselineCommit"], self.baseline_commit)
        self.assertEqual(receipt["sourceCommit"], self.main_commit)
        self.assertEqual(receipt["reviewedRelease"]["pullRequest"], 7)
        self.assertEqual(receipt["timer"], "remain-disabled")
        self.assertEqual(receipt["timerBlockedBy"], "steady-state-not-reviewed")
        self.assertIn('"timer":"remain-disabled"', receipt["receipt"])
        self.assertEqual(self.state("journal"), "committed")
        self.assertEqual(self.state("selector"), "candidate")
        self.assertFalse(
            (self.root / "var/lib/git-relay/generation/state/reconciler-armed").exists()
        )
        self.assertFalse(any(call[1] == "enable" for call in self.command.calls))
        installed = (self.root / SERVICE_PATH.lstrip("/")).read_bytes()
        candidate_service = (
            self.repo / "git-relay/deploy/systemd/git-relay-main-reconciler.service"
        ).read_bytes()
        self.assertEqual(installed, candidate_service)
        drop_in = (self.root / DROP_IN_PATH.lstrip("/")).read_text(encoding="utf-8")
        self.assertEqual(drop_in, render_drop_in())
        self.assertTrue((self.root / TIMER_PATH.lstrip("/")).is_file())

    def test_committed_rehearsal_enables_timer_when_steady_state_reviewed(self):
        receipt = self.driver(
            steady_state_reviewed=True, read_token_file=self.token_file
        ).run()
        self.assertEqual(receipt["rehearsal"]["result"], "committed")
        self.assertEqual(receipt["timer"], "enable-after-receipt")
        self.assertIsNone(receipt["timerBlockedBy"])
        self.assertIn('"timer":"enable-after-receipt"', receipt["receipt"])
        armed = self.root / "var/lib/git-relay/generation/state/reconciler-armed"
        self.assertTrue(armed.is_file())
        self.assertIn(receipt["receipt"], armed.read_text(encoding="utf-8"))
        self.assertIn(("systemctl", "enable", "--now", TIMER_UNIT), self.command.calls)
        provisioned = self.root / "var/lib/git-relay/generation/state/read-token"
        self.assertEqual(provisioned.read_bytes(), b"test-read-token\n")
        self.assertEqual(provisioned.stat().st_mode & 0o777, 0o600)

    def test_arming_without_a_read_token_file_refuses_before_enabling(self):
        driver = self.driver(steady_state_reviewed=True)
        with self.assertRaises(Refused) as caught:
            driver.run()
        self.assertIn("read-token-provisioning-required", str(caught.exception))
        self.assertIn("--read-token-file", str(caught.exception))
        self.assertIn("READ_TOKEN_FILE", str(caught.exception))
        self.assertFalse(any(call[1] == "enable" for call in self.command.calls))
        state = self.root / "var/lib/git-relay/generation/state"
        self.assertFalse((state / "reconciler-armed").exists())
        self.assertFalse((state / "read-token").exists())

    def test_provisioning_installs_the_snapshot_taken_before_qualification(self):
        report = {"verdict": "CLEAN", "baseline_commit": self.baseline_commit}
        token_file = self.token_file

        class MutatingClassifier:
            def __call__(self, repo, deployed):
                token_file.write_text("rotated-after-snapshot\n", encoding="utf-8")
                return report

        receipt = self.driver(
            steady_state_reviewed=True,
            read_token_file=self.token_file,
            classifier=MutatingClassifier(),
        ).run()
        self.assertEqual(receipt["timer"], "enable-after-receipt")
        provisioned = self.root / "var/lib/git-relay/generation/state/read-token"
        self.assertEqual(provisioned.read_bytes(), b"test-read-token\n")

    def test_blocked_timer_provisions_no_read_token(self):
        receipt = self.driver(read_token_file=self.token_file).run()
        self.assertEqual(receipt["timer"], "remain-disabled")
        state = self.root / "var/lib/git-relay/generation/state"
        self.assertFalse((state / "read-token").exists())

    def test_failed_timer_enable_writes_no_arming_receipt(self):
        self.command.fail_enable = True
        driver = self.driver(steady_state_reviewed=True, read_token_file=self.token_file)
        with self.assertRaises(subprocess.CalledProcessError):
            driver.run()
        armed = self.root / "var/lib/git-relay/generation/state/reconciler-armed"
        self.assertFalse(armed.exists())

    def test_failed_arming_receipt_write_disables_the_timer(self):
        state_dir = self.root / "var/lib/git-relay/generation/state"
        real_command = self.command

        def sabotage(args):
            result = real_command(args)
            if tuple(args) == ("systemctl", "enable", "--now", TIMER_UNIT):
                (state_dir / "reconciler-armed").mkdir()
            return result

        driver = self.driver(
            steady_state_reviewed=True, command=sabotage, read_token_file=self.token_file
        )
        with self.assertRaises(OSError):
            driver.run()
        self.assertIn(("systemctl", "disable", "--now", TIMER_UNIT), real_command.calls)
        self.assertFalse((state_dir / "reconciler-armed").is_file())

    def test_failed_disarm_after_receipt_failure_is_surfaced(self):
        state_dir = self.root / "var/lib/git-relay/generation/state"
        real_command = self.command
        real_command.fail_disable = True

        def sabotage(args):
            result = real_command(args)
            if tuple(args) == ("systemctl", "enable", "--now", TIMER_UNIT):
                (state_dir / "reconciler-armed").mkdir()
            return result

        driver = self.driver(
            steady_state_reviewed=True, command=sabotage, read_token_file=self.token_file
        )
        with self.assertRaises(RuntimeError) as caught:
            driver.run()
        self.assertIn("timer-disarm-failed", str(caught.exception))

    def test_failed_candidate_start_restores_baseline_and_keeps_timer_disabled(self):
        def health(generation):
            return 503 if generation == "candidate" else 200

        receipt = self.driver(
            health_probe=health,
            adapter_options={"start_timeout": 0.2},
        ).run()
        self.assertEqual(receipt["rehearsal"]["result"], "restored")
        self.assertEqual(receipt["rehearsal"]["restored"]["serviceState"], "restored")
        self.assertEqual(receipt["timer"], "remain-disabled")
        self.assertIsNone(receipt["timerBlockedBy"])
        self.assertEqual(self.state("journal"), "rolled_back")
        self.assertEqual(self.state("selector"), "baseline")
        self.assertFalse(any(call[1] == "enable" for call in self.command.calls))

    def test_unexplained_baseline_refuses_before_any_host_command(self):
        self.classifier.report = {"verdict": "UNEXPLAINED", "baseline_commit": None}
        with self.assertRaisesRegex(Refused, "baseline-not-clean"):
            self.driver().run()
        self.assertEqual(self.command.calls, [])
        self.assertFalse((self.root / "etc").exists())

    def test_noop_when_main_matches_the_deployed_baseline(self):
        receipt = self.driver(source=FakeSource(self.baseline_commit)).run()
        self.assertEqual(receipt["rehearsal"], {"result": "noop", "phase": None})
        self.assertEqual(receipt["timer"], "remain-disabled")
        self.assertIsNone(receipt["timerBlockedBy"])
        self.assertEqual(self.state("journal"), "initial")
        self.assertFalse(any(call[1] == "enable" for call in self.command.calls))

    def test_tampered_deployed_tree_refuses_and_installs_nothing(self):
        target = self.deployed / SERVER
        target.write_text("# tampered\n", encoding="utf-8")
        with self.assertRaisesRegex(Refused, "installed-baseline-not-exact"):
            self.driver().run()
        self.assertFalse((self.root / "etc").exists())
        self.assertFalse((self.root / "var/lib/git-relay/generation").exists())


class BootstrapProbeTest(unittest.TestCase):
    def test_outcomes_ledger_probe_counts_pending_and_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "outcomes.json"
            path.write_text(
                json.dumps(
                    {
                        "a": {"state": "pending"},
                        "b": {"state": "unknown"},
                        "c": {"state": "ok"},
                        "d": {"state": "refused"},
                        "e": {"state": "unknown"},
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                outcomes_ledger_probe(path)(),
                {"inFlightWrites": 1, "unverifiedWrites": 2},
            )
            with self.assertRaisesRegex(Refused, "relay-ledger-not-proven"):
                outcomes_ledger_probe(Path(tmp) / "missing.json")()

    def test_loopback_health_probe_returns_status(self):
        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        probe = loopback_health_probe(opener=lambda request, timeout: Response())
        self.assertEqual(probe("candidate"), 200)

        def failing(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 503, "down", {}, None)

        probe = loopback_health_probe(opener=failing)
        self.assertEqual(probe("candidate"), 503)

    def test_front_whoami_probe_proves_only_a_seat_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            token = Path(tmp) / "bearer"
            token.write_text("test-bearer-value\n", encoding="utf-8")
            seen = []

            def post(body, headers):
                message = json.loads(body)
                seen.append((message["method"], headers["Authorization"]))
                if message["method"] == "initialize":
                    payload = {"jsonrpc": "2.0", "id": 1, "result": {}}
                elif message["method"] == "notifications/initialized":
                    return 202, "", b""
                else:
                    payload = {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "result": {"structuredContent": {"seat": "MA"}},
                    }
                return 200, "application/json", json.dumps(payload).encode()

            probe = front_whoami_probe(token, post=post)
            self.assertTrue(probe("candidate"))
            self.assertEqual(
                [method for method, _auth in seen],
                ["initialize", "notifications/initialized", "tools/call"],
            )
            self.assertTrue(all(auth == "Bearer test-bearer-value" for _m, auth in seen))

            def refusing(body, headers):
                raise urllib.error.URLError("down")

            self.assertFalse(front_whoami_probe(token, post=refusing)("candidate"))

    def test_front_default_post_refuses_redirects(self):
        self.assertIsNone(
            _NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://example.invalid/")
        )
        with tempfile.TemporaryDirectory() as tmp:
            token = Path(tmp) / "bearer"
            token.write_text("test-bearer-value\n", encoding="utf-8")
            built = []

            class Response:
                def __init__(self, payload, status=200):
                    self._payload = payload
                    self.status = status
                    self.headers = {"Content-Type": "application/json"}

                def read(self):
                    return self._payload

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

            class FakeOpener:
                def open(self, request, timeout=None):
                    message = json.loads(request.data)
                    if message["method"] == "initialize":
                        payload = {"jsonrpc": "2.0", "id": 1, "result": {}}
                    elif message["method"] == "notifications/initialized":
                        return Response(b"", status=202)
                    else:
                        payload = {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "result": {"structuredContent": {"seat": "MA"}},
                        }
                    return Response(json.dumps(payload).encode())

            def build_opener(*handlers):
                built.append(handlers)
                return FakeOpener()

            with mock.patch.object(urllib.request, "build_opener", build_opener):
                self.assertTrue(front_whoami_probe(token)("candidate"))
            self.assertTrue(built)
            passed = [handler for handlers in built for handler in handlers]
            self.assertIn(_NoRedirect, passed)


if __name__ == "__main__":
    unittest.main()
