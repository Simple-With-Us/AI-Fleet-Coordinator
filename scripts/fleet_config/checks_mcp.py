"""``mcp`` checks:  the MCP server names a platform's config file holds.

The check type is ``MCP_SERVERS_REGISTERED``.  The target is the platform's MCP config
file and the expected server names are ``rule.expected.names``.  The names are
identifiers only;  nothing here reads a command, an argument or an environment block.

The config shapes that are read, all of them as they are written by the fleet's own
installers:

  * ``mcpServers`` at the top level (Claude, Kimi, Copilot, Muse, MiniMax, Cursor and
    Antigravity);
  * ``mcp.servers`` at the top level (OpenCode);
  * ``mcp`` at the top level, one key per server (Fx);
  * ``mcp_servers`` at the top level (the TOML config of Codex and Grok).

A file that holds none of these shapes is not a file this check can read, so it comes
back as unparseable rather than as a pass.

A rule with no ``expected.names`` is a presence check:  the config file must be there
and must hold an MCP section, and the names it holds are reported.

``fleet-recall`` is the local corpus server.  Where a seat's assigned connection is installed
under the home (``<home>/.local/libexec/<seat>-simple-tools``, the launcher that serves the five
recall tools on the hosted Fleet Tools connection with the seat's own bearer), the fleet
installer registers no local ``fleet-recall`` for that seat:  the server finds the seat and its
bearer file and then has no route to the corpus.  So a rule that expects ``fleet-recall`` and
does not find it passes on such a host, and says why.  The rule still drifts for any other
missing name, and for ``fleet-recall`` on a host without that connection.

Stdlib only, and Python 3.9 safe, matching ``fleet_knobs``.
"""

from __future__ import annotations

import os
from typing import Any

from .checks import CheckContext, CheckError, build_result, expand_target
from .checks_hooks import read_config_document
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

# The server a seat's assigned connection serves where that connection is installed, and where the
# launcher lives.  Both mirror ``fleet_lanes.install_mcp``, which this package never imports;  the
# parity test in test_checks.py fails when the two differ.
SERVED_BY_ASSIGNED = "fleet-recall"
ASSIGNED_LAUNCHER_DIR = (".local", "libexec")
ASSIGNED_LAUNCHER_SUFFIX = "-simple-tools"


def assigned_launcher_installed(home: os.PathLike[str], seat: str) -> bool:
    """True when the seat's assigned stdio launcher is installed under ``home``.

    Only the presence of the file is read, never its content.  A rule with no seat has no
    assigned connection, so the answer is False there.
    """
    tag = (seat or "").strip().lower()
    if not tag:
        return False
    path = os.path.join(os.fspath(home), *ASSIGNED_LAUNCHER_DIR, tag + ASSIGNED_LAUNCHER_SUFFIX)
    return os.path.isfile(path)


def _looks_like_server(value: object) -> bool:
    """A v1 OpenCode sibling is a server entry, not an arbitrary object under ``mcp``."""
    return isinstance(value, dict) and any(key in value for key in ("command", "type", "url"))


def server_names(document: dict[str, Any]) -> tuple[str, ...] | None:
    """The MCP server names a config document holds, sorted, or None when it holds none.

    None means the document is not an MCP config this reader understands, which is not
    the same as a document with no servers:  an empty ``mcpServers`` object is a
    readable config with no servers.
    """
    found: list[str] = []
    for key in ("mcpServers", "mcp_servers"):
        value = document.get(key)
        if isinstance(value, dict):
            found.extend(name for name in value.keys() if isinstance(name, str))
    mcp = document.get("mcp")
    if isinstance(mcp, dict):
        servers = mcp.get("servers")
        if isinstance(servers, dict):
            found.extend(name for name in servers.keys() if isinstance(name, str))
            # OpenCode keeps assigned connections as v1 siblings (mcp.<name>) beside a v2
            # mcp.servers object.  Reading only `servers` hides those connections.
            found.extend(
                name
                for name, value in mcp.items()
                if name != "servers" and isinstance(name, str) and _looks_like_server(value)
            )
        else:
            found.extend(name for name in mcp.keys() if isinstance(name, str))
    if not found and not any(
        isinstance(document.get(key), dict) for key in ("mcpServers", "mcp_servers", "mcp")
    ):
        return None
    return tuple(sorted(set(found)))


