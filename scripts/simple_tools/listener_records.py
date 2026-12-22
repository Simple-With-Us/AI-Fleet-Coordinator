"""The listener's per-seat records as plain views (AFC-330, part B):  status, the seat inbox, the owner
queue, the wake ledger, held-back wakes, leases and live inboxes, and chat nudges.

Three readers share these functions:  `simple-chat listener ...` (the CLI), the stdio MCP's listener_*
tools, and the server listener's signed read API (listener_api.py), which the hosted Worker calls.
Every view is for ONE seat, the caller's own:  callers pass the seat their identity resolved (the CLI
and stdio) or the seat a request was signed for (the read API), never a seat taken from arguments.

The files stay the daemon's (live.py, heldback.py, wakes.py, chat_nudges.py).  Reads never move a
cursor;  the few acts (`ack_inbox`, `mark_surfaced`, `clear_held`, `drain`) take the same locks the
daemon takes and only ever move forward.  A seat directory or record file open to group or other
users (mode bits 077) or owned by someone else is refused rather than read:  the listener writes
700 and 600, so anything else was not written by it.

Views carry Zulip-authored strings (bodies, topic names, sender names) as they are stored;  each
surface fences them as untrusted before showing them.  Python 3.11+, standard library only.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from collections.abc import Mapping
from typing import Any

from . import heldback as HELD
from . import live as L
from . import wakes as W
from .zulip import UsageError

SEAT_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,31}$")
RECORDS = ("status", "inbox", "pending-inbox", "owner-queue", "wakes", "held-back")
_LEASE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _check_private(path: str, what: str) -> None:
    """Refuse a path that is open to group or other users, or not owned by this user."""
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise UsageError("cannot read the %s (%s)" % (what, exc.strerror)) from None
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise UsageError("the %s is owned by another user; refusing to read it" % what)
    if info.st_mode & 0o077:
        raise UsageError(
            "the %s is readable by other users (mode %o); the listener writes %s, so refusing to read it "
            "(chmod %s it)"
            % (
                what,
                info.st_mode & 0o777,
                "700" if os.path.isdir(path) else "600",
                "700" if os.path.isdir(path) else "600",
            )
        )


def seat_paths(root: str, seat: str) -> L.SeatPaths:
    """The seat's paths, after the seat name and the directory's mode are checked."""
    if not isinstance(seat, str) or not SEAT_RE.fullmatch(seat):
        raise UsageError("not a seat name")
    paths = L.SeatPaths(root, seat)
    _check_private(paths.seat_dir, "%s state directory" % seat)
    return paths


def _private(path: str, what: str) -> str:
    _check_private(path, what)
    return path


def _rows(path: str, what: str) -> list[dict[str, Any]]:
    return L.read_jsonl(_private(path, what))


# --------------------------------------------------------------------------------------------
# Seat inbox and owner queue
# --------------------------------------------------------------------------------------------


def inbox_cursor(paths: L.SeatPaths) -> int:
    value = L.read_json(_private(paths.local_cursor, "seat-inbox cursor")).get("seq")
    return value if _int(value) is not None else 0


def inbox_item(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "seq": _int(row.get("seq")),
        "id": _int(row.get("id")),
        "kind": row.get("kind", "message"),
        "class": row.get("class"),
        "dm": row.get("type") == "private",
        "channel": row.get("channel"),
        "topic": row.get("topic"),
        "sender_id": _int(row.get("sender_id")),
        "sender": row.get("sender"),
        "is_bot": row.get("is_bot"),
        "owner": bool(row.get("owner")),
        "time": row.get("time"),
        "body": row.get("content"),
    }


def inbox_view(
    root: str,
    seat: str,
    *,
    since_seq: int | None = None,
    limit: int = 20,
    include_delivered: bool = False,
) -> dict[str, Any]:
    """Seat-inbox items after the acknowledged cursor (or after since_seq), oldest first.  Never
    moves the cursor.  `pending` counts every unacknowledged undelivered item, `next_seq` is the last
    seq shown (pass it as since_seq, or ack it)."""
    paths = seat_paths(root, seat)
    cursor = inbox_cursor(paths)
    floor = cursor if since_seq is None else since_seq
    rows = [r for r in _rows(paths.seat_inbox, "seat inbox") if _int(r.get("seq")) is not None]
    pending = [r for r in rows if r["seq"] > cursor and not r.get("delivered_to")]
    items = [
        r for r in rows if r["seq"] > floor and (include_delivered or not r.get("delivered_to"))
    ]
    shown = items[: max(0, limit)]
    return {
        "seat": seat,
        "cursor": cursor,
        "pending": len(pending),
        "items": [inbox_item(r) for r in shown],
        "next_seq": shown[-1]["seq"] if shown else (floor or None),
    }


def pending_item(
    row: Mapping[str, Any], receipt: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """One pending-inbox item:  the inbox view's fields, plus the router's stored classification
    (`classes`, `wake_worthy`, `wake_owner`) exactly as the daemon wrote the row, so a caller can
    see why the prefilter marked it wake-worthy without any second classifier, plus the `receipt`
    (wake_receipts) of how the wake ledger routed it, or None when no ledger wake carries it."""
    item = inbox_item(row)
    classes = row.get("classes")
    item["classes"] = (
        [c for c in classes if isinstance(c, str)] if isinstance(classes, list) else []
    )
    item["wake_worthy"] = bool(row.get("wake_worthy"))
    item["wake_owner"] = bool(row.get("wake_owner"))
    item["receipt"] = dict(receipt) if receipt is not None else None
    return item


# The shapes a receipt's words must have.  Every word comes out of the wake ledger, which the
# daemon writes from fixed codes;  a value that is not shaped like one is dropped, so a receipt can
# never carry message text, an error string or anything a Zulip author could have written.
_WAKE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")
_STATE_RE = re.compile(r"^[a-z_]{1,32}$")
_VIA_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
# The ledger states of a wake that never went to an adapter:  the `reason` row field is then a fixed
# code (`leased`, `loop_guard`, `wakes_per_hour`, `wake_type_not_runnable`, ...) and says where the wake went or
# why it stopped.  A `failed` row's reason is free text, so it is never read for the via.
_STOP_STATES = ("skipped", "dropped", "held_back", "surfaced", "expired", "evicted")


def _number(value: Any) -> float | None:
    """A finite number for a real timestamp, else None (a bool, a string, NaN and infinity are None)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:  # an integer too large for a float
        return None
    return number if math.isfinite(number) else None


