from __future__ import annotations

import datetime
import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

TODAY = datetime.date.today().isoformat()

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "collect-repo-documents.py"
SPEC = importlib.util.spec_from_file_location("collect_repo_documents", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
collector = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = collector
SPEC.loader.exec_module(collector)


def git(path: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return result.stdout.strip()


class RepositoryFixture:
    def __init__(
        self, code_root: Path, folder: str, repo_name: str, owner: str = "fixture-owner"
    ) -> None:
        self.path = code_root / folder
        self.path.mkdir(parents=True)
        git(self.path, "init", "--quiet", "--initial-branch=main")
        git(self.path, "config", "user.name", "Fixture")
        git(self.path, "config", "user.email", "fixture@example.invalid")
        git(self.path, "remote", "add", "origin", f"https://github.com/{owner}/{repo_name}.git")

    def write(self, relative: str, content: str | bytes) -> None:
        target = self.path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))

    def commit_published(self) -> str:
        git(self.path, "add", "--all")
        git(self.path, "commit", "--quiet", "-m", "fixture published")
        commit = git(self.path, "rev-parse", "HEAD")
        git(self.path, "update-ref", "refs/remotes/origin/main", commit)
        git(self.path, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        return commit


class CollectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(dir=ROOT, prefix=".collect-docs-test-")
        self.base = Path(self.temp.name)
        self.code = self.base / "Code"
        self.code.mkdir()
        self.output = self.code / "Docs"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def make_repo(
        self, folder: str = "ExampleRepo", name: str = "ExampleRepo", owner: str = "fixture-owner"
    ) -> RepositoryFixture:
        return RepositoryFixture(self.code, folder, name, owner)

    def test_plural_backup_and_archive_names_are_scratch_paths(self) -> None:
        for name in (
            "backups",
            "backups-2026",
            "backups_2026",
            "archives",
            "archives-2026",
            "archives_2026",
        ):
            with self.subTest(name=name):
                self.assertTrue(collector.repo_catalog.is_scratch_dir_name(name))
                self.assertTrue(collector.repo_catalog.is_scratch_path(f"docs/{name}/guide.md"))
                self.assertFalse(collector._is_human_document(f"docs/{name}/guide.md"))
                self.assertFalse(
                    collector.repo_catalog.is_linkable_evidence(f"docs/{name}/proof.csv")
                )

        scratch_repo = self.make_repo(folder="backups_2026", name="ExampleRepo")
        self.assertIsNone(collector._repo_info(scratch_repo.path))

    def test_collection_uses_published_default_ref_and_only_tracked_human_docs(self) -> None:
        repo = self.make_repo()
        repo.write("README.md", "# Published README\n")
        repo.write(
            "docs/guide.md",
            "Published docs.\n\n[runbook](runbooks/on-call.md) [chart](assets/chart.png) [escape](../../outside.md) [private](private/evidence.jsonl) [malformed](http://[broken)\n",
        )
        repo.write("docs/runbooks/on-call.md", "Operational runbook.\n")
        repo.write("docs/assets/chart.png", b"png fixture")
        repo.write("docs/rollouts/rollout.txt", "Rollout report.\n")
        repo.write("docs/reports/evidence.jsonl", '{"result":"verified"}\n')
        repo.write(
            "docs/reports/receipt.md", "[evidence](evidence.jsonl) [missing](missing.jsonl)\n"
        )
        repo.write("docs/.secrets/internal.md", "must not copy")
        repo.write(".env.production", "must not copy")
        repo.write("src/README.md", "not a root README or docs path")
        repo.write("docs/private/owner.md", "must remain private")
        repo.write("docs/private-audits/internal.md", "must remain private")
        repo.write("REVIEW.md", "Root-level review note")
        repo.write("docs/linked.md", "symlink target")
        (repo.path / "docs" / "link.md").symlink_to("linked.md")
        published = repo.commit_published()

        # Local feature commit and dirty/untracked content must not enter the collection.
        repo.write("docs/guide.md", "feature branch content")
        git(repo.path, "add", "docs/guide.md")
        git(repo.path, "commit", "--quiet", "-m", "unpublished feature")
        repo.write("docs/untracked.md", "untracked content")

        ops = collector.collect(self.code, self.output, check_only=False)
        mirror = self.output / "ExampleRepo"
        self.assertTrue(any(".versions/" in op for op in ops))
        self.assertEqual(
            (mirror / f"guides/{TODAY}-guide.md").read_text(),
            "Published docs.\n\n[runbook](runbooks/on-call.md) [chart](assets/chart.png) [escape](../../outside.md) [private](private/evidence.jsonl) [malformed](http://[broken)\n",
        )
        self.assertEqual(
            (mirror / f"runbooks/{TODAY}-on-call.md").read_text(), "Operational runbook.\n"
        )
        self.assertEqual((mirror / f"other/{TODAY}-chart.png").read_bytes(), b"png fixture")
        self.assertEqual(
            (mirror / f"reports/{TODAY}-evidence.jsonl").read_text(),
            '{"result":"verified"}\n',
        )
        self.assertFalse((mirror / f"other/{TODAY}-link.md").exists())
        self.assertFalse((mirror / f"other/{TODAY}-internal.md").exists())
        self.assertFalse((mirror / f"other/{TODAY}-.env.production").exists())
        self.assertEqual((mirror / f"other/{TODAY}-README.md").read_text(), "# Published README\n")
        src_readme_key = (
            f"other/{TODAY}-README-"
            + hashlib.sha256(b"src/README.md").hexdigest()[:8]
            + ".md"
        )
        self.assertEqual((mirror / src_readme_key).read_text(), "not a root README or docs path")
        self.assertFalse((mirror / f"other/{TODAY}-owner.md").exists())
        self.assertFalse((mirror / f"audits/{TODAY}-internal.md").exists())
        self.assertEqual((mirror / f"reviews/{TODAY}-REVIEW.md").read_text(), "Root-level review note")
        self.assertFalse((mirror / f"other/{TODAY}-untracked.md").exists())

        manifest = json.loads((mirror / "manifest.json").read_text())
        self.assertEqual(manifest["source_ref"], "origin/main")
        self.assertEqual(manifest["source_commit"], published)
        self.assertEqual(manifest["files"][f"guides/{TODAY}-guide.md"]["source_commit"], published)
        version_key = collector._manifest_version_key(manifest)
        self.assertTrue((mirror / ".versions" / version_key / "README.md").is_file())
        self.assertEqual(manifest["collection_policy_id"], "human-docs-v3")
        self.assertTrue((mirror / "catalog.json").is_file())
        self.assertIn(
            {"source_path": "docs/reports/receipt.md", "target_path": "docs/reports/missing.jsonl"},
            manifest["missing_local_links"],
        )
        self.assertFalse(
            any("private" in item["target_path"] for item in manifest["missing_local_links"])
        )
        self.assertIn("Missing linked files", (mirror / "README.md").read_text())
        index = (self.output / "README.md").read_text()
        self.assertIn("ExampleRepo/README.md", index)
        self.assertNotIn("private", index)

    def test_duplicate_checkout_prefers_exact_repo_folder_and_ambiguous_names_are_skipped(
        self,
    ) -> None:
        alias = self.make_repo(folder="work-copy", name="ExactRepo")
        alias.write("README.md", "alias")
        alias.commit_published()
        exact = self.make_repo(folder="ExactRepo", name="ExactRepo")
        exact.write("README.md", "exact")
        exact.commit_published()
        collision = self.make_repo(
            folder="DifferentOwnerCopy", name="Collision", owner="other-owner"
        )
        collision.write("README.md", "one")
        collision.commit_published()
        other_collision = self.make_repo(
            folder="AnotherCollision", name="Collision", owner="another-owner"
        )
        other_collision.write("README.md", "two")
        other_collision.commit_published()

        selected, skipped = collector.discover_repositories(self.code)
        self.assertEqual([repo.name for repo in selected], ["ExactRepo"])
        self.assertEqual(selected[0].path.name, "ExactRepo")
        self.assertIn("work-copy", skipped)
        self.assertIn("DifferentOwnerCopy", skipped)
        self.assertIn("AnotherCollision", skipped)

    def test_owner_transition_uses_previous_owner_for_guards_and_preserves_history(self) -> None:
        repo = self.make_repo(owner="old-owner")
        repo.write("README.md", "Old owner source.\n")
        repo.write("docs/guide.md", "First published revision.\n")
        old_commit = repo.commit_published()
        collector.collect(self.code, self.output)

        mirror = self.output / "ExampleRepo"
        old_manifest_bytes = (mirror / "manifest.json").read_bytes()
        old_manifest = json.loads(old_manifest_bytes)
        old_version_key = collector._manifest_version_key(old_manifest)
        old_report = mirror / ".versions" / old_version_key
        old_versioned_manifest_bytes = (old_report / "manifest.json").read_bytes()
        old_versioned_readme_bytes = (old_report / "README.md").read_bytes()
        old_catalog_bytes = (mirror / "catalog.json").read_bytes()
        old_versioned_catalog_bytes = (old_report / "catalog.json").read_bytes()
        old_repo_readme_bytes = (mirror / "README.md").read_bytes()

        git(
            repo.path,
            "remote",
            "set-url",
            "origin",
            "https://github.com/new-owner/ExampleRepo.git",
        )
        repo.write("README.md", "New owner source.\n")
        repo.write("docs/guide.md", "Second published revision.\n")
        new_commit = repo.commit_published()
        self.assertNotEqual(old_commit, new_commit)

        plan = collector.collect(self.code, self.output, check_only=True)
        self.assertTrue(any("ExampleRepo/README.md" in operation for operation in plan))
        self.assertEqual((mirror / "manifest.json").read_bytes(), old_manifest_bytes)
        self.assertEqual((mirror / "README.md").read_bytes(), old_repo_readme_bytes)
        self.assertEqual((mirror / "catalog.json").read_bytes(), old_catalog_bytes)
        self.assertEqual((old_report / "manifest.json").read_bytes(), old_versioned_manifest_bytes)
        self.assertEqual((old_report / "README.md").read_bytes(), old_versioned_readme_bytes)
        self.assertEqual((old_report / "catalog.json").read_bytes(), old_versioned_catalog_bytes)

        collector.collect(self.code, self.output)
        new_manifest = json.loads((mirror / "manifest.json").read_bytes())
        self.assertEqual(new_manifest["owner_repo"], "new-owner/ExampleRepo")
        self.assertEqual(new_manifest["source_commit"], new_commit)
        self.assertIn("new-owner/ExampleRepo", (mirror / "README.md").read_text())
        self.assertEqual((old_report / "manifest.json").read_bytes(), old_versioned_manifest_bytes)
        self.assertEqual((old_report / "README.md").read_bytes(), old_versioned_readme_bytes)
        self.assertEqual((old_report / "catalog.json").read_bytes(), old_versioned_catalog_bytes)

        self.assertEqual(collector.collect(self.code, self.output, check_only=True), [])
        self.assertEqual(collector.collect(self.code, self.output), [])

        (mirror / "README.md").write_bytes(b"tampered generated README\n")
        with self.assertRaisesRegex(
            collector.CollectionError,
            "An existing generated repository README was changed or deleted",
        ):
            collector.collect(self.code, self.output, check_only=True)

    def test_same_commit_owner_transition_gets_exact_identity_version_key(self) -> None:
        repo = self.make_repo(owner="old-owner")
        repo.write("README.md", "Stable source.\n")
        repo.write("docs/guide.md", "Stable guide.\n")
        source_commit = repo.commit_published()
        collector.collect(self.code, self.output)

        mirror = self.output / "ExampleRepo"
        old_manifest = json.loads((mirror / "manifest.json").read_bytes())
        old_key = collector._manifest_version_key(old_manifest)
        old_immutable = {
            relative: (mirror / relative).read_bytes()
            for relative in (
                f".versions/{old_key}/manifest.json",
                f".versions/{old_key}/README.md",
                f".versions/{old_key}/catalog.json",
            )
        }
        old_catalog = (mirror / "catalog.json").read_bytes()
        old_readme = (mirror / "README.md").read_bytes()

        new_owner_repo = "new-owner/ExampleRepo"
        git(
            repo.path,
            "remote",
            "set-url",
            "origin",
            "https://github.com/new-owner/ExampleRepo.git",
        )
        plan = collector.collect(self.code, self.output, check_only=True)
        self.assertTrue(any("ExampleRepo/README.md" in operation for operation in plan))
        self.assertEqual((mirror / "README.md").read_bytes(), old_readme)
        self.assertEqual((mirror / "catalog.json").read_bytes(), old_catalog)
        for relative, content in old_immutable.items():
            self.assertEqual((mirror / relative).read_bytes(), content)

        collector.collect(self.code, self.output)
        current = json.loads((mirror / "manifest.json").read_bytes())
        self.assertEqual(current["source_commit"], source_commit)
        self.assertEqual(current["owner_repo"], new_owner_repo)
        self.assertEqual(current["collection_identity_version"], 1)
        new_key = collector._manifest_version_key(current)
        expected_hash = hashlib.sha256(new_owner_repo.encode("utf-8")).hexdigest()[:12]
        self.assertTrue(new_key.endswith(f"-identity-{expected_hash}"))
        self.assertNotEqual(new_key, old_key)
        case_variant = {
            **current,
            "owner_repo": "NEW-OWNER/ExampleRepo",
        }
        self.assertNotEqual(new_key, collector._manifest_version_key(case_variant))
        self.assertEqual(current["catalog_version_path"], f".versions/{new_key}/catalog.json")
        for relative, content in old_immutable.items():
            self.assertEqual((mirror / relative).read_bytes(), content)

        self.assertEqual(collector.collect(self.code, self.output, check_only=True), [])
        self.assertEqual(collector.collect(self.code, self.output), [])

        for invalid in (None, True, 0, 2, "1"):
            with (
                self.subTest(identity_version=invalid),
                self.assertRaisesRegex(
                    collector.CollectionError, "unsupported collection identity version"
                ),
            ):
                collector._manifest_version_key({**current, "collection_identity_version": invalid})

        (mirror / "README.md").write_bytes(b"tampered generated README\n")
        with self.assertRaisesRegex(
            collector.CollectionError,
            "An existing generated repository README was changed or deleted",
        ):
            collector.collect(self.code, self.output, check_only=True)

    def test_check_is_read_only_and_second_collection_is_idempotent(self) -> None:
        repo = self.make_repo()
        repo.write("README.md", "# Example\n")
        repo.write("docs/reports/report.md", "Report\n")
        repo.commit_published()
        preview = self.base / "preview"

        planned = collector.collect(self.code, self.output, check_only=True)
        preview_plan = collector.preview_report_indexes(
            [collector._repo_info(repo.path)], preview, check_only=True
        )
        self.assertTrue(planned)
        self.assertTrue(preview_plan)
        self.assertFalse(self.output.exists())
        self.assertFalse(preview.exists())

        self.output.mkdir(mode=0o700)
        self.output.chmod(0o700)
        collector.collect(self.code, self.output, check_only=True)
        self.assertFalse((self.output / collector.COLLECTION_LOCK_FILE).exists())
        self.output.rmdir()

        collector.collect(self.code, self.output)
        lock_file = self.output / collector.COLLECTION_LOCK_FILE
        self.assertEqual(stat.S_IMODE(lock_file.stat().st_mode), 0o600)
        lock_inode = lock_file.stat().st_ino
        (self.output / "private").mkdir()
        (self.output / "private").chmod(0o700)
        private = self.output / "private" / "notes.txt"
        private.write_text("owner content")
        private.chmod(0o600)
        self.assertEqual(collector.collect(self.code, self.output), [])
        self.assertEqual(lock_file.stat().st_ino, lock_inode)
        self.assertEqual(private.read_text(), "owner content")
        self.assertNotIn("owner content", (self.output / "README.md").read_text())

        collector.preview_report_indexes([collector._repo_info(repo.path)], preview)
        index = preview / "ExampleRepo/docs/reports/README.md"
        self.assertTrue(index.is_file())
        self.assertIn("[report](report.md)", index.read_text())
        self.assertEqual(
            collector.preview_report_indexes([collector._repo_info(repo.path)], preview), []
        )

    def test_catalog_covers_tracked_tree_and_explains_policy_exclusions(self) -> None:
        repo = self.make_repo()
        repo.write("AGENTS.md", "Repository instructions.\n")
        repo.write("INFISICAL.md", "Configuration key names only.\n")
        repo.write("DEPLOY.md", "Deployment notes.\n")
        repo.write("handbook/operations.md", "Operations handbook.\n")
        repo.write("clients/ios/README.md", "Client documentation.\n")
        repo.write("docs/guides/brief.docx", b"office document bytes")
        repo.write("docs/guides/workbook.xlsx", b"spreadsheet bytes")
        repo.write("docs/guides/analysis.ipynb", b"notebook bytes")
        repo.write("workbook.xlsx", b"unscoped spreadsheet bytes")
        repo.write("scratch.md", "Scratch.")
        repo.write("tmp-notes.md", "Temporary notes.")
        repo.write("docs/scratch/draft.md", "Draft.")
        repo.write("docs/scratch/draft.svg", "<svg></svg>")
        repo.write("docs/archive/old.md", "Archived draft.")
        repo.write("docs/archive/evidence.csv", "secret,archived\n")
        repo.write("docs/backups/old.md", "Archived source tree.")
        repo.write("docs/backups-2026/old.md", "Old backup tree.")
        repo.write("docs/archives_current/old.md", "Old archive tree.")
        repo.write("docs/guides/backups-2026/linked.md", "Linked backup document.")
        repo.write("docs/guides/archives_current/results.csv", "private,result\nfoo,bar\n")
        repo.write("docs/guides/backups_current/diagram.svg", "<svg></svg>")
        repo.write(
            "docs/guides/setup.adoc",
            "Guide; see image:images/topology.svg[] and link:evidence/results.csv[].\n",
        )
        repo.write(
            "docs/guides/index.html",
            '<a href="/docs/guides/setup.adoc">guide</a>'
            '<img src="/docs/guides/images/topology.svg">'
            '<img src="/vendor/docs/upstream.svg">'
            '<img src="/build/docs/generated.svg">'
            '<img src="/tests/fixtures/example.svg">'
            '<img src="/docs/scratch/draft.svg">'
            '<a href="/docs/archive/evidence.csv">archived evidence</a>'
            '<a href="/docs/guides/backups-2026/linked.md">backup document</a>'
            '<a href="/docs/guides/archives_current/results.csv">archive evidence</a>'
            '<img src="/docs/guides/backups_current/diagram.svg">\n',
        )
        repo.write("docs/guides/images/topology.svg", "<svg></svg>")
        repo.write("docs/guides/evidence/results.csv", "check,result\nready,yes\n")
        repo.write("vendor/docs/upstream.md", "Third party.\n")
        repo.write("vendor/docs/upstream.svg", "<svg></svg>")
        repo.write("build/docs/generated.md", "Generated.\n")
        repo.write("build/docs/generated.svg", "<svg></svg>")
        repo.write("tests/fixtures/example.md", "Fixture.\n")
        repo.write("tests/fixtures/example.svg", "<svg></svg>")
        repo.write("credentials/token.md", "Never copy.\n")
        repo.write("infra/main.tf", 'resource "x" "y" {}\n')
        repo.commit_published()

        collector.collect(self.code, self.output)
        mirror = self.output / "ExampleRepo"
        catalog = json.loads((mirror / "catalog.json").read_text())
        rows = {entry["path"]: entry for entry in catalog["files"]}

        self.assertEqual(catalog["repository_profile"], "single-application")
        self.assertIn("clients", catalog["structural_inventory"]["application_roots"])
        self.assertIn("infra", catalog["structural_inventory"]["deployment_roots"])
        self.assertIn("infra", catalog["structural_inventory"]["top_level_entries"])
        self.assertEqual(catalog["tracked_entry_count"], len(rows))
        self.assertEqual(
            catalog["copied_entry_count"],
            sum(bool(entry["copied_to_documents"]) for entry in rows.values()),
        )
        for path in (
            "AGENTS.md",
            "INFISICAL.md",
            "DEPLOY.md",
            "handbook/operations.md",
            "clients/ios/README.md",
            "docs/guides/brief.docx",
            "docs/guides/workbook.xlsx",
            "docs/guides/analysis.ipynb",
            "docs/guides/setup.adoc",
            "docs/guides/index.html",
            "docs/guides/images/topology.svg",
            "docs/guides/evidence/results.csv",
        ):
            self.assertIn(path, rows)
            self.assertTrue(rows[path]["copied_to_documents"], path)
            self.assertIn("object_id", rows[path])
            self.assertIsInstance(rows[path]["size_bytes"], int)
            self.assertEqual(rows[path]["object_type"], "blob")
        self.assertEqual(rows["credentials/token.md"]["role"], "credential-store")
        self.assertEqual(
            rows["credentials/token.md"]["exclusion_reason"],
            "sensitive path or credential-shaped filename",
        )
        self.assertEqual(rows["vendor/docs/upstream.md"]["role"], "third-party-vendor")
        self.assertEqual(rows["build/docs/generated.md"]["role"], "generated-output")
        self.assertEqual(rows["tests/fixtures/example.md"]["role"], "test-fixture")
        self.assertEqual(rows["infra/main.tf"]["role"], "deployment-config")
        self.assertEqual(rows["workbook.xlsx"]["role"], "ambiguous-document-data")
        for path in (
            "scratch.md",
            "tmp-notes.md",
            "docs/scratch/draft.md",
            "docs/scratch/draft.svg",
            "docs/archive/old.md",
            "docs/archive/evidence.csv",
            "docs/backups/old.md",
            "docs/backups-2026/old.md",
            "docs/archives_current/old.md",
            "docs/guides/backups-2026/linked.md",
            "docs/guides/archives_current/results.csv",
            "docs/guides/backups_current/diagram.svg",
        ):
            self.assertEqual(rows[path]["role"], "scratch-or-archive")
            self.assertEqual(
                rows[path]["exclusion_reason"], "scratch, temporary, backup, or archive path"
            )
        manifest = json.loads((mirror / "manifest.json").read_text())
        for path in (
            "vendor/docs/upstream.md",
            "vendor/docs/upstream.svg",
            "build/docs/generated.md",
            "build/docs/generated.svg",
            "tests/fixtures/example.md",
            "tests/fixtures/example.svg",
            "workbook.xlsx",
            "scratch.md",
            "tmp-notes.md",
            "docs/scratch/draft.md",
            "docs/scratch/draft.svg",
            "docs/archive/old.md",
            "docs/archive/evidence.csv",
            "docs/backups/old.md",
            "docs/backups-2026/old.md",
            "docs/archives_current/old.md",
            "docs/guides/backups-2026/linked.md",
            "docs/guides/archives_current/results.csv",
            "docs/guides/backups_current/diagram.svg",
            "credentials/token.md",
        ):
            self.assertFalse(rows[path]["copied_to_documents"], path)
            self.assertFalse((mirror / "documents" / path).exists(), path)
            self.assertFalse(
                any(item["target_path"] == path for item in manifest["missing_local_links"]), path
            )

    def test_promised_excluded_blob_stays_unknown_without_lazy_fetch(self) -> None:
        repo = self.make_repo()
        repo.write("docs/guide.md", "eligible published guide")
        repo.write("vendor/excluded.md", "excluded blob whose size is unknown")
        commit = repo.commit_published()
        excluded_oid = git(repo.path, "rev-parse", f"{commit}:vendor/excluded.md")
        excluded_object = repo.path / ".git" / "objects" / excluded_oid[:2] / excluded_oid[2:]
        self.assertTrue(excluded_object.is_file())
        excluded_object.unlink()
        git(repo.path, "config", "remote.origin.promisor", "true")
        git(repo.path, "config", "remote.origin.partialclonefilter", "blob:none")
        git(repo.path, "remote", "set-url", "origin", "test::offline")
        git(repo.path, "config", "protocol.test.allow", "always")

        helper_bin = self.base / "git-helper-bin"
        helper_bin.mkdir()
        helper_called = self.base / "lazy-fetch-helper-called"
        helper = helper_bin / "git-remote-test"
        helper.write_text(
            f"#!/bin/sh\nprintf called > '{helper_called}'\nexit 1\n", encoding="utf-8"
        )
        helper.chmod(0o700)

        with (
            patch.dict(os.environ, {"PATH": f"{helper_bin}:{os.environ['PATH']}"}),
            patch.object(
                collector, "_github_owner_repo", return_value=("fixture-owner", "ExampleRepo")
            ),
        ):
            collector.collect(self.code, self.output)

        mirror = self.output / "ExampleRepo"
        self.assertEqual(
            (mirror / f"guides/{TODAY}-guide.md").read_text(), "eligible published guide"
        )
        catalog = json.loads((mirror / "catalog.json").read_text())
        excluded = next(row for row in catalog["files"] if row["path"] == "vendor/excluded.md")
        self.assertEqual(excluded["object_id"], excluded_oid)
        self.assertEqual(excluded["size_bytes"], None)
        self.assertEqual(
            excluded["size_unavailable_reason"],
            "blob size is unavailable locally; lazy fetch is disabled",
        )
        self.assertEqual(excluded["role"], "third-party-vendor")
        self.assertFalse(excluded["copied_to_documents"])
        self.assertFalse(helper_called.exists())
        self.assertFalse(excluded_object.exists())

    def test_missing_selected_blob_fails_without_lazy_fetch_or_output_write(self) -> None:
        repo = self.make_repo()
        repo.write("docs/guide.md", "eligible guide whose object will be absent")
        commit = repo.commit_published()
        guide_oid = git(repo.path, "rev-parse", f"{commit}:docs/guide.md")
        guide_object = repo.path / ".git" / "objects" / guide_oid[:2] / guide_oid[2:]
        self.assertTrue(guide_object.is_file())
        guide_object.unlink()
        git(repo.path, "config", "remote.origin.promisor", "true")
        git(repo.path, "config", "remote.origin.partialclonefilter", "blob:none")
        git(repo.path, "remote", "set-url", "origin", "test::offline")
        git(repo.path, "config", "protocol.test.allow", "always")

        helper_bin = self.base / "selected-git-helper-bin"
        helper_bin.mkdir()
        helper_called = self.base / "selected-lazy-fetch-helper-called"
        helper = helper_bin / "git-remote-test"
        helper.write_text(
            f"#!/bin/sh\nprintf called > '{helper_called}'\nexit 1\n", encoding="utf-8"
        )
        helper.chmod(0o700)

        with (
            patch.dict(os.environ, {"PATH": f"{helper_bin}:{os.environ['PATH']}"}),
            patch.object(
                collector, "_github_owner_repo", return_value=("fixture-owner", "ExampleRepo")
            ),
            self.assertRaisesRegex(collector.CollectionError, "Git metadata or object read failed"),
        ):
            collector.collect(self.code, self.output)

        self.assertFalse(helper_called.exists())
        self.assertFalse(guide_object.exists())
        self.assertFalse((self.output / "ExampleRepo").exists())

    def test_v1_manifest_remains_readable_and_immutable_during_policy_migration(self) -> None:
        repo = self.make_repo()
        repo.write("README.md", "Root readme.\n")
        repo.write("docs/guide.md", "Guide.\n")
        commit = repo.commit_published()
        collector.collect(self.code, self.output)

        mirror = self.output / "ExampleRepo"
        manifest_path = mirror / "manifest.json"
        current = json.loads(manifest_path.read_text())
        legacy = {
            key: value
            for key, value in current.items()
            if key
            not in {
                "collection_policy_id",
                "catalog_policy_id",
                "catalog_path",
                "catalog_sha256",
                "catalog_version_path",
                "layout_version",
            }
        }
        legacy["schema_version"] = 1
        legacy["files"] = dict(
            sorted(
                {
                    f"documents/{value['source_path']}": {
                        k2: v2
                        for k2, v2 in value.items()
                        if k2 in {"source_path", "source_commit", "sha256"}
                    }
                    for value in current["files"].values()
                    if value["source_path"] in {"README.md", "docs/guide.md"}
                }.items()
            )
        )
        legacy_readme = collector._legacy_repo_readme(
            collector.RepoInfo(repo.path, "fixture-owner", "ExampleRepo", "origin/main", commit),
            legacy,
        )
        legacy_version_readme = collector._legacy_version_readme(
            collector.RepoInfo(repo.path, "fixture-owner", "ExampleRepo", "origin/main", commit),
            legacy,
        )
        legacy_bytes = collector._json_bytes(legacy)
        legacy_version = mirror / "reports" / commit
        migrated_legacy_version = mirror / ".versions" / commit
        legacy_version.mkdir(parents=True, exist_ok=True)
        legacy_version.chmod(0o700)
        (legacy_version / "manifest.json").write_bytes(legacy_bytes)
        (legacy_version / "README.md").write_bytes(legacy_version_readme)
        (legacy_version / "manifest.json").chmod(0o600)
        (legacy_version / "README.md").chmod(0o600)
        for old_key, record in legacy["files"].items():
            v2_rel = next(
                key
                for key, value in current["files"].items()
                if value["source_path"] == record["source_path"]
            )
            target = mirror / old_key
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((mirror / v2_rel).read_bytes())
            target.chmod(0o600)
            parent = target.parent
            while parent != mirror:
                parent.chmod(0o700)
                parent = parent.parent
        manifest_path.write_bytes(legacy_bytes)
        (mirror / "README.md").write_bytes(legacy_readme)
        manifest_path.chmod(0o600)
        (mirror / "README.md").chmod(0o600)
        (mirror / "catalog.json").unlink()

        new_manifest, _ = collector.collect_repository(collector._repo_info(repo.path), self.output)
        self.assertEqual(
            collector._load_previous_manifest(manifest_path, "ExampleRepo")["schema_version"], 2
        )
        self.assertEqual((migrated_legacy_version / "manifest.json").read_bytes(), legacy_bytes)
        self.assertEqual(
            (migrated_legacy_version / "README.md").read_bytes(), legacy_version_readme
        )
        self.assertFalse((mirror / "reports").exists())
        self.assertFalse((mirror / "documents").exists())
        migrated_doc = mirror / f"guides/{TODAY}-guide.md"
        self.assertEqual(migrated_doc.read_text(), "Guide.\n")
        self.assertNotEqual(
            collector._manifest_version_key(legacy),
            collector._manifest_version_key(new_manifest),
        )
        new_version = mirror / ".versions" / collector._manifest_version_key(new_manifest)
        self.assertTrue((new_version / "manifest.json").is_file())
        self.assertEqual(new_manifest["collection_policy_id"], "human-docs-v3")
        prior_policy = {**new_manifest, "collection_policy_id": "human-docs-v1"}
        catalog = json.loads((mirror / "catalog.json").read_text())
        readme = collector._repo_readme(collector._repo_info(repo.path), prior_policy, catalog)
        self.assertIn("collection policy `human-docs-v1`", readme.decode("utf-8"))

    def test_v1_migration_keeps_reports_category_documents_out_of_versions(self) -> None:
        repo = self.make_repo()
        repo.write("README.md", "Root readme.\n")
        repo.write("docs/report-weekly.md", "Weekly report.\n")
        commit = repo.commit_published()
        collector.collect(self.code, self.output)

        mirror = self.output / "ExampleRepo"
        manifest_path = mirror / "manifest.json"
        current = json.loads(manifest_path.read_text())
        legacy = {
            key: value
            for key, value in current.items()
            if key
            not in {
                "collection_policy_id",
                "catalog_policy_id",
                "catalog_path",
                "catalog_sha256",
                "catalog_version_path",
                "layout_version",
            }
        }
        legacy["schema_version"] = 1
        legacy["files"] = dict(
            sorted(
                {
                    f"documents/{value['source_path']}": {
                        k2: v2
                        for k2, v2 in value.items()
                        if k2 in {"source_path", "source_commit", "sha256"}
                    }
                    for value in current["files"].values()
                }.items()
            )
        )
        legacy_readme = collector._legacy_repo_readme(
            collector.RepoInfo(repo.path, "fixture-owner", "ExampleRepo", "origin/main", commit),
            legacy,
        )
        legacy_version_readme = collector._legacy_version_readme(
            collector.RepoInfo(repo.path, "fixture-owner", "ExampleRepo", "origin/main", commit),
            legacy,
        )
        legacy_bytes = collector._json_bytes(legacy)
        legacy_version = mirror / "reports" / commit
        legacy_version.mkdir(parents=True, exist_ok=True)
        legacy_version.chmod(0o700)
        (legacy_version / "manifest.json").write_bytes(legacy_bytes)
        (legacy_version / "README.md").write_bytes(legacy_version_readme)
        (legacy_version / "manifest.json").chmod(0o600)
        (legacy_version / "README.md").chmod(0o600)
        for old_key, record in legacy["files"].items():
            v2_rel = next(
                key
                for key, value in current["files"].items()
                if value["source_path"] == record["source_path"]
            )
            target = mirror / old_key
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((mirror / v2_rel).read_bytes())
            target.chmod(0o600)
            parent = target.parent
            while parent != mirror:
                parent.chmod(0o700)
                parent = parent.parent
        manifest_path.write_bytes(legacy_bytes)
        (mirror / "README.md").write_bytes(legacy_readme)
        manifest_path.chmod(0o600)
        (mirror / "README.md").chmod(0o600)
        (mirror / "catalog.json").unlink()

        collector.collect_repository(collector._repo_info(repo.path), self.output)

        # The v2 reports-category document stays in reports/; only the legacy
        # version-history directory moves to .versions/.
        migrated_doc = mirror / f"reports/{TODAY}-report-weekly.md"
        self.assertEqual(migrated_doc.read_text(), "Weekly report.\n")
        self.assertTrue(all(entry.is_dir() for entry in (mirror / ".versions").iterdir()))
        self.assertEqual(
            (mirror / ".versions" / commit / "manifest.json").read_bytes(), legacy_bytes
        )
        self.assertTrue((mirror / "reports").is_dir())
        self.assertFalse((mirror / "documents").exists())

    def test_second_process_cannot_recover_a_live_writer_transaction(self) -> None:
        repo = self.make_repo()
        repo.write("docs/guide.md", "guide")
        repo.commit_published()

        with collector._collection_lock(self.output, exclusive=True):
            transaction = collector._CollectionTransaction(self.output)
            active_output = self.output / f"ExampleRepo/other/{TODAY}-active.md"
            transaction.write(active_output, b"first writer output", None)
            journal = self.output / collector.COLLECTION_TRANSACTION_DIR / "journal.jsonl"
            active_journal = journal.read_bytes()

            second = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--code-root",
                    str(self.code),
                    "--output-root",
                    str(self.output),
                ],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

            self.assertNotEqual(second.returncode, 0)
            self.assertIn("Another collection writer holds the library lock", second.stderr)
            self.assertTrue(active_output.is_file())
            self.assertEqual(active_output.read_bytes(), b"first writer output")
            self.assertEqual(journal.read_bytes(), active_journal)

            transaction.rollback()
            self.assertFalse(active_output.exists())

    def test_collection_lock_symlink_fails_closed_as_collection_error(self) -> None:
        output = self.base / "lock-symlink-output"
        output.mkdir(mode=0o700)
        output.chmod(0o700)
        protected_file = self.base / "protected-lock-target"
        protected_file.write_text("preserve")
        protected_file.chmod(0o600)
        (output / collector.COLLECTION_LOCK_FILE).symlink_to(protected_file)

        with self.assertRaisesRegex(collector.CollectionError, "safe regular file"):
            with collector._collection_lock(output, exclusive=True):
                self.fail("symlinked lock must not be acquired")
        self.assertEqual(protected_file.read_text(), "preserve")

    def test_transaction_directory_creation_race_is_a_clean_collection_error(self) -> None:
        output = self.base / "transaction-mkdir-race"
        output.mkdir(mode=0o700)
        output.chmod(0o700)
        transaction_dir = output / collector.COLLECTION_TRANSACTION_DIR
        original_mkdir = collector.os.mkdir

        def create_then_report_exists(path: str | os.PathLike[str], mode: int = 0o777) -> None:
            if Path(path) == transaction_dir:
                original_mkdir(path, mode)
                raise FileExistsError("raced transaction directory creation")
            original_mkdir(path, mode)

        with patch.object(collector.os, "mkdir", side_effect=create_then_report_exists):
            with self.assertRaisesRegex(collector.CollectionError, "already pending"):
                collector._CollectionTransaction(output)
        self.assertTrue(transaction_dir.is_dir())
        self.assertEqual(list(transaction_dir.iterdir()), [])
        self.assertTrue(collector._recover_collection_transaction(output))
        self.assertFalse(transaction_dir.exists())

    def test_empty_versioned_report_uses_explicit_document_presence_check(self) -> None:
        repo = self.make_repo()
        repo.write("src/main.py", "print('not a human document')")
        commit = repo.commit_published()

        collector.collect(self.code, self.output)

        manifest = json.loads((self.output / "ExampleRepo/manifest.json").read_text())
        report = (
            self.output
            / "ExampleRepo/.versions"
            / collector._manifest_version_key(manifest)
            / "README.md"
        )
        self.assertIn("- No eligible tracked documents were found.", report.read_text())

    def test_relative_output_roots_work_for_check_apply_and_repository_helper(self) -> None:
        repo = self.make_repo()
        repo.write("docs/reports/report.md", "Report")
        repo.commit_published()
        info = collector._repo_info(repo.path)
        self.assertIsNotNone(info)

        relative_output = Path(os.path.relpath(self.base / "relative-output", Path.cwd()))
        plan = collector.collect(self.code, relative_output, check_only=True)
        self.assertTrue(plan)
        self.assertFalse((self.base / "relative-output").exists())
        collector.collect(self.code, relative_output)
        self.assertTrue((self.base / "relative-output/README.md").is_file())

        direct_output = Path(os.path.relpath(self.base / "direct-relative-output", Path.cwd()))
        collector.collect_repository(info, direct_output)
        self.assertTrue(
            (
                self.base / f"direct-relative-output/ExampleRepo/reports/{TODAY}-report.md"
            ).is_file()
        )

    def test_git_timeout_is_reported_as_a_distinct_collection_error(self) -> None:
        timeout = subprocess.TimeoutExpired(cmd=["git", "status"], timeout=60)
        with patch.object(collector.subprocess, "run", side_effect=timeout):
            with self.assertRaisesRegex(collector.CollectionError, "Git operation timed out"):
                collector._run_git(self.base, "status")

    def test_reports_index_reads_all_report_blobs_in_one_git_batch(self) -> None:
        repo = self.make_repo()
        for index in range(4):
            repo.write(
                f"docs/reports/2026-10-{index + 1:02d}-report-{index}.md",
                f"[evidence](evidence-{index}.jsonl)",
            )
            repo.write(f"docs/reports/evidence-{index}.jsonl", f"evidence {index}")
        repo.commit_published()
        info = collector._repo_info(repo.path)
        self.assertIsNotNone(info)
        tree = collector._parse_tree(info)

        with patch.object(collector, "_run_git", wraps=collector._run_git) as run_git:
            index = collector.reports_index(info, tree).decode()

        self.assertEqual(run_git.call_count, 1)
        self.assertEqual(run_git.call_args.args[1:], ("cat-file", "--batch"))
        self.assertNotIn("Missing linked evidence", index)

    def test_later_repository_preflight_failure_writes_nothing_and_can_rerun(self) -> None:
        first = self.make_repo(folder="A-Repo", name="A-Repo")
        first.write("docs/first.md", "first")
        first.commit_published()
        second = self.make_repo(folder="B-Repo", name="B-Repo")
        second.write("docs/second.md", "second")
        second.commit_published()

        collision = self.output / f"B-Repo/other/{TODAY}-second.md"
        collision.parent.mkdir(parents=True)
        self.output.chmod(0o700)
        (self.output / "B-Repo").chmod(0o700)
        (self.output / "B-Repo/other").chmod(0o700)
        collision.write_text("owner content")
        collision.chmod(0o600)

        with self.assertRaisesRegex(collector.CollectionError, "not collector-owned"):
            collector.collect(self.code, self.output)
        self.assertFalse((self.output / f"A-Repo/other/{TODAY}-first.md").exists())
        self.assertFalse((self.output / collector.COLLECTION_TRANSACTION_DIR).exists())
        self.assertEqual(collision.read_text(), "owner content")

        collision.unlink()
        collector.collect(self.code, self.output)
        self.assertEqual((self.output / f"A-Repo/other/{TODAY}-first.md").read_text(), "first")
        self.assertEqual((self.output / f"B-Repo/other/{TODAY}-second.md").read_text(), "second")

    def test_interrupted_multi_file_collection_recovers_without_manual_cleanup(self) -> None:
        repo = self.make_repo()
        repo.write("docs/guide.md", "guide v1")
        repo.write("docs/reports/report.md", "report v1")
        repo.commit_published()
        collector.collect(self.code, self.output)
        private_dir = self.output / "private"
        private_dir.mkdir(mode=0o700)
        private_dir.chmod(0o700)
        private_file = private_dir / "owner-note.md"
        private_file.write_text("preserve")
        private_file.chmod(0o600)

        repo.write("docs/guide.md", "guide v2")
        repo.write("docs/new.md", "new document")
        repo.write("docs/reports/report.md", "report v2")
        second_commit = repo.commit_published()

        original_write = collector._atomic_write
        interrupted = False

        def interrupt_after_document(path: Path, data: bytes, boundary: Path) -> None:
            nonlocal interrupted
            original_write(path, data, boundary)
            if not interrupted and path == self.output / f"ExampleRepo/other/{TODAY}-new.md":
                interrupted = True
                raise KeyboardInterrupt("injected process interruption")

        with patch.object(collector, "_atomic_write", side_effect=interrupt_after_document):
            with self.assertRaises(KeyboardInterrupt):
                collector.collect(self.code, self.output)

        transaction_dir = self.output / collector.COLLECTION_TRANSACTION_DIR
        journal = transaction_dir / "journal.jsonl"
        self.assertTrue(journal.is_file())
        self.assertEqual(stat.S_IMODE(transaction_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(journal.stat().st_mode), 0o600)
        records = [json.loads(line) for line in journal.read_text().splitlines()]
        before_images = {
            record["target"]: record for record in records if record["kind"] == "write"
        }
        self.assertEqual(
            before_images[f"ExampleRepo/guides/{TODAY}-guide.md"]["before_sha256"],
            hashlib.sha256(b"guide v1").hexdigest(),
        )
        self.assertFalse(before_images[f"ExampleRepo/other/{TODAY}-new.md"]["before_exists"])
        journal_before_check = journal.read_bytes()
        with self.assertRaisesRegex(collector.CollectionError, "--check will not recover"):
            collector.collect(self.code, self.output, check_only=True)
        self.assertEqual(journal.read_bytes(), journal_before_check)

        restored_guide = False
        original_write = collector._atomic_write

        def observe_rollback(path: Path, data: bytes, boundary: Path) -> None:
            nonlocal restored_guide
            if path == self.output / f"ExampleRepo/guides/{TODAY}-guide.md" and data == b"guide v1":
                restored_guide = True
            original_write(path, data, boundary)

        with patch.object(collector, "_atomic_write", side_effect=observe_rollback):
            collector.collect(self.code, self.output)
        self.assertTrue(restored_guide)
        self.assertFalse(transaction_dir.exists())
        self.assertEqual(private_file.read_text(), "preserve")
        self.assertEqual(
            (self.output / f"ExampleRepo/guides/{TODAY}-guide.md").read_text(), "guide v2"
        )
        self.assertEqual(
            (self.output / f"ExampleRepo/other/{TODAY}-new.md").read_text(), "new document"
        )
        self.assertEqual(
            json.loads((self.output / "ExampleRepo/manifest.json").read_text())["source_commit"],
            second_commit,
        )
        self.assertTrue((self.output / "ExampleRepo/manifest.json").is_file())
        self.assertTrue((self.output / "README.md").is_file())

    def test_recovery_refuses_to_overwrite_a_post_interruption_edit(self) -> None:
        repo = self.make_repo()
        repo.write("docs/guide.md", "guide")
        repo.write("docs/reports/report.md", "report")
        repo.commit_published()
        target = self.output / f"ExampleRepo/guides/{TODAY}-guide.md"
        original_write = collector._atomic_write
        interrupted = False

        def interrupt_after_document(path: Path, data: bytes, boundary: Path) -> None:
            nonlocal interrupted
            original_write(path, data, boundary)
            if not interrupted and path == target:
                interrupted = True
                raise KeyboardInterrupt("injected process interruption")

        with patch.object(collector, "_atomic_write", side_effect=interrupt_after_document):
            with self.assertRaises(KeyboardInterrupt):
                collector.collect(self.code, self.output)

        target.write_text("human edit after interruption")
        target.chmod(0o600)
        with self.assertRaisesRegex(collector.CollectionError, "changed after interruption"):
            collector.collect(self.code, self.output)
        self.assertEqual(target.read_text(), "human edit after interruption")
        self.assertTrue((self.output / collector.COLLECTION_TRANSACTION_DIR).is_dir())

    def test_atomic_write_failure_rolls_back_before_a_clean_rerun(self) -> None:
        repo = self.make_repo()
        repo.write("docs/guide.md", "guide")
        repo.write("docs/reports/report.md", "report")
        repo.commit_published()
        target = self.output / f"ExampleRepo/guides/{TODAY}-guide.md"
        original_write = collector._atomic_write
        failed = False

        def fail_after_atomic_replace(path: Path, data: bytes, boundary: Path) -> None:
            nonlocal failed
            original_write(path, data, boundary)
            if not failed and path == target:
                failed = True
                raise OSError("injected writer failure")

        with patch.object(collector, "_atomic_write", side_effect=fail_after_atomic_replace):
            with self.assertRaisesRegex(OSError, "injected writer failure"):
                collector.collect(self.code, self.output)

        self.assertFalse(target.exists())
        self.assertFalse((self.output / collector.COLLECTION_TRANSACTION_DIR).exists())
        collector.collect(self.code, self.output)
        self.assertEqual(target.read_text(), "guide")

    def test_transaction_journal_rejects_before_image_over_limit_without_mutation(self) -> None:
        output = self.base / "journal-cap-output"
        target = output / f"ExampleRepo/other/{TODAY}-large.md"
        collector._atomic_write(target, b"x" * 1024, output)
        transaction = collector._CollectionTransaction(output)
        journal_before = transaction.journal.read_bytes()

        with patch.object(collector, "MAX_TRANSACTION_JOURNAL_BYTES", 1024):
            with self.assertRaisesRegex(collector.CollectionError, "64 MiB safety limit"):
                transaction.write(target, b"replacement", hashlib.sha256(b"x" * 1024).hexdigest())

        self.assertEqual(transaction.journal.read_bytes(), journal_before)
        self.assertEqual(target.read_bytes(), b"x" * 1024)
        transaction.rollback()
        self.assertEqual(target.read_bytes(), b"x" * 1024)

    def test_unterminated_valid_jsonl_tails_are_discarded_during_recovery(self) -> None:
        header_only = self.base / "unterminated-header"
        header_txn = collector._CollectionTransaction(header_only)
        header_txn.journal.write_bytes(header_txn.journal.read_bytes().rstrip(b"\n"))
        self.assertTrue(collector._recover_collection_transaction(header_only))
        self.assertFalse((header_only / collector.COLLECTION_TRANSACTION_DIR).exists())

        write_output = self.base / "unterminated-write"
        target = write_output / f"ExampleRepo/other/{TODAY}-existing.md"
        collector._atomic_write(target, b"before", write_output)
        write_txn = collector._CollectionTransaction(write_output)
        before = b"before"
        write_record = {
            "kind": "write",
            "target": f"ExampleRepo/other/{TODAY}-existing.md",
            "before_exists": True,
            "before_sha256": hashlib.sha256(before).hexdigest(),
            "before_base64": collector.base64.b64encode(before).decode("ascii"),
            "after_sha256": hashlib.sha256(b"after").hexdigest(),
        }
        write_txn._append(write_record)
        write_txn.journal.write_bytes(write_txn.journal.read_bytes().rstrip(b"\n"))
        collector._recover_collection_transaction(write_output)
        self.assertEqual(target.read_bytes(), before)

        commit_output = self.base / "unterminated-commit"
        commit_txn = collector._CollectionTransaction(commit_output)
        created = commit_output / f"ExampleRepo/other/{TODAY}-new.md"
        commit_txn.write(created, b"after", None)
        commit_txn.journal.write_bytes(
            commit_txn.journal.read_bytes() + collector._json_line({"kind": "commit"}).rstrip(b"\n")
        )
        collector._recover_collection_transaction(commit_output)
        self.assertFalse(created.exists())

    def test_public_index_excludes_named_credential_reports_but_central_selection_keeps_them(
        self,
    ) -> None:
        repo = self.make_repo()
        excluded = (
            "docs/audits/2026-10-01-cf-token-map.md",
            "docs/audits/2026-10-01-cf-token-map-backup.md",
            "docs/reports/2026-10-02-private-billing-receipt-import.md",
            "docs/reports/2026-10-02-private-billing-receipt-import-backup.md",
            "docs/reviews/extension-credential-containment.md",
            "docs/reviews/extension-credential-containment-followup.md",
        )
        for path in excluded:
            repo.write(path, "operational detail")
        repo.write("docs/reports/2026-10-03-telemetry-token-catalog.md", "public telemetry")
        repo.write("docs/research/token-usage-pricing.md", "pricing research")
        repo.commit_published()
        info = collector._repo_info(repo.path)
        tree = collector._parse_tree(info)

        index = collector.reports_index(info, tree).decode()
        for path in excluded:
            self.assertNotIn(Path(path).stem, index)
        self.assertIn("2026-10-03-telemetry-token-catalog", index)
        self.assertIn("token-usage-pricing", index)

        selected, _, _ = collector._select_blobs(info, tree)
        for path in excluded:
            self.assertIn(path, selected)

    def test_edited_or_deleted_generated_files_fail_closed(self) -> None:
        repo = self.make_repo()
        repo.write("docs/guide.md", "source version one")
        repo.commit_published()
        collector.collect(self.code, self.output)
        mirrored = self.output / f"ExampleRepo/guides/{TODAY}-guide.md"
        mirrored.write_text("private replacement")

        with self.assertRaisesRegex(collector.CollectionError, "changed or deleted"):
            collector.collect(self.code, self.output)
        self.assertEqual(mirrored.read_text(), "private replacement")

    def test_deleted_generated_index_fails_closed(self) -> None:
        repo = self.make_repo()
        repo.write("README.md", "# Example\n")
        repo.commit_published()
        collector.collect(self.code, self.output)
        generated_readme = self.output / "ExampleRepo/README.md"
        generated_readme.unlink()
        with self.assertRaisesRegex(collector.CollectionError, "README was changed or deleted"):
            collector.collect(self.code, self.output)

    def test_deleted_source_documents_are_retained_and_versioned(self) -> None:
        repo = self.make_repo()
        repo.write("docs/old.md", "old source")
        repo.commit_published()
        collector.collect(self.code, self.output)
        first_manifest = json.loads((self.output / "ExampleRepo/manifest.json").read_text())
        first_key = collector._manifest_version_key(first_manifest)
        (repo.path / "docs/old.md").unlink()
        git(repo.path, "add", "--all")
        git(repo.path, "commit", "--quiet", "-m", "remove old document")
        second_commit = git(repo.path, "rev-parse", "HEAD")
        git(repo.path, "update-ref", "refs/remotes/origin/main", second_commit)

        collector.collect(self.code, self.output)
        mirror = self.output / "ExampleRepo"
        self.assertEqual((mirror / f"other/{TODAY}-old.md").read_text(), "old source")
        manifest = json.loads((mirror / "manifest.json").read_text())
        self.assertTrue(manifest["files"][f"other/{TODAY}-old.md"]["retained"])
        second_manifest = json.loads((mirror / "manifest.json").read_text())
        second_key = collector._manifest_version_key(second_manifest)
        self.assertTrue((mirror / ".versions" / first_key / "README.md").is_file())
        self.assertTrue((mirror / ".versions" / second_key / "README.md").is_file())

    def test_unowned_collision_and_output_symlink_are_rejected_without_overwrite(self) -> None:
        repo = self.make_repo()
        repo.write("docs/guide.md", "source")
        repo.commit_published()
        collision = self.output / f"ExampleRepo/guides/{TODAY}-guide.md"
        collision.parent.mkdir(parents=True)
        self.output.chmod(0o700)
        (self.output / "ExampleRepo").chmod(0o700)
        (self.output / "ExampleRepo/guides").chmod(0o700)
        collision.write_text("private content")
        collision.chmod(0o600)
        with self.assertRaisesRegex(collector.CollectionError, "not collector-owned"):
            collector.collect(self.code, self.output)
        self.assertEqual(collision.read_text(), "private content")

        symlink_output = self.base / "symlink-output"
        symlink_output.symlink_to(self.base, target_is_directory=True)
        with self.assertRaisesRegex(collector.CollectionError, "symlink"):
            collector.collect(self.code, symlink_output)

        nested_output = self.base / "nested-output"
        nested_repo = nested_output / "ExampleRepo"
        nested_repo.mkdir(parents=True)
        nested_output.chmod(0o700)
        nested_repo.chmod(0o700)
        external = self.base / "outside"
        external.mkdir()
        (nested_repo / "guides").symlink_to(external, target_is_directory=True)
        with self.assertRaisesRegex(collector.CollectionError, "symlink"):
            collector.collect(self.code, nested_output)
        self.assertEqual(list(external.iterdir()), [])

    def test_output_and_preview_roots_must_not_overlap_source_repo(self) -> None:
        repo = self.make_repo()
        repo.write("README.md", "# Example\n")
        repo.commit_published()
        info = collector._repo_info(repo.path)
        self.assertIsNotNone(info)
        for output in (self.code, self.base, repo.path):
            with (
                self.subTest(output=output),
                self.assertRaisesRegex(collector.CollectionError, "overlap"),
            ):
                collector.collect(self.code, output)
        with self.assertRaisesRegex(collector.CollectionError, "overlap"):
            collector._validate_preview_location([info], self.code)
        with self.assertRaisesRegex(collector.CollectionError, "overlap"):
            collector._validate_preview_location([info], repo.path / ".docs-library-preview")

        owned_lane = collector.RepoInfo(
            ROOT, "fixture-owner", "AI-Fleet-Coordinator", "origin/main", "a" * 40
        )
        safe_preview = ROOT / ".docs-library-preview-safe-public"
        collector._validate_preview_location([owned_lane], safe_preview)
        with self.assertRaisesRegex(collector.CollectionError, "overlap"):
            collector._validate_preview_location([owned_lane], ROOT / "other-preview")

        owned_lane = collector.RepoInfo(
            ROOT, "fixture-owner", "AI-Fleet-Coordinator", "origin/main", "a" * 40
        )
        safe_preview = ROOT / ".docs-library-preview-safe-public"
        collector._validate_preview_location([owned_lane], safe_preview)
        with self.assertRaisesRegex(collector.CollectionError, "overlap"):
            collector._validate_preview_location([owned_lane], ROOT / "other-preview")

    def test_new_collection_directories_and_files_are_owner_only_even_with_permissive_umask(
        self,
    ) -> None:
        repo = self.make_repo()
        repo.write("docs/reports/report.md", "Report")
        repo.commit_published()
        prior_umask = os.umask(0)
        try:
            collector.collect(self.code, self.output)
        finally:
            os.umask(prior_umask)
        manifest = json.loads((self.output / "ExampleRepo/manifest.json").read_text())

        for directory in (
            self.output,
            self.output / "ExampleRepo",
            self.output / "ExampleRepo/reports",
            self.output / "ExampleRepo/.versions",
            self.output / "ExampleRepo/.versions" / collector._manifest_version_key(manifest),
        ):
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700, directory)
        for output in self.output.rglob("*"):
            if output.is_file():
                self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600, output)

    def test_existing_permissive_library_root_is_rejected_without_chmod(self) -> None:
        repo = self.make_repo()
        repo.write("README.md", "# Example\n")
        repo.commit_published()
        self.output.mkdir(mode=0o755)
        self.output.chmod(0o755)
        before = stat.S_IMODE(self.output.stat().st_mode)
        with self.assertRaisesRegex(collector.CollectionError, "mode 0700"):
            collector.collect(self.code, self.output)
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), before)

    def test_preview_index_uses_canonical_report_paths_and_excludes_private(self) -> None:
        repo = self.make_repo()
        repo.write("docs/rollouts/known report.md", "Canonical report")
        repo.write("docs/research/study.rst", "Research")
        repo.write("docs/audit/security.md", "Audit")
        repo.write("docs/AUDIT-2026-09-01.md", "Loose audit")
        repo.write("docs/design/design-note.md", "Design")
        repo.write("docs/private/do-not-list.md", "private")
        repo.write("docs/private-audits/do-not-list.md", "private")
        repo.write("docs/rollouts/linked.md", "[private evidence](../private/evidence.jsonl)")
        repo.write("docs/private/evidence.jsonl", "private evidence")
        repo.write("docs/reports/README.md", "old content ignored by source index")
        repo.commit_published()
        info = collector._repo_info(repo.path)
        index = collector.reports_index(info, collector._parse_tree(info)).decode()
        self.assertIn("../rollouts/known%20report.md", index)
        self.assertIn("../research/study.rst", index)
        self.assertIn("../audit/security.md", index)
        self.assertIn("../AUDIT-2026-09-01.md", index)
        self.assertIn("../design/design-note.md", index)
        self.assertNotIn("do-not-list", index)
        self.assertIn("private Fleet-OPS", index)
        self.assertNotIn("docs/private-audits", index)
        self.assertNotIn("old content", index)

    def test_private_audit_documents_require_verified_opt_in_and_stay_out_of_public_index(
        self,
    ) -> None:
        repo = self.make_repo(name="Fleet-OPS", owner="fixture-owner")
        repo.write("docs/private-audits/2026-10-30-audit.md", "[evidence](evidence.jsonl)")
        repo.write("docs/private-audits/evidence.jsonl", '{"private":true}')
        repo.write("docs/private-audits/keys/secret.md", "must not copy")
        repo.write("docs/private-audits/.env", "must not copy")
        repo.write("docs/reports/public.md", "Public report")
        repo.commit_published()
        info = collector._repo_info(repo.path)
        self.assertIsNotNone(info)
        self.assertFalse(collector._is_human_document("docs/private-audits/2026-10-30-audit.md"))
        self.assertNotIn(
            "private-audits", collector.reports_index(info, collector._parse_tree(info)).decode()
        )

        output = self.base / "private-central"
        with patch.object(collector, "VERIFIED_PRIVATE_DOC_REPOS", {"fixture-owner/fleet-ops"}):
            with self.assertRaisesRegex(collector.CollectionError, "verified private repository"):
                collector.collect(
                    self.code,
                    output,
                    repo_paths=[repo.path],
                    private_docs_repo="other/Private-Repo",
                )

            collector.collect(
                self.code,
                output,
                repo_paths=[repo.path],
                private_docs_repo="Fixture-Owner/Fleet-OPS",
            )
        mirror = output / "Fleet-OPS"
        self.assertEqual(
            (mirror / "audits/2026-10-30-audit.md").read_text(),
            "[evidence](evidence.jsonl)",
        )
        self.assertEqual(
            (mirror / f"audits/{TODAY}-evidence.jsonl").read_text(),
            '{"private":true}',
        )
        self.assertFalse((mirror / f"audits/{TODAY}-secret.md").exists())
        self.assertFalse((mirror / f"audits/{TODAY}-.env").exists())
        self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o700)
        manifest = json.loads((mirror / "manifest.json").read_text())
        self.assertEqual(manifest["private_docs_opt_in"], "fixture-owner/Fleet-OPS")
        with self.assertRaisesRegex(collector.CollectionError, "same explicit opt-in"):
            collector.collect(self.code, output, repo_paths=[repo.path])

    def test_verified_private_kodus_repository_accepts_exact_owner_opt_in(self) -> None:
        repo = self.make_repo(name="Kodus-Config", owner="Simple-With-Us")
        repo.write("README.md", "Private repository instructions.")
        repo.write("docs/rule-curation.md", "Private rules guide.")
        repo.commit_published()
        output = self.base / "kodus-private-central"

        collector.collect(
            self.code,
            output,
            repo_paths=[repo.path],
            private_docs_repo="Simple-With-Us/Kodus-Config",
        )

        mirror = output / "Kodus-Config"
        self.assertEqual(
            (mirror / f"other/{TODAY}-rule-curation.md").read_text(), "Private rules guide."
        )
        manifest = json.loads((mirror / "manifest.json").read_text())
        self.assertEqual(manifest["private_docs_opt_in"], "Simple-With-Us/Kodus-Config")

    def test_private_owner_transfer_refuses_new_opt_in_without_mutating_private_history(
        self,
    ) -> None:
        repo = self.make_repo(name="Private-Repo", owner="old-owner")
        repo.write("README.md", "Old owner README.\n")
        repo.write("docs/private-audits/evidence.md", "Old owner private evidence.\n")
        repo.commit_published()
        output = self.base / "private-transfer-central"
        verified_identities = {
            "old-owner/private-repo",
            "new-owner/private-repo",
        }

        with patch.object(collector, "VERIFIED_PRIVATE_DOC_REPOS", verified_identities):
            collector.collect(
                self.code,
                output,
                repo_paths=[repo.path],
                private_docs_repo="old-owner/Private-Repo",
            )

            mirror = output / "Private-Repo"
            before = {
                path.relative_to(mirror).as_posix(): (
                    path.read_bytes(),
                    stat.S_IMODE(path.stat().st_mode),
                )
                for path in mirror.rglob("*")
                if path.is_file() and not path.is_symlink()
            }
            self.assertTrue(
                any(path.startswith("audits/") for path in before)
            )
            self.assertTrue(any(path.startswith(".versions/") for path in before))

            git(
                repo.path,
                "remote",
                "set-url",
                "origin",
                "https://github.com/new-owner/Private-Repo.git",
            )
            repo.write("README.md", "New owner README.\n")
            repo.write("docs/private-audits/evidence.md", "New owner private evidence.\n")
            repo.commit_published()

            with self.assertRaisesRegex(
                collector.CollectionError,
                "Private-document consent for old-owner/Private-Repo cannot transfer to "
                "new-owner/Private-Repo",
            ):
                collector.collect(
                    self.code,
                    output,
                    repo_paths=[repo.path],
                    private_docs_repo="new-owner/Private-Repo",
                )

            after = {
                path.relative_to(mirror).as_posix(): (
                    path.read_bytes(),
                    stat.S_IMODE(path.stat().st_mode),
                )
                for path in mirror.rglob("*")
                if path.is_file() and not path.is_symlink()
            }
            self.assertEqual(after, before)

            public_repo = self.make_repo(
                folder="Selected-Public-Repo",
                name="Selected-Public-Repo",
                owner="public-owner",
            )
            public_repo.write("README.md", "Selected public README.\n")
            public_repo.write("docs/public-guide.md", "Selected public documentation.\n")
            public_repo.commit_published()

            with redirect_stdout(StringIO()):
                status = collector.main(
                    [
                        "--code-root",
                        str(self.code),
                        "--output-root",
                        str(output),
                        "--repo",
                        "Selected-Public-Repo",
                    ]
                )

            self.assertEqual(status, 0)
            public_mirror = output / "Selected-Public-Repo"
            self.assertEqual(
                (public_mirror / f"other/{TODAY}-public-guide.md").read_text(),
                "Selected public documentation.\n",
            )
            after_public_collection = {
                path.relative_to(mirror).as_posix(): (
                    path.read_bytes(),
                    stat.S_IMODE(path.stat().st_mode),
                )
                for path in mirror.rglob("*")
                if path.is_file() and not path.is_symlink()
            }
            self.assertEqual(after_public_collection, before)

    def test_public_collection_after_private_owner_transfer_uses_generic_opt_in_error(
        self,
    ) -> None:
        repo = self.make_repo(name="Private-Repo", owner="old-owner")
        repo.write("README.md", "Old owner README.\n")
        repo.write("docs/private-audits/evidence.md", "Old owner private evidence.\n")
        repo.commit_published()
        output = self.base / "private-transfer-public-central"
        verified_identities = {"old-owner/private-repo", "new-owner/private-repo"}

        with patch.object(collector, "VERIFIED_PRIVATE_DOC_REPOS", verified_identities):
            collector.collect(
                self.code,
                output,
                repo_paths=[repo.path],
                private_docs_repo="old-owner/Private-Repo",
            )
            mirror = output / "Private-Repo"
            before = {
                path.relative_to(mirror).as_posix(): (
                    path.read_bytes(),
                    stat.S_IMODE(path.stat().st_mode),
                )
                for path in mirror.rglob("*")
                if path.is_file() and not path.is_symlink()
            }

            git(
                repo.path,
                "remote",
                "set-url",
                "origin",
                "https://github.com/new-owner/Private-Repo.git",
            )
            repo.write("README.md", "New owner README.\n")
            repo.write("docs/private-audits/evidence.md", "New owner private evidence.\n")
            repo.commit_published()

            with self.assertRaisesRegex(
                collector.CollectionError,
                "An existing private-document collection requires the same explicit opt-in",
            ):
                collector.collect(self.code, output, repo_paths=[repo.path])

            after = {
                path.relative_to(mirror).as_posix(): (
                    path.read_bytes(),
                    stat.S_IMODE(path.stat().st_mode),
                )
                for path in mirror.rglob("*")
                if path.is_file() and not path.is_symlink()
            }
            self.assertEqual(after, before)

    def test_case_only_private_owner_casing_refresh_preserves_private_report_history(self) -> None:
        repo = self.make_repo(name="Private-Repo", owner="old-owner")
        repo.write("README.md", "Original README.\n")
        repo.write("docs/private-audits/evidence.md", "Original private evidence.\n")
        repo.commit_published()
        output = self.base / "private-case-central"
        verified_identities = {"old-owner/private-repo"}

        with patch.object(collector, "VERIFIED_PRIVATE_DOC_REPOS", verified_identities):
            collector.collect(
                self.code,
                output,
                repo_paths=[repo.path],
                private_docs_repo="old-owner/Private-Repo",
            )
            mirror = output / "Private-Repo"
            report_history = {
                path.relative_to(mirror).as_posix(): (
                    path.read_bytes(),
                    stat.S_IMODE(path.stat().st_mode),
                )
                for path in mirror.rglob("*")
                if path.is_file()
                and not path.is_symlink()
                and ".versions/" in path.relative_to(mirror).as_posix()
            }
            self.assertTrue(report_history)
            initial_manifest = json.loads((mirror / "manifest.json").read_text())
            initial_commit = initial_manifest["source_commit"]

            git(
                repo.path,
                "remote",
                "set-url",
                "origin",
                "https://github.com/OLD-OWNER/Private-Repo.git",
            )
            collector.collect(
                self.code,
                output,
                repo_paths=[repo.path],
                private_docs_repo="OLD-OWNER/Private-Repo",
            )
            case_only_manifest = json.loads((mirror / "manifest.json").read_text())
            self.assertEqual(case_only_manifest["source_commit"], initial_commit)
            self.assertEqual(case_only_manifest["private_docs_opt_in"], "OLD-OWNER/Private-Repo")

            repo.write("README.md", "Case-varied README.\n")
            repo.write("docs/private-audits/evidence.md", "Case-varied private evidence.\n")
            updated_commit = repo.commit_published()
            collector.collect(
                self.code,
                output,
                repo_paths=[repo.path],
                private_docs_repo="OLD-OWNER/Private-Repo",
            )

            updated_manifest = json.loads((mirror / "manifest.json").read_text())
            self.assertEqual(updated_manifest["source_commit"], updated_commit)
            self.assertEqual(
                (mirror / f"audits/{TODAY}-evidence.md").read_text(),
                "Case-varied private evidence.\n",
            )
            current_report_history = {
                path.relative_to(mirror).as_posix(): (
                    path.read_bytes(),
                    stat.S_IMODE(path.stat().st_mode),
                )
                for path in mirror.rglob("*")
                if path.is_file()
                and not path.is_symlink()
                and ".versions/" in path.relative_to(mirror).as_posix()
            }
            for name, snapshot in report_history.items():
                self.assertEqual(current_report_history[name], snapshot)

    def test_malformed_persisted_or_current_private_consent_fails_without_mutating_storage(
        self,
    ) -> None:
        repo = self.make_repo(name="Private-Repo", owner="old-owner")
        repo.write("README.md", "Private README.\n")
        repo.write("docs/private-audits/evidence.md", "Private evidence.\n")
        repo.commit_published()
        verified_identities = {"old-owner/private-repo", "different-owner/private-repo"}

        def snapshot(path: Path) -> dict[str, tuple[str, bytes | int, int]]:
            entries = [path, *path.rglob("*")]
            result: dict[str, tuple[str, bytes | int, int]] = {}
            for entry in entries:
                if entry.is_symlink():
                    continue
                relative = entry.relative_to(path).as_posix() or "."
                mode = stat.S_IMODE(entry.stat().st_mode)
                if entry.is_dir():
                    result[relative] = ("directory", mode, 0)
                elif entry.is_file():
                    result[relative] = ("file", entry.read_bytes(), mode)
            return result

        with patch.object(collector, "VERIFIED_PRIVATE_DOC_REPOS", verified_identities):
            malformed_persisted_values = (
                None,
                17,
                "",
                " ",
                "old-owner/Private-Repo/extra",
                "different-owner/Private-Repo",
            )
            for index, malformed_value in enumerate(malformed_persisted_values):
                output = self.base / f"private-bad-persisted-consent-{index}"
                collector.collect(
                    self.code,
                    output,
                    repo_paths=[repo.path],
                    private_docs_repo="old-owner/Private-Repo",
                )
                mirror = output / "Private-Repo"
                manifest_path = mirror / "manifest.json"
                manifest = json.loads(manifest_path.read_text())
                manifest["private_docs_opt_in"] = malformed_value
                manifest_path.write_bytes(collector._json_bytes(manifest))
                before = snapshot(output)
                repo_info = collector._repo_info(repo.path)
                self.assertIsNotNone(repo_info)

                with self.subTest(kind="persisted", value=repr(malformed_value)):
                    with self.assertRaisesRegex(
                        collector.CollectionError,
                        "same explicit opt-in",
                    ):
                        collector.collect_repository(
                            repo_info,
                            output,
                            private_docs_opt_in="old-owner/Private-Repo",
                        )
                    self.assertEqual(snapshot(output), before)

            invalid_current_values = (
                None,
                17,
                "",
                " ",
                "old-owner/Private-Repo/extra",
                "different-owner/Private-Repo",
            )
            for index, invalid_value in enumerate(invalid_current_values):
                output = self.base / f"private-bad-current-consent-{index}"
                collector.collect(
                    self.code,
                    output,
                    repo_paths=[repo.path],
                    private_docs_repo="old-owner/Private-Repo",
                )
                before = snapshot(output)

                with self.subTest(kind="current", value=repr(invalid_value)):
                    with self.assertRaises(collector.CollectionError):
                        collector.collect(
                            self.code,
                            output,
                            repo_paths=[repo.path],
                            private_docs_repo=invalid_value,
                        )
                    self.assertEqual(snapshot(output), before)

    def test_indexes_only_cli_writes_only_to_preview_root(self) -> None:
        repo = self.make_repo()
        repo.write("docs/rollouts/rollout.md", "canonical")
        published = repo.commit_published()
        preview = self.base / "preview"
        output = self.base / "central-library"
        stdout = StringIO()
        with redirect_stdout(stdout):
            status = collector.main(
                [
                    "--code-root",
                    str(self.code),
                    "--output-root",
                    str(output),
                    "--indexes-only",
                    "--index-preview-root",
                    str(preview),
                ]
            )
        self.assertEqual(status, 0)
        self.assertFalse(output.exists())
        source = json.loads((preview / "ExampleRepo/source.json").read_text())
        self.assertEqual(source["source_ref"], "origin/main")
        self.assertEqual(source["source_commit"], published)
        self.assertNotIn(
            source["source_commit"], (preview / "ExampleRepo/docs/reports/README.md").read_text()
        )

    def test_malformed_preview_source_metadata_fails_closed(self) -> None:
        repo = self.make_repo()
        repo.write("docs/reports/report.md", "Report")
        repo.commit_published()
        info = collector._repo_info(repo.path)
        self.assertIsNotNone(info)
        preview = self.base / "malformed-source-preview"
        collector.preview_report_indexes([info], preview)
        source = preview / "ExampleRepo/source.json"

        invalid_payloads = (
            "[]",
            json.dumps(
                {
                    "generated_by": "collect-repo-documents.py",
                    "owner_repo": "fixture-owner/ExampleRepo",
                    "source_ref": "origin/main",
                    "source_commit": 7,
                }
            ),
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                source.write_text(payload)
                with self.assertRaisesRegex(
                    collector.CollectionError, "preview differs from current source"
                ):
                    collector.preview_report_indexes([info], preview, refresh=True)
                self.assertEqual(source.read_text(), payload)

    def test_explicit_repo_path_mode_uses_owned_worktree_and_published_ref(self) -> None:
        repo = self.make_repo()
        repo.write("docs/rollouts/report.md", "[evidence](evidence.jsonl)")
        repo.write("docs/rollouts/evidence.jsonl", "evidence")
        published = repo.commit_published()
        repo.write("docs/rollouts/report.md", "dirty worktree")
        preview = self.base / "repo-path-preview"
        stdout = StringIO()
        with patch.dict(os.environ, {}, clear=True), redirect_stdout(stdout):
            status = collector.main(
                [
                    "--repo-path",
                    str(repo.path),
                    "--indexes-only",
                    "--index-preview-root",
                    str(preview),
                ]
            )
        self.assertEqual(status, 0)
        self.assertEqual(
            json.loads((preview / "ExampleRepo/source.json").read_text())["source_commit"],
            published,
        )
        index = (preview / "ExampleRepo/docs/reports/README.md").read_text()
        self.assertNotIn("unavailable", index)
        self.assertNotIn(published, index)

    def test_source_ref_must_be_verified_remote_main_or_origin_head(self) -> None:
        repo = self.make_repo()
        repo.write("README.md", "published")
        published = repo.commit_published()
        git(repo.path, "update-ref", "-d", "refs/remotes/origin/main")
        # A verified origin/HEAD may select a non-main default branch.
        git(repo.path, "branch", "--force", "trunk", published)
        git(repo.path, "update-ref", "refs/remotes/origin/trunk", published)
        git(repo.path, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        info = collector._repo_info(repo.path)
        self.assertIsNotNone(info)
        self.assertEqual(info.ref, "origin/trunk")
        self.assertEqual(info.commit, published)

    def test_collection_is_pinned_to_the_captured_commit_if_remote_ref_advances(self) -> None:
        repo = self.make_repo()
        repo.write("docs/guide.md", "captured commit content")
        captured_commit = repo.commit_published()
        info = collector._repo_info(repo.path)
        self.assertIsNotNone(info)

        repo.write("docs/guide.md", "newer origin content")
        git(repo.path, "add", "docs/guide.md")
        git(repo.path, "commit", "--quiet", "-m", "advance published ref")
        newer_commit = git(repo.path, "rev-parse", "HEAD")
        git(repo.path, "update-ref", "refs/remotes/origin/main", newer_commit)

        manifest, _ = collector.collect_repository(info, self.output)
        mirrored = self.output / f"ExampleRepo/guides/{TODAY}-guide.md"
        self.assertEqual(mirrored.read_text(), "captured commit content")
        self.assertEqual(manifest["source_commit"], captured_commit)
        self.assertNotEqual(manifest["source_commit"], newer_commit)


if __name__ == "__main__":
    unittest.main()
