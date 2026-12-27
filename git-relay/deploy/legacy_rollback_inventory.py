"""Offline admission for the one captured Relay legacy rollback artifact.

This is not a GitHub-main generation and is never an input to the ordinary
main release planner. There is intentionally no generic legacy allowlist.
This module has no Git, host, service, or control-plane effects.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import PurePosixPath

from main_release_plan import Refused, _validate_manifest, inventory_digest
from steady_release_stager import _bytes_exact, _publish_exact

CAPTURE_SHA256 = "3ae426efa17d94a71b64edabe21989fa088dcba6140c93ede247137c441aa08f"
SOURCE_BASIS = "7adce726ef3bb4ab39b2e82a636593ccad1e5f5b"
CAPTURE_SIZE_LIMIT = 16_384
CAPTURE_FILE_COUNT = 47
KIND = "captured-legacy-rollback"
_SEALED_MODES = {"0664": "100644", "0644": "100644", "0775": "100755"}


def _unique_keys(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise Refused("legacy-capture-malformed")
        result[name] = value
    return result


def _payload_path(path):
    return (
        isinstance(path, str)
        and path == PurePosixPath(path).as_posix()
        and ".." not in PurePosixPath(path).parts
        and (
            path.startswith("git-relay/git_relay/")
            and path.endswith(".py")
            or path in {"git-relay/bin/git-relay", "scripts/fleet_infisical.py"}
        )
    )


def _open_capture(capture):
    if (
        type(capture) is not bytes
        or not 0 < len(capture) <= CAPTURE_SIZE_LIMIT
        or hashlib.sha256(capture).hexdigest() != CAPTURE_SHA256
    ):
        raise Refused("legacy-capture-not-reviewed")
    try:
        row = json.loads(capture, object_pairs_hook=_unique_keys)
    except (UnicodeError, ValueError) as exc:
        raise Refused("legacy-capture-malformed") from exc
    if (
        not isinstance(row, dict)
        or set(row) != {"sourceBasisCommit", "fileCount", "fullGitMainTree", "codeOnly", "files"}
        or row["sourceBasisCommit"] != SOURCE_BASIS
        or type(row["fileCount"]) is not int
        or row["fileCount"] != CAPTURE_FILE_COUNT
        or row["fullGitMainTree"] is not False
        or row["codeOnly"] is not True
        or not isinstance(row["files"], dict)
        or len(row["files"]) != CAPTURE_FILE_COUNT
    ):
        raise Refused("legacy-capture-malformed")
    sealed = {}
    for path, info in row["files"].items():
        if (
            not _payload_path(path)
            or not isinstance(info, dict)
            or not isinstance(info.get("mode"), str)
            or info["mode"] not in _SEALED_MODES
        ):
            raise Refused("legacy-capture-malformed")
        sealed[path] = {**info, "mode": _SEALED_MODES[info["mode"]]}
    inventory_digest(sealed)  # Validate hashes, sizes, fields, and modes before returning.
    return row["files"], sealed


def plan_first_legacy_migration(
    capture,
    observed,
    rollback_inventory,
    candidate,
    *,
    fetched_main,
    source_basis_is_ancestor,
    candidate_expected_paths,
    reviewed_release,
):
    """Bind the sole permitted legacy rollback tree to a reviewed candidate.

    `observed` is a complete independently measured live code inventory with
    the original Unix mode strings. `rollback_inventory` is measured from the
    byte-exact reconstructed code artifacts after sealing their modes. The
    trusted caller proves the basis ancestry and GitHub review independently;
    neither the caller's values nor this plan are authorization to stop a unit.
    The old artifact may be restored once, never selected as a new release.
    """
    live, sealed = _open_capture(capture)
    if observed != live:
        raise Refused("installed-legacy-inventory-not-exact")
    if rollback_inventory != sealed:
        raise Refused("sealed-legacy-inventory-not-exact")
    after = _validate_manifest(candidate, candidate_expected_paths)
    if candidate["sourceCommit"] != fetched_main:
        raise Refused("candidate-not-attested-main")
    if source_basis_is_ancestor is not True or candidate["sourceCommit"] == SOURCE_BASIS:
        raise Refused("legacy-source-basis-not-before-main")
    digest = inventory_digest(after)
    if reviewed_release != {"sourceCommit": fetched_main, "candidateInventorySha256": digest}:
        raise Refused("reviewed-release-binding-required")
    changed = tuple(
        sorted(path for path in set(sealed) | set(after) if sealed.get(path) != after.get(path))
    )
    if not changed:
        raise Refused("legacy-migration-requires-reviewed-code-change")
    return {
        "verdict": "legacy-migration-candidate",
        "rollbackArtifact": {
            "kind": KIND,
            "captureSha256": CAPTURE_SHA256,
            "sourceBasisCommit": SOURCE_BASIS,
            "sealedInventorySha256": inventory_digest(sealed),
        },
        "sourceCommit": fetched_main,
        "candidateInventorySha256": digest,
        "paths": changed,
    }


def stage_first_legacy_migration(
    store,
    capture,
    observed,
    rollback_inventory,
    rollback_blobs,
    candidate,
    candidate_blobs,
    *,
    fetched_main,
    source_basis_is_ancestor,
    candidate_expected_paths,
    reviewed_release,
):
    """Recheck the one-time admission and seal both exact code trees.

    Kept separate from ordinary staging so this exception cannot be used for
    another active inventory. The caller holds the same deployment lock as the
    steady stager. This function writes no selector and claims no service start.
    """
    plan = plan_first_legacy_migration(
        capture,
        observed,
        rollback_inventory,
        candidate,
        fetched_main=fetched_main,
        source_basis_is_ancestor=source_basis_is_ancestor,
        candidate_expected_paths=candidate_expected_paths,
        reviewed_release=reviewed_release,
    )
    _, sealed = _open_capture(capture)
    for manifest, blobs in ((sealed, rollback_blobs), (candidate["files"], candidate_blobs)):
        if (
            not isinstance(blobs, dict)
            or set(blobs) != set(manifest)
            or not all(_bytes_exact(blobs[path], info) for path, info in manifest.items())
        ):
            raise Refused("legacy-migration-source-mismatch")
    old = _publish_exact(store, {"files": sealed}, rollback_blobs)
    new = _publish_exact(store, candidate, candidate_blobs)
    return plan, old, new
