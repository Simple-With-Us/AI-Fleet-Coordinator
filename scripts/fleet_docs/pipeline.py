"""Refresh one authoritative library after the existing authorized Git sweep."""

from __future__ import annotations

import datetime
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from fleet_lanes.code_main_sync import run_child, state_directory

from . import snapshot

REMOTE_COMMAND = (
    '/usr/bin/python3 -I -B "$HOME/.local/share/code-mirrors/scripts/fleet_docs/__main__.py"'
)


class ConfigurationRefused(snapshot.Refused):
    """A validated source identity and fixed remediation, never provider diagnostics."""

    def __init__(self, reason, source=None):
        super().__init__(reason)
        self.source = source


def settings():
    from fleet_knobs import knobs
    from fleet_lanes.code_mirror_credentials import settings_read_binding

    with settings_read_binding():
        knobs.refresh()
        enabled = knobs.resolve("DOCS_SYNC_ENABLED")
        snapshot.require(
            enabled.source in ("infisical", "lkg") and type(enabled.value) is bool,
            "trusted-docs-enabled-unavailable",
        )
        if enabled.value is not True:
            return None
        configuration = knobs.resolve("DOCS_SYNC_CONFIGURATION")
    snapshot.require(
        enabled.source in ("infisical", "lkg") and configuration.source in ("infisical", "lkg"),
        "trusted-docs-configuration-unavailable",
    )
    return parse_configuration(configuration.value)


def parse_configuration(raw):
    snapshot.require(isinstance(raw, str), "invalid-docs-configuration")
    value = snapshot.parse_bounded_json(
        raw,
        reason="invalid-docs-configuration",
        max_bytes=16384,
        max_depth=16,
        max_nodes=1000,
    )
    snapshot.require(
        isinstance(value, dict)
        and set(value) == {"peer", "actor", "private_docs", "remote_sources"},
        "invalid-docs-configuration",
    )
    snapshot.require(
        isinstance(value["actor"], str) and re.fullmatch(r"[A-Z][A-Z0-9_-]{0,31}", value["actor"]),
        "invalid-docs-actor",
    )
    snapshot.require(
        isinstance(value["peer"], str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,127}", value["peer"]),
        "invalid-docs-peer",
    )
    c = snapshot.collector()

    def is_verified_optin(item):
        parsed = c._private_opt_in_identity(item)
        return parsed is not None and c._is_verified_private_doc_repo(*parsed)

    optins = value["private_docs"]
    snapshot.require(
        isinstance(optins, list)
        and len(optins) == len(set(optins))
        and all(isinstance(item, str) and is_verified_optin(item) for item in optins),
        "invalid-private-docs-opt-in",
    )
    sources = value["remote_sources"]
    snapshot.require(isinstance(sources, list) and len(sources) <= 2, "invalid-remote-docs-profile")
    seen = set()
    for source in sources:
        snapshot.require(
            isinstance(source, dict)
            and set(source) == {"owner_repo", "repository_id", "visibility"},
            "invalid-remote-docs-profile",
        )
        name = source["owner_repo"]
        snapshot.require(
            isinstance(name, str)
            and is_verified_optin(name)
            and name in optins
            and name not in seen
            and type(source["repository_id"]) is int
            and source["repository_id"] > 0
            and source["visibility"] == "private",
            "unapproved-remote-docs-profile",
        )
        seen.add(name)
    return value


@contextmanager
def lifetime_lock(state):
    with state_directory(state, private=True) as state_fd:
        fd = os.open(
            "pipeline.lock",
            os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
            dir_fd=state_fd,
        )
        try:
            info = os.fstat(fd)
            snapshot.require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600,
                "unsafe-pipeline-lock",
            )
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise snapshot.Refused("docs-pipeline-already-running") from None
            yield
        finally:
            os.close(fd)


def load_exporter():
    source = Path(__file__).resolve().parents[1] / "export-repo-git-source.py"
    spec = importlib.util.spec_from_file_location("_fleet_docs_exporter", source)
    exporter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(exporter)
    return exporter


