"""The git shim link (AFC-618, AFC-1020): `apply tools` puts the stable copy's `shims/git` on PATH as
`<home>/.local/bin/git`, never over a `git` that is not its own link, with an opt-out flag, and `verify tools` reports
the link it finds.  Everything runs against a fake home inside a TemporaryDirectory; the real home, and the real
`~/.local/bin`, are never read or written.

    cd scripts && python3 -m unittest fleet_lanes.tests.test_install_tools_shim_link -v
"""

from __future__ import annotations

import os
import shutil
import subprocess
import unittest
from pathlib import Path

from fleet_lanes import install_tools as T
from fleet_lanes.tests import test_install_tools as TI

LINK = "git shim link"
TIMEOUT = TI.TIMEOUT
REAL_PKG = TI.REAL_PKG
REAL_GIT = shutil.which("git")


def link_row(checks: list) -> T.Check:
    rows = [c for c in checks if c.name == LINK]
    if len(rows) != 1:
        raise AssertionError(f"expected one {LINK!r} row, got:\n" + "\n".join(c.line() for c in checks))
    return rows[0]


def ships_shim(source: T.Source) -> None:
    """Put the real fleet_lanes/shims/git into a test source tree, so the stable copy it installs ships the shim."""
    dest = Path(source.scripts_dir) / "fleet_lanes" / "shims" / "git"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(REAL_PKG / "shims" / "git", dest)


def whole_package_source(tmp: Path, name: str) -> T.Source:
    """A source tree with every module the real package has (a World source holds only the required ones), its exceptions
    rows and its git shim:  the stable copy it installs is the one a real install writes, so the shim can decide."""
    root = tmp / name
    pkg = root / "scripts" / "fleet_lanes"
    pkg.mkdir(parents=True)
    for module in sorted(REAL_PKG.glob("*.py")):
        shutil.copy(module, pkg / module.name)
    for rel in ("placement-exceptions.json", "shims/git"):
        dest = pkg / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REAL_PKG / rel, dest)
    shutil.copy(TI.REGISTRY_FILE, root / "fleet-apps.json")
    (root / "scripts" / "hooks").mkdir()
    shutil.copy(TI.SCRIPTS_DIR / "hooks" / "secret-guard-pretooluse.py", root / "scripts" / "hooks")
    return T.Source(str(root / "scripts"), str(root / "fleet-apps.json"), TI.SHA)


class ShimLinkWorld(TI.World):
    """The installer's fake home, with `.local/bin` there and a source tree that ships fleet_lanes/shims/git."""

    def setUp(self) -> None:
        super().setUp()
        self.bin = self.home / ".local" / "bin"
        self.bin.mkdir(parents=True)
        self.link = Path(self.paths.git_shim_link)
        ships_shim(self.source)

    def apply_tools(self, **kw) -> T.Result:
        kw.setdefault("timeout", TIMEOUT)
        kw.setdefault("probes", False)
        return T.apply_tools(self.source, self.paths, **kw)

    def plan_cli(self, *extra: str) -> tuple[int, str]:
        rc, out, err = TI.run_main(
            "plan", "--home", str(self.home), "--source", self.source.scripts_dir, "--sha", TI.SHA, *extra, "tools"
        )
        self.assertEqual(err, "")
        return rc, out

    def verify_cli(self, *extra: str) -> tuple[int, str]:
        rc, out, _ = TI.run_main(
            "verify", "--home", str(self.home), "--timeout", str(TIMEOUT), "--no-minimal-path", *extra, "tools"
        )
        return rc, out


