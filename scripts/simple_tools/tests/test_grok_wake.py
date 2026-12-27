"""GROK's last mile.  grok-drive and the registry are fakes:  no test prompts a live chat."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from simple_tools import grok_wake as GW
from simple_tools import wake_router as WR
from simple_tools import wake_service as SVC

# Fixtures are synthetic on purpose:  no real session id and no real home path.
SID = "00000000-0000-4000-8000-000000000001"
BODY = "THE-MESSAGE-BODY-MUST-NOT-TRAVEL"
SUMMARY = "THE-TRANSCRIPT-SUMMARY-MUST-NOT-TRAVEL"
CWD = "/tmp/fixture-apps/lanes/example"


def request(host: str = "mac", generation: object = 2, **wake_over) -> dict:
    wake = {
        "wake_id": "w-1",
        "message_id": 639615408,
        "channel": "Work-In-Progress",
        "topic": "AFC-694 Operator cross-platform coordination",
        "sender": "Claude",
        "dm": False,
        "zulip_link": "https://example.invalid/m/1",
        "letter": "BB",
        "link_note": WR.LINK_NOTES["session-id"],
        "excerpt": BODY,
        "content": BODY,
        "body": BODY,
    }
    wake.update(wake_over)
    return {
        "platform": "grok-leader",
        "target": {"session_id": SID, "letter": "BB", "host": host, "generation": generation},
        "wake": wake,
    }


def held() -> dict:
    return {
        "found": True,
        "seat": "GROK",
        "native_session_id": SID,
        "label": "BB",
        "generation": 2,
        "verified_host": "mac",
        "state": "active",
    }


class Drive:
    """The grok-drive boundary:  list, then prompt only if the test's chat is idle."""

    def __init__(self, sessions: list[dict], prompt: dict | None = None) -> None:
        self.sessions = sessions
        self.prompt = {"queued": True, "ok": True} if prompt is None else prompt
        self.calls: list[list[str]] = []
        self.fail_on: str | None = None

    def __call__(self, argv: list[str], timeout: float) -> tuple[int, str, str]:
        self.calls.append(list(argv))
        kind = argv[2]
        if kind == self.fail_on:
            raise subprocess.TimeoutExpired(argv, timeout)
        if kind == "list":
            payload = {
                "ok": True,
                "count": len(self.sessions),
                "sessions": self.sessions,
                "complete": True,
            }
            return 0, json.dumps(payload), ""
        if kind == "prompt":
            return 0, json.dumps(self.prompt), ""
        raise AssertionError(kind)

    def prompted(self) -> list[str] | None:
        for argv in self.calls:
            if argv[2] == "prompt":
                return argv
        return None


def row(state: str = "idle", **over) -> dict:
    base = {
        "sessionId": SID,
        "live": True,
        "turnState": state,
        "cwd": CWD,
        "lastTurnSummary": SUMMARY,
        "title": "BB: Operator Wake Help",
    }
    base.update(over)
    return base


