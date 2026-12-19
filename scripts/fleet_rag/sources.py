"""Source generators for the fleet-agents corpus.

Each `iter_*` function yields `Doc` records (one per source document) that the ingest
orchestrator chunks, scrubs, embeds and upserts.  Generators never write anywhere and never
print; they raise on a hard failure so the orchestrator can record the source as errored.

Sources (payload `source` value):
  board          ~/apps/_retired/mac-collab-20261019/findings.db   (frozen read-only sqlite; findings + comments)
  linear         the live board: Linear issues through the installed `simple-board` CLI (read-only
                 GraphQL), so board work filed after the Oct-18 freeze reaches the corpus
  effort-log     ~/apps/*-EFFORT-LOG.md + EFFORT-LOG-PROTOCOL.md
  doc            markdown in fleet app repos (README/AGENTS/STATUS/CLAUDE + docs/**/*.md),
                 AI-Fleet-Coordinator, fleet-ops (its handbook/ pages too, private ones only when an
                 FLEET-PROTOCOL.md is ingested:  the public ones are the text of that file),
                 top-level ~/apps/*.md (not effort logs),
                 ~/.claude/CLAUDE.md, ~/.grok/docs/**/*.md, ~/.grok/skills/**/SKILL.md.
                 Skips node_modules, VCS, backups, build/dist/coverage output, vendored and
                 generated trees, lockfiles, minified blobs, and files over DOC_MAX_BYTES.
  skill          ~/.claude/skills/*/SKILL.md, ~/.cursor/skills/*/SKILL.md and ~/.grok/skills/*/SKILL.md
                 (doc_id skill/<tree>/<name>; byte-identical copies collapse to the first tree).
                 A set FLEET_RAG_MIRROR, or the server mirror when that tree is in use,
                 replaces these home trees.
  memory         ~/.claude/projects/*/memory/*.md and ~/.codex/memories/*.md.
                 The same mirror replaces these home trees.
  apple-note     the iCloud "Coding" folder via notes_export (falls back to the on-disk cache
                 when Notes.app is unavailable and records a warning via `take_warnings`)
  chat-log       parsed agent transcripts (user + assistant text only) from Claude, Grok,
                 Cursor, Codex, and Gemini jsonl; doc_id chat/<platform>/<id>[#partN]

Generators cannot reach the ingest report directly, so a non-fatal degradation (the notes
fallback) is appended to the module-level `WARNINGS` list; the orchestrator drains it with
`take_warnings()` after each source and copies the messages into the run report.
"""

from __future__ import annotations

import datetime as _dt
import functools
import hashlib
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field

from . import linear_board, mirror
from .core import FleetRagError, now_ms

HOME = pathlib.Path.home()
APPS_DIR = HOME / "apps"
CODE_DIR = HOME / "Code"
# THE BOARD was retired 2026-10-19 (AFC-363);  the database is frozen here and still ingested so the
# resolved findings stay searchable.  FLEET_RAG_BOARD_DB overrides the path.
BOARD_DB = pathlib.Path(
    os.environ.get("FLEET_RAG_BOARD_DB")
    or APPS_DIR / "_retired" / "mac-collab-20261019" / "findings.db"
)
# Every board row was imported into Linear;  the migration left board_id -> Linear URL in this TSV
# (columns board_id, source_key, team, linear_identifier, linear_url, linear_id).  FLEET_RAG_BOARD_MAP overrides.
BOARD_MAP = pathlib.Path(
    os.environ.get("FLEET_RAG_BOARD_MAP")
    or HOME / ".local" / "share" / "linear-migration" / "data" / "board-to-linear.tsv"
)
FLEET_REPO = CODE_DIR / "AI-Fleet-Coordinator"
FLEET_OPS_REPO = CODE_DIR / "fleet-ops"
GROK_HOME = HOME / ".grok"
GROK_SESSIONS = GROK_HOME / "sessions"
CURSOR_PROJECTS = HOME / ".cursor" / "projects"
CODEX_SESSIONS = HOME / ".codex" / "sessions"
GEMINI_HOME = HOME / ".gemini"
# The live copy and the mirror of the protocol document each hold exactly one name.  The fleet points at
# FLEET-PROTOCOL.md by that name only.
PROTOCOL_DOC_NAMES = ("FLEET-PROTOCOL.md",)
EXTRA_DOCS = (
    APPS_DIR / "FLEET-PROTOCOL.md",
    APPS_DIR / "MAC-LOCAL-PROCESSES.md",
    APPS_DIR / "FLEET-UI-COPY.md",
    HOME / ".claude" / "CLAUDE.md",
)
SKILL_DIRS = tuple(HOME / directory / "skills" for _name, directory in mirror.SKILL_TREES)
CLAUDE_PROJECTS = HOME / ".claude" / "projects"
CODEX_MEMORIES = HOME / ".codex" / "memories"
DOC_MAX_BYTES = 400 * 1024
CHAT_MAX_CHARS = 80_000
TURN_MAX_CHARS = 24_000
JSONL_LINE_MAX = 200_000

# Restricted walk for product app repos (fleet coordinator / fleet-ops keep a broader walk).
DOC_ROOT_NAMES = ("README.md", "AGENTS.md", "STATUS.md", "CLAUDE.md")
# Directories the walk already skipped before the AFC-746 diet.  Files under these are not
# held back from prune: they were never part of the corpus this diet is migrating.
DOC_SKIP_DIR_NAMES_LEGACY = frozenset(
    {
        "node_modules",
        ".git",
        "backups",
        "dist",
        "build",
        "vendor",
        ".secrets",
    }
)
# Directories the diet adds.  A hit is excluded and held out of prune until a dry-run
# report and an explicit migration (FLEET_RAG_PRUNE_EXCLUDED or an allowlist).
DOC_DIET_DIR_NAMES = frozenset(
    {
        "coverage",
        ".next",
        "out",
        ".output",
        "storybook-static",
        ".turbo",
        ".cache",
        "__pycache__",
        ".venv",
        "venv",
        "target",
        "third_party",
        "third-party",
        "vendored",
        "external",
        "bower_components",
        "generated",
        ".generated",
        "htmlcov",
        "site-packages",
        "Pods",
        "Carthage",
        "DerivedData",
        ".build",
        ".yarn",
        "dist-types",
        ".parcel-cache",
        ".svelte-kit",
        ".nuxt",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".eggs",
    }
)
DOC_SKIP_DIR_NAMES = DOC_SKIP_DIR_NAMES_LEGACY | DOC_DIET_DIR_NAMES
DOC_DIET_DIR_NAMES_FOLDED = frozenset(name.casefold() for name in DOC_DIET_DIR_NAMES)
DOC_DIET_VERSION = "afc-746-1"
# Reasons introduced by the diet.  The older reasons stay out of the prune hold.
DOC_DIET_REASONS = frozenset({"skipped-dir", "lockfile", "minified", "generated", "binary"})
DOC_LOCKFILE_NAMES = frozenset(
    {
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "bun.lock",
        "bun.lockb",
        "cargo.lock",
        "poetry.lock",
        "pipfile.lock",
        "composer.lock",
        "gemfile.lock",
        "packages.lock.json",
        "package.resolved",
        "go.sum",
        "npm-shrinkwrap.json",
        "shrinkwrap.yaml",
        "pubspec.lock",
        "flake.lock",
        "uv.lock",
        "gradle.lockfile",
    }
)
DOC_BINARY_SUFFIXES = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".pdf",
        ".zip",
        ".gz",
        ".tgz",
        ".woff",
        ".woff2",
        ".ttf",
        ".eot",
        ".mp4",
        ".mp3",
        ".wasm",
        ".pyc",
        ".so",
        ".dylib",
        ".a",
        ".o",
        ".class",
        ".jar",
        ".exe",
        ".dll",
        ".bin",
        ".sqlite",
        ".db",
    }
)
# A line this long with almost no whitespace is a minified bundle, not prose.
MINIFIED_LINE_CHARS = 8000
MINIFIED_WHITESPACE_MAX = 0.05
DOC_APP_REPOS = (
    "Socratic.Trade",
    "Socratic-Trade",  # the checkout's current name;  missing it pruned the repo (AFC-677)
    "Congress.Trade",
    "congress-trading-shared",
    "API-usage-monitor",
    "Usage-Monitor",
    "DealDex",
    "Personal-Site",
    "BotFleet",
    "BotFleet/openmausbot",
    "openmausbot",
    "ContactLogo",
    "AutoRotate",
    "Autorotate",
    "AI-Fleet-Coordinator",
    "fleet-ops",
    "agentic-trading",
)

# Doc-walk mirror rules (2026-09-02).  The same text used to be ingested several times over:
# the live ~/apps copy AND the AI-Fleet-Coordinator mirror of a protocol file, every by-seat /
# universal / dot-dir copy of a skill on top of the skill source, and each repo's
# docs/EFFORT-LOG.md mirror on top of the effort-log source, and (2026-10-11) the Fleet-OPS handbook/ pages that
# build the live FLEET-PROTOCOL.md.  mirror_skip_reason() names the
# rule that drops a file; iter_docs logs a per-rule summary through warn().
SKILL_TREE_DIRS = frozenset({".claude", ".cursor", ".grok"})
SKIP_APPS_MIRROR = "apps-mirror"  # (a) live ~/apps copy is canonical
SKIP_SKILL_COPY = "skill-copy"  # (b) covered by the skill source
SKIP_EFFORT_LOG = "effort-log-mirror"  # (c) covered by the effort-log source
SKIP_HANDBOOK_MIRROR = "handbook-mirror"  # (d) Fleet-OPS generated/ and public handbook pages: any ingested FLEET-PROTOCOL.md
DOC_SKIPS: list[tuple[str, str]] = []
# Diet excludes from the last iter_docs call: (reason, path).  Legacy skips are not listed.
DOC_EXCLUDED_NEW: list[tuple[str, pathlib.Path]] = []
# doc_ids of diet excludes.  Ingest withholds them from prune until a migration.
DOC_HELD_IDS: set[str] = set()
# doc_ids held from prune for non-diet reasons (inventory, untracked paths, unreadable blobs).
DOC_PRUNE_HOLD_IDS: set[str] = set()
# {"kept": [Path], "excluded_new": [(reason, Path)]} from the last iter_docs, or None.
LAST_DOC_WALK: dict | None = None
SOURCE_READ_RECEIPTS: dict[str, dict] = {}


def take_source_read_receipt(name: str) -> dict | None:
    return SOURCE_READ_RECEIPTS.pop(name, None)


def take_doc_skips() -> list[tuple[str, str]]:
    """Return and clear the (rule, path) pairs the last doc walk skipped."""
    out = list(DOC_SKIPS)
    DOC_SKIPS.clear()
    return out


def take_held_doc_ids() -> set[str]:
    """Return and clear doc_ids the last doc walk excluded under the diet rules."""
    out = set(DOC_HELD_IDS)
    DOC_HELD_IDS.clear()
    return out


def take_prune_hold_ids() -> set[str]:
    """Return and clear doc_ids held from prune for non-diet walk skips."""
    out = set(DOC_PRUNE_HOLD_IDS)
    DOC_PRUNE_HOLD_IDS.clear()
    return out


def _validated_repositories(code_dir):
    """Discover approved repositories, excluding any whose tracked inventory is
    unreadable or malformed.

    Returns (usable, excluded).  A discovery failure still raises (fail closed:
    with no inventory at all there is no safe basis to collect or hold).  An
    excluded repository's walked files fall through to the unapproved-repository
    filter in the doc walk, which holds them from prune, so an inventory problem
    can never turn into a deletion.  Every exclusion is logged and warned so the
    run is marked incomplete instead of silently partial or wholly failed.
    """
    from .docs_library import GitInventoryError, _tracked_tree, discover_repositories

    discovered = discover_repositories(code_dir)
    usable = []
    excluded = []
    for repository in discovered:
        try:
            _tracked_tree(repository.root, repository.commit)
        except GitInventoryError as exc:
            DOC_SKIPS.append(("inventory-incomplete", str(exc)))
            warn(
                f"doc: repository {repository.name} inventory excluded ({exc}); "
                "its docs held from prune"
            )
            excluded.append(repository)
            continue
        usable.append(repository)
    return usable, excluded


SOURCES = ("linear", "doc", "skill", "memory", "apple-note", "chat-log")
# Nightly / `ingest --all`.  chat-log is an infrequent owner-policy scan, not a lesson dump
# (owner 2026-09-02).  Pass `--source chat-log` explicitly.
# board and effort-log are retired sources (owner 2026-11-03: Linear is the only issue home).
# Their iter_* readers stay for tests until the data is deleted;  they are not registered.
# apple-note is write-time upsert only (AFC-685); nightly ingest must not read Apple Notes.
NIGHTLY_SOURCES = ("linear", "doc", "skill", "memory")
# The Hetzner nightly (AFC-687) is this same set.  It attests health without Apple Notes.
SERVER_NIGHTLY_SOURCES = NIGHTLY_SOURCES

WARNINGS: list[str] = []


def warn(msg: str) -> None:
    WARNINGS.append(msg)


def take_warnings() -> list[str]:
    """Return and clear the warnings accumulated since the last call."""
    out = list(WARNINGS)
    WARNINGS.clear()
    return out


# App slug normalisation shared by every source.
APP_ALIASES = {
    "api-usage-monitor": "usage-monitor",
    "usage-monitor": "usage-monitor",
    "um": "usage-monitor",
    "socratic-trade": "socratic-trade",
    "st": "socratic-trade",
    "congress-trade": "congress-trade",
    "ct": "congress-trade",
    "congress-shared": "congress-trading-shared",
    "congress-trading-shared": "congress-trading-shared",
    "cts": "congress-trading-shared",
    "fleet": "fleet",
    "fleet-infra": "fleet",
    "ai-fleet-coordinator": "fleet",
    "afl": "fleet",
    "fleet-ops": "fleet-ops",
    "botfleet": "botfleet",
    "bf": "botfleet",
    "openmausbot": "botfleet",
    "dealdex": "dealdex",
    "dd": "dealdex",
    "contactlogo": "contactlogo",
    "cl": "contactlogo",
    "autorotate": "autorotate",
    "ar": "autorotate",
    "personal-site": "personal-site",
    "ps": "personal-site",
    "trading": "trading",
    "agentic-trading": "trading",
    "trading-live": "trading",
    "clutch": "clutch",
    "ck": "clutch",
    "minimax-remote": "clutch",
    "harness": "clutch",
}

SEAT_ALIASES = {
    "grok": "GROK",
    "grok build": "GROK",
    "grok-build": "GROK",
    "monet": "MONET",
    "claude": "CLAUDE",
    "codex": "CODEX",
    "antigravity": "AG",
    "ag": "AG",
    "cursor": "CURSOR",
    "kimi": "KIMI",
    "owner": "OWNER",
    "jay": "OWNER",
    "gemini": "AG",
    "deepseek": "DSH",
    "dsh": "DSH",
    "deepseek harness": "DSH",
    "renoir": "RENOIR",
    "harness": "HARNESS",
    "fleet": "FLEET",
    "minimax": "MM",
    "mm": "MM",
    "clutch": "CLUTCH",
    "grok web": "GROK-WEB",
    "grok-web": "GROK-WEB",
    "grok bot": "GROK-BOT",
    "grok-bot": "GROK-BOT",
    "fx": "FX",
    "ma": "MA",
    "muse assist": "MA",
    "muse-assist": "MA",
    "mc": "MC",
    "muse code": "MC",
    "muse-code": "MC",
    "opencode": "OPENCODE",
    "echo": "ECHO",
    "wise": "WISE",
}
# The note title carries the agent itself (owner 2026-10-20:  `[TEAM_KEY, Agent] Topic`), so
# every live tag has to resolve here.  A tag missing from this table is read as a team key and the
# note loses its seat attribution entirely, which is worse than a wrong app.


