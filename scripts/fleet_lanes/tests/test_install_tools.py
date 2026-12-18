"""install_tools tests: merge shapes, safe writes, plan purity, and the proof that verify catches a broken install.

    cd scripts && python3 -m unittest fleet_lanes.tests.test_install_tools -v

Everything runs against a fake home inside a TemporaryDirectory; the real home is never read or
written, and no test passes a real path to apply or verify.  Config fixtures copy the SHAPES of the
real hooks files (key names and nesting) with dummy commands.  The verify tests run real
subprocesses through the installed shim, so they prove the same path a platform uses; they use a
generous timeout because the machine running them may be loaded.
"""

from __future__ import annotations

import ast
import concurrent.futures
import contextlib
import copy
import errno
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fleet_lanes import guard as G
from fleet_lanes import install_tools as T
from fleet_lanes import lane_guard_hook as H
from fleet_lanes.tests import fixtures_guard as F
from fleet_lanes.tests import hermetic

SCRIPTS_DIR = Path(__file__).resolve().parents[2]
REAL_PKG = SCRIPTS_DIR / "fleet_lanes"
REGISTRY_FILE = SCRIPTS_DIR.parent / "fleet-apps.json"
SHA = "0123456789abcdef0123456789abcdef01234567"
SHA2 = "fedcba9876543210fedcba9876543210fedcba98"
TIMEOUT = 90.0
STAMP = 1_790_000_000.0  # a fixed clock for backup names
# The minimal-PATH probe needs /usr/bin/python3, which a bare container image may lack.  There the
# product's FAIL is correct; the tests that are not about that fall back to one probe run.
MINIMAL = os.path.exists("/usr/bin/python3")
MINIMAL_ARGS: list = [] if MINIMAL else ["--no-minimal-path"]

LANE_STUB = '''"""Stub lane module for the installer tests."""
import sys


def main(argv=None):
    print("lane-stub-ok " + " ".join(sys.argv[1:] if argv is None else argv))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

BROKEN_GUARD = '''"""A guard that imports fine and then fails on every call (the hook fails open on it)."""
ALLOW = "allow"
DENY = "deny"


def evaluate(payload, ctx=None):
    raise RuntimeError("broken on purpose")
'''


# --------------------------------------------------------------------------- shapes of the real files


def claude_settings() -> dict:
    """The shape of ~/.claude/settings.json: env block, permissions, and several PreToolUse groups."""
    return {
        "env": {"EXAMPLE_API_TOKEN": "dummy-secret-value-0123456789", "OTHER": "1"},
        "permissions": {"allow": ["Bash(git status)"], "deny": []},
        "hooks": {
            "Notification": [
                {"matcher": "*", "hooks": [{"type": "command", "command": "/x/notify.sh"}]}
            ],
            "PreToolUse": [
                {
                    "matcher": "Agent|Task|Workflow",
                    "hooks": [
                        {
                            "type": "command",
                            "command": "python3 ~/.claude/hooks/economy.py",
                            "timeout": 5,
                            "statusMessage": "Checking subagent model tier",
                        }
                    ],
                },
                {
                    "matcher": "Bash",
                    "hooks": [
                        {
                            "type": "command",
                            "command": "[ -f scripts/board-check.sh ] && bash scripts/board-check.sh || true",
                            "timeout": 10,
                            "statusMessage": "Checking effort-log protocol",
                        },
                        {
                            "type": "command",
                            "command": "python3 ~/.claude/hooks/command-class.py",
                            "timeout": 3,
                        },
                    ],
                },
                {
                    "matcher": "*",
                    "hooks": [{"type": "command", "command": "node /x/remote-pre.js"}],
                },
                {
                    "matcher": "Edit|Write",
                    "hooks": [{"type": "command", "command": "python3 /x/block-xcode.py"}],
                },
                {
                    "hooks": [
                        {"type": "command", "command": "/x/cc-status"},
                        {
                            "type": "command",
                            "command": "curl -H 'Author"
                            "ization: Bea"
                            "rer Zq9fakeSecret"
                            "TokenValue77' http://127.0.0.1:1/x",
                        },
                    ]
                },
            ],
            "PostToolUse": [
                {"matcher": "*", "hooks": [{"type": "command", "command": "node /x/post.js"}]}
            ],
        },
        "theme": "dark",
    }


def codex_hooks() -> dict:
    return {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Agent|Task|Workflow",
                    "hooks": [
                        {"type": "command", "command": "python3 '/x/economy.py'", "timeout": 5}
                    ],
                },
                {
                    "matcher": "Bash",
                    "hooks": [
                        {"type": "command", "command": "python3 '/x/secret-guard.py'", "timeout": 5}
                    ],
                },
                {"matcher": "*", "hooks": [{"type": "command", "command": "node '/x/remote.js'"}]},
            ],
            "Stop": [{"hooks": [{"type": "command", "command": "/x/cc-status"}]}],
        }
    }


def cursor_hooks() -> dict:
    return {
        "version": 1,
        "hooks": {
            "sessionStart": [{"command": "./hooks/check.sh", "timeout": 8, "failClosed": False}],
            "afterFileEdit": [{"command": "'/x/node' '/x/otlp.mjs' cursor", "timeout": 3}],
        },
    }


def gemini_hooks() -> dict:
    return {
        "agent-hook-otlp": {
            "PostInvocation": [
                {"command": "'/x/node' '/x/otlp.mjs' antigravity", "timeout": 3, "type": "command"}
            ],
            "Stop": [
                {"command": "'/x/node' '/x/otlp.mjs' antigravity", "timeout": 3, "type": "command"}
            ],
            "enabled": True,
        }
    }


def grok_imported() -> dict:
    return {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [
                        {
                            "type": "command",
                            "command": "python3 ~/.claude/hooks/secret-guard.py",
                            "timeout": 5,
                        }
                    ],
                }
            ]
        }
    }


def zcode_config() -> dict:
    return {
        "hooks": {
            "events": {
                "PreToolUse": [
                    {
                        "matcher": "tool",
                        "hooks": [
                            {
                                "type": "command",
                                "command": "/dummy/tool-hook",
                                "timeout": 5,
                            }
                        ],
                    }
                ]
            }
        }
    }


MUSE_SETTINGS = {"schema_version": 1, "provider": "x", "model": "y", "tui": {}, "permissions": {}}

SHAPES = {
    ".claude/settings.json": claude_settings,
    ".codex/hooks.json": codex_hooks,
    ".cursor/hooks.json": cursor_hooks,
    ".gemini/config/hooks.json": gemini_hooks,
    ".grok/hooks/imported-from-claude.json": grok_imported,
    ".config/muse/settings.json": lambda: copy.deepcopy(MUSE_SETTINGS),
    ".zcode/cli/config.json": zcode_config,
}


def write_json(path: Path, doc: object, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    if mode is not None:
        os.chmod(path, mode)


def snapshot(root: Path) -> dict:
    """Every entry under root: kind, sha256 of file bytes, permission bits.  Used to prove 'no write'."""
    out: dict = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for d in dirnames:
            p = Path(dirpath) / d
            out[str(p.relative_to(root))] = ("dir", None, stat.S_IMODE(p.lstat().st_mode))
        for f in filenames:
            p = Path(dirpath) / f
            st = p.lstat()
            out[str(p.relative_to(root))] = (
                "file",
                hashlib.sha256(p.read_bytes()).hexdigest() if stat.S_ISREG(st.st_mode) else "link",
                stat.S_IMODE(st.st_mode),
            )
    return out


def run_main(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    # T.main reads os.environ for the fleet roots, and these tests pass --home for a fake home:  without this a root in the
    # caller's environment (on a server, the live apps folder) would decide where the install goes (hermetic.py).
    with hermetic.without_fleet_roots():
        rc = T.main(list(argv), stdout=out, stderr=err)
    return rc, out.getvalue(), err.getvalue()


REAL_MUSE = shutil.which(
    "muse"
)  # looked up before any test changes PATH; only one opt-in test may run it
REAL_MUSE_OPT_IN = "FLEET_LANES_TEST_REAL_MUSE"


def path_without_muse() -> str:
    """PATH with every directory that holds a `muse` removed, so no test but the one dedicated to it reaches the
    real Muse Code, and a machine with muse and one without give the same results."""
    keep = [
        d
        for d in os.environ.get("PATH", "").split(os.pathsep)
        if d and not os.path.exists(os.path.join(d, "muse"))
    ]
    return os.pathsep.join(keep)


def shell_group_index(doc: dict) -> int:
    """The index of the PreToolUse group that holds our shell hook (Claude also has a file-guard group after it)."""
    for i, group in enumerate(doc["hooks"]["PreToolUse"]):
        if any(T.is_ours(h.get("command")) for h in group.get("hooks") or ()):
            return i
    raise AssertionError("no shell hook group")


class World(unittest.TestCase):
    """A fake home, a small source tree, and helpers.  Nothing here touches the real home."""

    def setUp(self) -> None:
        path_patch = mock.patch.dict(os.environ, {"PATH": path_without_muse()})
        path_patch.start()
        self.addCleanup(path_patch.stop)
        hermetic.clear()  # the fleet roots, if any got back in;  path_patch.stop restores the caller's environment
        tmp = tempfile.TemporaryDirectory(prefix="lane-tools-test-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.paths = T.make_paths(str(self.home))
        # Several tests delete and rebuild these:  refuse before any of them can touch a folder outside the temp tree.
        hermetic.assert_inside(
            self.tmp, self.paths.home, self.paths.stable, self.paths.apps_dir, self.paths.lane_shim, self.paths.hook_shim
        )
        self.source = self.make_source("src")

    # -- builders

    def make_source(
        self, name: str, with_lane: bool = True, guard: str | None = None, sha: str = SHA
    ) -> T.Source:
        pkg = self.tmp / name / "scripts" / "fleet_lanes"
        pkg.mkdir(parents=True)
        for m in T.REQUIRED_MODULES:
            shutil.copy(REAL_PKG / m, pkg / m)
        # A real install ships it, and a deny says so when it is missing.
        shutil.copy(REAL_PKG / T.EXCEPTIONS_FILE, pkg / T.EXCEPTIONS_FILE)
        if guard is not None:
            (pkg / "guard.py").write_text(guard, encoding="utf-8")
        if with_lane:
            (pkg / "lane.py").write_text(LANE_STUB, encoding="utf-8")
        shutil.copy(REGISTRY_FILE, self.tmp / name / "fleet-apps.json")
        hooks = self.tmp / name / "scripts" / "hooks"
        hooks.mkdir(parents=True)
        shutil.copy(
            SCRIPTS_DIR / "hooks" / "secret-guard-pretooluse.py",
            hooks / "secret-guard-pretooluse.py",
        )
        return T.Source(
            str(self.tmp / name / "scripts"), str(self.tmp / name / "fleet-apps.json"), sha
        )

    def seed(self, *rels: str) -> None:
        for rel in rels or tuple(SHAPES):
            write_json(
                self.home / rel, SHAPES[rel](), 0o600 if rel == ".claude/settings.json" else None
            )

    def seed_platforms(self) -> None:
        self.seed(
            ".claude/settings.json",
            ".codex/hooks.json",
            ".cursor/hooks.json",
            ".gemini/config/hooks.json",
            ".grok/hooks/imported-from-claude.json",
            ".zcode/cli/config.json",
        )

    def install(self, platforms: tuple = T.SUPPORTED_KEYS, source: T.Source | None = None) -> None:
        """apply tools and the platforms without probing (verify does the proving in the tests)."""
        r = T.apply_tools(source or self.source, self.paths, timeout=TIMEOUT, probes=False)
        self.assertTrue(r.ok, r)
        for key in platforms:
            r = T.apply_platform(T.PLATFORMS[key], self.paths, now=lambda: STAMP, shim_proven=True)
            self.assertTrue(r.ok, r)

    def config(self, key: str) -> Path:
        return Path(T.config_path(self.paths, T.PLATFORMS[key]))

    def load(self, key: str) -> dict:
        return json.loads(self.config(key).read_text(encoding="utf-8"))

    def verify(self, key: str, minimal_path: bool = False, timeout: float = TIMEOUT) -> list:
        return T.verify_platform(
            T.PLATFORMS[key], self.paths, timeout=timeout, minimal_path=minimal_path
        )

    def statuses(self, checks: list) -> set:
        return {c.status for c in checks}

    def assertAllPass(self, checks: list) -> None:
        bad = [c.line() for c in checks if c.status not in ("PASS", "WARN")]
        self.assertEqual(bad, [], "\n".join(bad))

    def assertFails(self, checks: list, needle: str = "") -> None:
        fails = [c for c in checks if c.status == "FAIL"]
        self.assertTrue(fails, "expected a FAIL, got:\n" + "\n".join(c.line() for c in checks))
        if needle:
            self.assertTrue(
                any(needle in c.line() for c in fails),
                f"no FAIL mentions {needle!r}:\n" + "\n".join(c.line() for c in fails),
            )

    def backups(self, directory: Path) -> list[Path]:
        return sorted(p for p in directory.iterdir() if ".bak-lane-guard-" in p.name)


# --------------------------------------------------------------------------- the probes themselves


class ProbeTests(unittest.TestCase):
    """The probes are copies of fixture rows; the guard must really decide them."""

    @staticmethod
    def fixture(fid: str) -> F.GuardFixture:
        return next(f for f in F.FIXTURES if f.id == fid)

    def test_probe_commands_are_fixture_rows(self) -> None:
        deny, allow = self.fixture("spec-gh-hoghunter"), self.fixture("spec-third-party")
        self.assertEqual((T.DENY_COMMAND, deny.expect), (deny.command, "deny"))
        self.assertEqual((T.ALLOW_COMMAND, allow.expect), (allow.command, "allow"))
        self.assertIn(T.DENY_MARKER, deny.command)

    def test_allow_probe_reaches_the_evaluator(self) -> None:
        self.assertIsNotNone(G._TRIGGER.search(T.ALLOW_COMMAND))
        self.assertIsNotNone(G._TRIGGER.search(T.DENY_COMMAND))

    def test_every_payload_shape_is_decided_by_the_real_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.realpath(tmp)
            ctx = G.make_context(
                {"HOME": home, "FLEET_APPS_JSON": str(REGISTRY_FILE)}, home=home
            )  # no AGENT_SEAT
            for shape in ("claude", "antigravity", "cursor"):
                with self.subTest(shape):
                    d = G.evaluate(T.probe_payload(shape, T.DENY_COMMAND, home), ctx)
                    self.assertEqual(d.action, G.DENY, d)
                    a = G.evaluate(T.probe_payload(shape, T.ALLOW_COMMAND, home), ctx)
                    self.assertEqual(a.action, G.ALLOW, a)

    def test_check_deny_output_per_format(self) -> None:
        reason = "no clone at /tmp/hh-verify please"
        good = {
            "claude": {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            },
            "grok": {"decision": "deny", "reason": reason},
            "cursor": {"permission": "deny", "user_message": "blocked", "agent_message": reason},
        }
        good["codex"] = good["muse"] = good["claude"]
        good["antigravity"] = good["grok"]
        for fmt, body in good.items():
            with self.subTest(fmt):
                self.assertIsNone(T.check_deny_output(fmt, json.dumps(body).encode()))
        # wrong shape for the format, not a deny, missing marker, empty, not JSON
        self.assertIsNotNone(T.check_deny_output("cursor", json.dumps(good["claude"]).encode()))
        self.assertIsNotNone(T.check_deny_output("claude", json.dumps(good["grok"]).encode()))
        self.assertIsNotNone(T.check_deny_output("grok", json.dumps(good["cursor"]).encode()))
        self.assertIsNotNone(
            T.check_deny_output(
                "grok", json.dumps({"decision": "allow", "reason": reason}).encode()
            )
        )
        self.assertIsNotNone(
            T.check_deny_output(
                "grok", json.dumps({"decision": "deny", "reason": "other"}).encode()
            )
        )
        self.assertIn("no output", T.check_deny_output("claude", b"") or "")
        self.assertIsNotNone(T.check_deny_output("claude", b"not json"))
        self.assertIsNotNone(T.check_deny_output("claude", b"[1]"))

    def test_probe_env_scrubs_and_pins(self) -> None:
        base = {
            "PATH": "/a:/b",
            "HOME": "/real",
            "PYTHONPATH": "/x",
            "PYTHONHOME": "/y",
            "FLEET_APPS_JSON": "/z",
            "FLEET_LANE_GUARD": "off",
            "AGENT_SEAT": "CLAUDE",
            "KEEP": "1",
        }
        env = T.probe_env("/fake", None, base)
        self.assertEqual(env, {"PATH": "/a:/b", "HOME": "/fake", "KEEP": "1"})
        self.assertEqual(
            T.probe_env("/fake", T.MINIMAL_PATH, base)["PATH"], "/usr/bin:/bin:/usr/sbin:/sbin"
        )

    def test_run_shell_times_out_and_kills_the_group(self) -> None:
        t0 = time.time()
        res = T.run_shell("sleep 30 & sleep 30", b"", dict(os.environ), 0.5)
        self.assertTrue(res.timed_out)
        self.assertLess(time.time() - t0, 10)

    def test_module_is_python39_syntax(self) -> None:
        src = Path(T.__file__).read_text(encoding="utf-8")
        ast.parse(src, feature_version=(3, 9))

    def test_imports_under_system_python(self) -> None:
        py = "/usr/bin/python3"
        if not os.path.exists(py):
            self.skipTest("no /usr/bin/python3")
        p = subprocess.run(
            [
                py,
                "-c",
                "import fleet_lanes.install_tools as m; print(','.join(sorted(m.PLATFORMS)))",
            ],
            cwd=str(SCRIPTS_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TIMEOUT,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(b"claude", p.stdout)


# --------------------------------------------------------------------------- merge (pure)


class PathsTests(unittest.TestCase):
    def test_the_apps_folder_defaults_under_the_home(self) -> None:
        p = T.make_paths("/h", env={})
        self.assertEqual(p.apps_dir, "/h/apps")
        self.assertEqual(p.stable, "/h/apps/lane-tools")
        self.assertEqual(p.lane_shim, "/h/apps/lane")

    def test_the_apps_root_from_the_environment(self) -> None:
        """A server host keeps the apps folder on a volume and links no ~/apps into the home."""
        p = T.make_paths("/h", env={"FLEET_APPS_ROOT": "/srv/fleet/apps"})
        self.assertEqual(p.apps_dir, "/srv/fleet/apps")
        self.assertEqual(p.stable, "/srv/fleet/apps/lane-tools")
        self.assertEqual(p.lane_shim, "/srv/fleet/apps/lane")

    def test_a_tilde_apps_root_expands_against_the_home(self) -> None:
        self.assertEqual(T.make_paths("/h", env={"FLEET_APPS_ROOT": "~/v/apps"}).apps_dir, "/h/v/apps")
        self.assertEqual(T.make_paths("/h", env={"FLEET_APPS_ROOT": "rel/apps"}).apps_dir, "/h/rel/apps")

    def test_an_explicit_stable_dir_still_wins(self) -> None:
        p = T.make_paths("/h", "/srv/lane-tools", env={"FLEET_APPS_ROOT": "/srv/fleet/apps"})
        self.assertEqual(p.stable, "/srv/lane-tools")

    def test_the_host_apps_root_follows_the_home_when_it_has_one(self) -> None:
        """A host that keeps its apps folder in the home keeps it there."""
        with tempfile.TemporaryDirectory() as home:
            apps = os.path.join(home, "apps")
            os.mkdir(apps)
            p = T.host_paths(home, env={})
            # The real path, because the resolution follows symlinks and a
            # temporary directory on macOS sits under /var -> /private/var.
            self.assertEqual(p.apps_dir, os.path.realpath(apps))
            self.assertEqual(p.stable, os.path.join(os.path.realpath(apps), "lane-tools"))

    def test_the_host_apps_root_falls_back_to_the_volume_the_host_names(self) -> None:
        """A server host keeps the apps folder on a volume and links no ~/apps into the home.

        An install there must write to the volume, not create a second apps folder under
        the home:  the owner asked for the /root alias to be gone for good.  The volume's
        path is named by the host in the environment, so it is not in this repository.
        """
        with tempfile.TemporaryDirectory() as home:
            with tempfile.TemporaryDirectory() as volume:
                apps = os.path.join(volume, "apps")
                os.makedirs(apps)
                p = T.host_paths(home, env={"FLEET_SERVER_VOLUME": volume})
                # The real path, because the resolution follows symlinks and a
                # temporary directory on macOS sits under /var -> /private/var.
                self.assertEqual(p.apps_dir, os.path.realpath(apps))
                self.assertEqual(p.stable, os.path.join(os.path.realpath(apps), "lane-tools"))

    def test_a_symlinked_home_apps_root_resolves_to_its_real_path(self) -> None:
        """The sanctioned server layout keeps `~/apps` a symlink into the volume.

        The writer and the checker must then agree about one directory, so the root
        resolves through its real path.  Without this the writer spells the root as the
        path under the home while the mover, which names the volume, spells it as the
        path on the volume, and no apply can settle the row.  See AFC-985.
        """
        with tempfile.TemporaryDirectory() as home:
            with tempfile.TemporaryDirectory() as volume:
                apps = os.path.join(volume, "apps")
                os.makedirs(apps)
                os.symlink(apps, os.path.join(home, "apps"))

                # The copy under the home is a symlink, so it is there, and it wins.
                without_env = T.host_paths(home, env={})
                self.assertEqual(without_env.apps_dir, os.path.realpath(apps))
                self.assertEqual(without_env.stable,
                                 os.path.join(os.path.realpath(apps), "lane-tools"))

                # A configured root naming the same directory resolves to the same path.
                with_env = T.host_paths(home, env={"FLEET_APPS_ROOT": apps})
                self.assertEqual(with_env.apps_dir, without_env.apps_dir)

    def test_a_real_home_apps_root_is_unchanged_by_the_resolution(self) -> None:
        """On the Mac, where `~/apps` is a real directory, the resolution is a no-op."""
        with tempfile.TemporaryDirectory() as home:
            apps = os.path.join(home, "apps")
            os.mkdir(apps)
            p = T.host_paths(home, env={})
            # The same directory:  a real folder is not moved by the resolution.
            self.assertTrue(os.path.samefile(p.apps_dir, apps))

    def test_a_host_that_names_no_volume_keeps_the_copy_under_the_home(self) -> None:
        """Without a named volume there is no volume, so the home copy is the only folder."""
        with tempfile.TemporaryDirectory() as home:
            p = T.host_paths(home, env={})
            self.assertEqual(p.apps_dir, os.path.join(home, "apps"))
            self.assertEqual(p.stable, os.path.join(home, "apps", "lane-tools"))

    def test_a_configured_apps_root_wins_over_the_volume(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            p = T.host_paths(home, env={"FLEET_APPS_ROOT": "/srv/fleet/apps"})
            self.assertEqual(p.apps_dir, "/srv/fleet/apps")


class MergeTests(unittest.TestCase):
    P = T.make_paths("/h")

    def cmd(self, fmt: str) -> str:
        return T.hook_command(self.P, fmt)

    def merge(self, key: str, doc: dict) -> tuple[dict, str, list]:
        return T.merge_document(doc, T.PLATFORMS[key], self.cmd(T.PLATFORMS[key].fmt))

    def test_is_ours(self) -> None:
        self.assertTrue(T.is_ours("/h/apps/lane-tools/lane-guard-hook --format claude"))
        self.assertTrue(T.is_ours("'/h x/lane-guard-hook' --format cursor"))
        self.assertFalse(T.is_ours("python3 /x/other-hook.py"))
        self.assertFalse(T.is_ours("lane-guard-hooks-extra"))
        self.assertFalse(T.is_ours(None))

    def test_claude_style_into_empty(self) -> None:
        for key in ("claude", "codex", "grok"):
            with self.subTest(key):
                new, action, _ = self.merge(key, {})
                self.assertEqual(action, "added")
                found = T.locate(new, T.PLATFORMS[key])
                self.assertEqual([e.command for e in found], [self.cmd(key)])
                self.assertEqual(new["hooks"]["PreToolUse"][0]["matcher"], T.CLAUDE_MATCHER if key == "claude" else "Bash")
                self.assertEqual(new, T.new_document(T.PLATFORMS[key], self.cmd(key)))

    def test_claude_into_populated_appends_a_last_group_and_keeps_everything(self) -> None:
        orig = claude_settings()
        new, action, _ = self.merge("claude", copy.deepcopy(orig))
        self.assertEqual(action, "added")
        groups = new["hooks"]["PreToolUse"]
        self.assertEqual(len(groups), len(orig["hooks"]["PreToolUse"]) + 1)
        self.assertEqual(
            groups[:-1], orig["hooks"]["PreToolUse"]
        )  # positions unchanged (Codex trust is positional)
        self.assertEqual(groups[-1]["matcher"], T.CLAUDE_MATCHER)
        self.assertEqual(groups[-1]["hooks"][0]["command"], self.cmd("claude"))
        trimmed = copy.deepcopy(new)
        trimmed["hooks"]["PreToolUse"].pop()
        self.assertEqual(trimmed, orig)
        self.assertEqual(list(new), list(orig))  # key order kept
        self.assertTrue(T._is_extension(orig, new))

    def test_claude_already_installed_is_unchanged(self) -> None:
        once, _, _ = self.merge("claude", claude_settings())
        twice, action, notes = self.merge("claude", once)
        self.assertEqual((action, notes), ("unchanged", []))
        self.assertEqual(twice, once)

    def test_claude_stale_command_is_updated_and_custom_fields_survive(self) -> None:
        doc = claude_settings()
        doc["hooks"]["PreToolUse"].append(
            {
                "matcher": "Bash",
                "hooks": [
                    {
                        "type": "command",
                        "command": "/old/place/lane-guard-hook --format claude",
                        "timeout": 9,
                    }
                ],
            }
        )
        new, action, notes = self.merge("claude", doc)
        self.assertEqual(action, "updated")
        hook = new["hooks"]["PreToolUse"][-1]["hooks"][0]
        self.assertEqual((hook["command"], hook["timeout"]), (self.cmd("claude"), 9))
        self.assertEqual(len(new["hooks"]["PreToolUse"]), len(doc["hooks"]["PreToolUse"]))
        self.assertTrue(notes)

    def test_claude_wrong_matcher_is_corrected(self) -> None:
        doc = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Edit",
                        "hooks": [{"type": "command", "command": self.cmd("claude")}],
                    }
                ]
            }
        }
        new, action, _ = self.merge("claude", doc)
        self.assertEqual(action, "updated")
        self.assertEqual(new["hooks"]["PreToolUse"][0]["matcher"], T.CLAUDE_MATCHER)

    def test_our_bash_only_group_is_widened_and_a_shared_one_is_not(self) -> None:
        ours = {"matcher": "Bash", "hooks": [{"type": "command", "command": self.cmd("claude")}]}
        new, action, notes = self.merge("claude", {"hooks": {"PreToolUse": [copy.deepcopy(ours)]}})
        self.assertEqual(action, "updated")
        self.assertEqual(new["hooks"]["PreToolUse"][0]["matcher"], T.CLAUDE_MATCHER)
        self.assertTrue(any("widened" in n for n in notes))
        shared = copy.deepcopy(ours)
        shared["hooks"].append({"type": "command", "command": "/x/theirs.sh"})
        new, action, _ = self.merge("claude", {"hooks": {"PreToolUse": [shared]}})
        self.assertEqual((action, new["hooks"]["PreToolUse"][0]["matcher"]), ("unchanged", "Bash"))

    def test_an_entry_under_another_event_does_not_count(self) -> None:
        doc = {
            "hooks": {
                "PostToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": self.cmd("claude")}],
                    }
                ]
            }
        }
        plat = T.PLATFORMS["claude"]
        self.assertEqual(T.locate(doc, plat), [])
        self.assertEqual(T.count_ours(doc), 1)
        new, action, _ = self.merge("claude", doc)
        self.assertEqual(action, "added")
        self.assertEqual(T.count_ours(new), 2)

    def test_duplicates_are_left_alone_with_a_note(self) -> None:
        doc = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": self.cmd("claude")}],
                    },
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": self.cmd("claude")}],
                    },
                ]
            }
        }
        new, action, notes = self.merge("claude", doc)
        self.assertEqual((action, new), ("unchanged", doc))
        self.assertTrue(any("duplicate" in n for n in notes))

    def test_shape_errors_refuse(self) -> None:
        for doc in (
            {"hooks": []},
            {"hooks": "x"},
            {"hooks": {"PreToolUse": "x"}},
            {"hooks": {"PreToolUse": {}}},
        ):
            with self.subTest(doc), self.assertRaises(T.ShapeError):
                self.merge("claude", copy.deepcopy(doc))
        with self.assertRaises(T.ShapeError):
            self.merge("cursor", {"hooks": {"beforeShellExecution": "x"}})
        with self.assertRaises(T.ShapeError):
            self.merge("antigravity", {"lane-guard": "x"})
        with self.assertRaises(T.ShapeError):
            self.merge("antigravity", {"lane-guard": {"PreToolUse": 1}})

    def test_cursor_merge(self) -> None:
        orig = cursor_hooks()
        new, action, _ = self.merge("cursor", copy.deepcopy(orig))
        self.assertEqual(action, "added")
        entry = new["hooks"]["beforeShellExecution"][0]
        self.assertEqual(entry, {"command": self.cmd("cursor"), "timeout": 5, "failClosed": False})
        self.assertEqual(new["version"], 1)
        self.assertTrue(T._is_extension(orig, new))
        again, action, _ = self.merge("cursor", new)
        self.assertEqual((action, again), ("unchanged", new))
        empty, action, _ = self.merge("cursor", {})
        self.assertEqual((action, empty["version"]), ("added", 1))
        stale = copy.deepcopy(new)
        stale["hooks"]["beforeShellExecution"][0]["command"] = (
            "/old/lane-guard-hook --format claude"
        )
        fixed, action, _ = self.merge("cursor", stale)
        self.assertEqual(
            (action, fixed["hooks"]["beforeShellExecution"][0]["command"]),
            ("updated", self.cmd("cursor")),
        )

    def test_antigravity_merge(self) -> None:
        orig = gemini_hooks()
        new, action, _ = self.merge("antigravity", copy.deepcopy(orig))
        self.assertEqual(action, "added")
        self.assertEqual(new["agent-hook-otlp"], orig["agent-hook-otlp"])
        grp = new["lane-guard"]
        self.assertEqual(grp["enabled"], True)
        self.assertEqual(grp["PreToolUse"][0]["matcher"], "run_command")
        self.assertEqual(grp["PreToolUse"][0]["command"], self.cmd("antigravity"))
        again, action, _ = self.merge("antigravity", new)
        self.assertEqual((action, again), ("unchanged", new))
        # an existing lane-guard group without our entry gets it appended
        partial = {
            "lane-guard": {
                "PreToolUse": [{"command": "/x/other", "type": "command"}],
                "enabled": False,
            }
        }
        got, action, _ = self.merge("antigravity", partial)
        self.assertEqual(action, "added")
        self.assertEqual(len(got["lane-guard"]["PreToolUse"]), 2)
        self.assertTrue(got["lane-guard"]["enabled"])
        # a disabled group that holds our entry is re-enabled
        off = copy.deepcopy(new)
        off["lane-guard"]["enabled"] = False
        self.assertTrue(T.locate(off, T.PLATFORMS["antigravity"])[0].problems)
        fixed, action, _ = self.merge("antigravity", off)
        self.assertEqual((action, fixed["lane-guard"]["enabled"]), ("updated", True))

    def test_antigravity_grouped_form(self) -> None:
        # The documented nested grouped form: matcher on the group, hooks inside.
        grouped = {
            "lane-guard": {
                "PreToolUse": [
                    {
                        "matcher": "run_command",
                        "hooks": [
                            {
                                "type": "command",
                                "command": self.cmd("antigravity"),
                                "timeout": 10,
                            }
                        ],
                    }
                ],
                "enabled": True,
            }
        }
        entries = T.locate(copy.deepcopy(grouped), T.PLATFORMS["antigravity"])
        self.assertEqual(len(entries), 1)
        self.assertFalse(entries[0].problems)
        # merge recognizes the grouped entry and leaves it unchanged
        new, action, _ = self.merge("antigravity", copy.deepcopy(grouped))
        self.assertEqual((action, new), ("unchanged", grouped))
        # a stale command inside the grouped form is updated in place, not duplicated
        stale = copy.deepcopy(grouped)
        stale["lane-guard"]["PreToolUse"][0]["hooks"][0]["command"] = (
            "/old/lane-guard-hook --format antigravity"
        )
        fixed, action, _ = self.merge("antigravity", stale)
        self.assertEqual(action, "updated")
        grp = fixed["lane-guard"]["PreToolUse"]
        self.assertEqual(len(grp), 1)
        self.assertEqual(grp[0]["hooks"][0]["command"], self.cmd("antigravity"))
        # a wrong matcher on the outer group is corrected there, not on the inner hook
        wrong = copy.deepcopy(grouped)
        wrong["lane-guard"]["PreToolUse"][0]["matcher"] = "never-this-tool"
        self.assertTrue(T.locate(copy.deepcopy(wrong), T.PLATFORMS["antigravity"])[0].problems)
        fixed, action, _ = self.merge("antigravity", wrong)
        self.assertEqual(action, "updated")
        self.assertEqual(fixed["lane-guard"]["PreToolUse"][0]["matcher"], "run_command")
        self.assertNotIn("matcher", fixed["lane-guard"]["PreToolUse"][0]["hooks"][0])
        # a disabled group that holds our grouped entry is re-enabled
        off = copy.deepcopy(grouped)
        off["lane-guard"]["enabled"] = False
        self.assertTrue(T.locate(off, T.PLATFORMS["antigravity"])[0].problems)
        fixed, action, _ = self.merge("antigravity", off)
        self.assertEqual((action, fixed["lane-guard"]["enabled"]), ("updated", True))

    def test_subtree_and_redact(self) -> None:
        doc = claude_settings()
        label, sub = T.subtree(doc, T.PLATFORMS["claude"])
        self.assertEqual(label, "hooks.PreToolUse")
        self.assertEqual(sub, doc["hooks"]["PreToolUse"])
        text = "\n".join(T._json_lines(sub))
        self.assertNotIn("dummy-secret-value", text)  # the env block is not in the subtree
        red = T.redact(text)
        self.assertNotIn("Zq9fakeSecretTokenValue77", red)
        self.assertIn("<redacted>", red)
        self.assertEqual(
            T.redact('  "EXAMPLE_API_TOKEN": "hunter2hunter2"'),
            '  "EXAMPLE_API_TOKEN": "<redacted>"',
        )
        self.assertEqual(T.redact("git status"), "git status")


# --------------------------------------------------------------------------- reading and writing configs


class LoadConfigTests(World):
    def write(self, text: str, name: str = "c.json") -> str:
        p = self.tmp / name
        p.write_text(text, encoding="utf-8")
        return str(p)

    def test_round_trip_formats(self) -> None:
        doc = {"a": [1, {"b": "é"}], "c": None}
        for label, text in (
            ("indent2", json.dumps(doc, indent=2) + "\n"),
            ("indent4-no-newline", json.dumps(doc, indent=4)),
            ("tab", json.dumps(doc, indent="\t") + "\n"),
            ("utf8-literal", json.dumps(doc, indent=2, ensure_ascii=False) + "\n"),
        ):
            with self.subTest(label):
                cfg = T.load_config(self.write(text))
                self.assertTrue(cfg.exact, cfg.note)
                self.assertEqual(T.dump_config(cfg.doc, cfg), text)

    def test_compact_json_is_flagged_not_refused(self) -> None:
        cfg = T.load_config(self.write('{"a":1}'))
        self.assertFalse(cfg.exact)
        self.assertIn("round-trip", cfg.note)

    def test_empty_and_missing(self) -> None:
        cfg = T.load_config(self.write(" \n"))
        self.assertEqual((cfg.doc, cfg.exists), ({}, True))
        gone = T.load_config(str(self.tmp / "nope.json"))
        self.assertEqual((gone.doc, gone.exists, gone.mode), ({}, False, None))

    def test_refusals(self) -> None:
        for label, text in (
            ("garbage", "{not json"),
            ("list", "[1, 2]"),
            ("scalar", "3"),
            ("trailing", '{"a":1} x'),
            ("bom", "\ufeff{}"),
        ):
            with self.subTest(label), self.assertRaises(T.Refused):
                T.load_config(self.write(text))
        with self.assertRaises(T.Refused):
            T.load_config(str(self.tmp))


class ApplyPlatformTests(World):
    def apply(self, key: str, **kw) -> T.Result:
        return T.apply_platform(
            T.PLATFORMS[key], self.paths, now=lambda: STAMP, shim_proven=True, **kw
        )

    def test_merge_into_populated_backs_up_and_keeps_mode(self) -> None:
        self.seed_platforms()
        cfg = self.config("claude")
        original = cfg.read_bytes()
        self.assertEqual(stat.S_IMODE(cfg.stat().st_mode), 0o600)
        res = self.apply("claude")
        self.assertEqual(res.status, "added", res)
        baks = self.backups(cfg.parent)
        self.assertEqual(len(baks), 1)
        self.assertEqual(baks[0].read_bytes(), original)
        self.assertEqual(stat.S_IMODE(baks[0].stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(cfg.stat().st_mode), 0o600)
        self.assertEqual(res.backup, str(baks[0]))
        doc = self.load("claude")
        self.assertEqual(len(T.locate(doc, T.PLATFORMS["claude"])), 1)
        self.assertEqual(doc["env"], claude_settings()["env"])
        self.assertTrue(cfg.read_text().endswith("\n"))
        self.assertEqual(
            sorted(p.name for p in cfg.parent.iterdir() if p.name.startswith(".")), []
        )  # no temp files

    def test_second_apply_changes_nothing_and_makes_no_backup(self) -> None:
        self.seed_platforms()
        self.apply("codex")
        after_first = snapshot(self.home)
        res = self.apply("codex")
        self.assertEqual(res.status, "unchanged", res)
        self.assertEqual(snapshot(self.home), after_first)

    def test_merge_into_empty_file_and_empty_object(self) -> None:
        for content in ("", "{}\n"):
            with self.subTest(repr(content)):
                p = self.home / ".codex" / "hooks.json"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
                res = self.apply("codex")
                self.assertEqual(res.status, "added", res)
                self.assertEqual(len(T.locate(self.load("codex"), T.PLATFORMS["codex"])), 1)
                p.unlink()
                for b in self.backups(p.parent):
                    b.unlink()

    def test_backup_names_never_collide(self) -> None:
        self.seed_platforms()
        self.apply("cursor")
        doc = self.load("cursor")
        doc["extra"] = 1
        write_json(self.config("cursor"), doc)
        doc["hooks"]["beforeShellExecution"][0]["command"] = "/old/lane-guard-hook --format cursor"
        write_json(self.config("cursor"), doc)
        res = self.apply("cursor")  # same fixed clock as the first apply
        self.assertEqual(res.status, "updated", res)
        names = [p.name for p in self.backups(self.config("cursor").parent)]
        self.assertEqual(len(names), 2, names)
        self.assertEqual(len(set(names)), 2)

    def test_invalid_json_is_refused_and_untouched(self) -> None:
        self.seed_platforms()
        for label, text in (
            ("garbage", "{oops"),
            ("list", "[]"),
            ("hooks-wrong-type", '{"hooks": []}'),
        ):
            with self.subTest(label):
                p = self.config("claude")
                p.write_text(text, encoding="utf-8")
                before = snapshot(self.home)
                res = self.apply("claude")
                self.assertEqual(res.status, "refused", res)
                self.assertEqual(snapshot(self.home), before)
                self.assertEqual(self.backups(p.parent), [])

    def test_platform_not_installed_is_skipped_without_creating_dirs(self) -> None:
        before = snapshot(self.tmp)
        res = self.apply("cursor")
        self.assertEqual(res.status, "skipped", res)
        self.assertEqual(snapshot(self.tmp), before)

    def test_muse_apply_without_the_tools_is_refused_and_writes_nothing(self) -> None:
        self.seed(".config/muse/settings.json")
        before = snapshot(self.home)
        res = self.apply("muse")
        self.assertEqual(res.status, "refused", res)
        self.assertIn("apply tools", res.detail)
        self.assertEqual(snapshot(self.home), before)

    def test_grok_gets_its_own_file_and_leaves_the_imported_one(self) -> None:
        self.seed(".grok/hooks/imported-from-claude.json")
        imported = (self.home / ".grok/hooks/imported-from-claude.json").read_bytes()
        res = self.apply("grok")
        self.assertEqual(res.status, "added", res)
        self.assertEqual(self.config("grok").name, "lane-guard.json")
        self.assertEqual(
            (self.home / ".grok/hooks/imported-from-claude.json").read_bytes(), imported
        )
        self.assertIsNone(res.backup)
        self.assertEqual(
            self.load("grok")["hooks"]["PreToolUse"][0]["hooks"][0]["command"],
            T.hook_command(self.paths, "grok"),
        )

    def test_grok_creates_the_hooks_dir_when_grok_exists(self) -> None:
        (self.home / ".grok").mkdir()
        self.assertEqual(self.apply("grok").status, "added")
        self.assertTrue(self.config("grok").is_file())

    def test_symlinked_config_is_written_through(self) -> None:
        self.seed_platforms()
        real = self.tmp / "dotfiles" / "settings.json"
        real.parent.mkdir()
        shutil.move(str(self.config("claude")), str(real))
        os.symlink(real, self.config("claude"))
        self.assertEqual(
            self.apply("claude").status, "refused"
        )  # outside --home: needs --follow-symlinks
        res = self.apply("claude", follow_symlinks=True)
        self.assertEqual(res.status, "added", res)
        self.assertTrue(os.path.islink(self.config("claude")))
        self.assertEqual(len(T.locate(json.loads(real.read_text()), T.PLATFORMS["claude"])), 1)
        self.assertEqual(len(self.backups(real.parent)), 1)
        self.assertEqual(self.backups(self.config("claude").parent), [])

    def test_atomic_write_failure_leaves_the_original_intact(self) -> None:
        self.seed_platforms()
        cfg = self.config("claude")
        original = cfg.read_bytes()
        names_before = {p.name for p in cfg.parent.iterdir()}
        with mock.patch.object(T.os, "replace", side_effect=OSError("disk full")):
            res = self.apply("claude")
        self.assertEqual(res.status, "failed", res)
        self.assertIn("disk full", res.detail)
        self.assertEqual(cfg.read_bytes(), original)
        new_names = {p.name for p in cfg.parent.iterdir()} - names_before
        self.assertEqual(len(new_names), 1, new_names)  # only the backup, no temp file
        self.assertIn(".bak-lane-guard-", next(iter(new_names)))

    def test_a_concurrent_change_aborts_the_write(self) -> None:
        self.seed_platforms()
        cfg = self.config("claude")
        original = cfg.read_bytes()
        with mock.patch.object(T, "_reread_matches", return_value=False):
            res = self.apply("claude")
        self.assertEqual(res.status, "failed", res)
        self.assertIn("changed while", res.detail)
        self.assertEqual(cfg.read_bytes(), original)
        self.assertEqual(self.backups(cfg.parent), [])

    def test_a_bad_write_is_detected_and_the_original_restored(self) -> None:
        self.seed_platforms()
        cfg = self.config("claude")
        original = cfg.read_bytes()
        real_write = T.atomic_write
        calls = []

        def corrupting(path: str, data: bytes, mode: int) -> None:
            calls.append(path)
            real_write(path, b"{broken" if len(calls) == 1 else data, mode)

        with mock.patch.object(T, "atomic_write", side_effect=corrupting):
            res = self.apply("claude")
        self.assertEqual(res.status, "failed", res)
        self.assertIn("restored", res.detail)
        self.assertEqual(cfg.read_bytes(), original)

    def test_refuses_to_wire_in_a_shim_that_fails_its_probes(self) -> None:
        self.seed_platforms()
        before = snapshot(self.home)
        res = T.apply_platform(
            T.PLATFORMS["claude"],
            self.paths,
            now=lambda: STAMP,
            timeout=TIMEOUT,
            minimal_path=False,
        )
        self.assertEqual(res.status, "refused", res)  # no shim installed at all
        self.assertIn("apply tools", res.detail)
        self.assertEqual(snapshot(self.home), before)


# --------------------------------------------------------------------------- tools


class ToolsTests(World):
    def stable(self) -> Path:
        return Path(self.paths.stable)

    def test_layout_version_and_shims(self) -> None:
        res = T.apply_tools(self.source, self.paths, timeout=TIMEOUT, minimal_path=False)
        self.assertEqual(res.status, "installed", res)
        s = self.stable()
        names = sorted(p.name for p in (s / "fleet_lanes").iterdir())
        self.assertEqual(
            names, sorted(list(T.REQUIRED_MODULES) + ["lane.py", T.SECRET_GUARD_MODULE, T.EXCEPTIONS_FILE])
        )  # no tests, no __pycache__
        self.assertFalse((s / "fleet_lanes" / "tests").exists())
        self.assertTrue((s / "fleet-apps.json").is_file())
        ver = T.parse_version((s / "VERSION").read_text())
        self.assertEqual((ver["sha"], ver["package"]), (SHA, "0.1.0"))
        files = T.read_tree(str(s))
        files.pop("VERSION")
        self.assertEqual(ver["tree"], T.tree_digest(files))
        self.assertEqual(int(ver["files"]), len(files))
        hook = s / "lane-guard-hook"
        self.assertTrue(os.access(hook, os.X_OK))
        text = hook.read_text()
        self.assertEqual(text, T.render_hook_shim())
        self.assertNotIn(str(s), text)  # relocatable: derives its own dir
        # Antigravity fails closed without an explicit decision:  the prefilter's allow clause
        # answers it with the decision object.
        self.assertIn("*antigravity*) printf '%s\\n' '{\"decision\":\"allow\"}' ;;", text)
        self.assertIn("python3 -I", text)
        lane = Path(self.paths.lane_shim)
        self.assertTrue(os.access(lane, os.X_OK))
        self.assertEqual(lane.read_text(), T.render_lane_shim(str(s)))
        self.assertIn("fleet_lanes.lane", lane.read_text())
        self.assertIn("FLEET_APPS_JSON", text)
        self.assertEqual(
            sorted(p.name for p in s.parent.iterdir()), ["lane", "lane-tools"]
        )  # no stage dir left over

    def test_stable_copy_contains_no_pycache_even_after_the_probes_ran(self) -> None:
        T.apply_tools(self.source, self.paths, timeout=TIMEOUT, minimal_path=False)
        self.assertFalse(any("__pycache__" in str(p) for p in self.stable().rglob("*")))

    def test_second_apply_is_unchanged(self) -> None:
        self.install(())
        marker = self.stable() / "VERSION"
        mtime = marker.stat().st_mtime_ns
        res = T.apply_tools(self.source, self.paths, timeout=TIMEOUT, probes=False)
        self.assertEqual(res.status, "unchanged", res)
        self.assertEqual(marker.stat().st_mtime_ns, mtime)

    def test_new_source_refreshes_and_removes_stale_files(self) -> None:
        self.install(())
        extra = Path(self.source.scripts_dir) / "fleet_lanes" / "extra.py"
        extra.write_text("X = 1\n")
        T.apply_tools(self.source, self.paths, timeout=TIMEOUT, probes=False)
        self.assertTrue((self.stable() / "fleet_lanes" / "extra.py").exists())
        extra.unlink()
        newer = T.Source(self.source.scripts_dir, self.source.registry, SHA2)
        res = T.apply_tools(newer, self.paths, timeout=TIMEOUT, probes=False)
        self.assertEqual(res.status, "installed", res)
        self.assertFalse((self.stable() / "fleet_lanes" / "extra.py").exists())
        self.assertEqual(T.parse_version((self.stable() / "VERSION").read_text())["sha"], SHA2)

    def test_no_lane_module_means_no_lane_shim(self) -> None:
        src = self.make_source("nolane", with_lane=False)
        res = T.apply_tools(src, self.paths, timeout=TIMEOUT, probes=False)
        self.assertEqual(res.status, "installed", res)
        self.assertFalse(os.path.lexists(self.paths.lane_shim))
        checks = T.verify_tools(self.paths, timeout=TIMEOUT)
        self.assertEqual({c.name: c.status for c in checks}["lane"], "WARN")
        self.assertNotIn("FAIL", self.statuses(checks))
        # a later install that has lane.py adds the shim; one that loses it removes the stale shim again
        T.apply_tools(self.source, self.paths, timeout=TIMEOUT, probes=False)
        self.assertTrue(os.path.isfile(self.paths.lane_shim))
        res = T.apply_tools(src, self.paths, timeout=TIMEOUT, probes=False)
        self.assertEqual(res.status, "installed", res)
        self.assertFalse(os.path.lexists(self.paths.lane_shim))

    def test_refuses_a_foreign_stable_dir(self) -> None:
        stable = self.stable()
        stable.mkdir(parents=True)
        (stable / "mine.txt").write_text("not yours")
        res = T.apply_tools(self.source, self.paths, probes=False)
        self.assertEqual(res.status, "refused", res)
        self.assertEqual([p.name for p in stable.iterdir()], ["mine.txt"])

    def test_a_foreign_lane_shim_is_left_alone_and_does_not_block_the_guard(self) -> None:
        lane = Path(self.paths.lane_shim)
        for label, make in (
            ("file", lambda: lane.write_text("#!/bin/sh\necho mine\n")),
            (
                "symlink to a checkout shim",
                lambda: os.symlink(self.tmp / "checkout" / "bin" / "lane", lane),
            ),
            ("directory", lambda: lane.mkdir()),
        ):
            with self.subTest(label):
                if lane.is_symlink() or lane.is_file():
                    lane.unlink()
                elif lane.is_dir():
                    lane.rmdir()
                shutil.rmtree(self.stable(), ignore_errors=True)
                lane.parent.mkdir(parents=True, exist_ok=True)
                make()
                mine = (
                    os.readlink(lane)
                    if lane.is_symlink()
                    else (lane.read_text() if lane.is_file() else None)
                )
                res = T.apply_tools(self.source, self.paths, timeout=TIMEOUT, probes=False)
                self.assertEqual(res.status, "installed", res)
                self.assertIn("lane shim NOT written", res.detail)
                self.assertTrue(os.access(self.paths.hook_shim, os.X_OK))
                self.assertEqual(
                    os.readlink(lane)
                    if lane.is_symlink()
                    else (lane.read_text() if lane.is_file() else None),
                    mine,
                )
                checks = T.verify_tools(self.paths, timeout=TIMEOUT)
                self.assertEqual({c.name: c.status for c in checks}["lane"], "WARN")
                self.assertNotIn("FAIL", self.statuses(checks))
                self.assertIn(
                    "NOT the stable copy", next(c for c in checks if c.name == "lane").detail
                )
                self.assertEqual(
                    T.apply_tools(self.source, self.paths, probes=False).status, "unchanged"
                )
                tp = T.plan_tools(self.source, self.paths)
                self.assertEqual((tp.lane_shim_state, tp.problems), ("foreign", []))
        rc, out, _ = run_main(
            "plan",
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--sha",
            SHA,
            "tools",
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("LEFT ALONE", out)

    def test_refuses_a_symlinked_stable_dir_and_a_source_that_is_the_stable_dir(self) -> None:
        target = self.tmp / "elsewhere"
        target.mkdir()
        (self.home / "apps").mkdir()
        os.symlink(target, self.stable())
        self.assertEqual(T.apply_tools(self.source, self.paths, probes=False).status, "refused")
        os.unlink(self.stable())
        self.install(())
        inside = T.Source(self.paths.stable, self.paths.registry, SHA)
        res = T.apply_tools(inside, self.paths, probes=False)
        self.assertEqual(res.status, "refused", res)
        self.assertIn("stable dir itself", res.detail)

    def test_refuses_an_incomplete_source(self) -> None:
        src = self.make_source("bad")
        (Path(src.scripts_dir) / "fleet_lanes" / "guard.py").unlink()
        res = T.apply_tools(src, self.paths, probes=False)
        self.assertEqual(res.status, "refused", res)
        self.assertIn("guard.py", res.detail)
        for name, text in (("bad2", "{not json"), ("bad3", '{"apps": []}'), ("bad4", "[1]")):
            with self.subTest(name):
                src = self.make_source(name)
                Path(src.registry).write_text(text)
                self.assertEqual(T.apply_tools(src, self.paths, probes=False).status, "refused")
        self.assertFalse(os.path.exists(self.paths.apps_dir))  # refused before anything was created

    def test_a_staged_copy_that_fails_its_probes_is_never_swapped_in(self) -> None:
        self.install(())
        before = snapshot(self.tmp)
        bad = self.make_source("badguard", guard=BROKEN_GUARD, sha=SHA2)
        res = T.apply_tools(bad, self.paths, timeout=TIMEOUT, minimal_path=False)
        self.assertEqual(res.status, "refused", res)
        self.assertIn("staged copy failed", res.detail)
        after = snapshot(self.tmp)
        self.assertEqual(
            {k: v for k, v in after.items() if k.startswith("home")},
            {k: v for k, v in before.items() if k.startswith("home")},
        )
        self.assertEqual(T.parse_version((self.stable() / "VERSION").read_text())["sha"], SHA)

    def test_exchange_failure_after_probe_keeps_the_installed_copy(self) -> None:
        self.install(())
        before = snapshot(self.home)
        newer = T.Source(self.source.scripts_dir, self.source.registry, SHA2)
        real_exchange, calls = T._native_exchange, []

        def flaky(a: str, b: str) -> None:
            calls.append((a, b))
            if len(calls) == 2:  # the probe passed; the active exchange fails atomically
                raise OSError(errno.EIO, "exchange failed")
            real_exchange(a, b)

        with mock.patch.object(T, "_native_exchange", side_effect=flaky):
            res = T.apply_tools(newer, self.paths, probes=False)
        self.assertEqual(res.status, "failed", res)
        self.assertIn("live=old", res.detail)
        self.assertEqual(snapshot(self.home), before)  # also proves no stage or .old dir remains

    @unittest.skipUnless(sys.platform == "linux", "real renameat2 test runs on Linux")
    def test_real_exchange_never_removes_the_active_path(self) -> None:
        final = self.tmp / "active"
        backup = self.tmp / "backup"
        final.mkdir()
        backup.mkdir()
        (final / "payload").write_text("old")
        (backup / "payload").write_text("new")
        missing = []
        stop = threading.Event()
        started = threading.Event()
        reads = []

        def reader() -> None:
            started.set()
            while not stop.is_set():
                try:
                    value = (final / "payload").read_text()
                except FileNotFoundError:
                    missing.append("active path absent")
                    break
                if value not in {"old", "new"}:
                    missing.append(value)
                    break
                reads.append(value)

        worker = threading.Thread(target=reader)
        worker.start()
        self.assertTrue(started.wait(timeout=5))
        try:
            for _ in range(40):
                T._native_exchange(str(backup), str(final))
        finally:
            stop.set()
            worker.join(timeout=5)
        self.assertEqual(missing, [])
        self.assertTrue(reads)
        self.assertEqual((final / "payload").read_text(), "old")
        self.assertEqual((backup / "payload").read_text(), "new")

    def test_replacement_retains_exact_old_tree_in_private_backup(self) -> None:
        self.install(())
        os.chmod(self.stable(), 0o755)
        old_fingerprint = T._directory_fingerprint(str(self.stable()))
        old_mode = stat.S_IMODE(self.stable().stat().st_mode)
        newer = T.Source(self.source.scripts_dir, self.source.registry, SHA2)
        res = T.apply_tools(newer, self.paths, probes=False)
        self.assertEqual(res.status, "installed", res)
        self.assertIsNotNone(res.backup)
        self.assertEqual(T._directory_fingerprint(res.backup), old_fingerprint)
        self.assertEqual(stat.S_IMODE(Path(res.backup).parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.stable().stat().st_mode), old_mode)
        self.assertEqual(T.parse_version((self.stable() / "VERSION").read_text())["sha"], SHA2)
        self.assertEqual(T.parse_version((Path(res.backup) / "VERSION").read_text())["sha"], SHA)

    def test_bytecode_created_during_exchange_does_not_fail_managed_tree_verification(self) -> None:
        self.install(())
        newer = T.Source(self.source.scripts_dir, self.source.registry, SHA2)
        real_fsync_tree, real_exchange = T._fsync_tree, T._native_exchange
        old_cache = self.stable() / "fleet_lanes" / "__pycache__" / "old.pyc"
        new_cache = self.stable() / "fleet_lanes" / "__pycache__" / "new.pyc"

        def fsync_tree(root: str) -> None:
            if root == str(self.stable()):
                old_cache.parent.mkdir(exist_ok=True)
                old_cache.write_bytes(b"old generated bytecode")
            real_fsync_tree(root)

        def exchange(stage: str, final: str) -> None:
            real_exchange(stage, final)
            if final == str(self.stable()):
                new_cache.parent.mkdir(exist_ok=True)
                new_cache.write_bytes(b"new generated bytecode")

        with mock.patch.object(T, "_fsync_tree", side_effect=fsync_tree), mock.patch.object(
            T, "_native_exchange", side_effect=exchange
        ):
            res = T.apply_tools(newer, self.paths, probes=False)
        self.assertEqual(res.status, "installed", res)
        self.assertEqual(new_cache.read_bytes(), b"new generated bytecode")
        self.assertEqual(
            (Path(res.backup) / "fleet_lanes" / "__pycache__" / "old.pyc").read_bytes(),
            b"old generated bytecode",
        )
        self.assertEqual(T.parse_version((self.stable() / "VERSION").read_text())["sha"], SHA2)

    def test_fingerprint_keeps_package_cache_symlink_in_managed_tree(self) -> None:
        self.install(())
        cache = self.stable() / "fleet_lanes" / "__pycache__"
        cache.symlink_to("missing-bytecode-target")
        before = T._directory_fingerprint(str(self.stable()))
        cache.unlink()
        self.assertNotEqual(T._directory_fingerprint(str(self.stable())), before)

    def test_first_install_refuses_before_rename_when_staged_tree_fsync_fails(self) -> None:
        with mock.patch.object(T, "_fsync_tree", side_effect=OSError(errno.EIO, "injected fsync failure")):
            res = T.apply_tools(self.source, self.paths, probes=False)
        self.assertEqual(res.status, "refused", res)
        self.assertIn("first-install preflight fsync failed", res.detail)
        self.assertFalse(self.stable().exists())
        self.assertEqual(list(self.stable().parent.glob(".lane-tools-stage-*")), [])

    def test_pre_exchange_oserror_removes_new_stage_without_backup_claim(self) -> None:
        self.install(())
        old_fingerprint = T._directory_fingerprint(str(self.stable()))
        newer = T.Source(self.source.scripts_dir, self.source.registry, SHA2)
        with mock.patch.object(T, "_probe_exchange", side_effect=OSError(errno.EIO, "injected probe failure")):
            res = T.apply_tools(newer, self.paths, probes=False)
        self.assertEqual(res.status, "failed", res)
        self.assertIn("live=old; stage=new staged tree", res.detail)
        self.assertIsNone(res.backup)
        self.assertEqual(T._directory_fingerprint(str(self.stable())), old_fingerprint)
        self.assertEqual(list((self.stable().parent / ".lane-tools-backups").glob("backup-*")), [])

    def test_unexpected_post_exchange_error_keeps_verified_old_backup(self) -> None:
        self.install(())
        old_fingerprint = T._directory_fingerprint(str(self.stable()))
        newer = T.Source(self.source.scripts_dir, self.source.registry, SHA2)
        real_exchange = T._native_exchange

        def exchange(stage: str, final: str) -> None:
            real_exchange(stage, final)
            if final == str(self.stable()):
                raise ValueError("injected error after exchange")

        with mock.patch.object(T, "_native_exchange", side_effect=exchange):
            res = T.apply_tools(newer, self.paths, probes=False)
        self.assertEqual(res.status, "failed", res)
        self.assertIn("live=new; stage=old backup", res.detail)
        self.assertEqual(T._directory_fingerprint(res.backup), old_fingerprint)
        self.assertEqual(T.parse_version((self.stable() / "VERSION").read_text())["sha"], SHA2)

    def test_backup_container_is_owner_only_under_setgid_apps_parent(self) -> None:
        self.install(())
        apps = self.stable().parent
        os.chmod(apps, 0o2770)
        newer = T.Source(self.source.scripts_dir, self.source.registry, SHA2)
        res = T.apply_tools(newer, self.paths, probes=False)
        self.assertEqual(res.status, "installed", res)
        self.assertEqual(stat.S_IMODE(Path(res.backup).parent.stat().st_mode), 0o700)

    def test_unsupported_exchange_refuses_before_active_change_and_preserves_prior_backup(self) -> None:
        self.install(())
        first = T.apply_tools(
            T.Source(self.source.scripts_dir, self.source.registry, SHA2),
            self.paths, probes=False,
        )
        self.assertEqual(first.status, "installed")
        backup_hash = T._directory_fingerprint(first.backup)
        before = snapshot(self.home)
        with mock.patch.object(T, "_native_exchange", side_effect=OSError(errno.EOPNOTSUPP, "unsupported")):
            res = T.apply_tools(self.source, self.paths, probes=False)
        self.assertEqual(res.status, "refused")
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(T._directory_fingerprint(first.backup), backup_hash)

    def test_post_exchange_fsync_failure_reports_live_new_and_retains_old_backup(self) -> None:
        self.install(())
        old_fingerprint = T._directory_fingerprint(str(self.stable()))
        newer = T.Source(self.source.scripts_dir, self.source.registry, SHA2)
        real_exchange, real_fsync = T._native_exchange, T._fsync_directory
        exchanged = False

        def exchange(a: str, b: str) -> None:
            nonlocal exchanged
            real_exchange(a, b)
            if b == str(self.stable()):
                exchanged = True

        def fsync(path: str) -> None:
            if exchanged:
                raise OSError(errno.EIO, "injected post-exchange fsync failure")
            real_fsync(path)

        with mock.patch.object(T, "_native_exchange", side_effect=exchange), mock.patch.object(
            T, "_fsync_directory", side_effect=fsync
        ):
            res = T.apply_tools(newer, self.paths, probes=False)
        self.assertEqual(res.status, "failed")
        self.assertIn("live=new", res.detail)
        self.assertIsNotNone(res.backup)
        self.assertEqual(T._directory_fingerprint(res.backup), old_fingerprint)
        self.assertEqual(T.parse_version((self.stable() / "VERSION").read_text())["sha"], SHA2)

    def test_plan_tools_reports_state(self) -> None:
        plan = T.plan_tools(self.source, self.paths)
        self.assertEqual(plan.state, "missing")
        self.assertTrue(all(f.status == "new" for f in plan.files))
        self.install(())
        plan = T.plan_tools(self.source, self.paths)
        self.assertEqual(plan.state, "current")
        (self.stable() / "fleet_lanes" / "stray.py").write_text("x")
        plan = T.plan_tools(self.source, self.paths)
        self.assertEqual(
            (plan.state, [f.rel for f in plan.files if f.status == "stale"]),
            ("stale", ["fleet_lanes/stray.py"]),
        )


# --------------------------------------------------------------------------- plan is read-only


class PlanTests(World):
    def plan_args(self, *extra: str) -> list[str]:
        return [
            "plan",
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--registry",
            self.source.registry,
            "--sha",
            SHA,
            *extra,
        ]

    def test_plan_never_writes_anything(self) -> None:
        self.seed()
        before = snapshot(self.tmp)
        rc, out, err = run_main(*self.plan_args())
        self.assertEqual((rc, err), (0, ""), out)
        self.assertEqual(snapshot(self.tmp), before)
        self.assertFalse((self.home / "apps").exists())
        # and again with the tools installed and a platform already wired
        self.install(("claude",))
        before = snapshot(self.tmp)
        rc, out, _ = run_main(*self.plan_args())
        self.assertEqual(rc, 0, out)
        self.assertEqual(snapshot(self.tmp), before)

    def test_plan_output_shows_commands_diffs_shims_and_unverified(self) -> None:
        self.seed()
        rc, out, _ = run_main(*self.plan_args())
        self.assertEqual(rc, 0)
        for needle in (
            "== tools",
            "VERSION would read",
            f"sha={SHA}",
            "python3 -I -c",
            "+++ ",
            "--- ",
            "@@ ",
            f"{self.paths.stable}/lane-guard-hook --format claude",
            "--format codex",
            "--format grok",
            "--format antigravity",
            "--format cursor",
            "== muse",
            "UNVERIFIED",
            "failClosed",
            "[plugin bundle new]",
            "OWNER ACTIONS",
            "lane-guard.json",
            "/hooks in Codex",
        ):
            self.assertIn(needle, out)
        self.assertIn("shim " + self.paths.lane_shim + " [new]", out)

    def test_plan_never_prints_the_env_block_or_secret_values(self) -> None:
        self.seed()
        rc, out, _ = run_main(*self.plan_args("claude"))
        self.assertEqual(rc, 0)
        self.assertNotIn("dummy-secret-value", out)
        self.assertNotIn("EXAMPLE_API_TOKEN", out)
        self.assertNotIn("Zq9fakeSecretTokenValue77", out)
        self.assertNotIn("Authorization", out)  # other hooks are counted, not echoed
        self.assertIn("other hooks under hooks.PreToolUse are left untouched and not shown", out)

    def test_plan_exit_codes(self) -> None:
        self.seed()
        self.assertEqual(run_main(*self.plan_args())[0], 0)  # muse is listed, not failed
        self.assertEqual(
            run_main(*self.plan_args("muse"))[0], 0
        )  # informational: it writes nothing itself
        self.config("claude").write_text("{nope")
        rc, out, _ = run_main(*self.plan_args("claude"))
        self.assertEqual(rc, 1)
        self.assertIn("not valid JSON", out)
        self.assertEqual(run_main(*self.plan_args("cursor"))[0], 0)
        shutil.rmtree(self.home / ".cursor")
        self.assertEqual(run_main(*self.plan_args("cursor"))[0], 1)  # named but not installed
        self.assertEqual(run_main(*self.plan_args("all"))[0], 1)  # claude is still invalid JSON

    def test_plan_of_an_installed_platform_says_unchanged(self) -> None:
        self.seed()
        self.install(("claude",))
        rc, out, _ = run_main(*self.plan_args("claude"))
        self.assertEqual(rc, 0)
        self.assertIn("[unchanged]", out)
        self.assertNotIn("@@ ", out)


# --------------------------------------------------------------------------- verify: the proof


class VerifyTests(World):
    def setUp(self) -> None:
        super().setUp()
        self.seed_platforms()
        self.install()

    def test_everything_passes_after_apply_including_the_minimal_path(self) -> None:
        for key in T.SUPPORTED_KEYS:
            with self.subTest(key):
                checks = self.verify(key, minimal_path=MINIMAL)
                self.assertAllPass(checks)
                names = [c.name for c in checks]
                for n in ("deny/login-PATH", "allow/login-PATH") + (
                    ("deny/minimal-PATH", "allow/minimal-PATH") if MINIMAL else ()
                ):
                    self.assertIn(n, names)
                deny = next(c for c in checks if c.name == "deny/login-PATH")
                self.assertIn(
                    "permission"
                    if key == "cursor"
                    else ("decision" if key in ("grok", "antigravity") else "hookSpecificOutput"),
                    deny.detail,
                )  # the observed bytes are printed
                self.assertIn("exit=0", deny.detail)
        self.assertAllPass(T.verify_tools(self.paths, timeout=TIMEOUT))

    def test_cli_verify_prints_pass_lines_and_exits_zero(self) -> None:
        rc, out, err = run_main(
            "verify", "--home", str(self.home), "--timeout", str(TIMEOUT), "--no-minimal-path"
        )
        self.assertEqual((rc, err), (0, ""), out)
        self.assertIn("PASS  claude", out)
        self.assertNotIn("FAIL", out.replace("0 FAIL", ""))
        self.assertIn("-> healthy", out)
        self.assertIn("(see WARN)", out)  # Codex trust is pending in a fake home

    def test_fails_when_the_stable_dir_is_missing(self) -> None:
        os.rename(self.paths.stable, self.paths.stable + ".gone")
        checks = self.verify("claude")
        self.assertFails(checks, "exit 127")
        self.assertFails(T.verify_tools(self.paths, timeout=TIMEOUT), "does not exist")
        rc, out, _ = run_main(
            "verify",
            "--home",
            str(self.home),
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
            "claude",
            "tools",
        )
        self.assertEqual(rc, 1, out)
        self.assertIn("NOT HEALTHY", out)

    def test_fails_when_the_guard_module_is_gone_or_broken(self) -> None:
        guard = Path(self.paths.package_dir) / "guard.py"
        off = guard.with_suffix(".off")
        original = guard.read_bytes()

        def restore() -> None:
            if off.exists():
                off.unlink()
            guard.write_bytes(original)

        for label, action in (
            ("renamed", lambda: guard.rename(off)),
            ("syntax error", lambda: guard.write_text("def evaluate(:\n")),
            ("raises", lambda: guard.write_text(BROKEN_GUARD)),
        ):
            with self.subTest(label):
                restore()
                action()
                checks = self.verify("claude")
                self.assertFails(checks, "no output")
                deny = next(c for c in checks if c.name == "deny/login-PATH")
                self.assertIn("exit=0", deny.detail)  # fails open: exit 0, nothing printed
                self.assertEqual(
                    self.statuses([c for c in checks if c.name.startswith("allow")]), {"PASS"}
                )
        restore()
        self.assertAllPass(self.verify("claude"))

    def test_the_repo_copy_in_the_working_directory_cannot_mask_a_broken_install(self) -> None:
        guard = Path(self.paths.package_dir) / "guard.py"
        guard.rename(guard.with_suffix(".off"))
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(SCRIPTS_DIR)  # holds the real, working fleet_lanes
        with mock.patch.dict(os.environ, {"PYTHONPATH": str(SCRIPTS_DIR)}):
            self.assertFails(self.verify("claude"), "no output")
            # and the shim itself, run by hand from there, does not reach the repo copy either
            payload = json.dumps(T.probe_payload("claude", T.DENY_COMMAND, str(self.home))).encode()
            p = subprocess.run(
                [self.paths.hook_shim, "--format", "claude"],
                input=payload,
                cwd=str(SCRIPTS_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=TIMEOUT,
            )
        self.assertEqual((p.returncode, p.stdout), (0, b""), p.stderr)

    def test_fails_when_the_shim_is_not_executable(self) -> None:
        os.chmod(self.paths.hook_shim, 0o644)
        checks = self.verify("cursor")
        self.assertFails(checks, "exit 126")
        self.assertFails(T.verify_tools(self.paths, timeout=TIMEOUT), "not executable")

    def test_fails_when_the_config_command_was_edited(self) -> None:
        # a path that does not exist
        doc = self.load("claude")
        doc["hooks"]["PreToolUse"][shell_group_index(doc)]["hooks"][0]["command"] = (
            "/nonexistent/dir/lane-guard-hook --format claude"
        )
        write_json(self.config("claude"), doc)
        self.assertFails(self.verify("claude"), "exit 127")
        # the wrong format for the platform: Cursor handed the Claude shape
        doc = self.load("cursor")
        doc["hooks"]["beforeShellExecution"][0]["command"] = T.hook_command(self.paths, "claude")
        write_json(self.config("cursor"), doc)
        self.assertFails(self.verify("cursor"), "expected")
        # the hook name edited away
        doc = self.load("codex")
        doc["hooks"]["PreToolUse"][-1]["hooks"][0]["command"] = "/bin/true"
        write_json(self.config("codex"), doc)
        self.assertFails(self.verify("codex"), "no lane-guard-hook hook")

    def test_fails_when_the_entry_is_not_where_the_platform_gates_on_it(self) -> None:
        doc = self.load("claude")
        group = doc["hooks"]["PreToolUse"].pop(shell_group_index(doc))
        doc["hooks"]["PostToolUse"].append(group)  # runs, prints a deny, protects nothing
        write_json(self.config("claude"), doc)
        checks = self.verify("claude")
        self.assertEqual(len(checks), 1)
        self.assertFails(checks, "elsewhere")
        doc = self.load("codex")
        doc["hooks"]["PreToolUse"][-1]["matcher"] = "Edit"
        write_json(self.config("codex"), doc)
        self.assertFails(self.verify("codex"), "never matches Bash")
        doc = self.load("antigravity")
        doc["lane-guard"]["enabled"] = False
        write_json(self.config("antigravity"), doc)
        self.assertFails(self.verify("antigravity"), "disabled")
        doc = self.load("cursor")
        doc["hooks"]["afterFileEdit"] = doc["hooks"].pop("beforeShellExecution")
        write_json(self.config("cursor"), doc)
        self.assertFails(self.verify("cursor"), "elsewhere")

    def test_fails_on_missing_config_unparsable_config_and_unsupported_platform(self) -> None:
        self.config("grok").unlink()
        self.assertFails(self.verify("grok"), "no hook installed")
        self.config("codex").write_text("{broken")
        self.assertFails(self.verify("codex"), "not valid JSON")
        self.assertAllPass(
            [c for c in self.verify("muse") if c.status != "SKIP"]
        )  # muse is a plugin now, see the Muse tests

    def test_fails_on_a_hook_that_hangs_exits_nonzero_or_prints_nothing(self) -> None:
        shim = Path(self.paths.hook_shim)
        for label, body, needle in (
            ("hang", "#!/bin/sh\nexec sleep 30\n", "timed out"),
            ("nonzero", "#!/bin/sh\ncat >/dev/null\nexit 3\n", "exit 3"),
            ("silent allow", "#!/bin/sh\ncat >/dev/null\nexit 0\n", "no output"),
            (
                "noise on allow",
                '#!/bin/sh\ncat >/dev/null\necho \'{"decision": "deny"}\'\n',
                "allow probe",
            ),
        ):
            with self.subTest(label):
                shim.write_text(body)
                os.chmod(shim, 0o755)
                self.assertFails(self.verify("grok", timeout=2.0), needle)

    def test_a_platform_that_is_not_installed_is_a_skip_unless_named(self) -> None:
        shutil.rmtree(self.home / ".cursor")
        self.assertEqual({c.status for c in self.verify("cursor")}, {"SKIP"})
        rc, out, _ = run_main(
            "verify", "--home", str(self.home), "--timeout", str(TIMEOUT), "--no-minimal-path"
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("SKIP", out)
        rc, out, _ = run_main(
            "verify",
            "--home",
            str(self.home),
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
            "cursor",
        )
        self.assertEqual(rc, 1, out)

    def test_codex_trust_record(self) -> None:
        def trust():
            return next(c for c in self.verify("codex") if c.name == "trust")

        self.assertEqual(trust().status, "WARN")  # no config.toml at all
        entry = T.locate(self.load("codex"), T.PLATFORMS["codex"])[0]
        key = f"{self.config('codex')}:pre_tool_use:{entry.group_index}:{entry.hook_index}"
        toml = self.home / ".codex" / "config.toml"
        toml.write_text("[features]\nhooks = true\n")
        self.assertEqual(trust().status, "WARN")
        self.assertIn("NOT TRUSTED YET", trust().detail)
        toml.write_text(
            '[features]\nhooks = true\n\n[hooks.state."%s"]\ntrusted_hash = "sha256:%s"\n'
            % (key, "ab" * 32)
        )
        self.assertEqual(
            trust().status, "WARN"
        )  # a record is found, but its hash is not recomputed
        self.assertIn("UNCHECKED", trust().detail)
        self.assertNotIn("NOT TRUSTED YET", trust().detail)
        toml.write_text(
            '[hooks.state."%s"]\nenabled = true\n\n[other]\ntrusted_hash = "sha256:%s"\n'
            % (key, "ab" * 32)
        )
        self.assertIn("NOT TRUSTED YET", trust().detail)  # the hash belongs to another table
        rc, out, _ = run_main(
            "verify",
            "--home",
            str(self.home),
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
            "codex",
            "--strict",
        )
        self.assertEqual(rc, 1, out)
        rc, out, _ = run_main(
            "verify",
            "--home",
            str(self.home),
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
            "codex",
        )
        self.assertEqual(rc, 0, out)

    def test_tools_verify_catches_tampering(self) -> None:
        stable = Path(self.paths.stable)
        self.assertAllPass(T.verify_tools(self.paths, timeout=TIMEOUT))
        with open(stable / "fleet_lanes" / "layout.py", "a") as fh:
            fh.write("\n# edited\n")
        self.assertFails(T.verify_tools(self.paths, timeout=TIMEOUT), "VERSION's tree digest")
        self.install()  # re-apply heals it
        self.assertAllPass(T.verify_tools(self.paths, timeout=TIMEOUT))
        (stable / "fleet_lanes" / "added.py").write_text("x = 1\n")
        self.assertFails(T.verify_tools(self.paths, timeout=TIMEOUT), "digest")
        (stable / "fleet_lanes" / "added.py").unlink()
        (stable / "fleet-apps.json").write_text("{nope")
        self.assertFails(T.verify_tools(self.paths, timeout=TIMEOUT), "fleet-apps.json")
        self.install()
        Path(self.paths.lane_shim).unlink()
        self.assertFails(T.verify_tools(self.paths, timeout=TIMEOUT), "shim lane")
        self.install()
        os.chmod(self.paths.lane_shim, 0o644)
        self.assertFails(T.verify_tools(self.paths, timeout=TIMEOUT), "not executable")
        self.install()
        (stable / "VERSION").unlink()
        self.assertFails(T.verify_tools(self.paths, timeout=TIMEOUT), "VERSION")

    def test_lane_shim_runs_the_installed_module(self) -> None:
        p = subprocess.run(
            [self.paths.lane_shim, "ls", "--x"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(SCRIPTS_DIR),
            timeout=TIMEOUT,
        )
        self.assertEqual((p.returncode, p.stdout.strip()), (0, b"lane-stub-ok ls --x"), p.stderr)


# --------------------------------------------------------------------------- command line


class CliTests(World):
    def test_usage_errors_exit_64(self) -> None:
        h = ["--home", str(self.home)]
        for argv in (
            [],
            ["apply"] + h,
            ["apply", "nonsense"] + h,
            ["plan", "--bogus"],
            ["verify", "everything"] + h,
            ["nonsense"],
        ):
            with self.subTest(argv):
                rc, out, err = run_main(*argv)
                self.assertEqual(rc, T.EXIT_USAGE, (out, err))
        with contextlib.redirect_stdout(io.StringIO()):
            rc, _out, _err = run_main("--help")
        self.assertEqual(rc, 0)

    def test_verify_muse_before_the_tools_exits_1_and_writes_nothing(self) -> None:
        self.seed()
        before = snapshot(self.tmp)
        rc, out, _ = run_main("verify", "--home", str(self.home), "muse")
        self.assertEqual(rc, 1, out)
        self.assertIn("NOT HEALTHY", out)
        self.assertEqual(snapshot(self.tmp), before)

    def test_apply_all_then_verify_then_again(self) -> None:
        self.seed_platforms()
        base = [
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--registry",
            self.source.registry,
            "--sha",
            SHA,
            "--timeout",
            str(TIMEOUT),
            *MINIMAL_ARGS,
        ]
        rc, out, err = run_main("apply", *base, "all")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertIn("INSTALLED  tools", out)
        for key in T.SUPPORTED_KEYS:
            self.assertIn(f"ADDED      {key}", out)
        self.assertIn("NEXT       codex", out)
        self.assertIn("NEXT       claude", out)
        self.assertIn("verifying what was just applied", out)
        if MINIMAL:
            self.assertIn("minimal-PATH", out)
        self.assertIn("-> healthy", out)
        self.assertEqual(len(self.backups(self.home / ".claude")), 1)
        after = snapshot(self.home)
        rc, out, _ = run_main("apply", *base, "--no-minimal-path", "--no-verify", "all")
        self.assertEqual(rc, 0, out)
        self.assertIn("UNCHANGED  tools", out)
        for key in T.SUPPORTED_KEYS:
            self.assertIn(f"UNCHANGED  {key}", out)
        self.assertEqual(snapshot(self.home), after)

    def test_apply_a_skipped_platform_is_a_failure_only_when_named(self) -> None:
        self.seed(".claude/settings.json")
        base = [
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--sha",
            SHA,
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
            "--no-verify",
        ]
        rc, out, _ = run_main("apply", *base, "all")
        self.assertEqual(rc, 0, out)
        self.assertIn("SKIPPED    cursor", out)
        rc, out, _ = run_main("apply", *base, "cursor")
        self.assertEqual(rc, 1, out)

    def test_apply_refuses_a_broken_shim_for_a_platform(self) -> None:
        self.seed_platforms()
        self.install(())
        Path(self.paths.hook_shim).write_text("#!/bin/sh\nexit 0\n")
        rc, out, _ = run_main(
            "apply",
            "--home",
            str(self.home),
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
            "claude",
        )
        self.assertEqual(rc, 1, out)
        self.assertIn("REFUSED", out)
        self.assertEqual(self.backups(self.config("claude").parent), [])
        self.assertEqual(T.locate(self.load("claude"), T.PLATFORMS["claude"]), [])

    def test_self_test_passes_and_proves_a_renamed_guard_fails(self) -> None:
        lines: list[str] = []
        rc = T.self_test(lines.append, timeout=TIMEOUT, minimal_path=False, source=self.source)
        text = "\n".join(lines)
        self.assertEqual(rc, 0, text)
        self.assertIn("self-test PASS", text)
        self.assertIn("with guard.py renamed", text)
        self.assertIn("with the MiniMax hook shim allowing everything", text)
        self.assertIn("with the MiniMax adapter renamed", text)
        self.assertIn("FAIL  minimax", text)
        self.assertIn("Read/probe-placeholder/deny/hook-env", text)
        self.assertIn("Write/probe-placeholder/deny/hook-env", text)
        self.assertIn("FAIL  claude", text)  # the failures it provoked are printed
        self.assertNotIn("self-test FAIL", text)

    def test_the_self_test_stays_inside_its_fake_home(self) -> None:
        # A server host keeps the apps folder on a volume, and the self-test must never touch it:
        # it writes a whole install, so a path that resolved to the host's apps folder would
        # write into production (Sentry's finding on AFC-541).
        with tempfile.TemporaryDirectory() as outside:
            marker = os.path.join(outside, "lane-tools")
            os.makedirs(marker)
            with mock.patch.dict(os.environ, {"FLEET_SERVER_VOLUME": outside}):
                lines: list[str] = []
                rc = T.self_test(lines.append, timeout=TIMEOUT, minimal_path=False, source=self.source)
            text = "\n".join(lines)
            self.assertEqual(rc, 0, text)
            self.assertIn("self-test PASS", text)
            self.assertEqual(os.listdir(outside), ["lane-tools"],
                             "the self-test wrote into the host's apps folder")

    def test_self_test_reports_a_verify_that_cannot_fail(self) -> None:
        # if verify never failed, the self-test must say so instead of passing
        lines: list[str] = []

        def always_pass(plat, paths, **kw):
            return [T.Check(plat.key, "deny/login-PATH", "PASS", "fake")]

        with mock.patch.object(T, "verify_platform", side_effect=always_pass):
            rc = T.self_test(lines.append, timeout=TIMEOUT, minimal_path=False, source=self.source)
        self.assertEqual(rc, 1, "\n".join(lines))
        self.assertIn("did NOT fail", "\n".join(lines))
        self.assertIn("did NOT fail minimax Read/probe-placeholder/deny/hook-env", "\n".join(lines))


# --------------------------------------------------------------------------- review round 2: confirmed findings
#
# Each class below reproduces one confirmed review finding.  The values that look like credentials are
# fakes assembled from pieces, so no literal in this file looks like a live key.


class StableDirOwnershipTests(World):
    """A --stable-dir that this tool did not create is never emptied, whatever file sits at its root."""

    def project(self, name: str = "Proj") -> Path:
        proj = self.home / "Code" / name
        (proj / "src").mkdir(parents=True)
        (proj / "VERSION").write_text("1.2.3\n")
        (proj / "src" / "precious.txt").write_text("data\n")
        return proj

    def paths_for(self, d: Path) -> T.Paths:
        return T.make_paths(str(self.home), str(d))

    def stable(self) -> Path:
        return Path(self.paths.stable)

    def test_a_project_with_its_own_version_file_is_foreign_and_untouched(self) -> None:
        proj = self.project()
        before = snapshot(proj)
        paths = self.paths_for(proj)
        plan = T.plan_tools(self.source, paths)
        self.assertEqual(plan.state, "foreign")
        self.assertTrue(plan.problems)
        res = T.apply_tools(self.source, paths, probes=False)
        self.assertEqual(res.status, "refused", res)
        self.assertEqual(snapshot(proj), before)
        rc, out, _ = run_main(
            "apply",
            "--home",
            str(self.home),
            "--stable-dir",
            str(proj),
            "--source",
            self.source.scripts_dir,
            "--sha",
            SHA,
            "--no-minimal-path",
            "--no-verify",
            "tools",
        )
        self.assertEqual(rc, 1, out)
        self.assertEqual(snapshot(proj), before)
        self.assertTrue((proj / "src" / "precious.txt").exists())
        # plan says so too, and lists nothing as a deletion
        rc, out, _ = run_main(
            "plan",
            "--home",
            str(self.home),
            "--stable-dir",
            str(proj),
            "--source",
            self.source.scripts_dir,
            "--sha",
            SHA,
            "tools",
        )
        self.assertEqual(rc, 1, out)
        self.assertIn("REFUSE", out)
        self.assertNotIn("WILL DELETE", out)

    def test_a_version_file_must_look_like_ours_to_count(self) -> None:
        for label, text in (
            ("sha only", "sha=abc1234\n"),
            ("tree is not a digest", "sha=abc1234\ntree=nope\n"),
            ("tree only", "tree=" + "a" * 64 + "\n"),
            ("empty sha", "sha=\ntree=" + "a" * 64 + "\n"),
        ):
            with self.subTest(label):
                proj = self.tmp / ("p-" + label.replace(" ", "-"))
                proj.mkdir()
                (proj / "VERSION").write_text(text)
                (proj / "keep.txt").write_text("x")
                before = snapshot(proj)
                paths = self.paths_for(proj)
                self.assertEqual(T.plan_tools(self.source, paths).state, "foreign")
                self.assertEqual(
                    T.apply_tools(self.source, paths, probes=False, replace_extra=True).status,
                    "refused",
                )
                self.assertEqual(snapshot(proj), before)

    def test_a_forged_version_without_our_hook_shim_is_foreign_even_with_replace_extra(
        self,
    ) -> None:
        version = "sha=abc1234\npackage=0.1.0\nfiles=1\ntree=" + "0" * 64 + "\n"
        for label, shim in (("no shim", None), ("someone else's shim", "#!/bin/sh\necho mine\n")):
            with self.subTest(label):
                proj = self.tmp / ("forged-" + label.replace(" ", "-").replace("'", ""))
                proj.mkdir()
                (proj / "VERSION").write_text(version)
                (proj / "keep.txt").write_text("x")
                if shim is not None:
                    (proj / "lane-guard-hook").write_text(shim)
                before = snapshot(proj)
                paths = self.paths_for(proj)
                self.assertEqual(
                    T.plan_tools(self.source, paths, replace_extra=True).state, "foreign"
                )
                self.assertEqual(
                    T.apply_tools(self.source, paths, probes=False, replace_extra=True).status,
                    "refused",
                )
                self.assertEqual(snapshot(proj), before)

    def test_unexpected_files_in_an_installed_dir_need_replace_extra(self) -> None:
        self.install(())
        stable = self.stable()
        (stable / "notes.txt").write_text("mine")
        (stable / "sub").mkdir()
        (stable / "sub" / "deep.txt").write_text("mine")
        os.symlink("/nonexistent/target", stable / "link")
        before = snapshot(self.home)
        plan = T.plan_tools(self.source, self.paths)
        self.assertEqual(plan.state, "foreign")
        self.assertTrue(any("notes.txt" in p for p in plan.problems), plan.problems)
        self.assertEqual(T.apply_tools(self.source, self.paths, probes=False).status, "refused")
        self.assertEqual(snapshot(self.home), before)
        plan = T.plan_tools(self.source, self.paths, replace_extra=True)
        self.assertEqual(plan.state, "stale")
        self.assertEqual(
            sorted(f.rel for f in plan.files if f.status == "stale"),
            ["link", "notes.txt", "sub/deep.txt"],
        )
        res = T.apply_tools(self.source, self.paths, probes=False, replace_extra=True)
        self.assertEqual(res.status, "installed", res)
        self.assertEqual(
            sorted(p.name for p in stable.iterdir()),
            [
                "VERSION",
                "claude-file-guard-hook",
                "clutch",
                "fleet-apps.json",
                "fleet-guard-hook",
                "fleet_lanes",
                "lane-guard-hook",
                "minimax-guard-hook",
                "muse-plugin",
                "muse-seat",
                "opencode-plugin",
            ],
        )

    def test_leftovers_this_tool_makes_itself_are_not_extras(self) -> None:
        self.install(())
        stable = self.stable()
        (stable / "fleet_lanes" / "stray.py").write_text("x = 1\n")
        (stable / ".DS_Store").write_bytes(b"\0")
        (stable / "fleet_lanes" / "__pycache__").mkdir()
        (stable / "fleet_lanes" / "__pycache__" / "stray.cpython-39.pyc").write_bytes(b"\0")
        plan = T.plan_tools(self.source, self.paths)
        self.assertEqual((plan.state, plan.problems), ("stale", []))
        self.assertEqual(T.apply_tools(self.source, self.paths, probes=False).status, "installed")
        self.assertFalse((stable / "fleet_lanes" / "stray.py").exists())

    def test_a_git_dir_or_gitfile_is_never_replaced(self) -> None:
        for kind in ("dir", "file"):
            with self.subTest(kind):
                shutil.rmtree(self.paths.stable, ignore_errors=True)
                self.install(())
                git = self.stable() / ".git"
                if kind == "dir":
                    git.mkdir()
                    (git / "HEAD").write_text("ref: refs/heads/main\n")
                else:
                    git.write_text("gitdir: /elsewhere/.git/worktrees/x\n")
                before = snapshot(self.home)
                plan = T.plan_tools(self.source, self.paths, replace_extra=True)
                self.assertEqual(plan.state, "foreign")
                self.assertTrue(any(".git" in p for p in plan.problems), plan.problems)
                self.assertEqual(
                    T.apply_tools(self.source, self.paths, probes=False, replace_extra=True).status,
                    "refused",
                )
                self.assertEqual(snapshot(self.home), before)

    def test_a_stable_dir_that_holds_the_source_is_refused_even_with_replace_extra(self) -> None:
        self.install(())
        stable = self.stable()
        shutil.copytree(self.tmp / "src", stable / "checkout")
        inner = T.Source(
            str(stable / "checkout" / "scripts"), str(stable / "checkout" / "fleet-apps.json"), SHA
        )
        before = snapshot(self.home)
        plan = T.plan_tools(inner, self.paths, replace_extra=True)
        self.assertEqual(plan.state, "foreign")
        self.assertTrue(any("source" in p for p in plan.problems), plan.problems)
        self.assertEqual(
            T.apply_tools(inner, self.paths, probes=False, replace_extra=True).status, "refused"
        )
        self.assertEqual(snapshot(self.home), before)

    def test_a_stable_dir_that_holds_the_home_is_refused_even_with_replace_extra(self) -> None:
        box = self.tmp / "box"
        (box / "h").mkdir(parents=True)
        T._write_tree(
            str(box), T.build_files(self.source, self.paths)
        )  # an otherwise valid install, around the home
        (box / "Documents").mkdir()
        (box / "Documents" / "thesis.txt").write_text("mine")
        for home in (box / "h", box):
            with self.subTest(str(home)):
                paths = T.Paths(home=str(home), stable=str(box))
                before = snapshot(box)
                self.assertEqual(
                    T.plan_tools(self.source, paths, replace_extra=True).state, "foreign"
                )
                self.assertEqual(
                    T.apply_tools(self.source, paths, probes=False, replace_extra=True).status,
                    "refused",
                )
                self.assertEqual(snapshot(box), before)
        self.assertTrue((box / "Documents" / "thesis.txt").exists())

    def test_plan_prints_how_many_files_it_will_delete(self) -> None:
        self.install(())
        (self.stable() / "fleet_lanes" / "old1.py").write_text("x = 1\n")
        (self.stable() / "fleet_lanes" / "old2.py").write_text("x = 2\n")
        args = ["--home", str(self.home), "--source", self.source.scripts_dir, "--sha", SHA]
        rc, out, _ = run_main("plan", *args, "tools")
        self.assertEqual(rc, 0, out)
        self.assertIn("WILL DELETE 2 files", out)
        self.assertIn("fleet_lanes/old1.py", out)
        (self.stable() / "fleet_lanes" / "old2.py").unlink()
        rc, out, _ = run_main("plan", *args, "tools")
        self.assertIn("WILL DELETE 1 file", out)
        self.assertNotIn("WILL DELETE 1 files", out)
        (self.stable() / "fleet_lanes" / "old1.py").unlink()
        rc, out, _ = run_main("plan", *args, "tools")
        self.assertNotIn("WILL DELETE", out)

    def test_replace_extra_is_a_flag_of_plan_and_apply(self) -> None:
        self.install(())
        (self.stable() / "notes.txt").write_text("mine")
        args = [
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--sha",
            SHA,
            "--timeout",
            str(TIMEOUT),
        ]
        rc, out, _ = run_main("plan", *args, "tools")
        self.assertEqual(rc, 1, out)
        rc, out, _ = run_main("plan", *args, "--replace-extra", "tools")
        self.assertEqual(rc, 0, out)
        self.assertIn("WILL DELETE 1 file", out)
        self.assertIn("notes.txt", out)
        rc, out, _ = run_main("apply", *args, "--no-minimal-path", "--no-verify", "tools")
        self.assertEqual(rc, 1, out)
        self.assertTrue((self.stable() / "notes.txt").exists())
        rc, out, _ = run_main(
            "apply", *args, "--no-minimal-path", "--no-verify", "--replace-extra", "tools"
        )
        self.assertEqual(rc, 0, out)
        self.assertFalse((self.stable() / "notes.txt").exists())


class InertHookVerifyTests(World):
    """verify must not say PASS while the platform will not run the hook."""

    def setUp(self) -> None:
        super().setUp()
        self.seed_platforms()
        self.install()

    def edit(self, key: str, **updates) -> None:
        doc = self.load(key)
        doc.update(updates)
        write_json(self.config(key), doc)

    def probes(self, checks: list) -> set:
        return {c.status for c in checks if c.name.startswith(("deny", "allow"))}

    def test_disable_all_hooks_fails_although_the_probes_pass(self) -> None:
        self.edit("claude", disableAllHooks=True)
        checks = self.verify("claude")
        self.assertFails(checks, "disableAllHooks")
        self.assertEqual(self.probes(checks), {"PASS"})  # the trap: the command itself works
        rc, out, _ = run_main(
            "verify",
            "--home",
            str(self.home),
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
            "claude",
        )
        self.assertEqual(rc, 1, out)
        self.assertIn("NOT HEALTHY", out)
        self.edit("claude", disableAllHooks=False)
        self.assertNotIn("FAIL", self.statuses(self.verify("claude")))

    def test_disable_all_hooks_fails_for_every_claude_style_platform(self) -> None:
        for key in ("codex", "grok"):
            with self.subTest(key):
                self.edit(key, disableAllHooks=True)
                self.assertFails(self.verify(key), "disableAllHooks")

    def test_the_guards_kill_switch_in_the_env_block_fails(self) -> None:
        for value in ("off", "OFF", " 0 ", "false", "no", "disabled", False, 0):
            with self.subTest(repr(value)):
                doc = self.load("claude")
                doc["env"] = dict(doc.get("env", {}), FLEET_LANE_GUARD=value)
                write_json(self.config("claude"), doc)
                checks = self.verify("claude")
                self.assertFails(checks, "FLEET_LANE_GUARD")
                self.assertEqual(self.probes(checks), {"PASS"})
        for value in ("on", "1", "", "true", None):
            with self.subTest(repr(value)):
                doc = self.load("claude")
                doc["env"] = dict(doc.get("env", {}), FLEET_LANE_GUARD=value)
                write_json(self.config("claude"), doc)
                self.assertNotIn("FAIL", self.statuses(self.verify("claude")))

    def test_the_off_values_are_the_guards_own(self) -> None:
        name, off = T.guard_switch()
        self.assertEqual((name, off), (G.ENV_GUARD, G._OFF_VALUES))
        self.assertEqual(
            T._FALLBACK_OFF_VALUES, G._OFF_VALUES
        )  # the copy used when guard.py cannot be imported

    def test_a_kill_switch_in_the_callers_environment_is_a_warning_not_silence(self) -> None:
        with mock.patch.dict(os.environ, {"FLEET_LANE_GUARD": "off"}):
            checks = self.verify("claude")
        warn = [c for c in checks if c.status == "WARN" and "FLEET_LANE_GUARD" in c.detail]
        self.assertTrue(warn, "\n".join(c.line() for c in checks))
        self.assertNotIn("FAIL", self.statuses(checks))  # the probes scrub it, so they still pass
        with mock.patch.dict(os.environ, {"FLEET_LANE_GUARD": "on"}):
            self.assertFalse([c for c in self.verify("claude") if "FLEET_LANE_GUARD" in c.detail])
        rc, out, _ = run_main(
            "verify",
            "--home",
            str(self.home),
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
            "claude",
            "--strict",
        )
        self.assertEqual(rc, 0, out)
        with mock.patch.dict(os.environ, {"FLEET_LANE_GUARD": "off"}):
            rc, out, _ = run_main(
                "verify",
                "--home",
                str(self.home),
                "--timeout",
                str(TIMEOUT),
                "--no-minimal-path",
                "claude",
                "--strict",
            )
        self.assertEqual(rc, 1, out)

    def test_apply_notes_a_switch_that_would_make_the_new_hook_inert(self) -> None:
        self.seed(".claude/settings.json")
        self.edit("claude", disableAllHooks=True)
        res = T.apply_platform(
            T.PLATFORMS["claude"], self.paths, now=lambda: STAMP, shim_proven=True
        )
        self.assertEqual(res.status, "added", res)
        self.assertIn("disableAllHooks", res.detail)


class CodexChecksTests(World):
    """Codex PASS means Codex will run the hook: the feature flag is on, and the trust hash is not assumed."""

    def setUp(self) -> None:
        super().setUp()
        self.seed_platforms()
        self.install()
        entry = T.locate(self.load("codex"), T.PLATFORMS["codex"])[0]
        self.key = f"{self.config('codex')}:pre_tool_use:{entry.group_index}:{entry.hook_index}"
        self.toml_path = self.home / ".codex" / "config.toml"

    def record(self, key: str | None = None) -> str:
        return '[hooks.state."%s"]\ntrusted_hash = "sha256:%s"\n' % (key or self.key, "00" * 32)

    def named(self, name: str) -> list:
        return [c for c in self.verify("codex") if c.name == name]

    def test_features_hooks_false_fails_even_with_a_trust_record(self) -> None:
        self.toml_path.write_text("[features]\nhooks = false\n\n" + self.record())
        checks = self.verify("codex")
        self.assertFails(checks, "features")
        self.assertEqual(
            {c.status for c in checks if c.name.startswith(("deny", "allow"))}, {"PASS"}
        )

    def test_features_hooks_spellings(self) -> None:
        cases = (
            ("[features]\nhooks = false\n", True),
            ("features.hooks = false\n", True),
            ('[features]\nhooks = "true"\n', True),
            ("[ features ]\nhooks=false\n", True),
            ("features = { hooks = false }\n", True),
            ('["features"]\nhooks = false\n', True),
            ("[features]\nhooks = true\n", False),
            ("[features]\nhooks = true # on\n", False),
            ("features.hooks = true\n", False),
            ("[features]\nother = 1\n", False),
            ("[other]\nhooks = false\n", False),
            ("[features]\nx = 1\n[other]\nhooks = false\n", False),
            ("# [features]\n# hooks = false\n", False),
            ("", False),
        )
        for text, fails in cases:
            with self.subTest(text):
                self.toml_path.write_text(text + "\n" + self.record())
                bad = [c for c in self.verify("codex") if c.status == "FAIL"]
                self.assertEqual(bool(bad), fails, [c.line() for c in bad])
                if fails:
                    self.assertTrue(any("features" in c.line() for c in bad))

    def test_a_trust_record_is_never_a_pass(self) -> None:
        self.toml_path.write_text("[features]\nhooks = true\n\n" + self.record())
        (trust,) = self.named("trust")
        self.assertEqual(trust.status, "WARN")
        self.assertIn("UNCHECKED", trust.detail)
        base = [
            "verify",
            "--home",
            str(self.home),
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
            "codex",
        ]
        self.assertEqual(run_main(*base)[0], 0)
        rc, out, _ = run_main(*base, "--strict")
        self.assertEqual(rc, 1, out)  # --strict can never pass for codex

    def test_a_missing_record_still_says_not_trusted(self) -> None:
        self.toml_path.write_text("[features]\nhooks = true\n")
        (trust,) = self.named("trust")
        self.assertEqual(trust.status, "WARN")
        self.assertIn("NOT TRUSTED YET", trust.detail)

    def test_an_updated_entry_says_the_old_trust_record_is_stale(self) -> None:
        doc = self.load("codex")
        doc["hooks"]["PreToolUse"][-1]["hooks"][0]["command"] = (
            "/old/place/lane-guard-hook --format codex"
        )
        write_json(self.config("codex"), doc)
        res = T.apply_platform(
            T.PLATFORMS["codex"], self.paths, now=lambda: STAMP, shim_proven=True
        )
        self.assertEqual(res.status, "updated", res)
        self.assertIn("trust record", res.detail)
        self.assertIn("stale", res.detail)
        self.assertIn("/hooks", res.detail)
        plan = T.plan_platform(T.PLATFORMS["codex"], self.paths)
        self.assertEqual(plan.action, "unchanged")


class HomeArgumentTests(World):
    """An empty --home is a usage error, never the real home."""

    def setUp(self) -> None:
        super().setUp()
        self.real = self.tmp / "realhome"  # stands in for the real home: HOME points here
        (self.real / ".claude").mkdir(parents=True)
        (self.real / ".claude" / "settings.json").write_text('{\n  "theme": "dark"\n}\n')

    def test_an_empty_home_is_a_usage_error_and_writes_nothing(self) -> None:
        before = snapshot(self.real)
        src = ["--source", self.source.scripts_dir, "--sha", SHA]
        with mock.patch.dict(os.environ, {"HOME": str(self.real)}):
            for argv in (
                ["plan"],
                ["verify"],
                ["apply", "--no-verify", "tools", "claude"],
                ["apply", "tools"],
                ["apply", "--no-verify", "claude"],
                ["plan", "claude"],
            ):
                with self.subTest(argv):
                    rc, out, err = (
                        run_main(*argv, *src, "--home", "")
                        if argv[0] != "verify"
                        else run_main(*argv, "--home", "")
                    )
                    self.assertEqual(rc, T.EXIT_USAGE, (out, err))
                    self.assertIn("--home", err)
        self.assertEqual(snapshot(self.real), before)
        self.assertFalse((self.real / "apps").exists())

    def test_an_empty_stable_dir_is_a_usage_error_too(self) -> None:
        before = snapshot(self.tmp)
        for argv in (["plan"], ["verify"], ["apply", "--no-verify", "tools"]):
            with self.subTest(argv):
                rc, out, err = (
                    run_main(
                        *argv,
                        "--home",
                        str(self.home),
                        "--stable-dir",
                        "",
                        "--source",
                        self.source.scripts_dir,
                    )
                    if argv[0] != "verify"
                    else run_main(*argv, "--home", str(self.home), "--stable-dir", "")
                )
                self.assertEqual(rc, T.EXIT_USAGE, (out, err))
        self.assertEqual(snapshot(self.tmp), before)

    def test_a_home_that_is_not_a_directory_is_a_usage_error_and_is_not_created(self) -> None:
        for argv in (["plan"], ["verify"], ["apply", "--no-verify", "tools"]):
            with self.subTest(argv):
                ghost = self.tmp / "typo" / "home"
                rc, out, err = (
                    run_main(*argv, "--home", str(ghost), "--source", self.source.scripts_dir)
                    if argv[0] != "verify"
                    else run_main(*argv, "--home", str(ghost))
                )
                self.assertEqual(rc, T.EXIT_USAGE, (out, err))
                self.assertFalse(ghost.exists())
                self.assertFalse(ghost.parent.exists())

    def test_an_empty_home_variable_is_not_the_filesystem_root(self) -> None:
        with mock.patch.dict(os.environ, {"HOME": ""}):
            for argv in (["plan"], ["verify"]):
                with self.subTest(argv):
                    rc, out, err = run_main(*argv)
                    self.assertEqual(rc, T.EXIT_USAGE, (out, err))

    def test_the_default_still_comes_from_the_home_variable(self) -> None:
        with mock.patch.dict(os.environ, {"HOME": str(self.real)}):
            rc, out, err = run_main(
                "plan", "claude", "--source", self.source.scripts_dir, "--sha", SHA
            )
        self.assertEqual((rc, err), (0, ""), out)
        self.assertIn(str(self.real), out)


class ConfigFidelityTests(World):
    """Re-serialising a config must not change what it says."""

    def setUp(self) -> None:
        super().setUp()
        r = T.apply_tools(self.source, self.paths, probes=False)
        self.assertTrue(r.ok, r)
        (self.home / ".claude").mkdir()
        self.settings = self.home / ".claude" / "settings.json"

    def put(self, text: str) -> None:
        self.settings.write_text(text, encoding="utf-8")
        os.chmod(self.settings, 0o600)

    def apply(self, **kw) -> T.Result:
        return T.apply_platform(
            T.PLATFORMS["claude"], self.paths, now=lambda: STAMP, shim_proven=True, **kw
        )

    def assertRefusedUntouched(self, needle: str) -> None:
        original = self.settings.read_bytes()
        before = snapshot(self.home)
        plan = T.plan_platform(T.PLATFORMS["claude"], self.paths)
        self.assertEqual(plan.action, "refuse", plan)
        self.assertIn(needle, plan.reason)
        res = self.apply()
        self.assertEqual(res.status, "refused", res)
        self.assertIn(needle, res.detail)
        self.assertEqual(self.settings.read_bytes(), original)
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(self.backups(self.settings.parent), [])

    def test_duplicate_keys_are_refused_not_silently_dropped(self) -> None:
        self.put('{\n  "env": {"A": "1"},\n  "model": "x",\n  "env": {"B": "2"}\n}\n')
        self.assertRefusedUntouched("duplicate")
        self.put('{\n  "model": "x",\n  "nested": {"k": 1, "k": 2}\n}\n')
        self.assertRefusedUntouched("duplicate")

    def test_numbers_json_cannot_hold_are_refused(self) -> None:
        for label, text in (
            ("overflow", '{\n  "n": 1e999,\n  "hooks": {}\n}\n'),
            ("negative overflow", '{\n  "n": -1e999\n}\n'),
            ("NaN", '{\n  "n": NaN\n}\n'),
            ("Infinity", '{\n  "n": Infinity\n}\n'),
            ("-Infinity", '{\n  "n": -Infinity\n}\n'),
            ("nested", '{\n  "a": [{"b": 1e999}]\n}\n'),
        ):
            with self.subTest(label):
                self.put(text)
                original = self.settings.read_bytes()
                plan = T.plan_platform(T.PLATFORMS["claude"], self.paths)
                self.assertEqual(plan.action, "refuse", plan)
                self.assertEqual(self.apply().status, "refused")
                self.assertEqual(self.settings.read_bytes(), original)
                self.assertEqual(self.backups(self.settings.parent), [])

    def test_numbers_that_would_change_value_are_refused(self) -> None:
        for label, text in (
            ("underflow", '{\n  "n": 1e-400\n}\n'),
            ("too many digits", '{\n  "n": 3.141592653589793238462643383279\n}\n'),
        ):
            with self.subTest(label):
                self.put(text)
                self.assertRefusedUntouched("number")

    def test_ordinary_files_still_merge(self) -> None:
        for label, text in (
            ("canonical", '{\n  "n": 1.5,\n  "big": 12345678901234567890,\n  "e": "\u00e9"\n}\n'),
            ("compact", '{"n":1.5,"e":"\u00e9"}'),
            ("exponent", '{\n  "n": 1E5,\n  "m": 2.50\n}\n'),
        ):
            with self.subTest(label):
                self.put(text)
                before = json.loads(text)
                res = self.apply()
                self.assertEqual(res.status, "added", res)
                after = self.load("claude")
                after.pop("hooks")
                self.assertEqual(after, before)
                self.settings.unlink()
                for b in self.backups(self.settings.parent):
                    b.unlink()

    def test_text_that_cannot_be_encoded_is_not_a_traceback_and_keeps_its_content(self) -> None:
        text = '{\n  "a": "\u00e9",\n  "b": "\\ud800"\n}\n'  # a raw e-acute and an escaped lone surrogate
        self.put(text)
        before = json.loads(text)
        plan = T.plan_platform(T.PLATFORMS["claude"], self.paths)
        self.assertEqual(plan.action, "add", plan)
        plan.new_text.encode("utf-8")  # encodable
        res = self.apply()
        self.assertEqual(res.status, "added", res)
        after = self.load("claude")
        after.pop("hooks")
        self.assertEqual(after, before)

    def test_verify_reads_duplicates_the_way_the_platform_does_but_fails_on_numbers_it_rejects(
        self,
    ) -> None:
        self.seed(".claude/settings.json")
        r = self.apply()
        self.assertEqual(r.status, "added", r)
        text = self.settings.read_text()
        dup = text.replace('"theme": "dark"', '"theme": "dark",\n  "theme": "light"')
        self.assertNotEqual(dup, text)
        self.settings.write_text(dup)
        self.assertAllPass(self.verify("claude"))  # last one wins, as in JSON.parse
        bad = text.replace('"theme": "dark"', '"theme": 1e999')
        self.settings.write_text(bad)
        self.assertFails(self.verify("claude"), "1e999")


class ReadOnlyConfigTests(World):
    def setUp(self) -> None:
        super().setUp()
        self.seed_platforms()
        r = T.apply_tools(self.source, self.paths, probes=False)
        self.assertTrue(r.ok, r)

    def apply(self, key: str = "claude") -> T.Result:
        return T.apply_platform(T.PLATFORMS[key], self.paths, now=lambda: STAMP, shim_proven=True)

    def test_a_read_only_config_is_refused_and_untouched(self) -> None:
        cfg = self.config("claude")
        os.chmod(cfg, 0o444)
        before = snapshot(self.home)
        plan = T.plan_platform(T.PLATFORMS["claude"], self.paths)
        self.assertEqual(plan.action, "refuse", plan)
        self.assertIn("read-only", plan.reason)
        self.assertIn("0444", plan.reason)
        res = self.apply()
        self.assertEqual(res.status, "refused", res)
        self.assertIn("not overriding", res.detail)
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(stat.S_IMODE(cfg.stat().st_mode), 0o444)
        rc, out, _ = run_main(
            "apply", "--home", str(self.home), "--no-minimal-path", "--no-verify", "claude"
        )
        self.assertEqual(rc, 1, out)
        self.assertIn("read-only", out)
        rc, out, _ = run_main(
            "plan",
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--sha",
            SHA,
            "claude",
        )
        self.assertEqual(rc, 1, out)
        self.assertIn("read-only", out)

    def test_a_config_locked_after_the_install_is_unchanged_not_refused(self) -> None:
        self.assertEqual(self.apply().status, "added")
        os.chmod(self.config("claude"), 0o444)
        self.assertEqual(self.apply().status, "unchanged")
        self.assertEqual(T.plan_platform(T.PLATFORMS["claude"], self.paths).action, "unchanged")

    def test_an_unwritable_directory_is_refused(self) -> None:
        d = self.config("claude").parent
        os.chmod(d, 0o555)
        self.addCleanup(os.chmod, d, 0o755)
        if os.access(d, os.W_OK):
            self.skipTest("running with privileges that ignore directory permissions")
        before = snapshot(self.home)
        self.assertEqual(T.plan_platform(T.PLATFORMS["claude"], self.paths).action, "refuse")
        self.assertEqual(self.apply().status, "refused")
        self.assertEqual(snapshot(self.home), before)


class SymlinkedConfigTests(World):
    def setUp(self) -> None:
        super().setUp()
        r = T.apply_tools(self.source, self.paths, probes=False)
        self.assertTrue(r.ok, r)
        (self.home / ".claude").mkdir()
        self.outside = self.tmp / "dotfiles"
        self.outside.mkdir()

    def apply(self, **kw) -> T.Result:
        return T.apply_platform(
            T.PLATFORMS["claude"], self.paths, now=lambda: STAMP, shim_proven=True, **kw
        )

    def link(self) -> Path:
        return self.home / ".claude" / "settings.json"

    def test_a_dangling_link_is_refused_and_creates_nothing(self) -> None:
        target = self.tmp / "gone" / "deeper" / "settings.json"
        os.symlink(target, self.link())
        before = snapshot(self.tmp)
        plan = T.plan_platform(T.PLATFORMS["claude"], self.paths)
        self.assertEqual(plan.action, "refuse", plan)
        self.assertIn("dangling", plan.reason)
        for kw in ({}, {"follow_symlinks": True}):
            res = self.apply(**kw)
            self.assertEqual(res.status, "refused", res)
            self.assertIn("dangling", res.detail)
        self.assertEqual(snapshot(self.tmp), before)
        self.assertFalse((self.tmp / "gone").exists())

    def test_a_dangling_directory_link_is_refused_even_with_follow_symlinks(self) -> None:
        (self.home / ".grok").mkdir()
        os.symlink(self.tmp / "nowhere" / "hooks", self.home / ".grok" / "hooks")
        before = snapshot(self.tmp)
        for kw in ({}, {"follow_symlinks": True}):
            res = T.apply_platform(
                T.PLATFORMS["grok"], self.paths, now=lambda: STAMP, shim_proven=True, **kw
            )
            self.assertEqual(res.status, "refused", res)
            self.assertIn("dangling", res.detail)
        self.assertEqual(snapshot(self.tmp), before)
        self.assertFalse((self.tmp / "nowhere").exists())

    def test_a_link_to_a_file_outside_home_needs_follow_symlinks(self) -> None:
        real = self.outside / "settings.json"
        write_json(real, claude_settings(), 0o600)
        os.symlink(real, self.link())
        before = snapshot(self.tmp)
        plan = T.plan_platform(T.PLATFORMS["claude"], self.paths)
        self.assertEqual(plan.action, "refuse", plan)
        self.assertIn(str(real), plan.reason)
        self.assertIn("--follow-symlinks", plan.reason)
        res = self.apply()
        self.assertEqual(res.status, "refused", res)
        self.assertEqual(snapshot(self.tmp), before)
        self.assertEqual(self.backups(self.outside), [])
        rc, out, _ = run_main(
            "apply", "--home", str(self.home), "--no-minimal-path", "--no-verify", "claude"
        )
        self.assertEqual(rc, 1, out)
        self.assertEqual(snapshot(self.tmp), before)

    def test_follow_symlinks_writes_through_and_plan_shows_the_real_path(self) -> None:
        real = self.outside / "settings.json"
        write_json(real, claude_settings(), 0o600)
        os.symlink(real, self.link())
        plan = T.plan_platform(T.PLATFORMS["claude"], self.paths, follow_symlinks=True)
        self.assertEqual(plan.action, "add", plan)
        rc, out, _ = run_main(
            "plan",
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--sha",
            SHA,
            "--follow-symlinks",
            "claude",
        )
        self.assertEqual(rc, 0, out)
        self.assertIn(f"symlink -> {real}", out)
        res = self.apply(follow_symlinks=True)
        self.assertEqual(res.status, "added", res)
        self.assertTrue(os.path.islink(self.link()))
        self.assertEqual(len(T.locate(json.loads(real.read_text()), T.PLATFORMS["claude"])), 1)
        self.assertEqual(len(self.backups(self.outside)), 1)

    def test_a_link_that_stays_inside_home_is_written_through_by_default(self) -> None:
        real = self.home / "dotfiles" / "settings.json"
        write_json(real, claude_settings(), 0o600)
        os.symlink(real, self.link())
        rc, out, _ = run_main(
            "plan",
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--sha",
            SHA,
            "claude",
        )
        self.assertEqual(rc, 0, out)
        self.assertIn(f"symlink -> {real}", out)
        res = self.apply()
        self.assertEqual(res.status, "added", res)
        self.assertTrue(os.path.islink(self.link()))
        self.assertEqual(len(T.locate(json.loads(real.read_text()), T.PLATFORMS["claude"])), 1)

    def test_a_symlinked_platform_directory_outside_home_is_refused(self) -> None:
        shutil.rmtree(self.home / ".claude")
        write_json(self.outside / "claudedir" / "settings.json", claude_settings(), 0o600)
        os.symlink(self.outside / "claudedir", self.home / ".claude")
        before = snapshot(self.tmp)
        res = self.apply()
        self.assertEqual(res.status, "refused", res)
        self.assertEqual(snapshot(self.tmp), before)
        self.assertEqual(self.apply(follow_symlinks=True).status, "added")


class ApplyAllProbeTests(World):
    """`apply all` proves each platform's own command, and never treats an unchanged install as proof."""

    def broken_grok_source(self, name: str = "bgrok", sha: str = SHA) -> T.Source:
        src = self.make_source(name, sha=sha)
        hook = Path(src.scripts_dir) / "fleet_lanes" / "lane_guard_hook.py"
        text = hook.read_text(encoding="utf-8")
        broken = text.replace(
            'if fmt in ("grok", "antigravity"):', 'if fmt in ("antigravity"):'
        )
        self.assertNotEqual(broken, text, "the grok output branch moved; update this test")
        hook.write_text(broken, encoding="utf-8")
        return src

    def base(self, src: T.Source) -> list:
        return [
            "--home",
            str(self.home),
            "--source",
            src.scripts_dir,
            "--registry",
            src.registry,
            "--sha",
            src.sha,
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
        ]

    def test_a_broken_grok_output_is_not_wired_in(self) -> None:
        self.seed_platforms()
        src = self.broken_grok_source()
        for extra in ([], ["--no-verify"]):
            with self.subTest(extra):
                shutil.rmtree(self.paths.stable, ignore_errors=True)
                rc, out, _ = run_main("apply", *self.base(src), *extra, "all")
                self.assertEqual(rc, 1, out)
                self.assertFalse(self.config("grok").exists(), out)
                self.assertNotIn("ADDED      grok", out)

    def test_the_staging_probes_cover_every_supported_format(self) -> None:
        self.install(())
        good = T.parse_version((Path(self.paths.stable) / "VERSION").read_text())["sha"]
        res = T.apply_tools(
            self.broken_grok_source("bgrok2", SHA2), self.paths, timeout=TIMEOUT, minimal_path=False
        )
        self.assertEqual(res.status, "refused", res)
        self.assertIn("staged copy failed", res.detail)
        self.assertEqual(
            T.parse_version((Path(self.paths.stable) / "VERSION").read_text())["sha"], good
        )

    def test_the_cli_never_passes_a_platform_off_as_already_proven(self) -> None:
        self.seed_platforms()
        calls = []
        real = T.apply_platform

        def spy(*a, **kw):
            calls.append(kw.get("shim_proven"))
            return real(*a, **kw)

        with mock.patch.object(T, "apply_platform", side_effect=spy):
            rc, out, _ = run_main("apply", *self.base(self.source), "--no-verify", "all")
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(calls), len(T.ALL_KEYS))
        self.assertFalse(any(calls), calls)
        with mock.patch.object(T, "apply_platform", side_effect=spy):
            calls.clear()
            rc, out, _ = run_main(
                "apply", *self.base(self.source), "--no-verify", "all"
            )  # tools are unchanged now
        self.assertIn("UNCHANGED  tools", out)
        self.assertFalse(any(calls), calls)

    def test_apply_platform_refuses_when_only_its_own_format_is_broken(self) -> None:
        self.seed_platforms()
        self.install(())
        hook = Path(self.paths.package_dir) / "lane_guard_hook.py"
        text = hook.read_text(encoding="utf-8")
        hook.write_text(
            text.replace(
                'if fmt in ("grok", "antigravity"):', 'if fmt in ("antigravity"):'
            ),
            encoding="utf-8",
        )
        res = T.apply_platform(
            T.PLATFORMS["grok"], self.paths, now=lambda: STAMP, timeout=TIMEOUT, minimal_path=False
        )
        self.assertEqual(res.status, "refused", res)
        self.assertFalse(self.config("grok").exists())
        ok = T.apply_platform(
            T.PLATFORMS["claude"],
            self.paths,
            now=lambda: STAMP,
            timeout=TIMEOUT,
            minimal_path=False,
        )
        self.assertEqual(ok.status, "added", ok)


class PlanEchoTests(World):
    """plan never prints a line of the owner's config that is not our own entry."""

    def secrets(self) -> dict:
        return {
            "aws": "AWS_SECRET_ACCESS_KEY=" + "wJalrXUtn" + "FEMI/K7MDENG/" + "bPxRfiCYEXAMPLEKEY",
            "pw": "DB_PASSWORD=" + "hunt3r2",
            "curl": "curl -u " + "alice:" + "s3cr3t" + " https://example.invalid/x",
            "flag": "tool --password " + "pa55wd " + "--go",
            "stripe": "STRIPE=" + "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc",
            "gitlab": "GL=" + "glpat-" + "abcdefghij0123456789",
        }

    def seeded(self) -> dict:
        s = self.secrets()
        doc = claude_settings()
        doc["hooks"]["PreToolUse"].append(
            {
                "matcher": "Bash",
                "hooks": [
                    {"type": "command", "command": f"{s['aws']} {s['pw']} run", "timeout": 3},
                    {"type": "command", "command": f"{s['curl']} && {s['flag']}", "timeout": 3},
                    {"type": "command", "command": f"env {s['stripe']} {s['gitlab']} true"},
                ],
            }
        )
        write_json(self.home / ".claude" / "settings.json", doc, 0o600)
        return s

    def plan(self, *extra: str) -> str:
        rc, out, err = run_main(
            "plan",
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--sha",
            SHA,
            *extra,
        )
        self.assertEqual((rc, err), (0, ""), out)
        return out

    def test_other_hooks_are_counted_not_echoed(self) -> None:
        s = self.seeded()
        out = self.plan("claude")
        for name, secret in s.items():
            self.assertNotIn(secret, out, name)
        for fragment in (
            "hunt3r2",
            "s3cr3t",
            "pa55wd",
            "wJalrXUtn",
            "4eC39HqLyjWDarjtT1zdp7dc",
            "abcdefghij0123456789",
            "economy.py",
            "board-check",
            "command-class",
            "remote-pre",
            "Zq9fakeSecretTokenValue77",
            "notify.sh",
        ):
            self.assertNotIn(fragment, out)
        self.assertIn("other hook", out)
        self.assertIn("not shown", out)
        # the diff still shows what will be added, in diff form
        for needle in (
            "+++ ",
            "--- ",
            "@@ ",
            "+",
            f"{self.paths.stable}/lane-guard-hook --format claude",
        ):
            self.assertIn(needle, out)

    def test_an_updated_entry_shows_only_our_old_and_new_command(self) -> None:
        self.seeded()
        self.install(("claude",))
        doc = self.load("claude")
        ours = T.locate(doc, T.PLATFORMS["claude"])[0]
        ours.holder["command"] = "/old/place/lane-guard-hook --format claude"
        write_json(self.config("claude"), doc, 0o600)
        out = self.plan("claude")
        self.assertTrue(
            any(
                ln.strip().startswith("-") and "/old/place/lane-guard-hook" in ln
                for ln in out.splitlines()
            ),
            out,
        )
        self.assertTrue(
            any(
                ln.strip().startswith("+")
                and f"{self.paths.stable}/lane-guard-hook --format claude" in ln
                for ln in out.splitlines()
            ),
            out,
        )
        self.assertIn("[update]", out)
        for secret in self.secrets().values():
            self.assertNotIn(secret, out)

    def test_every_platform_style_elides_other_hooks(self) -> None:
        self.seed()
        out = self.plan()
        for needle in (
            "/x/otlp.mjs",
            "/x/node",
            "./hooks/check.sh",
            "python3 '/x/economy.py'",
            "secret-guard",
        ):
            self.assertNotIn(needle, out)
        self.assertIn("lane-guard", out)

    def test_redact_covers_the_shapes_that_used_to_leak(self) -> None:
        for name, secret, leak in (
            (
                "aws secret",
                "AWS_SECRET_ACCESS_KEY=" + "wJalrXUtn" + "FEMI/K7MDENG/" + "bPxRfiCYEXAMPLEKEY",
                "wJalrXUtn",
            ),
            ("short password", "DB_PASSWORD=" + "hunt3r2", "hunt3r2"),
            ("curl -u", "curl -u " + "alice:" + "s3cr3t" + " https://example.invalid", "s3cr3t"),
            ("--password", "tool --password " + "pa55wd --go", "pa55wd"),
            ("--password=", "tool --password=" + "pa55wd --go", "pa55wd"),
            ("stripe", "x sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc y", "4eC39HqLyjWDarjtT1zdp7dc"),
            (
                "stripe restricted",
                "x rk_live_" + "4eC39HqLyjWDarjtT1zdp7dc y",
                "4eC39HqLyjWDarjtT1zdp7dc",
            ),
            ("gitlab", "x glpat-" + "abcdefghij0123456789 y", "abcdefghij0123456789"),
            (
                "twilio sid",
                "x AC" + "0123456789abcdef" + "0123456789abcdef y",
                "0123456789abcdef0123456789abcdef",
            ),
            ("json api_key", '"api_key": "' + "abc123" + '"', "abc123"),
            ("json secret", '  "client_secret": "' + "xyz" + '"', "xyz"),
            (
                "bare 40 char secret",
                "key " + "wJalrXUtn" + "FEMI/K7MDENG/" + "bPxRfiCYEXAMPLEKEY" + " end",
                "K7MDENG",
            ),
        ):
            with self.subTest(name):
                out = T.redact(secret)
                self.assertNotIn(leak, out)
                self.assertIn("<redacted>", out)

    def test_redact_leaves_ordinary_commands_and_our_own_alone(self) -> None:
        for text in (
            "python3 ~/.claude/hooks/economy.py",
            "/usr/bin/env python3 -I -c 'import sys'",
            "'/private/var/folders/zz/abcdefghijklmn/T/lane-tools-test-x/home/apps/lane-tools/lane-guard-hook' --format claude",
            '"statusMessage": "Checking checkout location"',
            "git status",
            "ls -la /usr/local/share/man/man1/something",
        ):
            with self.subTest(text):
                self.assertEqual(T.redact(text), text)


# --------------------------------------------------------------------------- the shell prefilter in the hook shim
#
# The hook shim reads the payload with the shell and exits 0 without starting Python when the payload cannot
# trigger the guard.  The classes below prove that is a superset of the guard's own early exit and that it never
# changes an answer.  A fake python3 first on PATH records every call, so "Python did not start" is observable.

SHELLS = [("sh", "/bin/sh")] + [
    (n, p) for n in ("dash", "bash", "ksh") for p in [shutil.which(n)] if p
]


class Recorder:
    """A directory with a fake python3 that logs each call and keeps a copy of its stdin."""

    def __init__(self, root: Path) -> None:
        self.bin = root / "fakebin"
        self.bin.mkdir()
        self.log = root / "python-calls.log"
        self.stdin_copy = root / "python-stdin.bin"
        script = (
            "#!/bin/sh\n"
            f"echo called >> {shlex.quote(str(self.log))}\n"
            f"cat > {shlex.quote(str(self.stdin_copy))}\n"
            "exit 0\n"
        )
        fake = self.bin / "python3"
        fake.write_text(script, encoding="utf-8")
        os.chmod(fake, 0o755)

    def env(self, **extra: str) -> dict:
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.bin.parent)}
        env.update(extra)
        return env

    def calls(self) -> int:
        return len(self.log.read_text().splitlines()) if self.log.exists() else 0

    def reset(self) -> None:
        for p in (self.log, self.stdin_copy):
            if p.exists():
                p.unlink()


def run_bytes(
    argv: list, payload: bytes, env: dict, timeout: float = TIMEOUT, cwd: str | None = None
) -> tuple:
    p = subprocess.run(
        argv,
        input=payload,
        env=env,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    return p.returncode, p.stdout, p.stderr


def bash_payload(
    command: str, tool: str = "Bash", ensure_ascii: bool = True, **extra: object
) -> bytes:
    doc = {
        "session_id": "t",
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": {"command": command, "description": "test"},
        "cwd": "/Users/fixture-home",
    }
    doc.update(extra)
    return json.dumps(doc, ensure_ascii=ensure_ascii).encode("utf-8")


class GuardFactsTests(World):
    """What the shell scripts copy from guard.py, and what they do when it cannot be copied."""

    GUARD_TEXT = (REAL_PKG / "guard.py").read_text(encoding="utf-8")

    def guard_with(self, old: str, new: str) -> str:
        self.assertIn(old, self.GUARD_TEXT, "guard.py moved this line; update the test")
        return self.GUARD_TEXT.replace(old, new, 1)

    def test_facts_come_from_the_guard(self) -> None:
        f = T.read_guard_facts()
        self.assertEqual(f.words, tuple(G._TRIGGER.pattern.split("|")))
        self.assertEqual(f.max_chars, G.MAX_COMMAND_CHARS)
        self.assertEqual(
            f.shell_hints, tuple(dict.fromkeys(("bash",) + tuple(G._SHELL_TOOL_HINTS)))
        )
        self.assertEqual(f.problems, ())
        self.assertEqual(
            set(f.lookalikes), {"\u0130", "\u0131", "\u212a"}
        )  # dotted I, dotless i, Kelvin sign
        self.assertEqual(T.read_guard_facts(str(SCRIPTS_DIR)), f)

    def test_the_text_reader_agrees_with_the_import(self) -> None:
        # a source tree elsewhere is read as text, never run
        self.assertEqual(T.read_guard_facts(self.source.scripts_dir), T.read_guard_facts())

    def test_nothing_above_the_basic_plane_folds_onto_a_trigger_letter(self) -> None:
        letters = "".join(
            sorted({c for w in G._TRIGGER.pattern.split("|") for c in w if c.isalpha()})
        )
        cls = re.compile("[" + letters + "]", re.IGNORECASE)
        hits = [
            hex(cp)
            for cp in range(0x80, 0x110000)
            if not 0xD800 <= cp < 0xE000 and cls.fullmatch(chr(cp))
        ]
        self.assertEqual(hits, [hex(ord(c)) for c in T.read_guard_facts().lookalikes])

    def test_the_letters_lower_can_make_from_non_ascii_are_all_known(self) -> None:
        # guard._extract lower()s the tool name; a character outside ASCII whose lower() holds a letter of a shell
        # word could complete that word without its ASCII spelling, so the Muse wrapper passes such a character on.
        letters = "".join(
            sorted({c for h in T.read_guard_facts().shell_hints for c in h if c.isalpha()})
        )
        hits = [
            hex(cp)
            for cp in range(0x80, 0x110000)
            if not 0xD800 <= cp < 0xE000 and set(letters).intersection(chr(cp).lower())
        ]
        self.assertEqual(hits, [hex(ord(c)) for c in T._lower_lookalikes(letters)])
        self.assertEqual(T._lower_lookalikes(letters), ("İ",))  # dotted capital I lowers to i
        self.assertIn("*'\"tool_name\"'*İ*) return 1 ;;", T.render_muse_wrapper("/s"))

    def test_a_trigger_that_is_not_plain_words_gives_no_prefilter_and_a_warning(self) -> None:
        cases = {
            "a regex": re.compile(r"clon.|worktree|archive", re.IGNORECASE),
            "case sensitive": re.compile(r"clone|worktree|archive"),
            "upper case words": re.compile(r"Clone|Worktree", re.IGNORECASE),
            "a group": re.compile(r"(?:clone)|pull", re.IGNORECASE),
            "not even a pattern": None,
        }
        for label, rx in cases.items():
            with self.subTest(label), mock.patch.object(G, "_TRIGGER", rx):
                f = T.read_guard_facts()
                self.assertEqual(f.words, ())
                self.assertTrue(f.problems and "no prefilter" in f.problems[0].lower(), f.problems)
                shim = T.render_hook_shim(f)
                self.assertNotIn("case $_lg_in", shim)
                self.assertIn('_lg_py "$@"', shim)

    def test_a_source_tree_with_an_odd_trigger_is_read_the_same_way(self) -> None:
        odd = {
            "regex": self.guard_with('r"clone|worktree', 'r"clon.|worktree'),
            "re.I alias": self.guard_with("re.IGNORECASE", "re.I"),
            "no trigger at all": BROKEN_GUARD,
            "syntax error": "def evaluate(:\n",
        }
        for label, text in odd.items():
            with self.subTest(label):
                src = self.make_source("odd-" + label.replace(" ", "-"), guard=text)
                f = T.read_guard_facts(src.scripts_dir)
                self.assertEqual(f.words, (), f)
                self.assertTrue(f.problems, f)
        ok = self.make_source(
            "fewer",
            guard=self.guard_with(
                'r"clone|worktree|archive|codeload|tarball|zipball|fetch|pull|remote|checkout-index"\n'
                '    r"|deriveddatapath|bundlepath|ymroot|objroot|target-dir|build-path|cratch-path"',
                'r"clone|pull"',
            ),
        )
        self.assertEqual(T.read_guard_facts(ok.scripts_dir).words, ("clone", "pull"))
        gone = Path(ok.scripts_dir) / "fleet_lanes" / "guard.py"
        gone.unlink()
        self.assertEqual(T.read_guard_facts(ok.scripts_dir).words, ())

    def test_plan_and_apply_say_when_there_is_no_prefilter(self) -> None:
        src = self.make_source(
            "noprefilter", guard=self.guard_with('r"clone|worktree', 'r"clon.|worktree')
        )
        tp = T.plan_tools(src, self.paths)
        self.assertTrue(tp.warnings and "NO prefilter" in tp.warnings[0])
        self.assertNotIn("case $_lg_in", tp.hook_shim_text)
        rc, out, _ = run_main(
            "plan",
            "--home",
            str(self.home),
            "--source",
            src.scripts_dir,
            "--registry",
            src.registry,
            "--sha",
            SHA,
            "tools",
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("WARNING: ", out)
        res = T.apply_tools(src, self.paths, timeout=TIMEOUT, probes=False)
        self.assertEqual(res.status, "installed", res)
        self.assertIn("WARNING", res.detail)
        # the install is still healthy: every call reaches the guard, which is correct and only slower
        checks = T.verify_tools(self.paths, timeout=TIMEOUT)
        self.assertNotIn("FAIL", self.statuses(checks), "\n".join(c.line() for c in checks))
        self.assertEqual({c.name: c.status for c in checks}["prefilter"], "WARN")

    def test_a_normal_install_reports_a_prefilter(self) -> None:
        self.install(())
        checks = {c.name: c for c in T.verify_tools(self.paths, timeout=TIMEOUT)}
        self.assertEqual(checks["prefilter"].status, "PASS", checks["prefilter"].line())
        self.assertIn("17 trigger words", checks["prefilter"].detail)

    def test_the_generated_patterns_are_exactly_the_guards_words(self) -> None:
        text = T.render_hook_shim()
        clauses = [
            ln.strip()
            for ln in text.splitlines()
            if ln.strip().startswith("*") and ln.strip().endswith(") ;;")
        ]
        words = list(G._TRIGGER.pattern.split("|"))
        self.assertEqual(
            len(clauses), len(words) + 1 + 3, clauses
        )  # words, the \u escape, 3 lookalikes
        for word, clause in zip(words, clauses):
            self.assertEqual(clause, T._ci_glob(word) + ") ;;")
            self.assertNotIn(word, clause)  # spelled with bracket pairs, not literally
        self.assertIn("*'\\u'*) ;;", clauses)
        self.assertEqual(T.empty_prefilter(text).count(") ;;"), 0)
        self.assertIn("exit 0 ;;", T.empty_prefilter(text))  # the allow-all fall-through survives
        self.assertEqual(
            T.empty_prefilter(T.render_hook_shim(T.GuardFacts())),
            T.render_hook_shim(T.GuardFacts()),
        )
        self.assertIn(f"-le {G.MAX_COMMAND_CHARS} ]", text)

    def test_the_shim_text_is_ascii_safe_to_print(self) -> None:
        text = T.render_hook_shim()
        self.assertTrue(
            any(ord(c) > 127 for c in text)
        )  # the lookalike letters are raw bytes in the file
        printed = "\n".join(T._printable(ln) for ln in text.splitlines())
        self.assertTrue(all(ord(c) < 128 for c in printed))
        self.assertIn("<U+212A>", printed)


class PrefilterShimTests(World):
    """The installed hook shim, run for real, against the guard it fronts."""

    FORMATS = ("claude", "codex", "grok", "antigravity", "cursor", "muse")
    SHAPE = {
        "claude": "claude",
        "codex": "claude",
        "grok": "claude",
        "antigravity": "antigravity",
        "cursor": "cursor",
        "muse": "muse",
    }

    def setUp(self) -> None:
        super().setUp()
        # the shim pins FLEET_APPS_JSON to its own copy of the registry, so the frozen fixture registry goes in the copy
        Path(self.source.registry).write_text(json.dumps(F.REGISTRY_DATA), encoding="utf-8")
        self.install(())
        self.shim = self.paths.hook_shim
        self.rec = Recorder(self.tmp)

    # -- helpers

    def shim_env(self) -> dict:
        return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": F.HOME}

    def run_shim(
        self, payload: bytes, *args: str, env: dict | None = None, shell: str | None = None
    ) -> tuple:
        argv = ([shell] if shell else []) + [self.shim, *(args or ("--format", "claude"))]
        return run_bytes(argv, payload, env if env is not None else self.shim_env())

    def py_calls(self, payload: bytes, *, shell: str | None = None, env: dict | None = None) -> int:
        """How many times the fake python3 started for this payload (0 means the shell decided alone)."""
        self.rec.reset()
        rc, out, err = self.run_shim(
            payload, env=env if env is not None else self.rec.env(), shell=shell
        )
        self.assertEqual((rc, out), (0, b""), err)
        return self.rec.calls()

    def row_env(self, fx: F.GuardFixture) -> dict:
        env = dict(fx.env) if fx.env is not None else dict(F.BASE_ENV)
        env["FLEET_APPS_JSON"] = self.source.registry
        return env

    def payload_for(self, fx: F.GuardFixture, fmt: str) -> bytes:
        doc = T.probe_payload(self.SHAPE[fmt], fx.command, fx.cwd)
        if fx.scratchpad_dir:
            doc["scratchpad_dir"] = fx.scratchpad_dir
        return json.dumps(doc).encode("utf-8")

    def direct(self, payload: bytes, fmt: str, env: dict) -> tuple:
        """What `python3 -m fleet_lanes.lane_guard_hook --format FMT` prints: the module's own main(), in process."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True):
            rc = H.main(["--format", fmt], io.StringIO(payload.decode("utf-8")), out, err)
        return rc, out.getvalue().encode("utf-8")

    # -- (a) the property: the shim never changes an answer

    def test_every_fixture_row_gives_the_same_bytes_through_the_shim_and_directly(self) -> None:
        jobs = []  # (label, payload, fmt, env, expected)
        for fx in F.FIXTURES:
            env = self.row_env(fx)
            for fmt in self.FORMATS:
                payload = self.payload_for(fx, fmt)
                jobs.append((f"{fx.id}/{fmt}", payload, fmt, env, self.direct(payload, fmt, env)))
        self.assertEqual(len(jobs), len(F.FIXTURES) * len(self.FORMATS))

        def run(job: tuple) -> tuple:
            label, payload, fmt, env, _ = job
            full_env = dict(env, PATH=os.environ.get("PATH", "/usr/bin:/bin"))
            rc, out, err = run_bytes([self.shim, "--format", fmt], payload, full_env)
            return label, rc, out, err

        workers = max(2, min(8, (os.cpu_count() or 2) * 2))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            got = list(pool.map(run, jobs))
        bad = []
        for job, (label, rc, out, err) in zip(jobs, got):
            if (rc, out) != job[4]:
                bad.append(
                    f"{label}: shim {(rc, out[:160])} != direct {(job[4][0], job[4][1][:160])} stderr={err[:200]!r}"
                )
        self.assertEqual(bad[:5], [], f"{len(bad)} of {len(jobs)} differ")
        # the table really exercised both outcomes
        outcomes = {(j[4][0], bool(j[4][1])) for j in jobs}
        self.assertEqual(outcomes, {(0, True), (0, False)})

    def test_a_sample_of_rows_matches_the_real_module_run_as_a_process(self) -> None:
        rows = F.FIXTURES[::12]
        self.assertGreater(len(rows), 10)
        for fx in rows:
            env = self.row_env(fx)
            for fmt in ("claude", "cursor", "muse"):
                with self.subTest(f"{fx.id}/{fmt}"):
                    payload = self.payload_for(fx, fmt)
                    full_env = dict(env, PATH=os.environ.get("PATH", "/usr/bin:/bin"))
                    proc = run_bytes(
                        [sys.executable, "-m", "fleet_lanes.lane_guard_hook", "--format", fmt],
                        payload,
                        full_env,
                        cwd=str(SCRIPTS_DIR),
                    )
                    via_shim = run_bytes([self.shim, "--format", fmt], payload, full_env)
                    self.assertEqual((via_shim[0], via_shim[1]), (proc[0], proc[1]), via_shim[2])

    def test_a_json_escaped_trigger_word_is_still_denied(self) -> None:
        # "clone" decodes to "clone"; a prefilter that only looked at the raw text would let it through
        command = "gh repo cl\\u006fne Simple-With-Us/HogHunter /tmp/hh-verify"
        raw = (
            '{"tool_name":"Bash","tool_input":{"command":"' + command + '"},"cwd":"/Users/fixture-home"}'
        ).encode("ascii")
        self.assertNotIn(b"clone", raw)
        self.assertEqual(
            json.loads(raw)["tool_input"]["command"],
            "gh repo clone Simple-With-Us/HogHunter /tmp/hh-verify",
        )
        rc, out, err = self.run_shim(raw, env=dict(self.shim_env(), AGENT_SEAT="CLAUDE"))
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny", out)

    def test_the_shim_runs_under_every_shell_that_is_installed(self) -> None:
        self.assertIn("sh", dict(SHELLS))
        for name, shell in SHELLS:
            with self.subTest(name):
                self.assertEqual(self.py_calls(bash_payload("ls -la"), shell=shell), 0)
                self.assertEqual(self.py_calls(bash_payload("git clone x y"), shell=shell), 1)
                self.assertEqual(self.py_calls(bash_payload("git CLONE x y"), shell=shell), 1)
                self.assertEqual(
                    self.py_calls(bash_payload("echo \u212a", ensure_ascii=False), shell=shell), 1
                )
                # and the real guard behind it still denies
                rc, out, err = self.run_shim(bash_payload(T.DENY_COMMAND), shell=shell)
                self.assertEqual(rc, 0, err)
                self.assertIn(b"permissionDecision", out)

    # -- the locale: a multibyte locale must not change what the shell sees

    def shells_with_zsh_as_sh(self) -> list:
        """SHELLS plus zsh started under the name sh (its sh emulation), when zsh is installed."""
        out = list(SHELLS)
        zsh = shutil.which("zsh")
        if zsh:
            link_dir = self.tmp / "zsh-as-sh"
            link_dir.mkdir(exist_ok=True)
            link = link_dir / "sh"
            if not link.exists():
                os.symlink(zsh, link)
            out.append(("zsh-as-sh", str(link)))
        return out

    SJIS_REPRO = (
        '{"tool_name":"Bash","tool_input":{"command":"c=あclone; gh repo ${c#あ} '
        'Simple-With-Us/HogHunter /tmp/hh-verify"},"cwd":"/Users/fixture-home"}'
    ).encode()

    def test_a_multibyte_locale_cannot_hide_a_trigger_word(self) -> None:
        # In ja_JP.SJIS and zh_CN.GB18030 an ASCII byte can be the second byte of a character.  A shell that honours
        # the locale (bash and zsh do; dash does not) then reads the last byte of a UTF-8 character and the next
        # letter as one character, so a trigger word glued to a non-ASCII character would never match.  Where those
        # locales are not installed (a bare Linux image) the shell falls back to C and this passes trivially.
        raw = self.SJIS_REPRO
        direct = self.direct(raw, "claude", dict(F.BASE_ENV, FLEET_APPS_JSON=self.source.registry))
        self.assertIn(b"permissionDecision", direct[1])  # the guard denies it
        for name, shell in self.shells_with_zsh_as_sh():
            for var in ("LC_ALL", "LC_CTYPE", "LANG"):
                for locale in ("ja_JP.SJIS", "zh_CN.GB18030"):
                    with self.subTest(shell=name, var=var, locale=locale):
                        self.assertEqual(
                            self.py_calls(raw, shell=shell, env=self.rec.env(**{var: locale})), 1
                        )
        for var in ("LC_ALL", "LC_CTYPE", "LANG"):
            with self.subTest(real_guard=var):
                rc, out, err = self.run_shim(raw, env=dict(self.shim_env(), **{var: "ja_JP.SJIS"}))
                self.assertEqual(rc, 0, err)
                self.assertIn(b"permissionDecision", out)

    def test_python_gets_the_callers_locale_unchanged(self) -> None:
        env_log = self.tmp / "env.log"
        fake = self.rec.bin / "python3"
        fake.write_text(
            "#!/bin/sh\nenv > %s\ncat >/dev/null\n" % shlex.quote(str(env_log)), encoding="utf-8"
        )
        os.chmod(fake, 0o755)
        for name, shell in self.shells_with_zsh_as_sh():
            for given, line in (
                ({"LC_ALL": "ja_JP.SJIS"}, "LC_ALL=ja_JP.SJIS"),
                ({"LC_ALL": ""}, "LC_ALL="),
                ({}, None),
            ):
                with self.subTest(shell=name, given=given):
                    if env_log.exists():
                        env_log.unlink()
                    self.run_shim(
                        bash_payload("git clone x y"),
                        env=self.rec.env(LANG="ja_JP.SJIS", **given),
                        shell=shell,
                    )
                    text = env_log.read_text()
                    self.assertEqual(
                        [ln for ln in text.splitlines() if ln.startswith("LC_ALL=")],
                        [line] if line is not None else [],
                    )
                    self.assertIn("LANG=ja_JP.SJIS", text.splitlines())
                    self.assertNotIn("_lg_lc", text)

    # -- (b) a benign payload never starts Python

    def test_a_benign_payload_exits_without_starting_python(self) -> None:
        for command in (
            "ls -la",
            "git status",
            "npm test",
            "echo hello && pwd",
            "cat README.md",
            "git commit -m 'fix the thing' && git push origin HEAD",
            "python3 -m unittest discover",
            "rm -rf node_modules .next",
            "caf\u00e9 \u2014 na\u00efve \u65e5\u672c\u8a9e",
        ):
            with self.subTest(command):
                self.assertEqual(self.py_calls(bash_payload(command, ensure_ascii=False)), 0)
                for locale in ("C", "en_US.UTF-8", "ja_JP.SJIS", "zh_CN.GB18030"):
                    self.assertEqual(
                        self.py_calls(
                            bash_payload(command, ensure_ascii=False),
                            env=self.rec.env(LC_ALL=locale),
                        ),
                        0,
                    )
        for raw in (b"", b"   ", b"\n", b"not json", b"{", b"null", b"[]", b'{"tool_name":"Bash"}'):
            with self.subTest(raw=raw):
                self.assertEqual(self.py_calls(raw), 0)

    def test_a_json_escaped_non_ascii_letter_costs_a_python_start(self) -> None:
        # a \\u escape can spell any letter, so the shell cannot rule it out; only encoders that escape non-ASCII pay
        escaped = bash_payload("caf\u00e9")
        self.assertIn(b"\\u00e9", escaped)
        self.assertEqual(self.py_calls(escaped), 1)

    def test_a_benign_escape_is_not_a_reason_to_start_python(self) -> None:
        # \n, \t and \" are JSON escapes that cannot spell a letter
        doc = json.dumps({"tool_name": "Bash", "tool_input": {"command": 'echo "a"\n\tls\\'}})
        self.assertIn("\\n", doc)
        self.assertNotIn("\\u", doc)
        self.assertEqual(self.py_calls(doc.encode()), 0)

    # -- (c) every trigger word starts it, in any case

    def test_each_trigger_word_starts_python_in_any_letter_case(self) -> None:
        for word in G._TRIGGER.pattern.split("|"):
            for variant in (
                word,
                word.upper(),
                word.capitalize(),
                "".join(c.upper() if i % 2 else c for i, c in enumerate(word)),
            ):
                with self.subTest(variant):
                    self.assertEqual(self.py_calls(bash_payload(f"echo {variant}")), 1)
                    # also when the word is only in another field of the payload (a superset is fine)
                    self.assertEqual(self.py_calls(bash_payload("ls", cwd=f"/x/{variant}")), 1)

    def test_a_json_u_escape_starts_python(self) -> None:
        for raw in (
            b'{"tool_input":{"command":"gh repo cl\\u006fne a b"}}',
            b'{"a":"\\u0063lone"}',
            b"\\u",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(self.py_calls(raw), 1)

    def test_the_non_ascii_letters_that_fold_onto_a_trigger_letter_start_python(self) -> None:
        for ch in T.read_guard_facts().lookalikes:
            word = "wor" + ch + "tree" if ch == "\u212a" else "arch" + ch + "ve"
            self.assertIsNotNone(
                G._TRIGGER.search(word), "the guard's own trigger matches this spelling"
            )
            payload = bash_payload(f"git {word} add x", ensure_ascii=False)
            self.assertNotIn(b"\\u", payload)
            for locale in ("C", "en_US.UTF-8", "tr_TR.UTF-8"):
                with self.subTest(hex(ord(ch)) + " " + locale):
                    self.assertEqual(self.py_calls(payload, env=self.rec.env(LC_ALL=locale)), 1)

    def test_a_payload_over_the_guards_size_cap_goes_to_python(self) -> None:
        head = b'{"tool_name":"Bash","tool_input":{"command":"ls","description":"'
        tail = b'"}}'
        cap = G.MAX_COMMAND_CHARS
        for size, expected in ((cap - 1, 0), (cap, 0), (cap + 1, 1), (cap * 2, 1)):
            with self.subTest(size):
                pad = b"a" * (size - len(head) - len(tail))
                payload = head + pad + tail
                self.assertEqual(len(payload), size)
                self.assertEqual(self.py_calls(payload), expected)

    def test_a_big_payload_with_a_trigger_word_reaches_python_whole(self) -> None:
        big = bash_payload("echo clone", description="x" * 600_000)
        self.rec.reset()
        rc, out, _ = self.run_shim(big, env=self.rec.env())
        self.assertEqual((rc, out), (0, b""))
        self.assertEqual(self.rec.stdin_copy.read_bytes(), big)

    # -- python receives the original bytes

    def test_python_gets_the_original_bytes_unchanged(self) -> None:
        payloads = [
            bash_payload("git clone a b"),
            bash_payload("git clone a b") + b"\n",
            bash_payload("git clone a b") + b"\n\n\n",
            b"\n\n" + bash_payload("git clone a b"),
            b'{"command":"echo clone \\\\ \\" \\n \\t"}',
            b'{"a":\n"clone",\n  "b": 1}\n',
            b"clone\r\nclone\r\n",
            b"-n clone",
            b"clone %s %d \\ $HOME `date` $(id) *",
            "clone \u00e9\u2014".encode("utf-8"),
            b"clone \xff\xfe invalid utf-8",
            b"clone " + b"x" * 100_000,
        ]
        for payload in payloads:
            with self.subTest(payload=payload[:40]):
                self.rec.reset()
                rc, out, err = self.run_shim(payload, "--format", "muse", env=self.rec.env())
                self.assertEqual((rc, out), (0, b""), err)
                self.assertEqual(self.rec.calls(), 1)
                self.assertEqual(self.rec.stdin_copy.read_bytes(), payload)

    def test_the_arguments_reach_python_too(self) -> None:
        argv_log = self.tmp / "argv.log"
        fake = self.rec.bin / "python3"
        fake.write_text(
            '#!/bin/sh\nfor a in "$@"; do echo "$a"; done > %s\ncat >/dev/null\n'
            % shlex.quote(str(argv_log)),
            encoding="utf-8",
        )
        os.chmod(fake, 0o755)
        self.run_shim(
            bash_payload("git clone a b"), "--format", "cursor", "--exit2", env=self.rec.env()
        )
        self.assertEqual(argv_log.read_text().splitlines()[-3:], ["--format", "cursor", "--exit2"])

    def test_the_arguments_are_not_needed_to_decide(self) -> None:
        # an unknown or missing flag never changes the early exit
        self.assertEqual(self.py_calls(bash_payload("ls")), 0)
        rc, out, _ = self.run_shim(
            bash_payload("ls"), "--bogus", "--format", "nope", env=self.rec.env()
        )
        self.assertEqual((rc, out), (0, b""))

    def test_the_shell_variable_does_not_leak_into_pythons_environment(self) -> None:
        env_log = self.tmp / "env.log"
        fake = self.rec.bin / "python3"
        fake.write_text(
            "#!/bin/sh\nenv > %s\ncat >/dev/null\n" % shlex.quote(str(env_log)), encoding="utf-8"
        )
        os.chmod(fake, 0o755)
        self.run_shim(bash_payload("git clone " + "a" * 5000), env=self.rec.env())
        self.assertNotIn("_lg_in", env_log.read_text())
        # even if the caller exported a variable of that name, the payload is not handed to Python in its environment
        self.run_shim(bash_payload("git clone " + "a" * 5000), env=self.rec.env(_lg_in="preset"))
        self.assertNotIn("_lg_in", env_log.read_text())

    # -- (d) malformed input still ends in exit 0 with no output

    def test_malformed_input_is_an_allow_through_the_real_guard(self) -> None:
        cases = [
            b"",
            b"not json clone",
            b"{clone",
            b'{"tool_name": "Bash", "tool_input": {"command": "clone',
            b"\xff\xfe\x00clone",
            b"null",
            b"[]",
            b'"clone"',
            b"12 clone",
            b'{"tool_input": "clone"}',
            b'{"tool_name": 5, "command": "git clone x"}',
            b'{"tool_name":"Bash","tool_input":{"command":["git","clone"]}}',
            b"clone\x00 \x00",
            json.dumps(
                {"tool_name": "Bash", "tool_input": {"command": "x" * 400_000 + " clone"}}
            ).encode(),
        ]
        for raw in cases:
            with self.subTest(raw=raw[:40]):
                rc, out, err = self.run_shim(raw)
                self.assertEqual((rc, out), (0, b""), err)

    def test_a_broken_python_behind_the_shim_is_still_an_allow(self) -> None:
        guard = Path(self.paths.package_dir) / "guard.py"
        guard.write_text("def evaluate(:\n", encoding="utf-8")
        for raw in (bash_payload(T.DENY_COMMAND), bash_payload("ls")):
            rc, out, _ = self.run_shim(raw)
            self.assertEqual((rc, out), (0, b""))

    # -- (e) latency, recorded and never asserted

    def test_latency_smoke(self) -> None:
        def timed(payload: bytes, n: int) -> float:
            t0 = time.perf_counter()
            for _ in range(n):
                self.run_shim(payload)
            return (time.perf_counter() - t0) / n

        benign = timed(bash_payload("ls -la"), 5)
        python = timed(bash_payload("git clone https://example.com/x.git y"), 3)
        sys.stderr.write(
            f"\nlatency (recorded, not asserted): benign Bash call {benign * 1000:.0f} ms through the shell "
            f"prefilter, a call that reaches Python {python * 1000:.0f} ms\n"
        )
        self.assertGreater(benign, 0)

    # -- verify stays honest

    def test_verify_fails_when_the_prefilter_patterns_are_emptied(self) -> None:
        self.seed_platforms()
        self.install()
        self.assertAllPass(self.verify("claude"))
        shim = Path(self.shim)
        original = shim.read_bytes()
        shim.write_bytes(T.empty_prefilter(original.decode("utf-8")).encode("utf-8"))
        os.chmod(shim, 0o755)
        # a shim that exits 0 for everything gives the deny probe no output
        for key in T.SUPPORTED_KEYS:
            with self.subTest(key):
                checks = self.verify(key)
                # Antigravity's emptied shim still answers its contract (the explicit allow), so its
                # deny probe fails on the verdict where every other platform's fails on silence.
                self.assertFails(
                    checks, '{"decision": "deny"' if key == "antigravity" else "no output"
                )
                self.assertTrue(
                    any(c.name == "deny/login-PATH" and c.status == "FAIL" for c in checks)
                )
        # Muse Code's wrapper runs the fleet hook now, not this shim, so this edit leaves it passing (its own tests
        # break the fleet shim instead: MuseFleetGuardTests)
        self.assertAllPass(
            [
                c
                for c in T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL)
                if c.status != "SKIP"
            ]
        )
        # and verify tools sees the edit twice: the digest and the shim text
        tools = T.verify_tools(self.paths, timeout=TIMEOUT)
        self.assertFails(tools, "differs")
        self.assertFails(tools, "tree digest")
        shim.write_bytes(original)
        os.chmod(shim, 0o755)
        self.assertAllPass(self.verify("claude"))
        self.assertAllPass(T.verify_tools(self.paths, timeout=TIMEOUT))

    def test_verify_fails_when_one_trigger_word_is_missing_from_the_patterns(self) -> None:
        shim = Path(self.shim)
        text = shim.read_text(encoding="utf-8")
        cut = (
            "\n".join(
                ln for ln in text.splitlines() if ln.strip() != T._ci_glob("worktree") + ") ;;"
            )
            + "\n"
        )
        self.assertNotEqual(cut, text)
        shim.write_text(cut, encoding="utf-8")
        os.chmod(shim, 0o755)
        # the probes use "clone", so only the exact-text check can see this one
        self.assertFails(T.verify_tools(self.paths, timeout=TIMEOUT), "differs")

    def test_the_self_test_includes_the_emptied_prefilter_phase(self) -> None:
        lines: list = []
        rc = T.self_test(lines.append, timeout=TIMEOUT, minimal_path=False, source=self.source)
        text = "\n".join(lines)
        self.assertEqual(rc, 0, text)
        self.assertIn("with the prefilter patterns emptied", text)
        self.assertIn("FAIL  muse", text)


# --------------------------------------------------------------------------- Muse Code: the plugin bundle


class MuseBundleTests(World):
    def test_apply_tools_writes_the_bundle_and_the_seat_shim(self) -> None:
        res = T.apply_tools(self.source, self.paths, timeout=TIMEOUT, minimal_path=False)
        self.assertEqual(res.status, "installed", res)
        s = Path(self.paths.stable)
        manifest = s / "muse-plugin" / "fleet-lane-guard" / ".muse-plugin" / "plugin.json"
        wrapper = s / "muse-plugin" / "fleet-lane-guard" / "hooks" / "lane-guard.sh"
        seat = s / "muse-seat"
        for p in (manifest, wrapper, seat):
            self.assertTrue(p.is_file(), p)
        self.assertEqual(manifest.read_text(), T.render_muse_manifest(str(s)))
        self.assertEqual(wrapper.read_text(), T.render_muse_wrapper(str(s)))
        self.assertEqual(seat.read_text(), T.render_muse_seat())
        self.assertTrue(os.access(wrapper, os.X_OK) and os.access(seat, os.X_OK))
        self.assertEqual(stat.S_IMODE(manifest.stat().st_mode), 0o644)
        self.assertEqual(
            (
                self.paths.muse_bundle,
                self.paths.muse_manifest,
                self.paths.muse_wrapper,
                self.paths.muse_seat,
            ),
            (str(s / "muse-plugin" / "fleet-lane-guard"), str(manifest), str(wrapper), str(seat)),
        )
        # they are part of the digest, like every other file in the stable dir
        ver = T.parse_version((s / "VERSION").read_text())
        files = T.read_tree(str(s))
        files.pop("VERSION")
        self.assertEqual(ver["tree"], T.tree_digest(files))
        self.assertIn("muse-seat", files)
        self.assertIn("muse-plugin/fleet-lane-guard/hooks/lane-guard.sh", files)
        self.assertEqual(
            sorted(p.name for p in s.parent.iterdir()), ["lane", "lane-tools"]
        )  # no stage dir left over

    def test_a_second_apply_is_unchanged_and_a_changed_stable_path_is_not_a_foreign_dir(
        self,
    ) -> None:
        self.install(())
        res = T.apply_tools(self.source, self.paths, timeout=TIMEOUT, probes=False)
        self.assertEqual(res.status, "unchanged", res)
        plan = T.plan_tools(self.source, self.paths)
        self.assertEqual(plan.problems, [])
        self.assertEqual({fs.status for fs in plan.files}, {"same"})

    def test_apply_tools_heals_a_muse_file_that_lost_its_executable_bit(self) -> None:
        self.install(())
        for path in (self.paths.muse_seat, self.paths.muse_wrapper):
            with self.subTest(path):
                os.chmod(path, 0o644)
                self.assertFails(
                    [c for c in T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL)],
                    "not executable",
                )
                res = T.apply_tools(self.source, self.paths, timeout=TIMEOUT, probes=False)
                self.assertEqual(res.status, "installed", res)
                self.assertTrue(os.access(path, os.X_OK))
                self.assertEqual(
                    T.apply_tools(self.source, self.paths, timeout=TIMEOUT, probes=False).status,
                    "unchanged",
                )

    def test_the_manifest_has_the_shape_muse_validated(self) -> None:
        doc = json.loads(T.render_muse_manifest("/stable dir/lane-tools"))
        self.assertEqual((doc["schemaVersion"], doc["name"]), (1, "fleet-lane-guard"))
        self.assertEqual(doc["compat"], {"source": "native", "manifestDir": ".muse-plugin"})
        hooks = doc["capabilities"]["hooks"]
        self.assertEqual(len(hooks), 1)
        hook = hooks[0]
        self.assertEqual(
            (hook["id"], hook["event"], hook["timeoutMs"]),
            ("lane-guard", "PreToolUse", T.MUSE_HOOK_TIMEOUT_MS),
        )
        self.assertEqual(T.MUSE_HOOK_TIMEOUT_MS, 15000)
        self.assertNotIn("matcher", hook)  # Muse rejects it
        self.assertEqual(
            hook["command"],
            ["/bin/sh", "/stable dir/lane-tools/muse-plugin/fleet-lane-guard/hooks/lane-guard.sh"],
        )
        self.assertTrue(all(os.path.isabs(a) for a in hook["command"]))
        self.assertEqual(T.muse_hook_argv("/stable dir/lane-tools"), hook["command"])
        for key in ("skills", "commands", "mcpServers", "reminders"):
            self.assertEqual(doc["capabilities"][key], [])

    def test_the_wrapper_has_absolute_paths_only(self) -> None:
        text = T.render_muse_wrapper("/stable dir/it's")
        self.assertIn("_lg_guard='/stable dir/it'\"'\"'s/fleet-guard-hook'", text)
        self.assertNotIn("$HOME", text)
        self.assertNotIn("$PATH", text)

    def test_muse_validate_accepts_the_bundle_when_muse_is_installed(self) -> None:
        # Opt-in: this runs the REAL muse launcher and binary, which live outside the test's temp dir.  It goes
        # through verify_muse, so it gets exactly the confined environment the product gives it (throwaway HOME and
        # XDG dirs, auto-update off); MuseValidateEnvTests proves that environment with a fake launcher.
        if os.environ.get(REAL_MUSE_OPT_IN) != "1":
            self.skipTest(f"runs the real muse; set {REAL_MUSE_OPT_IN}=1 to run it")
        if not REAL_MUSE:
            self.skipTest("muse is not on PATH")
        self.install(())
        with mock.patch.dict(
            os.environ,
            {"PATH": os.path.dirname(REAL_MUSE) + os.pathsep + os.environ.get("PATH", "")},
        ):
            checks = {
                c.name: c for c in T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL)
            }
        self.assertEqual(checks["muse validate"].status, "PASS", checks["muse validate"].line())


def muse_shapes() -> tuple:
    """Raw hook payloads (key order, spacing and duplicate keys exactly as written) for the Muse wrapper's tool filter.

    SHELL: guard._extract reads each one as a shell call (a missing or null top-level tool key, or a shell word in
    the value it reads), so the wrapper must hand every one to the guard.  FAST: plain non-shell tool calls in the
    spellings encoders produce, which must exit before the guard.  EITHER: not shell calls, in shapes the wrapper
    cannot prove from the raw text (a shell word anywhere after the key counts), so it may pass them on (a process,
    never a wrong answer)."""
    cmd = json.dumps(T.DENY_COMMAND)
    inp = '"tool_input": {"command": %s}' % cmd
    shell = {
        "no-tool-key": '{%s, "cwd": "/"}' % inp,
        "tool_name-null": '{"tool_name": null, %s, "cwd": "/"}' % inp,
        "tool_name-null-compact": '{"tool_name":null,"tool_input":{"command":%s},"cwd":"/"}' % cmd,
        "tool_name-null-two-spaces": '{"tool_name":  null, %s, "cwd": "/"}' % inp,
        "tool_name-null-tab": '{"tool_name":\tnull, %s, "cwd": "/"}' % inp,
        "tool_name-null-newline": '{\n  "tool_name":\n    null,\n  %s,\n  "cwd": "/"\n}' % inp,
        "toolName-null": '{"toolName": null, %s, "cwd": "/"}' % inp,
        "tool_name-null+toolName-read": '{"tool_name": null, "toolName": "read", %s, "cwd": "/"}'
        % inp,
        "toolName-read+tool_name-null": '{"toolName": "read", "tool_name": null, %s, "cwd": "/"}'
        % inp,
        "nested-tool_name-no-top-key": '{"tool_input": {"command": %s, "tool_name": "x"}, "cwd": "/"}'
        % cmd,
        "nested-tool_name-first": '{"meta": {"tool_name": "read"}, %s, "cwd": "/"}' % inp,
        "tool_name-as-a-value": '{%s, "cwd": "/", "source": "tool_name"}' % inp,
        "cursor-shape+toolName-value": (
            '{"hook_event_name": "beforeShellExecution", "command": %s, "cwd": "/", '
            '"workspace_roots": ["/"], "meta": {"label": "toolName"}}' % cmd
        ),
        "bash-before-key-only": '{"cwd": "/bash", "tool_name": null, %s}' % inp,
        "toolName-Bash+nested-tool_name-read": '{"meta": {"tool_name": "read"}, "toolName": "Bash", %s, "cwd": "/"}'
        % inp,
        "duplicate-tool_name-last-Bash": '{"tool_name": "read", %s, "cwd": "/", "tool_name": "Bash"}'
        % inp,
        "duplicate-tool_name-last-null": '{"tool_name": "read", %s, "cwd": "/", "tool_name": null}'
        % inp,
        "escaped-quote-in-a-key": '{"x\\"tool_name": "read", %s, "cwd": "/"}' % inp,
        "space-before-colon-Bash": '{"tool_name" : "Bash", %s, "cwd": "/"}' % inp,
        "escaped-quote-then-bash": '{"tool_name": "x\\"bash", %s, "cwd": "/"}' % inp,
        "shell-word-glued-to-non-ascii": '{"tool_name": "あbash", %s, "cwd": "/"}' % inp,
        "json-escaped-shell-word": '{"tool_name": "\\u0062ash", %s, "cwd": "/"}' % inp,
    }
    fast = {
        "read-compact": '{"hook_event_name":"PreToolUse","tool_name":"read","tool_input":{"command":%s},"cwd":"/"}'
        % cmd,
        "read-default-separators": json.dumps(
            {
                "hook_event_name": "PreToolUse",
                "session_id": "s",
                "cwd": "/",
                "permission_mode": "default",
                "tool_name": "read",
                "tool_input": {"command": T.DENY_COMMAND},
            }
        ),
        "read-indented": json.dumps(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "read",
                "tool_input": {"command": T.DENY_COMMAND},
            },
            indent=2,
        ),
        "toolName-read": '{"toolName":"read","toolInput":{"command":%s},"cwd":"/"}' % cmd,
    }
    either = {
        "write-whose-content-says-bash": json.dumps(
            {
                "tool_name": "write",
                "tool_input": {"file_path": "/x", "content": "run it in bash: " + T.DENY_COMMAND},
                "cwd": "/",
            }
        ),
        "tool_name-number": '{"tool_name": 5, %s, "cwd": "/"}' % inp,
        "space-before-colon-read": '{"tool_name" : "read", %s, "cwd": "/"}' % inp,
        "tool_name-after-a-nested-object": '{%s, "tool_name": "read", "cwd": "/"}' % inp,
        "dotted-capital-I": '{"tool_name": "termİnal", %s, "cwd": "/"}' % inp,
        "top-level-array": '[{"tool_name": "Bash", %s, "cwd": "/"}]' % inp,
    }
    enc = lambda d: {k: v.encode("utf-8") for k, v in d.items()}
    return enc(shell), enc(fast), enc(either)


class MuseWrapperTests(World):
    """hooks/lane-guard.sh with a fake guard shim behind it: which calls reach the guard, and with what bytes."""

    def setUp(self) -> None:
        super().setUp()
        self.stable = self.tmp / "stable dir"
        self.stable.mkdir()
        self.calls = self.tmp / "guard-calls.log"
        self.stdin_copy = self.tmp / "guard-stdin.bin"
        fake = self.stable / "fleet-guard-hook"
        fake.write_text(
            "#!/bin/sh\n"
            f'echo "$@" >> {shlex.quote(str(self.calls))}\n'
            f"cat > {shlex.quote(str(self.stdin_copy))}\n"
            'echo \'{"fake": "deny"}\'\n'
            "exit 3\n",
            encoding="utf-8",
        )
        os.chmod(fake, 0o755)
        self.wrapper = self.tmp / "lane-guard.sh"
        self.wrapper.write_text(T.render_muse_wrapper(str(self.stable)), encoding="utf-8")
        os.chmod(self.wrapper, 0o755)

    def run_wrapper(self, payload: bytes, env: dict | None = None) -> tuple:
        res = T.run_argv(
            ["/bin/sh", str(self.wrapper)], payload, {} if env is None else env, TIMEOUT, cwd="/"
        )
        return res.returncode, res.stdout

    def reached(self, payload: bytes) -> bool:
        for p in (self.calls, self.stdin_copy):
            if p.exists():
                p.unlink()
        rc, out = self.run_wrapper(payload)
        self.assertEqual(rc, 0)  # always: a hook failure is never a block
        reached = self.calls.exists()
        if reached:
            self.assertEqual(self.calls.read_text().strip(), "--format muse")
            self.assertEqual(self.stdin_copy.read_bytes(), payload)
            self.assertEqual(out, b'{"fake": "deny"}\n')  # its stdout, passed through
        else:
            self.assertEqual(out, b"")
        return reached

    def payload(self, tool: str, command: str = "ls") -> bytes:
        return json.dumps(
            {
                "hook_event_name": "PreToolUse",
                "session_id": "s",
                "cwd": "/",
                "permission_mode": "default",
                "tool_name": tool,
                "tool_input": {"command": command, "description": "d"},
            }
        ).encode()

    def test_shell_tool_calls_reach_the_guard_in_any_letter_case(self) -> None:
        for tool in ("bash", "Bash", "BASH", "bAsH"):
            with self.subTest(tool):
                self.assertTrue(self.reached(self.payload(tool)))

    def test_the_other_shell_tool_words_the_guard_knows_reach_it_too(self) -> None:
        for tool in G._SHELL_TOOL_HINTS:
            with self.subTest(tool):
                self.assertTrue(self.reached(self.payload(tool)))

    def test_tools_that_are_not_shell_tools_exit_before_the_guard(self) -> None:
        for tool in (
            "read",
            "write",
            "edit",
            "grep",
            "glob",
            "web_fetch",
            "task",
            "mcp__thing__lookup",
        ):
            with self.subTest(tool):
                self.assertFalse(
                    self.reached(self.payload(tool, command="git clone https://example.com/a b"))
                )

    def test_muse_file_tool_calls_reach_the_guard(self) -> None:
        # Muse's native file tools are judged by the Muse file guard behind --format muse, so the wrapper
        # must not answer them itself:  the bare names, a namespaced name, and the toolName spelling all
        # reach the guard, while an ordinary non-shell, non-file call still exits before it.
        for doc in (
            {"tool_name": "read_file", "tool_input": {"path": "/tmp/x"}, "cwd": "/"},
            {"tool_name": "write_file", "tool_input": {"path": "/tmp/x"}, "cwd": "/"},
            {"tool_name": "edit_file", "tool_input": {"path": "/tmp/x"}, "cwd": "/"},
            {"tool_name": "muse.write_file", "tool_input": {"path": "/tmp/x"}, "cwd": "/"},
            {"toolName": "read_file", "toolInput": {"filePath": "/tmp/x"}, "cwd": "/"},
        ):
            with self.subTest(doc=doc):
                self.assertTrue(self.reached(json.dumps(doc).encode()))
        self.assertFalse(
            self.reached(
                json.dumps(
                    {"tool_name": "search", "tool_input": {"pattern": "x"}, "cwd": "/"}
                ).encode()
            )
        )

    def test_the_tool_filter_is_a_superset_not_a_parse(self) -> None:
        # the word is looked for after the tool_name key anywhere in the payload, so a non-shell tool whose input
        # mentions a shell reaches the guard, which allows it.  That costs a process, never a wrong answer.
        doc = {"tool_name": "write", "tool_input": {"file_path": "/x", "content": "run it in bash"}}
        self.assertTrue(self.reached(json.dumps(doc).encode()))
        # a word that comes BEFORE the key does not count
        before = '{"cwd": "/bash", "tool_name": "read", "tool_input": {"file_path": "/x"}}'
        self.assertFalse(self.reached(before.encode()))

    def test_a_payload_that_names_no_tool_is_passed_on(self) -> None:
        self.assertTrue(self.reached(b'{"command":"git clone a b","cwd":"/"}'))
        self.assertTrue(self.reached(b'{"toolName":"Bash","toolInput":{"command":"ls"}}'))
        self.assertFalse(self.reached(b'{"toolName":"read","toolInput":{"file_path":"/x"}}'))

    def test_a_json_escaped_tool_name_is_passed_on(self) -> None:
        self.assertTrue(self.reached(b'{"tool_name":"\\u0062ash","tool_input":{"command":"ls"}}'))

    def test_every_shape_the_guard_reads_as_a_shell_call_reaches_it(self) -> None:
        # null and missing tool keys, keys that only occur nested or as a value, odd spacing, duplicate keys
        shell, fast, _ = muse_shapes()
        for label, raw in shell.items():
            with self.subTest(label):
                self.assertTrue(self.reached(raw))
        for label, raw in fast.items():
            with self.subTest(label):
                self.assertFalse(self.reached(raw))

    def test_the_shapes_hold_under_every_installed_shell(self) -> None:
        shell, fast, _ = muse_shapes()
        for name, sh in SHELLS:
            for label, raw in list(shell.items()) + list(fast.items()):
                with self.subTest(shell=name, shape=label):
                    for p in (self.calls, self.stdin_copy):
                        if p.exists():
                            p.unlink()
                    res = T.run_argv([sh, str(self.wrapper)], raw, {}, TIMEOUT, cwd="/")
                    self.assertEqual(res.returncode, 0, res.stderr)
                    self.assertEqual(self.calls.exists(), label in shell, res.stdout)

    def test_a_lookalike_letter_in_the_tool_name_reaches_the_guard(self) -> None:
        self.assertTrue(
            self.reached('{"tool_name":"termİnal","tool_input":{"command":"ls"}}'.encode())
        )

    def test_a_big_payload_never_makes_the_wrapper_slow(self) -> None:
        # Only case globs scan the whole payload; they stay linear in every shell.  `${x#*key}` and `${x%%key*}` do
        # not (dash took 4 s on a 20 KB payload, bash 3.2 about 2 s on 256 KB), which is why the wrapper never runs
        # them on a key that is not in its first MUSE_KEY_WINDOW bytes.  A hook that times out is never a deny.
        content = ('a\\n{"b": [1]}\\\\ bash ' * 14000)[: 256 * 1024]
        shapes = {
            "key-first": (
                json.dumps({"tool_name": "read", "tool_input": {"content": content}}),
                True,
            ),
            "key-after-the-content": (
                json.dumps({"tool_input": {"content": content}, "tool_name": "read"}),
                True,
            ),
            "key-after-a-long-flat-value": (
                json.dumps({"cwd": "x" * (256 * 1024), "tool_name": "read"}),
                True,
            ),
            "no-key": (json.dumps({"tool_input": {"content": content}}), True),
            "key-first-no-shell-word": (
                json.dumps(
                    {
                        "tool_name": "read",
                        "tool_input": {"content": content.replace("bash", "bush")},
                    }
                ),
                False,
            ),
        }
        for name, sh in SHELLS:
            for label, (raw, reaches) in shapes.items():
                with self.subTest(shell=name, shape=label):
                    for p in (self.calls, self.stdin_copy):
                        if p.exists():
                            p.unlink()
                    t0 = time.perf_counter()
                    res = T.run_argv([sh, str(self.wrapper)], raw.encode(), {}, TIMEOUT, cwd="/")
                    took = time.perf_counter() - t0
                    self.assertFalse(res.timed_out)
                    self.assertEqual(
                        (res.returncode, self.calls.exists()), (0, reaches), res.stderr
                    )
                    self.assertLess(took, 20.0, f"{took:.1f}s")  # the quadratic forms take minutes
                    sys.stderr.write(f"\n{name} {label}: {took * 1000:.0f} ms (recorded)")

    def test_a_multibyte_locale_cannot_hide_a_shell_word(self) -> None:
        # In ja_JP.SJIS and zh_CN.GB18030 an ASCII byte can be the second byte of a character, so a shell that
        # honours the locale would read the last byte of a UTF-8 character and the next letter as one character.
        raw = '{"tool_name":"あbash","tool_input":{"command":"ls"}}'.encode()
        for var in ("LC_ALL", "LC_CTYPE", "LANG"):
            for locale in ("ja_JP.SJIS", "zh_CN.GB18030"):
                with self.subTest(var=var, locale=locale):
                    for p in (self.calls, self.stdin_copy):
                        if p.exists():
                            p.unlink()
                    rc, _ = self.run_wrapper(raw, env={var: locale})
                    self.assertEqual(rc, 0)
                    self.assertTrue(self.calls.exists())

    def test_the_guard_gets_the_callers_locale_unchanged(self) -> None:
        env_log = self.tmp / "guard-env.log"
        (self.stable / "fleet-guard-hook").write_text(
            f"#!/bin/sh\nenv > {shlex.quote(str(env_log))}\ncat >/dev/null\n", encoding="utf-8"
        )
        for given, line in (
            ({"LC_ALL": "ja_JP.SJIS"}, "LC_ALL=ja_JP.SJIS"),
            ({"LC_ALL": ""}, "LC_ALL="),
            ({}, None),
        ):
            with self.subTest(given=given):
                if env_log.exists():
                    env_log.unlink()
                self.run_wrapper(self.payload("bash"), env=given)
                lines = [ln for ln in env_log.read_text().splitlines() if ln.startswith("LC_ALL=")]
                self.assertEqual(lines, [line] if line is not None else [])

    def test_input_that_names_no_tool_is_passed_on_and_the_guard_decides(self) -> None:
        for raw in (b"", b"\xff\xfe", b"garbage"):
            self.assertTrue(self.reached(raw))  # exit 0 either way (asserted inside)

    def test_a_missing_guard_is_an_allow(self) -> None:
        (self.stable / "fleet-guard-hook").unlink()
        rc, out = self.run_wrapper(self.payload("bash"))
        self.assertEqual((rc, out), (0, b""))
        rc, out = self.run_wrapper(b"")
        self.assertEqual((rc, out), (0, b""))

    def test_a_guard_that_fails_cannot_become_a_block(self) -> None:
        # the fake exits 3; the wrapper still exits 0
        self.assertTrue(self.reached(self.payload("bash")))

    def test_no_environment_is_needed(self) -> None:
        rc, out = self.run_wrapper(self.payload("bash"), env={})
        self.assertEqual((rc, out), (0, b'{"fake": "deny"}\n'))

    def test_without_hint_facts_every_call_reaches_the_guard(self) -> None:
        self.wrapper.write_text(
            T.render_muse_wrapper(str(self.stable), T.GuardFacts()), encoding="utf-8"
        )
        self.assertTrue(self.reached(self.payload("read")))
        self.assertNotIn("case $_lg_in", T.render_muse_wrapper(str(self.stable), T.GuardFacts()))


class MuseWrapperRealGuardTests(World):
    """The installed wrapper with the REAL hook shim and guard behind it, run the way Muse runs it (no shell, an empty
    environment, from /), against the guard's own main() in process.  The wrapper may only ever add work, never
    change an answer: every shape must give the same bytes both ways."""

    def setUp(self) -> None:
        super().setUp()
        Path(self.source.registry).write_text(json.dumps(F.REGISTRY_DATA), encoding="utf-8")
        self.install(())
        self.registry = os.path.join(self.paths.stable, T.REGISTRY_NAME)
        self.hook_env: dict = {} if MINIMAL else {"PATH": os.environ.get("PATH", "")}

    def direct(self, raw: bytes) -> bytes:
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"FLEET_APPS_JSON": self.registry}, clear=True):
            H.main(["--format", "muse"], io.StringIO(raw.decode("utf-8")), out, io.StringIO())
        return out.getvalue().encode("utf-8")

    def via_wrapper(self, raw: bytes, env: dict | None = None) -> bytes:
        res = T.run_argv(
            T.muse_hook_argv(self.paths.stable),
            raw,
            self.hook_env if env is None else env,
            TIMEOUT,
            cwd="/",
        )
        self.assertEqual(
            (res.returncode, res.timed_out, res.error or ""), (0, False, ""), res.stderr
        )
        return res.stdout

    def test_the_wrapper_never_changes_the_guards_answer(self) -> None:
        shell, fast, either = muse_shapes()
        denied = 0
        for group in (shell, fast, either):
            for label, raw in group.items():
                with self.subTest(label):
                    want = self.direct(raw)
                    self.assertEqual(self.via_wrapper(raw), want)
                    denied += bool(want)
        # the table really holds denials: every shell shape is one, the rest are not
        self.assertEqual(denied, len(shell))
        for label, raw in shell.items():
            self.assertIn(b'"permissionDecision": "deny"', self.direct(raw), label)

    def test_a_multibyte_locale_changes_nothing(self) -> None:
        raw = '{"tool_name":"あbash","tool_input":{"command":%s},"cwd":"/"}' % json.dumps(
            T.DENY_COMMAND
        )
        want = self.direct(raw.encode("utf-8"))
        self.assertTrue(want)
        for locale in ("ja_JP.SJIS", "zh_CN.GB18030"):
            with self.subTest(locale):
                self.assertEqual(
                    self.via_wrapper(raw.encode("utf-8"), dict(self.hook_env, LC_ALL=locale)), want
                )


class MuseSeatTests(World):
    def setUp(self) -> None:
        super().setUp()
        self.install(())
        self.seat = self.paths.muse_seat
        self.fakebin = self.tmp / "muse-bin"
        self.fakebin.mkdir()
        fake = self.fakebin / "muse"
        fake.write_text(
            "#!/bin/sh\n"
            'echo "seat=$AGENT_SEAT tag=$AGENT_TAG argc=$#"\n'
            'for a in "$@"; do echo "arg=[$a]"; done\n',
            encoding="utf-8",
        )
        os.chmod(fake, 0o755)
        self.emptybin = self.tmp / "empty-bin"
        self.emptybin.mkdir()

    def run_seat(
        self, *args: str, path: str | None = None, extra: dict | None = None, via: str | None = None
    ) -> tuple:
        env = {
            "PATH": path if path is not None else f"{self.fakebin}:/usr/bin:/bin",
            "HOME": str(self.home),
        }
        env.update(extra or {})
        p = subprocess.run(
            [via or self.seat, *args],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TIMEOUT,
        )
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    def test_it_sets_the_seat_and_passes_every_argument_through(self) -> None:
        rc, out, err = self.run_seat("--model", "x y", "", "-p", 'it\'s "quoted"')
        self.assertEqual((rc, err), (0, ""), out)
        lines = out.splitlines()
        self.assertEqual(lines[0], "seat=MC tag=MC argc=5")
        self.assertEqual(
            lines[1:], ["arg=[--model]", "arg=[x y]", "arg=[]", "arg=[-p]", 'arg=[it\'s "quoted"]']
        )

    def test_it_replaces_a_seat_that_was_already_set(self) -> None:
        rc, out, _ = self.run_seat(extra={"AGENT_SEAT": "CLAUDE", "AGENT_TAG": "CLAUDE"})
        self.assertEqual((rc, out.splitlines()[0]), (0, "seat=MC tag=MC argc=0"))

    def test_the_seat_is_the_registry_tag_of_muse_code(self) -> None:
        reg = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
        tags = {s["tag"]: s for s in reg["seats"]}
        self.assertEqual(T.MUSE_SEAT_TAG, "MC")
        self.assertEqual(tags["MC"]["notesName"], "Muse Code")

    def test_it_refuses_when_muse_is_not_found(self) -> None:
        rc, out, err = self.run_seat("a", path=f"{self.emptybin}:/usr/bin:/bin")
        self.assertEqual((rc, out), (127, ""))
        self.assertIn("muse-seat: cannot find the real muse", err)

    def test_it_refuses_when_the_muse_it_finds_is_itself(self) -> None:
        (self.fakebin / "muse").unlink()
        os.symlink(self.seat, self.fakebin / "muse")
        for via in (self.seat, str(self.fakebin / "muse")):
            with self.subTest(via):
                rc, out, err = self.run_seat("a", via=via)
                self.assertEqual((rc, out), (127, ""))
                self.assertIn("is this wrapper itself", err)

    def wrapper_named_muse(self, use_exec: bool) -> Path:
        """A script named muse, first on PATH, that starts muse-seat again (the obvious way to give scripts the seat
        too).  A hop counter stops it after 5 hops, so a broken muse-seat fails the test instead of hanging it."""
        hops = self.tmp / "hops"
        if hops.exists():
            hops.unlink()
        (self.fakebin / "muse").write_text(
            "#!/bin/sh\n"
            f"echo hop >> {shlex.quote(str(hops))}\n"
            f"[ $(wc -l < {shlex.quote(str(hops))}) -gt 5 ] && exit 99\n"
            + ("exec " if use_exec else "")
            + f'{shlex.quote(self.seat)} "$@"\n',
            encoding="utf-8",
        )
        os.chmod(self.fakebin / "muse", 0o755)
        return hops

    def test_it_refuses_a_muse_script_that_starts_it_again(self) -> None:
        # -ef cannot see this: the script is a different file.  Without the guard it execs itself forever.
        for name, shell in SHELLS:
            for use_exec in (True, False):
                with self.subTest(shell=name, exec=use_exec):
                    hops = self.wrapper_named_muse(use_exec)
                    p = subprocess.run(
                        [shell, self.seat, "a"],
                        env={"PATH": f"{self.fakebin}:/usr/bin:/bin"},
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        timeout=TIMEOUT,
                    )
                    rc, out, err = p.returncode, p.stdout.decode(), p.stderr.decode()
                    self.assertEqual((rc, out), (127, ""), err)
                    self.assertEqual(
                        hops.read_text().splitlines(), ["hop"]
                    )  # one hop, then the refusal
                    self.assertIn("muse-seat: muse-seat is already running", err)

    def test_a_session_it_started_cannot_start_it_again(self) -> None:
        # The guard is an exported variable, so it is also set inside the Muse session muse-seat started.  There
        # AGENT_SEAT is already MC and plain `muse` is the way to start another session; muse-seat says so.
        rc, out, _ = self.run_seat("x")
        self.assertEqual(rc, 0)
        rc, out, err = self.run_seat("x", extra={"_MUSE_SEAT_ACTIVE": "1"})
        self.assertEqual((rc, out), (127, ""))
        self.assertIn("run muse itself", err)
        fake = self.fakebin / "muse"
        fake.write_text(
            '#!/bin/sh\necho "active=${_MUSE_SEAT_ACTIVE-unset} seat=$AGENT_SEAT"\n',
            encoding="utf-8",
        )
        rc, out, _ = self.run_seat()
        self.assertEqual((rc, out.strip()), (0, "active=1 seat=MC"))

    def test_it_refuses_a_muse_that_is_not_executable(self) -> None:
        os.chmod(self.fakebin / "muse", 0o644)
        rc, _out, err = self.run_seat("a", path=f"{self.fakebin}:{self.emptybin}")
        self.assertEqual(rc, 127)
        self.assertIn("cannot find the real muse", err)

    def test_it_works_when_started_by_name_from_path(self) -> None:
        env = {"PATH": f"{self.paths.stable}:{self.fakebin}:/usr/bin:/bin", "HOME": str(self.home)}
        p = subprocess.run(
            ["/bin/sh", "-c", "muse-seat one two"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TIMEOUT,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(b"seat=MC tag=MC argc=2", p.stdout)
        # and a symlink named muse that comes first is caught by name too
        os.symlink(self.seat, self.emptybin / "muse")
        env["PATH"] = f"{self.emptybin}:{self.paths.stable}:{self.fakebin}:/usr/bin:/bin"
        p = subprocess.run(
            ["/bin/sh", "-c", "muse"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TIMEOUT,
        )
        self.assertEqual(p.returncode, 127)
        self.assertIn(b"is this wrapper itself", p.stderr)

    def test_the_seat_shim_runs_under_every_installed_shell(self) -> None:
        for name, shell in SHELLS:
            with self.subTest(name):
                p = subprocess.run(
                    [shell, self.seat, "x"],
                    env={"PATH": f"{self.fakebin}:/usr/bin:/bin"},
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=TIMEOUT,
                )
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn(b"seat=MC tag=MC argc=1", p.stdout)


class MusePlanApplyVerifyTests(World):
    """plan, apply and verify for the muse target.  The installer never runs muse for plan or apply, never edits
    Muse's config, and says what the owner has to do."""

    def setUp(self) -> None:
        super().setUp()
        self.muse_log = self.tmp / "muse-calls.log"
        self.fakebin = self.tmp / "fake-muse-bin"
        self.fakebin.mkdir()
        self.set_fake_muse('{"valid": true}', 0)
        self.path_env = mock.patch.dict(
            os.environ, {"PATH": f"{self.fakebin}:{os.environ.get('PATH', '/usr/bin:/bin')}"}
        )
        self.path_env.start()
        self.addCleanup(self.path_env.stop)

    def set_fake_muse(self, body: str, rc: int) -> None:
        fake = self.fakebin / "muse"
        fake.write_text(
            "#!/bin/sh\n"
            f'echo "$@" >> {shlex.quote(str(self.muse_log))}\n'
            f'echo "$HOME" >> {shlex.quote(str(self.muse_log) + ".home")}\n'
            f"echo {shlex.quote(body)}\n"
            f"exit {rc}\n",
            encoding="utf-8",
        )
        os.chmod(fake, 0o755)

    def muse_calls(self) -> list:
        return self.muse_log.read_text().splitlines() if self.muse_log.exists() else []

    def base(self) -> list:
        return [
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--registry",
            self.source.registry,
            "--sha",
            SHA,
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
        ]

    # -- plan

    def test_plan_muse_prints_the_owner_actions_exactly_and_never_runs_muse(self) -> None:
        self.seed(".config/muse/settings.json")
        before = snapshot(self.tmp)
        rc, out, err = run_main("plan", *self.base(), "muse")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertEqual(snapshot(self.tmp), before)
        self.assertEqual(self.muse_calls(), [])
        bundle = shlex.quote(self.paths.muse_bundle)
        self.assertIn(f"     1. muse plugins install {bundle} --scope user\n", out)
        self.assertIn("     2. muse plugins approve fleet-lane-guard\n", out)
        self.assertIn("     3. start a new Muse Code session\n", out)
        self.assertIn(
            "OWNER ACTIONS (yours to run; this tool never edits Muse's config, and the only muse it runs "
            "is `muse plugins validate` in verify, confined to a throwaway HOME)",
            out,
        )
        self.assertIn("MUSE_EXPERIMENTAL_PLUGINS=1 may have to be set", out)
        self.assertIn("UNVERIFIED", out)
        self.assertIn(f"run {self.paths.muse_seat} instead of `muse`", out)
        self.assertIn("AGENT_SEAT=MC and AGENT_TAG=MC", out)
        self.assertIn("[plugin bundle new]", out)
        self.assertIn("/bin/sh", out)  # the manifest is shown
        self.assertNotIn('"matcher"', out)  # the manifest shown has no matcher key

    def test_plan_muse_follows_the_installed_state(self) -> None:
        self.install(())
        rc, out, _ = run_main("plan", *self.base(), "muse")
        self.assertEqual(rc, 0, out)
        self.assertIn("[plugin bundle current]", out)
        Path(self.paths.muse_wrapper).write_text("#!/bin/sh\nexit 0\n")
        rc, out, _ = run_main("plan", *self.base(), "muse")
        self.assertIn("[plugin bundle stale]", out)
        self.assertIn("changed", out)

    def test_plan_tools_lists_the_muse_files_and_the_seat_shim(self) -> None:
        rc, out, _ = run_main("plan", *self.base(), "tools")
        self.assertEqual(rc, 0, out)
        self.assertIn("new      muse-seat", out)
        self.assertIn("muse-plugin/fleet-lane-guard/hooks/lane-guard.sh", out)
        self.assertIn("muse-plugin/fleet-lane-guard/.muse-plugin/plugin.json", out)
        self.assertIn("prefilter: derived from guard.py _TRIGGER (17 words: clone, worktree", out)
        self.assertTrue(all(ord(c) < 128 for c in out), "plan output must print on any terminal")

    def test_plan_all_default_still_lists_muse_and_exits_zero(self) -> None:
        self.seed()
        rc, out, _ = run_main("plan", *self.base())
        self.assertEqual(rc, 0, out)
        self.assertIn("== muse", out)

    # -- apply

    def test_apply_muse_on_a_fresh_home_installs_the_stable_copy_with_the_bundle(self) -> None:
        self.seed(".config/muse/settings.json")
        cfg = self.home / ".config" / "muse" / "settings.json"
        cfg_before = (cfg.read_bytes(), cfg.stat().st_mtime_ns)
        rc, out, err = run_main("apply", *self.base(), "--no-verify", "muse")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertIn("INSTALLED  tools", out)  # the bundle is written with the stable copy
        self.assertIn("UNCHANGED  muse", out)
        self.assertTrue(os.access(self.paths.muse_wrapper, os.X_OK))
        self.assertEqual(
            Path(self.paths.muse_manifest).read_text(), T.render_muse_manifest(self.paths.stable)
        )
        self.assertIn(
            f"OWNER ACTION 1 muse plugins install {shlex.quote(self.paths.muse_bundle)} --scope user\n",
            out,
        )
        self.assertEqual(self.muse_calls(), [])
        self.assertEqual((cfg.read_bytes(), cfg.stat().st_mtime_ns), cfg_before)
        self.assertFalse((self.home / ".config" / "muse" / "plugins").exists())

    def test_apply_muse_refreshes_a_stale_bundle_and_leaves_a_current_one_alone(self) -> None:
        self.install(())
        Path(self.paths.muse_wrapper).write_text("#!/bin/sh\nexit 0\n")
        rc, out, _ = run_main("apply", *self.base(), "--no-verify", "muse")
        self.assertEqual(rc, 0, out)
        self.assertIn("INSTALLED  tools", out)
        self.assertEqual(
            Path(self.paths.muse_wrapper).read_text(), T.render_muse_wrapper(self.paths.stable)
        )
        before = snapshot(self.tmp)
        rc, out, _ = run_main("apply", *self.base(), "--no-verify", "muse")
        self.assertEqual(rc, 0, out)
        self.assertIn("UNCHANGED  tools", out)
        self.assertEqual(snapshot(self.tmp), before)

    def test_apply_muse_refuses_when_the_stable_copy_cannot_be_installed(self) -> None:
        stable = Path(self.paths.stable)
        stable.mkdir(parents=True)
        (stable / "mine.txt").write_text("not yours")  # a foreign stable dir
        rc, out, _ = run_main("apply", *self.base(), "--no-verify", "muse")
        self.assertEqual(rc, 1, out)
        self.assertIn("REFUSED", out)
        self.assertEqual([p.name for p in stable.iterdir()], ["mine.txt"])

    def test_apply_tools_then_muse_prints_the_owner_actions_and_never_runs_muse_or_edits_its_config(
        self,
    ) -> None:
        self.seed(".config/muse/settings.json")
        cfg = self.home / ".config" / "muse" / "settings.json"
        cfg_before = (cfg.read_bytes(), cfg.stat().st_mtime_ns)
        rc, out, err = run_main("apply", *self.base(), "--no-verify", "tools")
        self.assertEqual((rc, err), (0, ""), out)
        before = snapshot(self.tmp)
        rc, out, err = run_main("apply", *self.base(), "--no-verify", "muse")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertEqual(snapshot(self.tmp), before)  # a current stable copy: nothing is written
        self.assertEqual(self.muse_calls(), [])  # and muse is not run
        self.assertIn("UNCHANGED  tools", out)
        self.assertIn("UNCHANGED  muse", out)
        bundle = shlex.quote(self.paths.muse_bundle)
        self.assertIn(f"OWNER ACTION 1 muse plugins install {bundle} --scope user\n", out)
        self.assertIn("OWNER ACTION 2 muse plugins approve fleet-lane-guard\n", out)
        self.assertIn("OWNER ACTION 3 start a new Muse Code session\n", out)
        self.assertIn("MUSE_EXPERIMENTAL_PLUGINS=1 may be required", out)
        self.assertEqual((cfg.read_bytes(), cfg.stat().st_mtime_ns), cfg_before)
        # with the verify that normally follows, the only thing ever run is the confined validate
        rc, out, _ = run_main("apply", *self.base(), "muse")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.muse_calls(), [f"plugins validate {self.paths.muse_bundle} --json"])
        self.assertEqual((cfg.read_bytes(), cfg.stat().st_mtime_ns), cfg_before)

    def test_apply_tools_alone_never_calls_muse(self) -> None:
        rc, out, _ = run_main("apply", *self.base(), "--no-verify", "tools")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.muse_calls(), [])
        self.assertFalse((self.home / ".config").exists())  # nothing was created for Muse

    def test_apply_muse_refuses_a_stale_bundle(self) -> None:
        self.install(())
        Path(self.paths.muse_manifest).write_text("{}\n")
        res = T.apply_muse(self.paths)
        self.assertEqual(res.status, "refused", res)
        self.assertIn("not what this install_tools writes", res.detail)

    def test_the_platform_functions_route_muse_to_the_plugin_code(self) -> None:
        plat = T.PLATFORMS["muse"]
        self.assertEqual(plat.kind, "plugin")
        self.assertNotIn("muse", T.SUPPORTED_KEYS)
        self.assertEqual(T.plan_platform(plat, self.paths).action, "unsupported")
        self.assertEqual(T.apply_platform(plat, self.paths).status, "refused")  # no bundle yet
        self.install(())
        self.assertEqual(T.apply_platform(plat, self.paths).status, "unchanged")
        self.assertIn(("muse", "muse"), T.probe_formats())

    # -- verify

    def test_verify_muse_runs_the_hook_the_way_muse_does(self) -> None:
        self.install(())
        checks = T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL)
        self.assertAllPass([c for c in checks if c.status != "SKIP"])
        names = {c.name: c for c in checks}
        for n in (
            "plugin.json",
            "hooks/lane-guard.sh",
            "shim muse-seat",
            "hook command",
            "deny/hook-env",
            "deny-Bash/hook-env",
            "allow/hook-env",
            "other-tool/hook-env",
            "muse validate",
            "owner actions",
        ):
            self.assertIn(n, names)
        self.assertIn("hookSpecificOutput", names["deny/hook-env"].detail)
        self.assertEqual(names["allow/hook-env"].status, "PASS")
        self.assertEqual(names["muse validate"].status, "PASS")
        self.assertEqual(names["owner actions"].status, "SKIP")
        self.assertEqual(self.muse_calls(), [f"plugins validate {self.paths.muse_bundle} --json"])

    def test_validate_runs_with_a_throwaway_home_so_muses_own_directory_is_never_touched(
        self,
    ) -> None:
        self.install(())
        self.seed(".config/muse/settings.json")

        # The installed hook runs with an empty environment, so on Linux (/usr/bin/python3 has no
        # pycache prefix) Python writes bytecode beside the installed module.  The product allows
        # that on purpose (the tree digest and the staleness scan ignore __pycache__); only the rest
        # of the home must stay untouched.
        def without_bytecode(snap: dict) -> dict:
            return {k: v for k, v in snap.items() if "__pycache__" not in k.split(os.sep)}

        before = without_bytecode(snapshot(self.home))
        T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL)
        self.assertEqual(without_bytecode(snapshot(self.home)), before)
        homes = Path(str(self.muse_log) + ".home").read_text().splitlines()
        self.assertEqual(len(homes), 1)
        self.assertNotIn(homes[0], (str(self.home), os.path.expanduser("~")))
        self.assertTrue(os.path.basename(homes[0]).startswith("lane-muse-validate-"))
        self.assertFalse(os.path.exists(homes[0]), "the throwaway home is removed afterwards")

    def test_validate_is_confined_and_cannot_update_muse(self) -> None:
        # The real muse is a launcher that finds its install dir from its own path, not from HOME.  Unless
        # MUSE_NO_AUTO_UPDATE=1, it stamps that dir and starts a background self-update; MUSE_LAUNCHER_INSTALL=1
        # installs before anything else; XDG_CONFIG_HOME and the MUSE_ variables would point it at the real config.
        # This fake behaves like that, so a leak shows up as a file beside it.
        self.install(())
        env_log = self.tmp / "validate-env.log"
        fake = self.fakebin / "muse"
        fake.write_text(
            "#!/bin/sh\n"
            f"env > {shlex.quote(str(env_log))}\n"
            'd=$(dirname "$0")\n'
            '[ "${MUSE_LAUNCHER_INSTALL-}" = 1 ] && : > "$d/installed-by-validate"\n'
            '[ "${MUSE_NO_AUTO_UPDATE-}" = 1 ] || : > "$d/.muse-update-checked-at"\n'
            "echo '{\"valid\": true}'\n",
            encoding="utf-8",
        )
        os.chmod(fake, 0o755)
        real_xdg = self.tmp / "real-xdg"
        leaked = {
            "XDG_CONFIG_HOME": str(real_xdg / "config"),
            "XDG_DATA_HOME": str(real_xdg / "data"),
            "XDG_CACHE_HOME": str(real_xdg / "cache"),
            "XDG_STATE_HOME": str(real_xdg / "state"),
            "MUSE_LAUNCHER_INSTALL": "1",
            "MUSE_SYNC_UPDATE": "1",
            "MUSE_CHANNEL": "muse-canary",
            "MUSE_LOGIN": "1",
            "MUSE_EXPERIMENTAL_PLUGINS": "1",
        }
        with mock.patch.dict(os.environ, leaked):
            checks = {
                c.name: c for c in T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL)
            }
        self.assertEqual(checks["muse validate"].status, "PASS", checks["muse validate"].line())
        self.assertEqual(
            sorted(p.name for p in self.fakebin.iterdir()), ["muse"]
        )  # no stamp, no install
        self.assertFalse(real_xdg.exists())
        seen = dict(ln.split("=", 1) for ln in env_log.read_text().splitlines() if "=" in ln)
        scratch = seen["HOME"]
        self.assertTrue(os.path.basename(scratch).startswith("lane-muse-validate-"), scratch)
        self.assertFalse(os.path.exists(scratch), "the throwaway home is removed afterwards")
        for name in (
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
            "XDG_CACHE_HOME",
            "XDG_STATE_HOME",
            "XDG_RUNTIME_DIR",
            "TMPDIR",
            "MUSE_AUTH_PATH",
        ):
            with self.subTest(name):
                self.assertTrue(
                    seen.get(name, "").startswith(scratch + os.sep), (name, seen.get(name))
                )
        self.assertEqual((seen.get("MUSE_NO_AUTO_UPDATE"), seen.get("MUSE_LOGIN")), ("1", "0"))
        for name in ("MUSE_LAUNCHER_INSTALL", "MUSE_SYNC_UPDATE", "MUSE_CHANNEL"):
            self.assertNotIn(name, seen)
        self.assertEqual(seen.get("MUSE_EXPERIMENTAL_PLUGINS"), "1")  # a feature switch, not a path
        self.assertEqual(seen.get("PATH"), os.environ.get("PATH"))

    def test_the_probes_run_with_an_empty_environment(self) -> None:
        self.install(())
        seen: list = []
        real = T.run_argv

        def spy(argv, stdin, env, timeout, cwd=None):
            seen.append((list(argv), dict(env), cwd))
            return real(argv, stdin, env, timeout, cwd)

        with mock.patch.object(T, "run_argv", side_effect=spy):
            T.verify_muse(self.paths, timeout=TIMEOUT)  # the default: an empty environment
        hook_runs = [s for s in seen if s[0][:1] == ["/bin/sh"]]
        self.assertEqual(
            len(hook_runs), len(T._muse_cases(T._probe_integration_dir(self.paths.registry)))
        )  # nine: two deny, a ps, an allow, two other tools, three file tools
        self.assertEqual(len(hook_runs), 9)
        for argv, env, cwd in hook_runs:
            self.assertEqual((argv, env, cwd), (T.muse_hook_argv(self.paths.stable), {}, "/"))

    def test_verify_muse_without_muse_installed_is_a_skip_not_a_failure(self) -> None:
        self.install(())
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
            self.assertIsNone(shutil.which("muse"))
            checks = T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL)
        by = {c.name: c for c in checks}
        self.assertEqual(by["muse validate"].status, "SKIP")
        self.assertNotIn("FAIL", self.statuses(checks), "\n".join(c.line() for c in checks))
        self.assertEqual(self.muse_calls(), [])

    def test_verify_muse_reports_a_bundle_that_muse_rejects(self) -> None:
        self.install(())
        self.set_fake_muse('{"error": {"code": "unsupported-field"}}', 1)
        checks = {
            c.name: c for c in T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL)
        }
        self.assertEqual(checks["muse validate"].status, "FAIL")
        self.set_fake_muse('{"valid": false}', 0)
        checks = {
            c.name: c for c in T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL)
        }
        self.assertEqual(checks["muse validate"].status, "FAIL")
        self.set_fake_muse("not json at all", 0)
        checks = {
            c.name: c for c in T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL)
        }
        self.assertEqual(checks["muse validate"].status, "WARN")  # no verdict is not a failure

    def test_verify_muse_fails_when_the_wrapper_cannot_deny(self) -> None:
        self.install(())
        wrapper = Path(self.paths.muse_wrapper)
        original = wrapper.read_bytes()
        for label, text in (
            ("allows everything", "#!/bin/sh\nexit 0\n"),
            ("prints junk", "#!/bin/sh\necho junk\n"),
            ("exits non-zero", "#!/bin/sh\nexit 3\n"),
            ("hangs", "#!/bin/sh\nsleep 30\n"),
        ):
            with self.subTest(label):
                wrapper.write_text(text)
                os.chmod(wrapper, 0o755)
                checks = T.verify_muse(
                    self.paths, timeout=2.0 if label == "hangs" else TIMEOUT, minimal_path=MINIMAL
                )
                self.assertFails(checks)
                self.assertFails(checks, "differs")
                self.assertTrue(
                    any(c.name.startswith("deny") and c.status == "FAIL" for c in checks), label
                )
        wrapper.write_bytes(original)
        os.chmod(wrapper, 0o755)
        self.assertAllPass(
            [
                c
                for c in T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL)
                if c.status != "SKIP"
            ]
        )

    def test_verify_muse_fails_when_the_manifest_is_wrong(self) -> None:
        self.install(())
        manifest = Path(self.paths.muse_manifest)
        original = manifest.read_text()
        doc = json.loads(original)
        doc["capabilities"]["hooks"][0]["matcher"] = "bash"
        manifest.write_text(json.dumps(doc))
        self.assertFails(
            T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL), "matcher"
        )
        doc = json.loads(original)
        doc["capabilities"]["hooks"][0]["command"] = [
            "sh",
            "hooks/lane-guard.sh",
        ]  # relative: not found with no cwd
        manifest.write_text(json.dumps(doc))
        checks = T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL)
        self.assertFails(checks, "hook command")
        self.assertFails(checks, "not run")
        manifest.write_text("{nope")
        self.assertFails(
            T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL),
            "cannot read the hook command",
        )
        manifest.write_text(original)
        self.assertAllPass(
            [
                c
                for c in T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL)
                if c.status != "SKIP"
            ]
        )

    def test_verify_muse_fails_when_the_guard_behind_it_is_broken_or_missing(self) -> None:
        self.install(())
        guard = Path(self.paths.package_dir) / "guard.py"
        guard.write_text(BROKEN_GUARD)
        self.assertFails(
            T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL), "no output"
        )
        guard.unlink()
        os.rename(self.paths.stable, self.paths.stable + ".gone")
        checks = T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=MINIMAL)
        self.assertFails(checks, "missing")
        self.assertNotIn("PASS", {c.status for c in checks if c.name.startswith("deny")})

    def test_the_cli_verify_default_covers_muse_and_a_named_muse_works(self) -> None:
        self.seed_platforms()
        self.install()
        rc, out, err = run_main(
            "verify", "--home", str(self.home), "--timeout", str(TIMEOUT), "--no-minimal-path"
        )
        self.assertEqual((rc, err), (0, ""), out)
        self.assertRegex(out, r"PASS\s+muse\s+deny/hook-env")
        self.assertRegex(out, r"SKIP\s+muse\s+owner actions")
        rc, out, _ = run_main(
            "verify", "--home", str(self.home), "--timeout", str(TIMEOUT), *MINIMAL_ARGS, "muse"
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("-> healthy", out)
        rc, out, _ = run_main(
            "verify",
            "--home",
            str(self.home),
            "--timeout",
            str(TIMEOUT),
            *MINIMAL_ARGS,
            "--strict",
            "muse",
        )
        self.assertEqual(rc, 0, out)  # nothing the owner has to clear shows as a WARN

    def test_the_cli_verify_of_muse_fails_without_the_bundle(self) -> None:
        rc, out, _ = run_main("verify", "--home", str(self.home), "--timeout", str(TIMEOUT), "muse")
        self.assertEqual(rc, 1, out)
        self.assertIn("NOT HEALTHY", out)

    def test_the_self_test_covers_muse(self) -> None:
        lines: list = []
        rc = T.self_test(lines.append, timeout=TIMEOUT, minimal_path=False, source=self.source)
        text = "\n".join(lines)
        self.assertEqual(rc, 0, text)
        self.assertIn("FAIL  muse", text)


# --------------------------------------------------------------------------- the fleet hook: lane guard plus secret guard


def _load_secret_guard_module():
    import importlib.util

    path = Path(T.__file__).resolve().parents[1] / "hooks" / "secret-guard-pretooluse.py"
    spec = importlib.util.spec_from_file_location("secret_guard_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Commands the real secret guard denies, one family per rule (A dump of a secret file, B an authorization value in
# arguments, C ps, C2 pgrep -l, D stderr merged into a secret path, E byte-dump or cut of a key variable).
SECRET_DENY_CORPUS = (
    "cat ~/.secrets/global-api-keys",
    "head -3 /x/credentials.json",
    "xxd client_info.json",
    "tail ~/proj/.env",
    "bat ~/.ssh/id_rsa",
    "less server.pem",
    "base64 cert.p12",
    "strings server.key",
    "cut -c1-5 ~/.secrets/x",
    "od -c ~/.secrets/x | head",
    "/usr/bin/xxd ~/.secrets/x",
    "curl -H 'Authorization: Bearer abc' https://example.invalid",
    "curl -H 'Authorization:token' https://example.invalid",
    "ps aux",
    "ps -ef | grep x",
    "(ps -o comm= -p 1)",
    "x=$(ps -p 1)",
    "/bin/ps aux",
    "exec ps aux",
    "echo a\nps aux",
    "ps\taux",
    "ps aux",
    "ps　aux",
    "ps aux",
    "ps\x0baux",
    "pgrep -fl node",
    "pgrep -l x",
    "pgrep -lf y",
    "source ~/.secrets/global-api-keys 2>&1",
    "grep -c foo ~/.secrets/x 2>&1",
    "ls credentials.json 2>&1",
    'od -c <<< "$MY_API_KEY"',
    'xxd <<< "${GH_TOKEN}"',
    'printf %s "$DB_PASSWORD"',
    'cut -c1-4 <<< "$X_SECRET"',
    'hexdump -C <<< "$SENTRY_DSN"',
    'strings <<< "$LOGIN_PASSWD"',
    'base64 <<< "$APIKEY"',
    'od -c <<< "$KEY"',
)
ORDINARY_COMMANDS = (
    "git status",
    "ls -la ~/apps",
    "python3 -m unittest fleet_lanes.tests.test_x",
    "cd /Users/fixture-home/apps/lanes && ls",
    "echo hi && pwd",
    "cat README.md",
    "gh pr merge 5 --squash --auto",
    "grep -rn foo scripts | head -20",
    "sed -n 1,20p scripts/fleet_lanes/layout.py",
    "xcodebuild -scheme App build",
    "npm run build && npm test",
    "printf '%s' hello",
    "find . -name '*.py' -newer x",
)


def _payload(command: str, ascii_only: bool) -> bytes:
    return json.dumps(
        {
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": "/Users/fixture-home/apps/lanes/X/y",
            "session_id": "s1",
            "hook_event_name": "PreToolUse",
        },
        ensure_ascii=ascii_only,
    ).encode("utf-8")


class FleetShimPrefilterTests(World):
    """fleet-guard-hook starts Python only for a call one of its two guards could deny, and never skips one it could.

    The shim's `sh` prefilter is the one place where a secret-guard rule could be switched off by a mistake, so every
    rule of the real secret guard is run through it, in both JSON spellings, and the words are checked against the
    guard's own tables."""

    def setUp(self) -> None:
        super().setUp()
        self.sg = _load_secret_guard_module()
        self.bin = self.tmp / "fake-bin"
        self.bin.mkdir()
        self.marker = self.tmp / "python-started"
        py = self.bin / "python3"
        py.write_text(f"#!/bin/sh\ncat >/dev/null\ntouch {shlex.quote(str(self.marker))}\nexit 0\n")
        os.chmod(py, 0o755)
        self.shim = self.tmp / "fleet-guard-hook"
        self.shim.write_text(T.render_fleet_hook_shim())
        os.chmod(self.shim, 0o755)

    def starts_python(self, command: str, ascii_only: bool = True) -> bool:
        if self.marker.exists():
            self.marker.unlink()
        subprocess.run(
            [str(self.shim), "--format", "claude"],
            input=_payload(command, ascii_only),
            env={"PATH": f"{self.bin}:/usr/bin:/bin"},
            check=False,
            capture_output=True,
        )
        return self.marker.exists()

    def test_the_corpus_is_denied_by_the_real_secret_guard(self) -> None:
        """So the corpus stays honest: a case the guard allows would prove nothing about the prefilter."""
        for cmd in SECRET_DENY_CORPUS:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.sg.check_command(cmd))
        for cmd in ORDINARY_COMMANDS:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.sg.check_command(cmd))

    def test_every_secret_guard_deny_reaches_python_in_both_json_spellings(self) -> None:
        for cmd in SECRET_DENY_CORPUS:
            for ascii_only in (True, False):
                with self.subTest(cmd=cmd, ascii_only=ascii_only):
                    self.assertTrue(
                        self.starts_python(cmd, ascii_only),
                        "the prefilter let a denied command through",
                    )

    def test_ordinary_shell_calls_never_start_python(self) -> None:
        for cmd in ORDINARY_COMMANDS:
            with self.subTest(cmd=cmd):
                self.assertFalse(self.starts_python(cmd), "an ordinary call cost a Python start")

    def test_the_lane_guards_own_words_still_reach_python(self) -> None:
        for cmd in (
            "git clone https://example.invalid/x.git",
            "git worktree add ../x",
            "curl -L codeload.github.com/x",
            "git fetch origin",
            "gh api repos/x/y/tarball",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.starts_python(cmd))

    def test_a_json_escape_anywhere_reaches_python(self) -> None:
        raw = b'{"tool_name":"Bash","tool_input":{"command":"\\u0070s aux"}}'
        if self.marker.exists():
            self.marker.unlink()
        subprocess.run(
            [str(self.shim), "--format", "claude"],
            input=raw,
            env={"PATH": f"{self.bin}:/usr/bin:/bin"},
            check=False,
            capture_output=True,
        )
        self.assertTrue(self.marker.exists())

    def test_the_words_cover_the_secret_guards_own_tables(self) -> None:
        words = T.SECRET_WORDS

        def covered(text: str) -> bool:
            return any(w in text.lower() for w in words)

        for pat in self.sg.SECRET_FILE_PATTERNS:
            literal = re.sub(r"\(\?!.*?\)|\\b", "", pat).replace("\\", "")
            with self.subTest(pattern=pat):
                self.assertTrue(covered(literal), f"no prefilter word appears in {literal!r}")
        for part in tuple(self.sg._SECRET_PARTS) + tuple(self.sg._SECRET_SUFFIXES):
            with self.subTest(part=part):
                self.assertTrue(covered(part), f"no prefilter word appears in {part!r}")
        for needle in ("bearer", "authorization", "pgrep"):
            self.assertIn(needle, words)
        self.assertEqual(len(set(words)), len(words))

    def test_ps_followed_by_every_kind_of_white_space_reaches_python(self) -> None:
        space = re.compile(r"\s")
        for c in range(0x80, 0x10000):
            if 0xD800 <= c < 0xE000 or not space.fullmatch(chr(c)):
                continue
            with self.subTest(codepoint=hex(c)):
                cmd = f"ps{chr(c)}aux"
                self.assertIsNotNone(self.sg.check_command(cmd))
                self.assertTrue(self.starts_python(cmd, False))
        for esc in ("t", "n", "r", "f", "v"):
            raw = ('{"tool_name":"Bash","tool_input":{"command":"ps\\%saux"}}' % esc).encode()
            if self.marker.exists():
                self.marker.unlink()
            subprocess.run(
                [str(self.shim)],
                input=raw,
                env={"PATH": f"{self.bin}:/usr/bin:/bin"},
                check=False,
                capture_output=True,
            )
            self.assertTrue(self.marker.exists(), esc)

    def test_the_installed_shim_denies_the_whole_corpus_end_to_end(self) -> None:
        self.install(())
        for cmd in SECRET_DENY_CORPUS:
            with self.subTest(cmd=cmd):
                res = subprocess.run(
                    [self.paths.fleet_shim, "--format", "claude"],
                    input=_payload(cmd, True),
                    capture_output=True,
                    timeout=60,
                )
                self.assertEqual(res.returncode, 0)
                self.assertIn(b'"permissionDecision": "deny"', res.stdout)
        for cmd in ORDINARY_COMMANDS:
            with self.subTest(cmd=cmd):
                res = subprocess.run(
                    [self.paths.fleet_shim, "--format", "claude"],
                    input=_payload(cmd, True),
                    capture_output=True,
                    timeout=60,
                )
                self.assertEqual((res.returncode, res.stdout), (0, b""))

    def test_emptying_the_prefilter_makes_verify_fail(self) -> None:
        self.install(())
        shim = Path(self.paths.fleet_shim)
        shim.write_text(T.empty_prefilter(shim.read_text()))
        failed = {c.name for c in T.verify_tools(self.paths, timeout=TIMEOUT) if c.status == "FAIL"}
        self.assertIn("shim fleet-guard-hook", failed)

    def test_a_shim_made_with_lane_words_only_is_not_the_installed_one(self) -> None:
        """verify compares the installed bytes with what this tool would write, so dropping the secret words fails."""
        self.install(())
        lane_only = T.render_hook_shim(
            T.read_guard_facts(),
            module="fleet_lanes.fleet_guard_hook",
            purpose=T.FLEET_SHIM_PURPOSE,
        )
        self.assertNotEqual(lane_only, T.render_fleet_hook_shim())
        Path(self.paths.fleet_shim).write_text(lane_only)
        self.assertFails(T.verify_tools(self.paths, timeout=TIMEOUT), "shim fleet-guard-hook")


class FleetHookStableCopyTests(World):
    """fleet-guard-hook, the secret guard copy and Clutch's hooks.json travel in the stable dir with everything else."""

    def test_build_files_carries_the_fleet_hook_the_secret_guard_and_the_clutch_hooks_file(
        self,
    ) -> None:
        files = T.build_files(self.source, self.paths)
        self.assertIn("fleet-guard-hook", files)
        self.assertEqual(
            files["fleet_lanes/secret_guard.py"],
            (Path(self.source.scripts_dir) / "hooks" / "secret-guard-pretooluse.py").read_bytes(),
        )
        self.assertEqual(
            files["clutch/hooks.json"].decode(), T.render_clutch_hooks(self.paths.stable)
        )
        self.assertEqual(files["fleet-guard-hook"].decode(), T.render_fleet_hook_shim())
        for rel in ("fleet-guard-hook", "lane-guard-hook"):
            self.assertEqual(T.file_mode(rel), 0o755)
        self.assertEqual(T.file_mode("clutch/hooks.json"), 0o644)

    def test_a_source_without_the_secret_guard_is_refused(self) -> None:
        (Path(self.source.scripts_dir) / "hooks" / "secret-guard-pretooluse.py").unlink()
        with self.assertRaises(T.Refused) as cm:
            T.build_files(self.source, self.paths)
        self.assertIn("secret guard", str(cm.exception))

    def test_the_fleet_shim_has_a_prefilter_and_runs_the_fleet_module(self) -> None:
        text = T.render_fleet_hook_shim()
        self.assertIn("case $_lg_in", text)
        self.assertEqual(text, T.render_fleet_hook_shim(T.read_guard_facts()))
        no_lane_words = T.render_fleet_hook_shim(T.GuardFacts())
        self.assertNotIn(
            "case $_lg_in",
            no_lane_words,
            "without the lane guard's words there is no prefilter at all",
        )
        self.assertIn("fleet_lanes.fleet_guard_hook", no_lane_words)
        self.assertIn("fleet_lanes.fleet_guard_hook", text)
        self.assertNotIn("fleet_lanes.lane_guard_hook", text)
        self.assertIn(T.GENERATED_MARK, text)
        self.assertEqual(
            T.render_hook_shim(), T.render_hook_shim(T.read_guard_facts())
        )  # the lane shim is unchanged

    def test_both_names_are_ours_and_lookalikes_are_not(self) -> None:
        for cmd in (
            "/h/apps/lane-tools/fleet-guard-hook --format kimi",
            "'/h x/fleet-guard-hook' --format claude",
        ):
            self.assertTrue(T.is_ours(cmd), cmd)
        for cmd in ("fleet-guard-hooks-extra", "my-fleet-guard-hook-2", "ps aux"):
            self.assertFalse(T.is_ours(cmd), cmd)

    def test_the_installed_tree_has_the_new_files_and_stays_owned(self) -> None:
        self.install(())
        for rel in (
            "fleet-guard-hook",
            "clutch/hooks.json",
            "fleet_lanes/secret_guard.py",
            "fleet_lanes/fleet_guard_hook.py",
        ):
            self.assertTrue((Path(self.paths.stable) / rel).is_file(), rel)
        self.assertTrue(os.access(self.paths.fleet_shim, os.X_OK))
        plan = T.plan_tools(self.source, self.paths)
        self.assertEqual(plan.problems, [])
        self.assertEqual(plan.state, "current")
        self.assertAllPass(T.verify_tools(self.paths, timeout=TIMEOUT))

    def test_verify_tools_fails_when_the_fleet_shim_or_the_secret_guard_is_gone(self) -> None:
        self.install(())
        Path(self.paths.fleet_shim).write_text("#!/bin/sh\nexit 0\n")
        self.assertFails(T.verify_tools(self.paths, timeout=TIMEOUT), "fleet-guard-hook")
        self.install(())
        os.unlink(os.path.join(self.paths.package_dir, T.SECRET_GUARD_MODULE))
        checks = T.verify_tools(self.paths, timeout=TIMEOUT)
        self.assertTrue(
            any(c.name == "secret guard" and c.status == "FAIL" for c in checks),
            [c.line() for c in checks],
        )

    def test_the_staged_copy_is_probed_with_the_secret_case(self) -> None:
        calls: list = []
        real = T.probe_command

        def spy(command, **kw):
            calls.append((command, kw.get("secret", False), kw["fmt"]))
            return real(command, **kw)

        with mock.patch.object(T, "probe_command", side_effect=spy):
            r = T.apply_tools(self.source, self.paths, timeout=TIMEOUT, minimal_path=False)
        self.assertTrue(r.ok, r)
        fleet = [c for c in calls if "fleet-guard-hook" in c[0]]
        self.assertEqual({c[2] for c in fleet}, {"muse", "claude", "kimi"})
        self.assertTrue(all(c[1] for c in fleet))

    def test_a_staged_fleet_shim_that_cannot_deny_a_ps_is_never_swapped_in(self) -> None:
        guard_hook = Path(self.source.scripts_dir) / "fleet_lanes" / "fleet_guard_hook.py"
        guard_hook.write_text("import sys\nsys.exit(0)\n")
        r = T.apply_tools(self.source, self.paths, timeout=TIMEOUT, minimal_path=False)
        self.assertEqual(r.status, "refused", r)
        self.assertFalse(os.path.exists(self.paths.stable))

    def test_a_staged_minimax_adapter_that_cannot_deny_a_shell_call_is_never_swapped_in(
        self,
    ) -> None:
        # MM owns its adapter, so a copy whose Bash branch no longer matches tool names would allow
        # every shell call.  The shared shell probes say nothing about it; the staged MM copy is
        # probed through its own hook, compatible (Bash) and native (bash).
        adapter = Path(self.source.scripts_dir) / "fleet_lanes" / "minimax_guard_hook.py"
        text = adapter.read_text()
        damaged = text.replace(
            'if payload.get("tool_name") in ("Bash", "bash"):',
            'if payload.get("tool_name") in ():',
        )
        self.assertNotEqual(damaged, text, "the Bash branch is not where it was expected")
        adapter.write_text(damaged)
        lines: list[str] = []
        r = T.apply_tools(
            self.source, self.paths, timeout=TIMEOUT, minimal_path=False, emit=lines.append
        )
        self.assertEqual(r.status, "refused", r)
        self.assertFalse(os.path.exists(self.paths.stable))
        self.assertTrue(any(line.startswith("FAIL  staged-mm") for line in lines), "\n".join(lines))
        self.assertFalse(
            any(line.startswith("FAIL  staged-mm") and "/hook-env" in line for line in lines),
            "the file probes should still pass, so this is shell coverage",
        )

    def test_staged_minimax_secret_shell_denials_cover_both_tool_spellings(self) -> None:
        adapter = Path(self.source.scripts_dir) / "fleet_lanes" / "minimax_guard_hook.py"
        original = adapter.read_text()
        forwarding = "denial = fleet.decide(normalized, secret_guard)"
        self.assertIn(forwarding, original)
        for tool in ("Bash", "bash"):
            with self.subTest(tool=tool):
                adapter.write_text(
                    original.replace(
                        forwarding,
                        f'denial = (None, "") if payload.get("tool_name") == {tool!r} '
                        'and command.strip() == "ps aux" else fleet.decide(normalized, secret_guard)',
                    )
                )
                lines: list[str] = []
                r = T.apply_tools(
                    self.source, self.paths, timeout=TIMEOUT, minimal_path=False, emit=lines.append
                )
                self.assertEqual(r.status, "refused", r)
                self.assertFalse(os.path.exists(self.paths.stable))
                failed = [line for line in lines if line.startswith("FAIL  staged-mm")]
                self.assertTrue(failed, "\n".join(lines))
                self.assertTrue(all("secret/" in line for line in failed), "\n".join(failed))

    def test_staged_minimax_requires_the_module_backed_file_secret_policy(self) -> None:
        secret = Path(self.source.scripts_dir) / "hooks" / "secret-guard-pretooluse.py"
        original = secret.read_text()
        for damage in ("SECRET_FILE_PATTERNS = ()", "del SECRET_FILE_PATTERNS"):
            with self.subTest(damage=damage):
                secret.write_text(original + "\n" + damage + "\n")
                lines: list[str] = []
                r = T.apply_tools(
                    self.source, self.paths, timeout=TIMEOUT, minimal_path=False, emit=lines.append
                )
                self.assertEqual(r.status, "refused", r)
                self.assertFalse(os.path.exists(self.paths.stable))
                self.assertTrue(
                    any(
                        "FAIL  minimax" in line and "Read/.env/deny/hook-env" in line
                        for line in lines
                    ),
                    "\n".join(lines),
                )

    def test_probe_command_secret_case_fails_a_lane_only_command(self) -> None:
        self.install(())
        lane_only = T.hook_command(self.paths, "claude")
        checks = T.probe_command(
            lane_only,
            target="t",
            fmt="claude",
            shape="claude",
            home=str(self.home),
            timeout=TIMEOUT,
            minimal_path=False,
            secret=True,
        )
        self.assertEqual([c.name for c in checks if c.status == "FAIL"], ["secret/login-PATH"])
        both = T.probe_command(
            T.fleet_hook_command(self.paths, "claude"),
            target="t",
            fmt="claude",
            shape="claude",
            home=str(self.home),
            timeout=TIMEOUT,
            minimal_path=False,
            secret=True,
        )
        self.assertEqual({c.status for c in both}, {"PASS"})

    def test_the_exit2_contract_is_checked_as_exit_two_with_stderr(self) -> None:
        ok = T.RunResult(2, b"", b"blocked `ps` here")
        self.assertIsNone(T.check_exit2_output(ok, "`ps`"))
        self.assertIn("expected 2", T.check_exit2_output(T.RunResult(0, b"", b""), "`ps`"))
        self.assertIn(
            "stdout is not empty", T.check_exit2_output(T.RunResult(2, b"{}", b"`ps`"), "`ps`")
        )
        self.assertIn(
            "stderr does not name", T.check_exit2_output(T.RunResult(2, b"", b"nope"), "`ps`")
        )


class MuseFleetGuardTests(World):
    """Muse Code's plugin runs the fleet hook, so it denies a ps as well as a temp checkout."""

    def setUp(self) -> None:
        super().setUp()
        self.install(())

    def test_the_wrapper_hands_shell_calls_to_the_fleet_hook(self) -> None:
        text = Path(self.paths.muse_wrapper).read_text()
        self.assertIn(f"_lg_guard={shlex.quote(self.paths.fleet_shim)}", text)
        self.assertNotIn("lane-guard-hook", text)

    def test_the_manifest_names_both_guards(self) -> None:
        doc = json.loads(Path(self.paths.muse_manifest).read_text())
        self.assertEqual(doc["displayName"], "Fleet Guards")
        self.assertIn("secret guard", doc["description"])
        self.assertEqual(
            doc["name"], T.MUSE_PLUGIN_ID, "the plugin id is unchanged, so an approval is not lost"
        )

    def test_verify_muse_runs_the_secret_and_the_other_tool_probes(self) -> None:
        checks = T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=False)
        self.assertAllPass([c for c in checks if c.status != "SKIP"])
        names = {c.name for c in checks}
        self.assertTrue(
            {
                "secret/hook-env",
                "other-tool-ps/hook-env",
                "file-write-integration/hook-env",
                "file-write-tmp/hook-env",
                "file-read-secret/hook-env",
                "shim fleet-guard-hook",
            }
            <= names,
            names,
        )

    def test_a_muse_install_whose_fleet_hook_allows_everything_fails_verify(self) -> None:
        Path(self.paths.fleet_shim).write_text("#!/bin/sh\nexit 0\n")
        checks = T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=False)
        failed = {c.name for c in checks if c.status == "FAIL"}
        self.assertTrue(
            {"deny/hook-env", "secret/hook-env", "shim fleet-guard-hook"} <= failed, failed
        )

    def test_a_missing_secret_guard_fails_the_secret_and_file_allow_probes(self) -> None:
        # The Muse file guard reads the same SECRET_FILE_PATTERNS table, and a missing table refuses
        # the file operation (file_guard's shared fail-closed rule), so the /tmp write it would
        # otherwise allow fails too.  The two file denies keep passing:  their paths are refused
        # before the table is consulted.
        os.unlink(os.path.join(self.paths.package_dir, T.SECRET_GUARD_MODULE))
        checks = T.verify_muse(self.paths, timeout=TIMEOUT, minimal_path=False)
        failed = {c.name for c in checks if c.status == "FAIL"}
        self.assertEqual(failed, {"secret/hook-env", "file-write-tmp/hook-env"})


# --------------------------------------------------------------------------- clutch and kimi: a marked block

FAKE_DSH = """#!{python}
import os, sys
home = os.environ["DSH_HOME"]
path = os.path.join(home, "cordis.patch.yml")
patch = open(path).read() if os.path.exists(path) else ""
if os.path.exists({flag!r}):
    sys.stderr.write("boom: broken on purpose\\n")
    sys.exit(1)
if not any(line.startswith("- ") for line in patch.splitlines()):
    sys.exit(1)                      # the real engine exits on an empty or comment-only patch
if not os.path.isdir(os.path.join(home, "profiles")):
    sys.exit(2)
print("@deepseek-ai/dsh-base")
if "dsh-hooks-claude-code" in patch:
    print("@deepseek-ai/dsh-hooks-claude-code")
if "profile" in sys.argv:
    pass
"""


class ClutchBlockTests(World):
    def setUp(self) -> None:
        super().setUp()
        self.flag = self.tmp / "dsh-fail-flag"
        self.dsh_dir = self.home / "apps" / "clutch-runtime" / "node_modules" / ".bin"
        self.dsh_dir.mkdir(parents=True)
        dsh = self.dsh_dir / "dsh"
        dsh.write_text(FAKE_DSH.format(python=sys.executable, flag=str(self.flag)))
        os.chmod(dsh, 0o755)
        web = self.home / ".clutch" / "dsh" / "profiles" / "web"
        web.mkdir(parents=True)
        (web / "cordis.yml").write_text("plugins: []\n")
        (web / "package.json").write_text(
            '{"dsh": {"profile": {"bundles": [], "patchReload": "live"}}}'
        )
        self.plugin_dir = (
            self.home
            / ".clutch"
            / "dsh"
            / "profiles"
            / "node_modules"
            / "@deepseek-ai"
            / "dsh-hooks-claude-code"
        )
        self.plugin_dir.mkdir(parents=True)
        self.plat = T.PLATFORMS["clutch"]
        self.install(())

    @property
    def patch(self) -> Path:
        return Path(self.paths.clutch_patch)

    def apply(self, **kw):
        return T.apply_platform(
            self.plat, self.paths, now=lambda: STAMP, timeout=TIMEOUT, minimal_path=False, **kw
        )

    def test_the_platform_is_not_part_of_all_or_the_config_platforms(self) -> None:
        self.assertNotIn("clutch", T.SUPPORTED_KEYS)
        self.assertEqual(self.plat.kind, "block")
        self.assertIn("clutch", T.PLATFORM_ORDER)

    def test_plan_is_read_only_and_shows_the_block(self) -> None:
        before = snapshot(self.tmp)
        rc, out, err = run_main(
            "plan",
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--sha",
            SHA,
            "clutch",
        )
        self.assertEqual((rc, err), (0, ""), out)
        self.assertEqual(snapshot(self.tmp), before)
        self.assertIn(
            "# fleet:begin hooks-fleet-guards (managed by fleet_lanes.install_tools)", out
        )
        self.assertIn("name: '@deepseek-ai/dsh-hooks-claude-code'", out)
        self.assertIn(f"configPath: {json.dumps(self.paths.clutch_hooks)}", out)
        self.assertIn("matcher", out)  # the hooks.json is shown too
        self.assertIn("UNVERIFIED", out)
        self.assertTrue(all(ord(c) < 128 for c in out))

    def test_apply_creates_the_patch_with_a_header_and_one_block(self) -> None:
        r = self.apply()
        self.assertEqual(r.status, "added", r)
        text = self.patch.read_text()
        self.assertTrue(text.startswith("# Home-level cordis patch"))
        self.assertEqual(text.count("# fleet:begin hooks-fleet-guards"), 1)
        self.assertIn("- insert:\n    - id: fleet-hooks-guards\n", text)
        self.assertIn("the dump names @deepseek-ai/dsh-hooks-claude-code", r.detail)
        self.assertIn("patchReload: web live", r.detail)
        hooks = json.loads(Path(self.paths.clutch_hooks).read_text())
        entry = hooks["hooks"]["PreToolUse"][0]
        self.assertEqual(entry["matcher"], "bash")
        self.assertEqual(entry["hooks"][0]["command"], T.fleet_hook_command(self.paths, "claude"))
        self.assertEqual(stat.S_IMODE(self.patch.stat().st_mode), 0o600)

    def test_a_second_apply_changes_nothing(self) -> None:
        self.apply()
        before = snapshot(self.tmp)
        r = self.apply()
        self.assertEqual(r.status, "unchanged", r)
        self.assertEqual(snapshot(self.tmp), before)

    def test_verify_passes_and_names_the_engine_proof(self) -> None:
        self.apply()
        checks = T.verify_block(self.plat, self.paths, timeout=TIMEOUT, minimal_path=False)
        self.assertAllPass([c for c in checks if c.status != "SKIP"])
        names = {c.name for c in checks}
        self.assertTrue(
            {
                "block",
                "hooks.json",
                "hook command",
                "dsh --dump-config",
                "secret/login-PATH",
                "patch reload",
            }
            <= names,
            names,
        )
        reload_check = [c for c in checks if c.name == "patch reload"]
        self.assertEqual([c.status for c in reload_check], ["SKIP"])
        self.assertIn("patchReload: web live", reload_check[0].detail)
        self.assertNotIn("read once", reload_check[0].detail)

    def test_the_engine_is_found_at_the_shared_install_under_the_apps_folder(self) -> None:
        # A host that keeps the engine at <apps>/cli/dsh rather than at the standalone clone
        # must still be able to prove the patch, or the block refuses to write it.
        (self.home / "apps" / "clutch-runtime" / "node_modules" / ".bin" / "dsh").unlink()
        shared = self.home / "apps" / "cli" / "dsh" / "node_modules" / ".bin" / "dsh"
        shared.parent.mkdir(parents=True)
        shared.write_text(FAKE_DSH.format(python=sys.executable, flag=str(self.flag)))
        os.chmod(shared, 0o755)
        r = self.apply()
        self.assertEqual(r.status, "added", r)

    def test_the_message_names_every_place_the_engine_is_looked_for(self) -> None:
        (self.home / "apps" / "clutch-runtime" / "node_modules" / ".bin" / "dsh").unlink()
        r = self.apply()
        self.assertNotEqual(r.status, "added", r)
        detail = r.detail.replace(os.sep, "/")
        self.assertIn("clutch-runtime", detail)
        self.assertIn("cli/dsh", detail)

    def test_the_owners_patch_entries_survive_and_a_backup_is_made(self) -> None:
        mine = (
            "# my layer\n- id: typert-gateway\n  config:\n    websocketHeartbeatIntervalMs: 15000\n"
        )
        self.patch.write_text(mine)
        os.chmod(self.patch, 0o640)
        r = self.apply()
        self.assertEqual(r.status, "added", r)
        self.assertTrue(self.patch.read_text().startswith(mine + "\n# fleet:begin"))
        self.assertEqual(stat.S_IMODE(self.patch.stat().st_mode), 0o640)
        backups = self.backups(self.patch.parent)
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), mine)

    def test_a_plugin_link_that_dangles_refuses_the_write_and_fails_verify(self) -> None:
        self.plugin_dir.rmdir()
        os.symlink(self.tmp / "gone" / "dsh-hooks-claude-code", self.plugin_dir)
        r = self.apply()
        self.assertEqual(r.status, "refused", r)
        self.assertIn("no longer exists", r.detail)
        self.assertIn("Restart clutch-web first", r.detail)
        self.assertFalse(self.patch.exists())
        r = self.apply(check_dsh=False)
        self.assertEqual(r.status, "added", r)
        checks = T.verify_block(self.plat, self.paths, timeout=TIMEOUT, minimal_path=False)
        failed = [c for c in checks if c.status == "FAIL"]
        self.assertEqual(
            [c.name for c in failed],
            ["dsh --dump-config"],
            "the plugin cannot load, so verify says so",
        )
        self.assertIn("no longer exists", failed[0].detail)

    def test_a_plugin_that_is_not_linked_at_all_refuses_the_write(self) -> None:
        self.plugin_dir.rmdir()
        r = self.apply()
        self.assertEqual(r.status, "refused", r)
        self.assertIn("is not linked under", r.detail)

    def test_apply_reports_when_each_profile_reads_the_patch(self) -> None:
        headless = self.home / ".clutch" / "dsh" / "profiles" / "headless"
        headless.mkdir()
        (headless / "cordis.yml").write_text("plugins: []\n")
        (headless / "package.json").write_text('{"dsh": {"profile": {"patchReload": "startup"}}}')
        r = self.apply()
        self.assertEqual(r.status, "added", r)
        self.assertIn("patchReload: headless startup, web live", r.detail)
        self.assertIn("reaches the running web engine at once", r.detail)
        self.assertIn("headless read it at their next start", r.detail)

    def test_the_engine_rejecting_the_patch_refuses_the_write(self) -> None:
        mine = "- id: a\n"
        self.patch.write_text(mine)
        self.flag.write_text("x")
        r = self.apply()
        self.assertEqual(r.status, "refused", r)
        self.assertIn("Clutch check does not accept", r.detail)
        self.assertEqual(self.patch.read_text(), mine)
        self.assertEqual(self.backups(self.patch.parent), [])

    def test_without_the_engine_the_write_is_refused_unless_the_owner_says_so(self) -> None:
        os.unlink(self.dsh_dir / "dsh")
        r = self.apply()
        self.assertEqual(r.status, "refused", r)
        self.assertIn("--no-dsh-check", r.detail)
        self.assertFalse(self.patch.exists())
        r = self.apply(check_dsh=False)
        self.assertEqual(r.status, "added", r)
        self.assertIn("NOT checked with the engine", r.detail)

    def test_an_explicit_engine_path_is_used(self) -> None:
        other = self.tmp / "other-dsh"
        other.write_text(FAKE_DSH.format(python=sys.executable, flag=str(self.flag)))
        os.chmod(other, 0o755)
        os.unlink(self.dsh_dir / "dsh")
        self.assertEqual(self.apply(dsh_bin=str(other)).status, "added")

    def test_a_clutch_that_is_not_installed_is_skipped(self) -> None:
        shutil.rmtree(self.home / ".clutch")
        r = self.apply()
        self.assertEqual(r.status, "skipped", r)
        self.assertFalse((self.home / ".clutch").exists())

    def test_a_missing_hooks_file_or_shim_means_run_apply_tools_first(self) -> None:
        Path(self.paths.clutch_hooks).write_text("{}\n")
        self.assertIn("apply tools", self.apply().detail)
        self.install(())
        os.chmod(self.paths.fleet_shim, 0o644)
        r = self.apply()
        self.assertEqual(r.status, "refused")
        self.assertIn("apply tools", r.detail)

    def test_a_patch_that_is_not_a_list_or_has_broken_markers_is_refused(self) -> None:
        self.patch.write_text("plugins:\n  - a\n")
        self.assertIn("not a top-level YAML list", self.apply().detail)
        self.patch.write_text(
            "- id: a\n# fleet:begin hooks-fleet-guards (managed by x)\n- insert: []\n"
        )
        self.assertEqual(self.apply().status, "refused")

    def test_a_lane_only_shim_is_refused_because_it_cannot_deny_a_ps(self) -> None:
        shutil.copy(self.paths.hook_shim, self.paths.fleet_shim)
        r = self.apply()
        self.assertEqual(r.status, "refused", r)
        self.assertIn("fails its probes", r.detail)

    def test_an_installed_but_unwired_clutch_is_a_skip_unless_named(self) -> None:
        checks = T.verify_block(self.plat, self.paths, timeout=TIMEOUT, minimal_path=False)
        self.assertEqual([c.status for c in checks], ["SKIP"])
        self.assertIn("not wired", checks[0].detail)
        rc, out, _ = run_main(
            "verify", "--home", str(self.home), "--timeout", str(TIMEOUT), "--no-minimal-path"
        )
        self.assertRegex(out, r"SKIP\s+clutch\s+block\s+not wired")
        self.assertRegex(out, r"SKIP\s+kimi\s+platform")
        self.assertNotIn(
            "NOT HEALTHY", out, "an opt-in platform nobody wired must not make a bare verify fail"
        )
        self.assertEqual(rc, 0, out)
        rc, out, _ = run_main(
            "verify",
            "--home",
            str(self.home),
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
            "clutch",
        )
        self.assertEqual(rc, 1, out)
        self.assertIn("(named explicitly)", out)
        self.patch.write_text("# no block here\n- id: a\n")
        self.assertEqual([c.status for c in T.verify_block(self.plat, self.paths)], ["SKIP"])

    def test_verify_fails_with_an_edited_hooks_file(self) -> None:
        self.apply()
        Path(self.paths.clutch_hooks).write_text('{"hooks": {}}\n')
        checks = T.verify_block(self.plat, self.paths, timeout=TIMEOUT, minimal_path=False)
        self.assertTrue(any(c.name == "hooks.json" and c.status == "FAIL" for c in checks))
        self.assertTrue(any(c.name == "hook command" and c.status == "FAIL" for c in checks))

    def test_verify_fails_when_the_shim_allows_everything(self) -> None:
        self.apply()
        Path(self.paths.fleet_shim).write_text("#!/bin/sh\nexit 0\n")
        checks = T.verify_block(self.plat, self.paths, timeout=TIMEOUT, minimal_path=False)
        failed = {c.name for c in checks if c.status == "FAIL"}
        self.assertTrue({"deny/login-PATH", "secret/login-PATH"} <= failed, failed)

    def test_verify_fails_when_the_engine_stops_accepting_the_file(self) -> None:
        self.apply()
        self.flag.write_text("x")
        checks = T.verify_block(self.plat, self.paths, timeout=TIMEOUT, minimal_path=False)
        self.assertTrue(any(c.name == "dsh --dump-config" and c.status == "FAIL" for c in checks))

    def test_verify_skips_a_tool_that_is_not_installed(self) -> None:
        shutil.rmtree(self.home / ".clutch")
        self.assertEqual([c.status for c in T.verify_block(self.plat, self.paths)], ["SKIP"])

    def test_the_command_line_applies_tools_first_and_wires_clutch(self) -> None:
        shutil.rmtree(self.paths.stable)
        base = [
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--registry",
            self.source.registry,
            "--sha",
            SHA,
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
        ]
        rc, out, err = run_main("apply", *base, "clutch")
        self.assertEqual(rc, 0, out + err)
        self.assertRegex(out, r"INSTALLED\s+tools")
        self.assertRegex(out, r"ADDED\s+clutch")
        self.assertIn("NEXT       clutch", out)
        self.assertIn("no restart for a `patchReload: live` profile", out)
        self.assertNotIn("pm2 restart clutch-web", out)
        self.assertIn("verify: ", out)
        self.assertTrue(self.patch.is_file())

    def test_the_command_line_honours_no_dsh_check(self) -> None:
        os.unlink(self.dsh_dir / "dsh")
        base = [
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--registry",
            self.source.registry,
            "--sha",
            SHA,
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
            "--no-verify",
        ]
        rc, out, _ = run_main("apply", *base, "clutch")
        self.assertEqual(rc, 1, out)
        rc, out, _ = run_main("apply", *base, "--no-dsh-check", "clutch")
        self.assertEqual(rc, 0, out)


KIMI_CONFIG = """default_model = "k2"

[providers.kimi]
type = "kimi"
base_url = "https://api.example.invalid/v1"

[[hooks]]
event = "Notification"
command = "terminal-notifier -message done"
"""


class KimiBlockTests(World):
    def setUp(self) -> None:
        super().setUp()
        keep = [
            d
            for d in os.environ.get("PATH", "").split(os.pathsep)
            if d and not os.path.exists(os.path.join(d, "kimi"))
        ]
        scrub = mock.patch.dict(
            os.environ, {"PATH": os.pathsep.join(keep)}
        )  # never reach the real kimi
        scrub.start()
        self.addCleanup(scrub.stop)
        (self.home / ".kimi-code").mkdir()
        self.plat = T.PLATFORMS["kimi"]
        self.install(())
        self.fake_kimi(
            "All checked config files are valid.", 0
        )  # a machine without kimi is tested on its own below

    @property
    def cfg(self) -> Path:
        return Path(self.paths.kimi_config)

    def apply(self, **kw):
        return T.apply_platform(
            self.plat, self.paths, now=lambda: STAMP, timeout=TIMEOUT, minimal_path=False, **kw
        )

    def verify(self):
        return T.verify_block(self.plat, self.paths, timeout=TIMEOUT, minimal_path=False)

    @staticmethod
    def without_comments(text: str) -> str:
        """What Kimi Code's own TOML writer leaves of a file: every comment line gone, the tables kept."""
        return "\n".join(ln for ln in text.split("\n") if not ln.lstrip().startswith("#"))

    def fleet_entries(self, text: str | None = None) -> list:
        import tomllib

        hooks = tomllib.loads(text if text is not None else self.cfg.read_text()).get("hooks", [])
        return [h for h in hooks if T.is_ours(h.get("command"))]

    def fake_kimi(self, body: str, rc: int = 0, log: Path | None = None) -> Path:
        d = self.tmp / "fake-kimi-bin"
        d.mkdir(exist_ok=True)
        k = d / "kimi"
        record = (
            f'echo "$@" >> {shlex.quote(str(log))}; env | sort >> {shlex.quote(str(log) + ".env")}\n'
            if log
            else ""
        )
        k.write_text("#!/bin/sh\n" + record + f"echo {shlex.quote(body)}\nexit {rc}\n")
        os.chmod(k, 0o755)
        patcher = mock.patch.dict(
            os.environ, {"PATH": f"{d}:{os.environ.get('PATH', '/usr/bin:/bin')}"}
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        return k

    def test_apply_appends_one_hooks_block_that_parses(self) -> None:
        self.cfg.write_text(KIMI_CONFIG)
        r = self.apply()
        self.assertEqual(r.status, "added", r)
        text = self.cfg.read_text()
        self.assertTrue(text.startswith(KIMI_CONFIG + "\n# fleet:begin hooks-fleet-guards"))
        import tomllib

        hooks = tomllib.loads(text)["hooks"]
        self.assertEqual(len(hooks), 2, "the owner's [[hooks]] entry is still there")
        mine = hooks[1]
        self.assertEqual(
            sorted(mine),
            ["command", "event", "matcher", "timeout"],
            "Kimi allows exactly these four fields",
        )
        self.assertEqual(
            (mine["event"], mine["matcher"], mine["timeout"]), ("PreToolUse", "Bash", 5)
        )
        self.assertEqual(mine["command"], T.fleet_hook_command(self.paths, "kimi"))
        self.assertTrue(mine["command"].endswith("--format kimi"))
        backups = self.backups(self.cfg.parent)
        self.assertEqual([b.read_text() for b in backups], [KIMI_CONFIG])

    def test_the_backup_of_a_world_readable_config_is_owner_only(self) -> None:
        self.cfg.write_text(KIMI_CONFIG)
        os.chmod(self.cfg, 0o644)
        self.apply()
        (backup,) = self.backups(self.cfg.parent)
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), T.BACKUP_MODE)
        self.assertEqual(T.BACKUP_MODE, 0o600)
        self.assertEqual(
            stat.S_IMODE(self.cfg.stat().st_mode), 0o644, "the config itself keeps its mode"
        )

    def test_a_missing_config_is_created(self) -> None:
        r = self.apply()
        self.assertEqual(r.status, "added", r)
        self.assertIn("(new file)", r.detail)
        self.assertEqual(self.cfg.read_text().count("[[hooks]]"), 1)
        self.assertEqual(self.backups(self.cfg.parent), [])

    def test_a_second_apply_changes_nothing(self) -> None:
        self.cfg.write_text(KIMI_CONFIG)
        self.apply()
        before = snapshot(self.tmp)
        self.assertEqual(self.apply().status, "unchanged")
        self.assertEqual(snapshot(self.tmp), before)

    def test_a_changed_command_is_replaced_in_place(self) -> None:
        self.cfg.write_text(KIMI_CONFIG)
        self.apply()
        self.cfg.write_text(
            self.cfg.read_text().replace(self.paths.fleet_shim, "/old/fleet-guard-hook")
            + "tail = 1\n"
        )
        r = self.apply()
        self.assertEqual(r.status, "updated", r)
        text = self.cfg.read_text()
        self.assertNotIn("/old/fleet-guard-hook", text)
        self.assertTrue(text.endswith("tail = 1\n"))

    def test_a_top_level_hooks_key_is_refused_because_the_file_would_not_load(self) -> None:
        text = "hooks = []\n"
        self.cfg.write_text(text)
        r = self.apply()
        self.assertEqual(r.status, "refused", r)
        self.assertEqual(self.cfg.read_text(), text)

    def test_read_only_symlinked_and_non_text_configs_are_refused(self) -> None:
        self.cfg.write_text(KIMI_CONFIG)
        os.chmod(self.cfg, 0o444)
        self.assertIn("read-only", self.apply().detail)
        os.chmod(self.cfg, 0o644)
        self.cfg.unlink()
        target = self.tmp / "elsewhere.toml"
        target.write_text("x = 1\n")
        os.symlink(target, self.cfg)
        self.assertIn("symlink", self.apply().detail)
        self.cfg.unlink()
        self.cfg.write_bytes(b"\xff\xfe\x00")
        self.assertEqual(self.apply().status, "refused")

    def test_kimi_doctor_runs_on_a_scratch_copy_with_auto_install_off(self) -> None:
        log = self.tmp / "kimi-calls.log"
        self.fake_kimi("All checked config files are valid.", 0, log)
        self.cfg.write_text(KIMI_CONFIG)
        r = self.apply()
        self.assertEqual(r.status, "added", r)
        self.assertIn("doctor accepts", r.detail)
        self.assertEqual(log.read_text().strip(), "doctor")
        env = (Path(str(log) + ".env")).read_text()
        kh = [ln for ln in env.splitlines() if ln.startswith("KIMI_CODE_HOME=")][0].split("=", 1)[1]
        self.assertNotEqual(os.path.realpath(kh), os.path.realpath(self.home / ".kimi-code"))
        self.assertNotIn(f"HOME={self.home}\n", env + "\n")

    def test_kimi_doctor_rejecting_the_new_file_refuses_the_write(self) -> None:
        self.fake_kimi("config.toml: unknown field", 1)
        self.cfg.write_text(KIMI_CONFIG)
        r = self.apply()
        self.assertEqual(r.status, "refused", r)
        self.assertIn("doctor rejects", r.detail)
        self.assertEqual(self.cfg.read_text(), KIMI_CONFIG)

    # ---- Kimi Code rewrites config.toml through its own TOML writer, which drops every comment (so the markers)

    def test_a_kimi_rewrite_that_strips_the_markers_is_still_found_and_not_doubled(self) -> None:
        self.cfg.write_text(KIMI_CONFIG)
        self.apply()
        stripped = self.without_comments(self.cfg.read_text())
        self.assertNotIn("fleet:begin", stripped)
        self.cfg.write_text(stripped)
        before = snapshot(self.tmp)
        r = self.apply()
        self.assertEqual(r.status, "unchanged", r)
        self.assertIn("lost its markers", r.detail)
        self.assertEqual(snapshot(self.tmp), before, "nothing is rewritten or backed up")
        self.assertEqual(len(self.fleet_entries()), 1, "no second entry")

    def test_verify_passes_with_a_warn_when_the_markers_were_stripped(self) -> None:
        self.cfg.write_text(KIMI_CONFIG)
        self.apply()
        self.cfg.write_text(self.without_comments(self.cfg.read_text()))
        checks = self.verify()
        self.assertAllPass([c for c in checks if c.status != "SKIP"])
        block = [c for c in checks if c.name == "block"]
        self.assertEqual([c.status for c in block], ["WARN"])
        self.assertIn("markers are gone", block[0].detail)
        self.assertEqual([c.status for c in checks if c.name == "hook command"], ["PASS"])
        self.assertTrue(
            {"deny/login-PATH", "secret/login-PATH", "allow/login-PATH"} <= {c.name for c in checks}
        )

    def test_a_stale_entry_without_markers_is_replaced_in_place_by_one_marked_block(self) -> None:
        self.cfg.write_text(KIMI_CONFIG)
        self.apply()
        stale = self.without_comments(self.cfg.read_text()).replace(
            'matcher = "Bash"', 'matcher = "Nothing"'
        )
        self.cfg.write_text(stale)
        self.assertFails(self.verify(), "not what this install_tools writes")
        r = self.apply()
        self.assertEqual(r.status, "updated", r)
        text = self.cfg.read_text()
        self.assertEqual(text.count("# fleet:begin hooks-fleet-guards"), 1)
        self.assertEqual(len(self.fleet_entries(text)), 1)
        self.assertEqual(self.fleet_entries(text)[0]["matcher"], "Bash")
        self.assertIn(
            'command = "terminal-notifier -message done"',
            text,
            "the owner's own entry is untouched",
        )
        self.assertEqual(self.apply().status, "unchanged")
        self.assertAllPass([c for c in self.verify() if c.status != "SKIP"])

    def test_duplicate_entries_collapse_into_one(self) -> None:
        self.cfg.write_text(KIMI_CONFIG)
        self.apply()
        one = self.without_comments(self.cfg.read_text())
        entry = (
            '[[hooks]]\nevent = "PreToolUse"\nmatcher = "Bash"\ncommand = '
            + json.dumps(T.fleet_hook_command(self.paths, "kimi"))
            + "\ntimeout = 5\n"
        )
        self.cfg.write_text(
            one.rstrip("\n") + "\n\n" + entry
        )  # what a second unmarked apply used to append
        self.assertEqual(len(self.fleet_entries()), 2)
        r = self.apply()
        self.assertEqual(r.status, "updated", r)
        self.assertEqual(len(self.fleet_entries()), 1)
        self.assertEqual(self.cfg.read_text().count("[[hooks]]"), 2, "the owner's entry and ours")

    def test_a_duplicate_outside_an_intact_block_is_removed_and_verify_warns_first(self) -> None:
        self.cfg.write_text(KIMI_CONFIG)
        self.apply()
        entry = (
            '[[hooks]]\nevent = "PreToolUse"\nmatcher = "Bash"\ncommand = '
            + json.dumps(T.fleet_hook_command(self.paths, "kimi"))
            + "\ntimeout = 5\n"
        )
        self.cfg.write_text(self.cfg.read_text() + "\n" + entry)
        self.assertIn("duplicate", {c.name for c in self.verify() if c.status == "WARN"})
        r = self.apply()
        self.assertEqual(r.status, "updated", r)
        self.assertEqual(len(self.fleet_entries()), 1)
        self.assertEqual(self.cfg.read_text().count("# fleet:begin"), 1)
        self.assertNotIn("duplicate", {c.name for c in self.verify() if c.status == "WARN"})

    def test_the_fleet_hook_in_a_form_that_is_not_edited_is_refused_never_appended(self) -> None:
        for text in (
            'hooks = [{ event = "PreToolUse", matcher = "Bash", command = "%s" }]\n'
            % T.fleet_hook_command(self.paths, "kimi"),
            '[[hooks]]\nevent = "PreToolUse"\ncommand = """\n%s\n"""\n'
            % T.fleet_hook_command(self.paths, "kimi"),
            '[x]\nnote = "%s"\n' % T.fleet_hook_command(self.paths, "kimi"),
        ):
            with self.subTest(text=text):
                self.cfg.write_text(text)
                r = self.apply()
                self.assertEqual(r.status, "refused", r)
                self.assertEqual(self.cfg.read_text(), text)

    def test_literal_strings_and_a_changed_key_order_are_read_the_way_kimi_writes_them(
        self,
    ) -> None:
        cmd = T.fleet_hook_command(self.paths, "kimi")
        self.cfg.write_text(
            KIMI_CONFIG
            + "\n[[hooks]]\ntimeout = 5\ncommand = '"
            + cmd
            + '\'\nmatcher = "Bash"\nevent = "PreToolUse"\n'
        )
        r = self.apply()
        self.assertEqual(r.status, "unchanged", r)
        self.assertAllPass([c for c in self.verify() if c.status != "SKIP"])

    # ---- finding the kimi binary, and what happens when there is none

    def test_kimi_doctor_falls_back_to_the_binary_under_kimi_code_home(self) -> None:
        keep = [
            d
            for d in os.environ.get("PATH", "").split(os.pathsep)
            if d and not os.path.exists(os.path.join(d, "kimi"))
        ]
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join(keep)}):
            self.assertIsNone(T.find_kimi(str(self.home)))
            binary = self.home / ".kimi-code" / "bin" / "kimi"
            binary.parent.mkdir()
            binary.write_text("#!/bin/sh\necho 'All checked config files are valid.'\nexit 0\n")
            os.chmod(binary, 0o755)
            self.assertEqual(T.find_kimi(str(self.home)), str(binary))
            self.cfg.write_text(KIMI_CONFIG)
            r = self.apply()
            self.assertEqual(r.status, "added", r)
            self.assertIn(f"{binary} doctor accepts", r.detail)

    def test_no_kimi_binary_refuses_the_write_unless_the_check_is_switched_off(self) -> None:
        keep = [
            d
            for d in os.environ.get("PATH", "").split(os.pathsep)
            if d and not os.path.exists(os.path.join(d, "kimi"))
        ]
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join(keep)}):
            self.cfg.write_text(KIMI_CONFIG)
            r = self.apply()
            self.assertEqual(r.status, "refused", r)
            self.assertIn("--no-kimi-check", r.detail)
            self.assertEqual(self.cfg.read_text(), KIMI_CONFIG)
            r = self.apply(check_kimi=False)
            self.assertEqual(r.status, "added", r)
            self.assertIn("NOT checked", r.detail)
            rc, out, _ = run_main(
                "verify",
                "--home",
                str(self.home),
                "--timeout",
                str(TIMEOUT),
                "--no-minimal-path",
                "kimi",
            )
            self.assertRegex(out, r"SKIP\s+kimi\s+kimi doctor")

    def test_kimi_not_installed_is_skipped(self) -> None:
        shutil.rmtree(self.home / ".kimi-code")
        self.assertEqual(self.apply().status, "skipped")
        self.assertFalse((self.home / ".kimi-code").exists())

    def test_verify_proves_the_exit2_contract_and_the_secret_case(self) -> None:
        self.apply()
        checks = T.verify_block(self.plat, self.paths, timeout=TIMEOUT, minimal_path=False)
        self.assertAllPass([c for c in checks if c.status != "SKIP"])
        names = {c.name for c in checks}
        self.assertTrue(
            {
                "block",
                "hook command",
                "deny/login-PATH",
                "secret/login-PATH",
                "allow/login-PATH",
                "config.toml",
            }
            <= names,
            names,
        )
        self.assertEqual([c.status for c in checks if c.name == "fires"], ["SKIP"])

    def test_verify_fails_when_the_hook_stops_blocking(self) -> None:
        self.apply()
        Path(self.paths.fleet_shim).write_text("#!/bin/sh\nexit 0\n")
        failed = {
            c.name
            for c in T.verify_block(self.plat, self.paths, timeout=TIMEOUT, minimal_path=False)
            if c.status == "FAIL"
        }
        self.assertTrue({"deny/login-PATH", "secret/login-PATH"} <= failed, failed)

    def test_an_installed_but_unwired_kimi_is_a_skip_unless_named(self) -> None:
        self.cfg.write_text(KIMI_CONFIG)
        checks = T.verify_block(self.plat, self.paths, timeout=TIMEOUT, minimal_path=False)
        self.assertEqual([c.status for c in checks], ["SKIP"])
        self.assertIn("not wired", checks[0].detail)
        rc, out, _ = run_main(
            "verify",
            "--home",
            str(self.home),
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
            "kimi",
        )
        self.assertEqual(rc, 1, out)
        self.assertIn("(named explicitly)", out)

    def test_verify_fails_with_an_edited_block(self) -> None:
        self.cfg.write_text(KIMI_CONFIG)
        self.apply()
        self.cfg.write_text(self.cfg.read_text().replace('matcher = "Bash"', 'matcher = "Nothing"'))
        self.assertFails(
            T.verify_block(self.plat, self.paths, timeout=TIMEOUT, minimal_path=False),
            "not what this install_tools writes",
        )

    def test_the_command_line_wires_kimi_after_apply_tools(self) -> None:
        shutil.rmtree(self.paths.stable)
        base = [
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--registry",
            self.source.registry,
            "--sha",
            SHA,
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
        ]
        rc, out, err = run_main("apply", *base, "kimi")
        self.assertEqual(rc, 0, out + err)
        self.assertRegex(out, r"ADDED\s+kimi")
        self.assertIn("NEXT       kimi", out)

    def test_plan_shows_the_block_and_writes_nothing(self) -> None:
        before = snapshot(self.tmp)
        rc, out, err = run_main(
            "plan",
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--sha",
            SHA,
            "kimi",
        )
        self.assertEqual((rc, err), (0, ""), out)
        self.assertEqual(snapshot(self.tmp), before)
        self.assertIn("[[hooks]]", out)
        self.assertIn("--format kimi", out)
        self.assertIn("UNVERIFIED", out)

    def test_default_plan_and_verify_list_both_block_platforms_without_failing_on_absent_tools(
        self,
    ) -> None:
        shutil.rmtree(self.home / ".kimi-code")
        rc, out, _ = run_main(
            "plan", "--home", str(self.home), "--source", self.source.scripts_dir, "--sha", SHA
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("== clutch", out)
        self.assertIn("== kimi", out)
        rc, out, _ = run_main(
            "verify", "--home", str(self.home), "--timeout", str(TIMEOUT), "--no-minimal-path"
        )
        self.assertRegex(out, r"SKIP\s+clutch\s+platform")
        self.assertRegex(out, r"SKIP\s+kimi\s+platform")


# --------------------------------------------------------------------------- minimax: a plugin bundle under ~/.minimax/plugins


class MinimaxProbeBytesTests(unittest.TestCase):
    def test_configuration_refusal_is_not_a_successful_policy_probe(self):
        def run(command, payload, env, timeout):
            doc = json.loads(payload)
            path = next(iter(doc["tool_input"].values()))
            reason = "MiniMax SECRET_FILE_PATTERNS is unavailable"
            output = json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny", "permissionDecisionReason": reason
            }}).encode() if ".env" in path else b""
            return T.RunResult(0, output, b"")

        with mock.patch.object(T, "registry_tree", return_value="ExampleRepo"):
            with mock.patch.object(T, "run_shell", side_effect=run):
                checks = T.probe_minimax_files("hook", "/synthetic-home", "registry", 1, True)
        env_check = next(check for check in checks if check.name == "Read/.env/deny/hook-env")
        self.assertEqual(env_check.status, "FAIL")
        self.assertIn("required file policy", env_check.detail)
        self.assertIn("SECRET_FILE_PATTERNS", env_check.detail)


class MinimaxBundleTests(World):
    """MiniMax Code takes hooks from a local plugin: a real directory with .claude-plugin/plugin.json and hooks/hooks.json."""

    def setUp(self) -> None:
        super().setUp()
        (self.home / ".minimax" / "plugins").mkdir(parents=True)
        self.plat = T.PLATFORMS["minimax"]
        self.install(())

    @property
    def bundle(self) -> Path:
        return self.home / ".minimax" / "plugins" / "fleet-guard"

    def apply(self, **kw):
        return T.apply_platform(self.plat, self.paths, timeout=TIMEOUT, minimal_path=False, **kw)

    def base(self) -> list:
        return [
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--registry",
            self.source.registry,
            "--sha",
            SHA,
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
        ]

    def hooks(self) -> dict:
        return json.loads((self.bundle / "hooks" / "hooks.json").read_text(encoding="utf-8"))

    def verify_mm(self) -> list:
        return T.verify_minimax(self.paths, timeout=TIMEOUT, minimal_path=False)

    def test_required_registry_refusal_is_structured_by_the_verify_cli(self) -> None:
        self.assertEqual(self.apply().status, "added")
        registry = Path(self.paths.registry)
        for raw in (None, "[]", '{"apps": []}'):
            with self.subTest(registry=raw):
                if raw is None:
                    registry.unlink()
                else:
                    registry.write_text(raw)
                rc, out, err = run_main(
                    "verify",
                    "--home",
                    str(self.home),
                    "--timeout",
                    str(TIMEOUT),
                    "--no-minimal-path",
                    "minimax",
                )
                self.assertEqual(rc, 1, out)
                self.assertIn("REFUSED required integration registry", out)
                self.assertIn(str(registry), out)
                self.assertEqual(err, "")

    def test_the_registry_refusal_names_the_source_registry_not_the_staged_copy(self) -> None:
        # The staged copy is deleted with the stage, so its path is not actionable: the refusal
        # has to name the registry the operator must repair.
        Path(self.source.registry).write_text(json.dumps({"apps": [], "seats": []}))
        lines: list[str] = []
        r = T.apply_tools(
            self.source, self.paths, timeout=TIMEOUT, minimal_path=False, emit=lines.append
        )
        self.assertEqual(r.status, "refused", r)
        failed = [line for line in lines if "registry-tree" in line]
        self.assertTrue(failed, "\n".join(lines))
        self.assertIn(self.source.registry, failed[0])

    # -- where it sits in the platform table

    def test_it_is_in_all_but_not_a_config_file_platform(self) -> None:
        self.assertEqual(self.plat.kind, "bundle")
        self.assertNotIn("minimax", T.SUPPORTED_KEYS)
        self.assertIn("minimax", T.ALL_KEYS)
        self.assertEqual(T.ALL_KEYS[: len(T.SUPPORTED_KEYS)], T.SUPPORTED_KEYS)
        self.assertIn(("claude", "claude"), T.fleet_probe_formats())
        self.assertEqual(T._expand(["mm"], ())[0], ["minimax"])  # the seat tag is an alias
        self.assertIn("minimax", T._expand(["all"], ())[0])
        self.assertEqual(T._expand(["mm"], ())[1], {"minimax"})

    # -- plan

    def test_plan_is_read_only_and_shows_both_files(self) -> None:
        before = snapshot(self.tmp)
        rc, out, err = run_main(
            "plan",
            "--home",
            str(self.home),
            "--source",
            self.source.scripts_dir,
            "--sha",
            SHA,
            "minimax",
        )
        self.assertEqual((rc, err), (0, ""), out)
        self.assertEqual(snapshot(self.tmp), before)
        self.assertFalse(self.bundle.exists())
        for needle in (
            "[new]",
            ".claude-plugin/plugin.json",
            "hooks/hooks.json",
            '"matcher": "Bash|Read|Write|Edit|bash|read|write|edit"',
            "minimax-guard-hook",
            '"timeout": 10',
            "UNVERIFIED",
            "No SessionStart seat hook",
        ):
            self.assertIn(needle, out)
        self.assertTrue(all(ord(c) < 128 for c in out))

    def test_default_plan_and_verify_list_it_without_failing_when_the_tool_is_absent(self) -> None:
        shutil.rmtree(self.home / ".minimax")
        rc, out, _ = run_main(
            "plan", "--home", str(self.home), "--source", self.source.scripts_dir, "--sha", SHA
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("== minimax", out)
        rc, out, _ = run_main(
            "verify", "--home", str(self.home), "--timeout", str(TIMEOUT), "--no-minimal-path"
        )
        self.assertRegex(out, r"SKIP\s+minimax\s+platform")

    # -- apply

    def test_apply_writes_a_real_directory_with_the_hook_and_is_idempotent(self) -> None:
        r = self.apply()
        self.assertEqual(r.status, "added", r)
        self.assertTrue(self.bundle.is_dir() and not self.bundle.is_symlink())
        manifest = json.loads(
            (self.bundle / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["name"], "fleet-guard")
        doc = self.hooks()
        self.assertEqual(set(doc), {"hooks"})
        self.assertEqual(set(doc["hooks"]), {"PreToolUse"})
        (group,) = doc["hooks"]["PreToolUse"]
        self.assertEqual(group["matcher"], "Bash|Read|Write|Edit|bash|read|write|edit")
        (hook,) = group["hooks"]
        self.assertEqual(hook["type"], "command")
        self.assertEqual(hook["command"], T.minimax_hook_command(self.paths))
        self.assertTrue(hook["command"].endswith("minimax-guard-hook"))
        # The command carries the seat in an env prefix, so the hook path is its last word and
        # the executable the guard resolves is the hook, not the prefix.
        self.assertTrue(os.path.isabs(hook["command"].split()[-1]))
        self.assertEqual(
            T.hook_command_executable(hook["command"]), hook["command"].split()[-1]
        )
        self.assertIs(type(hook["timeout"]), int)
        self.assertTrue(1 <= hook["timeout"] <= 10, hook)
        # nothing else is written: no stage directory is left behind, and plugins/ holds only our plugin
        self.assertEqual(sorted(p.name for p in (self.home / ".minimax").iterdir()), ["plugins"])
        self.assertEqual(
            sorted(p.name for p in (self.home / ".minimax" / "plugins").iterdir()), ["fleet-guard"]
        )
        after = snapshot(self.tmp)
        r = self.apply()
        self.assertEqual(r.status, "unchanged", r)
        self.assertEqual(snapshot(self.tmp), after)

    def test_apply_through_the_cli_with_the_seat_alias_runs_apply_tools_first_and_verifies(
        self,
    ) -> None:
        shutil.rmtree(self.paths.stable)
        rc, out, err = run_main("apply", *self.base(), "mm")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertRegex(out, r"INSTALLED\s+tools")
        self.assertRegex(out, r"ADDED\s+minimax")
        self.assertIn("NEXT       minimax", out)
        self.assertRegex(out, r"PASS\s+minimax\s+deny/login-PATH")
        self.assertRegex(out, r"PASS\s+minimax\s+secret/login-PATH")
        self.assertIn("-> healthy", out)

    def test_apply_all_reaches_it_and_skips_it_when_the_tool_is_absent(self) -> None:
        self.seed_platforms()
        rc, out, err = run_main("apply", *self.base(), "--no-verify", "all")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertRegex(out, r"ADDED\s+minimax")
        shutil.rmtree(self.home / ".minimax")
        rc, out, _ = run_main("apply", *self.base(), "--no-verify", "all")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"SKIPPED\s+minimax")
        self.assertFalse(
            (self.home / ".minimax").exists()
        )  # skipping never creates the tool's home
        rc, out, _ = run_main(
            "apply", *self.base(), "--no-verify", "minimax"
        )  # named: not installed is a failure
        self.assertEqual(rc, 1, out)

    def test_a_stale_bundle_of_ours_is_replaced(self) -> None:
        self.assertEqual(self.apply().status, "added")
        hooks = self.bundle / "hooks" / "hooks.json"
        hooks.write_text(
            hooks.read_text(encoding="utf-8").replace('"timeout": 10', '"timeout": 3'),
            encoding="utf-8",
        )
        updated = self.apply()
        self.assertEqual(updated.status, "updated")
        self.assertIsNotNone(updated.backup)
        self.assertTrue((Path(updated.backup) / "hooks" / "hooks.json").is_file())
        self.assertEqual(self.hooks()["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"], 10)
        self.assertEqual(
            sorted(p.name for p in (self.home / ".minimax").iterdir()),
            [".fleet-guard-backups", "plugins"],
        )
        self.assertEqual(
            sorted(p.name for p in (self.home / ".minimax" / "plugins").iterdir()), ["fleet-guard"]
        )

    def test_unexpected_post_exchange_error_retains_minimax_old_backup(self) -> None:
        self.assertEqual(self.apply().status, "added")
        hooks = self.bundle / "hooks" / "hooks.json"
        hooks.write_text(
            hooks.read_text(encoding="utf-8").replace('"timeout": 10', '"timeout": 3'),
            encoding="utf-8",
        )
        old_fingerprint = T._directory_fingerprint(str(self.bundle))
        real_exchange = T._native_exchange

        def exchange(stage: str, final: str) -> None:
            real_exchange(stage, final)
            if final == str(self.bundle):
                raise ValueError("injected error after MiniMax exchange")

        with mock.patch.object(T, "_native_exchange", side_effect=exchange):
            result = self.apply()
        self.assertEqual(result.status, "failed", result)
        self.assertIn("live=new; stage=old backup", result.detail)
        self.assertEqual(T._directory_fingerprint(result.backup), old_fingerprint)
        self.assertEqual(self.hooks()["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"], 10)

    def test_a_symlinked_bundle_is_refused_and_left_alone(self) -> None:
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        self.bundle.symlink_to(elsewhere)
        r = self.apply()
        self.assertEqual(r.status, "refused", r)
        self.assertIn("symlink", r.detail)
        self.assertTrue(self.bundle.is_symlink())
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_a_directory_with_foreign_files_is_refused_and_left_alone(self) -> None:
        for rel in ("README.md", "skills/x/SKILL.md", ".mcp.json"):
            with self.subTest(rel):
                shutil.rmtree(self.bundle, ignore_errors=True)
                f = self.bundle / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text("mine\n")
                before = snapshot(self.home)
                r = self.apply()
                self.assertEqual(r.status, "refused", r)
                self.assertIn("never writes", r.detail)
                self.assertEqual(snapshot(self.home), before)

    def test_a_directory_with_another_plugin_name_is_refused(self) -> None:
        (self.bundle / ".claude-plugin").mkdir(parents=True)
        (self.bundle / ".claude-plugin" / "plugin.json").write_text('{"name": "someone-elses"}\n')
        r = self.apply()
        self.assertEqual(r.status, "refused", r)
        self.assertIn("does not name", r.detail)

    def test_an_empty_directory_or_one_without_a_manifest_is_refused(self) -> None:
        for sub in ((), (".claude-plugin", "hooks")):
            with self.subTest(sub=sub):
                shutil.rmtree(self.bundle, ignore_errors=True)
                self.bundle.mkdir(parents=True)
                for d in sub:
                    (self.bundle / d).mkdir()
                before = snapshot(self.home)
                r = self.apply()
                self.assertEqual(r.status, "refused", r)
                self.assertIn("plugin.json", r.detail)
                self.assertEqual(snapshot(self.home), before)

    def test_finder_litter_does_not_make_our_own_bundle_foreign(self) -> None:
        self.assertEqual(self.apply().status, "added")
        (self.bundle / ".DS_Store").write_bytes(b"\0")
        (self.bundle / "hooks" / ".DS_Store").write_bytes(b"\0")
        hooks = self.bundle / "hooks" / "hooks.json"
        hooks.write_text(
            hooks.read_text(encoding="utf-8").replace('"timeout": 10', '"timeout": 3'),
            encoding="utf-8",
        )
        self.assertEqual(self.apply().status, "updated")
        self.assertFalse((self.bundle / ".DS_Store").exists())
        # a symlink named .DS_Store is still foreign
        (self.bundle / ".DS_Store").symlink_to(self.tmp)
        hooks.write_text("{}\n")
        r = self.apply()
        self.assertEqual(r.status, "refused", r)

    def test_a_plugins_symlink_to_another_directory_stages_beside_the_real_plugins_dir(
        self,
    ) -> None:
        real_home = self.tmp / "other-fs"
        (real_home / "plugins").mkdir(parents=True)
        shutil.rmtree(self.home / ".minimax" / "plugins")
        (self.home / ".minimax" / "plugins").symlink_to(real_home / "plugins")
        staged: list[str] = []
        real_rename = os.rename

        def spy(src, dst, *a, **kw):
            staged.append(os.path.dirname(str(src)))
            return real_rename(src, dst, *a, **kw)

        with mock.patch.object(T.os, "rename", spy):
            r = self.apply(follow_symlinks=True)
        self.assertEqual(r.status, "added", r)
        self.assertIn(str(real_home.resolve()), [str(Path(d).resolve()) for d in staged])
        self.assertEqual(sorted(p.name for p in real_home.iterdir()), ["plugins"])
        self.assertEqual(sorted(p.name for p in (real_home / "plugins").iterdir()), ["fleet-guard"])

    def test_old_and_staged_leftovers_are_preserved_during_replacement(self) -> None:
        self.assertEqual(self.apply().status, "added")
        plugins = self.home / ".minimax" / "plugins"
        old_dead = plugins / "fleet-guard.old-99999"
        stage_dead = self.home / ".minimax" / ".fleet-guard-stage-dead"
        fresh = self.home / ".minimax" / ".fleet-guard-stage-fresh"
        for d in (old_dead, stage_dead, fresh):
            d.mkdir()
        long_ago = time.time() - 3600
        for d in (old_dead, stage_dead):
            os.utime(d, (long_ago, long_ago))
        hooks = self.bundle / "hooks" / "hooks.json"
        hooks.write_text("{}\n")
        self.assertEqual(self.apply().status, "updated")
        self.assertTrue(old_dead.exists())
        self.assertTrue(stage_dead.exists())
        self.assertTrue(fresh.exists())

    def test_a_dangling_plugins_symlink_is_refused(self) -> None:
        shutil.rmtree(self.home / ".minimax" / "plugins")
        (self.home / ".minimax" / "plugins").symlink_to(self.tmp / "nowhere")
        r = self.apply()
        self.assertEqual(r.status, "refused", r)
        self.assertIn("dangling", r.detail)

    def test_it_is_never_wired_in_when_the_fleet_hook_cannot_deny(self) -> None:
        shim = Path(self.paths.stable) / T.MINIMAX_HOOK_NAME
        shim.write_text("#!/bin/sh\nexit 0\n")
        os.chmod(shim, 0o755)
        r = self.apply()
        self.assertEqual(r.status, "refused", r)
        self.assertIn("fails its probes", r.detail)
        self.assertFalse(self.bundle.exists())

    def test_file_policy_must_pass_before_the_plugin_is_wired(self) -> None:
        adapter = Path(self.paths.package_dir) / "minimax_guard_hook.py"
        adapter.write_text(
            adapter.read_text().replace(
                'if __name__ == "__main__":',
                'def file_reason(*args, **kwargs):\n    return None\n\nif __name__ == "__main__":',
            )
        )
        r = self.apply()
        self.assertEqual(r.status, "refused", r)
        self.assertIn("fails its probes", r.detail)
        self.assertFalse(self.bundle.exists())

    def test_it_is_not_wired_in_without_the_stable_copy(self) -> None:
        shutil.rmtree(self.paths.stable)
        r = self.apply()
        self.assertEqual(r.status, "refused", r)
        self.assertIn("apply tools", r.detail)
        self.assertFalse(self.bundle.exists())

    # -- verify

    def test_verify_proves_the_deny_through_the_command_in_the_written_file(self) -> None:
        self.assertEqual(self.apply().status, "added")
        checks = self.verify_mm()
        self.assertAllPass([c for c in checks if c.status != "SKIP"])
        by = {c.name: c for c in checks}
        for n in (
            "bundle",
            "plugin.json",
            "hooks.json",
            "hook command",
            "deny/login-PATH",
            "allow/login-PATH",
            "secret/login-PATH",
            "deny/hook-env",
            "secret/hook-env",
        ):
            self.assertIn(n, by)
            self.assertEqual(by[n].status, "PASS", by[n].line())
        self.assertIn("permissionDecision", by["deny/login-PATH"].detail)
        self.assertIn("deny", by["secret/hook-env"].detail)
        self.assertEqual(by["hook command"].detail, T.minimax_hook_command(self.paths))
        self.assertEqual(by["fires"].status, "SKIP")
        self.assertAllPass(
            [
                c
                for c in T.verify_platform(
                    self.plat, self.paths, timeout=TIMEOUT, minimal_path=False
                )
                if c.status != "SKIP"
            ]
        )

    def test_verify_runs_the_command_that_is_in_the_file_not_the_one_it_expects(self) -> None:
        self.apply()
        hooks = self.bundle / "hooks" / "hooks.json"
        doc = self.hooks()
        doc["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = "/bin/true " + T.fleet_hook_command(
            self.paths, "claude"
        )
        hooks.write_text(json.dumps(doc, indent=2) + "\n")
        checks = self.verify_mm()
        self.assertFails(checks, "differs")  # the file is no longer what is written
        self.assertFalse(any(c.name == "deny/login-PATH" and c.status == "PASS" for c in checks))

    def test_verify_fails_when_the_fleet_hook_allows_everything(self) -> None:
        self.apply()
        shim = Path(self.paths.stable) / T.MINIMAX_HOOK_NAME
        shim.write_text("#!/bin/sh\nexit 0\n")
        os.chmod(shim, 0o755)
        checks = self.verify_mm()
        self.assertFails(checks, "no output")
        for n in ("deny/login-PATH", "secret/login-PATH", "deny/hook-env", "secret/hook-env"):
            self.assertTrue(any(c.name == n and c.status == "FAIL" for c in checks), n)

    def test_verify_fails_when_the_secret_guard_is_missing(self) -> None:
        self.apply()
        os.rename(
            Path(self.paths.package_dir) / T.SECRET_GUARD_MODULE,
            Path(self.paths.package_dir) / (T.SECRET_GUARD_MODULE + ".off"),
        )
        checks = self.verify_mm()
        self.assertTrue(any(c.name == "secret/login-PATH" and c.status == "FAIL" for c in checks))
        self.assertTrue(any(c.name == "secret/hook-env" and c.status == "FAIL" for c in checks))

    def test_verify_fails_when_the_guard_module_is_gone(self) -> None:
        self.apply()
        guard = Path(self.paths.package_dir) / "guard.py"
        os.rename(guard, guard.with_suffix(".off"))
        checks = self.verify_mm()
        self.assertTrue(any(c.name == "deny/login-PATH" and c.status == "FAIL" for c in checks))

    def test_verify_fails_on_a_symlinked_or_non_directory_bundle(self) -> None:
        self.apply()
        real = self.tmp / "moved"
        os.rename(self.bundle, real)
        self.bundle.symlink_to(real)
        checks = self.verify_mm()
        self.assertFails(checks, "not a real directory")
        self.assertEqual([c.name for c in checks], ["bundle"])
        self.bundle.unlink()
        self.bundle.write_text("a file")
        self.assertFails(self.verify_mm(), "not a real directory")

    def test_verify_fails_when_plugin_json_has_no_name(self) -> None:
        self.apply()
        manifest = self.bundle / ".claude-plugin" / "plugin.json"
        manifest.write_text('{"version": "1"}\n')
        self.assertFails(self.verify_mm(), "no `name`")
        manifest.write_text("not json\n")
        self.assertFails(self.verify_mm(), "no `name`")
        manifest.unlink()
        self.assertFails(self.verify_mm(), "plugin.json")

    def test_verify_fails_on_a_hooks_file_minimax_would_reject(self) -> None:
        self.apply()
        hooks = self.bundle / "hooks" / "hooks.json"
        good = self.hooks()
        cases = {
            "matcher": lambda d: d["hooks"]["PreToolUse"][0].update(matcher="Read"),
            "timeout 30": lambda d: d["hooks"]["PreToolUse"][0]["hooks"][0].update(timeout=30),
            "timeout 0": lambda d: d["hooks"]["PreToolUse"][0]["hooks"][0].update(timeout=0),
            "timeout float": lambda d: d["hooks"]["PreToolUse"][0]["hooks"][0].update(timeout=5.5),
            "timeout bool": lambda d: d["hooks"]["PreToolUse"][0]["hooks"][0].update(timeout=True),
            "type": lambda d: d["hooks"]["PreToolUse"][0]["hooks"][0].update(type="http"),
            "not ours": lambda d: d["hooks"]["PreToolUse"][0]["hooks"][0].update(
                command="/bin/true"
            ),
            "two groups": lambda d: d["hooks"]["PreToolUse"].append(
                dict(d["hooks"]["PreToolUse"][0])
            ),
            "no event": lambda d: d["hooks"].pop("PreToolUse"),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                doc = copy.deepcopy(good)
                mutate(doc)
                hooks.write_text(json.dumps(doc, indent=2) + "\n")
                checks = self.verify_mm()
                self.assertFails(checks)
                self.assertFalse(
                    any(c.name == "deny/login-PATH" and c.status == "PASS" for c in checks), name
                )
        hooks.unlink()
        self.assertFails(self.verify_mm(), "hooks.json")

    def test_a_hook_path_in_another_users_home_is_refused_and_fails_verify(self) -> None:
        # The server incident:  the installer ran as root for jay's home and wrote
        # /root/apps/lane-tools/minimax-guard-hook into jay's hooks.json.  Root's own probes ran it
        # fine, but jay's MiniMax got Permission denied and so let every tool call through.
        self.assertEqual(self.apply().status, "added")
        healthy = self.verify_mm()
        self.assertTrue(
            any(c.name == "hook runnable by home owner" and c.status == "PASS" for c in healthy),
            healthy,
        )
        other_home = str(Path(self.paths.stable).parent)
        root_like = mock.Mock(pw_name="root", pw_uid=0, pw_dir=other_home)
        with mock.patch.object(T, "_login_users", return_value=[root_like]):
            checks = self.verify_mm()
            r = self.apply()
        failed = [c for c in checks if c.name == "hook runnable by home owner"]
        self.assertEqual([c.status for c in failed], ["FAIL"], checks)
        self.assertIn("inside root's home", failed[0].detail)
        self.assertEqual(r.status, "refused", r)
        self.assertIn("inside root's home", r.detail)

    def test_a_hook_the_home_owner_cannot_execute_is_refused(self) -> None:
        self.assertEqual(self.apply().status, "added")
        shim = Path(self.paths.stable) / T.MINIMAX_HOOK_NAME
        mode = shim.stat().st_mode
        shim.chmod(0o644)
        self.addCleanup(shim.chmod, mode)
        problem = T.hook_home_problem(str(shim), str(self.home))
        self.assertIsNotNone(problem)
        self.assertIn("not executable", problem)

    @unittest.skipIf(
        os.geteuid() == 0, "root passes every search and owner check, so the mode bits cannot deny it"
    )
    def test_the_mode_bit_check_answers_for_the_target_user_not_the_caller(self) -> None:
        # Root's os.access says yes to almost anything, so a check for another user reads the mode bits.
        me = os.getuid()
        gids = {os.getgid()}
        inner = self.tmp / "inner"
        inner.mkdir()
        hook = inner / "hook"
        hook.write_text("#!/bin/sh\n")
        hook.chmod(0o700)
        self.assertIsNone(T._runnable_by(str(hook), me, gids))
        hook.chmod(0o070)  # group can run it, the owner cannot:  owner bits decide for the owner
        self.assertIn("not executable", T._runnable_by(str(hook), me, gids) or "")
        hook.chmod(0o300)  # execute without read:  the kernel cannot read a script's interpreter line
        self.assertIn("not readable", T._runnable_by(str(hook), me, gids) or "")
        hook.chmod(0o700)
        inner.chmod(0o600)  # the owner cannot search the directory on the way
        self.addCleanup(inner.chmod, 0o700)
        self.assertIn(str(inner), T._runnable_by(str(hook), me, gids) or "")

    def test_an_account_whose_home_holds_the_target_home_still_guards_its_other_paths(self) -> None:
        # An account whose home contains the target home covers only paths inside the target home.
        outside = self.tmp / "elsewhere" / "hook"
        outside.parent.mkdir()
        outside.write_text("#!/bin/sh\n")
        outside.chmod(0o755)
        inside = self.home / "hook"
        inside.write_text("#!/bin/sh\n")
        inside.chmod(0o755)
        parent = mock.Mock(pw_name="parent", pw_uid=1500, pw_dir=str(self.tmp))
        with mock.patch.object(T, "_login_users", return_value=[parent]):
            self.assertIn("inside parent's home", T.hook_home_problem(str(outside), str(self.home)) or "")
            self.assertIsNone(T.hook_home_problem(str(inside), str(self.home)))

    def test_a_home_reached_through_a_symlink_gets_the_same_verdict(self) -> None:
        real_homes = self.tmp / "real-homes"
        (real_homes / "seat").mkdir(parents=True)
        (real_homes / "elsewhere").mkdir()
        link = self.tmp / "homes"
        link.symlink_to(real_homes)
        for rel in ("seat/hook", "elsewhere/hook"):
            (real_homes / rel).write_text("#!/bin/sh\n")
            (real_homes / rel).chmod(0o755)
        parent = mock.Mock(pw_name="parent", pw_uid=1500, pw_dir=str(real_homes))
        with mock.patch.object(T, "_login_users", return_value=[parent]):
            for home, base in ((link / "seat", link), (real_homes / "seat", real_homes)):
                with self.subTest(home=str(home)):
                    self.assertIsNone(T.hook_home_problem(str(base / "seat" / "hook"), str(home)))
                    self.assertIn(
                        "inside parent's home",
                        T.hook_home_problem(str(base / "elsewhere" / "hook"), str(home)) or "",
                    )

    def test_login_accounts_outside_the_regular_uid_range_still_count(self) -> None:
        def account(name: str, uid: int, shell: str) -> mock.Mock:
            return mock.Mock(pw_name=name, pw_uid=uid, pw_dir=f"/srv/{name}", pw_shell=shell)

        users = [
            account("svc", 200, "/bin/bash"),
            account("daemon", 1, "/usr/sbin/nologin"),
            account("nobody", 65534, "/usr/bin/false"),
            account("person", 1001, "/bin/zsh"),
        ]
        with mock.patch.object(T.pwd, "getpwall", return_value=users):
            names = [u.pw_name for u in T._login_users()]
        self.assertEqual(names, ["svc", "person"])

    def test_an_unwired_bundle_is_a_skip_unless_the_platform_is_named(self) -> None:
        checks = self.verify_mm()
        self.assertEqual([(c.name, c.status) for c in checks], [("bundle", "SKIP")])
        rc, out, _ = run_main(
            "verify", "--home", str(self.home), "--timeout", str(TIMEOUT), "--no-minimal-path"
        )
        self.assertRegex(out, r"SKIP\s+minimax\s+bundle")
        rc, out, _ = run_main(
            "verify",
            "--home",
            str(self.home),
            "--timeout",
            str(TIMEOUT),
            "--no-minimal-path",
            "minimax",
        )
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"FAIL\s+minimax\s+bundle.*named explicitly")

    def test_the_kill_switch_in_the_callers_environment_is_a_warning_not_a_pass_through(
        self,
    ) -> None:
        self.apply()
        with mock.patch.dict(os.environ, {T.guard_switch()[0]: "off"}):
            checks = self.verify_mm()
        self.assertTrue(any(c.name == "guard-switch-env" and c.status == "WARN" for c in checks))
        self.assertAllPass(
            [c for c in checks if c.status not in ("SKIP", "WARN")]
        )  # the probes scrub the switch

    def test_the_hook_command_runs_with_the_small_environment_minimax_gives_a_hook(self) -> None:
        self.apply()
        cmd = self.hooks()["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        env = {
            "HOME": str(self.home),
            "PATH": T.MINIMAL_PATH,
            "LANG": "C",
            "TERM": "xterm",
            "SHELL": "/bin/sh",
            "USER": "x",
        }
        payload = json.dumps(T.probe_payload("claude", T.DENY_COMMAND, str(self.home))).encode()
        res = T.run_shell(cmd, payload, env, TIMEOUT)
        self.assertEqual(res.returncode, 0, res)
        self.assertIsNone(T.check_deny_output("claude", res.stdout))
        res = T.run_shell(
            cmd,
            json.dumps(T.probe_payload("claude", T.ALLOW_COMMAND, str(self.home))).encode(),
            env,
            TIMEOUT,
        )
        self.assertEqual((res.returncode, res.stdout), (0, b""))

    def test_verify_all_with_the_bundle_installed_has_no_failure(self) -> None:
        self.seed_platforms()
        self.install()
        self.assertEqual(self.apply().status, "added")
        rc, out, _ = run_main(
            "verify", "--home", str(self.home), "--timeout", str(TIMEOUT), "--no-minimal-path"
        )
        self.assertRegex(out, r"PASS\s+minimax\s+hook command")
        self.assertNotRegex(out, r"FAIL\s+minimax")


TEXT_SUFFIXES = frozenset(
    {".py", ".md", ".sh", ".json", ".yml", ".yaml", ".mjs", ".js", ".swift", ".plist", ".toml", ".txt"}
)


def _repo_text_files(root: Path):
    """Every text file of the repository, the .git directory left out."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames if d not in (".git", "node_modules", "__pycache__", ".venv", "dist")
        ]
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix in TEXT_SUFFIXES:
                yield path


class ServerRootResolutionTests(World):
    """The generated hook shims resolve the fleet roots themselves, and the installed registry names this
    host's roots.

    A server host keeps the integration trees and the apps folder on the volume it names in
    FLEET_SERVER_VOLUME, and the root account has no ~/Code and no ~/apps.  A hook process often inherits no
    profile either, so the shim resolves the roots the way server_working_dirs.py resolves them:  the
    environment, then the home directory, then the volume, and a candidate counts only when the directory is
    there.  The registry that goes into the stable dir names the same roots, so the disk janitor looks for
    checkouts where they are.
    """

    def setUp(self) -> None:
        super().setUp()
        self.volume = self.tmp / "volume"
        (self.volume / "Code").mkdir(parents=True)
        (self.volume / "apps" / "lanes").mkdir(parents=True)
        # a fake python3 that prints the roots the shim exported
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        fake = self.bin / "python3"
        fake.write_text(
            "#!/bin/sh\n"
            "printf 'code=%s\\napps=%s\\nlanes=%s\\n' "
            '"${FLEET_CODE_ROOT-}" "${FLEET_APPS_ROOT-}" "${FLEET_LANES_ROOT-}"\n',
            encoding="utf-8",
        )
        os.chmod(fake, 0o755)

    # -- helpers

    def shim(self, text: str) -> Path:
        path = self.tmp / "shim" / T.HOOK_NAME
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        os.chmod(path, 0o755)
        return path

    def roots(self, shim: Path, home: Path, **extra: str) -> dict:
        """The roots the shim exported, read from the python3 it started."""
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(home)}
        env.update(extra)
        payload = json.dumps(
            {"tool_name": "Bash", "tool_input": {"command": "git clone x y"}}
        ).encode("utf-8")
        rc, out, err = run_bytes([str(shim), "--format", "claude"], payload, env)
        self.assertEqual(rc, 0, err)
        got = {}
        for line in out.decode("utf-8").splitlines():
            key, _, value = line.partition("=")
            got[key] = value
        return got

    # -- the shim

    def test_every_hook_carries_the_root_resolution(self) -> None:
        for text in (T.render_hook_shim(), T.render_fleet_hook_shim(), T.render_minimax_hook_shim()):
            with self.subTest(shim=text.splitlines()[0]):
                self.assertIn("_lg_root()", text)
                self.assertIn("FLEET_SERVER_VOLUME", text)
                self.assertIn('export FLEET_CODE_ROOT="$_lg_code"', text)
                self.assertIn('export FLEET_APPS_ROOT="$_lg_apps"', text)
                self.assertIn('export FLEET_LANES_ROOT="$_lg_lanes"', text)

    def test_a_host_with_no_code_and_no_apps_uses_the_volume(self) -> None:
        shim = self.shim(T.render_hook_shim())
        got = self.roots(shim, self.home, FLEET_SERVER_VOLUME=str(self.volume))
        self.assertEqual(got["code"], str(self.volume / "Code"))
        self.assertEqual(got["apps"], str(self.volume / "apps"))
        self.assertEqual(got["lanes"], str(self.volume / "apps" / "lanes"))

    def test_the_home_wins_over_the_volume(self) -> None:
        (self.home / "Code").mkdir()
        (self.home / "apps" / "lanes").mkdir(parents=True)
        shim = self.shim(T.render_hook_shim())
        got = self.roots(shim, self.home, FLEET_SERVER_VOLUME=str(self.volume))
        self.assertEqual(got["code"], str(self.home / "Code"))
        self.assertEqual(got["apps"], str(self.home / "apps"))
        self.assertEqual(got["lanes"], str(self.home / "apps" / "lanes"))

    def test_the_environment_wins_over_both(self) -> None:
        code = self.tmp / "elsewhere" / "Code"
        code.mkdir(parents=True)
        (self.home / "Code").mkdir()
        shim = self.shim(T.render_hook_shim())
        got = self.roots(
            shim, self.home, FLEET_CODE_ROOT=str(code), FLEET_SERVER_VOLUME=str(self.volume)
        )
        self.assertEqual(got["code"], str(code))
        self.assertEqual(got["apps"], str(self.volume / "apps"))

    def test_a_configured_root_that_is_not_there_is_skipped(self) -> None:
        """A candidate counts only when the directory is there, the rule server_working_dirs.py uses.

        A stale setting must not point the guard at a path that is not on this host, so the next candidate
        answers instead.
        """
        code = self.tmp / "elsewhere" / "Code"  # never created
        (self.home / "Code").mkdir()
        shim = self.shim(T.render_hook_shim())
        got = self.roots(shim, self.home, FLEET_CODE_ROOT=str(code))
        self.assertEqual(got["code"], str(self.home / "Code"))

    def test_an_exported_volume_beats_the_baked_one(self) -> None:
        """The volume is baked in as the default, so an environment that names another volume wins."""
        other = self.tmp / "other-volume"
        (other / "Code").mkdir(parents=True)
        shim = self.shim(T.render_hook_shim(volume=str(self.volume)))
        got = self.roots(shim, self.home, FLEET_SERVER_VOLUME=str(other))
        self.assertEqual(got["code"], str(other / "Code"))

    def test_the_volume_is_baked_in_for_a_process_that_inherits_nothing(self) -> None:
        shim = self.shim(T.render_hook_shim(volume=str(self.volume)))
        got = self.roots(shim, self.home)
        self.assertEqual(got["code"], str(self.volume / "Code"))
        self.assertEqual(got["apps"], str(self.volume / "apps"))
        self.assertEqual(got["lanes"], str(self.volume / "apps" / "lanes"))

    def test_the_shim_still_relocates_and_still_short_circuits(self) -> None:
        # the roots block must not break the two properties the shim is built on
        shim = self.shim(T.render_hook_shim())
        moved = self.tmp / "moved"
        moved.mkdir()
        (moved / T.HOOK_NAME).write_bytes(shim.read_bytes())
        os.chmod(moved / T.HOOK_NAME, 0o755)
        got = self.roots(moved / T.HOOK_NAME, self.home, FLEET_SERVER_VOLUME=str(self.volume))
        self.assertEqual(got["code"], str(self.volume / "Code"))
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.home)}
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls -la"}}).encode()
        rc, out, err = run_bytes([str(shim), "--format", "claude"], payload, env)
        self.assertEqual((rc, out), (0, b""), err)  # no trigger word, no Python

    # -- the registry

    def build_registry(self, env: dict) -> tuple:
        with mock.patch.dict(os.environ, env, clear=True):
            files = T.build_files(self.source, self.paths)
        return json.loads(files["fleet-apps.json"].decode("utf-8")), files

    def test_the_installed_registry_names_this_hosts_roots(self) -> None:
        reg, files = self.build_registry(
            {"HOME": str(self.home), "FLEET_SERVER_VOLUME": str(self.volume)}
        )
        self.assertEqual(reg["codeRoot"], str(self.volume / "Code"))
        self.assertEqual(reg["appsRoot"], str(self.volume / "apps"))
        self.assertNotIn("/Users/jay", files["fleet-apps.json"].decode("utf-8"))

    def test_the_apps_and_the_seats_are_the_sources_own(self) -> None:
        reg, files = self.build_registry(
            {"HOME": str(self.home), "FLEET_SERVER_VOLUME": str(self.volume)}
        )
        source = json.loads(Path(self.source.registry).read_text(encoding="utf-8"))
        self.assertEqual(reg["apps"], source["apps"])
        self.assertEqual(reg["seats"], source["seats"])
        self.assertEqual(sorted(reg), sorted(source))
        # every byte but the two root values is the source's own
        text = files["fleet-apps.json"].decode("utf-8")
        self.assertEqual(
            text.replace(str(self.volume / "Code"), source["codeRoot"]).replace(
                str(self.volume / "apps"), source["appsRoot"]
            ),
            Path(self.source.registry).read_text(encoding="utf-8"),
        )

    def test_a_host_with_code_and_apps_keeps_them(self) -> None:
        (self.home / "Code").mkdir()
        (self.home / "apps").mkdir()
        reg, _ = self.build_registry({"HOME": str(self.home)})
        self.assertEqual(reg["codeRoot"], str(self.home / "Code"))
        self.assertEqual(reg["appsRoot"], str(self.home / "apps"))

    def test_the_installed_registry_names_a_configured_root(self) -> None:
        """A root the host names is the root the registry names, the same one the shim exports."""
        code = self.tmp / "elsewhere" / "Code"
        apps = self.tmp / "elsewhere" / "apps"
        code.mkdir(parents=True)
        apps.mkdir(parents=True)
        reg, _ = self.build_registry(
            {"HOME": str(self.home), "FLEET_CODE_ROOT": str(code), "FLEET_APPS_ROOT": str(apps)}
        )
        self.assertEqual(reg["codeRoot"], str(code))
        self.assertEqual(reg["appsRoot"], str(apps))

    def test_the_installed_registry_skips_a_configured_root_that_is_not_there(self) -> None:
        """A stale setting cannot point the janitor at a path that is not on this host."""
        code = self.tmp / "elsewhere" / "Code"  # never created
        (self.home / "Code").mkdir()
        reg, _ = self.build_registry({"HOME": str(self.home), "FLEET_CODE_ROOT": str(code)})
        self.assertEqual(reg["codeRoot"], str(self.home / "Code"))

    def test_the_source_registry_is_never_rewritten(self) -> None:
        before = Path(self.source.registry).read_bytes()
        self.build_registry({"HOME": str(self.home), "FLEET_SERVER_VOLUME": str(self.volume)})
        self.assertEqual(Path(self.source.registry).read_bytes(), before)

    # -- the rule templates travel with the package

    def source_with_the_rules(self) -> T.Source:
        """A source package that carries the rule templates and the module that reads them.

        The shared fixture is a small source tree on purpose, and it holds neither:  the real package has
        both, and this is where the difference shows.
        """
        pkg = Path(self.source.scripts_dir) / "fleet_lanes"
        shutil.copytree(REAL_PKG / "rules", pkg / "rules")
        for module in ("install_rules.py", "doctor.py"):
            shutil.copy(REAL_PKG / module, pkg / module)
        return self.source

    def test_the_installed_copy_carries_the_rule_templates(self) -> None:
        """install_rules reads its templates beside itself, so the installed copy has to carry them.

        Without them the tool cannot run from the stable dir at all:  it dies on the missing template.
        """
        files = T.build_files(self.source_with_the_rules(), self.paths)
        rules = sorted(rel for rel in files if rel.startswith("fleet_lanes/rules/"))
        self.assertEqual(
            rules,
            sorted(f"fleet_lanes/rules/{p.name}" for p in (REAL_PKG / "rules").iterdir() if p.is_file()),
        )
        for rel in rules:
            self.assertEqual(files[rel], (REAL_PKG / "rules" / rel.rsplit("/", 1)[1]).read_bytes())

    def test_the_installed_install_rules_finds_its_templates(self) -> None:
        """The copy the stable dir holds runs the tool, and the tool finds the templates it reads."""
        files = T.build_files(self.source_with_the_rules(), self.paths)
        stable = self.tmp / "stable"
        for rel, data in files.items():
            path = stable / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        env = dict(os.environ)
        env["FLEET_APPS_JSON"] = str(stable / "fleet-apps.json")
        env["PYTHONPATH"] = str(stable)
        proc = subprocess.run(
            [sys.executable, "-m", "fleet_lanes.install_rules", "plan", "codex", "--home", str(self.home)],
            env=env,
            cwd=str(self.tmp),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TIMEOUT,
        )
        out = proc.stdout.decode("utf-8", "replace")
        err = proc.stderr.decode("utf-8", "replace")
        self.assertNotIn("FileNotFoundError", err)
        self.assertNotIn("Traceback", err)
        self.assertIn("== codex", out)
        self.assertEqual(proc.returncode, 0, err)

    def test_an_installed_dir_with_the_rule_templates_plans_clean(self) -> None:
        """The installed rule templates are this tool's own shape, not foreign extras.

        The templates travel under fleet_lanes/rules/, so a second plan over an installed
        dir must see them as ours:  extras here would refuse every later apply.
        """
        source = self.source_with_the_rules()
        res = T.apply_tools(source, self.paths, probes=False)
        self.assertTrue(res.ok, res)
        plan = T.plan_tools(source, self.paths)
        self.assertEqual((plan.state, plan.problems), ("current", []))

    # -- the repository

    def test_no_server_volume_path_is_written_in_the_repository(self) -> None:
        """The volume's path is host configuration:  the host names it in the environment and a shim bakes
        it in when it is generated, so the repository holds no volume path at all.

        The needle is assembled from two halves, so this file does not hold it either.
        """
        needle = "/mnt/" + "fleet-extra"
        for path in sorted(_repo_text_files(SCRIPTS_DIR.parent)):
            self.assertNotIn(needle, path.read_text(encoding="utf-8", errors="replace"), str(path))

    def test_the_lane_map_rule_templates_stay_ascii_apart_from_the_gap(self) -> None:
        """Every seat reads the rules on every platform, so they stay ASCII apart from the house gap.

        The house gap is a real U+00A0 plus a normal space (owner 2026-10-23).  The rule
        templates are prose every seat reads in its own AGENTS.md, so the gap character is
        allowed; every other non-ASCII character is refused, because a smart quote or an
        em dash in a file the installer writes into every seat home breaks a shell reader.
        """
        for name in ("lane-map.full.md", "lane-map.minimal.md"):
            text = (REAL_PKG / "rules" / name).read_text(encoding="utf-8")
            stripped = text.replace("\u00a0", "")
            self.assertEqual(stripped.encode("ascii").decode("ascii"), stripped, name)

    def test_the_installed_rule_templates_are_not_foreign_files(self) -> None:
        """A second run must not call the installed templates foreign and refuse.

        build_files copies the rule templates into the stable dir, so scan_stable has to read them as files
        this tool writes:  the shape check knew only the modules, and a template fell into the extras, which
        is what `apply tools` refuses on.
        """
        files = T.build_files(self.source_with_the_rules(), self.paths)
        stable = self.tmp / "stable"
        for rel, data in files.items():
            path = stable / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        found, extras = T.scan_stable(str(stable))
        rules = sorted(rel for rel in found if rel.startswith("fleet_lanes/rules/"))
        self.assertTrue(rules, "the rule templates were not read as files this tool writes")
        self.assertEqual([e for e in extras if e.startswith("fleet_lanes/rules")], [])

    def test_a_configured_apps_root_does_not_move_the_lanes_root(self) -> None:
        """The host tools resolve the lanes root from FLEET_LANES_ROOT, the home and the volume.

        They never derive it from the apps root, so a shim that offered that candidate would point the
        guard at a different directory than the host tools read, and the two would disagree about where a
        lane lives.
        """
        apps = self.tmp / "elsewhere" / "apps"
        (apps / "lanes").mkdir(parents=True)
        (self.home / "apps" / "lanes").mkdir(parents=True)
        shim = self.shim(T.render_hook_shim())
        got = self.roots(shim, self.home, FLEET_APPS_ROOT=str(apps))
        self.assertEqual(got["apps"], str(apps))
        self.assertEqual(got["lanes"], str(self.home / "apps" / "lanes"))

    def test_a_relative_root_with_no_home_is_the_relative_path(self) -> None:
        """A relative root is joined onto the home, and with no home there is nothing to join it onto.

        Python reads it as os.path.join(home, raw), which with an empty home is the relative path itself,
        so the shim has to read it the same way or the two disagree about where the trees are.
        """
        work = self.tmp / "work"
        (work / "relcode").mkdir(parents=True)
        shim = self.shim(T.render_hook_shim())
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": ""}
        payload = json.dumps(
            {"tool_name": "Bash", "tool_input": {"command": "git clone x y"}}
        ).encode("utf-8")
        rc, out, err = run_bytes(
            [str(shim), "--format", "claude"],
            payload,
            dict(env, FLEET_CODE_ROOT="relcode"),
            cwd=str(work),
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("code=relcode", out.decode("utf-8"))
        rc, out, err = run_bytes(
            [str(shim), "--format", "claude"],
            payload,
            dict(env, FLEET_CODE_ROOT="~/relcode"),
            cwd=str(work),
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("code=relcode", out.decode("utf-8"))


class VerifierShimVolumeTests(World):
    """The copilot and opencode verifiers accept the shim the install wrote.

    A shim carries the host's volume as its default, so a verify that runs in an environment the install
    did not see has to accept that rendering too.  verify_tools and verify_minimax do; these two did not,
    so an install on a server host failed its own verify.
    """

    def setUp(self) -> None:
        super().setUp()
        self.volume = self.tmp / "volume"
        (self.volume / "Code").mkdir(parents=True)

    def shim_with_the_volume(self) -> None:
        facts = T.read_guard_facts(self.paths.stable)
        shim = Path(self.paths.fleet_shim)
        shim.parent.mkdir(parents=True, exist_ok=True)
        shim.write_text(T.render_fleet_hook_shim(facts, volume=str(self.volume)), encoding="utf-8")
        os.chmod(shim, 0o755)

    def test_the_copilot_verifier_accepts_a_shim_that_carries_the_volume(self) -> None:
        self.shim_with_the_volume()
        hooks = Path(self.paths.copilot_hooks)
        hooks.parent.mkdir(parents=True, exist_ok=True)
        hooks.write_text("{}\n", encoding="utf-8")
        checks = T.verify_copilot(self.paths, minimal_path=False)
        check = next(c for c in checks if c.name == "shim fleet-guard-hook")
        self.assertEqual(check.status, "PASS", check.detail)

    def test_the_opencode_verifier_accepts_a_shim_that_carries_the_volume(self) -> None:
        self.shim_with_the_volume()
        plugin = Path(self.paths.opencode_plugin)
        plugin.parent.mkdir(parents=True, exist_ok=True)
        plugin.write_text(T.render_opencode_plugin(), encoding="utf-8")
        (Path(self.home) / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        checks = T.verify_opencode(self.paths, minimal_path=False)
        check = next(c for c in checks if c.name == "shim fleet-guard-hook")
        self.assertEqual(check.status, "PASS", check.detail)


class MinimaxProbeRootTests(World):
    """The probe writes into the code root the guard watches.

    The guard denies writes into the integration tree, so the probe has to write there.  On a server host
    the trees live on the volume and the root account has no ~/Code, so a probe that wrote under the home
    would test a path the guard does not watch:  the guard would allow that write, the probe would read the
    allow as a failure to deny, and `apply tools` would refuse a correct install.
    """

    def test_the_probe_writes_into_the_volume_code_root(self) -> None:
        volume = self.tmp / "volume"
        (volume / "Code").mkdir(parents=True)
        seen: list = []

        def run(command, payload, env, timeout):
            doc = json.loads(payload)
            seen.append(doc["tool_input"].get("path", ""))
            return T.RunResult(0, b"", b"")

        with mock.patch.object(T, "registry_tree", return_value="ExampleRepo"):
            with mock.patch.object(T, "run_shell", side_effect=run):
                T.probe_minimax_files(
                    "hook", str(self.home), "registry", 1, True, volume=str(volume)
                )
        self.assertTrue(seen)
        self.assertIn(
            os.path.join(str(volume), "Code", "ExampleRepo", "probe-placeholder"), seen
        )


class ClaudeFileGuardInstallTests(World):
    """Claude Code's file guard:  its own shim, its own PreToolUse group, its own probes."""

    def setUp(self) -> None:
        super().setUp()
        self.seed(".claude/settings.json")
        r = T.apply_tools(self.source, self.paths, timeout=TIMEOUT, probes=False)
        self.assertTrue(r.ok, r)

    def groups(self) -> list:
        return self.load("claude")["hooks"]["PreToolUse"]

    def file_groups(self) -> list:
        return [
            g for g in self.groups() if any(T.is_claude_file_hook(h.get("command")) for h in g["hooks"])
        ]

    def test_the_stable_copy_has_the_shim_and_the_modules(self) -> None:
        files = T.build_files(self.source, self.paths)
        self.assertIn(T.CLAUDE_FILE_HOOK_NAME, files)
        self.assertIn("fleet_lanes/file_guard.py", files)
        self.assertIn("fleet_lanes/claude_file_guard_hook.py", files)
        self.assertEqual(T.file_mode(T.CLAUDE_FILE_HOOK_NAME), 0o755)
        shim = files[T.CLAUDE_FILE_HOOK_NAME].decode("utf-8")
        self.assertIn("fleet_lanes.claude_file_guard_hook", shim)
        self.assertNotIn("exit 0 ;;", shim)  # no prefilter:  every file path reaches Python
        self.assertTrue(os.access(self.paths.claude_file_shim, os.X_OK))
        self.assertAllPass(
            [c for c in T.verify_tools(self.paths, timeout=TIMEOUT) if T.CLAUDE_FILE_HOOK_NAME in c.name]
        )

    def test_apply_adds_a_second_group_and_keeps_the_shell_group(self) -> None:
        before = len(self.groups())
        r = T.apply_platform(T.PLATFORMS["claude"], self.paths, now=lambda: STAMP, shim_proven=True)
        self.assertEqual(r.status, "added", r)
        groups = self.groups()
        self.assertEqual(len(groups), before + 2)
        shell = groups[shell_group_index(self.load("claude"))]
        self.assertEqual(shell["matcher"], T.CLAUDE_MATCHER)
        self.assertEqual(len(self.file_groups()), 1)
        group = self.file_groups()[0]
        self.assertEqual(group["matcher"], T.CLAUDE_FILE_MATCHER)
        self.assertEqual(
            group["hooks"],
            [
                {
                    "type": "command",
                    "command": T.claude_file_hook_command(self.paths),
                    "timeout": T.CLAUDE_FILE_HOOK_TIMEOUT_S,
                    "statusMessage": "Checking file path",
                }
            ],
        )
        again = T.apply_platform(T.PLATFORMS["claude"], self.paths, now=lambda: STAMP, shim_proven=True)
        self.assertEqual(again.status, "unchanged", again)

    def test_a_shell_only_install_from_before_gets_the_file_group(self) -> None:
        T.apply_platform(T.PLATFORMS["claude"], self.paths, now=lambda: STAMP, shim_proven=True)
        doc = self.load("claude")
        doc["hooks"]["PreToolUse"] = [
            g for g in doc["hooks"]["PreToolUse"] if g not in self.file_groups()
        ]
        write_json(self.config("claude"), doc, 0o600)
        self.assertFails(self.verify("claude"), "no claude-file-guard-hook hook")
        plan = T.plan_platform(T.PLATFORMS["claude"], self.paths)
        self.assertEqual(plan.action, "add")
        self.assertTrue(any(T.CLAUDE_FILE_HOOK_NAME in line for line in plan.diff), plan.diff)
        r = T.apply_platform(T.PLATFORMS["claude"], self.paths, now=lambda: STAMP, shim_proven=True)
        self.assertEqual(r.status, "added", r)
        self.assertEqual(len(self.file_groups()), 1)

    def test_a_narrow_or_stale_file_group_is_corrected(self) -> None:
        T.apply_platform(T.PLATFORMS["claude"], self.paths, now=lambda: STAMP, shim_proven=True)
        doc = self.load("claude")
        for g in doc["hooks"]["PreToolUse"]:
            if any(T.is_claude_file_hook(h.get("command")) for h in g["hooks"]):
                g["matcher"] = "Write|Edit"
                g["hooks"][0]["command"] = "/old/place/claude-file-guard-hook"
        write_json(self.config("claude"), doc, 0o600)
        self.assertFails(self.verify("claude"), "never matches Read, MultiEdit, NotebookEdit")
        r = T.apply_platform(T.PLATFORMS["claude"], self.paths, now=lambda: STAMP, shim_proven=True)
        self.assertEqual(r.status, "updated", r)
        group = self.file_groups()[0]
        self.assertEqual(group["matcher"], T.CLAUDE_FILE_MATCHER)
        self.assertEqual(group["hooks"][0]["command"], T.claude_file_hook_command(self.paths))

    def test_verify_runs_the_file_probes_and_they_pass(self) -> None:
        T.apply_platform(T.PLATFORMS["claude"], self.paths, now=lambda: STAMP, shim_proven=True)
        checks = self.verify("claude")
        self.assertAllPass(checks)
        names = {c.name for c in checks}
        for name in (
            "file-guard",
            "Read/probe-placeholder/deny/login-PATH",
            "Read/.env/deny/login-PATH",
            "Write/integration/deny/login-PATH",
            "MultiEdit/probe-placeholder/deny/login-PATH",
            "NotebookEdit/probe-placeholder.ipynb/deny/login-PATH",
            "Read/integration/allow/login-PATH",
            "Write/public-placeholder/allow/login-PATH",
        ):
            self.assertIn(name, names)

    def test_verify_fails_when_the_file_guard_lets_a_secret_read_through(self) -> None:
        T.apply_platform(T.PLATFORMS["claude"], self.paths, now=lambda: STAMP, shim_proven=True)
        doc = self.load("claude")
        for g in doc["hooks"]["PreToolUse"]:
            for h in g["hooks"]:
                if T.is_claude_file_hook(h.get("command")):
                    h["command"] = "/bin/true # claude-file-guard-hook"
        write_json(self.config("claude"), doc, 0o600)
        self.assertFails(self.verify("claude"), "Read/probe-placeholder/deny")

    def test_verify_checks_every_file_guard_entry_not_only_the_first(self) -> None:
        """Claude Code runs every entry, so a stale duplicate fails verify (Kody finding on #1423)."""
        T.apply_platform(T.PLATFORMS["claude"], self.paths, now=lambda: STAMP, shim_proven=True)
        doc = self.load("claude")
        current = copy.deepcopy(self.file_groups()[0])
        doc["hooks"]["PreToolUse"].append(copy.deepcopy(current))
        write_json(self.config("claude"), doc, 0o600)
        checks = self.verify("claude")
        self.assertNotIn("FAIL", {c.status for c in checks})
        self.assertIn("file-guard duplicates", {c.name for c in checks if c.status == "WARN"})
        stale = copy.deepcopy(current)
        stale["hooks"][0]["command"] = "/bin/true # claude-file-guard-hook"
        doc["hooks"]["PreToolUse"].append(stale)
        write_json(self.config("claude"), doc, 0o600)
        checks = self.verify("claude")
        self.assertFails(checks, "remove the stale entry by hand")
        self.assertFails(checks, "Read/probe-placeholder/deny")
        narrow = copy.deepcopy(current)
        narrow["matcher"] = "Write"
        doc["hooks"]["PreToolUse"][-1] = narrow
        write_json(self.config("claude"), doc, 0o600)
        self.assertFails(self.verify("claude"), "never matches Read, Edit, MultiEdit, NotebookEdit")

    def test_verify_probes_at_most_the_current_and_one_stale_command(self) -> None:
        """A settings file bloated with stale entries must not multiply the probe matrix (Kody on #1423)."""
        T.apply_platform(T.PLATFORMS["claude"], self.paths, now=lambda: STAMP, shim_proven=True)
        doc = self.load("claude")
        current = copy.deepcopy(self.file_groups()[0])
        for n in range(4):
            stale = copy.deepcopy(current)
            stale["hooks"][0]["command"] = f"/old/{n}/claude-file-guard-hook"
            doc["hooks"]["PreToolUse"].append(stale)
        write_json(self.config("claude"), doc, 0o600)
        with mock.patch.object(T, "probe_claude_files", return_value=[]) as probe:
            checks = self.verify("claude")
        probed = [c.args[0] for c in probe.call_args_list]
        self.assertEqual(probed, [T.claude_file_hook_command(self.paths), "/old/0/claude-file-guard-hook"])
        self.assertEqual(sum(1 for c in checks if "remove the stale entry by hand" in c.detail), 4)

    def test_apply_refuses_to_wire_in_a_missing_file_shim(self) -> None:
        os.unlink(self.paths.claude_file_shim)
        r = T.apply_platform(T.PLATFORMS["claude"], self.paths, now=lambda: STAMP)
        self.assertEqual(r.status, "refused", r)
        self.assertIn("file-guard shim", r.detail)

    def test_the_merge_never_touches_another_hook(self) -> None:
        doc = {"hooks": {"PreToolUse": [{"matcher": "Read", "hooks": [{"type": "command", "command": "x"}]}]}}
        new, action, _notes = T.merge_claude_files(doc, "/s/claude-file-guard-hook")
        self.assertEqual(action, "added")
        self.assertTrue(T._is_extension(doc, new))
        self.assertEqual(new["hooks"]["PreToolUse"][0], doc["hooks"]["PreToolUse"][0])
        self.assertEqual(T._combine_actions("unchanged", "added"), "added")
        self.assertEqual(T._combine_actions("updated", "added"), "updated")
        self.assertEqual(T._combine_actions("unchanged", "unchanged"), "unchanged")
        self.assertFalse(T.is_ours("/s/claude-file-guard-hook"))
        self.assertTrue(T.is_claude_file_hook("'/s p/claude-file-guard-hook'"))


class ZcodeSeatTests(World):
    """Z Code has no settings env block,  so the seat is declared in the hook command itself (AFC-813).

    Without the seat the file guard has no trusted seat and refuses every lane write,  so the installer
    writes the command with the seat in it and never strips it again.
    """

    def setUp(self) -> None:
        super().setUp()
        self.seed_platforms()

    def zcode_groups(self) -> list:
        return self.load("zcode")["hooks"]["events"]["PreToolUse"]

    def zcode_file_groups(self) -> list:
        return [
            g
            for g in self.zcode_groups()
            if any(T.is_claude_file_hook(h.get("command")) for h in g.get("hooks") or ())
        ]

    def test_the_shell_command_carries_the_seat(self) -> None:
        self.install(("zcode",))
        shell = [g for g in self.zcode_groups() if g.get("matcher") == "Bash"]
        self.assertEqual(len(shell), 1)
        command = shell[0]["hooks"][0]["command"]
        self.assertEqual(command, T.hook_command(self.paths, "claude", "ZC"))
        self.assertTrue(command.startswith(T.seat_prefix("ZC")), command)
        self.assertIn("AGENT_TAG:-ZC", command)

    def test_the_file_guard_group_carries_the_seat(self) -> None:
        self.install(("zcode",))
        groups = self.zcode_file_groups()
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["matcher"], T.ZCODE_FILE_MATCHER)
        command = groups[0]["hooks"][0]["command"]
        self.assertEqual(command, T.zcode_file_hook_command(self.paths, "ZC"))
        self.assertTrue(command.startswith(T.seat_prefix("ZC")), command)
        self.assertIn("AGENT_TAG:-ZC", command)

    def test_a_command_without_the_seat_is_updated_and_then_stable(self) -> None:
        self.install(("zcode",))
        doc = self.load("zcode")
        prefix = T.seat_prefix("ZC")
        for group in doc["hooks"]["events"]["PreToolUse"]:
            for hook in group["hooks"]:
                hook["command"] = hook["command"].replace(prefix, "")
        write_json(self.config("zcode"), doc)
        plan = T.plan_platform(T.PLATFORMS["zcode"], self.paths)
        self.assertEqual(plan.action, "update")
        r = T.apply_platform(T.PLATFORMS["zcode"], self.paths, now=lambda: STAMP, shim_proven=True)
        self.assertEqual(r.status, "updated", r)
        for group in self.zcode_groups():
            for hook in group["hooks"]:
                if T.is_ours(hook.get("command")) or T.is_claude_file_hook(hook.get("command")):
                    self.assertTrue(hook["command"].startswith(prefix), hook["command"])
        again = T.apply_platform(T.PLATFORMS["zcode"], self.paths, now=lambda: STAMP, shim_proven=True)
        self.assertEqual(again.status, "unchanged", again)

    def test_a_missing_file_group_is_added(self) -> None:
        self.install(("zcode",))
        doc = self.load("zcode")
        doc["hooks"]["events"]["PreToolUse"] = [
            g for g in doc["hooks"]["events"]["PreToolUse"] if g not in self.zcode_file_groups()
        ]
        write_json(self.config("zcode"), doc)
        self.assertFails(self.verify("zcode"), "no claude-file-guard-hook hook")
        plan = T.plan_platform(T.PLATFORMS["zcode"], self.paths)
        self.assertEqual(plan.action, "add")
        r = T.apply_platform(T.PLATFORMS["zcode"], self.paths, now=lambda: STAMP, shim_proven=True)
        self.assertEqual(r.status, "added", r)
        self.assertEqual(len(self.zcode_file_groups()), 1)

    def test_verify_runs_the_file_probes_and_they_pass(self) -> None:
        self.install(("zcode",))
        checks = self.verify("zcode")
        self.assertAllPass(checks)
        names = {c.name for c in checks}
        self.assertIn("file-guard", names)

    def test_a_stale_file_command_fails_verify(self) -> None:
        self.install(("zcode",))
        doc = self.load("zcode")
        for group in doc["hooks"]["events"]["PreToolUse"]:
            for hook in group["hooks"]:
                if T.is_claude_file_hook(hook.get("command")):
                    hook["command"] = "/bin/true # claude-file-guard-hook"
        write_json(self.config("zcode"), doc)
        self.assertFails(self.verify("zcode"), "Read/probe-placeholder/deny")

    def test_a_malformed_third_party_group_is_skipped_and_reported(self) -> None:
        """A group the fleet does not own must not block the fleet's own hook (Kody on #2279)."""
        self.install(("zcode",))
        doc = self.load("zcode")
        groups = doc["hooks"]["events"]["PreToolUse"]
        groups.insert(0, {"matcher": "Read", "hooks": "not-a-list"})
        groups.append("not-an-object")
        write_json(self.config("zcode"), doc)
        plan = T.plan_platform(T.PLATFORMS["zcode"], self.paths)
        self.assertNotEqual(plan.action, "refuse")
        checks = self.verify("zcode")
        self.assertIn("unreadable groups", {c.name for c in checks})
        self.assertEqual(
            T.zcode_unreadable_groups(doc),
            ["hooks.events.PreToolUse[0].hooks", "hooks.events.PreToolUse[4]"],
        )

    def test_the_seat_in_the_command_is_a_default_the_session_beats(self) -> None:
        """The prefix must not override a seat the session already declares (Kody on #2279)."""
        prefix = T.seat_prefix("ZC")
        cases = (
            ({}, "ZC"),
            ({"AGENT_SEAT": "CLAUDE"}, "CLAUDE"),
            ({"AGENT_TAG": "CODEX"}, "CODEX"),
            ({"AGENT_LAUNCH_SEAT": "GROK"}, "GROK"),
            ({"AGENT_SEAT": "CLAUDE", "AGENT_TAG": "CODEX"}, "CLAUDE"),
        )
        for env, want in cases:
            with self.subTest(env=env):
                child_env = os.environ.copy()
                for key in ("AGENT_SEAT", "AGENT_TAG", "AGENT_LAUNCH_SEAT", "AGENT_LAUNCHER"):
                    child_env.pop(key, None)
                child_env.update(env)
                out = subprocess.run(
                    ["/bin/sh", "-c", prefix + " sh -c 'printf %s \"$AGENT_SEAT\"'"],
                    capture_output=True,
                    text=True,
                    env=child_env,
                    timeout=30,
                )
                self.assertEqual(out.stdout, want)

    def test_the_merge_never_touches_another_hook(self) -> None:
        doc = {
            "hooks": {
                "events": {
                    "PreToolUse": [
                        {"matcher": "Read", "hooks": [{"type": "command", "command": "x"}]}
                    ]
                }
            }
        }
        new, action, _notes = T.merge_zcode_files(doc, "/s/claude-file-guard-hook")
        self.assertEqual(action, "added")
        self.assertTrue(T._is_extension(doc, new))
        self.assertEqual(new["hooks"]["events"]["PreToolUse"][0], doc["hooks"]["events"]["PreToolUse"][0])


class ZcodeBashToolSeatDefaultTests(World):
    """The Bash-tool seat default:  ~/.fleet-zcode-seat-bin (four shims at the front of PATH) plus the
    marked ~/.bashrc block, written by `apply zcode` only.

    The Z Code CLI bakes a shell snapshot from ~/.bashrc that carries PATH and shell functions but no
    plain env exports, so the seat declaration travels through the shims (and the guarded export in the
    block covers interactive shells).  Everything here runs against fake tools on a temp PATH:  the
    exec target an apply bakes in must derive from PATH at apply time, never from a hardcoded home.
    """

    def setUp(self) -> None:
        super().setUp()
        self.seed_platforms()
        self.toolbin = self.tmp / "toolbin"
        self.toolbin.mkdir()
        for name in T.ZCODE_SEAT_TOOLS:
            self.fake_tool(name)
        # The tools apply must resolve live on PATH, and nothing else on the host's PATH may answer:
        # the resolution has to come from this temp tree, whatever the host has in ~/.local/bin.
        path_patch = mock.patch.dict(os.environ, {"PATH": f"{self.toolbin}:/usr/bin:/bin"})
        path_patch.start()
        self.addCleanup(path_patch.stop)
        # verify zcode runs the hook probes against the stable dir, so the tools must be installed
        # before anything else (the same thing World.install does for the platforms it applies).
        r = T.apply_tools(self.source, self.paths, timeout=TIMEOUT, probes=False)
        self.assertTrue(r.ok, r)

    # -- builders

    def fake_tool(self, name: str, body: str = "#!/bin/sh\nexit 0\n") -> Path:
        p = self.toolbin / name
        p.write_text(body, encoding="utf-8")
        p.chmod(0o755)
        return p

    def seat_plan(self) -> T.ZcodeSeatPlan:
        return T.plan_zcode_seat_default(self.paths)

    def shim_path(self, name: str) -> Path:
        return self.home / T.ZCODE_SEAT_BIN_DIRNAME / name

    def install_zcode(self) -> T.Result:
        r = T.apply_platform(T.PLATFORMS["zcode"], self.paths, now=lambda: STAMP, shim_proven=True)
        self.assertTrue(r.ok, r)
        return r

    def child_env(self, extra: dict) -> dict:
        """A child environment with every seat and Z Code variable scrubbed, then the case's own values
        put back:  a shell running the tests inside a real Z Code session carries ZCODE_SESSION_ID, and
        a leftover one would turn the no-marker cases into seat-setting ones."""
        env = os.environ.copy()
        for key in (
            "AGENT_SEAT",
            "AGENT_TAG",
            "AGENT_LAUNCH_SEAT",
            "AGENT_LAUNCHER",
            "ZCODE_SESSION_ID",
            "ZCODE_RUNTIME_ENV",
        ):
            env.pop(key, None)
        env.update(extra)
        return env

    def bashrc(self) -> str:
        return (self.home / ".bashrc").read_text(encoding="utf-8")

    # -- plan

    def test_plan_reports_both_artifacts_before_apply(self) -> None:
        sp = self.seat_plan()
        self.assertEqual(sp.state, "new")
        self.assertEqual([fs.status for fs in sp.shims], ["new"] * len(T.ZCODE_SEAT_TOOLS))
        self.assertEqual(sp.dir_state, "absent")
        self.assertEqual(sp.bashrc_action, "create")
        self.assertEqual(sp.missing, [])
        for tool in T.ZCODE_SEAT_TOOLS:
            self.assertEqual(sp.resolved[tool], str(self.toolbin / tool))
        rc, out, _ = run_main(
            "plan",
            "--home",
            str(self.home),
            "--source",
            str(SCRIPTS_DIR),
            "--registry",
            str(REGISTRY_FILE),
            "--sha",
            SHA,
            "zcode",
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("seat default (Bash-tool shells)", out)
        self.assertIn("(exec " + str(self.toolbin / "simple-chat") + ")", out)

    def test_plan_blocks_the_whole_set_when_a_tool_is_missing(self) -> None:
        (self.toolbin / T.ZCODE_SEAT_TOOLS[1]).unlink()
        sp = self.seat_plan()
        self.assertEqual(sp.state, "blocked")
        self.assertEqual(sp.missing, [T.ZCODE_SEAT_TOOLS[1]])
        # the resolvable tools still show what apply would write; only the missing one is pending
        self.assertEqual({fs.rel: fs.status for fs in sp.shims}[T.ZCODE_SEAT_TOOLS[1]], "pending")
        self.assertEqual(
            {fs.status for fs in sp.shims if fs.rel != T.ZCODE_SEAT_TOOLS[1]}, {"new"}
        )
        rc, out, _ = run_main(
            "plan",
            "--home",
            str(self.home),
            "--source",
            str(SCRIPTS_DIR),
            "--registry",
            str(REGISTRY_FILE),
            "--sha",
            SHA,
            "zcode",
        )
        self.assertIn("all-or-nothing", out)

    # -- apply

    def test_apply_writes_the_shims_byte_exactly_with_their_modes(self) -> None:
        r = self.install_zcode()
        self.assertIn("seat default installed", r.detail)
        d = self.home / T.ZCODE_SEAT_BIN_DIRNAME
        self.assertTrue(d.is_dir())
        # The directory itself is private to the owner (0700):  it holds only this host's seat
        # shims, and listing or traversing it is nobody else's business.  The shims stay 0755
        # because they are executables every Z Code shell runs.
        self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700)
        for tool in T.ZCODE_SEAT_TOOLS:
            p = self.shim_path(tool)
            self.assertEqual(
                p.read_bytes(),
                T.render_zcode_seat_shim(tool, str(self.toolbin / tool)).encode("utf-8"),
                tool,
            )
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE((self.home / ".bashrc").stat().st_mode), 0o644)

    def test_the_exec_target_comes_from_path_at_apply_time(self) -> None:
        # A tool that moved between installs is drift verify can see:  the shim bakes WHERE the tool
        # was, so the bytes change when PATH resolves it elsewhere.  `other` comes FIRST, so it wins
        # over the same-named tool in the usual toolbin.
        other = self.tmp / "elsewhere"
        other.mkdir()
        moved = other / T.ZCODE_SEAT_TOOLS[0]
        moved.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        moved.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{other}:{self.toolbin}:/usr/bin:/bin"}):
            self.install_zcode()
        self.assertIn(
            f"exec {shlex.quote(str(moved))} ", self.shim_path(T.ZCODE_SEAT_TOOLS[0]).read_text()
        )
        # and the other three still resolve from the toolbin they were found in
        self.assertIn(
            f"exec {shlex.quote(str(self.toolbin / T.ZCODE_SEAT_TOOLS[1]))} ",
            self.shim_path(T.ZCODE_SEAT_TOOLS[1]).read_text(),
        )

    def test_a_re_apply_never_resolves_a_shim_through_itself(self) -> None:
        """Once installed, the shim dir sits at the front of PATH on a real host; the resolution must
        skip it, or the second apply would bake the shim as its own exec target and the first call
        would recurse forever."""
        self.install_zcode()
        first = self.shim_path(T.ZCODE_SEAT_TOOLS[0]).read_bytes()
        with mock.patch.dict(
            os.environ, {"PATH": f"{self.home / T.ZCODE_SEAT_BIN_DIRNAME}:{self.toolbin}:/usr/bin:/bin"}
        ):
            r = self.install_zcode()
        self.assertNotIn("seat default", r.detail)  # already current, nothing rewritten
        self.assertEqual(self.shim_path(T.ZCODE_SEAT_TOOLS[0]).read_bytes(), first)
        self.assertNotIn(
            str(self.home / T.ZCODE_SEAT_BIN_DIRNAME),
            self.shim_path(T.ZCODE_SEAT_TOOLS[0]).read_text(),
        )

    def test_a_missing_tool_writes_nothing_at_all(self) -> None:
        (self.toolbin / T.ZCODE_SEAT_TOOLS[2]).unlink()
        r = self.install_zcode()  # the hooks config still installs; only the seat default is held back
        self.assertIn("seat default not written", r.detail)
        self.assertIn(T.ZCODE_SEAT_TOOLS[2], r.detail)
        self.assertFalse((self.home / T.ZCODE_SEAT_BIN_DIRNAME).exists(), "all-or-nothing: no shims")
        self.assertFalse((self.home / ".bashrc").exists(), "all-or-nothing: no profile block")
        sp = self.seat_plan()
        self.assertEqual(sp.state, "blocked")
        checks = self.verify("zcode")
        seat = [c for c in checks if c.name.startswith("seat") or c.name == "bashrc block"]
        self.assertEqual([c.status for c in seat], ["WARN"] * len(seat))
        self.assertTrue(any(T.ZCODE_SEAT_TOOLS[2] in c.detail for c in seat), seat)

    def test_a_mode_drifted_shim_is_restored_by_apply(self) -> None:
        """A shim whose bytes match but which has no exec bit verifies FAIL, so plan must call it
        changed (stale, not current) and apply must rewrite it to 0755 instead of reporting 'already
        current' beside an unusable shim.  A tightened but executable mode (0750) verifies PASS, so
        plan keeps it same, apply leaves it unwidened, and the set reads current."""
        self.install_zcode()
        p = self.shim_path(T.ZCODE_SEAT_TOOLS[1])
        p.chmod(0o644)
        sp = self.seat_plan()
        self.assertEqual({fs.rel: fs.status for fs in sp.shims}[T.ZCODE_SEAT_TOOLS[1]], "changed")
        self.assertEqual(sp.state, "stale")
        r = self.install_zcode()
        self.assertIn("seat default installed", r.detail)
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o755)
        self.assertEqual(self.seat_plan().state, "current")
        # the same bytes at a tightened but executable mode are current, not drift
        p.chmod(0o750)
        sp = self.seat_plan()
        self.assertEqual({fs.rel: fs.status for fs in sp.shims}[T.ZCODE_SEAT_TOOLS[1]], "same")
        self.assertEqual(sp.state, "current")
        r2 = self.install_zcode()
        self.assertNotIn("seat default installed", r2.detail)
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o750)

    def test_plan_does_not_call_a_refused_or_foreign_seat_new(self) -> None:
        """State 'new' promises apply can write the whole set from here:  a refused profile or a
        foreign shim dir is refused by apply, so plan must not show it as pending-new."""
        target = self.home / "bashrc-real"
        target.write_text("# the owner's real profile\n", encoding="utf-8")
        (self.home / ".bashrc").symlink_to(target)
        sp = self.seat_plan()
        self.assertEqual(sp.bashrc_action, "refused")
        self.assertEqual(sp.state, "stale")
        # the plan emit points at the line that actually names this blocker
        rc, out, _ = run_main(
            "plan", "--home", str(self.home), "--source", str(SCRIPTS_DIR),
            "--registry", str(REGISTRY_FILE), "--sha", SHA, "zcode",
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("see the REFUSED line", out)
        self.assertNotIn("see the WARNING line", out)
        # the same for a shim dir that exists and is a symlink, with no profile trouble at all
        (self.home / ".bashrc").unlink()
        real_dir = self.home / "seat-bin-real"
        real_dir.mkdir()
        (self.home / T.ZCODE_SEAT_BIN_DIRNAME).symlink_to(real_dir)
        sp = self.seat_plan()
        self.assertEqual(sp.dir_state, "foreign")
        self.assertEqual(sp.state, "stale")
        self.assertTrue(any("symlink" in w for w in sp.warnings), sp.warnings)
        rc, out, _ = run_main(
            "plan", "--home", str(self.home), "--source", str(SCRIPTS_DIR),
            "--registry", str(REGISTRY_FILE), "--sha", SHA, "zcode",
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("see the WARNING line", out)
        self.assertNotIn("see the REFUSED line", out)

    def test_a_failed_seat_write_is_reported_as_partly_written(self) -> None:
        """The shims land before the profile, so a profile write that fails leaves a live partial set:
        the note must say 'partly written', never 'not written', or the operator thinks the disk is
        clean while PATH-fronted shims exist."""
        real_atomic = T.atomic_write
        bashrc = self.home / ".bashrc"

        def failing_write(path, data, mode):
            if str(path) == str(bashrc):
                raise OSError(28, "No space left on device")
            return real_atomic(path, data, mode)

        with mock.patch.object(T, "atomic_write", failing_write):
            r = self.install_zcode()
        self.assertTrue(r.ok, r)  # the hooks config landed and stayed
        self.assertIn("seat default partly written", r.detail)
        self.assertNotIn("seat default not written", r.detail)
        d = self.home / T.ZCODE_SEAT_BIN_DIRNAME
        self.assertTrue(d.is_dir())
        for tool in T.ZCODE_SEAT_TOOLS:
            self.assertTrue(self.shim_path(tool).is_file(), tool)

    def test_hooks_write_failure_leaves_the_seat_default_untouched(self) -> None:
        """The seat default is applied only after the hooks config has landed:  a hooks write that
        fails must leave no shim and no profile block behind (no partial apply), and the failure is
        what the Result reports."""
        real_atomic = T.atomic_write
        settings = self.config("zcode")

        def failing_write(path, data, mode):
            if str(path) == str(settings):
                raise OSError(28, "No space left on device")
            return real_atomic(path, data, mode)

        with mock.patch.object(T, "atomic_write", failing_write):
            r = T.apply_platform(T.PLATFORMS["zcode"], self.paths, now=lambda: STAMP, shim_proven=True)
        self.assertEqual(r.status, "failed", r)
        self.assertIn("not changed", r.detail)
        self.assertFalse((self.home / T.ZCODE_SEAT_BIN_DIRNAME).exists(), "no shims on a failed hooks write")
        self.assertFalse((self.home / ".bashrc").exists(), "no profile block on a failed hooks write")

    def test_seat_refusal_after_hooks_landed_reports_both_halves(self) -> None:
        """A seat default that cannot be written after the hooks config has landed must not roll the
        hooks write back:  the Result keeps the hooks status and names the seat default as the pending
        half, and the profile apply refused to manage is untouched."""
        target = self.home / "bashrc-real"
        target.write_text("# the owner's real profile\n", encoding="utf-8")
        (self.home / ".bashrc").symlink_to(target)
        r = self.install_zcode()
        self.assertTrue(r.ok, r)
        self.assertIn("seat default not written", r.detail)
        self.assertIn("symlink", r.detail)
        self.assertTrue(self.config("zcode").exists(), "the hooks config landed and stayed")
        self.assertFalse((self.home / T.ZCODE_SEAT_BIN_DIRNAME).exists(), "refused: no shims")
        self.assertEqual(target.read_text(encoding="utf-8"), "# the owner's real profile\n")

    # -- bashrc block

    def test_the_block_is_inserted_once_at_the_top_and_stays_put(self) -> None:
        self.install_zcode()
        text = self.bashrc()
        # a file the installer created leads with its two header lines, then the block before anything else
        head = text.split("# --- begin")[0]
        self.assertEqual(
            [ln for ln in head.split("\n") if ln.strip()],
            [
                "# ~/.bashrc: created by fleet_lanes.install_tools so the Z Code Bash-tool seat default has a",
                "# home on this host;  the marked block below is all of it.",
            ],
            head,
        )
        self.assertEqual(text.count("# --- begin " + T.ZCODE_SEAT_BLOCK_NAME), 1)
        self.assertIn(T.GENERATED_MARK, text)
        sp = self.seat_plan()
        self.assertEqual(sp.state, "current")
        self.assertEqual(sp.bashrc_action, "none")

    def test_an_edited_block_is_replaced_in_place_not_duplicated(self) -> None:
        self.install_zcode()
        text = self.bashrc()
        with (self.home / ".bashrc").open("w", encoding="utf-8") as fh:
            fh.write(text.replace("export AGENT_SEAT=ZC", "export AGENT_SEAT=ZZ"))
        sp = self.seat_plan()
        self.assertEqual(sp.bashrc_action, "replace")
        self.assertEqual(sp.state, "stale")
        self.install_zcode()
        new = self.bashrc()
        self.assertEqual(new.count("# --- begin " + T.ZCODE_SEAT_BLOCK_NAME), 1)
        self.assertIn("export AGENT_SEAT=ZC", new)
        self.assertNotIn("export AGENT_SEAT=ZZ", new)
        self.assertEqual(self.seat_plan().state, "current")

    def test_a_hand_block_is_replaced_and_the_rest_of_the_file_is_kept(self) -> None:
        """The host that had the fix by hand carries a seat block with no installer mark; apply must
        recognize it, remove it and put the marked block at the top, without touching other lines."""
        hand = (
            "# --- fleet: Z Code session seat declaration (ZC default, never an override) ---\n"
            "if [ -n \"${ZCODE_SESSION_ID:-}\" ] || [ -n \"${ZCODE_RUNTIME_ENV:-}\" ]; then\n"
            "  if [ -z \"${AGENT_SEAT:-}\" ] && [ -z \"${AGENT_LAUNCH_SEAT:-}\" ] && [ -z \"${AGENT_TAG:-}\" ]; then\n"
            "    export AGENT_SEAT=ZC\n"
            "  fi\n"
            "fi\n"
            "# --- end fleet: Z Code session seat declaration -------------------------------\n"
            "\n"
            "# Added by MiniMax Code\n"
            'export PATH="/somewhere/minimax/bin:$PATH"\n'
        )
        (self.home / ".bashrc").write_text(hand, encoding="utf-8")
        sp = self.seat_plan()
        self.assertEqual(sp.bashrc_action, "hand")
        self.assertEqual(sp.hand_line, 1)
        r = self.install_zcode()
        self.assertIn("replaced the hand-written seat block", r.detail)
        new = self.bashrc()
        self.assertNotIn("Z Code session seat declaration", new)
        self.assertTrue(new.startswith("# --- begin " + T.ZCODE_SEAT_BLOCK_NAME))
        self.assertIn("# Added by MiniMax Code", new)
        self.assertIn("/somewhere/minimax/bin", new)

    def test_idempotent_second_apply_writes_nothing(self) -> None:
        self.install_zcode()
        after_first = snapshot(self.home)
        r = self.install_zcode()
        self.assertNotIn("seat default", r.detail)
        self.assertEqual(snapshot(self.home), after_first)

    # -- shim behavior (the guard, run as a real shell)

    def _run_tracked(self, cmd: list[str], env: dict[str, str], timeout: int = 30) -> subprocess.CompletedProcess:
        """subprocess.run that cannot orphan a spawned shim on an interrupt:  the child runs in its own
        process group, and any exception (an assertion, a timeout, a KeyboardInterrupt) kills the whole
        group before propagating, so a mid-test teardown never leaves a shim or a sourced-shell child
        behind to hold the fixture's files open."""
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            start_new_session=True,
        )
        try:
            out, err = proc.communicate(timeout=timeout)
        except BaseException:
            with contextlib.suppress(ProcessLookupError, OSError):
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            proc.wait(timeout=10)
            raise
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)

    def test_the_shim_sets_the_seat_only_for_a_seatless_zcode_shell(self) -> None:
        """The precedence contract, run through the real shim:  a Z Code shell with no seat gets ZC; a
        launcher assignment, an existing seat or a chat tag wins; a process outside Z Code passes
        through with no seat."""
        self.fake_tool(T.ZCODE_SEAT_TOOLS[0], body='#!/bin/sh\nprintf %s "$AGENT_SEAT"\n')
        self.install_zcode()
        shim = str(self.shim_path(T.ZCODE_SEAT_TOOLS[0]))
        cases = (
            ({"ZCODE_SESSION_ID": "sess_x"}, "ZC"),
            ({"ZCODE_RUNTIME_ENV": "production"}, "ZC"),
            ({"ZCODE_SESSION_ID": "s", "AGENT_SEAT": "CODEX"}, "CODEX"),
            ({"ZCODE_SESSION_ID": "s", "AGENT_TAG": "CODEX"}, ""),
            ({"ZCODE_SESSION_ID": "s", "AGENT_LAUNCH_SEAT": "BF-TRADER", "AGENT_LAUNCHER": "botfleet"}, ""),
            ({}, ""),
        )
        for extra, want in cases:
            with self.subTest(env=extra):
                out = self._run_tracked([shim], self.child_env(extra))
                self.assertEqual(out.stdout, want, out)

    def test_the_shim_execs_the_resolved_target_with_arguments(self) -> None:
        self.fake_tool(
            T.ZCODE_SEAT_TOOLS[0],
            body='#!/bin/sh\n[ "$1" = "--format" ] && [ "$2" = claude ] && echo ARGS-OK\n',
        )
        self.install_zcode()
        out = self._run_tracked(
            [str(self.shim_path(T.ZCODE_SEAT_TOOLS[0])), "--format", "claude"],
            self.child_env({}),
        )
        self.assertEqual(out.stdout.strip(), "ARGS-OK", out)

    # -- bashrc behavior

    def test_the_block_guards_itself_against_resourcing_and_beats_nothing(self) -> None:
        self.install_zcode()
        base = self.child_env({"HOME": str(self.home), "ZCODE_SESSION_ID": "sess_x"})
        script = (
            f'source "{self.home / ".bashrc"}" && printf "%s\\n" "$AGENT_SEAT" && '
            f'source "{self.home / ".bashrc"}" && printf "%s\\n" "$AGENT_SEAT" && '
            'printf "%s\\n" "${PATH%%:*}"'
        )
        out = self._run_tracked(["/bin/bash", "-c", script], base)
        self.assertEqual(out.returncode, 0, out.stderr)
        seat1, seat2, front = out.stdout.strip().split("\n")
        self.assertEqual((seat1, seat2), ("ZC", "ZC"))
        self.assertEqual(front, str(self.home / T.ZCODE_SEAT_BIN_DIRNAME))
        # A launcher assignment set before the shell starts is never overridden.
        base = self.child_env({"HOME": str(self.home), "AGENT_LAUNCH_SEAT": "BF-TRADER"})
        script = f'source "{self.home / ".bashrc"}" && printf "%s\\n" "${{AGENT_SEAT:-unset}}"'
        out = self._run_tracked(["/bin/bash", "-c", script], base)
        self.assertEqual(out.stdout.strip(), "unset", out)

    def test_the_snapshot_baked_shim_dir_is_deduped_and_re_froned(self) -> None:
        """Dedupe-then-force-prepend:  when PATH already carries the shim dir but behind another entry
        that also holds a fleet tool (a stale snapshot bake), the block pulls it to the front and
        leaves exactly one copy, and a tool-less dir prepended later in the dotfiles cannot shadow the
        shims.  The block runs at the TOP of the file, so a later prepend of a directory holding its
        own copy of a fleet tool is the owner's explicit ordering choice and wins;  the block does not
        fight content the file adds after it."""
        decoy = self.tmp / "decoy-bin"
        decoy.mkdir()
        d = decoy / T.ZCODE_SEAT_TOOLS[0]
        d.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        d.chmod(0o755)
        late = self.home / "late-bin"
        late.mkdir()
        self.install_zcode()
        with (self.home / ".bashrc").open("a", encoding="utf-8") as fh:
            fh.write(f'export PATH="{late}:$PATH"\n')
        shim = str(self.shim_path(T.ZCODE_SEAT_TOOLS[0]))
        shim_dir = str(self.home / T.ZCODE_SEAT_BIN_DIRNAME)
        base = self.child_env(
            {
                "HOME": str(self.home),
                "ZCODE_SESSION_ID": "sess_x",
                "PATH": f"{decoy}:{shim_dir}:{self.toolbin}:/usr/bin:/bin",
            }
        )
        script = (
            f'source "{self.home / ".bashrc"}" && command -v simple-chat && printf "%s\\n" "$PATH" && '
            f'source "{self.home / ".bashrc"}" && command -v simple-chat && printf "%s\\n" "$PATH"'
        )
        out = self._run_tracked(["/bin/bash", "-c", script], base)
        self.assertEqual(out.returncode, 0, out.stderr)
        resolved_1, path_1, resolved_2, path_2 = out.stdout.strip().split("\n")
        self.assertEqual(resolved_1, shim, f"first source resolves the shim, not the decoy: {path_1}")
        self.assertEqual(resolved_2, shim, f"second source still resolves the shim: {path_2}")
        for path in (path_1, path_2):
            entries = path.split(":")
            self.assertEqual(entries.count(shim_dir), 1, path)  # one copy, never a stack
            self.assertLess(
                entries.index(shim_dir), entries.index(str(decoy)), path
            )  # the shims beat the decoy that PATH once put ahead

    def test_the_block_drops_empty_path_elements(self) -> None:
        """A trailing or doubled colon in PATH would otherwise survive the dedupe as an empty
        element, and an empty PATH element means the current directory — an executable lookup in
        whatever directory the shell happens to sit in.  The block drops them instead of keeping
        them, and the shim dir still comes out at the front."""
        self.install_zcode()
        base = self.child_env(
            {
                "HOME": str(self.home),
                "ZCODE_SESSION_ID": "sess_x",
                "PATH": f"{self.toolbin}:/usr/bin:/bin:",
            }
        )
        script = (
            f'source "{self.home / ".bashrc"}" && printf "%s\\n" "${{PATH%%:*}}" && '
            'printf "%s\\n" "$PATH"'
        )
        out = self._run_tracked(["/bin/bash", "-c", script], base)
        self.assertEqual(out.returncode, 0, out.stderr)
        front, path = out.stdout.strip().split("\n")
        self.assertEqual(front, str(self.home / T.ZCODE_SEAT_BIN_DIRNAME))
        self.assertNotIn("", path.split(":"), path)

    def test_a_readonly_bashrc_is_refused_by_apply_and_warned_by_verify(self) -> None:
        """A profile without the owner-write bit is apply's refused state, not a broken install:
        plan reports refused (so it never promises a write apply will not do), apply refuses, and
        verify WARNS with the owner's choices instead of FAILing on a remediation apply would then
        refuse to run."""
        bashrc = self.home / ".bashrc"
        bashrc.write_text("# the owner's own bashrc\n", encoding="utf-8")
        bashrc.chmod(0o444)
        self.addCleanup(bashrc.chmod, 0o644)
        r = self.install_zcode()
        # The hooks config still lands (it is independent); the seat default is the refused half.
        self.assertIn("seat default not written", r.detail)
        self.assertIn("read-only", r.detail)
        rc, out, _ = run_main(
            "plan",
            "--home",
            str(self.home),
            "--source",
            str(SCRIPTS_DIR),
            "--registry",
            str(REGISTRY_FILE),
            "--sha",
            SHA,
            "zcode",
        )
        self.assertIn("seat default REFUSED", out)
        self.assertIn("read-only", out)
        checks = [c for c in self.verify("zcode") if c.name == "bashrc block"]
        self.assertTrue(checks)
        self.assertTrue(all(c.status == "WARN" for c in checks), [c.detail for c in checks])
        self.assertTrue(any("read-only" in c.detail for c in checks))

    def test_a_readonly_bashrc_with_a_current_block_reads_current_everywhere(self) -> None:
        """The Kody round-4 disagreement:  a read-only profile whose marked block is already current
        needs nothing from apply, so the doctor passes it, plan calls it current, and neither names
        a refusal for a healthy host.  The refusal only exists when a write is owed."""
        self.install_zcode()
        (self.home / ".bashrc").chmod(0o444)
        self.addCleanup((self.home / ".bashrc").chmod, 0o644)
        sp = self.seat_plan()
        self.assertEqual(sp.bashrc_action, "none")
        self.assertEqual(sp.state, "current")
        checks = [c for c in self.verify("zcode") if c.name == "bashrc block"]
        self.assertEqual([c.status for c in checks], ["PASS"], [c.detail for c in checks])

    def test_verify_warns_on_a_seat_bin_apply_refuses_to_manage(self) -> None:
        """A symlinked seat dir and a seat dir that is a plain file are states apply deliberately
        refuses to manage, so the doctor WARNS with the by-hand remediation instead of FAILing on a
        command apply would refuse to run.  A genuinely missing dir stays a FAIL, because that is
        the one state a re-apply does fix."""
        self.install_zcode()
        d = self.home / T.ZCODE_SEAT_BIN_DIRNAME
        real = self.tmp / "seat-bin-elsewhere"
        real.mkdir()
        shutil.rmtree(d)
        d.symlink_to(real)
        checks = [c for c in self.verify("zcode") if c.name == "seat shim dir"]
        self.assertTrue(checks)
        self.assertTrue(all(c.status == "WARN" for c in checks), [c.detail for c in checks])
        self.assertTrue(any("symlink" in c.detail for c in checks))
        d.unlink()
        d.write_text("not a directory", encoding="utf-8")
        checks = [c for c in self.verify("zcode") if c.name == "seat shim dir"]
        self.assertTrue(all(c.status == "WARN" for c in checks), [c.detail for c in checks])
        d.unlink()
        checks = [c for c in self.verify("zcode") if c.name == "seat shim dir"]
        self.assertEqual([c.status for c in checks], ["FAIL"], [c.detail for c in checks])

    # -- verify

    def test_verify_passes_a_fresh_install_and_catches_drift(self) -> None:
        self.install_zcode()
        checks = self.verify("zcode")
        self.assertAllPass(checks)
        names = {c.name for c in checks}
        self.assertIn("seat shim dir", names)
        self.assertIn("bashrc block", names)
        for tool in T.ZCODE_SEAT_TOOLS:
            self.assertIn(f"shim {tool}", names)
        # a shim edited after apply
        p = self.shim_path(T.ZCODE_SEAT_TOOLS[3])
        p.write_text(p.read_text().replace("exec", "exec "), encoding="utf-8")
        self.assertFails(self.verify("zcode"), f"shim {T.ZCODE_SEAT_TOOLS[3]}")
        p.chmod(0o755)
        with p.open("w", encoding="utf-8") as fh:
            fh.write(T.render_zcode_seat_shim(T.ZCODE_SEAT_TOOLS[3], str(self.toolbin / T.ZCODE_SEAT_TOOLS[3])))
        # a shim that lost its exec bit
        p.chmod(0o644)
        self.assertFails(self.verify("zcode"), "not executable")
        p.chmod(0o755)
        # a shim dir with the wrong mode
        d = self.home / T.ZCODE_SEAT_BIN_DIRNAME
        os.chmod(d, 0o755)
        self.assertFails(self.verify("zcode"), "expected 0700")
        os.chmod(d, 0o700)
        # a bashrc without the block
        (self.home / ".bashrc").unlink()
        self.assertFails(self.verify("zcode"), "bashrc block")

    def test_verify_warns_about_unmanaged_dir_entries_and_stray_seat_lines(self) -> None:
        self.install_zcode()
        (self.shim_path(T.ZCODE_SEAT_TOOLS[0]).parent / "gh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        with (self.home / ".bashrc").open("a", encoding="utf-8") as fh:
            fh.write("\nexport AGENT_SEAT=SOMEONE\n")
        checks = self.verify("zcode")
        self.assertAllPass(checks)  # a WARN is honest but not a failure
        warns = [c for c in checks if c.status == "WARN"]
        self.assertTrue(any("does not write" in c.detail for c in warns), warns)
        self.assertTrue(any("stray seat lines" in c.name for c in warns), warns)

    def test_verify_warns_not_fails_on_an_unmanageable_profile(self) -> None:
        """A profile apply refuses to manage (a symlink today, a non-regular file just the same) is an
        unmanaged artifact, not a broken install:  verify says WARN with the remediation, never FAIL,
        so a host in that state does not read as permanently broken."""
        self.install_zcode()
        target = self.home / "bashrc-real"
        (self.home / ".bashrc").rename(target)
        (self.home / ".bashrc").symlink_to(target)
        checks = self.verify("zcode")
        self.assertAllPass(checks)
        warn = next(c for c in checks if c.name == "bashrc block")
        self.assertEqual(warn.status, "WARN")
        self.assertIn("symlink", warn.detail)
        self.assertIn("apply zcode", warn.detail)
        # the same verdict for a bashrc that exists but is not a regular file
        (self.home / ".bashrc").unlink()
        os.mkfifo(self.home / ".bashrc")
        checks = self.verify("zcode")
        self.assertAllPass(checks)
        warn = next(c for c in checks if c.name == "bashrc block")
        self.assertEqual(warn.status, "WARN")
        self.assertIn("not a regular file", warn.detail)

    def test_apply_refuses_a_non_regular_profile_and_writes_nothing(self) -> None:
        """A FIFO at ~/.bashrc is the owner's content:  apply must refuse the seat default rather than
        replace the file, after the hooks config has landed, and plan must say the same thing."""
        os.mkfifo(self.home / ".bashrc")
        r = self.install_zcode()
        self.assertTrue(r.ok, r)
        self.assertIn("seat default not written", r.detail)
        self.assertIn("not a regular file", r.detail)
        self.assertFalse((self.home / T.ZCODE_SEAT_BIN_DIRNAME).exists(), "refused: no shims")
        self.assertTrue(stat.S_ISFIFO(os.lstat(self.home / ".bashrc").st_mode), "the FIFO is untouched")
        sp = self.seat_plan()
        self.assertEqual(sp.bashrc_action, "refused")
        self.assertIn("not a regular file", sp.bashrc_reason)

    @unittest.skipIf(
        os.geteuid() == 0, "root passes every search and owner check, so the mode bits cannot deny it"
    )
    def test_an_unreadable_profile_is_unmanageable(self) -> None:
        """A profile this process cannot read cannot be classified or preserved, so every caller treats
        it as unmanageable:  apply refuses with nothing written and verify warns, never fails red on a
        state only the owner can repair."""
        p = self.home / ".bashrc"
        p.write_text("# the owner's\n", encoding="utf-8")
        os.chmod(p, 0o000)
        self.addCleanup(os.chmod, p, 0o644)
        kind, raw, reason = T._zcode_bashrc_read(str(p))
        self.assertEqual(kind, "unmanageable")
        self.assertIsNone(raw)
        self.assertIn("cannot be read", reason)
        r = self.install_zcode()
        self.assertTrue(r.ok, r)
        self.assertIn("seat default not written", r.detail)
        self.assertIn("cannot be read", r.detail)
        self.assertFalse((self.home / T.ZCODE_SEAT_BIN_DIRNAME).exists())
        # the profile check is a WARN with the remediation;  the missing shims are honest FAILs (the
        # set was never written), the same verdict a fresh host earns before its first apply
        checks = self.verify("zcode")
        block = [c for c in checks if c.name == "bashrc block"]
        self.assertEqual([c.status for c in block], ["WARN"])
        self.assertIn("cannot be read", block[0].detail)
        self.assertTrue(any(c.status == "FAIL" for c in checks if c.name.startswith("shim")), checks)

    def test_malformed_marker_layouts_are_refused_and_write_nothing(self) -> None:
        """A reversed marker pair or a hand-written block interleaved with the managed one would splice
        the profile at crossed indexes and duplicate or orphan unrelated lines, so classify refuses
        them before any write:  the profile stays byte-identical and no seat artifact appears."""
        ours_b = "# --- begin " + T.ZCODE_SEAT_BLOCK_NAME + " --- mark"
        ours_e = "# --- end " + T.ZCODE_SEAT_BLOCK_NAME + " --- mark"
        cases = {
            "reversed pair": f"{ours_e}\nkeep this line exactly\n{ours_b}\n",
            "reversed hand block": (
                "# --- end fleet: Z Code session seat declaration ---\n"
                "keep this line exactly\n"
                "# --- fleet: Z Code session seat declaration ---\n"
            ),
            "interleaved blocks": (
                "# --- fleet: Z Code session seat declaration ---\n"
                f"{ours_b}\n"
                "# --- end fleet: Z Code session seat declaration ---\n"
                f"{ours_e}\n"
            ),
            "hand block inside the managed one": (
                f"{ours_b}\n"
                "middle of the managed block\n"
                "# --- fleet: Z Code session seat declaration ---\n"
                "AGENT_SEAT=ZC\n"
                "# --- end fleet: Z Code session seat declaration ---\n"
                f"{ours_e}\n"
            ),
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                (self.home / ".bashrc").write_text(text, encoding="utf-8")
                with self.assertRaises(T.Refused):
                    T._zcode_bashrc_classify(text)
                sp = self.seat_plan()
                self.assertEqual(sp.bashrc_action, "refused")
                r = self.install_zcode()
                self.assertTrue(r.ok, r)
                self.assertIn("seat default not written", r.detail)
                self.assertEqual(self.bashrc(), text, "the profile stays byte-identical")
                self.assertFalse((self.home / T.ZCODE_SEAT_BIN_DIRNAME).exists())

    def test_stray_diagnostics_never_quote_the_profile_line(self) -> None:
        """The stray-line report names the line number and what matched, never the raw text:  a profile
        line can carry a credential on the same line as a seat word, and neither plan nor verify may
        copy that line into its output."""
        self.install_zcode()
        secret_line = "export AGENT_SEAT=guest # demo sk-do-not-leak-abc123"
        shim_line = f'export PATH="$HOME/{T.ZCODE_SEAT_BIN_DIRNAME}:$PATH" # sk-do-not-leak-def456'
        with (self.home / ".bashrc").open("a", encoding="utf-8") as fh:
            fh.write(secret_line + "\n" + shim_line + "\n")
        text = self.bashrc()
        first = text.split("\n").index(secret_line) + 1
        second = text.split("\n").index(shim_line) + 1
        sp = self.seat_plan()
        self.assertEqual(
            sp.stray,
            [
                f"line {first}: mentions AGENT_SEAT outside any managed block",
                f"line {second}: mentions {T.ZCODE_SEAT_BIN_DIRNAME} outside any managed block",
            ],
            sp.stray,
        )
        for entry in sp.stray:
            self.assertNotIn("sk-do-not-leak", entry)
            self.assertNotIn("guest", entry)
        checks = self.verify("zcode")
        self.assertAllPass(checks)
        stray = next(c for c in checks if c.name == "stray seat lines")
        self.assertIn(f"line {first}", stray.detail)
        self.assertIn(f"line {second}", stray.detail)
        self.assertNotIn("sk-do-not-leak", stray.detail)

    def test_a_crlf_profile_is_normalized_in_place_not_stacked(self) -> None:
        """CRLF endings do not defeat the markers (a trailing CR sits past the marker prefix), so a
        CRLF file reads as one prepend or one drifted block, never as a broken pair;  apply normalizes
        our span in place, the owner's lines keep their bytes, and the second apply is a no-op."""
        (self.home / ".bashrc").write_bytes(
            b"export PATH=/usr/local/bin:$PATH\r\n# a real line the owner keeps\r\n"
        )
        r = self.install_zcode()
        self.assertTrue(r.ok, r)
        self.assertIn("seat default installed", r.detail)
        text = self.bashrc()
        self.assertEqual(text.count("# --- begin " + T.ZCODE_SEAT_BLOCK_NAME), 1)
        # read the bytes:  read_text's universal newlines would quietly fold the CRLF the owner keeps
        raw = (self.home / ".bashrc").read_bytes()
        self.assertIn(b"export PATH=/usr/local/bin:$PATH\r\n", raw)
        self.assertIn(b"# a real line the owner keeps\r\n", raw)
        self.assertEqual(self.seat_plan().state, "current")
        r2 = self.install_zcode()
        self.assertNotIn("seat default", r2.detail)

    # -- platform gating

    def test_only_zcode_writes_the_artifacts(self) -> None:
        T.apply_tools(self.source, self.paths, timeout=TIMEOUT, probes=False)
        r = T.apply_platform(T.PLATFORMS["codex"], self.paths, now=lambda: STAMP, shim_proven=True)
        self.assertTrue(r.ok, r)
        self.assertNotIn("seat default", r.detail)
        self.assertFalse((self.home / T.ZCODE_SEAT_BIN_DIRNAME).exists())
        self.assertFalse((self.home / ".bashrc").exists())
        # the unchanged path is guarded too:  an already-current codex config installs nothing for it
        r2 = T.apply_platform(T.PLATFORMS["codex"], self.paths, now=lambda: STAMP, shim_proven=True)
        self.assertEqual(r2.status, "unchanged", r2)
        self.assertNotIn("seat default", r2.detail)
        self.assertFalse((self.home / T.ZCODE_SEAT_BIN_DIRNAME).exists())
        self.assertFalse((self.home / ".bashrc").exists())
        rc, out, _ = run_main(
            "plan",
            "--home",
            str(self.home),
            "--source",
            str(SCRIPTS_DIR),
            "--registry",
            str(REGISTRY_FILE),
            "--sha",
            SHA,
            "codex",
        )
        self.assertNotIn("seat default", out)
        rc, out, _ = run_main(
            "plan",
            "--home",
            str(self.home),
            "--source",
            str(SCRIPTS_DIR),
            "--registry",
            str(REGISTRY_FILE),
            "--sha",
            SHA,
            "zcode",
        )
        self.assertIn("seat default (Bash-tool shells)", out)

    def test_a_refused_zcode_apply_writes_none_of_the_artifacts(self) -> None:
        os.unlink(self.paths.hook_shim)  # no stable shim: the platform apply refuses before anything
        before = snapshot(self.home)
        r = T.apply_platform(T.PLATFORMS["zcode"], self.paths, now=lambda: STAMP)
        self.assertEqual(r.status, "refused", r)
        self.assertEqual(snapshot(self.home), before)


if __name__ == "__main__":
    unittest.main()
