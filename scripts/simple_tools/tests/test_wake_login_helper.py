"""The Mac wake helper (AFC-1088):  the ssh side hands a login-session platform's request to the
helper, falls back when no helper takes it, and treats every unclear end after the handover as
final;  the helper runs only the fixed delivery, only for its own account, only for a platform
whose table entry needs the login session.  Real Unix sockets in a private temporary home."""

from __future__ import annotations

import io
import json
import os
import plistlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from simple_tools import claude_wake as CW
from simple_tools import wake_login_helper as H
from simple_tools import wake_router as WR
from simple_tools import wake_service as SVC
from simple_tools import zcode_wake as ZC
from simple_tools.tests.test_zcode_wake import SID as ZC_SID
from simple_tools.tests.test_zcode_wake import Base as ZCBase

CLAUDE_SID = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"
MM_SID = "mvs_" + "ab" * 16


def request(platform="claude", session=CLAUDE_SID, wake_id="w1-abcdef"):
    body = {
        "target": {"session_id": session, "letter": "II", "host": "mac", "generation": 2},
        "wake": {"wake_id": wake_id, "message_id": 7, "channel": "c", "topic": "t"},
    }
    if platform != "claude":
        body["platform"] = platform
    return body


def answered(req, outcome="completed", route="resume", code=""):
    return CW._answer(req, WR.Delivery(outcome, route, ack="confirmed", code=code))


class HomeCase(unittest.TestCase):
    def setUp(self) -> None:
        # A short private home:  a Unix socket path has a length limit.
        tmp = tempfile.TemporaryDirectory(prefix="wh", dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        os.chmod(self.home, 0o700)
        self.env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}
        self.ran: list[tuple[dict, dict]] = []
        self.reply = None

    def run_stub(self, req, env, wait):
        self.ran.append((req, dict(env)))
        return self.reply(req) if self.reply else answered(req)

    def start(self, run=None, uid=None) -> H.Helper:
        helper = H.Helper(self.env, run or self.run_stub, uid=uid, log=io.StringIO())
        helper.bind()
        thread = threading.Thread(target=helper.serve, kwargs={"reload_check": 3600}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(helper.stop.set)
        return helper

    def fake_listener(self, behave):
        """A listener on the helper's socket that does what `behave(conn)` does, once."""
        WR.private_dir(H.folder(self.env))  # refuses a symlinked folder
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(H.socket_path(self.env)))
        server.listen(1)
        self.addCleanup(server.close)

        def once():
            conn, _ = server.accept()
            with conn:
                behave(conn)

        threading.Thread(target=once, daemon=True).start()


class TableTests(unittest.TestCase):
    def test_claude_and_zcode_need_the_login_session(self):
        # Both keep their login in the OS credential store, which the ssh session cannot read.
        flagged = {seat for seat, entry in SVC.BUILDERS.items() if entry.login_session}
        self.assertEqual(flagged, {"CLAUDE", "ZC"})

    def test_minimax_never_asks_the_helper(self):
        with (
            patch.object(H, "forward") as fwd,
            patch.object(CW, "_dispatch", return_value={"ok": 1}),
        ):
            self.assertEqual(
                CW._handle(request("minimax", MM_SID), {"HOME": "/nonexistent"}), {"ok": 1}
            )
        fwd.assert_not_called()

    def test_zcode_asks_the_helper_first(self):
        answer = {"delivery": {"outcome": "delivered", "route": "login:resume"}}
        with (
            patch.object(H, "forward", return_value=answer) as fwd,
            patch.object(CW, "_dispatch") as dispatch,
        ):
            self.assertEqual(
                CW._handle(request("zcode", ZC_SID), {"HOME": "/nonexistent"}), answer
            )
        fwd.assert_called_once()
        dispatch.assert_not_called()

    def test_zcode_runs_over_ssh_when_no_helper_takes_it(self):
        with (
            patch.object(H, "forward", return_value=None) as fwd,
            patch.object(CW, "_dispatch", return_value={"ok": 1}) as dispatch,
        ):
            self.assertEqual(
                CW._handle(request("zcode", ZC_SID), {"HOME": "/nonexistent"}), {"ok": 1}
            )
        fwd.assert_called_once()
        dispatch.assert_called_once()

    def test_the_helper_child_never_asks_the_helper_again(self):
        with (
            patch.object(H, "forward") as fwd,
            patch.object(CW, "_dispatch", return_value={"ok": 1}),
        ):
            env = {"HOME": "/nonexistent", H.CHILD_FLAG: "1"}
            self.assertEqual(CW._handle(request("zcode", ZC_SID), env), {"ok": 1})
        fwd.assert_not_called()


