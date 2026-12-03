"""Write-time upsert of fleet Coding-folder notes into the Fleet RAG corpus (AFC-685).

After a successful create or update through the shared notes writer, the Mac runs this module
(``python3 -m fleet_rag.note_upsert``) with one JSON object on stdin.  It reuses the ingest
chunk/scrub/embed/upsert path; credentials come only from ``FLEET_RECALL_INFISICAL_TOKEN`` or an
explicit environment (see ``fleet_rag.core.load_config``).  Failures are logged and never affect
the note write.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from . import core, ingest, sources
from .core import FleetRagError, content_hash, eprint, now_ms
from .ingest import STATE_PATH, IngestLock, IngestLocked, load_state, process_group
from .notes_export import NotesUnavailable, html_to_text, strip_title_line

MIN_BODY = 20  # matches iter_apple_notes
DEFAULT_LOCK_TIMEOUT_S = 120.0  # wait for nightly ingest.lock before deferring (AFC-685)


def note_doc_id(raw_note_id: str) -> str:
    """Canonical doc_id for an Apple Note id, matching nightly ``iter_apple_notes``."""
    nid = (raw_note_id or "").strip().replace("x-coredata://", "")
    if not nid:
        raise FleetRagError("missing note_id")
    return "note/" + nid


def body_text(request: Mapping[str, Any]) -> str:
    """Plain text for RAG from the request body the writer sent to Apple Notes."""
    title = str(request.get("title") or "").strip()
    raw = str(request.get("markdown") or "")
    is_html = bool((request.get("flags") or {}).get("html"))
    if is_html:
        text = strip_title_line(html_to_text(raw), title)
    else:
        text = raw.strip()
        if title and text.startswith(title):
            text = text[len(title) :].lstrip()
    return text


def build_doc(request: Mapping[str, Any], note_id: str) -> sources.Doc | None:
    """A ``sources.Doc`` for the written note, or None when the body is too small to index."""
    text = body_text(request)
    if len(text.strip()) < MIN_BODY:
        return None
    title = str(request.get("title") or "").strip() or "Untitled note"
    app, seat = sources.parse_note_title(title)
    identity = str(request.get("identity") or request.get("requester") or "").strip()
    if identity:
        found = sources.seat_tag(identity)
        if found and found != "FLEET":
            seat = found
    stamp = now_ms()
    return sources.Doc(
        doc_id=note_doc_id(note_id),
        title=title,
        text_markdown=text,
        source="apple-note",
        app=app,
        category="note",
        seat=seat,
        url="",
        path="",
        created_at_ms=stamp,
        updated_at_ms=stamp,
    )


def upsert_written_note(
    request: Mapping[str, Any],
    note_id: str,
    *,
    lock_timeout_s: float = DEFAULT_LOCK_TIMEOUT_S,
    log=eprint,
) -> dict[str, Any]:
    """Upsert one note into Qdrant and the ingest state file.  Never raises to callers."""
    action = request.get("action")
    if action not in ("create", "update"):
        return {"skipped": True, "reason": "not a body write"}
    doc = build_doc(request, note_id)
    if doc is None:
        return {"skipped": True, "reason": "body too short"}
    doc_hash = content_hash(doc.text_markdown)
    state_path = STATE_PATH
    try:
        cfg = core.load_config(need_write=True)
        qd = core.Qdrant(cfg)
    except FleetRagError as exc:
        log(f"[apple-note] rag upsert skipped: {exc}")
        return {"ok": False, "error": str(exc)}
    try:
        with IngestLock(state_path.parent / "ingest.lock", timeout_s=lock_timeout_s):
            state = load_state(state_path)
            prev = state.get(doc.doc_id)
            if isinstance(prev, dict) and prev.get("doc_hash") == doc_hash:
                return {"ok": True, "skipped": True, "reason": "unchanged"}
            run_id = f"note-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"
            writer = ingest.Writer(cfg, qd, dry_run=False, log=log, upsert_batch=core.EMBED_BATCH)
            stats = {
                "docs_seen": 0,
                "docs_changed": 0,
                "docs_pruned": 0,
                "chunks_new": 0,
                "chunks_deleted": 0,
                "chunks_repointed": 0,
                "chunks_dropped_by_gitleaks": 0,
                "chunks_scrubbed": 0,
            }
            process_group(
                [(doc, doc_hash)],
                state,
                writer,
                run_id,
                stats,
                state_path,
                live_owners={doc.doc_id},
            )
            return {"ok": True, "doc_id": doc.doc_id, "stats": stats}
    except IngestLocked:
        msg = "another ingest holds the lock; the note is in Apple Notes but not in the RAG yet"
        log(f"[apple-note] rag upsert deferred: {msg}")
        return {"ok": False, "deferred": True, "error": msg}
    except FleetRagError as exc:
        log(f"[apple-note] rag upsert failed: {exc}")
        return {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 — must never escape to the notes writer
        log(f"[apple-note] rag upsert failed: {type(exc).__name__}")
        return {"ok": False, "error": type(exc).__name__}


def _read_stdin() -> dict[str, Any]:
    raw = sys.stdin.buffer.read()
    if not raw:
        raise FleetRagError("empty stdin")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise FleetRagError("stdin JSON must be an object")
    return data


def receiver_verified(doc, qd, chunk_ids):
    """Independently check the receiver's canonical ID and every expected chunk body."""
    rows, _count = ingest.doc_rows(doc, "note-receiver-proof")
    expected = {content_hash(ingest._chunk_body(row["payload"]["text"])) for row in rows}
    if not expected or not chunk_ids:
        return False
    ids = sorted(set(chunk_ids))
    if callable(getattr(type(qd), "retrieve_many", None)):
        # One request per 256 points:  point by point, a large note's proof outlived the
        # Notes runner's 30 s child timeout and never acknowledged (AFC-939).
        fetched = qd.retrieve_many(ids)
        points = {point_id: fetched.get(point_id) for point_id in ids}
    else:
        points = {point_id: qd.retrieve(point_id, with_payload=True) for point_id in ids}
    actual = set()
    for point_id in ids:
        point = points[point_id]
        payload = point.get("payload") if isinstance(point, dict) else None
        if (
            not isinstance(point, dict)
            or point.get("id") != point_id
            or not isinstance(payload, dict)
            or payload.get("doc_id") != doc.doc_id
            or payload.get("source") != "apple-note"
            or payload.get("title") != doc.title
            or payload.get("app") != doc.app
            or payload.get("seat") != doc.seat
            or not isinstance(payload.get("text"), str)
        ):
            return False
        actual.add(content_hash(ingest._chunk_body(payload["text"])))
    return actual == expected


