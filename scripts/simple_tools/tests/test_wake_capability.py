from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest

from simple_tools import chat_nudges as CN
from simple_tools import operator_registry as OR


def _session_id(seed: str = "a") -> str:
    # Passes the fleet's own session id checker (letters, digits, . _ : -).
    return "sess-" + seed * 8


# The seat each platform's chats register under, by namespace:  the registry refuses a platform
# under another seat (AFC-772).
SEATS = {
    "claude": "CLAUDE",
    "codex": "CODEX",
    "cursor": "CURSOR",
    "zcode": "ZC",
    "muse": "MC",
    "minimax": "MM",
    "antigravity": "AG",
    "opencode": "OPENCODE",
    "grok-leader": "GROK",
    "kimi": "KIMI",
}


class WakeCapabilityTableTest(unittest.TestCase):
    def test_nudge_transports_follow_the_transport_table_not_the_wake_table(self) -> None:
        # The nudge gate must name the platforms chat_transport.adapter() can
        # dispatch, never the wake table:  a platform can ship a wake route
        # (a wake_service.BUILDERS seat) without a nudge transport.
        self.assertEqual(CN.SUPPORTED_PLATFORMS, {"grok-leader", "codex", "cursor-cloud"})
        self.assertLessEqual(CN.SUPPORTED_PLATFORMS, set(OR.implemented_wake_platforms()))

    def test_shipped_wake_routes_are_supported(self) -> None:
        # The wake router's seats (wake_service.BUILDERS) plus the Cursor Cloud
        # follow-up route.  A platform a route serves must never read NONE here:
        # registration stamps the derived value and no later derivation rewrites it.
        for platform in (
            "grok-leader",
            "cursor-cloud",
            "codex",
            "claude",
            "muse",
            "minimax",
            "antigravity",
            "opencode",
            "zcode",
        ):
            self.assertEqual(
                OR.wake_capability_for_platform(platform), OR.WAKE_SUPPORTED, platform
            )

    def test_assessed_platforms_without_adapters_are_none_not_unknown(self) -> None:
        for platform in (
            "cursor-local",
            "fx",
            "chatgpt",
        ):
            self.assertEqual(OR.wake_capability_for_platform(platform), OR.WAKE_NONE, platform)

    def test_chatgpt_none_means_no_adapter_here_not_no_wake(self) -> None:
        # The owner-asked parity record:  JET wakes by his own hosted route,
        # outside this tree, so he never enters this tree's delivery adapters.
        self.assertNotIn("chatgpt", OR.implemented_wake_platforms())

    def test_unlisted_platform_is_unknown_never_none(self) -> None:
        for platform in ("kimi", "amp", "clutch", "grok-web", ""):
            self.assertEqual(OR.wake_capability_for_platform(platform), OR.WAKE_UNKNOWN, platform)
        self.assertEqual(OR.wake_capability_for_platform(None), OR.WAKE_UNKNOWN)

    def test_lookup_trims_and_folds_case(self) -> None:
        self.assertEqual(OR.wake_capability_for_platform(" Grok-Leader "), OR.WAKE_SUPPORTED)


class RegisterDerivationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "registry.db")

    def _register(self, platform: str, **kwargs) -> dict:
        args = dict(
            platform=platform,
            verified_host="mac",
            profile_scope="default",
            native_session_id=_session_id(platform.replace("-", "x")),
            # A platform the seat table does not name registers under any seat.
            seat=SEATS.get(OR.normalize_platform(platform), "ZC"),
            source="test",
            issuer=OR.ISSUER_OPERATOR,
        )
        args.update(kwargs)
        return OR.register_session(self.db, **args)

    def _force_stored(self, platform: str, value: str) -> None:
        # Simulate a row written before the derivation existed.
        row = self._stored(platform)
        with sqlite3.connect(self.db) as conn:
            conn.execute(
                "UPDATE sessions SET wake_capability = ? WHERE record_id = ?",
                (value, row["record_id"]),
            )

    def _stored(self, platform: str) -> dict:
        registry = OR.SessionRegistry(self.db)
        try:
            row = registry._get_by_identity(
                OR.normalize_platform(platform),
                "mac",
                "default",
                _session_id(platform.replace("-", "x")),
            )
        finally:
            registry.close_db()
        assert row is not None
        return row

    def test_default_claim_derives_support_for_transport_platform(self) -> None:
        out = self._register("codex")
        self.assertEqual(out["outcome"], "registered")
        self.assertEqual(self._stored("codex")["wake_capability"], OR.WAKE_SUPPORTED)

    def test_default_claim_derives_support_for_router_seat_platform(self) -> None:
        self._register("claude")
        self.assertEqual(self._stored("claude")["wake_capability"], OR.WAKE_SUPPORTED)

    def test_default_claim_derives_none_for_assessed_platform(self) -> None:
        self._register("cursor-local")
        self.assertEqual(self._stored("cursor-local")["wake_capability"], OR.WAKE_NONE)

    def test_default_claim_stays_unknown_for_unlisted_platform(self) -> None:
        self._register("kimi")
        self.assertEqual(self._stored("kimi")["wake_capability"], OR.WAKE_UNKNOWN)

    def test_explicit_caller_claim_wins_over_derivation(self) -> None:
        self._register("codex", wake_capability="live-verified")
        self.assertEqual(self._stored("codex")["wake_capability"], "live-verified")

    def test_resume_refreshes_only_the_unknown_sentinel(self) -> None:
        # A row written before the table existed (or by a caller with no claim)
        # takes the derived value when its own session next registers.
        self._register("cursor-local")
        self._force_stored("cursor-local", "unknown")
        out = self._register("cursor-local")
        self.assertEqual(out["outcome"], "resumed")
        self.assertEqual(self._stored("cursor-local")["wake_capability"], OR.WAKE_NONE)

    def test_resume_never_overrides_an_explicit_stored_claim(self) -> None:
        self._register("codex", wake_capability="live-verified")
        self._register("codex")
        self.assertEqual(self._stored("codex")["wake_capability"], "live-verified")

    def test_resume_of_closed_row_keeps_its_history(self) -> None:
        self._register("cursor-local")
        self._force_stored("cursor-local", "unknown")
        row = self._stored("cursor-local")
        registry = OR.SessionRegistry(self.db)
        try:
            registry.close(row["record_id"], actor="test", source="test", reason="done")
        finally:
            registry.close_db()
        out = self._register("cursor-local")
        self.assertEqual(out["outcome"], "resumed_closed")
        self.assertEqual(self._stored("cursor-local")["wake_capability"], OR.WAKE_UNKNOWN)


    def test_derived_claim_survives_a_later_explicit_claim(self) -> None:
        # Stored claims are immutable: a later registration carrying its own
        # claim does not rewrite the row's original claim or provenance.
        self._register("cursor-local")
        self.assertEqual(self._stored("cursor-local")["wake_capability"], OR.WAKE_NONE)
        out = self._register("cursor-local", wake_capability="unavailable")
        self.assertEqual(out["outcome"], "resumed")
        self.assertEqual(self._stored("cursor-local")["wake_capability"], OR.WAKE_NONE)

    def test_derived_claim_survives_a_later_live_verified_claim(self) -> None:
        self._register("codex")
        self.assertEqual(self._stored("codex")["wake_capability"], OR.WAKE_SUPPORTED)
        self._register("codex", wake_capability="live-verified")
        self.assertEqual(self._stored("codex")["wake_capability"], OR.WAKE_SUPPORTED)

    def test_derivation_uses_adapter_platform_before_namespace_folding(self) -> None:
        # cursor-local folds to the cursor letter namespace, but a local-only chat
        # must not inherit cursor-cloud's delivery claim.
        self._register("cursor-local")
        row = self._stored("cursor-local")
        self.assertEqual(row["platform"], "cursor")
        self.assertEqual(row["wake_capability"], OR.WAKE_NONE)
        self._register("cursor-cloud")
        row = self._stored("cursor-cloud")
        self.assertEqual(row["platform"], "cursor")
        self.assertEqual(row["wake_capability"], OR.WAKE_SUPPORTED)


