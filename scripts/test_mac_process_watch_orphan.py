#!/usr/bin/env python3
"""Synthetic tests for the orphaned fleet-agent-tree rule in mac-process-watch.sh.

The rule is OBSERVATIONAL: it reports the population that a signalling rule
could act on and it signals nothing.  These tests feed a fake process table
(ps), a fake working-directory table (lsof) and a fake launchd job table
through the script's no-lock test hook and assert what the rule reports.

Every table is a stub file, every path in a fixture is synthetic, HOME is a
temp dir and every pid in a fixture is a made-up number, so the suite reads
no real process table and touches no real host path or process.

Background: board row AFC-970.  Orphaned fleet agent helper trees (their
owning session exited, so they were re-parented to pid 1) held the Mac at
load 463 with 131 helper processes.  The rule reports such a tree only when
it is re-parented to pid 1, sits in a fleet lane, is owned by no launchd
job, and has burned no CPU across two observations at least 120s apart.

  python3 scripts/test_mac_process_watch_orphan.py

Runs on macOS and Linux.
"""

from __future__ import annotations

import os
import re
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

# The ps start time the rule hashes into the process identity.  A
# replacement process gets a different one.
START_A = "Fri Dec 11 09:00:00 2026"
START_B = "Fri Dec 11 09:00:07 2026"


