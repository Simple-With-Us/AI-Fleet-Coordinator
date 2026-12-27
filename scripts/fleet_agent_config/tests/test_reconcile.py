"""Tests for the agent-config reconciler.

Run from scripts/:

    python3 -m unittest fleet_agent_config.tests.test_reconcile -v

Every home is a temporary directory.  Nothing here passes --apply to a real host.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from fleet_lanes import install_mcp as mcp
from fleet_lanes import install_tools as tools

from fleet_agent_config.__main__ import main
from fleet_agent_config.reconcile import (
    _RAG_BLOCK_MARKER,
    _RAG_CONFIGS,
    Finding,
    UsageError,
    _assigned_recall,
    _default_hooks,
    _default_recall,
    _env_for,
    check_hooks,
    reconcile,
)

_SCRIPTS = Path(__file__).resolve().parents[2]


def _load_doctor():
    spec = importlib.util.spec_from_file_location(
        "doctor_for_agent_config", _SCRIPTS / "fleet-tools-doctor.py"
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load fleet-tools-doctor.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _files(root: Path) -> list[str]:
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())


class TempHome(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / "home"
        self.home.mkdir()

    def status(self, result, surface: str, name: str) -> str:
        matches = [
            item for item in result.findings if item.surface == surface and item.name == name
        ]
        self.assertEqual(len(matches), 1, (surface, name, result.findings))
        return matches[0].status


class SymlinkedAppsRootTests(TempHome):
    """A host whose `~/apps` is a symlink into the volume (AFC-985).

    The sanctioned server layout keeps the home's `apps` folder as a symlink,
    so one directory had two spellings.  The mover names the volume and the
    doctor does not, so the writer and the checker disagreed about the hook
    command and no apply could settle the row.  Both now resolve the root
    through its real path.
    """

    def setUp(self) -> None:
        super().setUp()
        self.volume = Path(self._tmp.name) / "volume"
        self.apps = self.volume / "apps"
        self.apps.mkdir(parents=True)
        (self.home / "apps").symlink_to(self.apps)
        for name in (".claude", ".codex", ".grok", ".gemini", ".cursor", ".zcode"):
            (self.home / name).mkdir()

    def test_the_mover_and_the_doctor_render_the_same_hook_command(self) -> None:
        """The writer half names the volume; the doctor half does not."""
        mover = {"FLEET_APPS_ROOT": str(self.apps)}
        doctor = {"FLEET_SERVER_VOLUME": str(self.volume)}

        mover_paths = tools.host_paths(str(self.home), env=mover)
        doctor_paths = tools.host_paths(str(self.home), env=doctor)

        self.assertEqual(mover_paths.apps_dir, doctor_paths.apps_dir)
        self.assertEqual(
            tools.fleet_hook_command(mover_paths, "claude"),
            tools.fleet_hook_command(doctor_paths, "claude"),
        )

    def test_the_reader_resolves_the_same_root_under_both_environments(self) -> None:
        """The reader that the doctor uses agrees with the writer."""
        mover = {"FLEET_APPS_ROOT": str(self.apps)}
        doctor = {"FLEET_SERVER_VOLUME": str(self.volume)}

        self.assertEqual(
            tools.host_apps_root(str(self.home), env=mover),
            tools.host_apps_root(str(self.home), env=doctor),
        )
        self.assertEqual(
            tools.host_apps_root(str(self.home), env=doctor),
            os.path.realpath(str(self.apps)),
        )

    def test_the_two_environments_produce_the_same_findings(self) -> None:
        """The doctor's check and the mover's reconcile agree row for row."""
        mover = {"FLEET_APPS_ROOT": str(self.apps)}
        doctor = {"FLEET_SERVER_VOLUME": str(self.volume)}

        mover_rows = [
            (f.surface, f.name, f.status, f.detail) for f in check_hooks(str(self.home), mover)
        ]
        doctor_rows = [
            (f.surface, f.name, f.status, f.detail) for f in check_hooks(str(self.home), doctor)
        ]

        self.assertEqual(mover_rows, doctor_rows)
        self.assertTrue(mover_rows, "the check produced no rows to compare")


class CheckOnlyTests(TempHome):
    def test_empty_home_is_clean_and_writes_nothing(self) -> None:
        before = _files(self.home)
        result = reconcile(str(self.home))
        self.assertTrue(result.ok, result.summary())
        self.assertEqual(result.mode, "check")
        self.assertEqual(result.applied, [])
        self.assertEqual(_files(self.home), before)
        self.assertTrue(any(item.status == "skip" for item in result.findings))
        self.assertNotIn("drift", {item.status for item in result.findings})

    def test_check_does_not_call_an_installer(self) -> None:
        (self.home / ".fx").mkdir()
        with mock.patch("fleet_agent_config.reconcile.subprocess.run") as run:
            with mock.patch("fleet_agent_config.reconcile.rules.main") as rules_main:
                result = reconcile(str(self.home))
        run.assert_not_called()
        rules_main.assert_not_called()
        self.assertFalse(result.ok)
        self.assertEqual(self.status(result, "skills", "fx"), "drift")
        self.assertEqual(_files(self.home), [])

    def test_owner_files_stay_report_only_under_apply(self) -> None:
        claude = self.home / ".claude"
        claude.mkdir()
        (claude / "CLAUDE.md").write_text("owner text\n")
        agents = self.home / "AGENTS.md"
        agents.write_text("owner text\n")
        called: list[str] = []

        def rules_runner(home: str, platform: str, env: dict) -> int:
            called.append(platform)
            return 0

        before = {path.name: path.read_bytes() for path in (claude / "CLAUDE.md", agents)}
        result = reconcile(
            str(self.home),
            apply=True,
            runners={
                "rules": rules_runner,
                "skills": lambda *_: 0,
                "hooks": lambda *_: 0,
                "mcp": lambda *_: 0,
                "recall": lambda *_: 0,
            },
        )
        self.assertEqual(self.status(result, "rules", "claude"), "report-only")
        self.assertEqual(self.status(result, "rules", "home-agents"), "report-only")
        self.assertNotIn("claude", called)
        self.assertNotIn("home-agents", called)
        self.assertEqual((claude / "CLAUDE.md").read_bytes(), before["CLAUDE.md"])
        self.assertEqual(agents.read_bytes(), before["AGENTS.md"])
        self.assertTrue(
            all(
                not item.startswith("rules:claude") and not item.startswith("rules:home-agents")
                for item in result.applied
            )
        )

    def test_malformed_markers_are_refused_and_not_applied(self) -> None:
        codex = self.home / ".codex"
        codex.mkdir()
        target = codex / "AGENTS.md"
        target.write_text("<!-- fleet-lane-map:begin v2 -->\nstill open\n")
        called: list[str] = []

        def rules_runner(home: str, platform: str, env: dict) -> int:
            called.append(platform)
            return 0

        result = reconcile(
            str(self.home),
            apply=True,
            runners={
                "rules": rules_runner,
                "skills": lambda *_: 0,
                "hooks": lambda *_: 0,
                "mcp": lambda *_: 0,
                "recall": lambda *_: 0,
            },
        )
        self.assertEqual(self.status(result, "rules", "codex"), "refused")
        self.assertNotIn("codex", called)
        self.assertEqual(
            target.read_text(encoding="utf-8"), "<!-- fleet-lane-map:begin v2 -->\nstill open\n"
        )
        self.assertFalse(result.ok)

    def test_json_envelope(self) -> None:
        result = reconcile(str(self.home))
        payload = result.as_dict()
        self.assertEqual(payload["schema"], 1)
        self.assertEqual(payload["mode"], "check")
        self.assertEqual(payload["ok"], True)
        self.assertIsInstance(payload["findings"], list)
        self.assertEqual(
            set(payload["findings"][0]),
            {"surface", "name", "status", "detail"},
        )

    def test_usage_rejects_an_unusable_home(self) -> None:
        buf = io.StringIO()
        with mock.patch("sys.stderr", buf):
            self.assertEqual(main(["reconcile", "--home", ""]), 64)
            self.assertEqual(main(["reconcile", "--home", "/"]), 64)
            self.assertEqual(main(["reconcile", "--home", str(self.home / "missing")]), 64)
        with self.assertRaises(UsageError):
            reconcile("  ")

    def test_default_command_is_check(self) -> None:
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            code = main(["--home", str(self.home), "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["mode"], "check")
        self.assertTrue(payload["ok"])


class ApplyContractTests(TempHome):
    def test_cursor_hooks_drift_asks_for_apply_without_verify(self) -> None:
        (self.home / ".cursor").mkdir()
        seen: list[list[str]] = []

        def hooks_runner(home: str, platform: str, env: dict) -> int:
            seen.append(["apply", platform, "--home", home, "--no-verify"])
            return 0

        result = reconcile(
            str(self.home),
            apply=True,
            runners={
                "hooks": hooks_runner,
                "skills": lambda *_: 0,
                "rules": lambda *_: 0,
                "mcp": lambda *_: 0,
                "recall": lambda *_: 0,
            },
        )
        self.assertIn(["apply", "cursor", "--home", str(self.home), "--no-verify"], seen)
        self.assertIn("hooks:cursor", result.applied)

    def test_default_hooks_runner_passes_no_verify(self) -> None:
        with mock.patch("fleet_agent_config.reconcile.tools.main", return_value=0) as install:
            code = _default_hooks(str(self.home), "cursor", {"HOME": str(self.home)})
        self.assertEqual(code, 0)
        argv = install.call_args.args[0]
        self.assertEqual(argv, ["apply", "cursor", "--home", str(self.home), "--no-verify"])

    def test_recall_drift_records_the_hooks_installer(self) -> None:
        claude = self.home / ".claude"
        claude.mkdir()
        with mock.patch("fleet_agent_config.reconcile.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0)
            code = _default_recall(str(self.home), {"HOME": str(self.home), "PATH": "/usr/bin"})
        self.assertEqual(code, 0)
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], "bash")
        self.assertTrue(argv[1].endswith("install-fleet-rag.sh"))
        self.assertEqual(argv[2:], ["--hooks"])
        self.assertEqual(run.call_args.kwargs["env"]["HOME"], str(self.home))
        self.assertEqual(run.call_args.kwargs["env"]["FLEET_RAG_SKIP_ABSENT_GEMINI"], "1")

    def test_recall_mcp_drift_does_not_request_hooks(self) -> None:
        (self.home / ".claude.json").write_text("{}\n", encoding="utf-8")
        with mock.patch("fleet_agent_config.reconcile.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0)
            result = reconcile(str(self.home), apply=True)
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], "bash")
        self.assertTrue(argv[1].endswith("install-fleet-rag.sh"))
        self.assertNotIn("--hooks", argv)
        self.assertEqual(run.call_args.kwargs["env"]["FLEET_AGENT_CONFIG_RECALL_HOOKS"], "0")
        self.assertEqual(run.call_args.kwargs["env"]["FLEET_RAG_SKIP_ABSENT_GEMINI"], "1")
        self.assertIn("recall", result.applied)
        self.assertFalse((self.home / ".gemini").exists())
        self.assertFalse((self.home / ".claude").exists())

    def test_recall_apply_leaves_an_absent_gemini_home_absent(self) -> None:
        (self.home / ".claude.json").write_text("{}\n", encoding="utf-8")
        result = reconcile(
            str(self.home),
            apply=True,
            env={"HOME": str(self.home), "PATH": os.environ.get("PATH", "/usr/bin")},
        )
        self.assertFalse((self.home / ".gemini").exists())
        self.assertFalse((self.home / ".claude").exists())
        self.assertEqual(self.status(result, "recall-mcp", ".claude.json"), "current")
        self.assertTrue(result.ok, result.summary())

    def test_recall_hooks_drift_uses_the_injected_runner_once(self) -> None:
        (self.home / ".claude").mkdir()
        calls: list[str] = []

        def recall(home: str, env: dict) -> int:
            calls.append(env["HOME"])
            return 0

        result = reconcile(
            str(self.home),
            apply=True,
            runners={
                "recall": recall,
                "skills": lambda *_: 0,
                "rules": lambda *_: 0,
                "hooks": lambda *_: 0,
                "mcp": lambda *_: 0,
            },
        )
        self.assertEqual(calls, [str(self.home)])
        self.assertIn("recall", result.applied)
        self.assertEqual(self.status(result, "recall-hooks", "claude"), "drift")

    def test_invalid_settings_with_current_hook_files_is_not_rewritten(self) -> None:
        claude = self.home / ".claude"
        hooks = claude / "hooks"
        hooks.mkdir(parents=True)
        for name in (
            "fleet-recall-session-start.sh",
            "fleet-recall-stop.py",
            "fleet-recall-prompt-gate.py",
        ):
            source = (_SCRIPTS / "hooks" / name).read_bytes()
            (hooks / name).write_bytes(source)
        settings = claude / "settings.json"
        settings.write_text("{", encoding="utf-8")
        calls: list[str] = []

        def recall(home: str, env: dict) -> int:
            calls.append("recall")
            return 0

        result = reconcile(
            str(self.home),
            apply=True,
            runners={
                "recall": recall,
                "skills": lambda *_: 0,
                "rules": lambda *_: 0,
                "hooks": lambda *_: 0,
                "mcp": lambda *_: 0,
            },
        )
        self.assertEqual(self.status(result, "recall-hooks", "claude"), "refused")
        self.assertEqual(calls, [])
        self.assertEqual(settings.read_text(encoding="utf-8"), "{")

    def test_a_foreign_fleet_recall_entry_is_report_only(self) -> None:
        cursor = self.home / ".cursor"
        cursor.mkdir()
        mcp_file = cursor / "mcp.json"
        mcp_file.write_text(
            json.dumps({"mcpServers": {"fleet-recall": {"command": "other", "args": ["x"]}}}),
            encoding="utf-8",
        )
        calls: list[str] = []

        def recall(home: str, env: dict) -> int:
            calls.append("recall")
            return 0

        result = reconcile(
            str(self.home),
            apply=True,
            runners={
                "recall": recall,
                "skills": lambda *_: 0,
                "rules": lambda *_: 0,
                "hooks": lambda *_: 0,
                "mcp": lambda *_: 0,
            },
        )
        self.assertEqual(self.status(result, "recall-mcp", ".cursor/mcp.json"), "report-only")
        self.assertEqual(calls, [])
        self.assertIn("other", mcp_file.read_text(encoding="utf-8"))

    def test_scoped_env_drops_roots_outside_a_stand_in_home(self) -> None:
        env = _env_for(
            str(self.home),
            {
                "HOME": "/tmp/somewhere-else",
                "PATH": "/usr/bin",
                "FLEET_APPS_ROOT": "/opt/fleet-apps",
                "FLEET_CODE_ROOT": "/opt/code",
                "FLEET_SERVER_VOLUME": "/srv/volume",
            },
        )
        self.assertEqual(env["HOME"], str(self.home))
        self.assertEqual(env["PATH"], "/usr/bin")
        for key in ("FLEET_APPS_ROOT", "FLEET_CODE_ROOT", "FLEET_SERVER_VOLUME"):
            self.assertNotIn(key, env)

    def test_scoped_env_keeps_roots_when_checking_the_process_home(self) -> None:
        real = os.path.realpath(os.path.expanduser("~"))
        env = _env_for(
            real, {"HOME": real, "FLEET_APPS_ROOT": "/opt/fleet-apps", "PATH": "/usr/bin"}
        )
        self.assertEqual(env["FLEET_APPS_ROOT"], "/opt/fleet-apps")


class ManagedRecallTests(TempHome):
    """A host whose ``recall`` command is the fleet-cli managed wrapper, not this repo's link."""

    @staticmethod
    def _managed_wrapper(path: Path) -> None:
        path.write_text(
            "#!/usr/bin/python3 -I\n# fleet-cli managed wrapper v1\nimport os, sys\n",
            encoding="utf-8",
        )

    def _write_bin_recall(self, make) -> Path:
        bin_dir = self.home / ".local" / "bin"
        bin_dir.mkdir(parents=True)
        path = bin_dir / "recall"
        make(path)
        return path

    @staticmethod
    def _runners(calls: list[str]) -> dict:
        def recall(home: str, env: dict) -> int:
            calls.append("recall")
            return 0

        return {
            "recall": recall,
            "skills": lambda *_: 0,
            "rules": lambda *_: 0,
            "hooks": lambda *_: 0,
            "mcp": lambda *_: 0,
        }

    def _recall_mcp(self, result, name: str) -> Finding:
        matches = [i for i in result.findings if i.surface == "recall-mcp" and i.name == name]
        self.assertEqual(len(matches), 1, (name, result.findings))
        return matches[0]

    def test_a_broken_settings_json_is_refused_under_the_managed_wrapper(self) -> None:
        """A settings.json that cannot be parsed breaks every hook on the host,
        not only the recall ones, so the managed wrapper must not hide it as a
        skip: it stays refused with the real diagnosis."""
        self._write_bin_recall(self._managed_wrapper)
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "settings.json").write_text("{not json", encoding="utf-8")
        result = reconcile(str(self.home))
        finding = self.status(result, "recall-hooks", "claude")
        self.assertEqual(finding, "refused")
        self.assertFalse(result.ok, result.summary())

    def test_an_unreadable_settings_file_says_so_and_not_that_the_json_is_bad(self) -> None:
        """A settings.json that cannot be opened is a permission or a race, not
        a JSON syntax error, so the detail must name the cause."""
        self._write_bin_recall(self._managed_wrapper)
        (self.home / ".claude").mkdir()
        settings = self.home / ".claude" / "settings.json"
        settings.write_text("{}", encoding="utf-8")
        settings.chmod(0o000)
        self.addCleanup(settings.chmod, 0o600)
        try:
            settings.read_bytes()
        except PermissionError:
            pass
        else:
            self.skipTest("this user can read a file with no permissions")
        result = reconcile(str(self.home))
        finding = self.status(result, "recall-hooks", "claude")
        self.assertEqual(finding, "refused")
        detail = [i for i in result.findings if i.surface == "recall-hooks"][0].detail
        self.assertNotIn("not valid JSON", detail)
        self.assertIn("not readable", detail)

    def test_oserror_without_strerror_falls_back_to_the_exception_text(self) -> None:
        self._write_bin_recall(self._managed_wrapper)
        (self.home / ".claude").mkdir()
        settings = self.home / ".claude" / "settings.json"
        settings.write_text("{}", encoding="utf-8")
        original_open = open

        def unreadable(path, *args, **kwargs):
            if os.fspath(path) == str(settings):
                raise OSError("simulated read failure")
            return original_open(path, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=unreadable):
            result = reconcile(str(self.home))
        self.assertEqual(self.status(result, "recall-hooks", "claude"), "refused")
        detail = [i for i in result.findings if i.surface == "recall-hooks"][0].detail
        self.assertIn("simulated read failure", detail)
        self.assertNotIn("None", detail)

    def test_a_settings_file_that_is_not_utf8_says_so(self) -> None:
        self._write_bin_recall(self._managed_wrapper)
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "settings.json").write_bytes(b"\xff\xfe not utf-8")
        result = reconcile(str(self.home))
        finding = self.status(result, "recall-hooks", "claude")
        self.assertEqual(finding, "refused")
        detail = [i for i in result.findings if i.surface == "recall-hooks"][0].detail
        self.assertIn("not valid UTF-8", detail)

    def test_settings_json_hooks_that_are_not_an_object_are_refused_when_managed(self) -> None:
        self._write_bin_recall(self._managed_wrapper)
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "settings.json").write_text('{"hooks": []}\n', encoding="utf-8")
        result = reconcile(str(self.home))
        finding = self.status(result, "recall-hooks", "claude")
        self.assertEqual(finding, "refused")
        self.assertFalse(result.ok, result.summary())

    def test_a_missing_local_recall_server_is_a_skip_not_drift(self) -> None:
        self._write_bin_recall(self._managed_wrapper)
        (self.home / ".claude.json").write_text("{}\n", encoding="utf-8")
        (self.home / ".codex").mkdir()
        (self.home / ".codex" / "config.toml").write_text('model = "x"\n', encoding="utf-8")
        (self.home / ".claude").mkdir()
        result = reconcile(str(self.home))
        for name in (".claude.json", ".codex/config.toml"):
            finding = self._recall_mcp(result, name)
            self.assertEqual(finding.status, "skip", (name, result.findings))
            self.assertIn("fleet-cli managed wrapper", finding.detail)
        # A config the platform does not have stays "file absent"; it is not drift either.
        self.assertEqual(self._recall_mcp(result, ".grok/config.toml").status, "skip")
        self.assertEqual(self.status(result, "recall-hooks", "claude"), "skip")
        self.assertNotIn(
            "drift", {i.status for i in result.findings if i.surface.startswith("recall")}
        )

    def test_apply_leaves_the_wrapper_and_never_runs_the_recall_installer(self) -> None:
        wrapper = self._write_bin_recall(self._managed_wrapper)
        (self.home / ".claude.json").write_text("{}\n", encoding="utf-8")
        (self.home / ".claude").mkdir()
        before = wrapper.read_bytes()
        calls: list[str] = []
        result = reconcile(str(self.home), apply=True, runners=self._runners(calls))
        self.assertEqual(calls, [])
        self.assertNotIn("recall", result.applied)
        self.assertFalse(wrapper.is_symlink())
        self.assertEqual(wrapper.read_bytes(), before)
        self.assertFalse((self.home / "apps").exists())

    def test_a_registration_that_is_present_still_reads_current(self) -> None:
        self._write_bin_recall(self._managed_wrapper)
        server = str(self.home / "apps" / "fleet-rag" / "fleet-recall-mcp.py")
        (self.home / ".claude.json").write_text(
            json.dumps({"mcpServers": {"fleet-recall": {"command": "python3", "args": [server]}}}),
            encoding="utf-8",
        )
        result = reconcile(str(self.home))
        self.assertEqual(self._recall_mcp(result, ".claude.json").status, "current")

    def test_an_invalid_claude_settings_file_is_a_refusal_even_when_managed(self) -> None:
        # A settings.json that cannot be parsed breaks every hook on the host,
        # not only the recall ones, so the managed wrapper must not hide it
        # behind its own detail: the row stays refused with the real cause.
        self._write_bin_recall(self._managed_wrapper)
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "settings.json").write_text("{", encoding="utf-8")
        result = reconcile(str(self.home))
        self.assertEqual(self.status(result, "recall-hooks", "claude"), "refused")
        self.assertEqual(
            {i.status for i in result.findings if i.surface.startswith("recall-hooks")},
            {"refused"},
        )
        self.assertFalse(result.ok, result.summary())

    def test_a_present_settings_file_without_the_hooks_is_a_skip(self) -> None:
        # settings.json exists and parses, the branch the absent-file tests never reach.
        self._write_bin_recall(self._managed_wrapper)
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "settings.json").write_text(
            json.dumps({"hooks": {"Stop": []}}), encoding="utf-8"
        )
        result = reconcile(str(self.home))
        self.assertEqual(self.status(result, "recall-hooks", "claude"), "skip")
        # The recall surfaces carry no drift: the managed wrapper serves recall
        # from the hosted route, and a settings file without the hooks is a
        # standing skip.  The skills and hooks surfaces are their own drift on a
        # home that has no installed skills, which this row does not speak for.
        self.assertNotIn(
            "drift", {i.status for i in result.findings if i.surface.startswith("recall")}
        )
        payload = result.as_dict()
        self.assertEqual(set(payload["findings"][0]), {"surface", "name", "status", "detail"})

    def test_without_the_wrapper_a_present_settings_file_without_the_hooks_is_drift(self) -> None:
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "settings.json").write_text(
            json.dumps({"hooks": {"Stop": []}}), encoding="utf-8"
        )
        result = reconcile(str(self.home))
        self.assertEqual(self.status(result, "recall-hooks", "claude"), "drift")
        finding = [i for i in result.findings if i.surface == "recall-hooks"][0]
        self.assertIn("missing SessionStart", finding.detail)
        self.assertIn("UserPromptSubmit", finding.detail)

    def test_a_linked_recall_command_is_not_the_managed_wrapper(self) -> None:
        self._write_bin_recall(lambda path: os.symlink("/opt/fleet-rag/recall", path))
        (self.home / ".claude.json").write_text("{}\n", encoding="utf-8")
        result = reconcile(str(self.home))
        self.assertEqual(self._recall_mcp(result, ".claude.json").status, "drift")

    def test_a_foreign_file_without_the_marker_is_not_the_managed_wrapper(self) -> None:
        self._write_bin_recall(
            lambda path: path.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
        )
        (self.home / ".claude.json").write_text("{}\n", encoding="utf-8")
        result = reconcile(str(self.home))
        self.assertEqual(self._recall_mcp(result, ".claude.json").status, "drift")


