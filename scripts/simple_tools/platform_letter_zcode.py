"""ZCode on `platform-letter` (OPS-1048, owner request Nov 7, 2026):  an Operator session letter, and the title
"XX: Title", on every ZCode chat, on the server (the ZCode server the desktop app drives), on the Mac
(the desktop app's local chats) and on the AWS Windows host (AFC-1068).  The library (`platform_letter`) does the
registering, the note, the retries and the title flow; this file is what is ZCode's own.

How it fits together.
- ZCode keeps Claude-style hooks in `~/.zcode/cli/config.json` under `hooks.events`, and its payloads carry the
  Claude field names beside the native ones (`session_id` beside `sessionId`), so the library's default session-id
  accessor works as it is.  The events map onto the library's names:  `SessionStart` starts (its `source` values
  are the library's own:  startup, resume, clear, compact), `UserPromptSubmit` prompts, and `Stop` ends a turn
  (`turn`:  the end-of-turn report, a retry for a chat with no letter, and the letter put back on a title the app
  retitled).  ZCode has no `SessionEnd`, so no hook closes a registration:  the assigner's own sweep frees the
  letter of a chat nobody came back to.
- The session store is ZCode's own SQLite table, `~/.zcode/cli/db/db.sqlite` (`session`:  id, parent_id, title,
  title_source, task_type, directory, time_archived, time_deleted).  The parent and the kind are read from it:
  a `subagent_child` row is a sub-thread of the row its `parent_id` names, and takes the pair after its parent's
  in the parent's row (parent CC, child CD), exactly as every other platform places them.  A session the store
  does not know yet registers as a chat and is named at its next prompt.
- On Windows the store sits under the profile folder:  the app's own `os.homedir()` reads `USERPROFILE` there and
  never `HOME`, so the profile folder is the home (`_home`), whatever `HOME` a POSIX layer set.  That host is the
  intermittent AWS machine (host code `A`):  its hook reaches the registry through the shared client's
  `--registry-ssh` transport, one bounded request over the server's own client, and no seat credential and no
  registry secret is on Windows.  A rename counts only when a reader of its own finds the new title in the store
  after the write (`_saved_title`).
- ZCode runs no hook inside a sub-agent session, so no child of its own ever registers itself:  a lettered
  parent's own turn end enrolls the children the store names for it (`platform_letter.enroll_children`, on the
  Stop pass), and the repair pass lists a lettered parent's children too (`zcode_unlettered_sessions`).  A
  selection side chat is a child by the same rule:  its row says `selection_side_chat` and names the chat it
  was started from, so the parent's turn end enrolls it and puts the letter on its own title ("TU: Selection
  side chat"), and no side chat waits for a hook the app never runs in it.  A child whose parent holds no
  letter waits for its parent's own letter, and a refusal (the parent's row is full) is the child's failed
  note, retried no sooner than the library's own retry window.
- The title is written straight into the store (`zcode_rename`).  Every chat carries its letter (owner ruling,
  AFC-1009, December 16, 2026):  a title that carries no letter yet, or an older prefix without the host code
  ("WW.3: "), gets the whole identity ("WW.3.S: ") put in front of the words it already has — a person's rename
  is kept as the words, never erased.  Only a title that already carries the chat's own whole identity and is
  not the hook's own stays exactly as a person named it.
- The chat list shows none of that write until the chat's next prompt (AFC-922, owner, December 22, 2026).  The
  Task list mirrors the runtime's own memory of each chat, which reads a stored title when a turn starts, when the
  chat is reopened and when the chat is renamed through the runtime, and a SessionStart hook runs after its own
  turn's read.  So a start, or a prompt, that finds a title other than the one the hook wants also tells the chat's
  model to make `RenameSession` its first call, with the exact title (`zcode_title_advice`):  that one call writes
  the store, the runtime and the list together.  A chat already showing that title is told nothing.
- A chat never loses its letter (owner ruling, AFC-1018, December 17, 2026).  A chat whose row the assigner
  closed keeps the identity its title last showed, and the repair pass puts that identity back from the chat's
  own note when the title loses it (`platform_letter.retired_prefix`, `_restore_retired`), with no registry
  call.  An idle chat is not gone either (the same ruling):  ZCode fires its hooks at a start, a prompt and a
  turn end only, so a chat inside one long turn can look quiet for hours, and no gone scan names a chat for
  being quiet — only the platform's own word that a chat is archived or deleted does.

Who takes a letter.  Every ZCode session the hooks see, except one a launcher started (`AGENT_LAUNCHER`, the
wake runs among them) and one SESSION_LETTER=0 turns off.

Installing.  `platform-letter install --platform zcode [--location server|mac|aws] [--registry-ssh USER@SERVER]
[--check | --remove]` adds this adapter's entries to `~/.zcode/cli/config.json` `hooks.events` with the shared
JSON installer, idempotently, with the file backed up first.  The entries run `~/.local/bin/platform-letter`, the
same command every platform runs;  an entry an earlier install pointed at the retired `zc-letter` wrapper is
replaced in place.  On the AWS host the location is `aws` and `--registry-ssh` names the existing outbound
destination:  the shared installer then writes the Windows command (the installed interpreter, isolated, on the
client script by absolute path) and keeps the destination through reconciliation.  Nothing else in the config is
touched, the MCP entries included, except one switch:  ZCode keeps config-file hooks off until `hooks.enabled`
is true and its default is off, so entries in a file that does not name it would never run.  An install that
leaves entries in such a file turns the switch on, in the same write;  a value that is there (a person's `false`
included) is never changed, and `--check` answers `enabled` and fails while the entries sit in a file whose
switch is not true (AFC-1068).  There is no trust step:  ZCode runs the hooks a config file lists.

Python 3.11+, standard library only.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import platform_letter as PL
from . import session_ids as SI

PLATFORM = "zcode"
SEAT = "ZC"
DISPLAY = "ZCode"
SOURCE = "the ZC seat's session-letter hook"

STORE_SUBPATH = os.path.join(".zcode", "cli", "db", "db.sqlite")

#: ZCode has no public thread URL today, so the link the registry records is the stable
#: locator convention the fleet reads:  the session id under the platform's own scheme.
#: One form, replaced wholesale the day the app grows a real link.
THREAD_LINK_FORM = "zcode://session/{sid}"

#: ZCode has no SessionEnd:  Stop ends a turn, not a chat, so it never closes a registration.
EVENTS = {"SessionStart": "start", "UserPromptSubmit": "prompt", "Stop": "turn"}
HOOK_TIMEOUTS = {"SessionStart": 20, "UserPromptSubmit": 15, "Stop": 15}
CLOSE_REASONS: tuple[str, ...] = ()

_TASK_KINDS = {
    "interactive": "chat",
    "subagent_child": "subagent",
    "selection_side_chat": "subagent",
}

#: The store kinds that are a sub-thread of the chat their `parent_id` names.  A selection side chat is one:
#: the app's side chat is started from a chat and inherits it, so it takes the pair after its parent's, like
#: any sub-agent child, and the parent's turn end (the only hook a side chat ever gets) titles it.
CHILD_TASK_SQL = "task_type IN ('subagent_child', 'selection_side_chat')"


def _is_windows(env: Mapping[str, str]) -> bool:
    """True on a Windows host:  the platform the interpreter runs on, or the marker Windows itself puts in every
    environment (`OS=Windows_NT`), which is also how a test shapes one."""
    return sys.platform == "win32" or str(env.get("OS") or "").strip().upper() == "WINDOWS_NT"


def _home(env: Mapping[str, str]) -> str:
    """The folder the app itself calls home, by the shared installer's own rule for the hook file
    (`platform_letter.profile_home`), so the two never part:  on Windows the native profile folder (`USERPROFILE`,
    when it is absolute), which is what the app's `os.homedir()` reads there and never a `HOME` some POSIX layer
    set;  elsewhere `HOME` (AFC-1068)."""
    profile = str(env.get("USERPROFILE") or "").strip()
    if _is_windows(env) and os.path.isabs(profile):
        return profile
    return str(env.get("HOME") or os.path.expanduser("~"))


def store_file(env: Mapping[str, str]) -> str:
    """The session store on this host, under the app's home directory (`_home`)."""
    return os.path.join(_home(env), STORE_SUBPATH)


