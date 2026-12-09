#!/usr/bin/env python3
"""Resolve the fleet-recall service endpoints from operator-held sources.

The Qdrant and TEI endpoints of the fleet-recall backend sit on a private mesh
address that this repository must not carry.  This helper resolves that address
from the operator environment first and from the local deployment inventory
second, and raises a named error that names the missing value when neither
carries it.

Sources, in order:

1. The operator environment: RECALL_QDRANT_URL and RECALL_TEI_URL.
2. The local deployment inventory: RECALL_DEPLOY_INVENTORY, else the first of
   DEFAULT_INVENTORY_PATHS that exists.  A JSON object, a "key = value" file and
   a labelled inventory row are all read, because the operator keeps this
   inventory in whichever shape suits the host.

Accepted key spellings in the inventory:

  host:   recall_host, mesh_host, tailscale_ip
  urls:   recall_qdrant_url, qdrant_url, recall_tei_url, tei_url

A labelled row counts only when its own label cell names the mesh host, so an
unrelated row never stands in for it.  Every candidate for a value has to
agree: a second spelling of the key, a second inventory file, or a labelled row
that disagrees is ambiguity, and the helper raises DeployEndpointError naming
that value rather than picking one.  The two service URLs have to name the same
host, because both services run on it.

Nothing here talks to the network: the helper only resolves the endpoints an
operator then hands to a client, a compose file or a tunnel.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.parse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

ENV_QDRANT_URL = "RECALL_QDRANT_URL"
ENV_TEI_URL = "RECALL_TEI_URL"
ENV_INVENTORY = "RECALL_DEPLOY_INVENTORY"

# The operator's own inventory on that Mac: first a file they keep for this
# service, then the private fleet inventory that carries the mesh host rows.
# Only the first one that exists is read, so a later file never holds up a
# target the earlier one already carries.
DEFAULT_INVENTORY_PATHS = (
    "~/apps/recall-deploy-inventory.json",
    "~/Code/Fleet-OPS/ATTACK-MAP.md",
)

QDRANT_VALUE = "recall_qdrant_url"
TEI_VALUE = "recall_tei_url"
HOST_VALUE = "recall_host"

# The service ports the fleet-recall backend listens on.  They are not private
# inventory: they are the published ports of the Qdrant and TEI services.
QDRANT_PORT = 6333
TEI_PORT = 8081

ENV_FOR_VALUE = {
    QDRANT_VALUE: ENV_QDRANT_URL,
    TEI_VALUE: ENV_TEI_URL,
    HOST_VALUE: "%s or %s" % (ENV_QDRANT_URL, ENV_TEI_URL),
}

HOST_KEYS = ("recall_host", "mesh_host", "tailscale_ip")
QDRANT_URL_KEYS = ("recall_qdrant_url", "qdrant_url")
TEI_URL_KEYS = ("recall_tei_url", "tei_url")

_KEY_LINE = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*[:=]\s*(.*?)\s*$")
_BACKTICKED = re.compile(r"`([^`]+)`")
_IPV4 = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
# A label that names the mesh host, and nothing else: "Tailscale IP", "Mesh
# address".  A row about an app, a port or a device never stands in for it.
_LABELLED = re.compile(
    r"tailscale\s+ip|mesh\s+ip|mesh\s+address|tailscale\s+address",
    re.IGNORECASE,
)
_HOSTISH = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$")

# A JSON value is only usable as a host when it is a scalar.  A bool is a
# scalar in Python but never a host, so it is refused too.
_SCALAR = (str, int, float)


class DeployEndpointError(RuntimeError):
    """A recall endpoint is missing, ambiguous, or unreadable.

    The error names the value it is about in its .value attribute and in its
    message, so a caller can tell an operator exactly which value to set.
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


class DeployEndpointInventoryError(RuntimeError):
    """The deployment inventory exists but cannot be read."""

    def __init__(self, detail: str) -> None:
        self.value = ""
        super().__init__("deployment inventory is not usable: %s" % detail)


@dataclass(frozen=True)
class DeployEndpoint:
    """The endpoints the fleet-recall backend is reached at."""

    host: str
    qdrant_url: str
    tei_url: str


