"""The fleet's credential renewal job on the server (AFC-1089):  deterministic code, no model calls.

It does two things, once per run:

1. Renews every credential that code can renew.  Today that is the Operator's Linear app token,
   the value the Operator's Zulip-to-Linear comment mirror reads (LINEAR_OPERATOR_DEVELOPER_TOKEN in
   AI Fleet Coordinator prod /linear;  the name is historic, the value is an app token).  Linear's
   client-credentials tokens last 30 days, so a token with less than REFRESH_MARGIN_DAYS left is
   replaced:  mint from the Operator's own client pair with its one scope string (SEAT_SCOPES in
   refresh.py), check the new token is the pinned Operator app actor, write it to Infisical, read it
   back and check it again.  The old token is never revoked:  tokens of the same scope coexist, and a
   failure at any step leaves the stored token, the last known good one, in place.

2. Watches what code cannot renew:  every Infisical service token this host holds, from the
   metadata sidecars beside the token store.  One within WARN_DAYS of its expiry is a warning, one
   within FAIL_DAYS (or past it) a failure.  An expiry cannot show a revoked credential, so the
   job also asks Infisical about its own two service tokens every run:  a rejected one is a failure.

The results go to one status file.  fleet-tools-doctor reads it, and a failure becomes a FAIL row,
which the doctor's change posting reports to the owner once, when the set of failures changes.

The deployed listener keeps a healthy mirror engine on reload, and builds a new one only when the
old one stopped.  So when the mirror has stopped and the stored token works, this job sends the
listener one SIGHUP (at most once per RELOAD_EVERY_S) so it rebuilds with the stored token.

An alert holds until the problem is fixed (AFC-1103).  A credential that failed once stays failed
while its grant runs out and after it has expired, until the registry calls it ended.  A failed
registry row stays in the status through a run that cannot read the registry.  A check that cannot
finish is a warning at first, and a failure once it has not finished for UNKNOWN_FAIL_AFTER.  The
job also reports the Operator's Linear comment mirror (`linear-mirror`) and the wake router's TLS
certificate.

Nothing here prints, logs or stores a token or secret value:  output names credentials and
outcomes only.  Exit codes: 0 ok, 1 a renewal failed or a credential is about to expire, 2 refused,
70 the job itself crashed (its status then carries a failed `renewal-run` row).  The unit accepts 0
and 1, so a crash is a failed unit.
"""

import argparse
import datetime
import http.client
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
from pathlib import Path

try:
    from . import refresh as R
except ImportError:  # run as a script or from the tests' directory
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import refresh as R

PROJECT_ID = "9bf7417a-fbbb-42ca-870c-2b45207233f5"  # AI Fleet Coordinator
ENVIRONMENT = "prod"
FOLDER = "/linear"
INFISICAL_API = "https://app.infisical.com/api/v3/secrets/raw/"
# This job's own scoped service token (prod /linear, read and write), in the server's token store.
TOKEN_ACCOUNT = "operator-linear-renewal-rw"
SEAT = "OPERATOR"
TOKEN_NAME = "LINEAR_OPERATOR_DEVELOPER_TOKEN"
EXPIRES_NAME = "LINEAR_OPERATOR_TOKEN_EXPIRES_AT"
ACTOR_NAME = "LINEAR_OPERATOR_APP_ACTOR_ID"
PAIR = ("LINEAR_OPERATOR_CLIENT_ID", "LINEAR_OPERATOR_CLIENT_SECRET")
REFRESH_MARGIN_DAYS = R.REFRESH_MARGIN_DAYS
WARN_DAYS = 30
FAIL_DAYS = 7
DAY = 86400
LISTENER = "eavesdropper"
# The job runs hourly;  one reload per run at most, so a mirror stopped for another reason is
# reloaded once an hour, never in a loop.
RELOAD_EVERY_S = 55 * 60
MIRROR_STOPPED = frozenset({"stopped", "credential_refused"})
# A mirror that is running, or switched off on purpose ([linear_comments] off), is not down.
MIRROR_FINE = frozenset({"running", "off"})
MIRROR_UNREAD = object()  # bridge_reload reads the state itself unless the caller passes it
DEFAULT_STATUS = "~/.local/state/fleet-tools/credential-renewal.json"
SIDECAR_DIR = "~/.config/infisical"


class RenewalError(Exception):
    """The message never contains a response body, a token or a secret."""


# ---------------------------------------------------------------- Infisical, by name only


def bearer(token):
    """The legacy four-part service token authenticates with its first three parts."""
    parts = token.split(".")
    return ".".join(parts[:3]) if len(parts) == 4 else token


USER_AGENT = "fleet-credential-renewal"