class FallbackTests(HomeCase):
    def test_no_socket_runs_the_delivery_here(self):
        with patch.object(CW, "_dispatch", return_value={"here": True}) as dispatch:
            self.assertEqual(CW._handle(request(), self.env), {"here": True})
        dispatch.assert_called_once()

    def test_a_stale_socket_nobody_answers_falls_back(self):
        place = H.folder(self.env)
        WR.private_dir(place)
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(str(H.socket_path(self.env)))
        stale.close()  # the file stays, nobody listens:  a session that ended
        self.assertIsNone(H.forward(request(), self.env))
        with patch.object(CW, "_dispatch", return_value={"here": True}):
            self.assertEqual(CW._handle(request(), self.env), {"here": True})

    def test_a_plain_file_in_the_socket_place_is_not_a_helper(self):
        place = H.folder(self.env)
        WR.private_dir(place)
        H.socket_path(self.env).write_text("x")
        self.assertIsNone(H.forward(request(), self.env))

    def test_a_listener_that_never_says_ready_gets_nothing_and_falls_back(self):
        seen: list[bytes] = []
        self.fake_listener(lambda conn: seen.append(conn.recv(65536)))
        self.assertIsNone(H.forward(request(), self.env))
        time.sleep(0.2)
        self.assertEqual(seen, [b""])

    def test_another_account_is_turned_away_before_anything_is_sent(self):
        self.start(uid=os.getuid() + 1)
        self.assertIsNone(H.forward(request(), self.env))
        self.assertEqual(self.ran, [])

    def test_the_helpers_own_child_delivers_itself(self):
        self.start()
        env = {**self.env, H.CHILD_FLAG: "1"}
        with patch.object(CW, "_dispatch", return_value={"here": True}) as dispatch:
            self.assertEqual(CW._handle(request(), env), {"here": True})
        dispatch.assert_called_once()
        self.assertEqual(self.ran, [])


