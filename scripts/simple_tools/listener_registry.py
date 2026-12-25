"""The Operator's session registry over the listener's HTTP API (Path B, operator.simplewithus.com).

A thin adapter over `operator_registry.py`'s existing op functions, served by the existing
listener (listener_api.py) under /registry/v1/, with the same JSON answer contract as the
registry CLI / local path.  The Operator is the fleet's deterministic coordination bot;  its
Zulip listener is eavesdropper, and this module is part of the Operator, never branded by a
model or a seat.

    GET   /registry/v1/resolve?platform=P&letter=L[&generation=N]
    GET   /registry/v1/history?platform=P[&limit=N]
    GET   /registry/v1/held?record_id=R   (or the session identity)
    GET   /registry/v1/pending-outbox[?limit=N]
    POST  /registry/v1/register        POST  /registry/v1/relabel
    POST  /registry/v1/update          POST  /registry/v1/close
    POST  /registry/v1/touch           POST  /registry/v1/reopen
    POST  /registry/v1/sweep           POST  /registry/v1/mark-exported
    POST  /registry/v1/report-gone     POST  /registry/v1/request

`request` is how a seat asks (AFC-1084):  the one lettering route for a chat that runs no hook on a fleet host
and reaches only the hosted fleet tools, a Claude Code cloud session.  The seat is the signed principal and the
Operator still issues:  the letter comes from the same `operator_register` every issued letter does.

Reads are GET, mutating ops are POST only:  a known op with the wrong method is 405, an
unknown route is 404.  Authentication reuses the listener's existing pattern:  a per-principal
HMAC-SHA256 signature (the principal is a seat, or OPERATOR), keyed with the principal's
existing per-seat key (the listener's routine `key_env` pattern;  no new secret architecture).
Three headers:

    X-Simple-Tools-Principal:  a seat code (CLAUDE, CODEX, MM, ...) or OPERATOR
    X-Simple-Tools-Timestamp:  unix seconds
    X-Simple-Tools-Signature:  lowercase hex HMAC-SHA256 over
        "simple-tools-registry/1\\n<METHOD>\\n<path>\\n<raw query>\\n<timestamp>\\n<principal>\\n<sha256 hex of the body>"

good for five minutes either side of the listener's clock.  A principal with no key (or a key
under 32 characters) is 404, like an unknown one;  a bad or stale signature is 401.

Authority, enforced here and in `operator_registry` itself:

  * Only the Operator issues a letter (owner ruling, Oct 21 2026):  `register` and `relabel`
    require the OPERATOR principal, and the issuer handed to the registry is the authenticated
    principal, never a value the request body carries.  Any other issuer is refused (403).
  * A seat may ask for its own session at `cloud` (AFC-1084):  `request` takes a seat principal only, files the
    session under that signed seat whatever the body says, and lets nothing in the body reach the letter picker.
    The Operator issues (issuer OPERATOR, the `operator_register` path), the platform must be one the seat owns
    (`seat_platform_mismatch`), any host but `cloud` is refused (`request_cloud_only`, because every other host is
    lettered by the Operator's own client there), and a session that comes back closed is reopened on its own
    assignment, so it keeps its pair and generation (AFC-1018).  No router delivers into a vendor's cloud, so the
    row stores wake capability "none".

  * A seat acts only on its own sessions:  `update`, `close`, `touch`, `reopen` and `held`
    check the stored row's seat against the principal, `sweep` may name only the principal's
    own seat, `resolve` answers only for the principal's own session, and `history` is
    filtered to the principal's own rows.  The OPERATOR principal acts for any seat.
  * A session is filed under one of its platform's seats (AFC-772):  `register` and `relabel`
    refuse a known platform under another seat (a claude chat under ZC) with 400 and the code
    `seat_platform_mismatch`, before anything is written.  The pairs are fleet-apps.json
    `seatApps` (operator_registry.check_seat_platform);  a platform it does not name registers
    under any seat.  A known platform's seat is stored as its tag (`claude` is filed as CLAUDE).
    A row filed under a wrong seat earlier can still be touched and closed, and while it is live
    `register` still resumes it under that seat, so its chat can end it.  A `register` that names
    the platform's one seat (the payload's, not the signed principal's) re-seats such a row and
    answers as the platform's own row (event `reseat`);  never the other way.
  * The export outbox is the Operator's own:  `pending-outbox` and `mark-exported` require
    the OPERATOR principal.
  * No op brings a store into being:  every op, `register` and `relabel` included, answers
    503 until the host's store exists.  A store is created as a local act on the host that
    holds it, never through this API, so a misdirected call cannot start a second registry.

Op mapping (the registry's 12 ops):  register -> register_session, relabel -> relabel_session,
resolve -> resolve_label, update -> update_session, close -> close_session, sweep ->
Sweeper.sweep (the one guarded stale sweep, with the Eavesdropper's own window), history ->
letter_history, touch -> touch_session, reopen ->
SessionRegistry.reopen (through operator_reopen below, so a pair letter stays a pair),
held -> SessionRegistry.letters_held, pending-outbox -> pending_outbox, mark-exported ->
mark_exported, report-gone -> the named rows closed under one guarded transaction.  `reopen` and `held`
have no CLI verb on this tree;  their answers follow the shapes the existing callers already
use (the letter client's own reopen, and a plain letters list for held).

One writer (AFC-721).  The Eavesdropper is the only process that writes the registry, and
every write it makes goes through this module:  the API ops above (the `register` op is the
one caller of RegistryService.operator_register, and the daemon's note-link hook calls the
`update` op in process;  the location-answer flow went with the registration question, owner
ruling Nov 10, 2026) and the one stale sweeper (Sweeper, below), which the Eavesdropper runs on a timer for every platform.  A host never
sweeps or closes rows itself;  it names the chats it knows are gone with an OPERATOR-signed
report-gone call, and that call refuses to close more than a set share of the host's live
rows within a window, so one broken host report, or many small ones, cannot end every letter
of a platform.  The sweeper has the same kind of guard per platform and host:  a pass ends at most that share of a
host's open rows, the quietest first, and the rest wait for a later pass (AFC-855).

Python 3.11+, standard library only.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import sqlite3
import threading
import time
import urllib.parse
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from . import identity as I
from . import operator_registry as OR

CONTRACT = "simple-tools-registry/1"
PREFIX = "/registry/v1/"
PRINCIPAL_HEADER = "X-Simple-Tools-Principal"
TIMESTAMP_HEADER = "X-Simple-Tools-Timestamp"
SIGNATURE_HEADER = "X-Simple-Tools-Signature"
MAX_SKEW_S = 300
MIN_KEY_LEN = 32
MAX_BODY = 64 * 1024
MAX_QUERY = 1024
#: The principal that may issue a letter:  the Operator itself (operator_registry.ISSUER_OPERATOR).
OPERATOR = OR.ISSUER_OPERATOR
#: Where the OPERATOR principal's key lives in the listener's environment:  a named env var
#: holding the key, the same `key_env` pattern as a seat's routine key.  The value is a key,
#: never logged.
OPERATOR_KEY_ENV = "OPERATOR_REGISTRY_KEY"

_PRINCIPAL_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,31}$")
_STAMP_RE = re.compile(r"^\d{1,12}$")

READ_OPS = ("resolve", "history", "held", "pending-outbox")
WRITE_OPS = (
    "register",
    "relabel",
    "update",
    "bind-pr",
    "bind-issue",
    "close",
    "sweep",
    "touch",
    "reopen",
    "mark-exported",
    "report-gone",
    "report-live",
    "request",
)
OPS = READ_OPS + WRITE_OPS
_METHODS = {op: "GET" for op in READ_OPS} | {op: "POST" for op in WRITE_OPS}

Answer = tuple[int, dict[str, Any]]

#: The source a host's gone report writes into each close event.
SOURCE_HOST_REPORT = "host-report"
#: The most session ids one report-gone call may name.
MAX_GONE_IDS = 500
#: How many session ids one statement of the cross-host check names at a time:  SQLite's own
#: limit on the variables of a statement is 999.
REPORT_BATCH = 200
#: The default share of a host's live rows (for one platform) a single report may close.
DEFAULT_GONE_REPORT_MAX_SHARE = 0.5
#: How lately a row must have been seen (its chat's hook touched it) for a gone report to leave it open.  A chat's
#: hook touches its row at most every 30 minutes (the letter client's TOUCH_SECONDS), so this is above that.
DEFAULT_GONE_REPORT_LIVE_MINUTES = 45
#: The window over which that share is measured, so a split report cannot get around it.
DEFAULT_GONE_REPORT_WINDOW_MINUTES = 60
#: The most of a (platform, host)'s open rows one stale sweep pass may end.
DEFAULT_SWEEP_MAX_SHARE = 0.5
#: The hosts a session is registered at (the client letter module's REGISTRY_LOCATIONS).
HOSTS = tuple(I.HOST_CODES)
#: The source a seat's own request writes into its register and reopen events (the `request` op, AFC-1084).
REQUEST_SOURCE = "seat-request"
#: The one host a seat may ask a letter for:  every other host is lettered by the Operator's own client there.
REQUEST_LOCATION = "cloud"
#: The most of a requested title's words the registry keeps.  A request's title is a convenience for the registry's
#: own listing (the chat's real title stays with the vendor's app), so a long one is cut, never refused.
REQUEST_TITLE_LIMIT = 120
#: The platforms a seat may ask a cloud letter for (AFC-1084):  Claude Code only.  Duet is not served
#: yet (the owner's decision), and the registry is the layer that issues, so the restriction lives
#: here as well as in the hosted tool's LETTER_PLATFORMS.
REQUEST_PLATFORMS = ("claude",)
#: The one profile scope a seat's own request is filed under:  the hosted tool sends it (letters.js
#: LETTER_SCOPE), and a request never chooses another, since the scope is part of a session's
#: identity and a second scope would file one session as two rows with two letters.
REQUEST_SCOPE = "default"


def body_hash(body: bytes) -> str:
    return hashlib.sha256(body or b"").hexdigest()


def signing_string(
    method: str, path: str, query: str, timestamp: str, principal: str, body: bytes
) -> bytes:
    return (
        "%s\n%s\n%s\n%s\n%s\n%s\n%s"
        % (CONTRACT, method.upper(), path, query, timestamp, principal, body_hash(body))
    ).encode("utf-8")


def sign(
    key: str, method: str, path: str, query: str, timestamp: str, principal: str, body: bytes
) -> str:
    return hmac.new(
        key.encode("utf-8"),
        signing_string(method, path, query, timestamp, principal, body),
        hashlib.sha256,
    ).hexdigest()


def headers(
    key: str, method: str, path: str, query: str, principal: str, body: bytes, now: float
) -> dict[str, str]:
    """The three signed headers (and the content type) for one request, for clients."""
    timestamp = str(int(now))
    out = {
        PRINCIPAL_HEADER: principal,
        TIMESTAMP_HEADER: timestamp,
        SIGNATURE_HEADER: sign(key, method, path, query, timestamp, principal, body),
    }
    if body:
        out["Content-Type"] = "application/json"
    return out


def _error(status: int, code: str, message: str) -> Answer:
    return status, {"error": code, "message": message}


def _header(headers: Mapping[str, str], name: str) -> str:
    value = headers.get(name)
    if isinstance(value, str):
        return value
    lowered = name.lower()
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == lowered and isinstance(value, str):
            return value
    return ""


def _identity(payload: Mapping[str, Any]) -> dict[str, str]:
    """The session identity in a request, with the CLI's spellings folded in:
    --location is verified_host, --scope is profile_scope, --session-id is native_session_id."""

    def pick(*names: str) -> str:
        for name in names:
            value = payload.get(name)
            if isinstance(value, str) and value:
                return value
        return ""

    return {
        # The identity is folded to the form the registry stores, here at the one
        # seam every op passes through:  register_session stores the platform
        # folded by normalize_platform and the session id trimmed by
        # session_ids.check, and the mutation functions fold the same way before
        # their lookups.  The ownership pre-check (_own_row) compares raw stored
        # values, so an unfolded identity (platform "MiniMax", a padded session
        # id) would miss the stored row, read as "no row, no refusal", and the
        # mutation would then find and change another seat's session.
        "platform": OR.normalize_platform(pick("platform")),
        "verified_host": pick("verified_host", "location"),
        "profile_scope": pick("profile_scope", "scope"),
        "native_session_id": pick("native_session_id", "session_id").strip(),
    }


class RegistryService:
    """The registry adapter over one registry file.  `keys` maps principal (a seat code, or
    OPERATOR) -> shared HMAC key;  a principal whose key is missing or shorter than 32
    characters is not accepted at all (404, like an unknown one).  Construction touches no
    file:  the store is opened per call, by the registry's own functions."""

    def __init__(
        self,
        db_path: str,
        keys: Mapping[str, str],
        *,
        review_origin_read_key: str = "",
        review_origin_zc_read_key: str = "",
        clock: Callable[[], float] = time.time,
        log: Callable[..., None] | None = None,
        gone_report_max_share: float = DEFAULT_GONE_REPORT_MAX_SHARE,
        gone_report_window_minutes: int = DEFAULT_GONE_REPORT_WINDOW_MINUTES,
        issue_verifier: Callable[[str, int], Mapping[str, Any]] | None = None,
    ) -> None:
        from .review_origin_projection import ReviewOriginProjection

        self.review_origin = ReviewOriginProjection(
            str(db_path), review_origin_read_key, clock=clock
        )
        self.review_origin_zc = ReviewOriginProjection(
            str(db_path), review_origin_zc_read_key, clock=clock, platform="zcode"
        )
        if review_origin_zc_read_key and (
            review_origin_zc_read_key == review_origin_read_key
            or review_origin_zc_read_key in keys.values()
        ):
            raise ValueError("ZC review origin key must be dedicated")
        self.has_review_origin_key = (
            isinstance(review_origin_zc_read_key, str) and len(review_origin_zc_read_key) >= 32
        ) or (isinstance(review_origin_read_key, str) and len(review_origin_read_key) >= 32)
        self.db_path = str(db_path)
        self.gone_report_max_share = float(gone_report_max_share)
        self.gone_report_window_minutes = int(gone_report_window_minutes)
        # The one stale sweeper (Sweeper sets itself here), which the `sweep` op runs.
        self.sweeper: Sweeper | None = None
        # The canonical issue read (repo, number) -> {"number", "kind"}.  None = binding refused.
        # Service-owned canonical issue read, built where the service already holds its relay
        # read client.  Never caller-supplied:  no HTTP callback, no user-selected credential.
        self.issue_verifier = issue_verifier if callable(issue_verifier) else None
        # Why the platform's seats could not be read the last time a letter was asked for, or "".
        self._seat_table_problem = ""
        self.keys = {
            principal.upper(): key
            for principal, key in keys.items()
            if isinstance(principal, str)
            and _PRINCIPAL_RE.fullmatch(principal.upper())
            and isinstance(key, str)
            and len(key) >= MIN_KEY_LEN
        }
        if review_origin_read_key and review_origin_read_key in self.keys.values():
            raise ValueError("review origin key must be dedicated")
        self.clock = clock
        self.log = log or (lambda *_args, **_kwargs: None)

    # ---- authentication -------------------------------------------------

    def authenticate(
        self, method: str, path: str, query: str, headers: Mapping[str, str], body: bytes
    ) -> str | Answer:
        name = _header(headers, PRINCIPAL_HEADER).strip().upper()
        key = self.keys.get(name)
        if key is None:
            # Its own code, distinct from the unknown-route 404:  a client maps only the route
            # answer to `not_configured`, so a principal with no key keeps its real cause (AFC-1084).
            return _error(404, "principal_unknown", "not found")
        timestamp = _header(headers, TIMESTAMP_HEADER).strip()
        if not _STAMP_RE.fullmatch(timestamp) or abs(self.clock() - int(timestamp)) > MAX_SKEW_S:
            self.log("registry-api-refused", principal=name, reason="timestamp")
            return _error(401, "unauthorized", "unauthorized")
        expected = sign(key, method, path, query, timestamp, name, body)
        signature = _header(headers, SIGNATURE_HEADER).strip().lower()
        if not signature or not hmac.compare_digest(expected, signature):
            self.log("registry-api-refused", principal=name, reason="signature")
            return _error(401, "unauthorized", "unauthorized")
        return name

    # ---- the router ------------------------------------------------------

    def handle(self, method: str, raw_path: str, headers: Mapping[str, str], body: bytes) -> Answer:
        """(status, JSON body) for one request under /registry/v1/.  Pure apart from the
        registry file, so tests call it without a socket."""
        parts = urlsplit(raw_path)
        path, query = parts.path, parts.query
        if not path.startswith(PREFIX) or parts.fragment or len(query) > MAX_QUERY:
            return _error(404, "not_found", "not found")
        if path == PREFIX + "review-origin":
            return self.review_origin.handle(method, raw_path, headers, body)
        if path == PREFIX + "review-origin-zcode":
            return self.review_origin_zc.handle(method, raw_path, headers, body)
        op = path[len(PREFIX) :]
        if op not in _METHODS or "/" in op:
            return _error(404, "not_found", "not found")
        method = method.upper()
        if method != _METHODS[op]:
            return _error(405, "method_not_allowed", "method not allowed")
        if len(body) > MAX_BODY:
            return _error(413, "too_large", "the request body is too large")
        principal = self.authenticate(method, path, query, headers, body)
        if not isinstance(principal, str):
            return principal
        payload: dict[str, Any] = {}
        if method == "GET":
            for name, value in parse_qsl(query, keep_blank_values=True):
                if name in payload:
                    return _error(400, "invalid_argument", "a repeated query parameter")
                payload[name] = value
        elif body:
            try:
                parsed = json.loads(body.decode("utf-8"))
                json.dumps(parsed, ensure_ascii=False).encode("utf-8")
            except (UnicodeError, ValueError, RecursionError):
                return _error(400, "invalid_argument", "the body is not JSON")
            if not isinstance(parsed, dict):
                return _error(400, "invalid_argument", "the body must be a JSON object")
            payload = parsed
        try:
            status, answer = getattr(self, "_op_" + op.replace("-", "_"))(principal, payload)
        except OR.LabelExhausted as exc:
            return 409, {"error": str(exc), "code": "labels_exhausted"}
        except OR.SeatPlatformMismatch as exc:
            # A platform's chat under a seat that is not one of that platform's (AFC-772):  the
            # caller's mistake, so 400, with its own code and nothing written.
            self.log(
                "registry-api-refused",
                principal=principal,
                op=op,
                reason=exc.code,
                platform=exc.platform,
                seat=exc.seat,
            )
            return 400, exc.answer()
        except OR.SessionClosed as exc:
            return 409, {"error": str(exc), "code": "closed_session"}
        except OR.SessionUnknown as exc:
            return 404, {"error": str(exc), "code": "not_registered"}
        except OR.RegistryUnavailable as exc:
            return _error(503, "unavailable", str(exc)[:300])
        except (OR.UnknownRecord, KeyError):
            return 404, {"error": "no session with this record_id", "code": "not_registered"}
        except ValueError as exc:
            return 400, {"error": str(exc)[:400]}
        self.log("registry-api-op", principal=principal, op=op, status=status)
        return status, answer

    # ---- authority helpers ------------------------------------------------

    @staticmethod
    def _operator_only(principal: str) -> Answer | None:
        if principal != OPERATOR:
            return _error(403, "issuer_refused", "only the Operator may issue a letter")
        return None

    def _row_for(self, identity: Mapping[str, str]) -> Any:
        """The stored row for one identity, or None.  Read-only:  never creates the file."""
        if not os.path.isfile(self.db_path):
            raise OR.RegistryUnavailable("the registry %s is not there" % self.db_path)
        registry = OR.SessionRegistry(self.db_path, read_only=True)
        try:
            return registry.session_by_identity(
                platform=identity["platform"],
                verified_host=identity["verified_host"],
                profile_scope=identity["profile_scope"],
                native_session_id=identity["native_session_id"],
            )
        finally:
            registry.close_db()

    def _own_row(self, principal: str, identity: Mapping[str, str]) -> tuple[Any, Answer | None]:
        """(row, refusal):  the identity's row when the principal may act on it.  A missing
        row is no refusal:  the op itself answers for it, in the registry's own words."""
        row = self._row_for(identity)
        if row is None or principal == OPERATOR:
            return row, None
        if str(row["seat"]).strip().upper() != principal:
            return None, _error(403, "forbidden", "a seat may act only on its own sessions")
        return row, None

    def _require_store(self) -> None:
        if not os.path.isfile(self.db_path):
            raise OR.RegistryUnavailable("the registry %s is not there" % self.db_path)

    def _note_seat_table(self) -> None:
        """Log when the platform's seats stop or start being readable (AFC-772).

        The registry's seat check refuses nothing while fleet-apps.json cannot be read, so a
        letter is still issued;  this line is how anyone learns the check is off.  It is written
        when the state changes, not on every call."""
        problem = OR.seat_table_problem()
        if problem != self._seat_table_problem:
            self._seat_table_problem = problem
            self.log("registry-seat-table", ok=not problem, error=problem)

    # ---- the Operator's own writes --------------------------------------------

    def operator_register(self, **fields: Any) -> dict[str, Any]:
        """Issue a letter as the Operator:  the one register path of this process.

        The `register` op comes here (its only caller), so every letter the Eavesdropper issues passes the same store check.  It never brings a
        registry into being:  a store is created as a local act on the host that holds it,
        so a host with no store raises RegistryUnavailable (503 over the API) rather than
        starting a second registry that would hand out colliding letters.  The issuer is
        always the Operator, whatever the caller passes."""
        self._require_store()
        self._note_seat_table()
        fields = {name: value for name, value in fields.items() if name != "issuer"}
        return OR.register_session(self.db_path, issuer=OPERATOR, **fields)

    def call_operator(self, op: str, params: Mapping[str, Any]) -> dict[str, Any]:
        """Run the shared registry API contract in this process as its existing Operator.

        The platform-letter client keeps its normal register/reopen/update orchestration; this
        only replaces the HTTPS hop when that client already runs inside the registry daemon.
        The request still passes through the same signed router and authorization checks.
        """
        from . import registry_api as RA

        if op not in OPS:
            return {"error": "unknown registry op %r" % op, "code": "bad_op"}
        principal = OPERATOR
        key = self.keys.get(principal)
        if not key:
            return {"error": "the Operator registry key is unavailable", "code": "not_configured"}
        fields = RA._fold(params)
        path = PREFIX + op
        method = _METHODS[op]
        if method == "GET":
            query = urllib.parse.urlencode(
                {name: value for name, value in fields.items() if value is not True}
            )
            body = b""
        else:
            query = ""
            body = json.dumps(fields).encode("utf-8")
        timestamp = str(int(self.clock()))
        request_headers = {
            PRINCIPAL_HEADER: principal,
            TIMESTAMP_HEADER: timestamp,
            SIGNATURE_HEADER: sign(key, method, path, query, timestamp, principal, body),
        }
        status, answer = self.handle(
            method,
            path + (("?" + query) if query else ""),
            request_headers,
            body,
        )
        if isinstance(answer, dict):
            if status >= 400:
                answer.setdefault("code", "http_%s" % status)
            return answer
        return {"error": "the registry answer was incomplete", "code": "bad_shape"}

    # ---- reads (GET) --------------------------------------------------------

    def _op_resolve(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        self._require_store()
        generation = payload.get("generation")
        found = OR.resolve_active_label(
            self.db_path,
            str(payload.get("platform") or ""),
            str(payload.get("letter") or ""),
            int(generation) if generation not in (None, "") else None,
        )
        if found is None:
            missed: dict[str, Any] = {"label": str(payload.get("letter") or ""), "found": False}
            # AFC-1097:  no live chat holds the letter, but the stale sweep may have closed the
            # one that did for idleness.  That chat rides beside the miss, under its own key, so
            # every reader that knows only `found` reads exactly the miss it read before, and
            # only the router's letter step and `holds` look at it.  Another seat's chat is never
            # shown to a seat principal, and is left out rather than refused, so the miss stays
            # the answer it always was.  The lookup is extra:  when it fails (a lock, an I/O
            # error), the answer is still that miss, never an outage, and it says the dormant
            # chat was not read, so a wake naming a swept chat is tried again and not released.
            try:
                dormant = OR.resolve_dormant_label(
                    self.db_path,
                    str(payload.get("platform") or ""),
                    str(payload.get("letter") or ""),
                    int(generation) if generation not in (None, "") else None,
                )
            except OR.RegistryUnavailable:
                dormant = None
                missed[OR.DORMANT_UNREAD_KEY] = True
            except ValueError:
                dormant = None
            if dormant is not None and (
                principal == OPERATOR or str(dormant.get("seat") or "").strip().upper() == principal
            ):
                missed[OR.DORMANT_KEY] = dormant
            return 200, missed
        if found.get("ambiguous") is True:
            return 200, {
                "label": str(payload.get("letter") or ""),
                "found": False,
                "ambiguous": True,
            }
        if principal != OPERATOR and str(found.get("seat") or "").strip().upper() != principal:
            return _error(403, "forbidden", "a seat may act only on its own sessions")
        return 200, found

    def issue_census(self) -> list[dict[str, Any]]:
        """In-process protected census of live sessions' current issue bindings.  NOT an
        operation:  it is absent from OPS and has no HTTP route or principal.  Complete (no
        limit), read-only, and raises when the registry is unreadable."""
        self._require_store()
        return OR.issue_census(self.db_path)

    def live_chats(self, platform: str) -> list[dict[str, Any]]:
        """In-process only, like `issue_census`:  every open chat of one platform."""
        self._require_store()
        return OR.live_chats(self.db_path, platform)

    def release_prs(self, prs: Any) -> int:
        """In-process only:  free the slots of pull requests the review alerts read as closed."""
        self._require_store()
        return OR.release_prs(self.db_path, prs)

    def _op_history(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        self._require_store()
        limit = payload.get("limit", 50)
        rows = OR.letter_history(self.db_path, str(payload.get("platform") or ""), int(limit or 50))
        if principal != OPERATOR:
            rows = [row for row in rows if str(row.get("seat") or "").upper() == principal]
        return 200, {"items": rows, "count": len(rows)}

    def _op_held(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        self._require_store()
        record_id = str(payload.get("record_id") or "")
        if not record_id:
            row, refusal = self._own_row(principal, _identity(payload))
            if refusal:
                return refusal
            if row is None:
                return 404, {"error": "no session with this identity", "code": "not_registered"}
            record_id = str(row["record_id"])
        elif principal != OPERATOR:
            registry = OR.SessionRegistry(self.db_path, read_only=True)
            try:
                row = registry._get(record_id)
            finally:
                registry.close_db()
            if str(row["seat"]).strip().upper() != principal:
                return _error(403, "forbidden", "a seat may act only on its own sessions")
        registry = OR.SessionRegistry(self.db_path, read_only=True)
        try:
            letters = registry.letters_held(record_id)
            active = registry._active_alias(registry._conn, record_id) if letters else ("", None)
        finally:
            registry.close_db()
        out = {
            "record_id": record_id,
            "letters": list(letters),
            "label": letters[0] if letters else "",
        }
        # Additive and read-only:  the generation of the letter this record holds NOW (a closed
        # record holds none), so a caller can name it without a touch's seen-stamp write.
        if active[0] and active[1] is not None:
            out["generation"] = active[1]
        return 200, out

    def _op_pending_outbox(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        refused = self._operator_only(principal)
        if refused:
            return refused
        self._require_store()
        limit = payload.get("limit", 50)
        rows = OR.pending_outbox(self.db_path, int(limit or 50))
        return 200, {"items": rows, "count": len(rows)}

    # ---- writes (POST only) ---------------------------------------------------

    def _op_register(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        refused = self._operator_only(principal)
        if refused:
            return refused
        identity = _identity(payload)
        out = self.operator_register(
            platform=identity["platform"],
            verified_host=identity["verified_host"],
            profile_scope=identity["profile_scope"],
            native_session_id=identity["native_session_id"],
            seat=str(payload.get("seat") or ""),
            source=str(payload.get("source") or ""),
            title=str(payload.get("title") or ""),
            project=str(payload.get("project") or ""),
            thread_link=str(payload.get("thread_link") or ""),
            apple_note_link=str(payload.get("apple_note_link") or ""),
            wake_capability=str(payload.get("wake_capability") or "unknown"),
            letter_space=payload.get("letter_space") or None,
            letter_pick=payload.get("letter_pick") or None,
            parent_session_id=str(payload.get("parent_session_id") or ""),
            parent_letter=str(payload.get("parent_letter") or ""),
        )
        return 200, out

    def _op_relabel(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        refused = self._operator_only(principal)
        if refused:
            return refused
        self._require_store()
        self._note_seat_table()
        identity = _identity(payload)
        out = OR.relabel_session(
            self.db_path,
            platform=identity["platform"],
            verified_host=identity["verified_host"],
            profile_scope=identity["profile_scope"],
            native_session_id=identity["native_session_id"],
            seat=str(payload.get("seat") or ""),
            source=str(payload.get("source") or ""),
            letter_space=str(payload.get("letter_space") or "double"),
            letter_pick=str(payload.get("letter_pick") or "primary"),
            parent_session_id=str(payload.get("parent_session_id") or ""),
            parent_letter=str(payload.get("parent_letter") or ""),
            issuer=OPERATOR,
            force=bool(payload.get("force")),
        )
        return 200, out

    def _op_request(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        """A seat asks the Operator for a letter for its own session (AFC-1084).

        The one lettering route for a chat that runs no hook on a fleet host and reaches only the hosted fleet
        tools:  a Claude Code cloud session.  The Operator still issues.  The letter comes from `operator_register`,
        the path every issued letter takes, so a seat never chooses a handle:  the seat is the signed principal
        whatever the body says, and nothing in the body reaches the picker (no parent, no pick, no space).  Only a
        session at `cloud` may be asked for, since every other host is lettered by the Operator's own client there.
        A session that comes back closed is reopened on its own assignment, so the same session keeps its pair and
        generation (AFC-1018), and a title the request carries lands on a session that already had one.  No router
        delivers into a vendor's cloud, so the row stores wake capability "none"."""
        if principal == OPERATOR:
            return _error(403, "issuer_refused", "only a seat asks; the Operator registers")
        identity = _identity(payload)
        if identity["verified_host"] != REQUEST_LOCATION:
            return _error(
                400,
                "request_cloud_only",
                f"a seat may ask only for a session at {REQUEST_LOCATION}",
            )
        # A seat asks only for a platform the fleet's table files under it (AFC-772).  A host's register still
        # issues while the table cannot be read, and for a platform the table does not name.  A seat's own ask
        # does not, so no request opens a platform namespace of its own.
        try:
            owners = I.platform_seats(identity["platform"])
        except I.SeatRegistryError:
            return _error(503, "unavailable", "the platform's seats cannot be read")
        if owners is None:
            return _error(
                400, "platform_unknown", "a seat may ask only for a platform fleet-apps.json names"
            )
        if identity["platform"] not in REQUEST_PLATFORMS:
            return _error(
                400,
                "request_platform_not_allowed",
                "a seat may ask only for a platform approved for cloud letters",
            )
        if not owners.allows(principal):
            return 400, OR.SeatPlatformMismatch(
                identity["platform"], principal, owners.expected
            ).answer()
        # Title words, or nothing:  a present title that is not a string is refused before it is folded, so
        # a list or an object never reaches the registry as words.
        raw_title = payload.get("title")
        if raw_title is not None and not isinstance(raw_title, str):
            return _error(
                400, "invalid_title", "title, when a request carries one, must be a string"
            )
        title = " ".join(raw_title.split())[:REQUEST_TITLE_LIMIT].strip() if raw_title else ""
        fields = {
            "platform": identity["platform"],
            "verified_host": REQUEST_LOCATION,
            "profile_scope": REQUEST_SCOPE,
            # One cloud session has two spellings of its id;  the registry keeps one, so it keeps one row.
            "native_session_id": OR.cloud_session_id(
                identity["platform"], identity["native_session_id"]
            ),
        }
        # A session lettered on the Mac or the server keeps that letter:  a request never moves it to cloud.
        # Both spellings of its id are read, since a host's hook files the one the platform handed it.  Only a
        # live letter counts, as the registry reads it;  register answers a missing store with its own 503.
        live: list[dict[str, Any]] = []
        for spelling in OR.cloud_session_spellings(
            identity["platform"], identity["native_session_id"]
        ):
            try:
                live.extend(
                    OR.registrations_for_native_id(self.db_path, identity["platform"], spelling)
                )
            except OR.RegistryUnavailable:
                pass
        other_hosts = sorted(
            {
                str(row["verified_host"])
                for row in live
                if row.get("verified_host") != REQUEST_LOCATION
            }
        )
        if other_hosts:
            return _error(
                409,
                "request_lettered_elsewhere",
                f"that session already holds a letter at {', '.join(other_hosts)}; a request is for cloud only",
            )
        out = self.operator_register(
            **fields,
            seat=principal,
            source=REQUEST_SOURCE,
            title=title,
            wake_capability=OR.WAKE_NONE,
        )
        if out.get("outcome") == "resumed_closed":
            registry = OR.SessionRegistry(self.db_path)
            try:
                letter, generation, previous = operator_reopen(
                    registry,
                    str(out["record_id"]),
                    actor=principal,
                    source=REQUEST_SOURCE,
                    pick="primary",
                )
            finally:
                registry.close_db()
            out = {
                **out,
                "label": letter,
                "generation": generation,
                "previous": previous,
                "outcome": "reopened",
            }
        outcome = str(out.get("outcome") or "")
        if outcome not in ("registered", "resumed", "reopened"):
            # A live row of this identity under another of the platform's seats (an app with several):  the
            # registry left it where it is, and so does this.
            return 409, {"error": outcome, "code": "seat_mismatch"}
        if outcome in ("resumed", "reopened"):
            # register keeps an existing record's old title:  the request's own words are set here, and a
            # request without words answers with the title the session already has.
            # The wake capability is named so the call is a valid update even without words.
            out["title_display"] = OR.update_session(
                self.db_path, **fields, title=title or None, wake_capability=OR.WAKE_NONE
            ).get("title_display")
        # The fleet's form of the answer, composed here where the letter was issued:  "PP.2.C" and
        # "PP.2.C: Words".  `title_display` stays the registry's older "PP: Words" for the callers that read it.
        shown = str(out.get("title_display") or "")
        out["identity"] = OR.identity_prefix(out["label"], out.get("generation"), REQUEST_LOCATION)
        out["title"] = OR.identity_title(
            out["label"],
            out.get("generation"),
            REQUEST_LOCATION,
            re.sub(r"^[A-Z]{2}: ", "", shown, count=1),
        )
        return 200, out

    def _op_bind_pr(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        identity = _identity(payload)
        row, refusal = self._own_row(principal, identity)
        if refusal:
            return refusal
        if row is None:
            return _error(404, "session_unknown", "session is not registered")
        out = OR.bind_pr(
            self.db_path,
            **identity,
            repo=payload.get("repo"),
            number=payload.get("number"),
            generation=payload.get("generation"),
            # Only the Operator's own review alerts bind from a title;  a seat binds its own chat.
            bound_by=(payload.get("bound_by") or OR.CLAIM) if principal == OPERATOR else OR.CLAIM,
        )
        return 200, out

    def _op_bind_issue(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        identity = _identity(payload)
        row, refusal = self._own_row(principal, identity)
        if refusal:
            return refusal
        if row is None:
            return _error(404, "session_unknown", "session is not registered")
        verifier = getattr(self, "issue_verifier", None)
        if not callable(verifier):
            # Fail closed:  no canonical issue read is wired, so nothing is associated.
            return _error(503, "issue_verification_unavailable", "issue verification unavailable")
        try:
            out = OR.bind_issue(
                self.db_path,
                **identity,
                repo=payload.get("repo"),
                number=payload.get("number"),
                generation=payload.get("generation"),
                verify_issue=verifier,
            )
        except OR.IssueUnverified:
            return _error(409, "issue_unverified", "not a verified existing issue")
        return 200, out

    def _op_update(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        identity = _identity(payload)
        _row, refusal = self._own_row(principal, identity)
        if refusal:
            return refusal
        fields = {
            name: payload.get(name)
            for name in ("title", "project", "thread_link", "apple_note_link", "wake_capability")
        }
        # AFC-694:  `issues` replaces the session's Linear issues;  a request without it leaves them.
        fields["issues"] = payload.get("issues")
        out = OR.update_session(
            self.db_path,
            platform=identity["platform"],
            verified_host=identity["verified_host"],
            profile_scope=identity["profile_scope"],
            native_session_id=identity["native_session_id"],
            **fields,
        )
        return 200, out

    def _op_close(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        identity = _identity(payload)
        _row, refusal = self._own_row(principal, identity)
        if refusal:
            return refusal
        out = OR.close_session(
            self.db_path,
            platform=identity["platform"],
            verified_host=identity["verified_host"],
            profile_scope=identity["profile_scope"],
            native_session_id=identity["native_session_id"],
            reason=str(payload.get("reason") or ""),
            actor=principal,
            source=str(payload.get("source") or "registry-api"),
        )
        return 200, out

    def _op_touch(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        identity = _identity(payload)
        _row, refusal = self._own_row(principal, identity)
        if refusal:
            return refusal
        out = OR.touch_session(
            self.db_path,
            platform=identity["platform"],
            verified_host=identity["verified_host"],
            profile_scope=identity["profile_scope"],
            native_session_id=identity["native_session_id"],
        )
        return 200, out

    def _op_sweep(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        """Run the one stale sweep for one platform and seat (AFC-721).

        The same guarded pass as the Eavesdropper's timer, with its window:  a caller's
        `stale_after_minutes` is ignored, so there is one sweep and one stale window."""
        seat = str(payload.get("seat") or "")
        if principal != OPERATOR and seat.strip().upper() != principal:
            return _error(403, "forbidden", "a seat may sweep only its own sessions")
        self._require_store()
        platform = str(payload.get("platform") or "")
        if not platform.strip() or not seat.strip():
            return _error(400, "invalid_argument", "platform and seat are required")
        sweeper = self.sweeper
        if sweeper is None:
            return 503, {"error": "the stale sweep is off on this instance", "code": "sweep_off"}
        outcome = sweeper.sweep(platform, seat)
        if outcome["refused"]:
            # The pass commits the hosts it did not refuse, so the answer names those too
            # (kody 4544698314).
            return 409, {
                "error": "the sweep would end more than the allowed share of a host's open rows",
                "code": "sweep_share_exceeded",
                "refused": outcome["refused"],
                "ended": outcome["ended"],
                "count": len(outcome["ended"]),
            }
        return 200, {"ended": outcome["ended"], "count": len(outcome["ended"])}

    def _op_reopen(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        self._require_store()
        record_id = str(payload.get("record_id") or "")
        if not record_id:
            row, refusal = self._own_row(principal, _identity(payload))
            if refusal:
                return refusal
            if row is None:
                return 404, {"error": "no session with this identity", "code": "not_registered"}
            record_id = str(row["record_id"])
        elif principal != OPERATOR:
            registry = OR.SessionRegistry(self.db_path, read_only=True)
            try:
                row = registry._get(record_id)
            finally:
                registry.close_db()
            if str(row["seat"]).strip().upper() != principal:
                return _error(403, "forbidden", "a seat may act only on its own sessions")
        registry = OR.SessionRegistry(self.db_path)
        try:
            letter, generation, previous = operator_reopen(
                registry,
                record_id,
                actor=principal,
                source=str(payload.get("source") or "registry-api"),
                pick=str(payload.get("letter_pick") or payload.get("pick") or "primary"),
                parent=str(payload.get("parent_session_id") or ""),
            )
        finally:
            registry.close_db()
        return 200, {
            "record_id": record_id,
            "label": letter,
            "generation": generation,
            "previous": previous,
            "outcome": "reopened",
        }

    def _op_mark_exported(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        refused = self._operator_only(principal)
        if refused:
            return refused
        self._require_store()
        ids = payload.get("outbox_ids")
        if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
            return _error(400, "invalid_argument", "outbox_ids must be a list of ids")
        exported_at = payload.get("exported_at")
        marked = OR.mark_exported(
            self.db_path, list(ids), str(exported_at) if exported_at else None
        )
        return 200, {"marked": marked}

    def _op_report_gone(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        """Close the rows of chats a host reports gone (OPERATOR only).

        The body names one platform, the host (`verified_host`, or `location`:  mac, server, AWS or
        cloud), optionally one `profile_scope`, and `native_session_ids`:  the chats the host's
        letter hook knows have ended.  Only open rows of that platform and host whose session id
        is named are closed, each with source host-report.

        The guard is measured over a window, not per call, so splitting a report cannot get
        around it:  the rows this report would close plus the rows host reports already closed
        for the same platform and host in the last `gone_report_window_minutes` may be at most
        `gone_report_max_share` of the host's live rows plus those recent closes.  A report past
        that is refused whole, with nothing written, and the answer says how many the host may
        still report now (`allowed_now`), so a large legitimate report goes through over several
        windows while one broken host cannot end every letter of a platform.  A host whose only
        live row is named may always report it.

        The count, the guard and the closes run in one write transaction, so two reports for the
        same host cannot both pass the guard on the same count, and a row reopened in between is
        seen as it is.

        A chat in use is not gone, whoever says so:  a named row that was seen within
        `gone_report_live_minutes` (its chat's own hook touched it) is left open and answered in
        `kept`, with `kept_count`, and takes no part in the share.  The reporting host is often
        not the host the chat runs on, and cannot see that the chat is still being used.

        Trust:  every host-side client holds the one OPERATOR key, so the host in
        the body is the caller's claim, as it is for register."""
        refused = self._operator_only(principal)
        if refused:
            return refused
        self._require_store()
        platform = OR.normalize_platform(str(payload.get("platform") or ""))
        host = str(payload.get("verified_host") or payload.get("location") or "").strip().lower()
        scope = str(payload.get("profile_scope") or payload.get("scope") or "").strip()
        ids = payload.get("native_session_ids")
        if not platform or host not in HOSTS:
            return _error(
                400,
                "invalid_argument",
                "platform is required and verified_host must be one of %s" % ", ".join(HOSTS),
            )
        if (
            not isinstance(ids, list)
            or not all(isinstance(item, str) and item.strip() for item in ids)
            or len(ids) > MAX_GONE_IDS
        ):
            return _error(
                400,
                "invalid_argument",
                "native_session_ids must be a list of at most %d session ids" % MAX_GONE_IDS,
            )
        named = {item.strip() for item in ids}
        cutoff = _instant(
            datetime.now(UTC) - timedelta(minutes=max(1, int(self.gone_report_window_minutes)))
        )
        closed: list[dict[str, Any]] = []
        registry = OR.SessionRegistry(self.db_path)
        try:
            with registry._write_txn() as conn:
                live = conn.execute(
                    "SELECT record_id, profile_scope, native_session_id, last_seen_at FROM sessions"
                    " WHERE platform = ? AND verified_host = ? AND closed_at IS NULL",
                    (platform, host),
                ).fetchall()
                recent = int(
                    conn.execute(
                        "SELECT COUNT(DISTINCT e.session_record_id) FROM events e"
                        " JOIN sessions s ON s.record_id = e.session_record_id"
                        " WHERE e.event = 'close' AND e.source = ? AND e.recorded_at >= ?"
                        " AND s.platform = ? AND s.verified_host = ?",
                        (SOURCE_HOST_REPORT, cutoff, platform, host),
                    ).fetchone()[0]
                )
                asked = [
                    row
                    for row in live
                    if row["native_session_id"] in named
                    and (not scope or row["profile_scope"] == scope)
                ]
                # A service may carry its own window (a test sets one);  0 turns the check off.
                minutes = int(
                    getattr(self, "gone_report_live_minutes", DEFAULT_GONE_REPORT_LIVE_MINUTES)
                )
                # The service's own clock (the one it checks a signature's age by), so a test that sets it and a host
                # whose clock the service is given both get the window they mean.
                seen_since = _instant(
                    datetime.fromtimestamp(self.clock(), UTC) - timedelta(minutes=minutes)
                )
                in_use = [
                    row
                    for row in asked
                    if minutes > 0 and str(row["last_seen_at"] or "") >= seen_since
                ]
                # Each id once and in order, whatever number of rows hold it:  a caller reads a list of ids.
                kept = sorted({str(row["native_session_id"]) for row in in_use})
                doomed = [row for row in asked if row not in in_use]
                if doomed and len(live) > 1:
                    allowed_total = self.gone_report_max_share * (len(live) + recent)
                    if recent + len(doomed) > allowed_total:
                        allowed_now = max(0, math.floor(allowed_total) - recent)
                        self.log(
                            "registry-report-gone-refused",
                            platform=platform,
                            host=host,
                            named=len(doomed),
                            live=len(live),
                            recent=recent,
                        )
                        return 409, {
                            "error": "the report would close %d of %d live rows, with %d closed by"
                            " host reports in the last %d minutes:  more than the allowed share"
                            % (len(doomed), len(live), recent, self.gone_report_window_minutes),
                            "code": "gone_share_exceeded",
                            "named": len(doomed),
                            "live": len(live),
                            "recent": recent,
                            "allowed_now": allowed_now,
                            "window_minutes": self.gone_report_window_minutes,
                        }
                now = OR._utcnow()
                for row in doomed:
                    done = _close_row_in_txn(
                        registry,
                        conn,
                        row["record_id"],
                        actor=principal,
                        source=SOURCE_HOST_REPORT,
                        reason="the host reported the chat gone",
                        now=now,
                    )
                    if done is not None:
                        closed.append(
                            {
                                "record_id": row["record_id"],
                                "label": done[0],
                                "generation": done[1],
                                "native_session_id": row["native_session_id"],
                            }
                        )
        finally:
            registry.close_db()
        return 200, {
            "closed": closed,
            "count": len(closed),
            "live": len(live),
            "kept": kept,
            "kept_count": len(kept),
        }

    def _report_mismatch(self, platform: str, host: str, live: Mapping[str, Any]) -> str | None:
        """Why this report may not speak for this host, or None when it may.

        A report speaks for the host it files under.  A chat that another host holds open is a
        cross-host attestation,  and it is refused rather than answered.  A chat the registry
        never knew is not a mismatch:  the host may name every chat it holds,  registered or not.

        A report that names no chat while this host has open rows contradicts them,  so it is
        refused too:  a host that holds rows cannot also say it holds nothing.
        """
        named = sorted({str(sid or "").strip() for sid in live} - {""})
        # The check only reads,  so it reads on a read-only connection:  a write transaction
        # here would hold the registry's write lock for the whole validation.  The reads share
        # one deferred read transaction,  so every chunk and the count below see the same
        # snapshot:  a row that moves between two chunks cannot make the answer disagree with
        # itself.  A deferred read takes no write lock,  so it blocks no writer.
        registry = OR.SessionRegistry(self.db_path, read_only=True)
        try:
            conn = registry._conn
            conn.execute("BEGIN DEFERRED")
            try:
                foreign: list[str] = []
                for start in range(0, len(named), REPORT_BATCH):
                    chunk = named[start : start + REPORT_BATCH]
                    placeholders = ",".join("?" * len(chunk))
                    rows = conn.execute(
                        "SELECT DISTINCT native_session_id FROM sessions"
                        " WHERE platform = ? AND closed_at IS NULL"
                        " AND (verified_host != ? OR verified_host IS NULL)"
                        " AND native_session_id IN (%s)" % placeholders,
                        [platform, host, *chunk],
                    ).fetchall()
                    foreign.extend(str(row[0]) for row in rows)
                if foreign:
                    return (
                        "the report names %d chat(s) of another host,  so it may not speak for %r"
                        % (
                            len(foreign),
                            host,
                        )
                    )
                if not named:
                    held = conn.execute(
                        "SELECT COUNT(*) FROM sessions"
                        " WHERE platform = ? AND verified_host = ? AND closed_at IS NULL",
                        (platform, host),
                    ).fetchone()[0]
                    if held:
                        return (
                            "the report names no chat,  but this host has %d open row(s),  so it "
                            "contradicts them" % int(held)
                        )
            finally:
                conn.rollback()
        finally:
            registry.close_db()
        return None

    def _op_report_live(self, principal: str, payload: Mapping[str, Any]) -> Answer:
        """Store the host's own view of the chats it still holds open (OPERATOR only).

        The body names one platform,  the host (`verified_host`,  or `location`:  mac, server, AWS or
        cloud),  and `live`:  an object of native session id to the host's own last-activity time
        for that chat.  The report is what the sweep asks before it recycles a letter:  a chat the
        host says it still holds open keeps its letter,  and a host that has gone silent is not
        evidence that its chats ended (AFC-878).

        The report is the host's own answer,  not the registry's:  a chat the host does not name is
        a chat the host no longer holds,  and a chat it names with a time older than the window is
        one it has not touched for longer than the window.  One report per (platform, host):  the
        last one wins.

        The report speaks for one host,  and the registry holds it to that:  a chat that belongs to
        another host's open row is a cross-host attestation,  and the whole report is refused;  and
        a report that names no chat while the host has open rows contradicts them,  so it is refused
        too.  A chat the registry never knew is not a refusal:  the host may name every chat it
        holds,  registered or not.

        Trust:  every host-side client holds the one OPERATOR key,  so the host in the body is the
        caller's claim,  as it is for register and report-gone.  What the report can do is kept
        inside the registry's own power:  an attested host keeps a letter the sweep's idle test
        would have recycled,  and an attested host never recycles a letter the idle test would have
        kept.  So a report cannot free another host's letters,  and the residual risk is a report
        that pins letters,  which lasts only as long as the report is fresh.
        """
        refused = self._operator_only(principal)
        if refused:
            return refused
        self._require_store()
        platform = OR.normalize_platform(str(payload.get("platform") or ""))
        host = str(payload.get("verified_host") or payload.get("location") or "").strip().lower()
        if not platform or host not in HOSTS:
            return _error(
                400,
                "invalid_argument",
                "platform is required and verified_host must be one of %s" % ", ".join(HOSTS),
            )
        live = payload.get("live")
        if not isinstance(live, Mapping):
            return _error(
                400,
                "invalid_argument",
                "live must be an object of native session id to the host's last-activity time",
            )
        mismatch = self._report_mismatch(platform, host, live)
        if mismatch:
            return _error(400, "invalid_argument", mismatch)
        try:
            answer = OR.record_host_liveness(
                self.db_path,
                platform=platform,
                verified_host=host,
                live=live,
            )
        except ValueError as exc:
            return _error(400, "invalid_argument", str(exc))
        return 200, {"ok": True, **answer}


def _instant(moment: datetime) -> str:
    """An instant in the registry's stored form (operator_registry._utcnow), so it compares as text."""
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _close_row_in_txn(
    registry: Any,
    conn: Any,
    record_id: str,
    *,
    actor: str,
    source: str,
    reason: str,
    now: str,
) -> tuple[str, int] | None:
    """SessionRegistry.close, inside a write transaction the caller already holds.

    The same four writes as close (the row, the alias, the event and the export upsert), so a
    caller can count, guard and close under one lock.  A row already closed is left alone and
    answers None."""
    row = conn.execute(
        "SELECT closed_at FROM sessions WHERE record_id = ?", (record_id,)
    ).fetchone()
    if row is None or row["closed_at"]:
        return None
    letter, generation = registry._active_alias(conn, record_id)
    conn.execute(
        "UPDATE sessions SET closed_at = ?, state = 'closed' WHERE record_id = ?", (now, record_id)
    )
    conn.execute(
        "UPDATE alias_assignments SET retired_at = ? WHERE record_id = ? AND retired_at IS NULL",
        (now, record_id),
    )
    registry._insert_event(conn, record_id, letter, "close", actor, "closed", source, reason, now)
    registry._enqueue_session_upsert(conn, record_id, now)
    return letter, generation


def operator_reopen(
    registry: Any,
    record_id: str,
    *,
    actor: str,
    source: str,
    pick: str,
    parent: str = "",
) -> tuple[str, int, str]:
    """Give a closed chat a letter again (SessionRegistry.reopen), in the space it held.

    Moved here from the client letter module (AFC-721), so the Eavesdropper's reopen never imports a
    client module.  The registry it calls is this tree's own, whose `reopen` takes the pick
    and the parent, so a chat that held a pair comes back with a pair and none of the client's
    probing for an older registry is needed."""
    return registry.reopen(
        record_id,
        actor=actor,
        source=source,
        pick=pick,
        parent_session_id=parent,
    )


class Sweeper:
    """The one stale sweeper, run by the Eavesdropper beside its registry service (AFC-721).

    Every `interval_minutes` it ends the letters of chats that are stale (not seen for
    `stale_after_hours`, one window for every platform) AND replaced by a newer chat of the same
    seat on the same host and profile scope.  A quiet chat nobody replaced keeps its letter, and a
    new chat on one host never ends the chats of another.  The `sweep` API op runs the same pass
    for one platform and seat, with the same window, so there is one sweep and one window.

    The guard:  a pass that would end more than `max_share` of a (platform, host)'s open rows ends
    a bounded part of them, the quietest first, and leaves the rest for a later pass (an outage, a
    weekend, or rows arriving with old stamps make every chat look stale at once;  that is not a
    reason to end them all, and it is no reason to end none of them either:  a backlog above the
    share could never drain).  The group it held back is recorded in `refused`, with what it ended
    and what it deferred.  The pass reads, guards and closes in one write transaction.

    The daemon's tick asks `claim(now)` and runs a due pass on a short-lived thread of its own
    (one at a time), so a pass waiting on the store's lock never stalls routing, and no pass
    starts once the service it belongs to is dropped.  The last result is in `last`, which
    the daemon publishes in status.json as `registry_sweep`.  It never creates the store:  with
    no store it records that and sweeps nothing."""

    def __init__(
        self,
        service: RegistryService,
        *,
        interval_minutes: int,
        stale_after_hours: float,
        max_share: float = DEFAULT_SWEEP_MAX_SHARE,
        log: Callable[..., None] | None = None,
        feed_runner: Callable[[RegistryService, float], Mapping[str, Any]] | None = None,
        feed_scopes: frozenset[tuple[str, str]] = frozenset(),
    ) -> None:
        self.service = service
        self.interval_s = max(1, int(interval_minutes)) * 60.0
        self.stale_after_minutes = max(1, round(float(stale_after_hours) * 60))
        self.max_share = float(max_share)
        self.log = log or (lambda *_args, **_kwargs: None)
        self.feed_runner = feed_runner
        self.feed_scopes = frozenset(feed_scopes)
        self._protected_hosts: set[tuple[str, str]] = set(self.feed_scopes)
        self.next_at = 0.0
        self.last: dict[str, Any] | None = None
        self._lock = threading.Lock()
        service.sweeper = self

    def claim(self, now: float) -> bool:
        """True, and the next pass booked an interval later, when a pass is due at `now`."""
        if now < self.next_at:
            return False
        self.next_at = now + self.interval_s
        return True

    def schedule(self) -> dict[str, Any]:
        """When this sweeper runs, for the status document (AFC-833):  how often a pass is due
        (`interval_minutes`), after how long an unreplaced chat's letter ends
        (`stale_after_minutes`), and when the next pass is due (`next_at`, epoch seconds, or None
        before the tick has booked one).  A reader judges the last pass against the real interval
        instead of guessing one.  No lock:  the tick books a pass and the status is written on the
        same thread."""
        return {
            "interval_minutes": int(self.interval_s // 60),
            "stale_after_minutes": self.stale_after_minutes,
            "next_at": self.next_at or None,
        }

    def maybe_run(self, now: float) -> dict[str, Any] | None:
        if not self.claim(now):
            return None
        return self.run(now)

    def run(self, now: float) -> dict[str, Any]:
        """One timed pass over every platform;  never raises for a store problem."""
        result: dict[str, Any] = {
            "ran_at": now,
            "stale_after_minutes": self.stale_after_minutes,
            "platforms": {},
            "ended": 0,
            "refused": [],
            "kept": [],
            "ok": True,
        }
        if self.feed_runner is not None:
            with self._lock:
                db = self.service.db_path
                if (
                    not os.path.isfile(db)
                    or os.path.islink(db)
                    or not os.access(db, os.R_OK | os.W_OK)
                ):
                    feeds = {"ok": False, "error": "registry_unavailable"}
                    registry_available = False
                else:
                    # Keep every known provider scope safe while network discovery is in flight.  A
                    # direct platform sweep may run concurrently, but must not treat an unseen row as
                    # stale until this pass proves that provider discovery is complete.
                    self._protected_hosts.update(self.feed_scopes)
                    registry_available = True
            if registry_available:
                try:
                    feeds = self.feed_runner(self.service, now)
                except Exception as exc:  # noqa: BLE001 - provider data must never stop stale registry cleanup
                    feeds = {"ok": False, "error": type(exc).__name__}
                if not isinstance(feeds, Mapping):
                    feeds = {"ok": False, "error": "invalid_feed_report"}
            with self._lock:
                protected_hosts = {
                    (str(value["platform"]), str(value["host"]))
                    for value in feeds.values()
                    if isinstance(value, Mapping)
                    and value.get("protect_stale_cleanup") == 1
                    and value.get("platform")
                    and value.get("host")
                }
                # A known scope is released only by one matching, explicitly complete and
                # successful feed result.  Missing, malformed, partial, or failed results stay
                # protected so provider absence cannot close sessions during an outage.
                for scope in self.feed_scopes:
                    matches = [
                        value
                        for value in feeds.values()
                        if isinstance(value, Mapping)
                        and (value.get("platform"), value.get("host")) == scope
                    ]
                    if (
                        len(matches) == 1
                        and matches[0].get("ok") is True
                        and matches[0].get("complete") is True
                        and matches[0].get("protect_stale_cleanup") != 1
                    ):
                        protected_hosts.discard(scope)
                    else:
                        protected_hosts.add(scope)
                self._protected_hosts = protected_hosts
            result["feeds"] = feeds
            failed = feeds.get("ok") is False or any(
                isinstance(value, Mapping) and value.get("ok") is False for value in feeds.values()
            )
            if failed:
                result.update(ok=False, error="platform_feed_failed")
            if protected_hosts:
                result["cleanup_protected"] = [
                    {"platform": pf, "host": host} for pf, host in sorted(protected_hosts)
                ]
            self.log("operator-platform-feeds", feeds=feeds)
        else:
            protected_hosts = set()
        try:
            outcome = self.sweep()
        except (OR.RegistryUnavailable, OSError, ValueError, sqlite3.Error) as exc:
            result.update(ok=False, error=type(exc).__name__ + ": " + str(exc)[:200])
        else:
            for item in outcome["ended"]:
                entry = result["platforms"].setdefault(item["platform"], {})
                entry.setdefault(item["seat"], []).append(
                    {"label": item.get("label"), "record_id": item.get("record_id")}
                )
            result["ended"] = len(outcome["ended"])
            result["refused"] = outcome["refused"]
            result["kept"] = outcome.get("kept", [])
            if outcome["refused"]:
                result.update(ok=False, error="sweep_share_exceeded")
        self.last = result
        self.log(
            "registry-sweep",
            ok=result["ok"],
            ended=result["ended"],
            refused=len(result["refused"]),
            error=result.get("error", ""),
        )
        return result

    def sweep(
        self,
        platform: str = "",
        seat: str = "",
        *,
        excluded_hosts: set[tuple[str, str]] | frozenset[tuple[str, str]] | None = None,
    ) -> dict[str, Any]:
        """One guarded pass, for every platform or for one platform and seat.

        Answers {"ended": [...], "refused": [...]}.  Raises RegistryUnavailable when there is no
        store (it never creates one) and lets a sqlite error through to the caller."""
        if (
            not os.path.isfile(self.service.db_path)
            or os.path.islink(self.service.db_path)
            or not os.access(self.service.db_path, os.R_OK | os.W_OK)
        ):
            raise OR.RegistryUnavailable("the registry %s is not there" % self.service.db_path)
        only_platform = OR.normalize_platform(platform) if platform else ""
        # Seats compare case-insensitively, as the op's authority check does (kody 4544698048).
        only_seat = seat.strip().upper()
        cutoff = datetime.now(UTC) - timedelta(minutes=self.stale_after_minutes)
        ended: list[dict[str, Any]] = []
        refused: list[dict[str, Any]] = []
        # The rows a host attested keep their letters (AFC-878).  They are not a
        # share failure,  so they are counted apart from the pass's `refused`.
        kept_rows: list[dict[str, Any]] = []
        with self._lock:
            protected = self._protected_hosts if excluded_hosts is None else excluded_hosts
            registry = OR.SessionRegistry(self.service.db_path)
            try:
                with registry._write_txn() as conn:
                    rows = conn.execute(
                        "SELECT * FROM sessions WHERE closed_at IS NULL ORDER BY registered_at ASC"
                    ).fetchall()
                    groups: dict[tuple[str, str, str, str], list[Any]] = {}
                    hosts: dict[tuple[str, str], int] = {}
                    for row in rows:
                        key = (
                            row["platform"],
                            row["seat"],
                            row["verified_host"],
                            row["profile_scope"],
                        )
                        groups.setdefault(key, []).append(row)
                        pair = (row["platform"], row["verified_host"])
                        hosts[pair] = hosts.get(pair, 0) + 1
                    doomed: dict[tuple[str, str], list[Any]] = {}
                    for (pf, st, host, _scope), members in groups.items():
                        if (pf, host) in protected:
                            continue
                        if only_platform and pf != only_platform:
                            continue
                        if only_seat and str(st).strip().upper() != only_seat:
                            continue
                        for row in _stale_and_replaced(members, cutoff):
                            doomed.setdefault((pf, host), []).append(row)
                    # The idle test is a guess about the chat;  the chat's own host knows better,
                    # so a candidate is only retired when that host has attested (AFC-878).  A host
                    # with no fresh report is not evidence that its chats ended:  those rows keep
                    # their letters,  and the reason is named in the pass's answer.
                    reports: dict[tuple[str, str], Mapping[str, Any]] = {}
                    for pf, host in doomed:
                        reports[(pf, host)] = OR._host_liveness_row(conn, pf, host)
                    attested: dict[tuple[str, str], list[Any]] = {}
                    for key, members in doomed.items():
                        kept, held = OR.attested_retirement(
                            members, reports, cutoff, now=datetime.now(UTC)
                        )
                        attested[key] = kept
                        for row in held:
                            kept_rows.append(
                                {
                                    "platform": key[0],
                                    "host": key[1],
                                    "record_id": row["record_id"],
                                    "reason": row["reason"],
                                }
                            )
                    doomed = attested
                    now = OR._utcnow()
                    for (pf, host), members in sorted(doomed.items()):
                        open_count = hosts.get((pf, host), 0)
                        share = self.max_share * open_count
                        if len(members) > 1 and len(members) > share:
                            # A backlog above the share ends a bounded part of it, not none of it:  the
                            # rows a host has been away from longest go first, and the rest wait for a
                            # later pass.  A pass that ended none of them could never drain a backlog at
                            # all, so the share was a lock and not a bound (AFC-855).
                            ordered = _quietest_first(members)
                            allowed = max(1, int(math.floor(share)))
                            members = ordered[:allowed]
                            refused.append(
                                {
                                    "platform": pf,
                                    "host": host,
                                    "would_end": len(ordered),
                                    "open": open_count,
                                    "ended": len(members),
                                    "deferred": len(ordered) - len(members),
                                }
                            )
                            self.log(
                                "registry-sweep-deferred",
                                platform=pf,
                                host=host,
                                would_end=len(ordered),
                                ended=len(members),
                                deferred=len(ordered) - len(members),
                                open=open_count,
                            )
                        for row in members:
                            done = _close_row_in_txn(
                                registry,
                                conn,
                                row["record_id"],
                                actor="registry",
                                source=OR.STALE_SWEEP_SOURCE,
                                reason="stale and replaced by a newer session",
                                now=now,
                            )
                            if done is not None:
                                ended.append(
                                    {
                                        "record_id": row["record_id"],
                                        "label": done[0],
                                        "generation": done[1],
                                        "platform": pf,
                                        "seat": row["seat"],
                                        "verified_host": host,
                                        "native_session_id": row["native_session_id"],
                                        "title": row["title"],
                                        "last_seen_at": row["last_seen_at"],
                                        "reason": "stale and replaced by a newer session",
                                    }
                                )
            finally:
                registry.close_db()
        return {"ended": ended, "refused": refused, "kept": kept_rows}


def _quietest_first(rows: list[Any]) -> list[Any]:
    """The rows ordered by the time they were last seen, the oldest first:  a row a host has been away
    from longest is the one a pass ends first, so the rows that are left are the most recent of the
    backlog."""

    def key(row: Any) -> datetime:
        seen = OR._parse_instant(row["last_seen_at"])
        return seen if seen is not None else datetime.min.replace(tzinfo=UTC)

    return sorted(rows, key=key)


def _stale_and_replaced(members: list[Any], cutoff: datetime) -> list[Any]:
    """The rows of one (platform, seat, host, scope) group that are stale and replaced.

    The test is operator_registry.sweep_stale's, scoped to the group:  a row is stale when it
    was last seen before the cutoff, and replaced when another open row of the group was both
    seen and registered after it."""
    seen = {row["record_id"]: OR._parse_instant(row["last_seen_at"]) for row in members}
    registered = {row["record_id"]: OR._parse_instant(row["registered_at"]) for row in members}
    out = []
    for row in members:
        last_seen = seen.get(row["record_id"])
        if last_seen is None or last_seen >= cutoff:
            continue
        for other in members:
            if other["record_id"] == row["record_id"]:
                continue
            other_seen = seen.get(other["record_id"])
            other_registered = registered.get(other["record_id"])
            if (other_seen is None or other_seen > last_seen) and (
                other_registered is None or other_registered > last_seen
            ):
                out.append(row)
                break
    return out
