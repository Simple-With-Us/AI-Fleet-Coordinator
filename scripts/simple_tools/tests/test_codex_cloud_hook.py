"""Unit tests for scripts/codex-cloud-hook.py."""

from __future__ import annotations

import importlib.util
import io
import json
import unittest
from pathlib import Path

HOOK_PATH = Path(__file__).resolve().parents[2] / "codex-cloud-hook.py"
SPEC = importlib.util.spec_from_file_location("codex_cloud_hook", HOOK_PATH)
assert SPEC and SPEC.loader
HOOK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HOOK)


class CodexCloudHookTests(unittest.TestCase):
    def test_disabled_outside_cloud(self) -> None:
        out = io.StringIO()
        rc = HOOK.main(io.StringIO('{"hook_event_name":"SessionStart"}'), out, {})
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), "")

    def test_session_start_emits_onboarding_context_in_cloud(self) -> None:
        out = io.StringIO()
        rc = HOOK.main(
            io.StringIO('{"hook_event_name":"SessionStart"}'),
            out,
            {"CODEX_CLOUD": "true"},
        )
        self.assertEqual(rc, 0)
        data = json.loads(out.getvalue())
        ctx = data["hookSpecificOutput"]["additionalContext"]
        self.assertIn("letter_request", ctx)
        self.assertIn("recall_search", ctx)
        self.assertIn("Work-In-Progress", ctx)
        self.assertIn("@kody start-review", ctx)

    def test_stop_emits_closeout_checklist_with_opt_in_flag(self) -> None:
        out = io.StringIO()
        rc = HOOK.main(
            io.StringIO('{"hook_event_name":"Stop"}'),
            out,
            {"FLEET_CLOUD_HOOKS": "1"},
        )
        self.assertEqual(rc, 0)
        data = json.loads(out.getvalue())
        ctx = data["hookSpecificOutput"]["additionalContext"]
        self.assertIn("notes_create", ctx)
        self.assertIn("recall_contribute", ctx)
        self.assertIn("Linear", ctx)
        self.assertIn("Zulip", ctx)


if __name__ == "__main__":
    unittest.main()
