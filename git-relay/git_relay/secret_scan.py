"""Outbound text hygiene for git-relay:  keep pasted credentials out of relayed content.

Seats supply free text (PR titles, bodies, review replies).  A seat can paste a
token into that text by mistake - or a compromised seat could try to exfiltrate
one through a PR authored under the owner's token.  git-relay refuses any
outbound text that matches a known credential shape before it leaves for
GitHub, and the audit log hashes any detail value that matches one, whatever
key it arrived under.
"""

from __future__ import annotations

import contextlib
import hashlib
import re

from .patch_secretscan import _PRIVATE_KEY_BODY
from .patch_secretscan import _allowed as _override_allowed
from .patch_secretscan import _local as _override_state
from .patch_secretscan import _notify as _override_notify
from .patch_secretscan import scan as patch_scan

_PATTERNS = (
    ("github_fine_grained_pat", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("github_token", re.compile(r"gh[opusr]_[A-Za-z0-9]{20,}")),
    (
        "private_key_block",
        _PRIVATE_KEY_BODY,
    ),
    ("infisical_service_token", re.compile(r"\bst\.[A-Za-z0-9]{20,}")),
    ("aws_access_key_id", re.compile(r"\b(?:AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}|\bxapp-[A-Za-z0-9-]{10,}")),
    (
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    ),
    # A "Bearer" word followed by a pure ALL-CAPS_SNAKE identifier (an
    # environment-variable or constant NAME, e.g. a comment documenting that
    # the token comes from an env var) is not a credential value:  real bearer
    # values are mixed-class (base64/base64url/hex/JWT).  The negative
    # lookahead suppresses only a token that is entirely [A-Z0-9_] with at
    # least one underscore and is not the prefix of a longer mixed token.
    (
        "bearer_credential",
        re.compile(
            r"(?i)\bBearer\s+"
            r"(?!(?-i:[A-Z_][A-Z0-9_]*_[A-Z0-9_]*)\.?(?![A-Za-z0-9._~+/=-]))"
            r"[A-Za-z0-9._~+/=-]{16,}"
        ),
    ),
)

_SAFE_VALUE_SHAPES = (
    re.compile(r"^[0-9a-f]{7,64}$"),  # commit SHAs and hex digests
    re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE),
    re.compile(r"^PRRT_[A-Za-z0-9_-]{6,128}$"),  # review-thread ids
    re.compile(r"^https?://", re.IGNORECASE),
)
_TOKEN_LIKE = re.compile(r"^[A-Za-z0-9._~+/=-]+$")


def looks_like_credential(value: object) -> bool:
    """Audit-side heuristic for values under keys nobody classified.

    Long, space-free, mixed-class token-shaped strings are treated as
    plausibly credential and hashed by the audit log;  known identifier
    shapes (hex SHAs and digests, UUIDs, thread ids, URLs) stay readable.
    This never gates outbound text - find_secret alone does that - so a
    false positive here only hashes one audit field.
    """
    if not isinstance(value, str) or len(value) < 40:
        return False
    if any(shape.search(value) for shape in _SAFE_VALUE_SHAPES):
        return False
    if not _TOKEN_LIKE.match(value):
        return False
    classes = sum(
        bool(re.search(pattern, value)) for pattern in (r"[a-z]", r"[A-Z]", r"[0-9]", r"[._~+/=-]")
    )
    return classes >= 3


@contextlib.contextmanager
def _one_notice(text: str):
    """One scan, one notification: overrides used while scanning text are sent once."""
    state = _override_state()
    outer = getattr(state, "events", None)
    state.events = events = []
    try:
        yield
    finally:
        state.events = outer
        if events:
            _override_notify(
                {
                    "kind": "scan:allow",
                    "sha256": hashlib.sha256(text.encode("utf-8", "replace")).hexdigest(),
                    "overrides": events,
                }
            )


def find_secret(text: object) -> str | None:
    """Return the matching pattern name if text looks like it holds a credential."""
    if not isinstance(text, str):
        return None
    with _one_notice(text):
        for name, pattern in _PATTERNS:
            for match in pattern.finditer(text):
                # OPS-1151: an inline scan:allow(reason) on the flagged line (or the line
                # above) waives that match.  Every use is logged on stderr and notified once.
                if not _override_allowed(text, match.start(), name):
                    return name
    return None


_PATTERN_NAMES = frozenset(name for name, _ in _PATTERNS)

