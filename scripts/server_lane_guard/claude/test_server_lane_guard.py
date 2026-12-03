#!/usr/bin/python3
"""Cases for server-lane-guard.py.  Run: /usr/bin/python3 -I -S /home/jay/.claude/hooks/test_server_lane_guard.py"""
import json
import os
import subprocess
import sys

HOOK = "/home/jay/.claude/hooks/server-lane-guard.py"
CODE = "/home/jay/Code/AI-Fleet-Coordinator"
LANE = "/home/jay/apps/lanes"

CASES = [
    # (expect, tool, cwd, input)
    ("allow", "Bash", CODE, {"command": "git status"}),
    ("allow", "Bash", CODE, {"command": "ls -la && git log --oneline -3"}),
    ("allow", "Bash", CODE, {"command": "git fetch origin"}),
    ("allow", "Bash", CODE, {"command": "git merge --ff-only origin/main"}),
    ("allow", "Bash", CODE, {"command": "lane path FleetLink some-task"}),
    ("allow", "Bash", CODE, {"command": "AGENT_SEAT=CLAUDE lane new AI-Fleet-Coordinator some-task"}),
    ("allow", "Bash", CODE, {"command": "AGENT_SEAT=CLAUDE lane retire some-task"}),
    ("deny", "Bash", CODE, {"command": "AGENT_SEAT=CLAUDE lane new X y; rm -rf /home/jay/Code/x"}),
    ("deny", "Bash", CODE, {"command": "AGENT_SEAT=CLAUDE rm -rf /home/jay/Code/x"}),
    ("deny", "Bash", CODE, {"command": "lane path FleetLink some-task\ntouch notes.txt"}),
    ("deny", "Bash", CODE, {"command": "lane path FleetLink some-task\r\nnpm install"}),
    ("allow", "Bash", CODE, {"command": "cd /home/jay/apps/lanes && npm test"}),
    ("allow", "Bash", LANE, {"command": "npm test"}),
    ("allow", "Bash", "/home/jay", {"command": "echo hi > /home/jay/apps/scratch-note.txt"}),
    ("allow", "Write", CODE, {"file_path": "/home/jay/apps/lanes/FleetLink/claude-x/README.md"}),
    ("allow", "Edit", CODE, {"file_path": "/tmp/scratch.txt"}),
    ("allow", "Read", CODE, {"file_path": CODE + "/README.md"}),
    ("deny", "Bash", CODE, {"command": "npm install"}),
    ("deny", "Bash", CODE, {"command": "echo x > notes.txt"}),
    ("deny", "Bash", CODE, {"command": "git commit -am wip"}),
    ("deny", "Bash", CODE, {"command": "git checkout -b claude/foo"}),
    ("deny", "Bash", "/home/jay", {"command": "rm -rf /home/jay/Code/FleetLink/docs"}),
    ("deny", "Bash", LANE, {"command": "cp a.txt /home/jay/Code/FleetLink/a.txt"}),
    ("deny", "Bash", CODE, {"command": "git worktree add /home/jay/Code/foo"}),
    ("deny", "Bash", "/home/jay", {"command": "git clone https://github.com/Simple-With-Us/FleetLink /tmp/fl"}),
    ("deny", "Edit", LANE, {"file_path": CODE + "/README.md"}),
    ("deny", "Write", "/home/jay", {"file_path": "/home/jay/Code/FleetLink/new.txt"}),
    ("deny", "NotebookEdit", "/home/jay", {"notebook_path": "/home/jay/Code/FleetLink/n.ipynb"}),
]


def run(tool, cwd, tool_input):
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": cwd, "tool_input": tool_input}
    env = dict(os.environ, AGENT_SEAT="CLAUDE")
    out = subprocess.run(["/usr/bin/python3", "-I", "-S", HOOK], input=json.dumps(payload),
                         capture_output=True, text=True, env=env, timeout=10).stdout
    return "deny" if '"deny"' in out else "allow"


def main():
    failed = 0
    os.makedirs(LANE, exist_ok=True)
    for expect, tool, cwd, tool_input in CASES:
        got = run(tool, cwd, tool_input)
        mark = "ok  " if got == expect else "FAIL"
        failed += got != expect
        print("%s %-5s %-12s %-30s %s" % (mark, expect, tool, cwd, json.dumps(tool_input)[:70]))
    print("%d case(s), %d failed" % (len(CASES), failed))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