def _clean(raw: object) -> str:
    """Return a trimmed, unquoted value, or an empty string for nothing."""
    if raw is None:
        return ""
    text = str(raw).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1].strip()
    return text


def _host_of(url: str) -> str:
    """The host a URL names, or an empty string when it names none."""
    text = _clean(url)
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    return (parsed.hostname or "").strip()


def _normalize_url(value: str, default_port: int) -> str:
    """The URL with an explicit scheme and port, or an empty string."""
    text = _clean(value)
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    try:
        parsed = urllib.parse.urlsplit(text)
        port = parsed.port or default_port
    except ValueError:
        return ""
    host = (parsed.hostname or "").strip()
    if not host:
        return ""
    scheme = parsed.scheme if parsed.scheme in ("http", "https") else "http"
    literal = "[%s]" % host if ":" in host else host
    return "%s://%s:%d%s" % (scheme, literal, port, parsed.path or "")


def _labelled_row_hosts(line: str) -> list[str]:
    """Read the mesh host out of one labelled inventory row.

    Only a row whose own label cell names the mesh host counts, so an app row
    or a device row never stands in for it.  The value cell is read for an
    address literal first and for a host name second, because the value cell
    usually carries both.
    """
    hosts: list[str] = []
    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
    if len(cells) < 2:
        return hosts
    if not _LABELLED.search(cells[0]):
        return hosts
    value = cells[1]
    literal = _IPV4.search(value)
    if literal:
        return [literal.group(1)]
    for token in _BACKTICKED.findall(value):
        candidate = _clean(token)
        if candidate and _HOSTISH.match(candidate):
            hosts.append(candidate)
    return hosts


def load_inventory(path: Path) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Read one deployment inventory file.

    Returns the explicit key/value pairs and, separately, every labelled row
    candidate, each as the list of values found for it, so the caller can
    refuse to guess between candidates.  A JSON object is read as a JSON
    object; anything else is read as "key = value" lines and labelled rows,
    because the operator keeps this inventory in whichever shape suits the
    host.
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
        for host in _labelled_row_hosts(candidate):
            labelled.setdefault(HOST_VALUE, []).append(host)
    return values, labelled


