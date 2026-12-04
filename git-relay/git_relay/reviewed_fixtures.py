"""Reviewed, exact-content attestations for outbound security-test fixtures.

The registry itself lives in the shared scanner, in the byte-identical pair
`patch_secretscan` and `scripts/simple_tools/secretscan.py`, so the fleet's git
client reads the same attestations the relay does and neither side refuses a
file the other admits.

This is trusted service code, not seat-supplied configuration. Each entry needs
normal code review of the full fixture, provenance and intended destination.
No prefix/path exemption, caller override, baseline inference or diff-only scan.
"""

from collections.abc import Iterable
from hashlib import sha256

from .patch_secretscan import _REVIEWED_FIXTURES, provider_token_text, scan_file
from .secret_scan import find_secret


def unreviewed_file_secret(
    repo: str, path: str, raw: bytes, known: Iterable[str] = ()
) -> str | None:
    """Scan all bytes; accept a match only for an exact reviewed attestation.

    Every nonempty loaded credential value is absolute, even if short: loaded
    values refuse before the shape scan and an attestation never waives them.
    Legacy attestations keep their full-byte contract for the dedicated fake
    shapes they reviewed.  Bytes no legacy review attested also pass through
    the owning generic-fixture scanner: its exact (repo, path, sha256)
    generic admission waives assigned credential and assigned secret labels
    only.  Its separate public-integrity admission waives only the Zulip-shape
    result for exact reviewed files; other dedicated shapes and all loaded
    values remain absolute, including the find_secret check below.
    """
    from .secret_scan import file_content_scan_enabled

    text = raw.decode("utf-8", "replace")
    # An exact loaded value (our own bearer or a loaded seat credential) always refuses.  No pattern.
    for value in known:
        if value and value in text:
            return "a loaded credential"
    if not file_content_scan_enabled():
        return None
    if (repo, path, sha256(raw).hexdigest()) in _REVIEWED_FIXTURES:
        # A whole-file attestation admits these exact bytes, and the
        # provider-key guard stays absolute:  no registry entry excuses a
        # provider-shaped value.
        if provider_token_text(text):
            return find_secret(text) or "Anthropic or OpenAI key"
        return None
    category = find_secret(text)
    if category is not None and category not in ("assigned credential", "assigned secret"):
        return category
    return scan_file(repo, path, text, known=())
