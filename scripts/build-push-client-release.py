"""Build a finite offline push client from pinned inputs. Never install it."""

import argparse
import ast
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

BASE = {
    "scripts/simple-git": "7c375cbe1b13c836b382871e05f63a4ceb5590a3d967912ddc000ec42a873a92",
    "scripts/git-tools/git": "fb1b0b85d5d8f8ae1551c74a6813ff6bd7fbc8d9d2dd40b12a6939a5748266e6",
    "scripts/git-tools/catalog.json": "a92812f6893791957552246167fe6f46baaf198f73f0d5be427f668ce05971ea",
    "scripts/git-tools/export_catalog.py": "727f0e66aee78660c01cb9d36e5861a547fd2d962664e54f1397e9d4d57ceed9",
    "scripts/simple_tools/secretscan.py": "b6a1bed9a15f1009768b8cc4e1cc9a60068d565994451c57ed51b1f40d98a8db",
}
INPUTS = {
    "git": "dca54aadfd668d42a0e28814c6b79061b1b748c96d02b1de54a1714554767969",
    "catalog.json": "dc23ca30cfbf1fe38fee1db86dd94cc4a70dc63be2d706d2abeacf22cdd4a285",
}
RESULTS = dict(
    BASE,
    **{
        "scripts/git-tools/git": "c14dcb15634b2fb9dafdbbf6aac355a9c843048c6f6c684d860790031b27cfbb",
        "scripts/git-tools/catalog.json": "ff58292d779ce8f1738ece13f51c131c097fbddd8054d3287fcccc5009978be6",
    },
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def checked(root, name, expected):
    root = Path(root)
    if not root.is_dir() or root.is_symlink():
        raise ValueError("input root must be a real directory")
    path = root / name
    # Reject links inside the declared input root, not aliases above it (/tmp on macOS).
    part = path
    while part != root:
        if part.is_symlink():
            raise ValueError("symlink in input path")
        part = part.parent
    data = path.read_bytes()
    if digest(data) != expected:
        raise ValueError("input digest mismatch: " + name)
    return data


def once(text, old, new):
    if text.count(old) != 1:
        raise ValueError("source anchor mismatch")
    return text.replace(old, new, 1)


def transform(text, source):
    start, stop = "_KNOWN_PATTERN_DIGESTS = frozenset(", "\n\n\ndef _pattern_known"
    block = source[source.index(start) : source.index(stop)]
    # Fail closed: the spliced block must be exactly one assignment of a frozenset of 64-hex strings.
    tree = ast.parse(block)
    ok = len(tree.body) == 1 and isinstance(tree.body[0], ast.Assign)
    if ok:
        node = tree.body[0]
        call = node.value
        ok = (
            [t.id for t in node.targets if isinstance(t, ast.Name)] == ["_KNOWN_PATTERN_DIGESTS"]
            and len(node.targets) == 1
            and isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
            and call.func.id == "frozenset"
            and len(call.args) == 1
            and not call.keywords
            and isinstance(call.args[0], (ast.Tuple, ast.Set, ast.List))
            and len(call.args[0].elts) > 0
            and all(
                isinstance(e, ast.Constant)
                and isinstance(e.value, str)
                and len(e.value) == 64
                and all(c in "0123456789abcdef" for c in e.value)
                for e in call.args[0].elts
            )
        )
    if not ok:
        raise ValueError("digest block is not a plain frozenset of digests")
    text = once(text, text[text.index(start) : text.index(stop)], block)
    nodes = {
        n.name: n for n in ast.parse(source).body if isinstance(n, (ast.FunctionDef, ast.ClassDef))
    }

    def segment(name):
        return ast.get_source_segment(source, nodes[name]) + "\n\n"

    limits_start, limits_stop = "INPUT_LIMITS = {", "\n}\n"
    limits = source[
        source.index(limits_start) : source.index(limits_stop, source.index(limits_start))
    ]
    old_limits = text[text.index(limits_start) : text.index(limits_stop, text.index(limits_start))]
    # Fail closed: the spliced block must be one plain dict of string keys and integer expressions.
    plain = (ast.Dict, ast.Constant, ast.BinOp, ast.Mult, ast.Load)
    node = ast.parse(limits + "\n}").body[0]
    if not isinstance(node, ast.Assign) or not all(
        isinstance(n, plain) for n in ast.walk(node.value)
    ):
        raise ValueError("input limits block is not a plain dict of constants")
    text = once(text, old_limits, limits)
    section = source[
        source.index("PUSH_MAX_COMMITS =") : source.index(
            "# A report, never a merge authorization."
        )
    ]
    text = once(
        text,
        "# A report, never a merge authorization.",
        section + "# A report, never a merge authorization.",
    )
    text = once(text, "def env(name: str)", segment("HostedToolExit") + "def env(name: str)")
    anchor = "# ----------------------------------------------------------------- answer parsing (mirrors board)"
    text = once(text, anchor, segment("_refusal_reason_of") + anchor)
    old = '        die(f"{tool} failed on the hosted server: {shown}{detail}{after}{note}", EXIT_ERROR)'
    new = """        reason = _refusal_reason_of(result) if code == "relay_refused" else None
        sys.stderr.write(
            f"{prog()}: {tool} failed on the hosted server: {shown}{detail}{after}{note}\\n"
        )
        status = re.search(r", github_status=([0-9]{3})\\)\\Z", detail)
        raise HostedToolExit(EXIT_ERROR, shown, reason, int(status.group(1)) if status else None)"""
    text = once(text, old, new)
    parser = next(
        n
        for n in ast.parse(text).body
        if isinstance(n, ast.FunctionDef) and n.name == "build_parser"
    )
    text = once(
        text,
        ast.get_source_segment(text, parser),
        ast.get_source_segment(source, nodes["build_parser"]),
    )
    text = once(
        text,
        "    a = build_parser().parse_args(argv)\n",
        '    a = build_parser().parse_args(argv)\n    if a.cmd == "push":\n        _push_refuse_early(a)\n',
    )
    text = once(
        text,
        "overall_deadline = time.monotonic() + OVERALL_DEADLINE_S",
        'overall_deadline = time.monotonic() + (PUSH_DEADLINE_S if a.cmd == "push" else OVERALL_DEADLINE_S)',
    )
    text = once(
        text,
        '    if a.cmd == "list":\n',
        '    if a.cmd == "push":\n        return cmd_push(tools, a, bearer, server_seat, overall_deadline)\n    if a.cmd == "list":\n',
    )
    compile(text, "push-candidate", "exec")
    return text


def fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path, data, mode):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        fsync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def build(baseline, inputs, destination):
    payload = {name: checked(baseline, name, expected) for name, expected in BASE.items()}
    source = {name: checked(inputs, name, expected) for name, expected in INPUTS.items()}
    impl = "scripts/git-tools/git"
    payload[impl] = transform(payload[impl].decode(), source["git"].decode()).encode()
    catalog = "scripts/git-tools/catalog.json"
    base, newer = json.loads(payload[catalog]), json.loads(source["catalog.json"])
    names = {"gr_wf_git_tree_create", "gr_wf_git_blob_create"}
    replacement = {t["name"]: t for t in newer["tools"] if t["name"] in names}
    if len(replacement) != 2:
        raise ValueError("missing schemas")
    for i, tool in enumerate(base["tools"]):
        if tool["name"] in replacement:
            base["tools"][i] = replacement[tool["name"]]
    payload[catalog] = (json.dumps(base, indent=1) + "\n").encode()
    if {name: digest(data) for name, data in payload.items()} != RESULTS:
        raise ValueError("result digest mismatch")
    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise ValueError("destination exists")
    # Parent aliases are ordinary operator paths; canonicalize before creating output.
    destination = destination.parent.resolve(strict=True) / destination.name
    destination.mkdir(mode=0o700)
    for name, data in payload.items():
        path = destination / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(path, data, 0o755 if name in ("scripts/simple-git", impl) else 0o644)
    manifest = {
        "baseline": "f17794b5008cb7052f243f35a7da751dd1d11fe1",
        "source_merge": "c92db57b12c231d6cd0b473233adc6430f6baed6",
        "input_source": "740e4f541fa74eb9fc1b29ebaae97117976ca100",
        "activation_performed": False,
        "files": RESULTS,
        "state": "UNREVIEWED_NOT_INSTALLED",
    }
    atomic_write(
        destination / "push-release-manifest.json",
        (json.dumps(manifest, indent=2) + "\n").encode(),
        0o644,
    )
    fsync_directory(destination.parent)
    return manifest


