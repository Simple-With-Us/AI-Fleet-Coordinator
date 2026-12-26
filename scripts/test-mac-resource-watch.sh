#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
fail() { echo "FAIL $*" >&2; exit 1; }
[ -f "$ROOT/mac-resource-watch.py" ] || fail "missing mac-resource-watch.py"
bash "$ROOT/check-cleaner-sim-safety.sh" || fail "HH-304: no CleanMyMac, no simulator deletes"
[ -f "$ROOT/mac-resource-watch.sh" ] || fail "missing mac-resource-watch.sh"
[ -f "$ROOT/launchd/com.jay.mac-resource-watch.plist" ] || fail "missing plist"
python3 -m py_compile "$ROOT/mac-resource-watch.py" || fail "py_compile"
bash -n "$ROOT/mac-resource-watch.sh" || fail "bash -n wrapper"
if ! grep -q 'BOTFLEET_HOUSEKEEPER_WEBHOOK' "$ROOT/mac-resource-watch.py"; then
  fail "watch must load Housekeeper webhook env"
fi
if ! grep -q 'GROK_BOT_HOUSEKEEPER_WEBHOOK' "$ROOT/mac-resource-watch.py"; then
  fail "watch must optionally load Grok Bot Housekeeper webhook env"
fi
if ! grep -q 'CLEAN_COOLDOWN_SEC' "$ROOT/mac-resource-watch.py"; then
  fail "cleanup must have its own cooldown (Codex #156 P1)"
fi
if ! grep -q 'SWAP_USED_GB' "$ROOT/mac-resource-watch.py"; then
  fail "swap hit must require absolute used GB, not store size"
fi
if ! grep -q 'X-Webhook-Event' "$ROOT/mac-resource-watch.py"; then
  fail "must send X-Webhook-Event for the :8800 receiver"
fi
if ! grep -q -- '--force' "$ROOT/mac-resource-watch.py"; then
  fail "--force is the only cleanup-cooldown bypass"
fi
if grep -nE 'print\(.*(secret|whsec_|TOKEN)' "$ROOT/mac-resource-watch.py"; then
  fail "must not print webhook secrets"
fi
if grep -q 'RESOURCE_ALLOW_RAM_OPTIMIZE' "$ROOT/mac-resource-watch.py"; then
  fail "the RAM optimize switch must stay removed"
fi
if ! grep -q '"run CleanMyMac, in any mode' "$ROOT/mac-resource-watch.py"; then
  fail "the webhook never list must forbid CleanMyMac"
fi
if ! grep -q '"delete a simulator device, runtime or cache"' "$ROOT/mac-resource-watch.py"; then
  fail "the webhook never list must forbid simulator deletes"
fi
# Outside comments, the never list is the only place the watch may name CleanMyMac, so a
# task or playbook line cannot put it back in scope (HH-304).
named=$(grep -i 'cleanmymac' "$ROOT/mac-resource-watch.py" | grep -vE '^[[:space:]]*#|"run CleanMyMac, in any mode' || true)
if [ -n "$named" ]; then
  fail "only the webhook never list may name CleanMyMac: $named"
fi
# The committed scripts must not name a private sibling repository or its
# internal source paths.  A test fixture is committed and indexed, so a
# private project name and the layout of its source tree end up in a public
# index.  The lock protocol only needs to say that an equivalent helper in a
# sibling repository implements the same rules.
#
# The forbidden strings are NOT committed here:  they are read from the
# environment, so this file carries neither the name nor the layout of a real
# private project.  A developer who wants the real check sets
# PRIVATE_REPO_GUARD, PRIVATE_TEST_PY_PATH and PRIVATE_TEST_SWIFT_PATH outside
# the repository; CI sets nothing and gets a synthetic sentinel, which still
# exercises both guards end to end instead of letting them silently pass.
PRIVATE_REPO="${PRIVATE_REPO_GUARD:-Synthetic-Private-Sibling-Repo}"
PRIVATE_PY_PATH="${PRIVATE_TEST_PY_PATH:-synthetic-private-repo/internal/module.py}"
PRIVATE_SWIFT_PATH="${PRIVATE_TEST_SWIFT_PATH:-synthetic-private-repo/internal/Module.swift}"
# The guard definitions are the one place these strings are named, so they are
# left out of the check on the fixtures themselves.
guard_lines() {
  cat "$@" | grep -vE '^[[:space:]]*PRIVATE_(REPO|PY_PATH|SWIFT_PATH)='
}
if grep -nF -e "$PRIVATE_PY_PATH" -e "$PRIVATE_SWIFT_PATH" \
    "$ROOT/mac-auto-cleanup.sh" "$ROOT/mac-resource-watch.py"; then
  fail "the committed housekeeper scripts must not name a private sibling repository's internal source paths"
fi
if grep -nF "$PRIVATE_REPO" "$ROOT/mac-resource-watch.py"; then
  fail "the committed housekeeper scripts must not name a private sibling repository"
fi
if guard_lines "$ROOT/test-mac-auto-cleanup.sh" "$ROOT/test-mac-resource-watch.sh" \
    | grep -nF -e "$PRIVATE_PY_PATH" -e "$PRIVATE_SWIFT_PATH" -e "$PRIVATE_REPO"; then
  fail "the committed housekeeper scripts must not name a private sibling repository"
fi
# A name split across two lines, or written with a space or a hyphen instead
# of run together, defeats a fixed-string grep -- and a committed script must
# not carry it that way either.  Both the haystack and the needle are stripped
# of whitespace, comment markers and the separators a name can be broken on,
# so every spelling and every split is caught without the guard having to name
# either half.
PRIVATE_REPO_SPELLED="$(printf '%s' "$PRIVATE_REPO" | tr -d '[:space:]#_-')"
if tr -d '[:space:]#_-' < "$ROOT/mac-resource-watch.py" | grep -qF "$PRIVATE_REPO_SPELLED"; then
  fail "the committed housekeeper scripts must not name a private sibling repository, split across lines"
fi
if guard_lines "$ROOT/test-mac-auto-cleanup.sh" "$ROOT/test-mac-resource-watch.sh" \
    | tr -d '[:space:]#_-' | grep -qF "$PRIVATE_REPO_SPELLED"; then
  fail "the committed housekeeper scripts must not name a private sibling repository, split across lines"
