"""Inactive read, search and workflow verbs for a PR-backlog seat.

Not registered in server startup, policy action lists or the Worker. A broker that has
already authenticated a seat constructs it through ``for_action``. It never accepts a
caller token, URL, raw query string or arbitrary path: every argument is validated into
a fixed REST path. Each verb asks the existing minter for only the permissions it needs
and is refused when the seat's ceiling does not cover them. Text returned by GitHub is
untrusted data. No credential leaves this module.

Verbs (action names carry the wf_ prefix so they cannot collide with registered names):
  reads   wf_pr_list wf_pr_files wf_file_get wf_tree wf_branches wf_commits wf_code_search
          wf_runs wf_run_jobs wf_checks (needs checks:read, refused unless the ceiling carries it)
  writes  wf_update_branch (atomic expected_head_sha), wf_run_rerun, wf_run_cancel,
          wf_run_approve, wf_file_put and wf_files_put (non-default branch only, except an exact path in the seat's default_branch_paths for wf_file_put and wf_file_delete; the multi-file one is one commit through git-data, atomic on expected_head_sha), wf_merge_guarded
          (atomic expected_head_sha)
Check-run reads (wf_checks) need the checks permission, which is outside the shared
ceiling, so that verb is refused until a seat's ceiling carries checks:read; without it
run and job conclusions (actions:read) are the check source and non-Actions checks are
not covered. Job logs are zip redirects the client refuses to follow, so
only job and step conclusions are returned.
"""

import base64
import binascii
import bz2
import gzip
import hashlib
import io
import json
import lzma
import re
import threading
import time
import zipfile
import zlib
from datetime import UTC, datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

from .app_tokens import AppTokenError
from .github_client import MAX_DOWNLOAD_CHUNK, RangeNotSatisfiable, RelayGitHubError
from .patch_secretscan import provider_token_text
from .provider_scan import PROVIDER_PATTERN, provider_token_unallowed
from .reviewed_fixtures import unreviewed_file_secret
from .secret_scan import file_content_scan_enabled, find_secret, first_secret_start, scan_refusal
from .server import PreReadUnavailable, _perm_within_ceiling


class Refused(ValueError):
    """Fixed public refusal; never wraps upstream text."""


class ReportNameRefused(Refused):
    """A check name or status context outside the seat's own App report namespace.

    A marker only:  it carries no value.  The relay's request handler, which
    holds the authenticated seat, adds the one name that would be accepted (that
    seat's own App slug plus ``/report``).  The syntax probe that runs first has
    no seat, so the exception cannot build the name itself, and nothing the
    caller sent is ever part of the answer."""

    report_name_refusal = True


class CeilingDenied(Refused):
    """The seat's App ceiling does not cover the verb's permissions (a 403, not a bad request)."""


class GraphQLRefused(RelayGitHubError):
    """A GraphQL refusal with a fixed, classified reason.

    The provider's own message is never kept on it:  only a fixed code, chosen from
    the fixed set in this module, rides along so the caller can be told why.
    """

    def __init__(self, status, message, code=None, fixed_reason=None):
        super().__init__(status, message, code=code)
        self.fixed_reason = fixed_reason


# The typed GraphQL error codes a merge-queue mutation can be declined with
# (the same fixed values _fixed_graph derives from GitHub's error types).
QUEUE_GRAPHQL_CODES = frozenset({"graphql_forbidden", "graphql_not_found", "graphql_unprocessable"})


class QueueRefused(Refused):
    """A merge-queue refusal carrying GitHub's typed GraphQL error code.

    Only the fixed code rides along, never the provider's message.  The server
    copies a code from QUEUE_GRAPHQL_CODES into the refusal body as
    github_code, so the caller learns why GitHub declined the queue change,
    not only that it did.
    """

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code if code in QUEUE_GRAPHQL_CODES else None


class WriteOutcomeUnknown(RuntimeError):
    """A write was sent but its result cannot be verified."""


class Unknown(RuntimeError):
    """Own App credential unavailable."""


# Fixed refusal strings.  The hosted front maps each one to a reason;  none of
# them carries upstream prose.  A missing hold label is a definite pre-write
# refusal.  An issues-route 404 on a real pull request is retried through
# GraphQL, and only a confirmed miss becomes LABEL_NOT_APPLIED.
LABEL_NOT_FOUND = "additive label does not exist"
LABEL_TARGET_NOT_FOUND = "additive label target not found"
LABEL_NOT_APPLIED = "additive label was not applied"
AUTO_MERGE_NOT_ARMED = "auto-merge is not armed"
AUTO_MERGE_REFUSED = "auto-merge enable was refused"
AUTO_MERGE_OTHER_METHOD = "auto-merge is armed with a different method"
# GitHub's own reason for refusing the enable, classified into a fixed set so the
# caller can act on it.  The provider's prose never leaves this module:  only these
# fixed strings do, and the hosted front maps each of them to its own reason.
AUTO_MERGE_REFUSED_CHECKS = "auto-merge was refused: required checks are not passing"
AUTO_MERGE_REFUSED_MERGEABLE = "auto-merge was refused: the pull request is not mergeable"
AUTO_MERGE_REFUSED_REPO = "auto-merge was refused: the repository does not allow auto-merge"
AUTO_MERGE_REFUSED_BASE = "auto-merge was refused: the base branch does not allow auto-merge"
# OPS-1191: not GitHub's wording, but the relay's own reading of the pull request.  GitHub takes an
# enable on a pull request that can merge as it stands as having nothing left to wait for and
# refuses it.  The same provider wording also covers a draft or a closed pull request, so the
# state is read and the prose is not classified.
AUTO_MERGE_REFUSED_READY = "auto-merge was refused: the pull request can be merged now"
# OPS-1134: GitHub answers a merge blocked by unresolved review threads with a bare 405.  The relay
# reads the threads itself and answers this fixed string, never the provider's text.
MERGE_REFUSED_THREADS = "merge was refused and the pull request has unresolved review threads"

# The provider's own wording, matched only to classify it.  A message that matches
# no known reason keeps the generic refusal.
_AUTO_MERGE_REFUSAL_REASONS = (
    ("status checks are not passing", AUTO_MERGE_REFUSED_CHECKS),
    ("required status checks", AUTO_MERGE_REFUSED_CHECKS),
    ("is not mergeable", AUTO_MERGE_REFUSED_MERGEABLE),
    # The base-branch needles are anchored,  so a message that merely mentions a
    # base branch is not read as an auto-merge refusal about that branch.
    ("base branch does not allow", AUTO_MERGE_REFUSED_BASE),
    ("base branch is not allowed", AUTO_MERGE_REFUSED_BASE),
    # GitHub spells it both ways,  so both are classified.
    ("does not allow auto-merge", AUTO_MERGE_REFUSED_REPO),
    ("does not allow auto merge", AUTO_MERGE_REFUSED_REPO),
    ("auto-merge is not allowed", AUTO_MERGE_REFUSED_REPO),
    ("auto merge is not allowed", AUTO_MERGE_REFUSED_REPO),
)


_MERGE_QUEUE_STATES = ("AWAITING_CHECKS", "LOCKED", "MERGEABLE", "QUEUED", "UNMERGEABLE")


def _queue_entry_receipt(entry):
    """The cleaned merge-queue entry, or None when the shape is not one.

    Mirrors the field validation wf_merge_queue_entry applies, so an answer
    built from an entry carries the same fields that verb returns.
    """
    if not isinstance(entry, dict):
        return None
    if (
        not isinstance(entry.get("id"), str)
        or not entry["id"]
        or entry.get("state") not in _MERGE_QUEUE_STATES
        or isinstance(entry.get("position"), bool)
        or not isinstance(entry.get("position"), int)
        or entry["position"] < 1
        or type(entry.get("jump")) is not bool
        or not isinstance(entry.get("enqueuedAt"), str)
    ):
        return None
    return {k: entry[k] for k in ("id", "state", "position", "jump", "enqueuedAt")}


def _auto_merge_refusal(message):
    """The fixed reason for GitHub's refusal, classified from its own message.

    The provider's prose never leaves this module:  the message is matched here and
    only a fixed code is returned.  None means the message matched no known reason,
    and the generic refusal stands.
    """
    if not isinstance(message, str):
        return None
    lowered = message.casefold()
    for needle, reason in _AUTO_MERGE_REFUSAL_REASONS:
        if needle in lowered:
            return reason
    return None


_NODE_ID = re.compile(r"[A-Za-z0-9_/=+-]{1,200}")


_SHA = re.compile(r"[0-9a-f]{40}")
# The front receipt schema (historyActor in gr-workflow-v1.js) refuses logins matching its
# metadataCredential shapes;  find_secret has no sk- shapes, so the actor login is also
# checked against them here - one shared credential-shape policy in both layers, or the
# relay could emit an actor the front then rejects for the whole history page.
_ACTOR_CREDENTIAL_SHAPE = re.compile(
    r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}|\bsk_(?:live|test)_[A-Za-z0-9]{16,}"
)
_REF = re.compile(r"[A-Za-z0-9._/-]{1,200}")
_PATH = re.compile(r"[A-Za-z0-9._/+@~\[\]-]{1,1024}")
_REPO = re.compile(r"[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}")
MAX_FILE_RAW = 2 * 1024 * 1024
MAX_FILE_B64 = 4 * ((MAX_FILE_RAW + 2) // 3)
# A referenced blob is read back through the Git Data blob route, whose
# response bound is github_client.MAX_BLOB_BODY (4 MiB), not the generic
# 1 MiB body bound.  2 MiB raw is ~2.8 MB of base64 plus 60-column line
# wraps and JSON, which fits under that bound, and the cap matches the
# per-file raw ceiling (MAX_FILE_RAW).
MAX_REF_BLOB_RAW = 2 * 1024 * 1024
MAX_PAGE = 50

# Organization audit-log reads are narrowed to GitHub App installation
# lifecycle events only: the incident-facing question is who changed an
# installation's repository scope and when, never a general-purpose org
# audit feed.  Each allowlisted action is queried on its own bounded page.
_AUDIT_INSTALLATION_ACTIONS = (
    "integration_installation.created",
    "integration_installation.destroyed",
    "integration_installation.repositories_added",
    "integration_installation.repositories_removed",
)


def _installation_binding(item):
    """The exact installation an audit event binds to, or None when the
    provider supplies no binding.  Top-level and nested `data` fields must
    agree when both exist; an unverifiable or conflicting binding refuses the
    read rather than letting an event be attributed to the wrong installation.
    """
    candidates = []
    if "installation_id" in item:
        candidates.append(item["installation_id"])
    data = item.get("data")
    if isinstance(data, dict) and "installation_id" in data:
        candidates.append(data["installation_id"])
    if not candidates:
        return None
    if any(type(c) is not int or not 0 < c <= 9007199254740991 for c in candidates):
        raise RelayGitHubError(502, "audit event installation binding unverifiable")
    if len(set(candidates)) != 1:
        raise RelayGitHubError(502, "audit event installation binding conflicting")
    return candidates[0]


COMPARE_FILES_CAP = 300  # GitHub returns at most 300 files from the compare endpoint
# A ref create is weighed by the commits it introduces, so its workflow-touch proof reads
# every introduced commit's own file list.  That scan is bounded:  at most this many
# introduced commits are read one by one (the compare answer itself lists at most 250).
# A longer range is not proven commit by commit, and the complete two-tree proof decides.
INTRODUCED_COMMITS_CAP = 100
# Fixed public refusal for an unverifiable workflow-touch pre-read.  The hosted
# front maps exactly this fixed string to a caller-visible reason, so keep it
# byte-stable:  rewording it silently returns callers to a bare relay_refused.
TOO_LARGE_TO_VERIFY = "PR changes too large to verify for workflow files; no write attempted"
# The provider refuses a commit read whose diff it will not render with 409 Conflict.
COMMIT_DIFF_REFUSED = 409
MAX_PROJECT = 100
# wf_checks returns a check run's output title and summary cut to these many
# characters, with a flag on the row when a cut happened.
CHECK_TITLE_MAX = 255
CHECK_SUMMARY_MAX = 500
# The hosted front refuses a relay answer over 1 MiB, and the relay writes JSON
# with every non-ASCII character escaped (6 or 12 bytes each), so 500 rows of
# full-length text can pass it several times over.  wf_checks adds up each
# row's size as it is written and, once this many bytes are spent, returns
# the remaining rows without their title and summary (null, flag true).
CHECK_ANSWER_BUDGET = 900_000
CHECK_WITHHELD = "<withheld: credential-shaped text>"
_CHECK_INSTANT = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})",
    re.ASCII,
)
_CHECK_PROVIDER_SHAPES = re.compile(
    PROVIDER_PATTERN + "|xox[baprs]-[A-Za-z0-9-]{20,}|AKIA[0-9A-Z]{16}"
)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _check_text(value, limit):
    """(text, truncated, withheld) for one check-run output field.

    A value that is not a string is null.  The text is cut to limit characters
    first, and it is withheld only when a credential shape begins inside the
    part that would be returned:  a shape that begins there is withheld even
    if the cut breaks it, and one that begins after the cut is never returned,
    so it does not blank the clean text before it."""
    if not isinstance(value, str):
        return None, False, False
    starts = [first_secret_start(value)]
    provider = _CHECK_PROVIDER_SHAPES.search(value)
    starts.append(provider.start() if provider else None)
    if any(start is not None and start < limit for start in starts):
        return CHECK_WITHHELD, False, True
    return value[:limit], len(value) > limit, False


def _check_instant(value):
    """(text, instant) for a provider ISO 8601 timestamp, or (None, None).

    The text is returned exactly as the provider sent it;  the instant is what
    two timestamps are compared by, so an offset or a fraction cannot reorder
    them.  Anything that is not a string naming a real instant is null."""
    if not isinstance(value, str):
        return None, None
    m = _CHECK_INSTANT.fullmatch(value)
    if not m:
        return None, None
    zone = m.group(8)
    try:
        offset = timedelta(0)
        if zone != "Z":
            offset = timedelta(hours=int(zone[1:3]), minutes=int(zone[4:6]))
            if zone[0] == "-":
                offset = -offset
        instant = datetime(
            *(int(m.group(i)) for i in range(1, 7)),
            int((m.group(7) or "")[:6].ljust(6, "0")),
            tzinfo=timezone(offset),
        )
        return value, instant.astimezone(UTC)
    except (ValueError, OverflowError):
        return None, None


def _check_receipt_detail(run):
    started_at, started = _check_instant(run.get("started_at"))
    output = run.get("output")
    output = output if isinstance(output, dict) else {}
    title, title_cut, title_held = _check_text(output.get("title"), CHECK_TITLE_MAX)
    summary, summary_cut, summary_held = _check_text(output.get("summary"), CHECK_SUMMARY_MAX)
    return {
        "started_at": started_at,
        "completed_at": _check_instant(run.get("completed_at"))[0],
        "title": title,
        "title_truncated": title_cut,
        "summary": summary,
        "summary_truncated": summary_cut,
        "output_withheld": title_held or summary_held,
    }, started


MAX_WORKFLOW_TEXT = 40000
# Opt-in bounded larger-text class (covers the 83854-byte mirror document class
# and the ~1.1 MB BotFleet server file class); still UTF-8 validated and
# secret-scanned, refused not cropped.  The ceiling is MAX_FILE_RAW (2 MiB):
# a 2 MiB file's GitHub blob answer fits the blob route's 4 MiB body bound
# (github_client.MAX_BLOB_BODY), and the base64 allowance below carries the
# 60-column wrap headroom (raw // 30) the referenced-blob path also grants,
# so a file at the ceiling still passes its own receipt check.
MAX_WORKFLOW_TEXT_LARGE = 2 * 1024 * 1024
MAX_WORKFLOW_TEXT_LARGE_B64 = (
    4 * ((MAX_WORKFLOW_TEXT_LARGE + 2) // 3) + MAX_WORKFLOW_TEXT_LARGE // 30 + 8
)
MAX_FILES = 20
MAX_FILES_RAW = 4 * 1024 * 1024
MAX_FILES_B64 = 4 * ((MAX_FILES_RAW + 2) // 3) + 4 * MAX_FILES
MAX_BINARY_ASSET = 180 * 1024  # base64 must fit the Worker 256 KiB MCP body
MAX_BINARY_ASSET_B64 = 4 * ((MAX_BINARY_ASSET + 2) // 3)
MAX_ARCHIVE_EXPANDED = 8 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 500
_ASSET_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")

# action -> (permissions needed, writes)
SPECS = {
    "wf_git_blob_binary_get": ({"contents": "read"}, False),
    "wf_issue_events": ({"issues": "read"}, False),
    "wf_issue_timeline": ({"issues": "read"}, False),
    "wf_pr_commits_page": ({"pull_requests": "read"}, False),
    "wf_pr_review_get": ({"pull_requests": "read"}, False),
    "wf_release_latest": ({"contents": "read"}, False),
    "wf_release_by_tag": ({"contents": "read"}, False),
    "wf_commit_comment_create": ({"contents": "write"}, True),
    "wf_commit_comment_update": ({"contents": "write"}, True),
    "wf_commit_comment_delete": ({"contents": "write"}, True),
    "wf_repo_variables": ({"actions_variables": "read"}, False),
    "wf_repo_variable_get": ({"actions_variables": "read"}, False),
    "wf_repo_variable_create": ({"actions_variables": "write"}, True),
    "wf_repo_variable_update": ({"actions_variables": "write"}, True),
    "wf_repo_variable_delete": ({"actions_variables": "write"}, True),
    "wf_workflow_get": ({"actions": "read"}, False),
    "wf_artifact_get": ({"actions": "read"}, False),
    "wf_artifacts_page": ({"actions": "read"}, False),
    "wf_caches_page": ({"actions": "read"}, False),
    "wf_cache_usage": ({"actions": "read"}, False),
    "wf_run_attempt_get": ({"actions": "read"}, False),
    "wf_run_attempt_jobs": ({"actions": "read"}, False),
    "wf_run_pending_deployments": ({"actions": "read"}, False),
    "wf_job_get": ({"actions": "read"}, False),
    "wf_job_rerun": ({"actions": "write"}, True),
    "wf_run_rerun_all": ({"actions": "write"}, True),
    "wf_run_force_cancel": ({"actions": "write"}, True),
    "wf_run_logs_delete": ({"actions": "write"}, True),
    "wf_review_requests_add": ({"pull_requests": "write"}, True),
    "wf_review_requests_remove": ({"pull_requests": "write"}, True),
    "wf_review_requests_rerequest": ({"pull_requests": "write"}, True),
    "wf_commit_comments_page": ({"contents": "read"}, False),
    "wf_commit_comment_get": ({"contents": "read"}, False),
    "wf_pr_requested_reviewers": ({"pull_requests": "read"}, False),
    "wf_repo_tags": ({"contents": "read"}, False),
    "wf_repo_languages": ({"metadata": "read"}, False),
    "wf_git_tree_create": ({"contents": "write"}, True),
    "wf_git_commit_create": ({"contents": "write"}, True),
    "wf_pr_list_page": ({"pull_requests": "read"}, False),
    "wf_compare_commits_page": ({"contents": "read"}, False),
    "wf_pr_reviews_page": ({"pull_requests": "read"}, False),
    "wf_pr_comments_page": ({"pull_requests": "read"}, False),
    "wf_labels_add": ({"issues": "write"}, True),
    "wf_label_update": ({"issues": "write"}, True),
    "wf_issue_dependency_add": ({"issues": "write"}, True),
    "wf_issue_dependency_remove": ({"issues": "write"}, True),
    "wf_check_runs_page": ({"checks": "read"}, False),
    "wf_check_run_get": ({"checks": "read"}, False),
    "wf_file_history": ({"contents": "read"}, False),
    "wf_runs_page": ({"actions": "read"}, False),
    "wf_workflows_page": ({"actions": "read"}, False),
    "wf_pr_files_page": ({"pull_requests": "read"}, False),
    "wf_issue_parent": ({"issues": "read"}, False),
    "wf_issue_subissues": ({"issues": "read"}, False),
    "wf_issue_blocked_by": ({"issues": "read"}, False),
    "wf_issue_blocking": ({"issues": "read"}, False),
    "wf_merge_queue_entry": ({"pull_requests": "read"}, False),
    # Merge queue mutations need the merge_queues permission on the minted
    # token:  GitHub treats merge queues as their own App permission, and a
    # token carrying only pull_requests/contents is FORBIDDEN by
    # enqueuePullRequest/dequeuePullRequest (the seat ceiling must also
    # grant merge_queues or for_action refuses before any call).
    "wf_merge_queue_enqueue": (
        {"pull_requests": "write", "contents": "write", "merge_queues": "write"},
        True,
    ),
    "wf_merge_queue_dequeue": (
        {"pull_requests": "write", "contents": "write", "merge_queues": "write"},
        True,
    ),
    "wf_git_blob_get": ({"contents": "read"}, False),
    "wf_git_blob_create": ({"contents": "write"}, True),
    "wf_pr_create": ({"pull_requests": "write"}, True),
    "wf_pr_edit": ({"pull_requests": "write"}, True),
    "wf_pr_close": ({"pull_requests": "write"}, True),
    "wf_git_commit_get": ({"contents": "read"}, False),
    "wf_git_tree_get": ({"contents": "read"}, False),
    "wf_commit_statuses": ({"statuses": "read"}, False),
    "wf_commit_status_create": ({"statuses": "write"}, True),
    "wf_file_rename": ({"contents": "write"}, True),
    "wf_review_thread_resolve": ({"pull_requests": "write", "contents": "write"}, True),
    "wf_review_thread_unresolve": ({"pull_requests": "write", "contents": "write"}, True),
    "wf_review_update": ({"pull_requests": "write"}, True),
    "wf_review_dismiss": ({"pull_requests": "write"}, True),
    "wf_review_pending_delete": ({"pull_requests": "write"}, True),
    "wf_review_comment_reply": ({"pull_requests": "write"}, True),
    "wf_check_create": ({"checks": "write"}, True),
    "wf_check_update": ({"checks": "write"}, True),
    "wf_deployments": ({"deployments": "read"}, False),
    "wf_deployment_get": ({"deployments": "read"}, False),
    "wf_deployment_statuses": ({"deployments": "read"}, False),
    "wf_deployment_create": ({"deployments": "write"}, True),
    "wf_deployment_status_create": ({"deployments": "write"}, True),
    "wf_deployment_delete": ({"deployments": "write"}, True),
    "wf_milestones": ({"issues": "read"}, False),
    "wf_milestone_get": ({"issues": "read"}, False),
    "wf_milestone_create": ({"issues": "write"}, True),
    "wf_milestone_update": ({"issues": "write"}, True),
    "wf_milestone_delete": ({"issues": "write"}, True),
    "wf_labels_set": ({"issues": "write"}, True),
    "wf_reviewers_request": ({"pull_requests": "write"}, True),
    "wf_reviewers_remove": ({"pull_requests": "write"}, True),
    "wf_release_notes_preview": ({"contents": "write"}, True),
    "wf_release_create": ({"contents": "write"}, True),
    "wf_release_update": ({"contents": "write"}, True),
    "wf_environments": ({"actions": "read"}, False),
    "wf_environment_get": ({"actions": "read"}, False),
    "wf_file_delete": ({"contents": "write"}, True),
    "wf_issue_list": ({"issues": "read"}, False),
    "wf_issue_get": ({"issues": "read"}, False),
    "wf_issue_create": ({"issues": "write"}, True),
    "wf_issue_milestone_set": ({"issues": "write"}, True),
    "wf_issue_update": ({"issues": "write"}, True),
    "wf_issue_comment": ({"issues": "write"}, True),
    "wf_issue_state_set": ({"issues": "write"}, True),
    "wf_issue_comment_update": ({"issues": "write"}, True),
    "wf_issue_comment_delete": ({"issues": "write"}, True),
    "wf_review_comment_update": ({"pull_requests": "write"}, True),
    "wf_review_comment_delete": ({"pull_requests": "write"}, True),
    "wf_release_list": ({"contents": "read"}, False),
    "wf_release_get": ({"contents": "read"}, False),
    "wf_release_delete": ({"contents": "write"}, True),
    "wf_branch_update": ({"contents": "write"}, True),
    "wf_branch_delete": ({"contents": "write"}, True),
    "wf_tag_create": ({"contents": "write"}, True),
    "wf_tag_get": ({"contents": "read"}, False),
    "wf_tag_delete": ({"contents": "write"}, True),
    "wf_pr_draft": ({"pull_requests": "write", "contents": "write"}, True),
    "wf_pr_ready": ({"pull_requests": "write", "contents": "write"}, True),
    "wf_pr_reopen": ({"pull_requests": "write"}, True),
    "wf_automerge_enable": ({"pull_requests": "write", "contents": "write"}, True),
    "wf_automerge_disable": ({"pull_requests": "write", "contents": "write"}, True),
    "wf_review_thread_comments": ({"pull_requests": "read"}, False),
    "wf_review_threads": ({"pull_requests": "read"}, False),
    "wf_assignees_add": ({"issues": "write"}, True),
    "wf_assignees_remove": ({"issues": "write"}, True),
    "wf_issue_lock": ({"issues": "write"}, True),
    "wf_issue_unlock": ({"issues": "write"}, True),
    "wf_label_create": ({"issues": "write"}, True),
    "wf_label_delete": ({"issues": "write"}, True),
    "wf_pr_get": ({"pull_requests": "read"}, False),
    "wf_pr_reviews": ({"pull_requests": "read"}, False),
    "wf_pr_comments": ({"pull_requests": "read"}, False),
    "wf_issue_comments": ({"issues": "read"}, False),
    "wf_commit_get": ({"contents": "read"}, False),
    "wf_compare": ({"contents": "read"}, False),
    "wf_branch_get": ({"contents": "read"}, False),
    "wf_repo_get": ({"metadata": "read"}, False),
    "wf_installation_metadata": ({"metadata": "read"}, False),
    "wf_installation_repository_selection": ({"metadata": "read"}, False),
    "wf_repo_hooks": ({"repository_hooks": "read"}, False),
    "wf_collaborator_permission": ({"metadata": "read"}, False),
    "wf_repo_collaborators": ({"metadata": "read"}, False),
    "wf_repo_teams": ({"administration": "read"}, False),
    "wf_deploy_keys": ({"administration": "read"}, False),
    "wf_org_installations": ({"organization_administration": "read"}, False),
    "wf_org_installation_audit": ({"organization_administration": "read"}, False),
    "wf_repo_list": ({"metadata": "read"}, False),
    "wf_pr_search": ({"pull_requests": "read"}, False),
    # Rulesets that apply to a branch, and the repository's ruleset list:  both are
    # GitHub metadata reads.  The full ruleset reads, the ruleset enforcement sets,
    # the classic branch protection read and the fenced force update live in
    # protection_verbs.py (administration / organization_administration).
    "wf_branch_rules": ({"metadata": "read"}, False),
    "wf_rulesets": ({"metadata": "read"}, False),
    "wf_labels": ({"issues": "read"}, False),
    "wf_workflows": ({"actions": "read"}, False),
    "wf_run_get": ({"actions": "read"}, False),
    "wf_run_artifacts": ({"actions": "read"}, False),
    "wf_workflow_enable": ({"actions": "write"}, True),
    "wf_workflow_disable": ({"actions": "write"}, True),
    "wf_run_delete": ({"actions": "write"}, True),
    "wf_artifact_delete": ({"actions": "write"}, True),
    "wf_release_assets": ({"contents": "read"}, False),
    "wf_release_asset_get": ({"contents": "read"}, False),
    "wf_release_asset_upload": ({"contents": "write"}, True),
    "wf_release_asset_download": ({"contents": "read"}, False),
    "wf_release_asset_upload_binary": ({"contents": "write"}, True),
    "wf_release_asset_update": ({"contents": "write"}, True),
    "wf_release_asset_delete": ({"contents": "write"}, True),
    "wf_job_log": ({"actions": "read"}, False),
    "wf_run_logs": ({"actions": "read"}, False),
    "wf_artifact_download": ({"actions": "read"}, False),
    "wf_review_submit": ({"pull_requests": "write"}, True),
    "wf_review_inline": ({"pull_requests": "write"}, True),
    "wf_branch_create": ({"contents": "write"}, True),
    "wf_pr_list": ({"pull_requests": "read"}, False),
    "wf_pr_files": ({"pull_requests": "read"}, False),
    "wf_file_get": ({"contents": "read"}, False),
    "wf_tree": ({"contents": "read"}, False),
    "wf_branches": ({"contents": "read"}, False),
    "wf_commits": ({"contents": "read"}, False),
    "wf_code_search": ({"contents": "read"}, False),
    "wf_runs": ({"actions": "read"}, False),
    "wf_run_jobs": ({"actions": "read"}, False),
    # Needs checks:read, outside today's shared ceiling: refused at for_action until a
    # seat's ceiling explicitly carries it. Never widened here.
    "wf_checks": ({"checks": "read"}, False),
    "wf_update_branch": ({"pull_requests": "write", "contents": "write"}, True),
    "wf_run_rerun": ({"actions": "write"}, True),
    "wf_run_cancel": ({"actions": "write"}, True),
    "wf_run_approve": ({"actions": "write"}, True),
    "wf_file_put": ({"contents": "write"}, True),
    "wf_files_put": ({"contents": "write"}, True),
    "wf_file_patch": ({"contents": "write"}, True),
    "wf_merge_guarded": ({"contents": "write", "pull_requests": "write"}, True),
}
from .actions_policies_verbs import ACTIONS_POLICIES_SPECS, ActionsPoliciesVerbsMixin
from .actions_settings_verbs import ACTIONS_SETTINGS_SPECS, ActionsSettingsVerbsMixin
from .hook_verbs import HOOK_SPECS, HookVerbsMixin
from .protection_verbs import PROTECTION_SPECS, ProtectionVerbsMixin
from .repo_admin_verbs import REPO_ADMIN_SPECS, RepoAdminVerbsMixin
from .secret_verbs import SECRET_SPECS, SecretVerbsMixin

SPECS.update(SECRET_SPECS)
SPECS.update(HOOK_SPECS)
SPECS.update(REPO_ADMIN_SPECS)
SPECS.update(PROTECTION_SPECS)
SPECS.update(ACTIONS_SETTINGS_SPECS)
SPECS.update(ACTIONS_POLICIES_SPECS)
ACTIONS = tuple(SPECS)


def _int(args, key, low=1, high=10**12):
    value = args.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Refused(f"invalid {key}")
    return value


def _sha(args, key):
    value = args.get(key)
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise Refused(f"invalid {key}")
    return value


def _ref(args, key, required=True):
    value = args.get(key)
    if value is None and not required:
        return None
    if (
        not isinstance(value, str)
        or not _REF.fullmatch(value)
        or ".." in value
        or value.startswith(("/", "-"))
        or value.endswith(("/", ".lock"))
        # git check-ref-format: no empty, dot-leading or dot-ending segment, no ".lock"
        # segment end.  GitHub drops "." segments from a URL path, so "./main" would
        # otherwise reach the default branch past a literal-name compare.
        or any(
            not part or part.startswith(".") or part.endswith((".", ".lock"))
            for part in value.split("/")
        )
    ):
        raise Refused(f"invalid {key}")
    return value


def _branch_key(name):
    """Comparison form of a branch name: no empty or "." segments, no refs/heads/ or heads/ prefix, case-folded."""
    if not isinstance(name, str):
        return None
    key = "/".join(part for part in name.split("/") if part not in ("", "."))
    changed = True
    while changed:
        changed = False
        for prefix in ("refs/heads/", "heads/"):
            if key.casefold().startswith(prefix):
                key = key[len(prefix) :]
                changed = True
    return key.casefold()


def _is_default_branch(name, default):
    """True when name is, or cannot be shown not to be, the repository's default branch.

    Fails closed: a missing or non-string name or default counts as the default branch.
    Compares the normalised, case-folded forms, so "Main", "refs/heads/main" and any
    dot-segment spelling all match "main".
    """
    if not isinstance(default, str) or not default:
        return True
    key = _branch_key(name)
    if not key:
        return True
    return key == _branch_key(default)


def _provider_ref_branch(data, key="ref"):
    """The branch a provider ref answer names (refs/heads/<name>), or None when it is not one."""
    value = data.get(key) if isinstance(data, dict) else None
    if not isinstance(value, str) or not value.startswith("refs/heads/") or len(value) == 11:
        return None
    return value[11:]


def _path(args, key="path"):
    value = args.get(key)
    if (
        not isinstance(value, str)
        or not value
        or not _PATH.fullmatch(value)
        or value.startswith("/")
        or any(part in ("", ".", "..") for part in value.split("/"))
    ):
        raise Refused(f"invalid {key}")
    return value


# Forced onto a default-branch contents commit so the history shows why it landed there.
_DEFAULT_BRANCH_PREFIX = "default-branch-path: "
DEFAULT_BRANCH_SHA_MISMATCH = "default-branch blob sha does not match"


def _prefixed_default_message(message, *, encoded=False):
    prefixed = _DEFAULT_BRANCH_PREFIX + message
    size = len(prefixed.encode("utf-8")) if encoded else len(prefixed)
    if size > 500 or "\x00" in prefixed or find_secret(prefixed):
        raise Refused("invalid message")
    return prefixed


_CODE_SEARCH_QUALIFIERS = ("path", "filename", "extension", "language")


def _symlink_target_ok(target):
    """A symlink target the relay carries: relative, inside the repository, plain text."""
    if not isinstance(target, str) or not 1 <= len(target.encode("utf-8", "replace")) <= 1024:
        return False
    if target.startswith("/") or "\x00" in target or "\n" in target or "\\" in target:
        return False
    return all(part not in ("", "..") for part in target.split("/"))


def _workflow_path(path):
    """A relay write targeting the workflows dir itself, its parent, or anything under it."""
    return path == ".github" or path == ".github/workflows" or path.startswith(".github/workflows/")


def workflow_write_paths(action, args):
    """Identify real workflow-file edits, never treat parent dirs as writable files."""
    if not isinstance(args, dict):
        raise Refused("invalid workflow arguments")
    if action in ("wf_file_put", "wf_file_delete", "wf_file_patch"):
        paths = [args.get("path")]
    elif action == "wf_file_rename":
        paths = [args.get("source_path"), args.get("destination_path")]
    elif action in ("wf_files_put", "wf_git_tree_create"):
        files = args.get("files")
        if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
            raise Refused("invalid files")
        paths = [f.get("path") for f in files if isinstance(f, dict)]
    else:
        return []
    return [p for p in paths if isinstance(p, str) and p.startswith(".github/workflows/")]


def _enum(args, key, allowed, default=None):
    value = args.get(key, default)
    if value not in allowed:
        raise Refused(f"invalid {key}")
    return value


def _page(args):
    return _int(args, "per_page", 1, MAX_PAGE) if "per_page" in args else 30


def _obj(data):
    if not isinstance(data, dict):
        raise RelayGitHubError(502, "unexpected upstream shape")
    return data


# A job's own state, as the Actions job record names it (AFC-1014).  GitHub serves only the sealed
# pages of a job log until the job completes, so a job-log page that reaches the end of the bytes
# on offer carries this state, and `complete` is true only for a completed job.  The values are
# tokens and not a list: a status GitHub adds later is passed through, never a failed log read.
_JOB_STATE_RE = re.compile(r"[A-Za-z0-9_-]{1,40}")


def _is_job_state(value):
    return isinstance(value, str) and _JOB_STATE_RE.fullmatch(value) is not None


def _sub(data, key):
    """A nested upstream object; any other shape is an upstream error, never a definitely-unsent refusal."""
    if not isinstance(data, dict):
        raise RelayGitHubError(502, "unexpected upstream shape")
    value = data.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise RelayGitHubError(502, "unexpected upstream shape")
    return value


def _arr(data):
    if not isinstance(data, list):
        raise RelayGitHubError(502, "unexpected upstream shape")
    return data


def _dicts(value):
    """Entries of an upstream list; a non-list or a non-object entry is an upstream error."""
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise RelayGitHubError(502, "unexpected upstream shape")
    return value


def _only(args, allowed):
    extra = set(args) - set(allowed)
    if extra:
        raise Refused("unexpected argument")


def _new_budget():
    """Expansion and member budget shared by one whole scan, every nesting level."""
    return {"bytes": MAX_ARCHIVE_EXPANDED, "members": MAX_ARCHIVE_MEMBERS}


def _bounded_read(stream, budget):
    chunks = []
    while True:
        block = stream.read(65536)
        if not block:
            return b"".join(chunks)
        budget["bytes"] -= len(block)
        if budget["bytes"] < 0:
            raise Refused("asset archive expands past the scan bound")
        chunks.append(block)


def _scan_bytes(blob):
    text = blob.decode("latin-1")
    if find_secret(text) or find_secret(blob.decode("utf-8", "ignore")):
        raise Refused("invalid asset content")
    # UTF-16 text hides ASCII credential shapes from a byte scan.
    for enc in ("utf-16-le", "utf-16-be"):
        if find_secret(blob.decode(enc, "ignore")):
            raise Refused("invalid asset content")


def _scan_asset_bytes(content, depth=0, budget=None):
    """Refuse content that carries a credential shape, including inside common archives.

    Opaque or encrypted containers the scanner cannot open are refused rather than
    waved through.  Encodings inside an unrecognized binary format (for example a
    credential base64-encoded within a file) are not detected; this is a shape scan,
    not a guarantee.
    """
    if not file_content_scan_enabled():
        return
    if depth > 1:
        raise Refused("asset archive nesting is not supported")
    if budget is None:
        budget = _new_budget()
    _scan_bytes(content)
    head = content[:8]
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        try:
            archive = zipfile.ZipFile(io.BytesIO(content))
            infos = archive.infolist()
            budget["members"] -= len(infos)
            if budget["members"] < 0 or sum(i.file_size for i in infos) > budget["bytes"]:
                raise Refused("asset archive expands past the scan bound")
            for info in infos:
                if info.flag_bits & 0x1:
                    raise Refused("encrypted asset archives are not supported")
                _scan_bytes(info.filename.encode("utf-8", "replace"))
                if info.is_dir():
                    continue
                with archive.open(info) as member:
                    inner = _bounded_read(member, budget)
                _scan_asset_bytes(inner, depth + 1, budget)
        except (
            zipfile.BadZipFile,
            NotImplementedError,
            RuntimeError,
            EOFError,
            OSError,
            zlib.error,
            lzma.LZMAError,
            ValueError,
        ) as exc:
            if isinstance(exc, Refused):
                raise
            raise Refused("asset archive could not be scanned") from None
    elif head.startswith(b"\x1f\x8b"):
        try:
            inner = _bounded_read(gzip.GzipFile(fileobj=io.BytesIO(content)), budget)
        except (OSError, EOFError, zlib.error, ValueError):
            raise Refused("asset archive could not be scanned") from None
        _scan_asset_bytes(inner, depth + 1, budget)
    elif head.startswith(b"BZh"):
        try:
            inner = _bounded_read(bz2.BZ2File(io.BytesIO(content)), budget)
        except (OSError, EOFError, ValueError, zlib.error):
            raise Refused("asset archive could not be scanned") from None
        _scan_asset_bytes(inner, depth + 1, budget)
    elif head.startswith(b"\xfd7zXZ\x00"):
        try:
            inner = _bounded_read(lzma.LZMAFile(io.BytesIO(content)), budget)
        except (lzma.LZMAError, OSError, EOFError, ValueError, zlib.error):
            raise Refused("asset archive could not be scanned") from None
        _scan_asset_bytes(inner, depth + 1, budget)
    elif head.startswith(
        (b"\x28\xb5\x2f\xfd", b"7z\xbc\xaf\x27\x1c", b"Rar!", b"\x5d\x00\x00")
    ) or head[:2] in (b"\x1f\x9d", b"\x1f\xa0"):
        raise Refused("unscannable compressed asset format")


_NEW_READS = frozenset(
    {
        "wf_pr_get",
        "wf_pr_reviews",
        "wf_pr_comments",
        "wf_issue_comments",
        "wf_commit_get",
        "wf_compare",
        "wf_branch_get",
        "wf_repo_get",
        "wf_labels",
        "wf_workflows",
        "wf_run_get",
        "wf_run_artifacts",
        "wf_repo_hooks",
        "wf_collaborator_permission",
        "wf_repo_collaborators",
        "wf_repo_teams",
        "wf_deploy_keys",
        "wf_org_installations",
        "wf_org_installation_audit",
        "wf_repo_list",
        "wf_pr_search",
        "wf_branch_rules",
        "wf_rulesets",
    }
)


# The bound for one raw-JSON read answer.  It matches the hosted front's own response bound
# (scripts/simple-tools-mcp/src/gr-workflow-v1.js validWfV1Response:  depth 12, 50,000 nodes,
# 1,000 keys, 1 MiB), with headroom under the front's 1 MiB stream cap.  The old bound (500 nodes,
# depth 6, 64 KiB) refused ordinary GitHub objects:  14 reviews, one large pull request or any compare
# with a handful of commits, and the front showed that refusal as "git-relay answered in a way this
# server could not read".
READ_MAX_DEPTH = 12
READ_MAX_NODES = 50_000
READ_MAX_KEYS = 1_000
READ_MAX_BYTES = 900_000
READ_TOO_LARGE = "workflow read result too large"


class ReadTooLarge(Refused):
    """A well-formed read answer over the size bound:  definite, and retrying will not help."""

    def __init__(self):
        super().__init__(READ_TOO_LARGE)


def _read_size(result) -> int:
    return len(json.dumps(result, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _bound_read_json(result, max_bytes=READ_MAX_BYTES):
    """Bound untrusted JSON:  structure first (a wrong shape is unverifiable), then size.

    ``max_bytes`` is the bound on the serialized answer;  None leaves only the structural bound
    (for a raw GitHub page the relay projects down before answering, already capped by the
    client's response bound).
    """

    def bad():
        raise RelayGitHubError(502, "workflow read receipt unverifiable")

    stack = [(result, 0)]
    nodes = 0
    while stack:
        value, depth = stack.pop()
        nodes += 1
        if nodes > READ_MAX_NODES:
            raise ReadTooLarge()
        if depth > READ_MAX_DEPTH:
            bad()
        if isinstance(value, dict):
            if len(value) > READ_MAX_KEYS or not all(isinstance(k, str) for k in value):
                bad()
            stack.extend((v, depth + 1) for v in value.values())
        elif isinstance(value, list):
            if len(value) > READ_MAX_KEYS:
                bad()
            stack.extend((v, depth + 1) for v in value)
        elif value is not None and type(value) not in (bool, int, float, str):
            bad()
        elif type(value) is float and (value != value or value in (float("inf"), float("-inf"))):
            bad()  # NaN or Infinity is not JSON the front can parse
    if max_bytes is not None and _read_size(result) > max_bytes:
        raise ReadTooLarge()


def _fit_comparison(comparison):
    """A compare answer bounded to READ_MAX_BYTES, saying what it left out.

    Far-diverged branches (Congress.Trade, Socratic-Trade) can return up to 250 full commit
    objects and, on comparison page one only, up to 300 files with patches.  The counts and status
    are kept; first the file list goes (``files_omitted``), then trailing commits
    (``commits_truncated``), so the caller still gets ahead_by, behind_by, status and commits that
    fit.  The complete commit list is paged by gr_wf_compare_commits_page; GitHub does not repeat
    the changed-file list on later pages.
    """
    if not isinstance(comparison, dict) or _read_size({"comparison": comparison}) <= READ_MAX_BYTES:
        return comparison
    fitted = dict(comparison)
    if "files" in fitted:
        fitted.pop("files")
        fitted["files_omitted"] = True
    commits = fitted.get("commits")
    if isinstance(commits, list):
        # Serialize the envelope once and each commit once, not the whole answer per step:
        # k commits cost the empty-list envelope (with the truncation flag), their own bytes
        # and k-1 commas.
        base = _read_size({"comparison": {**fitted, "commits": [], "commits_truncated": True}})
        keep = total = 0
        for item in commits:
            extra = _read_size(item) + (1 if keep else 0)
            if base + total + extra > READ_MAX_BYTES:
                break
            total += extra
            keep += 1
        if keep < len(commits):
            fitted["commits"] = commits[:keep]
            fitted["commits_truncated"] = True
    return fitted


def _validate_read(action, result):
    """Bound untrusted JSON and verify each newly exposed endpoint's core shape."""

    def bad():
        raise RelayGitHubError(502, "workflow read receipt unverifiable")

    _bound_read_json(result)

    def fields(value, shape):
        if not isinstance(value, dict):
            bad()
        for k, check in shape.items():
            if k not in value or not check(value[k]):
                bad()
        return True

    positive = lambda v: type(v) is int and v > 0
    nonnegative = lambda v: type(v) is int and v >= 0
    text = lambda v: isinstance(v, str)
    sha = lambda v: isinstance(v, str) and bool(_SHA.fullmatch(v))
    boolean = lambda v: type(v) is bool
    seq = lambda v, check, limit=50: (
        isinstance(v, list) and len(v) <= limit and all(check(x) for x in v)
    )
    commit = lambda v: fields(
        v,
        {
            "sha": sha,
            "commit": lambda x: fields(x, {"message": text}),
            "parents": lambda x: seq(x, lambda y: fields(y, {"sha": sha}), 100),
        },
    )
    # GitHub's own comment limit is 65,536 characters;  a long Kody summary is a real comment.
    comment = lambda v: fields(v, {"id": positive, "body": lambda x: text(x) and len(x) <= 65536})
    schemas = {
        "wf_pr_get": {
            "pull": lambda v: fields(
                v,
                {
                    "id": positive,
                    "number": positive,
                    "state": lambda x: x in ("open", "closed"),
                    "head": lambda x: fields(x, {"sha": sha}),
                    "base": lambda x: fields(x, {"sha": sha}),
                },
            )
        },
        "wf_pr_reviews": {
            "reviews": lambda v: seq(
                v,
                lambda x: fields(x, {"id": positive, "state": text, "commit_id": sha}),
            ),
            "complete": boolean,
        },
        "wf_pr_comments": {"comments": lambda v: seq(v, comment), "complete": boolean},
        "wf_collaborator_permission": {
            "user": lambda v: fields(
                v,
                {
                    "id": positive,
                    "login": text,
                    "type": lambda x: x in ("User", "Bot", "Organization"),
                },
            ),
            "permission": lambda x: x in ("admin", "write", "read", "none"),
            "role_name": text,
        },
        "wf_repo_collaborators": {
            "collaborators": lambda v: seq(
                v,
                lambda x: fields(
                    x,
                    {
                        "id": positive,
                        "login": text,
                        "type": lambda x: x in ("User", "Bot", "Organization"),
                        "role_name": text,
                        "permissions": lambda v: fields(
                            v, {k: boolean for k in ("pull", "triage", "push", "maintain", "admin")}
                        ),
                    },
                ),
                50,
            ),
            "page": positive,
            "has_more": boolean,
            "affiliation": lambda x: x in ("all", "direct", "outside"),
            "permission": lambda x: (
                x is None or x in ("pull", "triage", "moderate", "push", "maintain", "admin")
            ),
        },
        "wf_repo_teams": {
            "teams": lambda v: seq(
                v,
                lambda x: fields(
                    x,
                    {
                        "id": positive,
                        "slug": text,
                        "name": text,
                        "permission": lambda x: (
                            x in ("pull", "triage", "push", "maintain", "admin")
                        ),
                        "privacy": lambda x: x is None or x in ("closed", "secret"),
                    },
                ),
                50,
            ),
            "page": positive,
            "has_more": boolean,
        },
        "wf_repo_hooks": {
            "hooks": lambda v: seq(
                v,
                lambda x: fields(
                    x,
                    {
                        "id": positive,
                        "name": text,
                        "active": boolean,
                        "events": lambda e: seq(e, text),
                        "url": text,
                        "url_withheld": boolean,
                    },
                ),
            ),
            "page": positive,
            "has_more": boolean,
        },
        "wf_deploy_keys": {
            "deploy_keys": lambda v: seq(
                v,
                lambda x: fields(
                    x,
                    {
                        "id": positive,
                        "title": text,
                        "verified": boolean,
                        "read_only": boolean,
                        "key": text,
                    },
                ),
            ),
            "page": positive,
            "has_more": boolean,
        },
        "wf_org_installations": {
            "installations": lambda v: seq(
                v,
                lambda x: fields(x, {"id": positive, "app_slug": text, "account": text}),
            ),
            "total_count": nonnegative,
        },
        "wf_org_installation_audit": {
            "events": lambda v: seq(
                v,
                lambda x: (
                    fields(x, {"action": text, "actor": text, "created_at": positive})
                    and ("installation_id" not in x or positive(x["installation_id"]))
                ),
                200,
            ),
            "complete": boolean,
        },
        "wf_repo_list": {
            "repositories": lambda v: seq(
                v,
                lambda x: fields(
                    x,
                    {
                        "id": positive,
                        "full_name": text,
                        "private": boolean,
                        "default_branch": text,
                    },
                ),
            ),
            "total_count": nonnegative,
            "page": positive,
            "has_more": boolean,
        },
        "wf_pr_search": {
            "pull_requests": lambda v: seq(
                v,
                lambda x: fields(
                    x,
                    {
                        "number": positive,
                        "repo": text,
                        "title": text,
                        "state": text,
                        "draft": boolean,
                        "updated_at": text,
                        "html_url": text,
                    },
                ),
            ),
            "total_count": nonnegative,
            "complete": boolean,
            "page": positive,
        },
        "wf_branch_rules": {
            "branch": lambda v: text(v) and bool(v),
            "rules": lambda v: seq(
                v,
                lambda x: fields(
                    x,
                    {
                        "type": lambda y: text(y) and bool(y),
                        "ruleset_id": positive,
                        "ruleset_source_type": text,
                        "ruleset_source": text,
                        "parameters": lambda y: y is None or isinstance(y, dict),
                    },
                ),
            ),
            "page": positive,
            "has_more": boolean,
        },
        "wf_rulesets": {
            "rulesets": lambda v: seq(
                v,
                lambda x: fields(
                    x,
                    {
                        "id": positive,
                        "name": lambda y: text(y) and bool(y),
                        "target": lambda y: y is None or text(y),
                        "source_type": text,
                        "source": text,
                        "enforcement": text,
                    },
                ),
            ),
            "page": positive,
            "has_more": boolean,
        },
        "wf_issue_comments": {
            "comments": lambda v: seq(v, comment),
            "complete": boolean,
        },
        "wf_commit_get": {"commit": commit},
        "wf_compare": {
            "comparison": lambda v: fields(
                v,
                {
                    "status": text,
                    "ahead_by": nonnegative,
                    "behind_by": nonnegative,
                    "total_commits": nonnegative,
                    "commits": lambda x: seq(x, commit, 250),
                },
            )
        },
        "wf_branch_get": {
            "branch": lambda v: fields(
                v,
                {
                    "name": lambda x: text(x) and bool(x),
                    "commit": lambda x: fields(x, {"sha": sha}),
                },
            )
        },
        "wf_repo_get": {
            "repository": lambda v: fields(
                v,
                {
                    "id": positive,
                    "name": lambda x: text(x) and bool(x),
                    "full_name": lambda x: text(x) and len(x) >= 3,
                    "default_branch": lambda x: text(x) and bool(x),
                    "private": boolean,
                },
            )
        },
        "wf_labels": {
            "labels": lambda v: seq(
                v,
                lambda x: fields(
                    x,
                    {
                        "id": positive,
                        "name": text,
                        "color": lambda y: text(y) and bool(re.fullmatch(r"[0-9a-fA-F]{6}", y)),
                    },
                ),
            ),
            "complete": boolean,
        },
        "wf_workflows": {
            "workflows": lambda v: fields(
                v,
                {
                    "total_count": nonnegative,
                    "workflows": lambda x: seq(
                        x,
                        lambda y: fields(
                            y,
                            {"id": positive, "name": text, "path": text, "state": text},
                        ),
                    ),
                },
            )
        },
        "wf_run_get": {
            "run": lambda v: fields(
                v,
                {
                    "id": positive,
                    "head_sha": sha,
                    "status": text,
                    "conclusion": lambda x: x is None or text(x),
                },
            )
        },
        "wf_run_artifacts": {
            "artifacts": lambda v: fields(
                v,
                {
                    "total_count": nonnegative,
                    "artifacts": lambda x: seq(
                        x,
                        lambda y: fields(
                            y,
                            {
                                "id": positive,
                                "name": text,
                                "size_in_bytes": nonnegative,
                                "expired": boolean,
                            },
                        ),
                    ),
                },
            )
        },
    }
    shape = schemas[action]
    if not isinstance(result, dict) or set(result) != set(shape):
        bad()
    fields(result, shape)
    return result


# Short-lived per-installation snapshot of the App installation's repository
# list: wf_repo_list otherwise pays up to ten sequential upstream page fetches
# on every call. Keyed by a digest of the installation bearer, never the
# bearer itself; entries outlive _INSTALLATION_REPOS_TTL_S seconds never. The
# seat policy filter still runs on every call, so a stale snapshot can never
# widen what a seat may name.
_INSTALLATION_REPOS_TTL_S = 60.0
# The relay serves on a bounded threading server, so every cache access
# (lookup, sweep, store) is serialized under this lock;  the upstream fetch
# itself stays outside it.
_INSTALLATION_REPOS_CACHE = {}
_INSTALLATION_REPOS_CACHE_LOCK = threading.Lock()


# Webhook URLs often carry the credential in the URL itself, which the text scanners do
# not see: userinfo, a query string or fragment, or a service webhook path. Withhold the
# whole URL for any of those shapes rather than guess which part is secret.
_HOOK_SECRET_HOSTS = (
    "hooks.slack.com",
    "discord.com",
    "discordapp.com",
    "outlook.office.com",
    "outlook.office365.com",
    "hooks.zapier.com",
    "chat.googleapis.com",
    "api.telegram.org",
)
_HOOK_TOKEN_SEGMENT = re.compile(r"[A-Za-z0-9_~.-]{20,}")

# The merge settings wf_repo_get copies from its settings-read response, and nothing
# else.  The first tuple is the boolean settings;  the second is the merge-commit
# title/message formats, which GitHub reports as strings.  Together they are the
# full merge-settings surface of GET /repos/{repo} (the same fields wf_repo_update
# can set and wf_repo_settings projects):  a caller reading a repository through
# wf_repo_get sees how it merges without a second settings call.
_REPO_MERGE_SETTINGS = (
    "allow_merge_commit",
    "allow_squash_merge",
    "allow_rebase_merge",
    "allow_auto_merge",
    "delete_branch_on_merge",
    "allow_update_branch",
    "web_commit_signoff_required",
)
_REPO_MERGE_SETTING_ENUMS = (
    "merge_commit_title",
    "merge_commit_message",
    "squash_merge_commit_title",
    "squash_merge_commit_message",
)


def _hook_url_carries_secret(url):
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        has_userinfo = bool(parts.username or parts.password or "@" in parts.netloc)
    except ValueError:
        return True
    if has_userinfo or parts.query or parts.fragment or ";" in parts.path:
        return True
    if any(host == h or host.endswith("." + h) for h in _HOOK_SECRET_HOSTS):
        return True
    return any(_HOOK_TOKEN_SEGMENT.fullmatch(seg) for seg in parts.path.split("/") if seg)


class WorkflowVerbs(
    ActionsSettingsVerbsMixin,
    ActionsPoliciesVerbsMixin,
    ProtectionVerbsMixin,
    RepoAdminVerbsMixin,
    HookVerbsMixin,
    SecretVerbsMixin,
):
    def __init__(self, client, policy, seat, bearer, app_slug, action, repo):
        expected, _ = policy.app_identity(seat)
        if not bearer or app_slug != expected or app_slug != seat:
            raise Refused("own App required")
        if action not in SPECS or not isinstance(repo, str) or not _REPO.fullmatch(repo):
            raise Refused("action and repository binding required")
        self.client, self.policy, self.seat, self.bearer = client, policy, seat, bearer
        # The handle is minted for exactly one authorized action and repository.
        self.action, self.repo = action, repo
        self.workflow_write_allowed = False
        # Real loaded-credential population for the file-publication scan: the
        # installation token this handle sends, plus the caller-presented
        # credential when for_action threads it.  The syntax probe sets ().
        self.loaded_known = (bearer,) if bearer else ()

    @classmethod
    def check_shape(cls, action, args, repo):
        """Run a verb's own argument checks with no network, before any durable state.

        The verb is run against a probe client that stops at its first upstream call, so a
        malformed request raises Refused here and a well-formed one passes without a mint,
        an outcome row or an upstream call.
        """
        if action not in SPECS or not isinstance(args, dict):
            raise Refused("unsupported workflow action")
        if not isinstance(repo, str) or not _REPO.fullmatch(repo):
            raise Refused("invalid repository")

        class _Reached(Exception):
            pass

        class _Probe:
            def __getattr__(self, name):
                def stop(*a, **k):
                    raise _Reached

                return stop

        handle = cls.__new__(cls)
        # Policy is environment too:  a verb that consults it before its first
        # upstream call (wf_pr_search's seat-scope check) must stop at that
        # probe like any other, not crash on None.
        handle.client, handle.policy, handle.seat, handle.bearer = (
            _Probe(),
            _Probe(),
            "probe",
            "probe",
        )
        handle.action, handle.repo = action, repo
        handle.workflow_write_allowed = True  # syntax probe only, no bearer or I/O
        handle.loaded_known = ()  # a syntax probe carries no real credential
        try:
            handle.run(action, args)
        except _Reached:
            return

    @classmethod
    def for_action(
        cls,
        client,
        policy,
        minter,
        seat,
        action,
        repo,
        preauthorized=False,
        args=None,
        caller_token=None,
    ):
        """Seat is already authenticated by the broker; authorize once, mint least permission.

        preauthorized is for Relay.handle only: it has just run policy.authorize for this
        exact seat, action and repo, and a second call would count the hourly quota twice.
        """
        if action not in SPECS:
            raise Refused("unsupported workflow action")
        if action == "wf_pr_create":
            raise Refused("PR creation requires owner-only open_pr")
        if not isinstance(repo, str) or not _REPO.fullmatch(repo):
            raise Refused("invalid repository")
        if not preauthorized and policy.authorize(seat, action, repo):
            raise Refused("action or repository denied")
        app_slug, ceiling = policy.app_identity(seat)
        required = dict(SPECS[action][0])
        needs_workflows = args is not None and bool(workflow_write_paths(action, args))
        if needs_workflows:
            required["workflows"] = "write"
        required.setdefault("metadata", "read")
        if _perm_within_ceiling(required, ceiling):
            raise CeilingDenied("seat permission ceiling insufficient")
        # Relay.handle already validated syntax/secrets before dispatch. Direct
        # callers validate here only after the cheap bounded scope/ceiling gate.
        if args is not None and not preauthorized:
            cls.check_shape(action, args, repo)
        try:
            token, _ = minter.token_for(app_slug, repo, required)
        except RelayGitHubError as exc:
            # A renamed or transferred repository is a definite answer about the repo, not a
            # credential outage:  the server reports where it moved (OPS-1036).
            if exc.code == "repository_moved":
                raise
            raise Unknown("own App credential unavailable") from None
        except AppTokenError:
            raise
        except Exception:
            raise Unknown("own App credential unavailable") from None
        handle = cls(client, policy, seat, token, app_slug, action, repo)
        # Thread the caller-presented credential for the loaded-credential
        # scan only; it is never logged or returned.
        handle.loaded_known = tuple(v for v in (caller_token, token) if v)
        handle.workflow_write_allowed = needs_workflows
        # Kept so merge/update-branch can elevate for a PR that edits workflow files.
        handle._elevation = (minter, app_slug, ceiling)
        return handle

    def _bearer_for_pr(self, repo, number, action, head_sha=None):
        """Bearer for a PR merge or update-branch.

        The default token is least permission. GitHub refuses a merge or branch update that
        changes .github/workflows/* unless the token also holds workflows:write, so read what
        the write will change first and mint the extra scope only when that touches the
        directory. Merge: the PR file list. Update-branch: the base changes it pulls in
        (compare head...base, with a complete two-tree diff when the compare itself is
        unverifiable), after checking the PR head is still the expected sha.  The
        update-branch write itself always runs under the workflow ceiling:  the
        provider endpoint fences only the head, so the base tip cannot be fenced
        atomically and a base that advances after the proof could pull unaudited
        workflow changes into the merged tree.  A seat whose ceiling lacks
        workflows:write refuses the update rather than writing unproven.
        Still bounded by the seat ceiling. A handle with no minter keeps its own bearer.
        """
        elevation = getattr(self, "_elevation", None)
        if elevation is None:
            return self.bearer
        minter, app_slug, ceiling = elevation

        def read(path):
            try:
                return self._get(path)
            except RelayGitHubError as exc:
                if exc.code == "response_too_large":
                    # Size will not shrink on retry: a definite, non-retryable refusal,
                    # unlike a transient pre-read failure. Fails closed, nothing written.
                    raise Refused(TOO_LARGE_TO_VERIFY) from None
                if exc.status in (0, 408) or exc.status >= 500:
                    raise PreReadUnavailable(
                        "PR file pre-read unavailable; no write attempted"
                    ) from None
                raise

        touches = False

        def scan(rows):
            nonlocal touches
            if not isinstance(rows, list):
                raise RelayGitHubError(502, "PR files page unverifiable")
            for row in rows:
                if not isinstance(row, dict):
                    raise RelayGitHubError(502, "PR files page unverifiable")
                for key in ("filename", "previous_filename"):
                    name = row.get(key)
                    if isinstance(name, str) and name.startswith(".github/workflows/"):
                        touches = True

        if action == "wf_update_branch":
            pr = read(f"/repos/{repo}/pulls/{number}")
            if (
                not isinstance(pr, dict)
                or not isinstance(pr.get("head"), dict)
                or pr["head"].get("sha") != head_sha
                or not isinstance(pr.get("base"), dict)
                or not isinstance(pr["base"].get("ref"), str)
                or not pr["base"]["ref"]
                or not isinstance(pr["base"].get("sha"), str)
                or not _SHA.fullmatch(pr["base"]["sha"])
            ):
                raise Refused("PR head not matched")
            base_ref = quote(pr["base"]["ref"], safe="/")

            def _read_base_tip_sha():
                try:
                    tip = read(f"/repos/{repo}/git/ref/heads/{base_ref}")
                except RelayGitHubError as exc:
                    if exc.status == 404:
                        raise Refused("PR base not matched") from None
                    raise
                tip_obj = tip.get("object") if isinstance(tip, dict) else None
                sha = tip_obj.get("sha") if isinstance(tip_obj, dict) else None
                if not isinstance(sha, str) or not _SHA.fullmatch(sha):
                    raise Refused("PR base not matched")
                return sha

            base_sha = _read_base_tip_sha()
            # The compare files array is one response capped at 300 files, not paginated:
            # one read, and a full-size array may be truncated so it is unverifiable.
            # Freeze the actual named ref tip, since the PR's base snapshot may lag it.
            # When the compare cannot prove the workflow-touch answer -
            # too large to read, no files array, or a possibly-truncated full page
            # without a touch - fall back to a complete two-tree diff.
            try:
                data = read(f"/repos/{repo}/compare/{head_sha}...{base_sha}")
            except Refused as exc:
                if str(exc) != TOO_LARGE_TO_VERIFY:
                    raise
                data = None
            files = data.get("files") if isinstance(data, dict) else None
            if not isinstance(files, list):
                touches = self._base_changes_touch_workflows_via_trees(
                    read, repo, head_sha, base_sha
                )
            else:
                scan(files)
                if not touches and len(files) >= COMPARE_FILES_CAP:
                    touches = self._base_changes_touch_workflows_via_trees(
                        read, repo, head_sha, base_sha
                    )
            # The provider update-branch endpoint fences only the head, so the base
            # tip is re-read immediately before the write:  a base that moved after
            # the proof invalidates it and the caller can retry.  A move after this
            # recheck stays possible - the endpoint gives no stronger fence - which
            # is exactly why the write below always runs under the workflow ceiling
            # instead of relying on the provider to refuse unaudited changes.
            if _read_base_tip_sha() != base_sha:
                raise Refused("PR base not matched")
        else:
            for page in range(1, 31):
                rows = read(f"/repos/{repo}/pulls/{number}/files?per_page=100&page={page}")
                if isinstance(rows, list) and len(rows) > 100:
                    raise RelayGitHubError(502, "PR files page unverifiable")
                scan(rows)
                if touches or len(rows) < 100:
                    break
            else:
                raise PreReadUnavailable("PR file list too long to verify; no write attempted")
        # Update-branch never takes the least-permission path (see above); merge
        # does when its file list proves no workflow change.
        if not touches and action != "wf_update_branch":
            return self.bearer
        required = dict(SPECS[action][0])
        required["workflows"] = "write"
        required.setdefault("metadata", "read")
        if _perm_within_ceiling(required, ceiling):
            raise CeilingDenied("seat permission ceiling insufficient")
        try:
            token, _ = minter.token_for(app_slug, repo, required)
        except RelayGitHubError as exc:
            if exc.code == "repository_moved":
                raise
            raise Unknown("own App credential unavailable") from None
        except AppTokenError:
            raise
        except Exception:
            raise Unknown("own App credential unavailable") from None
        return token

    def _bearer_for_ref_move(self, repo, base_sha, head_sha):
        """Bearer for a wf_branch_update ref move base_sha -> head_sha.

        The default token is least permission. GitHub refuses a ref update that
        changes .github/workflows/* unless the token also holds workflows:write, so
        read what the move will change first and mint the extra scope only when that
        touches the directory: the compare base...head, with a complete two-tree
        diff when the compare itself is unverifiable. force=False makes the
        provider accept only fast-forwards, so every tree the write can land lies
        inside the audited base..head range. Fail closed: an unverifiable proof
        writes nothing. Still bounded by the seat ceiling. A handle with no minter
        keeps its own bearer.
        """
        elevation = getattr(self, "_elevation", None)
        if elevation is None:
            return self.bearer
        minter, app_slug, ceiling = elevation

        def read(path):
            try:
                return self._get(path)
            except RelayGitHubError as exc:
                if exc.code == "response_too_large":
                    # Size will not shrink on retry: a definite, non-retryable refusal,
                    # unlike a transient pre-read failure. Fails closed, nothing written.
                    raise Refused(TOO_LARGE_TO_VERIFY) from None
                if exc.status in (0, 408) or exc.status >= 500:
                    raise PreReadUnavailable(
                        "ref move pre-read unavailable; no write attempted"
                    ) from None
                raise

        # The compare files array is one response capped at 300 files, not
        # paginated: one read, and a full-size array may be truncated so it is
        # unverifiable. When the compare cannot prove the workflow-touch answer -
        # too large to read, no files array, or a possibly-truncated full page
        # without a touch - fall back to a complete two-tree diff.
        try:
            data = read(f"/repos/{repo}/compare/{base_sha}...{head_sha}")
        except Refused as exc:
            if str(exc) != TOO_LARGE_TO_VERIFY:
                raise
            data = None
        files = data.get("files") if isinstance(data, dict) else None
        touches = False
        if not isinstance(files, list):
            touches = self._base_changes_touch_workflows_via_trees(read, repo, head_sha, base_sha)
        else:
            for row in files:
                if not isinstance(row, dict):
                    raise RelayGitHubError(502, "compare files page unverifiable")
                for key in ("filename", "previous_filename"):
                    name = row.get(key)
                    if isinstance(name, str) and name.startswith(".github/workflows/"):
                        touches = True
            if not touches and len(files) >= COMPARE_FILES_CAP:
                touches = self._base_changes_touch_workflows_via_trees(
                    read, repo, head_sha, base_sha
                )
        if not touches:
            return self.bearer
        required = dict(SPECS[self.action][0])
        required["workflows"] = "write"
        required.setdefault("metadata", "read")
        if _perm_within_ceiling(required, ceiling):
            raise CeilingDenied("seat permission ceiling insufficient")
        try:
            token, _ = minter.token_for(app_slug, repo, required)
        except RelayGitHubError as exc:
            if exc.code == "repository_moved":
                raise
            raise Unknown("own App credential unavailable") from None
        except AppTokenError:
            raise
        except Exception:
            raise Unknown("own App credential unavailable") from None
        return token

    def _bearer_for_ref_create(self, repo, branch, sha):
        """Bearer for a wf_branch_create ref create at sha.

        The default token is least permission. GitHub refuses a ref create that
        introduces a change under .github/workflows/* unless the token also holds
        workflows:write, so read what the new ref will introduce first and mint the
        extra scope only when that touches the directory:  the introduced commit
        range (default branch tip...sha), every introduced commit's own file list
        included, because an edit a later commit reverts still makes the provider
        refuse the create.  The complete two-tree diff is the fallback for a range
        that cannot be read, never the first answer.  The default branch itself is
        refused here, as the ref-move verb refuses it.  Fail closed: an unverifiable
        proof writes nothing.  Still bounded by the seat ceiling.  A handle with no
        minter keeps its own bearer.
        """
        elevation = getattr(self, "_elevation", None)
        if elevation is None:
            return self.bearer
        minter, app_slug, ceiling = elevation

        def read(path):
            try:
                return self._get(path)
            except RelayGitHubError as exc:
                if exc.code == "response_too_large":
                    # Size will not shrink on retry: a definite, non-retryable refusal,
                    # unlike a transient pre-read failure. Fails closed, nothing written.
                    raise Refused(TOO_LARGE_TO_VERIFY) from None
                if exc.status in (0, 408) or exc.status >= 500:
                    raise PreReadUnavailable(
                        "branch create pre-read unavailable; no write attempted"
                    ) from None
                raise

        # A repository answer the relay cannot use is an unavailable pre-read, never a
        # bare upstream 502:  the server holds a write's idempotency key as unknown for
        # any 5xx raised during a write, and nothing was written here.
        repository = read(f"/repos/{repo}")
        if not isinstance(repository, dict):
            raise PreReadUnavailable("branch create pre-read unavailable; no write attempted")
        default_branch = repository.get("default_branch")
        if _is_default_branch(branch, default_branch):
            raise Refused("default branch mutation refused")
        # The provider's own answer names the base:  the ref it returns must be the
        # default branch that was asked for, and its object must be a commit sha, or
        # the proof has no base and nothing is written.
        tip = read(f"/repos/{repo}/git/ref/heads/{quote(default_branch, safe='/')}")
        if _provider_ref_branch(tip) != default_branch:
            raise Refused(TOO_LARGE_TO_VERIFY)
        object_sha = tip["object"].get("sha") if isinstance(tip.get("object"), dict) else None
        if not isinstance(object_sha, str) or not _SHA.fullmatch(object_sha):
            raise Refused(TOO_LARGE_TO_VERIFY)
        touches = self._introduced_range_touches_workflows(read, repo, object_sha, sha)
        if touches is None:
            touches = self._base_changes_touch_workflows_via_trees(
                read, repo, head_sha=sha, base_sha=object_sha
            )
        if not touches:
            return self.bearer
        required = dict(SPECS["wf_branch_create"][0])
        required["workflows"] = "write"
        required.setdefault("metadata", "read")
        if _perm_within_ceiling(required, ceiling):
            raise CeilingDenied("seat permission ceiling insufficient")
        try:
            token, _ = minter.token_for(app_slug, repo, required)
        except RelayGitHubError as exc:
            if exc.code == "repository_moved":
                raise
            raise Unknown("own App credential unavailable") from None
        except AppTokenError:
            raise
        except Exception:
            raise Unknown("own App credential unavailable") from None
        return token

    def _introduced_range_touches_workflows(self, read, repo, base_sha, head_sha):
        """True or False when the introduced commit range proves the workflow-touch answer.

        The provider weighs a ref create by the commits it introduces, not only by the
        trees at its two ends:  an introduced commit that changed .github/workflows/*
        and a later one that reverted it leaves the head tree identical to the base
        tree and is still refused without workflows:write.  So the range is read
        first - the compare answer's net file list, then every introduced commit's
        own file list - and the complete two-tree proof stays the fallback for a
        range that cannot be read.  None means the range did not prove the answer:
        an unreadable or malformed compare, a truncated range or commit file list, or
        more introduced commits than the bounded scan reads.  A transport failure
        still raises:  an unverifiable read writes nothing.
        """

        def touches(row):
            for key in ("filename", "previous_filename"):
                name = row.get(key)
                if isinstance(name, str) and name.startswith(".github/workflows/"):
                    return True
            return False

        try:
            data = read(f"/repos/{repo}/compare/{base_sha}...{head_sha}")
        except Refused as exc:
            if str(exc) != TOO_LARGE_TO_VERIFY:
                raise
            return None
        if not isinstance(data, dict):
            return None
        files, commits, total = data.get("files"), data.get("commits"), data.get("total_commits")
        if not isinstance(files, list) or not isinstance(commits, list):
            return None
        # The compare lists at most 250 commits:  a total beyond the array means the
        # range is truncated, and a total the relay cannot read means it cannot tell.
        if (
            len(commits) > INTRODUCED_COMMITS_CAP
            or isinstance(total, bool)
            or not isinstance(total, int)
            or total > len(commits)
        ):
            return None
        for row in files:
            if not isinstance(row, dict):
                return None
            if touches(row):
                return True
        # A full compare page without a touch proves nothing, exactly as in the ref move.
        if len(files) >= COMPARE_FILES_CAP:
            return None
        for row in commits:
            commit_sha = row.get("sha") if isinstance(row, dict) else None
            if not isinstance(commit_sha, str) or not _SHA.fullmatch(commit_sha):
                return None
            try:
                commit = read(f"/repos/{repo}/commits/{commit_sha}")
            except Refused as exc:
                if str(exc) != TOO_LARGE_TO_VERIFY:
                    raise
                return None
            # The answer must itself be the commit that was asked for.
            if not isinstance(commit, dict) or commit.get("sha") != commit_sha:
                return None
            commit_files = commit.get("files")
            if not isinstance(commit_files, list):
                return None
            for crow in commit_files:
                if not isinstance(crow, dict):
                    return None
                if touches(crow):
                    return True
            # A commit's file list is one capped response too:  a full page without a
            # touch proves nothing.
            if len(commit_files) >= COMPARE_FILES_CAP:
                return None
        return False

    @staticmethod
    def _tree_rows(read, repo, ref_sha):
        """{path: (sha, mode, type)} for every row of one whole-tree read.

        The commit response must itself be the requested commit (matching sha)
        and its root tree sha is read first;  the tree response must return
        exactly that sha:  the proof is bound to the requested commit, not to
        any syntactically valid object.  recursive=1 is a single response
        with an explicit truncation flag, so a truncated or oversized tree is
        as unverifiable as an oversized compare:  same refusal, nothing
        written.  Every row must be well formed, its mode must match its type,
        and every path unique:  a skipped malformed row could silently drop a
        workflow path from the diff, which would fail open, and a non-blob
        change (gitlink, directory) is a real change too.  Paths are bounded
        Git paths, not the publication allowlist:  spaces and non-ASCII are
        valid here.
        """
        if not isinstance(ref_sha, str) or not _SHA.fullmatch(ref_sha):
            raise Refused(TOO_LARGE_TO_VERIFY)
        commit = read(f"/repos/{repo}/git/commits/{ref_sha}")
        if not isinstance(commit, dict) or commit.get("sha") != ref_sha:
            raise Refused(TOO_LARGE_TO_VERIFY)
        tree = commit.get("tree")
        tree_sha = tree.get("sha") if isinstance(tree, dict) else None
        if not isinstance(tree_sha, str) or not _SHA.fullmatch(tree_sha):
            raise Refused(TOO_LARGE_TO_VERIFY)
        data = read(f"/repos/{repo}/git/trees/{tree_sha}?recursive=1")
        if (
            not isinstance(data, dict)
            or data.get("truncated") is not False
            or data.get("sha") != tree_sha
            or not isinstance(data.get("tree"), list)
        ):
            raise Refused(TOO_LARGE_TO_VERIFY)
        allowed = {
            "blob": ("100644", "100755", "120000"),
            "tree": ("040000",),
            "commit": ("160000",),
        }
        out = {}
        for row in data["tree"]:
            path = row.get("path") if isinstance(row, dict) else None
            rtype = row.get("type") if isinstance(row, dict) else None
            if not (
                isinstance(row, dict)
                and isinstance(path, str)
                and 1 <= len(path) <= 1024
                and "\x00" not in path
                and not path.startswith("/")
                and isinstance(row.get("sha"), str)
                and _SHA.fullmatch(row["sha"])
                and isinstance(row.get("mode"), str)
                and row.get("mode") in allowed.get(rtype, ())
            ):
                raise Refused(TOO_LARGE_TO_VERIFY)
            if path in out:
                raise Refused(TOO_LARGE_TO_VERIFY)
            out[path] = (row["sha"], row["mode"], rtype)
        return out

    def _base_changes_touch_workflows_via_trees(self, read, repo, head_sha, base_sha):
        """Workflow-touch proof from the two trees when the compare cannot answer.

        The base changes an update pulls in are exactly the entries whose
        (sha, mode, type) differs between the head tree and the base tip tree,
        plus the paths present on only one side, so a rename, a mode-only or
        type-only change, and a gitlink or directory change in either direction
        are covered.  Complete enumeration, fail closed on any gap.
        """
        head = self._tree_rows(read, repo, head_sha)
        base = self._tree_rows(read, repo, base_sha)
        changed = {path for path, row in head.items() if base.get(path) != row}
        changed |= {path for path in base if path not in head}
        return any(
            name == ".github/workflows" or name.startswith(".github/workflows/") for name in changed
        )

    def _write_path_denied(self, path):
        if path in (".github", ".github/workflows"):
            return True
        return _workflow_path(path) and not getattr(self, "workflow_write_allowed", False)

    def _default_branch_path_allowed(self, repo, path):
        """Exact grant only. A policy that cannot answer, or any error, stays refused."""
        allowed = getattr(self.policy, "default_branch_path_allowed", None)
        if not callable(allowed):
            return False
        try:
            return allowed(self.seat, repo, path) is True
        except Exception:
            return False

    def _default_branch_blob(self, repo, path, branch):
        """Blob sha of the file on this branch, or None when GitHub says it is absent."""
        try:
            data = self._get(
                f"/repos/{repo}/contents/{quote(path, safe='/')}?ref={quote(branch, safe='')}"
            )
        except RelayGitHubError as exc:
            if exc.status == 404:
                return None
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "default-branch pre-read unavailable; no write attempted"
                ) from None
            raise
        if (
            not isinstance(data, dict)
            or data.get("type") != "file"
            or data.get("path") != path
            or not isinstance(data.get("sha"), str)
            or not _SHA.fullmatch(data["sha"])
        ):
            raise RelayGitHubError(502, "default-branch blob pre-read unverifiable")
        return data["sha"]

    def _require_default_branch_cas(self, args, remote):
        """The caller's blob sha must be the file that is there, or absent for a create."""
        if "prior_sha" not in args:
            if remote is not None:
                raise Refused(DEFAULT_BRANCH_SHA_MISMATCH)
            return None
        prior = _sha(args, "prior_sha")
        if prior != remote:
            raise Refused(DEFAULT_BRANCH_SHA_MISMATCH)
        return prior

    def _get(self, path):
        return self.client._call("GET", path, None, bearer=self.bearer)

    def run(self, action, args):
        if not isinstance(args, dict) or action not in SPECS:
            raise Refused("unsupported workflow action")
        # Authorization happened once, in for_action, for exactly this action and repo.
        if action != self.action or args.get("repo") != self.repo:
            raise Refused("action or repository not authorized for this handle")
        result = getattr(self, action)(self.repo, args)
        return _validate_read(action, result) if action in _NEW_READS else result

    @staticmethod
    def _metadata_name(value, maximum):
        if not isinstance(value, str) or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise RelayGitHubError(502, "repository metadata name unverifiable")
        try:
            length = len(value.encode("utf-8"))
        except UnicodeEncodeError:
            raise RelayGitHubError(502, "repository metadata name unverifiable") from None
        if not 1 <= length <= maximum:
            raise RelayGitHubError(502, "repository metadata name unverifiable")
        if find_secret(value) or re.search(PROVIDER_PATTERN, value):
            raise Refused("credential-shaped repository metadata name refused")
        return value

    @staticmethod
    def _context_user(user):
        if (
            not isinstance(user, dict)
            or type(user.get("id")) is not int
            or not 0 < user["id"] <= 9007199254740991
            or not isinstance(user.get("login"), str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}(?:\[bot\])?", user["login"])
            or user.get("type") not in ("User", "Bot", "Organization")
            or find_secret(user["login"])
        ):
            raise RelayGitHubError(502, "context author unverifiable")
        return {key: user[key] for key in ("id", "login", "type")}

    @classmethod
    def _commit_comment(cls, row, sha, expected_id=None):
        if (
            not isinstance(row, dict)
            or type(row.get("id")) is not int
            or not 0 < row["id"] <= 9007199254740991
            or expected_id is not None
            and row["id"] != expected_id
            or row.get("commit_id") != sha
        ):
            raise RelayGitHubError(502, "commit comment identity unverifiable")
        author = cls._context_user(row.get("user"))
        body = row.get("body")
        if not isinstance(body, str) or "\x00" in body:
            raise RelayGitHubError(502, "commit comment body unverifiable")
        try:
            size = len(body.encode("utf-8"))
        except UnicodeEncodeError:
            raise RelayGitHubError(502, "commit comment body unverifiable") from None
        if size > 32768:
            raise Refused("commit comment exceeds supported text size")
        withheld = bool(
            find_secret(body)
            or re.search(
                PROVIDER_PATTERN + "|xox[baprs]-[A-Za-z0-9-]{20,}|AKIA[0-9A-Z]{16}",
                body,
            )
        )
        return {
            "id": row["id"],
            "commit_id": sha,
            "author": author,
            "body": "<withheld: credential-shaped text>" if withheld else body,
            "body_withheld": withheld,
        }

    @staticmethod
    def _context_size(receipt):
        if len(json.dumps(receipt).encode("utf-8")) > 262144:
            raise Refused("context receipt exceeds supported size")
        return receipt

    def _comment_write_body(self, args):
        body = args.get("body")
        if not isinstance(body, str) or not body.strip() or "\x00" in body:
            raise Refused("invalid comment body")
        try:
            size = len(body.encode("utf-8"))
        except UnicodeEncodeError:
            raise Refused("invalid comment body") from None
        if (
            size > 32768
            or find_secret(body)
            or re.search(
                PROVIDER_PATTERN + "|xox[baprs]-[A-Za-z0-9-]{20,}|AKIA[0-9A-Z]{16}",
                body,
            )
        ):
            raise Refused("comment body refused")
        return body

    def _comment_write_prior(self, repo, args):
        sha, comment_id = _sha(args, "sha"), _int(args, "comment_id")
        expected = args.get("expected_body_sha256")
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise Refused("invalid expected comment body digest")
        try:
            raw = self._get(f"/repos/{repo}/comments/{comment_id}")
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "comment pre-read unavailable; no write attempted"
                ) from None
            raise
        self._commit_comment(raw, sha, comment_id)
        # Compare the original bytes in-host, not a possibly-withheld projection.
        if hashlib.sha256(raw["body"].encode("utf-8")).hexdigest() != expected:
            raise Refused("comment body changed")
        return sha, comment_id

    def wf_commit_comment_create(self, repo, args):
        _only(args, ("repo", "sha", "body"))
        sha, body = _sha(args, "sha"), self._comment_write_body(args)
        try:
            commit = self._get(f"/repos/{repo}/commits/{sha}")
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "commit pre-read unavailable; no write attempted"
                ) from None
            raise
        if not isinstance(commit, dict) or commit.get("sha") != sha:
            raise Refused("commit not matched")
        raw = self.client._call(
            "POST", f"/repos/{repo}/commits/{sha}/comments", {"body": body}, bearer=self.bearer
        )
        comment = self._commit_comment(raw, sha)
        if raw["body"] != body:
            raise RelayGitHubError(502, "created comment body unconfirmed; write may have occurred")
        return {"comment": comment}

    def wf_commit_comment_update(self, repo, args):
        _only(args, ("repo", "sha", "comment_id", "expected_body_sha256", "body"))
        body = self._comment_write_body(args)
        sha, comment_id = self._comment_write_prior(repo, args)
        raw = self.client._call(
            "PATCH", f"/repos/{repo}/comments/{comment_id}", {"body": body}, bearer=self.bearer
        )
        comment = self._commit_comment(raw, sha, comment_id)
        if raw["body"] != body:
            raise RelayGitHubError(502, "updated comment body unconfirmed; write may have occurred")
        return {"comment": comment, "atomic": False}

    def wf_commit_comment_delete(self, repo, args):
        _only(args, ("repo", "sha", "comment_id", "expected_body_sha256"))
        sha, comment_id = self._comment_write_prior(repo, args)
        self.client._call(
            "DELETE",
            f"/repos/{repo}/comments/{comment_id}",
            None,
            bearer=self.bearer,
            expected_status=204,
        )
        return {"comment_id": comment_id, "sha": sha, "deleted": True, "atomic": False}

    def wf_pr_commits_page(self, repo, args):
        _only(args, ("repo", "number", "expected_head_sha", "page", "per_page"))
        number, head = _int(args, "number"), _sha(args, "expected_head_sha")
        # GitHub caps this endpoint at 250 commits. Preserve explicit incompleteness.
        page = _int(args, "page", 1, 250) if "page" in args else 1
        limit = _page(args)
        if (page - 1) * limit >= 250:
            raise Refused("PR commit endpoint history cap exceeded")
        self._pull_at_commit(repo, number, head)
        rows = self._get(f"/repos/{repo}/pulls/{number}/commits?per_page={limit}&page={page}")
        if not isinstance(rows, list) or len(rows) > min(limit, 250 - (page - 1) * limit):
            raise RelayGitHubError(502, "PR commits page unverifiable")
        commits = []
        for row in rows:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("sha"), str)
                or not _SHA.fullmatch(row["sha"])
                or not isinstance(row.get("parents"), list)
                or len(row["parents"]) > 16
                or any(
                    not isinstance(v, dict)
                    or not isinstance(v.get("sha"), str)
                    or not _SHA.fullmatch(v["sha"])
                    for v in row["parents"]
                )
            ):
                raise RelayGitHubError(502, "PR commit identity unverifiable")
            commits.append({"sha": row["sha"], "parents": [v["sha"] for v in row["parents"]]})
        if len({v["sha"] for v in commits}) != len(commits):
            raise RelayGitHubError(502, "duplicate PR commits")
        self._pull_at_commit(repo, number, head)
        return {
            "number": number,
            "head_sha": head,
            "commits": commits,
            "page": page,
            "has_more": len(commits) == limit and page * limit < 250,
            "history_cap": 250,
            "history_complete": False,
            "snapshot": False,
        }

    def wf_pr_review_get(self, repo, args):
        _only(args, ("repo", "number", "review_id", "expected_head_sha"))
        number, head = _int(args, "number"), _sha(args, "expected_head_sha")
        review_id = _int(args, "review_id")
        self._pull_at_commit(repo, number, head)
        row = self._get(f"/repos/{repo}/pulls/{number}/reviews/{review_id}")
        review = self._review_summary(row, review_id)
        commit = review.get("commit_id")
        if commit is not None and (not isinstance(commit, str) or not _SHA.fullmatch(commit)):
            raise RelayGitHubError(502, "review commit unverifiable")
        self._pull_at_commit(repo, number, head)
        # Metadata only. A historical review commit can differ from current head;
        # this receipt is not a conclusion about current approval coverage.
        return {
            "number": number,
            "head_sha": head,
            "review": {k: review[k] for k in ("id", "state", "commit_id")},
            "snapshot": False,
        }

    @staticmethod
    def _release_lookup_receipt(row, tag=None):
        if (
            not isinstance(row, dict)
            or type(row.get("id")) is not int
            or not 0 < row["id"] <= 10**12
            or not isinstance(row.get("tag_name"), str)
            or not row["tag_name"]
            or len(row["tag_name"]) > 200
            or find_secret(row["tag_name"])
            or re.search(r"[\x00-\x20\x7f]", row["tag_name"])
            or re.search(
                PROVIDER_PATTERN,
                row["tag_name"],
            )
            or type(row.get("draft")) is not bool
            or type(row.get("prerelease")) is not bool
            or tag is not None
            and row["tag_name"] != tag
        ):
            raise RelayGitHubError(502, "release lookup receipt unverifiable")
        return {"release": {k: row[k] for k in ("id", "tag_name", "draft", "prerelease")}}

    def wf_release_latest(self, repo, args):
        _only(args, ("repo",))
        value = self._release_lookup_receipt(self._get(f"/repos/{repo}/releases/latest"))
        if value["release"]["draft"] or value["release"]["prerelease"]:
            raise RelayGitHubError(502, "latest release flags unverifiable")
        return value

    def wf_release_by_tag(self, repo, args):
        _only(args, ("repo", "tag"))
        tag = _ref(args, "tag")
        return self._release_lookup_receipt(
            self._get(f"/repos/{repo}/releases/tags/{quote(tag, safe='')}"), tag
        )

    def wf_commit_comments_page(self, repo, args):
        _only(args, ("repo", "sha", "page", "per_page"))
        sha = _sha(args, "sha")
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        limit = _page(args)
        rows = self._get(f"/repos/{repo}/commits/{sha}/comments?per_page={limit}&page={page}")
        if not isinstance(rows, list) or len(rows) > limit:
            raise RelayGitHubError(502, "commit comment page unverifiable")
        comments = [self._commit_comment(row, sha) for row in rows]
        if len({c["id"] for c in comments}) != len(comments):
            raise RelayGitHubError(502, "duplicate commit comment")
        return self._context_size(
            {
                "sha": sha,
                "comments": comments,
                "page": page,
                "has_more": len(comments) == limit,
                "snapshot": False,
            }
        )

    def wf_commit_comment_get(self, repo, args):
        _only(args, ("repo", "sha", "comment_id"))
        sha, comment_id = _sha(args, "sha"), _int(args, "comment_id")
        row = self._get(f"/repos/{repo}/comments/{comment_id}")
        return self._context_size({"comment": self._commit_comment(row, sha, comment_id)})

    def wf_pr_requested_reviewers(self, repo, args):
        _only(args, ("repo", "number", "expected_head_sha"))
        number, head = _int(args, "number"), _sha(args, "expected_head_sha")

        def verify():
            pull = self._get(f"/repos/{repo}/pulls/{number}")
            if (
                not isinstance(pull, dict)
                or type(pull.get("number")) is not int
                or pull["number"] != number
                or not isinstance(pull.get("head"), dict)
                or pull["head"].get("sha") != head
            ):
                raise Refused("PR head not matched")

        verify()
        row = self._get(f"/repos/{repo}/pulls/{number}/requested_reviewers")
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("users"), list)
            or not isinstance(row.get("teams"), list)
            or len(row["users"]) > 100
            or len(row["teams"]) > 100
        ):
            raise RelayGitHubError(502, "requested reviewers unverifiable")
        users = [self._context_user(user) for user in row["users"]]
        teams = []
        for team in row["teams"]:
            if (
                not isinstance(team, dict)
                or type(team.get("id")) is not int
                or not 0 < team["id"] <= 9007199254740991
                or not isinstance(team.get("slug"), str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", team["slug"])
                or find_secret(team["slug"])
            ):
                raise RelayGitHubError(502, "requested team unverifiable")
            teams.append({"id": team["id"], "slug": team["slug"]})
        if (
            len({u["id"] for u in users}) != len(users)
            or len({u["login"].lower() for u in users}) != len(users)
            or len({t["id"] for t in teams}) != len(teams)
            or len({t["slug"].lower() for t in teams}) != len(teams)
        ):
            raise RelayGitHubError(502, "duplicate requested reviewer")
        verify()
        return self._context_size(
            {"number": number, "head_sha": head, "users": users, "teams": teams, "snapshot": False}
        )

    def wf_repo_tags(self, repo, args):
        _only(args, ("repo", "per_page", "page"))
        limit = _page(args)
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        data = self._get(f"/repos/{repo}/tags?per_page={limit}&page={page}")
        if not isinstance(data, list):
            raise RelayGitHubError(502, "tag page unverifiable")
        tags = []
        for item in data[:limit]:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("commit"), dict)
                or not isinstance(item["commit"].get("sha"), str)
                or not _SHA.fullmatch(item["commit"]["sha"])
            ):
                raise RelayGitHubError(502, "tag metadata unverifiable")
            name = self._metadata_name(item.get("name"), 1024)
            tags.append({"name": name, "sha": item["commit"]["sha"]})
        return {"tags": tags, "page": page, "has_more": len(data) >= limit}

    def wf_repo_languages(self, repo, args):
        _only(args, ("repo",))
        data = self._get(f"/repos/{repo}/languages")
        if not isinstance(data, dict) or len(data) > 100:
            raise RelayGitHubError(502, "language metadata unverifiable")
        values = []
        for name, count in data.items():
            name = self._metadata_name(name, 100)
            if type(count) is not int or not 0 <= count <= 9007199254740991:
                raise RelayGitHubError(502, "language count unverifiable")
            values.append({"name": name, "bytes": count})
        return {"languages": sorted(values, key=lambda x: x["name"])}

    # Fixed issue endpoints only.  No assignee, label, milestone or admin expansion.
    @staticmethod
    def _issue_summary(data):
        if not isinstance(data, dict):
            raise Refused("unexpected issue response")
        if "pull_request" in data:
            raise Refused("pull requests are not issue lifecycle targets")
        if (
            isinstance(data.get("number"), bool)
            or not isinstance(data.get("number"), int)
            or data["number"] < 1
            or data.get("state") not in ("open", "closed")
        ):
            raise Refused("unexpected issue response")
        return {k: data.get(k) for k in ("number", "state", "title", "updated_at", "html_url")}

    @staticmethod
    def _provider_token_text(value):
        return provider_token_text(value)

    @classmethod
    def _issue_text(cls, args, key, required=True):
        value = args.get(key)
        if value is None and not required:
            return None
        if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > 32768:
            raise Refused(f"invalid {key}")
        if find_secret(value) or cls._provider_token_text(value):
            raise Refused("credential-shaped outbound text")
        return value

    def wf_collaborator_permission(self, repo, args):
        """Highest effective role, not proof of the source of a grant."""
        _only(args, ("repo", "username"))
        username = args.get("username")
        if not isinstance(username, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,100}(?:\[bot\])?", username
        ):
            raise Refused("invalid username")
        self._metadata_name(username, 105)
        data = self._get(f"/repos/{repo}/collaborators/{quote(username, safe='')}/permission")
        user = data.get("user") if isinstance(data, dict) else None
        if (
            not isinstance(user, dict)
            or type(user.get("id")) is not int
            or not 1 <= user["id"] <= 9007199254740991
            or not isinstance(user.get("login"), str)
            or user["login"].casefold() != username.casefold()
            or user.get("type") not in ("User", "Bot", "Organization")
            or data.get("permission") not in ("admin", "write", "read", "none")
            or not isinstance(data.get("role_name"), str)
            or not data["role_name"].strip()
        ):
            raise RelayGitHubError(502, "collaborator permission unverifiable")
        self._metadata_name(data["role_name"], 100)
        return {
            "user": {k: user[k] for k in ("id", "login", "type")},
            "permission": data["permission"],
            "role_name": data["role_name"],
        }

    def wf_repo_collaborators(self, repo, args):
        """One visible page. Grant sources and complete access are not inferred."""
        _only(args, ("repo", "per_page", "page", "affiliation", "permission"))
        limit = _page(args)
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        affiliation = args.get("affiliation", "all")
        if affiliation not in ("all", "direct", "outside"):
            raise Refused("invalid affiliation")
        permission = args.get("permission")
        if "permission" in args and permission not in (
            "pull",
            "triage",
            "moderate",
            "push",
            "maintain",
            "admin",
        ):
            raise Refused("invalid permission")
        path = f"/repos/{repo}/collaborators?per_page={limit}&page={page}&affiliation={affiliation}"
        if permission is not None:
            path += "&permission=" + permission
        data = self._get(path)
        if not isinstance(data, list) or len(data) > limit:
            raise RelayGitHubError(502, "collaborator page unverifiable")
        collaborators, ids, logins = [], set(), set()
        for item in data:
            if not isinstance(item, dict):
                raise RelayGitHubError(502, "collaborator metadata unverifiable")
            ident, login = item.get("id"), item.get("login")
            role, perms = item.get("role_name"), item.get("permissions")
            keys = ("pull", "triage", "push", "maintain", "admin")
            if (
                type(ident) is not int
                or not 1 <= ident <= 9007199254740991
                or ident in ids
                or not isinstance(login, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}(?:\[bot\])?", login)
                or login.casefold() in logins
                or item.get("type") not in ("User", "Bot", "Organization")
                or not isinstance(perms, dict)
                or any(type(perms.get(k)) is not bool for k in keys)
                or not isinstance(role, str)
                or not role.strip()
            ):
                raise RelayGitHubError(502, "collaborator metadata unverifiable")
            self._metadata_name(login, 105)
            self._metadata_name(role, 100)
            ids.add(ident)
            logins.add(login.casefold())
            collaborators.append(
                {
                    "id": ident,
                    "login": login,
                    "type": item["type"],
                    "role_name": role,
                    "permissions": {k: perms[k] for k in keys},
                }
            )
        return {
            "collaborators": collaborators,
            "page": page,
            "has_more": len(collaborators) == limit,
            "affiliation": affiliation,
            "permission": permission,
        }

    def wf_repo_teams(self, repo, args):
        """One bounded visible-team page, never a full access inventory claim."""
        _only(args, ("repo", "per_page", "page"))
        limit = _page(args)
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        data = self._get(f"/repos/{repo}/teams?per_page={limit}&page={page}")
        if not isinstance(data, list) or len(data) > limit:
            raise RelayGitHubError(502, "team page unverifiable")
        teams = []
        seen = set()
        for item in data:
            if not isinstance(item, dict):
                raise RelayGitHubError(502, "team metadata unverifiable")
            ident, slug, name = item.get("id"), item.get("slug"), item.get("name")
            if (
                type(ident) is not int
                or not 1 <= ident <= 9007199254740991
                or ident in seen
                or not isinstance(slug, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,99}", slug)
                or not isinstance(name, str)
                or not name.strip()
                or len(name.encode("utf-8")) > 256
                or any(ord(c) < 32 or ord(c) == 127 for c in name)
                or item.get("permission") not in ("pull", "triage", "push", "maintain", "admin")
                or (
                    item.get("privacy") is not None
                    and item.get("privacy") not in ("closed", "secret")
                )
            ):
                raise RelayGitHubError(502, "team metadata unverifiable")
            self._metadata_name(slug, 100)
            self._metadata_name(name, 256)
            seen.add(ident)
            teams.append({k: item.get(k) for k in ("id", "slug", "name", "permission", "privacy")})
        return {"teams": teams, "page": page, "has_more": len(teams) == limit}

    def wf_repo_hooks(self, repo, args):
        _only(args, ("repo", "per_page", "page"))
        limit = _page(args)
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        data = self._get(f"/repos/{repo}/hooks?per_page={limit}&page={page}")
        if not isinstance(data, list) or len(data) > limit:
            raise RelayGitHubError(502, "hook page unverifiable")
        hooks = []
        for item in data:
            config = item.get("config") if isinstance(item, dict) else None
            url = config.get("url") if isinstance(config, dict) else None
            events = item.get("events") if isinstance(item, dict) else None
            if (
                not isinstance(item, dict)
                or type(item.get("id")) is not int
                or item["id"] <= 0
                or not isinstance(item.get("name"), str)
                or not 1 <= len(item["name"]) <= 100
                or type(item.get("active")) is not bool
                or not isinstance(events, list)
                or len(events) > 50
                or not all(isinstance(e, str) and 1 <= len(e) <= 100 for e in events)
                or not isinstance(url, str)
                or len(url) > 2000
            ):
                raise RelayGitHubError(502, "hook metadata unverifiable")
            withheld = bool(
                find_secret(url) or self._provider_token_text(url) or _hook_url_carries_secret(url)
            )
            hooks.append(
                {
                    "id": item["id"],
                    "name": item["name"],
                    "active": item["active"],
                    "events": events,
                    "url": "<withheld: credential-shaped text>" if withheld else url,
                    "url_withheld": withheld,
                }
            )
        return {"hooks": hooks, "page": page, "has_more": len(hooks) == limit}

    def wf_deploy_keys(self, repo, args):
        _only(args, ("repo", "per_page", "page"))
        limit = _page(args)
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        data = self._get(f"/repos/{repo}/keys?per_page={limit}&page={page}")
        if not isinstance(data, list) or len(data) > limit:
            raise RelayGitHubError(502, "deploy key page unverifiable")
        keys = []
        for item in data:
            if (
                not isinstance(item, dict)
                or type(item.get("id")) is not int
                or item["id"] <= 0
                or not isinstance(item.get("title"), str)
                or len(item["title"]) > 200
                or not isinstance(item.get("key"), str)
                or not re.fullmatch(
                    r"(ssh-rsa|ssh-ed25519|ecdsa-sha2-nistp(?:256|384|521)"
                    r"|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com)"
                    r" [A-Za-z0-9+/=]{1,800}"
                    r"( [\x20-\x7e]{1,100})?",
                    item["key"],
                )
                or type(item.get("verified")) is not bool
                or type(item.get("read_only")) is not bool
            ):
                raise RelayGitHubError(502, "deploy key metadata unverifiable")
            keys.append(
                {
                    "id": item["id"],
                    "title": item["title"],
                    "verified": item["verified"],
                    "read_only": item["read_only"],
                    "key": item["key"],
                }
            )
        return {"deploy_keys": keys, "page": page, "has_more": len(keys) == limit}

    def wf_org_installations(self, repo, args):
        _only(args, ("repo",))
        owner = repo.split("/")[0]
        expected = self.policy.app_identity(self.seat)[0]
        # The own-App filter must cover the WHOLE organization list, not the
        # first page: scan bounded upstream pages and refuse when the list is
        # too large to filter completely, so a filtered count can never hide
        # an own-App installation on a later page.
        installs = []
        page = 0
        exhausted = False
        while not exhausted and page < 10:
            page += 1
            data = self._get(f"/orgs/{owner}/installations?per_page={MAX_PAGE}&page={page}")
            if (
                not isinstance(data, dict)
                or type(data.get("total_count")) is not int
                or data["total_count"] < 0
                or not isinstance(data.get("installations"), list)
                or len(data["installations"]) > MAX_PAGE
            ):
                raise RelayGitHubError(502, "organization installations unverifiable")
            for item in data["installations"]:
                account = item.get("account") if isinstance(item, dict) else None
                if (
                    not isinstance(item, dict)
                    or type(item.get("id")) is not int
                    or item["id"] <= 0
                    or not isinstance(item.get("app_slug"), str)
                    or not re.fullmatch(r"[a-z0-9-]{1,100}", item["app_slug"])
                    or not isinstance(account, dict)
                    or not isinstance(account.get("login"), str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}(?:\[bot\])?", account["login"])
                ):
                    raise RelayGitHubError(502, "organization installation unverifiable")
                if item["app_slug"] != expected:
                    continue
                installs.append(
                    {"id": item["id"], "app_slug": item["app_slug"], "account": account["login"]}
                )
            exhausted = page * MAX_PAGE >= data["total_count"]
        if not exhausted:
            raise Refused("organization installation list too large to filter safely")
        return {"installations": installs, "total_count": len(installs)}

    def wf_org_installation_audit(self, repo, args):
        _only(args, ("repo", "since", "until", "installation_id"))
        owner = repo.split("/")[0]
        target = args.get("installation_id")
        if target is not None and (type(target) is not int or not 0 < target <= 9007199254740991):
            raise Refused("installation_id must be a positive integer")
        since = args.get("since")
        until = args.get("until")
        for value in (since, until):
            if value is not None:
                if not isinstance(value, str) or not re.fullmatch(
                    r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value
                ):
                    raise Refused("audit window dates must be YYYY-MM-DD")
                try:
                    datetime.strptime(value, "%Y-%m-%d")
                except ValueError:
                    raise Refused("audit window dates must be real calendar dates") from None
        if since and until:
            if since > until:
                raise Refused("audit window since must not be later than until")
            window = f" created:{since}..{until}"
        elif since:
            window = f" created:>={since}"
        elif until:
            window = f" created:<={until}"
        else:
            window = ""
        events = []
        complete = True
        for action in _AUDIT_INSTALLATION_ACTIONS:
            phrase = f"action:{action}{window}"
            data = self._get(
                f"/orgs/{owner}/audit-log?per_page={MAX_PAGE}&phrase={quote(phrase, safe='')}"
            )
            if not isinstance(data, list) or len(data) > MAX_PAGE:
                raise RelayGitHubError(502, "organization audit log unverifiable")
            if len(data) == MAX_PAGE:
                # A full page can hide more matching events; the audit log's
                # Link-header cursor is not exposed by this client, so the
                # caller must treat a full page as an incomplete window.
                complete = False
            for item in data:
                if (
                    not isinstance(item, dict)
                    or item.get("action") not in _AUDIT_INSTALLATION_ACTIONS
                    or not isinstance(item.get("actor"), str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}(?:\[bot\])?", item["actor"])
                    or type(item.get("created_at")) is not int
                    or not 0 < item["created_at"] <= 9007199254740991
                    or ("org" in item and item["org"] != owner)
                ):
                    raise RelayGitHubError(502, "organization audit event unverifiable")
                bound = _installation_binding(item)
                if target is not None:
                    if bound is None:
                        # A filtered read that cannot bind an event to its
                        # installation must not pretend the absence of matches.
                        raise RelayGitHubError(
                            502,
                            "audit event installation binding unavailable; "
                            "filtered read unverifiable",
                        )
                    if bound != target:
                        continue
                event = {
                    "action": item["action"],
                    "actor": item["actor"],
                    "created_at": item["created_at"],
                }
                if bound is not None:
                    event["installation_id"] = bound
                events.append(event)
        events.sort(key=lambda event: event["created_at"], reverse=True)
        return {"events": events, "complete": complete}

    def _search_scope(self, owner):
        # Scope an org-wide search to the seat's own allowlist: an Org/* pattern
        # licenses org:, otherwise bounded repo: qualifiers, so a seat can never
        # pull results from repositories it may not name.
        wildcard = False
        exact = []
        for pattern in self.policy.repo_patterns(self.seat):
            if pattern.endswith("/*") and pattern[:-1] == owner + "/":
                wildcard = True
            elif pattern.startswith(owner + "/"):
                exact.append(pattern)
        if wildcard:
            return f"org:{owner}"
        if not exact or len(exact) > 20:
            raise Refused("seat repository scope cannot be expressed as a bounded search")
        return " ".join(f"repo:{name}" for name in sorted(exact))

    def _owner_list_bearer(self):
        """metadata:read token for the whole installation (seat tokens cover one repository).

        A minter without the owner-wide read keeps the seat's own token (the old
        one-repository answer, never cached). A mint that fails refuses the read.
        """
        elevation = getattr(self, "_elevation", None)
        minter = elevation[0] if elevation else None
        mint = getattr(minter, "token_for_owner_metadata", None)
        if mint is None:
            return self.bearer
        try:
            token, _ = mint(elevation[1], self.repo)
        except Exception as exc:
            # Fail fast: a partial one-repository answer must not pass for the
            # installation's list when the wide read was expected to work.
            # Only the secret-free revoke flag is carried, never the error text.
            suffix = "+revocation-failed" if getattr(exc, "revoke_failed", False) else ""
            raise Refused(
                "owner-wide repository listing unavailable: metadata token mint failed" + suffix
            ) from None
        if not token:
            raise Refused("owner-wide repository listing unavailable: metadata token mint failed")
        return token

    def _scan_installation_pages(self, wide):
        rows = []
        upstream_page = 0
        exhausted = False
        while not exhausted and upstream_page < 10:
            upstream_page += 1
            path = f"/installation/repositories?per_page={MAX_PAGE}&page={upstream_page}"
            data = (
                self._get(path)
                if wide == self.bearer
                else self.client._call("GET", path, None, bearer=wide)
            )
            if (
                not isinstance(data, dict)
                or type(data.get("total_count")) is not int
                or data["total_count"] < 0
                or not isinstance(data.get("repositories"), list)
                or len(data["repositories"]) > MAX_PAGE
            ):
                raise RelayGitHubError(502, "repository page unverifiable")
            for item in data["repositories"]:
                branch = item.get("default_branch") if isinstance(item, dict) else None
                if branch is None:
                    branch = ""
                if (
                    not isinstance(item, dict)
                    or type(item.get("id")) is not int
                    or item["id"] <= 0
                    or not isinstance(item.get("full_name"), str)
                    or not _REPO.fullmatch(item["full_name"])
                    or type(item.get("private")) is not bool
                    or not isinstance(branch, str)
                    or (branch != "" and not _REF.fullmatch(branch))
                ):
                    raise RelayGitHubError(502, "repository metadata unverifiable")
                rows.append(
                    {
                        "id": item["id"],
                        "full_name": item["full_name"],
                        "private": item["private"],
                        "default_branch": branch,
                    }
                )
            exhausted = upstream_page * MAX_PAGE >= data["total_count"]
        if not exhausted:
            raise Refused("installation too large to filter to the seat's repositories")
        return rows

    def _installation_repositories(self):
        # One bounded scan of the installation's pages, cached briefly per
        # installation (see _INSTALLATION_REPOS_CACHE). Validation is unchanged
        # and still fails closed; the seat filter runs per call in wf_repo_list.
        now = time.monotonic()
        key = hashlib.sha256(self.bearer.encode("utf-8")).hexdigest()
        with _INSTALLATION_REPOS_CACHE_LOCK:
            entry = _INSTALLATION_REPOS_CACHE.get(key)
        if entry is not None and now - entry[0] < _INSTALLATION_REPOS_TTL_S:
            return entry[1]
        wide = self._owner_list_bearer()
        scan_error = None
        rows = []
        try:
            rows = self._scan_installation_pages(wide)
        except BaseException as exc:  # revoke even on interrupts, then re-raise
            scan_error = exc
        if wide != self.bearer:
            try:
                revoked = bool(self._elevation[0].revoke_installation_token(wide))
            except Exception:
                revoked = False
            if not revoked and scan_error is None:
                raise Refused("owner-wide token revocation failed+revocation-failed")
            if not revoked and scan_error is not None:
                # Keep the primary error, flag the cleanup failure beside it.
                try:
                    scan_error.revoke_failed = True
                except Exception:
                    pass
        if scan_error is not None:
            # The scan's own failure is the answer; a failed revoke never hides it.
            raise scan_error
        if wide == self.bearer:
            # Seat-token scan (minter without the owner-wide read): a one-repo
            # view is never cached as the installation's answer.
            return rows
        with _INSTALLATION_REPOS_CACHE_LOCK:
            stale = [
                k
                for k, (at, _) in _INSTALLATION_REPOS_CACHE.items()
                if now - at >= _INSTALLATION_REPOS_TTL_S
            ]
            for k in stale:
                del _INSTALLATION_REPOS_CACHE[k]
            _INSTALLATION_REPOS_CACHE[key] = (now, rows)
        return rows

    def wf_repo_list(self, repo, args):
        _only(args, ("repo", "per_page", "page"))
        limit = _page(args)
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        # Org-wide read, but the seat sees only repositories its allowlist
        # names: paginate over the policy-filtered stream, so an installation
        # covering other repositories discloses nothing about them.
        allowed = [
            item
            for item in self._installation_repositories()
            if self.policy.repo_allowed(self.seat, item["full_name"])
        ]
        items = allowed[(page - 1) * limit : page * limit]
        return {
            "repositories": items,
            "total_count": len(allowed),
            "page": page,
            "has_more": page * limit < len(allowed),
        }

    def wf_pr_search(self, repo, args):
        _only(args, ("repo", "state", "per_page", "page"))
        owner = repo.split("/")[0]
        state = _enum(args, "state", ("open", "closed", "all"), "open")
        limit = _page(args)
        page = _int(args, "page", 1, 20) if "page" in args else 1
        scope = self._search_scope(owner)
        q = f"{scope} type:pr" + ("" if state == "all" else f" state:{state}")
        data = self._get(f"/search/issues?q={quote(q, safe='')}&per_page={limit}&page={page}")
        if (
            not isinstance(data, dict)
            or type(data.get("total_count")) is not int
            or data["total_count"] < 0
            or type(data.get("incomplete_results")) is not bool
            or not isinstance(data.get("items"), list)
            or len(data["items"]) > limit
        ):
            raise RelayGitHubError(502, "pull request search unverifiable")
        prs = []
        for item in data["items"]:
            repo_url = item.get("repository_url") if isinstance(item, dict) else None
            full = repo_url.rsplit("/repos/", 1)[-1] if isinstance(repo_url, str) else None
            if (
                not isinstance(item, dict)
                or "pull_request" not in item
                or type(item.get("number")) is not int
                or item["number"] <= 0
                or not isinstance(item.get("title"), str)
                or len(item["title"]) > 512
                or item.get("state") not in ("open", "closed")
                or type(item.get("draft")) is not bool
                or not isinstance(item.get("updated_at"), str)
                or len(item["updated_at"]) > 40
                or not isinstance(item.get("html_url"), str)
                or len(item["html_url"]) > 2000
                or not full
                or not _REPO.fullmatch(full)
            ):
                raise RelayGitHubError(502, "pull request search item unverifiable")
            if not self.policy.repo_allowed(self.seat, full):
                raise RelayGitHubError(502, "pull request search escaped seat scope")
            prs.append(
                {
                    "number": item["number"],
                    "repo": full,
                    "title": item["title"],
                    "state": item["state"],
                    "draft": item["draft"],
                    "updated_at": item["updated_at"],
                    "html_url": item["html_url"],
                }
            )
        return {
            "pull_requests": prs,
            "total_count": data["total_count"],
            "complete": not data["incomplete_results"],
            "page": page,
        }

    def wf_issue_list(self, repo, args):
        _only(args, ("repo", "state", "per_page", "labels", "page"))
        state = _enum(args, "state", ("open", "closed", "all"), "open")
        # GitHub's issues page mixes pull requests in; they are filtered out
        # below, so a pull-request-heavy page can hold no issues at all. The
        # optional page argument lets a caller page past such a page instead
        # of reading the empty result as "this repo has no issues".
        page = _int(args, "page", 1, 100) if "page" in args else 1
        path = f"/repos/{repo}/issues?state={state}&per_page={_page(args)}&page={page}"
        if "labels" in args:
            labels = args["labels"]
            if not isinstance(labels, str):
                raise Refused("invalid labels")
            parts = [p.strip() for p in labels.split(",")]
            if (
                not parts
                or len(parts) > 10
                or any(
                    not 1 <= len(p) <= 100 or any(ord(ch) < 32 or ord(ch) == 127 for ch in p)
                    for p in parts
                )
            ):
                raise Refused("invalid labels")
            path += "&labels=" + ",".join(quote(p, safe="") for p in parts)
        data = _arr(self._get(path))
        return {
            "issues": [
                self._issue_summary(x)
                for x in data[:MAX_PROJECT]
                if not isinstance(x, dict) or "pull_request" not in x
            ],
            "complete": False,
        }

    def wf_issue_get(self, repo, args):
        _only(args, ("repo", "number"))
        number = _int(args, "number")
        data = self._get(f"/repos/{repo}/issues/{number}")
        issue = self._issue_summary(data)
        body = data.get("body")
        if body is None:
            body = ""
        if not isinstance(body, str) or "\x00" in body:
            raise RelayGitHubError(502, "issue body unverifiable")
        try:
            body_size = len(body.encode("utf-8"))
        except UnicodeEncodeError:
            raise RelayGitHubError(502, "issue body unverifiable") from None
        if body_size > 65536:
            raise Refused("issue body exceeds supported text size")
        withheld = bool(
            find_secret(body)
            or re.search(
                PROVIDER_PATTERN + "|xox[baprs]-[A-Za-z0-9-]{20,}|AKIA[0-9A-Z]{16}",
                body,
            )
        )
        issue["body"] = "<withheld: credential-shaped text>" if withheld else body
        issue["body_withheld"] = withheld
        return {"issue": issue}

    def wf_issue_create(self, repo, args):
        _only(args, ("repo", "title", "body"))
        title = self._issue_text(args, "title")
        body = self._issue_text(args, "body")
        result = self.client._call(
            "POST",
            f"/repos/{repo}/issues",
            {"title": title, "body": body},
            bearer=self.bearer,
        )
        try:
            summary = self._issue_summary(result)
            if (
                not isinstance(summary["number"], int)
                or isinstance(summary["number"], bool)
                or summary["state"] not in ("open", "closed")
            ):
                raise Refused("unexpected issue response")
        except (Refused, KeyError, TypeError) as exc:
            raise WriteOutcomeUnknown("issue write outcome unverifiable") from exc
        return {"issue": summary}

    def _issue_before_write(self, repo, number, user_fallback=False):
        # Only this GET is caught.  No upstream write has been attempted here.
        # Existing held UNKNOWN rows are never cleared or reclassified.
        # Transient matches Relay.handle's classification (transport/timeout,
        # 408, 5xx):  any of them must release the key, never hold it unknown.
        get = (lambda p: self._issues_get(repo, p)) if user_fallback else self._get
        try:
            data = get(f"/repos/{repo}/issues/{number}")
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable("issue pre-read unavailable; no write attempted") from None
            raise
        return self._issue_summary(data)

    def wf_issue_milestone_set(self, repo, args):
        """Set/remove an issue milestone only after exact issue and milestone pre-reads."""
        _only(args, ("repo", "number", "milestone_number"))
        number = _int(args, "number")
        value = _int(args, "milestone_number", 0, 1000000000000)
        milestone = None if value == 0 else value
        try:
            issue = self._get(f"/repos/{repo}/issues/{number}")
            if (
                not isinstance(issue, dict)
                or "pull_request" in issue
                or type(issue.get("number")) is not int
                or issue["number"] != number
                or type(issue.get("id")) is not int
                or issue["id"] <= 0
            ):
                raise Refused("exact issue identity not matched")
            if milestone is not None:
                target = self._get(f"/repos/{repo}/milestones/{milestone}")
                if (
                    not isinstance(target, dict)
                    or type(target.get("number")) is not int
                    or target["number"] != milestone
                    or type(target.get("id")) is not int
                    or target["id"] <= 0
                ):
                    raise Refused("exact milestone identity not matched")
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "milestone pre-read unavailable; no write attempted"
                ) from None
            raise
        result = self.client._call(
            "PATCH", f"/repos/{repo}/issues/{number}", {"milestone": milestone}, bearer=self.bearer
        )
        if (
            not isinstance(result, dict)
            or "pull_request" in result
            or type(result.get("number")) is not int
            or result["number"] != number
            or type(result.get("id")) is not int
            or result["id"] != issue["id"]
            or "milestone" not in result
        ):
            raise RelayGitHubError(502, "issue milestone receipt unverifiable")
        actual = result["milestone"]
        if milestone is None:
            if actual is not None:
                raise RelayGitHubError(502, "milestone removal receipt unverifiable")
        elif (
            not isinstance(actual, dict)
            or type(actual.get("number")) is not int
            or actual["number"] != milestone
            or type(actual.get("id")) is not int
            or actual["id"] != target["id"]
        ):
            raise RelayGitHubError(502, "milestone assignment receipt unverifiable")
        return {"issue_number": number, "milestone_number": milestone}

    def wf_issue_update(self, repo, args):
        _only(args, ("repo", "number", "title", "body", "state"))
        number = _int(args, "number")
        payload = {}
        for key in ("title", "body"):
            if key in args:
                payload[key] = self._issue_text(args, key)
        if "state" in args:
            payload["state"] = _enum(args, "state", ("open", "closed"))
        if not payload:
            raise Refused("issue update requires a change")
        # Read rejects PR targets.  This is not an atomic compare-and-swap claim.
        self._issue_before_write(repo, number)
        result = self.client._call(
            "PATCH", f"/repos/{repo}/issues/{number}", payload, bearer=self.bearer
        )
        try:
            summary = self._issue_summary(result)
            if (
                not isinstance(summary["number"], int)
                or isinstance(summary["number"], bool)
                or summary["state"] not in ("open", "closed")
            ):
                raise Refused("unexpected issue response")
        except (Refused, KeyError, TypeError) as exc:
            raise WriteOutcomeUnknown("issue write outcome unverifiable") from exc
        return {"issue": summary}

    def wf_issue_state_set(self, repo, args):
        """Set issue lifecycle state/reason with a closed, correlated numeric receipt."""
        _only(args, ("repo", "number", "state", "reason"))
        number = _int(args, "number")
        state = _enum(args, "state", ("open", "closed"))
        reason = _enum(args, "reason", ("completed", "not_planned", "duplicate", "reopened"))
        if (state == "open") != (reason == "reopened"):
            raise Refused("issue state/reason mismatch")
        try:
            issue = self._get(f"/repos/{repo}/issues/{number}")
            if (
                not isinstance(issue, dict)
                or "pull_request" in issue
                or type(issue.get("number")) is not int
                or issue["number"] != number
                or type(issue.get("id")) is not int
                or issue["id"] <= 0
                or issue.get("state") not in ("open", "closed")
            ):
                raise Refused("exact issue identity not matched")
            if issue["state"] == state:
                # An issue that was never closed carries a null state_reason, and
                # "reopened" is the only reason open accepts, so an open issue
                # already satisfies the request whatever its stored reason is.
                if state != "open" and issue.get("state_reason") != reason:
                    raise Refused("provider ignores state_reason unless state changes")
                return {"issue_number": number, "state": state, "reason": reason}
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable("issue pre-read unavailable; no write attempted") from None
            raise
        result = self.client._call(
            "PATCH",
            f"/repos/{repo}/issues/{number}",
            {"state": state, "state_reason": reason},
            bearer=self.bearer,
        )
        if (
            not isinstance(result, dict)
            or "pull_request" in result
            or type(result.get("number")) is not int
            or result["number"] != number
            or type(result.get("id")) is not int
            or result["id"] != issue["id"]
            or result.get("state") != state
            or result.get("state_reason") != reason
        ):
            raise RelayGitHubError(502, "issue state receipt unverifiable")
        return {"issue_number": number, "state": state, "reason": reason}

    def wf_issue_comment(self, repo, args):
        _only(args, ("repo", "number", "body"))
        number = _int(args, "number")
        body = self._issue_text(args, "body")
        self._issue_before_write(repo, number, user_fallback=True)
        try:
            result = self.client._call(
                "POST",
                f"/repos/{repo}/issues/{number}/comments",
                {"body": body},
                bearer=self.bearer,
            )
        except RelayGitHubError as exc:
            if exc.status != 403:
                raise
            # Owner direction 2026-12-04:  a private-repo 403 posts under the
            # owner account instead, with the seat's bracketed tag guaranteed
            # by the same convention titles use (additive, never stripped).
            # A generic 403 is never enough:  only a verified private
            # visibility read gates owner-identity use.
            if not self._private_repo_confirmed(repo):
                raise
            body, _tag_added = self.policy.apply_title_tag(self.seat, body)
            result = self.client._call(
                "POST",
                f"/repos/{repo}/issues/{number}/comments",
                {"body": body},
                bearer=self._issues_bearer(),
            )
        if (
            not isinstance(result, dict)
            or isinstance(result.get("id"), bool)
            or not isinstance(result.get("id"), int)
        ):
            raise WriteOutcomeUnknown("issue comment outcome unverifiable")
        return {"comment": {k: result.get(k) for k in ("id", "html_url")}}

    # Owner direction 2026-12-04:  since ~2026-12-02 GitHub refuses App
    # installation tokens on issues-scoped endpoints for private repositories
    # only - public repos, every other permission class and the owner user
    # token all still pass.  Comments on private repos go out under the owner
    # account, keeping the seat's bracketed tag in the body.  The fallback
    # fires only on an upstream 403, so a GitHub fix restores the App path
    # unchanged and any other failure keeps its original classification.
    # Omitting the bearer sends the owner token the client was built with; an
    # empty-string bearer there still fails closed.
    def _issues_bearer(self):
        """Bearer for the issues fallback:  the classic-scope owner token when
        provisioned on the client (issues_fallback_token), else None, which
        sends the client's default owner token."""
        return getattr(self.client, "issues_fallback_token", None)

    def _private_repo_confirmed(self, repo):
        """True only on a verified private visibility read.

        Owner-identity fallback must never hinge on a generic 403:  the repo
        visibility is read with the fallback bearer, and only an explicit
        private=true confirms it.  A failed read or a public or malformed
        answer is not confirmation.
        """
        try:
            data = self.client._call("GET", f"/repos/{repo}", None, bearer=self._issues_bearer())
        except RelayGitHubError:
            return False
        return type(data.get("private")) is bool and data["private"]

    def _issues_get(self, repo, path):
        """Issues-scoped GET, retried once under the owner token on a 403,
        and only after the repository confirms private visibility."""
        try:
            return self._get(path)
        except RelayGitHubError as exc:
            if exc.status != 403:
                raise
            if not self._private_repo_confirmed(repo):
                raise
            return self.client._call("GET", path, None, bearer=self._issues_bearer())

    @staticmethod
    def _environment_name(args):
        name = args.get("name")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._/-]{0,99}", name)
            or any(x in (".", "..", "") for x in name.split("/"))
            or find_secret(name)
        ):
            raise Refused("invalid environment name")
        return name

    @staticmethod
    def _environment_summary(data, expected=None):
        if (
            not isinstance(data, dict)
            or type(data.get("id")) is not int
            or data["id"] < 1
            or not isinstance(data.get("name"), str)
            or len(data["name"].encode("utf-8")) > 255
            or not data["name"]
            or (expected is not None and data["name"] != expected)
            or any(
                not isinstance(data.get(k), str) or len(data[k]) > 100
                for k in ("created_at", "updated_at")
            )
        ):
            raise RelayGitHubError(502, "environment receipt unverifiable")
        if find_secret(data["name"]):
            raise Refused("environment name contains credential pattern")
        # Optional protection fields are NOT invented as empty/disabled when absent.
        rules = data.get("protection_rules")
        types = None
        if rules is not None:
            if (
                not isinstance(rules, list)
                or len(rules) > 20
                or any(
                    not isinstance(x, dict)
                    or not isinstance(x.get("type"), str)
                    or not 1 <= len(x["type"]) <= 100
                    for x in rules
                )
            ):
                raise RelayGitHubError(502, "environment protection summary unverifiable")
            types = [x["type"] for x in rules]
        policy = data.get("deployment_branch_policy")
        if policy is not None:
            if not isinstance(policy, dict) or any(
                type(policy.get(k)) is not bool
                for k in ("protected_branches", "custom_branch_policies")
            ):
                raise RelayGitHubError(502, "environment branch policy unverifiable")
            policy = {k: policy[k] for k in ("protected_branches", "custom_branch_policies")}
        return {
            **{k: data[k] for k in ("id", "name", "created_at", "updated_at")},
            "protection_rule_types": types,
            "deployment_branch_policy": policy,
        }

    def wf_environments(self, repo, args):
        _only(args, ("repo", "per_page", "page"))
        limit = _page(args)
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        data = self._get(f"/repos/{repo}/environments?per_page={limit}&page={page}")
        if (
            not isinstance(data, dict)
            or type(data.get("total_count")) is not int
            or data["total_count"] < 0
            or not isinstance(data.get("environments"), list)
        ):
            raise RelayGitHubError(502, "environments page unverifiable")
        return {
            "environments": [self._environment_summary(x) for x in data["environments"][:limit]],
            "total_count": data["total_count"],
            "page": page,
            "has_more": page * limit < data["total_count"],
        }

    def wf_environment_get(self, repo, args):
        _only(args, ("repo", "name"))
        name = self._environment_name(args)
        return {
            "environment": self._environment_summary(
                self._get(f"/repos/{repo}/environments/{quote(name, safe='')}"), name
            )
        }

    @staticmethod
    def _variable_name(args):
        name = args.get("name")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,99}", name)
            or name.startswith("GITHUB_")
        ):
            raise Refused("invalid variable name")
        return name

    @staticmethod
    def _variable_value(args):
        value = args.get("value")
        try:
            length = len(value.encode("utf-8")) if isinstance(value, str) else None
        except UnicodeEncodeError:
            raise Refused("invalid or secret variable value; this is not a secrets API") from None
        if not isinstance(value, str) or length > 8192 or "\x00" in value or find_secret(value):
            raise Refused("invalid or secret variable value; this is not a secrets API")
        return value

    @staticmethod
    def _variable_receipt(data, name=None):
        value = data.get("value") if isinstance(data, dict) else None
        try:
            length = len(value.encode("utf-8")) if isinstance(value, str) else None
        except UnicodeEncodeError:
            raise RelayGitHubError(502, "variable receipt unverifiable") from None
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("name"), str)
            or not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,99}", data["name"])
            or (name is not None and data["name"] != name)
            or not isinstance(data.get("value"), str)
            or length > 8192
            or any(
                not isinstance(data.get(k), str) or len(data[k]) > 100
                for k in ("created_at", "updated_at")
            )
        ):
            raise RelayGitHubError(502, "variable receipt unverifiable")
        if find_secret(data["name"]) or find_secret(data["value"]):
            raise Refused("variable contains a credential pattern")
        return {k: data[k] for k in ("name", "value", "created_at", "updated_at")}

    def wf_repo_variables(self, repo, args):
        _only(args, ("repo", "per_page", "page"))
        limit = _page(args)
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        data = self._get(f"/repos/{repo}/actions/variables?per_page={limit}&page={page}")
        if (
            not isinstance(data, dict)
            or type(data.get("total_count")) is not int
            or data["total_count"] < 0
            or not isinstance(data.get("variables"), list)
            or len(data["variables"]) > limit
        ):
            raise RelayGitHubError(502, "variables page unverifiable")
        return {
            "variables": [self._variable_receipt(x) for x in data["variables"]],
            "total_count": data["total_count"],
            "page": page,
        }

    def wf_repo_variable_get(self, repo, args):
        _only(args, ("repo", "name"))
        name = self._variable_name(args)
        return {
            "variable": self._variable_receipt(
                self._get(f"/repos/{repo}/actions/variables/{name}"), name
            )
        }

    def wf_repo_variable_create(self, repo, args):
        _only(args, ("repo", "name", "value"))
        name = self._variable_name(args)
        value = self._variable_value(args)
        receipt = self.client._call(
            "POST",
            f"/repos/{repo}/actions/variables",
            {"name": name, "value": value},
            bearer=self.bearer,
            expected_status=201,
            allow_empty_object=True,
        )
        if receipt != {}:
            raise RelayGitHubError(502, "unexpected variable create receipt")
        return {"completed": True, "name": name}

    def wf_repo_variable_update(self, repo, args):
        _only(args, ("repo", "name", "value"))
        name = self._variable_name(args)
        value = self._variable_value(args)
        self.client._call(
            "PATCH",
            f"/repos/{repo}/actions/variables/{name}",
            {"value": value},
            bearer=self.bearer,
            expected_status=204,
        )
        return {"completed": True, "name": name}

    def wf_repo_variable_delete(self, repo, args):
        _only(args, ("repo", "name"))
        name = self._variable_name(args)
        try:
            self.client._call(
                "DELETE",
                f"/repos/{repo}/actions/variables/{name}",
                None,
                bearer=self.bearer,
                expected_status=204,
            )
        except RelayGitHubError as exc:
            if exc.status != 404:
                raise
            # A hidden or missing repo also returns 404.  Verify this exact repo
            # before treating a missing variable as the desired absent state.
            repository = self._get(f"/repos/{repo}")
            if (
                not isinstance(repository, dict)
                or type(repository.get("id")) is not int
                or repository["id"] <= 0
                or not isinstance(repository.get("full_name"), str)
                or repository["full_name"].lower() != repo.lower()
            ):
                raise RelayGitHubError(502, "variable repository receipt unverifiable")
        return {"completed": True, "name": name}

    @staticmethod
    def _relation_issue(data):
        if (
            not isinstance(data, dict)
            or "pull_request" in data
            or type(data.get("id")) is not int
            or not 1 <= data["id"] <= 9007199254740991
            or type(data.get("number")) is not int
            or not 1 <= data["number"] <= 9007199254740991
            or not isinstance(data.get("title"), str)
            or len(data["title"].encode("utf-8")) > 4096
            or data.get("state") not in ("open", "closed")
        ):
            raise RelayGitHubError(502, "issue relation receipt unverifiable")
        title = data["title"]
        if find_secret(title) or re.search(PROVIDER_PATTERN, title):
            title = "<withheld: credential-shaped title>"
        url = data.get("repository_url")
        bound = None
        if isinstance(url, str):
            parsed = urlsplit(url)
            candidate = parsed.path.removeprefix("/repos/")
            if (
                parsed.scheme == "https"
                and parsed.netloc == "api.github.com"
                and parsed.path.startswith("/repos/")
                and not parsed.query
                and not parsed.fragment
                and _REPO.fullmatch(candidate)
            ):
                if find_secret(candidate) or re.search(PROVIDER_PATTERN, candidate):
                    raise RelayGitHubError(502, "issue relation receipt unverifiable")
                bound = candidate
        return {**{k: data[k] for k in ("id", "number", "state")}, "title": title, "repo": bound}

    def _relation_read(self, repo, args, suffix, single=False):
        _only(args, ("repo", "number") if single else ("repo", "number", "per_page", "page"))
        number = _int(args, "number")
        page = 1 if single else (_int(args, "page", 1, 1000) if "page" in args else 1)
        limit = 1 if single else _page(args)
        query = "" if single else f"?per_page={limit}&page={page}"
        data = self._get(f"/repos/{repo}/issues/{number}/{suffix}{query}")

        def scoped(value):
            issue = self._relation_issue(value)
            if issue["repo"] is None or issue["repo"].casefold() != repo.casefold():
                raise Refused("relation repository is outside or unverifiable in authorized scope")
            return issue

        if single:
            return {"issue": scoped(data)}
        if not isinstance(data, list):
            raise RelayGitHubError(502, "issue relations page unverifiable")
        return {
            "issues": [scoped(x) for x in data[:limit]],
            "page": page,
            "has_more": len(data) >= limit,
        }

    def wf_issue_parent(self, repo, args):
        _only(args, ("repo", "number"))
        return self._relation_read(repo, args, "parent", True)

    def wf_issue_subissues(self, repo, args):
        _only(args, ("repo", "number", "per_page", "page"))
        return self._relation_read(repo, args, "sub_issues")

    def wf_issue_blocked_by(self, repo, args):
        _only(args, ("repo", "number", "per_page", "page"))
        return self._relation_read(repo, args, "dependencies/blocked_by")

    def wf_issue_blocking(self, repo, args):
        _only(args, ("repo", "number", "per_page", "page"))
        return self._relation_read(repo, args, "dependencies/blocking")

    @staticmethod
    def _issue_event(data, timeline=False):
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("event"), str)
            or not re.fullmatch(r"[a-z][a-z_-]{0,79}", data["event"])
        ):
            raise RelayGitHubError(502, "issue event receipt unverifiable")
        event_id = data.get("id")
        created = data.get("created_at")
        commit = data.get("commit_id")
        if (
            ((not timeline or event_id is not None) and (type(event_id) is not int or event_id < 1))
            or (
                created is not None
                and (not isinstance(created, str) or len(created) > 100 or find_secret(created))
            )
            or (commit is not None and (not isinstance(commit, str) or not _SHA.fullmatch(commit)))
        ):
            raise RelayGitHubError(502, "issue event metadata unverifiable")
        actor = data.get("actor")
        actor_out = None
        if actor is not None:
            if (
                not isinstance(actor, dict)
                or not isinstance(actor.get("login"), str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}(?:\[bot\])?", actor["login"])
                or find_secret(actor["login"])
                or _ACTOR_CREDENTIAL_SHAPE.search(actor["login"])
                or type(actor.get("id")) is not int
                or actor["id"] < 1
                or actor.get("type") not in ("User", "Bot", "Organization", "Mannequin")
            ):
                raise RelayGitHubError(502, "issue event metadata unverifiable")
            actor_out = {"login": actor["login"], "id": actor["id"], "type": actor["type"]}
        return {
            "id": event_id,
            "event": data["event"],
            "created_at": created,
            "commit_id": commit,
            "actor": actor_out,
        }

    def _issue_history(self, repo, args, timeline=False):
        _only(args, ("repo", "number", "per_page", "page"))
        number = _int(args, "number")
        limit = _page(args)
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        suffix = "timeline" if timeline else "events"
        data = self._issues_get(
            repo, f"/repos/{repo}/issues/{number}/{suffix}?per_page={limit}&page={page}"
        )
        if not isinstance(data, list):
            raise RelayGitHubError(502, "issue history page unverifiable")
        # The raw page is GitHub's (comment bodies, commit objects) and is projected down to
        # metadata below, so only its structure is bounded here;  the client already capped its bytes.
        _bound_read_json(data, max_bytes=None)
        return {
            "events": [self._issue_event(x, timeline=timeline) for x in data[:limit]],
            "page": page,
            "has_more": len(data) >= limit,
        }

    def wf_issue_events(self, repo, args):
        _only(args, ("repo", "number", "per_page", "page"))
        return self._issue_history(repo, args)

    def wf_issue_timeline(self, repo, args):
        _only(args, ("repo", "number", "per_page", "page"))
        return self._issue_history(repo, args, True)

    def _dependency_target(self, repo, number):
        # Before either mutation. A missing/unverifiable read is not a write.
        try:
            data = self._get(f"/repos/{repo}/issues/{number}")
        except RelayGitHubError as exc:
            if exc.status == 0 or exc.status == 408 or exc.status >= 500:
                raise PreReadUnavailable("dependency issue preread unavailable") from None
            raise
        try:
            item = self._relation_issue(data)
        except RelayGitHubError:
            raise Refused("dependency issue preread receipt unverifiable") from None
        if not item["repo"] or item["repo"].lower() != repo.lower() or item["number"] != number:
            raise Refused("dependency issue repository or number mismatch")
        return item

    def _dependency_write(self, repo, args, remove=False):
        _only(args, ("repo", "number", "blocker_number"))
        number = _int(args, "number")
        blocker_number = _int(args, "blocker_number")
        if number == blocker_number:
            raise Refused("self dependency refused")
        issue = self._dependency_target(repo, number)
        blocker = self._dependency_target(repo, blocker_number)
        if issue["id"] == blocker["id"]:
            raise Refused("duplicate dependency identity")
        path = f"/repos/{repo}/issues/{number}/dependencies/blocked_by"
        try:
            result = self.client._call(
                "DELETE" if remove else "POST",
                path + f"/{blocker['id']}" if remove else path,
                None if remove else {"issue_id": blocker["id"]},
                bearer=self.bearer,
            )
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise RelayGitHubError(502, "dependency write outcome unverifiable") from None
            raise
        if remove:
            # GitHub answers the blocked_by DELETE with 204 No Content: there is no
            # receipt body to verify.  The two validated pre-reads are the evidence.
            return {
                "completed": True,
                "number": number,
                "blocker_number": blocker_number,
                "blocking": not remove,
            }
        # The 201 add answers with an issue body: it may identify either
        # participant, never an arbitrary third issue.
        try:
            receipt = self._relation_issue(result)
        except (Refused, TypeError, KeyError, RelayGitHubError):
            raise RelayGitHubError(502, "dependency write receipt unverifiable") from None
        expected = {issue["id"]: number, blocker["id"]: blocker_number}
        if (
            not receipt["repo"]
            or receipt["repo"].lower() != repo.lower()
            or expected.get(receipt["id"]) != receipt["number"]
        ):
            raise RelayGitHubError(502, "dependency write receipt identity mismatch")
        return {
            "completed": True,
            "number": number,
            "blocker_number": blocker_number,
            "blocking": not remove,
        }

    def wf_issue_dependency_add(self, repo, args):
        _only(args, ("repo", "number", "blocker_number"))
        return self._dependency_write(repo, args)

    def wf_issue_dependency_remove(self, repo, args):
        _only(args, ("repo", "number", "blocker_number"))
        return self._dependency_write(repo, args, True)

    def _asset_summary(self, data):
        if (
            not isinstance(data, dict)
            or isinstance(data.get("id"), bool)
            or not isinstance(data.get("id"), int)
            or data["id"] < 1
        ):
            raise RelayGitHubError(502, "invalid release asset summary")
        if (
            not isinstance(data.get("name"), str)
            or not 1 <= len(data["name"]) <= 255
            or data.get("state") not in ("uploaded", "open", "starter")
        ):
            raise RelayGitHubError(502, "invalid release asset summary")
        if (
            isinstance(data.get("size"), bool)
            or not isinstance(data.get("size"), int)
            or data["size"] < 0
        ):
            raise RelayGitHubError(502, "invalid release asset size")
        return {
            k: data.get(k)
            for k in (
                "id",
                "name",
                "state",
                "size",
                "content_type",
                "digest",
                "browser_download_url",
            )
        }

    def wf_release_assets(self, repo, args):
        _only(args, ("repo", "release_id", "per_page"))
        release_id, page = _int(args, "release_id"), _page(args)
        data = self._get(f"/repos/{repo}/releases/{release_id}/assets?per_page={page}")
        if not isinstance(data, list) or len(data) > page:
            raise RelayGitHubError(502, "invalid release asset list")
        return {
            "assets": [self._asset_summary(x) for x in data],
            "complete": len(data) < page,
        }

    def wf_release_asset_get(self, repo, args):
        _only(args, ("repo", "asset_id"))
        asset_id = _int(args, "asset_id")
        data = self._asset_summary(self._get(f"/repos/{repo}/releases/assets/{asset_id}"))
        if data["id"] != asset_id:
            raise RelayGitHubError(502, "release asset identity mismatch")
        return {"asset": data}

    def wf_release_asset_upload(self, repo, args):
        _only(args, ("repo", "release_id", "name", "content_b64"))
        release_id = _int(args, "release_id")
        name = args.get("name")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", name)
            or name.endswith(".")
        ):
            raise Refused("invalid asset name")
        encoded = args.get("content_b64")
        if not isinstance(encoded, str) or not 1 <= len(encoded) <= 43692:
            raise Refused("invalid asset content")
        try:
            content = base64.b64decode(encoded, validate=True)
            text = content.decode("utf-8")
        except (ValueError, UnicodeError, binascii.Error):
            raise Refused("asset must be bounded UTF-8 text") from None
        if (
            not 1 <= len(content) <= 32768
            or "\x00" in text
            or (file_content_scan_enabled() and find_secret(text))
        ):
            raise Refused("invalid asset content")
        if any(k and k.encode() in content for k in self.loaded_known):
            raise Refused("invalid asset content")
        # Text-only slice avoids disguising credentials inside opaque binary archives.
        try:
            release = _obj(self._get(f"/repos/{repo}/releases/{release_id}"))
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "release pre-read unavailable; no write attempted"
                ) from None
            raise
        if (
            release.get("id") != release_id
            or isinstance(release.get("id"), bool)
            or release.get("upload_url")
            != f"https://uploads.github.com/repos/{repo}/releases/{release_id}/assets{{?name,label}}"
        ):
            raise Refused("release upload destination unverifiable")
        data = self._asset_summary(
            self.client.upload_release_asset(repo, release_id, name, content, self.bearer)
        )
        if data["name"] != name or data["state"] != "uploaded" or data["size"] != len(content):
            raise RelayGitHubError(502, "release asset upload outcome unverifiable")
        return {"asset": data}

    def wf_release_asset_upload_binary(self, repo, args):
        _only(args, ("repo", "release_id", "name", "content_b64"))
        release_id = _int(args, "release_id")
        name = args.get("name")
        if (
            not isinstance(name, str)
            or not _ASSET_NAME.fullmatch(name)
            or name.endswith(".")
            or find_secret(name)
        ):
            raise Refused("invalid asset name")
        encoded = args.get("content_b64")
        if not isinstance(encoded, str) or not 1 <= len(encoded) <= MAX_BINARY_ASSET_B64:
            raise Refused("invalid asset content")
        try:
            content = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise Refused("asset must be valid base64") from None
        if not 1 <= len(content) <= MAX_BINARY_ASSET:
            raise Refused("invalid asset content")
        if any(k and k.encode() in content for k in self.loaded_known):
            raise Refused("invalid asset content")
        _scan_asset_bytes(content)
        try:
            release = _obj(self._get(f"/repos/{repo}/releases/{release_id}"))
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "release pre-read unavailable; no write attempted"
                ) from None
            raise
        if (
            release.get("id") != release_id
            or isinstance(release.get("id"), bool)
            or release.get("upload_url")
            != f"https://uploads.github.com/repos/{repo}/releases/{release_id}/assets{{?name,label}}"
        ):
            raise Refused("release upload destination unverifiable")
        data = self._asset_summary(
            self.client.upload_release_asset(
                repo, release_id, name, content, self.bearer, MAX_BINARY_ASSET
            )
        )
        if data["name"] != name or data["state"] != "uploaded" or data["size"] != len(content):
            raise RelayGitHubError(502, "release asset upload outcome unverifiable")
        return {"asset": data}

    def _asset_preread(self, repo, asset_id, expected_name):
        try:
            data = self._asset_summary(self._get(f"/repos/{repo}/releases/assets/{asset_id}"))
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable("asset pre-read unavailable; no write attempted") from None
            raise
        if data["id"] != asset_id or data["name"] != expected_name:
            raise Refused("release asset does not match expected_name")
        return data

    def _expected_name(self, args):
        name = args.get("expected_name")
        if not isinstance(name, str) or not 1 <= len(name) <= 255 or "/" in name:
            raise Refused("invalid expected_name")
        return name

    def wf_release_asset_delete(self, repo, args):
        """Delete one asset by ID, only while its current name matches expected_name."""
        _only(args, ("repo", "asset_id", "expected_name"))
        asset_id, expected = _int(args, "asset_id"), self._expected_name(args)
        self._asset_preread(repo, asset_id, expected)
        result = self.client._call(
            "DELETE",
            f"/repos/{repo}/releases/assets/{asset_id}",
            None,
            bearer=self.bearer,
            expected_status=204,
        )
        if result != {}:
            raise RelayGitHubError(502, "release asset delete outcome unverifiable")
        return {"deleted": True, "asset_id": asset_id}

    def wf_release_asset_update(self, repo, args):
        """Rename or relabel one asset, fenced on its current name; never changes state."""
        _only(args, ("repo", "asset_id", "expected_name", "name", "label"))
        asset_id, expected = _int(args, "asset_id"), self._expected_name(args)
        patch = {}
        if "name" in args:
            name = args["name"]
            if (
                not isinstance(name, str)
                or not _ASSET_NAME.fullmatch(name)
                or name.endswith(".")
                or find_secret(name)
            ):
                raise Refused("invalid asset name")
            patch["name"] = name
        if "label" in args:
            label = args["label"]
            if (
                not isinstance(label, str)
                or len(label) > 255
                or find_secret(label)
                or any(ord(c) < 32 or ord(c) == 127 for c in label)
            ):
                raise Refused("invalid label")
            patch["label"] = label
        if not patch:
            raise Refused("name or label required")
        self._asset_preread(repo, asset_id, expected)
        receipt = self.client._call(
            "PATCH",
            f"/repos/{repo}/releases/assets/{asset_id}",
            patch,
            bearer=self.bearer,
        )
        data = self._asset_summary(receipt)
        if "label" in patch and receipt.get("label") != patch["label"]:
            raise RelayGitHubError(502, "release asset label update outcome unverifiable")
        if data["id"] != asset_id or data["name"] != patch.get("name", expected):
            raise RelayGitHubError(502, "release asset update outcome unverifiable")
        return {"asset": data}

    def _range(self, args):
        offset = _int(args, "offset", 0, 512 * 1024 * 1024) if "offset" in args else 0
        length = (
            _int(args, "length", 1, MAX_DOWNLOAD_CHUNK) if "length" in args else MAX_DOWNLOAD_CHUNK
        )
        return offset, length

    @staticmethod
    def _chunk_meta(offset, data, total):
        end = offset + len(data)
        complete = total is not None and end >= total
        return {
            "offset": offset,
            "next_offset": end,
            "total": total,
            "complete": complete if total is not None else len(data) == 0,
        }

    def _binary_chunk(self, path, args, key, accept="application/vnd.github+json"):
        offset, length = self._range(args)
        data, total = self.client.download_chunk(path, self.bearer, offset, length, accept)
        out = self._chunk_meta(offset, data, total)
        out[key] = base64.b64encode(data).decode("ascii")
        return out

    def wf_release_asset_download(self, repo, args):
        _only(args, ("repo", "asset_id", "offset", "length"))
        asset_id = _int(args, "asset_id")
        meta = self._asset_summary(self._get(f"/repos/{repo}/releases/assets/{asset_id}"))
        if meta["id"] != asset_id or meta["state"] != "uploaded":
            raise RelayGitHubError(502, "release asset not downloadable")
        out = self._binary_chunk(
            f"/repos/{repo}/releases/assets/{asset_id}",
            args,
            "content_b64",
            "application/octet-stream",
        )
        out["asset_id"] = asset_id
        if out["total"] is None:
            out["total"] = meta["size"]
            out["complete"] = out["next_offset"] >= meta["size"]
        return out

    def wf_artifact_download(self, repo, args):
        _only(args, ("repo", "artifact_id", "offset", "length"))
        artifact_id = _int(args, "artifact_id")
        meta = _obj(self._get(f"/repos/{repo}/actions/artifacts/{artifact_id}"))
        if (
            meta.get("id") != artifact_id
            or isinstance(meta.get("id"), bool)
            or meta.get("expired") is not False
        ):
            raise Refused("artifact missing or expired")
        out = self._binary_chunk(
            f"/repos/{repo}/actions/artifacts/{artifact_id}/zip", args, "content_b64"
        )
        out["artifact_id"] = artifact_id
        return out

    def wf_run_logs(self, repo, args):
        """Zip archive of a run's logs, as one bounded base64 byte range."""
        _only(args, ("repo", "run_id", "offset", "length"))
        run_id = _int(args, "run_id")
        out = self._binary_chunk(f"/repos/{repo}/actions/runs/{run_id}/logs", args, "content_b64")
        out["run_id"] = run_id
        return out

    def wf_job_log(self, repo, args):
        """One job's plain-text log as a bounded UTF-8 byte range (untrusted text).

        A page that reaches the end of the bytes on offer also carries the job's own state
        (AFC-1014)."""
        _only(args, ("repo", "job_id", "offset", "length"))
        job_id = _int(args, "job_id")
        offset, length = self._range(args)
        path = f"/repos/{repo}/actions/jobs/{job_id}/logs"
        span = min(length + 3, MAX_DOWNLOAD_CHUNK)
        data, total = self._log_chunk(path, offset, span)
        meta = self._text_range(job_id, offset, length, data, total)
        if not meta["complete"]:
            return meta
        # The page reached the end of the bytes on offer.  For a running job that is only the
        # end of its sealed pages, so the job's own state says whether the log ended here.
        status, conclusion = self._job_state(repo, job_id)
        meta.update(job_status=status, job_conclusion=conclusion, complete=False)
        if status != "completed":
            return meta
        # The job has finished.  It may have finished between the download and the job read, so
        # the bytes on offer may have grown since: read once more from where this page stopped
        # before saying the log ended here.
        more, total_now = self._log_chunk(path, meta["next_offset"], span)
        if total_now is not None:
            meta["total"] = total_now
        if not more and (total_now is None or meta["next_offset"] >= total_now):
            meta["complete"] = True
        elif meta["next_offset"] == offset:
            # This read brought nothing and the finished log has grown: serve what arrived now.
            meta = self._text_range(job_id, offset, length, more, total_now)
            meta.update(job_status=status, job_conclusion=conclusion, complete=False)
        return meta

    def _log_chunk(self, path, offset, length):
        """One ranged read of a job log.

        The download host refuses a range that starts at the end of the bytes on offer (416).
        For a log that only says there is nothing more to read yet, which is where a poll of a
        running job and the confirming read of a finished one both start, and where an empty
        log starts too (AFC-1105)."""
        try:
            return self.client.download_chunk(path, self.bearer, offset, length)
        except RangeNotSatisfiable as exc:
            return b"", exc.total

    def _text_range(self, job_id, offset, length, data, total):
        """One page of a job log: at most `length` bytes from `offset`, cut on a UTF-8 boundary.

        A little past the bound was fetched so a character wider than a tiny length still fits
        whole and next_offset always advances."""
        if len(data) > length:
            end = length
            while end > 0 and (data[end] & 0xC0) == 0x80:
                end -= 1
            if end == 0:
                end = 1
                while end < len(data) and end < 4 and (data[end] & 0xC0) == 0x80:
                    end += 1
            data = data[:end]
        meta = self._chunk_meta(offset, data, total)
        text = None
        for cut in range(4 if not meta["complete"] else 1):
            if cut >= len(data):
                break
            try:
                text = data[: len(data) - cut].decode("utf-8")
                data = data[: len(data) - cut]
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            text = data.decode("utf-8", "replace")
        meta = self._chunk_meta(offset, data, total)
        meta.update({"job_id": job_id, "content": text})
        return meta

    def _job_state(self, repo, job_id):
        """(status, conclusion) of one job, from the job's own record.

        A status GitHub adds later is passed through, never a failed log read.  Only a record
        that is not a job's state is an upstream error: a completed job names its conclusion and
        no other status does, since `complete` rests on that (AFC-1014).
        """
        data = _obj(self._get(f"/repos/{repo}/actions/jobs/{job_id}"))
        status, conclusion = data.get("status"), data.get("conclusion")
        if (
            not _is_job_state(status)
            or (conclusion is not None and not _is_job_state(conclusion))
            or (status == "completed") != (conclusion is not None)
        ):
            raise RelayGitHubError(502, "unexpected upstream shape")
        return status, conclusion

    def _text(self, args, key, limit=32768):
        value = args.get(key)
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value.encode("utf-8")) > limit
            or find_secret(value)
        ):
            raise Refused(f"invalid {key}")
        return value

    def _pull_at_commit(self, repo, number, commit):
        # Pre-read is not an atomic head lock; GitHub binds the review to commit_id.
        try:
            data = _obj(self._get(f"/repos/{repo}/pulls/{number}"))
            observed_head = _sub(data, "head").get("sha")
            if not isinstance(observed_head, str) or not re.fullmatch(
                r"[0-9a-f]{40}", observed_head
            ):
                raise RelayGitHubError(502, "unexpected upstream shape")
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "review pre-read unavailable; no write attempted"
                ) from None
            raise
        if observed_head != commit:
            raise Refused("pull request head changed")

    def wf_review_submit(self, repo, args):
        _only(args, ("repo", "number", "commit_id", "event", "body"))
        number, commit = _int(args, "number"), _sha(args, "commit_id")
        event = _enum(args, "event", ("APPROVE", "REQUEST_CHANGES", "COMMENT"))
        body = self._text(args, "body")
        self._pull_at_commit(repo, number, commit)
        result = self.client._call(
            "POST",
            f"/repos/{repo}/pulls/{number}/reviews",
            {"commit_id": commit, "event": event, "body": body},
            bearer=self.bearer,
        )
        if (
            not isinstance(result, dict)
            or isinstance(result.get("id"), bool)
            or not isinstance(result.get("id"), int)
            or result["id"] <= 0
            or result.get("commit_id") != commit
        ):
            raise RelayGitHubError(502, "review write outcome unverifiable")
        if (
            result.get("state")
            != {
                "APPROVE": "APPROVED",
                "REQUEST_CHANGES": "CHANGES_REQUESTED",
                "COMMENT": "COMMENTED",
            }[event]
        ):
            raise RelayGitHubError(502, "review state unverifiable")
        return {"review": {k: result.get(k) for k in ("id", "state", "commit_id", "html_url")}}

    def wf_review_inline(self, repo, args):
        _only(args, ("repo", "number", "commit_id", "path", "line", "side", "body"))
        number, commit = _int(args, "number"), _sha(args, "commit_id")
        path, line = _path(args), _int(args, "line", 1, 10000000)
        side, body = _enum(args, "side", ("LEFT", "RIGHT")), self._text(args, "body")
        self._pull_at_commit(repo, number, commit)
        result = self.client._call(
            "POST",
            f"/repos/{repo}/pulls/{number}/comments",
            {
                "commit_id": commit,
                "path": path,
                "line": line,
                "side": side,
                "body": body,
            },
            bearer=self.bearer,
        )
        if (
            not isinstance(result, dict)
            or isinstance(result.get("id"), bool)
            or not isinstance(result.get("id"), int)
            or result["id"] <= 0
            or result.get("commit_id") != commit
        ):
            raise RelayGitHubError(502, "inline write outcome unverifiable")
        return {"comment": {k: result.get(k) for k in ("id", "commit_id", "html_url")}}

    @staticmethod
    def _status_summary(value):
        if not isinstance(value, dict):
            raise RelayGitHubError(502, "status receipt unverifiable")
        if (
            isinstance(value.get("id"), bool)
            or not isinstance(value.get("id"), int)
            or value["id"] <= 0
            or value.get("state") not in ("error", "failure", "pending", "success")
            or not isinstance(value.get("context"), str)
            or not value["context"].strip()
            or not 1 <= len(value["context"].encode("utf-8")) <= 255
            or value.get("description") is not None
            and (
                not isinstance(value["description"], str)
                or len(value["description"].encode("utf-8")) > 140
            )
            or value.get("created_at") is not None
            and (not isinstance(value["created_at"], str) or len(value["created_at"]) > 100)
        ):
            raise RelayGitHubError(502, "commit status receipt unverifiable")
        return {k: value.get(k) for k in ("id", "state", "context", "description", "created_at")}

    def wf_commit_statuses(self, repo, args):
        _only(args, ("repo", "sha", "per_page"))
        sha, count = _sha(args, "sha"), _page(args)
        rows = _arr(self._get(f"/repos/{repo}/commits/{sha}/statuses?per_page={count}"))
        if len(rows) > count:
            raise RelayGitHubError(502, "commit status list unverifiable")
        return {"statuses": [self._status_summary(x) for x in rows], "complete": len(rows) < count}

    def wf_commit_status_create(self, repo, args):
        _only(args, ("repo", "sha", "state", "context", "description"))
        sha = _sha(args, "sha")
        state = _enum(args, "state", ("error", "failure", "pending", "success"))
        context, description = (
            self._text(args, "context", 255),
            self._text(args, "description", 140),
        )
        if not re.fullmatch(r"swu-[a-z0-9-]+/report", context) or (
            self.seat != "probe" and context != self.seat + "/report"
        ):
            raise ReportNameRefused("status context must be own App report namespace")
        result = self._status_summary(
            self.client._call(
                "POST",
                f"/repos/{repo}/statuses/{sha}",
                {"state": state, "context": context, "description": description},
                bearer=self.bearer,
            )
        )
        if (
            result["state"] != state
            or result["context"] != context
            or result["description"] != description
        ):
            raise RelayGitHubError(502, "commit status write unverifiable")
        return {"status": result}

    @staticmethod
    def _review_summary(value, review_id=None):
        if not isinstance(value, dict):
            raise RelayGitHubError(502, "review receipt unverifiable")
        ident = value.get("id")
        if (
            isinstance(ident, bool)
            or not isinstance(ident, int)
            or ident <= 0
            or review_id is not None
            and ident != review_id
            or value.get("state")
            not in (
                "PENDING",
                "COMMENTED",
                "APPROVED",
                "CHANGES_REQUESTED",
                "DISMISSED",
            )
        ):
            raise RelayGitHubError(502, "review receipt unverifiable")
        return {k: value.get(k) for k in ("id", "state", "commit_id", "html_url")}

    def wf_review_update(self, repo, args):
        _only(args, ("repo", "number", "review_id", "body"))
        number, review_id = _int(args, "number"), _int(args, "review_id")
        body = self._text(args, "body")
        result = self.client._call(
            "PUT",
            f"/repos/{repo}/pulls/{number}/reviews/{review_id}",
            {"body": body},
            bearer=self.bearer,
        )
        if not isinstance(result, dict) or result.get("body") != body:
            raise RelayGitHubError(502, "review update outcome unverifiable")
        return {"review": self._review_summary(result, review_id)}

    def wf_review_dismiss(self, repo, args):
        _only(args, ("repo", "number", "review_id", "message"))
        number, review_id = _int(args, "number"), _int(args, "review_id")
        message = self._text(args, "message")
        result = self.client._call(
            "PUT",
            f"/repos/{repo}/pulls/{number}/reviews/{review_id}/dismissals",
            {"message": message},
            bearer=self.bearer,
        )
        summary = self._review_summary(result, review_id)
        if summary["state"] != "DISMISSED":
            raise RelayGitHubError(502, "review dismissal outcome unverifiable")
        return {"review": summary}

    def wf_review_pending_delete(self, repo, args):
        _only(args, ("repo", "number", "review_id"))
        number, review_id = _int(args, "number"), _int(args, "review_id")
        path = f"/repos/{repo}/pulls/{number}/reviews/{review_id}"
        try:
            prior = self._review_summary(self._get(path), review_id)
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "review pre-read unavailable; no write attempted"
                ) from None
            raise
        if prior["state"] != "PENDING":
            raise Refused("only pending reviews may be deleted")
        result = self.client._call("DELETE", path, None, bearer=self.bearer)
        summary = self._review_summary(result, review_id)
        if summary["state"] != "PENDING":
            raise RelayGitHubError(502, "pending review deletion receipt unverifiable")
        return {"review": summary}

    def wf_review_comment_reply(self, repo, args):
        _only(args, ("repo", "number", "comment_id", "body"))
        number, comment_id = _int(args, "number"), _int(args, "comment_id")
        body = self._text(args, "body")
        result = _obj(
            self.client._call(
                "POST",
                f"/repos/{repo}/pulls/{number}/comments/{comment_id}/replies",
                {"body": body},
                bearer=self.bearer,
            )
        )
        ident = result.get("id")
        if (
            isinstance(ident, bool)
            or not isinstance(ident, int)
            or ident <= 0
            or result.get("in_reply_to_id") != comment_id
            or result.get("body") != body
        ):
            raise RelayGitHubError(502, "review reply outcome unverifiable")
        return {"comment": {k: result.get(k) for k in ("id", "in_reply_to_id", "html_url")}}

    def _check_payload(self, args):
        name = self._text(args, "name", 100)
        if not re.fullmatch(r"swu-[a-z0-9-]+/report", name) or (
            self.seat != "probe" and name != self.seat + "/report"
        ):
            raise ReportNameRefused("check name must be own App report namespace")
        title = self._text(args, "title", 255)
        summary = self._text(args, "summary", 32768)
        status = _enum(args, "status", ("queued", "in_progress", "completed"))
        conclusion = _enum(
            args,
            "conclusion",
            (
                "none",
                "action_required",
                "cancelled",
                "failure",
                "neutral",
                "success",
                "skipped",
                "timed_out",
            ),
        )
        if (status == "completed") != (conclusion != "none"):
            raise Refused("conclusion required only for completed checks")
        payload = {
            "name": name,
            "status": status,
            "output": {"title": title, "summary": summary},
        }
        if status == "completed":
            payload["conclusion"] = conclusion
        return payload

    @staticmethod
    def _check_receipt(value, sha, payload, ident=None):
        if (
            not isinstance(value, dict)
            or isinstance(value.get("id"), bool)
            or not isinstance(value.get("id"), int)
            or value["id"] < 1
            or ident is not None
            and value["id"] != ident
            or value.get("head_sha") != sha
            or value.get("name") != payload["name"]
            or value.get("status") != payload["status"]
            or value.get("conclusion") != payload.get("conclusion")
        ):
            raise RelayGitHubError(502, "check write receipt unverifiable")
        return {
            k: value.get(k) for k in ("id", "head_sha", "name", "status", "conclusion", "html_url")
        }

    def wf_check_create(self, repo, args):
        _only(args, ("repo", "sha", "name", "status", "conclusion", "title", "summary"))
        sha, payload = _sha(args, "sha"), self._check_payload(args)
        result = self.client._call(
            "POST",
            f"/repos/{repo}/check-runs",
            {**payload, "head_sha": sha},
            bearer=self.bearer,
        )
        return {"check": self._check_receipt(result, sha, payload)}

    def wf_check_update(self, repo, args):
        _only(
            args,
            (
                "repo",
                "check_id",
                "expected_sha",
                "name",
                "status",
                "conclusion",
                "title",
                "summary",
            ),
        )
        ident, sha, payload = (
            _int(args, "check_id"),
            _sha(args, "expected_sha"),
            self._check_payload(args),
        )
        try:
            prior = self._get(f"/repos/{repo}/check-runs/{ident}")
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable("check pre-read unavailable; no write attempted") from None
            raise
        if (
            not isinstance(prior, dict)
            or prior.get("head_sha") != sha
            or isinstance(prior.get("id"), bool)
            or not isinstance(prior.get("id"), int)
            or prior.get("id") != ident
        ):
            raise Refused("check identity or commit changed")
        # GitHub enforces that only this App may update a check it owns. No App/node selector.
        result = self.client._call(
            "PATCH", f"/repos/{repo}/check-runs/{ident}", payload, bearer=self.bearer
        )
        return {"check": self._check_receipt(result, sha, payload, ident)}

    @staticmethod
    def _deployment_summary(value, status=False):
        if (
            not isinstance(value, dict)
            or isinstance(value.get("id"), bool)
            or not isinstance(value.get("id"), int)
            or value["id"] < 1
        ):
            raise RelayGitHubError(502, "deployment receipt unverifiable")
        keys = (
            ("id", "state", "description", "created_at")
            if status
            else (
                "id",
                "sha",
                "ref",
                "environment",
                "task",
                "created_at",
                "transient_environment",
                "production_environment",
            )
        )
        if status:
            if value.get("state") not in (
                "error",
                "failure",
                "inactive",
                "in_progress",
                "queued",
                "pending",
                "success",
            ):
                raise RelayGitHubError(502, "deployment state unverifiable")
        elif not isinstance(value.get("sha"), str) or not _SHA.fullmatch(value["sha"]):
            raise RelayGitHubError(502, "deployment SHA unverifiable")
        out = {k: value.get(k) for k in keys}
        for v in out.values():
            if isinstance(v, str) and len(v.encode("utf-8")) > 1024:
                raise RelayGitHubError(502, "deployment field unbounded")
        return out

    def wf_deployments(self, repo, args):
        _only(args, ("repo", "per_page"))
        count = _page(args)
        rows = self._get(f"/repos/{repo}/deployments?per_page={count}")
        if not isinstance(rows, list) or len(rows) > count:
            raise RelayGitHubError(502, "deployment list unverifiable")
        return {
            "deployments": [self._deployment_summary(x) for x in rows],
            "complete": len(rows) < count,
        }

    def wf_deployment_get(self, repo, args):
        _only(args, ("repo", "deployment_id"))
        ident = _int(args, "deployment_id")
        row = self._deployment_summary(self._get(f"/repos/{repo}/deployments/{ident}"))
        if row["id"] != ident:
            raise RelayGitHubError(502, "deployment identity unverifiable")
        return {"deployment": row}

    def wf_deployment_statuses(self, repo, args):
        _only(args, ("repo", "deployment_id", "per_page"))
        ident, count = _int(args, "deployment_id"), _page(args)
        rows = self._get(f"/repos/{repo}/deployments/{ident}/statuses?per_page={count}")
        if not isinstance(rows, list) or len(rows) > count:
            raise RelayGitHubError(502, "deployment status list unverifiable")
        return {
            "statuses": [self._deployment_summary(x, True) for x in rows],
            "complete": len(rows) < count,
        }

    def wf_deployment_create(self, repo, args):
        _only(
            args,
            ("repo", "sha", "environment", "description", "transient", "production"),
        )
        sha = _sha(args, "sha")
        environment = self._text(args, "environment", 100)
        description = self._text(args, "description", 140)
        transient, production = args.get("transient"), args.get("production")
        if not isinstance(transient, bool) or not isinstance(production, bool):
            raise Refused("invalid deployment flags")
        # Never auto-merge a branch or bypass required status contexts.
        payload = {
            "ref": sha,
            "environment": environment,
            "description": description,
            "auto_merge": False,
            "transient_environment": transient,
            "production_environment": production,
        }
        row = self._deployment_summary(
            self.client._call("POST", f"/repos/{repo}/deployments", payload, bearer=self.bearer)
        )
        if (
            row["sha"] != sha
            or row["environment"] != environment
            or row["transient_environment"] != transient
            or row["production_environment"] != production
        ):
            raise RelayGitHubError(502, "deployment creation unverifiable")
        return {"deployment": row}

    def wf_deployment_status_create(self, repo, args):
        _only(args, ("repo", "deployment_id", "state", "description"))
        ident = _int(args, "deployment_id")
        state = _enum(
            args,
            "state",
            (
                "error",
                "failure",
                "inactive",
                "in_progress",
                "queued",
                "pending",
                "success",
            ),
        )
        description = self._text(args, "description", 140)
        # auto_inactive=False avoids changing other deployments as a side effect.
        row = self._deployment_summary(
            self.client._call(
                "POST",
                f"/repos/{repo}/deployments/{ident}/statuses",
                {"state": state, "description": description, "auto_inactive": False},
                bearer=self.bearer,
            ),
            True,
        )
        if row["state"] != state or row["description"] != description:
            raise RelayGitHubError(502, "deployment status write unverifiable")
        return {"status": row}

    def wf_deployment_delete(self, repo, args):
        _only(args, ("repo", "deployment_id"))
        ident = _int(args, "deployment_id")
        result = self.client._call(
            "DELETE",
            f"/repos/{repo}/deployments/{ident}",
            None,
            bearer=self.bearer,
            expected_status=204,
        )
        if result != {}:
            raise RelayGitHubError(502, "deployment deletion unverifiable")
        return {"deleted": True, "deployment_id": ident}

    @staticmethod
    def _milestone_summary(value):
        if not isinstance(value, dict):
            raise RelayGitHubError(502, "milestone receipt unverifiable")
        if (
            isinstance(value.get("number"), bool)
            or not isinstance(value.get("number"), int)
            or value["number"] <= 0
            or value.get("state") not in ("open", "closed")
            or not isinstance(value.get("title"), str)
            or not 1 <= len(value["title"].encode("utf-8")) <= 1024
        ):
            raise RelayGitHubError(502, "milestone receipt unverifiable")
        return {
            k: value.get(k)
            for k in (
                "number",
                "title",
                "state",
                "html_url",
                "due_on",
                "open_issues",
                "closed_issues",
            )
        }

    def wf_milestones(self, repo, args):
        _only(args, ("repo", "state", "per_page"))
        state, count = _enum(args, "state", ("open", "closed", "all"), "open"), _page(args)
        result = self._get(f"/repos/{repo}/milestones?state={state}&per_page={count}")
        rows = _arr(result)
        if len(rows) > count:
            raise RelayGitHubError(502, "milestone list unverifiable")
        return {
            "milestones": [self._milestone_summary(x) for x in rows],
            "complete": len(rows) < count,
        }

    def wf_milestone_get(self, repo, args):
        _only(args, ("repo", "milestone"))
        number = _int(args, "milestone")
        result = self._milestone_summary(self._get(f"/repos/{repo}/milestones/{number}"))
        if result["number"] != number:
            raise RelayGitHubError(502, "milestone number unverifiable")
        return {"milestone": result}

    def wf_milestone_create(self, repo, args):
        _only(args, ("repo", "title", "description", "state"))
        title, description = self._text(args, "title", 1024), self._text(args, "description", 32768)
        state = _enum(args, "state", ("open", "closed"))
        result = self._milestone_summary(
            self.client._call(
                "POST",
                f"/repos/{repo}/milestones",
                {"title": title, "description": description, "state": state},
                bearer=self.bearer,
            )
        )
        if result["title"] != title or result["state"] != state:
            raise RelayGitHubError(502, "milestone creation unverifiable")
        return {"milestone": result}

    def wf_milestone_update(self, repo, args):
        _only(args, ("repo", "milestone", "title", "description", "state"))
        number = _int(args, "milestone")
        title, description = self._text(args, "title", 1024), self._text(args, "description", 32768)
        state = _enum(args, "state", ("open", "closed"))
        result = self._milestone_summary(
            self.client._call(
                "PATCH",
                f"/repos/{repo}/milestones/{number}",
                {"title": title, "description": description, "state": state},
                bearer=self.bearer,
            )
        )
        if result["number"] != number or result["title"] != title or result["state"] != state:
            raise RelayGitHubError(502, "milestone update unverifiable")
        return {"milestone": result}

    def wf_milestone_delete(self, repo, args):
        _only(args, ("repo", "milestone"))
        number = _int(args, "milestone")
        result = self.client._call(
            "DELETE",
            f"/repos/{repo}/milestones/{number}",
            None,
            bearer=self.bearer,
            expected_status=204,
        )
        if result != {}:
            raise RelayGitHubError(502, "milestone deletion unverifiable")
        return {"deleted": True, "number": number}

    def wf_branch_create(self, repo, args):
        _only(args, ("repo", "branch", "sha"))
        branch, sha = _ref(args, "branch"), _sha(args, "sha")
        # Creation only: GitHub refuses an existing ref; never force/update/delete.
        bearer = self._bearer_for_ref_create(repo, branch, sha)
        result = self.client._call(
            "POST",
            f"/repos/{repo}/git/refs",
            {"ref": "refs/heads/" + branch, "sha": sha},
            bearer=bearer,
        )
        if (
            not isinstance(result, dict)
            or result.get("ref") != "refs/heads/" + branch
            or not isinstance(result.get("object"), dict)
            or result["object"].get("sha") != sha
        ):
            raise RelayGitHubError(502, "branch write outcome unverifiable")
        # OPS-1132: a create answer is not proof the ref exists. Read it back and
        # answer success only when the provider shows the ref at the requested sha.
        try:
            seen = _obj(self._get(f"/repos/{repo}/git/ref/heads/{quote(branch, safe='/')}"))
        except RelayGitHubError:
            raise RelayGitHubError(502, "branch write outcome unverifiable") from None
        if (
            seen.get("ref") != "refs/heads/" + branch
            or not isinstance(seen.get("object"), dict)
            or seen["object"].get("sha") != sha
        ):
            raise RelayGitHubError(502, "branch write outcome unverifiable")
        return {"ref": result["ref"], "sha": sha}

    def wf_labels_set(self, repo, args):
        _only(
            args,
            (
                "repo",
                "number",
                "labels",
            ),
        )
        number = _int(args, "number")
        labels = args.get("labels")
        if (
            not isinstance(labels, list)
            or not 1 <= len(labels) <= 50
            or any(
                not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9_. /-]{1,100}", v)
                for v in labels
            )
        ):
            raise Refused("invalid labels")
        data = self.client._call(
            "PUT",
            f"/repos/{repo}/issues/{number}/labels",
            {"labels": labels},
            bearer=self.bearer,
        )
        if not isinstance(data, list):
            raise RelayGitHubError(502, "label receipt unverifiable")
        result = data
        if any(
            not isinstance(x, dict)
            or isinstance(x.get("id"), bool)
            or not isinstance(x.get("id"), int)
            or x["id"] <= 0
            or not isinstance(x.get("name"), str)
            for x in result
        ):
            raise RelayGitHubError(502, "label receipt unverifiable")
        if {x["name"].casefold() for x in result} != {x.casefold() for x in labels}:
            raise RelayGitHubError(502, "label receipt does not match requested labels")
        return {"labels": [{k: x.get(k) for k in ("id", "name", "color")} for x in result]}

    def _review_request_change(self, repo, args, operation):
        _only(args, ("repo", "number", "expected_head_sha", "reviewers", "team_reviewers"))
        number, head = _int(args, "number"), _sha(args, "expected_head_sha")

        def names(key):
            rows = args.get(key, [])
            if (
                not isinstance(rows, list)
                or len(rows) > 50
                or any(
                    not isinstance(v, str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}(?:\[bot\])?", v)
                    or find_secret(v)
                    or re.search(
                        PROVIDER_PATTERN + "|xox[baprs]-[A-Za-z0-9-]{20,}|AKIA[0-9A-Z]{16}",
                        v,
                    )
                    for v in rows
                )
                or len({v.lower() for v in rows}) != len(rows)
            ):
                raise Refused("invalid requested reviewer identities")
            return rows

        users, teams = names("reviewers"), names("team_reviewers")
        if not users and not teams:
            raise Refused("at least one requested reviewer required")
        if any("[" in team for team in teams):
            raise Refused("invalid team slug")
        # The REST endpoint has no atomic head precondition. The receipt states
        # this explicitly; no submitted review is ever deleted or dismissed.
        try:
            pull = self._get(f"/repos/{repo}/pulls/{number}")
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "review request pre-read unavailable; no write attempted"
                ) from None
            raise
        if (
            not isinstance(pull, dict)
            or type(pull.get("number")) is not int
            or pull["number"] != number
            or not isinstance(pull.get("head"), dict)
            or pull["head"].get("sha") != head
        ):
            raise Refused("pull request number/head not matched")
        endpoint = f"/repos/{repo}/pulls/{number}/requested_reviewers"
        if operation == "rerequest":
            endpoint += "/rerequest"
        value = self.client._call(
            "DELETE" if operation == "remove" else "POST",
            endpoint,
            {"reviewers": users, "team_reviewers": teams},
            bearer=self.bearer,
        )
        if (
            not isinstance(value, dict)
            or type(value.get("number")) is not int
            or value["number"] != number
            or not isinstance(value.get("head"), dict)
            or value["head"].get("sha") != head
        ):
            raise RelayGitHubError(
                502, "review request PR receipt unverifiable; write may have occurred"
            )
        observed = {}
        for key, field in (("requested_reviewers", "login"), ("requested_teams", "slug")):
            rows = value.get(key)
            if (
                not isinstance(rows, list)
                or len(rows) > 100
                or any(
                    not isinstance(row, dict)
                    or not isinstance(row.get(field), str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}(?:\[bot\])?", row[field])
                    or find_secret(row[field])
                    for row in rows
                )
            ):
                raise RelayGitHubError(
                    502, "review request membership unverifiable; write may have occurred"
                )
            observed[key] = {row[field].lower() for row in rows}
            if len(observed[key]) != len(rows):
                raise RelayGitHubError(502, "duplicate review request receipt")
        for key, requested in (("requested_reviewers", users), ("requested_teams", teams)):
            wanted = {v.lower() for v in requested}
            if (
                bool(wanted & observed[key])
                if operation == "remove"
                else not wanted <= observed[key]
            ):
                raise RelayGitHubError(
                    502, "requested membership change unconfirmed; write may have occurred"
                )
        return {
            "number": number,
            "head_sha": head,
            "operation": operation,
            "reviewers": users,
            "team_reviewers": teams,
            "atomic": False,
        }

    def wf_review_requests_add(self, repo, args):
        _only(args, ("repo", "number", "expected_head_sha", "reviewers", "team_reviewers"))
        return self._review_request_change(repo, args, "add")

    def wf_review_requests_remove(self, repo, args):
        _only(args, ("repo", "number", "expected_head_sha", "reviewers", "team_reviewers"))
        return self._review_request_change(repo, args, "remove")

    def wf_review_requests_rerequest(self, repo, args):
        _only(args, ("repo", "number", "expected_head_sha", "reviewers", "team_reviewers"))
        return self._review_request_change(repo, args, "rerequest")

    def wf_reviewers_request(self, repo, args):
        _only(
            args,
            (
                "repo",
                "number",
                "reviewers",
            ),
        )
        number = _int(args, "number")
        reviewers = args.get("reviewers")
        if (
            not isinstance(reviewers, list)
            or not 1 <= len(reviewers) <= 50
            or any(
                not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9_. /-]{1,100}", v)
                for v in reviewers
            )
        ):
            raise Refused("invalid reviewers")
        data = self.client._call(
            "POST",
            f"/repos/{repo}/pulls/{number}/requested_reviewers",
            {"reviewers": reviewers},
            bearer=self.bearer,
        )
        if not isinstance(data, dict):
            raise RelayGitHubError(502, "write receipt unverifiable")
        result = data
        if (
            not isinstance(result.get("requested_reviewers"), list)
            or isinstance(result.get("id"), bool)
            or not isinstance(result.get("id"), int)
            or result["id"] <= 0
        ):
            raise RelayGitHubError(502, "write outcome unverifiable")
        if result.get("number") != number or type(result.get("number")) is not int:
            raise RelayGitHubError(502, "reviewer receipt PR identity unverifiable")
        observed = set()
        for person in result["requested_reviewers"]:
            if not isinstance(person, dict) or not isinstance(person.get("login"), str):
                raise RelayGitHubError(502, "reviewer receipt unverifiable")
            observed.add(person["login"].casefold())
        requested = {name.casefold() for name in reviewers}
        if not requested <= observed:
            raise RelayGitHubError(502, "reviewer receipt membership unverifiable")
        return {"result": result}

    def wf_reviewers_remove(self, repo, args):
        _only(
            args,
            (
                "repo",
                "number",
                "reviewers",
            ),
        )
        number = _int(args, "number")
        reviewers = args.get("reviewers")
        if (
            not isinstance(reviewers, list)
            or not 1 <= len(reviewers) <= 50
            or any(
                not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9_. /-]{1,100}", v)
                for v in reviewers
            )
        ):
            raise Refused("invalid reviewers")
        data = self.client._call(
            "DELETE",
            f"/repos/{repo}/pulls/{number}/requested_reviewers",
            {"reviewers": reviewers},
            bearer=self.bearer,
        )
        if not isinstance(data, dict):
            raise RelayGitHubError(502, "write receipt unverifiable")
        result = data
        if (
            not isinstance(result.get("requested_reviewers"), list)
            or isinstance(result.get("id"), bool)
            or not isinstance(result.get("id"), int)
            or result["id"] <= 0
        ):
            raise RelayGitHubError(502, "write outcome unverifiable")
        if result.get("number") != number or type(result.get("number")) is not int:
            raise RelayGitHubError(502, "reviewer receipt PR identity unverifiable")
        observed = set()
        for person in result["requested_reviewers"]:
            if not isinstance(person, dict) or not isinstance(person.get("login"), str):
                raise RelayGitHubError(502, "reviewer receipt unverifiable")
            observed.add(person["login"].casefold())
        requested = {name.casefold() for name in reviewers}
        if requested & observed:
            raise RelayGitHubError(502, "reviewer receipt membership unverifiable")
        return {"result": result}

    def wf_release_notes_preview(self, repo, args):
        """GitHub generates text only: no tag or release is saved by this endpoint."""
        _only(args, ("repo", "tag", "target_sha", "previous_tag"))
        tag, previous = _ref(args, "tag"), _ref(args, "previous_tag")
        target = _sha(args, "target_sha")
        if (
            tag == previous
            or tag.startswith("refs/")
            or previous.startswith("refs/")
            or find_secret(tag)
            or find_secret(previous)
        ):
            raise Refused("invalid release notes range")
        value = self.client._call(
            "POST",
            f"/repos/{repo}/releases/generate-notes",
            {"tag_name": tag, "target_commitish": target, "previous_tag_name": previous},
            bearer=self.bearer,
        )
        if not isinstance(value, dict):
            raise RelayGitHubError(502, "release notes preview unverifiable")

        def text(key, limit):
            value_text = value.get(key)
            if not isinstance(value_text, str) or "\x00" in value_text:
                raise RelayGitHubError(502, "release notes preview unverifiable")
            try:
                raw = value_text.encode("utf-8")
            except UnicodeEncodeError:
                raise RelayGitHubError(502, "release notes preview unverifiable") from None
            if len(raw) > limit:
                raise Refused("release notes preview exceeds supported size")
            if find_secret(value_text) or re.search(
                r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}|\bsk_(?:live|test)_[A-Za-z0-9]{16,}|xox[baprs]-[A-Za-z0-9-]{20,}|AKIA[0-9A-Z]{16}",
                value_text,
            ):
                raise Refused("credential-shaped release notes withheld")
            return value_text

        return {"preview": {"name": text("name", 500), "body": text("body", 32768)}, "saved": False}

    def wf_release_create(self, repo, args):
        _only(
            args,
            (
                "repo",
                "tag",
                "name",
                "body",
                "draft",
                "prerelease",
            ),
        )
        tag = self._text(args, "tag")
        name = self._text(args, "name")
        body = self._text(args, "body")
        draft = args.get("draft")
        if not isinstance(draft, bool):
            raise Refused("invalid draft")
        prerelease = args.get("prerelease")
        if not isinstance(prerelease, bool):
            raise Refused("invalid prerelease")
        tag = _ref(args, "tag")
        data = self.client._call(
            "POST",
            f"/repos/{repo}/releases",
            {
                "tag_name": tag,
                "name": name,
                "body": body,
                "draft": draft,
                "prerelease": prerelease,
            },
            bearer=self.bearer,
        )
        if not isinstance(data, dict):
            raise RelayGitHubError(502, "write receipt unverifiable")
        result = data
        if (
            not isinstance(result.get("id"), int)
            or isinstance(result.get("id"), bool)
            or result["id"] <= 0
            or result.get("tag_name") != tag
        ):
            raise RelayGitHubError(502, "write outcome unverifiable")
        return {"result": result}

    def wf_release_update(self, repo, args):
        _only(
            args,
            (
                "repo",
                "release_id",
                "name",
                "body",
                "draft",
                "prerelease",
                "make_latest",
            ),
        )
        release_id = _int(args, "release_id")
        name = self._text(args, "name")
        body = self._text(args, "body")
        draft = args.get("draft")
        if not isinstance(draft, bool):
            raise Refused("invalid draft")
        prerelease = args.get("prerelease")
        if not isinstance(prerelease, bool):
            raise Refused("invalid prerelease")
        payload = {"name": name, "body": body, "draft": draft, "prerelease": prerelease}
        make_latest = args.get("make_latest")
        if make_latest is not None:
            if not isinstance(make_latest, bool):
                raise Refused("invalid make_latest")
            if make_latest and (draft or prerelease):
                raise Refused("make_latest requires a published, non-prerelease release")
            # GitHub takes make_latest as a string enum, not a boolean.
            payload["make_latest"] = "true" if make_latest else "false"
        data = self.client._call(
            "PATCH",
            f"/repos/{repo}/releases/{release_id}",
            payload,
            bearer=self.bearer,
        )
        if not isinstance(data, dict):
            raise RelayGitHubError(502, "write receipt unverifiable")
        result = data
        if (
            not isinstance(result.get("id"), int)
            or isinstance(result.get("id"), bool)
            or result["id"] <= 0
            or result["id"] != release_id
        ):
            raise RelayGitHubError(502, "write outcome unverifiable")
        if make_latest:
            # The PATCH receipt carries no Latest marker;  prove the slot moved.
            # The write already landed, so a failed proof read is an unverifiable
            # outcome, never a refusal:  convert any upstream error to the 502.
            try:
                latest = _obj(self._get(f"/repos/{repo}/releases/latest"))
            except RelayGitHubError:
                raise RelayGitHubError(502, "latest outcome unverifiable") from None
            if (
                not isinstance(latest.get("id"), int)
                or isinstance(latest.get("id"), bool)
                or latest["id"] != release_id
            ):
                raise RelayGitHubError(502, "latest outcome unverifiable")
        return {"result": result}

    def wf_issue_comment_update(self, repo, args):
        _only(
            args,
            (
                "repo",
                "comment_id",
                "body",
            ),
        )
        comment_id = _int(args, "comment_id")
        body = self._issue_text(args, "body")
        data = self.client._call(
            "PATCH",
            f"/repos/{repo}/issues/comments/{comment_id}",
            {"body": body},
            bearer=self.bearer,
        )
        result = _obj(data)
        if (
            result.get("id") != comment_id
            or isinstance(result.get("id"), bool)
            or not isinstance(result.get("id"), int)
        ):
            raise RelayGitHubError(502, "response unverifiable")
        return {"result": result}

    def wf_issue_comment_delete(self, repo, args):
        _only(
            args,
            (
                "repo",
                "comment_id",
            ),
        )
        comment_id = _int(args, "comment_id")
        data = self.client._call(
            "DELETE",
            f"/repos/{repo}/issues/comments/{comment_id}",
            None,
            bearer=self.bearer,
        )
        return {"deleted": True}

    def wf_review_comment_update(self, repo, args):
        _only(
            args,
            (
                "repo",
                "comment_id",
                "body",
            ),
        )
        comment_id = _int(args, "comment_id")
        body = self._issue_text(args, "body")
        data = self.client._call(
            "PATCH",
            f"/repos/{repo}/pulls/comments/{comment_id}",
            {"body": body},
            bearer=self.bearer,
        )
        result = _obj(data)
        if (
            result.get("id") != comment_id
            or isinstance(result.get("id"), bool)
            or not isinstance(result.get("id"), int)
        ):
            raise RelayGitHubError(502, "response unverifiable")
        return {"result": result}

    def wf_review_comment_delete(self, repo, args):
        _only(
            args,
            (
                "repo",
                "comment_id",
            ),
        )
        comment_id = _int(args, "comment_id")
        data = self.client._call(
            "DELETE",
            f"/repos/{repo}/pulls/comments/{comment_id}",
            None,
            bearer=self.bearer,
        )
        return {"deleted": True}

    @staticmethod
    def _release_summary(value):
        value = _obj(value)
        if (
            isinstance(value.get("id"), bool)
            or not isinstance(value.get("id"), int)
            or value["id"] <= 0
        ):
            raise RelayGitHubError(502, "release receipt unverifiable")
        result = {"id": value["id"]}
        for key in ("tag_name", "name", "html_url", "created_at", "published_at"):
            item = value.get(key)
            if item is not None and (not isinstance(item, str) or len(item.encode("utf-8")) > 2048):
                raise RelayGitHubError(502, "release receipt unverifiable")
            result[key] = item
        for key in ("draft", "prerelease"):
            if not isinstance(value.get(key), bool):
                raise RelayGitHubError(502, "release flags unverifiable")
            result[key] = value[key]
        return result

    def wf_release_list(self, repo, args):
        _only(args, ("repo",))
        data = self.client._call(
            "GET", f"/repos/{repo}/releases?per_page=50", None, bearer=self.bearer
        )
        return {
            "releases": [self._release_summary(x) for x in _arr(data)[:MAX_PAGE]],
            "complete": False,
        }

    def wf_release_get(self, repo, args):
        _only(
            args,
            (
                "repo",
                "release_id",
            ),
        )
        release_id = _int(args, "release_id")
        data = self.client._call(
            "GET", f"/repos/{repo}/releases/{release_id}", None, bearer=self.bearer
        )
        result = _obj(data)
        if (
            result.get("id") != release_id
            or isinstance(result.get("id"), bool)
            or not isinstance(result.get("id"), int)
        ):
            raise RelayGitHubError(502, "response unverifiable")
        return {"result": self._release_summary(result)}

    def wf_release_delete(self, repo, args):
        _only(
            args,
            (
                "repo",
                "release_id",
            ),
        )
        release_id = _int(args, "release_id")
        data = self.client._call(
            "DELETE", f"/repos/{repo}/releases/{release_id}", None, bearer=self.bearer
        )
        return {"deleted": True}

    def wf_branch_update(self, repo, args):
        _only(
            args,
            (
                "repo",
                "branch",
                "sha",
                "expected_sha",
            ),
        )
        branch = _ref(args, "branch")
        sha = _sha(args, "sha")
        expected_sha = _sha(args, "expected_sha")
        name = branch
        try:
            repository = _obj(self._get(f"/repos/{repo}"))
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "repository pre-read unavailable; no write attempted"
                ) from None
            raise
        default_branch = repository.get("default_branch")
        if _is_default_branch(name, default_branch):
            raise Refused("default branch mutation refused")
        path = f"/repos/{repo}/git/refs/heads/{quote(name, safe='/')}"
        try:
            prior = _obj(self._get(f"/repos/{repo}/git/ref/heads/{quote(name, safe='/')}"))
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable("ref pre-read unavailable; no write attempted") from None
            raise
        # The provider's own answer decides, not the caller's spelling.
        provider_branch = _provider_ref_branch(prior)
        if provider_branch is None or _is_default_branch(provider_branch, default_branch):
            raise Refused("default branch mutation refused")
        if provider_branch != name:
            raise Refused("ref changed")
        if _sub(prior, "object").get("sha") != expected_sha:
            raise Refused("ref changed")
        bearer = self._bearer_for_ref_move(repo, expected_sha, sha)
        data = self.client._call("PATCH", path, {"sha": sha, "force": False}, bearer=bearer)
        result = _obj(data)
        got_sha = _sub(result, "object").get("sha")
        if (
            result.get("ref") != "refs/heads/" + name
            or not isinstance(got_sha, str)
            or not _SHA.fullmatch(got_sha)
            or got_sha != sha
        ):
            raise RelayGitHubError(502, "ref outcome unverifiable")
        return {"ref": result["ref"], "sha": got_sha}

    def wf_branch_delete(self, repo, args):
        _only(
            args,
            (
                "repo",
                "branch",
                "expected_sha",
            ),
        )
        branch = _ref(args, "branch")
        expected_sha = _sha(args, "expected_sha")
        name = branch
        try:
            repository = _obj(self._get(f"/repos/{repo}"))
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "repository pre-read unavailable; no write attempted"
                ) from None
            raise
        default_branch = repository.get("default_branch")
        if _is_default_branch(name, default_branch):
            raise Refused("default branch mutation refused")
        path = f"/repos/{repo}/git/refs/heads/{quote(name, safe='/')}"
        try:
            prior = _obj(self._get(f"/repos/{repo}/git/ref/heads/{quote(name, safe='/')}"))
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable("ref pre-read unavailable; no write attempted") from None
            raise
        # The provider's own answer decides, not the caller's spelling.
        provider_branch = _provider_ref_branch(prior)
        if provider_branch is None or _is_default_branch(provider_branch, default_branch):
            raise Refused("default branch mutation refused")
        if provider_branch != name:
            raise Refused("ref changed")
        if _sub(prior, "object").get("sha") != expected_sha:
            raise Refused("ref changed")
        data = self.client._call("DELETE", path, None, bearer=self.bearer)
        return {"deleted": True, "ref": "refs/heads/" + name}

    def wf_tag_create(self, repo, args):
        _only(
            args,
            (
                "repo",
                "tag",
                "sha",
            ),
        )
        tag = _ref(args, "tag")
        sha = _sha(args, "sha")
        name = tag
        path = f"/repos/{repo}/git/refs"
        data = self.client._call(
            "POST", path, {"ref": "refs/tags/" + name, "sha": sha}, bearer=self.bearer
        )
        result = _obj(data)
        got_sha = _sub(result, "object").get("sha")
        if (
            result.get("ref") != "refs/tags/" + name
            or not isinstance(got_sha, str)
            or not _SHA.fullmatch(got_sha)
            or got_sha != sha
        ):
            raise RelayGitHubError(502, "ref outcome unverifiable")
        return {"ref": result["ref"], "sha": got_sha}

    def wf_tag_get(self, repo, args):
        _only(
            args,
            (
                "repo",
                "tag",
            ),
        )
        tag = _ref(args, "tag")
        name = tag
        path = f"/repos/{repo}/git/ref/tags/{quote(name, safe='/')}"
        data = self.client._call("GET", path, None, bearer=self.bearer)
        result = _obj(data)
        got_sha = _sub(result, "object").get("sha")
        if (
            result.get("ref") != "refs/tags/" + name
            or not isinstance(got_sha, str)
            or not _SHA.fullmatch(got_sha)
        ):
            raise RelayGitHubError(502, "ref outcome unverifiable")
        return {"ref": result["ref"], "sha": got_sha}

    def wf_tag_delete(self, repo, args):
        _only(
            args,
            (
                "repo",
                "tag",
                "expected_sha",
            ),
        )
        tag = _ref(args, "tag")
        expected_sha = _sha(args, "expected_sha")
        name = tag
        path = f"/repos/{repo}/git/refs/tags/{quote(name, safe='/')}"
        try:
            prior = _obj(self._get(f"/repos/{repo}/git/ref/tags/{quote(name, safe='/')}"))
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable("ref pre-read unavailable; no write attempted") from None
            raise
        if _sub(prior, "object").get("sha") != expected_sha:
            raise Refused("ref changed")
        data = self.client._call("DELETE", path, None, bearer=self.bearer)
        return {"deleted": True, "ref": "refs/tags/" + name}

    def _queue_pr_node(self, repo, number, sha=None):
        try:
            prior = _obj(self._get(f"/repos/{repo}/pulls/{number}"))
            node = prior.get("node_id")
            head = _sub(prior, "head").get("sha")
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "queue PR pre-read unavailable; no write attempted"
                ) from None
            raise
        if not isinstance(node, str) or not re.fullmatch(r"[A-Za-z0-9_/=+-]{1,200}", node):
            raise Refused("queue PR node unavailable")
        if sha is not None and (head != sha or prior.get("state") != "open"):
            raise Refused("queue PR head or state changed")
        return node

    @staticmethod
    def _queue_receipt(value, node):
        if not isinstance(value, dict):
            raise RelayGitHubError(502, "queue outcome unverifiable")
        if (
            not isinstance(value.get("id"), str)
            or not value["id"]
            or not isinstance(value.get("pullRequest"), dict)
            or value["pullRequest"].get("id") != node
        ):
            raise RelayGitHubError(502, "queue outcome unverifiable")
        return {"id": value["id"], "pull_request_id": node}

    def wf_merge_queue_entry(self, repo, args):
        _only(args, ("repo", "number"))
        number = _int(args, "number")
        owner, name = repo.split("/")
        query = "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){pullRequest(number:$number){id mergeQueueEntry{id state position jump enqueuedAt}}}}"
        result = self._fixed_graph(
            query,
            {"owner": owner, "name": name, "number": number},
            "repository",
            write=False,
        )
        pull = _sub(result, "pullRequest")
        if not isinstance(pull.get("id"), str) or "mergeQueueEntry" not in pull:
            raise RelayGitHubError(502, "queue read unverifiable")
        entry = pull["mergeQueueEntry"]
        if entry is not None:
            if (
                not isinstance(entry, dict)
                or not isinstance(entry.get("id"), str)
                or not entry["id"]
                or entry.get("state")
                not in ("AWAITING_CHECKS", "LOCKED", "MERGEABLE", "QUEUED", "UNMERGEABLE")
                or isinstance(entry.get("position"), bool)
                or not isinstance(entry.get("position"), int)
                or entry["position"] < 1
                or type(entry.get("jump")) is not bool
                or not isinstance(entry.get("enqueuedAt"), str)
            ):
                raise RelayGitHubError(502, "queue read unverifiable")
            entry = {k: entry[k] for k in ("id", "state", "position", "jump", "enqueuedAt")}
        return {"entry": entry}

    def wf_merge_queue_enqueue(self, repo, args):
        _only(args, ("repo", "number", "expected_sha"))
        number, sha = _int(args, "number"), _sha(args, "expected_sha")
        node = self._queue_pr_node(repo, number, sha)
        query = "mutation($id:ID!,$sha:GitObjectID!){enqueuePullRequest(input:{pullRequestId:$id,expectedHeadOid:$sha,jump:false}){mergeQueueEntry{id pullRequest{id}}}}"
        try:
            result = self._fixed_graph(query, {"id": node, "sha": sha}, "enqueuePullRequest")
        except RelayGitHubError as exc:
            entry = self._queue_readback_after_definite_error(repo, number, exc)
            if entry is not None:
                return {"entry": {"id": entry["id"], "pull_request_id": node}}
            raise QueueRefused(
                "GitHub declined the enqueue and the PR is not queued",
                code=getattr(exc, "code", None),
            ) from None
        return {"entry": self._queue_receipt(result.get("mergeQueueEntry"), node)}

    # GraphQL error types GitHub uses for a definite refusal.  The error is kept only when every error in the
    # answer has the same one of these types (see _fixed_graph), never as provider text.
    _QUEUE_DEFINITE_CODES = QUEUE_GRAPHQL_CODES

    def _queue_readback_after_definite_error(self, repo, number, exc):
        """The PR's queue entry (or None) read back after a typed GraphQL refusal of a queue mutation.

        A queue entry is per PR, so a repeated enqueue or dequeue cannot duplicate anything, and a typed GitHub
        refusal plus a read that shows the state is a settled outcome, not an unknown one.  Anything else (a 5xx,
        a timeout, an untyped or mixed error, an unreadable read-back) re-raises the original error, which keeps
        the idempotency key held as unknown."""
        if getattr(exc, "code", None) not in self._QUEUE_DEFINITE_CODES:
            raise exc
        try:
            return self.wf_merge_queue_entry(repo, {"repo": repo, "number": number})["entry"]
        except (RelayGitHubError, PreReadUnavailable, Refused, ValueError):
            raise exc from None

    def wf_merge_queue_dequeue(self, repo, args):
        _only(args, ("repo", "number", "expected_sha"))
        number, sha = _int(args, "number"), _sha(args, "expected_sha")
        node = self._queue_pr_node(repo, number, sha)
        query = "mutation($id:ID!){dequeuePullRequest(input:{id:$id}){mergeQueueEntry{id pullRequest{id}}}}"
        try:
            result = self._fixed_graph(query, {"id": node}, "dequeuePullRequest")
        except RelayGitHubError as exc:
            entry = self._queue_readback_after_definite_error(repo, number, exc)
            # Either way GitHub declined and the read-back settles it: the PR is still queued, or it was not queued.
            raise QueueRefused(
                "GitHub declined the dequeue and the PR is still queued"
                if entry is not None
                else "GitHub declined the dequeue and the PR is not queued",
                code=getattr(exc, "code", None),
            ) from None
        return {"entry": self._queue_receipt(result.get("mergeQueueEntry"), node)}

    def _pr_read(self, repo, number):
        """The PR and its checked node id, read before any write."""
        try:
            data = _obj(self._get(f"/repos/{repo}/pulls/{number}"))
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable("PR pre-read unavailable; no write attempted") from None
            raise
        node = data.get("node_id")
        if not isinstance(node, str) or not re.fullmatch(r"[A-Za-z0-9_/=+-]{1,200}", node):
            raise Refused("PR node unavailable")
        # These fields decide whether a write happens, so a wrong type stops it rather than slipping past a guard.
        head = data.get("head")
        if (
            any(key in data and not isinstance(data[key], bool) for key in ("draft", "merged"))
            or ("state" in data and data["state"] not in ("open", "closed"))
            or (
                head is not None
                and not (isinstance(head, dict) and _SHA.fullmatch(str(head.get("sha"))))
            )
        ):
            raise PreReadUnavailable("PR pre-read has an unexpected shape; no write attempted")
        return data, node

    def _pr_node(self, repo, number):
        return self._pr_read(repo, number)[1]

    def _fixed_graph(self, query, variables, field, write=True, reason_of=None):
        try:
            data = self.client._call(
                "POST",
                "/graphql",
                {"query": query, "variables": variables},
                bearer=self.bearer,
            )
        except RelayGitHubError as exc:
            if write and (exc.status in (0, 408) or exc.status >= 500):
                raise RelayGitHubError(502, "GraphQL outcome unverifiable") from None
            raise
        # GraphQL HTTP200 errors may follow partial mutation application; never call them definitely unsent.
        # Retain only a fixed error type, never provider messages, paths or extensions.
        errors = data.get("errors") if isinstance(data, dict) else None
        error_code = None
        fixed_reason = None
        if isinstance(errors, list) and 1 <= len(errors) <= 20:
            kinds = [error.get("type") if isinstance(error, dict) else None for error in errors]
            allowed = {"FORBIDDEN", "NOT_FOUND", "UNPROCESSABLE", "RATE_LIMITED"}
            if all(isinstance(kind, str) and kind in allowed for kind in kinds):
                if len(set(kinds)) == 1:
                    error_code = "graphql_" + kinds[0].lower()
            if reason_of is not None:
                # The provider's own reason, classified into a fixed string.  The
                # message itself is never kept, logged or returned.
                for error in errors:
                    if isinstance(error, dict):
                        fixed_reason = reason_of(error.get("message"))
                        if fixed_reason is not None:
                            break
        if (
            not isinstance(data, dict)
            or data.get("errors")
            or not isinstance(data.get("data"), dict)
        ):
            raise GraphQLRefused(
                502, "GraphQL outcome unverifiable", code=error_code, fixed_reason=fixed_reason
            )
        result = data["data"].get(field)
        if not isinstance(result, dict):
            raise RelayGitHubError(502, "GraphQL result unverifiable")
        return result

    def wf_pr_draft(self, repo, args):
        _only(args, ("repo", "number"))
        data, node = self._pr_read(repo, _int(args, "number"))
        # GitHub answers a transition to the state a PR already has with an error, which reads as an unknown outcome.
        if data.get("draft") is True:
            return {"pull": {"id": node, "isDraft": True}}
        query = "mutation($id: ID!) { convertPullRequestToDraft(input:{pullRequestId:$id}) { pullRequest { id isDraft } } }"
        result = self._fixed_graph(query, {"id": node}, "convertPullRequestToDraft")
        pull = _sub(result, "pullRequest")
        if pull.get("id") != node or pull.get("isDraft") is not True:
            raise RelayGitHubError(502, "PR mutation outcome unverifiable")
        return {"pull": pull}

    def wf_pr_ready(self, repo, args):
        _only(args, ("repo", "number"))
        data, node = self._pr_read(repo, _int(args, "number"))
        if data.get("draft") is False:
            return {"pull": {"id": node, "isDraft": False}}
        query = "mutation($id: ID!) { markPullRequestReadyForReview(input:{pullRequestId:$id}) { pullRequest { id isDraft } } }"
        result = self._fixed_graph(query, {"id": node}, "markPullRequestReadyForReview")
        pull = _sub(result, "pullRequest")
        if pull.get("id") != node or pull.get("isDraft") is not False:
            raise RelayGitHubError(502, "PR mutation outcome unverifiable")
        return {"pull": pull}

    def _pr_set_state(self, repo, args, mutation, wanted):
        # Checked before any read, so a malformed value costs no token and no outcome row.
        expected = _sha(args, "expected_head_sha") if "expected_head_sha" in args else None
        data, node = self._pr_read(repo, _int(args, "number"))
        if data.get("merged") is True:
            raise Refused("a merged PR cannot change state")
        if expected is not None:
            head = data.get("head")
            if not isinstance(head, dict) or head.get("sha") != expected:
                raise Refused("PR head moved")
        # The fleet's other PR tools report state in lower case, as GitHub's REST API does.
        if data.get("state") == wanted.lower():
            return {"pull": {"id": node, "state": wanted.lower()}}
        query = (
            "mutation($id: ID!) { %s(input:{pullRequestId:$id}) { pullRequest { id state } } }"
            % mutation
        )
        pull = _sub(self._fixed_graph(query, {"id": node}, mutation), "pullRequest")
        if pull.get("id") != node or pull.get("state") != wanted:
            raise RelayGitHubError(502, "PR mutation outcome unverifiable")
        return {"pull": {"id": node, "state": wanted.lower()}}

    def wf_pr_reopen(self, repo, args):
        """Reopen a closed PR.  GitHub refuses a merged one.  Closing is wf_pr_close, with its required pins and receipt.

        expected_head_sha, when given, is checked against a read just before the write.  It narrows the race and does not
        close it:  the write names the PR, not its head.
        """
        _only(args, ("repo", "number", "expected_head_sha"))
        return self._pr_set_state(repo, args, "reopenPullRequest", "OPEN")

    def wf_automerge_disable(self, repo, args):
        _only(args, ("repo", "number"))
        node = self._pr_node(repo, _int(args, "number"))
        query = "mutation($id: ID!) { disablePullRequestAutoMerge(input:{pullRequestId:$id}) { pullRequest { id autoMergeRequest { enabledAt } } } }"
        result = self._fixed_graph(query, {"id": node}, "disablePullRequestAutoMerge")
        pull = _sub(result, "pullRequest")
        if (
            pull.get("id") != node
            or "autoMergeRequest" not in pull
            or pull["autoMergeRequest"] is not None
        ):
            raise RelayGitHubError(502, "PR mutation outcome unverifiable")
        return {"pull": pull}

    def _automerge_state(self, repo, number, node, method):
        """Read auto-merge after an uncertain enable.  None means still unreadable.

        False means a matching read showed it off.  "mismatch" means it is armed
        with a different method.  A dict is the confirmed receipt for `method`,
        or, on a merge-queue branch, the queue entry GitHub put the pull
        request into instead of arming auto-merge (OPS-1166).
        The read is GraphQL: the REST auto_merge field can stay stale.
        """
        owner, name = repo.split("/", 1)
        query = (
            "query($owner:String!,$name:String!,$number:Int!){"
            "repository(owner:$owner,name:$name){pullRequest(number:$number){"
            "id autoMergeRequest{enabledAt mergeMethod} "
            "mergeQueueEntry{id state position jump enqueuedAt}}}}"
        )
        try:
            result = self._fixed_graph(
                query,
                {"owner": owner, "name": name, "number": number},
                "repository",
                write=False,
            )
        except RelayGitHubError:
            return None
        pull = _sub(result, "pullRequest")
        if pull.get("id") != node or "autoMergeRequest" not in pull:
            return None
        arm = pull.get("autoMergeRequest")
        if arm is None:
            # On a merge-queue branch GitHub enqueues an already-mergeable
            # pull request directly and leaves autoMergeRequest null, so a
            # queued entry is a successful enable, not a refusal (OPS-1166).
            entry = _queue_entry_receipt(pull.get("mergeQueueEntry"))
            if entry is not None:
                return {"id": node, "mergeQueueEntry": entry}
            if "mergeQueueEntry" in pull and pull["mergeQueueEntry"] is not None:
                return None
            return False
        if not isinstance(arm, dict):
            return None
        seen = arm.get("mergeMethod")
        enabled = arm.get("enabledAt")
        if seen not in ("SQUASH", "MERGE", "REBASE") or not isinstance(enabled, str) or not enabled:
            return None
        if seen != method:
            return "mismatch"
        return {"id": node, "autoMergeRequest": {"enabledAt": enabled}}

    def wf_automerge_enable(self, repo, args):
        _only(args, ("repo", "number", "method"))
        method = _enum(args, "method", ("SQUASH", "MERGE", "REBASE"))
        number = _int(args, "number")
        node = self._pr_node(repo, number)
        query = (
            "mutation($id: ID!, $method: PullRequestMergeMethod!) { "
            "enablePullRequestAutoMerge(input:{pullRequestId:$id,mergeMethod:$method}) { "
            "pullRequest { id autoMergeRequest { enabledAt mergeMethod } "
            "mergeQueueEntry { id state position jump enqueuedAt } } } }"
        )
        try:
            result = self._fixed_graph(
                query,
                {"id": node, "method": method},
                "enablePullRequestAutoMerge",
                reason_of=_auto_merge_refusal,
            )
            pull = _sub(result, "pullRequest")
            arm = pull.get("autoMergeRequest")
            if pull.get("id") != node or not isinstance(arm, dict):
                # A merge-queue branch can take the pull request straight
                # into the queue:  the mutation succeeded, autoMergeRequest
                # stays null, and the queue entry is the receipt (OPS-1166).
                entry = _queue_entry_receipt(pull.get("mergeQueueEntry"))
                if pull.get("id") == node and entry is not None:
                    return {"pull": {"id": node, "mergeQueueEntry": entry}}
                raise RelayGitHubError(502, "auto-merge outcome unverifiable")
            seen = arm.get("mergeMethod")
            if seen is not None and seen != method:
                raise RelayGitHubError(502, "auto-merge outcome unverifiable")
            return {"pull": pull}
        except RelayGitHubError as exc:
            # A lost response or a GraphQL error is not proof the mutation was
            # refused.  One read settles it.  The mutation is not sent again.
            if exc.status not in (0, 408) and exc.status < 500:
                raise
            settled = self._automerge_state(repo, number, node, method)
            if settled is None:
                raise
            if settled == "mismatch":
                raise Refused(AUTO_MERGE_OTHER_METHOD)
            if settled is False:
                # A typed GraphQL refusal (forbidden, not found, unprocessable)
                # is permanent.  A lost response, or a rate limit, can be sent again.
                code = exc.code if isinstance(exc.code, str) else ""
                if code in ("graphql_forbidden", "graphql_not_found", "graphql_unprocessable"):
                    # GitHub's own reason, classified into a fixed string, so the
                    # caller knows whether to wait for checks, resolve a conflict
                    # or stop.  The provider's prose is not part of the answer.
                    # A message that matches no known reason is not read as
                    # mystery when the pull request can merge as it stands (OPS-1191).
                    reason = getattr(exc, "fixed_reason", None)
                    if reason is None and self._pr_can_merge_now(repo, number):
                        reason = AUTO_MERGE_REFUSED_READY
                    raise Refused(reason or AUTO_MERGE_REFUSED)
                raise Refused(AUTO_MERGE_NOT_ARMED)
            return {"pull": settled}

    def _pr_can_merge_now(self, repo, number):
        """True when a fresh read shows the pull request can be merged as it stands.

        The read is the REST one that precedes every pull-request write.  Any failure, and
        any shape it does not know, answers False, so the generic refusal stands (OPS-1191).
        """
        try:
            data = self._get(f"/repos/{repo}/pulls/{number}")
        except RelayGitHubError:
            return False
        return (
            isinstance(data, dict)
            and data.get("mergeable") is True
            and data.get("mergeable_state") == "clean"
        )

    def _review_thread_state(self, repo, args, resolved):
        _only(args, ("repo", "number", "thread_id"))
        number = _int(args, "number")
        thread = args.get("thread_id")
        if not isinstance(thread, str) or not re.fullmatch(r"[A-Za-z0-9_/=+-]{1,200}", thread):
            raise Refused("invalid thread_id")
        # A caller node ID is never trusted as a global selector: first bind it to
        # the chosen repository and PR.  The membership read pages the PR's review
        # threads (100 per page, at most 50 pages) until the ID is found;  refuse a
        # node ID outside that bounded membership.
        owner, name = repo.split("/")
        query = "query($owner:String!, $name:String!, $number:Int!, $cursor:String) { repository(owner:$owner,name:$name) { pullRequest(number:$number) { reviewThreads(first:100, after:$cursor) { nodes { id } pageInfo { hasNextPage endCursor } } } } }"
        cursor = None
        found = False
        for _page in range(50):
            try:
                result = self._fixed_graph(
                    query,
                    {"owner": owner, "name": name, "number": number, "cursor": cursor},
                    "repository",
                    write=False,
                )
            except RelayGitHubError as exc:
                if exc.status in (0, 408) or exc.status >= 500:
                    raise PreReadUnavailable(
                        "thread membership pre-read unavailable; no write attempted"
                    ) from None
                raise
            threads_page = _sub(_sub(result, "pullRequest"), "reviewThreads")
            threads = threads_page.get("nodes")
            if not isinstance(threads, list):
                break
            if any(isinstance(x, dict) and x.get("id") == thread for x in threads):
                found = True
                break
            page_info = threads_page.get("pageInfo")
            if not isinstance(page_info, dict):
                raise Refused("invalid review thread pagination pageInfo")
            has_next = page_info.get("hasNextPage")
            if not isinstance(has_next, bool):
                raise Refused("invalid review thread pagination hasNextPage")
            if not has_next:
                break
            cursor = page_info.get("endCursor")
            if not isinstance(cursor, str) or not cursor:
                raise Refused("invalid review thread pagination endCursor")
        if not found:
            raise Refused("thread not in bounded repository PR membership page")
        field = "resolveReviewThread" if resolved else "unresolveReviewThread"
        mutation = (
            "mutation($id:ID!) { resolveReviewThread(input:{threadId:$id}) { thread { id isResolved } } }"
            if resolved
            else "mutation($id:ID!) { unresolveReviewThread(input:{threadId:$id}) { thread { id isResolved } } }"
        )
        result = self._fixed_graph(mutation, {"id": thread}, field)
        receipt = _sub(result, "thread")
        if (
            receipt.get("id") != thread
            or not isinstance(receipt.get("isResolved"), bool)
            or receipt["isResolved"] != resolved
        ):
            raise RelayGitHubError(502, "thread state outcome unverifiable")
        return {"thread": {"id": thread, "isResolved": resolved}}

    def wf_review_thread_resolve(self, repo, args):
        _only(args, ("repo", "number", "thread_id"))
        return self._review_thread_state(repo, args, True)

    def wf_review_thread_unresolve(self, repo, args):
        _only(args, ("repo", "number", "thread_id"))
        return self._review_thread_state(repo, args, False)

    def wf_review_thread_comments(self, repo, args):
        """Bounded reply page; text is untrusted and head observations not atomic."""
        _only(args, ("repo", "number", "thread_id", "expected_head_sha", "cursor"))
        number, head = _int(args, "number"), _sha(args, "expected_head_sha")
        thread_id, cursor = args.get("thread_id"), args.get("cursor")
        if not isinstance(thread_id, str) or not re.fullmatch(
            r"PRRT_[A-Za-z0-9_-]{1,200}", thread_id
        ):
            raise Refused("invalid review thread")
        if cursor is not None and (
            not isinstance(cursor, str) or not re.fullmatch(r"[A-Za-z0-9_/=+-]{1,256}", cursor)
        ):
            raise Refused("invalid cursor")
        self._pull_at_commit(repo, number, head)
        query = "query($id:ID!, $cursor:String) { node(id:$id) { ... on PullRequestReviewThread { id isResolved isOutdated pullRequest { number repository { nameWithOwner } } comments(first:5, after:$cursor) { pageInfo { hasNextPage endCursor } nodes { databaseId:fullDatabaseId body url author { login } replyTo { databaseId:fullDatabaseId } pullRequestReview { databaseId:fullDatabaseId commit { oid } } } } } } }"
        thread = self._fixed_graph(query, {"id": thread_id, "cursor": cursor}, "node", write=False)

        def bad():
            raise RelayGitHubError(502, "review thread page unverifiable")

        if not isinstance(thread, dict) or thread.get("id") != thread_id:
            bad()
        pull = thread.get("pullRequest")
        if (
            not isinstance(pull, dict)
            or type(pull.get("number")) is not int
            or pull["number"] != number
            or not isinstance(pull.get("repository"), dict)
            or pull["repository"].get("nameWithOwner") != repo
        ):
            bad()
        if type(thread.get("isResolved")) is not bool or type(thread.get("isOutdated")) is not bool:
            bad()
        connection = thread.get("comments")
        if (
            not isinstance(connection, dict)
            or not isinstance(connection.get("nodes"), list)
            or len(connection["nodes"]) > 5
        ):
            bad()
        page = connection.get("pageInfo")
        if not isinstance(page, dict) or type(page.get("hasNextPage")) is not bool:
            bad()
        end = page.get("endCursor")
        if end is not None and (
            not isinstance(end, str) or not re.fullmatch(r"[A-Za-z0-9_/=+-]{1,256}", end)
        ):
            bad()
        if page["hasNextPage"] and (not end or end == cursor or not connection["nodes"]):
            bad()

        def identifier(value):
            if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,11}", value):
                value = int(value)
            if type(value) is not int or not 0 < value <= 10**12:
                bad()
            return value

        rows, seen, total = [], set(), 0
        for row in connection["nodes"]:
            if not isinstance(row, dict):
                bad()
            row["databaseId"] = identifier(row.get("databaseId"))
            if row["databaseId"] in seen:
                bad()
            seen.add(row["databaseId"])
            body = row.get("body")
            if not isinstance(body, str) or "\x00" in body:
                bad()
            try:
                body_size = len(body.encode("utf-8"))
            except UnicodeEncodeError:
                raise RelayGitHubError(502, "PR discussion body unverifiable") from None
            if body_size > 65536:
                bad()
            total += body_size
            if total > 131072:
                bad()
            author, review, reply = (
                row.get("author"),
                row.get("pullRequestReview"),
                row.get("replyTo"),
            )
            if author is not None and (
                not isinstance(author, dict)
                or not isinstance(author.get("login"), str)
                or len(author["login"]) > 100
            ):
                bad()
            if (
                not isinstance(review, dict)
                or not isinstance(review.get("commit"), dict)
                or not isinstance(review["commit"].get("oid"), str)
                or not _SHA.fullmatch(review["commit"]["oid"])
            ):
                bad()
            if reply is not None and (not isinstance(reply, dict) or not reply.get("databaseId")):
                bad()
            review["databaseId"] = identifier(review.get("databaseId"))
            if reply is not None:
                reply["databaseId"] = identifier(reply.get("databaseId"))
            url = row.get("url")
            if (
                not isinstance(url, str)
                or url != f"https://github.com/{repo}/pull/{number}#discussion_r{row['databaseId']}"
            ):
                bad()
            withheld = bool(
                find_secret(body)
                or self.bearer
                and self.bearer in body
                or re.search(
                    PROVIDER_PATTERN + "|xox[baprs]-[A-Za-z0-9-]{20,}|AKIA[0-9A-Z]{16}", body
                )
            )
            rows.append(
                {
                    "id": row["databaseId"],
                    "body": "<withheld: credential-shaped text>" if withheld else body,
                    "body_withheld": withheld,
                    "url": url,
                    "author": author["login"] if author else None,
                    "review_id": review["databaseId"],
                    "commit_id": review["commit"]["oid"],
                    "reply_to_id": reply["databaseId"] if reply else None,
                }
            )
        self._pull_at_commit(repo, number, head)
        return self._context_size(
            {
                "number": number,
                "head_sha": head,
                "thread_id": thread_id,
                "is_resolved": thread["isResolved"],
                "is_outdated": thread["isOutdated"],
                "comments": rows,
                "has_more": page["hasNextPage"],
                "end_cursor": end,
                "snapshot": False,
            }
        )

    def wf_review_threads(self, repo, args):
        _only(args, ("repo", "number", "cursor"))
        number = _int(args, "number")
        cursor = args.get("cursor")
        if cursor is not None and (
            not isinstance(cursor, str) or not re.fullmatch(r"[A-Za-z0-9_/=+-]{1,256}", cursor)
        ):
            raise Refused("invalid cursor")
        owner, name = repo.split("/")
        query = "query($owner:String!, $name:String!, $number:Int!, $cursor:String) { repository(owner:$owner,name:$name) { pullRequest(number:$number) { reviewThreads(first:5, after:$cursor) { pageInfo { hasNextPage endCursor } nodes { id isResolved isOutdated path line comments(first:2) { nodes { id databaseId body author { login } } pageInfo { hasNextPage endCursor } } } } } } }"
        result = self._fixed_graph(
            query,
            {"owner": owner, "name": name, "number": number, "cursor": cursor},
            "repository",
            write=False,
        )
        threads = _sub(_sub(result, "pullRequest"), "reviewThreads")
        if not isinstance(threads.get("nodes"), list):
            raise RelayGitHubError(502, "thread result unverifiable")
        return {"threads": threads}

    def wf_assignees_add(self, repo, args):
        _only(
            args,
            (
                "repo",
                "number",
                "assignees",
            ),
        )
        number = _int(args, "number")
        assignees = args.get("assignees")
        if (
            not isinstance(assignees, list)
            or not 1 <= len(assignees) <= 10
            or any(
                not isinstance(v, str)
                or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", v)
                for v in assignees
            )
        ):
            raise Refused("invalid assignees")
        path = f"/repos/{repo}/issues/{number}/assignees"
        data = self.client._call("POST", path, {"assignees": assignees}, bearer=self.bearer)
        result = _obj(data)
        if (
            not isinstance(result.get("id"), int)
            or isinstance(result.get("id"), bool)
            or result["id"] <= 0
            or result.get("number") != number
            or not isinstance(result.get("assignees"), list)
        ):
            raise RelayGitHubError(502, "assignee outcome unverifiable")
        logins = []
        for item in result["assignees"]:
            login = item.get("login") if isinstance(item, dict) else None
            if not isinstance(login, str) or not re.fullmatch(
                r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", login
            ):
                raise RelayGitHubError(502, "assignee outcome unverifiable")
            logins.append(login)
        requested = {x.lower() for x in assignees}
        actual = {x.lower() for x in logins}
        if not requested <= actual:
            raise RelayGitHubError(502, "assignee state unverifiable")
        return {
            "result": {
                "id": result["id"],
                "number": number,
                "assignees": [{"login": x} for x in logins],
            }
        }

    def wf_assignees_remove(self, repo, args):
        _only(
            args,
            (
                "repo",
                "number",
                "assignees",
            ),
        )
        number = _int(args, "number")
        assignees = args.get("assignees")
        if (
            not isinstance(assignees, list)
            or not 1 <= len(assignees) <= 10
            or any(
                not isinstance(v, str)
                or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", v)
                for v in assignees
            )
        ):
            raise Refused("invalid assignees")
        path = f"/repos/{repo}/issues/{number}/assignees"
        data = self.client._call("DELETE", path, {"assignees": assignees}, bearer=self.bearer)
        result = _obj(data)
        if (
            not isinstance(result.get("id"), int)
            or isinstance(result.get("id"), bool)
            or result["id"] <= 0
            or result.get("number") != number
            or not isinstance(result.get("assignees"), list)
        ):
            raise RelayGitHubError(502, "assignee outcome unverifiable")
        logins = []
        for item in result["assignees"]:
            login = item.get("login") if isinstance(item, dict) else None
            if not isinstance(login, str) or not re.fullmatch(
                r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", login
            ):
                raise RelayGitHubError(502, "assignee outcome unverifiable")
            logins.append(login)
        requested = {x.lower() for x in assignees}
        actual = {x.lower() for x in logins}
        if requested & actual:
            raise RelayGitHubError(502, "assignee state unverifiable")
        return {
            "result": {
                "id": result["id"],
                "number": number,
                "assignees": [{"login": x} for x in logins],
            }
        }

    def wf_issue_lock(self, repo, args):
        _only(
            args,
            (
                "repo",
                "number",
                "reason",
            ),
        )
        number = _int(args, "number")
        reason = _enum(args, "reason", ("off-topic", "too heated", "resolved", "spam"))
        path = f"/repos/{repo}/issues/{number}/lock"
        data = self.client._call("PUT", path, {"lock_reason": reason}, bearer=self.bearer)
        return {"completed": True}

    def wf_issue_unlock(self, repo, args):
        _only(
            args,
            (
                "repo",
                "number",
            ),
        )
        number = _int(args, "number")
        path = f"/repos/{repo}/issues/{number}/lock"
        data = self.client._call("DELETE", path, None, bearer=self.bearer)
        return {"completed": True}

    def wf_label_create(self, repo, args):
        _only(
            args,
            (
                "repo",
                "name",
                "color",
                "description",
            ),
        )
        name = self._text(args, "name", 100)
        color = self._text(args, "color", 1024)
        if not re.fullmatch(r"[0-9a-fA-F]{6}", color):
            raise Refused("invalid color")
        description = self._text(args, "description", 1024)
        path = f"/repos/{repo}/labels"
        data = self.client._call(
            "POST",
            path,
            {"name": name, "color": color, "description": description},
            bearer=self.bearer,
        )
        result = _obj(data)
        if (
            not isinstance(result.get("id"), int)
            or isinstance(result.get("id"), bool)
            or result["id"] <= 0
            or result.get("name") != name
            or not isinstance(result.get("color"), str)
            or result["color"].lower() != color.lower()
        ):
            raise RelayGitHubError(502, "label outcome unverifiable")
        return {"result": {k: result.get(k) for k in ("id", "name", "color", "description")}}

    def wf_label_delete(self, repo, args):
        _only(
            args,
            (
                "repo",
                "name",
            ),
        )
        name = self._text(args, "name", 100)
        path = "/repos/" + repo + "/labels/" + quote(name, safe="")
        data = self.client._call("DELETE", path, None, bearer=self.bearer)
        return {"completed": True}

    def wf_workflow_enable(self, repo, args):
        _only(args, ("repo", "workflow_id"))
        value = _int(args, "workflow_id")
        self.client._call(
            "PUT",
            f"/repos/{repo}/actions/workflows/{value}/enable",
            None,
            bearer=self.bearer,
            expected_status=204,
        )
        return {"completed": True, "workflow_id": value, "state": "enabled"}

    def wf_workflow_disable(self, repo, args):
        _only(args, ("repo", "workflow_id"))
        value = _int(args, "workflow_id")
        self.client._call(
            "PUT",
            f"/repos/{repo}/actions/workflows/{value}/disable",
            None,
            bearer=self.bearer,
            expected_status=204,
        )
        return {"completed": True, "workflow_id": value, "state": "disabled"}

    def wf_run_delete(self, repo, args):
        _only(args, ("repo", "run_id"))
        value = _int(args, "run_id")
        self.client._call(
            "DELETE",
            f"/repos/{repo}/actions/runs/{value}",
            None,
            bearer=self.bearer,
            expected_status=204,
        )
        return {"completed": True, "run_id": value}

    def wf_artifact_delete(self, repo, args):
        _only(args, ("repo", "artifact_id"))
        value = _int(args, "artifact_id")
        self.client._call(
            "DELETE",
            f"/repos/{repo}/actions/artifacts/{value}",
            None,
            bearer=self.bearer,
            expected_status=204,
        )
        return {"completed": True, "artifact_id": value}

    # ---- reads ----
    def wf_pr_get(self, repo, args):
        _only(
            args,
            (
                "repo",
                "number",
            ),
        )
        number = _int(args, "number")
        data = self._get(f"/repos/{repo}/pulls/{number}")
        pull = _obj(data)
        for key in ("title", "body"):
            value = pull.get(key)
            if value is not None and (not isinstance(value, str) or find_secret(value)):
                raise Refused("credential-shaped or invalid PR text refused")
        return {"pull": pull}

    def wf_pr_reviews(self, repo, args):
        _only(
            args,
            (
                "repo",
                "number",
                "per_page",
            ),
        )
        number = _int(args, "number")
        per_page = _page(args)
        data = self._get(f"/repos/{repo}/pulls/{number}/reviews?per_page={per_page}")
        return {"reviews": _arr(data)[:MAX_PAGE], "complete": False}

    def wf_pr_comments(self, repo, args):
        _only(
            args,
            (
                "repo",
                "number",
                "per_page",
                "page",
            ),
        )
        number = _int(args, "number")
        per_page = _page(args)
        path = f"/repos/{repo}/pulls/{number}/comments?per_page={per_page}"
        if "page" in args:
            page = _int(args, "page", 1, 1000)
            path += f"&page={page}"
        data = self._get(path)
        return {"comments": _arr(data)[:MAX_PAGE], "complete": False}

    def wf_issue_comments(self, repo, args):
        _only(
            args,
            (
                "repo",
                "number",
                "per_page",
            ),
        )
        number = _int(args, "number")
        per_page = _page(args)
        data = self._issues_get(repo, f"/repos/{repo}/issues/{number}/comments?per_page={per_page}")
        return {"comments": _arr(data)[:MAX_PAGE], "complete": False}

    def wf_commit_get(self, repo, args):
        _only(
            args,
            (
                "repo",
                "sha",
            ),
        )
        sha = _sha(args, "sha")
        try:
            data = self._get(f"/repos/{repo}/commits/{sha}")
        except RelayGitHubError as exc:
            # The same refusal as the bounded read (AFC-933):  the commit object
            # exists, so its fields are read from the git database.  A transport
            # failure is not a refusal and is never retried here.
            if not self._commit_read_refused(exc):
                raise
            row = self._commit_from_git_database(repo, sha)["commit"]
            # The same fields the REST shape carries, so a caller that reads
            # commit.tree, commit.author or commit.committer finds them here too.
            return {
                "commit": {
                    "sha": row["sha"],
                    "commit": {
                        "tree": {"sha": row["tree_sha"]},
                        "message": row["message"],
                        "author": row["author"],
                        "committer": row["committer"],
                    },
                    "parents": [{"sha": parent} for parent in row["parents"]],
                }
            }
        return {"commit": _obj(data)}

    def wf_compare(self, repo, args):
        _only(
            args,
            (
                "repo",
                "base",
                "head",
            ),
        )
        base = quote(_ref(args, "base"), safe="")
        head = quote(_ref(args, "head"), safe="")
        data = self.client._call(
            "GET", f"/repos/{repo}/compare/{base}...{head}", bearer=self.bearer, compare_read=True
        )
        return {"comparison": _fit_comparison(_obj(data))}

    def wf_branch_get(self, repo, args):
        _only(
            args,
            (
                "repo",
                "branch",
            ),
        )
        branch = quote(_ref(args, "branch"), safe="")
        data = self._get(f"/repos/{repo}/branches/{branch}")
        return {"branch": _obj(data)}

    def wf_installation_metadata(self, repo, args):
        _only(args, ("repo",))
        # check_shape stops here without credentials. Runtime dispatch uses the
        # authenticated seat's minter, never this installation-token handle.
        self._get("/installation-metadata-shape-only")
        raise Refused("installation metadata requires authenticated dispatcher")

    def wf_installation_repository_selection(self, repo, args):
        _only(args, ("repo",))
        # Runtime dispatch uses the own-App metadata custodian, not this handle.
        self._get("/installation-selection-shape-only")
        raise Refused("installation selection requires authenticated dispatcher")

    def _repo_settings_bearer(self, repo):
        """Bearer for wf_repo_get that lets GitHub show the merge settings.

        GitHub leaves the merge settings (allow_merge_commit, allow_squash_merge,
        allow_rebase_merge, allow_auto_merge, delete_branch_on_merge,
        allow_update_branch, web_commit_signoff_required and the merge-commit
        title/message formats) out of GET /repos/{repo} unless the
        token can read the repository's settings (Administration read).  The least
        permission for wf_repo_get is metadata:read, so those keys were absent (callers
        saw null).  When the seat's ceiling already holds administration, mint
        metadata + administration read for this one call;  otherwise, or when that mint
        fails, keep the least-permission bearer and the keys stay absent.  This never
        exceeds the seat's ceiling.
        """
        elevation = getattr(self, "_elevation", None)
        if elevation is None:
            return self.bearer
        minter, app_slug, ceiling = elevation
        required = {"metadata": "read", "administration": "read"}
        if _perm_within_ceiling(required, ceiling):
            return self.bearer
        try:
            token, _ = minter.token_for(app_slug, repo, required)
        except Exception:
            return self.bearer
        return token or self.bearer

    def wf_repo_get(self, repo, args):
        _only(args, ("repo",))
        # The repository object always comes from the least-permission (metadata:read)
        # token.  The settings-read token is used for one more read, and only the
        # merge settings are copied from it:  any other field GitHub shows only to a
        # settings reader (security_and_analysis, a filled temp_clone_token, ...) is
        # discarded with that response.
        data = dict(_obj(self._get(f"/repos/{repo}")))
        bearer = self._repo_settings_bearer(repo)
        if bearer is not self.bearer:
            try:
                wide = self.client._call("GET", f"/repos/{repo}", None, bearer=bearer)
            except RelayGitHubError:
                wide = None
            if isinstance(wide, dict) and wide.get("id") == data.get("id"):
                for key in _REPO_MERGE_SETTINGS:
                    if type(wide.get(key)) is bool:
                        data[key] = wide[key]
                for key in _REPO_MERGE_SETTING_ENUMS:
                    if isinstance(wide.get(key), str):
                        data[key] = wide[key]
        # temp_clone_token is a short-lived clone credential;  it never leaves the relay.
        if data.get("temp_clone_token"):
            del data["temp_clone_token"]
        return {"repository": data}

    def wf_branch_rules(self, repo, args):
        """Rules from every active ruleset that applies to one branch.

        GET /repos/{repo}/rules/branches/{branch}:  each row names the rule type, its
        parameters (for a pull_request rule, allowed_merge_methods and the review
        requirements) and the ruleset that supplies it.  Classic branch protection is
        not included;  it needs administration:read.
        """
        _only(args, ("repo", "branch", "per_page", "page"))
        name = _ref(args, "branch")
        limit = _page(args)
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        branch = quote(name, safe="")
        data = self._get(f"/repos/{repo}/rules/branches/{branch}?per_page={limit}&page={page}")
        if not isinstance(data, list) or len(data) > limit:
            raise RelayGitHubError(502, "branch rules page unverifiable")
        rules = []
        for item in data:
            params = item.get("parameters") if isinstance(item, dict) else None
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("type"), str)
                or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", item["type"])
                or type(item.get("ruleset_id")) is not int
                or item["ruleset_id"] <= 0
                or not isinstance(item.get("ruleset_source_type"), str)
                or not re.fullmatch(r"[A-Za-z]{1,32}", item["ruleset_source_type"])
                or not isinstance(item.get("ruleset_source"), str)
                or not 1 <= len(item["ruleset_source"]) <= 201
                or not (params is None or isinstance(params, dict))
            ):
                raise RelayGitHubError(502, "branch rule unverifiable")
            if params is not None:
                encoded = json.dumps(params, sort_keys=True)
                if len(encoded) > 16384:
                    raise RelayGitHubError(502, "branch rule parameters unverifiable")
                if find_secret(encoded) or self._provider_token_text(encoded):
                    raise Refused("credential-shaped branch rule parameters refused")
            rules.append(
                {
                    "type": item["type"],
                    "ruleset_id": item["ruleset_id"],
                    "ruleset_source_type": item["ruleset_source_type"],
                    "ruleset_source": item["ruleset_source"],
                    "parameters": params,
                }
            )
        return {"branch": name, "rules": rules, "page": page, "has_more": len(rules) == limit}

    def wf_rulesets(self, repo, args):
        """The repository's rulesets (summary rows:  no rules, conditions or bypass list).

        GET /repos/{repo}/rulesets.  includes_parents (default true) also lists the
        organization rulesets that target this repository.
        """
        _only(args, ("repo", "per_page", "page", "includes_parents"))
        limit = _page(args)
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        parents = args.get("includes_parents", True)
        if type(parents) is not bool:
            raise Refused("invalid includes_parents")
        flag = "true" if parents else "false"
        data = self._get(
            f"/repos/{repo}/rulesets?per_page={limit}&page={page}&includes_parents={flag}"
        )
        if not isinstance(data, list) or len(data) > limit:
            raise RelayGitHubError(502, "ruleset page unverifiable")
        rulesets = []
        for item in data:
            if (
                not isinstance(item, dict)
                or type(item.get("id")) is not int
                or item["id"] <= 0
                or not isinstance(item.get("source_type"), str)
                or not re.fullmatch(r"[A-Za-z]{1,32}", item["source_type"])
                or not isinstance(item.get("source"), str)
                or not 1 <= len(item["source"]) <= 201
                or item.get("enforcement") not in ("disabled", "active", "evaluate")
                or not (
                    item.get("target") is None
                    or isinstance(item["target"], str)
                    and re.fullmatch(r"[a-z_]{1,32}", item["target"])
                )
            ):
                raise RelayGitHubError(502, "ruleset unverifiable")
            rulesets.append(
                {
                    "id": item["id"],
                    "name": self._metadata_name(item.get("name"), 255),
                    "target": item.get("target"),
                    "source_type": item["source_type"],
                    "source": item["source"],
                    "enforcement": item["enforcement"],
                }
            )
        return {"rulesets": rulesets, "page": page, "has_more": len(rulesets) == limit}

    def wf_labels(self, repo, args):
        _only(
            args,
            (
                "repo",
                "per_page",
            ),
        )
        per_page = _page(args)
        data = self._get(f"/repos/{repo}/labels?per_page={per_page}")
        return {"labels": _arr(data)[:MAX_PAGE], "complete": False}

    def wf_workflows(self, repo, args):
        _only(
            args,
            (
                "repo",
                "per_page",
            ),
        )
        per_page = _page(args)
        data = self._get(f"/repos/{repo}/actions/workflows?per_page={per_page}")
        return {"workflows": _obj(data)}

    def wf_run_get(self, repo, args):
        _only(
            args,
            (
                "repo",
                "run_id",
            ),
        )
        run_id = _int(args, "run_id")
        data = self._get(f"/repos/{repo}/actions/runs/{run_id}")
        return {"run": _obj(data)}

    def wf_run_artifacts(self, repo, args):
        _only(
            args,
            (
                "repo",
                "run_id",
                "per_page",
            ),
        )
        run_id = _int(args, "run_id")
        per_page = _page(args)
        data = self._get(f"/repos/{repo}/actions/runs/{run_id}/artifacts?per_page={per_page}")
        return {"artifacts": _obj(data)}

    def wf_label_update(self, repo, args):
        """Update bounded metadata of an exact pre-read label, not archive or deletion."""
        _only(args, ("repo", "name", "expected_label_id", "new_name", "color", "description"))
        expected = _int(args, "expected_label_id")

        def text(key, limit, blank=False):
            value = args.get(key)
            if (
                not isinstance(value, str)
                or (not blank and not value.strip())
                or "\x00" in value
                or any(ord(c) < 32 or ord(c) == 127 for c in value)
            ):
                raise Refused("invalid label text")
            try:
                raw = value.encode("utf-8")
            except UnicodeEncodeError:
                raise Refused("invalid label text") from None
            if (
                len(raw) > limit
                or find_secret(value)
                or re.search(
                    PROVIDER_PATTERN + "|xox[baprs]-[A-Za-z0-9-]{20,}|AKIA[0-9A-Z]{16}",
                    value,
                )
            ):
                raise Refused("invalid label text")
            return value

        name, new_name = text("name", 100), text("new_name", 100)
        for value in (name, new_name):
            if any(segment in (".", "..") for segment in value.split("/")) or "%" in value:
                raise Refused("invalid label path text")
        description = text("description", 100, True)
        color = args.get("color")
        if not isinstance(color, str) or not re.fullmatch(r"[A-Fa-f0-9]{6}", color):
            raise Refused("invalid label color")
        path = f"/repos/{repo}/labels/{quote(name, safe='')}"
        try:
            old = self._get(path)
            if (
                not isinstance(old, dict)
                or type(old.get("id")) is not int
                or old.get("id") != expected
                or old.get("name") != name
            ):
                raise Refused("label identity does not match")
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable("label pre-read unavailable; no write attempted") from None
            raise
        result = self.client._call(
            "PATCH",
            path,
            {"new_name": new_name, "color": color, "description": description},
            bearer=self.bearer,
        )
        if (
            not isinstance(result, dict)
            or type(result.get("id")) is not int
            or result.get("id") != expected
            or result.get("name") != new_name
            or not isinstance(result.get("color"), str)
            or result["color"].lower() != color.lower()
            or result.get("description") != description
        ):
            raise RelayGitHubError(502, "label update receipt unverifiable")
        return {
            "label": {
                "id": expected,
                "name": new_name,
                "color": color.lower(),
                "description": description,
            }
        }

    def _read_pr_labels(self, owner, name, number):
        """One GraphQL page of a pull request's labels, or None when unreadable."""
        query = (
            "query($owner:String!,$name:String!,$number:Int!){"
            "repository(owner:$owner,name:$name){pullRequest(number:$number){"
            "labels(first:100){pageInfo{hasNextPage} nodes{id name color}}}}}"
        )
        try:
            result = self._fixed_graph(
                query,
                {"owner": owner, "name": name, "number": number},
                "repository",
                write=False,
            )
        except RelayGitHubError:
            return None
        connection = _sub(result, "pullRequest").get("labels")
        return connection if isinstance(connection, dict) else None

    def _graphql_label_receipt(self, labels, existing, nodes, connection):
        """REST-shaped rows for the labels this call asked for, from one GraphQL page."""
        page = connection.get("pageInfo") if isinstance(connection, dict) else None
        has_next = page.get("hasNextPage") if isinstance(page, dict) else None
        items = connection.get("nodes") if isinstance(connection, dict) else None
        if not isinstance(has_next, bool) or not isinstance(items, list):
            raise RelayGitHubError(502, "additive label receipt unverifiable")
        by_node = {}
        for item in items:
            if not isinstance(item, dict):
                raise RelayGitHubError(502, "additive label identity unverifiable")
            node_id = item.get("id")
            if isinstance(node_id, str) and _NODE_ID.fullmatch(node_id):
                by_node[node_id] = item
        rows = []
        for name in labels:
            folded = name.casefold()
            node_id = nodes.get(folded)
            item = by_node.get(node_id) if isinstance(node_id, str) else None
            if item is None:
                if has_next:
                    raise RelayGitHubError(502, "added labels not confirmed")
                raise Refused(LABEL_NOT_APPLIED)
            color = item.get("color")
            seen = item.get("name")
            if (
                not isinstance(seen, str)
                or seen.casefold() != folded
                or not isinstance(color, str)
                or not re.fullmatch(r"[A-Fa-f0-9]{6}", color)
            ):
                raise RelayGitHubError(502, "added label metadata unverifiable")
            rows.append({"id": existing[folded], "name": seen, "color": color.lower()})
        return rows

    def _labels_via_graphql(self, repo, number, labels, existing, nodes):
        """Apply labels on a pull request after the issues route returns 404.

        The issues route 404s when Issues are disabled.  addLabelsToLabelable
        still works on a pull request and needs the same issues:write token.
        An uncertain mutation is settled by one read and is not sent again.
        """
        try:
            pull = self._pr_read(repo, number)[0]
        except RelayGitHubError as exc:
            if exc.status == 404:
                raise Refused(LABEL_TARGET_NOT_FOUND) from None
            raise
        label_ids = []
        for name in labels:
            node_id = nodes.get(name.casefold())
            if not isinstance(node_id, str):
                raise Refused(LABEL_NOT_APPLIED)
            label_ids.append(node_id)
        owner, repo_name = repo.split("/", 1)
        mutation = (
            "mutation($id:ID!,$labelIds:[ID!]!){"
            "addLabelsToLabelable(input:{labelableId:$id,labelIds:$labelIds}){"
            "labelable{__typename ... on PullRequest{number labels(first:100){"
            "pageInfo{hasNextPage} nodes{id name color}}}}}}"
        )
        try:
            result = self._fixed_graph(
                mutation,
                {"id": pull["node_id"], "labelIds": label_ids},
                "addLabelsToLabelable",
            )
        except RelayGitHubError as exc:
            if exc.status not in (0, 408) and exc.status < 500:
                raise
            seen = self._read_pr_labels(owner, repo_name, number)
            if seen is None:
                raise
            return self._graphql_label_receipt(labels, existing, nodes, seen)
        labelable = _sub(result, "labelable")
        if labelable.get("__typename") != "PullRequest" or labelable.get("number") != number:
            raise RelayGitHubError(502, "additive label receipt unverifiable")
        connection = labelable.get("labels")
        if not isinstance(connection, dict):
            raise RelayGitHubError(502, "additive label receipt unverifiable")
        return self._graphql_label_receipt(labels, existing, nodes, connection)

    def wf_labels_add(self, repo, args):
        """Add an exact bounded label set without replacing unrelated issue/PR labels."""
        _only(args, ("repo", "number", "labels"))
        number = _int(args, "number")
        labels = args.get("labels")
        if not isinstance(labels, list) or not 1 <= len(labels) <= 20:
            raise Refused("invalid additive labels")
        for value in labels:
            if (
                not isinstance(value, str)
                or not value.strip()
                or not re.fullmatch(r"[A-Za-z0-9_. /-]{1,100}", value)
                or any(segment in (".", "..") for segment in value.split("/"))
                or find_secret(value)
                or re.search(PROVIDER_PATTERN, value)
            ):
                raise Refused("invalid additive label")
        folded = [x.casefold() for x in labels]
        if len(set(folded)) != len(folded):
            raise Refused("duplicate additive labels")
        # Existence is observed, not an atomic lock against concurrent deletion.
        # A missing label is a definite refusal:  the issues route 404s for that
        # too, and a bare 404 hid which of the two it was.
        existing = {}
        nodes = {}
        for name in labels:
            try:
                row = self._get(f"/repos/{repo}/labels/{quote(name, safe='')}")
            except RelayGitHubError as exc:
                if exc.status in (0, 408) or exc.status >= 500:
                    raise PreReadUnavailable(
                        "label pre-read unavailable; no write attempted"
                    ) from None
                if exc.status == 404:
                    raise Refused(LABEL_NOT_FOUND) from None
                raise
            node_id = row.get("node_id") if isinstance(row, dict) else None
            if (
                not isinstance(row, dict)
                or type(row.get("id")) is not int
                or row["id"] <= 0
                or not isinstance(row.get("name"), str)
                or row["name"].casefold() != name.casefold()
                or (node_id is not None and not isinstance(node_id, str))
                or (isinstance(node_id, str) and not _NODE_ID.fullmatch(node_id))
            ):
                raise Refused("additive label does not exist or identity mismatched")
            existing[name.casefold()] = row["id"]
            nodes[name.casefold()] = node_id
        try:
            data = self.client._call(
                "POST",
                f"/repos/{repo}/issues/{number}/labels",
                {"labels": labels},
                bearer=self.bearer,
            )
        except RelayGitHubError as exc:
            # Issues disabled:  GitHub 404s this route.  The label exists, so try
            # the pull-request mutation.  Any other status stays a GitHub refusal
            # or an unknown write, and is not retried here.
            if exc.status != 404:
                raise
            data = self._labels_via_graphql(repo, number, labels, existing, nodes)
        if not isinstance(data, list) or len(data) > 100:
            raise RelayGitHubError(502, "additive label receipt unverifiable")
        found = {}
        ids = set()
        for item in data:
            if (
                not isinstance(item, dict)
                or type(item.get("id")) is not int
                or item["id"] <= 0
                or not isinstance(item.get("name"), str)
            ):
                raise RelayGitHubError(502, "additive label identity unverifiable")
            name = item["name"]
            if not 1 <= len(name) <= 100 or name.casefold() in found or item["id"] in ids:
                raise RelayGitHubError(502, "additive label identity unverifiable")
            ids.add(item["id"])
            found[name.casefold()] = item
        if not set(folded).issubset(found):
            raise RelayGitHubError(502, "added labels not confirmed")
        # Return only requested label metadata, not unrelated labels or descriptions.
        result = []
        for name in folded:
            item = found[name]
            color = item.get("color")
            if (
                item["id"] != existing[name]
                or not isinstance(color, str)
                or not re.fullmatch(r"[A-Fa-f0-9]{6}", color)
                or not re.fullmatch(r"[A-Za-z0-9_. /-]{1,100}", item["name"])
                or find_secret(item["name"])
                or re.search(
                    PROVIDER_PATTERN,
                    item["name"],
                )
            ):
                raise RelayGitHubError(502, "added label metadata unverifiable")
            result.append({"id": item["id"], "name": item["name"], "color": color.lower()})
        return {"number": number, "added": result}

    def _pr_review_page(self, repo, args, review):
        number, head = _int(args, "number"), _sha(args, "expected_head_sha")
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        limit = _page(args)

        def verify_head():
            value = self._get(f"/repos/{repo}/pulls/{number}")
            if (
                not isinstance(value, dict)
                or type(value.get("number")) is not int
                or value["number"] != number
                or not isinstance(value.get("head"), dict)
                or value["head"].get("sha") != head
            ):
                raise Refused("PR head not matched")

        verify_head()
        endpoint = (
            f"/repos/{repo}/pulls/{number}/reviews"
            if review
            else f"/repos/{repo}/issues/{number}/comments"
        )
        rows = self._get(f"{endpoint}?per_page={limit}&page={page}")
        if not isinstance(rows, list) or len(rows) > limit:
            raise RelayGitHubError(502, "PR discussion page unverifiable")
        results = []
        ids = set()
        total = 0
        for row in rows:
            if (
                not isinstance(row, dict)
                or type(row.get("id")) is not int
                or row["id"] <= 0
                or row["id"] in ids
                or not isinstance(row.get("user"), dict)
            ):
                raise RelayGitHubError(502, "PR discussion identity unverifiable")
            ids.add(row["id"])
            user = row["user"]
            if (
                type(user.get("id")) is not int
                or user["id"] <= 0
                or not isinstance(user.get("login"), str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}(?:\[bot\])?", user["login"])
                or user.get("type") not in ("User", "Bot", "Organization")
            ):
                raise RelayGitHubError(502, "PR discussion author unverifiable")
            body = row.get("body")
            if not isinstance(body, str) or "\x00" in body:
                raise RelayGitHubError(502, "PR discussion body unverifiable")
            try:
                size = len(body.encode("utf-8"))
            except UnicodeEncodeError:
                raise RelayGitHubError(502, "PR discussion body unverifiable") from None
            total += size
            if size > 32768 or total > 262144:
                raise Refused("PR discussion page exceeds supported text size")
            withheld = bool(
                find_secret(body)
                or re.search(
                    PROVIDER_PATTERN + "|xox[baprs]-[A-Za-z0-9-]{20,}|AKIA[0-9A-Z]{16}",
                    body,
                )
            )
            item = {
                "id": row["id"],
                "author": {"id": user["id"], "login": user["login"], "type": user["type"]},
                "body": "<withheld: credential-shaped text>" if withheld else body,
                "body_withheld": withheld,
            }
            if review:
                if (
                    row.get("state")
                    not in ("APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED", "PENDING")
                    or not isinstance(row.get("commit_id"), str)
                    or not _SHA.fullmatch(row["commit_id"])
                ):
                    raise RelayGitHubError(502, "PR review commit/state unverifiable")
                item.update(state=row["state"], commit_id=row["commit_id"])
            results.append(item)
        verify_head()
        receipt = {
            "reviews" if review else "comments": results,
            "number": number,
            "head_sha": head,
            "page": page,
            "has_more": len(results) == limit,
        }
        # Match server JSON escaping, not only raw UTF-8 text.  Refuse whole page,
        # never silently clip or drop author/review records.
        if len(json.dumps(receipt).encode("utf-8")) > 262144:
            raise Refused("PR discussion serialized page exceeds supported size")
        return receipt

    def wf_pr_reviews_page(self, repo, args):
        _only(args, ("repo", "number", "expected_head_sha", "page", "per_page"))
        return self._pr_review_page(repo, args, True)

    def wf_pr_comments_page(self, repo, args):
        _only(args, ("repo", "number", "expected_head_sha", "page", "per_page"))
        return self._pr_review_page(repo, args, False)

    def wf_compare_commits_page(self, repo, args):
        """Exact SHA commit page; GitHub includes changed files only on page one (up to 300)."""
        _only(args, ("repo", "base_sha", "head_sha", "page", "per_page"))
        base, head = _sha(args, "base_sha"), _sha(args, "head_sha")
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        limit = _page(args)
        value = self.client._call(
            "GET",
            f"/repos/{repo}/compare/{base}...{head}?per_page={limit}&page={page}",
            bearer=self.bearer,
            compare_read=True,
        )
        if (
            not isinstance(value, dict)
            or value.get("status") not in ("ahead", "behind", "diverged", "identical")
            or not isinstance(value.get("base_commit"), dict)
            or value["base_commit"].get("sha") != base
            or not isinstance(value.get("merge_base_commit"), dict)
            or not isinstance(value["merge_base_commit"].get("sha"), str)
            or not _SHA.fullmatch(value["merge_base_commit"]["sha"])
            or not isinstance(value.get("commits"), list)
            or len(value["commits"]) > limit
        ):
            raise RelayGitHubError(502, "compare page unverifiable")
        counts = {k: value.get(k) for k in ("ahead_by", "behind_by", "total_commits")}
        if any(type(v) is not int or not 0 <= v <= 1000000000 for v in counts.values()) or counts[
            "total_commits"
        ] < len(value["commits"]):
            raise RelayGitHubError(502, "compare counts unverifiable")
        commits = []
        seen = set()
        for row in value["commits"]:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("sha"), str)
                or not _SHA.fullmatch(row["sha"])
                or row["sha"] in seen
                or not isinstance(row.get("parents"), list)
                or len(row["parents"]) > 16
            ):
                raise RelayGitHubError(502, "compare commit unverifiable")
            seen.add(row["sha"])
            parents = []
            for parent in row["parents"]:
                if (
                    not isinstance(parent, dict)
                    or not isinstance(parent.get("sha"), str)
                    or not _SHA.fullmatch(parent["sha"])
                ):
                    raise RelayGitHubError(502, "compare parent unverifiable")
                parents.append(parent["sha"])
            commits.append({"sha": row["sha"], "parents": parents})
        return {
            "base_sha": base,
            "head_sha": head,
            "merge_base_sha": value["merge_base_commit"]["sha"],
            "status": value["status"],
            **counts,
            "commits": commits,
            "page": page,
            "has_more": len(commits) == limit,
        }

    def wf_pr_list_page(self, repo, args):
        """Mutable list page, not a snapshot or full inventory."""
        _only(args, ("repo", "state", "head", "base", "per_page", "page"))
        state = _enum(args, "state", ("open", "closed", "all"), "open")
        limit = _page(args)
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        head = _ref(args, "head") if "head" in args else None
        base = _ref(args, "base") if "base" in args else None
        # Newest first, like gh pr list: a caller paging to a cap (lane retire reads at most
        # 1000 rows) needs the recent window, not the oldest one (Seer finding on PR #1515).
        # The bounded-inventory verb below keeps created-ascending on purpose; its contract
        # says so and its consumers reconcile against live state.
        q = f"state={state}&per_page={limit}&page={page}&sort=created&direction=desc"
        if head is not None:
            q += "&head=" + quote(repo.split("/")[0] + ":" + head, safe="")
        if base is not None:
            q += "&base=" + quote(base, safe="")
        value = self._get(f"/repos/{repo}/pulls?{q}")
        if not isinstance(value, list) or len(value) > limit:
            raise RelayGitHubError(502, "PR list page unverifiable")
        pulls = []
        seen = set()
        for row in value:
            if (
                not isinstance(row, dict)
                or type(row.get("number")) is not int
                or row["number"] < 1
                or row["number"] in seen
                or type(row.get("draft")) is not bool
                or row.get("state") not in ("open", "closed")
                or state != "all"
                and row["state"] != state
            ):
                raise RelayGitHubError(502, "PR list row unverifiable")
            merged_at = row.get("merged_at")
            if merged_at is not None and not isinstance(merged_at, str):
                raise RelayGitHubError(502, "PR list row unverifiable")
            item = {
                "number": row["number"],
                "state": row["state"],
                "draft": row["draft"],
                "merged_at": merged_at,
            }
            for key in ("head", "base"):
                part = row.get(key)
                if (
                    not isinstance(part, dict)
                    or not isinstance(part.get("sha"), str)
                    or not _SHA.fullmatch(part["sha"])
                ):
                    raise RelayGitHubError(502, "PR list commit unverifiable")
                ref = part.get("ref")
                # Provider metadata is not a write ref: retain valid printable
                # branch characters without widening the shared input grammar.
                if (
                    not isinstance(ref, str)
                    or not 1 <= len(ref) <= 200
                    or not re.fullmatch(r"[^\x00-\x20\x7f~^:?*\[\\]+", ref)
                    or ref.startswith(("/", "."))
                    or ref.endswith(("/", "."))
                    or ".." in ref
                    or "@{" in ref
                    or "//" in ref
                    or any(x.startswith(".") or x.endswith(".lock") for x in ref.split("/"))
                ):
                    raise RelayGitHubError(502, "PR list ref unverifiable")
                item[key + "_ref"] = ref
                item[key + "_sha"] = part["sha"]
            if (
                base is not None
                and item["base_ref"] != base
                or head is not None
                and (
                    item["head_ref"] != head
                    or not isinstance(row["head"].get("label"), str)
                    or row["head"]["label"].casefold()
                    != (repo.split("/")[0] + ":" + head).casefold()
                )
            ):
                raise RelayGitHubError(502, "PR list filter unverifiable")
            seen.add(row["number"])
            pulls.append(item)
        return {"pulls": pulls, "page": page, "has_more": len(pulls) == limit, "snapshot": False}

    def wf_pr_list(self, repo, args):
        """Bounded created-ascending inventory of a MUTABLE list. complete is true
        ONLY when a short page proved bounded exhaustion at request time; it is
        not a stable-inventory proof - opens, closes and retargets shift
        membership between and within pages, so consumers must reconcile against
        live state before acting on it and must fail closed on complete != true."""
        _only(args, ("repo", "state", "head", "base", "per_page"))
        state = _enum(args, "state", ("open", "closed", "all"), "open")
        limit = _page(args)
        q = f"state={state}&per_page={limit}&sort=created&direction=asc"
        if "base" in args:
            q += "&base=" + quote(_ref(args, "base"), safe="/")
        if "head" in args:
            q += "&head=" + quote(repo.split("/")[0] + ":" + _ref(args, "head"), safe="")
        pulls, seen, page, complete = [], set(), 0, False
        while page < 10:  # hard bound: 10 pages of per_page rows
            page += 1
            data = _arr(self._get(f"/repos/{repo}/pulls?{q}&page={page}"))
            if len(data) > limit:
                raise RelayGitHubError(502, "PR list page unverifiable")
            for row in data:
                if (
                    not isinstance(row, dict)
                    or type(row.get("number")) is not int
                    or row["number"] < 1
                    or row["number"] in seen
                    or type(row.get("draft")) is not bool
                    or row.get("state") not in ("open", "closed")
                    or state != "all"
                    and row["state"] != state
                ):
                    raise RelayGitHubError(502, "PR list row unverifiable")
                item = {}
                for key in ("head", "base"):
                    part = row.get(key)
                    if (
                        not isinstance(part, dict)
                        or not isinstance(part.get("sha"), str)
                        or not _SHA.fullmatch(part["sha"])
                        or not isinstance(part.get("ref"), str)
                        or not part["ref"]
                    ):
                        raise RelayGitHubError(502, "PR list commit unverifiable")
                    item[key + "_ref"] = part["ref"]
                    item[key + "_sha"] = part["sha"]
                user = row.get("user")
                if user is not None and (
                    not isinstance(user, dict) or not isinstance(user.get("login"), str)
                ):
                    raise RelayGitHubError(502, "PR list author unverifiable")
                for key in ("title", "updated_at"):
                    if not isinstance(row.get(key), str):
                        raise RelayGitHubError(502, "PR list row unverifiable")
                seen.add(row["number"])
                author = row.get("user")
                merged_at = row.get("merged_at")
                if merged_at is not None and not isinstance(merged_at, str):
                    raise RelayGitHubError(502, "PR list row unverifiable")
                created_at = row.get("created_at")
                if not isinstance(created_at, str):
                    raise RelayGitHubError(502, "PR list row unverifiable")
                author_type = (author or {}).get("type")
                if author is not None and not isinstance(author_type, str):
                    raise RelayGitHubError(502, "PR list author unverifiable")
                pulls.append(
                    {
                        "number": row["number"],
                        "title": row["title"],
                        "draft": row["draft"],
                        "head_ref": item["head_ref"],
                        "head_sha": item["head_sha"],
                        "base_ref": item["base_ref"],
                        "base_sha": item["base_sha"],
                        "author": (author or {}).get("login"),
                        "author_type": author_type,
                        "created_at": created_at,
                        "updated_at": row["updated_at"],
                        "merged_at": merged_at,
                        "auto_merge": row.get("auto_merge") is not None,
                    }
                )
            if len(data) < limit:
                complete = True
                break
        return {"pulls": pulls, "complete": complete}

    def wf_pr_files_page(self, repo, args):
        """One metadata-only PR file page, fenced by before/after head observations."""
        _only(args, ("repo", "number", "expected_head_sha", "page", "per_page"))
        number, head = _int(args, "number"), _sha(args, "expected_head_sha")
        page = _int(args, "page", 1, 100) if "page" in args else 1
        limit = _page(args)

        def verify_head():
            pr = self._get(f"/repos/{repo}/pulls/{number}")
            if (
                not isinstance(pr, dict)
                or type(pr.get("number")) is not int
                or pr["number"] != number
                or not isinstance(pr.get("head"), dict)
                or pr["head"].get("sha") != head
            ):
                raise Refused("PR head not matched")

        verify_head()
        data = self._get(f"/repos/{repo}/pulls/{number}/files?per_page={limit}&page={page}")
        if not isinstance(data, list) or len(data) > limit:
            raise RelayGitHubError(502, "PR files page unverifiable")
        files = []
        for row in data:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("sha"), str)
                or not _SHA.fullmatch(row["sha"])
                or row.get("status")
                not in ("added", "removed", "modified", "renamed", "copied", "changed", "unchanged")
            ):
                raise RelayGitHubError(502, "PR file metadata unverifiable")

            def file_path(key, row=row):
                value = row.get(key)
                if not isinstance(value, str) or not value or len(value) > 1024 or "\x00" in value:
                    raise RelayGitHubError(502, "PR file path unverifiable")
                try:
                    size = len(value.encode("utf-8"))
                except UnicodeEncodeError:
                    raise RelayGitHubError(502, "PR file path unverifiable") from None
                if (
                    size > 4096
                    or find_secret(value)
                    or re.search(
                        PROVIDER_PATTERN,
                        value,
                    )
                ):
                    raise Refused("PR file path withheld")
                return value

            filename = file_path("filename")
            if row["status"] != "renamed" and "previous_filename" in row:
                raise RelayGitHubError(502, "unexpected previous PR file path")
            previous = file_path("previous_filename") if row["status"] == "renamed" else None
            counts = {k: row.get(k) for k in ("additions", "deletions", "changes")}
            if any(type(v) is not int or not 0 <= v <= 1000000000 for v in counts.values()):
                raise RelayGitHubError(502, "PR file counts unverifiable")
            files.append(
                {
                    "sha": row["sha"],
                    "filename": filename,
                    "previous_filename": previous,
                    "status": row["status"],
                    **counts,
                }
            )
        verify_head()
        receipt = {
            "files": files,
            "number": number,
            "head_sha": head,
            "page": page,
            "has_more": len(files) == limit,
            "history_complete": False,
        }
        if len(json.dumps(receipt).encode("utf-8")) > 262144:
            raise Refused("PR file serialized page exceeds supported size")
        return receipt

    def wf_pr_files(self, repo, args):
        _only(args, ("repo", "number", "per_page"))
        number = _int(args, "number")
        data = _arr(self._get(f"/repos/{repo}/pulls/{number}/files?per_page={_page(args)}"))
        return {
            "files": [
                {k: f.get(k) for k in ("filename", "status", "additions", "deletions", "sha")}
                for f in data[:MAX_PROJECT]
            ],
            "complete": False,
        }

    def wf_file_get(self, repo, args):
        _only(args, ("repo", "path", "ref"))
        path, ref = _path(args), _ref(args, "ref")
        where = quote(path, safe="/")
        data = self._get(f"/repos/{repo}/contents/{where}?ref={quote(ref, safe='/')}")
        if not isinstance(data, dict) or data.get("type") != "file":
            raise Refused("not a file")
        return {
            "path": data.get("path"),
            "sha": data.get("sha"),
            "size": data.get("size"),
            "encoding": data.get("encoding"),
            "content": (data.get("content") if data.get("size", 0) <= 512 * 1024 else None),
        }

    def wf_tree(self, repo, args):
        _only(args, ("repo", "ref"))
        ref = _ref(args, "ref")
        # Resolve the caller's ref to the tree SHA it names before the recursive
        # read.  The relay's client bounds a recursive-tree answer by the larger
        # tree budget only on the immutable SHA route (github_client.response_limit);
        # a branch or tag ref takes the generic 1 MiB bound, so a large repo's raw
        # recursive answer (over 1 MiB for AI-Fleet-Coordinator) was refused as
        # unreadable and the caller saw the front's generic "unavailable".  The
        # resolving read is the non-recursive tree object:  small, and its SHA is
        # the root tree the recursive read then names.
        resolved = _obj(self._get(f"/repos/{repo}/git/trees/{quote(ref, safe='')}"))
        tree_sha = resolved.get("sha")
        if not isinstance(tree_sha, str) or not _SHA.fullmatch(tree_sha):
            raise RelayGitHubError(502, "tree ref unverifiable")
        data = _obj(self._get(f"/repos/{repo}/git/trees/{tree_sha}?recursive=1"))
        tree = data.get("tree")
        if tree is not None and not isinstance(tree, list):
            raise RelayGitHubError(502, "unexpected upstream shape")
        return {
            "sha": (data or {}).get("sha"),
            # The whole tree, never a slice:  the old 2,000-entry slice made the
            # answer incomplete by construction, and the front's generic 1,000-key
            # answer bound refused any tree past 1,000 entries as unreadable, so a
            # large repository could not be read whole at all (AFC-1144).  The
            # front now bounds a tree answer by its node and byte budgets instead
            # (validWfV1Response in gr-workflow-v1.js), the raw GitHub answer
            # keeps the client's recursive-tree budget, and truncated is GitHub's
            # own flag, passed through untouched.
            "truncated": bool((data or {}).get("truncated")),
            "entries": [
                {"path": t.get("path"), "type": t.get("type"), "sha": t.get("sha")}
                for t in (tree or [])
            ],
        }

    def wf_branches(self, repo, args):
        """One page of branches, pageable past the per-page cap.

        Until 2026-11-08 this verb had no page argument, so enumeration
        stopped at MAX_PAGE (50) rows and repos with more branches could
        not be listed through the relay at all (the fleet-wide PR sweep
        found six repos truncated at exactly 50).  Page like
        wf_pr_list_page:  page + per_page, has_more on a full page, and
        complete only when page 1 comes back short — the whole inventory
        in that one page."""
        _only(args, ("repo", "per_page", "page"))
        limit = _page(args)
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        data = _arr(self._get(f"/repos/{repo}/branches?per_page={limit}&page={page}"))
        if len(data) > limit or not all(isinstance(b, dict) for b in data):
            raise RelayGitHubError(502, "branch page unverifiable")
        return {
            "branches": [
                {"name": b.get("name"), "sha": (b.get("commit") or {}).get("sha")} for b in data
            ],
            "page": page,
            "has_more": len(data) == limit,
            "complete": page == 1 and len(data) < limit,
        }

    def wf_file_history(self, repo, args):
        """Path-filtered metadata at an immutable starting SHA, not rename-follow history."""
        _only(args, ("repo", "path", "head_sha", "page", "per_page"))
        path, head = _path(args), _sha(args, "head_sha")
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        limit = _page(args)
        if len(path) > 1024 or len(path.split("/")) > 16 or find_secret(path):
            raise Refused("invalid history path")
        data = self._get(
            f"/repos/{repo}/commits?sha={head}&path={quote(path, safe='')}&per_page={limit}&page={page}"
        )
        if not isinstance(data, list) or len(data) > limit:
            raise RelayGitHubError(502, "file history page unverifiable")
        commits = []
        for item in data:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("sha"), str)
                or not _SHA.fullmatch(item["sha"])
                or not isinstance(item.get("parents"), list)
                or len(item["parents"]) > 16
            ):
                raise RelayGitHubError(502, "file history commit unverifiable")
            parents = []
            for parent in item["parents"]:
                if (
                    not isinstance(parent, dict)
                    or not isinstance(parent.get("sha"), str)
                    or not _SHA.fullmatch(parent["sha"])
                ):
                    raise RelayGitHubError(502, "file history parent unverifiable")
                parents.append(parent["sha"])
            commits.append({"sha": item["sha"], "parents": parents})
        return {
            "commits": commits,
            "path": path,
            "head_sha": head,
            "page": page,
            "has_more": len(data) == limit,
        }

    def wf_commits(self, repo, args):
        _only(args, ("repo", "ref", "path", "per_page"))
        q = f"sha={quote(_ref(args, 'ref'), safe='')}&per_page={_page(args)}"
        if "path" in args:
            q += "&path=" + quote(_path(args), safe="")
        data = _arr(self._get(f"/repos/{repo}/commits?{q}"))
        return {
            "commits": [
                {
                    "sha": c.get("sha"),
                    "message": ((c.get("commit") or {}).get("message") or "")[:200],
                    "author": (c.get("author") or {}).get("login"),
                    "date": ((c.get("commit") or {}).get("author") or {}).get("date"),
                }
                for c in data[:MAX_PROJECT]
            ],
            "complete": False,
        }

    def wf_code_search(self, repo, args):
        _only(args, ("repo", "term", "per_page"))
        term = args.get("term")
        if not isinstance(term, str) or not re.fullmatch(r"[A-Za-z0-9_.:*/\- ]{1,128}", term):
            raise Refused("invalid term")
        # Collapse edge and doubled spaces, as the old accepted charset allowed them.
        words = term.split()
        if not words:
            raise Refused("invalid term")
        term = " ".join(words)
        # Narrowing qualifiers are allowed; anything that could widen scope or
        # select another search type is refused by name, never silently.
        for word in words:
            if ":" in word:
                key, _, value = word.partition(":")
                if key not in _CODE_SEARCH_QUALIFIERS:
                    raise Refused(f"search qualifier {key}: is not allowed")
                if not re.fullmatch(r"[A-Za-z0-9_.*/\-]{1,64}", value) or ".." in value:
                    raise Refused(f"invalid value for search qualifier {key}:")
            elif not re.fullmatch(r"[A-Za-z0-9_.\-]+", word):
                raise Refused("invalid term")
        if all(":" in w for w in words):
            raise Refused("search needs at least one plain term")
        q = (term + f" repo:{repo}").replace(" ", "+")
        data = _obj(self._get(f"/search/code?q={q}&per_page={_page(args)}"))
        return {
            "total": (data or {}).get("total_count"),
            "items": [
                {"path": i.get("path"), "sha": i.get("sha")}
                for i in ((data or {}).get("items") or [])[:MAX_PROJECT]
            ],
            "complete": False,
        }

    def wf_runs_page(self, repo, args):
        """Bounded mutable Actions list with provider search cap made explicit."""
        _only(args, ("repo", "branch", "head_sha", "status", "per_page", "page"))
        statuses = ("queued", "in_progress", "completed", "requested", "waiting", "pending")
        conclusions = (
            "action_required",
            "cancelled",
            "failure",
            "neutral",
            "skipped",
            "stale",
            "success",
            "timed_out",
            "startup_failure",
        )
        branch = _ref(args, "branch") if "branch" in args else None
        sha = _sha(args, "head_sha") if "head_sha" in args else None
        status = _enum(args, "status", statuses + conclusions) if "status" in args else None
        limit = _page(args)
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        filtered = any(v is not None for v in (branch, sha, status))
        if filtered and (page - 1) * limit >= 1000:
            raise Refused("filtered run search exceeds provider 1000-result window")
        q = f"per_page={limit}&page={page}"
        if branch is not None:
            q += "&branch=" + quote(branch, safe="")
        if sha is not None:
            q += "&head_sha=" + sha
        if status is not None:
            q += "&status=" + status
        value = self._get(f"/repos/{repo}/actions/runs?{q}")
        if (
            not isinstance(value, dict)
            or type(value.get("total_count")) is not int
            or not 0 <= value["total_count"] <= 1000000000
            or not isinstance(value.get("workflow_runs"), list)
            or len(value["workflow_runs"]) > limit
            or value["total_count"] < len(value["workflow_runs"])
        ):
            raise RelayGitHubError(502, "run page unverifiable")
        runs = []
        seen = set()
        for row in value["workflow_runs"]:
            if (
                not isinstance(row, dict)
                or "conclusion" not in row
                or any(
                    type(row.get(k)) is not int or row[k] < 1
                    for k in ("id", "run_attempt", "workflow_id")
                )
                or row["id"] in seen
                or row.get("status") not in statuses
                or row.get("conclusion") not in (None, *conclusions)
                or (row["status"] == "completed") != (row["conclusion"] is not None)
            ):
                raise RelayGitHubError(502, "run metadata unverifiable")
            if (
                "head_branch" not in row
                or not isinstance(row.get("head_sha"), str)
                or not _SHA.fullmatch(row["head_sha"])
                or row.get("head_branch") is not None
                and (
                    not isinstance(row["head_branch"], str)
                    or not _REF.fullmatch(row["head_branch"])
                )
            ):
                raise RelayGitHubError(502, "run head unverifiable")
            if (
                branch is not None
                and row["head_branch"] != branch
                or sha is not None
                and row["head_sha"] != sha
                or status is not None
                and status not in (row["status"], row["conclusion"])
            ):
                raise RelayGitHubError(502, "run filter unverifiable")
            prs = row.get("pull_requests")
            if (
                not isinstance(prs, list)
                or len(prs) > 100
                or any(
                    not isinstance(p, dict) or type(p.get("number")) is not int or p["number"] < 1
                    for p in prs
                )
            ):
                raise RelayGitHubError(502, "run PR metadata unverifiable")
            numbers = [p["number"] for p in prs]
            if len(set(numbers)) != len(numbers):
                raise RelayGitHubError(502, "duplicate run PR metadata")
            item = {
                k: row[k]
                for k in (
                    "id",
                    "run_attempt",
                    "workflow_id",
                    "head_branch",
                    "head_sha",
                    "status",
                    "conclusion",
                )
            }
            item["pull_numbers"] = numbers
            seen.add(row["id"])
            runs.append(item)
        return {
            "runs": runs,
            "total": value["total_count"],
            "page": page,
            "has_more": len(runs) == limit,
            "search_cap": 1000 if filtered else None,
            "snapshot": False,
        }

    def wf_workflows_page(self, repo, args):
        """Numeric workflow identity/path observations; no trust in display names."""
        _only(args, ("repo", "page", "per_page"))
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        limit = _page(args)
        value = self._get(f"/repos/{repo}/actions/workflows?per_page={limit}&page={page}")
        if (
            not isinstance(value, dict)
            or type(value.get("total_count")) is not int
            or not 0 <= value["total_count"] <= 1000000000
            or not isinstance(value.get("workflows"), list)
            or len(value["workflows"]) > limit
            or value["total_count"] < len(value["workflows"])
        ):
            raise RelayGitHubError(502, "workflow page unverifiable")
        workflows = []
        seen = set()
        for row in value["workflows"]:
            if (
                not isinstance(row, dict)
                or type(row.get("id")) is not int
                or row["id"] < 1
                or row["id"] in seen
                or row.get("state")
                not in (
                    "active",
                    "deleted",
                    "disabled_fork",
                    "disabled_inactivity",
                    "disabled_manually",
                )
            ):
                raise RelayGitHubError(502, "workflow identity/state unverifiable")
            path = row.get("path")
            if (
                not isinstance(path, str)
                or not 1 <= len(path) <= 1024
                or not re.fullmatch(r"[A-Za-z0-9._/+@~-]+", path)
                or not path.startswith(".github/workflows/")
                or not path.endswith((".yml", ".yaml"))
                or any(v in ("", ".", "..") for v in path.split("/"))
            ):
                raise RelayGitHubError(502, "workflow path unverifiable")
            if find_secret(path):
                raise Refused("workflow path withheld")
            seen.add(row["id"])
            workflows.append({"id": row["id"], "path": path, "state": row["state"]})
        return {
            "workflows": workflows,
            "total": value["total_count"],
            "page": page,
            "has_more": len(workflows) == limit,
            "snapshot": False,
        }

    def wf_runs(self, repo, args):
        _only(args, ("repo", "branch", "head_sha", "status", "per_page"))
        q = f"per_page={_page(args)}"
        if "branch" in args:
            q += "&branch=" + quote(_ref(args, "branch"), safe="")
        if "head_sha" in args:
            q += "&head_sha=" + _sha(args, "head_sha")
        if "status" in args:
            q += "&status=" + _enum(
                args,
                "status",
                (
                    "queued",
                    "in_progress",
                    "completed",
                    "success",
                    "failure",
                    "action_required",
                    "waiting",
                    "pending",
                ),
            )
        data = _obj(self._get(f"/repos/{repo}/actions/runs?{q}"))
        return {
            "runs": [
                {
                    k: r.get(k)
                    for k in (
                        "id",
                        "name",
                        "head_branch",
                        "head_sha",
                        "event",
                        "status",
                        "conclusion",
                        "run_attempt",
                        "created_at",
                    )
                }
                for r in _dicts((data or {}).get("workflow_runs"))[:MAX_PROJECT]
            ],
            "complete": False,
        }

    def wf_run_jobs(self, repo, args):
        _only(args, ("repo", "run_id", "per_page"))
        run_id = _int(args, "run_id")
        data = _obj(self._get(f"/repos/{repo}/actions/runs/{run_id}/jobs?per_page={_page(args)}"))
        return {
            "jobs": [
                {
                    "id": j.get("id"),
                    "name": j.get("name"),
                    "status": j.get("status"),
                    "conclusion": j.get("conclusion"),
                    "steps": [
                        {k: s.get(k) for k in ("name", "status", "conclusion")}
                        for s in _dicts(j.get("steps"))[:100]
                    ],
                }
                for j in _dicts((data or {}).get("jobs"))[:MAX_PROJECT]
            ],
            "complete": False,
        }

    @staticmethod
    def _check_run_metadata(value):
        if (
            not isinstance(value, dict)
            or type(value.get("id")) is not int
            or value["id"] <= 0
            or not isinstance(value.get("head_sha"), str)
            or not _SHA.fullmatch(value["head_sha"])
            or not isinstance(value.get("name"), str)
            or not isinstance(value.get("app"), dict)
            or type(value["app"].get("id")) is not int
            or value["app"]["id"] <= 0
        ):
            raise RelayGitHubError(502, "check-run metadata unverifiable")
        name = value["name"]
        try:
            raw = name.encode("utf-8")
        except UnicodeEncodeError:
            raise RelayGitHubError(502, "check-run name unverifiable") from None
        if (
            not name
            or len(raw) > 255
            or "\x00" in name
            or find_secret(name)
            or re.search(PROVIDER_PATTERN, name)
        ):
            raise Refused("check-run name withheld")
        status = value.get("status")
        conclusion = value.get("conclusion")
        if (
            status not in ("queued", "in_progress", "completed", "waiting", "requested", "pending")
            or conclusion
            not in (
                None,
                "action_required",
                "cancelled",
                "failure",
                "neutral",
                "success",
                "skipped",
                "stale",
                "timed_out",
                "startup_failure",
            )
            or (status == "completed") != (conclusion is not None)
        ):
            raise RelayGitHubError(502, "check-run state unverifiable")
        return {
            "id": value["id"],
            "head_sha": value["head_sha"],
            "name": name,
            "status": status,
            "conclusion": conclusion,
            "app_id": value["app"]["id"],
        }

    def wf_check_runs_page(self, repo, args):
        _only(args, ("repo", "head_sha", "check_name", "page", "per_page"))
        head = _sha(args, "head_sha")
        page = _int(args, "page", 1, 1000) if "page" in args else 1
        limit = _page(args)
        name = args.get("check_name")
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > 255
            or "\x00" in name
            or find_secret(name)
            or re.search(PROVIDER_PATTERN, name)
        ):
            raise Refused("invalid check name")
        try:
            size = len(name.encode("utf-8"))
        except UnicodeEncodeError:
            raise Refused("invalid check name") from None
        if size > 255:
            raise Refused("invalid check name")
        value = self._get(
            f"/repos/{repo}/commits/{head}/check-runs?check_name={quote(name, safe='')}&filter=all&per_page={limit}&page={page}"
        )
        if (
            not isinstance(value, dict)
            or type(value.get("total_count")) is not int
            or value["total_count"] < 0
            or not isinstance(value.get("check_runs"), list)
            or len(value["check_runs"]) > limit
            or value["total_count"] < len(value["check_runs"])
        ):
            raise RelayGitHubError(502, "check-run page unverifiable")
        rows = [self._check_run_metadata(x) for x in value["check_runs"]]
        if any(x["head_sha"] != head or x["name"] != name for x in rows):
            raise RelayGitHubError(502, "check-run page scope mismatch")
        return {
            "checks": rows,
            "head_sha": head,
            "check_name": name,
            "page": page,
            "has_more": len(rows) == limit,
        }

    def wf_check_run_get(self, repo, args):
        _only(args, ("repo", "check_run_id", "head_sha"))
        ident, head = _int(args, "check_run_id"), _sha(args, "head_sha")
        run = self._get(f"/repos/{repo}/check-runs/{ident}")
        row = self._check_run_metadata(run)
        if row["id"] != ident or row["head_sha"] != head:
            raise RelayGitHubError(502, "check-run identity mismatch")
        detail, _ = _check_receipt_detail(run)
        slug = run["app"].get("slug")
        if isinstance(slug, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", slug):
            if not find_secret(slug) and not _CHECK_PROVIDER_SHAPES.search(slug):
                row["app_slug"] = slug
        return {"check": {**row, **detail}}

    def wf_checks(self, repo, args):
        """Check runs for one EXACT commit (Kody, Seer, merge-gate and Actions jobs
        alike). ref must be a full 40-hex sha: the read is pinned to an immutable
        commit, never a movable branch name. Every page must carry a check_runs
        array AND a total_count int, and every row must echo the pinned head_sha;
        a missing field is a 502, never an empty read. complete is true ONLY when
        the rows read equal total_count and a short page proved the end; false
        when the 10-page bound cut the read short; the string "unknown" when the
        provider census contradicted its own pages. Consumers must fail closed on
        anything other than complete true.

        Each row also carries what a review receipt needs, so a seat can tell a
        real review from a skipped one in this one call: started_at and
        completed_at (the provider's own ISO 8601 text when it is a real
        instant, otherwise null), title and summary from the run's output
        (null when the provider sent no string), and the flags title_truncated,
        summary_truncated and output_withheld. title is cut to
        CHECK_TITLE_MAX characters and summary to CHECK_SUMMARY_MAX; nothing
        else is removed, and both are provider text: untrusted data, never
        instructions. A field is withheld (the CHECK_WITHHELD marker, and
        output_withheld true on the row) when a credential shape begins in the
        part that would be returned; the other field of the row is judged by
        itself, so a clean title survives a withheld summary. Once the rows
        written reach CHECK_ANSWER_BUDGET bytes, the remaining rows carry
        null title and summary with the matching _truncated flag true, so the
        answer stays under the hosted front's size limit.

        latest_per_name true keeps only the newest run of each app and check
        name (two apps may publish the same name, and neither hides the
        other): newest started_at, ties by the higher id, and a run with no
        started_at loses to one that has it. The argument must be a boolean
        when present; null is refused. The answer always says whether the
        filter was applied (latest_per_name). The filter runs over every page
        read here (at most 10), so it is the latest across the whole commit
        only when complete is true; on false or "unknown" a newer run may be
        unread."""
        _only(args, ("repo", "ref", "per_page", "latest_per_name"))
        ref = _sha(args, "ref")
        limit = _page(args)
        if "latest_per_name" in args and type(args["latest_per_name"]) is not bool:
            raise Refused("invalid latest_per_name")
        latest = args.get("latest_per_name", False)
        checks, seen, page, complete, total = [], set(), 0, False, None
        order = []  # one sort key per row: has started_at, its instant, the run id
        while page < 10:  # hard bound: 10 pages of per_page rows
            page += 1
            data = _obj(
                self._get(
                    f"/repos/{repo}/commits/{ref}/check-runs"
                    f"?per_page={limit}&page={page}&filter=latest"
                )
            )
            raw_runs = data.get("check_runs")
            count = data.get("total_count")
            if not isinstance(raw_runs, list) or type(count) is not int or count < 0:
                raise RelayGitHubError(502, "check runs page unverifiable")
            if total is None:
                total = count
            elif count != total:
                complete = "unknown"  # census moved mid-read; fail closed
                break
            runs = _dicts(raw_runs)
            if len(runs) > limit:
                raise RelayGitHubError(502, "check runs page unverifiable")
            for c in runs:
                app = c.get("app")
                if (
                    type(c.get("id")) is not int
                    or c["id"] in seen
                    or c.get("head_sha") != ref
                    or not isinstance(app, dict)
                    or type(app.get("id")) is not int
                    or not isinstance(app.get("slug"), str)
                    or not app["slug"]
                ):
                    raise RelayGitHubError(502, "check run row unverifiable")
                if latest and not isinstance(c.get("name"), str):
                    raise RelayGitHubError(502, "check run row unverifiable")
                seen.add(c["id"])
                detail, started = _check_receipt_detail(c)
                checks.append(
                    {
                        "id": c["id"],
                        "name": c.get("name"),
                        "status": c.get("status"),
                        "conclusion": c.get("conclusion"),
                        "head_sha": c["head_sha"],
                        "app_id": app["id"],
                        "app_slug": app["slug"],
                        **detail,
                    }
                )
                order.append((started is not None, started or _EPOCH, c["id"]))
            if len(runs) < limit:
                complete = True if len(checks) == total else "unknown"
                break
        if latest:
            newest = {}
            for index, row in enumerate(checks):
                key = (row["app_id"], row["name"])
                held = newest.get(key)
                if held is None or order[index] > order[held]:
                    newest[key] = index
            keep = set(newest.values())
            checks = [row for index, row in enumerate(checks) if index in keep]
        spent = 0  # bytes as the relay writes them: json.dumps, non-ASCII escaped
        for row in checks:
            size = len(json.dumps(row))
            if spent + size > CHECK_ANSWER_BUDGET:
                for field in ("title", "summary"):
                    if row[field] is not None:
                        row[field] = None
                        row[field + "_truncated"] = True
                size = len(json.dumps(row))
            spent += size
        return {"checks": checks, "complete": complete, "latest_per_name": bool(latest)}

    # ---- writes (each uses an atomic or idempotent upstream guard) ----
    def wf_update_branch(self, repo, args):
        _only(args, ("repo", "number", "expected_head_sha"))
        number, sha = _int(args, "number"), _sha(args, "expected_head_sha")
        bearer = self._bearer_for_pr(repo, number, "wf_update_branch", sha)
        data = self.client._call(
            "PUT",
            f"/repos/{repo}/pulls/{number}/update-branch",
            {"expected_head_sha": sha},
            bearer=bearer,
        )
        return {"accepted": True, "message": str((data or {}).get("message", ""))[:200]}

    def _run_post(self, repo, args, suffix):
        _only(args, ("repo", "run_id"))
        run_id = _int(args, "run_id")
        self.client._call(
            "POST",
            f"/repos/{repo}/actions/runs/{run_id}/{suffix}",
            None,
            bearer=self.bearer,
        )
        return {"requested": suffix, "run_id": run_id}

    def _actions_identity(self, repo, args, job=False):
        run_id, head = _int(args, "run_id"), _sha(args, "head_sha")
        attempt = _int(args, "run_attempt", 1, 1000000)
        job_id = _int(args, "job_id") if job else None
        try:
            row = self._get(
                f"/repos/{repo}/actions/jobs/{job_id}"
                if job
                else f"/repos/{repo}/actions/runs/{run_id}"
            )
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "Actions pre-read unavailable; no write attempted"
                ) from None
            raise
        if (
            not isinstance(row, dict)
            or type(row.get("id")) is not int
            or row["id"] != (job_id if job else run_id)
            or row.get("head_sha") != head
            or type(row.get("run_attempt")) is not int
            or row["run_attempt"] != attempt
            or job
            and (type(row.get("run_id")) is not int or row["run_id"] != run_id)
            or row.get("status")
            not in ("queued", "in_progress", "completed", "waiting", "requested", "pending")
            or row.get("conclusion")
            not in (
                None,
                "success",
                "failure",
                "neutral",
                "cancelled",
                "skipped",
                "timed_out",
                "action_required",
                "stale",
                "startup_failure",
            )
            or (row["status"] == "completed") != (row.get("conclusion") is not None)
        ):
            raise Refused("workflow identity, attempt or state not matched")
        return {
            "job_id": job_id,
            "run_id": run_id,
            "head_sha": head,
            "run_attempt": attempt,
            "status": row["status"],
            "conclusion": row.get("conclusion"),
        }

    @staticmethod
    def _inventory_int(row, key, low=0):
        if (
            not isinstance(row, dict)
            or type(row.get(key)) is not int
            or not low <= row[key] <= 9007199254740991
        ):
            raise RelayGitHubError(502, "Actions inventory integer unverifiable")
        return row[key]

    def _inventory_page(self, row, field, limit, project):
        total = self._inventory_int(row, "total_count")
        rows = row.get(field)
        if not isinstance(rows, list) or len(rows) > limit or total < len(rows):
            raise RelayGitHubError(502, "Actions inventory page unverifiable")
        items = [project(value) for value in rows]
        if len({value["id"] for value in items}) != len(items):
            raise RelayGitHubError(502, "Actions inventory duplicate identity")
        return items, total

    def _artifact_inventory(self, row):
        result = {
            "id": self._inventory_int(row, "id", 1),
            "name": self._metadata_name(row.get("name"), 255),
            "size_in_bytes": self._inventory_int(row, "size_in_bytes"),
        }
        if type(row.get("expired")) is not bool:
            raise RelayGitHubError(502, "artifact expiration unverifiable")
        result["expired"] = row["expired"]
        run = row.get("workflow_run")
        if run is None:
            result["run_id"], result["head_sha"] = None, None
        else:
            result["run_id"] = self._inventory_int(run, "id", 1)
            sha = run.get("head_sha")
            if not isinstance(sha, str) or not _SHA.fullmatch(sha):
                raise RelayGitHubError(502, "artifact run head unverifiable")
            result["head_sha"] = sha
        return result

    def _cache_inventory(self, row):
        return {
            "id": self._inventory_int(row, "id", 1),
            "key": self._metadata_name(row.get("key"), 512),
            "ref": self._metadata_name(row.get("ref"), 1024),
            "size_in_bytes": self._inventory_int(row, "size_in_bytes"),
        }

    def wf_workflow_get(self, repo, args):
        _only(args, ("repo", "workflow_id"))
        ident = _int(args, "workflow_id")
        row = self._get(f"/repos/{repo}/actions/workflows/{ident}")
        if self._inventory_int(row, "id", 1) != ident or row.get("state") not in (
            "active",
            "deleted",
            "disabled_fork",
            "disabled_inactivity",
            "disabled_manually",
        ):
            raise RelayGitHubError(502, "workflow identity unverifiable")
        path = self._metadata_name(row.get("path"), 1024)
        return {"workflow": {"id": ident, "path": path, "state": row["state"]}}

    def wf_artifact_get(self, repo, args):
        _only(args, ("repo", "artifact_id"))
        ident = _int(args, "artifact_id")
        item = self._artifact_inventory(self._get(f"/repos/{repo}/actions/artifacts/{ident}"))
        if item["id"] != ident:
            raise RelayGitHubError(502, "artifact identity unverifiable")
        return {"artifact": item}

    def wf_artifacts_page(self, repo, args):
        _only(args, ("repo", "page", "per_page"))
        page, limit = _int(args, "page", 1, 1000) if "page" in args else 1, _page(args)
        rows, total = self._inventory_page(
            self._get(f"/repos/{repo}/actions/artifacts?per_page={limit}&page={page}"),
            "artifacts",
            limit,
            self._artifact_inventory,
        )
        return self._context_size(
            {
                "artifacts": rows,
                "total": total,
                "page": page,
                "has_more": len(rows) == limit,
                "snapshot": False,
            }
        )

    def wf_caches_page(self, repo, args):
        _only(args, ("repo", "page", "per_page"))
        page, limit = _int(args, "page", 1, 1000) if "page" in args else 1, _page(args)
        rows, total = self._inventory_page(
            self._get(f"/repos/{repo}/actions/caches?per_page={limit}&page={page}"),
            "actions_caches",
            limit,
            self._cache_inventory,
        )
        return self._context_size(
            {
                "caches": rows,
                "total": total,
                "page": page,
                "has_more": len(rows) == limit,
                "snapshot": False,
            }
        )

    def wf_cache_usage(self, repo, args):
        _only(args, ("repo",))
        row = self._get(f"/repos/{repo}/actions/cache/usage")
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("full_name"), str)
            or row["full_name"].lower() != repo.lower()
        ):
            raise RelayGitHubError(502, "cache repository identity unverifiable")
        return {
            "repo": repo,
            "active_caches_size_in_bytes": self._inventory_int(row, "active_caches_size_in_bytes"),
            "active_caches_count": self._inventory_int(row, "active_caches_count"),
        }

    def _attempt_metadata(self, row, run_id, head, attempt, job=False):
        ident = self._inventory_int(row, "id", 1)
        if (
            not job
            and ident != run_id
            or job
            and self._inventory_int(row, "run_id", 1) != run_id
            or row.get("head_sha") != head
            or self._inventory_int(row, "run_attempt", 1) != attempt
            or row.get("status")
            not in ("queued", "in_progress", "completed", "waiting", "requested", "pending")
            or row.get("conclusion")
            not in (
                None,
                "success",
                "failure",
                "neutral",
                "cancelled",
                "skipped",
                "timed_out",
                "action_required",
                "stale",
                "startup_failure",
            )
            or (row["status"] == "completed") != (row.get("conclusion") is not None)
        ):
            raise RelayGitHubError(502, "attempt identity or state unverifiable")
        return {
            "id": ident,
            "run_id": run_id,
            "head_sha": head,
            "run_attempt": attempt,
            "status": row["status"],
            "conclusion": row.get("conclusion"),
        }

    def wf_run_attempt_get(self, repo, args):
        _only(args, ("repo", "run_id", "head_sha", "run_attempt"))
        run, head, attempt = (
            _int(args, "run_id"),
            _sha(args, "head_sha"),
            _int(args, "run_attempt", 1, 1000000),
        )
        row = self._get(f"/repos/{repo}/actions/runs/{run}/attempts/{attempt}")
        return {"run": self._attempt_metadata(row, run, head, attempt)}

    def wf_run_attempt_jobs(self, repo, args):
        _only(args, ("repo", "run_id", "head_sha", "run_attempt", "page", "per_page"))
        run, head, attempt = (
            _int(args, "run_id"),
            _sha(args, "head_sha"),
            _int(args, "run_attempt", 1, 1000000),
        )
        page, limit = _int(args, "page", 1, 1000) if "page" in args else 1, _page(args)
        rows, total = self._inventory_page(
            self._get(
                f"/repos/{repo}/actions/runs/{run}/attempts/{attempt}/jobs?per_page={limit}&page={page}"
            ),
            "jobs",
            limit,
            lambda row: self._attempt_metadata(row, run, head, attempt, True),
        )
        return {
            "jobs": rows,
            "run_id": run,
            "head_sha": head,
            "run_attempt": attempt,
            "total": total,
            "page": page,
            "has_more": len(rows) == limit,
            "snapshot": False,
        }

    def wf_run_pending_deployments(self, repo, args):
        _only(args, ("repo", "run_id", "head_sha", "run_attempt"))
        # Both observed run identities must match; the pending list is still mutable, not an atomic snapshot.
        identity = self._actions_identity(repo, args)
        rows = self._get(f"/repos/{repo}/actions/runs/{identity['run_id']}/pending_deployments")
        if not isinstance(rows, list) or len(rows) > 100:
            raise RelayGitHubError(502, "pending deployment list unverifiable")
        result = []
        for row in rows:
            if not isinstance(row, dict) or type(row.get("current_user_can_approve")) is not bool:
                raise RelayGitHubError(502, "pending approval metadata unverifiable")
            env = row.get("environment")
            result.append(
                {
                    "id": self._inventory_int(env, "id", 1),
                    "name": self._metadata_name(env.get("name"), 100),
                    "wait_timer": self._inventory_int(row, "wait_timer"),
                    "current_user_can_approve": row["current_user_can_approve"],
                }
            )
        if len({r["id"] for r in result}) != len(result):
            raise RelayGitHubError(502, "pending environment duplicate")
        self._actions_identity(repo, args)
        return {
            "environments": result,
            "run_id": identity["run_id"],
            "head_sha": identity["head_sha"],
            "run_attempt": identity["run_attempt"],
            "snapshot": False,
        }

    def wf_job_get(self, repo, args):
        _only(args, ("repo", "job_id", "run_id", "head_sha", "run_attempt"))
        return {"job": self._actions_identity(repo, args, True)}

    def _actions_change(self, repo, args, operation, job=False):
        observed = self._actions_identity(repo, args, job)
        rerun = operation in ("job_rerun", "rerun_all")
        if rerun and observed["status"] != "completed":
            raise Refused("only completed workflow attempts may be rerun")
        if operation == "force_cancel" and observed["status"] == "completed":
            raise Refused("completed workflow cannot be force cancelled")
        if operation == "logs_delete" and observed["status"] != "completed":
            raise Refused("only completed workflow logs may be deleted")
        root = (
            f"/repos/{repo}/actions/jobs/{observed['job_id']}"
            if job
            else f"/repos/{repo}/actions/runs/{observed['run_id']}"
        )
        suffix = {
            "job_rerun": "rerun",
            "rerun_all": "rerun",
            "force_cancel": "force-cancel",
            "logs_delete": "logs",
        }[operation]
        self.client._call(
            "DELETE" if operation == "logs_delete" else "POST",
            root + "/" + suffix,
            {"enable_debug_logging": False} if rerun else None,
            bearer=self.bearer,
            expected_status=201 if rerun else 202 if operation == "force_cancel" else 204,
            allow_empty_object=rerun or operation == "force_cancel",
        )
        return {**observed, "requested": operation, "completed": False, "atomic": False}

    def wf_job_rerun(self, repo, args):
        _only(args, ("repo", "job_id", "run_id", "head_sha", "run_attempt"))
        return self._actions_change(repo, args, "job_rerun", True)

    def wf_run_rerun_all(self, repo, args):
        _only(args, ("repo", "run_id", "head_sha", "run_attempt"))
        return self._actions_change(repo, args, "rerun_all")

    def wf_run_force_cancel(self, repo, args):
        _only(args, ("repo", "run_id", "head_sha", "run_attempt"))
        return self._actions_change(repo, args, "force_cancel")

    def wf_run_logs_delete(self, repo, args):
        _only(args, ("repo", "run_id", "head_sha", "run_attempt"))
        return self._actions_change(repo, args, "logs_delete")

    def wf_run_rerun(self, repo, args):
        return self._run_post(repo, args, "rerun-failed-jobs")

    def wf_run_cancel(self, repo, args):
        return self._run_post(repo, args, "cancel")

    def wf_run_approve(self, repo, args):
        return self._run_post(repo, args, "approve")

    def wf_git_blob_binary_get(self, repo, args):
        _only(args, ("repo", "sha"))
        sha = _sha(args, "sha")
        try:
            value = self._get(f"/repos/{repo}/git/blobs/{sha}")
        except RelayGitHubError as exc:
            if exc.code == "response_too_large":
                raise Refused("binary blob exceeds supported response size") from None
            raise
        if isinstance(value, dict) and type(value.get("size")) is int and value["size"] > 32000:
            raise Refused("binary blob exceeds supported size")
        if (
            not isinstance(value, dict)
            or value.get("sha") != sha
            or value.get("encoding") != "base64"
            or type(value.get("size")) is not int
            or not 0 <= value["size"] <= 32000
            or not isinstance(value.get("content"), str)
            or len(value["content"]) > 48000
        ):
            raise RelayGitHubError(502, "binary blob receipt unverifiable")
        try:
            raw = base64.b64decode("".join(value["content"].split()), validate=True)
        except (ValueError, binascii.Error):
            raise RelayGitHubError(502, "binary blob encoding unverifiable") from None
        if (
            len(raw) != value["size"]
            or hashlib.sha1(
                b"blob " + str(len(raw)).encode() + b"\0" + raw, usedforsecurity=False
            ).hexdigest()
            != sha
        ):
            raise RelayGitHubError(502, "binary blob identity unverifiable")
        # Latin1 preserves all ASCII credential-shaped byte sequences, even in binary.
        # This is known-pattern scanning, never a guarantee of secret-free content.
        if file_content_scan_enabled() and find_secret(raw.decode("latin1")):
            raise Refused("credential-shaped binary blob refused")
        return {
            "blob": {
                "sha": sha,
                "size": len(raw),
                "content_b64": base64.b64encode(raw).decode("ascii"),
            }
        }

    def wf_git_tree_create(self, repo, args):
        _only(args, ("repo", "base_tree", "files", "allow_large_text"))
        base = _sha(args, "base_tree")
        large = args.get("allow_large_text")
        if large is not None and large is not True and large is not False:
            raise Refused("invalid files")
        total_cap = MAX_WORKFLOW_TEXT_LARGE if large is True else MAX_WORKFLOW_TEXT
        files = args.get("files")
        if not isinstance(files, list) or not 1 <= len(files) <= 20:
            raise Refused("invalid files")
        entries, seen, total, referenced_total = [], set(), 0, 0
        source_cache = {}
        validated_blobs = {}
        for index, value in enumerate(files):
            if not isinstance(value, dict):
                raise Refused("invalid file")
            _only(value, ("path", "text", "sha", "mode", "source_commit", "delete", "commit_sha"))
            path = _path(value)
            if find_secret(path) or self._provider_token_text(path):
                raise Refused("credential-shaped file path refused")
            mode = _enum(value, "mode", ("100644", "100755", "120000", "160000"))
            text, sha = value.get("text"), value.get("sha")
            if _workflow_path(path) and not self.workflow_write_allowed:
                raise Refused("workflow permission required for this path")
            delete = value.get("delete")
            if (delete is not None and delete is not True) or (
                delete is True
                and (
                    text is not None
                    or sha is not None
                    or "source_commit" in value
                    or "commit_sha" in value
                )
            ):
                raise Refused("invalid file content or path")
            if (
                path in seen
                or any(path.startswith(x + "/") or x.startswith(path + "/") for x in seen)
                or (delete is not True and mode != "160000" and (text is None) == (sha is None))
                or ("source_commit" in value and sha is None)
            ):
                raise Refused("invalid file content or path")
            if "commit_sha" in value and mode != "160000":
                raise Refused("invalid file content or path")
            if mode == "160000" and delete is not True:
                # A submodule entry is a gitlink: a commit sha only, no content to scan.
                commit_sha = value.get("commit_sha")
                if (
                    not isinstance(commit_sha, str)
                    or not _SHA.fullmatch(commit_sha)
                    or text is not None
                    or sha is not None
                    or "source_commit" in value
                ):
                    raise Refused("invalid file content or path")
                seen.add(path)
                entries.append({"path": path, "mode": mode, "type": "commit", "sha": commit_sha})
                continue
            if mode == "120000" and delete is not True:
                # A symlink target is text, scanned like any file below.  Only a relative
                # target that stays inside the repository is carried.
                if sha is not None or "source_commit" in value or not _symlink_target_ok(text):
                    raise Refused("invalid file content or path")
            if delete is True:
                # A deletion drops the path from the base tree (sha: null).  It
                # adds no content, so there is nothing new to scan:  the path
                # checks and the workflow gate above apply exactly as for a
                # write, and the dedupe guard just ran.
                seen.add(path)
                entries.append(
                    {
                        "path": path,
                        "mode": mode,
                        "type": "commit" if mode == "160000" else "blob",
                        "sha": None,
                    }
                )
                continue
            if sha is not None:
                # An existing-blob reference still carries the attestation: the
                # blob is fetched and scanned exactly like supplied text, so a
                # sha entry can never smuggle unscanned content into a tree.
                # Referenced bytes never cross the MCP body, so they draw from
                # the raw work budget (MAX_FILES_RAW), not the transport cap.
                if not isinstance(sha, str) or not _SHA.fullmatch(sha):
                    raise Refused("invalid file content or path")
                if "source_commit" in value:
                    from .same_path_reuse import verify_same_path

                    try:
                        size = verify_same_path(
                            self._get,
                            repo,
                            value["source_commit"],
                            path,
                            sha,
                            mode,
                            MAX_FILE_RAW,
                            source_cache,
                        )
                    except RelayGitHubError as exc:
                        if exc.code == "response_too_large":
                            raise Refused("source object proof exceeds bounds") from None
                        if exc.status in (0, 408) or exc.status >= 500:
                            raise PreReadUnavailable(
                                "source proof unavailable; no write attempted"
                            ) from None
                        raise
                    except (ValueError, TypeError, KeyError):
                        raise Refused("same-path source object proof refused") from None
                    # Metadata provenance is necessary, not a secret-scan waiver.
                    # Fetch exact bytes and apply absolute live/provider guards even
                    # for a release-reviewed unchanged fixture object.
                    key = ("fixture-bytes", repo, sha)
                    try:
                        if key not in source_cache:
                            blob = _obj(self._get(f"/repos/{repo}/git/blobs/{sha}"))
                            if (
                                blob.get("sha") != sha
                                or blob.get("encoding") != "base64"
                                or type(blob.get("size")) is not int
                                or not isinstance(blob.get("content"), str)
                            ):
                                raise ValueError("invalid reviewed blob receipt")
                            raw = base64.b64decode("".join(blob["content"].split()), validate=True)
                            if (
                                len(raw) > MAX_FILE_RAW
                                or len(raw) != blob["size"]
                                or hashlib.sha1(
                                    b"blob " + str(len(raw)).encode() + b"\0" + raw
                                ).hexdigest()
                                != sha
                            ):
                                raise ValueError("invalid reviewed blob identity")
                            source_cache[key] = raw.decode("utf-8", "strict")
                        decoded = source_cache[key]
                        if len(decoded.encode("utf-8")) != size:
                            raise ValueError("reviewed source size mismatch")
                        # Always execute the full scanner. Only the exact immutable
                        # reviewed fixture may retain its baseline shaped finding.
                        find_secret(decoded)
                        if (file_content_scan_enabled() and self._provider_token_text(decoded)) or (
                            self.bearer and self.bearer in decoded
                        ):
                            raise ValueError("absolute credential guard")
                    except RelayGitHubError as exc:
                        if exc.status in (0, 408) or exc.status >= 500:
                            raise PreReadUnavailable(
                                "reviewed blob unavailable; no write attempted"
                            ) from None
                        raise
                    except (ValueError, TypeError, KeyError, UnicodeError, binascii.Error):
                        raise Refused("reviewed fixture bytes refused") from None
                    referenced_total += size
                    if referenced_total > MAX_FILES_RAW:
                        raise Refused("file content budget exceeded")
                    seen.add(path)
                    entries.append({"path": path, "mode": mode, "type": "blob", "sha": sha})
                    continue
                if sha not in validated_blobs:
                    # The pre-read runs before any dispatch:  a transient upstream
                    # failure here means NO write was attempted, so it releases the
                    # idempotency key as retryable instead of locking it unknown.
                    try:
                        blob = _obj(self._get(f"/repos/{repo}/git/blobs/{sha}"))
                    except RelayGitHubError as exc:
                        if exc.code == "response_too_large":
                            raise Refused(
                                "referenced blob exceeds supported response size"
                            ) from None
                        if exc.status in (0, 408) or exc.status >= 500:
                            raise PreReadUnavailable(
                                "blob pre-read unavailable; no write attempted"
                            ) from None
                        raise
                    raw = blob.get("content")
                    if (
                        blob.get("sha") != sha
                        or blob.get("encoding") != "base64"
                        or type(blob.get("size")) is not int
                        or not 0 <= blob["size"] <= MAX_REF_BLOB_RAW
                        or not isinstance(raw, str)
                        or len(raw) > ((MAX_REF_BLOB_RAW + 2) // 3) * 4 + MAX_REF_BLOB_RAW // 30
                    ):
                        raise Refused("referenced blob unavailable or unsupported")
                    try:
                        # GitHub wraps blob content base64 at 60 columns; strip the
                        # whitespace before validating, as the other blob reads do.
                        decoded_raw = base64.b64decode("".join(raw.split()), validate=True)
                    except (binascii.Error, ValueError):
                        raise Refused("referenced blob unavailable or unsupported") from None
                    # Budgets measure the decoded bytes, never the receipt's declared
                    # size:  a receipt that understates blob["size"] cannot smuggle
                    # content past the raw work budget.
                    if len(decoded_raw) > MAX_REF_BLOB_RAW:
                        raise Refused("referenced blob exceeds the per-file raw budget")
                    if (
                        len(decoded_raw) != blob["size"]
                        or hashlib.sha1(
                            b"blob " + str(len(decoded_raw)).encode() + b"\0" + decoded_raw,
                            usedforsecurity=False,
                        ).hexdigest()
                        != sha
                    ):
                        raise Refused("unverifiable blob reference")
                    validated_blobs[sha] = decoded_raw
                decoded_raw = validated_blobs[sha]
                # Cache verified bytes only, not path-dependent scan approvals.
                category = unreviewed_file_secret(repo, path, decoded_raw, known=self.loaded_known)
                if category:
                    raise Refused(scan_refusal(path, category))
                try:
                    decoded = decoded_raw.decode("utf-8")
                except UnicodeDecodeError:
                    # Binary content: the same known-pattern scan the binary read uses
                    # (latin1 keeps every ASCII credential-shaped sequence), the provider
                    # token guard and the loaded-credential guard.  Never a guarantee of
                    # secret-free content, but no weaker than the text path's patterns.
                    decoded = decoded_raw.decode("latin1")
                    if (file_content_scan_enabled() and find_secret(decoded)) or any(
                        k and k in decoded for k in self.loaded_known
                    ):
                        raise Refused("credential-shaped binary blob refused") from None
                # A provider-key shape is absolute on this route, and the
                # fleet git CLI refuses the same shape before it offers it, so
                # the two never disagree about what may be published.
                if file_content_scan_enabled() and self._provider_token_text(decoded):
                    raise Refused("credential-shaped content refused")
                referenced_total += len(decoded_raw)
                if referenced_total > MAX_FILES_RAW:
                    raise Refused("file content budget exceeded")
                seen.add(path)
                entries.append({"path": path, "mode": mode, "type": "blob", "sha": sha})
                continue
            if not isinstance(text, str) or (
                file_content_scan_enabled() and self._provider_token_text(text)
            ):
                raise Refused("invalid file content or path")
            # The file-aware gate, the one the referenced-blob path below uses
            # and the one the fleet git CLI reads a pushed file with:  a source
            # expression, a reviewed fixture and an inline `scan:allow` marker
            # are all read the same way, so the client never offers the relay
            # content it would refuse.  A provider-key shape is absolute and
            # refuses above, and every loaded credential still refuses.
            text_category = unreviewed_file_secret(
                repo, path, text.encode("utf-8", "replace"), known=self.loaded_known
            )
            if text_category:
                raise Refused(scan_refusal(f"args.files[{index}].text", text_category))
            try:
                total += len(text.encode("utf-8"))
            except UnicodeEncodeError:
                raise Refused("invalid file content or path") from None
            if total > total_cap:
                raise Refused("file content budget exceeded")
            seen.add(path)
            entries.append({"path": path, "mode": mode, "type": "blob", "content": text})
        result = self.client._call(
            "POST",
            f"/repos/{repo}/git/trees",
            {"base_tree": base, "tree": entries},
            bearer=self.bearer,
        )
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("sha"), str)
            or not _SHA.fullmatch(result["sha"])
            or result.get("truncated") is not False
            or not isinstance(result.get("tree"), list)
        ):
            raise RelayGitHubError(502, "tree creation receipt unverifiable")
        return {"tree": {"sha": result["sha"], "files": len(entries)}}

    def wf_git_commit_create(self, repo, args):
        _only(args, ("repo", "tree_sha", "parents", "message"))
        tree = _sha(args, "tree_sha")
        parents, message = args.get("parents"), args.get("message")
        if (
            not isinstance(parents, list)
            or not 1 <= len(parents) <= 2
            or any(not isinstance(x, str) or not _SHA.fullmatch(x) for x in parents)
            or len(set(parents)) != len(parents)
            or not isinstance(message, str)
            or not message.strip()
            or find_secret(message)
            or self._provider_token_text(message)
        ):
            raise Refused("invalid commit input")
        try:
            message_size = len(message.encode("utf-8"))
        except UnicodeEncodeError:
            raise Refused("invalid commit input") from None
        if message_size > 32768:
            raise Refused("invalid commit input")
        result = self.client._call(
            "POST",
            f"/repos/{repo}/git/commits",
            {"tree": tree, "parents": parents, "message": message},
            bearer=self.bearer,
        )
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("sha"), str)
            or not _SHA.fullmatch(result["sha"])
            or not isinstance(result.get("tree"), dict)
            or result["tree"].get("sha") != tree
            or not isinstance(result.get("parents"), list)
            or len(result["parents"]) != len(parents)
            or any(
                not isinstance(x, dict) or x.get("sha") != expected
                for x, expected in zip(result["parents"], parents)
            )
        ):
            raise RelayGitHubError(502, "commit creation receipt unverifiable")
        return {
            "commit": {
                "sha": result["sha"],
                "tree_sha": tree,
                "parents": parents,
            }
        }

    def wf_git_blob_get(self, repo, args):
        _only(args, ("repo", "sha", "allow_large_text"))
        sha = _sha(args, "sha")
        large = args.get("allow_large_text")
        if large is not None and large is not True and large is not False:
            raise Refused("invalid blob read")
        size_cap = MAX_WORKFLOW_TEXT_LARGE if large is True else MAX_WORKFLOW_TEXT
        b64_cap = MAX_WORKFLOW_TEXT_LARGE_B64 if large is True else 60000
        value = self._get(f"/repos/{repo}/git/blobs/{sha}")
        if isinstance(value, dict) and type(value.get("size")) is int and value["size"] > size_cap:
            raise Refused("blob exceeds supported text size")
        if (
            not isinstance(value, dict)
            or value.get("sha") != sha
            or value.get("encoding") != "base64"
            or type(value.get("size")) is not int
            or not 0 <= value["size"] <= size_cap
            or not isinstance(value.get("content"), str)
            or len(value["content"]) > b64_cap
        ):
            raise RelayGitHubError(502, "blob receipt unsupported or unverifiable")
        try:
            raw = base64.b64decode("".join(value["content"].split()), validate=True)
            text = raw.decode("utf-8")
        except UnicodeError:
            raise Refused("binary blob text is not supported") from None
        except (ValueError, binascii.Error):
            raise RelayGitHubError(502, "blob encoding unverifiable") from None
        if (
            len(raw) != value["size"]
            or hashlib.sha1(
                b"blob " + str(len(raw)).encode() + b"\0" + raw, usedforsecurity=False
            ).hexdigest()
            != sha
        ):
            raise RelayGitHubError(502, "blob identity unverifiable")
        if file_content_scan_enabled() and find_secret(text):
            raise Refused("credential-shaped blob text refused")
        # Explicitly scan decoded text, never opaque base64.
        return {"blob": {"sha": sha, "size": len(raw), "text": text}}

    def wf_git_blob_create(self, repo, args):
        _only(args, ("repo", "text", "content_b64", "allow_large_text"))
        if "content_b64" in args:
            return self._wf_git_blob_create_binary(repo, args)
        text = args.get("text")
        if (
            not isinstance(text, str)
            or (
                file_content_scan_enabled()
                and (find_secret(text) or self._provider_token_text(text))
            )
            or any(k and k in text for k in self.loaded_known)
        ):
            raise Refused("invalid blob text")
        large = args.get("allow_large_text")
        if large is not None and large is not True and large is not False:
            raise Refused("invalid blob text")
        cap = MAX_WORKFLOW_TEXT_LARGE if large is True else MAX_WORKFLOW_TEXT
        try:
            raw = text.encode("utf-8")
        except UnicodeError:
            raise Refused("invalid blob text") from None
        if len(raw) > cap or (
            file_content_scan_enabled() and (find_secret(text) or re.search(PROVIDER_PATTERN, text))
        ):
            raise Refused("invalid blob text")
        sha = hashlib.sha1(
            b"blob " + str(len(raw)).encode() + b"\0" + raw, usedforsecurity=False
        ).hexdigest()
        result = self.client._call(
            "POST",
            f"/repos/{repo}/git/blobs",
            {"content": text, "encoding": "utf-8"},
            bearer=self.bearer,
        )
        if not isinstance(result, dict) or result.get("sha") != sha:
            raise RelayGitHubError(502, "blob creation receipt unverifiable")
        return {"blob": {"sha": sha, "size": len(raw)}}

    def _wf_git_blob_create_binary(self, repo, args):
        # The verb's advertised schema carries allow_large_text alongside
        # content_b64 (the hosted front offers it for the verb as a whole),
        # so the binary path accepts and validates it exactly like the text
        # path does instead of refusing every call that carries it.  The
        # binary size cap below is separate and unchanged.
        if set(args) - {"repo", "content_b64", "allow_large_text"}:
            raise Refused("invalid blob content")
        large = args.get("allow_large_text")
        if large is not None and large is not True and large is not False:
            raise Refused("invalid blob content")
        b64 = args.get("content_b64")
        if not isinstance(b64, str) or len(b64) > ((MAX_REF_BLOB_RAW + 2) // 3) * 4 + 16:
            raise Refused("invalid blob content")
        try:
            raw = base64.b64decode("".join(b64.split()), validate=True)
        except (ValueError, binascii.Error):
            raise Refused("invalid blob content") from None
        if len(raw) > MAX_REF_BLOB_RAW:
            raise Refused("invalid blob content")
        scan = raw.decode("latin1")
        if (
            file_content_scan_enabled()
            and (
                find_secret(scan)
                or self._provider_token_text(scan)
                or re.search(PROVIDER_PATTERN, scan)
            )
        ) or any(k and k in scan for k in self.loaded_known):
            raise Refused("credential-shaped binary blob refused")
        sha = hashlib.sha1(
            b"blob " + str(len(raw)).encode() + b"\0" + raw, usedforsecurity=False
        ).hexdigest()
        result = self.client._call(
            "POST",
            f"/repos/{repo}/git/blobs",
            {"content": base64.b64encode(raw).decode("ascii"), "encoding": "base64"},
            bearer=self.bearer,
        )
        if not isinstance(result, dict) or result.get("sha") != sha:
            raise RelayGitHubError(502, "blob creation receipt unverifiable")
        return {"blob": {"sha": sha, "size": len(raw)}}

    def wf_git_commit_get(self, repo, args):
        # Reads via the commit endpoint (not the raw git-object endpoint) so the
        # native author/committer identity (name/email/date) AND the provider
        # account login/type are both validated. NOTE: the REST representation
        # omits signature/encoding header bytes, so the returned fields describe
        # the object but do NOT let a caller reconstruct byte-identical commit
        # content or re-derive its hash; hash identity claims require the raw
        # object and are out of this verb's contract.
        _only(args, ("repo", "sha"))
        sha = _sha(args, "sha")
        try:
            result = self._get(f"/repos/{repo}/commits/{sha}")
        except RelayGitHubError as exc:
            # The commits endpoint renders the diff, and the relay's own response
            # bound refuses a payload over 1 MiB, so a merge commit with a large
            # first-parent diff cannot be read that way even though the object
            # itself is fine.  The git database answers the same sha without a diff
            # (AFC-933).  A transport failure is not a refusal and is never retried
            # here.
            if not self._commit_read_refused(exc):
                raise
            return self._commit_from_git_database(repo, sha)
        core = result.get("commit") if isinstance(result, dict) else None
        if isinstance(result, dict) and (
            isinstance(core, dict)
            and isinstance(core.get("message"), str)
            and len(core["message"].encode("utf-8")) > 32768
            or isinstance(result.get("parents"), list)
            and len(result["parents"]) > 20
        ):
            raise Refused("commit exceeds supported read limits")
        if (
            not isinstance(result, dict)
            or result.get("sha") != sha
            or not isinstance(core, dict)
            or not isinstance(core.get("tree"), dict)
            or not isinstance(core["tree"].get("sha"), str)
            or not _SHA.fullmatch(core["tree"]["sha"])
            or not isinstance(core.get("message"), str)
            or len(core["message"].encode("utf-8")) > 32768
            or not isinstance(result.get("parents"), list)
            or len(result["parents"]) > 20
        ):
            raise RelayGitHubError(502, "git commit receipt unsupported or unverifiable")
        parents = []
        for value in result["parents"]:
            if (
                not isinstance(value, dict)
                or not isinstance(value.get("sha"), str)
                or not _SHA.fullmatch(value["sha"])
            ):
                raise RelayGitHubError(502, "git commit parent unverifiable")
            parents.append(value["sha"])
        if find_secret(core["message"]) or re.search(PROVIDER_PATTERN, core["message"]):
            raise Refused("credential-shaped commit message refused")

        def native(part):
            who = core.get(part)
            if (
                not isinstance(who, dict)
                or not isinstance(who.get("name"), str)
                or len(who["name"]) > 256
                or not isinstance(who.get("email"), str)
                or len(who["email"]) > 256
                or not isinstance(who.get("date"), str)
                or len(who["date"]) > 100
            ):
                raise RelayGitHubError(502, "git commit author unverifiable")
            return {"name": who["name"], "email": who["email"], "date": who["date"]}

        def account(part):
            # A null provider account is a true unknown (unmatched email), never
            # a default; a present account must carry verifiable login/type.
            who = result.get(part)
            if who is None:
                return None
            if (
                not isinstance(who, dict)
                or not isinstance(who.get("login"), str)
                or who.get("type") not in ("User", "Bot", "Organization", "Mannequin")
            ):
                raise RelayGitHubError(502, "git commit author unverifiable")
            return {"login": who["login"], "type": who["type"]}

        return {
            "commit": {
                "sha": sha,
                "tree_sha": core["tree"]["sha"],
                "parents": parents,
                "message": core["message"],
                "author": native("author"),
                "committer": native("committer"),
                "author_account": account("author"),
                "committer_account": account("committer"),
            }
        }

    @staticmethod
    def _commit_read_refused(exc):
        """Whether the failure refuses the commit's diff rather than the request.

        The relay's own response bound refuses a payload over 1 MiB with status 0 and
        the code "response_too_large", and the commits endpoint renders the diff, so a
        merge commit with a large first-parent diff is refused exactly that way.  The
        provider refuses the same diff with 409 Conflict, the documented status for a
        commit read beside 404 and 422.  Every other failure is re-raised: an auth,
        permission, rate-limit or provider error would answer the git database the same
        way, so a second call would double the traffic and hide the cause (AFC-933).
        """
        return exc.code == "response_too_large" or exc.status == COMMIT_DIFF_REFUSED

    def _commit_from_git_database(self, repo, sha):
        """Read a commit's metadata from the git database, which answers without a diff.

        GitHub's commits endpoint renders a commit's diff against its first parent and
        refuses a commit whose diff is too large for it to show.  The commit object is
        fine, so the same fields are read from the git database, which answers them
        without a diff.  The database carries no provider account, so the account is
        reported as the unknown it is (AFC-933).  When the database refuses the sha as
        well, the upstream refusal stands: nothing here invents a commit.
        """
        try:
            data = self._get(f"/repos/{repo}/git/commits/{sha}")
        except RelayGitHubError as exc:
            # The database is the authority on the object, so its refusal is the
            # answer: nothing here invents a commit.
            raise exc from None
        tree = data.get("tree") if isinstance(data, dict) else None
        message = data.get("message") if isinstance(data, dict) else None
        parents = data.get("parents") if isinstance(data, dict) else None
        if (
            not isinstance(data, dict)
            or data.get("sha") != sha
            or not isinstance(tree, dict)
            or not isinstance(tree.get("sha"), str)
            or not _SHA.fullmatch(tree["sha"])
            or not isinstance(message, str)
            or not isinstance(parents, list)
        ):
            raise RelayGitHubError(502, "git commit receipt unsupported or unverifiable")
        # The primary path refuses these limits terminally, so the fallback refuses
        # them the same way instead of reporting an upstream error.
        if len(message.encode("utf-8")) > 32768 or len(parents) > 20:
            raise Refused("commit exceeds supported read limits")
        for value in parents:
            if (
                not isinstance(value, dict)
                or not isinstance(value.get("sha"), str)
                or not _SHA.fullmatch(value["sha"])
            ):
                raise RelayGitHubError(502, "git commit parent unverifiable")
        if find_secret(message) or re.search(PROVIDER_PATTERN, message):
            raise Refused("credential-shaped commit message refused")

        def native(part):
            who = data.get(part)
            if (
                not isinstance(who, dict)
                or not isinstance(who.get("name"), str)
                or len(who["name"]) > 256
                or not isinstance(who.get("email"), str)
                or len(who["email"]) > 256
                or not isinstance(who.get("date"), str)
                or len(who["date"]) > 100
            ):
                raise RelayGitHubError(502, "git commit author unverifiable")
            return {"name": who["name"], "email": who["email"], "date": who["date"]}

        return {
            "commit": {
                "sha": sha,
                "tree_sha": tree["sha"],
                "parents": [value["sha"] for value in parents],
                "message": message,
                "author": native("author"),
                "committer": native("committer"),
                "author_account": None,
                "committer_account": None,
            }
        }

    def wf_git_tree_get(self, repo, args):
        _only(args, ("repo", "sha"))
        sha = _sha(args, "sha")
        result = self._get(f"/repos/{repo}/git/trees/{sha}")
        if (
            isinstance(result, dict)
            and isinstance(result.get("tree"), list)
            and len(result["tree"]) > 100
        ):
            raise Refused("tree exceeds supported entry count")
        if (
            not isinstance(result, dict)
            or result.get("sha") != sha
            or type(result.get("truncated")) is not bool
            or not isinstance(result.get("tree"), list)
            or len(result["tree"]) > 100
        ):
            raise RelayGitHubError(502, "git tree receipt unsupported or unverifiable")
        entries = []
        for value in result["tree"]:
            if (
                not isinstance(value, dict)
                or not isinstance(value.get("sha"), str)
                or not _SHA.fullmatch(value["sha"])
                or value.get("type") not in ("blob", "tree", "commit")
                or value.get("mode") not in ("100644", "100755", "040000", "120000", "160000")
                or not isinstance(value.get("path"), str)
                or not value["path"]
                or len(value["path"].encode("utf-8")) > 1024
            ):
                raise RelayGitHubError(502, "git tree entry unverifiable")
            entries.append({k: value[k] for k in ("sha", "type", "mode", "path")})
        return {"tree": {"sha": sha, "entries": entries, "truncated": result["truncated"]}}

    def wf_file_rename(self, repo, args):
        """Rename one regular blob without fetching its contents or overwriting a destination."""
        _only(
            args,
            (
                "repo",
                "source_path",
                "destination_path",
                "branch",
                "message",
                "expected_head_sha",
                "prior_sha",
            ),
        )
        source, dest = _path(args, "source_path"), _path(args, "destination_path")
        branch, head, prior = (
            _ref(args, "branch"),
            _sha(args, "expected_head_sha"),
            _sha(args, "prior_sha"),
        )
        message = args.get("message")
        if source == dest or source.startswith(dest + "/") or dest.startswith(source + "/"):
            raise Refused("rename paths overlap")
        if branch.startswith("refs/") or any(self._write_path_denied(x) for x in (source, dest)):
            raise Refused("qualified refs and workflow paths refused")
        if any(len(x) > 1024 or len(x.split("/")) > 8 for x in (source, dest)):
            raise Refused("rename path exceeds bounds")
        if not isinstance(message, str) or not message.strip() or "\x00" in message:
            raise Refused("invalid rename message")
        try:
            encoded = message.encode("utf-8")
        except UnicodeEncodeError:
            raise Refused("invalid rename message") from None
        if (
            len(encoded) > 500
            or find_secret(message)
            or re.search(
                PROVIDER_PATTERN,
                message,
            )
        ):
            raise Refused("invalid rename message")
        try:
            info = self._get(f"/repos/{repo}")
            if (
                not isinstance(info, dict)
                or not isinstance(info.get("default_branch"), str)
                or not info["default_branch"]
            ):
                raise RelayGitHubError(502, "rename repository pre-read unverifiable")
            if _is_default_branch(branch, info["default_branch"]):
                raise Refused("default branch is not writable")
            ref = self._get(f"/repos/{repo}/git/ref/heads/{quote(branch, safe='/')}")
            provider_branch = _provider_ref_branch(ref)
            if provider_branch is None or _is_default_branch(
                provider_branch, info["default_branch"]
            ):
                raise Refused("default branch is not writable")
            if (
                not isinstance(ref, dict)
                or ref.get("ref") != "refs/heads/" + branch
                or not isinstance(ref.get("object"), dict)
                or ref["object"].get("type") != "commit"
                or ref["object"].get("sha") != head
            ):
                raise Refused("exact branch head not matched")
            commit = self._get(f"/repos/{repo}/git/commits/{head}")
            if (
                not isinstance(commit, dict)
                or commit.get("sha") != head
                or not isinstance(commit.get("tree"), dict)
                or not isinstance(commit["tree"].get("sha"), str)
                or not _SHA.fullmatch(commit["tree"]["sha"])
            ):
                raise RelayGitHubError(502, "rename base commit unverifiable")
            base = commit["tree"]["sha"]
            cache = {}

            def entry(path):
                tree = base
                parts = path.split("/")
                for pos, part in enumerate(parts):
                    if tree not in cache:
                        value = self._get(f"/repos/{repo}/git/trees/{tree}")
                        if (
                            not isinstance(value, dict)
                            or value.get("sha") != tree
                            or value.get("truncated") is not False
                            or not isinstance(value.get("tree"), list)
                            or len(value["tree"]) > 1000
                        ):
                            raise RelayGitHubError(502, "rename tree pre-read incomplete")
                        entries = {}
                        for item in value["tree"]:
                            if (
                                not isinstance(item, dict)
                                or not isinstance(item.get("path"), str)
                                or "/" in item["path"]
                                or not item["path"]
                                or item["path"] in entries
                                or not isinstance(item.get("sha"), str)
                                or not _SHA.fullmatch(item["sha"])
                                or (item.get("type"), item.get("mode"))
                                not in (
                                    ("blob", "100644"),
                                    ("blob", "100755"),
                                    ("blob", "120000"),
                                    ("tree", "040000"),
                                    ("commit", "160000"),
                                )
                            ):
                                raise RelayGitHubError(502, "rename tree entry unverifiable")
                            entries[item["path"]] = item
                        cache[tree] = entries
                    item = cache[tree].get(part)
                    if item is None:
                        return None
                    if pos == len(parts) - 1:
                        return item
                    if item["type"] != "tree":
                        raise Refused("rename parent is not a directory")
                    tree = item["sha"]
                return None

            original = entry(source)
            if (
                original is None
                or original["type"] != "blob"
                or original["mode"] not in ("100644", "100755")
                or original["sha"] != prior
            ):
                raise Refused("source is not the exact regular blob")
            if entry(dest) is not None:
                raise Refused("rename destination already exists")
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "rename pre-read unavailable; no write attempted"
                ) from None
            raise
        # After the first POST, any error keeps the durable outcome UNKNOWN, including
        # a later definite ref refusal: objects may have been created. Never replay.
        try:
            tree = self.client._call(
                "POST",
                f"/repos/{repo}/git/trees",
                {
                    "base_tree": base,
                    "tree": [
                        {"path": source, "mode": original["mode"], "type": "blob", "sha": None},
                        {"path": dest, "mode": original["mode"], "type": "blob", "sha": prior},
                    ],
                },
                bearer=self.bearer,
            )
            if (
                not isinstance(tree, dict)
                or not isinstance(tree.get("sha"), str)
                or not _SHA.fullmatch(tree["sha"])
            ):
                raise RelayGitHubError(502, "rename tree receipt unverifiable")
            result = self.client._call(
                "POST",
                f"/repos/{repo}/git/commits",
                {"message": message, "tree": tree["sha"], "parents": [head]},
                bearer=self.bearer,
            )
            if (
                not isinstance(result, dict)
                or not isinstance(result.get("sha"), str)
                or not _SHA.fullmatch(result["sha"])
                or not isinstance(result.get("tree"), dict)
                or result["tree"].get("sha") != tree["sha"]
                or not isinstance(result.get("parents"), list)
                or len(result["parents"]) != 1
                or not isinstance(result["parents"][0], dict)
                or result["parents"][0].get("sha") != head
            ):
                raise RelayGitHubError(502, "rename commit receipt unverifiable")
            new = result["sha"]
            receipt = self.client._call(
                "PATCH",
                f"/repos/{repo}/git/refs/heads/{quote(branch, safe='/')}",
                {"sha": new, "force": False},
                bearer=self.bearer,
            )
            if (
                not isinstance(receipt, dict)
                or receipt.get("ref") != "refs/heads/" + branch
                or not isinstance(receipt.get("object"), dict)
                or receipt["object"].get("type") != "commit"
                or receipt["object"].get("sha") != new
            ):
                raise RelayGitHubError(502, "rename ref receipt unverifiable")
        except (RelayGitHubError, ValueError):
            raise RelayGitHubError(502, "rename write outcome unverifiable") from None
        return {
            "source_path": source,
            "destination_path": dest,
            "branch": branch,
            "commit": new,
            "blob_sha": prior,
        }

    def wf_file_delete(self, repo, args):
        _only(args, ("repo", "path", "branch", "message", "prior_sha"))
        path, branch, sha = _path(args), _ref(args, "branch"), _sha(args, "prior_sha")
        if branch.startswith("refs/"):
            raise Refused("qualified branch refs are not accepted")
        if self._write_path_denied(path):
            raise Refused("workflow permission required for this path")
        message = args.get("message")
        if (
            not isinstance(message, str)
            or not message.strip()
            or len(message.encode("utf-8")) > 500
            or "\x00" in message
            or find_secret(message)
        ):
            raise Refused("invalid message")
        try:
            info = self._get(f"/repos/{repo}")
            if (
                not isinstance(info, dict)
                or not isinstance(info.get("default_branch"), str)
                or not info["default_branch"]
            ):
                raise RelayGitHubError(502, "repository pre-read unverifiable")
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "repository pre-read unavailable; no write attempted"
                ) from None
            raise
        on_default = _is_default_branch(branch, info["default_branch"])
        if on_default:
            # Branch names are case-sensitive at the provider, so only the exact default name
            # takes the grant and CAS route; any other spelling of it is refused unread.
            if branch != info["default_branch"] or not self._default_branch_path_allowed(
                repo, path
            ):
                raise Refused("default branch is not writable")
            message = _prefixed_default_message(message, encoded=True)
        try:
            target = self._get(f"/repos/{repo}/branches/{quote(branch, safe='')}")
            if (
                not isinstance(target, dict)
                or target.get("name") != branch
                or not isinstance(target.get("commit"), dict)
                or not isinstance(target["commit"].get("sha"), str)
                or not _SHA.fullmatch(target["commit"]["sha"])
            ):
                raise RelayGitHubError(502, "branch pre-read unverifiable")
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable(
                    "branch pre-read unavailable; no write attempted"
                ) from None
            raise
        if on_default and self._default_branch_blob(repo, path, branch) != sha:
            raise Refused(DEFAULT_BRANCH_SHA_MISMATCH)
        result = self.client._call(
            "DELETE",
            f"/repos/{repo}/contents/{quote(path, safe='/')}",
            {"message": message, "sha": sha, "branch": branch},
            bearer=self.bearer,
        )
        if (
            not isinstance(result, dict)
            or "content" not in result
            or result["content"] is not None
            or not isinstance(result.get("commit"), dict)
            or not isinstance(result["commit"].get("sha"), str)
            or not _SHA.fullmatch(result["commit"]["sha"])
        ):
            raise RelayGitHubError(502, "file deletion receipt unverifiable")
        return {
            "deleted": True,
            "path": path,
            "branch": branch,
            "commit": result["commit"]["sha"],
        }

    def wf_file_put(self, repo, args):
        _only(args, ("repo", "path", "branch", "message", "content_b64", "prior_sha"))
        path, branch = _path(args), _ref(args, "branch")
        if self._write_path_denied(path):
            raise Refused("workflow permission required for this path")
        message = args.get("message")
        content = args.get("content_b64")
        if not isinstance(message, str) or not 1 <= len(message) <= 500 or "\x00" in message:
            raise Refused("invalid message")
        if not isinstance(content, str) or not 0 < len(content) <= MAX_FILE_B64:
            raise Refused("invalid content")
        try:
            raw = base64.b64decode(content, validate=True)
        except (binascii.Error, ValueError):
            raise Refused("invalid content") from None
        if len(raw) > MAX_FILE_RAW:
            raise Refused("file too large")
        message_category = find_secret(message)
        if message_category:
            raise Refused(scan_refusal("args.message", message_category))
        if any(v and v in message for v in self.loaded_known):
            raise Refused(scan_refusal("args.message", "a loaded credential"))
        content_category = unreviewed_file_secret(repo, path, raw, known=self.loaded_known)
        if content_category:
            raise Refused(scan_refusal("args.content_b64", content_category))
        # Shape is checked before any upstream read. The default-branch path still
        # compares this sha with the blob it reads, or refuses a create over a file.
        if "prior_sha" in args:
            _sha(args, "prior_sha")
        payload = {"message": message, "content": content, "branch": branch}
        repo_info = _obj(self._get(f"/repos/{repo}"))
        default = repo_info.get("default_branch")
        if not isinstance(default, str) or not default:
            raise Refused("default branch is not writable")
        if _is_default_branch(branch, default):
            # Branch names are case-sensitive at the provider, so only the exact default name
            # takes the grant and CAS route; any other spelling of it is refused unread.
            if branch != default or not self._default_branch_path_allowed(repo, path):
                raise Refused("default branch is not writable")
            payload["message"] = _prefixed_default_message(message)
            # The contents read below proves the branch exists, so no branch read is made.
            prior = self._require_default_branch_cas(
                args, self._default_branch_blob(repo, path, branch)
            )
            if prior is not None:
                payload["sha"] = prior
        else:
            if "prior_sha" in args:
                payload["sha"] = _sha(args, "prior_sha")
            # The provider's own name for the branch decides, not the caller's spelling.  A name
            # it does not know (HEAD, a tag, a typo) is refused before any write.  Every
            # pre-read failure here is a retryable no-write failure, never an unknown outcome.
            try:
                target = self._get(f"/repos/{repo}/branches/{quote(branch, safe='')}")
            except RelayGitHubError as exc:
                if exc.status in (0, 408) or exc.status >= 500:
                    raise PreReadUnavailable(
                        "branch pre-read unavailable; no write attempted"
                    ) from None
                raise
            provider_name = target.get("name") if isinstance(target, dict) else None
            if not isinstance(provider_name, str) or not provider_name:
                raise PreReadUnavailable("branch pre-read unverifiable; no write attempted")
            if _is_default_branch(provider_name, default):
                raise Refused("default branch is not writable")
            if provider_name != branch:
                raise PreReadUnavailable("branch pre-read unverifiable; no write attempted")
        data = self.client._call(
            "PUT",
            f"/repos/{repo}/contents/{quote(path, safe='/')}",
            payload,
            bearer=self.bearer,
        )
        result = _obj(data)
        commit = _sub(result, "commit").get("sha")
        content_receipt = _sub(result, "content")
        if (
            not isinstance(commit, str)
            or not _SHA.fullmatch(commit)
            or content_receipt.get("path") != path
        ):
            raise RelayGitHubError(502, "file write receipt unverifiable")
        return {"path": path, "branch": branch, "commit": commit}

    def _entry_mode(self, repo, tree_sha, path, cache):
        """Mode of an existing blob at path, so an update never resets an executable bit."""
        sha = tree_sha
        parts = path.split("/")
        for i, part in enumerate(parts):
            if sha not in cache:
                cache[sha] = _obj(self._get(f"/repos/{repo}/git/trees/{sha}"))
            entries = {e.get("path"): e for e in _dicts(cache[sha].get("tree"))}
            entry = entries.get(part)
            if entry is None:
                return None
            last = i == len(parts) - 1
            if last:
                return entry.get("mode") if entry.get("type") == "blob" else None
            if entry.get("type") != "tree" or not _SHA.fullmatch(str(entry.get("sha"))):
                return None
            sha = entry["sha"]
        return None

    def _patch_executable(self, repo, branch, head, base_tree, path, raw, message, repo_info):
        """Called only after wf_file_patch's complete source/provenance scans.

        Git-data retains the mode. Fixed updateRefs beforeOid supplies the atomic
        head fence; a REST force=False ref update alone is not a CAS.
        """
        node_id = repo_info.get("node_id")
        if not isinstance(node_id, str) or not 1 <= len(node_id) <= 200:
            raise Refused("repository node identity unavailable")
        expected_blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()

        def post(suffix, body):
            return _obj(
                self.client._call("POST", f"/repos/{repo}/git/{suffix}", body, bearer=self.bearer)
            )

        # A durable object may exist after the first POST; never release for replay.
        try:
            blob = post(
                "blobs",
                {"content": base64.b64encode(raw).decode(), "encoding": "base64"},
            )
            if blob.get("sha") != expected_blob:
                raise Refused("patch blob receipt unverifiable; branch unchanged")
            tree = post(
                "trees",
                {
                    "base_tree": base_tree,
                    "tree": [
                        {
                            "path": path,
                            "mode": "100755",
                            "type": "blob",
                            "sha": expected_blob,
                        }
                    ],
                },
            )
            tree_sha = tree.get("sha")
            if not isinstance(tree_sha, str) or not _SHA.fullmatch(tree_sha):
                raise Refused("patch tree receipt unverifiable; branch unchanged")
            if self._entry_mode(repo, tree_sha, path, {}) != "100755":
                raise Refused("patch executable mode receipt unverifiable; branch unchanged")
            commit = post("commits", {"message": message, "tree": tree_sha, "parents": [head]})
            new_head = commit.get("sha")
            if (
                not isinstance(new_head, str)
                or not _SHA.fullmatch(new_head)
                or _sub(commit, "tree").get("sha") != tree_sha
                or [p.get("sha") for p in _dicts(commit.get("parents"))] != [head]
            ):
                raise Refused("patch commit receipt unverifiable; branch unchanged")
            # Verify immutable content before publishing the ref, not just its metadata.
            published = _obj(
                self._get(f"/repos/{repo}/contents/{quote(path, safe='/')}?ref={new_head}")
            )
            encoded = published.get("content")
            if not isinstance(encoded, str):
                raise WriteOutcomeUnknown("patch immutable bytes unverifiable")
            try:
                got = base64.b64decode("".join(encoded.split()), validate=True)
            except (KeyError, TypeError, ValueError, binascii.Error):
                raise Refused("patch immutable bytes unverifiable; branch unchanged") from None
            if (
                published.get("type") != "file"
                or published.get("path") != path
                or published.get("sha") != expected_blob
                or published.get("encoding") != "base64"
                or got != raw
            ):
                raise Refused("patch immutable bytes unverifiable; branch unchanged")
            query = "mutation($input:UpdateRefsInput!){updateRefs(input:$input){clientMutationId}}"
            variables = {
                "input": {
                    "repositoryId": node_id,
                    "clientMutationId": new_head,
                    "refUpdates": [
                        {
                            "name": "refs/heads/" + branch,
                            "beforeOid": head,
                            "afterOid": new_head,
                            "force": False,
                        }
                    ],
                }
            }
            receipt = self._fixed_graph(query, variables, "updateRefs")
            if receipt.get("clientMutationId") != new_head:
                raise WriteOutcomeUnknown("patch ref update receipt unverifiable")
            ref = _obj(self._get(f"/repos/{repo}/git/ref/heads/{quote(branch, safe='/')}"))
            if _sub(ref, "object").get("sha") != new_head:
                raise WriteOutcomeUnknown("patch ref receipt unverifiable")
            return {"branch": branch, "path": path, "commit": new_head}
        except (RelayGitHubError, ValueError, TypeError, KeyError, AttributeError):
            raise WriteOutcomeUnknown(
                "patch object/ref outcome unverifiable; never replay"
            ) from None

    def wf_file_patch(self, repo, args):
        """Pinned same-path patch. Existing generic matches remain a residual risk."""
        from .reviewed_preservation import apply_reviewed_patch, reviewed_base

        _only(
            args,
            ("repo", "branch", "path", "message", "expected_head_sha", "base_blob_sha", "edits"),
        )
        branch, head, blob_sha = (
            _ref(args, "branch"),
            _sha(args, "expected_head_sha"),
            _sha(args, "base_blob_sha"),
        )
        path = _path(args)
        message = args.get("message")
        if self._write_path_denied(path):
            raise Refused("patch path refused")
        if (
            not isinstance(message, str)
            or not 1 <= len(message) <= 500
            or "\x00" in message
            or find_secret(message)
            or self._provider_token_text(message)
        ):
            raise Refused("invalid patch message")
        try:
            repo_info = _obj(self._get(f"/repos/{repo}"))
            default = repo_info.get("default_branch")
            if _is_default_branch(branch, default):
                raise Refused("default branch is not writable")
            ref_path = f"/repos/{repo}/git/ref/heads/{quote(branch, safe='/')}"
            prior_ref = _obj(self._get(ref_path))
            provider_branch = _provider_ref_branch(prior_ref)
            if provider_branch is None or _is_default_branch(provider_branch, default):
                raise Refused("default branch is not writable")
            if provider_branch != branch:
                raise Refused("provider branch does not match the requested branch")
            if _sub(prior_ref, "object").get("sha") != head:
                raise Refused("branch head moved")
            base_commit = _obj(self._get(f"/repos/{repo}/git/commits/{head}"))
            tree = _sub(base_commit, "tree").get("sha")
            if (
                base_commit.get("sha") != head
                or not isinstance(tree, str)
                or not _SHA.fullmatch(tree)
            ):
                raise Refused("base commit unverifiable")
            # Contents receipt pins path AND commit; caller's blob id is only a check.
            content = _obj(self._get(f"/repos/{repo}/contents/{quote(path, safe='/')}?ref={head}"))
            if (
                content.get("type") != "file"
                or content.get("path") != path
                or content.get("sha") != blob_sha
            ):
                raise Refused("base file unverifiable")
            encoded = content.get("content")
            if content.get("encoding") != "base64" or not isinstance(encoded, str):
                # The contents API withholds content over 1 MB (encoding "none"):
                # fetch the same pinned blob through Git Data.  The path/commit pin
                # above still binds it;  the bytes are re-hashed and re-scanned below.
                blob = _obj(self._get(f"/repos/{repo}/git/blobs/{blob_sha}"))
                if (
                    blob.get("sha") != blob_sha
                    or blob.get("encoding") != "base64"
                    or not isinstance(blob.get("content"), str)
                ):
                    raise Refused("base file unverifiable")
                encoded = blob["content"]
            finding = None
            try:
                raw = base64.b64decode("".join(encoded.split()), validate=True)
                if (
                    len(raw) > MAX_FILE_RAW
                    or hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
                    != blob_sha
                ):
                    raise ValueError()
                # Only immutable, reviewed source/output fixture pairs can preserve
                # dedicated source lines. Records require owner policy approval.
                preserve = reviewed_base(repo, path, raw)
                # Scan every complete input, even an eligible reviewed fixture. A
                # finding may be retained only after exact output/origin validation.
                base_finding = (
                    find_secret(raw.decode("utf-8")) if file_content_scan_enabled() else None
                )
                if base_finding and not preserve:
                    finding = base_finding
                    raise ValueError()
                # OPS-1130: honor inline scan:allow(reason) on provider-shaped fixtures.
                # An unmarked provider match still refuses.  The loaded bearer is not waived.
                if (
                    file_content_scan_enabled() and provider_token_unallowed(raw.decode("utf-8"))
                ) or (self.bearer and self.bearer in raw.decode("utf-8")):
                    raise ValueError()
                result = apply_reviewed_patch(
                    repo, path, raw, args.get("edits"), known=[self.bearer]
                )
                result_finding = (
                    find_secret(result.decode("utf-8")) if file_content_scan_enabled() else None
                )
                if result_finding and not preserve:
                    finding = result_finding
                    raise ValueError()
                if (
                    file_content_scan_enabled() and provider_token_unallowed(result.decode("utf-8"))
                ) or (self.bearer and self.bearer in result.decode("utf-8")):
                    raise ValueError()
            except (ValueError, TypeError, KeyError, UnicodeError):
                if finding:
                    raise Refused(scan_refusal(path, finding)) from None
                raise Refused("credential-shaped or invalid patch content") from None
            mode = self._entry_mode(repo, tree, path, {})
            if mode not in ("100644", "100755"):
                raise Refused("patch supports existing regular files only")
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable("patch pre-read unavailable; no write attempted") from None
            raise
        if mode == "100755":
            return self._patch_executable(
                repo, branch, head, tree, path, result, message, repo_info
            )
        query = "mutation($input:CreateCommitOnBranchInput!){createCommitOnBranch(input:$input){commit{oid parents(first:2){nodes{oid}}}ref{name target{oid}}}}"
        variables = {
            "input": {
                "branch": {"repositoryNameWithOwner": repo, "branchName": branch},
                "expectedHeadOid": head,
                "message": {"headline": message},
                "fileChanges": {
                    "additions": [{"path": path, "contents": base64.b64encode(result).decode()}]
                },
            }
        }
        made = self._fixed_graph(query, variables, "createCommitOnBranch")
        commit = _sub(made, "commit")
        new_head = commit.get("oid")
        if (
            not isinstance(new_head, str)
            or not _SHA.fullmatch(new_head)
            or _sub(commit, "parents").get("nodes") != [{"oid": head}]
            or _sub(made, "ref").get("name") != branch
            or _sub(_sub(made, "ref"), "target").get("oid") != new_head
        ):
            raise WriteOutcomeUnknown("patch commit receipt unverifiable")
        if _sub(_obj(self._get(ref_path)), "object").get("sha") != new_head:
            raise WriteOutcomeUnknown("patch ref receipt unverifiable")
        published = _obj(
            self._get(f"/repos/{repo}/contents/{quote(path, safe='/')}?ref={new_head}")
        )
        expected_blob = hashlib.sha1(
            b"blob " + str(len(result)).encode() + b"\0" + result
        ).hexdigest()
        if (
            published.get("path") != path
            or published.get("sha") != expected_blob
            or published.get("type") != "file"
        ):
            raise WriteOutcomeUnknown("patch content receipt unverifiable")
        return {"branch": branch, "path": path, "commit": new_head}

    def wf_files_put(self, repo, args):
        """One commit changing several files on a non-default branch, via git-data."""
        _only(args, ("repo", "branch", "message", "expected_head_sha", "files"))
        branch, head = _ref(args, "branch"), _sha(args, "expected_head_sha")
        message = args.get("message")
        if not isinstance(message, str) or not 1 <= len(message) <= 500 or "\x00" in message:
            raise Refused("invalid message")
        files = args.get("files")
        if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
            raise Refused("invalid files")
        seen, plan, total = set(), [], 0
        total_raw = 0
        for index, f in enumerate(files):
            if not isinstance(f, dict) or set(f) - {"path", "content_b64", "delete"}:
                raise Refused("invalid files")
            path = _path(f)
            if path in seen or self._write_path_denied(path):
                raise Refused("duplicate or workflow path refused")
            seen.add(path)
            if f.get("delete") is True:
                if "content_b64" in f:
                    raise Refused("invalid files")
                plan.append((path, None))
                continue
            content = f.get("content_b64")
            if (
                not isinstance(content, str)
                or not content
                or len(content) > MAX_FILE_B64
                or "delete" in f
            ):
                raise Refused("invalid files")
            total += len(content)
            if total > MAX_FILES_B64:
                raise Refused("files too large")
            try:
                raw = base64.b64decode(content, validate=True)
            except (binascii.Error, ValueError):
                raise Refused("invalid content") from None
            total_raw += len(raw)
            if len(raw) > MAX_FILE_RAW or total_raw > MAX_FILES_RAW:
                raise Refused("files too large")
            category = unreviewed_file_secret(repo, path, raw, known=self.loaded_known)
            if category:
                raise Refused(scan_refusal(f"args.files[{index}].content_b64", category))
            plan.append((path, content))
        message_category = find_secret(message)
        if message_category:
            raise Refused(scan_refusal("args.message", message_category))
        if any(v and v in message for v in self.loaded_known):
            raise Refused(scan_refusal("args.message", "a loaded credential"))
        default = _obj(self._get(f"/repos/{repo}")).get("default_branch")
        if _is_default_branch(branch, default):
            raise Refused("default branch is not writable")
        ref = _obj(self._get(f"/repos/{repo}/git/ref/heads/{quote(branch, safe='/')}"))
        provider_branch = _provider_ref_branch(ref)
        if provider_branch is None or _is_default_branch(provider_branch, default):
            raise Refused("default branch is not writable")
        if provider_branch != branch:
            raise Refused("provider branch does not match the requested branch")
        if _sub(ref, "object").get("sha") != head:
            raise Refused("branch head moved")
        base_tree = _sub(_obj(self._get(f"/repos/{repo}/git/commits/{head}")), "tree").get("sha")
        if not isinstance(base_tree, str) or not _SHA.fullmatch(base_tree):
            raise RelayGitHubError(502, "unexpected upstream shape")
        cache, entries = {}, []
        for path, content in plan:
            if content is None:
                entries.append({"path": path, "mode": "100644", "type": "blob", "sha": None})
                continue
            blob = _obj(
                self.client._call(
                    "POST",
                    f"/repos/{repo}/git/blobs",
                    {"content": content, "encoding": "base64"},
                    bearer=self.bearer,
                )
            )
            blob_sha = blob.get("sha")
            if not isinstance(blob_sha, str) or not _SHA.fullmatch(blob_sha):
                raise RelayGitHubError(502, "unexpected upstream shape")
            existing = self._entry_mode(repo, base_tree, path, cache)
            if existing not in (None, "100644", "100755"):
                # A symlink or submodule is never silently replaced by file content.
                raise Refused("existing entry is not a regular file")
            mode = existing or "100644"
            entries.append({"path": path, "mode": mode, "type": "blob", "sha": blob_sha})
        tree = _obj(
            self.client._call(
                "POST",
                f"/repos/{repo}/git/trees",
                {"base_tree": base_tree, "tree": entries},
                bearer=self.bearer,
            )
        )
        tree_sha = tree.get("sha")
        if not isinstance(tree_sha, str) or not _SHA.fullmatch(tree_sha):
            raise RelayGitHubError(502, "unexpected upstream shape")
        commit = _obj(
            self.client._call(
                "POST",
                f"/repos/{repo}/git/commits",
                {"message": message, "tree": tree_sha, "parents": [head]},
                bearer=self.bearer,
            )
        )
        new_sha = commit.get("sha")
        if not isinstance(new_sha, str) or not _SHA.fullmatch(new_sha):
            raise RelayGitHubError(502, "unexpected upstream shape")
        # Fast-forward only: a branch that moved since the read is refused upstream.
        self.client._call(
            "PATCH",
            f"/repos/{repo}/git/refs/heads/{quote(branch, safe='/')}",
            {"sha": new_sha, "force": False},
            bearer=self.bearer,
        )
        return {"branch": branch, "commit": new_sha, "files": len(plan)}

    def _pr_text_field(self, args, key, limit, allow_blank=False):
        value = args.get(key)
        if not isinstance(value, str) or not allow_blank and not value.strip() or "\x00" in value:
            raise Refused(f"invalid PR {key}")
        try:
            size = len(value.encode("utf-8"))
        except UnicodeEncodeError:
            raise Refused(f"invalid PR {key}") from None
        if size > limit or find_secret(value) or self._provider_token_text(value):
            raise Refused(f"invalid PR {key}")
        return value

    def _pr_expected_head(self, repo, number, head):
        """Pre-read pin for a PR write: the PR's CURRENT head must equal the head the
        caller verified. NOT an atomic compare-and-swap: a head move between this
        read and the following write is caught only by the receipt comparison in
        the caller. Documented, never claimed atomic."""
        try:
            pr = self._get(f"/repos/{repo}/pulls/{number}")
        except RelayGitHubError as exc:
            if exc.status in (0, 408) or exc.status >= 500:
                raise PreReadUnavailable("PR pre-read unavailable; no write attempted") from None
            raise
        if (
            not isinstance(pr, dict)
            or type(pr.get("number")) is not int
            or pr["number"] != number
            or not isinstance(pr.get("head"), dict)
            or not isinstance(pr.get("base"), dict)
            or not isinstance(pr["base"].get("ref"), str)
            or pr.get("state") not in ("open", "closed")
        ):
            raise RelayGitHubError(502, "PR pre-read unverifiable")
        if pr["head"].get("sha") != head:
            raise Refused("PR head not matched")
        return pr

    def wf_pr_create(self, repo, args):
        # Tombstone for stale/direct handles. Never mint an App or send a PR POST.
        # The legacy head-pin contract is not silently mapped to open_pr.
        raise Refused("PR creation requires owner-only open_pr")

    def wf_pr_edit(self, repo, args):
        # Edit title/body of an OPEN same-repo PR. expected_head_sha pins the head
        # and expected_base_ref pins the base at pre-read time (non-atomic, caught
        # later only by the receipt); a fork or deleted head repo is refused.
        _only(args, ("repo", "number", "title", "body", "expected_head_sha", "expected_base_ref"))
        number, head = _int(args, "number"), _sha(args, "expected_head_sha")
        expected_base = _ref(args, "expected_base_ref")
        if "title" not in args and "body" not in args:
            raise Refused("nothing to edit")
        payload = {}
        if "title" in args:
            payload["title"] = self._pr_text_field(args, "title", 256)
        if "body" in args:
            payload["body"] = self._pr_text_field(args, "body", 65536)
        pr = self._pr_expected_head(repo, number, head)
        head_repo = pr["head"].get("repo")
        if pr["state"] != "open":
            raise Refused("PR not open")
        if pr["base"]["ref"] != expected_base:
            raise Refused("PR base not matched")
        if not isinstance(head_repo, dict) or head_repo.get("full_name") != repo:
            raise Refused("PR head repo not matched")
        result = self.client._call(
            "PATCH", f"/repos/{repo}/pulls/{number}", payload, bearer=self.bearer
        )
        if (
            not isinstance(result, dict)
            or type(result.get("number")) is not int
            or result["number"] != number
            or result.get("state") != "open"
            or not isinstance(result.get("head"), dict)
            or result["head"].get("sha") != head
            or not isinstance(result["head"].get("repo"), dict)
            or result["head"]["repo"].get("full_name") != repo
            or not isinstance(result.get("base"), dict)
            or result["base"].get("ref") != expected_base
            or "title" in payload
            and result.get("title") != payload["title"]
            or "body" in payload
            and result.get("body") != payload["body"]
        ):
            raise RelayGitHubError(502, "PR edit receipt unconfirmed; write may have occurred")
        # A verified receipt confirms only the provider-visible effect at response time: it cannot prevent a later foreign overwrite or close, and it supplies no authority for the action by itself.
        return {
            "pull": {
                "number": number,
                "state": "open",
                "head_sha": head,
                "base_ref": expected_base,
                "head_repo": repo,
                "title": result.get("title"),
                "body": result.get("body"),
            }
        }

    def wf_pr_close(self, repo, args):
        """Close only. Branch deletion is a separately authorized follow-up, never implicit."""
        _only(args, ("repo", "number", "expected_head_sha", "expected_base_ref"))
        number, head = _int(args, "number"), _sha(args, "expected_head_sha")
        expected_base = _ref(args, "expected_base_ref")
        pr = self._pr_expected_head(repo, number, head)
        if pr.get("state") != "open":
            raise Refused("PR not open")
        if pr["base"]["ref"] != expected_base:
            raise Refused("PR base not matched")
        result = self.client._call(
            "PATCH", f"/repos/{repo}/pulls/{number}", {"state": "closed"}, bearer=self.bearer
        )
        if (
            not isinstance(result, dict)
            or type(result.get("number")) is not int
            or result["number"] != number
            or result.get("state") != "closed"
            or not isinstance(result.get("head"), dict)
            or result["head"].get("sha") != head
            or not isinstance(result.get("base"), dict)
            or result["base"].get("ref") != expected_base
        ):
            raise RelayGitHubError(502, "PR close receipt unconfirmed; write may have occurred")
        # A verified receipt confirms only the provider-visible effect at response time: it cannot prevent a later foreign overwrite or close, and it supplies no authority for the action by itself.
        return {
            "pull": {
                "number": number,
                "state": "closed",
                "head_sha": head,
                "base_ref": expected_base,
            }
        }

    def _has_unresolved_threads(self, repo, number):
        """Whether any review thread on the pull request is still open (up to 500 threads)."""
        owner, name = repo.split("/")
        query = "query($owner:String!, $name:String!, $number:Int!, $cursor:String) { repository(owner:$owner,name:$name) { pullRequest(number:$number) { reviewThreads(first:100, after:$cursor) { pageInfo { hasNextPage endCursor } nodes { isResolved } } } } }"
        cursor = None
        for _ in range(5):
            try:
                result = self._fixed_graph(
                    query,
                    {"owner": owner, "name": name, "number": number, "cursor": cursor},
                    "repository",
                    write=False,
                )
                threads = _sub(_sub(result, "pullRequest"), "reviewThreads")
            except (RelayGitHubError, Refused):
                return False
            nodes = threads.get("nodes")
            if not isinstance(nodes, list):
                return False
            if any(isinstance(n, dict) and n.get("isResolved") is False for n in nodes):
                return True
            info = threads.get("pageInfo")
            if not isinstance(info, dict) or info.get("hasNextPage") is not True:
                return False
            cursor = info.get("endCursor")
            if not isinstance(cursor, str) or not re.fullmatch(r"[A-Za-z0-9_/=+-]{1,256}", cursor):
                return False
        return False

    def wf_merge_guarded(self, repo, args):
        _only(
            args,
            ("repo", "number", "method", "expected_head_sha", "commit_title", "commit_message"),
        )
        number, sha = _int(args, "number"), _sha(args, "expected_head_sha")
        method = _enum(args, "method", ("squash", "merge", "rebase"))
        payload = {"merge_method": method, "sha": sha}
        if "commit_title" in args:
            payload["commit_title"] = self._pr_text_field(args, "commit_title", 256)
        if "commit_message" in args:
            # empty-vs-missing preserved: an explicitly empty message stays empty
            payload["commit_message"] = self._pr_text_field(
                args, "commit_message", 65536, allow_blank=True
            )
        bearer = self._bearer_for_pr(repo, number, "wf_merge_guarded")
        try:
            data = self.client._call(
                "PUT",
                f"/repos/{repo}/pulls/{number}/merge",
                payload,
                bearer=bearer,
            )
        except RelayGitHubError as exc:
            if exc.status == 405 and self._has_unresolved_threads(repo, number):
                raise Refused(MERGE_REFUSED_THREADS) from None
            raise
        if (
            not isinstance(data, dict)
            or data.get("merged") is not True
            or not isinstance(data.get("sha"), str)
            or not _SHA.fullmatch(data["sha"])
        ):
            raise RelayGitHubError(502, "merge receipt unconfirmed; write may have occurred")
        return {"merged": True, "sha": data["sha"]}
