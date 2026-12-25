"""Linear bot-app token refresh for the Operator.

Each seat has its own Linear app.  A token comes from the client-credentials grant
(scope read, write, app:assignable, app:mentionable) and lasts 30 days.  This module keeps a private
cache of those tokens and renews any that has less than REFRESH_MARGIN_DAYS left.

Rules, from the owner's instructions of 2026-11-28:  bot apps only (never a personal
OAuth token), Infisical-only credentials through a loader the caller supplies, no token
or secret value is ever printed or logged, and results name seats and outcomes only.

Offline by design:  nothing here installs a job or deploys.  The Mac launchd job
com.jay.operator-linear-token-refresh runs it; the old linear-cache-refresh job is retired.
"""

import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

TOKEN_URL = "https://api.linear.app/oauth/token"
GRAPHQL_URL = "https://api.linear.app/graphql"
SCOPE = "read,write,app:assignable,app:mentionable"
# A seat whose app was never granted the shared string mints its own least scope, the same string the hosted
# Worker uses (src/linear.js SEAT_MINT_SCOPES), because a different string revokes every token the app holds.
# DUET: new app, hosted Worker mints read,write,app:assignable.
# Seats whose app holds a narrower grant than SCOPE (a different scope string revokes the app tokens).
# Same values as SEAT_MINT_SCOPES in scripts/simple-tools-mcp/src/linear.js (MA, BF-TRADER and DUET).
# MA's string is its installation's own grant, recorded 2026-10-29;  it differs from the others, and
# minting MA with any other string revokes its tokens (the 2026-12-08 to 2026-12-14 outages).
SEAT_SCOPES = {
    "MA": "comments:create,issues:create,read,write",
    "DUET": "read,write,app:assignable",
    "BF-TRADER": "read,write,app:assignable",
    # The Operator's own app, minted for its Linear comment mirror (credential_renewal.py, AFC-1089).
    # Its live token was minted read,write on 2026-12-24;  any other string would revoke it.
    "OPERATOR": "read,write",
}
REQUIRED_SCOPES = frozenset({"read", "write"})
REFRESH_MARGIN_DAYS = 10
# Skipped on purpose:  BF-BUILDER is a retired seat with no client credentials.  MA was
# skipped here until 2026-12-15 (an owner-approved replacement lock);  Jay's directive of
# 2026-12-15 -  the Operator refreshes ALL Linear tokens for Fleet Tools, automatically
# and regularly -  supersedes that, so MA is covered above with its own grant string.
SKIP_SEATS = frozenset({"BF-BUILDER"})
NO_CREDENTIALS = "no client credentials for seat "
# The seat whose Linear app the nightly fleet RAG ingest reads Linear as.  Owner decision
# 2026-11-28 ("Both"): the Operator owns the identity.  GB-ORACLE owns the ingest (its alerts
# are tagged GB-ORACLE) and scripts/fleet_rag/nightly_job.py already accepts that pair.
RAG_INGEST_SEAT = "GB-ORACLE"


class LinearTokenError(Exception):
    """The message never contains a response body, a token or a secret."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def seat_code(seat):
    s = seat.upper()
    if not re.fullmatch(r"[A-Z0-9]+(?:-[A-Z0-9]+)*", s):
        raise LinearTokenError("explicit seat code required")
    return s


def default_post(url, data, headers):
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise LinearTokenError("linear refused the request", status=e.code) from None
    except (OSError, http.client.HTTPException, ValueError):
        # URLError, a timeout, a reset connection or a server that hung up (RemoteDisconnected).
        raise LinearTokenError("linear request failed") from None


def mint(seat, loader, post=default_post, *, expected_identity=None):
    """Mint a fresh token for one seat's own app.  loader(seat) returns (client_id, secret)."""
    seat = seat_code(seat)
    cid, secret = loader(seat)
    if not cid or not secret:
        raise LinearTokenError(NO_CREDENTIALS + seat)
    body = urllib.parse.urlencode(
        {
            "grant_type": "client_credentials",
            "client_id": cid,
            "client_secret": secret,
            "scope": SEAT_SCOPES.get(seat, SCOPE),
        }
    ).encode()
    out = post(TOKEN_URL, body, {"Content-Type": "application/x-www-form-urlencoded"})
    token = out.get("access_token")
    granted = set((out.get("scope") or "").replace(",", " ").split())
    if not token or not REQUIRED_SCOPES <= granted:
        raise LinearTokenError("minted token for " + seat + " lacks read and write scope")
    try:
        expires_in = int(out["expires_in"])
    except (KeyError, TypeError, ValueError):
        raise LinearTokenError("minted token for " + seat + " has no expiry") from None
    if expected_identity is not None and expires_in <= 0:
        raise LinearTokenError("minted token expiry unverified")
    query = "{viewer{name}}"
    if expected_identity is not None:
        query = "{viewer{name id app} organization{id}}"
    q = json.dumps({"query": query}).encode()
    v = post(
        GRAPHQL_URL, q, {"Content-Type": "application/json", "Authorization": "Bearer " + token}
    )
    data = (v.get("data") or {}) if isinstance(v, dict) else {}
    viewer = (data.get("viewer") or {}) if isinstance(data, dict) else {}
    if expected_identity is not None:
        workspace = (data.get("organization") or {}) if isinstance(data, dict) else {}
        if (
            not isinstance(v, dict)
            or v.get("errors")
            or not isinstance(viewer, dict)
            or not isinstance(workspace, dict)
            or viewer.get("app") is not True
            or (viewer.get("id"), workspace.get("id")) != expected_identity
        ):
            raise LinearTokenError("app/workspace identity unverified")
    name = viewer.get("name") if isinstance(viewer, dict) else None
    if not name:
        raise LinearTokenError("minted token for " + seat + " does not identify an app user")
    now = time.time()
    record = {
        "access_token": token,
        "token_type": out.get("token_type", "Bearer"),
        "expires_in": expires_in,
        "scope": out.get("scope"),
        "minted_at": now,
        "expires_at": now + expires_in,
        "viewer": {"name": name},
    }
    if expected_identity is not None:
        record["cache_generation"] = uuid.uuid4().hex
    return record


