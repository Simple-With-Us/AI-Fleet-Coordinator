import importlib.util
import json
import pathlib
import tempfile
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    "push_builder", pathlib.Path(__file__).with_name("build-push-client-release.py")
)
B = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(B)


class Safety(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name).resolve()
        self.base = self.root / "base"
        self.inputs = self.root / "inputs"
        self.base.mkdir()
        self.inputs.mkdir()
        self.dest = self.root / "output"

    def test_invalid_baseline_refuses_before_output(self):
        with self.assertRaises(FileNotFoundError):
            B.build(self.base, self.inputs, self.dest)
        self.assertFalse(self.dest.exists())

    def test_wrong_digest_refuses_before_output(self):
        p = self.base / "scripts/simple-git"
        p.parent.mkdir()
        p.write_text("drift")
        with self.assertRaisesRegex(ValueError, "digest"):
            B.build(self.base, self.inputs, self.dest)
        self.assertFalse(self.dest.exists())

    def test_symlink_root_refuses(self):
        link = self.root / "linked"
        link.symlink_to(self.base, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "real directory"):
            B.checked(link, "x", "unused")

    def test_symlink_file_refuses(self):
        f = self.inputs / "file"
        f.write_text("data")
        (self.base / "link").symlink_to(f)
        with self.assertRaisesRegex(ValueError, "symlink"):
            B.checked(self.base, "link", B.digest(b"data"))

    def test_source_anchor_requires_exact_one(self):
        for value in ("", "twice twice"):
            with self.assertRaisesRegex(ValueError, "anchor"):
                B.once(value, "twice", "new")

    def test_checked_reads_exact_bytes(self):
        (self.base / "x").write_bytes(b"data\n")
        self.assertEqual(B.checked(self.base, "x", B.digest(b"data\n")), b"data\n")

    def test_late_result_mismatch_writes_nothing(self):
        catalog = json.dumps(
            {
                "tools": [
                    {"name": name} for name in ("gr_wf_git_tree_create", "gr_wf_git_blob_create")
                ]
            }
        ).encode()

        def data(root, name, expected):
            return catalog if name.endswith("catalog.json") else b"pass\n"

        with (
            mock.patch.object(B, "checked", side_effect=data),
            mock.patch.object(B, "transform", return_value="pass\n"),
        ):
            with self.assertRaisesRegex(ValueError, "result digest mismatch"):
                B.build(self.base, self.inputs, self.dest)
        self.assertFalse(self.dest.exists())

    def test_symlinked_ancestor_is_not_an_input_link(self):
        (self.base / "x").write_bytes(b"data")
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        self.assertEqual(B.checked(alias / "base", "x", B.digest(b"data")), b"data")

    def test_nested_input_link_still_refuses(self):
        (self.base / "nested").symlink_to(self.inputs, target_is_directory=True)
        (self.inputs / "x").write_bytes(b"data")
        with self.assertRaisesRegex(ValueError, "symlink"):
            B.checked(self.base, "nested/x", B.digest(b"data"))

    def test_atomic_write_fsyncs_and_replaces_after_complete_write(self):
        path = self.root / "payload"
        with (
            mock.patch.object(B.os, "replace", wraps=B.os.replace) as replace,
            mock.patch.object(B, "fsync_directory", wraps=B.fsync_directory) as sync,
        ):
            B.atomic_write(path, b"payload", 0o644)
        self.assertEqual(path.read_bytes(), b"payload")
        replace.assert_called_once()
        sync.assert_called_once_with(path.parent)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_replace_failure_leaves_no_final_or_temp_file(self):
        path = self.root / "payload"
        with mock.patch.object(B.os, "replace", side_effect=OSError("injected")):
            with self.assertRaisesRegex(OSError, "injected"):
                B.atomic_write(path, b"payload", 0o644)
        self.assertFalse(path.exists())
        self.assertEqual(list(self.root.glob("*.tmp")), [])


class FromRepo(unittest.TestCase):
    def setUp(self):
        import subprocess

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()

        def git(*a):
            return (
                subprocess.run(
                    ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                    check=True,
                    capture_output=True,
                )
                .stdout.decode()
                .strip()
            )

        self.git = git
        git("init", "-q")
        for name in B.CLIENT_FILES:
            f = self.repo / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("committed " + name)
        (self.repo / "scripts/simple-git").chmod(0o755)
        git("add", "-A")
        git("commit", "-q", "-m", "x")
        self.commit = git("rev-parse", "HEAD")

    def test_copies_the_committed_bytes_not_the_working_tree(self):
        (self.repo / "scripts/simple-git").write_text("edited after the commit")
        dest = self.root / "out"
        manifest = B.build_from_repo(self.repo, self.commit, dest)
        self.assertEqual((dest / "scripts/simple-git").read_text(), "committed scripts/simple-git")
        self.assertTrue((dest / "scripts/simple-git").stat().st_mode & 0o111)
        self.assertEqual(manifest["source_commit"], self.commit)
        self.assertFalse(manifest["activation_performed"])
        self.assertEqual(json.loads((dest / "push-release-manifest.json").read_text()), manifest)

    def test_refuses_a_short_ref_and_an_existing_destination(self):
        with self.assertRaises(ValueError):
            B.build_from_repo(self.repo, "HEAD", self.root / "a")
        (self.root / "b").mkdir()
        with self.assertRaises(ValueError):
            B.build_from_repo(self.repo, self.commit, self.root / "b")
        self.assertFalse((self.root / "a").exists())

    def test_a_failed_write_leaves_no_destination_and_a_retry_works(self):
        dest = self.root / "out"
        with mock.patch.object(B, "atomic_write", side_effect=OSError("injected")):
            with self.assertRaises(OSError):
                B.build_from_repo(self.repo, self.commit, dest)
        self.assertFalse(dest.exists())
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".out")], [])
        B.build_from_repo(self.repo, self.commit, dest)
        self.assertTrue((dest / "push-release-manifest.json").exists())


if __name__ == "__main__":
    unittest.main()
