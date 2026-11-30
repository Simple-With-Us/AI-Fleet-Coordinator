#!/usr/bin/env python3
"""Tests for generic Grok TUI drive helpers.  No live inject into this TUI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
DISK = REPO / "scripts" / "grok-acp-runtime"
sys.path.insert(0, str(DISK))

from session_disk import (
    DEFAULT_IDLE_UNLOAD_SEC,
    enrich_sessions,
    is_self_session,
    load_active,
    peek_summary,
    peek_tail,
    poll_after_inject,
    poll_until_idle,
    prefix_prompt,
    prompt_inject_receipt,
    select_idle_unload,
    turn_state,
    unload_skip_reason,
    user_prompt_receipt,
)

LIVE_ID = "01a04521-e2e0-7403-9c44-cb8ee340330b"
DRIVE = DISK / "grok-drive.py"


def _any_live_id() -> str:
    rows = load_active()
    if rows:
        return str(rows[0]["sessionId"])
    return LIVE_ID


def _iso_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class PrefixTests(unittest.TestCase):
    def test_default_remote(self) -> None:
        os.environ.pop("AGENT_TAG", None)
        os.environ.pop("AGENT_SEAT", None)
        self.assertTrue(prefix_prompt("hello", None).startswith("[from: remote]"))

    def test_named(self) -> None:
        self.assertEqual(prefix_prompt("hello", "CLAUDE"), "[from: CLAUDE] hello")

    def test_idempotent(self) -> None:
        once = prefix_prompt("hello", "CURSOR")
        self.assertEqual(prefix_prompt(once, "CURSOR"), once)


class DiskTests(unittest.TestCase):
    def test_peek_live(self) -> None:
        sid = _any_live_id()
        out = peek_summary(sid)
        self.assertTrue(out.get("ok"), out)
        self.assertIn(out.get("turnState"), {"idle", "working", "needs-input", "unknown"})

    def test_tail_live(self) -> None:
        sid = _any_live_id()
        out = peek_tail(sid, lines=3)
        self.assertTrue(out.get("ok"), out)
        self.assertIsInstance(out.get("tail"), list)

    def test_turn_state_shape(self) -> None:
        sid = _any_live_id()
        st = turn_state(sid)
        self.assertEqual(st.get("sessionId"), sid)
        self.assertIn(st.get("turnState"), {"idle", "working", "needs-input", "unknown"})
        if load_active():
            self.assertTrue(st.get("live"))
        self.assertIn("pendingTool", st)

    def test_enrich_adds_turn_state(self) -> None:
        sid = _any_live_id()
        rows = enrich_sessions([{"sessionId": sid, "cwd": "/Users/jay/Code"}])
        self.assertTrue(rows)
        self.assertIn("turnState", rows[0])
        if load_active():
            self.assertTrue(rows[0].get("live"))


class DriveCliTests(unittest.TestCase):
    def test_grok_drive_has_generic_commands(self) -> None:
        src = DRIVE.read_text(encoding="utf-8")
        for needle in (
            "await",
            "tail",
            "cancel",
            "--queue",
            "--from-name",
            "--await-reply",
            "--self",
            "poll_after_inject",
            "Not Grok-Bot-only",
            "cmd_close",
            "session/close",
        ):
            self.assertIn(needle, src)

    def test_self_guard_refuses_own_session(self) -> None:
        env = os.environ.copy()
        env["GROK_SESSION_ID"] = "self-session-id"
        proc = subprocess.run(
            [
                "/usr/bin/python3",
                str(DRIVE),
                "prompt",
                "--session-id",
                "self-session-id",
                "--cwd",
                "/Users/jay/apps",
                "--prompt",
                "should-not-inject",
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
            check=False,
        )
        data = json.loads(proc.stdout or "{}")
        self.assertEqual(proc.returncode, 3)
        self.assertFalse(data.get("ok"))


class IdleUnloadSelectTests(unittest.TestCase):
    def _row(self, **kwargs):
        now = 1_800_000_000.0
        base = {
            "sessionId": "idle-old",
            "live": True,
            "loaded": True,
            "turnState": "idle",
            "updatedAt": now - (14 * 3600),
        }
        base.update(kwargs)
        return base, now

    def test_default_long_clock_is_four_hours(self):
        self.assertEqual(DEFAULT_IDLE_UNLOAD_SEC, 4 * 3600)

    def test_unloads_live_idle_over_four_hours(self):
        row, now = self._row()
        self.assertIsNone(
            unload_skip_reason(row, now=now, max_idle_sec=DEFAULT_IDLE_UNLOAD_SEC, self_id="me")
        )
        picked = select_idle_unload(
            [row], now=now, max_idle_sec=DEFAULT_IDLE_UNLOAD_SEC, self_id="me"
        )
        self.assertEqual(len(picked), 1)

    def test_skips_fresh_live_idle(self):
        row, now = self._row()
        row["updatedAt"] = now - 3600
        self.assertEqual(
            unload_skip_reason(row, now=now, max_idle_sec=DEFAULT_IDLE_UNLOAD_SEC, self_id="me"),
            "fresh",
        )

    def test_three_hours_still_fresh_at_four_hours(self):
        row, now = self._row()
        row["updatedAt"] = now - (3 * 3600)
        self.assertEqual(
            unload_skip_reason(row, now=now, max_idle_sec=DEFAULT_IDLE_UNLOAD_SEC, self_id="me"),
            "fresh",
        )

    def test_eight_hours_is_idle_at_four_hours(self):
        row, now = self._row()
        row["updatedAt"] = now - (8 * 3600)
        self.assertIsNone(
            unload_skip_reason(row, now=now, max_idle_sec=DEFAULT_IDLE_UNLOAD_SEC, self_id="me")
        )

    def test_skips_working_and_needs_input(self):
        row, now = self._row(turnState="working")
        self.assertEqual(
            unload_skip_reason(row, now=now, self_id="me"),
            "busy",
        )
        row2, now = self._row(sessionId="n", turnState="needs-input")
        self.assertEqual(unload_skip_reason(row2, now=now, self_id="me"), "busy")

    def test_skips_self_and_not_live(self):
        row, now = self._row(sessionId="me")
        self.assertEqual(unload_skip_reason(row, now=now, self_id="me"), "self")
        row2, now = self._row(live=False, loaded=False)
        self.assertEqual(unload_skip_reason(row2, now=now, self_id="me"), "not_loaded")
        # A TUI with nothing loaded frees nothing: attached is a skip input, not a candidate.
        row3, now = self._row(loaded=False)
        self.assertEqual(unload_skip_reason(row3, now=now, self_id="me"), "not_loaded")

    def test_skips_pending_tool_and_missing_ts(self):
        row, now = self._row(pendingTool="bash")
        self.assertEqual(unload_skip_reason(row, now=now, self_id="me"), "pending_tool")
        row2, now = self._row()
        row2.pop("updatedAt")
        self.assertEqual(unload_skip_reason(row2, now=now, self_id="me"), "no_timestamp")

    def test_close_self_guard_cli(self):
        env = os.environ.copy()
        env["GROK_SESSION_ID"] = "self-session-id"
        proc = subprocess.run(
            [
                "/usr/bin/python3",
                str(DRIVE),
                "close",
                "--session-id",
                "self-session-id",
                "--cwd",
                "/Users/jay/apps",
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
            check=False,
        )
        data = json.loads(proc.stdout or "{}")
        self.assertEqual(proc.returncode, 3)
        self.assertFalse(data.get("ok"))
        self.assertTrue(data.get("self"))
        self.assertIn("GROK_SESSION_ID", data.get("error") or "")

    def test_self_guard_off_when_env_unset(self) -> None:
        self.assertFalse(is_self_session("self-session-id"))


class AfterInjectTests(unittest.TestCase):
    def test_skips_preexisting_idle(self) -> None:
        states = [
            {
                "turnState": "idle",
                "turnStartedAt": 1.0,
                "turnEndedAt": 1.5,
                "pendingTool": None,
                "phase": None,
            },
            {
                "turnState": "working",
                "turnStartedAt": 2.0,
                "turnEndedAt": 1.5,
                "pendingTool": None,
                "phase": None,
            },
            {
                "turnState": "idle",
                "turnStartedAt": 2.0,
                "turnEndedAt": 3.0,
                "pendingTool": None,
                "phase": None,
            },
        ]
        it = iter(states)

        def fake_state(_sid: str):
            try:
                return next(it)
            except StopIteration:
                return states[-1]

        with (
            patch("session_disk.turn_state", side_effect=fake_state),
            patch(
                "session_disk.peek_summary",
                return_value={"ok": True, "text": "done"},
            ),
        ):
            out = poll_after_inject("x", before_started=1.0, timeout=2.0, interval=0.0)
        self.assertEqual(out.get("await"), "idle")
        self.assertTrue(out.get("sawNewTurn"))
        self.assertEqual(out.get("turnStartedAt"), 2.0)

    def test_timeout_if_no_new_turn(self) -> None:
        idle = {
            "turnState": "idle",
            "turnStartedAt": 1.0,
            "turnEndedAt": 1.5,
            "pendingTool": None,
            "phase": None,
        }
        with (
            patch("session_disk.turn_state", return_value=idle),
            patch(
                "session_disk.peek_summary",
                return_value={"ok": True, "text": "old"},
            ),
        ):
            out = poll_after_inject("x", before_started=1.0, timeout=0.05, interval=0.01)
        self.assertEqual(out.get("await"), "timeout")
        self.assertFalse(out.get("sawNewTurn"))

    def test_poll_until_idle_returns_immediately_when_idle(self) -> None:
        idle = {
            "turnState": "idle",
            "turnStartedAt": 1.0,
            "turnEndedAt": 1.5,
            "pendingTool": None,
            "phase": None,
        }
        with (
            patch("session_disk.turn_state", return_value=idle),
            patch(
                "session_disk.peek_summary",
                return_value={"ok": True, "text": "now"},
            ),
        ):
            out = poll_until_idle("x", timeout=2.0, interval=0.0)
        self.assertEqual(out.get("await"), "idle")


class PendingToolTests(unittest.TestCase):
    def test_unresolved_permission(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sid = "sess-perm"
            d = root / "cwd" / sid
            d.mkdir(parents=True)
            now = _iso_now()
            events = [
                {"ts": now, "type": "turn_started"},
                {"ts": now, "type": "permission_requested", "tool_name": "run_terminal_command"},
                {"ts": now, "type": "phase_changed", "phase": "permission_prompt"},
            ]
            (d / "events.jsonl").write_text(
                "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8"
            )
            (d / "summary.json").write_text(
                json.dumps(
                    {
                        "info": {"cwd": str(root / "fixture-apps")},
                        "last_turn_summary": "waiting",
                        "generated_title": "perm",
                    }
                ),
                encoding="utf-8",
            )
            (root / "active.json").write_text(
                json.dumps([{"session_id": sid, "cwd": str(root / "fixture-apps"), "pid": 1}]),
                encoding="utf-8",
            )
            with (
                patch("session_disk.SESSIONS_ROOT", root),
                patch("session_disk.ACTIVE_SESSIONS", root / "active.json"),
            ):
                st = turn_state(sid)
                peek = peek_summary(sid)
            self.assertEqual(st.get("turnState"), "needs-input")
            self.assertEqual(st.get("pendingTool"), "run_terminal_command")
            self.assertEqual(peek.get("pendingTool"), "run_terminal_command")

    def test_resolved_permission_clears(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sid = "sess-ok"
            d = root / "cwd" / sid
            d.mkdir(parents=True)
            now = _iso_now()
            events = [
                {"ts": now, "type": "turn_started"},
                {"ts": now, "type": "permission_requested", "tool_name": "read_file"},
                {
                    "ts": now,
                    "type": "permission_resolved",
                    "tool_name": "read_file",
                    "decision": "allow",
                },
                {"ts": now, "type": "turn_ended"},
            ]
            (d / "events.jsonl").write_text(
                "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8"
            )
            (d / "summary.json").write_text(
                json.dumps({"info": {"cwd": "/Users/jay/apps"}}),
                encoding="utf-8",
            )
            with (
                patch("session_disk.SESSIONS_ROOT", root),
                patch("session_disk.ACTIVE_SESSIONS", root / "none.json"),
            ):
                st = turn_state(sid)
            self.assertIsNone(st.get("pendingTool"))
            self.assertEqual(st.get("turnState"), "idle")


class InstallScriptTests(unittest.TestCase):
    def test_bash_syntax(self) -> None:
        script = REPO / "scripts" / "install-grok-tui-drive.sh"
        self.assertTrue(script.is_file())
        proc = subprocess.run(
            ["bash", "-n", str(script)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_dry_run_mentions_dest(self) -> None:
        script = REPO / "scripts" / "install-grok-tui-drive.sh"
        proc = subprocess.run(
            ["bash", str(script), "--dry-run"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("grok-drive.py", proc.stdout)
        self.assertIn("leader-client.py", proc.stdout)
        self.assertIn("infisical-scoped.py", proc.stdout)
        self.assertNotIn("seat-mcp", proc.stdout)
        self.assertNotIn("acp-client.py", proc.stdout)
        src = script.read_text(encoding="utf-8")
        self.assertNotIn("seat-mcp-launch.sh", src)
        self.assertNotIn("acp-client.py", src)
        self.assertNotIn("seat-mcp", proc.stdout)

    def test_helpers_tracked_and_seat_mcp_retired(self) -> None:
        for rel in (
            "grok-acp-runtime/grok-drive.py",
            "grok-acp-runtime/leader-client.py",
            "grok-acp-runtime/session_disk.py",
            "grok-acp-runtime/grok-idle-unload.py",
            "infisical-scoped.py",
        ):
            self.assertTrue((REPO / "scripts" / rel).is_file(), rel)
        for retired in (
            "mcp-servers/seat-mcp-launch.sh",
            "mcp-servers/seat-mcp-stdio-proxy.py",
            "seat-mcp",
            "grok-acp-runtime/acp-client.py",
        ):
            self.assertFalse((REPO / "scripts" / retired).exists(), retired)

    def test_installed_runtime_closure_and_loaders_ignore_hostile_pythonpath(self) -> None:
        repo_scripts = REPO / "scripts"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            hostile = root / "hostile"
            home.mkdir()
            hostile.mkdir()
            (hostile / "fleet_infisical_cli.py").write_text(
                "raise AssertionError('hostile CLI executed')\n", encoding="utf-8"
            )
            (hostile / "fleet_infisical.py").write_text(
                "raise AssertionError('hostile library executed')\n", encoding="utf-8"
            )
            (hostile / "fleet-secrets").write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
            (hostile / "fleet-secrets").chmod(0o700)
            install_env = {"HOME": str(home), "PATH": os.defpath}
            installed = subprocess.run(
                ["bash", str(repo_scripts / "install-grok-tui-drive.sh")],
                env=install_env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(installed.returncode, 0, installed.stderr)

            apps = home / "apps"
            for name in ("fleet_infisical.py", "fleet_infisical_cli.py"):
                self.assertEqual((apps / name).read_bytes(), (repo_scripts / name).read_bytes())
            for source, destination in (
                (
                    repo_scripts / "fleet_infisical.py",
                    apps / "infisical-scoped" / "fleet_infisical.py",
                ),
                (
                    repo_scripts / "infisical-scoped.py",
                    apps / "infisical-scoped" / "infisical-scoped.py",
                ),
                (
                    repo_scripts / "grok-acp-runtime" / "grok-drive.py",
                    apps / "grok-acp-runtime" / "grok-drive.py",
                ),
                (
                    repo_scripts / "grok-acp-runtime" / "leader-client.py",
                    apps / "grok-acp-runtime" / "leader-client.py",
                ),
                (
                    repo_scripts / "grok-acp-runtime" / "session_disk.py",
                    apps / "grok-acp-runtime" / "session_disk.py",
                ),
                (
                    repo_scripts / "grok-acp-runtime" / "grok-idle-unload.py",
                    apps / "grok-acp-runtime" / "grok-idle-unload.py",
                ),
                (
                    repo_scripts / "grok-acp-runtime" / "README.md",
                    apps / "grok-acp-runtime" / "README.md",
                ),
                (
                    repo_scripts / "launchd" / "com.jay.grok-idle-unload.plist",
                    home / "Library" / "LaunchAgents" / "com.jay.grok-idle-unload.plist",
                ),
            ):
                self.assertEqual(destination.read_bytes(), source.read_bytes())
            self.assertFalse((apps / "fleet-secrets").exists())
            self.assertFalse((apps / "seat-mcp").exists())

            help_proc = subprocess.run(
                [sys.executable, str(apps / "infisical-scoped" / "infisical-scoped.py"), "--help"],
                cwd=hostile,
                env={
                    "HOME": str(home),
                    "PATH": os.defpath,
                    "PYTHONPATH": str(hostile),
                },
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
            self.assertIn("infisical-scoped.py", help_proc.stdout)

    def test_seat_mcp_is_retired_and_fails_loudly(self) -> None:
        for gone in (
            "scripts/seat-mcp",
            "scripts/mcp-servers/seat-mcp-launch.sh",
            "scripts/mcp-servers/seat-mcp-stdio-proxy.py",
        ):
            self.assertFalse((REPO / gone).exists(), gone)
        script = REPO / "scripts" / "install-grok-tui-drive.sh"
        proc = subprocess.run(
            ["bash", str(script), "--restart-seat-mcp"], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("retired", proc.stderr)


class PromptInjectReceiptTests(unittest.TestCase):
    def test_user_prompt_receipt_matches_tail_history(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sid = "sess-receipt"
            d = root / "cwd" / sid
            d.mkdir(parents=True)
            hist = d / "chat_history.jsonl"
            hist.write_text(
                json.dumps({"type": "user", "content": [{"type": "text", "text": "nudge"}]}) + "\n",
                encoding="utf-8",
            )
            with patch("session_disk.SESSIONS_ROOT", root):
                self.assertTrue(user_prompt_receipt(sid, "nudge"))
                self.assertFalse(user_prompt_receipt(sid, "other"))

    def test_prompt_inject_receipt_accepts_new_turn(self) -> None:
        with (
            patch("session_disk.turn_state", return_value={"turnStartedAt": 20.0}),
            patch("session_disk.user_prompt_receipt", return_value=False),
        ):
            self.assertTrue(prompt_inject_receipt("s", "x", before_started=10.0))


if __name__ == "__main__":
    unittest.main()
