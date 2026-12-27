#!/usr/bin/env bash
# The archive lock is contention ONLY when the lock directory is really there.
# A permission or filesystem error must fail immediately instead of being
# retried into a "lock timeout" that misreports what happened.
#
# Fully offline: acquire_archive_lock is extracted from ship-testflight.sh and
# driven with a stubbed log/die/sleep, so no Xcode, no keychain and no network.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
script="${here}/ship-testflight.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }

extract_lock() {
  awk '
    /^acquire_archive_lock\(\) \{/ { grab = 1 }
    grab { print }
    grab && /^\}/ { exit }
  ' "$script"
}

extract_lock > "${tmp}/lock.sh"
sed -n '/^release_archive_lock() {/,/^}/p' "$script" >> "${tmp}/lock.sh"
grep -q '^acquire_archive_lock()' "${tmp}/lock.sh" || fail "acquire_archive_lock not found in ship-testflight.sh"

# log/die/cleanup_asc_tmp/sleep are stubs: sleep must not really wait, so the
# held-lock case runs its whole retry budget in a moment.
run_lock() {
  local state_dir="$1" lock_dir="$2"
  {
    echo 'log() { echo "log: $*"; }'
    echo 'die() { echo "die: $*" >&2; exit 1; }'
    echo 'cleanup_asc_tmp() { :; }'
    echo 'sleep() { :; }'
    if [[ "${3:-}" == release-before-stat ]]; then
      # Interleave a real release after the real mkdir gets EEXIST and
      # immediately before its lstat.  The next mkdir must acquire the lock.
      cat <<'STUB'
python3() {
  {
    cat <<'PY'
import os
original_lstat = os.lstat
def release_then_stat(path):
    os.rmdir(path)
    return original_lstat(path)
os.lstat = release_then_stat
PY
    cat
  } | command python3 "$@"
}
STUB
    fi
    echo "STATE_DIR=\"${state_dir}\""
    echo "ARCHIVE_LOCK_DIR=\"${lock_dir}\""
    cat "${tmp}/lock.sh"
    echo 'acquire_archive_lock'
    echo 'echo acquired'
    if [[ "${3:-}" == successor ]]; then
      echo 'release_archive_lock'
      echo 'mkdir "$ARCHIVE_LOCK_DIR"'
    fi
  } > "${tmp}/harness.sh"
  local out rc=0
  out="$(bash "${tmp}/harness.sh" 2>&1)" || rc=$?
  printf '%s\n--rc=%s\n' "$out" "$rc"
}

# 1. A free lock is taken (the function's own EXIT trap releases it again).
mkdir -p "${tmp}/free"
out="$(run_lock "${tmp}/free" "${tmp}/free/archive.lockdir")"
grep -q '^acquired$' <<<"$out" || fail "a free lock was not taken: ${out}"
grep -q 'archive lock busy' <<<"$out" && fail "a free lock was reported busy"
grep -q 'archive lock acquisition failed' <<<"$out" && fail "a free lock was reported as a non-contention error"

# 2. A held lock is retried, and only then times out.
mkdir -p "${tmp}/held/archive.lockdir"
out="$(run_lock "${tmp}/held" "${tmp}/held/archive.lockdir")"
grep -q 'archive lock busy; waiting' <<<"$out" || fail "a held lock was not retried: ${out}"
grep -q 'archive lock timeout' <<<"$out" || fail "a held lock did not time out: ${out}"
grep -q 'archive lock acquisition failed' <<<"$out" && fail "a held lock was reported as a non-contention error"
grep -q -- '--rc=1' <<<"$out" || fail "a held lock did not exit non-zero: ${out}"

# 3. A mkdir failure that is NOT contention fails immediately.
#    The parent of the lock path is a regular file, so mkdir fails with
#    ENOTDIR (a filesystem error, not an existing lock directory), and it must
#    not be retried into a timeout.
mkdir -p "${tmp}/broken"
: > "${tmp}/broken/blocker"
out="$(run_lock "${tmp}/broken" "${tmp}/broken/blocker/archive.lockdir")"
grep -q 'archive lock acquisition failed' <<<"$out" || fail "a non-contention mkdir error was not reported: ${out}"
grep -q 'archive lock busy; waiting' <<<"$out" && fail "a non-contention mkdir error was retried as a held lock"
grep -q 'archive lock timeout' <<<"$out" && fail "a non-contention mkdir error was reported as a lock timeout"
grep -q -- '--rc=1' <<<"$out" || fail "a non-contention mkdir error did not exit non-zero: ${out}"

mkdir -p "${tmp}/race/archive.lockdir"
out="$(run_lock "${tmp}/race" "${tmp}/race/archive.lockdir" release-before-stat)"
grep -q '^acquired$' <<<"$out" || fail "a lock released during inspection was not acquired: ${out}"
[[ ! -e "${tmp}/race/archive.lockdir" ]] || fail "acquired lock was not released"

out="$(run_lock "${tmp}/race" "${tmp}/race/archive.lockdir" successor)"
[[ -d "${tmp}/race/archive.lockdir" ]] || fail "early release removed its successor's lock: ${out}"

: > "${tmp}/free/archive.lockdir"
out="$(run_lock "${tmp}/free" "${tmp}/free/archive.lockdir")"
grep -q 'archive lock acquisition failed' <<<"$out" || fail "regular file lock collision: ${out}"
grep -q 'archive lock busy' <<<"$out" && fail "a regular file was reported busy"

echo "ok: archive lock retries contention and fails fast on other mkdir errors"
