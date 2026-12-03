"""Exact-content attestation boundary tests. No network or live credentials."""

import base64
import unittest
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch

from git_relay.reviewed_fixtures import _REVIEWED_FIXTURES, unreviewed_file_secret
from git_relay.secret_scan import find_secret
from git_relay.tests import test_workflow_verbs as support
from git_relay.workflow_verbs import Refused, WorkflowVerbs

Multi, REPO, SHA = support.Multi, support.REPO, support.SHA


class ReviewedFixturesTests(TestCase):
    def setUp(self):
        self.path = "tests/synthetic.py"
        self.raw = ("fixture = 'gh" + "p_" + "A" * 30 + "'\n").encode()
        self.entry = (REPO, self.path, sha256(self.raw).hexdigest())

    def test_registry_is_bounded_exact_and_cannot_be_supplied_by_caller(self):
        self.assertIsInstance(_REVIEWED_FIXTURES, frozenset)
        self.assertEqual(
            len(_REVIEWED_FIXTURES), 16
        )  # 13 existing AFC rows, the exact CT #3197 fixture row, two BF-2709 rows.
        botfleet = {
            (
                "Simple-With-Us/BotFleet",
                "ios/Sources/CompanionCore/EngineReplayHarness.swift",
                "3ff540b9ec8e6649f21e0e0a404bfbcbb4735c5f2e8a0c2ee50a2c595521319e",
            ),
            (
                "Simple-With-Us/BotFleet",
                "ios/Tests/CompanionCoreTests/EngineRunnerAndSupervisorTests.swift",
                "b339373bd179f3f862d73f3764cf9cdf936db2d2d6ac411b23bb46dfdcdd90c9",
            ),
        }
        for repo, path, digest in _REVIEWED_FIXTURES:
            if repo == REPO:
                self.assertTrue(path.startswith("scripts/"))
            elif repo == "Simple-With-Us/BotFleet":
                self.assertIn((repo, path, digest), botfleet)
            else:
                self.assertEqual(
                    (repo, path, digest),
                    (
                        "Simple-With-Us/Congress.Trade",
                        "app/src/admin/__tests__/reviewQueueFailures.test.ts",
                        "ef488ddc69bec439d19097ac231e04bf0016a9d6330906d544da04a258f51d48",
                    ),
                )
            self.assertEqual(len(digest), 64)
            self.assertEqual(digest, digest.lower())
        self.assertEqual(sum(repo == REPO for repo, _, _ in _REVIEWED_FIXTURES), 13)
        self.assertEqual(
            sum(repo == "Simple-With-Us/Congress.Trade" for repo, _, _ in _REVIEWED_FIXTURES), 1
        )
        self.assertEqual(
            sum(repo == "Simple-With-Us/BotFleet" for repo, _, _ in _REVIEWED_FIXTURES), 2
        )
        args = self.args()
        args["reviewed_fixture"] = True
        with self.assertRaises(Refused):
            WorkflowVerbs.check_shape("wf_files_put", args, REPO)

    def test_full_scan_and_exact_binding(self):
        self.assertEqual(find_secret(self.raw.decode()), "github_token")
        self.assertEqual(unreviewed_file_secret(REPO, self.path, self.raw), "github_token")
        with patch("git_relay.reviewed_fixtures._REVIEWED_FIXTURES", frozenset({self.entry})):
            self.assertIsNone(unreviewed_file_secret(REPO, self.path, self.raw))
            for repo, path, raw in [
                ("attacker/repo", self.path, self.raw),
                (REPO.lower(), self.path, self.raw),
                (REPO, self.path + ".copy", self.raw),
                (REPO, self.path, self.raw + b"# harmless edit\n"),
                (REPO, self.path, self.raw.replace(b"A", b"B", 1)),
                (REPO, self.path, self.raw + ("gh" + "p_" + "B" * 30).encode()),
            ]:
                self.assertEqual(unreviewed_file_secret(repo, path, raw), "github_token")
        self.assertIsNone(unreviewed_file_secret(REPO, self.path, b"ordinary source"))

    def test_loaded_credentials_refused_before_attestation(self):
        loaded = "loaded-value-" + "x" * 20
        tainted = self.raw + ("token = '" + loaded + "'" + chr(10)).encode()
        entry = (REPO, self.path, sha256(tainted).hexdigest())
        with patch("git_relay.reviewed_fixtures._REVIEWED_FIXTURES", frozenset({entry})):
            self.assertEqual(
                unreviewed_file_secret(REPO, self.path, tainted, known=[loaded]),
                "a loaded credential",
            )
            self.assertIsNone(unreviewed_file_secret(REPO, self.path, tainted, known=[]))
        self.assertEqual(
            unreviewed_file_secret(
                REPO, self.path, b"ordinary source " + loaded.encode(), known=[loaded]
            ),
            "a loaded credential",
        )
        # Every nonempty loaded value refuses, even if short.
        self.assertEqual(
            unreviewed_file_secret(REPO, self.path, b"ordinary source tok", known=["tok"]),
            "a loaded credential",
        )
        self.assertIsNone(
            unreviewed_file_secret(REPO, self.path, b"ordinary source", known=["tok", ""])
        )

    def _handle(self, client, action, known):
        handle = WorkflowVerbs(
            client, support.Policy(), "swu-wise", "install-token-value", "swu-wise", action, REPO
        )
        handle.loaded_known = tuple(known)
        return handle

    def test_caller_and_installation_credentials_refused_on_file_publication(self):
        # for_action threads caller then installation token; each refuses on
        # both file actions before any mutation, and clean content passes.
        caller = "caller-token-value-0001"
        install = "install-token-value-0002"
        for token in (caller, install):
            content_b64 = base64.b64encode(("x = " + repr(token) + chr(10)).encode()).decode()
            single = {
                "repo": REPO,
                "branch": "feat/x",
                "message": "test",
                "path": self.path,
                "content_b64": content_b64,
            }
            multi = dict(self.args(), files=[{"path": self.path, "content_b64": content_b64}])
            for action, args in [("wf_file_put", single), ("wf_files_put", multi)]:
                c = support.Tests()._git_data_client()
                with self.assertRaises(Refused):
                    self._handle(c, action, (caller, install)).run(action, args)
                self.assertEqual(c.calls, [])
        clean = base64.b64encode(b"x = 1\n").decode()
        multi = dict(self.args(), files=[{"path": self.path, "content_b64": clean}])
        c = support.Tests()._git_data_client()
        out = self._handle(c, "wf_files_put", (caller, install)).run("wf_files_put", multi)
        self.assertEqual(out["commit"], "1" * 40)

    def test_syntax_probe_carries_no_credential(self):
        # The word probe appears in ordinary source; the check_shape probe
        # carries no real credential, so this must not refuse.
        probe_content = base64.b64encode(b"probe probe probe\n").decode()
        single = {
            "repo": REPO,
            "branch": "feat/x",
            "message": "test",
            "path": self.path,
            "content_b64": probe_content,
        }
        multi = dict(self.args(), files=[{"path": self.path, "content_b64": probe_content}])
        WorkflowVerbs.check_shape("wf_file_put", single, REPO)
        WorkflowVerbs.check_shape("wf_files_put", multi, REPO)

    def test_generic_registry_admission_reaches_publication_scan(self):
        raw = b"CLIENT_SEC" + b'RET = "gentle-orchid-harbor-value"\n'
        entry = (REPO, self.path, sha256(raw).hexdigest())
        generic = ("assigned credential", "assigned secret")
        self.assertIn(unreviewed_file_secret(REPO, self.path, raw), generic)
        with patch("git_relay.patch_secretscan._REVIEWED_GENERIC_FIXTURES", frozenset({entry})):
            self.assertIsNone(unreviewed_file_secret(REPO, self.path, raw))
        # A byte of drift never waives.
        self.assertIn(unreviewed_file_secret(REPO, self.path, raw + b"# drift\n"), generic)

    def test_zulip_shape_refused_on_publication_scan(self):
        token = "Ab1" * 10 + "C2"  # exactly 32 chars, mixed case and digits
        raw = (token + chr(10)).encode()
        self.assertEqual(unreviewed_file_secret(REPO, self.path, raw), "a Zulip-shaped API key")

    def args(self):
        return {
            "repo": REPO,
            "branch": "feat/x",
            "message": "test",
            "expected_head_sha": SHA,
            "files": [{"path": self.path, "content_b64": base64.b64encode(self.raw).decode()}],
        }

    def test_both_file_actions_preflight_and_every_byte_still_checked(self):
        multi = self.args()
        single = {
            "repo": REPO,
            "branch": "feat/x",
            "message": "test",
            "path": self.path,
            "content_b64": multi["files"][0]["content_b64"],
        }
        for action, args in [("wf_file_put", single), ("wf_files_put", multi)]:
            with self.assertRaises(Refused):
                WorkflowVerbs.check_shape(action, args, REPO)
            with patch("git_relay.reviewed_fixtures._REVIEWED_FIXTURES", frozenset({self.entry})):
                WorkflowVerbs.check_shape(action, args, REPO)
                bad = dict(args, message=self.raw.decode())
                with self.assertRaises(Refused):
                    WorkflowVerbs.check_shape(action, bad, REPO)
        with patch("git_relay.reviewed_fixtures._REVIEWED_FIXTURES", frozenset({self.entry})):
            multi["files"].append({"path": "tests/other.py", "content_b64": single["content_b64"]})
            with self.assertRaises(Refused):
                WorkflowVerbs.check_shape("wf_files_put", multi, REPO)

    def test_preflight_refusal_has_no_upstream_write(self):
        c = support.Tests()._git_data_client()
        with self.assertRaises(Refused):
            Multi(c).run("wf_files_put", self.args())
        self.assertEqual(c.calls, [])
        with patch("git_relay.reviewed_fixtures._REVIEWED_FIXTURES", frozenset({self.entry})):
            out = Multi(c).run("wf_files_put", self.args())
        self.assertEqual(out["commit"], "1" * 40)


