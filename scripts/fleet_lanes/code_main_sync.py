#!/usr/bin/env python3
"""Fast-forward clean clones in the Code root to origin's main branch.  Never touches dirty work.

The shared implementation of the server's `code-main-sync` job and the Mac's existing `code-main-keeper` schedule.  The
Mac's compatibility shell entrypoint delegates here; synchronization behavior is implemented only once.

When the AI-Fleet-Coordinator clone moves, the managed agent config is reconciled from it right away (AFC-370), so a
skill, rule block, hook or MCP registration that lands on main reaches the host without a hand run.

    python3 code_main_sync.py [--dry-run]

Two faults kept the old job failing on every run for days:

  * A stale `.git/index.lock`, left when a process died, makes `git merge --ff-only` exit 1, and `git status`, which takes
    no lock, still reads clean.  So a clean clone failed its fast-forward with nothing to explain it.  A lock older than
    STALE_LOCK_S that no process holds is now cleared.  One that is younger or held stays, and that clone is reported
    as failed.  Removing the lock file loses nothing: git writes the new index there and renames it only on success.
  * git's stderr was thrown away, so `fast-forward exit=1` was all the log said.  It now carries git's first line.

Every fetch requires FLEET_SYNC_RELAY_URL and goes through the relay's read-only `/git/` route as the seat that the bearer names.
A missing or unusable route fails the eligible clone without a direct fetch.  This job never discovers or exports a GitHub credential.

A folder that is not a repo (such as `Docs`) is passed over without a skip count, and a clone with a row in
placement-exceptions.json (such as a service-pinned clone) is left alone with its reason logged.  Those rows use class
`service`.  This job acts on what it reads, so it fails closed:  a row past its expiry still pins the clone, and logs that it
lapsed, because a date passing is no decision to move a service, and a missing or malformed exceptions file fails every clone rather
than moving a pinned one.  A folder with a `.git` that git cannot read is a failure, not a plain folder.  A fast-forward refuses to
overwrite an ignored file.  Roots come from FLEET_CODE_ROOT or the home folder, so no host path is written here.  Exit 1 only if a
clone that should have moved did not.  Python 3.9 safe.  Tests: fleet_lanes/tests/test_code_main_sync.py.

A sweep ends itself before the Mac loop's kill (AFC-957):  it starts no clone once its budget is nearly spent, and
still writes its summary (with `unvisited=N`), its problem record and its stamp, exiting 1 because clones went unchecked.
A reconcile owed by a sweep that was stopped is retried from a marker in the state folder.  The problem clones are
recorded in the state folder whether or not Zulip is configured, with the first untracked paths of a dirty clone named.
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import errno
import fcntl
import json
import math
import os
import re
import shutil
import signal
import stat
import subprocess
import threading
import time
import uuid
from collections.abc import Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

GIT = os.environ.get("FLEET_GIT_SHIM_REAL") or "/usr/bin/git"
TIMEOUT = 120
STALE_LOCK_S = 3600
AGENT_CONFIG_CLONE = "AI-Fleet-Coordinator"
RECONCILE_TIMEOUT_S = 300
# AFC-957:  the loop kills a sweep child only after SWEEP_KILL_S.  That clock starts when the child is launched, so it
# covers the host bootstrap and interpreter start-up (about 100 seconds on a loaded Mac), every clone and the reconcile,
# and it sits well above TIMEOUT plus RECONCILE_TIMEOUT_S.  The sweep ends itself first:  the loop hands the child an
# absolute deadline SWEEP_MARGIN_S before the kill, and a sweep started any other way allows itself SWEEP_BUDGET_S,
# which leaves STARTUP_ALLOWANCE_S of the kill limit for start-up.
SWEEP_KILL_S = 900
SWEEP_MARGIN_S = 60
STARTUP_ALLOWANCE_S = 120
SWEEP_BUDGET_S = SWEEP_KILL_S - SWEEP_MARGIN_S - STARTUP_ALLOWANCE_S
ENV_SWEEP_DEADLINE = "CODE_MAIN_SYNC_DEADLINE"
# Written before the AI-Fleet-Coordinator clone is touched and removed only by a reconcile that succeeded, so a sweep
# killed after that clone moved still reconciles on the next sweep (AFC-370, AFC-957).
RECONCILE_PENDING = "code-main-sync-reconcile-pending.json"
# The last sweep's problem clones, written whether or not Zulip is configured, for the doctor and Muster to read.
PROBLEMS_STATE = "code-main-sync-problems.json"
UNTRACKED_NAMED = 3
# The Mac entrypoint names its append-only log here so the long-lived loop can keep it bounded.
ENV_KEEPER_LOG = "CODE_MAIN_KEEPER_LOG"
LOG_ROTATE_BYTES = 20 * 1024 * 1024
FLEET_OWNERS = {"simple-with-us", "jaywedgeworth22"}
CANONICAL_OWNERS = {"simple-with-us": "Simple-With-Us", "jaywedgeworth22": "Simple-With-Us"}


def log(message: str) -> None:
    print(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {message}", flush=True)


# The sweep's own clock.  Tests replace it, so a deadline is checked without any real waiting.
_clock = time.monotonic
# While a sweep runs, its deadline on `_clock()`;  git calls may run GIT_GRACE_S past it and no further (AFC-957).
_git_deadline: float | None = None
GIT_GRACE_S = 10


def _dirty_reason(status: str) -> str:
    """`dirty (N paths)`, naming the first untracked paths when there are any.  Paths only, never file contents.

    The reason reaches a Zulip post, so each path is set in backticks with any backtick or control character
    removed, and a long one is cut:  a file named like a mention cannot notify anyone.  `git()` strips its output, so
    only the `?? ` lines are read as untracked, and their prefix is always intact.
    """
    lines = [line for line in status.splitlines() if line.strip()]
    count = len(lines)
    reason = f"{count} path{'s' if count != 1 else ''}"
    untracked = [line[3:] for line in lines if line.startswith("?? ")]
    if untracked:
        named = []
        for path in untracked[:UNTRACKED_NAMED]:
            clean = "".join(ch for ch in path if ch != "`" and ord(ch) >= 32 and ord(ch) != 127)
            named.append(f"`{clean[:117] + '...' if len(clean) > 120 else clean}`")
        more = len(untracked) - len(named)
        reason += f", {len(untracked)} untracked: " + ", ".join(named) + (f" and {more} more" if more else "")
    return f"dirty ({reason})"


def _first_line(text: str) -> str:
    """One line of git's stderr, with any URL credential gone."""
    for line in text.splitlines():
        line = line.strip()
        if line:
            words = [w.split("@", 1)[-1] if "://" in w and "@" in w else w for w in line.split()]
            return " ".join(words)[:200]
    return ""


def origin_repo(remote: str) -> str | None:
    """owner/name from any origin form this job accepts, or None when it cannot be read as exactly that."""
    if remote.startswith("git@"):
        host, separator, path = remote[4:].partition(":")
        if not separator:
            return None
    elif "://" in remote:
        parsed = urlsplit(remote)
        try:
            host, path = parsed.hostname or "", parsed.path
        except ValueError:
            return None
    else:
        return None
    if host.casefold() != "github.com":
        return None
    parts = path.strip("/").split("/")
    if len(parts) != 2:
        return None
    owner, name = parts[0], parts[1].removesuffix(".git")
    if not all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}", part) for part in (owner, name)) or ".." in owner + name:
        return None
    # GitHub ignores case, but the relay's seat policy matches it exactly, so a fleet owner is written its canonical way.
    return f"{CANONICAL_OWNERS.get(owner.casefold(), owner)}/{name}"


