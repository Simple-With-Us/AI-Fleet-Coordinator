"""Read-only baseline classifier for the deployed git-relay tree.

For every deployed Python file under the classified roots, decide which AFC
main commit (if any) its bytes match:

    MAIN        matches origin/main
    PINNED      matches exactly one older commit in the scanned history
    UNEXPLAINED matches no commit in the scanned history

Tree verdict:

    CLEAN        every file matches the same single commit
    MIXED        every file matches some commit, but not one shared commit
    UNEXPLAINED  at least one file matches no commit

An automated deploy must proceed only from CLEAN-behind-main, and must refuse
MIXED or UNEXPLAINED baselines: it never overwrites, merges or "reconciles"
content that review cannot account for.  This tool is read-only: no writes,
no service contact, no credential paths, and it prints hashes and commit ids
only, never file contents.

Exit codes: 0 CLEAN, 3 MIXED, 4 UNEXPLAINED, 2 usage/environment error.
"""

import json
import subprocess
import sys
from pathlib import Path

ROOTS = ("git-relay/git_relay",)
HISTORY = 400
NEAREST = 40


def _git(repo, *args, inp=None):
    out = subprocess.run(
        ["git", "-C", str(repo), *args],
        input=inp,
        capture_output=True,
        check=True,
    )
    return out.stdout


def _sha(data):
    import hashlib

    return hashlib.sha256(data).hexdigest()


def _main_commits(repo, cap):
    """Newest-first commits on origin/main (whole tree, not path-limited)."""
    log = _git(repo, "log", "--format=%H", f"-{cap}", "origin/main")
    return [c for c in log.decode().split() if c]


def _blob(repo, commit, path):
    try:
        return _git(repo, "show", f"{commit}:{path}")
    except subprocess.CalledProcessError:
        return None


def _diff_lines(old, new):
    a, b = old.decode(errors="replace").splitlines(), new.decode(errors="replace").splitlines()
    import difflib

    return sum(
        1
        for line in difflib.unified_diff(a, b, lineterm="")
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    )


MAX_MATCHES = 10


def classify_file(repo, deployed_file, path, commits, nearest=NEAREST):
    """One file's verdict plus every scanned main commit whose tree holds its bytes.

    The match list is newest-first and capped at MAX_MATCHES; a file stable
    longer than that may under-report older matches, which can only turn a
    CLEAN tree MIXED - a conservative refusal, never a false clean.
    """
    data = deployed_file.read_bytes()
    want = _sha(data)
    matches = []
    for c in commits:
        b = _blob(repo, c, path)
        if b is not None and _sha(b) == want:
            matches.append(c)
            if len(matches) >= MAX_MATCHES:
                break
    if matches:
        row = {"path": path, "class": "PINNED", "commits": matches}
        if matches[0] == commits[0]:
            row["class"] = "MAIN"
        return row
    best, best_n = None, None
    for c in commits[:nearest]:
        b = _blob(repo, c, path)
        if b is None:
            continue
        n = _diff_lines(b, data)
        if best_n is None or n < best_n:
            best, best_n = c, n
    row = {"path": path, "class": "UNEXPLAINED"}
    if best is not None:
        row["nearest_commit"] = best
        row["nearest_diff_lines"] = best_n
    return row


def classify_tree(repo, deployed, roots=ROOTS):
    repo, deployed = Path(repo), Path(deployed)
    commits = _main_commits(repo, HISTORY)
    rows = []
    for root in roots:
        base = deployed / Path(root).name
        for f in sorted(base.rglob("*.py")):
            rows.append(classify_file(repo, f, f"{root}/{f.relative_to(base)}", commits))
    unexplained = [r for r in rows if r["class"] == "UNEXPLAINED"]
    baseline = None
    if not unexplained and rows:
        # The tree is CLEAN only when one single commit's bytes explain every
        # file; the newest common match is that baseline.
        common = None
        for r in rows:
            matches = set(r.get("commits") or ())
            common = matches if common is None else common & matches
        if common:
            for r in rows:
                for c in r["commits"]:
                    if c in common:
                        baseline = c
                        break
                if baseline:
                    break
    verdict = "UNEXPLAINED" if unexplained else ("CLEAN" if baseline else "MIXED")
    return {
        "verdict": verdict,
        "files": len(rows),
        "main": len([r for r in rows if r["class"] == "MAIN"]),
        "pinned": len([r for r in rows if r["class"] == "PINNED"]),
        "unexplained": len(unexplained),
        "baseline_commit": baseline,
        "rows": rows,
    }


def main(argv):
    if len(argv) != 3:
        print("usage: baseline_inventory.py REPO DEPLOYED", file=sys.stderr)
        return 2
    try:
        report = classify_tree(argv[1], argv[2])
    except (subprocess.CalledProcessError, OSError) as exc:
        print(json.dumps({"verdict": "ERROR", "error": type(exc).__name__}))
        return 2
    out = dict(report)
    if report.get("baseline_commit"):
        out["baseline_commit"] = report["baseline_commit"][:12]
    out["rows"] = [
        {
            k: (
                [c[:12] for c in v]
                if k == "commits"
                else (v[:12] if k in ("commit", "nearest_commit") else v)
            )
            for k, v in r.items()
        }
        for r in report["rows"]
        if r["class"] != "MAIN"
    ]
    print(json.dumps(out, indent=1, sort_keys=True))
    return {"CLEAN": 0, "MIXED": 3, "UNEXPLAINED": 4}[report["verdict"]]


if __name__ == "__main__":
    sys.exit(main(sys.argv))
