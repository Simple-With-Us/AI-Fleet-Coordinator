"""A wake whose connection dropped mid-send is sent again, and runs once (AFC-1138).

The router's TLS front stays up while the router is stopped or dies, so the listener sees a dropped
connection and cannot tell whether the router stored the wake first.  Sending it again is safe only if
the router takes a wake id once in every state a crash can leave.  `RepeatedIdTests` holds it to that,
state by state.  `DroppedSendTests` drives the real listener against a real router behind a front that
drops the connection.
"""

from __future__ import annotations

import json
import re
import shutil
import socket
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from simple_tools import adapters as A
from simple_tools import live as L
from simple_tools import wake_router as WR
from simple_tools import wakes as W
from simple_tools.tests.test_daemon import MENTION
from simple_tools.tests.test_wake_receipts import ReceiptHarness, router_seat
from simple_tools.tests.test_wake_router import (
    REGISTRY_URL,
    SID_A,
    Base,
    FakeRegistry,
    Killed,
    row,
)


class RepeatedIdTests(Base):
    """Each test leaves one state behind, "restarts" the router on it, and sends the same id again."""

    def setUp(self) -> None:
        super().setUp()
        self.registry.rows = [row(SID_A, "AA", "Only chat")]

    def wake(self, wake_id: str = "w-1", **over) -> WR.Wake:
        over.setdefault("topic", "only chat")
        return super().wake(wake_id, **over)

    def restarted(self, deliver: Any = None) -> WR.Router:
        fresh = self.router(deliver=deliver)
        fresh.replay()
        return fresh

    def settle(self, router: WR.Router) -> None:
        for _ in range(5):
            self.drain(router)
            self.clock.now += 200

    def test_stored_and_not_yet_delivered(self) -> None:
        _, first = self.router().accept(self.wake())  # killed before any worker ran
        fresh = self.restarted()
        status, again = fresh.accept(self.wake())
        self.assertEqual((status, again["receipt_id"]), (202, first["receipt_id"]))
        self.settle(fresh)
        self.assertEqual(self.delivered, [(SID_A, "w-1")])
        self.assertEqual(fresh.accept(self.wake())[0], 200)
        self.settle(fresh)
        self.assertEqual(len(self.delivered), 1)

    def test_killed_while_delivering(self) -> None:
        def killed(target, wake, host=""):
            self.delivered.append((target.session_id, wake.wake_id))
            raise Killed

        router = self.router(deliver=killed)
        router.accept(self.wake())
        with self.assertRaises(Killed):
            router.run_once()
        fresh = self.restarted()
        self.assertEqual(fresh.accept(self.wake())[0], 202)  # before its receipt is written
        self.settle(fresh)
        status, receipt = fresh.accept(self.wake())
        self.assertEqual((status, receipt["code"]), (200, WR.INTERRUPTED))
        self.assertEqual(len(self.delivered), 1)

    def test_sent_again_while_the_delivery_runs(self) -> None:
        answers: list[int] = []

        def deliver(target, wake, host=""):
            answers.append(router.accept(self.wake())[0])
            return self.fake_deliver(target, wake, host)

        router = self.router(deliver=deliver)
        router.accept(self.wake())
        self.settle(router)
        self.assertEqual((answers, len(self.delivered)), ([202], 1))

    def test_delivered(self) -> None:
        router = self.router()
        router.accept(self.wake())
        saved = self.pending().read_text(encoding="utf-8")
        self.settle(router)
        for leftover in (False, True):  # killed between the receipt and the pending file's removal
            with self.subTest(pending_left=leftover):
                if leftover:
                    self.pending().write_text(saved, encoding="utf-8")
                fresh = self.restarted()
                status, receipt = fresh.accept(self.wake())
                self.assertEqual((status, receipt["status"]), (200, "delivered"))
                self.settle(fresh)
                self.assertEqual(len(self.delivered), 1)

    def test_delivered_with_the_receipt_not_written(self) -> None:
        router = self.router()
        router.accept(self.wake())
        real = WR.atomic_write

        def fail_done(path, obj):
            if path.parent.name == "done":
                raise OSError
            real(path, obj)

        with mock.patch.object(WR, "atomic_write", side_effect=fail_done):
            router.run_once()
        fresh = self.restarted()
        self.assertEqual(fresh.accept(self.wake())[0], 202)
        self.settle(fresh)
        self.assertEqual(len(self.delivered), 1)

    def test_dead(self) -> None:
        self.results = [WR.Delivery("refused", "fake", code="no")]
        router = self.router()
        router.accept(self.wake())
        self.settle(router)
        self.assertEqual(self.done()["status"], "dead")
        tries = len(self.delivered)
        fresh = self.restarted()
        status, receipt = fresh.accept(self.wake())
        self.assertEqual((status, receipt["status"]), (200, "dead"))
        self.settle(fresh)
        self.assertEqual(len(self.delivered), tries)

    def test_held_for_a_person(self) -> None:
        self.registry.rows = [row(SID_A, "AA", "One"), row("s-2", "BB", "Two")]  # no one match
        router = self.router()
        _, first = router.accept(self.wake(topic="no such chat"))
        self.settle(router)
        fresh = self.restarted()
        status, again = fresh.accept(self.wake(topic="no such chat"))
        self.assertEqual((status, again["receipt_id"]), (202, first["receipt_id"]))
        self.assertEqual(again["waiting_code"], WR.HELD_FOR_REVIEW)
        self.settle(fresh)
        self.assertEqual(self.delivered, [])

    def test_waiting_on_a_busy_chat(self) -> None:
        self.results = [WR.Delivery("busy", "fake", code="chat-live-parked")]
        router = self.router()
        _, first = router.accept(self.wake())
        router.run_once()
        fresh = self.restarted()
        status, again = fresh.accept(self.wake())
        self.assertEqual((status, again["receipt_id"]), (202, first["receipt_id"]))
        self.assertEqual(len(list((self.state / "pending").glob("*.json"))), 1)
        self.settle(fresh)
        self.assertEqual(len(self.delivered), 2)  # the busy try and the one that ran

    def test_a_record_that_cannot_be_read_is_not_taken_again(self) -> None:
        self.router().accept(self.wake())
        newer = json.loads(self.pending().read_text(encoding="utf-8"))
        newer["wake"]["field_of_a_newer_release"] = True
        for folder, text in (("pending", json.dumps(newer)), ("done", "{not json")):
            with self.subTest(folder=folder):
                for old in self.state.glob("*/w-1.json"):
                    old.unlink()
                path = self.state / folder / "w-1.json"
                path.parent.mkdir(mode=0o700, exist_ok=True)
                path.write_text(text, encoding="utf-8")
                fresh = self.restarted()
                status, _ = fresh.accept(self.wake())
                self.assertEqual(status, 503)
                self.settle(fresh)
                self.assertEqual(self.delivered, [])
        self.assertIn("w-1 accept-record-unreadable", self.stderr.getvalue())

    def test_a_503_leaves_nothing_behind_so_the_next_send_is_taken(self) -> None:
        router = self.router()
        # The file is renamed into place and only then the folder's fsync fails.
        with mock.patch.object(WR, "_fsync_dir", side_effect=OSError):
            self.assertEqual(router.accept(self.wake())[0], 503)
        self.assertFalse(self.pending().exists())
        self.assertEqual(router.accept(self.wake())[0], 202)
        self.settle(router)
        self.assertEqual(len(self.delivered), 1)

    def test_a_503_that_left_a_record_behind_never_takes_the_id_twice(self) -> None:
        # The folder sync fails after the rename, and so does the removal:  a 503 with the wake stored.
        router = self.router()
        with (
            mock.patch.object(WR, "_fsync_dir", side_effect=OSError),
            mock.patch.object(Path, "unlink", side_effect=OSError),
        ):
            self.assertEqual(router.accept(self.wake())[0], 503)
        self.assertTrue(self.pending().exists())
        self.assertEqual(router.accept(self.wake())[0], 503)
        self.settle(router)
        self.assertEqual(self.delivered, [])
        fresh = self.restarted()
        self.assertEqual(fresh.accept(self.wake())[0], 202)
        self.settle(fresh)
        self.assertEqual(fresh.accept(self.wake())[0], 200)
        self.settle(fresh)
        self.assertEqual(len(self.delivered), 1)


