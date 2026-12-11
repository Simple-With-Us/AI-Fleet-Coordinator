#!/usr/bin/env python3
"""Fail when a fleet repo authenticates to Infisical with a machine identity.

Owner ruling 2026-12-11:  "nothing should be using a machine identity from the
keychain and everything needs service tokens for all secret access, period."
Infisical machine identities (universal auth:  a client id plus a client secret)
are retired fleet-wide.  Every secret access uses a scoped service token.

This is the shared, fleet-wide gate for that rule.  It fails on the shapes that
actually authenticate with a machine identity, and it stays quiet on the code
that names those variables only to strip, refuse or refuse-to-hand-them-on.

What fails
----------
1. ``universal-auth-login``    -- a request to Infisical's universal-auth login
   endpoint (``/api/v1/auth/universal-auth/login``).
2. ``universal-auth-cli``       -- the CLI login with a machine identity
   (``--method=universal-auth``).
3. ``machine-identity-method``  -- the literal ``"machine-identity"`` used as an
   auth method (an auth-method enum, type or comparison).
4. ``machine-identity-binding`` -- a machine-identity credential name bound to a
   value:  a mapping key, a shell assignment or dereference, an environment
   property read, or a keychain account argument.

What does not fail
------------------
A name that appears only as an element of a collection -- a strip, drop or
refuse list -- or as the value of a constant such a list is built from.  Those
are the compliant pattern:  the point of the rule is that the name never
carries a credential.  Comments and docstrings never fail either.

Scope
-----
Source files only (``.py .sh .bash .zsh .js .mjs .cjs .ts .tsx .swift .yml .yaml``):
not Markdown, not JSON, not lock files.  Test files are out of scope, because a
test asserts on the shapes it guards and the production path it guards is what
this lint covers.  A line that must name a machine identity for a good reason
carries the marker ``infisical-machine-identity: allow``.

Usage
-----
    python3 scripts/check-infisical-machine-identity.py                 # this repo
    python3 scripts/check-infisical-machine-identity.py PATH [PATH...]  # other trees
    python3 scripts/check-infisical-machine-identity.py --fleet [--fetch]

``--fleet`` reads every git repo under ``--code-dir`` as it is on ``--ref``
(with ``git show``, never from the working trees, which lag main).  Findings
print as ``path:line: message``;  the offending line is never echoed, only the
name of the variable or the shape, because a line can hold a secret.

Exit codes:  0 clean  ·  1 findings  ·  2 usage error.
"""

from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import re
import sys
from dataclasses import dataclass
from pathlib import Path

#: The shared scan machinery (how a tree or a git ref is read) lives in the
#: sibling lint;  one implementation, two rules.
_SIBLING = Path(__file__).resolve().parent / "check-infisical-env.py"
_loader = importlib.machinery.SourceFileLoader("check_infisical_env", str(_SIBLING))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
sibling = importlib.util.module_from_spec(_spec)
sys.modules[_loader.name] = sibling
_loader.exec_module(sibling)

WorkingTree = sibling.WorkingTree
GitRef = sibling.GitRef
GitTree = sibling.GitTree
fleet_repos = sibling.fleet_repos
MAX_BYTES = sibling.MAX_BYTES

ALLOW_MARKER = "infisical-machine-identity: allow"

#: Extra directories to skip.  The agent directories themselves are NOT skipped:
#: ``.claude/hooks``, ``.codex`` and the rest hold scripts that really run, so a
#: machine-identity login placed there is a live finding.  What is skipped is the
#: worktree copies inside them, which carry duplicates of repo files.
SKIP_DIRS = set(sibling.SKIP_DIRS) | {
    "worktrees",
    ".worktrees",
    ".claude-worktrees",
}

#: Trees that hold archived copies rather than live code.  A violation inside one
#: of these is not a path anything runs, so it is not a finding;  the tree itself
#: is the thing to delete.
ARCHIVED_DIRS = {"backups", "backup", "_retired", "retired", "archive", "_archive"}

#: Only these file kinds are source.  Markdown, JSON and lock files are prose or
#: generated, and they name these variables legitimately while documenting the
#: retirement.
SOURCE_SUFFIXES = {
    ".py",
    ".sh",
    ".bash",
    ".zsh",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".swift",
    ".yml",
    ".yaml",
}

#: The retired machine-identity credential names.
CREDENTIAL_NAMES = (
    "INFISICAL_CLIENT_ID",
    "INFISICAL_CLIENT_SECRET",
    "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID",
    "INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET",
    "INFISICAL_AUTOMATION_CLIENT_ID",
    "INFISICAL_AUTOMATION_CLIENT_SECRET",
    "INFISICAL_SHARED_CLIENT_ID",
    "INFISICAL_SHARED_CLIENT_SECRET",
    "INFISICAL_ST_CLIENT_ID",
    "INFISICAL_ST_CLIENT_SECRET",
    "INFISICAL_MACHINE_IDENTITY_CLIENT_ID",
    "INFISICAL_MACHINE_IDENTITY_CLIENT_SECRET",
)
_NAME_ALT = "|".join(re.escape(name) for name in CREDENTIAL_NAMES)