@dataclass
class Doc:
    doc_id: str
    title: str
    text_markdown: str
    source: str
    app: str
    category: str
    seat: str
    url: str = ""
    path: str = ""
    created_at_ms: int = 0
    updated_at_ms: int = 0
    extra: dict = field(default_factory=dict)


# --------------------------------------------------------------------------- helpers


def app_slug(raw: str | None, default: str = "fleet") -> str:
    if not raw:
        return default
    key = re.sub(r"[^a-z0-9]+", "-", raw.strip().lower()).strip("-")
    if not key:
        return default
    return APP_ALIASES.get(key, key)


def seat_tag(raw: str | None, default: str = "FLEET") -> str:
    if not raw:
        return default
    tok = re.split(r"[\s(/,]+", raw.strip())[0]
    tok = re.sub(r"[^A-Za-z0-9_\-]", "", tok)
    if not tok:
        return default
    return SEAT_ALIASES.get(tok.lower(), tok.upper())


def parse_ts_ms(value: str | None) -> int:
    """ISO-8601 (with or without zone, with or without fractional seconds) to epoch ms, else 0."""
    if not value:
        return 0
    v = value.strip()
    if v.endswith("Z"):
        v = v[:-1] + "+00:00"
    try:
        d = _dt.datetime.fromisoformat(v)
    except ValueError:
        return 0
    if d.tzinfo is None:
        d = d.astimezone()  # naive stamps are local (Notes, git-less files)
    return int(d.timestamp() * 1000)


def mtime_ms(path: pathlib.Path) -> int:
    try:
        return int(path.stat().st_mtime * 1000)
    except OSError:
        return 0


def read_text(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def first_heading(md: str, fallback: str) -> str:
    for line in md.splitlines()[:40]:
        m = re.match(r"^#{1,3}\s+(.*?)\s*#*\s*$", line)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return fallback


_FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def frontmatter(md: str) -> tuple[dict[str, str], str]:
    """Very small YAML-ish frontmatter reader: flat `key: value` lines at any indent."""
    m = _FRONT.match(md)
    if not m:
        return {}, md
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        km = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_\-]*):\s*(.*?)\s*$", line)
        if km and km.group(2):
            meta.setdefault(km.group(1).lower(), km.group(2).strip().strip('"').strip("'"))
    return meta, md[m.end() :]


# --------------------------------------------------------------------------- git helpers

_git_cache: dict[str, dict] = {}


# Filesystem identity helpers (2026-09-02).  On a case-insensitive volume (APFS default) the
# spellings AutoRotate and Autorotate name ONE directory, but pathlib.resolve() keeps whatever
# spelling it was given, so path-keyed dedupe walked the checkout twice and doc_from_file could
# not make the file relative to git's (canonical) toplevel.  Dedupe on (st_dev, st_ino) and
# spell every repo path the way the disk does.


def fs_key(p: pathlib.Path) -> tuple:
    """Identity of the file behind `p`: (st_dev, st_ino), falling back to the resolved path.

    Raises OSError when the path does not exist (callers decide whether to skip it).
    """
    try:
        st = os.stat(p)
        if st.st_ino:
            return (st.st_dev, st.st_ino)
    except OSError:
        pass
    return ("path", os.fspath(p.resolve(strict=True)))


@functools.lru_cache(maxsize=8192)
def _dir_names(d: str) -> tuple[str, ...]:
    try:
        return tuple(os.listdir(d))
    except OSError:
        return ()


def _canonical_name(parent: str, name: str) -> str:
    """The on-disk spelling of `name` inside `parent` (case-insensitive match verified by samefile)."""
    names = _dir_names(parent)
    if name in names or not names:
        return name
    target = os.path.join(parent, name)
    fold = name.casefold()
    for n in names:
        if n.casefold() == fold:
            try:
                if os.path.samefile(os.path.join(parent, n), target):
                    return n
            except OSError:
                continue
    return name


@functools.lru_cache(maxsize=8192)
def _canonical_dir(d: str) -> str:
    parent, name = os.path.split(d)
    if not name or parent == d:
        return d
    cparent = _canonical_dir(parent)
    return os.path.join(cparent, _canonical_name(cparent, name))


def canonical_path(p: pathlib.Path | str, *, resolve: bool = True) -> pathlib.Path:
    """`p` with every component spelled the way the disk spells it on a case-insensitive
    volume (AutoRotate/README.md -> Autorotate/README.md).  Symlinks are resolved unless
    resolve=False, which only fixes the spelling of the absolute path as given."""
    rp = pathlib.Path(p).resolve() if resolve else pathlib.Path(os.path.abspath(p))
    parent, name = os.path.split(os.fspath(rp))
    if not name:
        return rp
    cparent = _canonical_dir(parent)
    return pathlib.Path(cparent) / _canonical_name(cparent, name)


def _git(args: list[str], cwd: pathlib.Path) -> str | None:
    try:
        p = subprocess.run(
            ["git", *args], cwd=str(cwd), capture_output=True, timeout=60, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    return p.stdout.decode("utf-8", errors="replace")


def repo_info(path: pathlib.Path) -> dict | None:
    """{"top", "owner", "repo", "branch", "dates": {relpath: epoch_s}} for the repo holding path."""
    start = path if path.is_dir() else path.parent
    top = _git(["rev-parse", "--show-toplevel"], start)
    if not top:
        return None
    # Canonical on-disk spelling, so a case-variant `path` (AutoRotate vs Autorotate on APFS)
    # keys one cache entry and doc_from_file can make it relative to this top.
    top = os.fspath(canonical_path(top.strip()))
    if top in _git_cache:
        return _git_cache[top]
    info: dict = {"top": top, "owner": "", "repo": "", "branch": "main", "dates": {}}
    origin = (_git(["remote", "get-url", "origin"], pathlib.Path(top)) or "").strip()
    m = re.search(r"github\.com[:/]([^/]+)/([^/\s]+?)(?:\.git)?$", origin)
    if m:
        info["owner"], info["repo"] = m.group(1), m.group(2)
    head = (
        _git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], pathlib.Path(top)) or ""
    ).strip()
    if head.startswith("origin/"):
        info["branch"] = head[len("origin/") :]
    # One log walk gives the latest commit time of every path (first occurrence wins).
    log = _git(["log", "--format=%ct", "--name-only", "--", "."], pathlib.Path(top)) or ""
    cur = 0
    for line in log.splitlines():
        if not line.strip():
            continue
        if re.fullmatch(r"\d+", line.strip()):
            cur = int(line.strip())
        elif line not in info["dates"]:
            info["dates"][line] = cur
    _git_cache[top] = info
    return info


def blob_url(info: dict | None, rel: str) -> str:
    if not info or not info["owner"]:
        return ""
    return f"https://github.com/{info['owner']}/{info['repo']}/blob/{info['branch']}/{rel}"


# --------------------------------------------------------------------------- board

_EFFORT_KEY = re.compile(r"<!--\s*effort-key:[^>]*-->\s*")


def _board_markdown(row: dict, comments: list[dict]) -> str:
    def clean(v) -> str:
        # The effort-board writeback stamps issue bodies with `<!-- effort-key: <sha1> -->`;
        # it is machine metadata and gitleaks reads it as a credential, so drop it.
        return (
            _EFFORT_KEY.sub("", v).strip() if isinstance(v, str) else ("" if v is None else str(v))
        )

    parts = [f"# {clean(row.get('title')) or 'Untitled finding'}", ""]
    meta = [f"Status: {clean(row.get('status')) or 'open'}"]
    if clean(row.get("severity")):
        meta.append(f"Severity: {clean(row['severity'])}")
    meta.append(f"App: {clean(row.get('app'))}")
    if clean(row.get("source_kind")):
        meta.append(f"Kind: {clean(row['source_kind'])}")
    if clean(row.get("category")):
        meta.append(f"Category: {clean(row['category'])}")
    if clean(row.get("surface")):
        meta.append(f"Surface: {clean(row['surface'])}")
    parts.append("- " + " · ".join(meta))
    people = []
    if clean(row.get("reported_by")):
        people.append(f"Reported by: {clean(row['reported_by'])}")
    if clean(row.get("addressed_by")):
        people.append(f"Addressed by: {clean(row['addressed_by'])}")
    if people:
        parts.append("- " + " · ".join(people))
    where = []
    for k, label in (
        ("source", "Source"),
        ("repo", "Repo"),
        ("location", "Location"),
        ("env", "Env"),
        ("source_url", "Link"),
    ):
        if clean(row.get(k)):
            where.append(f"{label}: {clean(row[k])}")
    if where:
        parts.append("- " + " · ".join(where))
    parts.append(f"- Board id: {clean(row.get('id'))}")
    for k, label in (
        ("description", "Description"),
        ("recommended_fix", "Recommended fix"),
        ("resolution", "Resolution"),
    ):
        if clean(row.get(k)):
            parts += ["", f"## {label}", "", clean(row[k])]
    if comments:
        parts += ["", "## Comments"]
        for c in comments:
            parts += [
                "",
                f"### {clean(c.get('author')) or '?'} — {clean(c.get('created_at'))}",
                "",
                clean(c.get("text")),
            ]
    return "\n".join(parts).rstrip() + "\n"


def load_board_url_map(path: pathlib.Path | str | None = None) -> dict[str, str]:
    """board row id -> Linear issue URL, from the migration's TSV.  Empty when the file is missing or unreadable,
    so a board finding never gets a link at all rather than a dead one."""
    path = pathlib.Path(BOARD_MAP if path is None else path)
    out: dict[str, str] = {}
    try:
        with path.open(encoding="utf-8") as fh:
            next(fh, None)  # header
            for line in fh:
                cols = line.rstrip("\n").split("\t")
                if len(cols) >= 5 and cols[0].strip() and cols[4].startswith("https://linear.app/"):
                    out[cols[0].strip()] = cols[4].strip()
    except OSError:
        return {}
    return out


def iter_board(
    db_path: pathlib.Path | str = BOARD_DB,
    limit: int | None = None,
    url_map: dict[str, str] | None = None,
) -> Iterator[Doc]:
    db_path = pathlib.Path(db_path)
    if url_map is None:
        url_map = load_board_url_map()
    if not db_path.exists():
        raise FileNotFoundError(f"board db not found: {db_path}")
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        comments: dict[str, list[dict]] = {}
        for c in con.execute(
            "SELECT finding_id, author, text, created_at FROM comments ORDER BY created_at, rowid"
        ):
            comments.setdefault(c["finding_id"], []).append(dict(c))
        q = "SELECT * FROM findings ORDER BY created_at, rowid"
        if limit:
            q += f" LIMIT {int(limit)}"
        for r in con.execute(q):
            row = dict(r)
            cs = comments.get(row["id"], [])
            created = parse_ts_ms(row.get("created_at"))
            updated = max(
                [parse_ts_ms(row.get("updated_at"))] + [parse_ts_ms(c["created_at"]) for c in cs]
            )
            resolved = bool((row.get("resolution") or "").strip())
            app = app_slug(row.get("app"))
            yield Doc(
                doc_id=f"board/{row['id']}",
                title=(row.get("title") or "").strip() or f"Finding {row['id'][:8]}",
                text_markdown=_board_markdown(row, cs),
                source="board",
                app=app,
                category="lesson" if resolved else "finding",
                seat=seat_tag(row.get("addressed_by") or row.get("reported_by")),
                url=url_map.get(str(row["id"]), ""),
                path=str(db_path),
                created_at_ms=created or updated,
                updated_at_ms=updated or created,
                extra={
                    "status": row.get("status"),
                    "severity": row.get("severity"),
                    "source_kind": row.get("source_kind"),
                },
            )
    finally:
        con.close()


# --------------------------------------------------------------------------- effort logs


def iter_effort_logs(
    apps_dir: pathlib.Path | str = APPS_DIR, limit: int | None = None
) -> Iterator[Doc]:
    apps_dir = pathlib.Path(apps_dir)
    files = sorted(apps_dir.glob("*-EFFORT-LOG.md"))
    proto = apps_dir / "EFFORT-LOG-PROTOCOL.md"
    if proto.exists():
        files.append(proto)
    n = 0
    for p in files:
        if limit and n >= limit:
            break
        stem = p.stem
        if stem == "EFFORT-LOG-PROTOCOL":
            key, app = "PROTOCOL", "fleet"
        else:
            key = stem[: -len("-EFFORT-LOG")]
            app = app_slug(key)
        md = read_text(p)
        ts = mtime_ms(p)
        n += 1
        yield Doc(
            doc_id=f"effort-log/{key}",
            title=first_heading(md, p.name),
            text_markdown=md,
            source="effort-log",
            app=app,
            category="lesson",
            seat="FLEET",
            url="",
            path=str(p),
            created_at_ms=ts,
            updated_at_ms=ts,
        )


# --------------------------------------------------------------------------- docs


def _legacy_skip(p: pathlib.Path) -> bool:
    """True when the pre-diet walk already dropped this file.

    Those files are not held from prune.  An unreadable path counts as already
    skipped, matching the old ``_skip_doc`` which treated ``OSError`` as a skip.
    """
    if set(p.parts) & DOC_SKIP_DIR_NAMES_LEGACY:
        return True
    if "reviews" in p.parts and "raw" in p.name.lower():
        return True
    try:
        if p.stat().st_size > DOC_MAX_BYTES:
            return True
    except OSError:
        return True
    return False


@functools.lru_cache(maxsize=4096)
def _git_toplevel(start: str) -> str:
    """Git toplevel for ``start``, or "" when it is not in a repo. Cached per directory."""
    if not start:
        return ""
    top = _git(["rev-parse", "--show-toplevel"], pathlib.Path(start))
    if not top:
        return ""
    try:
        return os.fspath(canonical_path(top.strip()))
    except OSError:
        return top.strip()


def _diet_dir_parts(p: pathlib.Path) -> set[str]:
    """Directory names that count for the diet.

    Inside a git checkout, only the path relative to that checkout counts, so a parent
    named ``out`` or ``target`` above the repo is not a build directory. With no repo,
    the path relative to the home directory is the scope.
    """
    start = p if p.is_dir() else p.parent
    try:
        start_s = os.fspath(start)
    except OSError:
        start_s = ""
    top = _git_toplevel(start_s) if start_s else ""
    try:
        full = canonical_path(p)
    except OSError:
        full = p
    if top:
        try:
            rel = full.relative_to(top)
        except ValueError:
            rel = full
    else:
        try:
            rel = full.resolve().relative_to(HOME)
        except (ValueError, OSError):
            rel = full
    return {part.casefold() for part in rel.parts}


def doc_exclude_reason(p: pathlib.Path, data: bytes | None = None) -> str | None:
    """Why the doc walk drops ``p``, or None to keep it.

    ``legacy-dir``, ``reviews-raw``, ``too-large`` and ``unreadable`` are the old
    walk.  ``skipped-dir``, ``lockfile``, ``minified``, ``generated`` and ``binary``
    are the diet.  Only the diet reasons are held out of prune.
    """
    if set(p.parts) & DOC_SKIP_DIR_NAMES_LEGACY:
        return "legacy-dir"
    if _diet_dir_parts(p) & DOC_DIET_DIR_NAMES_FOLDED:
        return "skipped-dir"
    fold = p.name.casefold()
    if fold in DOC_LOCKFILE_NAMES or fold.endswith("-lock.json") or fold.endswith(".lock"):
        return "lockfile"
    if ".min." in fold or fold.endswith(".min"):
        return "minified"
    if fold.endswith(".generated.md") or fold.endswith(".gen.md") or ".generated." in fold:
        return "generated"
    if p.suffix.casefold() in DOC_BINARY_SUFFIXES:
        return "binary"
    if "reviews" in p.parts and "raw" in p.name.lower():
        return "reviews-raw"
    try:
        size = len(data) if data is not None else p.stat().st_size
    except OSError:
        return "unreadable"
    if size > DOC_MAX_BYTES:
        return "too-large"
    try:
        if data is not None:
            sample = data[:8192]
        else:
            with open(p, "rb") as fh:
                sample = fh.read(8192)
    except OSError:
        return "unreadable"
    if b"\x00" in sample:
        return "binary"
    if size == 0:
        return None
    try:
        text = (
            data.decode("utf-8", errors="replace")
            if data is not None
            else p.read_text(encoding="utf-8", errors="replace")
        )
    except OSError:
        return "unreadable"
    if not any(len(line) >= MINIFIED_LINE_CHARS for line in text.splitlines()):
        return None
    whitespace = sum(1 for ch in text if ch.isspace())
    if text and whitespace / len(text) < MINIFIED_WHITESPACE_MAX:
        return "minified"
    return None


