#!/bin/bash
# fleet-disk-guardrail v3 - adaptive-cadence root disk + Litestream replication guardrail, fleet-hetzner-nbg1.
# Cron tick every 2 min (/etc/cron.d/fleet-disk-guardrail); the script self-throttles full checks:
#   normal tier: every 15 min | warning tier: every 5 min | critical tier: every tick.
# Tiers: warning = >=80% or avail <40G; critical = >=90% or avail <20G, for root and the fleet volume
# the fleet volume (AFC-577);  /tmp (a 16G tmpfs) by percent only.
# Born 2026-10-29: B2 daily upload cap -> UM Litestream compaction retry storm -> staging +48G -> root 100%, no alert fired.
# Alerts always log to /root/.fleet-disk-guardrail/alerts.log. They post to Zulip #alerts (topic host-disk-guardrail)
# ONLY when the Operator bot credential /root/.zuliprc-operator exists (identity rule 2026-10-29: never post as another
# agent's bot).
# v3 (OPS-1155): every alert now also names what grew.  Each full check records sizes of a short list of directories
# (cheap set every check, the slow set about hourly in the background) under $STATE/growth, and an alert quotes the
# biggest growers between the newest and an older snapshot.  No full-disk walk.  `fleet-disk-guardrail.sh --growth
# [root|volume|/mount]` prints the same report by hand.  Source of truth: AI-Fleet-Coordinator scripts/hetzner/fleet-disk-guardrail.sh.
# Who is tagged (owner, Oct 29 2026, AFC-577; AI-Fleet-Coordinator docs/HOUSEKEEPER.md, Alert Tiers): a mild resource
# issue (warning tier, Litestream staging, replication errors) tags BF-Housekeeper and GB-Housekeeper (and Jay, as
# before); the critical tier of any watched filesystem, almost out of space, tags @all and then DMs Jay why, as the @all rule requires.
set -u
STATE=${GUARDRAIL_STATE:-/root/.fleet-disk-guardrail}
mkdir -p "$STATE"
ZRC=${GUARDRAIL_ZRC:-/root/.zuliprc-operator}
NOW=$(date +%s)
# The fleet volume's path is host configuration (FLEET_SERVER_VOLUME, set in /etc/profile.d/60-fleet-server-roots.sh, which cron does not read), never written in this repository.
FLEET_VOL=${FLEET_SERVER_VOLUME:-$(sh -c '. /etc/profile.d/60-fleet-server-roots.sh >/dev/null 2>&1; printf %s "${FLEET_SERVER_VOLUME:-}"' 2>/dev/null)}
# ---- Growth attribution (OPS-1155) ---------------------------------------------------------------------------------
GROWTH_DIR="${GUARDRAIL_GROWTH_DIR:-$STATE/growth}"
GROWTH_MIN_MB=${GUARDRAIL_GROWTH_MIN_MB:-512}          # a directory must grow by at least this to be named
GROWTH_BASE_AGE=${GUARDRAIL_GROWTH_BASE_AGE:-1800}     # compare against a snapshot at least this old when there is one
GROWTH_KEEP_MIN=${GUARDRAIL_GROWTH_KEEP_MIN:-1440}     # snapshots older than this are deleted
GROWTH_SLOW_EVERY=${GUARDRAIL_GROWTH_SLOW_EVERY:-3600}
FAST_DIRS=${GUARDRAIL_FAST_DIRS:-"/var/lib/docker/volumes /var/lib/docker/containers /var/log /data /root ${FLEET_VOL:+$FLEET_VOL/backups}"}
SLOW_DIRS=${GUARDRAIL_SLOW_DIRS:-"/home /var/lib/containerd /opt /usr ${FLEET_VOL:+$FLEET_VOL/apps}"}
USED_MOUNTS=${GUARDRAIL_USED_MOUNTS:-"/ $FLEET_VOL"}
growth_dirs() { # $1=dir list, $2=output file (appended), $3=seconds each du may take: "path<TAB>MB" for each child, the directory's own total left out
  local d
  for d in $1; do
    [ -d "$d" ] || continue
    timeout "$3" ionice -c3 nice -n19 du -xm --max-depth=1 -- "$d" 2>/dev/null | sed '$d' | awk -F'\t' '{print $2 "\t" $1}'
  done >> "$2"
}
growth_snapshot() { # $1=fast|slow ; fast also records used MB per mount
  mkdir -p "$GROWTH_DIR" || return 0
  local out="$GROWTH_DIR/$(date +%s).$1.tsv" m u
  : > "$out.part"
  if [ "$1" = fast ]; then
    for m in $USED_MOUNTS; do mountpoint -q "$m" 2>/dev/null || continue; u=$(df -m --output=used "$m" | tail -1 | tr -dc '0-9'); printf '#used\t%s\t%s\n' "$m" "${u:-0}" >> "$out.part"; done
    growth_dirs "$FAST_DIRS" "$out.part" "${GUARDRAIL_FAST_TIMEOUT:-8}"
  else
    growth_dirs "$SLOW_DIRS" "$out.part" "${GUARDRAIL_SLOW_TIMEOUT:-100}"
  fi
  mv "$out.part" "$out"
  find "$GROWTH_DIR" -name '*.tsv' -mmin +"$GROWTH_KEEP_MIN" -delete 2>/dev/null || true
}
growth_report() { # $1=root or a mount path ; prints one line for the filesystem and up to 4 growers, newest vs an older snapshot
  [ -d "$GROWTH_DIR" ] || return 0
  local mode=${1:-root}; [ "$mode" = volume ] && mode=$FLEET_VOL
  [ -n "$mode" ] || return 0
  find "$GROWTH_DIR" -name '*.tsv' | sort | xargs -r awk -F'\t' -v mode="$mode" -v base_age="$GROWTH_BASE_AGE" -v minmb="$GROWTH_MIN_MB" -v vol="$FLEET_VOL" '
    FNR==1 { n=split(FILENAME, a, "/"); k=a[n]; t=k; sub(/\..*$/, "", t); t+=0; sub(/^[0-9]+\./, "", k); sub(/\.tsv$/, "", k); if (t>lastT[k]) lastT[k]=t }
    $1=="#used" { u="#" $2; c[u]++; T[u,c[u]]=t; V[u,c[u]]=$3+0; next }
    /^#/ { next }
    { c[$1]++; T[$1,c[$1]]=t; V[$1,c[$1]]=$2+0; kind[$1]=k }
    END {
      for (p in c) {
        n=c[p]; if (n<2) continue
        lt=T[p,n]; b=1
        if (substr(p,1,1)!="#" && lt<lastT[kind[p]]) continue   # not in the newest snapshot of its set: deleted, or its du timed out
        for (i=n-1;i>=1;i--) if (lt-T[p,i]>=base_age) { b=i; break }
        d=V[p,n]-V[p,b]; w=lt-T[p,b]
        if (substr(p,1,1)=="#") {
          m=substr(p,2); if ((mode=="root" && m=="/") || m==mode) printf "A\t%d\t%d\t%d\t%d\n", d, w, V[p,n], lt
          continue
        }
        fleet=(vol!="" && index(p,vol)==1)
        if (mode=="root" ? fleet : index(p,mode)!=1) continue
        if (d>=minmb) printf "G\t%d\t%d\t%s\n", d, w, p
      }
    }' | sort -t$'\t' -k1,1 -k2,2nr | awk -F'\t' '
      function dur(s) { return s>=5400 ? sprintf("%.1fh", s/3600) : sprintf("%dm", (s+30)/60) }
      $1=="A" { printf "Used %.0f GB, %+.1f GB in the last %s.\n", $4/1024, $2/1024, dur($3); next }
      $1=="G" && ++g<=4 { printf "  - %s %+.1f GB in %s\n", $4, $2/1024, dur($3) }
      END { if (g==0) print "  - no watched directory grew by the minimum since the earlier snapshot." }'
}
growth_text() { # alert suffix for filesystem $1
  local r; r=$(growth_report "$1" 2>/dev/null) || r=""
  [ -n "$r" ] && printf '\n\nWhat grew:  %s' "$(printf '%s' "$r" | tr '\n' ' ' | sed 's/  - /\n- /g')"
}
case "${1:-}" in
  --growth) [ "${2:-}" = --snap ] && { growth_snapshot fast; shift; }; growth_report "${2:-root}"; exit 0 ;;
  --snapshot) growth_snapshot fast; [ "${2:-}" = --slow ] && growth_snapshot slow; exit 0 ;;