def relay_fetch_url(env: Mapping[str, str], repo: str) -> str:
    return f"{(env.get('FLEET_SYNC_RELAY_URL') or '').strip().rstrip('/')}/git/{repo}.git"


def relay_git_env(env: Mapping[str, str], remote: str | None = None) -> dict[str, str] | None:
    """The git environment that sends this clone's fetches through the relay as this job's seat, or None when it cannot.

    The clone's exact origin string is what gets rewritten, so an embedded login, a case-variant host or an explicit port
    cannot slip past a list of URL patterns.  FLEET_SYNC_RELAY_URL names the relay.  The bearer is SIMPLE_TOOLS_BEARER when set, else the seat's own owner-only file
    in FLEET_SYNC_BEARER_FILE.  The relay holds the GitHub credential, so this job holds no GitHub token.  The bearer
    travels only in the environment, and git follows no redirect, so it cannot reach another host.
    """
    url = (env.get("FLEET_SYNC_RELAY_URL") or "").strip().rstrip("/")
    bearer = (env.get("SIMPLE_TOOLS_BEARER") or "").strip()
    path = (env.get("FLEET_SYNC_BEARER_FILE") or "").strip()
    if not url or not (bearer or path):
        return None
    # A job-level preflight uses the same validator without a clone-specific rewrite.
    repo = origin_repo(remote) if remote is not None else None
    if remote is not None and repo is None:
        log("relay route: refused, the origin cannot be read as owner/name on GitHub")
        return None
    parsed = urlsplit(url)
    loopback = parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost")
    if not loopback and parsed.scheme != "https":
        log("relay route: refused, the URL is neither https nor loopback")
        return None
    if not bearer:
        try:
            info = os.stat(path)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                log("relay route: refused, the bearer file is not private to this user")
                return None
            raw = Path(path).read_text().strip()
        except (OSError, UnicodeDecodeError) as exc:
            log(f"relay route: bearer file unreadable ({type(exc).__name__})")
            return None
        # A NAME=value line, or the bare value:  a bearer may itself contain `=`, so only an upper-case name counts.
        match = re.fullmatch(r"[A-Z_][A-Z0-9_]*=(.*)", raw, re.DOTALL)
        bearer = match.group(1).strip().strip("\"'") if match else raw
    if not bearer or any(ch.isspace() for ch in bearer):
        log("relay route: refused, the bearer file has no usable value")
        return None
    config = ([
        (f"url.{relay_fetch_url(env, repo)}.insteadOf", remote),
    ] if remote is not None else []) + [
        (f"http.{url}/.extraHeader", f"Authorization: Bearer {bearer}"),
        ("http.followRedirects", "false"),
        ("http.postBuffer", str(8 * 1024 * 1024)),
        ("credential.helper", ""),
    ]
    out = {"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_COUNT": str(len(config))}
    for index, (key, value) in enumerate(config):
        out[f"GIT_CONFIG_KEY_{index}"] = key
        out[f"GIT_CONFIG_VALUE_{index}"] = value
    return out


def _git_timeout(timeout: float) -> float:
    """`timeout`, cut so no git call runs past the sweep's deadline by more than GIT_GRACE_S (AFC-957).

    A clone makes a dozen git calls, each allowed TIMEOUT, so the check before a clone starts cannot bound the clone
    on its own.  Past that line each call gets a second, which leaves the margin before the loop's kill for the
    summary, the alert and the stamp.  Outside a sweep nothing is cut.
    """
    if _git_deadline is None:
        return timeout
    return max(1.0, min(float(timeout), _git_deadline + GIT_GRACE_S - _clock()))


class SweepOutOfTime(Exception):
    """A clone stopped before a write because the sweep's time is nearly spent (AFC-957)."""


# A write (the fast-forward, or repointing main's upstream) starts only with this much of the cut left, so the cut
# never kills git half way through one:  that would leave a lock file and a half-updated tree, a clone the next sweep
# could only skip as dirty.
WRITE_MIN_S = 30


def ensure_time_for_write(repo: Path, what: str) -> None:
    """Raise SweepOutOfTime when a write could not finish inside the sweep's cut.  Outside a sweep it never does."""
    if _git_deadline is None or _git_deadline + GIT_GRACE_S - _clock() >= WRITE_MIN_S:
        return
    log(f"stop {repo.name}: too little of the sweep budget is left to {what};  the next sweep finishes it")
    raise SweepOutOfTime()


