"""The ``secret_key_match`` compliance check:  paired secret-store entries that must
stay one key.

Every reading in these tests is a fixture:  the reader seam is replaced with a table
of canned readings,  so no test touches the secret store,  a token or a network.  The
values behind the fixture digests are sentinels,  and one test proves neither a
sentinel nor its digest ever reaches a result.

    cd scripts && python3 -m unittest discover -s fleet_config/tests -t .
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import unittest
from datetime import datetime, timezone
from unittest import mock

from fleet_config import checks_compliance, contract
from fleet_config.checks import CheckContext
from fleet_config.checks_compliance import KeyHomeReading, check_secret_key_match
from fleet_config.types import (
    CheckSpec,
    CheckState,
    CheckType,
    Collector,
    ConfigKind,
    ExpectedState,
    ProofLevel,
    ReasonCode,
    Rule,
)

# Sentinel values.  They stand in for the key at each home,  and they must never
# appear in a result,  a reason or an envelope.
SIGNING_VALUE = "sentinel-signing-value-must-never-be-printed"
MATCHING_VALUE = SIGNING_VALUE
OTHER_VALUE = "sentinel-other-value-must-never-be-printed"

SIGNING_HOME = ("fleet-ops", "/wake", "WAKE_HMAC_KEY_MA")
LISTENER_HOMES = (
    ("fleet-ops", "/zulip", "MA_ROUTINE_KEY"),
    ("ai-fleet-coordinator", "/zulip", "MA_ROUTINE_KEY"),
)


def _present(value: str) -> KeyHomeReading:
    return KeyHomeReading("present", digest=hashlib.sha256(value.encode("utf-8")).hexdigest())


ABSENT = KeyHomeReading("absent")
UNREADABLE = KeyHomeReading("unreadable", reason_code=ReasonCode.ERROR)


def _rule(**overrides) -> Rule:
    fields = {
        "id": "compliance-operator-read-key-match",
        "kind": ConfigKind.COMPLIANCE,
        "platforms": (),
        "check": CheckSpec(CheckType.SECRET_KEY_MATCH, "fleet-ops:/wake", "WAKE_HMAC_KEY_MA"),
        "expected": ExpectedState(
            description="one key in three homes",
            names=tuple("%s:%s:%s" % home for home in LISTENER_HOMES),
        ),
        "proof_level": ProofLevel.L0,
        "owner_seat": "MA",
        "autofix_allowed": False,
        "seat": "",
        "collector": Collector.MAC,
        "ttl_seconds": 900,
        "scope": ("fleet",),
    }
    fields.update(overrides)
    return Rule(**fields)


def _run(readings, rule=None):
    """Run the check with the reader seam replaced by the readings table.

    The table keys are (project, folder, name);  a home the table does not name is an
    error in the test,  not a reading,  so a check that reads a home the rule did not
    declare fails loudly here.
    """

    def fake_read(ctx, home):
        key = (home.project, home.folder, home.name)
        if key not in readings:
            raise AssertionError("the check read a home the fixture did not declare: %r" % (key,))
        return readings[key]

    ctx = CheckContext(home="/tmp", now=datetime(2026, 12, 12, tzinfo=timezone.utc))
    with mock.patch.object(checks_compliance, "_read_key_home_now", fake_read):
        return check_secret_key_match(rule or _rule(), "fleet", ctx)


def _healthy_readings():
    return {
        SIGNING_HOME: _present(SIGNING_VALUE),
        LISTENER_HOMES[0]: _present(MATCHING_VALUE),
        LISTENER_HOMES[1]: ABSENT,
    }


class SecretKeyMatchTests(unittest.TestCase):
    def test_healthy_when_one_listener_copy_matches_the_signing_key(self) -> None:
        result = _run(_healthy_readings())
        self.assertIs(result.state, CheckState.PASS)
        self.assertIs(result.reason_code, ReasonCode.OK)
        self.assertEqual(result.observed.names, ("fleet-ops:/zulip",))
        self.assertTrue(result.observed.present)
        self.assertFalse(contract.is_failing(result))

    def test_healthy_with_the_copy_in_the_other_home(self) -> None:
        readings = _healthy_readings()
        readings[LISTENER_HOMES[0]] = ABSENT
        readings[LISTENER_HOMES[1]] = _present(MATCHING_VALUE)
        result = _run(readings)
        self.assertIs(result.state, CheckState.PASS)
        self.assertEqual(result.observed.names, ("ai-fleet-coordinator:/zulip",))

    def test_a_mismatched_listener_copy_is_drift(self) -> None:
        readings = _healthy_readings()
        readings[LISTENER_HOMES[0]] = _present(OTHER_VALUE)
        result = _run(readings)
        self.assertIs(result.state, CheckState.DRIFT)
        self.assertIs(result.reason_code, ReasonCode.DRIFT)
        self.assertIn("fleet-ops /zulip", result.reason)
        self.assertIn("does not match", result.reason)
        self.assertTrue(contract.is_failing(result))

    def test_a_listener_key_in_both_homes_is_drift_even_when_the_values_match(self) -> None:
        # The duplicate is itself the failure state:  the listener loads a key held
        # by two projects from neither,  so matching values do not save it.
        readings = _healthy_readings()
        readings[LISTENER_HOMES[1]] = _present(MATCHING_VALUE)
        result = _run(readings)
        self.assertIs(result.state, CheckState.DRIFT)
        self.assertIn("held in 2 secret-store homes", result.reason)
        self.assertEqual(
            result.observed.names,
            ("fleet-ops:/zulip", "ai-fleet-coordinator:/zulip"),
        )

    def test_a_listener_key_in_no_home_is_missing(self) -> None:
        readings = _healthy_readings()
        readings[LISTENER_HOMES[0]] = ABSENT
        result = _run(readings)
        self.assertIs(result.state, CheckState.MISSING)
        self.assertIs(result.reason_code, ReasonCode.MISSING)
        self.assertIn("none of its secret-store homes", result.reason)

    def test_a_missing_signing_key_is_missing(self) -> None:
        readings = _healthy_readings()
        readings[SIGNING_HOME] = ABSENT
        result = _run(readings)
        self.assertIs(result.state, CheckState.MISSING)
        self.assertIn("fleet-ops /wake", result.reason)
        self.assertFalse(result.observed.present)

    def test_an_unreadable_listener_home_is_a_failing_unknown_naming_the_home(self) -> None:
        readings = _healthy_readings()
        readings[LISTENER_HOMES[1]] = UNREADABLE
        result = _run(readings)
        self.assertIs(result.state, CheckState.UNKNOWN)
        self.assertIs(result.reason_code, ReasonCode.ERROR)
        self.assertIn("ai-fleet-coordinator /zulip", result.reason)
        self.assertTrue(contract.is_failing(result))

    def test_an_unreadable_signing_home_is_a_failing_unknown(self) -> None:
        readings = _healthy_readings()
        readings[SIGNING_HOME] = KeyHomeReading("unreadable", reason_code=ReasonCode.TIMEOUT)
        result = _run(readings)
        self.assertIs(result.state, CheckState.UNKNOWN)
        self.assertIs(result.reason_code, ReasonCode.TIMEOUT)
        self.assertIn("fleet-ops /wake", result.reason)
        self.assertTrue(contract.is_failing(result))

    def test_a_malformed_rule_is_unknown_and_never_a_pass(self) -> None:
        rule = _rule(check=CheckSpec(CheckType.SECRET_KEY_MATCH, "not-a-home", "WAKE_HMAC_KEY_MA"))
        result = _run(_healthy_readings(), rule)
        self.assertIs(result.state, CheckState.UNKNOWN)
        self.assertIs(result.reason_code, ReasonCode.UNPARSEABLE)

    def test_a_rule_with_no_listener_home_is_unknown(self) -> None:
        rule = _rule(expected=ExpectedState(description="x", names=()))
        result = _run(_healthy_readings(), rule)
        self.assertIs(result.state, CheckState.UNKNOWN)
        self.assertIs(result.reason_code, ReasonCode.UNPARSEABLE)

    def test_no_value_and_no_digest_reaches_a_result(self) -> None:
        for readings in (
            _healthy_readings(),
            {**_healthy_readings(), LISTENER_HOMES[0]: _present(OTHER_VALUE)},
        ):
            result = _run(readings)
            rendered = json.dumps(dataclasses.asdict(result), default=str)
            for secret in (SIGNING_VALUE, OTHER_VALUE):
                self.assertNotIn(secret, rendered)
                self.assertNotIn(hashlib.sha256(secret.encode("utf-8")).hexdigest(), rendered)
            self.assertNotIn(SIGNING_VALUE, result.reason)

    def test_the_verdict_is_deterministic_for_one_store_state(self) -> None:
        # Muster's drift alerts key on a cell turning red:  the same store state must
        # produce the same state,  reason code and reason on every run,  or a standing
        # drift would re-alert as if it were new.
        first = _run(_healthy_readings())
        second = _run(_healthy_readings())
        self.assertEqual(
            (first.state, first.reason_code, first.reason, first.observed),
            (second.state, second.reason_code, second.reason, second.observed),
        )
        drift = {**_healthy_readings(), LISTENER_HOMES[1]: _present(MATCHING_VALUE)}
        blocked = _run(drift)
        self.assertIs(blocked.state, CheckState.DRIFT)
        recovered = _run(_healthy_readings())
        self.assertIs(recovered.state, CheckState.PASS)

    def test_the_check_is_registered_for_the_compliance_family(self) -> None:
        from fleet_config import manifest as manifest_module

        self.assertIs(
            checks_compliance.CHECKS[CheckType.SECRET_KEY_MATCH],
            check_secret_key_match,
        )
        self.assertIn(
            CheckType.SECRET_KEY_MATCH,
            manifest_module.CHECK_TYPES_BY_KIND[ConfigKind.COMPLIANCE],
        )


class SeededKeyMatchRuleTests(unittest.TestCase):
    """The seeded rule and the manifest copy of it are the same rule."""

    def test_one_token_account_per_home(self) -> None:
        # The fleet's one-token-per-consumer contract grants a scoped token
        # exactly one project and one folder, so the three homes the seeded
        # rule reads must map to three distinct accounts: no home may ride on
        # a token granted for another home.
        accounts = checks_compliance.KEY_MATCH_TOKEN_ACCOUNTS
        homes = {
            ("fleet-ops", "/wake"),
            ("fleet-ops", "/zulip"),
            ("ai-fleet-coordinator", "/zulip"),
        }
        self.assertTrue(homes.issubset(set(accounts)))
        self.assertEqual(len({accounts[home] for home in homes}), 3)

    def test_the_seed_holds_the_rule_in_the_shape_the_check_parses(self) -> None:
        from fleet_config import seed_manifest

        rules = [
            r
            for r in seed_manifest._compliance_rules()
            if r["id"] == "compliance-operator-read-key-match"
        ]
        self.assertEqual(len(rules), 1)
        rule = rules[0]
        self.assertEqual(rule["check"]["type"], "secret_key_match")
        self.assertEqual(rule["check"]["target"], "fleet-ops:/wake")
        self.assertEqual(rule["check"]["detail"], "WAKE_HMAC_KEY_MA")
        self.assertEqual(
            rule["expected"]["names"],
            ["fleet-ops:/zulip:MA_ROUTINE_KEY", "ai-fleet-coordinator:/zulip:MA_ROUTINE_KEY"],
        )
        self.assertEqual(rule["ownerSeat"], "MA")
        self.assertFalse(rule["autofixAllowed"])
        self.assertTrue(rule["implemented"])


if __name__ == "__main__":
    unittest.main()
