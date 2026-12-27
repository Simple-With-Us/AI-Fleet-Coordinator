#!/usr/bin/env bash
# Offline tests for when fleet-qdrant-snapshot.sh may start a snapshot and when it may delete an
# older one (OPS-1198).  The whole script runs, against temp folders and stand-ins for docker,
# curl, rclone and df.  No Docker, no Qdrant, no network.
#   bash scripts/test-fleet-qdrant-snapshot-room.sh
set -euo pipefail
[ "$(uname -s)" = Linux ] || { echo "skip: fleet-qdrant-snapshot.sh runs only on the Linux host"; exit 0; }
SCRIPT="${QDRANT_SNAPSHOT_SCRIPT:-$(cd "$(dirname "$0")/.." && pwd)/scripts/hetzner/fleet-qdrant-snapshot.sh}"
bash -n "$SCRIPT"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/bin"
export W="$work/m"

cat > "$work/bin/docker" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  inspect) echo "QDRANT__SERVICE__API_KEY=fixture" ;;
  exec) case "$*" in *"df -B1"*) [ "${FREE_BUILD:-}" != unreadable ] || exit 1; printf 'Avail\n%s\n' "${FREE_BUILD:-50000000000}"; exit 0 ;; esac
    [ -n "${LIVE_KB:-}" ] || exit 1; printf '%s\t%s\n' "$LIVE_KB" "${!#}"; exit "${DU_EXIT:-0}" ;;
  *) exit 1 ;;
esac
EOF
# Every free-space question is answered by the test; everything else about df is out of reach.
cat > "$work/bin/df" <<'EOF'
#!/usr/bin/env bash
[ "$FREE" != unreadable ] || exit 1
free="$FREE"; case "${!#}" in "$W"/backups/*) free="${FREE_BACKUPS:-$FREE}" ;; esac
printf 'Avail\n%s\n' "$free"
EOF
# Qdrant and Zulip.  A snapshot request makes the file Qdrant would make, and notes what was there.
cat > "$work/bin/curl" <<'EOF'
#!/usr/bin/env bash
case "$*" in
  *healthz*) printf 200 ;;
  */api/v1/messages*) cat > "$W/alert.stdin"; printf '%s\n' "$@" >> "$W/alert.args"; printf '%s' "${ALERT_HTTP:-200}" ;;
  *"-X POST"*) coll="$(printf '%s' "$*" | sed 's,.*/collections/\([^/]*\)/.*,\1,')"
    echo "$coll" >> "$W/made"
    ls "$W/backups/$coll" > "$W/there-at-start.$coll"
    [ -z "${API_FAILS:-}" ] || { echo '{"status":{"error":"no space left"}}'; exit 0; }
    echo new > "$W/volume/snapshots/$coll/fresh.snapshot"
    echo '{"result":{"name":"fresh.snapshot"}}' ;;
esac
EOF
cat > "$work/bin/rclone" <<'EOF'
#!/usr/bin/env bash
[ "$1" = copy ] || exit 0
ls "$2" > "$W/there-at-upload.$(basename "$2")"
exit "${UPLOAD_EXIT:-0}"
EOF
chmod +x "$work/bin/"*

fail=0
OLD=socratic-trade-20261225T042001Z.snapshot
GB=1000000000
is() { if [ "$1" = "$2" ]; then echo "ok   $3"; else echo "FAIL $3: got '$1' want '$2'"; fail=1; fi; }
has() { if grep -qF -- "$2" "$1" 2>/dev/null; then echo "ok   $3"; else echo "FAIL $3: no '$2' in $(basename "$1")"; fail=1; fi; }
kept() { [ -e "$W/backups/socratic-trade/$OLD" ] && [ -e "$W/backups/socratic-trade/$OLD.sha256" ] && echo yes || echo no; }
count() { ls "$W/backups/$1" | grep -c '\.snapshot$' || true; }
# run NAME=value...: a fresh tree with one older snapshot, then the whole script.  Sets rc.
run() {
  rm -rf "$W"
  mkdir -p "$W/volume/snapshots/socratic-trade" "$W/volume/snapshots/fleet-agents" "$W/backups/socratic-trade" "$W/backups/fleet-agents"
  : > "$W/made"
  echo old > "$W/backups/socratic-trade/$OLD"; echo sum > "$W/backups/socratic-trade/$OLD.sha256"
  touch -d '1 day ago' "$W/backups/socratic-trade/$OLD"
  printf 'email=fixture@example.com\nkey=fixture-key\nsite=https://zulip.example.com\n' > "$W/zuliprc"
  rc=0
  env -u DU_EXIT -u ALERT_HTTP -u API_FAILS -u UPLOAD_EXIT -u FREE_BACKUPS -u FREE_BUILD PATH="$work/bin:$PATH" \
    QDRANT_CONTAINER=fixture QDRANT_API=http://qdrant.example.com QDRANT_VOLUME="$W/volume" QDRANT_BACKUP_ROOT="$W/backups" \
    QDRANT_LOG_DIR="$W/logs" QDRANT_LOCK="$work/lock" QDRANT_ALERT_ZRC="$W/zuliprc" QDRANT_KEEP_LOCAL=1 QDRANT_KEEP_REMOTE_DAYS=2 \
    LIVE_KB=30979652 FREE=$((50 * GB)) "$@" bash "$SCRIPT" > "$W/out" 2>&1 || rc=$?
}

