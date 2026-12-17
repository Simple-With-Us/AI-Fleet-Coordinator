#!/usr/bin/env python3
"""Install what this Mac copies out of AI-Fleet-Coordinator, whenever main moves it.

The Mac runs some tools straight from the managed runtime checkout (simple-chat, board, ...), which
simple-tools-runtime-sync.sh keeps on origin/main.  Other tools are COPIES made by an installer or by
hand (recall under ~/apps/fleet-rag, the lane tools, fleet-mode, fleet-bearer-status).  A copy never
follows main by itself.  This script closes that gap deterministically:

  deploy/mac/installs.toml   one entry per copy: the repo paths it comes from (watch), how it is
                             installed (an installer command or an exact file map), the smoke test,
                             and what to back up.  A unit may also declare a prepare command,
                             which runs before the backup is taken.
  run                        for every unit: compare the stamped commit and the live files with the
                             checkout HEAD.  Out of date or drifted: prepare, back up, install,
                             smoke test, stamp.  A failed install or smoke restores the backup,
                             remembers the bad commit and does not retry until main moves.  Every
                             call re-evaluates every unit, so a missed or failed tick is retried by
                             the next one.
  status                     the stamp of every unit (commit, time, result) as JSON.

State: ~/.fleet-deploy/state.json (stamps), ~/.fleet-deploy/backups/<unit>/ (newest 5 kept),
~/.fleet-deploy/deploy.log.  A unit's installer writes nothing outside its own paths.  Each installed
unit also gets <stamp_file> (JSON with the commit) so the installed tool can show what it is.
Never reads credentials.  Python 3.11+, standard library only.

  python3 -I scripts/mac-deploy.py run [--repo DIR] [--home DIR] [--only UNIT] [--dry-run]
  python3 -I scripts/mac-deploy.py status [--home DIR] [--json]
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from pathlib import Path

GIT = "/usr/bin/git"
KEEP_BACKUPS = 5
STEP_TIMEOUT = 90
# No new unit starts after this many seconds into a run, so one run stays under the sync wrapper alarm.
RUN_BUDGET_S = 150


class Failed(Exception):
    pass


class Retryable(Failed):
    """A transient failure (timeout, full disk): restore, then retry after a pause, same commit."""


RETRY_PAUSE_S = 600
MAX_RETRIES = 3


def expand(text: str, home: Path, repo: Path) -> str:
    return text.replace("$HOME", str(home)).replace("$REPO", str(repo))


def state_dir(home: Path) -> Path:
    return home / ".fleet-deploy"


def private_state_dir(home: Path) -> Path:
    """Create ~/.fleet-deploy mode 0700 and refuse a symlinked path."""
    d = state_dir(home)
    if d.is_symlink():
        raise Failed(f"{d} is a symlink; refusing to use it")
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def log(home: Path, message: str) -> None:
    d = private_state_dir(home)
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {message}\n"
    with open(d / "deploy.log", "a", encoding="utf-8") as fh:
        fh.write(line)
    print(message, file=sys.stderr)


def atomic_write(path: Path, text: str) -> None:
    """Temp file in the same directory, fsync, rename over the target, fsync the directory."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def load_state(home: Path) -> dict:
    path = state_dir(home) / "state.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"units": {}}
    if not isinstance(data, dict) or not isinstance(data.get("units"), dict):
        return {"units": {}}
    return data


def save_state(home: Path, state: dict) -> None:
    d = private_state_dir(home)
    atomic_write(d / "state.json", json.dumps(state, indent=2, sort_keys=True) + "\n")


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        [GIT, "-C", str(repo), *args], capture_output=True, text=True, timeout=60, check=False
    )
    if result.returncode != 0:
        raise Failed(f"git {' '.join(args[:2])} failed")
    return result.stdout.strip()