def cache_path(cache_dir, seat):
    return Path(cache_dir) / (seat_code(seat) + ".token")


def read_cached(cache_dir, seat):
    try:
        return json.loads(cache_path(cache_dir, seat).read_text())
    except (OSError, ValueError):
        return None


def write_cached(cache_dir, seat, record, previous=None):
    d = Path(cache_dir)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(d, 0o700)
    merged = dict(previous or {})
    merged.update(record)
    if "cache_generation" not in record:
        merged.pop("cache_generation", None)
    merged["mint_count"] = int((previous or {}).get("mint_count", 0)) + 1
    final = cache_path(d, seat)
    tmp = final.with_suffix(".token.new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(merged))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, final)
    dfd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def needs_refresh(record, now=None, margin_days=REFRESH_MARGIN_DAYS):
    now = time.time() if now is None else now
    if not record or not record.get("access_token"):
        return True
    return float(record.get("expires_at", 0)) < now + margin_days * 86400


def refresh_seat(
    seat, cache_dir, loader, post=default_post, now=None, *, expected_identity=None, receipts=None
):
    """Return "kept", "refreshed" or "failed:<reason>".  Never returns a value from the token."""
    seat = seat_code(seat)
    if receipts is not None:
        receipts.pop(seat, None)
    if seat in SKIP_SEATS:
        return "skipped"
    old = read_cached(cache_dir, seat)
    if not needs_refresh(old, now):
        return "kept"
    try:
        record = mint(seat, loader, post, expected_identity=expected_identity)
    except LinearTokenError as e:
        if str(e).startswith(NO_CREDENTIALS):
            return "warning:" + str(e)  # an unregistered seat is reported, not a failed run
        return "failed:" + str(e) + ("" if e.status is None else " (HTTP %d)" % e.status)
    except Exception as e:  # a loader or transport error must not abort the batch
        # Only the exception type is reported: its message could carry a credential.
        return "failed:" + type(e).__name__
    try:
        write_cached(cache_dir, seat, record, old)
    except OSError:
        return "failed:cache write"
    if expected_identity is not None and receipts is not None:
        receipts[seat] = {
            "state": "verified",
            "cacheGeneration": record["cache_generation"],
            "verifiedAt": int(time.time() if now is None else now),
            "expiresAt": int(record["expires_at"]),
        }
    return "refreshed"


def refresh_all(
    seats, cache_dir, loader, post=default_post, now=None, *, expected=None, receipts=None
):
    return {
        seat_code(s): refresh_seat(
            s,
            cache_dir,
            loader,
            post,
            now,
            expected_identity=(expected or {}).get(seat_code(s)),
            receipts=receipts,
        )
        for s in seats
    }


ALERT_DAYS = 7


def seat_status(record, now=None):
    """Health of one cached token for Muster.  Names, state and days only; never a value."""
    now = time.time() if now is None else now
    if not record or not record.get("access_token"):
        return {"state": "missing", "days_left": None, "alert": True}
    days = (float(record.get("expires_at", 0)) - now) / 86400
    scope = set((record.get("scope") or "").replace(",", " ").split())
    if days <= 0:
        state = "expired"
    elif not REQUIRED_SCOPES <= scope:
        state = "no_write_scope"
    elif days < ALERT_DAYS:
        state = "near_expiry"
    else:
        state = "ok"
    return {
        "state": state,
        "days_left": round(days, 1),
        "alert": state != "ok",
        "app": (record.get("viewer") or {}).get("name"),
    }


def status_report(seats, cache_dir, now=None):
    """JSON-ready report for Muster: every seat app, plus the alert list.

    The nightly RAG ingest is not read here: it already writes the meta/ingest-status
    sentinel (scripts/fleet_rag/health.py) with run id, finish time and ok flag, which Muster
    reads through the recall path.  Identity validity for the ingest is the GB-ORACLE entry below.
    """
    seats = [seat_code(s) for s in seats if seat_code(s) not in SKIP_SEATS]
    out = {s: seat_status(read_cached(cache_dir, s), now) for s in seats}
    return {
        "seats": out,
        "alerts": sorted(s for s, v in out.items() if v["alert"]),
        "rag_ingest_seat": RAG_INGEST_SEAT,
        "rag_ingest_identity": out.get(RAG_INGEST_SEAT, {"state": "missing"})["state"],
    }
