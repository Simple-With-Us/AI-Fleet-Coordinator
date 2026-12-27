"""install_mcp tests: the per-harness MCP registrations (fleet-recall, and simple-chat for fixed-seat tools).

    cd scripts && python3 -m unittest fleet_lanes.tests.test_install_mcp -v

Every test works in a throwaway fake home and never touches the real one.  The shapes asserted here were
written by the tools' own `mcp add` commands (OpenCode 2.0.21, Copilot CLI 1.0.68) or copied from an entry the
tool already holds (Muse Code, MiniMax, fx), on a throwaway home, on 2026-10-10.
"""
from __future__ import annotations

import io
import json
import os
import stat
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from fleet_lanes import install_mcp as M
from fleet_lanes import marked_block as MB


class HomeCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = os.path.realpath(self._tmp.name)
        self.env = {"FLEET_RAG_HOME": ""}               # force the default <home>/apps/fleet-rag

    def path(self, rel: str) -> str:
        return os.path.join(self.home, rel)

    def mkdir(self, *rels: str) -> None:
        for rel in rels:
            os.makedirs(self.path(rel), exist_ok=True)

    def write(self, rel: str, text: str, mode: int | None = None) -> str:
        p = self.path(rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        Path(p).write_text(text, encoding="utf-8")
        if mode is not None:
            os.chmod(p, mode)
        return p

    def read(self, rel: str) -> str:
        return Path(self.path(rel)).read_text(encoding="utf-8")

    def load(self, rel: str):
        return json.loads(self.read(rel))

    def run_cli(self, *argv: str, home: bool = True):
        out, err = io.StringIO(), io.StringIO()
        args = list(argv) + (["--home", self.home] if home else [])
        code = M.main(args, out=out, err=err, env=self.env)
        return code, out.getvalue(), err.getvalue()

    def backups(self, rel_dir: str) -> list[str]:
        return sorted(n for n in os.listdir(self.path(rel_dir)) if M.BACKUP_TAG in n)

    @property
    def recall(self) -> str:
        return os.path.join(self.home, "apps", "fleet-rag", "fleet-recall-mcp.py")

    @property
    def simple_tools(self) -> str:
        return os.path.join(self.home, ".local", "bin", "simple-chat")


TOOL_DIRS = {"opencode": ".config/opencode", "kimi": ".kimi-code", "copilot": ".copilot", "muse": ".config/muse",
             "minimax": ".minimax", "fx": ".fx", "clutch": ".clutch/dsh", "zcode": ".zcode/cli"}


class ShapeTests(HomeCase):
    """The exact native entry each tool gets."""

    def expect(self) -> dict:
        r = self.recall
        return {
            ".config/opencode/opencode.json": {"mcp": {"servers": {"fleet-recall": {"type": "local", "command": ["python3", r]}}}},
            ".kimi-code/mcp.json": {"mcpServers": {"fleet-recall": {"command": "python3", "args": [r]}}},
            ".zcode/cli/config.json": {"mcpServers": {"fleet-recall": {"command": "python3", "args": [r]}}},
            ".copilot/mcp-config.json": {"mcpServers": {"fleet-recall": {"tools": ["*"], "type": "local", "command": "python3", "args": [r]}}},
            ".config/muse/settings.json": {"mcpServers": {"fleet-recall": {"type": "stdio", "command": "python3", "args": [r], "mode": "optional"}}},
            ".minimax/mcp.json": {"mcpServers": {"fleet-recall": {"type": "stdio", "enabled": True, "configured": True,
                                                                 "builtin": False, "command": "python3", "args": [r]}}},
            ".fx/mcp.json": {"mcp": {"fleet-recall": {"type": "local", "command": ["python3", r], "enabled": True,
                                                      "startup_timeout_ms": 30000, "operation_timeout_ms": 60000,
                                                      "restart_limit": 1}}},
        }

    def test_apply_writes_each_native_shape_once(self) -> None:
        self.mkdir(*TOOL_DIRS.values())
        keys = [k for k in M.TARGET_KEYS if k != "clutch"]
        code, out, err = self.run_cli("apply", *keys)
        self.assertEqual(code, M.EXIT_OK, out + err)
        for rel, want in self.expect().items():
            with self.subTest(rel=rel):
                self.assertEqual(self.load(rel), want)
                self.assertEqual(stat.S_IMODE(os.stat(self.path(rel)).st_mode), 0o600, "a new config is owner-only")
        self.assertIn("Summary: 7 files changed.", out)
        # a second apply changes nothing and writes no backup
        before = {rel: self.read(rel) for rel in self.expect()}
        code, out, _ = self.run_cli("apply", *keys)
        self.assertEqual(code, M.EXIT_OK)
        self.assertIn("Summary: 0 files changed.", out)
        self.assertEqual({rel: self.read(rel) for rel in self.expect()}, before)
        for rel in self.expect():
            self.assertEqual(self.backups(os.path.dirname(rel)), [])

    def test_server_argv_uses_absolute_paths_and_no_tilde(self) -> None:
        argv = M.server_argv("fleet-recall", self.home, None, self.env)
        self.assertEqual(argv, ["python3", self.recall])
        argv = M.server_argv("simple-chat", self.home, "MC", self.env)
        self.assertEqual(argv, [self.simple_tools, "mcp", "--default-seat", "MC"])
        self.assertFalse(any(a.startswith("~") for a in argv))

    def test_fleet_rag_home_is_honoured(self) -> None:
        self.assertEqual(M.server_argv("fleet-recall", self.home, None, {"FLEET_RAG_HOME": "/opt/rag"}),
                         ["python3", "/opt/rag/fleet-recall-mcp.py"])


class NotInstalledTests(HomeCase):
    def test_a_tool_that_is_not_installed_is_never_given_a_folder(self) -> None:
        code, out, _ = self.run_cli("apply", *M.TARGET_KEYS)
        self.assertEqual(code, M.EXIT_OK)
        self.assertEqual(out.count("SKIPPED-NOT-INSTALLED"), len(M.TARGET_KEYS))
        self.assertEqual(os.listdir(self.home), [])

    def test_plan_is_read_only(self) -> None:
        self.mkdir(*TOOL_DIRS.values())
        code, out, _ = self.run_cli("plan")
        self.assertEqual(code, M.EXIT_OK)
        self.assertIn("would-add", out)
        self.assertEqual(sorted(os.listdir(self.path(".fx"))), [])
        code, out, _ = self.run_cli("apply", "fx", "--dry-run")
        self.assertIn("would-add", out)
        self.assertIn("plan only", out)
        self.assertEqual(os.listdir(self.path(".fx")), [])

    def test_default_command_is_plan(self) -> None:
        self.mkdir(".fx")
        code, out, _ = self.run_cli()
        self.assertEqual(code, M.EXIT_OK)
        self.assertIn("== fx", out)
        self.assertEqual(os.listdir(self.path(".fx")), [])


class ExistingConfigTests(HomeCase):
    def test_other_servers_and_settings_survive_with_a_backup(self) -> None:
        original = json.dumps({"model": "x", "mcpServers": {"other-mcp": {"type": "stdio", "command": "sh"}},
                               "zeta": [1, 2]}, indent=2) + "\n"
        self.write(".config/muse/settings.json", original, mode=0o640)
        code, out, _ = self.run_cli("apply", "muse")
        self.assertEqual(code, M.EXIT_OK, out)
        doc = self.load(".config/muse/settings.json")
        self.assertEqual(list(doc), ["model", "mcpServers", "zeta"], "key order is kept")
        self.assertEqual(list(doc["mcpServers"]), ["other-mcp", "fleet-recall"])
        self.assertEqual(doc["zeta"], [1, 2])
        names = self.backups(".config/muse")
        self.assertEqual(len(names), 1)
        self.assertEqual(self.read(".config/muse/" + names[0]), original)
        self.assertEqual(stat.S_IMODE(os.stat(self.path(".config/muse/settings.json")).st_mode), 0o640)
        self.assertEqual(stat.S_IMODE(os.stat(self.path(".config/muse/" + names[0])).st_mode), 0o600,
                         "a backup is owner-only whatever the original's mode")

    def test_a_backup_of_a_world_readable_file_is_never_world_readable(self) -> None:
        original = '{"mcpServers": {"x": {"command": "sh"}}}\n'
        for rel, key, mode in ((".config/muse/settings.json", "muse", 0o644), (".kimi-code/mcp.json", "kimi", 0o666)):
            with self.subTest(rel=rel):
                self.write(rel, original, mode=mode)
                code, out, _ = self.run_cli("apply", key)
                self.assertEqual(code, M.EXIT_OK, out)
                (name,) = self.backups(os.path.dirname(rel))
                self.assertEqual(stat.S_IMODE(os.stat(self.path(os.path.join(os.path.dirname(rel), name))).st_mode), 0o600)

    def test_a_literal_credential_in_the_file_is_warned_about_without_printing_it(self) -> None:
        secret = "ghp_" + "a1B2c3D4e5F6g7H8"
        doc = {"mcpServers": {"github": {"type": "http", "url": "https://example.invalid/mcp",
                                         "headers": {"Authorization": "Bearer " + secret}}}}
        self.write(".config/muse/settings.json", json.dumps(doc, indent=2) + "\n", mode=0o644)
        code, out, _ = self.run_cli("plan", "muse")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertIn("WARNING", out)
        self.assertIn("literal credential", out)
        self.assertIn("owner-only (0600)", out)
        self.assertNotIn(secret, out)
        code, out, _ = self.run_cli("apply", "muse")
        self.assertIn("literal credential", out)
        self.assertNotIn(secret, out)

    def test_a_whole_value_variable_or_a_clean_file_is_not_warned_about(self) -> None:
        for text in ('{"mcpServers": {"github": {"headers": {"Authorization": "Bearer ${GITHUB_TOKEN}"}}}}\n',
                     '{"mcpServers": {"x": {"env": {"API_TOKEN": "${API_TOKEN}"}}}}\n',
                     '{"mcpServers": {"x": {"command": "sh"}}}\n'):
            with self.subTest(text=text):
                self.write(".config/muse/settings.json", text)
                code, out, _ = self.run_cli("plan", "muse")
                self.assertEqual(code, M.EXIT_OK, out)
                self.assertNotIn("literal credential", out)

    def test_credential_shapes(self) -> None:
        for raw in (b'{"token": "abcdefghijklmnop"}', b'{"my_api_key": "abcdefghijklmnop"}', b'{"password": "correct horse battery"}',
                    b'{"a": "Authorization: Bear' b'er abcdefghijklmnop"}', b'{"Authorization": "abcdefghijklmnop"}'):
            with self.subTest(raw=raw):
                self.assertIsNotNone(M.credential_hint(raw))
        for raw in (b"", None, b'{"token": "short"}', b'{"command": "python3"}', b'{"token": "${TOKEN_VALUE}"}',
                    b'{"token": "$TOKEN_VALUE"}', b'{"note": "Bearer ${X}"}'):
            with self.subTest(raw=raw):
                self.assertIsNone(M.credential_hint(raw))

    def test_four_space_indent_is_kept(self) -> None:
        self.write(".minimax/mcp.json", json.dumps({"mcpServers": {}}, indent=4) + "\n")
        self.run_cli("apply", "minimax")
        self.assertIn('\n    "mcpServers": {\n        "fleet-recall": {', self.read(".minimax/mcp.json"))

    def test_same_command_with_other_keys_is_present_and_untouched(self) -> None:
        entry = {"type": "stdio", "command": "python3", "args": [os.path.join(self.home, "apps/fleet-rag/fleet-recall-mcp.py")],
                 "mode": "required", "env": {"X": "1"}}
        text = json.dumps({"mcpServers": {"fleet-recall": entry}}) + "\n"
        self.write(".config/muse/settings.json", text)
        code, out, _ = self.run_cli("apply", "muse")
        self.assertEqual(code, M.EXIT_OK)
        self.assertIn("present", out)
        self.assertEqual(self.read(".config/muse/settings.json"), text)
        self.assertEqual(self.backups(".config/muse"), [])

    def test_a_pinned_agent_seat_is_reported_never_edited(self) -> None:
        entry = {"type": "stdio", "command": "python3", "args": [self.recall], "mode": "optional", "env": {"AGENT_SEAT": "MC"}}
        text = json.dumps({"mcpServers": {"fleet-recall": entry}}) + "\n"
        self.write(".config/muse/settings.json", text)
        code, out, _ = self.run_cli("apply", "muse")
        self.assertIn("WARNING: the entry pins AGENT_SEAT=MC", out)
        self.assertEqual(self.read(".config/muse/settings.json"), text)
        code, out, _ = self.run_cli("verify", "muse")
        self.assertIn("WARN", out)
        self.assertEqual(code, M.EXIT_OK, "a pin is a warning, not a failure")

    def test_a_different_command_is_foreign_and_left_alone(self) -> None:
        text = json.dumps({"mcpServers": {"fleet-recall": {"command": "node", "args": ["other.js"]}}}) + "\n"
        self.write(".kimi-code/mcp.json", text)
        code, out, _ = self.run_cli("apply", "kimi")
        self.assertEqual(code, M.EXIT_OK)
        self.assertIn("skipped-foreign", out)
        self.assertEqual(self.read(".kimi-code/mcp.json"), text)
        self.assertEqual(self.run_cli("verify", "kimi")[0], M.EXIT_FAILED)

    def test_invalid_json_is_never_rewritten(self) -> None:
        for body in ("{not json", "[1, 2]"):
            with self.subTest(body=body):
                self.write(".copilot/mcp-config.json", body)
                code, out, _ = self.run_cli("apply", "copilot")
                self.assertEqual(code, M.EXIT_OK)
                self.assertIn("skipped-invalid-json", out)
                self.assertEqual(self.read(".copilot/mcp-config.json"), body)

    def test_a_servers_container_that_is_not_an_object_is_left_alone(self) -> None:
        text = json.dumps({"mcpServers": ["oops"]}) + "\n"
        self.write(".minimax/mcp.json", text)
        code, out, _ = self.run_cli("apply", "minimax")
        self.assertIn("skipped-bad-shape", out)
        self.assertEqual(self.read(".minimax/mcp.json"), text)

    def test_opencode_v1_style_entries_are_not_mixed_with_the_v2_level(self) -> None:
        text = json.dumps({"mcp": {"old": {"type": "local", "command": ["x"]}}}) + "\n"
        self.write(".config/opencode/opencode.json", text)
        code, out, _ = self.run_cli("apply", "opencode")
        self.assertIn("skipped-v1-shape", out)
        self.assertEqual(self.read(".config/opencode/opencode.json"), text)

    def test_opencode_already_mixed_file_gets_the_fleet_server_in_servers(self) -> None:
        text = json.dumps({
            "mcp": {
                "simple-tools": {"type": "local", "command": ["/usr/bin/true"]},
                "servers": {"browse": {"type": "local", "command": ["browse"]}},
            }
        }) + "\n"
        self.write(".config/opencode/opencode.json", text)
        code, out, _ = self.run_cli("apply", "opencode")
        self.assertEqual(code, M.EXIT_OK)
        self.assertNotIn("skipped-v1-shape", out)
        doc = self.load(".config/opencode/opencode.json")
        self.assertEqual(doc["mcp"]["simple-tools"]["command"], ["/usr/bin/true"])
        self.assertIn("fleet-recall", doc["mcp"]["servers"])
        self.assertIn("browse", doc["mcp"]["servers"])

    def test_a_file_that_changed_while_planning_is_not_overwritten(self) -> None:
        self.write(".fx/mcp.json", json.dumps({"mcp": {}}) + "\n")
        plan = M.plan_target("fx", self.home, "add", False, self.env)
        self.assertTrue(plan.will_write)
        Path(self.path(".fx/mcp.json")).write_text('{"mcp": {"mine": {}}}\n')
        with self.assertRaises(OSError):
            M.write_plan(plan)
        self.assertEqual(self.load(".fx/mcp.json"), {"mcp": {"mine": {}}})
        self.assertEqual(self.backups(".fx"), [])

    def test_a_read_only_directory_fails_cleanly(self) -> None:
        self.mkdir(".fx")
        os.chmod(self.path(".fx"), 0o500)
        self.addCleanup(os.chmod, self.path(".fx"), 0o700)
        if os.access(self.path(".fx"), os.W_OK):
            self.skipTest("running as a user that ignores directory modes")
        code, out, _ = self.run_cli("apply", "fx")
        self.assertEqual(code, M.EXIT_FAILED)
        self.assertIn("FAILED", out)


class SimpleToolsTests(HomeCase):
    def test_only_fixed_seat_tools_get_simple_tools_and_never_a_pinned_seat(self) -> None:
        self.mkdir(*TOOL_DIRS.values())
        keys = [k for k in M.TARGET_KEYS if k != "clutch"]
        code, out, _ = self.run_cli("apply", *keys, "--with-simple-chat")
        self.assertEqual(code, M.EXIT_OK, out)
        seats = {"opencode": ("OPENCODE", ".config/opencode/opencode.json", ("mcp", "servers")),
                 "muse": ("MC", ".config/muse/settings.json", ("mcpServers",)),
                 "minimax": ("MM", ".minimax/mcp.json", ("mcpServers",)),
                 "fx": ("FX", ".fx/mcp.json", ("mcp",)),
                 "kimi": ("KIMI", ".kimi-code/mcp.json", ("mcpServers",)),
                 "zcode": ("ZC", ".zcode/cli/config.json", ("mcpServers",))}
        for key, (seat, rel, path) in seats.items():
            doc = self.load(rel)
            for k in path:
                doc = doc[k]
            with self.subTest(key=key):
                self.assertIn("simple-chat", doc)
                entry = doc["simple-chat"]
                argv = ([entry["command"]] + entry["args"]) if isinstance(entry["command"], str) else entry["command"]
                self.assertEqual(argv, [self.simple_tools, "mcp", "--default-seat", seat])
                self.assertNotIn("env", entry, "never a pinned AGENT_SEAT")
        for key, rel in (("copilot", ".copilot/mcp-config.json"),):
            with self.subTest(key=key):
                self.assertNotIn("simple-chat", self.read(rel), "a tool with no default seat has no seat to register")

    def test_without_the_flag_simple_tools_is_never_written(self) -> None:
        self.mkdir(*TOOL_DIRS.values())
        self.run_cli("apply", "muse", "minimax", "fx")
        for rel in (".config/muse/settings.json", ".minimax/mcp.json", ".fx/mcp.json"):
            self.assertNotIn("simple-chat", self.read(rel))

    def test_remove_takes_out_only_what_apply_wrote(self) -> None:
        self.mkdir(".minimax", ".fx")
        hand = {"mcpServers": {"sentry": {"command": "npx"}, "fleet-recall": {"command": "python3", "args": [self.recall],
                                                                                 "type": "stdio", "extra": True}}}
        self.write(".minimax/mcp.json", json.dumps(hand) + "\n")
        self.run_cli("apply", "fx", "--with-simple-chat")
        code, out, _ = self.run_cli("remove", "minimax", "fx", "--with-simple-chat")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertEqual(self.load(".minimax/mcp.json"), hand, "a hand-registered entry is not ours")
        self.assertIn("skipped-not-ours", out)
        self.assertEqual(self.load(".fx/mcp.json"), {"mcp": {}})

    def test_remove_of_an_absent_entry_is_quiet(self) -> None:
        self.mkdir(".fx")
        code, out, _ = self.run_cli("remove", "fx")
        self.assertEqual(code, M.EXIT_OK)
        self.assertIn("absent", out)
        self.assertEqual(os.listdir(self.path(".fx")), [])


FAKE_DSH = '''#!{python}
import os, sys
home = os.environ["DSH_HOME"]
path = os.path.join(home, "cordis.patch.yml")
text = open(path).read() if os.path.exists(path) else ""
if os.path.exists({flag!r}) or not any(line.startswith("- ") for line in text.splitlines()):
    sys.stderr.write("boom\\n")
    sys.exit(1)
print("@deepseek-ai/dsh-base")
if "dsh-mcp-client" in text:
    print("@deepseek-ai/dsh-mcp-client")
'''


class ClutchTests(HomeCase):
    def patch(self) -> str:
        return ".clutch/dsh/cordis.patch.yml"

    def with_engine(self) -> str:
        """A stub engine in the fake home's clone, and one profile; returns the flag file that makes it fail."""
        flag = os.path.join(self.home, "dsh-fails")
        binary = self.path("apps/clutch-runtime/node_modules/.bin/dsh")
        os.makedirs(os.path.dirname(binary))
        Path(binary).write_text(FAKE_DSH.format(python=sys.executable, flag=flag))
        os.chmod(binary, 0o755)
        os.makedirs(self.path(".clutch/dsh/profiles/web"))
        Path(self.path(".clutch/dsh/profiles/web/cordis.yml")).write_text("plugins: []\n")
        Path(self.path(".clutch/dsh/profiles/web/package.json")).write_text(
            '{"dsh": {"profile": {"bundles": [], "patchReload": "live"}}}')
        os.makedirs(self.path(".clutch/dsh/profiles/node_modules/@deepseek-ai/dsh-mcp-client"))
        return flag

    def test_the_patch_is_proven_with_the_engine_before_it_is_written(self) -> None:
        flag = self.with_engine()
        code, out, _ = self.run_cli("apply", "clutch", "--with-simple-chat")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertIn("engine check: web: the patch merges and the dump names @deepseek-ai/dsh-mcp-client", out)
        self.assertTrue(os.path.exists(self.path(self.patch())))
        os.unlink(self.path(self.patch()))
        Path(flag).write_text("x")
        code, out, _ = self.run_cli("apply", "clutch", "--with-simple-chat")
        self.assertEqual(code, M.EXIT_FAILED, out)
        self.assertIn("REFUSED: the Clutch check does not accept the new patch", out)
        self.assertFalse(os.path.exists(self.path(self.patch())))

    def test_a_plugin_link_that_dangles_refuses_the_write_and_says_to_restart_first(self) -> None:
        self.with_engine()
        link = self.path(".clutch/dsh/profiles/node_modules/@deepseek-ai/dsh-mcp-client")
        os.rmdir(link)
        os.symlink(self.path("apps/clutch-runtime/node_modules/.pnpm/gone"), link)
        code, out, _ = self.run_cli("apply", "clutch", "--with-simple-chat")
        self.assertEqual(code, M.EXIT_FAILED, out)
        self.assertIn("REFUSED: the Clutch check does not accept the new patch", out)
        self.assertIn("no longer exists", out)
        self.assertIn("Restart clutch-web first", out)
        self.assertFalse(os.path.exists(self.path(self.patch())))
        code, out, _ = self.run_cli("apply", "clutch", "--with-simple-chat", "--no-dsh-check")
        self.assertEqual(code, M.EXIT_OK, out)

    def test_the_apply_says_when_each_profile_reads_the_patch(self) -> None:
        self.with_engine()
        code, out, _ = self.run_cli("apply", "clutch", "--with-simple-chat")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertIn("patchReload: web live", out)
        self.assertIn("reaches the running web engine at once", out)
        self.assertNotIn("read once", out)

    def test_without_an_engine_the_write_is_refused_unless_the_owner_says_so(self) -> None:
        self.mkdir(".clutch/dsh")
        code, out, _ = self.run_cli("apply", "clutch", "--with-simple-chat")
        self.assertEqual(code, M.EXIT_FAILED, out)
        self.assertIn("--no-dsh-check", out)
        self.assertFalse(os.path.exists(self.path(self.patch())))
        code, out, _ = self.run_cli("apply", "clutch", "--with-simple-chat", "--no-dsh-check")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertTrue(os.path.exists(self.path(self.patch())))

    def test_an_explicit_engine_binary_is_used(self) -> None:
        self.with_engine()
        binary = self.path("apps/clutch-runtime/node_modules/.bin/dsh")
        other = self.path("other-dsh")
        os.rename(binary, other)
        code, out, _ = self.run_cli("apply", "clutch", "--with-simple-chat", "--dsh", other)
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertIn("engine check:", out)

    def test_plan_and_remove_do_not_run_the_engine(self) -> None:
        self.mkdir(".clutch/dsh")
        code, out, _ = self.run_cli("plan", "clutch", "--with-simple-chat")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertNotIn("engine check", out)
        self.run_cli("apply", "clutch", "--with-simple-chat", "--no-dsh-check")
        code, out, _ = self.run_cli("remove", "clutch", "--with-simple-chat")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertNotIn("engine check", out)

    def test_without_the_flag_clutch_gets_nothing(self) -> None:
        self.mkdir(".clutch/dsh")
        code, out, _ = self.run_cli("apply", "clutch")
        self.assertEqual(code, M.EXIT_OK)
        self.assertIn("NOTHING-TO-DO", out)
        self.assertIn("native agent preset", out)
        self.assertEqual(os.listdir(self.path(".clutch/dsh")), [])

    def test_the_simple_tools_block_is_created_with_a_header(self) -> None:
        self.mkdir(".clutch/dsh")
        code, out, _ = self.run_cli("apply", "clutch", "--with-simple-chat", "--no-dsh-check")
        self.assertEqual(code, M.EXIT_OK, out)
        text = self.read(self.patch())
        self.assertTrue(text.startswith("# Home-level cordis patch"))
        self.assertIn("# fleet:begin mcp-simple-chat (managed by fleet_lanes.install_mcp)\n- insert:\n", text)
        self.assertIn("      name: '@deepseek-ai/dsh-mcp-client'\n", text)
        self.assertIn('        serverName: simple-chat\n        transport: stdio\n', text)
        self.assertIn('        command: "%s"\n' % self.simple_tools, text)
        self.assertIn('          - "mcp"\n          - "--default-seat"\n          - "CLUTCH"\n', text)
        self.assertIn("        failOnStartupError: false\n# fleet:end mcp-simple-chat\n", text)
        self.assertNotIn("env:", text, "no env, so no pinned seat")
        self.assertEqual(M.MB.block_body(text, "mcp-simple-chat")[0], "- insert:")
        before = text
        code, out, _ = self.run_cli("apply", "clutch", "--with-simple-chat", "--no-dsh-check")
        self.assertIn("unchanged", out)
        self.assertEqual(self.read(self.patch()), before)
        self.assertEqual(self.backups(".clutch/dsh"), [])

    def test_the_owners_patch_entries_survive_and_are_backed_up(self) -> None:
        mine = "# my layer\n- id: typert-gateway\n  config:\n    websocketHeartbeatIntervalMs: 15000\n"
        self.write(self.patch(), mine)
        self.run_cli("apply", "clutch", "--with-simple-chat", "--no-dsh-check")
        text = self.read(self.patch())
        self.assertTrue(text.startswith(mine + "\n# fleet:begin"))
        names = self.backups(".clutch/dsh")
        self.assertEqual(self.read(".clutch/dsh/" + names[0]), mine)

    def test_a_changed_command_replaces_the_block_in_place(self) -> None:
        self.mkdir(".clutch/dsh")
        self.run_cli("apply", "clutch", "--with-simple-chat", "--no-dsh-check")
        text = self.read(self.patch()).replace(self.simple_tools, "/old/simple-chat")
        self.write(self.patch(), text + "- id: tail\n")
        code, out, _ = self.run_cli("apply", "clutch", "--with-simple-chat", "--no-dsh-check")
        self.assertIn("block replaced in place", out)
        new = self.read(self.patch())
        self.assertIn(self.simple_tools, new)
        self.assertNotIn("/old/simple-chat", new)
        self.assertTrue(new.endswith("- id: tail\n"))

    def test_remove_deletes_only_the_block(self) -> None:
        mine = "- id: typert-gateway\n  config:\n    a: 1\n"
        self.write(self.patch(), mine)
        self.run_cli("apply", "clutch", "--with-simple-chat", "--no-dsh-check")
        code, out, _ = self.run_cli("remove", "clutch", "--with-simple-chat")
        self.assertIn("removed", out)
        self.assertEqual(self.read(self.patch()), mine)

    def test_removing_the_last_block_deletes_the_file_because_a_comment_only_patch_crashes_the_engine(self) -> None:
        self.mkdir(".clutch/dsh")
        self.run_cli("apply", "clutch", "--with-simple-chat", "--no-dsh-check")
        code, out, _ = self.run_cli("remove", "clutch", "--with-simple-chat")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertIn("so the file is removed", out)
        self.assertFalse(os.path.exists(self.path(self.patch())))
        names = self.backups(".clutch/dsh")
        self.assertEqual(len(names), 1)
        self.assertIn("# fleet:begin mcp-simple-chat", self.read(".clutch/dsh/" + names[0]))

    def test_another_installers_block_in_the_same_patch_is_untouched(self) -> None:
        from fleet_lanes import cordis_patch as CP
        self.mkdir(".clutch/dsh")
        self.run_cli("apply", "clutch", "--with-simple-chat", "--no-dsh-check")
        text, _ = CP.upsert(self.read(self.patch()), "hooks-fleet-guards", "other", ["- id: fleet-hooks-guards"])
        self.write(self.patch(), text)
        self.run_cli("remove", "clutch", "--with-simple-chat")
        left = self.read(self.patch())
        self.assertIn("# fleet:begin hooks-fleet-guards (managed by other)", left)
        self.assertNotIn("mcp-simple-chat", left)
        self.run_cli("apply", "clutch", "--with-simple-chat", "--no-dsh-check")
        self.assertIn("# fleet:begin hooks-fleet-guards", self.read(self.patch()))
        self.assertIn("# fleet:begin mcp-simple-chat", self.read(self.patch()))

    def test_a_patch_that_is_not_a_list_is_left_alone(self) -> None:
        text = "plugins:\n  - a\n"
        self.write(self.patch(), text)
        code, out, _ = self.run_cli("apply", "clutch", "--with-simple-chat", "--no-dsh-check")
        self.assertIn("skipped-bad-shape", out)
        self.assertEqual(self.read(self.patch()), text)

    def test_broken_markers_are_refused(self) -> None:
        text = "- id: a\n# fleet:begin mcp-simple-chat (managed by x)\n- insert: []\n"
        self.write(self.patch(), text)
        code, out, _ = self.run_cli("apply", "clutch", "--with-simple-chat", "--no-dsh-check")
        self.assertIn("skipped-bad-markers", out)
        self.assertEqual(self.read(self.patch()), text)

    def test_odd_paths_are_quoted_as_yaml_strings(self) -> None:
        body = M.clutch_block_body(['/Users/o\'brien/a b/simple-chat', "mcp", "--default-seat", "CLUTCH"])
        self.assertIn('        command: "/Users/o\'brien/a b/simple-chat"', body)


class VerifyTests(HomeCase):
    def test_verify_fails_before_and_passes_after_apply(self) -> None:
        self.mkdir(".fx", ".copilot")
        code, out, _ = self.run_cli("verify", "fx", "copilot")
        self.assertEqual(code, M.EXIT_FAILED)
        self.assertIn("FAIL", out)
        self.run_cli("apply", "fx", "copilot")
        code, out, _ = self.run_cli("verify", "fx", "copilot")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertEqual(out.count("PASS"), 2)

    def test_a_tool_that_is_not_installed_is_a_skip_not_a_failure(self) -> None:
        code, out, _ = self.run_cli("verify", "kimi")
        self.assertEqual(code, M.EXIT_OK)
        self.assertIn("SKIP", out)

    def test_verify_never_writes(self) -> None:
        self.mkdir(".fx")
        self.run_cli("verify", "fx")
        self.assertEqual(os.listdir(self.path(".fx")), [])


class ProbeTests(unittest.TestCase):
    def script(self, body: str) -> list[str]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = Path(tmp.name, "server.py")
        p.write_text(textwrap.dedent(body))
        return [sys.executable, str(p)]

    GOOD = """
        import json, sys
        for line in sys.stdin:
            m = json.loads(line)
            if m.get("method") == "initialize":
                print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "x", "version": "1"}}}), flush=True)
            elif m.get("method") == "tools/list":
                print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [{"name": "a"}, {"name": "b"}]}}), flush=True)
    """

    def test_a_server_that_answers_passes(self) -> None:
        ok, detail = M.probe_stdio(self.script(self.GOOD), timeout=10)
        self.assertTrue(ok, detail)
        self.assertIn("2 tools listed", detail)

    def test_a_server_that_exits_fails(self) -> None:
        ok, detail = M.probe_stdio(self.script("import sys; sys.exit(3)"), timeout=5)
        self.assertFalse(ok)
        self.assertIn("no initialize result", detail)

    def test_a_missing_command_fails(self) -> None:
        ok, detail = M.probe_stdio(["/nonexistent/server"], timeout=2)
        self.assertFalse(ok)
        self.assertIn("cannot start", detail)

    def test_a_silent_server_times_out(self) -> None:
        ok, detail = M.probe_stdio(self.script("import time; time.sleep(30)"), timeout=1.5)
        self.assertFalse(ok)
        self.assertIn("timeout", detail)

    def test_verify_probe_runs_the_registered_command(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = os.path.realpath(tmp.name)
        os.makedirs(os.path.join(home, ".fx"))
        rag = os.path.join(home, "rag")
        os.makedirs(rag)
        Path(rag, "fleet-recall-mcp.py").write_text(textwrap.dedent(self.GOOD))
        env = {"FLEET_RAG_HOME": rag}
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(M.main(["apply", "fx", "--home", home], out=out, err=err, env=env), M.EXIT_OK)
        out = io.StringIO()
        code = M.main(["verify", "fx", "--probe", "--home", home], out=out, err=err, env=env)
        self.assertEqual(code, M.EXIT_OK, out.getvalue())
        self.assertIn("probe: initialize ok, 2 tools listed", out.getvalue())


class ProbeSeatTests(HomeCase):
    """`verify --probe` never acts as a seat the session is not, and never inherits seat or credential variables."""

    SERVER = """
        import json, os, sys
        with open(%r, "a") as fh:
            fh.write(json.dumps({"seat": os.environ.get("AGENT_SEAT"), "names": sorted(os.environ)}) + "\\n")
        for line in sys.stdin:
            m = json.loads(line)
            if m.get("method") == "initialize":
                print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "x", "version": "1"}}}), flush=True)
            elif m.get("method") == "tools/list":
                print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [{"name": "a"}]}}), flush=True)
    """

    def setUp(self) -> None:
        super().setUp()
        self.log = self.path("probe.log")
        body = textwrap.dedent(self.SERVER % self.log)
        # simple-chat is a script that ignores its arguments; fleet-recall-mcp.py is the same server under python3
        self.write(".local/bin/simple-chat", "#!%s\n%s" % (sys.executable, body), mode=0o755)
        self.write("apps/fleet-rag/fleet-recall-mcp.py", body)
        self.mkdir(".minimax")
        code, out, _ = self.run_cli("apply", "minimax", "--with-simple-chat")
        self.assertEqual(code, M.EXIT_OK, out)

    def calls(self) -> list:
        return [json.loads(ln) for ln in Path(self.log).read_text().splitlines()] if os.path.exists(self.log) else []

    def verify(self, environ: dict):
        from unittest import mock
        out, err = io.StringIO(), io.StringIO()
        # The session is whatever `environ` names.  A launcher that started this test run names its own
        # seat, and that outranks AGENT_SEAT (caller_seat), so it is not passed on:  otherwise these
        # tests read the seat of whoever runs them.
        session = {k: v for k, v in os.environ.items() if k not in ("AGENT_LAUNCH_SEAT", "AGENT_LAUNCHER")}
        session.update(environ)
        with mock.patch.dict(os.environ, session, clear=True):
            code = M.main(["verify", "minimax", "--with-simple-chat", "--probe", "--home", self.home], out=out, err=err, env=self.env)
        return code, out.getvalue()

    def test_from_another_seat_the_simple_tools_probe_is_skipped_and_never_started(self) -> None:
        code, out = self.verify({"AGENT_SEAT": "CLAUDE"})
        self.assertEqual(code, M.EXIT_OK, out)
        line = [ln for ln in out.splitlines() if "simple-chat" in ln and "probe" in ln][0]
        self.assertTrue(line.startswith("SKIP"), out)
        self.assertIn("this session is the CLAUDE seat", line)
        self.assertIn("run `verify --probe --with-simple-chat` from a MM session", line)
        self.assertEqual([c["seat"] for c in self.calls()], [None], "only fleet-recall was started")

    def test_from_no_seat_at_all_it_is_skipped_too(self) -> None:
        from unittest import mock
        out, err = io.StringIO(), io.StringIO()
        clean = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_")}
        with mock.patch.dict(os.environ, clean, clear=True):
            code = M.main(["verify", "minimax", "--with-simple-chat", "--probe", "--home", self.home], out=out, err=err, env=self.env)
        self.assertEqual(code, M.EXIT_OK, out.getvalue())
        self.assertIn("this session is no seat", out.getvalue())

    def test_from_the_seat_itself_it_runs_with_that_seat_and_no_credential_or_launcher_variables(self) -> None:
        code, out = self.verify({"AGENT_SEAT": "mm", "AGENT_TAG": "OTHER", "ZULIP_RC": "/x/zuliprc", "ZULIP_EMAIL": "a@b",
                                 "ZULIP_API_KEY": "k", "AGENT_SESSION": "s", "KEEP_ME": "yes"})
        self.assertEqual(code, M.EXIT_OK, out)
        probes = [ln for ln in out.splitlines() if "probe: initialize ok" in ln]
        self.assertEqual(len(probes), 2, out)
        sync = [c for c in self.calls() if c["seat"] == "MM"]
        self.assertEqual(len(sync), 1)
        for call in self.calls():
            for name in ("ZULIP_RC", "ZULIP_EMAIL", "ZULIP_API_KEY", "AGENT_TAG", "AGENT_SESSION", "AGENT_LAUNCHER", "AGENT_LAUNCH_SEAT"):
                self.assertNotIn(name, call["names"])
            self.assertIn("KEEP_ME", call["names"], "the rest of the environment is kept")
        recall = [c for c in self.calls() if c["seat"] is None]
        self.assertEqual(len(recall), 1, "fleet-recall is not given a seat")

    def test_a_launcher_seat_counts_as_the_session_seat(self) -> None:
        self.assertEqual(M.caller_seat({"AGENT_LAUNCHER": "botfleet", "AGENT_LAUNCH_SEAT": "mm", "AGENT_SEAT": "CLAUDE"}), "MM")
        self.assertEqual(M.caller_seat({"AGENT_LAUNCH_SEAT": "MM", "AGENT_SEAT": "CLAUDE"}), "CLAUDE", "a launch seat without a launcher is ignored")
        self.assertEqual(M.caller_seat({"AGENT_TAG": " fx "}), "FX")
        self.assertIsNone(M.caller_seat({}))
        self.assertNotIn("AGENT_SEAT", M.probe_environment({"AGENT_SEAT": "X", "PATH": "/bin"}))
        self.assertEqual(M.probe_environment({"AGENT_SEAT": "X", "PATH": "/bin"}), {"PATH": "/bin"})


class AssignedConnectionTests(HomeCase):
    """Where a seat's assigned connection is installed, fleet-recall is served by it (AFC-1126).

    The local server finds the seat and its bearer file and then has no route to the corpus, so the
    entry this tool wrote for it goes, nothing is added, and only an entry this tool did not write
    exactly is left alone.
    """

    OPENCODE = ".config/opencode/opencode.json"
    BROWSE = {"type": "local", "command": ["browse", "mcp"], "environment": {"OPENCODE_BROWSER_RUNTIME": "1"}}
    AWS = {"type": "local", "command": ["uvx", "mcp-proxy-for-aws-cli"]}

    def launcher(self, seat: str) -> str:
        """A seat's assigned stdio launcher, where stdio_launcher/install.py writes it."""
        return self.write(os.path.join(".local", "libexec", M.assigned_launcher_name(seat)),
                          "#!/usr/bin/env -S python3 -I\n", mode=0o700)

    def opencode_mixed(self, launcher: str, fleet_recall: dict | None = None) -> None:
        """The live shape of the OpenCode config:  a v2 servers object beside v1 siblings."""
        fleet_recall = {"type": "local", "command": ["python3", self.recall]} if fleet_recall is None else fleet_recall
        self.write(self.OPENCODE, json.dumps({"$schema": "https://opencode.ai/config.json", "mcp": {
            "aws-mcp": self.AWS, "simple-tools": {"type": "local", "command": [launcher]},
            "servers": {"browse": self.BROWSE, "fleet-recall": fleet_recall}}}, indent=2) + "\n")

    def document(self) -> dict:
        return self.load(self.OPENCODE)

    def test_the_launcher_name_is_the_one_the_launcher_installer_writes(self) -> None:
        from simple_tools.stdio_launcher import install as launcher_install
        for seat in ("OPENCODE", "MM", "ag", "GROK-BOT", "ZC"):
            with self.subTest(seat=seat):
                self.assertEqual(M.assigned_launcher_name(seat), launcher_install.launcher_name(seat))

    def test_the_predicate_reads_presence_only_and_needs_a_seat_and_a_home(self) -> None:
        self.assertIsNone(M.assigned_launcher(self.home, "OPENCODE"), "nothing is installed")
        self.assertIsNone(M.assigned_launcher(self.home, None), "a target with no seat")
        self.assertIsNone(M.assigned_launcher(None, "OPENCODE"), "no home to look in")
        path = self.launcher("opencode")
        self.assertEqual(M.assigned_launcher(self.home, "OPENCODE"), path, "the seat is matched without case")
        self.assertEqual(M.assigned_launcher(self.home, "opencode"), path)
        os.remove(path)
        self.mkdir(".local/libexec/opencode-simple-tools")
        self.assertIsNone(M.assigned_launcher(self.home, "OPENCODE"), "a folder is not a launcher")

    def test_without_an_assigned_connection_fleet_recall_is_registered_as_before(self) -> None:
        self.mkdir(".kimi-code", ".copilot")
        code, out, err = self.run_cli("apply", "kimi", "copilot")
        self.assertEqual(code, M.EXIT_OK, out + err)
        self.assertEqual(self.load(".kimi-code/mcp.json"),
                         {"mcpServers": {"fleet-recall": {"command": "python3", "args": [self.recall]}}})
        self.assertEqual(self.load(".copilot/mcp-config.json")["mcpServers"]["fleet-recall"]["command"], "python3")
        code, out, _ = self.run_cli("verify", "kimi", "copilot")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertEqual(out.count("PASS"), 2, out)
        self.assertNotIn("served by", out)
        self.assertEqual(M.wanted_servers("kimi", False, self.home), ["fleet-recall"])
        self.assertEqual(M.retired_servers("kimi", self.home), {})
        self.assertEqual(M.retired_servers("copilot", self.home), {}, "a target with no seat retires nothing")
        self.assertEqual(M.retired_servers("clutch", self.home), {})

    def test_only_the_seats_own_launcher_retires_its_entry(self) -> None:
        self.launcher("claude")
        self.assertEqual(M.wanted_servers("opencode", False, self.home), ["fleet-recall"], "another seat's launcher")
        self.assertEqual(M.retired_servers("opencode", self.home), {})
        zc = self.launcher("ZC")
        self.assertEqual(M.wanted_servers("zcode", False, self.home), [])
        self.assertEqual(M.retired_servers("zcode", self.home), {"fleet-recall": zc})

    def test_plan_and_apply_remove_the_entry_this_tool_wrote_and_nothing_else(self) -> None:
        launcher = self.launcher("opencode")
        self.opencode_mixed(launcher)
        before = self.read(self.OPENCODE)
        code, out, err = self.run_cli("plan", "opencode")
        self.assertEqual(code, M.EXIT_OK, out + err)
        self.assertIn("would-remove", out)
        self.assertIn("note: fleet-recall is served by the seat's assigned connection (%s)" % launcher, out)
        self.assertIn("(plan only: nothing written)", out)
        self.assertEqual(self.read(self.OPENCODE), before)
        self.assertEqual(self.backups(".config/opencode"), [])
        code, out, err = self.run_cli("apply", "opencode")
        self.assertEqual(code, M.EXIT_OK, out + err)
        self.assertIn("removed", out)
        self.assertIn("Summary: 1 file changed.", out)
        mcp = self.document()["mcp"]
        self.assertEqual(mcp["servers"], {"browse": self.BROWSE}, "the owner's own servers stay")
        self.assertEqual(mcp["simple-tools"], {"type": "local", "command": [launcher]})
        self.assertEqual(mcp["aws-mcp"], self.AWS)
        backup, = self.backups(".config/opencode")
        self.assertEqual(stat.S_IMODE(os.stat(self.path(".config/opencode/" + backup)).st_mode), 0o600)
        self.assertEqual(Path(self.path(".config/opencode/" + backup)).read_text(encoding="utf-8"), before)
        code, out, _ = self.run_cli("apply", "opencode")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertIn("Summary: 0 files changed.", out, "a second apply changes nothing")
        self.assertEqual(len(self.backups(".config/opencode")), 1, "and writes no backup")

    def test_verify_fails_while_the_stale_entry_is_registered_and_passes_once_it_is_gone(self) -> None:
        launcher = self.launcher("opencode")
        self.opencode_mixed(launcher)
        code, out, _ = self.run_cli("verify", "opencode")
        self.assertEqual(code, M.EXIT_FAILED)
        line, = [ln for ln in out.splitlines() if "fleet-recall" in ln]
        self.assertTrue(line.startswith("FAIL"), out)
        self.assertIn("registered through the local corpus server", line)
        self.assertIn("apply removes it", line)
        self.run_cli("apply", "opencode")
        code, out, _ = self.run_cli("verify", "opencode")
        self.assertEqual(code, M.EXIT_OK, out)
        line, = [ln for ln in out.splitlines() if "fleet-recall" in ln]
        self.assertTrue(line.startswith("PASS"), out)
        self.assertIn("not registered: served by the assigned connection %s" % launcher, line)

    def test_an_entry_this_tool_did_not_write_exactly_is_reported_and_left_alone(self) -> None:
        launcher = self.launcher("opencode")
        bound = {"type": "local", "command": ["python3", self.recall],
                 "environment": {"FLEET_RECALL_INFISICAL_TOKEN_FILE": "/opt/local/fleet-recall.token"}}
        for entry, status in ((bound, "left"), ({"type": "local", "command": ["fleet-recall-mcp"]}, "skipped-foreign")):
            with self.subTest(status=status):
                self.write(self.OPENCODE, json.dumps({"mcp": {"servers": {"fleet-recall": entry}}}, indent=2) + "\n")
                before = self.read(self.OPENCODE)
                plan = M.plan_target("opencode", self.home, "add", False, self.env)
                self.assertEqual([(o.status, o.served_by) for o in plan.outcomes], [(status, launcher)])
                self.assertIsNone(plan.new_text)
                code, out, _ = self.run_cli("verify", "opencode")
                self.assertEqual(code, M.EXIT_OK, out)      # reported, never a failure: apply cannot change it
                self.assertIn("WARN  opencode  fleet-recall", out)
                code, out, _ = self.run_cli("apply", "opencode")
                self.assertEqual(code, M.EXIT_OK, out)
                self.assertIn("Summary: 0 files changed.", out)
                self.assertEqual(self.read(self.OPENCODE), before)
                self.assertEqual(self.backups(".config/opencode"), [])

    def test_a_config_with_no_fleet_recall_gains_nothing(self) -> None:
        self.launcher("mm")
        self.mkdir(".minimax")
        self.write(".minimax/mcp.json", json.dumps({"mcpServers": {"fleet-tools": {"type": "stdio", "command": "x"}}}) + "\n")
        before = self.read(".minimax/mcp.json")
        code, out, _ = self.run_cli("apply", "minimax")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertIn("absent", out)
        self.assertIn("Summary: 0 files changed.", out)
        self.assertEqual(self.read(".minimax/mcp.json"), before)
        self.launcher("fx")
        self.mkdir(".fx")
        code, out, _ = self.run_cli("apply", "fx")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertFalse(os.path.exists(self.path(".fx/mcp.json")), "no config is created for a retired server")
        code, out, _ = self.run_cli("verify", "fx")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertIn("not registered: served by the assigned connection", out)

    def test_remove_takes_out_this_tools_own_entry_whether_or_not_it_is_retired(self) -> None:
        self.opencode_mixed(self.launcher("opencode"))
        code, out, _ = self.run_cli("remove", "opencode")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertIn("removed", out)
        self.assertNotIn("fleet-recall", self.document()["mcp"]["servers"])
        code, out, _ = self.run_cli("remove", "opencode")
        self.assertEqual(code, M.EXIT_OK, out)
        self.assertIn("absent", out)
        self.assertIn("Summary: 0 files changed.", out)

    def test_simple_chat_is_still_registered_beside_a_retired_fleet_recall(self) -> None:
        self.launcher("fx")
        self.mkdir(".fx")
        self.write(".local/bin/simple-chat", "#!/bin/sh\n", mode=0o755)
        fx = M.JSON_BY_KEY["fx"]
        stale = fx.build("fleet-recall", M.server_argv("fleet-recall", self.home, "FX", self.env))
        self.write(".fx/mcp.json", json.dumps({"mcp": {"fleet-recall": stale}}, indent=2) + "\n")
        code, out, err = self.run_cli("apply", "fx", "--with-simple-chat")
        self.assertEqual(code, M.EXIT_OK, out + err)
        self.assertEqual(list(self.load(".fx/mcp.json")["mcp"]), ["simple-chat"])
        self.assertEqual(fx.build("simple-chat", M.server_argv("simple-chat", self.home, "FX", self.env)),
                         self.load(".fx/mcp.json")["mcp"]["simple-chat"])
        self.assertIn("Summary: 1 file changed.", out)


class CallerSeatAliasTests(unittest.TestCase):
    """Owner ruling 2026-10-10: any spelling of GROK followed by BUILD is the seat GROK."""

    MUST = ("GROK-BUILD", "Grok-Build", "grok-build", "grok_build", "Grok Build", "GROK.BUILD", "Grok (Build)",
            "grok/build/", "GrokBuild", "GROK--BUILD!!", "  grok-build\n")
    MUST_NOT = ("GROKBUILDER", "grok-build-bot", "grok2build", "GROK-WEB", "GROK-BOT", "GB-COMPILER", "BF-BUILDER",
                "Grok (Web/iOS)")

    def test_the_constant_equals_the_registry_pattern(self) -> None:
        registry = json.loads((Path(__file__).resolve().parents[3] / "fleet-apps.json").read_text(encoding="utf-8"))
        row = next(r for r in registry["seats"] if r["tag"] == "GROK")
        self.assertEqual(M.GROK_ALIAS_PATTERN, row["aliasPattern"])

    def test_every_spelling_is_grok_in_each_variable(self) -> None:
        for raw in self.MUST:
            with self.subTest(raw=raw):
                self.assertEqual(M.caller_seat({"AGENT_SEAT": raw}), "GROK")
                self.assertEqual(M.caller_seat({"AGENT_TAG": raw}), "GROK")
                self.assertEqual(M.caller_seat({"AGENT_LAUNCHER": "botfleet", "AGENT_LAUNCH_SEAT": raw}), "GROK")

    def test_other_values_come_back_exactly_as_before(self) -> None:
        for raw in self.MUST_NOT + ("GROK", " grok ", "mm", "Claude"):
            with self.subTest(raw=raw):
                self.assertEqual(M.caller_seat({"AGENT_SEAT": raw}), raw.strip().upper())
        self.assertIsNone(M.caller_seat({"AGENT_SEAT": " "}))
        self.assertIsNone(M.caller_seat({"AGENT_SEAT": ""}))

    def test_a_grok_build_session_counts_as_the_grok_seat_for_the_probe_gate(self) -> None:
        self.assertEqual(M.caller_seat({"AGENT_SEAT": "Grok (Build)"}), "GROK")
        self.assertNotEqual(M.caller_seat({"AGENT_SEAT": "grok-build-bot"}), "GROK")


class CliTests(HomeCase):
    def test_apply_needs_a_target(self) -> None:
        code, _, err = self.run_cli("apply")
        self.assertEqual(code, M.EXIT_USAGE)
        self.assertIn("name at least one target", err)

    def test_unknown_target_is_a_usage_error(self) -> None:
        code, _, err = self.run_cli("apply", "emacs")
        self.assertEqual(code, M.EXIT_USAGE)
        self.assertIn("unknown target", err)

    def test_empty_home_is_a_usage_error_never_the_real_home(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(M.main(["plan", "--home", ""], out=out, err=err), M.EXIT_USAGE)
        self.assertIn("--home must not be empty", err.getvalue())
        self.assertEqual(M.main(["plan", "--home", "/nonexistent-dir-xyz"], out=out, err=err), M.EXIT_USAGE)

    def test_aliases(self) -> None:
        self.assertEqual(M._resolve_targets(["muse-code", "mm", "kimi-code", "copilot-cli", "dsh"], True),
                         ["muse", "minimax", "kimi", "copilot", "clutch"])


class MarkedBlockTests(unittest.TestCase):
    def test_upsert_replace_remove_round_trip(self) -> None:
        base = "a: 1\n"
        t1, act = MB.upsert_block(base, "x", "tool", ["- one"])
        self.assertEqual(act, "append")
        t2, act = MB.upsert_block(t1, "x", "tool", ["- one"])
        self.assertEqual((t2, act), (t1, "none"))
        t3, act = MB.upsert_block(t2, "x", "tool", ["- two"])
        self.assertEqual(act, "replace")
        self.assertIn("- two", t3)
        t4, act = MB.remove_block(t3, "x")
        self.assertEqual((t4, act), (base, "remove"))

    def test_other_names_are_ignored_and_malformed_raise(self) -> None:
        text = "# fleet:begin a (managed by t)\n1\n# fleet:end a\n"
        self.assertIsNone(MB.find_block(text, "b"))
        for bad in ("# fleet:begin a\n", "# fleet:end a\n", "# fleet:end a\n# fleet:begin a\n",
                    "# fleet:begin a\n# fleet:end a\n# fleet:begin a\n# fleet:end a\n"):
            with self.subTest(bad=bad), self.assertRaises(MB.BlockError):
                MB.find_block(bad, "a")

    def test_crlf_files_keep_their_line_endings(self) -> None:
        t1, _ = MB.upsert_block("a: 1\r\n", "x", "tool", ["- one"])
        self.assertNotIn("\n", t1.replace("\r\n", ""))
        t2, _ = MB.upsert_block(t1, "x", "tool", ["- two"])
        self.assertNotIn("\n", t2.replace("\r\n", ""))


if __name__ == "__main__":      # pragma: no cover
    unittest.main()
