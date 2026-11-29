"""The additive external-file install transaction: gates, CAS, backup, recovery.

Every gate is exercised against a synthetic unit and seats file; systemctl and
the health check are stubbed, so nothing here touches a runtime. The receipt is
a real signed deploy_proof receipt bound to the exact before/after digests.
"""

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from git_relay import deploy_proof
from git_relay.deploy_proof import ReplayStore, probe_path, sign_receipt

SPEC = importlib.util.spec_from_file_location(
    "deploy_seat_policy", Path(__file__).resolve().parents[2] / "deploy" / "seat_policy.py"
)
sp = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = sp
SPEC.loader.exec_module(sp)

KEY = b"test-only install-seat proof key"
# Synthetic fixture repository only:  no real organization names in fixtures.
REPO = "example-org/example-repo"

OLD_ROW = {
    "actions": ["open_pr"],
    "app_slug": "swu-old",
    "auth": "shared",
    "identity": "OLD",
    "mint_permissions": {"pull_requests": "write"},
    "repos": [REPO],
}
NEW_ROW = {
    "actions": ["wf_repo_get", "wf_file_patch"],
    "app_slug": "swu-zc",
    "auth": "shared",
    "identity": "ZC",
    "mint_permissions": {"contents": "write"},
    "repos": [REPO],
}


class _FakeSubprocess:
    def __init__(self, rc=0):
        self.rc = rc
        self.calls = []

    def run(self, argv, **kwargs):
        self.calls.append(argv)
        return SimpleNamespace(returncode=self.rc)


class InstallSeatTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        root = Path(self.dir.name)
        self.policy = {"swu-old": dict(OLD_ROW)}
        self.seats_path = root / "seats.json"
        self.seats_path.write_text(json.dumps(self.policy))
        self.config = root / "relay.env"
        self.config.write_text("GIT_RELAY_SEATS_FILE=%s\n" % self.seats_path)
        self.row_path = root / "row.json"
        self.row_path.write_text(json.dumps(NEW_ROW))
        self.key_path = root / "proof-key"
        self.key_path.write_bytes(KEY)
        self.relay_dir = root / "relay"
        self.relay_dir.mkdir()
        self.before = sp.canonical_digest(self.policy)
        self.after = sp.canonical_digest({**self.policy, "swu-zc": dict(NEW_ROW)})
        self.record = {
            "v": 2,
            "seat": "swu-zc",
            "proof_id": "proof-t1",
            "ts": int(time.time()),
            "url": deploy_proof.ExternalProof.URL,
            "repo": REPO,
            "probe_path": probe_path("proof-t1"),
            "policy_before": self.before,
            "policy_after": self.after,
            "outcome": deploy_proof.PROVEN,
            "refusal": "default branch is not writable",
        }
        self.receipt_path = root / "receipt.json"
        self.receipt_path.write_text(json.dumps(sign_receipt(KEY, self.record)))
        (root / "relay" / sp.DEFAULT_AUDIT).write_text(
            json.dumps(
                {
                    "reason": "default branch is not writable",
                    "branch": "main",
                    "path": probe_path("proof-t1"),
                    "seat": "swu-zc",
                    "action": "wf_file_patch",
                    "repo": REPO,
                    "result": "bad_request",
                    "ts": "2026-11-08T01:00:00Z",
                }
            )
            + "\n"
        )
        self.unit = sp.Unit(
            name="git-relay.service",
            relay=str(self.relay_dir),
            config=str(self.config),
            apps_token="x",
            environment={"GIT_RELAY_HOST": "127.0.0.1", "GIT_RELAY_PORT": "8471"},
        )
        self.env = mock.patch.dict(os.environ, {sp.PROOF_KEY_FILE_VAR: str(self.key_path)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.dir.cleanup()

    def install(self, args, unit):
        with mock.patch.object(deploy_proof.ExternalProof, "REPO", REPO):
            return sp.install_seat(args, unit)

    def args2(self, **over):
        base = {
            "seat": "swu-zc",
            "row_json": str(self.row_path),
            "expect_before": self.before,
            "expect_after": self.after,
            "receipt": str(self.receipt_path),
            "apply": False,
            "wait": 1,
        }
        base.update(over)
        return SimpleNamespace(**base)

    def test_cas_refuses_a_live_policy_that_is_not_the_reviewed_one(self):
        rc = self.install(self.args2(expect_before="0" * 64), self.unit)
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def test_expect_after_mismatch_refuses(self):
        rc = self.install(self.args2(expect_after="0" * 64), self.unit)
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def test_proof_gate_stays_on_without_the_key_file(self):
        with mock.patch.dict(os.environ, {sp.PROOF_KEY_FILE_VAR: ""}):
            rc = self.install(self.args2(), self.unit)
        self.assertEqual(rc, 2)

    def test_deployed_mint_ceiling_refuses_before_receipt_or_restart(self):
        from git_relay import app_tokens

        row = {**NEW_ROW, "mint_permissions": {"merge_queues": "write"}}
        self.row_path.write_text(json.dumps(row))
        after = sp.canonical_digest({**self.policy, "swu-zc": row})
        ceiling = tuple(k for k in app_tokens.MINT_PERMISSION_CEILING if k != "merge_queues")
        for apply in (False, True):
            with self.subTest(apply=apply):
                out = io.StringIO()
                with (
                    mock.patch.object(app_tokens, "MINT_PERMISSION_CEILING", ceiling),
                    mock.patch.object(sp, "_load_proof_key") as key,
                    mock.patch.object(sp, "_write_atomic_as") as write,
                    mock.patch.object(sp, "subprocess", _FakeSubprocess()) as runner,
                    contextlib.redirect_stdout(out),
                ):
                    rc = self.install(self.args2(apply=apply, expect_after=after), self.unit)
                self.assertEqual(rc, 2)
                self.assertIn("invalid for the deployed relay", out.getvalue())
                self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)
                self.assertFalse(list(self.seats_path.parent.glob("seats.json.backup-seat-add-*")))
                self.assertFalse(
                    ReplayStore(str(self.relay_dir / sp.REPLAY_STORE)).seen("proof-t1")
                )
                key.assert_not_called()
                write.assert_not_called()
                self.assertEqual(runner.calls, [])

    def test_dry_run_checks_every_gate_without_writing_or_consuming(self):
        rc = self.install(self.args2(), self.unit)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)
        self.assertFalse(ReplayStore(str(self.relay_dir / sp.REPLAY_STORE)).seen("proof-t1"))

    def test_apply_installs_atomically_with_backup_and_consumes_the_receipt(self):
        fake = _FakeSubprocess()
        with (
            mock.patch.object(sp, "subprocess", fake),
            mock.patch.object(sp, "_healthy", lambda *a: True),
        ):
            rc = self.install(self.args2(apply=True), self.unit)
        self.assertEqual(rc, 0)
        installed = json.loads(self.seats_path.read_text())
        self.assertEqual(sp.canonical_digest(installed), self.after)
        self.assertEqual(list(installed), ["swu-old", "swu-zc"])
        backups = [p for p in self.seats_path.parent.glob("seats.json.backup-seat-add-*")]
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_text()), self.policy)
        self.assertTrue(ReplayStore(str(self.relay_dir / sp.REPLAY_STORE)).seen("proof-t1"))
        self.assertIn(["systemctl", "restart", "git-relay.service"], fake.calls)

    def test_apply_with_an_unhealthy_restart_restores_the_previous_file(self):
        fake = _FakeSubprocess()
        with (
            mock.patch.object(sp, "subprocess", fake),
            mock.patch.object(sp, "_healthy", lambda *a: False),
        ):
            rc = self.install(self.args2(apply=True), self.unit)
        self.assertEqual(rc, 3)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def test_a_replayed_receipt_is_refused_before_any_write(self):
        store = ReplayStore(str(self.relay_dir / sp.REPLAY_STORE))
        store.add(self.record)
        rc = self.install(self.args2(), self.unit)
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def test_a_receipt_for_another_transaction_is_refused(self):
        record = dict(self.record, policy_after="0" * 64)
        # Recompute the digests so the receipt is internally consistent but
        # names a DIFFERENT transaction than this one.
        other_after = sp.canonical_digest(
            {"swu-old": dict(OLD_ROW), "swu-zc": dict(NEW_ROW, identity="OTHER")}
        )
        record["policy_after"] = other_after
        self.receipt_path.write_text(json.dumps(sign_receipt(KEY, record)))
        rc = self.install(self.args2(), self.unit)
        self.assertEqual(rc, 2)

    def test_a_receipt_for_another_proof_target_is_refused(self):
        record = dict(self.record, repo="example-org/other-repo")
        self.receipt_path.write_text(json.dumps(sign_receipt(KEY, record)))
        rc = self.install(self.args2(), self.unit)
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def test_a_held_transaction_lock_refuses_without_touching_the_file(self):
        import fcntl

        lock_path = str(self.seats_path) + ".transaction.lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            with mock.patch.object(sp, "TRANSACTION_LOCK_WAIT_S", 0.2):
                rc = self.install(self.args2(), self.unit)
        finally:
            os.close(fd)
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)
        self.assertFalse(ReplayStore(str(self.relay_dir / sp.REPLAY_STORE)).seen("proof-t1"))

    def test_apply_preserves_a_nonroot_service_users_ownership_and_mode(self):
        import pwd

        me = pwd.getpwuid(os.geteuid())
        unit = sp.Unit(
            name="git-relay.service",
            relay=str(self.relay_dir),
            config=str(self.config),
            apps_token="x",
            environment={"GIT_RELAY_HOST": "127.0.0.1", "GIT_RELAY_PORT": "8471"},
            user=me.pw_name,
        )
        os.chmod(self.seats_path, 0o640)
        fake = _FakeSubprocess()
        with (
            mock.patch.object(sp, "subprocess", fake),
            mock.patch.object(sp, "_healthy", lambda *a: True),
        ):
            rc = self.install(self.args2(apply=True), unit)
        self.assertEqual(rc, 0)
        info = os.stat(self.seats_path)
        self.assertEqual(info.st_uid, me.pw_uid)
        self.assertEqual(info.st_mode & 0o777, 0o640)

    def test_a_nonroot_unit_refuses_a_file_it_does_not_own(self):
        unit = sp.Unit(
            name="git-relay.service",
            relay=str(self.relay_dir),
            config=str(self.config),
            apps_token="x",
            environment={"GIT_RELAY_HOST": "127.0.0.1", "GIT_RELAY_PORT": "8471"},
            user="root-is-not-this-test-user" if os.geteuid() != 0 else "nobody",
        )
        # The refusal fires only when the named user resolves and does not own
        # the file;  an unresolvable name refuses as unreadable-by-design too.
        rc = self.install(self.args2(), unit)
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def test_a_dynamic_user_unit_is_refused(self):
        unit = sp.Unit(
            name="git-relay.service",
            relay=str(self.relay_dir),
            config=str(self.config),
            apps_token="x",
            environment={"GIT_RELAY_HOST": "127.0.0.1", "GIT_RELAY_PORT": "8471"},
            dynamic_user=True,
        )
        rc = self.install(self.args2(), unit)
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def credential_unit(self, **over):
        """A DynamicUser unit that reads its policy through the systemd credential."""
        self.config.write_text("GIT_RELAY_SEATS_CREDENTIAL=seat-policy\n")
        os.chmod(self.seats_path, 0o600)
        base = dict(
            name="git-relay.service",
            relay=str(self.relay_dir),
            config=str(self.config),
            apps_token="x",
            environment={"GIT_RELAY_HOST": "127.0.0.1", "GIT_RELAY_PORT": "8471"},
            dynamic_user=True,
            seat_credential=str(self.seats_path),
        )
        base.update(over)
        return sp.Unit(**base)

    def test_a_dynamic_user_unit_with_the_credential_input_installs_the_seat(self):
        unit = self.credential_unit()
        fake = _FakeSubprocess()
        with (
            mock.patch.object(sp, "subprocess", fake),
            mock.patch.object(sp, "_healthy", lambda *a: True),
        ):
            rc = self.install(self.args2(apply=True), unit)
        self.assertEqual(rc, 0)
        installed = json.loads(self.seats_path.read_text())
        self.assertEqual(sp.canonical_digest(installed), self.after)
        self.assertEqual(os.stat(self.seats_path).st_mode & 0o777, 0o600)
        self.assertEqual(len(list(self.seats_path.parent.glob("seats.json.backup-seat-add-*"))), 1)
        self.assertTrue(ReplayStore(str(self.relay_dir / sp.REPLAY_STORE)).seen("proof-t1"))
        self.assertIn(["systemctl", "restart", "git-relay.service"], fake.calls)

    def test_the_credential_input_dry_run_writes_nothing(self):
        rc = self.install(self.args2(), self.credential_unit())
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)
        self.assertFalse(ReplayStore(str(self.relay_dir / sp.REPLAY_STORE)).seen("proof-t1"))

    def test_the_credential_input_still_needs_the_proof_receipt_and_cas(self):
        unit = self.credential_unit()
        self.assertEqual(self.install(self.args2(expect_before="0" * 64), unit), 2)
        with mock.patch.dict(os.environ, {sp.PROOF_KEY_FILE_VAR: ""}):
            self.assertEqual(self.install(self.args2(), unit), 2)
        store = ReplayStore(str(self.relay_dir / sp.REPLAY_STORE))
        store.add(self.record)
        self.assertEqual(self.install(self.args2(), unit), 2)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def test_the_credential_input_restores_the_backing_file_when_unhealthy(self):
        unit = self.credential_unit()
        fake = _FakeSubprocess()
        with (
            mock.patch.object(sp, "subprocess", fake),
            mock.patch.object(sp, "_healthy", lambda *a: False),
        ):
            rc = self.install(self.args2(apply=True), unit)
        self.assertEqual(rc, 3)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def test_the_credential_input_is_mutually_exclusive_with_the_other_inputs(self):
        unit = self.credential_unit()
        for extra in (
            "GIT_RELAY_SEATS_FILE=%s\n" % self.seats_path,
            "GIT_RELAY_SEATS_JSON={}\n",
            "GIT_RELAY_SEATS_CREDENTIAL=seat-policy\n",
        ):
            self.config.write_text("GIT_RELAY_SEATS_CREDENTIAL=seat-policy\n" + extra)
            with self.assertRaises(SystemExit):
                self.install(self.args2(), unit)
            self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def test_the_credential_input_refuses_a_wrong_name_or_a_missing_backing_file(self):
        unit = self.credential_unit()
        self.config.write_text("GIT_RELAY_SEATS_CREDENTIAL=other\n")
        with self.assertRaises(SystemExit):
            self.install(self.args2(), unit)
        for backing in ("", "relative/seats.json"):
            unit = self.credential_unit(seat_credential=backing)
            with self.assertRaises(SystemExit):
                self.install(self.args2(), unit)

    def test_the_credential_input_refuses_an_unsafe_backing_file(self):
        unit = self.credential_unit()
        os.chmod(self.seats_path, 0o644)
        self.assertEqual(self.install(self.args2(), unit), 2)
        os.chmod(self.seats_path, 0o600)
        link = self.seats_path.parent / "link.json"
        link.symlink_to(self.seats_path)
        self.assertEqual(
            self.install(self.args2(), self.credential_unit(seat_credential=str(link))), 2
        )
        os.chmod(self.seats_path.parent, 0o777)
        try:
            self.assertEqual(self.install(self.args2(), self.credential_unit()), 2)
        finally:
            os.chmod(self.seats_path.parent, 0o700)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def run_refused(self, unit):
        """The install exit code and what it printed."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.install(self.args2(), unit)
        return rc, out.getvalue()

    def lock_path(self):
        return Path(str(self.seats_path) + ".transaction.lock")

    def test_the_credential_input_refuses_a_unit_whose_credential_directory_is_not_accepted(self):
        unit = self.credential_unit(name="other-relay.service")
        rc, _ = self.run_refused(unit)
        self.assertEqual(rc, 2)
        self.assertFalse(self.lock_path().exists())
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def test_an_unsafe_backing_directory_is_refused_before_the_lock_file_is_created(self):
        unit = self.credential_unit()
        os.chmod(self.seats_path.parent, 0o777)
        try:
            rc, _ = self.run_refused(unit)
        finally:
            os.chmod(self.seats_path.parent, 0o700)
        self.assertEqual(rc, 2)
        self.assertFalse(self.lock_path().exists())

    def test_a_symlinked_transaction_lock_is_refused_not_followed(self):
        unit = self.credential_unit()
        target = self.seats_path.parent / "elsewhere"
        self.lock_path().symlink_to(target)
        rc, _ = self.run_refused(unit)
        self.assertEqual(rc, 2)
        self.assertFalse(target.exists())
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def test_a_malformed_backing_file_is_a_pathfree_refusal_not_a_traceback(self):
        unit = self.credential_unit()
        for text in ("", "not json"):
            self.seats_path.write_text(text)
            os.chmod(self.seats_path, 0o600)
            rc, out = self.run_refused(unit)
            self.assertEqual(rc, 2)
            self.assertIn("refusing", out)
            self.assertNotIn(str(self.seats_path), out)

    def test_a_nonroot_operator_is_refused_a_backing_file_it_does_not_own(self):
        unit = self.credential_unit()
        with mock.patch.object(sp.os, "geteuid", return_value=os.geteuid() + 1):
            rc, out = self.run_refused(unit)
        self.assertEqual(rc, 2)
        self.assertIn("refusing", out)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def test_read_unit_carries_the_policy_credential_and_refuses_a_duplicate(self):
        show = "WorkingDirectory=/opt/r\nEnvironmentFiles=/etc/r/c.env (ignore_errors=no)\nDynamicUser=yes\n"
        cat = (
            "LoadCredential=git-relay-apps-token:/etc/r/apps\n"
            "LoadCredential=seat-policy:/etc/r/seats.json\n"
        )
        unit = sp.read_unit("git-relay.service", show=show, cat=cat)
        self.assertEqual(unit.seat_credential, "/etc/r/seats.json")
        self.assertTrue(unit.dynamic_user)
        none = sp.read_unit(
            "git-relay.service", show=show, cat="LoadCredential=git-relay-apps-token:/etc/r/apps\n"
        )
        self.assertEqual(none.seat_credential, "")
        with self.assertRaises(SystemExit):
            sp.read_unit(
                "git-relay.service",
                show=show,
                cat=cat + "LoadCredential=seat-policy:/etc/r/other\n",
            )

    def test_the_units_actual_audit_path_is_honored(self):
        custom = self.relay_dir / "elsewhere-audit.jsonl"
        (self.relay_dir / sp.DEFAULT_AUDIT).rename(custom)
        unit = sp.Unit(
            name="git-relay.service",
            relay=str(self.relay_dir),
            config=str(self.config),
            apps_token="x",
            environment={
                "GIT_RELAY_HOST": "127.0.0.1",
                "GIT_RELAY_PORT": "8471",
                "GIT_RELAY_AUDIT_PATH": str(custom),
            },
        )
        rc = self.install(self.args2(), unit)
        self.assertEqual(rc, 0)
        # A relative value resolves against the unit's working directory, as from_env does.
        (self.relay_dir / "logs").mkdir()
        custom.rename(self.relay_dir / "logs" / "audit.jsonl")
        unit.environment["GIT_RELAY_AUDIT_PATH"] = "logs/audit.jsonl"
        rc = self.install(self.args2(), unit)
        self.assertEqual(rc, 0)

    def test_a_non_object_seat_row_file_refuses_cleanly(self):
        self.row_path.write_text(json.dumps(["not", "a", "seat", "object"]))
        rc = self.install(self.args2(), self.unit)
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def test_a_missing_audit_log_refuses_closed(self):
        (self.relay_dir / sp.DEFAULT_AUDIT).unlink()
        rc = self.install(self.args2(), self.unit)
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)

    def test_duplicate_seats_file_lines_are_refused_as_ambiguous(self):
        self.config.write_text(
            "GIT_RELAY_SEATS_FILE=%s\nGIT_RELAY_SEATS_FILE=%s\n"
            % (self.seats_path, self.seats_path)
        )
        with self.assertRaises(SystemExit):
            self.install(self.args2(), self.unit)
        self.assertEqual(json.loads(self.seats_path.read_text()), self.policy)


if __name__ == "__main__":
    unittest.main()
