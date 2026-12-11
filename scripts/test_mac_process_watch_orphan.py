#!/usr/bin/env python3
"""Synthetic tests for the orphaned fleet-agent-tree rule in mac-process-watch.sh.

Feeds a fake process table (ps), a fake working-directory table (lsof) and a
fake launchd job table through the script's no-lock test hook and asserts
reap / no-reap.  HOME is a temp dir, the tables are stubs and every path in
a fixture is synthetic, so no real process table and no real host path is
read.

The synthetic-pid cases run with ORPHAN_KILL=none: the rule computes the
trees it would signal and reports them, but never calls os.kill, so a
synthetic pid can never reach a real process on the machine running the
suite.  The only two cases that signal are the ones that own the process
they signal.

Background: board row AFC-970.  Orphaned fleet agent helper trees (their
owning session exited, so they were re-parented to pid 1) held the Mac at
load 463 with 131 helper processes.  The rule reaps such a tree only when
it is re-parented to pid 1, sits in a fleet lane, is owned by no launchd
job, and has burned no CPU across two observations at least 120s apart.

  python3 scripts/test_mac_process_watch_orphan.py

Runs on macOS and Linux.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "mac-process-watch.sh"

# A fixed clock: 2026-12-11 09:00 local.
T0 = time.mktime((2026, 12, 11, 9, 0, 0, 0, 0, -1))

# Synthetic fixture paths.  The rule's lane roots and protected
# directories are set to these, so the suite never depends on a real host
# layout and never names one.
FIXTURE_ROOT = "/tmp/fleet-lane-fixture"
LANE = FIXTURE_ROOT + "/TestRepo/test-lane"
LANE2 = FIXTURE_ROOT + "/TestRepo/other-lane"
PROTECTED = FIXTURE_ROOT + "/protected/live-app"
MANAGED = FIXTURE_ROOT + "/_managed/runtime"


class Watch(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.bin = self.root / "bin"
        self.home.mkdir()
        self.bin.mkdir()
        self.state = self.root / "orphan.state"
        self.ps_file = self.root / "ps.txt"
        self.lsof_file = self.root / "lsof.txt"
        self.launchd_file = self.root / "launchd.txt"
        self._spawned: list[int] = []
        self.addCleanup(self._kill_spawned)
        self._write_stubs()

    def _kill_spawned(self) -> None:
        for pid in getattr(self, "_spawned", []):
            try:
                os.kill(pid, 9)
            except OSError:
                pass

    # -- stubs --------------------------------------------------------------
    def _write_stubs(self) -> None:
        ps = self.bin / "ps"
        ps.write_text(
            '#!/bin/sh\n# Fake process table: "<pid> <ppid> <cpu> <comm>".\ncat "${STUB_PS_FILE}"\n'
        )
        lsof = self.bin / "lsof"
        lsof.write_text('#!/bin/sh\n# Fake cwd table in lsof -Fn form.\ncat "${STUB_LSOF_FILE}"\n')
        launchctl = self.bin / "launchctl"
        launchctl.write_text(
            '#!/bin/sh\nif [ "${1:-}" = "list" ]; then cat "${STUB_LAUNCHD_FILE}"; fi\n'
        )
        for path in (ps, lsof, launchctl):
            path.chmod(0o755)

    # -- fixtures -----------------------------------------------------------
    def set_ps(self, rows: list[tuple[int, int, str, str]]) -> None:
        """rows: (pid, ppid, cpu-time, comm)."""
        self.ps_file.write_text("".join("%d %d %s %s\n" % r for r in rows))

    def set_cwds(self, mapping: dict[int, str]) -> None:
        out = []
        for pid, cwd in mapping.items():
            out.append("p%d\nfcwd\nn%s\n" % (pid, cwd))
        self.lsof_file.write_text("".join(out))

    def set_launchd(self, pids: list[int]) -> None:
        rows = ["PID\tStatus\tLabel"]
        for pid in pids:
            rows.append("%d\t0\tcom.jay.fake-%d" % (pid, pid))
        self.launchd_file.write_text("\n".join(rows) + "\n")

    # -- the hook -----------------------------------------------------------
    def run_hook(
        self, flag: str = "--orphan-reap", now: float = T0, kill: str = "none", **env_extra: str
    ) -> subprocess.CompletedProcess:
        env = {
            "PATH": "%s:%s" % (self.bin, os.environ.get("PATH", "/usr/bin:/bin")),
            "HOME": str(self.home),
            "ORPHAN_NOW": str(now),
            "ORPHAN_STATE": str(self.state),
            "ORPHAN_PS": str(self.bin / "ps"),
            "ORPHAN_LSOF": str(self.bin / "lsof"),
            "ORPHAN_LAUNCHCTL": str(self.bin / "launchctl"),
            "ORPHAN_KILL": kill,
            "STUB_PS_FILE": str(self.ps_file),
            "STUB_LSOF_FILE": str(self.lsof_file),
            "STUB_LAUNCHD_FILE": str(self.launchd_file),
            "MAC_PROCESS_WATCH_ORPHAN_LANE_ROOTS": FIXTURE_ROOT,
            "MAC_PROCESS_WATCH_ORPHAN_EXCLUDE_DIRS": (
                FIXTURE_ROOT + "/protected:" + FIXTURE_ROOT + "/_managed"
            ),
            "MAC_PROCESS_WATCH_ORPHAN_GRACE_SEC": "1",
        }
        env.update(env_extra)
        return subprocess.run(
            ["bash", str(SCRIPT), flag], env=env, capture_output=True, text=True, timeout=120
        )

    # -- helpers ------------------------------------------------------------
    def reaped_pids(self, out: str) -> list[int]:
        pids = []
        for line in out.splitlines():
            if line.startswith("orphan reaped pid=") or line.startswith("orphan would-reap pid="):
                pids.append(int(line.split("pid=")[1].split()[0]))
        return pids

    def summary(self, out: str) -> str:
        for line in out.splitlines():
            if line.startswith("orphan summary"):
                return line
        return ""

    def field(self, summary: str, name: str) -> int:
        for part in summary.split():
            if part.startswith(name + "="):
                return int(part.split("=", 1)[1])
        raise AssertionError("no %s in %r" % (name, summary))

    def spawn_detached(self, body: str) -> int:
        """Start a real process that this test does not own.

        An intermediate shell stays alive as the target's parent, so when
        the target dies it is reaped by that shell instead of lingering as
        a zombie -- which is what a real orphaned helper looks like.
        """
        tag = len(self._spawned)
        script = self.root / ("detached-%d.sh" % tag)
        script.write_text("#!/bin/sh\n" + body + "\n")
        script.chmod(0o755)
        pidfile = self.root / ("detached-%d.pid" % tag)
        midfile = self.root / ("detached-%d.mid" % tag)
        intermediate = self.root / ("intermediate-%d.sh" % tag)
        intermediate.write_text(
            "#!/bin/sh\n"
            "echo $$ > %s\n"
            "%s >/dev/null 2>&1 &\n"
            "echo $! > %s\n"
            "wait\n" % (midfile, script, pidfile)
        )
        intermediate.chmod(0o755)
        subprocess.run(
            ["/bin/sh", "-c", "nohup %s >/dev/null 2>&1 &" % intermediate],
            capture_output=True,
            text=True,
            timeout=30,
        )
        for _ in range(100):
            if pidfile.exists() and midfile.exists():
                break
            time.sleep(0.1)
        pid = int(pidfile.read_text().strip())
        self._spawned.append(pid)
        self._spawned.append(int(midfile.read_text().strip()))
        return pid

    def alive(self, pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True

    # -- the rule fires -----------------------------------------------------
    def test_orphan_tree_in_a_lane_is_reaped(self) -> None:
        self.set_ps(
            [
                (4001, 1, "0:04.10", "/usr/local/bin/node"),
                (4002, 4001, "0:01.20", "/usr/local/bin/node"),
                (4003, 4002, "0:00.30", "/usr/local/bin/node"),
            ]
        )
        self.set_cwds({4001: LANE, 4002: LANE, 4003: LANE})
        self.set_launchd([])

        first = self.run_hook(now=T0)
        self.assertEqual(
            self.reaped_pids(first.stdout), [], "the first pass may only confirm: %r" % first.stdout
        )
        self.assertTrue(self.state.exists(), "the first pass must record the window")

        second = self.run_hook(now=T0 + 120)
        self.assertEqual(
            self.reaped_pids(second.stdout),
            [4001],
            "the orphan tree was not reaped: %r" % second.stdout,
        )
        self.assertIn("orphan would-reap pid=4001", second.stdout)
        self.assertIn("tree=3", second.stdout)

    def test_the_second_lane_root_is_also_reaped(self) -> None:
        self.set_ps(
            [
                (4001, 1, "0:00.00", "/usr/local/bin/node"),
                (4002, 1, "0:00.00", "/usr/local/bin/node"),
            ]
        )
        self.set_cwds({4001: LANE, 4002: LANE2})
        self.set_launchd([])

        self.run_hook(now=T0)
        second = self.run_hook(now=T0 + 120)
        self.assertEqual(
            sorted(self.reaped_pids(second.stdout)),
            [4001, 4002],
            "both lane roots must be reaped: %r" % second.stdout,
        )

    def test_a_live_parent_is_never_touched(self) -> None:
        self.set_ps(
            [
                (4001, 42, "0:04.10", "/usr/local/bin/node"),
                (4002, 4001, "0:01.20", "/usr/local/bin/node"),
            ]
        )
        self.set_cwds({4001: LANE, 4002: LANE})
        self.set_launchd([])

        self.run_hook(now=T0)
        second = self.run_hook(now=T0 + 120)
        self.assertEqual(
            self.reaped_pids(second.stdout),
            [],
            "a tree with a live parent must be left alone: %r" % second.stdout,
        )
        self.assertEqual(self.field(self.summary(second.stdout), "roots"), 0)

    def test_an_idle_process_with_a_live_parent_is_left_alone(self) -> None:
        self.set_ps([(4001, 42, "0:00.00", "/usr/local/bin/node")])
        self.set_cwds({4001: LANE})
        self.set_launchd([])

        self.run_hook(now=T0)
        second = self.run_hook(now=T0 + 300)
        self.assertEqual(
            self.reaped_pids(second.stdout),
            [],
            "an idle child of a live parent must be left alone: %r" % second.stdout,
        )
        self.assertEqual(self.field(self.summary(second.stdout), "roots"), 0)

    def test_a_launchd_owned_process_is_never_touched(self) -> None:
        self.set_ps(
            [
                (4001, 1, "0:04.10", "/usr/local/bin/node"),
                (4002, 4001, "0:01.20", "/usr/local/bin/node"),
            ]
        )
        self.set_cwds({4001: LANE, 4002: LANE})
        self.set_launchd([4001])

        self.run_hook(now=T0)
        second = self.run_hook(now=T0 + 120)
        self.assertEqual(
            self.reaped_pids(second.stdout),
            [],
            "a launchd-owned process must be left alone: %r" % second.stdout,
        )
        self.assertEqual(self.field(self.summary(second.stdout), "roots"), 0)

    def test_a_process_outside_a_lane_is_never_touched(self) -> None:
        self.set_ps([(4001, 1, "0:04.10", "/usr/local/bin/node")])
        self.set_cwds({4001: "/tmp/not-a-lane"})
        self.set_launchd([])

        self.run_hook(now=T0)
        second = self.run_hook(now=T0 + 120)
        self.assertEqual(
            self.reaped_pids(second.stdout),
            [],
            "a process outside a lane must be left alone: %r" % second.stdout,
        )
        self.assertEqual(self.field(self.summary(second.stdout), "roots"), 0)

    def test_a_protected_directory_is_never_touched(self) -> None:
        self.set_ps(
            [
                (4001, 1, "0:04.10", "/usr/local/bin/node"),
                (4002, 4001, "0:01.20", "/usr/local/bin/node"),
            ]
        )
        self.set_cwds({4001: PROTECTED, 4002: PROTECTED})
        self.set_launchd([])

        self.run_hook(now=T0)
        second = self.run_hook(now=T0 + 120)
        self.assertEqual(
            self.reaped_pids(second.stdout),
            [],
            "the protected directory must be left alone: %r" % second.stdout,
        )
        self.assertEqual(self.field(self.summary(second.stdout), "roots"), 0)

    def test_the_managed_runtime_checkout_is_never_touched(self) -> None:
        self.set_ps([(4001, 1, "0:04.10", "/usr/bin/python3")])
        self.set_cwds({4001: MANAGED})
        self.set_launchd([])

        self.run_hook(now=T0)
        second = self.run_hook(now=T0 + 120)
        self.assertEqual(
            self.reaped_pids(second.stdout),
            [],
            "the managed runtime must be left alone: %r" % second.stdout,
        )
        self.assertEqual(self.field(self.summary(second.stdout), "roots"), 0)

    # -- the rule stays quiet ----------------------------------------------
    def test_a_working_tree_is_not_reaped(self) -> None:
        # The root is an idle wrapper; its child is doing the work.  The
        # rule measures the whole tree, so the tree is busy.
        self.set_ps(
            [
                (4001, 1, "0:00.00", "/usr/local/bin/node"),
                (4002, 4001, "0:00.00", "/usr/local/bin/node"),
            ]
        )
        self.set_cwds({4001: LANE, 4002: LANE})
        self.set_launchd([])

        self.run_hook(now=T0)
        self.set_ps(
            [
                (4001, 1, "0:00.00", "/usr/local/bin/node"),
                (4002, 4001, "0:42.00", "/usr/local/bin/node"),
            ]
        )
        second = self.run_hook(now=T0 + 120)
        self.assertEqual(
            self.reaped_pids(second.stdout),
            [],
            "a working tree must be left alone: %r" % second.stdout,
        )
        self.assertEqual(self.field(self.summary(second.stdout), "busy"), 1)
        self.assertEqual(self.field(self.summary(second.stdout), "confirmed"), 0)

    def test_a_tree_that_moved_cpu_under_the_threshold_is_reaped(self) -> None:
        self.set_ps(
            [
                (4001, 1, "0:00.00", "/usr/local/bin/node"),
                (4002, 4001, "0:00.00", "/usr/local/bin/node"),
            ]
        )
        self.set_cwds({4001: LANE, 4002: LANE})
        self.set_launchd([])

        self.run_hook(now=T0)
        self.set_ps(
            [
                (4001, 1, "0:00.00", "/usr/local/bin/node"),
                (4002, 4001, "0:00.40", "/usr/local/bin/node"),
            ]
        )
        second = self.run_hook(now=T0 + 120)
        self.assertEqual(
            self.reaped_pids(second.stdout),
            [4001],
            "a tree under the idle threshold must be reaped: %r" % second.stdout,
        )

    def test_a_second_pass_under_two_minutes_still_waits(self) -> None:
        self.set_ps([(4001, 1, "0:00.00", "/usr/local/bin/node")])
        self.set_cwds({4001: LANE})
        self.set_launchd([])

        self.run_hook(now=T0)
        second = self.run_hook(now=T0 + 60)
        self.assertEqual(
            self.reaped_pids(second.stdout), [], "the window is 120s: %r" % second.stdout
        )
        self.assertEqual(self.field(self.summary(second.stdout), "confirming"), 1)

    def test_a_reparented_process_is_skipped(self) -> None:
        # The pid was re-parented to a live session between the passes.
        self.set_ps([(4001, 1, "0:00.00", "/usr/local/bin/node")])
        self.set_cwds({4001: LANE})
        self.set_launchd([])

        self.run_hook(now=T0)
        self.set_ps([(4001, 42, "0:00.00", "/usr/local/bin/node")])
        second = self.run_hook(now=T0 + 120)
        self.assertEqual(
            self.reaped_pids(second.stdout),
            [],
            "a re-parented process is live again: %r" % second.stdout,
        )
        self.assertEqual(self.field(self.summary(second.stdout), "roots"), 0)

    def test_a_reused_pid_is_not_reaped(self) -> None:
        # The pid was reused by another program: the streak must restart.
        self.set_ps([(4001, 1, "0:30.00", "/usr/local/bin/node")])
        self.set_cwds({4001: LANE})
        self.set_launchd([])

        self.run_hook(now=T0)
        self.set_ps([(4001, 1, "0:00.00", "/usr/local/bin/other")])
        second = self.run_hook(now=T0 + 120)
        self.assertEqual(
            self.reaped_pids(second.stdout),
            [],
            "a reused pid must not be reaped: %r" % second.stdout,
        )
        self.assertEqual(self.field(self.summary(second.stdout), "confirming"), 1)

    def test_report_mode_reaps_nothing_and_writes_no_state(self) -> None:
        self.set_ps([(4001, 1, "0:00.00", "/usr/local/bin/node")])
        self.set_cwds({4001: LANE})
        self.set_launchd([])

        self.run_hook(flag="--orphan-report", now=T0)
        report = self.run_hook(flag="--orphan-report", now=T0 + 300)
        self.assertEqual(self.reaped_pids(report.stdout), [])
        self.assertFalse(self.state.exists(), "report mode must not write the state file")
        self.assertIn("orphan pid=4001", report.stdout)
        self.assertIn("state=confirming", report.stdout)

    def test_the_dry_run_never_signals(self) -> None:
        # The synthetic pids are handed to the rule and it reports the
        # trees it would signal, but nothing is signalled.
        self.set_ps(
            [
                (4001, 1, "0:00.00", "/usr/local/bin/node"),
                (4002, 4001, "0:00.00", "/usr/local/bin/node"),
            ]
        )
        self.set_cwds({4001: LANE, 4002: LANE})
        self.set_launchd([])

        self.run_hook(now=T0)
        second = self.run_hook(now=T0 + 120)
        self.assertIn("dryrun=1", second.stdout)
        self.assertIn("orphan would-reap pid=4001", second.stdout)
        self.assertNotIn("orphan reaped pid=4001", second.stdout)

    # -- the signalling path ------------------------------------------------
    def test_a_real_tree_is_signalled_and_dies_on_sigterm(self) -> None:
        pid = self.spawn_detached("sleep 300")
        time.sleep(0.5)
        self.assertTrue(self.alive(pid))
        self.set_ps([(pid, 1, "0:00.00", "/bin/sleep")])
        self.set_cwds({pid: LANE})
        self.set_launchd([])

        self.run_hook(now=T0, kill="none")
        second = self.run_hook(now=T0 + 120, kill="real")
        self.assertEqual(
            self.reaped_pids(second.stdout),
            [pid],
            "the real process was not reaped: %r" % second.stdout,
        )
        self.assertIn("sigterm=1", second.stdout)
        self.assertIn("sigkill=0", second.stdout)
        self.assertFalse(self.alive(pid), "the process survived SIGTERM")

    def test_a_process_that_ignores_sigterm_is_sigkilled_after_the_grace(self) -> None:
        pid = self.spawn_detached("trap '' TERM\nwhile true; do sleep 1; done")
        time.sleep(0.5)
        self.assertTrue(self.alive(pid))
        self.set_ps([(pid, 1, "0:00.00", "/bin/sh")])
        self.set_cwds({pid: LANE})
        self.set_launchd([])

        self.run_hook(now=T0, kill="none")
        second = self.run_hook(now=T0 + 120, kill="real")
        self.assertEqual(
            self.reaped_pids(second.stdout),
            [pid],
            "the real process was not reaped: %r" % second.stdout,
        )
        self.assertIn("sigterm=1", second.stdout)
        self.assertIn("sigkill=1", second.stdout)
        deadline = time.time() + 5
        while time.time() < deadline and self.alive(pid):
            time.sleep(0.1)
        self.assertFalse(self.alive(pid), "the process survived SIGKILL")

    def test_one_shared_grace_covers_every_tree(self) -> None:
        # Two trees that ignore SIGTERM share one grace deadline, so the
        # pass takes about one grace and not two.
        first = self.spawn_detached("trap '' TERM\nwhile true; do sleep 1; done")
        second = self.spawn_detached("trap '' TERM\nwhile true; do sleep 1; done")
        time.sleep(0.5)
        self.set_ps([(first, 1, "0:00.00", "/bin/sh"), (second, 1, "0:00.00", "/bin/sh")])
        self.set_cwds({first: LANE, second: LANE2})
        self.set_launchd([])

        self.run_hook(now=T0, kill="none")
        grace = 3
        started = time.time()
        second_run = self.run_hook(
            now=T0 + 120, kill="real", MAC_PROCESS_WATCH_ORPHAN_GRACE_SEC=str(grace)
        )
        elapsed = time.time() - started
        self.assertEqual(
            sorted(self.reaped_pids(second_run.stdout)),
            sorted([first, second]),
            "both trees must be reaped: %r" % second_run.stdout,
        )
        self.assertLess(
            elapsed,
            grace * 1.5,
            "the grace must be shared, not per tree (%.1fs for a %ds grace)" % (elapsed, grace),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
