"""Muse Code's file guard adapter (muse_file_guard_hook.py) and its fleet hook wiring.

    cd scripts && python3 -m unittest fleet_lanes.tests.test_muse_file_guard_hook -v

Synthetic paths only:  the guard reads path strings and never opens them.  The fleet
wiring is proven through fleet_guard_hook.main, the way the stable fleet-guard-hook
runs it, for --format muse and for formats that must not gain file-tool behavior.
"""

import io
import json
import os
import tempfile
import unittest
from unittest import mock

from fleet_lanes import fleet_guard_hook as fleet
from fleet_lanes import guard
from fleet_lanes import muse_file_guard_hook as muse_file

CODE_FILE = "Code/BotFleet/src/file.py"
OWN_LANE = "apps/lanes/BotFleet/muse-code-work/file.py"
OTHER_LANE = "apps/lanes/BotFleet/codex-work/file.py"


class AdapterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = os.path.realpath(tmp.name)
        self.code_cwd = os.path.join(self.home, "Code", "BotFleet")

    def payload(self, tool, path, field="path", cwd=None, key="tool_name", input_key="tool_input"):
        return {
            key: tool,
            input_key: {field: path},
            "cwd": self.home if cwd is None else cwd,
        }

    def seated(self, **extra):
        return guard.make_context(dict({"HOME": self.home}, **extra), home=self.home)

    def decide(self, payload, ctx):
        return muse_file.decide(payload, ctx)[0]

    def decide_ambient(self, payload, **extra):
        """decide with no caller context:  the adapter builds its own from the environment."""
        with mock.patch.dict(os.environ, dict({"HOME": self.home}, **extra), clear=True):
            return muse_file.decide(payload)[0]

    def test_the_tool_map_is_muse_codes_file_tools(self):
        self.assertEqual(
            dict(muse_file.MUSE_FILE_TOOLS.kinds),
            {"read_file": "read", "write_file": "write", "edit_file": "write"},
        )
        self.assertEqual(muse_file.MUSE_FILE_TOOLS.path_fields, ("path", "file_path", "filePath"))
        self.assertEqual(muse_file.MUSE_FILE_POLICY.label, "Muse")
        self.assertFalse(muse_file.MUSE_FILE_POLICY.deny_integration_reads)

    def test_a_write_to_tmp_from_a_code_session_is_allowed_by_its_target(self):
        # The live-only guard's bug:  a file target outside ~/Code and ~/apps/lanes fell
        # through to a cwd-based deny, so this write was refused.  The target is judged.
        payload = self.payload("write_file", "/tmp/probe", cwd=self.code_cwd)
        self.assertIsNone(self.decide(payload, self.seated(AGENT_SEAT="MC")))
        self.assertIsNone(self.decide_ambient(payload))

    def test_the_integration_tree_is_readable_and_never_writable(self):
        ctx = self.seated(AGENT_SEAT="MC")
        self.assertIsNone(self.decide(self.payload("read_file", CODE_FILE), ctx))
        for tool in ("write_file", "edit_file"):
            with self.subTest(tool=tool):
                reason = self.decide(self.payload(tool, CODE_FILE), ctx)
                self.assertIn("integration tree", reason)
                self.assertTrue(reason.startswith("Muse file tool"))

    def test_tool_name_spellings_and_path_fields_are_normalized(self):
        ctx = self.seated(AGENT_SEAT="MC")
        cases = (
            self.payload("muse.write_file", CODE_FILE),
            self.payload("write_file", CODE_FILE, field="file_path"),
            self.payload("edit_file", CODE_FILE, field="filePath", key="toolName"),
            self.payload(
                "muse.read_file", ".secrets/x", key="toolName", input_key="toolInput"
            ),
        )
        for payload in cases:
            with self.subTest(payload=payload):
                self.assertIsNotNone(self.decide(payload, ctx))
        self.assertIn(
            "secret-bearing",
            self.decide(self.payload("read_file", ".secrets/x", field="filePath"), ctx),
        )
        # a path under a field the map does not name is no file operation at all
        self.assertIsNone(
            self.decide(self.payload("write_file", CODE_FILE, field="other_field"), ctx)
        )

    def test_own_lane_write_is_allowed_with_no_ambient_seat(self):
        # No launcher or seat decision in the environment:  the adapter supplies the
        # Muse platform seat MC, so its own muse-code lane is writable.
        self.assertIsNone(self.decide_ambient(self.payload("edit_file", OWN_LANE)))

    def test_another_seats_lane_is_refused_with_no_ambient_seat(self):
        # "another seat", not "identity is unavailable":  the MC default really applied.
        self.assertIn(
            "another seat", self.decide_ambient(self.payload("write_file", OTHER_LANE))
        )

    def test_a_launcher_decision_is_never_overridden_by_the_platform_seat(self):
        # An explicit launcher assignment wins over everything.
        self.assertIsNone(
            self.decide_ambient(
                self.payload("write_file", OTHER_LANE),
                AGENT_LAUNCHER="BotFleet",
                AGENT_LAUNCH_SEAT="CODEX",
            )
        )
        self.assertIn(
            "another seat",
            self.decide_ambient(
                self.payload("write_file", OWN_LANE),
                AGENT_LAUNCHER="BotFleet",
                AGENT_LAUNCH_SEAT="CODEX",
            ),
        )
        # A launcher present without an assigned seat still names no identity.
        self.assertIn(
            "identity is unavailable",
            self.decide_ambient(self.payload("write_file", OWN_LANE), AGENT_LAUNCHER="BotFleet"),
        )
        # An ambient seat or tag is a decision too.
        for extra in ({"AGENT_SEAT": "CODEX"}, {"AGENT_TAG": "CODEX"}):
            with self.subTest(extra=extra):
                self.assertIn(
                    "another seat",
                    self.decide_ambient(self.payload("write_file", OWN_LANE), **extra),
                )

    def test_a_caller_built_context_is_used_exactly_as_given(self):
        # The MC default is only for a context the adapter builds itself.
        self.assertIn(
            "identity is unavailable",
            self.decide(self.payload("write_file", OWN_LANE), self.seated()),
        )

    def test_secret_paths_are_refused_for_reads_and_writes(self):
        ctx = self.seated(AGENT_SEAT="MC")
        for tool in ("read_file", "write_file", "edit_file"):
            with self.subTest(tool=tool):
                self.assertIn("secret-bearing", self.decide(self.payload(tool, ".env"), ctx))

    def test_non_file_tools_are_not_judged(self):
        ctx = self.seated(AGENT_SEAT="MC")
        for payload in (
            {"tool_name": "bash", "tool_input": {"command": "cat ~/.secrets/x"}},
            {"tool_name": "muse.bash", "tool_input": {"command": "ps aux"}},
            {"tool_name": "search", "tool_input": {"path": ".secrets/x"}},
            {"tool_name": "write", "tool_input": {"path": CODE_FILE}},
            {"tool_input": {"path": CODE_FILE}},
            {},
        ):
            with self.subTest(payload=payload):
                self.assertIsNone(muse_file.decide(payload, ctx)[0])
        self.assertIsNone(muse_file.canonical_tool({"tool_name": 3}))
        self.assertIsNone(muse_file.normalized_payload({"tool_name": "read_file"}))

    def test_a_policy_crash_refuses_muse_file_tools_and_allows_the_rest(self):
        with mock.patch.object(muse_file, "file_reason", side_effect=RuntimeError("boom")):
            for tool in ("read_file", "write_file", "muse.edit_file"):
                with self.subTest(tool=tool):
                    reason = muse_file.decide({"tool_name": tool, "tool_input": {"path": "x"}})[0]
                    self.assertIn("could not check this call", reason)
                    self.assertIn("verify muse", reason)
            self.assertIsNone(
                muse_file.decide({"tool_name": "bash", "tool_input": {"command": "ls"}})[0]
            )

    def test_main_writes_the_muse_deny_shape_and_nothing_on_allow(self):
        out = io.StringIO()
        payload = self.payload("read_file", "~/.secrets/x", cwd=self.home)
        with mock.patch.dict(os.environ, {"HOME": self.home}, clear=True):
            self.assertEqual(
                muse_file.main(stdin=io.StringIO(json.dumps(payload)), stdout=out), 0
            )
        body = json.loads(out.getvalue())
        self.assertEqual(body["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("Muse file tool", body["hookSpecificOutput"]["permissionDecisionReason"])
        for raw in ("[]", "null"):
            with self.subTest(raw=raw):
                out = io.StringIO()
                self.assertEqual(muse_file.main(stdin=io.StringIO(raw), stdout=out), 0)
                self.assertEqual(out.getvalue(), "")
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(
            muse_file.main(stdin=io.StringIO("invalid"), stdout=out, stderr=err), 0
        )
        self.assertEqual(out.getvalue(), "")
        self.assertIn("fail-open (JSONDecodeError)", err.getvalue())


class FleetWiringTests(unittest.TestCase):
    """--format muse reaches the adapter;  every other format keeps the shell-only contract."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = os.path.realpath(tmp.name)
        env = mock.patch.dict(os.environ, {"HOME": self.home}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def run_hook(self, payload, fmt):
        out, err = io.StringIO(), io.StringIO()
        code = fleet.main(
            ["--format", fmt],
            stdin=io.StringIO(json.dumps(payload)),
            stdout=out,
            stderr=err,
        )
        return code, out.getvalue(), err.getvalue()

    def file_payload(self, tool, path, cwd=None):
        return {
            "tool_name": tool,
            "tool_input": {"path": path},
            "cwd": self.home if cwd is None else cwd,
        }

    def test_muse_format_denies_an_integration_write_and_a_secret_read(self):
        for tool, path, marker in (
            ("write_file", CODE_FILE, "integration tree"),
            ("muse.edit_file", CODE_FILE, "integration tree"),
            ("read_file", ".secrets/x", "secret-bearing"),
        ):
            with self.subTest(tool=tool, path=path):
                code, out, _ = self.run_hook(self.file_payload(tool, path), "muse")
                self.assertEqual(code, 0)
                reason = json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]
                self.assertIn(marker, reason)
                self.assertTrue(reason.startswith("Muse file tool"))

    def test_muse_format_allows_a_tmp_write_and_an_integration_read(self):
        code_cwd = os.path.join(self.home, "Code", "BotFleet")
        for payload in (
            self.file_payload("write_file", "/tmp/probe", cwd=code_cwd),
            self.file_payload("read_file", CODE_FILE),
            self.file_payload("edit_file", OWN_LANE),
            {"tool_name": "search", "tool_input": {"path": ".secrets/x"}, "cwd": self.home},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.run_hook(payload, "muse"), (0, "", ""))

    def test_muse_format_refuses_another_seats_lane(self):
        code, out, _ = self.run_hook(self.file_payload("write_file", OTHER_LANE), "muse")
        self.assertEqual(code, 0)
        self.assertIn("another seat", out)

    def test_no_other_format_gains_muse_file_tool_behavior(self):
        payload = self.file_payload("write_file", CODE_FILE)
        for fmt in ("claude", "codex", "grok", "cursor", "kimi"):
            with self.subTest(fmt=fmt):
                self.assertEqual(self.run_hook(payload, fmt), (0, "", ""))
        # The library entry point without a format is the shell-only contract too.
        self.assertEqual(fleet.decide(payload), (None, ""))
        self.assertIsNotNone(fleet.decide(payload, fmt="muse")[0])

    def test_muse_format_traces_unreadable_input_and_keeps_the_lane_guards_answer(self):
        # The wrapper may add work but never change the guard's answer, so
        # unreadable input stays an allow; it is no longer silent, though.
        out, err = io.StringIO(), io.StringIO()
        code = fleet.main(
            ["--format", "muse"], stdin=io.StringIO("invalid"), stdout=out, stderr=err
        )
        self.assertEqual((code, out.getvalue()), (0, ""))
        self.assertIn("fail-open (JSONDecodeError)", err.getvalue())
        # Readable JSON that is not a call object allows silently, both formats.
        self.assertEqual(self.run_hook("[]", "muse"), (0, "", ""))
        self.assertEqual(self.run_hook("invalid", "claude"), (0, "", ""))

    def test_the_muse_adapters_main_fails_closed_when_judging_a_file_call_raises(self):
        with mock.patch.object(muse_file, "decide", side_effect=RuntimeError("boom")):
            out = io.StringIO()
            code = muse_file.main(
                stdin=io.StringIO(json.dumps(self.file_payload("write_file", "/tmp/probe"))),
                stdout=out,
            )
            self.assertEqual(code, 0)
            self.assertIn("could not check this call", out.getvalue())

    def test_muse_format_fails_closed_when_the_adapter_itself_raises(self):
        with mock.patch.object(muse_file, "decide", side_effect=RuntimeError("boom")):
            code, out, _ = self.run_hook(self.file_payload("write_file", "/tmp/probe"), "muse")
            self.assertEqual(code, 0)
            self.assertIn("could not check this call", out)
            shell = {
                "tool_name": "bash",
                "tool_input": {"command": "true"},
                "cwd": self.home,
            }
            self.assertEqual(self.run_hook(shell, "muse"), (0, "", ""))

    def test_muse_format_still_judges_shell_calls(self):
        payload = {
            "tool_name": "bash",
            "tool_input": {"command": "ps aux"},
            "cwd": self.home,
        }
        code, out, _ = self.run_hook(payload, "muse")
        self.assertEqual(code, 0)
        self.assertIn("`ps`", json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"])


if __name__ == "__main__":
    unittest.main()
