#!/bin/bash
# fleet-extra-autoprune - Jay directive 2026-11-01: when the fleet-extra volume reaches 80% used
# or grows >=10 GB within 4 hours, investigate and prune without waiting for a reply.
# Scope is deliberately mechanical and safe:
#   1) stale git transfer garbage (tmp_* under any .git/objects on the volume, >60 min old)
#   2) superseded local backups: keep only the newest COMPLETE dump of each database in /data/backups
#      (complete = its .sha256 is written, not empty, and no -journal sidecar); in-flight dumps are never touched.
#   3) superseded Qdrant snapshots: keep the newest PROVEN one per collection dir and everything
#      newer.  Proven = its .sha256 holds its hash and that run's own log records its off-box copy.
#      Until 2026-12-25 this kept the newest file by name alone, and the job publishes that name
#      before either step, so the previous good copy went about 9 minutes too early (HH-295).
# In 2 and 3 only a name the backup jobs make counts, <what>-<UTC stamp>, with a stamp that is a real time in
# the past.  A file named any other way stays, and never counts as the newest.
#   4) the server copy of a Qdrant snapshot that Backblaze holds, for the collections in AUTOPRUNE_OFFSITE only
#      (Jay 2026-12-26: Socratic Trade, about 30 GB).  It goes only while the volume is at 80% or more, when
#      it is the newest one and PROVEN (rule 3), the backup run has finished, Backblaze lists it at the same
#      size with the same whole-file SHA1 as the file on this server, and holds the same checksum file.
#      The .sha256 stays.  A restore means downloading it first.
# Anything else (lanes, scratch, working trees) is never deleted by this script.
# Alerts post as the Operator bot (credential /root/.zuliprc-operator), stream alerts,
# topic fleet-extra-autoprune.  Every action is logged to /var/log/fleet-extra-autoprune.log.
# Installed at /usr/local/sbin/fleet-extra-autoprune.sh, run by /etc/cron.d/fleet-extra-autoprune every
# 5 minutes.  Test: scripts/test-fleet-extra-autoprune.sh, which is what the AUTOPRUNE_* paths are for.
set -u
# The volume's path is host configuration (FLEET_SERVER_VOLUME, set in 60-fleet-server-roots.sh, which cron
# does not read), never written in this repository.  With no volume it stops and deletes nothing.
ROOTS=${AUTOPRUNE_ROOTS:-/etc/profile.d/60-fleet-server-roots.sh}
MOUNT=${AUTOPRUNE_MOUNT:-${FLEET_SERVER_VOLUME:-$(sh -c '. "$1" >/dev/null 2>&1; printf %s "${FLEET_SERVER_VOLUME:-}"' sh "$ROOTS" 2>/dev/null)}}
BACKUPS=${AUTOPRUNE_BACKUPS:-/data/backups}
# Every folder/database that fleet-sqlite-backup.sh dumps.  A new one is kept in full until it is added here.
DUMPS=${AUTOPRUNE_DUMPS:-socratic/socratic-app congress/congress-trade usage-monitor/usage-monitor usage-monitor/usage-monitor-vol}
SNAPLOGS=${AUTOPRUNE_SNAPLOGS:-/var/log/fleet-backup}
# collection=rclone folder that fleet-qdrant-snapshot.sh copies it to.  A collection not named here keeps its copy.
OFFSITE=${AUTOPRUNE_OFFSITE-socratic-trade=b2:jays-socratic-trade-eu/hetzner/qdrant/socratic-trade}
RCLONE=${AUTOPRUNE_RCLONE:-rclone}
STATE=${AUTOPRUNE_STATE:-/root/.fleet-extra-autoprune}
mkdir -p "$STATE"
# When each alert last went out.  In memory, because a full root disk is just when an alert must still go out.
STAMPS=${AUTOPRUNE_STAMPS:-/run/fleet-extra-autoprune}
mkdir -p "$STAMPS" 2>/dev/null
LOG=${AUTOPRUNE_LOG:-/var/log/fleet-extra-autoprune.log}
ZRC=${AUTOPRUNE_ZRC:-/root/.zuliprc-operator}
NOW=$(date +%s)
log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$LOG"; }
zfield() { sed -n "s/^$1=//p" "$ZRC" | head -n 1; }
# The key reaches curl on stdin, never in its arguments, which any local user can read.  A post that fails is
# logged and not sent again until the next alert is due, because a timed-out post may have arrived.
zpost() {  # curl --data-urlencode fields
  local code
  if [ ! -r "$ZRC" ]; then log "alert not posted: no credential file at $ZRC"; return 1; fi
  code=$(printf 'user = "%s:%s"\n' "$(zfield email)" "$(zfield key)" |
    curl -sS -m 15 -K - -o /dev/null -w '%{http_code}' "$(zfield site)/api/v1/messages" "$@" 2>/dev/null)
  case "$code" in 2??) return 0 ;; esac
  log "alert not posted: HTTP ${code:-none}"
  return 1
}
due() {  # stamp file, seconds.  True, and stamped now, when the last alert of that kind is older than that.
  local last
  last=$(cat "$STAMPS/$1" 2>/dev/null)
  [ $((NOW-${last:-0})) -gt "$2" ] || return 1
  echo "$NOW" 2>/dev/null > "$STAMPS/$1" || log "could not note when the alert went out, so it may repeat"
  return 0
}
# An unmounted volume leaves its empty folder on the root disk, and df would then measure the root disk.
if ! mountpoint -q -- "$MOUNT" 2>/dev/null; then
  log "stopped: no volume (FLEET_SERVER_VOLUME is '${MOUNT:-unset}', which is not a mounted volume); nothing deleted"
  printf '{"generated_at":"%s","triggered":false,"stopped":"no volume"}\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$STATE/status.json"
  if due last-stopped-alert 21600; then
    zpost --data-urlencode "type=stream" --data-urlencode "to=alerts" --data-urlencode "topic=fleet-extra-autoprune" \
      --data-urlencode "content=**fleet-extra auto-prune has stopped**:  it cannot find the volume, so nothing there is being watched or pruned.  Check that the volume is mounted and that FLEET_SERVER_VOLUME names it (log: /var/log/fleet-extra-autoprune.log on the host). @**Jay Wedgeworth|1211974**"
  fi
  exit 1
