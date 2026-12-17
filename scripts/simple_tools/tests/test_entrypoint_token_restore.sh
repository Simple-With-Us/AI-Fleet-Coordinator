#!/bin/sh
# Runs the scoped-token restore block of server/entrypoint.sh against a temp HOME and state dir.
# Run:  sh scripts/simple_tools/tests/test_entrypoint_token_restore.sh
# Covers: all four tokens seeded (files 0600, directories 0700), partial seeding (one stderr line
# per missing token, exit 0), symlink source (refused), a second run (idempotent), rotation (a new
# source value replaces the installed file), a source over 64KB (refused) and an unreadable source
# (refused with one line, no wc error).
set -u
root=$(cd "$(dirname "$0")/../../.." && pwd)
entry="$root/scripts/simple_tools/server/entrypoint.sh"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fails=0
fail() { echo "FAIL: $1" >&2; fails=$((fails + 1)); }

TOKENS="notes-operator-ro.token zulip-ro.token wake-ro.token zulip-operator-ro.token"

# The block runs from its first comment line to the line before the final exec.
sed -n '/^# Restore the scoped service tokens/,/^exec /p' "$entry" | sed '$d' > "$work/block.sh"
[ -s "$work/block.sh" ] || { echo "FAIL: restore block not found in entrypoint.sh" >&2; exit 1; }

mode() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }

# run NAME: runs the block under `set -eu` with a fresh HOME unless HOME already exists.
run() {
    HOME="$work/$1/home" SIMPLE_TOOLS_STATE_DIR="$work/$1/state" \
        sh -c 'set -eu; umask 077; . "$1"' sh "$work/block.sh" >"$work/$1/out" 2>"$work/$1/err"
    echo $? > "$work/$1/rc"
}
setup() { mkdir -p "$work/$1/home" "$work/$1/state/token-store"; }
seed_all() { for t in $TOKENS; do printf 's3cret-%s' "$t" > "$work/$1/state/token-store/$t"; done; }

# 1. seeded: all four installed, strict modes, no stderr
setup seeded
seed_all seeded
run seeded
[ "$(cat "$work/seeded/rc")" = 0 ] || fail "seeded: exit not 0"
for t in $TOKENS; do
    tok="$work/seeded/home/.config/infisical/tokens/$t"
    [ "$(cat "$tok" 2>/dev/null)" = "s3cret-$t" ] || fail "seeded: $t not installed"
    [ "$(mode "$tok")" = 600 ] || fail "seeded: $t mode $(mode "$tok"), want 600"
done
for d in "$work/seeded/home/.config" "$work/seeded/home/.config/infisical" "$work/seeded/home/.config/infisical/tokens"; do
    [ "$(mode "$d")" = 700 ] || fail "seeded: $d mode $(mode "$d"), want 700"
done
[ ! -s "$work/seeded/err" ] || fail "seeded: unexpected stderr"
[ ! -e "$work/seeded/home/.config/infisical/tokens/.zulip-ro.token.tmp" ] || fail "seeded: temp file left behind"

# 2. idempotent second run
tok="$work/seeded/home/.config/infisical/tokens/zulip-ro.token"
cp "$tok" "$work/first.copy"
run seeded
[ "$(cat "$work/seeded/rc")" = 0 ] || fail "second run: exit not 0"
cmp -s "$tok" "$work/first.copy" || fail "second run: token changed"
[ "$(mode "$tok")" = 600 ] || fail "second run: file mode changed"
[ ! -s "$work/seeded/err" ] || fail "second run: unexpected stderr"

# 2b. a rotated token replaces the old one on the next start
printf 'rotated' > "$work/seeded/state/token-store/zulip-ro.token"
run seeded
[ "$(cat "$tok")" = rotated ] || fail "rotation: new token not installed"
[ "$(cat "$work/seeded/home/.config/infisical/tokens/wake-ro.token")" = 's3cret-wake-ro.token' ] || fail "rotation: untouched token changed"

# 3. nothing seeded: one stderr line per token, exit 0, nothing installed
setup missing
run missing
[ "$(cat "$work/missing/rc")" = 0 ] || fail "missing: exit not 0"
[ "$(wc -l < "$work/missing/err" | tr -d ' ')" = 4 ] || fail "missing: want exactly four stderr lines, got $(wc -l < "$work/missing/err")"
grep -q 'no usable' "$work/missing/err" || fail "missing: stderr text"
[ ! -e "$work/missing/home/.config/infisical/tokens/zulip-ro.token" ] || fail "missing: token installed"

