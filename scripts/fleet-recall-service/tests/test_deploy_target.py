#!/usr/bin/env python3
"""Unit tests for the fleet-recall deploy target resolver.

The identifiers themselves are private deployment inventory, so every value in
this file is a placeholder.  What is under test is where a value comes from and
which error names the missing one, never the value itself.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deploy_target
from deploy_target import (
    ENV_INVENTORY,
    ENV_PROJECT_ID,
    ENV_SERVER_ID,
    PROJECT_VALUE,
    SERVER_VALUE,
    DeployTargetError,
    DeployTargetInventoryError,
    resolve_deploy_target,
)

FAKE_PROJECT = "placeholder-project-id"
FAKE_SERVER = "placeholder-server-id"

# A Coolify id is 24 lowercase alphanumeric characters.  No file in this
# service may carry one in plain text.
ID_SHAPED = re.compile(r"\b[a-z0-9]{24}\b")


class ResolveFromEnvironment(unittest.TestCase):
    """The operator environment carries both identifiers."""

    def test_resolves_both_from_the_environment(self):
        target = resolve_deploy_target(
            env={ENV_PROJECT_ID: FAKE_PROJECT, ENV_SERVER_ID: FAKE_SERVER},
            inventory={},
        )
        self.assertEqual(target.project_id, FAKE_PROJECT)
        self.assertEqual(target.server_id, FAKE_SERVER)

    def test_environment_wins_over_the_inventory(self):
        target = resolve_deploy_target(
            env={ENV_PROJECT_ID: FAKE_PROJECT, ENV_SERVER_ID: FAKE_SERVER},
            inventory={"coolify_project_id": "other", "coolify_server_id": "other"},
        )
        self.assertEqual(target.project_id, FAKE_PROJECT)
        self.assertEqual(target.server_id, FAKE_SERVER)

    def test_blank_environment_values_do_not_count(self):
        with self.assertRaises(DeployTargetError) as caught:
            resolve_deploy_target(
                env={ENV_PROJECT_ID: "   ", ENV_SERVER_ID: ""},
                inventory={},
            )
        self.assertEqual(caught.exception.value, PROJECT_VALUE)


class ResolveFromInventory(unittest.TestCase):
    """The local deployment inventory carries both identifiers."""

    def _write(self, body: str, suffix: str = ".json") -> str:
        handle = tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False, encoding="utf-8")
        try:
            handle.write(body)
        finally:
            handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_resolves_both_from_a_json_inventory(self):
        path = self._write(
            json.dumps({"coolify_project_id": FAKE_PROJECT, "coolify_server_id": FAKE_SERVER})
        )
        target = resolve_deploy_target(env={}, inventory_paths_arg=[Path(path)])
        self.assertEqual(target.project_id, FAKE_PROJECT)
        self.assertEqual(target.server_id, FAKE_SERVER)

    def test_resolves_both_from_a_key_value_inventory(self):
        path = self._write(
            "# operator inventory\n%s = %s\n%s = %s\n"
            % ("coolify_project_id", FAKE_PROJECT, "coolify_server_id", FAKE_SERVER),
            suffix=".txt",
        )
        target = resolve_deploy_target(env={}, inventory_paths_arg=[Path(path)])
        self.assertEqual(target.project_id, FAKE_PROJECT)
        self.assertEqual(target.server_id, FAKE_SERVER)

    def test_resolves_both_from_a_labelled_inventory_row(self):
        path = self._write(
            "| Coolify **project** UUID | `%s` |\n| Coolify **server** UUID | `%s` |\n"
            % (FAKE_PROJECT, FAKE_SERVER),
            suffix=".md",
        )
        target = resolve_deploy_target(env={}, inventory_paths_arg=[Path(path)])
        self.assertEqual(target.project_id, FAKE_PROJECT)
        self.assertEqual(target.server_id, FAKE_SERVER)

    def test_inventory_path_comes_from_the_environment(self):
        path = self._write(
            json.dumps({"coolify_project_id": FAKE_PROJECT, "coolify_server_id": FAKE_SERVER})
        )
        target = resolve_deploy_target(env={ENV_INVENTORY: path}, inventory_paths_arg=None)
        self.assertEqual(target.project_id, FAKE_PROJECT)
        self.assertEqual(target.server_id, FAKE_SERVER)

    def test_a_missing_inventory_file_is_not_an_error_by_itself(self):
        with self.assertRaises(DeployTargetError) as caught:
            resolve_deploy_target(
                env={},
                inventory_paths_arg=[Path("/nonexistent/recall-inventory.json")],
            )
        self.assertEqual(caught.exception.value, PROJECT_VALUE)

    def test_an_unreadable_inventory_is_reported_as_such(self):
        path = self._write("{ this is not json")
        with self.assertRaises(DeployTargetInventoryError):
            resolve_deploy_target(env={}, inventory_paths_arg=[Path(path)])


class WrongValueIsRefused(unittest.TestCase):
    """A row that is not the deploy target never stands in for it."""

    def _write(self, body: str) -> str:
        handle = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8")
        try:
            handle.write(body)
        finally:
            handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_an_app_row_is_not_read_as_the_project(self):
        path = self._write(
            "| Socratic.Trade | `some-other-app-uuid` | https://socratictrade.com |\n"
        )
        with self.assertRaises(DeployTargetError) as caught:
            resolve_deploy_target(env={}, inventory_paths_arg=[Path(path)])
        self.assertEqual(caught.exception.value, PROJECT_VALUE)

    def test_two_server_rows_are_ambiguous_rather_than_guessed(self):
        path = self._write(
            "| Coolify **server** UUID | `%s` | one server |\n"
            "| Coolify server uuid `%s` | Oracle Coolify server |\n"
            % (FAKE_SERVER, "another-placeholder-server")
        )
        with self.assertRaises(DeployTargetError) as caught:
            resolve_deploy_target(
                env={ENV_PROJECT_ID: FAKE_PROJECT},
                inventory_paths_arg=[Path(path)],
            )
        error = caught.exception
        self.assertEqual(error.value, SERVER_VALUE)
        self.assertIn(SERVER_VALUE, str(error))
        self.assertIn(ENV_SERVER_ID, str(error))

    def test_the_environment_breaks_the_ambiguity(self):
        path = self._write(
            "| Coolify **server** UUID | `%s` | one server |\n"
            "| Coolify server uuid `%s` | Oracle Coolify server |\n"
            % (FAKE_SERVER, "another-placeholder-server")
        )
        target = resolve_deploy_target(
            env={ENV_PROJECT_ID: FAKE_PROJECT, ENV_SERVER_ID: FAKE_SERVER},
            inventory_paths_arg=[Path(path)],
        )
        self.assertEqual(target.server_id, FAKE_SERVER)


class MissingValue(unittest.TestCase):
    """Neither source carries the value: the error names it."""

    def test_the_error_names_the_missing_project(self):
        with self.assertRaises(DeployTargetError) as caught:
            resolve_deploy_target(env={ENV_SERVER_ID: FAKE_SERVER}, inventory={})
        error = caught.exception
        self.assertEqual(error.value, PROJECT_VALUE)
        self.assertIn(PROJECT_VALUE, str(error))
        self.assertIn(ENV_PROJECT_ID, str(error))

    def test_the_error_names_the_missing_server(self):
        with self.assertRaises(DeployTargetError) as caught:
            resolve_deploy_target(env={ENV_PROJECT_ID: FAKE_PROJECT}, inventory={})
        error = caught.exception
        self.assertEqual(error.value, SERVER_VALUE)
        self.assertIn(SERVER_VALUE, str(error))
        self.assertIn(ENV_SERVER_ID, str(error))

    def test_the_error_names_the_first_missing_value_and_lists_the_other(self):
        with self.assertRaises(DeployTargetError) as caught:
            resolve_deploy_target(env={}, inventory={})
        error = caught.exception
        self.assertEqual(error.value, PROJECT_VALUE)
        self.assertIn(SERVER_VALUE, str(error))

    def test_the_error_is_raised_with_no_source_at_all(self):
        with self.assertRaises(DeployTargetError):
            resolve_deploy_target(
                env={},
                inventory_paths_arg=[Path("/nonexistent/recall-inventory.json")],
            )


class CommandLine(unittest.TestCase):
    """The helper prints the identifiers for an operator to paste."""

    def test_prints_both_identifiers(self):
        stdout = StringIO()
        original = dict(os.environ)
        os.environ[ENV_PROJECT_ID] = FAKE_PROJECT
        os.environ[ENV_SERVER_ID] = FAKE_SERVER
        try:
            with redirect_stdout(stdout):
                code = deploy_target.main([])
        finally:
            os.environ.clear()
            os.environ.update(original)
        self.assertEqual(code, 0)
        self.assertIn(FAKE_PROJECT, stdout.getvalue())
        self.assertIn(FAKE_SERVER, stdout.getvalue())

    def test_exits_nonzero_and_names_the_missing_value(self):
        stderr = StringIO()
        original = dict(os.environ)
        for name in (ENV_PROJECT_ID, ENV_SERVER_ID, ENV_INVENTORY):
            os.environ.pop(name, None)
        try:
            with redirect_stderr(stderr):
                code = deploy_target.main(["--inventory", "/nonexistent/recall-inventory.json"])
        finally:
            os.environ.clear()
            os.environ.update(original)
        self.assertEqual(code, 2)
        self.assertIn(PROJECT_VALUE, stderr.getvalue())


class NothingIsCommitted(unittest.TestCase):
    """The deploy files carry no deployment identifier in plain text."""

    def _files(self):
        return [
            ROOT / "README.md",
            ROOT / "compose.example.yaml",
            ROOT / "deploy_target.py",
            ROOT / "tests" / "test_deploy_target.py",
        ]

    def test_no_deploy_file_carries_an_id_shaped_token(self):
        for path in self._files():
            with self.subTest(path=path.name):
                found = sorted(set(ID_SHAPED.findall(path.read_text(encoding="utf-8"))))
                self.assertEqual(
                    found,
                    [],
                    "%s carries an id-shaped token; keep deployment inventory out of the repo"
                    % path.name,
                )

    def test_the_runbook_points_at_the_helper_instead_of_the_identifiers(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("deploy_target.py", readme)
        compose = (ROOT / "compose.example.yaml").read_text(encoding="utf-8")
        self.assertIn("deploy_target.py", compose)

    def test_the_helper_is_importable_from_its_own_directory(self):
        self.assertTrue(hasattr(deploy_target, "resolve_deploy_target"))
        self.assertTrue((ROOT / "deploy_target.py").is_file())


if __name__ == "__main__":
    unittest.main()