def _skip_doc(p: pathlib.Path) -> bool:
    return doc_exclude_reason(p) is not None


def _is_effort_log_name(name: str) -> bool:
    return (
        name == "EFFORT-LOG.md"
        or name.endswith("-EFFORT-LOG.md")
        or name == "EFFORT-LOG-PROTOCOL.md"
    )


def _under(p: pathlib.Path, roots: Iterable[pathlib.Path]) -> bool:
    try:
        rp = p.resolve()
    except OSError:
        return False
    for r in roots:
        try:
            rp.relative_to(pathlib.Path(r).resolve())
            return True
        except (ValueError, OSError):
            continue
    return False


def _rel_under(p: pathlib.Path, roots: Iterable[pathlib.Path]) -> pathlib.PurePath | None:
    """`p` relative to the first of `roots` that holds it, both spelled the way the disk spells them (so a
    case-variant spelling of fleet-ops / Fleet-OPS on APFS still matches), or None."""
    try:
        cp = canonical_path(p)
    except OSError:
        return None
    for r in roots:
        try:
            return cp.relative_to(canonical_path(r))
        except (ValueError, OSError):
            continue
    return None


_HANDBOOK_ALWAYS_PRIVATE = frozenset({"private", "rulings"})


def handbook_page_is_public(p: pathlib.Path, rel: pathlib.PurePath) -> bool:
    """True for a Fleet-OPS handbook page whose text is in the generated FLEET-PROTOCOL.md.

    The generator's own predicate (scripts/handbook/build.mjs):  the front matter says exactly
    `visibility: public`, and the page is not under handbook/private/ or handbook/rulings/, whatever its front
    matter says.  Anything else (no front matter, handbook/README.md, any other value, an unreadable file) is
    kept, because only the public pages duplicate the live file.
    """
    if len(rel.parts) > 2 and rel.parts[1] in _HANDBOOK_ALWAYS_PRIVATE:
        return False
    try:
        with open(p, encoding="utf-8", errors="replace", newline="") as fh:
            lines = fh.read(8192).split("\n")
    except OSError:
        return False
    if not lines or lines[0] != "---":
        return False
    for line in lines[1:]:
        if line == "---":
            return False
        if line == "visibility: public":
            return True
    return False


def mirror_skip_reason(
    p: pathlib.Path,
    *,
    fleet_repos: Iterable[pathlib.Path] = (),
    live_basenames: Iterable[str] = (),
    ops_repos: Iterable[pathlib.Path] = (),
    simple_tools_ingested: bool | None = None,
) -> str | None:
    """Why the doc walk drops this file, or None to keep it.

    (a) SKIP_APPS_MIRROR: a file inside the fleet coordinator checkout whose basename is also a
        top-level ~/apps/*.md (FLEET-PROTOCOL.md, MAC-LOCAL-PROCESSES.md, FLEET-UI-COPY.md, ...).
        The live copy is canonical.  Generic root names (README.md, AGENTS.md, ...) are exempt.
    (b) SKIP_SKILL_COPY: any file under .claude/skills, .cursor/skills or .grok/skills, anything
        under docs/fleet-skills/by-seat, and any SKILL.md under a skills/ or fleet-skills/ dir.
        The skill source ingests ~/.claude/skills, ~/.cursor/skills and ~/.grok/skills.
    (c) SKIP_EFFORT_LOG: EFFORT-LOG.md, *-EFFORT-LOG.md and EFFORT-LOG-PROTOCOL.md anywhere.
        The effort-log source ingests the live boards.
    (d) SKIP_HANDBOOK_MIRROR: in a fleet-ops checkout, anything under generated/ and every public page under
        handbook/ (handbook_page_is_public), but only when a copy of FLEET-PROTOCOL.md is really ingested
        (`simple_tools_ingested`;  left as None it means the live file is among `live_basenames`).  The public pages are
        the text of that file, so a recall query for a handbook rule would otherwise return each rule twice:  once
        from the file (the live copy, or the AI-Fleet-Coordinator mirror when there is no live copy) and once from
        the page.  With no ingested copy at all (a fresh host, or both copies rejected by _skip_doc) the pages are the
        only text and stay.  Private pages (handbook/private/, handbook/rulings/, a page that is not
        `visibility: public`) and handbook/README.md are not in the file and are always kept.
    """
    name = p.name
    parts = p.parts
    if _is_effort_log_name(name):
        return SKIP_EFFORT_LOG
    dirs = parts[:-1]
    for i, part in enumerate(dirs[:-1]):
        if part in SKILL_TREE_DIRS and dirs[i + 1] == "skills":
            return SKIP_SKILL_COPY
    if "fleet-skills" in dirs and "by-seat" in dirs:
        return SKIP_SKILL_COPY
    if name == "SKILL.md" and ("skills" in dirs or "fleet-skills" in dirs):
        return SKIP_SKILL_COPY
    live = set(live_basenames)
    if live and name in live and name not in DOC_ROOT_NAMES and _under(p, fleet_repos):
        return SKIP_APPS_MIRROR
    ops = list(ops_repos)
    if simple_tools_ingested is None:
        simple_tools_ingested = any(n in live for n in PROTOCOL_DOC_NAMES)
    if ops and simple_tools_ingested:
        rel = _rel_under(p, ops)
        if rel is not None and rel.parts:
            if rel.parts[0] == "generated":
                return SKIP_HANDBOOK_MIRROR
            if (
                rel.parts[0] == "handbook"
                and name.endswith(".md")
                and handbook_page_is_public(p, rel)
            ):
                return SKIP_HANDBOOK_MIRROR
    return None


def _collect_repo_docs(repo: pathlib.Path, *, root_all_md: bool) -> list[pathlib.Path]:
    """Markdown from one checkout.  `root_all_md` keeps the coordinator/ops broad walk.

    Skill trees (.claude/skills, skills/) are deliberately not walked here: the skill source
    owns SKILL.md content (see mirror_skip_reason rule b).
    """
    if not repo.exists() or not repo.is_dir():
        return []
    files: list[pathlib.Path] = []
    if root_all_md:
        files += sorted(repo.glob("*.md"))
        files += sorted((repo / "docs").rglob("*.md"))
        return files
    for name in DOC_ROOT_NAMES:
        cand = repo / name
        if cand.is_file():
            files.append(cand)
    docs_dir = repo / "docs"
    if docs_dir.is_dir():
        files += sorted(docs_dir.rglob("*.md"))
    return files


def _collect_handbook_pages(repo: pathlib.Path) -> list[pathlib.Path]:
    """The Fleet-OPS handbook/ pages.  The root and docs/ walk does not enter handbook/, and the public pages are
    dropped again by mirror_skip_reason rule (d), so what survives is the private text and handbook/README.md."""
    pages = repo / "handbook"
    if not pages.is_dir():
        return []
    return sorted(pages.rglob("*.md"))


def _unique_paths(files: Iterable[pathlib.Path]) -> list[pathlib.Path]:
    """First occurrence of each file by filesystem identity (fs_key): the coordinator is walked
    twice (as fleet_repo and as a DOC_APP_REPOS entry) and a case-variant spelling of one
    directory on a case-insensitive volume is the same file."""
    seen: set[tuple] = set()
    out: list[pathlib.Path] = []
    for f in files:
        try:
            key = fs_key(f)
        except OSError:
            continue
        if key in seen:
            continue
        seen.add(key)
        out.append(f)
    return out


def doc_id_for_path(p: pathlib.Path, doc_prefix: str = "doc") -> str:
    """The ``doc_id`` ``doc_from_file`` would assign, without reading the body."""
    info = repo_info(p)
    rel = ""
    if info:
        try:
            rel = str(canonical_path(p).relative_to(info["top"]))
        except (ValueError, OSError):
            rel = ""
    if info and rel:
        repo = info["repo"] or pathlib.Path(info["top"]).name
        return f"{doc_prefix}/{repo}/{rel}"
    try:
        home_rel = str(p.resolve().relative_to(HOME))
    except (ValueError, OSError):
        home_rel = str(p).lstrip("/")
    return f"{doc_prefix}/local/{home_rel}"


def _dedupe_docs(files: Iterable[pathlib.Path], repositories=()) -> list[pathlib.Path]:
    seen: set[tuple] = set()
    out: list[pathlib.Path] = []
    for f in files:
        try:
            authoritative = None
            repository_match = False
            normalized = f.parent.resolve() / f.name
            for repository in repositories:
                try:
                    relative = normalized.relative_to(repository.root).as_posix()
                except ValueError:
                    continue
                repository_match = True
                try:
                    authoritative = repository.blob(relative)
                except (ValueError, UnicodeError):
                    authoritative = None
                if authoritative is None:
                    break
            if authoritative is not None:
                reason = doc_exclude_reason(f, authoritative)
                if reason is not None:
                    DOC_SKIPS.append((reason, str(f)))
                    if reason in DOC_DIET_REASONS and not _legacy_skip(f):
                        DOC_EXCLUDED_NEW.append((reason, f))
                        DOC_HELD_IDS.add(doc_id_for_path(f))
                    continue
                key = fs_key(f)
                if key not in seen:
                    seen.add(key)
                    out.append(f)
                continue
            if repository_match:
                continue
            # _skip_doc stays the predicate tests patch.  OSError, including a patch
            # that raises, drops the file the way the pre-diet walk did and does not
            # hold it.
            if not f.is_file() or _skip_doc(f):
                reason = doc_exclude_reason(f) if f.is_file() else None
                if reason in DOC_DIET_REASONS and not _legacy_skip(f):
                    DOC_EXCLUDED_NEW.append((reason, f))
                    DOC_SKIPS.append((f"diet-{reason}", str(f)))
                    DOC_HELD_IDS.add(doc_id_for_path(f))
                continue
            key = fs_key(f)
        except OSError:
            continue
        if key in seen:
            continue
        seen.add(key)
        out.append(f)
    return out


def _unique_repo_dirs(
    code_dir: pathlib.Path, names: Iterable[str] = DOC_APP_REPOS
) -> list[pathlib.Path]:
    """The distinct checkouts named by `names`, in order, each spelled as on disk.

    Two entries that are one directory (os.path.samefile: AutoRotate / Autorotate on APFS, or
    a symlink) walk once.  Missing entries are dropped.
    """
    out: list[pathlib.Path] = []
    for name in names:
        cand = code_dir / name
        if not cand.is_dir():
            continue
        if any(_samefile(cand, prev) for prev in out):
            continue
        out.append(canonical_path(cand, resolve=False))
    return out