def child_relay_environment(configuration, inherited=None):
    """Bind the explicit trusted profile actor only in a child; never override a declaration."""
    env = dict(os.environ if inherited is None else inherited)
    env.pop("SIMPLE_TOOLS_BEARER", None)
    actor = configuration.get("actor")
    snapshot.require(
        isinstance(actor, str) and re.fullmatch(r"[A-Z][A-Z0-9_-]{0,31}", actor),
        "docs-actor-required",
    )
    launcher = (env.get("AGENT_LAUNCHER") or "").strip()
    launch_seat = (env.get("AGENT_LAUNCH_SEAT") or "").strip().upper()
    declared = [
        (env.get(key) or "").strip().upper()
        for key in ("AGENT_LAUNCH_SEAT", "AGENT_SEAT", "AGENT_TAG")
    ]
    snapshot.require(
        bool(launcher) == bool(launch_seat)
        and all(not value or value == actor for value in declared),
        "docs-actor-conflicts-with-inherited-assignment",
    )
    if not any(declared):
        env["AGENT_SEAT"] = actor
    return env


def prepare_remote_sources(configuration, stage):
    if not configuration["remote_sources"]:
        return []
    exporter = load_exporter()
    child_env = child_relay_environment(configuration)
    actor = exporter.verify_managed_route(child_env)
    snapshot.require(actor == configuration["actor"], "docs-actor-whoami-mismatch")

    def call(tool, arguments):
        return exporter.relay_read(tool, arguments, environ=child_env)

    descriptors = []
    receipts = []
    for configured in configuration["remote_sources"]:
        name = configured["owner_repo"]
        repo_response = call("gr_wf_repo_get", {"repo": name})
        snapshot.require(
            isinstance(repo_response, dict) and isinstance(repo_response.get("repository"), dict),
            "invalid-remote-repository-response",
        )
        repo = repo_response["repository"]
        snapshot.require(
            repo.get("full_name") == name
            and repo.get("id") == configured["repository_id"]
            and repo.get("visibility") == configured["visibility"]
            and repo.get("private") is True
            and isinstance(repo.get("default_branch"), str)
            and bool(repo["default_branch"]),
            "remote-docs-identity-mismatch",
        )
        branch_response = call("gr_wf_branch_get", {"repo": name, "branch": repo["default_branch"]})
        snapshot.require(
            isinstance(branch_response, dict)
            and isinstance(branch_response.get("branch"), dict)
            and isinstance(branch_response["branch"].get("commit"), dict)
            and isinstance(branch_response["branch"]["commit"].get("sha"), str)
            and bool(branch_response["branch"]["commit"]["sha"]),
            "invalid-remote-branch-response",
        )
        commit = branch_response["branch"]["commit"]["sha"]
        exported = exporter.remote.export_snapshot(call, name, configured["visibility"], commit)
        snapshot.require(
            exported.identity["repository_id"] == configured["repository_id"],
            "remote-docs-id-rebound",
        )
        owner, repository = name.split("/", 1)
        path = stage / (repository + ".json")
        c = snapshot.collector()
        info = c.RepoInfo(
            path, owner, repository, exported.identity["source_ref"], commit, exported
        )
        selected, _, _ = c._select_blobs(
            info, c._parse_tree(info), include_private_audits=name in configuration["private_docs"]
        )
        exported.require_selected(set(selected))
        exporter.remote.write_descriptor(exported, path)
        descriptors.append((path, name))
        receipts.append(
            {
                "actor": actor,
                "owner_repo": name,
                "repository_id": configured["repository_id"],
                "source_commit": commit,
                "selected_blobs": len(selected),
                "descriptor_sha256": exporter.remote.digest(json.loads(path.read_text())),
            }
        )
    fd = os.open(
        stage / "relay-proof.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(fd, "wb") as output:
        output.write(snapshot.canonical(receipts))
    return descriptors


def collection_batches(code_root, configuration, descriptors):
    c = snapshot.collector()
    local = c.discover_repositories(code_root)[0]
    batches = []
    public = []
    for repo in local:
        identity = repo.owner + "/" + repo.name
        optin = next(
            (
                name
                for name in configuration["private_docs"]
                if canonical_identity(name) == canonical_identity(identity)
            ),
            None,
        )
        if optin is None:
            public.append(repo)
        else:
            batches.append(
                ({"repo_paths": [repo.path], "private_docs_repo": identity}, ([repo], []))
            )
    if public:
        batches.insert(0, ({"repo_paths": [repo.path for repo in public]}, (public, [])))
    for path, identity in descriptors:
        discovered = c.discover_repositories(
            None, git_source_descriptors=[path], private_docs_repo=identity
        )
        batches.append(({"private_docs_repo": identity}, discovered))
    return batches


def canonical_identity(owner_repo):
    from fleet_lanes.code_main_sync import CANONICAL_OWNERS

    owner, name = owner_repo.split("/", 1)
    return CANONICAL_OWNERS.get(owner.casefold(), owner).casefold() + "/" + name.casefold()


def validate_existing_profile(root, configuration, batches):
    """Preserve the already approved private opt-ins and refuse silently stale collections."""
    c = snapshot.collector()
    identity = canonical_identity

    identities = {
        identity(repo.owner + "/" + repo.name)
        for _, discovered in batches
        for repo in discovered[0]
    }
    manifests = {}
    for path in root.glob("*/manifest.json"):
        value = c.parse_existing_manifest(snapshot.read_file(path), path.parent.name)
        source_identity = identity(value["owner_repo"])
        manifests[source_identity] = value
        if source_identity not in identities:
            raise ConfigurationRefused("docs-source-profile-incomplete", value["owner_repo"])
        optin = value.get("private_docs_opt_in")
        if optin is not None and not any(
            identity(optin) == identity(configured) for configured in configuration["private_docs"]
        ):
            raise ConfigurationRefused("existing-private-opt-in-missing", value["owner_repo"])
    for optin in configuration["private_docs"]:
        previous = manifests.get(identity(optin))
        if not (
            previous is not None
            and previous.get("private_docs_opt_in") is not None
            and identity(previous["private_docs_opt_in"]) == identity(optin)
        ):
            raise ConfigurationRefused("new-private-opt-in-not-authorized-by-library", optin)


def peer_status(peer, run=run_child):
    result = run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ConnectTimeout=10",
            peer,
            REMOTE_COMMAND + " status",
        ],
        capture_output=True,
        timeout=45,
        check=False,
    )
    snapshot.require(len(result.stdout) <= snapshot.MAX_HEADER, "docs-peer-unavailable")
    if result.returncode == 1 and result.stdout.strip():
        try:
            refused = json.loads(result.stdout)
        except ValueError:
            refused = None
        if isinstance(refused, dict) and refused.get("state") == "refused":
            reason = refused.get("reason")
            if isinstance(reason, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", reason):
                raise snapshot.Refused(reason)
            raise snapshot.Refused("docs-peer-not-ready")
    snapshot.require(result.returncode == 0, "docs-peer-unavailable")
    value = json.loads(result.stdout)
    if isinstance(value, dict) and value.get("state") == "refused":
        reason = value.get("reason")
        if isinstance(reason, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", reason):
            raise snapshot.Refused(reason)
    snapshot.require(
        isinstance(value, dict) and value.get("state") in ("empty", "ready"), "docs-peer-not-ready"
    )
    return value


def peer_emit(peer, run=run_child):
    """Pull the receiver's drift classification plus added/changed content."""
    result = run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ConnectTimeout=10",
            peer,
            REMOTE_COMMAND + " emit",
        ],
        capture_output=True,
        timeout=600,
        check=False,
    )
    raw = result.stdout or b""
    snapshot.require(
        len(raw) <= snapshot.EMIT_MAX_BYTES + snapshot.MAX_HEADER + 4096,
        "docs-peer-emit-unavailable",
    )
    header_bytes, separator, body = raw.partition(b"\n")
    snapshot.require(bool(separator), "docs-peer-emit-unavailable")
    header = snapshot.parse_bounded_json(header_bytes, reason="docs-peer-emit-unavailable")
    if result.returncode == 1:
        if isinstance(header, dict) and header.get("state") == "refused":
            reason = header.get("reason")
            if isinstance(reason, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", reason):
                raise snapshot.Refused(reason)
        raise snapshot.Refused("docs-peer-not-ready")
    snapshot.require(result.returncode == 0, "docs-peer-emit-unavailable")
    snapshot.require(
        isinstance(header, dict)
        and header.get("schema") == 1
        and type(header.get("first_emit")) is bool
        and (
            header.get("base_sha256") is None
            or (
                isinstance(header.get("base_sha256"), str)
                and snapshot.HEX.fullmatch(header["base_sha256"])
            )
        )
        and isinstance(header.get("added"), dict)
        and isinstance(header.get("changed"), dict)
        and isinstance(header.get("missing"), list)
        and isinstance(header.get("carried"), list)
        and all(isinstance(name, str) for name in header["carried"])
        and isinstance(header.get("deferred"), dict),
        "invalid-peer-emit",
    )
    for section in ("added", "changed", "deferred"):
        for name, record in header[section].items():
            snapshot.relative(name)
            snapshot.require(
                isinstance(record, dict)
                and snapshot.HEX.fullmatch(record.get("sha256", ""))
                and type(record.get("size")) is int
                and 0 <= record["size"] <= snapshot.MAX_FILE_BYTES,
                "invalid-peer-emit",
            )
    for name in header["missing"]:
        snapshot.relative(name)
    expected = header.get("expected", {})
    snapshot.require(
        isinstance(expected, dict)
        and all(
            isinstance(name, str) and isinstance(digest, str) and snapshot.HEX.fullmatch(digest)
            for name, digest in expected.items()
        ),
        "invalid-peer-emit",
    )
    for name in expected:
        snapshot.relative(name)
    snapshot.require(
        sorted(set(header["added"]) | set(header["changed"]))
        == sorted(set(header["carried"]) | set(header["deferred"])),
        "invalid-peer-emit",
    )
    contents = {}
    mtimes = {}
    with tempfile.TemporaryFile() as staging:
        staging.write(body)
        staging.seek(0)
        with tarfile.open(fileobj=staging, mode="r|") as archive:
            for member in archive:
                snapshot.relative(member.name)
                snapshot.require(
                    member.isfile() and not member.issparse() and member.name in header["carried"],
                    "unsafe-archive-member",
                )
                record = header["added"].get(member.name) or header["changed"][member.name]
                snapshot.require(member.size == record["size"], "archive-size-mismatch")
                data = member.extractfile and archive.extractfile(member).read(
                    snapshot.MAX_FILE_BYTES + 1
                )
                snapshot.require(
                    len(data) == record["size"]
                    and hashlib.sha256(data).hexdigest() == record["sha256"],
                    "archive-content-mismatch",
                )
                contents[member.name] = data
                mtimes[member.name] = member.mtime
    snapshot.require(sorted(contents) == sorted(header["carried"]), "archive-files-missing")
    return {"header": header, "contents": contents, "mtimes": mtimes}


TOMBSTONES_NAME = "tombstones.json"
MAX_TOMBSTONES = 10_000


def load_tombstones(state):
    path = Path(state) / TOMBSTONES_NAME
    if not path.exists():
        return {}
    value = snapshot.parse_bounded_json(snapshot.read_file(path), reason="invalid-docs-tombstones")
    snapshot.require(
        isinstance(value, dict)
        and value.get("schema") == 1
        and isinstance(value.get("entries"), list),
        "invalid-docs-tombstones",
    )
    tombstones = {}
    for entry in value["entries"]:
        snapshot.require(
            isinstance(entry, dict)
            and isinstance(entry.get("repo"), str)
            and isinstance(entry.get("layout_path"), str)
            and snapshot.HEX.fullmatch(entry.get("sha256", ""))
            and type(entry.get("epoch")) in (int, float),
            "invalid-docs-tombstones",
        )
        tombstones.setdefault(entry["repo"], set()).add((entry["layout_path"], entry["sha256"]))
    return tombstones


def save_tombstones(state, tombstones):
    entries = []
    for repo in sorted(tombstones):
        for layout_path, sha256 in sorted(tombstones[repo]):
            entries.append({"repo": repo, "layout_path": layout_path, "sha256": sha256, "epoch": 0})
    entries = entries[-MAX_TOMBSTONES:]
    snapshot.atomic_write(
        Path(state), TOMBSTONES_NAME, snapshot.canonical({"schema": 1, "entries": entries})
    )


def _filed_layout_path(relative, mtime, used):
    c = snapshot.collector()
    posix = PurePosixPath(relative)
    if re.fullmatch(r"[a-z]+/\d{4}-\d{2}-\d{2}-[^/]+", relative):
        candidate = relative
    else:
        category = c._document_category(relative)
        try:
            date = datetime.date.fromtimestamp(mtime).isoformat() if mtime else None
        except (OverflowError, OSError, ValueError):
            date = None
        date = date or datetime.date.today().isoformat()
        name = c._LAYOUT_DATE_PREFIX.sub("", posix.stem).strip("-_") or posix.stem
        candidate = f"{category}/{date}-{name}{posix.suffix}"
    if candidate in used:
        digest = hashlib.sha256(relative.encode("utf-8")).hexdigest()[:8]
        stem, suffix = PurePosixPath(candidate).stem, PurePosixPath(candidate).suffix
        candidate = f"{PurePosixPath(candidate).parent}/{stem}-{digest}{suffix}"
    snapshot.require(candidate not in used, "docs-drop-layout-collision")
    used.add(candidate)
    return candidate


def adopt_peer_drift(root, state, configuration, batches, *, emit=peer_emit):
    """One pull pass: classify the peer's drift, file its documents into the
    library, propagate its deletes through tombstones, and describe the result
    as the mirror section the next snapshot carries back."""
    drift = emit(configuration["peer"])
    header = drift["header"]
    contents = drift["contents"]
    mtimes = drift["mtimes"]
    current = snapshot.validate_generated(root)
    manifests = {}
    for manifest_path in root.glob("*/manifest.json"):
        value = snapshot.collector().parse_existing_manifest(
            snapshot.read_file(manifest_path), manifest_path.parent.name
        )
        manifests[manifest_path.parent.name] = value
    tombstones = load_tombstones(state)
    known_repos = {name.casefold(): name for name in manifests}
    desired_hashes = {
        record["sha256"] for record in snapshot.sync_view(current)["files"].values()
    }
    expected = header.get("expected", {})
    conflicts = []
    drops_by_repo = {}
    used_paths = set()
    for name, manifest in manifests.items():
        used_paths.update(manifest.get("files", {}))
    adopted = deduped = 0
    held = {}

    def adopt(peer_path, record, *, drop_layout=None):
        nonlocal adopted, deduped
        if drop_layout is None and record["sha256"] in desired_hashes:
            deduped += 1
            return
        parts = PurePosixPath(peer_path).parts
        repo = known_repos.get(parts[0].casefold()) if len(parts) > 1 else None
        if repo is None and drop_layout is None:
            held[peer_path] = {"sha256": record["sha256"], "size": record["size"]}
            return
        if drop_layout is not None:
            # An edit at a generated path takes that exact library path; the
            # tombstoned original it replaces is suppressed by the collector.
            layout_path = drop_layout
            used_paths.add(layout_path)
        else:
            relative = PurePosixPath(*parts[1:]).as_posix()
            layout_path = _filed_layout_path(relative, mtimes.get(peer_path), used_paths)
        drops_by_repo.setdefault(repo, {})[layout_path] = {
            "source_path": "drop:" + peer_path,
            "content": contents[peer_path],
            "category": layout_path.split("/", 1)[0],
            "collected_date": PurePosixPath(layout_path).name[:10],
        }
        adopted += 1

    deleted = 0
    if not header["first_emit"]:
        for peer_path in header["missing"]:
            parts = PurePosixPath(peer_path).parts
            repo = known_repos.get(parts[0].casefold()) if len(parts) > 1 else None
            if repo is None:
                continue
            key = PurePosixPath(*parts[1:]).as_posix()
            record = manifests[repo].get("files", {}).get(key)
            if record is None:
                continue
            if expected.get(peer_path) != record["sha256"]:
                # The peer deleted a different version than the library holds now
                # (or sent no proof): the library copy wins and comes back.
                conflicts.append(peer_path)
                continue
            tombstones.setdefault(repo, set()).add((key, record["sha256"]))
            deleted += 1

    for peer_path, record in header["added"].items():
        if peer_path in contents:
            adopt(peer_path, record)
    for peer_path, record in header["changed"].items():
        if peer_path not in contents:
            continue
        parts = PurePosixPath(peer_path).parts
        repo = known_repos.get(parts[0].casefold()) if len(parts) > 1 else None
        if repo is not None:
            key = PurePosixPath(*parts[1:]).as_posix()
            previous = manifests[repo].get("files", {}).get(key)
            if previous is not None and expected.get(peer_path) != previous["sha256"]:
                # The edit was made against a version the library no longer
                # holds (or the peer sent no proof). Keep the library copy and
                # file the peer's version beside it instead of overwriting.
                conflicts.append(peer_path)
                adopt(peer_path, record)
                continue
            if previous is not None:
                # An edit at a generated path: the original content stays
                # suppressed, the edited copy takes the same library path.
                tombstones.setdefault(repo, set()).add((key, previous["sha256"]))
                adopt(peer_path, record, drop_layout=key)
                continue
        adopt(peer_path, record)

    preserve = dict(held)
    for peer_path, record in header["deferred"].items():
        preserve[peer_path] = {"sha256": record["sha256"], "size": record["size"]}
    save_tombstones(state, tombstones)
    mirror = {
        "added": header["added"],
        "changed": header["changed"],
        "missing": header["missing"],
        "preserve": preserve,
    }
    summary = {
        "adopted": adopted,
        "deduped": deduped,
        "deleted": deleted,
        "held": sorted(held),
        "conflicts": sorted(conflicts),
        "preserved": len(preserve),
        "first_emit": header["first_emit"],
    }
    return mirror, summary, drops_by_repo, tombstones


def replicate(root, desired, configuration, *, status=peer_status, runner=run_child, mirror=None):
    previous = status(configuration["peer"])
    if previous.get("sha256") == desired["sha256"]:
        return {
            "state": "current",
            "sha256": desired["sha256"],
            "files": len(desired["files"]),
            "bytes": desired["bytes"],
        }
    with tempfile.TemporaryFile() as payload:
        snapshot.write_snapshot(root, desired, payload, previous.get("sha256"), mirror=mirror)
        payload.seek(0)
        # The payload is private disk-backed staging and stdin, never argv or logs.
        try:
            result = runner(
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "StrictHostKeyChecking=yes",
                    "-o",
                    "ConnectTimeout=10",
                    configuration["peer"],
                    REMOTE_COMMAND + " receive",
                ],
                stdin=payload,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=300,
            )
        except subprocess.TimeoutExpired:
            raise snapshot.Refused("docs-peer-transfer-timeout") from None
    output = result.stdout or b""
    snapshot.require(result.returncode == 0 and len(output) <= 4096, "docs-peer-transfer-failed")
    receipt = json.loads(output)
    snapshot.require(
        isinstance(receipt, dict)
        and receipt.get("state") == "synced"
        and receipt.get("sha256") == desired["sha256"]
        and receipt.get("files") == len(desired["files"])
        and receipt.get("bytes") == desired["bytes"],
        "docs-peer-receipt-mismatch",
    )
    return receipt


