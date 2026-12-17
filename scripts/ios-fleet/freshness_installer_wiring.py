"""Unwired integration seams for the existing freshness installer.

Only the temporary-fixture qualification imports this module. No CLI here
accepts a target path, and the legacy installer defaults do not call it.
"""

import json
import os
from contextlib import contextmanager

import freshness_publication as publication


def reviewed_plan(manifest: bytes, reviewed_digest: str, sources, *, bind_runtime_receipt=False):
    """Build from independently approved pins, never from an observed tree.

    The caller must obtain reviewed_digest independently from manifest and
    prove the two upstream files came from the attested main commit. This pure
    seam does not perform either network or trust operation.
    """
    if len(manifest) > 64 * 1024 or publication.sha(manifest) != reviewed_digest:
        raise publication.Refused("qualification manifest is not the independently pinned record")
    try:
        record = json.loads(manifest)
        if set(record) != {"schema", "source_commit", "installed_baseline", "source_hashes"}:
            raise ValueError("unexpected keys")
        if type(record["schema"]) is not int or record["schema"] != 1:
            raise ValueError("unexpected schema")
        if publication.encode(record) != manifest:
            raise ValueError("noncanonical record")
        return publication.prepare(
            record["source_commit"],
            record["installed_baseline"],
            record["source_hashes"],
            sources,
            bind_runtime_receipt=bind_runtime_receipt,
        )
    except (TypeError, ValueError, AttributeError) as exc:
        raise publication.Refused("invalid qualification manifest") from exc


@contextmanager
def legacy_fixture_lock(root):
    """Exercise the same lock inode from the legacy-copy fixture.

    The child must receive fd via subprocess pass_fds; it must not unlock it.
    A later real installer cutover still needs to prevent older scripts and
    other writers bypassing this cooperatively held lock.
    """
    with publication.writer(root, share_fd=True) as (state, fd):
        if any(os.path.lexists(state / name) for name in ("intent.json", "rollback-intent.json")):
            raise publication.Refused("legacy copy refused after a publication intent")
        yield fd


def qualify_files(root, manifest, reviewed_digest, sources, atomic_write, action):
    plan = reviewed_plan(manifest, reviewed_digest, sources)
    # The landed helper verifies the hard pins under the actual writer lock,
    # before switching files, and again before writing any success receipt.
    return publication.publication(root, plan, atomic_write, action)