class PlannedMadeIdempotent(ShimLinkWorld):
    def test_the_link_is_in_the_plan_before_anything_is_written(self) -> None:
        plan = T.plan_tools(self.source, self.paths)
        self.assertEqual((plan.git_link_state, plan.git_link_detail), (T.GIT_LINK_NEW, ""))
        rc, out = self.plan_cli()
        self.assertEqual(rc, 0, out)
        self.assertIn(f"git shim link {self.link} -> {self.paths.git_shim}: would be made", out)
        self.assertFalse(os.path.lexists(self.link), "plan is read-only")

    def test_apply_makes_the_link_and_verify_passes_it(self) -> None:
        res = self.apply_tools()
        self.assertEqual(res.status, "installed", res)
        self.assertIn(f"git shim link {self.link} -> {self.paths.git_shim}", res.detail)
        self.assertTrue(self.link.is_symlink())
        self.assertEqual(os.readlink(self.link), self.paths.git_shim)
        self.assertTrue(os.path.samefile(self.link, self.paths.git_shim))
        self.assertEqual(os.listdir(self.bin), ["git"], "no temporary link is left behind")
        check = link_row(T.verify_tools(self.paths, timeout=TIMEOUT))
        self.assertEqual(check.status, "PASS", check.line())
        self.assertIn("symlink", check.detail)
        self.assertIn("--shim-reach", check.detail)  # reach is another question, and the row says so
        rc, out = self.verify_cli()
        self.assertEqual((rc, "0 FAIL" in out), (0, True), out)
        self.assertIn("PASS  tools        git shim link", out)

    def test_a_second_apply_changes_nothing_and_the_plan_says_the_link_is_ours(self) -> None:
        self.apply_tools()
        inode = self.link.lstat().st_ino
        res = self.apply_tools()
        self.assertEqual(res.status, "unchanged", res)
        self.assertNotIn("git shim link", res.detail)
        self.assertEqual(self.link.lstat().st_ino, inode)
        plan = T.plan_tools(self.source, self.paths)
        self.assertEqual(plan.git_link_state, T.GIT_LINK_SAME)
        rc, out = self.plan_cli()
        self.assertEqual(rc, 0, out)
        self.assertIn(f"git shim link {self.link} -> {self.paths.git_shim}: already ours", out)

    def test_a_current_copy_still_gets_its_link(self) -> None:
        """The stable copy can be current while the link is gone (a new account, a removed link): apply must not stop at
        `unchanged` before the link is made."""
        self.apply_tools()
        self.link.unlink()
        res = self.apply_tools()
        self.assertEqual(res.status, "unchanged", res)
        self.assertIn(f"git shim link {self.link} -> {self.paths.git_shim}", res.detail)
        self.assertEqual(os.readlink(self.link), self.paths.git_shim)
        rc, _ = self.plan_cli("--fail-if-not-current")
        self.assertEqual(rc, 0)

    def test_the_probe_for_mac_deploy_fails_while_the_link_is_missing(self) -> None:
        self.apply_tools()
        self.link.unlink()
        rc, out = self.plan_cli("--fail-if-not-current")
        self.assertEqual(rc, 1, out)
        self.assertIn("would be made", out)

    def test_verify_warns_with_the_fix_while_the_link_is_missing(self) -> None:
        self.apply_tools()
        self.link.unlink()
        check = link_row(T.verify_tools(self.paths, timeout=TIMEOUT))
        self.assertEqual(check.status, "WARN", check.line())
        self.assertIn(str(self.link), check.detail)
        self.assertIn("run `apply tools`", check.detail)
        rc, out = self.verify_cli()
        self.assertEqual(rc, 0, out)
        self.assertIn("1 WARN", out)
        rc, out = self.verify_cli("--strict")
        self.assertEqual(rc, 1, out)  # a host that wants the shim on PATH can hold itself to it