def refresh(
    code_root,
    state,
    configuration,
    *,
    remote=prepare_remote_sources,
    transfer=replicate,
    adopt=adopt_peer_drift,
):
    c = snapshot.collector()
    root = code_root / "Docs"
    with (
        lifetime_lock(state),
        tempfile.TemporaryDirectory(prefix=".docs-sources-", dir=state) as scratch,
    ):
        descriptors = remote(configuration, Path(scratch))
        remote_proof_path = Path(scratch) / "relay-proof.json"
        remote_proof = (
            json.loads(snapshot.read_file(remote_proof_path)) if remote_proof_path.exists() else []
        )
        batches = collection_batches(code_root, configuration, descriptors)
        snapshot.require(batches, "no-docs-sources")
        for options, discovered in batches:
            for repo in discovered[0]:
                snapshot.require(
                    not c._paths_overlap(root, repo.path), "docs-source-output-overlap"
                )
        # One existing collector lock spans every batch, snapshot construction and transfer.
        with c._collection_lock(root, exclusive=True):
            validate_existing_profile(root, configuration, batches)
            mirror = None
            mirror_summary = None
            drops_by_repo = {}
            tombstones_by_repo = {}
            if root.exists():
                # Two-way pull: adopt what the peer dropped or edited, propagate
                # its deletes, and carry held files through the next promotion.
                mirror, mirror_summary, drops_by_repo, tombstones_by_repo = adopt(
                    root, state, configuration, batches
                )
            for options, discovered in batches:
                merged = dict(options)
                if drops_by_repo:
                    merged["drops_by_repo"] = drops_by_repo
                if tombstones_by_repo:
                    merged["tombstones_by_repo"] = tombstones_by_repo
                c._collect_unlocked(None, root, resolved_repositories=discovered, **merged)
            # Local-only folders such as private/ never leave this machine.
            desired = snapshot.sync_view(snapshot.validate_generated(root))
            source_commits = {
                path.parent.name: json.loads(snapshot.read_file(path))["source_commit"]
                for path in root.glob("*/manifest.json")
            }
            receipt = transfer(root, desired, configuration, mirror=mirror)
    receipt["remote_sources"] = remote_proof
    receipt["source_commits"] = source_commits
    if mirror_summary is not None:
        receipt["peer_mirror"] = mirror_summary
    return receipt


