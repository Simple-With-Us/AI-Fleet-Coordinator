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
   DEFAULT_INVENTORY_PATHS that exists.  A JSON object, a "key = value" file, a
   labelled inventory row and a host at a recall service port are all read,
   because the operator keeps this inventory in whichever shape suits the host.

Accepted key spellings in the inventory:

  host:   recall_host, mesh_host, tailscale_ip
  urls:   recall_qdrant_url, qdrant_url, recall_tei_url, tei_url

A labelled row counts only when its own label cell names the mesh host, so an
unrelated row never stands in for it.

The inventory evidence comes in three tiers, strongest first:

  1. Explicit recall-scoped spellings: a host key, or the host a service URL key
     names.  These name the recall host by definition.
  2. Hosts that serve the recall services: a host the inventory writes at the
     Qdrant port or the TEI port.  Only those two ports count.
  3. Labelled mesh rows: the host out of a "| Tailscale IP | ... |" row.

The answer host comes from the strongest tier that carries one.  Two candidates
of the same tier that disagree are an honest ambiguity, and the helper raises
DeployEndpointError naming that value rather than picking one.

A fleet-wide inventory holds a labelled row for every host it knows, so a row
only stands for the box when it agrees with the recall-scoped evidence of the
same inventory: a row about another host is dropped instead of making the box
ambiguous.  When the inventory carries no recall-scoped evidence at all, the
labelled rows stand on their own and several disagreeing rows are still an
honest ambiguity.  The two service URLs have to name the same host, because both
services run on it.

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

# The published ports of the two recall services.  A host the inventory puts at one
# of them serves the recall backend, which is what tells the box apart from the
# other mesh rows a fleet-wide inventory holds.
SERVICE_PORTS = (QDRANT_PORT, TEI_PORT)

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
_INVENTORY_CACHE: dict[
    tuple[str, int, int],
    tuple[dict[str, list[str]], list[list[str]], list[str]],
] = {}
_BACKTICKED = re.compile(r"`([^`]+)`")
_IPV4 = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
# A label that names the mesh host, and nothing else: "Tailscale IP", "Mesh
# address".  A row about an app, a port or a device never stands in for it.
_LABELLED = re.compile(
    r"tailscale\s+ip|mesh\s+ip|mesh\s+address|tailscale\s+address",
    re.IGNORECASE,
)
_HOSTISH = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$")

# A host at one of the recall service ports, in an address or in a name.
_SERVICE_ENDPOINT = re.compile(
    r"\b((?:[0-9]{1,3}\.){3}[0-9]{1,3}|[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z0-9.-]*):(%s)\b"
    % "|".join(str(port) for port in SERVICE_PORTS)
)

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


def _labelled_row_names(line: str) -> list[str]:
    """Every name one labelled inventory row carries for its host.

    Only a row whose own label cell names the mesh host counts, so an app row or a
    device row never stands in for it.  A row names its box in more than one way: an
    address literal, a MagicDNS name, a node name.  They are all names of the same
    box, so the row agrees with the recall-scoped evidence of the inventory when any
    one of them matches.
    """
    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
    if len(cells) < 2:
        return []
    if not _LABELLED.search(cells[0]):
        return []
    names: list[str] = []
    literal = _IPV4.search(cells[1])
    if literal:
        names.append(literal.group(1))
    for token in _BACKTICKED.findall(cells[1]):
        candidate = _clean(token)
        if candidate and _HOSTISH.match(candidate) and candidate not in names:
            names.append(candidate)
    return names


def _retained_row_hosts(rows: Sequence[Sequence[str]], scoped: Sequence[str]) -> list[str]:
    """The hosts the labelled mesh rows of an inventory name, one per row.

    A row is retained only when it agrees with the recall-scoped evidence of the
    inventory it lives in: a fleet-wide inventory holds a row for every host it
    knows, and a row about another host is dropped instead of making the box
    ambiguous.  With no recall-scoped evidence at all the rows stand on their own.

    The host a row states is its address literal when it carries one, and the
    first of its names otherwise: they are all names of the same box.
    """
    known = {name.lower() for name in scoped}
    hosts: list[str] = []
    for names in rows:
        if known and not any(name.lower() in known for name in names):
            continue
        host = ""
        for name in names:
            if _IPV4.fullmatch(name):
                host = name
                break
        if not host and names:
            host = names[0]
        if host and host not in hosts:
            hosts.append(host)
    return hosts


