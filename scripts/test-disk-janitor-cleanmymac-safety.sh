#!/bin/bash
# Contract: the disk janitor never starts CleanMyMac (HH-304;  owner, December 25, 2026).
#
# It used to sweep dev/ai/trash with the CLI.  The iOS simulator runtime was deleted
# while CleanMyMac ran, so the janitor, the cleanup script and the resource watch may
# not start it in any mode, and may not delete a simulator device, runtime or cache.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
fail() { echo "FAIL $*" >&2; exit 1; }

bash "$ROOT/check-cleaner-sim-safety.sh" || fail "HH-304: no CleanMyMac, no simulator deletes"

# The check itself:  it must catch each banned call and refuse a script it cannot read.
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fresh() { rm -rf "$TMP"/*; cp "$ROOT/check-cleaner-sim-safety.sh" "$ROOT/mac-auto-cleanup.sh" "$ROOT/disk-janitor.sh" "$ROOT/mac-resource-watch.py" "$TMP/"; }
refuses() { ! bash "$TMP/check-cleaner-sim-safety.sh" >/dev/null 2>&1 || fail "the check passed $1"; }
fresh; bash "$TMP/check-cleaner-sim-safety.sh" || fail "the check refused a clean copy"
fresh; echo '  xcrun simctl delete unavailable' >> "$TMP/mac-auto-cleanup.sh"; refuses "a simulator delete"
fresh; echo 'subprocess.call(["xcrun", "simctl", "runtime", "delete", x])' >> "$TMP/mac-resource-watch.py"; refuses "a runtime delete"
fresh; echo '  rm -rf "$HOME/Library/Developer/CoreSimulator/Devices"/*' >> "$TMP/mac-auto-cleanup.sh"; refuses "removing the device folders"
fresh; echo '  janitor_purge_contents "$HOME_DIR/Library/Developer/CoreSimulator/Caches"' >> "$TMP/disk-janitor.sh"; refuses "removing the simulator caches"
fresh; echo '  sudo rm -rf /Library/Developer/CoreSimulator/Volumes/iOS_23F77' >> "$TMP/disk-janitor.sh"; refuses "removing a runtime volume"
fresh; echo 'shutil.rmtree("/System/Library/AssetsV2/com_apple_MobileAsset_iOSSimulatorRuntime")' >> "$TMP/mac-resource-watch.py"; refuses "removing the runtime assets"
fresh; echo '  rm -rf /Library/Developer/Runtimes/iOS.simruntime' >> "$TMP/mac-auto-cleanup.sh"; refuses "removing a runtime bundle"
fresh; echo '# never rm -rf CoreSimulator/Devices' >> "$TMP/disk-janitor.sh"; bash "$TMP/check-cleaner-sim-safety.sh" || fail "the check refused a comment"
fresh; echo '  cleanmymac clean dev --force' >> "$TMP/disk-janitor.sh"; refuses "a CleanMyMac run"
fresh; rm "$TMP/disk-janitor.sh"; refuses "a missing script"
fresh; rm "$TMP/disk-janitor.sh"; mkdir "$TMP/disk-janitor.sh"; refuses "a script that is a folder"
if [ "$(id -u)" != 0 ]; then fresh; chmod 000 "$TMP/disk-janitor.sh"; refuses "a script it cannot read"; fi

echo OK