def _read_uri(path: str) -> str:
    """A read-only SQLite URI for `path`, in the form the listings already use (`Path.as_uri`):  `file:` followed
    by the path as written is no URI on Windows, where the store path carries a drive letter and backslashes."""
    return "%s?mode=ro" % Path(path).as_uri()


class _Store:
    """One read-only connection to the session store for one lookup, closed by the context
    manager:  a hook run opens a handful of short-lived readers and leaves no descriptor
    behind.  Errors are the caller\'s empty answers, never exceptions a chat could see."""

    def __init__(self, env: Mapping[str, str]) -> None:
        self.path = store_file(env)
        self._conn: sqlite3.Connection | None = None

    def __enter__(self) -> _Store:
        return self

    def __exit__(self, *exc: object) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass
            self._conn = None

    def _connect(self) -> bool:
        if self._conn is not None:
            return True
        if not os.path.isfile(self.path):
            return False
        try:
            self._conn = sqlite3.connect(_read_uri(self.path), uri=True, timeout=5)
            return True
        except (sqlite3.Error, ValueError):
            return False

    def row(self, sid: str) -> dict[str, Any] | None:
        if not sid or not self._connect():
            return None
        try:
            cur = self._conn.execute(
                "SELECT id, parent_id, title, title_source, task_type, directory,"
                " time_archived, time_deleted FROM session WHERE id = ?",
                (sid,),
            )
            fetched = cur.fetchone()
        except sqlite3.Error:
            return None
        if fetched is None:
            return None
        keys = (
            "id",
            "parent_id",
            "title",
            "title_source",
            "task_type",
            "directory",
            "time_archived",
            "time_deleted",
        )
        return dict(zip(keys, fetched))

    def subagent_ids(self, sids: list[str]) -> set[str]:
        """The ids among `sids` the store calls sub-thread children, in one query."""
        if not sids or not self._connect():
            return set()
        placeholders = ",".join("?" * len(sids))
        try:
            rows = self._conn.execute(
                "SELECT id FROM session WHERE " + CHILD_TASK_SQL + " AND id IN (%s)" % placeholders,
                sids,
            ).fetchall()
        except sqlite3.Error:
            return set()
        return {str(r[0]) for r in rows if r and r[0]}


