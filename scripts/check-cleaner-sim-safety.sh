#!/bin/bash
# Contract (HH-304;  owner, December 25, 2026):  no Mac cleanup script starts CleanMyMac
# or deletes a simulator device, runtime or cache.  The iOS simulator runtime was deleted
# while CleanMyMac ran.  These scripts have no business in a simulator folder, so naming one
# in code fails, whatever the command.  Comment lines are skipped, so they may say why.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
BANNED='cleanmymac|CleanMyMac[^"]*\.app|simctl.*[^A-Za-z](delete|erase)([^A-Za-z]|$)|CoreSimulator|SimulatorRuntime|simruntime'
bad=0
for script in mac-auto-cleanup.sh disk-janitor.sh mac-resource-watch.py; do
  [ -f "$ROOT/$script" ] || { echo "FAIL missing $ROOT/$script" >&2; exit 1; }
  # A script grep cannot read must fail, not pass:  only grep's exit 1 means "no match".
  code=$(grep -nvE '^[[:space:]]*#' "$ROOT/$script") || { echo "FAIL could not read $ROOT/$script" >&2; exit 1; }
  hits=$(grep -E "$BANNED" <<<"$code") || [ $? -eq 1 ] || { echo "FAIL could not check $ROOT/$script" >&2; exit 1; }
  if [ -n "$hits" ]; then
    printf 'FAIL %s runs CleanMyMac, deletes a simulator or names a simulator folder (HH-304):\n%s\n' "$script" "$hits" >&2
    bad=1
  fi
done
exit "$bad"
