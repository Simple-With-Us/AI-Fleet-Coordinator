#!/usr/bin/env python3
"""Install fleet skills to every agent platform, specialized per seat.

Canonical source: docs/fleet-skills (Monet / Claude.app pack).
Home dirs, repo-tracked copies, and docs/fleet-skills/by-seat/<seat>/ get
rewritten identity.  Skills in NEVER_INSTALL (ios-ship, plus the skills
merged into others, such as mac-cleanup and secret-handoff) are omitted, not
copied as a Monet-voiced leftover, and a full install deletes any copy of
them it finds.  Retired seats (Monet, Renoir, DSH) get no by-seat pack and
never a tool home (no ~/Desktop/fleet-skills, ~/.deepseek, ~/.renoir); their
old by-seat packs were deleted in AFC-978, and this installer does not delete a
pack it no longer renders, so remove one by hand when a seat retires.  Kimi's
home follows its SEATS row (write_home=True today, so ~/.kimi-code/skills is written);
Kimi is dormant, not retired (owner, Dec 10, 2026), so its pack stays current.  Clutch renders to
~/.clutch/dsh/skills, the DSH engine's own skill root (it outranks the shared
~/.agents/skills, which no installer here writes).
The shared ~/.claude/skills home renders as CLAUDE, the only Claude seat.

Usage:
    python3 scripts/install-fleet-skills.py              # repo trees AND tool homes
    python3 scripts/install-fleet-skills.py --repo-only  # repo trees only
    python3 scripts/install-fleet-skills.py --home-only  # tool homes only
    python3 scripts/install-fleet-skills.py --home-only --skill fleet-recall --skill session-start --skill closeout

--repo-only re-renders everything tracked or catalogued inside this checkout
(skills/, docs/fleet-skills zips, .claude/.cursor/.grok skills, by-seat) and
writes nothing under the home directory: no tool-home skill dirs and no fx
scan-tree description folding.  Use it from a lane after editing the canonical
pack, so a session started in this repo loads the same text the pack says.

--home-only is the inverse: it writes tool homes that already exist and does
not re-render the checkout.  The reconciler uses it so a host apply cannot
dirty the git tree it was launched from.

--skill NAME limits writes to the named skills (repeatable).  A selected refresh
never purges retired or disallowed skills, copies always-on rules, or rewrites
unrelated descriptions; the ordinary full install keeps its existing cleanup.
"""

from __future__ import annotations

import argparse
import os
import shutil
import zipfile

from fleet_skill_identity import (
    NEVER_INSTALL,
    catalog_seats,
    catalog_skill_names,
    platform_installs,
    repo_platform_copies,
    rewrite_skill_tree,
    skill_allowed_for_seat,
    specialize_from_monet,
    specialize_universal,
    tool_home_exists,
)