def _word(value: Any, shape: re.Pattern[str]) -> str | None:
    return value if isinstance(value, str) and shape.fullmatch(value) else None


def _receipt(wake_id: str, view: Mapping[str, Any]) -> dict[str, Any]:
    """One wake's receipt from its merged ledger view:  `state` is the ledger's latest state word and
    `at` the view's `ts`, the time the wake itself last moved.  For a wake the one wake router
    accepted, that latest word is the router's terminal outcome once the daemon read it
    (`delivered`, `undelivered` or `unknown`, wakes.OUTCOME_STATES), and `done` until then;  the
    outcome row does not move `at` (wakes.Ledger.wakes).

    `via` is how the wake was or was not carried, in the ledger's own words (the `adapter` that took it, or
    the `reason` code of a wake that stopped before it ran), else None;  it says nothing of the router's own choice."""
    state = _word(view.get("state"), _STATE_RE)
    via = _word(view.get("adapter"), _VIA_RE)
    if state in _STOP_STATES:
        via = _word(view.get("reason"), _VIA_RE) or via
    return {"wake_id": wake_id, "state": state, "via": via, "at": _number(view.get("ts"))}


def wake_receipts(paths: L.SeatPaths, message_ids: set[int]) -> dict[int, dict[str, Any]]:
    """message id -> the receipt of the wake the ledger routed it through, for the ids that have one.

    A seat-inbox row carries no wake id:  the wake ledger names its triggers (`trigger_ids`), and
    that message-id join is the daemon's own (daemon._wake_already_recorded).  When more than one
    ledger wake carries a message (a catch-up or a requeue mints a new wake for it, a coalesced wake
    absorbs another) the newest wake wins, and a `merged` wake only when no other carries the id.

    Only the last TAIL_BYTES of the ledger are read (_ledger_receipts), so a wake older than that window
    gets no receipt, which the item shows as None (the documented fail-soft behaviour).

    Read-only:  the ledger is read through its own merged view and no file, cursor or ack is
    written.  An unreadable ledger (open to other users, owned by another user) is refused like
    every other record here, but it never takes the pending read down with it:  every receipt is
    then absent, which the item shows as None."""
    if not message_ids:
        return {}
    try:
        joined = _ledger_receipts(_private(paths.wakes, "wake ledger"))
    except UsageError:
        return {}
    return {m: dict(joined[m]) for m in message_ids if m in joined}


