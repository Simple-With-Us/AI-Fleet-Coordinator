#!/bin/bash
# Check expected Mac always-on jobs.  Restart the ones that are down.
# Scheduled; must not stay up.  Writes only names and status - never env
# or secret values.
#
#   bash ~/apps/mac-process-watch.sh
#   MAC_PROCESS_WATCH_RESTART=0 bash ~/apps/mac-process-watch.sh   # log only
#   tail -f ~/Library/Logs/mac-process-watch.log
#
# launchd: com.jay.mac-process-watch every 120s.
# Tracked copy: AI-Fleet-Coordinator/scripts/mac-process-watch.sh
# Live copy launchd runs: ~/apps/mac-process-watch.sh
#
# Restarts (always-on only):
#   - pm2 daemon dead or 3+ jobs missing -> pm2 resurrect ONLY when
#     ~/.pm2/dump.pm2 lists every expected job.  A short/poisoned dump
#     must not be resurrected.  Incomplete dump -> start from ecosystem
#     then `pm2 save`.
#   - one/two pm2 jobs down -> pm2 restart, or pm2 start ecosystem --only
#   - pm2 jlist hangs >8s -> kill stray CLIs.  If God pid is still alive,
#     skip inventory (slow RPC under CPU load).  Only kill God + restore_bulk
#     when the pidfile is dead.  Killing a live God orphans listeners and
#     the resurrect crash-loops on AddrInUse.
#     (dump-complete resurrect OR ecosystem start — never poison dump)
#   - grok-leader down while ~/.grok/leader.sock is bound -> SKIP (do not
#     start a second leader; TUI/Grok Code may hold the lock).  Use
#     /usr/sbin/lsof (LaunchAgent PATH historically omitted /usr/sbin, so
#     bare `lsof` was a no-op and watch treated lock-held as DOWN).
#   - grok-leader status=errored while lock-held -> pm2 stop (not restart)
#     so the job is stopped instead of a 355-restart storm.
#   - local /health for xcode-health: curl rc 7
#     (connection refused) -> pm2 restart that job at once.  Any other
#     failure (timeout, empty reply, HTTP error) is SLOW, not dead: it
#     must repeat MAC_PROCESS_WATCH_HTTP_SLOW_STRIKES (default 3) runs in
#     a row before the restart.  See the comment at the HTTP loop.
#   - shellular process up but the relay is provably still down (handshake
#     fail / retry loop newer than the last Connected line,
#     seen on two passes >=120s apart, 180s grace after a restart) -> kill
#     pid (God autorestarts).  A fresh "Connection lost ... Reconnecting"
#     alone is never enough.  shellular-error.log is copy-truncated past
#     256 KB (pm2-logrotate is not installed).
#   - orphaned fleet agent helper tree (re-parented to pid 1, working
#     directory in a fleet lane, owned by no launchd job, idle across two
#     passes >=120s apart) -> REPORTED, never signalled.  This rule is
#     observational: it reports the population a signalling rule could
#     act on and it sends no signal at all -- there is no os.kill, no
#     SIGTERM and no SIGKILL in it, and no flag that turns one on.
#     (AFC-970: 131 orphaned helper processes had the Mac at load 463.)
#   - launchd always-on not-loaded -> bootstrap plist (if not disabled).
#     "Loaded" is probed by the Label the plist declares, and a bootstrap
#     launchd refuses because that label is already loaded (EIO 5 /
#     same-label import) is logged OK already-loaded, not FAIL.
#   - launchd always-on loaded, no pid -> kickstart (not -k)
#   - app.botfleet.server (renamed from com.jay.botfleet-server on
#     2026-09-22; the legacy label is an alias) is UP when
#     127.0.0.1:8799 /health is 200 (BotFleet.app often owns the harness;
#     launchd must not steal the port)
#   - app.botfleet.server is NEVER bootstrapped or kickstarted while a
#     BotFleet update holds ~/Library/Caches/BotFleet/update.lock (live
#     owner pid).  The updater boots the harness out on purpose and
#     restarts it itself; a watch bootstrap mid-apply made launchd refuse
#     the updater's rollback bootstrap on 2026-10-01.
# Scheduled / on-trigger (must stay loaded, must NOT stay running):
#   - if not-loaded and not disabled -> bootstrap so the timer can fire
#   - idle (no pid) is correct -- do not kickstart
#   - never bootstrap com.jay.ios-ship-now (RunAtLoad would ship TestFlight)
#   - never bootstrap com.PM2 (LaunchOnlyOnce)
#   - steal stale run-locks for merge-shepherd (>2h)
# Does NOT touch: disabled labels (com.jay.shellular, com.jay.imessage-grok,
# retired launchd), vendor timers, com.PM2, cloudflared (root).
# Backoff: at most 4 restarts per key per hour.  After that, log SKIP.

set -uo pipefail

LOG="${HOME}/Library/Logs/mac-process-watch.log"
CMDLOG="${HOME}/Library/Logs/mac-process-watch.cmd.log"
STATE="${HOME}/Library/Logs/mac-process-watch.state"
LOCKDIR="${HOME}/Library/Logs/mac-process-watch.lockdir"
ECOSYSTEM="${HOME}/apps/pm2-ecosystem.config.cjs"
DUMP="${HOME}/.pm2/dump.pm2"
STAMP="$(date '+%Y-%m-%d %H:%M:%S')"
NOW="$(date +%s)"
RESTART="${MAC_PROCESS_WATCH_RESTART:-1}"
MAX_RESTARTS=4
WINDOW_SEC=3600
LOCK_STALE_SEC=180
LSOF="${LSOF:-/usr/sbin/lsof}"
mkdir -p "$(dirname "$LOG")"

# True when a live process (usually this TUI) already owns the leader
# socket.  Bare `lsof` is /usr/sbin/lsof on macOS; launchd PATH without
# /usr/sbin makes `command -v lsof` fail, which is how the skip became
# DOWN + restart-storm on 2026-08-21.
grok_leader_lock_held() {
  local sock="${HOME}/.grok/leader.sock"
  [ -S "$sock" ] || return 1
  if [ -x "$LSOF" ] && "$LSOF" "$sock" >/dev/null 2>&1; then
    return 0
  fi
  if command -v lsof >/dev/null 2>&1 && lsof "$sock" >/dev/null 2>&1; then
    return 0
  fi
  pgrep -f '/[.]grok/bin/grok .* leader' >/dev/null 2>&1
}

# Deprecated / off-Mac (do not watch or resurrect): mac-collab, mac-collab-litestream,
# mac-collab-sync and mac-collab-writeback (all retired 2026-10-19, AFC-363;  the board
# archive is gone, Linear is the tracker), scout, senate-relay,
# senate-tunnel, residential-proxy, Congress/Socratic/Usage mac-xcode runners,
# seat-mcp and standalone grok-acp (retired 2026-11-27, AFC-926).
# Slack retired on 2026-10-07: cursor-slack-sync and the slack-agent-inbox
# launchd job are gone and must not be watched or resurrected.
# The BotFleet MCP server is not in this list:  the owner parked it on purpose
# (BotFleet stopped.marker, Oct 25 2026), and the BotFleet Control app's Fleet
# Services section manages it through pm2 instead.  The Mac's installed copy of
# this script already omits it;  this tracked copy had not caught up.
expect_pm2=(
  shellular
  vision-worker
  xcode-health
  agy-acp
  grok-leader
  clutch-web
)

# "label plist-basename [alias-label...]"  (plists live in ~/Library/LaunchAgents)
# An alias is a former label of the same job: loaded or disabled under the
# alias counts as the job, and <alias>.plist is the bootstrap fallback when
# the primary plist is missing (mirrors the BotFleet updater's
# harnessBootstrapPlist for Macs that only have the legacy-named plist).
expect_launchd=(
  "com.jay.claude-remote-control com.jay.claude-remote-control.plist"
  "com.jay.code-main-keeper com.jay.code-main-keeper.plist"
  "app.botfleet.server app.botfleet.server.plist com.jay.botfleet-server"
)
BOTFLEET_LABEL="app.botfleet.server"

