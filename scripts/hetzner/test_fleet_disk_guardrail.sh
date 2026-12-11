#!/usr/bin/env bash
# Offline test for the growth attribution in fleet-disk-guardrail.sh (OPS-1155).  Needs bash, awk, find, du.  No root.
set -u
HERE=$(cd "$(dirname "$0")" && pwd); SCRIPT="$HERE/fleet-disk-guardrail.sh"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export FLEET_SERVER_VOLUME=/srv/testvol GUARDRAIL_STATE="$T/state" GUARDRAIL_ZRC="$T/none" GUARDRAIL_GROWTH_DIR="$T/growth"
mkdir -p "$GUARDRAIL_GROWTH_DIR"
fail=0; ok() { [ "$1" = 0 ] && echo "ok   $2" || { echo "FAIL $2"; fail=1; }; }
now=$(date +%s)
# Two hours ago: root used 200000 MB, /var/lib/docker/volumes/a 30000, b 20000.  Now: used 207000, a 30100, b 26000, plus a fleet-volume dir.
printf '#used\t/\t200000\n#used\t/srv/testvol\t100000\n/var/lib/docker/volumes/a\t30000\n/var/lib/docker/volumes/b\t20000\n/srv/testvol/backups/x\t5000\n' > "$GUARDRAIL_GROWTH_DIR/$((now-7200)).fast.tsv"
printf '/home/jay\t30000\n/var/lib/containerd\t40000\n' > "$GUARDRAIL_GROWTH_DIR/$((now-7000)).slow.tsv"
printf '#used\t/\t207000\n#used\t/srv/testvol\t100100\n/var/lib/docker/volumes/a\t30100\n/var/lib/docker/volumes/b\t26000\n/srv/testvol/backups/x\t5050\n' > "$GUARDRAIL_GROWTH_DIR/$((now-60)).fast.tsv"
printf '/home/jay\t30900\n/var/lib/containerd\t47000\n' > "$GUARDRAIL_GROWTH_DIR/$((now-30)).slow.tsv"
out=$(bash "$SCRIPT" --growth root); echo "$out"
echo "$out" | grep -q 'Used 202 GB, +6.8 GB in the last 2.0h' ; ok $? "root line names total used and the delta over the window"
echo "$out" | grep -q 'volumes/b +5.9 GB' ; ok $? "names the volume that grew 5.9 GB"
echo "$out" | grep -q 'containerd +6.8 GB' ; ok $? "names a slow-set directory"
echo "$out" | grep -q 'volumes/a' ; [ $? = 1 ]; ok $? "leaves out a directory below the 512 MB minimum"
echo "$out" | grep -q 'testvol' ; [ $? = 1 ]; ok $? "root report leaves out fleet-volume paths"
out2=$(bash "$SCRIPT" --growth volume); echo "$out2"
echo "$out2" | grep -q 'no watched directory grew' ; ok $? "fleet volume report says nothing grew past the minimum"
# a directory that is missing from the newest fast snapshot (deleted, or its du timed out) is not reported
printf '#used\t/\t207100\n/var/lib/docker/volumes/a\t30100\n' > "$GUARDRAIL_GROWTH_DIR/$((now-10)).fast.tsv"
out3=$(bash "$SCRIPT" --growth root); echo "$out3"
echo "$out3" | grep -q 'volumes/b' ; [ $? = 1 ]; ok $? "a directory absent from the newest snapshot is dropped"
rm -f "$GUARDRAIL_GROWTH_DIR/$((now-10)).fast.tsv"
# a live snapshot of a fake tree: sizes appear and the file lands in the growth dir
mkdir -p "$T/tree/one" "$T/tree/two"; head -c 3000000 /dev/zero > "$T/tree/one/f"
GUARDRAIL_FAST_DIRS="$T/tree" GUARDRAIL_USED_MOUNTS="/" bash "$SCRIPT" --snapshot
ls "$GUARDRAIL_GROWTH_DIR"/*.fast.tsv | wc -l | grep -q 3 ; ok $? "snapshot writes a new fast file"
grep -q "$T/tree/one" "$(ls -1 "$GUARDRAIL_GROWTH_DIR"/*.fast.tsv | sort | tail -1)" ; ok $? "snapshot lists the child directory with its size"
# The critical tier (owner ruling, Dec 10 2026):  a nearly full disk tags both Housekeepers and Jay with CRITICAL in the
# title, never @**all**, and sends no direct message.  df, curl, docker and mountpoint are stubbed on PATH;  curl records
# the fields it was given instead of posting, and the zuliprc holds placeholders only.
C="$T/crit"; mkdir -p "$C/bin" "$C/state" "$C/growth" "$C/tree"
printf '#!/bin/sh\ncase "$*" in *pcent*) printf "Use%%%%\\n 95%%%%\\n" ;; *) printf "Avail\\n 5G\\n" ;; esac\n' > "$C/bin/df"
printf '#!/bin/sh\nfor a in "$@"; do printf "%%s\\n" "$a"; done >> "%s/curl.log"\n' "$C" > "$C/bin/curl"
printf '#!/bin/sh\nexit 0\n' > "$C/bin/docker"
printf '#!/bin/sh\nexit 1\n' > "$C/bin/mountpoint"
chmod +x "$C/bin/"*
printf 'email=placeholder@example.invalid\nkey=placeholder\nsite=https://zulip.example.invalid\n' > "$C/zrc"
PATH="$C/bin:$PATH" GUARDRAIL_STATE="$C/state" GUARDRAIL_ZRC="$C/zrc" GUARDRAIL_GROWTH_DIR="$C/growth" \
  GUARDRAIL_FAST_DIRS="$C/tree" GUARDRAIL_SLOW_DIRS="$C/tree" GUARDRAIL_USED_MOUNTS="/" GUARDRAIL_GROWTH_SLOW_EVERY=99999999999 \
  GUARDRAIL_STATUS_FILE="$C/status.json" GUARDRAIL_FORCE=1 bash "$SCRIPT" >/dev/null 2>&1
[ -f "$C/curl.log" ] ; ok $? "critical tier posts an alert"
grep -q 'ROOT DISK CRITICAL' "$C/curl.log" ; ok $? "critical alert carries CRITICAL in the title"
grep -q 'type=stream' "$C/curl.log" ; ok $? "critical alert is a stream post"
grep -q 'type=direct' "$C/curl.log" ; [ $? = 1 ]; ok $? "critical tier sends no direct message"
grep -qF '@**all**' "$C/curl.log" ; [ $? = 1 ]; ok $? "critical tier never tags @**all**"
grep -qF '@**BF-Housekeeper|1216054**' "$C/curl.log" ; ok $? "critical tier tags BF-Housekeeper"
grep -qF '@**GB-Housekeeper|1215533**' "$C/curl.log" ; ok $? "critical tier tags GB-Housekeeper"
grep -qF '@**Jay Wedgeworth|1211974**' "$C/curl.log" ; ok $? "critical tier tags Jay"
grep -q '"tier": 2' "$C/status.json" ; ok $? "status goes to the overridden file at tier 2"
exit $fail
