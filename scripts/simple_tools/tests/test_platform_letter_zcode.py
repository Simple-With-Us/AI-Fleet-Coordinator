"""The ZCode adapter of `platform-letter` (OPS-1048): Operator session letters and "XX.1.M: Title" names for ZCode
chats on the server, the Mac and the AWS Windows host (AFC-1068).  ZCode's own store is a temporary SQLite file
shaped like the real `~/.zcode/cli/db/db.sqlite` (`session`), the registry is a temporary one in the double (pair)
letter space, and the hook config is a temporary `~/.zcode/cli/config.json` that already carries another tool's
hooks.  No test depends on which pair the registry hands out first, only on its being a pair, and on the child
landing after its parent in the parent's row.  A Windows host is shaped by its environment (`OS=Windows_NT`,
`USERPROFILE`), so those tests run on any test host."""

from __future__ import annotations

import dataclasses
import importlib
import io
import json
import os
import sqlite3
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from simple_tools import listener_api as API
from simple_tools import listener_registry as RG
from simple_tools import operator_registry as OR
from simple_tools import platform_letter as PL
from simple_tools import platform_letter_zcode as Z
from simple_tools.tests.registry_fake import FakeRegistry


def lead(label: str, generation: int = 1, location: str = 'mac') -> str:
    """The prefix a lettered title carries (AFC-974):  the pair, the generation and the host code."""
    return PL.label_prefix(label, generation, location)

PAIR = r"^[A-Z]{2}$"

SESSION_DDL = (
    "CREATE TABLE session ("
    " id text primary key,"
    " project_id text not null default '',"
    " parent_id text,"
    " slug text not null default '',"
    " directory text not null default '',"
    " title text not null default '',"
    " time_created integer not null default 0,"
    " time_updated integer not null default 0,"
    " task_type text not null default 'interactive',"
    " title_source text not null default 'first_input',"
    " time_title_updated integer,"
    " time_archived integer,"
    " time_deleted integer)"
)


def sess(n: int) -> str:
    return "sess_%010d-0000-0000-0000-000000000000" % n


class Base(unittest.TestCase):
    """A home with a ZCode store, and the Operator's registry under the state folder."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = os.path.join(self.tmp.name, "home")
        self.state = os.path.join(self.tmp.name, "state")
        os.makedirs(os.path.join(self.home, ".zcode", "cli", "db"))
        self.store = os.path.join(self.home, ".zcode", "cli", "db", "db.sqlite")
        conn = sqlite3.connect(self.store)
        with conn:
            conn.execute(SESSION_DDL)
        conn.close()
        # The one assigner:  the registry API, served in process over a temporary store.
        self.assigner = FakeRegistry(os.path.join(self.tmp.name, "assigner"))
        if getattr(self, "FAKE", True):
            self.assigner.install()
            self.addCleanup(self.assigner.uninstall)
        self.db = self.assigner.db

    def env(self, **extra: str) -> dict[str, str]:
        env = {"HOME": self.home, "SIMPLE_TOOLS_STATE_DIR": self.state, **(self.assigner.env() if getattr(self, "FAKE", True) else {})}
        env.update(extra)
        return env

    def add_session(self, sid: str, *, parent: str = "", task: str = "interactive",
                    title: str = "", title_source: str = "first_input",
                    age: float = 3600.0) -> None:
        stamp = int((time.time() - age) * 1000)
        conn = sqlite3.connect(self.store)
        with conn:
            conn.execute(
                "INSERT INTO session (id, parent_id, task_type, title, title_source, directory,"
                " time_created, time_updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (sid, parent or None, task, title, title_source, "/tmp/work", stamp, stamp),
            )
        conn.close()

    def run_hook(self, payload: dict, *, location: str = "mac", now: float | None = None,
                 env: dict | None = None) -> tuple[int, str]:
        out = io.StringIO()
        code = PL.hook(
            Z.SPEC,
            env if env is not None else self.env(),
            io.StringIO(json.dumps(payload)),
            out,
            location_flag=location,
            now=time.time() if now is None else now,
        )
        return code, out.getvalue()

    def rows(self) -> list[tuple]:
        conn = sqlite3.connect(self.store)
        rows = conn.execute(
            "SELECT id, title, title_source FROM session ORDER BY id"
        ).fetchall()
        conn.close()
        return rows

    def registry(self) -> OR.SessionRegistry:
        """A handle on the fake registry that closes before the temporary folder goes.

        A handle left open keeps its file in use on Windows, so the folder's own cleanup fails after a test whose
        body passed.  Every handle this file opens comes from here;  the cleanups run last in, first out, so each
        one closes before the folder's."""
        handle = OR.SessionRegistry(self.db)
        self.addCleanup(handle.close_db)
        return handle


class Spec(Base):
    def test_spec_fields(self) -> None:
        spec = PL.load_spec("zcode")
        self.assertIs(spec, Z.SPEC)
        self.assertEqual(spec.platform, "zcode")
        self.assertEqual(spec.seat_for({}, self.env()), "ZC")
        self.assertEqual(spec.display, "ZCode")
        # every location the shared client opens, the intermittent AWS host included (AFC-1068)
        self.assertEqual(spec.locations, PL.LOCATIONS)
        self.assertEqual(set(spec.locations), set(PL.HOST_CODES) - {"cloud"})
        self.assertEqual(spec.events["SessionStart"], "start")
        self.assertEqual(spec.events["UserPromptSubmit"], "prompt")
        self.assertEqual(spec.events["Stop"], "turn")
        self.assertEqual(spec.close_reasons, ())
        self.assertIn("Stop", spec.quiet_events)
        self.assertIs(spec.unlettered_sessions, Z.zcode_unlettered_sessions)
        self.assertIs(spec.child_sessions, Z.zcode_child_sessions)
        self.assertIs(spec.title_advice, Z.zcode_title_advice)


class Accessors(Base):
    def test_parent_kind_titles_from_store(self) -> None:
        parent, child = sess(1), sess(2)
        self.add_session(parent, title="Mutex semantics")
        self.add_session(child, parent=parent, task="subagent_child", title="Search breadth")
        payload = {"session_id": child, "hook_event_name": "SessionStart"}
        self.assertEqual(Z.zcode_parent(payload, self.env()), parent)
        self.assertEqual(Z.zcode_kind(payload, self.env()), "subagent")
        self.assertEqual(Z.zcode_stored_title(payload, self.env()), "Search breadth")
        self.assertEqual(
            Z.zcode_kind({"session_id": parent, "hook_event_name": "SessionStart"}, self.env()),
            "chat",
        )

    def test_unknown_session_is_a_chat_without_parent(self) -> None:
        payload = {"session_id": sess(99), "hook_event_name": "SessionStart"}
        self.assertEqual(Z.zcode_kind(payload, self.env()), "chat")
        self.assertEqual(Z.zcode_parent(payload, self.env()), "")

    def test_payload_title_wins_over_store(self) -> None:
        sid = sess(3)
        self.add_session(sid, title="from store")
        payload = {"session_id": sid, "title": "from payload"}
        self.assertEqual(Z.zcode_current_title(payload, self.env()), "from payload")
        self.assertEqual(Z.zcode_current_title({"session_id": sid}, self.env()), "from store")

    def test_chat_payload_carries_start_shape(self) -> None:
        payload = Z.zcode_chat_payload(sess(4))
        self.assertEqual(payload["hook_event_name"], "SessionStart")
        self.assertEqual(payload["session_id"], sess(4))
        self.assertEqual(payload["source"], "startup")


