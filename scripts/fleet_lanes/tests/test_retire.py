"""lane retire / lane prune tests: the allowlist, the pure decision, and real removals in a throwaway world.

    cd scripts && python3 -m unittest fleet_lanes.tests.test_retire -v

The world is the one test_lane uses, built here on its own: a local bare origin (file URLs, no network), real
clones of it as ~/Code/DealDex and ~/Code/Socratic-Trade in a fake home, a fake fleet-apps.json passed through
FLEET_APPS_JSON, and lanes made by `lane new` itself.  gh and lsof are faked through `exec_fn`; every git call
is real.  The environment given to `lane.main` is an explicit dict, so neither the real home nor this process's
AGENT_SEAT leaks in.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import inspect
import io
import json
import os
import shutil
import subprocess
import tempfile
import types
import unittest
import unittest.mock
from collections.abc import Callable
from pathlib import Path

from fleet_lanes import doctor as D
from fleet_lanes import lane as K
from fleet_lanes import layout as L
from fleet_lanes import retire as R

REGISTRY_DATA = {
    "owner": "Simple-With-Us",
    "apps": [
        {
            "repo": "DealDex",
            "acronym": "DD",
            "worktreePrefix": "dealdex",
            "codeDir": "DealDex",
        },
        {
            "repo": "Socratic-Trade",
            "acronym": "ST",
            "worktreePrefix": "trading",
            "codeDir": "Socratic-Trade",
        },
    ],
    "seats": [
        {"tag": "CLAUDE", "worktreeSuffix": "claude", "branchPrefixes": ["claude/"]},
        {"tag": "CODEX", "worktreeSuffix": "codex", "branchPrefixes": ["codex/"]},
        {
            "tag": "MONET",
            "worktreeSuffix": "monet",
            "branchPrefixes": ["monet/"],
            "retired": True,
        },
    ],
}
_HERMETIC = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "LC_ALL": "C",
    "GIT_AUTHOR_NAME": "Lane Test",
    "GIT_AUTHOR_EMAIL": "lane@example.invalid",
    "GIT_COMMITTER_NAME": "Lane Test",
    "GIT_COMMITTER_EMAIL": "lane@example.invalid",
}
_TEMPLATE: tempfile.TemporaryDirectory | None = None
TEMPLATE_WORLD = ""
TEMPLATE_URIS: dict[str, str] = {}
SHAS: dict[str, str] = {}
REAL_NOW = dt.datetime.now(dt.timezone.utc)  # noqa: UP017 (3.9 has no datetime.UTC)
LATER = REAL_NOW + dt.timedelta(
    hours=1
)  # past the 15-minute guard, inside the 24-hour empty-lane hold
MUCH_LATER = REAL_NOW + dt.timedelta(days=2)


def _git(
    args: list[str], cwd: str | None = None, env: dict | None = None, check: bool = True
) -> str:
    full_env = {"PATH": os.environ.get("PATH", ""), **_HERMETIC, **(env or {})}
    full_env.setdefault("HOME", cwd or tempfile.gettempdir())
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=full_env,
        capture_output=True,
        text=True,
        check=False,
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr}")
    return proc.stdout.strip()


def setUpModule() -> None:
    global _TEMPLATE, TEMPLATE_WORLD
    _TEMPLATE = tempfile.TemporaryDirectory(prefix="retire-test-template-")
    base = os.path.realpath(_TEMPLATE.name)
    env = {"HOME": base}
    world = os.path.join(base, "world")
    os.makedirs(os.path.join(world, "home", "apps", "lanes"))
    os.makedirs(os.path.join(world, "home", "Code"))
    os.makedirs(os.path.join(world, "origin"))
    for repo in ("DealDex", "Socratic-Trade"):
        bare, seed = (
            os.path.join(world, "origin", f"{repo}.git"),
            os.path.join(base, f"seed-{repo}"),
        )
        _git(["init", "--bare", bare], env=env)
        _git(["--git-dir", bare, "symbolic-ref", "HEAD", "refs/heads/main"], env=env)
        _git(["init", seed], env=env)
        _git(["symbolic-ref", "HEAD", "refs/heads/main"], cwd=seed, env=env)
        for name in ("one.txt", "two.txt"):
            Path(seed, name).write_text(name + "\n", encoding="utf-8")
            _git(["add", name], cwd=seed, env=env)
            _git(["commit", "-q", "-m", name], cwd=seed, env=env)
        SHAS[repo] = _git(["rev-parse", "HEAD"], cwd=seed, env=env)
        _git(["push", "-q", bare, "main"], cwd=seed, env=env)
        if repo == "DealDex":
            _git(["checkout", "-q", "-b", "prbranch"], cwd=seed, env=env)
            Path(seed, "pr.txt").write_text("pr\n", encoding="utf-8")
            _git(["add", "pr.txt"], cwd=seed, env=env)
            _git(["commit", "-q", "-m", "pr"], cwd=seed, env=env)
            SHAS["pr"] = _git(["rev-parse", "HEAD"], cwd=seed, env=env)
            _git(["push", "-q", bare, "prbranch"], cwd=seed, env=env)
            _git(
                ["--git-dir", bare, "update-ref", "refs/pull/7/head", SHAS["pr"]],
                env=env,
            )
            _git(
                ["--git-dir", bare, "update-ref", "-d", "refs/heads/prbranch"], env=env
            )
        uri = Path(bare).as_uri()
        TEMPLATE_URIS[repo] = uri
        _git(["clone", "-q", uri, os.path.join(world, "home", "Code", repo)], env=env)
    TEMPLATE_WORLD = world


def tearDownModule() -> None:
    if _TEMPLATE is not None:
        _TEMPLATE.cleanup()


def tree_hash(root: str | Path) -> str:
    import hashlib

    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        h.update(("D:" + os.path.relpath(dirpath, root) + "\n").encode())
        for name in sorted(filenames):
            p = os.path.join(dirpath, name)
            rel = os.path.relpath(p, root)
            if os.path.islink(p):
                h.update(f"L:{rel}>{os.readlink(p)}\n".encode())
            else:
                with open(p, "rb") as fh:
                    h.update(f"F:{rel}:".encode() + hashlib.sha256(fh.read()).digest())
    return h.hexdigest()


class Result:
    def __init__(self, rc: int, out: str, err: str, calls: list[list[str]]) -> None:
        self.rc, self.out, self.err, self.calls = rc, out, err, calls

    @property
    def verbs(self) -> list[tuple]:
        return [tuple(c[4:]) if c[0] == "git" else tuple(c) for c in self.calls]

    def has(self, *prefix: str) -> bool:
        return any(v[: len(prefix)] == prefix for v in self.verbs)

    def json(self) -> dict:
        return json.loads(self.out)

    def row(self, name: str) -> dict:
        for r in self.json()["lanes"]:
            if os.path.basename(r["path"]) == name:
                return r
        raise AssertionError(f"no row for {name}: {self.out}")


class World:
    def __init__(self, case: unittest.TestCase) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="retire-test-")
        case.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        shutil.copytree(TEMPLATE_WORLD, self.root, symlinks=True, dirs_exist_ok=True)
        self.home = self.root / "home"
        self.lanes = self.home / "apps" / "lanes"
        self.trees = {r: self.home / "Code" / r for r in ("DealDex", "Socratic-Trade")}
        self.origins = {r: self.root / "origin" / f"{r}.git" for r in self.trees}
        for repo, tree in self.trees.items():
            cfg = tree / ".git" / "config"
            cfg.write_text(
                cfg.read_text(encoding="utf-8").replace(
                    TEMPLATE_URIS[repo], self.origins[repo].as_uri()
                ),
                encoding="utf-8",
            )
        reg = self.root / "fleet-apps.json"
        reg.write_text(json.dumps(REGISTRY_DATA), encoding="utf-8")
        self.env: dict[str, str] = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            **_HERMETIC,
            "FLEET_APPS_JSON": str(reg),
            "AGENT_SEAT": "CLAUDE",
        }
        self.prs: dict[str, list[dict]] = {
            "Simple-With-Us/DealDex": [],
            "Simple-With-Us/Socratic-Trade": [],
        }
        self.lsof: Callable[[], D.CmdResult] = lambda: D.CmdResult(0, "", "")

    def git(self, args: list[str], cwd: Path | str, check: bool = True) -> str:
        return _git(args, cwd=str(cwd), env=self.env, check=check)

    def gh(self, argv: list[str]) -> D.CmdResult:
        # lane.py's own `gh pr view` (lane new --review); retire no longer calls gh at all.
        repo = argv[argv.index("--repo") + 1]
        pool = list(self.prs.get(repo, []))
        if "--head" in argv:
            name = argv[argv.index("--head") + 1]
            pool = [p for p in pool if p.get("headRefName") == name]
        return D.CmdResult(0, json.dumps(pool), "")

    def relay(self, argv: list[str]) -> D.CmdResult:
        """The seat's simple-git relay page, answered from the same fixtures in relay shape."""
        if argv[1:3] != ["call", "gr_wf_pr_list_page"]:
            return D.CmdResult(1, "", "unexpected simple-git call")
        query = json.loads(argv[argv.index("--args-json") + 1])
        repo = query["repo"]
        if repo not in self.prs:
            return D.CmdResult(1, "", "relay refused")
        pool = list(self.prs[repo])
        if "head" in query:
            pool = [p for p in pool if p.get("headRefName") == query["head"]]
        per_page = int(query["per_page"])
        page = int(query.get("page", 1))
        chunk = pool[(page - 1) * per_page : page * per_page]
        rows = []
        for p in chunk:
            state = {"OPEN": "open"}.get(p["state"], "closed")
            rows.append(
                {
                    "number": p["number"],
                    "state": state,
                    "title": "",
                    "head_ref": p["headRefName"],
                    "head_sha": p["headRefOid"],
                    "base_ref": p.get("baseRefName", "main"),
                    "base_sha": p.get("baseRefOid", "0" * 40),
                    "draft": False,
                    "merged_at": p.get("mergedAt") or (
                        "2026-11-06T00:00:00Z" if p["state"] == "MERGED" else None
                    ),
                    "updated_at": "2026-11-06T00:00:00Z",
                    "html_url": "https://example.invalid/pr",
                }
            )
        out = {
            "structured": {
                "pulls": rows,
                "page": page,
                "per_page": per_page,
                "has_more": page * per_page < len(pool),
            },
            "text": "",
        }
        return D.CmdResult(0, json.dumps(out), "")

    def run(
        self,
        *argv: str,
        env: dict | None = None,
        clock: dt.datetime = LATER,
        override: Callable[[list[str]], D.CmdResult | None] | None = None,
    ) -> Result:
        full_env = dict(self.env)
        for k, v in (env or {}).items():
            if v is None:
                full_env.pop(k, None)
            else:
                full_env[k] = v
        calls: list[list[str]] = []

        def exec_fn(a: list[str], cwd, child_env, timeout) -> D.CmdResult:
            calls.append(list(a))
            if override is not None:
                # An override that declares a `cwd` parameter is told which tree is asking.
                forced = (
                    override(list(a), cwd=cwd)
                    if "cwd" in inspect.signature(override).parameters
                    else override(list(a))
                )
                if forced is not None:
                    return forced
            if a[0] == "gh":
                return self.gh(list(a))
            if a[0] == "simple-git":
                return self.relay(list(a))
            if a[0] == "lsof":
                return self.lsof()
            return K.default_exec(a, cwd, child_env, timeout)

        out, err = io.StringIO(), io.StringIO()
        rc = K.main(
            list(argv),
            env=full_env,
            clock=lambda: clock,
            exec_fn=exec_fn,
            stdout=out,
            stderr=err,
        )
        return Result(rc, out.getvalue(), err.getvalue(), calls)

    # building lanes
    def new_lane(self, slug: str, repo: str = "DealDex", seat: str = "CLAUDE") -> Path:
        res = self.run("new", repo, slug, env={"AGENT_SEAT": seat}, clock=REAL_NOW)
        assert res.rc == 0, res.err
        return Path(res.out.strip())

    def commit(self, lane: Path, name: str = "") -> str:
        # A file named after the lane, so two lanes committed in the same second never make the same commit object
        # (identical tree, parent, author and time give an identical sha, and then one lane's push covers the other).
        name = name or f"{lane.name}.txt"
        (lane / name).write_text(name + "\n", encoding="utf-8")
        self.git(["add", name], lane)
        self.git(["commit", "-q", "-m", name], lane)
        return self.git(["rev-parse", "HEAD"], lane)

    def push(self, lane: Path, head: str) -> None:
        self.git(["push", "-q", "-u", "origin", f"HEAD:{head}"], lane)

    def merged_pr(
        self,
        lane: Path,
        head: str,
        number: int = 11,
        repo: str = "DealDex",
        state: str = "MERGED",
    ) -> None:
        sha = self.git(["rev-parse", "HEAD"], lane)
        self.old_pr(head, sha, number=number, repo=repo, state=state)

    def old_pr(
        self,
        head: str,
        sha: str,
        number: int,
        repo: str = "DealDex",
        state: str = "MERGED",
    ) -> None:
        """A PR for the branch name `head` whose head commit is `sha` (any sha, local or not)."""
        self.prs[f"Simple-With-Us/{repo}"].append(
            {
                "number": number,
                "state": state,
                "headRefName": head,
                "headRefOid": sha,
                "mergedAt": None,
                "closedAt": None,
            }
        )

    def worktree_paths(self, repo: str = "DealDex") -> list[str]:
        out = self.git(["worktree", "list", "--porcelain"], self.trees[repo])
        return [
            ln.split(" ", 1)[1] for ln in out.splitlines() if ln.startswith("worktree ")
        ]


