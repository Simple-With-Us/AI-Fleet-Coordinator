#!/usr/bin/env python3
"""Archive fleet repositories into per-repo zips, resilient to a failed target.

Extracted from .github/workflows/backup-repos.yml so the loop is unit-testable
(AFC-682).  Previously one repo that failed to clone made the step exit before
the upload ran, discarding every archive that did succeed:  a partial failure
silently erased the rest of that day's offsite.

Behavior contract:
  * every repo is attempted;  one failure never skips the others;
  * archives that succeeded are kept on disk for the upload step;
  * BACKUP-SUMMARY.txt records the succeeded/failed lists and counts, and the
    artifact name gains a -PARTIAL suffix (via BACKUP_ARTIFACT_SUFFIX in
    $GITHUB_ENV) when any target failed;
  * the process still exits non-zero on any failure:  partial is never green;
  * the archive count guard stays:  zips on disk must equal the repo-list
    count minus the recorded failures.

Only public repositories are archived (AFC-1102).  The workflow runs in a public repository, so anyone
signed in to GitHub can download its artifacts:  private source must never be uploaded from there.  Each
repository is archived only after GitHub answers that its visibility is PUBLIC, and any other answer is a
failure.  The repositories in SKIPPED_REPOS are left out on purpose and listed with the reason.

The clone command defaults to `gh repo clone` (GH_TOKEN supplies auth, kept
out of argv).  Tests override it with BACKUP_REPOS_CLONE_CMD, a shell-like
template containing the literal placeholders {repo} and {dest}.
"""

import argparse
import fnmatch
import os
import shlex
import shutil
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

# Exclusions mirror the former inline `zip -x` list:  dependency/build noise
# and anything shaped like a secret never enters an offsite archive.
EXCLUDE_PATTERNS = [
    "*/node_modules/*",
    "*/.git/*",
    "*/dist/*",
    "*/build/*",
    ".env*",
    "*/.env*",
    "*.key",
    "*/*.key",
    "*.pem",
    "*/*.pem",
    "*.p12",
    "*/*.p12",
    "*.pfx",
    "*/*.pfx",
    "id_*",
    "*/id_*",
    "*credential*",
    "*/*credential*",
    "*service-account*",
    "*/*service-account*",
]

DEFAULT_CLONE_CMD = "gh repo clone Simple-With-Us/{repo} {dest}"
DEFAULT_VISIBILITY_CMD = "gh repo view Simple-With-Us/{repo} --json visibility --jq .visibility"
# Registry repositories that are never archived here.  Every other registry repository must answer PUBLIC.
SKIPPED_REPOS = {
    "Fleet-OPS": "private repository, and artifacts of this public repository are open to any signed-in user",
    "fleetlink-legacy": "the repository no longer exists on GitHub (AFC-440)",
}
SUMMARY_NAME = "BACKUP-SUMMARY.txt"


def is_excluded(relpath):
    """True when relpath (posix, relative to the clone root) is excluded.

    A leading `*/` also matches the clone root itself, so top-level
    node_modules/, .git/, dist/ and build/ are excluded, not only nested
    ones:  the archive must never carry VCS internals or dependency trees.
    """
    for pat in EXCLUDE_PATTERNS:
        if fnmatch.fnmatchcase(relpath, pat):
            return True
        if pat.startswith("*/") and fnmatch.fnmatchcase(relpath, pat[2:]):
            return True
    return False


def clone_cmd(repo, dest):
    template = os.environ.get("BACKUP_REPOS_CLONE_CMD", DEFAULT_CLONE_CMD)
    return [part.format(repo=repo, dest=str(dest)) for part in shlex.split(template)]


def is_public(repo, timeout):
    """True only when GitHub answers that the repository is public.  No answer is not public."""
    template = os.environ.get("BACKUP_REPOS_VISIBILITY_CMD", DEFAULT_VISIBILITY_CMD)
    command = [part.replace("{repo}", repo) for part in shlex.split(template)]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    except Exception:  # noqa: BLE001 - one bad item must not abort the batch
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "PUBLIC"


# Directories that never enter an archive:  pruned during traversal so full
# clones do not pay enumeration and sort for thousands of discarded objects.
PRUNE_DIRS = frozenset({"node_modules", ".git", "dist", "build"})


def zip_clone(clone_root, zip_path):
    """Zip clone_root into zip_path, applying EXCLUDE_PATTERNS."""
    count = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(clone_root):
            dirnames[:] = sorted(d for d in dirnames if d not in PRUNE_DIRS)
            for name in sorted(filenames):
                path = Path(dirpath) / name
                rel = path.relative_to(clone_root).as_posix()
                if is_excluded(rel):
                    continue
                zf.write(path, rel)
                count += 1
    return count


def append_env_file(path, text):
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(text)


