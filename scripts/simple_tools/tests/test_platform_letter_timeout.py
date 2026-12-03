"""`registry_call_timeout` (AFC-816):  the letter hook's per-call registry timeout is derived from the
platform's own hook budget, in the shared library, so no platform answers differently from the others.

The budget a row carries is the tightest of the timeouts its installer writes (`tightest_budget` of the
adapter's HOOK_TIMEOUTS), the chain it must fit is REGISTER_CALLS, and the derived timeout is floored at
API_TIMEOUT_FLOOR and capped at API_TIMEOUT_CAP.  A row that declares its own deadline keeps it, and a row
with no budget of its own keeps the shared timeout, so the default path is unchanged."""

from __future__ import annotations

import unittest

from simple_tools import platform_letter as PL


def make_spec(**over) -> PL.PlatformSpec:
    base = dict(
        platform="codex",
        seat="CODEX",
        source="codex-letter-hook",
        display="Codex",
        title_in_output=True,
    )
    base.update(over)
    return PL.PlatformSpec(**base)


class TightestBudget(unittest.TestCase):
    def test_tightest_of_the_installed_timeouts(self):
        self.assertEqual(PL.tightest_budget({"SessionStart": 20, "UserPromptSubmit": 15}), 15)
        self.assertEqual(PL.tightest_budget({"SessionStart": 10, "Stop": 10}), 10)

    def test_no_timeouts_is_no_budget(self):
        self.assertEqual(PL.tightest_budget({}), 0)


class RegistryCallTimeout(unittest.TestCase):
    def test_derived_from_the_budget_over_the_longest_chain(self):
        # A 10 second budget (MiniMax Code's runtime cap) over a chain of three calls.
        self.assertEqual(PL.registry_call_timeout(make_spec(hook_budget=10)), 10 // PL.REGISTER_CALLS)
        self.assertEqual(PL.registry_call_timeout(make_spec(hook_budget=8)), 2)
        self.assertEqual(PL.registry_call_timeout(make_spec(hook_budget=9)), 3)

    def test_floor_for_tiny_budgets(self):
        # A budget too small to share still gives each call the floor, never zero.
        self.assertEqual(PL.registry_call_timeout(make_spec(hook_budget=2)), PL.API_TIMEOUT_FLOOR)
        self.assertEqual(PL.registry_call_timeout(make_spec(hook_budget=1)), PL.API_TIMEOUT_FLOOR)
        self.assertEqual(PL.API_TIMEOUT_FLOOR, 1)

    def test_cap_for_generous_budgets(self):
        # Derivation only ever shortens a call:  a generous budget keeps the shared timeout.
        self.assertEqual(PL.registry_call_timeout(make_spec(hook_budget=60)), PL.API_TIMEOUT_CAP)
        self.assertEqual(PL.API_TIMEOUT_CAP, PL._API_TIMEOUT)

    def test_default_path_unchanged_when_no_budget_is_known(self):
        self.assertEqual(PL.registry_call_timeout(make_spec()), PL._API_TIMEOUT)
        self.assertEqual(PL.registry_call_timeout(make_spec(hook_budget=0)), PL._API_TIMEOUT)

    def test_shared_budget_rows_derive_the_shared_timeout(self):
        # Every current row but MiniMax installs 15 second tightest budgets, whose derivation
        # (15 // 3, capped) is the shared timeout itself.
        self.assertEqual(
            PL.registry_call_timeout(make_spec(hook_budget=PL.SHARED_HOOK_BUDGET)), PL._API_TIMEOUT
        )

    def test_a_declared_deadline_wins(self):
        self.assertEqual(
            PL.registry_call_timeout(make_spec(hook_budget=10, call_timeout=2)), 2
        )

    def test_walk_allowance_reserves_the_derived_chain(self):
        # The ancestor walk may spend what the budget leaves after the chat's own chain.
        self.assertEqual(PL.walk_allowance(make_spec(hook_budget=10)), 10 - 3 * 3)
        self.assertEqual(PL.walk_allowance(make_spec(hook_budget=8)), 8 - 3 * 2)
        self.assertEqual(PL.walk_allowance(make_spec()), PL.SHARED_HOOK_BUDGET - 3 * PL._API_TIMEOUT)


if __name__ == "__main__":
    unittest.main()
