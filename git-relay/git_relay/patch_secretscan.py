"""A small secret scanner for text about to be posted to Zulip.

`post` and `reply` refuse text it flags, and the listener daemon refuses a wake reply it flags.
It knows common key prefixes, private-key blocks and Zulip-shaped API keys (32 mixed-case
letters and digits), and it always matches any key the caller hands it exactly (the bot keys
the process has loaded).  It reports the kind of match only, never the matched text.

The fleet's own services are covered by name (open-loops F3):  Linear API keys (`lin_api_`,
`lin_oauth_`, `lin_wh_`) and Linear client secrets (which have no prefix, so only an assignment
that names Linear catches them), Sentry auth tokens (`sntrys_`, `sntryu_`), xAI keys (`xai-`),
Infisical service tokens (`st.` plus three parts) and access tokens (a JWT), Cloudflare API
tokens (`cfut_`, `cfat_`, `cfk_`, or a 37 to 40 character key assigned to a name that says
Cloudflare), Coolify tokens (`N|` plus 36 or more letters and digits) and any ALL-CAPS name ending
SECRET, TOKEN, PASSWORD or API_KEY assigned a 16 character value.  `scripts/check-routine-prompts.py`
keeps a local fallback list of the main kinds (not `lin_wh_`, the JWT or the Infisical assignment) for
when it runs outside the repo and cannot load this file;  inside the repo this scanner is the one that
runs, and whatever the fallback flags, this flags too (test_secretscan_fleet pins it).
The hosted MCP Worker keeps a JavaScript copy of the list (`scripts/simple-tools-mcp/src/contract.js`);
`scripts/simple-tools-mcp/test/secretscan-parity.test.mjs` runs this suite's samples through both, so add a
kind to both in one change.

`redact_fields(obj)` is the per-field form for structured data that is about to be written
somewhere durable (the signed facts published to the private fleet-loops-data repo, a ledger):  it
replaces each secret-shaped string field with `[withheld: secret-shaped]` and says where.

Standard library only; structured-output and command imports stay inside their helpers.
There are no imports from this package, so it is safe on the hook fast path, and
`scripts/check-routine-prompts.py` loads it by file path.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Iterable
from typing import Any

__all__ = ["WITHHELD", "basic_forms", "explain_file", "main", "redact_fields", "scan"]

WITHHELD = "[withheld: secret-shaped]"

# A marker alone is documentation, not key material. Remain conservative for
# partial keys: even one base64 body character is enough, with no size floor.
# Accept source-string separators and legacy encrypted-PEM metadata between
# marker and body.
_PRIVATE_KEY_BODY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    + r"(?:[\s\"'+,>|*#&;]|\\[nr])*"
    + r"(?:(?:Proc-Type|DEK-Info):[^\r\n]*(?:\r?\n|\\n)(?:[\s\"'+,>|*#&;]|\\[nr])*)*"
    + r"(?!Proc-Type:|DEK-Info:)[A-Za-z0-9+/=]"
)

_BEARER_IDENTIFIER_CARVEOUT = re.compile(r"(?i)\bauthorization:\s*bearer\s+(?!(?-i:[A-Z_][A-Z0-9_]*_[A-Z0-9_]*)\.?(?![A-Za-z0-9+/=._-]))[A-Za-z0-9+/=._-]{16,}")  # fmt: skip

# Provider-key shapes without confusing ordinary longer words with keys.
# Supported complete provider formats match inside other text.  Ambiguous
# prefixes need a lexical boundary or credential assignment context.  This is
# heuristic classification, not proof a key is real or a zero-false-negative
# guarantee.  It is absolute:  no placeholder, no file-aware waiver and no
# registry entry excuses a provider-shaped value.
PROVIDER_PATTERN = (
    r"sk-ant-(?:api03|admin01)-[A-Za-z0-9_-]{93}AA"
    r"|sk-(?:proj|svcacct|admin)-(?:[A-Za-z0-9_-]{58}|[A-Za-z0-9_-]{74})"
    r"T3BlbkFJ(?:[A-Za-z0-9_-]{58}|[A-Za-z0-9_-]{74})"
    r"|(?<![\w])sk-(?:ant-|proj-|svcacct-|admin-)[A-Za-z0-9_-]{20,}"
    r"|sk_(?:live|test)_[A-Za-z0-9]{16,}"
    r"|sk-[A-Za-z0-9]{20}T3BlbkFJ[A-Za-z0-9]{20}"
    r"|(?<![\w])sk-[A-Za-z0-9_-]{20,}"
    r"|(?i:\b(?:[A-Z][A-Z0-9_]*_)?(?:API[_-]?KEY|TOKEN|SECRET|PASSWORD)"
    r"['\"]?\s*[:=]\s*['\"]?[A-Za-z0-9_-]*sk-[A-Za-z0-9_-]{20,})"
)
_PROVIDER = re.compile(PROVIDER_PATTERN)


def provider_token_text(value: str) -> bool:
    """True when the text carries a provider-key shape, in any of the supported formats."""
    if not isinstance(value, str):
        return False
    return bool(_PROVIDER.search(value))


_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private key block", _PRIVATE_KEY_BODY),
    ("AWS access key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b")),
    ("Anthropic or OpenAI key", re.compile(r"\bsk-(ant-)?[A-Za-z0-9_-]{20,}\b")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b")),
    ("GitLab token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("Stripe key", re.compile(r"\b(sk|rk)_(live|test)_[A-Za-z0-9]{16,}\b")),
    # The fleet's own services (open-loops F3).  Specific kinds come before the generic assignment rows
    # below, so the answer names the service.
    ("Linear API key", re.compile(r"\blin_(api|oauth|wh)_[A-Za-z0-9]{20,}")),
    (
        "Linear client secret",
        re.compile(r"(?i)\blinear[\w -]{0,24}secret\s*[=:]\s*['\"]?(?P<value>[A-Za-z0-9]{24,})"),
    ),
    ("Sentry token", re.compile(r"\bsntry[su]_[A-Za-z0-9+/=_-]{20,}")),
    ("xAI key", re.compile(r"\bxai-[A-Za-z0-9]{20,}")),
    (
        "Infisical service token",
        re.compile(r"\bst\.[A-Za-z0-9]{8,}\.[A-Za-z0-9]{8,}\.[A-Za-z0-9]{8,}"),
    ),
    (
        "Infisical credential",
        re.compile(
            r"(?i)\binfisical[\w .-]{0,40}?(token|secret)['\"]?\s*[=:]\s*['\"]?(?P<value>[A-Za-z0-9+/=._-]{24,})"
        ),
    ),
    (
        "access token (JWT)",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    ),
    ("Cloudflare token", re.compile(r"\bcf(ut|at|k)_[A-Za-z0-9]{30,}")),
    (
        "Cloudflare token",
        re.compile(
            r"(?i)\bcloudflare[\w ]{0,24}(token|key)\s*[=:]\s*['\"]?(?P<value>[A-Za-z0-9_-]{37,})"
        ),
    ),
    ("Coolify token", re.compile(r"(?<![A-Za-z0-9])\d{1,5}\|[A-Za-z0-9]{36,}(?![A-Za-z0-9])")),
    (
        "assigned credential",
        re.compile(
            r"\b[A-Z][A-Z0-9_]*(SECRET|TOKEN|PASSWORD|API_?KEY)\s*=\s*['\"]?(?P<value>[A-Za-z0-9+/=._-]{16,})"
        ),
    ),
    # A bearer token that is entirely an ALL-CAPS_SNAKE identifier names the
    # constant or environment variable the value is read from; it is not a
    # credential value. Same carve-out as secret_scan.find_secret (AFC#2635);
    # the copies of this pattern move in lockstep. Basic is unchanged: its
    # values are encoded, never identifier names.
    ("bearer token", re.compile(r"(?i)\bauthorization:\s*basic\s+[A-Za-z0-9+/=._-]{16,}")),
    ("bearer token", _BEARER_IDENTIFIER_CARVEOUT),
    (
        "assigned secret",
        re.compile(
            r"(?i)\b(api[_-]?key|secret|token|password)\s*[=:]\s*['\"]?(?P<value>[A-Za-z0-9+/=._-]{16,})"
        ),
    ),
]
_ZULIP_SHAPED = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9]{32}(?![A-Za-z0-9])")


def _zulip_shaped(token: str) -> bool:
    # The CamelCase exemption lives here, not only in scan(), so every
    # caller of this predicate - including provenance_patch's direct
    # calls - judges a token the same way (OPS-1144).
    return (
        any(c.isupper() for c in token)
        and any(c.islower() for c in token)
        and any(c.isdigit() for c in token)
        and not _camel_identifier(token)
    )


_IDENTIFIER_SEGMENT = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")


def _camel_identifier(token: str) -> bool:
    """A strict CamelCase identifier, not a key (OPS-1144).

    Word segments of at least two letters each (a Capitalized word, a
    lowercase word, or an acronym run), digits as their own segments, at
    least two word segments, at least three words of three or more
    letters, and at most two digit segments, covering the whole token.
    A Swift test class or file name parses this way;  a random
    32-character key almost never does, because one isolated letter
    segment is enough to fail it, and a key that groups its letters into
    words interleaves digits between them, past the digit bound.
    """
    if not token or not token[0].isalpha():
        return False
    pos = 0
    words = 0
    long_words = 0
    digit_segments = 0
    for match in _IDENTIFIER_SEGMENT.finditer(token):
        if match.start() != pos:
            return False
        pos = match.end()
        segment = match.group()
        if segment.isalpha():
            if len(segment) < 2:
                return False
            words += 1
            if len(segment) >= 3:
                long_words += 1
        else:
            digit_segments += 1
    return pos == len(token) and words >= 2 and long_words >= 3 and digit_segments <= 2


# OPS-1151: obviously synthetic values are not credentials.  File-aware scans
# (scan_file) skip a generic assignment, an OpenAI/Anthropic-shaped key or a
# bearer value whose value carries a plain dummy marker.  Real token shapes for
# every other service, loaded credentials and private keys are unaffected, and
# raw-message scan() keeps its conservative policy.
_PLACEHOLDER_LABELS = frozenset(
    {"assigned credential", "assigned secret", "Anthropic or OpenAI key", "bearer token"}
)
# A dummy word counts only where a word starts (not preceded by a letter), so a real value
# containing "latest", "protest" or "example" mid-word is not waived.
_PLACEHOLDER_WORDS = re.compile(
    r"(?<![A-Za-z])(?:test|fake|dummy|example|placeholder|sample|strip-me|stripme|redact"
    r"|notreal|changeme|not-a-real|fixture|mock)",
    re.IGNORECASE,
)
_PLACEHOLDER_RUN = re.compile(r"(.)\1{5,}|abcdefgh|01234567|12345678|qwertyui", re.IGNORECASE)


def _placeholder(value: str) -> bool:
    return (
        _PLACEHOLDER_WORDS.search(value) is not None or _PLACEHOLDER_RUN.search(value) is not None
    )


# Only complete, unquoted expressions after a source assignment can be nonliteral.
# Bare identifiers, quoted values, prose and bearer headers remain secret candidates.
# The separate routine checker fallback intentionally remains stricter.
_SOURCE_RHS = re.compile(
    r"(?:process\.env\.[A-Z][A-Z0-9_]*|import\.meta\.env\.[A-Z][A-Z0-9_]*)"
    r"(?= *[;,)\n]| *\r?$)"
)


# A complete, unquoted dotted identifier chain (a property access or a call
# target) is a source expression, not a stored literal.  Bare runs, quoted
# values, env-prefixed forms and lowercase-only chains remain candidates.
# OPS-1151: an identifier that is indexed or called (`let token = sessions[id],`)
# is a source expression, not a stored literal.  Only after an unquoted source
# assignment in a source file; a bare run or quoted value stays a candidate.
_INDEXED_RHS = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)*[\[(]")
_DOTTED_RHS = re.compile(r"[A-Za-z_$]+(?:\.[A-Za-z_$]+)+(?= *[;(),\n]| *\r?$)")


# An object-literal or struct field (`key: owner.camelName,`) in a source file
# whose value is an unquoted identifier chain with a camelCase hump.  Quoted
# values, lowercase-only chains and bare runs stay candidates.
_FIELD_VALUE = re.compile(
    r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*){1,3}(?= *[,})\]]| *;| *\r?$)",
    re.MULTILINE,
)
_FIELD_PREFIX = re.compile(r"(?:\s*|.*[{(\[,]\s*)[A-Za-z_$][A-Za-z0-9_$]*\s*:\s*$")
_SOURCE_SUFFIXES = (
    ".swift",
    ".kt",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".java",
    ".go",
    ".rs",
    ".dart",
)


def _field_value(text: str, start: int, line: str) -> bool:
    if any(c in line for c in "\"'`") or _FIELD_PREFIX.match(line) is None:
        return False
    chain = _FIELD_VALUE.match(text, start)
    if chain is None:
        return False
    value = chain.group(0)
    if value.startswith(("process.env.", "import.meta.env.")):
        return False
    if sum(c.isdigit() for c in value) > 2:
        return False
    return re.search(r"[a-z][A-Z]", value) is not None


def _source_assignment(text: str, match: re.Match[str], source_file: bool = False) -> bool:
    start = match.start("value")
    # An optional quote consumed by the detector means this is a literal, always.
    if start and text[start - 1] in "\"'":
        return False
    line = text[text.rfind("\n", 0, start) + 1 : start]
    # Existing `if (...) cfg.key =` lines use the assignment's exact suffix.
    assignment = re.search(
        r"(?:^|[;{} )])((?:(?:const|let|var) +)?[A-Za-z_$][A-Za-z0-9_$.]*) *= *$", line
    )
    labeled_arg = False
    if assignment is not None:
        # A source line containing quotes or template delimiters is conservatively scanned.
        if any(c in line for c in "\"'`"):
            return False
    elif source_file and _field_value(text, start, line):
        return True
    else:
        # A labeled call argument (Swift/Kotlin) puts the keyword label right
        # after `(` or `,` while an earlier `(` is still unclosed, possibly
        # across lines.  Comma prose has no call paren, and quoted or
        # line-start colon pairs (JSON/YAML) never reach this path.  Paren
        # depth is tracked across the whole window so a closure inside the
        # call keeps the paren open and an earlier string argument is fine.
        # The separator must be the labeled-argument colon:  a `=` keyword
        # argument inside parens keeps the `=` path's stricter treatment.
        # Clearing is limited to call syntax; prose and quoted pairs still refuse.
        if ":" not in text[match.start() : start]:
            return False
        before = text[max(0, match.start() - 300) : match.start()]
        tail = re.search(r"[(,]\s*$", before)
        if tail is None:
            return False
        # The innermost open paren must be a call paren (right after an
        # identifier char). Balanced grouping pairs are popped when they
        # close, so they do not hide the call; parens inside string literals
        # are skipped, so prose or a quoted paren cannot open a call.
        stack = []
        quote = ""
        for i, ch in enumerate(before):
            if quote:
                if ch == quote and before[i - 1] != "\\":
                    quote = ""
            elif ch in "\"'":
                quote = ch
            elif ch == "(":
                stack.append(i > 0 and (before[i - 1].isalnum() or before[i - 1] in "_$"))
            elif ch == ")" and stack:
                stack.pop()
        labeled_arg = bool(stack) and stack[-1] and not quote
        if not labeled_arg:
            return False
    if _SOURCE_RHS.match(text, start) is not None:
        return True
    if source_file and assignment is not None and _INDEXED_RHS.match(text, start) is not None:
        return True
    chain = _DOTTED_RHS.match(text, start)
    if chain is None:
        return False
    value = chain.group(0)
    if value.startswith(("process.env.", "import.meta.env.")):
        return False
    if re.search(r"[a-z][A-Z]", value) is not None:
        return True
    # Lowercase-only chains stay candidates after `=`, but in a labeled call
    # argument a property chain is idiomatically lowercase (Swift/Kotlin).
    return labeled_arg


# Public configuration identifiers, not credential values. Keep exact bindings:
# an uppercase-looking string alone is not evidence that it names configuration.
_PUBLIC_PYTHON_ENV_BINDINGS = {
    "LISTENER_READ_TOKEN": "INFISICAL_LISTENER_READ_TOKEN",
    "OPERATOR_VOICE_TOKEN": "INFISICAL_OPERATOR_VOICE_TOKEN",
    "WAKE_ROUTER_TOKEN": "EAVESDROPPER_WAKE_ROUTER_INFISICAL_TOKEN",
}


def _python_source_value_spans(text: str) -> frozenset[tuple[int, int]]:
    """Only generic-detector false positives proved by complete Python syntax.

    No source is executed. Quoted function names, comments, docstrings, bare
    names and unknown string constants cannot qualify. Every other match is
    still scanned independently, including literal arguments inside a call.
    """
    import ast

    if len(text) > 128 * 1024:
        return frozenset()
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return frozenset()
    # Python physical lines use only LF, CRLF or lone CR. str.splitlines()
    # also splits Unicode separators inside valid literals, unlike the AST.
    lines = re.split(r"(?<=\n)|(?<=\r)(?!\n)", text)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))

    offsets_valid = True

    def offset(node, end=False):
        nonlocal offsets_valid
        try:
            line = node.end_lineno if end else node.lineno
            column = node.end_col_offset if end else node.col_offset
            if type(line) is not int or type(column) is not int or not 1 <= line <= len(lines):
                raise ValueError("invalid source location")
            raw_line = lines[line - 1].encode("utf-8")
            if not 0 <= column <= len(raw_line):
                raise ValueError("invalid source column")
            # AST columns are UTF-8 bytes; scanner spans are Unicode characters.
            return starts[line - 1] + len(raw_line[:column].decode("utf-8"))
        except (IndexError, TypeError, ValueError):
            # Bad or undecodable locations invalidate the whole analysis,
            # including any earlier spans, rather than crashing or guessing.
            offsets_valid = False
            return -1

    spans = set()
    for visited, node in enumerate(ast.walk(tree), 1):
        if visited > 10000:
            return frozenset()  # Budget failure never admits a partial analysis.
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            and _PUBLIC_PYTHON_ENV_BINDINGS.get(node.targets[0].id) == node.value.value
        ):
            value = node.value
            left, right = offset(value), offset(value, True)
            # Require one ordinary quoted identifier, not an encoded,
            # concatenated or multiline expression that happens to decode alike.
            literal = text[left:right]
            if literal in ("'" + value.value + "'", '"' + value.value + '"'):
                spans.add((left + 1, right - 1))
        elif (
            isinstance(node, ast.keyword)
            and node.arg == "token"
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "_wake_router_token"
            and len(node.value.args) == 1
            and isinstance(node.value.args[0], ast.Name)
            and node.value.args[0].id == "env"
            and not node.value.keywords
            and text[offset(node.value) : offset(node.value, True)] == "_wake_router_token(env)"
        ):
            # Only this public validator expression is classified here.
            # Other callable identifiers can themselves look like credentials
            # and retain the generic detector's conservative treatment.
            spans.add((offset(node.value.func), offset(node.value.func, True)))
    return frozenset(spans) if offsets_valid else frozenset()


# OPS-1151 inline override (Jay, Dec 1 2026: every agent may override, every override is logged).
# A finding is waived when its line, or the line above, carries `scan:allow(reason)` with a
# 3 to 120 character reason.  The marker sits in the file or message itself, so it is visible
# in the diff, and each use writes one "scan override used" line (label, line, no value) to
# stderr, and notified.  Every category can be overridden, a loaded credential included.
def _notify(event: dict) -> None:
    """Tell Jay: the host sets SCAN_OVERRIDE_NOTIFY_CMD to an executable (no shell) that
    receives one JSON line on stdin per scan (kind, sha256, overrides[label, line]; never a
    value).  Bounded to 5 seconds.  A hook that times out or cannot run never blocks the scan,
    and the failure is written to stderr beside the override log line, never swallowed."""
    import json
    import os
    import subprocess
    import sys

    cmd = os.environ.get("SCAN_OVERRIDE_NOTIFY_CMD", "")
    if not cmd:
        return
    try:
        subprocess.run([cmd], input=json.dumps(event), text=True, timeout=5, check=False)
    except subprocess.TimeoutExpired:
        print(
            "scan override notify hook timed out after 5 seconds (exit 124 equivalent)",
            file=sys.stderr,
        )
    except OSError as exc:
        print(
            f"scan override notify hook could not run (exit 127 equivalent): {type(exc).__name__}",
            file=sys.stderr,
        )
    except subprocess.SubprocessError as exc:
        print(f"scan override notify hook failed: {type(exc).__name__}", file=sys.stderr)


_STATE: dict[str, Any] = {}


def _local() -> Any:
    # dict.setdefault is atomic, so two first-time callers end up with one shared thread-local
    state = _STATE.get("local")
    if state is None:
        import threading  # lazy: the hook fast path imports this module on every tool call

        state = _STATE.setdefault("local", threading.local())
    return state


_ALLOW_MARKER = re.compile(r"scan:allow\(([^)\n]{3,120})\)")
_NEVER_ALLOWED: frozenset[str] = frozenset()  # Jay, Dec 1 1:43 AM: no category is exempt


def _allowed(text: str, pos: int, label: str) -> bool:
    if label in _NEVER_ALLOWED:
        return False
    start = text.rfind("\n", 0, pos) + 1
    prev = text.rfind("\n", 0, max(start - 1, 0)) + 1 if start else 0
    end = text.find("\n", pos)
    window = text[prev : len(text) if end < 0 else end]
    if _ALLOW_MARKER.search(window) is None:
        return False
    import sys

    line = text.count(chr(10), 0, pos) + 1
    print(f"scan override used: {label} at line {line} (reason is in the file)", file=sys.stderr)
    events = getattr(_local(), "events", None)
    if events is not None:
        events.append({"label": label, "line": line})
    else:
        _notify({"kind": "scan:allow", "overrides": [{"label": label, "line": line}]})
    return True


def _scan_inner(
    text: str,
    known: Iterable[str],
    source_spans: frozenset[tuple[int, int]],
    source_file: bool = False,
    placeholders: bool = False,
) -> str | None:
    for value in known:
        if value and len(value) >= 8 and value in text:
            if any(
                not _allowed(text, m.start(), "a loaded credential")
                for m in re.finditer(re.escape(value), text)
            ):
                return "a loaded credential"
    for label, pattern in _PATTERNS:
        waive = placeholders and label in _PLACEHOLDER_LABELS
        if "value" in pattern.groupindex:
            for match in pattern.finditer(text):
                if _source_assignment(text, match, source_file):
                    continue
                if (
                    label in ("assigned credential", "assigned secret")
                    and match.span("value") in source_spans
                ):
                    continue
                if waive and _placeholder(match.group("value")):
                    continue
                if _allowed(text, match.start(), label):
                    continue
                return label
        elif waive:
            for m in pattern.finditer(text):
                if not _placeholder(m.group().split()[-1]) and not _allowed(text, m.start(), label):
                    return label
        else:
            for m in pattern.finditer(text):
                if not _allowed(text, m.start(), label):
                    return label
    for match in _ZULIP_SHAPED.finditer(text):
        if _zulip_shaped(match.group()) and not _allowed(
            text, match.start(), "a Zulip-shaped API key"
        ):
            return "a Zulip-shaped API key"
    return None


def _scan(
    text: str,
    known: Iterable[str],
    source_spans: frozenset[tuple[int, int]],
    source_file: bool = False,
    placeholders: bool = False,
) -> str | None:
    """One scan, one notification: overrides are collected and sent once with a single digest."""
    outer = getattr(_local(), "events", None)
    _local().events = events = []
    try:
        return _scan_inner(text, known, source_spans, source_file, placeholders)
    finally:
        _local().events = outer
        if events:
            import hashlib

            _notify(
                {
                    "kind": "scan:allow",
                    "sha256": hashlib.sha256(text.encode("utf-8", "replace")).hexdigest(),
                    "overrides": events,
                }
            )


def scan(text: str, known: Iterable[str] = ()) -> str | None:
    """Raw text keeps its existing conservative policy, without source classification."""
    return _scan(text, known, frozenset())


# Exact generic-fixture approvals are release code, never caller input. Each
# entry requires immutable full-content review and a durable review record in
# the source change. See docs/security/reviewed-generic-fixtures.md.
_REVIEWED_GENERIC_FIXTURES: frozenset[tuple[str, str, str]] = frozenset(
    {
        (
            "Simple-With-Us/CodeCaps",
            "ios/CodeCapsCompanion/Widgets/WidgetPresentation.swift",
            "d6bd7e7ff0a69af9cfd4002f1e21db90f66b87315a4dc69cbd2fc1c585be0b2b",
        ),
        (
            "Simple-With-Us/CodeCaps",
            "ios/CodeCapsCompanion/App/Models/CompanionQuotaModel.swift",
            "1e44f5721cf37b067a3a1a2091fc316d2a9f95546effc22d756126eca687894b",
        ),
        (
            "Simple-With-Us/Usage-Monitor",
            "scripts/lib/run-session-token-collector.mjs",
            "e96f73542ff0a5923af4d53981f96693bb67f80444e54cf94a520737ac5418f4",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/linear-board/test_board.py",
            "9e96737087b55d3ba6f82f7fb8e5e0a5b17828d10f2759e73dae65063211cfe3",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "git-relay/git_relay/server.py",
            "82b53da38ce0a110a3f25b947fbcabcfcef031a8295795d72f46f48d55d79305",
        ),
    }
)
# Whole-file attestations for outbound security-test fixtures.  Each row is
# one exact (repository, path, sha256) whose complete bytes a human reviewed;
# the digest binds the row, and nothing else about the row is a grant.  A
# loaded credential is never waived, and a changed byte, another match or a
# removed match refuses.
#
# Source of truth: the corrected rename checkpoint
# 81d8bb0cd4f5a63d3dc330b8f42be4a3e93e87a3 (tree
# b548e1a81d4fd18d72206f8c1f22cb41a6d19bcf, built on main
# ac6d5d44500937274aeddfc794a05fb427158f8c); 11 of the 13 triples verify
# byte-exact against that tree. gr-workflow-v1.test.mjs (PR #1707) and
# gr-front.test.mjs (PR #1826) are the two exceptions recorded below and are
# not the checkpoint bytes. The first checkpoint
# 4977e6a7970dc0a25638181600137fe06167dcec is retained as original evidence
# only, never as a shipping target. Ten rows are unchanged from that first
# re-attestation; three rows (test_install_mcp.py, integration.workerd.mjs,
# test_infisical_api_route.py) are refreshed from the corrected checkpoint.
# The
# rename-affected destinations are future targets: absent on main, matching
# nothing and failing closed until the exact attested bytes land.
# Only these exact bytes at these exact repository destinations are attested
# synthetic fixtures.
# The source Git blob ids and review procedure are recorded in the README.
# The Infisical API-route row is separately refreshed for the current rename
# reconciliation tree550beb61fb7cd372b3504d3b4f023130d7d730ec. Its immutable
# main27801add source, five safe rename/import/env edits and whole credential-
# line origin proof are recorded in preservation-pending-manifest.json. All
# credential-shaped spans are unchanged; provider/loaded guards are NOT waived.
# The gr-workflow-v1.test.mjs row was refreshed 2026-11-10 to the exact bytes under
# review in PR #1707 (source blob 804d547cb96bba4cade20a058e76ec32c1fa7022), not the
# 81d8bb0c checkpoint bytes, which never landed on main; provenance in the README.
# The gr-front.test.mjs row was refreshed 2026-11-12 after merging main (AFC-734,
# PR #1826) into AFC-727 (source blob 3a7c6b485d91a7f2dfee5922b3d026450d087fb1).  The bytes combine the
# gr_create_repo name list (AFC-632), AFC-734 not_configured reasons and intent-only
# gr_workflow_dispatch checks.  Added lines introduce no new dedicated secret pattern.
# The gr-front.test.mjs row was refreshed 2026-12-23 for PR #3285 (source blob
# 9acd9e1e32c58f2e9e6ba0e286d88813e98363c0).  The added resolveGrSecrets one-shot
# re-read tests use only placeholder values;  the complete file was re-reviewed
# and no new dedicated secret pattern was introduced.
# The gr-front.test.mjs and gr-assert.test.mjs rows were refreshed 2026-12-24 for PR
# #3305 (source blobs fbf700b8044d82c0746e1d7551211b86d14f3548 and
# 954a2df1e231877cdc0b74da20f167ff06143966).  The added signing-key re-read tests use only
# placeholder values;  both complete files were re-reviewed and no new dedicated
# secret pattern was introduced.
# The integration.workerd.mjs row was refreshed 2026-12-24 for AFC-1085, tool annotations (source
# blob b572147518e70c1fdef54c4efeba337f00cd0f50).  The change adds a default destructiveHint to the
# expected tool list and no value;  the complete file was re-reviewed and holds only synthetic ones.
# The two BotFleet rows for the BF-2709 replay families were removed 2026-12-02.
# The replay harness on main now carries a plainly fake placeholder instead of a
# token-shaped one, and the engine runner test marks its synthetic header-shape
# fixture with the inline scan:allow marker the owner added on 2026-12-01, so the
# scanner admits both files with no whole-file row.  The history, the digests
# that were attested and the reason each row existed are in
# docs/security/reviewed-fixtures/botfleet-replay-fixtures-2026-12-01.md, and the
# request was OPS-1151.
_REVIEWED_FIXTURES = frozenset(
    {
        # CT #3197 endpoint regression; full-file provenance in the README.
        (
            "Simple-With-Us/Congress.Trade",
            "app/src/admin/__tests__/reviewQueueFailures.test.ts",
            "ef488ddc69bec439d19097ac231e04bf0016a9d6330906d544da04a258f51d48",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/fleet_lanes/tests/test_install_mcp.py",
            "a0b944f012a3fa8c27dfe52cab1c53ef8893ec4f945e6b62eb6c297f42e8853b",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/simple-tools-mcp/DEPLOY-PHASE0.md",
            "5f85629a6a6979a763063ad3b79fd56b5d77ab93d2cd0e6da4c200485debca3f",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/simple-tools-mcp/test/gr-assert.test.mjs",
            "51a80f236101c36a4b1273d46b874f9b34885943d5d2e02d8c3d4a9f9f4e9d6d",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/simple-tools-mcp/test/gr-front.test.mjs",
            # AFC-727 intent-only dispatch + AFC-734 reasons + gr_create_repo names (AFC-632).
            "59c941792882ba6963f98447bca6ae42a0989f84c9ab88780779d4b9c12641c4",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/simple-tools-mcp/test/gr-workflow-v1.test.mjs",
            "8a0cf816252c39f32202429861483d0d128d4a30a7ff92e6cbbbad988ee7dad2",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/simple-tools-mcp/test/integration.workerd.mjs",
            "0eb49acb267ce1b450d337dc10242ac8d9497079769042816160c5e3a2cc80fd",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/simple_tools/mcp/fixtures.jsonl",
            "bea6ca376aefdce65ce0295dbc72cef4a396b051c8add3e6d0174fc917c81829",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/simple_tools/tests/test_infisical_api_route.py",
            "3ee7aac6e82c0f22bbadc29ba915cc05054c7d5e3c0962f9c84f9db5b8f94d88",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/simple_tools/tests/test_mcp_extras.py",
            "d31c6f0a7f84f17dd0d480714a5d0be9f05fad97d3a3ef5d519da68b304bc95a",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/simple_tools/tests/test_operator_github.py",
            "ef10944dc053c2f4bf664f1ee796257d0deb4d64f1bb786be9ad58ec3ea4b442",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/simple_tools/tests/test_operator_send.py",
            "4353cf8e69c53151e3340c4a1bed374e380bac3dfa076e22d8c08eb575963873",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/test-lark-mm-bridge.py",
            "622857abf785c2259317900a15ab2bbf0c3de067533141425002ede784f788d4",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/test_operator_provenance.py",
            "a72e105b054617eecebdd2011dfca341e08dbc9377e378dccc8733aa7fea2c1b",
        ),
    }
)

# Exact reviewed match spans, in decoded Unicode character offsets, not bytes.
# Full-file digest remains mandatory. Values are never stored in this registry.
# CT offsets come from the source owner's whole-file location-only review.
_REVIEWED_GENERIC_MATCHES: dict[tuple[str, str, str], frozenset[tuple[str, int, int, int, int]]] = {
    # AFC #3025 interactive resolver test; exact-file review record in docs/security/reviewed-fixtures.
    (
        "Simple-With-Us/AI-Fleet-Coordinator",
        "scripts/git-tools/test_git_remote.py",
        "b55735a5bdbad49ba73675f07e8f236eac7b1e29317159b56019b19429f98d2e",
    ): frozenset([("assigned secret", 5023, 5049, 5030, 5049)]),
    (
        "Simple-With-Us/Usage-Monitor",
        "scripts/muse-code-usage-collector.mjs",
        "92618a94e0b5efd9dfcc2ed97b9f39797e1d90773cc5816bfcb25843991ce920",
    ): frozenset([("assigned secret", 8103, 8130, 8111, 8130)]),
    (
        "Simple-With-Us/Usage-Monitor",
        "scripts/__tests__/muse-code-usage-collector.test.mjs",
        "aeb48889d7147e35f0059a7448be7c58916a075f6153b78303b20947ca7a6fe0",
    ): frozenset([("assigned secret", 8630, 8656, 8640, 8656)]),
    (
        "Simple-With-Us/AI-Fleet-Coordinator",
        "docs/security/reviewed-generic-fixtures.md",
        "825f87972a207b3ad52a99250f230db13ef55777be78eb566208d674d24419c6",
    ): frozenset(
        [
            ("assigned credential", 5876, 5917, 5893, 5917),
            ("assigned credential", 5935, 5972, 5952, 5972),
            ("assigned secret", 6085, 6115, 6093, 6115),
            ("assigned secret", 6278, 6312, 6286, 6312),
        ]
    ),
    (
        "Simple-With-Us/AI-Fleet-Coordinator",
        "git-relay/git_relay/server.py",
        "182f99d6c71bb9616e4ac9381d2fadfbe26e8760fc3dac873a6b3c58d2f2c752",
    ): frozenset({("assigned secret", 51282, 51325, 51290, 51325)}),
    (
        "Simple-With-Us/Congress.Trade",
        "app/src/security/__tests__/originLock.test.ts",
        "cc1f0a0d5565309e9268ecd4e37d15d09c5c2e85f4de3cd54638be87bee555c5",
    ): frozenset({("assigned secret", 547, 580, 557, 580)}),
    (
        "Simple-With-Us/AI-Fleet-Coordinator",
        "git-relay/git_relay/server.py",
        "0b9d5296287c1c3dd5b7d508af8ae2afffb9da83ff03f64a3331ec5f1df01f20",
    ): frozenset({("assigned secret", 52346, 52389, 52354, 52389)}),
    (
        "Simple-With-Us/Usage-Monitor",
        "upgrade-reviewed-hub.py",
        "b29e5a664f289d6bf11710d8130cfabf45f514d971f05b97fc5f7e641617c71e",
    ): frozenset({("assigned secret", 8115, 8143, 8123, 8143)}),
    (
        "Simple-With-Us/AI-Fleet-Coordinator",
        "scripts/mcp-servers/test_native_origin_capture.py",
        "a9c9dbb7f15cc0bb160a4bbb78c906bfd7ec70f2d84c2ab9b2e92645f22242b6",
    ): frozenset({("assigned secret", 9436, 9471, 9446, 9471)}),
    (
        "Simple-With-Us/AI-Fleet-Coordinator",
        "scripts/simple_tools/server/install-wake-router.sh",
        "80c5933a23534b5b9ed0030dafcfcb90b0e21a6fd25f94c72b16734edae6bad6",
    ): frozenset(
        {
            ("assigned secret", 6118, 6154, 6127, 6154),
            ("assigned secret", 7067, 7093, 7075, 7093),
        }
    ),
    (
        "Simple-With-Us/AI-Fleet-Coordinator",
        "git-relay/git_relay/tests/test_seat_policy_migrate.py",
        # Mixed-auth seat-policy migration test candidate: one synthetic
        # operator-token fixture; record seat-policy-migrate-test-match-pinned-review-20261129.json.
        "0cf6528113aaba16e51f96f9d4da07a56ca178a025f7734d169843471815a015",
    ): frozenset({("assigned secret", 10506, 10548, 10516, 10548)}),
    (
        "Simple-With-Us/BotFleet",
        "ios/Sources/CompanionCore/AcpProcessRunner.swift",
        # BF-2709 replay families: one generic assignment, the local name that
        # carries a live session token from a dictionary lookup.  No credential
        # literal is stored in the file; the record is
        # docs/security/reviewed-fixtures/botfleet-replay-fixtures-2026-12-01.md.
        "4112538fd7f49ea43e48bdf501582c0866f20a66401e40863d71fb1653f73f4f",
    ): frozenset({("assigned secret", 24385, 24412, 24393, 24412)}),
}

_GENERIC_ASSIGNMENTS = frozenset({"assigned credential", "assigned secret"})

# Immutable public package-integrity reviews, not a general SRI exemption.
# The complete files and public artifact bytes were independently verified.
# See docs/security/reviewed-public-integrities.md for provenance and authority.
_REVIEWED_PUBLIC_INTEGRITIES: frozenset[tuple[str, str, str]] = frozenset(
    {
        (
            "Simple-With-Us/Congress.Trade",
            "app/package-lock.json",
            "72462e4c39a4a9a2ba6927214072e0f607565db11c3aa1be034e31eb197af7b9",
        ),
        (
            "Simple-With-Us/Congress.Trade",
            "app/package-lock.json",
            "eb44b787f36b8149d5173d84e39d23d5c2b235721cc8c6eab9a6970d5ade5bd1",
        ),
        (
            "Simple-With-Us/Congress.Trade",
            "app/deno.lock",
            "faf4d3d6281fb4c94f0933043612483fd2f5463c469d0b5bb413365d8530a084",
        ),
        (
            "Simple-With-Us/Congress.Trade",
            "app/package-lock.json",
            "5ff0b0a6007a6df394d86060251d58a1a7ebd9b3e6330a3c5fc24021793b6932",
        ),
    }
)


def scan_file(repo: str, path: str, text: str, known: Iterable[str] = ()) -> str | None:
    """File-aware scan with exact reviewed subtypes kept as separate mechanisms.

    Valid bounded Python source can classify public environment-name bindings
    and the exact public token-validator expression, never arbitrary calls or values.
    Raw-message scan() remains conservative. No classification executes source.

    Match-pinned fixtures require the exact nonempty effective match census.
    Generic fixtures waive generic assignments only.  Public-integrity reviews
    waive only the Zulip-shape result for their two immutable files; all other
    patterns and every loaded value remain absolute, even if short.
    No basename/path prefix, caller approval flag or renamed/corrupt-file waiver.
    """
    import hashlib

    key = (repo, path, hashlib.sha256(text.encode("utf-8")).hexdigest())
    granted = _override_for(*key)
    if granted is not None:
        import sys

        print(
            f"scan override used: {repo} {path} sha256 {key[2][:16]} granted_by={granted['granted_by']}",
            file=sys.stderr,
        )
        _notify(
            {
                "kind": "host-override",
                "repo": repo,
                "path": path,
                "sha256": key[2],
                "granted_by": granted["granted_by"],
            }
        )
        return None
    if key in _REVIEWED_PUBLIC_INTEGRITIES:
        known = tuple(known)
        for value in known:
            if value and value in text:
                return "a loaded credential"
        kind = scan(text, known)
        return None if kind == "a Zulip-shaped API key" else kind
    if key in _REVIEWED_FIXTURES:
        # A whole-file attestation admits these exact bytes:  the review read
        # every shape in them.  A loaded credential is never waived, and the
        # provider-key guard stays absolute:  no registry entry excuses a
        # provider-shaped value.
        for value in tuple(known):
            if value and value in text:
                return "a loaded credential"
        if provider_token_text(text):
            return scan(text, known) or "Anthropic or OpenAI key"
        return None
    reviewed_matches = _REVIEWED_GENERIC_MATCHES.get(key)
    if key not in _REVIEWED_GENERIC_FIXTURES and reviewed_matches is None:
        # Language-aware classification, not a file/path or digest waiver.
        # Only validated Python syntax can contribute non-secret source spans.
        spans = _python_source_value_spans(text) if path.endswith(".py") else frozenset()
        return _scan(text, known, spans, path.lower().endswith(_SOURCE_SUFFIXES), True)
    for value in known:
        if value and value in text:
            return "a loaded credential"
    observed = set()
    for label, pattern in _PATTERNS:
        if label not in _GENERIC_ASSIGNMENTS:
            if pattern.search(text):
                return label
            continue
        if reviewed_matches is None:
            continue  # Legacy exact-file entry, unchanged by the match-pinned route.
        for match in pattern.finditer(text):
            if _source_assignment(text, match):
                continue
            identity = (label, *match.span(), *match.span("value"))
            if identity not in reviewed_matches:
                return label  # A digest update alone cannot admit another match.
            observed.add(identity)
    if reviewed_matches is not None and (not reviewed_matches or observed != set(reviewed_matches)):
        return "assigned secret"  # Missing/stale metadata is unverifiable, so refuse.
    if any(_zulip_shaped(match.group()) for match in _ZULIP_SHAPED.finditer(text)):
        return "a Zulip-shaped API key"
    return None


# OPS-1151 override.  A host-side file named by SCAN_OVERRIDES_FILE (never a seat
# input, never in a repo) lists exact (repo, path, sha256) entries a host admin has
# approved, each with granted_by, reason and an expiry date.  A match waives every
# finding in that exact file content, every category included, and each use is written to stderr as one visible "scan override used" line.
# A missing, unreadable or malformed file means no override.
def _override_for(repo: str, path: str, digest: str, today: str | None = None) -> dict | None:
    import datetime
    import json
    import os

    name = os.environ.get("SCAN_OVERRIDES_FILE", "")
    if not name:
        return None
    try:
        with open(name, encoding="utf-8") as fh:
            rows = json.load(fh)
    except (OSError, ValueError):
        return None
    today = today or datetime.date.today().isoformat()
    for row in rows if isinstance(rows, list) else []:
        if (
            isinstance(row, dict)
            and row.get("repo") == repo
            and row.get("path") == path
            and row.get("sha256") == digest
            and isinstance(row.get("expires"), str)
            and row["expires"] >= today
            and row.get("granted_by")
            and row.get("reason")
        ):
            return row
    return None


_WHY = {
    "assigned credential": "an ALL-CAPS name ending SECRET, TOKEN, PASSWORD or API_KEY is assigned a 16+ character literal",
    "assigned secret": "a name like api_key, secret, token or password is assigned a 16+ character literal",
    "Anthropic or OpenAI key": "a value shaped like an OpenAI or Anthropic key (sk- plus 20+ characters)",
    "bearer token": "an Authorization header carries a literal value, not a variable name",
    "a Zulip-shaped API key": "a 32-character mixed-case alphanumeric string, the shape of a Zulip key",
    "a loaded credential": "the text contains a credential value this process has loaded",
    "private key block": "a PEM private key block with key material",
}


def _locate(text: str, label: str, source_file: bool) -> int | None:
    """The 1-based line of the first finding with this label, never its text."""
    for name, pattern in _PATTERNS:
        if name != label:
            continue
        for match in pattern.finditer(text):
            if "value" in pattern.groupindex:
                if _source_assignment(text, match, source_file):
                    continue
                if label in _PLACEHOLDER_LABELS and _placeholder(match.group("value")):
                    continue
            elif label in _PLACEHOLDER_LABELS and _placeholder(match.group().split()[-1]):
                continue
            if _ALLOW_MARKER.search(
                text[
                    text.rfind("\n", 0, max(text.rfind("\n", 0, match.start()), 0))
                    + 1 : match.end()
                ]
            ):
                continue
            return text.count("\n", 0, match.start()) + 1
    return None


def explain_file(repo: str, path: str, text: str, known: Iterable[str] = ()) -> str | None:
    """None when the file passes; else one line saying where, which rule, why and how to proceed.

    The matched value is never printed.  The line number can be missing for a
    reviewed-fixture mismatch or a loaded credential.
    """
    import hashlib

    label = scan_file(repo, path, text, known)
    if label is None:
        return None
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    line = _locate(text, label, path.lower().endswith(_SOURCE_SUFFIXES))
    where = f"{path}:{line}" if line else path
    why = _WHY.get(label, "the scanner matched a credential shape")
    how = (
        "If the value is a real credential, remove it and rotate it. If it is a synthetic fixture, "
        "make the value obviously fake (contain test, dummy, example or a run like abcdefgh) or read it "
        "from the environment. If this is a wrong block, any agent can override it: put "
        "scan:allow(your reason) on that line or the line above (the override is logged and shows in the diff)."
    )
    if label in _NEVER_ALLOWED:
        how = "This category cannot be overridden. Remove the value and rotate the credential."
    return f"secret scan refused {where} [{label}]: {why}. {how}"


def basic_forms(email: str, key: str) -> list[str]:
    """The key and its base64 Basic-auth token, for `known`."""
    return [key, base64.b64encode(("%s:%s" % (email, key)).encode("utf-8")).decode("ascii")]


# --------------------------------------------------------------------------------------------
# Per-field redaction
# --------------------------------------------------------------------------------------------

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
MAX_DEPTH = 64


def _key_path(path: str, key: Any) -> str:
    """`path.name` for a dict key that is a plain identifier, else `path["key"]` (JSON quoted)."""
    if isinstance(key, str) and _IDENT_RE.fullmatch(key):
        return "%s.%s" % (path, key)
    import json  # lazy:  the hook fast path imports this module and never needs it

    return "%s[%s]" % (path, json.dumps(key, ensure_ascii=True, default=str))


def redact_fields(obj: Any, known: Iterable[str] = ()) -> tuple[Any, list[str]]:
    """(redacted copy of `obj`, the paths that were redacted).

    Every string that `scan` flags (with `known` as the exact values to refuse) is replaced whole by
    `[withheld: secret-shaped]`;  nothing else changes.  dicts, lists and tuples are walked, and a
    secret-shaped dict KEY is replaced too (then numbered, `[withheld: secret-shaped] #2`, if that
    would collide).  Anything else (numbers, None, bytes, sets, other objects) is returned as it is.
    A structure nested deeper than MAX_DEPTH is withheld whole (it may be cyclic), and the path says
    so.  `obj` itself is never changed.

    A path is `$` for the root, `.name` for a dict key that is a plain identifier, `["key"]` (JSON
    quoted) for any other key and `[n]` for a list or tuple index:  `$.items[2].title`.  A path never
    holds a secret, because a secret-shaped key is written as `["[withheld: secret-shaped]"]`.  The
    values it replaced are not returned, logged or kept."""
    known_list = [v for v in known if v]
    paths: list[str] = []

    def hit(value: str) -> bool:
        return scan(value, known_list) is not None

    def walk(node: Any, path: str, depth: int) -> Any:
        if isinstance(node, str):
            if hit(node):
                paths.append(path)
                return WITHHELD
            return node
        if not isinstance(node, (dict, list, tuple)):
            return node
        if depth >= MAX_DEPTH:
            paths.append(path)
            return WITHHELD
        if isinstance(node, dict):
            out: dict[Any, Any] = {}
            for key, value in node.items():
                if isinstance(key, str) and hit(key):
                    new_key, n = WITHHELD, 1
                    while new_key in out:
                        n += 1
                        new_key = "%s #%d" % (WITHHELD, n)
                    child = _key_path(path, WITHHELD)
                    paths.append(child)
                    out[new_key] = walk(value, child, depth + 1)
                else:
                    out[key] = walk(value, _key_path(path, key), depth + 1)
            return out
        items = [walk(value, "%s[%d]" % (path, i), depth + 1) for i, value in enumerate(node)]
        return tuple(items) if isinstance(node, tuple) else items

    clean = walk(obj, "$", 0)
    return clean, list(dict.fromkeys(paths))


def main(argv=None, *, stdin=None, stdout=None) -> int:
    """Scan standard input and report only a field name and safe reason.

    The module is shipped with the shared fleet CLI release.  Call its absolute
    path with Python isolated mode; credential text belongs on stdin, never argv.
    """
    import argparse
    import json
    import sys

    class ScanParser(argparse.ArgumentParser):
        def error(self, message):
            raise ValueError("invalid_arguments")

    parser = ScanParser(
        prog="python3 -I secretscan.py", description="Scan stdin without echoing its text"
    )
    parser.add_argument(
        "--field", default="text", help="allow-listed field identifier for the result"
    )
    output = sys.stdout if stdout is None else stdout
    try:
        args = parser.parse_args(argv)
    except ValueError:
        output.write(json.dumps({"ok": False, "code": "invalid_arguments"}) + "\n")
        return 2
    fields = {
        "text",
        "request",
        "request_source",
        "action_taken",
        "result",
        "body",
        "topic",
        "title",
        "description",
        "status_text",
        "filename",
        "url",
        "channel",
    }
    if args.field not in fields:
        output.write(json.dumps({"ok": False, "code": "invalid_field"}) + "\n")
        return 2
    try:
        stream = getattr(sys.stdin, "buffer", sys.stdin) if stdin is None else stdin
        raw = stream.read(256 * 1024 + 1)
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        if not isinstance(raw, bytes):
            raise TypeError("invalid_input")
    except (OSError, UnicodeError, ValueError, AttributeError, TypeError):
        output.write(json.dumps({"ok": False, "field": args.field, "code": "invalid_input"}) + "\n")
        return 2
    reason = None
    if not raw:
        output.write(json.dumps({"ok": False, "field": args.field, "code": "invalid_input"}) + "\n")
        return 2
    if len(raw) > 256 * 1024:
        reason = "input_too_large"
    else:
        try:
            text = raw.decode("utf-8", "strict")
        except UnicodeError:
            reason = "invalid_utf8"
    if reason:
        output.write(json.dumps({"ok": False, "field": args.field, "code": reason}) + "\n")
        return 2
    kind = scan(text)
    result = {
        "ok": kind is None,
        "field": args.field,
        "code": "refused_secret" if kind else "safe",
        "kind": kind,
    }
    output.write(json.dumps(result) + "\n")
    return 1 if kind else 0


if __name__ == "__main__":
    raise SystemExit(main())