class AssignedConnectionRagRowsTests(TempHome):
    """The harness configs scripts/install-fleet-rag.sh registers itself (AFC-1126).

    Where the seat's assigned connection is installed, the entry that script wrote is drift until
    apply removes it, and none is expected.  The real installer runs under apply, against the
    temporary home only.
    """

    MARK = "# managed by scripts/install-fleet-rag.sh (fleet-recall)"
    HEADER = "[mcp_servers.fleet-recall]"

    def setUp(self) -> None:
        super().setUp()
        self.server = str(self.home / "apps" / "fleet-rag" / "fleet-recall-mcp.py")

    def env(self) -> dict:
        return {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", "/usr/bin"),
            "FLEET_APPS_ROOT": "/opt/fleet-apps",
            "FLEET_CODE_ROOT": "/opt/code",
            "FLEET_SERVER_VOLUME": "/srv/volume",
        }

    def launcher(self, seat: str) -> Path:
        path = self.home / ".local" / "libexec" / (seat.lower() + "-simple-tools")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/usr/bin/env -S python3 -I\n", encoding="utf-8")
        return path

    def ours(self) -> dict:
        return {"command": "python3", "args": [self.server]}

    def claude_json(self, entry: dict | None) -> Path:
        path = self.home / ".claude.json"
        servers = {"github": {"command": "x"}}
        if entry is not None:
            servers["fleet-recall"] = entry
        path.write_text(json.dumps({"mcpServers": servers, "numStartups": 3}), encoding="utf-8")
        return path

    def codex_toml(self, block: str) -> Path:
        path = self.home / ".codex" / "config.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            'model = "x"\n\n[mcp_servers.github]\ncommand = "/bin/sh"\n\n' + block, encoding="utf-8"
        )
        return path

    def row(self, result, name: str) -> Finding:
        matches = [i for i in result.findings if i.surface == "recall-mcp" and i.name == name]
        self.assertEqual(len(matches), 1, (name, result.findings))
        return matches[0]

    def test_without_an_assigned_connection_the_entry_is_expected_and_added(self) -> None:
        path = self.claude_json(None)
        result = reconcile(str(self.home), env=self.env())
        self.assertEqual(self.row(result, ".claude.json").status, "drift")
        self.assertIn("fleet-recall is not registered", self.row(result, ".claude.json").detail)
        result = reconcile(str(self.home), apply=True, env=self.env())
        self.assertIn("recall", result.applied)
        self.assertEqual(self.row(result, ".claude.json").status, "current", result.summary())
        document = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(document["mcpServers"]["fleet-recall"], self.ours())
        self.assertEqual(document["numStartups"], 3)

    def test_the_installers_own_entries_are_drift_until_the_real_installer_removes_them(
        self,
    ) -> None:
        launcher = self.launcher("CLAUDE")
        self.launcher("CODEX")
        claude = self.claude_json(self.ours())
        codex = self.codex_toml(
            f'{self.MARK}\n{self.HEADER}\ncommand = "python3"\nargs = ["{self.server}"]\n'
        )
        before = (claude.read_bytes(), codex.read_bytes())
        libexec = self.home / ".local" / "libexec"
        launchers = {
            ".claude.json": str(launcher),
            ".codex/config.toml": str(libexec / "codex-simple-tools"),
        }
        result = reconcile(str(self.home), env=self.env())
        for name, path in launchers.items():
            self.assertEqual(self.row(result, name).status, "drift", result.summary())
            self.assertIn(
                "fleet-recall is served by the seat's assigned connection (%s)" % path,
                self.row(result, name).detail,
            )
            self.assertIn(
                "apply removes the entry the installer wrote", self.row(result, name).detail
            )
        self.assertEqual(
            (claude.read_bytes(), codex.read_bytes()), before, "a check writes nothing"
        )
        result = reconcile(str(self.home), apply=True, env=self.env())
        self.assertIn("recall", result.applied)
        for name in (".claude.json", ".codex/config.toml"):
            self.assertEqual(self.row(result, name).status, "skip", result.summary())
            self.assertIn(
                "recall is served by the seat's assigned connection", self.row(result, name).detail
            )
        document = json.loads(claude.read_text(encoding="utf-8"))
        self.assertNotIn("fleet-recall", document["mcpServers"])
        self.assertEqual(list(document["mcpServers"]), ["github"])
        self.assertEqual(document["numStartups"], 3)
        self.assertNotIn(self.HEADER, codex.read_text(encoding="utf-8"))
        self.assertIn("[mcp_servers.github]", codex.read_text(encoding="utf-8"))
        again = reconcile(str(self.home), apply=True, env=self.env())
        self.assertNotIn("recall", again.applied, "nothing is left to change")

    def test_with_nothing_registered_the_row_is_skip_and_no_installer_runs_for_it(self) -> None:
        launcher = self.launcher("CLAUDE")
        claude = self.claude_json(None)
        before = claude.read_bytes()
        result = reconcile(str(self.home), env=self.env())
        self.assertEqual(self.row(result, ".claude.json").status, "skip")
        self.assertIn(
            "recall is served by the seat's assigned connection on this host (%s)" % launcher,
            self.row(result, ".claude.json").detail,
        )
        result = reconcile(str(self.home), apply=True, env=self.env())
        self.assertNotIn("recall", result.applied)
        self.assertEqual(claude.read_bytes(), before)

    def test_an_entry_the_installer_did_not_write_is_report_only_and_stays(self) -> None:
        self.launcher("CLAUDE")
        claude = self.claude_json({"command": "fleet-recall-mcp", "env": {"AGENT_SEAT": "CLAUDE"}})
        before = claude.read_bytes()
        result = reconcile(str(self.home), apply=True, env=self.env())
        self.assertEqual(self.row(result, ".claude.json").status, "report-only")
        self.assertNotIn("recall", result.applied)
        self.assertEqual(claude.read_bytes(), before)

    def test_only_the_table_block_the_installer_marked_is_ours_to_remove(self) -> None:
        self.launcher("CODEX")
        codex = self.codex_toml(f'{self.HEADER}\ncommand = "fleet-recall-mcp"\n')
        before = codex.read_bytes()
        result = reconcile(str(self.home), apply=True, env=self.env())
        self.assertEqual(self.row(result, ".codex/config.toml").status, "current", result.summary())
        self.assertNotIn("recall", result.applied)
        self.assertEqual(codex.read_bytes(), before)

    def test_one_seats_connection_does_not_serve_another_seats_config(self) -> None:
        self.launcher("CLAUDE")
        (self.home / ".cursor").mkdir()
        (self.home / ".cursor" / "mcp.json").write_text("{}\n", encoding="utf-8")
        result = reconcile(str(self.home), env=self.env())
        self.assertEqual(self.row(result, ".claude.json").status, "skip")
        self.assertEqual(self.row(result, ".cursor/mcp.json").status, "drift")

    def test_the_marker_and_the_harness_table_match_the_installer(self) -> None:
        from simple_tools.identity import platform_seats

        script = (_SCRIPTS / "install-fleet-rag.sh").read_text(encoding="utf-8")
        self.assertIn('MARK="%s"\n' % _RAG_BLOCK_MARKER, script)
        self.assertIn("assigned_adapter() {", script)
        seats = [platform_seats(harness).sole_seat for _rel, harness, *_ in _RAG_CONFIGS]
        self.assertEqual(seats, ["CLAUDE", "CURSOR", "AG", "CODEX", "GROK", "GROK"])
        self.launcher("AG")
        self.assertEqual(
            _assigned_recall(str(self.home), "antigravity"),
            str(self.home / ".local" / "libexec" / "ag-simple-tools"),
        )
        self.assertEqual(_assigned_recall(str(self.home), "claude"), "")
        self.assertEqual(_assigned_recall(str(self.home), "not-a-harness"), "")

    def test_an_unreadable_seat_registry_is_an_error_and_never_the_plain_rule(self):
        """A registry that cannot be read must not read as "no assigned connection":  that would let
        apply register a local fleet-recall, or pass its absence, on a guess.  The lookup raises and
        names the harness, and the recall section fails with it instead of reporting a status."""
        from simple_tools.identity import SeatRegistryError

        from fleet_agent_config import reconcile as R

        unreadable = SeatRegistryError("fleet-apps.json is not JSON")
        with mock.patch("simple_tools.identity.platform_seats", side_effect=unreadable):
            with self.assertRaises(RuntimeError) as caught:
                _assigned_recall(str(self.home), "claude")
            self.assertIn("claude", str(caught.exception))
            self.assertIn("registry cannot be read", str(caught.exception))
            self.assertIs(caught.exception.__cause__, unreadable)
            with self.assertRaises(RuntimeError):
                R.check_recall(str(self.home), {})