def _samefile(a: pathlib.Path, b: pathlib.Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _doc_files(
    fleet_repo: pathlib.Path,
    fleet_ops: pathlib.Path,
    extra: Iterable[pathlib.Path],
    code_dir: pathlib.Path | None = None,
    apps_dir: pathlib.Path | None = None,
    grok_home: pathlib.Path | None = None,
) -> list[pathlib.Path]:
    """Every markdown file the doc source ingests, mirror rules applied (see mirror_skip_reason).

    Skipped files are appended to DOC_SKIPS as (rule, path); iter_docs turns them into one
    warning per rule.
    """
    files: list[pathlib.Path] = []
    repositories = []
    files += _collect_repo_docs(fleet_repo, root_all_md=True)
    files += _collect_repo_docs(fleet_ops, root_all_md=True)
    files += _collect_handbook_pages(fleet_ops)
    fleet_repos = [fleet_repo]
    ops_repos = [fleet_ops]
    if code_dir is not None:
        code_dir = pathlib.Path(code_dir)
        fleet_repos.append(code_dir / "AI-Fleet-Coordinator")
        ops_repos.append(code_dir / "fleet-ops")
        for repo_dir in _unique_repo_dirs(code_dir):
            files += _collect_repo_docs(repo_dir, root_all_md=False)
        repositories, inventory_excluded = _validated_repositories(code_dir)
        for held_repo in inventory_excluded:
            # Collect the excluded repo's paths only so the filter below holds
            # them from prune; their bodies are never read (unapproved filter).
            files += _collect_repo_docs(held_repo.root, root_all_md=False)
        for discovered in repositories:
            broad = discovered.name.casefold() in ("ai-fleet-coordinator", "fleet-ops")
            files += _collect_repo_docs(discovered.root, root_all_md=broad)
            if discovered.name.casefold() == "fleet-ops":
                ops_repos.append(discovered.root)
                files += _collect_handbook_pages(discovered.root)
    live: list[pathlib.Path] = [pathlib.Path(x) for x in extra if pathlib.Path(x).exists()]
    if apps_dir is not None:
        apps = pathlib.Path(apps_dir)
        if apps.is_dir():
            live += sorted(apps.glob("*.md"))
    files += live
    # Never read the bodies of newly discovered untracked repository files.
    filtered = []
    for path in files:
        normalized = path.parent.resolve() / path.name
        allowed = True
        if code_dir is not None:
            try:
                child_name = normalized.relative_to(pathlib.Path(code_dir).resolve()).parts[0]
                child = pathlib.Path(code_dir).resolve() / child_name
                if (child / ".git").exists() and all(
                    repository.root != child for repository in repositories
                ):
                    allowed = False
                    DOC_PRUNE_HOLD_IDS.add(doc_id_for_path(path))
                    DOC_SKIPS.append(("unapproved-repository-origin", str(path)))
            except (ValueError, IndexError):
                pass
        for repository in repositories:
            try:
                relative = normalized.relative_to(repository.root).as_posix()
            except ValueError:
                continue
            from .docs_library import GitInventoryError, _tracked_tree, relative_path

            try:
                allowed = relative_path(relative).as_posix() in _tracked_tree(
                    repository.root, repository.commit
                )
            except (ValueError, GitInventoryError):
                allowed = False
            if not allowed:
                DOC_PRUNE_HOLD_IDS.add(doc_id_for_path(path))
                DOC_SKIPS.append(("untracked-or-unsafe-git-document", str(path)))
            break
        if allowed:
            filtered.append(path)
    files = filtered
    if grok_home is not None:
        grok = pathlib.Path(grok_home)
        docs = grok / "docs"
        if docs.is_dir():
            files += sorted(docs.rglob("*.md"))
    # Only a live file that the walk will really ingest can stand in for its mirrors:  one that is missing, or
    # rejected by _skip_doc (over DOC_MAX_BYTES, in a skipped directory), would leave the mirror as the only copy.
    live_basenames = {
        p.name for p in live if p.is_file() and not _is_effort_log_name(p.name) and not _skip_doc(p)
    }

    # The handbook's public pages stand down for an FLEET-PROTOCOL.md that the walk will really ingest:  the live file, or
    # (on a host without one) the coordinator's mirror, which rule (a) keeps when there is no live copy.
    def _ingestable_mirror(f: pathlib.Path) -> bool:
        try:
            return (
                f.name in PROTOCOL_DOC_NAMES
                and f.is_file()
                and not _skip_doc(f)
                and _under(f, fleet_repos)
            )
        except (
            OSError
        ):  # unreadable:  _dedupe_docs drops it too, so it cannot stand in for the pages
            return False

    simple_tools_ingested = any(n in live_basenames for n in PROTOCOL_DOC_NAMES) or any(
        _ingestable_mirror(f) for f in files
    )
    kept: list[pathlib.Path] = []
    for f in _unique_paths(files):
        reason = mirror_skip_reason(
            f,
            fleet_repos=fleet_repos,
            live_basenames=live_basenames,
            ops_repos=ops_repos,
            simple_tools_ingested=simple_tools_ingested,
        )
        if reason:
            DOC_SKIPS.append((reason, str(f)))
            continue
        kept.append(f)
    return _dedupe_docs(kept, repositories)


def doc_from_file(
    p: pathlib.Path,
    source: str = "doc",
    category: str | None = None,
    app: str = "fleet",
    seat: str = "FLEET",
    doc_prefix: str = "doc",
) -> Doc:
    info = repo_info(p)
    rel = ""
    if info:
        try:
            rel = str(canonical_path(p).relative_to(info["top"]))
        except (ValueError, OSError):
            rel = ""
    doc_id = doc_id_for_path(p, doc_prefix)
    if info and rel:
        url = blob_url(info, rel)
        created = info["dates"].get(rel, 0) * 1000 or mtime_ms(p)
    else:
        url = ""
        created = mtime_ms(p)
    md = read_text(p)
    cat = category or ("runbook" if p.name == "SKILL.md" else "doc")
    return Doc(
        doc_id=doc_id,
        title=first_heading(md, p.name),
        text_markdown=md,
        source=source,
        app=app,
        category=cat,
        seat=seat,
        url=url,
        path=str(p),
        created_at_ms=created,
        updated_at_ms=max(mtime_ms(p), created),
    )


# An omitted directory follows the host env at call time.  An explicit None still
# skips that walk, which is what the tests use to keep a fixture off the code tree.
_CALLER_DEFAULT = object()


def _configured_dir(value: object, env_name: str, fallback: pathlib.Path) -> pathlib.Path | None:
    if value is None:
        return None
    if value is _CALLER_DEFAULT:
        raw = (os.environ.get(env_name) or "").strip()
        return pathlib.Path(raw) if raw else fallback
    return pathlib.Path(str(value))


def _default_checkout(name: str) -> pathlib.Path:
    """A clone under FLEET_CODE_ROOT, or under ~/Code when that root is unset."""
    root = _configured_dir(_CALLER_DEFAULT, "FLEET_CODE_ROOT", CODE_DIR)
    if root is None:
        root = CODE_DIR
    return root / name


def iter_docs(
    fleet_repo: object = _CALLER_DEFAULT,
    fleet_ops: object = _CALLER_DEFAULT,
    extra: Iterable[pathlib.Path] = EXTRA_DOCS,
    limit: int | None = None,
    code_dir: object = _CALLER_DEFAULT,
    apps_dir: object = _CALLER_DEFAULT,
    grok_home: pathlib.Path | str | None = GROK_HOME,
) -> Iterator[Doc]:
    global LAST_DOC_WALK
    warnings_before = len(WARNINGS)
    repo = (
        _default_checkout("AI-Fleet-Coordinator")
        if fleet_repo is _CALLER_DEFAULT
        else pathlib.Path(str(fleet_repo))
    )
    ops = (
        _default_checkout("fleet-ops")
        if fleet_ops is _CALLER_DEFAULT
        else pathlib.Path(str(fleet_ops))
    )
    DOC_SKIPS.clear()
    DOC_EXCLUDED_NEW.clear()
    DOC_HELD_IDS.clear()
    DOC_PRUNE_HOLD_IDS.clear()
    files = _doc_files(
        repo,
        ops,
        extra,
        code_dir=_configured_dir(code_dir, "FLEET_CODE_ROOT", CODE_DIR),
        apps_dir=_configured_dir(apps_dir, "FLEET_APPS_ROOT", APPS_DIR),
        grok_home=None if grok_home is None else pathlib.Path(grok_home),
    )
    LAST_DOC_WALK = {"kept": list(files), "excluded_new": list(DOC_EXCLUDED_NEW)}
    _log_doc_skips()
    from . import docs_library

    code_root = _configured_dir(code_dir, "FLEET_CODE_ROOT", CODE_DIR)
    repositories = _validated_repositories(code_root)[0] if code_root else []
    canonical = {}
    documents = []
    for p in files:
        document = None
        repository_match = False
        for repository in repositories:
            try:
                relative = (p.parent.resolve() / p.name).relative_to(repository.root).as_posix()
            except ValueError:
                continue
            repository_match = True
            try:
                raw = repository.blob(relative)
            except (OSError, ValueError, docs_library.GitInventoryError):
                raw = None
            if raw is not None:
                try:
                    text = docs_library.text_from_bytes(raw, p.suffix)
                except (ValueError, UnicodeError):
                    DOC_PRUNE_HOLD_IDS.add("doc/" + repository.name + "/" + relative)
                    warn("doc: unreadable-or-excluded repository document; held from prune")
                    break
                document = Doc(
                    doc_id="doc/" + repository.name + "/" + relative,
                    title=first_heading(text, p.name),
                    text_markdown=text,
                    source="doc",
                    app=app_slug(repository.name),
                    category="doc",
                    seat="FLEET",
                    path=str(p),
                    url="https://github.com/"
                    + repository.owner
                    + "/"
                    + repository.name
                    + "/blob/"
                    + repository.commit
                    + "/"
                    + relative,
                    created_at_ms=mtime_ms(p),
                    updated_at_ms=mtime_ms(p),
                )
                document.extra.update(
                    source_commit=repository.commit, source_sha256=hashlib.sha256(raw).hexdigest()
                )
                canonical[document.doc_id] = (document, raw)
            break
        if document is not None:
            documents.append(document)
        elif repository_match:
            DOC_PRUNE_HOLD_IDS.add(doc_id_for_path(p))
            warn("doc: untracked or unsafe repository document excluded and held from prune")
        else:
            documents.append(doc_from_file(p, app=app_from_path(p, fleet_ops=ops)))
    legacy = []
    library_hashes = {}
    if code_root:

        def library_doc(path):
            return Doc(
                doc_id="",
                title=path.stem,
                text_markdown="",
                source="doc",
                app=app_from_path(path),
                category="doc",
                seat="FLEET",
                path=str(path),
                created_at_ms=mtime_ms(path),
                updated_at_ms=mtime_ms(path),
            )

        def library_excluded(path):
            # Path-only checks: library bytes are opened beneath a no-follow dirfd chain.
            folded = {part.casefold() for part in path.parts}
            return (
                bool(folded & {part.casefold() for part in DOC_SKIP_DIR_NAMES})
                or _is_effort_log_name(path.name)
                or (path.name == "SKILL.md" and bool(folded & {"skills", "fleet-skills"}))
                or (".min." in path.name.casefold())
                or ("reviews" in folded and "raw" in path.name.casefold())
            )

        legacy = list(
            docs_library.library_documents(
                pathlib.Path(code_root) / "Docs",
                repositories,
                canonical,
                library_doc,
                library_excluded,
                warn,
                known_library_hashes=library_hashes,
            )
        )
        mirrored = mirror.configured_root()
        if mirrored is not None:
            status = mirror.mirror_status(mirrored, time.time(), mirror.max_age_s())
            if status.fresh:
                if not (mirrored / "docs" / "legacy").is_dir():
                    warn("doc: legacy Docs mirror tree missing from the otherwise fresh mirror")
                legacy += list(
                    docs_library.library_documents(
                        mirrored / "docs" / "legacy",
                        repositories,
                        canonical,
                        library_doc,
                        library_excluded,
                        warn,
                        known_library_hashes=library_hashes,
                    )
                )
            else:
                warn("doc: legacy Docs mirror unavailable or stale; legacy prune must remain held")
    known = {document.doc_id for document in documents}
    documents += [entry[0] for did, entry in canonical.items() if did not in known]
    documents += legacy
    source_warnings = WARNINGS[warnings_before:]
    incomplete = any(
        any(
            token in message
            for token in (
                "invalid or unreadable generated",
                "symlink refused",
                "PDF not indexed",
                "pdf-extract",
                "unavailable or stale",
                "mirror tree missing",
                "unreadable-or-excluded",
            )
        )
        for message in source_warnings
    )
    selected = documents[:limit] if limit else documents
    SOURCE_READ_RECEIPTS["doc"] = {
        "source_complete": limit is None and not incomplete,
        "deletion_authorized": False,
        "selected_repositories": [repo.owner + "/" + repo.name for repo in repositories],
        "repository_document_counts": {
            repo.name: sum(doc.doc_id.startswith("doc/" + repo.name + "/") for doc in selected)
            for repo in repositories
        },
        "supported_library_types": sorted(docs_library.HUMAN_SUFFIXES),
        "unsupported_library_types": "JSON, JSONL, logs, code, archives, images and video; image-only PDFs receive no OCR",
        "selected_document_count": len(selected),
        "documents": {
            doc.doc_id: {
                "body_sha256": hashlib.sha256(doc.text_markdown.encode()).hexdigest(),
                "source_sha256": doc.extra.get("source_sha256"),
                "alias_count": len(doc.extra.get("source_aliases", [])),
            }
            for doc in selected
        },
        "receiver_coverage_verified": False,
    }
    for index, document in enumerate(documents):
        if limit and index >= limit:
            break
        yield document


def _log_doc_skips() -> None:
    """One warning per mirror or diet rule: count plus up to three example paths."""
    by_rule: dict[str, list[str]] = {}
    for rule, path in DOC_SKIPS:
        by_rule.setdefault(rule, []).append(path)
    known = (SKIP_APPS_MIRROR, SKIP_SKILL_COPY, SKIP_EFFORT_LOG, SKIP_HANDBOOK_MIRROR)
    diet = tuple(rule for rule in sorted(by_rule) if rule.startswith("diet-"))
    for rule in known + diet:
        paths = by_rule.get(rule)
        if not paths:
            continue
        examples = ", ".join(_home_rel(x) for x in paths[:3])
        more = f" (+{len(paths) - 3} more)" if len(paths) > 3 else ""
        warn(f"doc: skipped {len(paths)} {rule} file(s): {examples}{more}")


def _home_rel(path: str) -> str:
    try:
        return "~/" + str(pathlib.Path(path).relative_to(HOME))
    except ValueError:
        return path


# --------------------------------------------------------------------------- skills


def skill_tree(skill_dir: pathlib.Path) -> str:
    """'~/.claude/skills' -> 'claude', '~/.cursor/skills' -> 'cursor', '/x/claude' -> 'claude'."""
    d = pathlib.Path(skill_dir)
    name = d.parent.name if d.name == "skills" and d.parent.name else d.name
    tree = re.sub(r"[^A-Za-z0-9_\-]+", "-", name.lstrip(".")).strip("-").lower()
    return tree or "local"


def resolved_skill_dirs() -> tuple[pathlib.Path, ...]:
    """Skill trees for this call.  The mirror root replaces the home trees."""
    root = mirror.configured_root()
    if root is not None:
        return mirror.skill_dirs(root)
    return SKILL_DIRS


def resolved_memory_dirs() -> tuple[pathlib.Path, pathlib.Path]:
    """Claude project memories and Codex memories for this call."""
    root = mirror.configured_root()
    if root is not None:
        return mirror.memory_claude(root), mirror.memory_codex(root)
    return CLAUDE_PROJECTS, CODEX_MEMORIES


def iter_skills(
    skill_dirs: Iterable[pathlib.Path] | None = None, limit: int | None = None
) -> Iterator[Doc]:
    """One Doc per SKILL.md.  doc_id is unique per tree (skill/claude/<name>, skill/cursor/<name>);
    a byte-identical copy in a later tree is skipped (the first tree wins) so the same content is
    not chunked twice under two ids.  An omitted directory list is resolved at call time."""
    chosen = resolved_skill_dirs() if skill_dirs is None else skill_dirs
    seen_hash: set[str] = set()
    n = 0
    for d in chosen:
        d = pathlib.Path(d)
        if not d.exists():
            continue
        tree = skill_tree(d)
        for p in sorted(d.rglob("SKILL.md")):
            if limit and n >= limit:
                return
            from .docs_library import safe_file

            relative = p.relative_to(d).as_posix()
            try:
                md = safe_file(d, relative).decode("utf-8")
            except (OSError, ValueError, UnicodeError):
                warn("skill: unsafe or unreadable skill file skipped")
                continue
            h = hashlib.sha256(md.encode("utf-8")).hexdigest()
            if h in seen_hash:
                continue
            seen_hash.add(h)
            meta, _ = frontmatter(md)
            name = meta.get("name") or p.parent.name
            ts = mtime_ms(p)
            n += 1
            yield Doc(
                doc_id=f"skill/{tree}/{p.parent.relative_to(d).as_posix()}",
                title=name,
                text_markdown=md,
                source="skill",
                app="fleet",
                category="runbook",
                seat="FLEET",
                url="",
                path=str(p),
                created_at_ms=ts,
                updated_at_ms=ts,
            )


# --------------------------------------------------------------------------- memory

_MEMORY_TYPES = {
    "user": "preference",
    "feedback": "preference",
    "project": "lesson",
    "reference": "infrastructure",
}


def project_slug(dirname: str) -> str:
    s = dirname
    for prefix in ("-Users-jay-", "-Users-jay"):
        if s.startswith(prefix):
            s = s[len(prefix) :]
            break
    s = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower()
    return s or "home"


def app_from_project(slug: str) -> str:
    for key in (
        "congress-trading-shared",
        "socratic-trade",
        "congress-trade",
        "usage-monitor",
        "api-usage-monitor",
        "botfleet",
        "openmausbot",
        "dealdex",
        "autorotate",
        "contactlogo",
        "personal-site",
        "agentic-trading",
        "trading-live",
        "trading",
        "ai-fleet-coordinator",
        "fleet-ops",
    ):
        if key in slug:
            return app_slug(key)
    return "fleet"


def app_from_path(path: pathlib.Path, fleet_ops: pathlib.Path | str | None = None) -> str:
    """Infer an app slug from a filesystem path (repo folder, Claude project dir, session cwd)."""
    try:
        resolved = pathlib.Path(path).resolve()
    except OSError:
        resolved = pathlib.Path(path)
    if fleet_ops:
        try:
            ops = pathlib.Path(fleet_ops).resolve()
            if resolved == ops or ops in resolved.parents:
                return "fleet-ops"
        except OSError:
            if "fleet-ops" in resolved.parts:
                return "fleet-ops"
    slug = project_slug("-".join(resolved.parts))
    return app_from_project(slug)


def _memory_doc(p: pathlib.Path, seat: str, doc_id: str, app: str, text: str | None = None) -> Doc:
    md = read_text(p) if text is None else text
    meta, _ = frontmatter(md)
    cat = _MEMORY_TYPES.get((meta.get("type") or "").lower(), "lesson")
    title = meta.get("name") or first_heading(md, p.stem)
    ts = mtime_ms(p)
    upd = parse_ts_ms(meta.get("modified")) or ts
    return Doc(
        doc_id=doc_id,
        title=title,
        text_markdown=md,
        source="memory",
        app=app,
        category=cat,
        seat=seat,
        url="",
        path=str(p),
        created_at_ms=min(ts, upd) or ts,
        updated_at_ms=max(ts, upd),
    )


def iter_memory(
    claude_projects: pathlib.Path | str | None = None,
    codex_memories: pathlib.Path | str | None = None,
    limit: int | None = None,
) -> Iterator[Doc]:
    """Memory files.  An omitted path is resolved at call time, including the mirror."""
    default_claude, default_codex = resolved_memory_dirs()
    n = 0
    cp = pathlib.Path(default_claude if claude_projects is None else claude_projects)
    if cp.exists():
        for mem_dir in sorted(cp.glob("*/memory")):
            slug = project_slug(mem_dir.parent.name)
            for p in sorted(mem_dir.rglob("*.md")):
                if p.name == "MEMORY.md":
                    continue
                if limit and n >= limit:
                    return
                from .docs_library import safe_file

                relative = p.relative_to(mem_dir).as_posix()
                try:
                    text = safe_file(mem_dir, relative).decode("utf-8")
                except (OSError, ValueError, UnicodeError):
                    warn("memory: unsafe or unreadable memory file skipped")
                    continue
                n += 1
                yield _memory_doc(
                    p,
                    "CLAUDE",
                    f"memory/claude/{slug}/{relative}",
                    app_from_project(slug),
                    text=text,
                )
    cm = pathlib.Path(default_codex if codex_memories is None else codex_memories)
    if cm.exists():
        for p in sorted(cm.rglob("*.md")):
            if limit and n >= limit:
                return
            from .docs_library import safe_file

            relative = p.relative_to(cm).as_posix()
            try:
                text = safe_file(cm, relative).decode("utf-8")
            except (OSError, ValueError, UnicodeError):
                warn("memory: unsafe or unreadable memory file skipped")
                continue
            n += 1
            yield _memory_doc(p, "CODEX", f"memory/codex/{relative}", "fleet", text=text)


# --------------------------------------------------------------------------- apple notes

_BRACKET = re.compile(r"^\s*\[([^\]]+)\]")


def _as_seat(token: str) -> str | None:
    """The canonical seat tag a bracket token names, or None when it names a team key."""
    low = token.lower()
    if re.match(r"^(gb|bf)-", low):
        return token.upper()
    return SEAT_ALIASES.get(low)


def parse_note_title(title: str) -> tuple[str, str]:
    """'[AFC, Claude] Topic' -> (app, seat).  The title convention puts the team keys first and the
    agent last, so the tokens are scanned from the right for a seat before anything is read as
    a team key.  Multi-team takes the first key.  Role tags (`GB-*`, `BF-*`) resolve by prefix."""
    m = _BRACKET.match(title or "")
    app, seat = "fleet", "FLEET"
    if not m:
        return app, seat
    toks = [t.strip() for t in re.split(r"[,/]", m.group(1)) if t.strip()]
    seat_idx = None
    for i in range(len(toks) - 1, -1, -1):
        found = _as_seat(toks[i])
        if found and found != "FLEET":
            seat, seat_idx = found, i
            break
    apps = [t for i, t in enumerate(toks) if i != seat_idx]
    if apps:
        app = app_slug(apps[0])
    return app, seat


def iter_apple_notes(
    records: Iterable[dict] | None = None, limit: int | None = None, log=None
) -> Iterator[Doc]:
    """Docs from `notes_export.export_notes()` (or pre-fetched records for tests).

    When Notes.app cannot be driven (`NotesUnavailable`) the cached records are served instead;
    the error is logged and recorded as a run warning so the report shows the degradation.
    """
    if records is None:
        from . import notes_export
        from .core import eprint

        log = log or eprint
        try:
            records = notes_export.export_notes(log=log)
        except notes_export.NotesUnavailable as e:
            records = list(notes_export.iter_cached())
            msg = f"apple-note: Notes unavailable ({e}); served {len(records)} cached notes"
            log(f"[apple-note] WARNING {msg}")
            warn(msg)
    from .notes_export import strip_title_line

    n = 0
    for rec in records:
        title = (rec.get("name") or "").strip()
        text = strip_title_line(rec.get("text") or "", title)
        if len(text.strip()) < 20:
            continue  # empty "New Note" shells
        if limit and n >= limit:
            return
        n += 1
        app, seat = parse_note_title(title)
        created = parse_ts_ms(rec.get("created"))
        updated = parse_ts_ms(rec.get("modified")) or created
        nid = rec.get("id", "")
        yield Doc(
            doc_id="note/" + nid.replace("x-coredata://", ""),
            title=title or "Untitled note",
            text_markdown=text,
            source="apple-note",
            app=app,
            category="note",
            seat=seat,
            url="",
            path="",
            created_at_ms=created or updated,
            updated_at_ms=updated,
        )


# --------------------------------------------------------------------------- chat logs

CHAT_SEATS = {
    "claude": "CLAUDE",
    "grok": "GROK",
    "cursor": "CURSOR",
    "codex": "CODEX",
    "gemini": "AG",
}
CHAT_SKIP_NAMES = frozenset(
    {
        "events.jsonl",
        "updates.jsonl",
        "rewind_points.jsonl",
        "signals.json",
        "journal.jsonl",
        "system_prompt.txt",
        "permission.toml",
        "permissions.toml",
        "summary.json",
        "prompt_context.json",
        "announcement_state.json",
        "resources_state.json",
        "transcript_full.jsonl",
    }
)
CHAT_SKIP_TYPES = frozenset(
    {
        "queue-operation",
        "mode",
        "permission-mode",
        "attachment",
        "progress",
        "system",
        "file-history-snapshot",
        "bridge-session",
        "last-prompt",
        "tool_result",
        "tool-result",
        "reasoning",
        "function_call",
        "function_call_output",
        "turn_context",
        "session_meta",
        "event_msg",
        "GENERIC",
    }
)
_TEXT_BLOCK_TYPES = frozenset(
    {
        "text",
        "input_text",
        "output_text",
        "inputtext",
        "outputtext",
    }
)
_SKIP_BLOCK_TYPES = frozenset(
    {
        "tool_use",
        "tool_result",
        "tool-result",
        "tool_call",
        "function_call",
        "function_call_output",
        "image",
        "image_url",
        "thinking",
        "reasoning",
        "redacted_thinking",
    }
)
_SECRET_TOKEN_RE = re.compile(r"(ghp_|github_pat_|sk-ant-|xoxb-|xoxp-|xoxa-)")
_OWNER_RULING_RE = re.compile(
    r"(?i)\b(?:owner\s+(?:ruling|preference|directive)|owner\s+prefers|"
    r"owner\s+said|jay\s+(?:said|wants)|binding\s+for\s+every|"
    r"do\s+not\s+treat\s+this\s+as|from\s+now\s+on|canonical:)\b"
)
_INFRA_POLICY_RE = re.compile(
    r"(?i)\b(?:qdrant|tei-bge|coolify|infisical|tailscale|cx43|"
    r"fleet-agents|embed(?:ding)?\s+space|ingest\.lock)\b"
)
_USER_REQUEST_RE = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.DOTALL)
_MODE_ONLY_RE = re.compile(
    r"^(?:plan|default|acceptEdits|bypassPermissions|dontAsk|don't ask)$", re.IGNORECASE
)
_GROK_MD_HEAD = re.compile(
    r"(?im)^(?:#{1,3}\s*)?(?:\*\*)?(user|assistant|human|grok|owner)(?:\*\*)?\s*:?\s*$"
)


