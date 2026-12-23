"""SQLite schema for the Operator session registry (AFC-412 PR1).

One writer:  the registry service.  Sessions and alias history are immutable except for the
documented mutable columns;  every state change lands in one transaction together with its
events row and export-outbox rows, so a crash can never leak or double-issue a label.

Standard library only, Python 3.11+.
"""

from __future__ import annotations

SCHEMA_VERSION = 6

DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    record_id TEXT PRIMARY KEY,
    seat TEXT NOT NULL,
    platform TEXT NOT NULL,
    verified_host TEXT NOT NULL,
    profile_scope TEXT NOT NULL,
    native_session_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    project TEXT NOT NULL DEFAULT '',
    thread_link TEXT NOT NULL DEFAULT '',
    apple_note_link TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'active',
    wake_capability TEXT NOT NULL DEFAULT 'unknown',
    registered_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    closed_at TEXT,
    source TEXT NOT NULL,
    UNIQUE (platform, verified_host, profile_scope, native_session_id)
);

-- One allocation namespace per platform across all hosts (owner 2026-10-20, option B).
-- generation starts at 1;  a recycled letter gets max(prior generations) + 1.
CREATE TABLE IF NOT EXISTS alias_assignments (
    platform TEXT NOT NULL,
    letter TEXT NOT NULL,
    generation INTEGER NOT NULL,
    record_id TEXT NOT NULL REFERENCES sessions(record_id),
    assigned_at TEXT NOT NULL,
    retired_at TEXT,
    PRIMARY KEY (platform, letter, generation)
);
-- Active rows are looked up by pair and generation.  Generation is unique via the table's primary key;
-- concurrent live generations are permitted after main-chat pair saturation.
-- The wake path looks a session's live alias up by record, once per catalog row it
-- shows.  Without this index every one of those lookups scans the whole table.
CREATE INDEX IF NOT EXISTS idx_alias_record
    ON alias_assignments (record_id);
-- The two live-row indexes are created by the versioned migration, not here:  a fresh
-- database and a migrated one must end with the same schema, and the migration is the
-- one place that knows it.  `idx_alias_active` is the live-pair lookup, and it keeps the
-- name the old UNIQUE index had, so a binary from before the migration opens a migrated
-- registry without creating a unique index over two live generations of one pair.
-- `idx_alias_active_live` is the live-pair-and-generation lookup the wake path uses.

CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    recorded_at TEXT NOT NULL,
    session_record_id TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    event TEXT NOT NULL,
    actor TEXT NOT NULL,
    outcome TEXT NOT NULL,
    source TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS export_outbox (
    outbox_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('session_upsert', 'event_append')),
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    exported_at TEXT
);

-- The export fence (OPS-1037):  one row per export attempt, recorded by the store side
-- at the exporter's request.  An outbox row counts as exported only when an attempt row
-- with outcome 'exported' or 'already_present' exists for the same
-- (outbox_id, destination, tab, kind);  'failed' and 'ambiguous' attempts keep the row
-- pending and say why.  The fence lives here, not in any runner, so every exporter
-- (standing drain, manual backfill, a future in-app loop) answers to the same record.
CREATE TABLE IF NOT EXISTS export_attempts (
    attempt_id TEXT PRIMARY KEY,
    outbox_id TEXT NOT NULL REFERENCES export_outbox(outbox_id),
    destination TEXT NOT NULL,
    tab TEXT NOT NULL,
    kind TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('exported', 'already_present', 'failed', 'ambiguous')),
    detail TEXT NOT NULL DEFAULT '',
    attempted_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_export_attempts_outbox
    ON export_attempts (outbox_id, destination, tab, kind);

-- Version 3 (AFC-694):  the Linear issues a session works on, for the wake router.  A side
-- table, so a registry from before it keeps every row as it is and gains the table the next
-- time a writer opens it;  a session with no row here has no issues.  `issues` is a JSON
-- list of at most 8 {"id", "seen_at"} entries, newest first (operator_registry.normalize_issues).
CREATE TABLE IF NOT EXISTS session_issues (
    record_id TEXT PRIMARY KEY REFERENCES sessions(record_id),
    issues TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);
-- Version 4: explicitly self-registered PR bindings. No historical backfill.
CREATE TABLE IF NOT EXISTS session_pr_bindings (
    record_id TEXT NOT NULL REFERENCES sessions(record_id),
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    bound_at TEXT NOT NULL,
    PRIMARY KEY(record_id, repo, number)
);

-- How a PR binding was made, when it was not a claim (AFC-1078):  `title-letter`,
-- `title-ticket` or `title-words`.  A binding with no row here came from a claim or from the
-- seat itself, which outranks every title match.  Its own table, so an older binary still opens
-- the registry and a registry from before it gains the table when a writer opens it.
CREATE TABLE IF NOT EXISTS session_pr_binding_sources (
    record_id TEXT NOT NULL REFERENCES sessions(record_id),
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    bound_by TEXT NOT NULL,
    PRIMARY KEY(record_id, repo, number)
);

-- Explicitly self-registered GitHub ISSUE associations (existing issues only).  A separate
-- table from session_pr_bindings:  an issue number is never a PR binding.  No historical
-- backfill, no creation receipt.  A registry from before it gains the table the next time a
-- writer opens it;  a reader without it sees no issue association.
CREATE TABLE IF NOT EXISTS session_issue_bindings (
    record_id TEXT NOT NULL REFERENCES sessions(record_id),
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    bound_at TEXT NOT NULL,
    PRIMARY KEY(record_id, repo, number)
);

-- Version 5 (AFC-878): the host's own view of the chats it still holds open.
-- One row per (platform, verified_host): the last report the host made, and
-- `live`, a JSON object of native session id to the host's own last-activity
-- time for that chat. The sweep asks this before it recycles a pair: a chat
-- the host says it still holds open keeps its letter, and a host that has
-- gone silent is not evidence that its chats ended.
CREATE TABLE IF NOT EXISTS host_liveness (
    platform TEXT NOT NULL,
    verified_host TEXT NOT NULL,
    reported_at TEXT NOT NULL,
    live TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (platform, verified_host)
);
"""
