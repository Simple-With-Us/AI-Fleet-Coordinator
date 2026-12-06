"""Real collector output through the production snapshot and promotion paths."""

import datetime
import errno
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fleet_docs import snapshot

TODAY = datetime.date.today().isoformat()


def stat_mode(path):
    return os.stat(path).st_mode & 0o777


class SnapshotTests(unittest.TestCase):
    def test_unflushed_transaction_is_never_published_at_the_authoritative_path(self):
        with (
            patch.object(
                snapshot.os, "fsync", side_effect=OSError("fixture interrupted metadata flush")
            ),
            self.assertRaises(OSError),
        ):
            snapshot.save_transaction(
                self.destination,
                self.parent / ".generated-docs-stage-fixture",
                self.parent / ".generated-docs-backup-fixture",
                None,
                "0" * 64,
            )
        self.assertFalse(snapshot.transaction_path(self.destination).exists())
        self.assertFalse(list(self.parent.glob(".generated-docs-stage-write-*")))

    def test_failed_metadata_publish_leaves_previous_complete_receipt_and_no_temporary(self):
        parent = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, parent)
        parent.chmod(0o700)
        target = parent / "receipt.json"
        target.write_bytes(b'{"old":true}\n')
        target.chmod(0o600)
        with (
            patch.object(
                snapshot.os, "replace", side_effect=OSError("fixture interrupted publish")
            ),
            self.assertRaises((OSError, snapshot.Refused)),
        ):
            snapshot.atomic_write(parent, "receipt.json", b'{"new":true}\n')
        self.assertEqual(target.read_bytes(), b'{"old":true}\n')
        self.assertEqual([path.name for path in parent.iterdir()], ["receipt.json"])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "Code/Example"
        self.repo.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", "https://github.com/Simple-With-Us/Example.git")
        (self.repo / "README.md").write_text("# Example\n\nPublished documentation.\n")
        self.git("add", "README.md")
        self.git(
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        self.git("update-ref", "refs/remotes/origin/main", self.git("rev-parse", "HEAD"))
        self.source = self.root / "source"
        snapshot.collector().collect(None, self.source, repo_paths=[self.repo])
        self.parent = self.root / "MacDocs"
        self.parent.mkdir()
        self.destination = self.parent / "Docs"
        self.legacy = self.parent / "legacy.txt"
        self.legacy.write_text("preserve legacy document")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), *args], stderr=subprocess.DEVNULL, text=True, timeout=15
        ).strip()

    def payload(self, before=None):
        stream = io.BytesIO()
        snapshot.write_snapshot(
            self.source, snapshot.validate_generated(self.source), stream, before
        )
        stream.seek(0)
        return stream

    def apply(self):
        before = (
            snapshot.validate_generated(self.destination)["sha256"]
            if self.destination.exists()
            else None
        )
        with snapshot.receiver_lock(self.destination):
            return snapshot.receive(self.destination, self.payload(before))

    def test_real_collection_replicates_identically_and_preserves_legacy(self):
        result = self.apply()
        self.assertEqual(result["state"], "synced")
        self.assertEqual(snapshot.inventory(self.source), snapshot.inventory(self.destination))
        self.assertEqual(self.legacy.read_text(), "preserve legacy document")
        self.assertFalse(snapshot.transaction_path(self.destination).exists())

    def test_edited_or_unknown_generated_content_is_never_overwritten(self):
        self.apply()
        path = self.destination / f"Example/other/{TODAY}-README.md"
        path.write_text("unique edited content")
        with snapshot.receiver_lock(self.destination), self.assertRaises(snapshot.Refused):
            snapshot.receive(self.destination, self.payload())
        self.assertEqual(path.read_text(), "unique edited content")

    def test_receiver_only_immutable_history_blocks_older_authoritative_snapshot(self):
        self.apply()
        (self.repo / "README.md").write_text("# Example\n\nNew published document.\n")
        self.git("add", "README.md")
        self.git(
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "new document",
        )
        self.git("update-ref", "refs/remotes/origin/main", self.git("rev-parse", "HEAD"))
        snapshot.collector().collect(None, self.destination, repo_paths=[self.repo])
        before = snapshot.validate_generated(self.destination)
        with (
            snapshot.receiver_lock(self.destination),
            self.assertRaisesRegex(snapshot.Refused, "immutable-history"),
        ):
            snapshot.receive(self.destination, self.payload(before["sha256"]))
        self.assertEqual(snapshot.inventory(self.destination), before)
        self.assertFalse(list(self.parent.glob(".generated-docs-stage-*")))
        self.assertFalse(snapshot.transaction_path(self.destination).exists())

    def test_v1_receiver_history_accepts_migrated_versions_paths(self):
        self.apply()
        # Simulate a pre-migration (v1) receiver: its immutable history lives in
        # reports/ while the sender now ships the same files under .versions/.
        for repo_dir in self.destination.iterdir():
            versions = repo_dir / ".versions"
            if versions.is_dir():
                reports = repo_dir / "reports"
                reports.mkdir()
                reports.chmod(0o700)
                for entry in versions.iterdir():
                    entry.rename(reports / entry.name)
                versions.rmdir()
        self.apply()
        self.assertEqual(snapshot.inventory(self.source), snapshot.inventory(self.destination))

    def test_symlink_and_traversal_are_refused(self):
        (self.source / "escape").symlink_to(self.legacy)
        with self.assertRaises(snapshot.Refused):
            snapshot.inventory(self.source)
        for value in ("../escape", "/absolute", "dir/../escape", "dir//file", "dir\\file"):
            with self.subTest(value=value), self.assertRaises(snapshot.Refused):
                snapshot.relative(value)

    def test_promotion_failure_restores_old_tree_and_recovery_cleans_transaction(self):
        self.apply()
        before = snapshot.inventory(self.destination)
        rename = os.rename

        def fail_stage(source, destination):
            if Path(source).name.startswith(".generated-docs-stage-"):
                raise PermissionError("fixture promotion failure")
            return rename(source, destination)

        with snapshot.receiver_lock(self.destination):
            with self.assertRaises(PermissionError):
                snapshot.receive(
                    self.destination, self.payload(before["sha256"]), rename=fail_stage
                )
            self.assertEqual(snapshot.inventory(self.destination), before)
            snapshot.recover(self.destination)
        self.assertFalse(snapshot.transaction_path(self.destination).exists())
        self.assertFalse(list(self.parent.glob(".generated-docs-stage-*")))

    def test_crash_after_backup_rename_recovers_exact_previous_tree(self):
        self.apply()
        before = snapshot.inventory(self.destination)

        class Crash(BaseException):
            pass

        def crash(source, destination):
            if Path(source).name.startswith(".generated-docs-stage-"):
                raise Crash()
            return os.rename(source, destination)

        with snapshot.receiver_lock(self.destination):
            with self.assertRaises(Crash):
                snapshot.receive(self.destination, self.payload(before["sha256"]), rename=crash)
            # The normal exception guard restores the old directory even for cancellation.
            self.assertEqual(snapshot.inventory(self.destination), before)
            snapshot.recover(self.destination)

    def test_second_receiver_is_refused_for_lifetime_of_first(self):
        with snapshot.receiver_lock(self.destination), self.assertRaises(snapshot.Refused):
            with snapshot.receiver_lock(self.destination):
                self.fail("second receiver acquired the lock")

    def test_archive_symlink_member_is_refused_without_touching_legacy(self):
        manifest = snapshot.validate_generated(self.source)
        payload = io.BytesIO(snapshot.canonical({"manifest": manifest, "base_sha256": None}))
        payload.seek(0, 2)
        with tarfile.open(fileobj=payload, mode="w|") as archive:
            member = tarfile.TarInfo(next(iter(manifest["files"])))
            member.type = tarfile.SYMTYPE
            member.linkname = str(self.legacy)
            archive.addfile(member)
        payload.seek(0)
        with snapshot.receiver_lock(self.destination), self.assertRaises(snapshot.Refused):
            snapshot.receive(self.destination, payload)
        self.assertFalse(self.destination.exists())
        self.assertEqual(self.legacy.read_text(), "preserve legacy document")

    def test_unknown_file_is_preserved_and_blocks_replacement(self):
        self.apply()
        unknown = self.destination / "unique.txt"
        unknown.write_text("unique")
        unknown.chmod(0o600)
        with snapshot.receiver_lock(self.destination), self.assertRaises(snapshot.Refused):
            snapshot.receive(self.destination, self.payload())
        self.assertEqual(unknown.read_text(), "unique")

    def test_recover_actual_interrupted_rename_window(self):
        self.apply()
        before = snapshot.inventory(self.destination)
        stage = self.parent / ".generated-docs-stage-fixture"
        shutil.copytree(self.source, stage)
        backup = self.parent / ".generated-docs-backup-fixture"
        with snapshot.receiver_lock(self.destination):
            snapshot.save_transaction(
                self.destination, stage, backup, before["sha256"], before["sha256"]
            )
            os.rename(self.destination, backup)
            # This is the on-disk state left when a process is killed between renames.
            self.assertFalse(self.destination.exists())
            snapshot.recover(self.destination)
        self.assertEqual(snapshot.inventory(self.destination), before)
        self.assertFalse(backup.exists())
        self.assertFalse(stage.exists())

    def test_recover_mirrored_transaction_with_relaxed_held_tree(self):
        self.apply()
        note = self._local_note()
        note.chmod(0o644)
        before = snapshot.inventory(self.destination, relaxed=True)
        with self.assertRaises(Exception):
            snapshot.validate_generated(self.destination)
        stage = self.parent / ".generated-docs-stage-fixture"
        shutil.copytree(self.destination, stage)
        (stage / "private" / "note.md").chmod(0o600)
        after = snapshot.inventory(stage)
        backup = self.parent / ".generated-docs-backup-fixture"
        with snapshot.receiver_lock(self.destination):
            snapshot.save_transaction(
                self.destination, stage, backup, before["sha256"], after["sha256"]
            )
            os.rename(self.destination, backup)
            self.assertFalse(self.destination.exists())
            snapshot.recover(self.destination)
        self.assertEqual(snapshot.inventory(self.destination, relaxed=True), before)
        self.assertEqual(note.read_bytes(), b"stays on this machine")
        self.assertFalse(backup.exists())
        self.assertFalse(stage.exists())
        self.assertFalse(snapshot.transaction_path(self.destination).exists())

    def test_recover_reads_only_the_before_tree_relaxed(self):
        self.apply()
        note = self._local_note()
        note.chmod(0o644)
        loose = snapshot.inventory(self.destination, relaxed=True)
        stage = self.parent / ".generated-docs-stage-fixture"
        shutil.copytree(self.destination, stage)
        backup = self.parent / ".generated-docs-backup-fixture"
        with snapshot.receiver_lock(self.destination):
            # The recorded "after" tree is this loose tree, which receive would
            # never have promoted (it hashes the stage strictly).
            snapshot.save_transaction(self.destination, stage, backup, "0" * 64, loose["sha256"])
            with self.assertRaises(snapshot.Refused):
                snapshot.recover(self.destination)
        self.assertTrue(snapshot.transaction_path(self.destination).exists())
        self.assertEqual(note.read_bytes(), b"stays on this machine")

    def test_recover_checks_promoted_root_strictly_when_hashes_match(self):
        self.apply()
        note = self._local_note()
        note.chmod(0o644)
        loose = snapshot.inventory(self.destination, relaxed=True)
        stage = self.parent / ".generated-docs-stage-fixture"
        shutil.copytree(self.destination, stage)
        (stage / "private" / "note.md").chmod(0o600)
        backup = self.parent / ".generated-docs-backup-fixture"
        shutil.copytree(self.destination, backup)
        self.assertEqual(snapshot.inventory(stage)["sha256"], loose["sha256"])
        with snapshot.receiver_lock(self.destination):
            # Before and after share one content hash and a backup exists, so the
            # root is the promoted tree.  It is loose, so it was edited.
            snapshot.save_transaction(
                self.destination, stage, backup, loose["sha256"], loose["sha256"]
            )
            with self.assertRaises(snapshot.Refused):
                snapshot.recover(self.destination)
        self.assertTrue(snapshot.transaction_path(self.destination).exists())
        self.assertTrue(backup.exists())

    def test_collector_lock_spans_snapshot_transfer(self):
        from fleet_docs import pipeline

        def transfer(root, desired, configuration, **_kwargs):
            with self.assertRaises(snapshot.collector().CollectionError):
                snapshot.collector().collect(None, root, repo_paths=[self.repo])
            return {"state": "current", "sha256": desired["sha256"]}

        result = pipeline.refresh(
            self.root / "Code",
            self.root / "state",
            {"peer": "mac", "private_docs": [], "remote_sources": []},
            transfer=transfer,
            adopt=lambda *a, **k: (None, None, {}, {}),
        )
        self.assertEqual(result["state"], "current")

    def test_directory_symlink_swap_before_anchor_is_refused(self):
        documents = self.source / "Example/other"
        foreign = self.root / "foreign"
        foreign.mkdir(mode=0o700)
        (foreign / f"{TODAY}-README.md").write_text("foreign fixture must not be read")
        (foreign / f"{TODAY}-README.md").chmod(0o600)
        original = os.open
        swapped = False

        def swap(path, flags, *args, **kwargs):
            nonlocal swapped
            if path == "other" and "dir_fd" in kwargs and not swapped:
                swapped = True
                documents.rename(documents.with_name("original-documents"))
                documents.symlink_to(foreign, target_is_directory=True)
            return original(path, flags, *args, **kwargs)

        with (
            patch.object(snapshot.os, "open", side_effect=swap),
            self.assertRaises(snapshot.Refused),
        ):
            snapshot.read_file(documents / f"{TODAY}-README.md")
        self.assertTrue(swapped)

    def test_swap_after_directory_anchor_reads_pinned_original_only(self):
        documents = self.source / "Example/other"
        expected = snapshot.read_file(documents / f"{TODAY}-README.md")
        foreign = self.root / "foreign"
        foreign.mkdir(mode=0o700)
        (foreign / f"{TODAY}-README.md").write_text("foreign fixture must not be read")
        (foreign / f"{TODAY}-README.md").chmod(0o600)
        original = os.open
        swapped = False

        def swap(path, flags, *args, **kwargs):
            nonlocal swapped
            if path == f"{TODAY}-README.md" and "dir_fd" in kwargs and not swapped:
                swapped = True
                documents.rename(documents.with_name("original-documents"))
                documents.symlink_to(foreign, target_is_directory=True)
            return original(path, flags, *args, **kwargs)

        with patch.object(snapshot.os, "open", side_effect=swap):
            self.assertEqual(snapshot.read_file(documents / f"{TODAY}-README.md"), expected)
        self.assertTrue(swapped)

    def test_deep_new_paths_get_private_components(self):
        stage = self.root / "deep-stage"
        stage.mkdir(mode=0o700)
        fd = snapshot.create_file(stage, "one/two/three/value.txt")
        os.close(fd)
        for path in (stage / "one", stage / "one/two", stage / "one/two/three"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)

    def test_journal_and_namespace_changes_have_directory_fsync_barriers(self):
        self.apply()
        before = snapshot.inventory(self.destination)
        events = []
        original = snapshot.fsync_directory

        def sync(path):
            events.append("parent-fsync" if path == self.parent else "stage-fsync")
            original(path)

        def rename(source, destination):
            events.append("rename")
            return os.rename(source, destination)

        with (
            snapshot.receiver_lock(self.destination),
            patch.object(snapshot, "fsync_directory", side_effect=sync),
        ):
            snapshot.receive(self.destination, self.payload(before["sha256"]), rename=rename)
        renames = [index for index, value in enumerate(events) if value == "rename"]
        self.assertEqual(len(renames), 2)
        self.assertTrue(
            all(
                events[index - 1] == "parent-fsync" and events[index + 1] == "parent-fsync"
                for index in renames
            )
        )
        self.assertEqual(events[-1], "parent-fsync")

    def test_deep_archive_member_path_exceeding_max_depth_is_refused(self):
        too_deep = "/".join(["part"] * (snapshot.MAX_PATH_DEPTH + 1))
        with self.assertRaisesRegex(snapshot.Refused, "unsafe-snapshot-path"):
            snapshot.relative(too_deep)

    def test_anchored_propagates_caller_io_error(self):
        target = self.root / "caller.txt"
        target.write_text("fixture")
        target.chmod(0o600)
        with self.assertRaises(OSError) as raised, snapshot.anchored(target):
            raise OSError(errno.ENOSPC, "No space left on device")
        self.assertEqual(raised.exception.errno, errno.ENOSPC)

    def test_validate_generated_retains_collector_skipped_directories(self):
        private_dir = self.source / "private"
        private_dir.mkdir(mode=0o700)
        private_note = private_dir / "note.md"
        private_note.write_text("private fixture")
        private_note.chmod(0o600)
        unmanifested = self.source / "Unmanifested"
        unmanifested.mkdir(mode=0o700)
        unmanifested_file = unmanifested / "draft.md"
        unmanifested_file.write_text("draft fixture")
        unmanifested_file.chmod(0o600)
        desired = snapshot.validate_generated(self.source)
        self.assertIn("private/note.md", desired["files"])
        self.assertIn("Unmanifested/draft.md", desired["files"])

    def test_receiver_lock_creates_missing_docs_parent_safely(self):
        code_dir = self.root / "FreshCode"
        code_dir.mkdir(mode=0o700)
        docs = code_dir / "Docs"
        with snapshot.receiver_lock(docs):
            # The lock guards the parent; the Docs root itself is created on write.
            self.assertTrue((code_dir / ".generated-docs-sync.lock").is_file())

    def test_stale_receiver_lock_inside_docs_root_is_ignored(self):
        self.apply()
        docs = self.parent / "Docs"
        # Pre-v2 receivers kept their lock at Docs/.generated-docs-sync.lock.
        stale = docs / ".generated-docs-sync.lock"
        stale.write_text("")
        stale.chmod(0o600)
        self.assertEqual(self.apply()["state"], "synced")
        self.assertEqual(snapshot.inventory(self.source), snapshot.inventory(self.destination))

    def mirror_send(self, mirror):
        desired = snapshot.validate_generated(self.source)
        classification = snapshot.classify_library(self.destination)
        stream = io.BytesIO()
        snapshot.write_snapshot(
            self.source, desired, stream, classification["base_sha256"], mirror=mirror
        )
        stream.seek(0)
        with snapshot.receiver_lock(self.destination):
            return snapshot.receive(self.destination, stream)

    @staticmethod
    def mirror_record(path):
        data = path.read_bytes()
        return {
            "sha256": snapshot.hashlib.sha256(data).hexdigest(),
            "size": len(data),
        }

    def test_mirror_receive_adopts_added_file(self):
        self.apply()
        dropped = self.destination / "Dropped" / "note.md"
        dropped.parent.mkdir()
        dropped.write_text("dropped on the mac")
        self.repo.joinpath("notes.md").write_text("dropped on the mac")
        self.git("add", "notes.md")
        self.git(
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "adopt dropped note",
        )
        self.git("update-ref", "refs/remotes/origin/main", self.git("rev-parse", "HEAD"))
        snapshot.collector().collect(None, self.source, repo_paths=[self.repo])
        result = self.mirror_send({"added": {"Dropped/note.md": self.mirror_record(dropped)}})
        self.assertEqual(result["state"], "synced")
        adopted = list(self.destination.glob(f"Example/other/{TODAY}-notes.md"))
        self.assertEqual(len(adopted), 1)
        self.assertEqual(adopted[0].read_text(), "dropped on the mac")
        self.assertFalse((self.destination / "Dropped").exists())

    def test_mirror_receive_keeps_edited_generated_document(self):
        self.apply()
        generated = self.destination / f"Example/other/{TODAY}-README.md"
        generated.write_text("edited on the mac")
        self.repo.joinpath("README.md").write_text("edited on the mac")
        self.git("add", "README.md")
        self.git(
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "adopt edit",
        )
        self.git("update-ref", "refs/remotes/origin/main", self.git("rev-parse", "HEAD"))
        snapshot.collector().collect(None, self.source, repo_paths=[self.repo])
        result = self.mirror_send(
            {"changed": {f"Example/other/{TODAY}-README.md": self.mirror_record(generated)}}
        )
        self.assertEqual(result["state"], "synced")
        self.assertEqual(
            (self.destination / f"Example/other/{TODAY}-README.md").read_text(),
            "edited on the mac",
        )

    def test_mirror_receive_restores_when_delete_not_accepted(self):
        self.apply()
        doomed = f"Example/other/{TODAY}-README.md"
        (self.destination / doomed).unlink()
        result = self.mirror_send({"missing": [doomed]})
        self.assertEqual(result["state"], "synced")
        self.assertTrue((self.destination / doomed).exists())

    def test_mirror_receive_preserves_held_files(self):
        self.apply()
        held = self.destination / "Dropped" / "note.md"
        held.parent.mkdir()
        held.write_text("cannot be filed yet")
        record = self.mirror_record(held)
        result = self.mirror_send(
            {"added": {"Dropped/note.md": record}, "preserve": {"Dropped/note.md": record}}
        )
        self.assertEqual(result["state"], "synced")
        self.assertEqual(result["preserved"], 1)
        self.assertEqual(
            (self.destination / "Dropped" / "note.md").read_text(), "cannot be filed yet"
        )

    def test_mirror_receive_refuses_unaccounted_added_content(self):
        self.apply()
        dropped = self.destination / "Dropped" / "note.md"
        dropped.parent.mkdir()
        dropped.write_text("dropped on the mac")
        with self.assertRaisesRegex(snapshot.Refused, "mirror-adoption-unaccounted"):
            self.mirror_send({"added": {"Dropped/note.md": self.mirror_record(dropped)}})
        self.assertEqual(dropped.read_text(), "dropped on the mac")

    def test_mirror_receive_refuses_undeclared_drift(self):
        self.apply()
        dropped = self.destination / "Dropped" / "note.md"
        dropped.parent.mkdir()
        dropped.write_text("dropped on the mac")
        with self.assertRaisesRegex(snapshot.Refused, "destination-changed"):
            self.mirror_send({})
        self.assertEqual(dropped.read_text(), "dropped on the mac")

    def test_emit_classifies_drift_and_marks_first_emit(self):
        self.apply()
        dropped = self.destination / "Dropped" / "note.md"
        dropped.parent.mkdir()
        dropped.write_text("dropped on the mac")
        generated = self.destination / f"Example/other/{TODAY}-README.md"
        generated.write_text("edited on the mac")
        stream = io.BytesIO()
        with snapshot.receiver_lock(self.destination):
            snapshot.build_emit(self.destination, stream)
        stream.seek(0)
        header = snapshot.json.loads(stream.readline())
        self.assertTrue(header["first_emit"])
        self.assertEqual(header["added"]["Dropped/note.md"]["size"], len("dropped on the mac"))
        self.assertIn(f"Example/other/{TODAY}-README.md", header["changed"])
        self.assertEqual(header["missing"], [])
        with tarfile.open(fileobj=stream, mode="r|") as archive:
            names = sorted(member.name for member in archive)
        self.assertEqual(names, ["Dropped/note.md", f"Example/other/{TODAY}-README.md"])
        self.assertTrue(snapshot.emit_state_path(self.destination).exists())
        stream = io.BytesIO()
        with snapshot.receiver_lock(self.destination):
            snapshot.build_emit(self.destination, stream)
        stream.seek(0)
        header = snapshot.json.loads(stream.readline())
        self.assertFalse(header["first_emit"])

    def test_emit_carries_the_expected_hash_for_edits_and_deletes(self):
        self.apply()
        generated = self.destination / f"Example/other/{TODAY}-README.md"
        original_hash = snapshot.hashlib.sha256(generated.read_bytes()).hexdigest()
        generated.write_text("edited on the mac")
        stream = io.BytesIO()
        with snapshot.receiver_lock(self.destination):
            snapshot.build_emit(self.destination, stream)
        stream.seek(0)
        header = snapshot.json.loads(stream.readline())
        self.assertEqual(header["expected"], {f"Example/other/{TODAY}-README.md": original_hash})
        generated.unlink()
        stream = io.BytesIO()
        with snapshot.receiver_lock(self.destination):
            snapshot.build_emit(self.destination, stream)
        stream.seek(0)
        header = snapshot.json.loads(stream.readline())
        self.assertEqual(header["missing"], [f"Example/other/{TODAY}-README.md"])
        self.assertEqual(header["expected"], {f"Example/other/{TODAY}-README.md": original_hash})

    def test_sync_view_drops_local_only_folders_and_stays_a_valid_manifest(self):
        private_dir = self.source / "private"
        private_dir.mkdir(mode=0o700)
        note = private_dir / "mac-only.md"
        note.write_text("never uploaded")
        note.chmod(0o600)
        full = snapshot.validate_generated(self.source)
        self.assertIn("private/mac-only.md", full["files"])
        view = snapshot.sync_view(full)
        self.assertNotIn("private/mac-only.md", view["files"])
        self.assertTrue(snapshot.is_local_only("Private/x.md"))
        self.assertFalse(snapshot.is_local_only("Example/private.md"))
        snapshot.validate_manifest(view)
        stream = io.BytesIO()
        snapshot.write_snapshot(self.source, view, stream, None)
        stream.seek(0)
        with snapshot.receiver_lock(self.destination):
            self.assertEqual(snapshot.receive(self.destination, stream)["state"], "synced")
        self.assertFalse((self.destination / "private").exists())

    def _local_note(self, text="stays on this machine"):
        private_dir = self.destination / "private"
        private_dir.mkdir(mode=0o700, exist_ok=True)
        note = private_dir / "note.md"
        note.write_text(text)
        note.chmod(0o600)
        return note

    def test_emit_never_lists_or_carries_local_only_folders(self):
        self.apply()
        self._local_note()
        dropped = self.destination / "Dropped" / "note.md"
        dropped.parent.mkdir()
        dropped.write_text("dropped on the mac")
        stream = io.BytesIO()
        with snapshot.receiver_lock(self.destination):
            snapshot.build_emit(self.destination, stream)
        stream.seek(0)
        header = snapshot.json.loads(stream.readline())
        self.assertEqual(sorted(header["added"]), ["Dropped/note.md"])
        everything = snapshot.json.dumps(header)
        self.assertNotIn("private", everything)
        with tarfile.open(fileobj=stream, mode="r|") as archive:
            names = sorted(member.name for member in archive)
        self.assertEqual(names, ["Dropped/note.md"])

    def test_mirror_receive_keeps_the_local_only_folder_byte_for_byte(self):
        self.apply()
        note = self._local_note("never uploaded, never deleted")
        before = note.read_bytes()
        result = self.mirror_send({})
        self.assertEqual(result["state"], "synced")
        self.assertEqual(note.read_bytes(), before)
        self.assertEqual(stat_mode(note), 0o600)
        self.assertEqual(result["preserved"], 0)

    def test_plain_receive_keeps_the_local_only_folder(self):
        self.apply()
        note = self._local_note()
        before = note.read_bytes()
        self.assertEqual(self.apply()["state"], "synced")
        self.assertEqual(note.read_bytes(), before)
        self.assertFalse(snapshot.transaction_path(self.destination).exists())

    def test_receive_rejects_local_only_entries_from_a_peer_that_ignores_the_scope(self):
        self.apply()
        note = self._local_note("must stay exactly as it is")
        before = note.read_bytes()
        incoming = self.source / "private"
        incoming.mkdir(mode=0o700)
        theirs = incoming / "note.md"
        theirs.write_text("from a peer that ignores the scope")
        theirs.chmod(0o600)
        full = snapshot.validate_generated(self.source)
        self.assertIn("private/note.md", full["files"])
        stream = io.BytesIO()
        snapshot.write_snapshot(
            self.source, full, stream, snapshot.validate_generated(self.destination)["sha256"]
        )
        stream.seek(0)
        with snapshot.receiver_lock(self.destination):
            with self.assertRaisesRegex(Exception, "local-only-in-snapshot"):
                snapshot.receive(self.destination, stream)
        self.assertEqual(note.read_bytes(), before)
        self.assertEqual(stat_mode(note), 0o600)
        self.assertFalse(snapshot.transaction_path(self.destination).exists())
        self.assertEqual(
            sorted(
                p.name
                for p in self.destination.parent.iterdir()
                if p.name.startswith(".generated-docs-stage")
            ),
            [],
        )

    def test_mirror_receive_rejects_local_only_names_in_the_declaration(self):
        self.apply()
        note = self._local_note("kept")
        before = note.read_bytes()
        record = self.mirror_record(note)
        mirror = {
            "added": {"private/note.md": record},
            "changed": {},
            "missing": [],
            "preserve": {},
        }
        with self.assertRaisesRegex(Exception, "local-only-in-mirror"):
            self.mirror_send(mirror)
        self.assertEqual(note.read_bytes(), before)

    def test_emit_defers_content_beyond_the_byte_cap(self):
        self.apply()
        dropped = self.destination / "Dropped" / "big.md"
        dropped.parent.mkdir()
        dropped.write_text("x" * 1024)
        with patch.object(snapshot, "EMIT_MAX_BYTES", 10):
            stream = io.BytesIO()
            with snapshot.receiver_lock(self.destination):
                snapshot.build_emit(self.destination, stream)
        stream.seek(0)
        header = snapshot.json.loads(stream.readline())
        self.assertEqual(header["carried"], [])
        self.assertEqual(header["deferred"]["Dropped/big.md"]["size"], 1024)

    def test_receiver_lock_refuses_other_root_names(self):
        bad = self.parent / "NotDocs"
        with self.assertRaisesRegex(snapshot.Refused, "unsafe-docs-root"):
            with snapshot.receiver_lock(bad):
                pass

    def test_legacy_generated_root_is_adopted_into_docs_root(self):
        self.apply()
        docs = self.parent / "Docs"
        # Rebuild the pre-v2 shape: the library inside a Generated/ bucket.
        legacy_root = self.root / "legacy-holder" / "Docs"
        legacy_root.mkdir(parents=True)
        shutil.copytree(docs, legacy_root / "Generated")
        for entry in list(docs.iterdir()):
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        (legacy_root / "Generated").rename(docs / "Generated")
        self.assertTrue((docs / "Generated").is_dir())
        with snapshot.receiver_lock(docs):
            snapshot.recover(docs)
        self.assertFalse((docs / "Generated").exists())
        self.assertEqual(snapshot.inventory(self.source), snapshot.inventory(docs))
        # A normal receive keeps working on the adopted root.
        self.apply()
        self.assertEqual(snapshot.inventory(self.source), snapshot.inventory(self.destination))

    def test_legacy_generated_root_adoption_preserves_unrelated_siblings(self):
        self.apply()
        docs = self.parent / "Docs"
        legacy = self.root / "legacy-holder2" / "Docs"
        legacy.mkdir(parents=True)
        legacy.chmod(0o700)
        shutil.copytree(docs, legacy / "Generated")
        (legacy / "notes.txt").write_text("keep me")
        (legacy / "notes.txt").chmod(0o600)
        with snapshot.receiver_lock(legacy):
            snapshot.recover(legacy)
        self.assertFalse((legacy / "Generated").exists())
        self.assertEqual((legacy / "notes.txt").read_text(), "keep me")
        source_files = snapshot.inventory(self.source)["files"]
        legacy_files = snapshot.inventory(legacy)["files"]
        self.assertTrue(all(legacy_files.get(name) == rec for name, rec in source_files.items()))
        self.assertIn("notes.txt", legacy_files)
        # The unknown sibling keeps receive() failing closed until the pull
        # stage adopts it: validation refuses rather than replacing the root.
        with self.assertRaises(snapshot.Refused):
            snapshot.validate_generated(legacy)

    def test_legacy_generated_root_collision_is_refused_without_moving(self):
        self.apply()
        docs = self.parent / "Docs"
        legacy = self.root / "legacy-holder3" / "Docs"
        legacy.mkdir(parents=True)
        shutil.copytree(docs, legacy / "Generated")
        first_repo = next(path for path in sorted(docs.iterdir()) if path.is_dir())
        (legacy / first_repo.name).mkdir()
        with self.assertRaisesRegex(snapshot.Refused, "legacy-generated-collision"):
            with snapshot.receiver_lock(legacy):
                snapshot.recover(legacy)
        self.assertTrue((legacy / "Generated").is_dir())

    def test_parse_bounded_json_rejects_excessive_depth_and_nodes(self):
        nested = "[" * (snapshot.MAX_JSON_DEPTH + 1) + "]" * (snapshot.MAX_JSON_DEPTH + 1)
        with self.assertRaisesRegex(snapshot.Refused, "invalid-json"):
            snapshot.parse_bounded_json(nested)
        wide = "[" + ",".join(["0"] * 20) + "]"
        with self.assertRaisesRegex(snapshot.Refused, "invalid-json"):
            snapshot.parse_bounded_json(wide, max_nodes=10)


if __name__ == "__main__":
    unittest.main()