def _secret_path(path: pathlib.Path) -> bool:
    return ".secrets" in path.parts or path.name.endswith(".lock")


def _drop_secret_lines(text: str) -> str:
    return "\n".join(ln for ln in text.splitlines() if not _SECRET_TOKEN_RE.search(ln))


def _text_from_content(content: object, *, budget: int = TURN_MAX_CHARS) -> str:
    """Pull user-visible text from str | list[blocks] | dict.  Skip tool payloads."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, dict):
        t = str(content.get("type") or "").lower()
        if t in _SKIP_BLOCK_TYPES or t.endswith("tool_result") or t.endswith("tool_use"):
            return ""
        text = content.get("text")
        if isinstance(text, str) and (not t or t in _TEXT_BLOCK_TYPES):
            return text.strip()
        if "content" in content:
            return _text_from_content(content["content"], budget=budget)
        return ""
    if isinstance(content, list):
        parts: list[str] = []
        size = 0
        for item in content:
            piece = _text_from_content(item, budget=budget)
            if not piece:
                continue
            parts.append(piece)
            size += len(piece)
            if size > budget:
                break
        return "\n".join(parts).strip()
    return ""


def _is_noise_turn(text: str) -> bool:
    t = text.strip()
    if not t:
        return True
    if _MODE_ONLY_RE.fullmatch(t):
        return True
    if t.startswith("<command-name>") or t.startswith("<local-command"):
        return True
    if t.startswith("Caveat: The messages below were generated"):
        return True
    return False


def _looks_like_ruling(text: str) -> bool:
    return bool(_OWNER_RULING_RE.search(text))


def _iter_jsonl(path: pathlib.Path) -> Iterator[dict]:
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if len(line) > JSONL_LINE_MAX:
                    continue
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    yield obj
    except OSError:
        return


def _add_turn(turns: list[tuple[str, str]], role: str, text: str) -> None:
    text = _drop_secret_lines(text).strip()
    if _is_noise_turn(text) or len(text) > TURN_MAX_CHARS:
        return
    turns.append((role, text))


def _docs_from_turns(
    turns: list[tuple[str, str]], *, platform: str, stable_id: str, path: pathlib.Path, app: str
) -> Iterator[Doc]:
    """Owner 2026-09-02: chat mining is a rare infra/policy scan, not a lesson dump.

    Only user turns that look like an owner ruling or infra/policy shift become Docs.
    Agents contribute lessons themselves via recall_contribute; transcripts hide the
    token-waste that made the lesson.
    """
    if not turns:
        return
    ts = mtime_ms(path)
    n = 0
    for role, text in turns:
        if role != "user":
            continue
        if not _looks_like_ruling(text):
            continue
        body = text.strip()
        if len(body) < 20:
            continue
        n += 1
        cat = "infrastructure" if _INFRA_POLICY_RE.search(body) else "preference"
        title = first_heading(body, f"{platform} owner ruling")
        if len(title) > 80:
            title = title[:77].rstrip() + "..."
        yield Doc(
            doc_id=f"chat/{platform}/{stable_id}#ruling{n}",
            title=title,
            text_markdown=body + "\n",
            source="chat-log",
            app=app,
            category=cat,
            seat="OWNER",
            url="",
            path=str(path),
            created_at_ms=ts,
            updated_at_ms=ts,
            extra={"platform": platform, "ruling": n},
        )


def _parse_claude_jsonl(path: pathlib.Path) -> list[tuple[str, str]]:
    turns: list[tuple[str, str]] = []
    for obj in _iter_jsonl(path):
        t = str(obj.get("type") or "")
        if t in CHAT_SKIP_TYPES:
            continue
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
        role = str(msg.get("role") or t or "").lower()
        if role not in ("user", "assistant"):
            continue
        text = _text_from_content(msg.get("content"))
        _add_turn(turns, role, text)
    return turns


def _parse_grok_jsonl(path: pathlib.Path) -> list[tuple[str, str]]:
    turns: list[tuple[str, str]] = []
    for obj in _iter_jsonl(path):
        t = str(obj.get("type") or "").lower()
        if t in CHAT_SKIP_TYPES or t in {"reasoning", "tool_result", "system"}:
            continue
        if t not in ("user", "assistant"):
            continue
        text = _text_from_content(obj.get("content"))
        _add_turn(turns, t, text)
    return turns


def _parse_grok_transcript_md(path: pathlib.Path) -> list[tuple[str, str]]:
    try:
        raw = read_text(path)
    except OSError:
        return []
    turns: list[tuple[str, str]] = []
    role = ""
    buf: list[str] = []

    def flush() -> None:
        nonlocal role, buf
        if role and buf:
            mapped = "user" if role in ("user", "human", "owner") else "assistant"
            _add_turn(turns, mapped, "\n".join(buf))
        role, buf = "", []

    for line in raw.splitlines():
        m = _GROK_MD_HEAD.match(line)
        if m:
            flush()
            role = m.group(1).lower()
            continue
        if role:
            buf.append(line)
    flush()
    return turns


def _parse_cursor_jsonl(path: pathlib.Path) -> list[tuple[str, str]]:
    turns: list[tuple[str, str]] = []
    for obj in _iter_jsonl(path):
        role = str(obj.get("role") or "").lower()
        if role not in ("user", "assistant"):
            continue
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
        text = _text_from_content(msg.get("content") if isinstance(msg, dict) else None)
        _add_turn(turns, role, text)
    return turns


def _parse_codex_jsonl(path: pathlib.Path) -> list[tuple[str, str]]:
    turns: list[tuple[str, str]] = []
    for obj in _iter_jsonl(path):
        if str(obj.get("type") or "") != "response_item":
            continue
        pl = obj.get("payload")
        if not isinstance(pl, dict):
            continue
        if str(pl.get("type") or "") not in ("message", ""):
            continue
        role = str(pl.get("role") or "").lower()
        if role not in ("user", "assistant"):
            continue
        text = _text_from_content(pl.get("content"))
        _add_turn(turns, role, text)
    return turns


def _parse_gemini_jsonl(path: pathlib.Path) -> list[tuple[str, str]]:
    turns: list[tuple[str, str]] = []
    for obj in _iter_jsonl(path):
        typ = str(obj.get("type") or obj.get("role") or "")
        if typ in CHAT_SKIP_TYPES:
            continue
        if typ in ("USER_INPUT", "user"):
            raw = obj.get("content")
            text = raw if isinstance(raw, str) else _text_from_content(raw)
            m = _USER_REQUEST_RE.search(text)
            if m:
                text = m.group(1)
            text = re.sub(r"<ADDITIONAL_METADATA>.*", "", text, flags=re.DOTALL)
            _add_turn(turns, "user", text)
        elif typ in ("PLANNER_RESPONSE", "MODEL_RESPONSE", "assistant", "ASSISTANT"):
            raw = obj.get("content")
            if not raw:
                continue
            text = raw if isinstance(raw, str) else _text_from_content(raw)
            text = text.replace("&nbsp;", " ")
            _add_turn(turns, "assistant", text)
        else:
            role = str(obj.get("role") or "").lower()
            if role in ("user", "assistant"):
                _add_turn(turns, role, _text_from_content(obj.get("content") or obj.get("message")))
    return turns


def _yield_chat(path: pathlib.Path, platform: str, stable_id: str, app: str) -> Iterator[Doc]:
    if _secret_path(path) or path.name in CHAT_SKIP_NAMES:
        return
    parsers = {
        "claude": _parse_claude_jsonl,
        "grok": _parse_grok_jsonl,
        "cursor": _parse_cursor_jsonl,
        "codex": _parse_codex_jsonl,
        "gemini": _parse_gemini_jsonl,
    }
    parse = parsers.get(platform)
    if parse is None:
        return
    turns = parse(path)
    yield from _docs_from_turns(turns, platform=platform, stable_id=stable_id, path=path, app=app)


def _claude_chat_files(root: pathlib.Path) -> Iterator[pathlib.Path]:
    if not root.exists():
        return
    for p in sorted(root.rglob("*.jsonl")):
        if p.name in CHAT_SKIP_NAMES or _secret_path(p):
            continue
        if "memory" in p.parts:
            continue
        yield p


def _grok_chat_files(root: pathlib.Path) -> Iterator[tuple[pathlib.Path, str]]:
    if not root.exists():
        return
    seen: set[pathlib.Path] = set()
    for hist in sorted(root.rglob("chat_history.jsonl")):
        if _secret_path(hist) or hist.name in CHAT_SKIP_NAMES:
            continue
        seen.add(hist.parent)
        yield hist, hist.parent.name
    for md in sorted(root.rglob("transcript.md")):
        if _secret_path(md) or md.parent in seen:
            continue
        yield md, md.parent.name


def _cursor_chat_files(root: pathlib.Path) -> Iterator[pathlib.Path]:
    if not root.exists():
        return
    for p in sorted(root.rglob("*.jsonl")):
        if "agent-transcripts" not in p.parts:
            continue
        if p.name in CHAT_SKIP_NAMES or _secret_path(p):
            continue
        yield p


def _codex_chat_files(root: pathlib.Path) -> Iterator[pathlib.Path]:
    if not root.exists():
        return
    for p in sorted(root.rglob("*.jsonl")):
        if p.name in CHAT_SKIP_NAMES or _secret_path(p):
            continue
        yield p


def _gemini_chat_files(root: pathlib.Path) -> Iterator[pathlib.Path]:
    if not root.exists():
        return
    seen: set[pathlib.Path] = set()
    for p in sorted(root.rglob("*.jsonl")):
        if "chunks" in p.parts or p.name in CHAT_SKIP_NAMES or _secret_path(p):
            continue
        if p.name == "history.jsonl":
            continue
        try:
            rp = p.resolve()
        except OSError:
            continue
        if rp in seen:
            continue
        # Prefer transcript.jsonl over other logs in the same folder.
        if p.name != "transcript.jsonl" and (p.parent / "transcript.jsonl").is_file():
            continue
        seen.add(rp)
        yield p


def _gemini_stable_id(path: pathlib.Path) -> str:
    parts = path.parts
    if "brain" in parts:
        i = parts.index("brain")
        if i + 1 < len(parts):
            return parts[i + 1]
    if "conversations" in parts:
        return path.stem
    return path.stem


def iter_chat_logs(
    claude_projects: pathlib.Path | str | None = CLAUDE_PROJECTS,
    grok_sessions: pathlib.Path | str | None = GROK_SESSIONS,
    cursor_projects: pathlib.Path | str | None = CURSOR_PROJECTS,
    codex_sessions: pathlib.Path | str | None = CODEX_SESSIONS,
    gemini_home: pathlib.Path | str | None = GEMINI_HOME,
    limit: int | None = None,
) -> Iterator[Doc]:
    """User + assistant turns from local agent transcripts.  Roots are injectable for tests."""
    n = 0

    def emit(docs: Iterable[Doc]) -> Iterator[Doc]:
        nonlocal n
        for d in docs:
            if limit and n >= limit:
                return
            n += 1
            yield d

    if claude_projects is not None:
        root = pathlib.Path(claude_projects)
        for p in _claude_chat_files(root):
            if limit and n >= limit:
                return
            app = app_from_path(p)
            yield from emit(_yield_chat(p, "claude", p.stem, app))
    if grok_sessions is not None:
        root = pathlib.Path(grok_sessions)
        for p, stable in _grok_chat_files(root):
            if limit and n >= limit:
                return
            app = app_from_path(p)
            if p.suffix == ".md":
                turns = _parse_grok_transcript_md(p)
                yield from emit(
                    _docs_from_turns(turns, platform="grok", stable_id=stable, path=p, app=app)
                )
            else:
                yield from emit(_yield_chat(p, "grok", stable, app))
    if cursor_projects is not None:
        root = pathlib.Path(cursor_projects)
        for p in _cursor_chat_files(root):
            if limit and n >= limit:
                return
            app = app_from_path(p)
            yield from emit(_yield_chat(p, "cursor", p.stem, app))
    if codex_sessions is not None:
        root = pathlib.Path(codex_sessions)
        for p in _codex_chat_files(root):
            if limit and n >= limit:
                return
            app = app_from_path(p)
            yield from emit(_yield_chat(p, "codex", p.stem, app))
    if gemini_home is not None:
        root = pathlib.Path(gemini_home)
        for p in _gemini_chat_files(root):
            if limit and n >= limit:
                return
            app = app_from_path(p)
            yield from emit(_yield_chat(p, "gemini", _gemini_stable_id(p), app))


# --------------------------------------------------------------------------- linear (the live board)
#
# THE BOARD was retired 2026-10-19 (AFC-363);  the frozen findings.db keeps the old rows
# searchable, but nothing new can ever arrive from it, so the corpus has missed every board
# point since the freeze.  Linear is the live board now (docs/protocols/linear-migration.md).
# This generator reads Linear through the board CLI stack (in-process, read-only GraphQL)
# so credential lookup, per-run token reuse, refresh on expiry or 401, and rate limiting
# stay in the one sanctioned place instead of being duplicated here.
#
# Linear replaces the frozen board corpus. Every live or archived issue is eligible,
# including imported issues untouched since the freeze. Only committed ingest state may
# suppress a routine refetch; FULL bypasses that cache. A committed updatedAt cursor
# limits the id scan to issues updated since that cursor minus an overlap. The cursor
# advances only after a clean source run. A missing, corrupt, or stale cursor, and a
# weekly full sweep, read every id. Retired coverage files are used only by explicit
# migration verification, never by the normal Linear source.

LINEAR_FREEZE = os.environ.get("FLEET_RAG_LINEAR_FREEZE", "2026-10-19T00:00:00.000Z")
LINEAR_PAGE = 250
LINEAR_FULL_PAGE = 50  # full nodes are heavy (descriptions + comments);  keep each call modest
# Keep the CLI cap. Halve issue chunks, then retry a single issue with one node per
# connection and adapt later connection-page widths. A single oversized field remains
# explicitly incomplete; no response or document is truncated.
LINEAR_MAX_CHARS = 64_000
LINEAR_COMMENT_PAGE = 100
LINEAR_QUERY_TIMEOUT_S = 120
# One absolute deadline shared by every page of one scan or fetch operation (Kody: a fresh
# per-page timeout lets aggregate runtime grow without bound).
LINEAR_DEADLINE_S = 1800  # per-operation stall bound;  FLEET_RAG_LINEAR_DEADLINE_S overrides


def _linear_deadline() -> float:
    try:
        budget = int(os.environ.get("FLEET_RAG_LINEAR_DEADLINE_S") or LINEAR_DEADLINE_S)
    except ValueError:
        budget = LINEAR_DEADLINE_S
    return time.monotonic() + max(budget, 1)


def _linear_remaining(deadline: float | None) -> int:
    if deadline is None:
        return LINEAR_QUERY_TIMEOUT_S
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise LinearSourceError("linear: the operation's shared deadline was exceeded")
    return max(1, min(LINEAR_QUERY_TIMEOUT_S, int(remaining)))


_LINEAR_LIGHT_FIELDS = "nodes { id identifier updatedAt } pageInfo { hasNextPage endCursor }"
_LINEAR_FULL_FIELDS = (
    "nodes { id identifier title url description priority createdAt updatedAt "
    "state { name type } team { key } labels(first: 100) { nodes { name } pageInfo { hasNextPage endCursor } } "
    "attachments(first: 100) { nodes { url } pageInfo { hasNextPage endCursor } } "
    "comments(first: %d, orderBy: createdAt) { nodes { body createdAt user { displayName } "
    "externalUser { displayName } } pageInfo { hasNextPage endCursor } } } "
    "pageInfo { hasNextPage endCursor }" % LINEAR_COMMENT_PAGE
)

# Linear priority number -> the severity the board would have carried (README mapping:
# Urgent P0, High P1, Medium P2, Low P3/P4, none -).  A Severity/<P> label wins when present.
_LINEAR_PRIORITY_SEVERITY = {0: "", 1: "P0", 2: "P1", 3: "P2", 4: "P3"}

# Team key -> canonical corpus app slug, grounded in the frozen board's own rows (join of the
# migration map against findings.db) and docs/protocols/linear-migration.md.  Teams whose key
# already aliases cleanly in APP_ALIASES (st, ct, um, cts, dd, ps, ar, cl, bf) are not listed;
# unknown future keys pass through app_slug lowercased.  The migration's app:<slug> label on an
# issue always wins over this fallback, because merged rows keep their original board app.
LINEAR_TEAM_APP = {
    "AFC": "fleet",  # AI-Fleet-Coordinator itself
    "OPS": "fleet-ops",
    "C": "clutch",
    "CK": "clutch",  # the migration map used the CK key before the live C key existed
    "HH": "hoghunter",
    "CC": "codecaps",
}


def _linear_app(team_key, label_names) -> str:
    """The corpus app slug for a Linear issue:  the migration's app:<slug> label first (it
    preserves the original board app for rows merged across teams), else the team's canonical
    app."""
    for name in label_names:
        if name.startswith("app:"):
            return app_slug(name[len("app:") :])
    return app_slug(LINEAR_TEAM_APP.get((team_key or "").upper(), team_key))


class LinearSourceError(FleetRagError):
    """The simple-board read failed;  the run must record the source as errored, not yield zero."""

    def __init__(self, msg: str, *, overflow: bool = False):
        super().__init__(msg)
        # True only for the CLI's fixed size-cap refusal;  that one may degrade to a smaller
        # read or a skip, every other failure raises.
        self.overflow = overflow


# Which seat's Linear app the ingest reads as (AFC-677, Jay 2026-11-09):  BF-ORACLE first, and
# GB-ORACLE when BF-ORACLE's pair is missing or its credentials fail.  The pairs come from the
# environment only (LINEAR_<SEAT>_CLIENT_ID / _SECRET, the names simple-board and Infisical AI
# Fleet Coordinator /linear use);  the launcher exports them.  An explicit LINEAR_CLIENT_ID pair
# in the environment still wins and is used alone.
LINEAR_SEATS_ENV = "FLEET_RAG_LINEAR_SEATS"
LINEAR_DEFAULT_SEATS = ("BF-ORACLE", "GB-ORACLE")
LINEAR_MAX_SEATS = 2  # the preferred seat and one fallback;  more would only multiply failing calls
_LINEAR_SEAT_RE = re.compile(r"[A-Z0-9-]{1,40}")
# Only these count as "this seat's credentials do not work":  simple-board's missing-identity exit 4,
# an OAuth invalid_client, or an HTTP 401/403 named as a status (word-bounded, so an id or count
# that merely contains 401 never triggers a fallback).
_LINEAR_AUTH_RE = re.compile(
    r"no Linear app credentials|invalid_client|\b(?:HTTP|status)[ :]*(?:401|403)\b|\b(?:401|403) (?:Unauthorized|Forbidden)\b",
    re.IGNORECASE,
)
_linear_failed_seats: set[str] = set()  # seats whose credentials failed in THIS run (by name)
LINEAR_SEAT_USED: str | None = None


def reset_linear_seat_state() -> None:
    """Forget the previous run's seat outcome:  each run re-evaluates from the preferred seat."""
    global LINEAR_SEAT_USED
    _linear_failed_seats.clear()
    LINEAR_SEAT_USED = None
    linear_board.reset_sessions()