class GrokWake(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="grok-wake-")
        # A host that is configured to reach the registry:  a call that raises is an outage.
        self.env = {
            "HOME": self.tmp,
            "SIMPLE_TOOLS_OPERATOR_REGISTRY_URL": "http://127.0.0.1:9",
            "SIMPLE_TOOLS_OPERATOR_REGISTRY_KEY": "registry-" + "0" * 16,
        }
        self.registry = mock.Mock(return_value=held())
        patcher = mock.patch.object(WR.registry_api, "call", self.registry)
        patcher.start()
        self.addCleanup(patcher.stop)

    def deliver(self, body: dict | None = None, drive: Drive | None = None, **kw):
        drive = drive or Drive([row()])
        answer = GW.deliver_request(body if body is not None else request(), env=self.env, runner=drive, **kw)
        return drive, answer

    def test_the_builder_line_matches_the_module(self) -> None:
        entry = SVC.BUILDERS["GROK"]
        self.assertEqual(
            (entry.platform, entry.module, entry.function, entry.handler, entry.session_re),
            ("grok-leader", "simple_tools.grok_wake", "router_platform", "deliver_request",
             SVC.UUID_SESSION),
        )
        self.assertEqual(GW.SEAT, "GROK")
        self.assertEqual(GW.SESSION_RE.pattern, entry.session_re)
        self.assertIsNotNone(GW.SESSION_RE.fullmatch(SID))
        self.assertIsNone(GW.SESSION_RE.fullmatch("sess_" + SID))
        ready = SVC.prepare("GROK", entry, self.env)
        self.assertLessEqual(set(WR.ROUTER_DEFAULTS), set(ready.defaults))
        self.assertLessEqual(GW.NEVER_RAN, ready.never_ran)
        self.assertIs(ready.defaults["delivery_enabled"], False)
        platform = GW.router_platform(self.env, ready.defaults)
        self.assertEqual(
            (platform.seat, platform.platform, platform.mention, platform.target_re.pattern),
            ("GROK", "grok-leader", "Grok", entry.session_re),
        )

    def test_only_a_mac_host_is_sent_over_ssh(self) -> None:
        settings = dict(GW.DEFAULTS, mac_ssh="mac-host")
        platform = GW.router_platform(self.env, settings)
        target = WR.Target(SID, letter="BB", host="mac", generation=2)
        wake = WR.Wake("w-1", message_id=1)
        remote = mock.Mock(return_value=WR.Delivery("sent", "ssh:grok-drive", ack="queued"))
        with mock.patch.object(GW.CW, "deliver_remote", remote):
            sent = platform.deliver(target, wake)
            local = platform.deliver(WR.Target(SID, letter="BB", host="server", generation=2), wake)
            refused = platform.deliver(WR.Target(SID, letter="BB", host="cloud", generation=2), wake)
        self.assertEqual((sent.outcome, sent.ack), ("sent", "queued"))
        remote.assert_called_once_with(self.env, settings, target, wake, platform="grok-leader")
        # No active row in this fixture: the server path runs here and does not ssh.
        self.assertEqual((local.outcome, local.code), ("busy", "tui-not-attached"))
        self.assertEqual((refused.outcome, refused.code), ("refused", "unknown-host"))
        self.assertIn("unknown-host", GW.NEVER_RAN)

    def test_an_idle_chat_is_prompted_with_metadata_and_the_ids_come_back_exact(self) -> None:
        drive, answer = self.deliver()
        self.assertEqual(
            (answer["wake_id"], answer["session_id"], answer["generation"]), ("w-1", SID, 2)
        )
        self.assertIs(type(answer["generation"]), int)
        self.assertEqual(
            (answer["delivery"]["outcome"], answer["delivery"]["ack"], answer["delivery"]["route"]),
            ("sent", "unknown", "grok-drive"),
        )
        self.registry.assert_called_once()
        _env, op, params = self.registry.call_args.args
        self.assertEqual(op, "resolve")
        self.assertEqual(params, {"platform": "grok-leader", "letter": "BB", "generation": 2})
        prompted = drive.prompted()
        self.assertIsNotNone(prompted)
        assert prompted is not None
        self.assertEqual(prompted[2:8], ["prompt", "--session-id", SID, "--cwd", CWD, "--prompt"])
        self.assertEqual(prompted[-2:], ["--from-name", "wake-router"])
        for flag in ("--queue", "--self", "--wait", "--await-reply"):
            self.assertNotIn(flag, prompted)
        text = prompted[prompted.index("--prompt") + 1]
        self.assertIn("639615408", text)
        self.assertIn(WR.LINK_NOTES["session-id"], text)
        self.assertIn("AFC-694 Operator cross-platform coordination", text)
        self.assertNotIn(BODY, text)
        self.assertNotIn(SUMMARY, text)
        self.assertNotIn("excerpt", text)
        joined = "\n".join(prompted)
        self.assertNotIn(BODY, joined)
        self.assertNotIn(SUMMARY, joined)
        self.assertEqual([call[2] for call in drive.calls], ["list", "prompt"])
        self.assertTrue(str(drive.calls[0][1]).endswith("grok-drive.py"))
        self.assertIn(self.tmp, drive.calls[0][1])

    def test_secret_shaped_metadata_is_withheld_from_the_prompt(self) -> None:
        secret = "ghp_" + "a1B2" * 9
        body = request(topic="deploy " + secret, sender=secret, channel=secret)
        body["wake"]["zulip_link"] = "https://example.invalid/m/1?t=" + secret
        drive, answer = self.deliver(body)
        self.assertEqual(answer["delivery"]["outcome"], "sent")
        prompted = drive.prompted()
        assert prompted is not None
        self.assertNotIn(secret, "\n".join(prompted))
        self.assertIn(WR.secretscan.WITHHELD, prompted[prompted.index("--prompt") + 1])

    def test_a_queued_acceptance_counts_even_when_ok_is_absent(self) -> None:
        _drive, answer = self.deliver(drive=Drive([row()], {"queued": True}))
        self.assertEqual(answer["delivery"]["outcome"], "sent")

    def test_registry_is_read_before_any_drive_call(self) -> None:
        order: list[str] = []

        def call(*_args, **_kwargs):
            order.append("registry")
            return held()

        def runner(argv, timeout):
            order.append(argv[2])
            return Drive([row()])(argv, timeout)

        self.registry.side_effect = call
        GW.deliver_request(request(), env=self.env, runner=runner)
        self.assertEqual(order, ["registry", "list", "prompt"])

    def test_a_released_chat_is_not_prompted(self) -> None:
        self.registry.return_value = {**held(), "generation": 9}
        drive, answer = self.deliver()
        self.assertEqual((answer["delivery"]["outcome"], answer["delivery"]["code"]),
                         ("refused", WR.RELEASED))
        self.assertEqual(drive.calls, [])
        self.assertIn(WR.RELEASED, WR.NEVER_RAN)

    def test_a_registry_that_cannot_be_read_does_not_prompt(self) -> None:
        self.registry.side_effect = OSError("down")
        drive, answer = self.deliver()
        self.assertEqual(answer["delivery"],
                         {"outcome": "busy", "route": "", "ack": "unknown", "code": "registry-unavailable", "note": ""})
        self.assertEqual(drive.calls, [])

    def test_a_raised_registry_call_on_an_unconfigured_host_fails_closed(self) -> None:
        """A host with no registry key cannot be retried into working:  it is a deployment
        fault, and nothing is prompted."""
        self.registry.side_effect = OSError("down")
        env = {"HOME": self.tmp, "SIMPLE_TOOLS_OPERATOR_REGISTRY_URL": "http://127.0.0.1:9"}
        drive = Drive([row()])
        answer = GW.deliver_request(request(), env=env, runner=drive)
        self.assertEqual(answer["delivery"]["code"], WR.NOT_CONFIGURED)
        self.assertEqual(answer["delivery"]["outcome"], "failed")
        self.assertEqual(drive.calls, [])

    def test_a_registry_with_no_key_is_not_configured(self) -> None:
        self.registry.return_value = {"error": "no key", "code": "not_configured"}
        drive, answer = self.deliver()
        self.assertEqual(answer["delivery"]["code"], WR.NOT_CONFIGURED)
        self.assertEqual(answer["delivery"]["outcome"], "failed")
        self.assertEqual(drive.calls, [])

    def test_another_host_is_refused_before_the_registry(self) -> None:
        drive, answer = self.deliver(request(host="cloud"))
        self.assertEqual((answer["delivery"]["outcome"], answer["delivery"]["code"]),
                         ("refused", "unknown-host"))
        self.assertEqual(drive.calls, [])
        self.registry.assert_not_called()

    def test_a_working_or_needs_input_chat_is_busy_and_not_prompted(self) -> None:
        for state in ("working", "needs-input", "unknown"):
            with self.subTest(state=state):
                drive, answer = self.deliver(drive=Drive([row(state)]))
                self.assertEqual(answer["delivery"]["outcome"], "busy")
                self.assertEqual(answer["delivery"]["code"], "turn-" + state)
                self.assertIsNone(drive.prompted())

    def test_a_quit_chat_waits_for_tui_before_a_prompt(self) -> None:
        # The registry holds the chat open, but grok-drive lists it with live false:  no Grok
        # TUI has it open (active_sessions.json does not name it).  The reason says so.
        drive, answer = self.deliver(drive=Drive([row(live=False)]))
        self.assertEqual((answer["delivery"]["outcome"], answer["delivery"]["code"]),
                         ("busy", "tui-not-attached"))
        self.assertIsNone(drive.prompted())
        self.assertIn("tui-not-attached", GW.NEVER_RAN)

    def _spawn_grok(self) -> subprocess.Popen:
        """A sleeping process whose argv0 is grok.  Nothing here talks to it."""
        proc = subprocess.Popen(
            ["bash", "-c", "exec -a grok sleep 30"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        def stop() -> None:
            if proc.poll() is None:
                proc.kill()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)

        self.addCleanup(stop)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not GW._is_grok_pid(proc.pid):
            time.sleep(0.01)
        return proc

    def _active(self, pid: int) -> None:
        grok = Path(self.tmp) / ".grok"
        grok.mkdir(exist_ok=True)
        (grok / "active_sessions.json").write_text(json.dumps([
            {"session_id": SID, "cwd": CWD, "pid": pid, "opened_at": "2026-12-02T06:50:14Z"},
        ]))

    def test_a_live_server_session_is_injected_and_a_quit_one_is_refused(self) -> None:
        proc = self._spawn_grok()
        self.assertTrue(GW._is_grok_pid(proc.pid))
        self._active(proc.pid)
        folder = Path(self.tmp) / ".grok" / "sessions" / "cwd" / SID
        folder.mkdir(parents=True)
        (folder / "events.jsonl").write_text(
            json.dumps({"type": "turn_started", "ts": "2026-12-02T06:50:14Z"}) + "\n"
            + json.dumps({"type": "turn_ended", "ts": "2026-12-02T06:51:14Z"}) + "\n"
        )
        seen: list[tuple[int, str]] = []

        def inject(pid: int, text: str) -> bool:
            seen.append((pid, text))
            return True

        drive = Drive([row()])
        with mock.patch.object(subprocess, "run", side_effect=AssertionError("no process")):
            answer = GW.deliver_request(
                request(host="server"), env=self.env, runner=drive, injector=inject
            )
        self.assertEqual(
            (answer["delivery"]["outcome"], answer["delivery"]["route"], answer["delivery"]["ack"]),
            ("sent", "grok-server", "unknown"),
        )
        self.assertEqual(seen[0][0], proc.pid)
        self.assertNotIn("\n", seen[0][1])
        self.assertIn("639615408", seen[0][1])
        self.assertNotIn(BODY, seen[0][1])
        self.assertEqual(drive.calls, [])
        proc.kill()
        proc.wait()
        seen.clear()
        drive2 = Drive([row()])
        answer = GW.deliver_request(
            request(host="server"), env=self.env, runner=drive2, injector=inject
        )
        self.assertEqual(
            (answer["delivery"]["outcome"], answer["delivery"]["code"]),
            ("busy", "tui-not-attached"),
        )
        self.assertEqual(seen, [])
        self.assertEqual(drive2.calls, [])
        # A registry row with nobody in the active file is the same refusal, and nothing is resumed.
        (Path(self.tmp) / ".grok" / "active_sessions.json").write_text("[]")
        answer = GW.deliver_request(
            request(host="server"), env=self.env, runner=Drive([row()]), injector=inject
        )
        self.assertEqual(answer["delivery"]["code"], "tui-not-attached")
        self.assertEqual(seen, [])

    def test_a_zombie_grok_is_not_a_wake_target(self) -> None:
        proc = subprocess.Popen(
            ["bash", "-c", "exec -a grok true"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(proc.wait)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and GW._proc_state(proc.pid) not in (b"Z", b""):
            time.sleep(0.01)
        self.assertEqual(GW._proc_state(proc.pid), b"Z")
        self._active(proc.pid)
        seen: list[int] = []
        answer = GW.deliver_request(
            request(host="server"),
            env=self.env,
            runner=Drive([row()]),
            injector=lambda pid, text: seen.append(pid) or True,
        )
        self.assertEqual(answer["delivery"]["code"], "tui-not-attached")
        self.assertEqual(seen, [])

    def test_a_working_server_chat_is_not_injected(self) -> None:
        proc = self._spawn_grok()
        self._active(proc.pid)
        folder = Path(self.tmp) / ".grok" / "sessions" / "cwd" / SID
        folder.mkdir(parents=True)
        (folder / "events.jsonl").write_text(
            json.dumps({"type": "turn_started", "ts": "2099-01-01T00:00:00Z"}) + "\n"
        )
        seen: list[int] = []
        drive = Drive([row()])
        answer = GW.deliver_request(
            request(host="server"),
            env=self.env,
            runner=drive,
            injector=lambda pid, text: seen.append(pid) or True,
        )
        self.assertEqual((answer["delivery"]["outcome"], answer["delivery"]["code"]), ("busy", "turn-working"))
        self.assertEqual(seen, [])
        self.assertEqual(drive.calls, [])

    def test_a_server_chat_without_turn_history_is_not_injected(self) -> None:
        proc = self._spawn_grok()
        self._active(proc.pid)
        seen: list[int] = []
        drive = Drive([row()])
        answer = GW.deliver_request(
            request(host="server"),
            env=self.env,
            runner=drive,
            injector=lambda pid, text: seen.append(pid) or True,
        )
        self.assertEqual((answer["delivery"]["outcome"], answer["delivery"]["code"]), ("busy", "turn-unknown"))
        self.assertEqual(seen, [])
        self.assertEqual(drive.calls, [])

    def test_a_listening_leader_is_prompted_and_not_started(self) -> None:
        proc = self._spawn_grok()
        self._active(proc.pid)
        folder = Path(self.tmp) / ".grok" / "sessions" / "cwd" / SID
        folder.mkdir(parents=True)
        (folder / "events.jsonl").write_text(
            json.dumps({"type": "turn_started", "ts": "2026-12-02T06:50:14Z"}) + "\n"
            + json.dumps({"type": "turn_ended", "ts": "2026-12-02T06:51:14Z"}) + "\n"
        )
        sock = os.path.join(self.tmp, ".grok", "leader.sock")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(sock)
        server.listen(1)
        self.addCleanup(server.close)
        seen: list[int] = []
        drive = Drive([row()])
        answer = GW.deliver_request(
            request(host="server"),
            env=self.env,
            runner=drive,
            injector=lambda pid, text: seen.append(pid) or True,
        )
        self.assertEqual(answer["delivery"]["outcome"], "sent")
        self.assertEqual(answer["delivery"]["route"], "grok-drive")
        self.assertIsNotNone(drive.prompted())
        self.assertEqual(seen, [])
        self.assertNotIn("resume", " ".join(" ".join(call) for call in drive.calls))

    def test_a_chat_missing_from_a_complete_list_is_not_listed(self) -> None:
        drive, answer = self.deliver(drive=Drive([]))
        self.assertEqual(answer["delivery"]["outcome"], "refused")
        self.assertEqual(answer["delivery"]["code"], "chat-not-listed")
        self.assertIn("chat-not-listed", GW.NEVER_RAN)
        self.assertEqual(len(drive.calls), 1)
        # The whole inventory is asked for:  a later-page chat must not read as
        # chat-not-listed (Kody, PR 2306).
        self.assertIn("--all-pages", drive.calls[0])

    def test_no_refusal_still_says_the_vague_not_live(self) -> None:
        for sessions in ([row(live=False)], []):
            with self.subTest(sessions=len(sessions)):
                _drive, answer = self.deliver(drive=Drive(sessions))
                self.assertNotEqual(answer["delivery"]["code"], "not-live")
                self.assertIn(answer["delivery"]["code"], GW.NEVER_RAN)

    def test_a_malformed_live_field_is_a_bounded_failure(self) -> None:
        for value in ("yes", None, 1):
            with self.subTest(live=value):
                drive, answer = self.deliver(drive=Drive([row(live=value)]))
                self.assertEqual(
                    (answer["delivery"]["outcome"], answer["delivery"]["code"]),
                    ("failed", "drive-list-unreadable"),
                )
                self.assertIsNone(drive.prompted())

    def test_an_updated_router_still_reads_the_old_code_as_never_ran(self) -> None:
        # A Mac that has not been updated answers `not-live`;  that must stay delivered:  false.
        # Both halves are pinned down:  this platform's set carries the code into the
        # router's never_ran through the builder (here), and the router maps a never-ran
        # refusal to delivered false end to end (test_wake_router_not_live, kept in its
        # own file so the relay's per-file publish scan does not refuse the router suite).
        self.assertIn("not-live", GW.NEVER_RAN)
        ready = SVC.prepare("GROK", SVC.BUILDERS["GROK"], self.env)
        self.assertIn("not-live", ready.never_ran)

    def test_a_fallback_list_without_a_completeness_signal_is_retried(self) -> None:
        # The plain-list fallback of an older helper names no `complete`:  a one-page
        # answer cannot prove the chat absent, so it retries instead of refusing
        # (Kody, PR 2306 round 3).  The all-pages answer omits `sessions`, so the
        # fallback branch actually runs (Kody, PR 2306 round 4).
        calls: list[list[str]] = []

        def runner(argv, timeout):
            calls.append(list(argv))
            if "--all-pages" in argv:
                return 0, json.dumps({"ok": False, "error": "older helper"}), ""
            return 0, json.dumps({"ok": True, "count": 0, "sessions": []}), ""

        answer = GW.deliver_request(request(), env=self.env, runner=runner)
        self.assertEqual(answer["delivery"]["outcome"], "busy")
        self.assertEqual(answer["delivery"]["code"], "drive-list-unavailable")
        self.assertEqual([call[2] for call in calls], ["list", "list"])
        self.assertIn("--all-pages", calls[0])
        self.assertNotIn("--all-pages", calls[1])

    def test_an_incomplete_list_without_the_chat_is_retried(self) -> None:
        drive = Drive([])

        def runner(argv, timeout):
            drive.calls.append(list(argv))
            return 0, json.dumps({"ok": False, "partial": True, "sessions": []}), ""

        answer = GW.deliver_request(request(), env=self.env, runner=runner)
        self.assertEqual(answer["delivery"]["code"], "drive-list-unavailable")
        self.assertEqual(answer["delivery"]["outcome"], "busy")

    def test_a_race_into_working_stays_busy(self) -> None:
        drive = Drive([row()], {"ok": False, "turnState": "working", "queued": False})
        _drive, answer = self.deliver(drive=drive)
        self.assertEqual((answer["delivery"]["outcome"], answer["delivery"]["code"]),
                         ("busy", "turn-working"))
        self.assertIsNotNone(drive.prompted())

    def test_prompting_this_process_is_refused_before_anything_ran(self) -> None:
        drive = Drive([row()], {"ok": False, "self": True, "turnState": "idle"})
        _drive, answer = self.deliver(drive=drive)
        self.assertEqual(answer["delivery"]["code"], "self-session")
        self.assertIn("self-session", GW.NEVER_RAN)

    def test_a_prompt_timeout_is_final_and_a_list_timeout_is_retried(self) -> None:
        listing = Drive([row()])
        listing.fail_on = "list"
        _drive, answer = self.deliver(drive=listing)
        self.assertEqual(answer["delivery"]["code"], "drive-list-timeout")
        self.assertEqual(answer["delivery"]["outcome"], "busy")
        prompting = Drive([row()])
        prompting.fail_on = "prompt"
        _drive, answer = self.deliver(drive=prompting)
        self.assertEqual((answer["delivery"]["outcome"], answer["delivery"]["code"]),
                         ("refused", "drive-timeout"))
        self.assertNotIn("drive-timeout", GW.NEVER_RAN)

    def test_a_bad_generation_is_refused_before_anything_runs(self) -> None:
        drive, answer = self.deliver(request(generation=True))
        self.assertEqual(answer["delivery"]["code"], "bad-request")
        self.assertIsNone(answer["generation"])
        self.assertEqual(answer["wake_id"], "w-1")
        self.assertEqual(drive.calls, [])
        self.registry.assert_not_called()

    def test_a_missing_cwd_is_refused_before_a_prompt(self) -> None:
        drive, answer = self.deliver(drive=Drive([row(cwd="")]))
        self.assertEqual(answer["delivery"]["code"], "no-cwd")
        self.assertIn("no-cwd", GW.NEVER_RAN)
        self.assertIsNone(drive.prompted())

    def test_the_drive_path_stays_under_home(self) -> None:
        path = GW._drive_path(self.env)
        self.assertEqual(
            path, Path(self.tmp) / "apps" / "grok-acp-runtime" / "grok-drive.py"
        )

    def test_grok_drive_path_is_settable(self) -> None:
        env = dict(self.env, GROK_DRIVE="/opt/fleet/grok-drive.py")
        drive, _answer = self.deliver()
        self.assertIn(self.tmp, drive.calls[0][1])
        drive = Drive([row()])
        GW.deliver_request(request(), env=env, runner=drive)
        self.assertEqual(drive.calls[0][1], "/opt/fleet/grok-drive.py")

    def test_ok_without_queued_is_sent_and_unconfirmed(self) -> None:
        _drive, answer = self.deliver(drive=Drive([row()], {"ok": True, "queued": False}))
        self.assertEqual(
            (answer["delivery"]["outcome"], answer["delivery"]["ack"]),
            ("sent", "unknown"),
        )

    def test_an_oserror_after_the_prompt_starts_is_final(self) -> None:
        def runner(argv, timeout):
            if argv[2] == "list":
                return Drive([row()])(argv, timeout)
            raise OSError("gone")

        answer = GW.deliver_request(request(), env=self.env, runner=runner)
        self.assertEqual(answer["delivery"]["outcome"], "refused")
        self.assertEqual(answer["delivery"]["code"], "drive-prompt-oserror")
        self.assertNotIn("drive-prompt-oserror", GW.NEVER_RAN)

    def test_a_held_session_lock_is_busy_and_does_not_prompt(self) -> None:
        import fcntl

        lock = GW._session_lock(self.env, SID)
        self.addCleanup(lock.close)
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        drive, answer = self.deliver()
        self.assertEqual((answer["delivery"]["outcome"], answer["delivery"]["code"]),
                         ("busy", "session-locked"))
        self.assertEqual(drive.calls, [])
        self.registry.assert_not_called()


if __name__ == "__main__":
    unittest.main()