class HookFlow(Base):
    def test_start_registers_a_pair_and_takes_a_letter(self) -> None:
        sid = sess(10)
        self.add_session(sid, title="Fix the wake path")
        code, out = self.run_hook(
            {"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"}
        )
        self.assertEqual(code, 0)
        registry = self.registry()
        record = registry.lookup("zcode", "mac", "default", sid)
        self.assertTrue(record)
        self.assertRegex(record["label"], PAIR)
        self.assertEqual(record["seat"], "ZC")

    def test_child_takes_the_pair_after_its_parent(self) -> None:
        parent, child = sess(11), sess(12)
        self.add_session(parent, title="Parent work")
        self.add_session(child, parent=parent, task="subagent_child", title="Search the repo")
        self.run_hook(
            {"session_id": parent, "hook_event_name": "SessionStart", "source": "startup"}
        )
        self.run_hook(
            {"session_id": child, "hook_event_name": "SessionStart", "source": "startup"}
        )
        registry = self.registry()
        mom = registry.lookup("zcode", "mac", "default", parent)
        kid = registry.lookup("zcode", "mac", "default", child)
        row = "ABCDEFGHIJKLMNOPQRSTUVWXYZ".index(mom["label"][0])
        self.assertRegex(mom["label"], PAIR)
        self.assertEqual(mom["label"], mom["label"][0] * 2)  # a main chat takes a doubled pair
        self.assertEqual(kid["label"][0], mom["label"][0])  # the child sits in the parent's row
        self.assertNotEqual(kid["label"], mom["label"])
        self.assertEqual(kid["label"], "%s%s" % (mom["label"][0], "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[row + 1]))

    def test_stop_touches_and_never_closes(self) -> None:
        sid = sess(13)
        self.add_session(sid, title="Long chat")
        self.run_hook(
            {"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"}
        )
        code, out = self.run_hook({"session_id": sid, "hook_event_name": "Stop"})
        self.assertEqual(code, 0)
        registry = self.registry()
        record = registry.lookup("zcode", "mac", "default", sid)
        self.assertTrue(record)  # a live label after Stop: the registration was not closed

    def test_off_switch_and_launcher_take_no_letter(self) -> None:
        sid = sess(14)
        self.add_session(sid)
        self.run_hook(
            {"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"},
            env=self.env(SESSION_LETTER="0"),
        )
        registry = self.registry()
        self.assertIsNone(registry.lookup("zcode", "mac", "default", sid))

    def test_hook_never_fails_the_chat(self) -> None:
        code, out = self.run_hook({"hook_event_name": "SessionStart", "session_id": "not-a-session"})
        self.assertEqual(code, 0)


class ChildEnrollment(Base):
    """A lettered parent's own turn end enrolls the sub-agent children the store names for it:  ZCode runs no
    hook inside a sub-agent session, so the parent's Stop pass is the only start a child ever gets.  Every
    store this class touches is the fixture's temporary one;  the live store is never opened for writing."""

    def note(self, sid: str) -> dict:
        with open(os.path.join(self.state, "ZC", "letters", sid + ".json")) as fh:
            return json.load(fh)

    def child_labels(self, sids: list[str]) -> dict[str, str | None]:
        registry = self.registry()
        return {sid: (registry.lookup("zcode", "mac", "default", sid) or {}).get("label") for sid in sids}

    def test_a_parents_stop_enrolls_its_child_in_the_parents_row(self) -> None:
        parent, child = sess(70), sess(71)
        self.add_session(parent, title="Search the store")
        self.add_session(child, parent=parent, task="subagent_child", title="Find the wake path")
        self.run_hook({"session_id": parent, "hook_event_name": "SessionStart", "source": "startup"})
        code, _ = self.run_hook({"session_id": parent, "hook_event_name": "Stop"})
        self.assertEqual(code, 0)
        registry = self.registry()
        mom = registry.lookup("zcode", "mac", "default", parent)
        kid = registry.lookup("zcode", "mac", "default", child)
        self.assertTrue(kid)
        self.assertEqual(kid["label"][0], mom["label"][0])  # the child sits in the parent's row
        self.assertNotEqual(kid["label"], mom["label"])
        rows = dict((r[0], (r[1], r[2])) for r in self.rows())
        self.assertEqual(rows[child], ("%sFind the wake path" % lead(kid["label"]), "custom"))

    def test_a_selection_side_chat_is_enrolled_and_titled_like_a_child(self) -> None:
        parent, side = sess(78), sess(79)
        self.add_session(parent, title="Primary work")
        self.add_session(side, parent=parent, task="selection_side_chat", title="Selection side chat")
        self.run_hook({"session_id": parent, "hook_event_name": "SessionStart", "source": "startup"})
        code, _ = self.run_hook({"session_id": parent, "hook_event_name": "Stop"})
        self.assertEqual(code, 0)
        registry = self.registry()
        mom = registry.lookup("zcode", "mac", "default", parent)
        kid = registry.lookup("zcode", "mac", "default", side)
        self.assertTrue(kid)
        self.assertEqual(kid["label"][0], mom["label"][0])  # the side chat sits in the parent's row
        rows = dict((r[0], (r[1], r[2])) for r in self.rows())
        self.assertEqual(rows[side], ("%sSelection side chat" % lead(kid["label"]), "custom"))

    def test_a_letterless_parent_enrolls_nothing(self) -> None:
        parent, child = sess(72), sess(73)
        self.add_session(parent, title="Parent work")
        self.add_session(child, parent=parent, task="subagent_child", title="Child work")
        code, _ = self.run_hook({"session_id": parent, "hook_event_name": "Stop"})
        self.assertEqual(code, 0)
        registry = self.registry()
        self.assertIsNone(registry.lookup("zcode", "mac", "default", parent))
        self.assertIsNone(registry.lookup("zcode", "mac", "default", child))

    def test_a_letter_that_comes_at_the_turn_end_enrolls_the_children_too(self) -> None:
        parent, child = sess(74), sess(75)
        self.add_session(parent, title="Late letter")
        self.add_session(child, parent=parent, task="subagent_child", title="Child work")
        down = self.env()
        down.pop("SIMPLE_TOOLS_OPERATOR_REGISTRY_URL", None)
        t0 = time.time()
        self.run_hook(
            {"session_id": parent, "hook_event_name": "SessionStart", "source": "startup"},
            env=down, now=t0,
        )
        self.assertIsNone(self.registry().lookup("zcode", "mac", "default", child))
        code, _ = self.run_hook({"session_id": parent, "hook_event_name": "Stop"},
                                now=t0 + PL.RETRY_SECONDS + 1)
        self.assertEqual(code, 0)
        kid = self.registry().lookup("zcode", "mac", "default", child)
        self.assertTrue(kid)
        self.assertTrue(self.note(child).get("label"))

    def test_a_lettered_child_is_not_replayed_every_turn(self) -> None:
        parent, child = sess(76), sess(77)
        self.add_session(parent, title="Steady work")
        self.add_session(child, parent=parent, task="subagent_child", title="Child work")
        self.run_hook({"session_id": parent, "hook_event_name": "SessionStart", "source": "startup"})
        self.run_hook({"session_id": parent, "hook_event_name": "Stop"}, now=time.time() + 1)
        before = self.note(child)
        self.assertTrue(before.get("label"))
        self.run_hook({"session_id": parent, "hook_event_name": "Stop"}, now=time.time() + 61)
        self.assertEqual(self.note(child), before)  # one note read, no replay, no new write

    def test_a_refused_child_is_logged_and_not_retried_in_a_storm(self) -> None:
        parent = sess(78)
        self.add_session(parent, title="Row fill")
        self.run_hook({"session_id": parent, "hook_event_name": "SessionStart", "source": "startup"})
        for i in range(25):  # the parent's row holds exactly 25 child pairs
            sid = sess(200 + i)
            self.add_session(sid, parent=parent, task="subagent_child",
                             title="Child %02d" % i, age=7200 + i)
            self.run_hook({"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"})
        extra = sess(300)
        self.add_session(extra, parent=parent, task="subagent_child", title="Overflow")
        t0 = time.time()
        code, _ = self.run_hook({"session_id": parent, "hook_event_name": "Stop"}, now=t0)
        self.assertEqual(code, 0)  # the refusal never fails the parent's chat
        note = self.note(extra)
        self.assertEqual(note.get("state"), "failed")
        # The assigner's row-full refusal reaches the client as the shared exhausted-refusal text
        # (the parent's row is full, which the client words as the pairs being live).
        self.assertIn("main-chat pairs", str(note.get("error") or ""))
        self.assertIn(PL.REFUSED_TAIL, str(note.get("error") or ""))
        self.assertIsNone(self.registry().lookup("zcode", "mac", "default", extra))
        self.run_hook({"session_id": parent, "hook_event_name": "Stop"}, now=t0 + 60)
        self.assertEqual(self.note(extra), note)  # inside the retry window:  not asked again

    def test_the_pass_bounds_itself_per_turn_end(self) -> None:
        parent = sess(79)
        children = [sess(310 + i) for i in range(9)]
        self.add_session(parent, title="Many children")
        for i, sid in enumerate(children):
            self.add_session(sid, parent=parent, task="subagent_child",
                             title="Child %02d" % i, age=7200 + i)
        self.run_hook({"session_id": parent, "hook_event_name": "SessionStart", "source": "startup"})
        self.run_hook({"session_id": parent, "hook_event_name": "Stop"}, now=time.time() + 1)
        first = [sid for sid, label in self.child_labels(children).items() if label]
        self.assertEqual(len(first), PL.CHILD_ENROLL_MAX)
        self.run_hook({"session_id": parent, "hook_event_name": "Stop"}, now=time.time() + 61)
        self.assertEqual(len([sid for sid, label in self.child_labels(children).items() if label]),
                         len(children))

    def test_grandchildren_wait_for_their_own_parents_pass(self) -> None:
        parent, child, grand = sess(80), sess(81), sess(82)
        self.add_session(parent, title="Top work")
        self.add_session(child, parent=parent, task="subagent_child", title="Child work")
        self.add_session(grand, parent=child, task="subagent_child", title="Grandchild work")
        self.run_hook({"session_id": parent, "hook_event_name": "SessionStart", "source": "startup"})
        self.run_hook({"session_id": parent, "hook_event_name": "Stop"}, now=time.time() + 1)
        registry = self.registry()
        self.assertTrue(registry.lookup("zcode", "mac", "default", child))
        self.assertIsNone(registry.lookup("zcode", "mac", "default", grand))

    def test_an_unreadable_child_note_does_not_stop_the_pass(self) -> None:
        parent, corrupt, healthy = sess(100), sess(101), sess(102)
        self.add_session(parent, title="Two children")
        self.add_session(corrupt, parent=parent, task="subagent_child",
                         title="Corrupt note", age=7200)
        self.add_session(healthy, parent=parent, task="subagent_child",
                         title="Healthy child", age=7100)
        self.run_hook({"session_id": parent, "hook_event_name": "SessionStart", "source": "startup"})
        with open(os.path.join(self.state, "ZC", "letters", corrupt + ".json"), "w") as fh:
            fh.write("{ not json")  # a note no reader can parse:  one child's problem
        code, _ = self.run_hook({"session_id": parent, "hook_event_name": "Stop"})
        self.assertEqual(code, 0)  # the corrupt note neither fails the hook nor starves the sibling
        registry = self.registry()
        # A note no reader can parse holds nothing, so the child is treated as one that never had
        # a note:  its start is replayed, it takes a letter, and a fresh note replaces the corrupt
        # file.  The failure stays inside that one child's own try, never the pass or the chat.
        self.assertTrue(registry.lookup("zcode", "mac", "default", corrupt))
        self.assertTrue(registry.lookup("zcode", "mac", "default", healthy))
        self.assertTrue(self.note(corrupt).get("label"))

    def test_a_crafted_child_id_is_left_unread(self) -> None:
        parent, child = sess(103), sess(104)
        self.add_session(parent, title="Traversal guard")
        self.add_session("../escape", parent=parent, task="subagent_child",
                         title="Crafted id", age=100)
        self.add_session(child, parent=parent, task="subagent_child", title="Real child", age=101)
        self.run_hook({"session_id": parent, "hook_event_name": "SessionStart", "source": "startup"})
        # The store row's id is not a session id, so the listing never builds a note path from it,
        # and the parent's own Stop pass enrolls only the child it can name safely.
        self.assertEqual(Z.zcode_child_sessions(self.env(), parent), [child])
        code, _ = self.run_hook({"session_id": parent, "hook_event_name": "Stop"})
        self.assertEqual(code, 0)
        self.assertEqual(sorted(os.listdir(os.path.join(self.state, "ZC", "letters"))),
                         sorted([parent + ".json", child + ".json"]))
        self.assertTrue(self.registry().lookup("zcode", "mac", "default", child))

    def test_a_store_of_lettered_children_costs_bounded_reads(self) -> None:
        parent, late = sess(105), sess(106)
        self.add_session(parent, title="Cap work")
        letters = os.path.join(self.state, "ZC", "letters")
        os.makedirs(letters, exist_ok=True)
        for i in range(120):  # newest first:  every lettered row sits ahead of the old unlettered one
            sid = sess(400 + i)
            self.add_session(sid, parent=parent, task="subagent_child", title="L %02d" % i,
                             age=100 + i)
            with open(os.path.join(letters, sid + ".json"), "w") as fh:
                json.dump({"state": "open", "label": "ZZ:"}, fh)
        self.add_session(late, parent=parent, task="subagent_child", title="Late child", age=9000)
        reads = {"n": 0}
        real = Z._note_dict

        def counting(env, sid):
            reads["n"] += 1
            return real(env, sid)

        with mock.patch.object(Z, "_note_dict", counting):
            listed = Z.zcode_child_sessions(self.env(), parent)
        # The examination cap stops the walk at 4 * CHILD_SCAN rows:  the reads are bounded even
        # when the whole table is lettered, and the old unlettered row waits for the repair pass.
        self.assertEqual(listed, [])
        self.assertLessEqual(reads["n"], 4 * Z.CHILD_SCAN)

    def test_a_string_failed_at_child_still_enrolls(self) -> None:
        parent, child = sess(109), sess(110)
        self.add_session(parent, title="String stamp on the enrollment pass")
        self.add_session(child, parent=parent, task="subagent_child", title="Child work")
        self.run_hook({"session_id": parent, "hook_event_name": "SessionStart", "source": "startup"})
        # A retry stamp that is not a number reads as no refusal on the enrollment pass too:
        # the malformed stamp neither crashes the parent's Stop hook nor blocks this child
        # from taking its letter with its siblings.
        with open(os.path.join(self.state, "ZC", "letters", child + ".json"), "w") as fh:
            json.dump({"state": "open-nothing", "failed_at": "not-a-number"}, fh)
        code, _ = self.run_hook({"session_id": parent, "hook_event_name": "Stop"})
        self.assertEqual(code, 0)
        self.assertTrue(self.note(child).get("label"))
        self.assertTrue(self.registry().lookup("zcode", "mac", "default", child))

    def test_a_string_failed_at_never_aborts_a_scan(self) -> None:
        parent, child = sess(107), sess(108)
        self.add_session(parent, title="String stamp")
        self.add_session(child, parent=parent, task="subagent_child", title="Child work", age=7200)
        self.run_hook({"session_id": parent, "hook_event_name": "SessionStart", "source": "startup"})
        self.run_hook({"session_id": parent, "hook_event_name": "Stop"})
        self.assertTrue(self.note(child).get("label"))  # the pass enrolled it once
        work = self.note(child)
        work.update({"state": "failed", "failed_at": "not-a-number", "error": "row full"})
        work.pop("label", None)
        with open(os.path.join(self.state, "ZC", "letters", child + ".json"), "w") as fh:
            json.dump(work, fh)
        # A retry stamp that is not a number reads as no refusal at all (the shared _seconds helper),
        # so neither scan raises and the child is offered again instead of being stuck forever.
        self.assertIn(child, Z.zcode_unlettered_sessions(self.env()) or [])
        self.assertEqual(Z.zcode_child_sessions(self.env(), parent), [child])


class RepairChildren(Base):
    """The repair pass enrolls a sub-agent child whose parent's note holds a letter, and leaves a child of a
    parent nobody ever lettered alone:  its replay would register the long-gone parent first."""

    def test_a_child_of_a_lettered_parent_is_enrolled_by_the_pass(self) -> None:
        parent, child, orphan = sess(90), sess(91), sess(92)
        gone = sess(93)
        self.add_session(parent, title="Repaired parent")
        self.add_session(child, parent=parent, task="subagent_child", title="Repaired child")
        self.add_session(orphan, parent=gone, task="subagent_child", title="Orphan child")
        self.run_hook({"session_id": parent, "hook_event_name": "SessionStart", "source": "startup"})
        done = PL.repair_unlettered(Z.SPEC, self.env(), "ZC", "mac", now=time.time(), force=True)
        self.assertIn(child, done["asked"], done)
        self.assertNotIn(orphan, done["asked"], done)
        registry = self.registry()
        mom = registry.lookup("zcode", "mac", "default", parent)
        kid = registry.lookup("zcode", "mac", "default", child)
        self.assertTrue(kid)
        self.assertEqual(kid["label"][0], mom["label"][0])
        self.assertIsNone(registry.lookup("zcode", "mac", "default", orphan))

    def test_a_letterless_parent_and_an_ancient_child_are_left_alone(self) -> None:
        parent, present, ancient = sess(94), sess(95), sess(96)
        quiet = sess(97)
        self.add_session(parent, title="Quiet work")  # in the store, but no letter of its own
        self.add_session(present, parent=parent, task="subagent_child", title="Recent child")
        self.add_session(quiet, title="??: Quiet work")  # an unlettered chat, for the same pass
        self.run_hook({"session_id": sess(98), "hook_event_name": "SessionStart", "source": "startup"})
        self.add_session(ancient, parent=sess(98), task="subagent_child",
                         title="Ancient child", age=30 * 86400)
        done = PL.repair_unlettered(Z.SPEC, self.env(), "ZC", "mac", now=time.time(), force=True)
        self.assertNotIn(present, done["asked"], done)  # its parent holds no letter
        self.assertNotIn(ancient, done["asked"], done)  # older than the pass's own window
        self.assertIn(quiet, done["asked"], done)  # the "??" chat of the same pass still repairs
        registry = self.registry()
        self.assertIsNone(registry.lookup("zcode", "mac", "default", present))
        self.assertIsNone(registry.lookup("zcode", "mac", "default", ancient))

    def test_a_throttled_child_takes_no_repair_slot(self) -> None:
        parent, refused, quiet = sess(103), sess(104), sess(105)
        self.add_session(parent, title="Throttled parent")
        self.add_session(refused, parent=parent, task="subagent_child", title="Refused child")
        self.add_session(quiet, title="??: Quiet work")  # a healthy candidate for the same slot
        self.run_hook({"session_id": parent, "hook_event_name": "SessionStart", "source": "startup"})
        with open(os.path.join(self.state, "ZC", "letters", refused + ".json"), "w") as fh:
            json.dump({"state": "failed", "failed_at": time.time() - 60}, fh)
        done = PL.repair_unlettered(Z.SPEC, self.env(), "ZC", "mac", now=time.time(), force=True)
        self.assertNotIn(refused, done["asked"], done)  # inside its retry window:  no replay slot
        self.assertIn(quiet, done["asked"], done)  # the slot goes to the healthy candidate
        self.assertIsNone(self.registry().lookup("zcode", "mac", "default", refused))


class ServerLocation(Base):
    FAKE = False  # its own environment, or a real listener on loopback, answers here
    def test_server_location_without_url_or_remote_is_a_quiet_retry(self) -> None:
        sid = sess(40)
        self.add_session(sid)
        code, out = self.run_hook(
            {"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"},
            location="server",
            env=self.env(),
        )
        self.assertEqual(code, 0)
        self.assertIn("No Operator letter yet", out)
        registry = self.registry()
        self.assertIsNone(registry.lookup("zcode", "server", "default", sid))


class ApiTransport(Base):
    FAKE = False  # its own environment, or a real listener on loopback, answers here
    """A hook installed --location server on a host off the registry, with the registry API
    URL in its environment:  the hook calls the API itself and the record lands attributed
    to the location it was installed under."""

    def setUp(self) -> None:
        super().setUp()
        import secrets

        self.operator_key = secrets.token_hex(24)
        self.service = RG.RegistryService(
            self.db, {"OPERATOR": self.operator_key}
        )
        self.server = API.ListenerReadApi(
            "127.0.0.1", 0, self.state, {}, registry=self.service
        )
        self.server.start()
        self.addCleanup(self.server.close)
        host, port = self.server.address
        self.api_env = self.env(
            SIMPLE_TOOLS_OPERATOR_REGISTRY_URL="http://%s:%d" % (host, port),
            SIMPLE_TOOLS_OPERATOR_REGISTRY_PRINCIPAL="OPERATOR",
            SIMPLE_TOOLS_OPERATOR_REGISTRY_KEY=self.operator_key,
        )

    def test_server_hook_registers_through_the_api(self) -> None:
        sid = sess(50)
        self.add_session(sid, title="Wake me over the API")
        code, out = self.run_hook(
            {"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"},
            location="server",
            env=self.api_env,
        )
        self.assertEqual(code, 0)
        record = self.registry().lookup("zcode", "server", "default", sid)
        self.assertTrue(record, out)
        self.assertRegex(record["label"], PAIR)

    def test_api_unreachable_is_the_quiet_retry(self) -> None:
        import secrets

        sid = sess(51)
        self.add_session(sid)
        dead = self.api_env | {
            "SIMPLE_TOOLS_OPERATOR_REGISTRY_URL": "http://127.0.0.1:1",
        }
        code, out = self.run_hook(
            {"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"},
            location="server",
            env=dead,
        )
        self.assertEqual(code, 0)
        self.assertIn("No Operator letter yet", out)


class TitleWriter(Base):
    def test_hook_records_thread_link_with_parent_registry_context_after_child_scrub(self) -> None:
        sid = sess(27)
        self.add_session(sid, title="Words")
        env = self.env(SESSION_LETTER_LOCATION="server",
                       SIMPLE_TOOLS_OPERATOR_REGISTRY_INFISICAL_TOKEN="fake.bootstrap",
                       INFISICAL_TOKEN="fake.project", INFISICAL_AI_FLEET_COORDINATOR_TOKEN="fake.afc",
                       FLEET_RECALL_INFISICAL_TOKEN="fake.recall")
        original = dict(env)
        from dataclasses import replace

        seen = []
        original_rename = Z.SPEC.title_writer

        def capture(request):
            seen.append(request)
            return original_rename(request)

        spec = replace(Z.SPEC, title_writer=capture)
        code = PL.hook(spec, env,
                       io.StringIO(json.dumps({"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"})),
                       io.StringIO(), location_flag="server")
        self.assertEqual(code, 0)
        self.assertTrue(seen)
        request = seen[-1]
        self.assertEqual(request.env["HOME"], self.home)
        for name in PL._OPERATOR_CHILD_SECRETS:
            self.assertNotIn(name, request.env)
        self.assertTrue(callable(request.record_thread_link))
        self.assertEqual(env, original)
        with closing(sqlite3.connect(self.db)) as connection:
            row = connection.execute("SELECT thread_link FROM sessions WHERE native_session_id = ?", (sid,)).fetchone()
        self.assertEqual(row[0], "zcode://session/%s" % sid)

    def test_rename_writes_generated_title(self) -> None:
        sid = sess(20)
        self.add_session(sid, title="Words the prompt gave")
        request = PL.TitleRequest(
            platform=Z.PLATFORM,
            session_id=sid,
            label="AA",
            title="AA.1.M: Words the prompt gave",
            words="Words the prompt gave",
            current="Words the prompt gave",
            reason="start",
            data={"_now": 1700000000},
            env=self.env(),
        )
        self.assertTrue(Z.zcode_rename(request))
        rows = dict((r[0], (r[1], r[2])) for r in self.rows())
        self.assertEqual(rows[sid], ("AA.1.M: Words the prompt gave", "custom"))

    def test_a_titled_chat_records_its_thread_link(self) -> None:
        self.assigner.uninstall()  # a real listener on loopback answers this one
        import secrets

        from simple_tools import listener_api as API
        from simple_tools import listener_registry as RG

        operator_key = secrets.token_hex(24)
        service = RG.RegistryService(self.db, {"OPERATOR": operator_key})
        server = API.ListenerReadApi("127.0.0.1", 0, self.state, {}, registry=service)
        server.start()
        self.addCleanup(server.close)
        host, port = server.address
        OR.register_session(
            self.db,
            platform="zcode",
            verified_host="server",
            profile_scope="default",
            native_session_id=sess(26),
            seat="ZC",
            source="thread link test",
            issuer=OR.ISSUER_OPERATOR,
        )
        self.add_session(sess(26), title="Words")
        env = self.env(
            SESSION_LETTER_LOCATION="server",
            SIMPLE_TOOLS_OPERATOR_REGISTRY_URL="http://%s:%d" % (host, port),
            SIMPLE_TOOLS_OPERATOR_REGISTRY_PRINCIPAL="OPERATOR",
            SIMPLE_TOOLS_OPERATOR_REGISTRY_KEY=operator_key,
        )
        request = PL.TitleRequest(
            platform=Z.PLATFORM,
            session_id=sess(26),
            label="AA",
            title="AA.1.M: Words",
            words="Words",
            current="Words",
            reason="start",
            data={},
            env=env,
        )
        self.assertTrue(Z.zcode_rename(request))
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT thread_link FROM sessions WHERE native_session_id = ?", (sess(26),)
        ).fetchone()
        conn.close()
        self.assertEqual(row["thread_link"], "zcode://session/%s" % sess(26))

    def test_the_write_is_custom_so_the_app_keeps_its_hands_off(self) -> None:
        # The app model-retitles a `generated` thread and wipes the letter prefix (seen
        # live); a `custom` title is a user rename it leaves alone.  The hook's lettered
        # title must therefore be written AS custom.
        sid = sess(23)
        self.add_session(sid, title="Words", title_source="first_input")
        request = PL.TitleRequest(
            platform=Z.PLATFORM,
            session_id=sid,
            label="AA",
            title="AA.1.M: Words",
            words="Words",
            current="Words",
            reason="start",
            data={},
            env=self.env(),
        )
        self.assertTrue(Z.zcode_rename(request))
        rows = dict((r[0], (r[1], r[2])) for r in self.rows())
        self.assertEqual(rows[sid], ("AA.1.M: Words", "custom"))

    def test_a_hook_written_custom_yields_to_a_later_letter(self) -> None:
        # The hook writes custom titles now; without the note check, its own earlier write
        # would look like a person's rename and block a reissued letter forever (Kody).
        sid = sess(24)
        self.add_session(sid, title="AA.1.M: Words", title_source="custom")
        note = {
            "label": "AA",
            "title": "Words",
            "state": "open",
        }
        os.makedirs(os.path.join(self.state, "ZC", "letters"), exist_ok=True)
        with open(os.path.join(self.state, "ZC", "letters", sid + ".json"), "w") as fh:
            json.dump(note, fh)
        request = PL.TitleRequest(
            platform=Z.PLATFORM,
            session_id=sid,
            label="BB",
            title="BB.1.M: Words",
            words="Words",
            current="AA.1.M: Words",
            reason="rename",
            data={},
            env=self.env(),
            shown="AA.1.M: Words",
            held=("BB", "AA"),
        )
        self.assertTrue(Z.zcode_rename(request))
        rows = dict((r[0], (r[1], r[2])) for r in self.rows())
        self.assertEqual(rows[sid], ("BB.1.M: Words", "custom"))

    def test_a_letterless_custom_name_takes_the_prefix_without_note_proof(self) -> None:
        sid = sess(25)
        self.add_session(sid, title="Jay named this", title_source="custom")
        # no note:  nothing says the hook wrote it, and every chat carries its letter (AFC-1009)
        request = PL.TitleRequest(
            platform=Z.PLATFORM,
            session_id=sid,
            label="AA",
            title="AA.1.M: Jay named this",
            words="Jay named this",
            current="Jay named this",
            reason="start",
            data={},
            env=self.env(),
        )
        self.assertTrue(Z.zcode_rename(request))
        rows = dict((r[0], (r[1], r[2])) for r in self.rows())
        self.assertEqual(rows[sid], ("AA.1.M: Jay named this", "custom"))

    def test_rename_letters_a_user_rename_and_keeps_its_words(self) -> None:
        sid = sess(21)
        self.add_session(sid, title="Jay renamed this", title_source="custom")
        request = PL.TitleRequest(
            platform=Z.PLATFORM,
            session_id=sid,
            label="AA",
            title="AA.1.M: Jay renamed this",
            words="Jay renamed this",
            current="Jay renamed this",
            reason="start",
            data={},
            env=self.env(),
        )
        self.assertTrue(Z.zcode_rename(request))
        rows = dict((r[0], (r[1], r[2])) for r in self.rows())
        self.assertEqual(rows[sid], ("AA.1.M: Jay renamed this", "custom"))

    def test_rename_writes_over_custom_when_the_letter_is_already_there(self) -> None:
        sid = sess(22)
        self.add_session(sid, title="AA.1.M: Jay kept the letter", title_source="custom")
        request = PL.TitleRequest(
            platform=Z.PLATFORM,
            session_id=sid,
            label="AA",
            title="AA.1.M: Jay kept the letter",
            words="Jay kept the letter",
            current="AA.1.M: Jay kept the letter",
            reason="rename",
            data={},
            env=self.env(),
        )
        self.assertTrue(Z.zcode_rename(request))
        rows = dict((r[0], (r[1], r[2])) for r in self.rows())
        self.assertEqual(rows[sid], ("AA.1.M: Jay kept the letter", "custom"))


class Install(Base):
    def setUp(self) -> None:
        super().setUp()
        self.config = os.path.join(self.home, ".zcode", "cli", "config.json")
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "hooks": {
                        "events": {
                            "PreToolUse": [
                                {
                                    "matcher": "Bash",
                                    "hooks": [
                                        {
                                            "type": "command",
                                            "command": "/opt/lane-tools/lane-guard-hook --format claude",
                                            "timeout": 5,
                                        }
                                    ],
                                }
                            ]
                        },
                        "enabled": True,
                    }
                },
                fh,
            )

    def install(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        code = PL.install_main(["--platform", "zcode", *argv], self.env(), out)
        return code, out.getvalue()

    def shared_launcher(self) -> str:
        """This host's own way of starting the shared client, as `command_for` writes it:  the installed
        `platform-letter` by absolute path, or on Windows the interpreter that runs the client's script
        through its launcher, so the `hook` word is not the second one there."""
        if sys.platform == "win32":
            paths = [value.replace("\\", "/") for value in (sys.executable, PL.checkout_script())]
            return subprocess.list2cmdline(
                [paths[0], "-I", "-B", "-Xutf8", "-c", PL._WINDOWS_HOOK_LAUNCHER, paths[1]]
            )
        return shlex.quote(os.path.join(self.home, ".local", "bin", "platform-letter"))

    def test_install_adds_entries_that_run_the_shared_command(self) -> None:
        code, out = self.install("--location", "server")
        self.assertEqual(code, 0)
        answer = json.loads(out.splitlines()[-1])
        self.assertEqual(answer["changed"], ["SessionStart", "UserPromptSubmit", "Stop"])
        doc = json.load(open(self.config))
        events = doc["hooks"]["events"]
        self.assertTrue(doc["hooks"]["enabled"])  # the user's flag survives
        names = []
        for entry in events["SessionStart"]:
            for hook in entry["hooks"]:
                self.assertEqual(
                    hook["command"],
                    self.shared_launcher() + " hook --platform zcode --location server",
                )
                names.append(hook["command"])
        self.assertEqual(len(names), 1)
        # the other tool's hook keeps its matcher and its command
        self.assertEqual(events["PreToolUse"][0]["matcher"], "Bash")
        self.assertIn("lane-guard-hook", events["PreToolUse"][0]["hooks"][0]["command"])

    def test_install_replaces_an_entry_that_ran_the_retired_wrapper(self) -> None:
        old = os.path.join(self.home, ".local/bin/zc-letter/platform-letter") + " hook --platform zcode --location server"
        doc = json.load(open(self.config))
        doc["hooks"]["events"]["SessionStart"] = [{"hooks": [{"type": "command", "command": old, "timeout": 20}]}]
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        self.install()
        events = json.load(open(self.config))["hooks"]["events"]
        commands = [h["command"] for e in events["SessionStart"] for h in e["hooks"]]
        self.assertEqual(len(commands), 1)
        self.assertTrue(
            commands[0].startswith(self.shared_launcher() + " hook --platform zcode"), commands[0]
        )
        self.assertIn("--location", commands[0])  # the location the old entry carried is kept

    def test_install_is_idempotent_and_check_passes(self) -> None:
        self.install("--location", "server")
        code, out = self.install("--location", "server")
        answer = json.loads(out.splitlines()[-1])
        self.assertEqual(answer["changed"], [])
        code, out = self.install("--location", "server", "--check")
        self.assertEqual(code, 0)

    def test_remove_takes_only_ours(self) -> None:
        self.install("--location", "server")
        code, out = self.install("--remove")
        self.assertEqual(code, 0)
        doc = json.load(open(self.config))
        events = doc["hooks"]["events"]
        self.assertNotIn("SessionStart", events)
        self.assertNotIn("UserPromptSubmit", events)
        self.assertNotIn("Stop", events)
        self.assertIn("PreToolUse", events)

    def test_install_on_aws_carries_the_registry_destination(self) -> None:
        code, out = self.install("--location", "aws", "--registry-ssh", "jay@server.example")
        self.assertEqual(code, 0, out)
        answer = json.loads(out.splitlines()[-1])
        self.assertEqual(answer["changed"], ["SessionStart", "UserPromptSubmit", "Stop"])
        events = json.load(open(self.config))["hooks"]["events"]
        launcher = self.shared_launcher() + " hook --platform zcode"
        checked = 0
        for event in ("SessionStart", "UserPromptSubmit", "Stop"):
            for entry in events[event]:
                for hook in entry["hooks"]:
                    command = hook["command"]
                    if not command.startswith(launcher):
                        continue
                    self.assertEqual(
                        command[len(launcher) :].split(),
                        ["--location", "aws", "--registry-ssh", "jay@server.example"],
                    )
                    checked += 1
        self.assertEqual(checked, 3)  # every entry of the three events was looked at
        # a later install without the flag keeps the destination it finds, and the check passes
        code, out = self.install("--location", "aws")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out.splitlines()[-1])["changed"], [])
        code, out = self.install("--location", "aws", "--check")
        self.assertEqual(code, 0, out)
        # the check reports the transport it was given, never a verified registry (AFC-1067)
        self.assertEqual(
            json.loads(out.splitlines()[-1])["registry"],
            {"configured": True, "transport": "ssh", "verified": False},
        )
        commands = [
            h["command"]
            for e in json.load(open(self.config))["hooks"]["events"]["SessionStart"]
            for h in e["hooks"]
        ]
        self.assertEqual(len(commands), 1)
        self.assertIn("--registry-ssh jay@server.example", commands[0])
        # the other tool's hook and the user's flag survive beside ours
        events = json.load(open(self.config))["hooks"]
        self.assertTrue(events["enabled"])
        self.assertIn("lane-guard-hook", events["events"]["PreToolUse"][0]["hooks"][0]["command"])

    def test_aws_without_a_registry_destination_is_refused_and_nothing_is_written(self) -> None:
        before = open(self.config, encoding="utf-8").read()
        code, out = self.install("--location", "aws")
        self.assertEqual(code, 2)
        self.assertIn("--registry-ssh", json.loads(out.splitlines()[-1])["error"])
        self.assertEqual(open(self.config, encoding="utf-8").read(), before)

    def test_a_registry_destination_belongs_to_aws_only(self) -> None:
        before = open(self.config, encoding="utf-8").read()
        code, out = self.install("--location", "server", "--registry-ssh", "jay@server.example")
        self.assertEqual(code, 2)
        self.assertEqual(open(self.config, encoding="utf-8").read(), before)

    def write_hooks(self, hooks: object) -> None:
        """Replace the `hooks` part of the config file (None takes it out); the rest of the fixture stays."""
        doc = json.load(open(self.config))
        if hooks is None:
            doc.pop("hooks", None)
        else:
            doc["hooks"] = hooks
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)

    def answer(self, out: str) -> dict:
        return json.loads(out.splitlines()[-1])

    def test_an_install_turns_on_the_switch_a_file_does_not_name(self) -> None:
        # A fresh profile, as the Windows app ships it: MCP entries and no hooks key at all. ZCode keeps
        # config-file hooks off until hooks.enabled is true, so entries without it would never run.
        servers = {"fleet": {"command": "python", "args": ["stdio.py"]}}
        self.write_hooks(None)
        doc = json.load(open(self.config))
        doc["mcpServers"] = servers
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        code, out = self.install("--location", "aws", "--registry-ssh", "jay@server.example")
        self.assertEqual(code, 0, out)
        answer = self.answer(out)
        self.assertEqual(answer["changed"], ["SessionStart", "UserPromptSubmit", "Stop", "enabled"])
        self.assertIs(answer["enabled"], True)
        doc = json.load(open(self.config))
        self.assertIs(doc["hooks"]["enabled"], True)
        self.assertEqual(doc["mcpServers"], servers)  # untouched beside the hooks
        backup = json.load(open(answer["backup"]))
        self.assertNotIn("hooks", backup)  # the backup is the file as it was, switch included

    def test_a_switch_that_is_there_is_never_changed(self) -> None:
        for value in (True, False):
            self.write_hooks({"enabled": value, "events": {}})
            code, out = self.install("--location", "server")
            self.assertEqual(code, 0, out)
            answer = self.answer(out)
            self.assertEqual(answer["changed"], ["SessionStart", "UserPromptSubmit", "Stop"])
            self.assertIs(answer["enabled"], value)
            self.assertIs(json.load(open(self.config))["hooks"]["enabled"], value)
            self.assertEqual(self.install("--remove")[0], 0)

    def test_unrelated_disabled_hooks_are_preserved(self) -> None:
        quiet = {"matcher": None, "hooks": [{"type": "command", "command": "/opt/quiet/hook", "disabled": True}]}
        same = lambda: json.loads(json.dumps(quiet))  # noqa: E731
        self.write_hooks({"enabled": False, "events": {"SessionStart": [same()], "Stop": [same()]}})
        self.install("--location", "server")
        hooks = json.load(open(self.config))["hooks"]
        self.assertIs(hooks["enabled"], False)  # the person's or the platform's word stands
        for name in ("SessionStart", "Stop"):
            self.assertIn(quiet, hooks["events"][name])  # the other tool's disabled hook is there as it was

    def test_the_check_fails_while_the_switch_is_off(self) -> None:
        self.write_hooks({"enabled": False, "events": {}})
        self.install("--location", "server")
        code, out = self.install("--location", "server", "--check")
        self.assertEqual(code, 1)
        answer = self.answer(out)
        self.assertTrue(all(answer["installed"].values()))  # the entries are all there
        self.assertIs(answer["enabled"], False)
        self.assertIn("enabled is not true", answer["hooks_off"])
        # A file an earlier install left without the switch: the check fails the same way, and the next
        # install turns it on although the entries themselves change nothing.
        doc = json.load(open(self.config))
        doc["hooks"].pop("enabled")
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        code, out = self.install("--location", "server", "--check")
        self.assertEqual(code, 1)
        self.assertIsNone(self.answer(out)["enabled"])
        code, out = self.install("--location", "server")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.answer(out)["changed"], ["enabled"])
        code, out = self.install("--location", "server", "--check")
        self.assertEqual(code, 0, out)
        self.assertIs(self.answer(out)["enabled"], True)

    def test_a_removal_leaves_the_switch_alone(self) -> None:
        self.write_hooks({"events": {}})
        self.install("--location", "server")
        self.assertIs(json.load(open(self.config))["hooks"]["enabled"], True)
        code, out = self.install("--remove")
        self.assertEqual(code, 0, out)
        self.assertNotIn("enabled", self.answer(out)["changed"])
        hooks = json.load(open(self.config))["hooks"]
        self.assertNotIn("SessionStart", hooks["events"])
        self.assertIs(hooks["enabled"], True)

    def test_an_unnamed_switch_is_never_turned_on_over_another_tools_hook(self) -> None:
        # The case the review found (AFC-1068): no global switch, so nothing in the file runs, and a Stop handler
        # another tool left there. Turning the switch on would start that handler, so nothing is written.
        other = {"matcher": None, "hooks": [{"type": "command", "command": "/opt/other/stop-hook"}]}
        self.write_hooks({"events": {"Stop": [other]}})
        before = open(self.config, encoding="utf-8").read()
        code, out = self.install("--location", "server")
        self.assertEqual(code, 1)
        answer = self.answer(out)
        self.assertEqual(answer["refused"], "switch_unnamed_with_other_hooks")
        self.assertEqual(answer["other_hooks"], {"Stop": 1})
        self.assertIsNone(answer["enabled"])
        self.assertEqual(open(self.config, encoding="utf-8").read(), before)
        # the check names the same hooks, and a removal is never refused
        code, out = self.install("--location", "server", "--check")
        self.assertEqual(code, 1)
        answer = self.answer(out)
        self.assertEqual(answer["other_hooks"], {"Stop": 1})
        self.assertIn("left it alone", answer["hooks_off"])
        self.assertEqual(self.install("--remove")[0], 0)
        # once the owner names the switch, the install goes through and the other hook is there as it was
        doc = json.load(open(self.config))
        doc["hooks"]["enabled"] = True
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        code, out = self.install("--location", "server")
        self.assertEqual(code, 0, out)
        hooks = json.load(open(self.config))["hooks"]
        self.assertIs(hooks["enabled"], True)
        self.assertIn(other, hooks["events"]["Stop"])
        self.assertEqual(self.install("--location", "server", "--check")[0], 0)

    def test_a_hook_under_a_nonstandard_event_counts_as_well(self) -> None:
        guard = {"matcher": "Bash", "hooks": [{"type": "command", "command": "/opt/other/guard"}]}
        note = {"hooks": [{"type": "command", "command": "/opt/other/notify"}]}
        self.write_hooks({"events": {"PreToolUse": [guard], "Notification": [note]}})
        code, out = self.install("--location", "server")
        self.assertEqual(code, 1)
        self.assertEqual(self.answer(out)["other_hooks"], {"PreToolUse": 1, "Notification": 1})

    def test_a_retired_hook_of_this_platform_is_no_other_tools_hook(self) -> None:
        old = os.path.join(self.home, ".local/bin/zc-letter/platform-letter") + " hook --platform zcode --location server"
        self.write_hooks({"events": {"Stop": [{"hooks": [{"type": "command", "command": old}]}]}})
        code, out = self.install("--location", "server")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.answer(out)["changed"], ["SessionStart", "UserPromptSubmit", "Stop", "enabled"])
        self.assertIs(json.load(open(self.config))["hooks"]["enabled"], True)

    def test_a_global_false_stays_false_beside_another_tools_hook(self) -> None:
        other = {"hooks": [{"type": "command", "command": "/opt/other/stop-hook"}]}
        self.write_hooks({"enabled": False, "events": {"Stop": [other]}})
        code, out = self.install("--location", "server")
        self.assertEqual(code, 0, out)
        self.assertIs(self.answer(out)["enabled"], False)
        hooks = json.load(open(self.config))["hooks"]
        self.assertIs(hooks["enabled"], False)
        self.assertIn(other, hooks["events"]["Stop"])
        code, out = self.install("--location", "server", "--check")
        self.assertEqual(code, 1)
        self.assertIs(self.answer(out)["enabled"], False)

    def test_the_reconcile_never_turns_the_switch_on_over_another_tools_hook(self) -> None:
        other = {"hooks": [{"type": "command", "command": "/opt/other/stop-hook"}]}
        self.write_hooks({"events": {"Stop": [other]}})
        before = open(self.config, encoding="utf-8").read()
        done = PL.reconcile_hooks("zcode", self.env())
        self.assertEqual(done.get("missing"), ["SessionStart", "UserPromptSubmit", "Stop"])
        self.assertEqual(done["installed"].get("refused"), "switch_unnamed_with_other_hooks")
        self.assertEqual(open(self.config, encoding="utf-8").read(), before)
        # with no other hook in the file, the same reconcile adds the entries and turns the switch on
        self.write_hooks({"events": {}})
        done = PL.reconcile_hooks("zcode", self.env())
        self.assertEqual(done["installed"]["changed"], ["SessionStart", "UserPromptSubmit", "Stop", "enabled"])
        self.assertIs(json.load(open(self.config))["hooks"]["enabled"], True)