# The patch scanner (patch_secretscan) names its categories in prose, and the
# file-content gate (reviewed_fixtures.unreviewed_file_secret) returns those
# labels alongside this module's pattern names.  A refusal names ONE stable
# identifier from this closed vocabulary, so the labels map onto identifiers
# here;  a category nobody mapped collapses to "credential".  A refusal never
# carries scanner prose beyond this vocabulary, matched content or a snippet.
_LABEL_CATEGORY_IDS = {
    "private key block": "private_key_block",
    "AWS access key": "aws_access_key_id",
    "GitHub token": "github_token",
    "Anthropic or OpenAI key": "anthropic_or_openai_key",
    "Slack token": "slack_token",
    "GitLab token": "gitlab_token",
    "Google API key": "google_api_key",
    "Stripe key": "stripe_key",
    "Linear API key": "linear_api_key",
    "Linear client secret": "linear_client_secret",
    "Sentry token": "sentry_token",
    "xAI key": "xai_key",
    "Infisical service token": "infisical_service_token",
    "Infisical credential": "infisical_credential",
    "access token (JWT)": "jwt",
    "Cloudflare token": "cloudflare_token",
    "Coolify token": "coolify_token",
    "assigned credential": "assigned_credential",
    "assigned secret": "assigned_secret",
    "bearer token": "bearer_credential",
    "a Zulip-shaped API key": "zulip_api_key",
    "a loaded credential": "loaded_credential",
}


def category_id(category: object) -> str:
    """The stable identifier for a scanner category from either scanner."""
    if category in _PATTERN_NAMES:
        return category
    return _LABEL_CATEGORY_IDS.get(category, "credential")


# Every front vouches for the refusal shape with a field prefix of at most
# 200 characters (gr-refusal.js, gr-tools.js, hosted-tools.js) and reads the
# relay's error body under a 1000-character cap, so a refusal field must fit
# the prefix bound with room to spare for the fixed tail.
_FIELD_PREFIX_MAX = 200


def _refusal_field(field: str) -> str:
    """The field label a scanner refusal may carry.

    The label is caller-shaped text (usually a repo path), and the refusal
    text is persisted as an audit reason, so the label is echoed only when
    it fits the fronts' vouched shape and no scanner reads the label itself
    as a credential.  Anything else collapses to a fixed label:  the
    category still names what matched, and no credential-shaped value is
    written down.
    """
    if len(field) <= _FIELD_PREFIX_MAX and find_secret(field) is None and patch_scan(field) is None:
        return field
    return "args.path"


def scan_refusal(field: str, category: object) -> str:
    """The refusal text for a scanner hit in a verb-scanned field.

    The same shape SecretInputError uses pre-dispatch, so the audit row and
    every front read both scan paths identically:  the field and the category
    identifier, never the matched content.
    """
    return (
        f"{_refusal_field(field)} looks like it contains a credential "
        f"({category_id(category)}); refusing to relay it"
    )


def first_secret_start(text: object) -> int | None:
    """Index where the earliest credential shape in text begins, or None.

    For a caller that returns only the head of a long text:  a shape that
    begins inside the returned head must be withheld even when the cut would
    break it, and one that begins after the head is never returned at all.
    """
    if not isinstance(text, str):
        return None
    raw = sorted((m.start(), name) for name, pattern in _PATTERNS for m in pattern.finditer(text))
    with _one_notice(text):
        for start, name in raw:
            if not _override_allowed(text, start, name):
                return start
    return None


def reject_secrets(field: str, value: object) -> None:
    """Raise ValueError if a seat-supplied field carries a credential shape."""
    name = find_secret(value)
    if name:
        raise ValueError(
            f"{field} looks like it contains a credential ({name}); refusing to relay it"
        )


MAX_SCAN_DEPTH = 8
MAX_SCAN_ENTRIES_PER_LEVEL = 64
# Jay's rule (2026-12-01 01:27 CST, phonemsg-01M8R80NQ7FY1F08F55WSRVKWF): the file-content scanner
# comes out entirely after one more wrongful block.  A regenerated DealDex package-lock.json was
# refused as "a Zulip-shaped API key" on its public npm integrity hashes, with no inline override
# possible in JSON.  File content is no longer scanned here; Gitleaks in CI is the content control.
# Names, URLs, titles, messages, comments and other non-file text are still checked.
FILE_CONTENT_SCAN_ENABLED = False


def file_content_scan_enabled() -> bool:
    return FILE_CONTENT_SCAN_ENABLED


# Argument names that carry file content on the file and git-object verbs.
_FILE_CONTENT_KEYS = frozenset({"text", "content_b64"})

MAX_SCAN_NODES = 2000
MAX_SCAN_BYTES = 256 * 1024


