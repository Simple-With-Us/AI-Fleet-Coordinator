"""Lane doctor: find every git checkout on this Mac and say whether removing it could lose work.

    cd scripts && python3 -m fleet_lanes.doctor [--json] [--write PATH] [--sizes] [--deep]
                                               [--no-gh] [--gh-limit N] [--strict] [--only-class CLASS]
                                               [--fresh-days N] [--cleaner-retention-days N] [--cleaner-list]

REPORT ONLY.  The doctor never deletes, moves, fetches or modifies anything.  Every subprocess goes
through `run_cmd`, which refuses any command that is not on an explicit read-only allowlist (git
status [--ignored], rev-parse, rev-list [--remotes=NAME], log, for-each-ref, branch --show-current,
config --get, remote get-url, worktree list; gh pr list, --state all for the PR states and --state open for
draft bodies; lsof -d cwd; du -sk -x).  `git diff` is
deliberately absent: it refreshes the index and rewrites `.git/index` in checkouts that belong to
other seats.  Every git call also runs with GIT_OPTIONAL_LOCKS=0 and core.fsmonitor=false so `git
status` cannot touch the index or run a repo-configured monitor command.

Discovery is the union of (a) `git worktree list --porcelain` in every integration tree, every
discovered full clone and every parent repo a `.git` file points to, and (b) a bounded directory
scan (`scan_plan`) of the places checkouts hide.  Results are deduplicated by real path, so the
~/Code/Socratic.Trade symlink and its target are one checkout.  Depth convention: the scan root is
depth 0, its children depth 1, and a checkout is found when its own depth is at most the limit.

Safety classes, in precedence order:
  TOOL-CACHE      a plugin or marketplace clone a tool manages (checkout.tool_cache).  It wins over
                  everything, is never a dropped ball and never in the attention lists; the class it
                  would have had is the first reason.  Still in `checkouts` and every count.
  ACTIVE          a live process has it as cwd, or it is CLAUDE_PROJECT_DIR or the doctor's cwd
  NEEDS-REVIEW    any positive reason removal could lose work (every reason is listed): dirty files,
                  ignored local state (a database, a .env; build output does not count), a
                  .janitor-keep marker, unpushed commits, an open PR, a fresh lane, and so on
  UNKNOWN         no known risk, but a needed fact could not be read (a failed git probe, a failed
                  gh lookup, a failed worktree list, git resolving the directory to another repo, a
                  lane whose age could not be read)
  SAFE-TO-REMOVE  clean, nothing unpushed, no open PR, nothing running (the evidence is listed)
A failed `gh` lookup or `lsof` never hides a dirty tree: known risks win over unknowns.

Fresh lanes.  A lane (nested, flat legacy, flat), review or harness-managed checkout whose
lane_age_days or idle_days is below FRESH_DAYS (7, `--fresh-days N`), and whose HEAD has no merged-PR
evidence (pr_state MERGED, or CLOSED with HEAD equal to the PR head), is NEEDS-REVIEW with the reason
"fresh lane: age Nd, idle Nd, not merged" and can never be SAFE-TO-REMOVE: a lane that young has had no
time to merge, and the disk janitor retires idle lanes by file mtime.  Merged evidence overrides.
Integration trees and places outside the map ignore age; an unreadable age on a lane gives UNKNOWN.

Cleaner contract.  SAFE-TO-REMOVE alone must never decide a deletion, because a fresh, clean, pushed
lane reads SAFE.  `cleaner_candidates` (JSON top level; `--cleaner-list` prints it) holds the real paths
of checkouts that satisfy ALL of: SAFE-TO-REMOVE, merged-PR evidence, lane_age_days and idle_days both
known and at least max(--fresh-days, FRESH_DAYS), unless --cleaner-retention-days sets an explicit
1-to-90-day floor; no .janitor-keep, lsof worked and no process
cwd, a lane/review/managed location, not a tool cache, no read errors, a successful gh lookup for its
repo (`gh_repos`), a linked worktree its parent registers (removal is `git worktree remove`), and no
other checkout inside it.  A saved report carries generated_at, gh and lsof so a consumer can refuse
a stale or partial one.  The doctor never creates a .janitor-keep marker: one makes the checkout
NEEDS-REVIEW for good.

Fleet repos squash-merge and delete the branch, so ancestry says nothing.  Merged state comes from
one bulk `gh pr list` call per repo, matched by headRefName and headRefOid.  A merged PR whose head
equals local HEAD covers the checkout, and that evidence is applied before any unpushed or
detached-HEAD reason is recorded.  When gh is missing or fails the PR state is UNKNOWN, never NONE.

Lane signals (open-loops F4, report only, schema 2 additive).  Every field below is read from files in the
checkout's own git dir (`.git/worktrees/<name>` for a linked worktree) and work tree, from the same git
calls the doctor already made, or from the PR list.  The allowlist did not change.
  git_op_in_progress  the names of MERGE_HEAD, rebase-merge, rebase-apply, CHERRY_PICK_HEAD, REVERT_HEAD,
                      BISECT_LOG, sequencer and index.lock that exist.  Any of them is a NEEDS-REVIEW
                      reason ("git operation in progress (...)") and keeps the lane out of
                      cleaner_candidates.  index_lock_age_hours says how old the lock is;  one over an hour is
                      called possibly stale in the reason, and is still held back:  the doctor never
                      removes a lock and cannot tell a crash from a running command.
  dirty_oldest_age_hours, dirty_newest_mtime
                      over every dirty path:  tracked edits, staged changes, UNTRACKED files (a lane that only
                      made new files is not idle, and fleet-autopush commits those too) and, for a deletion,
                      the folder the file left.  Ignored files are excluded.  A folded untracked folder is
                      listed file by file with one more `git status --untracked-files=all`.  lstat only, so a
                      symlink is never followed.  At most DIRTY_STAT_CAP paths are read;  dirty_times_partial
                      says the list was cut or the full listing failed.
  last_change_at, last_change_basis
                      the newest of the dirty file times, the index mtime, the HEAD reflog mtime
                      (`logs/HEAD`) and the last commit time, and which one won.  The index mtime is weak
                      evidence:  any tool's plain `git status` rewrites the index, so it can only make a lane
                      look busier than it is.  null when the dirty listing could not be read, because an
                      unknown must not read as quiet.
  never_pushed, never_pushed_age_hours
                      a branch with no upstream whose commits no trusted remote has (unpushed above 0);  null
                      for a detached HEAD or an unreadable fact;  false once a merged PR covers the commits.
                      The age is the committer date of the oldest of those commits (last line of
                      `git rev-list HEAD --not --remotes=...`, then `git log -1` on it), skipped above
                      NEVER_PUSHED_LIST_CAP commits.
  keep                the `.janitor-keep` marker read as `key: value` lines (reason, by, set, expires,
                      board):  present, valid, reason, by, set_on, expires, expired, board, problem.  The
                      marker is only read when it is a regular file (never through a symlink, never a FIFO), at
                      most KEEP_READ_LIMIT bytes and KEEP_MAX_LINES lines;  reason, by and board are cleaned of
                      control characters and capped, and are UNTRUSTED text for a consumer to quote.  A bare
                      expires date lasts through that day, UTC.  A legacy empty marker is valid false.  Any
                      present marker, valid or not, expired or not, keeps `janitor_keep` true:  expiry tells a
                      person to look again and never permits a delete.
  pr_is_auto_draft, auto_draft_seat_commit
                      an OPEN PR that is a draft carrying the `fleet-autopush` label or, for a draft without the
                      label, the body marker `<!-- fleet-autopush:auto-draft v1 -->` (one extra
                      `gh pr list --state open --json number,body` per repo that has such a draft for a checkout;
                      if it fails the answer is null).  True only when every open PR for the branch is one,
                      false when any is an ordinary PR, null when it cannot be told.  auto_draft_seat_commit is
                      whether the branch TIP is a commit made after the draft opened (PR createdAt) that has no
                      `Fleet-Autopush: v1` trailer.  Approximation:  only the tip is looked at, so a seat commit
                      under a later autopush commit reads as no seat commit, and a seat that forges the trailer
                      only makes the lane look unattended.
dropped_ball treats an open PR as covering the lane except for an auto-draft with auto_draft_seat_commit false:
the draft holds what the auto-commit saved, not what changed after it, so a dirty or unpushed lane under it is a
dropped ball.  A null auto_draft or auto_draft_seat_commit keeps the old rule (an open PR covers the lane).

Layout v2 (owner decision 2026-10-09).  Each checkout also carries `layout_status`, `layout_reasons` and, for a
legacy checkout whose new home is known, `layout_target` (see `layout.explain_layout`): `correct` is
lanes/<Repo>/<seat>-<slug>, <slug>-<hex> (Claude desktop) or review-pr-<n>; `legacy-migrate` is an old prefix
folder (lanes/fleet), ~/.codex/worktrees or a flat ~/apps lane (the last is not moved by the migration); `legacy` is lanes/_managed and lanes/_review;
`codex-managed` is lanes/_codex; `tool-managed` is another harness's own folder; `human` is the integration
tree; `wrong` is a temp dir, a checkout directly under ~/Code, or a worktree inside ~/Code/<Repo>
(.claude/worktrees, .muse/worktrees, reported as the WRONG-PLACE anomaly).  The location classes, the safety
classes, the strict exit code and the cleaner contract do not change: a legacy or wrong place keeps the class it
always had, so the cleaners and the HogHunter vacuum see what they saw before.

JSON schema 2 = schema 1 plus the top-level fresh_days, cleaner_min_days, gh_repos and
cleaner_candidates, summary.cleaner_candidates, and the TOOL-CACHE safety class, plus the additive lane-signal
fields above (git_op_in_progress through auto_draft_seat_commit, and `keep`).  Exit codes: 0, 2 for
`--strict` hits, 64 for a usage error.

Tests: fleet_lanes/tests/test_doctor.py (real temp git repos; no network).
"""
from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import datetime as _dt
import fnmatch
import json
import os
import re
import signal
import socket
import stat as _stat
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from . import layout as L
from . import placement as P

__all__ = [
    "FRESH_DAYS",
    "GIT_OP_FILES",
    "IGNORED_LIST_CAP",
    "KEEP_ABSENT",
    "SCHEMA",
    "TOOL_CACHE_SAFETY",
    "Checkout",
    "CmdResult",
    "CommandRefused",
    "PrMatch",
    "ScanSpec",
    "WorktreeRecord",
    "add_draft_bodies",
    "assess",
    "build_report",
    "check_allowed",
    "cleaner_age_floor",
    "cleaner_candidates",
    "count_status",
    "dirty_times",
    "find_git_dirs",
    "git_ops_in_progress",
    "has_merged_evidence",
    "is_cleaner_candidate",
    "main",
    "make_gh_body_fetcher",
    "make_gh_fetcher",
    "make_lsof_reader",
    "match_pr",
    "parse_keep_marker",
    "parse_lsof",
    "parse_owner_repo",
    "parse_status_entries",
    "parse_worktree_porcelain",
    "redact_text",
    "redact_url",
    "render_text",
    "run_cmd",
    "scan_plan",
    "split_ignored",
]

SCHEMA = 2

# A lane younger than this (by creation or by last activity) that has not merged is never
# SAFE-TO-REMOVE.  The same number is the floor of the cleaner contract.  `--fresh-days N` changes the
# label rule; the cleaner floor is max(N, FRESH_DAYS), so no option makes a younger lane removable.
FRESH_DAYS = 7
TOOL_CACHE_SAFETY = "TOOL-CACHE"

# --------------------------------------------------------------------------- safe subprocess runner

# Hard caps in seconds.  git, lsof and du follow the spec (20, 20, 30).  gh gets longer because one
# bulk call lists up to 500 PRs over the network; a timeout there only yields PR state UNKNOWN.
_TIMEOUTS = {"git": 20.0, "gh": 60.0, "lsof": 20.0, "du": 30.0}

# Inherited variables that would point git at some other repository or index.  A hook that exports
# GIT_INDEX_FILE would otherwise make `git status` write a different index.
_STRIP_ENV = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX", "GIT_INDEX_VERSION",
)
_FORCED_ENV = {
    "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat",
    "GIT_NO_LAZY_FETCH": "1", "GH_PROMPT_DISABLED": "1", "GH_PAGER": "cat", "NO_COLOR": "1",
    "GH_NO_UPDATE_NOTIFIER": "1", "GH_NO_EXTENSION_UPDATE_NOTIFIER": "1",
}

# `--ignored` only adds `!!` lines to the listing.  It reads the working tree the same way the
# untracked scan does and writes nothing; the other modes (`--ignored=matching`) stay refused.
_STATUS_FLAGS = frozenset({
    "--porcelain", "--porcelain=v1", "--untracked-files=normal", "--untracked-files=all",
    "--untracked-files=no", "--no-renames", "--branch", "--ignore-submodules=all",
    "--ignore-submodules=dirty", "--ignored",
})
_REVPARSE_FLAGS = frozenset({
    "--verify", "-q", "--quiet", "--short", "--git-dir", "--git-common-dir", "--show-toplevel",
    "--is-inside-work-tree", "--abbrev-ref", "--is-bare-repository",
})
_REVLIST_FLAGS = frozenset({"--count", "--branches", "--remotes", "--not", "--all", "--tags"})
# `--remotes=NAME` limits the "already pushed" test to one remote's tracking refs.  NAME is a plain
# remote name, never a path or an option.
_REMOTES_ARG = re.compile(r"^--remotes=[A-Za-z0-9][A-Za-z0-9._-]*$")
_CONFIG_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_GH_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_GH_FIELDS = re.compile(r"^[A-Za-z]+(,[A-Za-z]+)*$")


class CommandRefused(ValueError):
    """The command is not on the read-only allowlist, so it was never started."""


@dataclass(frozen=True)
class CmdResult:
    """What a command did.  `rc` is None when it never ran to completion."""

    rc: int | None
    out: str = ""
    err: str = ""
    timed_out: bool = False
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.rc == 0 and not self.timed_out and not self.error

    def failure_text(self) -> str:
        """One short line that says why the command failed, with credentials redacted."""
        if self.timed_out:
            return "timed out"
        if self.error:
            return redact_text(self.error)[:120]
        first = next((ln for ln in self.err.splitlines() if ln.strip()), "")
        return redact_text(first.strip())[:120] or f"exit {self.rc}"


def _positional(tok: str) -> bool:
    """A revision, ref or name: never an option, so it cannot change what a command does."""
    return bool(tok) and not tok.startswith("-") and "\x00" not in tok and "\n" not in tok


def _flags_then_positionals(rest: Sequence[str], flags: frozenset[str], prefixes: Sequence[str] = ()) -> bool:
    for tok in rest:
        if tok in flags or any(tok.startswith(p) for p in prefixes):
            continue
        if not _positional(tok):
            return False
    return True


def _git_allowed(args: Sequence[str]) -> bool:
    if not args or any("\x00" in a for a in args):
        return False
    sub, rest = args[0], list(args[1:])
    if sub == "status":
        return all(a in _STATUS_FLAGS for a in rest)
    if sub == "rev-parse":
        return _flags_then_positionals(rest, _REVPARSE_FLAGS)
    if sub == "rev-list":
        return _flags_then_positionals([a for a in rest if not _REMOTES_ARG.match(a)], _REVLIST_FLAGS,
                                       ("--max-count=",))
    if sub == "log":
        # `git log --output=FILE` writes a file, so only -1 and a format are accepted as options.
        return _flags_then_positionals(rest, frozenset({"-1", "--no-show-signature"}), ("--format=",))
    if sub == "for-each-ref":
        return _flags_then_positionals(rest, frozenset({"--contains"}), ("--format=", "--count=", "--sort="))
    if sub == "branch":
        return rest == ["--show-current"]
    if sub == "config":
        return len(rest) == 2 and rest[0] == "--get" and bool(_CONFIG_KEY.match(rest[1]))
    if sub == "remote":
        return len(rest) == 2 and rest[0] == "get-url" and _positional(rest[1])
    if sub == "worktree":
        return rest in (["list"], ["list", "--porcelain"])
    return False


def _gh_allowed(args: Sequence[str]) -> bool:
    if list(args[:2]) != ["pr", "list"]:
        return False
    checks: dict[str, Callable[[str], bool]] = {
        "--repo": lambda v: bool(_GH_REPO.match(v)),
        "--state": lambda v: v in ("open", "closed", "merged", "all"),
        "--limit": lambda v: v.isdigit() and 1 <= int(v) <= 1000,
        "--json": lambda v: bool(_GH_FIELDS.match(v)),
    }
    seen: set[str] = set()
    rest = list(args[2:])
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok.startswith("--") and "=" in tok:
            flag, value = tok.split("=", 1)
            i += 1
        else:
            flag = tok
            value = rest[i + 1] if i + 1 < len(rest) else None
            i += 2
        if flag not in checks or value is None or flag in seen or not checks[flag](value):
            return False
        seen.add(flag)
    return "--repo" in seen


def check_allowed(argv: Sequence[str]) -> str:
    """Return the tool name (git, gh, lsof, du) when `argv` is an allowlisted read-only command.
    Raises CommandRefused otherwise.  Only bare tool names are accepted as argv[0]."""
    if not argv or not all(isinstance(a, str) for a in argv):
        raise CommandRefused("empty or non-string command")
    tool, args = argv[0], list(argv[1:])
    ok = False
    if tool == "git":
        ok = _git_allowed(args)
    elif tool == "gh":
        ok = _gh_allowed(args)
    elif tool == "lsof":
        ok = args == ["-d", "cwd", "-Fpcn"]
    elif tool == "du":
        ok = len(args) == 3 and args[:2] == ["-sk", "-x"] and _positional(args[2])
    if not ok:
        raise CommandRefused("not on the read-only allowlist: " + " ".join(argv[:4]))
    return tool


