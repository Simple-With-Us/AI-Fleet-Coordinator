#!/usr/bin/env python3
"""Tests for scripts/check-infisical-machine-identity.py (service tokens only).

    python3 scripts/test_check_infisical_machine_identity.py

Fixtures copy the shapes found in the fleet repos on 2026-12-11:  Usage-Monitor's
and Socratic-Trade's ``infisical login --method=universal-auth``, congress-trading-shared's
universal-auth login POST, DealDex's ``infisical-fetch.mjs`` login and
``cursor-cloud-start.sh`` fallback, BotFleet's ``machine-identity`` auth method, and the
strip/refuse lists AFC itself keeps (which must NOT be flagged).  Nothing here reads a
real secret or the network.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "check-infisical-machine-identity.py"


def _load():
    loader = importlib.machinery.SourceFileLoader("check_infisical_machine_identity", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod  # @dataclass looks its module up here
    loader.exec_module(mod)
    return mod


lint = _load()


def messages(path: str, text: str) -> list[tuple[int, str]]:
    return [(f.line, f.message) for f in lint.scan_text(path, text)]


class UniversalAuthEndpointTests(unittest.TestCase):
    def test_login_endpoint_is_flagged(self):
        found = messages(
            "scripts/infisical-fetch.mjs",
            "const res = await fetch(`${siteUrl}/api/v1/auth/universal-auth/login`, {\n",
        )
        self.assertEqual([line for line, _ in found], [1])
        self.assertIn("machine identity", found[0][1])

    def test_endpoint_in_a_comment_is_not_flagged(self):
        text = (
            "// POST /api/v1/auth/universal-auth/login -- returns the token\n"
            "# POST /api/v1/auth/universal-auth/login\n"
        )
        self.assertEqual(messages("scripts/infisical-fetch.mjs", text), [])

    def test_endpoint_in_a_docstring_is_not_flagged(self):
        text = '"""The endpoint /api/v1/auth/universal-auth/login is retired."""\n'
        self.assertEqual(messages("scripts/infisical-settings.py", text), [])

    def test_endpoint_in_a_test_file_is_out_of_scope(self):
        text = 'url = "https://app.infisical.example/api/v1/auth/universal-auth/login"\n'
        self.assertEqual(messages("server/infisical-client.test.ts", text), [])
        self.assertEqual(messages("scripts/tests/test_login.py", text), [])

    def test_service_token_login_is_not_flagged(self):
        text = (
            "const res = await fetch(`${siteUrl}/api/v3/secrets/raw`, {\n"
            "  headers: { authorization: token },\n})\n"
        )
        self.assertEqual(messages("scripts/infisical-fetch.mjs", text), [])


class UniversalAuthCliTests(unittest.TestCase):
    def test_cli_login_is_flagged(self):
        found = messages(
            "scripts/infisical-run.mjs",
            'const loginArgs = ["login", "--method=universal-auth", "--silent"];\n',
        )
        self.assertEqual([line for line, _ in found], [1])

    def test_spaced_flag_is_flagged(self):
        found = messages(
            "scripts/infisical-run.mjs",
            'spawnSync("infisical", ["login", "--method universal-auth"]);\n',
        )
        self.assertEqual([line for line, _ in found], [1])

    def test_split_argument_cli_login_is_flagged(self):
        # The argv-array form the .mjs and .py callers spawn the CLI with.
        found = messages(
            "scripts/infisical-run.mjs",
            'spawnSync("infisical", ["login", "--method", "universal-auth"]);\n',
        )
        self.assertEqual([line for line, _ in found], [1])

    def test_quoted_split_argument_cli_login_is_flagged(self):
        found = messages(
            "scripts/infisical-run.mjs",
            'const args = ["login", "--method", "universal-auth", "--silent"];\n',
        )
        self.assertEqual([line for line, _ in found], [1])

    def test_plain_login_is_not_flagged(self):
        text = 'spawnSync("infisical", ["login", "--silent", "--plain"]);\n'
        self.assertEqual(messages("scripts/infisical-run.mjs", text), [])


class MachineIdentityMethodTests(unittest.TestCase):
    def test_auth_method_enum_is_flagged(self):
        found = messages(
            "server/config.ts",
            'const infisicalAuthMethodSchema = z.enum(["service-token", "machine-identity"]);\n',
        )
        self.assertEqual([line for line, _ in found], [1])

    def test_auth_method_comparison_is_flagged(self):
        found = messages(
            "server/infisical.ts",
            '  if (settings.authMethod === "machine-identity") return hasMachineIdentity(settings);\n',
        )
        self.assertEqual([line for line, _ in found], [1])

    def test_the_word_in_a_comment_is_not_flagged(self):
        text = "// a machine-identity variable in the environment refuses the run\n"
        self.assertEqual(messages("scripts/fleet_rag/nightly_job.py", text), [])

    def test_the_word_without_an_auth_context_is_not_flagged(self):
        text = 'raise CollectionHealthError("machine-identity:" + blocked)\n'
        self.assertEqual(messages("scripts/fleet_rag/collection_health.py", text), [])


class CredentialBindingTests(unittest.TestCase):
    def test_environment_property_read_is_flagged(self):
        found = messages(
            "scripts/infisical-universal-fetch.mjs",
            'const clientId = String(process.env.INFISICAL_AUTOMATION_CLIENT_ID ?? "").trim();\n',
        )
        self.assertEqual([line for line, _ in found], [1])
        self.assertIn("INFISICAL_AUTOMATION_CLIENT_ID", found[0][1])

    def test_python_environ_read_is_flagged(self):
        found = messages("scripts/loader.py", 'client_id = os.environ["INFISICAL_CLIENT_ID"]\n')
        self.assertEqual([line for line, _ in found], [1])

    def test_shell_dereference_is_flagged(self):
        found = messages(
            "scripts/cursor-cloud-start.sh",
            '[ -n "${INFISICAL_CLIENT_ID:-}" ] || missing+=("INFISICAL_CLIENT_ID")\n',
        )
        self.assertEqual([line for line, _ in found], [1])

    def test_mapping_key_is_flagged(self):
        found = messages(
            "src/lib/server/app-settings.ts",
            "  const clientId = overrides?.clientId ?? clean(env.INFISICAL_CLIENT_ID);\n",
        )
        self.assertEqual([line for line, _ in found], [1])

    def test_keychain_account_argument_is_flagged(self):
        found = messages(
            "scripts/infisical-bootstrap-env.mjs",
            'const value = execFileSync("security", ["find-generic-password", "-s", '
            '"socratic-trade-bootstrap", "-a", "INFISICAL_ST_CLIENT_ID", "-w"]);\n',
        )
        self.assertEqual([line for line, _ in found], [1])

    def test_workflow_secret_reference_is_flagged(self):
        found = messages(
            ".github/workflows/fleet-activity-site.yml",
            "          client-id: ${{ secrets.INFISICAL_UNIVERSAL_AUTH_CLIENT_ID }}\n",
        )
        self.assertEqual([line for line, _ in found], [1])
        self.assertIn("INFISICAL_UNIVERSAL_AUTH_CLIENT_ID", found[0][1])

    def test_workflow_variable_reference_is_flagged(self):
        found = messages(
            ".github/workflows/fleet-activity-site.yml",
            "          client-secret: ${{ vars.INFISICAL_CLIENT_SECRET }}\n",
        )
        self.assertEqual([line for line, _ in found], [1])

    def test_a_service_token_binding_is_not_flagged(self):
        text = (
            'env: {"INFISICAL_TOKEN": token}\n'
            "const token = process.env.INFISICAL_AI_FLEET_COORDINATOR_TOKEN;\n"
            'os.environ["INFISICAL_TOKEN"] = token\n'
        )
        self.assertEqual(messages("scripts/loader.py", text), [])


class StripAndRefuseListTests(unittest.TestCase):
    """AFC's own lists name these variables to remove them.  They are compliant."""

    def test_a_strip_tuple_is_not_flagged(self):
        text = (
            "DROP_FROM_CHILD = (\n"
            '    "INFISICAL_AUTOMATION_CLIENT_ID",\n'
            '    "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID",\n'
            ")\n"
        )
        self.assertEqual(messages("scripts/fleet_knobs/setter.py", text), [])

    def test_a_refuse_set_is_not_flagged(self):
        text = (
            "MACHINE_IDENTITY_ENV = (\n"
            '    "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID",\n'
            '    "INFISICAL_CLIENT_SECRET",\n'
            ")\n"
        )
        self.assertEqual(messages("scripts/fleet_rag/nightly_job.py", text), [])

    def test_a_named_constant_holding_the_name_is_not_flagged(self):
        text = (
            'ENV_CLIENT_ID = "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID"\n'
            'UNIVERSAL_AUTH_SECRET_ENV_NAME = "INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET"\n'
        )
        self.assertEqual(messages("scripts/fleet_infisical.py", text), [])

    def test_a_name_listed_inside_a_workflow_script_is_not_flagged(self):
        text = (
            '              "INFISICAL_CLIENT_ID", "INFISICAL_AUTOMATION_CLIENT_ID",\n'
            '              "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID",\n'
        )
        self.assertEqual(messages(".github/workflows/auto-merge-reusable.yml", text), [])


