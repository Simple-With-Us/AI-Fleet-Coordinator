"""Private generated-library snapshots with explicit ownership and atomic promotion."""

from __future__ import annotations

import fcntl
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

MAX_FILES = 100_000
MAX_BYTES = 2 * 1024**3
MAX_FILE_BYTES = 64 * 1024**2
MAX_HEADER = 32 * 1024**2
HEX = re.compile(r"[0-9a-f]{64}")


class Refused(Exception):
    """A fixed reason token; document and provider contents never enter diagnostics."""


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode() + b"\n"


MAX_JSON_DEPTH = 32
MAX_JSON_NODES = 250_000


def parse_bounded_json(
    raw,
    *,
    reason="invalid-json",
    max_bytes=MAX_HEADER,
    max_depth=MAX_JSON_DEPTH,
    max_nodes=MAX_JSON_NODES,
):
    data = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
    require(len(data) <= max_bytes, reason)
    depth = 0
    in_string = False
    escaped = False
    for byte in data:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 92:  # backslash
                escaped = True
            elif byte == 34:  # quote
                in_string = False
        elif byte == 34:
            in_string = True
        elif byte in (91, 123):  # [ or {
            depth += 1
            require(depth <= max_depth, reason)
        elif byte in (93, 125):  # ] or }
            depth -= 1
    try:
        value = json.loads(data, parse_constant=lambda _constant: require(False, reason))
    except (ValueError, RecursionError):
        raise Refused(reason) from None
    nodes = 0
    stack = [(value, 1)]
    while stack:
        current, level = stack.pop()
        nodes += 1
        require(level <= max_depth and nodes <= max_nodes, reason)
        if isinstance(current, dict):
            for item in current.values():
                stack.append((item, level + 1))
        elif isinstance(current, list):
            for item in current:
                stack.append((item, level + 1))
    return value


def collector():
    name = "_fleet_docs_collector"
    if name not in sys.modules:
        source = Path(__file__).resolve().parents[1] / "collect-repo-documents.py"
        spec = importlib.util.spec_from_file_location(name, source)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


MAX_PATH_DEPTH = 32


def relative(value):
    require(
        isinstance(value, str) and value and "\0" not in value and "\\" not in value,
        "unsafe-snapshot-path",
    )
    path = PurePosixPath(value)
    require(
        path.parts
        and len(path.parts) <= MAX_PATH_DEPTH
        and not path.is_absolute()
        and path.as_posix() == value
        and all(part not in ("", ".", "..") for part in path.parts),
        "unsafe-snapshot-path",
    )
    return path


@contextmanager
def anchored(path, *, directory=False):
    """Open every component relative to a pinned directory descriptor without following links."""
    path = Path(os.path.abspath(path))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    current = None
    leaf = None
    try:
        try:
            current = os.open(path.anchor, flags)
            for part in path.parts[1:-1]:
                next_fd = os.open(part, flags, dir_fd=current)
                os.close(current)
                current = next_fd
            if len(path.parts) == 1:
                leaf = os.dup(current)
            else:
                leaf = os.open(
                    path.name,
                    flags if directory else os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=current,
                )
        except OSError:
            raise Refused("unsafe-library-path") from None
        yield leaf
    finally:
        if leaf is not None:
            os.close(leaf)
        if current is not None:
            os.close(current)


def create_file(root, name):
    parts = relative(name).parts
    with anchored(root, directory=True) as root_fd:
        current = os.dup(root_fd)
        try:
            for part in parts[:-1]:
                try:
                    os.mkdir(part, 0o700, dir_fd=current)
                except FileExistsError:
                    pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
                os.close(current)
                current = child
                info = os.fstat(current)
                require(
                    info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                    "unsafe-stage-directory",
                )
            return os.open(
                parts[-1],
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=current,
            )
        finally:
            os.close(current)


def fsync_directory(path):
    with anchored(path, directory=True) as fd:
        collector()._fsync_directory(path, fd=fd)