def _child_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _STRIP_ENV}
    env.update(_FORCED_ENV)
    return env


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)  # start_new_session makes the pgid equal the pid
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def run_cmd(argv: Sequence[str], cwd: str | os.PathLike[str] | None = None,
            timeout: float | None = None) -> CmdResult:
    """The one place a subprocess starts.

    Refuses anything not on the allowlist (CommandRefused, before any process exists), sets
    GIT_OPTIONAL_LOCKS=0 and LC_ALL=C, strips inherited GIT_DIR and friends, and enforces a
    timeout: the smaller of `timeout` and the tool's cap (20 seconds, 30 for du).  git gets
    `--no-optional-locks -c core.fsmonitor=false` added here, so a caller cannot supply its own
    global options.  A timed-out command's whole process group is killed.
    """
    tool = check_allowed(argv)
    cap = _TIMEOUTS[tool]
    limit = cap if timeout is None else min(float(timeout), cap)
    full = list(argv)
    if tool == "git":
        full = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *argv[1:]]
    try:
        proc = subprocess.Popen(
            full, cwd=os.fspath(cwd) if cwd is not None else None, env=_child_env(),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as exc:
        return CmdResult(None, error=f"{type(exc).__name__}: {exc}")
    try:
        out, err = proc.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        try:
            proc.communicate(timeout=5)
        except Exception:  # noqa: BLE001 - the process is already dead; reaping is best effort
            pass
        return CmdResult(None, timed_out=True)
    return CmdResult(proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"))


# --------------------------------------------------------------------------- credentials

# Userinfo runs up to the LAST `@` before the host, because a password pasted into a remote may hold
# `/` or `@` unencoded.  After the user name only `:` or `@` may continue it, so a path such as
# https://registry.npmjs.org/@scope/pkg (a `/` straight after the host) is not mistaken for userinfo.
_URL_USERINFO = re.compile(
    r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)(?P<userinfo>[^/@:\s]*(?:[:@]\S*)?)@(?=[A-Za-z0-9\[])")
# scp-style remotes have no scheme: `user@host:path`, and some people put the token in the user slot.
_SCP_URL = re.compile(r"^(?P<user>[^/@\s]+)@(?P<host>[^/@:\s]+):")
_SCP_TEXT = re.compile(
    r"(?<![\w@/.:%+~-])(?P<user>[A-Za-z0-9._~%+:-]+)@(?P<host>[A-Za-z0-9][A-Za-z0-9.-]*):(?=\S)")


def redact_url(url: str) -> str:
    """Replace userinfo in a URL with REDACTED (user:token@host becomes REDACTED@host), including
    passwords that hold `/` or `@` and a token in the user slot of an scp-style remote.  The
    conventional ssh user `git` carries no secret and is kept."""
    def repl(m: re.Match) -> str:
        return m.group(0) if m.group("userinfo") == "git" else f"{m.group('scheme')}REDACTED@"
    out = _URL_USERINFO.sub(repl, url)
    if "://" not in out:
        out = _SCP_URL.sub(
            lambda m: m.group(0) if m.group("user") == "git" else f"REDACTED@{m.group('host')}:", out)
    return out


def redact_text(text: str) -> str:
    """Redact credentials in free text such as command stderr."""
    out = _URL_USERINFO.sub(lambda m: f"{m.group('scheme')}REDACTED@", text)
    return _SCP_TEXT.sub(
        lambda m: m.group(0) if m.group("user") == "git" else f"REDACTED@{m.group('host')}:", out)


_GITHUB_REMOTE = re.compile(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", re.IGNORECASE)


def parse_owner_repo(url: str | None) -> str | None:
    """OWNER/NAME for a GitHub remote (https, ssh or scp form), else None."""
    if not url:
        return None
    m = _GITHUB_REMOTE.search(url.strip())
    return f"{m.group(1)}/{m.group(2)}" if m else None


# --------------------------------------------------------------------------- parsing helpers

@dataclass(frozen=True)
class WorktreeRecord:
    """One entry of `git worktree list --porcelain`."""

    path: str
    head: str | None = None
    branch: str | None = None
    detached: bool = False
    bare: bool = False
    locked: bool = False
    prunable: str | None = None  # the reason git gave, or "" when it gave none


def parse_worktree_porcelain(text: str) -> list[WorktreeRecord]:
    """Parse `git worktree list --porcelain`.  The first record is the main worktree."""
    records: list[WorktreeRecord] = []
    cur: dict[str, object] = {}

    def flush() -> None:
        if "path" in cur:
            records.append(WorktreeRecord(**cur))  # type: ignore[arg-type]
        cur.clear()

    for line in text.splitlines():
        if not line.strip():
            flush()
            continue
        key, _, value = line.partition(" ")
        if key == "worktree":
            flush()
            cur["path"] = value
        elif key == "HEAD":
            cur["head"] = value
        elif key == "branch":
            cur["branch"] = value.removeprefix("refs/heads/")
        elif key == "detached":
            cur["detached"] = True
        elif key == "bare":
            cur["bare"] = True
        elif key == "locked":
            cur["locked"] = True
        elif key == "prunable":
            cur["prunable"] = value
    flush()
    return records


def count_status(porcelain: str) -> tuple[int, int]:
    """(tracked-modified, untracked) from `git status --porcelain=v1`.  Tracked counts every line
    that is not `??` (staged, unstaged, deleted, renamed, conflicted)."""
    tracked = untracked = 0
    for line in porcelain.splitlines():
        if not line.strip():
            continue
        if line.startswith("??"):
            untracked += 1
        elif not line.startswith("!!"):
            tracked += 1
    return tracked, untracked


# Ignored paths that a build or a tool puts back by itself.  Anything else that git ignores is
# local state (a SQLite file, a dataset, a .env) that exists nowhere but this directory.
_REGENERABLE_NAMES = frozenset({
    "node_modules", ".DS_Store", ".build", "build", "dist", ".next", "__pycache__", "DerivedData", ".venv",
    "venv", ".pytest_cache", ".mypy_cache", ".ruff_cache",
})
_REGENERABLE_GLOBS = (
    "*.tsbuildinfo", "*.pyc", "dist-*",
    # A generated Xcode project:  XcodeGen writes muster/Muster.xcodeproj from the tracked
    # muster/project.yml, so the project directory is build output too.
    "*.xcodeproj",
)
# A generated directory and the one artifact inside it that is build output:  (the directory, the
# artifact suffix).  The pair is needed because the directory alone is not enough:  the fleet's own
# skill pack archives live under docs/fleet-skills/by-seat/<seat>/<skill>.zip, and the skill installer
# writes them and rewrites them whenever the pack changes, so they are build output and not state
# that exists nowhere but this directory.  A lane the installer has run holds hundreds of them, and
# counting them as local state kept a lane whose work was already merged.  Only the archive counts:
#  a local-only file under the same tree is real state and must still be named.
_REGENERABLE_DIR_ARTIFACTS = (("fleet-skills", ".zip"),)
# How many files a collapsed ignored tree may hold before the walk gives up and the entry stays
# local state.  A tree that big is not a pack of archives.
_COLLAPSED_TREE_FILE_CAP = 2000
KEEP_MARKER = ".janitor-keep"  # has its own reason in assess, so it is not "ignored local state" too
# What a checkout without a marker reports in `keep`.  `problem` says why a present marker is not valid.
KEEP_ABSENT = {"present": False, "valid": False, "reason": None, "by": None, "set_on": None, "expires": None,
               "expired": False, "board": None, "problem": None}
IGNORED_LIST_CAP = 50
_QUOTED_ESCAPE = re.compile(r"\\([0-7]{3}|.)", re.DOTALL)
_SIMPLE_ESCAPES = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, '"': 34, "\\": 92}


def _unquote_porcelain(text: str) -> str:
    """Undo git's C-style quoting of a path that holds spaces, quotes or non-ASCII bytes."""
    if len(text) < 2 or text[0] != '"' or text[-1] != '"':
        return text
    body, out, pos = text[1:-1], bytearray(), 0
    for m in _QUOTED_ESCAPE.finditer(body):
        out += body[pos:m.start()].encode("utf-8")
        tok = m.group(1)
        out.append((int(tok, 8) & 0xFF) if len(tok) == 3 else _SIMPLE_ESCAPES.get(tok, ord(tok[0]) & 0xFF))
        pos = m.end()
    out += body[pos:].encode("utf-8")
    return out.decode("utf-8", "replace")


def split_ignored(
    porcelain: str, root: str | os.PathLike[str] | None = None
) -> tuple[list[str], int]:
    """(local-state paths, count of regenerable ones) from the `!!` lines of `git status --ignored`.
    A path is regenerable when any component of it is a known build or cache name or matches a
    build-artifact glob.  A directory keeps its trailing slash.  `root` is the checkout the paths
    are relative to:  it is what lets a collapsed directory entry be read against the tree it
    names,  and without it such an entry stays local state,  which is the safe answer.  With a
    root, an Info.plist the checkout's own XcodeGen spec (a project.yml in one of its ancestor
    directories) names as a target's info path is regenerable too:  `xcodegen generate` rewrites
    that exact file from the spec, so it is build output even though its name alone is not."""
    local: list[str] = []
    regenerable = 0
    for line in porcelain.splitlines():
        if not line.startswith("!! "):
            continue
        path = _unquote_porcelain(line[3:])
        parts = [part for part in path.split("/") if part]
        if not parts or path == KEEP_MARKER:
            continue
        if _is_regenerable_path(path, parts, root) or _collapsed_tree_is_regenerable(root, path):
            regenerable += 1
        else:
            local.append(path)
    return local, regenerable


def _is_regenerable_path(
    path: str, parts: list[str], root: str | os.PathLike[str] | None = None
) -> bool:
    """Whether one path is build output on its own.

    A known build or cache name, a build-artifact glob, or the generated artifact of a known
    generated directory.  With the checkout to read, also an Info.plist an XcodeGen spec in
    the checkout names as an info path (see split_ignored).
    """
    if any(part in _REGENERABLE_NAMES
           or any(fnmatch.fnmatchcase(part, pat) for pat in _REGENERABLE_GLOBS)
           for part in parts):
        return True
    if any(part == directory and path.endswith(suffix)
           for part in parts
           for directory, suffix in _REGENERABLE_DIR_ARTIFACTS):
        return True
    return (
        root is not None
        and parts[-1:] == ["Info.plist"]
        and _xcodegen_generated_plist(root, path)
    )


_XCODEGEN_INFO_KEY = re.compile(r"^(\s*)info:\s*$")
_XCODEGEN_PATH_KEY = re.compile(r"^\s*path:\s*['\"]?([^'\"\s]+)['\"]?\s*$")


def _xcodegen_info_paths(spec: Path) -> frozenset[str]:
    """The info paths one project.yml declares:  the `path:` of each target's `info:` block.

    A light indentation scan, not a YAML parse:  an `info:` key's block is the lines more
    indented than it, up to the first line indented the same or less, and only a `path:` line
    inside such a block counts.  An unreadable spec declares nothing.
    """
    try:
        lines = spec.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return frozenset()
    found: set[str] = set()
    i = 0
    while i < len(lines):
        m = _XCODEGEN_INFO_KEY.match(lines[i])
        if m is None:
            i += 1
            continue
        indent = len(m.group(1))
        i += 1
        while i < len(lines):
            line = lines[i]
            if line.strip() and len(line) - len(line.lstrip()) <= indent:
                break
            pm = _XCODEGEN_PATH_KEY.match(line)
            if pm is not None:
                found.add(pm.group(1))
            i += 1
    return frozenset(found)


def _xcodegen_generated_plist(root: str | os.PathLike[str], path: str) -> bool:
    """Whether the checkout's own XcodeGen spec generates the Info.plist at `path`.

    Every ancestor directory of the plist, the checkout root included, may hold the spec
    (BotFleet keeps it at ios/project.yml for ios/App/Info.plist);  the plist counts only
    when a spec names its path relative to the spec's own directory as an info path.  A
    plist no spec names stays local state:  a hand-kept plist can hold values that exist
    nowhere else, and the name alone proves nothing.
    """
    parts = [part for part in path.split("/") if part]
    if ".." in parts:
        return False
    base = Path(root)
    for cut in range(len(parts) - 1, -1, -1):
        spec_dir = parts[:cut]
        relative = "/".join(parts[cut:])
        if relative in _xcodegen_info_paths(base.joinpath(*spec_dir, "project.yml")):
            return True
    return False


def _collapsed_tree_is_regenerable(root, path: str) -> bool:
    """Whether a wholly-ignored directory holds nothing but build output.

    Git folds a wholly-ignored subtree into one trailing-slash entry,  and the entry it folds is
    the topmost wholly-ignored directory,  so the archives of a skill pack arrive as the
    directory that holds them and not as archive paths.  The entry is build output only when every
    file under it is build output on its own:  a local-only file under the same tree is state and
    has to stay named.  Without the tree to look at,  the answer is no and the entry stays local
    state.  The walk is capped,  and a tree too large to read stays local state.
    """
    if root is None or not path.endswith("/"):
        return False
    tree = Path(root) / path.rstrip("/")
    seen = 0
    try:
        for directory, _dirs, files in os.walk(tree):
            for name in files:
                seen += 1
                if seen > _COLLAPSED_TREE_FILE_CAP:
                    return False
                relative = (Path(directory) / name).relative_to(root).as_posix()
                if not _is_regenerable_path(relative, relative.split("/"), root):
                    return False
    except (OSError, ValueError):
        # A path that climbs out of the checkout,  or one that is absolute,  names a tree that
        # is not under the root:  relative_to refuses it,  and the walk may yield files that
        # are not relative to the root at all.  The answer is local state,  never a crash.
        return False
    return seen > 0


def parse_lsof(text: str) -> list[tuple[int, str, str]]:
    """(pid, command, cwd path) rows from `lsof -d cwd -Fpcn`."""
    rows: list[tuple[int, str, str]] = []
    pid = -1
    comm = ""
    for line in text.splitlines():
        if not line:
            continue
        tag, value = line[0], line[1:]
        if tag == "p":
            try:
                pid = int(value)
            except ValueError:
                pid = -1
            comm = ""
        elif tag == "c":
            comm = value
        elif tag == "n" and pid >= 0 and value.startswith("/"):
            rows.append((pid, comm, value))
    return rows


# --------------------------------------------------------------------------- PR matching

DEFAULT_BRANCHES = frozenset({"main", "master"})
GH_LIMIT = 500
GH_FIELDS = "number,state,headRefName,headRefOid,mergedAt,closedAt,isDraft,labels,createdAt"

# What fleet-autopush (open-loops C1-3) puts on the draft PR it opens, and on the commits it makes.  The label
# is the main signal.  The body marker covers a draft opened while the label was missing, and is read with one
# small extra call (`make_gh_body_fetcher`) that only runs for an open draft without the label.
AUTOPUSH_LABEL = "fleet-autopush"
AUTOPUSH_MARKER = "<!-- fleet-autopush:auto-draft v1 -->"
_AUTOPUSH_TRAILER = re.compile(r"^Fleet-Autopush:[ \t]*v1[ \t]*$", re.MULTILINE)


@dataclass(frozen=True)
class PrMatch:
    """How a checkout relates to pull requests.

    state: OPEN | MERGED | CLOSED | BEYOND-MERGED | NONE | UNKNOWN | N/A.  MERGED and CLOSED mean
    local HEAD is covered by a PR head that lives on GitHub (so unpushed commits are not at risk).
    BEYOND-MERGED means a merged PR exists for this branch but HEAD has commits past its head.

    The last three fields describe an OPEN match only.  `auto_draft` is True when every matched open PR
    is a draft opened by fleet-autopush, False when any of them is an ordinary PR (it covers the lane),
    and None when that could not be told (the PR record has no draft or label data, or a draft without
    the label whose body could not be read).  `opened_at` is the epoch second the newest open PR was
    created.  `seat_commit` is filled in later by `build_report` for an auto-draft: True when the branch
    tip is a commit made after the draft opened that fleet-autopush did not make.
    """

    state: str
    number: int | None = None
    basis: str = ""
    beyond: int | None = None  # commits past the merged head; None when it could not be counted
    auto_draft: bool | None = None
    opened_at: float | None = None
    seat_commit: bool | None = None


def _epoch(text: object) -> float | None:
    """Epoch seconds from an ISO 8601 stamp.  Python 3.9 rejects a trailing Z, so it is rewritten.  A stamp
    without a zone is read as UTC."""
    if not isinstance(text, str) or not text:
        return None
    try:
        when = _dt.datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=_dt.timezone.utc)
    return when.timestamp()


def _auto_draft_of(pr: Mapping[str, object]) -> bool | None:
    """True for a draft PR carrying the fleet-autopush label or the body marker, False for any PR known
    not to be one, None when the record cannot say (a missing field).  The body is only ever searched for
    the marker; it is not kept."""
    is_draft, labels = pr.get("isDraft"), pr.get("labels")
    if not isinstance(is_draft, bool):
        return None
    if not is_draft:
        return False
    if isinstance(labels, list) and any(isinstance(lab, Mapping) and lab.get("name") == AUTOPUSH_LABEL
                                        for lab in labels):
        return True
    body = pr.get("body")
    if isinstance(body, str):
        return AUTOPUSH_MARKER in body
    return None  # a draft without the label whose body was not read: it may still carry the marker


def _auto_draft_summary(opens: Sequence[Mapping[str, object]]) -> tuple[bool | None, float | None]:
    """(auto_draft, opened_at) over every open PR that matched the checkout.  One ordinary open PR is
    enough to cover the lane, so any False wins; otherwise any None makes the answer None."""
    kinds = [_auto_draft_of(p) for p in opens]
    if any(k is False for k in kinds):
        return False, None
    if any(k is None for k in kinds):
        return None, None
    newest = max(opens, key=lambda p: int(p.get("number") or 0))
    return True, _epoch(newest.get("createdAt"))


def match_pr(branch: str | None, head_sha: str | None, prs: Sequence[Mapping[str, object]] | None, *,
             truncated: bool = False, beyond: Callable[[str], int | None] | None = None,
             limit: int = GH_LIMIT) -> PrMatch:
    """Match a checkout against one repo's bulk PR list by headRefName and headRefOid.

    `prs` None means the lookup failed or was skipped (UNKNOWN).  `truncated` is true when the list
    hit the --limit, so "no match" cannot be trusted.  `beyond(oid)` returns the number of commits
    in HEAD that are not reachable from `oid`, or None when the object is not in the local repo.
    """
    if prs is None:
        return PrMatch("UNKNOWN", basis="gh lookup failed or skipped")
    matched: list[tuple[Mapping[str, object], bool, bool]] = []
    for pr in prs:
        by_name = bool(branch) and pr.get("headRefName") == branch
        by_sha = bool(head_sha) and pr.get("headRefOid") == head_sha
        if by_name or by_sha:
            matched.append((pr, by_name, by_sha))

    def newest(items: list[Mapping[str, object]]) -> Mapping[str, object]:
        return max(items, key=lambda p: int(p.get("number") or 0))

    opens = [p for p, _, _ in matched if p.get("state") == "OPEN"]
    if opens:
        pr = newest(opens)
        auto, opened = _auto_draft_summary(opens)
        return PrMatch("OPEN", int(pr["number"]), "open PR for this branch or HEAD", auto_draft=auto, opened_at=opened)
    exact_merged = [p for p, _, s in matched if s and p.get("state") == "MERGED"]
    if exact_merged:
        pr = newest(exact_merged)
        return PrMatch("MERGED", int(pr["number"]), "HEAD equals the head of a merged PR")
    exact_closed = [p for p, _, s in matched if s and p.get("state") == "CLOSED"]
    if exact_closed:
        pr = newest(exact_closed)
        return PrMatch("CLOSED", int(pr["number"]), "HEAD equals the head of a closed (unmerged) PR")
    named_merged = [p for p, n, _ in matched if n and p.get("state") == "MERGED"]
    if named_merged:
        pr = newest(named_merged)
        oid = str(pr.get("headRefOid") or "")
        count = beyond(oid) if (beyond is not None and oid) else None
        if count == 0:
            return PrMatch("MERGED", int(pr["number"]), "HEAD is contained in the head of a merged PR", 0)
        return PrMatch("BEYOND-MERGED", int(pr["number"]),
                       "merged PR head is not local; cannot compare" if count is None
                       else "HEAD has commits past the merged PR head", count)
    if truncated:
        return PrMatch("UNKNOWN", basis=f"PR list hit the {limit} limit and had no match")
    return PrMatch("NONE", basis="no PR matches this branch or HEAD")


def make_gh_fetcher(run: Callable[..., CmdResult] = run_cmd,
                    limit: int = GH_LIMIT) -> Callable[[str], list[dict] | None]:
    """A fetcher for ONE bulk `gh pr list` call per repo.  Returns the PR list or None on failure."""
    def fetch(repo: str) -> list[dict] | None:
        res = run(["gh", "pr", "list", "--repo", repo, "--state", "all", "--limit", str(limit),
                   "--json", GH_FIELDS], None, None)
        if not res.ok:
            return None
        try:
            data = json.loads(res.out or "[]")
        except ValueError:
            return None
        return data if isinstance(data, list) else None
    return fetch


GH_BODY_LIMIT = 100


def make_gh_body_fetcher(run: Callable[..., CmdResult] = run_cmd) -> Callable[[str], dict[int, str] | None]:
    """A fetcher for the bodies of one repo's OPEN PRs: number -> body.  It exists only to find the
    auto-draft marker on a draft that lacks the label, so it asks for open PRs alone (a short list) and a
    failure costs nothing but that answer (the PR then reads auto_draft None).  None means it failed."""
    def fetch(repo: str) -> dict[int, str] | None:
        res = run(["gh", "pr", "list", "--repo", repo, "--state", "open", "--limit", str(GH_BODY_LIMIT),
                   "--json", "number,body"], None, None)
        if not res.ok:
            return None
        try:
            data = json.loads(res.out or "[]")
        except ValueError:
            return None
        if not isinstance(data, list):
            return None
        return {int(p["number"]): p.get("body") if isinstance(p.get("body"), str) else ""
                for p in data if isinstance(p, dict) and isinstance(p.get("number"), int)}
    return fetch


def _needs_body(pr: Mapping[str, object]) -> bool:
    """An open draft with label data, no fleet-autopush label and no body yet: the marker decides."""
    labels = pr.get("labels")
    return (pr.get("state") == "OPEN" and pr.get("isDraft") is True and isinstance(labels, list)
            and "body" not in pr
            and not any(isinstance(lab, Mapping) and lab.get("name") == AUTOPUSH_LABEL for lab in labels))


def add_draft_bodies(repo: str, prs: list[dict], fetch: Callable[[str], dict[int, str] | None] | None,
                     refs: Iterable[str] | None = None) -> tuple[list[dict], bool]:
    """(PR list with `body` added to each open draft that needs it, whether the lookup failed).  The
    input list is not changed.  `refs` (branch names and head shas of this repo's checkouts) limits the
    drafts that count, so another person's draft nobody has checked out costs no call.  Without a fetcher,
    or when no draft needs it, nothing is asked."""
    ours = None if refs is None else frozenset(refs)

    def wanted(pr: Mapping[str, object]) -> bool:
        return _needs_body(pr) and (ours is None or pr.get("headRefName") in ours or pr.get("headRefOid") in ours)
    if fetch is None or not any(wanted(p) for p in prs):
        return prs, False
    try:
        bodies = fetch(repo)
    except Exception:  # noqa: BLE001 - a failed lookup means "unknown", never a crash
        bodies = None
    if bodies is None:
        return prs, True
    return [({**p, "body": bodies[int(p["number"])]} if wanted(p) and int(p.get("number") or 0) in bodies else p)
            for p in prs], False


def make_lsof_reader(run: Callable[..., CmdResult] = run_cmd) -> Callable[[], list[tuple[int, str, str]] | None]:
    """One read-only `lsof -d cwd -Fpcn` call.  None means lsof failed (the answer is unknown)."""
    def read() -> list[tuple[int, str, str]] | None:
        res = run(["lsof", "-d", "cwd", "-Fpcn"], None, None)
        # lsof exits 1 when it could not read some processes but still prints the rest.
        if res.timed_out or res.error or res.rc not in (0, 1) or not res.out.strip():
            return None
        return parse_lsof(res.out)
    return read


# --------------------------------------------------------------------------- discovery

# Never descend into these anywhere.
SKIP_DIR_NAMES = frozenset({"node_modules", ".Trash", "Library", ".git"})
# Extra names skipped by the ~ scan: macOS-protected folders (opening them prompts for permission
# and iCloud-backed ones time out), and the two roots that have their own scans.
HOME_SKIP = frozenset({"Documents", "Desktop", "Downloads", "Pictures", "Movies", "Music", "Public",
                       "Applications", "apps", "Code"})
# Package-manager and toolchain caches.  They hold git clones that are downloads, not working
# copies, and the ~ scan goes three levels down, deep enough to walk into them.
HOME_CACHE_SKIP = frozenset({".cache", ".npm", ".cargo", ".rustup", ".nvm", ".pyenv", ".rbenv", ".volta",
                             ".pnpm-store", ".yarn", ".bun", ".gradle", ".m2"})
DEEP_DIRS = ("Documents", "Desktop", "Downloads")
STATIC_TMP_SCAN = ("/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp")

# (relative path under ~, depth)
_HARNESS_SCANS = (
    (".codex/worktrees", 3), (".cursor/worktrees", 3), (".ag/worktrees", 3), (".grok", 4),
    (".fx", 4), (".botfleet", 5), (".gemini/antigravity", 5), (".buzz", 3), ("conductor/workspaces", 3),
)


@dataclass(frozen=True)
class ScanSpec:
    label: str
    path: str
    depth: int
    check_root: bool = True
    skip: frozenset[str] = SKIP_DIR_NAMES


def default_tmp_scan_roots(env: Mapping[str, str]) -> list[Path]:
    """/tmp, /private/tmp, /var/tmp, /private/var/tmp and the TMPDIR directory, deduplicated by
    real path."""
    cands = list(STATIC_TMP_SCAN)
    tmpdir = (env.get("TMPDIR") or "").strip()
    if tmpdir and os.path.isabs(tmpdir):
        cands.append(tmpdir)
    seen: set[str] = set()
    out: list[Path] = []
    for raw in cands:
        real = os.path.realpath(raw)
        if real not in seen and os.path.isdir(real):
            seen.add(real)
            out.append(Path(real))
    return out


def scan_plan(roots: L.Roots, tmp_scan_roots: Iterable[str | os.PathLike[str]], deep: bool = False) -> list[ScanSpec]:
    """Where to look for `.git` entries.  Pure apart from listing ~/Code once."""
    specs: list[ScanSpec] = []
    for t in tmp_scan_roots:
        specs.append(ScanSpec("tmp", os.path.realpath(os.fspath(t)), 4, True))
    specs.append(ScanSpec("apps", os.fspath(roots.apps_root), 2, False))
    specs.append(ScanSpec("lanes", os.fspath(roots.lanes_root), 4, False))
    # The scan never follows symlinks, and a lanes/<Repo> folder stored on the external disk is one.  Each such
    # link gets its own scan, rooted at the link (so hits keep their ~/apps/lanes spelling), one level shallower.
    for link in L.external_links(roots):
        if link.status in ("ok", "renamed"):
            specs.append(ScanSpec(f"lanes/{link.name}", link.path, 3, False))
    specs.append(ScanSpec("code", os.fspath(roots.code_root), 1, False))
    try:
        with os.scandir(roots.code_root) as it:
            for entry in sorted(it, key=lambda e: e.name):
                for tool_dir, label in (("claude", "code-claude-worktrees"), ("muse", "code-muse-worktrees")):
                    wt = os.path.join(entry.path, f".{tool_dir}", "worktrees")
                    if os.path.isdir(wt):
                        specs.append(ScanSpec(label, os.path.realpath(wt), 1, False))
    except OSError:
        pass
    for rel, depth in _HARNESS_SCANS:
        specs.append(ScanSpec(rel, os.path.realpath(os.path.join(roots.home, rel)), depth, True))
    specs.append(ScanSpec("home", os.fspath(roots.home), 3, False, SKIP_DIR_NAMES | HOME_SKIP | HOME_CACHE_SKIP))
    if deep:
        for name in DEEP_DIRS:
            specs.append(ScanSpec(name.lower(), os.path.join(roots.home, name), 4, False))
    seen: set[tuple[str, int]] = set()
    unique: list[ScanSpec] = []
    for spec in specs:
        key = (spec.path.casefold() if roots.case_insensitive else spec.path, spec.depth)
        if key not in seen:
            seen.add(key)
            unique.append(spec)
    return unique


def find_git_dirs(root: str, max_depth: int, *, check_root: bool = True,
                  skip: frozenset[str] = SKIP_DIR_NAMES, found: set[str] | None = None,
                  fold: Callable[[str], str] = str) -> list[str]:
    """Directories at or below `root` that hold a `.git` entry (file or directory).

    Depth 0 is the root itself.  The walk stops at a checkout (nothing under one is reported
    separately), never follows symlinks, and skips `skip` names.  `check_root` False lets the root
    hold a `.git` (a dotfiles repo in ~) without ending the walk.  `found` is a set of folded
    paths already reported by earlier scans; those are skipped, not descended.
    """
    hits: list[str] = []
    stack: list[tuple[str, int]] = [(root, 0)]
    while stack:
        directory, depth = stack.pop()
        if found is not None and depth > 0 and fold(directory) in found:
            continue
        try:
            with os.scandir(directory) as it:
                entries = list(it)
        except OSError:
            continue
        if any(e.name == ".git" for e in entries) and (depth > 0 or check_root):
            hits.append(directory)
            continue
        if depth >= max_depth:
            continue
        for entry in entries:
            if entry.name in skip:
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append((entry.path, depth + 1))
            except OSError:
                continue
    return sorted(hits)


# --------------------------------------------------------------------------- the checkout record

KINDS = ("LINKED-WORKTREE", "FULL-CLONE", "ORPHAN")
_LANE_CLASSES = (L.LocationClass.LANE_NESTED, L.LocationClass.LANE_FLAT, L.LocationClass.LANE_FLAT_LEGACY)
# Where the fresh-lane rule and the cleaner contract apply: every lane, review checkout and
# harness-managed worktree.  LANE_FLAT is a lane too (it only appears under FLEET_LAYOUT=flat).
_LANE_LIKE = frozenset(str(c) for c in (*_LANE_CLASSES, L.LocationClass.REVIEW, L.LocationClass.MANAGED))

# Plugin and marketplace caches that tools keep as git clones.  They are not working copies.
_TOOL_CACHE = re.compile(
    r"(/plugins/(cache|marketplaces|managed)(/|$)|/installed-plugins(/|$)|/marketplace-cache(/|$)"
    r"|/\.tmp/marketplaces(/|$)|/\.codex/memories(/|$)|/antigravity-cli/brain(/|$))", re.IGNORECASE)


@dataclass
class Checkout:
    """One checkout.  Fields that start with an underscore are internal and not exported."""

    path: str
    realpath: str
    kind: str = ""
    parent_repo: str | None = None
    owner_repo: str | None = None
    remote_url: str | None = None
    scope: str = "unknown"  # fleet | third-party | unknown
    location_class: str = ""
    lane_root: str | None = None
    creating_tool: str = "unknown"
    creating_tool_basis: str = ""
    tool_cache: bool = False
    branch: str | None = None
    detached_sha: str | None = None
    head_sha: str | None = None
    last_commit: str | None = None
    lane_age_days: float | None = None
    idle_days: float | None = None
    dirty_tracked: int | None = None
    dirty_untracked: int | None = None
    ignored_local_count: int | None = None
    ignored_local: list[str] = field(default_factory=list)
    ignored_regenerable: int | None = None
    unpushed: int | None = None
    unpushed_all_branches: int | None = None
    newest_unpushed_age_hours: float | None = None
    has_stash: bool | None = None
    upstream: str | None = None
    upstream_state: str = "unknown"
    pr_state: str = "UNKNOWN"
    pr_number: int | None = None
    pr_basis: str = ""
    registered: bool | None = None
    registered_worktrees: int = 0
    locked: bool = False
    cwd_procs: list[str] | None = None
    active: bool | None = None
    janitor_keep: bool = False
    keep: dict = field(default_factory=lambda: dict(KEEP_ABSENT))
    git_op_in_progress: list[str] = field(default_factory=list)
    index_lock_age_hours: float | None = None
    dirty_oldest_age_hours: float | None = None
    dirty_newest_mtime: str | None = None
    dirty_times_partial: bool = False
    last_change_at: str | None = None
    last_change_basis: str | None = None
    never_pushed: bool | None = None
    never_pushed_age_hours: float | None = None
    pr_is_auto_draft: bool | None = None
    auto_draft_seat_commit: bool | None = None
    size_mb: float | None = None
    name_verdict: str | None = None
    name_reasons: list[str] = field(default_factory=list)
    layout_status: str = ""
    layout_reasons: list[str] = field(default_factory=list)
    layout_target: str | None = None
    branch_verdict: str = ""
    # Placement reporting (AFC-618), separate from everything the cleaners read.  `sanctioned` is the map's answer,
    # `cleanup_eligible` says a lane here may still be retired, and only the second one feeds cleaner_candidates.
    sanctioned: bool | None = None
    cleanup_eligible: bool | None = None
    placement_exception: str | None = None
    placement_exception_expired: bool = False
    placement_violation: bool = False
    placement_reason: str | None = None
    safety: str = "UNKNOWN"
    safety_reasons: list[str] = field(default_factory=list)
    dropped_ball: bool | None = False
    read_errors: list[str] = field(default_factory=list)
    found_by: list[str] = field(default_factory=list)
    _key: str = field(default="", repr=False)
    _admin: str | None = field(default=None, repr=False)
    _detached_referenced: bool | None = field(default=None, repr=False)
    _origin_local: str | None = field(default=None, repr=False)
    _remote_checked: bool = field(default=False, repr=False)
    _remote_notes: list[str] = field(default_factory=list, repr=False)
    _git_ok: bool = field(default=False, repr=False)  # git resolved this very directory
    _dirty_entries: list = field(default_factory=list, repr=False)  # (XY, path) of every non-ignored status line
    _dirty_listing_partial: bool = field(default=False, repr=False)  # the full untracked listing was not read

    def to_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in dataclasses.fields(self) if not f.name.startswith("_")}


@dataclass(frozen=True)
class _Ctx:
    roots: L.Roots
    registry: L.Registry
    run: Callable[..., CmdResult]
    now: float
    sizes: bool


@dataclass
class _Cand:
    path: str
    key: str
    sources: list[str]


def _call(ctx: _Ctx, argv: Sequence[str], cwd: str | None = None, timeout: float | None = None) -> CmdResult:
    """Run through the injected runner.  A refusal is a bug and propagates; anything else the
    runner raises becomes a failed result so one unreadable repo cannot stop the sweep."""
    try:
        return ctx.run(list(argv), cwd, timeout)
    except CommandRefused:
        raise
    except Exception as exc:  # noqa: BLE001 - an injected or flaky runner must not end the sweep
        return CmdResult(None, error=f"{type(exc).__name__}: {exc}")


def _read_text(path: str, limit: int = 4096) -> str | None:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return None


def _iso(epoch: float) -> str:
    return _dt.datetime.fromtimestamp(epoch, tz=_dt.timezone.utc).isoformat(timespec="seconds")


def _days(now: float, then: float | None) -> float | None:
    return None if then is None else round(max(0.0, now - then) / 86400.0, 1)


# --------------------------------------------------------------------------- lane signals (open-loops F4)

# Files and folders in a checkout's own git dir (`.git/worktrees/<name>` for a linked worktree, which is
# where git keeps them) that exist only while an operation is half done.  Presence checks only: nothing
# here runs git.  `index.lock` also appears for a moment during any git command, and a crash leaves it
# behind for good; it is reported either way, with its age, and the doctor never removes it.
GIT_OP_FILES = ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG",
                "sequencer", "index.lock")