# The BotFleet updater's run lock (scripts/update-botfleet-mac.mjs
# acquireDirectoryLock): a directory holding owner.json {pid, mode,
# startedAt}.  Same env override the updater honors.  Exact path only --
# the updater renames dead locks to update.lock.stale-*.
BOTFLEET_UPDATE_LOCK="${BOTFLEET_UPDATE_LOCK:-${HOME}/Library/Caches/BotFleet/update.lock}"
# A lock older than this is ignored (pid reuse after a crashed updater
# must not silence the harness watch forever).  Per phase; prepare and
# apply each take their own lock.
BOTFLEET_UPDATE_LOCK_MAX_AGE="${MAC_PROCESS_WATCH_UPDATE_LOCK_MAX_AGE:-7200}"
BOTFLEET_HEALTH_URL="${MAC_PROCESS_WATCH_BOTFLEET_HEALTH_URL:-http://127.0.0.1:8799/health}"

# Timers / calendar / interval jobs.  Must be loaded so they can fire.
# Idle (no pid) is expected.  Do not add ios-ship-now or com.PM2.
# Retired 2026-10-10 (owner Sun, Oct 11):  com.jay.disk-janitor, com.jay.mac-cleanup and
# com.jay.mac-resource-watch (HogHunter takes over and manages those scripts directly), and
# com.jay.imessage-accountant-forward.  They have no plist, so do not expect them here.
expect_scheduled=(
  "com.jay.merge-shepherd com.jay.merge-shepherd.plist"
  "com.jay.mac-process-watch com.jay.mac-process-watch.plist"
  "com.jays.mac-server-watchdog com.jays.mac-server-watchdog.plist"
  "com.jays.antigravity-usage-collector com.jays.antigravity-usage-collector.plist"
  "com.jays.subscription-quota-collector com.jays.subscription-quota-collector.plist"
  "com.jay.provider-knob-sync com.jay.provider-knob-sync.plist"
  "com.jay.fleet-gdrive-backup com.jay.fleet-gdrive-backup.plist"
  "com.jay.fleet-work-backup com.jay.fleet-work-backup.plist"
  "com.jay.grok-idle-unload com.jay.grok-idle-unload.plist"
  "com.jay.sim-idle-reaper com.jay.sim-idle-reaper.plist"
  "com.jay.needs-owner-notify com.jay.needs-owner-notify.plist"
  "com.jay.mac-facts-publish com.jay.mac-facts-publish.plist"
  "com.jay.ios-testflight-freshness com.jay.ios-testflight-freshness.plist"
)

# Program paths that must exist for a trigger to succeed.
expect_files=(
  "${HOME}/apps/mac-process-watch.sh"
  "${HOME}/apps/pm2-ecosystem.config.cjs"
  "${HOME}/.claude-merge-shepherd/run.sh"
  "${HOME}/.claude-merge-shepherd/merge-shepherd.sh"
  "${HOME}/Code/Usage-Monitor/scripts/ops/mac-server-watchdog.sh"
  "${HOME}/Code/Usage-Monitor/scripts/antigravity-usage-collector.mjs"
  "${HOME}/Code/Usage-Monitor/scripts/subscription-quota-collector.mjs"
  "${HOME}/apps/check-hetzner-cx43.sh"
  "${HOME}/Code/Socratic-Trade/scripts/sync-provider-knobs.sh"
  "${HOME}/apps/ios-fleet/ship-now-gui.sh"
  "${HOME}/apps/grok-acp-runtime/grok-idle-unload.py"
  "${HOME}/apps/sim-idle-reaper.py"
  "${HOME}/apps/clutch-runtime/scripts/start-web.sh"
  "${HOME}/apps/clutch-runtime/scripts/serve-tailscale.sh"
  "${HOME}/apps/fleet-gdrive-backup/run.sh"
  "${HOME}/apps/fleet-gdrive-backup/backup-fleet-to-gdrive.py"
  "${HOME}/apps/fleet-gdrive-backup/sync-fleet-agent-config-to-gdrive.py"
  "${HOME}/apps/fleet-work-backup/fleet_work_backup.py"
  "${HOME}/apps/botfleet-server-start.sh"
  "${HOME}/apps/needs-owner/needs-owner"
  "${HOME}/apps/fleet-facts/mac-facts-publish"
  "${HOME}/apps/ios-fleet/ios_testflight_freshness.mjs"
)

log() {
  echo "$STAMP  $*" >>"$LOG"
}

# Return 0 if dump.pm2 lists every name in "$@".  1 = missing file,
# unreadable JSON, empty need-list, or any expected name absent.
# pm2 save writes a JSON array of process objects (name and/or pm2_env.name).
dump_covers_expected() {
  dump_path="$1"
  shift
  [ -f "$dump_path" ] || return 1
  [ "$#" -gt 0 ] || return 1
  python3 -c '
import json, sys
path = sys.argv[1]
need = sys.argv[2:]
try:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
except Exception:
    raise SystemExit(1)
if isinstance(data, dict):
    apps = data.get("apps") or data.get("processes") or []
elif isinstance(data, list):
    apps = data
else:
    raise SystemExit(1)
names = set()
for p in apps:
    if not isinstance(p, dict):
        continue
    n = p.get("name")
    if n:
        names.add(n)
    env = p.get("pm2_env")
    if isinstance(env, dict):
        en = env.get("name")
        if en:
            names.add(en)
missing = [n for n in need if n not in names]
raise SystemExit(0 if not missing else 1)
' "$dump_path" "$@"
}