def deliver_queued_note(record, root=None, lock_timeout_s=0, read_current=None, deadline=None):
    """Deliver provider-current Coding content; prove provider stability before ack.

    Each embedded batch is upserted at once, so an attempt that stops or is killed keeps
    what it paid for.  With ``deadline`` (``time.monotonic()``), the writer stops at a batch
    boundary and, when it embedded something, raises ``DeliveryInProgress`` so the outbox
    retries on the next pass instead of backing off (AFC-939).
    """
    from . import note_outbox
    from .notes_export import read_current_coding_note

    root = note_outbox.default_root() if root is None else root
    reader = read_current_coding_note if read_current is None else read_current

    def validated_snapshot(doc_id):
        try:
            snapshot = reader(doc_id)
        except NotesUnavailable as error:
            reason = str(error)
            if reason == "coding-note-too-large":
                raise note_outbox.DeliveryError("permanent", "note-too-large") from None
            if reason == "coding-note-read-invalid":
                raise note_outbox.DeliveryError("permanent", "provider-contract-invalid") from None
            if reason != "coding-note-not-in-coding":
                raise
            # The outbox counts these reads in a row and retires the record after
            # note_outbox.GONE_AFTER_READS of them (AFC-940).
            raise note_outbox.DeliveryError("retryable", "note-not-in-coding") from None
        if (
            not isinstance(snapshot, dict)
            or not all(
                isinstance(snapshot.get(field), str) for field in ("id", "name", "text", "revision")
            )
            or not snapshot["revision"]
        ):
            raise note_outbox.DeliveryError("permanent", "provider-contract-invalid")
        try:
            identity = note_doc_id(snapshot["id"])
        except (ValueError, TypeError, FleetRagError):
            raise note_outbox.DeliveryError("permanent", "provider-contract-invalid") from None
        if identity != doc_id:
            raise note_outbox.DeliveryError("permanent", "provider-contract-invalid")
        return snapshot

    def unchanged_since(doc_id, revision):
        # The re-read after a write only proves the note held still.  A note that became
        # too large or unreadable meanwhile is a retryable failure under the same code:  the
        # record keeps its cause, and the next attempt's first read decides whether to park
        # it, so a written note is never parked unacknowledged.
        try:
            return validated_snapshot(doc_id)["revision"] == revision
        except note_outbox.DeliveryError as error:
            if error.category == "permanent":
                raise note_outbox.DeliveryError("retryable", error.code) from None
            raise

    try:
        if record.get("schema") != 2 or record.get("cancelled"):
            return False
        snapshot = validated_snapshot(record["doc_id"])
        text = snapshot["text"].strip()
        text_kind = "body" if text else "title-only"
        text = text or snapshot["name"].strip()
        if not text:
            raise note_outbox.DeliveryError("permanent", "note-empty")
        app, seat = sources.parse_note_title(snapshot["name"])
        doc = sources.Doc(
            note_doc_id(snapshot["id"]),
            snapshot["name"],
            text,
            "apple-note",
            app,
            "note",
            seat,
            url="notes://" + snapshot["id"],
            updated_at_ms=sources.parse_ts_ms(snapshot.get("modified")) or now_ms(),
            extra={"text_kind": text_kind},
        )
        if doc.doc_id != record["doc_id"]:
            raise note_outbox.DeliveryError("permanent", "provider-contract-invalid")
        doc = sources.Doc(**note_outbox.prepare_document(doc))
        doc.extra["text_kind"] = text_kind
        key = note_outbox._key(doc.doc_id)
        cfg = core.load_config(need_write=True)
        qd = core.Qdrant(cfg)
        with IngestLock(STATE_PATH.parent / "ingest.lock", timeout_s=lock_timeout_s):
            if not note_outbox.current(root, key, record["version"]):
                return False
            state = load_state(STATE_PATH)
            previous = state.get(doc.doc_id, {})
            digest = content_hash(doc.text_markdown)
            if previous.get("doc_hash") == digest and receiver_verified(
                doc, qd, previous.get("chunk_ids", [])
            ):
                return unchanged_since(doc.doc_id, snapshot["revision"])
            writer = ingest.Writer(
                cfg,
                qd,
                dry_run=False,
                log=lambda *_args: None,
                upsert_batch=core.EMBED_BATCH,
                deadline=deadline,
            )
            stats = ingest._empty_stats()
            process_group(
                [(doc, digest)],
                state,
                writer,
                "note-outbox-" + uuid.uuid4().hex,
                stats,
                STATE_PATH,
                live_owners={doc.doc_id},
            )
            return receiver_verified(
                doc, qd, state.get(doc.doc_id, {}).get("chunk_ids", [])
            ) and unchanged_since(doc.doc_id, snapshot["revision"])
    except ingest.BudgetExhausted as stopped:
        if stopped.progress:
            raise note_outbox.DeliveryInProgress() from None
        raise note_outbox.DeliveryError("retryable", "delivery-budget-exhausted") from None
    except Exception as error:
        raise note_outbox.delivery_failure(error) from None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--drain-outbox", action="store_true")
    ap.add_argument("--outbox-key")
    ap.add_argument("--reconcile-coding", action="store_true")
    ap.add_argument(
        "--budget-s",
        type=float,
        help="with --drain-outbox: stop embedding at a batch boundary this many seconds after "
        "start, keeping what was written, so a parent timeout never discards paid work",
    )
    ap.add_argument(
        "--lock-timeout",
        type=float,
        default=DEFAULT_LOCK_TIMEOUT_S,
        help="seconds to wait for ingest.lock before deferring (default "
        f"{DEFAULT_LOCK_TIMEOUT_S:g}; 0 fails fast when the lock is held)",
    )
    args = ap.parse_args(argv)
    deadline = None
    if args.budget_s is not None:
        if not args.drain_outbox or not args.budget_s > 0:
            ap.error("--budget-s needs --drain-outbox and a positive number of seconds")
        deadline = time.monotonic() + args.budget_s
    if args.drain_outbox:
        from . import note_outbox

        try:
            reconciliation = None
            if args.reconcile_coding:
                try:
                    reconciliation = note_outbox.reconcile_coding()
                except Exception:
                    reconciliation = {"failed": True, "reason": "coding-metadata-unavailable"}
            result = note_outbox.drain(
                lambda record: deliver_queued_note(record, lock_timeout_s=0, deadline=deadline),
                limit=1,
                only_key=args.outbox_key,
            )
            if reconciliation is not None:
                result["coding_metadata"] = reconciliation
            print(json.dumps(result, sort_keys=True))
            return 0
        except Exception:
            print(json.dumps({"failed": True, "reason": "outbox-unavailable"}))
            return 1
    if args.outbox_key:
        ap.error("--outbox-key requires --drain-outbox")
    if args.reconcile_coding:
        ap.error("--reconcile-coding requires --drain-outbox")
    try:
        payload = _read_stdin()
    except (FleetRagError, ValueError, UnicodeDecodeError) as exc:
        eprint(f"[apple-note] rag upsert refused: {exc}")
        return 1
    request = payload.get("request")
    note_id = payload.get("note_id")
    if not isinstance(request, dict) or not isinstance(note_id, str) or not note_id.strip():
        eprint("[apple-note] rag upsert refused: need request object and note_id")
        return 1
    result = upsert_written_note(request, note_id, lock_timeout_s=args.lock_timeout)
    if result.get("skipped"):
        return 0
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
