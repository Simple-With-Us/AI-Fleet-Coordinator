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
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import fcntl
import json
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
FLEET_OWNERS = {"simple-with-us", "jaywedgeworth22"}
CANONICAL_OWNERS = {"simple-with-us": "Simple-With-Us", "jaywedgeworth22": "Simple-With-Us"}


def log(message: str) -> None:
    print(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {message}", flush=True)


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


def git_full(repo: Path, *args: str, timeout: int = TIMEOUT, extra_env: Mapping[str, str] | None = None) -> tuple[int, str, str]:
    try:
        result = subprocess.run([GIT, "-C", str(repo), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", timeout=timeout, check=False,
                                # Background reads must not refresh the index; required write locks still apply.
                                env={**os.environ, **(extra_env or {}), "GIT_OPTIONAL_LOCKS": "0"})
        return result.returncode, result.stdout.strip(), result.stderr
    except subprocess.TimeoutExpired:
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
            n = len(dirty.splitlines())
            log(f"skip {repo.name}: working tree is dirty")
            problems.append((repo.name, f"dirty ({n} path{'s' if n != 1 else ''})"))
            return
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
        n = len(dirty.splitlines())
        log(f"skip {repo.name}: working tree is dirty")
        problems.append((repo.name, f"dirty ({n} path{'s' if n != 1 else ''})"))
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


def read_interval() -> int:
    """Read the shared interval from Infisical or its verified last-known-good copy."""
    from fleet_knobs import knobs

    from fleet_lanes.code_mirror_credentials import settings_read_binding
    with settings_read_binding():
        knobs.refresh()
        answer = knobs.resolve("CODE_MIRROR_INTERVAL_SECONDS")
    source = answer.source if answer.source in ("infisical", "lkg", "default") else "unknown"
    if source not in ("infisical", "lkg") or type(answer.value) is not int or not 30 <= answer.value <= 86400:
        print(f"CODE_MIRROR_INTERVAL_SECONDS source={source} reason=trusted-value-unavailable", file=sys.stderr)
        raise ValueError("trusted-interval-unavailable")
    print(f"CODE_MIRROR_INTERVAL_SECONDS source={source} reason=accepted", file=sys.stderr)
    return answer.value


def run_loop(run, read=read_interval, sleep=time.sleep) -> int:
    """One sweep and one settings refresh per loop; outages retain the accepted interval."""
    interval = None
    try:
        while True:
            try:
                candidate = read()
                if type(candidate) is not int or not 30 <= candidate <= 86400:
                    raise ValueError("invalid-interval")
                interval = candidate
            except Exception:
                source = "memory" if interval is not None else "unavailable"
                log(f"CODE_MIRROR_INTERVAL_SECONDS source={source} reason=refresh-unavailable")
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
    """Keep the host's existing authorization bootstrap inside every sweep."""
    try:
        proc = subprocess.Popen(
            command,
            shell=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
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
        stdout, _stderr = proc.communicate(timeout=120)
    except subprocess.TimeoutExpired:
        _terminate_process_group(proc)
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
        r"(summary: updated=[0-9]{1,6} current=[0-9]{1,6} would_update=[0-9]{1,6} skipped=[0-9]{1,6} failed=[0-9]{1,6})"
    )
    for line in (stdout or b"").decode("utf-8", errors="replace").splitlines():
        match = summary_pattern.fullmatch(line)
        if match:
            log(match.group(1))
    if proc.returncode:
        print(f"Code mirror sweep command exit={int(proc.returncode)}", file=sys.stderr)
    return proc.returncode


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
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
        except Exception:
            print("CODE_MIRROR_INTERVAL_SECONDS source=unavailable reason=read-failed", file=sys.stderr)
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
            sweep = (lambda: run_sweep_command(args.sweep_command)) if args.sweep_command is not None else (lambda: main(["--dry-run"] if args.dry_run else [], env=env))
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
        agent_config_moved = False
        for repo in sorted(root.iterdir(), key=lambda path: path.name.casefold()):
            if repo.name.startswith(".") or not repo.is_dir():
                continue
            before_failed = counters["failed"]
            before_updated = counters["updated"]
            try:
                process_repo(repo, args.dry_run, counters, env=env, home=home, code_root=root, problems=problems)
            except Exception as exc:  # noqa: BLE001 - one clone must not stop the others
                counters["failed"] += 1
                log(f"fail {repo.name}: {type(exc).__name__}")
            if counters["failed"] > before_failed and not any(name == repo.name for name, _ in problems):
                problems.append((repo.name, "failed to sync (see the job log)"))
            if repo.name == AGENT_CONFIG_CLONE and counters["updated"] > before_updated:
                agent_config_moved = True
        if agent_config_moved and not args.dry_run:
            # The checkout that carries the managed templates just moved, so
            # this host's agent config is reconciled from it without a hand run.
            reconciled, detail = reconcile_agent_config(root, env=env)
            log(f"agent-config: {'ok' if reconciled else 'fail'}: {detail}")
            if not reconciled:
                counters["failed"] += 1
                problems.append((AGENT_CONFIG_CLONE, f"managed agent config did not reconcile ({detail})"))
        log("summary: " + " ".join(f"{key}={value}" for key, value in counters.items()))
        if not args.dry_run:
            alert_problems(problems, env, state)
        code = 1 if counters["failed"] else 0
        if not args.dry_run:
            write_sync_stamp(env, code)
        return code
    finally:
        os.close(lock_fd)


if __name__ == "__main__":
    here = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    if here not in sys.path:
        sys.path.insert(0, here)
    sys.exit(main())