# --- shellular relay liveness (process up, cloud dead) -------------------
# Shellular can stay "online" in pm2 while its cloud relay is dead
# (1006 / ECONNRESET).  Bounce the node pid so God autorestarts it -- but
# only when the relay is PROVABLY still down, because Shellular normally
# reconnects by itself within seconds (2026-10-08: 71 of 187 "Connection
# lost" lines reconnected in <=5s, 35 of 54 handshake failures recovered
# unaided) and the old rule killed it mid-reconnect: 29 DOWN lines and 17
# kills in one day.  Rules, in order:
#   1. Baseline = the latest of: a "Connected to server" / "Reconnected to
#      server" / client-connected line in shellular-out.log, the latest
#      "Shellular CLI v" start banner, and the process start time.
#   2. Evidence = relay failure lines (shellular-error.log: "Closed before
#      handshake", "Relay wss://... failed", "No relay responded";
#      shellular-out.log: "Retrying in") strictly newer than the baseline.
#      Older lines are history, never evidence.  An ioreg failure is NOT
#      evidence: node-machine-id runs it at module load, before the banner
#      and in the same second as the process start, so it can never be
#      newer than the baseline; today it throws and pm2 crash-loops the
#      process instead of leaving a silent zombie.
#   3. No evidence, evidence older than 20 minutes, or missing/unparseable
#      logs -> healthy.
#   4. Grace: 180s after any (re)start -> healthy, whatever the logs say.
#   5. Evidence must stand on two watch passes at least 120s apart with no
#      recovery between them (state file ${STATE}.shellular holds
#      "first last baseline").  Only then exit 0 (= dead, kill).
# Exit 0 = dead (kill), 1 = leave it.  One verdict line on stdout.
# Knobs: MAC_PROCESS_WATCH_SHELLULAR_CONFIRM_SEC (120), _GRACE_SEC (180),
# _STALE_SEC (1200), _STATE_MAX_AGE_SEC (900).  Test overrides:
# SHELLULAR_ERR_LOG, SHELLULAR_OUT_LOG, SHELLULAR_STATE, SHELLULAR_NOW,
# SHELLULAR_START_EPOCH, SHELLULAR_PID, SHELLULAR_PS (stub for `ps`).
shellular_relay_dead() {
  SHELLULAR_STATE_DEFAULT="${STATE}.shellular" python3 - <<'PY'
import os, re, subprocess, sys, time
from pathlib import Path

home = Path.home()
env = os.environ
err = Path(env.get("SHELLULAR_ERR_LOG") or home / ".pm2/logs/shellular-error.log")
out = Path(env.get("SHELLULAR_OUT_LOG") or home / ".pm2/logs/shellular-out.log")
state = Path(env.get("SHELLULAR_STATE") or env["SHELLULAR_STATE_DEFAULT"])


def num(name, default):
    try:
        v = float(env.get(name, ""))
        return v if v > 0 else default
    except ValueError:
        return default


now = float(env.get("SHELLULAR_NOW") or time.time())
confirm = num("MAC_PROCESS_WATCH_SHELLULAR_CONFIRM_SEC", 120.0)
grace = num("MAC_PROCESS_WATCH_SHELLULAR_GRACE_SEC", 180.0)
stale = num("MAC_PROCESS_WATCH_SHELLULAR_STALE_SEC", 1200.0)
state_max_age = num("MAC_PROCESS_WATCH_SHELLULAR_STATE_MAX_AGE_SEC", 900.0)

PREFIX = re.compile(r"^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d):\s?(.*)$")


def read_lines(path, max_bytes=262144):
    """[(epoch, message)] from the tail of a pm2 log; lines without a stamp skipped."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            data = fh.read().decode("utf-8", "ignore")
    except OSError:
        return []
    lines = data.splitlines()
    if size > max_bytes and lines:
        lines = lines[1:]  # first line is cut mid-way
    rows = []
    for line in lines:
        m = PREFIX.match(line)
        if not m:
            continue
        y, mo, d, h, mi, s = (int(x) for x in m.groups()[:6])
        try:
            ts = time.mktime((y, mo, d, h, mi, s, 0, 0, -1))
        except (OverflowError, ValueError):
            continue
        rows.append((ts, m.group(7)))
    return rows


def etime_to_seconds(text):
    """ps etime: [[dd-]hh:]mm:ss"""
    text = text.strip()
    if not text:
        return None
    days = 0
    if "-" in text:
        d, text = text.split("-", 1)
        days = int(d)
    parts = [int(p) for p in text.split(":")]
    if len(parts) == 2:
        parts = [0] + parts
    if len(parts) != 3:
        return None
    return days * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def process_start():
    raw = env.get("SHELLULAR_START_EPOCH", "").strip()
    if raw:
        try:
            return float(raw)
        except ValueError:
            return 0.0
    pid = env.get("SHELLULAR_PID", "").strip()
    if not pid.isdigit():
        return 0.0
    try:
        res = subprocess.run(
            [env.get("SHELLULAR_PS") or "/bin/ps", "-p", pid, "-o", "etime="],
            capture_output=True,
            text=True,
            timeout=10,
        )
        secs = etime_to_seconds(res.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0.0
    return now - secs if secs is not None else 0.0


def finish(code, message):
    if message:
        print(message)
    sys.exit(code)


def clear_state():
    try:
        state.unlink()
    except OSError:
        pass


OK = re.compile(r"(?<!dis)connected to server|(?<!dis)connected on", re.I)
BANNER = re.compile(r"Shellular CLI v")
HANDSHAKE = re.compile(r"Closed before handshake|Relay wss://.*failed|No relay responded")
RETRY = re.compile(r"Retrying in \d")

err_rows = read_lines(err)
out_rows = read_lines(out)

last_ok = max([t for t, m in out_rows if OK.search(m)], default=0.0)
last_banner = max([t for t, m in out_rows if BANNER.search(m)], default=0.0)
start = max(last_banner, process_start())
baseline = max(last_ok, start)

evidence = [t for t, m in err_rows if t > baseline and HANDSHAKE.search(m)]
evidence += [t for t, m in out_rows if t > baseline and RETRY.search(m)]

if not evidence:
    clear_state()
    finish(1, "")
newest = max(evidence)
if start and now - start < grace:
    clear_state()
    finish(1, "grace start=%ds ago left=%ds" % (now - start, grace - (now - start)))
if now - newest > stale:
    clear_state()
    finish(1, "stale-evidence newest=%ds ago" % (now - newest))

first = last = None
saved_baseline = None
try:
    parts = state.read_text().split()
    first, last, saved_baseline = float(parts[0]), float(parts[1]), float(parts[2])
except (OSError, ValueError, IndexError):
    pass
# The baseline can be a start time derived from `ps` etime, which jitters by a
# second or so between passes; only a real move forward (a recovery or restart
# happened) resets the streak.
if first is None or now - last > state_max_age or baseline > saved_baseline + 5 or first > now:
    first = now
try:
    state.parent.mkdir(parents=True, exist_ok=True)
    tmp = state.with_name(state.name + ".tmp.%d" % os.getpid())
    tmp.write_text("%d %d %d\n" % (first, now, baseline))
    os.replace(tmp, state)
except OSError:
    pass  # cannot persist: never kill on a single pass

age = now - first
if age >= confirm:
    clear_state()
    finish(0, "unrecovered=%ds evidence=%d newest=%ds ago" % (age, len(evidence), now - newest))
finish(1, "suspect age=%ds/%ds evidence=%d newest=%ds ago" % (age, confirm, len(evidence), now - newest))
PY
}

# pm2-logrotate is not installed on this Mac (~/.pm2/modules is empty), so
# shellular-error.log only ever grew and kept its failure lines for days.
# Copy-truncate it past a size: one .1 generation, same inode, so pm2's
# append handle keeps writing.  The OUT log is left alone -- it holds the
# "Connected" markers the check above reads.
rotate_shellular_error_log() {
  local f="${SHELLULAR_ERR_LOG:-${HOME}/.pm2/logs/shellular-error.log}"
  local max="${MAC_PROCESS_WATCH_SHELLULAR_ERR_MAX_BYTES:-262144}" size
  [ -f "$f" ] || return 0
  case "$max" in '' | *[!0-9]*) max=262144 ;; esac
  size="$(wc -c <"$f" 2>/dev/null | tr -d ' ')"
  case "$size" in '' | *[!0-9]*) return 0 ;; esac
  [ "$size" -gt "$max" ] || return 0
  if cp "$f" "$f.1" 2>/dev/null && : >"$f"; then
    log "ROTATE  shellular-error.log  size=${size}B max=${max}B kept=shellular-error.log.1"
  else
    log "FAIL  shellular-error.log  rotate-failed size=${size}B"
  fi
}

# --- orphaned fleet agent helper trees (AFC-970) -----------------------
# A fleet agent lane can leave its helper tree behind: the session that
# owned it exits, the tree is re-parented to pid 1, and it keeps running
# with the lane as its working directory.  On 2026-12-09 that residue
# reached 131 helper processes (246 with descendants) holding 5.6 GB, and
# the Mac sat at load 463 (board row AFC-970).
#
# THIS REVISION IS OBSERVATIONAL.  It reports the population that a
# signalling rule could act on and it signals nothing: there is no
# os.kill, no SIGTERM and no SIGKILL anywhere in this rule.  The
# signalling capability is not behind a flag either; it is not here.
#
# A tree is a candidate only when ALL of these hold, and every one of
# them is re-checked at the decision read, against the live process
# tables and not against a cached earlier pass:
#   1. The root is re-parented to pid 1 -- its owning session is gone.
#      A live parent means the tree is still somebody's child: never
#      reported as a candidate.
#   2. Its working directory is inside a fleet lane directory
#      (MAC_PROCESS_WATCH_ORPHAN_LANE_ROOTS).  Any lane layout counts
#      under a lane root; the lane name is never matched.
#   3. No launchd job owns it.  `launchctl list` reports a PID column;
#      a PID listed there is never a candidate.  An inventory that
#      cannot be read is NOT an empty inventory: a timeout, a non-zero
#      exit or output that does not parse leaves every process in the
#      population unreported as a candidate, and says so.
#   4. The tree is idle: the CPU it burns between two observations at
#      least CONFIRM_SEC apart stays under IDLE_CPU_SEC.  The whole tree
#      is measured, not only the root -- the root of a working tree is
#      often an idle wrapper whose children do the work, so a root-only
#      check would misjudge live work.
#   5. It is not protected: the live MiniMax Code tree and the managed
#      runtime checkout are never reported as a candidate, and the
#      owner's own applications never sit in a lane.
#
# IDENTITY.  A pid is not an identity.  The identity of a process is its
# command together with its start time (`ps -o lstart=`), hashed.  The
# hash is carried in the streak file through the whole observation
# window and rechecked at the decision read, so a process that was
# replaced -- even by one that reuses the pid AND the command line --
# is never carried forward as the same process.  `ps -o time=` is
# elapsed CPU time and cannot serve as an identity: two different
# processes can show the same CPU time.
#
# BUDGET.  The rule runs inside the watch lock, and the lock goes stale
# at LOCK_STALE_SEC (180), so a rule that could take as long as the
# stale window would let a second watch instance steal the lock while
# this pass is still running.  Every external call is therefore bounded
# by what is left of the rule's total budget (20 s by default), and a
# budget that runs out leaves the remaining reads unanswered: the rule
# says so and reports nothing as a candidate.
#
# Knobs: MAC_PROCESS_WATCH_ORPHAN_CONFIRM_SEC (120), _IDLE_CPU_SEC (1),
# _STATE_MAX_AGE_SEC (900), _BUDGET_SEC (20), _LANE_ROOTS, _EXCLUDE_DIRS.
# Test overrides: ORPHAN_NOW, ORPHAN_STATE, ORPHAN_MODE (report | plan |
# watch), ORPHAN_PS, ORPHAN_LSOF, ORPHAN_LAUNCHCTL, ORPHAN_LAUNCHCTL_TIMEOUT,
# ORPHAN_BUDGET_SEC.
#
# The modes differ only in what is printed.  `report` prints the
# population (one line per root) and the summary; `plan` prints the same
# and adds the verdict line of every candidate (confirmed, or skipped
# with the reason); `watch` is the scheduled path and prints the summary
# and the verdicts but not the per-root lines, so a pass every two
# minutes does not fill the watch log.  All three maintain the
# observation streak and all three do the same two reads.
orphan_lane_trees() {
  ORPHAN_STATE_DEFAULT="${STATE}.orphan-lanes" LSOF="$LSOF" python3 - <<'PY'
import hashlib
import os
import subprocess
import time
from pathlib import Path

env = os.environ


def num(name, default):
    try:
        v = float(env.get(name, ""))
        return v > 0 and v or default
    except ValueError:
        return default


now = float(env.get("ORPHAN_NOW") or time.time())
confirm = num("MAC_PROCESS_WATCH_ORPHAN_CONFIRM_SEC", 120.0)
idle_cpu = num("MAC_PROCESS_WATCH_ORPHAN_IDLE_CPU_SEC", 1.0)
state_max_age = num("MAC_PROCESS_WATCH_ORPHAN_STATE_MAX_AGE_SEC", 900.0)
launchctl_timeout = num("ORPHAN_LAUNCHCTL_TIMEOUT", 30.0)
budget = num("ORPHAN_BUDGET_SEC", num("MAC_PROCESS_WATCH_ORPHAN_BUDGET_SEC", 20.0))
budget_start = time.time()
budget_hit = False
mode = (env.get("ORPHAN_MODE") or "plan").strip()
if mode not in ("report", "plan", "watch"):
    mode = "plan"
state = Path(env.get("ORPHAN_STATE") or env["ORPHAN_STATE_DEFAULT"])
ps_cmd = env.get("ORPHAN_PS") or "ps"
lsof_cmd = env.get("ORPHAN_LSOF") or env.get("LSOF") or "/usr/sbin/lsof"
launchctl_cmd = env.get("ORPHAN_LAUNCHCTL") or "launchctl"
SELF = os.getpid()
PARENT = os.getppid()


def roots_of(name, default):
    out = []
    for part in (env.get(name) or default).split(":"):
        part = part.strip()
        if part:
            out.append(part.rstrip("/") + "/")
    return tuple(out)


def strictly_under(path, roots):
    """True when path sits strictly below one of the roots."""
    for r in roots:
        if path.startswith(r) and path != r[:-1]:
            return True
    return False


def under_or_equal(path, roots):
    """True when path is a root itself or sits below one of them."""
    for r in roots:
        if path.startswith(r) or path == r[:-1]:
            return True
    return False


lane_roots = roots_of(
    "MAC_PROCESS_WATCH_ORPHAN_LANE_ROOTS",
    "/Volumes/External/Lanes:/Users/jay/apps/lanes")
excludes = roots_of(
    "MAC_PROCESS_WATCH_ORPHAN_EXCLUDE_DIRS",
    "/Users/jay/apps/clutch-runtime:/Users/jay/apps/lanes/_managed")


def budget_left():
    """Seconds left of the rule's total budget."""
    return budget - (time.time() - budget_start)


def run_cmd(cmd, timeout=30):
    """(stdout, ok).  ok is False on a timeout, a spawn error or a
    non-zero exit.  An unreadable command is never an empty answer.
    The call is also bounded by what is left of the total budget, so
    the rule cannot outlast the watch lock's stale window."""
    global budget_hit
    left = budget_left()
    if left <= 0:
        budget_hit = True
        return "", False
    try:
        res = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=min(timeout, left))
    except (OSError, subprocess.TimeoutExpired):
        if budget_left() <= 0:
            budget_hit = True
        return "", False
    if res.returncode != 0:
        return res.stdout or "", False
    return res.stdout or "", True


