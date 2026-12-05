#!/usr/bin/python3
"""Cases for the sibling server-lane-guard.py (Antigravity adapter).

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
REGISTRY = HERE.parent.parent.parent / "fleet-apps.json"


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
        # (expect, tool, cwd, args)
        ("allow", "run_command", code, {"CommandLine": "git status"}),
        ("allow", "run_command", code, {"CommandLine": "ls -la && git log --oneline -3"}),
        ("allow", "run_command", code, {"CommandLine": "git fetch origin"}),
        ("allow", "run_command", code, {"CommandLine": "lane path Example-Repo some-task"}),
        ("allow", "run_command", code, {"CommandLine": "AGENT_SEAT=ANTIGRAVITY lane new Example-Repo some-task"}),
        ("allow", "run_command", code, {"CommandLine": str(Path.home()) + "/.local/bin/lane retire some-task"}),
        ("allow", "run_command", code, {"CommandLine": "cd %s && npm test" % lanes}),
        ("allow", "run_command", lanes, {"CommandLine": "npm test"}),
        ("allow", "run_command", home, {"CommandLine": "echo hi > %s/scratch-note.txt" % scratch}),
        ("allow", "run_command", root, {"CommandLine": "git status", "Cwd": str(code)}),
        ("allow", "write_file", code, {"Path": str(lanes / "Example-Repo" / "antigravity-x" / "README.md")}),
        ("allow", "write_file", code, {"Path": str(scratch / "note.txt")}),
        ("allow", "edit_file", code, {"Path": str(lanes / "Example-Repo" / "antigravity-x" / "a.py")}),
        ("allow", "edit_file", code, {"Path": str(scratch / "note.txt")}),
        ("allow", "view_file", code, {"AbsolutePath": str(code / "README.md")}),
        ("deny", "run_command", code, {"CommandLine": "npm install"}),
        ("deny", "run_command", code, {"CommandLine": "lane path Example-Repo some-task\ntouch notes.txt"}),
        ("deny", "run_command", code, {"CommandLine": "lane path Example-Repo some-task\r\nnpm install"}),
        ("deny", "run_command", code, {"CommandLine": "echo x > notes.txt"}),
        ("deny", "run_command", code, {"CommandLine": "git commit -am wip"}),
        ("deny", "run_command", code, {"CommandLine": "git checkout -b antigravity/foo"}),
        ("deny", "run_command", code, {"CommandLine": "AGENT_SEAT=ANTIGRAVITY lane new X y; rm -rf %s" % code}),
        ("deny", "run_command", home, {"CommandLine": "rm -rf %s/docs" % code}),
        ("deny", "run_command", lanes, {"CommandLine": "cp a.txt %s/a.txt" % code}),
        ("deny", "run_command", code, {"CommandLine": "git worktree add %s/foo" % code.parent}),
        ("deny", "run_command", home, {"CommandLine": "git clone %s %s/clone" % (fleet_origin, scratch)}),
        ("deny", "write_file", home, {"Path": str(code / "new.txt")}),
        ("deny", "write_file", lanes, {"Path": str(code / "README.md")}),
        ("deny", "edit_file", lanes, {"Path": str(code / "README.md")}),
        ("deny", "edit_file", home, {"Path": str(code / "new.txt")}),
    ]
    return cases


def invoke(raw, root=None):
    env = dict(os.environ, AGENT_SEAT="ANTIGRAVITY", SERVER_LANE_GUARD=GUARD)
    if root is not None:
        env["FLEET_CODE_ROOT"] = str(root / "Code")
        env["FLEET_LANES_ROOT"] = str(root / "apps" / "lanes")
        env["FLEET_APPS_JSON"] = str(root / "fleet-apps.json")
    try:
        proc = subprocess.run([sys.executable, "-I", "-S", HOOK], input=raw,
                              capture_output=True, text=True, env=env, timeout=10)
    except subprocess.TimeoutExpired:
        return 124, ""
    except FileNotFoundError:
        return 127, ""
    return proc.returncode, proc.stdout


def run(tool, cwd, args, root):
    payload = {"hookEventName": "PreToolUse", "cwd": str(cwd), "toolCall": {"id": "t1", "name": tool, "args": args}}
    rc, out = invoke(json.dumps(payload), root)
    if rc != 0:
        return "error"
    verdict = json.loads(out)
    return "deny" if verdict.get("decision") == "deny" and verdict.get("reason") else "allow"


def main():
    failed = 0
    root = Path(tempfile.mkdtemp(prefix="lane-guard-fixture-"))
    try:
        cases = fixture(root)
        for expect, tool, cwd, args in cases:
            got = run(tool, cwd, args, root)
            mark = "ok  " if got == expect else "FAIL"
            failed += got != expect
            print("%s %-5s %-12s %-30s %s" % (mark, expect, tool, cwd, json.dumps(args)[:70]))
        # fail-open on unreadable input: an explicit allow and exit 0
        for label, raw in (("bad json", "not json"), ("empty stdin", ""),
                           ("unknown tool", json.dumps({"toolCall": {"name": "x", "args": {}}}))):
            rc, out = invoke(raw)
            good = rc == 0 and json.loads(out).get("decision") == "allow"
            failed += not good
            print("%s %-5s %-12s %s" % ("ok  " if good else "FAIL", "allow", "fail-open", label))
        # parsed input with the wrong shape is refused with a clear reason
        for label, raw in (("non-object payload", json.dumps([1, 2])),
                           ("non-object toolCall", json.dumps({"toolCall": 7})),
                           ("missing command", json.dumps({"toolCall": {"name": "run_command", "args": {}}})),
                           ("non-string field", json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": 42}}}))):
            rc, out = invoke(raw)
            good = rc == 0 and json.loads(out).get("decision") == "deny"
            failed += not good
            print("%s %-5s %-12s %s" % ("ok  " if good else "FAIL", "deny", "malformed", label))
        # field fallbacks
        fb = [("allow", {"tool_name": "run_command", "tool_input": {"command": "git status"}, "cwd": str(root / "Code" / "Example-Repo")}),
              ("deny", {"toolName": "run_command", "toolInput": {"commandLine": "npm install"}, "cwd": str(root / "Code" / "Example-Repo")}),
              ("deny", {"tool_name": "write_file", "tool_input": {"path": str(root / "Code" / "Example-Repo" / "n.txt")}, "cwd": str(root / "home")})]
        for expect, payload in fb:
            rc, out = invoke(json.dumps(payload), root)
            got = "deny" if rc == 0 and json.loads(out).get("decision") == "deny" else ("allow" if rc == 0 else "error")
            failed += got != expect
            print("%s %-5s %-12s %s" % ("ok  " if got == expect else "FAIL", expect, "fallback", sorted(payload)[0]))
        total = len(cases) + 7 + len(fb)
        print("%d case(s), %d failed" % (total, failed))
    finally:
        shutil.rmtree(root, ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
