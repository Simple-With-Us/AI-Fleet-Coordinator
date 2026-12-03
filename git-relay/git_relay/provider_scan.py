"""Provider-key shapes without confusing ordinary longer words with keys.

Supported complete provider formats match inside other text. Ambiguous prefixes
need a lexical boundary or credential assignment context. This is heuristic
classification, not proof a key is real or a zero-false-negative guarantee.
Existing workflow loaded-bearer and provenance-patch known-value checks are
independent and unchanged.
"""

import re

# No maximum key length is assumed by the boundary/context heuristics. Complete
# embedded formats below follow the gitleaks v8.30.1 OpenAI/Anthropic corpus, not
# an exhaustive vendor promise. Undocumented markerless embedded formats remain
# uncertain; loaded-value and credential-context guards still apply.
# The pattern and the check now live in the shared scanner, so the fleet git
# client reads a provider-key shape exactly the way the relay does.  This module
# keeps its name for the relay's runtime image and its own callers.
from .patch_secretscan import PROVIDER_PATTERN, provider_token_text

# The check itself is the shared scanner's, imported above and not redefined
# here:  a local copy would shadow it and the relay's answer could drift from
# the client's.  `_PROVIDER` stays for `provider_token_unallowed`, which walks
# the matches and needs their positions.
_PROVIDER = re.compile(PROVIDER_PATTERN)


def provider_token_unallowed(value):
    """True when a provider-key shape matches somewhere scan:allow(reason) does not waive.

    OPS-1130: wf_file_patch's outer provider guard used provider_token_text, which
    ignores the inline override that provenance_patch.apply_patch and the whole-file
    scanner already honor.  A fixture whose provider-shaped line carries
    scan:allow(reason) on that line or the line above is waived here; an unmarked
    match still returns True.  The loaded-bearer check stays with the caller.
    """
    if not isinstance(value, str):
        return False
    from . import patch_secretscan as scanner

    return any(
        not scanner._allowed(value, match.start(), "provider")
        for match in _PROVIDER.finditer(value)
    )
