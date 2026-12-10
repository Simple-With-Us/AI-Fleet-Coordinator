#!/usr/bin/env python3
"""Tests for scripts/fleet_server_lanes.py and fleet-tools-doctor serverLanes handling."""

from __future__ import annotations

from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import fleet_server_lanes as fsl  # noqa: E402


def _load_doctor():
    spec = importlib.util.spec_from_file_location(
        "fleet_tools_doctor_mod", SCRIPTS_DIR / "fleet-tools-doctor.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class FakeRunner:
    def __init__(self, branch="ag/afc-979-demo", dirty="", age="120", head="abc1234"):
        self.branch = branch
        self.dirty = dirty
        self.age = age
        self.head = head

    def __call__(self, argv):
        joined = " ".join(argv)
        if "status --porcelain=v2" in joined:
            out = f"# branch.oid {self.head}\n# branch.head {self.branch}\n"
            if self.dirty:
                out += self.dirty
            return 0, out
        if "log -1 --format=%ct" in joined:
            ts = int(datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc).timestamp()) - int(self.age)
            return 0, str(ts) + "\n"
        return 1, "unexpected git command"


class ServerLanesCollectorTests(unittest.TestCase):
    def _write_registry(self, path: Path) -> None:
        path.write_text(
            json.dumps(
                {
                    "owner": "Simple-With-Us",
                    "seats": [
                        {
                            "tag": "AG",
                            "worktreeSuffix": "antigravity",
                            "branchPrefixes": ["ag/"],
                        }
                    ],
                    "apps": [{"acronym": "AFC", "repo": "AI-Fleet-Coordinator"}],
                }
            ),
            encoding="utf-8",
        )

    def test_collect_strips_server_paths_and_sets_server_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reg = root / "fleet-apps.json"
            self._write_registry(reg)
            lane_dir = root / "lanes" / "AI-Fleet-Coordinator" / "antigravity-demo"
            lane_dir.mkdir(parents=True)
            (lane_dir / ".git").mkdir()

            now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
            doc = fsl.collect_server_lanes(
                lanes_root=root / "lanes",
                registry_path=reg,
                now=now,
                runner=FakeRunner(),
            )
            self.assertEqual(doc["schemaVersion"], 1)
            self.assertEqual(doc["tool"], "fleet-server-lanes")
            self.assertEqual(doc["host"], "server")
            self.assertFalse(doc["truncated"])
            self.assertEqual(doc["totalLanes"], 1)
            self.assertEqual(doc["lanes"]["state"], "OK")
            item = doc["lanes"]["items"][0]
            self.assertEqual(item["host"], "server")
            self.assertIsNone(item["path"])
            self.assertEqual(item["seat"], "AG")
            self.assertEqual(item["repo"], "AI-Fleet-Coordinator")

    def test_missing_lanes_root_is_unknown_and_missing_registry_is_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
            missing_reg = fsl.collect_server_lanes(
                lanes_root=root / "lanes",
                registry_path=root / "missing.json",
                now=now,
            )
            self.assertEqual(missing_reg["lanes"]["state"], "UNKNOWN")
            self.assertEqual(missing_reg["lanes"]["items"], [])

            reg = root / "fleet-apps.json"
            self._write_registry(reg)
            missing_lanes = fsl.collect_server_lanes(
                lanes_root=root / "no-such-lanes",
                registry_path=reg,
                now=now,
            )
            self.assertEqual(missing_lanes["lanes"]["state"], "UNKNOWN")
            self.assertEqual(missing_lanes["lanes"]["items"], [])

    def test_truncation_enforces_max_lanes_and_max_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reg = root / "fleet-apps.json"
            self._write_registry(reg)
            for idx in range(6):
                lane_dir = root / "lanes" / "AI-Fleet-Coordinator" / f"antigravity-l{idx}"
                lane_dir.mkdir(parents=True)
                (lane_dir / ".git").mkdir()

            now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
            doc = fsl.collect_server_lanes(
                lanes_root=root / "lanes",
                registry_path=reg,
                now=now,
                runner=FakeRunner(),
                max_lanes=3,
            )
            self.assertTrue(doc["truncated"])
            self.assertEqual(doc["totalLanes"], 6)
            self.assertEqual(len(doc["lanes"]["items"]), 3)
            self.assertIn("showing 3 of 6", doc["lanes"]["reason"])

            small_doc = fsl.collect_server_lanes(
                lanes_root=root / "lanes",
                registry_path=reg,
                now=now,
                runner=FakeRunner(),
                max_bytes=900,
            )
            self.assertTrue(small_doc["truncated"])
            self.assertLessEqual(
                len(json.dumps(small_doc, indent=2).encode("utf-8")), 900
            )

    def test_write_report_is_0600_and_refuses_symlink_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "state" / "server-lanes.json"
            fsl.write_report(out, {"schemaVersion": 1, "tool": "fleet-server-lanes"})
            mode = os.stat(out).st_mode & 0o777
            self.assertEqual(mode, 0o600)

            real_dir = root / "real"
            real_dir.mkdir()
            link_dir = root / "link"
            link_dir.symlink_to(real_dir)
            with self.assertRaises(OSError):
                fsl.write_report(link_dir / "server-lanes.json", {"ok": True})


class DoctorServerLanesTests(unittest.TestCase):
    def test_keep_server_lanes_pops_validates_and_writes_when_reachable(self):
        doctor = _load_doctor()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "server-lanes.json"
            valid_doc = {
                "schemaVersion": 1,
                "tool": "fleet-server-lanes",
                "host": "server",
                "generatedAt": "2026-12-10T12:00:00Z",
                "lanes": {"state": "OK", "reason": "1 lane", "items": []},
            }
            server = {"reachable": True, "serverLanes": valid_doc}
            self.assertTrue(doctor.keep_server_lanes(server, path=out))
            self.assertNotIn("serverLanes", server)
            self.assertIsNotNone(doctor.read_server_lanes(path=out))

            unreachable = {"reachable": False, "serverLanes": valid_doc}
            out_unreach = Path(tmp) / "unreachable.json"
            self.assertFalse(doctor.keep_server_lanes(unreachable, path=out_unreach))
            self.assertNotIn("serverLanes", unreachable)
            self.assertFalse(out_unreach.exists())

            bad_tool = {"reachable": True, "serverLanes": {"schemaVersion": 1, "tool": "other"}}
            self.assertFalse(doctor.keep_server_lanes(bad_tool, path=out_unreach))
            self.assertFalse(out_unreach.exists())


if __name__ == "__main__":
    unittest.main()
