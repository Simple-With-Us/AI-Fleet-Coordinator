#!/usr/bin/env bash
# Offline tests for what fleet-extra-autoprune.sh may delete (HH-295).  Temp folders and a fake df only.
#   bash scripts/test-fleet-extra-autoprune.sh
set -euo pipefail
[ "$(uname -s)" = Linux ] || { echo "skip: fleet-extra-autoprune.sh runs only on the Linux host"; exit 0; }
SCRIPT="${AUTOPRUNE_SCRIPT:-$(cd "$(dirname "$0")/.." && pwd)/scripts/hetzner/fleet-extra-autoprune.sh}"
bash -n "$SCRIPT"
# These steer run() below.  One set in the caller's shell could point the script at real files.
unset STAMPS VOLUME ROOTS BACKUPS SNAPLOGS ZRC FAKE_PCT FAKE_USED FAKE_HTTP FAKE_UNMOUNTED
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/bin"
cat > "$work/bin/df" <<'EOF'
#!/usr/bin/env bash
case "$*" in *pcent*) printf 'Use%%\n %s%%\n' "${FAKE_PCT:-85}" ;; *) printf 'Used\n%s\n' "${FAKE_USED:-1000000}" ;; esac
EOF
# curl never leaves this machine:  it records its arguments and stdin, and answers what the test says.
cat > "$work/bin/curl" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$@" > "$CURL_SEEN.args"; cat > "$CURL_SEEN.stdin"; printf '%s' "${FAKE_HTTP:-200}"
EOF
# The temp volume is a plain folder, so this says "mounted" for any folder unless the test says otherwise.
cat > "$work/bin/mountpoint" <<'EOF'
#!/usr/bin/env bash
[ -z "${FAKE_UNMOUNTED:-}" ] && [ -d "${!#}" ]
EOF
chmod +x "$work/bin/df" "$work/bin/curl" "$work/bin/mountpoint"
fail=0
C=fixture-collection
OTHER=fixture-other
OLD=$C-20261224T042001Z NEW=$C-20261225T042001Z NEXT=$C-20261225T162001Z

fresh() { rm -rf "$work/m"; mkdir -p "$work/m/qdrant/$C" "$work/m/qdrant/$OTHER" "$work/m/fixture-app" "$work/m/logs"; }
snap() { echo data > "$work/m/qdrant/$C/$1.snapshot"; }
HASH=$(printf '%064d' 7)
sum() { echo "$HASH  /data/backups/qdrant/$C/${2:-$1}.snapshot" > "$work/m/qdrant/$C/$1.snapshot.sha256"; }
offbox() { echo "[qdrant-snapshot] OK ${2:-$C} off-box copy set=${1##*-} (10:20pm CST, -06:00) at 20261225T043422Z (10:34pm CST, -06:00)" >> "$work/m/logs/qdrant-${1##*-}.log"; }
run() {
  env -u FLEET_SERVER_VOLUME PATH="$work/bin:$PATH" AUTOPRUNE_MOUNT="${VOLUME-$work/m}" AUTOPRUNE_ROOTS="${ROOTS:-$work/none}" CURL_SEEN="$work/curl" AUTOPRUNE_BACKUPS="${BACKUPS:-$work/m}" AUTOPRUNE_DUMPS="fixture-app/fixture-db fixture-app/fixture-db-vol" AUTOPRUNE_SNAPLOGS="${SNAPLOGS:-$work/m/logs}" \
    AUTOPRUNE_STATE="$work/m/state" AUTOPRUNE_STAMPS="${STAMPS:-$work/m/stamps}" AUTOPRUNE_LOG="$work/m/prune.log" AUTOPRUNE_ZRC="${ZRC:-$work/none}" AUTOPRUNE_LOCK="$work/lock" bash "$SCRIPT"
}
left() {  # what is left in the collection folder, against what should be
  local got; got=$(cd "$work/m/${2:-qdrant/$C}" && LC_ALL=C ls -1 | tr '\n' ' ')
  if [ "$got" = "$1" ]; then echo "ok   $3"; else echo "FAIL $3: left '$got' want '$1'"; fail=1; fi
}
O="$OLD.snapshot $OLD.snapshot.sha256 " N="$NEW.snapshot $NEW.snapshot.sha256 "

