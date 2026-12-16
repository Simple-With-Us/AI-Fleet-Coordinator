"""Offline, code-only Relay release admission. This module cannot deploy.

The caller must independently attest fetched main and build both manifests
from the pinned Git objects with build-runtime.py. This check does not grant
custody, verify a signature, or qualify a service restart.
"""

from __future__ import annotations

import hashlib
import json
import re


class Refused(ValueError):
    """A fixed diagnostic code, with no raw host or source data."""


def _fixed_hex(value, digits):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{%d}" % digits, value) is not None


def _validate_inventory_shape(files):
    if not isinstance(files, dict) or not files:
        raise Refused("invalid-release-inventory")
    for path, row in files.items():
        if (
            not isinstance(path, str)
            or not path
            or not isinstance(row, dict)
            or set(row) != {"blob", "sha256", "size", "mode"}
            or not _fixed_hex(row["blob"], 40)
            or not _fixed_hex(row["sha256"], 64)
            or type(row["size"]) is not int
            or not 0 < row["size"] <= 2 * 1024 * 1024
            or not isinstance(row["mode"], str)
            or re.fullmatch(r"100(?:644|755)", row["mode"]) is None
        ):
            raise Refused("invalid-release-file")


def inventory_digest(files):
    _validate_inventory_shape(files)
    payload = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


def _validate_manifest(manifest, expected_paths):
    if (
        not isinstance(expected_paths, dict)
        or not expected_paths
        or any(
            not isinstance(path, str)
            or not path
            or not isinstance(mode, str)
            or re.fullmatch(r"100(?:644|755)", mode) is None
            for path, mode in expected_paths.items()
        )
        or not isinstance(manifest, dict)
        or set(manifest) != {"schemaVersion", "sourceCommit", "files"}
        or type(manifest["schemaVersion"]) is not int
        or manifest["schemaVersion"] != 1
        or not _fixed_hex(manifest["sourceCommit"], 40)
        or not isinstance(manifest["files"], dict)
        or set(manifest["files"]) != set(expected_paths)
    ):
        raise Refused("invalid-release-inventory")
    _validate_inventory_shape(manifest["files"])
    for path, row in manifest["files"].items():
        if row["mode"] != expected_paths[path]:
            raise Refused("invalid-release-file")
    return manifest["files"]


def plan_release(
    baseline,
    candidate,
    observed,
    *,
    fetched_main,
    baseline_is_ancestor,
    expected_paths,
    reviewed_release=None,
):
    """Return receipt inputs and an exact code delta, or refuse without writes.

    expected_paths is the trusted build-runtime allowlist, never a request
    parameter in production. observed is a complete code inventory generated
    by a separately qualified host verifier, in the same schema as files.
    baseline_is_ancestor must be proven against the fetched, attested main.
    The trusted adapter supplies reviewed_release only after validating its
    independent release review evidence. A binding is not itself authentication.
    """
    before = _validate_manifest(baseline, expected_paths)
    after = _validate_manifest(candidate, expected_paths)
    if not expected_paths or candidate["sourceCommit"] != fetched_main:
        raise Refused("candidate-not-attested-main")
    if baseline_is_ancestor is not True:
        raise Refused("baseline-not-on-main")
    if observed != before:
        raise Refused("installed-baseline-not-exact")
    changed = tuple(path for path in sorted(before) if before[path] != after[path])
    if changed and baseline["sourceCommit"] == candidate["sourceCommit"]:
        raise Refused("same-commit-conflicting-inventory")
    candidate_sha = inventory_digest(after)
    if changed and reviewed_release != {
        "sourceCommit": fetched_main,
        "candidateInventorySha256": candidate_sha,
    }:
        raise Refused("reviewed-release-binding-required")
    return {
        "verdict": "candidate" if changed else "no-code-change",
        "baselineCommit": baseline["sourceCommit"],
        "sourceCommit": candidate["sourceCommit"],
        "beforeInventorySha256": inventory_digest(before),
        "candidateInventorySha256": candidate_sha,
        "paths": changed,
    }