class WorldCase(unittest.TestCase):
    def setUp(self) -> None:
        self.w = World(self)


class LegacySuffixTests(WorldCase):
    def setUp(self) -> None:
        super().setUp()
        self.registry = json.loads(json.dumps(REGISTRY_DATA))
        self.registry["seats"].append({
            "tag": "ZC", "worktreeSuffix": "zcode", "branchPrefixes": ["zcode/", "zc/"],
        })
        self.write_registry()
        self.legacy = self.w.new_lane("legacy", seat="ZC")
        self.assertEqual(self.legacy.name, "zcode-legacy")
        self.w.merged_pr(self.legacy, "zcode/legacy")
        self.registry["seats"][-1].update(worktreeSuffix="zc", branchPrefixes=["zc/", "zcode/"])
        self.write_registry()

    def write_registry(self) -> None:
        Path(self.w.env["FLEET_APPS_JSON"]).write_text(json.dumps(self.registry), encoding="utf-8")

    def test_new_lanes_use_registered_suffix_and_legacy_path_retires(self) -> None:
        modern = self.w.new_lane("modern", seat="ZC")
        self.assertEqual(modern.name, "zc-modern")
        self.assertEqual(self.w.git(["branch", "--show-current"], modern), "zc/modern")
        result = self.w.run("retire", str(self.legacy), "--json", env={"AGENT_SEAT": "ZC"})
        self.assertEqual(result.rc, 0, result.err)
        self.assertTrue(result.row("zcode-legacy")["removed"])
        self.assertFalse(self.legacy.exists())
        self.assertTrue(modern.exists())

    def test_legacy_slug_retires_but_two_equivalent_spellings_are_ambiguous(self) -> None:
        modern = self.w.new_lane("legacy", seat="ZC")
        result = self.w.run("retire", "legacy", env={"AGENT_SEAT": "ZC"})
        self.assertEqual(result.rc, 64, result.err)
        self.assertIn("more than one lane", result.err)
        self.assertTrue(self.legacy.exists())
        self.assertTrue(modern.exists())
        self.w.git(["worktree", "remove", str(modern)], self.w.trees["DealDex"])
        result = self.w.run("retire", "legacy", env={"AGENT_SEAT": "ZC"})
        self.assertEqual(result.rc, 0, result.err)
        self.assertFalse(self.legacy.exists())

    def test_prune_includes_both_spellings_and_excludes_other_seats(self) -> None:
        modern = self.w.new_lane("modern", seat="ZC")
        peer = self.w.new_lane("peer", seat="CODEX")
        result = self.w.run("prune", "--apply", "--json", env={"AGENT_SEAT": "ZC"}, clock=MUCH_LATER)
        self.assertEqual(result.rc, 0, result.err)
        for path in (self.legacy, modern):
            self.assertTrue(result.row(path.name)["removed"])
            self.assertEqual(result.row(path.name)["seat"], "zc")
            self.assertFalse(path.exists())
        self.assertTrue(peer.exists())
        self.assertNotIn(peer.name, result.out)

    def test_another_seat_cannot_retire_or_prune_legacy_lanes(self) -> None:
        result = self.w.run("retire", str(self.legacy), env={"AGENT_SEAT": "CODEX"})
        self.assertEqual(result.rc, 64, result.err)
        self.assertIn("not CODEX", result.err)
        result = self.w.run("prune", "--apply", "--json", env={"AGENT_SEAT": "CODEX"}, clock=MUCH_LATER)
        self.assertEqual(result.rc, 0, result.err)
        self.assertEqual(result.json()["lanes"], [])
        self.assertTrue(self.legacy.exists())

    def test_prune_cleans_a_stale_legacy_entry_only_for_its_owner(self) -> None:
        self.w.new_lane("modern", seat="ZC")
        shutil.rmtree(self.legacy)
        result = self.w.run("prune", "--apply", "--json", env={"AGENT_SEAT": "CODEX"}, clock=MUCH_LATER)
        self.assertEqual(result.rc, 0, result.err)
        self.assertFalse(result.has("worktree", "prune"))
        self.assertIn(str(self.legacy), self.w.worktree_paths())
        result = self.w.run("prune", "--apply", "--json", env={"AGENT_SEAT": "ZC"}, clock=MUCH_LATER)
        self.assertEqual(result.rc, 0, result.err)
        self.assertTrue(result.has("worktree", "prune"))
        self.assertEqual(result.row("zcode-legacy")["seat"], "zc")
        self.assertNotIn(str(self.legacy), self.w.worktree_paths())

    def test_a_conflicting_manifest_still_blocks_retirement(self) -> None:
        gitdir = self.w.git(["rev-parse", "--absolute-git-dir"], self.legacy)
        manifest_path = Path(gitdir, K.MANIFEST_NAME)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest.update(seat="codex", tag="CODEX")
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        result = self.w.run("retire", str(self.legacy), env={"AGENT_SEAT": "ZC"})
        self.assertEqual(result.rc, 64, result.err)
        self.assertIn("codex", result.err)
        self.assertTrue(self.legacy.exists())


# --------------------------------------------------------------------------- the allowlist


class RoleLaneLookupTests(unittest.TestCase):
    """AFC-620:  prune/doctor seat lookup resolves a BF-<ROLE>/GB-<ROLE> tag or folder to the
    synthesized role lane seat;  roles never become seats rows."""

    def _registry(self) -> L.Registry:
        return L.parse_registry(
            {
                "owner": "Simple-With-Us",
                "apps": [],
                "seats": [
                    {
                        "tag": "CLAUDE",
                        "worktreeSuffix": "claude",
                        "branchPrefixes": ["claude/"],
                    }
                ],
                "seatApps": {
                    "bySeat": {},
                    "extraSeats": {},
                    "patterns": [
                        {
                            "match": "BF-*",
                            "app": "botfleet",
                            "lane": {
                                "roles": ["FIXER"],
                                "folderTemplate": "bf-<role>",
                                "branchTemplate": "bf-<role>/",
                            },
                        }
                    ],
                },
            }
        )

    def test_a_role_tag_and_its_folder_resolve(self) -> None:
        reg = self._registry()
        seat = R._lookup_seat(reg, "BF-FIXER")
        self.assertIsNotNone(seat)
        self.assertEqual((seat.name, seat.suffix), ("BF-FIXER", "bf-fixer"))
        seat = R._lookup_seat(reg, "bf-fixer")
        self.assertIsNotNone(seat)
        self.assertEqual(seat.name, "BF-FIXER")
        self.assertIsNone(R._lookup_seat(reg, "BF-KODY"))
        self.assertEqual(R._lookup_seat(reg, "CLAUDE").suffix, "claude")