def load_manifest(repo: Path) -> list[dict]:
    path = repo / "deploy" / "mac" / "installs.toml"
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    units = data.get("unit", [])
    seen = set()
    for unit in units:
        uid = unit.get("id", "")
        if not uid or uid in seen:
            raise Failed(f"manifest: missing or duplicate unit id {uid!r}")
        seen.add(uid)
        if type(unit.get("enabled", True)) is not bool:
            raise Failed(f"manifest: invalid enabled for {uid}")
        if uid == "ios-testflight-freshness" or "transaction" in unit:
            if (
                uid != "ios-testflight-freshness"
                or unit.get("transaction") != "installer-owned"
                or any(
                    k in unit
                    for k in ("files", "backup", "snapshot", "stamp_file", "prepare", "env", "cwd")
                )
                or unit.get("installer")
                != [
                    "/bin/bash",
                    "$REPO/scripts/ios-fleet/install-testflight-freshness.sh",
                    "--follow-qualified",
                ]
                or unit.get("smoke")
                != [
                    "/bin/bash",
                    "$REPO/scripts/ios-fleet/install-testflight-freshness.sh",
                    "--follow-qualified",
                ]
            ):
                raise Failed(f"manifest: unsafe installer-owned transaction for {uid}")
        if "installer" not in unit and "files" not in unit:
            raise Failed(f"manifest: unit {uid} has neither installer nor files")
        if not unit.get("smoke"):
            raise Failed(f"manifest: unit {uid} has no smoke test")
        if not unit.get("watch"):
            raise Failed(f"manifest: unit {uid} has no watch paths")
    return units


def file_pairs(unit: dict, home: Path, repo: Path) -> list[tuple[Path, Path, int]]:
    return [
        (repo / f["src"], Path(expand(f["dst"], home, repo)), int(f.get("mode", "0o755"), 8))
        for f in unit.get("files", [])
    ]


def drifted(unit: dict, home: Path, repo: Path) -> list[str]:
    """Exact-copy units: destinations whose bytes differ from the checkout (or are missing)."""
    out = []
    # Installer units have no file map: every expected output (and the stamp) must exist.
    for raw in unit.get("expect", []):
        if not Path(expand(raw, home, repo)).exists():
            out.append(expand(raw, home, repo))
    if unit.get("stamp_file") and not Path(expand(unit["stamp_file"], home, repo)).exists():
        out.append(expand(unit["stamp_file"], home, repo))
    for src, dst, _mode in file_pairs(unit, home, repo):
        try:
            if src.read_bytes() != dst.read_bytes():
                out.append(str(dst))
        except OSError:
            out.append(str(dst))
    return out


def needs_install(unit: dict, entry: dict, head: str, repo: Path, home: Path) -> str | None:
    """Why this unit must install now, or None."""
    if entry.get("bad") == head:
        return None
    if drifted(unit, home, repo):
        return "files differ from the checkout"
    stamped = entry.get("commit")
    if not stamped or not entry.get("ok"):
        return "no successful install stamped"
    try:
        changed = (
            ""
            if stamped == head
            else git(repo, "diff", "--name-only", stamped, head, "--", *unit["watch"])
        )
    except Failed:
        return "stamped commit unknown to this checkout"
    if changed:
        return "watched paths changed"
    return probe_drift(unit, home, repo)


def probe_drift(unit: dict, home: Path, repo: Path) -> str | None:
    """A unit may name a read-only probe.  A non-zero probe means the installed copy drifted
    even though this commit is already stamped, so the next run installs again.

    A probe that cannot be started, or that times out, is not drift: a timeout must not mark
    the commit bad, and a missing probe binary is a manifest error the install step reports.
    """
    cmd = unit.get("probe")
    if not cmd:
        return None
    try:
        run_cmd(cmd, home, repo, unit.get("cwd"), unit.get("env"))
    except Failed as exc:
        return f"probe: {exc}"
    except Retryable:
        return None
    return None


def backup_targets(unit: dict, home: Path, repo: Path) -> list[tuple[Path, bool]]:
    """(path, restore).  "snapshot" paths are shared live configs other tools also edit: they are
    copied for forensics but never restored, so a rollback cannot discard unrelated edits."""
    paths = [(Path(expand(p, home, repo)), True) for p in unit.get("backup", [])]
    paths += [(dst, True) for _s, dst, _m in file_pairs(unit, home, repo)]
    paths += [(Path(expand(p, home, repo)), False) for p in unit.get("snapshot", [])]
    return paths


