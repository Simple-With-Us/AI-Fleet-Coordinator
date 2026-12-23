import copy
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
sys.path.insert(0, str(DEPLOY))

import legacy_rollback_inventory as legacy
from main_release_plan import Refused, inventory_digest, plan_release
from steady_release_stager import verify_payload

SERVER = "git-relay/git_relay/server.py"
WORKFLOW = "git-relay/git_relay/workflow_verbs.py"
MAIN = "2" * 40


def row(payload, mode):
    return {
        "blob": hashlib.sha1(b"blob " + str(len(payload)).encode() + b"\0" + payload).hexdigest(),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "size": len(payload),
        "mode": mode,
    }


class LegacyRollbackAdmissionTest(unittest.TestCase):
    def setUp(self):
        self.old_blobs = {SERVER: b'print("legacy")\n', WORKFLOW: b"def older(): pass\n"}
        self.observed = {path: row(payload, "0664") for path, payload in self.old_blobs.items()}
        self.capture = json.dumps(
            {
                "sourceBasisCommit": legacy.SOURCE_BASIS,
                "fileCount": len(self.observed),
                "fullGitMainTree": False,
                "codeOnly": True,
                "files": self.observed,
            }
        ).encode()
        self.capture_sha = hashlib.sha256(self.capture).hexdigest()
        constants = patch.multiple(
            legacy, CAPTURE_SHA256=self.capture_sha, CAPTURE_FILE_COUNT=len(self.observed)
        )
        constants.start()
        self.addCleanup(constants.stop)
        self.rollback = {path: {**entry, "mode": "100644"} for path, entry in self.observed.items()}
        self.new_blobs = {**self.old_blobs, SERVER: b'print("main")\n'}
        self.candidate = {
            "schemaVersion": 1,
            "sourceCommit": MAIN,
            "files": {path: row(payload, "100644") for path, payload in self.new_blobs.items()},
        }
        self.paths = {path: info["mode"] for path, info in self.candidate["files"].items()}
        self.binding = {
            "sourceCommit": MAIN,
            "candidateInventorySha256": inventory_digest(self.candidate["files"]),
        }

    def kwargs(self):
        return {
            "fetched_main": MAIN,
            "source_basis_is_ancestor": True,
            "candidate_expected_paths": self.paths,
            "reviewed_release": self.binding,
        }

    def plan(self, *, capture=None, observed=None, rollback=None, **override):
        kwargs = {**self.kwargs(), **override}
        return legacy.plan_first_legacy_migration(
            self.capture if capture is None else capture,
            self.observed if observed is None else observed,
            self.rollback if rollback is None else rollback,
            self.candidate,
            **kwargs,
        )

    def test_exact_capture_is_not_a_git_main_manifest(self):
        plan = self.plan()
        self.assertEqual(plan["verdict"], "legacy-migration-candidate")
        self.assertEqual(plan["sourceCommit"], MAIN)
        self.assertNotIn("baselineCommit", plan)
        self.assertEqual(plan["paths"], (SERVER,))
        self.assertEqual(
            plan["rollbackArtifact"],
            {
                "kind": legacy.KIND,
                "captureSha256": self.capture_sha,
                "sourceBasisCommit": legacy.SOURCE_BASIS,
                "sealedInventorySha256": inventory_digest(self.rollback),
            },
        )
        with self.assertRaisesRegex(Refused, "invalid-release-inventory"):
            plan_release(
                plan["rollbackArtifact"],
                self.candidate,
                self.rollback,
                fetched_main=MAIN,
                baseline_is_ancestor=True,
                baseline_expected_paths=self.paths,
                candidate_expected_paths=self.paths,
                reviewed_release=self.binding,
            )

    def test_changed_capture_is_never_admitted(self):
        with self.assertRaisesRegex(Refused, "legacy-capture-not-reviewed"):
            self.plan(capture=self.capture + b"\n")

    def test_live_mutation_missing_extra_and_mode_drift_fail(self):
        for kind in ("bytes", "missing", "extra", "mode"):
            with self.subTest(kind=kind):
                observed = copy.deepcopy(self.observed)
                if kind == "bytes":
                    observed[WORKFLOW]["sha256"] = "a" * 64
                elif kind == "missing":
                    del observed[WORKFLOW]
                elif kind == "extra":
                    observed["git-relay/git_relay/unreviewed.py"] = observed[WORKFLOW]
                else:
                    observed[WORKFLOW]["mode"] = "0644"
                with self.assertRaisesRegex(Refused, "installed-legacy-inventory-not-exact"):
                    self.plan(observed=observed)

    def test_sealed_rollback_cannot_use_the_mutable_legacy_modes(self):
        rollback = copy.deepcopy(self.rollback)
        rollback[WORKFLOW]["mode"] = "100664"
        with self.assertRaisesRegex(Refused, "sealed-legacy-inventory-not-exact"):
            self.plan(rollback=rollback)

    def test_review_binding_attestation_and_ancestry_are_mandatory(self):
        for expected, override in (
            ("candidate-not-attested-main", {"fetched_main": "3" * 40}),
            ("legacy-source-basis-not-before-main", {"source_basis_is_ancestor": False}),
            ("reviewed-release-binding-required", {"reviewed_release": None}),
        ):
            with self.subTest(expected=expected), self.assertRaisesRegex(Refused, expected):
                self.plan(**override)

    def test_exact_private_capture_is_staged_separately_from_reviewed_candidate(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            with self.assertRaisesRegex(Refused, "legacy-migration-source-mismatch"):
                legacy.stage_first_legacy_migration(
                    root,
                    self.capture,
                    self.observed,
                    self.rollback,
                    {**self.old_blobs, SERVER: b"drift"},
                    self.candidate,
                    self.new_blobs,
                    **self.kwargs(),
                )
            self.assertEqual(list(root.iterdir()), [])
            plan, old, new = legacy.stage_first_legacy_migration(
                root,
                self.capture,
                self.observed,
                self.rollback,
                self.old_blobs,
                self.candidate,
                self.new_blobs,
                **self.kwargs(),
            )
            self.assertEqual(old.name, plan["rollbackArtifact"]["sealedInventorySha256"])
            self.assertEqual(new.name, plan["candidateInventorySha256"])
            self.assertEqual((old / SERVER).read_bytes(), self.old_blobs[SERVER])
            self.assertEqual((new / SERVER).read_bytes(), self.new_blobs[SERVER])
            self.assertEqual(verify_payload(old, {"files": self.rollback}, os.geteuid()), old)