class McpSkippedTests(TempHome):
    """An MCP registration the installer itself chooses not to write."""

    SKIPPED = (
        "skipped-v1-shape: mcp holds v1-style server entries (simple-tools); "
        "not mixing in the v2 `servers` level"
    )

    def _reconcile(self, detail: str, **kwargs):
        check = mcp.Check("opencode", "-", "FAIL", detail)
        with mock.patch("fleet_agent_config.reconcile.mcp.verify_target", return_value=[check]):
            return reconcile(str(self.home), **kwargs)

    def test_a_registration_the_installer_skips_by_design_is_report_only(self) -> None:
        result = self._reconcile(self.SKIPPED)
        finding = [i for i in result.findings if i.surface == "mcp" and i.name == "opencode"]
        self.assertEqual([i.status for i in finding], ["report-only"])
        self.assertIn("skipped-v1-shape", finding[0].detail)

    def test_apply_does_not_run_the_mcp_installer_for_a_skipped_target(self) -> None:
        calls: list[str] = []

        def mcp_runner(home: str, target: str, env: dict) -> int:
            calls.append(target)
            return 0

        result = self._reconcile(
            self.SKIPPED,
            apply=True,
            runners={
                "mcp": mcp_runner,
                "skills": lambda *_: 0,
                "rules": lambda *_: 0,
                "hooks": lambda *_: 0,
                "recall": lambda *_: 0,
            },
        )
        self.assertEqual(calls, [])
        self.assertTrue(result.ok, result.summary())

    def test_any_other_failed_registration_is_drift(self) -> None:
        result = self._reconcile("simple-tools: not registered yet (apply would add it)")
        finding = [i for i in result.findings if i.surface == "mcp" and i.name == "opencode"]
        self.assertEqual([i.status for i in finding], ["drift"])

    def test_a_skipped_target_the_installer_refuses_to_touch_is_drift(self) -> None:
        """Only the v1 shape means "the installer chose not to write".  The other
        skipped reasons name a config that is broken or owned by another command,
        so the fleet server is not registered there and the row must stay drift."""
        for detail in (
            "skipped-foreign: an entry named simple-tools runs a different command; left alone",
            "skipped-not-ours: the entry is not exactly what apply writes; left alone",
            "skipped-invalid-json: not valid JSON (boom); left alone",
            "skipped-bad-shape: servers is not an object",
        ):
            with self.subTest(detail=detail):
                result = self._reconcile(detail)
                finding = [
                    i for i in result.findings if i.surface == "mcp" and i.name == "opencode"
                ]
                self.assertEqual([i.status for i in finding], ["drift"])
                self.assertFalse(result.ok, result.summary())


