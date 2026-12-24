#!/usr/bin/env python3
"""Load wake-mail-relay's variables from Infisical at container start, then exec relay.py.

    infisical_env.py [relay args ...]

The Dockerfile ENTRYPOINT runs this loader, and the loader execs the relay.py
beside it as PID 1, so signals still reach the relay.

When INFISICAL_TOKEN is absent the loader execs relay.py with the environment
untouched:  that is today's route, where Coolify holds synced copies of every
value, and it stays the behaviour until the token is bound in Coolify.  The
merge of this loader is therefore safe before the swap.

When INFISICAL_TOKEN is present it must be the per-app service token scoped to
exactly the Fleet-OPS project, environment prod, path / only, with read
permission only.  The loader verifies the token's own metadata (project,
environment, folder, permissions, expiry) before requesting any value, fetches
Fleet-OPS prod /, renames the values to the names relay.py reads (NAME_MAP and
PASSTHROUGH_NAMES below), strips the bootstrap credentials (INFISICAL_TOKEN
and INFISICAL_PROJECT_ID) from the child environment, and execs relay.py with
the loaded environment.  A metadata or fetch failure refuses to start:  the
relay never runs on a half-loaded or unverified environment.  Errors name the
stage and the HTTP status only;  no value is ever printed or logged.

Name mapping is required because Infisical and the code disagree:

    Infisical (Fleet-OPS prod /)          relay.py reads
    ----------------------------          --------------
    <SEAT>_ZULIP_EMAIL                    ZULIP_<SEAT>_EMAIL
    <SEAT>_ZULIP_WEBHOOK_BOT_EMAIL        ZULIP_<SEAT>_WEBHOOK_EMAIL
    MA_ZULIP_API_KEY_KEY                  MA_ZULIP_API_KEY (the _KEY-suffixed form)
    <SEAT>_ZULIP_API_KEY                  <SEAT>_ZULIP_API_KEY (same name)
    <SEAT>_LISTENER_HMAC_KEY              <SEAT>_LISTENER_HMAC_KEY (same name)
    <SEAT>_ZULIP_WEBHOOK_TOKEN            <SEAT>_ZULIP_WEBHOOK_TOKEN (same name)
    RELAY_SMTP_USERNAME                   RELAY_SMTP_USERNAME (same name)
    RELAY_SMTP_PASSWORD                   RELAY_SMTP_PASSWORD (same name)
    RELAY_DELIVERY_ENABLED                RELAY_DELIVERY_ENABLED (same name)
    PORT                                  PORT (same name)
    RELAY_DB                              RELAY_DB (same name)

for SEAT in ECHO, WISE, MA (the seats in relay.py's DESTINATIONS).  Without
the renames a seat silently shows unconfigured in /health.  A value already
stored under the name relay.py reads is also accepted, so either stored form
loads;  an explicit renamed source wins when both are present.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

API_DEFAULT = "https://app.infisical.com/api"
TOKEN = "INFISICAL_TOKEN"
PROJECT_ID_NAME = "INFISICAL_PROJECT_ID"
ENVIRONMENT = "prod"
SECRET_PATH = "/"
SEATS = ("ECHO", "WISE", "MA")
SERVICE_TOKEN_RE = re.compile(r"^st\.\S{17,2045}$")
PROJECT_ID_RE = re.compile(r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
UNRESOLVED_REFERENCE_RE = re.compile(r"\$\{[^}]+\}")
MAX_METADATA_BYTES = 128 * 1024
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
TIMEOUT_SECONDS = 8.0
ATTEMPTS = 2
BOOTSTRAP_NAMES = frozenset({TOKEN, PROJECT_ID_NAME})

#: Renames on the way in:  {name in Infisical: name relay.py reads}.  The
#: MA_ZULIP_API_KEY_KEY row is the _KEY-suffixed form MA's key is stored
#: under;  it is a fallback only, used when the plain form is absent.
NAME_MAP = {
    "ECHO_ZULIP_EMAIL": "ZULIP_ECHO_EMAIL",
    "WISE_ZULIP_EMAIL": "ZULIP_WISE_EMAIL",
    "MA_ZULIP_EMAIL": "ZULIP_MA_EMAIL",
    "ECHO_ZULIP_WEBHOOK_BOT_EMAIL": "ZULIP_ECHO_WEBHOOK_EMAIL",
    "WISE_ZULIP_WEBHOOK_BOT_EMAIL": "ZULIP_WISE_WEBHOOK_EMAIL",
    "MA_ZULIP_WEBHOOK_BOT_EMAIL": "ZULIP_MA_WEBHOOK_EMAIL",
}
FALLBACK_NAME_MAP = {
    "MA_ZULIP_API_KEY_KEY": "MA_ZULIP_API_KEY",
}

#: Every other name relay.py consumes, stored in Infisical under the same
#: name:  per seat <SEAT>_ZULIP_API_KEY, <SEAT>_LISTENER_HMAC_KEY and
#: <SEAT>_ZULIP_WEBHOOK_TOKEN, plus the relay-wide names.  Together with the
#: NAME_MAP targets this is the full set of names relay.py reads from its
#: environment (relay.py:  seat_primary_email, seat_webhook_email, accept,
#: read_message, send_email, health, main).
PASSTHROUGH_NAMES = frozenset(
    {
        "RELAY_SMTP_USERNAME",
        "RELAY_SMTP_PASSWORD",
        "RELAY_DELIVERY_ENABLED",
        "PORT",
        "RELAY_DB",
    }
    | {
        "%s_%s" % (seat, suffix)
        for seat in SEATS
        for suffix in ("ZULIP_API_KEY", "LISTENER_HMAC_KEY", "ZULIP_WEBHOOK_TOKEN")
    }
)

#: The names relay.py consumes:  every target of the mapping plus every
#: passthrough name.
CONSUMED_NAMES = (
    frozenset(NAME_MAP.values()) | frozenset(FALLBACK_NAME_MAP.values()) | PASSTHROUGH_NAMES
)


class LoadError(Exception):
    """A failure that names only the stage and a status:  never a body or a value."""


def log(message: str) -> None:
    print("wake-mail-relay: %s" % message, file=sys.stderr, flush=True)


def map_secrets(secrets: Mapping[str, str]) -> dict[str, str]:
    """{name relay.py reads: value} for one fetched folder, renames applied.

    Only names relay.py consumes are returned;  anything else in the folder
    stays out of the child environment."""
    out: dict[str, str] = {}
    for source, target in NAME_MAP.items():
        if source in secrets:
            out[target] = secrets[source]
    for name in PASSTHROUGH_NAMES:
        if name in secrets:
            out[name] = secrets[name]
    # A value stored directly under the name the code reads also loads, but
    # never overrides a renamed source above.
    for target in CONSUMED_NAMES:
        if target not in out and target in secrets:
            out[target] = secrets[target]
    for source, target in FALLBACK_NAME_MAP.items():
        if target not in out and source in secrets:
            out[target] = secrets[source]
    return out


def api_base(env: Mapping[str, str]) -> str:
    """INFISICAL_API_URL (self-hosted Infisical) must be https;  plain http only for a loopback test server."""
    import ipaddress

    base = (env.get("INFISICAL_API_URL") or API_DEFAULT).strip().rstrip("/")
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme == "https" and parsed.hostname:
        return base
    if parsed.scheme == "http" and parsed.hostname:
        try:
            if parsed.hostname == "localhost" or ipaddress.ip_address(parsed.hostname).is_loopback:
                return base
        except ValueError:
            pass
    raise LoadError("INFISICAL_API_URL must be an https URL")


_TRANSPORT_CEILING = (
    64 * 1024 * 1024
)  # transport guard only; _request applies the exact per-call cap when reading


class _CurlOpener:
    """The transport behind _request:  one curl call per request.

    Infisical's edge refuses Python-urllib clients \u2014 on 2026-12-23 it
    answered them with HTTP 403 and cut their response bodies mid-read,
    while curl and every other client tested were served \u2014 and this
    loader's start-up verification failed closed on that refusal, leaving
    the container unable to start.  curl is the fleet's proven route to
    this API, and the image installs it for this loader.  The token
    travels in a curl config the call writes to a pipe curl reads as
    /dev/fd \u2014 never on disk and never in the process list \u2014 the
    request body travels over the child's stdin, and curl runs with -q
    first so no default .curlrc can re-enable redirects, weaken TLS, or
    reroute the request.  Redirects are not followed:  a 3xx is
    raised as an HTTP error, exactly as the previous opener's
    no-redirect policy treated it, so the token is never re-sent
    to another URL.  The
    response body returns over the subprocess pipe and is held in memory
    only, never written to a file.
    """

    def open(self, req, timeout=None):
        headers = [
            (key, value)
            for key, value in req.header_items()
            if key.lower() != "user-agent"
        ]
        headers.append(("User-Agent", "Fleet-OPS/infisical-env/1.0"))
        for _key, value in headers:
            if any(char in value for char in ('"', "\\", "\n", "\r")):
                raise urllib.error.URLError("a header value cannot be sent")
        config = "".join('header = "%s: %s"\n' % (key, value) for key, value in headers)
        limit = timeout if timeout is not None else TIMEOUT_SECONDS
        config_read = None
        config_write = None
        try:
            config_read, config_write = os.pipe()
            view = memoryview(config.encode("utf-8"))
            while view:
                written = os.write(config_write, view)
                view = view[written:]
            os.close(config_write)
            config_write = None
            argv = [
                "curl",
                "-q",
                "--silent",
                "--show-error",
                "--max-time",
                "%g" % limit,
                "--max-filesize",
                "%d" % _TRANSPORT_CEILING,
                "--request",
                req.get_method(),
                "--write-out",
                "\n__infisical_status__:%{http_code}",
                "--config",
                "/dev/fd/%d" % config_read,
            ]
            data = req.data
            if data is not None:
                argv += ["--data-binary", "@-"]
            argv += [req.full_url]
            try:
                proc = subprocess.run(
                    argv,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=limit + 5,
                    input=data,
                    pass_fds=(config_read,),
                )
            except subprocess.TimeoutExpired:
                raise urllib.error.URLError("the curl transport timed out") from None
            except (FileNotFoundError, PermissionError):
                raise urllib.error.URLError("curl is not available") from None
            except OSError:
                raise urllib.error.URLError("the curl transport failed") from None
            if proc.returncode == 63:
                raise urllib.error.URLError("the response exceeds the size limit") from None
            if proc.returncode != 0:
                raise urllib.error.URLError("curl exited %d" % proc.returncode)
            marker = b"\n__infisical_status__:"
            split = proc.stdout.rfind(marker)
            if split < 0:
                raise urllib.error.URLError("the curl transport returned no status")
            try:
                status = int(proc.stdout[split + len(marker):].decode("ascii").strip())
            except ValueError:
                raise urllib.error.URLError("the curl transport returned no status") from None
            if not 200 <= status < 300:
                raise urllib.error.HTTPError(
                    req.full_url, status, "HTTP %d" % status, {}, io.BytesIO(b"")
                )
            body = proc.stdout[:split]
            if len(body) > _TRANSPORT_CEILING:
                raise urllib.error.URLError("the response exceeds the size limit")
            return io.BytesIO(body)
        finally:
            for fd in (config_write, config_read):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass


_OPENER = _CurlOpener()


def _request(
    stage: str,
    url: str,
    *,
    token: str,
    max_bytes: int = MAX_RESPONSE_BYTES,
    opener: Callable = _OPENER.open,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    last = "no attempt"
    for attempt in range(ATTEMPTS):
        req = urllib.request.Request(url, method="GET")
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "Fleet-OPS/infisical-env/1.0")
        req.add_header("Authorization", "Bearer " + token)
        try:
            with opener(req, timeout=TIMEOUT_SECONDS) as resp:
                raw = resp.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise LoadError("%s: the response exceeds the size limit" % stage)
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                raise LoadError("%s: the response is not a JSON object" % stage)
            return payload
        except urllib.error.HTTPError as exc:
            last = "HTTP %d" % exc.code
            exc.close()  # the body is never read, let alone logged
            if exc.code < 500:
                break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = type(exc).__name__
        except (ValueError, UnicodeDecodeError):
            raise LoadError("%s: the response is not JSON" % stage) from None
        if attempt + 1 < ATTEMPTS:
            sleep(2.0)
    raise LoadError("%s: %s" % (stage, last))


def verify_service_token(env: Mapping[str, str], token: str, *, project_id: str, **kw) -> None:
    """Check the token's own exact Fleet-OPS prod / read grant before any value is requested."""
    stage = "service-token metadata (%s)" % TOKEN
    if not PROJECT_ID_RE.fullmatch(project_id):
        raise LoadError("%s: project id is invalid" % stage)
    base = api_base(env)
    metadata = _request(
        stage, base + "/v2/service-token", token=token, max_bytes=MAX_METADATA_BYTES, **kw
    )
    token_id = metadata.get("id")
    if (
        not isinstance(token_id, str)
        or not token_id
        or ("_id" in metadata and metadata.get("_id") != token_id)
        or not isinstance(metadata.get("name"), str)
        or not metadata["name"]
        or ("projectId" in metadata and metadata.get("projectId") != project_id)
        or metadata.get("workspace") != project_id
    ):
        raise LoadError(stage + ": project identity did not match")
    scopes = metadata.get("scopes")
    if not isinstance(scopes, list) or len(scopes) != 1:
        raise LoadError(stage + ": folder scope did not match")
    scope = scopes[0]
    if (
        not isinstance(scope, dict)
        or set(scope) != {"environment", "secretPath"}
        or scope.get("environment") != ENVIRONMENT
        or scope.get("secretPath") != SECRET_PATH
    ):
        raise LoadError(stage + ": folder scope did not match")
    permissions = metadata.get("permissions")
    if (
        not isinstance(permissions, list)
        or any(not isinstance(permission, str) for permission in permissions)
        or len(permissions) != len(set(permissions))
        or set(permissions) != {"read"}
    ):
        raise LoadError(stage + ": read-only permission did not match")
    expires_at = metadata.get("expiresAt")
    if expires_at is None:
        raise LoadError(stage + ": expiry is missing")
    if not isinstance(expires_at, str):
        raise LoadError(stage + ": expiry is invalid")
    try:
        expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except ValueError:
        raise LoadError(stage + ": expiry is invalid") from None
    if expiry.tzinfo is None or expiry <= datetime.now(UTC):
        raise LoadError(stage + ": expiry is invalid")


