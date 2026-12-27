#!/usr/bin/env bash
# Daily Qdrant snapshot -> local /data/backups/qdrant -> Backblaze B2 (per-app buckets).
#
# Installed on the fleet Hetzner box as /usr/local/sbin/fleet-qdrant-snapshot.sh and run from
# /etc/cron.d/fleet-qdrant (see fleet-qdrant.cron next to this file).  Mirrors the discipline of
# fleet-sqlite-backup.sh: consistent app-level snapshot, checksum, local retention, off-box copy.
#
# The API key is read from the running container's environment at run time and never written to
# disk.  Qdrant writes the snapshot into its snapshots path, which is on the storage volume, and
# the file is then moved out to the backup root and released from Qdrant via the API.  The move
# is only a rename when both sides share a filesystem; see qdrant_move_snapshot (OPS-1154).
set -euo pipefail

CONTAINER="${QDRANT_CONTAINER:-}"
VOLUME="${QDRANT_VOLUME:-}"
# The Qdrant endpoint is private deployment inventory and is not committed here: it is
# resolved on this box at run time (QDRANT_API, else the published container port, else this
# box's own mesh address), and a missing value is a named failure, never a wrong default.
API="${QDRANT_API:-}"
ROOT="${QDRANT_BACKUP_ROOT:-/data/backups/qdrant}"
KEEP_LOCAL="${QDRANT_KEEP_LOCAL:-2}"          # snapshots per collection kept on the box
KEEP_REMOTE_DAYS="${QDRANT_KEEP_REMOTE_DAYS:-14}"
# collection -> rclone destination (per-app bucket discipline, under the hetzner/ prefix like the SQLite backups)
declare -A DEST=(
  ["socratic-trade"]="b2:jays-socratic-trade-eu/hetzner/qdrant/socratic-trade"
  ["fleet-agents"]="b2:jays-fleet-shared-eu/hetzner/qdrant/fleet-agents"
)



# The Qdrant container's name is private deployment inventory and is not committed here.
# It is resolved on this box at run time: QDRANT_CONTAINER wins, else the running
# container whose image is the Qdrant service is found.  Nothing is guessed: when neither
# source carries it, the caller gets a named error instead of a wrong container.
qdrant_container() {
  # CONTAINER_NAME is set in the caller's shell, so the endpoint resolver below sees the
  # same container this function found.
  if [ -n "$CONTAINER" ]; then
    CONTAINER_NAME="$CONTAINER"
    return 0
  fi
  local found
  found="$(docker ps --format '{{.Names}} {{.Image}}' 2>/dev/null | grep -i qdrant | head -1 | cut -d' ' -f1)" || found=""
  if [ -n "$found" ]; then
    CONTAINER="$found"
    CONTAINER_NAME="$found"
    return 0
  fi
  echo "fleet-qdrant-snapshot: the Qdrant container is not available: set QDRANT_CONTAINER in the environment, or run this on the host that runs the Qdrant service" >&2
  return 1
}

# The storage volume of the Qdrant service carries the same private resource id, so it is
# not committed either.  It is resolved on this box at run time: QDRANT_VOLUME wins, else
# the mount of the resolved container is read.  When neither source carries it, the caller
# gets a named error instead of a wrong path.
qdrant_volume() {
  if [ -n "$VOLUME" ]; then
    VOLUME_NAME="$VOLUME"
    return 0
  fi
  local found
  found="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/qdrant/storage"}}{{.Source}}{{end}}{{end}}' "$CONTAINER_NAME" 2>/dev/null)" || found=""
  if [ -n "$found" ]; then
    VOLUME="$found"
    VOLUME_NAME="$found"
    return 0
  fi
  echo "fleet-qdrant-snapshot: the Qdrant storage volume is not available: set QDRANT_VOLUME in the environment, or run this on the host that runs the Qdrant service" >&2
  return 1
}

