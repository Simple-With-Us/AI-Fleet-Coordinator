#!/bin/bash
# Contract: the disk janitor never starts CleanMyMac (HH-304;  owner, December 25, 2026).
#
# It used to sweep dev/ai/trash with the CLI.  The iOS simulator runtime was deleted
# while CleanMyMac ran, so the janitor, the cleanup script and the resource watch may
# not start it in any mode, and may not delete a simulator device or runtime.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
fail() { echo "FAIL $*" >&2; exit 1; }

bash "$ROOT/check-cleaner-sim-safety.sh" || fail "HH-304: no CleanMyMac, no simulator deletes"

echo OK
