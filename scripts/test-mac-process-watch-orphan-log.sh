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

if [ "$failures" -gt 0 ]; then
  echo "FAIL ${failures} assertion(s)" >&2
  exit 1
fi
echo OK
