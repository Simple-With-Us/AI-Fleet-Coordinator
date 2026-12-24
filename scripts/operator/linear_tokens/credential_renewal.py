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
   within FAIL_DAYS (or past it) a failure.

The results go to one status file.  fleet-tools-doctor reads it, and a failure becomes a FAIL row,
which the doctor's change posting reports to the owner once, when the set of failures changes.

The deployed listener keeps a healthy mirror engine on reload, and builds a new one only when the
old one stopped.  So when the mirror has stopped and the stored token works, this job sends the
listener one SIGHUP (at most once per RELOAD_EVERY_S) so it rebuilds with the stored token.

Nothing here prints, logs or stores a token or secret value:  output names credentials and
outcomes only.  Exit codes: 0 ok, 1 a renewal failed or a credential is about to expire, 2 refused.
"""

import argparse
import calendar
import json
import os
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
RELOAD_EVERY_S = 6 * 3600
MIRROR_STOPPED = frozenset({"stopped", "credential_refused"})
DEFAULT_STATUS = "~/.local/state/fleet-tools/credential-renewal.json"
SIDECAR_DIR = "~/.config/infisical"


class RenewalError(Exception):
    """The message never contains a response body, a token or a secret."""


# ---------------------------------------------------------------- Infisical, by name only


def bearer(token):
    """The legacy four-part service token authenticates with its first three parts."""
    parts = token.split(".")
    return ".".join(parts[:3]) if len(parts) == 4 else token


def default_http(method, url, body, headers):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}
    except (urllib.error.URLError, TimeoutError, ValueError):
        return 0, {}


class Vault:
    """Named reads and writes in one Infisical folder.  Never lists the folder."""

    def __init__(self, token, http=default_http):
        self._headers = {
            "Authorization": "Bearer " + bearer(token),
            "Content-Type": "application/json",
            "User-Agent": "fleet-credential-renewal",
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
        value = ((out or {}).get("secret") or {}).get("secretValue")
        return value if isinstance(value, str) else None

    def put(self, name, value, exists):
        body = dict(self._query, type="shared", secretValue=value)
        status, _ = self._http(
            "PATCH" if exists else "POST", INFISICAL_API + name, body, self._headers
        )
        if status != 200:
            raise RenewalError(f"Infisical write of {name} failed (HTTP {status})")


# ---------------------------------------------------------------- Linear


def viewer(token, post=R.default_post):
    """(id, app) of the token's viewer, or None when Linear refuses it."""
    q = json.dumps({"query": "{viewer{id app}}"}).encode()
    try:
        out = post(
            R.GRAPHQL_URL,
            q,
            {"Content-Type": "application/json", "Authorization": "Bearer " + token},
        )
    except R.LinearTokenError:
        return None
    v = ((out or {}).get("data") or {}).get("viewer") if isinstance(out, dict) else None
    if not isinstance(v, dict) or (out or {}).get("errors"):
        return None
    return v.get("id"), v.get("app")


def renew_operator(vault, post=R.default_post, now=None, margin_days=REFRESH_MARGIN_DAYS):
    """One row for the Operator's Linear app token.  Never raises;  never revokes."""
    now = time.time() if now is None else now
    row = {"credential": "operator-linear-app-token", "renewable": True, "checked_at": int(now)}
    works, expires = False, 0
    try:
        actor = vault.get(ACTOR_NAME)
        if not actor:
            raise RenewalError(f"{ACTOR_NAME} is not set, so a new token cannot be checked")
        stored = vault.get(TOKEN_NAME)
        try:
            expires = int(vault.get(EXPIRES_NAME) or 0)
        except ValueError:
            expires = 0
        works = bool(stored) and viewer(stored, post) == (actor, True)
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
        vault.put(EXPIRES_NAME, str(int(record["expires_at"])), expires > 0)
        back = vault.get(TOKEN_NAME)
        if back != token or viewer(back, post) != (actor, True):
            raise RenewalError("the stored token did not read back working")
        row.update(
            status="ok", outcome="renewed", expires_at=int(record["expires_at"]), stored_works=True
        )
    except (RenewalError, R.LinearTokenError) as e:
        row.update(
            status="failed", outcome="kept last known good", detail=str(e), stored_works=works
        )
        if expires:
            row["expires_at"] = expires
    return row


# ---------------------------------------------------------------- what code cannot renew


def parse_time(text):
    """An Infisical UTC timestamp as epoch seconds, or None."""
    try:
        return calendar.timegm(time.strptime(text[:19], "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return None


def watch_service_tokens(sidecar_dir, now=None):
    """One row per Infisical service token sidecar:  its name, expiry and status.  No values."""
    now = time.time() if now is None else now
    rows, seen = [], set()
    for path in sorted(Path(sidecar_dir).expanduser().glob("*.json")):
        try:
            meta = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict) or "expiresAt" not in meta or not meta.get("name"):
            continue
        if meta["name"] in seen:  # the registrar's staging copy repeats a token's own sidecar
            continue
        seen.add(meta["name"])
        row = {
            "credential": "infisical-service-token:" + str(meta["name"]),
            "renewable": False,
            "checked_at": int(now),
        }
        if meta["expiresAt"] is None:
            row.update(status="ok", outcome="no expiry")
        else:
            at = parse_time(meta["expiresAt"])
            if at is None:
                row.update(status="warning", outcome="expiry unreadable")
            else:
                left = (at - now) / DAY
                row["expires_at"] = int(at)
                status = "failed" if left <= FAIL_DAYS else "warning" if left <= WARN_DAYS else "ok"
                row.update(status=status, outcome=f"expires in {max(0, int(left))} days")
        rows.append(row)
    return rows


# ---------------------------------------------------------------- the listener bridge


def default_run(argv):
    return subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)


def mirror_state(run=default_run):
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
    if out.returncode != 0:
        return None
    try:
        return ((json.loads(out.stdout) or {}).get("linear_comments") or {}).get("state")
    except (ValueError, AttributeError):
        return None


def bridge_reload(row, previous, now, run=default_run):
    """SIGHUP the listener once when its mirror stopped and the stored token works."""
    if not row.get("stored_works"):
        return None
    state = mirror_state(run)
    if state not in MIRROR_STOPPED:
        return None
    last = (previous or {}).get("last_reload_at") or 0
    if now - last < RELOAD_EVERY_S:
        return None
    out = run(["docker", "kill", "--signal=HUP", LISTENER])
    return int(now) if out.returncode == 0 else None


# ---------------------------------------------------------------- the job


def write_status(path, doc):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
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


def main(
    argv=None,
    *,
    token_reader=None,
    http=default_http,
    post=R.default_post,
    run=default_run,
    now=None,
):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--status", default=os.environ.get("CREDENTIAL_RENEWAL_STATUS", DEFAULT_STATUS))
    ap.add_argument("--sidecars", default=SIDECAR_DIR)
    ap.add_argument("--no-reload", action="store_true", help="never signal the listener")
    args = ap.parse_args(argv)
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
    rows = [row] + watch_service_tokens(args.sidecars, now)
    doc = {
        "schema": 1,
        "checked_at": int(now),
        "rows": rows,
        "last_reload_at": previous.get("last_reload_at"),
    }
    if not args.no_reload:
        reloaded = bridge_reload(row, previous, now, run)
        if reloaded:
            doc["last_reload_at"] = reloaded
    write_status(args.status, doc)
    for r in rows:
        print(f"{r['credential']}: {r['status']} ({r['outcome']})")
    return 1 if any(r["status"] == "failed" for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