# This box's own mesh address, read from Tailscale; empty when Tailscale is not installed.
box_mesh_host() {
  local host="" bin
  for bin in tailscale /usr/bin/tailscale /usr/local/bin/tailscale; do
    if command -v "$bin" >/dev/null 2>&1; then
      host="$("$bin" ip -4 2>/dev/null | head -1)"
      [ -n "$host" ] && break
    fi
  done
  printf '%s' "$host"
}

# The Qdrant endpoint on this box.  QDRANT_API wins; else the published port of the container;
# else this box's own mesh address.  Nothing is guessed: when none of them carries it, the
# caller gets a named error instead of a wrong address.  The operator-side reader for the same
# endpoints is fleet_rag/deploy_endpoint.py.
box_qdrant_api() {
  local published host
  # The port probe is not fatal: a missing container or a stopped daemon must not stop
  # the mesh-address fallback below.
  published="$(docker port "$CONTAINER" 6333/tcp 2>/dev/null | head -1)" || published=""
  case "$published" in
    ""|0.0.0.0:*|"[::]":*|:::*) ;;
    *) printf 'http://%s' "$published"; return 0 ;;
  esac
  host="$(box_mesh_host)"
  if [ -n "$host" ]; then
    printf 'http://%s:6333' "$host"
    return 0
  fi
  echo "fleet-qdrant-snapshot: the Qdrant endpoint is not available: set QDRANT_API in the environment, or run this on a host with Tailscale" >&2
  return 1
}

# Log label (Jay 2026-10-30): UTC stamp plus Central wall time with offset,
# e.g. "20261030T032000Z (10:20pm CDT, -05:00)".  Log lines only; snapshot file
# and object names stay plain UTC ...Z stamps.  $1 = stamp (default: now).
qdrant_ct_label() {
  local st="${1:-}" epoch
  [ -n "$st" ] || st="$(date -u +%Y%m%dT%H%M%SZ)"
  epoch="$(date -u -d "${st:0:4}-${st:4:2}-${st:6:2} ${st:9:2}:${st:11:2}:${st:13:2}" +%s 2>/dev/null || true)"
  if [ -z "$epoch" ]; then
    printf '%s' "$st"
    return 0
  fi
  printf '%s (%s)' "$st" "$(TZ=America/Chicago date -d "@${epoch}" '+%-I:%M%P %Z, %:z' 2>/dev/null || echo 'Central n/a')"
}

# Device number behind a path (stat %d); empty when the path cannot be measured.
qdrant_device_of() {
  stat -c %d -- "$1" 2>/dev/null || true
}

# Move one finished snapshot from the Qdrant volume to the backup root and report how the
# move went.  Same device on both sides: mv is a rename and the source filesystem gives the
# space back at once.  Different devices: mv silently becomes a copy followed by an unlink,
# so the source filesystem holds the whole snapshot for the entire copy (OPS-1154).  Prints
# "rename src_device=<n> dest_device=<n>" or "copy src_device=<n> dest_device=<n>"; returns
# 0 when the file landed at $2, 1 when the move itself failed.
qdrant_move_snapshot() {
  local src="$1" dest="$2" src_dev dest_dev kind
  src_dev="$(qdrant_device_of "$src")"
  dest_dev="$(qdrant_device_of "$(dirname "$dest")")"
  if [ -n "$src_dev" ] && [ "$src_dev" = "$dest_dev" ]; then
    kind=rename
  else
    kind=copy
  fi
  mv "$src" "$dest" || return 1
  printf '%s src_device=%s dest_device=%s\n' "$kind" "${src_dev:-unknown}" "${dest_dev:-unknown}"
}