def default_http(method, url, body, headers):
    data = json.dumps(body).encode() if body is not None else None
    # Every Infisical request names this job as its client (AFC-1082), whatever the caller passed.
    headers = {**headers, "User-Agent": USER_AGENT}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}
    except (OSError, http.client.HTTPException, ValueError):
        # URLError, a timeout, a reset connection or a server that hung up (RemoteDisconnected):
        # the request did not finish, which is never a crash and never a refusal.
        return 0, {}


class Vault:
    """Named reads and writes in one Infisical folder.  Never lists the folder."""

    def __init__(self, token, http=default_http):
        self._headers = {
            "Authorization": "Bearer " + bearer(token),
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        self._http = http
        self._query = {"workspaceId": PROJECT_ID, "environment": ENVIRONMENT, "secretPath": FOLDER}

    def get(self, name):
        url = INFISICAL_API + name + "?" + urllib.parse.urlencode(self._query)
        status, out = self._http("GET", url, None, self._headers)
        if status == 404:
            return None
        if status != 200:
            raise RenewalError(f"Infisical read of {name} failed (HTTP {status})")
        # A 200 must carry {"secret": {"secretValue": "<string>"}};  anything else is refused here,
        # so a malformed answer never reads as "missing" and never escapes as an AttributeError.
        secret = out.get("secret") if isinstance(out, dict) else None
        value = secret.get("secretValue") if isinstance(secret, dict) else None
        if not isinstance(value, str):
            raise RenewalError(f"Infisical read of {name} returned a malformed answer")
        return value

    def put(self, name, value, exists):
        body = dict(self._query, type="shared", secretValue=value)
        status, _ = self._http(
            "PATCH" if exists else "POST", INFISICAL_API + name, body, self._headers
        )
        if status != 200:
            raise RenewalError(f"Infisical write of {name} failed (HTTP {status})")


# ---------------------------------------------------------------- Linear


class LinearUnreachable(RenewalError):
    """Linear did not answer about a token (no answer, HTTP 429, or a 5xx):  not a refusal."""


def viewer(token, post=R.default_post):
    """(id, app) of the token's viewer, or None when Linear refuses it.  Raises LinearUnreachable
    when Linear could not be asked, so a rate limit or an outage never reads as a dead token."""
    q = json.dumps({"query": "{viewer{id app}}"}).encode()
    try:
        out = post(
            R.GRAPHQL_URL,
            q,
            {"Content-Type": "application/json", "Authorization": "Bearer " + token},
        )
    except R.LinearTokenError as e:
        status = getattr(e, "status", None)
        if status is None or status in (408, 429) or status >= 500:
            raise LinearUnreachable("Linear could not be asked about the token") from None
        return None
    v = ((out or {}).get("data") or {}).get("viewer") if isinstance(out, dict) else None
    if not isinstance(v, dict) or (out or {}).get("errors"):
        return None
    return v.get("id"), v.get("app")


def renew_operator(vault, post=R.default_post, now=None, margin_days=REFRESH_MARGIN_DAYS):
    """One row for the Operator's Linear app token.  Never raises;  never revokes."""
    now = time.time() if now is None else now
    row = {"credential": "operator-linear-app-token", "renewable": True, "checked_at": int(now)}
    works, expires, replaced = False, 0, False
    try:
        actor = vault.get(ACTOR_NAME)
        if not actor:
            raise RenewalError(f"{ACTOR_NAME} is not set, so a new token cannot be checked")
        stored = vault.get(TOKEN_NAME)
        expires_text = vault.get(EXPIRES_NAME)  # None only when the secret does not exist
        try:
            expires = int(expires_text or 0)
        except ValueError:
            expires = 0
        try:
            works = bool(stored) and viewer(stored, post) == (actor, True)
        except LinearUnreachable:
            if stored and expires - now > margin_days * DAY:
                # Linear did not answer (a rate limit or an outage).  The token has time left, so
                # nothing is minted on a guess;  the check is a warning until it stays unfinished.
                row.update(
                    status="warning",
                    outcome="Linear could not be asked;  the stored token is kept",
                    why="probe_unknown",
                    expires_at=expires,
                    stored_works=False,
                )
                return row
            works = False
        if works and expires - now > margin_days * DAY:
            row.update(status="ok", outcome="kept", expires_at=expires, stored_works=True)
            return row
        pair = (vault.get(PAIR[0]), vault.get(PAIR[1]))
        record = R.mint(SEAT, lambda _seat: pair, post)
        pair = None
        token = record["access_token"]
        if viewer(token, post) != (actor, True):
            raise RenewalError("the new token is not the pinned Operator app actor")
        vault.put(TOKEN_NAME, token, stored is not None)
        replaced = True
        vault.put(EXPIRES_NAME, str(int(record["expires_at"])), expires_text is not None)
        back = vault.get(TOKEN_NAME)
        if back != token or viewer(back, post) != (actor, True):
            raise RenewalError("the stored token did not read back working")
        row.update(
            status="ok", outcome="renewed", expires_at=int(record["expires_at"]), stored_works=True
        )
    except (RenewalError, R.LinearTokenError) as e:
        if replaced:
            # The new, checked token is already stored;  only a later step failed.  Report what
            # Infisical holds now, by asking it, not what it held before.
            try:
                now_stored = vault.get(TOKEN_NAME)
                works = bool(now_stored) and viewer(now_stored, post) == (actor, True)
            except RenewalError:
                works = False
            row.update(
                status="failed",
                outcome="replaced, but a later step failed",
                detail=str(e),
                stored_works=works,
                why="partial_renewal",
            )
        else:
            row.update(
                status="failed", outcome="kept last known good", detail=str(e), stored_works=works
            )
            if expires:
                row["expires_at"] = expires
    return row


# ---------------------------------------------------------------- what code cannot renew


def parse_time(text):
    """An ISO-8601 timestamp with `Z` or a numeric offset (or none, read as UTC) as epoch seconds,
    or None when it cannot be read."""
    if not isinstance(text, str) or not text.strip():
        return None
    value = text.strip()
    if value.endswith(("Z", "z")):
        value = value[:-1] + "+00:00"
    try:
        moment = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.UTC)
    return moment.timestamp()