class Front:
    """A TCP front like the router's:  it stays up while the router behind it is not.  `lose_next`
    passes one request to the router and drops the answer, then acts as if the router had died."""

    def __init__(self) -> None:
        self.backend: int | None = None
        self.lose_next = False
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(16)
        self.port = self.server.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.server.close()

    def _serve(self) -> None:
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            with client:
                client.settimeout(5)
                request = self._request(client)
                backend = self.backend
                if backend is None:
                    continue
                if self.lose_next:
                    self.lose_next, self.backend = False, None
                    self._forward(backend, request)
                    continue
                client.sendall(self._forward(backend, request))

    @staticmethod
    def _request(client: socket.socket) -> bytes:
        data = b""
        while b"\r\n\r\n" not in data:
            piece = client.recv(65536)
            if not piece:
                return data
            data += piece
        head, body = data.split(b"\r\n\r\n", 1)
        length = 0
        for line in head.split(b"\r\n")[1:]:
            name, _, value = line.partition(b":")
            if name.strip().lower() == b"content-length":
                length = int(value)
        while len(body) < length:
            piece = client.recv(65536)
            if not piece:
                break
            body += piece
        return head + b"\r\n\r\n" + body

    @staticmethod
    def _forward(port: int, request: bytes) -> bytes:
        answer = b""
        with socket.create_connection(("127.0.0.1", port), timeout=5) as upstream:
            upstream.sendall(request)
            while True:
                piece = upstream.recv(65536)
                if not piece:
                    return answer
                answer += piece