def ps_row(pid: int, ppid: int, cpu: str, comm: str, start: str = START_A) -> str:
    """One row of the macOS `ps -ax -o pid=,ppid=,lstart=,time=,comm=` format."""
    return "%d %d %s %s %s" % (pid, ppid, start, cpu, comm)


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
        self.ps_count = self.root / "ps.count"
        self.ps_file_2 = self.root / "ps2.txt"
        self.lsof_file = self.root / "lsof.txt"
        self.launchd_file = self.root / "launchd.txt"
        self.launchd_count = self.root / "launchd.count"
        self._write_stubs()

    # -- stubs --------------------------------------------------------------
    def _write_stubs(self) -> None:
        ps = self.bin / "ps"
        ps.write_text(
            '#!/bin/sh\n# Fake process table.  STUB_PS_MODE=slow makes it stall.\n'
            '# The rule reads the table twice:  the planning read and the\n'
            '# decision read.  STUB_PS_FILE_2 answers the second read, so a\n'
            '# tree can be idle at the planning read and busy at the decision.\n'
            'if [ "${STUB_PS_MODE:-}" = "slow" ]; then sleep 3; fi\n'
            'n=$(cat "${STUB_PS_COUNT}" 2>/dev/null || echo 0)\n'
            'n=$((n + 1))\n'
            'echo "$n" >"${STUB_PS_COUNT}"\n'
            'if [ "$n" -ge 2 ] && [ -n "${STUB_PS_FILE_2:-}" ] && [ -f "${STUB_PS_FILE_2}" ]; then\n'
            '  cat "${STUB_PS_FILE_2}"\n'
            'else\n'
            '  cat "${STUB_PS_FILE}"\n'
            'fi\n'
        )
        lsof = self.bin / "lsof"
        lsof.write_text('#!/bin/sh\n# Fake cwd table in lsof -Fn form.\ncat "${STUB_LSOF_FILE}"\n')
        launchctl = self.bin / "launchctl"
        launchctl.write_text(
            "#!/bin/sh\n"
            '# Fake launchd inventory.  STUB_LAUNCHD_MODE scripts the answer,\n'
            "# and the mode may differ between the first read and the second.\n"
            'if [ "${1:-}" = "list" ]; then\n'
            '  n=$(cat "${STUB_LAUNCHD_COUNT}" 2>/dev/null || echo 0)\n'
            '  n=$((n + 1))\n'
            '  echo "$n" >"${STUB_LAUNCHD_COUNT}"\n'
            '  case "${STUB_LAUNCHD_MODE}" in\n'
            "    timeout) exec sleep 5 ;;\n"
            "    fail) exit 3 ;;\n"
            '    invalid) echo "this is not a launchctl table" ;;\n'
            "    timeout-second)\n"
            '      if [ "$n" -ge 2 ]; then exec sleep 5; fi ;;\n'
            "    fail-second)\n"
            '      if [ "$n" -ge 2 ]; then exit 3; fi ;;\n'
            "    invalid-second)\n"
            '      if [ "$n" -ge 2 ]; then echo "garbage output"; fi ;;\n'
            "  esac\n"
            '  cat "${STUB_LAUNCHD_FILE}"\n'
            "fi\n"
        )
        for path in (ps, lsof, launchctl):
            path.chmod(0o755)

    # -- fixtures -----------------------------------------------------------
    def set_ps(self, rows: list[str]) -> None:
        self.ps_file.write_text("".join(row + "\n" for row in rows))

    def set_ps_second(self, rows: list[str]) -> None:
        self.ps_file_2.write_text("".join(row + "\n" for row in rows))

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
        self,
        flag: str = "--orphan-plan",
        now: float = T0,
        launchd_mode: str = "ok",
        keep_call_count: bool = False,
        **env_extra: str,
    ) -> subprocess.CompletedProcess:
        if not keep_call_count:
            self.launchd_count.write_text("0\n")
            self.ps_count.write_text("0\n")
        env = {
            "PATH": "%s:%s" % (self.bin, os.environ.get("PATH", "/usr/bin:/bin")),
            "HOME": str(self.home),
            "ORPHAN_NOW": str(now),
            "ORPHAN_STATE": str(self.state),
            "ORPHAN_PS": str(self.bin / "ps"),
            "ORPHAN_LSOF": str(self.bin / "lsof"),
            "ORPHAN_LAUNCHCTL": str(self.bin / "launchctl"),
            "ORPHAN_LAUNCHCTL_TIMEOUT": "1",
            "STUB_PS_FILE": str(self.ps_file),
            "STUB_PS_FILE_2": str(self.ps_file_2),
            "STUB_PS_COUNT": str(self.ps_count),
            "STUB_LSOF_FILE": str(self.lsof_file),
            "STUB_LAUNCHD_FILE": str(self.launchd_file),
            "STUB_LAUNCHD_COUNT": str(self.launchd_count),
            "STUB_LAUNCHD_MODE": launchd_mode,
            "MAC_PROCESS_WATCH_ORPHAN_LANE_ROOTS": FIXTURE_ROOT,
            "MAC_PROCESS_WATCH_ORPHAN_EXCLUDE_DIRS": (
                FIXTURE_ROOT + "/protected:" + FIXTURE_ROOT + "/_managed"
            ),
        }
        env.update(env_extra)
        return subprocess.run(
            ["bash", str(SCRIPT), flag], env=env, capture_output=True, text=True, timeout=120
        )

    # -- helpers ------------------------------------------------------------
    def state_rows(self) -> dict[int, str]:
        rows = {}
        for line in self.state.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 5:
                rows[int(parts[0])] = parts[4]
        return rows

    def summary(self, out: str) -> str:
        for line in out.splitlines():
            if line.startswith("orphan summary"):
                return line
        return ""

    def row_line(self, out: str, pid: int) -> str:
        for line in out.splitlines():
            if line.startswith("orphan pid=%d " % pid):
                return line
        return ""

    def field(self, line: str, name: str) -> str:
        match = re.search(r"\b%s=(\S+)" % re.escape(name), line)
        return match.group(1) if match else ""


