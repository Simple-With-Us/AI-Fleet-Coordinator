"""The OpenCode native wake route (the plugin inbox branch of opencode_wake.deliver_local).

The plugin wake engine is faked two ways:  a live one is a thread that answers request files the
way wake.js does, and a gone one is simply no marker (or a stale or incapable one), which must
leave the CLI child route exactly as it was.  The receipt contract under test is the one pinned in
the server source:  persisted carries ack "confirmed", a refused receipt passes only pre-send
codes, a conflict and every other shape are nobody-knows with no fallback and no NEVER_RAN code.
"""

from __future__ import annotations

import json
import os
import threading
import time
import unittest
from pathlib import Path

from simple_tools import opencode_wake
from simple_tools import wake_router as WR
from simple_tools.tests.test_opencode_wake import Base, SID, SID_OTHER


class EngineThread:
    """A fake plugin engine:  watches the inbox, answers each request with a chosen status."""

    def __init__(self, folder: Path, status: str = "persisted", code: str = ""):
        self.folder = folder
        self.status = status
        self.code = code
        self.requests: list[dict] = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(timeout=5)

    def _run(self):
        while not self.stop.is_set():
            for path in sorted(self.folder.glob("*.request.json")):
                try:
                    request = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                self.requests.append(request)
                receipt = {
                    "wake_id": request["wake_id"],
                    "session_id": request["session_id"],
                    "message_id": request["message_id"],
                    "status": self.status,
                    "at": int(time.time()),
                }
                if self.code:
                    receipt["code"] = self.code
                if self.status == "persisted":
                    receipt["admitted_id"] = request["message_id"]
                    receipt["enqueued_seen"] = True
                tmp = self.folder / (".%s.tmp" % request["wake_id"])
                tmp.write_text(json.dumps(receipt) + "\n", encoding="utf-8")
                os.chmod(tmp, 0o600)
                tmp.rename(self.folder / ("%s.receipt.json" % request["wake_id"]))
                path.unlink()
            time.sleep(0.05)


class NativeBase(Base):
    """Base with the native inbox controls:  a marker writer and the inbox folder."""

    def setUp(self) -> None:
        super().setUp()
        self.inbox = Path(self.env["HOME"]) / ".local" / "state" / "wake-router" / "opencode" / "wake-inbox"
        opencode_wake._private_dir(self.inbox)

    def _marker(self, age: float = 0.0, prompt: bool = True) -> None:
        marker = self.inbox / "engine.json"
        marker.write_text(json.dumps({"pid": os.getpid(), "version": 1, "prompt": prompt}) + "\n")
        if age:
            old = time.time() - age
            os.utime(marker, (old, old))

    def _remove_marker(self) -> None:
        (self.inbox / "engine.json").unlink(missing_ok=True)

    def _native(self, wake=None, config=None, **kwargs):
        config = {"native_await_seconds": 3}
        config.update(kwargs.pop("config", {}) or {})
        return self._deliver_local(wake=wake, config=config, **kwargs)