def parse_cpu(text):
    """macOS ps time: MM:SS.hh (or HH:MM:SS.hh) -> seconds."""
    total = 0.0
    for part in text.strip().split(":"):
        try:
            total = total * 60.0 + float(part)
        except ValueError:
            return 0.0
    return total


def parse_ps(text):
    """pid -> {ppid, cpu, comm, start}.  start is the ps start time."""
    procs = {}
    for line in text.splitlines():
        parts = line.split(None, 8)
        if len(parts) < 8:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
        except ValueError:
            continue
        procs[pid] = {
            "ppid": ppid,
            "start": " ".join(parts[2:7]),
            "cpu": parse_cpu(parts[7]),
            "comm": parts[8].strip() if len(parts) > 8 else "",
        }
    return procs


def identity_of(info):
    """The stable identity of one process: its command AND its start
    time.  A pid is not an identity, and neither is a command alone."""
    raw = ("%s\x00%s" % (info.get("comm", ""), info.get("start", ""))).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def parse_lsof(text):
    """lsof -Fn: p<pid>, f<fd>, n<name>."""
    out = {}
    pid = None
    want = False
    for line in text.splitlines():
        if line.startswith("p"):
            rest = line[1:].split()
            pid = rest[0] if rest else None
            want = False
        elif line.startswith("f"):
            want = line.strip() == "fcwd"
        elif line.startswith("n") and pid and want:
            out.setdefault(pid, line[1:])
            pid = None
            want = False
    return out


def read_cwds(cmd):
    """(cwds, ok).  The read is the whole one on purpose.  A scoped read
    (`lsof -a -p <list> -d cwd`) was measured on the Mac on 2026-12-11 and
    it is lossy there:  the scoped read returned 382 pids and 2 lane
    working directories where the whole read returned 519 pids and 12 lane
    working directories, and 10 of those 12 lane roots were missing from
    the scoped read with no error at all.  lsof also exits non-zero when
    one of the pids is gone, so a scoped read looks like a partial answer
    and reads as a complete one.  The whole read takes about a second,
    the rule's budget bounds it, and a read that does not finish is
    reported (`lsof=unreadable`) instead of quietly reporting nothing."""
    text, ok = run_cmd([cmd, "-d", "cwd", "-Fn"])
    return parse_lsof(text), ok


def read_launchd():
    """(pids, ok).  The inventory is only usable when launchctl exits
    zero and its output parses as the table it prints.  A timeout, a
    failure or output that does not parse leaves ok False, and ok False
    means UNKNOWN, never "no launchd job owns it"."""
    text, ok = run_cmd([launchctl_cmd, "list"], timeout=launchctl_timeout)
    if not ok:
        return set(), False
    lines = text.splitlines()
    if not lines or not lines[0].startswith("PID"):
        return set(), False
    pids = set()
    for line in lines[1:]:
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) < 3:
            return set(), False
        if parts[0] == "-":
            continue
        if not parts[0].isdigit():
            return set(), False
        pids.add(int(parts[0]))
    return pids, True


def children_of(table):
    out = {}
    for pid, info in table.items():
        out.setdefault(info["ppid"], []).append(pid)
    return out


def tree_of(root, child_map):
    """[(pid, depth)] for the root and every descendant."""
    out = []
    stack = [(root, 0)]
    while stack:
        cur, depth = stack.pop()
        out.append((cur, depth))
        for kid in child_map.get(cur, []):
            stack.append((kid, depth + 1))
    return out


def tree_cpu(pids, table):
    return sum(table[p]["cpu"] for p in pids if p in table)


def load_state():
    saved = {}
    try:
        text = state.read_text(encoding="utf-8")
    except OSError:
        return saved
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        try:
            pid = int(parts[0])
            saved[pid] = {
                "first": float(parts[1]),
                "last": float(parts[2]),
                "cpu": float(parts[3]),
                "identity": parts[4],
            }
        except ValueError:
            continue
    return saved