class AssignedConnectionRecallTests(TempHome):
    """A seat whose assigned connection is installed:  fleet-recall is served by it (AFC-1126).

    The real installer runs under apply, against the temporary home only.
    """

    LAUNCHER = ".local/libexec/opencode-simple-tools"
    CONFIG = ".config/opencode/opencode.json"

    def env(self) -> dict:
        return {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", "/usr/bin"),
            "FLEET_APPS_ROOT": "/opt/fleet-apps",
            "FLEET_CODE_ROOT": "/opt/code",
            "FLEET_SERVER_VOLUME": "/srv/volume",
        }

    def opencode(self, *, launcher: bool, fleet_recall: dict | None) -> Path:
        (self.home / ".config" / "opencode").mkdir(parents=True)
        if launcher:
            path = self.home / self.LAUNCHER
            path.parent.mkdir(parents=True)
            path.write_text("#!/usr/bin/env -S python3 -I\n", encoding="utf-8")
        servers = {"browse": {"type": "local", "command": ["browse", "mcp"]}}
        if fleet_recall is not None:
            servers["fleet-recall"] = fleet_recall
        config = self.home / self.CONFIG
        config.write_text(
            json.dumps(
                {
                    "mcp": {
                        "simple-tools": {
                            "type": "local",
                            "command": [str(self.home / self.LAUNCHER)],
                        },
                        "servers": servers,
                    }
                }
            ),
            encoding="utf-8",
        )
        return config

    def ours(self) -> dict:
        return {
            "type": "local",
            "command": ["python3", str(self.home / "apps" / "fleet-rag" / "fleet-recall-mcp.py")],
        }

    def row(self, result) -> Finding:
        finding = [i for i in result.findings if i.surface == "mcp" and i.name == "opencode"]
        self.assertEqual(len(finding), 1, result.findings)
        return finding[0]

    def test_without_an_assigned_connection_the_local_server_is_still_expected(self) -> None:
        config = self.opencode(launcher=False, fleet_recall=None)
        result = reconcile(str(self.home), env=self.env())
        self.assertEqual(self.row(result).status, "drift")
        self.assertIn("not registered yet", self.row(result).detail)
        result = reconcile(str(self.home), apply=True, env=self.env())
        self.assertIn("mcp:opencode", result.applied)
        self.assertEqual(self.row(result).status, "current", result.summary())
        self.assertEqual(
            json.loads(config.read_text(encoding="utf-8"))["mcp"]["servers"]["fleet-recall"],
            self.ours(),
        )

    def test_the_installers_own_stale_entry_is_drift_until_apply_removes_it(self) -> None:
        config = self.opencode(launcher=True, fleet_recall=self.ours())
        before = config.read_bytes()
        result = reconcile(str(self.home), env=self.env())
        self.assertEqual(self.row(result).status, "drift")
        self.assertIn("registered through the local corpus server", self.row(result).detail)
        self.assertIn("apply removes it", self.row(result).detail)
        self.assertFalse(result.ok, result.summary())
        self.assertEqual(config.read_bytes(), before, "a check writes nothing")
        result = reconcile(str(self.home), apply=True, env=self.env())
        self.assertIn("mcp:opencode", result.applied)
        self.assertEqual(self.row(result).status, "current", result.summary())
        mcp = json.loads(config.read_text(encoding="utf-8"))["mcp"]
        self.assertNotIn("fleet-recall", mcp["servers"])
        self.assertEqual(list(mcp["servers"]), ["browse"])
        self.assertEqual(mcp["simple-tools"]["command"], [str(self.home / self.LAUNCHER)])
        again = reconcile(str(self.home), apply=True, env=self.env())
        self.assertEqual(self.row(again).status, "current")
        self.assertNotIn("mcp:opencode", again.applied, "nothing is left to change")

    def test_with_no_local_entry_registered_the_row_is_current_and_apply_writes_nothing(
        self,
    ) -> None:
        config = self.opencode(launcher=True, fleet_recall=None)
        before = config.read_bytes()
        result = reconcile(str(self.home), env=self.env())
        self.assertEqual(self.row(result).status, "current", result.summary())
        result = reconcile(str(self.home), apply=True, env=self.env())
        self.assertNotIn("mcp:opencode", result.applied)
        self.assertEqual(config.read_bytes(), before)

    def test_an_entry_the_installer_did_not_write_exactly_is_reported_and_left_alone(self) -> None:
        bound = dict(
            self.ours(),
            environment={"FLEET_RECALL_INFISICAL_TOKEN_FILE": "/opt/local/fleet-recall.token"},
        )
        config = self.opencode(launcher=True, fleet_recall=bound)
        before = config.read_bytes()
        result = reconcile(str(self.home), apply=True, env=self.env())
        self.assertEqual(self.row(result).status, "current", result.summary())
        self.assertNotIn("mcp:opencode", result.applied)
        self.assertEqual(config.read_bytes(), before)
        self.assertEqual(
            [
                p.name
                for p in (self.home / ".config" / "opencode").iterdir()
                if "bak-fleet-mcp" in p.name
            ],
            [],
        )