#: 1.  The universal-auth login endpoint.
UNIVERSAL_AUTH_ENDPOINT = re.compile(r"/api/v1/auth/universal-auth/login")

#: 2.  The CLI's machine-identity login flag.  The value may be attached with
#: "=", separated by whitespace, or split across argv as "--method", "value",
#: so every form the CLI accepts is matched.
UNIVERSAL_AUTH_FLAG = re.compile(r"--method[\"']?\s*(?:=|,|\s+)\s*[\"']?universal-auth\b")

#: 3.  The auth-method literal, next to an auth-method context word.
MACHINE_IDENTITY_LITERAL = re.compile(r"[\"']machine-identity[\"']")
AUTH_METHOD_CONTEXT = re.compile(r"authmethod|auth_method|auth-method", re.IGNORECASE)

#: 4.  A machine-identity credential name bound to a value.  One combined
#: pattern per rule, so a line costs one search per rule instead of one search
#: per credential name, and the bound name comes out of the match itself.
_CREDENTIAL_PATTERNS = (
    # an environment property read:  process.env.NAME, os.environ["NAME"],
    # env.get("NAME")
    re.compile(
        rf"\b(?:process\.env|os\.environ|environ|env)\s*(?:\.|\[\s*[\"']|\.get\(\s*[\"'])"
        rf"\s*({_NAME_ALT})\b"
    ),
    # an environment getter call:  os.getenv("NAME"), environ.get("NAME")
    re.compile(
        rf"\b(?:os\.getenv|os\.environ\.get|environ\.get|env\.get)\(\s*[\"']({_NAME_ALT})[\"']"
    ),
    # a shell dereference:  $NAME, ${NAME}
    re.compile(rf"\$\{{?({_NAME_ALT})\b"),
    # a shell assignment:  NAME=..., export NAME=...
    re.compile(rf"^\s*(?:export\s+)?({_NAME_ALT})\s*="),
    # a mapping key:  "NAME": or NAME:
    re.compile(rf"(?:^|[\s,({{])[\"']?({_NAME_ALT})[\"']?\s*:"),
    # a keychain account argument:  -a NAME, --account NAME
    re.compile(rf"(?:-a|--account)[\"']?\s*,?\s*[\"']?({_NAME_ALT})\b"),
    # a workflow secret or variable reference:  secrets.NAME, vars.NAME
    re.compile(rf"\b(?:secrets|vars)\s*\.\s*({_NAME_ALT})\b"),
)

_COMMENT_PREFIXES = ("#", "//", "*", "/*", "--")
_PY_DOC_STARTS = ('"""', "'''")


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    message: str

    def render(self, prefix: str = "") -> str:
        return f"{prefix}{self.path}:{self.line}: {self.message}"


# --------------------------------------------------------------------------- classification

#: This lint names the shapes it forbids, so it never lints itself.
SELF_NAMES = {"check-infisical-machine-identity.py", "test_check_infisical_machine_identity.py"}


def kinds_for(path: str) -> set[str]:
    """Which rule sets apply to a repo-relative path (posix separators)."""
    name = path.rsplit("/", 1)[-1]
    kinds: set[str] = set()
    if name in SELF_NAMES:
        return kinds
    if Path(name).suffix.lower() in SOURCE_SUFFIXES:
        kinds.add("source")
    if _is_test_path(path):
        kinds.add("test")
    return kinds


def _is_test_path(path: str) -> bool:
    """A test file:  its directory or its name says so."""
    parts = path.split("/")
    name = parts[-1]
    if any(
        part.lower() in {"test", "tests", "__tests__", "testdata", "fixtures", "spec", "specs"}
        for part in parts[:-1]
    ):
        return True
    return (
        name.startswith(("test_", "test-", "test."))
        or name.endswith(("_test.py", "Tests.swift", "Test.swift", "Spec.swift"))
        or ".test." in name
        or ".spec." in name
        or ".node-test." in name
        or ".selftest." in name
    )


# --------------------------------------------------------------------------- rules


def _strip_docstrings(lines: list[str]) -> list[bool]:
    """Mark the lines that are inside a Python triple-quoted block."""
    inside: list[bool] = []
    open_marker: str | None = None
    for line in lines:
        if open_marker is None:
            marker = None
            for candidate in _PY_DOC_STARTS:
                if candidate in line:
                    marker = candidate
                    break
            if marker is None:
                inside.append(False)
                continue
            inside.append(True)
            # A block that opens and closes on one line is not a block.
            open_marker = None if line.count(marker) >= 2 else marker
            continue
        inside.append(True)
        if open_marker in line:
            open_marker = None
    return inside