# --- the planning read -------------------------------------------------
ps_text, ps_ok = run_cmd([ps_cmd, "-ax", "-o", "pid=,ppid=,lstart=,time=,comm="])
procs = parse_ps(ps_text)
cwds, lsof_ok = read_cwds(lsof_cmd)
launchd_pids, launchd_ok = read_launchd()
children = children_of(procs)
if not ps_ok:
    print("orphan inventory unreadable source=ps")
if not lsof_ok:
    print("orphan inventory unreadable source=lsof")
if budget_hit:
    print("orphan budget exhausted")

# --- the population (gate 1, 2 and 5) ----------------------------------
population = []
for pid in sorted(procs):
    info = procs[pid]
    if info["ppid"] != 1:
        continue
    if pid in (1, SELF, PARENT):
        continue
    cwd = cwds.get(str(pid))
    if not cwd:
        continue
    if not strictly_under(cwd, lane_roots):
        continue
    if under_or_equal(cwd, excludes):
        continue
    population.append((pid, cwd))

# --- gate 4: idle across two observations ------------------------------
saved = load_state()
rows = []
for pid, cwd in population:
    members = tree_of(pid, children)
    pids = [p for p, _ in members]
    cpu = tree_cpu(pids, procs)
    identity = identity_of(procs[pid])
    if not launchd_ok:
        state_name = "launchd-unreadable"
        first, base, age, delta = now, cpu, 0.0, 0.0
    elif pid in launchd_pids:
        state_name = "launchd-owned"
        first, base, age, delta = now, cpu, 0.0, 0.0
    else:
        old = saved.get(pid)
        fresh = old is None
        if old is not None:
            if now - old["last"] > state_max_age:
                fresh = True          # the streak went stale
            elif old["identity"] != identity:
                fresh = True          # the process was replaced
            elif cpu < old["cpu"]:
                fresh = True          # a younger process took the pid
        if fresh:
            first = now
            base = cpu
        else:
            first = old["first"]
            base = old["cpu"]
        age = now - first
        delta = cpu - base
        if age < confirm:
            state_name = "confirming"
        elif delta >= idle_cpu:
            state_name = "busy"      # it is working: restart the window
            first = now
            base = cpu
            age = 0.0
            delta = 0.0
        else:
            state_name = "pending"
    rows.append({
        "pid": pid,
        "cwd": cwd,
        "pids": pids,
        "cpu": cpu,
        "state": state_name,
        "first": first,
        "base": base,
        "age": age,
        "delta": delta,
        "identity": identity,
    })

# The streak is the first observation of the NEXT pass.  It carries the
# identity, so the next pass can tell the same process from a
# replacement that reuses the pid.
try:
    state.parent.mkdir(parents=True, exist_ok=True)
    tmp = state.with_name(state.name + ".tmp.%d" % SELF)
    tmp.write_text("".join(
        "%d %.3f %.3f %.3f %s\n" % (r["pid"], r["first"], now, r["base"], r["identity"])
        for r in rows if r["state"] in ("confirming", "busy", "pending")),
        encoding="utf-8")
    os.replace(tmp, state)
except OSError:
    pass

# --- the decision read -------------------------------------------------
# Everything is re-read here, so the verdict is made against the tables
# as they are now and not against the planning read.
d_ps_text, d_ps_ok = run_cmd([ps_cmd, "-ax", "-o", "pid=,ppid=,lstart=,time=,comm="])
d_procs = parse_ps(d_ps_text)
d_children = children_of(d_procs)
d_cwds, d_lsof_ok = read_cwds(lsof_cmd)
d_launchd_pids, d_launchd_ok = read_launchd()

counts = {"pending": 0, "busy": 0, "confirming": 0,
          "launchd-owned": 0, "launchd-unreadable": 0}
confirmed = 0
skipped = 0
for row in rows:
    counts[row["state"]] = counts.get(row["state"], 0) + 1
    if mode != "watch":
        print("orphan pid=%d cwd=%s tree=%d treecpu=%.2f state=%s age=%ds delta=%.2f"
              % (row["pid"], row["cwd"], len(row["pids"]), row["cpu"],
                 row["state"], int(row["age"]), row["delta"]))
    if mode == "report":
        continue
    if row["state"] != "pending":
        continue
    pid = row["pid"]
    reason = ""
    if not d_launchd_ok:
        reason = "launchd-unreadable"
    elif pid in d_launchd_pids:
        reason = "launchd-owned"
    elif pid not in d_procs:
        reason = "gone"
    elif d_procs[pid]["ppid"] != 1:
        reason = "reparented"
    elif identity_of(d_procs[pid]) != row["identity"]:
        reason = "identity-changed"
    else:
        cwd2 = d_cwds.get(str(pid))
        if not cwd2:
            reason = "no-cwd"
        elif not strictly_under(cwd2, lane_roots) or under_or_equal(cwd2, excludes):
            reason = "not-in-lane"
        else:
            # The tree must still be idle at the decision moment.  A tree that
            # started working after the planning read is active work and not
            # an orphan, so the tree is rebuilt from the fresh table and the
            # CPU it burned since the planning read must stay under the idle
            # threshold.  Without this the report would call a working tree
            # idle, because the planning read measured it before the work.
            d_members = tree_of(pid, d_children)
            d_cpu = tree_cpu([p for p, _ in d_members], d_procs)
            if d_cpu - row["cpu"] >= idle_cpu:
                reason = "became-busy"
    if reason:
        skipped += 1
        print("orphan skipped pid=%d cwd=%s reason=%s" % (pid, row["cwd"], reason))
    else:
        confirmed += 1
        print("orphan confirmed pid=%d cwd=%s tree=%d" % (pid, row["cwd"], len(row["pids"])))

print("orphan summary roots=%d confirmed=%d skipped=%d busy=%d confirming=%d "
      "launchd-owned=%d launchd-unreadable=%d launchd=%s ps=%s lsof=%s budget=%s"
      % (len(rows), confirmed, skipped, counts.get("busy", 0),
         counts.get("confirming", 0), counts.get("launchd-owned", 0),
         counts.get("launchd-unreadable", 0),
         "ok" if launchd_ok and d_launchd_ok else "unreadable",
         "ok" if ps_ok and d_ps_ok else "unreadable",
         "ok" if lsof_ok and d_lsof_ok else "unreadable",
         "exhausted" if budget_hit else "ok"))
PY
}
# Test hooks: no lock, no pgrep, no kill.
#   bash mac-process-watch.sh --shellular-check    (verdict line + exit code)
#   bash mac-process-watch.sh --shellular-rotate
if [ "${1:-}" = "--shellular-check" ]; then
  shellular_relay_dead
  exit $?
fi
if [ "${1:-}" = "--shellular-rotate" ]; then
  rotate_shellular_error_log
  exit $?
fi
#!/bin/bash
# Test hooks: no lock, no pm2, no pgrep.
#   bash mac-process-watch.sh --orphan-report   (the population, one line per root)
#   bash mac-process-watch.sh --orphan-plan     (the same, plus the verdict)
#   bash mac-process-watch.sh --orphan-watch    (the summary and the verdicts only)
# All three modes are observational: none sends a signal.
if [ "${1:-}" = "--orphan-report" ]; then
  ORPHAN_MODE=report orphan_lane_trees
  exit $?
fi
if [ "${1:-}" = "--orphan-plan" ]; then
  ORPHAN_MODE=plan orphan_lane_trees
  exit $?
fi
if [ "${1:-}" = "--orphan-watch" ]; then
  ORPHAN_MODE=watch orphan_lane_trees
  exit $?
fi

# Test hook: does not take the watch lock or talk to pm2.
#   bash mac-process-watch.sh --dump-covers <dump.json> name [name...]
if [ "${1:-}" = "--dump-covers" ]; then
  shift
  dump_covers_expected "$@"
  exit $?
fi

# mkdir lock.  Steal if older than LOCK_STALE_SEC (crash leftover).
if ! mkdir "$LOCKDIR" 2>/dev/null; then
  lock_mtime="$(stat -f %m "$LOCKDIR" 2>/dev/null || echo 0)"
  if [ $((NOW - lock_mtime)) -gt "$LOCK_STALE_SEC" ]; then
    rmdir "$LOCKDIR" 2>/dev/null || true
    if ! mkdir "$LOCKDIR" 2>/dev/null; then
      exit 0
    fi
  else
    exit 0
  fi