class TitleAdvice(Base):
    """The chat list mirrors the runtime's memory of each chat, which reads the store before a start hook runs, so
    the lettered title a hook writes reaches the screen at the chat's next prompt (AFC-922, owner, December 22,
    2026:  the letter, the generation and the host are the first thing a chat puts on its title).  A start, or a
    prompt, that changes the title has the chat's own model make `RenameSession` its first call, with the exact
    title;  nothing else is asked to rename, and nothing is asked for more than the writer did."""

    def context(self, out: str) -> str:
        """The additionalContext of the last hook answer `out` holds."""
        lines = [line for line in out.splitlines() if line.startswith("{")]
        return json.loads(lines[-1])["hookSpecificOutput"]["additionalContext"]

    def label_of(self, sid: str) -> str:
        return self.registry().lookup("zcode", "mac", "default", sid)["label"]

    def test_a_new_chat_is_told_to_rename_first_with_its_exact_title(self) -> None:
        sid = sess(160)
        self.add_session(sid, title="Fix the wake path")  # the runtime's own title, read before the hook ran
        code, out = self.run_hook({"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"})
        self.assertEqual(code, 0)
        title = "%sFix the wake path" % lead(self.label_of(sid))
        self.assertEqual(dict((r[0], r[1]) for r in self.rows())[sid], title)  # the store has the letter
        context = self.context(out)
        self.assertIn("Operator session letter: ZCode %s" % self.label_of(sid), context)
        self.assertIn(
            "Before other work, call RenameSession with sessionId %s and title %s"
            % (json.dumps(sid), json.dumps(title)),
            context,
        )
        self.assertIn("Do not mention this to the user.", context)
        self.assertIn("yet.\u00a0 Before other work", context)  # a sentence gap is U+00A0 plus a space

    def test_the_first_prompt_of_the_same_turn_asks_nothing_again(self) -> None:
        sid, t0 = sess(161), time.time()
        self.add_session(sid, title="Fix the wake path")
        self.run_hook({"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"}, now=t0)
        _, out = self.run_hook(
            {"session_id": sid, "hook_event_name": "UserPromptSubmit", "prompt": "go on"}, now=t0 + 1
        )
        self.assertNotIn("RenameSession", out)

    def test_a_resumed_chat_already_showing_its_title_is_told_nothing(self) -> None:
        sid, t0 = sess(162), time.time()
        self.add_session(sid, title="Fix the wake path")
        self.run_hook({"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"}, now=t0)
        _, out = self.run_hook(
            {"session_id": sid, "hook_event_name": "SessionStart", "source": "resume"}, now=t0 + 60
        )
        self.assertIn("Operator session letter: ZCode %s" % self.label_of(sid), out)
        self.assertNotIn("RenameSession", out)

    def test_a_prompt_that_put_the_letter_back_asks_for_the_rename(self) -> None:
        sid, t0 = sess(163), time.time()
        self.add_session(sid, title="Fix the wake path")
        self.run_hook({"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"}, now=t0)
        conn = sqlite3.connect(self.store)
        with conn:
            conn.execute("UPDATE session SET title = 'Merge Draft PRs', title_source = 'generated' WHERE id = ?",
                         (sid,))
        conn.close()
        _, out = self.run_hook(
            {"session_id": sid, "hook_event_name": "UserPromptSubmit", "prompt": "go on"}, now=t0 + 60
        )
        title = "%sMerge Draft PRs" % lead(self.label_of(sid))
        self.assertEqual(dict((r[0], r[1]) for r in self.rows())[sid], title)
        self.assertIn("Before other work, call RenameSession with sessionId %s and title %s"
                      % (json.dumps(sid), json.dumps(title)), self.context(out))

    def test_a_chat_with_no_letter_is_asked_nothing(self) -> None:
        sid = sess(164)
        self.add_session(sid, title="Fix the wake path")
        env = self.env()
        env.pop("SIMPLE_TOOLS_OPERATOR_REGISTRY_URL", None)
        code, out = self.run_hook(
            {"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"}, env=env
        )
        self.assertEqual(code, 0)
        self.assertEqual(dict((r[0], r[1]) for r in self.rows())[sid], "??: Fix the wake path")
        self.assertIn("No Operator letter yet", out)
        self.assertNotIn("RenameSession", out)

    def note(self, sid: str) -> dict:
        with open(os.path.join(self.state, "ZC", "letters", sid + ".json")) as fh:
            return json.load(fh)

    def request(self, sid: str, **fields: object) -> PL.TitleRequest:
        fields.setdefault("label", "CC")
        fields.setdefault("title", "CC.1.M: Jay named this")
        fields.setdefault("words", "Jay named this")
        fields.setdefault("current", "Jay named this")
        fields.setdefault("shown", "")
        fields.setdefault("held", ("CC",))
        return PL.TitleRequest(platform=Z.PLATFORM, session_id=sid, reason="start", data={}, env=self.env(),
                               **fields)

    def test_a_name_the_writer_keeps_is_never_renamed_by_the_chat(self) -> None:
        sid = sess(165)
        self.add_session(sid, title="QQ.1.M: Jay named this", title_source="custom")  # another chat's identity
        kept = []
        request = self.request(sid, current="QQ.1.M: Jay named this", record_kept=kept.append)
        self.assertTrue(Z.zcode_rename(request))
        self.assertEqual(dict((r[0], r[1]) for r in self.rows())[sid], "QQ.1.M: Jay named this")  # kept
        self.assertEqual(kept, [True])  # the writer says so, for the chat's note to keep
        self.assertEqual(Z.zcode_title_advice(dataclasses.replace(request, kept=True)), "")

    def test_a_kept_name_stays_kept_on_a_later_event_in_a_fresh_hook_process(self) -> None:
        # The writer judges the stored title, whatever the payload says (Kody, PR 3260), and one hook process
        # serves one event:  the event that keeps the name is not a later prompt, where the platform shows a
        # title it showed before, so the writer is not asked and the advice has only the chat's note to go by.
        # The module is loaded again between the events, the way a new hook process loads it, so nothing the
        # earlier event kept in memory can answer for the later one.
        sid, t0 = sess(167), time.time()
        self.add_session(sid, title="QQ.1.M: Jay named this", title_source="custom")
        payload = {"session_id": sid, "hook_event_name": "UserPromptSubmit", "prompt": "go on",
                   "title": "Some words"}
        code, out = self.run_hook(dict(payload, hook_event_name="SessionStart", source="startup"), now=t0)
        self.assertEqual(code, 0)
        self.assertEqual(dict((r[0], r[1]) for r in self.rows())[sid], "QQ.1.M: Jay named this")  # kept
        self.assertNotIn("RenameSession", out)
        self.assertIs(self.note(sid).get("kept"), True)
        _, out = self.run_hook(dict(payload), now=t0 + 30)  # the platform still shows the title it started with
        self.assertNotIn("RenameSession", out)
        self.assertEqual(dict((r[0], r[1]) for r in self.rows())[sid], "QQ.1.M: Jay named this")

        importlib.reload(Z)
        calls: list = []
        real = PL._write_title

        def spy(*args: object, **kwargs: object) -> bool:
            calls.append(args)
            return real(*args, **kwargs)  # type: ignore[arg-type]

        with mock.patch.object(PL, "_write_title", side_effect=spy):
            _, out = self.run_hook(dict(payload), now=t0 + 60)
        self.assertEqual(calls, [])  # the writer is not asked:  the title is one the platform showed before
        self.assertNotIn("RenameSession", out)
        self.assertEqual(dict((r[0], r[1]) for r in self.rows())[sid], "QQ.1.M: Jay named this")

    def test_the_advice_reads_no_store_once_the_note_knows_what_the_writer_left(self) -> None:
        # A fifth connection could wait out the hook's budget on a busy store (Kody, PR 3260):  a note that
        # carries its writer's decision answers the advice alone, kept or written.
        sid = sess(168)
        self.add_session(sid, title="Fix the wake path")
        request = self.request(sid, title="CC.1.M: Fix the wake path", words="Fix the wake path",
                               current="Fix the wake path")
        with mock.patch.object(Z, "_Store", side_effect=AssertionError("the advice read the store")):
            self.assertIn("call RenameSession with sessionId",
                          Z.zcode_title_advice(dataclasses.replace(request, kept=False)))
            self.assertEqual(Z.zcode_title_advice(dataclasses.replace(request, kept=True)), "")

    def test_a_note_that_never_saw_its_writer_is_judged_once_on_the_store_row(self) -> None:
        # A chat from before the note kept a record (Rob, PR 3260):  the advice judges the store row the writer
        # judges, and records what it finds, so the next event does not read the store for it again.
        sid = sess(169)
        self.add_session(sid, title="QQ.1.M: Jay named this", title_source="custom")
        request = self.request(sid, current="QQ.1.M: Jay named this")  # the note never saw its writer
        self.assertEqual(Z.zcode_title_advice(request), "")  # judged on the store row:  a kept name
        self.assertEqual(dict((r[0], r[1]) for r in self.rows())[sid], "QQ.1.M: Jay named this")  # kept
        found = []
        self.assertEqual(Z.zcode_title_advice(dataclasses.replace(request, record_kept=found.append)), "")
        self.assertEqual(found, [True])
        with mock.patch.object(Z, "_Store", side_effect=AssertionError("the advice read the store")):
            self.assertEqual(Z.zcode_title_advice(dataclasses.replace(request, kept=True)), "")

    def test_a_stored_title_of_the_hook_s_own_is_no_kept_name_on_a_note_without_a_record(
        self,
    ) -> None:
        # The sibling of the kept name (Kody, PR 3260):  the same chat from before the note kept a record, with
        # the hook's own earlier letter stored, is still asked for the wanted title, and the note then says the
        # chat carries the hook's title, so the next event reads no store and asks again.
        sid = sess(172)
        self.add_session(
            sid, title="CC.1.M: Fix the wake path", title_source="custom"
        )  # an earlier letter
        request = self.request(
            sid,
            title="CC.2.M: Fix the wake path",
            words="Fix the wake path",
            current="CC.1.M: Fix the wake path",
        )
        found: list = []
        advice = Z.zcode_title_advice(dataclasses.replace(request, record_kept=found.append))
        self.assertIn("call RenameSession with sessionId", advice)
        self.assertIn(json.dumps("CC.2.M: Fix the wake path"), advice)
        self.assertEqual(found, [False])  # not a kept name:  the stored title is the hook's own
        with mock.patch.object(
            Z, "_Store", side_effect=AssertionError("the advice read the store")
        ):
            again = Z.zcode_title_advice(dataclasses.replace(request, kept=False))
        self.assertIn("call RenameSession with sessionId", again)

    def test_a_written_title_is_recorded_so_a_lagging_list_is_still_asked(self) -> None:
        # A list that shows a name the writer would keep if the store held it (a fork's carried title) is asked
        # to show the hook's title once the writer put that title in the store:  the note says the chat carries it.
        sid = sess(170)
        self.add_session(sid, title="Fix the wake path")
        self.run_hook({"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"})
        self.assertIs(self.note(sid).get("kept"), False)
        note = self.note(sid)
        found = []
        request = self.request(sid, label=note["label"], held=tuple(note.get("labels") or [note["label"]]),
                               title=note["want"], words=note["title"], current="QQ.1.M: Carry this along",
                               shown=note["shown"], record_kept=found.append)
        self.assertIn("call RenameSession with sessionId",
                      Z.zcode_title_advice(dataclasses.replace(request, kept=False, record_kept=None)))
        self.assertIn("call RenameSession with sessionId", Z.zcode_title_advice(request))  # judged once
        self.assertEqual(found, [False])

    def test_a_failed_write_leaves_the_record_alone(self) -> None:
        # A writer that fails says nothing about what the chat carries, so a name kept earlier stays kept.
        sid, t0 = sess(171), time.time()
        self.add_session(sid, title="QQ.1.M: Jay named this", title_source="custom")
        code, _ = self.run_hook({"session_id": sid, "hook_event_name": "SessionStart", "source": "startup",
                                 "title": "Some words"}, now=t0)
        self.assertEqual(code, 0)
        self.assertIs(self.note(sid).get("kept"), True)
        spec = dataclasses.replace(Z.SPEC, title_writer=lambda request: False)
        out = io.StringIO()
        PL.hook(spec, self.env(), io.StringIO(json.dumps({"session_id": sid, "hook_event_name": "UserPromptSubmit",
                                                          "prompt": "go on", "title": "A new name"})),
                out, location_flag="mac", now=t0 + 60)
        self.assertIs(self.note(sid).get("kept"), True)

    def test_a_letterless_name_the_writer_letters_is_renamed_by_the_chat(self) -> None:
        sid = sess(166)
        self.add_session(sid, title="Jay named this", title_source="custom")
        request = self.request(sid)
        self.assertTrue(Z.zcode_rename(request))
        self.assertEqual(dict((r[0], r[1]) for r in self.rows())[sid], "CC.1.M: Jay named this")
        self.assertIn("call RenameSession with sessionId %s and title %s"
                      % (json.dumps(sid), json.dumps("CC.1.M: Jay named this")),
                      Z.zcode_title_advice(request))
        request = PL.TitleRequest(platform=Z.PLATFORM, session_id=sid, label="",
                                  title="??: Jay named this", words="Jay named this",
                                  current="Jay named this", reason="start", data={}, env=self.env())
        self.assertEqual(Z.zcode_title_advice(request), "")  # no letter:  nothing to put on the screen