def check_mcp_servers_registered(rule: Rule, platform: str, ctx: CheckContext) -> CheckResult:
    """Check that the expected MCP servers are registered in a platform's config file."""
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
                "The MCP config file %s is absent, as the rule expects." % target,
                ReasonCode.OK,
                ObservedState(present=False),
                ctx,
                proof_level_achieved=ProofLevel.L0,
            )
        return build_result(
            rule,
            platform,
            CheckState.MISSING,
            "The MCP config file %s is missing." % target,
            ReasonCode.MISSING,
            ObservedState(present=False),
            ctx,
        )

    if not os.path.isfile(path):
        return build_result(
            rule,
            platform,
            CheckState.UNKNOWN,
            "The MCP config target %s is not a regular file." % target,
            ReasonCode.ERROR,
            ObservedState(present=None),
            ctx,
        )

    try:
        document = read_config_document(path)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return build_result(
            rule,
            platform,
            CheckState.UNKNOWN,
            "The MCP config file %s cannot be read:  %s" % (target, exc),
            ReasonCode.UNPARSEABLE,
            ObservedState(present=None),
            ctx,
        )

    names = server_names(document)
    if names is None:
        return build_result(
            rule,
            platform,
            CheckState.UNKNOWN,
            "The MCP config file %s holds no MCP server section this reader understands." % target,
            ReasonCode.UNPARSEABLE,
            ObservedState(present=None),
            ctx,
        )

    expected_names = tuple(rule.expected.names)
    present = {name for name in names}
    matched = sorted(name for name in expected_names if name in present)
    # A missing fleet-recall that the seat's assigned connection serves on this host is not drift.
    served = [
        name
        for name in expected_names
        if name not in present
        and name == SERVED_BY_ASSIGNED
        and assigned_launcher_installed(ctx.home, rule.seat)
    ]
    missing = [name for name in expected_names if name not in present and name not in served]
    others = len([name for name in names if name not in set(expected_names)])

    if rule.expected.present is False:
        if names:
            return build_result(
                rule,
                platform,
                CheckState.DRIFT,
                "The MCP config file %s registers %d server, which the rule says must be absent."
                % (target, len(names)),
                ReasonCode.DRIFT,
                ObservedState(present=True, names=tuple(sorted(names))),
                ctx,
            )
        return build_result(
            rule,
            platform,
            CheckState.PASS,
            "The MCP config file %s registers no server, as the rule expects." % target,
            ReasonCode.OK,
            ObservedState(present=True, names=()),
            ctx,
            proof_level_achieved=ProofLevel.L0,
        )

    observed = ObservedState(present=True, names=tuple(matched))

    if missing:
        return build_result(
            rule,
            platform,
            CheckState.DRIFT,
            "The MCP server %s is not registered in %s."
            % (", ".join(repr(name) for name in missing), target),
            ReasonCode.DRIFT,
            observed,
            ctx,
        )

    if not expected_names:
        return build_result(
            rule,
            platform,
            CheckState.PASS,
            "The MCP config file %s is present and holds %d server." % (target, len(names)),
            ReasonCode.OK,
            observed,
            ctx,
            proof_level_achieved=ProofLevel.L0,
        )

    reason = "The MCP server %s is registered in %s." % (
        ", ".join(repr(name) for name in matched),
        target,
    )
    if served:
        # Every expected server is registered, or served by the seat's assigned connection.
        if matched:
            reason = (
                "The MCP server %s is registered in %s, and %s is served there by the seat's assigned "
                "connection, so the local server is not registered"
                % (
                    ", ".join(repr(name) for name in matched),
                    target,
                    ", ".join(repr(name) for name in served),
                )
            )
        else:
            reason = (
                "The MCP server %s is served in %s by the seat's assigned connection, so the local "
                "server is not registered there"
                % (", ".join(repr(name) for name in served), target)
            )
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
    if others:
        if others == 1:
            reason += "  One other server is registered there."
        else:
            reason += "  %d other servers are registered there." % others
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
    CheckType.MCP_SERVERS_REGISTERED: check_mcp_servers_registered,
}
