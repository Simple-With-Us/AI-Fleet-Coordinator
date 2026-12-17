#!/usr/bin/env python3
"""Seat-name lint: shared infra never carries a seat's name (the modify-all rule).

A pull request must not introduce a NEW seat-named resource in the shared-infra
file classes: GitHub workflows, docker compose files, Dockerfiles and TOML
configs.  Only lines added by the pull request are scanned, so grandfathered
per-seat usage never trips the gate;  the allowlist below covers the per-seat
patterns that are correct by design (per-seat route credentials, [seat.X]
config sections, seat:X / claimed:X attribution labels).

Runs on pull_request events only;  on any other event it reports a skip and
passes.  The diff compares the merge commit with its first parent, the exact
base GitHub merged against, the same reading the mirror check uses.
"""

import hashlib
import os
import re
import subprocess
import sys

# Distinctive names match case-insensitively on word boundaries;  the short or
# common ones (MA, ROB, MM, AG) must be uppercase to keep prose ("comma",
# "program") from tripping the gate.
SEAT_RE = re.compile(
    r"\b(?i:echo|wise|jet|claude|minimax|muse|grok)\b|\b(MA|ROB|MM|AG)\b",
)

# Per-seat patterns that are correct by design.  Each pattern exempts only
# its own span:  the span is cut out of the line and the rest of the line is
# still scanned, so an allowlisted token cannot hide an unrelated seat-named
# resource on the same line.
ALLOW_RES = [
    re.compile(pattern)
    for pattern in [
        r"ZULIP_(ECHO|WISE|MA|JET)_",  # per-seat Zulip credentials
        r"(ECHO|WISE|MA|JET)_(ZULIP|LISTENER|WEBHOOK|ROUTINE|SMTP)_",
        r"(MA|JET|WISE|ECHO)_ROUTINE_(URL|KEY)",  # per-seat routine wiring
        r"\[seat\.[^\]]*\]",  # [seat.ECHO] sections
        r"\bseat:(ECHO|WISE|MA|JET|CLAUDE|MM|AG)\b",
        r"\bclaimed:(ECHO|WISE|MA|JET|CLAUDE|MM|AG)\b",
    ]
]

# Dated backups stay untouched:  a backup line is exempt as a whole, because
# the backup's name legitimately carries the names it was taken from.
ALLOW_BAK = re.compile(r"\.bak\b")

PATHSPECS = [
    ".github/workflows/*.yml",
    ".github/workflows/*.yaml",
    ".github/*.yml",
    "**/docker-compose*.yml",
    "**/docker-compose*.yaml",
    "**/Dockerfile",
    "**/*.toml",
]


def seat_names_in(line):
    """Return the seat names an added line introduces, honouring the allowlist."""
    if ALLOW_BAK.search(line):
        return []
    remaining = line
    for allow in ALLOW_RES:
        # Cut each allowlisted span out (a space, so the neighbours of the cut
        # can never fuse into a new token) and scan what is left.
        remaining = allow.sub(" ", remaining)
    return sorted({m.group(0).lower() for m in SEAT_RE.finditer(remaining)})


def find_violations(added_lines):
    """added_lines: iterable of (path, text) for lines the change adds."""
    violations = []
    for path, text in added_lines:
        names = seat_names_in(text)
        if names:
            violations.append((path, text, names))
    return violations


def added_lines_from_diff(diff_text):
    current_path = None
    for raw in diff_text.splitlines():
        if raw.startswith("+++ b/"):
            current_path = raw[len("+++ b/") :]
        elif raw.startswith("+") and not raw.startswith("+++"):
            if current_path is not None:
                yield current_path, raw[1:]


def pr_diff():
    try:
        proc = subprocess.run(
            ["git", "diff", "--unified=0", "HEAD^1", "HEAD", "--"] + PATHSPECS,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        sys.stderr.write("seat-name lint: git diff timed out after 30s\n")
        sys.exit(124)
    except FileNotFoundError:
        sys.stderr.write("seat-name lint: git executable not found\n")
        sys.exit(127)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr)
        sys.exit("seat-name lint: could not diff HEAD^1..HEAD")
    return proc.stdout


def main():
    if os.environ.get("GITHUB_EVENT_NAME", "pull_request") != "pull_request":
        print("seat-name lint: not a pull_request event; skipped")
        return 0
    violations = find_violations(added_lines_from_diff(pr_diff()))
    if not violations:
        print("seat-name lint: no seat-named shared-infra additions")
        return 0
    print("seat-name lint: shared infra must not carry a seat's name (modify-all rule):")
    for path, text, names in violations:
        digest = hashlib.sha256(text.encode()).hexdigest()[:10]
        print("  %s  [seats: %s, line sha256-10: %s]" % (path, ", ".join(names), digest))
    print("  (added-line content withheld so CI logs cannot carry secret values)")
    print(
        "Rename the resource without the seat name, or extend the allowlist in "
        "scripts/check-seat-names.py when the line is per-seat by design "
        "(per-seat credentials, [seat.X] sections, seat:X labels)."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
