import contextlib
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

from main_reconciler import plan_steady
from main_release_plan import Refused, inventory_digest
from steady_release_controller import CandidateRejected, rehearse_steady_once
from steady_release_journal import ReleaseJournal
from steady_release_stager import stage_inactive, verify_payload
from steady_release_state import (
    ProcessIdentity,
    ReleaseState,
    RuntimeProof,
    claim_candidate,
    claim_restore,
    commit_candidate,
    finish_restore,
    ordinary_launch,
    prepare,
    require_restore,
)

BASE = "1" * 40
MAIN = "2" * 40
TX = "3" * 32
OLD = "4" * 32
START = "5" * 32
RESTORE = "6" * 32
BOOT = "7" * 32
FILE = "git-relay/git_relay/server.py"
PATHS = {FILE: "100644"}


def manifest(commit, payload):
    return {
        "schemaVersion": 1,
        "sourceCommit": commit,
        "files": {
            FILE: {
                "blob": hashlib.sha1(
                    b"blob " + str(len(payload)).encode() + b"\0" + payload
                ).hexdigest(),
                "sha256": hashlib.sha256(payload).hexdigest(),
                "size": len(payload),
                "mode": PATHS[FILE],
            }
        },
    }


def proof(invocation, inventory, *, unit="git-relay.service", pid=123, unverified=0):
    process = ProcessIdentity(unit, invocation, BOOT, pid, 99, inventory)
    return RuntimeProof(process, process, 200, True, 0, unverified)


class SteadyRelayTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name)
        self.old = b'print("baseline")\n'
        self.new = b'print("candidate")\n'
        self.baseline = manifest(BASE, self.old)
        self.candidate = manifest(MAIN, self.new)
        self.old_id = inventory_digest(self.baseline["files"])
        self.new_id = inventory_digest(self.candidate["files"])
        self.plan = plan_steady(
            self.baseline,
            self.candidate,
            self.baseline["files"],
            fetched_main=MAIN,
            baseline_is_ancestor=True,
            baseline_expected_paths=PATHS,
            candidate_expected_paths=PATHS,
            reviewed_release={"sourceCommit": MAIN, "candidateInventorySha256": self.new_id},
        )
        old_file = self.store / self.old_id / FILE
        old_file.parent.mkdir(parents=True)
        for directory in (
            self.store / self.old_id,
            self.store / self.old_id / "git-relay",
            old_file.parent,
        ):
            directory.chmod(0o700)
        old_file.write_bytes(self.old)
        old_file.chmod(0o644)

    def stage(self, blobs=None):
        return stage_inactive(
            self.store,
            self.plan,
            self.candidate,
            PATHS,
            {FILE: self.new} if blobs is None else blobs,
        )

    def launch_fixture(self, identity, inv, pid):
        man = self.candidate if identity == self.new_id else self.baseline
        src = verify_payload(self.store / identity, man, os.geteuid()) / FILE
        output = subprocess.check_output(
            [sys.executable, "-B", str(src)], text=True, timeout=5
        ).strip()
        return output, proof(inv, identity, pid=pid)

    def test_stage_then_launch_exact_candidate_once_and_commit(self):
        self.assertEqual(self.stage(), self.store / self.new_id)
        self.assertEqual(self.stage(), self.store / self.new_id)
        old = ReleaseState(active=self.old_id)
        self.assertEqual(ordinary_launch(old), self.old_id)
        pending = prepare(
            old, candidate=self.new_id, transaction=TX, old_proof=proof(OLD, self.old_id)
        )
        with self.assertRaisesRegex(Refused, "recovery-required"):
            ordinary_launch(pending)
        started, identity = claim_candidate(pending, transaction=TX, invocation_id=START)
        with self.assertRaisesRegex(Refused, "launch-not-available"):
            claim_candidate(started, transaction=TX, invocation_id=START)
        actual, receipt = self.launch_fixture(identity, START, 124)
        self.assertEqual(actual, "candidate")
        with self.assertRaisesRegex(Refused, "proof-mismatch"):
            commit_candidate(started, proof(RESTORE, identity, pid=124))
        self.assertEqual(ordinary_launch(commit_candidate(started, receipt)), self.new_id)

    def test_failed_candidate_restores_exact_baseline_then_holds(self):
        self.stage()
        pending = prepare(
            ReleaseState(active=self.old_id),
            candidate=self.new_id,
            transaction=TX,
            old_proof=proof(OLD, self.old_id),
        )
        started, identity = claim_candidate(pending, transaction=TX, invocation_id=START)
        with self.assertRaisesRegex(Refused, "proof-unqualified"):
            commit_candidate(started, proof(START, identity, unverified=1))
        ready = require_restore(started)
        restoring, restoring_id = claim_restore(ready, transaction=TX, invocation_id=RESTORE)
        actual, receipt = self.launch_fixture(restoring_id, RESTORE, 125)
        self.assertEqual(actual, "baseline")
        with self.assertRaisesRegex(Refused, "same-service-runtime-proof-unqualified"):
            finish_restore(restoring, proof(RESTORE, self.old_id, unit="unrelated.service"))
        with self.assertRaisesRegex(Refused, "restore-launch-not-available"):
            claim_restore(restoring, transaction=TX, invocation_id=RESTORE)
        held = finish_restore(restoring, receipt)
        self.assertEqual(ordinary_launch(held), self.old_id)
        with self.assertRaisesRegex(Refused, "stage-not-qualified"):
            prepare(held, candidate=self.new_id, transaction=TX, old_proof=receipt)

    def test_durable_controller_does_one_candidate_and_one_same_service_restore(self):
        state_dir = self.store / "state"
        state_dir.mkdir(mode=0o700)
        journal = ReleaseJournal(state_dir)
        with journal.locked() as state:
            state.replace(None, ReleaseState(self.old_id))
        test = self

        class RehearsalHost:
            unit = "git-relay.service"
            live_effects = False

            def __init__(self):
                self.starts = []

            def deployment_lock(self):
                return contextlib.nullcontext()

            def fresh_transaction(self):
                return TX

            def prove_running(self, active):
                test.assertEqual(active, test.old_id)
                return proof(OLD, active)

            def establish_stopped_for_candidate(self, old):
                test.assertEqual(old.inventory, test.old_id)
                test.assertEqual(old.unit, self.unit)

            def establish_safe_for_restore(self, failed):
                test.assertEqual(failed.phase, "candidate-started")

            def start_once(self, kind, tx, claim):
                invocation = START if kind == "candidate" else RESTORE
                selected = claim(journal, transaction=tx, invocation_id=invocation, kind=kind)
                output, receipt = test.launch_fixture(selected, invocation, 124 + len(self.starts))
                self.starts.append((self.unit, kind, output))
                if kind == "candidate":
                    raise CandidateRejected("fixture health check failed")
                return receipt

        host = RehearsalHost()
        result = rehearse_steady_once(
            journal,
            self.store,
            self.plan,
            self.baseline,
            self.candidate,
            PATHS,
            {FILE: self.new},
            host,
        )
        self.assertEqual(result, {"result": "restored-hold", "inventory": self.old_id})
        self.assertEqual(
            host.starts, [(host.unit, "candidate", "candidate"), (host.unit, "restore", "baseline")]
        )
        with self.assertRaisesRegex(Refused, "baseline-not-qualified"):
            rehearse_steady_once(
                journal,
                self.store,
                self.plan,
                self.baseline,
                self.candidate,
                PATHS,
                {FILE: self.new},
                host,
            )

    def test_stager_sets_sealed_directory_modes_under_permissive_umask(self):
        previous = os.umask(0)
        try:
            payload = self.stage()
        finally:
            os.umask(previous)
        self.assertEqual((payload / "git-relay").stat().st_mode & 0o777, 0o700)
        self.assertEqual((payload / "git-relay/git_relay").stat().st_mode & 0o777, 0o700)

    def test_stager_refuses_wrong_bytes_and_never_overwrites_a_digest_path(self):
        with self.assertRaisesRegex(Refused, "source-mismatch"):
            self.stage({FILE: self.old})
        self.assertFalse((self.store / self.new_id).exists())
        (self.store / self.new_id).symlink_to(self.store / self.old_id, target_is_directory=True)
        with self.assertRaisesRegex(Refused, "unsealed-directory"):
            self.stage()
        self.assertTrue((self.store / self.new_id).is_symlink())

    def test_corrupt_sealed_tree_is_never_republished_or_followed(self):
        path = self.stage() / FILE
        path.unlink()
        path.symlink_to(self.store / self.old_id / FILE)
        with self.assertRaisesRegex(Refused, "steady-stage-inventory-mismatch"):
            self.stage()
        self.assertTrue(path.is_symlink())
        path.unlink()
        path.write_bytes(self.old)
        with self.assertRaisesRegex(Refused, "steady-stage-inventory-mismatch"):
            self.stage()
        self.assertEqual(path.read_bytes(), self.old)

    def test_stager_rejects_malformed_admission(self):
        with self.assertRaisesRegex(Refused, "steady-stage-plan-not-bound"):
            stage_inactive(
                self.store,
                {**self.plan, "admission": ["wrong"]},
                self.candidate,
                PATHS,
                {FILE: self.new},
            )

    def test_restore_file_and_commit_proof_are_distinct_stop_boundaries(self):
        state_dir = self.store / "journal"
        state_dir.mkdir(mode=0o700)
        journal = ReleaseJournal(state_dir)
        with journal.locked() as locked:
            locked.replace(None, ReleaseState(self.old_id))
        test = self

        class Host:
            unit = "git-relay.service"
            live_effects = False

            def __init__(self):
                self.stops = 0
                self.starts = []

            def deployment_lock(self):
                return contextlib.nullcontext()

            def prove_running(self, active):
                return proof(OLD, active)

            def fresh_transaction(self):
                return TX

            def establish_stopped_for_candidate(self, _before):
                self.stops += 1

            def establish_safe_for_restore(self, _state):
                test.fail("qualification refusal must not start recovery")

            def start_once(self, kind, transaction, claim):
                self.starts.append(kind)
                inventory = claim(journal, transaction=transaction, invocation_id=START, kind=kind)
                return proof(RESTORE, inventory)

        host = Host()
        old = self.store / self.old_id / FILE
        old.unlink()
        args = (
            journal,
            self.store,
            self.plan,
            self.baseline,
            self.candidate,
            PATHS,
            {FILE: self.new},
            host,
        )
        with self.assertRaisesRegex(Refused, "steady-stage-inventory-mismatch"):
            rehearse_steady_once(*args)
        self.assertEqual(journal.load().phase, "qualified")
        self.assertEqual(host.stops, 0)
        old.write_bytes(self.old)
        old.chmod(0o644)
        with self.assertRaisesRegex(Refused, "relay-candidate-launch-proof-mismatch"):
            rehearse_steady_once(*args)
        self.assertEqual(journal.load().phase, "candidate-started")
        self.assertEqual(host.starts, ["candidate"])

    def test_noop_requires_exact_staged_payload_and_same_service_proof(self):
        state_dir = self.store / "journal"
        state_dir.mkdir(mode=0o700)
        journal = ReleaseJournal(state_dir)
        with journal.locked() as locked:
            locked.replace(None, ReleaseState(self.old_id))
        same_payload = manifest(MAIN, self.old)
        noop = plan_steady(
            self.baseline,
            same_payload,
            self.baseline["files"],
            fetched_main=MAIN,
            baseline_is_ancestor=True,
            baseline_expected_paths=PATHS,
            candidate_expected_paths=PATHS,
            reviewed_release=None,
        )
        test = self

        class Host:
            unit = "git-relay.service"
            live_effects = False

            def __init__(self):
                self.calls = 0
                self.available = True

            def deployment_lock(self):
                return contextlib.nullcontext()

            def prove_running(self, active):
                self.calls += 1
                test.assertEqual(active, test.old_id)
                return proof(OLD, active) if self.available else None

        host = Host()
        args = journal, self.store, noop, self.baseline, same_payload, PATHS, {}, host
        before = journal.path.read_bytes()
        self.assertEqual(rehearse_steady_once(*args), {"result": "noop", "inventory": self.old_id})
        self.assertEqual(host.calls, 1)
        self.assertEqual(journal.path.read_bytes(), before)
        self.assertFalse((self.store / self.new_id).exists())
        with self.assertRaisesRegex(Refused, "relay-noop-plan-not-bound"):
            rehearse_steady_once(
                journal, self.store, noop, self.baseline, self.candidate, PATHS, {}, host
            )
        self.assertEqual(host.calls, 1)
        host.available = False
        with self.assertRaisesRegex(Refused, "same-service-runtime-proof-unqualified"):
            rehearse_steady_once(*args)
        self.assertEqual(host.calls, 2)
        (self.store / self.old_id / FILE).unlink()
        with self.assertRaisesRegex(Refused, "steady-stage-inventory-mismatch"):
            rehearse_steady_once(*args)
        self.assertEqual(host.calls, 2)
        self.assertEqual(journal.path.read_bytes(), before)