def mask_credential(value: object) -> str:
    """First-eight/last-four preview for a rejected credential, nothing else.

    The fleet convention for reporting a refused key:  enough to identify which
    credential failed, never enough to use it.  Short values are fully hidden.
    """
    if not isinstance(value, str) or len(value) < 16:
        return "<masked>"
    return value[:8] + "\u2026" + value[-4:]


class SecretInputError(ValueError):
    """A seat-supplied field anywhere in the request carries a credential shape.

    Carries only the dotted field path and the pattern name - never the value.
    """

    def __init__(self, field_path: str, pattern_name: str):
        super().__init__(
            f"{field_path} looks like it contains a credential ({pattern_name}); "
            "refusing to relay it"
        )
        self.field_path = field_path
        self.pattern_name = pattern_name


class InputTooComplexError(ValueError):
    """The request exceeds a scan bound (depth, breadth, nodes, or bytes).

    Over-limit input is REFUSED, never silently skipped:  a skipped branch
    could carry a credential the dispatcher would still relay.
    """


_CANONICAL_CONTENT_B64 = re.compile(r"^args\.content_b64$|^args\.files\[\d+\]\.content_b64$")


def _canonical_content_b64(path: str) -> bool:
    return _CANONICAL_CONTENT_B64.match(path) is not None


def scan_args(
    value: object,
    path: str = "args",
    _depth: int = 0,
    _budget=None,
    _decoded_elsewhere: bool = False,
    _file_action: bool = False,
) -> None:
    """Refuse a request when any nested string field matches a credential shape.

    With `_decoded_elsewhere`, a `content_b64` field is left to its verb, which scans the decoded bytes:  base64 of
    ordinary content can look like a token, and it hides a real one.  Its length still counts against the bound.

    Bounded (8 levels, 64 entries per level, 2000 nodes and 256 KiB of text
    total) so a hostile payload cannot make the scan itself unbounded;  every
    bound fails closed by refusing the request.
    """
    if _budget is None:
        _budget = [MAX_SCAN_NODES, MAX_SCAN_BYTES]
    _budget[0] -= 1
    if _budget[0] < 0:
        raise InputTooComplexError(f"{path}: request exceeds the {MAX_SCAN_NODES}-node bound")
    if isinstance(value, str):
        _budget[1] -= len(value.encode("utf-8", "replace"))
        if _budget[1] < 0:
            raise InputTooComplexError(f"{path}: request exceeds the text byte bound")
        name = find_secret(value)
        if name:
            raise SecretInputError(path, name)
        return
    if _depth > MAX_SCAN_DEPTH:
        raise InputTooComplexError(f"{path}: request nests deeper than {MAX_SCAN_DEPTH} levels")
    if isinstance(value, dict):
        if len(value) > MAX_SCAN_ENTRIES_PER_LEVEL:
            raise InputTooComplexError(
                f"{path}: more than {MAX_SCAN_ENTRIES_PER_LEVEL} entries at one level"
            )
        for key, item in value.items():
            child = f"{path}.{key}"
            if (
                _file_action
                and not FILE_CONTENT_SCAN_ENABLED
                and key in _FILE_CONTENT_KEYS
                and isinstance(item, str)
            ):
                # File content is not scanned.  It still counts against both bounds.
                _budget[0] -= 1
                _budget[1] -= len(item.encode("utf-8", "replace"))
                if _budget[0] < 0 or _budget[1] < 0:
                    raise InputTooComplexError(f"{path}: request exceeds the scan bounds")
                continue
            if (
                _decoded_elsewhere
                and key == "content_b64"
                and isinstance(item, str)
                and _canonical_content_b64(child)
            ):
                # Only the verb-decoded canonical fields skip the text scan
                # (args.content_b64 for wf_file_put, args.files[N].content_b64
                # for wf_files_put).  Any other nested content_b64 is scanned
                # like any other string, so it cannot smuggle a credential
                # past the decoded-bytes scan.  The skipped node and its
                # UTF-8 bytes still count against both bounds.
                _budget[0] -= 1
                _budget[1] -= len(item.encode("utf-8", "replace"))
                if _budget[0] < 0 or _budget[1] < 0:
                    raise InputTooComplexError(f"{path}: request exceeds the scan bounds")
                continue
            scan_args(item, child, _depth + 1, _budget, _decoded_elsewhere, _file_action)
        return
    if isinstance(value, (list, tuple)):
        if len(value) > MAX_SCAN_ENTRIES_PER_LEVEL:
            raise InputTooComplexError(
                f"{path}: more than {MAX_SCAN_ENTRIES_PER_LEVEL} entries at one level"
            )
        for index, item in enumerate(value):
            scan_args(
                item, f"{path}[{index}]", _depth + 1, _budget, _decoded_elsewhere, _file_action
            )