class AllowlistTests(unittest.TestCase):
    ROOT = "/fleet-retire-test/apps/lanes"  # a path that does not exist, so no real symlink changes the answer
    SHA = "b" * 40

    def ok(self, argv: list[str]) -> None:
        R.check_allowed(argv, write_root=self.ROOT)

    def test_every_allowed_shape(self) -> None:
        lane = self.ROOT + "/DealDex/claude-x"
        for argv in [
            ["git", "worktree", "list", "--porcelain"],
            ["git", "worktree", "remove", lane],
            ["git", "worktree", "prune"],
            ["git", "branch", "-d", "claude/x"],
            ["git", "status", "--porcelain", "--ignored", "--untracked-files=normal"],
            [
                "git",
                "rev-list",
                "--count",
                "--ignore-missing",
                "HEAD",
                "--not",
                self.SHA,
            ],
            [
                "git",
                "rev-list",
                "--count",
                "--ignore-missing",
                "HEAD",
                "--not",
                self.SHA,
                "c" * 40,
            ],
            ["git", "rev-list", "--count", "--ignore-missing", "HEAD", "--not"],
            ["git", "rev-list", "--count", "HEAD", "--not", self.SHA],
            ["git", "rev-parse", "--absolute-git-dir"],
            ["git", "rev-parse", "--git-common-dir"],
            ["git", "rev-parse", "--verify", "-q", self.SHA + "^{commit}"],
            ["git", "config", "--get", "remote.origin.url"],
            ["git", "config", "--get", "branch.claude/x.merge"],
            ["git", "config", "--get", "branch.claude/x.remote"],
            ["git", "merge-base", "--is-ancestor", "HEAD", "refs/remotes/origin/main"],
            ["git", "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD"],
            ["git", "ls-remote", "--heads", "origin"],
            ["git", "status", "--porcelain", "--untracked-files=all"],
            ["git", "hash-object", "--", "docs/a b.md"],
            ["git", "checkout", "--", "docs/a.md"],
            ["git", "rev-parse", "--verify", "-q", "refs/remotes/origin/main:docs/a.md"],
            [
                "simple-git",
                "call",
                "gr_wf_pr_list_page",
                "--args-json",
                '{"page":1,"per_page":50,"repo":"Simple-With-Us/DealDex","state":"all"}',
                "--json",
            ],
            [
                "simple-git",
                "call",
                "gr_wf_pr_list_page",
                "--args-json",
                '{"head":"claude/x","per_page":20,"repo":"Simple-With-Us/DealDex","state":"all"}',
                "--json",
            ],
            ["git", "rev-parse", "--verify", "-q", "HEAD^{tree}"],
            ["git", "rev-parse", "--verify", "-q", "refs/remotes/origin/main^{commit}"],
            ["git", "rev-parse", "--verify", "-q", self.SHA + "^{tree}"],
            ["git", "rev-list", "--max-count=100", "--format=%T", "refs/remotes/origin/main"],
            [
                "git",
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                "--no-recurse-submodules",
                "--quiet",
                "origin",
                "refs/pull/1494/head",
            ],
            ["git", "merge-base", "HEAD", "refs/remotes/origin/main"],
            ["git", "diff", "--name-only", "-z", "--no-renames", self.SHA, "HEAD"],
            ["git", "rev-list", "--max-count=50", self.SHA, "--not", "refs/remotes/origin/main"],
            ["lsof", "-d", "cwd", "-Fpcn"],
        ]:
            with self.subTest(argv=argv):
                self.ok(argv)

    def test_refused_commands(self) -> None:
        lane = self.ROOT + "/DealDex/claude-x"
        for argv in [
            [],
            ["rm", "-rf", lane],
            ["git", "worktree", "remove", "--force", lane],
            ["git", "worktree", "remove", "-f", lane],
            ["git", "worktree", "remove", lane, "--force"],
            ["git", "worktree", "remove", "/fleet-retire-test/Code/DealDex"],
            ["git", "worktree", "remove", "DealDex/claude-x"],
            ["git", "worktree", "remove", self.ROOT],
            ["git", "worktree", "remove", "/tmp/x"],
            ["git", "worktree", "prune", "--expire", "now"],
            ["git", "branch", "-D", "claude/x"],
            ["git", "branch", "-d", "--force", "claude/x"],
            ["git", "branch", "-d", "-f"],
            ["git", "push", "origin", "--delete", "x"],
            ["git", "push", "--force"],
            ["git", "reset", "--hard"],
            ["git", "clean", "-fdx"],
            ["git", "status"],
            ["git", "status", "--porcelain", "--ignored"],
            ["git", "status", "--porcelain", "--untracked-files=normal"],
            ["git", "rev-list", "--count", "HEAD", "--not", "--all"],
            [
                "git",
                "rev-list",
                "--count",
                "HEAD",
                "--not",
                "--exclude=refs/remotes/origin/x",
                "--remotes",
            ],
            ["git", "rev-list", "--count", "HEAD", "--not", "--exclude=*", "--remotes"],
            ["git", "rev-list", "--count", "HEAD", "--not", "--remotes"],
            [
                "git",
                "rev-list",
                "--count",
                "HEAD",
                "--not",
                "--exclude=origin/x",
                "--remotes",
            ],
            [
                "git",
                "rev-list",
                "--count",
                "--ignore-missing",
                "HEAD",
                "--not",
                "--remotes",
            ],
            ["git", "rev-list", "--count", "--ignore-missing", "HEAD", "--not", "main"],
            [
                "git",
                "rev-list",
                "--count",
                "--ignore-missing",
                "HEAD",
                "--not",
                self.SHA,
                "--all",
            ],
            ["git", "config", "--get", "core.sshCommand"],
            ["git", "config", "branch.x.merge", "y"],
            ["git", "merge-base", "--is-ancestor", "HEAD", "main"],
            ["git", "ls-remote", "origin"],
            ["git", "hash-object", "-w", "--", "a.md"],
            ["git", "hash-object", "--", "../a.md"],
            ["git", "hash-object", "--", "/etc/passwd"],
            ["git", "hash-object", "--", "-x"],
            ["git", "checkout", "--", ".."],
            ["git", "checkout", "--", "."],
            ["git", "checkout", "main"],
            ["git", "checkout", "-f", "--", "a.md"],
            ["git", "rev-parse", "--verify", "-q", "refs/remotes/origin/main:../a"],
            ["git", "rev-parse", "--verify", "-q", "refs/heads/main:a.md"],
            ["git", "status", "--porcelain", "--untracked-files=all", "--ignored"],
            ["git", "fetch", "origin"],
            ["gh", "pr", "merge", "1"],
            ["gh", "pr", "list", "--repo", "a/b"],
            ["gh", "api", "graphql"],
            [
                "simple-git",
                "call",
                "gr_wf_pr_merge_guarded",
                "--args-json",
                '{"repo":"Simple-With-Us/DealDex"}',
                "--json",
            ],
            [
                "simple-git",
                "call",
                "gr_wf_pr_list_page",
                "--args-json",
                '{"page":21,"per_page":50,"repo":"Simple-With-Us/DealDex","state":"all"}',
                "--json",
            ],
            [
                "simple-git",
                "call",
                "gr_wf_pr_list_page",
                "--args-json",
                '{"per_page":50,"repo":"Simple-With-Us/DealDex","state":"all"}',
                "--json",
            ],
            ["git", "rev-list", "--max-count=101", "--format=%T", "refs/remotes/origin/main"],
            ["git", "rev-list", "--max-count=100", "--format=%T", "main"],
            ["git", "rev-list", "--max-count=100", "refs/remotes/origin/main"],
            # the one fetch: objects of a PR head only, never a ref, FETCH_HEAD, tags or another remote
            ["git", "fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules", "--quiet", "origin"],
            [
                "git",
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                "--no-recurse-submodules",
                "--quiet",
                "origin",
                "refs/pull/7/head:refs/heads/x",
            ],
            [
                "git",
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                "--no-recurse-submodules",
                "--quiet",
                "origin",
                "+refs/pull/7/head",
            ],
            [
                "git",
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                "--no-recurse-submodules",
                "--quiet",
                "peer",
                "refs/pull/7/head",
            ],
            [
                "git",
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                "--no-recurse-submodules",
                "--quiet",
                "origin",
                "refs/pull/0/head",
            ],
            [
                "git",
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                "--no-recurse-submodules",
                "--quiet",
                "origin",
                "refs/pull/7/merge",
            ],
            ["git", "fetch", "--quiet", "origin", "refs/pull/7/head"],
            ["git", "merge-base", "HEAD", "main"],
            ["git", "merge-base", "--all", "HEAD", "refs/remotes/origin/main"],
            ["git", "diff", "--name-only", "-z", "--no-renames", "main", "HEAD"],
            ["git", "diff", "--name-only", "-z", "--no-renames", self.SHA, "main"],
            ["git", "diff", "--name-only", "-z", self.SHA, "HEAD"],
            ["git", "diff", "--output=/tmp/x", "--name-only", "-z", self.SHA, "HEAD"],
            ["git", "rev-list", "--max-count=51", self.SHA, "--not", "refs/remotes/origin/main"],
            ["git", "rev-list", "--max-count=50", "HEAD", "--not", "refs/remotes/origin/main"],
            ["git", "rev-list", "--max-count=50", self.SHA, "--not", "main"],
            ["lsof"],
            ["lsof", "-p", "1"],
            ["bash", "-c", "true"],
        ]:
            with self.subTest(argv=argv), self.assertRaises(K.CommandRefused):
                self.ok(argv)

    def test_lane_new_allowlist_still_refuses_every_remove(self) -> None:
        for argv in (
            ["git", "worktree", "remove", self.ROOT + "/DealDex/claude-x"],
            ["git", "worktree", "prune"],
            ["git", "branch", "-d", "claude/x"],
        ):
            with self.assertRaises(K.CommandRefused):
                K.check_allowed(argv, write_root=self.ROOT)


# --------------------------------------------------------------------------- the decision


def facts(**kw) -> R.Facts:
    base = dict(
        kind="lane",
        seat="claude",
        processes=[],
        dirty=0,
        unpushed=0,
        merged_default=False,
        upstream="x",
        upstream_gone=False,
        idle_minutes=120.0,
        pr=R.PrView(done_number=5, done_state="MERGED", covers_head=True),
    )
    base.update(kw)
    return R.Facts(**base)


class DecideTests(unittest.TestCase):
    def test_merged_and_clean_is_removable(self) -> None:
        self.assertEqual(R.decide(facts(), prune=True)[0], "remove")

    def test_each_guard_keeps_it(self) -> None:
        cases = {
            "prunable": facts(prunable=True),
            "locked": facts(locked=True),
            "owner": facts(owner_conflict="codex"),
            "lsof failed": facts(processes=None),
            "in use": facts(processes=[(42, "zsh")]),
            "git op": facts(git_ops=["MERGE_HEAD"]),
            "keep marker": facts(keep_marker=True),
            "status failed": facts(dirty=None),
            "dirty": facts(dirty=2),
            "relay failed": facts(pr=R.PrView(found=False)),
            "open pr": facts(pr=R.PrView(open_number=9)),
            "unpushed": facts(unpushed=3, pr=R.PrView()),
            "not done": facts(pr=R.PrView()),
            "stale pr": facts(pr=R.PrView(stale_number=4)),
            "ignored local": facts(ignored_local=["local.db"]),
        }
        for name, f in cases.items():
            with self.subTest(name):
                self.assertEqual(R.decide(f, prune=True)[0], "keep", name)
                self.assertEqual(R.decide(f, prune=False)[0], "keep", name)

    def test_a_merged_pr_holding_head_overrides_unpushed(self) -> None:
        action, reason = R.decide(facts(unpushed=4), prune=True)
        self.assertEqual(action, "remove")
        self.assertIn("HEAD is the PR head", reason)

    def test_upstream_gone_or_ancestry_is_done(self) -> None:
        self.assertEqual(
            R.decide(facts(pr=R.PrView(), upstream_gone=True), prune=True)[0], "remove"
        )
        self.assertEqual(
            R.decide(facts(pr=R.PrView(), merged_default=True), prune=True)[0], "remove"
        )

    def test_prune_only_guards(self) -> None:
        recent = facts(idle_minutes=3.0)
        self.assertEqual(
            R.decide(recent, prune=True), ("keep", "active in the last 15 minutes")
        )
        self.assertEqual(R.decide(recent, prune=False)[0], "remove")
        empty = facts(
            pr=R.PrView(), merged_default=True, upstream=None, idle_minutes=60.0
        )
        self.assertEqual(R.decide(empty, prune=True)[0], "keep")
        self.assertEqual(R.decide(empty, prune=False)[0], "remove")
        self.assertEqual(
            R.decide(
                facts(
                    pr=R.PrView(),
                    merged_default=True,
                    upstream=None,
                    idle_minutes=3000.0,
                ),
                prune=True,
            )[0],
            "remove",
        )
        self.assertEqual(R.decide(facts(idle_minutes=None), prune=True)[0], "keep")

    def test_review_checkouts(self) -> None:
        open_review = facts(
            kind="review", pr=R.PrView(review_state="OPEN", covers_head=True)
        )
        self.assertEqual(
            R.decide(open_review, prune=True), ("keep", "review checkout of an open PR")
        )
        self.assertEqual(R.decide(open_review, prune=False)[0], "remove")
        merged = facts(
            kind="review", pr=R.PrView(review_state="MERGED", covers_head=True)
        )
        self.assertEqual(R.decide(merged, prune=True)[0], "remove")

    def test_managed_and_other_are_skipped(self) -> None:
        self.assertEqual(R.decide(facts(kind="managed"), prune=True)[0], "skip")
        self.assertEqual(R.decide(facts(kind="other"), prune=True)[0], "skip")


# --------------------------------------------------------------------------- prune in a real world


class WithdrawnLaneTests(WorldCase):
    def test_withdrawn_lanes_are_not_reclassified_or_removed_by_cleanup(self) -> None:
        registry = json.loads(json.dumps(REGISTRY_DATA))
        registry["seats"].append({
            "tag": "CURSOR", "worktreeSuffix": "cursor", "branchPrefixes": ["cursor/"],
        })
        registry["seats"].append({
            "tag": "GROK-BOT", "worktreeSuffix": "cursor", "branchPrefixes": [],
        })
        apps = registry["seatApps"] = {
            "extraSeats": {"JET-CHAT": "chatgpt", "OPERATOR": "operator"},
            "laneFolders": {"GROK-BOT": "grok-bot", "JET-CHAT": "jet-chat", "OPERATOR": "operator"},
        }
        path = Path(self.w.env["FLEET_APPS_JSON"])
        path.write_text(json.dumps(registry), encoding="utf-8")
        lanes = [self.w.new_lane("legacy", seat=seat) for seat in apps["laneFolders"]]
        cursor = self.w.new_lane("keep-separate", seat="CURSOR")
        self.w.commit(cursor)
        apps["laneFolders"] = {}
        path.write_text(json.dumps(registry), encoding="utf-8")
        refused = self.w.run("retire", str(lanes[0]), env={"AGENT_SEAT": "CURSOR"})
        self.assertEqual(refused.rc, 64, refused.err)
        scoped = self.w.run("prune", "--apply", "--json", env={"AGENT_SEAT": "CURSOR"}, clock=MUCH_LATER)
        self.assertEqual(scoped.rc, 0, scoped.err)
        for lane in lanes:
            self.assertNotIn(lane.name, scoped.out)
        all_seats = self.w.run("prune", "--all-seats", "--apply", "--json", clock=MUCH_LATER)
        self.assertEqual(all_seats.rc, 0, all_seats.err)
        for lane in lanes:
            row = all_seats.row(lane.name)
            self.assertEqual(row["kind"], "protected")
            self.assertEqual(row["action"], "keep")
            self.assertTrue(lane.exists())
        self.assertTrue(cursor.exists(), "unmerged Cursor checkout stays separate")


