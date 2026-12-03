#!/bin/bash
# ST-4563: one recover process per STATE_DIR.  A second start for the same
# app must not run the probe loop or write the restart budget at the same time.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
RECOVER="${ROOT}/fleet-health-recover.sh"
tmp="$(mktemp -d)"
hold_pids=()
# SIGTERM to the recover bash can leave its sleep child holding FD 9.
# Kill the child first so the lock is released (systemd does this via the
# unit cgroup; this test is not a systemd unit).
# The hold hook runs sleep with FD 9 closed, so killing the holder releases the lock
# even if the child outlives it; children are still killed first to avoid orphans.
stop_holder() {
  local pid="$1" child
  for child in $(ps -o pid= --ppid "$pid" 2>/dev/null); do
    kill "$child" 2>/dev/null || true
  done
  kill "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
}

cleanup() {
  local p
  for p in "${hold_pids[@]:-}"; do
    stop_holder "$p"
  done
  rm -rf "$tmp"
}
trap cleanup EXIT

# exec so $! is the recover process that holds FD 9, not a wrapper subshell.
hold() {
  exec bash "$RECOVER" --flock-hold "$1"
}

try() {
  bash "$RECOVER" --flock-try "$1" || true
}

wait_acquired() {
  local marker="$1/held" n=0
  while [ "$n" -lt 50 ]; do
    if [ -f "$marker" ]; then
      return 0
    fi
    sleep 0.05
    n=$((n + 1))
  done
  echo "FAIL holder never wrote $marker" >&2
  exit 1
}

dir_a="${tmp}/socratic-app"
dir_b="${tmp}/usage-monitor"
mkdir -p "$dir_a" "$dir_b"

hold "$dir_a" >/dev/null &
hold_pids+=($!)
wait_acquired "$dir_a"

got="$(try "$dir_a")"
if [ "$got" != "busy" ]; then
  echo "FAIL expected busy for a second socratic-app start, got '$got'" >&2
  exit 1
fi

hold "$dir_b" >/dev/null &
hold_pids+=($!)
wait_acquired "$dir_b"
try_b="$(try "$dir_b")"
if [ "$try_b" != "busy" ]; then
  echo "FAIL expected usage-monitor holder to keep its own lock, got '$try_b'" >&2
  exit 1
fi

stop_holder "${hold_pids[0]}"
hold_pids=("${hold_pids[1]}")

got=""
n=0
while [ "$n" -lt 20 ]; do
  got="$(try "$dir_a")"
  if [ "$got" = "acquired" ]; then
    break
  fi
  sleep 0.05
  n=$((n + 1))
done
if [ "$got" != "acquired" ]; then
  echo "FAIL expected acquired after the socratic-app holder exited, got '$got'" >&2
  exit 1
fi

# --find-container is read-only: it must return while a holder owns the lock
# (it may find no container in this env; the point is that it does not hang).
fc_env=(APP_NAME=socratic-app APP_UUID=test-uuid RESOURCE_NAME=test-resource
        INTERNAL_HEALTH_URL=http://127.0.0.1:1/api/live STATE_DIR="$dir_b")
fc_rc=0
timeout 10 env "${fc_env[@]}" bash "$RECOVER" --find-container >/dev/null 2>&1 || fc_rc=$?
if [ "$fc_rc" = 124 ]; then
  echo "FAIL --find-container blocked on the instance lock held by another process" >&2
  exit 1
fi

echo "ok  health-lock $(bash -n "$RECOVER" && echo 'bash -n clean')"
