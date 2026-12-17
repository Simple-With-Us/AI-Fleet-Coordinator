"""Retiring a chat's letter (the shared letter library, `platform_letter`).

When the assigner closes a chat's row because the platform says the chat is gone for good (an archived chat), the
chat's note must hold no letter any more, so the pair is free for the next chat.  The title the platform shows keeps
the letter it carried (owner ruling AFC-1018, December 17, 2026:  "we don't need ever strip now that we have
generation number in there"):  the generation in the prefix is never issued twice, so the chat that takes the letter
later never shows the same identity.

The MiniMax row is the one with a native title writer and an archive flag of its own, so the title is checked where
it is really written (the session store).  The assigner is the registry API served in process (FakeRegistry)."""

from __future__ import annotations

import json
import os
import sqlite3
import time
import unittest
from unittest import mock

from simple_tools import platform_letter as PL
from simple_tools import platform_letter_minimax as PM
from simple_tools.tests.test_platform_letter_one_table import Base


def lead(label: str, generation: int = 1, location: str = 'mac') -> str:
    """The prefix a lettered title carries (AFC-974):  the pair, the generation and the host code."""
    return PL.label_prefix(label, generation, location)

#: The runtime's own table, with the columns this row reads:  the archive flag, the hook's own title and the
#: timestamps the repair scan reads.
DDL = (
    "CREATE TABLE local_runtime_sessions (session_id TEXT PRIMARY KEY, title TEXT, session_kind TEXT,"
    " parent_session_id TEXT, archived INTEGER NOT NULL DEFAULT 0, extra_data_json TEXT,"
    " created_at_ms INTEGER, updated_at_ms INTEGER)"
)


