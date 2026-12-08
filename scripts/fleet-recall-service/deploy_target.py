#!/usr/bin/env python3
"""Resolve the fleet-recall deploy target from operator-held sources.

The Coolify project id and the server id are private deployment inventory: the
operator keeps them in their own store on that Mac, and this repository must not
carry them.  This helper resolves both from the operator environment first and
from the local deployment inventory second, and raises a named error that names
the missing value when neither carries it.

Sources, in order:

1. The operator environment: RECALL_COOLIFY_PROJECT_ID and RECALL_COOLIFY_SERVER_ID.
2. The local deployment inventory: RECALL_DEPLOY_INVENTORY, else the first of
   DEFAULT_INVENTORY_PATHS that exists.  A JSON object, a "key = value" file and
   a labelled inventory row are all read, because the operator keeps this
   inventory in whichever shape suits the host.

Accepted key spellings in the inventory:

  project:  coolify_project_id, coolify_project_uuid, project_id
  server:   coolify_server_id,  coolify_server_uuid,  server_id

Two rules keep a wrong value from reaching the Coolify UI.  A labelled row counts
only when its own label names the Coolify project or the Coolify server, so an
app row never stands in for either.  When the inventory holds more than one
candidate for a value the helper refuses to pick and raises DeployTargetError
naming that value, because a guessed target reaches the wrong host.

Nothing here talks to Coolify: the helper only resolves the identifiers an
operator then types into the Coolify UI.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

ENV_PROJECT_ID = "RECALL_COOLIFY_PROJECT_ID"
ENV_SERVER_ID = "RECALL_COOLIFY_SERVER_ID"
ENV_INVENTORY = "RECALL_DEPLOY_INVENTORY"

# The operator's own inventory on that Mac: first a file they keep for this
# service, then the private fleet inventory that carries the Coolify host rows.
DEFAULT_INVENTORY_PATHS = (
    "~/apps/recall-deploy-inventory.json",
    "~/Code/Fleet-OPS/ATTACK-MAP.md",
)

PROJECT_VALUE = "coolify_project_id"
SERVER_VALUE = "coolify_server_id"

PROJECT_KEYS = ("coolify_project_id", "coolify_project_uuid", "project_id")
SERVER_KEYS = ("coolify_server_id", "coolify_server_uuid", "server_id")

_KEY_LINE = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*[:=]\s*(.*?)\s*$")
_BACKTICKED = re.compile(r"`([^`]+)`")

# A label that names the Coolify project or the Coolify server, and nothing
# else: "Coolify **server** UUID", "coolify project id".  An app row says
# "Coolify ST app uuid", which this does not match.
_LABELLED = (
    (PROJECT_VALUE, re.compile(r"coolify\W{0,6}project\W{0,6}(?:id|uuid)", re.IGNORECASE)),
    (SERVER_VALUE, re.compile(r"coolify\W{0,6}server\W{0,6}(?:id|uuid)", re.IGNORECASE)),
)

ENV_FOR_VALUE = {
    PROJECT_VALUE: ENV_PROJECT_ID,
    SERVER_VALUE: ENV_SERVER_ID,
}


class DeployTargetError(RuntimeError):
    """A deploy identifier is missing, ambiguous, or unreadable.

    The error names the value it is about in its .value attribute and in its
    message, so a caller can tell an operator exactly which identifier to set.
    """

    def __init__(self, value: str, detail: str = "") -> None:
        self.value = value
        message = (
            "%s is not available: set %s in the operator environment, "
            "or record it in the deployment inventory" % (value, ENV_FOR_VALUE[value])
        )
        if detail:
            message = "%s (%s)" % (message, detail)
        super().__init__(message)


class DeployTargetInventoryError(RuntimeError):
    """The deployment inventory exists but cannot be read."""

    def __init__(self, detail: str) -> None:
        self.value = ""
        super().__init__("deployment inventory is not usable: %s" % detail)


@dataclass(frozen=True)
class DeployTarget:
    """The identifiers a Coolify deploy of the recall service needs."""

    project_id: str
    server_id: str


def _clean(raw: object) -> str:
    """Return a trimmed, unquoted value, or an empty string for nothing."""
    if raw is None:
        return ""
    text = str(raw).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1].strip()
    return text


def _label_candidates(line: str) -> dict[str, list[str]]:
    """Read labelled Coolify rows out of one line of an inventory file.

    Only a row whose own label cell names the Coolify project or the Coolify
    server counts, so an app row never stands in for either.
    """
    candidates: dict[str, list[str]] = {}
    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
    if not cells:
        return candidates
    label = cells[0]
    for value, pattern in _LABELLED:
        if not pattern.search(label):
            continue
        found = _BACKTICKED.findall(label)
        if not found and len(cells) > 1:
            found = _BACKTICKED.findall(cells[1])
        if found:
            candidates.setdefault(value, []).append(_clean(found[0]))
    return candidates


def load_inventory(path: Path) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Read one deployment inventory file.

    Returns the explicit key/value pairs and, separately, every labelled row
    candidate, so the caller can refuse to guess between candidates.  A JSON
    object is read as a JSON object; anything else is read as "key = value"
    lines and labelled rows, because the operator keeps this inventory in
    whichever shape suits the host.
    """
    text = Path(path).read_text(encoding="utf-8")
    stripped = text.strip()
    if stripped.startswith("{"):
        data = json.loads(stripped)
        if not isinstance(data, dict):
            raise DeployTargetInventoryError("inventory %s is not a JSON object" % path)
        values = dict((str(key).strip().lower(), _clean(value)) for key, value in data.items())
        return values, {}

    values: dict[str, str] = {}
    labelled: dict[str, list[str]] = {}
    for line in text.splitlines():
        candidate = line.strip()
        if not candidate or candidate.startswith("#"):
            continue
        match = _KEY_LINE.match(candidate)
        if match:
            values[match.group(1).lower()] = _clean(match.group(2))
        for key, found in _label_candidates(candidate).items():
            labelled.setdefault(key, []).extend(found)
    return values, labelled


