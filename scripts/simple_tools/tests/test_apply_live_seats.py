"""apply_live_config --seats: an opt-in, deploy-managed way to move WISE/ECHO's live route (no hand edits)."""
from __future__ import annotations

import io
import unittest

from simple_tools.tests.test_server_rollout import AL, SERVER_DIR, ApplyLiveConfigTests as _Base

HMAC = '[seat.WISE]\ninstance = "server"\ncreds = "env"\nwake = "http"\nroutine = { auth = "hmac-sha256" }\n'


class ApplyLiveSeatsTests(_Base):
    def setUp(self) -> None:
        super().setUp()
        self.live.write_text(self.live.read_text().replace("[seat.WISE]", "[seat.WISE-OLD]", 0) + "\n")

    def sample_with(self, text):
        path = self.tmp / "sample.toml"
        path.write_text(text)
        return path

    def test_default_run_never_touches_wise_or_echo_but_seats_flag_does(self):
        live = (SERVER_DIR / "listener.toml").read_text().replace(
            'wake = "inbox"\n\n# Echo', 'wake = "http"\nroutine = { auth = "hmac-sha256" }\n\n# Echo', 1
        )
        self.live.write_text(live)
        sample = SERVER_DIR / "listener.toml"
        _, changes = AL.merge(live, sample.read_text())
        self.assertNotIn("seat.WISE", changes)
        new, changes = AL.merge(live, sample.read_text(), frozenset({"WISE"}))
        self.assertIn("seat.WISE", changes)
        self.assertNotIn("seat.ECHO", changes)


if __name__ == "__main__":
    unittest.main()