STALE_LOCK_HOURS = 1.0
# A clone in the Code root more commits behind origin's default branch than this is reported.  The keeper moves a clean
# clone within minutes, so a clone this far back is one the keeper cannot move.
MAIN_CLONE_BEHIND_LIMIT = 20
DIRTY_STAT_CAP = 3000          # at most this many dirty paths are stat'ed per checkout; more sets dirty_times_partial
NEVER_PUSHED_LIST_CAP = 5000   # the oldest unpushed commit is looked up only for a lane with at most this many
KEEP_READ_LIMIT = 4096         # bytes of a .janitor-keep file that are read
KEEP_MAX_LINES = 40
KEEP_REASON_MAX = 200
KEEP_SHORT_MAX = 40
_KEEP_KEYS = ("reason", "by", "set", "expires", "board")
_SHA = re.compile(r"^[0-9a-f]{40,64}$")


def git_ops_in_progress(admin: str | None) -> list[str]:
    """The names from GIT_OP_FILES that exist in `admin`, in that order.  `lexists`, so a dangling symlink
    named like one still counts."""
    if not admin:
        return []
    return [name for name in GIT_OP_FILES if os.path.lexists(os.path.join(admin, name))]


def parse_status_entries(porcelain: str) -> list[tuple[str, str]]:
    """(XY, path) for every line of `git status --porcelain=v1` that is not an ignored path.  A rename or
    copy reports its new path.  Paths are relative to the work tree root, with git's quoting undone, and a
    folded untracked directory keeps its trailing slash."""
    out: list[tuple[str, str]] = []
    for line in porcelain.splitlines():
        if len(line) < 4 or line.startswith("!!"):
            continue
        xy, rest = line[:2], line[3:]
        if ("R" in xy or "C" in xy) and " -> " in rest:
            rest = rest.rsplit(" -> ", 1)[1]
        path = _unquote_porcelain(rest)
        if path:
            out.append((xy, path))
    return out