class RepoTreeConsistencyTests(TestCase):
    """Registry vs the checked-out tree: future targets stay attested, drift gates."""

    repo_root = __import__("pathlib").Path(__file__).resolve().parents[3]

    # Files whose bytes legitimately differ from the attested ones: the rename
    # that landed spells their credential-shaped test text in pieces, so the
    # files no longer contain anything the scanner refuses and need no
    # attestation.  Other drift must satisfy the exact scanner-clean binding
    # below; otherwise the existing path must digest-match.
    KNOWN_PRE_RENAME_DRIFT = frozenset(
        {
            "scripts/fleet_lanes/tests/test_install_mcp.py",
            "scripts/simple-tools-mcp/DEPLOY-PHASE0.md",
            "scripts/simple-tools-mcp/test/gr-workflow-v1.test.mjs",
            "scripts/simple-tools-mcp/test/integration.workerd.mjs",
            "scripts/simple_tools/mcp/fixtures.jsonl",
            "scripts/simple_tools/tests/test_infisical_api_route.py",
            "scripts/simple_tools/tests/test_mcp_extras.py",
            "scripts/simple_tools/tests/test_operator_send.py",
        }
    )

    # Test-tree bookkeeping only: these reviewed replacement bytes need no
    # runtime attestation and must still pass the real normal publication scan.
    EXACT_SCANNER_CLEAN_DRIFT = frozenset(
        {
            (
                "scripts/simple_tools/tests/test_operator_github.py",
                "eb55ba964f3dc0ddbecdec056a2158b9110922eb43b78848e6d283b7622edb64",
            )
        }
    )

    @classmethod
    def _exact_scanner_clean_drift(cls, path, raw):
        return (
            path,
            sha256(raw).hexdigest(),
        ) in cls.EXACT_SCANNER_CLEAN_DRIFT and unreviewed_file_secret(REPO, path, raw) is None

    def test_existing_attested_paths_carry_exactly_the_attested_bytes(self):
        for _repo, path, digest in sorted(_REVIEWED_FIXTURES):
            if _repo != REPO:
                continue  # A different repository is not represented by this local tree.
            target = self.repo_root / path
            if not target.is_file():
                continue  # future rename target: absent on main is expected
            raw = target.read_bytes()
            actual = sha256(raw).hexdigest()
            if actual == digest:
                self.assertIsNone(
                    unreviewed_file_secret(REPO, path, raw)
                )  # the real registry accepts the live bytes
                continue
            if self._exact_scanner_clean_drift(path, raw):
                continue
            self.assertIn(
                path,
                self.KNOWN_PRE_RENAME_DRIFT,
                f"{path} exists with bytes matching neither the attested "
                "digest nor a declared pre-rename drift",
            )

    def test_exact_scanner_clean_drift_refuses_changed_clean_bytes_and_other_paths(self):
        path = "scripts/simple_tools/tests/test_operator_github.py"
        raw = (self.repo_root / path).read_bytes()
        self.assertEqual(len(self.EXACT_SCANNER_CLEAN_DRIFT), 1)
        self.assertTrue(self._exact_scanner_clean_drift(path, raw))
        changed = raw + b"\n# Different scanner-clean test source.\n"
        self.assertIsNone(unreviewed_file_secret(REPO, path, changed))
        self.assertFalse(self._exact_scanner_clean_drift(path, changed))
        self.assertFalse(self._exact_scanner_clean_drift(path + ".copy", raw))

    def test_exact_scanner_clean_drift_refuses_matching_bytes_when_normal_scan_rejects(self):
        path = "scripts/simple_tools/tests/test_operator_github.py"
        raw = (self.repo_root / path).read_bytes()
        normal_scan = unreviewed_file_secret
        known = ["test_credential_shaped_target_refused"]
        self.assertIn(known[0].encode(), raw)
        self.assertEqual(normal_scan(REPO, path, raw, known=known), "a loaded credential")
        with patch(
            __name__ + ".unreviewed_file_secret",
            side_effect=lambda repo, path, raw: normal_scan(repo, path, raw, known=known),
        ) as scan:
            self.assertFalse(self._exact_scanner_clean_drift(path, raw))
        scan.assert_called_once_with(REPO, path, raw)

    def test_absent_future_targets_still_refuse_changed_bytes(self):
        for _repo, path, _digest in sorted(_REVIEWED_FIXTURES):
            if _repo != REPO:
                continue  # Cross-repo exact binding is checked by the registry test.
            if (self.repo_root / path).is_file():
                continue  # live-path acceptance is covered above
            self.assertIsNotNone(
                unreviewed_file_secret(
                    REPO, path, ("fixture = 'gh" + "p_" + "A" * 30 + "'\n").encode()
                )
            )  # no registry entry may excuse bytes other than the exact attested ones