esac
ROOT_PCT=$(df --output=pcent / | tail -1 | tr -dc '0-9'); ROOT_PCT=${ROOT_PCT:-0}
ROOT_AVAIL_GB=$(df -BG --output=avail / | tail -1 | tr -dc '0-9'); ROOT_AVAIL_GB=${ROOT_AVAIL_GB:-999}
tier_of() { # $1=pct used $2=GB free $3=1 to judge the free GB too (a small tmpfs is judged by percent only)
  if [ "$1" -ge 90 ] || { [ "$3" = 1 ] && [ "$2" -lt 20 ]; }; then echo 2
  elif [ "$1" -ge 80 ] || { [ "$3" = 1 ] && [ "$2" -lt 40 ]; }; then echo 1
  else echo 0; fi
}
TIER=$(tier_of "$ROOT_PCT" "$ROOT_AVAIL_GB" 1)
# The other filesystems the fleet fills (AFC-577):  the fleet volume (every Code tree and lane) and /tmp (tmpfs).
# Same tiers as root;  each entry is mount:tier:pct:availGB.  The cadence follows the worst of them.
EXTRA=""; WORST=$TIER
for spec in ${FLEET_VOL:+"$FLEET_VOL 1"} "/tmp 0"; do
  set -- $spec
  mountpoint -q "$1" 2>/dev/null || continue
  p=$(df --output=pcent "$1" | tail -1 | tr -dc '0-9'); p=${p:-0}
  a=$(df -BG --output=avail "$1" | tail -1 | tr -dc '0-9'); a=${a:-999}
  t=$(tier_of "$p" "$a" "$2")
  EXTRA="$EXTRA $1:$t:$p:$a"
  [ "$t" -gt "$WORST" ] && WORST=$t
