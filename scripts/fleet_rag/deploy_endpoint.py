#!/usr/bin/env python3
"""Resolve the fleet-recall service endpoints from operator-held sources.

The Qdrant and TEI endpoints of the fleet-recall backend sit on a private mesh
address that this repository must not carry.  This helper resolves that address
from the operator environment first and from the local deployment inventory
second, and raises a named error that names the missing value when neither
carries it.

Sources, in order:

1. The operator environment: RECALL_QDRANT_URL and RECALL_TEI_URL, and then the
   fleet-wide QDRANT_URL and TEI_URL that the rest of the tooling reads.
2. The local deployment inventory: RECALL_DEPLOY_INVENTORY, else every one of
   DEFAULT_INVENTORY_PATHS that exists.  A JSON object, a "key = value" file and
   a labelled inventory row are all read, because the operator keeps this
   inventory in whichever shape suits the host.

Accepted key spellings in the inventory:

  host:   recall_host, mesh_host, tailscale_ip
  urls:   recall_qdrant_url, qdrant_url, recall_tei_url, tei_url

A labelled row counts only when its own label cell names the mesh host, so an
unrelated row never stands in for it, and only when the row can be attributed
to this service: a file whose explicit host or URL keys name a host keeps only
the labelled candidates that agree with it, and a file that names several
labelled hosts with no explicit key to tie one of them to this service (a
fleet-wide map) contributes no labelled candidate at all, because no one row
of it can be told apart as this box's row.  Every candidate for a value has to
agree: a second spelling of the key, a second inventory file, or a labelled row
that disagrees is ambiguity, and the helper raises DeployEndpointError naming
that value rather than picking one.  The two service URLs have to name the same
host, because both services run on it.

Nothing here talks to the network: the helper only resolves the endpoints an
operator then hands to a client, a compose file or a tunnel.
"""

from __future__ import annotations

import ipaddress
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
# The fleet-wide names the rest of the tooling uses: core.py reads them, the runbook
# documents them and the tunnel's own env output writes them.  They are read second, so a
# Mac configured the way the runbook describes is seen by this reader too.
ENV_QDRANT_URL_FALLBACK = "QDRANT_URL"
ENV_TEI_URL_FALLBACK = "TEI_URL"
ENV_INVENTORY = "RECALL_DEPLOY_INVENTORY"

# The operator's own inventory on that Mac: first a file they keep for this
# service, then the private fleet inventory that carries the mesh host rows.
# Every one that exists is read (see inventory_paths), and two files that
# disagree are ambiguity rather than a choice.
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
    QDRANT_VALUE: "%s or %s" % (ENV_QDRANT_URL, ENV_QDRANT_URL_FALLBACK),
    TEI_VALUE: "%s or %s" % (ENV_TEI_URL, ENV_TEI_URL_FALLBACK),
    HOST_VALUE: "%s or %s" % (ENV_QDRANT_URL, ENV_TEI_URL),
}

HOST_KEYS = ("recall_host", "mesh_host", "tailscale_ip")
QDRANT_URL_KEYS = ("recall_qdrant_url", "qdrant_url")
TEI_URL_KEYS = ("recall_tei_url", "tei_url")

_KEY_LINE = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*[:=]\s*(.*?)\s*$")

# The parsed inventories, keyed by path, size and mtime.  The endpoint is resolved on
# every request of the route check, so the file is parsed once and reused until it
# changes on disk.
_INVENTORY_CACHE: dict[tuple[str, int, int], tuple[dict[str, list[str]], dict[str, list[str]]]] = {}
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
        self.detail = detail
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


def _env_url(env: Mapping[str, str], primary: str, fallback: str) -> str:
    """The URL one source names: the explicit name first, the fleet-wide name second."""
    return _clean(env.get(primary, "")) or _clean(env.get(fallback, ""))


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