def fetch_secrets(env: Mapping[str, str], token: str, *, project_id: str, **kw) -> dict[str, str]:
    """{name: value} for every secret in Fleet-OPS prod /, rows verified."""
    base = api_base(env)
    query = urllib.parse.urlencode(
        {
            "workspaceId": project_id,
            "environment": ENVIRONMENT,
            "secretPath": SECRET_PATH,
            "viewSecretValue": "true",
            "expandSecretReferences": "false",
            "recursive": "false",
            "include_imports": "false",
        }
    )
    got = _request("read", base + "/v3/secrets/raw?" + query, token=token, **kw)
    secrets = got.get("secrets")
    if (
        not isinstance(secrets, list)
        or len(secrets) > 2000
        or ("totalCount" in got and got["totalCount"] != len(secrets))
    ):
        raise LoadError("read: no secrets list in the response")
    out: dict[str, str] = {}
    seen: set[str] = set()
    for item in secrets:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("secretKey"), str)
            or not isinstance(item.get("secretValue"), str)
            or item.get("secretValueHidden") is True
            or item.get("type") != "shared"
            or ("workspace" in item and item["workspace"] != project_id)
            or ("environment" in item and item["environment"] != ENVIRONMENT)
            or ("secretPath" in item and item["secretPath"] != SECRET_PATH)
            or item["secretKey"] in seen
            or UNRESOLVED_REFERENCE_RE.search(item["secretValue"])
        ):
            raise LoadError("read: invalid or unverified listing")
        seen.add(item["secretKey"])
        out[item["secretKey"]] = item["secretValue"]
    return out


