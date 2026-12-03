"""Reviewed, exact-content attestations for outbound security-test fixtures.

This is trusted service code, not seat-supplied configuration. Each entry needs
normal code review of the full fixture, provenance and intended destination.
No prefix/path exemption, caller override, baseline inference or diff-only scan.
"""

from collections.abc import Iterable
from hashlib import sha256

from .patch_secretscan import scan_file
from .secret_scan import find_secret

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
# Two BotFleet rows were added 2026-12-01 for the BF-2709 replay families:  the ACP
# replay harness carries a synthetic provider placeholder in a fixture environment
# map, and the engine runner test carries a synthetic header-shape fixture.  Both
# shapes are absolute, so only the exact full-file digest admits them; the full-file
# review and provenance are in docs/security/reviewed-fixtures/
# botfleet-replay-fixtures-2026-12-01.md, and the request is OPS-1151.
# The harness row was refreshed later the same day to the exact bytes that also
# carry the grok mismatched-tool-owner fixture origin/main already has and the
# six model fixtures whose advertised current value no longer equals the
# requested model.  The synthetic provider placeholder and its single generic
# hit are unchanged;  only the digest moved.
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
            "ecfa713b33754e1331a8fee0e07c67271fc186908a52830839f1b530a246dad8",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/simple-tools-mcp/test/gr-front.test.mjs",
            # AFC-727 intent-only dispatch + AFC-734 reasons + gr_create_repo names (AFC-632).
            "2e239b1be679263cd6418d7e4d897d98d6c4b0ecfe48812dd0c0b939e950e394",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/simple-tools-mcp/test/gr-workflow-v1.test.mjs",
            "8a0cf816252c39f32202429861483d0d128d4a30a7ff92e6cbbbad988ee7dad2",
        ),
        (
            "Simple-With-Us/AI-Fleet-Coordinator",
            "scripts/simple-tools-mcp/test/integration.workerd.mjs",
            "2b76ceeed6f6fdf66f6e04523d05cc9652e00377e82bcb55268ceaf143e10f8c",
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
        # BF-2709 replay families; full-file provenance in the README.
        (
            "Simple-With-Us/BotFleet",
            "ios/Sources/CompanionCore/EngineReplayHarness.swift",
            "3ff540b9ec8e6649f21e0e0a404bfbcbb4735c5f2e8a0c2ee50a2c595521319e",
        ),
        (
            "Simple-With-Us/BotFleet",
            "ios/Tests/CompanionCoreTests/EngineRunnerAndSupervisorTests.swift",
            "b339373bd179f3f862d73f3764cf9cdf936db2d2d6ac411b23bb46dfdcdd90c9",
        ),
    }
)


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
    text = raw.decode("utf-8", "replace")
    for value in known:
        if value and value in text:
            return "a loaded credential"
    if (repo, path, sha256(raw).hexdigest()) in _REVIEWED_FIXTURES:
        return None
    category = find_secret(text)
    if category is not None and category not in ("assigned credential", "assigned secret"):
        return category
    return scan_file(repo, path, text, known=())
