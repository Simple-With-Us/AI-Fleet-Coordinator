#!/bin/bash
# Contract (HH-304;  owner, December 25, 2026):  no Mac cleanup script starts CleanMyMac
# or deletes a simulator device or runtime.  The iOS simulator runtime was deleted while
# CleanMyMac ran.  Comment lines are skipped, so the scripts may say why.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
BANNED='cleanmymac|CleanMyMac[^"]*\.app|simctl.*[^A-Za-z](delete|erase)([^A-Za-z]|$)'
bad=0
for script in mac-auto-cleanup.sh disk-janitor.sh mac-resource-watch.py; do
  [ -f "$ROOT/$script" ] || { echo "FAIL missing $ROOT/$script" >&2; exit 1; }
  # A script grep cannot read must fail, not pass:  only grep's exit 1 means "no match".
  code=$(grep -nvE '^[[:space:]]*#' "$ROOT/$script") || { echo "FAIL could not read $ROOT/$script" >&2; exit 1; }
  hits=$(grep -E "$BANNED" <<<"$code") || [ $? -eq 1 ] || { echo "FAIL could not check $ROOT/$script" >&2; exit 1; }
  if [ -n "$hits" ]; then
    printf 'FAIL %s runs CleanMyMac or deletes a simulator (HH-304):\n%s\n' "$script" "$hits" >&2
    bad=1
  fi
done
exit "$bad"