def write_summary(outdir, date_str, succeeded, failed, zip_count, count_mismatch, skipped=()):
    partial = bool(failed) or count_mismatch
    status = "PARTIAL" if partial else "COMPLETE"
    lines = [
        f"Fleet repo backup {date_str}: {status}",
        f"generated: {datetime.now(UTC).isoformat(timespec='seconds')}",
        f"archives: {zip_count}",
        f"succeeded ({len(succeeded)}): {', '.join(succeeded) or '-'}",
        f"failed ({len(failed)}): {', '.join(failed) or '-'}",
        f"skipped on purpose ({len(skipped)}): {', '.join(skipped) or '-'}",
    ]
    lines += [f"  {name}: {SKIPPED_REPOS[name]}" for name in skipped]
    if failed:
        lines.append(
            "WARNING: this artifact set is incomplete; "
            "the failed repositories have no archive in this run."
        )
    if count_mismatch:
        lines.append(
            "WARNING: the on-disk archive count does not reconcile with the "
            "repo list; treat this set as incomplete."
        )
    (outdir / SUMMARY_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return status


def run_backup(repo_list_path, outdir, date_str):
    repos = [line.strip() for line in Path(repo_list_path).read_text().splitlines() if line.strip()]
    outdir.mkdir(parents=True, exist_ok=True)
    succeeded, failed, skipped = [], [], []
    timeout = int(os.environ.get("BACKUP_REPOS_CLONE_TIMEOUT", "300"))
    # One metadata call, not a full-history clone:  a hung one must not hold the batch for minutes.
    visibility_timeout = int(os.environ.get("BACKUP_REPOS_VISIBILITY_TIMEOUT", "30"))
    for repo in repos:
        print("=" * 40)
        # A repo name becomes a filesystem path and an rmtree target:  only
        # GitHub's own name charset may reach either, so a crafted entry can
        # never escape the output directory.
        if (
            not repo
            or repo in (".", "..")
            or not all(c.isascii() and (c.isalnum() or c in "_.-") for c in repo)
        ):
            print(f"::error::invalid repo name refused before filesystem use: {repo!r}")
            failed.append(repo)
            continue
        if repo in SKIPPED_REPOS:
            print(f"::notice::not archived: Simple-With-Us/{repo}: {SKIPPED_REPOS[repo]}")
            skipped.append(repo)
            continue
        if not is_public(repo, visibility_timeout):
            print(
                f"::error::refused to archive Simple-With-Us/{repo}: GitHub did not answer that it is public"
            )
            failed.append(repo)
            continue
        print(f"Cloning Simple-With-Us/{repo}")
        clone_dest = outdir / repo
        try:
            proc = subprocess.run(clone_cmd(repo, clone_dest), timeout=timeout)
        except subprocess.TimeoutExpired:
            print(f"::error::clone timed out after {timeout}s for Simple-With-Us/{repo}")
            failed.append(repo)
            continue
        except Exception as exc:  # one bad item must not abort the batch
            print(f"::error::clone dispatch failed for {repo}: {type(exc).__name__}: {exc}")
            failed.append(repo)
            continue
        if proc.returncode != 0:
            print(f"::error::could not clone Simple-With-Us/{repo}")
            failed.append(repo)
            continue
        try:
            zip_path = outdir / f"{repo}-backup-{date_str}.zip"
            zip_clone(clone_dest, zip_path)
            shutil.rmtree(clone_dest)
        except Exception as exc:  # one bad item must not abort the batch
            zip_path.unlink(missing_ok=True)  # never ship a partial archive
            print(f"::error::archive failed for {repo}: {type(exc).__name__}: {exc}")
            failed.append(repo)
            continue
        print(f"Archive created: {zip_path.name}")
        succeeded.append(repo)

    # The count guard runs BEFORE any labeling:  a mismatch can never read
    # as a complete offsite.
    zips = sorted(outdir.glob("*.zip"))
    expected = len(repos) - len(skipped)
    count_mismatch = len(zips) != expected - len(failed)
    if count_mismatch:
        print(
            f"::error::expected {expected - len(failed)} archives "
            f"({expected} repos, {len(failed)} failed), found {len(zips)}"
        )
    status = write_summary(outdir, date_str, succeeded, failed, len(zips), count_mismatch, skipped)
    suffix = "-PARTIAL" if status == "PARTIAL" else ""
    append_env_file(os.environ.get("GITHUB_ENV"), f"BACKUP_ARTIFACT_SUFFIX={suffix}\n")
    append_env_file(
        os.environ.get("GITHUB_STEP_SUMMARY"),
        f"## Fleet repo backup: {status}\n\n"
        f"- archives: {len(zips)}\n"
        f"- failed: {', '.join(failed) or 'none'}\n"
        f"- skipped on purpose: {', '.join(skipped) or 'none'}\n",
    )

    if count_mismatch:
        return 1
    if failed:
        print(f"::error::{len(failed)} repositories failed to clone: {', '.join(failed)}")
        return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-list", required=True, help="file with one repo name per line")
    parser.add_argument("--outdir", required=True, help="output directory")
    parser.add_argument("--date", required=True, help="YYYY-MM-DD stamp")
    args = parser.parse_args(argv)
    return run_backup(Path(args.repo_list), Path(args.outdir), args.date)


if __name__ == "__main__":
    sys.exit(main())
