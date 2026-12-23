import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

from main_release_plan import Refused
from steady_release_journal import ReleaseJournal
from steady_release_state import (
    ProcessIdentity,
    ReleaseState,
    RuntimeProof,
    claim_candidate,
    claim_restore,
    finish_restore,
    ordinary_launch,
    prepare,
    require_restore,
)

BASE = "a" * 64
NEXT = "b" * 64
TX = "c" * 32
INVOC = "d" * 32
CANDIDATE = "e" * 32
RESTORE = "f" * 32
BOOT = "1" * 32


def proof(inventory, invocation):
    p = ProcessIdentity("git-relay.service", invocation, BOOT, 123, 2000, inventory)
    return RuntimeProof(p, p, 200, True, 0, 0)


class ReleaseJournalTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.journal = ReleaseJournal(self.directory)
        self.base = ReleaseState(BASE)
        with self.journal.locked() as journal:
            journal.replace(None, self.base)

    def test_controller_crash_after_claim_cannot_repeat_candidate(self):
        first = prepare(
            self.journal.load(), candidate=NEXT, transaction=TX, old_proof=proof(BASE, INVOC)
        )
        with self.journal.locked() as journal:
            journal.replace(self.base, first)
        with ReleaseJournal(self.directory).locked() as launcher:
            ready = launcher.load()
            claimed, digest = claim_candidate(ready, transaction=TX, invocation_id=CANDIDATE)
            launcher.replace(ready, claimed)
            self.assertEqual(digest, NEXT)
        after_crash = ReleaseJournal(self.directory)
        self.assertEqual(after_crash.load(), claimed)
        with self.assertRaisesRegex(Refused, "recovery-required"):
            ordinary_launch(after_crash.load())
        with self.assertRaisesRegex(Refused, "launch-not-available"):
            claim_candidate(after_crash.load(), transaction=TX, invocation_id=CANDIDATE)
        with after_crash.locked() as journal:
            pending = journal.replace(claimed, require_restore(claimed))
        with ReleaseJournal(self.directory).locked() as launcher:
            restored, digest = claim_restore(launcher.load(), transaction=TX, invocation_id=RESTORE)
            launcher.replace(pending, restored)
            self.assertEqual(digest, BASE)
        with after_crash.locked() as journal:
            journal.replace(restored, finish_restore(restored, proof(BASE, RESTORE)))
        self.assertEqual(ordinary_launch(after_crash.load()), BASE)
        self.assertEqual(after_crash.load().phase, "restored-hold")

    def test_refuses_unlocked_write_competing_lock_and_stale_write(self):
        with self.assertRaisesRegex(Refused, "lock-required"):
            self.journal.replace(self.base, ReleaseState(NEXT))
        with self.journal.locked() as journal:
            with (
                self.assertRaisesRegex(Refused, "journal-busy"),
                ReleaseJournal(self.directory).locked(),
            ):
                self.fail("a competing controller acquired the same journal lock")
            with self.assertRaisesRegex(Refused, "journal-changed"):
                journal.replace(ReleaseState(NEXT), self.base)
        self.assertEqual(self.journal.load(), self.base)

    def test_malformed_or_linked_journal_never_selects_payload(self):
        path = self.journal.path
        broken = json.loads(path.read_bytes())
        broken["phase"] = "candidate-started"
        path.write_text(json.dumps(broken))
        with self.assertRaisesRegex(Refused, "journal-invalid"):
            self.journal.load()
        path.unlink()
        path.symlink_to(self.directory / "journal.lock")
        with self.assertRaisesRegex(Refused, "journal-unavailable"):
            self.journal.load()

    def test_missing_journal_directory_is_a_controlled_refusal(self):
        absent = ReleaseJournal(self.directory / "missing")
        with self.assertRaisesRegex(Refused, "relay-release-journal-directory-unqualified"):
            absent.load()
        with (
            self.assertRaisesRegex(Refused, "relay-release-journal-directory-unqualified"),
            absent.locked(),
        ):
            self.fail("unavailable journal cannot be locked")