def _load_json_inventory(
    path: Path, stripped: str
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Read a JSON inventory, refusing a shape that cannot hold a host.

    A nested object, an array or a boolean is not a host, so the inventory is
    refused at the boundary instead of being turned into text.
    """
    data = json.loads(stripped)
    if not isinstance(data, dict):
        raise DeployEndpointInventoryError("inventory %s is not a JSON object" % path)
    values: dict[str, list[str]] = {}
    for key, value in data.items():
        if not isinstance(key, str):
            raise DeployEndpointInventoryError("inventory %s has a non-text key" % path)
        if isinstance(value, bool) or not isinstance(value, _SCALAR):
            raise DeployEndpointInventoryError(
                "inventory %s holds a %s for %s; a host is text"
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
            raise DeployEndpointInventoryError(
                "inventory %s is not readable JSON: %s" % (path, exc)
            )
        except OSError as exc:
            raise DeployEndpointInventoryError("inventory %s is not readable: %s" % (path, exc))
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
    """Every distinct candidate the inventory holds for one value.

    The key spellings and the labelled rows are pooled, because each of them
    states the same value and a disagreement between them is ambiguity.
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


def _distinct(items: Sequence[str]) -> list[str]:
    """The distinct non-empty items, in order."""
    out: list[str] = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out


def resolve_endpoint(
    env: Mapping[str, str] | None = None,
    inventory_paths_arg: Sequence[Path] | None = None,
    inventory: Mapping[str, str] | None = None,
) -> DeployEndpoint:
    """Resolve the mesh host and the two service URLs behind it.

    The operator environment wins over the inventory.  Within one source every
    candidate has to agree: two candidates for a value, or two service URLs
    naming different hosts, are ambiguity, and DeployEndpointError names the
    value it is about.  When neither source carries the host,
    DeployEndpointError names the missing value.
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

    env_qdrant = _clean(environ.get(ENV_QDRANT_URL, ""))
    env_tei = _clean(environ.get(ENV_TEI_URL, ""))

    inv_qdrant = _distinct(_candidates_for(QDRANT_VALUE, QDRANT_URL_KEYS, values, labelled))
    inv_tei = _distinct(_candidates_for(TEI_VALUE, TEI_URL_KEYS, values, labelled))
    inv_host = _distinct(_candidates_for(HOST_VALUE, HOST_KEYS, values, labelled))

    for value, found in (
        (QDRANT_VALUE, inv_qdrant),
        (TEI_VALUE, inv_tei),
        (HOST_VALUE, inv_host),
    ):
        if len(found) > 1:
            raise DeployEndpointError(
                value,
                "the deployment inventory holds %d candidates for it" % len(found),
            )

    env_hosts = _distinct([_host_of(env_qdrant), _host_of(env_tei)])
    if len(env_hosts) > 1:
        raise DeployEndpointError(
            HOST_VALUE,
            "%s and %s name different hosts" % (ENV_QDRANT_URL, ENV_TEI_URL),
        )

    inv_hosts = _distinct(
        [_host_of(inv_qdrant[0]) if inv_qdrant else ""]
        + [_host_of(inv_tei[0]) if inv_tei else ""]
        + inv_host
    )
    if len(inv_hosts) > 1:
        raise DeployEndpointError(
            HOST_VALUE,
            "the deployment inventory holds %d different hosts for it" % len(inv_hosts),
        )

    host = env_hosts[0] if env_hosts else (inv_hosts[0] if inv_hosts else "")

    qdrant_url = _normalize_url(env_qdrant, QDRANT_PORT) if env_qdrant else ""
    tei_url = _normalize_url(env_tei, TEI_PORT) if env_tei else ""
    if not qdrant_url and inv_qdrant:
        qdrant_url = _normalize_url(inv_qdrant[0], QDRANT_PORT)
    if not tei_url and inv_tei:
        tei_url = _normalize_url(inv_tei[0], TEI_PORT)

    url_hosts = _distinct([_host_of(qdrant_url), _host_of(tei_url)])
    if len(url_hosts) > 1:
        raise DeployEndpointError(
            HOST_VALUE,
            "the Qdrant and TEI endpoints name different hosts",
        )

    if not host:
        host = url_hosts[0] if url_hosts else ""
    if not host:
        raise DeployEndpointError(
            HOST_VALUE,
            "also missing: %s, %s" % (QDRANT_VALUE, TEI_VALUE),
        )

    if not qdrant_url:
        qdrant_url = _normalize_url(host, QDRANT_PORT)
    if not tei_url:
        tei_url = _normalize_url(host, TEI_PORT)

    return DeployEndpoint(host=host, qdrant_url=qdrant_url, tei_url=tei_url)


def main(argv: Sequence[str] | None = None) -> int:
    """Print the resolved endpoints for an operator to use."""
    args: list[str] = list(sys.argv[1:] if argv is None else argv)
    explicit: list[Path] | None = None
    as_json = False
    host_only = False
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
        if arg == "--host":
            host_only = True
            index += 1
            continue
        sys.stderr.write(
            "usage: deploy_endpoint.py [--inventory PATH] [--host] [--json]\n"
        )
        return 2

    try:
        endpoint = resolve_endpoint(inventory_paths_arg=explicit)
    except (DeployEndpointError, DeployEndpointInventoryError) as exc:
        sys.stderr.write("deploy endpoint unresolved: %s\n" % exc)
        return 2

    if host_only:
        print(endpoint.host)
    elif as_json:
        print(
            json.dumps(
                {
                    "recall_host": endpoint.host,
                    "recall_qdrant_url": endpoint.qdrant_url,
                    "recall_tei_url": endpoint.tei_url,
                }
            )
        )
    else:
        print("recall_host = %s" % endpoint.host)
        print("recall_qdrant_url = %s" % endpoint.qdrant_url)
        print("recall_tei_url = %s" % endpoint.tei_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