fi
USED_BYTES=$(df -B1 --output=used "$MOUNT" | tail -1 | tr -dc '0-9'); USED_BYTES=${USED_BYTES:-0}
PCT=$(df --output=pcent "$MOUNT" | tail -1 | tr -dc '0-9'); PCT=${PCT:-0}
echo "$NOW $USED_BYTES" >> "$STATE/samples"
awk -v cut=$((NOW-28800)) '$1 >= cut' "$STATE/samples" > "$STATE/samples.tmp" && mv "$STATE/samples.tmp" "$STATE/samples"
BASE=$(awk -v lim=$((NOW-14400)) '$1 <= lim {v=$2} END {print v}' "$STATE/samples")
GROWTH_GB=0
if [ -n "$BASE" ]; then GROWTH_GB=$(( (USED_BYTES - BASE) / 1073741824 )); fi
TRIGGER=""
[ "$PCT" -ge 80 ] && TRIGGER="pct"
[ "$GROWTH_GB" -ge 10 ] && TRIGGER="${TRIGGER:+$TRIGGER+}growth"
if [ -z "$TRIGGER" ]; then
  printf '{"generated_at":"%s","pct":%s,"growth_gb_4h":%s,"triggered":false}\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$PCT" "$GROWTH_GB" > "$STATE/status.json"
  exit 0
