"""Codex server transport tests use an injected daemon and never start a real app-server."""

import os
import socket
import tempfile
import threading
import unittest
from contextlib import contextmanager, nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from simple_tools import codex_server_transport as CST
from simple_tools import platform_letter_codex as PLC


class FakeRpc:
    """One daemon conversation:  it answers `thread/read` with the status it was given."""

    def __init__(self, status, error=None):
        self.status = status
        self.error = error
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def call(self, method, params):
        self.calls.append((method, params))
        if self.error is not None:
            raise self.error
        if method != "thread/read":
            return {}
        return {"thread": {"id": params.get("threadId"), "status": {"type": self.status}}}


def opener(status=None, error=None):
    """A daemon opener that answers with one status, and remembers every conversation."""
    made = []

    def open_rpc(host_env, deadline, *, daemon=True):
        made.append({"env": dict(host_env), "deadline": deadline, "daemon": daemon})
        return FakeRpc(status, error)

    open_rpc.made = made
    return open_rpc


class DaemonStatusTests(unittest.TestCase):
    def test_the_daemon_says_which_thread_is_loaded(self):
        open_rpc = opener("idle")
        with patch.object(PLC, "daemon_socket", return_value="/tmp/app-server-control.sock"):
            status = CST.daemon_status({"HOME": "/home/test"}, "thread-1", opener=open_rpc)
        self.assertEqual(status, "idle")
        self.assertEqual(len(open_rpc.made), 1)
        self.assertTrue(open_rpc.made[0]["daemon"])

    def test_a_host_with_no_daemon_answers_nothing_and_asks_nothing(self):
        open_rpc = opener("idle")
        with patch.object(PLC, "daemon_socket", return_value=""):
            status = CST.daemon_status({"HOME": "/home/test"}, "thread-1", opener=open_rpc)
        self.assertEqual(status, "")
        self.assertEqual(open_rpc.made, [])

    def test_an_unreadable_daemon_answers_nothing(self):
        open_rpc = opener(None, error=RuntimeError("the daemon is down"))
        with patch.object(PLC, "daemon_socket", return_value="/tmp/app-server-control.sock"):
            status = CST.daemon_status({"HOME": "/home/test"}, "thread-1", opener=open_rpc)
        self.assertEqual(status, "")

    def test_an_answer_that_names_no_status_answers_nothing(self):
        class Nameless(FakeRpc):
            def call(self, method, params):
                self.calls.append((method, params))
                return {"thread": {"id": params.get("threadId")}}

        def open_rpc(host_env, deadline, *, daemon=True):
            return Nameless(None)

        with patch.object(PLC, "daemon_socket", return_value="/tmp/app-server-control.sock"):
            status = CST.daemon_status({"HOME": "/home/test"}, "thread-1", opener=open_rpc)
        self.assertEqual(status, "")

    def test_a_status_from_another_thread_is_never_loaded_proof(self):
        rpc = Mock()
        rpc.call.return_value = {"thread": {"id": "other", "status": {"type": "active"}}}
        with patch.object(PLC, "daemon_socket", return_value="/unused.sock"):
            status = CST.daemon_status({}, "target", opener=lambda *args, **kwargs: nullcontext(rpc))
        self.assertEqual(status, "")

    def test_one_answer_serves_the_next_caller_and_a_fresh_probe_asks_again(self):
        open_rpc = opener("idle")
        probe = CST.DaemonStatus({"HOME": "/home/test"}, opener=open_rpc)
        with patch.object(PLC, "daemon_socket", return_value="/tmp/app-server-control.sock"):
            self.assertTrue(probe.loaded("thread-1"))
            self.assertTrue(probe.loaded("thread-1"))
            self.assertEqual(len(open_rpc.made), 1)
            self.assertTrue(probe.loaded("thread-1", fresh=True))
            self.assertEqual(len(open_rpc.made), 2)

    def test_a_dead_thread_is_not_loaded(self):
        open_rpc = opener("notLoaded")
        probe = CST.DaemonStatus({"HOME": "/home/test"}, opener=open_rpc)
        with patch.object(PLC, "daemon_socket", return_value="/tmp/app-server-control.sock"):
            self.assertFalse(probe.loaded("thread-1"))
            self.assertFalse(probe.loaded("thread-1"))
            self.assertEqual(len(open_rpc.made), 1)

    def test_the_cache_holds_only_so_many_threads(self):
        open_rpc = opener("idle")
        probe = CST.DaemonStatus({"HOME": "/home/test"}, opener=open_rpc, max_entries=3)
        with patch.object(PLC, "daemon_socket", return_value="/tmp/app-server-control.sock"):
            for number in range(5):
                self.assertTrue(probe.loaded("thread-%d" % number))
            self.assertEqual(len(probe._cache), 3)
            self.assertEqual(len(open_rpc.made), 5)
            # The oldest answers went first:  asking for one again costs a daemon
            # conversation, while a kept answer still serves from the cache.
            self.assertTrue(probe.loaded("thread-0"))
            self.assertEqual(len(open_rpc.made), 6)
            self.assertTrue(probe.loaded("thread-4"))
            self.assertEqual(len(open_rpc.made), 6)

    def test_an_expired_answer_is_dropped_when_the_next_one_is_stored(self):
        open_rpc = opener("idle")
        probe = CST.DaemonStatus({"HOME": "/home/test"}, opener=open_rpc)
        probe._cache["thread-old"] = (0.0, "idle")
        with patch.object(PLC, "daemon_socket", return_value="/tmp/app-server-control.sock"):
            self.assertTrue(probe.loaded("thread-1"))
        self.assertNotIn("thread-old", probe._cache)
        self.assertIn("thread-1", probe._cache)

    def test_a_failed_probe_is_cached_as_no_answer(self):
        open_rpc = opener(None, error=RuntimeError("the daemon is down"))
        probe = CST.DaemonStatus({"HOME": "/home/test"}, opener=open_rpc)
        with patch.object(PLC, "daemon_socket", return_value="/tmp/app-server-control.sock"):
            self.assertFalse(probe.loaded("thread-1"))
            self.assertFalse(probe.loaded("thread-1"))
            self.assertEqual(len(open_rpc.made), 1)


class ServerTransportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.host_env = {"HOME": self.tmp.name, "PATH": "/usr/bin:/bin"}

    def test_the_transport_reads_the_profile_it_owns_and_asks_the_daemon(self):
        probe = CST.DaemonStatus(self.host_env, opener=opener("idle"))
        with patch.object(PLC, "codex_binary", return_value="/usr/local/bin/codex"):
            transport = CST.CodexServerChatTransport(env=self.host_env, status=probe)
        self.assertEqual(transport.binary, "/usr/local/bin/codex")
        self.assertEqual(str(transport.home), self.tmp.name)
        # The one-shot app-server of our own reads the profile this seat owns.
        with patch.object(CST.CT, "RPC") as rpc:
            transport.rpc_factory()
        self.assertEqual(
            rpc.call_args.kwargs["env"]["CODEX_HOME"], os.path.join(self.tmp.name, ".codex")
        )
        self.assertEqual(rpc.call_args.args[0], "/usr/local/bin/codex")

    def test_a_thread_the_daemon_calls_loaded_is_loaded_and_a_dead_one_is_not(self):
        probe = CST.DaemonStatus(self.host_env, opener=opener("idle"))
        with patch.object(PLC, "codex_binary", return_value="/usr/local/bin/codex"):
            transport = CST.CodexServerChatTransport(env=self.host_env, status=probe)
        with patch.object(PLC, "daemon_socket", return_value="/tmp/app-server-control.sock"):
            self.assertTrue(transport._is_loaded({"id": "thread-1"}))
        self.assertFalse(transport._is_loaded({}))
        self.assertFalse(transport._is_loaded({"id": ""}))

    def test_a_host_with_no_codex_program_has_a_transport_that_cannot_run(self):
        with patch.object(PLC, "codex_binary", return_value=""):
            transport = CST.CodexServerChatTransport(
                env=self.host_env, status=CST.DaemonStatus(self.host_env)
            )
        self.assertEqual(transport.binary, "")
        self.assertFalse(transport._prerequisites())