def record(state, receipt):
    with state_directory(state, private=True) as state_fd:
        previous = None
        try:
            fd = os.open(
                "receipt.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=state_fd
            )
        except FileNotFoundError:
            pass
        else:
            with os.fdopen(fd, "rb") as source:
                info = os.fstat(source.fileno())
                snapshot.require(
                    stat.S_ISREG(info.st_mode)
                    and info.st_uid == os.getuid()
                    and stat.S_IMODE(info.st_mode) == 0o600
                    and info.st_size <= 1024 * 1024,
                    "unsafe-docs-receipt",
                )
                parsed = json.loads(source.read(1024 * 1024 + 1))
                previous = parsed if isinstance(parsed, dict) else None
        receipt = {
            **receipt,
            "docs_exit": int(receipt["state"] == "unavailable"),
            "checked_epoch": time.time(),
        }
        snapshot.atomic_write(
            state, "receipt.json", snapshot.canonical(receipt), directory_fd=state_fd
        )
    changed = previous is None or (previous.get("state"), previous.get("reason")) != (
        receipt.get("state"),
        receipt.get("reason"),
    )
    if changed and receipt["state"] == "unavailable":
        print("Docs sync state=unavailable; next mirror cycle will retry", file=sys.stderr)
    state_name = (
        receipt["state"]
        if receipt["state"] in {"current", "synced", "disabled", "held", "unavailable"}
        else "unavailable"
    )
    reason = "none"
    if state_name == "held":
        reason = "git"
    elif state_name == "unavailable":
        detail = receipt.get("reason", "")
        reason = (
            "peer"
            if "peer" in detail
            else "configuration"
            if any(
                word in detail
                for word in ("configuration", "profile", "opt-in", "assigned", "managed")
            )
            else "library"
            if any(
                word in detail
                for word in ("library", "generated", "archive", "transaction", "snapshot")
            )
            else "runtime"
        )
    print(f"docs: state={state_name} reason={reason} changed={int(changed)}", flush=True)
    return receipt