def git_full(repo: Path, *args: str, timeout: int = TIMEOUT, extra_env: Mapping[str, str] | None = None) -> tuple[int, str, str]:
    limit = _git_timeout(timeout)
    try:
        result = subprocess.run([GIT, "-C", str(repo), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", timeout=limit, check=False,
                                # Background reads must not refresh the index; required write locks still apply.
                                env={**os.environ, **(extra_env or {}), "GIT_OPTIONAL_LOCKS": "0"})
        return result.returncode, result.stdout.strip(), result.stderr
    except subprocess.TimeoutExpired:
        if limit < timeout:
            # The sweep's cut ended this call, not git being slow on its own, so the clone is unfinished rather
            # than failed:  no failure count, alert or problem for it (AFC-957).
            log(f"stop {repo.name}: the sweep budget ran out during git {args[0] if args else ''}".rstrip())
            raise SweepOutOfTime() from None
        return 124, "", "timed out"
    except OSError as exc:
        return 127, "", str(exc)


def git(repo: Path, *args: str, timeout: int = TIMEOUT) -> tuple[int, str]:
    code, out, _ = git_full(repo, *args, timeout=timeout)
    return code, out


def remote_is_fleet_github(remote: str) -> bool:
    if remote.startswith("git@"):
        host, separator, path = remote[4:].partition(":")
        if not separator:
            return False
    elif "://" in remote:
        parsed = urlsplit(remote)
        host = parsed.hostname or ""
        path = parsed.path
    else:
        return False
    parts = path.strip("/").split("/")
    return len(parts) >= 2 and host.casefold() == "github.com" and parts[0].casefold() in FLEET_OWNERS


def resolve_github_token(env: Mapping[str, str], home: Path) -> str:
    """Retired compatibility hook; credential discovery and environment mutation are disabled."""
    return ""


def lock_is_held(lock: Path) -> bool | None:
    """Whether a process has the lock open.  None means it cannot be told, which never justifies removing it."""
    for tool in ("/usr/bin/lsof", "/usr/sbin/lsof", "/bin/lsof"):
        if not os.access(tool, os.X_OK):
            continue
        try:
            res = subprocess.run([tool, "-t", "--", str(lock)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 text=True, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        return bool(res.stdout.strip())
    return None


def clear_stale_index_lock(repo: Path, now: float, dry_run: bool) -> str:
    """`none`, `cleared`, `would-clear`, or `kept` for a lock this job will not remove."""
    code, git_dir = git(repo, "rev-parse", "--absolute-git-dir")
    if code != 0 or not git_dir:
        return "none"
    lock = Path(git_dir) / "index.lock"
    try:
        age = now - lock.lstat().st_mtime
    except OSError:
        return "none"
    if age < STALE_LOCK_S or lock_is_held(lock) is not False:
        log(f"keep {repo.name}: index.lock is {int(age)}s old and young or possibly held")
        return "kept"
    if dry_run:
        log(f"dry-run {repo.name}: would clear a stale index.lock, {int(age / 3600)}h old")
        return "would-clear"
    try:
        lock.unlink()
    except OSError as exc:
        log(f"keep {repo.name}: index.lock cannot be removed ({exc.strerror})")
        return "kept"
    log(f"cleared {repo.name}: stale index.lock, {int(age / 3600)}h old, held by no process")
    return "cleared"


def checkout_state(repo: Path) -> tuple[str, str, str] | None:
    code, branch = git(repo, "branch", "--show-current")
    if code != 0:
        return None
    code, head = git(repo, "rev-parse", "HEAD")
    if code != 0:
        return None
    code, upstream = git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if code != 0:
        upstream = ""
    return branch, head, upstream


def _exception(repo: Path, env: Mapping[str, str], home: Path, code_root: Path):
    """The exception hit for this clone, in date or not, or None.  Raises when the rows cannot be trusted, which fails the clone."""
    from fleet_lanes import (
        placement as P,  # A missing package fails this clone rather than moving a pinned one.
    )

    class _Roots:
        pass

    roots = _Roots()
    roots.home, roots.code_root = home, code_root
    roots.apps_root = Path(env.get("FLEET_APPS_ROOT") or home / "apps")
    roots.lanes_root = Path(env.get("FLEET_LANES_ROOT") or Path(roots.apps_root) / "lanes")
    roots.case_insensitive = sys.platform == "darwin"
    return P.find_exception((str(repo),), roots, P.load_exceptions_strict(env=env), host=P.host_kind(env))


def repoint_main_upstream(repo: Path) -> bool:
    """Point main at origin/main, whatever it tracked before.

    A clone whose upstream was a remote branch that no longer exists reads its branch state
    with no upstream at all, and the tool could only skip such a clone.  A clone the tool only
    skips never comes back to main, and the doctor points at this tool as the remedy, so the
    remedy has to work.  This writes the branch config the way the operator repaired it by
    hand on Dec 3, 2026:  the remote is origin and the merge ref is refs/heads/main.
    """
    code, _ = git(repo, "config", "branch.main.remote", "origin")
    if code != 0:
        return False
    code, _ = git(repo, "config", "branch.main.merge", "refs/heads/main")
    if code != 0:
        return False
    code, remote = git(repo, "config", "--get", "branch.main.remote")
    if code != 0 or remote.strip() != "origin":
        return False
    code, merge = git(repo, "config", "--get", "branch.main.merge")
    if code != 0 or merge.strip() != "refs/heads/main":
        return False
    return True


def process_repo(repo: Path, dry_run: bool, counters: dict[str, int], *, env: Mapping[str, str], home: Path,
                 code_root: Path, problems: list[tuple[str, str]] | None = None) -> None:
    problems = [] if problems is None else problems
    if repo.is_symlink():
        counters["skipped"] += 1
        log(f"skip {repo.name}: symlink")
        return
    code, top = git(repo, "rev-parse", "--show-toplevel")
    if code != 0:
        if (repo / ".git").exists():
            counters["failed"] += 1
            log(f"fail {repo.name}: has a .git that git cannot read")
        else:
            log(f"note {repo.name}: not a Git checkout")
        return
    if Path(top).resolve() != repo.resolve():
        counters["skipped"] += 1
        log(f"skip {repo.name}: Git top-level does not match Code folder")
        return
    hit = _exception(repo, env, home, code_root)
    if hit is not None:
        counters["skipped"] += 1
        lapsed = f" expired {hit.row.expires}, still pinned until someone decides" if hit.expired else ""
        log(f"skip {repo.name}: exception {hit.row.id}{lapsed}")
        return
    code, remote = git(repo, "remote", "get-url", "origin")
    if code != 0 or not remote_is_fleet_github(remote):
        counters["skipped"] += 1
        log(f"skip {repo.name}: origin is not a fleet GitHub repo")
        return
    state = checkout_state(repo)
    if state is None:
        counters["skipped"] += 1
        log(f"skip {repo.name}: cannot read branch state")
        return
    branch, head, upstream = state
    if branch != "main":
        counters["skipped"] += 1
        log(f"skip {repo.name}: expected main tracking origin/main, on {branch or 'a detached HEAD'}")
        return
    if upstream != "origin/main":
        # The upstream of main is gone (a remote branch that no longer exists) or was never
        # set.  A clone this tool only skips never comes back to main, and the doctor points at
        # this tool as the remedy, so the remedy has to work:  repoint main at origin/main,
        # which is the repair the operator made by hand on Dec 3, 2026.  A dirty tree is never
        # touched, and a main that is ahead of origin/main is still left alone by the checks
        # further down.
        code, dirty = git(repo, "status", "--porcelain=v1", "--untracked-files=all")
        if code != 0:
            counters["failed"] += 1
            log(f"fail {repo.name}: git status exit={code}")
            return
        if dirty:
            counters["skipped"] += 1
            reason = _dirty_reason(dirty)
            log(f"skip {repo.name}: working tree is {reason}")
            problems.append((repo.name, reason))
            return
        ensure_time_for_write(repo, "repoint main")
        if not repoint_main_upstream(repo):
            counters["skipped"] += 1
            log(f"skip {repo.name}: main does not track origin/main and it could not be repointed")
            return
        log(f"repaired {repo.name}: main now tracks origin/main")
        state = checkout_state(repo)
        if state is None:
            counters["skipped"] += 1
            log(f"skip {repo.name}: cannot read branch state")
            return
        branch, head, upstream = state
    code, dirty = git(repo, "status", "--porcelain=v1", "--untracked-files=all")
    if code != 0:
        counters["failed"] += 1
        log(f"fail {repo.name}: git status exit={code}")
        return
    if dirty:
        counters["skipped"] += 1
        reason = _dirty_reason(dirty)
        log(f"skip {repo.name}: working tree is {reason}")
        problems.append((repo.name, reason))
        return
    if dry_run:
        code, remote_head = git(repo, "rev-parse", "--verify", "refs/remotes/origin/main")
        if code != 0:
            counters["skipped"] += 1
            log(f"dry-run {repo.name}: origin/main ref is missing; no network fetch performed")
        elif head == remote_head:
            counters["current"] += 1
            log(f"dry-run {repo.name}: main matches local origin/main ref")
        elif git(repo, "merge-base", "--is-ancestor", head, remote_head)[0] == 0:
            clear_stale_index_lock(repo, time.time(), True)
            counters["would_update"] += 1
            log(f"dry-run {repo.name}: local origin/main is ahead; no network fetch performed")
        else:
            counters["skipped"] += 1
            log(f"dry-run {repo.name}: main is ahead of or diverged from local origin/main")
        return
    fetch_args = ("fetch", "--quiet", "--no-tags", "origin", "refs/heads/main:refs/remotes/origin/main")
    relay_env = None
    if not (env.get("FLEET_SYNC_RELAY_URL") or "").strip():
        counters["failed"] += 1
        log(f"fail {repo.name}: FLEET_SYNC_RELAY_URL is required (the required own-seat relay route is not configured)")
        return
    else:
        # The configured route is the only route:  every fetch runs as this job's seat, so nothing on this host (a login in
        # git's helper, an SSH key, a URL credential) can serve one.  If the route cannot be set up, the clone fails.
        relay_env = relay_git_env(env, remote)
        if relay_env is None:
            counters["failed"] += 1
            log(f"fail {repo.name}: the relay route is configured but not usable")
            return
        # Git decides what the rewrite means, so git is asked:  a rule elsewhere in its config could win over this one.
        code, resolved, _ = git_full(repo, "ls-remote", "--get-url", "origin", extra_env=relay_env)
        if code != 0 or resolved != relay_fetch_url(env, origin_repo(remote) or ""):
            counters["failed"] += 1
            log(f"fail {repo.name}: origin does not resolve to the relay route")
            return
    code, _, err = git_full(repo, *fetch_args, extra_env=relay_env)
    if code != 0:
        counters["failed"] += 1
        log(f"fail {repo.name}: fetch exit={code}: {_first_line(err)}")
        return
    after = checkout_state(repo)
    code, dirty_after = git(repo, "status", "--porcelain=v1", "--untracked-files=all")
    if after is None or after[0] != "main" or after[1] != head or after[2] != "origin/main" or code != 0 or dirty_after:
        counters["skipped"] += 1
        log(f"skip {repo.name}: checkout changed during fetch")
        return
    code, remote_head = git(repo, "rev-parse", "--verify", "refs/remotes/origin/main")
    if code != 0:
        counters["failed"] += 1
        log(f"fail {repo.name}: origin/main ref is missing after fetch")
        return
    if head == remote_head:
        counters["current"] += 1
        log(f"current {repo.name}: already at origin/main")
        return
    if git(repo, "merge-base", "--is-ancestor", head, remote_head)[0] != 0:
        counters["skipped"] += 1
        log(f"skip {repo.name}: local main is ahead of or diverged from origin/main")
        return
    # Before the lock check too:  its open-file look is not cut, and it may remove a stale lock.
    ensure_time_for_write(repo, "fast-forward")
    clear_stale_index_lock(repo, time.time(), False)
    # The merge may fetch missing blobs of a partial clone, so it takes the same route as the fetch.
    code, _, err = git_full(repo, "merge", "--ff-only", "--no-overwrite-ignore",
                              "--quiet", "origin/main", extra_env=relay_env)
    if code != 0:
        counters["failed"] += 1
        log(f"fail {repo.name}: fast-forward exit={code}: {_first_line(err)}")
        return
    final = checkout_state(repo)
    code, final_dirty = git(repo, "status", "--porcelain=v1", "--untracked-files=all")
    if final is None or final[0] != "main" or final[2] != "origin/main" or final[1] != remote_head or code != 0 or final_dirty:
        counters["failed"] += 1
        log(f"fail {repo.name}: post-update verification failed")
        return
    counters["updated"] += 1
    log(f"updated {repo.name}: {head[:12]} -> {remote_head[:12]}")



# Loud reporting (AFC-677):  a dirty or failing clone in the Code root is agent work in the wrong place, and the server's
# Fleet RAG doc source reads this folder, so a skipped clone means stale docs.  When ZULIP_SITE, ZULIP_EMAIL and
# ZULIP_API_KEY are set (a systemd EnvironmentFile, mode 600, holding one seat bot's own key), the job posts one Zulip
# message when the set of problem clones changes, and again once a day while any remain.  Nothing is posted when all
# clones are clean, and a failed post is only logged:  alerting never changes the sync's own exit code.
ALERT_STATE = "code-main-sync-alert.json"
# Optional JSON stamp the nightly can read.  Unset writes nothing.  See docs/RAG-NIGHTLY-INGEST.md.
ENV_CODE_SYNC_STATE = "FLEET_CODE_SYNC_STATE"
ALERT_REPEAT_S = 24 * 3600
ALERT_DEFAULT_TAG = "[GB-ORACLE \U0001f4c1OPS]"
ALERT_DEFAULT_STREAM = "Alerts"
ALERT_DEFAULT_TOPIC = "code-main-sync"
GAP = "\u00a0 "


def alert_message(problems: list[tuple[str, str]], tag: str, host: str) -> str:
    lines = [tag, ""]
    lines.append(
        GAP.join(
            [
                f"code-main-sync on {host} skipped {len(problems)} Code clone{'s' if len(problems) != 1 else ''}, "
                "so they are not at origin/main.",
                "Agents must work in lanes, never in the Code folder.",
            ]
        )
    )
    lines.append("")
    lines += [f"- `{name}`: {reason}" for name, reason in sorted(problems)]
    return "\n".join(lines)


def alert_problems(problems: list[tuple[str, str]], env: Mapping[str, str], state_dir: Path, *, now: float | None = None,
                   post=None) -> bool:
    """Post the problem clones to Zulip when the set changed or a day passed.  Returns True when a post was sent."""
    import json

    now = time.time() if now is None else now
    path = state_dir / ALERT_STATE
    try:
        last = json.loads(path.read_text())
    except (OSError, ValueError):
        last = {}
    if not isinstance(last, dict):
        last = {}
    try:
        last_at = float(last.get("at") or 0)
    except (TypeError, ValueError):
        last_at = 0.0
    key = sorted(name for name, _ in problems)
    if not problems:
        if last.get("problems"):
            _save_alert_state(path, [], now)
        return False
    if key == last.get("problems") and now - last_at < ALERT_REPEAT_S:
        return False
    site = (env.get("ZULIP_SITE") or "").strip().rstrip("/")
    email = (env.get("ZULIP_EMAIL") or "").strip()
    api_key = (env.get("ZULIP_API_KEY") or "").strip()
    if not (site and email and api_key):
        log("alert: Zulip is not configured;  problem clones are only logged")
        return False
    body = alert_message(problems, env.get("FLEET_SYNC_ALERT_TAG") or ALERT_DEFAULT_TAG, os.uname().nodename)
    fields = {
        "type": "stream",
        "to": env.get("FLEET_SYNC_ALERT_STREAM") or ALERT_DEFAULT_STREAM,
        "topic": env.get("FLEET_SYNC_ALERT_TOPIC") or ALERT_DEFAULT_TOPIC,
        "content": body,
    }
    try:
        (post or _zulip_post)(site, email, api_key, fields)
    except Exception as exc:  # noqa: BLE001 - alerting must never fail the sync
        log(f"alert: Zulip post failed ({type(exc).__name__})")
        return False
    _save_alert_state(path, key, now)
    log(f"alert: posted {len(problems)} problem clone(s) to Zulip")
    return True


def _save_alert_state(path: Path, key: list[str], now: float) -> None:
    import json

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"problems": key, "at": now}))
    except OSError as exc:  # alerting must never fail the sync;  the worst case is a repeat post next run
        log(f"alert: state write failed ({type(exc).__name__})")