fi
python3 - "$ROOT/mac-resource-watch.py" <<'PY' || fail "evaluate swap conjunct"
import importlib.util, sys
spec = importlib.util.spec_from_file_location("watch", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
# The samples ride the module's own thresholds, so the conjunct is still tested
# (percent alone does not fire, percent AND absolute used GB does) whatever the
# live defaults are.
sample = {
    "disk_free_gb": 200.0, "disk_used_pct": 20.0,
    "swap_total_gb": 64.0, "swap_used_gb": 1.0, "swap_used_pct": mod.SWAP_USED_PCT + 1.0,
    "load1": 1.0, "load5": 1.0, "load15": 1.0, "at": 0,
}
hits = mod.evaluate(sample, 200.0)
assert not any(h["metric"] == "swap" for h in hits), hits
sample["swap_used_gb"] = mod.SWAP_USED_GB + 1.0
hits = mod.evaluate(sample, 200.0)
assert any(h["metric"] == "swap" for h in hits), hits
print("evaluate ok")
PY
python3 - "$ROOT/mac-resource-watch.py" "$ROOT/mac-auto-cleanup.sh" <<'PY' || fail "housekeeper lock contract"
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("watch", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
auto = Path(sys.argv[2]).read_text(encoding="utf-8")
# The watch and the cleanup script must take the SAME lock, or two schedulers
# reclaim at once.
assert mod.HOUSEKEEPER_LOCK == mod.STATE_DIR / ".housekeeper.lock", mod.HOUSEKEEPER_LOCK
assert ".claude-disk-janitor/.housekeeper.lock" in auto, "mac-auto-cleanup.sh takes another lock"
assert mod.HOUSEKEEPER_LOCK_STALE_SEC == 7200, mod.HOUSEKEEPER_LOCK_STALE_SEC
print("housekeeper lock ok")
PY
python3 - "$ROOT/mac-resource-watch.py" <<'PY' || fail "housekeeper lock behaviour"
import importlib.util, json, os, pathlib, shutil, subprocess, sys, tempfile, time
from pathlib import Path
spec = importlib.util.spec_from_file_location("watch", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.log = lambda msg: None

# The hostname is STUBBED:  a fixture that embeds the runner's real machine
# hostname makes the test depend on the machine it runs on and puts the
# machine's name into the repository.  The original lookup is restored once
# the host-sensitive cases are done.
original_gethostname = mod.socket.gethostname
mod.socket.gethostname = lambda: "test-host"

scratch = Path(tempfile.mkdtemp(prefix="hk-lock-"))
try:
    state = scratch / ".claude-disk-janitor"
    lock = state / ".housekeeper.lock"
    mod.STATE_DIR = state
    mod.HOUSEKEEPER_LOCK = lock
    mod._HOUSEKEEPER_LOCK_INODE = None

    def start_token(pid):
        """The start time of a pid, read the way the protocol reads it.

        The test reads it ITSELF rather than asking the module, so the
        record it builds pins the format the protocol publishes:  a change
        to the implementation's own reading would show up here as a
        mismatch instead of quietly changing both sides at once.
        """
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"}
        try:
            result = subprocess.run(
                ["ps", "-o", "lstart=", "-p", str(pid)],
                capture_output=True, text=True, timeout=10, check=False, env=env,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return result.stdout.strip() if result.returncode == 0 else ""

    def owner_record(pid, **overrides):
        """An owner record in the shape the protocol publishes.

        The owner file is shared state, so the reader accepts the declared
        shape and nothing else:  these five keys, these types, these bounds.
        """
        record = {
            "pid": pid,
            "host": "test-host",
            "acquired_at": 1700000000.0,
            "lock": str(lock),
            # The start time of the process the record names, read the way
            # the implementation reads it:  a pid alone does not name a
            # process.  A pid that has already exited has no start time any
            # more, and the record keeps a synthetic one -- a dead holder is
            # recognised by its pid, not by its start time.
            "start": start_token(pid) or "Mon Jan  1 00:00:00 2024",
        }
        record.update(overrides)
        return record

    # 1. A free lock is taken.
    assert mod._acquire_housekeeper_lock() is True
    assert lock.is_dir(), "the lock directory must exist once it is held"

    # 2. The owner file sits BESIDE the lock, not inside it: the lock has to
    #    stay empty so the release rmdir works.
    owner = mod._housekeeper_owner_path()
    assert owner == state / ".housekeeper.lock.owner", owner
    assert owner.is_file(), "the holder must record who it is"
    assert not list(lock.iterdir()), "the lock directory must stay empty"

    # 3. A live peer's lock is refused and is not displaced.
    inode_before = lock.stat().st_ino
    assert mod._acquire_housekeeper_lock() is False, "a live lock must be refused"
    assert lock.stat().st_ino == inode_before, "a refused takeover must not replace the lock"

    # 4. The release removes the lock this process created.
    mod._release_housekeeper_lock()
    assert not lock.exists(), "the release must remove the lock"
    assert not owner.exists(), "the release must remove the owner file"

    # 5. A stale lock is taken over by moving it aside, and no copy is left.
    lock.mkdir(parents=True)
    stale = time.time() - (mod.HOUSEKEEPER_LOCK_STALE_SEC + 60)
    os.utime(lock, (stale, stale))
    assert mod._acquire_housekeeper_lock() is True, "a stale lock must be taken over"
    assert lock.is_dir(), "the canonical lock must exist after a takeover"
    leftovers = [p for p in state.iterdir() if p.name.startswith(".housekeeper.lock.stale-")]
    assert not leftovers, leftovers

    # 6. The release is ownership checked: a lock that was taken over as stale
    #    while this process was running is NOT ours to remove.
    mod._release_housekeeper_lock()
    lock.mkdir(parents=True)
    successor = lock.stat().st_ino
    mod._HOUSEKEEPER_LOCK_INODE = successor - 1  # as if ours had been replaced
    mod._release_housekeeper_lock()
    assert lock.is_dir(), "the release must not remove a lock this process does not own"

    # 7. A stale lock with contents in it is not ours to take.
    shutil.rmtree(lock)
    lock.mkdir(parents=True)
    (lock / "leftover.txt").write_text("not ours", encoding="utf-8")
    os.utime(lock, (stale, stale))
    assert mod._acquire_housekeeper_lock() is False, "a non-empty lock must not be taken"
    assert (lock / "leftover.txt").is_file(), "a non-empty lock must be put back"

    # 8. A restore onto an occupied canonical path is refused, not clobbered.
    #    os.rename onto an existing EMPTY directory succeeds on POSIX, and the
    #    lock marker is an empty directory, so a restore that renamed straight
    #    onto the canonical path would replace a third reclaimer's fresh lock
    #    while that reclaimer still believes it holds the lock.
    shutil.rmtree(lock)
    lock.mkdir(parents=True)
    peer_inode = lock.stat().st_ino
    aside = state / ".housekeeper.lock.stale-9.9"
    aside.mkdir(parents=True)
    assert mod._restore_housekeeper_lock(aside) is False, "a restore onto an occupied lock must be refused"
    assert lock.stat().st_ino == peer_inode, "a refused restore must not replace the peer's lock"
    assert aside.is_dir(), "a refused restore must leave the moved-aside copy where it is"

    # 9. A restore onto a free canonical path puts the copy back.
    shutil.rmtree(lock)
    assert mod._restore_housekeeper_lock(aside) is True, "a restore onto a free lock must succeed"
    assert lock.is_dir(), "the lock must be back at the canonical path"
    assert not aside.exists(), "the moved-aside copy must be gone after a restore"

    # 10. A malformed owner file is neither read as ours nor deleted.
    #     The file is shared state, so a shape it cannot be read into is left
    #     alone: a holder that cannot read it cannot know whose it is, and
    #     deleting it would let a peer fall back to the age rule and take over
    #     a lock that is still held.
    owner = mod._housekeeper_owner_path()
    owner.write_text("{not json", encoding="utf-8")
    mod._clear_housekeeper_owner(only_pid=os.getpid())
    assert owner.is_file(), "a malformed owner file must not be deleted"
    owner.write_text('{"pid": "not a number"}', encoding="utf-8")
    mod._clear_housekeeper_owner(only_pid=os.getpid())
    assert owner.is_file(), "an owner file with an unusable pid must not be deleted"
    # A record that is not in the declared shape is not an owner record
    # either, even when its pid is ours: a holder that cannot read the record
    # cannot know that it describes it.
    owner.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    mod._clear_housekeeper_owner(only_pid=os.getpid())
    assert owner.is_file(), "an owner file outside the declared shape must not be deleted"
    owner.write_text(json.dumps(owner_record(os.getpid())), encoding="utf-8")
    mod._clear_housekeeper_owner(only_pid=os.getpid())
    assert not owner.exists(), "an owner file that names us must be removed"

    # 11. The no-replace rename is ATOMIC, so there is no window between a
    #     check and a move for a peer to slip into.
    #
    #     os.rename onto an existing EMPTY directory SUCCEEDS and replaces it,
    #     so a restore built on "check that the path is free, then rename"
    #     has a window in which a third reclaimer's fresh lock is silently
    #     replaced while that reclaimer keeps sweeping beside us.  The move
    #     and the refusal have to be one decision.
    src = state / ".rename-src"
    src.mkdir()
    dst = state / ".rename-dst"
    dst.mkdir()
    occupied_inode = dst.stat().st_ino
    assert mod._rename_exclusive(src, dst) is False, "the no-replace rename must refuse an occupied path"
    assert dst.stat().st_ino == occupied_inode, "the occupied path must not be replaced"
    assert src.is_dir(), "the source must stay where it is"

    free = state / ".rename-free"
    assert mod._rename_exclusive(src, free) is True, "the no-replace rename must move onto a free path"
    assert free.is_dir(), "the move must have happened"
    assert not src.exists(), "the source must be gone after the move"

    # 12. The restore must not reach os.rename, and a peer that takes the
    #     canonical path in the window must not be clobbered.
    #
    #     os.rename onto an existing EMPTY directory SUCCEEDS and replaces it,
    #     so a restore built on "check that the path is free, then rename"
    #     has a window in which a third reclaimer's fresh lock is silently
    #     replaced while that reclaimer keeps sweeping beside us.  The move
    #     and the refusal have to be ONE decision.
    #
    #     The peer is injected at the moment the move happens, which is the
    #     only point at which the window exists.  The restore must never get
    #     there, so the spy must never fire.
    #
    #     The atomic no-replace rename is macOS-only, so this assertion holds
    #     where the atomic primitive exists.  The fallback elsewhere is a
    #     check followed by a rename, which still refuses an occupied
    #     destination but leaves the window open.  This script runs on the
    #     Mac, and the suite also runs on Linux in CI.
    shutil.rmtree(lock, ignore_errors=True)   # the canonical path starts free
    source = state / ".rename-source"
    source.mkdir()
    rename_calls = []
    peer_inode = {}
    real_rename = mod.os.rename
    def racy_rename(src_path, dst_path, *args, **kwargs):
        # A third reclaimer takes the canonical path in the window between
        # the check and the move.
        rename_calls.append((str(src_path), str(dst_path)))
        Path(dst_path).mkdir(parents=True, exist_ok=True)
        peer_inode["ino"] = Path(dst_path).stat().st_ino
        return real_rename(src_path, dst_path, *args, **kwargs)
    mod.os.rename = racy_rename
    try:
        mod._restore_housekeeper_lock(source)
    finally:
        mod.os.rename = real_rename
    if mod._renamex_np() is not None:
        assert not rename_calls, (
            "the restore must not go through os.rename: it replaces an empty "
            "directory, so a check-then-rename window clobbers a peer's lock "
            "(calls: %r)" % (rename_calls,))
        assert not peer_inode, "the restore must never displace a peer that takes the lock"

    # 13. The shared guard over the housekeeper protocol.
    #
    #     Every implementation of this protocol -- this watcher, the cleanup
    #     script in this repo and an equivalent lock helper in a sibling
    #     repository -- serializes the critical sections of the lock with an
    #     exclusive flock on ONE file:
    #     ~/.claude-disk-janitor/.housekeeper.lock.guard, a SIBLING of the
    #     lock directory.  It is never inside the lock directory, because the
    #     lock is released with a plain rmdir and rmdir refuses a directory
    #     that has anything in it.  It is never deleted either:  deleting it
    #     would split the flock, and two processes could each hold a
    #     different inode and both believe they hold the guard.
    guard_getter = getattr(mod, "_housekeeper_guard_path", None)
    assert guard_getter is not None, (
        "the housekeeper protocol must have a shared guard; without one a "
        "takeover in another implementation can slip between a check and a "
        "mutation")
    guard_file = guard_getter()
    assert guard_file == state / ".housekeeper.lock.guard", guard_file
    assert guard_file.parent == lock.parent, "the guard must be a sibling of the lock"

    # 14. A clear BLOCKS while another process holds the guard.
    #
    #     The holder is a real second process, because the case that matters
    #     is a contender in another process.  It takes the guard and holds it
    #     for a moment; the clear must not touch the owner file until the
    #     holder lets go.  The check and the unlink are one decision, so a
    #     contender cannot replace the owner file in between and have the
    #     unlink delete the NEW holder's identity.
    holder_src = (
        "import fcntl, os, sys, time\n"
        "guard_path, ready = sys.argv[1], sys.argv[2]\n"
        "fd = os.open(guard_path, os.O_RDWR | os.O_CREAT, 0o600)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\n"
        "open(ready, 'w').write('held')\n"
        "time.sleep(3)\n"
        "fcntl.flock(fd, fcntl.LOCK_UN)\n"
        "os.close(fd)\n"
    )
    holder_ready = state / "holder-ready"
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_src, str(guard_file), str(holder_ready)]
    )
    deadline = time.time() + 15
    while not holder_ready.exists() and time.time() < deadline:
        time.sleep(0.02)
    assert holder_ready.exists(), "the holder process must have taken the guard"
    owner = mod._housekeeper_owner_path()
    owner.write_text(json.dumps(owner_record(os.getpid())), encoding="utf-8")
    started = time.time()
    mod._clear_housekeeper_owner(only_pid=os.getpid())
    elapsed = time.time() - started
    holder.wait(timeout=30)
    assert elapsed >= 1.0, (
        "the clear must wait for the shared guard; it finished in %.3fs while "
        "another process held it" % elapsed)

    # 15. A clear that races a NEW holder must not delete the new holder's
    #     owner file.
    #
    #     The contender is a separate process that writes the owner file the
    #     way a compliant writer does:  under the shared guard.  The read is
    #     instrumented so the contender's write lands exactly in the window
    #     between the check and the unlink, which is the window the finding is
    #     about.
    #
    #     With the guard in place the contender cannot write inside that
    #     window, so the new holder's file survives.  Without it the
    #     contender's write lands in the window and the unlink deletes the
    #     NEW holder's identity, which leaves the lock with no owner record
    #     at all and lets a later reader take it over on the age rule.
    contender_src = (
        "import fcntl, json, os, sys, time\n"
        "guard_path, owner_path, go_path, done_path, lock_path = sys.argv[1:6]\n"
        "deadline = time.time() + 30\n"
        "while not os.path.exists(go_path) and time.time() < deadline:\n"
        "    time.sleep(0.02)\n"
        "fd = os.open(guard_path, os.O_RDWR | os.O_CREAT, 0o600)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\n"
        "try:\n"
        "    record = {'pid': 424242, 'host': 'contender',"
        " 'acquired_at': 1700000000.0, 'lock': lock_path}\n"
        "    open(owner_path, 'w').write(json.dumps(record))\n"
        "finally:\n"
        "    fcntl.flock(fd, fcntl.LOCK_UN)\n"
        "    os.close(fd)\n"
        "open(done_path, 'w').write('done')\n"
    )
    go_path = state / "contender-go"
    contender_done = state / "contender-done"
    owner.write_text(json.dumps(owner_record(os.getpid())), encoding="utf-8")
    contender = subprocess.Popen(
        [
            sys.executable, "-c", contender_src,
            str(guard_file), str(owner), str(go_path), str(contender_done), str(lock),
        ]
    )
    real_read_text = pathlib.Path.read_text

    def racing_read_text(self, *args, **kwargs):
        text = real_read_text(self, *args, **kwargs)
        if self == owner:
            go_path.write_text("go")
            deadline = time.time() + 3
            while not contender_done.exists() and time.time() < deadline:
                time.sleep(0.02)
        return text

    pathlib.Path.read_text = racing_read_text
    try:
        mod._clear_housekeeper_owner(only_pid=os.getpid())
    finally:
        pathlib.Path.read_text = real_read_text
    contender.wait(timeout=30)
    assert owner.is_file(), (
        "the clear must not delete a NEW holder's owner file: the contender "
        "wrote it inside the check-then-unlink window")
    assert json.loads(owner.read_text(encoding="utf-8"))["pid"] == 424242, (
        "the owner file that survives must be the NEW holder's")

    # 16. The release must never delete the guard file.
    shutil.rmtree(lock, ignore_errors=True)
    owner.unlink(missing_ok=True)
    assert mod._acquire_housekeeper_lock() is True
    assert guard_file.is_file(), "the guard file must exist while the lock is held"
    mod._release_housekeeper_lock()
    assert guard_file.is_file(), (
        "the guard file must never be deleted: two processes that delete it "
        "can hold locks on two different inodes at the same time")

    # 17. The release is ONE guarded decision.
    #
    #     The ownership check and the removal have to be one decision against
    #     every implementation of this protocol:  a takeover that replaces
    #     the canonical lock between the check and the removal would have the
    #     exiting holder delete the NEW holder's lock.  The guard is what
    #     makes it one decision, so the release has to wait for a process
    #     that holds the guard.
    shutil.rmtree(lock, ignore_errors=True)
    assert mod._acquire_housekeeper_lock() is True
    lock.mkdir(parents=True, exist_ok=True)
    ready2 = state / "release-holder-ready"
    holder2 = subprocess.Popen(
        [sys.executable, "-c", holder_src, str(guard_file), str(ready2)]
    )
    deadline = time.time() + 15
    while not ready2.exists() and time.time() < deadline:
        time.sleep(0.02)
    assert ready2.exists(), "the holder process must have taken the guard"
    started = time.time()
    mod._release_housekeeper_lock()
    elapsed = time.time() - started
    holder2.wait(timeout=30)
    assert elapsed >= 1.0, (
        "the release must wait for the shared guard; it finished in %.3fs while "
        "another process held it" % elapsed)
    # And a lock that is NOT the one this process created is never removed.
    shutil.rmtree(lock, ignore_errors=True)
    lock.mkdir(parents=True)
    replacement_inode = lock.stat().st_ino
    mod._HOUSEKEEPER_LOCK_INODE = replacement_inode - 1
    mod._release_housekeeper_lock()
    assert lock.is_dir(), "the release must not remove a lock this process does not own"
    assert lock.stat().st_ino == replacement_inode, (
        "a takeover that replaced the canonical lock must keep its own lock")

    # 18. A non-UTF-8 owner file does not escape the release path.
    #
    #     UnicodeDecodeError is a ValueError and NOT an OSError, so a read
    #     that only catches OSError raises out of the clear, out of the
    #     release and out of the cleanup's finally block:  the lock is never
    #     removed and the run dies with a traceback.  A file that cannot be
    #     decoded is left alone, like any other malformed one.
    owner = mod._housekeeper_owner_path()
    owner.write_bytes(b"\xff\xfe\x00not utf-8")
    mod._clear_housekeeper_owner(only_pid=os.getpid())
    assert owner.is_file(), "an owner file that cannot be decoded must not be deleted"
    shutil.rmtree(lock, ignore_errors=True)
    assert mod._acquire_housekeeper_lock() is True
    owner.write_bytes(b"\xff\xfe\x00not utf-8")
    mod._release_housekeeper_lock()
    assert not lock.exists(), (
        "a malformed owner file must not stop the release from removing the lock")

    # 19. A refused restore names the moved-aside copy.
    #
    #     The peer's lock stays orphaned at the moved-aside path when the
    #     restore is refused, and a copy nobody can name is a copy nobody
    #     ever cleans up.  The failure has to say where it is.
    messages = []
    mod.log = lambda msg: messages.append(str(msg))
    shutil.rmtree(lock, ignore_errors=True)
    lock.mkdir(parents=True)
    stale = time.time() - (mod.HOUSEKEEPER_LOCK_STALE_SEC + 60)
    os.utime(lock, (stale, stale))
    # The moved object can be a FRESH lock:  a peer replaced it between the
    # staleness check and the rename.  The re-check reads its age again, and
    # a fresh one belongs to a live peer, so the lock has to be put back.
    real_clock = mod.time
    calls = {"n": 0}

    class _BackwardsClock:
        def time(self):
            calls["n"] += 1
            # The first read sees the stale lock, the second one sees a lock
            # that is fresh again.
            if calls["n"] == 1:
                return real_clock.time()
            return real_clock.time() - (mod.HOUSEKEEPER_LOCK_STALE_SEC + 600)

    real_restore = mod._restore_housekeeper_lock
    mod._restore_housekeeper_lock = lambda aside: False
    mod.time = _BackwardsClock()
    try:
        assert mod._acquire_housekeeper_lock() is False, "a live lock must not be taken"
    finally:
        mod.time = real_clock
        mod._restore_housekeeper_lock = real_restore
    assert any(
        "failed to restore" in msg and ".housekeeper.lock.stale-" in msg
        for msg in messages
    ), (
        "a refused restore must name the moved-aside copy, or the orphaned "
        "peer lock accumulates invisibly (messages: %r)" % (messages,))

    # 20. The owner record must match the declared schema EXACTLY.
    #
    #     The owner file is shared state that any process can write, and its
    #     parsed shape is handed to the lock-ownership logic.  A record that
    #     is missing a key, carries an unknown key, or holds a value of the
    #     wrong type or out of bounds is not an owner record, and accepting
    #     one lets a malformed file decide who holds the lock.
    #
    #     A malformed record is REJECTED with None and never with an
    #     exception: a raise here would escape the release path and leak the
    #     lock.
    parse = mod._parse_housekeeper_owner
    good = owner_record(4242)
    assert parse(json.dumps(good)) == good, "a record in the declared shape must be accepted"

    def rejects(record, why):
        assert parse(json.dumps(record)) is None, why

    rejects({"pid": 4242}, "a record that is missing a key must be rejected")
    rejects({"pid": 4242, "host": "h", "acquired_at": 1.0}, "a record that is missing a key must be rejected")
    rejects(dict(good, extra="x"), "a record with an unknown key must be rejected")
    rejects(dict(good, pid=0), "a pid of zero must be rejected")
    rejects(dict(good, pid=-1), "a negative pid must be rejected")
    rejects(dict(good, pid=True), "a boolean pid must be rejected")
    rejects(dict(good, pid=1.5), "a non-integer pid must be rejected")
    rejects(dict(good, host=""), "an empty host must be rejected")
    rejects(dict(good, host=17), "a non-string host must be rejected")
    rejects(dict(good, acquired_at="now"), "a non-numeric acquired_at must be rejected")
    rejects(dict(good, acquired_at=True), "a boolean acquired_at must be rejected")
    rejects(dict(good, acquired_at=float("nan")), "a NaN acquired_at must be rejected")
    rejects(dict(good, acquired_at=float("inf")), "an infinite acquired_at must be rejected")
    rejects(dict(good, lock=""), "an empty lock must be rejected")
    rejects(dict(good, lock=None), "a non-string lock must be rejected")
    rejects(dict(good, start=""), "an empty start must be rejected")
    rejects(dict(good, start="x" * 200),
            "a start token longer than the bound must be rejected")
    for raw in ("", "null", "42", '"a string"', "{}", '[1, 2, 3]', "{not json",
                '{"pid": true}', '{"pid": 1, "host": null, "acquired_at": 0, "lock": "x"}'):
        assert parse(raw) is None, "a malformed record must be rejected, not accepted: %r" % raw

    # 21. The owner record is written ATOMICALLY.
    #
    #     A write that truncates the owner file in place can leave partial
    #     JSON behind after a crash, and the owner record is the safety
    #     metadata the lock-ownership logic reads.  The write goes to a temp
    #     file in the same directory, is fsynced, renamed over the owner
    #     file, and the directory is fsynced too.
    owner = mod._housekeeper_owner_path()
    owner.write_text(json.dumps(owner_record(111)), encoding="utf-8")
    replace_calls = []
    fsync_calls = []
    real_replace = mod.os.replace
    real_fsync = mod.os.fsync

    def spy_replace(src, dst, *args, **kwargs):
        replace_calls.append((str(src), str(dst), os.stat(src).st_mode & 0o777))
        return real_replace(src, dst, *args, **kwargs)

    def spy_fsync(fd):
        fsync_calls.append(fd)
        return real_fsync(fd)

    mod.os.replace = spy_replace
    mod.os.fsync = spy_fsync
    try:
        mod._write_housekeeper_owner()
    finally:
        mod.os.replace = real_replace
        mod.os.fsync = real_fsync
    assert replace_calls, (
        "the owner record must be written with an atomic replace, not in "
        "place: a write that truncates the file can leave partial JSON "
        "behind")
    src, dst, tmp_mode = replace_calls[-1]
    assert dst == str(owner), replace_calls
    assert os.path.dirname(src) == str(state), (
        "the temp file must be in the same directory as the owner file")
    assert tmp_mode == 0o600, "the temp file must be private, got %o" % tmp_mode
    assert not os.path.exists(src), "the temp file must be gone after the write"
    assert len(fsync_calls) >= 2, (
        "the temp file and its directory must both be fsynced (got %d)"
        % len(fsync_calls))
    assert owner.stat().st_mode & 0o777 == 0o600, (
        "the owner record must be private, got %o" % (owner.stat().st_mode & 0o777))
    assert json.loads(owner.read_text(encoding="utf-8"))["pid"] == os.getpid()

    # And a write that FAILS must leave the previous record intact:  the
    # file is replaced atomically, so a failure cannot leave a truncated
    # owner file behind, and the temp file must not survive it.
    owner.write_text(json.dumps(owner_record(111)), encoding="utf-8")

    def boom(src, dst, *args, **kwargs):
        raise OSError(28, "No space left on device")

    mod.os.replace = boom
    try:
        mod._write_housekeeper_owner()
    finally:
        mod.os.replace = real_replace
    assert json.loads(owner.read_text(encoding="utf-8"))["pid"] == 111, (
        "a failed write must not destroy the previous owner record")
    leftovers = [p.name for p in state.iterdir() if p.name.endswith(".tmp")]
    assert not leftovers, (
        "a failed write must not leave a temp file behind: %r" % (leftovers,))

    # 22. The guard's state directory is PRIVATE, and a symlinked one is
    #     refused.
    #
    #     The guard and the owner record are shared state that must not be
    #     world readable, and a symlinked state directory can redirect the
    #     shared guard somewhere else entirely.
    saved_lock = mod.HOUSEKEEPER_LOCK
    saved_umask = os.umask(0o022)
    try:
        private_state = scratch / "private-state"
        mod.HOUSEKEEPER_LOCK = private_state / ".housekeeper.lock"
        with mod._housekeeper_guard():
            pass
        assert private_state.is_dir(), "the guard must create its state directory"
        private_mode = private_state.stat().st_mode & 0o777
        assert private_mode == 0o700, (
            "the state directory must be created private, got %o" % private_mode)

        # An EXISTING directory keeps its own permissions:  it is not ours to
        # change.
        kept_state = scratch / "kept-state"
        kept_state.mkdir()
        os.chmod(kept_state, 0o755)
        mod.HOUSEKEEPER_LOCK = kept_state / ".housekeeper.lock"
        with mod._housekeeper_guard():
            pass
        kept_mode = kept_state.stat().st_mode & 0o777
        assert kept_mode == 0o755, (
            "an existing state directory's permissions must be left "
            "unchanged, got %o" % kept_mode)

        # A SYMLINKED state directory can redirect the shared guard, so it is
        # refused.
        real_state = scratch / "real-state"
        real_state.mkdir()
        linked_state = scratch / "linked-state"
        os.symlink(real_state, linked_state)
        mod.HOUSEKEEPER_LOCK = linked_state / ".housekeeper.lock"
        refused = False
        try:
            with mod._housekeeper_guard():
                pass
        except OSError:
            refused = True
        assert refused, "a symlinked housekeeper state directory must be refused"
        assert not (real_state / ".housekeeper.lock.guard").exists(), (
            "a refused state directory must not be used for the guard")

        # The refusal above is its OWN exception type, so the acquire can tell
        # it apart from a genuine I/O failure.  A symlinked state directory is
        # still a clean "skip the cleanup", and not a crash.
        mod.HOUSEKEEPER_LOCK = linked_state / ".housekeeper.lock"
        assert mod._acquire_housekeeper_lock() is False, (
            "a symlinked state directory must skip the cleanup, not raise")
        mod.HOUSEKEEPER_LOCK = lock

        # A GENUINE failure -- permissions, a full disk, a read-only
        # filesystem -- is not "a peer holds the lock".  It must reach the
        # caller, or a broken install is reported as a busy lock for ever.
        real_acquire = mod._acquire_housekeeper_lock_locked
        def boom_locked():
            raise PermissionError(13, "Permission denied")
        mod._acquire_housekeeper_lock_locked = boom_locked
        propagated = False
        try:
            mod._acquire_housekeeper_lock()
        except PermissionError:
            propagated = True
        finally:
            mod._acquire_housekeeper_lock_locked = real_acquire
        assert propagated, (
            "a genuine OSError from the acquire must propagate, not be "
            "reported as an unavailable lock")

        # A failure AFTER the mkdir must not leave the lock behind.
        # run_cleanup returns before its try/finally, so nothing else would
        # release it, and every peer would read it as a live lock until it
        # goes stale -- the machine would lose reclaim for the whole window.
        orphan_state = scratch / "orphan-state"
        mod.STATE_DIR = orphan_state
        mod.HOUSEKEEPER_LOCK = orphan_state / ".housekeeper.lock"
        mod._HOUSEKEEPER_LOCK_INODE = None
        def created_then_failed():
            mod.HOUSEKEEPER_LOCK.mkdir(parents=True, exist_ok=True)
            # The inode is recorded immediately after the mkdir, so the
            # failure path knows the lock is ours to drop.
            mod._HOUSEKEEPER_LOCK_INODE = mod._lock_inode()
            raise RuntimeError("failed after the lock was created")
        mod._acquire_housekeeper_lock_locked = created_then_failed
        try:
            mod._acquire_housekeeper_lock()
        except RuntimeError:
            pass
        else:
            raise AssertionError("the post-mkdir failure must propagate")
        assert not mod.HOUSEKEEPER_LOCK.exists(), (
            "a lock created before a failure must not be orphaned: every peer "
            "would skip reclaim until it went stale")
        assert mod._HOUSEKEEPER_LOCK_INODE is None, (
            "the recorded inode must be cleared when the lock is dropped")
        mod._acquire_housekeeper_lock_locked = real_acquire
        mod.STATE_DIR = state
    finally:
        os.umask(saved_umask)
        mod.HOUSEKEEPER_LOCK = saved_lock

    # 23. The acquire path READS the owner record.
    #
    #     The release removes the lock directory before it clears the owner
    #     file, so a removal that FAILED leaves both behind.  Preserving the
    #     record is only worth something if somebody consumes it:  without
    #     this, the surviving lock still wedges every reclaimer for the full
    #     stale window, and the two-hour wedge this PR targets would only be
    #     removed for the external peer that reads the record.
    #
    #     An abandoned lock is reclaimed at once instead of waiting out the
    #     window, and every case where the record cannot speak for the lock
    #     falls back to the age rule so a live holder is never displaced.
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    host = "test-host"
    assert mod.socket.gethostname() == host, "the hostname stub must be in place"

    assert mod._pid_alive(os.getpid()) is True, "this process must look alive"
    assert mod._pid_alive(gone.pid) is False, "an exited pid must not look alive"

    def fresh_lock(record, owner_older=False):
        """A FRESH lock, well inside the stale window, plus an owner record."""
        shutil.rmtree(lock, ignore_errors=True)
        owner.unlink(missing_ok=True)
        lock.mkdir(parents=True)
        lock_mtime = time.time() - 5
        os.utime(lock, (lock_mtime, lock_mtime))
        if record is not None:
            raw = (json.dumps(record) if isinstance(record, dict) else record)
            owner.write_text(raw, encoding="utf-8")
            offset = -60 if owner_older else 60
            owner_mtime = lock_mtime + offset
            os.utime(owner, (owner_mtime, owner_mtime))

    # The abandoned lock is reclaimed at once, without the age rule.
    fresh_lock(owner_record(gone.pid, host=host))
    assert mod._acquire_housekeeper_lock() is True, (
        "a fresh lock whose owner record names a dead pid must be taken over "
        "at once; falling back to the age rule here is the two-hour wedge on "
        "a lock nobody holds")
    mod._release_housekeeper_lock()

    # A live holder's lock is never displaced.
    fresh_lock(owner_record(os.getpid(), host=host))
    assert mod._acquire_housekeeper_lock() is False, (
        "a live holder's owner record must keep its lock")

    # The age rule decides whenever the record cannot speak for the lock.
    fresh_lock(None)
    assert mod._acquire_housekeeper_lock() is False, (
        "no owner record means the age rule decides; the shell holder writes "
        "none at all")
    fresh_lock("{ this is not json")
    assert mod._acquire_housekeeper_lock() is False, (
        "a malformed owner record must fall back to the age rule")
    fresh_lock(owner_record(gone.pid, host=host), owner_older=True)
    assert mod._acquire_housekeeper_lock() is False, (
        "an owner record older than the lock directory it sits beside "
        "describes an earlier holder, so the age rule decides")
    fresh_lock(owner_record(gone.pid, host="some-other-host"))
    assert mod._acquire_housekeeper_lock() is False, (
        "another host's pid says nothing about a lock on this one")
    fresh_lock(owner_record(gone.pid, host=host, start="x" * 200))
    assert mod._acquire_housekeeper_lock() is False, (
        "an overlong start token is not an owner record this protocol "
        "publishes, so the age rule decides instead of the record")

    # A LIVE pid whose start time does not match the record:  the kernel has
    # handed that number to somebody else since the record was written, so
    # the holder is gone even though the pid is alive.  Without the start
    # time this case is indistinguishable from a live holder, and the lock
    # waits out the whole stale window for a holder that is not there.
    fresh_lock(owner_record(os.getpid(), host=host, start="Mon Jan  1 00:00:00 2024"))
    assert mod._acquire_housekeeper_lock() is True, (
        "a reused pid must not keep a dead holder's lock until the stale "
        "window expires")
    mod._release_housekeeper_lock()
    shutil.rmtree(lock, ignore_errors=True)
    owner.unlink(missing_ok=True)
    # The synthetic hostname has done its work:  the original lookup is
    # restored, so nothing after this point depends on the stub.
    mod.socket.gethostname = original_gethostname

finally:
    shutil.rmtree(scratch, ignore_errors=True)
print("housekeeper lock behaviour ok")
PY

# AFC-504: the cleanup script exits 75 when the local cleanup ran and only the
# remote maintenance hop failed.  The watcher has to read that as "cleaned", so
# a failed hop never sends the Mac round a second time on an already pruned
# disk.
python3 - "$ROOT/mac-resource-watch.py" <<'PY' || fail "cleanup exit code behaviour"
import importlib.util, pathlib, sys
spec = importlib.util.spec_from_file_location("watch", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

assert 0 in mod.CLEANUP_EXIT_CLEANED, (
    "a clean cleanup run must still count as cleaned")
assert 75 in mod.CLEANUP_EXIT_CLEANED, (
    "the cleanup script's hop-failed code 75 must count as cleaned: the local "
    "cleanup ran, so the watcher must not run it a second time")
assert 1 not in mod.CLEANUP_EXIT_CLEANED, (
    "a cleanup that did not run must not count as cleaned")

source = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
assert "cleaned = rc in CLEANUP_EXIT_CLEANED" in source, (
    "the watcher must read the cleanup exit code through CLEANUP_EXIT_CLEANED, "
    "so the rule lives in one place")
print("cleanup exit code behaviour ok")
PY

# AFC-621: the webhook pair comes from a scoped Infisical service token read
# from its own 0600 file, and from NOWHERE ELSE.  There is no fleet-secrets
# fallback, so a refused or failed fetch has to produce no webhook at all.
#
# The fake Infisical is a LOCAL http server, so the test never touches the
# real API and never holds a real credential.  The token is a synthetic
# string; the only thing the test proves about it is that it is sent in the
# Authorization header and never printed.
# A stand-in for /usr/bin/security, so the keychain read can be exercised
# without touching the owner's keychain.  FAKE_SECURITY_MODE says which answer
# to give, and the exit codes are the real ones (44 is "no such item", 36 is
# "the keychain refused the read"), so what the test checks is the watcher's
# own mapping of them.
FAKE_SECURITY="$(mktemp "${TMPDIR:-/tmp}/fake-security.XXXXXX")"
trap 'rm -f "$FAKE_SECURITY"' EXIT
cat > "$FAKE_SECURITY" <<'SH'
#!/bin/sh
case "${FAKE_SECURITY_MODE:-missing}" in
  ok)
    printf '%s\n' "$FAKE_SECURITY_VALUE"
    exit 0
    ;;
  missing)
    echo "security: SecKeychainSearchCopyNext: The specified item could not be found in the keychain." >&2
    exit 44
    ;;
  locked)
    echo "security: SecKeychainSearchCopyNext: User interaction is not allowed." >&2
    exit 36
    ;;
  *)
    echo "security: unexpected failure." >&2
    exit 1
    ;;
