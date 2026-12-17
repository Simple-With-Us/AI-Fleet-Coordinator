"""``skills`` checks:  the skill names installed in a platform's skills directory.

The check type is ``SKILLS_INSTALLED``.  The target is the skills directory and the
expected skill names are ``rule.expected.names``.  A skill counts as installed when
the target directory holds an entry with that name, whether that entry is a directory
(the usual shape, one directory per skill) or a file.  A file named ``<name>.md``
also counts as the skill ``<name>``.

Names are listed, not opened.  The one exception is the seat stamp:  when
``session-start/SKILL.md`` is present, the check reads only the banner region and
returns the tag in ``This install is for `TAG```, never any other file text.  A
stamp that names a different seat than the rule is drift.  That is how Muster
catches a harness whose skill directory was rendered for someone else.

A rule with no ``expected.names`` is a presence check:  the directory must be there,
and the names it holds are reported.

Stdlib only, and Python 3.9 safe, matching ``fleet_knobs``.
"""

from __future__ import annotations

import os
import re

from .checks import CheckContext, CheckError, build_result, expand_target
from .types import (
    CheckResult,
    CheckState,
    CheckType,
    ObservedState,
    ProofLevel,
    ReasonCode,
    Rule,
)

__all__ = ["CHECKS"]

# The banner line the renderer writes.  The tag is the only text this check keeps.
_STAMP_RE = re.compile(r"This install is for `([A-Z][A-Z0-9-]*)`")


def installed_names(directory: str) -> tuple[str, ...]:
    """The skill names a directory holds, sorted.

    A directory entry counts under its own name, and a ``.md`` file also counts under
    its stem.  Dot files are not skills and are left out.
    """
    found: set[str] = set()
    for entry in os.listdir(directory):
        if entry.startswith("."):
            continue
        found.add(entry)
        if entry.endswith(".md"):
            found.add(entry[: -len(".md")])
    return tuple(sorted(found))


def session_start_stamp(directory: str) -> str | None:
    """The seat tag in session-start's banner.

    ``None`` when the file is absent.  ``""`` when the file is there and has no
    stamp.  ``"unreadable"`` when the banner region cannot be read.  A tag is
    the only other return, so a result never carries skill text.
    """
    path = os.path.join(directory, "session-start", "SKILL.md")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            head = handle.read(4096)
    except (OSError, UnicodeDecodeError):
        return "unreadable"
    banner = "\n".join(head.splitlines()[:40])
    match = _STAMP_RE.search(banner)
    if match is None:
        return ""
    return match.group(1)


def stamp_problem(directory: str, target: str, seat: str) -> str:
    """A drift sentence when the installed stamp is not this seat's, else ''."""
    if not seat:
        return ""
    stamp = session_start_stamp(directory)
    if stamp is None:
        return ""
    if stamp == "unreadable":
        return "session-start in %s cannot be read for its seat stamp." % target
    if stamp == "":
        return "session-start in %s has no seat stamp." % target
    if stamp != seat:
        return "session-start in %s is stamped for %s, not %s." % (target, stamp, seat)
    return ""


def check_skills_installed(rule: Rule, platform: str, ctx: CheckContext) -> CheckResult:
    """Check that the expected skills are installed in a platform's skills directory."""
    target = rule.check.target
    try:
        path = expand_target(target, ctx.home)
    except CheckError as exc:
        return build_result(
            rule,
            platform,
            CheckState.MISSING,
            str(exc),
            ReasonCode.MISSING,
            ObservedState(present=False),
            ctx,
        )

    if not os.path.exists(path):
        if rule.expected.present is False:
            return build_result(
                rule,
                platform,
                CheckState.PASS,
                "The skills directory %s is absent, as the rule expects." % target,
                ReasonCode.OK,
                ObservedState(present=False),
                ctx,
                proof_level_achieved=ProofLevel.L0,
            )
        return build_result(
            rule,
            platform,
            CheckState.MISSING,
            "The skills directory %s is missing." % target,
            ReasonCode.MISSING,
            ObservedState(present=False),
            ctx,
        )

    if not os.path.isdir(path):
        return build_result(
            rule,
            platform,
            CheckState.UNKNOWN,
            "The skills target %s is not a directory." % target,
            ReasonCode.ERROR,
            ObservedState(present=None),
            ctx,
        )

    try:
        names = installed_names(path)
    except OSError as exc:
        return build_result(
            rule,
            platform,
            CheckState.UNKNOWN,
            "The skills directory %s cannot be read:  %s"
            % (target, exc.strerror or "unknown error"),
            ReasonCode.ERROR,
            ObservedState(present=None),
            ctx,
        )

    expected_names = tuple(rule.expected.names)
    present = set(names)
    matched = sorted(name for name in expected_names if name in present)
    missing = [name for name in expected_names if name not in present]
    others = len([name for name in names if name not in set(expected_names)])

    if rule.expected.present is False:
        return build_result(
            rule,
            platform,
            CheckState.DRIFT,
            "The skills directory %s exists, which the rule says must be absent." % target,
            ReasonCode.DRIFT,
            ObservedState(present=True, names=tuple(matched)),
            ctx,
        )

    observed = ObservedState(present=True, names=tuple(matched))
    problem = stamp_problem(path, target, rule.seat)

    if missing:
        reason = "The skill %s is not installed in %s." % (
            ", ".join(repr(name) for name in missing),
            target,
        )
        if problem:
            reason = "%s  %s" % (reason, problem)
        return build_result(
            rule,
            platform,
            CheckState.DRIFT,
            reason,
            ReasonCode.DRIFT,
            observed,
            ctx,
        )

    if problem:
        return build_result(
            rule,
            platform,
            CheckState.DRIFT,
            problem,
            ReasonCode.DRIFT,
            observed,
            ctx,
        )

    if not expected_names:
        return build_result(
            rule,
            platform,
            CheckState.PASS,
            "The skills directory %s is present and holds %d skill." % (target, len(names)),
            ReasonCode.OK,
            observed,
            ctx,
            proof_level_achieved=ProofLevel.L0,
        )

    reason = "The skill %s is installed in %s." % (
        ", ".join(repr(name) for name in matched),
        target,
    )
    if others:
        if others == 1:
            reason += "  One other skill is installed there."
        else:
            reason += "  %d other skills are installed there." % others
    return build_result(
        rule,
        platform,
        CheckState.PASS,
        reason,
        ReasonCode.OK,
        observed,
        ctx,
        proof_level_achieved=ProofLevel.L0,
    )


CHECKS = {
    CheckType.SKILLS_INSTALLED: check_skills_installed,
}
