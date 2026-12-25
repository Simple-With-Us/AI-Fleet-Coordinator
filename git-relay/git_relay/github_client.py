"""Thin GitHub REST client for the PR relay.

Holds the scoped token; seats never see it.  Responses are bounded (1 MiB, or
8 MiB for paged and first-page compare GETs;  32 KiB error previews) and every call carries a timeout.  Errors surface as
RelayGitHubError with the HTTP status so the server can classify them without
leaking response bodies upstream.
"""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qsl, quote

from .secret_scan import mask_credential

MAX_BODY = 1024 * 1024
# A paged GET (``per_page`` in its query) and comparison page one are bounded by their response
# shape, not by MAX_BODY.  GitHub's raw
# rows are far larger than the slim rows the relay returns:  50 pull requests are 1.0 to 1.3 MB raw,
# so the 1 MiB bound refused ordinary pages (BotFleet page 11 at per_page 50) as unreadable.  Fifty
# rows of GitHub's largest objects (65,536-character bodies) stay well under this.
MAX_PAGE_BODY = 8 * 1024 * 1024
# Complete immutable tree proofs may exceed1MiB; never widen ordinary reads or compares.
MAX_RECURSIVE_TREE_BODY = 2 * 1024 * 1024
# Git Data blob reads back wf_file_patch base provenance for files the contents API
# will not serve (over 1 MB):  bounded separately, like recursive trees, never widening
# ordinary reads.  Covers a 2 MiB raw file (workflow_verbs.MAX_FILE_RAW, pinned by a
# test) base64-encoded plus its JSON envelope.
MAX_BLOB_BODY = 4 * 1024 * 1024
MAX_ERROR_PREVIEW = 512
TIMEOUT_SECONDS = 30
# open_pr's read-back runs after the create already answered, inside the same caller wait.
# It gets a short timeout of its own and a total budget (attempts, waits and all), so the
# two calls together stay well inside the callers' own timeouts.
READBACK_TIMEOUT_SECONDS = 3
THREAD_LOOKUP_BUDGET_SECONDS = 25  # one deadline for a whole comment-to-thread lookup
REVIEW_THREAD_PAGES = 10  # review-thread pages (100 each) one comment lookup may walk
READBACK_BUDGET_SECONDS = 8
READBACK_ATTEMPTS = 3
READBACK_BACKOFF_SECONDS = (0.5, 1.0)
# A further attempt is made only when at least this much of the budget would be left for it.
READBACK_MIN_ATTEMPT_SECONDS = 1
# The whole open_pr call (create and read-back) must finish inside the MCP wrapper's own wait,
# mcp_server.TIMEOUT_SECONDS (30), or that caller reports an unknown outcome while the relay is
# still working.  Kept as a documented constant, not an import, so the two modules stay
# independent;  a test pins the two equal.  The read-back budget starts when open_pr begins:
# min(READBACK_BUDGET_SECONDS, CALLER_BUDGET_SECONDS - time already spent - the margin).
CALLER_BUDGET_SECONDS = 30
# Held back for the one socket operation that can outlast the deadline (at most
# READBACK_TIMEOUT_SECONDS, since the body is read with read1) plus the relay's own handling.
# Not covered:  the response headers arrive inside urllib's opener, before any deadline check, so
# a peer that trickles its headers can still run one attempt past the deadline.
READBACK_MARGIN_SECONDS = 4
# The read-back reads its body in pieces of at most this size, one raw receive per piece, and
# checks its deadline after each.
READBACK_READ_CHUNK = 16384
MAX_DISPATCH_INPUTS = 32
MAX_DISPATCH_INPUT_VALUE = 1024
# The paired-path branch rule.  A 40-hex commit SHA matches the character
# class, and GitHub answers 422 with no run, so it is never a branch here.
_INTENT_BRANCH_REF = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}")
_COMMIT_SHA_REF = re.compile(r"[0-9a-f]{40}")


def intent_branch_ref(ref: object) -> bool:
    """Local branch shape for an intent dispatch.

    A tag whose name passes this shape is not distinguishable here.  Only
    the expected_head_sha pre-read looks the name up under git/ref/heads.
    """
    return (
        isinstance(ref, str)
        and _INTENT_BRANCH_REF.fullmatch(ref) is not None
        and ".." not in ref
        and _COMMIT_SHA_REF.fullmatch(ref) is None
    )


# Never retain arbitrary upstream text.  Request IDs are GitHub's bounded
# hexadecimal correlation IDs; permission metadata is parsed, not copied.
_DIAGNOSTIC_PERMISSIONS = frozenset(
    {
        "actions",
        "administration",
        "checks",
        "contents",
        "issues",
        "metadata",
        "pull_requests",
        "statuses",
        "workflows",
    }
)
_ERROR_CATEGORIES = {
    "Resource not accessible by integration": "resource_not_accessible",
    "Resource not accessible by personal access token": "resource_not_accessible",
    "API rate limit exceeded": "rate_limit",
    "Bad credentials": "bad_credentials",
    "Not Found": "not_found",
    # The workflow-run approve endpoint's own 403 family (Actions service):
    # the run is not in a state this call can approve, or this actor may not
    # approve it (GitHub refuses an App's approval of a run it triggered).
    # Before this mapping these bodies classified as "unknown", so a caller
    # could not tell an unapprovable run from an unrecognized failure.
    "This workflow run is not waiting for approval": "run_not_approvable",
    "This workflow run cannot be approved and run through the API": "run_not_approvable",
    "This workflow run cannot be approved or run": "run_not_approvable",
    # The merge endpoint's own 405 family (AFC-986):  GitHub answers a blocked
    # merge with one of these fixed messages and no machine code, so without a
    # mapping the caller sees a bare 405 and cannot tell a stale base from a
    # stale head from a plain not-mergeable state, which is the guessing the
    # AFC-986 seat went through on PR #2601.
    "Pull Request is not mergeable": "pr_not_mergeable",
    "Base branch was modified. Review and try the merge again.": "base_branch_modified",
    "Head branch was modified. Review and try the merge again.": "head_branch_modified",
}


