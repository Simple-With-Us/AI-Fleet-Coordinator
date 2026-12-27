#!/bin/bash
# Contract tests for fleet-health-recover.sh --check-body.
# A live ST payload (top-level ok:true, nested dependency ok:false) must
# pass.  Substring-grepping "ok":false used to bounce production.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
RECOVER="${ROOT}/fleet-health-recover.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

check() {
  bash "$RECOVER" --check-body "$@"
}

assert_ok() {
  if ! check "$1"; then
    echo "FAIL expected pass: $1" >&2
    exit 1
  fi
}

assert_no() {
  if check "$1"; then
    echo "FAIL expected reject: $1" >&2
    exit 1
  fi
}

# Live 2026-08-21 ST shape (trimmed): process healthy, one dependency down.
printf '%s\n' '{"ok":true,"checks":{"db":"ok","dependencies":{"congress.trade":{"ok":false},"usage-monitor":{"ok":true}}}}' \
  >"${tmp}/st-nested.json"
assert_ok "${tmp}/st-nested.json"

# UM / CT liveness
printf '%s\n' '{"ok":true,"status":"live"}' >"${tmp}/um.json"
assert_ok "${tmp}/um.json"
printf '%s\n' '{"ok":true,"db":true}' >"${tmp}/ct.json"
assert_ok "${tmp}/ct.json"

# Real downs
printf '%s\n' '{"ok":false,"checks":{"dependencies":{"x":{"ok":true}}}}' >"${tmp}/top-false.json"
assert_no "${tmp}/top-false.json"
printf '%s\n' '{"ok":true,"db":false}' >"${tmp}/db-false.json"
assert_no "${tmp}/db-false.json"
printf '%s\n' '{"status":"live"}' >"${tmp}/no-ok.json"
assert_no "${tmp}/no-ok.json"
printf '%s\n' 'not-json' >"${tmp}/bad.json"
assert_no "${tmp}/bad.json"
printf '%s\n' '[]' >"${tmp}/arr.json"
assert_no "${tmp}/arr.json"

# Spaces around colon still parse as JSON
printf '%s\n' '{ "ok" : true, "nested": { "ok" : false } }' >"${tmp}/spaces.json"
assert_ok "${tmp}/spaces.json"

# Coolify /restart queues a deployment.  Only when docker could not bounce.
if bash "$RECOVER" --coolify-fallback 1; then
  echo "FAIL expected no Coolify fallback after docker ok" >&2
  exit 1
fi
if ! bash "$RECOVER" --coolify-fallback 0; then
  echo "FAIL expected Coolify fallback when docker failed" >&2
  exit 1
fi

# Run guard (ST-4635): defer a due restart while a strategy run is in progress.
if command -v sqlite3 >/dev/null 2>&1; then
  db="${tmp}/app.db"
  sqlite3 "$db" "CREATE TABLE strategy_runs (id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL);
                 CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);"
  guard() { bash "$RECOVER" --run-guard-state "$db"; }
  expect_state() {
    local got; got="$(guard)"
    case "$got" in
      "$1"*) ;;
      *) echo "FAIL run guard expected '$1', got '$got' ($2)" >&2; exit 1 ;;
    esac
  }
  expect_state idle "empty tables"
  sqlite3 "$db" "INSERT INTO strategy_runs VALUES ('r1', strftime('%Y-%m-%dT%H:%M:%fZ','now','-60 seconds'), NULL, 'running');"
  expect_state "running runs=1 locks=0" "fresh running row"
  sqlite3 "$db" "UPDATE strategy_runs SET started_at = strftime('%Y-%m-%dT%H:%M:%fZ','now','-5 hours');"
  expect_state idle "orphaned running row older than RUN_GUARD_RUNNING_MAX_AGE_SEC"
  sqlite3 "$db" "UPDATE strategy_runs SET status='completed';
                 INSERT INTO settings VALUES ('strategy_run_lock:u1:a1', json_object('owner','x','expiresAt', strftime('%Y-%m-%dT%H:%M:%fZ','now','+240 seconds')), '');
                 INSERT INTO settings VALUES ('strategy_run_lock:u2', 'not json', '');
                 INSERT INTO settings VALUES ('strategy_run_lockout', json_object('expiresAt','9999-01-01T00:00:00.000Z'), '');"
  expect_state "running runs=0 locks=1" "live lease; malformed and look-alike keys ignored"
  sqlite3 "$db" "UPDATE settings SET value = json_object('owner','x','expiresAt', strftime('%Y-%m-%dT%H:%M:%fZ','now','-1 seconds')) WHERE key='strategy_run_lock:u1:a1';"
  expect_state idle "expired lease"
  got="$(bash "$RECOVER" --run-guard-state "${tmp}/missing.db")"
  [[ "$got" == "unknown db-missing" ]] || { echo "FAIL missing db -> '$got'" >&2; exit 1; }
  printf 'garbage' >"${tmp}/bad.db"
  got="$(bash "$RECOVER" --run-guard-state "${tmp}/bad.db")"
  [[ "$got" == unknown* ]] || { echo "FAIL corrupt db -> '$got'" >&2; exit 1; }
  echo "ok  run-guard-state (sqlite3)"
