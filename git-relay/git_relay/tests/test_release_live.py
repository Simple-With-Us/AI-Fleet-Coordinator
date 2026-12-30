"""Rehearsal of the live adapter with the real launcher in separate processes."""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
sys.path.insert(0, str(DEPLOY))

import release_install
import release_launcher
import release_live
from main_reconciler_trigger import ApprovedMain
from main_release_plan import Refused, inventory_digest
from steady_release_journal import ReleaseJournal
from steady_release_stager import _publish_exact
from steady_release_state import ProcessIdentity, ReleaseState

FILE = "git-relay/git_relay/server.py"


def release(commit, body):
    data = body.encode()
    row = {
        "blob": hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest(),
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "mode": "100644",
    }
    return {"schemaVersion": 1, "sourceCommit": commit, "files": {FILE: row}}, {FILE: data}


class Systemd:
    """Stands in for systemd and /proc.  The launcher really runs as a new process."""

    def __init__(self, state, run):
        self.state, self.run = state, run
        self.active, self.invocation, self.payload, self.count = False, "0" * 32, None, 0
        self.timer = True
        self.lib = DEPLOY

    def __call__(self, args):
        verb = args[1]
        if verb == "daemon-reload":
            return ""
        if verb == "restart":
            self.launch()
            return ""
        if verb == "stop":
            self.active = False
        elif verb == "start":
            self.launch()
        elif verb == "disable":
            self.timer = False
        elif verb == "enable":
            self.timer = True
        elif verb == "show":
            state = "active" if self.active else "inactive"
            return f"ActiveState={state}\nInvocationID={self.invocation}\n"
        return ""

    def launch(self):
        self.count += 1
        self.invocation = f"{self.count:032x}"
        env = dict(os.environ, INVOCATION_ID=self.invocation, PYTHONPATH=str(self.lib))
        done = subprocess.run(
            [
                sys.executable,
                "-B",
                str(self.lib / "release_launcher.py"),
                "claim",
                "--state",
                str(self.state),
                "--run",
                str(self.run),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if done.returncode:
            self.active = False
            return
        directory, environment = release_launcher.launch_spec(self.state, self.run, env)
        served = subprocess.run(
            [sys.executable, "-B", "-m", "git_relay.server"],
            cwd=directory,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.active = served.returncode == 0
        self.payload = Path(directory).parent


class Host(release_live.LiveHost):
    """Same adapter; only the /proc measurement is simulated."""

    def prove_running(self, inventory):
        service = self.command
        if not service.active or service.payload.name != inventory:
            raise Refused("relay-service-generation-not-running")
        process = ProcessIdentity(
            "git-relay.service", service.invocation, "a" * 32, 100 + service.count, 1, inventory
        )
        return release_live.measure_proof(
            identity=lambda _i: process,
            verify_payload=lambda _i: True,
            health=self.health,
            authenticated_read=self.authenticated_read,
            ledger=self.ledger,
            inventory=inventory,
        )


class Source:
    def __init__(self):
        self.head = None

    def fetch_head(self):
        return self.head

    def require_ancestor(self, _old, _new):
        return None


class Builds:
    def __init__(self):
        self.releases = {}

    def build(self, commit):
        return self.releases[commit]


class Approval:
    def __init__(self):
        self.calls = 0

    def require_reviewed(self, commit):
        self.calls += 1
        return ApprovedMain(commit, 1, commit, ("test",))


class LiveRehearsalTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.state, self.run_root = base / "state", base / "run"
        for path, mode in (
            (self.state, 0o755),
            (self.state / "journal", 0o700),
            (self.state / "store", 0o755),
        ):
            path.mkdir(mode=mode)
            path.chmod(mode)
        self.source, self.builds, self.approval = Source(), Builds(), Approval()
        manifest, blobs = self.add("1" * 40, "pass\n")
        _publish_exact(self.state / "store", manifest, blobs)
        release_live.write_manifest(self.state, manifest)
        self.first = inventory_digest(manifest["files"])
        self.journal = ReleaseJournal(self.state / "journal")
        with self.journal.locked() as record:
            record.replace(None, ReleaseState(self.first))
        (self.state / "armed").write_text("armed\n")
        self.service = Systemd(self.state, self.run_root)
        self.ledger_rows = {"inFlightWrites": 0, "unverifiedWrites": 0}
        self.host = Host(
            self.state,
            command=self.service,
            health=lambda _i: 200,
            authenticated_read=lambda _i: True,
            ledger=lambda _i=None: dict(self.ledger_rows),
            sleep=lambda _s: None,
            start_timeout=0,
        )
        self.service.launch()

    def add(self, commit, body):
        self.builds.releases[commit] = release(commit, body)
        self.source.head = commit
        return self.builds.releases[commit]

    def tick(self):
        return release_live.tick(self.host, self.source, self.builds, self.approval)

    def digest(self, commit):
        return inventory_digest(self.builds.releases[commit][0]["files"])

    def test_two_releases_a_restored_failure_then_another_release(self):
        for commit, body in (("2" * 40, "x = 2\n"), ("3" * 40, "x = 3\n")):
            self.add(commit, body)
            self.assertEqual(self.tick()["result"], "committed")
            self.assertEqual(self.service.payload.name, self.digest(commit))
        good = self.digest("3" * 40)

        self.add("4" * 40, "raise SystemExit(1)\n")
        failed = self.tick()
        self.assertEqual(failed["result"], "restored-hold")
        self.assertEqual(self.service.payload.name, good)
        self.assertFalse(self.service.timer)
        self.assertEqual(self.tick()["result"], "held")

        with self.assertRaisesRegex(Refused, "clearance-not-available"):
            release_live.clearance(self.host, "f" * 32)
        release_live.clearance(self.host, failed["transaction"])
        self.assertTrue(self.service.timer)

        self.add("5" * 40, "x = 5\n")
        self.assertEqual(self.tick()["result"], "committed")
        self.assertEqual(self.service.payload.name, self.digest("5" * 40))

    def test_unchanged_main_or_code_never_asks_github(self):
        self.assertEqual(self.tick()["result"], "noop")
        self.add("9" * 40, "pass\n")
        self.assertEqual(self.tick()["result"], "noop-code-unchanged")
        self.assertEqual(self.approval.calls, 0)

    def test_crash_after_candidate_claim_boots_last_qualified_then_holds(self):
        self.add("2" * 40, "x = 2\n")

        def crash(inventory):
            if inventory != self.first:
                raise KeyboardInterrupt  # controller dies with the candidate started
            return Host.prove_running(self.host, inventory)

        self.host.prove_running = crash
        with self.assertRaises(KeyboardInterrupt):
            self.tick()
        del self.host.prove_running
        self.assertEqual(self.journal.load().phase, "candidate-started")
        self.service.launch()  # reboot
        self.assertEqual(self.service.payload.name, self.first)
        self.assertEqual(self.tick()["result"], "restored-hold")
        self.assertEqual(self.journal.load().phase, "restored-hold")
        self.assertFalse(self.service.timer)

    def test_reboot_before_start_never_runs_an_unwatched_candidate(self):
        self.add("2" * 40, "x = 2\n")

        def crash():
            raise KeyboardInterrupt

        self.host.stop = lambda: (Systemd.__call__(self.service, ("systemctl", "stop")), crash())
        with self.assertRaises(KeyboardInterrupt):
            self.tick()
        self.assertEqual(self.journal.load().phase, "candidate-ready")
        self.service.launch()
        self.assertEqual(self.service.payload.name, self.first)

    def test_busy_relay_is_left_alone_and_retried(self):
        self.add("2" * 40, "x = 2\n")
        self.ledger_rows["inFlightWrites"] = 1
        with self.assertRaises(Refused):
            self.tick()
        self.assertEqual(self.journal.load().phase, "qualified")
        self.assertTrue(self.service.timer)
        self.ledger_rows["inFlightWrites"] = 0
        self.assertEqual(self.tick()["result"], "committed")

    def test_busy_between_prepare_and_stop_keeps_the_timer_on(self):
        self.add("2" * 40, "x = 2\n")
        original = self.host.establish_stopped_for_candidate

        def busy(identity):
            self.ledger_rows["inFlightWrites"] = 1
            original(identity)

        self.host.establish_stopped_for_candidate = busy
        with self.assertRaises(Refused):
            self.tick()
        self.assertEqual(self.journal.load().phase, "candidate-ready")
        self.assertTrue(self.service.timer)
        self.host.establish_stopped_for_candidate = original
        self.ledger_rows["inFlightWrites"] = 0
        self.assertEqual(self.tick()["result"], "abandoned-unstarted")
        self.assertTrue(self.service.timer)
        self.assertEqual(self.tick()["result"], "committed")

    def test_installer_proves_then_arms_or_puts_the_service_back(self):
        (self.state / "armed").unlink()
        base = self.state.parent
        args = {
            "lib": base / "lib",
            "systemd": base / "systemd",
            "sources": {"x.py": b""},
            "wait": 0,
        }
        args["systemd"].mkdir()
        self.host.health = lambda _i: 503
        with self.assertRaises(Refused):
            release_install.arm(self.host, self.first, **args)
        self.assertFalse((self.state / "armed").exists())
        self.assertEqual([p for p in args["systemd"].rglob("*") if p.is_file()], [])
        self.host.health = lambda _i: 200
        release_install.arm(self.host, self.first, **args)
        self.assertTrue((self.state / "armed").exists())
        self.assertTrue(self.service.timer)

    def test_missing_ledger_refuses(self):
        with self.assertRaisesRegex(Refused, "ledger-not-proven"):
            release_live.OutcomesLedger(self.state / "absent.json")()

    def controller(self):
        lib = self.state.parent / "lib"
        sources = {
            f"{name}.py": (DEPLOY / f"{name}.py").read_bytes() for name in release_install.MODULES
        }
        lib.mkdir(mode=0o755)
        for name, data in sources.items():
            (lib / name).write_bytes(data)
        self.service.lib = lib
        args = {"lib": lib, "systemd": self.state.parent / "systemd", "wait": 0}
        return lib, sources, args

    def marked(self, sources, extra=""):
        launcher = sources["release_launcher.py"] + f"# updated\n{extra}".encode()
        return dict(sources, **{"release_launcher.py": launcher})

    def test_controller_update_runs_the_new_code_and_restores_the_old(self):
        lib, sources, args = self.controller()
        approval = Approval()
        builder = type("B", (), {"_git": lambda _self, *_args: b"x"})()
        release_install.controller_sources(builder, "8" * 40, approval)
        self.assertEqual(approval.calls, 1)

        release_install.update_controller(self.host, self.marked(sources), **args)
        self.assertIn(b"# updated", (lib / "release_launcher.py").read_bytes())
        self.assertTrue(self.service.active)

        # Imports and reads the journal, but cannot claim: the restart proof catches it.
        broken = sources["release_launcher.py"].replace(
            b"def claim(", b"def claim(*_a, **_k):\n    raise SystemExit(1)\n\n\ndef unused("
        )
        with self.assertRaises(Refused):
            release_install.update_controller(
                self.host, dict(sources, **{"release_launcher.py": broken}), **args
            )
        self.assertIn(b"# updated", (lib / "release_launcher.py").read_bytes())
        # The rollback's restore_restart must have relaunched the service
        # on the restored code; no manual launch is needed to prove it.
        self.assertTrue(self.service.active)

    def test_stop_that_raises_after_the_unit_is_down_still_restarts_on_rollback(self):
        lib, sources, args = self.controller()

        def stop_then_raise():
            self.service.active = False
            raise Refused("relay-systemctl-failed")

        self.host.stop = stop_then_raise
        with self.assertRaisesRegex(Refused, "relay-systemctl-failed"):
            release_install.update_controller(self.host, self.marked(sources), **args)
        # The unit really went down, so the rollback restart relaunched
        # the service on the restored (old) controller code.
        self.assertTrue(self.service.active)
        self.assertNotIn(b"# updated", (lib / "release_launcher.py").read_bytes())

    def test_stop_that_raises_with_the_unit_up_never_restarts(self):
        _lib, sources, args = self.controller()

        def raise_without_stopping():
            raise Refused("relay-systemctl-failed")

        self.host.stop = raise_without_stopping
        count = self.service.count
        with self.assertRaisesRegex(Refused, "relay-systemctl-failed"):
            release_install.update_controller(self.host, self.marked(sources), **args)
        # Never stopped and never proven down: no rollback restart, and
        # the still-running service was left exactly as it was.
        self.assertEqual(self.service.count, count)
        self.assertTrue(self.service.active)

    def test_update_refuses_before_writing_and_recovers_a_killed_swap(self):
        lib, sources, args = self.controller()
        guard = args["systemd"] / "git-relay.service.d" / release_install.GUARD_DROP_IN
        guard.parent.mkdir(parents=True)
        guard.write_text("")
        with self.assertRaisesRegex(Refused, "guard-drop-in"):
            release_install.update_controller(self.host, self.marked(sources), **args)
        self.assertNotIn(b"# updated", (lib / "release_launcher.py").read_bytes())
        guard.unlink()

        os.rename(lib, lib.with_name(f".{lib.name}.old"))  # killed between the renames
        release_install.update_controller(self.host, self.marked(sources), **args)
        self.assertIn(b"# updated", (lib / "release_launcher.py").read_bytes())

        self.ledger_rows["inFlightWrites"] = 1
        count = self.service.count
        with self.assertRaises(Refused):
            release_install.update_controller(self.host, sources, **args)
        self.assertEqual(self.service.count, count)

        self.ledger_rows["inFlightWrites"] = 0
        (self.state / "armed").unlink()
        with self.assertRaisesRegex(Refused, "not-armed"):
            release_install.update_controller(self.host, sources, **args)

    def test_check_only_update_runs_the_new_code(self):
        _lib, sources, args = self.controller()
        release_install.check_update(self.host, sources, systemd=args["systemd"])
        with self.assertRaisesRegex(Refused, "cannot-read-journal"):
            release_install.check_update(
                self.host,
                dict(sources, **{"release_live.py": b"raise SystemExit(1)\n"}),
                systemd=args["systemd"],
            )

    def test_new_controller_is_run_against_the_live_journal(self):
        release_install.check_controller(DEPLOY, self.state)
        with self.assertRaisesRegex(Refused, "cannot-read-journal"):
            release_install.check_controller(self.state, self.state)

    def test_old_unknown_outcomes_do_not_block_but_new_ones_do(self):
        path = self.state / "outcomes.json"
        path.write_text('{"old": {"state": "unknown"}}')
        ledger = release_live.OutcomesLedger(path)
        self.assertEqual(ledger()["unverifiedWrites"], 0)
        path.write_text('{"old": {"state": "unknown"}, "new": {"state": "unknown"}}')
        self.assertEqual(ledger()["unverifiedWrites"], 1)

    def test_payload_file_list_is_read_as_data_from_the_commit(self):
        repo = self.state / "repo"
        shutil.copytree(
            DEPLOY.parent, repo / "git-relay", ignore=shutil.ignore_patterns("__pycache__")
        )
        (repo / "scripts").mkdir()
        (repo / "scripts/fleet_infisical.py").write_text("")
        (repo / "git-relay/bin/git-relay").chmod(0o755)
        for args in (
            ["init", "-q"],
            ["add", "-A"],
            ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "t"],
        ):
            subprocess.check_call(["git", "-C", str(repo), *args])
        head = subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
        ).strip()
        manifest, blobs = release_live.Builder(repo).build(head)
        self.assertIn(FILE, manifest["files"])
        self.assertEqual(set(manifest["files"]), set(blobs))


if __name__ == "__main__":
    unittest.main()