def make_backup(unit: dict, home: Path, repo: Path) -> Path:
    stamp = time.strftime("%Y%m%dT%H%M%S") + f"-{time.time_ns() % 1_000_000:06d}"
    root = state_dir(home) / "backups" / unit["id"] / stamp
    root.mkdir(parents=True)
    manifest = []
    for i, (target, restore) in enumerate(backup_targets(unit, home, repo)):
        if not (target.exists() or target.is_symlink()):
            manifest.append({"path": str(target), "slot": None, "restore": restore})
            continue
        slot = root / str(i)
        if target.is_dir() and not target.is_symlink():
            shutil.copytree(target, slot, symlinks=True)
        else:
            shutil.copy2(target, slot, follow_symlinks=False)
        manifest.append({"path": str(target), "slot": str(i), "restore": restore})
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    olds = sorted(p for p in root.parent.iterdir() if p.is_dir())
    for old in olds[:-KEEP_BACKUPS]:
        shutil.rmtree(old, ignore_errors=True)
    return root


def restore_backup(root: Path) -> None:
    for item in json.loads((root / "manifest.json").read_text(encoding="utf-8")):
        if not item.get("restore", True):
            continue
        target = Path(item["path"])
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        elif target.exists() or target.is_symlink():
            target.unlink()
        if item["slot"] is None:
            continue
        slot = root / item["slot"]
        target.parent.mkdir(parents=True, exist_ok=True)
        if slot.is_dir() and not slot.is_symlink():
            shutil.copytree(slot, target, symlinks=True)
        else:
            shutil.copy2(slot, target, follow_symlinks=False)


def run_cmd(
    cmd: list[str],
    home: Path,
    repo: Path,
    cwd: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> None:
    argv = [expand(a, home, repo) for a in cmd]
    work = expand(cwd, home, repo) if cwd else str(repo)
    try:
        result = subprocess.run(
            argv,
            cwd=work,
            capture_output=True,
            text=True,
            timeout=STEP_TIMEOUT,
            check=False,
            env={**os.environ, "HOME": str(home), **(extra_env or {})},
        )
    except (FileNotFoundError, PermissionError, NotADirectoryError) as exc:
        # The command itself cannot run (missing or not executable): deterministic, not transient.
        raise Failed(f"{Path(argv[0]).name}: {type(exc).__name__}") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Retryable(f"{Path(argv[0]).name}: {type(exc).__name__}") from None
    if result.returncode != 0:
        tail = (result.stderr or result.stdout).strip().splitlines()[-1:] or [""]
        raise Failed(f"{Path(argv[0]).name} exited {result.returncode}: {tail[0][:160]}")


def write_stamp(unit: dict, head: str, home: Path, repo: Path) -> None:
    stamp = unit.get("stamp_file")
    if not stamp:
        return
    path = Path(expand(stamp, home, repo))
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(
        path,
        json.dumps({"unit": unit["id"], "commit": head, "installed_at": int(time.time())}) + "\n",
    )


def prepare_unit(unit: dict, home: Path, repo: Path) -> None:
    """Run the unit's prepare command before its backup is taken.

    A unit that declares one gets its state repaired first, so the snapshot holds a known-good
    state and the rollback restores that state instead of one an interrupted install left
    behind.  Units that declare none keep the ordinary order: back up, then install.
    """
    cmd = unit.get("prepare")
    if not cmd:
        return
    run_cmd(cmd, home, repo, unit.get("cwd"), unit.get("env"))


def install_unit(unit: dict, head: str, home: Path, repo: Path) -> None:
    for src, dst, mode in file_pairs(unit, home, repo):
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".fleet-deploy.tmp")
        shutil.copyfile(src, tmp)
        os.chmod(tmp, mode)
        os.replace(tmp, dst)
    if "installer" in unit:
        run_cmd(unit["installer"], home, repo, unit.get("cwd"), unit.get("env"))
    run_cmd(unit["smoke"], home, repo, unit.get("cwd"), unit.get("env"))
    write_stamp(unit, head, home, repo)