fresh; snap $OLD; sum $OLD; offbox $OLD; snap $NEW; run
left "$O$NEW.snapshot " "" "a new snapshot with no checksum keeps the old one"
fresh; snap $OLD; sum $OLD; offbox $OLD; snap $NEW; : > "$work/m/qdrant/$C/$NEW.snapshot.sha256"; offbox $NEW; run
left "$O$N" "" "a checksum still being written keeps the old one"
fresh; snap $OLD; sum $OLD; offbox $OLD; snap $NEW; offbox $NEW; echo "sha256sum: read error" > "$work/m/qdrant/$C/$NEW.snapshot.sha256"; run
left "$O$N" "" "a checksum file with no hash in it keeps the old one"
echo "${HASH:1}  /data/backups/qdrant/$C/$NEW.snapshot" > "$work/m/qdrant/$C/$NEW.snapshot.sha256"; run
left "$O$N" "" "a hash that is too short keeps the old one"
sum $NEW $OLD; run
left "$O$N" "" "another file's hash proves nothing"
echo "$HASH  /data/backups/qdrant/$C/$NEW.snapshot.partial" > "$work/m/qdrant/$C/$NEW.snapshot.sha256"; run
left "$O$N" "" "a hash for a longer name that starts the same proves nothing"
echo "$HASH  /data/backups/qdrant/$C/old-$NEW.snapshot" > "$work/m/qdrant/$C/$NEW.snapshot.sha256"; run
left "$O$N" "" "a hash for a longer name that ends the same proves nothing"
printf '%s  /data/%s.snapshot' "$HASH" "$NEW" > "$work/m/qdrant/$C/$NEW.snapshot.sha256"; run
left "$O$N" "" "a checksum line that was cut off proves nothing"
fresh; snap $OLD; sum $OLD; offbox $OLD; snap $NEW; sum $NEW; run
left "$O$N" "" "no off-box copy yet keeps the old one"
echo "[qdrant-snapshot] FAIL $C off-box copy set=${NEW##*-} (10:20pm CST, -06:00) at x" >> "$work/m/logs/qdrant-${NEW##*-}.log"; run
left "$O$N" "" "a failed off-box copy keeps the old one"
offbox $NEW $OTHER; run
left "$O$N" "" "another collection's off-box copy proves nothing"
offbox $NEW; run
left "$N" "" "checksum and off-box copy: the old one goes, with its checksum"
fresh; snap $OLD; sum $OLD; snap $NEW; sum $NEW; SNAPLOGS="$work/gone" run
left "$O$N" "" "an unreadable snapshot log keeps both"
grep -q "kept all 2 $C snapshots" "$work/m/prune.log" || { echo "FAIL it does not log why it kept them"; fail=1; }
fresh; for s in $OLD $NEW $NEXT; do snap $s; sum $s; done; offbox $OLD; offbox $NEW; run
left "$N$NEXT.snapshot $NEXT.snapshot.sha256 " "" "an unproven newest keeps itself and the newest proven one only"
fresh; snap $OLD; sum $OLD; snap $NEW; sum $NEW; offbox $NEW; FAKE_PCT=50 run
left "$O$N" "" "nothing is deleted below the trigger"

