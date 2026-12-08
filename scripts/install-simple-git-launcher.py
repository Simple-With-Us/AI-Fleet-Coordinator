#!/usr/bin/env python3
"""Activate the standalone push client on this Mac, and record the activation in the receipt.

The builder (scripts/build-push-client-release.py) builds and refuses to install.  Its own
docstring says "Never install it", and it writes a receipt with `state: UNREVIEWED_NOT_INSTALLED`
and `activation_performed: false`.  That is what a build-only tool should write, and it stays that
way.

This is the companion activator, and it is what a managed install entry runs.  It takes the
builder's bytes, verifies every candidate file against the commit those bytes came from, publishes
the release, records the rollback pointer, switches the launcher, and reads the launcher back.  The
receipt's `state` and `activation_performed` fields are written HERE, by the code that did the
activation, so a receipt that claims an activation is always a receipt a tool wrote.  A person who
edits the receipt by hand breaks that property, and this script refuses to work with a release
whose bytes do not match its commit.

Nothing here reads a credential.  The only paths this writes are the launcher share directory and
the launcher path itself.

  python3 -I scripts/install-simple-git-launcher.py --repo DIR [--home DIR] [--commit SHA]
  python3 -I scripts/install-simple-git-launcher.py --repo DIR --status
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

GIT = "/usr/bin/git"
RECEIPT = "push-release-manifest.json"
RELEASE_PREFIX = "afc-main-"
HEX40 = re.compile(r"[0-9a-f]{40}")
STEP_TIMEOUT = 60

_spec = importlib.util.spec_from_file_location(
    "push_builder", Path(__file__).with_name("build-push-client-release.py")
)
_builder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_builder)

CLIENT_FILES = tuple(_builder.CLIENT_FILES)


class Failed(Exception):
    """A refusal.  The live launcher is left as it was."""


def git_text(repo: Path, *args: str) -> str:
    result = subprocess.run(
        [GIT, "-C", str(repo), *args], capture_output=True, text=True, timeout=60, check=False
    )
    if result.returncode != 0:
        raise Failed(f"git {' '.join(args[:2])} failed")
    return result.stdout


def git_bytes(repo: Path, *args: str) -> bytes:
    result = subprocess.run(
        [GIT, "-C", str(repo), *args], capture_output=True, timeout=60, check=False
    )
    if result.returncode != 0:
        raise Failed(f"git {' '.join(args[:2])} failed")
    return result.stdout


def private_dir(path: Path) -> None:
    """Create PATH, and every missing parent, with owner-only permissions.

    An existing directory keeps its own mode; only what this creates is private.  A symlinked
    path is refused rather than followed, so a link cannot redirect what this writes.
    """
    missing: list[Path] = []
    probe = path
    while not probe.exists() and not probe.is_symlink():
        missing.append(probe)
        if probe.parent == probe:
            break
        probe = probe.parent
    if probe.is_symlink():
        raise Failed(f"{probe} is a symlink; refusing to use it")
    for directory in reversed(missing):
        directory.mkdir(mode=0o700)
        os.chmod(directory, 0o700)


def share_dir(home: Path) -> Path:
    return home / ".local" / "share" / "simple-git"


def launcher_path(home: Path) -> Path:
    return home / ".local" / "bin" / "simple-git"


def release_name(commit: str) -> str:
    """The release directory name for a commit.  Deterministic, so a repeated run at the same
    commit finds its own release instead of building a second one."""
    return f"{RELEASE_PREFIX}{commit}"


def release_commit(release: Path) -> str | None:
    """The commit a release was built from, read back from its deterministic directory name.

    None when the directory does not carry a commit, so a directory this tool did not name is
    never mistaken for one of its own releases.
    """
    if not release.name.startswith(RELEASE_PREFIX):
        return None
    commit = release.name[len(RELEASE_PREFIX) :]
    return commit if HEX40.fullmatch(commit) else None


def pointer_tag(commit: str) -> str:
    """The rollback pointer's suffix.  One pointer per activated commit."""
    return f"pmain{commit[:8]}"