else
  echo "skip run-guard-state (no sqlite3)"
fi

defer() { RUN_GUARD_MAX_DEFER_SEC=900 bash "$RECOVER" --run-guard-defer "$@" 2>/dev/null; }
defer "running runs=1 locks=0" 0 1000 || { echo "FAIL first deferral should defer" >&2; exit 1; }
defer "running runs=1 locks=0" 1000 1899 || { echo "FAIL 899s should still defer" >&2; exit 1; }
if defer "running runs=1 locks=0" 1000 1900; then echo "FAIL cap reached should restart" >&2; exit 1; fi
defer "unknown query-failed" 0 1000 || { echo "FAIL unknown should defer" >&2; exit 1; }
if defer "idle" 1000 1200; then echo "FAIL idle should restart" >&2; exit 1; fi
if defer "idle" 0 1200; then echo "FAIL idle with no deferral should restart" >&2; exit 1; fi

# Fail closed (ST-4635 Kody): a guard decision status other than 0 (defer)
# or 1 (proceed) must defer, bounded by RUN_GUARD_MAX_DEFER_SEC.
decide_rc() { RUN_GUARD_MAX_DEFER_SEC=900 bash "$RECOVER" --run-guard-decide-rc "$@" 2>/dev/null; }
decide_rc 0 0 1000 || { echo "FAIL inner defer should defer" >&2; exit 1; }
if decide_rc 1 0 1000; then echo "FAIL inner proceed should proceed" >&2; exit 1; fi
for bad in 2 3 127 130; do
  decide_rc "$bad" 0 1000 || { echo "FAIL unexpected rc=$bad should defer" >&2; exit 1; }
  decide_rc "$bad" 1000 1899 || { echo "FAIL unexpected rc=$bad at 899s should defer" >&2; exit 1; }
  if decide_rc "$bad" 1000 1900; then echo "FAIL unexpected rc=$bad past cap should restart" >&2; exit 1; fi
done
msg="$(RUN_GUARD_MAX_DEFER_SEC=900 bash "$RECOVER" --run-guard-decide-rc 2 0 1000 2>&1 >/dev/null || true)"
[[ "$msg" == *"rc=2"*"failing closed"* ]] || { echo "FAIL unexpected rc not logged: '$msg'" >&2; exit 1; }