class ScopeTests(unittest.TestCase):
    def test_markdown_and_json_are_out_of_scope(self):
        text = "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID /api/v1/auth/universal-auth/login\n"
        self.assertEqual(messages("docs/notes.md", text), [])
        self.assertEqual(messages("package.json", text), [])

    def test_the_lint_does_not_lint_itself(self):
        found = messages(
            "scripts/check-infisical-machine-identity.py",
            'UNIVERSAL_AUTH_ENDPOINT = re.compile(r"/api/v1/auth/universal-auth/login")\n',
        )
        self.assertEqual(found, [])

    def test_swift_source_is_in_scope(self):
        # HogHunter reads a machine identity from the keychain in Swift, so the
        # gate has to see .swift files too.
        text = 'let url = "https://app.infisical.com/api/v1/auth/universal-auth/login"\n'
        found = messages("Sources/Infisical/InfisicalSettings.swift", text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][0], 1)

    def test_a_swift_test_file_is_out_of_scope(self):
        # XCTest lives in a capital-T Tests/ directory with a Tests.swift name.
        text = 'let url = "https://app.infisical.com/api/v1/auth/universal-auth/login"\n'
        self.assertEqual(messages("Tests/HogHunterTests/InfisicalSettingsTests.swift", text), [])
        self.assertEqual(len(messages("Sources/Infisical/InfisicalSettings.swift", text)), 1)

    def test_the_allow_marker_skips_a_line(self):
        text = (
            "const clientId = process.env.INFISICAL_CLIENT_ID;  "
            "# infisical-machine-identity: allow\n"
        )
        self.assertEqual(messages("scripts/legacy.py", text), [])


class CliTests(unittest.TestCase):
    def test_a_clean_tree_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            (root / "scripts" / "ok.py").write_text('token = os.environ["INFISICAL_TOKEN"]\n')
            out = io.StringIO()
            with redirect_stdout(out):
                code = lint.main([str(root)])
            self.assertEqual(code, 0, out.getvalue())

    def test_a_dirty_tree_exits_one_and_prints_path_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            (root / "scripts" / "bad.py").write_text(
                'res = post("/api/v1/auth/universal-auth/login")\n'
            )
            out = io.StringIO()
            with redirect_stdout(out):
                code = lint.main([str(root)])
            self.assertEqual(code, 1)
            self.assertIn("scripts/bad.py:1:", out.getvalue())

    def test_the_script_runs_as_a_command(self):
        # A temp tree, so the test does not walk the whole repo.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            (root / "scripts" / "ok.py").write_text('token = os.environ["INFISICAL_TOKEN"]\n')
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), str(root)],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