run
is "$rc" 0 "with room, the run succeeds"
is "$(kept)" no "with room, the older copy goes once the new one is off the box"
is "$(count socratic-trade)" 1 "with room, one snapshot is left"
has "$W/there-at-start.socratic-trade" "$OLD" "the older copy is still there when the new one starts"
has "$W/there-at-upload.socratic-trade" "$OLD" "the older copy is still there during the upload"
is "$([ -e "$W/alert.args" ] && echo yes || echo no)" no "a good run posts no alert"

# The night this was written for: 29.1 GB free, a 31.7 GB snapshot.
run FREE=29115977728
is "$rc" 1 "without room, the run fails"
is "$(cat "$W/made")" "" "without room, Qdrant is never asked for a snapshot"
is "$(kept)" yes "without room, the older copy stays"
has "$W/out" "FAIL socratic-trade not started: it needs 37 GB free on the disk with Qdrant's snapshots folder and there is 29 GB" "without room, the log says how much was missing"
has "$W/alert.args" "it needs 37 GB free on the disk with Qdrant's snapshots folder and there is 29 GB" "without room, an alert says so"
is "$(grep -c fixture-key "$W/alert.args" || true)" 0 "the alert key is never in curl's arguments"
has "$W/alert.stdin" "fixture-key" "the alert key goes to curl on stdin"

# 31,723,163,648 bytes live, plus 10%, plus 2 GiB.
run FREE=37042963660
is "$rc" 0 "exactly enough room is enough"
run FREE=37042963659
is "$rc" 1 "one byte short is short"
run FREE_BACKUPS=$((5 * GB))
is "$rc" 1 "a full backup volume stops it when the snapshots are on another one"
has "$W/out" "it needs 37 GB free on the backup disk and there is 5 GB" "a full backup volume is named as the backup disk"
run FREE=unreadable
is "$rc,$(kept),$(cat "$W/made")" "1,yes," "free space that cannot be read means no snapshot"
# The disk Qdrant builds on is another one: 31 GB free there, and all the room it wants here.
run FREE_BUILD=$((31 * GB))
is "$rc,$(kept),$(cat "$W/made")" "1,yes," "a full build disk starts nothing and deletes nothing"
has "$W/out" "it needs 37 GB free on the disk Qdrant builds it on and there is 31 GB" "the log names the build disk"
run FREE_BUILD=37042963660
is "$rc" 0 "exactly enough room on the build disk is enough"
run FREE_BUILD=37042963659
is "$rc" 1 "one byte short on the build disk is short"
run FREE_BUILD=unreadable
is "$rc,$(kept),$(cat "$W/made")" "1,yes," "a build disk that cannot be read means no snapshot"
run LIVE_KB= FREE=$((5 * GB))
has "$W/out" "OK socratic-trade ->" "with no live size, the newest snapshot's size is used"
has "$W/out" "FAIL fleet-agents not started: its size could not be measured" "with neither size, the snapshot is refused"
is "$rc" 1 "a refused collection fails the run, and the other one still goes"
run DU_EXIT=1
is "$rc" 0 "a file that goes away while the size is read does not stop the run"

run API_FAILS=1
is "$rc,$(kept)" "1,yes" "a snapshot that fails leaves the older copy"
run UPLOAD_EXIT=1
is "$rc,$(kept),$(count socratic-trade)" "1,yes,2" "an upload that fails leaves both copies"
run QDRANT_KEEP_LOCAL=0
is "$rc,$(count socratic-trade)" "0,1" "keeping none still keeps the one just made"
run QDRANT_KEEP_LOCAL=2
is "$(kept),$(count socratic-trade)" "yes,2" "keeping two keeps the older one"
run QDRANT_ALERT_ZRC=/nonexistent FREE=1
is "$rc" 1 "a missing alert credential does not hide the failure"
has "$W/out" "WARN alert not posted: no credential file" "a missing alert credential is logged"
has "$W/out" "FAIL socratic-trade was skipped and nobody was told" "the log says that nobody was told"
run ALERT_HTTP=500 FREE=1
has "$W/out" "WARN alert not posted: HTTP 500" "an alert the server refuses is logged"
has "$W/out" "FAIL socratic-trade was skipped and nobody was told" "a refused alert reaches the run, too"
run FREE=1
is "$(grep -c 'nobody was told' "$W/out" || true)" 0 "an alert that went out is not reported as missing"

exec 8> "$work/lock"; flock -n 8
run
is "$rc,$(kept),$(cat "$W/made")" "1,yes," "a second run while one is going starts nothing and deletes nothing"
has "$W/out" "FAIL another snapshot run is still going" "the second run says why it stopped"
exec 8>&-
run
is "$rc" 0 "the next run goes ahead once the lock is free"
run QDRANT_LOCK="$work/none/lock"
is "$rc,$(kept),$(cat "$W/made")" "1,yes," "a lock that cannot be opened starts nothing"

[ "$fail" -eq 0 ] || { echo FAILED; exit 1; }
echo "all tests passed"
