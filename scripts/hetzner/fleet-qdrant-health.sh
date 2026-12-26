#!/usr/bin/env bash
# Qdrant health rows for fleet-health-verify.sh (called from it every 15 minutes; on FAIL the
# caller pages via the existing rate-limited Pushover path).  Prints OK/WARN/FAIL lines in the
# same shape as the caller and exits 1 when anything is FAIL.
#
#   1. latest local Qdrant snapshot per collection is younger than MAX_SNAPSHOT_HOURS
#   2. the fleet-agents ingest sentinel (doc_id meta/ingest-status, written by the nightly
#      Oracle routine on the Mac) is younger than MAX_INGEST_HOURS -- this is the dead-man switch
#      for the ingest routine; if Oracle stops running it, this row pages.
set -uo pipefail

CONTAINER="${QDRANT_CONTAINER:-}"
# The Qdrant endpoint is private deployment inventory and is not committed here: it is
# resolved on this box at run time (QDRANT_API, else the published container port, else this
# box's own mesh address), and a missing value is a named failure, never a wrong default.
API="${QDRANT_API:-}"
ROOT="${QDRANT_BACKUP_ROOT:-/data/backups/qdrant}"
MAX_SNAPSHOT_HOURS="${MAX_SNAPSHOT_HOURS:-36}"
MAX_INGEST_HOURS="${MAX_INGEST_HOURS:-30}"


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
  echo "fleet-qdrant-health: the Qdrant container is not available: set QDRANT_CONTAINER in the environment, or run this on the host that runs the Qdrant service" >&2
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
  echo "fleet-qdrant-health: the Qdrant endpoint is not available: set QDRANT_API in the environment, or run this on a host with Tailscale" >&2
  return 1
}

FAIL=0
now=$(date +%s)

for coll in socratic-trade fleet-agents; do
  latest=$(ls -1t "$ROOT/$coll"/*.snapshot 2>/dev/null | head -1 || true)
  # fleet-extra-autoprune.sh may drop a snapshot that is safely off-box.  Its .sha256 stays and dates that backup.
  [ -n "$latest" ] || latest=$(ls -1t "$ROOT/$coll"/*.snapshot.sha256 2>/dev/null | head -1 || true)
  if [ -z "$latest" ]; then
    echo "WARN qdrant_backup_$coll none_yet"
    continue
  fi
  hrs=$(( (now - $(stat -c %Y "$latest")) / 3600 ))
  if [ "$hrs" -gt "$MAX_SNAPSHOT_HOURS" ]; then
    echo "FAIL qdrant_backup_$coll stale>${hrs}h file=$(basename "$latest")"
    FAIL=1
  else
    echo "OK  qdrant_backup_$coll age_hours=$hrs file=$(basename "$latest")"
  fi
done

qdrant_container || {
  echo "FAIL qdrant_container unresolved"
  exit 1
}
KEY="$(docker inspect "$CONTAINER_NAME" --format '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null \
       | sed -n 's/^QDRANT__SERVICE__API_KEY=//p' | head -1)"
if [ -z "$KEY" ]; then
  echo "FAIL qdrant_ingest_sentinel no_api_key"
  exit 1
fi
if [ -z "$API" ]; then
  API="$(box_qdrant_api)" || {
    echo "FAIL qdrant_api_endpoint unresolved"
    exit 1
  }
fi
resp=$(curl -sS --max-time 20 -H "api-key: $KEY" -H 'Content-Type: application/json' \
        -X POST "$API/collections/fleet-agents/points/scroll" \
        -d '{"limit":1,"with_payload":["updated_at","ingest_run","ok"],"filter":{"must":[{"key":"doc_id","match":{"value":"meta/ingest-status"}}]}}' 2>/dev/null || true)
upd=$(printf '%s' "$resp" | jq -r '.result.points[0].payload.updated_at // empty' 2>/dev/null || true)
okflag=$(printf '%s' "$resp" | jq -r '.result.points[0].payload.ok // empty' 2>/dev/null || true)
if [ -z "$upd" ]; then
  echo "WARN qdrant_ingest_sentinel none_yet"
else
  hrs=$(( (now - upd / 1000) / 3600 ))
  if [ "$hrs" -gt "$MAX_INGEST_HOURS" ]; then
    echo "FAIL qdrant_ingest_sentinel stale>${hrs}h"
    FAIL=1
  elif [ "$okflag" = "false" ]; then
    echo "FAIL qdrant_ingest_sentinel last_run_failed age_hours=$hrs"
    FAIL=1
  else
    echo "OK  qdrant_ingest_sentinel age_hours=$hrs"
  fi
fi
exit $FAIL