esac
SH
chmod 755 "$FAKE_SECURITY"
export FAKE_SECURITY

python3 - "$ROOT/mac-resource-watch.py" <<'PY' || fail "scoped webhook token behaviour"
import contextlib
import http.server
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.parse

spec = importlib.util.spec_from_file_location("watch", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

SYNTHETIC_TOKEN = "st." + "synthetic-test-token-not-a-credential"
SYNTHETIC_URL = "https://hooks.example.invalid/synthetic"
SYNTHETIC_SECRET = "whsec_" + "synthetic_value"

# The token's one folder scope.  The real token on the Mac can list
# /botfleet-housekeeper-webhook and is refused on /zulip, and the fake Infisical
# here refuses a read of any other folder the same way.
SCOPED_FOLDER = "/botfleet-housekeeper-webhook"

# What the fake Infisical answers with, keyed by secret name.  A name that is
# absent from the table is a 404, and a name in FAILED gets the status in
# FAILED instead of 200.
VALUES = {
    "BOTFLEET_HOUSEKEEPER_WEBHOOK_URL": SYNTHETIC_URL,
    "BOTFLEET_HOUSEKEEPER_WEBHOOK_SECRET": SYNTHETIC_SECRET,
}
FAILED = {}
#  A name in TRUNCATED gets a Content-Length that promises more than the
#  server writes, so the client raises IncompleteRead:  a truncated
#  response must fail closed like any other transport error.
TRUNCATED = set()
REQUESTS = []
AUTHORIZATIONS = []


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - the stdlib name
        REQUESTS.append(self.path)
        AUTHORIZATIONS.append(self.headers.get("Authorization", ""))
        # The folder the caller asked for, and the scope check:  a token
        # scoped to one folder is refused outside it, which is what the real
        # Infisical does with this token on /zulip.
        query = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
        folder = (query.get("secretPath") or [""])[0]
        if folder != SCOPED_FOLDER:
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        name = self.path.split("?")[0].rsplit("/", 1)[-1]
        status = FAILED.get(name, 200)
        if status != 200:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if name == "raw":
            # The list route:  one folder at a time.
            body = json.dumps(
                {
                    "imports": [],
                    "secrets": [
                        {"secretKey": key, "secretValue": value}
                        for key, value in VALUES.items()
                    ],
                }
            ).encode("utf-8")
        else:
            body = json.dumps(
                {"secret": {"secretKey": name, "secretValue": VALUES.get(name, "")}}
            ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        if name in TRUNCATED:
            self.send_header("Content-Length", str(len(body) + 64))
            self.end_headers()
            self.wfile.write(body[:8])
            self.wfile.flush()
            self.close_connection = True
            return
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
mod.INFISICAL_API = "http://127.0.0.1:%d/api" % server.server_address[1]

scratch = pathlib.Path(tempfile.mkdtemp(prefix="mrw-token-"))
# The keychain read is faked with the stand-in for `security`, so the test
# exercises the real argument list and the real exit-code mapping and never
# touches the owner's keychain.
mod.SECURITY_BIN = os.environ["FAKE_SECURITY"]
os.environ["FAKE_SECURITY_VALUE"] = SYNTHETIC_TOKEN

# The environment must not leak into the cases below;  a case that wants the
# environment sets it itself.
ENV_KEYS = (
    "BOTFLEET_HOUSEKEEPER_WEBHOOK_URL",
    "BOTFLEET_HOUSEKEEPER_WEBHOOK_SECRET",
    "GROK_BOT_HOUSEKEEPER_WEBHOOK_URL",
    "GROK_BOT_HOUSEKEEPER_WEBHOOK_SECRET",
)
saved_env = {key: os.environ.pop(key, None) for key in ENV_KEYS}

# Every subprocess the watcher might use to reach a credential is recorded, so
# a fallback to `fleet-secrets` (or to anything else) cannot hide.
SUBPROCESS_CALLS = []
_real_run = subprocess.run
_real_check_output = subprocess.check_output


def spy_run(cmd, *args, **kwargs):
    SUBPROCESS_CALLS.append(list(cmd))
    return _real_run(cmd, *args, **kwargs)


def spy_check_output(cmd, *args, **kwargs):
    SUBPROCESS_CALLS.append(list(cmd))
    return _real_check_output(cmd, *args, **kwargs)


subprocess.run = spy_run
subprocess.check_output = spy_check_output


def only_keychain_lookup():
    """The keychain lookup ran, and it is the only credential source that ran.

    Every other credential source is a fallback this watcher must never reach,
    so the recorded subprocesses have to be exactly the one lookup.
    """
    assert SUBPROCESS_CALLS == [[
        mod.SECURITY_BIN, "find-generic-password",
        "-s", mod.KEYCHAIN_SERVICE,
        "-a", mod.KEYCHAIN_ACCOUNT,
        "-w",
    ]], (
        "the keychain lookup is the only credential source the watcher may "
        "use, but it ran %r" % (SUBPROCESS_CALLS,))

try:
    mod.KEYCHAIN_SERVICE = "infisical-service-token"
    mod.KEYCHAIN_ACCOUNT = "mac-resource-watch-ro"

    # 1. No such item in the keychain:  no secret, and no request to Infisical.
    #    Nothing else is tried either:  a missing item must not send the
    #    watcher looking for another credential source.
    REQUESTS.clear()
    SUBPROCESS_CALLS.clear()
    os.environ["FAKE_SECURITY_MODE"] = "missing"
    hooks = mod.load_webhooks()
    assert hooks == [], hooks
    assert not REQUESTS, REQUESTS
    only_keychain_lookup()

    # 2. A keychain that refuses the read is refused the same way:  no secret
    #    and no request.  The locked keychain is its own reason, so the log can
    #    say the keychain was locked rather than that the token was absent.
    for mode in ("locked", "unreadable"):
        REQUESTS.clear()
        SUBPROCESS_CALLS.clear()
        os.environ["FAKE_SECURITY_MODE"] = mode
        hooks = mod.load_webhooks()
        assert hooks == [], (mode, hooks)
        assert not REQUESTS, (mode, REQUESTS)
        assert len(SUBPROCESS_CALLS) == 1, (
            "a keychain that refused the read must not reach for another "
            "credential source, but it ran %r" % (SUBPROCESS_CALLS,))

    # 3. The item reads, and a 200 answer supplies the url/secret pair.
    os.environ["INFISICAL_FLEET_OPS_PROJECT_ID"] = "00000000-0000-4000-8000-000000000099"
    os.environ["FAKE_SECURITY_MODE"] = "ok"
    REQUESTS.clear()
    AUTHORIZATIONS.clear()
    hooks = mod.load_webhooks()
    assert hooks == [("BotFleet", SYNTHETIC_URL, SYNTHETIC_SECRET)], hooks
    assert len(REQUESTS) == 2, REQUESTS
    for path in REQUESTS:
        # The v3 raw route is the one this deployment answers;  the v1
        # /api/v1/secrets route answers 404, so a v1 URL would fail closed
        # every time.
        assert path.startswith("/api/v3/secrets/raw/"), path
        assert "projectId=00000000-0000-4000-8000-000000000099" in path, path
        assert "environment=prod" in path, path
        assert "secretPath=%2Fbotfleet-housekeeper-webhook" in path, path
    # The token rides in the Authorization header, and nothing else does.
    assert AUTHORIZATIONS == ["Bearer " + SYNTHETIC_TOKEN] * 2, AUTHORIZATIONS

    # 4. A token scoped to one folder is refused outside it, and the refusal
    #    yields no value.  Infisical answers a read of a folder the token
    #    does not cover with a non-200, which lands here as "".
    REQUESTS.clear()
    assert mod._infisical_get("BOTFLEET_HOUSEKEEPER_WEBHOOK_URL", "/zulip", SYNTHETIC_TOKEN) == "", (
        "a read outside the token's folder scope must yield no value")
    assert REQUESTS, "the out-of-scope read must have been attempted"
    assert "secretPath=%2Fzulip" in REQUESTS[0], REQUESTS[0]

    # 5. A refused or failed fetch yields no webhook and NO fallback.
    #    The watcher must not reach for fleet-secrets, a machine identity or
    #    anything else once Infisical says no.
    for status in (403, 500):
        FAILED["BOTFLEET_HOUSEKEEPER_WEBHOOK_URL"] = status
        FAILED["BOTFLEET_HOUSEKEEPER_WEBHOOK_SECRET"] = status
        REQUESTS.clear()
        SUBPROCESS_CALLS.clear()
        hooks = mod.load_webhooks()
        assert hooks == [], (status, hooks)
        assert REQUESTS, "the Infisical path must have been tried"
        only_keychain_lookup()
    FAILED.clear()

    # 5b. A truncated response fails closed too.  It raises http.client's own
    #     exceptions, which are neither OSError nor URLError, and a run that
    #     crashed there would skip save_state() and make the next scheduled
    #     run repeat the cleanup it already did.
    TRUNCATED.add("BOTFLEET_HOUSEKEEPER_WEBHOOK_URL")
    TRUNCATED.add("BOTFLEET_HOUSEKEEPER_WEBHOOK_SECRET")
    REQUESTS.clear()
    SUBPROCESS_CALLS.clear()
    hooks = mod.load_webhooks()
    assert hooks == [], hooks
    only_keychain_lookup()
    TRUNCATED.clear()

    # 6. The environment wins over the Infisical value.
    os.environ["BOTFLEET_HOUSEKEEPER_WEBHOOK_URL"] = "https://env.example.invalid/hook"
    os.environ["BOTFLEET_HOUSEKEEPER_WEBHOOK_SECRET"] = "whsec_from_the_environment"
    REQUESTS.clear()
    hooks = mod.load_webhooks()
    assert hooks == [
        ("BotFleet", "https://env.example.invalid/hook", "whsec_from_the_environment")
    ], hooks
    assert not REQUESTS, "the environment wins without an Infisical call"

    # 6. The Grok Bot pair comes from the environment only:  the token is
    #     scoped to the BotFleet folder, so there is no second Infisical path.
    os.environ["GROK_BOT_HOUSEKEEPER_WEBHOOK_URL"] = "https://env.example.invalid/grok"
    os.environ["GROK_BOT_HOUSEKEEPER_WEBHOOK_SECRET"] = "whsec_grok_from_the_environment"
    REQUESTS.clear()
    hooks = mod.load_webhooks()
    assert [name for name, _, _ in hooks] == ["BotFleet", "GrokBot"], hooks
    assert not REQUESTS, "the Grok Bot pair must not reach Infisical"
    del os.environ["GROK_BOT_HOUSEKEEPER_WEBHOOK_URL"]
    del os.environ["GROK_BOT_HOUSEKEEPER_WEBHOOK_SECRET"]
    del os.environ["BOTFLEET_HOUSEKEEPER_WEBHOOK_URL"]
    del os.environ["BOTFLEET_HOUSEKEEPER_WEBHOOK_SECRET"]

    # 7. Neither the token nor the webhook values are ever printed.
    REQUESTS.clear()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mod.load_webhooks()
    printed = out.getvalue()
    assert SYNTHETIC_TOKEN not in printed, printed
    assert SYNTHETIC_URL not in printed, printed
    assert SYNTHETIC_SECRET not in printed, printed

    # 8. The shared fleet-secrets reader is gone, not merely unused.
    source = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
    assert not hasattr(mod, "FLEET_SECRETS"), (
        "the watcher must not carry the shared fleet-secrets reader")
    assert "_fleet_secret" not in source, (
        "the watcher must not shell out to fleet-secrets for a webhook")
    assert "fleet-secrets get" not in source, (
        "the watcher must not shell out to fleet-secrets for a webhook")
finally:
    subprocess.run = _real_run
    subprocess.check_output = _real_check_output
    for key, value in saved_env.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    server.shutdown()
    server.server_close()
    shutil.rmtree(scratch, ignore_errors=True)
print("scoped webhook token behaviour ok")
PY

# AFC-609: the watcher has to say WHY a delivery was skipped.
#
# A skipped webhook used to be one line -- "no valid urls/secrets found" --
# for every possible cause:  a missing token file, a wrongly permissive token
# file, a 404, a 403, a 500, a timeout, a truncated response and a bad body
# all read as the same thing, so a run that had two perfectly good
# credentials and lost them to a timeout looked exactly like a run whose
# credentials were never configured.  The credential read now reports a
# STATUS for each of those, and the log carries it.
#
# The fake Infisical is a LOCAL http server, so the test never touches the
# real API and never holds a real credential.  The token is a synthetic
# string;  the only thing the test proves about it is that it is sent in the
# Authorization header and never printed.
python3 - "$ROOT/mac-resource-watch.py" <<'PY' || fail "webhook credential status behaviour"
import contextlib
import http.server
import importlib.util
import io
import json
import os
import pathlib
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse

spec = importlib.util.spec_from_file_location("watch", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

SYNTHETIC_TOKEN = "st." + "synthetic-test-token-not-a-credential"
SYNTHETIC_URL = "https://hooks.example.invalid/synthetic"
SYNTHETIC_SECRET = "whsec_" + "synthetic_value"
SCOPED_FOLDER = "/botfleet-housekeeper-webhook"

VALUES = {
    "BOTFLEET_HOUSEKEEPER_WEBHOOK_URL": SYNTHETIC_URL,
    "BOTFLEET_HOUSEKEEPER_WEBHOOK_SECRET": SYNTHETIC_SECRET,
}
#  A name in FAILED gets that HTTP status instead of 200.  A name in HANG
#  makes the server stall past the client's timeout.  A name in TRUNCATED
#  gets a Content-Length that promises more than the server writes.
FAILED = {}
HANG = set()
TRUNCATED = set()
REQUESTS = []
AUTHORIZATIONS = []


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - the stdlib name
        REQUESTS.append(self.path)
        AUTHORIZATIONS.append(self.headers.get("Authorization", ""))
        query = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
        folder = (query.get("secretPath") or [""])[0]
        if folder != SCOPED_FOLDER:
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        name = self.path.split("?")[0].rsplit("/", 1)[-1]
        if name in HANG:
            time.sleep(5)
        status = FAILED.get(name, 200)
        if status != 200:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps(
            {"secret": {"secretKey": name, "secretValue": VALUES.get(name, "")}}
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        if name in TRUNCATED:
            self.send_header("Content-Length", str(len(body) + 64))
            self.end_headers()
            self.wfile.write(body[:8])
            self.wfile.flush()
            self.close_connection = True
            return
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
mod.INFISICAL_API = "http://127.0.0.1:%d/api" % server.server_address[1]

scratch = pathlib.Path(tempfile.mkdtemp(prefix="mrw-status-"))
# The keychain read is faked with the stand-in for `security`, so the test
# exercises the real argument list and the real exit-code mapping and never
# touches the owner's keychain.
mod.SECURITY_BIN = os.environ["FAKE_SECURITY"]
os.environ["FAKE_SECURITY_VALUE"] = SYNTHETIC_TOKEN

ENV_KEYS = (
    "BOTFLEET_HOUSEKEEPER_WEBHOOK_URL",
    "BOTFLEET_HOUSEKEEPER_WEBHOOK_SECRET",
    "GROK_BOT_HOUSEKEEPER_WEBHOOK_URL",
    "GROK_BOT_HOUSEKEEPER_WEBHOOK_SECRET",
)
saved_env = {key: os.environ.pop(key, None) for key in ENV_KEYS}
os.environ["INFISICAL_FLEET_OPS_PROJECT_ID"] = "00000000-0000-4000-8000-000000000099"


def clear_env():
    for key in ENV_KEYS:
        os.environ.pop(key, None)


try:
    # 1. No such item in the keychain is a MISSING TOKEN, not "no valid
    #    urls/secrets found" about everything.
    os.environ["FAKE_SECURITY_MODE"] = "missing"
    token, status = mod._service_token_status()
    assert token == "", token
    assert status == "no-token", status

    # 2. A keychain that refuses the read says so, because a locked keychain
    #    and an absent token are different problems with different fixes.
    os.environ["FAKE_SECURITY_MODE"] = "locked"
    token, status = mod._service_token_status()
    assert token == "", token
    assert status == "keychain-locked", status

    # 3. An item that is there but cannot be read is its own outcome too.
    os.environ["FAKE_SECURITY_MODE"] = "unreadable"
    token, status = mod._service_token_status()
    assert token == "", token
    assert status == "token-unreadable", status

    # 4. The item reads.
    os.environ["FAKE_SECURITY_MODE"] = "ok"
    token, status = mod._service_token_status()
    assert token == SYNTHETIC_TOKEN, token
    assert status == "ok", status

    # 4a. The value-only view of the same read agrees, and a locked keychain
    #     still yields no token at all.
    assert mod._service_token() == SYNTHETIC_TOKEN
    os.environ["FAKE_SECURITY_MODE"] = "locked"
    assert mod._service_token() == ""
    os.environ["FAKE_SECURITY_MODE"] = "ok"

    # 4. Every refusal on the Infisical side is told apart.
    for http_status, expected in ((404, "absent"), (403, "forbidden"), (500, "http-500")):
        FAILED["BOTFLEET_HOUSEKEEPER_WEBHOOK_URL"] = http_status
        value, status = mod._infisical_get_status(
            "BOTFLEET_HOUSEKEEPER_WEBHOOK_URL", SCOPED_FOLDER, SYNTHETIC_TOKEN
        )
        assert value == "", (http_status, value)
        assert status == expected, (http_status, status)
    FAILED.clear()

    # 5. A truncated response is its own outcome.
    TRUNCATED.add("BOTFLEET_HOUSEKEEPER_WEBHOOK_URL")
    value, status = mod._infisical_get_status(
        "BOTFLEET_HOUSEKEEPER_WEBHOOK_URL", SCOPED_FOLDER, SYNTHETIC_TOKEN
    )
    assert value == "", value
    assert status == "truncated", status
    TRUNCATED.clear()

    # 6. A body that is not the shape the route answers is not silently
    #    accepted as an empty secret.
    FAILED["BOTFLEET_HOUSEKEEPER_WEBHOOK_URL"] = 200
    VALUES["BOTFLEET_HOUSEKEEPER_WEBHOOK_URL"] = ""
    value, status = mod._infisical_get_status(
        "BOTFLEET_HOUSEKEEPER_WEBHOOK_URL", SCOPED_FOLDER, SYNTHETIC_TOKEN
    )
    assert value == "", value
    assert status == "bad-output", status
    VALUES["BOTFLEET_HOUSEKEEPER_WEBHOOK_URL"] = SYNTHETIC_URL
    FAILED.clear()

    # 7. A timeout is retried ONCE and then says "timeout".  It must not be
    #    reported as an absent key:  that is the failure that made the
    #    2026-11-04 run skip a delivery it had the credentials for.
    mod.INFISICAL_TIMEOUT = 0.25
    mod.INFISICAL_RETRY_SEC = 0
    HANG.add("BOTFLEET_HOUSEKEEPER_WEBHOOK_URL")
    REQUESTS.clear()
    value, status = mod._infisical_get_status(
        "BOTFLEET_HOUSEKEEPER_WEBHOOK_URL", SCOPED_FOLDER, SYNTHETIC_TOKEN
    )
    assert value == "", value
    assert status == "timeout", status
    assert len(REQUESTS) == 2, (
        "a timeout must be retried exactly once, saw %d requests" % len(REQUESTS)
    )
    HANG.clear()
    mod.INFISICAL_TIMEOUT = 15
    mod.INFISICAL_RETRY_SEC = 2

    # 8. Where the credentials came from, per wake.
    clear_env()
    REQUESTS.clear()
    hooks, notes = mod.load_webhooks_status()
    assert [name for name, _, _ in hooks] == ["BotFleet"], hooks
    assert "BotFleet=ok" in notes, notes
    assert "GrokBot=env-absent" in notes, notes
    assert len(REQUESTS) == 2, REQUESTS

    # 9. The plain list form still works and still costs two requests:  the
    #    status form is an addition, not a replacement.
    REQUESTS.clear()
    hooks = mod.load_webhooks()
    assert isinstance(hooks, list), type(hooks)
    assert hooks == [("BotFleet", SYNTHETIC_URL, SYNTHETIC_SECRET)], hooks
    assert len(REQUESTS) == 2, REQUESTS

    # 10. The environment wins, and says so.
    clear_env()
    os.environ["BOTFLEET_HOUSEKEEPER_WEBHOOK_URL"] = SYNTHETIC_URL
    os.environ["BOTFLEET_HOUSEKEEPER_WEBHOOK_SECRET"] = SYNTHETIC_SECRET
    REQUESTS.clear()
    _url, _secret, status = mod._read_webhook_status(
        SCOPED_FOLDER,
        "BOTFLEET_HOUSEKEEPER_WEBHOOK_URL",
        "BOTFLEET_HOUSEKEEPER_WEBHOOK_SECRET",
    )
    assert status == "env", status
    assert not REQUESTS, REQUESTS

    # 11. A pair split across the environment and Infisical says both.
    clear_env()
    os.environ["BOTFLEET_HOUSEKEEPER_WEBHOOK_URL"] = SYNTHETIC_URL
    REQUESTS.clear()
    _url, _secret, status = mod._read_webhook_status(
        SCOPED_FOLDER,
        "BOTFLEET_HOUSEKEEPER_WEBHOOK_URL",
        "BOTFLEET_HOUSEKEEPER_WEBHOOK_SECRET",
    )
    assert status == "env+infisical", status
    assert len(REQUESTS) == 1, REQUESTS

    # 11a. The value-only view of the same read agrees, and drops the
    #      status.
    url, secret = mod._read_webhook(
        SCOPED_FOLDER,
        "BOTFLEET_HOUSEKEEPER_WEBHOOK_URL",
        "BOTFLEET_HOUSEKEEPER_WEBHOOK_SECRET",
    )
    assert url == SYNTHETIC_URL, url
    assert secret == SYNTHETIC_SECRET, secret
    clear_env()

    # 12. Neither the token nor the webhook values are ever printed, and the
    #     notes carry status tokens only.
    REQUESTS.clear()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        mod.load_webhooks_status()
    printed = out.getvalue()
    assert SYNTHETIC_TOKEN not in printed, printed
    assert SYNTHETIC_URL not in printed, printed
    assert SYNTHETIC_SECRET not in printed, printed

    # 13. The old vague line is gone, and the provenance line is there.
    source = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
    assert "webhooks skipped: no valid urls/secrets found" not in source, (
        "the old line reported every failure as missing credentials")
    assert "webhook credentials:" in source, (
        "the watcher must log where the credentials came from")

    # 14. The webhook url carries a token in its path, so no log line may
    #     interpolate a url or a secret.  The secret LENGTH is fine:  it
    #     says how much was sent without saying what it was.
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if "log(" not in stripped and "print(" not in stripped:
            continue
        for banned in ("{url}", "{secret}", "{bf_url}", "{gb_url}", "{bf_secret}", "{gb_secret}"):
            assert banned not in stripped, f"a log line interpolates {banned}"
    assert "secret_len={len(secret)}" in source, (
        "a failed webhook call must log the secret LENGTH, never the secret")
finally:
    for key, value in saved_env.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    server.shutdown()
    server.server_close()
    shutil.rmtree(scratch, ignore_errors=True)
print("webhook credential status behaviour ok")
PY
echo OK