def project_id_for(env: Mapping[str, str]) -> str:
    """The project id from runtime configuration:  INFISICAL_PROJECT_ID, bound in
    Coolify for the Fleet-OPS project, is required when INFISICAL_TOKEN is set.

    No project id is committed in source.  A missing or malformed binding
    refuses to start, naming the variable."""
    bound = (env.get(PROJECT_ID_NAME) or "").strip()
    if not bound:
        raise LoadError("service-token: %s is required when %s is set" % (PROJECT_ID_NAME, TOKEN))
    if not PROJECT_ID_RE.fullmatch(bound):
        raise LoadError("service-token: %s is invalid" % PROJECT_ID_NAME)
    return bound


def build_child_env(env: Mapping[str, str], **kw) -> dict[str, str]:
    """The environment to exec relay.py with, when INFISICAL_TOKEN is present.

    Bootstrap credentials are removed, and every loaded value replaces any
    container copy of the name relay.py reads."""
    token = env.get(TOKEN) or ""
    if not SERVICE_TOKEN_RE.fullmatch(token):
        raise LoadError("service-token: %s is missing or invalid" % TOKEN)
    project_id = project_id_for(env)
    verify_service_token(env, token, project_id=project_id, **kw)
    loaded = map_secrets(fetch_secrets(env, token, project_id=project_id, **kw))
    child = {k: v for k, v in env.items() if k not in BOOTSTRAP_NAMES}
    child.update(loaded)
    log("loaded %d names from Infisical Fleet-OPS prod /" % len(loaded))
    return child


def relay_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "relay.py")


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None, exec_fn=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if env is None else env
    exec_fn = exec_fn or os.execve
    program = relay_path()
    if not env.get(TOKEN):
        # No bootstrap token bound:  today's synced-copies route, untouched.
        exec_fn(sys.executable, [sys.executable, program] + argv, dict(env))
        return 0  # only reached when exec_fn is a test double
    try:
        child = build_child_env(env)
    except LoadError as exc:
        log("refusing to start: %s" % exc)
        return 1
    exec_fn(sys.executable, [sys.executable, program] + argv, child)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