class RuleShape(unittest.TestCase):
    """The shipped rule must carry no signalling capability at all."""

    def setUp(self) -> None:
        self.text = SCRIPT.read_text(encoding="utf-8")
        start = self.text.index("# --- orphaned fleet agent helper trees (AFC-970)")
        end = self.text.index("# Test hooks: no lock, no pgrep, no kill.")
        section = self.text[start:end]
        # Comments describe the rule in prose (they mention the signals
        # they do NOT send); only the code is scanned.
        self.code = "\n".join(
            line for line in section.splitlines() if not line.lstrip().startswith("#")
        )

    def test_no_signalling_call_in_the_rule(self) -> None:
        for token in ("os.kill", "signal.", "SIGTERM", "SIGKILL", "killpg", "kill("):
            self.assertNotIn(token, self.code, "the orphan rule must not signal: %s" % token)

    def test_no_reap_hook_in_the_rule(self) -> None:
        self.assertNotIn("--orphan-reap", self.text)

    def test_the_rule_is_reachable_from_the_main_flow(self) -> None:
        self.assertIn("orphan_lane_trees", self.text)


class Population(unittest.TestCase):
    """What the rule reports and what it leaves alone."""

    setUp = Watch.setUp
    _write_stubs = Watch._write_stubs
    set_ps = Watch.set_ps
    set_ps_second = Watch.set_ps_second
    set_cwds = Watch.set_cwds
    set_launchd = Watch.set_launchd
    run_hook = Watch.run_hook
    state_rows = Watch.state_rows
    summary = Watch.summary
    row_line = Watch.row_line
    field = Watch.field

    def test_an_orphaned_lane_root_is_in_the_population(self) -> None:
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node")])
        self.set_cwds({500: LANE})
        self.set_launchd([])
        out = self.run_hook().stdout
        self.assertEqual(self.field(self.row_line(out, 500), "state"), "confirming")
        self.assertIn("roots=1", self.summary(out))

    def test_a_root_with_a_live_parent_is_never_a_candidate(self) -> None:
        self.set_ps([ps_row(500, 42, "0.00", "/usr/local/bin/node")])
        self.set_cwds({500: LANE})
        self.set_launchd([])
        out = self.run_hook().stdout
        self.assertEqual(self.row_line(out, 500), "")
        self.assertIn("roots=0", self.summary(out))

    def test_a_root_outside_a_lane_is_never_a_candidate(self) -> None:
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node")])
        self.set_cwds({500: "/Applications/SomeApp"})
        self.set_launchd([])
        out = self.run_hook().stdout
        self.assertEqual(self.row_line(out, 500), "")
        self.assertIn("roots=0", self.summary(out))

    def test_a_protected_directory_is_never_a_candidate(self) -> None:
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node")])
        self.set_cwds({500: PROTECTED, 501: MANAGED})
        self.set_launchd([])
        out = self.run_hook().stdout
        self.assertEqual(self.row_line(out, 500), "")
        self.assertEqual(self.row_line(out, 501), "")
        self.assertIn("roots=0", self.summary(out))

    def test_a_launchd_owned_root_is_never_a_candidate(self) -> None:
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node")])
        self.set_cwds({500: LANE})
        self.set_launchd([500])
        out = self.run_hook().stdout
        self.assertEqual(self.field(self.row_line(out, 500), "state"), "launchd-owned")
        self.assertNotIn("orphan confirmed", out)

    def test_an_idle_tree_is_confirmed_after_the_window(self) -> None:
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node")])
        self.set_cwds({500: LANE})
        self.set_launchd([])
        first = self.run_hook(now=T0).stdout
        self.assertEqual(self.field(self.row_line(first, 500), "state"), "confirming")
        second = self.run_hook(now=T0 + 200).stdout
        self.assertEqual(self.field(self.row_line(second, 500), "state"), "pending")
        self.assertIn("orphan confirmed pid=500", second)
        self.assertIn("confirmed=1", self.summary(second))

    def test_a_working_tree_is_not_confirmed(self) -> None:
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node")])
        self.set_cwds({500: LANE})
        self.set_launchd([])
        self.run_hook(now=T0)
        self.set_ps([ps_row(500, 1, "42.19", "/usr/local/bin/node")])
        out = self.run_hook(now=T0 + 200).stdout
        self.assertEqual(self.field(self.row_line(out, 500), "state"), "busy")
        self.assertNotIn("orphan confirmed", out)

    def test_a_tree_that_becomes_busy_after_the_planning_read_is_not_confirmed(self) -> None:
        # The planning read sees an idle tree and the decision read sees it
        # working.  The report must not call that an orphan.
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node")])
        self.set_ps_second([ps_row(500, 1, "42.19", "/usr/local/bin/node")])
        self.set_cwds({500: LANE})
        self.set_launchd([])
        self.run_hook(now=T0)
        out = self.run_hook(now=T0 + 200).stdout
        self.assertNotIn("orphan confirmed", out)
        self.assertIn("reason=became-busy", out)
        self.assertIn("confirmed=0", self.summary(out))

    def test_a_tree_that_becomes_busy_in_a_child_is_not_confirmed(self) -> None:
        # The same, with the work in the child:  the whole tree's CPU is
        # what the rule reads, so an idle root does not hide a busy child.
        self.set_ps(
            [
                ps_row(500, 1, "0.00", "/usr/local/bin/node"),
                ps_row(501, 500, "0.00", "/usr/local/bin/tsx"),
            ]
        )
        self.set_ps_second(
            [
                ps_row(500, 1, "0.00", "/usr/local/bin/node"),
                ps_row(501, 500, "42.19", "/usr/local/bin/tsx"),
            ]
        )
        self.set_cwds({500: LANE})
        self.set_launchd([])
        self.run_hook(now=T0)
        out = self.run_hook(now=T0 + 200).stdout
        self.assertNotIn("orphan confirmed", out)
        self.assertIn("reason=became-busy", out)
        self.assertIn("confirmed=0", self.summary(out))

    def test_a_tree_that_stays_idle_between_the_reads_is_confirmed(self) -> None:
        # The tree burned CPU across the confirmation interval and a little
        # more between the two reads.  Each interval is under the idle
        # threshold, so the decision must not read the confirmation
        # interval's CPU as this pass's activity.
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node")])
        self.set_ps_second([ps_row(500, 1, "0.00", "/usr/local/bin/node")])
        self.set_cwds({500: LANE})
        self.set_launchd([])
        self.run_hook(now=T0)
        self.set_ps([ps_row(500, 1, "0.90", "/usr/local/bin/node")])
        self.set_ps_second([ps_row(500, 1, "1.00", "/usr/local/bin/node")])
        out = self.run_hook(now=T0 + 200).stdout
        self.assertIn("orphan confirmed pid=500", out)
        self.assertIn("confirmed=1", self.summary(out))

    def test_the_cpu_of_the_whole_tree_counts(self) -> None:
        # The root is an idle wrapper; the child does the work.  A
        # root-only CPU check would call this tree idle.
        self.set_ps(
            [
                ps_row(500, 1, "0.00", "/usr/local/bin/node"),
                ps_row(501, 500, "0.00", "/usr/local/bin/tsx"),
            ]
        )
        self.set_cwds({500: LANE})
        self.set_launchd([])
        self.run_hook(now=T0)
        # The child starts working; the root stays idle.
        self.set_ps(
            [
                ps_row(500, 1, "0.00", "/usr/local/bin/node"),
                ps_row(501, 500, "42.19", "/usr/local/bin/tsx"),
            ]
        )
        out = self.run_hook(now=T0 + 200).stdout
        self.assertEqual(self.field(self.row_line(out, 500), "state"), "busy")
        self.assertNotIn("orphan confirmed", out)

    def test_the_report_mode_prints_the_population_and_no_verdict(self) -> None:
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node")])
        self.set_cwds({500: LANE})
        self.set_launchd([])
        self.run_hook(now=T0)
        out = self.run_hook(now=T0 + 200, flag="--orphan-report").stdout
        self.assertNotEqual(self.row_line(out, 500), "")
        self.assertNotIn("orphan confirmed", out)
        self.assertIn("orphan summary", out)

    def test_the_plan_mode_prints_the_population_and_the_verdict(self) -> None:
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node")])
        self.set_cwds({500: LANE})
        self.set_launchd([])
        self.run_hook(now=T0)
        out = self.run_hook(now=T0 + 200, flag="--orphan-plan").stdout
        self.assertNotEqual(self.row_line(out, 500), "")
        self.assertIn("orphan confirmed pid=500", out)

    def test_the_watch_mode_prints_the_summary_and_the_verdicts_only(self) -> None:
        # The scheduled path runs every two minutes; it logs the summary
        # and the verdicts and leaves the per-root lines to the dump.
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node")])
        self.set_cwds({500: LANE})
        self.set_launchd([])
        self.run_hook(now=T0)
        out = self.run_hook(now=T0 + 200, flag="--orphan-watch").stdout
        self.assertEqual(self.row_line(out, 500), "")
        self.assertIn("orphan confirmed pid=500", out)
        self.assertIn("orphan summary", out)

    def test_a_stale_streak_is_treated_as_a_fresh_observation(self) -> None:
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node")])
        self.set_cwds({500: LANE})
        self.set_launchd([])
        self.run_hook(now=T0)
        # The streak is older than the max age, so the old observation
        # cannot carry over.
        out = self.run_hook(now=T0 + 5000).stdout
        self.assertEqual(self.field(self.row_line(out, 500), "state"), "confirming")
        self.assertNotIn("orphan confirmed", out)


