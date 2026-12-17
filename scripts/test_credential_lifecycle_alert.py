"""Offline fixtures for lifecycle incident decisions and delivery receipts."""

import unittest
from dataclasses import replace

from credential_lifecycle_alert import Action, Health, Incident, Outcome, Phase, apply_result, plan


class LifecycleAlertTests(unittest.TestCase):
    def setUp(self):
        self.new = Incident("fixture-binding", "fixture-incident")
        self.binding = self.new.binding
        self.pending, self.alert = plan(self.new, self.binding, Health.EXPIRING, 100)
        self.alerted = apply_result(self.pending, self.alert, Outcome.CONFIRMED, 15)

    def test_unknown_and_unrelated_binding_neither_open_nor_recover(self):
        for state in (self.new, self.alerted):
            self.assertEqual(plan(state, self.binding, Health.UNKNOWN, 101), (state, None))
            self.assertEqual(plan(state, "other", Health.HEALTHY, 101), (state, None))
        self.assertEqual(plan(self.new, self.binding, Health.HEALTHY, 101), (self.new, None))

    def test_expiry_and_use_failure_open_alert_with_pending_intent(self):
        self.assertIs(self.pending.phase, Phase.ALERT_PENDING)
        self.assertIs(self.alert.action, Action.SEND_ALERT)
        _, failure = plan(self.new, self.binding, Health.FAILED, 100)
        self.assertEqual(failure, self.alert)
        self.assertEqual(self.alerted.alert_message_id, 15)
        self.assertIsNone(plan(self.alerted, self.binding, Health.FAILED, 101)[1])

    def test_timeout_or_crash_requires_reconciliation_before_any_new_send(self):
        uncertain = apply_result(self.pending, self.alert, Outcome.UNCERTAIN)
        self.assertEqual(uncertain, self.pending)
        for health in Health:
            resumed, action = plan(uncertain, self.binding, health, 101)
            self.assertEqual(resumed, self.pending)
            self.assertIs(action.action, Action.RECONCILE_ALERT)
        self.assertEqual(apply_result(resumed, action, Outcome.CONFIRMED, 15), self.alerted)

    def test_definite_no_send_can_retry_and_late_receipt_cannot_land_on_retry(self):
        unsent = apply_result(self.pending, self.alert, Outcome.NOT_SENT)
        self.assertIs(unsent.phase, Phase.NEW)
        pending, retry = plan(unsent, self.binding, Health.EXPIRING, 100)
        self.assertEqual(retry.attempt, self.alert.attempt + 1)
        self.assertEqual(apply_result(pending, self.alert, Outcome.CONFIRMED, 15), pending)
        self.assertEqual(apply_result(pending, retry, Outcome.CONFIRMED, 16).alert_message_id, 16)

    def test_wrong_binding_incident_and_missing_or_untyped_message_id_are_not_confirmation(self):
        for intent in (
            replace(self.alert, binding="other"),
            replace(self.alert, incident_id="other"),
        ):
            self.assertEqual(
                apply_result(self.pending, intent, Outcome.CONFIRMED, 15), self.pending
            )
        for invalid in (None, True, 0, -1, "15"):
            self.assertEqual(
                apply_result(self.pending, self.alert, Outcome.CONFIRMED, invalid), self.pending
            )

    def test_recovery_requires_newer_healthy_evidence_without_expiry_warning(self):
        alerted, _ = plan(self.alerted, self.binding, Health.EXPIRING, 105)
        for timestamp in (True, 100, 104, 105):
            self.assertEqual(
                plan(alerted, self.binding, Health.HEALTHY, timestamp), (alerted, None)
            )
        self.assertIsNone(plan(alerted, self.binding, Health.EXPIRING, 106)[1])
        pending, recovery = plan(alerted, self.binding, Health.HEALTHY, 106)
        self.assertIs(pending.phase, Phase.RECOVERY_PENDING)
        self.assertIs(recovery.action, Action.SEND_RECOVERY)

    def test_uncertain_recovery_reconciles_and_distinct_receipt_closes_only_this_incident(self):
        pending, recovery = plan(self.alerted, self.binding, Health.HEALTHY, 101)
        self.assertEqual(apply_result(pending, recovery, Outcome.CONFIRMED, 15), pending)
        pending = apply_result(pending, recovery, Outcome.UNCERTAIN)
        _, reconcile = plan(pending, self.binding, Health.UNKNOWN, 102)
        self.assertIs(reconcile.action, Action.RECONCILE_RECOVERY)
        closed = apply_result(pending, reconcile, Outcome.CONFIRMED, 16)
        self.assertIs(closed.phase, Phase.CLOSED)
        self.assertEqual((closed.alert_message_id, closed.recovery_message_id), (15, 16))
        self.assertIsNone(plan(closed, self.binding, Health.FAILED, 103)[1])
        next_incident = Incident(self.binding, "next-incident")
        self.assertIs(
            plan(next_incident, self.binding, Health.FAILED, 103)[1].action, Action.SEND_ALERT
        )

    def test_definite_recovery_refusal_leaves_alert_open_and_rechecks_evidence(self):
        pending, recovery = plan(self.alerted, self.binding, Health.HEALTHY, 101)
        alerted = apply_result(pending, recovery, Outcome.NOT_SENT)
        self.assertIs(alerted.phase, Phase.ALERTED)
        self.assertEqual(alerted.alert_message_id, 15)
        self.assertIsNone(plan(alerted, self.binding, Health.UNKNOWN, 102)[1])
        self.assertIs(
            plan(alerted, self.binding, Health.HEALTHY, 102)[1].action, Action.SEND_RECOVERY
        )


if __name__ == "__main__":
    unittest.main()