class PruneTests(WorldCase):
    def test_a_merged_sweep_lane_is_removable_and_the_dry_run_changes_nothing(
        self,
    ) -> None:
        lane = self.w.new_lane("pr11-sweep")
        self.w.commit(lane)
        self.w.push(lane, "feature/eleven")  # a sweep lane pushes HEAD:<pr head>
        self.w.merged_pr(lane, "feature/eleven")
        before = tree_hash(self.w.root)
        res = self.w.run("prune", "--json")
        self.assertEqual(res.rc, 0, res.err)
        row = res.row("claude-pr11-sweep")
        self.assertEqual(row["action"], "remove", row)
        self.assertIn("PR #11 merged", row["reason"])
        self.assertEqual(
            tree_hash(self.w.root), before, "the dry run changed something"
        )
        self.assertFalse(res.has("worktree", "remove"))

    def test_apply_removes_with_git_worktree_remove_and_never_forces(self) -> None:
        lane = self.w.new_lane("pr12-sweep")
        self.w.commit(lane)
        self.w.push(lane, "feature/twelve")
        self.w.merged_pr(lane, "feature/twelve", number=12)
        res = self.w.run("prune", "--apply", "--json")
        self.assertEqual(res.rc, 0, res.err)
        self.assertTrue(res.row("claude-pr12-sweep")["removed"])
        self.assertFalse(lane.exists())
        self.assertNotIn(str(lane), self.w.worktree_paths())
        removes = [v for v in res.verbs if v[:2] == ("worktree", "remove")]
        self.assertEqual(removes, [("worktree", "remove", str(lane))])
        self.assertTrue(res.has("branch", "-d", "claude/pr12-sweep"))
        self.assertFalse(any("-D" in v or "--force" in v for v in res.verbs))
        self.assertTrue(
            (self.w.trees["DealDex"] / "one.txt").exists(),
            "the integration tree was touched",
        )

    def test_a_lowercase_github_origin_reads_the_relay_in_the_registry_spelling(self) -> None:
        # The server's origin is github.com/simple-with-us/...;  GitHub ignores case, but the
        # relay's seat policy does not, and it refused the lowercase owner (reason seat_policy).
        apps = (
            ("DealDex", 13, "feature/thirteen"),
            ("Socratic-Trade", 14, "feature/fourteen"),
        )
        for repo, number, head in apps:
            lane = self.w.new_lane(f"pr{number}-sweep", repo=repo)
            self.w.commit(lane)
            self.w.push(lane, head)
            self.w.merged_pr(lane, head, number=number, repo=repo)

        asked: set[str] = set()

        def lowercase_origin(
            argv: list[str], cwd: Path | str | None = None
        ) -> D.CmdResult | None:
            # Each integration tree answers with the lowercase form of ITS OWN repo.
            name = Path(str(cwd)).name
            if "remote.origin.url" in argv and name in self.w.trees:
                asked.add(name)
                url = f"https://github.com/simple-with-us/{name}.git\n"
                return D.CmdResult(0, url, "")
            return None

        res = self.w.run("prune", "--json", override=lowercase_origin)
        self.assertEqual(res.rc, 0, res.err)
        self.assertEqual(asked, {"DealDex", "Socratic-Trade"})
        for _, number, _ in apps:
            row = res.row(f"claude-pr{number}-sweep")
            self.assertEqual(row["action"], "remove", row)
            self.assertIn(f"PR #{number} merged", row["reason"])
        queries = [
            json.loads(call[call.index("--args-json") + 1])
            for call in res.calls
            if call[:1] == ["simple-git"]
        ]
        self.assertTrue(queries)
        self.assertEqual(
            {q["repo"] for q in queries},
            {"Simple-With-Us/DealDex", "Simple-With-Us/Socratic-Trade"},
        )

    def test_dirty_untracked_and_unpushed_lanes_are_kept(self) -> None:
        dirty = self.w.new_lane("dirty")
        self.w.commit(dirty)
        self.w.push(dirty, "claude/dirty")
        self.w.merged_pr(dirty, "claude/dirty", number=21)
        (dirty / "one.txt").write_text("changed\n", encoding="utf-8")
        untracked = self.w.new_lane("untracked")
        self.w.commit(untracked)
        self.w.push(untracked, "claude/untracked")
        self.w.merged_pr(untracked, "claude/untracked", number=22)
        (untracked / "new.txt").write_text("new\n", encoding="utf-8")
        unpushed = self.w.new_lane("unpushed")
        self.w.commit(unpushed)
        res = self.w.run("prune", "--apply", "--json")
        self.assertIn("uncommitted or untracked", res.row("claude-dirty")["reason"])
        self.assertIn("uncommitted or untracked", res.row("claude-untracked")["reason"])
        self.assertIn("on no remote ref", res.row("claude-unpushed")["reason"])
        for p in (dirty, untracked, unpushed):
            self.assertTrue(p.exists())
        self.assertFalse(res.has("worktree", "remove"))

    def test_ignored_build_output_does_not_keep_a_lane_but_ignored_local_state_does(
        self,
    ) -> None:
        exclude = self.w.trees["DealDex"] / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text("node_modules/\n.env\n", encoding="utf-8")
        built = self.w.new_lane("built")
        self.w.commit(built)
        self.w.push(built, "claude/built")
        self.w.merged_pr(built, "claude/built", number=23)
        (built / "node_modules" / "pkg").mkdir(parents=True)
        (built / "node_modules" / "pkg" / "index.js").write_text(
            "x\n", encoding="utf-8"
        )
        local = self.w.new_lane("local-state")
        self.w.commit(local)
        self.w.push(local, "claude/local-state")
        self.w.merged_pr(local, "claude/local-state", number=24)
        (local / ".env").write_text("NAME=value\n", encoding="utf-8")
        res = self.w.run("prune", "--apply", "--json")
        self.assertTrue(res.row("claude-built")["removed"], res.out)
        self.assertEqual(
            res.row("claude-local-state")["reason"], "ignored local state: .env"
        )
        self.assertTrue(local.exists())

    def test_ignored_local_state_is_named_and_refuses_a_retire(self) -> None:
        exclude = self.w.trees["DealDex"] / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text(".env\n*.sqlite\n__pycache__/\n", encoding="utf-8")
        lane = self.w.new_lane("envfile")
        self.w.commit(lane)
        self.w.push(lane, "claude/envfile")
        self.w.merged_pr(lane, "claude/envfile", number=27)
        (lane / ".env").write_text("LOCAL=1\n", encoding="utf-8")
        (lane / "data.sqlite").write_bytes(b"\0")
        (lane / "__pycache__").mkdir()
        (lane / "__pycache__" / "m.cpython-313.pyc").write_bytes(b"\0")
        row = self.w.run("prune", "--apply", "--json").row("claude-envfile")
        self.assertEqual(row["action"], "keep", row)
        self.assertIn(".env", row["reason"])
        self.assertIn("data.sqlite", row["reason"])
        self.assertNotIn("__pycache__", row["reason"])
        retire = self.w.run("retire", "envfile")
        self.assertEqual(retire.rc, 64, retire.err)
        self.assertIn(".env", retire.err)
        self.assertTrue((lane / ".env").exists())

    def test_the_ignored_state_reason_names_every_blocking_path(self) -> None:
        """OPS-1135:  a refusal that names only the first few ignored paths leaves the seat
        guessing which files are safe to delete by hand, so the reason lists all of them."""
        f = facts(ignored_local=["a.env", "b.db", "c.txt", "d.bin", "e.sqlite"])
        self.assertEqual(
            R.decide(f, prune=False),
            ("keep", "ignored local state: a.env, b.db, c.txt, d.bin, e.sqlite"),
        )

    def test_apply_rechecks_ignored_state_under_the_lock(self) -> None:
        lane = self.w.new_lane("late-env")
        self.w.commit(lane)
        self.w.push(lane, "claude/late-env")
        self.w.merged_pr(lane, "claude/late-env", number=25)
        seen: list[int] = []

        def late_env(a: list[str]) -> D.CmdResult | None:
            # the inspection's git status is clean; a .env appears before the re-check under the lock
            # (git prints `!!` lines only when it is asked to, with --ignored)
            if a[4:6] == ["status", "--porcelain"]:
                seen.append(1)
                if len(seen) == 2 and "--ignored" in a:
                    return D.CmdResult(0, "!! .env\n", "")
            return None

        res = self.w.run("prune", "--apply", "--json", override=late_env)
        row = res.row("claude-late-env")
        self.assertEqual(len(seen), 2, res.verbs)
        self.assertEqual(row["action"], "keep", row)
        self.assertIn("changed since it was inspected", row["reason"])
        self.assertFalse(res.has("worktree", "remove"))
        self.assertTrue(lane.exists())

    def test_squash_merged_with_the_remote_branch_deleted_is_covered_by_the_pr_head(
        self,
    ) -> None:
        lane = self.w.new_lane("squashed")
        self.w.commit(lane)
        self.w.push(lane, "claude/squashed")
        self.w.merged_pr(lane, "claude/squashed", number=31)
        self.w.git(
            ["push", "-q", "origin", "--delete", "claude/squashed"], lane
        )  # also drops the tracking ref
        self.assertEqual(
            self.w.git(["rev-list", "--count", "HEAD", "--not", "--remotes"], lane), "1"
        )
        res = self.w.run("prune", "--json")
        row = res.row("claude-squashed")
        self.assertEqual(row["action"], "remove", row)
        self.assertIn("HEAD is the PR head", row["reason"])

    def test_squash_merge_with_a_rewritten_head_is_covered_by_tree_equality(
        self,
    ) -> None:
        # The hard AFC-647 case: the PR was squash-merged, so its head is a commit that
        # never contained the lane's HEAD (the lane kept moving, or the head ref is simply
        # another sha), and the lane branch was never pushed anywhere live.  Neither the
        # PR head nor ancestry can vouch — only the identical tree on origin/main can.
        lane = self.w.new_lane("treefall")
        self.w.commit(lane)  # writes claude-treefall.txt with the lane's tree
        tree = self.w.trees["DealDex"]  # the integration tree, on main
        (tree / "claude-treefall.txt").write_text(
            "claude-treefall.txt\n", encoding="utf-8"
        )
        self.w.git(["add", "claude-treefall.txt"], tree)
        self.w.git(["commit", "-q", "-m", "squash of claude/treefall"], tree)
        self.w.git(["push", "-q", "origin", "main"], tree)
        squash_sha = self.w.git(["rev-parse", "HEAD"], tree)
        self.w.old_pr("claude/treefall", squash_sha, number=33, state="MERGED")
        res = self.w.run("prune", "--json")
        row = res.row("claude-treefall")
        self.assertEqual(row["action"], "remove", row)
        self.assertIn("tree is on origin/main", row["reason"])

    def test_a_merged_pr_name_alone_does_not_cover_an_unlanded_tree(self) -> None:
        # Same shape, but the lane's tree never landed: the stale-PR hold must win.
        lane = self.w.new_lane("unlanded")
        self.w.commit(lane)
        other = self.w.git(["rev-parse", "HEAD"], self.w.trees["DealDex"])
        self.w.old_pr("claude/unlanded", other, number=34, state="MERGED")
        res = self.w.run("prune", "--json")
        row = res.row("claude-unlanded")
        self.assertEqual(row["action"], "keep", row)
        self.assertIn("no merged or closed PR holds HEAD", row["reason"])

    # --- a lane published through the GitHub API (the server's publish helper), then squash-merged

    def _publish_as_pr(
        self, lane: Path, number: int, files: dict[str, str], revise: dict[str, str] | None = None
    ) -> str:
        """The PR's commits as the API publish helper makes them:  new commits on the lane's merge base, made in
        another clone (so no lane object is reused), reachable on origin only from refs/pull/<n>/head.  `revise`
        is a later review fix made on GitHub.  Returns the PR head sha."""
        clone = self.w.root / f"publisher-{number}"
        self.w.git(["clone", "-q", self.w.origins["DealDex"].as_uri(), str(clone)], self.w.root)
        base = self.w.git(["merge-base", "HEAD", "refs/remotes/origin/main"], lane)
        self.w.git(["checkout", "-q", base], clone)
        for step, batch in enumerate([files] + ([revise] if revise else [])):
            for name, text in batch.items():
                (clone / name).write_text(text, encoding="utf-8")
                self.w.git(["add", name], clone)
            self.w.git(["commit", "-q", "-m", f"published {number} step {step}"], clone)
        sha = self.w.git(["rev-parse", "HEAD"], clone)
        self.w.git(["push", "-q", "origin", f"HEAD:refs/pull/{number}/head"], clone)
        return sha

    def _land_on_moved_main(self, files: dict[str, str]) -> None:
        """origin/main moves on (another PR), then the squash commit lands on top of it."""
        tree = self.w.trees["DealDex"]
        (tree / "someone-else.txt").write_text("other work\n", encoding="utf-8")
        self.w.git(["add", "someone-else.txt"], tree)
        self.w.git(["commit", "-q", "-m", "another PR"], tree)
        for name, text in files.items():
            (tree / name).write_text(text, encoding="utf-8")
            self.w.git(["add", name], tree)
        self.w.git(["commit", "-q", "-m", "squash"], tree)
        self.w.git(["push", "-q", "origin", "main"], tree)

    def test_api_published_and_revised_pr_on_a_moved_main_is_covered_by_its_own_commit(self) -> None:
        # The live case (PRs 1494, 1523, 1613):  the lane's commit never reached GitHub, the PR was fixed on
        # GitHub after it, and main moved before the squash.  No head holds HEAD and no main tree equals it.
        lane = self.w.new_lane("published")
        self.w.commit(lane)
        mine = {"claude-published.txt": "claude-published.txt\n"}
        head = self._publish_as_pr(lane, 35, mine, revise={"review-fix.txt": "fix\n"})
        self._land_on_moved_main({**mine, "review-fix.txt": "fix\n"})
        self.w.old_pr("claude/published", head, number=35, state="MERGED")
        self.assertFalse(
            self.w.git(["rev-parse", "--verify", "-q", head + "^{commit}"], lane, check=False)
        )
        res = self.w.run("prune", "--json")
        row = res.row("claude-published")
        self.assertEqual(row["action"], "remove", row)
        self.assertIn("byte-identical in a commit of PR #35", row["reason"])
        self.assertTrue(res.has("fetch", "--no-tags", "--no-write-fetch-head"))
        # objects only: the fetch wrote no ref
        self.assertEqual(
            self.w.git(["for-each-ref", "--format=%(refname)", "refs/pull"], lane), ""
        )

    def test_retire_removes_an_api_published_lane(self) -> None:
        lane = self.w.new_lane("pubretire")
        self.w.commit(lane)
        mine = {"claude-pubretire.txt": "claude-pubretire.txt\n"}
        head = self._publish_as_pr(lane, 36, mine)
        self._land_on_moved_main(mine)
        self.w.old_pr("claude/pubretire", head, number=36, state="MERGED")
        res = self.w.run("retire", "pubretire", "--repo", "DealDex")
        self.assertEqual(res.rc, 0, res.err)
        self.assertFalse(lane.exists())

    def test_a_pr_head_already_here_is_not_fetched(self) -> None:
        lane = self.w.new_lane("prhere")
        self.w.commit(lane)
        mine = {"claude-prhere.txt": "claude-prhere.txt\n"}
        head = self._publish_as_pr(lane, 37, mine)
        self._land_on_moved_main(mine)
        self.w.git(["fetch", "-q", "origin", "refs/pull/37/head"], lane)
        self.w.old_pr("claude/prhere", head, number=37, state="MERGED")
        res = self.w.run("prune", "--json")
        self.assertEqual(res.row("claude-prhere")["action"], "remove")
        self.assertFalse(res.has("fetch"))

    def test_lane_content_in_no_pr_commit_is_kept(self) -> None:
        # The PR used the branch name, but none of its commits holds what the lane holds:  unpublished work.
        lane = self.w.new_lane("drifted")
        self.w.commit(lane)
        other = {"claude-drifted.txt": "something else\n"}
        head = self._publish_as_pr(lane, 38, other)
        self._land_on_moved_main(other)
        self.w.old_pr("claude/drifted", head, number=38, state="MERGED")
        row = self.w.run("prune", "--json").row("claude-drifted")
        self.assertEqual(row["action"], "keep", row)
        self.assertIn("no merged or closed PR holds HEAD", row["reason"])

    def test_a_partly_published_lane_is_kept(self) -> None:
        # One of the lane's two changed paths matches the PR; the other never went out.
        lane = self.w.new_lane("partial")
        self.w.commit(lane)
        self.w.commit(lane, "unsent.txt")
        mine = {"claude-partial.txt": "claude-partial.txt\n"}
        head = self._publish_as_pr(lane, 39, mine)
        self._land_on_moved_main(mine)
        self.w.old_pr("claude/partial", head, number=39, state="MERGED")
        row = self.w.run("prune", "--json").row("claude-partial")
        self.assertEqual(row["action"], "keep", row)

    def test_a_closed_unmerged_pr_with_the_content_is_not_landed(self) -> None:
        lane = self.w.new_lane("closedpr")
        self.w.commit(lane)
        mine = {"claude-closedpr.txt": "claude-closedpr.txt\n"}
        head = self._publish_as_pr(lane, 40, mine)
        self.w.old_pr("claude/closedpr", head, number=40, state="CLOSED")
        res = self.w.run("prune", "--json")
        row = res.row("claude-closedpr")
        self.assertEqual(row["action"], "keep", row)
        self.assertFalse(res.has("fetch"))

    def test_an_unfetchable_pr_head_keeps_the_lane(self) -> None:
        lane = self.w.new_lane("nopull")
        self.w.commit(lane)
        self.w.old_pr("claude/nopull", "d" * 40, number=42, state="MERGED")
        res = self.w.run("prune", "--json")
        row = res.row("claude-nopull")
        self.assertEqual(row["action"], "keep", row)
        self.assertTrue(res.has("fetch"))

    def test_an_out_of_range_pr_number_keeps_the_lane_without_a_refused_fetch(self) -> None:
        lane = self.w.new_lane("bignum")
        self.w.commit(lane)
        self.w.old_pr("claude/bignum", "d" * 40, number=12345678901, state="MERGED")
        res = self.w.run("prune", "--json")
        row = res.row("claude-bignum")
        self.assertEqual(row["action"], "keep", row)
        self.assertFalse(res.has("fetch"))

    def test_only_the_newest_merged_prs_on_a_reused_name_are_compared(self) -> None:
        lane = self.w.new_lane("reused")
        self.w.commit(lane)
        for n in (51, 52, 53):
            self.w.old_pr("claude/reused", "d" * 40, number=n, state="MERGED")
        res = self.w.run("prune", "--json")
        self.assertEqual(res.row("claude-reused")["action"], "keep")
        fetched = [v[-1] for v in res.verbs if v[:1] == ("fetch",)]
        self.assertEqual(fetched, ["refs/pull/53/head", "refs/pull/52/head"])

    def test_an_open_pr_keeps_the_lane(self) -> None:
        lane = self.w.new_lane("open")
        self.w.commit(lane)
        self.w.push(lane, "claude/open")
        self.w.merged_pr(lane, "claude/open", number=41, state="OPEN")
        self.assertEqual(
            self.w.run("prune", "--json").row("claude-open")["reason"], "PR #41 is open"
        )

    def test_upstream_deleted_on_origin_is_done_when_head_is_on_a_live_ref(
        self,
    ) -> None:
        lane = self.w.new_lane("gone")
        self.w.commit(lane)
        self.w.git(
            ["push", "-q", "origin", "HEAD:claude/gone-copy"], lane
        )  # the same commit on a live branch
        self.w.push(lane, "claude/gone")
        self.w.git(
            [
                "--git-dir",
                str(self.w.origins["DealDex"]),
                "update-ref",
                "-d",
                "refs/heads/claude/gone",
            ],
            self.w.root,
        )
        row = self.w.run("prune", "--json").row("claude-gone")
        self.assertEqual(row["action"], "remove", row)
        self.assertIn("upstream claude/gone deleted on origin", row["reason"])

    def test_work_only_on_the_deleted_upstreams_stale_local_ref_is_kept(self) -> None:
        lane = self.w.new_lane("stale-ref")
        self.w.commit(lane)
        self.w.push(lane, "claude/stale-ref")
        self.w.git(
            [
                "--git-dir",
                str(self.w.origins["DealDex"]),
                "update-ref",
                "-d",
                "refs/heads/claude/stale-ref",
            ],
            self.w.root,
        )  # gone on origin; refs/remotes/origin/... still local
        row = self.w.run("prune", "--apply", "--json").row("claude-stale-ref")
        self.assertEqual(row["action"], "keep", row)
        self.assertIn("stale local copy", row["reason"])
        self.assertTrue(lane.exists())

    def test_a_reused_slug_does_not_inherit_an_old_merged_pr(self) -> None:
        self.w.new_lane("reused")
        self.w.prs["Simple-With-Us/DealDex"].append(
            {
                "number": 55,
                "state": "MERGED",
                "headRefName": "claude/reused",
                "headRefOid": "c" * 40,
            }
        )
        row = self.w.run("prune", "--json").row("claude-reused")
        self.assertEqual(row["action"], "keep", row)
        self.assertIn("never pushed", row["reason"])

    def test_pushed_work_under_a_reused_slug_is_not_done_by_the_old_pr(self) -> None:
        work = self.w.new_lane("reused-work")
        self.w.commit(work)
        self.w.push(work, "claude/reused-work")
        # the old PR's head is a real local commit (today's origin/main) that does not contain HEAD
        self.w.old_pr(
            "claude/reused-work", self.w.git(["rev-parse", "HEAD~1"], work), number=6
        )
        row = self.w.run("prune", "--apply", "--json").row("claude-reused-work")
        self.assertEqual(row["action"], "keep", row)
        self.assertIn("not done", row["reason"])
        self.assertTrue(work.exists())

    def test_an_old_pr_whose_head_only_contains_main_is_not_done_evidence(self) -> None:
        # The old PR's head is a local commit on top of today's origin/main, so it "contains" a fresh lane's
        # HEAD.  But that lane has no commits of its own: the PR holds none of its work.
        first = self.w.new_lane("first")
        old_head = self.w.commit(first)
        self.w.push(first, "claude/first")
        again = self.w.new_lane("again")
        self.w.old_pr("claude/again", old_head, number=8, state="CLOSED")
        row = self.w.run("prune", "--json").row("claude-again")
        self.assertEqual(row["action"], "keep", row)
        self.assertIn("never pushed", row["reason"])
        self.assertTrue(again.exists())

    def delete_on_origin(self, branch: str) -> None:
        """Delete a branch on the bare origin only: the local remote-tracking ref stays, stale."""
        self.w.git(
            [
                "--git-dir",
                str(self.w.origins["DealDex"]),
                "update-ref",
                "-d",
                f"refs/heads/{branch}",
            ],
            self.w.root,
        )

    def test_no_stale_or_non_origin_tracking_ref_vouches_for_a_push(self) -> None:
        # Leaving out only the deleted upstream's own stale ref is not enough: the same commit can sit on a
        # second stale ref (pushed under another name, deleted too) or on another remote's ref.  Only a
        # branch that exists on origin now (git ls-remote) vouches.
        lane = self.w.new_lane("two-names")
        self.w.commit(lane)
        self.w.git(["push", "-q", "origin", "HEAD:claude/two-names-copy"], lane)
        self.w.push(lane, "claude/two-names")
        self.delete_on_origin("claude/two-names-copy")
        self.delete_on_origin("claude/two-names")
        tree = self.w.trees["DealDex"]
        for ref in (
            "refs/remotes/origin/claude/two-names-copy",
            "refs/remotes/origin/claude/two-names",
        ):
            self.assertTrue(self.w.git(["rev-parse", "--verify", "-q", ref], tree), ref)
        res = self.w.run("prune", "--apply", "--json")
        row = res.row("claude-two-names")
        self.assertEqual(row["action"], "keep", row)
        self.assertIn("1 commit on no remote ref", row["reason"])
        self.assertTrue(lane.exists())
        self.assertFalse(res.has("worktree", "remove"))
        self.assertFalse(res.has("branch", "-d"))
        self.assertTrue(
            self.w.git(
                ["rev-parse", "--verify", "-q", "refs/heads/claude/two-names"], tree
            )
        )
        # a peer remote that holds the commit (another lane, a scratch bare repo) never vouches either
        peer = self.w.root / "peer.git"
        self.w.git(["init", "-q", "--bare", str(peer)], self.w.root)
        self.w.git(["remote", "add", "peer", peer.as_uri()], tree)
        self.w.git(["push", "-q", "peer", "HEAD:refs/heads/copy"], lane)
        self.assertTrue(
            self.w.git(["rev-parse", "--verify", "-q", "refs/remotes/peer/copy"], tree)
        )
        row = self.w.run("prune", "--apply", "--json").row("claude-two-names")
        self.assertEqual(row["action"], "keep", row)
        self.assertTrue(lane.exists())

    def test_a_failed_ls_remote_never_vouches_for_a_push(self) -> None:
        # Without the live origin heads no branch proves HEAD is pushed (its local tracking ref may be
        # stale), so only origin/main or a PR holding HEAD can.
        lane = self.w.new_lane("blind")
        self.w.commit(lane)
        self.w.push(lane, "claude/blind")
        landed = self.w.new_lane("blind-main")
        self.w.commit(landed)
        self.w.push(landed, "claude/blind-main")
        self.w.git(["push", "-q", "origin", "HEAD:main"], landed)
        covered = self.w.new_lane("blind-pr")
        self.w.commit(covered)
        self.w.push(covered, "claude/blind-pr")
        self.w.merged_pr(covered, "claude/blind-pr", number=26)
        fail = lambda a: (
            D.CmdResult(128, "", "fatal: unable to access origin")
            if a[4:6] == ["ls-remote", "--heads"]
            else None
        )
        res = self.w.run("prune", "--json", override=fail)
        self.assertEqual(res.rc, 69)
        self.assertEqual(
            res.row("claude-blind")["reason"], "could not count unpushed commits"
        )
        self.assertEqual(res.row("claude-blind-main")["action"], "remove")
        self.assertEqual(res.row("claude-blind-pr")["action"], "remove")
        self.assertTrue(any("ls-remote" in e for e in res.json()["errors"]))

    def test_closed_pr_counts_as_done(self) -> None:
        lane = self.w.new_lane("closed")
        self.w.commit(lane)
        self.w.push(lane, "claude/closed")
        self.w.merged_pr(lane, "claude/closed", number=51, state="CLOSED")
        self.assertEqual(
            self.w.run("prune", "--json").row("claude-closed")["action"], "remove"
        )

    def test_recent_activity_keeps_a_merged_lane_in_prune_only(self) -> None:
        lane = self.w.new_lane("fresh")
        self.w.commit(lane)
        self.w.push(lane, "claude/fresh")
        self.w.merged_pr(lane, "claude/fresh", number=61)
        res = self.w.run("prune", "--json", clock=REAL_NOW)
        self.assertEqual(
            res.row("claude-fresh")["reason"], "active in the last 15 minutes"
        )

    def test_an_unused_lane_is_held_for_a_day(self) -> None:
        self.w.new_lane("unused")
        row = self.w.run("prune", "--json").row("claude-unused")
        self.assertEqual(row["action"], "keep")
        self.assertIn("never pushed", row["reason"])
        self.assertEqual(
            self.w.run("prune", "--json", clock=MUCH_LATER).row("claude-unused")[
                "action"
            ],
            "remove",
        )

    def test_main_moving_on_origin_does_not_make_a_fresh_lane_look_unpushed(
        self,
    ) -> None:
        # Main advances on origin from another clone, so its new tip is not an object here yet (no fetch).
        # The live-sha count drops that missing sha, but HEAD is in origin/main, which is never deleted or
        # rewound, so the unused lane is still pushed and goes after its 24-hour hold.
        lane = self.w.new_lane("idle")
        other = self.w.root / "other-clone"
        self.w.git(
            ["clone", "-q", self.w.origins["DealDex"].as_uri(), str(other)], self.w.root
        )
        (other / "later.txt").write_text("later\n", encoding="utf-8")
        self.w.git(["add", "later.txt"], other)
        self.w.git(["commit", "-q", "-m", "later"], other)
        self.w.git(["push", "-q", "origin", "HEAD:main"], other)
        new_tip = self.w.git(["rev-parse", "HEAD"], other)
        tree = self.w.trees["DealDex"]
        self.assertEqual(
            self.w.git(
                ["rev-parse", "--verify", "-q", new_tip + "^{commit}"],
                tree,
                check=False,
            ),
            "",
            "the new tip is an object here",
        )
        self.assertNotEqual(
            self.w.git(["rev-parse", "refs/remotes/origin/main"], tree), new_tip
        )
        row = self.w.run("prune", "--json", clock=MUCH_LATER).row("claude-idle")
        self.assertEqual(row["action"], "remove", row)
        self.assertTrue(lane.exists())

    def test_a_process_in_the_lane_or_a_failed_lsof_keeps_it(self) -> None:
        lane = self.w.new_lane("busy")
        self.w.commit(lane)
        self.w.push(lane, "claude/busy")
        self.w.merged_pr(lane, "claude/busy", number=71)
        own_pid, other_pid = 4242, 4242424
        # Control the caller pid so the self-pid exclusion is exercised
        # deterministically: the mock row with our own pid must be ignored,
        # while the other process inside the lane must keep it.
        self.w.lsof = lambda: D.CmdResult(
            0,
            f"p{own_pid}\nczsh\nn{lane}/sub\np{other_pid}\ncbash\nn{lane}/sub\n",
            "",
        )
        with unittest.mock.patch("os.getpid", return_value=own_pid):
            reason = self.w.run("prune", "--json").row("claude-busy")["reason"]
            self.assertIn(f"process {other_pid} (bash)", reason)
            self.assertNotIn(f"process {own_pid} (", reason)
            self.w.lsof = lambda: D.CmdResult(None, error="FileNotFoundError: lsof")
            res = self.w.run("prune", "--apply", "--json")
            self.assertEqual(res.rc, 69)
            self.assertIn("lsof failed", res.row("claude-busy")["reason"])
            self.assertTrue(lane.exists())

    def test_seat_scope(self) -> None:
        mine = self.w.new_lane("mine")
        theirs = self.w.new_lane("theirs", seat="CODEX")
        for lane, head, n in ((mine, "claude/mine", 81), (theirs, "codex/theirs", 82)):
            self.w.commit(lane)
            self.w.push(lane, head)
            self.w.merged_pr(lane, head, number=n)
        res = self.w.run("prune", "--json")
        names = [os.path.basename(r["path"]) for r in res.json()["lanes"]]
        self.assertEqual(names, ["claude-mine"])
        self.assertEqual(res.json()["others_not_considered"], 1)
        refused = self.w.run("prune", "--seat", "codex")
        self.assertEqual(refused.rc, 64)
        self.assertIn("not your seat", refused.err)
        self.assertEqual(self.w.run("prune", "--seat", "CLAUDE", "--json").rc, 0)
        other = self.w.run("prune", "--seat", "codex", "--all-seats", "--json")
        self.assertEqual(
            [os.path.basename(r["path"]) for r in other.json()["lanes"]],
            ["codex-theirs"],
        )
        both = self.w.run("prune", "--all-seats", "--json")
        self.assertEqual(
            sorted(os.path.basename(r["path"]) for r in both.json()["lanes"]),
            ["claude-mine", "codex-theirs"],
        )
        self.assertEqual(self.w.run("prune", env={"AGENT_SEAT": None}).rc, 64)
        self.assertEqual(self.w.run("prune", "--seat", "nobody").rc, 64)

    def test_repo_filter_and_review_checkouts(self) -> None:
        st = self.w.new_lane("elsewhere", repo="Socratic-Trade")
        self.w.commit(st)
        self.w.push(st, "claude/elsewhere")
        self.w.merged_pr(st, "claude/elsewhere", number=91, repo="Socratic-Trade")
        gh = lambda a: D.CmdResult(
            0,
            json.dumps(
                {
                    "headRefOid": SHAS["pr"],
                    "headRefName": "prbranch",
                    "state": "OPEN",
                    "isCrossRepository": False,
                }
            ),
            "",
        )
        made = self.w.run(
            "new",
            "DealDex",
            "--review",
            "--pr",
            "7",
            clock=REAL_NOW,
            override=lambda a: gh(a) if a[0] == "gh" else None,
        )
        self.assertEqual(made.rc, 0, made.err)
        self.w.prs["Simple-With-Us/DealDex"].append(
            {
                "number": 7,
                "state": "OPEN",
                "headRefName": "prbranch",
                "headRefOid": SHAS["pr"],
            }
        )
        res = self.w.run("prune", "--repo", "dealdex", "--json")
        self.assertEqual(
            [os.path.basename(r["path"]) for r in res.json()["lanes"]], ["review-pr-7"]
        )
        self.assertEqual(
            res.row("review-pr-7")["reason"], "review checkout of an open PR"
        )
        self.w.prs["Simple-With-Us/DealDex"][-1]["state"] = "MERGED"
        self.assertEqual(
            self.w.run("prune", "--repo", "DD", "--json").row("review-pr-7")["action"],
            "remove",
        )
        self.assertEqual(
            self.w.run("prune", "--repo", "ST", "--json").row("claude-elsewhere")[
                "action"
            ],
            "remove",
        )

    def test_a_failed_remove_is_exit_69_and_reported(self) -> None:
        lane = self.w.new_lane("stuck")
        self.w.commit(lane)
        self.w.push(lane, "claude/stuck")
        self.w.merged_pr(lane, "claude/stuck", number=101)
        fail = lambda a: (
            D.CmdResult(128, "", "fatal: simulated refusal")
            if a[4:6] == ["worktree", "remove"]
            else None
        )
        res = self.w.run("prune", "--apply", "--json", override=fail)
        self.assertEqual(res.rc, 69)
        self.assertEqual(res.row("claude-stuck")["action"], "error")
        self.assertTrue(lane.exists())

    def test_worktree_prune_runs_only_for_own_stale_entries_and_never_with_a_dangling_link(
        self,
    ) -> None:
        done = self.w.new_lane("done")
        self.w.commit(done)
        self.w.push(done, "claude/done")
        self.w.merged_pr(done, "claude/done", number=111)
        stale = self.w.new_lane("stale")
        shutil.rmtree(
            stale
        )  # the folder vanished (this test simulates it; the tool never does)
        (self.w.lanes / "Gone").symlink_to(self.w.root / "no-such-disk")
        res = self.w.run("prune", "--apply", "--json")
        self.assertTrue(res.row("claude-done")["removed"])
        self.assertEqual(
            res.row("claude-stale")["reason"],
            "folder is missing (git lists it as prunable)",
        )
        self.assertFalse(res.has("worktree", "prune"))
        self.assertTrue(any("PRUNE-SKIPPED" in n for n in res.json()["notes"]))
        (self.w.lanes / "Gone").unlink()
        again = self.w.new_lane("done2")
        self.w.commit(again)
        self.w.push(again, "claude/done2")
        self.w.merged_pr(again, "claude/done2", number=112)
        res2 = self.w.run("prune", "--apply", "--json")
        self.assertTrue(res2.has("worktree", "prune"))
        self.assertNotIn(str(stale), self.w.worktree_paths())

    def test_the_integration_tree_is_never_a_row(self) -> None:
        res = self.w.run("prune", "--all-seats", "--json")
        self.assertEqual(res.rc, 0, res.err)
        for r in res.json()["lanes"]:
            self.assertNotIn("/Code/", r["path"])

    def test_text_table(self) -> None:
        lane = self.w.new_lane("table")
        self.w.commit(lane)
        res = self.w.run("prune")
        self.assertEqual(res.rc, 0, res.err)
        self.assertIn("DECISION", res.out)
        self.assertIn("claude-table", res.out)
        self.assertIn("Dry run: nothing changed", res.out)