fi
exec 9>"${AUTOPRUNE_LOCK:-/var/lock/fleet-extra-autoprune.lock}"
flock -n 9 || exit 0
PRUNED=0  # bytes this run deleted.  The volume's own change is reported apart, because other writers move it too.
SZ=0
drop() {  # delete one file, set SZ to its size and add it to PRUNED
  SZ=$(stat -c %s -- "$1" 2>/dev/null) || return 1
  rm -f -- "$1" && PRUNED=$((PRUNED + SZ))
}
made_by_job() {  # file name, what it holds, ending.  True for <what>-<UTC stamp><ending> with a real, past stamp.
  local s=${1#"$2"-}
  [ "$s" != "$1" ] || return 1
  [[ $s =~ ^([0-9]{4})([0-9]{2})([0-9]{2})T([0-9]{2})([0-9]{2})([0-9]{2})Z(\..+)$ ]] || return 1
  [ "${BASH_REMATCH[7]}" = "$3" ] || return 1
  # date refuses a day or an hour that does not exist.
  s=$(date -u -d "${BASH_REMATCH[1]}-${BASH_REMATCH[2]}-${BASH_REMATCH[3]} ${BASH_REMATCH[4]}:${BASH_REMATCH[5]}:${BASH_REMATCH[6]}" +%s 2>/dev/null) || return 1
  [ "$s" -le "$NOW" ]
}
snapshot_proven() {  # collection, snapshot path.  Anything missing or unreadable means not proven.
  local base stamp hash name
  base=$(basename "$2")
  stamp=${base#"$1"-}
  [ "$stamp" != "$base" ] || return 1
  stamp=${stamp%.snapshot}
  [ -r "$2.sha256" ] || return 1
  read -r hash name 2>/dev/null < "$2.sha256" || return 1
  [[ $hash =~ ^[0-9a-f]{64}$ ]] || return 1
  # The whole name:  a record for <base>.partial is not one for <base>.
  [ "${name##*/}" = "$base" ] || return 1
  # The job writes this log itself on every run, by cron or by hand.
  grep -qF -- "[qdrant-snapshot] OK $1 off-box copy set=$stamp " "$SNAPLOGS/qdrant-$stamp.log" 2>/dev/null
}
prune_git_tmp() {  # 1) stale git transfer garbage anywhere on the volume, in one walk
  local f total=0
  while IFS= read -r -d '' f; do
    if drop "$f"; then total=$((total + SZ)); fi
  done < <(find "$MOUNT" -xdev -name node_modules -prune -o -path '*/.git/objects/*' -name 'tmp_*' -type f -mmin +60 -print0 2>/dev/null)
  if [ "$total" -gt 0 ]; then log "pruned stale git tmp files bytes=$total"; fi
}
prune_dumps() {  # 2) superseded local backups: keep the newest COMPLETE dump of each database
  local what db f kept dumps
  for what in $DUMPS; do
    db=${what##*/}
    mapfile -t dumps < <(ls -1 "$BACKUPS/$what"-*.db 2>/dev/null | sort -r)
    kept=""
    for f in "${dumps[@]}"; do
      made_by_job "${f##*/}" "$db" .db || continue
      # -s, not -f: sha256sum creates the file empty and fills it only when it has read the whole dump.
      if [ ! -s "$f.sha256" ] || [ -e "$f-journal" ]; then continue; fi
      if [ -z "$kept" ]; then kept=$f; continue; fi
      if [ -e "$f.zst.partial" ]; then continue; fi  # still being compressed
      if drop "$f"; then
        # A finished compressed copy is checked against this same hash.
        [ -e "$f.zst" ] || rm -f -- "$f.sha256"
        log "pruned superseded backup $f bytes=$SZ"
      fi
    done
  done
}
prune_snapshots() {  # 3) superseded Qdrant snapshots: keep the newest proven one per collection, and everything newer
  local dir coll f proven snaps
  for dir in "$BACKUPS"/qdrant/*/; do
    [ -d "$dir" ] || continue
    coll=$(basename "$dir")
    mapfile -t snaps < <(ls -1 "$dir"*.snapshot 2>/dev/null | sort -r)
    proven=""
    for f in "${snaps[@]}"; do
      made_by_job "${f##*/}" "$coll" .snapshot || continue
      if [ -z "$proven" ]; then
        if snapshot_proven "$coll" "$f"; then proven=$f; fi
        continue
      fi
      if drop "$f"; then rm -f -- "$f.sha256"; log "pruned superseded qdrant snapshot $f bytes=$SZ proven=$(basename "$proven")"; fi
    done
    if [ -z "$proven" ] && [ "${#snaps[@]}" -gt 1 ]; then
      log "kept all ${#snaps[@]} $coll snapshots: none has both a checksum and a recorded off-box copy"
    fi
  done
}
# True only when the remote answers and matches.  Backblaze checks each uploaded part, and holds the whole-file
# SHA1 rclone recorded from the source, so the same name and size with other contents does not pass.  A yes is
# always hashed from the file's bytes as they are now.  Only a refusal is remembered, so it is not reread every run.
offsite_holds() {  # snapshot path, rclone folder
  local name size seen memo key sum
  name=${1##*/}
  size=$(stat -c %s -- "$1" 2>/dev/null) || return 1
  timeout 60 "$RCLONE" cat "$2/$name.sha256" 2>/dev/null | cmp -s - "$1.sha256" || return 1
  seen=$(offsite_listing "$name" "$2")
  [[ $seen =~ ^$size\ [0-9a-f]{40}$ ]] || return 1
  memo="$STATE/refused-$name"
  key="$(stat -c '%y %z' -- "$1") $seen"
  [ "$(cat "$memo" 2>/dev/null)" != "$key" ] || return 1
  sum=$(nice sha1sum < "$1") || return 1
  # Asked again after the hashing, which takes minutes, so the answer is current.
  seen=$(offsite_listing "$name" "$2")
  [ "$seen" != "$size ${sum%% *}" ] || return 0
  if [ -n "$seen" ]; then echo "$key" 2>/dev/null > "$memo"; fi
  return 1
}
offsite_listing() {  # file name, rclone folder.  Prints "<size> <sha1>", or nothing.
  timeout 60 "$RCLONE" lsf --files-only --format sh --hash SHA-1 --separator ' ' --include "/$1" "$2/" 2>/dev/null
}
prune_offsite() {  # 4) the server copy of a snapshot the off-box store holds, only while the volume is still full
  local pair coll remote dir f newest stamp pct old
  for pair in $OFFSITE; do
    coll=${pair%%=*}
    remote=${pair#*=}
    dir="$BACKUPS/qdrant/$coll"
    pct=$(df --output=pcent "$MOUNT" | tail -1 | tr -dc '0-9')
    [ "${pct:-0}" -ge 80 ] || return 0
    newest=""
    while IFS= read -r f; do
      if made_by_job "${f##*/}" "$coll" .snapshot; then newest=$f; break; fi
    done < <(ls -1 "$dir"/*.snapshot 2>/dev/null | sort -r)
    [ -n "$newest" ] || continue
    stamp=${newest##*/"$coll"-}
    stamp=${stamp%.snapshot}
    # "done" is the job's last line.  Before it, the job may still be reading or counting this file.
    if ! snapshot_proven "$coll" "$newest" || ! grep -qF -- "[qdrant-snapshot] done $stamp " "$SNAPLOGS/qdrant-$stamp.log" 2>/dev/null; then
      continue
    fi
    if ! offsite_holds "$newest" "$remote"; then
      log "kept $newest: the off-box copy could not be confirmed at $remote"
      continue
    fi
    drop "$newest" || continue
    rm -f -- "$STATE/refused-${newest##*/}"
    log "pruned server copy of qdrant snapshot $newest bytes=$SZ restore_from=$remote/${newest##*/}"
    OFFSITE_NOTE="${OFFSITE_NOTE}  It removed the server copy of the ${coll} snapshot ($((SZ/1073741824)) GB). Backblaze has it, so a restore means downloading it first."
    # Older checksum files whose snapshots are gone.  The newest one still dates the last backup.
    for old in "$dir/$coll"-*.snapshot.sha256; do
      if [ "$old" != "$newest.sha256" ] && [ -e "$old" ] && [ ! -e "${old%.sha256}" ]; then rm -f -- "$old"; fi
    done
  done
}
OFFSITE_NOTE=""
prune_git_tmp
# The trigger measures the volume, so it may only delete backups that are on it.
if [ "$(stat -Lc %d -- "$BACKUPS" 2>/dev/null)" = "$(stat -Lc %d -- "$MOUNT")" ]; then
  prune_dumps
  prune_snapshots
  prune_offsite
else
  log "left the backups alone: $BACKUPS is missing or on another disk"
fi
sync
USED_AFTER=$(df -B1 --output=used "$MOUNT" | tail -1 | tr -dc '0-9'); USED_AFTER=${USED_AFTER:-$USED_BYTES}
PCT_AFTER=$(df --output=pcent "$MOUNT" | tail -1 | tr -dc '0-9'); PCT_AFTER=${PCT_AFTER:-$PCT}
log "trigger=$TRIGGER pct_before=$PCT growth_gb_4h=$GROWTH_GB pruned_bytes=$PRUNED volume_change_bytes=$((USED_AFTER - USED_BYTES)) pct_after=$PCT_AFTER"
# Say plainly when there was nothing to delete (HH-296):  the space is then held by something this script may not touch.
if [ "$PRUNED" -gt 0 ]; then
  DID="It deleted $((PRUNED/1048576)) MB of files that newer copies replace"
else
  DID="It found nothing it is allowed to delete, so freeing space needs someone to look"
fi
if due last-alert 1800; then
  zpost --data-urlencode "type=stream" --data-urlencode "to=alerts" --data-urlencode "topic=fleet-extra-autoprune" \
    --data-urlencode "content=**fleet-extra auto-prune** - trigger: ${TRIGGER} (${PCT}% used, +${GROWTH_GB} GB in 4h).  ${DID}.${OFFSITE_NOTE} (backups:  newest complete copy always kept, on the server or in Backblaze;  log: /var/log/fleet-extra-autoprune.log on the host).  Volume now at ${PCT_AFTER}% used.  Acting on Jay's 2026-11-01 standing rule: 10 GB growth in 4 hours, or 80% used. @**Jay Wedgeworth|1211974**"
fi
printf '{"generated_at":"%s","pct":%s,"growth_gb_4h":%s,"triggered":true,"pruned_bytes":%s,"pct_after":%s}\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$PCT" "$GROWTH_GB" "$PRUNED" "$PCT_AFTER" > "$STATE/status.json"
exit 0
