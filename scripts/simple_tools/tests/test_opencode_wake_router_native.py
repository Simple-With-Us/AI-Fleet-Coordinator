"""Router-level integration for the OpenCode native wake route.

The router runs for real (accept, pick, deliver, settle, done ledger) against the real
opencode_wake deliver path;  only the OpenCode store, the plugin engine and the registry are
fakes.  What is pinned here is the end-to-end outcome mapping the adapter promises:  a persisted
receipt becomes a delivered ledger row with delivered true, an uncertain one becomes the router's
own unknown row (delivered null, final), and a fallback child send is a delivered row with
delivered null.
"""

from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path

from simple_tools import opencode_wake
from simple_tools import wake_router as WR
from simple_tools.tests.test_opencode_wake_native import EngineThread
from simple_tools.tests.test_wake_router import Base, REGISTRY_URL

SID = "ses_ffffffffffffffffffffffffff"


class RouterNativeBase(Base):
    """The wake_router Base with a real OpenCode platform wired to a fake store and engine."""

    def setUp(self) -> None:
        super().setUp()
        self.home = Path(self.tmp) / "home"
        opencode_wake._private_dir(self.home)
        self.workspace = Path(self.tmp) / "workspace"
        opencode_wake._private_dir(self.workspace)
        self.store = self.home / ".local" / "share" / "opencode" / "opencode.db"
        opencode_wake._private_dir(self.store.parent)
        con = sqlite3.connect(self.store)
        con.execute(
            "CREATE TABLE session_v2 ("
            "id TEXT, parent_id TEXT, fork_session_id TEXT, directory TEXT, title TEXT, "
            "time_archived INTEGER, time_created INTEGER, time_updated INTEGER)"
        )
        con.execute(
            "CREATE TABLE session_message ("
            "id TEXT, session_id TEXT, type TEXT, seq INTEGER, time_created INTEGER, "
            "time_updated INTEGER, data TEXT)"
        )
        con.execute(
            "INSERT INTO session_v2 VALUES (?, NULL, NULL, ?, 'BB: chat', NULL, 1, 1)",
            (SID, str(self.workspace)),
        )
        con.execute(
            "INSERT INTO session_message VALUES ('m1', ?, 'idle', 1, 1, 1, '{}')", (SID,)
        )
        con.commit()
        con.close()
        self.oc_state = Path(self.tmp) / "oc-state"
        self.inbox = self.oc_state / "wake-inbox"
        opencode_wake._private_dir(self.inbox)
        self.cli_calls: list[list[str]] = []
        self.registry.rows = [
            {
                "native_session_id": SID,
                "seat": "OPENCODE",
                "letter": "BB",
                "label": "BB",
                "generation": 1,
                "verified_host": "server",
                "state": "active",
                "retired_at": None,
            }
        ]

    def _runner(self, argv, **kwargs):
        self.cli_calls.append(list(argv))
        from types import SimpleNamespace

        return SimpleNamespace(returncode=0)

    def _router(self) -> WR.Router:
        env = {
            "HOME": str(self.home),
            "PATH": "/usr/bin:/bin",
            "OPENCODE_ROUTER_STATE": str(self.oc_state),
            "OPENCODE_BIN": "/bin/true",
            WR.registry_api.URL_ENV: REGISTRY_URL,
            WR.registry_api.KEY_VAR: "registry-" + "0" * 16,
        }
        config = self.config(
            local_host="server", workspace="", native_await_seconds=2, busy_retry_seconds=30
        )
        platform = opencode_wake.router_platform(env, config, runner=self._runner)
        return WR.Router(
            platform, env, config, self.state, self.key_source, clock=self.clock
        )

    def _wake(self, wake_id: str) -> WR.Wake:
        return WR.Wake(
            wake_id=wake_id,
            seat="OPENCODE",
            letter="BB",
            channel="Work-In-Progress",
            topic="native route",
            message_id=639428919,
            sender="ZCode",
            zulip_link="https://zulip.example.test/narrow/topic/1",
        )

    def _marker(self) -> None:
        import json
        import os

        (self.inbox / "engine.json").write_text(
            json.dumps({"pid": os.getpid(), "version": 1, "prompt": True}) + "\n"
        )

    def _run(self, router: WR.Router, wake_id: str) -> tuple[int, dict]:
        status, answer = router.accept(self._wake(wake_id))
        self.assertEqual(status, 202, answer)
        self.drain(router)
        return status, answer


class RouterNativeTests(RouterNativeBase):
    def test_persisted_is_a_confirmed_delivered_row(self):
        self._marker()
        router = self._router()
        with EngineThread(self.inbox):
            self._run(router, "wr-native-ok")
        receipt = self.done("wr-native-ok")
        self.assertEqual(receipt["status"], "delivered")
        self.assertIs(receipt["delivered"], True)
        self.assertEqual(self.cli_calls, [])
        self.assertFalse(self.pending("wr-native-ok").exists())

    def test_conflict_is_the_router_unknown_row(self):
        self._marker()
        router = self._router()
        with EngineThread(self.inbox, status="conflict", code="prompt-id-conflict"):
            self._run(router, "wr-native-conflict")
        receipt = self.done("wr-native-conflict")
        self.assertEqual(receipt["status"], "unknown")
        self.assertIsNone(receipt["delivered"])
        self.assertEqual(self.cli_calls, [])

    def test_no_receipt_is_the_router_unknown_row(self):
        self._marker()
        router = self._router()
        self._run(router, "wr-native-silent")
        receipt = self.done("wr-native-silent")
        self.assertEqual(receipt["status"], "unknown")
        self.assertIsNone(receipt["delivered"])
        self.assertEqual(self.cli_calls, [])
        # The request stays for the engine, and the settled wake is not retried by the router.
        self.assertTrue((self.inbox / "wr-native-silent.request.json").is_file())

    def test_no_engine_falls_back_to_the_child_end_to_end(self):
        router = self._router()
        self._run(router, "wr-native-child")
        receipt = self.done("wr-native-child")
        self.assertEqual(receipt["status"], "delivered")
        # The child route's own ceiling:  a hand-over without proof is delivered null.
        self.assertIsNone(receipt["delivered"])
        self.assertEqual(len(self.cli_calls), 1)
        self.assertEqual(self.cli_calls[0][:3], ["/bin/true", "run", "--session"])


if __name__ == "__main__":
    unittest.main()