# /api/live is process-only liveness: any 2xx is healthy, body not parsed.
resp() { bash "$RECOVER" --check-response "$@"; }
printf '%s\n' '{"ok":true,"probe":"live"}' >"${tmp}/live.json"
printf '%s\n' '{"probe":"live"}' >"${tmp}/live-no-ok.json"
printf '' >"${tmp}/empty.txt"
for u in http://10.0.1.5:4000/api/live http://10.0.1.5:4000/api/live/ \
         'http://10.0.1.5:4000/api/live?x=1' http://10.0.1.5:4000/live; do
  resp "$u" 200 "${tmp}/live.json" || { echo "FAIL live body $u" >&2; exit 1; }
  resp "$u" 200 "${tmp}/live-no-ok.json" || { echo "FAIL live 2xx without ok $u" >&2; exit 1; }
  resp "$u" 204 "${tmp}/empty.txt" || { echo "FAIL live 204 empty $u" >&2; exit 1; }
  if resp "$u" 503 "${tmp}/live.json"; then echo "FAIL live 503 $u" >&2; exit 1; fi
  if resp "$u" 302 "${tmp}/live.json"; then echo "FAIL live 3xx $u" >&2; exit 1; fi
done
# Non-liveness URLs (usage-monitor /api/health) keep the body contract.
um=http://10.0.1.6:3000/api/health
resp "$um" 200 "${tmp}/um.json" || { echo "FAIL um health ok" >&2; exit 1; }
if resp "$um" 200 "${tmp}/no-ok.json"; then echo "FAIL um health without ok must fail" >&2; exit 1; fi
if resp "$um" 200 "${tmp}/top-false.json"; then echo "FAIL um health top false" >&2; exit 1; fi
if resp "$um" 500 "${tmp}/um.json"; then echo "FAIL um 500" >&2; exit 1; fi
if resp http://10.0.1.6:3000/api/liveness 200 "${tmp}/no-ok.json"; then echo "FAIL look-alike path must keep body check" >&2; exit 1; fi
if resp http://10.0.1.6:3000/x/api/live 200 "${tmp}/no-ok.json"; then echo "FAIL nested look-alike path must keep body check" >&2; exit 1; fi

# Sentry remediation events (OPS-957): one event per remediation action and
# per fail-streak, fail-open so emission can never break remediation.
sentry_app_env=(APP_NAME=fixture-app RESOURCE_NAME=fixture-app APP_UUID=uuid-123 FAIL_THRESHOLD=2)
payload="$(env "${sentry_app_env[@]}" SENTRY_EMIT_DRY_RUN=1 bash "$RECOVER" --sentry-event remediation docker_restart restored 3 abc123def456 fixture-app "restart recorded" healthy)"
PAYLOAD="$payload" python3 - <<'PYEOF' || { echo "FAIL sentry remediation payload shape" >&2; exit 1; }
import json, os
e = json.loads(os.environ["PAYLOAD"])
assert e["tags"] == {"app": "fixture-app", "action": "docker_restart",
                     "outcome": "restored", "kind": "remediation"}, e["tags"]
x = e["extra"]
assert x["container_id"] == "abc123def456", x
assert x["container_name"] == "fixture-app", x
assert x["consecutive_fails"] == 3 and x["fail_threshold"] == 2, x
assert x["health_outcome"] == "healthy" and x["action_detail"] == "restart recorded", x
assert e["timestamp"] and x["observed_at"], e
assert e["fingerprint"] == ["fleet-health-recover", "fixture-app", "remediation", "docker_restart"], e
PYEOF
echo "ok  sentry remediation event payload"

streak="$(env "${sentry_app_env[@]}" SENTRY_EMIT_DRY_RUN=1 bash "$RECOVER" --sentry-event fail_streak fail_streak streak 2 abc123def456 fixture-app "consecutive health failures reached threshold 2" down)"
PAYLOAD="$streak" python3 - <<'PYEOF' || { echo "FAIL sentry fail-streak payload shape" >&2; exit 1; }
import json, os
e = json.loads(os.environ["PAYLOAD"])
assert e["tags"]["kind"] == "fail_streak" and e["tags"]["outcome"] == "streak", e["tags"]
assert e["extra"]["consecutive_fails"] == 2 and e["extra"]["health_outcome"] == "down", e["extra"]
PYEOF
echo "ok  sentry fail-streak event payload"

