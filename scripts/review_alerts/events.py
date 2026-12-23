"""The alert event store:  append-only JSONL, fsynced, torn-tail repaired.

One row per event.  Rows are never rewritten:  a later row with the same
(repo, number, kind, event_id) key upgrades the delivery status (submitted ->
delivered/held), first row wins for the event itself.  A re-alert after a
certain-undelivered wake appends the SAME key with a higher epoch (and a new
wake id);  the fold keeps the highest epoch.  The whole index is a fold of
the file, so a rebuild from the file is exact.

Statuses:  submitted (wake accepted by the router, receipt pending),
delivered (router receipt says the wake reached the chat's input - TRANSPORT
acknowledgement only, never proof the chat read or acted), unknown (the
router's own record cannot prove delivery either way), held (no delivery and
none coming;  the reason names why).
"""

from __future__ import annotations

import json
import os
import threading
import time

EVENT_FIELDS = (
    "ts",
    "repo",
    "number",
    "kind",
    "event_id",
    "source_time",
    "observed_time",
    "observation",
    "epoch",
    "actor",
    "head",
    "current_head",
    "head_matches",
    "summary",
    "status",
    "wake_id",
    "reason",
    "message_id",
    "link",
    # The observed canonical revision digest on pr_comment_added rows (and
    # mirrored on pr_comment_edited rows):  the shared reconciliation state
    # that makes one observed revision alert exactly once.  None on every
    # other kind.
    "revision",
    # The observed revision's own updated_at instant, persisted independently
    # of the event's source_time (which is created_at on an add):  an add of
    # an already-edited comment must not let a stale intermediate snapshot
    # (created < stale < observed) pass as a newer revision after a restart.
    "observed_updated",
    # The recovery-attempt marker:  set when the bounded recovery pass
    # persists a selected next attempt, NEVER cleared by any status
    # transition.  Reconciliation reads it to keep that attempt bounded to
    # its selection.  None on every ordinary row.
    "recovery",
    # Frozen at dispatch by the bounded recovery pass:  the exact target a
    # next-attempt wake was sent to.  Immutable provenance that
    # reconciliation consumes (frozen seat for the receipt lookup, frozen
    # target for audit):  current owner claims may rotate after the
    # attempt;  these never do.  None on every ordinary row.
    "target_seat",
    "target_session",
    "target_letter",
    "target_generation",
    # How the chat above was found when the pull request's title named it
    # (`title-letter`, `title-ticket` or `title-words`, AFC-1078).  None when a
    # claim did.
    "bound_by",
    # A findings batch's exact constituent membership (id, creation time,
    # head per comment), or None when the batch exports none:  old rows and
    # every non-findings row carry None and deliver ordinarily.
    "members",
    # "direct" on a row whose wake went to the owning chat with no Zulip post
    # (AFC-976, RA_ZULIP_FALLBACK off):  its message_id 0 is deliberate, not a
    # legacy wake without a message.  None on every other row.
    "delivery",
)

#: Upper bound on a findings batch's persisted constituent membership
#: (`members`):  a larger batch exports no membership at all and is delivered
#: ordinarily, never native-qualified from a lossy aggregate.
FINDINGS_MEMBER_LIMIT = 100

#: The event kinds.  The first three are review activity;  `ci_failed` and `merge_blocked`
#: are states of the PR itself, which block it as surely as a finding does.
KINDS = (
    "review_submitted",
    "review_completed",
    "findings_added",
    "ci_failed",
    "merge_blocked",
    "merge_conflict",
    "check_failure",
    "changes_requested",
    # Event-driven coverage:  a PR conversation comment, keyed by the exact
    # comment id.  Appended only:  every existing kind, key and replayed row
    # is byte-identical.
    "pr_comment_added",
    "pr_comment_edited",
)
#: `posted` (AFC-971):  the event's only effect was a Side-Chats post, with no router wake, so it
#: is final but is not a delivery.  Rows written before it say `delivered` for the same thing.
TERMINAL = ("delivered", "unknown", "held", "posted")
#: submitted = wake accepted, receipt pending;  submit-pending = the submit's
#: outcome is not settled (transport failure or a possibly-lost answer) and is
#: retried or reconciled by receipt, never re-detected.
MESSAGE_PENDING = ("message-pending", "message-posting", "message-posted")
NONTERMINAL = ("submitted", "submit-pending") + MESSAGE_PENDING


def _utcnow() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def key_of(row) -> tuple:
    return (row["repo"], int(row["number"]), row["kind"], str(row["event_id"]))


