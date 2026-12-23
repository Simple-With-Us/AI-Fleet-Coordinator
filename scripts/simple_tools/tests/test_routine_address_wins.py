"""AFC-1077:  a seat's wake address survives the listener's start when a second store disagrees.

The listener's start reads the routine names from a second store.  It used to write that store's
values over the ones the server's loader had given, so Z Code's wakes went to a retired bridge.
This runs the whole start (Daemon.run) with a second store that names another address and key, then
sends one wake and reads its receipt.  A second fake router stands in for the retired address."""

from __future__ import annotations

import json
import sys
import threading
import time
from typing import Any
from unittest import mock

from simple_tools import config as C
from simple_tools import zulip as Z
from simple_tools.daemon import Clock
from simple_tools.tests.fake_routine import FakeRoutine
from simple_tools.tests.test_wake_receipts import ReceiptHarness, router_seat


class RoutineAddressTests(ReceiptHarness):
    def setUp(self) -> None:
        super().setUp()
        self.retired = FakeRoutine()
        self.retired.start()
        self.addCleanup(self.retired.stop)
        self.clock = Clock()  # the real loop runs, so the real clock

    def run_daemon(self, seats: str, **env: str) -> Any:
        """Daemon.run on its own thread, past its start."""
        self.addCleanup(setattr, threading, "excepthook", threading.__excepthook__)
        self.addCleanup(setattr, sys, "excepthook", sys.__excepthook__)
        self.write_config(seats=seats)
        daemon = self.daemon(env=self.env(**env), clock=self.clock)
        self.assertEqual(daemon.config.errors, [])
        thread = threading.Thread(target=daemon.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(daemon.stop.set)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not self.events("started"):
            time.sleep(0.05)
        self.assertTrue(self.events("started"), "the listener never started")
        end = time.monotonic() + 20
        while time.monotonic() < end and not all(r.connected for r in daemon.seats.values()):
            time.sleep(0.05)
        return daemon

    def events(self, name: str) -> list[dict[str, Any]]:
        path = self.state_dir / "logs" / "listener.log"
        lines = path.read_text().splitlines() if path.exists() else []
        return [r for r in map(json.loads, lines) if r.get("event") == name]

    def second_store(self, **values: str) -> Any:
        def fetch(names: Any, *_args: Any, **_kwargs: Any) -> dict[str, str]:
            return {name: values[name] for name in names if name in values}

        return mock.patch.object(Z, "_fetch_from_infisical", side_effect=fetch)

    def test_a_wake_and_its_receipt_read_go_to_the_address_the_listener_was_given(self) -> None:
        old_key = "o" * 40
        self.extra_keys.append(("old", old_key))
        with self.second_store(
            CLAUDE_ROUTINE_URL=self.retired.url + "/wake/CLAUDE", **{C.ROUTER_BEARER_ENV: old_key}
        ):
            daemon = self.run_daemon(
                router_seat("CLAUDE", "Claude"),
                CLAUDE_ROUTINE_URL=self.url(),
                **{C.ROUTER_BEARER_ENV: self.router_key},
            )
            self.retired.script.append(202)
            wake_id = self.wake(daemon)
            self.assertEqual(len(self.retired.received), 0, "the wake went to the retired address")
            self.assertEqual(len(self.routine.received), 1)
            self.assertEqual(
                self.routine.received[0].header("Authorization"), "Bearer " + self.router_key
            )
            self.answer(wake_id, self.receipt(wake_id))
            daemon.receipt_pass(self.clock.time() + 31)
            self.assertEqual(self.receipt_gets(), ["/receipt/CLAUDE/%s" % wake_id])
            self.assertEqual(self.retired.health_requests, [])
            self.assertEqual(self.outcome()["state"], "delivered")
        (line,) = self.events("routine-env")
        self.assertEqual((line["kept"], line["filled"], line["missing"]), (2, 0, 0))
        self.assertEqual(line["kept_names"], ["CLAUDE_ROUTINE_URL", C.ROUTER_BEARER_ENV])
        self.assertNotIn(self.retired.url, self.log_text())
        self.assertNotIn(self.url(), self.log_text())

    def test_a_host_that_starts_with_no_address_still_gets_it_from_the_second_store(self) -> None:
        with self.second_store(
            CLAUDE_ROUTINE_URL=self.url(), **{C.ROUTER_BEARER_ENV: self.router_key}
        ):
            daemon = self.run_daemon(router_seat("CLAUDE", "Claude"))
            self.wake(daemon)
        self.assertEqual(len(self.routine.received), 1, "the missing names were not filled")
        (line,) = self.events("routine-env")
        self.assertEqual((line["kept"], line["filled"], line["missing"]), (0, 2, 0))
        self.assertEqual(line["filled_names"], ["CLAUDE_ROUTINE_URL", C.ROUTER_BEARER_ENV])
        self.assertNotIn(self.url(), self.log_text())

    def test_a_second_store_that_cannot_be_read_is_logged_and_stops_nothing(self) -> None:
        with mock.patch.object(Z, "_fetch_from_infisical", side_effect=Z.CredentialError("timeout")):
            self.run_daemon(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        (line,) = self.events("routine-env")
        self.assertEqual((line["kept"], line["filled"], line["missing"]), (1, 0, 1))
        self.assertEqual((line["missing_names"], line["error"]), ([C.ROUTER_BEARER_ENV], "CredentialError"))