def _linear_seat_names() -> list[str]:
    raw = os.environ.get(LINEAR_SEATS_ENV, "").strip()
    if not raw:
        return list(LINEAR_DEFAULT_SEATS)
    seats: list[str] = []
    invalid = 0
    for part in raw.split(","):
        seat = part.strip().upper()
        if not seat:
            continue
        if not _LINEAR_SEAT_RE.fullmatch(seat):
            invalid += 1
            continue
        if seat not in seats:
            seats.append(seat)
    if invalid:
        warn(f"linear: ignored {invalid} invalid seat name(s) in {LINEAR_SEATS_ENV}")
    if len(seats) > LINEAR_MAX_SEATS:
        warn(
            f"linear: {LINEAR_SEATS_ENV} names {len(seats)} seats;  using the first {LINEAR_MAX_SEATS}"
        )
    return seats[:LINEAR_MAX_SEATS]


def _linear_seat_envs() -> list[tuple[str, dict]]:
    """(seat, subprocess env) for each configured seat whose pair is present, in order.  One base
    snapshot of the environment is taken, with every seat pair removed, and each seat's env adds
    only its own pair as LINEAR_CLIENT_ID / LINEAR_CLIENT_SECRET."""
    if (
        os.environ.get("LINEAR_CLIENT_ID", "").strip()
        and os.environ.get("LINEAR_CLIENT_SECRET", "").strip()
    ):
        return [("LINEAR_CLIENT_ID", dict(os.environ))]
    seats = _linear_seat_names()
    pairs: list[tuple[str, str, str]] = []
    for seat in seats:
        k = seat.replace("-", "_")
        cid = os.environ.get(f"LINEAR_{k}_CLIENT_ID", "").strip()
        sec = os.environ.get(f"LINEAR_{k}_CLIENT_SECRET", "").strip()
        if cid and sec:
            pairs.append((seat, cid, sec))
    if not pairs:
        return []
    base = {
        key: val
        for key, val in os.environ.items()
        if not (key.startswith("LINEAR_") and key.endswith(("_CLIENT_ID", "_CLIENT_SECRET")))
    }
    return [
        (seat, {**base, "LINEAR_CLIENT_ID": cid, "LINEAR_CLIENT_SECRET": sec})
        for seat, cid, sec in pairs
    ]


def _linear_is_auth_failure(proc: subprocess.CompletedProcess) -> bool:
    if proc.returncode == 0:
        return False
    return proc.returncode == 4 or bool(_LINEAR_AUTH_RE.search(proc.stderr or ""))


def _linear_is_auth_failure_board(err: linear_board.BoardCliFailure) -> bool:
    if err.code in (4, 6):
        return True
    return bool(_LINEAR_AUTH_RE.search(err.stderr or ""))


def _linear_board_failure(err: linear_board.BoardCliFailure) -> LinearSourceError:
    stderr = err.stderr or ""
    if "exceeds --max-chars" in stderr:
        return LinearSourceError(
            f"linear: simple-board api query exited {err.code}: response exceeds the CLI size cap",
            overflow=True,
        )
    if "no Linear app credentials" in stderr or err.code == 4:
        return LinearSourceError(
            f"linear: simple-board api query exited {err.code}: no Linear app identity "
            f"for this run (the shared Fleet app was retired 2026-11-05;  export "
            f"LINEAR_BF_ORACLE_CLIENT_ID/_SECRET or LINEAR_GB_ORACLE_CLIENT_ID/_SECRET, or "
            f"LINEAR_CLIENT_ID and LINEAR_CLIENT_SECRET)"
        )
    return LinearSourceError(f"linear: simple-board api query exited {err.code}")


def _linear_budget_left(deadline: float, timeout_s: int) -> float:
    """The caller's remaining budget for this read, or a fail-closed budget error.

    Every board attempt is forwarded the remaining budget as its own socket/retry
    deadline, so the budget binds the blocking read itself on any thread and no
    process-wide timer is ever touched."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise _linear_board_failure(
            linear_board.BoardCliFailure(124, f"linear: query exceeded {timeout_s}s budget")
        )
    return left


def _linear_run(query: str, timeout_s: int) -> dict:
    """One board GraphQL read as the first configured seat whose credentials have not failed
    this run, falling back seat by seat on a credential failure (and only on one).  ``timeout_s``
    is the caller's total budget for the read, seat fallbacks included:  each attempt gets
    the remaining budget, never the board client's unrelated default."""
    deadline = time.monotonic() + max(1, timeout_s)
    global LINEAR_SEAT_USED
    candidates = _linear_seat_envs()
    if not candidates:
        cid = os.environ.get("LINEAR_CLIENT_ID", "").strip()
        sec = os.environ.get("LINEAR_CLIENT_SECRET", "").strip()
        if not (cid and sec):
            raise _linear_board_failure(
                linear_board.BoardCliFailure(4, "no Linear app credentials")
            )
        try:
            return linear_board.query(
                "LINEAR_CLIENT_ID",
                cid,
                sec,
                query,
                max_chars=LINEAR_MAX_CHARS,
                timeout_s=_linear_budget_left(deadline, timeout_s),
            )
        except linear_board.BoardCliFailure as err:
            raise _linear_board_failure(err) from None
    live = [c for c in candidates if c[0] not in _linear_failed_seats] or candidates[-1:]
    last_err: linear_board.BoardCliFailure | None = None
    for n, (seat, env) in enumerate(live):
        try:
            data = linear_board.query(
                seat,
                env["LINEAR_CLIENT_ID"],
                env["LINEAR_CLIENT_SECRET"],
                query,
                max_chars=LINEAR_MAX_CHARS,
                timeout_s=_linear_budget_left(deadline, timeout_s),
            )
        except linear_board.BoardCliFailure as err:
            last_err = err
            if not _linear_is_auth_failure_board(err):
                raise _linear_board_failure(err) from None
            _linear_failed_seats.add(seat)
            if n + 1 < len(live):
                warn(f"linear: {seat} credentials failed (exit {err.code});  falling back")
            continue
        if LINEAR_SEAT_USED != seat:
            LINEAR_SEAT_USED = seat
            warn(f"linear: reading Linear as {seat}")
        return data
    if last_err is not None:
        raise _linear_board_failure(last_err)
    raise LinearSourceError("linear: no configured Linear seat credentials")


