#!/usr/bin/env python3
"""Exercise the actual principal guard without external writes."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_auto_merge_reusable import step_script


class PrincipalGuard(unittest.TestCase):
    def run_guard(self, expected, actual, fail=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gh = root / "gh"
            gh.write_text(
                '#!/bin/sh\n[ "$FAKE_FAIL" = 1 ] && exit 1\nprintf "%s\\n" "$FAKE_ACTOR"\n'
            )
            gh.chmod(0o755)
            env = dict(
                os.environ,
                PATH=f"{root}:{os.environ['PATH']}",
                EXPECTED_MERGE_ACTOR=expected,
                FAKE_ACTOR=actual,
                FAKE_FAIL="1" if fail else "0",
            )
            return subprocess.run(
                ["bash", "-c", step_script("Require the configured bot principal before arming")],
                env=env,
                capture_output=True,
                text=True,
            )

    def test_exact_bot(self):
        self.assertEqual(self.run_guard("swu-wise[bot]", "swu-wise[bot]").returncode, 0)

    def test_personal_expected(self):
        self.assertNotEqual(self.run_guard("jaywedgeworth22", "jaywedgeworth22").returncode, 0)

    def test_personal_actual(self):
        self.assertNotEqual(self.run_guard("swu-wise[bot]", "jaywedgeworth22").returncode, 0)

    def test_wrong_bot(self):
        self.assertNotEqual(self.run_guard("swu-wise[bot]", "swu-echo[bot]").returncode, 0)

    def test_missing_expected(self):
        self.assertNotEqual(self.run_guard("", "swu-wise[bot]").returncode, 0)

    def test_missing_actual(self):
        self.assertNotEqual(self.run_guard("swu-wise[bot]", "").returncode, 0)

    def test_unverifiable(self):
        self.assertNotEqual(self.run_guard("swu-wise[bot]", "swu-wise[bot]", True).returncode, 0)


class DisarmPrincipal(unittest.TestCase):
    def run_disarm(
        self,
        actor="github-actions[bot]",
        mode="ok",
        expected_merge_actor="",
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gh = root / "gh"
            gh.write_text("""#!/bin/bash
printf '%s\\n' "$*" >> "$CALLS"
case "$*" in
  *"/dismissals"*)
    cat >/dev/null
    [ "$MODE" = dismiss_fails ] && exit 1
    [ "$MODE" = dismiss_raced ] && exit 1
    exit 0 ;;
  *"/reviews/42"*)
    [ "$MODE" = dismiss_raced ] && { echo DISMISSED; exit 0; }
    echo APPROVED; exit 0 ;;
  *"/reviews?per_page=100"*)
    [ "$MODE" = reviews_read_fails ] && exit 1
    if [ "$MODE" = has_bot_approval ] || [ "$MODE" = dismiss_fails ] || [ "$MODE" = dismiss_raced ]; then
      printf '%s\\n' '{"id":42,"state":"APPROVED","login":"swu-merge-automation[bot]"}'
      printf '%s\\n' '{"id":7,"state":"COMMENTED","login":"kody-ai[bot]"}'
    else
      printf '%s\\n' '{"id":7,"state":"COMMENTED","login":"kody-ai[bot]"}'
    fi
    exit 0 ;;
  api*) [ "$MODE" = api_failure ] && exit 1; printf '%s\\n' "$ACTOR" ;;
  'pr view'*)
    if [ "$MODE" = off ] || [ -f "$DONE" ]; then echo off
    elif [ "$MODE" = unreadable ]; then exit 1
    else echo armed; fi ;;
  'pr merge'*)
    [ "$MODE" = denied ] && exit 1
    [ "$MODE" = unreadable ] && exit 1
    touch "$DONE"
    [ "$MODE" = response_lost ] && exit 1
    exit 0 ;;
  *) exit 1 ;;
esac
""")
            gh.chmod(0o755)
            env = dict(
                os.environ,
                PATH=f"{root}:{os.environ['PATH']}",
                ACTOR=actor,
                MODE=mode,
                CALLS=str(root / "calls"),
                DONE=str(root / "done"),
                GH_TOKEN="repository-token",
                REPO="Simple-With-Us/Example",
                PR_NUMBER="1",
                PR_URL="https://github.com/Simple-With-Us/Example/pull/1",
                EXPECTED_MERGE_ACTOR=expected_merge_actor,
                REASON="hold",
            )
            result = subprocess.run(
                [
                    "bash",
                    "-c",
                    step_script(
                        "Disable any armed auto-merge (inline port of disable-pr-automerge.sh)"
                    ),
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            return result.returncode, (root / "calls").read_text()

    def test_repository_bot_disarms_and_verifies(self):
        code, calls = self.run_disarm()
        self.assertEqual(code, 0)
        self.assertIn("pr merge --disable-auto", calls)
        self.assertEqual(calls.count("pr view"), 2)

    def test_personal_and_other_bot_never_write(self):
        for actor in ["jaywedgeworth22", "swu-wise[bot]", ""]:
            code, calls = self.run_disarm(actor)
            self.assertNotEqual(code, 0)
            self.assertNotIn("pr merge", calls)
            self.assertNotIn("pr view", calls)

    def test_unverified_never_writes(self):
        code, calls = self.run_disarm(mode="api_failure")
        self.assertNotEqual(code, 0)
        self.assertNotIn("pr merge", calls)

    def test_already_off_never_writes(self):
        code, calls = self.run_disarm(mode="off")
        self.assertEqual(code, 0)
        self.assertNotIn("pr merge", calls)

    def test_denied_and_unreadable_fail(self):
        for mode in ["denied", "unreadable"]:
            code, _ = self.run_disarm(mode=mode)
            self.assertNotEqual(code, 0)

    def test_lost_response_readback(self):
        self.assertEqual(self.run_disarm(mode="response_lost")[0], 0)

    def test_dismisses_stale_merge_bot_approval_on_disarm(self):
        code, calls = self.run_disarm(
            mode="has_bot_approval",
            expected_merge_actor="swu-merge-automation[bot]",
        )
        self.assertEqual(code, 0, calls)
        self.assertIn("reviews/42/dismissals", calls)

    def test_dismissal_race_accepts_already_dismissed_readback(self):
        code, calls = self.run_disarm(
            mode="dismiss_raced",
            expected_merge_actor="swu-merge-automation[bot]",
        )
        self.assertEqual(code, 0, calls)
        self.assertIn("reviews/42/dismissals", calls)

    def test_dismissal_failure_or_personal_merge_actor_fails_closed(self):
        for mode, expected_actor in (
            ("dismiss_fails", "swu-merge-automation[bot]"),
            ("reviews_read_fails", "swu-merge-automation[bot]"),
            ("off", "jaywedgeworth22"),
        ):
            with self.subTest(mode=mode, expected_actor=expected_actor):
                code, _calls = self.run_disarm(
                    mode=mode,
                    expected_merge_actor=expected_actor,
                )
                self.assertNotEqual(code, 0)


class RelayWorkflowContainment(unittest.TestCase):
    def test_relay_does_not_publish_secret(self):
        source = (
            Path(__file__).resolve().parents[1] / ".github/workflows/auto-merge-reusable.yml"
        ).read_text()
        self.assertNotIn("WISE_MERGE_TOKEN", source)
        self.assertNotIn("--github-env", source)
        self.assertIn("python3 - -- bash", source)
        self.assertIn("GH_TOKEN: ${{ github.token }}", source)


if __name__ == "__main__":
    unittest.main()
