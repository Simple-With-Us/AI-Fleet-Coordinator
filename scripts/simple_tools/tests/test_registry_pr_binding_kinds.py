"""AFC-1078:  the registry records how a PR binding was made, and a claim outranks a title match."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from simple_tools import listener_registry as LR
from simple_tools import operator_registry as OR

REPO = "Simple-With-Us/CodeCaps"


class BindingKinds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(Path(self.tmp.name) / "registry.db")
        OR.SessionRegistry(self.db).close_db()
        self.gens = {s: self.register(s) for s in ("test-session-a", "test-session-b")}

    def register(self, sid):
        return OR.register_session(
            self.db, platform="testbed", verified_host="mac", profile_scope="default",
            native_session_id=sid, seat="CLAUDE", source="test", issuer="OPERATOR",
            letter_space="double", letter_pick="primary",
        )["generation"]

    def bind(self, sid, kind=None, number=5):
        return OR.bind_pr(
            self.db, platform="testbed", verified_host="mac", profile_scope="default",
            native_session_id=sid, repo=REPO, number=number, generation=self.gens[sid],
            **({"bound_by": kind} if kind else {}),
        )

    def kinds(self):
        return {c["native_session_id"][-1]: [b.get("bound_by", "claim") for b in c["bound_prs"]] for c in OR.letter_history(self.db, "testbed")}

    def test_a_title_binding_gives_way_to_as_strong_a_kind_and_a_claim_to_none(self):
        a, b = "test-session-a", "test-session-b"
        self.bind(a, "title-match")
        self.bind(b, "title-match")  # the title now names the other chat
        self.assertEqual(self.kinds(), {"a": [], "b": ["title-match"]})
        self.bind(a, "title-letter")
        with self.assertRaises(OR.PrBindingConflict):
            self.bind(b, "title-match")
        self.bind(b, "title-letter")
        self.assertEqual(self.kinds(), {"a": [], "b": ["title-letter"]})
        self.bind(a)
        self.assertEqual(self.kinds(), {"a": ["claim"], "b": []})
        for kind in OR.PR_BINDING_KINDS:
            with self.assertRaises(OR.PrBindingConflict):
                self.bind(b, kind)

    def test_the_same_chat_keeps_its_strongest_kind(self):
        for kind, want in (
            ("title-match", "title-match"),
            ("title-letter", "title-letter"),
            ("title-match", "title-letter"),
            ("claim", "claim"),
            ("title-letter", "claim"),
        ):
            self.bind("test-session-a", kind)
            self.assertEqual(self.kinds()["a"], [want])

    def test_a_full_chat_does_not_take_a_binding_from_another(self):
        self.bind("test-session-a", "title-match", number=99)
        for number in range(1, OR.MAX_BOUND_PRS + 1):
            self.bind("test-session-b", number=number)
        with self.assertRaises(OR.PrBindingLimit):
            self.bind("test-session-b", number=99)
        self.assertEqual(self.kinds()["a"], ["title-match"])

    def test_a_seat_cannot_name_a_kind_and_an_unknown_one_is_refused(self):
        service = LR.RegistryService(self.db, {"CLAUDE": "c" * 48})
        payload = {"platform": "testbed", "location": "mac", "scope": "default", "session_id": "test-session-a", "repo": REPO, "number": 5, "generation": self.gens["test-session-a"], "bound_by": "title-match"}
        self.assertEqual(service._op_bind_pr("CLAUDE", payload)[0], 200)
        self.assertEqual(self.kinds()["a"], ["claim"])
        with self.assertRaises(ValueError):
            self.bind("test-session-a", "guess")

    def test_release_drops_only_the_named_pull_requests(self):
        self.bind("test-session-a", "title-letter", number=5)
        self.bind("test-session-a", number=6)
        self.assertEqual(OR.release_prs(self.db, [(REPO.lower(), 5), (REPO, 77)]), 1)
        self.assertEqual(self.kinds()["a"], ["claim"])
        self.assertEqual(OR.release_prs(self.db, [(REPO, 5)]), 0)
        # A number bound again later starts with no old kind.
        self.bind("test-session-b", number=5)
        self.assertEqual(self.kinds()["b"], ["claim"])

    def test_release_refuses_a_malformed_key_before_it_touches_anything(self):
        self.bind("test-session-a", number=5)
        for repo, number, field in (
            (REPO, "5", "number"),
            (REPO, 5.0, "number"),
            (REPO, True, "number"),
            (REPO, 0, "number"),
            (REPO, OR.MAX_PR_NUMBER + 1, "number"),
            (None, 5, "repo"),
            (" ", 5, "repo"),
        ):
            with self.assertRaisesRegex(ValueError, "^" + field):
                OR.release_prs(self.db, [(REPO, 5), (repo, number)])
        self.assertEqual(self.kinds()["a"], ["claim"], "a refused call freed a slot")

    def test_a_registry_that_cannot_be_read_is_never_reported_as_nothing_to_free(self):
        self.bind("test-session-a", number=5)
        with self.assertRaises(OR.RegistryUnavailable):
            OR.release_prs(self.db + ".missing", [(REPO, 5)])
        broken = Path(self.tmp.name) / "broken.db"
        broken.write_bytes(b"not a database" * 100)
        with self.assertRaises(OR.RegistryUnavailable):
            OR.release_prs(str(broken), [(REPO, 5)])
        lock = sqlite3.connect(self.db)
        self.addCleanup(lock.close)
        lock.execute("BEGIN EXCLUSIVE")
        connect = sqlite3.connect
        with mock.patch.object(
            OR.sqlite3, "connect", side_effect=lambda *a, **k: connect(*a, **{**k, "timeout": 0.05})
        ), self.assertRaises(OR.RegistryUnavailable):
            OR.release_prs(self.db, [(REPO, 5)])

    def test_a_registry_from_before_pr_bindings_has_nothing_to_free(self):
        registry = OR.SessionRegistry(self.db)
        registry._conn.execute("DROP TABLE session_pr_bindings")
        registry._conn.commit()
        registry.close_db()
        self.assertEqual(OR.release_prs(self.db, [(REPO, 5)]), 0)

    def test_a_registry_from_before_the_kinds_reads_as_claims_and_gains_the_table(self):
        self.bind("test-session-a")
        registry = OR.SessionRegistry(self.db)
        registry._conn.execute("DROP TABLE session_pr_binding_sources")
        registry._conn.commit()
        registry.close_db()
        self.assertEqual(self.kinds()["a"], ["claim"])
        self.bind("test-session-b", "title-match", number=8)
        self.assertEqual(self.kinds()["b"], ["title-match"])


if __name__ == "__main__":
    unittest.main()