CLIENT_FILES = (
    "scripts/simple-git",
    "scripts/git-tools/git",
    "scripts/git-tools/catalog.json",
    "scripts/git-tools/export_catalog.py",
    "scripts/simple_tools/secretscan.py",
)


def build_from_repo(repo, commit, destination):
    """Copy the self-contained push client exactly as committed at COMMIT (read through git objects,
    never the working tree), with a manifest of the file digests.  Never install it."""
    import re
    import subprocess

    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("commit must be a full 40-hex sha")
    repo = Path(repo)
    if not repo.is_dir() or repo.is_symlink():
        raise ValueError("repo must be a real directory")

    def git(*argv):
        return subprocess.run(
            ["git", "-C", str(repo), *argv], check=True, capture_output=True, timeout=60
        ).stdout

    if git("cat-file", "-t", commit).strip() != b"commit":
        raise ValueError("not a commit")
    payload, modes = {}, {}
    for name in CLIENT_FILES:
        entry = git("ls-tree", commit, "--", name).decode().split()
        if len(entry) < 4 or entry[1] != "blob" or entry[0] not in ("100644", "100755"):
            raise ValueError("not a regular committed file: " + name)
        payload[name] = git("cat-file", "blob", entry[2])
        modes[name] = 0o755 if entry[0] == "100755" else 0o644
    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise ValueError("destination exists")
    destination = destination.parent.resolve(strict=True) / destination.name
    # Stage next to the destination and publish with one rename, so a failed write leaves nothing behind
    # and a retry is not blocked by a partial release.
    staging = destination.parent / (".%s.staging-%d" % (destination.name, os.getpid()))
    staging.mkdir(mode=0o700)
    try:
        for name, data in payload.items():
            path = staging / name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic_write(path, data, modes[name])
        manifest = {
            "source_commit": commit,
            "activation_performed": False,
            "files": {name: digest(data) for name, data in payload.items()},
            "state": "UNREVIEWED_NOT_INSTALLED",
        }
        atomic_write(
            staging / "push-release-manifest.json",
            (json.dumps(manifest, indent=2) + "\n").encode(),
            0o644,
        )
        os.rename(staging, destination)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    fsync_directory(destination.parent)
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline")
    parser.add_argument("--inputs")
    parser.add_argument("--repo", help="build from the client files committed at --commit instead")
    parser.add_argument("--commit")
    parser.add_argument("--destination", required=True)
    args = parser.parse_args()
    if args.repo or args.commit:
        if not (args.repo and args.commit) or args.baseline or args.inputs:
            parser.error("--repo and --commit go together and exclude --baseline/--inputs")
        print(json.dumps(build_from_repo(args.repo, args.commit, args.destination), indent=2))
    else:
        if not (args.baseline and args.inputs):
            parser.error("--baseline and --inputs are required (or use --repo and --commit)")
        print(json.dumps(build(args.baseline, args.inputs, args.destination), indent=2))