class CurrentManifestScopeTests(unittest.TestCase):
    def test_single_refresh_is_bound_to_manifest_and_existing_destination(self):
        import json
        from pathlib import Path

        from git_relay.reviewed_fixtures import _REVIEWED_FIXTURES

        root = Path(__file__).resolve().parents[3]
        doc = json.loads((root / "docs/security/preservation-pending-manifest.json").read_text())
        self.assertFalse(doc["active"])
        rows = doc["single_exact_attestation_refresh"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["path"], "scripts/simple_tools/tests/test_infisical_api_route.py")
        self.assertEqual(len(row["edits"]), 5)
        self.assertIn((row["repo"], row["path"], row["result_sha256"]), _REVIEWED_FIXTURES)
        self.assertEqual(len(_REVIEWED_FIXTURES), 16)


class GrWorkflowV1AttestationRowTests(TestCase):
    """The 2026-11-10 refresh binds exactly the PR #1707 bytes; superseded bytes fail closed."""

    PATH = "scripts/simple-tools-mcp/test/gr-workflow-v1.test.mjs"
    DIGEST = "8a0cf816252c39f32202429861483d0d128d4a30a7ff92e6cbbbad988ee7dad2"

    def test_row_is_exact_and_unique(self):
        rows = [r for r in _REVIEWED_FIXTURES if r[1] == self.PATH]
        self.assertEqual(rows, [(support.REPO, self.PATH, self.DIGEST)])

    def test_bearer_fixture_bytes_pass_only_with_the_exact_attestation(self):
        raw = ("h = 'Bear" + "er caller-own-" + "bearer'\n").encode()
        self.assertEqual(find_secret(raw.decode()), "bearer_credential")
        self.assertEqual(unreviewed_file_secret(support.REPO, self.PATH, raw), "bearer_credential")
        entry = (support.REPO, self.PATH, sha256(raw).hexdigest())
        with patch("git_relay.reviewed_fixtures._REVIEWED_FIXTURES", frozenset({entry})):
            self.assertIsNone(unreviewed_file_secret(support.REPO, self.PATH, raw))