class MergeReceiptTests(WorldCase):
    repo = "Simple-With-Us/DealDex"
    branch = "claude/squash-receipt"

    def setUp(self) -> None:
        super().setUp()
        self.receipts = self.w.home / ".local/state/hoghunter/commit-audit/merges"
        self.receipts.mkdir(parents=True, mode=0o700)
        self.receipts.chmod(0o700)
        self.tree = self.w.trees["DealDex"]
        self.base = self.w.git(["rev-parse", "HEAD"], self.tree)
        self.lane = self.w.new_lane("squash-receipt")
        self.head = self.w.commit(self.lane)
        self.w.git(["merge", "--squash", self.branch], self.tree)
        self.w.git(["commit", "-qm", "land changes"], self.tree)
        self.w.git(["push", "-q", "origin", "main"], self.tree)
        self.w.old_pr(self.branch, self.head, number=52)
        self.pr = self.w.prs[self.repo][-1]
        self.pr["baseRefOid"] = self.base
        key = hashlib.sha256(f"DealDex\0{self.branch}\0{self.head}".encode()).hexdigest()
        self.receipt = self.receipts / (key + ".json")

    def retire(self, *args: str, origin: str | None = None, override=None) -> Result:
        def commands(argv: list[str]) -> D.CmdResult | None:
            if argv[-3:] == ["config", "--get", "remote.origin.url"]:
                return D.CmdResult(0, origin or f"https://github.com/{self.repo}.git", "")
            return override(argv) if override else None

        return self.w.run("retire", str(self.lane), *args, override=commands)

    def assert_kept_branch(self, result: Result) -> None:
        self.assertEqual(result.rc, 0, result.err)
        self.assertFalse(self.lane.exists())
        self.assertIn("branch kept", result.err)
        self.assertEqual(self.w.git(["rev-parse", self.branch], self.tree), self.head)

    def relay_queries(self, result: Result) -> list[dict]:
        return [
            json.loads(argv[4]) for argv in result.verbs
            if argv[:3] == ("simple-git", "call", "gr_wf_pr_list_page")
        ]

    def test_receipt_records_exact_pr_after_removal_and_branch_delete_refusal(self) -> None:
        dry = self.retire("--dry-run")
        self.assertEqual(dry.rc, 0, dry.err)
        self.assertTrue(self.lane.exists())
        self.assertFalse(self.receipt.exists())
        result = self.retire()
        self.assert_kept_branch(result)
        self.assertEqual(self.relay_queries(result), self.relay_queries(dry))
        self.assertEqual(self.receipt.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(self.receipt.read_text()), {
            "repo": "DealDex",
            "branch": self.branch,
            "local_head": self.head,
            "pr": 52,
            "head_sha": self.head,
            "base_sha": self.base,
            "base_ref": "main",
            "merged_at": "2026-11-06T00:00:00Z",
        })

    def test_different_pr_head_requires_identical_local_trees(self) -> None:
        local_tree = self.w.git(["rev-parse", "HEAD^{tree}"], self.lane)
        self.pr["headRefOid"] = self.w.git(
            ["commit-tree", local_tree, "-p", self.base, "-m", "published through API"], self.tree
        )
        self.assertNotEqual(self.pr["headRefOid"], self.head)
        self.assert_kept_branch(self.retire())
        self.assertEqual(json.loads(self.receipt.read_text())["head_sha"], self.pr["headRefOid"])

    def test_deleted_branch_has_no_receipt(self) -> None:
        self.w.git(["merge", "--no-ff", "-m", "preserve branch history", self.branch], self.tree)
        result = self.retire()
        self.assertEqual(result.rc, 0, result.err)
        self.assertIn("deleted branch", result.err)
        self.assertFalse(self.lane.exists())
        self.assertFalse(self.receipt.exists())

    def test_unavailable_pr_head_object_is_not_fetched_for_receipt(self) -> None:
        self.pr["headRefOid"] = "d" * 40
        result = self.retire()
        self.assert_kept_branch(result)
        self.assertFalse(self.receipt.exists())
        self.assertFalse(result.has("fetch"))

    def test_landed_local_tree_does_not_make_another_pr_tree_equal(self) -> None:
        self.pr["headRefOid"] = self.base
        self.assert_kept_branch(self.retire())
        self.assertFalse(self.receipt.exists())

    def test_truncated_bulk_uses_the_same_owner_exact_name_relay_lookup(self) -> None:
        for n in range(50):
            self.w.old_pr("claude/other", self.base, number=100 + n)
        with unittest.mock.patch.object(R, "RELAY_MAX_PAGES", 1):
            result = self.retire()
        self.assert_kept_branch(result)
        self.assertTrue(self.receipt.exists())
        self.assertEqual([q.get("head") for q in self.relay_queries(result)], [None, self.branch])

    def test_incomplete_exact_name_lookup_cannot_issue_receipt(self) -> None:
        for n in range(50):
            self.w.old_pr("claude/other", self.base, number=100 + n)

        def incomplete(argv):
            if (
                argv[:3] == ["simple-git", "call", "gr_wf_pr_list_page"]
                and "head" in json.loads(argv[4])
            ):
                payload = json.loads(self.w.relay(argv).out)
                payload["structured"]["has_more"] = True
                return D.CmdResult(0, json.dumps(payload), "")
            return None

        with unittest.mock.patch.object(R, "RELAY_MAX_PAGES", 1):
            self.assert_kept_branch(self.retire(override=incomplete))
        self.assertFalse(self.receipt.exists())

    def test_open_pr_on_the_branch_keeps_worktree_and_writes_nothing(self) -> None:
        self.w.old_pr(self.branch, self.base, 53, state="OPEN")
        result = self.retire()
        self.assertEqual(result.rc, 64, result.err)
        self.assertTrue(self.lane.exists())
        self.assertFalse(self.receipt.exists())

    def test_closed_pr_without_merge_can_keep_branch_but_cannot_issue_receipt(self) -> None:
        self.pr["state"] = "CLOSED"
        self.assert_kept_branch(self.retire())
        self.assertFalse(self.receipt.exists())

    def test_a_merged_pr_for_the_same_head_under_another_name_cannot_issue_receipt(self) -> None:
        self.pr["headRefName"] = "claude/other"
        self.assert_kept_branch(self.retire())
        self.assertFalse(self.receipt.exists())

    def test_local_worktree_retirement_does_not_issue_receipt_when_relay_is_down(self) -> None:
        def relay_down(argv):
            return D.CmdResult(1, "", "relay unavailable") if argv[0] == "simple-git" else None

        result = self.retire(override=relay_down)
        self.assert_kept_branch(result)
        self.assertIn("relay PR lookup unavailable; local evidence", result.err)
        self.assertFalse(self.receipt.exists())

    def test_wrong_base_name_cannot_issue_receipt(self) -> None:
        self.pr["baseRefName"] = "release"
        self.assert_kept_branch(self.retire())
        self.assertFalse(self.receipt.exists())

    def test_malformed_merge_timestamp_cannot_issue_receipt(self) -> None:
        self.pr["mergedAt"] = "2026-02-31T00:00:00Z"
        self.assert_kept_branch(self.retire())
        self.assertFalse(self.receipt.exists())

    def test_missing_base_sha_cannot_issue_receipt(self) -> None:
        self.pr["baseRefOid"] = None
        self.assert_kept_branch(self.retire())
        self.assertFalse(self.receipt.exists())

    def test_registered_repository_is_required_for_receipt(self) -> None:
        fixture = self.w.prs[self.repo]
        self.w.prs["Elsewhere/DealDex"] = fixture
        self.assert_kept_branch(self.retire(origin="https://github.com/Elsewhere/DealDex.git"))
        self.assertFalse(self.receipt.exists())

    def test_missing_receipt_directory_is_never_created(self) -> None:
        self.receipts.rmdir()
        self.assert_kept_branch(self.retire())
        self.assertFalse(self.receipts.exists())

    def test_receipt_does_not_traverse_a_symlinked_ancestor(self) -> None:
        audit = self.receipts.parent
        moved = audit.with_name("elsewhere")
        audit.rename(moved)
        audit.symlink_to(moved)
        self.assert_kept_branch(self.retire())
        self.assertFalse(self.receipt.exists())

    def test_nonprivate_receipt_directory_is_ignored(self) -> None:
        self.receipts.chmod(0o755)
        self.assert_kept_branch(self.retire())
        self.assertFalse(self.receipt.exists())

    def test_atomic_write_failure_keeps_branch_and_cleans_temporary_file(self) -> None:
        with unittest.mock.patch.object(R.os, "replace", side_effect=OSError("test failure")):
            self.assert_kept_branch(self.retire())
        self.assertEqual(list(self.receipts.iterdir()), [])


