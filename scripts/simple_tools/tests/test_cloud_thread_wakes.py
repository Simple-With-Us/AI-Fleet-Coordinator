"""Unit tests for headless server -> cloud wake delivery in claude_wake and codex_wake."""

from __future__ import annotations

import subprocess
import unittest
from unittest import mock

from simple_tools import claude_wake as CW
from simple_tools import codex_wake as CXW
from simple_tools import wake_router as WR
from simple_tools import wake_service as SVC

UUID_SID = "11111111-2222-4333-8444-555555555555"
CLAUDE_CSE = "cse_01Xbh8V7iGMippvh55WHctnM"
CLAUDE_SESSION = "session_01Xbh8V7iGMippvh55WHctnM"


class CloudWakeTests(unittest.TestCase):
    def wake(self, seat: str) -> WR.Wake:
        return WR.Wake(
            wake_id="w-cloud-1",
            seat=seat,
            message_id=101,
            channel="Work-In-Progress",
            topic="Cloud wake test",
            zulip_link="https://zulip.example/#narrow/near/101",
            sender="Antigravity",
            dm=False,
            letter="AA",
            picked="letter",
            reason="letter",
            link_note=WR.LINK_NOTES["letter"],
        )

    def test_claude_session_re_and_builder_match(self) -> None:
        self.assertEqual(SVC.BUILDERS["CLAUDE"].session_re, CW.SESSION_RE.pattern)
        for ok in (UUID_SID, CLAUDE_CSE, CLAUDE_SESSION):
            self.assertTrue(CW.SESSION_RE.fullmatch(ok), ok)
        for bad in ("cse_short", "session_bad!", "../etc/passwd"):
            self.assertFalse(CW.SESSION_RE.fullmatch(bad), bad)

    def test_claude_deliver_cloud_success_and_clean_env(self) -> None:
        seen: list[tuple[list[str], dict]] = []

        def fake_runner(argv, **kwargs):
            seen.append((list(argv), dict(kwargs)))
            return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

        env = {"HOME": "/tmp/h", "PATH": "/usr/bin:/bin", "WAKE_ROUTER_KEY": "secret", "OPERATOR_REGISTRY_KEY": "secret2"}
        target = WR.Target(CLAUDE_SESSION, "AA", "cloud", generation=1)
        plat = CW.make_platform(env, {**CW.DEFAULTS, "local_host": "server"}, runner=fake_runner)
        with mock.patch("shutil.which", return_value="/usr/local/bin/claude"):
            delivery = plat.deliver(target, self.wake("CLAUDE"), "server")
        self.assertEqual((delivery.outcome, delivery.route, delivery.note), ("sent", "cloud", "claude-cloud-exit-0"))
        self.assertEqual(len(seen), 1)
        argv, kwargs = seen[0]
        self.assertEqual(argv[:4], ["/usr/local/bin/claude", "-p", "--cloud", CLAUDE_SESSION])
        self.assertEqual(kwargs["input"], b"")
        self.assertNotIn("WAKE_ROUTER_KEY", kwargs["env"])
        self.assertNotIn("OPERATOR_REGISTRY_KEY", kwargs["env"])

    def test_claude_deliver_cloud_refusals_and_isolation(self) -> None:
        env = {"HOME": "/tmp/h", "PATH": "/usr/bin:/bin"}
        # UUID is refused on cloud host.
        d = CW.deliver_cloud(env, {}, WR.Target(UUID_SID, "AA", "cloud", 1), self.wake("CLAUDE"))
        self.assertEqual((d.outcome, d.code), ("refused", "bad-session-id"))
        # Cloud ID is refused on local delivery.
        d_local = CW.deliver_local(env, {}, CLAUDE_SESSION, self.wake("CLAUDE"))
        self.assertEqual((d_local.outcome, d_local.code), ("refused", "bad-session-id"))

        # Missing binary.
        with mock.patch("shutil.which", return_value=None):
            d_miss = CW.deliver_cloud(env, {}, WR.Target(CLAUDE_CSE, "AA", "cloud", 1), self.wake("CLAUDE"))
        self.assertEqual((d_miss.outcome, d_miss.code), ("failed", "claude-not-found"))

        # Invalid session ID stderr maps to NEVER_RAN code.
        def bad_id(argv, **_kw):
            return subprocess.CompletedProcess(argv, 1, stdout=b"", stderr=b"Error: failed to send message to cloud session: invalid session ID")

        with mock.patch("shutil.which", return_value="/usr/local/bin/claude"):
            d_bad = CW.deliver_cloud(env, {}, WR.Target(CLAUDE_CSE, "AA", "cloud", 1), self.wake("CLAUDE"), runner=bad_id)
        self.assertEqual((d_bad.outcome, d_bad.code), ("refused", "invalid-cloud-session-id"))
        self.assertIn("invalid-cloud-session-id", CW.NEVER_RAN)

        # Timeout maps to unknown.
        def timeout(argv, **_kw):
            raise subprocess.TimeoutExpired(argv, 10)

        with mock.patch("shutil.which", return_value="/usr/local/bin/claude"):
            d_to = CW.deliver_cloud(env, {}, WR.Target(CLAUDE_CSE, "AA", "cloud", 1), self.wake("CLAUDE"), runner=timeout)
        self.assertEqual((d_to.outcome, d_to.code), ("unknown", "cloud-timeout"))

    def test_codex_deliver_cloud_success_and_refusals(self) -> None:
        seen: list[tuple[list[str], dict]] = []

        def fake_runner(argv, **kwargs):
            seen.append((list(argv), dict(kwargs)))
            return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

        env = {"HOME": "/tmp/h", "PATH": "/usr/bin:/bin", "WAKE_ROUTER_KEY": "secret"}
        target = WR.Target(UUID_SID, "AA", "cloud", generation=2)
        plat = CXW.router_platform(env, {**CXW.DEFAULTS, "local_host": "server"}, runner=fake_runner)
        with mock.patch("shutil.which", return_value="/usr/local/bin/codex"):
            delivery = plat.deliver(target, self.wake("CODEX"), "server")
        self.assertEqual((delivery.outcome, delivery.route, delivery.ack), ("completed", "codex-cloud", "confirmed"))
        argv, kwargs = seen[0]
        self.assertEqual(argv[:5], ["/usr/local/bin/codex", "exec", "resume", "--cloud", UUID_SID])
        self.assertEqual(kwargs["input"], b"")
        self.assertNotIn("WAKE_ROUTER_KEY", kwargs["env"])

        # Non-UUID rejected before launch.
        d_bad = CXW.deliver_cloud(env, {}, WR.Target("not-a-uuid", "AA", "cloud", 1), self.wake("CODEX"))
        self.assertEqual((d_bad.outcome, d_bad.code), ("refused", "bad-session-id"))

        # Missing binary.
        with mock.patch("shutil.which", return_value=None):
            d_miss = CXW.deliver_cloud(env, {}, target, self.wake("CODEX"))
        self.assertEqual((d_miss.outcome, d_miss.code), ("failed", "codex-not-found"))

        # Timeout -> unknown.
        def timeout(argv, **_kw):
            raise subprocess.TimeoutExpired(argv, 10)

        with mock.patch("shutil.which", return_value="/usr/local/bin/codex"):
            d_to = CXW.deliver_cloud(env, {}, target, self.wake("CODEX"), runner=timeout)
        self.assertEqual((d_to.outcome, d_to.code), ("unknown", "cloud-timeout"))

    def test_cloud_nonstring_ids_refused_and_unexplained_exits_unknown(self) -> None:
        env = {"HOME": "/tmp/h", "PATH": "/usr/bin:/bin"}
        # A non-string session id is refused, never a TypeError from the regex.
        d = CW.deliver_cloud(env, {}, WR.Target(7, "AA", "cloud", 1), self.wake("CLAUDE"))  # type: ignore[arg-type]
        self.assertEqual((d.outcome, d.code), ("refused", "bad-session-id"))
        d = CXW.deliver_cloud(env, {}, WR.Target(7, "AA", "cloud", 1), self.wake("CODEX"))  # type: ignore[arg-type]
        self.assertEqual((d.outcome, d.code), ("refused", "bad-session-id"))

        # An unexplained non-zero exit may have sent the wake:  unknown, not refused.
        def boom(argv, **_kw):
            return subprocess.CompletedProcess(argv, 3, stdout=b"", stderr=b"boom")

        with mock.patch("shutil.which", return_value="/usr/local/bin/claude"):
            d = CW.deliver_cloud(env, {}, WR.Target(CLAUDE_CSE, "AA", "cloud", 1), self.wake("CLAUDE"), runner=boom)
        self.assertEqual((d.outcome, d.code), ("unknown", "cloud-exit-3"))
        with mock.patch("shutil.which", return_value="/usr/local/bin/codex"):
            d = CXW.deliver_cloud(env, {}, WR.Target(UUID_SID, "AA", "cloud", 1), self.wake("CODEX"), runner=boom)
        self.assertEqual((d.outcome, d.code), ("unknown", "cloud-exit-3"))

    def test_claude_cloud_honours_claude_bin_and_session_lock(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as home:
            env = {"HOME": home, "PATH": "/usr/bin:/bin"}
            cfg = {**CW.DEFAULTS, "claude_bin": "claude-custom"}
            seen: list[str] = []

            def fake_runner(argv, **_kw):
                seen.append(argv[0])
                return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

            def which(name, path=None):
                return "/opt/bin/" + name

            with mock.patch("shutil.which", side_effect=which):
                d = CW.deliver_cloud(env, cfg, WR.Target(CLAUDE_CSE, "AA", "cloud", 1), self.wake("CLAUDE"), runner=fake_runner)
            self.assertEqual(d.outcome, "sent")
            self.assertEqual(seen, ["/opt/bin/claude-custom"])

            # While another holder holds the session lock, delivery answers busy.
            import fcntl
            import os

            folder = CW.state_dir(env) / "locks"
            fd = os.open(folder / ("session-%s.lock" % CLAUDE_CSE), os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with mock.patch("shutil.which", side_effect=which):
                    d = CW.deliver_cloud(env, cfg, WR.Target(CLAUDE_CSE, "AA", "cloud", 1), self.wake("CLAUDE"), runner=fake_runner)
                self.assertEqual((d.outcome, d.code), ("busy", "session-locked"))
            finally:
                os.close(fd)

    def test_codex_cloud_honours_letter_bin(self) -> None:
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as home:
            binary = os.path.join(home, "my-codex")
            with open(binary, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\n")
            os.chmod(binary, 0o755)
            env = {"HOME": home, "PATH": "/usr/bin:/bin", "CODEX_LETTER_BIN": binary}
            seen: list[str] = []

            def fake_runner(argv, **_kw):
                seen.append(argv[0])
                return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

            d = CXW.deliver_cloud(env, {}, WR.Target(UUID_SID, "AA", "cloud", 1), self.wake("CODEX"), runner=fake_runner)
            self.assertEqual(d.outcome, "completed")
            self.assertEqual(seen, [binary])


if __name__ == "__main__":
    unittest.main()