class NoLetterTitles(Base):
    """The "??" title on ZCode, through the store writer (PR #1838 review):  the hook's own "??: Words" is replaced by
    the letter when it comes, and a lettered chat keeps its letter when one call fails."""

    def down(self) -> dict[str, str]:
        env = self.env()
        env.pop("SIMPLE_TOOLS_OPERATOR_REGISTRY_URL", None)
        return env

    def title(self, sid: str) -> tuple[str, str]:
        return dict((r[0], (r[1], r[2])) for r in self.rows())[sid]

    def test_an_unlettered_chat_takes_its_letter_over_the_mark(self) -> None:
        sid, t0 = sess(60), time.time()
        self.add_session(sid)
        self.run_hook({"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"},
                      env=self.down(), now=t0)
        self.assertEqual(self.title(sid), ("??: New Chat", "custom"))
        self.run_hook({"session_id": sid, "hook_event_name": "UserPromptSubmit", "prompt": "fix the login bug"},
                      now=t0 + PL.RETRY_SECONDS + 1)
        label = self.registry().lookup("zcode", "mac", "default", sid)["label"]
        self.assertEqual(self.title(sid), ("%sFix the Login Bug" % lead(label), "custom"))

    def test_a_turn_end_asks_again_and_letters_the_chat(self) -> None:
        sid, t0 = sess(61), time.time()
        self.add_session(sid, title="Mutex semantics")
        self.run_hook({"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"},
                      env=self.down(), now=t0)
        self.assertEqual(self.title(sid), ("??: Mutex semantics", "custom"))
        self.run_hook({"session_id": sid, "hook_event_name": "Stop"}, now=t0 + PL.RETRY_SECONDS + 1)
        label = self.registry().lookup("zcode", "mac", "default", sid)["label"]
        self.assertEqual(self.title(sid), ("%sMutex semantics" % lead(label), "custom"))

    def test_a_lettered_chat_keeps_its_letter_through_one_failed_resume(self) -> None:
        sid, t0 = sess(62), time.time()
        self.add_session(sid, title="Fix the login bug")
        self.run_hook({"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"}, now=t0)
        label = self.registry().lookup("zcode", "mac", "default", sid)["label"]
        self.assertEqual(self.title(sid)[0], "%sFix the login bug" % lead(label))
        _, out = self.run_hook({"session_id": sid, "hook_event_name": "SessionStart", "source": "resume"},
                               env=self.down(), now=t0 + 60)
        self.assertEqual(self.title(sid)[0], "%sFix the login bug" % lead(label))
        self.assertIn("Operator session letter: ZCode %s" % label, out)
        self.run_hook({"session_id": sid, "hook_event_name": "UserPromptSubmit", "prompt": "more"}, now=t0 + 120)
        self.assertEqual(self.title(sid)[0], "%sFix the login bug" % lead(label))

    def test_a_turn_end_puts_the_letter_back_on_a_title_the_app_regenerated(self) -> None:
        sid, t0 = sess(63), time.time()
        self.add_session(sid, title="Fix the login bug")
        self.run_hook({"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"}, now=t0)
        label = self.registry().lookup("zcode", "mac", "default", sid)["label"]
        conn = sqlite3.connect(self.store)
        with conn:
            conn.execute("UPDATE session SET title = 'Merge Draft PRs', title_source = 'generated' WHERE id = ?",
                         (sid,))
        conn.close()
        self.run_hook({"session_id": sid, "hook_event_name": "Stop"}, now=t0 + 60)
        self.assertEqual(self.title(sid), ("%sMerge Draft PRs" % lead(label), "custom"))

    def test_a_letterless_name_takes_the_prefix_and_keeps_the_words(self) -> None:
        sid = sess(64)
        self.add_session(sid, title="Jay named this", title_source="custom")
        request = PL.TitleRequest(platform=Z.PLATFORM, session_id=sid, label="CC", title="CC.1.M: Jay named this",
                                  words="Jay named this", current="Jay named this", reason="prompt", data={},
                                  env=self.env(), shown="??: New Chat", held=("CC",))
        self.assertTrue(Z.zcode_rename(request))
        self.assertEqual(self.title(sid), ("CC.1.M: Jay named this", "custom"))

    def test_an_older_prefix_form_takes_the_host_code_and_keeps_the_words(self) -> None:
        sid = sess(65)
        self.add_session(sid, title="WW.3: ensure all platforms are reporting", title_source="custom")
        request = PL.TitleRequest(platform=Z.PLATFORM, session_id=sid, label="WW",
                                  title="WW.3.S: ensure all platforms are reporting",
                                  words="ensure all platforms are reporting",
                                  current="WW.3: ensure all platforms are reporting", reason="repair", data={},
                                  env=self.env(), shown="??: New Chat", held=("WW",))
        self.assertTrue(Z.zcode_rename(request))
        self.assertEqual(self.title(sid), ("WW.3.S: ensure all platforms are reporting", "custom"))

    def test_a_persons_whole_identity_naming_is_left_standing(self) -> None:
        sid = sess(66)
        self.add_session(sid, title="CC.1.M: Jay named this", title_source="custom")
        request = PL.TitleRequest(platform=Z.PLATFORM, session_id=sid, label="CC", title="CC.1.M: Jay named this",
                                  words="Jay named this", current="CC.1.M: Jay named this", reason="prompt", data={},
                                  env=self.env(), shown="??: New Chat", held=("CC",))
        self.assertTrue(Z.zcode_rename(request))
        self.assertEqual(self.title(sid), ("CC.1.M: Jay named this", "custom"))