class RetireTests(WorldCase):
    def merged(self, slug: str, n: int, repo: str = "DealDex") -> Path:
        lane = self.w.new_lane(slug, repo=repo)
        self.w.commit(lane)
        self.w.push(lane, f"claude/{slug}")
        self.w.merged_pr(lane, f"claude/{slug}", number=n, repo=repo)
        return lane

    def test_retire_by_slug_removes_even_when_fresh(self) -> None:
        lane = self.merged("finished", 201)
        res = self.w.run("retire", "finished", clock=REAL_NOW)
        self.assertEqual(res.rc, 0, res.err)
        self.assertFalse(lane.exists())
        self.assertEqual(res.out.strip(), str(lane))

    def test_retire_by_path_and_dry_run(self) -> None:
        lane = self.merged("bypath", 202)
        dry = self.w.run("retire", str(lane), "--dry-run")
        self.assertEqual(dry.rc, 0, dry.err)
        self.assertTrue(lane.exists())
        self.assertIn("Would remove", dry.err)
        self.assertEqual(self.w.run("retire", str(lane)).rc, 0)
        self.assertFalse(lane.exists())

    # A lane whose edits went out through the GitHub API (gr_wf_files_put) keeps them as uncommitted files.
    def publish(self, files: dict[str, str]) -> None:
        tree = self.w.trees["DealDex"]
        for name, text in files.items():
            (tree / name).write_text(text, encoding="utf-8")
            self.w.git(["add", name], tree)
        self.w.git(["commit", "-q", "-m", "published"], tree)
        self.w.git(["push", "-q", "origin", "HEAD:main"], tree)

    def api_lane(self, slug: str, files: dict[str, str], same: dict[str, str]) -> Path:
        """A lane with `files` written in it, while origin/main got `same` (the published copy)."""
        lane = self.w.new_lane(slug)
        for name, text in files.items():
            (lane / name).write_text(text, encoding="utf-8")
        self.publish(same)
        return lane

    def test_retire_accepts_a_tracked_edit_identical_to_origin_main(self) -> None:
        edit = {"one.txt": "published\n"}
        lane = self.api_lane("apitracked", edit, edit)
        res = self.w.run("retire", "apitracked")
        self.assertEqual(res.rc, 0, res.err)
        self.assertFalse(lane.exists())
        self.assertFalse(any("--force" in v or "-D" in v for v in res.verbs))

    def test_retire_accepts_an_untracked_file_identical_to_origin_main(self) -> None:
        new = {"docs/new.md": "published\n"}
        lane = self.w.new_lane("apiuntracked")
        (lane / "docs").mkdir()
        (lane / "docs" / "new.md").write_text("published\n", encoding="utf-8")
        (self.w.trees["DealDex"] / "docs").mkdir()
        self.publish(new)
        res = self.w.run("retire", "apiuntracked")
        self.assertEqual(res.rc, 0, res.err)
        self.assertFalse(lane.exists())

    def test_one_differing_file_keeps_the_lane_and_restores_nothing(self) -> None:
        lane = self.api_lane(
            "apimixed",
            {"one.txt": "published\n", "new.txt": "published\n", "two.txt": "mine\n"},
            {"one.txt": "published\n", "new.txt": "published\n", "two.txt": "theirs\n"},
        )
        res = self.w.run("retire", "apimixed")
        self.assertEqual(res.rc, 64)
        self.assertIn("1 uncommitted or untracked file", res.err)
        self.assertEqual((lane / "one.txt").read_text(encoding="utf-8"), "published\n")
        self.assertEqual((lane / "new.txt").read_text(encoding="utf-8"), "published\n")
        self.assertEqual((lane / "two.txt").read_text(encoding="utf-8"), "mine\n")
        self.assertFalse(res.has("worktree", "remove"))

    def test_a_deletion_or_staged_change_is_never_published(self) -> None:
        lane = self.api_lane("apidelete", {}, {"one.txt": "published\n"})
        (lane / "two.txt").unlink()
        res = self.w.run("retire", "apidelete")
        self.assertEqual(res.rc, 64)
        self.assertIn("uncommitted or untracked", res.err)
        self.assertFalse((lane / "two.txt").exists())
        self.assertFalse(res.has("worktree", "remove"))
        staged = self.api_lane("apistaged", {"one.txt": "again\n"}, {"one.txt": "again\n"})
        self.w.git(["add", "one.txt"], staged)
        res = self.w.run("retire", "apistaged")
        self.assertEqual(res.rc, 64)
        self.assertTrue(staged.exists())

    def test_identical_files_do_not_count_when_head_is_not_merged(self) -> None:
        lane = self.w.new_lane("apiunmerged")
        self.w.commit(lane)  # a local commit that is on no remote ref
        (lane / "one.txt").write_text("published\n", encoding="utf-8")
        self.publish({"one.txt": "published\n"})
        res = self.w.run("retire", "apiunmerged")
        self.assertEqual(res.rc, 64)
        self.assertTrue(lane.exists())
        self.assertEqual((lane / "one.txt").read_text(encoding="utf-8"), "published\n")

    def test_retire_refuses_what_is_not_removable(self) -> None:
        lane = self.w.new_lane("busywork")
        self.w.commit(lane)
        res = self.w.run("retire", "busywork")
        self.assertEqual(res.rc, 64)
        self.assertIn("on no remote ref", res.err)
        self.assertTrue(lane.exists())

    # --- AFC-696: the relay refuses or is unreachable, so only the lane's own git state can vouch

    @staticmethod
    def _relay_down(a: list[str]) -> D.CmdResult | None:
        return D.CmdResult(1, "", "relay_refused seat_policy") if a[0] == "simple-git" else None

    def test_relay_refused_and_a_zero_work_lane_retires_on_local_evidence(self) -> None:
        lane = self.w.new_lane("zerowork")
        res = self.w.run("retire", "zerowork", override=self._relay_down)
        self.assertEqual(res.rc, 0, res.err)
        self.assertFalse(lane.exists())
        self.assertIn("relay PR lookup unavailable; local evidence", res.err)
        self.assertIn("zero diff", res.err)

    def test_relay_refused_and_work_already_on_main_retires_naming_the_evidence(self) -> None:
        lane = self.w.new_lane("landedloc")
        self.w.commit(lane)
        tree = self.w.trees["DealDex"]
        (tree / "claude-landedloc.txt").write_text("claude-landedloc.txt\n", encoding="utf-8")
        self.w.git(["add", "claude-landedloc.txt"], tree)
        self.w.git(["commit", "-q", "-m", "squash"], tree)
        (tree / "later.txt").write_text("later\n", encoding="utf-8")
        self.w.git(["add", "later.txt"], tree)
        self.w.git(["commit", "-q", "-m", "moved on"], tree)
        self.w.git(["push", "-q", "origin", "main"], tree)
        self.w.git(["fetch", "-q", "origin"], lane)
        res = self.w.run("retire", "landedloc", override=self._relay_down)
        self.assertEqual(res.rc, 0, res.err)
        self.assertFalse(lane.exists())
        self.assertIn("byte-identical on origin/main", res.err)

    def test_relay_refused_and_unmerged_work_refuses(self) -> None:
        lane = self.w.new_lane("realwork")
        self.w.commit(lane)
        res = self.w.run("retire", "realwork", override=self._relay_down)
        self.assertEqual(res.rc, 69)
        self.assertIn("PR lookup failed (relay)", res.err)
        self.assertTrue(lane.exists())

    def test_relay_refused_and_only_the_tree_landed_signature_retires(self) -> None:
        # main squashes the lane's change and then edits the same path again, so neither "zero diff" nor
        # "byte-identical at the tip" can hold: only HEAD's tree equalling a recent main commit proves it.
        lane = self.w.new_lane("treeonly")
        self.w.commit(lane)
        tree = self.w.trees["DealDex"]
        name = "claude-treeonly.txt"
        (tree / name).write_text(name + "\n", encoding="utf-8")
        self.w.git(["add", name], tree)
        self.w.git(["commit", "-q", "-m", "squash"], tree)
        (tree / name).write_text("edited later\n", encoding="utf-8")
        self.w.git(["add", name], tree)
        self.w.git(["commit", "-q", "-m", "edited again"], tree)
        self.w.git(["push", "-q", "origin", "main"], tree)
        self.w.git(["fetch", "-q", "origin"], lane)
        res = self.w.run("retire", "treeonly", override=self._relay_down)
        self.assertEqual(res.rc, 0, res.err)
        self.assertFalse(lane.exists())
        self.assertIn("squash-merged", res.err)
        self.assertNotIn("byte-identical", res.err)

    def test_relay_refused_never_retires_a_lane_whose_branch_is_live_on_origin(self) -> None:
        # Net-zero diff with a live upstream and an OPEN PR: relay up keeps it ("PR #41 is open"), and relay
        # down must not be more permissive, because the relay cannot say whether a PR exists.
        lane = self.w.new_lane("opendown")
        self.w.commit(lane)
        self.w.git(["revert", "--no-edit", "HEAD"], lane)
        self.w.push(lane, "claude/opendown")
        self.w.merged_pr(lane, "claude/opendown", number=41, state="OPEN")
        up = self.w.run("retire", "opendown")
        self.assertEqual(up.rc, 64)
        self.assertIn("PR #41 is open", up.err)
        down = self.w.run("retire", "opendown", override=self._relay_down)
        self.assertEqual(down.rc, 64, down.err)
        self.assertIn("branch live on origin may have an open PR", down.err)
        self.assertTrue(lane.exists())
        pruned = self.w.run("prune", "--json", override=self._relay_down)
        self.assertEqual(pruned.row("claude-opendown")["action"], "keep")

    def test_relay_refused_keeps_a_detached_head_lane(self) -> None:
        # A detached HEAD has no branch or upstream name to check against origin, and an open PR can still
        # match it by commit OID, so liveness is unknown and the relay-down fallback must keep it.
        lane = self.w.new_lane("detachedown")
        self.w.git(["checkout", "-q", "--detach"], lane)
        down = self.w.run("retire", "detachedown", override=self._relay_down)
        self.assertEqual(down.rc, 64, down.err)
        self.assertIn("branch live on origin may have an open PR", down.err)
        self.assertTrue(lane.exists())

    def test_relay_refused_still_fails_closed_for_a_review_checkout(self) -> None:
        gh = lambda a: D.CmdResult(
            0,
            json.dumps(
                {
                    "headRefOid": SHAS["pr"],
                    "headRefName": "prbranch",
                    "state": "OPEN",
                    "isCrossRepository": False,
                }
            ),
            "",
        )
        made = self.w.run(
            "new",
            "DealDex",
            "--review",
            "--pr",
            "7",
            clock=REAL_NOW,
            override=lambda a: gh(a) if a[0] == "gh" else None,
        )
        self.assertEqual(made.rc, 0, made.err)
        res = self.w.run("retire", made.out.strip(), override=self._relay_down)
        self.assertEqual(res.rc, 69, res.err)
        self.assertIn("PR lookup failed (relay)", res.err)
        self.assertTrue(Path(made.out.strip()).exists())

    def test_retire_refuses_another_seats_lane_and_unknown_or_ambiguous_slugs(
        self,
    ) -> None:
        theirs = self.w.new_lane("peer", seat="CODEX")
        res = self.w.run("retire", str(theirs))
        self.assertEqual(res.rc, 64)
        self.assertIn("not CLAUDE", res.err)
        self.assertEqual(self.w.run("retire", "nothing-here").rc, 64)
        self.merged("twin", 301)
        self.merged("twin", 302, repo="Socratic-Trade")
        amb = self.w.run("retire", "twin")
        self.assertEqual(amb.rc, 64)
        self.assertIn("more than one lane", amb.err)
        self.assertEqual(self.w.run("retire", "twin", "--repo", "ST").rc, 0)
        self.assertEqual(self.w.run("retire", "/etc").rc, 64)
        self.assertEqual(self.w.run("retire", str(self.w.trees["DealDex"])).rc, 64)

    def test_retire_needs_agent_seat(self) -> None:
        self.merged("noseat", 401)
        self.assertEqual(
            self.w.run("retire", "noseat", env={"AGENT_SEAT": None}).rc, 64
        )