ID_PREFIX_RE = re.compile(r"[0-9a-f]{8}")


def short_id(value):
    """A token id's first eight characters when they are a hex id (the registry's own form), else
    "":  rows say "not captured" or name a host where an id is missing."""
    text = str(value or "").strip().lower()[:8]
    return text if ID_PREFIX_RE.fullmatch(text) else ""


def watch_service_tokens(sidecar_dir, now=None):
    """One row per Infisical service token sidecar:  its name, expiry and status.  No values."""
    now = time.time() if now is None else now
    rows, seen = [], set()
    try:
        paths = sorted(Path(sidecar_dir).expanduser().glob("*.json"))
    except OSError:
        return [
            {
                "credential": "infisical-sidecars:folder",
                "renewable": False,
                "checked_at": int(now),
                "status": "failed",
                "outcome": "sidecar folder unreadable",
                "why": "unreadable_sidecar",
            }
        ]
    found = []
    for path in paths:
        try:
            meta = json.loads(path.read_text())
        except (OSError, ValueError):
            # A token whose metadata cannot be read would drop out of the watch;  name it instead.
            rows.append(
                {
                    "credential": "infisical-sidecar:" + path.stem,
                    "renewable": False,
                    "checked_at": int(now),
                    "status": "failed",
                    "outcome": "sidecar unreadable",
                    "why": "unreadable_sidecar",
                }
            )
            continue
        if not isinstance(meta, dict) or "expiresAt" not in meta or not meta.get("name"):
            continue
        name, token_id = str(meta["name"]), short_id(meta.get("id"))
        # The registrar's staging copy repeats a token's own sidecar:  same name, same id.  Two
        # grants that share a name are two tokens, so each keeps its own row.  A sidecar with no
        # id is told apart by its file.
        key = (name, token_id or "file:" + path.stem)
        if key in seen:
            continue
        seen.add(key)
        found.append((path, meta, name, token_id))
    grants = {}
    for _, _, name, _ in found:
        grants[name] = grants.get(name, 0) + 1
    for path, meta, name, token_id in found:
        credential = "infisical-service-token:" + name
        if grants[name] > 1:
            # The row's name depends on the grant, never on which file sorts first.
            credential += ":" + (token_id or path.stem)
        row = {"credential": credential, "renewable": False, "checked_at": int(now)}
        if token_id:
            row["token_id"] = token_id
        if meta["expiresAt"] is None:
            row.update(status="ok", outcome="no expiry")
        else:
            at = parse_time(meta["expiresAt"])
            if at is None:
                row.update(status="failed", outcome="expiry unreadable", why="unreadable_sidecar")
            else:
                left = (at - now) / DAY
                row["expires_at"] = int(at)
                status = "failed" if left <= FAIL_DAYS else "warning" if left <= WARN_DAYS else "ok"
                row.update(status=status, outcome=f"expires in {max(0, int(left))} days")
        rows.append(row)
    return rows


def classify(credential, expires_at, now, renewable=False):
    """A row for a credential with a known expiry (epoch seconds, or None for no expiry)."""
    row = {"credential": credential, "renewable": renewable, "checked_at": int(now)}
    if expires_at is None:
        row.update(status="ok", outcome="no expiry")
        return row
    left = (expires_at - now) / DAY
    row["expires_at"] = int(expires_at)
    status = "failed" if left <= FAIL_DAYS else "warning" if left <= WARN_DAYS else "ok"
    row.update(status=status, outcome=f"expires in {max(0, int(left))} days")
    return row