class NativeRouteTests(NativeBase):
    def test_no_marker_uses_the_child_route(self):
        self._remove_marker()
        delivery = self._native()
        self.assertEqual(delivery.outcome, "sent")
        self.assertEqual(delivery.ack, "unknown")  # the child route's own ceiling, unchanged
        self.assertEqual(self.calls, [[self.env["OPENCODE_BIN"], "run", "--session", SID]])

    def test_stale_marker_uses_the_child_route(self):
        self._marker(age=opencode_wake._NATIVE_STALE_SECONDS + 5)
        delivery = self._native()
        self.assertEqual(delivery.outcome, "sent")
        self.assertEqual(delivery.ack, "unknown")
        self.assertEqual(len(self.calls), 1)

    def test_incapable_marker_uses_the_child_route(self):
        self._marker(prompt=False)
        delivery = self._native()
        self.assertEqual(delivery.outcome, "sent")
        self.assertEqual(delivery.ack, "unknown")
        self.assertEqual(len(self.calls), 1)

    def test_persisted_receipt_confirms(self):
        self._marker()
        wake = self._wake()
        with EngineThread(self.inbox) as engine:
            delivery = self._native(wake=wake)
        self.assertEqual(delivery.outcome, "sent")
        self.assertEqual(delivery.ack, "confirmed")
        self.assertEqual(len(self.calls), 0)  # no child ran
        self.assertEqual(len(engine.requests), 1)
        request = engine.requests[0]
        self.assertEqual(request["session_id"], SID)
        self.assertEqual(request["directory"], str(self.workspace))
        self.assertEqual(request["message_id"], opencode_wake._wake_message_id(wake))
        self.assertTrue(request["message_id"].startswith("msg_wake_"))
        self.assertIn("wake id w1-abcdef", request["text"])
        self.assertEqual(delivery.note, "opencode-native:%s" % request["message_id"])

    def test_message_id_is_deterministic_per_wake(self):
        wake = self._wake()
        same = self._wake()
        other = self._wake(wake_id="w1-other")
        self.assertEqual(opencode_wake._wake_message_id(wake), opencode_wake._wake_message_id(same))
        self.assertNotEqual(opencode_wake._wake_message_id(wake), opencode_wake._wake_message_id(other))

    def test_refused_receipt_passes_a_pre_send_code(self):
        self._marker()
        with EngineThread(self.inbox, status="refused", code="session-not-found"):
            delivery = self._native()
        self.assertEqual(delivery.outcome, "refused")
        self.assertEqual(delivery.code, "session-not-found")
        self.assertIn(delivery.code, opencode_wake.NEVER_RAN)
        self.assertEqual(len(self.calls), 0)  # no fallback after a native answer

    def test_conflict_receipt_is_the_router_unknown(self):
        self._marker()
        with EngineThread(self.inbox, status="conflict", code="prompt-id-conflict"):
            delivery = self._native()
        self.assertEqual(delivery.outcome, "unknown")
        self.assertEqual(delivery.code, "wake-id-conflict")
        # Something was persisted under the id, so the code must not read as never-ran.
        self.assertNotIn(delivery.code, opencode_wake.NEVER_RAN)
        self.assertNotIn(delivery.code, WR.NEVER_RAN)
        self.assertEqual(len(self.calls), 0)

    def test_error_receipt_is_the_router_unknown(self):
        self._marker()
        with EngineThread(self.inbox, status="error"):
            delivery = self._native()
        self.assertEqual(delivery.outcome, "unknown")
        self.assertEqual(delivery.code, "wake-native-uncertain")
        self.assertNotIn(delivery.code, opencode_wake.NEVER_RAN)
        self.assertNotIn(delivery.code, WR.NEVER_RAN)
        self.assertEqual(len(self.calls), 0)

    def test_refused_receipt_with_a_strange_code_is_nobody_knows(self):
        # Only pre-send codes the module knows are believed;  anything else may have sent.
        self._marker()
        with EngineThread(self.inbox, status="refused", code="wake-timeout"):
            delivery = self._native()
        self.assertEqual(delivery.outcome, "unknown")
        self.assertEqual(delivery.code, "wake-native-uncertain")

    def test_no_receipt_is_the_router_unknown_and_the_request_waits(self):
        self._marker()
        wake = self._wake()
        delivery = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(delivery.outcome, "unknown")
        self.assertEqual(delivery.code, "wake-native-uncertain")
        self.assertEqual(len(self.calls), 0)  # possibly sent:  no fallback
        request = self.inbox / ("w1-abcdef.request.json")
        self.assertTrue(request.is_file())  # the engine can still answer it
        # The retry the router may send finds the same request pending:  busy, and nothing new is
        # written, so the same message id stays the wake's one id.
        again = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(again.outcome, "busy")
        self.assertEqual(again.code, "native-request-pending")

    def test_leftover_receipt_answers_the_retry(self):
        # The engine answered after the first waiter gave up:  the retry consumes that receipt
        # instead of writing a second request.
        self._marker()
        wake = self._wake()
        first = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(first.outcome, "unknown")
        self.assertEqual(first.code, "wake-native-uncertain")
        receipt = {
            "wake_id": wake.wake_id,
            "session_id": SID,
            "message_id": opencode_wake._wake_message_id(wake),
            "status": "persisted",
            "admitted_id": opencode_wake._wake_message_id(wake),
            "enqueued_seen": True,
            "at": int(time.time()),
        }
        (self.inbox / ("w1-abcdef.receipt.json")).write_text(json.dumps(receipt) + "\n")
        second = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(second.outcome, "sent")
        self.assertEqual(second.ack, "confirmed")
        self.assertEqual(len(self.calls), 0)
        # The consumed receipt is archived, not erased:  the outcome evidence survives.
        self.assertFalse((self.inbox / ("w1-abcdef.receipt.json")).exists())
        self.assertFalse((self.inbox / ("w1-abcdef.request.json")).exists())
        archived = self.inbox / ("w1-abcdef.receipt.last")
        self.assertTrue(archived.is_file())
        self.assertEqual(json.loads(archived.read_text())["status"], "persisted")
        # A third attempt with the engine still gone:  the archived receipt says the native route
        # was used, so there is no child fallback even though the fresh receipt was consumed.
        third = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(third.outcome, "unknown")
        self.assertEqual(len(self.calls), 0)

    def test_mismatched_receipt_is_nobody_knows(self):
        self._marker()
        wake = self._wake()
        receipt = {
            "wake_id": wake.wake_id,
            "session_id": SID,
            "message_id": "msg_wake_someone_else",
            "status": "persisted",
            "at": int(time.time()),
        }
        (self.inbox / ("w1-abcdef.receipt.json")).write_text(json.dumps(receipt) + "\n")
        delivery = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(delivery.outcome, "unknown")
        self.assertEqual(delivery.code, "wake-native-uncertain")
        self.assertEqual(len(self.calls), 0)

    def test_a_receipt_for_another_session_is_nobody_knows(self):
        self._marker()
        wake = self._wake()
        receipt = {
            "wake_id": wake.wake_id,
            "session_id": SID_OTHER,
            "message_id": opencode_wake._wake_message_id(wake),
            "status": "persisted",
            "at": int(time.time()),
        }
        (self.inbox / ("w1-abcdef.receipt.json")).write_text(json.dumps(receipt) + "\n")
        delivery = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(delivery.outcome, "unknown")

    def test_a_gone_engine_with_a_pending_request_never_falls_back(self):
        # The engine answered nothing and is now gone:  its marker alone cannot say the wake was
        # never sent, so the CLI child must not run for this wake.
        self._marker()
        wake = self._wake()
        first = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(first.outcome, "unknown")
        self._remove_marker()
        second = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(second.outcome, "unknown")
        self.assertEqual(second.code, "wake-native-uncertain")
        self.assertEqual(len(self.calls), 0)  # no child ran for either attempt
        self.assertTrue((self.inbox / ("w1-abcdef.request.json")).is_file())

    def test_a_gone_engine_with_a_leftover_receipt_is_answered_by_it(self):
        # The receipt is durable evidence even with the engine dead:  it is consumed instead of
        # falling back.
        self._marker()
        wake = self._wake()
        first = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(first.outcome, "unknown")
        receipt = {
            "wake_id": wake.wake_id,
            "session_id": SID,
            "message_id": opencode_wake._wake_message_id(wake),
            "status": "persisted",
            "admitted_id": opencode_wake._wake_message_id(wake),
            "at": int(time.time()),
        }
        (self.inbox / ("w1-abcdef.receipt.json")).write_text(json.dumps(receipt) + "\n")
        self._remove_marker()
        second = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(second.outcome, "sent")
        self.assertEqual(second.ack, "confirmed")
        self.assertEqual(len(self.calls), 0)

    def test_a_gone_engine_with_nothing_outstanding_uses_the_child(self):
        # The one definite pre-send state:  no marker, no receipt, no request - so the child
        # cannot duplicate anything.
        self._remove_marker()
        delivery = self._native()
        self.assertEqual(delivery.outcome, "sent")
        self.assertEqual(delivery.ack, "unknown")
        self.assertEqual(len(self.calls), 1)

    def test_the_attempted_marker_alone_blocks_fallback(self):
        # Every other native artifact cleaned up (ops, an over-eager janitor):  the attempted
        # marker written when the request landed still says the native route was used.
        self._marker()
        wake = self._wake()
        with EngineThread(self.inbox, status="error"):
            first = self._native(wake=wake)
        self.assertEqual(first.outcome, "unknown")
        self.assertTrue((self.inbox / ("w1-abcdef.attempted")).is_file())
        for name in ("w1-abcdef.request.json", "w1-abcdef.receipt.json", "w1-abcdef.receipt.last"):
            (self.inbox / name).unlink(missing_ok=True)
        self._remove_marker()
        second = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(second.outcome, "unknown")
        self.assertEqual(len(self.calls), 0)

    def test_the_attempted_marker_is_atomic_fsynced_and_complete(self):
        self._marker()  # a live capable engine, so the native request path runs
        wake = self._wake()
        delivery = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(delivery.outcome, "unknown")  # no engine answers; the request waits
        marker = self.inbox / ("w1-abcdef.attempted")
        # A plain read parses whole:  the tmp+fsync+rename write never leaves a truncated marker.
        body = json.loads(marker.read_text())
        self.assertEqual(body["message_id"], opencode_wake._wake_message_id(wake))
        self.assertEqual(body["session_id"], SID)
        self.assertEqual(marker.stat().st_mode & 0o777, 0o600)
        # No private tmp sibling is left behind.
        self.assertEqual([p.name for p in self.inbox.glob("*.atttmp")], [])

    def test_a_leftover_attempted_tmp_name_is_not_outstanding(self):
        # A crash before the rename leaves only the private tmp name:  it is not the marker, so
        # it neither blocks the fallback nor counts as proof - the fresh-receipt and archive
        # signals cover the real evidence.
        (self.inbox / (".w1-abcdef.%d.atttmp" % os.getpid())).write_text("partial")
        self._remove_marker()
        self.assertFalse(opencode_wake._native_outstanding(self.env, "w1-abcdef"))

    def test_a_fresh_receipt_is_outstanding_even_without_the_marker(self):
        # The crash window the review closed:  the request linked, the engine persisted and
        # removed it, and the writer died before the attempted marker landed.  The receipt the
        # engine left is the only artifact, and it must block the child by itself.
        wake = self._wake()
        receipt = {
            "wake_id": wake.wake_id,
            "session_id": SID,
            "message_id": opencode_wake._wake_message_id(wake),
            "status": "persisted",
            "admitted_id": opencode_wake._wake_message_id(wake),
            "at": int(time.time()),
        }
        (self.inbox / ("w1-abcdef.receipt.json")).write_text(json.dumps(receipt) + "\n")
        self._remove_marker()
        # The predicate alone says outstanding...
        self.assertTrue(opencode_wake._native_outstanding(self.env, wake.wake_id))
        # ...and the delivery consumes the receipt for its real answer instead of falling back.
        delivery = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(delivery.outcome, "sent")
        self.assertEqual(delivery.ack, "confirmed")
        self.assertEqual(len(self.calls), 0)
        # The consumed receipt is archived, which keeps the wake outstanding thereafter.
        self.assertTrue((self.inbox / ("w1-abcdef.receipt.last")).is_file())
        self.assertTrue(opencode_wake._native_outstanding(self.env, wake.wake_id))
        again = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(again.outcome, "unknown")
        self.assertEqual(len(self.calls), 0)

    def test_a_request_appears_whole_or_not_at_all(self):
        # The interleaving that bit before:  the engine polls while the adapter is writing.  A
        # partial file under the tmp name must never be read as a request, and the linked-in
        # request must be complete JSON.
        self._marker()
        garbage = self.inbox / ".w1-abcdef.999.reqtmp"
        garbage.write_text('{"wake_id": "w1-abcdef", "session_', encoding="utf-8")
        wake = self._wake()
        with EngineThread(self.inbox) as engine:
            delivery = self._native(wake=wake)
        self.assertEqual(delivery.outcome, "sent")
        self.assertTrue(garbage.is_file())  # the tmp name is not the engine's pattern
        self.assertEqual(len(engine.requests), 1)
        self.assertEqual(engine.requests[0]["text"].strip(), opencode_wake.wake_text(wake).strip())
        self.assertFalse(list(self.inbox.glob("*.reqtmp-*")))
        self.assertFalse((self.inbox / (".%s.%d.reqtmp" % (wake.wake_id, os.getpid()))).exists())

    def test_an_engine_restart_reanswers_a_leftover_request(self):
        # Engine died between the request and its receipt:  the request outlives it, and the
        # restarted engine answers the same request - the caller-fixed id makes its re-present
        # duplicate-safe - and the waiting retry consumes that receipt.
        self._marker()
        wake = self._wake()
        first = self._native(wake=wake, config={"native_await_seconds": 2})
        self.assertEqual(first.outcome, "unknown")
        self.assertTrue((self.inbox / ("w1-abcdef.request.json")).is_file())
        with EngineThread(self.inbox):  # the engine, back
            second = self._native(wake=wake, config={"native_await_seconds": 5})
        self.assertEqual(second.outcome, "sent")
        self.assertEqual(second.ack, "confirmed")
        self.assertEqual(len(self.calls), 0)

    def test_native_respects_the_same_preflight(self):
        # The native branch runs after the same session verification:  an archived chat is refused
        # before any request is written, engine or not.
        self._marker()
        from simple_tools.tests.test_opencode_wake import SID_ARCHIVED

        delivery = self._deliver_local(
            session_id=SID_ARCHIVED, config={"native_await_seconds": 2}
        )
        self.assertEqual(delivery.outcome, "refused")
        self.assertEqual(delivery.code, "session-archived")
        self.assertEqual(list(self.inbox.glob("*.request.json")), [])


if __name__ == "__main__":
    unittest.main()
