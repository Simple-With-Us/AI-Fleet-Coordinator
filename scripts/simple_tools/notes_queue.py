"""The Operator's Apple Notes queue (AFC-486, docs/protocols/operator-notes.md).

Hosts that cannot run apple-notes-coding.sh (the server's CLIs and stdio MCP, the hosted ST-MCP Worker)
send a request object here over signed HTTPS (notes_wire.py), and the seatless Mac runner (notes_runner.py) claims
it, runs the script and reports the result.  No Zulip message is involved.  The routes, served by the listener API
server (listener_api.py) under /notes/v1/:

    POST /notes/v1/requests                      WORKER, SERVER   enqueue one request for a seat
    GET  /notes/v1/requests/<SEAT>/<request_id>  WORKER, SERVER   the request's record
    GET  /notes/v1/log?<filters>                 WORKER, SERVER   the script's action log, as the runner sent it
    GET  /notes/v1/health                        WORKER, SERVER   queue counts and the runner's last contact
    POST /notes/v1/runner/claim                  RUNNER           the oldest queued request (long-poll up to 25 s)
    POST /notes/v1/runner/result                 RUNNER           the outcome of a claimed request
    POST /notes/v1/runner/log                    RUNNER           new action-log lines

A request runs only when ALL of these hold, checked here and again by the runner:  the principal signed it, the
principal may act for the seat (`[notes_queue] worker_seats` or `server_seats`), the seat is a live agent identity,
the request object is well formed (notes.check_request), it passes notes.request_problem for that seat (a create's
title carries the seat's own agent name, a create or update carries a session id unless the seat is a single-thread
identity), and its text passes the secret scan.  A request_id names one request per seat:  the same request sent
again answers its record, a different one under the same id is a conflict.

Every record is a mode-600 file, <state>/notes-queue/requests/<SEAT>/<request_id>.json, written durably before an
answer leaves, so a restart loses nothing.  A claimed write that does not report within LEASE_S becomes `unknown`
(never run twice:  it may have written);  a claimed read or list goes back to the queue, because reading twice
changes nothing.  A write's body is dropped from its record when it finishes, a read's or list's result after
RESULT_TTL_S, and finished records after KEEP_S.  Nothing here logs a key, a signature, a title or a body.

Python 3.11+, standard library only.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import parse_qsl, urlsplit

from . import identities as X
from . import identity as I
from . import live as L
from . import notes as N
from . import notes_wire as W
from . import secretscan
from . import session_ids as SI

QUEUE_DIR = "notes-queue"
REQUESTS_DIR = "requests"
ACTION_LOG = "notes-actions.jsonl"
LEASE_S = 1500.0  # above the script's 1,200-second cap (notes.SCRIPT_TIMEOUT_S)
QUEUED_TTL_S = 24 * 3600.0
RESULT_TTL_S = 3600.0
KEEP_S = 14 * 24 * 3600.0
QUEUE_MAX = 1000
SEAT_QUEUE_MAX = 200
READ_ATTEMPTS = 3
LOG_ROTATE_BYTES = 5 * 1024 * 1024
LOG_ROTATIONS = 10
LOG_BATCH_MAX = 200
#  The ids the duplicate check remembers:  more than the Mac's log can hold (six files of 5 MiB, and the shortest line
#  the script writes is about 450 bytes, so at most about 70,000 lines), so a runner that has lost its place and sends
#  every kept line again never sends one this check has forgotten.  About 16 MB in memory.
LOG_IDS_KEEP = 100_000
PRUNE_EVERY_S = 3600.0
FINAL = ("done", "refused", "unknown", "expired")
STATES = ("queued", "running") + FINAL
_REQUEST_PATH_RE = re.compile(
    r"^/notes/v1/requests/([A-Z0-9][A-Z0-9_-]{0,31})/([A-Za-z0-9][A-Za-z0-9_-]{7,63})$"
)
_STAMP_RE = re.compile(r"^\d{1,12}$")
_CLAIM_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_LOG_PARAMS = {"since_hours", "limit", "by_seat", "action", "title"}
_ERROR_CODES = frozenset(
    {
        "invalid_argument",
        "not_found",
        "unavailable",
        "outcome_unknown",
        "internal",
        "session_required",
    }
)
# The runner's error codes that prove a request's outcome:  nothing was written (the script refused it, found no
# such note, wanted a session, or never ran).  internal and outcome_unknown prove nothing.
DEFINITE_CODES = frozenset({"invalid_argument", "not_found", "session_required", "unavailable"})


class Principal(NamedTuple):
    name: str
    key: str
    seats: frozenset[str]


class Answer(NamedTuple):
    status: int
    body: dict[str, Any] | None


def _error(status: int, code: str, message: str) -> Answer:
    return Answer(status, {"error": code, "message": message})


def _iso(moment: float | None) -> str | None:
    return None if moment is None else N.iso_now(lambda: moment)


class NotesQueue:
    """One queue over one state root.  `principals` maps WORKER, SERVER and RUNNER to (key, seats);  a principal
    whose key is missing or shorter than 32 characters is not accepted at all (404, like an unknown one)."""

    def __init__(
        self,
        root: str,
        principals: Mapping[str, tuple[str, Iterable[str]]],
        *,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], float] = time.time,
        log: Callable[..., None] | None = None,
        note_link_hook: Callable[[str, str, str], None] | None = None,
    ) -> None:
        #: note_link_hook(seat, session_id, note_id) fires when a write finishes with a
        #: note id and the note carried a Session: line (OPS-1048):  the host wires it to the
        #: registry update that records apple_note_link on the session's row, and the Sheets
        #: drain exports it.  Failures inside the hook are the hook's to swallow;  the queue
        #: never lets one touch the request's own result.
        self.note_link_hook = note_link_hook
        self.dir = Path(root) / QUEUE_DIR
        self.requests_dir = self.dir / REQUESTS_DIR
        self.action_log = self.dir / ACTION_LOG
        self.principals: dict[str, Principal] = {}
        for name, (key, seats) in principals.items():
            if name in W.PRINCIPALS and isinstance(key, str) and len(key) >= W.MIN_KEY_LEN:
                self.principals[name] = Principal(
                    name,
                    key,
                    frozenset(str(seat).upper() for seat in seats if isinstance(seat, str)),
                )
        self.env = dict(env or {})
        self.clock = clock
        self.log = log or (lambda *_args, **_kwargs: None)
        self.lock = threading.Lock()
        self.changed = threading.Condition(self.lock)
        self.active: dict[
            tuple[str, str], dict[str, Any]
        ] = {}  # queued and running records, by (seat, request_id)
        self.log_ids: OrderedDict[str, None] = OrderedDict()
        self._last_prune = 0.0
        # When the runner last asked for work, last reported and last sent log lines (health, for the doctor and
        # Muster).  In memory:  a restart reads them as unknown until the runner's next poll, at most 25 s later.
        self.runner_polled_at: float | None = None
        self.runner_reported_at: float | None = None
        self.runner_logged_at: float | None = None
        self._load()

    # ---- storage ---------------------------------------------------------------------------------
    def _path(self, seat: str, request_id: str) -> Path:
        return self.requests_dir / seat / ("%s.json" % request_id)

    def _save(self, record: Mapping[str, Any]) -> None:
        L.write_json(
            str(self._path(record["seat"], record["request_id"])), dict(record), durable=True
        )

    def _read(self, seat: str, request_id: str) -> dict[str, Any] | None:
        record = L.read_json(str(self._path(seat, request_id)))
        return record if self._valid(record) else None

    @staticmethod
    def _valid(record: Any) -> bool:
        return (
            isinstance(record, dict)
            and isinstance(record.get("seat"), str)
            and isinstance(record.get("request_id"), str)
            and record.get("state") in STATES
            and isinstance(record.get("queued_at"), (int, float))
        )

    def _load(self) -> None:
        L.private_dir(str(self.requests_dir))
        for seat_dir in sorted(self.requests_dir.iterdir()):
            if not seat_dir.is_dir():
                continue
            for path in seat_dir.glob("*.json"):
                record = L.read_json(str(path))
                if self._valid(record) and record["state"] in ("queued", "running"):
                    self.active[(record["seat"], record["request_id"])] = record
        # The newest LOG_IDS_KEEP ids already kept:  the current log first, then the rotated copies newest first, a
        # whole file at a time, stopping once there are enough.  With the script's usual lines (about 750 bytes as
        # stored) the eleven files hold fewer than LOG_IDS_KEEP, so a full log is read whole:  about 55 MB, a second
        # or so, once per start.  Older files go in front, so the order stays oldest to newest.  Start-up only.
        recent: list[str] = []
        for index in range(LOG_ROTATIONS + 1):
            path = (
                self.action_log
                if index == 0
                else self.action_log.with_name("%s.%d" % (ACTION_LOG, index))
            )
            ids = [
                entry["id"] for entry in L.read_jsonl(str(path)) if isinstance(entry.get("id"), str)
            ]
            recent = ids + recent
            if len(recent) >= LOG_IDS_KEEP:
                break
        for entry_id in recent[-LOG_IDS_KEEP:]:
            self.log_ids[entry_id] = None

    # ---- the record's public view --------------------------------------------------------------
    @staticmethod
    def view(record: Mapping[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "contract": W.CONTRACT,
            "seat": record["seat"],
            "request_id": record["request_id"],
            "action": record.get("action"),
            "title": record.get("title"),
            "principal": record.get("principal"),
            "state": record["state"],
            "queued_at": _iso(record.get("queued_at")),
            "claimed_at": _iso(record.get("claimed_at")),
            "finished_at": _iso(record.get("finished_at")),
        }
        if "result" in record:
            out["result"] = record["result"]
        if "error" in record:
            out["error"] = record["error"]
        if record.get("result_expired"):
            out["result_expired"] = True
        return out

    @classmethod
    def _report_view(cls, record: Mapping[str, Any]) -> dict[str, Any]:
        """The record as a runner report is answered:  without its result, which the runner already holds, so an
        answer to a large read is never larger than the report it answers (or than a client reads)."""
        out = cls.view(record)
        out.pop("result", None)
        return out

    # ---- time-based changes ----------------------------------------------------------------------
    def _sweep(self, now: float) -> None:
        """Expire leases and stale queued requests, drop old results, and (hourly) delete old records.  Under the lock."""
        for key, record in list(self.active.items()):
            if record["state"] == "running" and now > float(record.get("lease_until") or 0):
                if record.get("action") in N.WRITE_ACTIONS:
                    record["lease_expired"] = (
                        True  # a late, definite report from the same claim may still settle it
                    )
                    self._finish(
                        record,
                        now,
                        state="unknown",
                        error={
                            "code": "outcome_unknown",
                            "message": "the Mac runner did not report within %d seconds, so the note may or may not "
                            "have been written.  Check the Coding folder, then send it again with a new request_id."
                            % int(LEASE_S),
                        },
                    )
                elif int(record.get("attempts") or 0) >= READ_ATTEMPTS:
                    self._finish(
                        record,
                        now,
                        state="refused",
                        error={
                            "code": "unavailable",
                            "message": "the Mac runner took this read %d times and never answered"
                            % READ_ATTEMPTS,
                        },
                    )
                else:
                    record.update(state="queued", claim=None, lease_until=None)
                    self._save(record)
            elif record["state"] == "queued" and now - float(record["queued_at"]) > QUEUED_TTL_S:
                self._finish(
                    record,
                    now,
                    state="expired",
                    error={
                        "code": "unavailable",
                        "message": "the Mac runner did not pick this up within 24 hours;  nothing was written",
                    },
                )
        if now - self._last_prune >= PRUNE_EVERY_S:
            self._last_prune = now
            self._prune(now)

    def _prune(self, now: float) -> None:
        for seat_dir in self.requests_dir.iterdir():
            if not seat_dir.is_dir():
                continue
            for path in seat_dir.glob("*.json"):
                record = L.read_json(str(path))
                if not self._valid(record) or record["state"] not in FINAL:
                    continue
                finished = float(record.get("finished_at") or record["queued_at"])
                if now - finished > KEEP_S:
                    try:
                        path.unlink()
                    except OSError:
                        pass
                elif record.get("result_expires_at") and now > float(record["result_expires_at"]):
                    record.pop("result", None)
                    record.pop("result_expires_at", None)
                    record["result_expired"] = True
                    L.write_json(str(path), record, durable=True)

    def _finish(
        self,
        record: dict[str, Any],
        now: float,
        *,
        state: str,
        result: Mapping[str, Any] | None = None,
        error: Mapping[str, Any] | None = None,
    ) -> None:
        record["state"] = state
        record["finished_at"] = now
        record.pop("lease_until", None)
        if result is not None:
            record["result"] = dict(result)
            if record.get("action") in ("read", "list"):
                record["result_expires_at"] = now + RESULT_TTL_S
        if error is not None:
            record["error"] = {
                "code": str(error.get("code"))[:40],
                "message": str(error.get("message") or "")[:400],
            }
        # Keep only the session id from the request before it is dropped:  a write the
        # lease sweep finishes as unknown can still be settled by a late definite
        # report, and that second finish needs the session to offer the note link.
        # The body itself is never retained.
        if "request" in record:
            record["session"] = (record.get("request") or {}).get("session")
        # the offer runs after the result lands and before the request body is dropped:
        # it reads both (the note id from the result, the session from the request)
        self._offer_note_link(record)
        record.pop(
            "request", None
        )  # the body (and a read's format) is not kept past the request's run
        self.active.pop((record["seat"], record["request_id"]), None)
        self._save(record)
        self.log(
            "notes-queue-finished", seat=record["seat"], action=record.get("action"), state=state
        )

    # Apple Notes' own URL form;  the note id the runner reports is the identifier it takes.
    NOTE_LINK_FORM = "notes://showNote?identifier={note_id}"
    SESSION_LINE_RE = re.compile(r"Session:\s*([A-Za-z0-9._-]{1,128})", re.IGNORECASE)

    def _offer_note_link(self, record: dict[str, Any]) -> None:
        """Hand (seat, session id, note id) to the host's link hook when a finished write
        created a note for a named session.  The Session: line is the note's own record of
        which chat it belongs to (the runner requires it), so the mapping needs nothing the
        request does not already carry.  Any failure is swallowed:  the note exists and the
        request is done whether or not its link was recorded."""
        if self.note_link_hook is None:
            return
        try:
            if record.get("state") != "done" or record.get("action") not in N.WRITE_ACTIONS:
                return
            note_id = str(((record.get("result") or {}).get("note_id")) or "")
            if not note_id:
                return
            request = record.get("request") or {}
            # A late definite report re-finishes a write whose request was dropped
            # by the lease sweep's unknown finish;  _finish kept the session id.
            session = str(request.get("session") or record.get("session") or "").strip()
            try:
                SI.check(session)
            except ValueError:
                # the structured field is the record;  the Session: line the note's own copy
                hay = " ".join(
                    str(request.get(name) or "") for name in ("title", "body") if request.get(name)
                )
                match = self.SESSION_LINE_RE.search(hay)
                session = match.group(1) if match else ""
            if not session:
                return
            self.note_link_hook(str(record.get("seat") or ""), session, note_id)
        except Exception:  # noqa: BLE001 - a link offer never disturbs the request's own finish
            return

    # ---- authentication --------------------------------------------------------------------------
    def authenticate(
        self, method: str, path: str, query: str, headers: Mapping[str, str], body: bytes
    ) -> Principal | Answer:
        name = (headers.get(W.PRINCIPAL_HEADER) or "").strip().upper()
        principal = self.principals.get(name)
        if principal is None:
            return _error(404, "not_found", "not found")
        timestamp = (headers.get(W.TIMESTAMP_HEADER) or "").strip()
        if not _STAMP_RE.fullmatch(timestamp) or abs(self.clock() - int(timestamp)) > W.MAX_SKEW_S:
            self.log("notes-api-refused", principal=name, reason="timestamp")
            return _error(401, "unauthorized", "unauthorized")
        expected = W.sign(principal.key, method, path, query, timestamp, name, body)
        signature = (headers.get(W.SIGNATURE_HEADER) or "").strip().lower()
        if not signature or not hmac.compare_digest(expected, signature):
            self.log("notes-api-refused", principal=name, reason="signature")
            return _error(401, "unauthorized", "unauthorized")
        return principal

    # ---- the router --------------------------------------------------------------------------------
    def handle(self, method: str, raw_path: str, headers: Mapping[str, str], body: bytes) -> Answer:
        """(status, JSON body or None) for one request under /notes/v1/.  Pure apart from the state root, so tests
        call it without a socket."""
        parts = urlsplit(raw_path)
        path, query = parts.path, parts.query
        if not path.startswith(W.PREFIX) or parts.fragment or len(query) > 1024:
            return _error(404, "not_found", "not found")
        if len(body) > W.MAX_BODY:
            return _error(413, "too_large", "the request body is larger than %d bytes" % W.MAX_BODY)
        method = method.upper()
        principal = self.authenticate(method, path, query, headers, body)
        if isinstance(principal, Answer):
            return principal
        payload: Any = None
        if method == "POST":
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
                # JSON can spell a lone surrogate (\ud800), which is not text:  refused here, once, so no record or
                # log line ever holds a string that cannot be written back out as UTF-8.
                json.dumps(payload, ensure_ascii=False).encode("utf-8")
            except (UnicodeError, ValueError, RecursionError):
                return _error(400, "invalid_argument", "the body is not JSON")
            if not isinstance(payload, dict):
                return _error(400, "invalid_argument", "the body must be a JSON object")
        writer = principal.name in (W.WORKER, W.SERVER)
        if method == "POST" and path == "/notes/v1/requests" and writer and not query:
            return self.enqueue(principal, payload)
        if method == "GET" and writer:
            match = _REQUEST_PATH_RE.fullmatch(path)
            if match and not query:
                return self.status(principal, match.group(1), match.group(2))
            if path == "/notes/v1/log":
                # Not seat-scoped, unlike a record:  every seat may list and read every Coding note (owner, Oct 22),
                # and the log never holds note text, so it is the whole fleet's;  by_seat filters it.
                return self.read_log(query)
            if path == "/notes/v1/health" and not query:
                return self.health()
        if method == "POST" and principal.name == W.RUNNER and not query:
            if path == "/notes/v1/runner/claim":
                return self.claim(payload)
            if path == "/notes/v1/runner/result":
                return self.result(payload)
            if path == "/notes/v1/runner/log":
                return self.append_log(payload)
        if method not in ("GET", "POST"):
            return _error(405, "method_not_allowed", "method not allowed")
        if path.startswith(("/notes/v1/requests", "/notes/v1/log", "/notes/v1/runner/")):
            return _error(403, "forbidden", "this principal may not use this path and method")
        return _error(404, "not_found", "not found")

    # ---- writers -----------------------------------------------------------------------------------
    def _seat_problem(self, principal: Principal, seat: Any) -> Answer | None:
        if not isinstance(seat, str) or not N.SEAT_RE.fullmatch(seat):
            return _error(400, "invalid_argument", "the body names no valid seat")
        if seat not in principal.seats:
            return _error(403, "forbidden", "%s may not act for %s" % (principal.name, seat))
        try:
            problem = X.agent_identity_problem(seat, registry=I.load_seat_registry(env=self.env))
        except I.SeatRegistryError:
            problem = (
                "the seat registry cannot be read, so %s cannot be checked as an agent identity"
                % seat
            )
        if problem:
            return _error(403, "forbidden", problem[:300])
        return None

    def enqueue(self, principal: Principal, payload: Mapping[str, Any]) -> Answer:
        seat = payload.get("seat")
        refused = self._seat_problem(principal, seat)
        if refused:
            return refused
        if set(payload) - {"seat", "request"}:
            return _error(
                400, "invalid_argument", "the body has a field this version does not know"
            )
        try:
            request = N.check_request(payload.get("request"))
        except N.NotesError as exc:
            return _error(400, exc.code, exc.message)
        problem = N.request_problem(request, seat, env=self.env)
        if problem:
            code = "session_required" if "session id is required" in problem else "invalid_argument"
            return _error(400, code, problem[:600])
        if request["action"] in N.WRITE_ACTIONS:
            for field, text in N.text_fields(request).items():
                kind = secretscan.scan(text)
                if kind:
                    return _error(
                        400,
                        "invalid_argument",
                        "refusing to write:  the %s looks like it contains %s" % (field, kind),
                    )
        digest = N.request_digest(request)
        now = self.clock()
        with self.lock:
            self._sweep(now)
            existing = self.active.get((seat, request["request_id"])) or self._read(
                seat, request["request_id"]
            )
            if existing is not None:
                if existing.get("digest") != digest:
                    return _error(
                        409, "conflict", "this request_id was already used for a different request"
                    )
                return Answer(200, self.view(existing))
            waiting = [r for r in self.active.values() if r["state"] == "queued"]
            if (
                len(waiting) >= QUEUE_MAX
                or sum(1 for r in waiting if r["seat"] == seat) >= SEAT_QUEUE_MAX
            ):
                return _error(503, "unavailable", "the notes queue is full;  try again later")
            record = {
                "seat": seat,
                "request_id": request["request_id"],
                "action": request["action"],
                "title": request.get("title"),
                "principal": principal.name,
                "state": "queued",
                "digest": digest,
                "request": request,
                "queued_at": now,
                "attempts": 0,
            }
            self._save(record)
            self.active[(seat, request["request_id"])] = record
            self.changed.notify_all()
        self.log(
            "notes-queue-queued", seat=seat, action=request["action"], principal=principal.name
        )
        return Answer(202, self.view(record))

    def status(self, principal: Principal, seat: str, request_id: str) -> Answer:
        if seat not in principal.seats:
            return _error(403, "forbidden", "%s may not act for %s" % (principal.name, seat))
        with self.lock:
            self._sweep(self.clock())
            record = self.active.get((seat, request_id)) or self._read(seat, request_id)
            if record is None:
                return _error(404, "not_found", "no request with that request_id for %s" % seat)
            return Answer(200, self.view(record))

    def read_log(self, query: str) -> Answer:
        try:
            raw = dict(parse_qsl(query, keep_blank_values=False, strict_parsing=bool(query)))
        except ValueError:
            return _error(400, "invalid_argument", "bad query")
        if set(raw) - _LOG_PARAMS:
            return _error(400, "invalid_argument", "unknown log filter")
        args: dict[str, Any] = dict(raw)
        for name in ("since_hours", "limit"):
            if name in args:
                if not re.fullmatch(r"\d{1,6}", args[name]):
                    return _error(
                        400, "invalid_argument", "argument '%s' must be an integer" % name
                    )
                args[name] = int(args[name])
        try:
            filters = N.check_log_args(args)
        except N.NotesError as exc:
            return _error(400, exc.code, exc.message)
        entries = N.log_filter(
            N.iter_log_files(self.action_log, rotations=LOG_ROTATIONS), **filters
        )
        return Answer(200, {"contract": W.CONTRACT, "entries": entries, "count": len(entries)})

    def health(self) -> Answer:
        """Counts and the runner's last contact, for the doctor (and so Muster):  no title, seat list or body."""
        now = self.clock()
        with self.lock:
            self._sweep(now)
            queued = [r for r in self.active.values() if r["state"] == "queued"]
            running = [r for r in self.active.values() if r["state"] == "running"]
            oldest = min((float(r["queued_at"]) for r in queued), default=None)
            return Answer(
                200,
                {
                    "contract": W.CONTRACT,
                    "queued": len(queued),
                    "running": len(running),
                    "oldest_queued_seconds": None if oldest is None else int(now - oldest),
                    "runner_polled_at": _iso(self.runner_polled_at),
                    "runner_reported_at": _iso(self.runner_reported_at),
                    "runner_logged_at": _iso(self.runner_logged_at),
                    "principals": sorted(self.principals),
                    "now": _iso(now),
                },
            )

    # ---- the runner --------------------------------------------------------------------------------
    def claim(self, payload: Mapping[str, Any]) -> Answer:
        wait = payload.get("wait", 0)
        if (
            isinstance(wait, bool)
            or not isinstance(wait, (int, float))
            or not 0 <= wait <= W.CLAIM_WAIT_MAX
        ):
            return _error(
                400, "invalid_argument", "wait must be 0 to %d seconds" % W.CLAIM_WAIT_MAX
            )
        deadline = time.monotonic() + float(wait)
        with self.lock:
            while True:
                now = self.clock()
                self.runner_polled_at = now
                self._sweep(now)
                waiting = sorted(
                    (r for r in self.active.values() if r["state"] == "queued"),
                    key=lambda r: float(r["queued_at"]),
                )
                if waiting:
                    record = waiting[0]
                    record.update(
                        state="running",
                        claim=secrets.token_urlsafe(18),
                        claimed_at=now,
                        lease_until=now + LEASE_S,
                        attempts=int(record.get("attempts") or 0) + 1,
                    )
                    self._save(record)
                    self.log(
                        "notes-queue-claimed", seat=record["seat"], action=record.get("action")
                    )
                    return Answer(
                        200,
                        {
                            "contract": W.CONTRACT,
                            "claim": record["claim"],
                            "seat": record["seat"],
                            "request_id": record["request_id"],
                            "principal": record.get("principal"),
                            "request": record["request"],
                            "lease_seconds": int(LEASE_S),
                        },
                    )
                left = deadline - time.monotonic()
                if left <= 0:
                    return Answer(204, None)
                self.changed.wait(timeout=min(left, 5.0))

    def result(self, payload: Mapping[str, Any]) -> Answer:
        seat, request_id, claim = (
            payload.get("seat"),
            payload.get("request_id"),
            payload.get("claim"),
        )
        if (
            not isinstance(seat, str)
            or not N.SEAT_RE.fullmatch(seat)
            or not isinstance(request_id, str)
            or not N.REQUEST_ID_RE.fullmatch(request_id)
            or not isinstance(claim, str)
            or not _CLAIM_RE.fullmatch(claim)
        ):
            # Checked before any lookup:  seat and request_id name a file under requests/, so a malformed one must
            # never reach a path.
            return _error(
                400, "invalid_argument", "a valid seat, request_id and claim are required"
            )
        if ("result" in payload) == ("error" in payload) or set(payload) - {
            "seat",
            "request_id",
            "claim",
            "result",
            "error",
        }:
            return _error(400, "invalid_argument", "send exactly one of result and error")
        if "error" in payload:
            error = payload["error"]
            if not isinstance(error, Mapping) or not all(
                error.get(key) is None or isinstance(error.get(key), str)
                for key in ("code", "message")
            ):
                return _error(
                    400, "invalid_argument", "error must be an object with a text code and message"
                )
        if "result" in payload:
            payload = dict(
                payload, result=self._withhold_read(payload["result"])
            )  # before the lock:  a long scan
        now = self.clock()
        with self.lock:
            self.runner_reported_at = now
            record = self.active.get((seat, request_id)) or self._read(seat, request_id)
            if record is None:
                return _error(404, "not_found", "no such request")
            if record["state"] in FINAL:
                if record.get("claim") != claim:
                    return _error(409, "conflict", "this request is already finished")
                # Only a result, or an error that proves the outcome (DEFINITE_CODES), settles it;  an internal, a
                # missing or unknown code, or outcome_unknown leaves the write unknown.
                definite = "result" in payload or (payload["error"].get("code") in DEFINITE_CODES)
                if not (record.get("lease_expired") and definite):
                    return Answer(
                        200, self._report_view(record)
                    )  # the same report again:  already recorded
                # The lease ran out (the Mac slept or lost the network) and the write was called unknown, but the
                # runner now knows what happened:  record that, so notes_status tells the truth instead of leaving
                # the caller to send a note that was written again under a new request_id.
                record.pop("error", None)
                record.pop("lease_expired", None)
                record["late_report"] = True
            elif record["state"] != "running" or record.get("claim") != claim:
                return _error(409, "conflict", "this claim does not hold the request")
            if "error" in payload:
                error = payload["error"]
                code = str(error.get("code") or "internal")
                code = code if code in _ERROR_CODES else "internal"
                if (
                    record.get("action") in ("read", "list")
                    and code == "unavailable"
                    and record["state"] == "running"
                    and int(record.get("attempts") or 0) < READ_ATTEMPTS
                ):
                    # A read the runner could not finish this time (its script timed out, say) changes nothing, so it
                    # goes back to the queue for another try, as a read whose lease runs out does;  the last try's
                    # answer is final.
                    record.update(state="queued", claim=None, lease_until=None)
                    self._save(record)
                    return Answer(200, self._report_view(record))
                if record.get("action") in ("create", "update") and code not in DEFINITE_CODES:
                    # A create or update that failed in a way that does not prove nothing was written (an
                    # unplanned exit, say) may have written the note:  unknown, never a refusal a retry repeats.
                    code = "outcome_unknown"
                state = "unknown" if code == "outcome_unknown" else "refused"
                self._finish(
                    record, now, state=state, error={"code": code, "message": error.get("message")}
                )
            else:
                cleaned = self._clean_result(record.get("action"), payload["result"])
                if cleaned is None:
                    return _error(
                        400, "invalid_argument", "the result does not fit the request's action"
                    )
                self._finish(record, now, state="done", result=cleaned)
            return Answer(200, self._report_view(record))

    @staticmethod
    def _withhold_read(raw: Any) -> Any:
        """A read result with every secret-shaped line, and a secret-shaped title, withheld, and cut back to READ_MAX on
        a whole line if a marker made it longer.  The runner already did this on the Mac;  doing it again keeps a
        credential out of the stored record even from an older runner.  Called before the lock is taken, since it
        scans up to 1.5 MB.  Anything not shaped like a read result is returned as it is, for _clean_result to judge."""
        note = raw.get("note") if isinstance(raw, Mapping) else None
        if not isinstance(note, Mapping) or not isinstance(note.get("body"), str):
            return raw
        if len(note["body"].encode("utf-8")) > N.READ_MAX:
            return raw  # _clean_result refuses it
        marked, _ = N.withhold_secrets(note["body"])
        out = dict(note, body=N.cut_body(marked, N.READ_MAX))
        if out["body"] != marked:
            out["truncated"] = True
        title = note.get("title")
        if isinstance(title, str) and N.withhold_secrets(title)[1]:
            out["title"] = N.WITHHELD  # as a list and the log show a secret-shaped title
        return dict(raw, note=out)

    @staticmethod
    def _clean_result(action: Any, raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, Mapping):
            return None
        if action in N.WRITE_ACTIONS:
            out: dict[str, Any] = {"status": "done"}
            for key in ("note_id", "pin_skipped", "tables_flattened"):
                if isinstance(raw.get(key), str) and raw[key]:
                    out[key] = raw[key][:200]
            return out
        if action == "read":
            note = raw.get("note")
            if not isinstance(note, Mapping) or not isinstance(note.get("body"), str):
                return None
            size = len(note["body"].encode("utf-8"))
            if size > N.READ_MAX:
                return None
            # Each known field of its own type and bounds, and nothing else, so a malformed result is never stored
            # as if it were valid.  The size and the marker count are the stored body's own, never the runner's word.
            keep: dict[str, Any] = {
                "body": note["body"],
                "bytes": size,
                "withheld": note["body"].count(N.WITHHELD),
            }
            for key in ("title", "id", "created", "modified", "format"):
                if isinstance(note.get(key), str):
                    keep[key] = note[key][: 400 if key == "title" else 200]
            if isinstance(note.get("truncated"), bool):
                keep["truncated"] = note["truncated"]
            return {"note": keep}
        if action == "list":
            if not isinstance(raw.get("notes"), list):
                return None
            return N.list_result(raw)
        return None

    def append_log(self, payload: Mapping[str, Any]) -> Answer:
        lines = payload.get("lines")
        if not isinstance(lines, list) or len(lines) > LOG_BATCH_MAX:
            return _error(
                400,
                "invalid_argument",
                "lines must be a list of at most %d entries" % LOG_BATCH_MAX,
            )
        now = self.clock()
        accepted: list[dict[str, Any]] = []
        seen: set[str] = set()
        duplicates = 0
        with self.lock:
            self.runner_logged_at = now
            for raw in lines:
                try:
                    entry = N.clean_log_entry(raw)
                except Exception as exc:  # noqa: BLE001 - one odd line never costs the rest of the batch
                    self.log(
                        "notes-queue-log-line-refused", error=type(exc).__name__
                    )  # the type name only
                    entry = None
                if entry is None:
                    continue
                if entry["id"] in self.log_ids or entry["id"] in seen:
                    duplicates += 1
                    continue
                entry["received_at"] = N.iso_now(lambda: now)
                accepted.append(entry)
                seen.add(entry["id"])
            if accepted:
                self._rotate_log()
                L.append_jsonl(str(self.action_log), accepted)
            # Marked only once the lines are on disk:  a failed append leaves them unmarked, so the runner's resend
            # of the same batch is kept instead of being dropped as duplicates.
            for entry in accepted:
                self.log_ids[entry["id"]] = None
            while len(self.log_ids) > LOG_IDS_KEEP:
                self.log_ids.popitem(last=False)
        return Answer(
            200, {"contract": W.CONTRACT, "accepted": len(accepted), "duplicates": duplicates}
        )

    def _rotate_log(self) -> None:
        try:
            if os.path.getsize(self.action_log) < LOG_ROTATE_BYTES:
                return
        except OSError:
            return
        for index in range(LOG_ROTATIONS - 1, 0, -1):
            older = self.action_log.with_name("%s.%d" % (ACTION_LOG, index))
            if older.exists():
                os.replace(older, self.action_log.with_name("%s.%d" % (ACTION_LOG, index + 1)))
        os.replace(self.action_log, self.action_log.with_name("%s.1" % ACTION_LOG))