def _service_endpoint_hosts(text: str) -> list[str]:
    """The hosts a text puts at one of the recall service ports.

    A fleet-wide inventory holds a mesh row for every host it knows.  The host the
    inventory names at the Qdrant or the TEI port is the one that serves the recall
    backend, so it is what tells the box apart from the other rows.  Only the two
    recall service ports count: the Coolify UI port, the reranker port and the
    public recall-api port serve something else.
    """
    hosts: list[str] = []
    for match in _SERVICE_ENDPOINT.finditer(text):
        host = _clean(match.group(1))
        if host and host not in hosts:
            hosts.append(host)
    return hosts


def load_inventory(path: Path) -> tuple[dict[str, list[str]], list[list[str]], list[str]]:
    """Read one deployment inventory file.

    Returns the explicit key/value pairs, the labelled mesh rows (each as the list
    of names its row carries for its host) and the hosts the file puts at a recall
    service port.  The three are kept apart because they are three tiers of
    evidence, and the caller weighs them in that order.  A JSON object is read as a
    JSON object; anything else is read as "key = value" lines, labelled rows and
    service endpoints, because the operator keeps this inventory in whichever shape
    suits the host.

    The parse is cached per file and per size and mtime, so a caller that resolves
    the endpoint on every request does not re-read and re-scan the file each time.
    """
    key = _inventory_cache_key(path)
    if key is not None:
        cached = _INVENTORY_CACHE.get(key)
        if cached is not None:
            return cached
    values, rows, service = _read_inventory(Path(path))
    if key is not None:
        _INVENTORY_CACHE[key] = (values, rows, service)
    return values, rows, service


def _inventory_cache_key(path: Path) -> tuple[str, int, int] | None:
    """The cache key for one inventory file, or None when it cannot be stat'ed."""
    try:
        info = Path(path).stat()
    except OSError:
        return None
    return (str(path), info.st_mtime_ns, info.st_size)


def _read_inventory(path: Path) -> tuple[dict[str, list[str]], list[list[str]], list[str]]:
    """Parse one inventory file into its key/value pairs, its labelled mesh rows and
    the hosts it puts at a recall service port."""
    text = Path(path).read_text(encoding="utf-8")
    stripped = text.strip()
    if stripped.startswith("{"):
        return _load_json_inventory(path, stripped)

    values: dict[str, list[str]] = {}
    rows: list[list[str]] = []
    service: list[str] = []
    for line in text.splitlines():
        candidate = line.strip()
        if not candidate or candidate.startswith("#"):
            continue
        match = _KEY_LINE.match(candidate)
        if match:
            value = _clean(match.group(2))
            if value:
                values.setdefault(match.group(1).lower(), []).append(value)
        names = _labelled_row_names(candidate)
        if names:
            rows.append(names)
        for host in _service_endpoint_hosts(candidate):
            if host not in service:
                service.append(host)
    return values, rows, service


def _load_json_inventory(
    path: Path, stripped: str
) -> tuple[dict[str, list[str]], list[list[str]], list[str]]:
    """Read a JSON inventory, refusing a shape that cannot hold a host.

    A nested object, an array or a boolean is not a host, so the inventory is
    refused at the boundary instead of being turned into text.  A JSON inventory
    holds no labelled rows, but a string value can name a host at a recall service
    port, so those are read from it as well.
    """
    data = json.loads(stripped)
    if not isinstance(data, dict):
        raise DeployEndpointInventoryError("inventory %s is not a JSON object" % path)
    values: dict[str, list[str]] = {}
    service: list[str] = []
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
            for host in _service_endpoint_hosts(cleaned):
                if host not in service:
                    service.append(host)
    return values, [], service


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