FX_SCAN_ROOTS = (
    "~/.fx/skills",
    "~/.config/opencode/skills",
    "~/.codex/skills",
    "~/.claude/skills",
    "~/.agents/skills",
    "~/.claw/skills",
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS_SKILLS = os.path.join(REPO_ROOT, "docs", "fleet-skills")
ROOT_SKILLS = os.path.join(REPO_ROOT, "skills")
BY_SEAT = os.path.join(DOCS_SKILLS, "by-seat")

# Repo-tracked always-on rule files, grouped by the tool home that reads them.  These
# are not skills: a platform reads them directly out of its rules directory, so nothing
# else carries them from the repo to the machine.  Without this step they drift
# silently (the sentence-gap rule sat stale on disk for a month while the repo
# copy was already correct), and a seat reads the stale copy.
#
# The tool home is the gate, not a detail.  tool_home_exists() reads that home to
# decide whether the tool is installed at all, so creating an empty one here would
# flip the next run's answer and hand a host a tool it never had.
ALWAYS_ON_RULE_FILES = {
    "~/.cursor": {
        ".cursor/rules/sentence-gap.mdc": "~/.cursor/rules/sentence-gap.mdc",
        ".cursor/rules/fleet-recall.mdc": "~/.cursor/rules/fleet-recall.mdc",
    },
}


def _write_skill(path: str, body: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)


def _install_always_on_rules() -> list[str]:
    """Copy the repo-tracked always-on rule files into the tool homes that read them.

    Copied verbatim: a rule file is platform-specific by construction, so it is
    never seat-specialized the way a skill pack is.

    A tool home that does not exist yet is left alone.  tool_home_exists() reads
    that home to decide whether the tool is installed on this host, so creating
    one here would make the next run install into a tool this host never had.
    """
    written: list[str] = []
    for home, rules in ALWAYS_ON_RULE_FILES.items():
        # tool_home_exists() reads the platform home, which is the parent of the
        # skills directory the seat packs install into.
        if not tool_home_exists(os.path.join(os.path.expanduser(home), "skills")):
            continue
        for src_rel, dest_rel in rules.items():
            src = os.path.join(REPO_ROOT, src_rel)
            if not os.path.isfile(src):
                continue
            dest = os.path.expanduser(dest_rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(src, "rb") as f:
                payload = f.read()
            if os.path.isfile(dest):
                with open(dest, "rb") as f:
                    if f.read() == payload:
                        written.append(dest_rel)
                        continue
            tmp = dest + ".tmp"
            with open(tmp, "wb") as f:
                f.write(payload)
            os.replace(tmp, dest)
            written.append(dest_rel)
    return written


def _zip_matches(zip_path: str, arcname: str, md_path: str) -> bool:
    """True when zip_path already holds exactly arcname with md_path's bytes."""
    if not os.path.isfile(zip_path):
        return False
    try:
        with zipfile.ZipFile(zip_path) as zf:
            if zf.namelist() != [arcname]:
                return False
            with open(md_path, "rb") as f:
                return zf.read(arcname) == f.read()
    except (OSError, zipfile.BadZipFile):
        return False


def _zip_skill(zip_path: str, skill_name: str, md_path: str) -> bool:
    """Write the pack zip.  Skip an identical one: a rewrite only changes the
    stored mtime, which churns tracked binaries for no content change."""
    arcname = os.path.join(skill_name, "SKILL.md")
    if _zip_matches(zip_path, arcname, md_path):
        return False
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(md_path, arcname=arcname)
    return True


def _purge_retired(dest_base: str) -> None:
    """Delete the skills that must not live in dest_base."""
    if not dest_base or not os.path.isdir(dest_base):
        return
    for name in sorted(NEVER_INSTALL):
        path = os.path.join(dest_base, name)
        if os.path.isdir(path):
            shutil.rmtree(path)
        zip_path = os.path.join(dest_base, f"{name}.zip")
        if os.path.isfile(zip_path):
            os.remove(zip_path)


def _install_skill_set(
    dest_base: str, sources: dict[str, str], seat, *, zip_each: bool = False, cleanup: bool = True
) -> list[str]:
    written: list[str] = []
    os.makedirs(dest_base, exist_ok=True)
    if cleanup:
        _purge_retired(dest_base)
    for name, monet_src in sources.items():
        if not skill_allowed_for_seat(name, seat):
            if not cleanup:
                continue
            leftover = os.path.join(dest_base, name)
            if os.path.isdir(leftover):
                shutil.rmtree(leftover)
            leftover_zip = os.path.join(dest_base, f"{name}.zip")
            if os.path.isfile(leftover_zip):
                os.remove(leftover_zip)
            continue
        rendered = specialize_from_monet(monet_src, seat, skill_name=name)
        md_path = os.path.join(dest_base, name, "SKILL.md")
        _write_skill(md_path, rendered)
        written.append(name)
        if zip_each:
            _zip_skill(os.path.join(dest_base, f"{name}.zip"), name, md_path)
    return written


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--repo-only",
        action="store_true",
        help="re-render only trees inside this checkout; never write the home directory",
    )
    parser.add_argument(
        "--home-only",
        action="store_true",
        help="write tool homes that already exist; do not re-render this checkout",
    )
    parser.add_argument(
        "--skill",
        action="append",
        default=[],
        metavar="NAME",
        help="refresh only this skill (repeatable); skip all unrelated cleanup and rule writes",
    )
    args = parser.parse_args(argv)
    if args.repo_only and args.home_only:
        parser.error("--home-only and --repo-only cannot be combined")

    skill_names = catalog_skill_names(DOCS_SKILLS)
    selected = set(args.skill)
    unknown = selected - set(skill_names)
    if unknown:
        parser.error("unknown or retired skill: " + ", ".join(sorted(unknown)))
    if selected:
        skill_names = [name for name in skill_names if name in selected]
    print(f"Found {len(skill_names)} installable fleet skills in {DOCS_SKILLS}:")
    for name in skill_names:
        print(f"  - {name}")
    skipped = sorted(NEVER_INSTALL)
    if skipped:
        print("Omitted from every seat (never install):")
        for name in skipped:
            print(f"  - {name}")

    sources: dict[str, str] = {}
    for name in skill_names:
        src_md = os.path.join(DOCS_SKILLS, name, "SKILL.md")
        if not os.path.isfile(src_md):
            continue
        with open(src_md, encoding="utf-8") as f:
            sources[name] = f.read()

    if not args.home_only:
        os.makedirs(ROOT_SKILLS, exist_ok=True)
        os.makedirs(BY_SEAT, exist_ok=True)
        if not selected:
            _purge_retired(DOCS_SKILLS)
            _purge_retired(ROOT_SKILLS)
        for name, body in sources.items():
            src_md = os.path.join(DOCS_SKILLS, name, "SKILL.md")
            root_dest = os.path.join(ROOT_SKILLS, name)
            os.makedirs(root_dest, exist_ok=True)
            universal = specialize_universal(body, skill_name=name)
            _write_skill(os.path.join(root_dest, "SKILL.md"), universal)
            _zip_skill(os.path.join(DOCS_SKILLS, f"{name}.zip"), name, src_md)

        print("\nRepo-tracked platform copies:")
        for dest, seat in repo_platform_copies(REPO_ROOT):
            written = _install_skill_set(dest, sources, seat, cleanup=not selected)
            print(f"  {seat.tag:12}  {dest}  ({len(written)} skills)")

        print("\nUpload packs: docs/fleet-skills/by-seat/<seat>/")
        for seat in catalog_seats():
            #  catalog_seats() leaves out the retired seats (AFC-978):  a seat that takes no work
            #  gets no upload pack, so no stale copy can sit under a folder nobody reads.
            key = seat.seat_key or seat.tag.lower()
            seat_root = os.path.join(BY_SEAT, key)
            written = _install_skill_set(
                seat_root, sources, seat, zip_each=True, cleanup=not selected
            )
            print(f"  {seat.tag:12}  {seat.seat_key}  ({len(written)} skills)")

    if args.repo_only:
        print("\nHome-dir installs: skipped (--repo-only)")
        return

    print("\nHome-dir installs:")
    for dest, seat in platform_installs():
        if not tool_home_exists(dest):
            print(f"  {seat.tag:12}  skip (no tool home)  {dest}")
            continue
        written = _install_skill_set(dest, sources, seat, cleanup=not selected)
        print(f"  {seat.tag:12}  {dest}  ({len(written)} skills)")

    if selected:
        print("\nSelected refresh: skipped unrelated rules, cleanup and description rewrites")
        return

    rules = _install_always_on_rules()
    print(f"  {'':12}  always-on rule files  ({len(rules)} rules)")

    print("\nFolded quoted descriptions in fx-scanned trees:")
    for raw in FX_SCAN_ROOTS:
        path = os.path.expanduser(raw)
        n = rewrite_skill_tree(path)
        print(f"  {path}: {n} file(s)")


if __name__ == "__main__":
    main()
