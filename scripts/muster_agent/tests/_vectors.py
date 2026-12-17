"""Shared support for the muster_agent tests: spec vectors and the test keys.

The vectors come from `docs/muster-ios/server-route-spec.md` itself, so the tests always
check the spec's own bytes and no second copy of a vector lives in the repository.  The
private test keys are the spec's: the P-256 scalar `int(SHA-256("muster test key " +
label)) mod (n - 1) + 1` for the label of each bold heading.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile

import muster_pub
import muster_trust_files
from cryptography.hazmat.primitives.asymmetric import ec

# The repository root: tests/muster_agent/tests/<this file> -> three levels up.
_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
SPEC_PATH = os.path.join(_REPO_ROOT, "docs", "muster-ios", "server-route-spec.md")
DESIGN_PATH = os.path.join(_REPO_ROOT, "docs", "muster-ios", "design.md")

# The order of the P-256 curve group (a public constant of the specification).
P256_ORDER = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551


def spec_text():
    with open(SPEC_PATH, "r", encoding="utf-8") as handle:
        return handle.read()


def _fence_after(text, marker, kind="json"):
    """The contents of the first ``` fence of the given kind after `marker`."""
    at = text.index(marker)
    start = text.index("```" + kind + "\n", at) + len("```" + kind + "\n")
    end = text.index("```", start)
    return text[start:end]


def json_block(heading):
    """The JSON object in the first ```json fence after a heading like `**T6 list**`."""
    return json.loads(_fence_after(spec_text(), heading))


def json_text_block(heading):
    """The raw text of the first ```json fence after a heading."""
    return _fence_after(spec_text(), heading)


def plain_block(heading, index=0):
    """The `index`th plain ``` fence after a heading (the pin files, the canonical form)."""
    text = spec_text()
    at = text.index(heading)
    found = -1
    while True:
        opening = text.index("```", at)
        start = opening + 3
        if text[start] == "\n":
            start += 1
        end = text.index("```", start)
        found += 1
        if found == index:
            return text[start:end].rstrip("\n")
        at = end + 3


def canonical_form_source():
    """The out-of-order object of the canonical-form vector, as text."""
    return plain_block("### Canonical Form", 0)


def canonical_form_expected():
    """The canonical bytes of the vector, as text, and their SHA-256 line."""
    return plain_block("### Canonical Form", 1)


def pin_lines():
    """`owner.pub` and the one-line owner history, exactly as the spec prints them."""
    return plain_block("### Pin, Owner History And Reopen Record", 0), plain_block(
        "### Pin, Owner History And Reopen Record", 1
    )


def key_block_b64url(heading):
    """The base64url key a Test Keys block prints under one bold heading."""
    text = spec_text()
    at = text.index("**" + heading + "**")
    start = text.index("```\n", at) + 4
    end = text.index("```", start)
    content = text[start:end].strip()
    return content.split()[-1]


def rotated_history_line():
    """The T24-only first line of the rotated owner history."""
    return plain_block("### Pin, Owner History And Reopen Record", 3)


def reopen_record_lines():
    """The two reopen-record lines of the spec, as a list."""
    text = plain_block("### Pin, Owner History And Reopen Record", 2)
    return text.split("\n")


def test_private_key(label):
    """The spec's private test key for one label."""
    digest = hashlib.sha256(("muster test key " + label).encode("ascii")).digest()
    scalar = int.from_bytes(digest, "big") % (P256_ORDER - 1) + 1
    return ec.derive_private_key(scalar, ec.SECP256R1())


def test_public_b64url(label):
    """The base64url SPKI DER of the spec's test key for one label."""
    key = test_private_key(label).public_key()
    return muster_pub.b64url_encode(muster_pub.key_spki_der(key))


def build_etc(tmp_root, history_line=None, pin=None, reopen_lines=()):
    """A `/etc/muster` fixture under `tmp_root`, readable by the current uid."""
    etc = os.path.join(tmp_root, "muster")
    os.makedirs(etc, mode=0o755, exist_ok=True)
    if pin is None:
        pin, default_history = pin_lines()
        if history_line is None:
            history_line = default_history
    if history_line is None:
        history_line = pin_lines()[1]
    _write(etc, muster_trust_files.PIN_NAME, pin + "\n", 0o644)
    _write(etc, muster_trust_files.HISTORY_NAME, history_line + "\n", 0o644)
    if reopen_lines:
        _write(
            etc,
            muster_trust_files.REOPEN_NAME,
            "".join(line + "\n" for line in reopen_lines),
            0o644,
        )
    return etc


def _write(directory, name, text, mode):
    path = os.path.join(directory, name)
    with open(path, "w", encoding="ascii") as handle:
        handle.write(text)
    os.chmod(path, mode)
    return path


class TempTree:
    """One temporary directory with a `/etc/muster` fixture and a work area."""

    def __init__(self, history_line=None, pin=None, reopen_lines=()):
        self._cleanup = tempfile.TemporaryDirectory()
        self.root = self._cleanup.name
        self.etc_dir = build_etc(self.root, history_line, pin, reopen_lines)

    def path(self, name):
        return os.path.join(self.root, name)

    def close(self):
        self._cleanup.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
        return False


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")