def _is_comment(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith(_COMMENT_PREFIXES)


def _scan_lines(path: str, lines: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    in_doc = _strip_docstrings(lines)
    for lineno, line in enumerate(lines, 1):
        if in_doc[lineno - 1] or _is_comment(line) or ALLOW_MARKER in line:
            continue
        if UNIVERSAL_AUTH_ENDPOINT.search(line):
            findings.append(
                Finding(
                    path,
                    lineno,
                    "authenticates with a machine identity (universal-auth "
                    "login endpoint);  use a scoped service token",
                )
            )
            continue
        if UNIVERSAL_AUTH_FLAG.search(line):
            findings.append(
                Finding(
                    path,
                    lineno,
                    "logs in with a machine identity (universal-auth CLI "
                    "method);  use a scoped service token",
                )
            )
            continue
        if MACHINE_IDENTITY_LITERAL.search(line) and AUTH_METHOD_CONTEXT.search(line):
            findings.append(
                Finding(
                    path,
                    lineno,
                    "offers a machine identity as an auth method;  use a scoped service token",
                )
            )
            continue
        # Every retired credential name starts with this prefix, so a line
        # without it cannot bind one.
        if "INFISICAL_" in line:
            name = _bound_credential_name(line)
            if name:
                findings.append(
                    Finding(
                        path,
                        lineno,
                        f"binds the retired machine-identity credential {name};  "
                        "use a scoped service token",
                    )
                )
    return findings


def _bound_credential_name(line: str) -> str | None:
    """The retired credential this line binds to a value, if any."""
    for pattern in _CREDENTIAL_PATTERNS:
        match = pattern.search(line)
        if match:
            return match.group(1)
    return None


def scan_text(path: str, text: str) -> list[Finding]:
    """All findings for one file's text.  `path` is repo-relative with '/' separators."""
    kinds = kinds_for(path)
    if "source" not in kinds or "test" in kinds:
        return []
    return _scan_lines(path, text.splitlines())


# --------------------------------------------------------------------------- sources


def _is_archived(path: str) -> bool:
    """True when the path sits in an archived tree:  a retired or backup copy."""
    parts = path.split("/")[:-1]
    return any(part in ARCHIVED_DIRS for part in parts)


def scan_source(source) -> list[Finding]:
    findings: list[Finding] = []
    for path in source.paths():
        if "source" not in kinds_for(path) or set(path.split("/")) & SKIP_DIRS:
            continue
        if _is_archived(path):
            continue
        text = source.read(path)
        if text is not None:
            findings += scan_text(path, text)
    return findings


# --------------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Fail when a repo authenticates to Infisical with a machine identity."
    )
    ap.add_argument("paths", nargs="*", help="checkouts or folders to lint (default: this repo)")
    ap.add_argument(
        "--fleet",
        action="store_true",
        help="lint every git repo under --code-dir as it is on --ref",
    )
    ap.add_argument("--code-dir", default="~/Code", help="where --fleet looks (default ~/Code)")
    ap.add_argument(
        "--ref", default="origin/main", help="git ref --fleet reads (default origin/main)"
    )
    ap.add_argument("--fetch", action="store_true", help="with --fleet: git fetch origin first")
    args = ap.parse_args(argv)

    total = 0
    scanned = 0
    if args.fleet:
        if args.paths:
            ap.error("--fleet takes no PATH arguments")
        code_dir = Path(args.code_dir).expanduser()
        if not code_dir.is_dir():
            print(
                f"check-infisical-machine-identity: {code_dir} is not a directory", file=sys.stderr
            )
            return 2
        for repo in fleet_repos(code_dir):
            if args.fetch:
                sibling._git(repo, "fetch", "-q", "origin", check=False)
            reader = GitTree(repo, args.ref)
            try:
                findings = scan_source(reader)
            except (OSError, RuntimeError):
                print(
                    f"check-infisical-machine-identity: {repo.name}: no {args.ref} to read, skipped",
                    file=sys.stderr,
                )
                continue
            finally:
                reader.close()
            scanned += 1
            for f in findings:
                print(f.render(f"{repo.name}:"))
            total += len(findings)
    else:
        roots = [Path(p).expanduser() for p in args.paths] or [Path(__file__).resolve().parents[1]]
        for root in roots:
            if not root.is_dir():
                print(
                    f"check-infisical-machine-identity: {root} is not a directory", file=sys.stderr
                )
                return 2
            scanned += 1
            prefix = f"{root.name}:" if len(roots) > 1 else ""
            findings = scan_source(WorkingTree(root))
            for f in findings:
                print(f.render(prefix))
            total += len(findings)

    if total:
        print(
            f"check-infisical-machine-identity: {total} finding(s) in {scanned} repo(s);  "
            "every secret access uses a scoped service token",
            file=sys.stderr,
        )
        return 1
    print(f"check-infisical-machine-identity: ok ({scanned} repo(s), service tokens only)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