class NeverOverSomeoneElsesGit(ShimLinkWorld):
    def setUp(self) -> None:
        super().setUp()
        self.apply_tools()
        self.link.unlink()
        self.mine = self.tmp / "checkout" / "scripts" / "fleet_lanes" / "shims" / "git"
        self.mine.parent.mkdir(parents=True)
        shutil.copy(REAL_PKG / "shims" / "git", self.mine)

    def foreign(self) -> dict:
        """What sits at the link path, as bytes or as the link's target."""
        if self.link.is_symlink():
            return {"link": os.readlink(self.link)}
        if self.link.is_dir():
            return {"dir": sorted(os.listdir(self.link))}
        return {"bytes": self.link.read_bytes()}

    def test_a_regular_file_a_directory_and_a_foreign_symlink_are_refused_and_left_alone(self) -> None:
        for label, make in (
            ("file", lambda: self.link.write_text("#!/bin/sh\nexec /usr/bin/git \"$@\"\n")),
            ("directory", lambda: self.link.mkdir()),
            ("symlink to the system git", lambda: os.symlink("/usr/bin/git", self.link)),
            ("symlink to a checkout's shim", lambda: os.symlink(self.mine, self.link)),
        ):
            with self.subTest(label):
                if self.link.is_symlink() or self.link.is_file():
                    self.link.unlink()
                elif self.link.is_dir():
                    self.link.rmdir()
                make()
                before = self.foreign()
                plan = T.plan_tools(self.source, self.paths)
                self.assertEqual((plan.git_link_state, plan.problems), (T.GIT_LINK_FOREIGN, []))
                rc, out = self.plan_cli()
                self.assertEqual(rc, 1, out)
                self.assertRegex(out, r"REFUSE: .*\.local/bin/git is .*not this tool's link")
                res = self.apply_tools()
                self.assertTrue(res.ok, res)  # the stable copy is not held hostage by the file at the link path
                self.assertIn(f"git shim link NOT written: {self.link} is", res.detail)
                self.assertIn("left alone", res.detail)
                self.assertEqual(self.foreign(), before, f"{label} at the link path was changed")
                self.assertTrue(os.access(self.paths.hook_shim, os.X_OK))
                check = link_row(T.verify_tools(self.paths, timeout=TIMEOUT))
                self.assertEqual(check.status, "FAIL", check.line())
                self.assertIn("not this tool's link", check.detail)
                self.assertIn("--no-git-shim-link", check.detail)
                rc, out = self.verify_cli()
                self.assertEqual(rc, 1, out)
                self.assertIn("NOT HEALTHY", out)

    def test_the_opt_out_flag_skips_the_link_on_plan_apply_and_verify(self) -> None:
        self.link.write_text("#!/bin/sh\nexec /usr/bin/git \"$@\"\n")
        before = self.foreign()
        rc, out = self.plan_cli("--no-git-shim-link")
        self.assertEqual((rc, "REFUSE" in out), (0, False), out)
        self.assertIn(f"git shim link {self.link}: SKIPPED, --no-git-shim-link", out)
        res = self.apply_tools(git_shim_link=False)
        self.assertTrue(res.ok, res)
        self.assertIn("git shim link skipped (--no-git-shim-link)", res.detail)
        self.assertEqual(self.foreign(), before)
        check = link_row(T.verify_tools(self.paths, timeout=TIMEOUT, git_shim_link=False))
        self.assertEqual(check.status, "SKIP", check.line())
        rc, out = self.verify_cli("--no-git-shim-link")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"SKIP\s+tools\s+git shim link")
        # and the flag passes through `apply` to the verify that follows it
        rc, out, _ = TI.run_main(
            "apply", "--home", str(self.home), "--source", self.source.scripts_dir, "--sha", TI.SHA,
            "--timeout", str(TIMEOUT), "--no-minimal-path", "--no-git-shim-link", "tools",
        )
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.foreign(), before)
        rc, _ = self.plan_cli("--no-git-shim-link", "--fail-if-not-current")
        self.assertEqual(rc, 0)  # with the link opted out, a missing link is not "not current"

    def test_the_opt_out_flag_never_removes_a_link_that_is_already_there(self) -> None:
        os.symlink(self.paths.git_shim, self.link)
        res = self.apply_tools(git_shim_link=False)
        self.assertTrue(res.ok, res)
        self.assertEqual(os.readlink(self.link), self.paths.git_shim)
        check = link_row(T.verify_tools(self.paths, timeout=TIMEOUT, git_shim_link=False))
        self.assertEqual(check.status, "SKIP", check.line())