A=fixture-app
D1=fixture-db-20261224T013001Z D2=fixture-db-20261225T013001Z D3=fixture-db-20261225T133001Z V2=fixture-db-vol-20261225T013001Z
dump() { for d in "$@"; do echo db > "$work/m/$A/$d.db"; echo x > "$work/m/$A/$d.db.sha256"; done; }
both() { for d in "$@"; do printf '%s.db %s.db.sha256 ' "$d" "$d"; done; }
fresh; dump $D1 $D2; : > "$work/m/$A/$D2.db.sha256"; run
left "$(both $D1 $D2)" $A "a database dump still being checksummed keeps the older one"
dump $D2; run
left "$(both $D2)" $A "a finished database dump replaces the older one"
fresh; dump $D1 $D3 $V2; run
left "$(both $D3 $V2)" $A "two databases in one folder each keep their own newest"
fresh; dump $D1 $D2 $D2.old fixture-db-by-eye fixture-db-by-hand; run
left "$(both $D2 $D2.old fixture-db-by-eye fixture-db-by-hand)" $A "dumps named by hand are neither deleted nor taken for the newest"
fresh; dump handmade-20261224T013001Z handmade-20261225T013001Z; run
left "$(both handmade-20261224T013001Z handmade-20261225T013001Z)" $A "dumps of a database the job does not make stay"
for bad in 99999999T999999Z 20260230T013001Z 20261225T250000Z 29991225T013001Z; do
  fresh; dump $D1 $D2 fixture-db-$bad; run
  left "$( (both $D2 fixture-db-$bad) | tr ' ' '\n' | LC_ALL=C sort | sed '/^$/d' | tr '\n' ' ')" $A "a dump stamped $bad is not taken for the newest"
  fresh; snap $OLD; sum $OLD; offbox $OLD; snap $NEW; sum $NEW; offbox $NEW; snap $C-$bad; sum $C-$bad; offbox $C-$bad; run
  left "$(printf '%s\n' $N $C-$bad.snapshot $C-$bad.snapshot.sha256 | LC_ALL=C sort | tr '\n' ' ')" "" "a snapshot stamped $bad is not taken for the newest"
done
fresh; dump $D1 $D2; echo z > "$work/m/$A/$D1.db.zst"; run
left "$D1.db.sha256 $D1.db.zst $(both $D2)" $A "a compressed copy keeps the hash it is checked against"
fresh; dump $D1 $D2; echo z > "$work/m/$A/$D1.db.zst.partial"; run
left "$(both $D1)$D1.db.zst.partial $(both $D2)" $A "a dump still being compressed stays"
fresh; snap $OLD; sum $OLD; snap $NEW; sum $NEW; offbox $NEW; echo hand > "$work/m/qdrant/$C/$C-1234567890-2026-12-26.snapshot"; echo hand > "$work/m/qdrant/$C/20261201T000000Z.snapshot"; run
left "20261201T000000Z.snapshot $C-1234567890-2026-12-26.snapshot $N" "" "a snapshot named by hand stays"

# What it counts, and when it starts.
fresh; mkdir -p "$work/m/repo/.git/objects/pack"; for f in tmp_old tmp_new; do echo 1234567 > "$work/m/repo/.git/objects/pack/$f"; done
touch -d '2 hours ago' "$work/m/repo/.git/objects/pack/tmp_old"; run
left "tmp_new " repo/.git/objects/pack "only git transfer files over an hour old go"
grep -q '"pruned_bytes":8,' "$work/m/state/status.json" || { echo "FAIL it should count the 8 bytes it deleted, not the volume's change"; fail=1; }
grow() { fresh; snap $OLD; sum $OLD; snap $NEW; sum $NEW; offbox $NEW; mkdir -p "$work/m/state"; echo "$(($(date +%s) - $1)) 0" > "$work/m/state/samples"; FAKE_PCT=50 FAKE_USED=21474836480 run; }
grow 13500; left "$O$N" "" "growth measured over less than 4 hours does not start it"
grow 15000; left "$N" "" "10 GB of growth in 4 hours starts it"
if [ -w /dev/shm ] && [ "$(stat -c %d /dev/shm)" != "$(stat -c %d "$work")" ]; then
  far=$(mktemp -d /dev/shm/autoprune.XXXXXX); fresh; snap $OLD; sum $OLD; snap $NEW; sum $NEW; offbox $NEW; cp -r "$work/m/qdrant" "$far/"
  BACKUPS="$far" run; got=$(ls "$far/qdrant/$C" | wc -l); rm -rf "$far"
  if [ "$got" -eq 4 ] && grep -q "left the backups alone" "$work/m/prune.log"; then echo "ok   backups on another disk are left alone"; else echo "FAIL backups on another disk: $got files left"; fail=1; fi