class Identity(unittest.TestCase):
    """A pid is not an identity: the command AND the start time are."""

    setUp = Watch.setUp
    _write_stubs = Watch._write_stubs
    set_ps = Watch.set_ps
    set_ps_second = Watch.set_ps_second
    set_cwds = Watch.set_cwds
    set_launchd = Watch.set_launchd
    run_hook = Watch.run_hook
    state_rows = Watch.state_rows
    summary = Watch.summary
    row_line = Watch.row_line
    field = Watch.field

    def test_a_replacement_with_the_same_pid_and_command_is_a_new_process(self) -> None:
        # Pass 1 sees one process; pass 2 sees a different process that
        # reuses the pid AND the command line.  Only the start time
        # tells them apart.
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node", START_A)])
        self.set_cwds({500: LANE})
        self.set_launchd([])
        self.run_hook(now=T0)
        first_identity = self.state_rows()[500]
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node", START_B)])
        out = self.run_hook(now=T0 + 200).stdout
        self.assertEqual(self.field(self.row_line(out, 500), "state"), "confirming")
        self.assertNotIn("orphan confirmed", out)
        self.assertNotEqual(self.state_rows()[500], first_identity)

    def test_a_replacement_after_the_verdict_point_is_never_carried_forward(self) -> None:
        # The same replacement, but now the old process had already
        # reached the point where a signalling rule would have acted.
        # The replacement must not inherit that verdict, and nothing may
        # be signalled, because the rule cannot signal at all.
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node", START_A)])
        self.set_cwds({500: LANE})
        self.set_launchd([])
        self.run_hook(now=T0)
        self.run_hook(now=T0 + 200)
        settled = self.run_hook(now=T0 + 400).stdout
        self.assertEqual(self.field(self.row_line(settled, 500), "state"), "pending")
        # The pid is reused by a new process with the same command.
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node", START_B)])
        out = self.run_hook(now=T0 + 600).stdout
        self.assertEqual(self.field(self.row_line(out, 500), "state"), "confirming")
        self.assertNotIn("orphan confirmed", out)
        self.assertNotIn("orphan skipped", out)

    def test_the_identity_is_the_command_and_the_start_time(self) -> None:
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node", START_A)])
        self.set_cwds({500: LANE})
        self.set_launchd([])
        self.run_hook(now=T0)
        identity = self.state_rows()[500]
        self.assertEqual(len(identity), 16)
        # Same command, different start time: a different identity.
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node", START_B)])
        self.run_hook(now=T0 + 200)
        self.assertNotEqual(self.state_rows()[500], identity)


