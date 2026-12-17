"""AFC-976:  CLAUDE's origin claims come from Claude Code's live session record.

These tests live apart from test_native_origin_capture.py, whose exact bytes are a
digest-pinned reviewed secret-scan fixture (see scripts/simple_tools/secretscan.py and
docs/security/reviewed-fixtures/native-origin-capture-probe-2026-11-25.md), so that file
stays byte-identical to its reviewed state.
"""

import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "capture", Path(__file__).with_name("assigned-hosted-stdio.py")
)
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)


CLAUDE_SID = "5e55105a-0000-4000-8000-000000000000"
SIBLING_SID = "5e55105a-0000-4000-8000-000000000001"
CLAUDE_PID = 4242
SHELL_PID = 4343
ADAPTER_PID = 4444


class ClaudeRecordOrigin(unittest.TestCase):
    """AFC-976:  CLAUDE's origin is the live session record Claude Code keeps for the process the
    transport runs under (~/.claude/sessions/<pid>.json, pid and start time checked), read on
    every call, plus the chat's own letter note.  Never a tool argument, never an environment
    value, never another platform's per-call context."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.proc = Path(self.tmp.name) / "proc"
        self.letters = self.home / ".simple-tools/CLAUDE/letters"
        self.letters.mkdir(parents=True)
        self.sessions = self.home / ".claude/sessions"
        self.sessions.mkdir(parents=True)
        for folder in (
            self.home,
            self.home / ".simple-tools",
            self.home / ".simple-tools/CLAUDE",
            self.letters,
            self.home / ".claude",
            self.sessions,
        ):
            folder.chmod(0o700)
        self.env = {"HOME": str(self.home)}
        self.parent = CLAUDE_PID
        saved = (M._getppid, M.PROC_ROOT)
        self.addCleanup(
            lambda: (setattr(M, "_getppid", saved[0]), setattr(M, "PROC_ROOT", saved[1]))
        )
        M._getppid = lambda: self.parent
        M.PROC_ROOT = str(self.proc)
        self.process(CLAUDE_PID, 1, "777")
        self.record(CLAUDE_PID, CLAUDE_SID, "777")
        self.note(CLAUDE_SID)

    def process(self, pid, ppid, start):
        folder = self.proc / str(pid)
        folder.mkdir(parents=True, exist_ok=True)
        fields = ["S", str(ppid)] + ["0"] * 17 + [start] + ["0"] * 5
        (folder / "stat").write_text("%d (a b) c) %s\n" % (pid, " ".join(fields)))

    def record(self, file_pid, sid, start, **over):
        body = dict(pid=file_pid, sessionId=sid, procStart=start, startedAt=1, kind="interactive")
        body.update(over)
        path = self.sessions / ("%d.json" % file_pid)
        path.write_text(json.dumps(body))
        path.chmod(0o664)  # what Claude Code writes, inside its own 0700 folder
        return path

    def note(self, sid, **over):
        body = dict(
            session_id=sid,
            platform="claude",
            state="open",
            label="PP",
            generation=2,
            touched_at=50.0,
        )
        body.update(over)
        path = self.letters / (sid + ".json")
        path.write_text(json.dumps(body))
        path.chmod(0o600)
        return path

    def claims(self, meta=None, env=None):
        return M.native_origin_claims(self.env if env is None else env, "CLAUDE", meta)

    WANT = dict(
        origin_session_claim=CLAUDE_SID, origin_letter_claim="PP", origin_generation_claim=2
    )

    def test_claims_come_from_the_parents_live_record_and_the_note(self):
        for meta in (None, {}, {"progressToken": 3}):
            with self.subTest(meta=meta):
                self.assertEqual(self.claims(meta), self.WANT)

    def test_an_environment_session_id_is_never_read(self):
        # A chat's shell started the transport with a sibling's id in its environment:  the
        # record of the chat that really runs it decides, so the sibling is never claimed.
        self.note(SIBLING_SID, label="QQ", generation=5)
        forged = dict(self.env, CLAUDE_CODE_SESSION_ID=SIBLING_SID)
        self.assertEqual(self.claims(env=forged), self.WANT)
        # With no record at all, the environment value is not a fallback.
        self.parent = ADAPTER_PID
        self.process(ADAPTER_PID, 1, "5")
        self.assertEqual(self.claims(env=forged), {})

    def test_a_chat_switched_in_place_claims_the_chat_it_holds_now(self):
        # The record is read on every call:  after /clear or /resume the process's record names
        # its new chat, and nothing fixed at startup is used.
        self.note(SIBLING_SID, label="QQ", generation=5)
        self.assertEqual(self.claims(), self.WANT)
        self.record(CLAUDE_PID, SIBLING_SID, "777")
        self.assertEqual(
            self.claims(),
            dict(
                origin_session_claim=SIBLING_SID,
                origin_letter_claim="QQ",
                origin_generation_claim=5,
            ),
        )
        # A new chat that holds no letter note yet claims nothing.
        self.record(CLAUDE_PID, "5e55105a-0000-4000-8000-0000000000ff", "777")
        self.assertEqual(self.claims(), {})

    def test_a_note_whose_chat_ended_after_its_last_start_holds(self):
        # The hooks saw this chat end and no start since:  a record still naming it is stale.
        for ended in (dict(reason="other", at=60.0), dict(reason="resume", at=50.0), "x", dict()):
            with self.subTest(ended=ended):
                self.note(CLAUDE_SID, ended=ended)
                self.assertEqual(self.claims(), {})
        # Ended once, then started again (a resumed chat's start stamps touched_at later).
        self.note(CLAUDE_SID, ended=dict(reason="other", at=40.0))
        self.assertEqual(self.claims(), self.WANT)

    def test_the_shell_route_walks_up_to_its_own_chat_only(self):
        # A chat's own Bash ran the launcher:  transport -> shell -> Claude.  It finds the record of
        # the chat it runs in, never any other.
        self.parent = SHELL_PID
        self.process(SHELL_PID, CLAUDE_PID, "900")
        self.assertEqual(self.claims(), self.WANT)
        # Past RECORD_MAX_HOPS processes up, nothing is claimed.
        chain = [5000 + i for i in range(M.RECORD_MAX_HOPS)]
        for pid, ppid in zip(chain, chain[1:] + [CLAUDE_PID]):
            self.process(pid, ppid, "1")
        self.parent = chain[0]
        self.assertEqual(self.claims(), {})

    def test_a_detached_transport_claims_nothing(self):
        for parent in (ADAPTER_PID, 1, 0):
            with self.subTest(parent=parent):
                self.parent = parent
                self.process(ADAPTER_PID, 1, "5")
                self.assertEqual(self.claims(), {})

    def test_a_record_left_by_a_reused_pid_or_a_bad_record_holds(self):
        cases = (
            dict(procStart="778"),  # an earlier process that had this pid
            dict(pid=CLAUDE_PID + 1),
            dict(sessionId=CLAUDE_SID.upper()),
            dict(sessionId="sess_" + CLAUDE_SID),
            dict(sessionId=7),
        )
        for over in cases:
            with self.subTest(over=over):
                self.record(CLAUDE_PID, over.pop("sessionId", CLAUDE_SID), "777", **over)
                self.assertEqual(self.claims(), {})
        path = self.record(CLAUDE_PID, CLAUDE_SID, "777")
        path.write_text("{not json")
        self.assertEqual(self.claims(), {})
        path.unlink()
        path.symlink_to(self.record(CLAUDE_PID + 9, CLAUDE_SID, "777"))
        self.assertEqual(self.claims(), {})

    def test_an_invalid_record_below_the_chat_stops_the_walk(self):
        # transport -> nested process whose record fails -> Claude:  the walk never falls
        # through to the outer chat's record.
        self.parent = SHELL_PID
        self.process(SHELL_PID, CLAUDE_PID, "900")
        self.assertEqual(self.claims(), self.WANT)  # no record file:  passed
        for over in (dict(procStart="901"), dict(pid=SHELL_PID + 1), dict(sessionId=7)):
            with self.subTest(over=over):
                self.record(SHELL_PID, over.pop("sessionId", SIBLING_SID), "900", **over)
                self.assertEqual(self.claims(), {})
        path = self.sessions / ("%d.json" % SHELL_PID)
        path.write_text("{not json")
        self.assertEqual(self.claims(), {})
        path.unlink()
        path.symlink_to(self.record(CLAUDE_PID + 9, CLAUDE_SID, "777"))
        self.assertEqual(self.claims(), {})
        path.unlink()
        self.assertEqual(self.claims(), self.WANT)

    def test_a_writable_records_folder_holds(self):
        self.sessions.chmod(0o777)
        self.addCleanup(self.sessions.chmod, 0o700)
        self.assertEqual(self.claims(), {})

    def test_no_proc_means_the_parent_itself_only(self):
        # The Mac:  no /proc, so no start time to check and no walk up the tree.
        M.PROC_ROOT = str(self.proc / "absent")
        self.assertEqual(self.claims(), self.WANT)
        self.parent = SHELL_PID
        self.assertEqual(self.claims(), {})

    def test_another_platforms_per_call_context_holds(self):
        for meta in (
            {"threadId": CLAUDE_SID},
            {"x-codex-turn-metadata": {}},
            {"com.simplewithus/native-origin/1": {}},
            {"com.zcode/request-context": {}},
        ):
            with self.subTest(meta=meta):
                self.assertEqual(self.claims(meta), {})

    def test_note_must_be_this_open_claude_chat(self):
        for over in (
            dict(platform="codex"),
            dict(state="closed"),
            dict(session_id="other"),
            dict(label="P"),
            dict(generation=0),
        ):
            with self.subTest(over=over):
                self.note(CLAUDE_SID, **over)
                self.assertEqual(self.claims(), {})

    def test_record_rows_are_only_for_the_identity_that_owns_them(self):
        for identity in ("CODEX", "MM", "AG", "ZC"):
            with self.subTest(identity=identity):
                self.assertEqual(M.native_origin_claims(self.env, identity, None), {})
                self.assertEqual(M.native_origin_claims(self.env, identity, {}), {})

    def test_open_pr_stamps_record_claims_and_drops_model_written_ones(self):
        sent = []

        class Response(io.BytesIO):
            status = 200
            headers = {"Content-Type": "application/json"}

        def opener(req, **kw):
            sent.append(json.loads(req.data))
            return Response(b'{"jsonrpc":"2.0","id":7,"result":{"content":[]}}')

        adapter = M.Adapter("sbt_claude_" + "a" * 43, opener, env=self.env)
        message = dict(
            jsonrpc="2.0",
            id=7,
            method="tools/call",
            params=dict(
                name="gr_open_pr",
                arguments=dict(
                    repo="example/x",
                    origin_session_claim="model-written-0000",
                    origin_letter_claim="ZZ",
                    origin_generation_claim=99,
                ),
            ),
        )
        adapter.call(message)
        a = sent[-1]["params"]["arguments"]
        self.assertEqual(a["origin_session_claim"], CLAUDE_SID)
        self.assertEqual(a["origin_letter_claim"], "PP")
        self.assertEqual(a["origin_generation_claim"], 2)
        self.assertEqual(a["identity"], "CLAUDE")
        # No note:  the model's own claims are still dropped, and nothing is invented.
        (self.letters / (CLAUDE_SID + ".json")).unlink()
        adapter.call(message)
        self.assertFalse(any(k.startswith("origin_") for k in sent[-1]["params"]["arguments"]))

    def test_sources_are_named_by_mechanism_not_by_seat(self):
        kinds = {"meta-thread-id", "meta-native-origin-v1", "parent-session-record"}
        for identity, (platform, kind, _detail) in M.ORIGIN_SOURCES.items():
            with self.subTest(identity=identity):
                self.assertIn(kind, kinds)
                self.assertTrue(platform and platform.islower())

    @unittest.skipUnless(Path("/proc/self/stat").exists(), "needs /proc")
    def test_start_time_agrees_with_claude_wake(self):
        # One join:  the start time read here is the one claude_wake checks a record against.
        import os
        import sys

        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from simple_tools import claude_wake

        saved = M.PROC_ROOT
        M.PROC_ROOT = "/proc"
        try:
            start = M._proc_stat_fields(os.getpid())[19]
        finally:
            M.PROC_ROOT = saved
        self.assertTrue(claude_wake._alive(os.getpid(), start))
        self.assertFalse(claude_wake._alive(os.getpid(), start + "1"))


if __name__ == "__main__":
    unittest.main()