def _path_mtime(root: str, rel: str) -> float | None:
    """lstat mtime of a dirty path (never follows a symlink).  A path that is gone (a deletion, or a rename
    away) reports the nearest folder above it that still exists, because that folder changed when the file
    went."""
    rel = rel.rstrip("/")
    if not rel or rel.startswith("/") or ".." in rel.split("/") or "\x00" in rel:
        return None
    full = os.path.join(root, rel)
    while True:
        try:
            return os.lstat(full).st_mtime
        except OSError:
            up = os.path.dirname(full)
            if len(up) < len(root) or up == full:
                return None
            full = up


def dirty_times(root: str, entries: Sequence[tuple[str, str]]) -> tuple[list[float], bool]:
    """(mtimes, partial) of the dirty paths: tracked edits, staged changes and untracked files alike.
    Ignored files are not in `entries`.  At most DIRTY_STAT_CAP paths are read; the rest set `partial`."""
    times: list[float] = []
    for _, rel in entries[:DIRTY_STAT_CAP]:
        when = _path_mtime(root, rel)
        if when is not None:
            times.append(when)
    return times, len(entries) > DIRTY_STAT_CAP


def _clean_text(text: str, cap: int) -> str:
    """Free text from a file someone else wrote: control, format and unassigned characters dropped, runs of
    white space collapsed, cut to `cap`.  It is still untrusted;  a consumer renders it as a quoted value."""
    kept = "".join(ch if not unicodedata.category(ch).startswith("C") else (" " if ch in "\t\n\r" else "")
                   for ch in text)
    return " ".join(kept.split())[:cap]


def _read_small_regular(path: str, limit: int) -> tuple[str | None, str]:
    """(text, problem).  Reads at most `limit` bytes of a regular file, never through a symlink: a marker
    that links to some other file must not carry that file's first lines into a report."""
    try:
        st = os.lstat(path)
    except OSError:
        return None, "unreadable"
    if _stat.S_ISLNK(st.st_mode):
        return None, "symlink (not read)"
    if not _stat.S_ISREG(st.st_mode):
        return None, "not a regular file (not read)"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None, "unreadable"
    try:
        if not _stat.S_ISREG(os.fstat(fd).st_mode):
            return None, "not a regular file (not read)"
        data = os.read(fd, limit)
    except OSError:
        return None, "unreadable"
    finally:
        os.close(fd)
    return data.decode("utf-8", "replace"), ""


def _keep_when(raw: str) -> tuple[str | None, float | None]:
    """(normalized stamp, epoch of the instant it stops counting).  A bare date lasts through that day,
    UTC;  a stamp without a zone is read as UTC.  (None, None) when it is not a date."""
    raw = raw.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            day = _dt.date.fromisoformat(raw)
        except ValueError:
            return None, None
        end = _dt.datetime.combine(day + _dt.timedelta(days=1), _dt.time.min, tzinfo=_dt.timezone.utc)
        return day.isoformat(), end.timestamp()
    epoch = _epoch(raw)
    return (None, None) if epoch is None else (_iso(epoch), epoch)


def parse_keep_marker(root: str, now: float) -> dict:
    """The `keep` record of a checkout: `.janitor-keep` read as `key: value` lines (reason, by, set,
    expires, board).  Presence is what protects a lane;  nothing here can lift it.  A legacy empty marker, an
    unreadable one, a symlink and a malformed one are all present with valid False, and an expired one is
    still present: expiry only tells a person to look again, it never permits a delete.  `reason`, `by` and
    `board` are untrusted free text (cleaned and capped here, still to be rendered as quoted data).  `now`
    is the report clock's epoch second."""
    out = dict(KEEP_ABSENT)
    marker = os.path.join(root, KEEP_MARKER)
    if not os.path.lexists(marker):
        return out
    out["present"] = True
    text, problem = _read_small_regular(marker, KEEP_READ_LIMIT)
    if text is None:
        out["problem"] = problem
        return out
    raw: dict[str, str] = {}
    for line in text.splitlines()[:KEEP_MAX_LINES]:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition(":")
        key = key.strip().lower()
        if sep and key in _KEEP_KEYS and key not in raw:
            raw[key] = value
    if not raw:
        out["problem"] = "legacy or empty marker (no key: value lines)"
        return out
    out["reason"] = _clean_text(raw.get("reason", ""), KEEP_REASON_MAX) or None
    out["by"] = _clean_text(raw.get("by", ""), KEEP_SHORT_MAX) or None
    out["board"] = _clean_text(raw.get("board", ""), KEEP_SHORT_MAX) or None
    out["set_on"], _ = _keep_when(raw.get("set", ""))
    out["expires"], ends = _keep_when(raw.get("expires", ""))
    out["expired"] = ends is not None and now >= ends
    missing = [name for name, value in (("reason", out["reason"]), ("by", out["by"]), ("set", out["set_on"]),
                                        ("expires", out["expires"])) if not value]
    out["valid"] = not missing
    out["problem"] = ("missing or unreadable: " + ", ".join(missing)) if missing else None
    return out


def _hours(now: float, then: float) -> float:
    return round(max(0.0, now - then) / 3600.0, 1)


def _file_signals(co: Checkout, ctx: _Ctx) -> None:
    """git_op_in_progress, index_lock_age_hours, the dirty-file times and last_change_at, from file stats
    in the checkout's own git dir and work tree.  No process runs here."""
    admin = co._admin if co._admin and os.path.isdir(co._admin) else None
    now = ctx.now
    co.git_op_in_progress = git_ops_in_progress(admin)
    if admin and "index.lock" in co.git_op_in_progress:
        try:
            co.index_lock_age_hours = _hours(now, os.lstat(os.path.join(admin, "index.lock")).st_mtime)
        except OSError:
            pass
    if not co._git_ok or co.dirty_tracked is None:
        return  # without a dirty listing the newest change is unknown, so last_change_at stays unknown
    times, partial = dirty_times(co.path, co._dirty_entries)
    co.dirty_times_partial = partial or co._dirty_listing_partial
    candidates: list[tuple[float, str]] = []
    if times:
        co.dirty_oldest_age_hours = _hours(now, min(times))
        co.dirty_newest_mtime = _iso(max(times))
        candidates.append((max(times), "dirty-file"))
    # The index mtime is weak evidence: any plain `git status` by any tool rewrites the index.  It can only
    # make a lane look busier than it is, never idler, and `last_change_basis` says when it won.
    for rel, label in (("index", "index"), (os.path.join("logs", "HEAD"), "reflog")):
        if admin:
            try:
                candidates.append((os.lstat(os.path.join(admin, rel)).st_mtime, label))
            except OSError:
                pass
    if co.last_commit:
        candidates.append((_dt.datetime.fromisoformat(co.last_commit).timestamp(), "last-commit"))
    if candidates:
        when, label = max(candidates)
        co.last_change_at, co.last_change_basis = _iso(when), label


def _probe_never_pushed(co: Checkout, ctx: _Ctx, path: str, not_args: Sequence[str]) -> None:
    """never_pushed: a branch with no upstream whose commits no trusted remote has.  None for a detached
    HEAD or when a needed fact could not be read.  The age is the committer date of the oldest of those
    commits (the last line of `git rev-list`, then `git log -1` on it:  both already allowlisted).  The
    `assess` step clears both fields when a merged PR covers the commits."""
    if not co.head_sha:
        co.never_pushed = False  # no commits yet: nothing to push
        return
    if co.branch is None or co.unpushed is None or co.upstream_state == "unknown":
        co.never_pushed = None
        return
    co.never_pushed = co.upstream_state == "none" and co.unpushed > 0
    if not co.never_pushed or co.unpushed > NEVER_PUSHED_LIST_CAP:
        return
    res = _call(ctx, ["git", "rev-list", "HEAD", *not_args], path)
    oldest = res.out.split()[-1] if res.ok and res.out.split() else ""
    if not _SHA.match(oldest):
        return
    res = _call(ctx, ["git", "log", "-1", "--no-show-signature", "--format=%ct", oldest], path)
    if res.ok and res.out.strip().isdigit():
        co.never_pushed_age_hours = _hours(ctx.now, float(res.out.strip()))


# --------------------------------------------------------------------------- per-checkout inspection

def _layout_facts(path: str) -> tuple[str, str | None, str | None]:
    """(kind, admin dir, parent repo) from file reads only: no git process runs here."""
    dot = os.path.join(path, ".git")
    if os.path.isdir(dot):
        return "FULL-CLONE", dot, path
    text = _read_text(dot)
    m = re.match(r"gitdir:\s*(.+?)\s*$", text or "", re.DOTALL)
    if not m:
        return "ORPHAN", None, None
    admin = m.group(1)
    if not os.path.isabs(admin):
        admin = os.path.normpath(os.path.join(path, admin))
    if not os.path.isdir(admin):
        guess = re.match(r"(.*)/\.git/worktrees/[^/]+/?$", admin)
        return "ORPHAN", admin, guess.group(1) if guess else None
    common_text = _read_text(os.path.join(admin, "commondir"), 1024)
    if common_text is None:
        # A submodule or separate git dir: a clone whose repository lives elsewhere.
        return "FULL-CLONE", admin, path
    common = os.path.realpath(os.path.join(admin, common_text.strip()))
    parent = os.path.dirname(common) if os.path.basename(common) == ".git" else common
    return "LINKED-WORKTREE", admin, parent


def _upstream_state(track: str, upstream: str) -> str:
    if not upstream:
        return "none"
    t = track.strip()
    if not t:
        return "in-sync"
    if t == "[gone]":
        return "gone"
    ahead, behind = "ahead" in t, "behind" in t
    return "diverged" if ahead and behind else ("ahead" if ahead else "behind")


def _is_unborn(res: CmdResult) -> bool:
    low = res.err.lower()
    return res.rc not in (None, 0) and any(s in low for s in ("unknown revision", "ambiguous argument 'head'", "bad revision"))


def _is_local_url(raw: str) -> bool:
    """True when a remote url names a path on this Mac: absolute, ./ or ../ relative, ~, file: or a
    bare relative path.  `scheme://` and scp-style `host:path` urls are servers."""
    if raw.startswith("file:"):
        return True
    if "://" in raw:
        return False
    return ":" not in raw.split("/", 1)[0]


def _origin_url(ctx: _Ctx, path: str, depth: int = 0) -> tuple[str | None, str | None, str | None, str | None]:
    """(redacted remote url, owner/repo, local origin path, error).  A local-path origin is
    followed up to two hops to find the GitHub repo it was cloned from."""
    res = _call(ctx, ["git", "remote", "get-url", "origin"], path)
    if res.timed_out or res.error:
        return None, None, None, "remote: " + res.failure_text()
    if not res.ok:
        return None, None, None, None
    raw = res.out.strip()
    if not raw:
        return None, None, None, None
    shown = redact_url(raw)
    owner_repo = parse_owner_repo(shown)
    local: str | None = None
    if owner_repo is None and (raw.startswith(("/", "./", "../", "~")) or raw.startswith("file:")):
        local = raw.replace("file://", "", 1)
        if local.startswith("~"):
            local = os.path.join(os.fspath(ctx.roots.home), local[2:])
        if depth < 2 and os.path.isdir(local):
            _, owner_repo, _, _ = _origin_url(ctx, local, depth + 1)
    return shown, owner_repo, local, None


def _inspect(cand: _Cand, ctx: _Ctx) -> Checkout:
    """Phase 1 for one checkout: location, kind and every git fact.  Runs in a worker thread."""
    path = cand.path
    real = L.resolve_path(path, ctx.roots)
    co = Checkout(path=path, realpath=real, found_by=list(cand.sources), _key=cand.key)
    kind, admin, parent = _layout_facts(path)
    co.kind, co._admin, co.parent_repo = kind, admin, parent
    if admin and os.path.exists(os.path.join(admin, "locked")) and kind == "LINKED-WORKTREE":
        co.locked = True
    co.keep = parse_keep_marker(path, ctx.now)
    co.janitor_keep = bool(co.keep["present"])  # presence alone protects a lane:  legacy, invalid, expired or a symlink
    try:
        st = os.stat(path)
        co.lane_age_days = _days(ctx.now, getattr(st, "st_birthtime", st.st_mtime))
    except OSError:
        pass

    if kind != "ORPHAN":
        _probe_git(co, ctx, path)
        _file_signals(co, ctx)
        times: list[float] = []
        if admin:
            try:
                times.append(os.stat(os.path.join(admin, "HEAD")).st_mtime)
            except OSError:
                pass
        if co.last_commit:
            times.append(_dt.datetime.fromisoformat(co.last_commit).timestamp())
        co.idle_days = _days(ctx.now, max(times)) if times else None
    if ctx.sizes:
        res = _call(ctx, ["du", "-sk", "-x", path])
        first = res.out.split()[0] if res.ok and res.out.split() else ""
        co.size_mb = round(int(first) / 1024.0, 1) if first.isdigit() else None
    _decorate(co, ctx)
    return co


_REMOTE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _why(res: CmdResult) -> str:
    """Why a probe gave no usable answer: the failure, or the output it printed instead of a number."""
    return res.failure_text() if not res.ok else "unexpected output"


def _as_count(res: CmdResult) -> int | None:
    text = res.out.strip()
    return int(text) if res.ok and text.isdigit() else None


def _remote_scope(ctx: _Ctx, path: str) -> tuple[list[str] | None, list[str], str | None]:
    """Which remotes may vouch for a commit being pushed: (trusted remote names, notes about the
    others, error).  A remote counts when it is `origin` (a local-path origin has its own risk
    line) or its url is a server.  A tracking ref of any other remote whose url is a local path, or
    unreadable, proves nothing about GitHub.  Trusted None means the remotes could not be listed, so
    the caller falls back to every remote and the error makes the checkout UNKNOWN."""
    res = _call(ctx, ["git", "for-each-ref", "--format=%(refname)", "refs/remotes"], path)
    if not res.ok:
        return None, [], "remotes: " + res.failure_text()
    names: list[str] = []
    for line in res.out.splitlines():
        ref = line.strip()
        name = ref[len("refs/remotes/"):].split("/", 1)[0] if ref.startswith("refs/remotes/") else ""
        if name and name not in names:
            names.append(name)
    trusted: list[str] = []
    notes: list[str] = []
    unreadable = "its tracking refs do not count as pushed"
    for name in names:
        if name == "origin":
            trusted.append(name)
        elif not _REMOTE_NAME.match(name):
            notes.append(f"remote '{name}' has no readable url; {unreadable}")
        else:
            res = _call(ctx, ["git", "config", "--get", f"remote.{name}.url"], path)
            if res.timed_out or res.error or res.rc not in (0, 1):
                return None, [], f"remote-url {name}: " + res.failure_text()
            url = res.out.strip() if res.ok else ""
            if not url:
                notes.append(f"remote '{name}' has no readable url; {unreadable}")
            elif _is_local_url(url):
                notes.append(f"remote '{name}' is a local path ({redact_url(url)}); {unreadable}")
            else:
                trusted.append(name)
    return trusted, notes, None


