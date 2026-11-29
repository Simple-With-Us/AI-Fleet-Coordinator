#!/usr/bin/env python3
"""Unit tests for Grok leader client helpers.  No live model turn."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEADER = ROOT / "scripts" / "grok-acp-runtime" / "leader-client.py"


def _load_leader():
    spec = importlib.util.spec_from_file_location("leader_client", LEADER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class LeaderExtractTests(unittest.TestCase):
    def test_extract_agent_text(self) -> None:
        mod = _load_leader()
        msg = {
            "method": "session/update",
            "params": {
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"text": "hi"},
                }
            },
        }
        self.assertEqual(mod.extract_agent_text(msg), "hi")
        self.assertEqual(mod.extract_agent_text({"method": "ping"}), "")

    def test_peek_from_disk_live_session(self) -> None:
        mod = _load_leader()
        out = mod.peek_from_disk("01a04521-e2e0-7403-9c44-cb8ee340330b")
        self.assertTrue(out.get("ok"), out)
        self.assertEqual(out.get("source"), "disk")
        self.assertEqual(out.get("cwd"), "/Users/jay/Code")

    def test_prompt_uses_resume_not_load(self) -> None:
        src = LEADER.read_text(encoding="utf-8")
        self.assertIn("session/resume", src)
        self.assertIn('if args.cmd == "prompt":', src)
        prompt_block = src.split('if args.cmd == "prompt":', 1)[1]
        self.assertIn("_resume", prompt_block)
        self.assertNotIn("session/load", prompt_block.split("return", 1)[0])

    def test_prompt_defaults_to_queued_not_wait(self) -> None:
        src = LEADER.read_text(encoding="utf-8")
        self.assertIn("def prompt_live", src)
        self.assertIn("wait=False", src)
        self.assertIn("--wait", src)

    def test_queue_receipt_correlates(self) -> None:
        mod = _load_leader()
        self.assertTrue(mod.queue_receipt_correlates(
            {"method": "_x.ai/queue/changed", "params": {"sessionId": "s1"}},
            "s1",
        ))
        self.assertTrue(mod.queue_receipt_correlates(
            {"method": "_x.ai/queue/changed", "params": {}},
            "s1",
        ))
        self.assertFalse(mod.queue_receipt_correlates(
            {"method": "_x.ai/queue/changed", "params": {"sessionId": "other"}},
            "s1",
        ))
        self.assertFalse(mod.queue_receipt_correlates({"method": "session/update", "params": {}}, "s1"))
        self.assertFalse(mod.queue_receipt_correlates(
            {"method": "_x.ai/sessions/changed", "params": {}},
            "s1",
        ))

    def _prompt_client(self, mod, messages):
        class _FakeStdin:
            def write(self, *_args):
                return None

            def flush(self):
                return None

        class _FakeProc:
            stdin = _FakeStdin()

            def poll(self):
                return None

        client = mod.LeaderStdio.__new__(mod.LeaderStdio)
        client.p = _FakeProc()
        idx = 0

        def fake_read(_deadline):
            nonlocal idx
            if idx >= len(messages):
                return None
            msg = messages[idx]
            idx += 1
            return msg

        client._next = lambda: 7
        client._read_msg = fake_read
        return client

    def test_prompt_live_accepts_correlated_queue_receipt(self) -> None:
        mod = _load_leader()
        client = self._prompt_client(mod, [
            {"method": "session/update", "params": {}},
            {"method": "_x.ai/queue/changed", "params": {"sessionId": "s1"}},
        ])
        out = client.prompt_live("s1", "hi", timeout=2.0, wait=False)
        self.assertTrue(out["queued"])

    def test_prompt_live_jsonrpc_response_is_acceptance(self) -> None:
        mod = _load_leader()
        client = self._prompt_client(mod, [
            {"jsonrpc": "2.0", "id": 7, "result": {"accepted": True}},
        ])
        out = client.prompt_live("s1", "hi", timeout=2.0, wait=False)
        self.assertFalse(out["queued"])
        self.assertEqual(out["result"], {"accepted": True})

    def test_prompt_live_timeout_without_receipt(self) -> None:
        mod = _load_leader()
        client = self._prompt_client(mod, [
            {"method": "session/update", "params": {}},
            {"method": "_x.ai/sessions/changed", "params": {}},
        ])
        with self.assertRaises(TimeoutError):
            client.prompt_live("s1", "hi", timeout=0.05, wait=False)


if __name__ == "__main__":
    unittest.main()