def safe_error_diagnostics(headers=None, message=None):
    """Capture only bounded, validated metadata and fixed categories.

    Unknown/hostile bodies cannot become a diagnostic string.  This does not
    change retry classification, request permissions, or request behavior.
    """
    category = "unknown"
    if isinstance(message, str) and len(message) <= MAX_ERROR_PREVIEW:
        category = _ERROR_CATEGORIES.get(message, "unknown")
        if re.fullmatch(
            r"API rate limit exceeded for (?:user|installation) ID [0-9]{1,20}\.", message
        ):
            category = "rate_limit"
    result = {"category": category}
    request_id = headers.get("X-GitHub-Request-Id") if headers is not None else None
    if isinstance(request_id, str) and re.fullmatch(
        r"[0-9A-Fa-f]{4,8}(?::[0-9A-Fa-f]{4,8}){3}", request_id
    ):
        result["request_id"] = request_id
    raw = headers.get("X-Accepted-GitHub-Permissions") if headers is not None else None
    if isinstance(raw, str) and 0 < len(raw) <= 512 and all(32 <= ord(char) < 127 for char in raw):
        groups = raw.split(";")
        sets = []
        # Reject the whole header on an anomaly.  Partial alternatives could
        # misrepresent upstream requirements; unknown metadata is safer.
        if len(groups) <= 4:
            for group in groups:
                permissions = {}
                for item in group.split(","):
                    pair = item.strip().split("=")
                    if (
                        len(pair) != 2
                        or pair[0] not in _DIAGNOSTIC_PERMISSIONS
                        or pair[1] not in ("read", "write")
                        or pair[0] in permissions
                    ):
                        break
                    permissions[pair[0]] = pair[1]
                else:
                    if permissions:
                        sets.append(permissions)
                        continue
                break
            else:
                if len(sets) == 1:
                    result["accepted_permissions"] = sets[0]
                elif sets:
                    result["accepted_permission_sets"] = sets
    return result


MAX_DOWNLOAD_CHUNK = 256 * 1024
MAX_DOWNLOAD_OFFSET = 512 * 1024 * 1024
# A 200 means the storage host ignored Range; skipping to the offset would drain the stream.
MAX_200_SKIP = 1024 * 1024
# Signed download origins GitHub redirects to.  Matched on whole labels, https only.
_SIGNED_HOST_SUFFIXES = (
    ".githubusercontent.com",
    ".blob.core.windows.net",
)


def _signed_download_url(location) -> str:
    """Validate a redirect target before any bytes are fetched from it."""
    from urllib.parse import urlsplit

    if not isinstance(location, str) or not 8 <= len(location) <= 4096:
        raise RelayGitHubError(0, "download redirect missing")
    if any(ord(c) < 33 or ord(c) == 127 for c in location):
        raise RelayGitHubError(0, "download redirect invalid")
    try:
        parts = urlsplit(location)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise RelayGitHubError(0, "download redirect invalid") from None
    if (
        parts.scheme != "https"
        or not host
        or parts.username is not None
        or parts.password is not None
        or port not in (None, 443)
        or not host.endswith(_SIGNED_HOST_SUFFIXES)
        or parts.fragment
    ):
        raise RelayGitHubError(0, "download redirect origin refused")
    return location


_MOVED_STATUSES = frozenset({301, 302, 307, 308})
_MOVED_PATH = re.compile(r"/repositories/([1-9][0-9]{0,15})(?:/[A-Za-z0-9_.~%/-]*)?(?:\?[^#\s]*)?")


def moved_repository_id(base: str, status, headers) -> int | None:
    """The repository id a GitHub redirect for a renamed or transferred repo names, else None.

    GitHub answers a repository's old owner/name with a 301 (reads) or 307 (writes) whose Location
    is ``<api base>/repositories/<id>/<rest of the path>``.  Only that exact form, on the same API
    base, counts;  any other redirect stays an ordinary refusal.
    """
    if status not in _MOVED_STATUSES or headers is None:
        return None
    location = headers.get("Location")
    prefix = base.rstrip("/")
    if not isinstance(location, str) or len(location) > 2048 or not location.startswith(prefix):
        return None
    match = _MOVED_PATH.fullmatch(location[len(prefix) :])
    if not match:
        return None
    value = int(match.group(1))
    return value if 0 < value <= 2**53 - 1 else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx must never be followed:  redirects can carry the bearer to another origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class RelayGitHubError(Exception):
    """A GitHub call failed; carries the status code, never the token.

    code preserves a machine-readable upstream error code (a REST ``code`` or a
    GraphQL error ``type``) so the server can classify definite auth failures
    such as ``invalid_grant`` without parsing prose.  retry_after carries the
    integer Retry-After seconds a 429/403 response asked for, when present.
    """

    def __init__(
        self,
        status: int,
        message: str,
        code: str | None = None,
        retry_after=None,
        credential_preview: str | None = None,
        diagnostics: dict | None = None,
        moved_repository_id: int | None = None,
        readback_status: int | None = None,
        unconfirmed_number: int | None = None,
    ):
        super().__init__(f"github {status}: {message}")
        self.status = status
        # Set only by open_pr's read-back:  what the read-back GET itself answered (0 for a
        # transport failure, the HTTP status otherwise, 200 for a mismatch), and the number
        # the create named but the read-back did not confirm.  Numbers, never upstream text.
        self.readback_status = (
            readback_status
            if type(readback_status) is int and 0 <= readback_status <= 599
            else None
        )
        self.unconfirmed_number = (
            unconfirmed_number
            if type(unconfirmed_number) is int and 0 < unconfirmed_number <= 2**53 - 1
            else None
        )
        self.message = message
        self.code = code
        # Set only with code "repository_moved":  the numeric id GitHub's redirect named
        # (Location /repositories/<id>/...).  A number, never upstream text.
        self.moved_repository_id = (
            moved_repository_id
            if type(moved_repository_id) is int and 0 < moved_repository_id <= 2**53 - 1
            else None
        )
        self.retry_after = retry_after
        # First-eight/last-four of the bearer GitHub refused, when the failure
        # is about the credential itself;  identifies the dead key without
        # exposing it.
        self.credential_preview = credential_preview
        # Revalidate at the public exception boundary, including stub clients.
        source = diagnostics if isinstance(diagnostics, dict) else {}
        hdrs = {"X-GitHub-Request-Id": source.get("request_id")}
        perms = source.get("accepted_permissions")
        alternatives = source.get("accepted_permission_sets")
        groups = [perms] if perms is not None and alternatives is None else alternatives
        if isinstance(groups, list) and 1 <= len(groups) <= 4:
            if all(
                isinstance(group, dict)
                and 1 <= len(group) <= len(_DIAGNOSTIC_PERMISSIONS)
                and all(isinstance(k, str) and isinstance(v, str) for k, v in group.items())
                for group in groups
            ):
                hdrs["X-Accepted-GitHub-Permissions"] = ";".join(
                    ",".join(k + "=" + v for k, v in group.items()) for group in groups
                )
        self.diagnostics = safe_error_diagnostics(hdrs)
        if isinstance(source.get("category"), str) and source["category"] in set(
            _ERROR_CATEGORIES.values()
        ) | {"unknown"}:
            self.diagnostics["category"] = source["category"]


class RangeNotSatisfiable(RelayGitHubError):
    """The download host answered 416:  the range starts at or past the end of what it serves.

    total is the size the host states in `Content-Range: bytes */N`, or None when it states none."""

    def __init__(self, content_range=None):
        super().__init__(416, "download refused")
        # Bounded so a malformed header is no size, never an int() conversion error.
        match = re.fullmatch(r"bytes \*/(\d{1,18})", content_range or "")
        self.total = int(match.group(1)) if match else None


