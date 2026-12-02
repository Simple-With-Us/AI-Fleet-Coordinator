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
exit $fail