class OwnerRepoTests(unittest.TestCase):
    """_owner_repo: the remote's repo in the registry's spelling when they are the same repo."""

    def owner_repo(self, url: str | None, known: str) -> str | None:
        app = types.SimpleNamespace(owner_repo=known)

        def run(argv: list[str], cwd: Path | None = None) -> D.CmdResult:
            return D.CmdResult(0, url, "") if url is not None else D.CmdResult(1, "", "")

        return R._owner_repo(run, app, Path("."))[0]  # type: ignore[arg-type]

    def test_the_same_repo_in_another_case_uses_the_registry_spelling(self) -> None:
        for url in (
            "https://github.com/simple-with-us/AI-Fleet-Coordinator.git",
            "git@github.com:SIMPLE-WITH-US/ai-fleet-coordinator.git",
            "https://github.com/Simple-With-Us/AI-Fleet-Coordinator",
        ):
            self.assertEqual(
                self.owner_repo(url, "Simple-With-Us/AI-Fleet-Coordinator"),
                "Simple-With-Us/AI-Fleet-Coordinator",
                url,
            )

    def test_a_remote_naming_another_repo_keeps_its_own_name(self) -> None:
        self.assertEqual(
            self.owner_repo("https://github.com/someone/DealDex.git", "Simple-With-Us/DealDex"),
            "someone/DealDex",
        )

    def test_no_usable_remote_falls_back_to_the_registry(self) -> None:
        self.assertEqual(self.owner_repo(None, "Simple-With-Us/DealDex"), "Simple-With-Us/DealDex")
        self.assertEqual(
            self.owner_repo("file:///tmp/origin.git", "Simple-With-Us/DealDex"),
            "Simple-With-Us/DealDex",
        )

    def test_a_remote_with_no_registry_spelling_is_used_as_is(self) -> None:
        self.assertEqual(
            self.owner_repo("https://github.com/simple-with-us/X.git", ""), "simple-with-us/X"
        )