class FxApplyTests(TempHome):
    def test_fx_apply_repairs_managed_drift_and_leaves_the_checkout(self) -> None:
        (self.home / ".fx").mkdir()
        repo = _SCRIPTS.parent
        watched = [
            repo / "skills" / "session-start" / "SKILL.md",
            repo / "docs" / "fleet-skills" / "session-start" / "SKILL.md",
        ]
        before = [(path.stat().st_mtime_ns, path.read_bytes()) for path in watched]
        env = {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", "/usr/bin"),
            "FLEET_APPS_ROOT": "/opt/fleet-apps",
            "FLEET_CODE_ROOT": "/opt/code",
            "FLEET_SERVER_VOLUME": "/srv/volume",
        }
        result = reconcile(str(self.home), apply=True, env=env)
        self.assertIn("skills", result.applied)
        self.assertIn("rules:fx", result.applied)
        self.assertIn("mcp:fx", result.applied)
        self.assertNotIn("hooks:fx", result.applied)
        self.assertEqual(self.status(result, "hooks", "fx"), "report-only")
        self.assertNotIn(
            "drift", {item.status for item in result.findings if item.surface != "hooks"}
        )
        self.assertTrue(result.ok, result.summary() + " " + json.dumps(result.as_dict()))
        for path, (mtime, body) in zip(watched, before):
            self.assertEqual(path.read_bytes(), body, path)
            self.assertEqual(path.stat().st_mtime_ns, mtime, path)
        self.assertFalse((Path("/opt/fleet-apps")).exists())


