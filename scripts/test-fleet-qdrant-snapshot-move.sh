#!/usr/bin/env bash
# Offline tests for the snapshot move in fleet-qdrant-snapshot.sh (OPS-1154).
# No Docker, no Qdrant, no network.
#   bash scripts/test-fleet-qdrant-snapshot-move.sh
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SCRIPT="${ROOT_DIR}/scripts/hetzner/fleet-qdrant-snapshot.sh"
fail=0
assert_eq() {
  if [ "$1" != "$2" ]; then echo "FAIL $3: got '$1' want '$2'"; fail=1; else echo "ok   $3"; fi
}
assert_case() {
  case "$1" in
    $2) echo "ok   $3" ;;
    *) echo "FAIL $3: got '$1' want pattern '$2'"; fail=1 ;;
  esac
}
bash -n "$SCRIPT"
QDRANT_SNAPSHOT_LIB_ONLY=1
# shellcheck source=/dev/null
. "$SCRIPT"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/volume/snapshots/coll" "$work/backups/coll"

# Same filesystem on both sides: the move is a rename, the file lands, the source is gone.
printf 'snapshot-bytes' > "$work/volume/snapshots/coll/a.snapshot"
report="$(qdrant_move_snapshot "$work/volume/snapshots/coll/a.snapshot" "$work/backups/coll/a.snapshot")"
assert_case "$report" 'rename src_device=* dest_device=*' "same-device move reports rename"
[ -s "$work/backups/coll/a.snapshot" ] && r=yes || r=no
assert_eq "$r" yes "same-device move lands the file"
[ ! -e "$work/volume/snapshots/coll/a.snapshot" ] && r=yes || r=no
assert_eq "$r" yes "same-device move removes the source"

# A missing source fails the move instead of reporting anything.
if qdrant_move_snapshot "$work/volume/snapshots/coll/nope.snapshot" "$work/backups/coll/nope.snapshot" >/dev/null 2>&1; then
  r=bad
else
  r=ok
fi
assert_eq "$r" ok "missing source fails the move"

# Cross-device: /dev/shm is its own tmpfs on the fleet box and on CI runners.  When it
# measures a different device than the scratch dir, the move must report a copy (the file
# still lands; the caller decides what a copy means for the run's success).
if [ -d /dev/shm ]; then
  scratch_dev="$(qdrant_device_of "$work")"
  shm_dev="$(qdrant_device_of /dev/shm)"
  if [ -n "$scratch_dev" ] && [ -n "$shm_dev" ] && [ "$scratch_dev" != "$shm_dev" ]; then
    printf 'snapshot-bytes' > "/dev/shm/ops1154-$$.snapshot"
    report="$(qdrant_move_snapshot "/dev/shm/ops1154-$$.snapshot" "$work/backups/coll/b.snapshot")"
    assert_case "$report" 'copy src_device=* dest_device=*' "cross-device move reports copy"
    [ -s "$work/backups/coll/b.snapshot" ] && r=yes || r=no
    assert_eq "$r" yes "cross-device move lands the file"
    rm -f "/dev/shm/ops1154-$$.snapshot"
  else
    echo "skip cross-device assertions: /dev/shm and the scratch dir share a device here"
  fi
fi

# The main flow must route the move through the measured helper and must carry a log line
# for each outcome, so a nightly log always says whether the move was a rename or a copy.
grep -q 'qdrant_move_snapshot "$src" "$dest"' "$SCRIPT" && r=yes || r=no
assert_eq "$r" yes "main flow moves via qdrant_move_snapshot"
grep -q 'move=\$move_report' "$SCRIPT" && r=yes || r=no
assert_eq "$r" yes "outcome lines carry the measured move report"

[ "$fail" -eq 0 ] || { echo FAILED; exit 1; }
echo "all tests passed"