fi

# The alert:  the key stays out of curl's arguments, and a failure is logged.
printf '[api]\nemail=bot@example.invalid\nkey=not-a-real-key\nsite=https://chat.example.invalid\n' > "$work/zrc"
fresh; ZRC="$work/zrc" run
if grep -q 'not-a-real-key' "$work/curl.stdin" && ! grep -q 'not-a-real-key' "$work/curl.args" && grep -qx 'https://chat.example.invalid/api/v1/messages' "$work/curl.args"; then echo "ok   the key is not in curl's arguments"; else echo "FAIL the key must reach curl on stdin only"; fail=1; fi
if grep -q "alert not posted" "$work/m/prune.log"; then echo "FAIL a posted alert was logged as failed"; fail=1; fi
# The alert says whether anything was deleted (HH-296).
fresh; ZRC="$work/zrc" run
if grep -q 'found nothing it is allowed to delete' "$work/curl.args"; then echo "ok   an empty run says it found nothing to delete"; else echo "FAIL an empty run must not claim a prune"; fail=1; fi
fresh; snap $OLD; sum $OLD; snap $NEW; sum $NEW; offbox $NEW; ZRC="$work/zrc" run
if grep -q 'It deleted 0 MB' "$work/curl.args"; then echo "ok   a run that deleted says so"; else echo "FAIL a run that deleted does not say so"; fail=1; fi
fresh; ZRC="$work/zrc" FAKE_HTTP=500 run
if grep -q "alert not posted: HTTP 500" "$work/m/prune.log"; then echo "ok   a refused alert is logged"; else echo "FAIL a refused alert is not logged"; fail=1; fi
fresh; run
if grep -q "alert not posted: no credential file" "$work/m/prune.log"; then echo "ok   a missing credential file is logged"; else echo "FAIL a missing credential file is not logged"; fail=1; fi

fresh; rm -f "$work/curl.args"; STAMPS="$work/zrc/no" ZRC="$work/zrc" run
if [ -e "$work/curl.args" ] && grep -q "so it may repeat" "$work/m/prune.log"; then echo "ok   an alert still goes out when its time cannot be written down"; else echo "FAIL no alert when its time cannot be written down"; fail=1; fi

# Where the volume is:  the host's own settings say, and with no answer nothing is deleted.
fresh; snap $OLD; sum $OLD; snap $NEW; sum $NEW; offbox $NEW
if VOLUME="" run; then echo "FAIL no volume should stop it"; fail=1; fi
left "$O$N" "" "no volume named anywhere deletes nothing"
grep -q "stopped: no volume" "$work/m/prune.log" || { echo "FAIL it does not log that it stopped"; fail=1; }
grep -q '"stopped":"no volume"' "$work/m/state/status.json" || { echo "FAIL its status file does not say it stopped"; fail=1; }
rm -rf "$work/m/stamps" "$work/curl.args"; VOLUME="" ZRC="$work/zrc" run || true
if grep -q "auto-prune has stopped" "$work/curl.args"; then echo "ok   a missing volume posts an alert"; else echo "FAIL a missing volume posts no alert"; fail=1; fi
rm -f "$work/curl.args"; VOLUME="" ZRC="$work/zrc" run || true
if [ -e "$work/curl.args" ]; then echo "FAIL the stopped alert repeats every run"; fail=1; else echo "ok   the stopped alert does not repeat every run"; fi
if FAKE_UNMOUNTED=1 run; then echo "FAIL an unmounted volume should stop it"; fail=1; fi
left "$O$N" "" "an empty folder where the volume should be deletes nothing"
echo "export FLEET_SERVER_VOLUME=$work/not-there" > "$work/roots.sh"
if VOLUME="" ROOTS="$work/roots.sh" run; then echo "FAIL a missing volume should stop it"; fail=1; fi
left "$O$N" "" "a volume that is not there deletes nothing"
echo "export FLEET_SERVER_VOLUME=$work/m" > "$work/roots.sh"; VOLUME="" ROOTS="$work/roots.sh" run
left "$N" "" "the volume is read from the host's settings"