def _not_remotes(trusted: list[str] | None) -> list[str]:
    """rev-list arguments that leave out everything reachable from a trusted remote."""
    if trusted is None:
        return ["--not", "--remotes"]
    return ["--not", *(f"--remotes={name}" for name in trusted)] if trusted else []


def _newest_unpushed_age(ctx: _Ctx, path: str, not_args: Sequence[str]) -> float | None:
    """Hours since the newest commit on any local branch that no trusted remote has, by committer date, or None if it could not be
    read.  rev-list lists newest first."""
    res = _call(ctx, ["git", "rev-list", "--max-count=1", "--branches", *not_args], path)
    newest = res.out.strip() if res.ok else ""
    if not _SHA.match(newest):
        return None
    res = _call(ctx, ["git", "log", "-1", "--no-show-signature", "--format=%ct", newest], path)
    return _hours(ctx.now, float(res.out.strip())) if res.ok and res.out.strip().isdigit() else None


def _probe_git(co: Checkout, ctx: _Ctx, path: str) -> None:
    errors = co.read_errors
    res = _call(ctx, ["git", "rev-parse", "HEAD"], path)
    if res.ok:
        co.head_sha = res.out.strip() or None
    elif not _is_unborn(res):
        errors.append("head: " + res.failure_text())
        return  # not a usable repo; skip the other calls instead of failing each in turn
    # A `.git` that git does not accept (empty, or no HEAD, as after an interrupted rm -rf) makes git
    # walk up and answer for the enclosing repository.  Every fact below would then be that
    # repository's, so insist that git resolves this very directory and this very git dir.
    res = _call(ctx, ["git", "rev-parse", "--show-toplevel", "--git-dir"], path)
    lines = res.out.splitlines() if res.ok else []
    if len(lines) != 2:
        errors.append("toplevel: " + (res.failure_text() if not res.ok else "unexpected output"))
        co.head_sha = None
        return
    toplevel, git_dir = lines[0].strip(), lines[1].strip()
    if L.real_key(toplevel, ctx.roots) != L.real_key(path, ctx.roots):
        errors.append(f"git resolves this directory to {toplevel}")
        co.head_sha = None
        return
    if co._admin and L.real_key(os.path.join(path, git_dir), ctx.roots) != L.real_key(co._admin, ctx.roots):
        errors.append(f"git uses {git_dir} but this directory's .git points to {co._admin}")
        co.head_sha = None
        return
    co._git_ok = True
    res = _call(ctx, ["git", "branch", "--show-current"], path)
    if res.ok:
        co.branch = res.out.strip() or None
    else:
        errors.append("branch: " + res.failure_text())
    if co.branch is None and co.head_sha:
        co.detached_sha = co.head_sha[:9]
    res = _call(ctx, ["git", "status", "--porcelain=v1", "--untracked-files=normal"], path)
    if res.ok:
        co.dirty_tracked, co.dirty_untracked = count_status(res.out)
        co._dirty_entries = parse_status_entries(res.out)
        if any(xy == "??" and rel.endswith("/") for xy, rel in co._dirty_entries):
            # `normal` folds an untracked folder into one line.  The full listing (still allowlisted, still
            # skips ignored files) names its files, so a new file deep in a new folder is seen as a change.
            full = _call(ctx, ["git", "status", "--porcelain=v1", "--untracked-files=all"], path)
            if full.ok:
                co._dirty_entries = parse_status_entries(full.out)
            else:
                co._dirty_listing_partial = True
    else:
        errors.append("status: " + res.failure_text())
    # Ignored files get their own call: walking a large ignored tree is the slow part, and a
    # timeout there must not take the dirty counts down with it.
    res = _call(ctx, ["git", "status", "--porcelain=v1", "--untracked-files=normal", "--ignored"], path)
    if res.ok:
        local, co.ignored_regenerable = split_ignored(res.out, path)
        co.ignored_local_count, co.ignored_local = len(local), local[:IGNORED_LIST_CAP]
    else:
        errors.append("ignored: " + res.failure_text())
    url, owner_repo, local_origin, err = _origin_url(ctx, path)
    if err:
        errors.append(err)
    else:
        co._remote_checked = True
    co.remote_url, co.owner_repo, co._origin_local = url, owner_repo, local_origin
    not_args: list[str] = []
    if co.head_sha or co.kind == "FULL-CLONE":
        trusted, co._remote_notes, err = _remote_scope(ctx, path)
        if err:
            errors.append(err)
        not_args = _not_remotes(trusted)
    if co.head_sha:
        res = _call(ctx, ["git", "rev-list", "--count", "HEAD", *not_args], path)
        count = _as_count(res)
        if count is not None:
            co.unpushed = count
        else:
            errors.append("unpushed: " + _why(res))
        res = _call(ctx, ["git", "log", "-1", "--format=%ct"], path)
        if res.ok and res.out.strip().isdigit():
            co.last_commit = _iso(float(res.out.strip()))
    else:
        co.unpushed = 0
    if co.branch:
        res = _call(ctx, ["git", "for-each-ref", "--format=%(upstream:short)|%(upstream:track)",
                          "refs/heads/" + co.branch], path)
        if res.ok and res.out.strip():
            up, _, track = res.out.strip().partition("|")
            co.upstream = up or None
            co.upstream_state = _upstream_state(track, up)
        elif res.ok:
            co.upstream_state = "none"
    elif co.head_sha:
        res = _call(ctx, ["git", "for-each-ref", "--count=1", "--contains", "HEAD", "--format=%(refname)",
                          "refs/heads", "refs/remotes", "refs/tags"], path)
        co._detached_referenced = bool(res.out.strip()) if res.ok else None
    if co.kind == "FULL-CLONE":
        res = _call(ctx, ["git", "rev-list", "--count", "--branches", *not_args], path)
        count = _as_count(res)
        if count is not None:
            co.unpushed_all_branches = count
            if count:
                co.newest_unpushed_age_hours = _newest_unpushed_age(ctx, path, not_args)
        else:
            errors.append("unpushed-all-branches: " + _why(res))
        res = _call(ctx, ["git", "for-each-ref", "--count=1", "--format=%(refname)", "refs/stash"], path)
        if res.ok:
            co.has_stash = bool(res.out.strip())
        else:
            errors.append("stash: " + res.failure_text())
    _probe_never_pushed(co, ctx, path, not_args)


_CLAUDE_HEX = re.compile(r"-[0-9a-f]{6}$")
_CLAUDE_EPHEMERAL = re.compile(r"^(agent-a[0-9a-f]{7,}|wf[_-].*|bridge-.*|job-.*|bg-.*)$")
# Seat token -> creating tool.  The last five are tools outside the original list (MiniMax Code,
# DeepSeek Harness, Kimi, Muse Assist, Muse Code); they report under their own names instead of
# collapsing into "unknown".
_SEAT_TOOLS = {
    "claude": "claude-cli", "monet": "claude-cli", "renoir": "claude-cli", "codex": "codex",
    "cursor": "cursor", "grok": "grok", "grok-build": "grok", "fx": "fx", "antigravity": "antigravity",
    "minimax": "minimax", "deepseek": "deepseek", "kimi": "kimi", "muse-assist": "muse-assist",
    "muse-code": "muse-code", "zc": "zcode", "zcode": "zcode",
}


def infer_tool(real: str, roots: L.Roots, branch: str | None, seat: str | None,
               branch_seat: str | None) -> tuple[str, str]:
    """(creating tool, basis).  A guess from the path first, then the lane's seat token, then the
    branch prefix.  The basis says which evidence was used so a reader can discount it."""
    home = os.fspath(roots.home)
    fold = (lambda s: s.casefold()) if roots.case_insensitive else (lambda s: s)
    real = L.to_logical(real, roots)          # a lane stored on the external disk is judged at its lanes-root place
    r = fold(real)

    def under(rel: str) -> bool:
        base = fold(os.path.join(home, rel))
        return r == base or r.startswith(base + os.sep)

    # Layout v2: Codex desktop nests lanes/_codex/<slug>/<Repo>, and Claude desktop files its worktrees
    # as lanes/<Repo>/<slug>-<6 hex>.  Both are told from the path alone.
    lanes = fold(os.fspath(roots.lanes_root))
    if r == lanes + os.sep + L.CODEX_DIR or r.startswith(lanes + os.sep + L.CODEX_DIR + os.sep):
        return "codex", f"path:lanes/{L.CODEX_DIR}"
    if r == lanes + os.sep + L.CONDUCTOR_DIR or r.startswith(lanes + os.sep + L.CONDUCTOR_DIR + os.sep):
        return "conductor", f"path:lanes/{L.CONDUCTOR_DIR}"
    if r.startswith(lanes + os.sep):
        rel = real[len(os.fspath(roots.lanes_root)) + 1:].split(os.sep)
        if len(rel) >= 2 and L.is_desktop_dir_name(rel[1], roots.seat_tokens):
            return "claude-desktop", "path:lanes/<Repo>/<slug>-<hex> (the desktop app's worktree location)"

    for rel, tool in ((".codex", "codex"), (".cursor", "cursor"), (".grok", "grok"), (".fx", "fx"),
                      (".gemini", "antigravity"), (".ag", "antigravity"), (".botfleet", "botfleet"),
                      ("conductor/workspaces", "conductor"), (".buzz", "buzz"), (".claude", "claude-cli")):
        if under(rel):
            return tool, f"path:~/{rel}"
    if re.search(r"/\.muse/worktrees(/|$)", real):
        # `muse -w` makes its worktrees inside the integration tree; the path beats the branch
        # prefix, which could name another seat.
        return "muse-code", "path:.muse/worktrees"
    m = re.search(r"/\.claude/worktrees/([^/]+)", real)
    if m:
        name = m.group(1)
        if (branch or "").startswith("worktree-") or _CLAUDE_EPHEMERAL.match(name):
            return "claude-cli", "path:.claude/worktrees; ephemeral or worktree- name"
        if _CLAUDE_HEX.search(name):
            return "claude-desktop", "path:.claude/worktrees; name ends -<6 hex> like the desktop app"
        return "claude-cli", "path:.claude/worktrees; no desktop suffix (flavor is a guess)"
    for seat_value, label in ((seat, "lane seat token"), (branch_seat, "branch prefix")):
        if seat_value:
            if seat_value.startswith("BF-"):
                return "botfleet", f"{label}:{seat_value}"
            tool = _SEAT_TOOLS.get(seat_value)
            if tool:
                note = " (claude account seat; desktop or cli)" if tool == "claude-cli" else ""
                return tool, f"{label}:{seat_value}{note}"
    if under("Code"):
        return "human", "path:~/Code"
    return "unknown", "no path, seat or branch evidence"


def _decorate(co: Checkout, ctx: _Ctx) -> None:
    """Location class, naming verdicts, scope and creating tool.  Pure."""
    roots, registry = ctx.roots, ctx.registry
    cls = L.classify_location(co.realpath, roots, is_checkout=True)
    co.location_class = str(cls)
    lane = L.lane_root(co.realpath, roots)
    co.lane_root = os.fspath(lane) if lane else None
    res = L.explain_lane_name(co.realpath, registry, roots)
    if cls in _LANE_CLASSES:
        co.name_verdict = str(L.upgrade_with_branch(res.verdict, co.branch, registry))
        co.name_reasons = list(res.reasons)
    layout = L.explain_layout(co.realpath, registry, roots)
    co.layout_status = str(layout.status)
    co.layout_reasons = list(layout.reasons)
    co.layout_target = os.fspath(layout.target) if layout.target is not None else None
    co.branch_verdict = str(L.check_branch_name(co.branch, registry))
    seat = res.seat if cls in _LANE_CLASSES else None
    co.creating_tool, co.creating_tool_basis = infer_tool(
        co.realpath, roots, co.branch, seat, L.seat_from_branch(co.branch, registry))
    co.tool_cache = bool(_TOOL_CACHE.search(co.realpath.replace(os.sep, "/")))
    if co.owner_repo:
        co.scope = "fleet" if co.owner_repo.split("/")[0].casefold() == registry.owner.casefold() else "third-party"


# --------------------------------------------------------------------------- safety

def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _ignored_reason(co: Checkout) -> str:
    shown = co.ignored_local[:3]
    more = (co.ignored_local_count or 0) - len(shown)
    return "ignored local state: " + ", ".join(shown) + (f" (+{more} more)" if more > 0 else "")


def _fmt_days(value: float | None) -> str:
    return "?" if value is None else f"{value:g}d"


def has_merged_evidence(pr_state: str) -> bool:
    """True when GitHub holds the checkout's commits through a merged PR (MERGED), or through a
    closed one whose head equals local HEAD (CLOSED; `match_pr` returns CLOSED only on an exact
    head match).  BEYOND-MERGED is not evidence: HEAD has commits the PR never saw."""
    return pr_state in ("MERGED", "CLOSED")


def assess(co: Checkout, pr: PrMatch, active_reasons: Sequence[str], *, fresh_days: float = FRESH_DAYS) -> None:
    """Fill safety, safety_reasons and dropped_ball.  Order matters: the PR coverage test runs
    first, because a squash-merged lane reports every commit as unpushed and its branch as gone
    from the remote, and those reasons must be suppressed when GitHub holds the commits.

    Fresh-lane rule: a lane, review or managed checkout younger than `fresh_days` by creation or by
    last activity, without merged-PR evidence, is NEEDS-REVIEW and so never SAFE-TO-REMOVE.  An age
    that could not be read gives UNKNOWN.  A tool cache (plugin or marketplace clone) is relabelled
    TOOL-CACHE last, whatever else was found, and is never a dropped ball."""
    risk: list[str] = []
    unknown: list[str] = []
    evidence: list[str] = []
    covered = has_merged_evidence(pr.state)
    co.pr_state, co.pr_number, co.pr_basis = pr.state, pr.number, pr.basis
    co.pr_is_auto_draft = pr.auto_draft if pr.state == "OPEN" else False
    co.auto_draft_seat_commit = pr.seat_commit if co.pr_is_auto_draft else None
    # An auto-draft that nobody has committed to since it opened covers nothing the lane has done since.
    unattended = pr.state == "OPEN" and pr.auto_draft is True and pr.seat_commit is False

    if co.kind == "ORPHAN":
        unknown.append("orphan: .git points to a missing gitdir, so no git state can be read")
    unknown.extend(f"unreadable: {e}" for e in co.read_errors)

    dirty = (co.dirty_tracked or 0) + (co.dirty_untracked or 0)
    if co.dirty_tracked is not None and dirty:
        risk.append(f"dirty: {co.dirty_tracked} tracked-modified, {co.dirty_untracked} untracked")
    elif co.dirty_tracked is not None:
        evidence.append("working tree clean")
    # Ignored files are invisible to a plain status.  Build output is rebuilt on demand, but a
    # database, a dataset or a .env exists only in this directory.
    if co.ignored_local_count:
        risk.append(_ignored_reason(co))
    elif co.ignored_local_count == 0 and co.ignored_regenerable:
        evidence.append(f"ignored files are regenerable build output only ({co.ignored_regenerable})")
    if co.janitor_keep:
        risk.append(f"keep marker {KEEP_MARKER}: ask the owner first")
    if co.git_op_in_progress:
        # A half-done merge, rebase or cherry-pick (or a git command that holds the index) means the tree is
        # in a state nobody should clean up or auto-commit.  Report only:  nothing is removed or unlocked.
        names = ", ".join(co.git_op_in_progress)
        note = ""
        if co.index_lock_age_hours is not None and co.index_lock_age_hours >= STALE_LOCK_HOURS:
            note = f"; index.lock is {co.index_lock_age_hours:g}h old and may be left over from a crash"
        risk.append(f"git operation in progress ({names}){note}")

    if co._remote_checked and co.remote_url is None:
        risk.append("no remote configured (origin)")
    if co._origin_local:
        risk.append(f"origin is a local path ({co._origin_local}); work may not be on GitHub")
    # The notes say which tracking refs cannot prove a push.  A merged PR that holds HEAD is that proof, so for a
    # linked lane they say nothing about its work, and the refs are shared by every lane of the repo (AFC-1114).
    # They stay for a PR closed without merging, and for a full clone, whose other branches the PR does not cover.
    if not (pr.state == "MERGED" and co.kind == "LINKED-WORKTREE"):
        risk.extend(co._remote_notes)

    if pr.state == "OPEN":
        kind = ""
        if unattended:
            kind = " (auto-draft by fleet-autopush, no seat commit since it opened)"
        elif pr.auto_draft is True:
            kind = " (auto-draft by fleet-autopush)"
        risk.append(f"open PR #{pr.number}{kind}")
    elif pr.state == "BEYOND-MERGED":
        extra = "" if pr.beyond is None else f" ({_plural(pr.beyond, 'commit')})"
        risk.append(f"commits beyond merged PR #{pr.number}{extra}" +
                    ("; merged head not in local repo" if pr.beyond is None else ""))
    elif covered:
        evidence.append(f"PR #{pr.number} {pr.state.lower()}: {pr.basis}")
    elif pr.state == "UNKNOWN":
        # An UNKNOWN state is only ever set for a fleet checkout off the default branch, which
        # needed a lookup.  Without it an open PR looks like a clean pushed lane.
        unknown.append("PR state unknown: " + pr.basis)

    # A new lane has not had time to merge, and the janitor retires idle lanes by file mtime, so
    # "clean and pushed" proves nothing about a lane this young.  Merged evidence overrides.
    if co.location_class in _LANE_LIKE and co.kind != "ORPHAN" and not co.tool_cache:
        if not covered and any(d is not None and d < fresh_days for d in (co.lane_age_days, co.idle_days)):
            risk.append(f"fresh lane: age {_fmt_days(co.lane_age_days)}, idle {_fmt_days(co.idle_days)}, not merged")
        missing = [name for name, d in (("creation time", co.lane_age_days), ("last activity", co.idle_days)) if d is None]
        if missing:
            unknown.append("lane age unknown: " + " and ".join(missing) +
                           " could not be read, so a fresh lane cannot be ruled out")

    if covered and co.never_pushed:
        co.never_pushed, co.never_pushed_age_hours = False, None  # GitHub holds these commits through a merged PR
    if co.unpushed is not None and co.unpushed > 0 and not covered:
        note = " (PR state unknown; may already be merged)" if pr.state == "UNKNOWN" else ""
        risk.append(f"unpushed commits: {co.unpushed}{note}")
    elif co.unpushed == 0 and co.head_sha:
        evidence.append("every commit is reachable from a remote-tracking ref")
    elif co.head_sha is None and not co.read_errors and co.kind != "ORPHAN":
        evidence.append("no commits yet")
    if co.branch is None and co.head_sha and co._detached_referenced is False and not covered:
        risk.append("detached HEAD commits are not on any branch, remote branch or tag (only copy)")
    other_branch_commits = 0
    if co.kind == "FULL-CLONE":
        raw = co.unpushed if (co.branch and co.unpushed) else 0
        other_branch_commits = max(0, (co.unpushed_all_branches or 0) - raw)
        if other_branch_commits:
            risk.append(f"other local branches hold {_plural(other_branch_commits, 'unpushed commit')}")
        if co.has_stash:
            risk.append("stash entries exist")
    if co.registered_worktrees:
        risk.append(f"parent of {_plural(co.registered_worktrees, 'registered linked worktree')}")
    if co.locked:
        risk.append("worktree is locked")
    if co.registered is False:
        risk.append("not in the parent repo's worktree list (moved or stale)")

    if co.active is None:
        unknown.append("process check unavailable (lsof failed)")
    elif not co.active:
        evidence.append("no process has it as cwd")

    if co.active:
        co.safety = "ACTIVE"
        co.safety_reasons = [*active_reasons, *risk, *unknown]
    elif risk:
        co.safety, co.safety_reasons = "NEEDS-REVIEW", [*risk, *unknown]
    elif unknown:
        co.safety, co.safety_reasons = "UNKNOWN", unknown
    else:
        co.safety, co.safety_reasons = "SAFE-TO-REMOVE", evidence

    # dropped_ball: NEEDS-REVIEW with dirty files or uncovered unpushed commits and no open PR.
    # A parent's unpushed branch commits are normally its lanes' work, which the lane rows flag, so
    # they raise dropped_ball only on a clone that hosts no worktrees.  An open PR covers the lane,
    # except an unattended auto-draft:  the draft holds what the auto-commit saved, not what has changed since.
    unpushed_at_risk = ((co.unpushed or 0) > 0 and not covered) or \
        (other_branch_commits > 0 and not co.registered_worktrees)
    if co.safety != "NEEDS-REVIEW" or not (dirty or unpushed_at_risk) or pr.state == "OPEN" and not unattended:
        co.dropped_ball = False
    elif pr.state == "UNKNOWN":
        co.dropped_ball = None  # cannot assert "no open PR"
    else:
        co.dropped_ball = True

    # A tool cache is a clone its tool manages, not a working copy anyone owes a push.  It keeps its
    # facts and its underlying reasons, but it has its own label and can never be a dropped ball.
    if co.tool_cache:
        underlying = co.safety
        co.safety = TOOL_CACHE_SAFETY
        co.safety_reasons = [
            f"tool cache: a clone its tool manages, not a working copy (it would read {underlying})",
            *co.safety_reasons]
        co.dropped_ball = False


