"""Offline dispatcher fixtures; no live adapter exists."""

import unittest
from contextlib import contextmanager
from unittest.mock import Mock

from credential_lifecycle_alert import Action, Health, Outcome, Phase
from credential_lifecycle_dispatch import Result, dispatch


class FixtureStore:
    def __init__(self):
        self.state = {}
        self.locked = None
        self.fail_save = False

    @contextmanager
    def lock(self, binding):
        assert self.locked is None
        self.locked = binding
        try:
            yield
        finally:
            self.locked = None

    def load(self, binding):
        assert binding == self.locked
        return self.state.get(binding)

    def save(self, incident):
        assert incident.binding == self.locked
        if self.fail_save:
            raise OSError("fixture commit refused")
        self.state[incident.binding] = incident


class LifecycleDispatchTests(unittest.TestCase):
    def setUp(self):
        self.store = FixtureStore()
        self.transport = Mock()
        self.create = Mock(side_effect=["incident-1", "incident-2"])

    def dispatch(self, health, observed_at=100, binding="fixture"):
        return dispatch(binding, health, observed_at, self.store, self.transport, self.create)

    def accept(self, intent):
        self.assertEqual(self.store.locked, intent.binding)
        pending = self.store.load(intent.binding)
        self.assertEqual(pending.attempt, intent.attempt)
        self.assertEqual(pending.incident_id, intent.incident_id)
        recovery = intent.action in (Action.SEND_RECOVERY, Action.RECONCILE_RECOVERY)
        phase = Phase.RECOVERY_PENDING if recovery else Phase.ALERT_PENDING
        self.assertIs(pending.phase, phase)
        return Result(intent, Outcome.CONFIRMED, 102 if recovery else 101)

    def test_unknown_or_healthy_without_alert_has_no_side_effect(self):
        for health in (Health.UNKNOWN, Health.HEALTHY):
            self.assertIsNone(self.dispatch(health))
        self.assertEqual(self.store.state, {})
        self.assertEqual(self.transport.mock_calls, [])
        self.create.assert_not_called()

    def test_refusal_to_save_pending_prevents_transport_call(self):
        self.store.fail_save = True
        with self.assertRaises(OSError):
            self.dispatch(Health.EXPIRING)
        self.assertEqual(self.transport.mock_calls, [])
        self.assertEqual(self.store.state, {})

    def test_confirmed_readback_is_persisted_and_suppresses_duplicate(self):
        self.transport.send.side_effect = self.accept
        state = self.dispatch(Health.EXPIRING)
        self.assertIs(state.phase, Phase.ALERTED)
        self.assertEqual(state.alert_message_id, 101)
        self.assertEqual(self.dispatch(Health.FAILED, 102).phase, Phase.ALERTED)
        self.transport.send.assert_called_once()
        self.transport.reconcile.assert_not_called()

    def test_timeout_then_reconciliation_does_not_send_again(self):
        self.transport.send.side_effect = TimeoutError
        state = self.dispatch(Health.FAILED)
        self.assertIs(state.phase, Phase.ALERT_PENDING)
        self.transport.reconcile.side_effect = self.accept
        recovered_state = self.dispatch(Health.HEALTHY, 101)
        self.assertEqual(recovered_state.alert_message_id, 101)
        self.transport.send.assert_called_once()
        self.transport.reconcile.assert_called_once()
        self.assertIs(recovered_state.phase, Phase.ALERTED)

    def test_unrelated_receipt_or_unconfirmed_search_keeps_pending(self):
        self.transport.send.return_value = None
        initial = self.dispatch(Health.FAILED)
        self.transport.reconcile.side_effect = lambda intent: Result(intent, Outcome.UNCERTAIN)
        self.assertEqual(self.dispatch(Health.FAILED, 101), initial)
        self.transport.send.assert_called_once()
        self.transport.reconcile.assert_called_once()

    def test_lost_final_commit_recovers_by_reconciliation_not_reposting(self):
        def send(intent):
            receipt = self.accept(intent)
            self.store.fail_save = True
            return receipt

        self.transport.send.side_effect = send
        with self.assertRaises(OSError):
            self.dispatch(Health.FAILED)
        self.assertIs(self.store.state["fixture"].phase, Phase.ALERT_PENDING)
        self.store.fail_save = False
        self.transport.reconcile.side_effect = self.accept
        self.assertIs(self.dispatch(Health.UNKNOWN).phase, Phase.ALERTED)
        self.transport.send.assert_called_once()

    def test_true_recovery_then_reopened_binding_gets_a_new_incident(self):
        self.transport.send.side_effect = self.accept
        opened = self.dispatch(Health.FAILED)
        closed = self.dispatch(Health.HEALTHY, 101)
        self.assertIs(closed.phase, Phase.CLOSED)
        self.assertEqual(self.dispatch(Health.FAILED, 100), closed)
        next_incident = self.dispatch(Health.FAILED, 102)
        self.assertNotEqual(opened.incident_id, next_incident.incident_id)
        self.assertIs(next_incident.phase, Phase.ALERTED)


if __name__ == "__main__":
    unittest.main()