def load_inventories(paths: Sequence[Path]) -> tuple[dict[str, list[str]], list[list[str]], list[str]]:
    """Merge the readable inventory files into values, labelled rows and service hosts."""
    values: dict[str, list[str]] = {}
    rows: list[list[str]] = []
    service: list[str] = []
    for path in paths:
        try:
            file_values, file_rows, file_service = load_inventory(path)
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
        rows.extend(file_rows)
        for host in file_service:
            if host not in service:
                service.append(host)
    return values, rows, service


def _values_for(keys: Sequence[str], values: Mapping[str, list[str]]) -> list[str]:
    """Every distinct value the inventory holds under one of these key spellings."""
    found: list[str] = []
    for key in keys:
        for value in values.get(key, []):
            if value and value not in found:
                found.append(value)
    return found


def _inventory_host(
    spellings: Sequence[str],
    url_hosts: Sequence[str],
    rows: Sequence[Sequence[str]],
    service: Sequence[str],
) -> str:
    """The host the deployment inventory names, from the strongest tier it carries.

    The tiers are the explicit recall-scoped spellings, the hosts the inventory puts
    at a recall service port, and the labelled mesh rows.  The strongest tier that
    carries a host answers.  Two candidates of the same tier that disagree are an
    honest ambiguity.

    A labelled row is retained only when it agrees with the recall-scoped evidence
    of the inventory it lives in: a fleet-wide inventory holds a row for every host
    it knows, and a row about another host is dropped instead of making the box
    ambiguous.  With no recall-scoped evidence at all the rows stand on their own.
    """
    tier1 = _distinct(list(spellings) + [host for host in url_hosts if host])
    tier2 = _distinct(service)
    tier3 = _retained_row_hosts(rows, tier1 + tier2)

    if tier1:
        if len(tier1) > 1:
            raise DeployEndpointError(
                HOST_VALUE,
                "the deployment inventory holds %d different hosts for it" % len(tier1),
            )
        return tier1[0]
    if tier2:
        if len(tier2) > 1:
            raise DeployEndpointError(
                HOST_VALUE,
                "the deployment inventory holds %d different hosts for it" % len(tier2),
            )
        return tier2[0]
    if len(tier3) > 1:
        raise DeployEndpointError(
            HOST_VALUE,
            "the deployment inventory holds %d labelled mesh rows that name different hosts" % len(tier3),
        )
    return tier3[0] if tier3 else ""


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

    Inside the inventory the host comes from the strongest tier of evidence the
    inventory carries: the explicit recall-scoped spellings, then the hosts the
    inventory puts at a recall service port, then the labelled mesh rows.
    """
    environ: Mapping[str, str] = os.environ if env is None else env

    if inventory is None:
        values, rows, service = load_inventories(inventory_paths(environ, inventory_paths_arg))
    else:
        values = {}
        service = []
        for key, value in inventory.items():
            cleaned = _clean(value)
            if cleaned:
                values.setdefault(str(key).strip().lower(), []).append(cleaned)
                for host in _service_endpoint_hosts(cleaned):
                    if host not in service:
                        service.append(host)
        rows = []

    env_qdrant = _env_url(environ, ENV_QDRANT_URL, ENV_QDRANT_URL_FALLBACK)
    env_tei = _env_url(environ, ENV_TEI_URL, ENV_TEI_URL_FALLBACK)

    inv_qdrant = _distinct(_values_for(QDRANT_URL_KEYS, values))
    inv_tei = _distinct(_values_for(TEI_URL_KEYS, values))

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

    if env_hosts:
        host = env_hosts[0]
    else:
        # The inventory answers the host, from the strongest tier it carries: the host
        # a recall-scoped key or URL names, then a host at a recall service port, then a
        # labelled mesh row that agrees with the recall-scoped evidence of the inventory.
        url_hosts = []
        if inv_qdrant and not env_qdrant:
            url_hosts.append(_host_of(inv_qdrant[0]))
        if inv_tei and not env_tei:
            url_hosts.append(_host_of(inv_tei[0]))
        spellings = [_host_of(spelling) or spelling for spelling in _values_for(HOST_KEYS, values)]
        host = _inventory_host(spellings, url_hosts, rows, service)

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