class HandoverTests(HomeCase):
    def test_a_listening_helper_runs_it_once_and_the_route_says_login(self):
        self.start()
        with patch.object(CW, "_dispatch") as dispatch:
            answer = CW._handle(request(), self.env)
        dispatch.assert_not_called()
        self.assertEqual(len(self.ran), 1)
        self.assertEqual(answer["delivery"]["outcome"], "completed")
        self.assertEqual(answer["delivery"]["route"], "login:resume")
        self.assertEqual(answer["wake_id"], "w1-abcdef")

    def test_the_request_reaches_the_helper_unchanged(self):
        self.start()
        sent = request()
        sent["turn"] = {"contract": "x", "id": "t", "riders": []}
        H.forward(sent, self.env)
        self.assertEqual(self.ran[0][0], sent)

    def test_a_drop_after_the_handover_is_final(self):
        def take_and_drop(conn):
            conn.sendall(H.READY)
            conn.recv(65536)

        self.fake_listener(take_and_drop)
        with patch.object(CW, "_dispatch") as dispatch:
            answer = CW._handle(request(), self.env)
        dispatch.assert_not_called()
        self.assertEqual(answer["delivery"]["outcome"], "refused")
        self.assertEqual(answer["delivery"]["code"], H.HELPER_LOST)

    def test_an_answer_about_another_wake_is_final(self):
        self.reply = lambda req: answered(request(wake_id="w9-zzzzzz"))
        self.start()
        answer = H.forward(request(), self.env)
        self.assertEqual(answer["delivery"]["code"], H.HELPER_LOST)

    def test_the_helper_refuses_a_platform_that_does_not_need_it(self):
        helper = self.start()
        sent = request("minimax", MM_SID)
        reply = helper.deliver(dict(sent))
        self.assertEqual(reply["delivery"]["outcome"], "refused")
        self.assertEqual(reply["delivery"]["code"], H.NOT_FOR_PLATFORM)
        self.assertIsNone(H.forward(sent, self.env), "the refusal reaches the caller, which falls back")
        self.assertEqual(self.ran, [])

    def test_a_not_for_platform_answer_about_another_wake_is_final(self):
        self.reply = lambda req: CW._answer(
            request(wake_id="w9-zzzzzz"), WR.Delivery("refused", "login", code=H.NOT_FOR_PLATFORM)
        )
        self.start()
        answer = H.forward(request(), self.env)
        self.assertEqual(answer["delivery"]["code"], H.HELPER_LOST)

    def test_a_helper_that_turns_the_platform_away_falls_back_to_ssh(self):
        # A helper whose table is older than the caller's refuses before running anything, so the
        # caller delivers it itself, as it would with no helper.
        self.reply = lambda req: CW._answer(
            req, WR.Delivery("refused", "login", code=H.NOT_FOR_PLATFORM)
        )
        self.start()
        self.assertIsNone(H.forward(request(), self.env))
        with patch.object(CW, "_dispatch", return_value={"here": True}) as dispatch:
            self.assertEqual(CW._handle(request(), self.env), {"here": True})
        dispatch.assert_called_once()

    def test_the_wait_comes_from_the_requested_seats_own_settings(self):
        from simple_tools import wake_settings as WS

        seen = []

        def settings(seat, defaults, path):
            seen.append((seat, path.parent.name))
            return {"resume_timeout_seconds": {"ZC": 1200, "CLAUDE": 600}[seat]}

        with patch.object(WS, "read_once", side_effect=settings):
            zc = H._wait_seconds(self.env, request("zcode", ZC_SID))
            claude = H._wait_seconds(self.env, request())
        self.assertEqual(zc, 1200 + H.WAIT_MARGIN_SECONDS)
        self.assertEqual(claude, 600 + H.WAIT_MARGIN_SECONDS)
        self.assertEqual([seat for seat, _ in seen], ["ZC", "CLAUDE"])
        self.assertEqual(seen[0][1], ZC.state_dir(self.env).name)

    def test_a_bad_request_runs_nothing(self):
        self.start()
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.connect(str(H.socket_path(self.env)))
        self.assertTrue(H._read_ready(conn))
        conn.sendall(b'{"a": 1, "a": 2}')
        conn.shutdown(socket.SHUT_WR)
        reply = json.loads(H._read_all(conn))
        conn.close()
        self.assertEqual(reply["delivery"]["code"], CW.BAD_REQUEST)
        self.assertEqual(self.ran, [])

    def test_a_runner_that_raises_is_final(self):
        def boom(req, env, wait):
            raise RuntimeError("x")

        self.start(run=boom)
        answer = H.forward(request(), self.env)
        self.assertEqual(answer["delivery"]["outcome"], "refused")
        self.assertEqual(answer["delivery"]["code"], "helper-error-RuntimeError")
        self.assertEqual(answer["delivery"]["route"], "login", "the helper's own route is not prefixed twice")

    def test_a_refusal_the_helper_could_not_read_is_never_ran_not_lost(self):
        self.reply = lambda req: CW._answer(None, WR.Delivery("refused", code=CW.BAD_REQUEST))
        self.start()
        answer = H.forward(request(), self.env)
        self.assertEqual(answer["delivery"]["code"], CW.BAD_REQUEST)
        self.assertEqual(answer["wake_id"], "w1-abcdef")

    def test_the_child_gets_less_time_than_the_ssh_side_waits(self):
        waits = []

        def note(req, env, wait):
            waits.append(wait)
            return answered(req)

        self.start(run=note)
        H.forward(request(), self.env)
        self.assertEqual(waits, [H._wait_seconds(self.env, request()) - H.CHILD_SLACK_SECONDS])

    def test_login_routes(self):
        self.assertEqual(H._login_route(""), "login")
        self.assertEqual(H._login_route("login"), "login")
        self.assertEqual(H._login_route("login:socket"), "login:socket")
        self.assertEqual(H._login_route("resume"), "login:resume")

    def test_ping_answers_without_running_anything(self):
        self.start()
        answer = H.ping(self.env)
        self.assertEqual(answer["helper"], "pong")
        self.assertEqual(self.ran, [])

    def test_the_socket_and_its_folder_are_private(self):
        self.start()
        self.assertEqual(os.stat(H.folder(self.env)).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(H.socket_path(self.env)).st_mode & 0o777, 0o600)

    def test_it_exits_when_the_checkout_moves_and_it_is_idle(self):
        helper = H.Helper(self.env, self.run_stub, log=io.StringIO())
        helper.bind()
        stamps = iter([(1.0,), (2.0,)])
        with patch.object(H, "_source_stamp", side_effect=lambda: next(stamps)):
            started = time.monotonic()
            self.assertEqual(helper.serve(reload_check=0), 0)
        self.assertLess(time.monotonic() - started, 10)

    def test_serve_refuses_outside_the_login_session(self):
        out = io.StringIO()
        with patch.object(H, "launch_session", return_value="Background"):
            self.assertEqual(H.serve(self.env, out), 2)
        self.assertFalse(H.socket_path(self.env).exists())

    def test_serve_leaves_a_live_helper_alone(self):
        self.start()
        out = io.StringIO()
        with patch.object(H, "launch_session", return_value=H.LOGIN_SESSION):
            self.assertEqual(H.serve(self.env, out), 0)
        self.assertEqual(H.ping(self.env)["helper"], "pong")