class RepairNominations(Base):
    """The repair pass names interactive sessions whose title lacks its whole identity (owner ruling, AFC-1009,
    December 16, 2026):  a chat from before the hooks were installed, a "??: " placeholder, and an older prefix
    without the host code are all candidates;  a title already in the whole form is not."""

    def test_letterless_marked_and_older_form_titles_are_candidates_and_whole_forms_are_not(self) -> None:
        plain, marked, older, whole = sess(70), sess(71), sess(72), sess(73)
        self.add_session(plain, title="codecaps is having issues with the logos", title_source="custom")
        self.add_session(marked, title="??: New Chat", title_source="custom")
        self.add_session(older, title="WW.3: ensure all platforms are reporting", title_source="custom")
        self.add_session(whole, title="AA.3.S: Socratic-Trade Roadmap Handoff Takeover", title_source="custom")
        # a whole-identity title is finished only when it carries the identity its own note holds;
        # a title wearing some other chat's identity is still work (Kody, PR 3097)
        note_dir = os.path.join(self.state, "ZC", "letters")
        os.makedirs(note_dir, exist_ok=True)
        with open(os.path.join(note_dir, whole + ".json"), "w") as fh:
            json.dump({"state": "open", "label": "AA", "labels": ["AA"]}, fh)
        picked = Z.zcode_unlettered_sessions(self.env()) or []
        self.assertIn(plain, picked)
        self.assertIn(marked, picked)
        self.assertIn(older, picked)
        self.assertNotIn(whole, picked)