fi
trap 'rmdir "$LOCKDIR" 2>/dev/null || true' EXIT

# Return 0 if this key may restart; increment count.  1 = backoff.
allow_restart() {
  key="$1"
  start=""
  count=0
  tmp="${STATE}.tmp.$$"
  : >"$tmp"
  if [ -f "$STATE" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
      [ -z "$line" ] && continue
      k="${line%% *}"
      rest="${line#* }"
      s="${rest%% *}"
      c="${rest#* }"
      if [ "$k" = "$key" ]; then
        start="$s"
        count="$c"
      else
        printf '%s\n' "$line" >>"$tmp"
      fi
    done <"$STATE"
  fi
  if [ -z "$start" ] || [ $((NOW - start)) -ge "$WINDOW_SEC" ]; then
    start="$NOW"
    count=0
  fi
  if [ "$count" -ge "$MAX_RESTARTS" ]; then
    printf '%s %s %s\n' "$key" "$start" "$count" >>"$tmp"
    mv "$tmp" "$STATE"
    return 1
  fi
  count=$((count + 1))
  printf '%s %s %s\n' "$key" "$start" "$count" >>"$tmp"
  mv "$tmp" "$STATE"
  return 0
}

# Return 0 if a restart of this key may run now (restart on, not in
# backoff); logs the SKIP otherwise.
restart_gate() {
  local key="$1"
  if [ "$RESTART" != "1" ]; then
    log "SKIP  $key  restart=off"
    return 1
  fi
  if ! allow_restart "$key"; then
    log "SKIP  $key  backoff=${MAX_RESTARTS}/${WINDOW_SEC}s"
    return 1
  fi
  return 0
}

try_restart() {
  key="$1"
  shift
  restart_gate "$key" || return 1
  {
    echo "----- ${STAMP} ${key} -----"
    "$@"
  } >>"$CMDLOG" 2>&1
  if [ $? -eq 0 ]; then
    log "RESTART  $key  ok"
    return 0
  fi
  log "FAIL  $key  cmd-failed"
  return 1
}


# Timed pm2 jlist.  A wedged RPC makes `pm2 jlist` hang forever and the
# 120s watch never restarts anything.  8s is enough for a healthy God.
pm2_jlist_timed() {
  python3 - <<'PY'
import subprocess, sys
try:
    r = subprocess.run(["pm2", "jlist"], capture_output=True, text=True, timeout=8)
except subprocess.TimeoutExpired:
    sys.exit(124)
sys.stdout.write(r.stdout)
sys.exit(r.returncode)
PY
}

pm2_kill_stray_cli() {
  python3 - <<'PY'
import os, subprocess
try:
    out = subprocess.check_output(["ps", "-ax", "-o", "pid=,command="], text=True)
except Exception:
    raise SystemExit(0)
for line in out.splitlines():
    line = line.strip()
    if "pm2" not in line:
        continue
    if "God Daemon" in line or "PM2 v" in line:
        continue
    if not any(x in line for x in ("pm2 jlist", "pm2 list", "pm2 status", "pm2 resurrect")):
        continue
    pid = int(line.split(None, 1)[0])
    try:
        os.kill(pid, 15)
    except OSError:
        pass
PY
}

# Resurrect a complete dump; otherwise start the ecosystem and save.
# Never `pm2 save` a one-job leftover.  Never start `trading`.
pm2_restore_bulk() {
  if dump_covers_expected "$DUMP" "${expect_pm2[@]}"; then
    try_restart "pm2:resurrect" pm2 resurrect
    return $?
  fi
  if [ -f "$ECOSYSTEM" ]; then
    log "SKIP  pm2:resurrect  dump-incomplete"
    try_restart "pm2:ecosystem" bash -lc "pm2 start \"$ECOSYSTEM\" && pm2 save"
    return $?
  fi
  log "FAIL  pm2:restore  no-dump-no-ecosystem"
  return 1
}

pm2_daemon_up() {
  # Do not use pgrep -f here: on this Mac it misses the God Daemon even
  # while pm2 jlist works (false DOWN + resurrect every 2 min).
  # Do not call `pm2 jlist` / `pm2 ping` when the daemon is dead -- those
  # spawn an empty daemon.  Trust the pid file + kill -0.
  pidfile="${HOME}/.pm2/pm2.pid"
  [ -f "$pidfile" ] || return 1
  pid="$(tr -d '[:space:]' < "$pidfile")"
  [ -n "$pid" ] || return 1
  kill -0 "$pid" 2>/dev/null
}

pm2_status_of() {
  name="$1"
  json="$2"
  printf '%s' "$json" | python3 -c '
import json,sys
name=sys.argv[1]
try:
    data=json.load(sys.stdin)
except Exception:
    print("unknown")
    raise SystemExit
for p in data:
    if p.get("name")==name:
        print((p.get("pm2_env") or {}).get("status") or "unknown")
        raise SystemExit
print("missing")
' "$name"
}

launchd_disabled() {
  # local: callers loop over a job's label and its aliases.
  local label="$1"
  local uid="$2"
  launchctl print-disabled "gui/${uid}" 2>/dev/null | grep -F "\"${label}\"" | grep -q '=> disabled'
}

launchd_loaded() {
  launchctl print "gui/${uid}/$1" >/dev/null 2>&1
}

# The Label a plist declares, or nothing when unreadable.  Reads only that
# one key (never the EnvironmentVariables block).
plist_label_of() {
  [ -f "$1" ] || return 0
  plutil -extract Label raw -o - "$1" 2>/dev/null || true
}

# Bootstrap a plist whose declared label is $2.  launchd refuses to import
# a label that is already loaded ("Bootstrap failed: 5: Input/output
# error" / "service already loaded") -- that job is healthy, so re-probe
# the declared label before calling the bootstrap a failure.
try_bootstrap() {
  local key="$1"
  local probe_label="$2"
  local plist="$3"
  local rc
  restart_gate "$key" || return 1
  {
    echo "----- ${STAMP} ${key} -----"
    launchctl bootstrap "gui/${uid}" "$plist"
  } >>"$CMDLOG" 2>&1
  rc=$?
  if [ "$rc" -eq 0 ]; then
    log "RESTART  $key  ok"
    return 0
  fi
  if launchd_loaded "$probe_label"; then
    log "OK    $key  already-loaded label=$probe_label bootstrap-rc=$rc"
    return 0
  fi
  log "FAIL  $key  cmd-failed"
  return 1
}

# Is a BotFleet update running right now?  The updater holds
# $BOTFLEET_UPDATE_LOCK for the whole prepare and the whole apply
# (quiesce, install, harness restart, rollback) and releases it in a
# finally.  Prints "pid=N phase=X age=Ns" (never the lock token).
#   0 = in progress (live owner pid, or owner.json not yet readable on a
#       young lock dir)
#   1 = no update (no lock dir, or the owner pid is dead)
#   2 = lock ignored as stale (older than BOTFLEET_UPDATE_LOCK_MAX_AGE)
botfleet_update_in_progress() {
  [ -d "$BOTFLEET_UPDATE_LOCK" ] || return 1
  lock_mtime="$(stat -f %m "$BOTFLEET_UPDATE_LOCK" 2>/dev/null || echo 0)"
  python3 - "$BOTFLEET_UPDATE_LOCK/owner.json" "$NOW" "$BOTFLEET_UPDATE_LOCK_MAX_AGE" "$lock_mtime" <<'PY'
import json, os, sys
path, now, max_age, dir_mtime = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
try:
    with open(path, encoding="utf-8") as f:
        owner = json.load(f)
    if not isinstance(owner, dict):
        raise ValueError
except Exception:
    # mkdir happens before owner.json is written; the updater itself
    # refuses to run past an unreadable owner.  Trust the dir mtime.
    age = now - dir_mtime
    print(f"pid=unknown phase=unknown age={age}s")
    raise SystemExit(2 if age > max_age else 0)
pid = owner.get("pid")
mode = str(owner.get("mode") or "unknown")
started = owner.get("startedAt")
age = now - int(started / 1000) if isinstance(started, (int, float)) else now - dir_mtime
if not isinstance(pid, int) or pid <= 0:
    print(f"pid=invalid phase={mode} age={age}s")
    raise SystemExit(2 if age > max_age else 0)
try:
    os.kill(pid, 0)
except ProcessLookupError:
    print(f"pid={pid} phase={mode} age={age}s dead")
    raise SystemExit(1)
except PermissionError:
    pass
if age > max_age:
    print(f"pid={pid} phase={mode} age={age}s")
    raise SystemExit(2)
print(f"pid={pid} phase={mode} age={age}s")
raise SystemExit(0)
PY
}

down=0
did_pm2_bulk=0
uid="$(id -u)"

# --- pm2 ---
if ! pm2_daemon_up; then
  down=1
  log "DOWN  pm2:daemon  status=missing"
  if pm2_restore_bulk; then
    did_pm2_bulk=1
  fi
else
  pm2_json=""
  jlist_rc=0
  pm2_json="$(pm2_jlist_timed)" || jlist_rc=$?
  skip_pm2_inventory=0
  if [ "$jlist_rc" -eq 124 ]; then
    down=1
    log "DOWN  pm2:rpc  status=jlist-timeout"
    pm2_kill_stray_cli
    if pm2_daemon_up; then
      # Slow RPC under load is not a dead God.  Killing it orphans
      # listeners; resurrect then crash-loops on AddrInUse.
      log "SKIP  pm2:rpc  god-alive-slow-jlist"
      skip_pm2_inventory=1
    else
      try_restart "pm2:rpc" bash -lc 'pid=$(tr -d "[:space:]" < "$HOME/.pm2/pm2.pid"); [ -n "$pid" ] && kill "$pid"; sleep 2; kill -0 "$pid" 2>/dev/null && kill -9 "$pid"; true'
      # God is dead.  Restore from dump only if it lists expected names;
      # otherwise ecosystem start (2026-08-21 poison dump hole).
      pm2_restore_bulk
      did_pm2_bulk=1
      skip_pm2_inventory=1
    fi
  elif [ "$jlist_rc" -ne 0 ] || [ -z "$pm2_json" ]; then
    pm2_json="[]"
  fi
  if [ "$skip_pm2_inventory" -eq 0 ]; then
  missing_names=""
  missing_n=0
  restart_names=""
  for name in "${expect_pm2[@]}"; do
    status="$(pm2_status_of "$name" "$pm2_json")"
    if [ "$status" = "online" ]; then
      continue
    fi
    if [ "$name" = "grok-leader" ] && grok_leader_lock_held; then
      log "SKIP  pm2:grok-leader  lock-held"
      if [ "$status" = "errored" ] && [ "$RESTART" = "1" ]; then
        # pm2 autorestart already gave up.  Leave it stopped, not
        # errored, so the next watch pass does not keep trying.
        pm2 stop grok-leader >>"$CMDLOG" 2>&1 || true
        log "STOP  pm2:grok-leader  lock-held-stop-storm"
      fi
      continue
    fi
    down=1
    log "DOWN  pm2:$name  status=$status"
    if [ "$status" = "stopped" ] || [ "$status" = "errored" ] || [ "$status" = "stopping" ]; then
      restart_names="${restart_names}${name} "
    else
      missing_names="${missing_names}${name} "
      missing_n=$((missing_n + 1))
    fi
  done

  if [ "$missing_n" -ge 3 ]; then
    if pm2_restore_bulk; then
      did_pm2_bulk=1
    fi
  fi

  if [ "$did_pm2_bulk" -eq 0 ]; then
    for name in $restart_names; do
      try_restart "pm2:$name" pm2 restart "$name"
    done
    for name in $missing_names; do
      if [ -f "$ECOSYSTEM" ]; then
        try_restart "pm2:$name" pm2 start "$ECOSYSTEM" --only "$name"
      else
        log "FAIL  pm2:$name  no-ecosystem"
      fi
    done
  fi
  fi
fi

botfleet_harness_healthy() {
  /usr/bin/curl -sf -m 2 "$BOTFLEET_HEALTH_URL" >/dev/null 2>&1
}

# --- launchd always-on ---
for spec in "${expect_launchd[@]}"; do
  read -r label plist_name aliases <<<"$spec"
  plist="${HOME}/Library/LaunchAgents/${plist_name}"

  disabled_as=""
  for l in "$label" ${aliases:-}; do
    if launchd_disabled "$l" "$uid"; then
      disabled_as="$l"
      break
    fi
  done
  if [ -n "$disabled_as" ]; then
    if [ "$disabled_as" = "$label" ]; then
      log "SKIP  launchd:$label  disabled"
    else
      log "SKIP  launchd:$label  disabled-as=$disabled_as"
    fi
    continue
  fi

  if [ "$label" = "$BOTFLEET_LABEL" ]; then
    # An update in progress owns the harness lifecycle.  Checked before
    # the :8799 probe: mid-apply the port is down on purpose.
    upd="$(botfleet_update_in_progress)"
    upd_rc=$?
    if [ "$upd_rc" -eq 0 ]; then
      log "SKIP  launchd:$label  update-in-progress $upd"
      continue
    elif [ "$upd_rc" -eq 2 ]; then
      log "WARN  launchd:$label  update-lock-stale-ignored $upd"
    fi
    # Packaged BotFleet.app often owns :8799.  Do not bootstrap a second
    # node server on top of a healthy harness.
    if botfleet_harness_healthy; then
      log "OK    launchd:$label  8799-healthy"
      continue
    fi
  fi

  # Which label is actually loaded: the primary, or a former label.
  loaded_as=""
  for l in "$label" ${aliases:-}; do
    if launchd_loaded "$l"; then
      loaded_as="$l"
      break
    fi
  done

  if [ -z "$loaded_as" ]; then
    # Bootstrap source: the primary plist, else a former label's plist.
    if [ ! -f "$plist" ]; then
      for l in ${aliases:-}; do
        if [ -f "${HOME}/Library/LaunchAgents/${l}.plist" ]; then
          plist="${HOME}/Library/LaunchAgents/${l}.plist"
          break
        fi
      done
    fi
    if [ ! -f "$plist" ]; then
      down=1
      log "DOWN  launchd:$label  status=not-loaded"
      log "FAIL  launchd:$label  no-plist"
      continue
    fi
    # Probe the label the plist declares.  Probing one label and then
    # bootstrapping a plist that declares another is how a loaded job got
    # reported not-loaded and re-bootstrapped (2026-10-01).
    declared="$(plist_label_of "$plist")"
    declared="${declared:-$label}"
    if [ "$declared" != "$label" ] && launchd_loaded "$declared"; then
      log "OK    launchd:$label  loaded-as=$declared"
      continue
    fi
    down=1
    log "DOWN  launchd:$label  status=not-loaded"
    try_bootstrap "launchd:$label" "$declared" "$plist"
    continue
  fi

  pid="$(launchctl print "gui/${uid}/${loaded_as}" 2>/dev/null | awk '/^[[:space:]]*pid = / {print $3; exit}')"
  if [ -z "${pid:-}" ] || [ "$pid" = "0" ]; then
    down=1
    log "DOWN  launchd:$label  status=no-pid"
    try_restart "launchd:$label" launchctl kickstart "gui/${uid}/${loaded_as}"
  fi
done

# --- scheduled: keep loaded so the timer can fire.  do not kickstart idle. ---
for spec in "${expect_scheduled[@]}"; do
  label="${spec%% *}"
  plist_name="${spec#* }"
  plist="${HOME}/Library/LaunchAgents/${plist_name}"

  if launchd_disabled "$label" "$uid"; then
    log "SKIP  scheduled:$label  disabled"
    continue
  fi

  if ! launchctl print "gui/${uid}/${label}" >/dev/null 2>&1; then
    down=1
    log "DOWN  scheduled:$label  status=not-loaded"
    if [ -f "$plist" ]; then
      declared="$(plist_label_of "$plist")"
      try_bootstrap "scheduled:$label" "${declared:-$label}" "$plist"
    else
      log "FAIL  scheduled:$label  no-plist"
    fi
  fi
done

# --- trigger bodies must exist ---
for path in "${expect_files[@]}"; do
  if [ ! -e "$path" ]; then
    down=1
    log "FAIL  file:$path  missing"
  fi
done

# --- stale run-locks that make a timer exit 0 without doing work ---
steal_stale_lock() {
  lockdir="$1"
  key="$2"
  max_age="${3:-7200}"
  [ -d "$lockdir" ] || return 0
  mtime="$(stat -f %m "$lockdir" 2>/dev/null || echo 0)"
  age=$((NOW - mtime))
  if [ "$age" -gt "$max_age" ]; then
    if rmdir "$lockdir" 2>/dev/null; then
      log "UNLOCK  $key  stale=${age}s"
    else
      log "FAIL  $key  stale-lock-busy"
    fi
  fi
}
steal_stale_lock "${HOME}/.claude-merge-shepherd/.lock" "merge-shepherd"
steal_stale_lock "${HOME}/.dsh/profiles/node_modules.lock" "dsh-profiles" 600

# --- shellular relay liveness (process up, cloud dead) ---
# Rules and knobs: see shellular_relay_dead above.
if [ "$RESTART" = "1" ]; then
  rotate_shellular_error_log
fi
spid="$(pgrep -n -f 'shellular-runtime/node_modules/shellular/dist/main.js' || true)"
if [ -n "${spid:-}" ]; then
  verdict="$(SHELLULAR_PID="$spid" shellular_relay_dead)"
  rc=$?
  if [ "$rc" -eq 0 ]; then
    down=1
    log "DOWN  pm2:shellular  status=relay-dead ${verdict}"
    try_restart "pm2:shellular-relay" kill "$spid"
  else
    case "$verdict" in
      suspect*)
        down=1
        log "SLOW  pm2:shellular  relay-suspect ${verdict#suspect }"
        ;;
    esac
  fi