# --------------------------------------------------------------------------- the cleaner contract

def cleaner_age_floor(fresh_days: float = FRESH_DAYS, cleaner_retention_days: int | None = None) -> float:
    """The age both lane_age_days and idle_days must reach before a lane may be cleaned.  Raising
    `--fresh-days` raises it; lowering it never goes under FRESH_DAYS unless an explicit cleaner
    retention override is supplied."""
    return float(cleaner_retention_days) if cleaner_retention_days is not None else max(float(fresh_days), float(FRESH_DAYS))


def _listable(path: str) -> bool:
    """A path that survives `one path per line`: absolute, with no line break or NUL in it."""
    return bool(path) and path.startswith("/") and not any(ch in path for ch in "\n\r\x00")


def is_cleaner_candidate(co: Checkout, *, fresh_days: float = FRESH_DAYS,
                         cleaner_retention_days: int | None = None,
                         gh_ok_repos: Iterable[str] = ()) -> bool:
    """True when a cleaner may remove this checkout with `git worktree remove`.

    SAFE-TO-REMOVE alone is never enough (a fresh, clean, pushed lane reads SAFE).  Every one of
    these must hold: safety SAFE-TO-REMOVE; merged-PR evidence; lane_age_days and idle_days both known
    and at least the age floor; no .janitor-keep marker; no git operation in progress (`assess` already
    makes one NEEDS-REVIEW;  this repeats it for a hand-built record); lsof worked and no process has it
    as cwd; a lane, review or managed location; not a tool cache; no read errors; a successful gh lookup for
    its repo; and, because removal is `git worktree remove`, a linked worktree that its parent
    repository's list registers.  A path with a line break is left out so the list stays parseable."""
    floor = cleaner_age_floor(fresh_days, cleaner_retention_days)
    return bool(
        co.safety == "SAFE-TO-REMOVE"
        and has_merged_evidence(co.pr_state)
        and co.lane_age_days is not None and co.lane_age_days >= floor
        and co.idle_days is not None and co.idle_days >= floor
        and not co.janitor_keep
        and not co.git_op_in_progress
        and co.cwd_procs == [] and co.active is False
        and co.location_class in _LANE_LIKE
        and not co.tool_cache
        and not co.read_errors
        and co.owner_repo and co.owner_repo in set(gh_ok_repos)
        and co.kind == "LINKED-WORKTREE" and co.registered is True
        and _listable(co.realpath))


def cleaner_candidates(checkouts: Iterable[Checkout], *, fresh_days: float = FRESH_DAYS,
                       cleaner_retention_days: int | None = None,
                       gh_ok_repos: Iterable[str] = (), everything: Iterable[Checkout] | None = None) -> list[str]:
    """Sorted real paths of the checkouts that satisfy `is_cleaner_candidate`.  A checkout that
    holds another discovered checkout is left out (removing it would take the inner one along);
    `everything` is the full set to test that against and defaults to `checkouts`."""
    items = list(checkouts)
    universe = items if everything is None else list(everything)
    gh_ok = frozenset(gh_ok_repos)
    folded = [other.realpath.casefold() for other in universe]
    out: set[str] = set()
    for co in items:
        if not is_cleaner_candidate(co, fresh_days=fresh_days, cleaner_retention_days=cleaner_retention_days,
                                    gh_ok_repos=gh_ok):
            continue
        mine = co.realpath.casefold()
        prefix = mine.rstrip(os.sep) + os.sep
        if any(other != mine and other.startswith(prefix) for other in folded):
            continue
        out.add(co.realpath)
    return sorted(out)


# --------------------------------------------------------------------------- build the report

def _seat_commit_since(ctx: _Ctx, path: str, opened_at: float | None) -> bool | None:
    """Whether the branch tip is a commit made after the auto-draft opened that fleet-autopush did not make
    (no `Fleet-Autopush: v1` trailer).  One `git log -1` on HEAD.  None when the open time or the commit
    could not be read.  Approximation:  a seat commit that a later autopush commit sits on top of reads as
    "no seat commit", because only the tip is looked at.  A seat that forges the trailer only makes the lane
    count as unattended, which reports more, never less.  The commit message is searched, not stored."""
    if opened_at is None:
        return None
    res = _call(ctx, ["git", "log", "-1", "--no-show-signature", "--format=%ct%x09%B"], path)
    stamp, _, message = res.out.partition("\t")
    if not res.ok or not stamp.strip().isdigit():
        return None
    if _AUTOPUSH_TRAILER.search(message):
        return False
    return float(stamp.strip()) > opened_at


_ANOMALY_ORDER = ("FORBIDDEN_TMP", "FORBIDDEN_CODE_TOPLEVEL", "ORPHAN", "PRUNABLE", "UNSANCTIONED",
                  "WRONG-PLACE", "FULL-CLONE-IN-LANE", "NAME-DRIFT", "NON-LANE")


def _utc_now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def _list_worktrees(ctx: _Ctx, parent: str) -> tuple[str, list[WorktreeRecord] | None, str]:
    res = _call(ctx, ["git", "worktree", "list", "--porcelain"], parent)
    if not res.ok:
        return parent, None, res.failure_text()
    return parent, parse_worktree_porcelain(res.out), ""


def _admin_worktree_count(co: Checkout) -> int:
    """Linked worktrees git has registered for this repository, counted from its admin directory
    without starting git.  Used when `git worktree list` failed."""
    if not co._admin:
        return 0
    try:
        with os.scandir(os.path.join(co._admin, "worktrees")) as it:
            return sum(1 for entry in it if entry.is_dir())
    except OSError:
        return 0


def _is_strict_violation(co: Checkout) -> bool:
    if co.location_class in ("FORBIDDEN_TMP", "FORBIDDEN_CODE_TOPLEVEL"):
        return True
    return co.location_class == "UNSANCTIONED" and not co.tool_cache and co.scope != "third-party"


def _throwaway_in_temp(co: Checkout, roots: L.Roots) -> bool:
    """A test repo in a temp folder cloned from another local repo, which lane-map.md allows.  _origin_url has already followed that
    origin, so a clone of a fleet repo is scope `fleet` by now.  A dead origin that sat under a fleet root still counts as fleet."""
    if co.scope == "fleet" or not co._origin_local or "in-temp-dir" not in co.layout_reasons:
        return False
    origin = os.path.realpath(co._origin_local)
    return not any(origin == os.fspath(root) or origin.startswith(os.fspath(root) + os.sep)
                   for root in (roots.code_root, roots.apps_root, roots.lanes_root, *roots.external_lanes_roots))


def placement_verdict(co: Checkout, roots: L.Roots, rows: Sequence[P.ExceptionRow], host: str,
                      today: _dt.date | None = None, registry: L.Registry | None = None) -> None:
    """Fill the placement fields of `co`.  Reads no file and changes nothing a cleaner reads.

    A violation is a fleet checkout the map calls wrong or unsanctioned, or a full clone in a lane folder, that no
    in-date exception row excuses.  A tool cache, a third-party repo and a local repo with no remote are not.  A row excuses what
    its class allows (placement.row_excuses_checkout):  a cache or a personal folder never excuses a linked worktree, and a personal
    folder never excuses a clone of a registered app.
    """
    parts = L._parts(co.realpath, roots)  # noqa: SLF001 - same package
    harness = L._harness_for(parts, roots)  # noqa: SLF001
    co.sanctioned = co.layout_status not in ("wrong", "unsanctioned")
    co.cleanup_eligible = harness[1].cleanup_eligible if harness is not None else co.location_class in _LANE_LIKE
    hit = P.find_exception((co.path, co.realpath, L.to_logical(co.realpath, roots)), roots, rows, host=host, today=today)
    if hit is not None:
        co.placement_exception = hit.row.id
        co.placement_exception_expired = hit.expired
    # A tool cache holds a tool's own clones.  A linked worktree in one was made by something else, so it is judged.
    if (co.tool_cache and co.kind != "LINKED-WORKTREE") or co.scope == "third-party" or (co.scope != "fleet" and not co.remote_url):
        return
    if _throwaway_in_temp(co, roots):
        return
    reason: str | None = None
    if co.layout_status in ("wrong", "unsanctioned"):
        reason = ", ".join(co.layout_reasons) or str(co.layout_status)
    elif co.kind == "FULL-CLONE":
        lanes = [L._parts(root, roots) for root in (roots.lanes_root, *roots.external_lanes_roots)]  # noqa: SLF001
        for root in lanes:
            if parts[: len(root)] == root and len(parts) > len(root) and not parts[len(root)].startswith("_"):
                reason = "full clone in a lane folder"
                break
    if reason is None:
        return
    if hit is not None and not hit.expired:
        owner_repo = (co.owner_repo or "").casefold()
        registered = bool(owner_repo) and registry is not None and any(
            (app.owner_repo or "").casefold() == owner_repo for app in registry.apps
        )
        if P.row_excuses_checkout(hit.row, linked_worktree=co.kind == "LINKED-WORKTREE", registered_app=registered):
            return
        hit = None
    co.placement_violation = True
    co.placement_reason = f"{reason}; exception {hit.row.id} expired {hit.row.expires}" if hit is not None else reason


def _default_branch_ref(ctx: _Ctx, path: str) -> tuple[str, str] | None:
    """(branch name, remote-tracking ref) of origin's default branch, from local refs only."""
    res = _call(ctx, ["git", "rev-parse", "--abbrev-ref", "origin/HEAD"], path)
    if res.ok and res.out.strip().startswith("origin/") and res.out.strip() != "origin/HEAD":
        ref = res.out.strip()
        return ref[len("origin/"):], ref
    for name in DEFAULT_BRANCHES:
        probe = _call(ctx, ["git", "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{name}"], path)
        if probe.ok and probe.out.strip():
            return name, f"origin/{name}"
    return None


def _rev_count(ctx: _Ctx, path: str, include: str, exclude: str, limit: int) -> int | None:
    """How many commits, counted up to `limit`:  the checks only ask whether a clone is past its limit, so a sweep never walks a
    long divergent history."""
    res = _call(ctx, ["git", "rev-list", "--count", f"--max-count={limit}", include, "--not", exclude], path)
    return int(res.out.strip()) if res.ok and res.out.strip().isdigit() else None


def main_clone_status(ctx: _Ctx, co: Checkout, behind_limit: int) -> dict:
    """One clone directly in the Code root against the owner's rule that it sits on origin's default branch.

    It reads local refs and never fetches, because the keeper job fetches every minute (Mac) or ten (server), so a
    clone the keeper cannot move shows up here as behind.
    """
    issues: list[str] = []
    ahead = behind = None
    default = _default_branch_ref(ctx, co.path)
    if default is None:
        issues.append("no-default-branch-ref")
        name = None
    else:
        name, ref = default
        ahead = _rev_count(ctx, co.path, "HEAD", ref, behind_limit + 1)
        behind = _rev_count(ctx, co.path, ref, "HEAD", behind_limit + 1)
        if co.branch is None:
            issues.append("detached")
        elif co.branch != name:
            issues.append("off-default-branch")
        if ahead:
            issues.append("ahead")
        if behind is not None and behind > behind_limit:
            issues.append("behind")
    if co.index_lock_age_hours is not None and co.index_lock_age_hours >= STALE_LOCK_HOURS:
        issues.append("stale-index-lock")
    return {
        "repo": os.path.basename(co.path.rstrip(os.sep)),
        "path": co.path,
        "branch": co.branch,
        "detached_sha": co.detached_sha,
        "default_branch": name,
        "ahead": ahead,
        "behind": behind,
        "dirty_tracked": co.dirty_tracked,
        "index_lock_age_hours": co.index_lock_age_hours,
        "issues": issues,
        "exception": co.placement_exception if not co.placement_exception_expired else None,
    }


def _main_clones(ctx: _Ctx, ordered: Sequence[Checkout], behind_limit: int) -> list[dict]:
    code_root = L._parts(ctx.roots.code_root, ctx.roots)  # noqa: SLF001 - same package
    out: list[dict] = []
    for co in ordered:
        parts = L._parts(co.realpath, ctx.roots)  # noqa: SLF001
        # A local repo with no remote has no default branch to be on, and someone else's repo is not held to the owner's rule.
        if co.scope == "third-party" or co.tool_cache:
            continue
        if parts[:-1] == code_root and co.kind == "FULL-CLONE" and co.remote_url:
            out.append(main_clone_status(ctx, co, behind_limit))
    return out


CODE_WORK_OLD_DAYS = 30


def _code_clone_work(ordered: Sequence[Checkout], main_clones: Sequence[dict]) -> list[dict]:
    """A clone in the Code root with work HEAD does not reach that no remote has, which a reset of it would strand.  `old_branches_only`
    is that work when all of it is local branches past CODE_WORK_OLD_DAYS, which is what an old squash-merged branch looks like.  An
    age or a stash that could not be read is not old."""
    by_path = {co.path: co for co in ordered}
    out: list[dict] = []
    for row in main_clones:
        co = by_path[row["path"]]
        other = max(0, (co.unpushed_all_branches or 0) - (co.unpushed or 0))
        held = ([f"{other} commit(s) on other branches"] if other else []) + (["a stash"] if co.has_stash else [])
        if not held or row["exception"]:
            continue
        age = co.newest_unpushed_age_hours
        old = bool(other) and co.has_stash is False and co.unpushed == 0 and age is not None and age > CODE_WORK_OLD_DAYS * 24
        detail = " and ".join(held) + (f", the newest {int(age / 24)} days old" if old else "")
        out.append({"type": "CODE-WORK", "path": co.path, "detail": detail, "old_branches_only": old})
    return out