def _attributed_labelled_hosts(
    values: Mapping[str, list[str]], labelled_hosts: Sequence[str]
) -> list[str]:
    """The labelled row hosts of one file that can be attributed to this service.

    A labelled row names a mesh host but not whose host it is, so a row is a
    candidate for the recall host only when the file ties it to this service.
    When the file carries explicit host or URL keys, only the labelled hosts
    that agree with the hosts those keys name are kept.  When it carries none,
    the rows are kept only when they name a single distinct host: a file that
    names several labelled hosts and nothing to tie one of them to this
    service is a fleet-wide map, and no one row of it can be told apart as
    this box's row, so it contributes no labelled candidate instead of a
    false ambiguity between other boxes' hosts.
    """
    distinct = _distinct(list(labelled_hosts))
    if not distinct:
        return []
    explicit: list[str] = []
    for key in HOST_KEYS:
        explicit.extend(values.get(key, []))
    for key in QDRANT_URL_KEYS + TEI_URL_KEYS:
        for value in values.get(key, []):
            explicit.append(_host_of(value))
    explicit_hosts = _distinct(explicit)
    if explicit_hosts:
        return [host for host in distinct if host in explicit_hosts]
    if len(distinct) == 1:
        return distinct
    return []


def load_inventory(path: Path) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Read one deployment inventory file.

    Returns the explicit key/value pairs and, separately, every labelled row
    candidate, each as the list of values found for it, so the caller can
    refuse to guess between candidates.  A JSON object is read as a JSON
    object; anything else is read as "key = value" lines and labelled rows,
    because the operator keeps this inventory in whichever shape suits the
    host.

    The parse is cached per file and per size and mtime, so a caller that resolves
    the endpoint on every request does not re-read and re-scan the file each time.
    """
    key = _inventory_cache_key(path)
    if key is not None:
        cached = _INVENTORY_CACHE.get(key)
        if cached is not None:
            return cached
    values, labelled = _read_inventory(Path(path))
    if key is not None:
        _INVENTORY_CACHE[key] = (values, labelled)
    return values, labelled


def _inventory_cache_key(path: Path) -> tuple[str, int, int] | None:
    """The cache key for one inventory file, or None when it cannot be stat'ed."""
    try:
        info = Path(path).stat()
    except OSError:
        return None
    return (str(path), info.st_mtime_ns, info.st_size)


