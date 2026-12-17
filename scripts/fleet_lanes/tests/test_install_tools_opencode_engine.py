"""OpenCode under the installer: the config root follows XDG_CONFIG_HOME the way OpenCode does, a second engine on the
host gets the same plugin entry in its own opencode.json (one table row per engine), and `verify opencode` says what it
proved and what it did not (AFC-1020).  Everything runs against a fake home inside a TemporaryDirectory, and every
config root is built with an explicit environment, never with the process's own.

    cd scripts && python3 -m unittest fleet_lanes.tests.test_install_tools_opencode_engine -v
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from fleet_lanes import install_tools as T
from fleet_lanes.tests import hermetic
from fleet_lanes.tests import test_install_tools as TI

TIMEOUT = TI.TIMEOUT
SCRIPTS_DIR = TI.SCRIPTS_DIR
OTHER_PLUGIN = "opencode-mobile@latest"


def by_name(checks: list, name: str) -> list:
    return [c for c in checks if c.name == name]


def one(checks: list, name: str) -> T.Check:
    rows = by_name(checks, name)
    if len(rows) != 1:
        raise AssertionError(f"expected one {name!r} row, got:\n" + "\n".join(c.line() for c in checks))
    return rows[0]


class PathsFollowXdg(unittest.TestCase):
    def test_unset_or_empty_keeps_the_home_config(self) -> None:
        self.assertEqual(T.make_paths("/h", env={}).opencode_config, "/h/.config/opencode/opencode.json")
        self.assertEqual(T.make_paths("/h", env={"XDG_CONFIG_HOME": ""}).opencode_config, "/h/.config/opencode/opencode.json")
        self.assertEqual(T.Paths(home="/h", stable="/s").opencode_config, "/h/.config/opencode/opencode.json")
        self.assertEqual(T.make_paths("/h").opencode_config_dir, "/h/.config/opencode")

    def test_an_absolute_root_moves_the_config_the_way_opencode_reads_it(self) -> None:
        paths = T.make_paths("/h", env={"XDG_CONFIG_HOME": "/x/config"})
        self.assertEqual(paths.opencode_config, "/x/config/opencode/opencode.json")
        self.assertEqual(paths.opencode_config_dir, "/x/config/opencode")
        self.assertEqual(paths.home, "/h")  # the home, the stable dir and the apps folder do not move
        self.assertEqual(T.host_paths("/h", env={"XDG_CONFIG_HOME": "/x/config"}).opencode_config, "/x/config/opencode/opencode.json")

    def test_a_relative_root_is_invalid_and_ignored(self) -> None:
        """The XDG base directory specification:  a relative path is not a root, and one that moved with the working
        directory would make the installer write wherever it was started."""
        self.assertEqual(T.make_paths("/h", env={"XDG_CONFIG_HOME": "config"}).opencode_config, "/h/.config/opencode/opencode.json")


class EngineWorld(TI.World):
    """The account's own OpenCode is installed, the stable copy is in place, and the host has the folder a second
    engine keeps its config in."""

    def setUp(self) -> None:
        super().setUp()
        (self.home / ".config" / "opencode").mkdir(parents=True)
        self.config = Path(self.paths.opencode_config)
        self.config.write_text(json.dumps({"plugins": [OTHER_PLUGIN], "theme": "dark"}, indent=2) + "\n", encoding="utf-8")
        self.apps = Path(self.paths.apps_dir)
        self.engine_dir = self.apps / "cli-state" / "opencode" / "config" / "opencode"
        self.engine_config = self.engine_dir / "opencode.json"
        self.engine_home = self.apps / "runtime" / "botfleet-server" / "home"
        res = T.apply_tools(self.source, self.paths, timeout=TIMEOUT, probes=False)
        self.assertTrue(res.ok, res)

    def add_engine(self, config: object | None = None) -> None:
        """The second engine's config root and HOME, as a BotFleet-launched `opencode serve --service` leaves them:  a
        folder with `service.json`, an opencode.json only when `config` is given, and a HOME with no mode file."""
        self.engine_dir.mkdir(parents=True)
        self.engine_home.mkdir(parents=True)
        (self.engine_dir / "service.json").write_text(json.dumps({"password": "dummy"}) + "\n", encoding="utf-8")
        if config is not None:
            self.engine_config.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    def apply(self, **kw) -> T.Result:
        kw.setdefault("minimal_path", False)
        return T.apply_platform(T.PLATFORMS["opencode"], self.paths, now=lambda: TI.STAMP, timeout=TIMEOUT, shim_proven=True, **kw)

    def verify(self) -> list:
        return T.verify_opencode(self.paths, timeout=TIMEOUT, minimal_path=False)

    def plan_cli(self, *extra: str) -> tuple[int, str]:
        rc, out, err = TI.run_main(
            "plan", "--home", str(self.home), "--source", self.source.scripts_dir, "--sha", TI.SHA, *extra, "opencode"
        )
        self.assertEqual(err, "")
        return rc, out

    def load(self, path: Path) -> dict:
        return json.loads(path.read_text(encoding="utf-8"))

    def backups(self, directory: Path) -> list:
        return sorted(p for p in directory.iterdir() if ".bak-lane-guard-" in p.name)


class TheAccountsWithAnXdgRoot(EngineWorld):
    def setUp(self) -> None:
        super().setUp()
        self.xdg = self.tmp / "xdg-config"
        self.xdg_config = self.xdg / "opencode" / "opencode.json"
        self.xdg_config.parent.mkdir(parents=True)
        self.xdg_config.write_text(json.dumps({"plugins": [OTHER_PLUGIN], "model": "m"}, indent=2) + "\n", encoding="utf-8")
        self.before = self.config.read_bytes()
        self.paths = T.make_paths(str(self.home), env={"XDG_CONFIG_HOME": str(self.xdg)})

    def test_plan_apply_and_verify_follow_the_xdg_file_and_leave_the_home_copy_alone(self) -> None:
        self.assertEqual(self.paths.opencode_config, str(self.xdg_config))
        plan = T.plan_opencode(self.paths)
        self.assertEqual((plan.state, plan.config), ("stale", str(self.xdg_config)))
        res = self.apply()
        self.assertEqual(res.status, "updated", res)
        doc = self.load(self.xdg_config)
        self.assertEqual(doc["plugins"], [OTHER_PLUGIN, self.paths.opencode_plugin_dir])
        self.assertEqual(doc["model"], "m")
        self.assertEqual(self.config.read_bytes(), self.before, "the home's own opencode.json was touched")
        self.assertTrue(res.backup and res.backup.startswith(str(self.xdg_config)))
        self.assertEqual(stat.S_IMODE(os.stat(res.backup).st_mode), 0o600)
        check = one(self.verify(), "plugin entry")
        self.assertEqual(check.status, "PASS", check.line())
        self.assertEqual(self.apply().status, "unchanged")
        self.assertEqual(len(by_name(self.verify(), "engine coverage")), 0)

    def test_a_missing_xdg_root_reads_as_platform_not_installed(self) -> None:
        shutil.rmtree(self.xdg / "opencode")
        plan = T.plan_opencode(self.paths)
        self.assertEqual((plan.state, plan.action), ("skip", "skip"))
        self.assertEqual(plan.reason, f"{self.xdg / 'opencode'} does not exist (platform not installed)")
        self.assertEqual(self.apply().status, "skipped")
        self.assertEqual([c.status for c in self.verify()], ["SKIP"])
        self.assertEqual(self.config.read_bytes(), self.before)

    def test_a_config_resolving_outside_the_xdg_root_is_refused_unless_followed(self) -> None:
        elsewhere = self.tmp / "elsewhere" / "opencode.json"
        elsewhere.parent.mkdir()
        elsewhere.write_text(json.dumps({"plugins": [OTHER_PLUGIN]}) + "\n", encoding="utf-8")
        self.xdg_config.unlink()
        self.xdg_config.symlink_to(elsewhere)
        plan = T.plan_opencode(self.paths)
        self.assertEqual(plan.state, "refuse")
        self.assertIn("outside", plan.reason)
        self.assertIn("--follow-symlinks", plan.reason)
        self.assertEqual(self.apply().status, "refused")
        self.assertFalse(elsewhere.read_text().count(self.paths.opencode_plugin_dir))
        self.assertEqual(self.apply(follow_symlinks=True).status, "updated")
        self.assertEqual(self.load(elsewhere)["plugins"], [OTHER_PLUGIN, self.paths.opencode_plugin_dir])


class AnotherEngineOnTheHost(EngineWorld):
    def test_no_engine_folder_means_no_engine_rows_and_the_plan_says_so(self) -> None:
        self.assertEqual(T.plan_opencode(self.paths).engines, [])
        self.assertFalse(any(c.name.startswith("engine") for c in self.verify()))
        rc, out = self.plan_cli()
        self.assertEqual(rc, 0, out)
        self.assertIn("engine [BotFleet engine]: not on this host", out)
        self.assertIn(str(self.apps / "cli-state" / "opencode" / "config" / "opencode"), out)
        self.assertEqual(len(T.OPENCODE_ENGINES), 1)
        self.assertEqual(T.OPENCODE_ENGINES[0].config_dir, "cli-state/opencode/config/opencode")

    def test_the_engine_is_planned_then_applied_then_verified(self) -> None:
        self.assertEqual(self.apply().status, "updated")  # the account's own entry, before the engine is on the host
        self.assertEqual(T.plan_opencode(self.paths).engines, [])
        self.add_engine()
        plan = T.plan_opencode(self.paths)
        self.assertEqual([(r.root.label, r.state) for r in plan.engines], [("BotFleet engine", "new")])
        self.assertEqual((plan.state, plan.action), ("current", "add"))
        rc, out = self.plan_cli()
        self.assertEqual(rc, 0, out)
        self.assertIn(f"engine [BotFleet engine]  {self.engine_config}  [new]", out)
        res = self.apply()
        self.assertEqual(res.status, "added", res)
        self.assertIn(f"[BotFleet engine] {self.engine_config} (new file)", res.detail)
        self.assertEqual(self.load(self.engine_config), {"plugins": [self.paths.opencode_plugin_dir]})
        self.assertEqual((self.engine_dir / "service.json").read_text(), json.dumps({"password": "dummy"}) + "\n")
        checks = self.verify()
        entry = one(checks, "engine entry")
        self.assertEqual(entry.status, "PASS", entry.line())
        self.assertIn("[BotFleet engine]", entry.detail)
        coverage = one(checks, "engine coverage")
        self.assertEqual(coverage.status, "WARN", coverage.line())
        self.assertIn("always on", coverage.detail)
        self.assertIn(str(self.engine_home / ".config" / "fleet" / "lane-guard-mode"), coverage.detail)
        fires = one(checks, "engine fires")
        self.assertEqual((fires.status, "UNVERIFIED" in fires.detail), ("SKIP", True), fires.line())
        self.assertEqual(one(checks, "plugin entry").status, "PASS")
        self.assertEqual(self.backups(self.engine_dir), [], "a new file needs no backup")
        after = sorted(p.name for p in self.engine_dir.iterdir())
        again = self.apply()
        self.assertEqual(again.status, "unchanged", again)
        self.assertIn(f"[BotFleet engine] {self.engine_config} already lists the plugin", again.detail)
        self.assertEqual(sorted(p.name for p in self.engine_dir.iterdir()), after)

    def test_an_existing_engine_config_keeps_its_keys_and_gets_an_owner_only_backup(self) -> None:
        self.add_engine({"model": "x", "plugins": [OTHER_PLUGIN], "mcp": {"a": {"type": "local"}}})
        os.chmod(self.engine_config, 0o640)
        res = self.apply()
        self.assertEqual(res.status, "updated", res)
        doc = self.load(self.engine_config)
        self.assertEqual(doc["plugins"], [OTHER_PLUGIN, self.paths.opencode_plugin_dir])
        self.assertEqual((doc["model"], doc["mcp"]), ("x", {"a": {"type": "local"}}))
        self.assertEqual(stat.S_IMODE(os.stat(self.engine_config).st_mode), 0o640)
        backups = self.backups(self.engine_dir)
        self.assertEqual(len(backups), 1, "the engine's own file, backed up beside itself")
        self.assertEqual(stat.S_IMODE(os.stat(backups[0]).st_mode), 0o600)
        self.assertEqual(json.loads(backups[0].read_text())["plugins"], [OTHER_PLUGIN])
        self.assertEqual(len(self.backups(self.config.parent)), 1, "and the account's own, once")

    def test_a_mode_file_under_the_engine_home_makes_the_coverage_a_pass(self) -> None:
        self.add_engine()
        mode = self.engine_home / ".config" / "fleet" / "lane-guard-mode"
        mode.parent.mkdir(parents=True)
        mode.write_text("detect\nisolation off\n", encoding="utf-8")
        self.apply()
        coverage = one(self.verify(), "engine coverage")
        self.assertEqual(coverage.status, "PASS", coverage.line())
        self.assertIn(str(mode), coverage.detail)
        self.assertIn("blocked in that engine too", coverage.detail)

    def test_an_engine_home_that_is_not_there_is_said_to_have_no_mode_file(self) -> None:
        self.add_engine()
        shutil.rmtree(self.engine_home)
        coverage = one(self.verify(), "engine coverage")
        self.assertEqual(coverage.status, "WARN", coverage.line())
        self.assertIn(f"the engine's HOME ({self.engine_home}) does not exist", coverage.detail)
        self.assertIn("always on", coverage.detail)

    def test_an_engine_with_no_entry_fails_verify_and_names_the_fix(self) -> None:
        self.add_engine({"plugins": [OTHER_PLUGIN]})
        check = one(self.verify(), "engine entry")
        self.assertEqual(check.status, "FAIL", check.line())
        self.assertIn("no fleet-guard hook entry", check.detail)
        self.assertIn("run `apply opencode`", check.detail)
        rc, out, _ = TI.run_main(
            "verify", "--home", str(self.home), "--timeout", str(TIMEOUT), "--no-minimal-path", "opencode"
        )
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"FAIL\s+opencode\s+engine entry")
        self.assertEqual(self.apply().status, "updated")
        self.assertEqual(one(self.verify(), "engine entry").status, "PASS")

    def test_an_engine_folder_with_no_config_at_all_fails_verify(self) -> None:
        self.add_engine()
        check = one(self.verify(), "engine entry")
        self.assertEqual(check.status, "FAIL", check.line())
        self.assertIn("no opencode.json in", check.detail)
        self.assertIn("no fleet-guard hook is listed for that engine", check.detail)

    def test_a_stale_or_duplicated_engine_entry_fails_verify(self) -> None:
        self.add_engine()
        self.apply()
        for label, plugins in (
            ("stale", ["/tmp/seat-a/apps/lane-tools/opencode-plugin"]),
            ("twice", [self.paths.opencode_plugin_dir, self.paths.opencode_plugin_dir]),
        ):
            with self.subTest(label):
                self.engine_config.write_text(json.dumps({"plugins": plugins}) + "\n", encoding="utf-8")
                check = one(self.verify(), "engine entry")
                self.assertEqual(check.status, "FAIL", check.line())
                self.assertEqual(self.apply().status, "updated")
                self.assertEqual(self.load(self.engine_config)["plugins"], [self.paths.opencode_plugin_dir])

    def test_another_engine_is_one_more_row_and_no_new_code(self) -> None:
        second = T.OpencodeEngine("Other engine", "elsewhere/opencode", "")
        with mock.patch.object(T, "OPENCODE_ENGINES", T.OPENCODE_ENGINES + (second,)):
            other = self.apps / "elsewhere" / "opencode"
            self.assertNotIn(
                "Other engine", [r.root.label for r in T.plan_opencode(self.paths).roots[1:]]
            )
            other.mkdir(parents=True)
            plan = T.plan_opencode(self.paths)
            self.assertEqual([r.root.label for r in plan.engines], ["Other engine"])  # the BotFleet row's folder is absent
            res = self.apply()
            self.assertEqual(res.status, "updated", res)  # the account's own file is updated, the other engine's is new
            self.assertIn(f"[Other engine] {other / 'opencode.json'} (new file)", res.detail)
            self.assertEqual(json.loads((other / "opencode.json").read_text()), {"plugins": [self.paths.opencode_plugin_dir]})
            checks = self.verify()
            coverage = [c for c in checks if c.name == "engine coverage"]
            self.assertEqual([c.status for c in coverage], ["SKIP"])
            self.assertIn("does not say where that engine's HOME is", coverage[0].detail)
            self.assertEqual(one(checks, "engine entry").status, "PASS")

    def test_the_engine_this_session_runs_under_is_planned_once(self) -> None:
        self.add_engine()
        inside = T.make_paths(str(self.home), env={"XDG_CONFIG_HOME": str(self.engine_dir.parent)})
        roots = T.opencode_roots(inside)
        self.assertEqual([(r.label, r.shared) for r in roots], [("", False), ("BotFleet engine", True)])
        plan = T.plan_opencode(inside)
        self.assertEqual(plan.config, str(self.engine_config))
        self.assertEqual((len(plan.roots), [r.label for r in plan.other]), (1, ["BotFleet engine"]))
        self.assertIn("planned once", plan.notes[0])
        res = T.apply_platform(
            T.PLATFORMS["opencode"], inside, now=lambda: TI.STAMP, timeout=TIMEOUT, minimal_path=False, shim_proven=True
        )
        self.assertEqual(res.status, "added", res)
        self.assertNotIn("engine", res.detail)
        checks = T.verify_opencode(inside, timeout=TIMEOUT, minimal_path=False)
        self.assertEqual(by_name(checks, "engine entry"), [])
        self.assertEqual(one(checks, "plugin entry").status, "PASS")
        self.assertEqual(one(checks, "engine coverage").status, "WARN")
        self.assertEqual(one(checks, "engine fires").status, "SKIP")

    def test_one_root_refusing_does_not_hold_the_other_back(self) -> None:
        self.add_engine()
        self.engine_config.write_text("{broken", encoding="utf-8")
        res = self.apply()
        self.assertEqual(res.status, "refused", res)
        self.assertIn("is not valid JSON", res.detail)
        self.assertIn(f"{self.config} (backup", res.detail)
        self.assertEqual(self.load(self.config)["plugins"], [OTHER_PLUGIN, self.paths.opencode_plugin_dir])
        self.assertEqual(self.engine_config.read_text(), "{broken")
        self.assertEqual(one(self.verify(), "plugin entry").status, "PASS")
        self.assertEqual(one(self.verify(), "engine entry").status, "FAIL")
        # and the other way round: the account's own file is broken, the engine's is written
        self.config.write_text("{broken", encoding="utf-8")
        self.engine_config.write_text(json.dumps({"plugins": [OTHER_PLUGIN]}) + "\n", encoding="utf-8")
        res = self.apply()
        self.assertEqual(res.status, "refused", res)
        self.assertIn(f"[BotFleet engine] {self.engine_config} (backup", res.detail)
        self.assertEqual(self.load(self.engine_config)["plugins"], [OTHER_PLUGIN, self.paths.opencode_plugin_dir])

    def test_without_the_account_s_own_platform_the_engine_is_still_applied_and_verified(self) -> None:
        self.add_engine()
        shutil.rmtree(self.home / ".config" / "opencode")
        plan = T.plan_opencode(self.paths)
        self.assertEqual((plan.state, plan.action), ("skip", "add"))
        self.assertEqual(T.plan_platform(T.PLATFORMS["opencode"], self.paths).action, "add")
        res = self.apply()
        self.assertEqual(res.status, "added", res)
        self.assertTrue(self.engine_config.is_file())
        checks = self.verify()
        self.assertEqual([c.status for c in by_name(checks, "platform")], ["SKIP"])
        self.assertEqual(one(checks, "engine entry").status, "PASS")

    def test_an_unguarded_engine_fails_verify_even_when_the_plugin_is_missing(self) -> None:
        self.add_engine()
        os.unlink(Path(self.paths.opencode_plugin))
        checks = self.verify()
        self.assertEqual([(c.name, c.status) for c in checks][:1], [("plugin file", "SKIP")])
        entry = one(checks, "engine entry")
        self.assertEqual(entry.status, "FAIL", entry.line())
        self.assertIn("run `apply tools`, then `apply opencode`", entry.detail)
        self.assertIn("no fleet-guard hook is listed", entry.detail)


class TruthfulAboutFiring(TI.World):
    def setUp(self) -> None:
        super().setUp()
        (self.home / ".config" / "opencode").mkdir(parents=True)
        self.config = Path(self.paths.opencode_config)
        self.config.write_text(json.dumps({"plugins": [OTHER_PLUGIN]}) + "\n", encoding="utf-8")
        res = T.apply_tools(self.source, self.paths, timeout=TIMEOUT, probes=False)
        self.assertTrue(res.ok, res)

    def wired(self) -> list[tuple[str, bool, str]]:
        return T.opencode_wiring(T.render_opencode_plugin())

    def test_the_rendered_plugin_is_wired_hook_to_guard_to_fleet_hook(self) -> None:
        self.assertEqual([(label, holds) for label, holds, _missing in self.wired()], [
            ("wiring: hook calls guard", True),
            ("wiring: guard runs hook", True),
        ])

    def test_the_wiring_check_follows_a_rename_and_fails_only_when_the_wiring_is_gone(self) -> None:
        text = T.render_opencode_plugin()
        renamed = text.replace("runGuard", "decideCommand").replace("guardCommand", "hookPath")
        self.assertNotEqual(renamed, text)
        self.assertEqual([holds for _label, holds, _missing in T.opencode_wiring(renamed)], [True, True])
        for label, before, after, expected in (
            ("no execute.before registration", 'ctx.tool.hook("execute.before"', 'ctx.tool.hook("execute.after"', [False, False]),
            ("the hook awaits no guard", "reason = await runGuard(", "reason = runGuard(", [False, False]),
            ("the hook does not throw", "if (reason) throw new Error(reason);", "if (reason) console.error(reason);", [False, True]),
            ("the guard spawns something else", 'spawn(guardCommand, ["--format", "claude"]', 'spawn("true", ["--format", "claude"]', [True, False]),
            ("the hook path is not derived from the plugin file", '"..", "fleet-guard-hook")', '"..", "other-hook")', [True, False]),
            ("another format", '["--format", "claude"]', '["--format", "muse"]', [True, False]),
        ):
            with self.subTest(label):
                self.assertIn(before, text)
                broken = text.replace(before, after)
                self.assertEqual([holds for _l, holds, _m in T.opencode_wiring(broken)], expected)

    def test_verify_fails_when_the_installed_plugin_lost_its_hook(self) -> None:
        T.apply_platform(T.PLATFORMS["opencode"], self.paths, now=lambda: TI.STAMP, timeout=TIMEOUT, minimal_path=False, shim_proven=True)
        plugin = Path(self.paths.opencode_plugin)
        text = plugin.read_text(encoding="utf-8").replace('ctx.tool.hook("execute.before"', 'ctx.tool.hook("execute.after"')
        plugin.write_text(text, encoding="utf-8")
        checks = T.verify_opencode(self.paths, timeout=TIMEOUT, minimal_path=False)
        self.assertEqual(one(checks, "plugin file").status, "FAIL")
        self.assertEqual(one(checks, "wiring: hook calls guard").status, "FAIL")
        self.assertEqual(one(checks, "wiring: guard runs hook").status, "FAIL")  # with no hook, nothing awaits the guard

    def test_the_fires_row_is_a_skip_that_says_what_was_proven_by_hand_and_what_was_not(self) -> None:
        T.apply_platform(T.PLATFORMS["opencode"], self.paths, now=lambda: TI.STAMP, timeout=TIMEOUT, minimal_path=False, shim_proven=True)
        fires = one(T.verify_opencode(self.paths, timeout=TIMEOUT, minimal_path=False), "fires")
        self.assertEqual(fires.status, "SKIP")
        for needle in ("UNVERIFIED by this command", "no OpenCode session to start", "does not load the plugin",
                       "proven by hand, not by this command", "2026-10-22", "2026-12-17", "process listing"):
            self.assertIn(needle, fires.detail, needle)
        self.assertNotIn("on this host", fires.detail)  # a claim about whichever host prints it

    def test_the_platform_text_carries_the_same_dates_and_the_engines(self) -> None:
        platform = T.PLATFORMS["opencode"]
        joined = " ".join(platform.unverified)
        self.assertIn("2026-10-22", joined)
        self.assertIn("2026-12-17", joined)
        self.assertIn("proven by hand, not on every host", joined)
        self.assertIn("OPENCODE_ENGINES", " ".join(platform.notes))
        self.assertIn("XDG_CONFIG_HOME", " ".join(platform.notes))
        self.assertIn("2026-12-17", T.NEXT_STEPS["opencode"])


class HermeticConfigRoot(unittest.TestCase):
    def test_a_config_root_in_the_environment_is_cleared_with_the_fleet_roots(self) -> None:
        self.assertIn("XDG_CONFIG_HOME", hermetic.OTHER_LOCATION_VARS)
        self.assertIn("XDG_CONFIG_HOME", hermetic.LOCATION_VARS)
        self.assertNotIn("XDG_CONFIG_HOME", hermetic.FLEET_ROOT_VARS)  # the FLEET_ audit stays a FLEET_ audit
        self.assertEqual(hermetic.clear({"XDG_CONFIG_HOME": "/x", "HOME": "/h", "AGENT_SEAT": "CLAUDE"}), ["XDG_CONFIG_HOME"])
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/nonexistent/live-config"}):
            self.assertEqual(hermetic.leaked(), ["XDG_CONFIG_HOME"])
            with hermetic.without_fleet_roots():
                self.assertIsNone(os.environ.get("XDG_CONFIG_HOME"))
                self.assertEqual(hermetic.leaked(), [])
            self.assertEqual(os.environ["XDG_CONFIG_HOME"], "/nonexistent/live-config")
        self.assertEqual(hermetic.leaked(), [])

    def test_importing_the_tests_package_clears_a_config_root_the_caller_set(self) -> None:
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONDONTWRITEBYTECODE": "1", "XDG_CONFIG_HOME": "/nonexistent/live-config"}
        code = (
            "import os, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import fleet_lanes.tests as t\n"
            "print(sorted(t.hermetic.CLEARED_AT_IMPORT))\n"
            "print(repr(os.environ.get('XDG_CONFIG_HOME')))\n"
        )
        run = subprocess.run([sys.executable, "-B", "-c", code, str(SCRIPTS_DIR)], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.splitlines(), ["['XDG_CONFIG_HOME']", "None"])


if __name__ == "__main__":
    unittest.main()