class RealChildTests(HomeCase):
    """The real child:  `simple-chat wake-deliver` of this checkout, started by the helper, with
    nothing faked.  With no registry here the Claude delivery stops at its recheck, so no turn
    runs, and the answer still comes back through the helper, labelled `login:`."""

    def test_the_fixed_delivery_runs_as_the_helpers_child(self):
        self.start(run=H.run_child)
        answer = H.forward(request(), self.env)
        self.assertIsNotNone(answer)
        self.assertEqual(answer["wake_id"], "w1-abcdef")
        self.assertEqual(answer["session_id"], CLAUDE_SID)
        self.assertIn(answer["delivery"]["outcome"], WR.OUTCOMES)
        route = answer["delivery"]["route"]
        self.assertTrue(route == "login" or route.startswith(H.ROUTE_PREFIX), answer)
        self.assertFalse(answer["delivery"]["code"].startswith("helper-"), answer)
        self.assertEqual(H._CHILDREN, set(), "a finished child is no longer tracked")


def _gone(pid: int, seconds: float = 5.0) -> bool:
    """Whether a process has ended:  gone, or a zombie waiting for its new parent to reap it."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        if _state(pid).startswith("Z"):
            return True
        time.sleep(0.1)
    return False


def _state(pid: int) -> str:
    """A process's state letter:  /proc on Linux, ps where there is no /proc (macOS)."""
    try:
        with open("/proc/%d/stat" % pid, encoding="utf-8") as handle:
            return handle.read().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        pass
    try:
        done = subprocess.run(
            ["ps", "-o", "state=", "-p", str(pid)],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip()


def _stop_group(child: subprocess.Popen) -> None:
    """Test cleanup:  kill the child's whole group, even after an interrupted run, then reap it."""
    if child.returncode is None:
        try:
            os.killpg(child.pid, 9)
        except OSError:
            pass
    try:
        child.wait(5)
    except subprocess.TimeoutExpired:
        pass


class ShutdownTests(HomeCase):
    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(H._SHUTTING_DOWN.clear)

    def test_shutdown_stops_every_tracked_child_group(self):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
        )
        self.addCleanup(_stop_group, child)
        with H._CHILDREN_LOCK:
            H._CHILDREN.add(child)
        self.addCleanup(H._CHILDREN.discard, child)
        self.assertEqual(H.terminate_children(grace=5), 1)
        self.assertIsNotNone(child.poll())

    def test_one_childs_failure_does_not_spare_the_others(self):
        children = []
        for _ in range(2):
            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
            )
            self.addCleanup(_stop_group, child)
            self.addCleanup(H._CHILDREN.discard, child)
            children.append(child)
        with H._CHILDREN_LOCK:
            H._CHILDREN.update(children)
        real = H._signal_group

        def refuse_first(child, number):
            if child is children[0]:
                raise PermissionError("refused")
            real(child, number)

        with patch.object(H, "_signal_group", refuse_first):
            with self.assertRaises(RuntimeError):
                H.terminate_children(grace=2)
        self.assertIsNotNone(children[1].poll(), "the second child was still stopped")

    def test_shutdown_kills_a_descendant_that_outlives_its_leader(self):
        # The leader exits on TERM;  its grandchild ignores TERM and must still be killed.
        script = (
            "import os, signal, subprocess, sys, time\n"
            "kid = subprocess.Popen([sys.executable, '-c', "
            "'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "print(flush=True); time.sleep(60)'], stdout=subprocess.PIPE)\n"
            "kid.stdout.readline()\n"
            "print(kid.pid, flush=True)\n"
            "time.sleep(60)\n"
        )
        child = subprocess.Popen(
            [sys.executable, "-c", script], stdout=subprocess.PIPE, text=True, start_new_session=True
        )
        self.addCleanup(_stop_group, child)
        grandchild = int(child.stdout.readline())
        child.stdout.close()
        with H._CHILDREN_LOCK:
            H._CHILDREN.add(child)
        self.addCleanup(H._CHILDREN.discard, child)
        H.terminate_children(grace=2)
        self.assertTrue(_gone(grandchild), "the grandchild outlived the shutdown")

    def test_serve_restores_the_callers_sigterm_handler(self):
        def mine(*_):
            return None

        before = H.signal.signal(H.signal.SIGTERM, mine)
        self.addCleanup(H.signal.signal, H.signal.SIGTERM, before)
        with (
            patch.object(H, "launch_session", return_value=H.LOGIN_SESSION),
            patch.object(H, "ping", return_value=None),
            patch.object(H.Helper, "serve", lambda self, **_: 0),
        ):
            self.assertEqual(H.serve(self.env, io.StringIO()), 0)
        self.assertIs(H.signal.getsignal(H.signal.SIGTERM), mine)

    def test_a_reaped_child_is_never_signalled(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
        child.wait(10)
        with patch.object(H.os, "killpg") as killpg:
            H._signal_group(child, H.signal.SIGTERM)
        killpg.assert_not_called()

    def test_no_child_starts_once_shutdown_began(self):
        H._SHUTTING_DOWN.set()
        answer = H.run_child(request(), self.env, 30)
        self.assertEqual(answer["delivery"]["outcome"], "busy")
        self.assertEqual(answer["delivery"]["code"], "helper-stopping")

    def test_one_connection_that_fails_does_not_end_the_helper(self):
        helper = self.start()
        with patch.object(helper, "answer", side_effect=RuntimeError("x")):
            conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            conn.connect(str(H.socket_path(self.env)))
            conn.close()
            time.sleep(1.5)
        self.assertEqual(H.ping(self.env)["helper"], "pong")
        # The ping's own worker may still be in its finally block:  give it a moment.
        deadline = time.monotonic() + 5
        while helper.active and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(helper.active, 0)


class PlistTests(HomeCase):
    def test_the_agent_runs_only_the_helper_in_the_login_session(self):
        data = plistlib.loads(H.plist(self.env, "/x/simple-chat"))
        self.assertEqual(data["Label"], H.LABEL)
        self.assertEqual(data["ProgramArguments"], ["/x/simple-chat", "wake-helper", "serve"])
        self.assertEqual(data["LimitLoadToSessionType"], "Aqua")
        self.assertTrue(data["RunAtLoad"])
        self.assertTrue(data["KeepAlive"])
        self.assertNotIn("Sockets", data)

    def test_install_writes_the_plist_and_only_prints_launchctl(self):
        out = io.StringIO()
        self.assertEqual(H.install(self.env, out), 0)
        written = plistlib.loads(H.plist_path(self.env).read_bytes())
        self.assertEqual(written["Label"], H.LABEL)
        self.assertIn("launchctl bootstrap gui/%d " % os.getuid(), out.getvalue())
        out = io.StringIO()
        self.assertEqual(H.uninstall(self.env, out), 0)
        self.assertFalse(H.plist_path(self.env).exists())
        self.assertIn("launchctl bootout gui/%d/%s" % (os.getuid(), H.LABEL), out.getvalue())

    def test_only_the_launch_agent_itself_is_the_login_session(self):
        self.assertEqual(H.launch_session({"XPC_SERVICE_NAME": H.LABEL}), H.LOGIN_SESSION)
        self.assertEqual(H.launch_session({"XPC_SERVICE_NAME": "0"}), "unknown")
        self.assertEqual(H.launch_session({}), "unknown")

    def test_simple_chat_dispatches_the_helper_verb(self):
        done = subprocess.run(
            [sys.executable, CW.gate_script(), "wake-helper", "no-such-verb"],
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("usage: simple-chat wake-helper", done.stdout)


class ZCodeDataDirTests(ZCBase):
    def test_the_data_folder_reaches_the_child(self):
        data = self.tmp / "external"
        (data / ".zcode").mkdir(parents=True)
        delivery = self._deliver_local(config={"zcode_data_dir": str(data)})
        self.assertEqual(delivery.outcome, "sent")
        self.assertEqual(self.calls_kwargs[0]["env"]["ZCODE_DATA_BASE_DIR"], str(data))

    def test_without_the_fact_the_child_has_no_data_folder(self):
        self._deliver_local()
        self.assertNotIn("ZCODE_DATA_BASE_DIR", self.calls_kwargs[0]["env"])

    def test_a_disk_not_mounted_yet_runs_nothing_and_may_retry(self):
        delivery = self._deliver_local(config={"zcode_data_dir": str(self.tmp / "not-mounted")})
        self.assertEqual(delivery.outcome, "failed")
        self.assertEqual(delivery.code, "zcode-data-dir-missing")
        self.assertEqual(self.calls, [])
        self.assertIn("zcode-data-dir-missing", ZC.NEVER_RAN)


if __name__ == "__main__":
    unittest.main()