def _zulip_post(site: str, email: str, api_key: str, fields: Mapping[str, str]) -> None:
    import base64
    import urllib.parse
    import urllib.request

    if urlsplit(site).scheme != "https":
        raise ValueError("ZULIP_SITE must be https")
    auth = base64.b64encode(f"{email}:{api_key}".encode()).decode()
    req = urllib.request.Request(
        f"{site}/api/v1/messages",
        data=urllib.parse.urlencode(fields).encode(),
        headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        # A 3xx is an error, never followed, so the Authorization header never reaches another host.
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(req, timeout=20) as resp:  # noqa: S310 - https enforced above
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")

def write_sync_stamp(env: Mapping[str, str], exit_code: int, now: float | None = None) -> None:
    """Record this run for the nightly.  A missing path or a failed write does not fail the sync."""
    raw = (env.get(ENV_CODE_SYNC_STATE) or "").strip()
    if not raw:
        return
    path = Path(raw)
    payload = {"at": time.time() if now is None else now, "exit": exit_code, "ok": exit_code == 0}
    try:
        parent = path.parent
        created = not parent.exists()
        parent.mkdir(parents=True, mode=0o755, exist_ok=True)
        if created:
            os.chmod(parent, 0o755)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except OSError as exc:  # the sync result stands either way
        log(f"stamp: state write failed ({type(exc).__name__})")


def _private_state_dir(state_dir: Path) -> None:
    """Create the keeper's state folder for this user only, and refuse a link in its place.  Raises OSError."""
    if state_dir.is_symlink():
        raise OSError(errno.ELOOP, "state folder is a symbolic link")
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if state_dir.is_symlink() or not state_dir.is_dir():
        raise OSError(errno.ENOTDIR, "state folder is not a plain folder")


def _write_private_json(path: Path, payload: object) -> None:
    """Replace `path` with `payload` in one step, readable by this user only.  The contents and the
    rename are synced before it returns, so a crash cannot lose the record.  Raises OSError."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        dir_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_problems_state(state_dir: Path, problems: list[tuple[str, str]], unvisited: list[str],
                         now: float | None = None) -> None:
    """Record this sweep's problem clones whether or not Zulip is configured (AFC-957).

    The doctor and Muster read it, so a dirty clone is visible on a host with no alert route.  `complete` is false
    when the sweep stopped at its deadline, and `unvisited` names the clones it did not reach.  A failed write is only
    logged:  this record never changes the sync's own result.
    """
    payload = {
        "schema": 1,
        "at": time.time() if now is None else now,
        "complete": not unvisited,
        "unvisited": sorted(unvisited),
        "problems": [{"clone": name, "reason": reason} for name, reason in sorted(problems)],
    }
    try:
        _private_state_dir(state_dir)
        _write_private_json(state_dir / PROBLEMS_STATE, payload)
    except OSError as exc:
        log(f"problems: state write failed ({type(exc).__name__})")


def carried_problems(state_dir: Path, unvisited: list[str]) -> list[tuple[str, str]]:
    """The saved problems of clones this sweep did not reach.

    A sweep that stopped at its deadline did not look at those clones, so their last known problems are carried
    forward:  otherwise a short sweep would shrink the alert set and the next full sweep would post it again.
    """
    wanted = set(unvisited)
    if not wanted:
        return []
    try:
        saved = json.loads((state_dir / PROBLEMS_STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = saved.get("problems") if isinstance(saved, dict) else None
    carried = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        name, reason = row.get("clone"), row.get("reason")
        if isinstance(name, str) and name in wanted and isinstance(reason, str):
            carried.append((name, reason[:500]))
    return carried


def reconcile_pending(state_dir: Path) -> bool:
    """Whether a reconcile was left owed by an earlier sweep (AFC-957)."""
    try:
        return stat.S_ISREG(os.lstat(state_dir / RECONCILE_PENDING).st_mode)
    except OSError:
        return False


def mark_reconcile_pending(state_dir: Path, now: float | None = None) -> None:
    try:
        _private_state_dir(state_dir)
        _write_private_json(state_dir / RECONCILE_PENDING, {"since": time.time() if now is None else now})
    except OSError as exc:  # the reconcile still runs this sweep;  only the retry is lost
        log(f"agent-config: pending marker write failed ({type(exc).__name__})")


def clear_reconcile_pending(state_dir: Path) -> None:
    try:
        os.unlink(state_dir / RECONCILE_PENDING)
    except FileNotFoundError:
        pass
    except OSError as exc:  # a marker left behind costs one extra reconcile, never a missed one
        log(f"agent-config: pending marker removal failed ({type(exc).__name__})")


def rotate_keeper_log(env: Mapping[str, str], limit: int = LOG_ROTATE_BYTES, stream_fd: int = 1) -> bool:
    """Keep the Mac keeper's log bounded while the long-lived loop runs (AFC-957).

    The entrypoint names its log in CODE_MAIN_KEEPER_LOG.  Over `limit`, the log is copied to `<log>.1` and emptied
    in place.  Every writer opens it with O_APPEND (the entrypoint's `>>`), so the next write of each lands at the new
    end, and the loop keeps the descriptor it has held for days.  It acts only when this process's own `stream_fd`
    appends to that very file, so a path that names some other file, or a writer that does not append, is left alone.
    One rotator at a time holds a lock on the log, and the copy is complete before anything is emptied.  Never raises.
    """
    raw = (env.get(ENV_KEEPER_LOG) or "").strip()
    if not raw or not os.path.isabs(raw):
        return False
    path = Path(raw)
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    tmp = path.with_name(f".{path.name}.1.{os.getpid()}.tmp")
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_size <= limit:
            return False
        stream = os.fstat(stream_fd)
        if (stream.st_dev, stream.st_ino) != (info.st_dev, info.st_ino):
            return False
        if not fcntl.fcntl(stream_fd, fcntl.F_GETFL) & os.O_APPEND:
            return False
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Read the size again under the lock:  a rotator that just finished leaves a log that needs nothing.
        if os.fstat(fd).st_size <= limit:
            return False
        copied = 0
        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(out, "wb") as handle:
            while True:
                chunk = os.pread(fd, 1 << 20, copied)
                if not chunk:
                    break
                handle.write(chunk)
                copied += len(chunk)
        os.replace(tmp, path.with_name(path.name + ".1"))
        os.ftruncate(fd, 0)
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        if not isinstance(exc, BlockingIOError):  # another rotator has it
            log(f"log: rotation failed ({type(exc).__name__})")
        return False
    finally:
        os.close(fd)
    log(f"log: rotated {path.name} at {copied} bytes to {path.name}.1")
    return True


class IntervalUnavailable(ValueError):
    """No trusted interval.  `cause` is a closed token, never a value or a provider's output."""

    def __init__(self, cause: str) -> None:
        super().__init__("trusted-interval-unavailable")
        self.cause = cause


_TOKEN_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-_:,")


def _token(raw: object) -> str:
    return "".join(ch if ch in _TOKEN_CHARS else "-" for ch in str(raw).lower())[:120] or "unknown"


def _cause(exc: BaseException) -> str:
    """Why a settings read fell back, as a short token.  An exception's own text is never used:  it may hold output."""
    from fleet_lanes import code_mirror_credentials as credentials

    if isinstance(exc, IntervalUnavailable):
        return _token(exc.cause)
    if isinstance(exc, credentials.SettingsCredentialUnavailable):
        return _token("credential:" + exc.reason)
    return "error-" + type(exc).__name__


def read_interval() -> int:
    """Read the shared interval from Infisical or its verified last-known-good copy."""
    from fleet_knobs import knobs

    from fleet_lanes import code_mirror_credentials as credentials
    try:
        with credentials.settings_read_binding():
            knobs.refresh()
            answer = knobs.resolve("CODE_MIRROR_INTERVAL_SECONDS")
    except credentials.SettingsCredentialUnavailable as exc:
        # The keychain or systemd credential read failed;  its closed reason says how (AFC-957).
        raise IntervalUnavailable("credential:" + exc.reason) from None
    source = answer.source if answer.source in ("infisical", "lkg", "default") else "unknown"
    # The knob engine's reason is a token (unset, invalid, unreachable:<fetch reason>, lkg-<note>), never a value.
    fetch = f" fetch={_token(answer.reason)}" if answer.reason else ""
    if source not in ("infisical", "lkg") or type(answer.value) is not int or not 30 <= answer.value <= 86400:
        print(f"CODE_MIRROR_INTERVAL_SECONDS source={source} reason=trusted-value-unavailable{fetch}", file=sys.stderr)
        if source in ("infisical", "lkg"):
            raise IntervalUnavailable("value-out-of-range")
        raise IntervalUnavailable(f"source-{source}" + (f":{answer.reason}" if answer.reason else ""))
    print(f"CODE_MIRROR_INTERVAL_SECONDS source={source} reason=accepted{fetch}", file=sys.stderr)
    return answer.value


def run_loop(run, read=read_interval, sleep=time.sleep) -> int:
    """One sweep and one settings refresh per loop; outages retain the accepted interval."""
    interval = None
    try:
        while True:
            try:
                candidate = read()
                if type(candidate) is not int or not 30 <= candidate <= 86400:
                    raise IntervalUnavailable("invalid-interval")
                interval = candidate
            except Exception as exc:
                source = "memory" if interval is not None else "unavailable"
                # The cause is a closed token (AFC-957):  a keychain timeout or exit status, or the fetch's reason.
                log(f"CODE_MIRROR_INTERVAL_SECONDS source={source} reason=refresh-unavailable cause={_cause(exc)}")
                if interval is None:
                    return 1
            run()
            sleep(interval)
    except KeyboardInterrupt:
        return 0


SCHEDULER_LOCK_STALE_S = 3600
_CHILD_LOCK = threading.Lock()
_ACTIVE_CHILDREN: set[subprocess.Popen] = set()
_SHUTTING_DOWN = False


def _terminate_process_group(proc: subprocess.Popen) -> None:
    """Terminate a child and its entire process group, escalating to SIGKILL if needed."""
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except (OSError, TypeError):
        try:
            proc.terminate()
        except OSError:
            return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            pgid = os.getpgid(proc.pid)
            os.killpg(pgid, signal.SIGKILL)
        except (OSError, TypeError):
            try:
                proc.kill()
            except OSError:
                return
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def shutdown_children() -> None:
    """Terminate all active sweep child process groups during scheduler shutdown."""
    with _CHILD_LOCK:
        global _SHUTTING_DOWN
        _SHUTTING_DOWN = True
        children = list(_ACTIVE_CHILDREN)
    for proc in children:
        _terminate_process_group(proc)


@contextmanager
def state_directory(path, *, private=False):
    """Create missing directories and pin every component without following symlinks."""
    path = Path(os.path.abspath(path))
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in path.parts[1:]:
            created = False
            try:
                os.mkdir(component, 0o700, dir_fd=fd)
                created = True
            except FileExistsError:
                pass
            following = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            if created:
                os.fchmod(following, 0o700)
            os.close(fd)
            fd = following
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022 or (private and stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError("state-directory-not-private")
        yield fd
    finally:
        os.close(fd)


def run_child(command, *, timeout, capture_output=False, input=None, **options):
    """Bound a child session and reap it and its process group on interruption."""
    process = None
    previous = None

    def interrupted(signum, frame):
        raise SystemExit(128 + signum)

    if threading.current_thread() is threading.main_thread():
        previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        if capture_output:
            options.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if input is not None:
            options["stdin"] = subprocess.PIPE
        options.pop("check", None)
        options["start_new_session"] = True
        process = subprocess.Popen(command, **options)
        with _CHILD_LOCK:
            if _SHUTTING_DOWN:
                _terminate_process_group(process)
                raise SystemExit(130)
            _ACTIVE_CHILDREN.add(process)
        output, error = process.communicate(input=input, timeout=timeout)
        return subprocess.CompletedProcess(command, process.returncode, output, error)
    except BaseException:
        if process is not None:
            saved_handlers = {}
            if threading.current_thread() is threading.main_thread():
                saved_handlers = {
                    value: signal.signal(value, signal.SIG_IGN)
                    for value in (signal.SIGINT, signal.SIGTERM)
                }
            try:
                for signum in (signal.SIGTERM, signal.SIGKILL):
                    try:
                        os.killpg(process.pid, signum)
                    except ProcessLookupError:
                        pass
                    try:
                        process.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                for value, handler in saved_handlers.items():
                    signal.signal(value, handler)
        raise
    finally:
        if process is not None:
            with _CHILD_LOCK:
                _ACTIVE_CHILDREN.discard(process)
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)


def reconcile_agent_config(code_root: Path, env: Mapping[str, str]) -> tuple[bool, str]:
    """Apply the managed agent config from the checkout that just moved (AFC-370).

    A skill, rule block, hook or MCP registration that lands on main has to
    reach this host without a hand run, so the checkout mover applies it right
    after the AFC clone moves.  The reconciler runs from that clone, so it
    installs exactly the templates it just fetched.

    It stays fail-closed:  a host whose managed config did not reconcile is a
    host that drifted from main, and the doctor reports that as a failure, so
    the sync says so here too instead of leaving it for a person to find.
    """
    scripts = code_root / AGENT_CONFIG_CLONE / "scripts"
    if not (scripts / "fleet_agent_config").is_dir():
        return True, "no AI-Fleet-Coordinator checkout on this host, nothing to reconcile"
    child_env = dict(env)
    # The reconciler is a module in that checkout, so the checkout is the import path.
    child_env["PYTHONPATH"] = str(scripts)
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "fleet_agent_config", "reconcile", "--apply", "--json"],
            cwd=str(scripts),
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=RECONCILE_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return False, f"reconcile timed out after {RECONCILE_TIMEOUT_S}s"
    except OSError as exc:
        return False, f"reconcile could not start ({type(exc).__name__})"
    if proc.returncode not in (0, 1):
        return False, f"reconcile exit={proc.returncode}"
    try:
        envelope = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except ValueError:
        return False, "reconcile produced no readable result"
    if not isinstance(envelope, dict) or envelope.get("ok") is not True:
        summary = envelope.get("summary") if isinstance(envelope, dict) else None
        return False, f"managed config still drifts ({summary or 'unknown'})"
    applied = envelope.get("applied")
    applied = [str(item) for item in applied] if isinstance(applied, list) else []
    return True, ("applied " + ", ".join(applied)) if applied else "no managed drift"


def run_sweep_command(command: list[str]) -> int:
    """Keep the host's existing authorization bootstrap inside every sweep.

    The child gets SWEEP_KILL_S, counted from its launch, and an absolute deadline SWEEP_MARGIN_S earlier in
    CODE_MAIN_SYNC_DEADLINE, so a slow sweep stops starting clones and ends with its summary before it is killed.
    """
    started = _clock()
    deadline = time.time() + SWEEP_KILL_S - SWEEP_MARGIN_S
    try:
        proc = subprocess.Popen(
            command,
            shell=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            env={**os.environ, ENV_SWEEP_DEADLINE: f"{deadline:.0f}"},
        )
    except OSError:
        print("Code mirror sweep command exit=127", file=sys.stderr)
        return 127
    with _CHILD_LOCK:
        if _SHUTTING_DOWN:
            _terminate_process_group(proc)
            return 130
        _ACTIVE_CHILDREN.add(proc)
    try:
        stdout, _stderr = proc.communicate(timeout=SWEEP_KILL_S)
    except subprocess.TimeoutExpired:
        _terminate_process_group(proc)
        # Through log(), so the kill carries a timestamp in the keeper log (AFC-957).  Never the command or its output.
        log(f"sweep: killed after {int(_clock() - started)}s, over the {SWEEP_KILL_S}s limit (exit=124)")
        print("Code mirror sweep command exit=124", file=sys.stderr)
        return 124
    except BaseException:
        _terminate_process_group(proc)
        raise
    finally:
        with _CHILD_LOCK:
            _ACTIVE_CHILDREN.discard(proc)
    # Only the fixed counter receipt crosses the bootstrap boundary; never relay child diagnostics.
    summary_pattern = re.compile(
        r"(?:\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2}) )?"
        r"(summary: updated=[0-9]{1,6} current=[0-9]{1,6} would_update=[0-9]{1,6} skipped=[0-9]{1,6} failed=[0-9]{1,6}"
        r"(?: unvisited=[0-9]{1,6})?)"
    )
    for line in (stdout or b"").decode("utf-8", errors="replace").splitlines():
        match = summary_pattern.fullmatch(line)
        if match:
            log(match.group(1))
    if proc.returncode:
        print(f"Code mirror sweep command exit={int(proc.returncode)}", file=sys.stderr)
    return proc.returncode


def sweep_deadline(env: Mapping[str, str]) -> float:
    """The `_clock()` time by which this sweep must be done (AFC-957).

    That is SWEEP_BUDGET_S from now, or the loop's absolute deadline in CODE_MAIN_SYNC_DEADLINE when that comes first.
    A deadline that cannot be read, or that lies further out than the kill limit, is ignored.
    """
    start = _clock()
    budget = float(SWEEP_BUDGET_S)
    raw = (env.get(ENV_SWEEP_DEADLINE) or "").strip()
    if raw:
        try:
            remaining = float(raw) - time.time()
        except ValueError:
            remaining = math.nan
        if not math.isfinite(remaining) or remaining > SWEEP_KILL_S:
            log("deadline: the loop's deadline is unusable;  using the sweep's own budget")
        else:
            budget = min(budget, max(remaining, 0.0))
    return start + budget


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    global _git_deadline
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description="Fetch and fast-forward clean clones in the Code root to origin/main.")
    parser.add_argument("--dry-run", action="store_true", help="Inspect local refs only; fetch and change nothing.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--loop", action="store_true", help="Run the existing mirror job on its shared Infisical interval.")
    mode.add_argument("--print-interval", action="store_true", help="Print the trusted shared interval and exit.")
    parser.add_argument("--sweep-command", nargs=argparse.REMAINDER, default=None,
                        help="With --loop, run the existing host bootstrap once per sweep.")
    args = parser.parse_args(argv)
    if args.sweep_command is not None:
        if not args.loop or args.dry_run or args.print_interval:
            parser.error("--sweep-command requires --loop and excludes --dry-run and --print-interval")
        if not args.sweep_command or not os.path.isabs(args.sweep_command[0]) or not os.path.isfile(args.sweep_command[0]) or not os.access(args.sweep_command[0], os.X_OK):
            parser.error("--sweep-command requires a nonempty absolute executable")
    if args.print_interval:
        try:
            print(read_interval())
            return 0
        except Exception as exc:
            print(f"CODE_MIRROR_INTERVAL_SECONDS source=unavailable reason=read-failed cause={_cause(exc)}",
                  file=sys.stderr)
            return 1
    if args.loop:
        home = Path(env.get("HOME") or os.path.expanduser("~"))
        state = Path(env.get("FLEET_LANE_GUARD_STATE_DIR") or home / ".local" / "state")
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_dir = state / "code-main-sync-scheduler.lock"
        owner_file = lock_dir / "owner.json"
        guard_path = state / "code-main-sync-scheduler-takeover.lock"
        acquired = False
        for _ in range(2):
            if lock_dir.is_symlink():
                raise PermissionError(f"refusing symlinked lock directory: {lock_dir}")
            try:
                os.mkdir(lock_dir, 0o700)
                acquired = True
                break
            except FileExistsError:
                guard_fd = os.open(guard_path, os.O_CREAT | os.O_RDWR, 0o600)
                try:
                    fcntl.flock(guard_fd, fcntl.LOCK_EX)
                    stale = False
                    try:
                        owner = json.loads(owner_file.read_text(encoding="utf-8"))
                        pid = owner.get("pid")
                        started_at = owner.get("started_at")
                        owner_age = (
                            time.time() - started_at
                            if isinstance(started_at, (int, float)) and not isinstance(started_at, bool)
                            else None
                        )
                        if isinstance(pid, int) and pid > 0:
                            process_started_at = None
                            try:
                                stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
                                stat_fields = stat_text[stat_text.rfind(")") + 2 :].split()
                                start_ticks = int(stat_fields[19])
                                boot_time = next(
                                    line.split()[1]
                                    for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines()
                                    if line.startswith("btime ")
                                )
                                process_started_at = int(boot_time) + start_ticks / os.sysconf("SC_CLK_TCK")
                            except (OSError, ValueError, IndexError, StopIteration):
                                pass
                            if (
                                owner_age is not None
                                and process_started_at is not None
                                and process_started_at > started_at + 1
                            ) or (
                                process_started_at is None
                                and owner_age is not None
                                and owner_age >= SCHEDULER_LOCK_STALE_S
                            ):
                                stale = True
                            else:
                                try:
                                    os.kill(pid, 0)
                                except ProcessLookupError:
                                    stale = True
                                except PermissionError:
                                    stale = False
                        else:
                            stale = True
                    except (OSError, ValueError, TypeError):
                        try:
                            stale = (time.time() - lock_dir.stat().st_mtime) >= SCHEDULER_LOCK_STALE_S
                        except OSError:
                            stale = False
                    if stale:
                        aside = lock_dir.with_name(lock_dir.name + ".stale-" + uuid.uuid4().hex)
                        try:
                            os.rename(lock_dir, aside)
                        except FileNotFoundError:
                            continue
                        except OSError:
                            print("Code mirror scheduler is already running", file=sys.stderr)
                            return 0
                        shutil.rmtree(aside, ignore_errors=True)
                        continue
                finally:
                    fcntl.flock(guard_fd, fcntl.LOCK_UN)
                    os.close(guard_fd)
                print("Code mirror scheduler is already running", file=sys.stderr)
                return 0
        if not acquired:
            print("Code mirror scheduler is already running", file=sys.stderr)
            return 0
        try:
            with _CHILD_LOCK:
                global _SHUTTING_DOWN
                _SHUTTING_DOWN = False
            fd = os.open(owner_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"pid": os.getpid(), "started_at": time.time()}, handle)
            def sweep() -> int:
                # The loop lives for days, so it keeps the entrypoint's log bounded before each sweep (AFC-957).
                rotate_keeper_log(env)
                if args.sweep_command is not None:
                    return run_sweep_command(args.sweep_command)
                return main(["--dry-run"] if args.dry_run else [], env=env)

            return run_loop(sweep)
        finally:
            shutdown_children()
            with _CHILD_LOCK:
                _SHUTTING_DOWN = False
            shutil.rmtree(lock_dir, ignore_errors=True)
    home = Path(env.get("HOME") or os.path.expanduser("~"))
    root = Path(env.get("FLEET_CODE_ROOT") or home / "Code")
    if not root.is_dir():
        log(f"fail: code root {root.name} does not exist")
        return 1
    state = Path(env.get("FLEET_LANE_GUARD_STATE_DIR") or home / ".local" / "state")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_fd = os.open(state / "code-main-sync.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("skip: another code-main-sync run is active")
        os.close(lock_fd)
        return 0
    try:
        counters = {"updated": 0, "current": 0, "would_update": 0, "skipped": 0, "failed": 0}
        problems: list[tuple[str, str]] = []
        log(f"start: {'dry-run local refs only' if args.dry_run else 'fetch and fast-forward'}")
        if args.dry_run:
            log("github route: unused (dry-run local refs only)")
        else:
            if not (env.get("FLEET_SYNC_RELAY_URL") or "").strip():
                log("fail job: FLEET_SYNC_RELAY_URL is required (the required own-seat relay route is not configured)")
                write_sync_stamp(env, 1)
                return 1
            if relay_git_env(env) is None:
                log("github route: configured but not usable")
                log("fail job: fix the host relay configuration before syncing Code clones")
                write_sync_stamp(env, 1)
                return 1
            log("github route: own-seat relay configured; each clone verifies its URL rewrite")
        # AFC-957:  the sweep ends itself before the loop's kill.  It starts no clone once less than TIMEOUT is left,
        # plus RECONCILE_TIMEOUT_S while a reconcile is owed, and still writes its summary, problems and stamp.
        deadline = sweep_deadline(env)
        _git_deadline = deadline
        pending_before = not args.dry_run and reconcile_pending(state)
        # Time stays reserved for an owed reconcile until the AI-Fleet-Coordinator clone has been looked at.
        owe_reconcile = pending_before
        run_reconcile = agent_config_moved = False
        repos = [path for path in sorted(root.iterdir(), key=lambda path: path.name.casefold())
                 if not path.name.startswith(".") and path.is_dir()]
        unvisited: list[str] = []
        for index, repo in enumerate(repos):
            reserve = TIMEOUT + (RECONCILE_TIMEOUT_S if owe_reconcile else 0)
            if deadline - _clock() < reserve:
                # Only the checkouts count:  a plain folder such as Docs is never synced, so it is never owed.
                unvisited = [path.name for path in repos[index:]
                             if not path.is_symlink() and os.path.lexists(path / ".git")]
                if unvisited:
                    log(f"deadline: the sweep budget is spent;  {len(unvisited)} clone(s) not started: "
                        + ", ".join(unvisited))
                break
            is_agent_config = repo.name == AGENT_CONFIG_CLONE
            marked = False
            if is_agent_config and not args.dry_run and not pending_before:
                # Before the clone is touched:  a sweep killed after its merge lands still owes the reconcile.
                mark_reconcile_pending(state)
                marked = True
            before = dict(counters)
            stopped = False
            try:
                process_repo(repo, args.dry_run, counters, env=env, home=home, code_root=root, problems=problems)
            except SweepOutOfTime:
                # The clone wrote nothing, so it is counted with the clones not reached, and no later one starts.
                stopped = True
            except Exception as exc:  # noqa: BLE001 - one clone must not stop the others
                counters["failed"] += 1
                log(f"fail {repo.name}: {type(exc).__name__}")
            if counters["failed"] > before["failed"] and not any(name == repo.name for name, _ in problems):
                problems.append((repo.name, "failed to sync (see the job log)"))
            if is_agent_config and not args.dry_run:
                outcome = next((key for key in ("updated", "failed", "current", "skipped")
                                if counters[key] > before[key]), None)
                agent_config_moved = outcome == "updated"
                # A pending reconcile runs from a clean clone at origin/main;  a skipped or failed clone keeps it owed.
                run_reconcile = owe_reconcile = agent_config_moved or (pending_before and outcome == "current")
                if marked and outcome in ("current", "skipped", None):
                    clear_reconcile_pending(state)
            if stopped:
                unvisited = [path.name for path in repos[index:]
                             if not path.is_symlink() and os.path.lexists(path / ".git")]
                log(f"deadline: the sweep budget is spent;  {len(unvisited)} clone(s) not finished or not started: "
                    + ", ".join(unvisited))
                break
        if pending_before and not unvisited and not any(repo.name == AGENT_CONFIG_CLONE for repo in repos):
            # The checkout is gone from this host, so nothing is left to reconcile.
            clear_reconcile_pending(state)
        if run_reconcile:
            left = deadline - _clock()
            if left < RECONCILE_TIMEOUT_S:
                log(f"agent-config: deferred, {max(int(left), 0)}s of the sweep budget left;  the next sweep reconciles")
            else:
                if not agent_config_moved:
                    log("agent-config: retrying a reconcile an earlier sweep did not finish")
                # The checkout that carries the managed templates moved, in this sweep or in one that was stopped
                # before its reconcile finished, so this host's agent config is reconciled from it without a hand run.
                reconciled, detail = reconcile_agent_config(root, env=env)
                log(f"agent-config: {'ok' if reconciled else 'fail'}: {detail}")
                if reconciled:
                    clear_reconcile_pending(state)
                else:
                    counters["failed"] += 1
                    problems.append((AGENT_CONFIG_CLONE, f"managed agent config did not reconcile ({detail})"))
        summary = "summary: " + " ".join(f"{key}={value}" for key, value in counters.items())
        # The line stays byte-identical when every clone was visited;  the loop matches it strictly.
        log(summary + (f" unvisited={len(unvisited)}" if unvisited else ""))
        if not args.dry_run:
            problems += carried_problems(state, unvisited)
            write_problems_state(state, problems, unvisited)
            alert_problems(problems, env, state)
        # A clone the sweep never reached may have needed to move, so a sweep cut short is not a clean run.
        code = 1 if counters["failed"] or unvisited else 0
        if not args.dry_run:
            write_sync_stamp(env, code)
        return code
    finally:
        _git_deadline = None
        os.close(lock_fd)


if __name__ == "__main__":
    here = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    if here not in sys.path:
        sys.path.insert(0, here)
    sys.exit(main())