class AStaleLinkOfOurs(ShimLinkWorld):
    def test_a_link_to_a_previous_stable_dir_is_replaced(self) -> None:
        old = self.home / "apps" / "lane-tools.old" / "shims" / "git"
        os.symlink(old, self.link)  # dangling: the old stable dir is gone
        plan = T.plan_tools(self.source, self.paths)
        self.assertEqual(plan.git_link_state, T.GIT_LINK_STALE)
        self.assertIn(str(old), plan.git_link_detail)
        res = self.apply_tools()
        self.assertEqual(res.status, "installed", res)
        self.assertIn(
            f"git shim link {self.link} -> {self.paths.git_shim} (replaced a symlink of ours to {old})", res.detail
        )
        self.assertEqual(os.readlink(self.link), self.paths.git_shim)
        self.assertEqual(link_row(T.verify_tools(self.paths, timeout=TIMEOUT)).status, "PASS")

    def test_a_stale_link_fails_verify_and_names_the_fix(self) -> None:
        self.apply_tools()
        self.link.unlink()
        os.symlink(self.home / "apps" / "lane-tools.old" / "shims" / "git", self.link)
        check = link_row(T.verify_tools(self.paths, timeout=TIMEOUT))
        self.assertEqual(check.status, "FAIL", check.line())
        self.assertIn("run `apply tools` to replace it", check.detail)

    def test_a_dangling_link_to_this_install_s_own_target_is_already_ours(self) -> None:
        """Before the first install the stable dir does not exist yet, so the link dangles; it is still the right link."""
        os.symlink(self.paths.git_shim, self.link)
        inode = self.link.lstat().st_ino
        self.assertEqual(T.plan_tools(self.source, self.paths).git_link_state, T.GIT_LINK_SAME)
        self.apply_tools()
        self.assertEqual(self.link.lstat().st_ino, inode, "a link that is already right is not rewritten")
        self.assertEqual(os.readlink(self.link), self.paths.git_shim)
        self.assertTrue(os.access(self.link, os.X_OK))

    def test_a_stable_dir_under_another_name_is_not_mistaken_for_a_previous_one_of_ours(self) -> None:
        os.symlink(self.home / "tools" / "shims" / "git", self.link)
        plan = T.plan_tools(self.source, self.paths)
        self.assertEqual(plan.git_link_state, T.GIT_LINK_FOREIGN)


class WithoutTheFolder(ShimLinkWorld):
    def test_no_local_bin_means_no_link_no_folder_created_and_a_warning_with_the_alternative(self) -> None:
        shutil.rmtree(self.home / ".local")
        plan = T.plan_tools(self.source, self.paths)
        self.assertEqual((plan.git_link_state, plan.git_link_detail), (T.GIT_LINK_ABSENT, f"{self.bin} does not exist"))
        res = self.apply_tools()
        self.assertEqual(res.status, "installed", res)
        self.assertIn(f"no git shim link: {self.bin} does not exist", res.detail)
        self.assertFalse(os.path.lexists(self.home / ".local"), "the installer never creates a PATH folder")
        check = link_row(T.verify_tools(self.paths, timeout=TIMEOUT))
        self.assertEqual(check.status, "WARN", check.line())
        self.assertIn("create that folder and run `apply tools`", check.detail)
        self.assertIn(str(self.paths.git_shim), check.detail)
        rc, out = self.plan_cli()
        self.assertEqual(rc, 0, out)
        self.assertIn(f"git shim link {self.link}: NONE, {self.bin} does not exist", out)

    def test_a_source_that_ships_no_shim_links_nothing_and_verify_has_no_row_for_it(self) -> None:
        (Path(self.source.scripts_dir) / "fleet_lanes" / "shims" / "git").unlink()
        plan = T.plan_tools(self.source, self.paths)
        self.assertEqual((plan.git_link_state, plan.problems), (T.GIT_LINK_NOSHIP, []))
        rc, out = self.plan_cli()
        self.assertEqual(rc, 0, out)
        self.assertIn("git shim link: NONE, the source ships no fleet_lanes/shims/git", out)
        res = self.apply_tools()
        self.assertEqual(res.status, "installed", res)
        self.assertNotIn("git shim link", res.detail)
        self.assertEqual(os.listdir(self.bin), [])
        checks = T.verify_tools(self.paths, timeout=TIMEOUT)
        self.assertEqual([c.line() for c in checks if c.name == LINK], [])  # nothing to link, nothing to report
        self.assertNotIn("SKIP", {c.status for c in checks})