# Bytes the next snapshot of collection $1 should take; nothing when that cannot be measured.
# A full snapshot is about as big as the collection's live files (both 31.7 GB for
# socratic-trade on 2026-12-27), so those are measured where Qdrant keeps them.  The newest
# snapshot in the backup folder $2 counts too, and the larger of the two wins.
qdrant_expected_bytes() {
  local live newest last=""
  # du exits 1 when a file goes away while it reads, and still prints the total.
  live="$(docker exec "$CONTAINER_NAME" du -sk "/qdrant/storage/collections/$1" 2>/dev/null | cut -f1)" || true
  [[ "$live" =~ ^[1-9][0-9]*$ ]] && live=$((live * 1024)) || live=0
  newest="$(ls -1t "$2"/*.snapshot 2>/dev/null | head -n 1)" || true
  [ -z "$newest" ] || last="$(stat -c %s -- "$newest" 2>/dev/null)" || true
  [[ "$last" =~ ^[1-9][0-9]*$ ]] || last=0
  [ "$last" -le "$live" ] || live="$last"
  [ "$live" -eq 0 ] || printf '%s' "$live"
}

# Is there room for one more snapshot of collection $1 (backup folder $2)?  The older local copy
# stays until the new one is off the box, so the new one needs room of its own (OPS-1198).
# Returns 1 with the reason in ROOM_REASON when it does not fit, or when anything needed to
# answer cannot be measured: a full volume would take the databases on it down as well.
# That includes the disk Qdrant builds the snapshot on, which is not the backup disk here: a whole
# copy sat on the main disk for about 6 minutes on every night from 2026-12-19 to 2026-12-26.
ROOM_REASON=""
qdrant_room_for() {
  local expected needed free where disk
  expected="$(qdrant_expected_bytes "$1" "$2")"
  if [ -z "$expected" ]; then
    ROOM_REASON="its size could not be measured"
    return 1
  fi
  # 10% plus 2 GiB for growth and for whatever else is writing: the same reserve as
  # fleet-sqlite-backup.sh (CT-2530).
  needed=$((expected + expected / 10 + 2 * 1024 * 1024 * 1024))
  # Qdrant builds the snapshot in its temp folder (the storage volume unless it is told
  # otherwise), puts it in the snapshots folder, and it ends in the backup folder.
  for where in build "$VOLUME_NAME/snapshots" "$2"; do
    if [ "$where" = build ]; then
      disk="the disk Qdrant builds it on"
      # The container's own shell expands the variable.
      # shellcheck disable=SC2016
      free="$(docker exec "$CONTAINER_NAME" sh -c 'df -B1 --output=avail -- "${QDRANT__STORAGE__TEMP_PATH:-/qdrant/storage}"' 2>/dev/null | tail -n 1 | tr -dc '0-9')" || true
    elif [ "$where" = "$2" ]; then
      disk="the backup disk"
      free="$(df -B1 --output=avail -- "$where" 2>/dev/null | tail -n 1 | tr -dc '0-9')" || true
    else
      # Not "the storage volume": here that is the main disk, and this folder is a mount of its own.
      disk="the disk with Qdrant's snapshots folder"
      free="$(df -B1 --output=avail -- "$where" 2>/dev/null | tail -n 1 | tr -dc '0-9')" || true
    fi
    if ! [[ "$free" =~ ^[0-9]+$ ]]; then
      ROOM_REASON="the free space on $disk could not be measured"
      return 1
    fi
    if [ "$free" -lt "$needed" ]; then
      ROOM_REASON="it needs $((needed / 1000000000)) GB free on $disk and there is $((free / 1000000000)) GB"
      return 1
    fi
  done
}

# Tell #alerts about a snapshot that was not made ($1 = collection, $2 = reason).  Posts as the
# Operator bot, like fleet-extra-autoprune.sh; the key reaches curl on stdin, never in its
# arguments, which any local user can read.  Returns 1 when the alert did not go out.
qdrant_alert() {
  local zrc="${QDRANT_ALERT_ZRC:-/root/.zuliprc-operator}" gap=$'\xc2\xa0 ' code
  if [ ! -r "$zrc" ]; then
    echo "[qdrant-snapshot] WARN alert not posted: no credential file"
    return 1
  fi
  code="$(printf 'user = "%s:%s"\n' "$(sed -n 's/^email=//p' "$zrc" | head -n 1)" "$(sed -n 's/^key=//p' "$zrc" | head -n 1)" |
    curl -sS -m 15 -K - -o /dev/null -w '%{http_code}' "$(sed -n 's/^site=//p' "$zrc" | head -n 1)/api/v1/messages" \
      --data-urlencode "type=stream" --data-urlencode "to=alerts" --data-urlencode "topic=host-disk-guardrail" \
      --data-urlencode "content=**The $1 Qdrant snapshot was skipped**:  $2.${gap}Nothing was deleted.${gap}Free some space on that disk, then run \`fleet-qdrant-snapshot.sh\` with the settings in \`/etc/cron.d/fleet-qdrant\`. @**Jay Wedgeworth|1211974**" 2>/dev/null)" || true
  case "$code" in
    2??) return 0 ;;
  esac
  echo "[qdrant-snapshot] WARN alert not posted: HTTP ${code:-none}"
  return 1
}

