#!/usr/bin/python3 -I
"""Keep the Fleet RAG jobs' own checkout of AI-Fleet-Coordinator at a verified origin/main.

The nightly and incremental units run nightly_job.py from FLEET_RAG_CHECKOUT.  That directory
belongs to those jobs alone:  no agent works in it, it is outside the Code root, and code-main-sync
never sees it.  This step runs before each start (ExecStartPre) and reads no credential.  It fetches
refs/remotes/origin/main from local clones that other host jobs already keep fresh
(FLEET_RAG_PIN_SOURCES, colon-separated), keeps the sources whose last fetch is recent, picks the
newest commit, and moves the job checkout forward to it, detached.

Default sources:  $FLEET_CODE_ROOT/AI-Fleet-Coordinator (code-main-sync, every 10 minutes while it is
on main) and $HOME/.local/share/fleet-cli/repo (fleet-cli-git-update, on each merge and hourly).  A
shared tree that an agent moved to a topic branch stops fetching, ages out, and is ignored.

Refusals exit 1 and move nothing:
  shared-checkout     FLEET_RAG_CHECKOUT is inside the Code root or is one of the sources
  no-fresh-source     no source fetched origin within FLEET_RAG_PIN_MAX_AGE_H hours (default 30)
  sources-diverged    two fresh sources name origin/main commits and neither contains the other
  dirty-checkout      the job checkout has tracked or untracked changes (ignored files are fine)
  not-fast-forward    the target does not contain the current HEAD (this step never rolls back)

Exit 0 when HEAD is at the target.  The receipt is $HOME/.local/state/fleet-rag-nightly/pin.json.
Standard library only, so the host runs an installed copy:
  install -m 0755 scripts/fleet_rag/pin_checkout.py ~/.local/libexec/fleet-rag-pin-checkout
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO_SLUG = "simple-with-us/ai-fleet-coordinator"
DEFAULT_MAX_AGE_H = 30.0
GIT_TIMEOUT = 300


class PinError(RuntimeError):
    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def git(repo: Path, *args: str, check: bool = True) -> tuple[int, str]:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT,
        check=False,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"},
    )
    if check and proc.returncode != 0:
        raise PinError("git-failed", f"git {args[0]}: {(proc.stderr or '').strip()[:200]}")
    return proc.returncode, proc.stdout.strip()


def _slug(url: str) -> str:
    text = url.strip().lower().rstrip("/")
    text = text.removesuffix(".git")
    return text


def default_sources(env: dict) -> list[Path]:
    raw = (env.get("FLEET_RAG_PIN_SOURCES") or "").strip()
    if raw:
        return [Path(item) for item in raw.split(":") if item.strip()]
    home = Path(env.get("HOME") or str(Path.home()))
    out = []
    code_root = (env.get("FLEET_CODE_ROOT") or "").strip()
    if code_root:
        out.append(Path(code_root) / "AI-Fleet-Coordinator")
    out.append(home / ".local" / "share" / "fleet-cli" / "repo")
    return out


def max_age_s(env: dict) -> float:
    raw = (env.get("FLEET_RAG_PIN_MAX_AGE_H") or "").strip()
    try:
        hours = float(raw) if raw else DEFAULT_MAX_AGE_H
    except ValueError:
        hours = DEFAULT_MAX_AGE_H
    return max(1.0, min(hours, 24.0 * 14)) * 3600.0


def source_state(path: Path, now: float, limit_s: float, slug: str) -> dict:
    """What one source offers:  its origin/main commit and how old its last fetch is."""
    row: dict = {"path": str(path), "usable": False}
    if not (path / ".git").exists():
        row["reason"] = "missing"
        return row
    code, url = git(path, "remote", "get-url", "origin", check=False)
    if code != 0 or not _slug(url).endswith(slug):
        row["reason"] = "not-afc-origin"
        return row
    code, sha = git(
        path, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main^{commit}", check=False
    )
    if code != 0 or not sha:
        row["reason"] = "no-origin-main"
        return row
    code, gitdir = git(path, "rev-parse", "--absolute-git-dir", check=False)
    try:
        age = now - (Path(gitdir) / "FETCH_HEAD").stat().st_mtime
    except OSError:
        row["reason"] = "never-fetched"
        return row
    row.update({"sha": sha, "fetch_age_s": int(age)})
    if age > limit_s:
        row["reason"] = "stale"
        return row
    row["usable"] = True
    return row


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def pin(env: dict, *, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    raw = (env.get("FLEET_RAG_CHECKOUT") or "").strip()
    if not raw:
        raise PinError("checkout-unset")
    checkout = Path(raw)
    sources = default_sources(env)
    code_root = (env.get("FLEET_CODE_ROOT") or "").strip()
    if code_root and _inside(checkout, Path(code_root)):
        raise PinError("shared-checkout", str(checkout))
    for src in sources:
        if _inside(checkout, src) or _inside(src, checkout):
            raise PinError("shared-checkout", str(checkout))
    slug = (env.get("FLEET_RAG_PIN_REPO") or REPO_SLUG).strip().lower()
    rows = [source_state(src, now, max_age_s(env), slug) for src in sources]
    fresh = [row for row in rows if row["usable"]]
    receipt: dict = {"checkout": str(checkout), "sources": rows, "at": int(now)}
    if not fresh:
        raise PinError("no-fresh-source", json.dumps(rows))

    if not (checkout / ".git").exists():
        if checkout.parent.is_symlink():
            raise PinError("symlinked-parent", str(checkout.parent))
        checkout.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        subprocess.run(["git", "init", "-q", str(checkout)], check=True, timeout=GIT_TIMEOUT)
        git(checkout, "config", "advice.detachedHead", "false")
        receipt["created"] = True
    else:
        code, status = git(
            checkout, "status", "--porcelain", "--untracked-files=normal", check=False
        )
        if code != 0:
            raise PinError("checkout-unreadable", str(checkout))
        if status:
            raise PinError("dirty-checkout", f"{len(status.splitlines())} changed path(s)")

    for index, row in enumerate(fresh):
        git(
            checkout,
            "fetch",
            "-q",
            "--no-tags",
            row["path"],
            f"+refs/remotes/origin/main:refs/pin/src{index}",
        )
    target = fresh[0]["sha"]
    for row in fresh[1:]:
        other = row["sha"]
        if other == target:
            continue
        if git(checkout, "merge-base", "--is-ancestor", target, other, check=False)[0] == 0:
            target = other
        elif git(checkout, "merge-base", "--is-ancestor", other, target, check=False)[0] != 0:
            raise PinError("sources-diverged", f"{target[:12]} vs {other[:12]}")

    code, head = git(checkout, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", check=False)
    head = head if code == 0 else ""
    receipt["previous"] = head
    if (
        head
        and head != target
        and git(checkout, "merge-base", "--is-ancestor", head, target, check=False)[0] != 0
    ):
        raise PinError("not-fast-forward", f"{head[:12]} -> {target[:12]}")
    receipt["moved"] = head != target
    if head != target:
        git(checkout, "checkout", "-q", "--detach", target)
    git(checkout, "update-ref", "refs/pin/live", target)
    git(checkout, "gc", "--auto", "--quiet", check=False)
    _, verify = git(checkout, "rev-parse", "HEAD")
    if verify != target:
        raise PinError("verify-failed", verify[:12])
    receipt["head"] = target
    receipt["ok"] = True
    return receipt


def receipt_path(env: dict) -> Path:
    raw = (env.get("FLEET_RAG_PIN_RECEIPT") or "").strip()
    if raw:
        return Path(raw)
    home = Path(env.get("HOME") or str(Path.home()))
    return home / ".local" / "state" / "fleet-rag-nightly" / "pin.json"


def write_receipt(path: Path, receipt: dict) -> None:
    if path.parent.is_symlink():
        raise ValueError(f"refusing symlink: {path.parent}")
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    dir_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def main(argv: list[str] | None = None) -> int:
    del argv
    env = dict(os.environ)
    try:
        receipt = pin(env)
    except PinError as exc:
        receipt = {
            "ok": False,
            "reason": exc.reason,
            "detail": exc.detail[:2000],
            "at": int(time.time()),
        }
        sys.stderr.write(f"pin: refused ({exc.reason}) {exc.detail[:500]}\n")
        try:
            write_receipt(receipt_path(env), receipt)
        except OSError:
            pass
        return 1
    write_receipt(receipt_path(env), receipt)
    moved = receipt.get("moved")
    print(
        "pin: "
        + (f"moved {(receipt.get('previous') or 'none')[:12]} -> " if moved else "at ")
        + receipt["head"][:12]
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
