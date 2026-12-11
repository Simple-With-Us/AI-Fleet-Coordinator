"""MiniMax's seat in the plugin hook command: the command carries the platform seat, the prefix never
overrides a session's own seat, and a broken prefix fails closed instead of widening the guard.

Covers AFC-994: the MiniMax file tool refused every lane write because the hook subprocess carries no
seat variable, so the seat now travels in the hook command, the way it does for Z Code."""

import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

from fleet_lanes.install_tools import (
    PLATFORMS,
    Paths,
    hook_command_executable,
    minimax_hook_command,
    render_minimax_hooks,
    seat_prefix,
)

SEAT = "MM"
HOOK_NAME = "minimax-guard-hook"
REGISTRY_FILE = Path(__file__).resolve().parents[2].parent / "fleet-apps.json"


def registry():
    from fleet_lanes import layout

    return layout.load_registry(REGISTRY_FILE)


class MiniMaxSeatCommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = os.path.join(tmp.name, "home")
        self.stable = os.path.join(self.home, "stable")
        os.makedirs(self.stable, exist_ok=True)
        self.paths = Paths(home=self.home, stable=self.stable)

    def test_the_platform_seats_minimax_as_mm(self):
        self.assertEqual(PLATFORMS["minimax"].seat, SEAT)

    def test_the_hook_command_carries_the_seat_prefix(self):
        command = minimax_hook_command(self.paths)
        self.assertTrue(command.startswith(seat_prefix(SEAT)))
        self.assertIn(shlex.quote(os.path.join(self.stable, HOOK_NAME)), command)

    def test_the_plugin_hook_document_holds_the_prefixed_command(self):
        doc = json.loads(render_minimax_hooks(self.paths))
        command = doc["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertEqual(command, minimax_hook_command(self.paths))
        self.assertIn(seat_prefix(SEAT), command)

    def test_the_prefix_names_a_seat_the_registry_knows(self):
        self.assertIsNotNone(registry().seat_by_name(SEAT))


class HookCommandExecutableTests(unittest.TestCase):
    """The verifier must find the hook past the seat prefix, or it refuses the install."""

    def test_a_prefixed_command_names_the_hook(self):
        hook = "/apps/lane-tools/minimax-guard-hook"
        command = '%s %s' % (seat_prefix(SEAT), hook)
        self.assertEqual(hook_command_executable(command), hook)

    def test_a_plain_command_names_its_executable(self):
        self.assertEqual(
            hook_command_executable("/apps/lane-tools/minimax-guard-hook --format claude"),
            "/apps/lane-tools/minimax-guard-hook",
        )

    def test_a_command_with_no_executable_names_nothing(self):
        self.assertEqual(hook_command_executable(""), "")

    def test_an_env_prefix_without_an_assignment_names_the_hook(self):
        hook = "/apps/lane-tools/minimax-guard-hook"
        self.assertEqual(hook_command_executable("env %s" % hook), hook)

    def test_an_env_split_string_names_the_hook_inside_it(self):
        """`env -S` carries the whole command in one operand, so it is split, not dropped."""
        hook = "/apps/lane-tools/minimax-guard-hook"
        self.assertEqual(
            hook_command_executable('env -S "AGENT_SEAT=MM %s"' % hook), hook
        )
        self.assertEqual(hook_command_executable("env -S"), "")
        self.assertEqual(hook_command_executable('env --split-string "AGENT_SEAT=MM %s"' % hook), hook)

    def test_an_env_option_never_becomes_the_executable(self):
        """An option, and an option's operand, are not the hook."""
        hook = "/apps/lane-tools/minimax-guard-hook"
        for prefix in ("env -u FOO", "env --unset FOO", "env --unset=FOO", "env -i"):
            with self.subTest(prefix=prefix):
                self.assertEqual(hook_command_executable("%s %s" % (prefix, hook)), hook)


class SeatPrefixExpansionTests(unittest.TestCase):
    """The prefix is read by a shell: it expands to the platform seat, and a declared seat wins."""

    def expand(self, seat, env):
        command = "%s /usr/bin/env" % seat_prefix(seat)
        result = subprocess.run(
            ["/bin/sh", "-c", command], capture_output=True, text=True, env=env
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_no_declared_seat_takes_the_platform_seat(self):
        out = self.expand(SEAT, {"PATH": "/usr/bin:/bin"})
        self.assertIn("AGENT_SEAT=%s" % SEAT, out)

    def test_a_declared_seat_wins(self):
        for name in ("AGENT_LAUNCH_SEAT", "AGENT_SEAT", "AGENT_TAG"):
            with self.subTest(name=name):
                out = self.expand(SEAT, {"PATH": "/usr/bin:/bin", name: "ZC"})
                self.assertIn("AGENT_SEAT=ZC", out)
                self.assertNotIn("AGENT_SEAT=%s" % SEAT, out)

    def test_a_seat_the_registry_does_not_know_names_no_seat(self):
        """A broken prefix cannot widen the guard: an unknown seat leaves the write refused."""
        from fleet_lanes import file_guard

        seat = file_guard.trusted_seat({"AGENT_SEAT": "${AGENT_SEAT:-MM}"}, registry())
        self.assertIsNone(seat)


if __name__ == "__main__":
    unittest.main()