class ResumeTheClosedThreadTests(unittest.TestCase):
    """A chat the owner closed is `notLoaded`;  a wake loads it at the last check (AFC-1115)."""

    def setUp(self):
        self.thread = {"id": "thread-1", "cwd": "/work", "path": "/home/test/.codex/sessions/a.jsonl"}
        self.state = {"status": "notLoaded"}
        self.calls = []
        self.live = dict(self.thread)
        self.resume_reply = {"thread": {"id": "thread-1"}}
        self.open = 0  # daemon conversations open right now
        self.most_open = 0

        def call(method, params):
            self.calls.append(method)
            if method == "thread/read":
                return {"thread": {**self.live, "status": {"type": self.state["status"]}}}
            if method == "thread/resume":
                self.assertEqual(params, {"threadId": "thread-1", "excludeTurns": True})
                if isinstance(self.resume_reply, Exception):
                    raise self.resume_reply
                self.state["status"] = "idle"
                return self.resume_reply
            self.fail(method)

        @contextmanager
        def opener(*args, **kwargs):
            # A conversation of its own each time, as `codex app-server proxy` is one per call.
            daemon = Mock()
            daemon.call.side_effect = call
            self.open += 1
            self.most_open = max(self.most_open, self.open)
            try:
                yield daemon
            finally:
                self.open -= 1

        probe = CST.DaemonStatus({}, opener=opener)
        with patch.object(PLC, "codex_binary", return_value="/bin/true"):
            self.transport = CST.CodexServerChatTransport(env={"HOME": "/home/test"}, status=probe)
        socket_patch = patch.object(PLC, "daemon_socket", return_value="/unused.sock")
        socket_patch.start()
        self.addCleanup(socket_patch.stop)

    def test_a_check_counts_a_closed_thread_and_loads_nothing(self):
        # preflight and the receipt read check this way, before the router's permit.
        self.assertTrue(self.transport._is_loaded(self.thread))
        self.assertNotIn("thread/resume", self.calls)

    def test_the_last_check_loads_a_closed_thread_once(self):
        self.assertTrue(self.transport._is_loaded(self.thread, fresh=True))
        self.assertEqual(self.calls.count("thread/resume"), 1)
        # Loaded now:  the next check asks the daemon and resumes nothing.
        self.assertTrue(self.transport._is_loaded(self.thread, fresh=True))
        self.assertEqual(self.calls.count("thread/resume"), 1)
        self.assertEqual(self.most_open, 1, "never two daemon conversations at once")

    def test_a_loaded_thread_is_never_resumed(self):
        self.state["status"] = "idle"
        self.assertTrue(self.transport._is_loaded(self.thread, fresh=True))
        self.assertNotIn("thread/resume", self.calls)

    def test_no_answer_from_the_daemon_never_starts_a_resume(self):
        self.transport.status.status = lambda thread_id, fresh=False: ""
        for fresh in (False, True):
            self.assertFalse(self.transport._is_loaded(self.thread, fresh=fresh))
        self.assertNotIn("thread/resume", self.calls)

    def test_another_thread_or_rollout_in_the_daemon_is_not_loaded(self):
        for key, value in (("cwd", "/elsewhere"), ("path", "/other.jsonl"), ("id", "thread-2")):
            with self.subTest(key=key):
                self.calls.clear()
                self.live = {**self.thread, key: value}
                # The resume's own guard, reached directly:  the status read would already
                # refuse another id before it.
                self.assertFalse(self.transport._resume(self.thread))
                self.assertNotIn("thread/resume", self.calls)

    def test_an_archived_or_read_only_thread_is_not_loaded(self):
        for key in ("archived", "readOnly"):
            with self.subTest(key=key):
                self.calls.clear()
                self.live = {**self.thread, key: True}
                self.transport.status._cache.clear()
                self.assertFalse(self.transport._is_loaded(self.thread, fresh=True))
                self.assertNotIn("thread/resume", self.calls)

    def test_a_refusal_the_daemon_repeats_holds_the_thread_instead(self):
        for code in sorted(CST.PERMANENT_RESUME_REFUSALS):
            with self.subTest(code=code):
                self.state["status"] = "notLoaded"
                self.transport.status._cache.clear()
                self.resume_reply = PLC.RpcRejected("thread/resume", code)
                with self.assertRaisesRegex(CST.CT.InvalidThread, str(code)):
                    self.transport._is_loaded(self.thread, fresh=True)

    def test_a_refused_or_mismatched_resume_leaves_it_unloaded(self):
        for reply in (PLC.RpcRejected("thread/resume", -32603), {"thread": {"id": "thread-2"}}, {}):
            with self.subTest(reply=reply):
                self.state["status"] = "notLoaded"
                self.transport.status._cache.clear()
                self.resume_reply = reply
                self.assertFalse(self.transport._is_loaded(self.thread, fresh=True))

    def test_a_thread_someone_else_loaded_meanwhile_is_asked_after_the_conversation(self):
        # The status read said notLoaded;  by the resume's own read the owner has opened it.
        self.transport.status.status("thread-1")
        self.state["status"] = "idle"
        self.calls.clear()
        self.assertTrue(self.transport._resume(self.thread))
        self.assertNotIn("thread/resume", self.calls)
        self.assertEqual(self.calls, ["thread/read", "thread/read"])
        self.assertEqual(self.most_open, 1, "the second read waits for the first to close")

    def test_a_closed_thread_takes_the_queue_path_not_a_steer(self):
        submission = {"threadId": "thread-1", "input": [], "clientUserMessageId": "x"}
        self.assertIsNone(self.transport._active_delivery(self.thread, submission, lambda: True))
        self.assertEqual(self.calls, ["thread/read"])

    def test_a_successful_resume_needs_no_second_answer(self):
        def no_answer(thread_id, fresh=False):
            raise AssertionError("asked again")

        self.transport.status.loaded = no_answer
        self.assertTrue(self.transport._resume(self.thread))


class ActiveDeliveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        rollout = home / ".codex/sessions/test.jsonl"
        rollout.parent.mkdir(parents=True)
        rollout.touch()
        (home / ".codex/queue_1.sqlite").touch()
        self.sid = "11111111-1111-4111-8111-111111111111"
        self.binding = {
            "platform": "codex",
            "host": socket.gethostname(),
            "session_id": self.sid,
            "cwd": tmp.name,
        }
        self.thread = {"id": self.sid, "cwd": tmp.name, "path": str(rollout)}
        self.live = {
            **self.thread,
            "status": {"type": "active", "activeFlags": []},
            "canAcceptDirectInput": True,
        }
        self.replies = {
            "thread/read": {"thread": self.live},
            "thread/turns/list": {"data": [{"id": "turn-A", "status": "inProgress"}]},
            "turn/steer": {"turnId": "turn-A"},
        }
        self.calls = []
        self.queue = Mock()
        self.queue.request.side_effect = self.queue_call
        daemon = Mock()
        daemon.call.side_effect = self.daemon_call
        probe = CST.DaemonStatus({}, opener=lambda *args, **kwargs: nullcontext(daemon))
        with patch.object(PLC, "codex_binary", return_value="/bin/true"):
            self.transport = CST.CodexServerChatTransport(
                env={"HOME": tmp.name},
                rpc_factory=lambda: self.queue,
                status=probe,
            )
        self.socket = patch.object(PLC, "daemon_socket", return_value="/unused.sock")
        self.socket.start()
        self.addCleanup(self.socket.stop)

    def queue_call(self, method, params, **kwargs):
        self.calls.append(method)
        if method == "thread/read":
            return {"thread": {**self.thread, "status": {"type": "notLoaded"}}}
        if method == "thread/queue/add":
            return {
                "queuedSubmission": {
                    "id": "queued",
                    "clientUserMessageId": params["clientUserMessageId"],
                }
            }
        self.fail(method)

    def daemon_call(self, method, params):
        self.calls.append(method)
        if method == "thread/turns/list":
            self.assertEqual(
                params,
                {
                    "threadId": self.sid,
                    "limit": 1,
                    "sortDirection": "desc",
                    "itemsView": "notLoaded",
                },
            )
        if method == "turn/steer":
            self.assertEqual(
                params,
                {
                    "threadId": self.sid,
                    "expectedTurnId": "turn-A",
                    "input": [{"type": "text", "text": "test", "textElements": []}],
                    "clientUserMessageId": CST.CT.message_id(self.binding, "test"),
                },
            )
        reply = self.replies[method]
        if isinstance(reply, Exception):
            raise reply
        return reply(params) if callable(reply) else reply

    def close_the_thread(self):
        """The daemon holds the thread as `notLoaded` until `thread/resume` loads it."""
        self.live["status"] = {"type": "notLoaded"}

        def resume(params):
            self.assertEqual(params, {"threadId": self.sid, "excludeTurns": True})
            self.live["status"] = {"type": "idle"}
            return {"thread": {"id": self.sid}}

        self.replies["thread/resume"] = resume

    def test_a_closed_thread_is_loaded_after_the_permit_then_queued(self):
        self.close_the_thread()
        permits = []

        def permit():
            permits.append(list(self.calls))
            return True

        self.assertEqual(self.send(permit), "accepted")
        # The permit is asked twice (the steer check, then `send()` before the add):  nothing is
        # loaded before either.
        self.assertEqual(len(permits), 2)
        for seen in permits:
            self.assertNotIn("thread/resume", seen, "nothing is loaded before the permit")
        self.assertLess(self.calls.index("thread/resume"), self.calls.index("thread/queue/add"))
        self.assertEqual(self.calls.count("thread/resume"), 1)
        self.assertNotIn("turn/steer", self.calls)

    def test_a_refused_permit_never_loads_a_closed_thread(self):
        self.close_the_thread()
        self.assertEqual(self.send(lambda: False), "deferred")
        self.assertNotIn("thread/resume", self.calls)
        self.assertNotIn("thread/queue/add", self.calls)

    def test_a_resume_the_daemon_always_refuses_holds_the_wake(self):
        self.close_the_thread()
        self.replies["thread/resume"] = PLC.RpcRejected("thread/resume", -32601)
        self.assertEqual(self.send(), "held")
        self.assertIn("-32601", self.transport.hold_reason)
        self.assertNotIn("thread/queue/add", self.calls)
        # The reason is this thread's:  another worker's delivery neither sees nor clears it.
        other = []
        worker = threading.Thread(target=lambda: other.append(self.transport.hold_reason))
        worker.start()
        worker.join()
        self.assertEqual(other, [None])
        self.assertIn("-32601", self.transport.hold_reason)

    def send(self, permit=lambda: True):
        return self.transport.send(self.binding, "test", permit=permit, prefer_active=True)

    def test_exact_turn_steered_once_and_cached_absence_invalidated(self):
        key = self.transport._key(self.binding)
        self.transport._receipts[key] = (float("inf"), set(), set())
        self.assertEqual(self.send(), "steered")
        self.assertNotIn(key, self.transport._receipts)
        self.assertEqual(self.calls.count("turn/steer"), 1)
        self.assertNotIn("thread/queue/add", self.calls)

    def test_full_queue_allows_active_delivery_and_defers_idle_fallback(self):
        self.transport._mark_full(self.binding)
        self.assertEqual(self.transport.preflight(self.binding), "busy")
        self.assertEqual(self.transport.preflight(self.binding, prefer_active=True), "ready")
        self.assertEqual(self.send(), "steered")
        self.live["status"] = {"type": "idle"}
        self.assertEqual(self.send(), "deferred")
        self.assertNotIn("thread/queue/add", self.calls)

    def test_idle_approval_or_unsupported_client_uses_durable_queue(self):
        for change in (
            {"status": {"type": "idle"}},
            {"status": {"type": "active", "activeFlags": ["waitingOnApproval"]}},
            {"canAcceptDirectInput": False},
        ):
            with self.subTest(change=change), patch.dict(self.live, change):
                self.calls.clear()
                self.assertEqual(self.send(), "accepted")
                self.assertIn("thread/queue/add", self.calls)
                self.assertNotIn("turn/steer", self.calls)

    def test_binding_changes_or_missing_active_turn_defer_both_writes(self):
        for key, value in (
            ("id", "other"),
            ("path", "other"),
            ("cwd", "other"),
            ("archived", True),
            ("readOnly", True),
        ):
            with self.subTest(key=key), patch.dict(self.live, {key: value}):
                self.assertEqual(self.send(), "deferred")
        self.replies["thread/turns/list"] = {"data": []}
        self.assertEqual(self.send(), "deferred")
        self.assertNotIn("thread/queue/add", self.calls)
        self.assertNotIn("turn/steer", self.calls)

    def test_failed_or_raised_permit_never_uses_fallback(self):
        for permit in (None, Mock(return_value=False), Mock(side_effect=TimeoutError)):
            with self.subTest(permit=permit):
                self.assertEqual(self.send(permit), "deferred")
        self.assertNotIn("thread/queue/add", self.calls)
        self.assertNotIn("turn/steer", self.calls)

    def test_explicit_protocol_rejection_falls_back_only_with_new_permit(self):
        for method in ("thread/turns/list", "turn/steer"):
            with (
                self.subTest(method=method),
                patch.dict(self.replies, {method: PLC.RpcRejected(method, -32601)}),
            ):
                self.calls.clear()
                self.assertEqual(self.send(Mock(side_effect=[True, False])), "deferred")
                self.assertNotIn("thread/queue/add", self.calls)
                self.assertEqual(self.send(), "accepted")
                self.assertEqual(self.calls.count("thread/queue/add"), 1)

    def test_missing_or_ambiguous_steer_reply_never_queues_or_steers_again(self):
        for reply in ({}, {"turnId": "other"}, TimeoutError(), PLC.RpcError("bad reply")):
            with self.subTest(reply=reply), patch.dict(self.replies, {"turn/steer": reply}):
                self.calls.clear()
                self.assertEqual(self.send(), "unknown")
                self.assertEqual(self.calls.count("turn/steer"), 1)
                self.assertNotIn("thread/queue/add", self.calls)