class EventStore:
    def __init__(self, path: str):
        self._path = path
        self._lock = threading.Lock()
        self._by_key: dict[tuple, dict] = {}
        self._seeds: dict[tuple, dict] = {}
        self._repair_torn_tail()
        if os.path.exists(self._path):
            with open(self._path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict) or "kind" not in row:
                        continue
                    self._fold(row)

    def _fold(self, row: dict) -> None:
        if row.get("kind") == "seed":
            self._seeds[(row["repo"], int(row["number"]))] = row
            return
        key = key_of(row)
        epoch = int(row.get("epoch") or 0)
        existing = self._by_key.get(key)
        if existing is None:
            self._by_key[key] = row
            return
        existing_epoch = int(existing.get("epoch") or 0)
        if epoch > existing_epoch:
            # A re-alert epoch replaces the dead attempt's row.
            self._by_key[key] = row
            return
        if epoch < existing_epoch:
            return
        if existing.get("status") not in TERMINAL and row.get("status") in TERMINAL + NONTERMINAL:
            self._by_key[key] = row

    def _repair_torn_tail(self) -> None:
        """A crash may leave a partial final line;  cut it before the next
        append.  A final line that is a COMPLETE row missing only its newline
        is kept and terminated instead:  truncating it would silently lose an
        event that was safely written."""
        if not os.path.exists(self._path):
            return
        with open(self._path, "rb") as fh:
            data = fh.read()
        if not data or data.endswith(b"\n"):
            return
        cut = data.rfind(b"\n")
        tail = data[cut + 1 :] if cut >= 0 else data
        try:
            parsed = json.loads(tail.decode("utf-8"))
        except (UnicodeError, ValueError):
            parsed = None
        with open(self._path, "r+b") as fh:
            if isinstance(parsed, dict) and "kind" in parsed:
                fh.seek(0, os.SEEK_END)
                fh.write(b"\n")
                fh.flush()
                os.fsync(fh.fileno())
            else:
                fh.truncate(0 if cut < 0 else cut + 1)

    def append(self, row: dict) -> dict:
        row = {field: row.get(field) for field in EVENT_FIELDS}
        row["ts"] = row["ts"] or _utcnow()
        row["epoch"] = int(row.get("epoch") or 0)
        line = json.dumps(row, sort_keys=True) + "\n"
        with self._lock:
            self._repair_torn_tail()
            with open(self._path, "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
            self._fold(row)
            folded = (
                self._seeds.get((row["repo"], int(row["number"])))
                if row.get("kind") == "seed"
                else self._by_key.get(key_of(row))
            )
        return dict(folded if folded is not None else row)

    def get(self, repo: str, number: int, kind: str, event_id: str) -> dict | None:
        with self._lock:
            row = self._by_key.get((repo, int(number), kind, str(event_id)))
            return dict(row) if row is not None else None

    def pending(self) -> list[dict]:
        """Unsettled events:  submitted (receipt pending) and submit-pending
        (submit outcome unsettled;  reconcile or resubmit)."""
        with self._lock:
            return [dict(r) for r in self._by_key.values() if r.get("status") in NONTERMINAL]

    def held(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._by_key.values() if r.get("status") == "held"]

    def seed(
        self,
        repo: str,
        number: int,
        review_id: int,
        comment_id: int,
        check_id: int = 0,
        issue_comment_id: int = 0,
    ) -> None:
        """First-sight baseline:  existing activity is NOT alerted on;  only
        what lands after the seed.  Recorded like any other row.  The fourth
        component is the conversation-comment high water;  rows written before
        that component existed carry three and read back as zero."""
        with self._lock:
            if (repo, int(number)) in self._seeds:
                return
        self.append(
            {
                "repo": repo,
                "number": number,
                "kind": "seed",
                "event_id": "%d:%d:%d:%d" % (review_id, comment_id, check_id, issue_comment_id),
                "status": "seed",
                "summary": "baseline; nothing before this is alerted",
            }
        )

    def has_seed(self, repo: str, number: int) -> bool:
        with self._lock:
            return (repo, int(number)) in self._seeds

    def seed_row(self, repo: str, number: int) -> dict | None:
        """The current seed row, or None:  the migration check reads its
        component count."""
        with self._lock:
            row = self._seeds.get((repo, int(number)))
            return dict(row) if row is not None else None

    def migration_intent(self, repo: str, number: int) -> dict | None:
        """The persisted legacy-migration intent row for one PR, or None.

        The intent records the FIXED adoption boundary (its event_id is the
        intended four-part completion seed value) and the exact intended
        baseline revisions (members), durable BEFORE any baseline write:  a
        crash after the intent resumes the SAME boundary, so activity
        landing after the intent was recorded is never silently absorbed
        into the baseline."""
        with self._lock:
            for (r, n, kind, _eid), row in self._by_key.items():
                if r == repo and n == int(number) and kind == "migration-intent":
                    return dict(row)
            return None

    def comment_rows(self, repo: str, number: int) -> list:
        """The recorded pr_comment_added/pr_comment_edited rows for one PR
        (baseline rows included):  the observed-revision state the shared
        reconciliation reads."""
        with self._lock:
            return [
                dict(row)
                for (r, n, kind, _eid), row in self._by_key.items()
                if r == repo
                and n == int(number)
                and kind in ("pr_comment_added", "pr_comment_edited")
            ]

    def cursor(self, repo: str, number: int) -> dict:
        """The high-water marks and alerted completion heads derived from the
        seed and stored events (ids only grow;  heads only accumulate).

        `ci_ids` are the failed check runs a CI event already named, one by
        one:  a slow run may fail after a fast one and carry the lower id, so
        a high-water mark would lose it.  `ci_floor` is the seed's own check
        watermark, the runs that completed before the PR was registered."""
        reviews = 0
        comments = 0
        checks = 0
        issue_comments = 0
        ci_floor = 0
        ci_ids: set = set()
        legacy_conflict_pairs: set = set()
        legacy_conflict_heads: set = set()
        legacy_blocker_components: dict[str, set] = {}
        legacy_review_ids: set = set()
        completed_heads: set = set()
        with self._lock:
            seed = self._seeds.get((repo, int(number)))
            if seed is not None:
                parts = str(seed["event_id"]).split(":")
                if len(parts) >= 1 and parts[0].isdigit():
                    reviews = int(parts[0])
                if len(parts) >= 2 and parts[1].isdigit():
                    comments = int(parts[1])
                if len(parts) >= 3 and parts[2].isdigit():
                    checks = int(parts[2])
                    ci_floor = checks
                if len(parts) >= 4 and parts[3].isdigit():
                    issue_comments = int(parts[3])
            # The conversation-comment high-water is the SEED's fourth
            # component ALONE:  a fixed baseline boundary.  Observed
            # comment events (poll or hint) never advance it, so a sparse
            # hint for a high id can never hide an unseen lower id from
            # the full ascending scan.
            for (r, n, kind, event_id), row in self._by_key.items():
                if r != repo or n != int(number):
                    continue
                if kind == "review_submitted" and str(event_id).isdigit():
                    reviews = max(reviews, int(event_id))
                elif kind == "review_completed" and str(event_id).isdigit():
                    checks = max(checks, int(event_id))
                elif kind == "findings_added" and str(event_id).startswith("c"):
                    tail = str(event_id)[1:]
                    if tail.isdigit():
                        comments = max(comments, int(tail))
                elif kind == "check_failure" and str(event_id).isdigit():
                    ci_ids.add(int(event_id))
                elif kind == "changes_requested" and str(event_id).isdigit():
                    legacy_review_ids.add(int(event_id))
                elif kind == "merge_conflict":
                    legacy_conflict_pairs.add(str(event_id))
                elif kind == "merge_blocked" and str(event_id).startswith("mb"):
                    parts = str(event_id)[2:].split(":")
                    if len(parts) == 2 and "conflicts" in parts[1].split("+"):
                        # This historical format did not record a base. Do not
                        # invent one or resend an unknown outcome on adoption.
                        legacy_conflict_heads.add(parts[0])
                        legacy_blocker_components.setdefault(parts[0], set()).update(
                            parts[1].split("+")
                        )
                elif kind == "ci_failed" and str(event_id).startswith("ci"):
                    ci_ids.update(
                        int(token) for token in str(event_id)[2:].split("+") if token.isdigit()
                    )
                if kind in ("review_submitted", "review_completed"):
                    head = str(row.get("head") or "")
                    if head:
                        completed_heads.add(head)
        return {
            "review_id": reviews,
            "comment_id": comments,
            "check_id": checks,
            "issue_comment_id": issue_comments,
            "ci_ids": sorted(ci_ids),
            "legacy_conflict_pairs": sorted(legacy_conflict_pairs),
            "legacy_conflict_heads": sorted(legacy_conflict_heads),
            "legacy_blocker_components": {
                head: sorted(names) for head, names in legacy_blocker_components.items()
            },
            "legacy_review_ids": sorted(legacy_review_ids),
            "ci_floor": ci_floor,
            "completed_heads": sorted(completed_heads),
        }

    def counts(self) -> dict:
        out: dict = {}
        with self._lock:
            for row in self._by_key.values():
                status = row.get("status") or "?"
                out[status] = out.get(status, 0) + 1
        return out

    def __len__(self) -> int:
        with self._lock:
            return len(self._by_key)
