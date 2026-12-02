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