class RetireTests(Base):
    """A chat the platform says is gone for good releases its letter and keeps the title it last showed."""

    def setUp(self) -> None:
        super().setUp()
        self.store = PM.store_file(self.env())
        os.makedirs(os.path.dirname(self.store), exist_ok=True)
        conn = sqlite3.connect(self.store)
        with conn:
            conn.execute(DDL)
        conn.close()
        # The assigner keeps a row its chat touched lately (its own rule, 45 minutes).  These tests report a chat
        # the platform says is archived, so that rule is turned off here.
        self.fake.service.gone_report_live_minutes = 0
        self.fake.service.gone_report_max_share = 1.0  # two chats are reported at once here
        self.now = time.time()

    # ---- the session store ------------------------------------------------------------------

    def add(self, sid: str, *, title: str = "", kind: str = "conversation", archived: bool = False) -> None:
        conn = sqlite3.connect(self.store)
        with conn:
            conn.execute(
                "INSERT INTO local_runtime_sessions (session_id, title, session_kind, parent_session_id, archived,"
                " extra_data_json, created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (sid, title, kind, None, 1 if archived else 0, None,
                 int(self.now * 1000), int(self.now * 1000)),
            )
        conn.close()

    def archive(self, sid: str) -> None:
        conn = sqlite3.connect(self.store)
        with conn:
            conn.execute("UPDATE local_runtime_sessions SET archived = 1 WHERE session_id = ?", (sid,))
        conn.close()

    def name(self, sid: str, title: str) -> None:
        """A name a person gave the chat:  the runtime writes it over the one the hook put there."""
        conn = sqlite3.connect(self.store)
        with conn:
            conn.execute("UPDATE local_runtime_sessions SET title = ? WHERE session_id = ?", (title, sid))
        conn.close()

    def title_of(self, sid: str) -> str:
        conn = sqlite3.connect(self.store)
        row = conn.execute("SELECT title FROM local_runtime_sessions WHERE session_id = ?", (sid,)).fetchone()
        conn.close()
        return str(row[0] or "")

    # ---- the chat and the report ------------------------------------------------------------

    def start(self, sid: str, at: float | None = None) -> str:
        """The chat's own start:  the MiniMax row's hook output is plain text (the context the model reads)."""
        return self.run_hook(
            PM.SPEC,
            {"hook_event_name": "SessionStart", "session_id": sid, "source": "startup"},
            now=self.now if at is None else at,
        )

    def note(self, sid: str) -> dict:
        return self.note_of(PM.SEAT, sid)

    def note_of(self, seat: str, sid: str) -> dict:
        with open(PL.note_path(self.env(), seat, sid), encoding="utf-8") as fh:
            return json.load(fh)

    def report(self, at: float | None = None) -> dict:
        """The gone report the host's hooks make:  the chats the platform says are gone, and what the assigner did."""
        return PL.report_gone(
            PM.SPEC, self.env(), PM.SEAT, "mac", now=self.now if at is None else at, force=True
        )

    # ---- the retire -------------------------------------------------------------------------

    def test_a_retired_chat_holds_no_letter_any_more(self) -> None:
        self.add("m-0001", title="Fix Login")
        self.start("m-0001")
        note = self.note("m-0001")
        self.assertTrue(PL.lettered(note))
        label = note["label"]

        self.archive("m-0001")
        done = self.report()
        self.assertEqual([row["session_id"] for row in done["gone"]], ["m-0001"])

        note = self.note("m-0001")
        self.assertFalse(PL.lettered(note))  # the chat holds no letter
        self.assertEqual(note["state"], "closed")  # the state a closed registration carries
        self.assertEqual(note["label"], "")  # the letter itself is gone
        self.assertIn(label, note["labels"])  # the history of the letters it held is kept
        self.assertIn("gone_at", note)  # and the mark that says it was reported gone

    def test_the_title_of_a_retired_chat_keeps_its_letter(self) -> None:
        # The title is the desired end state as it is (owner ruling AFC-1018, December 17, 2026):  nothing is
        # written to it,  and the note keeps the lettered title the chat last showed.
        self.add("m-0002", title="Fix Login")
        self.start("m-0002")
        label = self.note("m-0002")["label"]
        shown = self.note("m-0002")["shown"]
        self.assertEqual(self.title_of("m-0002"), "%sFix Login" % lead(label))
        self.assertEqual(shown, "%sFix Login" % lead(label))

        self.archive("m-0002")
        self.report()
        self.assertEqual(self.title_of("m-0002"), "%sFix Login" % lead(label))
        note = self.note("m-0002")
        self.assertFalse(PL.lettered(note))
        self.assertEqual((note["state"], note["label"]), ("closed", ""))
        self.assertIn(label, note["labels"])  # the history of the letters it held is kept
        self.assertEqual(note["generation"], 1)  # and the generation it showed
        self.assertEqual((note["shown"], note["want"]), (shown, shown))
        self.assertNotIn("title_pending", note)  # nothing is owed on the title
        self.assertFalse(note.get("pending"))

    def test_a_title_a_person_chose_is_left_alone(self) -> None:
        self.add("m-0003", title="Fix Login")
        self.start("m-0003")
        label = self.note("m-0003")["label"]
        self.name("m-0003", "My Own Name")  # a person named the chat

        self.archive("m-0003")
        self.report()
        self.assertEqual(self.title_of("m-0003"), "My Own Name")  # their words stay
        self.assertFalse(PL.lettered(self.note("m-0003")))  # the letter is released all the same

    def test_a_title_a_person_chose_that_carries_a_letter_is_left_alone(self) -> None:
        self.add("m-0004", title="Fix Login")
        self.start("m-0004")
        label = self.note("m-0004")["label"]
        self.name("m-0004", "%sMy Own Name" % lead(label))  # a person named the chat, with a letter in it

        self.archive("m-0004")
        self.report()
        self.assertEqual(self.title_of("m-0004"), "%sMy Own Name" % lead(label))  # their words stay
        self.assertFalse(PL.lettered(self.note("m-0004")))  # the letter is released all the same

    def test_an_archived_chat_is_retired_without_waiting_for_the_quiet_floor(self) -> None:
        # The chat's hook ran five minutes ago, so it is not quiet:  the platform says it is archived, and an
        # archived chat is gone for good whatever its quiet time is.
        self.add("m-0005", title="Fix Login")
        self.start("m-0005", at=self.now - 300)
        label = self.note("m-0005")["label"]
        self.assertEqual(self.title_of("m-0005"), "%sFix Login" % lead(label))

        self.archive("m-0005")
        done = self.report()
        self.assertEqual([row["session_id"] for row in done["gone"]], ["m-0005"])
        self.assertFalse(PL.lettered(self.note("m-0005")))
        self.assertEqual(self.title_of("m-0005"), "%sFix Login" % lead(label))  # and the title keeps its letter

    def test_a_merely_quiet_chat_that_was_not_archived_is_not_retired(self) -> None:
        # Quiet is not proof of gone (owner ruling AFC-1018, December 17, 2026:  an idle chat keeps its letter pair
        # and generation):  the platform does not say this chat is archived, so it is not reported, it keeps its
        # letter, and its title keeps the letter it carries, however long it has been quiet.
        self.add("m-0006", title="Fix Login")
        self.start("m-0006", at=self.now - 7200)
        label = self.note("m-0006")["label"]
        before = self.note("m-0006")

        done = self.report()
        self.assertEqual(done["gone"], [])
        self.assertEqual(done["retired"], [])  # nothing was retired locally either
        note = self.note("m-0006")
        self.assertEqual(note, before)  # the note is left exactly as it was
        self.assertTrue(PL.lettered(note))
        self.assertEqual(note["label"], label)
        self.assertEqual(self.title_of("m-0006"), "%sFix Login" % lead(label))

        # A week quiet changes nothing:  no quiet time makes a chat gone.
        self.add("m-0026", title="Fix Signup")
        self.start("m-0026", at=self.now - 7 * 86400)
        week = self.note("m-0026")["label"]
        done = PL.report_gone(PM.SPEC, self.env(), PM.SEAT, "mac", now=self.now, force=True)
        self.assertEqual((done["gone"], done["retired"]), ([], []))
        self.assertEqual(self.note("m-0026")["label"], week)
        self.assertEqual(self.title_of("m-0026"), "%sFix Signup" % lead(week))

    def test_a_retired_note_from_the_old_days_is_never_reported_again(self) -> None:
        # A note left from the old days (state closed, no label, the letters it held and its generation kept) is a
        # retired chat:  the assigner freed its letter when it closed the row, so it is not named again, however
        # long the chat has been idle and though the platform now says it is archived (AFC-1018).
        self.add("m-0027", title="Fix Login")
        self.start("m-0027")
        label = self.note("m-0027")["label"]
        self.archive("m-0027")
        path = PL.note_path(self.env(), PM.SEAT, "m-0027")
        with open(path, encoding="utf-8") as fh:
            note = json.load(fh)
        note.update(state="closed", label="", labels=[label], generation=1, gone_at=self.now - 86400)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(note, fh, sort_keys=True)
        before = self.note("m-0027")
        self.assertEqual(PL.retired_prefix(before), lead(label))  # it is a retired chat's note

        done = self.report()
        self.assertEqual((done["gone"], done["retired"]), ([], []))  # neither reported nor touched
        self.assertEqual(self.note("m-0027"), before)
        self.assertEqual(self.title_of("m-0027"), "%sFix Login" % lead(label))  # the title keeps its letter

    def test_a_retired_chat_is_not_offered_to_the_repair_pass(self) -> None:
        # The pass replays the start of a chat that shows no letter, and a replay would register the chat again:
        # an archived chat must not be lettered once more.
        self.add("m-0007", title="Fix Login", kind="task")
        self.start("m-0007")
        self.archive("m-0007")
        self.report()
        self.assertFalse(PL.lettered(self.note("m-0007")))
        self.assertNotIn("m-0007", PM.minimax_unlettered_sessions(self.env()))

    def test_a_retired_chat_that_is_alive_after_all_takes_a_letter_once_more(self) -> None:
        # The chat was reported gone and is alive after all:  its next prompt asks the assigner again, and it
        # holds a letter once more.
        self.add("m-0008", title="Fix Login")
        self.start("m-0008")
        self.archive("m-0008")
        self.report()
        self.assertFalse(PL.lettered(self.note("m-0008")))

        out = self.run_hook(
            PM.SPEC,
            {"hook_event_name": "UserPromptSubmit", "session_id": "m-0008", "prompt": "go on"},
            now=self.now + 60,
        )
        note = self.note("m-0008")
        self.assertTrue(PL.lettered(note))
        self.assertNotIn("gone_at", note)
        self.assertEqual(self.title_of("m-0008"), "%sFix Login" % lead(note["label"]))
        self.assertIn('"@**MiniMax** %s"' % note["label"], out)


    def test_a_note_the_old_retire_path_left_behind_is_retired_without_a_report(self) -> None:
        # The shape the retire path used to leave:  the chat was reported gone, and its note still holds the letter
        # the assigner has already freed.  It is retired here, and no report is made for it again.
        self.add("m-0009", title="Fix Login")
        self.start("m-0009")
        label = self.note("m-0009")["label"]
        path = PL.note_path(self.env(), PM.SEAT, "m-0009")
        with open(path, encoding="utf-8") as fh:
            note = json.load(fh)
        note["gone_at"] = self.now  # the old path marked the chat and left the letter in place
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(note, fh)

        done = self.report()
        self.assertEqual(done["gone"], [])  # the platform says nothing about this chat
        self.assertIn("m-0009", done["retired"])  # and the note is retired all the same
        note = self.note("m-0009")
        self.assertFalse(PL.lettered(note))
        self.assertEqual(note["label"], "")
        self.assertIn(label, note["labels"])
        self.assertEqual(self.title_of("m-0009"), "%sFix Login" % lead(label))  # and the title keeps its letter

    def owe_title(self, sid: str) -> None:
        """Leave the note the way the old retire path did when the platform would not take the title:  the chat is
        retired,  and the mark says the title still owes a write."""
        label = self.note(sid)["label"]
        path = PL.note_path(self.env(), PM.SEAT, sid)
        with open(path, encoding="utf-8") as fh:
            note = json.load(fh)
        note.update(state="closed", label="", labels=[label], title_pending=True, gone_at=self.now)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(note, fh, sort_keys=True)

    def test_a_store_that_takes_no_writes_still_releases_the_letter(self) -> None:
        # Nothing is written to the title when a chat is retired (AFC-1018), so a platform that takes no writes
        # changes nothing:  the letter is released,  no title is owed,  and the title keeps its letter.
        self.add("m-0010", title="Fix Login")
        self.start("m-0010")
        label = self.note("m-0010")["label"]
        self.archive("m-0010")

        os.chmod(self.store, 0o444)  # the store takes no writes
        try:
            self.report()
        finally:
            os.chmod(self.store, 0o644)
        note = self.note("m-0010")
        self.assertFalse(PL.lettered(note))  # the letter is released
        self.assertNotIn("title_pending", note)  # and nothing is owed on the title
        self.assertEqual(self.title_of("m-0010"), "%sFix Login" % lead(label))

    def test_a_mark_the_old_retire_path_left_is_settled_and_nothing_is_written_to_the_title(self) -> None:
        # A note that still carries the mark of a title write the old retire path owed is settled before anything
        # else when the chat comes back:  the mark is cleared,  the letter stays released,  and the title is not
        # written at all (AFC-1018).
        self.add("m-0025", title="Fix Login")
        self.start("m-0025")
        label = self.note("m-0025")["label"]
        self.owe_title("m-0025")

        # A compact start registers nothing,  so the note it leaves is the settling alone.
        self.run_hook(
            PM.SPEC,
            {"hook_event_name": "SessionStart", "session_id": "m-0025", "source": "compact"},
            now=self.now + 60,
        )
        note = self.note("m-0025")
        self.assertNotIn("title_pending", note)  # the mark is settled
        self.assertEqual((note["state"], note["label"]), ("closed", ""))
        self.assertFalse(note.get("pending"))
        self.assertEqual(self.title_of("m-0025"), "%sFix Login" % lead(label))  # the title was not written

    def test_a_lettered_archive_beyond_the_newest_notes_still_reaches_the_adapter(self) -> None:
        # The archive path asks the adapter about every lettered chat of this host, so a chat that is not among the
        # newest notes is still offered and its letter is freed.
        self.add("m-0011", title="Fix Login")
        self.start("m-0011")
        self.add("m-0012", title="Fix Signup")
        self.start("m-0012")
        self.archive("m-0011")
        self.archive("m-0012")

        with mock.patch.object(PL, "GONE_SCAN_NOTES", 1):  # the quiet path reads only the newest note
            done = self.report()
        self.assertEqual(sorted(row["session_id"] for row in done["gone"]), ["m-0011", "m-0012"])
        self.assertFalse(PL.lettered(self.note("m-0011")))
        self.assertFalse(PL.lettered(self.note("m-0012")))

    def test_a_chat_that_runs_after_the_scan_is_not_retired(self) -> None:
        # The note the old retire path left behind is only retired when it is still the note the scan saw:  a chat
        # that ran in between is in use, not gone.
        self.add("m-0013", title="Fix Login")
        self.start("m-0013")
        path = PL.note_path(self.env(), PM.SEAT, "m-0013")
        with open(path, encoding="utf-8") as fh:
            note = json.load(fh)
        note["gone_at"] = self.now
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(note, fh)

        real = PL._lettered_chats

        def scan_then_use(env, seat, platform, where, now, **kwargs):
            rows = real(env, seat, platform, where, now, **kwargs)
            self.start("m-0013", at=self.now + 1)  # the chat runs between the scan and the read
            return rows

        with mock.patch.object(PL, "_lettered_chats", scan_then_use):
            done = self.report()
        self.assertNotIn("m-0013", done["retired"])  # so it is not retired
        self.assertTrue(PL.lettered(self.note("m-0013")))  # and it keeps its letter

    def test_a_title_a_person_chose_leaves_no_pending_title(self) -> None:
        # The writer refuses a title a person chose for ever, so nothing is left pending:  the mark would ask for a
        # write that can never succeed.
        self.add("m-0014", title="Fix Login")
        self.start("m-0014")
        self.name("m-0014", "My Own Name")
        self.archive("m-0014")

        self.report()
        note = self.note("m-0014")
        self.assertFalse(PL.lettered(note))
        self.assertNotIn("title_pending", note)

    def test_the_retired_list_is_answered_on_the_stamp_failure_path(self) -> None:
        self.add("m-0015", title="Fix Login")
        self.start("m-0015")
        with mock.patch.object(PL, "_save_json", lambda path, data: False):  # the stamp cannot be written
            done = self.report()
        self.assertIn("retired", done)
        self.assertEqual(done["retired"], [])

    def test_the_notes_are_scanned_once_and_the_adapter_call_is_bounded(self) -> None:
        self.add("m-0016", title="Fix Login")
        self.start("m-0016")
        self.add("m-0017", title="Fix Signup")
        self.start("m-0017")
        self.archive("m-0016")
        self.archive("m-0017")

        calls = []
        real = PL._lettered_chats

        def counting(*args, **kwargs):
            calls.append(1)
            return real(*args, **kwargs)

        with mock.patch.object(PL, "_lettered_chats", counting), mock.patch.object(PL, "GONE_REPORT_IDS", 1):
            done = self.report()
        # One pass:  the report, the notes an earlier path left behind and the owed titles all come from it.
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(done["gone"]), 1)  # and the adapter is asked about a bounded number of chats

    def test_a_mark_the_old_retire_path_left_is_settled_by_the_sweep(self) -> None:
        # The mark says a title write is still owed, the way the old retire path left it.  The next sweep of the host
        # settles it:  the mark is cleared and nothing is written to the title, which keeps its letter (AFC-1018).
        self.add("m-0018", title="Fix Login")
        self.start("m-0018")
        label = self.note("m-0018")["label"]
        self.owe_title("m-0018")

        done = self.report()  # a sweep of the host, with no chat of its own
        self.assertIn("m-0018", done["retired"])  # the callers read this list
        note = self.note("m-0018")
        self.assertNotIn("title_pending", note)  # the mark is settled
        self.assertEqual(self.title_of("m-0018"), "%sFix Login" % lead(label))  # and the title keeps its letter

    def test_the_history_of_the_letters_a_chat_held_is_kept_whole(self) -> None:
        # The note of a closed registration is the audit record of what the chat held, so nothing of it is dropped:
        # a chat that cycled through more letters than the register keeps elsewhere keeps them all here.
        self.add("m-0019", title="Fix Login")
        self.start("m-0019")
        path = PL.note_path(self.env(), PM.SEAT, "m-0019")
        with open(path, encoding="utf-8") as fh:
            note = json.load(fh)
        history = ["AA", "BB", "CC", "DD", "EE", "FF", "GG", "HH", "II", "JJ"]
        note["labels"] = history
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(note, fh)

        self.archive("m-0019")
        self.report()
        note = self.note("m-0019")
        for held in history:
            self.assertIn(held, note["labels"])  # every letter the chat held is still in the record
        self.assertIn(note["label"] if note["label"] else history[0], note["labels"])

    def test_a_note_retired_with_a_zero_timestamp_asks_the_assigner_again(self) -> None:
        # A note that was retired carries the mark of the retirement, and a mark of zero is a mark:  the chat is
        # alive after all, so it asks the assigner again the way any alive chat does.
        self.add("m-0020", title="Fix Login")
        self.start("m-0020")
        path = PL.note_path(self.env(), PM.SEAT, "m-0020")
        with open(path, encoding="utf-8") as fh:
            note = json.load(fh)
        note["state"] = "closed"
        note["label"] = ""
        note["labels"] = [note.get("labels", ["AA"])[0]]
        note["gone_at"] = 0
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(note, fh)

        self.run_hook(
            PM.SPEC,
            {"hook_event_name": "UserPromptSubmit", "session_id": "m-0020", "prompt": "go on"},
            now=self.now + 60,
        )
        note = self.note("m-0020")
        self.assertTrue(PL.lettered(note))  # the chat asked again and holds a letter once more
        self.assertEqual(self.title_of("m-0020"), "%sFix Login" % lead(note["label"]))


    def test_the_retire_batch_of_a_sweep_is_bounded(self) -> None:
        # A sweep retires a bounded number of the notes an earlier path left behind, and the rest wait for the next
        # sweep, so a backlog never holds the hook path.
        for sid in ("m-0021", "m-0022"):
            self.add(sid, title="Fix Login")
            self.start(sid)
        # Both notes are marked after both chats have started, because a start makes a sweep of its own.
        for sid in ("m-0021", "m-0022"):
            path = PL.note_path(self.env(), PM.SEAT, sid)
            with open(path, encoding="utf-8") as fh:
                note = json.load(fh)
            note["gone_at"] = self.now
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(note, fh)

        with mock.patch.object(PL, "GONE_REPORT_IDS", 1):
            done = self.report()
            self.assertEqual(len(done["retired"]), 1)  # one of the two is retired in this sweep
            done = self.report()
            self.assertEqual(len(done["retired"]), 1)  # and the other waits for the next one
        self.assertFalse(PL.lettered(self.note("m-0021")))
        self.assertFalse(PL.lettered(self.note("m-0022")))


    def test_a_backlog_of_owed_marks_cannot_starve_the_release_of_a_letter(self) -> None:
        # One sweep settles two classes of note:  the ones that still hold a letter the assigner freed, and the
        # ones whose title write the old retire path left owed.  Each class has its own bound, so a backlog of
        # marks cannot hold a letter back.
        self.add("m-0023", title="Fix Login")
        self.start("m-0023")
        label = self.note("m-0023")["label"]
        self.add("m-0024", title="Fix Signup")
        self.start("m-0024")
        # Both notes are marked after both chats have started, because a start makes a sweep of its own.
        path = PL.note_path(self.env(), PM.SEAT, "m-0023")
        with open(path, encoding="utf-8") as fh:
            note = json.load(fh)
        note["gone_at"] = self.now  # reported gone, and the letter is still in place
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(note, fh)
        path = PL.note_path(self.env(), PM.SEAT, "m-0024")
        with open(path, encoding="utf-8") as fh:
            note = json.load(fh)
        owed = self.note("m-0024")["label"]
        note.update(state="closed", label="", gone_at=self.now, title_pending=True,
                    labels=[owed], shown="%sFix Signup" % lead(owed))
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(note, fh)

        with mock.patch.object(PL, "GONE_REPORT_IDS", 1):
            done = self.report()
        self.assertIn("m-0023", done["retired"])  # the letter is released all the same
        self.assertIn("m-0024", done["retired"])  # and the owed mark of the other class is settled with it
        self.assertFalse(PL.lettered(self.note("m-0023")))
        self.assertEqual(self.title_of("m-0023"), "%sFix Login" % lead(label))  # and the title keeps its letter
        self.assertNotIn("title_pending", self.note("m-0024"))  # the mark is cleared
        self.assertEqual(self.title_of("m-0024"), "%sFix Signup" % lead(owed))  # and nothing was written


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