if [ "${QDRANT_SNAPSHOT_LIB_ONLY:-0}" = "1" ]; then
  return 0 2>/dev/null || exit 0
fi

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
LOGDIR="${QDRANT_LOG_DIR:-/var/log/fleet-backup}"
mkdir -p "$ROOT" "$LOGDIR"
LOG="$LOGDIR/qdrant-${STAMP}.log"
exec > >(tee -a "$LOG") 2>&1
echo "[qdrant-snapshot] start $(qdrant_ct_label "$STAMP")"

# One run at a time, from the space check to the last delete: two runs would both count the same
# free space (OPS-1198).  The kernel drops the lock when the run ends, however it ends.
LOCK="${QDRANT_LOCK:-/run/lock/fleet-qdrant-snapshot.lock}"
if ! { exec 9> "$LOCK"; } 2>/dev/null; then
  echo "[qdrant-snapshot] FAIL the lock file $LOCK cannot be opened, so nothing was started"
  exit 1
fi
if ! flock -n 9; then
  echo "[qdrant-snapshot] FAIL another snapshot run is still going, so nothing was started"
  exit 1
fi

qdrant_container || {
  echo "[qdrant-snapshot] FAIL the Qdrant container is not available"
  exit 1
}
qdrant_volume || {
  echo "[qdrant-snapshot] FAIL the Qdrant storage volume is not available"
  exit 1
}
KEY="$(docker inspect "$CONTAINER_NAME" --format '{{range .Config.Env}}{{println .}}{{end}}' \
       | sed -n 's/^QDRANT__SERVICE__API_KEY=//p' | head -1)"
if [ -z "$KEY" ]; then
  echo "[qdrant-snapshot] FAIL cannot read API key from container env"
  exit 1
fi
if [ -z "$API" ]; then
  API="$(box_qdrant_api)" || {
    echo "[qdrant-snapshot] FAIL the Qdrant endpoint is not available: set QDRANT_API in the environment"
    exit 1
  }
fi
api() { curl -sS --max-time "${3:-1800}" -H "api-key: $KEY" -H 'Content-Type: application/json' -X "$1" "$API$2"; }

if ! curl -sS --max-time 20 -o /dev/null -w '%{http_code}' "$API/healthz" | grep -q '^200$'; then
  echo "[qdrant-snapshot] FAIL qdrant healthz not 200"
  exit 1
fi