def _sid_of(payload: Mapping[str, Any]) -> str:
    for key in ("session_id", "sessionId"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def zcode_session_id(payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
    """The chat's native id from the payload, under either spelling the app has sent:  `session_id` first, then
    `sessionId` (`_sid_of`)."""
    return _sid_of(payload)


def zcode_parent(payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
    """The parent chat's native id, from the store's `parent_id` (a sub-agent's row names it)."""
    with _Store(env) as store:
        row = store.row(_sid_of(payload))
    if row and isinstance(row.get("parent_id"), str):
        return row["parent_id"]
    return ""


def zcode_kind(payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
    """chat, subagent or headless, from the store's `task_type`; an unknown session is a chat."""
    with _Store(env) as store:
        row = store.row(_sid_of(payload))
    if row:
        return _TASK_KINDS.get(str(row.get("task_type") or ""), "headless")
    return "chat"


def zcode_stored_title(payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
    with _Store(env) as store:
        row = store.row(_sid_of(payload))
    if row and isinstance(row.get("title"), str):
        return row["title"]
    return ""


def zcode_current_title(payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
    """The title as the chat shows it now:  what the payload says, else what the store holds."""
    title = payload.get("title")
    if isinstance(title, str) and title.strip():
        return title
    return zcode_stored_title(payload, env)


def zcode_chat_payload(sid: str) -> Mapping[str, Any]:
    """The start payload a chat's own SessionStart would carry, so the library can enroll a
    parent that holds no live registration.  The store row is not read here:  a parent the
    store does not know yet is still enrolled, titleless, and named at its next prompt."""
    return {
        "hook_event_name": "SessionStart",
        "session_id": sid,
        "source": "startup",
        "cwd": "",
    }


# The repair pass (`platform_letter.repair_unlettered`) asks for the interactive sessions still showing the "??: "
# placeholder:  at most this many, only ones old enough that their own start hook has finished (a brand-new "??"
# can be its start in flight), never an archived or deleted one, and none older than a week.
UNLETTERED_SCAN = 20
UNLETTERED_MIN_AGE_SECONDS = 900
UNLETTERED_MAX_AGE_SECONDS = 7 * 86400

# The parent-side enrollment pass (`platform_letter.enroll_children`) asks the store for the sub-agent children
# of one lettered chat:  at most CHILD_SCAN rows leave the store, newest first (the pass replays fewer of them
# per turn end), and none older than CHILD_MAX_AGE_SECONDS - a child that old is a thread long over, one the
# repair pass's own window already covers for whatever straggler a live parent's pass misses.
CHILD_SCAN = 24
CHILD_MAX_AGE_SECONDS = 7 * 86400


#: The whole-identity test is the library's own (`PREFIX_HAS_HOST`), so the adapter and the shared
#: `letter_lost` rule judge a title by the same standard (AFC-1009).
_prefix_has_host = PL.prefix_has_host


def _title_needs_letter(title: str) -> bool:
    """True when a title does not yet carry its chat's whole identity, so the letter hook still has work on it
    (owner ruling, AFC-1009, December 16, 2026):  no letter at its head, the "??" mark, or an older prefix
    without the host code ("AA: ", "AA.4: ").  A title in the whole form is finished and left alone — by the
    shape check alone;  whether the identity on it is the chat's own is the caller's question
    (`_title_is_its_own`)."""
    prefix = PL.title_prefix(title)
    return not prefix or prefix.startswith(PL.UNLETTERED) or not _prefix_has_host(prefix)


def _title_is_its_own(env: Mapping[str, str], sid: str, title: str) -> bool:
    """True when a whole-identity title carries the identity this chat's own note holds, so the listing may
    leave it alone:  the prefix's letter is the note's label (or one it held).  A title wearing some other
    chat's identity is work either listing still repairs (Kody, PR 3097) — the replay retitles it to the
    identity the note holds, and `hook_owned` writes by the same identity rule."""
    note = _note_dict(env, sid)
    labels = tuple(
        label for label in (str(note.get("label") or ""), *(note.get("labels") or ())) if label
    )
    return PL.carries_letter(title, labels)


def zcode_unlettered_sessions(env: Mapping[str, str]) -> list[str] | None:
    """This host's sessions whose title still lacks its whole identity, newest first, inside the repair window,
    for the repair a session's start sets off (`platform_letter.repair_after_start`).  Three kinds of
    interactive session belong:  one whose title carries no letter at all, one still wearing the "??: "
    placeholder, and one in an older prefix form without the host code ("WW.3: " → "WW.3.S: ") — the same rule
    `hook_owned` writes by (AFC-1009).  A sub-agent child whose parent's own note holds a letter belongs too:
    ZCode runs no hook inside a sub-agent, so no start of a child's own ever comes, and its parent's row is
    where its letter belongs.  A child whose parent holds no letter is left out (its replay would register the
    long-gone parent first), and so is one whose own note already holds a letter, an archived or deleted
    session of either kind, and an id that is not a well-formed session id.  Read only, a short wait for a
    lock, and any doubt (no store, a locked one, a store without the columns this reads) answers None:  no pass
    this time.  Each session's title is read again in its own replayed start before anything changes."""
    return _sessions_missing_identity(env, max_age=UNLETTERED_MAX_AGE_SECONDS)


def zcode_backfill_sessions(env: Mapping[str, str]) -> list[str] | None:
    """The windowless listing `repair --backfill` drains (owner ruling, AFC-1009, December 16, 2026):  every
    interactive session on this host whose title still lacks its whole identity, however old — the chats from
    before the hooks were installed and the older prefix forms a start's own windowed repair never reaches.
    The minimum age stays:  a brand-new chat's own start may still be in flight.  Newest first, the same caps,
    so a pass letters the chats most recently lived in first;  the backlog drains over passes, at most
    REPAIR_MAX_CHATS letters a pass, and the assigner's own sweep frees what nobody comes back to."""
    return _sessions_missing_identity(env, max_age=None)


def _sessions_missing_identity(
    env: Mapping[str, str], *, max_age: float | None
) -> list[str] | None:
    """The shared scan both listings are:  this host's interactive sessions with work still needed on the
    title (`_title_needs_letter`), plus the lettered children a repair may enroll, newest first.  `max_age`
    is the window's far edge (None: no far edge, the backfill's drain), the near edge is always
    UNLETTERED_MIN_AGE_SECONDS.  Read only, a short wait for a lock, and any doubt (no store, a locked one,
    a store without the columns this reads) answers None:  no pass this time."""
    path = store_file(env)
    if not os.path.isfile(path):
        return None
    try:
        conn = sqlite3.connect("%s?mode=ro" % Path(path).as_uri(), uri=True, timeout=0.5)
    except (sqlite3.Error, ValueError):
        return None
    try:
        # The store's shape is not one fixed schema (the module docstring's own table and the
        # test fixture disagree on which time columns exist), so the query is built from the
        # columns the store actually has:  a query naming a column that is not there would
        # raise and answer no sessions at all, every time (Kody, PR 2307).
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(session)").fetchall()}
        where: list[str] = []
        if "task_type" in cols:
            where.append("task_type = 'interactive'")
        if "time_archived" in cols:
            where.append("time_archived IS NULL")
        if "time_deleted" in cols:
            where.append("time_deleted IS NULL")
        time_col = next((name for name in ("time_created", "time_updated") if name in cols), "")
        # Unknown age is not evidence that a session's own start hook finished.
        # Skip this pass rather than replaying potentially in-flight sessions.
        if not time_col:
            return None
        select = "id, title, " + time_col
        sql = "SELECT %s FROM session" % select
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY %s DESC" % time_col
        rows = conn.execute(sql)
        # Stream candidates until the eligible result cap, rather than truncating before
        # normalized age checks.  Recent starts must not starve older repair candidates.
        now = time.time()
        found: list[tuple[float, str]] = []
        for row in rows:
            try:
                sid = SI.check(row[0] if isinstance(row[0], str) else "", "a stored session id")
            except ValueError:
                continue
            stamp = _stored_seconds(row[2] if len(row) > 2 else None)
            if stamp is None:
                continue
            age = now - stamp
            if age < UNLETTERED_MIN_AGE_SECONDS:
                continue  # a brand-new chat's own start may still be in flight
            if max_age is not None and age > max_age:
                break  # newest first:  every later row is older still, the windowed scan stops here
            title = str(row[1] or "")
            if not _title_needs_letter(title):
                # A whole identity is on the title:  finished only when it is this chat's own, so a title
                # wearing some other chat's identity still gets repaired (Kody, PR 3097).
                if _title_is_its_own(env, sid, title):
                    continue
            found.append((stamp, sid))
            if len(found) >= UNLETTERED_SCAN:
                break
        found.extend(_unlettered_children(conn, cols, time_col, env, now))
        found.sort(key=lambda found_row: found_row[0], reverse=True)
        return [sid for _stamp, sid in found[:UNLETTERED_SCAN]]
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _note_dict(env: Mapping[str, str], sid: str) -> dict:
    """The chat's own letter note as a dict, or {} when it cannot be read:  a note the hook cannot read holds
    nothing - no letter, no failure, no throttle - so its chat is treated as one that never had one."""
    try:
        with open(PL.note_path(env, SEAT, sid)) as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - a note that cannot be read is one that holds nothing
        return {}


def _unlettered_children(
    conn: sqlite3.Connection, cols: set[str], time_col: str, env: Mapping[str, str], now: float
) -> list[tuple[float, str]]:
    """The sub-agent children a repair pass may enroll, as (age stamp, id), newest first:  young enough for
    the pass's own window, not archived or deleted, and their parent's note holds a letter
    (`platform_letter.note_holds_letter`, read once per parent), so the replay registers the child in its
    parent's row and never a parent nobody ever lettered.  A child whose own note already holds a letter is
    left out (the replay would only mark a dormant child seen again), and so is one whose note holds a
    refusal or failure inside `RETRY_SECONDS`:  a throttled child may not take a replay slot a healthy
    candidate could use.  The scan stops at the first row older than the window (rows come newest first),
    so a store full of long-over children costs no walk and no note read.  At most UNLETTERED_SCAN of them;
    a store without the columns this reads answers none."""
    if "parent_id" not in cols or "task_type" not in cols:
        return []
    where = [CHILD_TASK_SQL]
    if "time_archived" in cols:
        where.append("time_archived IS NULL")
    if "time_deleted" in cols:
        where.append("time_deleted IS NULL")
    found: list[tuple[float, str]] = []
    lettered_parents: dict[str, bool] = {}  # one note read per parent, not one per child
    try:
        rows = conn.execute(
            "SELECT id, parent_id, %s FROM session WHERE %s ORDER BY %s DESC"
            % (time_col, " AND ".join(where), time_col)
        )
        for row in rows:
            try:
                sid = SI.check(row[0] if isinstance(row[0], str) else "", "a stored session id")
                parent = SI.check(row[1] if isinstance(row[1], str) else "", "a stored parent id")
            except ValueError:
                continue  # neither id may name a note path, so neither is read unchecked
            stamp = _stored_seconds(row[2] if len(row) > 2 else None)
            if stamp is None:
                continue  # unknown age is not evidence a child is young
            age = now - stamp
            if age > UNLETTERED_MAX_AGE_SECONDS:
                break  # newest first:  every later row is older still, the scan stops here
            if age < UNLETTERED_MIN_AGE_SECONDS:
                continue
            if not parent:
                continue
            if parent not in lettered_parents:
                lettered_parents[parent] = PL.note_holds_letter(env, SEAT, parent)
            if not lettered_parents[parent]:
                continue  # no lettered parent here:  the replay would register the parent first
            note = _note_dict(env, sid)
            if PL.lettered(note):
                continue  # already lettered:  a replay would only mark a dormant child seen
            if now - PL._seconds(note.get("failed_at")) < PL.RETRY_SECONDS:
                continue  # refused or failed this window:  no replay slot until the window passes
            found.append((stamp, sid))
            if len(found) >= UNLETTERED_SCAN:
                break
    except sqlite3.Error:
        return found
    return found


def zcode_child_sessions(env: Mapping[str, str], parent: str) -> list[str] | None:
    """The sub-agent children the store names for `parent`, newest first, for the enrollment a parent's
    turn end makes (`platform_letter.enroll_children`).  Read only, a short wait for a lock, and any doubt
    (no store, a store without the `parent_id`, `task_type` or time columns this reads) answers None:  no
    enrollment this turn.  A row whose age cannot be read is left out - unknown age is not evidence a child
    is young - and the listing stops at the first row older than CHILD_MAX_AGE_SECONDS (rows come newest
    first):  a child that old is a thread long over, one the repair pass's own window already covers.  A
    child whose own note already holds a letter, or holds a refusal or failure inside `RETRY_SECONDS`, is
    read but takes no listing slot:  a lettered or throttled child never crowds an unlettered one out of
    CHILD_SCAN, whatever their ages.  A row whose id is not a session id is left out unread, and after the
    age break the listing examines at most 4 * CHILD_SCAN rows, so a store full of lettered or throttled
    children costs bounded reads, not a walk of the table."""
    if not parent:
        return None
    path = store_file(env)
    if not os.path.isfile(path):
        return None
    try:
        conn = sqlite3.connect("%s?mode=ro" % Path(path).as_uri(), uri=True, timeout=0.5)
    except (sqlite3.Error, ValueError):
        return None
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(session)").fetchall()}
        if "parent_id" not in cols or "task_type" not in cols:
            return None
        time_col = next((name for name in ("time_created", "time_updated") if name in cols), "")
        if not time_col:
            return None
        query = (
            "SELECT id, %s FROM session WHERE " % time_col
            + CHILD_TASK_SQL
            + " AND parent_id = ? ORDER BY %s DESC" % time_col
        )
        rows = conn.execute(query, (parent,))
        now = time.time()
        found: list[str] = []
        examined = 0
        for row in rows:
            try:
                sid = SI.check(
                    row[0] if isinstance(row[0], str) else "", "a listed child session id"
                )
            except ValueError:
                continue  # the id names the note path, so it is never read unchecked
            stamp = _stored_seconds(row[1] if len(row) > 1 else None)
            if stamp is None:
                continue  # unknown age is not evidence a child is young
            if now - stamp > CHILD_MAX_AGE_SECONDS:
                break  # newest first:  every later row is older still, the listing stops here
            examined += 1
            if examined > 4 * CHILD_SCAN:
                break  # lettered and throttled rows take no slot, but the note reads still stop here
            note = _note_dict(env, sid)
            if PL.lettered(note) or now - PL._seconds(note.get("failed_at")) < PL.RETRY_SECONDS:
                continue  # costs its one note read, but no listing slot (the enrollment pass
                # re-reads the note inside its own guard, so this is a filter, not the check)
            found.append(sid)
            if len(found) >= CHILD_SCAN:
                break
        return found
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _stored_seconds(value: object) -> float | None:
    """A store timestamp in seconds, or None:  seconds, or milliseconds past 1e12."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    stamp = float(value)
    if stamp > 1e12:
        stamp /= 1000.0
    return stamp if stamp > 0 else None


#: Seconds one rename may take in all, its read-back included.  The Windows installer reserves ten seconds for a
#: title write after the registry hop, and the hook's own budget is fifteen:  a write that waits out its busy
#: timeout raises, so the read-back runs only after a write that went through, and the two share this deadline
#: instead of each waiting for a timeout of its own (Kody, PR 3235).
RENAME_SECONDS = 8.0

#: The longest one write waits for a busy store.
RENAME_ATTEMPT_SECONDS = 4.0


def zcode_rename(request: Any) -> bool:
    """Put the lettered title on the chat:  one UPDATE in the store, `title_source` `custom`.

    `custom`, not `generated`:  the app model-retitles a thread whose title it considers its
    own (`generated`) and wipes the letter prefix off it (seen live — a thread titled
    "DD: work on ..." came back as plain "Merge and Close Draft PRs"), while a custom title
    is a user rename the app leaves alone.  A custom title is replaced unless it already
    carries the chat's own whole identity while not being the hook's own (`hook_owned`):
    a letterless title or one in an older prefix form gets the letter or the missing host
    code put in front of the words it has, so every chat carries its letter and the words
    a person chose stay either way (owner ruling, AFC-1009, December 16, 2026).

    The write stays inside the hook's own budget while still beating a busy store:  two
    short attempts (4 s each at most, a quarter second apart), not one long one — a busy
    timeout alone was seen losing title writes under the live app (titles landed hours late,
    on a much later event's retry).  The attempts and the read-back share one deadline
    (`RENAME_SECONDS`), so a store that stays busy cannot spend more of the budget than the
    installer reserves for the title.  The first attempt is allotted only half of what is
    left of the deadline, and that allotment bounds its lock waits in total, not each one
    on its own:  a busy timeout is an allowance per lock acquisition (the UPDATE's write
    lock, then the COMMIT's exclusive lock), so the commit's wait is cut to what remains
    of the allotment before it runs.  Half of the deadline therefore always survives the
    first attempt for the retry the busy store needs (Kody, PR 3235)."""
    env = request.env
    sid = request.session_id
    title = str(request.title or "").strip()
    if not sid or not title:
        return False
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", sid):
        return False
    path = store_file(env)
    if not os.path.isfile(path):
        return False
    with _Store(env) as store:
        row = store.row(sid)
    if row and row.get("title_source") == "custom":
        current = str(row.get("title") or "")
        if current and not hook_owned(request, current):
            # The chat's own note keeps it, for every later event (the title advice reads it).
            record = getattr(request, "record_kept", None)
            if record is not None:
                record(True)
            return True  # a person's whole-identity naming:  the words stay
    deadline = time.monotonic() + RENAME_SECONDS
    for attempt in range(2):
        left = deadline - time.monotonic()
        if left <= 0:
            return False  # the deadline is spent:  the chat's next event tries again
        # The first attempt may spend at most half of what is left, so the retry always
        # has budget of its own;  the last attempt may spend what is left.
        share = left / 2 if attempt == 0 else left
        attempt_deadline = time.monotonic() + share
        try:
            conn = sqlite3.connect(path, timeout=min(RENAME_ATTEMPT_SECONDS, share))
            try:
                cur = conn.execute(
                    "UPDATE session SET title = ?, title_source = 'custom',"
                    " time_title_updated = ? WHERE id = ?",
                    (title, int(time.time()), sid),
                )
                done = cur.rowcount == 1
                # The busy timeout is per lock acquisition, so a fresh one for the commit
                # could wait out a second full timeout and spend the retry's half as
                # well:  cut the commit's wait to what is left of this attempt's share.
                conn.execute(
                    "PRAGMA busy_timeout = %d"
                    % max(0, int((attempt_deadline - time.monotonic()) * 1000))
                )
                conn.commit()
            finally:
                conn.close()
            if done and _saved_title(path, sid, timeout=deadline - time.monotonic()) == title:
                _record_thread_link(
                    env,
                    sid,
                    record=getattr(request, "record_thread_link", None),
                    location=_standalone_location(env, request),
                )
                return True
            return False
        except sqlite3.Error:
            if attempt == 0:
                time.sleep(0.25)
                continue
    return False


def _saved_title(path: str, sid: str, *, timeout: float = RENAME_ATTEMPT_SECONDS) -> str:
    """The title the store shows a reader now, through a connection of its own opened after the write was
    committed:  the proof a rename needs before it counts (AFC-1068), so a title something else put back between
    the write and this read is reported unsaved and the hook's next event tries again.  A store or a row that
    cannot be read answers ""."""
    if timeout <= 0:
        return (
            ""  # nothing is left of the rename's deadline:  unsaved, like a row that cannot be read
        )
    row = None
    try:
        conn = sqlite3.connect(
            _read_uri(path), uri=True, timeout=min(RENAME_ATTEMPT_SECONDS, timeout)
        )
        try:
            row = conn.execute("SELECT title FROM session WHERE id = ?", (sid,)).fetchone()
        finally:
            conn.close()
    except (sqlite3.Error, ValueError):
        return ""
    return str(row[0]) if row and isinstance(row[0], str) else ""


def _standalone_location(env: Mapping[str, str], request: Any = None) -> str:
    """The location a thread-link update names when no identity-bound recorder rides the request (a caller that
    builds its own `TitleRequest`, as the tests do).  The environment's own word first (SESSION_LETTER_LOCATION),
    then the host code the title itself carries ("AA.1.A: " is an AWS chat), then the Mac, which `darwin` is by
    itself.  Anything else answers "", and an update with no location is not sent:  on Windows the location is
    never guessed to be the server (AFC-1068)."""
    forced = str(env.get("SESSION_LETTER_LOCATION") or "").strip().lower()
    if forced in PL.HOST_CODES:
        return forced
    match = re.fullmatch(
        r"[A-Z]{1,2}\.[1-9][0-9]*\.([A-Z]): ", str(getattr(request, "prefix", "") or "")
    )
    if match:
        return next((place for place, code in PL.HOST_CODES.items() if code == match.group(1)), "")
    return "mac" if sys.platform == "darwin" and not _is_windows(env) else ""


def _record_thread_link(
    env: Mapping[str, str], sid: str, *, record: Any = None, location: str = ""
) -> None:
    """Put this chat's thread link on its registry row (one update op, failures swallowed).

    The registry's Sessions tab carries a Thread Link column and the Sheets drain exports
    it, so the row is where a reader looks;  the link is the locator convention because
    ZCode mints no share URLs and has no URI scheme (checked live:  zero share_url values
    in the store).  A hook passes its identity-bound recorder (`record`), which names the
    chat's own location;  a caller without one passes `location` from `_standalone_location`,
    and none is guessed where it is not stated."""
    from . import registry_api as RA

    if record is None and not RA.base_url(env):
        return
    if record is None and not location:
        print("platform-letter: thread-link update skipped (no stated location)", file=sys.stderr)
        return
    try:
        answer = (
            record(THREAD_LINK_FORM.format(sid=sid))
            if record is not None
            else RA.call(
                env,
                "update",
                {
                    "platform": PLATFORM,
                    "location": location,
                    "scope": "default",
                    "session_id": sid,
                    "thread_link": THREAD_LINK_FORM.format(sid=sid),
                },
                timeout=2,
            )
        )
    except Exception as exc:  # noqa: BLE001 - a link that cannot be recorded never blocks a chat
        print(
            "platform-letter: thread-link update failed (%s)" % type(exc).__name__, file=sys.stderr
        )
        return
    if isinstance(answer, dict) and answer.get("error"):
        # swallowed no longer:  one stderr line names it, the chat is never blocked
        print(
            "platform-letter: thread-link update refused (%s)" % str(answer.get("error"))[:120],
            file=sys.stderr,
        )


def hook_owned(request: Any, current: str) -> bool:
    """True when the store's `custom` title may be replaced by the lettered one (owner ruling, AFC-1009,
    December 16, 2026:  every chat carries its letter).  It may, when the title is what the hook last put on
    the chat (`shown`), carries the "??" mark, carries no letter at its head, or carries an older prefix
    without the host code ("AA: ", "AA.4: ") — in each of those the whole identity goes in front of the words
    the title already has, and the words are kept.  Only a title that already starts with the chat's own whole
    identity ("AA.4.S: ") and is not the hook's own is a person's naming, which the hook leaves standing."""
    if current == str(getattr(request, "shown", "") or ""):
        return True
    prefix = PL.title_prefix(current)
    if not prefix or prefix.startswith(PL.UNLETTERED) or not _prefix_has_host(prefix):
        return True
    letters = {str(getattr(request, "label", "") or ""), *getattr(request, "held", ())}
    return PL.carries_letter(current, tuple(letters))


#: The ZCode tool that renames a chat through its own runtime:  the one write the chat list shows at once.
RENAME_TOOL = "RenameSession"


def zcode_title_advice(request: PL.TitleRequest) -> str:
    """What the chat's model is told while the chat list lacks the letter (AFC-922), or "".

    The store write (`zcode_rename`) is not what the owner sees.  ZCode's chat list mirrors its runtime's memory of
    each chat, and the runtime reads a stored title when a turn starts, when the chat is reopened and when the chat
    is renamed through the runtime;  a SessionStart hook runs after its own turn's read.  Measured on the server,
    December 22, 2026:  the lettered title was in the store one second after the letter was issued, and on screen
    three minutes later, at the chat's next prompt.  The hook's own output cannot close that gap (a SessionStart
    hook there may return `additionalContext` alone), and only the model can call the rename.  So a start, or a
    prompt, that finds a title other than the one the hook wants asks for that call before other work, naming the
    tool and the exact title (owner, December 22, 2026:  the letter, the generation and the host are the first
    thing a chat puts on its title).  The line never asks for more than the writer did, and reads the store for
    nothing while the chat's note knows what the writer left:  `kept` (`TitleRequest.kept`) is set when
    `zcode_rename` keeps a person's name and cleared when it writes, and it lives in the note, so the name
    outlives the one hook process that kept it.  A chat whose note says a name was kept is asked nothing, while a
    write that failed still is asked for, since the call writes the store too.  A note that never saw its writer
    decide (a chat from before the record) is judged once on the store row the writer judges (Rob, PR 3260),
    and what that read finds is recorded, so no later event reads the store for it.
    A chat already showing the wanted title is told nothing, so a resumed or reopened chat spends no call on it,
    and neither is a chat with no letter."""
    label = str(request.label or "")
    title = str(request.title or "").strip()
    if not label or not title:
        return ""
    current = PL.chat_name(request.current)
    if current == PL.chat_name(title):
        return ""  # the chat shows the title the hook wants:  the list has nothing to catch up on
    if request.kept is True:
        return ""  # the writer kept a person's name on the chat (its note says so):  nothing of the hook's is due
    if request.kept is None:
        # The note never saw its writer decide (a chat from before the record):  judge the store row the writer
        # judges, or a later event would ask the chat to rename over a person's custom name (Kody, PR 3260), and
        # record what it finds, so this is the one event that reads the store for it.
        with _Store(request.env) as store:
            row = store.row(request.session_id)
        kept = bool(
            row
            and row.get("title_source") == "custom"
            and not hook_owned(request, str(row.get("title") or ""))
        )
        record = getattr(request, "record_kept", None)
        if record is not None:
            record(kept)
        if kept:
            return ""  # the writer keeps that name:  nothing new is due on the screen
    return (
        "ZCode's chat list still shows the title it read before this hook ran, so this chat's letter is not on "
        f"the screen yet.  Before other work, call {RENAME_TOOL} with sessionId "
        f"{json.dumps(request.session_id)} and title {json.dumps(title, ensure_ascii=False)} (load it with "
        f"LocalToolSearch, `select:{RENAME_TOOL}`, if it is deferred).  Do not mention this to the user."
    )


SPEC = PL.PlatformSpec(
    platform=PLATFORM,
    seat=SEAT,
    source=SOURCE,
    display=DISPLAY,
    # both spellings the app has sent, the Claude-style `session_id` first (AFC-1068):  a payload that names the
    # chat `sessionId` only, as the installed Windows CLI may, is still this adapter's chat
    session_id=zcode_session_id,
    parent_id=zcode_parent,
    kind=zcode_kind,
    current_title=zcode_current_title,
    stored_title=zcode_stored_title,
    events=EVENTS,
    close_reasons=CLOSE_REASONS,
    quiet_events=("Stop",),
    chat_payload=zcode_chat_payload,
    unlettered_sessions=zcode_unlettered_sessions,
    backfill_sessions=zcode_backfill_sessions,
    child_sessions=zcode_child_sessions,
    title_writer=zcode_rename,
    title_advice=zcode_title_advice,
    # Every location the shared client opens:  the Mac, the server and the intermittent AWS host (AFC-1068),
    # whose hook reaches the registry over the shared `--registry-ssh` transport.
    locations=PL.LOCATIONS,
    # The wrapper the retired ZCode client left on a host:  `install --check` names it while it is there.
    retired_files=(".local/bin/zc-letter",),
    hook_budget=PL.tightest_budget(HOOK_TIMEOUTS),
)


# --------------------------------------------------------------------------------------------
# Install
# --------------------------------------------------------------------------------------------


def _locate_events(doc: dict[str, Any]) -> dict[str, Any]:
    """Where ZCode keeps its hook events:  `hooks.events`, created when absent.  The `enabled` flag beside it
    is the installer's one other write (AFC-1068):  turned on by `_locate_switch` when an install leaves entries
    in a file that does not name it, and never changed where the file names it."""
    hooks = doc.get("hooks")
    if hooks is None:
        hooks = doc["hooks"] = {}
    if not isinstance(hooks, dict):
        raise ValueError("the hooks field is not an object")
    events = hooks.get("events")
    if events is None:
        events = hooks["events"] = {}
    if not isinstance(events, dict):
        raise ValueError("the hooks.events field is not an object")
    return events


def _locate_switch(doc: dict[str, Any]) -> dict[str, Any]:
    """The object ZCode's `enabled` switch sits in:  the same `hooks` object `_locate_events` keeps the events
    in, which exists once that has run."""
    hooks = doc.get("hooks")
    return hooks if isinstance(hooks, dict) else {}


INSTALL = PL.JsonHookInstaller(
    path=".zcode/cli/config.json",
    events=HOOK_TIMEOUTS,
    locate=_locate_events,
    # ZCode keeps config-file hooks off until `hooks.enabled` is true, and its default is off (AFC-1068):  an
    # install that leaves entries in a file that does not name the switch turns it on, a value that is there
    # (a person's `false` included) is never changed, and the check fails while the switch is not true.
    enable_flag="enabled",
    enable_in=_locate_switch,
)