class ParserTests(unittest.TestCase):
    def test_usage_errors_are_64(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(
            K.main(
                ["prune", "--bogus"],
                env={"HOME": "/nonexistent"},
                stdout=out,
                stderr=err,
            ),
            64,
        )
        self.assertEqual(
            K.main(["retire"], env={"HOME": "/nonexistent"}, stdout=out, stderr=err), 64
        )

    def test_help_lists_the_new_commands(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        K.main(["--help"], env={"HOME": "/nonexistent"}, stdout=out, stderr=err)
        self.assertIn("retire", out.getvalue())
        self.assertIn("prune", out.getvalue())



class RelayBranchCheckTests(unittest.TestCase):
    """The live-branch check reads the relay (https, the seat's bearer) before it tries ssh `git ls-remote`."""

    REPO = "Simple-With-Us/Example"
    SHA_A = "a" * 40
    SHA_B = "b" * 40

    @staticmethod
    def _q(page: int = 1, per_page: int = 50, repo: str = "Simple-With-Us/Example") -> list[str]:
        return [
            "call",
            "gr_wf_branches",
            "--args-json",
            json.dumps({"repo": repo, "per_page": per_page, "page": page}),
            "--json",
        ]

    def test_allowlist_takes_only_the_bounded_branch_page(self) -> None:
        self.assertEqual(R.check_allowed(["simple-git", *self._q()]), R._CAPS["relay"])
        for bad in (self._q(per_page=100), self._q(page=0), self._q(page=R.RELAY_BRANCH_PAGES + 1), self._q(repo="not a repo")):
            with self.assertRaises(K.CommandRefused):
                R.check_allowed(["simple-git", *bad])
        with self.assertRaises(K.CommandRefused):
            R.check_allowed(["simple-git", "call", "gr_wf_branches", "--args-json", '{"repo":"a/b","per_page":50,"page":1,"x":1}', "--json"])

    def _runner(self, pages: list, ssh_ok: bool = False):
        calls: list[list[str]] = []

        def run(argv, cwd=None):
            calls.append(list(argv))
            if argv[0] == "simple-git":
                page = json.loads(argv[argv.index("--args-json") + 1])["page"]
                got = pages[page - 1] if page - 1 < len(pages) else None
                if got is None:
                    return D.CmdResult(1, "", "relay refused")
                return D.CmdResult(0, json.dumps({"structured": got}), "")
            if argv[:3] == ["git", "ls-remote", "--heads"]:
                if ssh_ok:
                    return D.CmdResult(0, f"{self.SHA_B}\trefs/heads/viassh\n", "")
                return D.CmdResult(128, "", "Permission denied (publickey)")
            raise AssertionError(argv)

        return run, calls

    def test_relay_pages_are_merged(self) -> None:
        pages = [
            {"branches": [{"name": "main", "sha": self.SHA_A}], "has_more": True},
            {"branches": [{"name": "feat/x", "sha": self.SHA_B}], "has_more": False},
        ]
        run, calls = self._runner(pages)
        heads = R._remote_heads(run, Path("."), self.REPO)
        self.assertEqual(heads, {"main": self.SHA_A, "feat/x": self.SHA_B})
        self.assertFalse(any(c[0] == "git" for c in calls))

    def test_relay_failure_falls_back_to_ssh_then_fails_closed(self) -> None:
        run, _ = self._runner([None], ssh_ok=True)
        self.assertEqual(R._remote_heads(run, Path("."), self.REPO), {"viassh": self.SHA_B})
        run, _ = self._runner([None], ssh_ok=False)
        self.assertIsNone(R._remote_heads(run, Path("."), self.REPO))

    def test_missing_has_more_and_expired_budget_are_no_answer(self) -> None:
        run, _ = self._runner([{"branches": [{"name": "x", "sha": self.SHA_A}]}])
        self.assertIsNone(R._relay_heads(run, self.REPO, Path(".")))
        run, calls = self._runner([{"branches": [], "has_more": False}])
        with unittest.mock.patch.object(R, "RELAY_BRANCH_BUDGET", -1.0):
            self.assertIsNone(R._relay_heads(run, self.REPO, Path(".")))
        self.assertEqual(calls, [])

    def test_malformed_or_unbounded_relay_list_is_no_answer(self) -> None:
        bad_row = [{"branches": [{"name": "x", "sha": "nope"}], "has_more": False}]
        run, _ = self._runner(bad_row)
        self.assertIsNone(R._relay_heads(run, self.REPO, Path(".")))
        endless = [{"branches": [{"name": f"b{i}", "sha": self.SHA_A}], "has_more": True} for i in range(R.RELAY_BRANCH_PAGES)]
        run, _ = self._runner(endless)
        self.assertIsNone(R._relay_heads(run, self.REPO, Path(".")))


if __name__ == "__main__":
    unittest.main()
