"""Exact-byte edits with server-fetched provenance, never caller attestations.

Residual risk: existing generic assignment matches stay present at the same path.
Dedicated token shapes and loaded values are refused even in unchanged base bytes.
"""

from __future__ import annotations

import contextlib
import hashlib
from array import array

from . import patch_secretscan

MAX_BYTES = 2 * 1024 * 1024
GENERIC = frozenset({"assigned credential", "assigned secret"})


def _scanner():
    return patch_secretscan


@contextlib.contextmanager
def _one_notice(scanner, text: str):
    """One patch, one notification: scan:allow overrides used while checking text are
    collected and sent once, the way the scanner's own entry points do."""
    state = scanner._local()
    outer = getattr(state, "events", None)
    state.events = events = []
    try:
        yield
    finally:
        state.events = outer
        if events:
            scanner._notify(
                {
                    "kind": "scan:allow",
                    "sha256": hashlib.sha256(text.encode("utf-8", "replace")).hexdigest(),
                    "overrides": list({(e["label"], e["line"]): e for e in events}.values()),
                }
            )


@contextlib.contextmanager
def _quiet(scanner):
    """Base-side override uses are not notified on their own: the result scan reads every
    unchanged base line again, so its single notice covers them (one patch, one notice)."""
    state = scanner._local()
    outer = getattr(state, "events", None)
    state.events = []
    try:
        yield
    finally:
        state.events = outer


def _unallowed(scanner, text: str, pattern, label: str) -> bool:
    """True when pattern matches text somewhere no scan:allow(reason) waives (OPS-1130:
    the same inline override, on the match's line or the line above, that the whole-file
    scanner and the outbound-text scanner honor)."""
    return any(not scanner._allowed(text, m.start(), label) for m in pattern.finditer(text))


def apply_patch(base: bytes, edits: list[dict], known=()) -> bytes:
    """Offsets are UTF-8 BYTES in original base, sorted, disjoint; insertions are new."""
    if len(base) > MAX_BYTES or not isinstance(edits, list) or not 1 <= len(edits) <= 32:
        raise ValueError("invalid patch")
    base.decode("utf-8", "strict")
    scanner = _scanner()
    base_text = base.decode("utf-8", "strict")
    from .secret_scan import file_content_scan_enabled

    scanning = file_content_scan_enabled()
    if any(value and value in base_text for value in known):
        raise ValueError("loaded credential in base")
    with _quiet(scanner):
        for label, pattern in scanner._PATTERNS if scanning else ():
            if label not in GENERIC and _unallowed(scanner, base_text, pattern, label):
                raise ValueError("dedicated credential in base")
        if any(
            scanner._zulip_shaped(m.group())
            and not scanner._allowed(base_text, m.start(), "a Zulip-shaped API key")
            for m in (scanner._ZULIP_SHAPED.finditer(base_text) if scanning else ())
        ):
            raise ValueError("credential-shaped base")
    for edit in edits:
        if (
            isinstance(edit, dict)
            and isinstance(edit.get("text"), str)
            and (
                any(value and value in edit["text"] for value in known)
                or (scanning and scanner.scan(edit["text"], known=known) is not None)
            )
        ):
            raise ValueError("credential-shaped inserted text")
    output = bytearray()
    origins = array("i")
    cursor = 0
    previous_start = -1
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"start", "end", "text"}:
            raise ValueError("invalid edit")
        start, end, text = edit["start"], edit["end"], edit["text"]
        if (
            type(start) is not int
            or type(end) is not int
            or not cursor <= start <= end <= len(base)
            or start <= previous_start
            or not isinstance(text, str)
        ):
            raise ValueError("invalid edit interval")
        # Refuse splitting a codepoint, even if the final concatenation would decode.
        base[:start].decode("utf-8", "strict")
        base[:end].decode("utf-8", "strict")
        inserted = text.encode("utf-8", "strict")
        output.extend(base[cursor:start])
        origins.extend(range(cursor, start))
        output.extend(inserted)
        origins.extend([-1] * len(inserted))
        if len(output) > MAX_BYTES:
            raise ValueError("patch too large")
        cursor, previous_start = end, start
    output.extend(base[cursor:])
    origins.extend(range(cursor, len(base)))
    if len(output) > MAX_BYTES or bytes(output) == base:
        raise ValueError("patch too large or unchanged")
    result = bytes(output)
    text = result.decode("utf-8", "strict")
    if any(value and value in text for value in known):
        raise ValueError("loaded credential")
    if not scanning:
        return result
    # One linear UTF-8 offset table, reused for every match.
    offsets = array("i", [0])
    for char in text:
        offsets.append(offsets[-1] + len(char.encode("utf-8")))
    with _one_notice(scanner, text):
        checked_lines = set()
        match_count = 0
        # Full-output pattern enumeration, not scan() first-hit or changed-span scans.
        for label, pattern in scanner._PATTERNS:
            for match in pattern.finditer(text):
                match_count += 1
                if match_count > 4096:
                    raise ValueError("pattern match budget exceeded")
                if scanner._allowed(text, match.start(), label):
                    continue
                # Only assignment patterns have residual baseline semantics. A dedicated
                # Cloudflare token shares its label but not the named assignment capture.
                assignment = label in GENERIC and (
                    "value" in pattern.groupindex
                    or "=" in pattern.pattern
                    or r"\s*[=:]" in pattern.pattern
                )
                if not assignment:
                    raise ValueError("credential-shaped content")
                if (
                    "value" in pattern.groupindex
                    and hasattr(scanner, "_source_assignment")
                    and scanner._source_assignment(text, match)
                ):
                    continue
                # Require the ENTIRE containing source line unchanged and contiguous,
                # not merely matching text elsewhere, nor copied/replaced bytes.
                left = text.rfind("\n", 0, match.start()) + 1
                right = text.find("\n", match.end())
                right = len(text) if right < 0 else right + 1
                a, b = offsets[left], offsets[right]
                if (a, b) in checked_lines:
                    continue
                checked_lines.add((a, b))
                segment = origins[a:b]
                if (
                    not segment
                    or segment[0] < 0
                    or segment != array("i", range(segment[0], segment[0] + len(segment)))
                    or base[segment[0] : segment[0] + len(segment)] != result[a:b]
                ):
                    raise ValueError("new credential assignment")
        for match in scanner._ZULIP_SHAPED.finditer(text):
            if scanner._zulip_shaped(match.group()) and not scanner._allowed(
                text, match.start(), "a Zulip-shaped API key"
            ):
                raise ValueError("credential-shaped content")
    return result