def _anomalies_for(co: Checkout) -> list[dict]:
    out: list[dict] = []

    def add(kind: str, detail: str) -> None:
        out.append({"type": kind, "path": co.path, "realpath": co.realpath, "detail": detail})

    cls = co.location_class
    if cls == "FORBIDDEN_TMP":
        add("FORBIDDEN_TMP", "checkout inside a temp directory")
    elif cls == "FORBIDDEN_CODE_TOPLEVEL":
        add("FORBIDDEN_CODE_TOPLEVEL", "checkout directly under ~/Code that is not a registered integration tree")
    elif cls == "UNSANCTIONED" and not co.tool_cache and co.scope != "third-party":
        add("UNSANCTIONED", "checkout outside the sanctioned places")
    if co.kind == "ORPHAN":
        add("ORPHAN", ".git points to a missing gitdir")
    if co.kind == "FULL-CLONE" and cls in [str(c) for c in _LANE_CLASSES]:
        add("FULL-CLONE-IN-LANE", "full clone inside a lane root; lanes should be linked worktrees")
    if co.name_verdict in ("NAME-DRIFT", "NON-LANE"):
        add(co.name_verdict, "lane name: " + ", ".join(co.name_reasons))
    # A place the v2 layout calls wrong that has no anomaly of its own above: a worktree inside
    # ~/Code/<Repo> (.claude/worktrees, .muse/worktrees) or in a lanes folder that is no repo's.  It keeps its
    # location class (MANAGED, LANE_NESTED) so the cleaners still see it; this is the only place it is named.
    if co.layout_status == "wrong" and cls not in ("FORBIDDEN_TMP", "FORBIDDEN_CODE_TOPLEVEL") and not co.tool_cache:
        add("WRONG-PLACE", "layout v2: " + ", ".join(co.layout_reasons))
    return out


def external_lane_warnings(roots: L.Roots) -> list[str]:
    """What is wrong with lanes stored on the external disk (docs/protocols/lane-map.md, "External lanes").

    A lanes/<Repo> symlink whose target is missing (the disk is not mounted, so none of its lanes can be seen),
    one that points somewhere that is not lanes storage, and, once any link is in use, a folder on the external
    lanes disk that no link under the lanes root leads to (its lanes are invisible at their ~/apps/lanes path).
    Empty when no lanes folder is a symlink."""
    links = L.external_links(roots)
    out: list[str] = []
    for link in links:
        if link.status == "dangling":
            out.append(f"{link.path} is a symlink to {link.target}, which does not exist; is the external disk mounted?  "
                       "Its lanes are not listed until it is.")
        elif link.status == "renamed":
            out.append(f"{link.path} is a symlink to {link.real}, a folder with another name; the lanes in it are judged "
                       f"by that name ({os.path.basename(link.real)}), not by {link.name}.  Name the folder on the disk "
                       f"{link.name}.")
        elif link.status == "elsewhere":
            ext = ", ".join(str(r) for r in roots.external_lanes_roots) or "off"
            out.append(f"{link.path} is a symlink to {link.real}, which is not on the external lanes disk ({ext}); "
                       "its lanes are reported as unsanctioned.")
    if any(link.status in ("ok", "renamed") for link in links):
        fold = str.casefold if roots.case_insensitive else str
        linked = {fold(os.path.basename(link.real)) for link in links if link.status in ("ok", "renamed")}
        for ext in roots.external_lanes_roots:
            try:
                with os.scandir(ext) as it:
                    stray = sorted(e.name for e in it if not e.name.startswith(".") and e.is_dir()
                                   and fold(e.name) not in linked and not os.path.lexists(os.path.join(roots.lanes_root, e.name)))
            except OSError:
                continue
            if stray:
                out.append(f"{ext} holds {', '.join(stray[:6])}{' ...' if len(stray) > 6 else ''} with no symlink under "
                           f"{roots.lanes_root}; its lanes are not at their ~/apps/lanes path.")
    return out


def unreadable_roots(roots: L.Roots) -> list[dict]:
    """External lanes roots that are there and refuse to be read, as launchd meets an external disk it has no permission for.  A sweep
    finds nothing on such a root and looks clean, so it says so.  A root that is not there is not this:  that is an unmounted disk."""
    out: list[dict] = []
    seen: set[str] = set()
    for root in (os.fspath(r) for r in roots.external_lanes_roots):
        parts = root.split("/")
        mount = "/".join(parts[:3]) if len(parts) > 3 and parts[1] == "Volumes" else None
        for path in filter(None, (mount, root)):
            try:
                with os.scandir(path):
                    pass
            except PermissionError as exc:
                if path not in seen:
                    seen.add(path)
                    out.append({"path": path, "error": exc.strerror or type(exc).__name__})
                break
            except OSError:
                break
    return out


def build_report(home: str | os.PathLike[str], env: Mapping[str, str] | None = None, *,
                 cwd: str | os.PathLike[str] | None = None,
                 tmp_scan_roots: Iterable[str | os.PathLike[str]] | None = None,
                 deep: bool = False, sizes: bool = False, use_gh: bool = True,
                 registry: L.Registry | None = None,
                 run: Callable[..., CmdResult] = run_cmd,
                 gh_prs: Callable[[str], list[dict] | None] | None = None,
                 gh_bodies: Callable[[str], dict[int, str] | None] | None = None,
                 lsof_cwds: Callable[[], list[tuple[int, str, str]] | None] | None = None,
                 clock: Callable[[], _dt.datetime] | None = None, workers: int = 8,
                 case_insensitive: bool | None = None, only_class: str | None = None,
                 gh_limit: int = GH_LIMIT, fresh_days: float = FRESH_DAYS,
                 cleaner_retention_days: int | None = None,
                 main_clone_behind: int = MAIN_CLONE_BEHIND_LIMIT) -> dict:
    """Run the whole sweep and return the JSON-ready report.

    Everything that touches the machine is injectable: `run` (every subprocess), `gh_prs`
    (repo -> PR list or None), `gh_bodies` (repo -> {open PR number: body} or None, asked only for an open
    draft without the fleet-autopush label;  not asked at all when `gh_prs` is injected and this is not),
    `lsof_cwds` (-> rows or None), `clock`, `tmp_scan_roots` (default: the real temp dirs) and `cwd` (None
    skips the current-directory check).  `only_class` filters
    the output but `summary.strict_violations` always counts the whole machine.  `fresh_days` is the
    fresh-lane threshold (see `assess`); `cleaner_candidates` is computed over the checkouts shown.
    """
    env = os.environ if env is None else env
    clock = clock or _utc_now
    started = clock()
    now = started.timestamp()
    warnings: list[str] = []
    if registry is None:
        try:
            registry = L.load_registry(env=env)
        except (OSError, ValueError) as exc:
            registry = L.parse_registry({})
            warnings.append(f"registry unreadable ({type(exc).__name__}); app and seat names are partial")
    roots = L.make_roots(home, env, registry=registry, case_insensitive=case_insensitive)
    warnings.extend(roots.warnings)
    warnings.extend(external_lane_warnings(roots))
    ctx = _Ctx(roots, registry, run, now, sizes)
    fold = str.casefold if roots.case_insensitive else str

    # ---- discovery (b): bounded directory scan
    tmp_roots = list(default_tmp_scan_roots(env)) if tmp_scan_roots is None else list(tmp_scan_roots)
    plan = scan_plan(roots, tmp_roots, deep)
    cands: dict[str, _Cand] = {}
    found_fold: set[str] = set()
    scan_info: list[dict] = []
    for spec in plan:
        hits = find_git_dirs(spec.path, spec.depth, check_root=spec.check_root, skip=spec.skip,
                             found=found_fold, fold=fold)
        for hit in hits:
            key = L.real_key(hit, roots)
            found_fold.add(fold(hit))
            if key in cands:
                cands[key].sources.append(f"scan:{spec.label}")
            else:
                cands[key] = _Cand(hit, key, [f"scan:{spec.label}"])
        scan_info.append({"label": spec.label, "path": spec.path, "depth": spec.depth, "found": len(hits)})

    # ---- inspect + discovery (a): worktree lists, repeated until no new checkout appears
    checkouts: dict[str, Checkout] = {}
    listed: dict[str, list[WorktreeRecord] | None] = {}
    list_errors: dict[str, str] = {}
    parent_of_list: dict[str, str] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        pending = list(cands.values())
        for _ in range(4):
            if not pending:
                break
            for co in pool.map(lambda c: _inspect(c, ctx), pending):
                checkouts[co._key] = co
            want: dict[str, str] = {}
            for co in checkouts.values():
                if co.kind == "FULL-CLONE":
                    if co._git_ok:  # else git would list the enclosing repository's worktrees
                        want.setdefault(co._key, co.path)
                elif co.kind in ("LINKED-WORKTREE", "ORPHAN") and co.parent_repo and \
                        os.path.lexists(os.path.join(co.parent_repo, ".git")):
                    want.setdefault(L.real_key(co.parent_repo, roots), co.parent_repo)
            for pk in [k for k in want if k in listed]:
                del want[pk]
            keys = list(want)
            results = list(pool.map(lambda k: _list_worktrees(ctx, want[k]), keys))
            pending = []
            for pk, (parent, records, err) in zip(keys, results):
                listed[pk] = records
                parent_of_list[pk] = parent
                if err:
                    list_errors[pk] = err
                for rec in records or []:
                    k = L.real_key(rec.path, roots)
                    if rec.bare or k in checkouts or any(c.key == k for c in pending):
                        continue
                    if os.path.lexists(os.path.join(rec.path, ".git")):
                        # git prints the real path of a worktree; a lane stored on the external disk is shown at
                        # the ~/apps/lanes spelling the agents use.
                        pending.append(_Cand(L.display_path(rec.path, roots), k, [f"worktree-list:{parent}"]))
                        found_fold.add(fold(rec.path))
    anomalies: list[dict] = []
    prunable_seen: set[tuple[str, str]] = set()
    for pk, records in listed.items():
        if records is None:
            warnings.append(f"worktree list failed in {parent_of_list[pk]}: {list_errors.get(pk, '')}")
            parent_co = checkouts.get(pk)
            if parent_co is not None:
                # Without the list nobody knows what hangs off this repository, so it can never be
                # SAFE.  The admin directory is a plain listing; it also counts stale entries, so
                # it can overstate the live worktrees but never understate them.
                parent_co.read_errors.append("worktree list: " + list_errors.get(pk, "failed"))
                parent_co.registered_worktrees = _admin_worktree_count(parent_co)
            continue
        registered_keys = {L.real_key(r.path, roots) for r in records[1:]}
        live = 0
        for rec in records[1:]:
            missing = not os.path.lexists(rec.path)
            if rec.prunable is not None or missing:
                dedupe = (pk, L.real_key(rec.path, roots))
                if dedupe not in prunable_seen:
                    prunable_seen.add(dedupe)
                    why = rec.prunable or "registered path no longer exists"
                    shown = L.display_path(rec.path, roots)
                    anomalies.append({"type": "PRUNABLE", "path": shown, "realpath": shown,
                                      "detail": f"{why} (parent {parent_of_list[pk]})"})
            else:
                live += 1
        parent_co = checkouts.get(pk)
        if parent_co is not None:
            parent_co.registered_worktrees = live
        for co in checkouts.values():
            if co.kind == "LINKED-WORKTREE" and co.parent_repo and L.real_key(co.parent_repo, roots) == pk:
                co.registered = co._key in registered_keys
    for co in checkouts.values():
        if co.kind == "LINKED-WORKTREE" and co.registered is None and co.parent_repo:
            pk = L.real_key(co.parent_repo, roots)
            if pk in list_errors:
                co.read_errors.append("worktree list: " + list_errors[pk])

    # ---- PR state: ONE bulk gh call per repo
    prs_by_repo: dict[str, list[dict] | None] = {}
    gh_status = "skipped"
    if use_gh:
        fetch = gh_prs or make_gh_fetcher(run, gh_limit)
        need = sorted({co.owner_repo for co in checkouts.values()
                       if co.owner_repo and co.scope == "fleet" and co.head_sha and co.kind != "ORPHAN"
                       and co.branch not in DEFAULT_BRANCHES})

        def safe_fetch(repo: str) -> list[dict] | None:
            try:
                return fetch(repo)
            except Exception:  # noqa: BLE001 - a failed lookup means UNKNOWN, never a crash
                return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            for repo, data in zip(need, pool.map(safe_fetch, need)):
                prs_by_repo[repo] = data
        failed = sorted(repo for repo, data in prs_by_repo.items() if data is None)
        gh_status = "ok" if not failed else ("failed" if len(failed) == len(prs_by_repo) else "partial")
        if failed:
            warnings.append("gh PR lookup failed for " + ", ".join(failed) +
                            "; their checkouts report PR state UNKNOWN")
        # An open draft with no fleet-autopush label may still carry the body marker.  One small call per
        # such repo reads it.  The call is best effort:  if it fails the draft reads auto_draft None.
        body_fetch = gh_bodies if gh_bodies is not None else (make_gh_body_fetcher(run) if gh_prs is None else None)
        body_failed: list[str] = []
        for repo in sorted(prs_by_repo):
            listed_prs = prs_by_repo[repo]
            if listed_prs is None:
                continue
            refs = {r for co in checkouts.values() if co.owner_repo == repo for r in (co.branch, co.head_sha) if r}
            prs_by_repo[repo], lookup_failed = add_draft_bodies(repo, listed_prs, body_fetch, refs)
            if lookup_failed:
                body_failed.append(repo)
        if body_failed:
            warnings.append("gh open-PR body lookup failed for " + ", ".join(body_failed) +
                            "; a draft there without the fleet-autopush label reports auto-draft unknown")

    # ---- processes: one lsof call
    lsof_rows = (lsof_cwds or make_lsof_reader(run))()
    keymap = {co._key: co for co in checkouts.values()}
    attributed: dict[str, list[str]] = {}

    def deepest(path: str) -> Checkout | None:
        k = L.real_key(path, roots)
        while True:
            if k in keymap:
                return keymap[k]
            up = os.path.dirname(k)
            if up == k:
                return None
            k = up
    if lsof_rows is not None:
        for pid, comm, cwd_path in lsof_rows:
            owner = deepest(cwd_path)
            if owner is not None:
                attributed.setdefault(owner._key, []).append(f"{pid}:{comm}")
    special: dict[str, list[str]] = {}
    project_dir = (env.get("CLAUDE_PROJECT_DIR") or "").strip()
    for label, value in (("CLAUDE_PROJECT_DIR", project_dir), ("current working directory", cwd and os.fspath(cwd))):
        if value:
            owner = deepest(value)
            if owner is not None:
                special.setdefault(owner._key, []).append(f"active: is the {label}")

    # ---- classify
    for co in checkouts.values():
        procs = attributed.get(co._key, [])
        active_reasons = list(special.get(co._key, []))
        if procs:
            active_reasons.append("active: process cwd " + ", ".join(procs[:5]) + (" ..." if len(procs) > 5 else ""))
        co.cwd_procs = procs if lsof_rows is not None else None
        co.active = True if active_reasons else (None if lsof_rows is None else False)
        if co.kind == "ORPHAN":
            pr = PrMatch("N/A", basis="orphan")
        elif not co.head_sha:
            pr = PrMatch("N/A", basis="no commits")
        elif co.branch in DEFAULT_BRANCHES:
            pr = PrMatch("N/A", basis="default branch")
        elif co.scope != "fleet" or not co.owner_repo:
            pr = PrMatch("N/A", basis="not a fleet GitHub repo")
        elif not use_gh:
            pr = PrMatch("UNKNOWN", basis="gh skipped (--no-gh)")
        else:
            prs = prs_by_repo.get(co.owner_repo)
            truncated = prs is not None and len(prs) >= gh_limit

            def beyond(oid: str, _co: Checkout = co) -> int | None:
                res = _call(ctx, ["git", "rev-list", "--count", "HEAD", "--not", oid], _co.path)
                return int(res.out.strip()) if res.ok and res.out.strip().isdigit() else None
            pr = match_pr(co.branch, co.head_sha, prs, truncated=truncated, beyond=beyond, limit=gh_limit)
            if pr.state == "OPEN" and pr.auto_draft is True:
                pr = dataclasses.replace(pr, seat_commit=_seat_commit_since(ctx, co.path, pr.opened_at))
        assess(co, pr, active_reasons, fresh_days=fresh_days)

    # ---- anomalies and summary
    ordered = sorted(checkouts.values(), key=lambda c: c.path)
    for co in ordered:
        anomalies.extend(_anomalies_for(co))
    anomalies.sort(key=lambda a: (_ANOMALY_ORDER.index(a["type"]), a["path"]))
    strict_violations = sum(1 for co in ordered if _is_strict_violation(co))
    total_found = len(ordered)
    exception_rows, exceptions_problem = P.load_exceptions_reporting(env=env)
    host_kind = P.host_kind(env)
    for co in ordered:
        placement_verdict(co, roots, exception_rows, host_kind, registry=registry)
    main_clones = _main_clones(ctx, ordered, main_clone_behind)
    placement_anomalies = [
        {"type": "MISPLACED", "path": co.path, "detail": co.placement_reason}
        for co in ordered if co.placement_violation
    ]
    placement_anomalies += [
        {"type": "MAIN-CLONE", "path": row["path"], "detail": ", ".join(row["issues"])}
        for row in main_clones if row["issues"] and not row["exception"]
    ]
    placement_anomalies += [
        {"type": "EXPIRED-EXCEPTION", "path": row.pattern, "detail": f"{row.id} expired {row.expires}"}
        for row in P.expired_rows(exception_rows, host=host_kind)
    ]
    # Everything above is judged without the rows it has lost, so say that first and let the reader discount the rest.
    if exceptions_problem:
        placement_anomalies.insert(0, {"type": "EXCEPTIONS-UNUSABLE", "path": P.EXCEPTIONS_NAME, "detail": exceptions_problem})
    # A warning, not an anomaly:  nothing is wrong yet, so --strict-placement still passes, and the watcher files it ahead of the day.
    placement_warnings = [
        {"type": "EXPIRING-EXCEPTION", "path": row.pattern, "detail": f"{row.id} expires {row.expires}"}
        for row in P.expiring_rows(exception_rows, host=host_kind)
    ]
    # Also a warning:  old squash-merged branches look the same, so this asks a person to look and fails no check.
    placement_warnings += _code_clone_work(ordered, main_clones)
    placement_warnings += [
        {"type": "MODE-FILE", "path": f"mode-file:{problem}", "detail": "that line of the lane-guard mode file does nothing"}
        for problem in P.read_mode(os.fspath(roots.home), env).problems
    ]
    no_read = unreadable_roots(roots)
    warnings += [f"{row['path']} cannot be read ({row['error']}), so no checkout on it is in this report." for row in no_read]
    shown = ordered
    if only_class:
        want_cls = only_class.upper()
        shown = [c for c in ordered if c.location_class == want_cls]
        paths = {c.path for c in shown}
        anomalies = [a for a in anomalies if a["path"] in paths]
    summary = _summarize(shown, anomalies)
    summary["total_found"] = total_found
    summary["strict_violations"] = strict_violations
    # The whole machine, like strict_violations, and counted only by --strict-placement.
    summary["placement_violations"] = len(placement_anomalies)
    # A repo counts as gh-ok only when its bulk lookup returned a list.  A MERGED or CLOSED match can
    # only come from such a list, so this is the same fact stated per repo for a consumer to audit.
    gh_ok_repos = {repo for repo, data in prs_by_repo.items() if data is not None}
    candidates = cleaner_candidates(shown, fresh_days=fresh_days,
                                    cleaner_retention_days=cleaner_retention_days,
                                    gh_ok_repos=gh_ok_repos, everything=ordered)
    summary["cleaner_candidates"] = len(candidates)
    return {
        "schema": SCHEMA,
        "generated_at": started.isoformat(timespec="seconds"),
        "host": socket.gethostname(),
        "layout_mode": roots.layout_mode,
        "home": os.fspath(roots.home),
        "only_class": only_class.upper() if only_class else None,
        "fresh_days": _plain_number(fresh_days),
        "cleaner_min_days": _plain_number(cleaner_age_floor(fresh_days, cleaner_retention_days)),
        "lsof": "ok" if lsof_rows is not None else "unavailable",
        "gh": gh_status,
        "gh_repos": {repo: ("ok" if repo in gh_ok_repos else "failed") for repo in sorted(prs_by_repo)},
        "warnings": warnings,
        "scan": scan_info,
        "checkouts": [c.to_dict() for c in shown],
        "anomalies": anomalies,
        "cleaner_candidates": candidates,
        "main_clones": main_clones,
        "placement_anomalies": placement_anomalies,
        "placement_warnings": placement_warnings,
        "unreadable_roots": no_read,
        "summary": summary,
    }


