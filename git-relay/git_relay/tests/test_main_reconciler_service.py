import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

import main_reconciler_service
from main_release_plan import Refused


class MainReconcilerServiceTest(unittest.TestCase):
    def test_systemd_payload_is_gated_and_uses_the_sealed_entrypoint(self):
        root = Path(__file__).resolve().parents[2]
        service = (root / "deploy/systemd/git-relay-main-reconciler.service").read_text()
        timer = (root / "deploy/systemd/git-relay-main-reconciler.timer").read_text()
        self.assertIn(
            "ConditionPathExists=/var/lib/git-relay/generation/state/reconciler-armed",
            service,
        )
        self.assertIn(
            "ExecStart=/usr/bin/python3 /var/lib/git-relay/generation/generations/candidate/git-relay/deploy/main_reconciler_service.py",
            service,
        )
        self.assertIn("User=root\n", service)
        self.assertIn("TimeoutStartSec=90\n", service)
        self.assertIn("OnUnitActiveSec=5min\n", timer)
        self.assertIn("Unit=git-relay-main-reconciler.service\n", timer)
        self.assertIn(
            "ConditionPathExists=/var/lib/git-relay/generation/state/reconciler-armed",
            timer,
        )

    def test_entrypoint_refuses_before_and_after_arm_receipt_until_stager_is_reviewed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            repo = Path(tmp) / "repo"
            (root / "state").mkdir(parents=True)
            repo.mkdir()
            args = ["--root", str(root), "--repo", str(repo)]
            with self.assertRaisesRegex(Refused, "main-reconciler-not-armed"):
                main_reconciler_service.main(args)
            (root / "state" / "reconciler-armed").write_text("armed\n")
            with self.assertRaisesRegex(Refused, "main-reconciler-steady-state-not-reviewed"):
                main_reconciler_service.main(args)

    def test_cli_refusal_is_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "state"
            repo = Path(tmp) / "repo"
            root.mkdir()
            repo.mkdir()
            script = Path(__file__).resolve().parents[2] / "deploy/main_reconciler_service.py"
            result = subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "--root",
                    str(root),
                    "--repo",
                    str(repo),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("main-reconciler-not-armed", result.stdout)


if __name__ == "__main__":
    unittest.main()
