#!/usr/bin/env python3
"""Regression test: no autofix route may reach claude-code-action without a key.

anthropics/claude-code-action v1 (4411a9e9) validates its environment before
model execution and requires ANTHROPIC_API_KEY, CLAUDE_CODE_OAUTH_TOKEN, or
workload identity federation.  AFC run 47131832633 (PR #2843) died on that
check: the Meta and OpenRouter routes deliberately empty ANTHROPIC_API_KEY and
authenticate with ANTHROPIC_AUTH_TOKEN + ANTHROPIC_BASE_URL, which the action
rejects.  Both reusable autofix workflows therefore run the
@anthropic-ai/claude-code CLI directly, the wiring pr-autofix-reusable.yml
proves on every route.  This test fails if the action returns to either
workflow, or if the CLI contract the downstream steps read (stream-json into
$RUNNER_TEMP/claude-execution-output.json) regresses.
"""

from __future__ import annotations

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

REUSABLES = (
    ".github/workflows/claude-code-autofix-reusable.yml",
    ".github/workflows/codex-autofix-reusable.yml",
)


class AutofixCliRouteTest(unittest.TestCase):
    def read(self, path):
        with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
            return fh.read()

    def test_no_claude_code_action(self):
        for path in REUSABLES:
            text = self.read(path)
            self.assertNotIn(
                "anthropics/claude-code-action",
                text,
                f"{path} routes to anthropics/claude-code-action, which rejects "
                "ANTHROPIC_AUTH_TOKEN + ANTHROPIC_BASE_URL and fails every "
                "non-MiniMax route with an empty anthropic_api_key (run 47131832633)",
            )

    def test_cli_installed_and_invoked(self):
        for path in REUSABLES:
            text = self.read(path)
            self.assertIn('npm install -g "@anthropic-ai/claude-code@', text, path)
            self.assertIn("claude --print", text, path)
            self.assertIn("--output-format stream-json", text, path)

    def test_args_parsed_without_eval(self):
        for path in REUSABLES:
            text = self.read(path)
            self.assertNotIn('eval "set --', text, path)
            self.assertIn("mapfile -t ARGS", text, path)

    def test_git_identity_and_token_for_agent_commits(self):
        for path in REUSABLES:
            text = self.read(path)
            self.assertIn("GH_TOKEN: ${{ github.token }}", text, path)
            self.assertIn('git config user.name "github-actions[bot]"', text, path)

    def test_execution_output_where_the_usage_step_reads_it(self):
        for path in REUSABLES:
            text = self.read(path)
            self.assertIn("$RUNNER_TEMP/claude-execution-output.json", text, path)

    def test_anthropic_api_key_only_on_the_minimax_route(self):
        for path in REUSABLES:
            for line in self.read(path).splitlines():
                if line.strip().startswith("ANTHROPIC_API_KEY:"):
                    self.assertIn(
                        "anthropic_api_key_mode == 'minimax'",
                        line,
                        f"{path} sets ANTHROPIC_API_KEY outside the MiniMax "
                        f"conditional: {line.strip()}",
                    )


if __name__ == "__main__":
    unittest.main()