done
case $WORST in 2) INTERVAL=0 ;; 1) INTERVAL=300 ;; *) INTERVAL=900 ;; esac
LAST=$(cat "$STATE/last-full-check" 2>/dev/null || echo 0)
if [ -z "${GUARDRAIL_FORCE:-}" ] && [ $((NOW-LAST)) -lt $INTERVAL ]; then
  printf '{\n  "generated_at": "%s",\n  "root_pct": %s,\n  "root_avail_gb": %s,\n  "tier": %s,\n  "full_check": false\n}\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$ROOT_PCT" "$ROOT_AVAIL_GB" "$TIER" > /root/fleet-disk-guardrail-status.json
  exit 0
fi
exec 9>"$STATE/check.lock"; flock -n 9 || exit 0   # a slow tick never stacks a second check on top of the first
date +%s > "$STATE/last-full-check"
growth_snapshot fast
cooldown_ok() { local f="$STATE/alerted.$1" cd="$2"; [ ! -f "$f" ] && return 0; local last; last=$(cat "$f" 2>/dev/null || echo 0); [ $((NOW-last)) -gt $cd ]; }
mark_alerted() { date +%s > "$STATE/alerted.$1"; }
KEEPERS='@**BF-Housekeeper|1216054** @**GB-Housekeeper|1215533**'
JAY='@**Jay Wedgeworth|1211974**'
zpost() { # the rest of the arguments are curl --data-urlencode fields
  curl -sS -m 15 -u "$(grep '^email=' $ZRC | cut -d= -f2-):$(grep '^key=' $ZRC | cut -d= -f2-)" \
    "$(grep '^site=' $ZRC | cut -d= -f2-)/api/v1/messages" "$@" >/dev/null 2>&1 || true
}
alert() { # $1=title $2=body $3=tier ("mild" or "all")
  printf '%s %s :: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "$2" >> "$STATE/alerts.log"
  [ -f "$ZRC" ] || return 0
  local tag="$KEEPERS $JAY"
  [ "$3" = "all" ] && tag='@**all**'
  zpost --data-urlencode "type=stream" --data-urlencode "to=alerts" --data-urlencode "topic=host-disk-guardrail" \
    --data-urlencode "content=**Host disk guardrail - $1**
$2
$tag"
  [ "$3" = "all" ] || return 0
  # The @all rule (owner, Oct 27 2026): a bot that uses @all on its own DMs Jay why.
  zpost --data-urlencode "type=direct" --data-urlencode "to=[1211974]" \
    --data-urlencode "content=I posted \`@all\` in #alerts > host-disk-guardrail because the server is almost out of disk space:  $2"
}
for entry in $EXTRA; do
  IFS=: read -r m t p a <<< "$entry"
  key=$(printf '%s' "$m" | tr -c 'a-zA-Z0-9' '_')
  if [ "$t" -eq 2 ] && cooldown_ok "crit.$key" 1800; then alert "$m DISK CRITICAL" "$m is ${p}% used with only ${a} GB free.  Writes there fail once it is full.$(growth_text "$m")" all; mark_alerted "crit.$key"; fi
  if [ "$t" -eq 1 ] && cooldown_ok "warn.$key" 21600; then alert "$m disk at ${p}%" "$m is ${p}% used with ${a} GB free.  Warning threshold is 80%.$(growth_text "$m")" mild; mark_alerted "warn.$key"; fi