def run(home: Path, repo: Path, only: str | None, dry: bool) -> int:
    d = private_state_dir(home)

    def interrupted(signum, _frame):
        # SIGALRM from the sync wrapper or SIGTERM: unwind through the install's own except
        # clause so the backup is restored and the state saved, never an orphaned half install.
        raise Retryable(f"interrupted by signal {signum}")

    signal.signal(signal.SIGALRM, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    with open(d / "run.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("another mac-deploy run is active", file=sys.stderr)
            return 0
        return _run_locked(home, repo, only, dry)


def _run_locked(home: Path, repo: Path, only: str | None, dry: bool) -> int:
    head = git(repo, "rev-parse", "HEAD")
    state = load_state(home)
    failures = 0
    started = time.monotonic()
    for unit in load_manifest(repo):
        uid = unit["id"]
        if (only and uid != only) or not unit.get("enabled", True):
            continue
        installer_owned = unit.get("transaction") == "installer-owned"
        entry = state["units"].setdefault(uid, {})
        if not dry and entry.get("retry_after", 0) > time.time():
            continue  # a transient failure is pausing; the next tick after the pause retries
        why = needs_install(unit, entry, head, repo, home)
        if why is None:
            if (
                not dry
                and entry.get("ok")
                and entry.get("commit") != head
                and entry.get("bad") != head
            ):
                entry["commit"] = head  # nothing watched changed: advance the stamp, no install
                write_stamp(unit, head, home, repo)
            continue
        if dry:
            print(f"would install {uid} at {head[:8]}: {why}")
            continue
        if time.monotonic() - started > RUN_BUDGET_S:
            log(home, f"DEFERRED {uid}: run time budget used; the next tick installs it")
            continue
        backup: Path | None = None
        try:
            if not installer_owned:
                prepare_unit(unit, home, repo)
                backup = make_backup(unit, home, repo)
            install_unit(unit, head, home, repo)
        except (Failed, OSError, shutil.Error) as exc:
            # A filesystem error (full disk, permissions) is a failed install like any other:
            # restore, remember the bad commit, and go on to the next unit.
            if installer_owned:
                outcome = "no generic restore; inspect and recover the publisher's transaction"
            elif backup is None:
                outcome = "no backup was made, so nothing was changed"
            else:
                try:
                    restore_backup(backup)
                    outcome = "restored the previous install"
                except (OSError, ValueError) as rexc:
                    outcome = f"RESTORE FAILED ({type(rexc).__name__}); backup at {backup}"
            entry.update({"ok": False, "failed_at": int(time.time()), "error": str(exc)[:200]})
            if not installer_owned and isinstance(exc, (Retryable, OSError, shutil.Error)):
                # Transient: no bad commit, retry after a pause (the install is restored above).
                entry["retry_after"] = int(time.time()) + RETRY_PAUSE_S
                entry["retries"] = (
                    entry.get("retries", 0) + 1 if entry.get("retry_commit") == head else 1
                )
                entry["retry_commit"] = head
                if entry["retries"] >= MAX_RETRIES:
                    entry["bad"] = head  # still failing after repeated tries: park until main moves
                    entry.pop("retry_after", None)
            else:
                entry["bad"] = head
            log(home, f"FAILED {uid} at {head[:8]}: {exc}; {outcome}")
            failures += 1
        else:
            entry.update({"commit": head, "ok": True, "at": int(time.time())})
            entry.pop("bad", None)
            entry.pop("error", None)
            for k in ("retry_after", "retries", "retry_commit"):
                entry.pop(k, None)
            log(home, f"INSTALLED {uid} at {head[:8]} ({why})")
        save_state(home, state)
    if not dry:
        save_state(home, state)
    return 1 if failures else 0


def status(home: Path, as_json: bool) -> int:
    state = load_state(home)
    if as_json:
        print(json.dumps(state, indent=2, sort_keys=True))
    else:
        for uid, e in sorted(state["units"].items()):
            print(f"{uid:<16} {'ok ' if e.get('ok') else 'BAD'} {str(e.get('commit', '-'))[:8]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    r.add_argument("--home", default=str(Path.home()))
    r.add_argument("--only")
    r.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("status")
    s.add_argument("--home", default=str(Path.home()))
    s.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "run":
            return run(Path(a.home), Path(a.repo), a.only, a.dry_run)
        return status(Path(a.home), a.json)
    except (Failed, OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        print(f"mac-deploy: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