class LaunchdInventory(unittest.TestCase):
    """An unreadable launchd inventory is unknown, never empty."""

    setUp = Watch.setUp
    _write_stubs = Watch._write_stubs
    set_ps = Watch.set_ps
    set_ps_second = Watch.set_ps_second
    set_cwds = Watch.set_cwds
    set_launchd = Watch.set_launchd
    run_hook = Watch.run_hook
    state_rows = Watch.state_rows
    summary = Watch.summary
    row_line = Watch.row_line
    field = Watch.field

    def _candidate(self) -> None:
        """A lane root that has been idle long enough to be a candidate."""
        self.set_ps([ps_row(500, 1, "0.00", "/usr/local/bin/node")])
        self.set_cwds({500: LANE})
        self.set_launchd([])

    def _assert_no_candidate(self, out: str) -> None:
        self.assertNotIn("orphan confirmed", out)
        self.assertIn("launchd=unreadable", self.summary(out))

    def test_a_timeout_at_the_first_read_reports_no_candidate(self) -> None:
        self._candidate()
        out = self.run_hook(launchd_mode="timeout").stdout
        self.assertEqual(self.field(self.row_line(out, 500), "state"), "launchd-unreadable")
        self._assert_no_candidate(out)

    def test_a_failure_at_the_first_read_reports_no_candidate(self) -> None:
        self._candidate()
        out = self.run_hook(launchd_mode="fail").stdout
        self.assertEqual(self.field(self.row_line(out, 500), "state"), "launchd-unreadable")
        self._assert_no_candidate(out)

    def test_invalid_output_at_the_first_read_reports_no_candidate(self) -> None:
        self._candidate()
        out = self.run_hook(launchd_mode="invalid").stdout
        self.assertEqual(self.field(self.row_line(out, 500), "state"), "launchd-unreadable")
        self._assert_no_candidate(out)

    def test_a_timeout_at_the_second_read_reports_no_candidate(self) -> None:
        self._candidate()
        self.run_hook(now=T0)
        out = self.run_hook(now=T0 + 200, launchd_mode="timeout-second").stdout
        self.assertEqual(self.field(self.row_line(out, 500), "state"), "pending")
        self.assertIn("orphan skipped pid=500", out)
        self.assertIn("reason=launchd-unreadable", out)
        self._assert_no_candidate(out)

    def test_a_failure_at_the_second_read_reports_no_candidate(self) -> None:
        self._candidate()
        self.run_hook(now=T0)
        out = self.run_hook(now=T0 + 200, launchd_mode="fail-second").stdout
        self.assertIn("orphan skipped pid=500", out)
        self.assertIn("reason=launchd-unreadable", out)
        self._assert_no_candidate(out)

    def test_invalid_output_at_the_second_read_reports_no_candidate(self) -> None:
        self._candidate()
        self.run_hook(now=T0)
        out = self.run_hook(now=T0 + 200, launchd_mode="invalid-second").stdout
        self.assertIn("orphan skipped pid=500", out)
        self.assertIn("reason=launchd-unreadable", out)
        self._assert_no_candidate(out)

    def test_a_slow_read_cannot_outlast_the_budget(self) -> None:
        # The watch lock goes stale at 180 s, so the rule bounds itself:
        # a stalled read burns the budget and the rule then answers
        # nothing rather than running on.
        self._candidate()
        out = self.run_hook(
            ORPHAN_BUDGET_SEC="1", STUB_PS_MODE="slow"
        ).stdout
        self.assertIn("orphan budget exhausted", out)
        self.assertIn("budget=exhausted", self.summary(out))
        self.assertNotIn("orphan confirmed", out)

    def test_a_readable_inventory_reports_a_candidate(self) -> None:
        self._candidate()
        self.run_hook(now=T0)
        out = self.run_hook(now=T0 + 200).stdout
        self.assertIn("orphan confirmed pid=500", out)
        self.assertIn("launchd=ok", self.summary(out))


if __name__ == "__main__":
    unittest.main(verbosity=2)
