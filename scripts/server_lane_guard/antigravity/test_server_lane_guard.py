#!/usr/bin/python3
"""Cases for server-lane-guard.py (Antigravity).  Run: /usr/bin/python3 -I -S /home/jay/.gemini/antigravity/hooks/test_server_lane_guard.py"""
import json
import os
import subprocess
import sys

HOOK = "/home/jay/.gemini/antigravity/hooks/server-lane-guard.py"
CODE = "/home/jay/Code/AI-Fleet-Coordinator"
LANE = "/home/jay/apps/lanes"

CASES = [
    # (expect, tool, cwd, args)
    ("allow", "run_command", CODE, {"CommandLine": "git status"}),
    ("allow", "run_command", CODE, {"CommandLine": "ls -la && git log --oneline -3"}),
    ("allow", "run_command", CODE, {"CommandLine": "git fetch origin"}),
    ("allow", "run_command", CODE, {"CommandLine": "lane path FleetLink some-task"}),
    ("allow", "run_command", CODE, {"CommandLine": "AGENT_SEAT=ANTIGRAVITY lane new AI-Fleet-Coordinator some-task"}),
    ("allow", "run_command", CODE, {"CommandLine": "/home/jay/.local/bin/lane retire some-task"}),
    ("allow", "run_command", CODE, {"CommandLine": "cd /home/jay/apps/lanes && npm test"}),
    ("allow", "run_command", LANE, {"CommandLine": "npm test"}),
    ("allow", "run_command", "/home/jay", {"CommandLine": "echo hi > /home/jay/apps/scratch-note.txt"}),
    ("allow", "run_command", "/", {"CommandLine": "git status", "Cwd": CODE}),
    ("allow", "write_file", CODE, {"Path": "/home/jay/apps/lanes/FleetLink/antigravity-x/README.md"}),
    ("allow", "write_file", CODE, {"Path": "/tmp/scratch.txt"}),
    ("allow", "edit_file", CODE, {"Path": "/home/jay/apps/lanes/FleetLink/antigravity-x/a.py"}),
    ("allow", "edit_file", CODE, {"Path": "/tmp/scratch.txt"}),
    ("allow", "view_file", CODE, {"AbsolutePath": CODE + "/README.md"}),
    ("deny", "run_command", CODE, {"CommandLine": "npm install"}),
    ("deny", "run_command", CODE, {"CommandLine": "lane path FleetLink some-task\ntouch notes.txt"}),
    ("deny", "run_command", CODE, {"CommandLine": "lane path FleetLink some-task\r\nnpm install"}),
    ("deny", "run_command", CODE, {"CommandLine": "echo x > notes.txt"}),
    ("deny", "run_command", CODE, {"CommandLine": "git commit -am wip"}),
    ("deny", "run_command", CODE, {"CommandLine": "git checkout -b antigravity/foo"}),
    ("deny", "run_command", CODE, {"CommandLine": "AGENT_SEAT=ANTIGRAVITY lane new X y; rm -rf /home/jay/Code/x"}),
    ("deny", "run_command", "/home/jay", {"CommandLine": "rm -rf /home/jay/Code/FleetLink/docs"}),
    ("deny", "run_command", LANE, {"CommandLine": "cp a.txt /home/jay/Code/FleetLink/a.txt"}),
    ("deny", "run_command", CODE, {"CommandLine": "git worktree add /home/jay/Code/foo"}),
    ("deny", "run_command", "/home/jay", {"CommandLine": "git clone https://github.com/Simple-With-Us/FleetLink /tmp/fl"}),
    ("deny", "write_file", "/home/jay", {"Path": "/home/jay/Code/FleetLink/new.txt"}),
    ("deny", "write_file", LANE, {"Path": CODE + "/README.md"}),
    ("deny", "edit_file", LANE, {"Path": CODE + "/README.md"}),
    ("deny", "edit_file", "/home/jay", {"Path": "/home/jay/Code/FleetLink/new.txt"}),
]


def invoke(raw):
    env = dict(os.environ, AGENT_SEAT="ANTIGRAVITY")
    proc = subprocess.run(["/usr/bin/python3", "-I", "-S", HOOK], input=raw,
                          capture_output=True, text=True, env=env, timeout=10)
    return proc.returncode, proc.stdout


def run(tool, cwd, args):
    payload = {"hookEventName": "PreToolUse", "cwd": cwd, "toolCall": {"id": "t1", "name": tool, "args": args}}
    rc, out = invoke(json.dumps(payload))
    verdict = json.loads(out)
    if rc != 0:
        return "error"
    return "deny" if verdict.get("decision") == "deny" and verdict.get("reason") else "allow"


def main():
    failed = 0
    os.makedirs(LANE, exist_ok=True)
    for expect, tool, cwd, args in CASES:
        got = run(tool, cwd, args)
        mark = "ok  " if got == expect else "FAIL"
        failed += got != expect
        print("%s %-5s %-12s %-30s %s" % (mark, expect, tool, cwd, json.dumps(args)[:70]))
    # fail-open on wrapper/JSON errors: {} and exit 0
    for label, raw in (("bad json", "not json"), ("empty stdin", ""), ("unknown tool", json.dumps({"toolCall": {"name": "x", "args": {}}}))):
        rc, out = invoke(raw)
        good = rc == 0 and out.strip() == "{}"
        failed += not good
        print("%s %-5s %-12s %s" % ("ok  " if good else "FAIL", "allow", "fail-open", label))
    # field fallbacks
    fb = [("allow", {"tool_name": "run_command", "tool_input": {"command": "git status"}, "cwd": CODE}),
          ("deny", {"toolName": "run_command", "toolInput": {"commandLine": "npm install"}, "cwd": CODE}),
          ("deny", {"tool_name": "write_file", "tool_input": {"path": "/home/jay/Code/FleetLink/n.txt"}, "cwd": "/home/jay"})]
    for expect, payload in fb:
        rc, out = invoke(json.dumps(payload))
        got = "deny" if rc == 0 and json.loads(out).get("decision") == "deny" else ("allow" if rc == 0 else "error")
        failed += got != expect
        print("%s %-5s %-12s %s" % ("ok  " if got == expect else "FAIL", expect, "fallback", sorted(payload)[0]))
    total = len(CASES) + 3 + len(fb)
    print("%d case(s), %d failed" % (total, failed))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