class DroppedSendTests(ReceiptHarness):
    def setUp(self) -> None:
        super().setUp()
        registry = FakeRegistry([row(SID_A, "AA", "Only chat")])
        patcher = mock.patch.object(WR.registry_api, "call", registry)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.front = Front()
        self.addCleanup(self.front.stop)
        folder = tempfile.mkdtemp(prefix="wr")
        self.addCleanup(shutil.rmtree, folder, True)
        self.queue = Path(folder) / "router-state"
        self.delivered: list[str] = []
        self.url_of_front = "http://127.0.0.1:%d/wake/CLAUDE" % self.front.port

    def deliver(self, target: WR.Target, wake: WR.Wake, host: str = "") -> WR.Delivery:
        self.delivered.append(wake.wake_id)
        return WR.Delivery("completed", "fake", ack="confirmed")

    def router(self) -> WR.Router:
        """A router on the one queue folder, served on a port of its own behind the front."""
        platform = WR.Platform(
            seat="CLAUDE",
            platform="claude",
            mention="Claude",
            target_re=re.compile(r".+"),
            deliver=self.deliver,
        )
        env = {
            "HOME": str(self.queue.parent),
            WR.registry_api.URL_ENV: REGISTRY_URL,
            WR.registry_api.KEY_VAR: "registry-" + "0" * 16,
        }
        router = WR.Router(
            platform,
            env,
            {**WR.ROUTER_DEFAULTS, "delivery_enabled": True},
            self.queue,
            lambda: (self.router_key, ""),
            clock=self.clock.time,
        )
        router.replay()
        server = ThreadingHTTPServer(("127.0.0.1", 0), WR.make_handler(router))
        serve = {"target": server.serve_forever, "kwargs": {"poll_interval": 0.05}}
        threading.Thread(daemon=True, **serve).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.front.backend = server.server_address[1]
        return router

    def listener(self) -> Any:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url_of_front)
        daemon.routine_runner = A.RoutineRunner(sleep=self.clock.sleep, clock=self.clock.monotonic)
        self.assertTrue(daemon.connect_seat("CLAUDE"), daemon.seats["CLAUDE"].error)
        return daemon

    def send(self, daemon: Any) -> str:
        runner = daemon.seats["CLAUDE"]
        self.message_id += 1
        now = self.clock.time()
        item = {
            "seq": self.message_id,
            "id": self.message_id,
            "kind": "message",
            "type": "stream",
            "channel": "simple-tools",
            "topic": "only chat",
            "sender": "Codex",
            "sender_id": 11,
            "is_bot": True,
            "content": MENTION,
            "classes": ["eligible", "direct"],
            "wake_worthy": True,
            "ts": now,
        }
        L.append_jsonl(runner.paths.seat_inbox, [item])
        wake_id = "w%d-%08x" % (int(now), self.message_id)
        pending = W.Pending(wake_id, "CLAUDE", item, owner=False, now=now, due=now)
        pending.add(item, False)
        runner.ledger.append(pending.row("queued", now))
        daemon.run_routine(runner, pending, now)
        return wake_id

    def states(self, wake_id: str) -> list[str]:
        return [r["state"] for r in self.ledger() if r.get("wake_id") == wake_id]

    def last(self, wake_id: str) -> dict[str, Any]:
        return [r for r in self.ledger() if r.get("wake_id") == wake_id][-1]

    def step(self, daemon: Any, seconds: float) -> None:
        self.clock.advance(seconds)
        daemon.tick()
        daemon.run_jobs("CLAUDE")

    def lose_the_answer(self) -> tuple[Any, str, WR.Router]:
        router = self.router()
        self.front.lose_next = True
        daemon = self.listener()
        wake_id = self.send(daemon)
        held = self.last(wake_id)
        self.assertEqual(held["state"], "queued")
        self.assertEqual(held["unsent_error"], "network: RemoteDisconnected")
        self.assertTrue((self.queue / "pending" / (wake_id + ".json")).exists(), "the router stored it")
        return daemon, wake_id, router

    def test_stored_then_dropped_is_sent_again_and_runs_once(self) -> None:
        daemon, wake_id, _ = self.lose_the_answer()
        restarted = self.router()
        self.step(daemon, 31)
        row_now = self.last(wake_id)
        self.assertEqual((row_now["state"], row_now["http_status"]), ("done", 202))
        while restarted.run_once():
            pass
        self.assertEqual(self.delivered, [wake_id])

    def test_run_then_dropped_is_sent_again_and_does_not_run_twice(self) -> None:
        daemon, wake_id, router = self.lose_the_answer()
        while router.run_once():
            pass
        self.assertEqual(self.delivered, [wake_id])
        restarted = self.router()
        self.step(daemon, 31)
        row_now = self.last(wake_id)
        self.assertEqual((row_now["state"], row_now["http_status"]), ("done", 200))
        while restarted.run_once():
            pass
        self.assertEqual(self.delivered, [wake_id])


if __name__ == "__main__":
    unittest.main()
