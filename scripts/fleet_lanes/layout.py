"""Lane layout core: where fleet checkouts may live, what they are called, and what they are.

Everything here is pure.  There is no subprocess and no network.  The only filesystem access is
`os.path.realpath` (symlink resolution), one `.git` existence probe for direct children of ~/Code,
and `external_links`, which lists the lanes root once.  All of it works from an explicit home path
carried by `Roots`, so tests can use a fake home.

Layout v2 (owner decision 2026-10-09).  Sanctioned places for checkouts:
  1. Integration trees at ~/Code/<Repo> (main only, human use).  Nothing else belongs inside them,
     and nothing else belongs at the top of ~/Code.
  2. Every agent copy of a repo, whoever made it, under ~/apps/lanes/<Repo>/ where <Repo> is the
     folder name of the human tree under ~/Code (the GitHub repo name when the repo has no tree):
       ~/apps/lanes/<Repo>/<seat>-<slug>      made by the lane tool
       ~/apps/lanes/<Repo>/<slug>-<hex>       made by Claude desktop (its worktree location is ~/apps/lanes)
       ~/apps/lanes/<Repo>/review-pr-<n>      read-only PR check (-<seat> is added when another seat has it)
       ~/apps/lanes/_codex/<slug>/<Repo>      Codex desktop, the one tool that nests the other way round
       ~/apps/lanes/_conductor/<Repo>/<city>  Conductor, which names its own workspaces with city names
     The FLEET_LAYOUT variable can still say `flat` (~/apps/<prefix>-<seat>-<slug>); that is a legacy
     opt-out and is no longer documented as a way to create lanes.
  3. Harness-managed worktree locations (~/.codex/worktrees, .cursor/worktrees and friends).
     Sanctioned but tracked.

Legacy shapes still classify, so the fleet can migrate without a flag day: the old prefix folders
(lanes/fleet, lanes/trading, ... and the case-only spellings such as lanes/botfleet), lanes/_managed/**,
lanes/_review/**, flat ~/apps/<prefix>-<seat>-<slug> lanes, and the repo-local ~/Code/<Repo>/.claude/worktrees
and .muse/worktrees.  `explain_layout` says which of these a path is (correct, legacy-migrate, legacy,
codex-managed, tool-managed, human, wrong, unsanctioned) and where a legacy lane belongs.  The
LocationClass VALUES are unchanged on purpose: HogHunter's vacuum and the doctor's JSON consumers
hard-code them.

External lanes (owner 2026-10-10).  The folders under ~/apps/lanes may be symlinks into an external disk
(~/apps/lanes/<Repo> -> /Volumes/External/Lanes/<Repo>).  The path agents use never changes, but git and
lsof report the resolved path, and a resolved path outside ~/apps/lanes would read as UNSANCTIONED.  So
`Roots.external_lanes_roots` (FLEET_LANES_EXTERNAL_ROOT, default /Volumes/External/Lanes) names the places
that are lanes storage, and `resolve_path` reports a path under one at its ~/apps/lanes spelling.  Every
classification, key and name check goes through `resolve_path`, so a lane reads the same on either spelling.

Forbidden for any checkout: /tmp, /private/tmp, /var/tmp, /private/var/tmp, the per-user macOS
temp dir (/private/var/folders/*/*/T) and the TMPDIR directory.  macOS /tmp is a symlink to
/private/tmp, so every comparison is made on resolved real paths.

Two platform facts shape the comparisons.  APFS is case-insensitive, so `Roots.case_insensitive`
(true on macOS by default) folds case before any prefix test.  And ~/Code/Socratic.Trade is a
symlink to ~/Code/Socratic-Trade, so `real_key` and `dedupe_paths` collapse aliases of one
directory into one key.

Tests: fleet_lanes/tests/test_layout.py.
"""

from __future__ import annotations

import fnmatch
import glob
import json
import os
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import replace as _dc_replace
from functools import lru_cache
from pathlib import Path

try:
    from enum import StrEnum
except ImportError:  # Python 3.9 and 3.10, including macOS /usr/bin/python3
    # The temp-dir guard hook imports this module under whatever `python3` its PATH finds, and the
    # hook treats any exception as an allow.  A missing StrEnum would switch the guard off without
    # a sound, so layout.py carries the one behavior it needs: members are strs, and str(), format()
    # and json all give the plain value.
    from enum import Enum

    class StrEnum(str, Enum):  # type: ignore[no-redef]
        def __str__(self) -> str:
            return str(self.value)

        __format__ = str.__format__


__all__ = [
    "APP_PREFIX_ALIASES",
    "CANONICAL_SEATS",
    "CODEX_DIR",
    "CONDUCTOR_DIR",
    "DEFAULT_EXTERNAL_LANES_ROOT",
    "DEFAULT_LAYOUT",
    "ENV_APPS_ROOT",
    "ENV_CODE_ROOT",
    "ENV_LANES_EXTERNAL_ROOT",
    "EXTRA_APPS",
    "LAYOUT_FLAT",
    "LAYOUT_NESTED",
    "LEGACY_MANAGED_DIR",
    "LEGACY_REVIEW_DIR",
    "REVIEW_PREFIX",
    "ROLE_TOKENS",
    "SEAT_ALIASES",
    "STATUS_LABELS",
    "App",
    "BranchVerdict",
    "ExternalLink",
    "HarnessLocation",
    "LaneNameResult",
    "LayoutError",
    "LayoutResult",
    "LayoutStatus",
    "LocationClass",
    "NameVerdict",
    "Registry",
    "Roots",
    "Seat",
    "branch_name",
    "canonical_seat_set",
    "check_branch_name",
    "check_lane_name",
    "classify_location",
    "dedupe_paths",
    "default_registry_path",
    "display_path",
    "expected_lane_path",
    "explain_lane_name",
    "explain_layout",
    "external_links",
    "is_alias_only",
    "is_desktop_dir_name",
    "is_external_path",
    "is_forbidden_tmp",
    "is_known_seat",
    "is_review_dir_name",
    "is_valid_repo_dir",
    "is_valid_slug",
    "lane_dir_name",
    "lane_root",
    "load_registry",
    "logical_fold",
    "make_guard_roots",
    "make_roots",
    "make_tmp_roots",
    "nested_dir_name",
    "normalize_seat",
    "parse_registry",
    "real_key",
    "resolve_path",
    "review_dir_name",
    "review_lane_path",
    "seat_alias_map",
    "seat_from_branch",
    "to_logical",
    "upgrade_with_branch",
    "validate_repo_dir",
    "validate_slug",
]

DEFAULT_OWNER = "Simple-With-Us"

LAYOUT_NESTED = "nested"
LAYOUT_FLAT = "flat"
DEFAULT_LAYOUT = LAYOUT_NESTED

ENV_LAYOUT = "FLEET_LAYOUT"
ENV_LANES_ROOT = "FLEET_LANES_ROOT"
# Where the integration trees and the apps folder live when they are not under the home directory.
# The server keeps both on a volume the host names and the root account has no ~/Code or ~/apps
# alias, so the roots come from the environment there (owner 2026-10-25).  Unset means the
# default under the home directory.
ENV_CODE_ROOT = "FLEET_CODE_ROOT"
ENV_APPS_ROOT = "FLEET_APPS_ROOT"
ENV_APPS_JSON = "FLEET_APPS_JSON"
# Where lanes may physically live when ~/apps/lanes/<Repo> is a symlink onto an external disk (owner 2026-10-10).
# Unset means the default below; set but empty turns the feature off; anything else must be an absolute path.
ENV_LANES_EXTERNAL_ROOT = "FLEET_LANES_EXTERNAL_ROOT"
DEFAULT_EXTERNAL_LANES_ROOT = "/Volumes/External/Lanes"

# Layout v2: Codex desktop nests <root>/<slug>/<Repo>, so its worktree root is lanes/_codex.  The old
# `_managed` and `_review` folders are the pre-v2 homes of harness worktrees and PR checks.  They are
# still recognised (MANAGED and REVIEW) so the fleet can migrate, and layout status calls them legacy.
CODEX_DIR = "_codex"
# Conductor (conductor.build) files a workspace at <location>/<Repo>/<city> with a city name it picks itself, so it can
# never be <seat>-<slug> or <slug>-<hex>.  Like _codex it gets a reserved root of its own, and everything below it is
# harness-managed.  The app's default location (~/conductor/workspaces) is a sanctioned harness location too.
CONDUCTOR_DIR = "_conductor"
LEGACY_MANAGED_DIR = "_managed"
LEGACY_REVIEW_DIR = "_review"
REVIEW_PREFIX = "review-pr-"

SLUG_MAX = 40
_KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

# Temp locations that must never hold a checkout.  The two globs are the per-user macOS temp dir
# (what TMPDIR normally points at); /var is a symlink to /private/var there.
_STATIC_TMP_ROOTS = ("/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp")
_TMP_GLOBS = ("/private/var/folders/*/*/T", "/var/folders/*/*/T")


class LayoutError(ValueError):
    """A name, slug or setting that the lane layout rules reject."""


class LocationClass(StrEnum):
    """Where a path sits relative to the sanctioned and forbidden roots."""

    INTEGRATION_TREE = "INTEGRATION_TREE"  # ~/Code/<registered App>
    LANE_NESTED = (
        "LANE_NESTED"  # lanes/<Repo>/<seat>-<slug> (and the legacy lanes/<prefix>/...)
    )
    LANE_FLAT_LEGACY = "LANE_FLAT_LEGACY"  # ~/apps/<dir> while the mode is nested
    LANE_FLAT = "LANE_FLAT"  # ~/apps/<dir> while the mode is flat
    REVIEW = "REVIEW"  # lanes/<Repo>/review-pr-<n> (and the legacy lanes/_review/...)
    MANAGED = (
        "MANAGED"  # lanes/<Repo>/<slug>-<hex>, lanes/_codex/**, harness-chosen layouts
    )
    FORBIDDEN_TMP = "FORBIDDEN_TMP"  # /tmp and friends
    FORBIDDEN_CODE_TOPLEVEL = "FORBIDDEN_CODE_TOPLEVEL"  # a checkout directly under ~/Code, not a registered tree
    UNSANCTIONED = "UNSANCTIONED"  # anywhere else: reported, not forbidden


class NameVerdict(StrEnum):
    """Result of a lane directory name check.  Compares equal to the plain strings."""

    CONFORMING = "CONFORMING"
    ALIAS_ONLY = "ALIAS-ONLY"
    NAME_DRIFT = "NAME-DRIFT"
    NON_LANE = "NON-LANE"


class BranchVerdict(StrEnum):
    """Result of a branch name check.

    The first three members are the contract.  DEFAULT_BRANCH (main or master) and DETACHED (no
    branch, or HEAD) are extra members so a caller can tell an integration tree on main from a
    lane on a stray name; a caller that only knows the three treats them as non-conforming.
    """

    CONFORMING = "CONFORMING"
    LEGACY_BRANCH = "LEGACY-BRANCH"
    NON_CONFORMING = "NON-CONFORMING"
    DEFAULT_BRANCH = "DEFAULT-BRANCH"
    DETACHED = "DETACHED"


# --------------------------------------------------------------------------- registry


