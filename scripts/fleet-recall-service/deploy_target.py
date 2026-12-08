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

Three rules keep a wrong value from reaching the Coolify UI.  A labelled row
counts only when its own label names the Coolify project or the Coolify server,
so an app row never stands in for either.  Every candidate for a value has to
agree: a second spelling of the key, a second inventory file, or a labelled row
that disagrees is ambiguity, and the helper raises DeployTargetError naming that
value rather than picking one.  A JSON inventory has to hold text keys and
scalar values, because a nested object or an array is not an identifier.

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
# Only the first one that exists is read, so a later file never holds up a
# target the earlier one already carries.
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

# A JSON value is only usable as an identifier when it is a scalar.  A bool is
# a scalar in Python but never an identifier, so it is refused too.
_SCALAR = (str, int, float)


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


def load_inventory(path: Path) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Read one deployment inventory file.

    Returns the explicit key/value pairs and, separately, every labelled row
    candidate, each as the list of values found for it, so the caller can
    refuse to guess between candidates.  A JSON object is read as a JSON
    object; anything else is read as "key = value" lines and labelled rows,
    because the operator keeps this inventory in whichever shape suits the host.
    """
    text = Path(path).read_text(encoding="utf-8")
    stripped = text.strip()
    if stripped.startswith("{"):
        return _load_json_inventory(path, stripped)

    values: dict[str, list[str]] = {}
    labelled: dict[str, list[str]] = {}
    for line in text.splitlines():
        candidate = line.strip()
        if not candidate or candidate.startswith("#"):
            continue
        match = _KEY_LINE.match(candidate)
        if match:
            value = _clean(match.group(2))
            if value:
                values.setdefault(match.group(1).lower(), []).append(value)
        for key, found in _label_candidates(candidate).items():
            labelled.setdefault(key, []).extend(found)
    return values, labelled


def _load_json_inventory(
    path: Path, stripped: str
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Read a JSON inventory, refusing a shape that cannot hold an identifier.

    A nested object, an array or a boolean is not an identifier, so the
    inventory is refused at the boundary instead of being turned into text.
    """
    data = json.loads(stripped)
    if not isinstance(data, dict):
        raise DeployTargetInventoryError("inventory %s is not a JSON object" % path)
    values: dict[str, list[str]] = {}
    for key, value in data.items():
        if not isinstance(key, str):
            raise DeployTargetInventoryError("inventory %s has a non-text key" % path)
        if isinstance(value, bool) or not isinstance(value, _SCALAR):
            raise DeployTargetInventoryError(
                "inventory %s holds a %s for %s; an identifier is text"
                % (path, type(value).__name__, key)
            )
        cleaned = _clean(value)
        if cleaned:
            values.setdefault(key.strip().lower(), []).append(cleaned)
    return values, {}


def inventory_paths(env: Mapping[str, str], explicit: Sequence[Path] | None = None) -> list[Path]:
    """The inventory files to read, in order of preference.

    Without an explicit path the operator environment names one file, and
    otherwise only the first default file that exists is read: a later default
    never holds up a target the earlier one already carries.
    """
    if explicit is not None:
        return [Path(path).expanduser() for path in explicit]
    from_env = _clean(env.get(ENV_INVENTORY, ""))
    if from_env:
        return [Path(from_env).expanduser()]
    for path in DEFAULT_INVENTORY_PATHS:
        candidate = Path(path).expanduser()
        if candidate.exists():
            return [candidate]
    return []


def load_inventories(paths: Sequence[Path]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Merge the readable inventory files into values and candidates."""
    values: dict[str, list[str]] = {}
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
        for key, found in file_values.items():
            values.setdefault(key, []).extend(found)
        for key, found in file_labelled.items():
            labelled.setdefault(key, []).extend(found)
    return values, labelled


def _candidates_for(
    value: str,
    keys: Sequence[str],
    values: Mapping[str, list[str]],
    labelled: Mapping[str, list[str]],
) -> list[str]:
    """Every distinct candidate the inventory holds for one identifier.

    The key spellings and the labelled rows are pooled, because each of them
    states the same identifier and a disagreement between them is ambiguity.
    """
    distinct: list[str] = []
    for key in keys:
        for candidate in values.get(key, []):
            if candidate and candidate not in distinct:
                distinct.append(candidate)
    for candidate in labelled.get(value, []):
        if candidate and candidate not in distinct:
            distinct.append(candidate)
    return distinct


def resolve_deploy_target(
    env: Mapping[str, str] | None = None,
    inventory_paths_arg: Sequence[Path] | None = None,
    inventory: Mapping[str, str] | None = None,
) -> DeployTarget:
    """Resolve the Coolify project id and the server id.

    The operator environment wins over the inventory.  When the inventory holds
    more than one candidate for a value it is ambiguous, and DeployTargetError
    names the value it is about.  When neither source carries a value,
    DeployTargetError names the value that is missing.
    """
    environ: Mapping[str, str] = os.environ if env is None else env

    if inventory is None:
        values, labelled = load_inventories(inventory_paths(environ, inventory_paths_arg))
    else:
        values = {}
        for key, value in inventory.items():
            cleaned = _clean(value)
            if cleaned:
                values.setdefault(str(key).strip().lower(), []).append(cleaned)
        labelled = {}

    resolved: dict[str, str] = {}
    for value, keys in ((PROJECT_VALUE, PROJECT_KEYS), (SERVER_VALUE, SERVER_KEYS)):
        from_env = _clean(environ.get(ENV_FOR_VALUE[value], ""))
        if from_env:
            resolved[value] = from_env
            continue
        candidates = _candidates_for(value, keys, values, labelled)
        if len(candidates) > 1:
            raise DeployTargetError(
                value,
                "the deployment inventory holds %d candidates for it; set %s to the one you mean"
                % (len(candidates), ENV_FOR_VALUE[value]),
            )
        resolved[value] = candidates[0] if candidates else ""

    missing: list[str] = []
    if not resolved[PROJECT_VALUE]:
        missing.append(PROJECT_VALUE)
    if not resolved[SERVER_VALUE]:
        missing.append(SERVER_VALUE)
    if missing:
        detail = ""
        if len(missing) > 1:
            detail = "also missing: %s" % ", ".join(missing[1:])
        raise DeployTargetError(missing[0], detail)

    return DeployTarget(project_id=resolved[PROJECT_VALUE], server_id=resolved[SERVER_VALUE])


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