else
  # Process gone: nothing to confirm; a stale streak must not carry over.
  rm -f "${STATE}.shellular" 2>/dev/null || true
fi

# --- orphaned fleet agent helper trees (AFC-970) ---
# Observational only: the rule reports the population that a signalling
# rule could act on and it signals nothing.  The scheduled path logs the
# summary and the verdicts; the per-root lines are one `--orphan-report`
# away.  Rules and knobs: see orphan_lane_trees above.
# The report is worth the log only when it says something.  A summary with
# no roots is silence, and an unchanged summary is written at most once an
# hour.  Otherwise the summary line is the log's tail on every pass, the
# hourly heartbeat dedupe never sees its own line again, and the log grows
# one line per pass.
orphan_out="$(ORPHAN_MODE=watch orphan_lane_trees 2>&1)"
orphan_summary="$(printf '%s\n' "$orphan_out" | grep -m1 '^orphan summary' || true)"
orphan_roots="$(printf '%s\n' "$orphan_summary" | sed -n 's/.*roots=\([0-9][0-9]*\).*/\1/p')"
orphan_hour="${STAMP:0:13}"
orphan_state="${STATE}.orphan"
if [ -n "$orphan_roots" ] && [ "$orphan_roots" -gt 0 ] 2>/dev/null; then
  orphan_last=""
  [ -f "$orphan_state" ] && orphan_last="$(cat "$orphan_state" 2>/dev/null || true)"
  if [ "$orphan_last" != "$orphan_summary|$orphan_hour" ]; then
    while IFS= read -r orphan_line; do
      [ -n "$orphan_line" ] || continue
      log "$orphan_line"
    done <<<"$orphan_out"
    printf '%s|%s\n' "$orphan_summary" "$orphan_hour" >"$orphan_state"
  fi