class SentinelNormalizationTest(unittest.TestCase):
    """Kody #1348: the no-claim sentinel is case/whitespace-insensitive."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "registry.db")

    def _register(self, platform: str, **kwargs) -> dict:
        args = dict(
            platform=platform,
            verified_host="mac",
            profile_scope="default",
            native_session_id=_session_id(platform.replace("-", "x")),
            # A platform the seat table does not name registers under any seat.
            seat=SEATS.get(OR.normalize_platform(platform), "ZC"),
            source="test",
            issuer=OR.ISSUER_OPERATOR,
        )
        args.update(kwargs)
        return OR.register_session(self.db, **args)

    def _force_stored(self, platform: str, value: str) -> None:
        row = self._stored(platform)
        with sqlite3.connect(self.db) as conn:
            conn.execute(
                "UPDATE sessions SET wake_capability = ? WHERE record_id = ?",
                (value, row["record_id"]),
            )

    def _stored(self, platform: str) -> dict:
        registry = OR.SessionRegistry(self.db)
        try:
            row = registry._get_by_identity(
                OR.normalize_platform(platform),
                "mac",
                "default",
                _session_id(platform.replace("-", "x")),
            )
        finally:
            registry.close_db()
        assert row is not None
        return row

    def test_stored_uppercase_sentinel_takes_the_resume_update(self) -> None:
        self._register("cursor-local")
        self._force_stored("cursor-local", "UNKNOWN")
        out = self._register("cursor-local")
        self.assertEqual(out["outcome"], "resumed")
        self.assertEqual(self._stored("cursor-local")["wake_capability"], OR.WAKE_NONE)

    def test_stored_padded_sentinel_takes_the_resume_update(self) -> None:
        self._register("cursor-local")
        self._force_stored("cursor-local", " unknown ")
        self._register("cursor-local")
        self.assertEqual(self._stored("cursor-local")["wake_capability"], OR.WAKE_NONE)

    def test_case_variant_of_a_real_value_is_a_stored_claim(self) -> None:
        self._register("claude")
        self._force_stored("claude", "None")
        self._register("claude")
        self.assertEqual(self._stored("claude")["wake_capability"], "None")

    def test_unknownish_incoming_claim_is_never_stored(self) -> None:
        self._register("kimi")
        self._force_stored("kimi", "unknown")
        self._register("kimi", wake_capability="UNKNOWN")
        self.assertEqual(self._stored("kimi")["wake_capability"], OR.WAKE_UNKNOWN)

    def test_unknownish_incoming_never_overwrites_a_real_claim(self) -> None:
        self._register("codex", wake_capability="live-verified")
        self._register("codex", wake_capability=" unknown ")
        self.assertEqual(self._stored("codex")["wake_capability"], "live-verified")


class StaleWakeClaimsCorrectionTest(unittest.TestCase):
    """SessionRegistry.correct_stale_wake_claims:  the one-time correction for
    rows the stale support table stamped NONE (or left "unknown") on platforms
    the tree's wake routes serve.  A stored "none" is never rewritten by a
    later derivation, so the table fix alone never reaches those rows."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "registry.db")

    def _register(self, platform: str, **kwargs) -> dict:
        args = dict(
            platform=platform,
            verified_host="mac",
            profile_scope="default",
            native_session_id=_session_id(platform.replace("-", "x")),
            seat=SEATS.get(OR.normalize_platform(platform), "ZC"),
            source="test",
            issuer=OR.ISSUER_OPERATOR,
        )
        args.update(kwargs)
        return OR.register_session(self.db, **args)

    def _force_stored(self, platform: str, value: str) -> None:
        row = self._stored(platform)
        with sqlite3.connect(self.db) as conn:
            conn.execute(
                "UPDATE sessions SET wake_capability = ? WHERE record_id = ?",
                (value, row["record_id"]),
            )

    def _stored(self, platform: str) -> dict:
        registry = OR.SessionRegistry(self.db)
        try:
            row = registry._get_by_identity(
                OR.normalize_platform(platform),
                "mac",
                "default",
                _session_id(platform.replace("-", "x")),
            )
        finally:
            registry.close_db()
        assert row is not None
        return row

    def _correct(self) -> dict:
        registry = OR.SessionRegistry(self.db)
        try:
            return registry.correct_stale_wake_claims(actor="test", source="test")
        finally:
            registry.close_db()

    def _events(self, platform: str) -> list[tuple]:
        row = self._stored(platform)
        with sqlite3.connect(self.db) as conn:
            return conn.execute(
                "SELECT event, outcome, details FROM events"
                " WHERE session_record_id = ? ORDER BY recorded_at",
                (row["record_id"],),
            ).fetchall()

    def test_open_none_row_on_a_served_platform_is_corrected(self) -> None:
        self._register("claude")
        self._force_stored("claude", "none")
        out = self._correct()
        self.assertEqual(out["corrected"], 1)
        self.assertEqual(out["by_platform"], {"claude": 1})
        self.assertEqual(out["skipped_closed"], 0)
        self.assertEqual(self._stored("claude")["wake_capability"], OR.WAKE_SUPPORTED)
        kinds = [(event, outcome) for event, outcome, _ in self._events("claude")]
        self.assertIn(("wake_capability_corrected", "corrected"), kinds)
        details = [d for _, _, d in self._events("claude") if d]
        self.assertTrue(any("none to code-supported" in d for d in details), details)

    def test_open_unknown_row_on_a_served_platform_is_corrected(self) -> None:
        self._register("muse")
        self._force_stored("muse", "unknown")
        out = self._correct()
        self.assertEqual(out["corrected"], 1)
        self.assertEqual(out["by_platform"], {"muse": 1})
        self.assertEqual(self._stored("muse")["wake_capability"], OR.WAKE_SUPPORTED)

    def test_an_explicit_claim_is_never_touched(self) -> None:
        self._register("codex", wake_capability="live-verified")
        out = self._correct()
        self.assertEqual(out["corrected"], 0)
        self.assertEqual(self._stored("codex")["wake_capability"], "live-verified")

    def test_a_closed_row_keeps_its_history(self) -> None:
        self._register("claude")
        self._force_stored("claude", "none")
        row = self._stored("claude")
        registry = OR.SessionRegistry(self.db)
        try:
            registry.close(row["record_id"], actor="test", source="test", reason="done")
        finally:
            registry.close_db()
        out = self._correct()
        self.assertEqual(out["corrected"], 0)
        self.assertEqual(out["skipped_closed"], 1)
        self.assertEqual(self._stored("claude")["wake_capability"], "none")

    def test_an_ambiguous_namespace_row_is_skipped(self) -> None:
        # A stored "cursor" row does not record whether cursor-cloud or
        # cursor-local registered it, so the correction leaves it for its own
        # session's next registration to settle.
        self._register("cursor-cloud")
        self._force_stored("cursor-cloud", "none")
        out = self._correct()
        self.assertEqual(out["corrected"], 0)
        self.assertEqual(self._stored("cursor-cloud")["wake_capability"], "none")

    def test_a_platform_without_a_route_keeps_none(self) -> None:
        self._register("cursor-local")
        out = self._correct()
        self.assertEqual(out["corrected"], 0)
        self.assertEqual(self._stored("cursor-local")["wake_capability"], OR.WAKE_NONE)


if __name__ == "__main__":
    unittest.main()