def _first(values: Mapping[str, str], keys: Sequence[str]) -> str:
    for key in keys:
        value = _clean(values.get(key, ""))
        if value:
            return value
    return ""


def inventory_paths(env: Mapping[str, str], explicit: Sequence[Path] | None = None) -> list[Path]:
    """The inventory files to read, in order of preference."""
    if explicit is not None:
        return [Path(path).expanduser() for path in explicit]
    from_env = _clean(env.get(ENV_INVENTORY, ""))
    if from_env:
        return [Path(from_env).expanduser()]
    return [Path(path).expanduser() for path in DEFAULT_INVENTORY_PATHS]


def load_inventories(paths: Sequence[Path]) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Merge the readable inventory files into explicit values and candidates."""
    values: dict[str, str] = {}
    labelled: dict[str, list[str]] = {}
    for path in paths:
        try:
            file_values, file_labelled = load_inventory(path)
        except FileNotFoundError:
            continue
        except json.JSONDecodeError as exc:
            raise DeployTargetInventoryError("inventory %s is not readable JSON: %s" % (path, exc))
        except OSError as exc:
            raise DeployTargetInventoryError("inventory %s is not readable: %s" % (path, exc))
        for key, value in file_values.items():
            values.setdefault(key, value)
        for key, found in file_labelled.items():
            labelled.setdefault(key, []).extend(found)
    return values, labelled


def _lookup(
    value: str,
    env_value: str,
    keys: Sequence[str],
    explicit: Mapping[str, str],
    candidates: Sequence[str],
) -> tuple[str, list[str]]:
    """Find the value for one identifier and the distinct candidates behind it.

    Returns an empty value when no source carries it.  More than one candidate
    is returned as-is, so the caller can refuse to guess.
    """
    if env_value:
        return env_value, [env_value]
    from_keys = _first(explicit, keys)
    if from_keys:
        return from_keys, [from_keys]
    distinct: list[str] = []
    for candidate in candidates:
        if candidate and candidate not in distinct:
            distinct.append(candidate)
    if len(distinct) == 1:
        return distinct[0], distinct
    return "", distinct


def resolve_deploy_target(
    env: Mapping[str, str] | None = None,
    inventory_paths_arg: Sequence[Path] | None = None,
    inventory: Mapping[str, str] | None = None,
) -> DeployTarget:
    """Resolve the Coolify project id and the server id.

    The operator environment wins over the inventory.  When neither source
    carries a value, or the inventory is ambiguous, DeployTargetError names the
    value it is about.
    """
    environ: Mapping[str, str] = os.environ if env is None else env

    labelled: dict[str, list[str]] = {}
    if inventory is None:
        inventory, labelled = load_inventories(inventory_paths(environ, inventory_paths_arg))

    project_id, project_candidates = _lookup(
        PROJECT_VALUE,
        _clean(environ.get(ENV_PROJECT_ID, "")),
        PROJECT_KEYS,
        inventory,
        labelled.get(PROJECT_VALUE, []),
    )
    server_id, server_candidates = _lookup(
        SERVER_VALUE,
        _clean(environ.get(ENV_SERVER_ID, "")),
        SERVER_KEYS,
        inventory,
        labelled.get(SERVER_VALUE, []),
    )

    for value, candidates in (
        (PROJECT_VALUE, project_candidates),
        (SERVER_VALUE, server_candidates),
    ):
        if len(candidates) > 1:
            raise DeployTargetError(
                value,
                "the deployment inventory holds %d candidates for it; set %s to the one you mean"
                % (len(candidates), ENV_FOR_VALUE[value]),
            )

    missing: list[str] = []
    if not project_id:
        missing.append(PROJECT_VALUE)
    if not server_id:
        missing.append(SERVER_VALUE)
    if missing:
        detail = ""
        if len(missing) > 1:
            detail = "also missing: %s" % ", ".join(missing[1:])
        raise DeployTargetError(missing[0], detail)

    return DeployTarget(project_id=project_id, server_id=server_id)


def main(argv: Sequence[str] | None = None) -> int:
    """Print the resolved identifiers for an operator to use in the Coolify UI."""
    args: list[str] = list(sys.argv[1:] if argv is None else argv)
    explicit: list[Path] | None = None
    as_json = False
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--inventory" and index + 1 < len(args):
            explicit = [Path(args[index + 1]).expanduser()]
            index += 2
            continue
        if arg.startswith("--inventory="):
            explicit = [Path(arg.split("=", 1)[1]).expanduser()]
            index += 1
            continue
        if arg == "--json":
            as_json = True
            index += 1
            continue
        sys.stderr.write("usage: deploy_target.py [--inventory PATH] [--json]\n")
        return 2

    try:
        target = resolve_deploy_target(inventory_paths_arg=explicit)
    except (DeployTargetError, DeployTargetInventoryError) as exc:
        sys.stderr.write("deploy target unresolved: %s\n" % exc)
        return 2

    if as_json:
        print(
            json.dumps(
                {"coolify_project_id": target.project_id, "coolify_server_id": target.server_id}
            )
        )
    else:
        print("coolify_project_id = %s" % target.project_id)
        print("coolify_server_id = %s" % target.server_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
