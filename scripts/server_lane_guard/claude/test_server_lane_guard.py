#!/usr/bin/python3
"""Cases for the sibling server-lane-guard.py (Claude adapter).

Hermetic: fixture roots come from a temporary directory and reach the guard
through FLEET_CODE_ROOT / FLEET_LANES_ROOT / SERVER_LANE_GUARD.  Run:
/usr/bin/python3 -I -S test_server_lane_guard.py
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
HOOK = str(HERE / "server-lane-guard.py")
GUARD = str(HERE.parent / "guard.py")


def fixture(root):
    home = root / "home"
    code = root / "Code" / "Example-Repo"
    lanes = root / "apps" / "lanes"
    scratch = root / "scratch"
    for directory in (home, code, lanes, scratch):
        directory.mkdir(parents=True)
    # Synthetic registry identities: no live owner or app names in fixtures.
    (root / "fleet-apps.json").write_text(json.dumps({
        "owner": "Fixture-Org",
        "apps": [{"repo": "Fixture-Repo", "codeDir": "Fixture-Repo", "worktreePrefix": "fixture"}],
        "seats": [],
    }))
    fleet_origin = "https://github.com/Fixture-Org/Fixture-Repo"
    cases = [
        # (expect, tool, cwd, input)
        ("allow", "Bash", code, {"command": "git status"}),
        ("allow", "Bash", code, {"command": "ls -la && git log --oneline -3"}),
        ("allow", "Bash", code, {"command": "git fetch origin"}),
        ("allow", "Bash", code, {"command": "git merge --ff-only origin/main"}),
        ("allow", "Bash", code, {"command": "lane path Example-Repo some-task"}),
        ("allow", "Bash", code, {"command": "AGENT_SEAT=CLAUDE lane new Example-Repo some-task"}),
        ("allow", "Bash", code, {"command": "AGENT_SEAT=CLAUDE lane retire some-task"}),
        ("deny", "Bash", code, {"command": "AGENT_SEAT=CLAUDE lane new X y; rm -rf %s" % code}),
        ("deny", "Bash", code, {"command": "AGENT_SEAT=CLAUDE rm -rf %s" % code}),
        ("deny", "Bash", code, {"command": "lane path Example-Repo some-task\ntouch notes.txt"}),
        ("deny", "Bash", code, {"command": "lane path Example-Repo some-task\r\nnpm install"}),
        ("allow", "Bash", code, {"command": "cd %s && npm test" % lanes}),
        ("allow", "Bash", lanes, {"command": "npm test"}),
        ("allow", "Bash", home, {"command": "echo hi > %s/scratch-note.txt" % scratch}),
        ("allow", "Write", code, {"file_path": str(lanes / "Example-Repo" / "claude-x" / "README.md")}),
        ("allow", "Edit", code, {"file_path": str(scratch / "note.txt")}),
        ("allow", "Read", code, {"file_path": str(code / "README.md")}),
        ("deny", "Bash", code, {"command": "npm install"}),
        ("deny", "Bash", code, {"command": "echo x > notes.txt"}),
        ("deny", "Bash", code, {"command": "git commit -am wip"}),
        ("deny", "Bash", code, {"command": "git checkout -b claude/foo"}),
        ("deny", "Bash", home, {"command": "rm -rf %s/docs" % code}),
        ("deny", "Bash", lanes, {"command": "cp a.txt %s/a.txt" % code}),
        ("deny", "Bash", code, {"command": "git worktree add %s/foo" % code.parent}),
        ("deny", "Bash", home, {"command": "git clone %s %s/clone" % (fleet_origin, scratch)}),
        ("deny", "Edit", lanes, {"file_path": str(code / "README.md")}),
        ("deny", "Write", home, {"file_path": str(code / "new.txt")}),
        ("deny", "NotebookEdit", home, {"notebook_path": str(code / "n.ipynb")}),
    ]
    return cases


def invoke(raw, root=None):
    env = dict(os.environ, AGENT_SEAT="CLAUDE", SERVER_LANE_GUARD=GUARD)
    if root is not None:
        env["FLEET_CODE_ROOT"] = str(root / "Code")
        env["FLEET_LANES_ROOT"] = str(root / "apps" / "lanes")
        env["FLEET_APPS_JSON"] = str(root / "fleet-apps.json")
    try:
        proc = subprocess.run([sys.executable, "-I", "-S", HOOK], input=json.dumps(raw),
                              capture_output=True, text=True, env=env, timeout=10)
    except subprocess.TimeoutExpired:
        return 124, ""
    except FileNotFoundError:
        return 127, ""
    return proc.returncode, proc.stdout


def run(tool, cwd, tool_input, root):
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": str(cwd), "tool_input": tool_input}
    rc, out = invoke(payload, root)
    if rc != 0:
        return "error"
    return "deny" if '"deny"' in out else "allow"


def main():
    failed = 0
    root = Path(tempfile.mkdtemp(prefix="lane-guard-fixture-"))
    try:
        cases = fixture(root)
        for expect, tool, cwd, tool_input in cases:
            got = run(tool, cwd, tool_input, root)
            mark = "ok  " if got == expect else "FAIL"
            failed += got != expect
            print("%s %-5s %-12s %-30s %s" % (mark, expect, tool, cwd, json.dumps(tool_input)[:70]))
        # fail-open on unreadable input: no output, exit 0
        for label, raw in (("bad json", "not json"), ("empty stdin", "")):
            env = dict(os.environ, AGENT_SEAT="CLAUDE", SERVER_LANE_GUARD=GUARD,
                       FLEET_CODE_ROOT=str(root / "Code"), FLEET_LANES_ROOT=str(root / "apps" / "lanes"))
            try:
                proc = subprocess.run([sys.executable, "-I", "-S", HOOK], input=raw,
                                      capture_output=True, text=True, env=env, timeout=10)
                good = proc.returncode == 0 and not proc.stdout.strip()
            except subprocess.TimeoutExpired:
                sys.exit(124)  # the distinct timeout code, not a generic failure
            except FileNotFoundError:
                sys.exit(127)  # the distinct missing-interpreter code
            failed += not good
            print("%s %-5s %-12s %s" % ("ok  " if good else "FAIL", "allow", "fail-open", label))
        # parsed input with the wrong shape is refused with a clear reason
        for label, raw in (("non-object payload", [1, 2]),
                           ("non-string tool_name", {"tool_name": 7, "tool_input": {}}),
                           ("non-object tool_input", {"tool_name": "Bash", "tool_input": 5})):
            rc, out = invoke(raw, root)
            good = rc == 0 and '"deny"' in out
            failed += not good
            print("%s %-5s %-12s %s" % ("ok  " if good else "FAIL", "deny", "malformed", label))
        total = len(cases) + 5
        print("%d case(s), %d failed" % (total, failed))
    finally:
        shutil.rmtree(root, ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