class GrFrontAttestationRowTests(TestCase):
    """AFC-734 binds the live gr-front bytes. One changed byte fails closed."""

    PATH = "scripts/simple-tools-mcp/test/gr-front.test.mjs"
    PRIOR_DIGEST = "9de759b53f8cb987b16ade0a9cf99ff69d999659519a620b292f4aa748eee3b9"
    repo_root = __import__("pathlib").Path(__file__).resolve().parents[3]

    def test_live_bytes_are_the_only_attested_row(self):
        raw = (self.repo_root / self.PATH).read_bytes()
        digest = sha256(raw).hexdigest()
        rows = [row for row in _REVIEWED_FIXTURES if row[1] == self.PATH]
        self.assertEqual(rows, [(support.REPO, self.PATH, digest)])
        self.assertNotEqual(digest, self.PRIOR_DIGEST)
        self.assertNotIn(self.PRIOR_DIGEST, [row[2] for row in _REVIEWED_FIXTURES])
        self.assertIsNone(unreviewed_file_secret(support.REPO, self.PATH, raw))
        self.assertEqual(find_secret(raw.decode()), "bearer_credential")
        drifted = bytearray(raw)
        drifted[0] ^= 0x01
        drifted = bytes(drifted)
        self.assertNotIn(
            (support.REPO, self.PATH, sha256(drifted).hexdigest()),
            _REVIEWED_FIXTURES,
        )
        self.assertEqual(find_secret(drifted.decode()), "bearer_credential")
        self.assertEqual(
            unreviewed_file_secret(support.REPO, self.PATH, drifted),
            "bearer_credential",
        )


class SharedRegistryTests(unittest.TestCase):
    """The relay and the fleet's git client read one registry.

    The attestation rows live in the shared scanner, in the byte-identical
    pair `patch_secretscan` and `scripts/simple_tools/secretscan.py`, so the
    client cannot refuse a file the relay admits.
    """

    def test_the_registry_is_the_shared_scanner_registry(self):
        from git_relay import patch_secretscan
        from git_relay import reviewed_fixtures

        self.assertIs(reviewed_fixtures._REVIEWED_FIXTURES, patch_secretscan._REVIEWED_FIXTURES)