def watch_signins(now, run=None):
    """The sign-ins on this host that report their own state without showing a credential:
    Claude Code (`claude auth status`, which reports loginExpiresAt) and Codex (`codex login status`).
    A command that is not installed adds no row.  Only the fields named here are read."""
    run = default_run if run is None else run
    rows = []

    def check_failed(credential):
        return {
            "credential": credential,
            "renewable": False,
            "checked_at": int(now),
            "status": "warning",
            "outcome": "the status check did not finish",
            "why": "check_failed",
        }

    try:
        out = run(["claude", "auth", "status"])
    except (OSError, subprocess.SubprocessError):
        out = None
    if out is not None and out.returncode == 124:  # timed out or could not run
        rows.append(check_failed("signin:claude-code"))
    elif out is not None and out.returncode != 127:  # 127:  not installed
        try:
            doc = json.loads(out.stdout or "")
        except ValueError:
            doc = None
        logged_in = doc.get("loggedIn") if isinstance(doc, dict) else None
        # The CLI writes a JSON boolean;  a 1 means the same, and no other value does.
        if logged_in is True or (type(logged_in) is int and logged_in == 1):
            at = parse_time(doc.get("loginExpiresAt"))
            row = (
                classify("signin:claude-code", at, now)
                if at
                else {
                    "credential": "signin:claude-code",
                    "renewable": False,
                    "checked_at": int(now),
                    "status": "ok",
                    "outcome": "signed in, expiry not reported",
                }
            )
        else:
            row = {
                "credential": "signin:claude-code",
                "renewable": False,
                "checked_at": int(now),
                "status": "failed",
                "outcome": "not signed in",
                "why": "signed_out",
            }
        rows.append(row)
    try:
        out = run(["codex", "login", "status"])
    except (OSError, subprocess.SubprocessError):
        out = None
    if out is not None and out.returncode == 124:
        rows.append(check_failed("signin:codex"))
    elif out is not None and out.returncode != 127:
        signed_in = out.returncode == 0 and "logged in" in (out.stdout + out.stderr).lower()
        rows.append(
            {
                "credential": "signin:codex",
                "renewable": False,
                "checked_at": int(now),
                "status": "ok" if signed_in else "failed",
                "outcome": "signed in (no expiry reported)" if signed_in else "not signed in",
                **({} if signed_in else {"why": "signed_out"}),
            }
        )
    return rows


# The registry's own words for a grant that is over.  Anything else is treated as live.
ENDED = ("expired", "deleted", "revoked", "spent", "superseded", "retired", "replaced")
# Words a grant that was replaced but not yet revoked starts with:  such a row is still live when it
# says so ("superseded by X ... This token stays live until the consumer is rebound").
SUPERSEDED = ("superseded", "replaced", "retired")
STILL_LIVE = ("stays live", "still live", "remains live")


def registry_ended(status):
    """Whether a registry status says the grant is over."""
    low = str(status).strip().lower()
    if not low.startswith(ENDED):
        return False
    return not (low.startswith(SUPERSEDED) and any(words in low for words in STILL_LIVE))


REGISTRY_TOKEN_ACCOUNT = "credential-renewal-sheet-ro"
# Reads the Fleet Reference sheet's token tab through Fleet-OPS's one sheet client and prints
# [name, id, expires, status] for each row:  metadata only, never a credential.
REGISTRY_JS = r"""
import { pathToFileURL } from 'node:url';
import { join } from 'node:path';
const { api } = await import(pathToFileURL(join(process.env.FLEET_OPS_ROOT, 'scripts/fleet-sheet/sa.mjs')).href);
const all = await api('/values/' + encodeURIComponent('Infisical Service Tokens!A:T'));
const rows = all.values || [];
const h = rows[0] || [];
const col = name => h.indexOf(name);
const [n, i, e, s] = [col('Token'), col('Token ID'), col('Expires (UTC)'), col('Status')];
if ([n, i, e, s].some(x => x < 0)) { console.error('header_mismatch'); process.exit(3); }
console.log(JSON.stringify(rows.slice(1).map(r => [r[n] || '', r[i] || '', r[e] || '', (r[s] || '').slice(0, 400)])));
"""


def fleet_ops_root():
    """The Fleet-OPS checkout:  FLEET_OPS_ROOT, else FLEET_CODE_ROOT/Fleet-OPS, else ~/Code/Fleet-OPS."""
    if os.environ.get("FLEET_OPS_ROOT"):
        return os.environ["FLEET_OPS_ROOT"]
    code = os.environ.get("FLEET_CODE_ROOT") or str(Path.home() / "Code")
    return str(Path(code) / "Fleet-OPS")