def _read_inventory(path: Path) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Parse one inventory file into its key/value pairs and labelled row candidates."""
    text = Path(path).read_text(encoding="utf-8")
    stripped = text.strip()
    if stripped.startswith("{"):
        return _load_json_inventory(path, stripped)

    values: dict[str, list[str]] = {}
    labelled_hosts: list[str] = []
    for line in text.splitlines():
        candidate = line.strip()
        if not candidate or candidate.startswith("#"):
            continue
        match = _KEY_LINE.match(candidate)
        if match:
            value = _clean(match.group(2))
            if value:
                values.setdefault(match.group(1).lower(), []).append(value)
        labelled_hosts.extend(_labelled_row_hosts(candidate))
    return values, {HOST_VALUE: _attributed_labelled_hosts(values, labelled_hosts)}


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
                "inventory %s holds a %s for %s; a host is text" % (path, type(value).__name__, key)
            )
        cleaned = _clean(value)
        if cleaned:
            values.setdefault(key.strip().lower(), []).append(cleaned)
    return values, {}


def inventory_paths(env: Mapping[str, str], explicit: Sequence[Path] | None = None) -> list[Path]:
    """The inventory files to read, in order of preference.

    Without an explicit path the operator environment names one file.  Otherwise every
    default file that exists is read, in order, because the operator keeps the mesh host
    in one of them while another may carry only the ids of a different service.  Two
    files that disagree are ambiguity rather than a choice, and the reader refuses to
    pick one.
    """
    if explicit is not None:
        return [Path(path).expanduser() for path in explicit]
    from_env = _clean(env.get(ENV_INVENTORY, ""))
    if from_env:
        return [Path(from_env).expanduser()]
    paths: list[Path] = []
    for path in DEFAULT_INVENTORY_PATHS:
        candidate = Path(path).expanduser()
        if candidate.exists():
            paths.append(candidate)
    return paths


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
        except UnicodeDecodeError as exc:
            raise DeployEndpointInventoryError(
                "inventory %s is not readable text: %s" % (path, exc)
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

    The operator environment answers the values it carries, and the inventory answers
    the rest.  Ambiguity is a problem inside the source that answers, so a crowded or
    stale inventory never aborts a resolution the environment already settled.  Two
    service URLs that name different hosts are always a contradiction, because both
    services run on the same host.  When neither source carries the host,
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

    env_qdrant = _env_url(environ, ENV_QDRANT_URL, ENV_QDRANT_URL_FALLBACK)
    env_tei = _env_url(environ, ENV_TEI_URL, ENV_TEI_URL_FALLBACK)

    inv_qdrant = _distinct(_candidates_for(QDRANT_VALUE, QDRANT_URL_KEYS, values, labelled))
    inv_tei = _distinct(_candidates_for(TEI_VALUE, TEI_URL_KEYS, values, labelled))
    inv_host = _distinct(_candidates_for(HOST_VALUE, HOST_KEYS, values, labelled))

    env_hosts = _distinct([_host_of(env_qdrant), _host_of(env_tei)])
    if len(env_hosts) > 1:
        raise DeployEndpointError(
            HOST_VALUE,
            "%s and %s name different hosts" % (ENV_QDRANT_URL, ENV_TEI_URL),
        )

    # The environment answers a value when it carries it, and the inventory answers the
    # rest.  Ambiguity is a problem inside the source that answers, so a crowded or stale
    # inventory never aborts a resolution the environment already settled.
    if not env_qdrant and len(inv_qdrant) > 1:
        raise DeployEndpointError(
            QDRANT_VALUE,
            "the deployment inventory holds %d candidates for it" % len(inv_qdrant),
        )
    if not env_tei and len(inv_tei) > 1:
        raise DeployEndpointError(
            TEI_VALUE,
            "the deployment inventory holds %d candidates for it" % len(inv_tei),
        )
    if not env_hosts and not env_qdrant and not env_tei and len(inv_host) > 1:
        raise DeployEndpointError(
            HOST_VALUE,
            "the deployment inventory holds %d candidates for it" % len(inv_host),
        )

    inv_hosts = _distinct(
        [_host_of(inv_qdrant[0]) if (inv_qdrant and not env_qdrant) else ""]
        + [_host_of(inv_tei[0]) if (inv_tei and not env_tei) else ""]
        + (inv_host if not env_hosts else [])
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


def _is_loopback(host: str) -> bool:
    """True when the host is a loopback address or the name of one."""
    text = _clean(host).lower()
    if text in ("localhost", "localhost.localdomain"):
        return True
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


def resolve_mesh_host(
    env: Mapping[str, str] | None = None,
    inventory_paths_arg: Sequence[Path] | None = None,
    inventory: Mapping[str, str] | None = None,
) -> str:
    """The mesh host of the fleet-recall box.

    The same sources as resolve_endpoint, but a loopback address is not a mesh host: an
    environment that points at the tunnel's own local ports names the tunnel, not the
    box behind it.  Such a source is skipped and the deployment inventory is read
    instead, because the tunnel forwards to the box.
    """
    environ: Mapping[str, str] = os.environ if env is None else env
    try:
        endpoint = resolve_endpoint(
            env=environ,
            inventory_paths_arg=inventory_paths_arg,
            inventory=inventory,
        )
    except DeployEndpointError:
        endpoint = None
    if endpoint is not None and not _is_loopback(endpoint.host):
        return endpoint.host

    # The environment names a loopback address or nothing usable: the inventory answers.
    # The URLs leave the environment for this read, so a loopback one does not answer the
    # inventory read either: the inventory is what the mesh host comes from.
    inventory_env = {
        key: value
        for key, value in environ.items()
        if key
        not in (
            ENV_QDRANT_URL,
            ENV_TEI_URL,
            ENV_QDRANT_URL_FALLBACK,
            ENV_TEI_URL_FALLBACK,
        )
    }
    try:
        from_inventory = resolve_endpoint(
            env=inventory_env,
            inventory_paths_arg=inventory_paths_arg,
            inventory=inventory,
        )
    except DeployEndpointError as exc:
        raise DeployEndpointError(
            HOST_VALUE,
            "neither the operator environment nor the deployment inventory names a mesh host"
            + (" (%s)" % exc.detail if exc.detail else ""),
        ) from exc
    if _is_loopback(from_inventory.host):
        raise DeployEndpointError(HOST_VALUE, "the deployment inventory names a loopback address")
    return from_inventory.host


def main(argv: Sequence[str] | None = None) -> int:
    """Print the resolved endpoints for an operator to use."""
    args: list[str] = list(sys.argv[1:] if argv is None else argv)
    explicit: list[Path] | None = None
    as_json = False
    host_only = False
    mesh_host_only = False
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
        if arg == "--mesh-host":
            mesh_host_only = True
            index += 1
            continue
        sys.stderr.write(
            "usage: deploy_endpoint.py [--inventory PATH] [--host] [--mesh-host] [--json]\n"
        )
        return 2

    try:
        if mesh_host_only:
            print(resolve_mesh_host(inventory_paths_arg=explicit))
            return 0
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
