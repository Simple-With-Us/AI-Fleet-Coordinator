"""Fleet RAG job checkout pin (pin_checkout.py).  Real git in a temp dir;  no network."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from fleet_rag import pin_checkout


def run(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


class PinCheckoutTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.origin = self.tmp / "gh" / "fixture-org" / "fixture-repo.git"
        self.origin.mkdir(parents=True)
        run(self.origin, "init", "-q", "--bare", "-b", "main")
        self.work = self.tmp / "author"
        run(self.tmp, "clone", "-q", str(self.origin), str(self.work))
        self.commit("one")
        self.code_root = self.tmp / "Code"
        self.code_root.mkdir()
        self.shared = self.code_root / "fixture-repo"
        run(self.tmp, "clone", "-q", str(self.origin), str(self.shared))
        self.cli = self.tmp / "home" / ".local" / "share" / "fleet-cli" / "repo"
        self.cli.parent.mkdir(parents=True)
        run(self.tmp, "clone", "-q", str(self.origin), str(self.cli))
        run(self.shared, "fetch", "-q", "origin")
        run(self.cli, "fetch", "-q", "origin")
        self.checkout = self.tmp / "home" / ".local" / "share" / "fleet-rag" / "fixture-repo"
        self.env = {
            "HOME": str(self.tmp / "home"),
            "FLEET_CODE_ROOT": str(self.code_root),
            "FLEET_RAG_CHECKOUT": str(self.checkout),
            "FLEET_RAG_PIN_SOURCES": str(self.shared) + ":" + str(self.cli),
            "FLEET_RAG_PIN_REPO": "fixture-org/fixture-repo",
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def commit(self, name: str) -> str:
        (self.work / f"{name}.txt").write_text(name + "\n", encoding="utf-8")
        run(self.work, "add", ".")
        run(self.work, "commit", "-q", "-m", name)
        run(self.work, "push", "-q", "origin", "HEAD:main")
        return run(self.work, "rev-parse", "HEAD")

    def head(self) -> str:
        return run(self.checkout, "rev-parse", "HEAD")

    def test_bootstraps_detached_checkout_outside_code_root(self) -> None:
        receipt = pin_checkout.pin(self.env)
        self.assertTrue(receipt["ok"])
        self.assertTrue(receipt["created"])
        self.assertEqual(self.head(), run(self.work, "rev-parse", "HEAD"))
        self.assertEqual(run(self.checkout, "branch", "--show-current"), "")

    def test_fast_forwards_to_newest_fresh_source_and_is_idempotent(self) -> None:
        pin_checkout.pin(self.env)
        newer = self.commit("two")
        run(self.cli, "fetch", "-q", "origin")
        receipt = pin_checkout.pin(self.env)
        self.assertTrue(receipt["moved"])
        self.assertEqual(self.head(), newer)
        again = pin_checkout.pin(self.env)
        self.assertFalse(again["moved"])
        self.assertEqual(self.head(), newer)

    def test_stale_shared_tree_on_topic_branch_is_ignored(self) -> None:
        run(self.shared, "checkout", "-q", "-b", "topic")
        old = time.time() - 3 * 86400
        os.utime(self.shared / ".git" / "FETCH_HEAD", (old, old))
        run(self.cli, "fetch", "-q", "origin")
        receipt = pin_checkout.pin(self.env)
        self.assertEqual(self.head(), run(self.cli, "rev-parse", "refs/remotes/origin/main"))
        reasons = {row["path"]: row.get("reason") for row in receipt["sources"]}
        self.assertEqual(reasons[str(self.shared)], "stale")

    def test_no_fresh_source_refuses(self) -> None:
        for repo in (self.shared, self.cli):
            fetch_head = repo / ".git" / "FETCH_HEAD"
            fetch_head.write_text("", encoding="utf-8")
            os.utime(fetch_head, (1, 1))
        with self.assertRaises(pin_checkout.PinError) as ctx:
            pin_checkout.pin(self.env)
        self.assertEqual(ctx.exception.reason, "no-fresh-source")
        self.assertFalse(self.checkout.exists())

    def test_symlinked_checkout_parent_refuses(self) -> None:
        real_parent = self.tmp / "real-parent"
        real_parent.mkdir()
        link_parent = self.tmp / "link-parent"
        link_parent.symlink_to(real_parent, target_is_directory=True)
        env = dict(
            self.env, FLEET_RAG_CHECKOUT=str(link_parent / "fixture-repo")
        )
        with self.assertRaises(pin_checkout.PinError) as ctx:
            pin_checkout.pin(env)
        self.assertEqual(ctx.exception.reason, "symlinked-parent")
        self.assertFalse((real_parent / "fixture-repo").exists())

    def test_dirty_checkout_refuses_without_moving(self) -> None:
        pin_checkout.pin(self.env)
        before = self.head()
        (self.checkout / "stray.txt").write_text("x", encoding="utf-8")
        self.commit("two")
        run(self.cli, "fetch", "-q", "origin")
        with self.assertRaises(pin_checkout.PinError) as ctx:
            pin_checkout.pin(self.env)
        self.assertEqual(ctx.exception.reason, "dirty-checkout")
        self.assertEqual(self.head(), before)

    def test_never_rolls_back(self) -> None:
        self.commit("two")
        run(self.cli, "fetch", "-q", "origin")
        run(self.shared, "fetch", "-q", "origin")
        pin_checkout.pin(self.env)
        ahead = self.head()
        run(self.work, "reset", "-q", "--hard", "HEAD~1")
        run(self.work, "commit", "-q", "--allow-empty", "-m", "rewritten")
        run(self.work, "push", "-q", "-f", "origin", "HEAD:main")
        for repo in (self.shared, self.cli):
            run(repo, "fetch", "-q", "origin")
        with self.assertRaises(pin_checkout.PinError) as ctx:
            pin_checkout.pin(self.env)
        self.assertEqual(ctx.exception.reason, "not-fast-forward")
        self.assertEqual(self.head(), ahead)

    def test_diverged_sources_refuse(self) -> None:
        pin_checkout.pin(self.env)
        self.commit("two")
        run(self.cli, "fetch", "-q", "origin")
        run(self.work, "reset", "-q", "--hard", "HEAD~1")
        run(self.work, "commit", "-q", "--allow-empty", "-m", "other")
        run(self.work, "push", "-q", "-f", "origin", "HEAD:main")
        run(self.shared, "fetch", "-q", "origin")
        with self.assertRaises(pin_checkout.PinError) as ctx:
            pin_checkout.pin(self.env)
        self.assertEqual(ctx.exception.reason, "sources-diverged")

    def test_checkout_inside_code_root_refuses(self) -> None:
        env = dict(self.env, FLEET_RAG_CHECKOUT=str(self.shared))
        with self.assertRaises(pin_checkout.PinError) as ctx:
            pin_checkout.pin(env)
        self.assertEqual(ctx.exception.reason, "shared-checkout")

    def test_wrong_origin_is_not_a_source(self) -> None:
        run(self.cli, "remote", "set-url", "origin", str(self.tmp / "elsewhere.git"))
        run(self.shared, "fetch", "-q", "origin")
        receipt = pin_checkout.pin(self.env)
        reasons = {row["path"]: row.get("reason") for row in receipt["sources"]}
        self.assertEqual(reasons[str(self.cli)], "not-afc-origin")

    def test_main_writes_receipt_and_exit_codes(self) -> None:
        old = dict(os.environ)
        try:
            os.environ.update(self.env)
            os.environ["FLEET_RAG_PIN_RECEIPT"] = str(self.tmp / "pin.json")
            self.assertEqual(pin_checkout.main([]), 0)
            receipt = json.loads((self.tmp / "pin.json").read_text(encoding="utf-8"))
            self.assertTrue(receipt["ok"])
            (self.checkout / "stray.txt").write_text("x", encoding="utf-8")
            self.assertEqual(pin_checkout.main([]), 1)
            receipt = json.loads((self.tmp / "pin.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["reason"], "dirty-checkout")
        finally:
            os.environ.clear()
            os.environ.update(old)


if __name__ == "__main__":
    unittest.main()