def expected_files(repo: Path, commit: str) -> dict[str, tuple[str, int]]:
    """(sha256, mode) for every client file at COMMIT, read from the git objects."""
    out: dict[str, tuple[str, int]] = {}
    for name in CLIENT_FILES:
        entry = git_text(repo, "ls-tree", commit, "--", name).split()
        if len(entry) < 4 or entry[1] != "blob" or entry[0] not in ("100644", "100755"):
            raise Failed(f"not a regular committed file: {name}")
        data = git_bytes(repo, "cat-file", "blob", entry[2])
        mode = 0o755 if entry[0] == "100755" else 0o644
        out[name] = (_builder.digest(data), mode)
    return out


def verify_release(release: Path, repo: Path, commit: str) -> dict[str, str]:
    """Check every client file in RELEASE against COMMIT: the bytes and the mode.

    This runs before anything live changes.  A release that does not match its commit is refused,
    and the launcher keeps running what it ran before.
    """
    expected = expected_files(repo, commit)
    digests: dict[str, str] = {}
    for name in CLIENT_FILES:
        path = release / name
        if path.is_symlink() or not path.is_file():
            raise Failed(f"release file is missing or a link: {name}")
        want_sha, want_mode = expected[name]
        got = _builder.digest(path.read_bytes())
        if got != want_sha:
            raise Failed(f"release bytes differ from {commit}: {name}")
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode != want_mode:
            raise Failed(f"release mode differs from {commit}: {name} ({mode:o} != {want_mode:o})")
        digests[name] = got
    return digests


def publish(repo: Path, commit: str, release: Path) -> None:
    """Build the release with the builder's own byte-pinned path."""
    private_dir(release.parent)
    if release.exists() or release.is_symlink():
        raise Failed(f"release already exists: {release}")
    try:
        _builder.build_from_repo(repo, commit, release)
    except Exception as exc:  # noqa: BLE001  any builder refusal must leave nothing behind
        if release.exists():
            shutil.rmtree(release, ignore_errors=True)
        raise Failed(f"the builder refused this release: {exc}") from None


def discard_candidate(release: Path, launcher: Path) -> None:
    """Remove a candidate that does not match its commit, so the next run rebuilds it.

    A release the live launcher is running from is left alone: removing it would break the
    launcher, and the next run refuses it again with the launcher untouched.
    """
    live = current_target(launcher)
    if live is not None and live.startswith(str(release)):
        return
    if release.is_symlink():
        release.unlink()
    elif release.exists():
        shutil.rmtree(release, ignore_errors=True)


def write_receipt(release: Path, commit: str, digests: dict[str, str], note: str) -> dict:
    """Write the activation receipt.  This tool is the only writer of these fields."""
    receipt = {
        "source_commit": commit,
        "activation_performed": True,
        "files": digests,
        "state": "ACTIVE",
        "note": note,
    }
    _builder.atomic_write(release / RECEIPT, (json.dumps(receipt, indent=2) + "\n").encode(), 0o644)
    return receipt