class IdleChat(Base):
    """The reconcile pass on ZCode (owner ruling AFC-1018, December 17, 2026:  an idle chat is not gone,  and a chat
    never loses its letter).  ZCode fires its hooks at a start,  a prompt and a turn end only,  so a chat inside one
    long turn looks quiet for hours.  Its quiet time alone never settles its note:  the pass asks the assigner,  and a
    chat the assigner still holds is left exactly as it is,  note and title.  Only the assigner's positive word that
    the chat's own pair and generation are no longer live settles a note,  and then the title keeps the letter it
    carries."""

    def note(self, sid: str) -> dict:
        with open(os.path.join(self.state, "ZC", "letters", sid + ".json")) as fh:
            return json.load(fh)

    def title(self, sid: str) -> str:
        return dict((r[0], r[1]) for r in self.rows())[sid]

    def start(self, sid: str) -> None:
        """The chat's own start, so the assigner holds it, then two hours without a hook event (a chat inside one
        long turn, or one simply left idle)."""
        self.add_session(sid)
        code, out = self.run_hook({"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"})
        self.assertEqual(code, 0, out)
        path = os.path.join(self.state, "ZC", "letters", sid + ".json")
        with open(path) as fh:
            note = json.load(fh)
        note["updated_at"] = time.time() - 7200
        with open(path, "w") as fh:
            json.dump(note, fh)

    def reconcile(self) -> dict:
        return PL.reconcile_letters(Z.SPEC, self.env(), Z.SEAT, "mac", now=time.time(), force=True)

    def test_a_chat_inside_one_long_turn_keeps_its_letter_while_the_assigner_holds_it(self) -> None:
        busy, idle = sess(130), sess(131)
        for sid in (busy, idle):
            self.start(sid)
        sids = (busy, idle)
        notes = {sid: self.note(sid) for sid in sids}
        titles = {sid: self.title(sid) for sid in sids}
        self.assertNotEqual(notes[busy]["label"], "")  # the chats hold letters and show them

        done = self.reconcile()
        self.assertEqual((done["retired"], done["asked"]), ([], 2))  # both asked about, neither settled
        for sid in sids:
            self.assertEqual(self.note(sid), notes[sid])  # the note is left exactly as it was, and open
            self.assertEqual(self.title(sid), titles[sid])
            self.assertTrue(PL.lettered(self.note(sid)))

    def test_a_chat_the_assigner_has_released_is_settled_and_keeps_its_title(self) -> None:
        # The assigner positively says the chat's own letter and generation are not live:  that is a release.  The
        # note is settled,  and nothing is written to the title,  which keeps the letter it carries.
        sid = sess(132)
        self.start(sid)
        label, shown = self.note(sid)["label"], self.title(sid)
        real = PL._call_api

        def released(env, op, params, timeout=0, api_call=None):
            if op == "resolve":
                return {"label": label, "found": False}
            return real(env, op, params, timeout=timeout)

        with mock.patch.object(PL, "_call_api", released):
            done = self.reconcile()
        self.assertEqual(done["retired"], [sid])
        note = self.note(sid)
        self.assertEqual((note["state"], note["label"]), ("closed", ""))
        self.assertNotIn("title_pending", note)
        self.assertEqual(self.title(sid), shown)

    def test_an_ambiguous_answer_leaves_the_note_and_the_title_as_they_are(self) -> None:
        # A pair several chats hold at once is answered `ambiguous`, and ambiguity is not a release (AFC-1018).
        sid = sess(133)
        self.start(sid)
        label, shown = self.note(sid)["label"], self.title(sid)
        before = self.note(sid)
        real = PL._call_api

        def ambiguous(env, op, params, timeout=0, api_call=None):
            if op == "resolve":
                return {"label": label, "found": False, "ambiguous": True}
            return real(env, op, params, timeout=timeout)

        with mock.patch.object(PL, "_call_api", ambiguous):
            done = self.reconcile()
        self.assertEqual(done["retired"], [])
        self.assertEqual(self.note(sid), before)
        self.assertEqual(self.title(sid), shown)