def _plain_number(value: float) -> int | float:
    """7.0 reads as 7 in the JSON."""
    return int(value) if float(value).is_integer() else value


def _count(values: Iterable[object]) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[str(v)] = out.get(str(v), 0) + 1
    return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))


def _summarize(shown: Sequence[Checkout], anomalies: Sequence[dict]) -> dict:
    return {
        "total": len(shown),
        "by_location_class": _count(c.location_class for c in shown),
        "by_layout_status": _count(c.layout_status or "unknown" for c in shown),
        "by_safety": _count(c.safety for c in shown),
        "by_creating_tool": _count(c.creating_tool for c in shown),
        "by_repo": _count(c.owner_repo or "(no github remote)" for c in shown),
        "by_kind": _count(c.kind for c in shown),
        "by_pr_state": _count(c.pr_state for c in shown),
        "dropped_ball": sum(1 for c in shown if c.dropped_ball is True),
        "dropped_ball_unknown": sum(1 for c in shown if c.dropped_ball is None),
        "forbidden_tmp": sum(1 for c in shown if c.location_class == "FORBIDDEN_TMP"),
        "tool_cache": sum(1 for c in shown if c.tool_cache),
        "anomalies_by_type": _count(a["type"] for a in anomalies),
    }


# --------------------------------------------------------------------------- text output

def _tilde(path: str, home: str) -> str:
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def _stamp(iso: str) -> str:
    """Local time, 12-hour, no zone name: Wed, Oct 7, 11:16am."""
    try:
        dt = _dt.datetime.fromisoformat(iso).astimezone()
    except ValueError:
        return iso
    hour = dt.hour % 12 or 12
    return f"{dt.strftime('%a, %b')} {dt.day}, {hour}:{dt.minute:02d}{'am' if dt.hour < 12 else 'pm'}"


def _table(title: str, counts: Mapping[str, int], limit: int | None = None) -> list[str]:
    if not counts:
        return []
    items = list(counts.items())
    rest = items[limit:] if limit else []
    items = items[:limit] if limit else items
    width = max(len(k) for k, _ in items)
    lines = [title] + [f"  {k.ljust(width)}  {v:>4}" for k, v in items]
    if rest:
        lines.append(f"  ... {len(rest)} more ({sum(v for _, v in rest)} checkouts); see the JSON")
    return lines + [""]


def _row(co: dict, home: str) -> list[str]:
    bits = [co["kind"], co["location_class"], co["branch"] or f"(detached {co['detached_sha']})"]
    if co.get("layout_status") and co["layout_status"] != "correct":
        label = L.STATUS_LABELS.get(co["layout_status"], co["layout_status"])
        bits.append(f"layout {label}" + (f" -> {_tilde(co['layout_target'], home)}" if co.get("layout_target") else ""))
    if co["tool_cache"]:
        bits.append("[tool cache]")
    facts = []
    if co["dirty_tracked"] is not None:
        facts.append(f"dirty {co['dirty_tracked']}t/{co['dirty_untracked']}u")
    if co["unpushed"]:
        facts.append(f"unpushed {co['unpushed']}")
    if co.get("never_pushed"):
        age = co.get("never_pushed_age_hours")
        facts.append("never pushed" + ("" if age is None else f" (oldest commit {age:g}h old)"))
    if co.get("git_op_in_progress"):
        facts.append("git op " + ",".join(co["git_op_in_progress"]))
    facts.append(f"PR {co['pr_state']}" + (f" #{co['pr_number']}" if co["pr_number"] else ""))
    facts.append(f"tool {co['creating_tool']}")
    lines = [f"  {_tilde(co['path'], home)}", f"      {'  '.join(bits)}", f"      {'; '.join(facts)}"]
    lines += [f"      - {r}" for r in co["safety_reasons"]]
    return lines


def render_text(report: Mapping) -> str:
    """The summary tables, then NEEDS-REVIEW and anomaly sections, most urgent first."""
    home = report["home"]
    s = report["summary"]
    out = [f"Lane doctor  {_stamp(report['generated_at'])}  {report['host']}  layout {report['layout_mode']}  "
           f"checkouts {s['total']}" + (f" of {s['total_found']}" if s["total"] != s["total_found"] else ""), ""]
    if report["warnings"]:
        out += [f"warning: {w}" for w in report["warnings"]] + [""]
    if report["lsof"] != "ok":
        out += ["lsof unavailable: ACTIVE cannot be determined, so clean checkouts report UNKNOWN", ""]
    out += _table("Location class", s["by_location_class"])
    out += _table("Layout (v2)", {L.STATUS_LABELS.get(k, k): v for k, v in s["by_layout_status"].items()})
    out += _table("Safety class", s["by_safety"])
    out += _table("Creating tool", s["by_creating_tool"])
    out += _table("Repo", s["by_repo"], limit=15)
    out += [f"Dropped ball {s['dropped_ball']} (PR state unknown for {s['dropped_ball_unknown']})   "
            f"Forbidden tmp {s['forbidden_tmp']}   Tool caches {s['tool_cache']}   "
            f"Strict violations {s['strict_violations']}"]
    if "cleaner_candidates" in report:
        floor = report.get("cleaner_min_days", FRESH_DAYS)
        out.append(f"Cleaner candidates {len(report['cleaner_candidates'])} (merged PR, clean, idle {floor:g}+ days; "
                   "--cleaner-list prints the paths)")
    if report.get("main_clones") is not None:
        out.append(f"Placement problems {s.get('placement_violations', 0)}   "
                   f"Main clones {len(report['main_clones'])}")
    out.append("")
    if report.get("shim_reach") is not None:
        out += _shim_reach_module().render(report["shim_reach"]) + [""]
    if report.get("placement_anomalies"):
        out.append(f"PLACEMENT ({len(report['placement_anomalies'])})")
        out += [f"  {a['type']:<18} {a['path']}  {a['detail']}" for a in report["placement_anomalies"]]
        out.append("")
    cos = report["checkouts"]
    dropped = [c for c in cos if c["dropped_ball"] is True]
    tmp = [c for c in cos if c["location_class"] == "FORBIDDEN_TMP" and c not in dropped]
    review = [c for c in cos if c["safety"] == "NEEDS-REVIEW" and c not in dropped and c not in tmp]
    unknown = [c for c in cos if c["safety"] == "UNKNOWN" and c not in tmp]
    for title, items in (("DROPPED BALL: dirty or unpushed, no open PR", dropped),
                         ("FORBIDDEN TMP: checkouts in temp directories", tmp),
                         ("NEEDS-REVIEW", review), ("UNKNOWN", unknown)):
        if items:
            out.append(f"{title} ({len(items)})")
            for c in items:
                out += _row(c, home)
            out.append("")
    if report["anomalies"]:
        out.append(f"ANOMALIES ({len(report['anomalies'])})")
        for a in report["anomalies"]:
            out.append(f"  {a['type']}  {_tilde(a['path'], home)}  {a['detail']}")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


# --------------------------------------------------------------------------- command line

class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        # argparse exits 2 on usage errors, which would collide with the --strict exit code.
        self.print_usage(sys.stderr)
        self.exit(64, f"{self.prog}: error: {message}\n")


def _write_atomic(path: str, text: str) -> None:
    target = Path(path)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()


_EPILOG = f"""\
safety classes: ACTIVE, NEEDS-REVIEW, UNKNOWN, SAFE-TO-REMOVE, TOOL-CACHE (plugin and marketplace
clones; never a dropped ball, never in the attention lists).

fresh lanes: a lane, review or managed checkout younger than --fresh-days (default {FRESH_DAYS}) by
age or by idle time, with no merged PR for its HEAD, is NEEDS-REVIEW ("fresh lane: age Nd, idle Nd, not
merged") and never SAFE-TO-REMOVE.  A merged PR overrides it.  An unreadable age is UNKNOWN.

cleaners: SAFE-TO-REMOVE alone is not enough to delete anything.  cleaner_candidates in the JSON (and
--cleaner-list) names only checkouts that are SAFE-TO-REMOVE with merged-PR evidence, a lane location,
age and idle time of at least max(--fresh-days, {FRESH_DAYS}) days unless --cleaner-retention-days sets
the 1-to-90-day floor, no .janitor-keep, no process cwd, no read
errors, a successful gh lookup for the repo, and that are registered linked worktrees.  Check
generated_at, gh and lsof in the JSON before acting on a saved report.

placement: placement_anomalies in the JSON lists what the Lane Map does not allow:  a fleet checkout the map calls
wrong or unsanctioned, a full clone in a lane folder, a clone in the Code root off its default branch, detached, ahead,
over --main-clone-behind commits behind or holding a stale index.lock, and an exception past its expiry.  Rows of
fleet_lanes/placement-exceptions.json excuse a checkout.  --strict leaves all of this out, so a worktree under
~/Code/<Repo>/.muse or .claude still passes it;  --strict-placement counts them.  sanctioned and cleanup_eligible are
separate fields, and only cleanup_eligible matters to cleaner_candidates.

exit codes: 0 normally, 2 with --strict when a forbidden or unsanctioned checkout exists or with --strict-placement
when placement_anomalies is not empty, 64 for a usage error.  --strict-placement also says which shell shapes find the git shim,
which fails no check:  fleet_lanes/shim_reach.py."""


def main(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None,
         clock: Callable[[], _dt.datetime] | None = None, run: Callable[..., CmdResult] = run_cmd,
         gh_prs: Callable[[str], list[dict] | None] | None = None,
         lsof_cwds: Callable[[], list[tuple[int, str, str]] | None] | None = None,
         cwd: str | None = None, stdout=None, stderr=None) -> int:
    """CLI entry.  Exit 0 normally, 2 with --strict when a FORBIDDEN_TMP, FORBIDDEN_CODE_TOPLEVEL
    or UNSANCTIONED checkout exists, 64 for a usage error (a bad flag, a bad --fresh-days, or
    --cleaner-list together with --json).  With --cleaner-list stdout holds only the candidate real
    paths, one per line; anything the reader should know about a missing fact goes to stderr."""
    env = os.environ if env is None else env
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    p = _Parser(prog="fleet_lanes.doctor", description="Find every git checkout on this Mac.  Report only.",
                epilog=_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--json", action="store_true", help="print the JSON report instead of text")
    p.add_argument("--write", metavar="PATH", help="also write the JSON report here (atomic)")
    p.add_argument("--sizes", action="store_true", help="measure size with du (slow)")
    p.add_argument("--deep", action="store_true", help="also scan ~/Documents, ~/Desktop, ~/Downloads")
    p.add_argument("--no-gh", action="store_true", help="skip PR lookups (PR state becomes UNKNOWN)")
    p.add_argument("--gh-limit", metavar="N", type=int, default=GH_LIMIT,
                   help=f"PRs fetched per repo (default {GH_LIMIT}, max 1000); a list that fills the limit "
                        "cannot prove a branch has no PR, so unmatched checkouts report UNKNOWN")
    p.add_argument("--fresh-days", metavar="N", type=float, default=FRESH_DAYS,
                   help=f"a lane younger than N days (age or idle) that has not merged is NEEDS-REVIEW, never "
                        f"SAFE-TO-REMOVE (default {FRESH_DAYS}, 0 to 3650).  Without a cleaner retention override, "
                        f"the cleaner floor is max(N, {FRESH_DAYS}) days")
    p.add_argument("--cleaner-retention-days", metavar="N", type=int,
                   help="minimum lane age and idle time for cleaner candidates (integer 1 to 90; default 7; "
                        "overrides the --fresh-days floor only for cleaner candidates)")
    p.add_argument("--cleaner-list", action="store_true",
                   help="print only the cleaner candidates (real paths, one per line) and nothing else on "
                        "stdout; an empty list prints nothing; cannot be combined with --json (use --write)")
    p.add_argument("--home", metavar="PATH", help="treat PATH as the home directory (tests)")
    p.add_argument("--tmp-root", metavar="PATH", action="append",
                   help="scan this temp root instead of the real ones (repeatable; tests)")
    p.add_argument("--strict", action="store_true", help="exit 2 if any forbidden or unsanctioned checkout exists")
    p.add_argument("--strict-placement", action="store_true",
                   help="exit 2 if placement_anomalies is not empty (see placement, below)")
    p.add_argument("--shim-reach", action="store_true",
                   help="also say which common shell shapes find the git shim (--strict-placement implies this; it starts those shells)")
    p.add_argument("--main-clone-behind", metavar="N", type=int, default=MAIN_CLONE_BEHIND_LIMIT,
                   help=f"report a clone in the Code root more than N commits behind its default branch "
                        f"(default {MAIN_CLONE_BEHIND_LIMIT})")
    p.add_argument("--only-class", metavar="CLASS", type=str.upper,
                   choices=[str(c) for c in L.LocationClass], help="show only this location class")
    args = p.parse_args(argv)
    if not 1 <= args.gh_limit <= 1000:
        p.error("--gh-limit must be between 1 and 1000")
    if not 0 <= args.fresh_days <= 3650:  # also rejects nan
        p.error("--fresh-days must be a number between 0 and 3650")
    if args.cleaner_retention_days is not None and not 1 <= args.cleaner_retention_days <= 90:
        p.error("--cleaner-retention-days must be an integer between 1 and 90")
    if args.cleaner_list and args.json:
        p.error("--cleaner-list and --json both write stdout; use --write PATH to keep the JSON")
    home = args.home or env.get("HOME") or os.path.expanduser("~")
    report = build_report(
        home, env, cwd=cwd if cwd is not None else os.getcwd(), tmp_scan_roots=args.tmp_root,
        deep=args.deep, sizes=args.sizes, use_gh=not args.no_gh, run=run, gh_prs=gh_prs,
        lsof_cwds=lsof_cwds, clock=clock, only_class=args.only_class, gh_limit=args.gh_limit,
        fresh_days=args.fresh_days, cleaner_retention_days=args.cleaner_retention_days,
        main_clone_behind=args.main_clone_behind)
    if args.shim_reach or args.strict_placement:
        reach = _shim_reach_module()
        if reach is not None:
            report["shim_reach"] = reach.shim_reach(home, env)
        else:
            report["warnings"].append("this copy of the tools has no shim_reach module, so shim reach was not checked.")
    text = json.dumps(report, indent=2, sort_keys=False) + "\n"
    if args.write:
        _write_atomic(args.write, text)
    if args.cleaner_list:
        stdout.write("".join(path + "\n" for path in report["cleaner_candidates"]))
        for note in _cleaner_notes(report):
            stderr.write(f"fleet_lanes.doctor: {note}\n")
    else:
        stdout.write(text if args.json else render_text(report))
    if args.strict and report["summary"]["strict_violations"]:
        return 2
    return 2 if args.strict_placement and report["summary"]["placement_violations"] else 0


def _shim_reach_module():
    """Imported only when asked for, because the server's reviewed CLI bundle carries the doctor without it, and `lane` must still run."""
    try:
        from . import shim_reach
    except ImportError:
        return None
    return shim_reach


def _cleaner_notes(report: Mapping) -> list[str]:
    """Why the cleaner list may be shorter than the machine suggests.  Stderr only."""
    notes: list[str] = []
    if report["gh"] != "ok":
        notes.append(f"gh lookups are {report['gh']}: lanes in a repo without a PR list cannot be candidates")
    if report["lsof"] != "ok":
        notes.append("lsof unavailable: no lane can be shown idle, so none is a candidate")
    return notes


if __name__ == "__main__":
    sys.exit(main())