done
stage_mb() { [ -d "$1" ] && du -sm "$1" 2>/dev/null | cut -f1 || echo 0; }
UM_MB=$(stage_mb /var/lib/docker/volumes/yagelvqux9e8l1kztif7bf2o-usage-data/_data/.prod.db-litestream)
ST_MB=$(stage_mb /var/lib/docker/volumes/d83b1aykr03uwr32yhgzaiay-prod-app-data/_data/.app.db-litestream)
CT_MB=$(stage_mb /data/congress-trade/.db.sqlite-litestream)
if [ "$TIER" -eq 2 ] && cooldown_ok rootcrit 1800; then alert "ROOT DISK CRITICAL" "Root filesystem is ${ROOT_PCT}% used with only ${ROOT_AVAIL_GB} GB free.  At the Oct 29 growth rate this fills in hours, not days.$(growth_text root)" all; mark_alerted rootcrit; fi
if [ "$TIER" -eq 1 ] && cooldown_ok root80 21600; then alert "root disk at ${ROOT_PCT}%" "Root filesystem is ${ROOT_PCT}% used with ${ROOT_AVAIL_GB} GB free.  Warning threshold is 80%.$(growth_text root)" mild; mark_alerted root80; fi
for pair in "UM $UM_MB" "ST $ST_MB" "CT $CT_MB"; do
  set -- $pair; name=$1; mb=${2:-0}
  if [ "$mb" -gt 10240 ] && cooldown_ok "stage.$name" 21600; then alert "Litestream staging ballooning ($name)" "$name local Litestream staging is $((mb/1024)) GB (threshold 10 GB).  Replication is likely blocked; un-replicated LTX cannot be pruned." mild; mark_alerted "stage.$name"; fi
done
for pair in "UM yagelvqux9e8l1kztif7bf2o" "ST d83b1aykr03uwr32yhgzaiay" "CT c11c5hdhuczureb6w2pg20p0"; do
  set -- $pair; name=$1; pat=$2
  c=$(docker ps --format '{{.Names}}' 2>/dev/null | grep "$pat" | head -1)
  [ -n "$c" ] || continue
  n=$(docker logs --since 15m "$c" 2>&1 | grep -cE "storage cap exceeded|no space left on device" || true); n=${n:-0}
  if [ "$n" -gt 0 ] && cooldown_ok "repl.$name" 21600; then alert "replication errors ($name)" "$name logged $n 'storage cap exceeded / no space left' errors in the last 15 minutes.  Backup replication is blocked." mild; mark_alerted "repl.$name"; fi
done
printf '{\n  "generated_at": "%s",\n  "root_pct": %s,\n  "root_avail_gb": %s,\n  "tier": %s,\n  "full_check": true,\n  "stage_um_mb": %s,\n  "stage_st_mb": %s,\n  "stage_ct_mb": %s\n}\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$ROOT_PCT" "$ROOT_AVAIL_GB" "$TIER" "${UM_MB:-0}" "${ST_MB:-0}" "${CT_MB:-0}" > /root/fleet-disk-guardrail-status.json
# The slow set (home, containerd, /opt, /usr, the fleet volume's apps) takes about a minute, so it runs in the background under its own lock, at most once per GROWTH_SLOW_EVERY.
LAST_SLOW=$(ls -1 "$GROWTH_DIR"/*.slow.tsv 2>/dev/null | sort | tail -1 | sed 's/.*\///;s/\..*//'); LAST_SLOW=${LAST_SLOW:-0}
if [ $((NOW-LAST_SLOW)) -ge "$GROWTH_SLOW_EVERY" ]; then
  ( flock -n 8 || exit 0; growth_snapshot slow ) 8>"$STATE/growth-slow.lock" >/dev/null 2>&1 &
fi