def default_registry(sidecar_dir=SIDECAR_DIR):
    """The registry rows, or None when the sheet cannot be read.  The sheet client's own Infisical
    binding is this job's token, passed only in the child's environment;  its project comes from
    the token's own metadata sidecar."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import fleet_infisical

    try:
        meta = json.loads(
            (Path(sidecar_dir).expanduser() / (REGISTRY_TOKEN_ACCOUNT + ".json")).read_text()
        )
        # Sidecars name the project `projectId` (older registrar) or `workspace` (newer).
        project = (meta.get("projectId") or meta.get("workspace")) if isinstance(meta, dict) else ""
    except (OSError, ValueError, KeyError):
        return None
    reader = fleet_infisical.token_from_store(REGISTRY_TOKEN_ACCOUNT)[0]
    if not reader or not project:
        return None
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "USER", "LANG")}
    env.update(
        INFISICAL_TOKEN=reader,
        INFISICAL_FLEET_OPS_PROJECT_ID=str(project),
        FLEET_OPS_ROOT=fleet_ops_root(),
    )
    reader = None
    try:
        p = subprocess.run(
            ["node", "--input-type=module", "-"],
            input=REGISTRY_JS,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    try:
        rows = json.loads(p.stdout)
    except ValueError:
        return None
    return rows if isinstance(rows, list) else None


def watch_registry(rows, watched, now):
    """Rows for every live registered token not already watched through a sidecar here:  the Mac's
    keychain tokens and every other host's included.  `watched` holds (name, id) pairs for sidecars
    with a token id, and plain names for sidecars without one;  a registry row is skipped only for
    the same grant (or, with no readable id, its name), so a live grant that shares a name with a
    sidecar but has another id is watched.
    A live row first seen past its expiry, or with under a day left, is a warning (a stale registry,
    or a deliberate short grant);  one that was already failing stays failing (`carry_failures`)."""
    pairs = {w for w in watched if isinstance(w, tuple)}
    plain = {w for w in watched if isinstance(w, str)}
    names = plain | {n for n, _ in pairs}
    if rows is None:
        return [
            {
                "credential": "registry:fleet-reference-sheet",
                "renewable": False,
                "checked_at": int(now),
                "status": "warning",
                "outcome": "registry not readable",
                "why": "unreadable",
            }
        ]
    out = []
    for r in rows:
        if not isinstance(r, list) or len(r) != 4:
            continue
        name, ident, expires, status = (str(x) for x in r)
        if not name or registry_ended(status):
            continue
        rid = short_id(ident)
        if name in names and (not rid or (name, rid) in pairs):
            # The same grant as a sidecar here, or a row whose id cannot tell it apart.  A row
            # with a readable id is compared by id even against a sidecar that has none, so a
            # live grant never hides behind a name match (a duplicate row is the lesser harm).
            continue
        if expires.strip().lower() == "never":
            continue
        at = parse_time(expires.strip())
        if at is None:
            # A live grant whose expiry the registry does not state is named, not dropped.
            out.append(
                {
                    "credential": f"registry-token:{name}:{ident[:8]}",
                    "renewable": False,
                    "checked_at": int(now),
                    "status": "warning",
                    "outcome": "expiry unreadable",
                    "why": "unreadable_expiry",
                }
            )
            continue
        row = classify(f"registry-token:{name}:{ident[:8]}", at, now)
        if at <= now:
            row.update(
                status="warning",
                outcome="registry says live but the grant has expired",
                why="stale_registry",
            )
        elif at - now <= DAY:
            # A grant with under a day left is almost always a deliberate one-hour or one-day
            # grant;  a long-lived one already failed every run for the six days before this.
            row.update(status="warning", outcome="under a day left", why="short_grant")
        out.append(row)
    return out


# ---------------------------------------------------------------- the listener bridge


# Infisical answers a service token's own metadata here;  a revoked, deleted or unknown token gets a
# 4xx.  A credential's expiry alone cannot show that it was revoked, so this job asks about its own
# two tokens every run (it never asks with another consumer's token).
SERVICE_TOKEN_API = "https://app.infisical.com/api/v2/service-token"
OWN_TOKENS = (TOKEN_ACCOUNT, REGISTRY_TOKEN_ACCOUNT)


def default_probe(account, http=default_http):
    """The HTTP status Infisical gives this job's own token `account`:  -1 when the token is not in
    the store, 0 when Infisical could not be reached."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import fleet_infisical

    reader = fleet_infisical.token_from_store(account)[0]
    if not reader:
        return -1
    headers = {"Authorization": "Bearer " + bearer(reader), "User-Agent": USER_AGENT}
    reader = None
    return http("GET", SERVICE_TOKEN_API, None, headers)[0]