def _linear_query(query: str, timeout_s: int = LINEAR_QUERY_TIMEOUT_S) -> dict:
    """One GraphQL read through the board stack.  Fail-closed:  any transport, exit-code or
    GraphQL error raises LinearSourceError so a broken read can never look like an empty board."""
    try:
        data = _linear_run(query, timeout_s)
    except LinearSourceError:
        raise
    except linear_board.BoardCliFailure as err:
        raise _linear_board_failure(err) from None
    except (OSError, ImportError) as e:
        raise LinearSourceError(f"linear: simple-board api query failed to run: {e}") from None
    if isinstance(data, dict) and data.get("errors"):
        raise LinearSourceError(f"linear: GraphQL errors: {str(data['errors'])[:300]}")
    if not isinstance(data, dict):
        raise LinearSourceError("linear: unexpected payload shape from simple-board")
    return data


def _linear_light_scan(deadline: float | None = None, updated_since: str | None = None) -> dict:
    """Every issue's id -> {identifier, updatedAt}, one 250-wide page at a time, oldest update
    first.  ``updated_since`` is a strict UTC timestamp:  the scan then asks only for issues
    updated at or after that instant.  Fail closed:  a missing connection is a broken read.
    A zero-issue scan is a broken read on a full sweep, and a quiet incremental window when
    ``updated_since`` is set."""
    deadline = deadline if deadline is not None else _linear_deadline()
    filt = _linear_updated_since_clause(updated_since)
    out: dict = {}
    after = None
    while True:
        clause = f', after: "{after}"' if after else ""
        data = _linear_query(
            "query { issues(first: %d, includeArchived: true%s, orderBy: updatedAt%s) { %s } }"
            % (LINEAR_PAGE, filt, clause, _LINEAR_LIGHT_FIELDS),
            timeout_s=_linear_remaining(deadline),
        )
        conn = data.get("issues")
        if not isinstance(conn, dict):
            raise LinearSourceError("linear: the issue scan returned no issues connection")
        for node in conn.get("nodes") or []:
            if not isinstance(node, dict):
                raise LinearSourceError("linear: scan issue node is not an object")
            node_id = node.get("id")
            if node_id is None:
                continue
            if not isinstance(node_id, str) or not node_id.strip():
                raise LinearSourceError("linear: scan issue id must be a non-empty string")
            out[node_id] = {
                "identifier": node.get("identifier") or "",
                "updatedAt": node.get("updatedAt") or "",
            }
        page = conn.get("pageInfo") or {}
        if not page.get("hasNextPage"):
            if not out and updated_since is None:
                raise LinearSourceError(
                    "linear: the issue scan returned zero issues;  refusing to treat a broken "
                    "read as an empty board"
                )
            return out
        after = page.get("endCursor")
        if not after:
            raise LinearSourceError("linear: pageInfo said hasNextPage but gave no endCursor")


def load_linear_covered_ids(
    map_path: pathlib.Path | str | None = None,
    db_path: pathlib.Path | str | None = None,
) -> set:
    """Linear UUIDs whose content the frozen board corpus already covers:  TSV rows whose
    board_id exists in the frozen findings.db.  A Linear issue the migration merged several
    rows into is covered only when EVERY mapped row is covered.  Raises when either file is
    unreadable - fail closed, because an empty registry would re-ingest the whole workspace
    and an unreadable one cannot be told from an empty one."""
    map_path = pathlib.Path(BOARD_MAP if map_path is None else map_path)
    db_path = pathlib.Path(BOARD_DB if db_path is None else db_path)
    # Fail closed:  without the coverage sources the selection cannot tell covered from new and
    # would re-ingest the entire workspace;  a missing file is a host misconfiguration, so the
    # source errors (and the run reports it) instead of silently proceeding.
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            covered_board_ids = {r[0] for r in con.execute("SELECT id FROM findings")}
        finally:
            con.close()
    except (OSError, sqlite3.Error) as e:
        raise LinearSourceError(
            f"linear: cannot read the frozen coverage database {db_path}: {e}"
        ) from None
    by_linear: dict[str, list[str]] = {}
    try:
        with map_path.open(encoding="utf-8") as fh:
            next(fh, None)  # header
            for line in fh:
                cols = line.rstrip("\n").split("\t")
                if len(cols) >= 6 and cols[5].strip():
                    by_linear.setdefault(cols[5].strip(), []).append(cols[0].strip())
    except OSError as e:
        raise LinearSourceError(
            f"linear: cannot read the migration coverage map {map_path}: {e}"
        ) from None
    return {
        linear_id
        for linear_id, board_ids in by_linear.items()
        if board_ids and all(b in covered_board_ids for b in board_ids)
    }


def _linear_is_overflow(err: LinearSourceError) -> bool:
    """The CLI refused the response for size, not for a real read failure:  only this error may
    degrade to a smaller read or a skip, everything else raises."""
    return getattr(err, "overflow", False)


def _linear_placeholder(issue_id: str) -> dict:
    """A skipped issue still needs a node so the missing-id check does not misfire on it."""
    try:
        data = _linear_query(
            "query { issues(first: 1, includeArchived: true, filter: { id: { in: [%s] } }) { nodes { id identifier } } }"
            % json.dumps(issue_id)
        )
        nodes = (data.get("issues") or {}).get("nodes") or []
        identifier = nodes[0].get("identifier") if nodes else None
    except LinearSourceError:
        identifier = None
    return {"id": issue_id, "identifier": identifier or issue_id, "_linear_truncated": True}


_LINEAR_FULL_REQUIRED = (
    "id",
    "identifier",
    "title",
    "url",
    "description",
    "priority",
    "createdAt",
    "updatedAt",
    "state",
    "team",
    "labels",
    "attachments",
    "comments",
)


def _linear_validate_full(node) -> None:
    """Shape-check one full issue node before anything consumes it:  a malformed node fails
    closed instead of silently truncating or dying mid-render."""
    if not isinstance(node, dict):
        raise LinearSourceError("linear: full issue node is not an object")
    missing = [k for k in _LINEAR_FULL_REQUIRED if k not in node]
    if missing:
        raise LinearSourceError(f"linear: full issue node is missing fields: {missing}")
    if not isinstance(node["id"], str) or not node["id"].strip():
        raise LinearSourceError("linear: full issue id must be a non-empty string")
    if not isinstance(node["identifier"], str) or not node["identifier"].strip():
        raise LinearSourceError("linear: full issue identifier must be a non-empty string")
    for key in ("title", "url", "description", "createdAt", "updatedAt"):
        if node[key] is not None and not isinstance(node[key], str):
            raise LinearSourceError(f"linear: full issue {key} must be a string or null")
    if node["priority"] is not None and (
        not isinstance(node["priority"], int) or isinstance(node["priority"], bool)
    ):
        raise LinearSourceError("linear: full issue priority must be an integer or null")
    for key in ("state", "team"):
        if node[key] is not None and not isinstance(node[key], dict):
            raise LinearSourceError(f"linear: full issue {key} must be an object or null")
    for key in ("labels", "attachments", "comments"):
        if not isinstance(node[key], dict) or not isinstance(node[key].get("nodes"), list):
            raise LinearSourceError(f"linear: full issue {key} connection shape is invalid")
    for key, fields in (
        ("labels", ("name",)),
        ("attachments", ("url",)),
        ("comments", ("body", "createdAt", "user", "externalUser")),
    ):
        connection = node[key]
        if not isinstance(connection.get("pageInfo"), dict):
            raise LinearSourceError(f"linear: full issue {key} pageInfo shape is invalid")
        for item in connection["nodes"]:
            if not isinstance(item, dict) or any(field not in item for field in fields):
                raise LinearSourceError(f"linear: full issue {key} node shape is invalid")


def _linear_fetch_chunk(chunk: list, deadline: float | None = None) -> list:
    """Fetch a chunk, reducing issue and connection widths on overflow.

    Single-field overflow is reported by UUID and identifier, never ingested partial.
    Other read failures fail closed.
    """
    id_list = ", ".join(json.dumps(i) for i in chunk)
    after = None
    nodes: list = []
    try:
        while True:
            clause = f', after: "{after}"' if after else ""
            data = _linear_query(
                "query { issues(first: %d, includeArchived: true, filter: { id: { in: [%s] } }%s) { %s } }"
                % (LINEAR_FULL_PAGE, id_list, clause, _LINEAR_FULL_FIELDS),
                timeout_s=_linear_remaining(deadline),
            )
            conn = data.get("issues")
            if not isinstance(conn, dict):
                raise LinearSourceError("linear: full fetch returned no issues connection")
            batch = conn.get("nodes") or []
            for node in batch:
                _linear_validate_full(node)
            nodes.extend(batch)
            page = conn.get("pageInfo") or {}
            if not page.get("hasNextPage"):
                break
            after = page.get("endCursor")
            if not after:
                raise LinearSourceError("linear: full fetch lost its cursor mid-chunk")
    except LinearSourceError as e:
        if not _linear_is_overflow(e):
            raise
        if len(chunk) > 1:
            mid = len(chunk) // 2
            return _linear_fetch_chunk(chunk[:mid], deadline) + _linear_fetch_chunk(
                chunk[mid:], deadline
            )
        # Retry one issue with a single comment rather than treating a large
        # combined body/thread as an indivisible response. Never truncate a field.
        minimal = (
            _LINEAR_FULL_FIELDS.replace(
                f"comments(first: {LINEAR_COMMENT_PAGE}", "comments(first: 1"
            )
            .replace("labels(first: 100", "labels(first: 1")
            .replace("attachments(first: 100", "attachments(first: 1")
        )
        try:
            data = _linear_query(
                "query { issues(first: 1, includeArchived: true, filter: { id: { in: [%s] } }) { %s } }"
                % (id_list, minimal),
                timeout_s=_linear_remaining(deadline),
            )
        except LinearSourceError as single:
            if not _linear_is_overflow(single):
                raise
            placeholder = _linear_placeholder(chunk[0])
            placeholder["_linear_skip_reason"] = (
                "single issue with one comment exceeds CLI size cap"
            )
            warn(
                f"linear: {placeholder['identifier']} ({chunk[0]}) exceeds the CLI size cap even with one comment"
            )
            return [placeholder]
        nodes = (data.get("issues") or {}).get("nodes") or []
        for node in nodes:
            _linear_validate_full(node)
    if not nodes:
        raise LinearSourceError("linear: a full fetch returned no nodes for a non-empty id chunk")
    for node in nodes:
        _linear_complete_comments(node, deadline)
        for connection, fields in (("labels", "name"), ("attachments", "url")):
            _linear_complete_connection(node, connection, fields, deadline)
    return nodes


def _linear_fetch_full(ids: list, deadline: float | None = None) -> list:
    """Full nodes (bodies, labels, attachments, comments) for the selected ids, LINEAR_FULL_PAGE
    per call, halving on CLI size overflow.  Each chunk gets its own absolute deadline:  the
    bound exists so a stuck CLI read dies, and a backlog of thousands of issues - hours of
    perfectly healthy reads - must not trip a deadline minted for the whole selection (the
    full-repair run failed exactly that way, timing out a page with 6s of budget left)."""
    nodes: list = []
    for start in range(0, len(ids), LINEAR_FULL_PAGE):
        chunk_deadline = deadline if deadline is not None else _linear_deadline()
        nodes.extend(_linear_fetch_chunk(ids[start : start + LINEAR_FULL_PAGE], chunk_deadline))
    found = {n.get("id") for n in nodes}
    missing = [i for i in ids if i not in found]
    if missing:
        raise LinearSourceError(
            f"linear: {len(missing)} selected id(s) came back without nodes (archived between "
            f"scan and fetch?): {missing[:3]}"
        )
    return nodes


