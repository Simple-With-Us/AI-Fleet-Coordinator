#!/usr/bin/env bash
# Deterministic runner for the Workers Paid downgrade decision cron job.
#
# Replaces the agent-interpreted measurement half of the
# workers-paid-downgrade-reminder job.  Phase 1 updates the dedicated
# AI-Fleet-Coordinator checkout to latest main (the repo is public, so the
# fetch is anonymous HTTPS) and re-execs this script from the updated tree,
# so the code that runs is always the checked-in copy.  Phase 2 runs the
# measurement script and relays its output: the measurement script prints
# exactly one verdict as its first line (VERDICT REPORT with the full
# all-metrics decision report, or VERDICT BLOCKED with the reason).  If the
# measurement produces no verdict line at all, this runner prints
# VERDICT BLOCKED itself -- never a silent pass.
#
# The wrapper supplies the account id as WORKERS_PAID_ACCOUNT_ID (this repo
# is public, so the id stays out of git; it is not a credential).
#
# Path overrides (used by offline tests only; the cron job sets none
# besides WORKERS_PAID_ACCOUNT_ID):
#   WORKERS_PAID_CHECKOUT, WORKERS_PAID_MEASURE
set -u

CHECKOUT="${WORKERS_PAID_CHECKOUT:-/home/hatch/workspace/sot-afc-workers-paid}"
MEASURE="${WORKERS_PAID_MEASURE:-scripts/workers-paid/workers_paid_measure.py}"
RUNNER="scripts/workers-paid/workers-paid-run.sh"

blocked() {
  printf 'VERDICT BLOCKED\n'
  printf '%s\n' "$1"
  exit 0
}

# ---- Phase 1: update the dedicated checkout to latest main. ----
if [ "${WORKERS_PAID_RUN_PHASE:-}" != "2" ]; then
  if [ ! -d "$CHECKOUT/.git" ]; then
    blocked "Workers Paid downgrade measurement: the dedicated checkout is missing at ${CHECKOUT}.  The measurement did not run."
  fi
  if ! GIT_TERMINAL_PROMPT=0 timeout 300 git -C "$CHECKOUT" fetch -q origin main; then
    blocked "Workers Paid downgrade measurement: the checkout update failed at git fetch origin main.  The measurement did not run."
  fi
  if ! git -C "$CHECKOUT" reset -q --hard origin/main; then
    blocked "Workers Paid downgrade measurement: the checkout update failed at git reset --hard origin/main.  The measurement did not run."
  fi
  if [ ! -f "$CHECKOUT/$RUNNER" ]; then
    blocked "Workers Paid downgrade measurement: the runner script is missing from the updated checkout.  The measurement did not run."
  fi
  WORKERS_PAID_RUN_PHASE=2 exec bash "$CHECKOUT/$RUNNER"
fi

# ---- Phase 2: run the measurement and relay its verdict. ----
if [ -z "${WORKERS_PAID_ACCOUNT_ID:-}" ]; then
  blocked "Workers Paid downgrade measurement: WORKERS_PAID_ACCOUNT_ID is not set, so the account to measure is unknown.  The measurement did not run."
fi
if [ ! -f "$CHECKOUT/$MEASURE" ]; then
  blocked "Workers Paid downgrade measurement: the measurement script is missing from the checkout.  The measurement did not run."
fi

output=$(cd "$CHECKOUT" && timeout 900 python3 "$MEASURE" 2>&1)
rc=$?

first_line=$(printf '%s\n' "$output" | head -n 1)
case "$first_line" in
  "VERDICT "*)
    printf '%s\n' "$output"
    exit 0
    ;;
esac

printf 'VERDICT BLOCKED\n'
printf 'Workers Paid downgrade measurement: the measurement script exited %s without printing a verdict (failure class: no verdict).  Last lines of its output:\n' "$rc"
printf '%s\n' "$output" | tail -n 5
exit 0