class ThroughTheLink(TI.World):
    """A shell that finds the link first runs the shim: ordinary git passes through, and a checkout the guard blocks is
    stopped before git starts.  Real git, a fake home, and the stable copy the installer just wrote."""

    def setUp(self) -> None:
        super().setUp()
        self.bin = self.home / ".local" / "bin"
        self.bin.mkdir(parents=True)
        self.source = whole_package_source(self.tmp, "whole")
        self.link = Path(self.paths.git_shim_link)

    def git(self, *args: str) -> subprocess.CompletedProcess:
        env = {
            "HOME": str(self.home),
            "PATH": f"{self.bin}:{os.path.dirname(REAL_GIT)}:/usr/bin:/bin",
            "AGENT_SEAT": "CLAUDE",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            # A guard that failed open would let git run: it must then still never reach GitHub from a test.
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.proxy",
            "GIT_CONFIG_VALUE_0": "127.0.0.1:9",
            "FLEET_APPS_JSON": str(self.home / "no-registry.json"),
            "FLEET_LANES_EXTERNAL_ROOT": "",
        }
        return subprocess.run(
            ["git", *args], cwd=str(self.home), capture_output=True, text=True, env=env, timeout=120
        )

    def test_ordinary_git_passes_through_and_a_blocked_checkout_never_starts(self) -> None:
        res = T.apply_tools(self.source, self.paths, timeout=TIMEOUT, probes=False)
        self.assertTrue(res.ok, res)
        self.assertTrue(self.link.is_symlink())
        run = subprocess.run(
            ["sh", "-c", "command -v git"], env={"PATH": f"{self.bin}:{os.path.dirname(REAL_GIT)}:/usr/bin:/bin"},
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(run.stdout.strip(), str(self.link))
        version = self.git("--version")
        self.assertEqual(version.returncode, 0, version.stderr)
        self.assertIn("git version", version.stdout)  # the real git, through the shim, with nothing added
        self.assertEqual(version.stderr, "")
        mode = self.home / ".config" / "fleet" / "lane-guard-mode"
        mode.parent.mkdir(parents=True)
        mode.write_text("block\n", encoding="utf-8")
        dest = self.home / "stray-x"
        blocked = self.git("clone", "https://github.com/Simple-With-Us/BotFleet.git", str(dest))
        self.assertEqual(blocked.returncode, 128, blocked.stderr)
        self.assertIn("Blocked", blocked.stderr)
        self.assertFalse(dest.exists(), "git ran although the guard blocked the clone")


class SelfTest(TI.World):
    def test_the_self_test_proves_the_link_and_that_verify_catches_a_foreign_git_there(self) -> None:
        ships_shim(self.source)
        lines: list[str] = []
        rc = T.self_test(lines.append, timeout=TIMEOUT, minimal_path=False, source=self.source)
        text = "\n".join(lines)
        self.assertEqual(rc, 0, text)
        self.assertIn("self-test PASS", text)
        self.assertIn("with a foreign git where the shim link belongs, expect FAIL on tools", text)
        self.assertRegex(text, r"FAIL\s+tools\s+git shim link")


if __name__ == "__main__":
    unittest.main()