def receipt_state(release: Path) -> dict:
    try:
        data = json.loads((release / RECEIPT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def replace_symlink(link: Path, target: Path) -> None:
    """Point LINK at TARGET, atomically."""
    private_dir(link.parent)
    tmp = link.with_name(link.name + ".fleet-launcher.tmp")
    if tmp.exists() or tmp.is_symlink():
        tmp.unlink()
    tmp.symlink_to(target)
    os.replace(tmp, link)


def current_target(launcher: Path) -> str | None:
    """What the launcher runs now: the resolved symlink, the file itself, or nothing."""
    if launcher.is_symlink():
        return os.path.realpath(launcher)
    if launcher.exists():
        return str(launcher)
    return None


def launcher_state(launcher: Path) -> tuple[str, str | None, int]:
    """What the launcher is now: a symlink, a regular file, or nothing.

    The regular-file case carries the file's mode, so a restore puts back the file it was.
    """
    if launcher.is_symlink():
        return ("symlink", os.path.realpath(launcher), 0)
    if launcher.exists():
        return ("file", str(launcher), stat.S_IMODE(launcher.stat().st_mode))
    return ("none", None, 0)


def restore_launcher(
    launcher: Path, state: tuple[str, str | None, int], backup: Path | None
) -> None:
    """Put the launcher back the way it was."""
    kind, value, mode = state
    if kind == "none":
        if launcher.is_symlink() or launcher.exists():
            launcher.unlink()
        return
    if kind == "file":
        # The original was a regular file, so put the file back.  A symlink to the launcher
        # itself would be a loop, and a symlink to the backup would not be the file.
        if launcher.is_symlink() or launcher.exists():
            launcher.unlink()
        if backup is not None and backup.is_file():
            shutil.copy2(backup, launcher)
            os.chmod(launcher, mode or 0o755)
        return
    replace_symlink(launcher, Path(value))


def remove_pointer(pointer: Path) -> None:
    """Remove a rollback pointer if it is there."""
    if pointer.is_symlink() or pointer.exists():
        pointer.unlink()


def prior_target(share: Path, tag: str, candidate: Path) -> Path | None:
    """The target the launcher ran before CANDIDATE, from this activation's own record.

    The pointer for this commit is written before the switch, so an activation that was
    interrupted after the switch still names the target that was live before it.  Only that
    pointer counts: the shared pointer is refreshed by every activation and is never cleared, so
    it can name a release from an earlier era that was never the live target here.  A pointer
    that names the candidate itself, or a target that is no longer there, is not a prior target.
    """
    pointer = share / f"previous-simple-git-target.{tag}"
    if not pointer.is_symlink():
        return None
    resolved = Path(os.path.realpath(pointer))
    if resolved == candidate or not resolved.exists():
        return None
    return resolved


def restore_prior(launcher: Path, share: Path, tag: str, prior: Path) -> None:
    """Put the launcher back on the target that was live before an interrupted switch.

    A launcher that was a regular file before the switch is put back as that file: the backup the
    switch made is a copy of it, and a symlink to the copy is not the file the owner had.  A
    launcher that was a symlink goes back to pointing at the same target.
    """
    backup = share / f"previous-simple-git-target.{tag}.backup"
    if prior == backup:
        if launcher.is_symlink() or launcher.exists():
            launcher.unlink()
        shutil.copy2(prior, launcher)
        return
    replace_symlink(launcher, prior)


def interrupted_release(launcher: Path, share: Path) -> tuple[Path, str] | None:
    """The release the launcher runs and the commit it was built from.

    None when the launcher does not run a release of this share, or names a directory that does
    not carry its commit.  A launcher that runs anything else is not this tool's business.
    """
    if not launcher.is_symlink():
        return None
    resolved = Path(os.path.realpath(launcher))
    releases = Path(os.path.realpath(share / "releases"))
    try:
        relative = resolved.relative_to(releases)
    except ValueError:
        return None
    parts = relative.parts
    if len(parts) != 3 or parts[1] != "scripts" or parts[2] != "simple-git":
        return None
    release = releases / parts[0]
    commit = release_commit(release)
    if commit is None:
        return None
    return release, commit


def repair_interrupted(launcher: Path, share: Path, candidate: Path, commit: str) -> dict:
    """Put the launcher back on the target that was live before an interrupted switch.

    The pointer for this commit was written before the switch, so it names the target that was
    live before the interrupted activation.  When there was no such target, the launcher did not
    exist before it, and it goes back to being absent.
    """
    tag = pointer_tag(commit)
    prior = prior_target(share, tag, candidate)
    if prior is not None:
        restore_prior(launcher, share, tag, prior)
        return {"target": str(prior), "removed": False}
    if launcher.is_symlink() or launcher.exists():
        launcher.unlink()
    return {"target": None, "removed": True}


def launcher_runs(launcher: Path) -> dict:
    """Run the activated launcher, so the receipt is written only after it runs.

    The managed unit runs the same check as its smoke test.  Running it here means a launcher
    that cannot run never gets a receipt that says it is active, whichever order the engine
    runs the two in.

    The output goes to a scratch file, never to a pipe buffered in memory:  a candidate
    launcher that writes without stopping would otherwise exhaust memory before
    STEP_TIMEOUT fires.  Only the last bytes are read back, for the failure message.
    """
    try:
        with tempfile.TemporaryFile() as sink:
            result = subprocess.run(
                [str(launcher), "--help"],
                stdout=sink,
                stderr=subprocess.STDOUT,
                timeout=STEP_TIMEOUT,
                check=False,
            )
            sink.seek(0, os.SEEK_END)
            sink.seek(max(0, sink.tell() - 4096))
            tail_bytes = sink.read()
    except (OSError, subprocess.SubprocessError) as exc:
        raise Failed(f"the activated launcher could not run: {type(exc).__name__}") from None
    if result.returncode != 0:
        tail = tail_bytes.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        raise Failed(f"the activated launcher exited {result.returncode}: {tail[0][:160]}")
    return {"exit": result.returncode}


def readback(launcher: Path, release: Path) -> dict:
    """Read the normal launcher back: it must resolve to this release and run."""
    if not launcher.is_symlink():
        raise Failed("the launcher is not a symlink after the switch")
    resolved = Path(os.path.realpath(launcher))
    expected = Path(os.path.realpath(release / "scripts" / "simple-git"))
    if resolved != expected:
        raise Failed(f"the launcher reads back as {resolved}, not {expected}")
    if not os.access(resolved, os.X_OK):
        raise Failed("the activated launcher is not executable")
    return {"launcher": str(launcher), "resolved": str(resolved)}


def activate(repo: Path, home: Path, commit: str | None) -> dict:
    # A home reached through a symlink would make the readback compare two different paths.
    home = Path(os.path.realpath(home))
    share = share_dir(home)
    launcher = launcher_path(home)
    releases = share / "releases"
    commit = commit or git_text(repo, "rev-parse", "HEAD").strip()
    if not HEX40.fullmatch(commit):
        raise Failed("commit must be a full 40-hex sha")
    release = releases / release_name(commit)
    tag = pointer_tag(commit)
    target = release / "scripts" / "simple-git"
    note = (
        f"activated by scripts/install-simple-git-launcher.py from {repo} at {commit}; "
        f"rollback = repoint {launcher} to previous-simple-git-target.{tag}"
    )

    kind, previous, mode = launcher_state(launcher)

    if previous is None:
        # No target was live before this activation, so this commit's pointer is cleared:  a
        # record left by an earlier activation of the same commit is not a prior target, and a
        # later recovery must not mistake it for one.
        remove_pointer(share / f"previous-simple-git-target.{tag}")

    if not release.exists():
        publish(repo, commit, release)
    # Bytes and modes first, before anything live changes.
    try:
        digests = verify_release(release, repo, commit)
    except Failed:
        # A candidate that does not match its commit is unusable.  Remove it, so the next run
        # rebuilds it instead of refusing the same broken candidate forever.
        discard_candidate(release, launcher)
        raise

    if kind == "symlink" and previous == os.path.realpath(target):
        # The launcher already runs this release.  Either an earlier activation finished and only
        # its receipt is missing, or an activation was interrupted after the switch and before the
        # check below.  The check runs first either way: a candidate that cannot run never gets a
        # receipt that says it is active, and the launcher goes back to the target that was live
        # before the interrupted switch.
        if receipt_state(release).get("state") == "ACTIVE":
            return {"status": "already-current", "commit": commit, "release": str(release)}
        try:
            launcher_runs(launcher)
        except Failed:
            repair_interrupted(launcher, share, Path(os.path.realpath(target)), commit)
            raise
        write_receipt(release, commit, digests, note)
        return {"status": "receipt-repaired", "commit": commit, "release": str(release)}

    backup: Path | None = None
    rollback_target: Path | None = None
    if previous is not None:
        if kind == "file":
            # The switch replaces a regular-file launcher, so keep a copy of it: a pointer back
            # to the launcher path would resolve to the new release, and a restore that linked
            # the launcher to itself would be a loop.
            backup = share / f"previous-simple-git-target.{tag}.backup"
            private_dir(share)
            shutil.copy2(launcher, backup)
            rollback_target = backup
        else:
            rollback_target = Path(previous)
        # Record the rollback target before the switch, so a failed switch still has a record.
        replace_symlink(share / f"previous-simple-git-target.{tag}", rollback_target)
        replace_symlink(share / "previous-simple-git-target", rollback_target)

    try:
        replace_symlink(launcher, target)
        readback(launcher, release)
        launcher_runs(launcher)
        # The receipt is written only after the activation actually happened, and only after
        # the launcher runs, so a receipt never claims more than what happened.
        write_receipt(release, commit, digests, note)
        receipt = receipt_state(release)
        if receipt.get("state") != "ACTIVE" or receipt.get("activation_performed") is not True:
            raise Failed("the receipt does not record the activation")
    except Exception:
        restore_launcher(launcher, (kind, previous, mode), backup)
        raise
    return {
        "status": "activated",
        "commit": commit,
        "release": str(release),
        "launcher": str(launcher),
        "previous": previous,
        "rollback_pointer": str(share / f"previous-simple-git-target.{tag}"),
    }


def recover(home: Path) -> dict:
    """Repair a launcher left pointing at a candidate that was never activated.

    An activation interrupted after the switch leaves the launcher pointing at a release with no
    receipt.  When that release cannot run, the launcher goes back to the target that was live
    before the interrupted switch, or away entirely when there was none.

    This runs before the managed engine takes its backup, so the snapshot holds a known-good
    state and the ordinary rollback restores that state instead of the interrupted one.
    """
    home = Path(os.path.realpath(home))
    share = share_dir(home)
    launcher = launcher_path(home)
    found = interrupted_release(launcher, share)
    if found is None:
        return {"status": "nothing-to-recover", "launcher": str(launcher)}
    release, commit = found
    if receipt_state(release).get("state") == "ACTIVE":
        # The candidate is activated and recorded, so there is nothing to repair.
        return {"status": "nothing-to-recover", "launcher": str(launcher), "release": str(release)}
    try:
        launcher_runs(launcher)
    except Failed:
        pass
    else:
        # The candidate runs; only its receipt is missing, and the next activation writes it.
        return {"status": "nothing-to-recover", "launcher": str(launcher), "release": str(release)}
    repaired = repair_interrupted(launcher, share, Path(os.path.realpath(launcher)), commit)
    return {
        "status": "repaired",
        "launcher": str(launcher),
        "release": str(release),
        "commit": commit,
        **repaired,
    }


def status(home: Path) -> dict:
    home = Path(os.path.realpath(home))
    share = share_dir(home)
    launcher = launcher_path(home)
    releases = share / "releases"
    out: dict = {
        "launcher": str(launcher),
        "target": current_target(launcher),
        "releases": sorted(p.name for p in releases.iterdir()) if releases.is_dir() else [],
    }
    pointer = share / "previous-simple-git-target"
    out["rollback_pointer"] = str(pointer)
    out["rollback_target"] = os.path.realpath(pointer) if pointer.is_symlink() else None
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--home", default=str(Path.home()))
    ap.add_argument("--commit")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--recover", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.status:
            result = status(Path(args.home))
        elif args.recover:
            result = recover(Path(args.home))
        else:
            result = activate(Path(args.repo), Path(args.home), args.commit)
    except (Failed, OSError, ValueError) as exc:
        print(f"install-simple-git-launcher: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