def _retry_after_seconds(headers) -> int | None:
    raw = headers.get("Retry-After") if headers is not None else None
    # int() accepts "+5" and unicode digits isdigit() would pass;  accept only
    # a plain ASCII decimal so a malformed header can never crash the handler.
    if raw and all("0" <= ch <= "9" for ch in raw):
        try:
            value = int(raw)
        except ValueError:
            return None
        return value if value >= 0 else None
    return None


# GitHub compare pages commits but includes changed files only on page one.  That page gets the
# existing page budget; later pages keep the ordinary bound.
_COMPARE_PREFIX = re.compile(r"/repos/[^/?#]+/[^/?#]+/compare/")
_COMPARE_REFS = re.compile(r"[^/?#]+\.\.\.[^/?#]+")
_RECURSIVE_TREE_ROUTE = re.compile(r"/repos/[^/?#]+/[^/?#]+/git/trees/[0-9a-f]{40}")
_BLOB_ROUTE = re.compile(r"/repos/[^/?#]+/[^/?#]+/git/blobs/[0-9a-f]{40}")


def response_limit(method: str, path: str, *, compare_read: bool = False) -> int:
    """4MiB blobs, 2MiB exact recursive trees, 8MiB paged/first-compare GETs, else1MiB.

    Paged means ``per_page`` is a key of the query after the first ``?``.  A file name that
    contains ``per_page=`` sits in the path (``?`` is quoted there), so it never widens a read.
    GitHub returns changed files only on comparison page one (up to 300), even when commits
    are paged.  Allow that bounded provider response through the existing page budget; later
    compare pages and malformed or expanded queries retain the ordinary bound.
    Mutation preflight also keeps the ordinary bound. It can switch to a tree
    proof when a compare is too large to inspect safely.
    """
    if method == "GET":
        route, _, query = path.partition("?")
        if not query and _BLOB_ROUTE.fullmatch(route):
            return MAX_BLOB_BODY
        if query == "recursive=1" and _RECURSIVE_TREE_ROUTE.fullmatch(route):
            return MAX_RECURSIVE_TREE_BODY
        compare = _COMPARE_PREFIX.match(route)
        if compare:
            if not compare_read or not _COMPARE_REFS.fullmatch(route, compare.end()):
                return MAX_BODY
            if not query:
                # wf_compare uses GitHub's default first comparison page.
                return MAX_PAGE_BODY
            try:
                pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True)
            except ValueError:
                pairs = []
            options = dict(pairs)
            per_page = options.get("per_page")
            if (
                pairs
                and len({key for key, _ in pairs}) == len(pairs)
                and all(key in {"per_page", "page"} for key, _ in pairs)
                and options.get("page", "1") == "1"
                and (
                    per_page is None
                    or re.fullmatch(r"[1-9][0-9]?", per_page) is not None
                    and int(per_page) <= 50
                )
            ):
                return MAX_PAGE_BODY
        elif any(key == "per_page" for key, _ in parse_qsl(query, keep_blank_values=True)):
            return MAX_PAGE_BODY
    return MAX_BODY


class DispatchPreReadUnavailable(Exception):
    """Dispatch source read failed before any write was attempted."""


MAX_RESPONSE_DEPTH = 128
MAX_RESPONSE_NODES = 100_000


def _reject_surrogates(node, *, max_nodes=MAX_RESPONSE_NODES):
    """Validate decoded bodies with runtime-independent work/depth limits.

    Parser recursion behavior differs across Python versions. Keep outcome status
    unknown after an upstream write if any decoded body exceeds these bounds.
    Iterator frames keep auxiliary memory proportional to depth, not array width.
    """
    stack = [(iter((node,)), 0)]
    nodes = 0
    while stack:
        items, depth = stack[-1]
        try:
            item = next(items)
        except StopIteration:
            stack.pop()
            continue
        nodes += 1
        if nodes > max_nodes or depth > MAX_RESPONSE_DEPTH:
            raise RelayGitHubError(
                0, "github response exceeded structure bound", code="response_too_large"
            )
        if isinstance(item, str):
            if not item.isascii():
                try:
                    item.encode("utf-8")
                except UnicodeEncodeError as exc:
                    raise RelayGitHubError(
                        0,
                        "github response carried invalid unicode",
                        code="response_invalid_unicode",
                    ) from exc
        elif isinstance(item, list):
            stack.append((iter(item), depth + 1))
        elif isinstance(item, dict):
            stack.append((iter(item.keys()), depth + 1))
            stack.append((iter(item.values()), depth + 1))


def _redirected(exc: RelayGitHubError) -> bool:
    """A 3xx or a recognized repository move.  The redirect was not followed."""
    return exc.code == "repository_moved" or 300 <= exc.status < 400


def _safe_error_code(code) -> bool:
    return isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_]{1,64}", code) is not None


def _create_repo_receipt(repo: str, body, result: str) -> dict:
    """A small receipt.  Upstream prose, description and tokens stay out."""
    if not isinstance(body, dict):
        raise RelayGitHubError(502, "create receipt did not match", code="receipt_mismatch")
    full_name = body.get("full_name")
    if not isinstance(full_name, str) or full_name.casefold() != repo.casefold():
        if result == "created":
            raise RelayGitHubError(502, "create receipt did not match", code="receipt_mismatch")
        raise RelayGitHubError(400, "github refused the request")
    receipt = {"repo": repo, "result": result}
    private = body.get("private")
    if type(private) is bool:
        receipt["visibility"] = "private" if private else "public"
    elif result == "created":
        raise RelayGitHubError(502, "create receipt did not match", code="receipt_mismatch")
    repo_id = body.get("id")
    if type(repo_id) is int and 0 < repo_id <= 2**53 - 1:
        receipt["id"] = repo_id
    elif result == "created":
        raise RelayGitHubError(502, "create receipt did not match", code="receipt_mismatch")
    html_url = body.get("html_url")
    expected = f"https://github.com/{repo}"
    if isinstance(html_url, str) and html_url.casefold() == expected.casefold():
        receipt["url"] = expected
    return receipt