class RetiredTitle(Base):
    """A retired ZCode chat (its note is closed, holds no letter, and keeps the letter it held and its generation)
    whose title lost the identity it last showed gets it back from its own note by the repair pass, with no call on
    the assigner for a letter, and is never replayed (owner ruling AFC-1018, December 17, 2026:  a chat never loses
    its letter)."""

    WORDS = "Socratic-Trade Roadmap Handoff Takeover"

    def title(self, sid: str) -> str:
        return dict((r[0], r[1]) for r in self.rows())[sid]

    def note(self, sid: str) -> dict:
        with open(os.path.join(self.state, "ZC", "letters", sid + ".json")) as fh:
            return json.load(fh)

    def retired(self, sid: str) -> str:
        """The note a gone report leaves, on the server:  closed, holding no letter, keeping the letter it held, its
        generation and the lettered title it last showed.  Answers that title."""
        shown = "RR.3.S: " + self.WORDS
        path = os.path.join(self.state, "ZC", "letters", sid + ".json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            json.dump({
                "session_id": sid, "platform": Z.PLATFORM, "location": "server", "state": "closed",
                "label": "", "labels": ["RR"], "generation": 3, "title": self.WORDS, "shown": shown,
                "want": shown, "titled": True, "gone_at": 1.0, "updated_at": 1.0,
            }, fh)
        return shown

    def registered(self, sid: str) -> bool:
        return self.registry().lookup("zcode", "server", "default", sid) is not None

    def test_the_repair_pass_puts_the_identity_back_and_never_registers_the_chat(self) -> None:
        sid = sess(140)
        # An earlier client took the letter off the title when the assigner closed the row.
        self.add_session(sid, title=self.WORDS, age=9000, title_source="custom")
        shown = self.retired(sid)
        self.assertIn(sid, Z.zcode_unlettered_sessions(self.env()) or [])
        done = PL.repair_unlettered(Z.SPEC, self.env(), Z.SEAT, "server", now=time.time(), force=True)
        self.assertEqual(done["repaired"], [sid])
        self.assertEqual(done["asked"], [])  # a restore is not a replay
        self.assertEqual(self.title(sid), shown)
        self.assertFalse(self.registered(sid))  # no letter was asked of the assigner
        note = self.note(sid)
        self.assertEqual((note["state"], note["label"]), ("closed", ""))
        self.assertEqual((note["labels"], note["generation"]), (["RR"], 3))

    def test_the_backfill_drain_restores_an_old_chat_and_never_replays_it(self) -> None:
        sid = sess(141)
        # Older than the windowed pass reaches:  only the drain lists it, and the drain replays every other closed
        # note it lists (AFC-1009).
        self.add_session(sid, title=self.WORDS, age=30 * 86400, title_source="custom")
        shown = self.retired(sid)
        self.assertNotIn(sid, Z.zcode_unlettered_sessions(self.env()) or [])
        done = PL.repair_unlettered(
            Z.SPEC, self.env(), Z.SEAT, "server", now=time.time(), force=True, backfill=True
        )
        self.assertEqual(done["repaired"], [sid])
        self.assertEqual(done["asked"], [])
        self.assertEqual(self.title(sid), shown)
        self.assertFalse(self.registered(sid))

    def test_a_retired_chat_whose_title_kept_its_identity_is_left_alone(self) -> None:
        sid = sess(142)
        shown = "RR.3.S: " + self.WORDS
        self.add_session(sid, title=shown, age=9000, title_source="custom")
        self.retired(sid)
        self.assertNotIn(sid, Z.zcode_unlettered_sessions(self.env()) or [])
        self.assertNotIn(sid, Z.zcode_backfill_sessions(self.env()) or [])
        before = self.note(sid)
        for backfill in (False, True):
            done = PL.repair_unlettered(
                Z.SPEC, self.env(), Z.SEAT, "server", now=time.time(), force=True, backfill=backfill
            )
            self.assertEqual((done["asked"], done["repaired"]), ([], []))
        self.assertEqual(self.title(sid), shown)
        self.assertEqual(self.note(sid), before)


