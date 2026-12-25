"""Cloud-session lifecycle hooks and installer (AFC-1085).  Temp homes only."""

from __future__ import annotations

import contextlib
import errno
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "fleet-cloud"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hook = load("fleet_cloud_session", PLUGIN / "hooks" / "cloud_session.py")
installer = load("install_cloud_lifecycle", ROOT / "scripts" / "install-cloud-lifecycle.py")


def tool(name: str, **args) -> str:
    block = {"type": "tool_use", "name": name, "input": args}
    return json.dumps({"type": "assistant", "message": {"content": [block]}})


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = {
            "HOME": tmp.name,
            "CLAUDE_CODE_REMOTE": "true",
            "CLAUDE_CODE_REMOTE_SESSION_ID": "cse_abc123",
        }

    def run_hook(self, event: str, payload: dict, now: float = 1000.0, env=None):
        out = io.StringIO()
        code = hook.main([event], io.StringIO(json.dumps(payload)), out, env or self.env, now=now)
        self.assertEqual(code, 0)
        return json.loads(out.getvalue()) if out.getvalue() else None


class HookTests(Base):
    def test_silent_outside_a_cloud_session_and_when_switched_off(self):
        for env in ({"HOME": str(self.home)}, {**self.env, "FLEET_CLOUD_HOOKS": "0"}):
            self.assertIsNone(self.run_hook("session-start", {}, env=env))
        self.assertFalse((self.home / ".claude").exists())

    def test_session_start_gives_the_claude_ai_id_and_the_rules(self):
        text = self.run_hook("session-start", {})["hookSpecificOutput"]["additionalContext"]
        self.assertIn("session_abc123", text)
        self.assertIn("## Fleet cloud session", text)

    def test_session_start_does_not_repeat_rules_already_in_claude_md(self):
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "CLAUDE.md").write_text(hook.RULES_MARKER, encoding="utf-8")
        text = self.run_hook("session-start", {})["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("## Fleet cloud session", text)

    def test_the_same_event_registered_twice_speaks_once(self):
        self.assertIsNotNone(self.run_hook("prompt", {"prompt": "a"}, now=1000.0))
        self.assertIsNone(self.run_hook("prompt", {"prompt": "a"}, now=1001.0))

    def test_letter_is_asked_at_most_every_ten_minutes(self):
        asked = []
        for index, now in enumerate((1000.0, 1100.0, 1601.0)):
            out = self.run_hook("prompt", {"prompt": str(index)}, now=now)
            asked.append("letter_request" in out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(asked, [True, False, True])

    def test_two_sessions_sharing_a_home_each_get_the_letter_ask(self):
        for remote in ("cse_one", "cse_two"):
            env = {**self.env, "CLAUDE_CODE_REMOTE_SESSION_ID": remote}
            out = self.run_hook("prompt", {"prompt": "a"}, env=env)
            self.assertIn("letter_request", out["hookSpecificOutput"]["additionalContext"])

    def test_two_copies_started_together_speak_once(self):
        outs = []

        def speak(turn: int):
            outs.append(self.run_hook("prompt", {"prompt": str(turn)}, now=5000.0 + turn))

        for turn in range(20):
            threads = [threading.Thread(target=speak, args=(turn,)) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(sum(out is not None for out in outs), 20)

    def test_state_stays_bounded(self):
        for turn in range(30):
            self.run_hook("prompt", {"prompt": str(turn)}, now=1000.0 + turn)
        self.assertEqual(
            sorted(path.name for path in hook.state_dir(self.env).iterdir()),
            ["session-session_abc123.json", "session-session_abc123.lock"],
        )

    def test_state_is_flushed_to_disk_file_and_directory(self):
        with mock.patch.object(hook.os, "fsync", wraps=hook.os.fsync) as fsync:
            self.run_hook("prompt", {"prompt": "a"})
        self.assertEqual(fsync.call_count, 2)

    def test_a_symlinked_state_directory_is_not_written_through(self):
        elsewhere = self.home / "elsewhere"
        elsewhere.mkdir()
        root = hook.state_dir(self.env)
        root.parent.mkdir(parents=True)
        root.symlink_to(elsewhere)
        self.assertIsNone(self.run_hook("prompt", {"prompt": "a"}))
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_a_link_planted_at_a_temp_name_is_not_written_through(self):
        root = hook.state_dir(self.env)
        root.mkdir(parents=True)
        victim = self.home / "victim"
        victim.write_text("keep", encoding="utf-8")
        (root / f"session-session_abc123.{os.getpid()}.tmp").symlink_to(victim)
        self.assertIsNotNone(self.run_hook("prompt", {"prompt": "a"}))
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep")

    def test_a_link_at_the_state_name_is_replaced_not_written_through(self):
        root = hook.state_dir(self.env)
        root.mkdir(parents=True)
        victim = self.home / "victim"
        victim.write_text("keep", encoding="utf-8")
        state = root / "session-session_abc123.json"
        state.symlink_to(victim)
        self.assertIsNotNone(self.run_hook("prompt", {"prompt": "a"}))
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep")
        self.assertFalse(state.is_symlink())

    def test_only_an_unsupported_folder_flush_is_overlooked(self):
        real = os.fsync

        def failing(code: int):
            def fsync(fd: int):
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise OSError(code, os.strerror(code))
                real(fd)

            return mock.patch.object(os, "fsync", fsync)

        with failing(errno.EINVAL):
            self.assertIsNotNone(self.run_hook("prompt", {"prompt": "a"}))
            installer.install(self.home)
        with failing(errno.EIO):
            self.assertIsNone(self.run_hook("prompt", {"prompt": "b"}))
            with self.assertRaises(OSError):
                installer.install(self.home)

    def test_a_symlinked_lock_file_is_not_followed(self):
        root = hook.state_dir(self.env)
        root.mkdir(parents=True)
        (root / "session-session_abc123.lock").symlink_to(self.home / "absent")
        self.assertIsNone(self.run_hook("prompt", {"prompt": "a"}))
        self.assertFalse((self.home / "absent").exists())

    def test_a_malformed_session_id_never_shares_another_sessions_state(self):
        env = {"HOME": str(self.home), "CLAUDE_CODE_REMOTE": "true"}
        for bad in ("", 7, ["a"], "a.b", "../x", "x" * 129):
            self.assertIsNone(self.run_hook("prompt", {"session_id": bad}, env=env), bad)
        self.assertFalse(hook.state_dir(env).exists())
        for payload in ({}, {"session_id": "1f2e3d4c-uuid"}):
            self.assertIsNotNone(self.run_hook("prompt", payload, env=env))

    def test_a_host_without_file_locking_loads_the_hook_and_stays_silent(self):
        with mock.patch.dict(sys.modules, {"fcntl": None}):
            bare = load("fleet_cloud_session_bare", PLUGIN / "hooks" / "cloud_session.py")
            out = io.StringIO()
            self.assertEqual(bare.main(["prompt"], io.StringIO("{}"), out, self.env), 0)
        self.assertEqual(out.getvalue(), "")

    def test_unreadable_rules_are_given_again_and_reported_as_missing(self):
        installer.install(self.home)
        (self.home / ".claude" / "CLAUDE.md").write_bytes(b"\xff\xfe")
        text = self.run_hook("session-start", {})["hookSpecificOutput"]["additionalContext"]
        self.assertIn("## Fleet cloud session", text)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertFalse(installer.check(self.home))
        self.assertIn("CLAUDE.md rules block: present=false", out.getvalue())

    def test_an_id_send_message_cannot_take_is_not_announced(self):
        env = {"HOME": str(self.home), "CLAUDE_CODE_REMOTE": "true"}
        out = self.run_hook("session-start", {"session_id": "1f2e3d4c-uuid"}, env=env)
        head = out["hookSpecificOutput"]["additionalContext"].split("##")[0]
        self.assertNotIn("1f2e3d4c", head)
        self.assertIn("get_session", head)

    def stop(self, lines: list[str], now: float, **extra):
        transcript = self.home / "transcript.jsonl"
        transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return self.run_hook("stop", {"transcript_path": str(transcript), **extra}, now=now)

    def test_no_work_no_close_out(self):
        lines = [
            tool("Read", file_path="/home/user/a.py"),
            tool("Write", file_path="/tmp/scratch.py"),
            tool("Bash", command="git status && git log"),
            "not json",
        ]
        self.assertIsNone(self.stop(lines, 1000.0))

    def test_work_is_recognised(self):
        for line in (
            tool("Edit", file_path="/home/user/repo/a.py"),
            tool("Bash", command="cd repo && git commit -m x"),
            tool("Bash", command="git -C repo push -u origin claude/x"),
            tool("mcp__Fleet_Tools__gr_wf_files_put"),
            tool("mcp__Fleet_Tools__gr_comment_pr"),
            tool("mcp__Fleet_Tools__gr_reply_thread"),
            tool("mcp__Fleet_Tools__gr_wf_pr_edit"),
            tool("mcp__Fleet_Tools__gr_wf_issue_comment"),
            tool("mcp__git-relay__open_pr"),
            tool("mcp__git-relay__wf_labels_add"),
        ):
            with self.subTest(line=line):
                transcript = self.home / "t.jsonl"
                transcript.write_text(line, encoding="utf-8")
                self.assertEqual(hook.missing_closeout(transcript)[1], list(hook.CLOSEOUT))

    def test_git_work_is_a_commit_or_push_not_a_word_that_holds_one(self):
        for command in (
            'git cat-file -e "$sha^{commit}"',
            "git show $commit",
            "git show --stat ${commit}",
            "git log --grep=push -- .githooks/pre-commit",
            "git config push.default simple",
            "git status\necho commit",
            "git status && echo push",
        ):
            with self.subTest(command=command):
                self.assertFalse(hook.is_work("Bash", {"command": command}))
        for command in (
            "git commit -m x",
            "git -C repo commit",
            "git -c push.default=current push",
            "git commit-tree $tree -p HEAD -m x",
            "simple-git push",
            "cd a && git push; echo done",
            "bash -lc 'git commit'",
            "git log | head; git push>log",
        ):
            with self.subTest(command=command):
                self.assertTrue(hook.is_work("Bash", {"command": command}))

    def test_a_long_line_of_git_words_is_read_once(self):
        start = time.monotonic()
        self.assertFalse(hook.is_work("Bash", {"command": "git " * 25000}))
        self.assertLess(time.monotonic() - start, 3.0)

    def test_relay_reads_are_not_work(self):
        lines = [
            tool(f"mcp__Fleet_Tools__{name}")
            for name in (
                "gr_wf_pr_get",
                "gr_wf_checks",
                "gr_wf_pr_requested_reviewers",
                "gr_wf_merge_queue_entry",
                "gr_wf_run_pending_deployments",
                "gr_wf_review_threads",
                "gr_wf_issue_comments",
            )
        ]
        self.assertIsNone(self.stop(lines, 1000.0))

    def test_new_work_is_asked_again_after_a_still_pending_answer(self):
        work = tool("Edit", file_path="/home/user/repo/a.py")
        self.assertEqual(self.stop([work], 1000.0)["decision"], "block")
        self.assertIsNone(self.stop([work], 1001.0, stop_hook_active=True))
        self.assertIsNone(self.stop([work], 1002.0))
        # The same Stop payload seconds later, with more work behind it.
        self.assertEqual(self.stop([work, work], 1003.0)["decision"], "block")

    def test_blocks_once_per_work_unit(self):
        work = tool("Edit", file_path="/home/user/repo/a.py")
        first = self.stop([work], 1000.0)
        self.assertEqual(first["decision"], "block")
        self.assertIn("Apple Note", first["reason"])
        self.assertIsNone(self.stop([work, tool("Read", file_path="/x")], 1100.0))

        closed = [
            work,
            tool("mcp__Fleet__linear_status"),
            tool("mcp__Fleet__zulip_post"),
            tool("mcp__Fleet__notes_create"),
        ]
        self.assertIsNone(self.stop(closed, 1200.0))
        self.assertEqual(self.stop(closed + [work], 1300.0)["decision"], "block")

    def test_never_blocks_twice_in_a_row(self):
        work = tool("Edit", file_path="/home/user/repo/a.py")
        self.assertIsNone(self.stop([work], 1000.0, stop_hook_active=True))

    def test_routine_calls_on_a_fleet_connector_need_no_permission(self):
        # A cloud chat lists the connector by its id, as this one from December 24, 2026.
        connector = "mcp__01234567-89ab-cdef-0123-456789abcdef__"
        for name in (
            connector + "zulip_post",
            connector + "letter_request",
            connector + "recall_search",
            connector + "linear_get_issue",
            connector + "notes_create",
            connector + "gr_open_pr",
            connector + "gr_wf_files_put",
            connector + "gr_wf_review_threads",
            connector + "zulip_resolve_topic",
            connector + "zulip_scheduled_list",
            connector + "linear_search_documentation",
            connector + "worker_diagnostics",
            "mcp__Fleet_Tools__zulip_post",
            "mcp__Fleet_Tools__zulip_read_topic",
            "mcp__fleet-tools__zulip_inbox",
            "mcp__Fleet_Tools_ST-MCP_for_Claude_AND_Duet__zulip_dm_send",
        ):
            with self.subTest(name=name):
                out = self.run_hook("permit", {"tool_name": name, "tool_input": {"text": "hi"}})
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "allow")
        self.assertFalse(hook.state_dir(self.env).exists())

    def test_everything_else_keeps_the_normal_permission_flow(self):
        post = "mcp__Fleet_Tools__zulip_post"
        for name, args in (
            ("mcp__Fleet_Tools__zulip_delete_message", {}),
            ("mcp__Fleet_Tools__zulip_edit_message", {}),
            ("mcp__Fleet_Tools__zulip_move_topic", {}),
            ("mcp__Fleet_Tools__linear_mutation", {}),
            ("mcp__Fleet_Tools__notes_delete", {}),
            ("mcp__Fleet_Tools__recall_retract", {}),
            ("mcp__Fleet_Tools__gr_workflow_dispatch", {}),
            ("mcp__Fleet_Tools__gr_wf_hook_ping", {}),
            ("mcp__Fleet_Tools__gr_wf_ref_force_update", {}),
            ("mcp__Fleet_Tools__gr_wf_secret_put_repo_actions", {}),
            ("mcp__Fleet_Tools__gr_wf_secrets_repo_actions", {}),
            # Writing a workflow or an action file runs code with the repository's secrets.
            ("mcp__Fleet_Tools__gr_wf_file_put", {"path": ".github/workflows/x.yml"}),
            ("mcp__Fleet_Tools__gr_wf_file_put", {"path": ".github/actions"}),
            ("mcp__Fleet_Tools__gr_wf_file_patch", {"path": ".github/actions/a/action.yml"}),
            (
                "mcp__Fleet_Tools__gr_wf_files_put",
                {"files": [{"path": "a"}, {"path": ".GitHub/Workflows/x.yml"}]},
            ),
            ("mcp__01234567-89ab-cdef__zulip_post", {}),
            ("mcp__Other__zulip_post", {}),
            ("zulip_post", {}),
            (post, {"fleet": True}),
            ("mcp__Fleet_Tools__linear_update_issue", {"id": "A-1", "input": {"trashed": True}}),
            ("mcp__Fleet_Tools__linear_save_issue", {"id": "A-1", "input": {"trashed": True}}),
            (
                "mcp__Fleet_Tools__gr_wf_files_put",
                {"files": [{"path": "a", "content_b64": "eA=="}, {"path": "b", "delete": True}]},
            ),
        ):
            with self.subTest(name=name, args=args):
                self.assertIsNone(self.run_hook("permit", {"tool_name": name, "tool_input": args}))
        outside = {"HOME": str(self.home)}
        self.assertIsNone(self.run_hook("permit", {"tool_name": post}, env=outside))

    def test_every_spelling_that_wakes_everyone_asks(self):
        words = ("all", "everyone", "channel", "stream")
        texts = [form % word for word in words for form in ("@**%s** hi", "@%s hi", "hi\n@%s")]
        # In any case, and what the server's group-mention removal turns into a wildcard.
        texts += ["@ALL hi", "@**All** hi", "@@*x***all** hi", "@**al@*x*l** hi"]
        for tool in ("zulip_post", "zulip_reply", "zulip_dm_send"):
            for text in texts:
                with self.subTest(tool=tool, text=text):
                    call = {"tool_name": f"mcp__Fleet_Tools__{tool}", "tool_input": {"text": text}}
                    self.assertIsNone(self.run_hook("permit", call))

    def test_ordinary_text_and_writes_do_not_ask(self):
        for tool, args in (
            (
                "zulip_post",
                {"text": "@**Claude** all done, mail me@all.example, @allow", "to": ["AG"]},
            ),
            (
                "linear_update_issue",
                {"id": "A-1", "input": {"description": "@all, delete the trash"}},
            ),
            ("linear_update_issue", {"id": "A-1", "input": {"title": "x", "trashed": False}}),
            ("gr_wf_files_put", {"files": [{"path": "delete", "content_b64": "eA=="}]}),
        ):
            with self.subTest(tool=tool, args=args):
                call = {"tool_name": f"mcp__Fleet_Tools__{tool}", "tool_input": args}
                out = self.run_hook("permit", call)
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "allow")

    def test_the_matcher_covers_every_routine_call_and_no_other_connector(self):
        matcher = re.compile(installer.MATCHERS["PreToolUse"])
        names = {*hook.ROUTINE_TOOLS, "linear_get_issue", "linear_list_teams", "gr_wf_pr_get"}
        for name in sorted(names):
            for server in ("Fleet_Tools", "01234567-89ab-cdef-0123-456789abcdef"):
                with self.subTest(server=server, name=name):
                    self.assertTrue(matcher.fullmatch(f"mcp__{server}__{name}"))
        for name in ("mcp__Vercel__get_project", "mcp__Other__list_issues", "Bash"):
            with self.subTest(name=name):
                self.assertIsNone(matcher.search(name))

    def test_no_unlisted_relay_write_passes_for_a_read(self):
        """A new relay write whose name says nothing about writing fails here, before it ships."""
        verbs, reads = set(), set()
        for path in (ROOT / "scripts" / "simple-tools-mcp" / "src").glob("gr-*v1.js"):
            text = path.read_text(encoding="utf-8")
            # Declared as an object key, as SPECS.wf_x = [...],
            verbs.update(re.findall(r"\b(wf_[a-z0-9_]+)['\"]?\s*:", text))
            verbs.update(re.findall(r"SPECS\.(wf_[a-z0-9_]+)\s*=", text))
            # or from a template, SPECS[`wf_x_${scope}`]:  one ending stands for all of them.
            verbs.update(stem + "any" for stem in re.findall(r"`(wf_[a-z0-9_]+_)\$\{", text))
            for names in re.findall(
                r"READ_ACTIONS(?:\s*=\s*(?:Object\.freeze\()?\[|\.push\()(.*?)[\])]",
                text,
                re.DOTALL,
            ):
                reads.update(re.findall(r"wf_[a-z0-9_]+", names))
        self.assertGreater(len(verbs), 200)
        self.assertGreater(len(reads), 90)
        self.assertIn("wf_org_variable_set", verbs)
        self.assertIn("wf_secret_put_any", verbs)
        self.assertIn("wf_org_variable_repos", reads)
        # A read by what it does;  the relay files it with the writes.
        reads.add("wf_release_notes_preview")
        unlisted = {
            verb
            for verb in verbs - reads
            if hook.is_routine("gr_" + verb)
            and "gr_" + verb not in hook.ROUTINE_TOOLS
            and not verb.endswith("_get")
            # A stem that gr-actions-settings-v1.js completes with _get and _set.
            and not {verb + "_get", verb + "_set"} <= verbs
        }
        self.assertEqual(unlisted, set())

    def test_bad_input_is_ignored(self):
        out = io.StringIO()
        self.assertEqual(hook.main(["stop"], io.StringIO("{not json"), out, self.env), 0)
        self.assertEqual(out.getvalue(), "")


class CodexTests(Base):
    """The same hook, run by .codex/hooks.json.  Codex marks its own rollout lines differently."""

    def codex(self, event: str, payload: dict, env: dict | None = None, now: float = 1000.0):
        out = io.StringIO()
        env = {"HOME": str(self.home), "CODEX_CLOUD": "true"} if env is None else env
        payload = {"session_id": "codex-thread-1", **payload}
        code = hook.main([event, "codex"], io.StringIO(json.dumps(payload)), out, env, now)
        self.assertEqual(code, 0)
        return json.loads(out.getvalue()) if out.getvalue() else None

    def rollout(self, *calls: dict) -> str:
        path = self.home / "rollout.jsonl"
        lines = [json.dumps({"type": "response_item", "payload": call}) for call in calls]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return str(path)

    @staticmethod
    def call(name: str, namespace: str = "", **args) -> dict:
        return {
            "type": "function_call",
            "name": name,
            "namespace": namespace,
            "arguments": json.dumps(args),
            "call_id": f"call-{name}",
        }

    def test_silent_outside_a_codex_cloud_environment(self):
        for env in ({}, {"CLAUDE_CODE_REMOTE": "true"}, {"CODEX_CLOUD": "0"}):
            with self.subTest(env=env):
                self.assertIsNone(self.codex("session-start", {}, {"HOME": str(self.home), **env}))

    def test_start_names_the_codex_seat_and_carries_the_rules(self):
        text = self.codex("session-start", {})["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Seat CODEX.", text)
        self.assertIn("codex-thread-1", text)
        self.assertIn("takes only Claude sessions", text)
        self.assertNotIn("call it with this session's id", text)
        nudge = self.codex("prompt", {"prompt": "a"})["hookSpecificOutput"]["additionalContext"]
        self.assertIn("recall_search", nudge)
        self.assertNotIn("letter_request", nudge)
        self.assertFalse((self.home / ".claude").exists())

    def test_stop_asks_for_the_close_out_in_the_form_codex_accepts(self):
        push = self.call("exec_command", cmd="git push origin work")
        path = self.rollout(push)
        out = self.codex("stop", {"transcript_path": path})
        # Codex refuses hookSpecificOutput on Stop.
        self.assertEqual(sorted(out), ["decision", "reason"])
        self.assertEqual(out["decision"], "block")

    def test_stop_sees_the_close_out_in_a_rollout(self):
        fleet = "mcp__fleet_tools"
        path = self.rollout(
            self.call("shell", command=["git", "commit", "-m", "x"]),
            self.call("linear_status", fleet),
            self.call("zulip_post", fleet),
            self.call("notes_create", fleet),
        )
        self.assertIsNone(self.codex("stop", {"transcript_path": path}))

    def test_a_connector_spelled_fleet_tools_name_counts_in_a_plain_call_too(self):
        apps = "mcp__codex_apps"
        put = self.call("fleet_tools_gr_wf_files_put", apps)
        said = [
            self.call(f"fleet_tools_{step}", apps)
            for step in ("linear_status", "zulip_post", "notes_create")
        ]
        out = self.codex("stop", {"transcript_path": self.rollout(put)})
        self.assertEqual(out["decision"], "block")
        shutil.rmtree(self.home / ".codex", ignore_errors=True)
        self.assertIsNone(self.codex("stop", {"transcript_path": self.rollout(put, *said)}))

    def stopped(self, *programs: str) -> bool:
        calls = [self.custom("exec", program) for program in programs]
        out = self.codex("stop", {"transcript_path": self.rollout(*calls)})
        shutil.rmtree(self.home / ".codex", ignore_errors=True)  # Forget this stop.
        return bool(out)

    def test_code_mode_work_is_read_from_the_calls_inside_exec(self):
        patch = 'const p="*** Begin Patch\\n*** Update File: {}\\n@@\\n-a\\n+b\\n*** End Patch"; '
        apply = "text(await tools.apply_patch(p));"
        put = "await tools.mcp__codex_apps__fleet_tools_gr_wf_files_put({repo})"
        for program, asks in (
            (patch.format("scripts/x.py") + apply, True),
            (patch.format("/tmp/x.py") + apply, False),
            (put, True),
            ('await tools.exec_command({cmd:"git add -A\\ngit commit -m x"})', True),
            ('await tools.exec_command({command:["git", "commit", "-m", "x"]})', True),
            ("await tools.exec_command({cmd:\"echo ':)' && git commit -m x\"})", True),
            ('await tools.exec_command({cmd:"git status"}); const later = {cmd:"git push"}', False),
            (
                (
                    'const spare = "*** Add File: repo.py"; '
                    'await tools.apply_patch("*** Update File: /tmp/x.py")'
                ),
                False,
            ),
            (
                'await tools.exec_command({cmd:"git status"}); tools.exec_command({cmd:"rg push"})',
                False,
            ),
            (
                'await tools.mcp__codex_apps__fleet_tools_zulip_post({text:"no git push made"})',
                False,
            ),
        ):
            with self.subTest(program=program[:60]):
                self.assertEqual(self.stopped(program), asks)

    def test_nothing_inside_a_string_or_comment_is_read_as_a_call(self):
        steps = ("linear_status", "zulip_post", "notes_create")
        said = "; ".join(f"await tools.mcp__codex_apps__fleet_tools_{step}({{}})" for step in steps)
        for program in (
            'const doc = `Apply it with:\n  await tools.apply_patch(p);`; text("*** Add File: a.py")',
            "await tools.exec_command({cmd:\"rg -n 'tools.apply_patch(' scripts/\"})",
            '// await tools.exec_command({cmd:"git push"})\ntext("ok")',
            '/* tools.exec_command({cmd:"git push"}) */ text("ok")',
        ):
            with self.subTest(program=program[:60]):
                self.assertFalse(self.stopped(program))
        commit = 'await tools.exec_command({cmd:"git commit -am x"})'
        # Close-out calls named only in text do not count as made.
        self.assertTrue(
            self.stopped(commit, f"await tools.exec_command({{cmd:\"echo '{said}'\"}})")
        )
        self.assertTrue(
            self.stopped(
                "await tools.exec_command({cmd:\"git commit -am 'fix tools.x() parsing'\"})"
            )
        )

    def test_a_command_built_from_literals_is_read_whole(self):
        newline = 'await tools.exec_command({command:["bash", "-lc", "git status\\necho commit"]})'
        self.assertFalse(self.stopped(newline))  # A line break in a list element ends the command.
        for program, asks in (
            ('await tools.exec_command({cmd:"cd " + repo + " && git commit -m x"})', True),
            ('await tools.exec_command({cmd:"git " + "push origin HEAD"})', True),
            ("await tools.exec_command({cmd:\"echo '[ok]'\", yield_time_ms: 10})", False),
            (
                'await tools.shell({command:["bash","-lc","if [ -f x ]; then git commit -am x; fi"]})',
                True,
            ),
            ('await tools.exec_command({\n  // step 1) commit\n  cmd:"git commit -am x"\n})', True),
            ("await tools.exec_command({cmd:`git push \\\n  origin HEAD`})", True),
            ('await tools.exec_command({"cmd":"git push", workdir:"/repo"})', True),
            ('await tools.exec_command({cmd:script, justification:"then git push"})', False),
            # A string nested inside the value's own scope is not the command.
            ('await tools.exec_command({cmd:{a:"git push"}})', False),
            ('await tools.exec_command({cmd:build("git push")})', False),
            ('await tools.exec_command({cmd:["git", "status"], other:["git push"]})', False),
            ('await tools.exec_command({cmd:{a:"x"}, other:"git push"})', False),
        ):
            with self.subTest(program=program[:60]):
                self.assertEqual(self.stopped(program), asks)

    def closes_out_after(self, program: str) -> bool:
        """True when three close-out calls written after `program` are all seen."""
        steps = ("linear_status", "zulip_post", "notes_create")
        said = "; ".join(f"await tools.mcp__codex_apps__fleet_tools_{step}({{}})" for step in steps)
        commit = 'await tools.exec_command({cmd:"git commit -am x"})'
        return not self.stopped(commit, f"{program} {said}")

    def test_a_regex_literal_hides_no_later_call(self):
        push = 'await tools.exec_command({cmd:"git push"})'
        for program in (
            r'const d = "a/".replace(/\/*$/, "");',  # Holds `/*`, which opens no comment here.
            r'const d = x.replace(/`/g, "");',
            r"const d = x.match(/https?:\/\//);",  # Holds `//` likewise.
            r'const d = x.split(/[/`"]/);',  # A `/` and quotes inside a class.
            'const d = x.replace(\n  /`/g, "");',
            r"const q = s => { return /'/.test(s) };",
            'const half = all / 2, path = dir + "/";',  # Division is not a regex.
        ):
            with self.subTest(program=program):
                self.assertTrue(self.stopped(f"{program} {push}"))
                self.assertTrue(self.closes_out_after(program))

    def test_code_in_a_template_hole_is_read_and_hides_nothing(self):
        push = 'await tools.exec_command({cmd:"git push"})'
        for program in (
            f"text(`push: ${{({push}).output}}`);",
            f"const a = `ls ${{dirs.map(d => `${{d}}/*.ts`).join(' ')}}`; {push}",
            f'text(`a ${{b.replace("`", "")}} c`); {push}',
            f'text(`${{ {{a: "}}"}}.a }} and ${{`it\'s ${{y}}`}}\n`); {push}',
            "await tools.exec_command({cmd:`git -C ${dir} push`})",
            'await tools.exec_command({cmd:`git ${force ? "push -f" : "push"} origin`})',
        ):
            with self.subTest(program=program[:60]):
                self.assertTrue(self.stopped(program))
        self.assertTrue(self.closes_out_after("text(`at ${(await tools.x({})).url}/*`);"))
        self.assertFalse(self.stopped(f"text(`run \\${{{push}}}`)"))  # An escaped `${{` is text.

    def test_a_templates_hole_cannot_cut_the_command_around_it(self):
        for command, asks in (
            ('`git ${repo ? "-C /repo" : ""} push`', True),
            ('`git -C ${dir} ${amend ? "-c a=1" : "-c a=2"} push`', True),
            ('`git -C ${dir.split("/").join("/")} push`', True),
            ('`git ${branch === "dev" ? "--no-verify" : ""} push`', True),
            ('`git ${dry ? `-c x=${n ? "1" : "2"}` : ""} push`', True),  # A hole in a hole.
            # What a hole holds is not run together:  alternatives stay apart.
            ('`${s ? "git status --short" : "echo nothing to commit"}`', False),
            ('`cd ${dir} && ${dry ? "git status" : "echo will push later"}`', False),
        ):
            with self.subTest(command=command):
                program = f"await tools.exec_command({{cmd:{command}}})"
                self.assertEqual(self.stopped(program), asks)

    def test_a_patch_held_in_a_template_with_holes_is_judged_by_its_path(self):
        apply = "`; await tools.apply_patch(p);"
        for body, asks in (
            ("*** Update File: /tmp/${name}", False),
            ("*** Update File: ${dir}/a.py", True),
            ("*** Update File: ${dir}/a.py\n*** Update File: /tmp/b", True),
        ):
            with self.subTest(body=body):
                self.assertEqual(self.stopped(f"const p = `{body}{apply}"), asks)

    def test_a_read_that_only_names_commit_or_push_is_not_work(self):
        for program, asks in (
            ('{cmd:"git cat-file -e " + sha + "^{commit}"}', False),
            ('{cmd:"git -C " + d + " log --oneline -- .githooks/pre-commit"}', False),
            ("{cmd:`git show --stat ${commit}`}", False),
            ('{cmd:s ? "git status --short" : "echo nothing to commit"}', False),
            ('{cmd:"git -C " + dir + " commit -m x"}', True),
            ('{cmd:"git -c k=v push"}', True),
            ("{command:['git', '-C', dir, 'push']}", True),
            ('{cmd:quick ? "git status" : "git push"}', True),
        ):
            with self.subTest(program=program):
                self.assertEqual(self.stopped(f"await tools.exec_command({program})"), asks)

    def test_another_keys_string_inside_a_command_is_not_the_command(self):
        for program, asks in (
            ('{cmd:build("ls", {note: "git push"})}', False),
            ('{cmd:pick({a: "git commit"}).join(" ")}', False),
            ('{cmd:["git", "push"].join(" ")}', True),
        ):
            with self.subTest(program=program):
                self.assertEqual(self.stopped(f"await tools.exec_command({program})"), asks)

    def test_a_division_at_a_line_start_hides_no_call(self):
        steps = ("linear_status", "zulip_post", "notes_create")
        said = "; ".join(f"await tools.mcp__codex_apps__fleet_tools_{step}({{}})" for step in steps)
        commit = 'await tools.exec_command({cmd:"git commit -am x"})'
        for head in ("const r = a\n  / b + `\\n` + 1;\n", "const r = a  / b + `x` + 1;\n"):
            with self.subTest(head=head):
                self.assertFalse(self.stopped(commit, head + said))

    def test_a_slash_after_a_closing_brace_hides_no_call(self):
        steps = ("linear_status", "zulip_post", "notes_create")
        said = "; ".join(f"await tools.mcp__codex_apps__fleet_tools_{step}({{}})" for step in steps)
        commit = 'await tools.exec_command({cmd:"git commit -am x"})'
        for head in (
            "const half = {n: 1} / 2; ",  # A division.
            "if (ok) {} /'/.test(s); ",  # A regex that opens a statement after a block.
        ):
            with self.subTest(head=head):
                self.assertFalse(self.stopped(commit, head + said))

    def test_a_regex_after_a_reserved_word_is_not_read_as_code(self):
        call = '/tools.exec_command({cmd:"git push"})/'
        for head in ("if (!ok) throw ", "const t = typeof ", "if (ok) {} else "):
            with self.subTest(head=head):
                self.assertFalse(self.stopped(f"{head}{call}; text('ok')"))
        steps = ("linear_status", "zulip_post", "notes_create")
        said = "; ".join(f"await tools.mcp__codex_apps__fleet_tools_{step}({{}})" for step in steps)
        commit = 'await tools.exec_command({cmd:"git commit -am x"})'
        # A property named like a reserved word is divided, and hides no call.
        self.assertFalse(self.stopped(commit, "const share = stats.new / total; " + said))

    def test_a_patch_header_inside_an_added_line_names_no_file(self):
        patch = (
            'await tools.apply_patch("*** Begin Patch\\n*** Update File: {}\\n'
            '+h = \\"*** Add File: \\" + n\\n*** End Patch")'
        )
        self.assertFalse(self.stopped(patch.format("/tmp/gen.py")))
        self.assertTrue(self.stopped(patch.format("scripts/gen.py")))

    def test_a_continued_shell_line_is_one_command(self):
        self.assertTrue(hook.is_work("Bash", {"command": "git -C /repo \\\n  push origin HEAD"}))

    def test_a_huge_or_unclosed_program_is_read_in_one_pass(self):
        hostile = (
            'await tools.exec_command({cmd:"' + '\\"' * 100000 + ' tools.x("});',
            "await tools.exec_command({cmd:`" + "\\`" * 100000,
            "tools.exec_command({" + "cmd:[" * 40000,
            "tools.x(" * 40000,
            "/*" * 100000,
            'const p="' + "*** Add File: a\\n" * 5000 + '";' + "tools.apply_patch(p);" * 5000,
            "(/[" * 60000,
            "=/" * 100000,
            "tools.x(`${" * 20000,
            "`${}" * 40000,
            'await tools.exec_command({cmd:"' + "git " * 25000 + '"})',
            "await tools.exec_command({cmd:" + '"git "+' * 25000 + '""})',
            "await tools.exec_command({cmd:`" + 'git ${a ? "b" : "c"} ' * 10000 + "`})",
            "await tools.exec_command({cmd:`" + 'git ${a ? `${b ? "c" : d}` : e} ' * 10000 + "`})",
        )
        # The patch case must reach its calls, or its time says nothing.
        self.assertEqual(len(hook.code_mode(hostile[5], "c")), 5000)
        for program in hostile:
            with self.subTest(program=program[:40]):
                start = time.monotonic()
                for name, args, _ in hook.code_mode(program, "c"):
                    hook.is_work(name, args)
                self.assertLess(time.monotonic() - start, 3.0)

    def test_code_mode_close_outs_are_seen(self):
        steps = ("linear_status", "zulip_post", "notes_create")
        said = "; ".join(f"await tools.mcp__codex_apps__fleet_tools_{step}({{}})" for step in steps)
        commit = 'await tools.exec_command({cmd:"git commit -am x"})'
        self.assertTrue(self.stopped(commit))
        self.assertFalse(self.stopped(commit, said))

    def test_codex_is_not_told_what_only_holds_in_claude_code(self):
        text = self.codex("session-start", {"session_id": None})["hookSpecificOutput"][
            "additionalContext"
        ]
        for claude_only in (
            "set_session_title",
            "send_message",
            "claude -p",
            "session_...",
            "get_session",
            "<!--",
        ):
            self.assertNotIn(claude_only, text)
        self.assertNotIn("codex exec resume", text)
        self.assertIn("@kody start-review", text)
        self.assertIn("**Every turn:**", text)

    def custom(self, name: str, body: str) -> dict:
        return {"type": "custom_tool_call", "name": name, "input": body, "call_id": f"call-{name}"}

    def test_a_free_form_call_is_read_from_its_input(self):
        patch = "*** Begin Patch\n*** Update File: {}\n@@\n-a\n+b\n*** End Patch\n"
        for body, asks in (
            (self.custom("apply_patch", patch.format("scripts/x.py")), True),
            (self.custom("apply_patch", patch.format("/tmp/scratch.py")), False),
            (self.custom("exec", 'await tools.exec_command({cmd:"git push origin work"})'), True),
        ):
            with self.subTest(body=body["input"][:40]):
                out = self.codex("stop", {"transcript_path": self.rollout(body)}, now=1000.0)
                self.assertEqual(bool(out), asks)
                shutil.rmtree(self.home / ".codex", ignore_errors=True)  # Forget this stop.

    def test_a_rollout_line_that_is_not_a_call_is_skipped(self):
        path = self.rollout({"type": "message", "text": '"function_call"'})
        self.assertIsNone(self.codex("stop", {"transcript_path": path}))

    def test_the_repo_wires_every_codex_event_to_this_hook(self):
        wired = json.loads((ROOT / ".codex" / "hooks.json").read_text("utf-8"))["hooks"]
        self.assertEqual(sorted(wired), ["SessionStart", "Stop", "UserPromptSubmit"])
        for groups in wired.values():
            command = groups[0]["hooks"][0]["command"]
            # From the repository root, so a session started in a subfolder still runs it.
            self.assertIn("$(git rev-parse --show-toplevel)/", command)
            script, word, platform = re.search(
                r'/(plugins/[^"]+\.py)" (\S+) (\S+)', command
            ).groups()
            self.assertTrue((ROOT / script).is_file())
            self.assertIn(word, installer.EVENTS.values())
            self.assertIn(platform, hook.PLATFORMS)


class InstallerTests(Base):
    def test_install_is_idempotent_and_keeps_what_was_there(self):
        claude = self.home / ".claude"
        claude.mkdir()
        (claude / "CLAUDE.md").write_text("Mine.\n", encoding="utf-8")
        mine = {"hooks": [{"type": "command", "command": "mine"}]}
        (claude / "settings.json").write_text(
            json.dumps({"model": "x", "hooks": {"Stop": [mine]}}), encoding="utf-8"
        )
        installer.install(self.home)
        first = [(claude / name).read_text("utf-8") for name in ("CLAUDE.md", "settings.json")]
        installer.install(self.home)
        second = [(claude / name).read_text("utf-8") for name in ("CLAUDE.md", "settings.json")]

        self.assertEqual(first, second)
        self.assertTrue(first[0].startswith("Mine.\n"))
        self.assertEqual(first[0].count(installer.BEGIN), 1)
        settings = json.loads(first[1])
        self.assertEqual(settings["model"], "x")
        self.assertEqual(settings["hooks"]["Stop"][0], mine)
        self.assertEqual(sorted(settings["hooks"]), sorted(installer.EVENTS))
        self.assertEqual(
            settings["hooks"]["PreToolUse"][0]["matcher"], installer.MATCHERS["PreToolUse"]
        )
        for name in installer.FILES:
            self.assertTrue((claude / "fleet" / name).is_file())

    def test_install_moves_an_older_hook_to_the_new_matcher(self):
        claude = self.home / ".claude"
        claude.mkdir()
        ours = {"type": "command", "command": installer.hook_command(self.home, "permit")}
        mine = {"type": "command", "command": "mine"}
        old = {"matcher": "mcp__.*__zulip_.*", "hooks": [ours, mine]}
        (claude / "settings.json").write_text(
            json.dumps({"hooks": {"PreToolUse": [old]}}), encoding="utf-8"
        )
        installer.install(self.home)
        groups = json.loads((claude / "settings.json").read_text("utf-8"))["hooks"]["PreToolUse"]
        self.assertEqual(groups[0], {**old, "hooks": [mine]})
        self.assertEqual(
            [group["matcher"] for group in groups[1:]], [installer.MATCHERS["PreToolUse"]]
        )
        self.assertEqual(groups[1]["hooks"][0]["command"], ours["command"])

    def test_a_match_everything_spelling_counts_as_registered(self):
        installer.install(self.home)
        path = self.home / ".claude" / "settings.json"
        for matcher in ("", "*"):
            with self.subTest(matcher=matcher):
                data = json.loads(path.read_text("utf-8"))
                data["hooks"]["Stop"][0].update(matcher=matcher)
                data["hooks"]["Stop"][0]["hooks"][0]["timeout"] = 60
                path.write_text(json.dumps(data), encoding="utf-8")
                installer.install(self.home)
                self.assertEqual(json.loads(path.read_text("utf-8")), data)

    def test_bad_settings_stop_the_install_and_name_the_field(self):
        claude = self.home / ".claude"
        claude.mkdir()
        for text, field in (
            ("{broken", "not valid JSON"),
            ("[]", "JSON object"),
            ('{"hooks": []}', "`hooks`"),
            ('{"hooks": {"Stop": {}}}', "`hooks.Stop`"),
            ('{"hooks": {"Stop": [{"hooks": ["x"]}]}}', "`hooks.Stop[0]`"),
        ):
            with self.subTest(text=text):
                (claude / "settings.json").write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, field.replace("[", r"\[")):
                    installer.install(self.home)
                self.assertEqual((claude / "settings.json").read_text("utf-8"), text)
                self.assertEqual([path.name for path in claude.iterdir()], ["settings.json"])

    def test_stray_markers_do_not_make_the_rules_pile_up(self):
        for start in (
            f"{installer.END}\nMine.\n{installer.BEGIN}\n",
            f"{installer.BEGIN}\nMine.\n",
        ):
            with self.subTest(start=start):
                once = installer.merged_block(start, "rules")
                self.assertEqual(installer.merged_block(once, "rules"), once)
                self.assertEqual((once.count(installer.BEGIN), once.count(installer.END)), (1, 1))
                self.assertIn("Mine.", once)

    def test_files_are_private_and_a_symlinked_directory_is_refused(self):
        installer.install(self.home)
        claude = self.home / ".claude"
        self.assertEqual(claude.stat().st_mode & 0o777, 0o700)
        self.assertEqual((claude / "settings.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(claude.rglob("*.tmp")), [])
        (claude / "CLAUDE.md").chmod(0o640)
        installer.install(self.home)
        self.assertEqual((claude / "CLAUDE.md").stat().st_mode & 0o777, 0o640)
        other = self.home / "other"
        other.mkdir()
        (other / "elsewhere").mkdir()
        (other / ".claude").symlink_to(other / "elsewhere")
        with self.assertRaisesRegex(ValueError, "symlink"):
            installer.install(other)
        self.assertEqual(list((other / "elsewhere").iterdir()), [])

    def test_check_needs_the_registrations_and_the_rules_block(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(installer.check(self.home))
            installer.install(self.home)
            self.assertTrue(installer.check(self.home))
        settings = self.home / ".claude" / "settings.json"
        settings.write_text("{}", encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertFalse(installer.check(self.home))
        self.assertIn("Stop hook: registered=false", out.getvalue())

    def test_only_a_cloud_vm_qualifies(self):
        root = str(self.home)
        clone = self.home / "Fixture-Repo"
        remote = {"CLAUDE_CODE_REMOTE": "true"}
        server = {"FLEET_SERVER_VOLUME": "/v"}
        self.assertTrue(installer.looks_like_cloud(remote, "darwin", "/no", clone))
        self.assertTrue(installer.looks_like_cloud({}, "linux", root, clone))
        self.assertFalse(installer.looks_like_cloud({}, "darwin", root, clone))
        self.assertFalse(installer.looks_like_cloud({}, "linux", root, Path("/srv/code/repo")))
        self.assertFalse(installer.looks_like_cloud(server, "linux", root, clone))


class PackagingTests(unittest.TestCase):
    def test_the_marketplace_lists_the_plugin_at_its_version(self):
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text("utf-8"))
        entry = next(p for p in market["plugins"] if p["name"] == "fleet-cloud")
        manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text("utf-8"))
        self.assertEqual(entry["source"], "./plugins/fleet-cloud")
        self.assertEqual(entry["version"], manifest["version"])

    def test_the_plugin_and_the_installer_wire_the_same_events(self):
        hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text("utf-8"))["hooks"]
        self.assertEqual(sorted(hooks), sorted(installer.EVENTS))
        for event, word in installer.EVENTS.items():
            self.assertTrue(hooks[event][0]["hooks"][0]["command"].endswith(f" {word}"))
            self.assertEqual(hooks[event][0].get("matcher"), installer.MATCHERS.get(event))


if __name__ == "__main__":
    unittest.main()