# How much of the end of the wake ledger a pending read looks at.  The ledger keeps 90 days and a busy seat
# writes a row for every state change, so reading all of it on every poll would cost more each day.
TAIL_BYTES = 1 << 20


class _TailRows:
    """The rows of a ledger's tail, with the ledger's own merge (`Ledger.wakes`) over them."""

    wakes = W.Ledger.wakes

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def rows(self) -> list[dict[str, Any]]:
        return self._rows


def _tail_rows(fd: int, size: int, window: int) -> list[dict[str, Any]]:
    """The complete rows inside the last `window` bytes of the file behind `fd`, oldest first.

    One bounded read, never the whole file:  the byte before the window is read too, to tell a row
    that starts exactly at the window's edge (kept) from the end of one that began before it, which is
    dropped unparsed.  A torn last line or a line that is not a JSON object is skipped, as read_jsonl does."""
    if size <= 0:
        return []
    start = size - window - 1 if size > window else 0
    data = b""
    while len(data) < size - start:
        chunk = os.pread(fd, size - start - len(data), start + len(data))
        if not chunk:
            break
        data += chunk
    if size > window:
        newline = data.find(b"\n")  # the first byte read is the one before the window
        data = data[newline + 1 :] if newline >= 0 else b""
    rows: list[dict[str, Any]] = []
    for line in data.split(b"\n"):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _join(rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """message id -> receipt over ledger rows:  the merged views, then the newest wake per message."""
    best: dict[int, tuple[tuple[bool, float, int], dict[str, Any]]] = {}
    for order, (wake_id, view) in enumerate(_TailRows(rows).wakes().items()):
        triggers = view.get("trigger_ids")
        if not _WAKE_ID_RE.fullmatch(wake_id) or not isinstance(triggers, list):
            continue
        born = [t for t in map(_number, (view.get("times") or {}).values()) if t is not None]
        rank = (view.get("state") != "merged", min(born) if born else float("-inf"), order)
        receipt = None
        for message_id in {_int(i) for i in triggers} - {None}:
            if message_id not in best or rank > best[message_id][0]:
                receipt = receipt or _receipt(wake_id, view)
                best[message_id] = (rank, receipt)
    return {message_id: found[1] for message_id, found in best.items()}


# One entry, for the ledger last read:  (path, device, inode, size, mtime in ns, window) -> the joined map.
# The map holds message ids and receipts (four ledger words each), never a row or any text.  An unchanged
# ledger is not read again between polls;  an append, a truncate and a replace (a new inode, as the
# ledger's prune makes) each change the key, so each is read afresh.  The read API is threaded, hence the lock.
_receipt_cache: tuple[tuple[Any, ...], dict[int, dict[str, Any]]] | None = None
_receipt_lock = threading.Lock()


def _clear_receipt_cache() -> None:
    global _receipt_cache
    with _receipt_lock:
        _receipt_cache = None


def _ledger_receipts(path: str) -> dict[int, dict[str, Any]]:
    """The joined map for the ledger at `path`:  from the cache when the file is unchanged, else from a
    bounded tail read.  A missing, unreadable or rotated-away ledger is an empty map."""
    global _receipt_cache
    window = TAIL_BYTES
    try:
        info = os.stat(path)
    except OSError:
        _clear_receipt_cache()
        return {}
    key = (path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, window)
    with _receipt_lock:
        if _receipt_cache is not None and _receipt_cache[0] == key:
            return _receipt_cache[1]
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return {}
    try:
        # The file read is the one stamped:  it may have grown since the stat above.
        info = os.fstat(fd)
        key = (path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, window)
        joined = _join(_tail_rows(fd, info.st_size, window))
    except OSError:
        return {}
    finally:
        os.close(fd)
    with _receipt_lock:
        _receipt_cache = (key, joined)
    return joined


def pending_inbox_view(
    root: str, seat: str, *, after_seq: int = 0, limit: int = 20
) -> dict[str, Any]:
    """Wake-worthy seat-inbox items after `after_seq`, oldest first (the pending read a hosted
    seat polls:  OPS-1047).  An item is pending when its seq is past `after_seq`, its stored row
    carries the router prefilter's `wake_worthy` verdict (daemon.make_item, from router.prefilter),
    it was not delivered to a lease, and the wake that carries it does not have the wake router's
    `delivered` outcome (AFC-824).  An item whose wake the router left undelivered, or whose
    outcome is unknown or still awaited, stays pending, and so does one whose wake is older than
    the ledger window read here.  `delivered` is the router's own word, which includes a hand-over
    it has no proof of (the outcome row's `delivered` is then null, wakes.RECEIPT_TERMINAL).  A
    held-back message another wake listed is not carried by that wake:  the list names it without
    its text, so it stays pending until a wake that carries it is delivered.  Both the active
    inbox file and its rotated `.1` copy are read (a row the daemon rotated before the seat
    polled is still pending).  `count` is every pending item after `after_seq`, not
    just the page shown;  `latest_seq` is the newest seq in the inbox file, pending or not, so a
    check with no pending items still learns how far the inbox has run.  Read-only like every
    view here:  neither the acknowledged cursor (seat-inbox.cursor.json) nor the daemon's own
    cursor.json or seat-inbox.meta.json is read for a floor or ever moved.

    Each shown item also carries a `receipt` (wake_receipts):  `{wake_id, state, via, at}` joined
    from the wake ledger by message id, or None when no ledger wake carries the message.  It is
    read-only like the rest.  The ledger is read (one bounded tail read, cached while the file is
    unchanged) whenever there is a candidate item, a count-only read (limit 0) included, because
    the count leaves out the delivered ones;  a read with no candidate never opens it."""
    paths = seat_paths(root, seat)
    # Both inbox files, reconciled like the daemon's _seat_inbox_rows:  rotation moves the whole
    # file to seat-inbox.jsonl.1 and starts a fresh one, so a wake-worthy row still waiting for a
    # poll can live only in the rotated copy.  Keyed by seq, the current file's row wins over the
    # rotated copy's, and a later line wins within a file.
    by_seq: dict[int, dict[str, Any]] = {}
    for path in (paths.seat_inbox + ".1", paths.seat_inbox):
        for row in _rows(path, "seat inbox"):
            seq = _int(row.get("seq"))
            if seq is not None:
                by_seq[seq] = row
    rows = [by_seq[seq] for seq in sorted(by_seq)]
    latest_seq = max((r["seq"] for r in rows), default=0)
    candidates = [
        r
        for r in rows
        if r["seq"] > after_seq and r.get("wake_worthy") and not r.get("delivered_to")
    ]
    receipts = wake_receipts(
        paths, {i for i in (_int(r.get("id")) for r in candidates) if i is not None}
    )
    pending = [
        r for r in candidates if (receipts.get(_int(r.get("id"))) or {}).get("state") != W.DELIVERED
    ]
    shown = pending[: max(0, limit)]
    return {
        "seat": seat,
        "after_seq": after_seq,
        "count": len(pending),
        "latest_seq": latest_seq,
        "items": [pending_item(r, receipts.get(_int(r.get("id")))) for r in shown],
        "next_seq": shown[-1]["seq"] if shown else after_seq,
    }


def ack_inbox(root: str, seat: str, upto: int) -> int:
    """Move the seat-inbox cursor forward to `upto` (never back, never past the newest item)."""
    paths = seat_paths(root, seat)
    newest = max(
        (r["seq"] for r in _rows(paths.seat_inbox, "seat inbox") if _int(r.get("seq")) is not None),
        default=0,
    )
    target = min(int(upto), newest)

    def mutate(data: dict[str, Any]) -> int:
        current = data.get("seq") if _int(data.get("seq")) is not None else 0
        data["seq"] = max(current, target)
        return data["seq"]

    return L.update_json(_private(paths.local_cursor, "seat-inbox cursor"), mutate)


def owner_item(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "seq": _int(row.get("seq")),
        "kind": row.get("kind"),
        "title": row.get("title"),
        "body": row.get("text"),
        "risk": row.get("risk"),
        "note": row.get("note"),
        "owner": bool(row.get("owner")),
        "ts": row.get("ts"),
        "trigger_ids": [i for i in row.get("trigger_ids") or [] if _int(i) is not None]
        if isinstance(row.get("trigger_ids"), list)
        else [],
        "sender_id": _int(row.get("sender_id")),
    }


def owner_queue_view(
    root: str, seat: str, *, all_notes: bool = False, limit: int = 20
) -> dict[str, Any]:
    paths = seat_paths(root, seat)
    surfaced = L.read_json(_private(paths.owner_queue_meta, "owner-queue mark")).get("surfaced")
    surfaced = surfaced if _int(surfaced) is not None else 0
    rows = [r for r in _rows(paths.owner_queue, "owner queue") if _int(r.get("seq")) is not None]
    pending = [r for r in rows if r["seq"] > surfaced]
    shown = (rows if all_notes else pending)[-max(0, limit) :] if limit else []
    return {
        "seat": seat,
        "surfaced": surfaced,
        "pending": len(pending),
        "items": [owner_item(r) for r in shown],
    }


def mark_surfaced(root: str, seat: str, upto: int) -> int:
    paths = seat_paths(root, seat)
    newest = max(
        (
            r["seq"]
            for r in _rows(paths.owner_queue, "owner queue")
            if _int(r.get("seq")) is not None
        ),
        default=0,
    )
    target = min(int(upto), newest)

    def mutate(data: dict[str, Any]) -> int:
        current = data.get("surfaced") if _int(data.get("surfaced")) is not None else 0
        data["surfaced"] = max(current, target)
        return data["surfaced"]

    return L.update_json(_private(paths.owner_queue_meta, "owner-queue mark"), mutate)


# --------------------------------------------------------------------------------------------
# Wakes and held-back wakes
# --------------------------------------------------------------------------------------------


def wake_item(view: Mapping[str, Any], now: float | None = None) -> dict[str, Any]:
    """One wake of the wakes view.  A wake the one wake router accepted also carries
    `receipt_awaited` while its outcome is still to be read, and once it has one, the receipt
    fields its outcome row kept (wakes.outcome_fields, read back under the same shapes)."""
    item = {
        "wake_id": view.get("wake_id"),
        "state": view.get("state"),
        "ts": view.get("ts"),
        "dm": view.get("type") == "private",
        "channel": view.get("channel"),
        "topic": view.get("topic"),
        "trigger_ids": [i for i in view.get("trigger_ids") or [] if _int(i) is not None],
        "owner": bool(view.get("owner")),
        "action": view.get("action"),
        "reason": view.get("reason"),
        "catch_up": bool(view.get("catch_up")),
        "by": view.get("by"),
    }
    if view.get("state") in W.OUTCOME_STATES:
        item.update(W.outcome_fields(view))
    elif view.get("state") == "done" and view.get("receipt_awaited") is True:
        item["receipt_awaited"] = True
    # AFC-971:  the router holds it for review, and since when (the rule the held count uses).
    at = time.time() if now is None else now
    since = view.get("router_held_since")
    if W.router_held_view(view, at) and isinstance(since, (int, float)):
        item["router_held"] = True
        item["router_held_seconds"] = max(0, int(at - since))
    not_woken = own_tags_not_woken(view)
    if not_woken:
        item["own_tags_not_woken"] = not_woken
    return item


def own_tags_not_woken(view: Mapping[str, Any]) -> list[str]:
    """The sibling pairs one chat's tag also named but did not wake (AFC-972):  a post makes one
    wake, for its first address.  Only two-capital pairs are read back."""
    pairs = view.get("own_tags_not_woken")
    if not isinstance(pairs, list):
        return []
    return [p for p in pairs if isinstance(p, str) and re.fullmatch(r"[A-Z]{2}", p)]


def wakes_view(
    root: str,
    seat: str,
    *,
    since_hours: float | None = 24,
    state: str | None = None,
    limit: int = 30,
    now: float | None = None,
    views: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """The wakes view.  `views` are the seat's merged ledger views when the caller already read
    them (status_view), so the ledger is parsed once."""
    paths = seat_paths(root, seat)
    now = time.time() if now is None else now
    if views is None:
        views = W.Ledger(_private(paths.wakes, "wake ledger")).wakes()
    since = now - float(since_hours) * 3600 if since_hours else 0
    rows = sorted(
        (
            v
            for v in views.values()
            if float(v.get("ts") or 0) >= since and (state is None or v.get("state") == state)
        ),
        key=lambda v: float(v.get("ts") or 0),
    )
    by_state: dict[str, int] = {}
    for view in rows:
        by_state[str(view.get("state"))] = by_state.get(str(view.get("state")), 0) + 1
    # The wake router's outcomes among these wakes (AFC-824).  `awaiting` counts every wake whose
    # `done` row says it went to the router (`receipt_awaited`) and that has no outcome yet,
    # however old:  its reads run until wakes.RECEIPT_DEADLINE after the 2xx, past a 24-hour
    # window, and a wake leaves the count once its outcome is written.  A `done` wake from before
    # the listener read receipts is not counted, though a start may read it (wakes.outcome_counts).
    outcomes = W.outcome_counts(rows)
    outcomes["awaiting"] = W.outcome_counts(views.values())["awaiting"]
    result = {
        "seat": seat,
        "total": len(rows),
        "by_state": dict(sorted(by_state.items())),
        "outcomes": outcomes,
        "items": [wake_item(v, now) for v in (rows[-limit:] if limit else [])],
    }
    # One chat's tags of two or more siblings in one post (AFC-972):  the wakes in this window that
    # woke one sibling and named another they did not wake.  Present only when there are some.
    several = sum(1 for v in rows if own_tags_not_woken(v))
    if several:
        result["own_tags_not_woken"] = several
    return result


def held_back_view(
    root: str,
    seat: str,
    *,
    limit: int = 50,
    now: float | None = None,
    views: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    paths = seat_paths(root, seat)
    _check_private(HELD.path_for(paths), "held-back file")
    now = time.time() if now is None else now
    data = HELD.load(paths)
    entries = data["overflow"] + data["records"]
    summary = HELD.summary(paths, now)
    result = {
        "seat": seat,
        "count": len(entries),
        "lost": int(summary.get("evicted") or 0),
        "reasons": summary.get("reasons") or {},
        "items": [HELD.item(e) for e in entries[: max(0, limit)]],
    }
    # AFC-971:  wakes the router holds for review, oldest first, with the age of each hold.  They
    # ran and wait at the router;  they are not held-back messages and are not counted in
    # `count`.  A wake ledger that cannot be read leaves the key out and the view stands.
    held = router_held(root, seat, now=now, views=views)
    if held is not None:
        result["router_held"] = held
    return result


def router_held(
    root: str,
    seat: str,
    *,
    now: float | None = None,
    views: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]] | None:
    """The seat's wakes the router holds for review right now (wakes.router_held_wakes), from
    `views` when the caller already read them;  None when the wake ledger cannot be read."""
    if views is None:
        try:
            views = W.Ledger(_private(seat_paths(root, seat).wakes, "wake ledger")).wakes()
        except (UsageError, OSError):
            return None
    return W.router_held_wakes(views, time.time() if now is None else now)


def clear_held(root: str, seat: str, message_id: int) -> int:
    """Clear one held-back entry (either tier) by its message id, as a delivered wake would."""
    paths = seat_paths(root, seat)
    _check_private(HELD.path_for(paths), "held-back file")
    return len(HELD.surface(paths, message_ids=[int(message_id)]))


# --------------------------------------------------------------------------------------------
# Leases, live inboxes, chat nudges
# --------------------------------------------------------------------------------------------


def leases_view(root: str, seat: str, *, now: float | None = None) -> dict[str, Any]:
    paths = seat_paths(root, seat)
    _check_private(paths.leases, "leases directory")
    now = time.time() if now is None else now
    items = []
    for lease_id in L.list_lease_ids(paths):
        lease = L.load_lease(paths, lease_id)
        topics = [
            {"key": key, "expires": entry.get("expires")}
            for key, entry in L.lease_topics(lease, now).items()
        ]
        items.append(
            {
                "lease_id": lease_id,
                "session": lease.get("session_id") or lease.get("session"),
                "pid": _int(lease.get("pid")),
                "topics": topics,
                "pending": len(L.pending_items(paths, lease_id)),
                "watcher_alive": L.watcher_alive(paths, lease_id),
            }
        )
    return {"seat": seat, "items": items}


def _lease(paths: L.SeatPaths, prefix: str) -> str:
    if not _LEASE_RE.fullmatch(prefix or ""):
        raise UsageError("not a lease id")
    found = L.find_lease(paths, prefix)
    if not found:
        raise UsageError("no lease of this seat starts with %r" % prefix)
    _check_private(paths.live_dir(found), "live inbox directory")
    return found


def live_view(root: str, seat: str, lease_prefix: str, *, limit: int = 50) -> dict[str, Any]:
    paths = seat_paths(root, seat)
    lease_id = _lease(paths, lease_prefix)
    pending = L.pending_items(paths, lease_id)
    return {
        "seat": seat,
        "lease_id": lease_id,
        "pending": len(pending),
        "items": [inbox_item(i) for i in pending[: max(0, limit)]],
    }


def drain(root: str, seat: str, lease_prefix: str) -> dict[str, Any]:
    """Take every undelivered item of a live inbox (marked delivered under the daemon's lock, so it
    reaches this caller or the session, never both) and return it."""
    paths = seat_paths(root, seat)
    lease_id = _lease(paths, lease_prefix)
    items = L.release(paths, lease_id, field="drained")
    return {"seat": seat, "lease_id": lease_id, "items": [inbox_item(i) for i in items]}


def nudges_view(root: str, seat: str) -> dict[str, Any]:
    from .chat_nudges import ChatNudges

    paths = seat_paths(root, seat)
    path = os.path.join(paths.seat_dir, "chat-nudges.json")
    _check_private(path, "chat nudges file")
    if not os.path.exists(path):
        return {"seat": seat, "bindings": [], "items": []}
    try:
        data = ChatNudges(root, seat, recover=False).snapshot()
    except ValueError as exc:
        raise UsageError("the chat nudges file cannot be read (%s)" % exc) from None
    binding_rows = list((data.get("bindings") or {}).values())
    items = [
        {
            "id": i.get("id"),
            "status": i.get("status"),
            "message_id": i.get("message_id"),
            "channel": (i.get("binding") or {}).get("channel"),
            "topic": (i.get("binding") or {}).get("topic"),
            "hold_reason": i.get("hold_reason"),
            "updated_at": i.get("updated_at"),
        }
        for i in data.get("items") or []
        if isinstance(i, Mapping)
    ]
    return {
        "seat": seat,
        "bindings": [
            {"channel": b.get("channel"), "topic": b.get("topic"), "platform": b.get("platform")}
            for b in binding_rows
            if isinstance(b, Mapping)
        ],
        "items": items,
    }


# --------------------------------------------------------------------------------------------
# Status
# --------------------------------------------------------------------------------------------


def status_view(root: str, seat: str, *, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    paths = seat_paths(root, seat)
    inbox = inbox_view(root, seat, limit=0)
    owner = owner_queue_view(root, seat, limit=0)
    # The wake ledger is parsed once, for the wakes counts and the held count both.
    views = W.Ledger(_private(paths.wakes, "wake ledger")).wakes()
    wakes = wakes_view(root, seat, since_hours=24, limit=0, now=now, views=views)
    held = held_back_view(root, seat, limit=0, now=now, views=views)
    router = held.get("router_held") or []
    leases = len(L.list_lease_ids(paths)) if os.path.isdir(paths.leases) else 0
    nudges = nudges_view(root, seat)
    return {
        "seat": seat,
        "inbox_pending": inbox["pending"],
        "inbox_cursor": inbox["cursor"],
        "owner_queue_pending": owner["pending"],
        "held_back": held["count"],
        "held_back_lost": held["lost"],
        "wakes_24h": wakes["total"],
        "wakes_by_state": wakes["by_state"],
        # What the wake router did with the wakes that ran in the last 24 hours (AFC-824):  a
        # `done` wake is only stored there, so these say how many it delivered, did not deliver
        # or could not tell, counted by the time each wake ran (an outcome row does not move it),
        # and how many wakes of any age whose `done` row says they went to the router
        # (`receipt_awaited`) still await its receipt (wakes.outcome_counts).
        "wake_outcomes_24h": wakes["outcomes"],
        # AFC-971:  how many wakes the router holds for review now, and the oldest hold's age.
        "router_held": {
            "count": len(router),
            "oldest_seconds": router[0]["held_seconds"] if router else None,
        },
        "leases": leases,
        "nudges_pending": sum(
            1 for i in nudges["items"] if i.get("status") in ("pending", "unknown", "dispatching")
        ),
        "paused": L.paused(root, seat),
        "paused_wakes": L.paused(root, seat, wakes=True),
    }


def view(
    root: str, seat: str, record: str, params: Mapping[str, Any], *, now: float | None = None
) -> dict[str, Any]:
    """One read-only record by name (the read API's and the stdio tools' dispatch)."""
    if record == "status":
        return status_view(root, seat, now=now)
    if record == "inbox":
        return inbox_view(
            root, seat, since_seq=params.get("since_seq"), limit=int(params.get("limit", 20))
        )
    if record == "pending-inbox":
        return pending_inbox_view(
            root,
            seat,
            after_seq=int(params.get("after_seq", 0)),
            limit=int(params.get("limit", 20)),
        )
    if record == "owner-queue":
        return owner_queue_view(
            root, seat, all_notes=bool(params.get("all")), limit=int(params.get("limit", 20))
        )
    if record == "wakes":
        return wakes_view(
            root,
            seat,
            since_hours=params.get("since_hours", 24),
            state=params.get("state"),
            limit=int(params.get("limit", 30)),
            now=now,
        )
    if record == "held-back":
        return held_back_view(root, seat, limit=int(params.get("limit", 50)), now=now)
    raise UsageError("unknown listener record")