def watch_own_tokens(now, probe=default_probe):
    """One row per token this job holds:  rejected is a failure, an unfinished check a warning."""
    rows = []
    for account in OWN_TOKENS:
        status = probe(account)
        row = {"credential": f"own-token:{account}", "renewable": False, "checked_at": int(now)}
        if status == 200:
            row.update(status="ok", outcome="accepted")
        elif status == -1:
            row.update(status="failed", outcome="not in the token store", why="rejected")
        elif 400 <= status < 500 and status not in (408, 429):
            # A timeout (408) or a rate limit (429) says nothing about the token.
            row.update(status="failed", outcome=f"rejected (HTTP {status})", why="rejected")
        else:
            row.update(status="warning", outcome="check did not finish", why="probe_unknown")
        rows.append(row)
    return rows


def default_run(argv):
    """Run a command and never raise, so one stuck `docker` call cannot stop the status from being
    written.  A missing binary is exit 127 (not installed);  a timeout or any other failure to run
    is exit 124, so callers can tell "absent" from "the check itself failed"."""
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
    except FileNotFoundError as e:
        return subprocess.CompletedProcess(argv, 127, "", type(e).__name__)
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(argv, 124, "", type(e).__name__)


def mirror_state(run=default_run):
    """The mirror engine's state from `daemon status --json`, which nests the daemon's own
    status document under `status`;  None when it cannot be read (docker missing, stuck or the
    answer of another shape)."""
    try:
        out = run(
            [
                "docker",
                "exec",
                LISTENER,
                "python3",
                "/app/scripts/simple-chat",
                "daemon",
                "status",
                "--json",
            ]
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    try:
        doc = json.loads(out.stdout) or {}
        state = ((doc.get("status") or {}).get("linear_comments") or {}).get("state")
    except (ValueError, AttributeError, TypeError):
        return None
    return state if isinstance(state, str) and state else None


def bridge_reload(row, previous, now, run=default_run, state=MIRROR_UNREAD):
    """SIGHUP the listener once when its mirror stopped and the stored token works.  `state` is
    the mirror's state when the caller already read it."""
    if not row.get("stored_works"):
        return None
    if state is MIRROR_UNREAD:
        state = mirror_state(run)
    if state not in MIRROR_STOPPED:
        return None
    last = (previous or {}).get("last_reload_at") or 0
    if now - last < RELOAD_EVERY_S:
        return None
    out = run(["docker", "kill", "--signal=HUP", LISTENER])
    return int(now) if out.returncode == 0 else None


def mirror_row(state, reloaded, now, previous=None):
    """One row for the Operator's Linear comment mirror (AFC-1103).  Running, or switched off on
    purpose, is ok.  A mirror the job just asked the listener to rebuild is a warning for that run
    only:  the planned bridge stops it for under an hour once a month.  Stopped otherwise (still
    stopped a run after the reload, even when the job asked again, never built, or its token does
    not work) is a failure.  A state that cannot be read is a warning, and a failure once it stays
    unread (UNKNOWN_FAIL_AFTER)."""
    row = {"credential": "linear-mirror", "renewable": False, "checked_at": int(now)}
    was_stopped = any(
        isinstance(old, dict)
        and old.get("credential") == "linear-mirror"
        and old.get("why") in ("mirror_reloading", "mirror_down")
        for old in (previous or {}).get("rows") or []
    )
    if state in MIRROR_FINE:
        row.update(status="ok", outcome="running" if state == "running" else "switched off")
    elif state is None:
        row.update(status="warning", outcome="state could not be read", why="mirror_unreadable")
    elif reloaded and not was_stopped:
        row.update(
            status="warning",
            outcome="stopped;  the listener was asked to rebuild it",
            why="mirror_reloading",
        )
    else:
        row.update(status="failed", outcome="not running", why="mirror_down")
    return row


# ---------------------------------------------------------------- certificates


# The public certificates code on this host serves.  Only the certificate's end date is read
# (`openssl x509 -enddate`), never a key file;  a path that does not exist on this host adds no row.
# The wake router's front serves the copy the root timer afc-wake-tls-renew keeps in /etc
# (AFC-1111);  the home copy older installs made is watched until it is removed.
CERTIFICATES = (
    ("wake-router-tls", "/etc/afc-wake-router/tls/cert.pem"),
    ("wake-router-tls-home-copy", "~/.local/state/afc-wake-router/tls/cert.pem"),
)
CERT_TIME = "%b %d %H:%M:%S %Y %Z"


def watch_certificates(now, run=None, certificates=CERTIFICATES):
    """One row per certificate:  its notAfter, classified like any other expiry.  This job does
    not renew them:  the wake router's is renewed by the root timer afc-wake-tls-renew, because
    `tailscale cert` refuses this account (docs/credential-renewal.md)."""
    run = default_run if run is None else run
    rows = []
    for label, path in certificates:
        cert = Path(path).expanduser()
        if not cert.is_file():
            continue
        credential = "certificate:" + label
        try:
            out = run(["openssl", "x509", "-enddate", "-noout", "-in", str(cert)])
        except (OSError, subprocess.SubprocessError):
            out = None
        at = None
        text = (out.stdout or "").strip() if out is not None and out.returncode == 0 else ""
        if text.startswith("notAfter="):
            try:
                moment = datetime.datetime.strptime(
                    " ".join(text[len("notAfter=") :].split()), CERT_TIME
                )
                at = moment.replace(tzinfo=datetime.UTC).timestamp()
            except ValueError:
                at = None
        if at is None:
            rows.append(
                {
                    "credential": credential,
                    "renewable": False,
                    "checked_at": int(now),
                    "status": "warning",
                    "outcome": "its end date could not be read",
                    "why": "cert_unreadable",
                }
            )
            continue
        rows.append(classify(credential, at, now))
    return rows


# ---------------------------------------------------------------- holding an alert (AFC-1103)


# A check that did not finish is a warning, and a failure once it has not finished for this long:
# about six hourly runs, or two for the mirror, whose silence stops Linear comments.
UNKNOWN_FAIL_AFTER = {
    "probe_unknown": 5.5 * 3600,
    "unreadable": 5.5 * 3600,
    "cert_unreadable": 5.5 * 3600,
    "mirror_unreadable": 1.5 * 3600,
}
# Warnings the registry gives a grant near or past its end;  they hold a failure that came first.
EXPIRY_WARNINGS = ("short_grant", "stale_registry")


def carry_failures(rows, previous, now, registry_read):
    """Hold failures across runs, in place, and answer the state to keep for the next run.

    - A credential that failed last run and now reads as a warning because its grant has under a
      day left, or has expired while the registry still calls it live, stays failed.  It clears
      only when the registry calls it ended (the row goes away) or a new grant replaces it.
    - When the registry could not be read this run, every failed registry row of the last run is
      kept as it was, so an unread sheet never posts an all-clear.
    - A check that did not finish (UNKNOWN_FAIL_AFTER) fails once it has stayed unfinished that long,
      and at once when it was failing at the last run.
    """
    previous = previous if isinstance(previous, dict) else {}
    failed_before = previous.get("failed_since")
    failed_before = failed_before if isinstance(failed_before, dict) else {}
    unknown_before = previous.get("unknown_since")
    unknown_before = unknown_before if isinstance(unknown_before, dict) else {}
    if not registry_read:
        present = {r["credential"] for r in rows}
        for old in previous.get("rows") or []:
            if (
                isinstance(old, dict)
                and str(old.get("credential", "")).startswith("registry-token:")
                and old.get("status") == "failed"
                and old["credential"] not in present
            ):
                rows.append(dict(old, carried=True))
    unknown_since = {}
    for row in rows:
        name, why = row["credential"], row.get("why")
        if row["status"] == "warning" and why in EXPIRY_WARNINGS and name in failed_before:
            row["status"] = "failed"
            if row.get("expires_at") is not None and row["expires_at"] <= now:
                row.update(
                    outcome="expired, and the registry still calls it live", why="expired_live"
                )
            else:
                row.pop("why", None)  # the same words as the week before:  nothing new to post
        if why in UNKNOWN_FAIL_AFTER and row["status"] == "warning" and name in failed_before:
            # A reading that did not finish cannot clear a known failure.
            row.update(
                status="failed",
                held=True,
                outcome=row.get("outcome", "") + ";  it was failing before",
            )
        if why in UNKNOWN_FAIL_AFTER and row["status"] == "warning":
            since = unknown_before.get(name)
            since = since if isinstance(since, (int, float)) and since <= now else now
            unknown_since[name] = int(since)
            if now - since >= UNKNOWN_FAIL_AFTER[why]:
                row.update(status="failed", repeated=True)
    failed_since = {}
    for row in rows:
        if row["status"] == "failed":
            since = failed_before.get(row["credential"])
            failed_since[row["credential"]] = int(
                since if isinstance(since, (int, float)) and since <= now else now
            )
    return {"failed_since": failed_since, "unknown_since": unknown_since}


# ---------------------------------------------------------------- the job


def write_status(path, doc):
    path = Path(path).expanduser()
    if path.parent.is_symlink():
        raise OSError(f"refusing a symlinked status folder: {path.parent}")
    if not path.parent.exists():
        path.parent.mkdir(mode=0o700, parents=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".renewal.")
    with os.fdopen(fd, "w") as f:
        json.dump(doc, f, indent=1, sort_keys=True)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def read_status(path):
    try:
        doc = json.loads(Path(path).expanduser().read_text())
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def build_parser():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--status", default=os.environ.get("CREDENTIAL_RENEWAL_STATUS", DEFAULT_STATUS))
    ap.add_argument("--sidecars", default=SIDECAR_DIR)
    ap.add_argument("--no-reload", action="store_true", help="never signal the listener")
    ap.add_argument("--no-registry", action="store_true", help="skip the Fleet Reference sheet")
    return ap


def main(
    argv=None,
    *,
    token_reader=None,
    http=default_http,
    post=R.default_post,
    run=default_run,
    registry=None,
    probe=None,
    now=None,
    certificates=CERTIFICATES,
):
    args = build_parser().parse_args(argv)
    now = time.time() if now is None else now
    if token_reader is None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        import fleet_infisical

        def token_reader():
            return fleet_infisical.token_from_store(TOKEN_ACCOUNT)[0]

    previous = read_status(args.status)
    token = token_reader()
    if token:
        row = renew_operator(Vault(token, http), post, now)
    else:
        row = {
            "credential": "operator-linear-app-token",
            "renewable": True,
            "checked_at": int(now),
            "status": "failed",
            "outcome": "not checked",
            "detail": f"the job's own service token ({TOKEN_ACCOUNT}) is not in the token store",
        }
    token = None
    sidecar_rows = watch_service_tokens(args.sidecars, now)
    # The grants a sidecar already covers;  only token rows count, so a folder-level row never
    # matches.  A sidecar with a token id covers that grant only;  one without covers its name.
    watched = set()
    for r in sidecar_rows:
        if r["credential"].startswith("infisical-service-token:"):
            name = r["credential"].split(":")[1]
            watched.add((name, r["token_id"]) if r.get("token_id") else name)
    rows = [row] + watch_own_tokens(now, probe or default_probe) + sidecar_rows
    rows += watch_signins(now, run)
    rows += watch_certificates(now, run, certificates)
    # A sheet skipped on purpose (--no-registry) is not an unread one:  nothing is carried.
    registry_read = bool(args.no_registry)
    if not args.no_registry:
        found = (registry or default_registry)()
        registry_read = found is not None
        rows += watch_registry(found, watched, now)
    state = mirror_state(run)
    reloaded = None
    if not args.no_reload:
        reloaded = bridge_reload(row, previous, now, run, state=state)
    rows.append(mirror_row(state, reloaded, now, previous))
    held = carry_failures(rows, previous, now, registry_read)
    doc = {
        "schema": 1,
        "checked_at": int(now),
        "rows": rows,
        "last_reload_at": reloaded or previous.get("last_reload_at"),
        **held,
    }
    write_status(args.status, doc)
    for r in rows:
        print(f"{r['credential']}: {r['status']} ({r['outcome']})")
    return 1 if any(r["status"] == "failed" for r in rows) else 0


CRASHED = 70  # EX_SOFTWARE:  outside the unit's SuccessExitStatus, so a crash is a failed unit


def guarded_main(argv=None, **kw):
    """main(), with a crash turned into a failed `renewal-run` row the doctor posts.  The row names
    the exception's class only:  a message can carry a response body.  The last run's rows are
    kept beside it, so a crash never reads as an all-clear."""
    try:
        return main(argv, **kw)
    except Exception as exc:  # noqa: BLE001
        now = time.time() if kw.get("now") is None else kw["now"]
        name = type(exc).__name__
        print(f"credential-renewal: the job crashed ({name})", file=sys.stderr)
        try:
            args, _ = build_parser().parse_known_args(argv)
            previous = read_status(args.status)
            rows = [
                r
                for r in previous.get("rows") or []
                if isinstance(r, dict) and r.get("credential") != "renewal-run"
            ]
            rows.append(
                {
                    "credential": "renewal-run",
                    "renewable": False,
                    "checked_at": int(now),
                    "status": "failed",
                    "outcome": f"crashed ({name})",
                    "why": "crashed",
                }
            )
            doc = dict(previous, rows=rows, checked_at=int(now), schema=1)
            write_status(args.status, doc)
        except Exception as inner:  # noqa: BLE001
            # The status stays as it was;  the doctor fails a status that stops changing.
            print(
                f"credential-renewal: status not written ({type(inner).__name__})", file=sys.stderr
            )
        return CRASHED


if __name__ == "__main__":
    sys.exit(guarded_main())
