"""AFC-971:  a receipt read that gets no HTTP answer says why.

The read keeps its fixed word (`network`, `timeout`, ...) for the ledger and the read API, and
carries a short reason beside it:  the exception's class name, an OSError's errno name and a TLS
error's reason code, in letters, digits and dashes only.  The listener logs one
`wake-receipt-read-failed` line per seat, word and reason at most every RECEIPT_FAILED_LOG_EVERY,
with how many reads failed that way since the last line.  Before this change a failed read logged
nothing, so a fault had no start time until a wake reached its deadline;  these tests fail there."""

from __future__ import annotations

import errno
import json
import socket
import ssl
import struct
import threading
import types
import unittest
import urllib.error
from typing import Any, Callable
from unittest import mock

from simple_tools import adapters as A
from simple_tools import daemon as D
from simple_tools.tests.test_wake_receipts import ReceiptHarness, router_seat


class OneShotServer:
    """A loopback TCP server that takes one connection, reads the request and then does `act`
    to the socket."""

    def __init__(self, act: Callable[[socket.socket], None]) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.sock.settimeout(5.0)
        self.port = self.sock.getsockname()[1]
        self.act = act
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        try:
            conn.settimeout(2.0)
            try:
                conn.recv(65536)
            except OSError:
                pass
            self.act(conn)
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def close(self) -> None:
        self.sock.close()
        self.thread.join(5)


def reset(conn: socket.socket) -> None:
    """Close with an RST instead of a FIN."""
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))


def close_quietly(conn: socket.socket) -> None:
    """Close with no answer at all."""


def plain_http(conn: socket.socket) -> None:
    """Answer a TLS client in plain HTTP, which its handshake cannot read."""
    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")


class ReasonShapeTests(unittest.TestCase):
    def assertSafe(self, reason: str) -> None:
        self.assertRegex(reason, r"\A[A-Za-z0-9-]{1,%d}\Z" % A.RECEIPT_REASON_MAX)

    def test_the_reason_is_the_class_errno_and_tls_code_and_never_the_message(self) -> None:
        secret_url = "https://router.secret-host.example:8794/receipt/ZC/w1?key=abc123"
        cases = [
            (ConnectionRefusedError(errno.ECONNREFUSED, secret_url), "ConnectionRefusedError-ECONNREFUSED"),
            (ConnectionResetError(errno.ECONNRESET, secret_url), "ConnectionResetError-ECONNRESET"),
            (urllib.error.URLError(ConnectionRefusedError(errno.ECONNREFUSED, secret_url)),
             "ConnectionRefusedError-ECONNREFUSED"),
            (urllib.error.URLError(secret_url), "URLError"),
            (OSError(secret_url), "OSError"),
            (ValueError(secret_url), "ValueError"),
            (A.http.client.RemoteDisconnected(secret_url), "RemoteDisconnected"),
        ]
        cert = ssl.SSLCertVerificationError(1, secret_url)
        cert.reason = "CERTIFICATE_VERIFY_FAILED"
        cases.append((urllib.error.URLError(cert), "SSLCertVerificationError-CERTIFICATE-VERIFY-FAILED"))
        for exc, want in cases:
            with self.subTest(exc=type(exc).__name__):
                got = A.receipt_failure_reason(exc)
                self.assertSafe(got)
                self.assertEqual(got, want)

    def test_nothing_from_a_message_or_a_forged_tls_reason_reaches_the_reason(self) -> None:
        host = "router.secret-host.example"
        tls = ssl.SSLError(5, "failed talking to %s:8794" % host)
        tls.reason = host  # not a TLS reason code:  dropped
        # The class name is the code's own, never data;  the message and attributes are data.
        for exc in (tls, OSError(99999, host), urllib.error.URLError(tls), urllib.error.URLError(host)):
            with self.subTest(exc=repr(exc)[:40]):
                got = A.receipt_failure_reason(exc)
                self.assertSafe(got)
                for leak in ("secret", "example", "8794", "://", "router."):
                    self.assertNotIn(leak, got.lower())

    def test_a_long_name_is_cut_to_the_limit(self) -> None:
        long_cls = type("E" * 200, (Exception,), {})
        got = A.receipt_failure_reason(long_cls())
        self.assertLessEqual(len(got), A.RECEIPT_REASON_MAX)
        self.assertSafe(got)


class ReasonOverTheWireTests(ReceiptHarness):
    def target(self) -> A.RoutineTarget:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        target, why, _detail = daemon.routine(daemon.seats["CLAUDE"])
        self.assertIsNotNone(target, why)
        return target

    def read(self, url: str) -> Any:
        return A.RoutineRunner().read_receipt(self.target(), url, timeout=3.0)

    def served(self, act: Callable[[socket.socket], None], scheme: str = "http") -> Any:
        server = OneShotServer(act)
        self.addCleanup(server.close)
        return self.read("%s://127.0.0.1:%d/receipt/CLAUDE/w1" % (scheme, server.port))

    def test_a_refused_connection_says_econnrefused(self) -> None:
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        closed.close()  # nothing listens on it now
        read = self.read("http://127.0.0.1:%d/receipt/CLAUDE/w1" % port)
        self.assertEqual((read.status, read.error), (None, "network"))
        self.assertEqual(read.reason, "ConnectionRefusedError-ECONNREFUSED")

    def test_a_reset_says_econnreset(self) -> None:
        read = self.served(reset)
        self.assertEqual((read.status, read.error), (None, "network"))
        self.assertEqual(read.reason, "ConnectionResetError-ECONNRESET")

    def test_an_early_close_says_remote_disconnected(self) -> None:
        read = self.served(close_quietly)
        self.assertEqual((read.status, read.error), (None, "network"))
        self.assertEqual(read.reason, "RemoteDisconnected")

    def test_a_tls_failure_says_its_tls_reason(self) -> None:
        read = self.served(plain_http, scheme="https")
        self.assertEqual((read.status, read.error), (None, "network"))
        self.assertRegex(read.reason, r"\ASSL[A-Za-z]*Error-[A-Z0-9-]+\Z")