fi

# --- local HTTP health (pm2 "online" with a dead/orphan port) ---
# Skip grok-leader (unix socket; this TUI may hold the lock).
expect_http=(
  "xcode-health http://127.0.0.1:8791/health"
)

# Slow is not dead (2026-10-08 incident).  Under heavy load (load average
# ~460, swap full) these servers stay alive but answer slowly, so one
# timed-out probe used to trigger `pm2 restart`.  The starved process
# could not exit, pm2 SIGKILLed it ~60s later, and the cold start took
# 2-4 minutes -- that restart, not the slowness, produced the real
# "connection refused" outages (mac-collab on Oct 8: 6:53pm, 7:05pm and
# 7:31pm; xcode-health the same way).  A warm-but-slow server beats a
# multi-minute cold start, so by curl exit code:
#   0   healthy; reset the streak.
#   7   could not connect (refused): nothing is listening -> restart now.
#   any other non-zero (28 timeout, 52 empty reply, 56 recv failure, 22
#       HTTP error, ...) -> SLOW: count it, and restart only after
#       HTTP_SLOW_STRIKES consecutive runs (default 3, ~6 min at the 120s
#       cadence), then reset the streak.
# SLOW sets down=1 so the hourly "OK all expected jobs online" heartbeat
# is not printed while a service is slow.
HTTP_SLOW_STATE="${STATE}.http-slow"
HTTP_SLOW_STRIKES="${MAC_PROCESS_WATCH_HTTP_SLOW_STRIKES:-3}"
# Positive integers only; anything else (junk, 0) falls back to 3.
case "$HTTP_SLOW_STRIKES" in
  '' | *[!0-9]* | 0 | 00*) HTTP_SLOW_STRIKES=3 ;;
esac

# Consecutive slow-probe streak for one service ("name count" lines in
# $HTTP_SLOW_STATE; same tmp+mv write as allow_restart).  Prints 0 when
# there is none.
http_slow_get() {
  local want="$1" k c n=0
  if [ -f "$HTTP_SLOW_STATE" ]; then
    while read -r k c || [ -n "$k" ]; do
      [ "$k" = "$want" ] && n="$c"
    done <"$HTTP_SLOW_STATE"
  fi
  case "$n" in '' | *[!0-9]*) n=0 ;; esac
  echo "$n"
}

# Set one service's streak; 0 drops its line.
http_slow_set() {
  local want="$1" count="$2" k c
  local tmp="${HTTP_SLOW_STATE}.tmp.$$"
  : >"$tmp"
  if [ -f "$HTTP_SLOW_STATE" ]; then
    while read -r k c || [ -n "$k" ]; do
      [ -z "$k" ] && continue
      [ "$k" = "$want" ] || printf '%s %s\n' "$k" "$c" >>"$tmp"
    done <"$HTTP_SLOW_STATE"
  fi
  if [ "$count" -gt 0 ]; then
    printf '%s %s\n' "$want" "$count" >>"$tmp"
  fi
  mv "$tmp" "$HTTP_SLOW_STATE"
}

if pm2_daemon_up; then
  for spec in "${expect_http[@]}"; do
    name="${spec%% *}"
    url="${spec#* }"
    curl_rc=0
    curl -fsS -m 8 -o /dev/null "$url" 2>/dev/null || curl_rc=$?
    streak="$(http_slow_get "$name")"
    if [ "$curl_rc" -eq 0 ]; then
      if [ "$streak" -gt 0 ]; then
        http_slow_set "$name" 0
      fi
    elif [ "$curl_rc" -eq 7 ]; then
      down=1
      log "DOWN  pm2:$name  status=http-dead curl=$curl_rc"
      if [ "$streak" -gt 0 ]; then
        http_slow_set "$name" 0
      fi
      try_restart "pm2:$name-http" pm2 restart "$name"
    else
      down=1
      streak=$((streak + 1))
      log "SLOW  pm2:$name  curl=$curl_rc streak=${streak}/${HTTP_SLOW_STRIKES}"
      if [ "$streak" -ge "$HTTP_SLOW_STRIKES" ]; then
        log "DOWN  pm2:$name  status=http-slow curl=$curl_rc streak=${streak}/${HTTP_SLOW_STRIKES}"
        http_slow_set "$name" 0
        try_restart "pm2:$name-http" pm2 restart "$name"
      else
        http_slow_set "$name" "$streak"
      fi
    fi
  done
fi

if [ "$down" -eq 0 ]; then
  # Quiet when healthy - one heartbeat line an hour at most.
  # The orphan report is logged before this point, so the dedupe reads the
  # last line that is NOT an orphan line:  an orphan report must never cost
  # the watch its hourly heartbeat (Kody, PR #2985).
  last="$(tail -n 5000 "$LOG" 2>/dev/null | grep -v '  orphan ' | tail -n 1 || true)"
  case "$last" in
    *"OK    all expected jobs online"*)
      last_hour="${last:0:13}"
      now_hour="${STAMP:0:13}"
      if [ "$last_hour" = "$now_hour" ]; then
        exit 0
      fi
      ;;
  esac
  log "OK    all expected jobs online"
fi
