"""The shared cycle retains Git authorization and keeps Docs failures independent."""

import hashlib
import io
import json
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fleet_docs import pipeline, snapshot


class PipelineTests(unittest.TestCase):
    def test_configuration_failure_has_specific_receipt_without_failing_git(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("fleet_lanes.code_main_sync.run_sweep_command", return_value=0),
        ):

            def unavailable():
                raise ValueError("private-provider-sentinel")

            self.assertEqual(
                pipeline.run(["/fixture/bootstrap"], read=unavailable, state=Path(tmp)), 0
            )
            receipt = json.loads((Path(tmp) / "receipt.json").read_text())
            self.assertEqual(receipt["setting"], "DOCS_SYNC_CONFIGURATION")
            self.assertEqual(receipt["docs_exit"], 1)
            self.assertNotIn("private-provider-sentinel", json.dumps(receipt))

    def test_state_symlink_and_symlinked_parent_are_refused_without_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "target"
            target.mkdir()
            (root / "link").symlink_to(target, target_is_directory=True)
            for state in (root / "link", root / "link/nested"):
                with self.subTest(state=state), self.assertRaises((ValueError, OSError)):
                    pipeline.record(state, {"state": "disabled"})
            self.assertEqual(list(target.iterdir()), [])

    def test_public_repositories_share_one_collection_batch(self):
        c = snapshot.collector()
        public = [
            c.RepoInfo(Path(name), "Simple-With-Us", name, "origin/main", "0" * 40)
            for name in ("ExampleOne", "ExampleTwo")
        ]
        private = c.RepoInfo(
            Path("Fixture-Repo"), "Fixture-Org", "Fixture-Repo", "origin/main", "0" * 40
        )
        with patch.object(c, "discover_repositories", return_value=(public + [private], [])):
            batches = pipeline.collection_batches(
                Path("."), {"private_docs": ["Fixture-Org/Fixture-Repo"]}, []
            )
        self.assertEqual(len(batches), 2)
        self.assertEqual(batches[0][1][0], public)
        self.assertEqual(batches[1][0]["private_docs_repo"], "Fixture-Org/Fixture-Repo")

    def test_private_stored_owner_alias_preserves_the_existing_opt_in(self):
        c = snapshot.collector()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(
                "fleet_lanes.code_main_sync.CANONICAL_OWNERS",
                {"fixture-alias": "Fixture-Org"},
                clear=True,
            ),
        ):
            root = Path(tmp)
            path = root / "Fixture-Repo/manifest.json"
            path.parent.mkdir()
            value = {
                "schema_version": 2,
                "generated_by": "collect-repo-documents.py",
                "repo": "Fixture-Repo",
                "source_ref": "origin/main",
                "source_commit": "0" * 40,
                "owner_repo": "Fixture-Alias/Fixture-Repo",
                "private_docs_opt_in": "Fixture-Alias/Fixture-Repo",
                "files": {},
            }
            path.write_text(json.dumps(value))
            repo = c.RepoInfo(Path("."), "Fixture-Org", "Fixture-Repo", "origin/main", "0" * 40)
            pipeline.validate_existing_profile(
                root, {"private_docs": ["Fixture-Org/Fixture-Repo"]}, [({}, ([repo], []))]
            )
            with self.assertRaises(pipeline.ConfigurationRefused) as refused:
                pipeline.validate_existing_profile(
                    root, {"private_docs": ["Fixture-Org/Fixture-Repo"]}, []
                )
            self.assertEqual(refused.exception.source, "Fixture-Alias/Fixture-Repo")
            self.assertTrue(path.exists())

    def test_offline_peer_retries_next_cycle_without_changing_git_result(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("fleet_lanes.code_main_sync.run_sweep_command", return_value=0) as git,
        ):
            calls = []

            def update(*args):
                calls.append(args)
                if len(calls) == 1:
                    raise snapshot.Refused("docs-peer-unavailable")
                return {"state": "synced", "sha256": "0" * 64}

            error = io.StringIO()
            with redirect_stderr(error):
                for _ in range(2):
                    self.assertEqual(
                        pipeline.run(
                            ["/authorized/bootstrap"],
                            read=lambda: {"peer": "mac"},
                            update=update,
                            state=Path(tmp),
                            code_root=Path(tmp),
                        ),
                        0,
                    )
            self.assertEqual(git.call_count, 2)
            self.assertEqual(len(calls), 2)
            self.assertEqual(
                json.loads((Path(tmp) / "receipt.json").read_text())["state"], "synced"
            )
            git.assert_called_with(["/authorized/bootstrap"])

    def test_git_failure_skips_docs_and_keeps_original_result(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("fleet_lanes.code_main_sync.run_sweep_command", return_value=7),
            patch.object(pipeline, "settings") as read,
            patch.object(pipeline, "refresh") as update,
        ):
            self.assertEqual(
                pipeline.run(["/authorized/bootstrap"], read=read, update=update, state=Path(tmp)),
                7,
            )
        read.assert_not_called()
        update.assert_not_called()

    def test_receipt_io_failure_does_not_turn_git_success_into_failure(self):
        with (
            patch("fleet_lanes.code_main_sync.run_sweep_command", return_value=0),
            patch.object(pipeline, "record", side_effect=PermissionError),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(pipeline.run(["/authorized/bootstrap"], read=lambda: None), 0)

    def test_configuration_rejects_peer_options_and_unapproved_private_scope(self):
        c = snapshot.collector()
        good = {
            "peer": "mac",
            "actor": "CODEX",
            "private_docs": ["Fixture-Org/Fixture-Repo"],
            "remote_sources": [],
        }
        with patch.object(c, "VERIFIED_PRIVATE_DOC_REPOS", frozenset({"fixture-org/fixture-repo"})):
            self.assertEqual(pipeline.parse_configuration(json.dumps(good)), good)
            for bad in (
                {**good, "peer": "-oProxyCommand=bad"},
                {**good, "peer": "mac;bad"},
                {**good, "private_docs": ["foreign/private"]},
            ):
                with self.assertRaises(snapshot.Refused):
                    pipeline.parse_configuration(json.dumps(bad))

    def test_lifetime_pipeline_lock_excludes_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp, pipeline.lifetime_lock(Path(tmp)):
            with self.assertRaises(snapshot.Refused):
                with pipeline.lifetime_lock(Path(tmp)):
                    self.fail("duplicate acquired lock")

    def test_unchanged_hash_does_not_transfer_archive(self):
        desired = {"sha256": "0" * 64, "files": {"README.md": {}}, "bytes": 10}
        with patch.object(pipeline.subprocess, "Popen") as process:
            result = pipeline.replicate(
                None,
                desired,
                {"peer": "mac"},
                status=lambda _: {"state": "ready", "sha256": "0" * 64},
                runner=process,
            )
        self.assertEqual(result["state"], "current")
        process.assert_not_called()

    def test_existing_profile_covers_every_collection_and_cannot_add_private_opt_in(self):
        c = snapshot.collector()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(
                "fleet_lanes.code_main_sync.CANONICAL_OWNERS",
                {"fixture-alias": "Fixture-Org"},
                clear=True,
            ),
        ):
            root = Path(tmp)
            path = root / "Existing/manifest.json"
            path.parent.mkdir()
            manifest = {
                "schema_version": 2,
                "generated_by": "collect-repo-documents.py",
                "repo": "Existing",
                "source_ref": "origin/main",
                "source_commit": "0" * 40,
                "owner_repo": "Fixture-Alias/Existing",
                "files": {},
            }
            path.write_text(json.dumps(manifest))
            configuration = {"private_docs": [], "remote_sources": []}
            repo = c.RepoInfo(Path("."), "Fixture-Org", "Existing", "origin/main", "0" * 40)
            batches = [({}, ([repo], []))]
            # The existing owner-transfer alias is canonicalized without changing provenance.
            pipeline.validate_existing_profile(root, configuration, batches)
            with self.assertRaises(snapshot.Refused):
                pipeline.validate_existing_profile(root, configuration, [])
            with self.assertRaises(snapshot.Refused):
                pipeline.validate_existing_profile(
                    root, {"private_docs": ["Fixture-Org/Fixture-Repo"]}, batches
                )

    def test_only_trusted_false_is_disabled(self):
        from fleet_knobs import knobs
        from fleet_lanes import code_mirror_credentials

        for source in ("infisical", "lkg", "default"):
            with (
                patch.object(
                    code_mirror_credentials, "settings_read_binding", return_value=nullcontext()
                ),
                patch.object(knobs, "refresh"),
                patch.object(
                    knobs, "resolve", return_value=SimpleNamespace(value=False, source=source)
                ),
            ):
                if source == "default":
                    with self.assertRaises(snapshot.Refused):
                        pipeline.settings()
                else:
                    self.assertIsNone(pipeline.settings())

    def test_actor_binding_is_explicit_child_only_and_refuses_conflicts(self):
        original = {"HOME": "/fixture/home"}
        child = pipeline.child_relay_environment({"actor": "CODEX"}, original)
        self.assertEqual(original, {"HOME": "/fixture/home"})
        self.assertEqual(child["AGENT_SEAT"], "CODEX")
        declared = {"AGENT_SEAT": "CODEX"}
        self.assertEqual(pipeline.child_relay_environment({"actor": "CODEX"}, declared), declared)
        for inherited in (
            {"AGENT_SEAT": "OTHER"},
            {"AGENT_TAG": "OTHER"},
            {"AGENT_LAUNCHER": "fixture"},
            {"AGENT_LAUNCH_SEAT": "CODEX"},
        ):
            with self.assertRaises(snapshot.Refused):
                pipeline.child_relay_environment({"actor": "CODEX"}, inherited)

    def test_alias_owner_private_repo_refreshes_through_collector(self):
        c = snapshot.collector()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(c, "VERIFIED_PRIVATE_DOC_REPOS", frozenset({"fixture-org/fixture-repo"})),
            patch.dict(
                "fleet_lanes.code_main_sync.CANONICAL_OWNERS",
                {"fixture-alias": "Fixture-Org"},
                clear=True,
            ),
        ):
            root = Path(tmp)
            code_root = root / "Code"
            repo = code_root / "Fixture-Repo"
            repo.mkdir(parents=True)
            from fleet_lanes.code_main_sync import run_child

            def run_git(*git_args):
                completed = run_child(
                    ["git", "-C", str(repo), *git_args],
                    capture_output=True,
                    timeout=30,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                return completed.stdout.decode("utf-8").strip()

            for args in (
                ("init", "-q", "-b", "main"),
                ("remote", "add", "origin", "https://github.com/Fixture-Alias/Fixture-Repo.git"),
            ):
                run_git(*args)
            (repo / "docs/private-audits").mkdir(parents=True)
            (repo / "README.md").write_text("# Fixture Repo\n")
            (repo / "docs/private-audits/2026-10-30-audit.md").write_text("Private audit.\n")
            for args in (
                ("add", "README.md", "docs/private-audits/2026-10-30-audit.md"),
                (
                    "-c",
                    "user.name=fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "commit",
                    "-qm",
                    "fixture",
                ),
            ):
                run_git(*args)
            head = run_git("rev-parse", "HEAD")
            run_git("update-ref", "refs/remotes/origin/main", head)
            c.collect(
                None,
                code_root / "Docs",
                repo_paths=[repo],
                private_docs_repo="Fixture-Alias/Fixture-Repo",
            )
            result = pipeline.refresh(
                code_root,
                root / "state",
                {
                    "peer": "mac",
                    "actor": "CODEX",
                    "private_docs": ["Fixture-Org/Fixture-Repo"],
                    "remote_sources": [],
                },
                transfer=lambda _root, desired, _cfg, **_kwargs: {
                    "state": "synced",
                    "sha256": desired["sha256"],
                },
                adopt=lambda *a, **k: (None, None, {}, {}),
            )
            self.assertEqual(result["state"], "synced")
            self.assertTrue((code_root / "Docs/Fixture-Repo/audits/2026-10-30-audit.md").exists())

    def _docs_library(self, tmp):
        c = snapshot.collector()
        root = Path(tmp)
        code_root = root / "Code"
        repo = code_root / "Fixture-Repo"
        repo.mkdir(parents=True)
        from fleet_lanes.code_main_sync import run_child

        def run_git(*git_args):
            completed = run_child(
                ["git", "-C", str(repo), *git_args], capture_output=True, timeout=30
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            return completed.stdout.decode("utf-8").strip()

        run_git("init", "-q", "-b", "main")
        run_git("remote", "add", "origin", "https://github.com/Fixture-Org/Fixture-Repo.git")
        (repo / "README.md").write_text("# Fixture Repo\n")
        run_git("add", "README.md")
        run_git(
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        run_git("update-ref", "refs/remotes/origin/main", run_git("rev-parse", "HEAD"))
        library = code_root / "Docs"
        c.collect(None, library, repo_paths=[repo])
        state = root / "state"
        state.mkdir(mode=0o700)
        return c, repo, run_git, library, state

    @staticmethod
    def _emit(added=None, changed=None, missing=(), first_emit=False, deferred=None, expected=None):
        added = added or {}
        changed = changed or {}
        deferred = deferred or {}
        carried = sorted((set(added) | set(changed)) - set(deferred))
        contents = {}
        for name in carried:
            record = added.get(name) or changed[name]
            contents[name] = record["content"]
        strip = lambda mapping: {
            name: {"sha256": r["sha256"], "size": r["size"]} for name, r in mapping.items()
        }
        return {
            "header": {
                "schema": 1,
                "base_sha256": None,
                "first_emit": first_emit,
                "added": strip(added),
                "changed": strip(changed),
                "missing": list(missing),
                "expected": dict(expected or {}),
                "carried": carried,
                "deferred": strip(deferred),
            },
            "contents": contents,
            "mtimes": {},
        }

    @staticmethod
    def _sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    @staticmethod
    def _record(text):
        data = text.encode()
        return {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "content": data}

    def test_adopt_files_dropped_document_under_its_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, repo, run_git, library, state = self._docs_library(tmp)
            drift = self._emit(added={"Fixture-Repo/notes.md": self._record("dropped")})
            mirror, summary, drops, tombstones = pipeline.adopt_peer_drift(
                library, state, {"peer": "mac"}, [], emit=lambda _peer: drift
            )
            self.assertEqual(summary["adopted"], 1)
            self.assertEqual(summary["held"], [])
            ((layout_path, drop),) = drops["Fixture-Repo"].items()
            self.assertEqual(drop["content"], b"dropped")
            self.assertEqual(drop["origin"] if "origin" in drop else "drop", "drop")
            self.assertIn("Fixture-Repo/notes.md", mirror["added"])
            self.assertEqual(mirror["preserve"], {})
            # The collector writes the drop into the library as its own.
            c.collect(None, library, repo_paths=[repo], drops_by_repo=drops)
            snapshot.validate_generated(library)
            written = list(library.glob("Fixture-Repo/*/*-notes.md"))
            self.assertEqual(len(written), 1)
            self.assertEqual(written[0].read_bytes(), b"dropped")
            manifest = c.parse_existing_manifest(
                (library / "Fixture-Repo/manifest.json").read_bytes(), "Fixture-Repo"
            )
            key = written[0].relative_to(library / "Fixture-Repo").as_posix()
            self.assertEqual(manifest["files"][key]["origin"], "drop")

    def test_adopt_dedupes_content_already_in_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, repo, run_git, library, state = self._docs_library(tmp)
            existing = next((library / "Fixture-Repo").rglob("*-README.md"))
            drift = self._emit(added={"Fixture-Repo/copy.md": self._record(existing.read_text())})
            mirror, summary, drops, tombstones = pipeline.adopt_peer_drift(
                library, state, {"peer": "mac"}, [], emit=lambda _peer: drift
            )
            self.assertEqual(summary["deduped"], 1)
            self.assertEqual(drops, {})

    def test_adopt_holds_unfileable_and_preserves_deferred(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, repo, run_git, library, state = self._docs_library(tmp)
            drift = self._emit(
                added={"Random/note.md": self._record("no repo here")},
                deferred={"Fixture-Repo/big.md": self._record("x" * 32)},
            )
            mirror, summary, drops, tombstones = pipeline.adopt_peer_drift(
                library, state, {"peer": "mac"}, [], emit=lambda _peer: drift
            )
            self.assertEqual(summary["held"], ["Random/note.md"])
            self.assertEqual(drops, {})
            self.assertEqual(sorted(mirror["preserve"]), ["Fixture-Repo/big.md", "Random/note.md"])

    def test_adopt_first_emit_never_propagates_deletes(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, repo, run_git, library, state = self._docs_library(tmp)
            existing = next((library / "Fixture-Repo").rglob("*-README.md"))
            key = existing.relative_to(library).as_posix()
            drift = self._emit(missing=[key], first_emit=True)
            mirror, summary, drops, tombstones = pipeline.adopt_peer_drift(
                library, state, {"peer": "mac"}, [], emit=lambda _peer: drift
            )
            self.assertEqual(summary["deleted"], 0)
            self.assertEqual(pipeline.load_tombstones(state), {})

    def test_adopt_delete_tombstones_and_collector_removes(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, repo, run_git, library, state = self._docs_library(tmp)
            existing = next((library / "Fixture-Repo").rglob("*-README.md"))
            peer_path = existing.relative_to(library).as_posix()
            drift = self._emit(missing=[peer_path], expected={peer_path: self._sha(existing)})
            mirror, summary, drops, tombstones = pipeline.adopt_peer_drift(
                library, state, {"peer": "mac"}, [], emit=lambda _peer: drift
            )
            self.assertEqual(summary["deleted"], 1)
            c.collect(None, library, repo_paths=[repo], tombstones_by_repo=tombstones)
            self.assertFalse(existing.exists())
            snapshot.validate_generated(library)
            manifest = c.parse_existing_manifest(
                (library / "Fixture-Repo/manifest.json").read_bytes(), "Fixture-Repo"
            )
            self.assertNotIn(
                existing.relative_to(library / "Fixture-Repo").as_posix(), manifest["files"]
            )
            # The deletion sticks across later collections (retained skips it).
            c.collect(
                None,
                library,
                repo_paths=[repo],
                tombstones_by_repo=pipeline.load_tombstones(state),
            )
            self.assertFalse(existing.exists())
            snapshot.validate_generated(library)

    def test_tombstoned_source_reappears_when_its_content_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, repo, run_git, library, state = self._docs_library(tmp)
            existing = next((library / "Fixture-Repo").rglob("*-README.md"))
            peer_path = existing.relative_to(library).as_posix()
            drift = self._emit(missing=[peer_path], expected={peer_path: self._sha(existing)})
            _, _, _, tombstones = pipeline.adopt_peer_drift(
                library, state, {"peer": "mac"}, [], emit=lambda _peer: drift
            )
            c.collect(None, library, repo_paths=[repo], tombstones_by_repo=tombstones)
            self.assertFalse(existing.exists())
            (repo / "README.md").write_text("# Fixture Repo\n\nNew revision.\n")
            run_git("add", "README.md")
            run_git(
                "-c",
                "user.name=fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "-qm",
                "revise",
            )
            run_git("update-ref", "refs/remotes/origin/main", run_git("rev-parse", "HEAD"))
            c.collect(
                None,
                library,
                repo_paths=[repo],
                tombstones_by_repo=pipeline.load_tombstones(state),
            )
            self.assertTrue(existing.exists())
            self.assertIn("New revision", existing.read_text())

    def test_adopt_edit_suppresses_original_and_places_drop(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, repo, run_git, library, state = self._docs_library(tmp)
            existing = next((library / "Fixture-Repo").rglob("*-README.md"))
            peer_path = existing.relative_to(library).as_posix()
            drift = self._emit(
                changed={peer_path: self._record("edited on the mac")},
                expected={peer_path: self._sha(existing)},
            )
            mirror, summary, drops, tombstones = pipeline.adopt_peer_drift(
                library, state, {"peer": "mac"}, [], emit=lambda _peer: drift
            )
            key = existing.relative_to(library / "Fixture-Repo").as_posix()
            self.assertEqual(drops["Fixture-Repo"][key]["content"], b"edited on the mac")
            self.assertEqual(len(tombstones["Fixture-Repo"]), 1)
            c.collect(
                None,
                library,
                repo_paths=[repo],
                drops_by_repo=drops,
                tombstones_by_repo=tombstones,
            )
            self.assertEqual(existing.read_bytes(), b"edited on the mac")
            snapshot.validate_generated(library)

    def test_adopt_delete_is_skipped_when_the_library_copy_moved_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, repo, run_git, library, state = self._docs_library(tmp)
            existing = next((library / "Fixture-Repo").rglob("*-README.md"))
            peer_path = existing.relative_to(library).as_posix()
            # The peer deleted an older generated version (hash differs from the library's).
            drift = self._emit(missing=[peer_path], expected={peer_path: "0" * 64})
            mirror, summary, drops, tombstones = pipeline.adopt_peer_drift(
                library, state, {"peer": "mac"}, [], emit=lambda _peer: drift
            )
            self.assertEqual(summary["deleted"], 0)
            self.assertEqual(summary["conflicts"], [peer_path])
            self.assertEqual(tombstones, {})
            c.collect(None, library, repo_paths=[repo], tombstones_by_repo=tombstones)
            self.assertTrue(existing.exists())

    def test_adopt_delete_without_a_peer_hash_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, repo, run_git, library, state = self._docs_library(tmp)
            existing = next((library / "Fixture-Repo").rglob("*-README.md"))
            peer_path = existing.relative_to(library).as_posix()
            drift = self._emit(missing=[peer_path])
            _, summary, _, tombstones = pipeline.adopt_peer_drift(
                library, state, {"peer": "mac"}, [], emit=lambda _peer: drift
            )
            self.assertEqual((summary["deleted"], summary["conflicts"]), (0, [peer_path]))
            self.assertEqual(tombstones, {})

    def test_adopt_edit_against_a_stale_base_files_a_copy_and_keeps_the_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, repo, run_git, library, state = self._docs_library(tmp)
            existing = next((library / "Fixture-Repo").rglob("*-README.md"))
            original = existing.read_bytes()
            peer_path = existing.relative_to(library).as_posix()
            drift = self._emit(
                changed={peer_path: self._record("edited against an older version")},
                expected={peer_path: "f" * 64},
            )
            mirror, summary, drops, tombstones = pipeline.adopt_peer_drift(
                library, state, {"peer": "mac"}, [], emit=lambda _peer: drift
            )
            key = existing.relative_to(library / "Fixture-Repo").as_posix()
            self.assertEqual(summary["conflicts"], [peer_path])
            self.assertNotIn(key, drops["Fixture-Repo"])
            ((filed, drop),) = drops["Fixture-Repo"].items()
            self.assertEqual(drop["content"], b"edited against an older version")
            self.assertEqual(tombstones, {})
            c.collect(None, library, repo_paths=[repo], drops_by_repo=drops)
            self.assertEqual(existing.read_bytes(), original)
            self.assertTrue((library / "Fixture-Repo" / filed).exists())
            snapshot.validate_generated(library)

    def test_refresh_never_uploads_local_only_private_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, repo, run_git, library, state = self._docs_library(tmp)
            private_dir = library / "private"
            private_dir.mkdir(mode=0o700)
            note = private_dir / "mac-only.md"
            note.write_text("never leaves the mac")
            note.chmod(0o600)
            self.assertIn("private/mac-only.md", snapshot.validate_generated(library)["files"])
            captured = {}

            def transfer(_root, desired, _cfg, mirror=None):
                captured["desired"] = desired
                return {"state": "synced", "sha256": desired["sha256"], "files": 0, "bytes": 0}

            pipeline.refresh(
                library.parent,
                state,
                {"peer": "mac", "actor": "CODEX", "private_docs": [], "remote_sources": []},
                remote=lambda _cfg, _stage: [],
                transfer=transfer,
                adopt=lambda *a, **k: pipeline.adopt_peer_drift(
                    *a, **k, emit=lambda _peer: self._emit()
                ),
            )
            desired = captured["desired"]
            self.assertFalse([n for n in desired["files"] if n.startswith("private/")])
            snapshot.validate_manifest(desired)
            self.assertTrue(note.exists())

    def test_peer_emit_rejects_malformed_expected_hashes(self):
        header = {
            "schema": 1,
            "base_sha256": None,
            "first_emit": False,
            "added": {},
            "changed": {},
            "missing": [],
            "carried": [],
            "deferred": {},
            "expected": {"a/b.md": "nothex"},
        }
        import json as _json

        raw = _json.dumps(header).encode() + b"\n"

        class Done:
            returncode = 0
            stdout = raw

        with self.assertRaises(snapshot.Refused):
            pipeline.peer_emit("mac", run=lambda *a, **k: Done())

    def test_refresh_threads_mirror_into_transfer_and_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, repo, run_git, library, state = self._docs_library(tmp)
            captured = {}

            def transfer(_root, desired, _cfg, mirror=None):
                captured["mirror"] = mirror
                return {"state": "synced", "sha256": desired["sha256"], "files": 0, "bytes": 0}

            drift = self._emit(added={"Fixture-Repo/notes.md": self._record("dropped")})
            result = pipeline.refresh(
                library.parent,
                state,
                {"peer": "mac", "actor": "CODEX", "private_docs": [], "remote_sources": []},
                remote=lambda _cfg, _stage: [],
                transfer=transfer,
                adopt=lambda *a, **k: pipeline.adopt_peer_drift(*a, **k, emit=lambda _peer: drift),
            )
            self.assertEqual(result["state"], "synced")
            self.assertIsNotNone(captured["mirror"])
            self.assertIn("Fixture-Repo/notes.md", captured["mirror"]["added"])
            self.assertEqual(result["peer_mirror"]["adopted"], 1)

    def test_child_relay_environment_strips_ambient_bearer(self):
        env = pipeline.child_relay_environment(
            {"actor": "CODEX"},
            inherited={"SIMPLE_TOOLS_BEARER": "stale-bearer"},
        )
        self.assertNotIn("SIMPLE_TOOLS_BEARER", env)
        self.assertEqual(env["AGENT_SEAT"], "CODEX")

    def test_peer_status_preserves_safe_refused_reason(self):
        completed = SimpleNamespace(
            returncode=1,
            stdout=b'{"state":"refused","reason":"unsafe-generated-parent"}\n',
        )
        with self.assertRaisesRegex(snapshot.Refused, "^unsafe-generated-parent$"):
            pipeline.peer_status("mac", run=lambda *_args, **_kwargs: completed)

    def test_run_names_docs_knobs_when_read_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            with patch("fleet_lanes.code_main_sync.run_sweep_command", return_value=0):
                status = pipeline.run(
                    ["/usr/bin/true"],
                    read=lambda: (_ for _ in ()).throw(RuntimeError("boom")),
                    state=state,
                )
            self.assertEqual(status, 0)
            receipt = json.loads((state / "receipt.json").read_text())
            self.assertEqual(receipt["setting"], "DOCS_SYNC_CONFIGURATION")
            self.assertEqual(receipt["source"], "DOCS_SYNC_ENABLED/DOCS_SYNC_CONFIGURATION")

    def test_cli_sweep_rejects_flag_arguments(self):
        from fleet_docs import __main__ as cli

        with patch("sys.stderr"), self.assertRaises(SystemExit) as exited:
            cli.main(["sweep", "--mirror-command", "/usr/bin/true", "--bad-flag"])
        self.assertEqual(exited.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