class DoctorRowTests(TempHome):
    @classmethod
    def setUpClass(cls) -> None:
        cls.doctor = _load_doctor()

    def test_empty_home_is_current(self) -> None:
        report = self.doctor.Report()
        self.doctor.check_agent_config(report, self.home)
        row = report.row("agent-config")
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "OK")
        self.assertEqual(row["state"], "current")
        self.assertEqual(row["category"], "agent-config")
        self.assertEqual(_files(self.home), [])

    def test_drift_is_stale_and_nothing_is_written(self) -> None:
        (self.home / ".fx").mkdir()
        report = self.doctor.Report()
        self.doctor.check_agent_config(report, self.home)
        row = report.row("agent-config")
        self.assertEqual(row["status"], "FAIL")
        self.assertEqual(row["state"], "stale")
        self.assertTrue(row["detail"].startswith("drift:"))
        self.assertEqual(_files(self.home), [])

    def test_a_broken_check_warns(self) -> None:
        report = self.doctor.Report()
        self.doctor.check_agent_config(report, self.home / "missing")
        row = report.row("agent-config")
        self.assertEqual(row["status"], "WARN")
        self.assertEqual(row["state"], "unknown")
        self.assertIn("UsageError", row["detail"])


class FindingShapeTests(unittest.TestCase):
    def test_detail_stays_short(self) -> None:
        item = Finding("rules", "fx", "drift", "x")
        self.assertEqual(item.as_dict()["status"], "drift")
