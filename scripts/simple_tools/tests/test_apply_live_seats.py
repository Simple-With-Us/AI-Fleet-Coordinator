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

    def test_default_run_never_touches_wise_or_echo(self):
        live = self.wise_echo_live()
        _, changes = AL.merge(live, (SERVER_DIR / "listener.toml").read_text())
        self.assertNotIn("seat.WISE", changes)
        self.assertNotIn("seat.ECHO", changes)

    def wise_echo_live(self):
        text = (SERVER_DIR / "listener.toml").read_text()
        for c in ("WISE", "ECHO"):
            i = text.index("\n[seat.%s]\n" % c)
            a = text.index('wake = "', i)
            b = text.index("\n", a)
            if text[b + 1 :].startswith("routine = {"):
                b = text.index("\n", b + 1)
            text = text[:a] + 'wake = "http"\nroutine = { auth = "hmac-sha256" }' + text[b:]
        return text

    def hook_sample(self):
        text = (SERVER_DIR / "listener.toml").read_text()
        for c in ("WISE", "ECHO"):
            i = text.index("\n[seat.%s]\n" % c)
            a = text.index('wake = "', i)
            b = text.index("\n", a)
            if text[b + 1 :].startswith("routine = {"):
                b = text.index("\n", b + 1)
            hook = ('wake = "http"\nroutine = { payload = "zulip-webhook", auth = "body-token", url_env = "%s_WEBHOOK_URL", '
                    'key_env = "%s_WEBHOOK_TOKEN", bot_email_env = "ZULIP_%s_EMAIL" }') % (c, c, c)
            text = text[:a] + hook + text[b:]
        return text

    def test_seats_flag_changes_only_the_named_seats(self):
        live = self.wise_echo_live()
        # a live file that also lacks JET's http wake and the add-only sections: a seats-only run ignores both
        live = live.replace('[seat.JET]', '[seat.JET]\n# stale', 1)
        new, changes = AL.merge(live, self.hook_sample(), frozenset({"WISE", "ECHO"}))
        self.assertEqual(sorted(changes), ["seat.ECHO", "seat.WISE"])
        before, after = AL.blocks(live)[1], AL.blocks(new)[1]
        self.assertEqual(
            [n for (n, b), (_, b2) in zip(before, after) if b != b2], ["seat.WISE", "seat.ECHO"]
        )
        self.assertEqual(AL.problems(new), [])

    def test_unknown_seat_name_is_refused_not_a_silent_no_change(self):
        for bad in ("WISEE", "GB_COMPILER"):
            out = io.StringIO()
            code = AL.main(["--live", str(self.live), "--sample", str(SERVER_DIR / "listener.toml"), "--seats", bad], out=out)
            self.assertEqual(code, 2)
            self.assertIn("no seat section", out.getvalue())
            self.assertIn(bad, out.getvalue())
        out = io.StringIO()
        code = AL.main(["--live", str(self.live), "--sample", str(SERVER_DIR / "listener.toml"), "--seats", "WISE,NOPE"], out=out)
        self.assertEqual(code, 2)

    def test_empty_seats_value_is_refused_not_a_default_rollout(self):
        for empty in ("", ",", " , "):
            out = io.StringIO()
            code = AL.main(["--live", str(self.live), "--sample", str(SERVER_DIR / "listener.toml"), "--apply", "--seats", empty], out=out)
            self.assertEqual(code, 2)
            self.assertIn("no seat names", out.getvalue())


if __name__ == "__main__":
    unittest.main()
