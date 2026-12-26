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
OLD=$C-20261224T042001Z NEW=$C-20261225T042001Z NEXT=$C-20261226T042001Z

fresh() { rm -rf "$work/m"; mkdir -p "$work/m/qdrant/$C" "$work/m/qdrant/$OTHER" "$work/m/socratic" "$work/m/logs"; }
snap() { echo data > "$work/m/qdrant/$C/$1.snapshot"; }
HASH=$(printf '%064d' 7)
sum() { echo "$HASH  /data/backups/qdrant/$C/${2:-$1}.snapshot" > "$work/m/qdrant/$C/$1.snapshot.sha256"; }
offbox() { echo "[qdrant-snapshot] OK ${2:-$C} off-box copy set=${1##*-} (10:20pm CST, -06:00) at 20261225T043422Z (10:34pm CST, -06:00)" >> "$work/m/logs/qdrant-${1##*-}.log"; }
run() {
  env -u FLEET_SERVER_VOLUME PATH="$work/bin:$PATH" AUTOPRUNE_MOUNT="${VOLUME-$work/m}" AUTOPRUNE_ROOTS="${ROOTS:-$work/none}" CURL_SEEN="$work/curl" AUTOPRUNE_BACKUPS="${BACKUPS:-$work/m}" AUTOPRUNE_SNAPLOGS="${SNAPLOGS:-$work/m/logs}" \
    AUTOPRUNE_STATE="$work/m/state" AUTOPRUNE_STAMPS="${STAMPS:-$work/m/stamps}" AUTOPRUNE_LOG="$work/m/prune.log" AUTOPRUNE_ZRC="${ZRC:-$work/none}" AUTOPRUNE_LOCK="$work/lock" bash "$SCRIPT"
}
left() {  # what is left in the collection folder, against what should be
  local got; got=$(cd "$work/m/${2:-qdrant/$C}" && ls -1 | tr '\n' ' ')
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

D1=20261224T013001Z D2=20261225T013001Z D3=20261226T013001Z
dump() { echo db > "$work/m/$1/$2.db"; if [ "${3-hash}" = hash ]; then echo x > "$work/m/$1/$2.db.sha256"; else : > "$work/m/$1/$2.db.sha256"; fi; }
fresh; dump socratic a-$D1; dump socratic a-$D2 empty; run
left "a-$D1.db a-$D1.db.sha256 a-$D2.db a-$D2.db.sha256 " socratic "a database dump still being checksummed keeps the older one"
dump socratic a-$D2; run
left "a-$D2.db a-$D2.db.sha256 " socratic "a finished database dump replaces the older one"
fresh; mkdir -p "$work/m/usage-monitor"; dump usage-monitor um-$D1; dump usage-monitor um-$D3; dump usage-monitor um-vol-$D2; run
left "um-$D3.db um-$D3.db.sha256 um-vol-$D2.db um-vol-$D2.db.sha256 " usage-monitor "two databases in one folder each keep their own newest"
fresh; dump socratic a-$D1; dump socratic a-$D2; dump socratic a-by-eye; dump socratic a-by-hand; dump socratic z-keep; run
left "a-$D2.db a-$D2.db.sha256 a-by-eye.db a-by-eye.db.sha256 a-by-hand.db a-by-hand.db.sha256 z-keep.db z-keep.db.sha256 " socratic "dumps named by hand are neither deleted nor taken for the newest"
fresh; dump socratic a-$D1; echo z > "$work/m/socratic/a-$D1.db.zst"; dump socratic a-$D2; run
left "a-$D1.db.sha256 a-$D1.db.zst a-$D2.db a-$D2.db.sha256 " socratic "a compressed copy keeps the hash it is checked against"
fresh; dump socratic a-$D1; echo z > "$work/m/socratic/a-$D1.db.zst.partial"; dump socratic a-$D2; run
left "a-$D1.db a-$D1.db.sha256 a-$D1.db.zst.partial a-$D2.db a-$D2.db.sha256 " socratic "a dump still being compressed stays"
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

[ "$fail" -eq 0 ] && echo "all passed"
exit "$fail"
