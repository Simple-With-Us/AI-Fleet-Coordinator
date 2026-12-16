import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

from main_reconciler_bootstrap import (
    DROP_IN_PATH,
    SERVICE_PATH,
    TIMER_PATH,
    SyntheticBootstrapHost,
    bootstrap_receipt,
    finish_rehearsal,
    install_disabled,
)
from main_release_plan import Refused

BASE = "1" * 40
MAIN = "2" * 40


def manifest(commit):
    return {
        "schemaVersion": 1,
        "sourceCommit": commit,
        "files": {
            "git-relay/git_relay/server.py": {
                "blob": "a" * 40,
                "sha256": "b" * 64,
                "size": 1,
                "mode": "100644",
            }
        },
    }


class MainReconcilerBootstrapTest(unittest.TestCase):
    def install(self, host=None):
        host = host or SyntheticBootstrapHost()
        return host, install_disabled(
            host,
            manifest(BASE),
            manifest(MAIN),
            drop_in_text="[Service]\nExecStart=/guard\n",
            service_text="[Service]\nType=oneshot\n",
            timer_text="[Timer]\nOnUnitActiveSec=5min\n",
        )

    def test_disabled_install_records_exact_paths_and_keeps_timer_off(self):
        host, installation = self.install()
        self.assertEqual(installation["unit"], "git-relay.service")
        self.assertEqual(installation["timer"], "disabled")
        self.assertEqual(installation["files"], (DROP_IN_PATH, SERVICE_PATH, TIMER_PATH))
        self.assertFalse(host.timer_enabled)
        self.assertEqual(
            [call[0] for call in host.calls],
            [
                "verify-service",
                "stage-generation",
                "stage-generation",
                "install-disabled",
                "install-disabled",
                "install-disabled",
                "daemon-reload",
            ],
        )
        self.assertEqual(set(host.files), {DROP_IN_PATH, SERVICE_PATH, TIMER_PATH})

    def test_restored_or_noop_rehearsal_never_arms_timer_retry(self):
        for result in (
            {"result": "restored", "restored": {"serviceState": "restored"}},
            {"result": "noop"},
        ):
            with self.subTest(result=result["result"]):
                host = SyntheticBootstrapHost()
                self.assertEqual(finish_rehearsal(host, result), "remain-disabled")
                self.assertFalse(host.timer_enabled)
                self.assertEqual(host.calls, [])

    def test_committed_rehearsal_is_the_only_timer_enablement(self):
        host = SyntheticBootstrapHost()
        action = finish_rehearsal(
            host,
            {"result": "committed", "qualified": {"serviceState": "qualified"}},
        )
        self.assertEqual(action, "enable-after-receipt")
        self.assertTrue(host.timer_enabled)

    def test_receipt_refuses_unknown_rehearsal_result(self):
        _host, installation = self.install()
        with self.assertRaisesRegex(Refused, "bootstrap-rehearsal-receipt-required"):
            finish_rehearsal(SyntheticBootstrapHost(), {"result": "unknown"})
        receipt = bootstrap_receipt(
            installation,
            {"result": "restored"},
            "remain-disabled",
        )
        self.assertIn('"timer":"remain-disabled"', receipt)
        self.assertIn('"unit":"git-relay.service"', receipt)


if __name__ == "__main__":
    unittest.main()
