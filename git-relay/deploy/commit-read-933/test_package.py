"""Isolated builder and runtime-proof regressions. No network, store or service access."""

import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


B = load("commit_read_933_build", HERE / "build.py")
P = load("commit_read_933_proof", HERE / "runtime_proof.py")
PRE = load("commit_read_933_preflight", HERE / "preflight.py")


class PackageTests(unittest.TestCase):
    def test_names(self):
        self.assertEqual(B.transaction_name(None)[0], "commit-read-933")
        self.assertEqual(
            B.transaction_name("commit-read-933-a01")[0],
            "commit-read-933-a01",
        )
        for name in ["../escape", "preservation-pairs-2426", "commit-read-933-a1"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                B.transaction_name(name)

    def test_digest_refusal(self):
        for raw in ["", "A" * 64, "g" * 64]:
            with self.assertRaises(ValueError):
                B.observed_digest(raw, "input")

    def test_image_refuses_a_foreign_baseline(self):
        with self.assertRaises(ValueError):
            B.image(b"wrong baseline", (HERE / B.DELTA).read_bytes())

    def test_image_refuses_a_foreign_delta(self):
        with self.assertRaises(ValueError):
            B.image(b"wrong baseline", b"wrong delta")

    def test_delta_that_does_not_apply_refused(self):
        with self.assertRaises(ValueError):
            B.apply_delta(b"baseline\n", b"--- a/x\n+++ b/x\n@@ -1 +1 @@\n-nope\n+other\n")

    def test_a_hung_patcher_is_refused(self):
        """A hung git apply refuses the build rather than hanging it."""
        with (
            mock.patch.object(
                B.subprocess, "run", side_effect=subprocess.TimeoutExpired(cmd="git", timeout=1)
            ),
            self.assertRaises(ValueError),
        ):
            B.apply_delta(b"baseline\n", b"diff --git a/x b/x\n")

    def test_the_patcher_runs_under_a_timeout(self):
        """The patcher call carries the bound, and the delta still applies."""
        path = "git-relay/git_relay/workflow_verbs.py"
        baseline = b"alpha\nbeta\ngamma\n"
        delta = (
            ("diff --git a/%s b/%s\n" % (path, path)).encode()
            + ("--- a/%s\n+++ b/%s\n" % (path, path)).encode()
            + b"@@ -1,3 +1,3 @@\n alpha\n-beta\n+BETA\n gamma\n"
        )
        real = subprocess.run
        seen = {}

        def run(command, **kwargs):
            seen.update(kwargs)
            return real(command, **kwargs)

        with mock.patch.object(B.subprocess, "run", side_effect=run):
            self.assertEqual(B.apply_delta(baseline, delta), b"alpha\nBETA\ngamma\n")
        self.assertEqual(seen.get("timeout"), B.GIT_APPLY_TIMEOUT)

    def test_delta_is_applied_to_the_baseline_and_to_nothing_else(self):
        path = "git-relay/git_relay/workflow_verbs.py"
        baseline = b"alpha\nbeta\ngamma\n"
        delta = (
            ("diff --git a/%s b/%s\n" % (path, path)).encode()
            + ("--- a/%s\n+++ b/%s\n" % (path, path)).encode()
            + b"@@ -1,3 +1,3 @@\n alpha\n-beta\n+BETA\n gamma\n"
        )
        self.assertEqual(B.apply_delta(baseline, delta), b"alpha\nBETA\ngamma\n")

    def test_live_baseline_derives_the_pinned_candidate(self):
        """The real derivation, against the live baseline when one is supplied.

        The live baseline is the host's own file, not a copy in this package:
        it is 388 KB of relay source that the repository's history never held
        as a blob.  The builder pins it by digest, so a wrong baseline is
        refused rather than combined with the delta.  Set
        AFC933_LIVE_BASELINE to the live file to run this end to end.
        """
        path = os.environ.get("AFC933_LIVE_BASELINE")
        if not path:
            self.skipTest("AFC933_LIVE_BASELINE is not set")
        baseline = Path(path).read_bytes()
        self.assertEqual(B.digest(baseline), B.BEFORE)
        candidate = B.image(baseline, (HERE / B.DELTA).read_bytes())
        self.assertEqual(B.digest(candidate), B.AFTER)

    def test_render_proof_exact(self):
        raw = (HERE / "runtime_proof.py").read_bytes()
        rendered = B.render_proof(raw, "a" * 64)
        self.assertNotIn(b"PLACEHOLDER", rendered)
        self.assertIn(B.BEFORE.encode(), rendered)
        self.assertIn(B.AFTER.encode(), rendered)
        with self.assertRaises(ValueError):
            B.render_proof(raw + b"\n", "a" * 64)

    def test_private_symlink_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "link"
            p.symlink_to(d)
            with self.assertRaises(ValueError):
                B.private_dir(p)

    def test_calls_only_read_verbs(self):
        for image in [P.RuntimeProof.BASELINE, P.RuntimeProof.CANDIDATE]:
            proof = P.RuntimeProof("synthetic-test-input")
            calls = []

            def call(action, args):
                calls.append((action, args))
                if action == "wf_repo_get":
                    return 200, {"repository": {"full_name": proof.REPO, "default_branch": "main"}}
                if action == "wf_issue_list":
                    return 200, {"issues": [], "complete": False}
                return 200, {
                    "commit": {
                        "sha": proof.COMMIT,
                        "tree_sha": "a" * 40,
                        "parents": [{"sha": "b" * 40}],
                        "message": "hi",
                    }
                }

            with (
                mock.patch.object(proof, "selector", return_value=True),
                mock.patch.object(proof, "call", side_effect=call),
            ):
                self.assertTrue(proof({}, {"code/workflow_verbs.py": image}))
            self.assertEqual(
                [x[0] for x in calls], ["wf_repo_get", "wf_issue_list", "wf_git_commit_get"]
            )
            self.assertNotIn("labels", calls[1][1])

    def test_wrong_image_or_selector_refused(self):
        proof = P.RuntimeProof("synthetic-test-input")
        with mock.patch.object(proof, "call") as call:
            self.assertFalse(proof({}, {"code/workflow_verbs.py": "0" * 64}))
            with mock.patch.object(proof, "selector", return_value=False):
                self.assertFalse(proof({}, {"code/workflow_verbs.py": proof.CANDIDATE}))
            call.assert_not_called()

    def test_wrong_repository_or_unavailable_refused(self):
        proof = P.RuntimeProof("synthetic-test-input")
        for result in [
            (None, None),
            (200, {"repository": {"full_name": "wrong", "default_branch": "main"}}),
        ]:
            with (
                mock.patch.object(proof, "selector", return_value=True),
                mock.patch.object(proof, "call", return_value=result),
            ):
                self.assertFalse(proof({}, {"code/workflow_verbs.py": proof.CANDIDATE}))

    def test_commit_read_answer_must_carry_the_object(self):
        proof = P.RuntimeProof("synthetic-test-input")
        for commit_answer in [
            (
                200,
                {"commit": {"sha": "wrong", "tree_sha": "a" * 40, "parents": [], "message": "hi"}},
            ),
            (200, {"commit": {"sha": proof.COMMIT, "tree_sha": "a" * 40, "parents": []}}),
            (503, {"commit": {}}),
        ]:

            def call(action, args, _answer=commit_answer):
                if action == "wf_repo_get":
                    return 200, {"repository": {"full_name": proof.REPO, "default_branch": "main"}}
                if action == "wf_issue_list":
                    return 200, {"issues": [], "complete": False}
                return _answer

            with (
                mock.patch.object(proof, "selector", return_value=True),
                mock.patch.object(proof, "call", side_effect=call),
            ):
                self.assertFalse(proof({}, {"code/workflow_verbs.py": proof.CANDIDATE}))

    def test_selector_requires_the_credential_binding(self):
        """The proof binds the credential the relay reads, never a physical file."""
        proof = P.RuntimeProof("synthetic-test-input")
        good = (
            b"GIT_RELAY_SEATS_CREDENTIAL=seat-policy\0"
            b"CREDENTIALS_DIRECTORY=" + proof.CREDENTIAL_DIRECTORY.encode() + b"\0"
        )
        cases = [
            # The stale file-era selector the relay no longer uses.
            b"GIT_RELAY_SEATS_FILE=/var/lib/git-relay/seats.json\0",
            # Two selectors at once: the relay refuses that itself.
            good + b"GIT_RELAY_SEATS_FILE=/var/lib/git-relay/seats.json\0",
            # The right credential name, the wrong directory.
            b"GIT_RELAY_SEATS_CREDENTIAL=seat-policy\0"
            b"CREDENTIALS_DIRECTORY=/run/credentials/other.service\0",
            # The right name, the wrong value.
            b"GIT_RELAY_SEATS_CREDENTIAL=other\0"
            b"CREDENTIALS_DIRECTORY=" + proof.CREDENTIAL_DIRECTORY.encode() + b"\0",
            # The credential binding without the directory it names.
            b"GIT_RELAY_SEATS_CREDENTIAL=seat-policy\0",
        ]
        for env in cases:
            with self.subTest(env=env), mock.patch.object(P.Path, "read_bytes", return_value=env):
                self.assertFalse(proof.selector({"pid": 1}))

    def test_selector_accepts_the_live_binding(self):
        proof = P.RuntimeProof("synthetic-test-input")
        env = (
            b"GIT_RELAY_SEATS_CREDENTIAL=seat-policy\0"
            b"CREDENTIALS_DIRECTORY=" + proof.CREDENTIAL_DIRECTORY.encode() + b"\0"
        )
        with (
            mock.patch.object(P.Path, "read_bytes", return_value=env),
            mock.patch.object(P.hashlib, "sha256") as sha,
        ):
            sha.return_value.hexdigest.return_value = proof.POLICY
            self.assertTrue(proof.selector({"pid": 1}))

    def test_preflight_commands_are_bounded(self):
        """A helper command may not hang the pre-flight, and its failures are explicit."""
        with (
            mock.patch.object(
                PRE.subprocess, "run", side_effect=subprocess.TimeoutExpired(cmd="x", timeout=1)
            ),
            self.assertRaises(SystemExit) as caught,
        ):
            PRE.run(["systemctl", "show"])
        self.assertEqual(caught.exception.code, 124)

        with mock.patch.object(PRE.subprocess, "run", side_effect=FileNotFoundError()):
            with self.assertRaises(SystemExit) as caught:
                PRE.run(["sha256sum", "/nonexistent"])
        self.assertEqual(caught.exception.code, 127)

        with mock.patch.object(
            PRE.subprocess, "run", return_value=mock.Mock(stdout="out\n", returncode=0)
        ) as run:
            self.assertEqual(PRE.run(["sha256sum", "/nonexistent"]), "out\n")
        self.assertEqual(run.call_args.kwargs["timeout"], PRE.COMMAND_TIMEOUT)

    def test_a_failing_command_ends_the_preflight(self):
        """A command that fails on its own terms ends the pre-flight with its reason."""
        failed = mock.Mock(stdout="", stderr="No such file or directory\n", returncode=1)
        with mock.patch.object(PRE.subprocess, "run", return_value=failed):
            with self.assertRaises(SystemExit) as caught:
                PRE.run(["sha256sum", "/nonexistent"])
        self.assertNotEqual(caught.exception.code, 0)
        self.assertIn("sha256sum /nonexistent", str(caught.exception.code))
        self.assertIn("No such file or directory", str(caught.exception.code))

    def test_selector_refuses_a_foreign_credential_digest(self):
        proof = P.RuntimeProof("synthetic-test-input")
        env = (
            b"GIT_RELAY_SEATS_CREDENTIAL=seat-policy\0"
            b"CREDENTIALS_DIRECTORY=" + proof.CREDENTIAL_DIRECTORY.encode() + b"\0"
        )
        with (
            mock.patch.object(P.Path, "read_bytes", return_value=env),
            mock.patch.object(P.hashlib, "sha256") as sha,
        ):
            sha.return_value.hexdigest.return_value = "0" * 64
            self.assertFalse(proof.selector({"pid": 1}))


if __name__ == "__main__":
    unittest.main()