def _derive_prefix(repo: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", repo.lower()).strip("-")


def _dot_to_dash(name: str) -> tuple[str, ...]:
    """`Congress.Trade` is also written `Congress-Trade` in lane names."""
    return tuple(sorted({name, name.replace(".", "-")}))


def _loose(name: str) -> str:
    """Lowercase with dots and dashes removed: Socratic.Trade, Socratic-Trade and socratictrade agree."""
    return re.sub(r"[.\-]", "", name.lower())


# Alternate spellings of an app that show up at the start of lane directory names.  Keyed by the
# lowercased repo name; the repo name, code dir and acronym are added automatically.
APP_PREFIX_ALIASES: dict[str, tuple[str, ...]] = {
    "ai-fleet-coordinator": ("ai-fleet-coordinator", "afl", "afc"),
    "socratic-trade": ("socratic-trade", "socratic.trade", "st"),
    "usage-monitor": ("usage-monitor", "um"),
    "congress.trade": ("congress.trade", "congress-trade", "ct"),
    "congress-trading-shared": ("congress-trading-shared", "cts"),
    "botfleet": ("botfleet", "bf"),
    "hoghunter": ("hoghunter", "hh"),
    "personal-site": ("personal-site", "ps"),
    "contactlogo": ("contactlogo", "cl"),
    "dealdex": ("dealdex", "dd"),
    "autorotate": ("autorotate", "ar"),
    "fleet-ops": ("fleet-ops", "ops"),
    "clutch": ("clutch", "ck", "harness"),
    "simple-with-us": ("simple-with-us", "simplewithus", "swu"),
}


@dataclass(frozen=True)
class App:
    """One fleet repo.

    `prefix` is the lane name prefix (worktreePrefix in fleet-apps.json).  `integration_dir_name`
    is the directory under ~/Code that holds the main-only tree, or "" when the app has none.
    `registered` is False for apps that have lanes on disk but no row in fleet-apps.json.
    `owner_repo` is "" when the GitHub repo could not be confirmed.
    """

    name: str
    owner_repo: str
    prefix: str
    integration_dir_name: str
    registered: bool = True
    acronym: str = ""
    display_name: str = ""
    kind: str = ""

    def prefix_aliases(self) -> tuple[str, ...]:
        """Other spellings that appear at the front of lane names, longest first, prefix excluded."""
        found: set[str] = set()
        for raw in (self.name, self.integration_dir_name, self.acronym):
            if raw:
                found.update(_dot_to_dash(raw.lower()))
        found.update(APP_PREFIX_ALIASES.get(self.name.lower(), ()))
        found.discard(self.prefix.lower())
        found.discard("")
        return tuple(sorted(found, key=lambda s: (-len(s), s)))

    def integration_names(self) -> tuple[str, ...]:
        """Directory names under ~/Code that count as this app's integration tree.  Classification
        compares them ignoring dots and dashes, so ~/Code/Socratic.Trade counts as Socratic-Trade."""
        return (self.integration_dir_name,) if self.integration_dir_name else ()

    @property
    def lane_dir(self) -> str:
        """The folder under the lanes root that holds every agent copy of this repo (layout v2).

        It is the repo's folder name under ~/Code exactly as spelled there (the registry codeDir),
        else the GitHub repo name (an app whose clone lives elsewhere), else the app name.  It is
        not the lowercase `prefix`, which stays only for legacy flat lanes, legacy prefix folders,
        `lane new` queries and telemetry tags.
        """
        if self.integration_dir_name:
            return self.integration_dir_name
        tail = self.owner_repo.rsplit("/", 1)[-1].strip() if self.owner_repo else ""
        return tail or self.name


@dataclass(frozen=True)
class Seat:
    """One coding seat.  `name` is the registry tag (AG), `suffix` the lane token (antigravity)."""

    name: str
    suffix: str
    branch_prefixes: tuple[str, ...] = ()
    retired: bool = False
    notes_name: str = ""
    # Registry `aliasPattern`: a case-insensitive ASCII regex, matched against a trimmed AGENT_SEAT, for every
    # spelling that means this seat (GROK-BUILD and named seat aliases).
    # An older registry has none, and then only the exact tag matches.
    alias_pattern: str = ""

    def primary_branch_prefix(self) -> str:
        """First slash-terminated branch prefix, without the slash ("" when there is none)."""
        for bp in self.branch_prefixes:
            if bp.endswith("/") and bp.count("/") == 1:
                return bp[:-1]
        return ""


# Apps with lanes on disk but no fleet-apps.json row.  CodeCaps, FleetLink and fleetlink-legacy have a
# row now;  their entries here stay only as the fallback for an installed copy of the registry that
# predates the rows, and a registry row wins.  owner_repo and prefix come from the git remotes and lane names seen in the 2026-10-07 sweep.
# mmx-acp had no remote (owner_repo ""), and Kodus-Config, upptime-status and mmx-acp have no ~/Code
# tree (their clone lives in ~/apps), so their integration_dir_name is "".  Simple-With-Us appears on
# disk as simple-with-us-*, simplewithus-* and Simple-With-Us-*; the hyphenated lowercase form is the
# prefix.
EXTRA_APPS: tuple[App, ...] = (
    App(
        "CodeCaps",
        f"{DEFAULT_OWNER}/codecaps",
        "codecaps",
        "CodeCaps",
        registered=False,
    ),
    App(
        "FleetLink",
        f"{DEFAULT_OWNER}/FleetLink",
        "fleetlink",
        "FleetLink",
        registered=False,
    ),
    App(
        "Simple-With-Us",
        f"{DEFAULT_OWNER}/Simple-With-Us",
        "simple-with-us",
        "Simple-With-Us",
        registered=False,
    ),
    App(
        "Kodus-Config",
        f"{DEFAULT_OWNER}/Kodus-Config",
        "kodus-config",
        "",
        registered=False,
    ),
    App(
        "upptime-status",
        f"{DEFAULT_OWNER}/upptime-status",
        "upptime-status",
        "",
        registered=False,
    ),
    App("mmx-acp", "", "mmx-acp", "", registered=False),
    App(
        "homebrew-tap",
        f"{DEFAULT_OWNER}/homebrew-tap",
        "homebrew-tap",
        "homebrew-tap",
        registered=False,
    ),
    # A private full clone that lives in the lanes tree (lanes/fleetlink-legacy/claude-legacy-hotfix) but is a
    # different repo from FleetLink.  It had no ~/Code tree until its registry row landed (AFC-252), so this
    # fallback keeps its folder as the GitHub repo name and, with no tree, it gets no `lane new`.
    App(
        "fleetlink-legacy",
        f"{DEFAULT_OWNER}/fleetlink-legacy",
        "fleetlink-legacy",
        "",
        registered=False,
    ),
)


@dataclass(frozen=True)
class RoleLane:
    """A lane-eligible role from a seatApps.patterns `lane` block (AFC-620):  the role tag, its lane
    folder and its branch prefix.  Parsed tolerantly here (a malformed block is skipped);
    scripts/simple_tools/identity.py and check-fleet-registry.py own the strict validation."""

    tag: str  # BF-FIXER
    role: str  # FIXER
    folder: str  # bf-fixer
    branch_prefix: str  # bf-fixer/


@dataclass(frozen=True)
class Registry:
    """The parsed fleet-apps.json plus the EXTRA_APPS rows."""

    owner: str
    apps: tuple[App, ...]
    seats: tuple[Seat, ...]
    code_root: str = ""
    apps_root: str = ""
    source: str = ""
    role_lanes: tuple[RoleLane, ...] = ()

    def role_lane_by_folder(self, folder: str) -> RoleLane | None:
        want = folder.strip().lower()
        for rl in self.role_lanes:
            if rl.folder == want:
                return rl
        return None

    @property
    def registered_apps(self) -> tuple[App, ...]:
        return tuple(a for a in self.apps if a.registered)

    def prefixes(self) -> tuple[str, ...]:
        return tuple(a.prefix for a in self.apps)

    def app_by_prefix(self, prefix: str) -> App | None:
        want = prefix.strip().lower()
        for app in self.apps:
            if app.prefix.lower() == want:
                return app
        return None

    def app_by_lane_dir(
        self, name: str, *, case_insensitive: bool = False
    ) -> App | None:
        """The app whose lane folder (`App.lane_dir`) is `name`.  An exact match always wins; with
        `case_insensitive` (a case-insensitive volume) a different spelling of the same name also
        matches, so lanes/botfleet finds BotFleet there.  Dots and dashes are never folded:
        Congress.Trade and Congress-Trade are different folders."""
        want = name.strip()
        if not want:
            return None
        for app in self.apps:
            if app.lane_dir == want:
                return app
        if case_insensitive:
            low = want.casefold()
            for app in self.apps:
                if app.lane_dir.casefold() == low:
                    return app
        return None

    def app_by_name(self, name: str) -> App | None:
        """Look up by repo name or integration dir, ignoring case, dots and dashes."""
        want = _loose(name.strip())
        for app in self.apps:
            if want in {
                _loose(app.name),
                *(_loose(n) for n in app.integration_names()),
            }:
                return app
        return None

    def seat_by_name(self, tag: str) -> Seat | None:
        """The seat a value in AGENT_SEAT names: a live seat whose `aliasPattern` matches the trimmed value
        (so GROK-BUILD, Grok (Build) and grok_build all name GROK), else the seat whose tag equals it in any
        case.  Only live seats take an alias, so the retired GROK-BUILD row never answers for its own name.
        Folder and branch classification do not come through here and are unchanged."""
        want = tag.strip()
        for seat in self.seats:
            if not seat.retired and seat_alias_matches(seat.alias_pattern, want):
                return seat
        want = want.lower()
        for seat in self.seats:
            if seat.name.lower() == want:
                return seat
        return None

    def seats_by_suffix(self, suffix: str) -> tuple[Seat, ...]:
        want = suffix.strip().lower()
        return tuple(s for s in self.seats if s.suffix.lower() == want)

    def seat_by_suffix(self, suffix: str) -> Seat | None:
        """Several tags can share a suffix (CURSOR and GROK-BOT both use `cursor`).

        The winner is deterministic: the first live seat in registry order, else the first
        retired one.  So `cursor` is always the CURSOR seat.
        """
        matches = self.seats_by_suffix(suffix)
        for seat in matches:
            if not seat.retired:
                return seat
        return matches[0] if matches else None

    def integration_names(self) -> tuple[str, ...]:
        out: list[str] = []
        for app in self.apps:
            for n in app.integration_names():
                if n not in out:
                    out.append(n)
        return tuple(out)


def _as_str(value: object, default: str = "") -> str:
    return value.strip() if isinstance(value, str) else default


@lru_cache(maxsize=64)
def _compiled_alias(pattern: str) -> re.Pattern[str] | None:
    """The registry's aliasPattern, compiled case-insensitive and ASCII-only.  A pattern that does not
    compile is skipped, so one bad row never stops the lane tool from loading."""
    if not pattern:
        return None
    try:
        return re.compile(pattern, re.IGNORECASE | re.ASCII)
    except re.error:
        return None


def seat_alias_matches(pattern: str, value: str) -> bool:
    """True when `value`, trimmed, is a spelling the aliasPattern accepts.  An empty value never matches."""
    rx = _compiled_alias(pattern)
    text = value.strip()
    return bool(rx is not None and text and rx.fullmatch(text))


def parse_registry(
    data: Mapping[str, object], *, include_extras: bool = True, source: str = ""
) -> Registry:
    """Build a Registry from already-loaded JSON.  Tolerates missing and extra fields."""
    owner = _as_str(data.get("owner")) or DEFAULT_OWNER
    apps: list[App] = []
    raw_apps = data.get("apps")
    for item in raw_apps if isinstance(raw_apps, list) else []:
        if not isinstance(item, dict):
            continue
        repo = (
            _as_str(item.get("repo"))
            or _as_str(item.get("name"))
            or _as_str(item.get("codeDir"))
        )
        if not repo:
            continue
        apps.append(
            App(
                name=repo,
                owner_repo=_as_str(item.get("ownerRepo")) or f"{owner}/{repo}",
                prefix=_as_str(item.get("worktreePrefix")) or _derive_prefix(repo),
                integration_dir_name=_as_str(item.get("codeDir")) or repo,
                registered=True,
                acronym=_as_str(item.get("acronym")),
                display_name=_as_str(item.get("displayName")),
                kind=_as_str(item.get("kind")),
            )
        )
    if include_extras:
        have_names = {a.name.lower() for a in apps}
        have_prefixes = {a.prefix.lower() for a in apps}
        for extra in EXTRA_APPS:
            if (
                extra.name.lower() in have_names
                or extra.prefix.lower() in have_prefixes
            ):
                continue
            apps.append(extra)
    seats: list[Seat] = []
    raw_seats = data.get("seats")
    for item in raw_seats if isinstance(raw_seats, list) else []:
        if not isinstance(item, dict):
            continue
        tag = _as_str(item.get("tag"))
        if not tag:
            continue
        bps = item.get("branchPrefixes")
        seats.append(
            Seat(
                name=tag,
                suffix=(_as_str(item.get("worktreeSuffix")) or tag).lower(),
                branch_prefixes=tuple(b for b in bps if isinstance(b, str) and b)
                if isinstance(bps, list)
                else (),
                retired=bool(item.get("retired")),
                notes_name=_as_str(item.get("notesName")),
                alias_pattern=_as_str(item.get("aliasPattern")),
            )
        )
    roles = _parse_role_lanes(data)
    seats = _with_lane_folders(data, seats, roles)
    return Registry(
        owner=owner,
        apps=tuple(apps),
        seats=tuple(seats),
        code_root=_as_str(data.get("codeRoot")),
        apps_root=_as_str(data.get("appsRoot")),
        source=source,
        role_lanes=roles,
    )


def _with_lane_folders(
    data: Mapping[str, object], seats: list[Seat], roles: tuple[RoleLane, ...]
) -> list[Seat]:
    """Add lane placement for separately registered seats without changing their fleet identities.

    A historical shared-folder row may gain its own folder only if it has no branch prefixes.
    Never reassign an existing lane, retired lane name, or role reservation.
    """
    apps = data.get("seatApps")
    if not isinstance(apps, Mapping):
        return seats
    folders = apps.get("laneFolders")
    if folders is None:
        return seats
    if not isinstance(folders, Mapping):
        raise ValueError("seatApps.laneFolders must be an object")
    extra = apps.get("extraSeats")
    extra = extra if isinstance(extra, Mapping) else {}
    result = list(seats)
    reserved_folders = {seat.suffix.lower() for seat in seats} | {role.folder for role in roles}
    reserved_branches = {prefix.lower() for seat in seats for prefix in seat.branch_prefixes}
    reserved_branches.update(role.branch_prefix for role in roles)
    role_tags = {role.tag.upper() for role in roles}
    for tag, folder in folders.items():
        if not isinstance(tag, str) or not re.fullmatch(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*", tag):
            raise ValueError("seatApps.laneFolders requires an uppercase seat tag")
        current = next((seat for seat in seats if seat.name.upper() == tag), None)
        if tag in role_tags or (current is None and tag not in extra):
            raise ValueError(f"seatApps.laneFolders: {tag} is not a separately registered seat")
        if current is not None and (
            current.retired or current.branch_prefixes
            or sum(seat.suffix == current.suffix for seat in seats) < 2
        ):
            raise ValueError(f"seatApps.laneFolders: cannot reassign an existing lane for {tag}")
        if not isinstance(folder, str) or not is_valid_slug(folder):
            raise ValueError(f"seatApps.laneFolders: invalid folder for {tag}")
        prefix = folder + "/"
        if folder in reserved_folders or prefix in reserved_branches:
            raise ValueError(f"seatApps.laneFolders: folder or branch already reserved for {tag}")
        placement = Seat(name=tag, suffix=folder, branch_prefixes=(prefix,),
                         notes_name=current.notes_name if current is not None else "")
        if current is None:
            result.append(placement)
        else:
            result[result.index(current)] = placement
        reserved_folders.add(folder)
        reserved_branches.add(prefix)
    return result


def _parse_role_lanes(data: Mapping[str, object]) -> tuple[RoleLane, ...]:
    """The seatApps.patterns `lane` blocks, read tolerantly:  anything malformed is skipped, so an
    older or partial registry still parses (identity.parse_seat_registry is the strict reader)."""
    apps = data.get("seatApps")
    if not isinstance(apps, Mapping):
        return ()
    patterns = apps.get("patterns")
    if not isinstance(patterns, list):
        return ()
    out: list[RoleLane] = []
    for item in patterns:
        if not isinstance(item, Mapping):
            continue
        match, lane = item.get("match"), item.get("lane")
        # Same supported form as identity._pattern_lane: a bare family prefix, star last.  A
        # suffixed pattern (X-*-BOT) is not lane-enabled in either parser, so the two cannot
        # diverge on a future scheme.
        if (
            not isinstance(match, str)
            or match.count("*") != 1
            or not match.endswith("*")
            or not isinstance(lane, Mapping)
        ):
            continue
        roles, folder_t, branch_t = (
            lane.get("roles"),
            lane.get("folderTemplate"),
            lane.get("branchTemplate"),
        )
        if (
            not isinstance(roles, list)
            or not isinstance(folder_t, str)
            or not isinstance(branch_t, str)
        ):
            continue
        if (
            folder_t.count("<role>") != 1
            or branch_t.count("<role>") != 1
            or not branch_t.replace("<role>", "x").endswith("/")
        ):
            continue
        pre = match.split("*")[0]
        for role in roles:
            if not isinstance(role, str) or not role:
                continue
            low = role.lower()
            out.append(
                RoleLane(
                    tag=pre + role,
                    role=role,
                    folder=folder_t.replace("<role>", low),
                    branch_prefix=branch_t.replace("<role>", low),
                )
            )
    return tuple(out)


def default_registry_path(env: Mapping[str, str] | None = None) -> Path:
    """FLEET_APPS_JSON when set, else fleet-apps.json at the repo root (two levels above scripts/), else the one beside the
    package, which is where the installed copy in <apps>/lane-tools keeps it:  a process with no variable set, such as the git
    shim or the placement watcher, still reads the real registry there."""
    env = os.environ if env is None else env
    override = (env.get(ENV_APPS_JSON) or "").strip()
    if override:
        return Path(override)
    here = Path(__file__).resolve()
    at_root = here.parents[2] / "fleet-apps.json"
    beside = here.parents[1] / "fleet-apps.json"
    return beside if beside.is_file() and not at_root.is_file() else at_root


def load_registry(
    path: str | os.PathLike[str] | None = None,
    *,
    include_extras: bool = True,
    env: Mapping[str, str] | None = None,
) -> Registry:
    """Read fleet-apps.json.  Raises OSError or ValueError when the file is missing or not JSON."""
    target = Path(path) if path is not None else default_registry_path(env)
    with open(target, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"{target}: expected a JSON object at the top level")
    return parse_registry(data, include_extras=include_extras, source=str(target))


# --------------------------------------------------------------------------- seats

# Lane-name tokens for every seat in the registry, kept here so a registry that fails to load
# still names the seats.  The registry adds to this set.
CANONICAL_SEATS: tuple[str, ...] = (
    "claude",
    "monet",
    "codex",
    "antigravity",
    "cursor",
    "grok",
    "grok-build",
    "deepseek",
    "harness",
    "renoir",
    "fx",
    "kimi",
    "minimax",
    "muse-assist",
    "muse-code",
    "wise",
    "zcode",
)

# Short forms in wide use on disk.  `gb` and `grok-bot` map to `cursor` because the registry gives
# GROK-BOT the cursor suffix (it has no branch prefix of its own since F2, 2026-10-11).
SEAT_ALIASES: dict[str, str] = {
    "ag": "antigravity",
    "mm": "minimax",
    "ma": "muse-assist",
    "muse": "muse-assist",
    "rob": "muse-assist",
    "rob-muse": "muse-assist",
    "instinct": "wise",
    "wise-instinct": "wise",
    "echo-instinct": "wise",
    "mc": "muse-code",
    "dsh": "deepseek",
    "gb": "cursor",
    "grok-bot": "cursor",
    "zc": "zcode",
}

# BotFleet bot roles show up in lane names and branch prefixes.  They are not seats.  The
# engineer, trader and monitor roles complete the current roster (fleet-apps.json lane blocks).
ROLE_TOKENS = frozenset(
    {
        "kody",
        "fixer",
        "designer",
        "compiler",
        "plumber",
        "publisher",
        "deployer",
        "director",
        "housekeeper",
        "oracle",
        "nurse",
        "accountant",
        "conductor",
        "engineer",
        "trader",
        "monitor",
        "bf",
    }
)


def _fallback_seat_aliases(registry: Registry | None = None) -> dict[str, str]:
    """Keep established aliases equivalent when the registry promotes one to its suffix.

    Only an explicit alias pair can reverse; a branch prefix alone never transfers ownership.
    If both spellings have registered owners, both keep their own suffix.
    """
    out = dict(SEAT_ALIASES)
    if registry is not None:
        suffixes = {s.suffix.lower() for s in registry.seats}
        for alias, target in SEAT_ALIASES.items():
            if alias in suffixes and target not in suffixes:
                del out[alias]
                out[target] = alias
    return out


def canonical_seat_set(registry: Registry | None = None) -> frozenset[str]:
    out = set(CANONICAL_SEATS)
    if registry is not None:
        out.difference_update(_fallback_seat_aliases(registry))
        out.update(s.suffix.lower() for s in registry.seats)
    return frozenset(out)


def seat_alias_map(registry: Registry | None = None) -> dict[str, str]:
    """Alias token -> canonical token: the hand table plus, from the registry, each tag whose
    lowercase differs from its suffix (ag, mm, dsh, ...) and each single-segment branch prefix."""
    out = _fallback_seat_aliases(registry)
    if registry is None:
        return out
    canon = canonical_seat_set(registry)
    for seat in registry.seats:
        target = seat.suffix.lower()
        tokens = [seat.name.lower()]
        tokens += [
            bp[:-1].lower()
            for bp in seat.branch_prefixes
            if bp.endswith("/") and bp.count("/") == 1
        ]
        for tok in tokens:
            if tok and tok != target and tok not in canon and tok not in out:
                out[tok] = target
    return out


def normalize_seat(token: str, registry: Registry | None = None) -> str:
    """Canonical lane token for a seat: ag -> antigravity, mm -> minimax, gb -> cursor.

    An unknown token comes back lowercased and unchanged, so callers can still report it.
    """
    t = token.strip().lower()
    if t in canonical_seat_set(registry):
        return t
    return seat_alias_map(registry).get(t, t)


def role_lane_seat(raw: str, registry: Registry) -> Seat | None:
    """The synthesized lane seat for a role tag (BF-FIXER, GB-PLUMBER) or its folder, from the
    seatApps.patterns `lane` blocks (AFC-620);  None when `raw` is no role lane, the rendered
    folder is unusable, or a real seat row already owns that folder (the seat row then wins and
    the caller's normal seat path applies).  Read-only lookup shared by lane/retire/guard so a
    role lane resolves to the same seat shape everywhere;  roles never become seats rows, and
    this synthesis alone must not fan out skill copies, listeners or credentials."""
    t = (raw or "").strip()
    if not t:
        return None
    for rl in registry.role_lanes:
        if rl.tag.upper() == t.upper() or rl.folder == t.lower():
            if not is_valid_slug(rl.folder):
                return None
            if registry.seat_by_suffix(rl.folder) is not None:
                return None
            return Seat(
                name=rl.tag, suffix=rl.folder, branch_prefixes=(rl.branch_prefix,)
            )
    return None


def is_alias_only(token: str, registry: Registry | None = None) -> bool:
    """True for a short form (ag, mm, ...) and False for a canonical token or an unknown one."""
    t = token.strip().lower()
    return t not in canonical_seat_set(registry) and t in seat_alias_map(registry)


def is_known_seat(token: str, registry: Registry | None = None) -> bool:
    return normalize_seat(token, registry) in canonical_seat_set(registry)


# --------------------------------------------------------------------------- roots


@dataclass(frozen=True)
class HarnessLocation:
    """A place a harness creates checkouts on its own.

    `glob_or_prefix` is an absolute path that may contain glob wildcards in whole path components
    (Code/*/.claude/worktrees).  A path under it, or equal to it, matches.

    `sanctioned` answers "may a checkout live here", the question placement reporting asks.
    `cleanup_eligible` answers "may the janitor treat a lane here as its own to retire", which is what the
    location class means to the cleaners: True keeps it MANAGED, False makes it UNSANCTIONED.  The two used to be one
    flag.  The repo-local folders under ~/Code are the reason they split (AFC-618): nothing should be there, so they are
    not sanctioned, and whatever is there must stay retirable, so they stay cleanup-eligible.
    """

    name: str
    glob_or_prefix: str
    sanctioned: bool = True
    cleanup_eligible: bool = True


# (name, path relative to home, sanctioned).  An unsanctioned row is not cleanup-eligible, except for the two names in
# _CLEANUP_ONLY_HARNESS.
_CLEANUP_ONLY_HARNESS = frozenset({"claude-repo", "muse-repo"})
_HARNESS_SPECS: tuple[tuple[str, str, bool], ...] = (
    ("claude-repo", "Code/*/.claude/worktrees", False),
    ("muse-repo", "Code/*/.muse/worktrees", False),
    ("codex", ".codex/worktrees", True),
    ("conductor", "conductor/workspaces", True),
    ("cursor", ".cursor/worktrees", True),
    ("grok", ".grok/worktrees", True),
    ("antigravity", ".gemini/antigravity/worktrees", True),
    ("antigravity-ag", ".ag/worktrees", True),
    ("kimi", ".kimi-code/worktrees", True),
    ("zcode", ".zcode/worktrees", True),
    ("zcode-workspace", ".zcode/workspace", False),
    ("botfleet", ".botfleet/worktrees", True),
    ("codecaps-pages", "codecaps-pages", True),
    ("antigravity-scratch", ".gemini/antigravity/scratch", False),
    ("botfleet-workspaces", ".botfleet/workspaces", False),
    ("documents", "Documents", False),
)


@dataclass(frozen=True)
class Roots:
    """Every root the classifier needs, resolved to real paths.  Build one with `make_roots`."""

    home: Path
    code_root: Path
    apps_root: Path
    lanes_root: Path
    codex_root: Path
    legacy_managed_root: Path
    legacy_review_root: Path
    harness_locations: tuple[HarnessLocation, ...]
    tmp_roots: tuple[Path, ...]
    tmp_globs: tuple[str, ...]
    layout_mode: str = DEFAULT_LAYOUT
    case_insensitive: bool = False
    integration_names: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    seat_tokens: tuple[str, ...] = ()
    conductor_root: Path | None = None
    external_lanes_roots: tuple[Path, ...] = ()


def _real(path: str | os.PathLike[str]) -> str:
    return os.path.realpath(os.fspath(path))


def _env_root(env: Mapping[str, str], key: str, home: str, default: str) -> str:
    """A root read from the environment, the way FLEET_LANES_ROOT is read.

    `~` expands against the home and a relative path is joined onto it, so a
    configured root selects the same directory here that `lane new` uses.  An
    unset or blank value keeps the default under the home directory.
    """
    raw = (env.get(key) or "").strip()
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return os.path.join(home, raw[2:])
    if raw and os.path.isabs(raw):
        return raw
    if raw:
        return os.path.join(home, raw)
    return default


def make_tmp_roots(
    env: Mapping[str, str] | None = None, home: str | os.PathLike[str] | None = None
) -> tuple[tuple[Path, ...], tuple[str, ...]]:
    """Forbidden temp roots and temp globs.  Parses no layout and loads no registry, so a guard
    can call it with nothing else set up.  Each root is listed as written and as resolved."""
    env = os.environ if env is None else env
    seen: list[str] = []

    def add(raw: str) -> None:
        for cand in (os.path.normpath(raw), _real(raw)):
            if cand not in seen and cand != os.sep:
                seen.append(cand)

    for static in _STATIC_TMP_ROOTS:
        add(static)
    tmpdir = (env.get("TMPDIR") or "").strip()
    if tmpdir.startswith("~") and home is not None:
        tmpdir = os.path.join(os.fspath(home), tmpdir[2:])
    if tmpdir and os.path.isabs(tmpdir):
        add(tmpdir)
    return tuple(Path(s) for s in seen), _TMP_GLOBS


def _pattern_under(home: str, rel: str) -> str:
    """Absolute glob for `rel` under home, with the wildcard-free leading part resolved."""
    comps = rel.split("/")
    literal: list[str] = []
    for comp in comps:
        if glob.has_magic(comp):
            break
        literal.append(comp)
    base = _real(os.path.join(home, *literal))
    rest = comps[len(literal) :]
    return "/".join([glob.escape(base), *rest]) if rest else glob.escape(base)


def make_roots(
    home: str | os.PathLike[str],
    env: Mapping[str, str] | None = None,
    *,
    registry: Registry | None = None,
    case_insensitive: bool | None = None,
) -> Roots:
    """Resolve every root under `home`.

    `env` is read for FLEET_LAYOUT, FLEET_LANES_ROOT, FLEET_CODE_ROOT, FLEET_APPS_ROOT,
    FLEET_LANES_EXTERNAL_ROOT and TMPDIR only; pass an explicit dict in
    tests so the process environment never leaks in.  FLEET_LAYOUT other than nested or flat falls
    back to nested and is recorded in `warnings` (it never raises, so forbidden-tmp detection stays
    on).  FLEET_CODE_ROOT and FLEET_APPS_ROOT name the integration trees and the apps folder when
    they are not under the home directory, as on a server host that keeps them on a volume and
    links no ~/Code or ~/apps into the home.  `registry` defaults to `load_registry(env=env)`,
    which can raise if the file is unreadable.  `case_insensitive` defaults to true on macOS.
    """
    env = os.environ if env is None else env
    real_home = _real(home)
    warnings: list[str] = []

    raw_mode = (env.get(ENV_LAYOUT) or "").strip().lower()
    if raw_mode in (LAYOUT_NESTED, LAYOUT_FLAT):
        mode = raw_mode
    else:
        mode = DEFAULT_LAYOUT
        if raw_mode:
            warnings.append(
                f"unrecognized {ENV_LAYOUT} {raw_mode!r}; using {DEFAULT_LAYOUT}"
            )

    code_root = _real(
        _env_root(env, ENV_CODE_ROOT, real_home, os.path.join(real_home, "Code"))
    )
    apps_root = _real(
        _env_root(env, ENV_APPS_ROOT, real_home, os.path.join(real_home, "apps"))
    )
    lanes_root = _real(
        _env_root(env, ENV_LANES_ROOT, real_home, os.path.join(apps_root, "lanes"))
    )

    if registry is None:
        registry = load_registry(env=env)
    tmp_roots, tmp_globs = make_tmp_roots(env, real_home)
    roots = Roots(
        home=Path(real_home),
        code_root=Path(code_root),
        apps_root=Path(apps_root),
        lanes_root=Path(lanes_root),
        codex_root=Path(lanes_root) / CODEX_DIR,
        legacy_managed_root=Path(lanes_root) / LEGACY_MANAGED_DIR,
        legacy_review_root=Path(lanes_root) / LEGACY_REVIEW_DIR,
        harness_locations=tuple(
            HarnessLocation(name, _pattern_under(real_home, rel), sanctioned,
                            sanctioned or name in _CLEANUP_ONLY_HARNESS)
            for name, rel, sanctioned in _HARNESS_SPECS
        ),
        tmp_roots=tmp_roots,
        tmp_globs=tmp_globs,
        layout_mode=mode,
        case_insensitive=(sys.platform == "darwin")
        if case_insensitive is None
        else bool(case_insensitive),
        integration_names=registry.integration_names(),
        warnings=tuple(warnings),
        seat_tokens=tuple(
            sorted(
                canonical_seat_set(registry)
                | set(seat_alias_map(registry))
                | ROLE_TOKENS
            )
        ),
        conductor_root=Path(lanes_root) / CONDUCTOR_DIR,
    )
    external, ext_warnings = _external_lanes_roots(env, roots, real_home)
    if external or ext_warnings:
        roots = _dc_replace(
            roots, external_lanes_roots=external, warnings=roots.warnings + ext_warnings
        )
    return roots


def _external_lanes_roots(
    env: Mapping[str, str], roots: Roots, real_home: str
) -> tuple[tuple[Path, ...], tuple[str, ...]]:
    """The external lanes root, checked, and the warnings for a setting that was refused.

    FLEET_LANES_EXTERNAL_ROOT unset means the default (/Volumes/External/Lanes); set but empty switches the
    feature off.  A root is refused (never raised, so a bad setting cannot switch the temp guard off) when
    it is not absolute, when it is the lanes root or holds the home, ~/apps, ~/Code or the lanes root (every
    path under it would be re-spelled as a lane), when it sits inside the lanes root or ~/Code, or when it
    is inside a forbidden temp directory (the setting would be a way round the temp guard).  A root that
    is the lanes root itself is not a warning: there is nothing to map.
    """
    raw = env.get(ENV_LANES_EXTERNAL_ROOT)
    raw = DEFAULT_EXTERNAL_LANES_ROOT if raw is None else raw.strip()
    if not raw:
        return (), ()
    if raw == "~" or raw.startswith("~/"):
        raw = os.path.join(real_home, raw[2:])
    if not os.path.isabs(raw):
        return (), (
            f"{ENV_LANES_EXTERNAL_ROOT} must be an absolute path, got {raw!r}; no external lanes root is used",
        )
    ext = _real(raw)
    ep = _parts(ext, roots)
    lanes_p = _parts(roots.lanes_root, roots)
    if ep == lanes_p:
        return (), ()
    for label, other in (
        ("the lanes root", roots.lanes_root),
        ("the home folder", roots.home),
        ("~/apps", roots.apps_root),
        ("~/Code", roots.code_root),
    ):
        if _under(_parts(other, roots), ep):
            return (), (
                f"{ENV_LANES_EXTERNAL_ROOT} {ext} is or holds {label}; no external lanes root is used",
            )
    if _under(ep, lanes_p) or _under(ep, _parts(roots.code_root, roots)):
        return (), (
            f"{ENV_LANES_EXTERNAL_ROOT} {ext} is inside the lanes root or ~/Code; no external lanes root is used",
        )
    if _tmp_hit(ep, roots):
        return (), (
            f"{ENV_LANES_EXTERNAL_ROOT} {ext} is inside a temp directory, where no checkout may live; "
            "no external lanes root is used",
        )
    return (Path(ext),), ()


def real_git(env: Mapping[str, str] | None = None) -> str:
    """The absolute path of git past the fleet shim, for the tools the shim must never judge (`lane`).

    Any PATH entry that holds the shim is skipped, by its folder name and by following a link to it.  Falls back to the
    word `git`, which still works: the shim allows a destination in the lanes root.
    """
    env = os.environ if env is None else env
    known = (env.get("FLEET_GIT_SHIM_REAL") or "").strip()
    if known.startswith("/") and os.access(known, os.X_OK) and "/shims/" not in _real(known):
        return known
    for folder in (env.get("PATH") or "").split(os.pathsep):
        cand = os.path.join(folder or ".", "git")
        if os.access(cand, os.X_OK) and not os.path.isdir(cand) and "/shims/" not in _real(cand) + "/":
            return os.path.abspath(cand)
    return "git"


def make_guard_roots(home: str | os.PathLike[str], env: Mapping[str, str] | None = None) -> Roots:
    """Roots for a forbidden-tmp guard: reads no file and cannot fail on a bad registry or layout.

    The registry is empty, so integration trees are not recognised (INTEGRATION_TREE and
    FORBIDDEN_CODE_TOPLEVEL are not meaningful from these roots), but `is_forbidden_tmp` and the
    FORBIDDEN_TMP class work exactly as with `make_roots`.
    """
    return make_roots(
        home, env, registry=Registry(owner=DEFAULT_OWNER, apps=(), seats=())
    )


# --------------------------------------------------------------------------- path helpers


def _fold(roots: Roots):
    return str.casefold if roots.case_insensitive else (lambda s: s)


def _parts(path: str | os.PathLike[str], roots: Roots) -> tuple[str, ...]:
    fold = _fold(roots)
    return tuple(fold(p) for p in Path(os.fspath(path)).parts)


def _under(parts: tuple[str, ...], root_parts: tuple[str, ...]) -> bool:
    return len(parts) >= len(root_parts) and parts[: len(root_parts)] == root_parts


def _glob_match(parts: tuple[str, ...], pattern: str, roots: Roots) -> int:
    """Number of components in `pattern` when `parts` starts with it (wildcards per component),
    else 0.  A path under the pattern, or equal to it, matches."""
    pat = _parts(pattern, roots)
    if len(parts) < len(pat):
        return 0
    for part, pcomp in zip(parts, pat):
        if not fnmatch.fnmatchcase(part, pcomp):
            return 0
    return len(pat)


def to_logical(path: str | os.PathLike[str], roots: Roots) -> str:
    """Spell a path on the external lanes disk the way agents write it: `<external root>/<rel>` becomes
    `<lanes root>/<rel>`.  Textual (no filesystem access) and idempotent; any other path is returned as
    given.  Pass a real path (git, lsof and `os.path.realpath` all report one): a lane stored on the
    external disk is a symlink under ~/apps/lanes, so its real path is on the disk and not under the
    lanes root, and without this it would read as UNSANCTIONED."""
    s = os.fspath(path)
    if not roots.external_lanes_roots:
        return s
    parts = _parts(s, roots)
    orig = Path(s).parts
    for ext in roots.external_lanes_roots:
        ep = _parts(ext, roots)
        if _under(parts, ep):
            return os.path.join(os.fspath(roots.lanes_root), *orig[len(ep) :])
    return s


def is_external_path(path: str | os.PathLike[str], roots: Roots) -> bool:
    """True when the real path of `path` is on the external lanes disk (under an external lanes root)."""
    real = _real(_expand_home(path, roots))
    return to_logical(real, roots) != real


def display_path(path: str | os.PathLike[str], roots: Roots) -> str:
    """`path` spelled as an agent would write it: a path on the external disk gets its ~/apps/lanes
    spelling when that place exists and is the same folder, otherwise it is returned unchanged.  Use it
    for what is shown or stored (git prints the real path of a worktree), not for classification."""
    s = os.fspath(path)
    logical = to_logical(s, roots)
    if logical == s:
        return s
    fold = _fold(roots)
    try:
        same = fold(_real(logical)) == fold(_real(s))
    except OSError:
        same = False
    return logical if same else s


def logical_fold(roots: Roots) -> Callable[[str], str]:
    """A comparison key for real paths: the external disk re-spelled as the lanes root, then case-folded
    when the volume is case-insensitive.  `lane` hands it to its allowlist so a lane that lives on the
    external disk counts as inside the lanes root."""
    fold = _fold(roots)
    return lambda text: fold(to_logical(text, roots))


@dataclass(frozen=True)
class ExternalLink:
    """A symlink directly under the lanes root.  `status` is `ok` (a folder on the external lanes disk with the
    link's own name), `renamed` (a folder on that disk under another name: its lanes are judged by the folder's
    name, not the link's), `dangling` (its target does not exist: the disk is not mounted, or the folder was
    removed) or `elsewhere` (it points somewhere that is not lanes storage)."""

    name: str
    path: str
    target: str
    real: str
    status: str


def external_links(roots: Roots) -> list[ExternalLink]:
    """The symlinks directly under the lanes root, sorted by name.  Reads one directory listing and the
    link targets; an unreadable lanes root gives an empty list."""
    out: list[ExternalLink] = []
    try:
        with os.scandir(roots.lanes_root) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError:
        return out
    for entry in entries:
        try:
            if not entry.is_symlink():
                continue
            target = os.readlink(entry.path)
        except OSError:
            continue
        real = _real(entry.path)
        if not os.path.exists(real):
            status = "dangling"
        elif os.path.isdir(real) and to_logical(real, roots) != real:
            status = "ok" if os.path.basename(real) == entry.name else "renamed"
        else:
            status = "elsewhere"
        out.append(ExternalLink(entry.name, entry.path, target, real, status))
    return out


def _expand_home(path: str | os.PathLike[str], roots: Roots) -> str:
    s = os.fspath(path)
    if s == "~" or s.startswith("~/"):
        s = os.path.join(os.fspath(roots.home), s[2:])
    return s


def resolve_path(path: str | os.PathLike[str], roots: Roots) -> str:
    """Absolute real path.  `~` and `~/x` expand against `roots.home`; symlinks are resolved, so
    /tmp/x becomes /private/tmp/x on macOS.  Relative paths resolve against the process cwd.

    One exception: a path on the external lanes disk comes back at its ~/apps/lanes spelling (see
    `to_logical`), so ~/apps/lanes/<Repo>/<lane> and /Volumes/External/Lanes/<Repo>/<lane> resolve to
    the same string, and every key, classification and name check treats them alike."""
    return to_logical(_real(_expand_home(path, roots)), roots)


def real_key(path: str | os.PathLike[str], roots: Roots) -> str:
    """Identity of the directory a path names: resolved, and case-folded on a case-insensitive
    volume.  ~/Code/Socratic.Trade and ~/Code/Socratic-Trade share one key."""
    return _fold(roots)(resolve_path(path, roots))


def dedupe_paths(paths: Iterable[str | os.PathLike[str]], roots: Roots) -> list[Path]:
    """First path seen for each distinct `real_key`, in input order."""
    seen: set[str] = set()
    out: list[Path] = []
    for p in paths:
        key = real_key(p, roots)
        if key not in seen:
            seen.add(key)
            out.append(Path(os.fspath(p)))
    return out


def _tmp_hit(parts: tuple[str, ...], roots: Roots) -> bool:
    """True when `parts` is inside a forbidden temp location.

    A temp location that contains the home exempts only the home's own subtree, never its
    siblings.  A real home is never inside a temp dir; a test home made with tempfile is, and
    without the exemption every sanctioned path under that home would read as forbidden.  Paths
    next to the home (on Linux, /tmp/dealdex-work beside /tmp/tmpAbC123) stay forbidden, so a
    temp-dir test home cannot switch the whole /tmp root off.
    """
    home_parts = _parts(roots.home, roots)
    in_home = _under(parts, home_parts)
    for root in roots.tmp_roots:
        rp = _parts(root, roots)
        if _under(parts, rp) and not (in_home and _under(home_parts, rp)):
            return True
    for pattern in roots.tmp_globs:
        n = _glob_match(parts, pattern, roots)
        if n and not (in_home and home_parts[:n] == parts[:n]):
            return True
    return False


def is_forbidden_tmp(path: str | os.PathLike[str], roots: Roots) -> bool:
    """True when the resolved path is inside /tmp, /var/tmp, the macOS user temp dir or TMPDIR."""
    return _tmp_hit(_parts(resolve_path(path, roots), roots), roots)


def _loose_exact(name: str) -> str:
    """Drop dots and dashes but keep case, so a case-sensitive volume still tells Fleet-OPS from fleet-ops."""
    return re.sub(r"[.\-]", "", name)


def _has_git_entry(directory: str) -> bool:
    """A checkout has a `.git` directory (clone) or a `.git` file (linked worktree)."""
    return os.path.lexists(os.path.join(directory, ".git"))


# --------------------------------------------------------------------------- classification


def _harness_for(
    parts: tuple[str, ...], roots: Roots
) -> tuple[int, HarnessLocation] | None:
    """(components matched, location) of the longest harness location `parts` sits in, else None."""
    best: tuple[int, HarnessLocation] | None = None
    for loc in roots.harness_locations:
        n = _glob_match(parts, loc.glob_or_prefix, roots)
        if n and (best is None or n > best[0]):
            best = (n, loc)
    return best


def _classify(
    real: str, roots: Roots, is_checkout: bool | None
) -> tuple[LocationClass, str | None]:
    """(class, lane directory or None) for an already-resolved path."""
    real = to_logical(
        real, roots
    )  # a path on the external lanes disk is judged at its lanes-root place
    orig = Path(real).parts
    parts = _parts(real, roots)
    fold = _fold(roots)

    if _tmp_hit(parts, roots):
        return LocationClass.FORBIDDEN_TMP, None

    best = _harness_for(parts, roots)
    if best is not None:
        return (LocationClass.MANAGED if best[1].cleanup_eligible else LocationClass.UNSANCTIONED), None

    lanes_p = _parts(roots.lanes_root, roots)
    if _under(parts, lanes_p):
        # Folders that start with an underscore are reserved.  _codex is where Codex desktop nests
        # <slug>/<Repo> (layout v2).  _managed and _review are the pre-v2 homes of harness worktrees
        # and PR checks, still recognised so the fleet can migrate.  Any other one is unsanctioned.
        if _under(parts, _parts(roots.codex_root, roots)) or _under(
            parts, _parts(roots.legacy_managed_root, roots)
        ):
            return LocationClass.MANAGED, None
        if roots.conductor_root is not None and _under(
            parts, _parts(roots.conductor_root, roots)
        ):
            return LocationClass.MANAGED, None
        if _under(parts, _parts(roots.legacy_review_root, roots)):
            return LocationClass.REVIEW, None
        rel = parts[len(lanes_p) :]
        if rel and rel[0].startswith("_"):
            return LocationClass.UNSANCTIONED, None
        if len(rel) >= 2:
            # lanes/<Repo>/<name>: the name says what the checkout is.  review-pr-<n> is a PR check;
            # <slug>-<6 hex> with no seat in front is a Claude desktop worktree (harness-managed, so the
            # dependency reaper leaves it alone); anything else is a lane the lane tool made or should have.
            # Reviews and desktop worktrees count in either FLEET_LAYOUT mode, as _review and _managed did;
            # only a lane needs the nested mode.
            name = orig[len(lanes_p) + 1]
            lane_dir = os.path.join(*orig[: len(lanes_p) + 2])
            if is_review_dir_name(name):
                return LocationClass.REVIEW, lane_dir
            if is_desktop_dir_name(name, roots.seat_tokens):
                return LocationClass.MANAGED, lane_dir
            if roots.layout_mode == LAYOUT_NESTED:
                return LocationClass.LANE_NESTED, lane_dir
        return LocationClass.UNSANCTIONED, None

    code_p = _parts(roots.code_root, roots)
    if _under(parts, code_p):
        rel = parts[len(code_p) :]
        if not rel:
            return LocationClass.UNSANCTIONED, None
        if _loose_exact(rel[0]) in {
            _loose_exact(fold(n)) for n in roots.integration_names
        }:
            return LocationClass.INTEGRATION_TREE, None
        top = os.path.join(*orig[: len(code_p) + 1])
        checkout = _has_git_entry(top) if is_checkout is None else is_checkout
        return (
            LocationClass.FORBIDDEN_CODE_TOPLEVEL
            if checkout
            else LocationClass.UNSANCTIONED
        ), None

    apps_p = _parts(roots.apps_root, roots)
    if _under(parts, apps_p):
        rel = parts[len(apps_p) :]
        if not rel or rel[0].startswith(("_", ".")):
            return LocationClass.UNSANCTIONED, None
        cls = (
            LocationClass.LANE_FLAT
            if roots.layout_mode == LAYOUT_FLAT
            else LocationClass.LANE_FLAT_LEGACY
        )
        return cls, os.path.join(*orig[: len(apps_p) + 1])

    return LocationClass.UNSANCTIONED, None


def classify_location(
    path: str | os.PathLike[str], roots: Roots, *, is_checkout: bool | None = None
) -> LocationClass:
    """Classify where `path` sits.

    Symlinks are resolved first and prefixes are compared case-insensitively when
    `roots.case_insensitive` is set.  The order is: forbidden temp, harness locations (so
    ~/Code/<App>/.claude/worktrees/x is MANAGED, not INTEGRATION_TREE), the lanes root, ~/Code,
    ~/apps, then UNSANCTIONED.  A direct child of ~/Code that is not a registered integration tree
    is FORBIDDEN_CODE_TOPLEVEL only if it is a checkout; `is_checkout` overrides the `.git` probe.
    The Claude harness scratchpad under /private/tmp/claude-<uid> is not special-cased here: the
    guard decides that, so this returns FORBIDDEN_TMP for it like any other temp path.
    """
    return _classify(resolve_path(path, roots), roots, is_checkout)[0]


def lane_root(path: str | os.PathLike[str], roots: Roots) -> Path | None:
    """The lane directory a path belongs to (~/apps/<dir> or lanes/<Repo>/<dir>), else None.  A
    review checkout and a Claude desktop worktree under lanes/<Repo>/ have one too.  A checkout whose
    path differs from its lane root is nested inside the lane."""
    found = _classify(resolve_path(path, roots), roots, None)[1]
    return Path(found) if found else None


# --------------------------------------------------------------------------- naming


def is_valid_slug(slug: object) -> bool:
    return (
        isinstance(slug, str)
        and 1 <= len(slug) <= SLUG_MAX
        and bool(_KEBAB_RE.match(slug))
    )


def validate_slug(slug: str) -> str:
    """Lowercase kebab, 1..40 chars, no leading, trailing or doubled dash.  Returns the slug."""
    if not isinstance(slug, str):
        raise LayoutError(f"slug must be a string, got {type(slug).__name__}")
    if not 1 <= len(slug) <= SLUG_MAX:
        raise LayoutError(
            f"slug must be 1..{SLUG_MAX} chars, got {len(slug)}: {slug!r}"
        )
    if not _KEBAB_RE.match(slug):
        raise LayoutError(
            f"slug must be lowercase kebab (a-z, 0-9, single dashes inside): {slug!r}"
        )
    return slug


def _token(value: str, what: str) -> str:
    if not isinstance(value, str) or not _KEBAB_RE.match(value):
        raise LayoutError(f"{what} must be lowercase kebab, got {value!r}")
    return value


# The repo folder is written exactly as the human tree is (AI-Fleet-Coordinator, Congress.Trade,
# congress-trading-shared), so it is NOT held to the lowercase-kebab rule that lane slugs and seat
# tokens follow.  It is one path component: letters, digits, dot, dash and underscore, starting
# with a letter or digit (so never `_codex`, `.git` or `..`) and not ending in a dot.
REPO_DIR_MAX = 100
_REPO_DIR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def is_valid_repo_dir(name: object) -> bool:
    return (
        isinstance(name, str)
        and 1 <= len(name) <= REPO_DIR_MAX
        and bool(_REPO_DIR_RE.match(name))
        and not name.endswith(".")
    )


def validate_repo_dir(name: str) -> str:
    """The repo folder name, or LayoutError.  See `is_valid_repo_dir`."""
    if not is_valid_repo_dir(name):
        raise LayoutError(
            f"repo folder must be one path component of letters, digits, '.', '-' or '_' "
            f"(starting with a letter or digit, at most {REPO_DIR_MAX}), got {name!r}"
        )
    return name


_REVIEW_RE = re.compile(r"^review-pr-[0-9]{1,9}(?:-[a-z0-9]+(?:-[a-z0-9]+)*)?$")
_DESKTOP_RE = re.compile(r"^[a-z0-9][a-z0-9-]*-[0-9a-f]{6}$")


def review_dir_name(pr: int, seat: str | None = None) -> str:
    """review-pr-<n>, or review-pr-<n>-<seat> for the second seat that checks the same PR."""
    if not isinstance(pr, int) or isinstance(pr, bool) or not 1 <= pr <= 999_999_999:
        raise LayoutError(f"PR number must be a positive integer, got {pr!r}")
    return (
        f"{REVIEW_PREFIX}{pr}"
        if seat is None
        else f"{REVIEW_PREFIX}{pr}-{_token(seat, 'seat')}"
    )


def is_review_dir_name(name: str) -> bool:
    return bool(_REVIEW_RE.match(name))


def is_desktop_dir_name(name: str, seat_tokens: Iterable[str] = ()) -> bool:
    """True for a Claude desktop worktree folder: <slug>-<6 hex>, and no seat word in front.

    A lane the lane tool made always starts with a seat token (claude-fix-login), so a name that
    starts with one is a lane even if it ends in six hex digits.  The reverse tie cannot be broken
    from the name alone: a desktop slug that itself begins with a seat word (claude-foo-e380b8)
    reads as a lane.  `_classify` is pure, so a lane.json manifest cannot decide it.
    """
    if not _DESKTOP_RE.match(name):
        return False
    seats = set(seat_tokens)
    toks = name.split("-")
    return not (toks[0] in seats or "-".join(toks[:2]) in seats)


def lane_dir_name(prefix: str, seat: str, slug: str | None = None) -> str:
    """Flat lane directory name: <prefix>-<seat>[-<slug>].  The seat is used as given."""
    name = f"{_token(prefix, 'prefix')}-{_token(seat, 'seat')}"
    return f"{name}-{validate_slug(slug)}" if slug is not None else name


def nested_dir_name(seat: str, slug: str | None = None) -> str:
    """Directory name inside lanes/<Repo>/: <seat>[-<slug>]."""
    name = _token(seat, "seat")
    return f"{name}-{validate_slug(slug)}" if slug is not None else name


def branch_name(seat: str, slug: str, registry: Registry | None = None) -> str:
    """<seat>/<slug>.  With a registry the seat is mapped to its primary branch prefix (antigravity
    gives ag/<slug>, minimax gives minimax/<slug>); without one the seat is used as given."""
    validate_slug(slug)
    if registry is not None:
        match = registry.seat_by_suffix(normalize_seat(seat, registry))
        if match is not None and match.primary_branch_prefix():
            return f"{match.primary_branch_prefix()}/{slug}"
    return f"{_token(seat.strip().lower(), 'seat')}/{slug}"


def _app_dirs(
    app: App | str, registry: Registry | None, roots: Roots
) -> tuple[str, str]:
    """(repo folder, prefix) for an App, or for a string that names one (a repo folder, a prefix or a
    repo name).  A string no app claims is used as the folder as written, and its lowercase as the prefix."""
    if isinstance(app, App):
        return app.lane_dir, app.prefix
    key = str(app).strip()
    if registry is not None:
        found = (
            registry.app_by_lane_dir(key, case_insensitive=roots.case_insensitive)
            or registry.app_by_prefix(key)
            or registry.app_by_name(key)
        )
        if found is not None:
            return found.lane_dir, found.prefix
    return key, key.lower()


def expected_lane_path(
    app: App | str,
    seat: str,
    slug: str | None,
    roots: Roots,
    registry: Registry | None = None,
) -> Path:
    """Where a new lane belongs under the active layout mode.

    nested: lanes_root/<Repo>/<seat>[-<slug>];  flat: apps_root/<prefix>-<seat>[-<slug>].
    `app` is an App, or a string naming one (the repo folder, the prefix or the repo name; a registry
    is needed to resolve a prefix).  <Repo> is the repo's folder name under ~/Code exactly as spelled
    there.  The seat is normalized (ag becomes antigravity).  A missing slug names the seat's home
    lane for that app.
    """
    lane_dir, prefix = _app_dirs(app, registry, roots)
    canon = normalize_seat(seat, registry)
    if roots.layout_mode == LAYOUT_FLAT:
        _token(prefix, "prefix")
        return roots.apps_root / lane_dir_name(prefix, canon, slug)
    validate_repo_dir(lane_dir)
    return roots.lanes_root / lane_dir / nested_dir_name(canon, slug)


def review_lane_path(
    app: App | str,
    pr: int,
    roots: Roots,
    registry: Registry | None = None,
    seat: str | None = None,
) -> Path:
    """Where the read-only checkout of PR `pr` belongs: lanes_root/<Repo>/review-pr-<n>.  Pass `seat`
    for the review-pr-<n>-<seat> form a second seat gets when another seat already holds the plain one."""
    lane_dir, _prefix = _app_dirs(app, registry, roots)
    validate_repo_dir(lane_dir)
    return (
        roots.lanes_root
        / lane_dir
        / review_dir_name(pr, None if seat is None else normalize_seat(seat, registry))
    )


@dataclass(frozen=True)
class _SeatHit:
    kind: str  # canonical | alias | role
    seat: str  # canonical token, or BF-<ROLE> for a role
    ntokens: int
    text: str  # the tokens as written, joined with dashes


def _seat_at(
    tokens: Sequence[str],
    i: int,
    canon: frozenset[str],
    aliases: Mapping[str, str],
    roles: Mapping[str, RoleLane] = {},
) -> _SeatHit | None:
    """Seat at token position i.  Two-token seats (grok-build, muse-code) win over one-token ones.
    A lane-eligible bf-<role>/gb-<role> (the registry's seatApps.patterns lane blocks, AFC-620)
    classifies seat-like with its folder as the seat token;  other roles stay bot roles, and a
    bare `gb` stays the historic cursor alias."""
    for n in (2, 1):
        if i + n <= len(tokens):
            cand = "-".join(tokens[i : i + n])
            if cand in canon:
                return _SeatHit("canonical", cand, n, cand)
            if cand in aliases and cand != "gb":
                return _SeatHit("alias", aliases[cand], n, cand)
    tok = tokens[i] if i < len(tokens) else ""
    nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
    if tok in ("bf", "gb") and nxt:
        role_lane = roles.get(f"{tok}-{nxt}")
        if role_lane is not None:
            return _SeatHit("role-lane", role_lane.folder, 2, f"{tok}-{nxt}")
    if tok == "bf":
        if nxt in ROLE_TOKENS and nxt != "bf":
            return _SeatHit("role", "BF-" + nxt.upper(), 2, f"bf-{nxt}")
        return _SeatHit("role", "BF-BOT", 1, "bf")
    if tok == "gb" and nxt in ROLE_TOKENS:
        return _SeatHit("role", "GB-" + nxt.upper(), 2, f"gb-{nxt}")
    if tok in ROLE_TOKENS:
        return _SeatHit("role", "BF-" + tok.upper(), 1, tok)
    if tok == "gb":
        return _SeatHit("alias", aliases.get("gb", "cursor"), 1, "gb")
    return None


def _seat_anywhere(
    tokens: Sequence[str],
    canon: frozenset[str],
    aliases: Mapping[str, str],
    roles: Mapping[str, RoleLane] = {},
) -> tuple[int, _SeatHit] | None:
    for i in range(len(tokens)):
        hit = _seat_at(tokens, i, canon, aliases, roles)
        if hit is not None:
            return i, hit
    return None


def _match_app(lname: str, registry: Registry) -> tuple[App, str, str] | None:
    """The app a lowercased name starts with, at token 0 only: (app, matched text, prefix|alias).

    The longest match wins, so fleet-ops-minimax is the fleet-ops app and not `fleet` plus a slug.
    At equal length an exact prefix beats an alias, then registry order decides.
    """
    cands: list[tuple[int, int, int, str, App, str]] = []
    for idx, app in enumerate(registry.apps):
        cands.append((-len(app.prefix), 0, idx, app.prefix.lower(), app, "prefix"))
        for alias in app.prefix_aliases():
            cands.append((-len(alias), 1, idx, alias, app, "alias"))
    for _, _, _, text, app, kind in sorted(cands, key=lambda c: c[:3]):
        if lname == text or lname.startswith(text + "-"):
            return app, text, kind
    return None


@dataclass(frozen=True)
class LaneNameResult:
    """Why a lane directory name got its verdict.

    `seat` is the canonical seat token (or BF-<ROLE>), `seat_token` the text as written.
    `layout` is `flat` or `nested` for names in a lane location and None otherwise.
    """

    verdict: NameVerdict
    reasons: tuple[str, ...]
    location: LocationClass
    app: App | None = None
    seat: str | None = None
    seat_token: str | None = None
    slug: str | None = None
    layout: str | None = None


def _eval_name(
    name: str, registry: Registry, *, nested_prefix_dir: str | None
) -> tuple[NameVerdict, list[str], App | None, _SeatHit | None, str | None]:
    """Judge one lane directory name.  `nested_prefix_dir` is the lanes/<Repo> folder name for a
    nested lane (the name then holds only <seat>[-<slug>]), or None for a flat lane.  The parent
    folder is the repo folder (`App.lane_dir`); the old lowercase prefix folders (lanes/fleet,
    lanes/botfleet) still count as the right app and add the reason `legacy-prefix-dir:<dir>`, so
    the lane name stays CONFORMING while `explain_layout` reports the folder as legacy."""
    canon = canonical_seat_set(registry)
    aliases = seat_alias_map(registry)
    lname = name.lower()
    reasons: list[str] = []
    kebab = bool(_KEBAB_RE.match(name))
    if name != lname:
        reasons.append("case")
    if not _KEBAB_RE.match(lname):
        reasons.append("not-kebab")

    app: App | None
    exact = False
    alias_prefix = False
    if nested_prefix_dir is None:
        m = _match_app(lname, registry)
        if m is None:
            toks = lname.split("-")
            anywhere = _seat_anywhere(
                toks, canon, aliases, {rl.folder: rl for rl in registry.role_lanes}
            )
            reasons.append("no-app-prefix")
            if anywhere is not None:
                return NameVerdict.NAME_DRIFT, reasons, None, anywhere[1], None
            return NameVerdict.NON_LANE, reasons, None, None, None
        app, text, kind = m
        exact = kind == "prefix" and name[: len(text)] == text
        if kind == "alias":
            alias_prefix = True
            reasons.append(f"alias-prefix:{text}")
        elif not exact:
            reasons.append("prefix-case")
        rest = lname[len(text) + 1 :] if len(lname) > len(text) else ""
        has_rest = bool(rest)
    else:
        app = registry.app_by_lane_dir(nested_prefix_dir)
        exact = app is not None
        if app is None:
            app = registry.app_by_prefix(nested_prefix_dir)
            exact = app is not None and nested_prefix_dir == app.prefix
            if app is None:
                m = _match_app(nested_prefix_dir.lower(), registry)
                if m is not None and m[1] == nested_prefix_dir.lower():
                    app = m[0]
                    reasons.append(f"prefix-dir-alias:{nested_prefix_dir}")
                else:
                    reasons.append(f"unknown-prefix-dir:{nested_prefix_dir}")
            elif exact:
                reasons.append(f"legacy-prefix-dir:{nested_prefix_dir}")
            else:
                reasons.append(f"prefix-dir-case:{nested_prefix_dir}")
        rest = lname
        has_rest = bool(rest)

    toks = rest.split("-") if rest else []
    roles = {rl.folder: rl for rl in registry.role_lanes}
    first = _seat_at(toks, 0, canon, aliases, roles) if toks else None
    if first is not None and first.kind in ("canonical", "alias", "role-lane"):
        slug = "-".join(toks[first.ntokens :]) or None
        if slug is not None and len(slug) > SLUG_MAX:
            reasons.append(f"slug-over-{SLUG_MAX}")
        if exact and kebab:
            if first.kind in ("canonical", "role-lane"):
                reasons.append(
                    (
                        "role-token-ok:"
                        if first.kind == "role-lane"
                        else "seat-token-ok:"
                    )
                    + first.text
                )
                return NameVerdict.CONFORMING, reasons, app, first, slug
            reasons.append("seat-alias:" + first.text)
            return NameVerdict.ALIAS_ONLY, reasons, app, first, slug
        return NameVerdict.NAME_DRIFT, reasons, app, first, slug
    if first is not None:
        reasons.append("bot-role-not-seat:" + toks[0])
        return NameVerdict.NAME_DRIFT, reasons, app, first, None
    anywhere = _seat_anywhere(toks, canon, aliases, roles)
    if anywhere is not None:
        reasons.append("seat-not-adjacent-to-prefix:" + toks[anywhere[0]])
        return NameVerdict.NAME_DRIFT, reasons, app, anywhere[1], None
    if alias_prefix and has_rest:
        reasons.append("alias-prefix-without-seat")
        return NameVerdict.NAME_DRIFT, reasons, app, None, None
    reasons.append("no-seat-token")
    return NameVerdict.NON_LANE, reasons, app, None, None


def explain_lane_name(
    path: str | os.PathLike[str], registry: Registry, roots: Roots
) -> LaneNameResult:
    """Judge the lane directory name of `path` and say why.

    The app is inferred from the name (longest match across registered prefixes and aliases, at the
    first token only), because there is no git remote to read here.  Verdicts:
      CONFORMING  exact prefix, canonical seat token, kebab slug
      ALIAS-ONLY  exact prefix and slug, but the seat is a short form (ag, mm, gb, ...)
      NAME-DRIFT  lane-shaped but wrong: alias or mis-cased prefix, bot role, seat out of place
      NON-LANE    nothing in the name says it is a lane (botfleet-server, research)
    Paths outside a lane location (integration trees, managed, review, tmp) are NON-LANE with the
    location named in the reasons.  The name is judged from the resolved path.  A nested lane in an
    old prefix folder (lanes/fleet/claude-x) is judged on its own name and carries the reason
    `legacy-prefix-dir:<dir>`; whether the folder is right is `explain_layout`'s question.
    """
    real = resolve_path(path, roots)
    cls, lane_dir = _classify(real, roots, None)
    if lane_dir is None or cls not in (
        LocationClass.LANE_NESTED,
        LocationClass.LANE_FLAT,
        LocationClass.LANE_FLAT_LEGACY,
    ):
        return LaneNameResult(NameVerdict.NON_LANE, (f"location:{cls}",), cls)
    lane = Path(lane_dir)
    if cls is LocationClass.LANE_NESTED:
        verdict, reasons, app, hit, slug = _eval_name(
            lane.name, registry, nested_prefix_dir=lane.parent.name
        )
        layout = LAYOUT_NESTED
    else:
        verdict, reasons, app, hit, slug = _eval_name(
            lane.name, registry, nested_prefix_dir=None
        )
        layout = LAYOUT_FLAT
    return LaneNameResult(
        verdict,
        tuple(reasons),
        cls,
        app,
        hit.seat if hit else None,
        hit.text if hit else None,
        slug,
        layout,
    )


def check_lane_name(
    path: str | os.PathLike[str], registry: Registry, roots: Roots
) -> NameVerdict:
    """CONFORMING, ALIAS-ONLY, NAME-DRIFT or NON-LANE.  See `explain_lane_name` for the reasons."""
    return explain_lane_name(path, registry, roots).verdict


# --------------------------------------------------------------------------- layout status (v2)


class LayoutStatus(StrEnum):
    """Is a checkout where the v2 layout wants it?  Compares equal to the plain strings."""

    CORRECT = "correct"  # lanes/<Repo>/<seat>-<slug>, <slug>-<hex>, review-pr-<n>
    LEGACY_MIGRATE = "legacy-migrate"  # old prefix folder, ~/.codex/worktrees (both move in the migration), flat lane (retires in place)
    LEGACY = "legacy"  # lanes/_managed/** and lanes/_review/**: abolished, nothing new goes there
    CODEX_MANAGED = "codex-managed"  # lanes/_codex/**: Codex desktop's own layout
    TOOL_MANAGED = "tool-managed"  # another harness's own worktree folder (as before)
    HUMAN = "human"  # the integration tree under ~/Code
    WRONG = "wrong"  # a temp dir, directly under ~/Code, or inside ~/Code/<Repo>
    UNSANCTIONED = "unsanctioned"  # anywhere else outside the map


STATUS_LABELS: dict[str, str] = {
    "correct": "correct",
    "legacy-migrate": "legacy (migrate)",
    "legacy": "legacy",
    "codex-managed": "Codex-managed",
    "tool-managed": "tool-managed",
    "human": "human tree",
    "wrong": "wrong",
    "unsanctioned": "unsanctioned",
}


@dataclass(frozen=True)
class LayoutResult:
    """`target` is where a LEGACY-MIGRATE checkout belongs (None when it cannot be computed)."""

    status: LayoutStatus
    reasons: tuple[str, ...]
    location: LocationClass
    app: App | None = None
    target: Path | None = None


def explain_layout(
    path: str | os.PathLike[str], registry: Registry, roots: Roots
) -> LayoutResult:
    """Say whether `path` sits where layout v2 puts it, and where a legacy checkout belongs.

    Pure, like everything here.  It never changes `classify_location`: a legacy or wrong place keeps
    the LocationClass it always had (the doctor's JSON consumers key on those), and this is the
    separate question.  Repo-local worktrees (~/Code/<Repo>/.claude/worktrees, .muse/worktrees) are
    `wrong` yet stay MANAGED, so the janitor still retires them.
    """
    real = resolve_path(path, roots)
    cls, _lane_dir = _classify(real, roots, None)
    parts = _parts(real, roots)
    orig = Path(real).parts

    def done(
        status: LayoutStatus,
        *reasons: str,
        app: App | None = None,
        target: Path | None = None,
    ) -> LayoutResult:
        return LayoutResult(status, tuple(reasons), cls, app, target)

    if cls is LocationClass.INTEGRATION_TREE:
        return done(LayoutStatus.HUMAN, "integration-tree")
    if cls is LocationClass.FORBIDDEN_TMP:
        return done(LayoutStatus.WRONG, "in-temp-dir")
    if cls is LocationClass.FORBIDDEN_CODE_TOPLEVEL:
        return done(LayoutStatus.WRONG, "checkout-directly-under-~/Code")
    harness = _harness_for(parts, roots)
    if harness is not None:
        n, loc = harness
        if loc.name in _CLEANUP_ONLY_HARNESS:
            return done(LayoutStatus.WRONG, f"inside-~/Code/<Repo>:{loc.name}")
        if not loc.sanctioned:
            return done(LayoutStatus.UNSANCTIONED, f"harness-scratch:{loc.name}")
        if loc.name == "codex":
            tail = orig[n:]
            target = roots.codex_root.joinpath(*tail) if tail else None
            return done(
                LayoutStatus.LEGACY_MIGRATE,
                "codex-worktrees-moves-to-lanes/_codex",
                target=target,
            )
        return done(LayoutStatus.TOOL_MANAGED, f"harness:{loc.name}")

    lanes_p = _parts(roots.lanes_root, roots)
    if _under(parts, lanes_p):
        rel = parts[len(lanes_p) :]
        orig_rel = orig[len(lanes_p) :]
        if rel and rel[0] == CODEX_DIR:
            return done(LayoutStatus.CODEX_MANAGED, "lanes/_codex")
        if rel and rel[0] == CONDUCTOR_DIR:
            return done(LayoutStatus.TOOL_MANAGED, "lanes/_conductor")
        if rel and rel[0] in (LEGACY_MANAGED_DIR, LEGACY_REVIEW_DIR):
            return done(LayoutStatus.LEGACY, f"legacy-folder:{orig_rel[0]}")
        if cls is LocationClass.UNSANCTIONED or len(orig_rel) < 2:
            return done(LayoutStatus.UNSANCTIONED, "lanes-root-entry-outside-the-map")
        first, name = orig_rel[0], orig_rel[1]
        kind = (
            "review-checkout"
            if cls is LocationClass.REVIEW
            else "claude-desktop"
            if cls is LocationClass.MANAGED
            else "lane"
        )
        app = registry.app_by_lane_dir(first)
        if app is not None:
            return done(LayoutStatus.CORRECT, kind, app=app)
        old = registry.app_by_prefix(first)
        if old is not None and first == old.prefix:
            return done(
                LayoutStatus.LEGACY_MIGRATE,
                f"legacy-prefix-dir:{first}",
                kind,
                app=old,
                target=roots.lanes_root / old.lane_dir / name,
            )
        cased = (
            registry.app_by_lane_dir(first, case_insensitive=True)
            if roots.case_insensitive
            else None
        )
        if cased is not None:
            return done(
                LayoutStatus.LEGACY_MIGRATE,
                f"repo-dir-case:{first}",
                kind,
                app=cased,
                target=roots.lanes_root / cased.lane_dir / name,
            )
        return done(LayoutStatus.WRONG, f"unknown-repo-folder:{first}", kind)

    if cls is LocationClass.LANE_FLAT_LEGACY:
        res = explain_lane_name(real, registry, roots)
        target = None
        if res.app is not None and res.seat and not res.seat.startswith("BF-"):
            try:
                target = (
                    roots.lanes_root
                    / res.app.lane_dir
                    / nested_dir_name(res.seat, res.slug)
                )
            except LayoutError:
                target = None
        return done(
            LayoutStatus.LEGACY_MIGRATE,
            "flat-lane-under-~/apps",
            app=res.app,
            target=target,
        )
    if cls is LocationClass.LANE_FLAT:
        return done(LayoutStatus.CORRECT, "flat-layout-mode")
    return done(LayoutStatus.UNSANCTIONED, "outside-the-map")


def _branch_prefixes(registry: Registry) -> tuple[list[str], list[str]]:
    current: list[str] = []
    legacy: list[str] = []
    for seat in registry.seats:
        for bp in seat.branch_prefixes:
            (current if bp.endswith("/") else legacy).append(bp)
    for rl in registry.role_lanes:
        current.append(rl.branch_prefix)
    return current, legacy


def check_branch_name(branch: str | None, registry: Registry) -> BranchVerdict:
    """CONFORMING for <registered prefix>/<slug>; LEGACY-BRANCH for the old forms (agent/...,
    registry prefixes without a trailing slash, a registered prefix in the wrong case, and a seat
    spelled another way such as mm/ or antigravity/); NON-CONFORMING for the rest.  main and
    master give DEFAULT_BRANCH, and no branch or HEAD gives DETACHED."""
    if branch is None or not branch.strip():
        return BranchVerdict.DETACHED
    b = branch.strip()
    b = b.removeprefix("refs/heads/")
    if b == "HEAD":
        return BranchVerdict.DETACHED
    if b in ("main", "master"):
        return BranchVerdict.DEFAULT_BRANCH
    current, legacy = _branch_prefixes(registry)
    for bp in current:
        if b.startswith(bp) and len(b) > len(bp):
            return BranchVerdict.CONFORMING
    if b.startswith("agent/") or any(b.startswith(bp) for bp in legacy):
        return BranchVerdict.LEGACY_BRANCH
    for bp in current:
        if b.lower().startswith(bp.lower()) and len(b) > len(bp):
            return BranchVerdict.LEGACY_BRANCH
    head, _, tail = b.partition("/")
    if tail and is_known_seat(head, registry):
        return BranchVerdict.LEGACY_BRANCH
    return BranchVerdict.NON_CONFORMING


def seat_from_branch(branch: str | None, registry: Registry) -> str | None:
    """Canonical seat token a branch name points at, or None.  Covers conforming and legacy forms
    (ag/x and agent/antigravity-x both give antigravity)."""
    if not branch:
        return None
    b = branch.strip()
    b = b.removeprefix("refs/heads/")
    for seat in registry.seats:
        for bp in seat.branch_prefixes:
            if b.startswith(bp) and len(b) > len(bp):
                return seat.suffix.lower()
    for rl in registry.role_lanes:
        if b.startswith(rl.branch_prefix) and len(b) > len(rl.branch_prefix):
            return rl.folder
    if b.startswith("agent/"):
        tail = b[len("agent/") :].split("/", 1)[0].split("-", 1)[0]
        return normalize_seat(tail, registry) if is_known_seat(tail, registry) else None
    head, _, tail = b.partition("/")
    return (
        normalize_seat(head, registry)
        if tail and is_known_seat(head, registry)
        else None
    )


def upgrade_with_branch(
    verdict: NameVerdict, branch: str | None, registry: Registry
) -> NameVerdict:
    """Fold branch evidence into a name verdict.

    A name alone can say NON-LANE for a directory that is plainly a lane by its branch (a clone
    named HogHunter on grok/cpu-mach-timebase).  When the verdict is NON-LANE and the branch names
    a seat, this returns NAME-DRIFT.  Every other verdict is returned unchanged.
    """
    if (
        verdict == NameVerdict.NON_LANE
        and seat_from_branch(branch, registry) is not None
    ):
        return NameVerdict.NAME_DRIFT
    return verdict


# ---------------------------------------------------------------------------
# Seat resolution (AFC-620): the one canonical resolver lane, the guard's deny
# reason and retire all share.  It lives here - a required hook module - so an
# installed lane-less hook copy resolves launcher precedence, conflict refusals
# and role lanes exactly as the source tree does.

ENV_SEAT = "AGENT_SEAT"

class Refusal(Exception):
    """The request cannot be honoured as asked: exit 64."""


def seat_owns_folder(seat: Seat, registry: Registry) -> bool:
    """True when the folder name `seat.suffix` belongs to `seat`.

    Two registry rows can share a worktreeSuffix: CURSOR and GROK-BOT both use `cursor` (GROK-BOT had
    CURSOR's cursor/ branch prefix too, until F2 removed it).  The name belongs to the seat
    `Registry.seat_by_suffix` picks (the first live row), and no other seat gets a lane under it,
    because that folder and branch would be the owner's.  `lane` refuses such a seat, and the deny
    reason shows a placeholder.
    """
    owner = registry.seat_by_suffix(seat.suffix)
    return owner is not None and owner.name.lower() == seat.name.lower()


def _role_lane_seat(raw: str, registry: Registry) -> Seat | None:
    """A role tag (BF-FIXER, GB-PLUMBER) becomes a lane seat from its seatApps.patterns `lane`
    block (AFC-620);  anything else stays None so the caller's unknown-tag refusal stands.
    Each GB-<ROLE> bot has its own lane; GROK-BOT is not a role.
    Reads only layout's parsed Registry.role_lanes, so the installed standalone lane copy
    resolves roles without a simple_tools dependency."""
    tag = raw.strip().upper()
    role = next((rl for rl in registry.role_lanes if rl.tag.upper() == tag), None)
    if role is None:
        families: dict[str, list[str]] = {}
        for rl in registry.role_lanes:
            pre = rl.tag[: len(rl.tag) - len(rl.role)]
            families.setdefault(pre.upper(), []).append(rl.tag)
        for pre, tags in families.items():
            if tag.startswith(pre):
                raise Refusal(
                    f"{ENV_SEAT}={tag!r} names no known role for its family.  Known roles: "
                    f"{', '.join(sorted(tags))}."
                )
        return None
    if not is_valid_slug(role.folder):
        raise Refusal(
            f"role {role.tag}'s folder {role.folder!r} from fleet-apps.json is not a usable lane "
            "folder name (lowercase kebab, 1..40 chars)."
        )
    owner = registry.seat_by_suffix(role.folder)
    if owner is not None:
        raise Refusal(
            f"role {role.tag}'s folder {role.folder!r} belongs to seat {owner.name} in fleet-apps.json, "
            f"so a lane for {role.tag} would be {owner.name}'s lane."
        )
    for s in registry.seats:
        if not s.retired and role.branch_prefix in s.branch_prefixes:
            raise Refusal(
                f"role {role.tag}'s branch prefix {role.branch_prefix!r} collides with seat {s.name} "
                f"in fleet-apps.json."
            )
    return Seat(
        name=role.tag, suffix=role.folder, branch_prefixes=(role.branch_prefix,)
    )


def resolve_seat(env: Mapping[str, str], registry: Registry) -> Seat:
    """The seat from AGENT_SEAT, and nothing else.  Unset, unknown or retired raises Refusal, and
    so does a seat whose folder name belongs to another seat (GROK-BOT shares CURSOR's `cursor`).
    A tag that is no seat row but names a listed family role (BF-FIXER, GB-PLUMBER) resolves to
    that role's lane from the family's seatApps.patterns `lane` block (AFC-620)."""
    live = ", ".join(s.name for s in registry.seats if not s.retired)
    raw = (env.get(ENV_SEAT) or "").strip()
    # The launcher contract is allocator-enforced (AFC-620):  a launcher's AGENT_LAUNCH_SEAT wins
    # over AGENT_SEAT, an AGENT_SEAT naming another seat is a refusal, and a launch seat alone is
    # enough - the same precedence identity.resolve_seat gives every caller.  Without a launcher
    # the registry alone reads AGENT_SEAT, exactly as before.
    try:
        from simple_tools import identity as SI
    except ImportError:
        SI = None
    if SI is not None and SI.launched(env):
        res = SI.resolve_seat(env, use_tag=False)
        if res.problem:
            raise Refusal(res.problem)
        raw = res.seat or ""
    elif SI is None:
        # Installed standalone shape: simple_tools does not ship next to the lane package, so the
        # same launcher contract is applied from the environment alone (AFC-620).  With simple_tools
        # present the canonical identity.resolve_seat above decides (it also canonicalizes aliases).
        launcher = (env.get("AGENT_LAUNCHER") or "").strip()
        launch_seat = (env.get("AGENT_LAUNCH_SEAT") or "").strip()
        if launcher or launch_seat:
            if not launch_seat:
                raise Refusal(
                    "AGENT_LAUNCHER is set but AGENT_LAUNCH_SEAT is not: this launched session has "
                    "no seat, so lane does nothing (no default applies under a launcher)."
                )
            if raw and raw.upper() != launch_seat.upper():
                raise Refusal(
                    f"launcher {launcher or '(unnamed)'} assigned {launch_seat}, but {ENV_SEAT} names "
                    f"{raw}; a launched session keeps its launcher's seat, so nothing was done."
                )
            raw = launch_seat
    if not raw:
        raise Refusal(
            f"{ENV_SEAT} is not set.  Set it to your seat tag ({live}) and run lane again; "
            "lane never guesses a seat from a login, a path or a branch."
        )
    seat = registry.seat_by_name(raw)
    if seat is None:
        role = _role_lane_seat(raw, registry)
        if role is not None:
            return role
        shown = raw if len(raw) <= 40 else raw[:40] + "..."
        raise Refusal(
            f"{ENV_SEAT}={shown!r} is not a seat tag in fleet-apps.json.  Known tags: {live}.  "
            "A BotFleet or grok-bot agent can also set its role tag (BF-<ROLE> or GB-<ROLE>)."
        )
    if seat.retired:
        raise Refusal(
            f"seat {seat.name} is retired in fleet-apps.json, and lane never creates lanes for a "
            f"retired seat.  Set {ENV_SEAT} to your own seat tag ({live})."
        )
    if not is_valid_slug(seat.suffix):
        raise Refusal(
            f"seat {seat.name} has no usable folder name in fleet-apps.json (worktreeSuffix "
            f"{seat.suffix!r})."
        )
    if not seat_owns_folder(seat, registry):
        owner = registry.seat_by_suffix(seat.suffix)
        owner_name = owner.name if owner is not None else "another seat"
        raise Refusal(
            f"seat {seat.name} shares the folder name {seat.suffix!r} with {owner_name} in fleet-apps.json, "
            f"and that name belongs to {owner_name}, so a lane for {seat.name} would be {owner_name}'s "
            f"lane.  A seat gets lanes only under a worktreeSuffix of its own."
        )
    return seat