def private(path, directory=False, *, relaxed=False):
    with anchored(path, directory=directory) as fd:
        info = os.fstat(fd)
    if relaxed:
        # Peer-dropped content awaiting adoption: same owner, never group/world
        # writable. Adoption re-publishes it under the library's 0o600/0o700.
        require(
            (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            and info.st_uid == os.getuid()
            and not stat.S_IMODE(info.st_mode) & 0o022,
            "unsafe-library-entry",
        )
    else:
        require(
            (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == (0o700 if directory else 0o600),
            "unsafe-library-entry",
        )
    return info


def read_file(path, *, relaxed=False):
    with anchored(path) as fd, os.fdopen(os.dup(fd), "rb") as source:
        before = os.fstat(source.fileno())
        require(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == os.getuid()
            and (
                not stat.S_IMODE(before.st_mode) & 0o022
                if relaxed
                else stat.S_IMODE(before.st_mode) == 0o600
            )
            and before.st_size <= MAX_FILE_BYTES,
            "unsafe-library-entry",
        )
        data = source.read(MAX_FILE_BYTES + 1)
        after = os.fstat(source.fileno())
    require(
        len(data) == before.st_size
        and (before.st_ino, before.st_size, before.st_mtime_ns)
        == (after.st_ino, after.st_size, after.st_mtime_ns),
        "library-changed-during-read",
    )
    return data


RECEIVER_ARTIFACT_NAMES = {".generated-docs-sync.lock", ".generated-docs-transaction.json"}


def inventory(root, *, relaxed=False):
    private(root, directory=True, relaxed=relaxed)
    require(not (root / ".collector-transaction").exists(), "collector-transaction-pending")
    files, total = {}, 0
    for directory, dirs, names in os.walk(root, followlinks=False):
        for name in dirs:
            private(Path(directory) / name, directory=True, relaxed=relaxed)
        for name in names:
            if name in RECEIVER_ARTIFACT_NAMES:
                # Receiver lock/transaction artifacts may sit inside the root
                # after the Generated -> Docs retarget; they are never content.
                continue
            path = Path(directory) / name
            data = read_file(path, relaxed=relaxed)
            key = path.relative_to(root).as_posix()
            relative(key)
            files[key] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
            total += len(data)
            require(len(files) <= MAX_FILES and total <= MAX_BYTES, "snapshot-size-bound")
    return {
        "schema": 1,
        "files": files,
        "sha256": hashlib.sha256(canonical(files)).hexdigest(),
        "bytes": total,
    }


def validate_generated(root):
    """Recognize every existing file before allowing any replacement or deletion."""
    current = inventory(root)
    c = collector()
    expected = set()
    repositories = []
    if ".collector.lock" in current["files"]:
        require(read_file(root / ".collector.lock") == b"", "collector-lock-has-content")
        expected.add(".collector.lock")
    for repo_root in sorted(root.iterdir()):
        if not repo_root.is_dir():
            continue
        if repo_root.name.casefold() == "private" or not (repo_root / "manifest.json").exists():
            prefix = repo_root.name + "/"
            expected.update(name for name in current["files"] if name.startswith(prefix))
            continue
        manifest = c.parse_existing_manifest(read_file(repo_root / "manifest.json"), repo_root.name)
        require(bool(manifest), "unknown-library-directory")
        owner, name = manifest["owner_repo"].split("/", 1)
        info = c.RepoInfo(Path("."), owner, name, manifest["source_ref"], manifest["source_commit"])
        repositories.append((info, manifest))
        expected.add(repo_root.name + "/manifest.json")
        for key, record in manifest.get("files", {}).items():
            relative(key)
            is_v1_key = key.startswith("documents/")
            is_v2_key = (
                isinstance(record, dict)
                and record.get("layout_path") == key
                and bool(re.fullmatch(r"[a-z]+/\d{4}-\d{2}-\d{2}-[^/]+", key))
            )
            require(
                (is_v1_key or is_v2_key)
                and isinstance(record, dict)
                and HEX.fullmatch(record.get("sha256", "")),
                "unrecognized-document-record",
            )
            require(
                current["files"].get(repo_root.name + "/" + key, {}).get("sha256")
                == record["sha256"],
                "generated-document-edited",
            )
            expected.add(repo_root.name + "/" + key)
        catalog = None
        if manifest.get("collection_policy_id"):
            data = read_file(repo_root / "catalog.json")
            require(
                hashlib.sha256(data).hexdigest() == manifest.get("catalog_sha256"),
                "generated-catalog-edited",
            )
            catalog = parse_bounded_json(data, reason="unrecognized-catalog")
            require(isinstance(catalog, dict), "unrecognized-catalog")
            require(
                catalog.get("source_commit") == manifest["source_commit"]
                and catalog.get("owner_repo") == manifest["owner_repo"],
                "catalog-provenance-mismatch",
            )
            expected.add(repo_root.name + "/catalog.json")
        readme = (
            c._repo_readme(info, manifest, catalog)
            if catalog is not None
            else c._legacy_repo_readme(info, manifest)
        )
        require(read_file(repo_root / "README.md") == readme, "generated-readme-edited")
        expected.add(repo_root.name + "/README.md")
        versions_dir = repo_root / ".versions"
        if not versions_dir.is_dir():
            versions_dir = repo_root / "reports"
        require(versions_dir.is_dir(), "version-history-missing")
        reports = versions_dir
        for version in reports.iterdir():
            require(version.is_dir(), "unknown-version-entry")
            past = c.parse_existing_manifest(read_file(version / "manifest.json"), repo_root.name)
            require(
                past and c._manifest_version_key(past) == version.name,
                "version-provenance-mismatch",
            )
            prefix = repo_root.name + "/" + reports.name + "/" + version.name + "/"
            expected.add(prefix + "manifest.json")
            past_owner, past_name = past["owner_repo"].split("/", 1)
            past_info = c.RepoInfo(
                Path("."), past_owner, past_name, past["source_ref"], past["source_commit"]
            )
            readme = (
                c._version_readme(past_info, past)
                if past.get("collection_policy_id")
                else c._legacy_version_readme(past_info, past)
            )
            require(read_file(version / "README.md") == readme, "version-readme-edited")
            expected.add(prefix + "README.md")
            if past.get("collection_policy_id"):
                data = read_file(version / "catalog.json")
                require(
                    hashlib.sha256(data).hexdigest() == past.get("catalog_sha256"),
                    "version-catalog-edited",
                )
                expected.add(prefix + "catalog.json")
        version = reports / c._manifest_version_key(manifest)
        # Versioned snapshots capture the source commit only; peer-adopted
        # drops overlay the live manifest independently of any commit.
        live_source_only = c._json_bytes(
            {
                **manifest,
                "files": {
                    key: record
                    for key, record in manifest.get("files", {}).items()
                    if record.get("origin") != "drop"
                },
            }
        )
        require(
            read_file(version / "manifest.json") == live_source_only,
            "current-version-mismatch",
        )
    require(repositories, "empty-or-unrecognized-library")
    require(
        read_file(root / "README.md") == c._root_readme(repositories),
        "generated-root-readme-edited",
    )
    expected.add("README.md")
    require(expected == set(current["files"]), "unknown-or-missing-library-files")
    return current


EMIT_MAX_BYTES = 256 * 1024**2

# Top-level folders of the library that exist only on the machine that owns
# them. They are never uploaded in a sender snapshot. The receiver keeps its own
# through promotion because the emit classifies them as undeclared additions.
LOCAL_ONLY_TOP_LEVEL = frozenset({"private"})


def is_local_only(name):
    parts = PurePosixPath(name).parts
    return len(parts) > 1 and parts[0].casefold() in LOCAL_ONLY_TOP_LEVEL


def sync_view(library):
    """The part of a validated library that may leave this machine."""
    files = {name: r for name, r in library["files"].items() if not is_local_only(name)}
    return {
        **library,
        "files": files,
        "sha256": hashlib.sha256(canonical(files)).hexdigest(),
        "bytes": sum(r["size"] for r in files.values()),
    }


def expected_tree(root):
    """Tolerant twin of validate_generated: expected path -> {sha256, kind}.

    Content drift is reported, never refused here; structural corruption that
    makes expectations unknowable refuses, matching the fail-closed contract."""
    c = collector()
    expected = {}

    def put(name, digest, kind):
        expected[name] = {"sha256": digest, "kind": kind}

    if not root.is_dir() or root.is_symlink():
        return expected
    if (root / ".collector.lock").exists() or (root / ".collector.lock").is_symlink():
        put(".collector.lock", hashlib.sha256(b"").hexdigest(), "artifact")
    repositories = []
    for repo_root in sorted(root.iterdir()):
        if not repo_root.is_dir() or repo_root.is_symlink():
            continue
        if repo_root.name.casefold() == "private" or not (repo_root / "manifest.json").exists():
            continue
        prefix = repo_root.name + "/"
        manifest_bytes = read_file(repo_root / "manifest.json")
        manifest = c.parse_existing_manifest(manifest_bytes, repo_root.name)
        require(bool(manifest), "peer-manifest-unreadable")
        put(prefix + "manifest.json", hashlib.sha256(manifest_bytes).hexdigest(), "artifact")
        for key, record in manifest.get("files", {}).items():
            relative(key)
            require(
                isinstance(record, dict) and HEX.fullmatch(record.get("sha256", "")),
                "peer-manifest-unreadable",
            )
            put(prefix + key, record["sha256"], "document")
        owner, name = manifest["owner_repo"].split("/", 1)
        info = c.RepoInfo(Path("."), owner, name, manifest["source_ref"], manifest["source_commit"])
        repositories.append((info, manifest))
        catalog = None
        if manifest.get("collection_policy_id"):
            data = read_file(repo_root / "catalog.json")
            put(prefix + "catalog.json", hashlib.sha256(data).hexdigest(), "artifact")
            catalog = parse_bounded_json(data, reason="peer-manifest-unreadable")
        readme = (
            c._repo_readme(info, manifest, catalog)
            if catalog is not None
            else c._legacy_repo_readme(info, manifest)
        )
        put(prefix + "README.md", hashlib.sha256(readme).hexdigest(), "artifact")
        versions_dir = repo_root / ".versions"
        if not versions_dir.is_dir():
            versions_dir = repo_root / "reports"
        if versions_dir.is_dir() and not versions_dir.is_symlink():
            for version in sorted(versions_dir.iterdir()):
                if not version.is_dir() or version.is_symlink():
                    continue
                try:
                    past_bytes = read_file(version / "manifest.json")
                except (OSError, Refused):
                    continue
                past = c.parse_existing_manifest(past_bytes, repo_root.name)
                if not past or c._manifest_version_key(past) != version.name:
                    continue
                vprefix = prefix + versions_dir.name + "/" + version.name + "/"
                put(vprefix + "manifest.json", hashlib.sha256(past_bytes).hexdigest(), "artifact")
                past_owner, past_name = past["owner_repo"].split("/", 1)
                past_info = c.RepoInfo(
                    Path("."), past_owner, past_name, past["source_ref"], past["source_commit"]
                )
                vreadme = (
                    c._version_readme(past_info, past)
                    if past.get("collection_policy_id")
                    else c._legacy_version_readme(past_info, past)
                )
                put(vprefix + "README.md", hashlib.sha256(vreadme).hexdigest(), "artifact")
                if past.get("collection_policy_id"):
                    try:
                        vdata = read_file(version / "catalog.json")
                    except (OSError, Refused):
                        continue
                    put(vprefix + "catalog.json", hashlib.sha256(vdata).hexdigest(), "artifact")
    require(repositories, "empty-or-unrecognized-library")
    put("README.md", hashlib.sha256(c._root_readme(repositories)).hexdigest(), "artifact")
    return expected


def classify_library(root):
    """Classify the current root against its generated expectations.

    Returns the untouched generated subset, Mac-side edits at generated
    document paths, unfiled additions, and deleted generated documents.
    Tampered generated artifacts refuse: they are corruption, not content."""
    current = inventory(root, relaxed=True)
    expected = expected_tree(root)
    generated, changed, added, missing, artifact_drift = {}, {}, {}, [], []
    expected_hashes = {}
    for name, record in expected.items():
        on_disk = current["files"].get(name)
        if on_disk is None:
            if record["kind"] == "document":
                missing.append(name)
                expected_hashes[name] = record["sha256"]
        elif on_disk["sha256"] == record["sha256"]:
            generated[name] = on_disk
        elif record["kind"] == "document":
            changed[name] = {**on_disk, "expected_sha256": record["sha256"]}
            expected_hashes[name] = record["sha256"]
        else:
            artifact_drift.append(name)
    for name, record in current["files"].items():
        # Local-only folders never leave this machine, so a drop there is not drift.
        if name not in expected and not is_local_only(name):
            added[name] = record
    require(not artifact_drift, "peer-artifact-drift")
    base = hashlib.sha256(canonical(generated)).hexdigest() if generated else None
    return {
        "generated": generated,
        "changed": changed,
        "added": added,
        "missing": sorted(missing),
        "base_sha256": base,
        "expected": expected_hashes,
    }


def emit_state_path(root):
    return root.parent / ".generated-docs-emit.json"


def build_emit(root, output):
    """Stream one emit document: a JSON header line then a tar of added/changed
    contents. The caller holds receiver_lock. Content beyond EMIT_MAX_BYTES is
    listed as deferred (hashes only) so the sender preserves it for a later
    sweep. Nothing here mutates the library; only the emit receipt marker is
    written, after the stream is complete."""
    recover(root)
    classification = classify_library(root)
    state_path = emit_state_path(root)
    first_emit = not state_path.exists()
    carried = {}
    deferred = {}
    total = 0
    for name in sorted(set(classification["added"]) | set(classification["changed"])):
        record = classification["added"].get(name) or classification["changed"][name]
        if total + record["size"] > EMIT_MAX_BYTES:
            deferred[name] = {"sha256": record["sha256"], "size": record["size"]}
            continue
        carried[name] = record
        total += record["size"]
    header = {
        "schema": 1,
        "base_sha256": classification["base_sha256"],
        "first_emit": first_emit,
        "added": {
            name: {"sha256": r["sha256"], "size": r["size"]}
            for name, r in classification["added"].items()
        },
        "changed": {
            name: {"sha256": r["sha256"], "size": r["size"]}
            for name, r in classification["changed"].items()
        },
        "missing": classification["missing"],
        # The generated hash each edit or delete was made against, so the
        # puller can refuse to overwrite a library copy that has moved on.
        "expected": classification["expected"],
        "carried": sorted(carried),
        "deferred": deferred,
    }
    output.write(canonical(header))
    with tarfile.open(fileobj=output, mode="w|") as archive:
        for name in sorted(carried):
            data = read_file(root / name, relaxed=True)
            record = carried[name]
            require(
                len(data) == record["size"]
                and hashlib.sha256(data).hexdigest() == record["sha256"],
                "peer-library-changed-during-emit",
            )
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = 0o600
            archive.addfile(member, io.BytesIO(data))
    atomic_write(root.parent, state_path.name, canonical({"schema": 1, "emitted": True}))


@contextmanager
def receiver_lock(root):
    require(root.name == "Docs", "unsafe-docs-root")
    if not root.parent.exists() and not root.parent.is_symlink():
        grandparent = root.parent.parent
        require(grandparent.is_dir() and not grandparent.is_symlink(), "unsafe-docs-root")
        gp_info = grandparent.lstat()
        require(
            gp_info.st_uid == os.getuid() and not gp_info.st_mode & 0o022,
            "unsafe-generated-parent",
        )
        root.parent.mkdir(mode=0o700, exist_ok=True)
    require(root.parent.is_dir() and not root.parent.is_symlink(), "unsafe-docs-root")
    parent = root.parent.lstat()
    require(parent.st_uid == os.getuid() and not parent.st_mode & 0o022, "unsafe-generated-parent")
    path = root.parent / ".generated-docs-sync.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600,
            "unsafe-receiver-lock",
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refused("receiver-already-running") from None
        yield
    finally:
        os.close(fd)


def validate_manifest(value):
    require(
        isinstance(value, dict)
        and value.get("schema") == 1
        and isinstance(value.get("files"), dict),
        "invalid-snapshot-manifest",
    )
    require(0 < len(value["files"]) <= MAX_FILES, "snapshot-size-bound")
    total = 0
    for name, record in value["files"].items():
        relative(name)
        require(
            isinstance(record, dict)
            and set(record) == {"sha256", "size"}
            and isinstance(record["sha256"], str)
            and HEX.fullmatch(record["sha256"])
            and type(record["size"]) is int
            and 0 <= record["size"] <= MAX_FILE_BYTES,
            "invalid-snapshot-record",
        )
        total += record["size"]
    require(
        total <= MAX_BYTES
        and value.get("bytes") == total
        and value.get("sha256") == hashlib.sha256(canonical(value["files"])).hexdigest(),
        "snapshot-digest-mismatch",
    )
    return value


def transaction_path(root):
    return root.parent / ".generated-docs-transaction.json"


def atomic_write(parent, name, data, *, directory_fd=None):
    """Publish complete private metadata only after its file and parent are durable."""
    require(relative(name).name == name, "unsafe-metadata-name")
    temporary = ".generated-docs-stage-write-" + uuid.uuid4().hex

    def write(fd):
        created = False
        try:
            output_fd = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
            )
            created = True
            with os.fdopen(output_fd, "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
        finally:
            if created:
                try:
                    os.unlink(temporary, dir_fd=fd)
                except FileNotFoundError:
                    pass

    if directory_fd is not None:
        write(directory_fd)
    else:
        with anchored(parent, directory=True) as fd:
            write(fd)


def save_transaction(root, stage, backup, before, after):
    document = {
        "schema": 1,
        "stage": stage.name,
        "backup": backup.name,
        "before": before,
        "after": after,
    }
    require(
        not transaction_path(root).exists() and not transaction_path(root).is_symlink(),
        "transaction-already-exists",
    )
    atomic_write(root.parent, transaction_path(root).name, canonical(document))


def adopt_legacy_generated_root(root, *, rename=os.rename):
    """One-time move of a pre-v2 Generated/ receiver library into the Docs root.

    The legacy subtree must validate as a generated library before anything
    moves. Sibling entries outside Generated (legacy documents awaiting the
    two-way sync) are left untouched; only a name collision refuses, leaving
    every byte where it is. Unknown siblings keep receive() failing closed on
    its own validation until the pull stage adopts them."""
    legacy = root / "Generated"
    if not root.is_dir() or root.is_symlink() or not legacy.is_dir() or legacy.is_symlink():
        return
    validate_generated(legacy)
    for entry in sorted(legacy.iterdir()):
        target = root / entry.name
        require(not target.exists() and not target.is_symlink(), "legacy-generated-collision")
    for entry in sorted(legacy.iterdir()):
        rename(entry, root / entry.name)
    fsync_directory(root)
    legacy.rmdir()
    fsync_directory(root)


def _recorded_sha(path, *, relaxed):
    """Hash a tree the way the transaction recorded it.

    A mirrored receive journals the pre-swap tree with inventory(relaxed=True),
    so only that "before" tree is read relaxed. The staged "after" tree is
    hashed strictly, exactly as receive recorded it.
    """
    return inventory(path, relaxed=relaxed)["sha256"]


def recover(root, *, rename=os.rename):
    """Recover only the exact recorded generated-tree transaction, preserving edited output."""
    adopt_legacy_generated_root(root, rename=rename)
    path = transaction_path(root)
    if not path.exists() and not path.is_symlink():
        return
    document = parse_bounded_json(read_file(path), reason="unrecognized-receiver-transaction")
    require(
        document.get("schema") == 1
        and isinstance(document.get("after"), str)
        and HEX.fullmatch(document["after"])
        and (
            document.get("before") is None
            or isinstance(document["before"], str)
            and HEX.fullmatch(document["before"])
        ),
        "unrecognized-receiver-transaction",
    )
    for key, prefix in (("stage", ".generated-docs-stage-"), ("backup", ".generated-docs-backup-")):
        name = document.get(key)
        require(
            isinstance(name, str)
            and name.startswith(prefix)
            and re.fullmatch(r"[A-Za-z0-9._-]+", name),
            "unsafe-transaction-path",
        )
    stage, backup = root.parent / document["stage"], root.parent / document["backup"]
    if not root.exists() and backup.exists():
        require(
            _recorded_sha(backup, relaxed=True) == document["before"],
            "backup-edited-preserve-transaction",
        )
        rename(backup, root)
        fsync_directory(root.parent)
    actual = _recorded_sha(root, relaxed=True) if root.exists() else None
    require(actual in (document["before"], document["after"]), "output-edited-preserve-transaction")
    if actual == document["after"] and (actual != document["before"] or backup.exists()):
        # Only the recorded "before" tree may be read relaxed. A root that is
        # the "after" tree, or that sits beside a backup (so it is the promoted
        # tree), must also pass the strict check, even when before and after
        # share one content hash.
        require(
            _recorded_sha(root, relaxed=False) == document["after"],
            "output-edited-preserve-transaction",
        )
    if backup.exists():
        require(
            actual == document["after"]
            and _recorded_sha(backup, relaxed=True) == document["before"],
            "ambiguous-backup-preserve-transaction",
        )
        shutil.rmtree(backup)
        fsync_directory(root.parent)
    if stage.exists():
        require(
            _recorded_sha(stage, relaxed=False) == document["after"],
            "stage-edited-preserve-transaction",
        )
        shutil.rmtree(stage)
        fsync_directory(root.parent)
    path.unlink()
    fsync_directory(root.parent)


def write_snapshot(root, manifest, output, base_sha256, mirror=None):
    envelope = {"manifest": manifest, "base_sha256": base_sha256}
    if mirror is not None:
        envelope["mirror"] = mirror
    output.write(canonical(envelope))
    with tarfile.open(fileobj=output, mode="w|") as archive:
        for name, record in sorted(manifest["files"].items()):
            data = read_file(root / name)
            require(
                len(data) == record["size"]
                and hashlib.sha256(data).hexdigest() == record["sha256"],
                "source-snapshot-changed",
            )
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = 0o600
            archive.addfile(member, io.BytesIO(data))


def validate_mirror(value):
    require(isinstance(value, dict), "invalid-mirror-section")
    require(set(value) <= {"added", "changed", "missing", "preserve"}, "invalid-mirror-section")
    out = {}
    for section in ("added", "changed", "preserve"):
        entries = value.get(section, {})
        require(isinstance(entries, dict), "invalid-mirror-section")
        clean = {}
        for name, record in entries.items():
            relative(name)
            require(
                isinstance(record, dict)
                and set(record) == {"sha256", "size"}
                and HEX.fullmatch(record.get("sha256", ""))
                and type(record.get("size")) is int
                and 0 <= record["size"] <= MAX_FILE_BYTES,
                "invalid-mirror-record",
            )
            clean[name] = record
        out[section] = clean
    missing = value.get("missing", [])
    require(
        isinstance(missing, list) and all(isinstance(name, str) for name in missing),
        "invalid-mirror-section",
    )
    for name in missing:
        relative(name)
    out["missing"] = sorted(missing)
    require(not set(out["added"]) & set(out["changed"]), "mirror-sections-overlap")
    declared = set(out["added"]) | set(out["changed"])
    # A held path is declared as added/changed AND preserved with the same
    # record: the sender saw the content and chose to keep it in place.
    for name, record in out["preserve"].items():
        current = out["added"].get(name) or out["changed"].get(name)
        require(current == record, "mirror-preserve-undeclared")
    require(not declared & set(out["missing"]), "mirror-sections-overlap")
    require(not set(out["preserve"]) & set(out["missing"]), "mirror-sections-overlap")
    return out


def receive(root, source, *, rename=os.rename):
    """The caller holds receiver_lock through validation, staging and promotion."""
    recover(root, rename=rename)
    header = source.readline(MAX_HEADER + 1)
    require(len(header) <= MAX_HEADER and header.endswith(b"\n"), "snapshot-header-bound")
    envelope = parse_bounded_json(header, reason="snapshot-header-bound")
    require(isinstance(envelope, dict), "invalid-snapshot-envelope")
    desired = validate_manifest(envelope.get("manifest"))
    mirror = envelope.get("mirror")
    if mirror is not None:
        mirror = validate_mirror(mirror)
    # A peer that does not honor the local-only scope must not stage or promote
    # a local-only entry over this machine's own; reject before anything is staged.
    require(
        not any(is_local_only(name) for name in desired["files"]),
        "local-only-in-snapshot",
    )
    if mirror is not None:
        require(
            not any(
                is_local_only(name)
                for section in ("added", "changed", "preserve")
                for name in mirror[section]
            )
            and not any(is_local_only(name) for name in mirror["missing"]),
            "local-only-in-mirror",
        )
    classification = None
    if mirror is None:
        before = validate_generated(root) if root.exists() else None
        require(
            envelope.get("base_sha256") == (before["sha256"] if before else None),
            "destination-changed",
        )
    else:
        # Mirror mode: the sender adopted this peer's drift; verify the actual
        # drift matches the declaration exactly, then account for every byte.
        if root.exists():
            classification = classify_library(root)
            require(
                {
                    name: {"sha256": r["sha256"], "size": r["size"]}
                    for name, r in classification["added"].items()
                }
                == mirror["added"]
                and {
                    name: {"sha256": r["sha256"], "size": r["size"]}
                    for name, r in classification["changed"].items()
                }
                == mirror["changed"]
                and classification["missing"] == mirror["missing"],
                "destination-changed",
            )
            before = inventory(root, relaxed=True)
            require(
                envelope.get("base_sha256") == classification["base_sha256"],
                "destination-changed",
            )
        else:
            require(
                not mirror["added"]
                and not mirror["changed"]
                and not mirror["missing"]
                and not mirror["preserve"],
                "destination-changed",
            )
            before = None
        desired_hashes = {record["sha256"] for record in desired["files"].values()}
        for section in ("added", "changed"):
            for name, record in mirror[section].items():
                kept = mirror["preserve"].get(name)
                require(
                    record["sha256"] in desired_hashes
                    or (kept is not None and kept["sha256"] == record["sha256"]),
                    "mirror-adoption-unaccounted",
                )
        require(not set(mirror["preserve"]) & set(desired["files"]), "mirror-preserve-conflict")
    if before:

        def _desired_history_record(name):
            record = desired["files"].get(name)
            if record is not None:
                return record
            parts = Path(name).parts
            if parts[1] == "reports":
                # A sender that migrated to the v2 layout moved its history from
                # reports/ to .versions/; accept the same file at its new path.
                migrated = str(Path(parts[0], ".versions", *parts[2:]))
                return desired["files"].get(migrated)
            return None

        history_source = (
            classification["generated"] if classification is not None else before["files"]
        )
        require(
            all(
                _desired_history_record(name) == record
                for name, record in history_source.items()
                if len(Path(name).parts) >= 4 and Path(name).parts[1] in {"reports", ".versions"}
            ),
            "immutable-history-missing-or-changed",
        )
    stage = Path(tempfile.mkdtemp(prefix=".generated-docs-stage-", dir=root.parent))
    backup = root.with_name(".generated-docs-backup-" + uuid.uuid4().hex)
    moved = False
    try:
        seen = set()
        with tarfile.open(fileobj=source, mode="r|") as archive:
            for member in archive:
                relative(member.name)
                require(
                    member.isfile()
                    and not member.issparse()
                    and member.name not in seen
                    and member.name in desired["files"],
                    "unsafe-archive-member",
                )
                record = desired["files"][member.name]
                require(member.size == record["size"], "archive-size-mismatch")
                fd = create_file(stage, member.name)
                digest = hashlib.sha256()
                with archive.extractfile(member) as content, os.fdopen(fd, "wb") as output:
                    while True:
                        block = content.read(1024 * 1024)
                        if not block:
                            break
                        output.write(block)
                        digest.update(block)
                    output.flush()
                    os.fsync(output.fileno())
                require(digest.hexdigest() == record["sha256"], "archive-content-mismatch")
                seen.add(member.name)
        require(seen == set(desired["files"]), "archive-files-missing")
        for directory, _, _ in os.walk(stage, topdown=False):
            fsync_directory(Path(directory))
        fsync_directory(root.parent)
        require(validate_generated(stage)["sha256"] == desired["sha256"], "staged-library-invalid")
        if mirror is not None and mirror["preserve"]:
            for name, record in sorted(mirror["preserve"].items()):
                data = read_file(root / name, relaxed=True)
                require(
                    len(data) == record["size"]
                    and hashlib.sha256(data).hexdigest() == record["sha256"],
                    "preserve-changed-during-transfer",
                )
                fd = create_file(stage, name)
                with os.fdopen(fd, "wb") as preserved:
                    preserved.write(data)
                    preserved.flush()
                    os.fsync(preserved.fileno())
            fsync_directory(stage)
        # This machine's own local-only folders ride through promotion untouched.
        local_records = {}
        for name, record in sorted(((before or {}).get("files") or {}).items()):
            if not is_local_only(name):
                continue
            data = read_file(root / name, relaxed=True)
            require(
                len(data) == record["size"]
                and hashlib.sha256(data).hexdigest() == record["sha256"],
                "local-only-changed-during-transfer",
            )
            fd = create_file(stage, name)
            with os.fdopen(fd, "wb") as kept:
                kept.write(data)
                kept.flush()
                os.fsync(kept.fileno())
            local_records[name] = {"sha256": record["sha256"], "size": record["size"]}
        if local_records:
            for directory, _, _ in os.walk(stage, topdown=False):
                fsync_directory(Path(directory))
            fsync_directory(stage)
        after_sha = inventory(stage)["sha256"]
        if mirror is None:
            require(
                (validate_generated(root)["sha256"] if root.exists() else None)
                == (before["sha256"] if before else None),
                "destination-changed-during-transfer",
            )
        else:
            require(
                (classify_library(root)["base_sha256"] if root.exists() else None)
                == envelope.get("base_sha256"),
                "destination-changed-during-transfer",
            )
        save_transaction(root, stage, backup, before["sha256"] if before else None, after_sha)
        if root.exists():
            rename(root, backup)
            fsync_directory(root.parent)
            moved = True
        try:
            rename(stage, root)
            fsync_directory(root.parent)
        except BaseException:
            if moved:
                rename(backup, root)
                fsync_directory(root.parent)
            raise
        result = inventory(root)
        if mirror is None:
            require(
                result["files"] == {**desired["files"], **local_records},
                "promoted-snapshot-mismatch",
            )
        else:
            require(
                all(
                    result["files"].get(name, {}).get("sha256") == record["sha256"]
                    for name, record in desired["files"].items()
                )
                and all(
                    result["files"].get(name, {}).get("sha256") == record["sha256"]
                    for name, record in mirror["preserve"].items()
                )
                and len(result["files"])
                == len(desired["files"]) + len(mirror["preserve"]) + len(local_records),
                "promoted-snapshot-mismatch",
            )
        if moved:
            if mirror is None:
                require(
                    validate_generated(backup)["sha256"] == before["sha256"],
                    "backup-changed-preserve-it",
                )
            else:
                require(
                    inventory(backup, relaxed=True)["sha256"] == before["sha256"],
                    "backup-changed-preserve-it",
                )
            shutil.rmtree(backup)
            fsync_directory(root.parent)
        transaction_path(root).unlink()
        fsync_directory(root.parent)
        receipt = {
            "state": "synced",
            "sha256": result["sha256"],
            "files": len(result["files"]),
            "bytes": result["bytes"],
        }
        if mirror is not None or local_records:
            # The sender's receipt contract pins the library manifest; preserved
            # peer files and local-only folders ride along under the full-root hash.
            receipt.update(
                sha256=desired["sha256"],
                files=len(desired["files"]),
                bytes=desired["bytes"],
                preserved=len(mirror["preserve"]) if mirror is not None else 0,
                root_sha256=result["sha256"],
            )
        return receipt
    finally:
        if stage.exists() and not transaction_path(root).exists():
            shutil.rmtree(stage)
            fsync_directory(root.parent)
