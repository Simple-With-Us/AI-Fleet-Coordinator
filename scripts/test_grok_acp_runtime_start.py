#!/usr/bin/env python3
"""Retirement checks for the retired standalone grok-acp launcher and seat-mcp."""

from __future__ import annotations

import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNTIME = HERE / "grok-acp-runtime"


class RetiredGrokAcpTests(unittest.TestCase):
    def test_retired_files_absent(self) -> None:
        for rel in ("start.sh", "acp-client.py", "acp-home-config.toml"):
            self.assertFalse((RUNTIME / rel).exists(), rel)
        self.assertFalse((HERE / "seat-mcp").exists())

    def test_retained_helpers_present(self) -> None:
        for rel in (
            "grok-drive.py",
            "leader-client.py",
            "session_disk.py",
            "grok-idle-unload.py",
        ):
            self.assertTrue((RUNTIME / rel).is_file(), rel)
        self.assertTrue((HERE / "infisical-scoped.py").is_file())


if __name__ == "__main__":
    unittest.main()