class GitHubClient:
    def __init__(self, token: str, base_url: str = "https://api.github.com", opener=None):
        if not token:
            raise ValueError("GitHubClient requires a token")
        self._token = token
        self._base = base_url.rstrip("/")
        self._opener = opener or urllib.request.build_opener(_NoRedirect()).open
        # Injectable so a test can run open_pr's read-back retries without waiting.
        self._sleep = time.sleep
        self._clock = time.monotonic

    def _call(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        bearer=None,
        expected_status=None,
        allow_empty_object=False,
        timeout=None,
        deadline=None,
        *,
        compare_read: bool = False,
    ) -> dict:
        """deadline is an absolute self._clock() time for the whole answer.

        urllib's timeout bounds each socket operation, not the call, so a peer that trickles
        bytes keeps one read alive.  With a deadline the body is read in pieces and the
        deadline is checked between them;  expiry is a transport failure (status 0).
        """
        if bearer is not None and not bearer:
            # Fail closed:  an empty task credential must never fall back to the
            # owner token and run a privileged write under the wrong identity.
            raise ValueError("empty task credential; refusing to use the owner token")
        url = f"{self._base}{path}"
        limit = response_limit(method, path, compare_read=compare_read)
        req = urllib.request.Request(
            url,
            method=method,
            data=None
            if payload is None
            else payload
            if isinstance(payload, bytes)
            else json.dumps(payload).encode(),
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {bearer or self._token}",
                "Content-Type": "application/octet-stream"
                if isinstance(payload, bytes)
                else "application/json",
                "User-Agent": "swu-git-relay",
            },
        )
        try:
            with self._opener(req, timeout=TIMEOUT_SECONDS if timeout is None else timeout) as resp:
                if deadline is None:
                    raw = resp.read(limit + 1)
                else:
                    raw = self._read_until(resp, limit + 1, deadline)
                completion_body_ok = not raw
                if allow_empty_object and expected_status in (201, 202):
                    try:
                        completion_body_ok = not raw or json.loads(raw) == {}
                    except (ValueError, RecursionError):
                        completion_body_ok = False
                if expected_status is not None and (
                    resp.status != expected_status or not completion_body_ok
                ):
                    raise RelayGitHubError(502, "unexpected upstream completion status or body")
        except urllib.error.HTTPError as exc:
            moved = moved_repository_id(self._base, exc.code, exc.headers)
            if moved is not None:
                # A renamed or transferred repository:  GitHub answers its old slug with a
                # redirect to /repositories/<id>.  The redirect is never followed (it could carry
                # the bearer elsewhere) and nothing ran upstream;  the caller learns the repo moved
                # instead of seeing an outage (OPS-1036).
                raise RelayGitHubError(
                    exc.code,
                    "repository moved",
                    code="repository_moved",
                    moved_repository_id=moved,
                ) from exc
            preview = exc.read(MAX_ERROR_PREVIEW).decode("utf-8", "replace")
            code = None
            try:
                body = json.loads(preview)
            except json.JSONDecodeError:
                body = None
            if isinstance(body, dict):
                message = body.get("message") or preview
                if isinstance(body.get("code"), str):
                    code = body["code"]
                else:
                    errs = body.get("errors")
                    if isinstance(errs, list) and errs and isinstance(errs[0], dict):
                        first = errs[0].get("code") or errs[0].get("type")
                        if isinstance(first, str):
                            code = first
            else:
                message = preview
            raise RelayGitHubError(
                exc.code,
                message[:MAX_ERROR_PREVIEW],
                code=code,
                retry_after=_retry_after_seconds(exc.headers),
                diagnostics=safe_error_diagnostics(exc.headers, message),
                credential_preview=(
                    mask_credential(bearer) if bearer and exc.code in (401, 403) else None
                ),
            ) from exc
        except urllib.error.URLError as exc:
            raise RelayGitHubError(0, f"connection failed: {exc.reason}") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise RelayGitHubError(0, f"connection failed: {exc}") from exc
        if len(raw) > limit:
            raise RelayGitHubError(
                0,
                f"github response exceeded {limit // (1024 * 1024)} MiB bound",
                code="response_too_large",
            )
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except RecursionError as exc:
            raise RelayGitHubError(
                0, "github response exceeded structure bound", code="response_too_large"
            ) from exc
        except ValueError as exc:
            # Every failure of the decode itself must be RelayGitHubError, not
            # a raw ValueError:  Relay.handle reads ValueError as a local
            # refusal and releases the outcome key, allowing a duplicate write
            # after the upstream call landed.  That covers JSONDecodeError,
            # UnicodeDecodeError, the int-conversion digit limit (a valid
            # long numeric token) - without
            # loosening Python's safety limits.  A 200 with a body the relay
            # cannot read means the write may have landed:  outcome UNKNOWN.
            raise RelayGitHubError(0, "github response was not valid JSON") from exc
        # Immutable recursive trees already have a dedicated finite byte budget.
        # Count keys and values within that budget without imposing the smaller
        # generic node cap on otherwise supported tree proofs. No write or other
        # GET route receives this allowance; depth and Unicode checks are unchanged.
        route, _, query = path.partition("?")
        recursive_tree = (
            method == "GET" and query == "recursive=1" and _RECURSIVE_TREE_ROUTE.fullmatch(route)
        )
        _reject_surrogates(
            data, max_nodes=MAX_RECURSIVE_TREE_BODY if recursive_tree else MAX_RESPONSE_NODES
        )
        return data

    def _read_until(self, resp, size: int, deadline) -> bytes:
        """Read up to size bytes in pieces, giving up once the clock passes the deadline.

        A real http.client response blocks inside read(n) until n bytes or EOF, and each raw
        receive restarts the socket timeout, so read(n) could outlive the deadline.  read1(n)
        returns after one raw receive, so the deadline is checked after every socket operation;
        a response without read1 (a test double) falls back to read.
        """
        pieces = []
        total = 0
        step = getattr(resp, "read1", None) or resp.read
        while total < size:
            if self._clock() >= deadline:
                raise RelayGitHubError(0, "connection failed: read deadline exceeded")
            piece = step(min(READBACK_READ_CHUNK, size - total))
            if not piece:
                break
            pieces.append(piece)
            total += len(piece)
        return b"".join(pieces)

    def upload_release_asset(self, repo, release_id, name, content, bearer, max_bytes=32768):
        """Fixed GitHub upload host, own bearer, no redirects or arbitrary URL."""
        from urllib.parse import quote

        self._check_repo(repo)
        if (
            not bearer
            or isinstance(release_id, bool)
            or not isinstance(release_id, int)
            or release_id < 1
            or not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", name)
            or name.endswith(".")
            or not isinstance(content, bytes)
            or not 1 <= len(content) <= max_bytes
        ):
            raise ValueError("bounded own-App asset upload required")
        client = GitHubClient(bearer, "https://uploads.github.com", opener=self._opener)
        return client._call(
            "POST",
            f"/repos/{repo}/releases/{release_id}/assets?name={quote(name, safe='')}",
            content,
            bearer=bearer,
        )

    def download_chunk(self, path, bearer, offset, length, accept="application/vnd.github+json"):
        """One bounded byte range of a GitHub download that answers with a signed redirect.

        The first request carries the seat's own bearer to the fixed API origin only.  Its
        3xx Location is validated (https, no userinfo, default port, allowlisted storage
        host) and fetched by a second request that never carries Authorization.  Neither
        request follows a redirect.  Returns (bytes, total_or_None).
        """
        if not bearer:
            raise ValueError("empty task credential; refusing to use the owner token")
        if (
            not isinstance(path, str)
            or not path.startswith("/repos/")
            or isinstance(offset, bool)
            or isinstance(length, bool)
            or not isinstance(offset, int)
            or not isinstance(length, int)
            or not 0 <= offset <= MAX_DOWNLOAD_OFFSET
            or not 1 <= length <= MAX_DOWNLOAD_CHUNK
        ):
            raise ValueError("bounded download required")
        first = urllib.request.Request(
            f"{self._base}{path}",
            method="GET",
            headers={
                "Accept": accept,
                "Authorization": f"Bearer {bearer}",
                "User-Agent": "swu-git-relay",
            },
        )
        location = None
        try:
            with self._opener(first, timeout=TIMEOUT_SECONDS) as resp:
                resp.read(1)  # a direct 2xx body is not a download this client trusts
            raise RelayGitHubError(0, "expected a download redirect")
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                location = exc.headers.get("Location")
            else:
                preview = exc.read(MAX_ERROR_PREVIEW).decode("utf-8", "replace")
                try:
                    body = json.loads(preview)
                except json.JSONDecodeError:
                    body = None
                message = body.get("message") if isinstance(body, dict) else None
                raise RelayGitHubError(
                    exc.code,
                    (message if isinstance(message, str) else "download refused")[
                        :MAX_ERROR_PREVIEW
                    ],
                    retry_after=_retry_after_seconds(exc.headers),
                    diagnostics=safe_error_diagnostics(exc.headers, message),
                    credential_preview=(
                        mask_credential(bearer) if exc.code in (401, 403) else None
                    ),
                ) from exc
        except urllib.error.URLError as exc:
            raise RelayGitHubError(0, f"connection failed: {exc.reason}") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise RelayGitHubError(0, f"connection failed: {exc}") from exc
        target = _signed_download_url(location)
        second = urllib.request.Request(
            target,
            method="GET",
            headers={
                "Accept": "*/*",
                "Range": f"bytes={offset}-{offset + length - 1}",
                "User-Agent": "swu-git-relay",
            },
        )
        try:
            with self._opener(second, timeout=TIMEOUT_SECONDS) as resp:
                status = getattr(resp, "status", None) or resp.getcode()
                total = None
                if status == 206:
                    match = re.fullmatch(
                        r"bytes (\d+)-(\d+)/(\d+|\*)", resp.headers.get("Content-Range") or ""
                    )
                    if not match or int(match.group(1)) != offset:
                        raise RelayGitHubError(0, "download range mismatch")
                    total = None if match.group(3) == "*" else int(match.group(3))
                    data = resp.read(length + 1)
                elif status == 200:
                    if offset > MAX_200_SKIP:
                        raise RelayGitHubError(
                            416, "download range not honored beyond bounded fallback"
                        )
                    skipped = 0
                    while skipped < offset:
                        block = resp.read(min(65536, offset - skipped))
                        if not block:
                            break
                        skipped += len(block)
                    data = resp.read(length) if skipped == offset else b""
                    declared = resp.headers.get("Content-Length")
                    if declared and declared.isdigit():
                        total = int(declared)
                else:
                    raise RelayGitHubError(0, "unexpected download status")
        except urllib.error.HTTPError as exc:
            if exc.code == 416:
                stated = exc.headers.get("Content-Range") if exc.headers else None
                raise RangeNotSatisfiable(stated) from exc
            raise RelayGitHubError(exc.code, "download refused") from exc
        except urllib.error.URLError as exc:
            raise RelayGitHubError(0, f"connection failed: {exc.reason}") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise RelayGitHubError(0, f"connection failed: {exc}") from exc
        if len(data) > length:
            raise RelayGitHubError(0, "download exceeded the requested bound")
        return data, total

    @staticmethod
    def _check_repo(repo: str) -> None:
        parts = repo.split("/")
        if len(parts) != 2 or not all(parts) or ".." in repo:
            raise ValueError(f"repo must look like owner/name, got {repo!r}")

    def create_repo(
        self,
        repo: str,
        visibility: str,
        description: str | None = None,
        license_template: str | None = None,
        bearer: str | None = None,
        kind: str | None = None,
    ) -> dict:
        """Create one repository, or report that it already exists.

        GET first.  200 or any 3xx (the redirect is never followed) is
        already_exists and does not POST.  Only a 404 continues to a single
        POST.  A 422 on that POST is checked with one more GET; a confirming
        read is already_exists and there is never a second POST.  GitHub's
        default for private is false, so private is sent on every create.
        """
        self._check_repo(repo)
        if not bearer:
            raise ValueError("empty task credential; refusing to use the owner token")
        if visibility not in ("private", "public"):
            raise ValueError("visibility must be private or public")
        if kind not in ("org", "user"):
            raise ValueError("invalid repository")
        owner, name = repo.split("/", 1)
        get_path = f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}"
        try:
            found = self._call("GET", get_path, bearer=bearer)
        except RelayGitHubError as exc:
            if _redirected(exc):
                return {"repo": repo, "result": "already_exists"}
            if exc.status != 404:
                if exc.status in (0, 408) or exc.status >= 500:
                    raise RelayGitHubError(
                        exc.status,
                        "create pre-read unavailable",
                        code="create_repo_pre_read",
                        retry_after=exc.retry_after,
                    ) from None
                raise
            found = None
        else:
            return _create_repo_receipt(repo, found, "already_exists")
        payload = {
            "name": name,
            "private": visibility != "public",
            "visibility": visibility,
        }
        if description is not None:
            payload["description"] = description
        if license_template is not None:
            payload["license_template"] = license_template
            payload["auto_init"] = True
        post_path = f"/orgs/{quote(owner, safe='')}/repos" if kind == "org" else "/user/repos"
        try:
            created = self._call("POST", post_path, payload, bearer=bearer)
        except RelayGitHubError as exc:
            if exc.status in (409, 422) or _redirected(exc):
                return self._confirm_repo_after_post(get_path, repo, bearer, exc)
            raise
        return _create_repo_receipt(repo, created, "created")

    def _confirm_repo_after_post(self, get_path: str, repo: str, bearer: str, original) -> dict:
        """One confirming GET after a refused POST.  Never POSTs again."""
        try:
            found = self._call("GET", get_path, bearer=bearer)
        except RelayGitHubError as exc:
            if _redirected(exc):
                return {"repo": repo, "result": "already_exists"}
            if exc.status == 404:
                code = original.code if _safe_error_code(original.code) else None
                raise RelayGitHubError(
                    original.status, "github refused the request", code=code
                ) from None
            raise RelayGitHubError(
                502, "create receipt did not match", code="receipt_mismatch"
            ) from None
        return _create_repo_receipt(repo, found, "already_exists")

    def open_pr(
        self,
        repo: str,
        base: str,
        head: str,
        title: str,
        body: str,
        draft: bool = False,
        bearer=None,
    ) -> dict:
        """Create the pull request, then read it back.  bearer selects the credential for
        both the create and the read-back (None is the client's own token)."""
        started = self._clock()
        self._check_repo(repo)
        if type(draft) is not bool:
            raise ValueError("draft must be a boolean")
        payload = {"title": title, "head": head, "base": base, "body": body}
        if draft:
            payload["draft"] = True
        data = self._call(
            "POST",
            f"/repos/{repo}/pulls",
            payload,
            bearer=bearer,
        )
        if draft:
            number = data.get("number") if isinstance(data, dict) else None
            url = data.get("html_url") if isinstance(data, dict) else None
            base_row = data.get("base") if isinstance(data, dict) else None
            base_repo = base_row.get("repo") if isinstance(base_row, dict) else None
            full_name = base_repo.get("full_name") if isinstance(base_repo, dict) else None
            if (
                type(number) is not int
                or not 1 <= number <= 2**53 - 1
                or not isinstance(url, str)
                or len(url) > 2048
                or url.casefold() != f"https://github.com/{repo}/pull/{number}".casefold()
                or not isinstance(full_name, str)
                or full_name.casefold() != repo.casefold()
                or data.get("draft") is not True
            ):
                # The create answered 2xx:  a pull request may exist.  The number, when the
                # answer had a usable one, is audit-only (unconfirmed), never answered.
                raise RelayGitHubError(
                    502,
                    "draft PR creation outcome unverifiable",
                    code="open_pr_receipt_mismatch",
                    unconfirmed_number=number,
                )
        number = data.get("number") if isinstance(data, dict) else None
        if type(number) is not int or not 1 <= number <= 2**53 - 1:
            # The create answered 2xx without a usable number:  a pull request may exist, so
            # the outcome is unknown, never a success and never a retryable refusal.
            raise RelayGitHubError(
                502, "PR creation receipt carried no usable number", code="open_pr_receipt_invalid"
            )
        # The budget runs from the start of this call, so create plus read-back stay inside
        # the caller's own wait.  Too little left:  skip the read-back, outcome unknown.
        budget = min(
            READBACK_BUDGET_SECONDS,
            CALLER_BUDGET_SECONDS - (self._clock() - started) - READBACK_MARGIN_SECONDS,
        )
        if budget < READBACK_MIN_ATTEMPT_SECONDS:
            raise RelayGitHubError(
                502,
                "PR was created but the caller's time ran out before its read-back",
                code="open_pr_readback_skipped",
                readback_status=0,
                unconfirmed_number=number,
            )
        self._confirm_pr_after_create(
            repo, number, base, head, draft, data.get("html_url"), bearer, budget
        )
        return {"number": number, "url": data.get("html_url"), "verified": True}

    def _read_back_pr(self, repo: str, number: int, bearer=None, budget=READBACK_BUDGET_SECONDS):
        """GET the new pull request, retrying a read that may only be early or throttled.

        At most READBACK_ATTEMPTS reads, each with READBACK_TIMEOUT_SECONDS, all inside the
        budget (READBACK_BUDGET_SECONDS, less when the create used up the caller's time), as
        a real deadline:  a body that trickles past it fails the attempt.  The reads carry
        the create's bearer.  A transport failure, 404 (the new pull request is not
        readable yet), 408, 429, 5xx, or a 403 that names a Retry-After is retried after the
        longer of the backoff and the Retry-After, when that still fits the budget.  Any
        other answer, or an exhausted budget, ends the read-back.
        """
        started = self._clock()
        attempt = 0
        while True:
            attempt += 1
            remaining = budget - (self._clock() - started)
            try:
                return self._call(
                    "GET",
                    f"/repos/{repo}/pulls/{number}",
                    bearer=bearer,
                    timeout=max(
                        READBACK_MIN_ATTEMPT_SECONDS, min(READBACK_TIMEOUT_SECONDS, remaining)
                    ),
                    deadline=started + budget,
                )
            except RelayGitHubError as exc:
                failure = exc
            retryable = (
                failure.status in (0, 404, 408, 429)
                or failure.status >= 500
                or (failure.status == 403 and failure.retry_after is not None)
            )
            wait = None
            if retryable and attempt < READBACK_ATTEMPTS:
                wait = max(READBACK_BACKOFF_SECONDS[attempt - 1], failure.retry_after or 0)
                spent = self._clock() - started
                if spent + wait + READBACK_MIN_ATTEMPT_SECONDS > budget:
                    wait = None
            if wait is None:
                # 502 is the relay's classification (outcome unknown, key held).  What the
                # read-back itself answered travels in readback_status and retry_after.
                raise RelayGitHubError(
                    502,
                    "PR was created but its read-back failed",
                    code="open_pr_readback_failed",
                    retry_after=failure.retry_after,
                    diagnostics=failure.diagnostics,
                    readback_status=failure.status,
                    unconfirmed_number=number,
                ) from None
            self._sleep(wait)

    def _confirm_pr_after_create(
        self,
        repo: str,
        number: int,
        base: str,
        head: str,
        draft: bool,
        created_url=None,
        bearer=None,
        budget=READBACK_BUDGET_SECONDS,
    ) -> None:
        """Read the new pull request back with the same credential the create used.

        A number is reported only for a pull request the provider confirms.  Every failure
        here is raised as 502, which the relay records as outcome UNKNOWN and holds:  the
        create already answered 2xx, so a 404, a 429 or a transport error on this read is
        not a refusal of the write and must not release the key for a second create.
        """
        found = self._read_back_pr(repo, number, bearer, budget)
        # The answer's url is the create's html_url:  it is reported only when both the
        # create and the read-back name this repository's own page for this number.
        want_url = f"https://github.com/{repo}/pull/{number}".casefold()
        found_url = found.get("html_url") if isinstance(found, dict) else None
        urls_ok = all(
            isinstance(url, str) and len(url) <= 2048 and url.casefold() == want_url
            for url in (created_url, found_url)
        )
        base_row = found.get("base") if isinstance(found, dict) else None
        head_row = found.get("head") if isinstance(found, dict) else None
        base_repo = base_row.get("repo") if isinstance(base_row, dict) else None
        full_name = base_repo.get("full_name") if isinstance(base_repo, dict) else None
        base_ref = base_row.get("ref") if isinstance(base_row, dict) else None
        head_ref = head_row.get("ref") if isinstance(head_row, dict) else None
        head_label = head_row.get("label") if isinstance(head_row, dict) else None
        prefix = "refs/heads/"
        want_base = base.removeprefix(prefix)
        # ``owner:branch`` or ``owner:repo:branch``:  the owner is before the first colon and
        # the branch after the last (a branch name cannot contain a colon).
        want_owner, sep, _ = head.partition(":")
        want_head = head.rpartition(":")[2]
        want_head = want_head.removeprefix(prefix)
        if (
            not urls_ok
            or type(found.get("number") if isinstance(found, dict) else None) is not int
            or found["number"] != number
            or not isinstance(full_name, str)
            or full_name.casefold() != repo.casefold()
            or base_ref != want_base
            or head_ref != want_head
            or (
                sep
                and (
                    not isinstance(head_label, str)
                    or head_label.partition(":")[0].casefold() != want_owner.casefold()
                )
            )
            or (draft and found.get("draft") is not True)
        ):
            raise RelayGitHubError(
                502,
                "PR read-back did not match the request",
                code="open_pr_readback_mismatch",
                readback_status=200,
                unconfirmed_number=number,
            )

    def edit_pr(
        self, repo: str, number: int, title: str | None, body: str | None, bearer=None
    ) -> dict:
        self._check_repo(repo)
        payload: dict[str, str] = {}
        if title is not None:
            payload["title"] = title
        if body is not None:
            payload["body"] = body
        if not payload:
            raise ValueError("edit_pr needs a title or a body")
        data = self._call("PATCH", f"/repos/{repo}/pulls/{number}", payload, bearer=bearer)
        return {"number": data.get("number"), "url": data.get("html_url")}

    def reply_thread(self, repo: str, number: int, comment_id: int, body: str, bearer=None) -> dict:
        self._check_repo(repo)
        data = self._call(
            "POST",
            f"/repos/{repo}/pulls/{number}/comments",
            {"body": body, "in_reply_to": comment_id},
            bearer=bearer,
        )
        return {"id": data.get("id"), "url": data.get("html_url")}

    def comment_pr(self, repo: str, number: int, body: str, bearer=None) -> dict:
        self._check_repo(repo)
        data = self._call(
            "POST", f"/repos/{repo}/issues/{number}/comments", {"body": body}, bearer=bearer
        )
        return {"id": data.get("id"), "url": data.get("html_url")}

    def merge_pr(self, repo: str, number: int, method: str, bearer: str) -> dict:
        self._check_repo(repo)
        if method not in ("squash", "merge", "rebase"):
            raise ValueError("method must be squash, merge or rebase")
        data = self._call(
            "PUT", f"/repos/{repo}/pulls/{number}/merge", {"merge_method": method}, bearer=bearer
        )
        return {"merged": data.get("merged"), "sha": data.get("sha")}

    def workflow_dispatch(
        self, repo: str, workflow: str, ref: str, inputs: dict, bearer: str, expected_head_sha=None
    ) -> dict:
        self._check_repo(repo)
        if not isinstance(workflow, str) or "/" in workflow or ".." in workflow:
            raise ValueError("workflow must be a file name or numeric id")
        if not isinstance(ref, str) or not ref:
            raise ValueError("ref is required")
        if inputs is not None:
            if not isinstance(inputs, dict) or len(inputs) > MAX_DISPATCH_INPUTS:
                raise ValueError(f"inputs must be an object of at most {MAX_DISPATCH_INPUTS} keys")
            for key, value in inputs.items():
                if not isinstance(key, str) or value is None or isinstance(value, (dict, list)):
                    raise ValueError("inputs must be a flat object of scalar values")
                if isinstance(value, str) and len(value) > MAX_DISPATCH_INPUT_VALUE:
                    raise ValueError(
                        f"inputs string values are capped at {MAX_DISPATCH_INPUT_VALUE} characters"
                    )
        if expected_head_sha is not None:
            # GitHub accepts a branch/tag, not an atomic expected-SHA condition.
            # Restrict fenced intent calls to branch refs, check before send, and
            # require actual run head verification later. Never claim an execution fence.
            if not intent_branch_ref(ref):
                raise ValueError("intent dispatch requires a canonical branch name")
            try:
                actual = self._call("GET", f"/repos/{repo}/git/ref/heads/{ref}", bearer=bearer)
            except RelayGitHubError as exc:
                if exc.status in (0, 408) or exc.status >= 500:
                    raise DispatchPreReadUnavailable() from None
                raise
            if actual.get("object", {}).get("sha") != expected_head_sha:
                raise ValueError("dispatch source changed before send")
        receipt = self._call(
            "POST",
            f"/repos/{repo}/actions/workflows/{workflow}/dispatches",
            {"ref": ref, "inputs": inputs or {}},
            bearer=bearer,
        )
        result = {"dispatched": True, "accepted": True, "workflow": workflow, "ref": ref}
        # New GitHub API versions return a run receipt; older204 responses do not.
        # Project only validated identifiers, never arbitrary headers/body/error text.
        run_id = receipt.get("workflow_run_id") if isinstance(receipt, dict) else None
        if type(run_id) is int and 0 < run_id <= 10**18:
            result["workflow_run_id"] = run_id
            for field in ("run_url", "html_url"):
                value = receipt.get(field)
                prefix = (
                    "https://api.github.com/repos/" if field == "run_url" else "https://github.com/"
                )
                if value == prefix + repo + "/actions/runs/" + str(run_id):
                    result[field] = value
        if expected_head_sha is not None:
            result["expected_head_sha"] = expected_head_sha
            result["source_checked_before_send"] = True
            result["source_fence_atomic"] = False
        return result

    def _budget_call(self, deadline: float, method: str, path: str, payload, bearer=None):
        """One call of a comment lookup, inside that lookup's single absolute deadline.

        The whole walk (comment read, every thread page, every long-thread comment page)
        shares one deadline, so it cannot outlast the caller's wait.  Each call gets the
        time left, and an exhausted budget is a transport failure (status 0), which the
        caller treats as retryable, never as a partial answer.
        """
        remaining = deadline - self._clock()
        if remaining <= 0:
            raise RelayGitHubError(0, "connection failed: comment lookup deadline exceeded")
        return self._call(
            method,
            path,
            payload,
            bearer=bearer,
            timeout=min(TIMEOUT_SECONDS, remaining),
            deadline=deadline,
        )

    def thread_for_comment(self, repo: str, comment, bearer: str) -> str:
        """Return the PRRT_ review-thread id that holds one review comment.

        comment is the numeric REST comment id (text or a positive int) or the PRRC_
        GraphQL node id, which are the ids a seat sees on a review comment.  Read-only:
        it never mutates.  The pull request's review threads are walked page by page
        (at most REVIEW_THREAD_PAGES pages of 100), and a long thread's comments are
        paged too, so a comment deep in a thread is still found.  A malformed page
        fails closed instead of reading as the end of the walk.
        """
        self._check_repo(repo)
        owner, name = repo.split("/")
        deadline = self._clock() + THREAD_LOOKUP_BUDGET_SECONDS
        if isinstance(comment, int) and not isinstance(comment, bool) and comment > 0:
            comment = str(comment)
        if not isinstance(comment, str) or not comment:
            raise ValueError("comment must be a numeric id or a PRRC_ node id")
        if comment.isdigit():
            database_id = int(comment)
            data = self._budget_call(
                deadline, "GET", f"/repos/{repo}/pulls/comments/{database_id}", None, bearer=bearer
            )
            url = data.get("pull_request_url") if isinstance(data, dict) else None
            tail = url.rsplit("/", 1)[-1] if isinstance(url, str) else ""
            if not tail.isdigit():
                raise ValueError(f"review comment {comment} was not found in {repo}")
            number = int(tail)
        else:
            data = self._budget_call(
                deadline,
                "POST",
                "/graphql",
                {
                    "query": (
                        "query($id: ID!) { node(id: $id) { ... on PullRequestReviewComment"
                        " { databaseId pullRequest { number repository { nameWithOwner } } } } }"
                    ),
                    "variables": {"id": comment},
                },
                bearer=bearer,
            )
            node = (data.get("data") or {}).get("node") if isinstance(data, dict) else None
            pull = node.get("pullRequest") if isinstance(node, dict) else None
            repo_name = (pull or {}).get("repository", {}).get("nameWithOwner") if pull else None
            if (
                not isinstance(node, dict)
                or not isinstance(node.get("databaseId"), int)
                or not isinstance(pull, dict)
                or not isinstance(pull.get("number"), int)
                or not isinstance(repo_name, str)
                or repo_name.lower() != repo.lower()
            ):
                raise ValueError(f"review comment {comment} was not found in {repo}")
            database_id = node["databaseId"]
            number = pull["number"]
        cursor = None
        for _page in range(REVIEW_THREAD_PAGES):
            data = self._budget_call(
                deadline,
                "POST",
                "/graphql",
                {
                    "query": (
                        "query($owner: String!, $name: String!, $number: Int!, $after: String) {"
                        " repository(owner: $owner, name: $name) { pullRequest(number: $number) {"
                        " reviewThreads(first: 100, after: $after) { nodes { id"
                        " comments(first: 100) { totalCount nodes { databaseId } } }"
                        " pageInfo { hasNextPage endCursor } } } } }"
                    ),
                    "variables": {"owner": owner, "name": name, "number": number, "after": cursor},
                },
                bearer=bearer,
            )
            body = data.get("data") if isinstance(data, dict) else None
            threads = (
                (((body or {}).get("repository") or {}).get("pullRequest") or {}).get(
                    "reviewThreads"
                )
                if isinstance(body, dict)
                else None
            )
            if not isinstance(threads, dict):
                raise RelayGitHubError(0, "graphql thread lookup was malformed")
            nodes = threads.get("nodes")
            if not isinstance(nodes, list):
                raise RelayGitHubError(0, "graphql thread lookup was malformed")
            for thread in nodes:
                if not isinstance(thread, dict) or not isinstance(thread.get("id"), str):
                    continue
                held = thread.get("comments")
                held = held if isinstance(held, dict) else {}
                first = held.get("nodes")
                if any(
                    isinstance(c, dict) and c.get("databaseId") == database_id
                    for c in (first if isinstance(first, list) else [])
                ):
                    return thread["id"]
                total = held.get("totalCount")
                if isinstance(total, int) and total > 100:
                    if self._thread_holds_comment(thread["id"], database_id, bearer, deadline):
                        return thread["id"]
            info = threads.get("pageInfo")
            if not isinstance(info, dict) or not isinstance(info.get("hasNextPage"), bool):
                raise RelayGitHubError(0, "graphql thread lookup was malformed")
            if not info["hasNextPage"] or not nodes:
                raise ValueError(
                    f"no review thread on {repo} pull request {number} holds comment {comment}"
                )
            cursor = info.get("endCursor")
            if not isinstance(cursor, str) or not cursor:
                raise RelayGitHubError(0, "graphql thread lookup was malformed")
        raise ValueError(
            f"pull request {number} in {repo} has more than {REVIEW_THREAD_PAGES * 100} review "
            "threads; pass thread_id (the PRRT_ id) instead of a comment id"
        )

    def _thread_holds_comment(
        self, thread_id: str, database_id: int, bearer: str, deadline: float
    ) -> bool:
        """Page one long review thread's comments (after the first 100) for a comment id."""
        cursor = None
        for _page in range(REVIEW_THREAD_PAGES):
            data = self._budget_call(
                deadline,
                "POST",
                "/graphql",
                {
                    "query": (
                        "query($id: ID!, $after: String) { node(id: $id) {"
                        " ... on PullRequestReviewThread { comments(first: 100, after: $after) {"
                        " nodes { databaseId } pageInfo { hasNextPage endCursor } } } } }"
                    ),
                    "variables": {"id": thread_id, "after": cursor},
                },
                bearer=bearer,
            )
            node = (data.get("data") or {}).get("node") if isinstance(data, dict) else None
            comments = node.get("comments") if isinstance(node, dict) else None
            nodes = comments.get("nodes") if isinstance(comments, dict) else None
            info = comments.get("pageInfo") if isinstance(comments, dict) else None
            if (
                not isinstance(nodes, list)
                or not isinstance(info, dict)
                or not isinstance(info.get("hasNextPage"), bool)
            ):
                raise RelayGitHubError(0, "graphql thread comments lookup was malformed")
            if any(isinstance(c, dict) and c.get("databaseId") == database_id for c in nodes):
                return True
            if not info["hasNextPage"] or not nodes:
                return False
            cursor = info.get("endCursor")
            if not isinstance(cursor, str) or not cursor:
                raise RelayGitHubError(0, "graphql thread comments lookup was malformed")
        return False

    def resolve_thread(self, thread_id: str, bearer: str) -> dict:
        if not isinstance(thread_id, str) or not thread_id.startswith("PRRT_"):
            raise ValueError("thread_id must be a PRRT_ review-thread id")
        query = (
            "mutation($id: ID!) { resolveReviewThread(input: {threadId: $id})"
            " { thread { isResolved } } }"
        )
        data = self._call(
            "POST",
            "/graphql",
            {"query": query, "variables": {"id": thread_id}},
            bearer=bearer,
        )
        if not isinstance(data, dict):
            raise RelayGitHubError(0, "graphql reply was not an object")
        errors = data.get("errors")
        if errors:
            first = errors[0] if isinstance(errors, list) and errors else {}
            kind = first.get("type") if isinstance(first, dict) else None
            detail = f" ({kind})" if isinstance(kind, str) and kind else ""
            # Only a structured authorization denial at this sole mutation,
            # with no mutation result, proves that no write took place.  Partial
            # results, mixed errors and unscoped errors remain unknown.
            payload = data.get("data")
            no_result = payload is None or (
                isinstance(payload, dict) and payload.get("resolveReviewThread") is None
            )
            definite_refusal = (
                isinstance(errors, list)
                and no_result
                and all(
                    isinstance(error, dict)
                    and error.get("type") == "FORBIDDEN"
                    and error.get("path") == ["resolveReviewThread"]
                    for error in errors
                )
            )
            raise RelayGitHubError(
                403 if definite_refusal else 0,
                f"graphql resolveReviewThread failed{detail}",
                code=kind if isinstance(kind, str) and kind else None,
                credential_preview=mask_credential(bearer),
            )
        payload_data = data.get("data")
        thread = (
            (payload_data.get("resolveReviewThread") or {}).get("thread")
            if isinstance(payload_data, dict)
            else None
        )
        if not isinstance(thread, dict):
            raise RelayGitHubError(0, "graphql reply was malformed")
        return {"thread": thread_id, "resolved": bool(thread.get("isResolved"))}