# Rule 4:  the server copy goes only when the off-box store really holds it.  rclone never leaves this machine.
cat > "$work/bin/rclone" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  lsf) f="${!#}"; inc=""; while [ $# -gt 0 ]; do [ "$1" = --include ] && inc="${2#/}"; shift; done
    [ -f "$f$inc" ] || exit 0
    sum=""; [ -n "${FAKE_NO_HASH:-}" ] || { sum=$(sha1sum < "$f$inc"); sum=${sum%% *}; }
    echo "$(stat -c %s "$f$inc") $sum" ;;
  cat) cat "$2" ;;
  *) exit 1 ;;
esac
EOF
chmod +x "$work/bin/rclone"
done_line() { echo "[qdrant-snapshot] done ${1##*-} (10:20pm CST, -06:00) finished x fail=0" >> "$work/m/logs/qdrant-${1##*-}.log"; }
held() { fresh; rm -rf "$work/remote"; mkdir -p "$work/remote"; snap $NEW; sum $NEW; offbox $NEW; done_line $NEW; cp "$work/m/qdrant/$C/$NEW".* "$work/remote/"; }
r4() { AUTOPRUNE_OFFSITE="$C=$work/remote" run; }
held; r4; left "$NEW.snapshot.sha256 " "" "at 80% a snapshot the off-box store holds leaves the server, its checksum stays"
held; FAKE_PCT=79 r4; left "$N" "" "below 80% the server copy stays"
held; rm "$work/remote/$NEW.snapshot"; r4; left "$N" "" "missing off-box keeps it"
held; echo short > "$work/remote/$NEW.snapshot"; echo more >> "$work/remote/$NEW.snapshot"; r4; left "$N" "" "a different size off-box keeps it"
held; echo DATA > "$work/remote/$NEW.snapshot"; r4; left "$N" "" "the same size with other contents off-box keeps it"
held; echo DATA > "$work/remote/$NEW.snapshot"; r4; cp "$work/m/qdrant/$C/$NEW.snapshot" "$work/remote/"; r4; left "$NEW.snapshot.sha256 " "" "a refusal is forgotten once the off-box copy is right"
held; echo DATA > "$work/remote/$NEW.snapshot"; r4; echo DaTa > "$work/m/qdrant/$C/$NEW.snapshot"; r4; left "$N" "" "server bytes that changed after a refusal keep it"
held; FAKE_NO_HASH=1 r4; left "$N" "" "no recorded hash off-box keeps it"
held; echo other > "$work/remote/$NEW.snapshot.sha256"; r4; left "$N" "" "a different checksum off-box keeps it"
held; sed -i '/ done /d' "$work/m/logs/qdrant-${NEW##*-}.log"; r4; left "$N" "" "a backup run still going keeps it"
held; snap $NEXT; r4; left "$N$NEXT.snapshot " "" "a newer unproven snapshot keeps both"
held; run; left "$N" "" "a collection that is not listed keeps its server copy"
held; snap $OLD; sum $OLD; rm "$work/m/qdrant/$C/$OLD.snapshot"; r4; left "$NEW.snapshot.sha256 " "" "only the newest checksum file stays"
held; AUTOPRUNE_OFFSITE="$C=$work/remote" ZRC="$work/zrc" STAMPS="$work/m/stamps" run
if grep -q 'a restore means downloading it first' "$work/curl.args"; then echo "ok   the alert says the server copy went"; else echo "FAIL the alert does not say the server copy went"; fail=1; fi

[ "$fail" -eq 0 ] && echo "all passed"
exit "$fail"