# 3b. partial seeding: only the missing tokens are reported
setup partial
printf 's3cret-notes' > "$work/partial/state/token-store/notes-operator-ro.token"
run partial
[ "$(cat "$work/partial/rc")" = 0 ] || fail "partial: exit not 0"
[ "$(wc -l < "$work/partial/err" | tr -d ' ')" = 3 ] || fail "partial: want exactly three stderr lines, got $(wc -l < "$work/partial/err")"
grep -c 'no usable' "$work/partial/err" | grep -q '^3$' || fail "partial: stderr text"
[ "$(cat "$work/partial/home/.config/infisical/tokens/notes-operator-ro.token")" = 's3cret-notes' ] || fail "partial: seeded token not installed"
[ ! -e "$work/partial/home/.config/infisical/tokens/zulip-ro.token" ] || fail "partial: unseeded token installed"

# 4. symlink source refused, other tokens still install
setup link
seed_all link
printf 'target' > "$work/link/real.token"
rm "$work/link/state/token-store/notes-operator-ro.token"
ln -s "$work/link/real.token" "$work/link/state/token-store/notes-operator-ro.token"
run link
[ "$(cat "$work/link/rc")" = 0 ] || fail "symlink: exit not 0"
[ "$(wc -l < "$work/link/err" | tr -d ' ')" = 1 ] || fail "symlink: want exactly one stderr line, got $(wc -l < "$work/link/err")"
[ ! -e "$work/link/home/.config/infisical/tokens/notes-operator-ro.token" ] || fail "symlink: token installed"
[ -e "$work/link/home/.config/infisical/tokens/zulip-ro.token" ] || fail "symlink: other tokens not installed"

# 5. oversized source refused
setup big
seed_all big
head -c 65537 /dev/zero | tr '\0' 'a' > "$work/big/state/token-store/zulip-operator-ro.token"
run big
[ "$(cat "$work/big/rc")" = 0 ] || fail "oversized: exit not 0"
[ "$(wc -l < "$work/big/err" | tr -d ' ')" = 1 ] || fail "oversized: want exactly one stderr line, got $(wc -l < "$work/big/err")"
[ ! -e "$work/big/home/.config/infisical/tokens/zulip-operator-ro.token" ] || fail "oversized: token installed"
[ -e "$work/big/home/.config/infisical/tokens/wake-ro.token" ] || fail "oversized: other tokens not installed"

# 5b. unreadable source refused with one line (skipped as root, which reads anything)
setup unread
printf 'x' > "$work/unread/state/token-store/notes-operator-ro.token"
chmod 000 "$work/unread/state/token-store/notes-operator-ro.token"
if [ ! -r "$work/unread/state/token-store/notes-operator-ro.token" ]; then
    run unread
    [ "$(cat "$work/unread/rc")" = 0 ] || fail "unreadable: exit not 0"
    [ "$(wc -l < "$work/unread/err" | tr -d ' ')" = 4 ] || fail "unreadable: want exactly four stderr lines, got: $(cat "$work/unread/err")"
    grep -q 'no usable' "$work/unread/err" || fail "unreadable: stderr text"
    [ ! -e "$work/unread/home/.config/infisical/tokens/notes-operator-ro.token" ] || fail "unreadable: token installed"
else
    echo "skip: unreadable case (running as a user that reads mode 000 files)"
fi

# 6. pre-existing loose directories are tightened
setup loose
mkdir -p "$work/loose/home/.config/infisical/tokens"
chmod 755 "$work/loose/home/.config" "$work/loose/home/.config/infisical" "$work/loose/home/.config/infisical/tokens"
seed_all loose
run loose
for d in "$work/loose/home/.config" "$work/loose/home/.config/infisical" "$work/loose/home/.config/infisical/tokens"; do
    [ "$(mode "$d")" = 700 ] || fail "loose: $d mode $(mode "$d"), want 700"
done

if [ "$fails" -eq 0 ]; then echo "ok: entrypoint token restore"; else echo "$fails failure(s)" >&2; exit 1; fi