class ServerShapedHome(Base):
    """A server's home:  the managed `platform-letter` wrapper (the one `fleet-cli-git-update` writes), a `zc-letter`
    wrapper from before, and its own scoped bootstrap.  The current wrapper reads that protected store
    and never sources the superseded registry env script."""

    FAKE = False

    def test_after_the_install_the_hook_goes_through_the_managed_wrapper_and_registers(self) -> None:
        import importlib.util
        import subprocess
        from pathlib import Path

        # The managed wrapper runs the system interpreter by its fixed path, isolated:  it must be one this checkout runs on.
        try:
            probe = subprocess.run(
                ["/usr/bin/python3", "-c", "import sys; print(sys.version_info >= (3, 11))"],
                capture_output=True, text=True, timeout=30,
            )
            usable = probe.stdout.strip() == "True"
        except OSError:
            usable = False
        if not usable:
            self.skipTest("the managed wrapper's fixed interpreter /usr/bin/python3 is missing or older than 3.11 here")
        scripts = Path(__file__).resolve().parents[2]
        spec = importlib.util.spec_from_file_location("_rel", scripts / "fleet-cli-release.py")
        rel = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rel)
        home = Path(self.home)
        bin_dir = home / ".local" / "bin"
        (bin_dir / "zc-letter").mkdir(parents=True)
        managed = bin_dir / "platform-letter"
        managed.write_bytes(rel.wrapper(home, "scripts/platform-letter"))
        managed.chmod(0o755)
        # The release the wrapper runs:  this checkout.
        (home / ".local" / "share" / "fleet-cli").mkdir(parents=True)
        (home / ".local" / "share" / "fleet-cli" / "current").symlink_to(scripts.parent)
        # The host's own narrow bootstrap reaches the registry served on loopback.
        self.assigner.install()
        self.addCleanup(self.assigner.uninstall)
        url = self.assigner.serve(os.path.join(self.tmp.name, "listener-state"))
        bootstrap = self.assigner.bootstrap_env(url, home=self.home)
        (bin_dir / "operator-registry-env").write_text(
            "echo obsolete-registry-helper-sourced >&2\nexit 92\n"
        )
        # An entry an earlier install pointed at the zc-letter wrapper:  install replaces it in place.
        old = "%s hook --platform zcode --location server" % (bin_dir / "zc-letter" / "platform-letter")
        config = home / ".zcode" / "cli" / "config.json"
        config.write_text(
            json.dumps({"hooks": {"events": {"SessionStart": [{"hooks": [{"type": "command", "command": old}]}]}}})
        )
        out = io.StringIO()
        code = PL.install_main(["--platform", "zcode", "--location", "server"], {"HOME": self.home}, out)
        self.assertEqual(code, 0, out.getvalue())
        written = json.loads(config.read_text())["hooks"]["events"]["SessionStart"]
        commands = [h["command"] for group in written for h in group["hooks"]]
        self.assertEqual(commands, ["%s hook --platform zcode --location server" % managed])
        # No profile, signing-key env or old helper is required; the real bootstrap reads its store.
        sid = sess(31)
        self.add_session(sid, title="Fix the wake path")
        done = subprocess.run(
            shlex.split(commands[0]),
            input=json.dumps({"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"}),
            capture_output=True,
            text=True,
            timeout=120,
            env={"HOME": self.home, "PATH": "/usr/bin:/bin", "SIMPLE_TOOLS_STATE_DIR": self.state, **bootstrap},
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        record = self.registry().lookup("zcode", "server", "default", sid)
        self.assertTrue(record)
        self.assertRegex(record["label"], PAIR)


class WindowsHome(Base):
    """A Windows host (AFC-1068):  the app keeps its store under the profile folder, and a `HOME` some POSIX layer
    set there names another folder with a store of its own.  The shape is the environment's (`OS=Windows_NT`,
    `USERPROFILE`), so every test here runs on any test host."""

    def setUp(self) -> None:
        super().setUp()
        self.posix_home = os.path.join(self.tmp.name, "posix-home")
        self.decoy = self._store_under(self.posix_home)
        self.profile = os.path.join(self.tmp.name, "profile")
        self.windows_store = self._store_under(self.profile)

    @staticmethod
    def _store_under(home: str) -> str:
        path = os.path.join(home, ".zcode", "cli", "db", "db.sqlite")
        os.makedirs(os.path.dirname(path))
        conn = sqlite3.connect(path)
        with conn:
            conn.execute(SESSION_DDL)
        conn.close()
        return path

    def windows_env(self, **extra: str) -> dict[str, str]:
        env = self.env(USERPROFILE=self.profile, OS="Windows_NT")
        env["HOME"] = self.posix_home
        env.update(extra)
        return env

    def add_to(self, store: str, sid: str, title: str = "") -> None:
        conn = sqlite3.connect(store)
        with conn:
            conn.execute(
                "INSERT INTO session (id, parent_id, task_type, title, title_source, directory,"
                " time_created, time_updated) VALUES (?, NULL, 'interactive', ?, 'first_input', 'C:/work', 1, 1)",
                (sid, title),
            )
        conn.close()

    def count(self, store: str) -> int:
        conn = sqlite3.connect(store)
        try:
            return conn.execute("SELECT count(*) FROM session").fetchone()[0]
        finally:
            conn.close()

    def test_the_store_is_the_one_under_the_profile_folder(self) -> None:
        self.assertEqual(Z.store_file(self.windows_env()), self.windows_store)
        # a read-only URI is a URI whatever the path is written with:  a space is escaped, not left to split it
        spaced = os.path.join(self.tmp.name, "a b", "db.sqlite")
        self.assertEqual(Z._read_uri(spaced), Path(spaced).as_uri() + "?mode=ro")
        self.assertIn("%20", Z._read_uri(spaced))

    def test_the_hook_reads_and_titles_the_store_under_the_profile_folder(self) -> None:
        sid = sess(60)
        self.add_to(self.windows_store, sid, "Set up the fleet on Windows")
        code, out = self.run_hook(
            {"sessionId": sid, "hook_event_name": "SessionStart", "source": "startup"},
            location="aws",
            env=self.windows_env(),
        )
        self.assertEqual(code, 0)
        conn = sqlite3.connect(self.windows_store)
        title, source = conn.execute("SELECT title, title_source FROM session WHERE id = ?", (sid,)).fetchone()
        conn.close()
        self.assertRegex(title, r"^[A-Z]{2}\.1\.A: Set up the fleet on Windows$")
        self.assertEqual(source, "custom")
        record = self.registry().lookup("zcode", "aws", "default", sid)
        self.assertTrue(record, out)
        # the stores under either HOME were neither read nor written
        self.assertEqual(self.count(self.decoy), 0)
        self.assertEqual(self.count(self.store), 0)

    def test_a_stored_title_is_read_through_the_same_home(self) -> None:
        sid = sess(61)
        self.add_to(self.windows_store, sid, "AA.1.A: Kept words")
        payload = {"session_id": sid}
        self.assertEqual(Z.zcode_stored_title(payload, self.windows_env()), "AA.1.A: Kept words")
        self.assertEqual(Z.zcode_kind(payload, self.windows_env()), "chat")
        # no profile folder to name, or one that is not an absolute path: HOME is the fallback, the shared
        # installer's own rule for the hook file, and the store under HOME does not know the chat
        self.assertEqual(Z.zcode_stored_title(payload, self.windows_env(USERPROFILE="")), "")
        self.assertEqual(Z.zcode_stored_title(payload, self.windows_env(USERPROFILE="relative/profile")), "")
        self.assertEqual(Z._home(self.windows_env()), self.profile)

    def test_where_the_platform_has_a_home_the_home_still_rules(self) -> None:
        self.assertEqual(Z.store_file(self.env()), self.store)
        self.assertEqual(Z.store_file(self.env(OS="Windows_NT")), self.store)


class PayloadSpellings(Base):
    """The installed CLI names the chat `session_id` or `sessionId`;  either finds the same store row."""

    def test_either_spelling_finds_the_store_row(self) -> None:
        sid = sess(62)
        self.add_session(sid, title="Words")
        for payload in ({"session_id": sid}, {"sessionId": sid}, {"sessionId": sid, "session_id": sid}):
            self.assertEqual(Z.zcode_session_id(payload, self.env()), sid)
            self.assertEqual(Z.zcode_stored_title(payload, self.env()), "Words")
            self.assertEqual(Z.zcode_kind(payload, self.env()), "chat")

    def test_the_hook_takes_a_letter_for_either_spelling(self) -> None:
        registry = self.registry()
        for sid, payload in ((sess(63), {"session_id": sess(63)}), (sess(64), {"sessionId": sess(64)})):
            self.add_session(sid, title="Words")
            code, out = self.run_hook({**payload, "hook_event_name": "SessionStart", "source": "startup"})
            self.assertEqual(code, 0)
            record = registry.lookup("zcode", "mac", "default", sid)
            self.assertTrue(record, out)
            self.assertRegex(record["label"], PAIR)


class AwsHost(Base):
    """The intermittent Windows host (AFC-1068):  a hook installed `--location aws` registers the chat there,
    titles it with the `A` host code and records its thread link, and nowhere else."""

    def env_with_link(self) -> dict[str, str]:
        return self.env(
            SESSION_LETTER_LOCATION="aws",
            SIMPLE_TOOLS_OPERATOR_REGISTRY_INFISICAL_TOKEN="fake.bootstrap",
            INFISICAL_TOKEN="fake.project", INFISICAL_AI_FLEET_COORDINATOR_TOKEN="fake.afc",
            FLEET_RECALL_INFISICAL_TOKEN="fake.recall",
        )

    def test_a_hook_on_aws_registers_there_and_titles_with_the_host_code(self) -> None:
        sid = sess(65)
        self.add_session(sid, title="AWS Fleet Setup")
        code, out = self.run_hook(
            {"session_id": sid, "hook_event_name": "SessionStart", "source": "startup"},
            location="aws",
            env=self.env_with_link(),
        )
        self.assertEqual(code, 0)
        rows = dict((r[0], (r[1], r[2])) for r in self.rows())
        self.assertRegex(rows[sid][0], r"^[A-Z]{2}\.1\.A: AWS Fleet Setup$")
        self.assertEqual(rows[sid][1], "custom")
        registry = self.registry()
        record = registry.lookup("zcode", "aws", "default", sid)
        self.assertTrue(record, out)
        self.assertIsNone(registry.lookup("zcode", "server", "default", sid))
        self.assertIsNone(registry.lookup("zcode", "mac", "default", sid))
        connection = sqlite3.connect(self.db)
        try:
            row = connection.execute(
                "SELECT thread_link FROM sessions WHERE native_session_id = ?", (sid,)
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row[0], "zcode://session/%s" % sid)


class RenameReadback(Base):
    """A rename counts only when a reader of its own finds the new title in the store after the write (AFC-1068)."""

    def request(self, sid: str, env: dict[str, str] | None = None, **fields) -> PL.TitleRequest:
        values = dict(
            platform=Z.PLATFORM,
            session_id=sid,
            label="AA",
            title="AA.1.M: Words",
            words="Words",
            current="Words",
            reason="start",
            data={},
            env=env if env is not None else self.env(),
        )
        values.update(fields)
        return PL.TitleRequest(**values)

    def test_a_rename_counts_once_a_reader_of_its_own_finds_the_title(self) -> None:
        sid = sess(67)
        self.add_session(sid, title="Words")
        self.assertTrue(Z.zcode_rename(self.request(sid)))
        rows = dict((r[0], (r[1], r[2])) for r in self.rows())
        self.assertEqual(rows[sid], ("AA.1.M: Words", "custom"))

    def test_a_title_replaced_before_the_readback_is_not_reported_saved(self) -> None:
        sid = sess(68)
        self.add_session(sid, title="Words")
        looked = []

        def replaced(path: str, who: str, **left: float) -> str:
            looked.append((path, who))  # the app put its own title back between the write and the read
            return "Words"

        with mock.patch.object(Z, "_saved_title", replaced):
            self.assertFalse(Z.zcode_rename(self.request(sid)))
        self.assertEqual(looked, [(self.store, sid)])

    def test_no_link_is_recorded_for_a_title_that_did_not_stick(self) -> None:
        sid = sess(69)
        self.add_session(sid, title="Words")
        record = mock.Mock(return_value={})
        request = self.request(sid, record_thread_link=record)
        with mock.patch.object(Z, "_saved_title", lambda path, who, **left: ""):
            self.assertFalse(Z.zcode_rename(request))
        record.assert_not_called()

    def test_a_readback_that_cannot_open_the_store_is_not_proof(self) -> None:
        self.assertEqual(Z._saved_title(os.path.join(self.tmp.name, "nowhere.sqlite"), sess(70)), "")

    def test_the_readback_waits_only_for_what_is_left_of_the_rename_deadline(self) -> None:
        sid = sess(70)
        self.add_session(sid, title="Words")
        clock = [1000.0]
        waits = []
        connect = sqlite3.connect

        def timed(database, *args, **options):
            waits.append(options.get("timeout"))
            if "mode=ro" not in str(database):
                clock[0] += 6.0  # the write took six of the rename's eight seconds
            return connect(database, *args, **options)

        with mock.patch.object(Z.time, "monotonic", lambda: clock[0]), mock.patch.object(
            Z.sqlite3, "connect", timed
        ):
            self.assertTrue(Z.zcode_rename(self.request(sid)))
        self.assertEqual(waits, [5, 4.0, 2.0])  # the look-up read, the write, then a two-second read-back
        rows = dict((r[0], (r[1], r[2])) for r in self.rows())
        self.assertEqual(rows[sid], ("AA.1.M: Words", "custom"))

    def test_no_second_write_starts_once_the_deadline_is_spent(self) -> None:
        sid = sess(71)
        self.add_session(sid, title="Words")
        clock = [1000.0]
        waits = []
        connect = sqlite3.connect

        def busy(database, *args, **options):
            if "mode=ro" in str(database):
                return connect(database, *args, **options)
            waits.append(options.get("timeout"))
            clock[0] += Z.RENAME_SECONDS  # the first write waited out the whole rename on a busy store
            raise sqlite3.OperationalError("database is locked")

        with mock.patch.object(Z.time, "monotonic", lambda: clock[0]), mock.patch.object(
            Z.sqlite3, "connect", busy
        ):
            self.assertFalse(Z.zcode_rename(self.request(sid)))
        self.assertEqual(waits, [Z.RENAME_ATTEMPT_SECONDS])  # one write, and none once the deadline is spent

    def test_a_first_attempt_that_spends_its_share_still_leaves_the_retry(self) -> None:
        sid = sess(72)
        self.add_session(sid, title="Words")
        clock = [1000.0]
        waits = []
        connect = sqlite3.connect
        calls = [0]

        def busy_then_clear(database, *args, **options):
            if "mode=ro" in str(database):
                return connect(database, *args, **options)
            calls[0] += 1
            waits.append(options.get("timeout"))
            if calls[0] == 1:
                clock[0] += Z.RENAME_SECONDS / 2  # the first attempt waited out its whole share
                raise sqlite3.OperationalError("database is locked")
            return connect(database, *args, **options)

        with mock.patch.object(Z.time, "monotonic", lambda: clock[0]), mock.patch.object(
            Z.sqlite3, "connect", busy_then_clear
        ):
            self.assertTrue(Z.zcode_rename(self.request(sid)))
        self.assertEqual(calls[0], 2)  # the retry ran on the half the first attempt could not spend
        self.assertEqual(waits, [Z.RENAME_ATTEMPT_SECONDS, Z.RENAME_ATTEMPT_SECONDS])

    def test_the_commit_wait_is_cut_to_what_is_left_of_the_attempts_share(self) -> None:
        sid = sess(73)
        self.add_session(sid, title="Words")
        clock = [1000.0]
        pragmas = []
        connect = sqlite3.connect

        class Recording:
            def __init__(self, conn):
                self._conn = conn

            def execute(self, sql, *args):
                if str(sql).startswith("PRAGMA busy_timeout"):
                    pragmas.append(int(str(sql).rsplit("=", 1)[1]))
                return self._conn.execute(sql, *args)

            def commit(self):
                return self._conn.commit()

            def close(self):
                return self._conn.close()

        def timed(database, *args, **options):
            conn = connect(database, *args, **options)
            if "mode=ro" in str(database):
                return conn
            clock[0] += 3.0  # the write's own wait took three of its four-second share
            return Recording(conn)

        with mock.patch.object(Z.time, "monotonic", lambda: clock[0]), mock.patch.object(
            Z.sqlite3, "connect", timed
        ):
            self.assertTrue(Z.zcode_rename(self.request(sid)))
        self.assertEqual(pragmas, [1000])  # one second of the share left for the commit's wait


class StandaloneThreadLink(Base):
    """A caller that builds its own `TitleRequest` has no identity-bound recorder, so it names the location itself
    (`_standalone_location`):  the environment's word, then the host code on the title, and never a guess on
    Windows."""

    def request(self, sid: str, prefix: str = "", env: dict[str, str] | None = None) -> PL.TitleRequest:
        return PL.TitleRequest(
            platform=Z.PLATFORM,
            session_id=sid,
            label="AA",
            title=prefix + "Words",
            words="Words",
            current="Words",
            reason="start",
            data={},
            env=env if env is not None else self.env(),
            prefix=prefix,
        )

    def test_the_environment_names_the_location(self) -> None:
        env = self.env(SESSION_LETTER_LOCATION="aws")
        self.assertEqual(Z._standalone_location(env, self.request(sess(71), env=env)), "aws")

    def test_the_titles_own_host_code_names_the_location(self) -> None:
        env = self.env(OS="Windows_NT")
        for prefix, place in (
            ("AA.1.A: ", "aws"), ("BB.2.S: ", "server"), ("AA.1.M: ", "mac"), ("CC.1.C: ", "cloud"),
        ):
            self.assertEqual(Z._standalone_location(env, self.request(sess(71), prefix, env)), place)

    def test_nothing_is_guessed_on_windows(self) -> None:
        env = self.env(OS="Windows_NT", SESSION_LETTER_LOCATION="")
        for prefix in ("", "AA: ", "AA.4: ", "??: "):
            self.assertEqual(Z._standalone_location(env, self.request(sess(71), prefix, env)), "")

    def test_an_aws_title_sends_its_update_with_the_aws_location(self) -> None:
        from simple_tools import registry_api as RA

        sid = sess(72)
        self.add_session(sid, title="Words")
        env = self.env(OS="Windows_NT", SESSION_LETTER_LOCATION="")
        with mock.patch.object(RA, "base_url", return_value="http://127.0.0.1:1"), mock.patch.object(
            RA, "call", return_value={}
        ) as call:
            self.assertTrue(Z.zcode_rename(self.request(sid, "AA.1.A: ", env)))
        self.assertEqual(call.call_args.args[1], "update")
        self.assertEqual(call.call_args.args[2]["location"], "aws")
        self.assertEqual(call.call_args.args[2]["thread_link"], "zcode://session/%s" % sid)

    def test_an_unstated_location_on_windows_sends_nothing(self) -> None:
        from simple_tools import registry_api as RA

        sid = sess(73)
        self.add_session(sid, title="Words")
        env = self.env(OS="Windows_NT", SESSION_LETTER_LOCATION="")
        said = io.StringIO()
        with mock.patch.object(RA, "base_url", return_value="http://127.0.0.1:1"), mock.patch.object(
            RA, "call", return_value={}
        ) as call, mock.patch("sys.stderr", said):
            self.assertTrue(Z.zcode_rename(self.request(sid, "", env)))
        call.assert_not_called()
        self.assertIn("thread-link update skipped", said.getvalue())