class ReadFailedLogTests(ReceiptHarness):
    def test_failed_reads_log_one_line_per_seat_and_reason_every_ten_minutes(self) -> None:
        daemon = self.start(
            router_seat("CLAUDE", "Claude") + router_seat("CODEX", "Codex"),
            CLAUDE_ROUTINE_URL=self.url("CLAUDE"),
            CODEX_ROUTINE_URL=self.url("CODEX"),
        )
        claude = [self.wake(daemon) for _ in range(5)]
        codex = self.wake(daemon, "CODEX")
        reads: list[str] = []

        def failing(target: Any, url: str, **_kw: Any) -> Any:
            reads.append(url)
            if "/CODEX/" in url:
                return A.ReceiptRead(error="timeout", reason="TimeoutError")
            return A.ReceiptRead(error="network", reason="ConnectionResetError-ECONNRESET")

        with mock.patch.object(daemon.routine_runner, "read_receipt", side_effect=failing):
            self.pass_at(daemon, 31)
            # The first failure of each kind is logged at once (the fault's start time);  the four
            # after it in the same pass are counted toward the next line.
            lines = self.log_events("wake-receipt-read-failed")
            self.assertEqual(
                sorted((l["seat"], l["error"], l["reason"], l["failures"]) for l in lines),
                [("CLAUDE", "network", "ConnectionResetError-ECONNRESET", 1),
                 ("CODEX", "timeout", "TimeoutError", 1)],
            )
            first = len(reads)
            self.pass_at(daemon, 120)  # every wake is read again;  inside the ten minutes
            self.assertGreater(len(reads), first)
            self.assertEqual(len(self.log_events("wake-receipt-read-failed")), 2, "the log was not limited")
            for _ in range(5):
                self.pass_at(daemon, 120)
        lines = self.log_events("wake-receipt-read-failed")
        claude_lines = [l for l in lines if l["seat"] == "CLAUDE"]
        self.assertEqual(len(claude_lines), 2, "one line every ten minutes")
        claude_reads = sum(1 for url in reads if "/CLAUDE/" in url)
        pending = daemon._receipt_read_failures[("CLAUDE", "network", "ConnectionResetError-ECONNRESET")][0]
        self.assertEqual(sum(l["failures"] for l in claude_lines) + pending, claude_reads,
                         "a failed read was not counted once")
        # The ledger is unchanged:  no reason on any row, and nothing settled.
        for seat in ("CLAUDE", "CODEX"):
            for row in self.ledger(seat):
                self.assertNotIn("reason", row)
                self.assertNotIn("receipt_reason", row)
        self.assertEqual(self.outcomes(), [])
        self.assertEqual(sorted(daemon.seats["CLAUDE"].receipt_waits), sorted(claude))
        self.assertIn(codex, daemon.seats["CODEX"].receipt_waits)
        # The new lines carry exactly these fields, and none names the router.
        for line in lines:
            self.assertEqual(set(line), {"event", "ts", "seat", "error", "reason", "failures"})
            self.assertNotIn("127.0.0.1", json.dumps(line))

    def test_a_read_that_raises_logs_its_class_and_an_answered_read_logs_nothing(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        broken, answered = self.wake(daemon), self.wake(daemon)
        self.answer(answered, {"error": "bad bearer"}, status=401)
        real = daemon.routine_runner.read_receipt

        def flaky(target: Any, url: str, **kw: Any) -> Any:
            if url.endswith(broken):
                raise RuntimeError("blew up at https://secret.example:8794/x")
            return real(target, url, **kw)

        with mock.patch.object(daemon.routine_runner, "read_receipt", side_effect=flaky):
            self.pass_at(daemon, 31)
        lines = self.log_events("wake-receipt-read-failed")
        self.assertEqual([(l["error"], l["reason"], l["failures"]) for l in lines],
                         [("error", "RuntimeError", 1)], "an HTTP answer is not a failed read")
        self.assertNotIn("secret.example", self.log_text())

    def test_a_reason_that_is_not_letters_digits_and_dashes_is_logged_as_unknown(self) -> None:
        daemon = self.start(router_seat("CLAUDE", "Claude"), CLAUDE_ROUTINE_URL=self.url())
        self.wake(daemon)
        bad = types.SimpleNamespace(status=None, body=None, error="network", reason="https://h.example:1/x")
        with mock.patch.object(daemon.routine_runner, "read_receipt", return_value=bad):
            self.pass_at(daemon, 31)
        lines = self.log_events("wake-receipt-read-failed")
        self.assertEqual([(l["error"], l["reason"]) for l in lines], [("network", "unknown")])
        self.assertNotIn("h.example", self.log_text())
        self.assertEqual(D.RECEIPT_FAILED_LOG_EVERY, 600.0)


if __name__ == "__main__":
    unittest.main()