def _linear_complete_connection(
    node: dict, key: str, fields: str, deadline: float | None = None
) -> None:
    """Read every connection page, reducing page width on the CLI response cap.

    Cursor progress and the shared deadline bound a stalled read. A single oversized
    field is explicitly incomplete, never silently shortened or presented as complete.
    """
    connection = node.get(key) or {}
    page = connection.get("pageInfo") or {}
    cursors: set[str] = set()
    width = LINEAR_COMMENT_PAGE
    while page.get("hasNextPage"):
        after = page.get("endCursor")
        if not isinstance(after, str) or not after or after in cursors:
            raise LinearSourceError(
                f"linear: {key} paging for {node.get('identifier')} lost cursor progress"
            )
        order = ", orderBy: createdAt" if key == "comments" else ""
        while True:
            try:
                data = _linear_query(
                    "query { issue(id: %s) { %s(first: %d, after: %s%s) { nodes { %s } "
                    "pageInfo { hasNextPage endCursor } } } }"
                    % (json.dumps(node["id"]), key, width, json.dumps(after), order, fields),
                    timeout_s=_linear_remaining(deadline),
                )
                break
            except LinearSourceError as error:
                if not _linear_is_overflow(error):
                    raise
                if width == 1:
                    node["_linear_truncated"] = True
                    node["_linear_skip_reason"] = f"{key} single-node page exceeds CLI size cap"
                    return
                width = max(1, width // 2)
        issue = data.get("issue")
        conn = issue.get(key) if isinstance(issue, dict) else None
        if (
            not isinstance(conn, dict)
            or not isinstance(conn.get("nodes"), list)
            or not isinstance(conn.get("pageInfo"), dict)
        ):
            raise LinearSourceError(
                f"linear: {key} paging for {node.get('identifier')} returned malformed connection"
            )
        batch = conn["nodes"]
        required = {
            "comments": ("body", "createdAt", "user", "externalUser"),
            "labels": ("name",),
            "attachments": ("url",),
        }[key]
        if any(
            not isinstance(item, dict) or any(field not in item for field in required)
            for item in batch
        ):
            raise LinearSourceError(f"linear: {key} paging returned malformed nodes")
        cursors.add(after)
        connection.setdefault("nodes", []).extend(batch)
        page = conn["pageInfo"]
    connection["pageInfo"] = page


def _linear_complete_comments(node: dict, deadline: float | None = None) -> None:
    _linear_complete_connection(
        node,
        "comments",
        "body createdAt user { displayName } externalUser { displayName }",
        deadline,
    )


def _linear_severity(node: dict, label_names: list) -> str:
    for name in label_names:
        if name.startswith("Severity/"):
            return name.split("/", 1)[1]
    return _LINEAR_PRIORITY_SEVERITY.get(node.get("priority") or 0, "")


def _linear_seat(label_names: list) -> str:
    for prefix in ("seat:", "claimed:"):
        for name in label_names:
            if name.startswith(prefix):
                return seat_tag(name[len(prefix) :])
    return "FLEET"


def _linear_kind(label_names: list) -> str:
    for name in label_names:
        if name.startswith("Kind/"):
            return name.split("/", 1)[1]
    return ""


def _linear_markdown(node: dict, label_names: list) -> str:
    def clean(v) -> str:
        return (
            _EFFORT_KEY.sub("", v).strip() if isinstance(v, str) else ("" if v is None else str(v))
        )

    parts = [f"# {clean(node.get('title')) or 'Untitled issue'}", ""]
    meta = [f"State: {clean((node.get('state') or {}).get('name')) or 'unknown'}"]
    severity = _linear_severity(node, label_names)
    if severity:
        meta.append(f"Severity: {severity}")
    team = clean((node.get("team") or {}).get("key"))
    if team:
        meta.append(f"Team: {team}")
    kind = _linear_kind(label_names)
    if kind:
        meta.append(f"Kind: {kind}")
    seats = [n for n in label_names if n.startswith(("seat:", "claimed:"))]
    if seats:
        meta.append("Seats: " + ", ".join(sorted(seats)))
    parts.append("- " + " \u00b7 ".join(meta))
    parts.append(f"- Linear: {clean(node.get('identifier'))}  {clean(node.get('url'))}")
    description = clean(node.get("description"))
    if description:
        parts += ["", "## Description", "", description]
    attachments = [
        clean(a.get("url"))
        for a in (node.get("attachments") or {}).get("nodes") or []
        if clean(a.get("url"))
    ]
    if attachments:
        parts += ["", "## Attachments"] + [f"- {u}" for u in attachments]
    comments = (node.get("comments") or {}).get("nodes") or []
    if comments:
        ordered = sorted(comments, key=lambda c: c.get("createdAt") or "")
        parts += ["", "## Comments"]
        for c in ordered:
            author = clean((c.get("user") or {}).get("displayName")) or clean(
                (c.get("externalUser") or {}).get("displayName")
            )
            parts += [
                "",
                f"### {author or '?'} \u2014 {clean(c.get('createdAt'))}",
                "",
                clean(c.get("body")),
            ]
    return "\n".join(parts).rstrip() + "\n"


def _linear_scan_entry(node) -> tuple:
    """(identifier, updatedAt) from a light-scan value.  Tolerates the bare-stamp shape the
    older test fixtures inject."""
    if isinstance(node, dict):
        return node.get("identifier") or "", node.get("updatedAt") or ""
    return "", str(node or "")


def _linear_state_path() -> pathlib.Path:
    raw = os.environ.get("FLEET_RAG_LINEAR_STATE")
    if raw:
        return pathlib.Path(raw)
    return pathlib.Path.home() / "apps" / "fleet-rag" / "state" / "ingest-state.json"


def _linear_load_state() -> dict:
    """The ingest state object, or {} when the file is missing or unreadable.

    An unreadable file is the safe direction:  the next read is a full sweep and no
    per-issue row is treated as fresh."""
    try:
        loaded = json.loads(_linear_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(loaded, dict):
        return {}
    return loaded


def _linear_ingested_versions() -> dict:
    """doc_id -> ingest state row for the linear rows of the ingest state file, so a routine
    run fetches only issues Linear changed since they were ingested.  Any read problem
    degrades to an empty map - the safe direction: it refetches, it never skips.
    Linear is never a deletion inventory: FULL refetches selected issues but can
    still omit truncated ones. The orchestrator skips Linear prune in nightly
    runs and refuses a separate Linear prune before any write."""
    out: dict = {}
    for doc_id, rec in _linear_load_state().items():
        if (
            isinstance(doc_id, str)
            and doc_id.startswith("linear/")
            and isinstance(rec, dict)
            and isinstance(rec.get("updated_at"), int)
            and not isinstance(rec.get("updated_at"), bool)
        ):
            out[doc_id] = rec
    return out


LINEAR_REFRESH_DAYS = 7  # FLEET_RAG_LINEAR_REFRESH_DAYS overrides
# updatedAt high-water mark lives in the ingest state under this key.  It is not a
# document:  it has no source and no chunk ids, so prune never treats it as a row.
LINEAR_CURSOR_KEY = "_linear_sync"
LINEAR_SWEEP_DAYS = 7  # FLEET_RAG_LINEAR_SWEEP_DAYS overrides
LINEAR_OVERLAP_HOURS = 2  # FLEET_RAG_LINEAR_OVERLAP_HOURS overrides
# Only this form is interpolated into the GraphQL filter.
_LINEAR_CURSOR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


def _linear_bounded_int(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        warn(f"linear: {name}={raw!r} is not an integer; using {default}")
        return default
    if value < lo or value > hi:
        warn(f"linear: {name}={value} is outside {lo}..{hi}; using {default}")
        return default
    return value


def _linear_sweep_ms() -> int:
    days = _linear_bounded_int("FLEET_RAG_LINEAR_SWEEP_DAYS", LINEAR_SWEEP_DAYS, 1, 90)
    return days * 24 * 3600 * 1000


def _linear_overlap_ms() -> int:
    hours = _linear_bounded_int("FLEET_RAG_LINEAR_OVERLAP_HOURS", LINEAR_OVERLAP_HOURS, 1, 168)
    return hours * 3600 * 1000


def _linear_epoch_ms(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def _linear_iso(ms: int) -> str:
    """UTC timestamp in the only form the incremental filter will interpolate."""
    stamp = _dt.datetime.fromtimestamp(ms / 1000, _dt.timezone.utc)
    text = stamp.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"
    if not _LINEAR_CURSOR_RE.fullmatch(text):
        raise LinearSourceError("linear: could not format an updatedAt cursor")
    return text


def _linear_updated_since_clause(updated_since: str | None) -> str:
    if updated_since is None:
        return ""
    if not _LINEAR_CURSOR_RE.fullmatch(updated_since):
        raise LinearSourceError("linear: incremental updatedAt bound is not a timestamp")
    return f', filter: {{ updatedAt: {{ gte: "{updated_since}" }} }}'


def _linear_sync_status(state: dict) -> tuple[str, dict | None]:
    """``missing``, ``corrupt``, or ``ok`` for the updatedAt cursor record."""
    if LINEAR_CURSOR_KEY not in state:
        return "missing", None
    record = state.get(LINEAR_CURSOR_KEY)
    if not isinstance(record, dict):
        return "corrupt", None
    cursor = record.get("updated_at_cursor")
    if not isinstance(cursor, str) or not _LINEAR_CURSOR_RE.fullmatch(cursor):
        return "corrupt", None
    if parse_ts_ms(cursor) <= 0:
        return "corrupt", None
    return "ok", record


def linear_read_plan(now: int | None = None) -> dict:
    """Decide a full id sweep or an updatedAt window.

    A full sweep is the explicit full flag, a missing or corrupt cursor, a cursor
    older than the sweep interval, or a last successful full sweep older than that
    interval.  An incremental read asks for issues updated since the cursor minus
    the overlap.  The cursor itself advances only after the orchestrator commits a
    fully successful source run.
    """
    current = now_ms() if now is None else int(now)
    sweep_ms = _linear_sweep_ms()
    overlap_ms = _linear_overlap_ms()
    force_bodies = bool(os.environ.get("FLEET_RAG_LINEAR_FULL"))
    status, record = _linear_sync_status(_linear_load_state())
    cursor = record.get("updated_at_cursor") if record else None
    cursor_ms = parse_ts_ms(cursor) if isinstance(cursor, str) else 0
    last_full = _linear_epoch_ms(record.get("last_full_sweep_at_ms")) if record else None
    reason = "incremental"
    full_scan = False
    if force_bodies:
        full_scan = True
        reason = "flag"
    elif status == "missing":
        full_scan = True
        reason = "missing"
    elif status == "corrupt" or cursor_ms <= 0:
        full_scan = True
        reason = "corrupt"
    elif current - cursor_ms >= sweep_ms:
        full_scan = True
        reason = "cursor_stale"
    elif last_full is None or current - last_full >= sweep_ms:
        full_scan = True
        reason = "sweep_due"
    updated_since = None
    if not full_scan:
        updated_since = _linear_iso(max(0, cursor_ms - overlap_ms))
    return {
        "full_scan": full_scan,
        "force_bodies": force_bodies,
        "reason": reason,
        "updated_since": updated_since,
        "cursor": cursor if isinstance(cursor, str) and cursor_ms > 0 else None,
        "scan_started_ms": current,
        "cursor_candidate": _linear_iso(current),
    }


def _linear_mark_cursor(receipt: dict) -> None:
    """A finished read may advance the cursor only when nothing was left unread."""
    if receipt.get("limited"):
        receipt["cursor_advance"] = False
        return
    rows = receipt.get("issues") or {}
    receipt["cursor_advance"] = not any(
        isinstance(row, dict) and row.get("status") in ("skipped", "not_fetched")
        for row in rows.values()
    )


def iter_linear(
    limit: int | None = None,
    *,
    map_path: pathlib.Path | str | None = None,
    freeze: str | None = None,
    light_scan=None,
    fetch_full=None,
    covered_ids=None,
    receipt: dict | None = None,
) -> Iterator[Doc]:
    """All Linear issues, independent of the retired registry.

    Legacy map_path/freeze/covered_ids arguments remain accepted for callers, but cannot
    exclude issues. FULL forces every scanned issue to be fetched. A receipt describes
    source reads, not permission to delete or proof of a committed corpus replacement.
    The updatedAt cursor selects an incremental window; the orchestrator advances it
    only after this generator finishes cleanly.
    """
    reset_linear_seat_state()
    plan = linear_read_plan()

    def _production_scan() -> dict:
        since = None if plan["full_scan"] else plan["updated_since"]
        return _linear_light_scan(updated_since=since)

    light_scan = light_scan or _production_scan
    fetch_full = fetch_full or _linear_fetch_full
    scan = light_scan()
    selected = list(scan)
    if receipt is not None:
        receipt.update(
            {
                "schema": 1,
                "full": bool(plan["force_bodies"]),
                "full_scan": bool(plan["full_scan"]),
                "read_mode": "full" if plan["full_scan"] else "incremental",
                "full_reason": plan["reason"] if plan["full_scan"] else "",
                "updated_since": plan["updated_since"],
                "cursor_before": plan["cursor"],
                "cursor_candidate": plan["cursor_candidate"],
                "cursor_advance": False,
                "limited": limit is not None,
                "scan_count": len(scan),
                "source_complete": False,
                "issues": {},
            }
        )
        for uid, entry in scan.items():
            identifier, updated = _linear_scan_entry(entry)
            receipt["issues"][uid] = {
                "identifier": identifier,
                "scan_updated_at": updated,
                "status": "not_fetched",
            }
    if plan["full_scan"] and not scan:
        raise LinearSourceError(
            "linear: the issue scan returned zero issues;  refusing to treat a broken "
            "read as an empty board"
        )
    if not os.environ.get("FLEET_RAG_LINEAR_FULL"):
        ingested = _linear_ingested_versions()
        refresh_ms = (
            int(os.environ.get("FLEET_RAG_LINEAR_REFRESH_DAYS") or LINEAR_REFRESH_DAYS)
            * 24
            * 3600
            * 1000
        )
        now = now_ms()
        if ingested:
            kept = []
            for uid in selected:
                updated = _linear_scan_entry(scan[uid])[1]
                row = ingested.get(f"linear/{uid}")
                stamp = parse_ts_ms(updated) or 0
                if row is not None and int(row.get("updated_at") or 0) >= stamp:
                    # Comment EDITS may not advance the issue's updatedAt (adds provably do;
                    # edit semantics are unverified), so an unchanged stamp only skips the
                    # fetch inside a bounded window.  The window is grounded on the COMMITTED
                    # state row:  refreshed_at is written by ingest only when content is
                    # committed or hash-verified, so a fetched-but-uncommitted doc (failed
                    # upsert, dry run, crashed run) advances nothing and is always retried.
                    refreshed_at = int(row.get("refreshed_at") or 0)
                    if refreshed_at and now - refreshed_at < refresh_ms:
                        if receipt is not None:
                            receipt["issues"][uid]["status"] = "cached"
                        continue  # committed and verified inside the refresh window
                kept.append(uid)
            selected = kept
    selected.sort(key=lambda uid: _linear_scan_entry(scan[uid])[1], reverse=True)
    if limit:
        selected = selected[: int(limit)]
    if receipt is not None:
        receipt["selected_count"] = len(selected)
    if not selected:
        if receipt is not None:
            _linear_mark_cursor(receipt)
        return
    found = set()
    incomplete = []
    selected_ids = set(selected)

    # Production fetches one bounded issue chunk at a time. Do not retain the whole
    # replacement inventory's full descriptions/comments in RAM before the first commit.
    # Injected fetchers keep their established list contract for callers/tests.
    def batches():
        if fetch_full is _linear_fetch_full:
            for start in range(0, len(selected), LINEAR_FULL_PAGE):
                yield from fetch_full(selected[start : start + LINEAR_FULL_PAGE])
        else:
            yield from fetch_full(selected)

    for node in batches():
        uid = node.get("id")
        if uid not in selected_ids or uid in found:
            raise LinearSourceError(f"linear: unexpected or duplicate fetched id {uid}")
        found.add(uid)
        if receipt is not None:
            receipt["issues"][uid]["identifier"] = node.get("identifier") or uid
        if node.get("_linear_truncated"):
            incomplete.append(uid)
            if receipt is not None:
                receipt["issues"][uid].update(
                    status="skipped",
                    reason=node.get("_linear_skip_reason", "incomplete issue read"),
                )
            warn(
                f"linear: {node.get('identifier')} could not be read completely or exceeds the CLI "
                f"size cap;  skipped instead of ingesting a truncated copy (any earlier "
                f"complete version stays current)"
            )
            continue
        labels = [
            label.get("name") or "" for label in (node.get("labels") or {}).get("nodes") or []
        ]
        team_key = (node.get("team") or {}).get("key")
        created = parse_ts_ms(node.get("createdAt"))
        updated = parse_ts_ms(node.get("updatedAt"))
        done = ((node.get("state") or {}).get("type") or "").lower() == "completed"
        # doc_id keys on the issue's stable UUID:  moving a team changes the identifier (the
        # migration map's AFC-1 is CC-133 today), and a renamed identifier must update the same
        # corpus doc, not orphan one and mint a duplicate.
        markdown = _linear_markdown(node, labels)
        if receipt is not None:
            receipt["issues"][uid].update(
                status="fetched",
                updated_at=node.get("updatedAt"),
                content_sha256=hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
            )
        yield Doc(
            doc_id=f"linear/{node.get('id')}",
            title=(node.get("title") or "").strip() or f"Issue {node.get('identifier')}",
            text_markdown=markdown,
            source="linear",
            app=_linear_app(team_key, labels),
            category="lesson" if done else "finding",
            seat=_linear_seat(labels),
            url=node.get("url") or "",
            path="",
            created_at_ms=created or updated,
            updated_at_ms=updated or created,
            extra={
                "state": (node.get("state") or {}).get("name"),
                "severity": _linear_severity(node, labels),
                "source_kind": _linear_kind(labels) or None,
                "linear_id": node.get("id"),
            },
        )

    missing = set(selected) - found
    if missing:
        raise LinearSourceError(
            f"linear: selected ids missing from full fetch: {sorted(missing)[:3]}"
        )
    if receipt is not None:
        receipt["source_complete"] = (
            not receipt["limited"]
            and len(found) == len(scan)
            and all(row["status"] == "fetched" for row in receipt["issues"].values())
        )
        _linear_mark_cursor(receipt)

    if os.environ.get("FLEET_RAG_LINEAR_FULL") and incomplete and receipt is None:
        raise LinearSourceError(
            f"linear: FULL read skipped issues; replacement is incomplete: {incomplete}"
        )


# --------------------------------------------------------------------------- registry

GENERATORS: dict[str, Callable[..., Iterator[Doc]]] = {
    "linear": iter_linear,
    "doc": iter_docs,
    "skill": iter_skills,
    "memory": iter_memory,
    "apple-note": iter_apple_notes,
    "chat-log": iter_chat_logs,
}
