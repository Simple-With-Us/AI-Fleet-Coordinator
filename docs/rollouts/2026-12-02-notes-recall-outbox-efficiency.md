# Notes Recall Outbox Stops Re-Embedding Work It Throws Away (AFC-939)

December 2, 2026.  CLAUDE (WX, server).

## What Was Wrong

The server's `tei-bge-m3` embedder ran near its 6-core cap all day, and recall searches queued 1 to 2.5 seconds behind it.  The load came from the Mac's Notes runner, which runs one outbox retry after every pass (`python -m fleet_rag.note_upsert --drain-outbox --reconcile-coding`, killed after 30 seconds).

That child spent about 6 seconds listing the 644 Coding notes, about 4 seconds reading the first due record, and then embedded.  The first due record was a 130 KB living note with 108 chunks.  `Writer.write` embedded 64 chunks (8 TEI requests of 3 to 7 seconds each) before its first upsert, so the parent killed the child before anything was saved.  A killed child never reached the outbox's attempt and backoff update either, so the same record was due again on the next pass:  the same chunks were embedded on every pass, forever, and every record sorted after it waited.

Measured before the fix:

- Embedder, 05:00 to 07:00 UTC:  about 95 batch requests and 400 inference seconds per hour.
- 07:34 to 07:46 UTC, against the Mac's ingest state sampled every 20 seconds:  10 batch requests (up to 80 chunks) sent, 7 chunks saved.
- The stuck note:  108 current chunks, 0 of them in Qdrant.
- Runner status:  `rag_delivery: {failed: 1, exit_status: 124, reason: timeout}`.

## What Changed

- `ingest.Writer` takes `upsert_batch` and `deadline`.  Both note paths (`upsert_written_note` and `deliver_queued_note`) upsert every embed batch of 8, so work that is stopped or killed is kept, and the next attempt's existence check embeds only the rest.  The nightly ingest keeps its batch of 64.
- The outbox counts an attempt and sets its backoff before it delivers (`note_outbox._lease`), so a killed delivery backs off instead of being redone on the next pass, and the records after it are no longer blocked.
- `note_upsert --drain-outbox --budget-s N` stops starting embed batches N seconds after the child starts.  A delivery that wrote something and stopped raises `DeliveryInProgress`:  the record is due again on the next pass without counting a failed attempt.  One that stopped before writing anything is an ordinary retryable failure (`delivery-budget-exhausted`).  The runner passes 18 seconds, inside its 30-second timeout.
- The runner rescans Coding metadata at most once a minute (`RECONCILE_INTERVAL_S`).  The drain still runs every pass, and the push right after a note write is unchanged.

Chunk ids and the title in each chunk's heading line are unchanged, because the nightly ingest shares them and changing them would re-embed every note.

## Mirror LaunchAgent

`com.jay.fleet-rag-mirror` failed to spawn on Dec 1 at 1:30 AM with `OS_REASON_CODESIGNING`, the night after Homebrew upgraded Python to 3.15.2.  Homebrew's Python is signed ad hoc, and launchd keeps a code requirement (`managed LWCR`, a cdhash) for such a program.  The Dec 1 system log had already rotated, so the exact rejection could not be read, and the Dec 2 run succeeded with no change.  Every Mac agent whose program is an Apple binary (`/bin/sh`, `/bin/bash`, `/usr/bin/python3`) carries no such requirement, so the template now starts `/bin/sh`, which execs the interpreter with the same arguments.  `docs/RAG-NIGHTLY-INGEST.md` says how to reinstall a loaded agent without turning the push off.

## Records That Never Cleared (AFC-940)

After the fix above, ten records were still in the outbox at 13 to 322 attempts, all `delivery-outcome-unknown`.  A read-only probe on the Mac found three causes.  Each was retried hourly forever, because the delivery could not tell it apart from an unknown failure:

- Seven notes the Coding folder no longer held:  four in Recently Deleted, two queued under temporary `t…` ids that Notes never resolved, and the `note/abc` test record.  The Coding read reported these with the same code as a failed read.  They were cancelled by hand with `note_outbox.cancel`, after copying the records to `~/.local/state/fleet-rag-note-outbox-backup-afc940`.
- One note the secret gate refuses.  `prepare_document` raised a plain `OutboxError` for a gitleaks refusal, so it was retried rather than marked permanent.
- Two notes with neither a modification nor a creation date.  The current-note read coerced the missing date to text and failed, so neither had ever reached recall.

Stuck records also slowed real ones:  the drain takes one due record per pass in key order, and a new note waited about 4 minutes behind them on December 2.

What changed:

- The current-note read falls back to the creation date, and accepts a note with neither.  Its revision still covers the title and body, which is what proves the read stable.
- The read says `coding-note-not-in-coding` when the Coding folder holds no note with the id.  The delivery treats that as retryable.  The outbox counts such reads in a row (`gone_reads`, reset by any other outcome), and after 5 of them, at least 7.5 minutes of backoff apart, it retires the record with a `source-gone` receipt (`note_outbox.GONE_AFTER_READS`).  Retiring also drops the note's Coding fingerprint, so a note that comes back unchanged is queued again by the next reconcile, as is one that is written or changed.
- A gitleaks or scanner refusal is a permanent `note-secret-gate-refused`, which the drain skips until the note changes.  A missing `gitleaks` is a retryable `note-secret-gate-unavailable`, so a PATH problem never parks a note for good.
- The runner's summary counts `source_gone`.

Stored chunks of a deleted note stay in recall, because a missing note never authorizes pruning.

## Records That Could Still Retry Forever (AFC-942)

A delivery that nothing but an edit to the note could fix was still retried every hour, under a code that hid why:

- A note over the size limit.  The Coding read's own size refusal was reported as a failed read, and `prepare_document`'s size check as an unknown failure.  Both are now a permanent `note-too-large`.
- A read whose answer does not parse, and a document whose source is wrong.  Both are a permanent `provider-contract-invalid`.
- A note with no title and no body text recall can read, which includes a note whose body is only an attachment.  The delivery returned False with no cause, so the record backed off and came back forever.  It is now a permanent `note-empty`, since recall has nothing to index until the note changes.

Only the read before a write parks a record.  The re-read after a write proves only that the note held still, so a note that became too large or unreadable in between is a retryable failure under the same code:  the record shows the cause, and the next attempt's first read decides whether to park it.

A permanent record waits until the note changes:  the drain skips it, and the next reconcile queues the note again when its Coding metadata changes.  A delivery that returns False for any other reason (a newer write superseded it, the note changed during the read, or the receiver proof did not hold yet) stays pending as before.  It now also drops the failure code an earlier attempt left on the record, so status shows the current cause rather than an old one.

AFC-940 put one of its ten records down to two notes with the same title and an empty body:  recall point ids are a hash of the chunk text, so both notes write one point, and the second note's proof was thought to fail because the first owned the point.  That was wrong.  A delivery re-points a shared point to its own note before the proof, so both notes deliver, and a test now holds that.  Re-queued on December 2 at about 9:58 PM, the record delivered and verified in one run.  Its `delivery-outcome-unknown` was most likely left from the undated-read failures before the AFC-940 deploy, since the drain kept an old code on a later attempt that returned nothing, which this change stops.  The shared point names whichever of the two notes was delivered last;  both notes' state rows list it, so neither delivery removes it.

Two limits remain.  If one of the two notes is later edited, the shared point is kept for the other, but its payload can still name the edited note until the other is delivered again, so recall can link that text to the wrong one of the two notes.  Nothing is deleted.  And a reconcile running in another process can record an edit's fingerprint in the milliseconds between a drain reading a record and parking it, which leaves the record parked until the next edit.  The secret-gate refusal has always had that window too.
