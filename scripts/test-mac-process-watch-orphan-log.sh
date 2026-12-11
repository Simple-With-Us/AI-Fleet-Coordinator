#!/bin/bash
# Behaviour tests for the orphan report logging rate limit (AFC-970).
#
# Kody's finding on PR #2985: "Orphan reports defeat heartbeat deduplication
# and grow the log".  The orphan summary was written on every pass, so it
# became the log's tail, the hourly heartbeat dedupe never saw its own line
# again, and the log grew one line per pass.
#
# The rule now writes the report only when it says something (roots > 0) and
# only when the summary changed or the hour changed.  The block under test is
# extracted from scripts/mac-process-watch.sh itself, so this test cannot
# drift from the code it checks.
#
#   bash scripts/test-mac-process-watch-orphan-log.sh
set -uo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
WATCH="${ROOT}/mac-process-watch.sh"

if [ ! -f "$WATCH" ]; then
  echo "FAIL  missing ${WATCH}" >&2
  exit 1
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

failures=0
fail() {
  echo "FAIL  $*" >&2
  failures=$((failures + 1))
}

# Extract the orphan logging block from the real script: it starts at the
# orphan_out assignment and ends before the next rule.
awk '/^orphan_out=/,/^# --- local HTTP health/' "$WATCH" | sed '$d' >"${tmp}/block.sh"
if ! grep -q '^orphan_out=' "${tmp}/block.sh"; then
  echo "FAIL  could not extract the orphan logging block from ${WATCH}" >&2
  exit 1
fi

# Run the extracted block against a stubbed orphan_lane_trees.
# run_block <summary> <stamp>
run_block() {
  summary="$1"
  STAMP="$2"
  STATE="${tmp}/state"
  LOG="${tmp}/watch.log"
  : >"$LOG"
  orphan_lane_trees() {
    printf '%s\n' "$summary"
    printf 'orphan root /synthetic/fleet-lanes/demo  pid=1234 idle=90s\n'
  }
  log() { echo "$STAMP  $*" >>"$LOG"; }
  # shellcheck disable=SC1090
  . "${tmp}/block.sh"
}

lines() { wc -l <"$LOG" | tr -d ' '; }
lines_of() { wc -l <"$1" | tr -d ' '; }

SUMMARY="orphan summary roots=3 confirmed=1 skipped=2 state=changed"

# 1. No roots: the summary is silence, nothing is written.
rm -f "${tmp}/state.orphan"
run_block "orphan summary roots=0 confirmed=0 skipped=0 state=clean" "2026-12-11 11:00:00"
[ "$(lines)" = "0" ] || fail "no roots wrote $(lines) line(s) to the log"

# 2. Roots present: the report is written.
run_block "$SUMMARY" "2026-12-11 11:00:00"
[ "$(lines)" = "2" ] || fail "a report with roots wrote $(lines) line(s), expected 2"
grep -q 'orphan summary roots=' "$LOG" || fail "the summary line is missing from the log"
grep -q 'orphan root' "$LOG" || fail "the per-root line is missing from the log"

# 3. The same summary in the same hour: rate limited, nothing new.
run_block "$SUMMARY" "2026-12-11 11:00:00"
[ "$(lines)" = "0" ] || fail "an unchanged summary wrote $(lines) line(s), expected 0"

# 4. The same summary in a later hour: written once again.
run_block "$SUMMARY" "2026-12-11 12:00:00"
[ "$(lines)" = "2" ] || fail "a new hour wrote $(lines) line(s), expected 2"

# 5. A changed summary in the same hour: written, because it says something.
run_block "orphan summary roots=4 confirmed=2 skipped=2 state=changed" "2026-12-11 12:00:00"
[ "$(lines)" = "2" ] || fail "a changed summary wrote $(lines) line(s), expected 2"

# 6. Back to no roots: silence again, and the state file is left alone.
run_block "orphan summary roots=0 confirmed=0 skipped=0 state=clean" "2026-12-11 12:00:00"
[ "$(lines)" = "0" ] || fail "no roots wrote $(lines) line(s) to the log"

# --- the heartbeat dedupe must ignore the orphan lines -----------------
# The orphan report is logged before the heartbeat check, so a plain
# `tail -n 1` would see an orphan line as the log's last line and the
# hourly heartbeat would be written on every pass.  The dedupe reads the
# last line that is not an orphan line.
HB="${tmp}/heartbeat.sh"
awk 'f||/^if \[ "\$down" -eq 0 \]; then$/{f=1;print}' "$WATCH" >"$HB"
if ! grep -q 'all expected jobs online' "$HB"; then
  echo "FAIL  could not extract the heartbeat block from ${WATCH}" >&2
  exit 1
fi

run_heartbeat() {
  stamp="$1"
  cat >"${tmp}/hb-run.sh" <<EOS
down=0
LOG="${tmp}/hb.log"
STAMP="$stamp"
log() { echo "\$STAMP  \$*" >>"\$LOG"; }
EOS
  cat "$HB" >>"${tmp}/hb-run.sh"
  bash "${tmp}/hb-run.sh" >/dev/null 2>&1
}

# The log holds this hour's heartbeat and then an orphan report.
printf '%s\n' \
  "2026-12-11 11:00:00  OK    all expected jobs online" \
  "2026-12-11 11:30:00  orphan summary roots=3 confirmed=3 skipped=0 busy=0 confirming=0 launchd-owned=0 launchd-unreadable=0 launchd=ok ps=ok lsof=ok budget=ok" \
  >"${tmp}/hb.log"
before="$(lines_of "${tmp}/hb.log")"
run_heartbeat "2026-12-11 11:31:00"
[ "$(lines_of "${tmp}/hb.log")" = "$before" ] || fail "an orphan line cost the watch its hourly heartbeat"

# A later hour writes a fresh heartbeat even with an orphan line above it.
run_heartbeat "2026-12-11 12:00:00"
[ "$(lines_of "${tmp}/hb.log")" = "$((before + 1))" ] || fail "a new hour wrote no heartbeat line"

if [ "$failures" -gt 0 ]; then
  echo "FAIL ${failures} assertion(s)" >&2
  exit 1
fi
echo OK