# No DSN configured: emission is a silent no-op, exit 0, nothing on stdout.
out="$(bash "$RECOVER" --sentry-event remediation docker_restart restored 3 abc123def456 fixture-app "restart recorded" healthy)"
[[ -z "$out" ]] || { echo "FAIL sentry no-DSN must print nothing, got: $out" >&2; exit 1; }
# A malformed DSN must not propagate and must never be echoed back.
out="$(SENTRY_FLEET_DSN='not-a-dsn' bash "$RECOVER" --sentry-event remediation docker_restart restored 3 abc123def456 fixture-app "restart recorded" healthy)"
[[ "$out" != *"not-a-dsn"* ]] || { echo "FAIL sentry malformed DSN echoed" >&2; exit 1; }
# An unreachable Sentry host must not propagate (connection refused, fail-open).
SENTRY_FLEET_DSN='https://deadbeefcafe@127.0.0.1:9/4242' bash "$RECOVER" --sentry-event remediation restart failed 5 abc123def456 fixture-app "no container" down   || { echo "FAIL sentry unreachable DSN must not fail the hook" >&2; exit 1; }
echo "ok  sentry emission is fail-open (no DSN, malformed DSN, unreachable host)"

# Skip/defer/failure events are rate-gated per action (Sentry review on the
# OPS-957 PR): remediate() runs every loop pass while a skip condition
# persists, so an ungated skip would emit every CHECK_INTERVAL_SEC.
gate() { STATE_DIR="${tmp}/sentry-state" SENTRY_SKIP_EVENT_MIN_INTERVAL_SEC=900 bash "$RECOVER" --sentry-skip-gate "$@"; }
gate skip_cooldown 1000 || { echo "FAIL first skip should emit" >&2; exit 1; }
if gate skip_cooldown 1001; then echo "FAIL repeat skip inside the interval must be suppressed" >&2; exit 1; fi
if gate skip_cooldown 1899; then echo "FAIL skip at 899s must still be suppressed" >&2; exit 1; fi
gate skip_cooldown 1900 || { echo "FAIL skip at the interval should emit again" >&2; exit 1; }
gate skip_deploy_active 1001 || { echo "FAIL a different action has its own gate" >&2; exit 1; }
echo "ok  sentry skip events are rate-gated per action"

# Job-lock guard (usage-monitor R2 archive): only a HELD flock defers.
if command -v flock >/dev/null 2>&1; then
  lockdir="${tmp}/archive-work"
  mkdir -p "$lockdir"
  probe() { bash "$RECOVER" --run-guard-probe "" "$1"; }
  [[ "$(probe "$lockdir")" == "idle" ]] || { echo "FAIL empty lock dir must be idle" >&2; exit 1; }
  : > "${lockdir}/prod-old.lock"
  [[ "$(probe "$lockdir")" == "idle" ]] || { echo "FAIL leftover unheld lock must be idle" >&2; exit 1; }
  : > "${lockdir}/prod-live.lock"
  exec 8<"${lockdir}/prod-live.lock"
  flock -x 8
  [[ "$(probe "$lockdir")" == "running lock=prod-live.lock" ]] || { echo "FAIL held lock must read running" >&2; exit 1; }
  exec 8<&-
  [[ "$(probe "$lockdir")" == "idle" ]] || { echo "FAIL released lock must be idle" >&2; exit 1; }
  [[ "$(probe "${tmp}/no-such-dir")" == "unknown lock-dir-unreadable" ]] || { echo "FAIL missing lock dir must be unknown" >&2; exit 1; }
  [[ ! -e "${tmp}/no-such-dir" ]] || { echo "FAIL probe must not create paths" >&2; exit 1; }
  mkfifo "${lockdir}/pipe.lock"
  [[ "$(timeout 5 bash "$RECOVER" --run-guard-probe "" "$lockdir")" == "idle" ]] || { echo "FAIL a FIFO must not block or defer" >&2; exit 1; }
  rm -f "${lockdir}/pipe.lock"
  echo "ok  run-guard-probe (job lock)"
else
  echo "skip run-guard-probe (no flock)"
fi

echo "ok  health-body $(bash -n "$RECOVER" && echo 'bash -n clean')"
