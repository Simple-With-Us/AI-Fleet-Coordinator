"""lane retire and lane prune: remove a seat's finished lanes with `git worktree remove`, never on a guess.

    lane retire <path-or-slug> [--repo APP] [--dry-run] [--json]
    lane prune [--seat NAME] [--all-seats] [--repo APP] [--apply] [--json]

`lane retire` removes ONE lane of your own seat (AGENT_SEAT) once its work is safe on GitHub: run it from
outside the lane (`cd ~ && lane retire <slug>`) when the PR has merged.  `lane prune` looks at every lane of a
seat (default: yours) in every registered repo, prints a table with a decision and a reason for each, and
removes the removable ones only with `--apply`.  The dry run is the default.  `--seat` names a seat (its tag
such as CLAUDE or its folder name such as claude, any case); another seat than yours is refused unless
`--all-seats` is also given, and `--all-seats` alone looks at every seat.

A lane is removable only when ALL of these hold (each is a reason in the table when it does not):

  * it is a linked worktree that git lists in the integration tree, under the lanes root (an external-disk lane
    counts), and never the integration tree or anything else under ~/Code;
  * its folder name (and its lane.json, when there is one) says it belongs to the chosen seat;
  * it is not locked, no process has its cwd inside it (`lsof -d cwd`; if lsof fails nothing is removed), no git
    operation is in progress (MERGE_HEAD, rebase, cherry-pick, revert, bisect, sequencer, index.lock) and it has
    no `.janitor-keep` marker;
  * `git status` shows no tracked edit, no untracked file and no git-ignored local state (a .env, a database:
    anything ignored that is not build output, by the doctor's own list, `doctor.split_ignored`);
  * nothing is unpushed: HEAD is reachable from a branch that exists on origin right now (the shas `git
    ls-remote --heads origin` reports; no other local remote-tracking ref counts, since a branch deleted on
    origin without a `fetch --prune` leaves a stale one, and another remote never vouches), or HEAD is in
    origin/<default> (never deleted or rewound), or a merged or closed PR holds HEAD (its head is HEAD or
    contains it), because a squash-merged branch whose remote ref was pruned is safe on GitHub but on no branch;
  * the work is done: the PR for its branch (the local name or the upstream name, since a sweep lane pushes
    `HEAD:<pr head>`) or for HEAD is MERGED or CLOSED with none still OPEN and its head is HEAD, or contains HEAD
    while the lane has commits of its own (a PR that only used the same branch name, or whose head merely sits
    on today's origin/<default>, is no evidence), or HEAD is merged into origin/<default>, or its upstream
    branch no longer exists on origin.  A MERGED PR that used the branch name also counts when HEAD's tree is
    exactly the tree of a commit on origin/<default>: a squash merge rewrites the commits, so the head can
    never hold HEAD, but the tree it landed is identical (AFC-647).  It also counts when every path the lane
    changed since its merge base with origin/<default> is byte-identical in a commit of that MERGED PR (its head
    or one of its own commits):  a lane published through the GitHub API never pushes its own commits, and the
    PR may be revised on GitHub or squash-merged onto a moved origin/<default>.  That PR head is fetched from
    refs/pull/<n>/head into the object store only (no ref, no FETCH_HEAD) when it is not already here.
    A review checkout (review-pr-<n>) is done when PR <n> is MERGED or CLOSED; prune keeps one of an OPEN PR,
    and an explicit `lane retire` may remove it (it is read-only by design).

`lane prune` adds two guards that `lane retire` (an explicit request from the seat that owns the lane) does not:
a lane with activity in the last RECENT_MINUTES (15) minutes is kept (its git dir HEAD, index and reflog, the
folder itself and the manifest's created_at), and a lane whose only "done" evidence is that HEAD sits in
origin/<default> with no upstream and no PR (a lane that was made and never used) is kept until it has been idle
EMPTY_LANE_HOURS (24) hours, so a prune never takes the lane a parallel session of the same seat just opened.

How it removes, under the same per-repo lock as `lane new` (`lane._repo_lock`): `git status` once more, then
`git worktree remove <path>` WITHOUT --force (git itself refuses a dirty or locked worktree, a second guard),
then `git branch -d <branch>` (never -D; after a squash merge git usually says "not fully merged" and the branch
is reported as kept, which is not an error).  `git worktree prune` runs only when a prunable entry is left that
is a lane of the chosen seat under the lanes root, and never while a lanes/<Repo> symlink is dangling (the
external disk is not mounted: prune would delete the registry entries of every lane on it,
docs/protocols/lane-map.md, External Lanes).  It never runs rm, never forces, never pushes, and never deletes a
remote branch.

Every git, simple-git and lsof call goes through `Runner`, whose allowlist is `check_allowed` below (a
separate list from `lane new`'s, which still refuses every remove).  PR state comes from the seat's own
relay:  paged `gr_wf_pr_list_page` calls through the seat's `simple-git` (state all), plus a `--head`-style
page only for a lane the bulk pages could not place.  No gh and no owner credential is involved (AFC-647).
When the relay refuses or cannot be reached, a lane (never a review checkout) is retired only on local proof
(AFC-696): no net change against its merge base with origin/<default>, every path it changed byte-identical at
origin/<default>'s tip, or HEAD's tree equal to a recent origin/<default> commit.  The reason names the
evidence used; anything else keeps failing closed ("PR lookup failed (relay)", exit 69).  A lane whose branch or
upstream is still live on origin is never retired on local proof alone, since an open PR could exist there.

Exit codes: 0 ok (some lanes may be kept: read the table), 64 usage or refusal (`lane retire` of a lane that is
not removable is a refusal), 69 git, relay or lsof failed, or a removal failed.  With the relay down, `prune`
still exits 69 (the relay error stays in the plan) even when `--apply` removed lanes on local evidence:  read the
table, not the exit code, to see what was removed.

Python 3.9 safe.  Tests: fleet_lanes/tests/test_retire.py (real git, a local bare origin, the relay and lsof faked).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import datetime as _dt
import hashlib
import json
import os
import re
import secrets
import stat
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import doctor as D
from . import lane as K
from . import layout as L

__all__ = [
    "EMPTY_LANE_HOURS",
    "RECENT_MINUTES",
    "RELAY_BULK_LIMIT",
    "Facts",
    "PrView",
    "Runner",
    "check_allowed",
    "decide",
    "main",
]

RECENT_MINUTES = 15
EMPTY_LANE_HOURS = 24
# PR state comes from the seat's own relay verb (gr_wf_pr_list_page through the
# seat's simple-git), never from gh:  a seat without the owner's gh credential
# can retire its own lanes, and the state it reads is its own identity's
# (AFC-647).  Pages of 50, at most 20 pages — the same 1000-row bound the gh
# bulk list had.
RELAY_PAGE = 50
RELAY_MAX_PAGES = 20
RELAY_HEAD_PAGE = 20
# Live branches through the relay (gr_wf_branches), pages of 50: seats cannot authenticate git over ssh, so the
# live-branch check reads the relay first and falls back to `git ls-remote` only when the relay gave no answer.
RELAY_BRANCH_PAGES = 60
RELAY_BRANCH_BUDGET = 180.0  # seconds for the whole branch walk
RELAY_BULK_LIMIT = RELAY_PAGE * RELAY_MAX_PAGES
# How far back along origin/<default> the squash-merge tree comparison looks.
TREE_LANDED_COMMITS = 100
# How many commits of a merged PR (those not on origin/<default>) the content comparison reads.
PR_CONTENT_COMMITS = 50
# How many MERGED PRs on a reused branch name (newest first) that comparison tries.
PR_CONTENT_PRS = 2
WORKERS = 8
# AFC-936 briefly registered these folders. Keep leftovers out of automatic cleanup,
# even if a compatibility alias would otherwise reclassify the path as a live seat.
_WITHDRAWN_LANE_FOLDERS = ("grok-bot", "jet-chat", "operator")

_CAPS = {"git": 30.0, "remove": 600.0, "net": 90.0, "relay": 90.0, "lsof": 30.0}
_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_GH_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_REVIEW = re.compile(r"^review-pr-([0-9]{1,9})(?:-([a-z0-9]+(?:-[a-z0-9]+)*))?$")
_BRANCH_KEY = re.compile(r"^branch\.(.+)\.(merge|remote)$")
_ORIGIN_BLOB = re.compile(r"^refs/remotes/origin/([^:]+):(.+)$")
_MERGED_AT = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})"
)
_PULL_HEAD = re.compile(r"^refs/pull/[1-9][0-9]{0,8}/head$")
_REVPARSE_SOLO = frozenset(
    {"--absolute-git-dir", "--git-common-dir", "--show-toplevel"}
)


# --------------------------------------------------------------------------- the allowlist and the runner


def _rel_path_ok(path: str) -> bool:
    """A plain repo-relative path: no NUL or newline, not absolute, not option-like, no `.` or `..` part."""
    if not path or "\x00" in path or "\n" in path or path[0] in "/-":
        return False
    return not any(part in ("", ".", "..") for part in path.split("/"))


def _git_key(
    args: Sequence[str], write_root: str | None, fold: Callable[[str], str]
) -> str | None:
    """The timeout key for an allowed git command, else None.  Exact shapes only."""
    a = list(args)
    if a == ["worktree", "list", "--porcelain"] or a == ["worktree", "prune"]:
        return "git"
    if len(a) == 3 and a[:2] == ["worktree", "remove"]:
        return "remove" if K._dest_ok(a[2], write_root, fold) else None
    if len(a) == 3 and a[:2] == ["branch", "-d"]:
        return "git" if K.valid_ref_name(a[2]) else None
    if a == ["status", "--porcelain", "--ignored", "--untracked-files=normal"]:
        return "git"
    if len(a) == 5 and a[:4] == ["rev-list", "--count", "HEAD", "--not"]:
        return "git" if _SHA.match(a[4]) else None
    if len(a) >= 5 and a[:5] == [
        "rev-list",
        "--count",
        "--ignore-missing",
        "HEAD",
        "--not",
    ]:
        return "git" if all(_SHA.match(x) for x in a[5:]) else None
    if len(a) == 2 and a[0] == "rev-parse" and a[1] in _REVPARSE_SOLO:
        return "git"
    if len(a) == 4 and a[:3] == ["rev-parse", "--verify", "-q"]:
        rev = a[3]
        for suffix in ("^{commit}", "^{tree}"):
            if rev.endswith(suffix):
                rev = rev[: -len(suffix)]
                break
        if rev == "HEAD" or _SHA.match(rev):
            return "git"
        if (
            a[3].endswith(("^{tree}", "^{commit}"))
            and rev.startswith("refs/remotes/origin/")
            and K.valid_ref_name(rev)
        ):
            return "git"
        if a[3].endswith("^{commit}") and rev.startswith("refs/heads/") and K.valid_ref_name(rev):
            return "git"
        m = _ORIGIN_BLOB.match(a[3])
        return (
            "git"
            if (
                m
                and _rel_path_ok(m.group(2))
                and K.valid_ref_name("origin/" + m.group(1))
            )
            else None
        )
    if len(a) == 3 and a[:2] == ["config", "--get"]:
        if a[2] == "remote.origin.url":
            return "git"
        m = _BRANCH_KEY.match(a[2])
        return "git" if (m and K.valid_ref_name(m.group(1))) else None
    if len(a) == 4 and a[:3] == ["merge-base", "--is-ancestor", "HEAD"]:
        ref = a[3]
        return (
            "git"
            if (ref.startswith("refs/remotes/origin/") and K.valid_ref_name(ref))
            else None
        )
    if a == ["symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD"]:
        return "git"
    if a == ["status", "--porcelain", "--untracked-files=all"]:
        return "git"
    if len(a) == 3 and a[:2] == ["hash-object", "--"]:
        return "git" if _rel_path_ok(a[2]) else None
    if len(a) == 3 and a[:2] == ["checkout", "--"]:
        return "git" if _rel_path_ok(a[2]) else None
    if a == ["ls-remote", "--heads", "origin"]:
        return "net"
    # The one fetch: a merged PR's head commits, into the object store only (no ref, no FETCH_HEAD, no tags).
    if (
        len(a) == 7
        and a[:6]
        == [
            "fetch",
            "--no-tags",
            "--no-write-fetch-head",
            "--no-recurse-submodules",
            "--quiet",
            "origin",
        ]
        and _PULL_HEAD.match(a[6])
    ):
        return "net"
    if len(a) == 3 and a[:2] == ["merge-base", "HEAD"]:
        ref = a[2]
        return (
            "git"
            if (ref.startswith("refs/remotes/origin/") and K.valid_ref_name(ref))
            else None
        )
    if (
        len(a) == 6
        and a[:4] == ["diff", "--name-only", "-z", "--no-renames"]
        and _SHA.match(a[4])
        and a[5] == "HEAD"
    ):
        return "git"
    if (
        len(a) == 5
        and a[0] == "rev-list"
        and a[1] == f"--max-count={PR_CONTENT_COMMITS}"
        and _SHA.match(a[2])
        and a[3] == "--not"
        and a[4].startswith("refs/remotes/origin/")
        and K.valid_ref_name(a[4])
    ):
        return "git"
    if (
        len(a) == 4
        and a[0] == "rev-list"
        and a[1] == f"--max-count={TREE_LANDED_COMMITS}"
        and a[2] == "--format=%T"
        and a[3].startswith("refs/remotes/origin/")
        and K.valid_ref_name(a[3])
    ):
        return "git"
    return None


def _relay_ok(args: Sequence[str]) -> bool:
    """The one relay call this tool makes:  simple-git call gr_wf_pr_list_page --args-json <json> --json,
    where the JSON is exactly {repo, state: "all", per_page, page?} for a bulk page or
    {repo, state: "all", head, per_page} for the per-head fallback.  Nothing else is a relay call."""
    a = list(args)
    if len(a) != 5 or a[:2] != ["call", "gr_wf_pr_list_page"] or a[2] != "--args-json" or a[4] != "--json":
        return False
    try:
        query = json.loads(a[3])
    except ValueError:
        return False
    if not isinstance(query, dict) or not _GH_REPO.match(str(query.get("repo", ""))):
        return False
    if query.get("state") != "all":
        return False
    keys = set(query)
    if "head" in keys:
        return (
            keys == {"repo", "state", "head", "per_page"}
            and query["per_page"] == RELAY_HEAD_PAGE
            and K.valid_ref_name(str(query["head"]))
        )
    return (
        keys == {"repo", "state", "per_page", "page"}
        and query["per_page"] == RELAY_PAGE
        and type(query["page"]) is int
        and 1 <= query["page"] <= RELAY_MAX_PAGES
    )


def _relay_branches_ok(args: Sequence[str]) -> bool:
    """simple-git call gr_wf_branches --args-json {repo, per_page, page} --json: one page of live branches."""
    a = list(args)
    if len(a) != 5 or a[:2] != ["call", "gr_wf_branches"] or a[2] != "--args-json" or a[4] != "--json":
        return False
    try:
        query = json.loads(a[3])
    except ValueError:
        return False
    return (
        isinstance(query, dict)
        and set(query) == {"repo", "per_page", "page"}
        and bool(_GH_REPO.match(str(query.get("repo", ""))))
        and query["per_page"] == RELAY_PAGE
        and type(query["page"]) is int
        and 1 <= query["page"] <= RELAY_BRANCH_PAGES
    )


def check_allowed(
    argv: Sequence[str],
    *,
    write_root: str | os.PathLike[str] | None = None,
    fold: Callable[[str], str] | None = None,
) -> float:
    """The timeout cap for an allowlisted command, else CommandRefused (no process is started).

    git: worktree list --porcelain | worktree remove <path inside the lanes root> (never --force) | worktree prune |
    branch -d <ref> (never -D) | status --porcelain --ignored --untracked-files=normal | rev-list --count HEAD
    --not <sha> | rev-list --count --ignore-missing HEAD --not <sha>... | rev-list --max-count=100
    --format=%T refs/remotes/origin/<ref> | rev-parse (--absolute-git-dir | --git-common-dir | --show-toplevel | --verify -q
    HEAD-or-sha[^{commit}|^{tree}] or refs/remotes/origin/<ref>[^{commit}|^{tree}]) | config --get (remote.origin.url | branch.<ref>.merge | branch.<ref>.remote) | merge-base
    --is-ancestor HEAD refs/remotes/origin/<ref> | merge-base HEAD refs/remotes/origin/<ref> | diff --name-only -z
    --no-renames <sha> HEAD | rev-list --max-count=50 <sha> --not refs/remotes/origin/<ref> | symbolic-ref -q --short
    refs/remotes/origin/HEAD | ls-remote --heads origin | fetch --no-tags --no-write-fetch-head --no-recurse-submodules
    --quiet origin refs/pull/<n>/head (objects only: no ref and no FETCH_HEAD is written).  simple-git: call
    gr_wf_pr_list_page --args-json <the two bounded shapes> --json | call gr_wf_branches --args-json {repo, per_page, page} --json.
    lsof: -d cwd -Fpcn."""
    if (
        not argv
        or not all(isinstance(a, str) for a in argv)
        or any("\x00" in a for a in argv)
    ):
        raise K.CommandRefused("empty, non-string or NUL-bearing command")
    fold = fold or (lambda s: s)
    root = os.fspath(write_root) if write_root is not None else None
    key: str | None = None
    if argv[0] == "git":
        key = _git_key(argv[1:], root, fold)
    elif argv[0] == "simple-git":
        key = "relay" if (_relay_ok(argv[1:]) or _relay_branches_ok(argv[1:])) else None
    elif argv[0] == "lsof":
        key = "lsof" if list(argv[1:]) == ["-d", "cwd", "-Fpcn"] else None
    if key is None:
        raise K.CommandRefused(
            "not on the lane retire allowlist: " + " ".join(argv[:5])
        )
    return _CAPS[key]


class Runner:
    """The one place a retire or prune command starts: `check_allowed` first, then the process starter (tests swap
    `exec_fn`).  git gets `--no-optional-locks -c core.fsmonitor=false`, so `git status` never rewrites a lane's
    index, and the GIT_DIR family is stripped from the environment."""

    def __init__(
        self,
        env: Mapping[str, str],
        *,
        write_root: str | os.PathLike[str] | None = None,
        fold: Callable[[str], str] | None = None,
        exec_fn: K.ExecFn | None = None,
    ) -> None:
        self._env = K._child_env(env)
        self._env["GIT_OPTIONAL_LOCKS"] = "0"
        self._write_root = os.fspath(write_root) if write_root is not None else None
        self._fold = fold or (lambda s: s)
        self._exec = exec_fn or K.default_exec

    def __call__(
        self,
        argv: Sequence[str],
        cwd: str | os.PathLike[str] | None = None,
        *,
        local_git: bool = False,
    ) -> D.CmdResult:
        cap = check_allowed(argv, write_root=self._write_root, fold=self._fold)
        full = list(argv)
        if full[0] == "git":
            full = [
                "git",
                "--no-optional-locks",
                "-c",
                "core.fsmonitor=false",
                *full[1:],
            ]
        env = self._env
        if local_git:
            env = {
                **env,
                "GIT_ALLOW_PROTOCOL": "",
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_NO_REPLACE_OBJECTS": "1",
            }
        return self._exec(full, os.fspath(cwd) if cwd is not None else None, env, cap)


# --------------------------------------------------------------------------- facts and the decision


@dataclass
class PrView:
    """What GitHub says about the PR(s) that match a lane.  `found` is False when no lookup worked (unknown)."""

    found: bool = True
    open_number: int | None = None
    done_number: int | None = None  # a MERGED or CLOSED PR for the branch name or HEAD
    done_state: str = ""
    covers_head: bool = False  # that PR's head is HEAD or contains it (or HEAD's tree landed: see below)
    tree_landed: bool = False  # covers_head came from tree equality with origin/<default>, not the PR head
    content_landed: bool = False  # covers_head came from the lane's own paths matching a commit of the merged PR
    review_state: str = ""  # review checkouts: the state of PR <n>
    # a MERGED or CLOSED PR that used this branch name but whose head does not hold HEAD (a reused slug, or new
    # commits after the merge): it is not evidence that this lane's work is done
    stale_number: int | None = None
    # Set only when the relay PR lookup was refused or unreachable and the lane's own git state proved its
    # work is already on origin/<default> (see _local_evidence).  It names which evidence was used.
    local_evidence: str = ""


@dataclass
class Facts:
    """Everything `decide` needs about one lane.  None means "could not be read", which never permits removal."""

    kind: str  # lane | review | protected | managed | other
    seat: str | None
    owner_conflict: str | None = None  # lane.json names this other seat
    prunable: bool = False
    locked: bool = False
    processes: list[tuple[int, str]] | None = None
    git_ops: list[str] = field(default_factory=list)
    keep_marker: bool = False
    dirty: int | None = None
    # dirty paths whose bytes equal origin/<default>'s blob at the same path (published through the GitHub API
    # rather than pushed); they are not in `dirty`, and `_apply` restores exactly these before removing
    published: list[str] = field(default_factory=list)
    ignored_local: list[str] = field(
        default_factory=list
    )  # git-ignored files that are not build output
    unpushed: int | None = None
    merged_default: bool | None = None
    default_branch: str = "main"
    upstream: str | None = None  # the short branch name on origin this lane tracks
    upstream_gone: bool | None = None
    # Whether the lane's branch name or its upstream is a live branch on origin (None when ls-remote failed).
    # An open PR can only exist for a live branch, so local evidence alone never retires such a lane (AFC-696).
    remote_branch_live: bool | None = None
    idle_minutes: float | None = None
    pr: PrView = field(default_factory=PrView)


def decide(f: Facts, *, prune: bool) -> tuple[str, str]:
    """(action, reason).  action is remove, keep or skip.  Pure; the order is the order of the docstring."""
    if f.kind == "protected":
        return "keep", "lane registration withdrawn; existing worktree preserved"
    if f.kind == "managed":
        return "skip", "harness-managed worktree (its app cleans it up)"
    if f.kind not in ("lane", "review"):
        return "skip", "not a lane or review checkout"
    if f.prunable:
        return "keep", "folder is missing (git lists it as prunable)"
    if f.locked:
        return "keep", "locked (git worktree lock)"
    if f.owner_conflict:
        return "keep", f"lane.json names seat {f.owner_conflict}"
    if f.processes is None:
        return "keep", "could not check for processes using it (lsof failed)"
    if f.processes:
        pid, cmd = f.processes[0]
        more = f" and {len(f.processes) - 1} more" if len(f.processes) > 1 else ""
        return "keep", f"in use: process {pid} ({cmd or '?'}){more} has its cwd inside"
    if f.git_ops:
        return "keep", "git operation in progress (" + ", ".join(f.git_ops) + ")"
    if f.keep_marker:
        return "keep", ".janitor-keep marker present"
    if f.dirty is None:
        return "keep", "git status failed"
    if f.dirty:
        return (
            "keep",
            f"{f.dirty} uncommitted or untracked file{'s' if f.dirty != 1 else ''}",
        )
    if f.ignored_local:
        # Every blocking path is named (OPS-1135):  a refusal that shows only the first few
        # leaves the seat guessing which ignored files are safe to delete by hand.
        return "keep", "ignored local state: " + ", ".join(f.ignored_local)
    if not f.pr.found:
        return "keep", "PR lookup failed (relay)"
    if f.kind == "review":
        state = f.pr.review_state
        if prune and state == "OPEN":
            return "keep", "review checkout of an open PR"
        if prune and state not in ("MERGED", "CLOSED"):
            return "keep", f"review checkout; PR state {state or 'unknown'}"
    elif f.pr.open_number is not None:
        return "keep", f"PR #{f.pr.open_number} is open"
    if f.kind != "review" and f.pr.local_evidence and f.remote_branch_live is not False:
        # The relay could not say whether an open PR exists, and a branch live on origin is exactly where one
        # could be.  Local git evidence only retires a lane whose branch is not on origin (never pushed, or
        # deleted on merge), so this path is never more permissive than the relay-up path.
        return "keep", "relay PR lookup failed; branch live on origin may have an open PR"
    # origin/<default> is never deleted or rewound, so HEAD in it is pushed even when its new tip was not
    # fetched here (the live-sha count drops a sha that is not an object here).
    if not (f.pr.covers_head or f.unpushed == 0 or f.merged_default):
        if f.unpushed is None:
            return "keep", "could not count unpushed commits"
        where = "on no remote ref" + (
            " (the deleted upstream's stale local copy does not count)"
            if f.upstream_gone
            else ""
        )
        return "keep", (
            f"{f.unpushed} commit{'s' if f.unpushed != 1 else ''} {where}, and no merged or "
            "closed PR holds HEAD"
        )
    done = []
    if f.kind == "review":
        done.append(f"review checkout, PR {(f.pr.review_state or 'unknown').lower()}")
    else:
        if f.pr.local_evidence:
            done.append("relay PR lookup unavailable; local evidence: " + f.pr.local_evidence)
        if f.pr.done_number is not None:
            done.append(f"PR #{f.pr.done_number} {f.pr.done_state.lower()}")
        if f.upstream_gone:
            done.append(f"upstream {f.upstream} deleted on origin")
        if f.merged_default:
            done.append(f"merged into origin/{f.default_branch}")
    if not done:
        if f.pr.stale_number is not None:
            return "keep", (
                f"not done: PR #{f.pr.stale_number} used this branch name, but its head does not hold HEAD"
            )
        return (
            "keep",
            "not done: no merged or closed PR, not in origin/"
            + f.default_branch
            + ", upstream still on origin",
        )
    if prune:
        if f.idle_minutes is None:
            return "keep", "last activity unknown"
        if f.idle_minutes < RECENT_MINUTES:
            return "keep", f"active in the last {RECENT_MINUTES} minutes"
        only_ancestry = (
            f.kind == "lane"
            and f.pr.done_number is None
            and not f.upstream_gone
            and f.upstream is None
        )
        if only_ancestry and f.idle_minutes < EMPTY_LANE_HOURS * 60:
            return (
                "keep",
                f"no commits of its own and never pushed; kept until idle {EMPTY_LANE_HOURS}h",
            )
    safe = (
        "no PR evidence needed"
        if f.pr.local_evidence
        else f"HEAD's tree is on origin/{f.default_branch} (squash-merged)"
        if f.pr.tree_landed
        else f"every path the lane changed is byte-identical in a commit of PR #{f.pr.done_number}"
        if f.pr.content_landed
        else "HEAD is the PR head"
        if f.pr.covers_head and f.unpushed != 0
        else "HEAD on a remote ref"
    )
    return "remove", "; ".join(done) + "; " + safe


# --------------------------------------------------------------------------- gathering facts


@dataclass
class Row:
    repo: str
    path: str
    kind: str
    seat: str | None
    branch: str | None
    head: str | None
    action: str = "keep"
    reason: str = ""
    pr: int | None = None
    removed: bool = False
    branch_deleted: bool | None = None
    note: str = ""


@dataclass
class _Lane:
    app: L.App
    tree: Path
    rec: D.WorktreeRecord
    kind: str
    seat: str | None
    review_pr: int | None
    facts: Facts | None = None
    receipt_repo: str | None = None
    receipt_rows: list[dict] | None = None
    receipt_head_checked: bool = False


def _say(stream, message: str) -> None:
    lines = message.splitlines() or [""]
    stream.write(f"lane: {lines[0]}\n")
    for line in lines[1:]:
        stream.write(f"{line}\n")


def _lookup_seat(registry: L.Registry, text: str) -> L.Seat | None:
    t = (text or "").strip()
    if not t:
        return None
    seat = registry.seat_by_name(t)
    if seat is None:
        seat = registry.seat_by_suffix(t.lower())
    if seat is None:
        # Role lanes (AFC-620): a BF-<ROLE>/GB-<ROLE> tag or its folder names the synthesized role
        # lane seat (shared canonical lookup), so prune/doctor can scope to its lanes.
        seat = L.role_lane_seat(t, registry)
    return seat


def _norm_seat(token: str | None, registry: L.Registry) -> str | None:
    if not token:
        return None
    try:
        return L.normalize_seat(token, registry).lower()
    except Exception:  # an odd token is simply not a seat
        return token.lower()


def _withdrawn_lane_folders(registry: L.Registry) -> tuple[str, ...]:
    return tuple(
        folder for folder in _WITHDRAWN_LANE_FOLDERS
        if registry.seat_by_suffix(folder) is None
    )


def _classify(
    ctx: K.Ctx, run: Runner, app: L.App, tree: Path, rec: D.WorktreeRecord
) -> _Lane | None:
    """The lane a worktree record is, or None when it is not under the lanes root (or is under ~/Code)."""
    roots, registry = ctx.roots, ctx.registry
    if K._in_tree(ctx, rec.path, roots.code_root) or not K._in_tree(
        ctx, rec.path, roots.lanes_root
    ):
        return None
    cls = L.classify_location(rec.path, roots)
    name = os.path.basename(rec.path.rstrip(os.sep))
    lowered = name.lower()
    legacy_prefix = f"{app.prefix.lower()}-"
    flat_name = lowered.removeprefix(legacy_prefix)
    review = _REVIEW.fullmatch(lowered)
    lane_locations = (
        L.LocationClass.LANE_NESTED,
        L.LocationClass.LANE_FLAT,
        L.LocationClass.LANE_FLAT_LEGACY,
        L.LocationClass.REVIEW,
    )
    if cls in lane_locations and any(
        flat_name.startswith(folder + "-")
        or lowered.startswith(folder + "-")
        or (review is not None and review.group(2) == folder)
        or (rec.branch or "").lower().startswith(folder + "/")
        for folder in _withdrawn_lane_folders(registry)
    ):
        return _Lane(app, tree, rec, "protected", None, None)
    if cls is L.LocationClass.REVIEW:
        m = _REVIEW.match(name)
        pr = int(m.group(1)) if m else None
        seat = _norm_seat(m.group(2), registry) if (m and m.group(2)) else None
        return _Lane(app, tree, rec, "review", seat, pr)
    if cls is L.LocationClass.LANE_NESTED:
        res = L.explain_lane_name(rec.path, registry, roots)
        seat = res.seat.lower() if res.seat else None
        return _Lane(app, tree, rec, "lane", seat, None)
    if cls is L.LocationClass.MANAGED:
        return _Lane(
            app, tree, rec, "managed", L.seat_from_branch(rec.branch, registry), None
        )
    return _Lane(app, tree, rec, "other", None, None)


def _int(res: D.CmdResult) -> int | None:
    try:
        return int(res.out.strip()) if res.ok else None
    except ValueError:
        return None


def _mtime(path: str | os.PathLike[str]) -> float | None:
    try:
        return os.lstat(path).st_mtime
    except OSError:
        return None


def _epoch_iso(text: object) -> float | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        when = _dt.datetime.fromisoformat(
            text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        )
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=_dt.timezone.utc)  # noqa: UP017 (3.9 has no datetime.UTC)
    return when.timestamp()


def _processes_inside(
    ctx: K.Ctx, rows: list[tuple[int, str, str]] | None, path: str
) -> list[tuple[int, str]] | None:
    if rows is None:
        return None
    me = os.getpid()
    out = []
    for pid, comm, cwd in rows:
        if pid != me and K._in_tree(ctx, cwd, path):
            out.append((pid, comm))
    return out


def _manifest_seat(
    manifest: Mapping[str, object] | None, registry: L.Registry
) -> str | None:
    """The seat folder name a lane.json names (its `seat` field, else the folder name of its `tag`), or None."""
    if not manifest:
        return None
    suffix, tag = manifest.get("seat"), manifest.get("tag")
    if isinstance(suffix, str) and suffix.strip():
        return _norm_seat(suffix.strip(), registry)[:40]
    if isinstance(tag, str) and tag.strip():
        seat = registry.seat_by_name(tag.strip())
        return seat.suffix.lower() if seat is not None else tag.strip().lower()[:40]
    return None


def _inspect(
    ctx: K.Ctx,
    run: Runner,
    lane: _Lane,
    *,
    now: float,
    lsof_rows,
    default_branch: str,
    remote_heads: dict[str, str] | None,
) -> Facts:
    """Read every fact about one lane (local git and files only; the PR view is added later)."""
    rec = lane.rec
    f = Facts(kind=lane.kind, seat=lane.seat, default_branch=default_branch)
    if lane.kind not in ("lane", "review"):
        return f
    f.locked = bool(rec.locked)
    if rec.prunable is not None or not os.path.isdir(rec.path):
        f.prunable = True
        return f
    gd_res = run(["git", "rev-parse", "--absolute-git-dir"], cwd=rec.path)
    gitdir = gd_res.out.strip() if gd_res.ok else ""
    manifest: dict | None = None
    if gitdir:
        try:
            with open(os.path.join(gitdir, K.MANIFEST_NAME), encoding="utf-8") as fh:
                data = json.load(fh)
            manifest = data if isinstance(data, dict) else None
        except (OSError, ValueError):
            manifest = None
    if manifest is not None:
        withdrawn = _withdrawn_lane_folders(ctx.registry)
        for key in ("tag", "seat"):
            raw = manifest.get(key)
            if isinstance(raw, str) and raw.strip().lower() in withdrawn:
                f.owner_conflict = raw.strip().lower()
                return f
    owner = _manifest_seat(manifest, ctx.registry)
    if owner is not None:
        if lane.seat is None and lane.kind == "review":
            lane.seat = f.seat = (
                owner  # plain review-pr-<n>: the manifest is the only owner record
            )
        elif lane.seat is not None and owner != lane.seat:
            f.owner_conflict = owner
    f.processes = _processes_inside(ctx, lsof_rows, rec.path)
    f.git_ops = D.git_ops_in_progress(gitdir) if gitdir else ["unreadable git dir"]
    f.keep_marker = os.path.lexists(os.path.join(rec.path, D.KEEP_MARKER))
    st = run(
        ["git", "status", "--porcelain", "--ignored", "--untracked-files=normal"],
        cwd=rec.path,
    )
    f.dirty = _dirty_count(st.out) if st.ok else None
    f.ignored_local = D.split_ignored(st.out, rec.path)[0] if st.ok else []
    if st.ok and f.dirty:
        split = _split_published(run, rec.path, default_branch)
        if split is not None:
            f.dirty, f.published = split
    mb = run(
        [
            "git",
            "merge-base",
            "--is-ancestor",
            "HEAD",
            f"refs/remotes/origin/{default_branch}",
        ],
        cwd=rec.path,
    )
    f.merged_default = (
        True
        if mb.ok
        else (False if (mb.rc == 1 and not mb.timed_out and not mb.error) else None)
    )
    branch = rec.branch if not rec.detached else None
    if branch:
        merge = run(["git", "config", "--get", f"branch.{branch}.merge"], cwd=rec.path)
        remote = run(
            ["git", "config", "--get", f"branch.{branch}.remote"], cwd=rec.path
        )
        up = merge.out.strip() if merge.ok else ""
        rname = remote.out.strip() if remote.ok else "origin"
        if up.startswith("refs/heads/") and rname == "origin":
            f.upstream = up[len("refs/heads/") :]
            if remote_heads is not None:
                f.upstream_gone = f.upstream not in remote_heads
    if remote_heads is not None and (branch or f.upstream):
        f.remote_branch_live = any(n and n in remote_heads for n in (branch, f.upstream))
    # A lane with no branch or upstream name (detached HEAD) leaves remote_branch_live None (unknown): an open
    # PR can still match it by commit OID, so the relay-down fallback must keep it.
    # Unpushed means "on no LIVE origin branch": the shas `git ls-remote --heads origin` reported, never a local
    # remote-tracking ref.  Those can be stale (a branch deleted on origin without a `fetch --prune`, the
    # deleted upstream's or any other; a force-pushed branch), and another remote (a peer lane, a scratch bare
    # repo) never vouches for a push.  This tool never fetches a ref (its one fetch, of a merged PR's head,
    # writes objects only; see _pr_content_landed).  --ignore-missing drops a live sha that was
    # never fetched here, which can only overcount (the safe side).  Without ls-remote nothing vouches (None),
    # and only a PR that holds HEAD can.
    if remote_heads is not None:
        f.unpushed = _int(
            run(
                [
                    "git",
                    "rev-list",
                    "--count",
                    "--ignore-missing",
                    "HEAD",
                    "--not",
                    *sorted(set(remote_heads.values())),
                ],
                cwd=rec.path,
            )
        )
    times = [
        t
        for t in (
            _mtime(os.path.join(gitdir, n)) if gitdir else None
            for n in ("HEAD", "index", "logs/HEAD")
        )
        if t is not None
    ]
    folder = _mtime(rec.path)
    if folder is not None:
        times.append(folder)
    created = _epoch_iso((manifest or {}).get("created_at"))
    if created is not None:
        times.append(created)
    f.idle_minutes = max(0.0, (now - max(times)) / 60.0) if times else None
    return f


def _dirty_count(porcelain: str) -> int:
    """Tracked edits and untracked files in `git status --porcelain --ignored` (the `!!` ignored lines excluded)."""
    return len(
        [ln for ln in porcelain.splitlines() if ln.strip() and not ln.startswith("!! ")]
    )


def _split_published(
    run: Runner, path: str, default_branch: str
) -> tuple[int, list[str]] | None:
    """(unpublished dirty count, published paths) for a lane whose edits went out through the GitHub API.

    A dirty path is published only when HEAD is already in origin/<default> and the path is a plain tracked edit
    (` M`) or an untracked regular file (`??`) whose working-tree bytes hash to the blob at the same path on
    origin/<default>.  Everything else (a staged change, a rename, a deletion, a quoted or odd path, a symlink, a
    missing blob, differing bytes) counts as dirty.  None when git status could not be read."""
    st = run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=path)
    if not st.ok:
        return None
    lines = [ln for ln in st.out.splitlines() if ln.strip()]
    mb = run(
        [
            "git",
            "merge-base",
            "--is-ancestor",
            "HEAD",
            f"refs/remotes/origin/{default_branch}",
        ],
        cwd=path,
    )
    if not mb.ok:
        return len(lines), []
    blocking, published = 0, []
    for ln in lines:
        code, rel = ln[:2], ln[3:]
        full = os.path.join(path, rel)
        if (
            code not in (" M", "??")
            or not _rel_path_ok(rel)
            or " -> " in rel
            or os.path.islink(full)
            or not os.path.isfile(full)
        ):
            blocking += 1
            continue
        mine = run(["git", "hash-object", "--", rel], cwd=path)
        theirs = run(
            [
                "git",
                "rev-parse",
                "--verify",
                "-q",
                f"refs/remotes/origin/{default_branch}:{rel}",
            ],
            cwd=path,
        )
        if (
            mine.ok
            and theirs.ok
            and _SHA.match(mine.out.strip())
            and mine.out.strip() == theirs.out.strip()
        ):
            published.append(rel)
        else:
            blocking += 1
    return blocking, published


def _restore_published(run: Runner, path: str, paths: Sequence[str]) -> str | None:
    """Put each published path back to HEAD's state (checkout for a tracked edit, delete for an untracked file),
    so `git worktree remove` runs without --force.  The error text on the first failure, else None."""
    for rel in paths:
        full = os.path.join(path, rel)
        if run(["git", "checkout", "--", rel], cwd=path).ok:
            continue
        # an untracked file has nothing to check out: remove just that regular file
        try:
            if os.path.islink(full) or not os.path.isfile(full):
                return f"{rel}: not a regular file"
            os.remove(full)
        except OSError as exc:
            return f"{rel}: {exc}"
    return None


def _contains(run: Runner, path: str, oid: str) -> bool:
    """True when the PR head `oid` is a local commit that contains HEAD (no commit of HEAD is outside it)."""
    if not _SHA.match(oid or ""):
        return False
    if not run(
        ["git", "rev-parse", "--verify", "-q", f"{oid}^{{commit}}"], cwd=path
    ).ok:
        return False
    return (
        _int(run(["git", "rev-list", "--count", "HEAD", "--not", oid], cwd=path)) == 0
    )


def _tree_landed(run: Runner, path: str, default_branch: str) -> bool:
    """HEAD's tree is exactly the tree of a commit on origin/<default> — the squash-merge signature.

    A squash merge rewrites the lane's commits into one new commit on the default branch, so neither
    the PR head nor ancestry can ever name HEAD afterwards; the tree is the only thing that survives
    the rewrite.  Equality over the whole tree means no file content is lost by retiring the lane.
    Any failed read answers False: this gate only ever adds evidence, never guesses it."""
    head = run(["git", "rev-parse", "--verify", "-q", "HEAD^{tree}"], cwd=path)
    if not head.ok or not _SHA.match(head.out.strip()):
        return False
    # One call lists every candidate commit with its tree ("commit <sha>" then the tree sha, per
    # commit), so the comparison is done here instead of one git process per commit.
    commits = run(
        [
            "git",
            "rev-list",
            f"--max-count={TREE_LANDED_COMMITS}",
            "--format=%T",
            f"refs/remotes/origin/{default_branch}",
        ],
        cwd=path,
    )
    if not commits.ok:
        return False
    want = head.out.strip()
    for line in commits.out.splitlines():
        if line.strip() == want:
            return True
    return False


def _paths_differing(run: Runner, path: str, oid: str) -> set[str] | None:
    """The paths whose content differs between commit `oid` and HEAD, or None when git could not say."""
    res = run(["git", "diff", "--name-only", "-z", "--no-renames", oid, "HEAD"], cwd=path)
    if not res.ok:
        return None
    return {p for p in res.out.split("\x00") if p}


def _pr_content_landed(
    run: Runner, path: str, default_branch: str, number: int, head_oid: str
) -> bool:
    """Every path the lane changed since its merge base with origin/<default> is byte-identical in a commit of
    merged PR `number` (its head `head_oid` or one of the PR's own commits behind it, at most PR_CONTENT_COMMITS).

    This is the publish-through-the-API case:  the lane's commits never reach GitHub (the API makes new ones),
    the PR may be revised there afterwards, and the squash merge lands on a moved origin/<default>, so neither
    ancestry nor whole-tree equality can see it.  The PR head is fetched from refs/pull/<n>/head into the object
    store only when it is not already here; no ref and no FETCH_HEAD is written.  A lane with no change of its
    own, or any failed read, answers False:  this gate only ever adds evidence, never guesses it."""
    # The same bound the fetch allowlist holds (refs/pull/<1-9 digits>/head), so no refusal is ever raised here.
    if not _SHA.match(head_oid or "") or not _PULL_HEAD.match(f"refs/pull/{number}/head"):
        return False
    have = ["git", "rev-parse", "--verify", "-q", f"{head_oid}^{{commit}}"]
    if not run(have, cwd=path).ok:
        run(
            [
                "git",
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                "--no-recurse-submodules",
                "--quiet",
                "origin",
                f"refs/pull/{number}/head",
            ],
            cwd=path,
        )
        if not run(have, cwd=path).ok:
            return False
    base_ref = f"refs/remotes/origin/{default_branch}"
    mb = run(["git", "merge-base", "HEAD", base_ref], cwd=path)
    base = mb.out.strip() if mb.ok else ""
    if not _SHA.match(base):
        return False
    mine = _paths_differing(run, path, base)
    if not mine:
        return False
    cands = run(
        ["git", "rev-list", f"--max-count={PR_CONTENT_COMMITS}", head_oid, "--not", base_ref],
        cwd=path,
    )
    if not cands.ok:
        return False
    for oid in cands.out.split():
        if not _SHA.match(oid):
            return False
        differ = _paths_differing(run, path, oid)
        if differ is None:
            return False
        if not (mine & differ):
            return True
    return False


def _local_evidence(run: Runner, path: str, default_branch: str) -> str | None:
    """Proof, from the lane's own git state alone, that retiring it loses no work; None when there is none.

    Used only when the relay PR lookup is refused or unreachable (AFC-696), so retire no longer depends on the
    relay for a lane with nothing left to lose.  Three signs, each answering None on any failed read (fail
    closed):  the lane has no net change against its merge base with origin/<default> (zero work);  every path
    it changed is byte-identical at origin/<default>'s tip (the work landed, however it was merged);  or
    HEAD's tree is the tree of a recent origin/<default> commit (a squash merge).  Nothing here asks GitHub, so
    it never knows about an open PR, so `decide` refuses this evidence while the lane's branch or upstream is live on
    origin, which is where an open PR could exist (an open PR is a policy guard, not only a data guard).
    Compared against the local refs/remotes/origin/<default>, which this tool never fetches; a stale ref can
    only hide landed work (keep), never invent it."""
    base_ref = f"refs/remotes/origin/{default_branch}"
    mb = run(["git", "merge-base", "HEAD", base_ref], cwd=path)
    base = mb.out.strip() if mb.ok else ""
    if not _SHA.match(base):
        return None
    mine = _paths_differing(run, path, base)
    if mine is None:
        return None
    if not mine:
        return f"no change of its own against origin/{default_branch} (zero diff)"
    tip = run(["git", "rev-parse", "--verify", "-q", f"{base_ref}^{{commit}}"], cwd=path)
    tip_oid = tip.out.strip() if tip.ok else ""
    if _SHA.match(tip_oid):
        differ = _paths_differing(run, path, tip_oid)
        if differ is not None and not (mine & differ):
            return (
                f"all {len(mine)} path{'s' if len(mine) != 1 else ''} the lane changed are "
                f"byte-identical on origin/{default_branch}"
            )
    if _tree_landed(run, path, default_branch):
        return f"HEAD's tree is on origin/{default_branch} (squash-merged)"
    return None


def _pr_view(
    run: Runner,
    lane: _Lane,
    prs: list[dict] | None,
    fallback: Callable[[str], list[dict] | None],
    truncated: bool,
    default_branch: str = "main",
) -> PrView:
    rec = lane.rec
    head = rec.head or ""
    if lane.kind == "review":
        if prs is None:
            return PrView(found=False)
        hit = [p for p in prs if p.get("number") == lane.review_pr]
        if not hit:
            # not in the bulk list (an old PR in a big repo): no way to ask by number on this allowlist
            return PrView(found=True, review_state="UNKNOWN")
        p = hit[0]
        state = str(p.get("state") or "")
        covers = (p.get("headRefOid") == head) or _contains(
            run, rec.path, str(p.get("headRefOid") or "")
        )
        return PrView(
            found=True,
            review_state=state,
            covers_head=covers,
            done_number=lane.review_pr if state in ("MERGED", "CLOSED") else None,
            done_state=state,
        )
    names = [
        n
        for n in (
            (rec.branch if not rec.detached else None),
            lane.facts.upstream if lane.facts else None,
        )
        if n
    ]
    names = list(dict.fromkeys(names))

    def matches(pool: list[dict]) -> list[dict]:
        return [
            p
            for p in pool
            if p.get("headRefName") in names or (head and p.get("headRefOid") == head)
        ]

    cands: list[dict] = matches(prs) if prs is not None else []
    if not cands and (prs is None or truncated):
        found_any = prs is not None
        for n in names:
            more = fallback(n)
            if more is None:
                continue
            found_any = True
            cands.extend(matches(more))
        if not found_any:
            # The relay refused or was unreachable.  A lane (not a review checkout) whose own git state proves
            # nothing is left to lose may still go; anything else keeps failing closed.
            if lane.kind == "lane":
                ev = _local_evidence(run, rec.path, default_branch)
                if ev:
                    return PrView(found=True, covers_head=True, local_evidence=ev)
            return PrView(found=False)
    view = PrView(found=True)
    opens = [p for p in cands if p.get("state") == "OPEN"]
    if opens:
        view.open_number = max(int(p.get("number") or 0) for p in opens)
        return view
    done = [p for p in cands if p.get("state") in ("MERGED", "CLOSED")]
    if not done:
        return view
    # Only a PR whose head IS HEAD or contains it says this lane's work is done.  A PR that merely used the same
    # branch name (a reused slug, or commits added after the merge) is no evidence, so a lane opened under an old
    # name keeps the 24-hour hold for an unused lane.  Containment counts only when the lane has commits of its
    # own (HEAD not in origin/<default>): an old PR whose head sits on top of today's origin/<default> contains
    # every fresh lane's HEAD and holds none of its work.
    covering = [p for p in done if head and p.get("headRefOid") == head]
    own_work = lane.facts is not None and lane.facts.merged_default is False
    if not covering and own_work:
        covering = [
            p for p in done if _contains(run, rec.path, str(p.get("headRefOid") or ""))
        ]
    if not covering:
        # A squash merge rewrites the commits, so no PR head can hold HEAD afterwards; the tree can.
        # When a MERGED PR used this branch name and HEAD's tree is the tree of a commit already on
        # origin/<default>, the lane's content landed even though its commits did not (AFC-647).
        merged = [p for p in done if p.get("state") == "MERGED"]
        if merged and own_work and _tree_landed(run, rec.path, default_branch):
            pick = max(merged, key=lambda p: int(p.get("number") or 0))
            view.done_number = int(pick.get("number") or 0) or None
            view.done_state = "MERGED"
            view.covers_head = True
            view.tree_landed = True
            return view
        # The tree check fails when origin/<default> moved between the lane's last merge of it and the
        # squash merge, or when the PR was revised after the lane's last commit (published through the
        # GitHub API, which makes new commits, then fixed on GitHub).  The lane's own changes still sit,
        # byte for byte, in a commit of that merged PR: that commit is on GitHub for good.
        if merged and own_work:
            newest = sorted(merged, key=lambda p: int(p.get("number") or 0), reverse=True)
            for pick in newest[:PR_CONTENT_PRS]:
                number = int(pick.get("number") or 0)
                if number and _pr_content_landed(
                    run, rec.path, default_branch, number, str(pick.get("headRefOid") or "")
                ):
                    view.done_number = number
                    view.done_state = "MERGED"
                    view.covers_head = True
                    view.content_landed = True
                    return view
        view.stale_number = max(int(p.get("number") or 0) for p in done) or None
        return view
    pick = max(
        covering, key=lambda p: (p.get("state") == "MERGED", int(p.get("number") or 0))
    )
    view.done_number = int(pick.get("number") or 0) or None
    view.done_state = str(pick.get("state") or "")
    view.covers_head = True
    return view


def _relay_row(row: object) -> dict | None:
    """One gr_wf_pr_list_page row in the shape the rest of this module reads, or None when malformed.

    The relay page carries state open|closed plus merged_at; the gh vocabulary this module was
    written against keeps MERGED distinct from CLOSED, so a closed row with a merged_at is MERGED."""
    if not isinstance(row, dict):
        return None
    number, state = row.get("number"), row.get("state")
    head_ref, head_sha = row.get("head_ref"), row.get("head_sha")
    merged_at = row.get("merged_at")
    if (
        type(number) is not int
        or number < 1
        or state not in ("open", "closed")
        or not isinstance(head_ref, str)
        or not head_ref
        or not isinstance(head_sha, str)
        or not _SHA.match(head_sha)
        or (merged_at is not None and not isinstance(merged_at, str))
    ):
        return None
    return {
        "number": number,
        "state": "OPEN" if state == "open" else ("MERGED" if merged_at else "CLOSED"),
        "headRefName": head_ref,
        "headRefOid": head_sha,
        "baseRefName": row.get("base_ref"),
        "baseRefOid": row.get("base_sha"),
        "mergedAt": merged_at,
        "closedAt": None,
    }


def _relay_page(
    run: Runner, repo: str, tree: Path, query: dict
) -> tuple[list[dict], bool | None] | None:
    """One page of relay PR rows (mapped), or None when the call or its answer failed."""
    res = run(
        [
            "simple-git",
            "call",
            "gr_wf_pr_list_page",
            "--args-json",
            json.dumps(query, separators=(",", ":"), sort_keys=True),
            "--json",
        ],
        cwd=tree,
    )
    if not res.ok:
        return None
    try:
        data = json.loads(res.out or "{}")
    except ValueError:
        return None
    structured = data.get("structured") if isinstance(data, dict) else None
    if not isinstance(structured, dict) or not isinstance(structured.get("pulls"), list):
        return None
    rows = []
    for row in structured["pulls"]:
        mapped = _relay_row(row)
        if mapped is None:
            return None
        rows.append(mapped)
    more = structured.get("has_more")
    return rows, more if type(more) is bool else None


def _bulk_prs(run: Runner, repo: str, tree: Path) -> tuple[list[dict] | None, bool, bool]:
    """Every PR the relay page verb returns (state all), paged to the old bulk bound."""
    pulls: list[dict] = []
    for page in range(1, RELAY_MAX_PAGES + 1):
        got = _relay_page(
            run, repo, tree, {"repo": repo, "state": "all", "per_page": RELAY_PAGE, "page": page}
        )
        if got is None:
            return None, False, False
        rows, has_more = got
        pulls.extend(rows)
        if not has_more:
            return pulls, False, has_more is False
    return pulls, True, False


def _head_prs(run: Runner, repo: str, tree: Path, name: str) -> tuple[list[dict], bool | None] | None:
    if not K.valid_ref_name(name):
        return None
    return _relay_page(
        run, repo, tree, {"repo": repo, "state": "all", "head": name, "per_page": RELAY_HEAD_PAGE}
    )


def _default_branch(run: Runner, tree: Path) -> str:
    res = run(
        ["git", "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD"], cwd=tree
    )
    out = res.out.strip()
    if res.ok and out.startswith("origin/") and K.valid_ref_name(out[len("origin/") :]):
        return out[len("origin/") :]
    return "main"


def _relay_heads(run: Runner, repo: str, tree: Path) -> dict[str, str] | None:
    """{branch: sha} of every live branch through the relay (gr_wf_branches), or None unless the list is
    provably complete: a failed page, a malformed row, or more branches than the page bound is no answer."""
    heads: dict[str, str] = {}
    # One absolute budget for the whole walk, not a fresh relay cap per page.
    deadline = time.monotonic() + RELAY_BRANCH_BUDGET
    for page in range(1, RELAY_BRANCH_PAGES + 1):
        if time.monotonic() >= deadline:
            return None
        res = run(
            [
                "simple-git",
                "call",
                "gr_wf_branches",
                "--args-json",
                json.dumps({"repo": repo, "per_page": RELAY_PAGE, "page": page}, separators=(",", ":"), sort_keys=True),
                "--json",
            ],
            cwd=tree,
        )
        if not res.ok:
            return None
        try:
            data = json.loads(res.out or "{}")
        except ValueError:
            return None
        st = data.get("structured") if isinstance(data, dict) else None
        if not isinstance(st, dict) or not isinstance(st.get("branches"), list):
            return None
        for row in st["branches"]:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("name"), str)
                or not row["name"]
                or not isinstance(row.get("sha"), str)
                or not _SHA.match(row["sha"])
            ):
                return None
            heads[row["name"]] = row["sha"]
        more = st.get("has_more")
        if more is False:
            return heads
        if more is not True:
            return None  # a missing or malformed has_more is no proof the list is complete
    return None


def _remote_heads(run: Runner, tree: Path, repo: str | None = None) -> dict[str, str] | None:
    """{branch: sha} of every branch that exists on origin right now, or None when no live read worked.
    The relay first (https, the seat's own bearer, no ssh key needed); `git ls-remote` only as the fallback."""
    if repo:
        got = _relay_heads(run, repo, tree)
        if got is not None:
            return got
    res = run(["git", "ls-remote", "--heads", "origin"], cwd=tree)
    if not res.ok:
        return None
    heads: dict[str, str] = {}
    for line in res.out.splitlines():
        parts = line.split()
        if (
            len(parts) == 2
            and parts[1].startswith("refs/heads/")
            and _SHA.match(parts[0])
        ):
            heads[parts[1][len("refs/heads/") :]] = parts[0]
    return heads


def _owner_repo(run: Runner, app: L.App, tree: Path) -> tuple[str | None, bool]:
    res = run(["git", "config", "--get", "remote.origin.url"], cwd=tree)
    found = D.parse_owner_repo(res.out.strip()) if res.ok else None
    known = app.owner_repo or None
    # GitHub ignores case in owner and repo names, but the relay's seat policy matches them
    # exactly, and the server's origin reads github.com/simple-with-us/...  So when the remote
    # names the registry's repo, use the registry's spelling;  a remote naming another repo
    # (a fork) keeps its own.
    if found and known and found.casefold() == known.casefold():
        return known, True
    return found or known, False


def _lane_apps(ctx: K.Ctx, repo_filter: str | None) -> list[L.App]:
    if repo_filter:
        app = K.resolve_app(ctx.registry, repo_filter)
        K._require_lane_app(app)
        return [app]
    out = []
    for app in ctx.registry.apps:
        if (
            app.registered
            and app.integration_dir_name
            and (Path(ctx.roots.code_root) / app.integration_dir_name).is_dir()
        ):
            out.append(app)
    return out


# --------------------------------------------------------------------------- the run


@dataclass
class _Plan:
    rows: list[Row]
    lanes: list[_Lane]
    errors: list[str]
    others: int
    notes: list[str]


def _gather(
    ctx: K.Ctx,
    *,
    apps: list[L.App],
    seats: set | None,
    now: float,
    prune: bool,
    only_path: str | None = None,
) -> tuple[_Plan, Runner]:
    run = Runner(
        ctx.env, write_root=ctx.roots.lanes_root, fold=ctx.fold(), exec_fn=ctx.exec_fn
    )
    errors: list[str] = []
    notes: list[str] = []
    lsof = run(["lsof", "-d", "cwd", "-Fpcn"])
    # lsof exits 1 when some process could not be read but still prints the rest; only no output at all is a failure.
    lsof_rows = (
        D.parse_lsof(lsof.out)
        if (lsof.ok or (lsof.rc == 1 and lsof.out.strip()))
        else None
    )
    if lsof_rows is None:
        errors.append(
            f"lsof failed ({K._why(lsof)}); nothing is removed while it cannot be checked"
        )
    rows: list[Row] = []
    lanes_out: list[_Lane] = []
    others = 0
    for app in apps:
        tree = Path(
            os.path.realpath(Path(ctx.roots.code_root) / app.integration_dir_name)
        )
        try:
            recs = K._worktrees(run, tree)
        except K.ToolFailure as exc:
            errors.append(f"{app.lane_dir}: {exc}")
            continue
        lanes: list[_Lane] = []
        for rec in recs[1:]:
            if only_path is not None and ctx.key(rec.path) != ctx.key(only_path):
                continue
            lane = _classify(ctx, run, app, tree, rec)
            if lane is None:
                continue
            if seats is not None and (lane.kind == "review" and lane.seat is None):
                pass  # the manifest may name the seat; decided after inspection
            elif seats is not None and (lane.seat or "") not in seats:
                others += 1
                continue
            lanes.append(lane)
        if not lanes:
            continue
        default = _default_branch(run, tree)
        repo, origin_matches = _owner_repo(run, app, tree)
        heads = _remote_heads(run, tree, repo)
        if heads is None:
            errors.append(
                f"{app.lane_dir}: neither the relay branch list nor git ls-remote --heads origin answered; no live origin branch can vouch "
                "for a push or a deleted upstream, so only a lane whose HEAD a merged or closed PR "
                "holds can be removed"
            )
        prs, truncated, complete = _bulk_prs(run, repo, tree) if repo else (None, False, False)
        if prs is None:
            errors.append(
                f"{app.lane_dir}: relay PR list failed for {repo or 'an unknown GitHub repo'}"
            )

        def work(
            ln: _Lane,
            default: str = default,
            heads: dict[str, str] | None = heads,
            prs: list[dict] | None = prs,
            repo: str | None = repo,
            tree: Path = tree,
            truncated: bool = truncated,
            complete: bool = complete,
            origin_matches: bool = origin_matches,
        ) -> _Lane:
            ln.facts = _inspect(
                ctx,
                run,
                ln,
                now=now,
                lsof_rows=lsof_rows,
                default_branch=default,
                remote_heads=heads,
            )
            if ln.kind in ("lane", "review") and not ln.facts.prunable:
                if ln.kind == "lane" and origin_matches and default == "main":
                    ln.receipt_repo = repo
                    if complete:
                        ln.receipt_rows = prs

                def fallback(name: str) -> list[dict] | None:
                    page = _head_prs(run, repo, tree, name) if repo else None
                    if name == ln.rec.branch and ln.receipt_repo:
                        ln.receipt_head_checked = True
                        if (
                            ln.facts.upstream in (None, name)
                            and page is not None
                            and page[1] is False
                            and all(row["headRefName"] == name for row in page[0])
                        ):
                            ln.receipt_rows = page[0]
                    return page[0] if page is not None else None

                ln.facts.pr = _pr_view(run, ln, prs, fallback, truncated, default)
            return ln

        with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
            done = list(pool.map(work, lanes))
        for ln in done:
            if (
                seats is not None
                and ln.kind == "review"
                and (ln.seat or "") not in seats
            ):
                others += 1
                continue
            action, reason = (
                decide(ln.facts, prune=prune) if ln.facts else ("keep", "no facts")
            )
            pr = (
                ln.facts.pr.open_number or ln.facts.pr.done_number if ln.facts else None
            )
            rows.append(
                Row(
                    app.lane_dir,
                    ln.rec.path,
                    ln.kind,
                    ln.seat,
                    ln.rec.branch,
                    ln.rec.head,
                    action,
                    reason,
                    pr,
                )
            )
            lanes_out.append(ln)
    return _Plan(rows, lanes_out, errors, others, notes), run


def _merge_receipt(
    run: Runner, lane: _Lane, branch: str, head: str, pulls: list[dict]
) -> dict | None:
    """Bind the kept branch to one merged PR from the existing authorized lookup."""
    numbers = {row["number"] for row in pulls}
    names = {branch, lane.facts.upstream}
    if len(numbers) != len(pulls) or any(
        row["state"] == "OPEN" and (row["headRefName"] in names or row["headRefOid"] == head)
        for row in pulls
    ):
        return None
    candidates = [
        row
        for row in pulls
        if row["state"] == "MERGED" and row["headRefName"] == branch and row["baseRefName"] == "main"
    ]
    exact = [row for row in candidates if row["headRefOid"] == head]
    if exact:
        candidates = exact
    else:
        # A GitHub API publication may have a different commit ID. Compare only
        # existing local objects, without adding a fetch or accepting a path match.
        if not candidates or len(candidates) > PR_CONTENT_PRS:
            return None

        def tree(sha: str) -> str:
            result = run(
                ["git", "rev-parse", "--verify", "-q", f"{sha}^{{tree}}"], cwd=lane.tree, local_git=True
            )
            oid = result.out.strip()
            return oid if result.ok and _SHA.fullmatch(oid) else ""

        local_tree = tree(head)
        if not local_tree:
            return None
        candidates = [row for row in candidates if tree(row["headRefOid"]) == local_tree]
    if len(candidates) != 1:
        return None
    pick = candidates[0]
    if any(row["state"] == "OPEN" and row["headRefOid"] == pick["headRefOid"] for row in pulls):
        return None
    base = pick["baseRefOid"]
    merged = pick["mergedAt"]
    if not isinstance(base, str) or not _SHA.fullmatch(base) or not int(base, 16):
        return None
    if not isinstance(merged, str) or not _MERGED_AT.fullmatch(merged):
        return None
    try:
        _dt.datetime.fromisoformat(merged[:-1] + "+00:00" if merged.endswith("Z") else merged)
    except ValueError:
        return None
    return {
        "repo": lane.app.integration_dir_name,
        "branch": branch,
        "local_head": head,
        "pr": pick["number"],
        "head_sha": pick["headRefOid"],
        "base_sha": base,
        "base_ref": "main",
        "merged_at": merged,
    }


def _record_merge_receipt(ctx: K.Ctx, run: Runner, lane: _Lane) -> bool:
    """Best-effort handoff for a branch retained by Git after removing its worktree."""
    branch, head = lane.rec.branch, lane.rec.head
    if (
        not lane.receipt_repo
        or not lane.facts
        or lane.facts.pr.open_number is not None
        or not branch
        or not K.valid_ref_name(branch)
        or not head
        or not _SHA.fullmatch(head)
    ):
        return False
    if lane.receipt_rows is None and (
        lane.receipt_head_checked or lane.facts.upstream not in (None, branch)
    ):
        return False
    try:
        with contextlib.ExitStack() as opened:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            directory = os.open(ctx.roots.home, flags)
            opened.callback(os.close, directory)
            for name in (".local", "state", "hoghunter", "commit-audit", "merges"):
                directory = os.open(name, flags, dir_fd=directory)
                opened.callback(os.close, directory)
            info = os.fstat(directory)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                return False
            pulls = lane.receipt_rows
            if pulls is None:
                page = _head_prs(run, lane.receipt_repo, lane.tree, branch)
                if page is None or page[1] is not False or any(
                    row["headRefName"] != branch for row in page[0]
                ):
                    return False
                pulls = page[0]
            receipt = _merge_receipt(run, lane, branch, head, pulls)
            if receipt is None:
                return False
            current = run(
                ["git", "rev-parse", "--verify", "-q", f"refs/heads/{branch}^{{commit}}"],
                cwd=lane.tree,
                local_git=True,
            )
            if not current.ok or current.out.strip() != head:
                return False
            key = hashlib.sha256(f"{receipt['repo']}\0{branch}\0{head}".encode()).hexdigest()
            temp = f".merge-{secrets.token_hex(16)}"
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    os.fchmod(handle.fileno(), 0o600)
                    json.dump(receipt, handle, sort_keys=True)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp, key + ".json", src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temp, dir_fd=directory)
            return True
    except (OSError, ValueError):
        return False


def _apply(ctx: K.Ctx, run: Runner, plan: _Plan, seats: set | None) -> None:
    by_tree: dict[str, list[tuple[Row, _Lane]]] = {}
    for row, ln in zip(plan.rows, plan.lanes):
        if row.action == "remove":
            by_tree.setdefault(str(ln.tree), []).append((row, ln))
    links = L.external_links(ctx.roots)
    dangling = [lk for lk in links if lk.status == "dangling"]
    for tree_s, items in by_tree.items():
        tree, app = Path(tree_s), items[0][1].app
        kept_branches = []
        with K._repo_lock(ctx, run, tree):
            for row, ln in items:
                st = run(
                    [
                        "git",
                        "status",
                        "--porcelain",
                        "--ignored",
                        "--untracked-files=normal",
                    ],
                    cwd=ln.rec.path,
                )
                split = (
                    _split_published(run, ln.rec.path, ln.facts.default_branch)
                    if st.ok and _dirty_count(st.out)
                    else (0, [])
                )
                if (
                    not st.ok
                    or split is None
                    or split[0]
                    or D.split_ignored(st.out, ln.rec.path)[0]
                ):
                    row.action, row.reason = (
                        "keep",
                        "changed since it was inspected (git status)",
                    )
                    continue
                if split[1]:
                    err = _restore_published(run, ln.rec.path, split[1])
                    st2 = run(
                        [
                            "git",
                            "status",
                            "--porcelain",
                            "--ignored",
                            "--untracked-files=normal",
                        ],
                        cwd=ln.rec.path,
                    )
                    if err or not st2.ok or _dirty_count(st2.out):
                        row.action, row.reason = (
                            "keep",
                            "could not restore published files"
                            + (f" ({err})" if err else ""),
                        )
                        continue
                    row.note = (
                        f"restored {len(split[1])} file"
                        f"{'s' if len(split[1]) != 1 else ''} identical to origin/{ln.facts.default_branch}"
                    )
                res = run(["git", "worktree", "remove", ln.rec.path], cwd=tree)
                if not res.ok:
                    row.action, row.reason = (
                        "error",
                        "git worktree remove failed: " + K._why(res),
                    )
                    plan.errors.append(f"{row.path}: {row.reason}")
                    continue
                row.removed = True
                if ln.rec.branch and not ln.rec.detached:
                    bd = run(["git", "branch", "-d", ln.rec.branch], cwd=tree)
                    row.branch_deleted = bd.ok
                    if not bd.ok:
                        row.note = (
                            "branch kept: git branch -d refused (" + K._why(bd) + ")"
                        )
                        kept_branches.append((row, ln))
            _maybe_prune(ctx, run, app, tree, seats, dangling, plan)
        for row, ln in kept_branches:
            if _record_merge_receipt(ctx, run, ln):
                row.note += ".  Recorded merged PR receipt for Hog Hunter"


def _maybe_prune(
    ctx: K.Ctx,
    run: Runner,
    app: L.App,
    tree: Path,
    seats: set | None,
    dangling,
    plan: _Plan,
) -> None:
    """`git worktree prune` only for stale entries that are lanes of the chosen seat, and never while a lanes
    symlink is dangling (the external disk is not mounted)."""
    try:
        recs = K._worktrees(run, tree)
    except K.ToolFailure as exc:
        plan.errors.append(str(exc))
        return
    stale = [r for r in recs[1:] if r.prunable is not None]
    if not stale:
        return
    if dangling:
        plan.notes.append(
            f"PRUNE-SKIPPED in {tree.name}: {dangling[0].path} is a dangling symlink (is the external "
            "disk mounted?); git worktree prune would drop the entries of every lane on it"
        )
        return
    for r in stale:
        lane = _classify(ctx, run, app, tree, r)
        if (
            lane is None
            or lane.kind != "lane"
            or (seats is not None and (lane.seat or "") not in seats)
        ):
            plan.notes.append(
                f"PRUNE-SKIPPED in {tree.name}: stale entry {r.path} is not a lane of the chosen seat"
            )
            return
    res = run(["git", "worktree", "prune"], cwd=tree)
    if res.ok:
        plan.notes.append(
            f"git worktree prune in {tree.name}: {len(stale)} stale entr{'y' if len(stale) == 1 else 'ies'}"
        )
    else:
        plan.errors.append(f"git worktree prune failed in {tree}: {K._why(res)}")


def _render(ctx: K.Ctx, plan: _Plan, *, apply: bool, title: str) -> str:
    lines = [title, ""]
    head = ("DECISION", "REPO", "LANE", "BRANCH", "REASON")
    table = []
    for r in sorted(
        plan.rows, key=lambda r: (r.action != "remove", r.repo.lower(), r.path)
    ):
        action = r.action
        if apply and r.action == "remove":
            action = "removed" if r.removed else "remove"
        reason = r.reason + (f"  [{r.note}]" if r.note else "")
        table.append(
            (action, r.repo, os.path.basename(r.path), r.branch or "(detached)", reason)
        )
    widths = [
        max(len(head[i]), *(len(t[i]) for t in table)) if table else len(head[i])
        for i in range(4)
    ]
    fmt = "  ".join("{:<%d}" % w for w in widths) + "  {}"
    lines.append(fmt.format(*head))
    for t in table:
        lines.append(fmt.format(*t))
    counts: dict[str, int] = {}
    for r in plan.rows:
        counts[r.action] = counts.get(r.action, 0) + 1
    removed = sum(1 for r in plan.rows if r.removed)
    lines.append("")
    summary = (
        f"{len(plan.rows)} lane(s): {counts.get('remove', 0)} removable, {counts.get('keep', 0)} kept, "
        f"{counts.get('skip', 0)} skipped"
    )
    if apply:
        summary += f"; {removed} removed, {counts.get('error', 0)} failed"
    else:
        summary += (
            ".  Dry run: nothing changed; add --apply to remove the removable ones"
        )
    if plan.others:
        summary += f"; {plan.others} lane(s) of other seats not considered"
    lines.append(summary)
    for n in plan.notes:
        lines.append("note: " + n)
    for e in plan.errors:
        lines.append("error: " + e)
    return "\n".join(lines) + "\n"


def _json(plan: _Plan, *, apply: bool, seats: set | None, command: str) -> str:
    body = {
        "schema": 1,
        "command": command,
        "apply": apply,
        "seats": sorted(seats) if seats is not None else "all",
        "lanes": [asdict(r) for r in plan.rows],
        "others_not_considered": plan.others,
        "summary": {
            a: sum(1 for r in plan.rows if r.action == a)
            for a in ("remove", "keep", "skip", "error")
        },
        "removed": sum(1 for r in plan.rows if r.removed),
        "notes": plan.notes,
        "errors": plan.errors,
    }
    return json.dumps(body, indent=2) + "\n"


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        self.exit(K.EXIT_USAGE, f"{self.prog}: error: {message}\n")


def _parser(command: str) -> _Parser:
    if command == "retire":
        p = _Parser(
            prog="lane retire",
            description="Remove one lane of your seat once its work is safe on GitHub.  "
            "Run it from outside the lane.  Exit 0 removed (or would be, with --dry-run), 64 refused or kept, "
            "69 git, relay or lsof failed.",
        )
        p.add_argument(
            "target", help="the lane path, or its slug (the part after <seat>-)"
        )
        p.add_argument(
            "--repo", metavar="APP", help="the repo when a slug alone is ambiguous"
        )
        p.add_argument(
            "--dry-run",
            action="store_true",
            help="say what would happen; change nothing",
        )
        p.add_argument("--json", action="store_true", help="print the decision as JSON")
        return p
    p = _Parser(
        prog="lane prune",
        description="List a seat's lanes with a decision and a reason for each; remove the "
        "removable ones with --apply.  Exit 0 ok, 64 usage or refusal, 69 git, relay or lsof failed.",
    )
    p.add_argument(
        "--seat", metavar="NAME", help="seat tag or folder name (default: AGENT_SEAT)"
    )
    p.add_argument(
        "--all-seats",
        action="store_true",
        help="allow a --seat other than yours; alone, every seat",
    )
    p.add_argument(
        "--repo", metavar="APP", help="only this repo (name, folder, prefix or acronym)"
    )
    p.add_argument(
        "--apply",
        action="store_true",
        help="remove the removable lanes (the default is a dry run)",
    )
    p.add_argument("--json", action="store_true", help="print the table as JSON")
    return p


def _find_by_slug(
    ctx: K.Ctx, run: Runner, seat: L.Seat, slug: str, repo: str | None
) -> tuple[L.App, str]:
    try:
        L.validate_slug(slug)
    except L.LayoutError as exc:
        raise K.Refusal(str(exc))
    hits: list[tuple[L.App, str]] = []
    suffixes = {seat.suffix.lower()}
    suffixes.update(
        alias for alias in L.seat_alias_map(ctx.registry)
        if L.normalize_seat(alias, ctx.registry) == seat.suffix.lower()
    )
    for app in _lane_apps(ctx, repo):
        try:
            path = L.expected_lane_path(app, seat.suffix, slug, ctx.roots, ctx.registry)
        except L.LayoutError:
            continue
        for suffix in sorted(suffixes):
            # Preserve the spelling for lookup; expected_lane_path canonicalizes new lanes.
            name = (
                L.lane_dir_name(app.prefix, suffix, slug)
                if ctx.roots.layout_mode == L.LAYOUT_FLAT
                else L.nested_dir_name(suffix, slug)
            )
            candidate = path.parent / name
            if os.path.lexists(candidate):
                hits.append((app, str(candidate)))
    if not hits:
        raise K.Refusal(
            f"no lane {seat.suffix}-{slug} of seat {seat.name} under {ctx.roots.lanes_root}"
            + (f"/{repo}" if repo else "")
            + ".  Give its path, or check the slug and --repo."
        )
    if len(hits) > 1:
        raise K.Refusal(
            f"slug {slug!r} matches more than one lane; pass --repo or the path:\n"
            + "\n".join(f"  {p}" for _, p in hits)
        )
    return hits[0]


def _find_by_path(ctx: K.Ctx, target: str) -> tuple[L.App, str]:
    path = L.resolve_path(target, ctx.roots)
    root = L.lane_root(path, ctx.roots)
    if root is None or not K._in_tree(ctx, str(root), ctx.roots.lanes_root):
        raise K.Refusal(
            f"{target} is not a lane under {ctx.roots.lanes_root}; lane retire removes nothing else."
        )
    if ctx.key(str(root)) != ctx.key(path):
        raise K.Refusal(
            f"{target} is inside the lane {root}; give the lane folder itself."
        )
    folder = root.parent.name
    app = ctx.registry.app_by_lane_dir(folder, case_insensitive=True)
    if app is None:
        # a lane in an old prefix folder (lanes/fleet/claude-x)
        app = ctx.registry.app_by_prefix(folder.lower())
    if app is None or not app.integration_dir_name:
        raise K.Refusal(f"cannot tell which registered repo {root} belongs to.")
    return app, str(root)


def _retire(ctx: K.Ctx, args: argparse.Namespace, now: float) -> int:
    seat = K.resolve_seat(ctx.env, ctx.registry)
    run = Runner(
        ctx.env, write_root=ctx.roots.lanes_root, fold=ctx.fold(), exec_fn=ctx.exec_fn
    )
    t = args.target.strip()
    if "/" in t or t.startswith((".", "~")):
        app, path = _find_by_path(ctx, t)
        if args.repo:
            want = K.resolve_app(ctx.registry, args.repo)
            if want.name != app.name:
                raise K.Refusal(f"{path} belongs to {app.name}, not {want.name}.")
    else:
        app, path = _find_by_slug(ctx, run, seat, t, args.repo)
    K._require_lane_app(app)
    seats = {seat.suffix.lower()}
    plan, run = _gather(
        ctx, apps=[app], seats=None, now=now, prune=False, only_path=path
    )
    if not plan.rows:
        raise K.Refusal(
            f"{path} is not a worktree that git lists in {Path(ctx.roots.code_root) / app.integration_dir_name}; "
            "lane retire removes only registered lanes."
        )
    row = plan.rows[0]
    if (row.seat or "") not in seats:
        raise K.Refusal(
            f"{path} belongs to seat {row.seat or 'unknown'}, not {seat.name}; lane retire removes only "
            "your own lanes."
        )
    if row.action == "remove" and not args.dry_run:
        _apply(ctx, run, plan, seats)
    if args.json:
        ctx.out.write(
            _json(plan, apply=not args.dry_run, seats=seats, command="retire")
        )
    if row.action == "error":
        _say(ctx.err, f"error: {row.reason}")
        return K.EXIT_TOOL
    if row.action != "remove":
        _say(ctx.err, f"refused: kept {path}: {row.reason}")
        for e in plan.errors:
            _say(ctx.err, "error: " + e)
        return (
            K.EXIT_TOOL
            if (
                plan.errors
                and row.reason.startswith(("PR lookup failed", "could not check"))
            )
            else K.EXIT_USAGE
        )
    if args.dry_run:
        _say(ctx.err, f"dry run, nothing changed.  Would remove {path} ({row.reason})")
        if not args.json:
            ctx.out.write(f"{path}\n")
        return K.EXIT_OK
    _say(
        ctx.err,
        f"removed {path} ({row.reason})"
        + (f"; {row.note}" if row.note else "")
        + ("; deleted branch " + str(row.branch) if row.branch_deleted else ""),
    )
    for n in plan.notes:
        _say(ctx.err, "note: " + n)
    if not args.json:
        ctx.out.write(f"{path}\n")
    return K.EXIT_OK


def _prune(ctx: K.Ctx, args: argparse.Namespace, now: float) -> int:
    registry = ctx.registry
    own: L.Seat | None = None
    raw_own = (ctx.env.get(K.ENV_SEAT) or "").strip()
    launched = bool(
        (ctx.env.get("AGENT_LAUNCHER") or "").strip()
        or (ctx.env.get("AGENT_LAUNCH_SEAT") or "").strip()
    )
    if raw_own or launched:
        own = K.resolve_seat(ctx.env, registry)
    seats: set | None
    if args.seat:
        target = _lookup_seat(registry, args.seat)
        if target is None:
            live = ", ".join(s.name for s in registry.seats if not s.retired)
            raise K.Refusal(
                f"--seat {args.seat!r} is not a seat tag or folder name in fleet-apps.json ({live})."
            )
        if own is None and not args.all_seats:
            raise K.Refusal(
                f"{K.ENV_SEAT} is not set, so lane cannot tell whether {target.name} is your seat.  Set it, "
                "or add --all-seats to look at another seat's lanes on purpose."
            )
        if (
            own is not None
            and target.suffix.lower() != own.suffix.lower()
            and not args.all_seats
        ):
            raise K.Refusal(
                f"--seat {target.name} is not your seat ({own.name}).  Add --all-seats to look at another "
                "seat's lanes on purpose; never remove a peer's lane without the owner's word."
            )
        seats = {target.suffix.lower()}
    elif args.all_seats:
        seats = None
    else:
        if own is None:
            raise K.Refusal(
                f"{K.ENV_SEAT} is not set.  Set it to your seat tag, or pass --seat NAME."
            )
        seats = {own.suffix.lower()}
    apps = _lane_apps(ctx, args.repo)
    plan, run = _gather(ctx, apps=apps, seats=seats, now=now, prune=True)
    if args.apply:
        _apply(ctx, run, plan, seats)
    who = "every seat" if seats is None else "seat " + ", ".join(sorted(seats))
    title = (
        f"lane prune ({who}; {'APPLY' if args.apply else 'dry run'}; "
        f"{'repo ' + apps[0].lane_dir if args.repo else str(len(apps)) + ' repos'})"
    )
    ctx.out.write(
        _json(plan, apply=args.apply, seats=seats, command="prune")
        if args.json
        else _render(ctx, plan, apply=args.apply, title=title)
    )
    return K.EXIT_TOOL if plan.errors else K.EXIT_OK


def main(
    argv: Sequence[str],
    *,
    env: Mapping[str, str],
    clock: Callable[[], _dt.datetime] | None = None,
    exec_fn: K.ExecFn | None = None,
    stdout=None,
    stderr=None,
) -> int:
    """`argv` starts with `retire` or `prune`.  Called from `lane.main`."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    command, rest = argv[0], list(argv[1:])
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            args = _parser(command).parse_args(rest)
        except SystemExit as exc:
            return (
                exc.code
                if isinstance(exc.code, int)
                else (K.EXIT_OK if exc.code is None else K.EXIT_USAGE)
            )
    stamp = clock or (lambda: _dt.datetime.now(_dt.timezone.utc))  # noqa: UP017 (3.9 has no datetime.UTC)
    now = stamp()
    if now.tzinfo is None:
        now = now.replace(tzinfo=_dt.timezone.utc)  # noqa: UP017 (3.9 has no datetime.UTC)
    try:
        try:
            registry = L.load_registry(env=env)
            home = env.get("HOME") or os.path.expanduser("~")
            roots = L.make_roots(home, env, registry=registry)
        except (OSError, ValueError) as exc:
            raise K.Refusal(f"cannot read the registry: {exc}")
        ctx = K.Ctx(env, registry, roots, stamp, exec_fn, out, err)
        for note in roots.warnings:
            ctx.say(f"warning: {note}")
        if command == "retire":
            return _retire(ctx, args, now.timestamp())
        return _prune(ctx, args, now.timestamp())
    except K.Refusal as exc:
        _say(err, "refused: " + str(exc))
        return K.EXIT_USAGE
    except K.ToolFailure as exc:
        _say(err, "error: " + str(exc))
        return K.EXIT_TOOL
    except K.CommandRefused as exc:
        _say(err, f"internal error: {exc}")
        return K.EXIT_INTERNAL
