"""Reviewed-main trigger source for the Relay reconciler.

This module fetches only the configured remote's main branch and binds a
candidate to GitHub review/check evidence.  It performs no systemd or host
mutation.  The default GitHub approval reader uses unauthenticated public API
reads for AFC; private repositories need a separately reviewed read-only
approval source.
"""

from __future__ import annotations

import json
import re
import subprocess
import urllib.request
from dataclasses import dataclass

from main_release_plan import Refused, inventory_digest

_HEX40 = re.compile(r"[0-9a-f]{40}")
DEFAULT_REQUIRED_CHECKS = ("test", "gitleaks", "Kody Code Review")


@dataclass(frozen=True)
class ApprovedMain:
    source_commit: str
    pull_request: int
    reviewed_head: str
    checks: tuple[str, ...]


class GitMainSource:
    """Fetch and validate the exact remote main commit with no caller ref."""

    def __init__(self, repo, *, remote="origin", branch="main", command=None, timeout=30):
        if branch != "main":
            raise Refused("approved-main-branch-required")
        self.repo = repo
        self.remote = remote
        self.branch = branch
        self.command = command or self._default_command
        self.timeout = timeout

    def _default_command(self, args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), *args],
            stderr=subprocess.STDOUT,
            text=True,
            timeout=self.timeout,
        )

    def _git(self, *args):
        try:
            return self.command(args)
        except subprocess.CalledProcessError as exc:
            raise Refused("approved-main-fetch-failed") from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Refused("approved-main-fetch-failed") from exc

    def fetch_head(self):
        self._git("fetch", self.remote, self.branch)
        commit = self._git("rev-parse", f"{self.remote}/{self.branch}").strip()
        if _HEX40.fullmatch(commit) is None:
            raise Refused("approved-main-commit-required")
        return commit

    def require_ancestor(self, baseline, candidate):
        if _HEX40.fullmatch(baseline or "") is None or _HEX40.fullmatch(candidate or "") is None:
            raise Refused("full-main-commits-required")
        try:
            self.command(("merge-base", "--is-ancestor", baseline, candidate))
        except subprocess.CalledProcessError as exc:
            raise Refused("baseline-not-on-main") from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Refused("approved-main-fetch-failed") from exc


class GitHubChecksApproval:
    """Require an exact merged PR and named exact-head checks for a main SHA."""

    def __init__(self, owner, repo, *, get_json=None, required_checks=DEFAULT_REQUIRED_CHECKS):
        self.owner = owner
        self.repo = repo
        self.get_json = get_json or self._get_json
        self.required_checks = tuple(required_checks)

    def _get_json(self, url):
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "ai-fleet-coordinator-relay-reconciler",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode())

    def _url(self, path):
        return f"https://api.github.com/repos/{self.owner}/{self.repo}{path}"

    def require_reviewed(self, commit):
        if _HEX40.fullmatch(commit or "") is None:
            raise Refused("approved-main-commit-required")
        pulls = self.get_json(self._url(f"/commits/{commit}/pulls"))
        merged = [
            pr
            for pr in pulls
            if pr.get("merged_at") and pr.get("merge_commit_sha") == commit
        ]
        if len(merged) != 1:
            raise Refused("approved-main-pull-request-required")
        pr = merged[0]
        head = (pr.get("head") or {}).get("sha")
        if _HEX40.fullmatch(head or "") is None:
            raise Refused("approved-main-head-required")
        main_commit = self.get_json(self._url(f"/commits/{commit}"))
        head_commit = self.get_json(self._url(f"/commits/{head}"))
        if (main_commit.get("tree") or {}).get("sha") != (head_commit.get("tree") or {}).get("sha"):
            raise Refused("reviewed-head-tree-mismatch")
        runs = self.get_json(self._url(f"/commits/{head}/check-runs?per_page=100")).get(
            "check_runs", []
        )
        latest = {}
        for run in runs:
            name = run.get("name")
            if name not in self.required_checks:
                continue
            if name not in latest or run.get("id", 0) > latest[name].get("id", 0):
                latest[name] = run
        missing = [name for name in self.required_checks if name not in latest]
        if missing:
            raise Refused("approved-main-checks-missing")
        if any(
            latest[name].get("status") != "completed"
            or latest[name].get("conclusion") != "success"
            for name in self.required_checks
        ):
            raise Refused("approved-main-checks-not-successful")
        return ApprovedMain(
            source_commit=commit,
            pull_request=pr["number"],
            reviewed_head=head,
            checks=self.required_checks,
        )


def reviewed_release_binding(approved, candidate_manifest):
    """Bind GitHub review evidence to the exact built inventory."""
    if not isinstance(approved, ApprovedMain) or approved.source_commit != candidate_manifest.get(
        "sourceCommit"
    ):
        raise Refused("reviewed-release-binding-required")
    return {
        "sourceCommit": approved.source_commit,
        "candidateInventorySha256": inventory_digest(candidate_manifest.get("files")),
        "pullRequest": approved.pull_request,
        "reviewedHead": approved.reviewed_head,
        "checks": approved.checks,
    }


def fetch_reviewed_main(source, approval, baseline_commit):
    """Fetch remote main, prove ancestry, then require GitHub review evidence."""
    candidate = source.fetch_head()
    source.require_ancestor(baseline_commit, candidate)
    return approval.require_reviewed(candidate)