def run(mirror_command, *, read=settings, update=refresh, state=None, code_root=None):
    from fleet_lanes.code_main_sync import run_sweep_command

    git_status = run_sweep_command(mirror_command)
    state = state or Path.home() / ".local/state/code-docs-sync"
    if git_status:
        try:
            record(state, {"state": "held", "reason": "git-sweep-failed"})
        except Exception:
            pass
        return git_status
    try:
        try:
            configuration = read()
        except ConfigurationRefused:
            raise
        except snapshot.Refused as error:
            reason = str(error)
            source = "DOCS_SYNC_ENABLED" if "enabled" in reason else "DOCS_SYNC_CONFIGURATION"
            raise ConfigurationRefused(reason, source=source) from None
        except Exception:
            raise ConfigurationRefused(
                "trusted-docs-configuration-unavailable",
                source="DOCS_SYNC_ENABLED/DOCS_SYNC_CONFIGURATION",
            ) from None
        receipt = (
            {"state": "disabled"}
            if configuration is None
            else update(
                code_root
                or Path(os.environ.get("FLEET_CODE_ROOT") or Path.home() / "Code").resolve(),
                state,
                configuration,
            )
        )
    except Exception as error:
        reason = str(error) if isinstance(error, snapshot.Refused) else "docs-refresh-failed"
        receipt = {"state": "unavailable", "reason": reason}
        if isinstance(error, ConfigurationRefused):
            receipt.update(
                setting="DOCS_SYNC_CONFIGURATION",
                source=error.source,
                remediation="restore-configured-source-or-review-preservation-plan",
            )
    try:
        record(state, receipt)
    except Exception:
        print("Docs sync receipt unavailable; next mirror cycle will retry", file=sys.stderr)
        print("docs: state=unavailable reason=runtime changed=1", flush=True)
    # A Docs outage never changes Git's result; its separate receipt remains actionable.
    return git_status