FAIL=0
for coll in "${!DEST[@]}"; do
  dest_dir="$ROOT/$coll"
  mkdir -p "$dest_dir"
  if ! qdrant_room_for "$coll" "$dest_dir"; then
    echo "[qdrant-snapshot] FAIL $coll not started: $ROOM_REASON; every existing snapshot is kept"
    qdrant_alert "$coll" "$ROOM_REASON" || echo "[qdrant-snapshot] FAIL $coll was skipped and nobody was told: only this log has it"
    FAIL=1
    continue
  fi
  echo "[qdrant-snapshot] $coll: creating snapshot"
  resp="$(api POST "/collections/$coll/snapshots?wait=true" 1800 || true)"
  name="$(printf '%s' "$resp" | jq -r '.result.name // empty' 2>/dev/null || true)"
  if [ -z "$name" ]; then
    echo "[qdrant-snapshot] FAIL $coll snapshot API returned no name: $(printf '%s' "$resp" | head -c 200)"
    FAIL=1
    continue
  fi
  src="$VOLUME_NAME/snapshots/$coll/$name"
  if [ ! -s "$src" ]; then
    echo "[qdrant-snapshot] FAIL $coll snapshot file missing on volume: $src"
    api DELETE "/collections/$coll/snapshots/$name" 120 >/dev/null || true
    FAIL=1
    continue
  fi
  dest="$dest_dir/${coll}-${STAMP}.snapshot"
  if ! move_report="$(qdrant_move_snapshot "$src" "$dest")"; then
    echo "[qdrant-snapshot] FAIL $coll move to $dest failed at $(qdrant_ct_label)"
    FAIL=1
    continue
  fi
  # Release Qdrant's bookkeeping for the moved file (404 is fine: the file is already gone).
  api DELETE "/collections/$coll/snapshots/$name" 120 >/dev/null 2>&1 || true
  sha256sum "$dest" > "${dest}.sha256"
  case "$move_report" in
    rename*)
      echo "[qdrant-snapshot] OK $coll -> $dest ($(du -h "$dest" | awk '{print $1}')) move=$move_report at $(qdrant_ct_label)"
      ;;
    *)
      # The move was a cross-device copy: the source filesystem held the whole snapshot for
      # the duration of the copy.  The file is safe at $dest and still goes off-box below,
      # but per OPS-1154 this move is not reported as a success — the peak only goes away
      # when Qdrant's snapshots directory lives on the backup filesystem (owner mount
      # change), so the run fails loudly until then.
      echo "[qdrant-snapshot] FAIL $coll -> $dest ($(du -h "$dest" | awk '{print $1}')) move=$move_report: cross-device copy held the whole snapshot on the source filesystem; not reporting a successful move (OPS-1154)"
      FAIL=1
      ;;
  esac

  echo "[qdrant-snapshot] $coll: copying to ${DEST[$coll]}"
  # Directory-style copy with --include: the box's scoped B2 key can list and write but not
  # read, and a single-file copy HEADs the destination object (403).  Same pattern as
  # fleet-sqlite-backup.sh.
  if rclone copy "$dest_dir" "${DEST[$coll]}/" --include "*${STAMP}*" --transfers 4 \
       --b2-chunk-size 96M --stats-one-line --stats 60s; then
    echo "[qdrant-snapshot] OK $coll off-box copy set=$(qdrant_ct_label "$STAMP") at $(qdrant_ct_label)"
    # Remote retention.
    rclone delete --min-age "${KEEP_REMOTE_DAYS}d" "${DEST[$coll]}/" || echo "[qdrant-snapshot] WARN $coll remote prune failed at $(qdrant_ct_label)"
    # Local retention: the newest KEEP_LOCAL snapshots and their checksums stay, never fewer than
    # the one just made.  Only here, after this run's copy is off the box (OPS-1198): when the
    # snapshot or its upload fails, the older local copy is the one good copy on this box.
    ls -1t "$dest_dir"/*.snapshot | tail -n +$((KEEP_LOCAL > 1 ? KEEP_LOCAL + 1 : 2)) | while read -r old; do
      [ "$old" != "$dest" ] || continue
      rm -f "$old" "${old}.sha256"
      echo "[qdrant-snapshot] pruned $(basename "$old") at $(qdrant_ct_label)"
    done
  else
    echo "[qdrant-snapshot] FAIL $coll off-box copy set=$(qdrant_ct_label "$STAMP") at $(qdrant_ct_label)"
    FAIL=1
  fi
done

# Anything Qdrant left behind under snapshots/ (aborted runs) is safe to drop after a day.
find "$VOLUME_NAME/snapshots" -type f -name '*.snapshot' -mtime +1 -delete 2>/dev/null || true

echo "[qdrant-snapshot] done $(qdrant_ct_label "$STAMP") finished $(qdrant_ct_label) fail=$FAIL"
exit $FAIL
