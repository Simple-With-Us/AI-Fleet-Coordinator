"""`platform-letter` (AFC-564): Operator session letters and "<letter>: <Title>" titles for the platforms other than
Claude and MiniMax.  The one assigner is the registry API, served in process over a temporary store (FakeRegistry);
the hook runs in process, and a test that counts or breaks registry calls hands it a transport that runs the same
registry side.  No test depends on which pair the registry hands out first, only on the letter being a pair that the
Operator, the note and the title agree on;  a chat that gets none is titled "??: <Title>"."""

from __future__ import annotations

import ast
import io
import json
import os
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from simple_tools import operator_registry as OR
from simple_tools import platform_letter as PL
from simple_tools import registry_api
from simple_tools.tests.registry_fake import FakeRegistry


def lead(label: str, generation: int = 1, location: str = 'server') -> str:
    """The prefix a lettered title carries (AFC-974):  the pair, the generation and the host code."""
    return PL.label_prefix(label, generation, location)

SCRIPTS = Path(__file__).resolve().parents[2]
ENTRY = SCRIPTS / "platform-letter"
PAIR = r"^[A-Z]{2}$"
LABEL = r"^[A-Z]{1,2}$"
# Whether this checkout's registry gives a closed chat a pair again when its old pair went to another chat.  The
# registry of main before pair letters allocates a single letter there; the library refuses that (SpaceLost) and the
# chat waits for a letter, where the pair-aware registry (it takes `pick` on reopen) answers with a pair again.
REOPEN_KEEPS_SPACE = PL._accepts(OR.SessionRegistry.reopen, "pick")


def make_spec(**over) -> PL.PlatformSpec:
    base = dict(
        platform="codex",
        seat="CODEX",
        source="codex-letter-hook",
        display="Codex",
        title_in_output=True,
    )
    base.update(over)
    return PL.PlatformSpec(**base)


def secret_word() -> str:
    """A GitHub-shaped token built at run time, so the source holds no key-looking literal."""
    return "ghp_" + "A1b2C3d4" * 5


def prompt_safety_cases():
    """Synthetic data only; callers label failures by case, never by the prompt or extracted data."""
    value = "fixture" * 3 + "123"
    opaque = "fixture7" * 7
    alphabetic = "fixture" * 4
    yield "quoted-label", json.dumps({"password": value}) + " fix login", value, "Password Fix Login"
    yield "opaque-token", "rotate " + opaque + " today", opaque, "Rotate Today"
    yield "alphabetic-opaque-token", "rotate " + alphabetic + " today", alphabetic, "Rotate Today"
    yield "cut-token", " " * (PL.PROMPT_SCAN_CHARS - 12) + opaque, opaque[:12], ""
    yield "cut-fence", "```\n" + value + "\n" + " " * PL.PROMPT_SCAN_CHARS + "```", value, ""
    yield "open-fence", "```\n" + value, value, ""
    for kind in ("PRIVATE KEY", "CERTIFICATE"):
        for case, begin, end, header_kind, footer_kind in (
            ("upper", "BEGIN", "END", kind, kind),
            ("lower", "begin", "end", kind.lower(), kind.lower()),
            ("mixed", "BeGiN", "eNd", kind.title(), kind.swapcase()),
        ):
            header = "-----" + begin + " " + header_kind + "-----\n"
            footer = "\n-----" + end + " " + footer_kind + "-----"
            name = case + "-" + kind
            yield "closed-armor-" + name, header + value + footer + "\nfix login", value, "Fix Login"
            yield "open-armor-" + name, header + value, value, ""


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = os.path.join(self.tmp.name, "home")
        self.state = os.path.join(self.tmp.name, "state")
        os.makedirs(self.home)
        # The one assigner:  the registry API, served in process over a temporary store.
        self.fake = FakeRegistry(os.path.join(self.tmp.name, "assigner")).install()
        self.addCleanup(self.fake.uninstall)
        self.db = self.fake.db
        self.spec = make_spec()

    def assert_mode(self, path: str, mode: int) -> None:
        # Windows exposes the read-only attribute through chmod.  Its ACL is separate.
        mask = stat.S_IREAD | stat.S_IWRITE if os.name == "nt" else 0o777
        self.assertEqual(os.stat(path).st_mode & mask, mode & mask, path)

    def launcher(self, home: str | None = None) -> str:
        if sys.platform == "win32":
            return subprocess.list2cmdline([
                Path(sys.executable).as_posix(), "-I", "-B", "-Xutf8", "-c",
                PL._WINDOWS_HOOK_LAUNCHER, ENTRY.as_posix(),
            ])
        return shlex.quote(os.path.join(home or self.home, ".local", "bin", "platform-letter"))

    def env(self, **extra: str) -> dict[str, str]:
        env = {"HOME": self.home, "SIMPLE_TOOLS_STATE_DIR": self.state, **self.fake.env()}
        env.update(extra)
        return env

    def server_env(self, **extra: str) -> dict[str, str]:
        return self.env(SESSION_LETTER_LOCATION="server", **extra)

    def registry(self, *argv: str) -> tuple[int, dict]:
        out = io.StringIO()
        code = PL.registry_main(list(argv), env=self.env(), stdout=out)
        return code, json.loads(out.getvalue())

    def reg_argv(
        self, op: str, sid: str, *, platform: str = "codex", location: str = "server", **flags: str
    ) -> list[str]:
        seats = {"codex": "CODEX", "opencode": "OPENCODE"}
        argv = [op, "--platform", platform, "--location", location, "--session-id", sid]
        argv += ["--seat", seats.get(platform, platform.upper()), "--source", platform + "-test"]
        for name, value in flags.items():
            argv.append("--%s=%s" % (name.replace("_", "-"), value))
        return argv

    def register_raw(
        self, sid: str, *, title: str = "", platform: str = "codex",
        location: str = "server", **flags: str,
    ) -> tuple[int, dict]:
        flags.setdefault("letter_pick", "lowest")
        if title:
            flags["title"] = title
        argv = self.reg_argv("register", sid, platform=platform, location=location, **flags)
        return self.registry(*argv)

    def register(self, sid: str, **kwargs) -> dict:
        return self.register_raw(sid, **kwargs)[1]

    def lookup(self, sid: str, location: str = "server", platform: str = "codex") -> dict | None:
        reg = OR.SessionRegistry(self.db)
        try:
            return reg.lookup(platform, location, PL.SCOPE, sid)
        finally:
            reg.close_db()

    def set_seen(self, sid: str, iso: str) -> None:
        conn = sqlite3.connect(self.db)
        with conn:
            conn.execute("UPDATE sessions SET last_seen_at = ? WHERE native_session_id = ?", (iso, sid))
        conn.close()


class TitleTests(unittest.TestCase):
    def test_prompt_data_is_removed_before_title_word_splitting(self) -> None:
        for name, prompt, marker, expected in prompt_safety_cases():
            with self.subTest(case=name):
                result = PL.title_from_prompt(prompt)
                self.assertFalse(marker.casefold() in result.casefold())
                self.assertTrue(result == expected, "unexpected safe title")

    def test_quoted_assignment_labels_keep_their_context(self) -> None:
        value = "fixture" * 3 + "123"
        for opening, closing in (("\"", "\""), ("'", "'"), ("`", "`"), ("**", "**"), ("“", "”"), ("‘", "’")):
            with self.subTest(quote=opening):
                prompt = opening + "password" + closing + ": " + opening + value + closing
                result = PL.title_from_prompt(prompt + "\nfix login")
                self.assertFalse(value.casefold() in result.casefold())
                self.assertTrue(result == "Fix Login", "credential-only line became the title")

    def test_scan_boundary_keeps_complete_words_and_safe_prose(self) -> None:
        safe = "fix login"
        prefix = " " * (PL.PROMPT_SCAN_CHARS - len(safe))
        self.assertEqual(PL.title_from_prompt(prefix + safe), "Fix Login")
        self.assertEqual(PL.title_from_prompt(prefix + safe + " next"), "Fix Login")
        self.assertEqual(PL.title_from_prompt("review AFC-870 and Python3.12"), "Review AFC-870 and Python3.12")
        self.assertEqual(PL.title_from_prompt("fix the café's parser"), "Fix the Café's Parser")

    def test_bare_drops_only_what_it_is_told_to(self) -> None:
        self.assertEqual(PL.bare("BC: Fix Login"), "Fix Login")
        self.assertEqual(PL.bare("B: Fix Login"), "Fix Login")
        self.assertEqual(PL.bare("Fix: Login"), "Fix: Login")
        self.assertEqual(PL.bare("BC:"), "")
        # With the chat's own letters in hand an owner's acronym stays whole.
        self.assertEqual(PL.bare("PR: Review", ("BC",)), "PR: Review")
        self.assertEqual(PL.bare("BC: PR: Review", ("BC",)), "PR: Review")
        self.assertEqual(PL.bare("AI: Design", ("CC", "CD")), "AI: Design")
        self.assertEqual(PL.bare("CD: Design", ("CC", "CD")), "Design")
        self.assertEqual(PL.bare("CC:", ("CC",)), "")

    def test_compose(self) -> None:
        self.assertEqual(PL.compose("CC", "Fix  Login\n", location="server"), "CC.1.S: Fix Login")
        self.assertEqual(PL.compose("CC", "", location="mac"), "CC.1.M: New Chat")
        self.assertEqual(PL.compose("AA", "Fix Login", generation=4, location="cloud"), "AA.4.C: Fix Login")
        self.assertEqual(PL.compose("AA", "", generation=4), "AA.4: New Chat")  # no host is ever guessed
        self.assertEqual(PL.bare("AA.4: Fix Login", ("AA",)), "Fix Login")
        self.assertEqual(PL.bare("AA.4:" , ("AA",)), "")
        self.assertEqual(PL.bare("AA.0: Fix Login", ("AA",)), "AA.0: Fix Login")

    def test_title_from_prompt(self) -> None:
        self.assertEqual(
            PL.title_from_prompt("help get all PR issues addressed from review findings."),
            "Help Get All PR Issues Addressed",
        )
        self.assertEqual(
            PL.title_from_prompt("```\nx = 1\n```\nfix the iOS build for AFC-564"),
            "Fix the iOS Build for AFC-564",
        )
        self.assertEqual(PL.title_from_prompt("see https://example.com/a/b and the docs"), "See and the Docs")
        self.assertEqual(PL.title_from_prompt("   \n"), "")
        self.assertEqual(PL.title_from_prompt("/review"), "")
        self.assertEqual(PL.title_from_prompt("/review fix the login page"), "Fix the Login Page")

    def test_secret_shaped_words_never_name_a_chat(self) -> None:
        key = "A1b2C3d4" * 4  # Synthetic, Zulip-shaped: 32 mixed-case letters and digits
        self.assertEqual(PL.title_from_prompt("rotate %s today" % key), "Rotate Today")
        self.assertEqual(PL.clean_title("Rotate %s Today" % key), "Rotate Today")
        token = secret_word()
        self.assertEqual(PL.clean_title("use %s now" % token), "use now")
        self.assertNotIn(token, PL.title_from_prompt("export it as %s please" % token))

    def test_a_secret_after_its_keyword_never_names_a_chat(self) -> None:
        """The scanner's context rules need the keyword and the value together; a title is built word by word, so the
        words are scanned together too and the value is dropped."""
        value = "abcdefghijklmnop1234567"
        cases = [
            ("api" + "_key" + ": " + value + " fix login", value, "Api Key Fix Login"),
            ("my pass" + "word: " + "hunter2" * 3 + " please fix login", "hunter2" * 3, "My Password Please Fix Login"),
            ("author" + "ization: bea" + "rer " + "A1b2C3d4" * 4 + "wxyz fix it", "A1b2C3d4" * 4,
             "Authorization Bearer Fix It"),
            ("to" + "ken: " + "1234567890abcdef1234567890" + " fix", "1234567890abcdef1234567890", "Token Fix"),
            ("Linear client sec" + "ret = " + "q" * 30 + " rotate it", "q" * 30, "Linear Client Secret Rotate It"),
        ]
        for prompt, secret, title in cases:
            with self.subTest(title=title):
                got = PL.title_from_prompt(prompt)
                self.assertNotIn(secret, got)
                self.assertEqual(got, title)
        # Two of them on one line, and one split over a keyword the scanner needs six words back for.
        two = "pass" + "word: " + "x1" * 12 + " tok" + "en: " + "y2" * 12 + " fix login"
        self.assertEqual(PL.title_from_prompt(two), "Password Token Fix Login")
        self.assertEqual(PL.title_from_prompt("fix the login, " + "secret" + "=" + "z" * 20), "Fix the Login")

    def test_the_words_before_a_secret_do_not_hide_the_next_one(self) -> None:
        # A secret that was dropped is not part of what the next word is scanned with.
        a, b = "h1" * 12, "k3" * 12
        title = PL.title_from_prompt("pass" + "word: " + a + " pass" + "word: " + b)
        self.assertNotIn(a, title)
        self.assertNotIn(b, title)

    def test_titles_from_prompts_in_other_scripts(self) -> None:
        cases = {
            "Revisar la configuración de autenticación": "Revisar La Configuración De Autenticación",
            "Résumé einreichen für Müller": "Résumé Einreichen Für Müller",
            "请修复登录页面": "请修复登录页面",
            "Исправь страницу входа": "Исправь Страницу Входа",
            "fix the naïve café parser": "Fix the Naïve Café Parser",
        }
        for prompt, title in cases.items():
            with self.subTest(prompt=prompt):
                self.assertEqual(PL.title_from_prompt(prompt), title)
        self.assertEqual(PL.title_from_prompt("snake_case_name here"), "Snake Case Name Here")  # _ still breaks words

    def test_a_title_holds_no_control_characters_or_lone_surrogates(self) -> None:
        self.assertEqual(PL.clean_title("Fix \ud83d Login"), "Fix Login")
        self.assertEqual(PL.clean_title("Fix \x00 Login\x1b[0m"), "Fix Login[0m")
        self.assertEqual(PL.tidy("a\tb\nc \x00d"), "a b c d")
        self.assertEqual(PL.tidy(None), "")

    def test_clean_title_limits(self) -> None:
        self.assertLessEqual(len(PL.clean_title("word " * 30)), PL.TITLE_CHARS)
        self.assertEqual(PL.clean_title("a\nb"), "a b")
        self.assertLessEqual(len(PL.title_from_prompt("one two three four five six seven eight nine").split()), 7)

    def test_a_long_prompt_scans_a_bounded_number_of_words(self) -> None:
        calls = []
        real = PL.secretscan.scan

        def counting(text, *a, **k):
            calls.append(text)
            return real(text, *a, **k)

        with mock.patch.object(PL.secretscan, "scan", side_effect=counting):
            title = PL.title_from_prompt("token=" * 200000 + " fix login")
        self.assertLessEqual(len(calls), PL.PROMPT_SCAN_WORDS)
        self.assertIsInstance(title, str)


class SpecTests(unittest.TestCase):
    def test_a_spec_is_checked(self) -> None:
        # Claude and MiniMax are rows of the table like every other platform (owner, Nov 11, 2026).
        self.assertEqual(make_spec(platform="claude", seat="CLAUDE").platform, "claude")
        self.assertEqual(make_spec(platform="minimax", seat="MM").platform, "minimax")
        self.assertFalse(hasattr(make_spec(), "off_variable"))  # one off switch, SESSION_LETTER, for every platform
        for bad in (
            dict(platform="Codex"),
            dict(platform="x"),
            dict(seat="codex"),
            dict(seat="BAD SEAT"),
            dict(source=" "),
            dict(output="xml"),
            dict(events={"SessionStart": "begin"}),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                make_spec(**bad)

    def test_location(self) -> None:
        self.assertEqual(PL.location({}, "darwin"), "mac")
        self.assertIsNone(PL.location({}, "linux"))
        self.assertEqual(PL.location({PL.ENV_LOCATION: "Server"}, "linux"), "server")
        self.assertIsNone(PL.location({PL.ENV_LOCATION: "my-laptop"}, "linux"))
        self.assertIsNone(PL.location({"CLAUDE_LETTER_LOCATION": "server"}, "linux"))  # no seat-named variable
        self.assertEqual(PL.location({PL.ENV_LOCATION: "mac"}, "linux", flag="server"), "server")  # a flag wins
        self.assertIsNone(PL.location({}, "linux", flag="cloud"))

    def test_scope(self) -> None:
        spec = make_spec()
        self.assertTrue(PL.in_scope(spec, {}, {}))
        self.assertFalse(PL.in_scope(spec, {"SESSION_LETTER": "0"}, {}))
        self.assertTrue(PL.in_scope(spec, {"CODEX_LETTER": "0"}, {}))  # no per-platform switch
        # A launcher-run session never takes a platform letter: BotFleet, Grok Bot and the wake runs have their own.
        for env in (
            {"AGENT_LAUNCHER": "botfleet"},
            {"AGENT_LAUNCHER": "grok-bot"},
            {"AGENT_LAUNCHER": "simple-tools-wake"},
            {"AGENT_LAUNCH_SEAT": "BF-BUILDER"},
            {"AGENT_LAUNCHER": "botfleet", "AGENT_LAUNCH_SEAT": "BF-BUILDER"},
        ):
            with self.subTest(env=env):
                self.assertFalse(PL.in_scope(spec, env, {}))

    def test_a_spec_can_name_the_launcher_it_belongs_to(self) -> None:
        bot = make_spec(platform="botfleet", seat="BOTFLEET", launchers=("botfleet",))
        self.assertTrue(PL.in_scope(bot, {"AGENT_LAUNCHER": "botfleet", "AGENT_LAUNCH_SEAT": "BF-X"}, {}))
        self.assertFalse(PL.in_scope(bot, {"AGENT_LAUNCHER": "grok-bot"}, {}))
        self.assertFalse(PL.in_scope(bot, {"AGENT_LAUNCH_SEAT": "BF-X"}, {}))

    def test_headless_and_subagent_runs(self) -> None:
        def kind(payload, env):
            return str(payload.get("kind") or "chat")

        spec = make_spec(kind=kind, parent_id=PL.from_payload("parent_id"))
        self.assertTrue(PL.in_scope(spec, {}, {"kind": "chat"}))
        self.assertFalse(PL.in_scope(spec, {}, {"kind": "headless"}))
        self.assertFalse(PL.in_scope(spec, {}, {"kind": "subagent"}))  # no recorded parent chat
        self.assertTrue(PL.in_scope(spec, {}, {"kind": "subagent", "parent_id": "p-0001"}))
        self.assertFalse(PL.in_scope(spec, {}, {"kind": "something-new"}))

    def test_accessors(self) -> None:
        env = {"A_ID": " e-0001 ", "B_ID": ""}
        self.assertEqual(PL.from_payload("x", "y")({"x": 5, "y": " v-0001 "}, env), "v-0001")
        self.assertEqual(PL.from_payload("x")({"x": ["no"]}, env), "")
        self.assertEqual(PL.from_env("B_ID", "A_ID")({}, env), "e-0001")
        chain = PL.either(PL.from_payload("x"), PL.from_env("A_ID"))
        self.assertEqual(chain({}, env), "e-0001")
        self.assertEqual(chain({"x": "p-0001"}, env), "p-0001")

    def test_events(self) -> None:
        spec = make_spec(events={"session.created": "start", "session.deleted": "end"})
        self.assertEqual(PL.canonical_event(spec, {"hook_event_name": "session.created"}), "start")
        self.assertEqual(PL.canonical_event(spec, {"event": "session.deleted"}), "end")
        self.assertEqual(PL.canonical_event(spec, {"event": "prompt"}), "prompt")  # the library's own names pass
        self.assertEqual(PL.canonical_event(spec, {"event": "SessionStart"}), "")
        self.assertEqual(PL.canonical_event(spec, {}), "")
        self.assertEqual(PL.canonical_event(make_spec(), {"hook_event_name": "SessionStart"}), "start")

    def test_a_note_stays_under_the_state_root(self) -> None:
        env = {"SIMPLE_TOOLS_STATE_DIR": "/state"}
        self.assertEqual(PL.note_path(env, "CODEX", "s-0001"), os.path.join("/state", "CODEX", "letters", "s-0001.json"))
        self.assertEqual(PL.note_path(env, "../../tmp/x", "s-0001"), os.path.join("/state", "UNKNOWN", "letters", "s-0001.json"))

    def test_adapters_are_found_by_a_checked_name(self) -> None:
        spec = make_spec(platform="testbot", seat="TESTBOT")
        self.addCleanup(PL.SPECS.pop, "testbot", None)
        PL.register_spec(spec)
        self.assertIs(PL.load_spec("testbot"), spec)
        self.assertIsNone(PL.load_spec("nosuchplatform"))
        for name in ("", "../etc", "os", "Codex", "a;b"):
            self.assertIsNone(PL.load_adapter(name), name)
        for name in ("claude", "minimax"):  # rows of the one table
            self.assertEqual(PL.load_spec(name).platform, name)
        module = types.SimpleNamespace(SPEC=make_spec(platform="faux", seat="FAUX"))
        with mock.patch.dict(sys.modules, {"simple_tools.platform_letter_faux": module}):
            self.assertEqual(PL.load_spec("faux").seat, "FAUX")
        wrong = types.SimpleNamespace(SPEC=make_spec(platform="other", seat="OTHER"))
        with mock.patch.dict(sys.modules, {"simple_tools.platform_letter_faux": wrong}):
            self.assertIsNone(PL.load_spec("faux"))  # an adapter names its own platform


class ContractTests(unittest.TestCase):
    """The one function that speaks `operator_registry`: it asks only for what the registry takes."""

    def test_the_pick(self) -> None:
        with_primary = SimpleNamespace(LETTER_PICKS=("lowest", "oldest", "primary"))
        self.assertEqual(PL.resolve_pick(with_primary, "auto"), "primary")
        self.assertEqual(PL.resolve_pick(SimpleNamespace(), "auto"), "lowest")
        self.assertEqual(PL.resolve_pick(with_primary, "oldest"), "oldest")

    def test_this_checkouts_registry(self) -> None:
        self.assertTrue(PL._accepts(OR.register_session, "letter_space"))
        self.assertTrue(PL._accepts(OR.SessionRegistry.reopen, "source"))

    # Two doubled pairs, and a second chat that held BB, so a freed pair can go to another chat:  a main chat takes the
    # free doubled pair issued the fewest times (owner, Nov 11 2026), so a freed AA is reissued only once BB caught up.
    @mock.patch.dict(OR.LETTER_SPACES, {"double": ("AA", "BB")})
    def test_a_reopen_that_would_turn_a_pair_chat_into_a_single_letter_one_is_refused_unwritten(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "registry.sqlite3")
            first = self.make(db, "s-0001")
            filler = self.make(db, "s-0009")  # BB
            reg = OR.SessionRegistry(db)
            try:
                reg.close(first["record_id"], source="test")
                reg.close(filler["record_id"], source="test")
                self.make(db, "s-0002")  # takes the pair s-0001 held
                calls = []

                class Old:  # a reopen that predates pair letters: no pick
                    def reopen(self, record_id, *, actor, source):
                        calls.append(record_id)
                        return "A", 3, "AA"

                with self.assertRaises(PL.SpaceLost):
                    PL.operator_reopen(OR, db, Old(), first["record_id"], actor="CODEX", source="x", pick="primary")
                self.assertEqual(calls, [])  # nothing was asked of the registry, so nothing is left in its history
                # A pair-aware reopen (it takes a pick) keeps the space itself.
                class Aware:
                    def reopen(self, record_id, *, actor, source, pick):
                        calls.append(pick)
                        return "CD", 4, "AA"

                got = PL.operator_reopen(OR, db, Aware(), first["record_id"], actor="C", source="x", pick="primary")
                self.assertEqual((got, calls), (("CD", 4, "AA"), ["primary"]))
                # An old reopen is fine while the chat's own pair is free.
                reg.close(self.lookup_record(db, "s-0002"), source="test")
                got = PL.operator_reopen(OR, db, Old(), first["record_id"], actor="C", source="x", pick="primary")
                self.assertEqual((got, calls[-1]), (("A", 3, "AA"), first["record_id"]))
            finally:
                reg.close_db()

    def make(self, db: str, sid: str) -> dict:
        return OR.register_session(
            db, platform="codex", verified_host="server", profile_scope="default", native_session_id=sid,
            seat="CODEX", source="test", issuer=OR.ISSUER_OPERATOR, letter_space="double",
        )

    def lookup_record(self, db: str, sid: str) -> str:
        reg = OR.SessionRegistry(db)
        try:
            return reg.lookup("codex", "server", "default", sid)["record_id"]
        finally:
            reg.close_db()


class RowContractTests(unittest.TestCase):
    """The rows of the one table agree with the library about what a hook has, and nobody names a
    field the row no longer has."""

    def test_every_row_states_a_budget_its_own_hook_timeout_carries(self) -> None:
        # A row's budget is what its hook has before its runtime stops it, so it may not be larger
        # than the row's own tightest hook timeout, and a row whose runtime caps the timeout may not
        # declare more than the cap.
        # A row that installs hook entries has its timeouts somewhere:  its own module-level
        # HOOK_TIMEOUTS, or the shared ones.  A row that names neither is not a row this test may
        # skip, so the test fails on it instead of passing over it.
        installing = set()
        for name in PL.adapter_platforms():
            module = PL.load_adapter(name)
            if module is None:
                continue
            source = Path(module.__file__).read_text(encoding="utf-8")
            if "HOOK_TIMEOUTS" in source:
                installing.add(name)
        checked = set()
        for name in sorted(installing):
            spec = PL.load_spec(name)
            module = PL.load_adapter(name)
            self.assertIsNotNone(spec, name)
            self.assertIsNotNone(module, name)
            timeouts = getattr(module, "HOOK_TIMEOUTS", None) or PL.HOOK_TIMEOUTS
            self.assertTrue(timeouts, "%s has no hook timeouts" % name)
            checked.add(name)
            budget = spec.hook_budget or PL.SHARED_HOOK_BUDGET
            self.assertLessEqual(budget, min(timeouts.values()), name)
            cap = getattr(module, "HOOK_TIMEOUT_CAP", 0)
            if cap:
                self.assertLessEqual(budget, cap, name)
                self.assertLessEqual(max(timeouts.values()), cap, name)
        self.assertEqual(checked, installing, "a row that installs hook entries was not checked")
        self.assertGreater(len(checked), 3, "the table's rows were not all read")

    def test_no_shipped_module_still_names_the_retired_depth_field(self) -> None:
        # The row's parent depth is gone:  a module that still names it describes a field the row no
        # longer has, and a caller that passed it would be giving seconds where generations were
        # meant.  The names are assembled here so that this test does not name them itself.
        retired = ("parent" + "_depth", "effective_parent" + "_depth")
        root = Path(PL.__file__).resolve().parent
        for path in sorted(root.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            for gone in retired:
                self.assertNotIn(gone, text, "%s still names %s" % (path.name, gone))


class RegistrySideTests(Base):
    def test_aws_end_policy_is_identical_on_the_client_and_server(self) -> None:
        for reasons, expected in ((None, True), ((), False), (("logout",), False), (("clear",), True)):
            with self.subTest(reasons=reasons):
                spec = make_spec(locations=PL.LOCATIONS, events={"SessionEnd": "end"}, close_reasons=reasons)
                env = self.env(SESSION_LETTER_CLOSE_ON="clear")
                chat = PL.Chat(spec, env, "aws", "session-a", now=time.time(), seat="CODEX",
                               transport=PL.registry_ssh("user@operator.test", env))
                argv = chat.argv("close") + ["--end-reason=clear"]
                with mock.patch.dict(PL.SPECS, {"codex": spec}):
                    self.assertEqual(PL._forwardable(argv), expected)
                with mock.patch.object(chat, "read", return_value={"state": "open"}), \
                        mock.patch.object(chat, "write"), \
                        mock.patch.object(chat, "registry", return_value={"closed": True}) as registry:
                    self.assertEqual(PL.on_end(chat, {"reason": "clear"}), 0)
                    if expected:
                        registry.assert_called_once_with("close", end_reason="clear")
                    else:
                        registry.assert_not_called()

    def test_aws_locator_comes_only_from_the_adapter_and_native_id(self) -> None:
        sid = "sess_0000000001-0000-0000-0000-000000000000"
        spec = make_spec(platform="zcode", seat="ZC", source="zcode-letter-hook", locations=PL.LOCATIONS)
        argv = PL.Chat(spec, self.env(), "aws", sid, now=time.time(), seat="ZC").argv("register")
        with mock.patch.dict(PL.SPECS, {"zcode": spec}):
            self.assertFalse(PL._forwardable(argv + ["--thread-link=https://example.invalid"]))
            for _ in range(2):
                out = io.StringIO()
                self.assertEqual(PL.registry_stdin(io.StringIO(json.dumps(argv)), out, self.env()), 0,
                                 out.getvalue())
                reg = OR.SessionRegistry(self.db)
                try:
                    row = reg.session_by_identity(platform="zcode", verified_host="aws", profile_scope=PL.SCOPE,
                                                  native_session_id=sid)
                    self.assertEqual(row["thread_link"], "zcode://session/" + sid)
                    self.assertEqual(row["wake_capability"], "none")
                finally:
                    reg.close_db()
                self.assertIsNone(self.lookup(sid, "server", "zcode"))

    def test_a_host_with_no_registry_api_is_not_configured_and_writes_nothing(self) -> None:
        other = os.path.join(self.tmp.name, "elsewhere")
        out = io.StringIO()
        code = PL.registry_main(
            self.reg_argv("register", "s-0001"),
            env={"HOME": self.home, "SIMPLE_TOOLS_STATE_DIR": other},
            stdout=out,
        )
        self.assertEqual(code, 5)
        self.assertEqual(json.loads(out.getvalue())["code"], "not_configured")
        self.assertFalse(os.path.exists(other))  # no local registry, ever
        self.assertEqual(self.fake.requests, [])

    def test_a_registration_carries_the_repo_name_and_drops_a_non_name(self) -> None:
        code, out = self.registry(*self.reg_argv("register", "s-0001", project="AI-Fleet-Coordinator"))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lookup("s-0001")["project"], "AI-Fleet-Coordinator")
        # Not a repo name, so nothing is written:  the chat's project stays unknown.
        code, out = self.registry(*self.reg_argv("register", "s-0002", project="not a repo name"))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lookup("s-0002")["project"], "")

    def test_every_platform_name_is_written_and_a_bad_name_is_refused(self) -> None:
        for platform in ("Codex", "", "../x"):
            with self.subTest(platform=platform):
                code, out = self.registry(*self.reg_argv("register", "s-0001", platform=platform))
                self.assertEqual(code, 2)
                self.assertIn("error", out)
        for platform, seat in (("claude", "CLAUDE"), ("minimax", "MM")):
            code, out = self.registry(*self.reg_argv("register", "s-0001", platform=platform, seat=seat))
            self.assertEqual(code, 0, out)
            self.assertIsNotNone(self.lookup("s-0001", platform=platform))

    def test_bad_arguments_and_session_ids(self) -> None:
        self.assertEqual(self.registry("register", "--bogus")[0], 2)
        self.assertEqual(self.registry(*self.reg_argv("register", "x"))[0], 4)  # not a session id
        no_seat = ["register", "--platform", "codex", "--location", "server", "--session-id", "s-0001"]
        self.assertEqual(self.registry(*no_seat)[0], 2)  # a registration names its seat

    def test_register_resume_title_close_reopen(self) -> None:
        first = self.register("s-0001", title="First Chat")
        self.assertRegex(first["label"], PAIR)
        self.assertEqual((first["outcome"], first["created"]), ("registered", True))
        label = first["label"]
        again = self.register("s-0001")
        self.assertEqual((again["label"], again["outcome"]), (label, "resumed"))
        code, out = self.registry(*self.reg_argv("title", "s-0001", title="Renamed"))
        self.assertEqual((code, out["label"]), (0, label))
        self.assertEqual(self.lookup("s-0001")["title"], "Renamed")
        code, out = self.registry(*self.reg_argv("title", "s-0001"))  # no words: a touch, the title stays
        self.assertEqual((code, self.lookup("s-0001")["title"]), (0, "Renamed"))
        code, out = self.registry(*self.reg_argv("close", "s-0001"))
        self.assertEqual((code, out["closed"]), (0, True))
        self.assertTrue(self.registry(*self.reg_argv("touch", "s-0001"))[1]["retired"])
        back = self.register("s-0001", title="Back Again")
        # its own pair back as the same generation:  a return is not a second issue of the pair
        self.assertEqual((back["outcome"], back["label"], back["generation"], back["previous"]), ("reopened", label, 1, label))
        self.assertEqual(self.lookup("s-0001")["title"], "Back Again")

    # Two doubled pairs, and a second chat that held BB, so a freed pair can go to another chat:  a main chat takes the
    # free doubled pair issued the fewest times (owner, Nov 11 2026), so a freed AA is reissued only once BB caught up.
    @mock.patch.dict(OR.LETTER_SPACES, {"double": ("AA", "BB")})
    def test_a_chat_whose_pair_went_to_another_chat_never_gets_a_single_letter(self) -> None:
        label = self.register("s-0001")["label"]
        self.register("s-0009")  # BB
        self.assertEqual(self.registry(*self.reg_argv("close", "s-0009"))[1]["closed"], True)
        self.assertEqual(self.registry(*self.reg_argv("close", "s-0001"))[1]["closed"], True)
        self.assertEqual(self.register("s-0002")["label"], label)  # the pair is free again, and taken
        code, back = self.register_raw("s-0001")
        if REOPEN_KEEPS_SPACE:
            self.assertEqual(code, 0)
            self.assertRegex(back["label"], PAIR)
            # Its own pair and generation again, beside the chat that took the pair meanwhile (owner, Dec 17
            # 2026):  never a single letter, and not another pair either.
            self.assertEqual((back["label"], back["generation"], back["previous"]), (label, 1, label))
        else:
            # The registry of main before pair letters would allocate a single letter: the chat waits instead.
            self.assertEqual(code, 5)
            self.assertIn("pair letter", back["error"])
            self.assertEqual(self.lookup("s-0001")["state"], "closed")
            self.assertEqual(self.lookup("s-0001")["label"], "")
        conn = sqlite3.connect(self.db)
        try:
            live = [r[0] for r in conn.execute("SELECT letter FROM alias_assignments WHERE retired_at IS NULL")]
        finally:
            conn.close()
        self.assertTrue(live and all(len(letter) == 2 for letter in live), live)  # no single letter, ever
        if not REOPEN_KEEPS_SPACE:
            # Once its old pair is free the chat gets it back.
            self.registry(*self.reg_argv("close", "s-0002"))
            again = self.register("s-0001")
            self.assertEqual((again["label"], again["outcome"]), (label, "reopened"))

    def test_the_deploy_smoke_check_answers_with_one_json_line_and_writes_nothing(self) -> None:
        # The command the README gives for checking a host's registry API configuration before a hook is installed.
        code, out = self.registry(
            "show", "--platform", "smoke", "--location", "server", "--session-id", "smoke-check-0001"
        )
        self.assertEqual((code, out), (5, {"error": PL.NO_REGISTRATION}))
        self.assertIsNone(self.lookup("smoke-check-0001", platform="smoke"))

    def test_show_reads_and_changes_nothing(self) -> None:
        label = self.register("s-0001", title="First Chat")["label"]
        self.set_seen("s-0001", "2026-01-01T00:00:00.000Z")
        code, out = self.registry(*self.reg_argv("show", "s-0001"))
        self.assertEqual((code, out["found"], out["label"]), (0, True, label))
        conn = sqlite3.connect(self.db)
        self.assertEqual(
            conn.execute("SELECT last_seen_at FROM sessions").fetchone()[0], "2026-01-01T00:00:00.000Z"
        )
        conn.close()
        self.assertEqual(self.registry(*self.reg_argv("show", "s-0099"))[0], 5)

    def test_a_seat_that_is_not_the_registered_one_gets_a_mismatch(self) -> None:
        # On a platform no seat owns the registry still answers for the stored row:  another seat's.
        self.register("s-0001", platform="testbed")
        argv = self.reg_argv("register", "s-0001", platform="testbed")
        argv[argv.index("TESTBED")] = "OPENCODE"
        code, out = self.registry(*argv)
        self.assertEqual(out["outcome"], "seat_mismatch")

    def test_a_platform_under_another_platforms_seat_is_refused_and_nothing_is_stored(self) -> None:
        # AFC-772:  codex is CODEX.  The registry API refuses it (400, code seat_platform_mismatch) and the client
        # answers that refusal as it is, exit 5:  an answer with an error the hook reads as "no letter yet".
        argv = self.reg_argv("register", "s-0001")
        argv[argv.index("CODEX")] = "OPENCODE"
        code, out = self.registry(*argv)
        self.assertEqual(code, 5, out)
        self.assertEqual(out["code"], "seat_platform_mismatch")
        self.assertIn("platform codex registers under seat CODEX, not OPENCODE", out["error"])
        self.assertNotIn("outcome", out)
        self.assertIsNone(self.lookup("s-0001"))
        self.assertEqual(self.register("s-0001")["outcome"], "registered")  # the right seat is not held up

    def test_each_platform_has_its_own_letters(self) -> None:
        one = self.register("s-0001", platform="codex")
        other = self.register("s-0001", platform="opencode")
        self.assertEqual(one["label"], other["label"])  # the same lowest pair, in two namespaces
        self.assertEqual(self.lookup("s-0001", platform="opencode")["label"], other["label"])

    def test_a_title_is_scanned_before_it_is_stored(self) -> None:
        token = secret_word()
        out = self.register("s-0001", title="use %s now" % token)
        self.assertEqual(self.lookup("s-0001")["title"], "use now")
        self.assertNotIn(token, json.dumps(out))

    def test_full_letters_issue_a_second_generation_and_evict_nothing(self) -> None:
        """Every doubled pair is live:  the next chat takes the next generation of the pair
        issued the fewest times, and no live chat is closed or relabeled to make room."""
        with mock.patch.dict(OR.LETTER_SPACES, {"double": ("AA", "BB")}):
            for sid in ("s-0001", "s-0002"):
                self.register(sid)
            code, out = self.registry(*self.reg_argv("register", "s-0003", letter_pick="lowest"))
        self.assertEqual(code, 0)
        # AA and BB were issued once each:  the alphabetically earliest of the tied takes it.
        self.assertEqual((out["label"], out["generation"]), ("AA", 2))
        for sid in ("s-0001", "s-0002"):
            self.assertEqual(self.lookup(sid)["state"], "active")
            self.assertEqual(self.lookup(sid)["generation"], 1)
        self.assertEqual((self.lookup("s-0001")["label"], self.lookup("s-0002")["label"]),
                         ("AA", "BB"))

    @unittest.skipUnless(PL._accepts(OR.register_session, "parent_session_id"), "this registry has no parent")
    def test_a_sub_thread_takes_the_pair_after_its_parent(self) -> None:
        parent = self.register("p-0001", letter_pick="primary")
        child = self.register("c-0001", letter_pick="primary", parent_session_id="p-0001")
        self.assertEqual(parent["label"][0], child["label"][0])
        self.assertNotEqual(parent["label"], child["label"])
        again = self.register("c-0002", letter_pick="primary", parent_session_id="p-0001")
        self.assertEqual(again["label"][0], parent["label"][0])
        self.assertNotIn(again["label"], (parent["label"], child["label"]))

    def test_an_unknown_parent_is_no_parent(self) -> None:
        out = self.register("c-0001", parent_session_id="never-registered")
        self.assertRegex(out["label"], PAIR)
        out = self.register("c-0002", parent_session_id="x")  # not a session id at all
        self.assertRegex(out["label"], PAIR)


class Calls:
    """The registry calls a chat makes, as a transport:  each argv is recorded and run through the registry side in
    process, which makes its one API call to the test's assigner."""

    def __init__(self, test: Base, fail: Exception | None = None):
        self.test, self.fail, self.calls = test, fail, []

    def __call__(self, argv):
        self.calls.append(list(argv))
        if self.fail is not None:
            raise self.fail
        out = io.StringIO()
        PL.registry_main(list(argv), env=self.test.env(), stdout=out)
        return PL._last_json(out.getvalue()) or {"error": "the registry gave no answer"}

    def ops(self) -> list[str]:
        return [c[0] for c in self.calls]


class FlakyCalls(Calls):
    """Calls whose assigner does not answer the first `times` calls of the ops named."""

    def __init__(self, test: Base, ops: tuple[str, ...] = (), times: int = 1):
        super().__init__(test)
        self.failing, self.times, self.failed = set(ops), times, 0

    def __call__(self, argv):
        if argv[0] in self.failing and self.failed < self.times:
            self.failed += 1
            self.calls.append(list(argv))
            return {"error": "the registry did not answer in time", "code": "timeout"}
        return super().__call__(argv)


class HookTests(Base):
    def hook(
        self,
        payload: dict,
        *,
        env: dict | None = None,
        runner=None,
        now: float | None = None,
        platform: str = "linux",
        spec: PL.PlatformSpec | None = None,
        transport=None,
        **flags,
    ) -> dict | None:
        out = io.StringIO()
        env = env if env is not None else self.server_env()
        code = PL.hook(
            spec or self.spec, env, io.StringIO(json.dumps(payload)), out,
            now=now, platform=platform, transport=transport or runner or Calls(self), **flags,
        )
        self.assertEqual(code, 0)
        text = out.getvalue().strip()
        return json.loads(text)["hookSpecificOutput"] if text else None

    def start(self, sid: str, source: str = "startup", **extra) -> dict | None:
        return self.hook(dict({"hook_event_name": "SessionStart", "session_id": sid, "source": source}, **extra))

    def prompt(self, sid: str, text: str, **extra) -> dict | None:
        return self.hook(dict({"hook_event_name": "UserPromptSubmit", "session_id": sid, "prompt": text}, **extra))

    def end(self, sid: str, reason: str = "", **kw) -> dict | None:
        return self.hook({"hook_event_name": "SessionEnd", "session_id": sid, "reason": reason}, **kw)

    def note(self, sid: str) -> dict:
        with open(os.path.join(self.state, "CODEX", "letters", sid + ".json")) as fh:
            return json.load(fh)

    def label(self, sid: str) -> str:
        return self.note(sid)["label"]

    def test_new_chat_gets_a_letter_then_a_title(self) -> None:
        out = self.start("s-0001")
        label = self.label("s-0001")
        self.assertRegex(label, PAIR)
        self.assertEqual(out["sessionTitle"], "%sNew Chat" % lead(label))
        self.assertIn("Codex %s" % label, out["additionalContext"])
        self.assertIn('"@**Codex** %s"' % label, out["additionalContext"])
        out = self.prompt("s-0001", "help get all PR issues addressed from review findings.",
                          session_title="%sNew Chat" % lead(label))
        self.assertEqual(out["sessionTitle"], "%sHelp Get All PR Issues Addressed" % lead(label))
        self.assertEqual(self.lookup("s-0001")["title"], "Help Get All PR Issues Addressed")
        self.assertIsNone(self.prompt("s-0001", "next", session_title="%sHelp Get All PR Issues Addressed" % lead(label)))

    def test_the_note_is_private_and_where_the_claude_notes_are(self) -> None:
        self.start("s-0001")
        path = os.path.join(self.state, "CODEX", "letters", "s-0001.json")
        self.assert_mode(path, 0o600)
        self.assert_mode(os.path.dirname(path), 0o700)
        self.assertEqual(self.note("s-0001")["platform"], "codex")

    def test_mac_registers_through_the_api_like_every_host(self) -> None:
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "m-0001", "source": "startup"},
                        env=self.env(), platform="darwin")
        self.assertRegex(out["sessionTitle"], r"^[A-Z]{2}\.1\.M: New Chat$")
        self.assertRegex(self.lookup("m-0001", "mac")["label"], PAIR)
        self.assertTrue(self.fake.requests)  # the one assigner answered, over its API

    def test_the_flag_names_the_location(self) -> None:
        ssh = Calls(self)
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"},
                        env=self.env(), transport=ssh, location_flag="server")
        self.assertIn("Codex", out["additionalContext"])
        self.assertEqual(len(ssh.calls), 1)

    def test_a_named_chat_keeps_its_words(self) -> None:
        out = self.start("s-0001", source="resume", session_title="Fleet PR Sweep")
        self.assertEqual(out["sessionTitle"], "%sFleet PR Sweep" % lead(self.label("s-0001")))
        self.assertIsNone(self.prompt("s-0001", "anything", session_title=out["sessionTitle"]))

    def test_a_resumed_chat_is_titled_from_its_own_store(self) -> None:
        spec = make_spec(stored_title=lambda payload, env: "rotate the infisical tokens " + secret_word())
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "resume"}, spec=spec)
        self.assertEqual(out["sessionTitle"], "%srotate the infisical tokens" % lead(self.label("s-0001")))
        # A fresh start asks the store for nothing.
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0002", "source": "startup"}, spec=spec)
        self.assertTrue(out["sessionTitle"].endswith(": New Chat"))

    def test_an_owners_acronym_survives_a_first_start(self) -> None:
        ssh = Calls(self)
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "resume",
                         "session_title": "PR: Review"}, transport=ssh)
        label = self.label("s-0001")
        self.assertEqual(out["sessionTitle"], "%sPR: Review" % lead(label))
        self.assertEqual(self.lookup("s-0001")["title"], "PR: Review")
        self.assertEqual(ssh.ops(), ["register", "title"])  # the first guess was wrong, so one more hop fixes it

    def test_a_chats_own_letter_comes_off_its_title(self) -> None:
        self.start("s-0001")
        label = self.label("s-0001")
        out = self.start("s-0001", source="resume", session_title="%sFleet Sweep" % lead(label))
        self.assertNotIn("sessionTitle", out or {})  # already right
        self.assertEqual(self.lookup("s-0001")["title"], "Fleet Sweep")

    # Two doubled pairs, and a second chat that held BB, so a freed pair can go to another chat:  a main chat takes the
    # free doubled pair issued the fewest times (owner, Nov 11 2026), so a freed AA is reissued only once BB caught up.
    @mock.patch.dict(OR.LETTER_SPACES, {"double": ("AA", "BB")})
    def test_clear_closes_and_reopen_checks_again(self) -> None:
        self.spec = make_spec(close_reasons=("clear", "logout", "other"), title_in_output=True)
        self.start("s-0001", session_title="Old Name")
        old = self.label("s-0001")
        self.start("s-0009")  # BB
        self.end("s-0009", "clear")
        self.end("s-0001", "clear")
        self.assertEqual(self.lookup("s-0001")["state"], "closed")
        self.assertEqual(self.note("s-0001")["ended"]["reason"], "clear")
        self.start("s-0002")  # takes the letter /clear freed
        self.assertEqual(self.label("s-0002"), old)
        out = self.start("s-0001", source="resume", session_title="%sOld Name" % lead(old))
        if not REOPEN_KEEPS_SPACE:
            self.assertEqual(self.note("s-0001")["state"], "failed")  # no single letter for a pair chat
            self.assertIn("pair letter", out["additionalContext"])
            return
        new = self.label("s-0001")
        # The Operator is asked again, and the chat keeps its pair and generation (owner, Dec 17 2026):  the chat
        # that took the pair meanwhile holds its next generation, so the title is already right and no letter changed.
        self.assertEqual((new, self.lookup("s-0001")["generation"]), (old, 1))
        self.assertEqual((self.label("s-0002"), self.lookup("s-0002")["generation"]), (old, 2))
        self.assertNotIn("sessionTitle", out)  # already right
        self.assertNotIn("went to another chat", out["additionalContext"])
        self.assertIn("  ", out["additionalContext"])  # rendered copy takes U+00A0 sentence gaps

    def test_exit_and_resume_keep_the_letter(self) -> None:
        self.spec = make_spec(close_reasons=("clear", "logout", "other"), title_in_output=True)
        self.start("s-0001")
        for reason in ("prompt_input_exit", "resume"):
            self.end("s-0001", reason)
            self.assertEqual(self.lookup("s-0001")["state"], "active")
        self.assertEqual(self.note("s-0001")["ended"]["reason"], "resume")

    def test_a_platform_with_no_reasons_closes_on_every_end(self) -> None:
        self.start("s-0001")
        self.end("s-0001", "archived")
        self.assertEqual(self.lookup("s-0001")["state"], "closed")
        self.assertEqual(self.note("s-0001")["state"], "closed")
        self.assertEqual(self.prompt("s-0001", "anything"), None)  # a closed chat's hook does nothing

    def test_a_host_can_name_its_own_reasons(self) -> None:
        self.start("s-0001")
        env = self.server_env(SESSION_LETTER_CLOSE_ON="clear")
        self.end("s-0001", "other", env=env)
        self.assertEqual(self.lookup("s-0001")["state"], "active")
        self.end("s-0001", "clear", env=env)
        self.assertEqual(self.lookup("s-0001")["state"], "closed")

    def test_clear_start_ignores_the_inherited_name(self) -> None:
        out = self.start("s-0001", source="clear", session_title="ZZ: Previous Chat")
        label = self.label("s-0001")
        self.assertNotIn("sessionTitle", out)  # a clear start does not apply a hook title
        self.assertFalse(self.note("s-0001")["titled"])
        out = self.prompt("s-0001", "write the tests", session_title="ZZ: Previous Chat")
        self.assertEqual(out["sessionTitle"], "%sWrite the Tests" % lead(label))

    # Two doubled pairs, and a second chat that held BB, so a freed pair can go to another chat:  a main chat takes the
    # free doubled pair issued the fewest times (owner, Nov 11 2026), so a freed AA is reissued only once BB caught up.
    @mock.patch.dict(OR.LETTER_SPACES, {"double": ("AA", "BB")})
    def test_a_letter_retired_while_open_is_reissued(self) -> None:
        self.start("s-0001")
        old = self.label("s-0001")
        self.start("s-0009")  # BB
        self.prompt("s-0001", "first task", session_title="%sNew Chat" % lead(old))
        reg = OR.SessionRegistry(self.db)
        try:
            reg.close(self.lookup("s-0009")["record_id"], source="test")
            reg.close(self.lookup("s-0001")["record_id"], source="test")
        finally:
            reg.close_db()
        self.start("s-0002")  # the freed letter goes to another chat
        self.assertEqual(self.label("s-0002"), old)
        later = time.time() + PL.TOUCH_SECONDS + 5
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "more",
                         "session_title": "%sFirst Task" % lead(old)}, now=later)
        if not REOPEN_KEEPS_SPACE:
            self.assertEqual(self.note("s-0001")["state"], "failed")  # no single letter for a pair chat
            self.assertEqual(out["sessionTitle"], "First Task")  # and the dead letter comes off its title
            return
        new = self.label("s-0001")
        # The pair was issued to another chat while this one was closed, and this chat has its own pair and
        # generation again (owner, Dec 17 2026):  the first beside the other chat's second, so the title is
        # already right.
        self.assertEqual((new, self.lookup("s-0001")["generation"]), (old, 1))
        self.assertEqual((self.label("s-0002"), self.lookup("s-0002")["generation"]), (old, 2))
        self.assertNotIn("sessionTitle", out)  # already right
        self.assertEqual(self.lookup("s-0001")["label"], new)

    def test_a_placeholder_is_never_taken_for_a_title(self) -> None:
        self.start("s-0001")
        label = self.label("s-0001")
        out = self.start("s-0001", source="resume", session_title="%sNew Chat" % lead(label))
        self.assertNotIn("sessionTitle", out)
        self.assertFalse(self.note("s-0001")["titled"])
        out = self.prompt("s-0001", "fix the build", session_title="%sNew Chat" % lead(label))
        self.assertEqual(out["sessionTitle"], "%sFix the Build" % lead(label))

    def test_a_bare_slash_command_waits_for_the_next_prompt(self) -> None:
        self.start("s-0001")
        label = self.label("s-0001")
        self.assertIsNone(self.prompt("s-0001", "/review", session_title="%sNew Chat" % lead(label)))
        self.assertFalse(self.note("s-0001")["titled"])
        out = self.prompt("s-0001", "fix the login bug", session_title="%sNew Chat" % lead(label))
        self.assertEqual(out["sessionTitle"], "%sFix the Login Bug" % lead(label))

    def test_a_prompt_with_a_secret_names_nothing_and_leaks_nothing(self) -> None:
        token = secret_word()
        ssh = Calls(self)
        self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, transport=ssh)
        label = self.label("s-0001")
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001",
                         "prompt": "rotate %s today" % token, "session_title": "%sNew Chat" % lead(label)}, transport=ssh)
        self.assertEqual(out["sessionTitle"], "%sRotate Today" % lead(label))
        self.assertEqual(self.lookup("s-0001")["title"], "Rotate Today")
        with open(os.path.join(self.state, "CODEX", "letters", "s-0001.json")) as fh:
            self.assertNotIn(token, fh.read())
        self.assertNotIn(token, json.dumps(ssh.calls))

    def test_steady_state_prompts_cost_no_hop_and_a_touch_is_rare(self) -> None:
        ssh = Calls(self)
        self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, transport=ssh)
        label = self.label("s-0001")
        title = "%sFix the Build" % lead(label)
        self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "fix the build",
                   "session_title": "%sNew Chat" % lead(label)}, transport=ssh)
        self.assertEqual(ssh.ops(), ["register", "title"])
        for i in range(5):
            self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "more %d" % i,
                       "session_title": title}, transport=ssh)
        self.assertEqual(len(ssh.calls), 2)
        later = time.time() + PL.TOUCH_SECONDS + 5
        self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "later",
                   "session_title": title}, transport=ssh, now=later)
        self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "later still",
                   "session_title": title}, transport=ssh, now=later + 60)
        self.assertEqual(ssh.ops(), ["register", "title", "touch"])

    def test_a_renamed_chat_keeps_its_letter_and_the_operator_follows(self) -> None:
        self.start("s-0001")
        label = self.label("s-0001")
        self.prompt("s-0001", "fix the build", session_title="%sNew Chat" % lead(label))
        # The owner renames it and drops the letter: the letter goes back, and the Operator has the new words.
        out = self.prompt("s-0001", "next", session_title="Better Name")
        self.assertEqual(out["sessionTitle"], "%sBetter Name" % lead(label))
        self.assertEqual(self.lookup("s-0001")["title"], "Better Name")
        # The owner renames it and keeps the letter: only the Operator needs to hear.
        ssh = Calls(self)
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "x",
                         "session_title": "%sOther Words" % lead(label)}, transport=ssh)
        self.assertIsNone(out)
        self.assertEqual(self.lookup("s-0001")["title"], "Other Words")
        self.assertEqual(ssh.ops(), ["title"])
        # A platform that ignores the title it was given is not asked again for the same name.
        for _ in range(3):
            self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "x",
                       "session_title": "Stubborn Name"}, transport=ssh)
        self.assertEqual(ssh.ops(), ["title", "title"])

    # ---- a letter the registry changes in place: the title follows it ----

    def move_letter(self, sid: str, letter: str = "", generation: int = 0) -> None:
        """Change the live letter (or generation) of a chat's record in place, as a relabel or a restore does."""
        record = self.lookup(sid)["record_id"]
        conn = sqlite3.connect(self.db)
        with conn:
            if letter:
                conn.execute("UPDATE alias_assignments SET letter = ? WHERE record_id = ? AND retired_at IS NULL",
                             (letter, record))
            if generation:
                conn.execute("UPDATE alias_assignments SET generation = ? WHERE record_id = ? AND retired_at IS NULL",
                             (generation, record))
        conn.close()

    def titled_chat(self) -> str:
        self.start("s-0001")
        label = self.label("s-0001")
        self.prompt("s-0001", "fix the build", session_title="%sNew Chat" % lead(label))
        return label

    def test_a_letter_the_registry_moved_retitles_the_chat_on_its_next_touch(self) -> None:
        old = self.titled_chat()
        self.move_letter("s-0001", "QX")
        ssh = Calls(self)
        later = time.time() + PL.TOUCH_SECONDS + 5
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "more",
                         "session_title": "%sFix the Build" % lead(old)}, transport=ssh, now=later)
        self.assertEqual(ssh.ops(), ["touch"])
        self.assertEqual(out["sessionTitle"], "QX.1.S: Fix the Build")
        self.assertIn("letter changed from %s to QX" % old, out["additionalContext"])
        self.assertIn('"@**Codex** QX"', out["additionalContext"])
        note = self.note("s-0001")
        self.assertEqual((note["label"], note["placeholder"]), ("QX", "QX.1.S: New Chat"))
        self.assertIn(old, note["labels"])  # a title that still shows the old letter is read as this chat's
        # The next prompt has nothing to change, whether the platform shows the new title or still the old one.
        self.assertIsNone(self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "x",
                                     "session_title": "QX.1.S: Fix the Build"}, transport=ssh, now=later + 60))
        self.assertEqual(ssh.ops(), ["touch"])

    def test_a_title_answer_with_a_new_letter_retitles_the_chat(self) -> None:
        old = self.titled_chat()
        self.move_letter("s-0001", "QX")
        out = self.prompt("s-0001", "next", session_title="%sBetter Name" % lead(old))  # a rename: a title call
        self.assertEqual(out["sessionTitle"], "QX.1.S: Better Name")
        self.assertIn("letter changed from %s to QX" % old, out["additionalContext"])
        self.assertEqual(self.lookup("s-0001")["title"], "Better Name")
        self.assertEqual(self.label("s-0001"), "QX")

    def test_the_same_letter_and_generation_change_nothing(self) -> None:
        label = self.titled_chat()
        before = self.note("s-0001")
        later = time.time() + PL.TOUCH_SECONDS + 5
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "more",
                         "session_title": "%sFix the Build" % lead(label)}, now=later)
        self.assertIsNone(out)
        after = self.note("s-0001")
        self.assertEqual((after["label"], after["generation"]), (before["label"], before["generation"]))

    def test_a_generation_alone_is_folded_in_silently(self) -> None:
        label = self.titled_chat()
        self.move_letter("s-0001", generation=2)
        later = time.time() + PL.TOUCH_SECONDS + 5
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "more",
                         "session_title": "%sFix the Build" % lead(label)}, now=later)
        self.assertIsNone(out)  # no title and nothing said
        note = self.note("s-0001")
        self.assertEqual((note["label"], note["generation"]), (label, 2))

    def test_an_old_registry_touch_answer_without_a_letter_changes_nothing(self) -> None:
        class OldRegistry(Calls):
            """A Mac on a runtime from before the touch named the letter."""

            def __call__(self, argv):
                answer = super().__call__(argv)
                if argv[0] == "touch":
                    answer = {k: v for k, v in answer.items() if k not in ("label", "generation")}
                return answer

        label = self.titled_chat()
        self.move_letter("s-0001", "QX")
        ssh = OldRegistry(self)
        later = time.time() + PL.TOUCH_SECONDS + 5
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "more",
                         "session_title": "%sFix the Build" % lead(label)}, transport=ssh, now=later)
        self.assertEqual(ssh.ops(), ["touch"])
        self.assertIsNone(out)
        self.assertEqual(self.label("s-0001"), label)

    def test_follow_letter_reads_only_a_live_answer_with_a_letter(self) -> None:
        base = {"state": "open", "label": "AA", "generation": 1, "record_id": "r1"}
        for answer in ({"ok": True, "record_id": "r1"}, {"retired": True, "record_id": "r1"},
                       {"error": "the registry host did not answer"}, {"ok": True, "label": ""}, {}):
            note = dict(base)
            self.assertEqual(PL.follow_letter(note, answer), "", answer)
            self.assertEqual(note, base, answer)
        note = dict(base, state="closed")
        self.assertEqual(PL.follow_letter(note, {"ok": True, "label": "QX", "generation": 1}), "")
        self.assertEqual(note["label"], "AA")
        note = dict(base)
        self.assertEqual(PL.follow_letter(note, {"ok": True, "label": "QX", "generation": 3, "record_id": "r1"}), "AA")
        self.assertEqual((note["label"], note["generation"]), ("QX", 3))

    def test_a_new_letter_without_a_generation_is_the_first_generation(self) -> None:
        note = {"state": "open", "label": "AA", "generation": 3, "record_id": "r1"}
        self.assertEqual(PL.follow_letter(note, {"ok": True, "label": "QX"}), "AA")
        self.assertEqual((note["label"], note["generation"]), ("QX", 1))
        for bad in (None, 0, True, "2"):
            note = {"state": "open", "label": "AA", "generation": 3}
            PL.follow_letter(note, {"ok": True, "label": "QX", "generation": bad})
            self.assertEqual(note["generation"], 1, bad)
        note = {"state": "open", "label": "AA", "generation": 3}
        PL.follow_letter(note, {"ok": True, "label": "AA"})  # the same letter with none:  the note keeps its own
        self.assertEqual(note["generation"], 3)

    def test_a_title_answer_refreshes_the_record_id(self) -> None:
        self.titled_chat()
        code, answer = self.registry(*self.reg_argv("title", "s-0001", title="Words"))
        self.assertEqual(code, 0, answer)
        self.assertEqual(answer["record_id"], self.lookup("s-0001")["record_id"])
        note = {"state": "open", "label": "AA", "generation": 1, "record_id": "old"}
        PL.follow_letter(note, {"ok": True, "label": "QX", "generation": 1, "record_id": "r2"})
        self.assertEqual(note["record_id"], "r2")

    def test_a_rename_that_only_drops_the_letter_touches_on_schedule_and_follows_a_moved_letter(self) -> None:
        spec = make_spec(events={"session.created": "start", "session.renamed": "rename", "session.deleted": "end"},
                         output="json")
        start = time.time()

        def rename(title: str, now: float, ssh: Calls) -> dict | None:
            out = io.StringIO()
            PL.hook(spec, self.server_env(), io.StringIO(json.dumps(
                {"event": "session.renamed", "session_id": "s-0001", "title": title})), out, transport=ssh, now=now)
            text = out.getvalue().strip()
            return json.loads(text)["platform_letter"] if text else None

        PL.hook(spec, self.server_env(), io.StringIO(json.dumps({"event": "session.created", "session_id": "s-0001"})),
                io.StringIO(), transport=Calls(self), now=start)
        old = self.label("s-0001")
        rename("Fresh Name", start + 1, Calls(self))  # the words reach the Operator
        self.move_letter("s-0001", "QX")
        path = os.path.join(self.state, "CODEX", "letters", "s-0001.json")

        def forget_seen() -> None:  # the platform shows the bare words again, as a name it was not told
            note = self.note("s-0001")
            note.pop("seen", None)
            with open(path, "w") as fh:
                json.dump(note, fh)

        # Within TOUCH_SECONDS of the last call a letter-only rename costs no registry call, as a prompt would not.
        forget_seen()
        ssh = Calls(self)
        body = rename("Fresh Name", start + 60, ssh)
        self.assertEqual(ssh.ops(), [])
        self.assertEqual(body["title"], "%sFresh Name" % lead(old))
        # Once a touch is due, the rename makes it and takes the letter the registry holds now.
        forget_seen()
        body = rename("Fresh Name", start + PL.TOUCH_SECONDS + 5, ssh)
        self.assertEqual(ssh.ops(), ["touch"])
        self.assertEqual((body["label"], body["title"]), ("QX", "QX.1.S: Fresh Name"))
        self.assertIn("letter changed from %s to QX" % old, body["context"])

    def test_the_api_touch_answer_passes_the_letter_on_and_an_old_one_names_none(self) -> None:
        new = {"record_id": "r1", "outcome": "seen", "label": "QX", "generation": 2}
        self.assertEqual(PL._touch_answer(new), {"ok": True, "record_id": "r1", "label": "QX", "generation": 2})
        self.assertEqual(PL._touch_answer({"record_id": "r1", "outcome": "seen"}), {"ok": True, "record_id": "r1"})

    def test_a_rename_event_follows_a_moved_letter(self) -> None:
        spec = make_spec(events={"session.created": "start", "session.renamed": "rename", "session.deleted": "end"},
                         output="json")
        PL.hook(spec, self.server_env(), io.StringIO(json.dumps({"event": "session.created", "session_id": "s-0001"})),
                io.StringIO(), transport=Calls(self))
        old = self.label("s-0001")
        self.move_letter("s-0001", "QX")
        out = io.StringIO()
        PL.hook(spec, self.server_env(), io.StringIO(json.dumps(
            {"event": "session.renamed", "session_id": "s-0001", "title": "Fresh Name"})), out, transport=Calls(self))
        body = json.loads(out.getvalue())["platform_letter"]
        self.assertEqual((body["label"], body["title"]), ("QX", "QX.1.S: Fresh Name"))
        self.assertIn("letter changed from %s to QX" % old, body["context"])

    # ---- AFC-694:  the Linear issues a turn touched go to the registry ----

    def transcript(self, *entries, name: str = "t.jsonl") -> str:
        """Append transcript lines (dicts as JSON, strings as they are) under the platform's home folder."""
        folder = os.path.join(self.home, ".codex", "sessions")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        with open(path, "a", encoding="utf-8") as fh:
            for entry in entries:
                fh.write((json.dumps(entry) if isinstance(entry, dict) else entry) + "\n")
        return path

    def issues_held(self, sid: str = "s-0001") -> list[str]:
        found = OR.resolve_label(self.db, "codex", self.label(sid)) or {}
        return sorted(i["id"] for i in found.get("issues", []))

    def turn(self, ssh, text: str = "go", **extra) -> dict | None:
        label = self.label("s-0001")
        return self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": text,
                          "session_title": "%sFix the Build" % lead(label), **extra}, transport=ssh)

    def test_a_turn_records_the_issues_its_transcript_names_and_sends_only_a_change(self) -> None:
        self.titled_chat()
        path = self.transcript(
            {"type": "user", "message": {"role": "user", "content": "please fix AFC-694 today"}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "input": {"command": 'simple-chat post --topic "OPS-12 rollout" --body x'}}]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "content": "a file that names AFC-999 and posted id 5 to #WIP › CT-7 notes"}]},
             "toolUseResult": {"stdout": "AFC-998"}},
        )
        ssh = Calls(self)
        self.assertIsNone(self.turn(ssh, transcript_path=path))  # nothing changes on screen
        self.assertEqual(ssh.ops(), ["issues"])
        self.assertEqual(self.issues_held(), ["AFC-694", "CT-7", "OPS-12"])  # not what a tool's output read
        note = self.note("s-0001")
        self.assertEqual(note["issues_sent"], ["AFC-694", "CT-7", "OPS-12"])
        self.assertEqual(note["issues_scan"]["offset"], os.path.getsize(path))
        # No new lines, or only ids it already sent:  no registry call.
        self.turn(ssh, transcript_path=path)
        self.transcript({"type": "assistant", "message": {"content": "still on AFC-694"}})
        self.turn(ssh, transcript_path=path)
        self.assertEqual(ssh.ops(), ["issues"])
        # A new id is a change, and it goes first.
        self.transcript({"type": "assistant", "message": {"content": "now SWU-3"}})
        self.turn(ssh, transcript_path=path)
        self.assertEqual(ssh.ops(), ["issues", "issues"])
        self.assertEqual(self.issues_held(), ["AFC-694", "CT-7", "OPS-12", "SWU-3"])
        self.assertEqual(self.note("s-0001")["issues"][0]["id"], "SWU-3")

    def test_a_turn_records_the_issue_its_branch_names(self) -> None:
        self.titled_chat()
        repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(repo)
        git = ["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run(git + ["init", "-q", "-b", "codex/afc-701-letter-issues"], check=True)
        subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "x"], check=True)
        ssh = Calls(self)
        self.turn(ssh, cwd=repo)
        self.assertEqual(ssh.ops(), ["issues"])
        self.assertEqual(self.issues_held(), ["AFC-701"])
        # A folder that is no git tree, or no folder at all, gives nothing.
        self.assertEqual(PL.branch_issue_ids(self.tmp.name), set())
        self.assertEqual(PL.branch_issue_ids(os.path.join(self.tmp.name, "gone")), set())

    def test_hook_data_with_neither_a_transcript_nor_a_folder_sends_nothing(self) -> None:
        self.titled_chat()
        ssh = Calls(self)
        self.turn(ssh)
        self.assertEqual(ssh.ops(), [])
        self.assertNotIn("issues", self.note("s-0001"))

    def test_a_transcript_outside_the_home_folder_is_never_read(self) -> None:
        self.titled_chat()
        outside = os.path.join(self.tmp.name, "elsewhere.jsonl")
        with open(outside, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "user", "message": {"content": "AFC-694"}}) + "\n")
        ssh = Calls(self)
        self.turn(ssh, transcript_path=outside)
        self.assertEqual(ssh.ops(), [])

    def test_a_registry_that_fails_or_does_not_know_the_op_is_silent_and_asked_again_later(self) -> None:
        class OldMac(Calls):
            """An assigner from before the op:  its parser refuses the whole call."""

            def __call__(self, argv):
                if argv[0] == "issues":
                    self.calls.append(list(argv))
                    return {"error": "bad arguments"}
                return super().__call__(argv)

        label = self.titled_chat()
        path = self.transcript({"type": "user", "message": {"content": "AFC-694"}})
        ssh = OldMac(self)
        start = time.time()
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "go",
                         "session_title": "%sFix the Build" % lead(label), "transcript_path": path},
                        transport=ssh, now=start)
        self.assertIsNone(out)  # the prompt is untouched
        note = self.note("s-0001")
        self.assertEqual([i["id"] for i in note["issues"]], ["AFC-694"])
        self.assertNotIn("issues_sent", note)
        self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "go",
                   "session_title": "%sFix the Build" % lead(label), "transcript_path": path}, transport=ssh, now=start + 60)
        self.assertEqual(ssh.ops(), ["issues"])  # not again inside the wait
        self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "go",
                   "session_title": "%sFix the Build" % lead(label), "transcript_path": path},
                  transport=Calls(self), now=start + PL.RETRY_SECONDS + 5)
        self.assertEqual(self.issues_held(), ["AFC-694"])

    def test_issue_ids_in_lines_reads_the_chats_own_words_and_any_posted_topic(self) -> None:
        lines = [
            json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "AFC-1 and CTS-2"}]}}),
            json.dumps({"type": "function_call_output", "output": "OPS-3"}),
            json.dumps({"isMeta": True, "message": {"content": "OPS-4"}}),
            json.dumps({"type": "tool_result", "content": "simple-chat post --topic 'CC-5 x'"}),
            "plain text names UM-6, afc-7 and XAFC-8",
            json.dumps({"input": {"command": "simple-chat post --topic=FL-9"}}),
        ]
        self.assertEqual(PL.issue_ids_in_lines(lines), {"AFC-1", "CTS-2", "CC-5", "UM-6", "FL-9"})

    def test_issue_ids_in_lines_reads_past_a_type_that_is_not_a_string(self) -> None:
        # A tool input that carries a JSON schema has "type" holding a list or a mapping;  it must not
        # stop the scan (Sentry on #1762).
        lines = [
            json.dumps({"input": {"schema": {"type": ["string", "null"]}, "note": "AFC-11"}}),
            json.dumps({"type": {"nested": True}, "text": "CTS-12"}),
        ]
        self.assertEqual(PL.issue_ids_in_lines(lines), {"AFC-11", "CTS-12"})

    def test_issue_ids_in_lines_skips_runtime_context_but_keeps_chat_content(self) -> None:
        bootstrap = (
            "# AGENTS.md instructions for /repo\n<INSTRUCTIONS>Example AFC-900 rules"
            "</INSTRUCTIONS>\n<environment_context>Example CTS-901 path"
            "</environment_context>"
        )
        lines = [
            json.dumps({"type": "response_item", "payload": {
                "type": "message", "role": "developer", "content": [
                    {"type": "input_text", "text": (
                        "Injected UM-902; old receipt: posted id 8 to #WIP › AFC-906 example"
                    )}]}}),
            json.dumps({"type": "response_item", "payload": {
                "type": "message", "role": "system", "content": (
                    "Injected CT-903; simple-chat post --topic 'OPS-907 old example'"
                )}}),
            json.dumps({"type": "world_state", "text": "Startup AFC-904"}),
            json.dumps({"type": "message", "role": "user", "content": bootstrap}),
            json.dumps({"type": "event_msg", "payload": {
                "type": "user_message", "message": bootstrap.replace("AFC-900", "AFC-905")}}),
            json.dumps({"type": "message", "role": "user", "content": "Please fix AFC-1"}),
            json.dumps({"type": "message", "role": "user", "content": (
                "Please preserve this quoted context: > # AGENTS.md instructions for /repo "
                "<INSTRUCTIONS>Example AFC-910</INSTRUCTIONS> "
                "<environment_context>Example CTS-911</environment_context>"
            )}),
            json.dumps({"type": "message", "role": "assistant", "content": "I fixed CTS-2"}),
            json.dumps({"type": "tool_use", "input": {"command": "run --issue OPS-3"}}),
            json.dumps({"type": "tool_result", "content": "posted id 4 to #WIP › CC-5 rollout"}),
        ]
        self.assertEqual(PL.issue_ids_in_lines(lines), {
            "AFC-1", "AFC-910", "CC-5", "CTS-2", "CTS-911", "OPS-3",
        })

    def test_issue_ids_in_lines_keeps_a_request_after_a_quoted_bootstrap(self) -> None:
        request = (
            "# AGENTS.md instructions for /repo\n<INSTRUCTIONS>Example AFC-900 rules"
            "</INSTRUCTIONS>\n<environment_context>Example CTS-901 path"
            "</environment_context>\nPlease fix AFC-912 in this request."
        )
        event = (
            "# AGENTS.md instructions for /repo\n<INSTRUCTIONS>Example AFC-900 rules"
            "</INSTRUCTIONS>\n<environment_context>Example CTS-901 path"
            "</environment_context>\nPlease also fix OPS-913."
        )
        lines = [
            json.dumps({"type": "message", "role": "user", "content": request}),
            json.dumps({"type": "event_msg", "payload": {
                "type": "user_message", "message": event,
            }}),
        ]
        self.assertEqual(PL.issue_ids_in_lines(lines), {"AFC-912", "OPS-913"})

    def test_issue_ids_in_lines_keeps_text_blocks_after_an_injected_bootstrap(self) -> None:
        line = json.dumps({"type": "message", "role": "user", "content": [
            {"type": "text", "text": (
                "# AGENTS.md instructions for /repo\n<INSTRUCTIONS>Example AFC-920 rules"
                "</INSTRUCTIONS>\n<environment_context>Example CTS-921 path</environment_context>"
            )},
            {"type": "text", "text": "Please link the actual request UM-922."},
        ]})
        self.assertEqual(PL.issue_ids_in_lines([line]), {"UM-922"})

    def test_issue_ids_in_lines_skips_standalone_agents_bootstrap_and_keeps_suffix(self) -> None:
        line = json.dumps({"type": "message", "role": "user", "content": (
            "# AGENTS.md instructions for /repo\n<INSTRUCTIONS>Example AFC-930 rules"
            "</INSTRUCTIONS>\nPlease link actual work CT-931."
        )})
        self.assertEqual(PL.issue_ids_in_lines([line]), {"CT-931"})

    def test_issue_ids_in_lines_ignores_environment_example_inside_instructions(self) -> None:
        line = json.dumps({"type": "message", "role": "user", "content": (
            "# AGENTS.md instructions for /repo\n<INSTRUCTIONS>Example AFC-940; literal "
            "<environment_context>Example OPS-941</environment_context></INSTRUCTIONS>\n"
            "<environment_context>Startup CTS-942</environment_context>\n"
            "Please link actual work CT-943."
        )})
        self.assertEqual(PL.issue_ids_in_lines([line]), {"CT-943"})

    def test_issue_ids_in_lines_keeps_bootstrap_suffix_quoted_inside_tool_result(self) -> None:
        bootstrap_request = (
            "# AGENTS.md instructions for /repo\n<INSTRUCTIONS>Example AFC-950"
            "</INSTRUCTIONS>\nPlease fix quoted AFC-951."
        )
        lines = [
            json.dumps({"type": "tool_result", "content": {
                "type": "message", "role": "user", "content": bootstrap_request,
            }}),
            json.dumps({"type": "message", "role": "user", "content": "Fix actual AFC-952."}),
        ]
        self.assertEqual(PL.issue_ids_in_lines(lines), {"AFC-952"})

    def test_issue_ids_in_lines_keeps_user_text_before_inline_environment_example(self) -> None:
        line = json.dumps({"type": "message", "role": "user", "content": (
            "# AGENTS.md instructions for /repo\n<INSTRUCTIONS>Example AFC-960 rules"
            "</INSTRUCTIONS>\nFix AFC-961 and consider "
            "<environment_context>an inline example</environment_context>."
        )})
        self.assertEqual(PL.issue_ids_in_lines([line]), {"AFC-961"})

    def test_read_new_lines_reads_only_new_whole_lines_within_its_cap(self) -> None:
        root = os.path.join(self.home, ".codex")
        path = self.transcript("one AFC-1", "two AFC-2")
        lines, scan = PL.read_new_lines(path, root, None)
        self.assertEqual(lines, ["one AFC-1", "two AFC-2"])
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("three AFC-3\nfour, half writ")
        lines, scan = PL.read_new_lines(path, root, scan)
        self.assertEqual(lines, ["three AFC-3"])  # the line still being written waits
        self.assertEqual(PL.read_new_lines(path, root, scan)[0], [])
        # Include the preceding LF in the byte budget even when the file uses CRLF.
        with mock.patch.object(PL, "ISSUE_SCAN_BYTES", len(b"line 49 AFC-49") + len(os.linesep) + 1):
            big = self.transcript(*["line %d AFC-%d" % (n, n) for n in range(50)], name="big.jsonl")
            lines, scan = PL.read_new_lines(big, root, None)
        self.assertEqual(lines, ["line 49 AFC-49"])  # only the tail, from its first whole line
        self.assertEqual(scan["offset"], os.path.getsize(big))
        with self.assertRaises(ValueError):
            PL.read_new_lines(path, os.path.join(self.home, "other"), None)

    def test_branch_issue_ids_is_silent_on_every_failure(self) -> None:
        def answer(stdout: str = "", code: int = 0, raises: Exception | None = None):
            def run(*args, **kwargs):
                self.assertEqual(kwargs["timeout"], PL.ISSUE_GIT_TIMEOUT)
                if raises:
                    raise raises
                return SimpleNamespace(stdout=stdout, returncode=code)
            return run

        here = self.tmp.name
        self.assertEqual(PL.branch_issue_ids(here, answer("claude/ops-12-x\n")), {"OPS-12"})
        self.assertEqual(PL.branch_issue_ids(here, answer("HEAD\n")), set())
        self.assertEqual(PL.branch_issue_ids(here, answer("", 128)), set())
        self.assertEqual(PL.branch_issue_ids(here, answer(raises=subprocess.TimeoutExpired("git", 2))), set())
        self.assertEqual(PL.branch_issue_ids(here, answer(raises=OSError("no git"))), set())

    def test_origin_project_names_the_repo_of_the_working_directory(self) -> None:
        def answer(stdout: str = "", code: int = 0, raises: Exception | None = None):
            def run(*args, **kwargs):
                self.assertEqual(kwargs["timeout"], PL.ISSUE_GIT_TIMEOUT)
                if raises:
                    raise raises
                return SimpleNamespace(stdout=stdout, returncode=code)
            return run

        here = self.tmp.name
        self.assertEqual(
            PL.origin_project(here, answer("git@github.com:Simple-With-Us/AI-Fleet-Coordinator.git\n")),
            "AI-Fleet-Coordinator",
        )
        self.assertEqual(
            PL.origin_project(here, answer("https://github.com/Simple-With-Us/FleetLink.git\n")), "FleetLink"
        )
        self.assertEqual(
            PL.origin_project(here, answer("ssh://git@github.com/Simple-With-Us/BotFleet\n")), "BotFleet"
        )
        self.assertEqual(PL.origin_project(here, answer("", 128)), "")  # no origin remote
        self.assertEqual(PL.origin_project(here, answer("not a repo name\n")), "")  # not a name at all
        self.assertEqual(PL.origin_project(here, answer(raises=subprocess.TimeoutExpired("git", 2))), "")
        self.assertEqual(PL.origin_project(here, answer(raises=OSError("no git"))), "")
        self.assertEqual(PL.origin_project(os.path.join(here, "gone"), answer()), "")
        self.assertEqual(PL.origin_project(None, answer()), "")

    def test_a_start_registers_the_repo_of_the_chats_working_directory(self) -> None:
        with mock.patch.object(PL, "origin_project", return_value="AI-Fleet-Coordinator") as seen:
            self.start("s-0001", cwd=self.tmp.name)
        seen.assert_called_once_with(self.tmp.name)
        self.assertEqual(self.lookup("s-0001")["project"], "AI-Fleet-Coordinator")

    def test_a_start_without_a_repo_registers_no_project(self) -> None:
        with mock.patch.object(PL, "origin_project", return_value=""):
            self.start("s-0001", cwd=self.tmp.name)
        self.assertEqual(self.lookup("s-0001")["project"], "")

    def test_a_resume_updates_the_repo_exactly_like_the_title(self) -> None:
        self.start("s-0001", source="startup")
        self.assertEqual(self.lookup("s-0001")["project"], "")
        with mock.patch.object(PL, "origin_project", return_value="FleetLink"):
            self.start("s-0001", source="resume")
        self.assertEqual(self.lookup("s-0001")["project"], "FleetLink")

    def test_a_retried_registration_carries_the_repo_too(self) -> None:
        flaky = FlakyCalls(self, ops=("register",))
        at = 1_000_000.0
        with mock.patch.object(PL, "origin_project", return_value="BotFleet"):
            self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup",
                       "cwd": self.tmp.name}, transport=flaky, now=at)
            self.assertIsNone(self.lookup("s-0001"))
            self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "next",
                       "cwd": self.tmp.name}, transport=Calls(self), now=at + PL.RETRY_SECONDS + 1)
        self.assertEqual(self.lookup("s-0001")["project"], "BotFleet")

    def test_sync_issues_sends_on_change_only_and_reads_an_old_answer_as_taken(self) -> None:
        sent: list[str] = []

        def send(text: str) -> dict:
            sent.append(text)
            return {"ok": True}  # an answer with no `issues` field:  the registry took what it was sent

        note: dict = {}
        path = self.transcript("AFC-1")
        PL.sync_issues(note, {"transcript_path": path}, self.home, 1000.0, send)
        self.assertEqual(len(sent), 1)
        self.assertEqual(json.loads(sent[0]), [{"id": "AFC-1", "seen_at": "1970-01-01T00:16:40Z"}])
        self.assertEqual(note["issues_sent"], ["AFC-1"])
        PL.sync_issues(note, {"transcript_path": path}, self.home, 2000.0, send)
        self.assertEqual(len(sent), 1)

        def broken(text: str) -> dict:
            raise RuntimeError("boom")

        self.transcript("AFC-2")
        PL.sync_issues(note, {"transcript_path": path}, self.home, 3000.0, broken)  # never raises
        self.assertEqual(note["issues_sent"], ["AFC-1"])

    # ---- AFC-702:  the end of a turn reports its issues and topics ----

    def turn_spec(self) -> PL.PlatformSpec:
        return make_spec(events={**PL.DEFAULT_EVENTS, "Stop": "turn"})

    def test_a_turn_end_event_reports_without_a_further_prompt_and_closes_nothing(self) -> None:
        spec = self.turn_spec()
        self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, spec=spec)
        path = self.transcript(
            {"type": "user", "message": {"content": "start on AFC-1"}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "t1", "name": "Bash",
                 "input": {"command": 'simple-chat post --topic "AFC-1 plan" --body x'}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1",
                                                      "content": "posted id 3 to #Work-In-Progress › AFC-1 plan"}]}},
        )
        ssh = Calls(self)
        out = self.hook({"hook_event_name": "Stop", "session_id": "s-0001", "transcript_path": path},
                        spec=spec, transport=ssh)
        self.assertIsNone(out)  # a turn end prints nothing
        self.assertEqual(ssh.ops(), ["issues"])
        self.assertEqual(self.issues_held(), ["AFC-1"])
        note = self.note("s-0001")
        self.assertEqual(note["state"], "open")
        self.assertEqual([t["topic"] for t in note["topics"]], ["AFC-1 plan"])
        self.assertNotIn("ended", note)
        # The prompt after it reads from where the turn end left off:  nothing new, no second issues call (it may
        # still title the chat, which is the prompt's own work).
        self.turn(ssh, transcript_path=path)
        self.assertEqual(ssh.ops().count("issues"), 1)

    def test_a_turn_end_for_a_closed_or_unknown_chat_does_nothing(self) -> None:
        spec = self.turn_spec()
        path = self.transcript({"type": "user", "message": {"content": "AFC-1"}})
        ssh = Calls(self)
        self.assertIsNone(self.hook({"hook_event_name": "Stop", "session_id": "s-0009", "transcript_path": path},
                                    spec=spec, transport=ssh))
        self.assertEqual(ssh.calls, [])
        note = {"state": "closed", "label": "AA"}
        PL.end_of_turn(note, {"transcript_path": path}, self.home, 1000.0, lambda text: {"ok": True})
        self.assertEqual(note, {"state": "closed", "label": "AA"})

    def test_a_turn_end_with_the_registry_unreachable_is_silent_and_waits_to_ask_again(self) -> None:
        calls: list[str] = []

        def down(text: str) -> dict:
            calls.append(text)
            return {"error": "ssh to the Mac timed out"}

        note: dict = {"state": "open", "label": "AA"}
        path = self.transcript("AFC-1")
        PL.end_of_turn(note, {"transcript_path": path}, self.home, 1000.0, down)
        PL.end_of_turn(note, {"transcript_path": path}, self.home, 1000.0 + 60, down)
        self.assertEqual(len(calls), 1)
        self.assertEqual(note["issues_failed_at"], 1000.0)
        self.assertEqual([i["id"] for i in note["issues"]], ["AFC-1"])

    def test_the_turn_event_is_one_a_spec_may_map_to(self) -> None:
        self.assertIn("turn", PL.EVENTS)
        self.assertEqual(PL.canonical_event(self.turn_spec(), {"hook_event_name": "Stop"}), "turn")
        self.assertEqual(PL.canonical_event(make_spec(), {"hook_event_name": "Stop"}), "")  # none by default

    @staticmethod
    def calls(*uses: tuple[str, str, dict]) -> str:
        return json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": cid, "name": name, "input": args} for cid, name, args in uses]}})

    @staticmethod
    def results(*outs: tuple[str, object, bool]) -> str:
        return json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": cid, "content": content, "is_error": err}
            for cid, content, err in outs]}})

    def test_topics_in_lines_counts_a_post_only_when_its_own_result_comes_back(self) -> None:
        lines = [
            self.calls(
                ("a", "Bash", {"command": "cd x && simple-chat --as CLAUDE post --topic 'First one' -b 'a; b'"}),
                ("b", "mcp__26a3__zulip_post", {"channel": "Work-In-Progress", "topic": "  Second   one  "}),
                ("c", "mcp__26a3__zulip_read_topic", {"topic": "Only read"}),
                ("d", "Bash", {"command": 'TOPIC="Third one"; simple-chat post --topic "$TOPIC" --body x'}),
            ),
            self.results(
                ("a", "posted id 5 to #Work-In-Progress › First one", False),
                ("b", [{"type": "text", "text": "{\"id\": 6}"}], False),
                ("c", "a topic someone else posted", False),
                ("d", "posted id 7 to #Work-In-Progress › Third one", False),
            ),
            "{not json",
        ]
        self.assertEqual(PL.topics_in_lines(lines), ["First one", "Second one", "Third one"])
        self.assertEqual(PL.topics_in_lines(["x" * 10, json.dumps(5), json.dumps([{"name": 3}])]), [])
        long = "T" * 90
        cmd = self.calls(("a", "Bash", {"command": "simple-chat post --topic=%s -b x" % long}))
        self.assertEqual(PL.topics_in_lines([cmd, self.results(("a", "", False))]), ["T" * PL.TOPIC_CHARS])

    def test_topics_in_lines_refuses_what_is_not_a_post_this_chat_made(self) -> None:
        cases = {
            "a read": [self.calls(("a", "Bash", {"command": 'simple-chat read --topic "AFC-9 someone elses"'})),
                       self.results(("a", "posted id 1 to #x › AFC-9 someone elses", False))],
            "another program": [self.calls(("a", "Bash", {"command": "kafka-topics --describe --topic orders"})),
                                self.results(("a", "ok", False))],
            "a variable with no printed line": [
                self.calls(("a", "Bash", {"command": 'simple-chat post --topic "$TOPIC" --json -b x'})),
                self.results(("a", '{"id": 4}', False))],
            "user prose": [json.dumps({"type": "user", "message": {"content":
                                                                    "never post with --topic fleet unless told"}}),
                           "plain words: simple-chat post --topic=First"],
            "a reply's words": [json.dumps({"type": "assistant", "message": {"content":
                                                                             'simple-chat post --topic "Said"'}})],
            "a peer's log line": [self.calls(("a", "Bash", {"command": "tail -5 listener.log"})),
                                  self.results(("a", "posted id 7 to #Work-In-Progress › BF-3 peer topic", False))],
            "an error result": [self.calls(("a", "mcp__f__zulip_post", {"topic": "Denied"}),
                                           ("b", "Bash", {"command": "simple-chat post --topic Failed -b x"})),
                                self.results(("a", "permission denied", True), ("b", "error", True))],
            "no result": [self.calls(("a", "mcp__f__zulip_reply", {"topic": "Pending"}))],
            "no id": [json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "mcp__f__zulip_post", "input": {"topic": "No id"}}]}})],
        }
        for name, lines in cases.items():
            with self.subTest(name):
                self.assertEqual(PL.topics_in_lines(lines), [])
        # A body that quotes a printed line names no topic:  only the command's own output line counts.
        quoted = [self.calls(("a", "Bash", {"command": "simple-chat post --topic Real -b 'posted id 5 to #x › y'"})),
                  self.results(("a", "posted id 8 to #Work-In-Progress › Real", False))]
        self.assertEqual(PL.topics_in_lines(quoted), ["Real"])

    def test_a_topic_with_a_dollar_sign_counts_when_no_shell_read_it(self) -> None:
        lines = [
            self.calls(("a", "mcp__f__zulip_post", {"topic": "Price $5"}),
                       ("b", "Bash", {"command": "simple-chat post --topic 'Cost `x`' -b y"}),
                       ("c", "Bash", {"command": 'simple-chat post --topic "$T" -b y'})),
            self.results(("a", "{}", False), ("b", "posted id 3 to #Work-In-Progress › Cost `x`", False),
                         ("c", "posted id 4 to #Work-In-Progress › Price $6", False)),
        ]
        self.assertEqual(PL.topics_in_lines(lines), ["Price $5", "Cost `x`", "Price $6"])
        single = [self.calls(("a", "Bash", {"command": "simple-chat post --topic 'Price $5' -b y"})),
                  self.results(("a", "{}", False))]
        self.assertEqual(PL.topics_in_lines(single), ["Price $5"])
        # A quoted copy of the text elsewhere in the command does not make an expanding topic literal.
        other = [self.calls(("a", "Bash", {"command": "echo 'x $T y'; simple-chat post --topic $T -b 'a'; "
                                                      "echo '$T'"})),
                 self.results(("a", "{}", False))]
        self.assertEqual(PL.topics_in_lines(other), [])
        # A literal `$VAR` in the command is not the topic, and with no printed line it names nothing.
        bare = [self.calls(("a", "Bash", {"command": 'simple-chat post --topic "$T" -b y'})),
                self.results(("a", "{}", False))]
        self.assertEqual(PL.topics_in_lines(bare), [])

    def test_only_a_command_that_runs_the_program_posts(self) -> None:
        def topics(command: str) -> list[str]:
            return PL.topics_in_lines([self.calls(("a", "Bash", {"command": command})), self.results(("a", "", False))])

        for command in ("echo simple-chat post --topic Demo -b x", "grep -r 'x' simple-chat post --topic Demo",
                        "cat agent-sync post --topic Demo"):
            with self.subTest(command):
                self.assertEqual(topics(command), [])
        for command in ("sudo -u jay simple-chat post --topic Demo -b x", "env A=b simple-chat reply --topic Demo -b x",
                        "A=b ~/.local/bin/simple-chat post --topic Demo -b x",
                        "if true; then simple-chat post --topic Demo -b x; fi",
                        "/usr/bin/sudo simple-chat post --topic Demo -b x",
                        "timeout 10 simple-chat post --topic Demo -b x",
                        "nice -n 5 /usr/bin/env A=b simple-chat post --topic Demo -b x"):
            with self.subTest(command):
                self.assertEqual(topics(command), ["Demo"])

    def test_turn_note_keeps_what_another_hook_wrote_meanwhile(self) -> None:
        before = {"state": "open", "label": "AA", "issues_failed_at": 1.0, "title": "Old"}
        after = dict(before, issues=[{"id": "AFC-1"}], topics=[{"topic": "T", "at": 2.0}])
        after.pop("issues_failed_at")
        fresh = {"state": "closed", "label": "AA", "ended": {"reason": "clear"}, "issues_failed_at": 1.0,
                 "title": "New"}
        merged = PL.turn_note(before, after, fresh)
        self.assertEqual(merged["state"], "closed")
        self.assertEqual(merged["ended"], {"reason": "clear"})
        self.assertEqual(merged["title"], "New")
        self.assertEqual(merged["issues"], [{"id": "AFC-1"}])
        self.assertEqual(merged["topics"], [{"topic": "T", "at": 2.0}])
        self.assertNotIn("issues_failed_at", merged)
        self.assertIsNone(PL.turn_note(before, after, {}))

    def test_merge_topics_keeps_each_once_newest_last_and_bounded(self) -> None:
        old = [{"topic": "A", "at": 1.0}, {"topic": "B", "at": 2.0}, {"topic": "", "at": 3.0}, "junk",
               {"topic": "C", "at": True}]
        self.assertEqual(PL.merge_topics(old, ["A"], 5.0), [{"topic": "B", "at": 2.0}, {"topic": "A", "at": 5.0}])
        many = PL.merge_topics([], ["t%d" % i for i in range(PL.TOPIC_KEEP + 5)], 9.0)
        self.assertEqual(len(many), PL.TOPIC_KEEP)
        self.assertEqual(PL.merge_topics("not a list", [], 1.0), [])
        # What it is given is cleaned the same way:  one entry per topic, never longer than TOPIC_CHARS.
        merged = PL.merge_topics([{"topic": "A b", "at": 1.0}], ["  A   b ", "X" * 90, "", "Price $5"], 7.0)
        self.assertEqual(merged, [{"topic": "A b", "at": 7.0}, {"topic": "X" * PL.TOPIC_CHARS, "at": 7.0},
                                  {"topic": "Price $5", "at": 7.0}])
        # One parse serves both readers of the same lines.
        lines = ["{not json", json.dumps({"type": "user", "message": {"content": "AFC-3"}})]
        parsed = PL.parsed_lines(lines)
        self.assertEqual(PL.issue_ids_in_lines(lines, parsed), PL.issue_ids_in_lines(lines))
        self.assertEqual(PL.topics_in_lines(lines, parsed), [])

    def test_a_rename_event(self) -> None:
        spec = make_spec(events={"session.created": "start", "session.renamed": "rename", "session.deleted": "end"},
                         output="json")
        PL.hook(spec, self.server_env(), io.StringIO(json.dumps({"event": "session.created", "session_id": "s-0001"})),
                io.StringIO(), transport=Calls(self))
        label = self.label("s-0001")
        out = io.StringIO()
        PL.hook(spec, self.server_env(), io.StringIO(json.dumps(
            {"event": "session.renamed", "session_id": "s-0001", "title": "Fresh Name"})), out, transport=Calls(self))
        body = json.loads(out.getvalue())["platform_letter"]
        self.assertEqual((body["event"], body["label"], body["title"]), ("rename", label, "%sFresh Name" % lead(label)))
        self.assertEqual(self.lookup("s-0001")["title"], "Fresh Name")

    def test_a_malformed_answer_is_refused(self) -> None:
        for answer in (
            '{"outcome": "registered", "label": "ABC", "generation": 1}\n',
            '{"outcome": "registered", "label": "a1", "generation": 1}\n',
            '{"outcome": "registered", "label": "AA", "generation": 0}\n',
            '{"outcome": "registered", "label": 7, "generation": 1}\n',
            "not json at all\n",
            "",
        ):
            with self.subTest(answer=answer):
                def bad(argv, answer=answer):
                    # The answer the registry side would print, read the way the client reads it.
                    return PL._last_json(answer) or {"error": "the registry gave no answer"}

                out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"},
                                transport=bad)
                self.assertIn("No Operator letter yet", out["additionalContext"])
                self.assertEqual(self.note("s-0001")["state"], "failed")

    def test_a_seat_mismatch_takes_no_letter(self) -> None:
        def answer(argv):
            return {"outcome": "seat_mismatch", "label": "", "record_id": "r1"}

        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"},
                        transport=answer)
        self.assertIn("another seat", out["additionalContext"])
        self.assertNotIn("sessionTitle", out)  # the other seat's title is left as it is
        self.assertEqual(self.note("s-0001")["state"], "mismatch")
        self.assertIsNone(self.prompt("s-0001", "x"))

    def test_compact_only_reminds(self) -> None:
        self.start("s-0001")
        ssh = Calls(self)
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "compact"}, transport=ssh)
        self.assertEqual(ssh.calls, [])
        self.assertNotIn("sessionTitle", out)
        self.assertIn("Codex %s" % self.label("s-0001"), out["additionalContext"])

    def test_unreachable_registry_never_blocks_and_retries_later(self) -> None:
        down = Calls(self, fail=TimeoutError("the registry did not answer"))
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, transport=down)
        self.assertIn("No Operator letter yet", out["additionalContext"])
        self.assertEqual(out["sessionTitle"], "??: New Chat")
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "fix the build",
                         "session_title": "??: New Chat"}, transport=down)
        self.assertEqual(out["sessionTitle"], "??: Fix the Build")  # still no letter, and the words are the prompt's
        self.assertEqual(len(down.calls), 1)  # inside the retry window nothing is tried
        later = time.time() + PL.RETRY_SECONDS + 5
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "next",
                         "session_title": "??: Fix the Build"}, now=later)
        self.assertEqual(out["sessionTitle"], "%sFix the Build" % lead(self.label("s-0001")))
        self.assertIn("Operator session letter", out["additionalContext"])  # the letter is news to the model
        self.assertEqual(self.lookup("s-0001")["title"], "Fix the Build")

    def test_a_registry_answer_that_is_not_json_is_a_failed_registration(self) -> None:
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"},
                        transport=lambda argv: {"label": 7})
        self.assertIn("malformed label", out["additionalContext"])
        self.assertEqual(out["sessionTitle"], "??: New Chat")

    def test_nothing_that_goes_wrong_blocks_a_chat(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        PL.register_spec(self.spec)
        self.addCleanup(PL.SPECS.pop, "codex", None)

        def boom(cmd, **kwargs):
            raise RuntimeError("anything at all")

        for stdin in ("not json", "[]", ""):
            code = PL.main(["hook", "--platform", "codex"], env=self.server_env(), stdin=io.StringIO(stdin),
                           stdout=out, stderr=err, transport=boom)
            self.assertEqual(code, 0, stdin)
        self.assertEqual(out.getvalue(), "")
        # A registry call that blows up is an error answer like any other: a line of context, exit 0.
        code = PL.main(["hook", "--platform", "codex"], env=self.server_env(), stderr=err, transport=boom, stdout=out,
                       stdin=io.StringIO(json.dumps({"hook_event_name": "SessionStart", "session_id": "s-0001"})))
        self.assertEqual(code, 0)
        self.assertIn("No Operator letter yet (the registry call failed (RuntimeError))", out.getvalue())
        # An adapter's own accessor that blows up is caught by the hook itself.
        def broken_accessor(payload, env):
            raise KeyError("the adapter has a bug")

        PL.register_spec(make_spec(session_id=broken_accessor))
        out = io.StringIO()
        code = PL.main(["hook", "--platform", "codex"], env=self.server_env(), stdout=out, stderr=err,
                       stdin=io.StringIO(json.dumps({"hook_event_name": "SessionStart", "session_id": "s-0001"})))
        self.assertEqual((code, out.getvalue()), (0, ""))
        self.assertIn("KeyError", err.getvalue())
        spec = make_spec(session_id=broken_accessor)  # and the library's own entry, called directly, never raises
        stderr = io.StringIO()
        with mock.patch.object(sys, "stderr", stderr):
            code = PL.hook(spec, self.server_env(),
                           io.StringIO(json.dumps({"hook_event_name": "SessionStart", "session_id": "s-0001"})),
                           io.StringIO())
        self.assertEqual(code, 0)
        self.assertIn("KeyError", stderr.getvalue())
        for argv in (["hook"], ["hook", "--platform", "nosuch"], ["hook", "--bogus"], ["hook", "--platform"]):
            self.assertEqual(PL.main(argv, env=self.env(), stdin=io.StringIO("{}"), stdout=out, stderr=err), 0, argv)

    def test_an_adapter_can_own_its_hook_entry(self) -> None:
        """A platform whose payload has no event name or whose answer has a shape of its own defines `hook_main`; the
        library entry calls it with what `hook` takes, minus the spec.  A retired flag (`--remote`, from before the ssh
        hop was deleted) is a command line the hook does not read:  it does nothing and exits 0."""
        seen = {}

        def hook_main(env, stdin, stdout, **kwargs):
            seen.update(kwargs, stdin=stdin.read())
            stdout.write('{"own": true}\n')
            return 0

        module = types.ModuleType("simple_tools.platform_letter_owned")
        module.SPEC = make_spec(platform="owned", seat="CODEX", source="owned-hook")
        module.hook_main = hook_main
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(sys.modules, {"simple_tools.platform_letter_owned": module}):
            code = PL.main(["hook", "--platform", "owned", "--location", "server", "--remote", "mac"],
                           env=self.env(), stdin=io.StringIO("payload"), stdout=out, stderr=err)
            self.assertEqual((code, out.getvalue(), seen), (0, "", {}))
            code = PL.main(["hook", "--platform", "owned", "--location", "server"],
                           env=self.env(), stdin=io.StringIO("payload"), stdout=out, stderr=err)
        self.assertEqual((code, out.getvalue(), seen["stdin"]), (0, '{"own": true}\n', "payload"))
        self.assertEqual(seen["location_flag"], "server")

    def test_a_session_id_that_is_not_one_is_ignored(self) -> None:
        ssh = Calls(self)
        for sid in ("", "x", "../../etc/passwd", "a b c d", 5):
            self.hook({"hook_event_name": "SessionStart", "session_id": sid, "source": "startup"}, transport=ssh)
        self.assertEqual(ssh.calls, [])
        self.assertFalse(os.path.exists(os.path.join(self.state, "CODEX")))

    def test_out_of_scope_and_unknown_hosts(self) -> None:
        payload = {"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}
        ssh = Calls(self)
        # BotFleet and every other launcher: no call, no note, no output.
        for extra in (
            {"AGENT_LAUNCHER": "botfleet", "AGENT_LAUNCH_SEAT": "BF-BUILDER"},
            {"AGENT_LAUNCHER": "simple-tools-wake"},
            {"AGENT_LAUNCH_SEAT": "BF-BUILDER"},
            {"SESSION_LETTER": "0"},
        ):
            with self.subTest(extra=extra):
                self.assertIsNone(self.hook(payload, env=self.server_env(**extra), transport=ssh))
        self.assertEqual(ssh.calls, [])
        self.assertFalse(os.path.exists(os.path.join(self.state, "CODEX")))
        # A host that does not state its location:  no call, and the chat is a "??" chat until it does.
        out = self.hook(payload, env=self.env(), transport=ssh)
        self.assertIn("No Operator letter yet", out["additionalContext"])
        self.assertIn("location is not stated", out["additionalContext"])
        self.assertEqual(out["sessionTitle"], "??: New Chat")
        self.assertEqual(ssh.calls, [])
        self.assertIsNone(self.hook(dict(payload, hook_event_name="Stop"), transport=ssh))  # not an event of ours

    def test_a_launchers_own_spec_asks_for_its_own_platform_letter(self) -> None:
        # BotFleet runs Claude as its engine: its bots never trigger the Claude hook, and a spec of its own asks for
        # a "botfleet" letter under the bot's own seat and session id.
        bot = make_spec(platform="botfleet", seat=PL.from_env("AGENT_LAUNCH_SEAT"), source="botfleet-letter-hook",
                        display="BotFleet", launchers=("botfleet",), session_id=PL.from_env("BOTFLEET_SESSION_ID"))
        seen = []

        def answer(argv):
            seen.append(argv)
            return {"outcome": "registered", "label": "AA", "generation": 1, "record_id": "r1"}

        env = self.server_env(AGENT_LAUNCHER="botfleet", AGENT_LAUNCH_SEAT="bf-builder", BOTFLEET_SESSION_ID="bf-0001")
        out = self.hook({"hook_event_name": "SessionStart", "source": "startup"}, spec=bot, env=env, transport=answer)
        self.assertEqual(out["sessionTitle"], "AA.1.S: New Chat")
        self.assertEqual(seen[0][seen[0].index("--platform") + 1], "botfleet")
        self.assertEqual(seen[0][seen[0].index("--seat") + 1], "BF-BUILDER")
        self.assertTrue(os.path.exists(os.path.join(self.state, "BF-BUILDER", "letters", "bf-0001.json")))
        # Another launcher, or no seat at all, takes nothing.
        seen.clear()
        for extra in ({"AGENT_LAUNCHER": "grok-bot"}, {"AGENT_LAUNCH_SEAT": "not a seat!"}, {"AGENT_LAUNCH_SEAT": ""}):
            self.hook({"hook_event_name": "SessionStart", "source": "startup"}, spec=bot,
                      env=dict(env, **extra), transport=answer)
        self.assertEqual(seen, [])

    def test_a_chat_under_another_platforms_seat_carries_on_with_no_letter(self) -> None:
        # AFC-772:  the registry refuses a codex chat under OPENCODE.  The chat reads why, takes no letter, and the
        # hook still exits 0 (the helper checks it);  a later prompt asks again.
        spec = make_spec(seat="OPENCODE")
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, spec=spec,
                        env=self.env(), platform="darwin")
        self.assertIn("No Operator letter yet", out["additionalContext"])
        self.assertIn("platform codex registers under seat CODEX, not OPENCODE", out["additionalContext"])
        # A chat that takes no letter is titled with the "??" mark (owner, Nov 11, 2026), never with a letter.
        self.assertEqual(out["sessionTitle"], "??: New Chat")
        self.assertIsNone(self.lookup("s-0001", "mac"))
        with open(os.path.join(self.state, "OPENCODE", "letters", "s-0001.json")) as fh:
            self.assertEqual(json.load(fh)["state"], "failed")

    def test_a_launchers_bot_is_lettered_by_the_real_registry_under_its_own_seat(self) -> None:
        # The registry checks a launcher's platform against a pattern (BF-*), so every bot keeps its own seat.
        bot = make_spec(platform="botfleet", seat=PL.from_env("AGENT_LAUNCH_SEAT"), source="botfleet-letter-hook",
                        display="BotFleet", launchers=("botfleet",), session_id=PL.from_env("BOTFLEET_SESSION_ID"))
        for index, seat in enumerate(("bf-builder", "BF-ORACLE")):
            env = self.env(AGENT_LAUNCHER="botfleet", AGENT_LAUNCH_SEAT=seat, BOTFLEET_SESSION_ID="bf-000%d" % index)
            out = self.hook({"hook_event_name": "SessionStart", "source": "startup"}, spec=bot, env=env,
                            platform="darwin")
            self.assertEqual(out["sessionTitle"], "%sNew Chat" % lead(("AA", "BB")[index], location="mac"))
            self.assertEqual(self.lookup("bf-000%d" % index, "mac", "botfleet")["seat"], seat.upper())

    def test_a_platform_that_runs_only_on_the_mac_takes_no_server_letter(self) -> None:
        spec = make_spec(platform="grok", seat="GROK", locations=("mac",))
        ssh = Calls(self)
        self.assertIsNone(self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001"}, spec=spec, transport=ssh))
        self.assertEqual(ssh.calls, [])
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001"}, spec=spec, env=self.env(),
                        platform="darwin", transport=ssh)
        self.assertTrue(out["sessionTitle"].endswith(": New Chat"))
        for bad in ((), ("cloud",), ("mac", "moon")):
            with self.assertRaises(ValueError):
                make_spec(locations=bad)

    def test_headless_and_subagent_runs_take_no_letter(self) -> None:
        spec = make_spec(kind=lambda p, e: str(p.get("kind") or "chat"), parent_id=PL.from_payload("parent_id"))
        ssh = Calls(self)
        for kind in ("headless", "subagent"):
            self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "kind": kind}, spec=spec, transport=ssh)
        self.assertEqual(ssh.calls, [])

    def test_a_sub_thread_asks_for_the_pair_after_its_parent(self) -> None:
        spec = make_spec(kind=lambda p, e: str(p.get("kind") or "chat"), parent_id=PL.from_payload("parent_id"))
        seen = []

        def answer(argv):
            seen.append(argv)
            return {"outcome": "registered", "label": "CD", "generation": 1, "record_id": "r1"}

        out = self.hook({"hook_event_name": "SessionStart", "session_id": "c-0001", "kind": "subagent",
                         "parent_id": "p-0001"}, spec=spec, transport=answer)
        self.assertEqual(out["sessionTitle"], "CD.1.S: New Chat")
        self.assertIn("--parent-session-id=p-0001", seen[0])
        self.assertIn("--platform", seen[0])
        self.assertEqual(seen[0][seen[0].index("--platform") + 1], "codex")
        self.assertEqual(self.note("c-0001")["parent"], "p-0001")
        # A later retry of a failed registration still names the parent.
        seen.clear()
        answers = iter([
            {"error": "down"},
            {"outcome": "registered", "label": "CD", "generation": 1},
            {"ok": True, "label": "CD", "generation": 1},
        ])
        self.hook({"hook_event_name": "SessionStart", "session_id": "c-0002", "kind": "subagent",
                   "parent_id": "p-0001"}, spec=spec, transport=lambda argv: seen.append(argv) or next(answers))
        later = time.time() + PL.RETRY_SECONDS + 5
        self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "c-0002", "prompt": "go"}, spec=spec,
                  transport=lambda argv: seen.append(argv) or next(answers), now=later)
        self.assertEqual([a[0] for a in seen], ["register", "register", "title"])
        self.assertTrue(all("--parent-session-id=p-0001" in a for a in seen if a[0] == "register"))

    def test_the_registry_arguments(self) -> None:
        chat = PL.Chat(self.spec, self.env(), "server", "s-0001", now=0.0)
        self.assertEqual(
            chat.argv("register", "--dash Title", "p-0001"),
            ["register", "--platform", "codex", "--location", "server", "--session-id", "s-0001",
             "--seat", "CODEX", "--source", "codex-letter-hook", "--title=--dash Title",
             "--parent-session-id=p-0001"],
        )
        self.assertNotIn("--parent-session-id=p-0001", chat.argv("touch", "", "p-0001"))
        self.assertFalse(any(a.startswith("--title") for a in chat.argv("touch")))
        self.assertEqual(self.registry(*chat.argv("register", "--dash Title"))[0], 0)  # a dash title still parses
        self.assertEqual(self.lookup("s-0001")["title"], "--dash Title")

    def test_a_title_writer_names_the_chat_natively(self) -> None:
        seen = []

        def writer(request: PL.TitleRequest) -> bool:
            seen.append((request.reason, request.title, request.words, request.current, request.session_id))
            return True

        spec = make_spec(title_writer=writer, title_in_output=False)
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, spec=spec)
        label = self.label("s-0001")
        self.assertNotIn("sessionTitle", out)  # the writer did it, so the output has no title
        self.assertEqual(seen, [("start", "%sNew Chat" % lead(label), "New Chat", "", "s-0001")])
        self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "fix the build",
                   "session_title": "%sNew Chat" % lead(label)}, spec=spec)
        self.assertEqual(seen[-1][:3], ("prompt", "%sFix the Build" % lead(label), "Fix the Build"))
        self.assertFalse(self.note("s-0001")["pending"])

    def test_a_failing_title_writer_is_retried_and_never_blocks(self) -> None:
        results = iter([False, RuntimeError("no thread yet"), True])
        reasons = []

        def writer(request: PL.TitleRequest) -> bool:
            reasons.append(request.reason)
            result = next(results)
            if isinstance(result, Exception):
                raise result
            return result

        spec = make_spec(title_writer=writer, title_in_output=False)
        t0 = time.time()
        step = PL.RETRY_SECONDS + 5

        def prompt(now: float) -> None:
            self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "/review"},
                      spec=spec, now=now)

        self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, spec=spec, now=t0)
        label = self.label("s-0001")
        self.assertTrue(self.note("s-0001")["pending"])
        prompt(t0 + step)
        self.assertTrue(self.note("s-0001")["pending"])  # the writer raised: still pending, still exit 0
        prompt(t0 + 2 * step)
        self.assertFalse(self.note("s-0001")["pending"])
        self.assertEqual(self.note("s-0001")["shown"], "%sNew Chat" % lead(label))
        self.assertEqual(reasons, ["start", "retry", "retry"])

    def test_a_failing_title_writer_is_not_asked_again_on_every_prompt(self) -> None:
        calls = []

        def writer(request: PL.TitleRequest) -> bool:
            calls.append(request.reason)
            return False

        spec = make_spec(title_writer=writer, title_in_output=False)
        t0 = time.time()
        self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, spec=spec, now=t0)
        for i in range(1, 6):  # five prompts inside the ten minutes: the writer is left alone
            self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "/review"},
                      spec=spec, now=t0 + i * 60)
        self.assertEqual(calls, ["start"])
        self.assertTrue(self.note("s-0001")["pending"])
        for i in range(3):  # past the ten minutes it is tried once, and that failure starts a new wait
            self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "/review"},
                      spec=spec, now=t0 + PL.RETRY_SECONDS + 5 + i)
        self.assertEqual(calls, ["start", "retry"])
        # A new title is not held back by the wait: it is a different request.
        self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "fix the build"},
                  spec=spec, now=t0 + PL.RETRY_SECONDS + 9)
        self.assertEqual(calls, ["start", "retry", "prompt"])

    def test_a_writer_that_fails_falls_back_to_the_output(self) -> None:
        spec = make_spec(title_writer=lambda request: False, title_in_output=True)
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, spec=spec)
        self.assertTrue(out["sessionTitle"].endswith(": New Chat"))
        self.assertFalse(self.note("s-0001")["pending"])

    def test_the_title_is_applied_only_after_the_sources_the_platform_honors(self) -> None:
        out = self.start("s-0001", source="clear")
        self.assertNotIn("sessionTitle", out)
        spec = make_spec(title_sources=("startup", "resume", "fork", "clear"))
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0002", "source": "clear"}, spec=spec)
        self.assertIn("sessionTitle", out)

    def test_output_styles(self) -> None:
        payload = {"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}
        out = io.StringIO()
        PL.hook(make_spec(output="text"), self.server_env(), io.StringIO(json.dumps(payload)), out, transport=Calls(self))
        text = out.getvalue()
        self.assertTrue(text.startswith("Operator session letter: Codex "))
        self.assertNotIn("{", text)
        out = io.StringIO()
        PL.hook(make_spec(output="json"), self.server_env(),
                io.StringIO(json.dumps(dict(payload, session_id="s-0002"))), out, transport=Calls(self))
        body = json.loads(out.getvalue())["platform_letter"]
        self.assertEqual((body["event"], body["platform"]), ("start", "codex"))
        self.assertRegex(body["label"], PAIR)
        self.assertTrue(body["title"].endswith(": New Chat"))
        out = io.StringIO()
        PL.hook(make_spec(title_in_output=False), self.server_env(),
                io.StringIO(json.dumps(dict(payload, session_id="s-0003"))), out, transport=Calls(self))
        self.assertNotIn("sessionTitle", out.getvalue())

    def test_a_secret_after_its_keyword_reaches_neither_the_title_nor_the_operator(self) -> None:
        value = "abcdefghijklmnop1234567"
        ssh = Calls(self)
        self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, transport=ssh)
        label = self.label("s-0001")
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001",
                         "prompt": "api" + "_key: " + value + " fix login", "session_title": "%sNew Chat" % lead(label)},
                        transport=ssh)
        self.assertEqual(out["sessionTitle"], "%sApi Key Fix Login" % lead(label))
        self.assertEqual(self.lookup("s-0001")["title"], "Api Key Fix Login")
        with open(os.path.join(self.state, "CODEX", "letters", "s-0001.json")) as fh:
            self.assertNotIn(value, fh.read())
        self.assertNotIn(value, json.dumps(ssh.calls))

    def test_prompt_safety_survives_the_hook_registry_note_and_transport(self) -> None:
        for index, (name, prompt, marker, expected) in enumerate(prompt_safety_cases()):
            with self.subTest(case=name):
                sid = "safe-prompt-%d" % index
                transport = Calls(self)
                self.hook({"hook_event_name": "SessionStart", "session_id": sid, "source": "startup"},
                          transport=transport)
                label = self.label(sid)
                out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": sid,
                                 "prompt": prompt, "session_title": label + ": New Chat"}, transport=transport)
                row = self.lookup(sid)
                note = self.note(sid)
                for surface in (out, row, note, transport.calls):
                    self.assertFalse(marker.casefold() in json.dumps(surface).casefold())
                self.assertTrue(row["title"] == expected, "registry title differs from safe extraction")
                self.assertTrue(bool(self.fake.requests), "fixture did not reach the real registry service")

    def test_a_fork_does_not_keep_the_letter_of_the_chat_it_was_made_from(self) -> None:
        self.start("s-0001")
        source = self.label("s-0001")
        ssh = Calls(self)
        payload = {"hook_event_name": "SessionStart", "session_id": "s-0002", "source": "fork",
                   "session_title": "%sFix Login" % lead(source)}
        out = self.hook(payload, transport=ssh)
        label = self.label("s-0002")
        self.assertNotEqual(label, source)
        self.assertEqual(out["sessionTitle"], "%sFix Login" % lead(label))  # one letter, the fork's own
        self.assertEqual(self.note("s-0002")["title"], "Fix Login")
        self.assertEqual(self.lookup("s-0002")["title"], "Fix Login")  # the Operator has the words, not the prefix
        self.assertEqual(ssh.ops(), ["register"])
        # A fork of the fork: still one prefix, each time.
        again = self.hook(dict(payload, session_id="s-0003", session_title=out["sessionTitle"]))
        self.assertEqual(again["sessionTitle"], "%sFix Login" % lead(self.label("s-0003")))
        # A platform that has not applied the hook's title shows the inherited one on the next prompt: no rename.
        self.assertIsNone(self.prompt("s-0002", "go on", session_title="%sFix Login" % lead(source)))
        self.assertEqual(self.lookup("s-0002")["title"], "Fix Login")

    def test_a_fork_of_an_untitled_chat_is_titled_from_its_own_first_prompt(self) -> None:
        self.start("s-0001")
        source = self.label("s-0001")
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0002", "source": "fork",
                         "session_title": "%sNew Chat" % lead(source)})
        label = self.label("s-0002")
        self.assertEqual(out["sessionTitle"], "%sNew Chat" % lead(label))
        out = self.prompt("s-0002", "write the tests", session_title="%sNew Chat" % lead(source))
        self.assertEqual(out["sessionTitle"], "%sWrite the Tests" % lead(label))

    def test_a_cleared_chat_still_showing_the_old_name_is_not_renamed_by_a_bare_command(self) -> None:
        self.start("s-0001", source="clear", session_title="ZZ: Previous Chat")
        ssh = Calls(self)
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "/review",
                         "session_title": "ZZ: Previous Chat"}, transport=ssh)
        self.assertIsNone(out)
        self.assertEqual(ssh.calls, [])
        self.assertFalse(self.note("s-0001")["titled"])

    def test_a_title_the_operator_did_not_get_is_sent_again(self) -> None:
        ssh = FlakyCalls(self, ops=("title",))
        t0 = time.time()
        self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, transport=ssh, now=t0)
        label = self.label("s-0001")
        title = "%sFix the Login Page" % lead(label)

        def prompt(text: str, shown: str, now: float) -> dict | None:
            return self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": text,
                              "session_title": shown}, transport=ssh, now=now)

        out = prompt("fix the login page", "%sNew Chat" % lead(label), t0 + 1)
        self.assertEqual(out["sessionTitle"], title)  # the chat is titled at once
        self.assertEqual(self.lookup("s-0001")["title"], "")  # but the Mac did not answer
        self.assertEqual(self.note("s-0001")["unsent"], "Fix the Login Page")
        for i in range(5):  # the next prompts, inside the ten minutes: no hop at all
            prompt("more %d" % i, title, t0 + 10 + i)
        self.assertEqual(ssh.ops(), ["register", "title"])
        prompt("later", title, t0 + PL.RETRY_SECONDS + 5)  # then the words go again
        self.assertEqual(ssh.ops(), ["register", "title", "title"])
        self.assertEqual(self.lookup("s-0001")["title"], "Fix the Login Page")
        self.assertNotIn("unsent", self.note("s-0001"))
        prompt("and later", title, t0 + PL.RETRY_SECONDS + 6)
        self.assertEqual(len(ssh.calls), 3)

    def test_a_touch_the_operator_did_not_get_is_tried_again_after_the_wait(self) -> None:
        ssh = FlakyCalls(self, ops=("touch",))
        t0 = time.time()
        self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, transport=ssh, now=t0)
        title = "%sFix the Build" % lead(self.label("s-0001"))
        self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "fix the build",
                   "session_title": title}, transport=ssh, now=t0)

        def prompt(now: float) -> None:
            self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "x",
                       "session_title": title}, transport=ssh, now=now)

        late = t0 + PL.TOUCH_SECONDS + 5
        prompt(late)
        self.assertEqual(self.note("s-0001")["touched_at"], t0)  # not marked: the Mac did not answer
        prompt(late + 30)
        self.assertEqual(ssh.ops(), ["register", "title", "touch"])  # and not tried on every prompt
        prompt(late + PL.RETRY_SECONDS + 1)
        self.assertEqual(ssh.ops(), ["register", "title", "touch", "touch"])
        self.assertEqual(self.note("s-0001")["touched_at"], late + PL.RETRY_SECONDS + 1)

    def test_a_registry_restored_from_an_older_copy_registers_the_chat_again(self) -> None:
        self.start("s-0001")
        old = self.label("s-0001")
        self.prompt("s-0001", "fix the build", session_title="%sNew Chat" % lead(old))
        for suffix in ("", "-wal", "-shm", "-journal"):  # the Mac's registry file is replaced by an older copy
            if os.path.exists(self.db + suffix):
                os.remove(self.db + suffix)
        OR.SessionRegistry(self.db).close_db()
        self.start("s-0002")  # a new chat takes the letter in the restored registry
        self.assertEqual(self.label("s-0002"), old)
        later = time.time() + PL.TOUCH_SECONDS + 5
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "more",
                         "session_title": "%sFix the Build" % lead(old)}, now=later)
        new = self.label("s-0001")
        self.assertNotEqual(new, old)  # two live chats never share a letter
        self.assertEqual(out["sessionTitle"], "%sFix the Build" % lead(new))
        self.assertIn('"@**Codex** %s"' % new, out["additionalContext"])  # and the model is told the new one
        self.assertEqual((self.lookup("s-0001")["label"], self.lookup("s-0001")["title"]), (new, "Fix the Build"))
        self.assertEqual(self.lookup("s-0002")["label"], old)

    def test_a_title_the_registry_has_no_chat_for_registers_the_chat_again(self) -> None:
        self.start("s-0001")
        old = self.label("s-0001")
        for suffix in ("", "-wal", "-shm", "-journal"):
            if os.path.exists(self.db + suffix):
                os.remove(self.db + suffix)
        OR.SessionRegistry(self.db).close_db()
        out = self.prompt("s-0001", "fix the build", session_title="%sNew Chat" % lead(old))  # the title op finds nothing
        label = self.label("s-0001")
        self.assertEqual(out["sessionTitle"], "%sFix the Build" % lead(label))
        self.assertEqual(self.lookup("s-0001")["title"], "Fix the Build")
        self.assertNotIn("unsent", self.note("s-0001"))

    def test_a_close_for_a_chat_the_registry_forgot_closes_the_note(self) -> None:
        self.start("s-0001")
        for suffix in ("", "-wal", "-shm", "-journal"):
            if os.path.exists(self.db + suffix):
                os.remove(self.db + suffix)
        OR.SessionRegistry(self.db).close_db()
        self.end("s-0001", "archived")
        self.assertEqual(self.note("s-0001")["state"], "closed")

    def test_a_title_that_cannot_cross_ssh_never_stops_the_hook(self) -> None:
        inner = Calls(self)

        def strict(cmd, **kwargs):  # what subprocess does with an argument it cannot encode
            for arg in cmd:
                arg.encode("utf-8")  # UnicodeEncodeError on a lone surrogate
                if "\x00" in arg:
                    raise ValueError("embedded null byte")
            return inner(cmd, **kwargs)

        for n, bad in enumerate(("Fix \ud83d Login", "Fix \x00 Login")):
            sid = "s-%04d" % (n + 1)
            out = self.hook({"hook_event_name": "SessionStart", "session_id": sid, "source": "resume",
                             "session_title": bad}, runner=strict)
            label = self.label(sid)
            self.assertEqual(out["sessionTitle"], "%sFix Login" % lead(label))
            self.assertEqual(self.lookup(sid)["title"], "Fix Login")
            for i in range(3):  # the prompts after it work, and the registry is touched in time
                self.hook({"hook_event_name": "UserPromptSubmit", "session_id": sid, "prompt": "more %d" % i,
                           "session_title": bad}, runner=strict, now=time.time() + PL.TOUCH_SECONDS * (i + 1))
            self.assertGreaterEqual(inner.ops().count("touch"), n + 1)

    def test_a_state_folder_that_cannot_be_written_still_gives_the_chat_its_letter(self) -> None:
        os.makedirs(os.path.join(self.state, "CODEX"))
        with open(os.path.join(self.state, "CODEX", "letters"), "w") as fh:
            fh.write("a file where the folder should be")
        ssh = Calls(self)
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, transport=ssh)
        label = self.lookup("s-0001")["label"]  # the registration was made...
        self.assertEqual(out["sessionTitle"], "%sNew Chat" % lead(label))  # ...and the chat was told and titled
        self.assertIn('"@**Codex** %s"' % label, out["additionalContext"])
        # With no note to go on, the next prompt registers again, which only resumes the chat.
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "fix the build",
                         "session_title": "%sNew Chat" % lead(label)}, transport=ssh)
        self.assertEqual(out["sessionTitle"], "%sFix the Build" % lead(label))
        self.assertEqual(self.lookup("s-0001")["label"], label)
        self.assertFalse(PL.Chat(self.spec, self.server_env(), "server", "s-0001", transport=ssh, now=0.0).write({}))

    def test_the_note_is_never_written_through_a_planted_symlink(self) -> None:
        victim = os.path.join(self.tmp.name, "victim")
        with open(victim, "w") as fh:
            fh.write("keep me")
        chat = PL.Chat(self.spec, self.server_env(), "server", "s-0001", now=0.0)
        os.makedirs(os.path.dirname(chat.path), mode=0o700, exist_ok=True)
        # the name the writer used to take for its temporary file, which anyone who can write the folder could guess
        os.symlink(victim, "%s.%d.tmp" % (chat.path, os.getpid()))
        self.assertTrue(chat.write({"state": "open"}))
        with open(victim) as fh:
            self.assertEqual(fh.read(), "keep me")
        self.assertEqual(chat.read().get("state"), "open")

    def test_a_letter_that_arrives_on_a_later_prompt_is_announced(self) -> None:
        down = Calls(self, fail=subprocess.TimeoutExpired("ssh", 12))
        t0 = time.time()
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"},
                        transport=down, now=t0)
        self.assertIn("at most every ten minutes", out["additionalContext"])
        self.assertNotIn("next prompt", out["additionalContext"])
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "fix the build"},
                        now=t0 + PL.RETRY_SECONDS + 5)
        label = self.label("s-0001")
        self.assertEqual(out["sessionTitle"], "%sFix the Build" % lead(label))
        self.assertIn('"@**Codex** %s"' % label, out["additionalContext"])  # the model learns its letter
        self.assertIn('starts with "%s"' % lead(label), out["additionalContext"])
        # A platform that names its chats through a writer has no title in the output: the letter is still said.
        spec = make_spec(title_writer=lambda request: True, title_in_output=False)
        self.hook({"hook_event_name": "SessionStart", "session_id": "s-0002", "source": "startup"}, spec=spec,
                  transport=down, now=t0)
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0002", "prompt": "go"}, spec=spec,
                        now=t0 + PL.RETRY_SECONDS + 5)
        self.assertNotIn("sessionTitle", out)
        self.assertIn('"@**Codex** %s"' % self.label("s-0002"), out["additionalContext"])
        # A later prompt says nothing more.
        self.assertIsNone(self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0002", "prompt": "x"},
                                    spec=spec, now=t0 + PL.RETRY_SECONDS + 9))

    def test_a_quiet_event_runs_and_prints_nothing(self) -> None:
        spec = make_spec(events={"SubagentStop": "prompt", "UserPromptSubmit": "prompt"},
                         quiet_events=("SubagentStop",))
        out = self.hook({"hook_event_name": "SubagentStop", "session_id": "s-0001", "prompt": "go"}, spec=spec)
        self.assertIsNone(out)
        self.assertRegex(self.lookup("s-0001")["label"], PAIR)  # the chat was registered all the same
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0002", "prompt": "go"}, spec=spec)
        self.assertIn("additionalContext", out)  # and an event that is not quiet still speaks

    def parent_spec(self, **over) -> PL.PlatformSpec:
        """A platform whose payload names the chat's parent in `parent`, and that can look a parent up by its id."""
        families = {"c-0001": "p-0001", "c-0002": "c-0001", "loop-a": "loop-b", "loop-b": "loop-a", "q-child": "q-0001"}
        return make_spec(
            parent_id=lambda payload, env: payload.get("parent") or families.get(payload.get("session_id"), ""),
            kind=lambda payload, env: "subagent" if payload.get("parent") else "chat",
            chat_payload=lambda sid: {"hook_event_name": "SessionStart", "source": "resume", "session_id": sid},
            title_in_output=True,
            **over,
        )

    def child_start(self, sid: str, parent: str, spec: PL.PlatformSpec, **kw) -> dict | None:
        return self.hook({"hook_event_name": "SessionStart", "session_id": sid, "source": "startup", "parent": parent},
                         spec=spec, **kw)

    def test_a_parent_that_is_not_registered_is_registered_before_its_sub_thread(self) -> None:
        spec = self.parent_spec()
        ssh = Calls(self)
        self.child_start("c-0001", "p-0001", spec, transport=ssh)
        self.assertEqual(ssh.ops(), ["register", "register"])  # the parent's, then the child's
        parent, child = self.label("p-0001"), self.label("c-0001")
        self.assertRegex(parent, PAIR)
        self.assertLess(parent, child)  # the parent has the earlier pair, whatever the registry's rule
        if PL._accepts(OR.register_session, "parent_session_id"):
            self.assertEqual(parent[0], child[0])  # and the child sits in its row
        note = self.note("p-0001")
        self.assertEqual((note["state"], note["titled"], note["announce"]), ("open", False, True))
        self.assertEqual(self.lookup("p-0001")["state"], "active")

    def test_the_parents_own_prompt_titles_it_and_tells_the_model_its_letter(self) -> None:
        spec = self.parent_spec()
        self.child_start("c-0001", "p-0001", spec)
        label = self.label("p-0001")
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "p-0001", "prompt": "fix the build"},
                        spec=spec)
        self.assertEqual(out["sessionTitle"], "%sFix the Build" % lead(label))
        self.assertIn('"@**Codex** %s"' % label, out["additionalContext"])
        self.assertNotIn("announce", self.note("p-0001"))
        self.assertIsNone(self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "p-0001", "prompt": "more",
                                     "session_title": "%sFix the Build" % lead(label)}, spec=spec))

    def test_a_parent_that_is_registered_costs_no_hop_and_a_failed_one_is_tried_again(self) -> None:
        spec = self.parent_spec()
        self.hook({"hook_event_name": "SessionStart", "session_id": "p-0001", "source": "startup"}, spec=spec)
        ssh = Calls(self)
        self.child_start("c-0001", "p-0001", spec, transport=ssh)
        self.assertEqual(ssh.ops(), ["register"])  # only the child
        # A parent whose own registration was refused a moment ago (not a silent host: the registry answered) is not
        # waited for: the sub-thread would otherwise take a main pair ahead of it.
        t0 = time.time()

        def refuses(argv):
            return {"error": "no Operator registry on this host"}

        self.hook({"hook_event_name": "SessionStart", "session_id": "q-0001", "source": "startup"}, spec=spec,
                  runner=refuses, now=t0)
        self.assertEqual(self.note("q-0001")["state"], "failed")
        self.child_start("q-child", "q-0001", spec, now=t0 + 5)
        self.assertEqual(self.note("q-0001")["state"], "open")
        self.assertLess(self.label("q-0001"), self.label("q-child"))

    def test_grandparents_are_registered_first_and_a_loop_ends(self) -> None:
        spec = self.parent_spec()
        ssh = Calls(self)
        self.child_start("c-0002", "c-0001", spec, transport=ssh)  # c-0001 is itself a child of p-0001
        self.assertEqual(ssh.ops(), ["register", "register", "register"])
        labels = [self.label(sid) for sid in ("p-0001", "c-0001", "c-0002")]
        self.assertEqual(labels, sorted(labels))
        self.assertEqual(len(set(labels)), 3)
        ssh = Calls(self)
        self.child_start("loop-c", "loop-a", spec, transport=ssh)  # loop-a and loop-b each name the other
        self.assertLessEqual(len(ssh.calls), PL.PARENT_DEPTH + 1)
        self.assertRegex(self.label("loop-c"), PAIR)

    def test_a_spec_that_cannot_look_a_parent_up_leaves_it_alone(self) -> None:
        spec = self.parent_spec()
        spec = make_spec(parent_id=spec.parent_id, kind=spec.kind, title_in_output=True)
        ssh = Calls(self)
        self.child_start("c-0001", "p-0001", spec, transport=ssh)
        self.assertEqual(ssh.ops(), ["register"])
        self.assertIsNone(self.lookup("p-0001"))

    def test_a_parent_that_is_no_chat_or_has_another_seat_is_left_alone(self) -> None:
        spec = self.parent_spec()
        headless = make_spec(
            parent_id=spec.parent_id, chat_payload=spec.chat_payload, title_in_output=True,
            kind=lambda payload, env: "subagent" if payload.get("parent") else "headless",
        )
        self.child_start("c-0001", "p-0001", headless)
        self.assertIsNone(self.lookup("p-0001"))
        self.assertRegex(self.label("c-0001"), PAIR)
        PL.Chat(spec, self.server_env(), "server", "m-0001", transport=Calls(self), now=0.0).write(
            {"state": "mismatch", "label": ""}
        )
        self.child_start("c-0003", "m-0001", spec)
        self.assertIsNone(self.lookup("m-0001"))  # a chat held by another seat is not registered by this one

    def test_show_reads_the_note_without_a_network(self) -> None:
        self.start("s-0001")
        out = io.StringIO()
        self.assertEqual(PL.show(self.spec, ["--session-id", "s-0001"], self.env(), out), 0)
        self.assertEqual(json.loads(out.getvalue())["label"], self.label("s-0001"))
        out = io.StringIO()
        self.assertEqual(PL.show(self.spec, ["--session-id", "s-9999"], self.env(), out), 1)
        out = io.StringIO()
        self.assertEqual(PL.show(self.spec, [], self.env(CODEX_THREAD_ID="s-0001"), out), 2)  # no accessor for env
        spec = make_spec(session_id=PL.from_env("CODEX_THREAD_ID"))
        out = io.StringIO()
        self.assertEqual(PL.show(spec, [], self.env(CODEX_THREAD_ID="s-0001"), out), 0)

    def test_end_to_end_through_the_entry_point(self) -> None:
        """The hook through `main`, as a platform's hook command runs it, with the assigner served in process."""
        spec = make_spec(platform="faux", source="faux-hook")
        out = io.StringIO()
        with mock.patch.dict(PL.SPECS, {"faux": spec}):
            code = PL.main(
                ["hook", "--platform", "faux", "--location", "server"],
                env=self.env(),
                stdin=io.StringIO(json.dumps({"hook_event_name": "SessionStart", "session_id": "s-0001",
                                              "source": "startup"})),
                stdout=out,
            )
        self.assertEqual(code, 0)
        label = self.label("s-0001")
        self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["sessionTitle"], "%sNew Chat" % lead(label))
        self.assertEqual(self.lookup("s-0001", platform="faux")["label"], label)

    # ---- No letter:  "??: <Title>", asking again, and `simple-chat letter request` (owner, Nov 11, 2026) ----

    def no_letters(self):
        """One pair, so every pair is live as soon as one chat holds it."""
        return mock.patch.dict(OR.LETTER_SPACES, {"double": ("AA",)})

    def test_every_way_of_getting_no_letter_titles_the_chat_with_the_mark(self) -> None:
        start = {"hook_event_name": "SessionStart", "source": "startup"}
        with self.subTest("every pair is live: the next generation is issued"), self.no_letters():
            self.start("s-0001")
            out = self.hook(dict(start, session_id="s-0002"))
            # Every pair is live:  this chat takes the next generation of the one pair, and the
            # chat that holds the first generation keeps it.
            self.assertEqual(out["sessionTitle"], "AA.2.S: New Chat")
            self.assertEqual((self.note("s-0001")["generation"], self.note("s-0002")["generation"]),
                             (1, 2))
        with self.subTest("not configured"):
            bare_env = {k: v for k, v in self.server_env().items() if k != registry_api.URL_ENV}

            def unconfigured(argv):
                out = io.StringIO()
                PL.registry_main(list(argv), env=bare_env, stdout=out)
                return PL._last_json(out.getvalue())

            out = self.hook(dict(start, session_id="s-0003"), transport=unconfigured)
            self.assertEqual(out["sessionTitle"], "??: New Chat")
            self.assertIn("no registry API URL is configured", out["additionalContext"])
        with self.subTest("the assigner does not answer"):
            down = Calls(self, fail=TimeoutError("down"))
            out = self.hook(dict(start, session_id="s-0004", session_title="Fix Login"), transport=down)
            self.assertEqual(out["sessionTitle"], "??: Fix Login")
        with self.subTest("an error answer"):
            out = self.hook(dict(start, session_id="s-0005"), transport=lambda argv: {"error": "boom"})
            self.assertEqual(out["sessionTitle"], "??: New Chat")
            self.assertIn("(boom)", out["additionalContext"])
        for sid in ("s-0003", "s-0004", "s-0005"):
            note = self.note(sid)
            self.assertEqual((note["state"], note["label"]), ("failed", ""))

    def test_the_mark_is_never_doubled(self) -> None:
        down = Calls(self, fail=TimeoutError("down"))
        for n, current in enumerate(("??: Fix Login", "??: ??: Fix Login", "AB.1.S: Fix Login", "Fix Login")):
            with self.subTest(current=current):
                sid = "s-%04d" % (n + 1)
                out = self.hook({"hook_event_name": "SessionStart", "session_id": sid, "source": "resume",
                                 "session_title": current}, transport=down)
                # A chat already showing the mark is left as it is:  no title in the output.
                self.assertEqual(out.get("sessionTitle", current), "??: Fix Login")
                self.assertEqual(self.note(sid)["want"], "??: Fix Login")
        self.assertEqual(PL.bare("??: ??: Fix Login"), "Fix Login")
        self.assertEqual(PL.bare("??: Fix Login", ("CD",)), "Fix Login")
        self.assertEqual(PL.bare("??:"), "")
        self.assertEqual(PL.compose(PL.UNLETTERED, ""), "??: New Chat")

    def test_a_chat_already_on_the_mark_is_not_retitled_on_every_prompt(self) -> None:
        down = Calls(self, fail=TimeoutError("down"))
        self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, transport=down)
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "fix login",
                         "session_title": "??: New Chat"}, transport=down)
        self.assertEqual(out["sessionTitle"], "??: Fix Login")
        self.assertIsNone(self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "more",
                                     "session_title": "??: Fix Login"}, transport=down))
        self.assertEqual(len(down.calls), 1)  # the stamp holds every prompt inside the wait

    def test_a_no_letter_chat_whose_platform_keeps_its_own_title_is_retitled_once_per_name(self) -> None:
        # A platform that will not take the hook's title goes on showing its own:  the mark is sent once for each
        # name it shows, never on every prompt.
        down = Calls(self, fail=TimeoutError("down"))
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup",
                         "session_title": "Review PR"}, transport=down)
        self.assertEqual(out["sessionTitle"], "??: Review PR")
        prompt = {"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "go on"}
        for _ in range(3):
            self.assertIsNone(self.hook(dict(prompt, session_title="Review PR"), transport=down))
        out = self.hook(dict(prompt, session_title="Another Name"), transport=down)
        self.assertEqual(out["sessionTitle"], "??: Another Name")
        self.assertIsNone(self.hook(dict(prompt, session_title="Another Name"), transport=down))
        self.assertEqual(len(down.calls), 1)

    # ---- A title the platform will not take from the hook:  the adapter's `title_advice` ----

    def test_title_advice_goes_to_the_model_with_the_start_and_is_not_repeated_on_every_prompt(self) -> None:
        asked: list[PL.TitleRequest] = []
        line = ["Set this chat's title yourself."]

        def advise(request: PL.TitleRequest) -> str:
            asked.append(request)
            return line[0]

        spec = make_spec(title_advice=advise)
        t0 = time.time()
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"},
                        spec=spec, now=t0)
        label = self.label("s-0001")
        # The reminder is still there, and the advice follows it after a sentence gap.
        self.assertIn('"@**Codex** %s"' % label, out["additionalContext"])
        self.assertTrue(out["additionalContext"].endswith("renamed.  " + line[0]), out["additionalContext"])
        request = asked[0]
        self.assertEqual((request.label, request.title, request.reason, request.session_id),
                         (label, "%sNew Chat" % lead(label), "start", "s-0001"))
        self.assertIn(label, request.held)
        prompt = {"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "fix login",
                  "session_title": "%sNew Chat" % lead(label)}
        first = self.hook(prompt, spec=spec, now=t0 + 1)
        self.assertEqual(first["sessionTitle"], "%sFix Login" % lead(label))
        self.assertNotIn("additionalContext", first)  # asked at the start:  not again on its first prompt
        self.assertEqual((asked[-1].title, asked[-1].reason), ("%sFix Login" % lead(label), "prompt"))
        steady = dict(prompt, session_title="%sFix Login" % lead(label))
        self.assertIsNone(self.hook(steady, spec=spec, now=t0 + 2))
        later = self.hook(steady, spec=spec, now=t0 + PL.RETRY_SECONDS + 1)
        self.assertEqual(later, {"hookEventName": "UserPromptSubmit", "additionalContext": line[0]})
        self.assertIsNone(self.hook(steady, spec=spec, now=t0 + PL.RETRY_SECONDS + 2))
        # A line that differs is news, and goes at once.
        line[0] = "Set it to something else."
        self.assertEqual(self.hook(steady, spec=spec, now=t0 + PL.RETRY_SECONDS + 3)["additionalContext"], line[0])
        # Nothing to say:  nothing is said, and the note keeps what was asked last.
        line[0] = ""
        self.assertIsNone(self.hook(steady, spec=spec, now=t0 + 3 * PL.RETRY_SECONDS))
        self.assertEqual(self.note("s-0001")["title_fix_for"], "Set it to something else.")

    def test_title_advice_for_a_chat_with_no_letter_is_held_back_the_same_way(self) -> None:
        asked: list[PL.TitleRequest] = []

        def advise(request: PL.TitleRequest) -> str:
            asked.append(request)
            return "Name this chat %s." % request.title

        spec = make_spec(title_advice=advise)
        down = Calls(self, fail=TimeoutError("down"))
        t0 = time.time()
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup",
                         "session_title": "Review PR"}, spec=spec, transport=down, now=t0)
        self.assertEqual(out["sessionTitle"], "??: Review PR")
        self.assertIn("No Operator letter yet", out["additionalContext"])
        self.assertTrue(out["additionalContext"].endswith("asks now.  Name this chat ??: Review PR."))
        self.assertEqual((asked[0].label, asked[0].title, asked[0].held), ("", "??: Review PR", ()))
        # The platform keeps its own title:  neither the title nor the same advice goes again on every prompt.
        prompt = {"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "go on",
                  "session_title": "Review PR"}
        for n in range(1, 4):
            self.assertIsNone(self.hook(prompt, spec=spec, transport=down, now=t0 + n))
        # Once the wait is over the chat asks for a letter again, and is told again, once.
        later = self.hook(prompt, spec=spec, transport=down, now=t0 + PL.RETRY_SECONDS + 1)
        self.assertEqual(later, {"hookEventName": "UserPromptSubmit",
                                 "additionalContext": "Name this chat ??: Review PR."})
        self.assertIsNone(self.hook(prompt, spec=spec, transport=down, now=t0 + PL.RETRY_SECONDS + 2))

    def test_an_adapter_whose_title_advice_fails_says_nothing_and_blocks_nothing(self) -> None:
        def broken(request: PL.TitleRequest) -> str:
            raise RuntimeError("the platform's store is gone")

        for n, advise in enumerate((broken, lambda request: None, lambda request: 7, lambda request: "  ")):
            sid = "s-%04d" % (n + 1)
            with self.subTest(sid=sid):
                out = self.hook({"hook_event_name": "SessionStart", "session_id": sid, "source": "startup"},
                                spec=make_spec(title_advice=advise))
                self.assertTrue(out["additionalContext"].endswith("renamed."), out["additionalContext"])
                self.assertRegex(out["sessionTitle"], r"^[A-Z]{2}\.1\.S: New Chat$")
                self.assertNotIn("title_fix_for", self.note(sid))

    def test_a_chat_another_seat_holds_is_asked_nothing(self) -> None:
        asked: list[PL.TitleRequest] = []
        spec = make_spec(title_advice=lambda request: asked.append(request) or "Set the title.")
        out = self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, spec=spec,
                        transport=lambda argv: {"outcome": "seat_mismatch"})
        self.assertNotIn("Set the title.", out["additionalContext"])
        self.assertIsNone(self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "go"},
                                    spec=spec))
        # A chat that learns it on a prompt (its hooks were installed after it started) is asked nothing either.
        self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0002", "prompt": "go"}, spec=spec,
                  transport=lambda argv: {"outcome": "seat_mismatch"})
        self.assertEqual(self.note("s-0002")["state"], "mismatch")
        self.assertEqual(asked, [])

    def test_a_renamed_chat_on_a_later_generation_gets_its_qualified_prefix_back(self) -> None:
        """A chat that holds a later generation of its pair is renamed under that generation,
        and the prefix is never stacked in front of itself."""
        with self.no_letters():
            self.start("s-0001")  # AA, generation 1
            self.start("s-0002")  # AA, generation 2
            self.assertEqual(self.note("s-0002")["generation"], 2)
            out = self.prompt("s-0002", "next", session_title="Better Name")
        self.assertEqual(out["sessionTitle"], "AA.2.S: Better Name")
        self.assertEqual(self.lookup("s-0002")["title"], "Better Name")

    def test_a_retry_titles_the_chat_under_the_generation_it_took(self) -> None:
        """A chat that asks again and takes the next generation of a pair is titled under it."""
        with self.no_letters():
            self.start("s-0001")  # AA, generation 1
            down = Calls(self, fail=TimeoutError("down"))
            self.hook({"hook_event_name": "SessionStart", "session_id": "s-0002", "source": "startup"},
                      transport=down)  # the registry did not answer:  no letter
            self.assertEqual(self.note("s-0002")["state"], "failed")
            later = time.time() + PL.RETRY_SECONDS + 5
            code, line = self.request("--session-id", "s-0002", now=later)
        self.assertEqual(code, 0)
        self.assertEqual(line, "letter AA: Codex chat s-0002\n")
        self.assertEqual(self.note("s-0002")["generation"], 2)
        self.assertEqual(self.note("s-0002")["want"], "AA.2.S: New Chat")

    def test_a_chat_that_finds_every_pair_live_takes_the_next_generation_of_one(self) -> None:
        """Every pair is live:  the chat takes the next generation of the one pair instead of
        waiting for a pair to be freed, and it keeps that generation."""
        with self.no_letters():
            self.start("s-0001")
            self.start("s-0002")
            self.assertEqual((self.note("s-0002")["state"], self.label("s-0002")), ("open", "AA"))
            self.assertEqual(self.note("s-0002")["generation"], 2)
            self.assertEqual(self.note("s-0001")["generation"], 1)
            self.end("s-0001", "logout")  # the owner archives a chat:  its generation is free
            later = time.time() + PL.RETRY_SECONDS + 5
            out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0002", "prompt": "fix login",
                             "session_title": "AA.2.S: New Chat"}, now=later)
        self.assertEqual(out["sessionTitle"], "AA.2.S: Fix Login")
        self.assertEqual((self.note("s-0002")["state"], self.label("s-0002")), ("open", "AA"))
        self.assertEqual(self.note("s-0002")["generation"], 2)

    def test_a_turn_end_asks_again_and_a_writer_swaps_the_mark(self) -> None:
        written = []
        spec = make_spec(events={**PL.DEFAULT_EVENTS, "Stop": "turn"}, title_in_output=False,
                         title_writer=lambda request: written.append(request.title) or True)
        down = Calls(self, fail=TimeoutError("down"))
        self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "resume",
                   "session_title": "Fix Login"}, spec=spec, transport=down)
        self.assertEqual(written, ["??: Fix Login"])
        self.hook({"hook_event_name": "Stop", "session_id": "s-0001"}, spec=spec, transport=down)
        self.assertEqual(len(down.calls), 1)  # inside the wait:  not asked again
        later = time.time() + PL.RETRY_SECONDS + 5
        self.assertIsNone(self.hook({"hook_event_name": "Stop", "session_id": "s-0001"}, spec=spec, now=later))
        label = self.label("s-0001")
        self.assertEqual(written[-1], "%sFix Login" % lead(label))
        self.assertTrue(self.note("s-0001")["titled"])
        self.assertEqual(self.lookup("s-0001")["label"], label)

    def test_a_turn_end_letter_reaches_a_hook_output_title_at_the_next_prompt(self) -> None:
        spec = make_spec(events={**PL.DEFAULT_EVENTS, "Stop": "turn"})
        down = Calls(self, fail=TimeoutError("down"))
        self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"},
                  spec=spec, transport=down)
        self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "fix login",
                   "session_title": "??: New Chat"}, spec=spec, transport=down)
        later = time.time() + PL.RETRY_SECONDS + 5
        self.hook({"hook_event_name": "Stop", "session_id": "s-0001"}, spec=spec, now=later)
        label = self.label("s-0001")
        out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "next",
                         "session_title": "??: Fix Login"}, spec=spec, now=later + 1)
        self.assertEqual(out["sessionTitle"], "%sFix Login" % lead(label))
        self.assertIn("Operator session letter", out["additionalContext"])

    def test_a_turn_end_retries_a_pending_title_once_then_respects_backoff(self) -> None:
        attempts: list[tuple[str, str]] = []
        allow = {"ok": False}

        def writer(request: PL.TitleRequest) -> bool:
            attempts.append((request.reason, request.title))
            return allow["ok"]

        spec = make_spec(events={**PL.DEFAULT_EVENTS, "Stop": "turn"}, title_in_output=False, title_writer=writer)
        t0 = time.time()
        self.hook({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"}, spec=spec, now=t0)
        self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "fix login"},
                  spec=spec, now=t0 + 2)
        label = self.label("s-0001")
        want = "%sFix Login" % lead(label)
        self.assertTrue(self.note("s-0001")["pending"])
        self.assertEqual(attempts, [("start", "%sNew Chat" % lead(label)), ("prompt", want)])
        # First Stop retries once immediately even inside RETRY_SECONDS, then backs off on repeat failure.
        self.hook({"hook_event_name": "Stop", "session_id": "s-0001"}, spec=spec, now=t0 + 20)
        self.assertEqual(len(attempts), 3)
        self.assertTrue(self.note("s-0001")["pending"])
        self.assertTrue(self.note("s-0001").get("turn_retried"))
        # Second Stop inside backoff does not hammer the failing writer.
        self.hook({"hook_event_name": "Stop", "session_id": "s-0001"}, spec=spec, now=t0 + 40)
        self.assertEqual(len(attempts), 3)
        # Once backoff expires and the writer recovers, Stop clears pending and records shown.
        allow["ok"] = True
        self.hook({"hook_event_name": "Stop", "session_id": "s-0001"}, spec=spec, now=t0 + 20 + PL.RETRY_SECONDS + 5)
        self.assertEqual(len(attempts), 4)
        self.assertFalse(self.note("s-0001")["pending"])
        self.assertEqual(self.note("s-0001")["shown"], want)
        self.assertNotIn("turn_retried", self.note("s-0001"))

    def request(self, *argv: str, env: dict | None = None, now: float | None = None) -> tuple[int, str]:
        out = io.StringIO()
        code = PL.request_main(list(argv), env if env is not None else self.server_env(), out, now=now,
                               platform="linux")
        return code, out.getvalue()

    def test_request_asks_now_whatever_the_stamp_says_and_answers_in_one_line(self) -> None:
        with mock.patch.dict(PL.SPECS, {"codex": self.spec}):
            with self.no_letters():
                self.start("s-0001")
                self.start("s-0002")
                # Every pair is live:  this chat holds the next generation of the one pair, so the
                # assigner answers with it and never says that every pair is live.
                self.assertEqual((self.note("s-0001")["generation"], self.note("s-0002")["generation"]),
                                 (1, 2))
                code, line = self.request("--session-id", "s-0002")
                self.assertEqual((code, line), (0, "letter AA: Codex chat s-0002\n"))
                self.end("s-0001", "logout")
                code, line = self.request("--session-id", "s-0002")  # inside the wait, and asked anyway
            self.assertEqual((code, line), (0, "letter AA: Codex chat s-0002\n"))
            note = self.note("s-0002")
            self.assertEqual((note["state"], note["label"], note["titled"]), ("open", "AA", False))
            out = self.hook({"hook_event_name": "UserPromptSubmit", "session_id": "s-0002", "prompt": "fix login",
                             "session_title": "AA.2.S: New Chat"})
            self.assertEqual(out["sessionTitle"], "AA.2.S: Fix Login")  # the next prompt titles it under its generation
            code, line = self.request("--session-id", "s-0002")  # a lettered chat:  the assigner confirms it
            self.assertEqual((code, line), (0, "letter AA: Codex chat s-0002\n"))

    def test_request_finds_the_chat_from_its_own_shell(self) -> None:
        spec = make_spec(session_id=PL.either(PL.from_payload("session_id"), PL.from_env("FAUX_SESSION_ID")))
        with mock.patch.dict(PL.SPECS, {"codex": spec}):
            self.start("s-0001")
            code, line = self.request(env=self.server_env(FAUX_SESSION_ID="s-0001"))
            self.assertEqual((code, line), (0, "letter %s: Codex chat s-0001\n" % self.label("s-0001")))
            # No note yet:  the platform's own session id names the chat, and its start runs now (AFC-694).
            code, line = self.request(env=self.server_env(FAUX_SESSION_ID="s-0404"))
            self.assertEqual((code, line), (0, "letter %s: Codex chat s-0404\n" % self.label("s-0404")))
        self.assertIsNotNone(self.lookup("s-0404"))
        code, line = self.request("--session-id", "s-0999")
        self.assertEqual(code, 1)
        self.assertIn("no chat with the session id s-0999", line)
        self.assertEqual(self.request("--bogus")[0], 2)


class UnletteredRepairTests(Base):
    """Chats that still show "??: " (an app-driven chat's hook never runs, so a letter lost between the assigner
    and the note would stay lost):  a detached run that a chat's start sets off replays the start of each, at
    most once a window, and a chat's own start never pays for the pass."""

    def setUp(self) -> None:
        super().setUp()
        self.unlettered: list[str] = []
        self.listed = 0
        self.payloaded: list[str] = []

        def unlettered_sessions(env):
            self.listed += 1
            return list(self.unlettered)

        def chat_payload(sid):
            self.payloaded.append(sid)
            return {"hook_event_name": "SessionStart", "source": "resume", "session_id": sid}

        self.spec = make_spec(
            platform="faux",
            source="faux-hook",
            display="Faux",
            unlettered_sessions=unlettered_sessions,
            chat_payload=chat_payload,
        )

    def hook(
        self,
        payload: dict,
        *,
        env: dict | None = None,
        spec: PL.PlatformSpec | None = None,
        **flags,
    ) -> dict | None:
        out = io.StringIO()
        env = env if env is not None else self.server_env()
        code = PL.hook(
            spec or self.spec, env, io.StringIO(json.dumps(payload)), out,
            platform="linux", transport=Calls(self), **flags,
        )
        self.assertEqual(code, 0)
        text = out.getvalue().strip()
        return json.loads(text)["hookSpecificOutput"] if text else None

    def start(self, sid: str, source: str = "startup", **extra) -> dict | None:
        return self.hook(dict({"hook_event_name": "SessionStart", "session_id": sid, "source": source}, **extra))

    def note(self, sid: str) -> dict:
        with open(os.path.join(self.state, "CODEX", "letters", sid + ".json")) as fh:
            return json.load(fh)

    def label(self, sid: str) -> str:
        return self.note(sid)["label"]

    def note_path(self, sid: str) -> str:
        return os.path.join(self.state, "CODEX", "letters", sid + ".json")

    def stamp(self, platform: str = "faux", where: str = "server") -> dict:
        return PL._read_json(PL.repair_stamp_path(self.server_env(), "CODEX", platform, where))

    def repair(self, *argv: str, now: float | None = None) -> str:
        """The carrier path:  the verb a host's own schedule ticks."""
        out = io.StringIO()
        with mock.patch.dict(PL.SPECS, {"faux": self.spec}):
            code = PL.repair_main(
                list(argv), self.server_env(), out, now=now, platform="linux", transport=Calls(self),
            )
        self.assertEqual(code, 0)
        return out.getvalue()

    def test_a_chat_the_assigner_still_knows_resumes_its_own_letter(self) -> None:
        # The register landed but the hook died before saving:  the assigner holds the letter, the host does not.
        held = self.register("s-0100", title="Fixture-Repo PR 1", platform="faux", seat="CODEX")
        self.unlettered.append("s-0100")
        self.repair("--platform", "faux", "--location", "server")
        self.assertEqual(self.label("s-0100"), held["label"])
        self.assertEqual(self.note("s-0100")["record_id"], held["record_id"])
        self.assertEqual(self.lookup("s-0100", platform="faux")["label"], held["label"])

    def test_a_chat_the_assigner_never_saw_registers(self) -> None:
        self.unlettered.append("s-0101")
        self.repair("--platform", "faux", "--location", "server")
        self.assertRegex(self.label("s-0101"), PAIR)
        self.assertIsNotNone(self.lookup("s-0101", platform="faux"))

    def test_the_pass_runs_at_most_once_a_window(self) -> None:
        self.unlettered.extend(["s-0102", "s-0103"])
        self.repair("--platform", "faux", "--location", "server")
        self.assertEqual(self.listed, 1)
        self.repair("--platform", "faux", "--location", "server")
        self.assertEqual(self.listed, 1)  # still inside the window:  no second pass

    def test_one_pass_repairs_at_most_REPAIR_MAX_CHATS(self) -> None:
        self.unlettered.extend("s-9%03d" % n for n in range(PL.REPAIR_MAX_CHATS + 3))
        self.repair("--platform", "faux", "--location", "server")
        asked = [sid for sid in self.unlettered if os.path.exists(self.note_path(sid))]
        self.assertEqual(len(asked), PL.REPAIR_MAX_CHATS)

    def test_a_chats_own_start_runs_no_repair_pass(self) -> None:
        # The pass lives on the hosts' scheduled carriers only:  a SessionStart hook never pays for it, so a
        # slow registry during a replay can never stretch a live chat's start past its budget.
        self.unlettered.extend(["s-0120", "s-0121"])
        out = self.start("s-0007")
        self.assertIsNotNone(out)
        self.assertEqual(self.listed, 0)  # the adapter was never even asked to list them
        self.assertEqual(self.stamp(), {})  # no stamp:  no pass ran
        self.assertNotIn("s-0120", json.dumps(out))
        self.assertRegex(self.note("s-0007")["label"], PAIR)

    def test_a_platform_with_no_adapter_surface_is_skipped(self) -> None:
        done = PL.repair_unlettered(
            make_spec(), self.server_env(), "CODEX", "server", now=time.time()
        )
        self.assertIn("skipped", done)

    def test_a_finished_pass_leaves_its_outcome_in_the_stamp(self) -> None:
        self.unlettered.extend(["s-0110", "s-0111"])
        self.repair("--platform", "faux", "--location", "server")
        self.assertEqual(
            self.stamp()["outcome"],
            {"found": 2, "asked": 2, "repaired": 2, "failed": 0, "failures": []},
        )

    def test_a_listing_failure_leaves_its_error_in_the_stamp(self) -> None:
        def boom(env):
            raise RuntimeError("store locked")

        spec = make_spec(
            platform="faux2",
            source="faux2-hook",
            display="Faux2",
            unlettered_sessions=boom,
            chat_payload=lambda sid: {"hook_event_name": "SessionStart", "session_id": sid},
        )
        done = PL.repair_unlettered(
            spec, self.server_env(), "CODEX", "server", now=time.time(), transport=Calls(self)
        )
        self.assertIn("skipped", done)
        stamp = self.stamp(platform="faux2")
        self.assertIn("at", stamp)  # the window is still consumed:  the next try comes after it
        self.assertEqual(stamp["outcome"], {"error": "the adapter could not list them"})

    def test_a_chat_whose_replay_raises_is_counted_not_fatal(self) -> None:
        def payload(sid):
            if sid == "s-0113":
                raise RuntimeError("payload boom")
            return {"hook_event_name": "SessionStart", "source": "resume", "session_id": sid}

        spec = make_spec(
            platform="faux3",
            source="faux3-hook",
            display="Faux3",
            unlettered_sessions=lambda env: ["s-0112", "s-0113"],
            chat_payload=payload,
        )
        done = PL.repair_unlettered(
            spec, self.server_env(), "CODEX", "server", now=time.time(), transport=Calls(self)
        )
        self.assertEqual(done["asked"], ["s-0112"])
        self.assertEqual(done["failures"], [{"sid": "s-0113", "error": "RuntimeError"}])
        self.assertEqual(
            self.stamp(platform="faux3")["outcome"],
            {
                "found": 2,
                "asked": 1,
                "repaired": 1,
                "failed": 1,
                "failures": [{"sid": "s-0113", "error": "RuntimeError"}],
            },
        )

    def test_a_chat_the_hook_would_refuse_is_left_alone(self) -> None:
        # SESSION_LETTER=0 turns the hook off:  the repair must not enroll what the hook would refuse.
        self.unlettered.append("s-0114")
        done = PL.repair_unlettered(
            self.spec,
            self.server_env(SESSION_LETTER="0"),
            "CODEX",
            "server",
            now=time.time(),
            transport=Calls(self),
        )
        self.assertEqual(done["asked"], [])
        self.assertFalse(os.path.exists(self.note_path("s-0114")))

    def test_a_closed_chat_is_not_replayed(self) -> None:
        note_dir = os.path.dirname(self.note_path("s-0115"))
        self.assertFalse(os.path.islink(note_dir))
        os.makedirs(note_dir, mode=0o700, exist_ok=True)
        with open(self.note_path("s-0115"), "w", encoding="utf-8") as fh:
            json.dump({"state": "closed"}, fh)
        self.unlettered.append("s-0115")
        done = PL.repair_unlettered(
            self.spec, self.server_env(), "CODEX", "server", now=time.time(), transport=Calls(self)
        )
        self.assertEqual(done["asked"], [])
        with open(self.note_path("s-0115"), encoding="utf-8") as fh:
            note = json.load(fh)
        self.assertEqual(note["state"], "closed")
        self.assertNotIn("label", note)

    def test_the_pass_starts_no_new_replay_after_its_time_budget(self) -> None:
        self.unlettered.extend(["s-0116", "s-0117"])
        ticks = [0]

        def fake_monotonic() -> float:
            ticks[0] += 1
            return 0.0 if ticks[0] <= 2 else PL.REPAIR_PASS_SECONDS + 1.0

        with mock.patch("time.monotonic", fake_monotonic):
            done = PL.repair_unlettered(
                self.spec, self.server_env(), "CODEX", "server", now=time.time(), transport=Calls(self)
            )
        self.assertEqual(done["asked"], ["s-0116"])

    def test_an_unsaved_outcome_leaves_a_distinguishable_marker(self) -> None:
        self.unlettered.append("s-0118")
        real_save = PL._save_json
        failed = [False]

        def flaky_save(path, data):
            outcome = data.get("outcome") if isinstance(data, dict) else None
            if isinstance(outcome, dict) and "found" in outcome and not failed[0]:
                failed[0] = True
                return False
            return real_save(path, data)

        with mock.patch.object(PL, "_save_json", flaky_save):
            PL.repair_unlettered(
                self.spec, self.server_env(), "CODEX", "server", now=time.time(), transport=Calls(self)
            )
        self.assertEqual(self.stamp()["outcome"], {"error": "the outcome could not be saved"})


class BackfillRepairTests(Base):
    """`repair --backfill` (owner ruling AFC-1009, December 16, 2026):  the drain of every chat whose title still
    lacks its whole identity, however old, over the adapter's windowless listing, under its own stamp — a
    backfill pass and a windowed pass never throttle each other, and a platform without a backfill listing
    refuses the flag."""

    def setUp(self) -> None:
        super().setUp()
        self.backfill: list[str] = []
        self.windowed: list[str] = []
        self.listed = 0

        def backfill_sessions(env):
            self.listed += 1
            return list(self.backfill)

        def unlettered_sessions(env):
            return list(self.windowed)

        def chat_payload(sid):
            return {"hook_event_name": "SessionStart", "source": "resume", "session_id": sid}

        self.spec = make_spec(
            platform="faux",
            source="faux-hook",
            display="Faux",
            unlettered_sessions=unlettered_sessions,
            backfill_sessions=backfill_sessions,
            chat_payload=chat_payload,
        )

    def note_path(self, sid: str) -> str:
        return os.path.join(self.state, "CODEX", "letters", sid + ".json")

    def note(self, sid: str) -> dict:
        with open(self.note_path(sid)) as fh:
            return json.load(fh)

    def drain_stamp(self) -> dict:
        return PL._read_json(
            PL.repair_stamp_path(self.server_env(), "CODEX", "faux", "server", kind="backfill")
        )

    def repair(self, *argv: str) -> str:
        out = io.StringIO()
        with mock.patch.dict(PL.SPECS, {"faux": self.spec}):
            code = PL.repair_main(
                list(argv), self.server_env(), out, platform="linux", transport=Calls(self),
            )
        self.assertEqual(code, 0)
        return out.getvalue()

    def test_the_drain_letters_a_chat_no_windowed_pass_would_reach(self) -> None:
        self.backfill.append("b-0100")
        self.repair("--backfill", "--platform", "faux", "--location", "server")
        self.assertRegex(self.note("b-0100")["label"], PAIR)

    def test_the_drain_keeps_its_own_stamp_beside_the_windowed_one(self) -> None:
        self.backfill.append("b-0101")
        self.repair("--backfill", "--platform", "faux", "--location", "server")
        self.assertIn("at", self.drain_stamp())
        # the drain never wrote the windowed stamp, so a windowed pass stays due on its own clock
        self.assertEqual(
            PL._read_json(PL.repair_stamp_path(self.server_env(), "CODEX", "faux", "server")), {}
        )

    def test_the_drain_throttles_itself_to_once_a_window(self) -> None:
        self.backfill.append("b-0102")
        self.repair("--backfill", "--platform", "faux", "--location", "server")
        self.assertEqual(self.listed, 1)
        out = self.repair("--backfill", "--platform", "faux", "--location", "server")
        self.assertIn("skipped (not due)", out)
        self.assertEqual(self.listed, 1)

    def test_the_drain_reopens_a_settled_no_letter_note(self) -> None:
        """A closed no-letter note is what a chat from before the hooks were installed carries:  the windowed
        pass leaves it settled forever, and the drain is the one path whose job is to reopen it (AFC-1009)."""
        sid = "b-0103"
        os.makedirs(os.path.dirname(self.note_path(sid)), exist_ok=True)
        with open(self.note_path(sid), "w") as fh:
            json.dump({"state": "closed", "platform": "faux", "session_id": sid}, fh)
        self.backfill.append(sid)
        self.repair("--backfill", "--platform", "faux", "--location", "server")
        self.assertRegex(self.note(sid)["label"], PAIR)

    def test_the_windowed_pass_still_leaves_a_closed_note_alone(self) -> None:
        sid = "b-0104"
        os.makedirs(os.path.dirname(self.note_path(sid)), exist_ok=True)
        with open(self.note_path(sid), "w") as fh:
            json.dump({"state": "closed", "platform": "faux", "session_id": sid}, fh)
        self.windowed.append(sid)
        done = PL.repair_unlettered(
            self.spec, self.server_env(), "CODEX", "server", now=time.time(), transport=Calls(self)
        )
        self.assertEqual(done["asked"], [])
        self.assertEqual(json.load(open(self.note_path(sid)))["state"], "closed")

    def test_a_platform_without_a_backfill_listing_refuses_the_flag(self) -> None:
        windowed = make_spec(platform="faux", source="faux-hook", display="Faux")
        out = io.StringIO()
        with mock.patch.dict(PL.SPECS, {"faux": windowed}):
            code = PL.repair_main(
                ["--backfill", "--platform", "faux", "--location", "server"],
                self.server_env(),
                out,
                platform="linux",
                transport=Calls(self),
            )
        self.assertEqual(code, 2)
        self.assertIn("names no backfill chats", out.getvalue())


class RepairCliTests(Base):
    """`platform-letter repair`:  the verb a host's own schedule ticks, so a chat whose hook never runs (an
    app-driven chat) still gets its start replayed, throttled by the stamp beside the notes."""

    def setUp(self) -> None:
        super().setUp()
        self.unlettered: list[str] = []

        def unlettered_sessions(env):
            return list(self.unlettered)

        def chat_payload(sid):
            return {"hook_event_name": "SessionStart", "source": "resume", "session_id": sid}

        self.spec = make_spec(
            platform="faux",
            source="faux-hook",
            display="Faux",
            unlettered_sessions=unlettered_sessions,
            chat_payload=chat_payload,
        )

    def repair(self, *argv: str, now: float | None = None) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.dict(PL.SPECS, {"faux": self.spec}):
            code = PL.repair_main(
                list(argv), self.server_env(), out, now=now, platform="linux", transport=Calls(self),
            )
        return code, out.getvalue()

    def label(self, sid: str) -> str:
        with open(os.path.join(self.state, "CODEX", "letters", sid + ".json")) as fh:
            return json.load(fh)["label"]

    def test_the_verb_replays_and_reports_each_chat(self) -> None:
        self.unlettered.append("s-0200")
        code, out = self.repair("--platform", "faux", "--location", "server", now=1000.0)
        self.assertEqual(code, 0)
        self.assertIn("s-0200", out)
        self.assertIn("letter back", out)
        self.assertRegex(self.label("s-0200"), PAIR)

    def test_the_verb_names_each_failed_chat(self) -> None:
        def payload(sid):
            raise RuntimeError("payload boom")

        spec = make_spec(
            platform="faux9",
            source="faux9-hook",
            display="Faux9",
            unlettered_sessions=lambda env: ["s-0203"],
            chat_payload=payload,
        )
        out = io.StringIO()
        with mock.patch.dict(PL.SPECS, {"faux9": spec}):
            code = PL.repair_main(
                ["--platform", "faux9", "--location", "server"],
                self.server_env(),
                out,
                platform="linux",
                transport=Calls(self),
                now=1000.0,
            )
        self.assertEqual(code, 0)
        self.assertIn("s-0203 failed (RuntimeError)", out.getvalue())

    def test_the_verb_reports_an_unrecordable_outcome_on_stderr(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(PL, "_save_json", lambda path, data: False):
            with mock.patch("sys.stderr", err):
                with mock.patch.dict(PL.SPECS, {"faux": self.spec}):
                    code = PL.repair_main(
                        ["--platform", "faux", "--location", "server"],
                        self.server_env(),
                        out,
                        platform="linux",
                        transport=Calls(self),
                        now=1000.0,
                    )
        self.assertEqual(code, 0)
        self.assertIn("skipped (the stamp could not be saved)", out.getvalue())
        self.assertIn("the pass's outcome could not be recorded", err.getvalue())

    def test_the_stamp_throttles_without_force(self) -> None:
        self.unlettered.append("s-0201")
        code, out = self.repair("--platform", "faux", "--location", "server", now=1000.0)
        self.assertEqual(code, 0)
        code, out = self.repair("--platform", "faux", "--location", "server", now=1001.0)
        self.assertIn("not due", out)
        self.unlettered.append("s-0203")
        code, out = self.repair("--platform", "faux", "--location", "server", "--force", now=1001.0)
        self.assertIn("s-0203", out)
        # The first pass lettered s-0201:  a chat holding a letter is never replayed, forced or not.
        self.assertNotIn("s-0201", out)

    def test_a_platform_with_no_surface_is_a_bad_argument(self) -> None:
        plain = make_spec(platform="faux", source="faux-hook", display="Faux")
        out = io.StringIO()
        with mock.patch.dict(PL.SPECS, {"faux": plain}):
            code = PL.repair_main(
                ["--platform", "faux", "--location", "server"], self.server_env(), out,
                platform="linux", transport=Calls(self),
            )
        self.assertEqual(code, 2)

    def test_with_no_platform_named_every_surface_is_ticked(self) -> None:
        self.unlettered.append("s-0202")
        code, out = self.repair("--location", "server", now=1000.0)
        self.assertEqual(code, 0)
        self.assertIn("s-0202", out)


class RestoreLetterTests(Base):
    """A chat that holds a letter and whose title lost it gets the letter back (AFC-858):  the letter goes
    where it was,  from the note's own label,  and the chat is never registered a second time."""

    def setUp(self) -> None:
        super().setUp()
        self.unlettered: list[str] = []
        self.written: list[PL.TitleRequest] = []
        self.titles: dict[str, str] = {}

        def writer(request: PL.TitleRequest) -> bool:
            self.written.append(request)
            self.titles[request.session_id] = request.title
            return True

        def unlettered_sessions(env):
            return list(self.unlettered)

        def chat_payload(sid: str):
            return {
                "hook_event_name": "SessionStart",
                "source": "resume",
                "session_id": sid,
                "title": self.titles.get(sid, ""),
            }

        self.spec = make_spec(
            platform="faux",
            source="faux-hook",
            display="Faux",
            unlettered_sessions=unlettered_sessions,
            chat_payload=chat_payload,
            title_writer=writer,
            current_title=lambda data, env: str(data.get("title") or ""),
        )

    def start(self, sid: str) -> None:
        out = io.StringIO()
        code = PL.hook(
            self.spec, self.server_env(), io.StringIO(json.dumps(
                {"hook_event_name": "SessionStart", "session_id": sid, "source": "startup"}
            )), out, platform="linux", transport=Calls(self),
        )
        self.assertEqual(code, 0)

    def note(self, sid: str) -> dict:
        with open(os.path.join(self.state, "CODEX", "letters", sid + ".json")) as fh:
            return json.load(fh)

    def repair(self, sid: str, calls: Calls) -> dict:
        self.unlettered.append(sid)
        return PL.repair_unlettered(
            self.spec, self.server_env(), "CODEX", "server", now=1000.0, transport=calls
        )

    def test_a_title_that_carries_its_letter_is_not_lost(self) -> None:
        note = {"state": "open", "label": "AA"}
        self.assertFalse(PL.letter_lost(note, "AA.1.S: Fix login"))
        self.assertFalse(PL.letter_lost(note, "AA.1.S:"))
        # An older form without the host code is lost too:  the restore brings it to the whole
        # identity even on a chat nobody prompts again (owner ruling AFC-1009, December 16, 2026).
        self.assertTrue(PL.letter_lost(note, "AA.1: Fix login"))
        self.assertTrue(PL.letter_lost(note, "AA: Fix login"))
        self.assertTrue(PL.letter_lost(note, "Fix login"))
        self.assertTrue(PL.letter_lost(note, ""))
        self.assertFalse(PL.letter_lost(note, "??: Fix login"))
        self.assertFalse(PL.letter_lost({"state": "open", "label": "??"}, "Fix login"))
        self.assertFalse(PL.letter_lost({"state": "failed", "label": "AA"}, "Fix login"))

    def test_a_chat_whose_title_lost_its_letter_gets_it_back(self) -> None:
        self.start("s-0300")
        label = self.note("s-0300")["label"]
        # The app put its own title over the lettered one.
        self.titles["s-0300"] = "Fix login"
        calls = Calls(self)
        done = self.repair("s-0300", calls)
        self.assertEqual(done["repaired"], ["s-0300"])
        # A restored letter is not a replay:  no start was replayed, so the chat is not a replay either.
        self.assertEqual(done["asked"], [])
        self.assertEqual(self.written[-1].title, lead(label) + "Fix login")
        # The chat keeps the letter it holds:  no second registration,  so a letter the registry has
        # since retired is never handed out again.
        self.assertEqual(self.note("s-0300")["label"], label)
        self.assertNotIn("register", calls.ops())

    def test_a_chat_whose_title_still_carries_its_letter_is_left_alone(self) -> None:
        self.start("s-0301")
        label = self.note("s-0301")["label"]
        calls = Calls(self)
        done = self.repair("s-0301", calls)
        self.assertEqual(done["asked"], [])
        self.assertEqual(done["repaired"], [])
        self.assertEqual(self.note("s-0301")["label"], label)

    def test_a_platform_with_no_title_writer_leaves_the_title_alone(self) -> None:
        # A row with no writer cannot change the record the app shows,  so the letter stays where it
        # is and the chat is not touched.
        self.spec = make_spec(
            platform="faux",
            source="faux-hook",
            display="Faux",
            unlettered_sessions=lambda env: list(self.unlettered),
            chat_payload=lambda sid: {"hook_event_name": "SessionStart", "source": "resume",
                                      "session_id": sid, "title": self.titles.get(sid, "")},
            current_title=lambda data, env: str(data.get("title") or ""),
        )
        self.start("s-0302")
        self.titles["s-0302"] = "Fix login"
        calls = Calls(self)
        done = self.repair("s-0302", calls)
        self.assertEqual(done["asked"], [])
        self.assertEqual(done["repaired"], [])


    def write_note(self, sid: str, note: dict) -> None:
        with open(os.path.join(self.state, "CODEX", "letters", sid + ".json"), "w", encoding="utf-8") as fh:
            json.dump(note, fh)

    def test_a_writer_that_refuses_the_title_leaves_the_chat_alone(self) -> None:
        # A writer that refuses the title (a name a person chose, or a chat with no descriptive name yet)
        # leaves the chat as it is:  the pass does not count the chat as repaired, and the note keeps the
        # pending stamp, so a later prompt tries the title again.
        def refusing(request: PL.TitleRequest) -> bool:
            self.written.append(request)
            return False

        self.spec = make_spec(
            platform="faux",
            source="faux-hook",
            display="Faux",
            unlettered_sessions=lambda env: list(self.unlettered),
            chat_payload=lambda sid: {"hook_event_name": "SessionStart", "source": "resume",
                                      "session_id": sid, "title": self.titles.get(sid, "")},
            title_writer=refusing,
            current_title=lambda data, env: str(data.get("title") or ""),
        )
        self.start("s-0303")
        label = self.note("s-0303")["label"]
        self.titles["s-0303"] = "Fix login"
        calls = Calls(self)
        done = self.repair("s-0303", calls)
        self.assertEqual(done["asked"], [])
        self.assertEqual(done["repaired"], [])
        self.assertEqual(self.written[-1].title, lead(label) + "Fix login")
        # The chat keeps the letter it holds, and the note keeps the pending stamp.
        self.assertEqual(self.note("s-0303")["label"], label)
        self.assertTrue(self.note("s-0303").get("pending"))

    def test_a_corrupt_retry_stamp_does_not_stop_the_restore(self) -> None:
        # A stamp that is not a number reads as due:  the restore tries the title again instead of
        # failing the chat.
        self.start("s-0307")
        label = self.note("s-0307")["label"]
        note = self.note("s-0307")
        note["pending"] = True
        note["want"] = lead(label) + "Fix login"
        note["retry_at"] = "not a number"
        self.write_note("s-0307", note)
        self.titles["s-0307"] = "Fix login"
        calls = Calls(self)
        done = self.repair("s-0307", calls)
        self.assertEqual(done["repaired"], ["s-0307"])
        self.assertEqual(self.written[-1].title, lead(label) + "Fix login")

    def test_a_retry_stamp_written_as_a_string_still_waits_out_its_backoff(self) -> None:
        # A stamp that holds a time holds a time, whichever way it was written:  a retry stamp in a
        # string still keeps the restore off the writer until the backoff is over.
        self.start("s-0308")
        label = self.note("s-0308")["label"]
        note = self.note("s-0308")
        note["pending"] = True
        note["want"] = lead(label) + "Fix login"
        note["retry_at"] = "4000"
        self.write_note("s-0308", note)
        self.titles["s-0308"] = "Fix login"
        before = len(self.written)
        calls = Calls(self)
        done = self.repair("s-0308", calls)
        self.assertEqual(done["repaired"], [])
        self.assertEqual(done["asked"], [])
        self.assertEqual(len(self.written), before)

    def test_a_stored_title_that_carries_the_letter_is_not_prefixed_twice(self) -> None:
        # A stored title that already carries the letter is the chat's own words, so the letter goes back
        # once:  "AA.1.S: Fix login" and never "AA.1.S: AA: Fix login".
        self.start("s-0306")
        label = self.note("s-0306")["label"]
        note = self.note("s-0306")
        note["title"] = lead(label) + "Fix login"
        self.write_note("s-0306", note)
        self.titles["s-0306"] = "Fix login"
        calls = Calls(self)
        done = self.repair("s-0306", calls)
        self.assertEqual(done["repaired"], ["s-0306"])
        self.assertEqual(self.written[-1].title, lead(label) + "Fix login")

    def test_a_name_in_another_script_is_not_adopted(self) -> None:
        # Every title this fleet writes is English, so a name the app put there in another script is never
        # adopted:  the letter goes back over the chat's own English words.
        self.start("s-0304")
        label = self.note("s-0304")["label"]
        note = self.note("s-0304")
        note["title"] = "Fix login"
        self.write_note("s-0304", note)
        self.titles["s-0304"] = "\u4fee\u590d\u767b\u5f55"
        calls = Calls(self)
        done = self.repair("s-0304", calls)
        self.assertEqual(done["repaired"], ["s-0304"])
        self.assertEqual(self.written[-1].title, lead(label) + "Fix login")

    def test_the_placeholder_is_not_a_topic_of_its_own(self) -> None:
        # A chat with no descriptive name yet carries the placeholder, and the letter goes over the words
        # the chat has of its own.
        self.start("s-0305")
        label = self.note("s-0305")["label"]
        note = self.note("s-0305")
        note["title"] = "Fix login"
        self.write_note("s-0305", note)
        self.titles["s-0305"] = PL.PLACEHOLDER
        calls = Calls(self)
        done = self.repair("s-0305", calls)
        self.assertEqual(done["repaired"], ["s-0305"])
        self.assertEqual(self.written[-1].title, lead(label) + "Fix login")


class RestoreRetiredTests(Base):
    """A retired chat (its note is closed, holds no letter, and keeps the letters it held and its generation) whose
    title lost the identity it last showed gets that identity back from its own note, and is never replayed (owner
    ruling AFC-1018, December 17, 2026:  a chat never loses its letter).  A replay would register the chat again and
    take a letter from the pool for a chat that may be long over."""

    WORDS = "Socratic-Trade Roadmap Handoff Takeover"

    def setUp(self) -> None:
        super().setUp()
        self.unlettered: list[str] = []
        self.backfill: list[str] = []
        self.written: list[PL.TitleRequest] = []
        self.titles: dict[str, str] = {}

        def writer(request: PL.TitleRequest) -> bool:
            self.written.append(request)
            self.titles[request.session_id] = request.title
            return True

        def unlettered_sessions(env):
            return list(self.unlettered)

        def backfill_sessions(env):
            return list(self.backfill)

        def chat_payload(sid: str):
            return {
                "hook_event_name": "SessionStart",
                "source": "resume",
                "session_id": sid,
                "title": self.titles.get(sid, ""),
            }

        self.chat_payload = chat_payload
        self.spec = make_spec(
            platform="faux",
            source="faux-hook",
            display="Faux",
            unlettered_sessions=unlettered_sessions,
            backfill_sessions=backfill_sessions,
            chat_payload=chat_payload,
            title_writer=writer,
            current_title=lambda data, env: str(data.get("title") or ""),
        )

    def note_path(self, sid: str) -> str:
        return os.path.join(self.state, "CODEX", "letters", sid + ".json")

    def write_note(self, sid: str, note: dict) -> None:
        os.makedirs(os.path.dirname(self.note_path(sid)), exist_ok=True)
        with open(self.note_path(sid), "w", encoding="utf-8") as fh:
            json.dump(note, fh)

    def note(self, sid: str) -> dict:
        with open(self.note_path(sid)) as fh:
            return json.load(fh)

    def retired(self, sid: str, *, label: str = "RR", generation: int = 3, extra: dict | None = None) -> str:
        """A chat a gone report retired, as its note is left:  closed, holding no letter, keeping the letters it held,
        its generation and the lettered title it last showed.  Answers that title."""
        shown = lead(label, generation) + self.WORDS
        note = {
            "session_id": sid,
            "platform": "faux",
            "location": "server",
            "state": "closed",
            "label": "",
            "labels": [label],
            "generation": generation,
            "title": self.WORDS,
            "shown": shown,
            "want": shown,
            "titled": True,
            "gone_at": 900.0,
            "updated_at": 900.0,
        }
        note.update(extra or {})
        self.write_note(sid, note)
        return shown

    def repair(self, sid: str, calls: Calls, *, backfill: bool = False) -> dict:
        (self.backfill if backfill else self.unlettered).append(sid)
        return PL.repair_unlettered(
            self.spec, self.server_env(), "CODEX", "server", now=1000.0, transport=calls, force=True,
            backfill=backfill,
        )

    def test_a_retired_chat_whose_title_lost_its_identity_gets_it_back(self) -> None:
        shown = self.retired("s-0400")
        self.titles["s-0400"] = self.WORDS  # an earlier client took the letter off the title
        calls = Calls(self)
        done = self.repair("s-0400", calls)
        self.assertEqual(done["repaired"], ["s-0400"])
        self.assertEqual(done["asked"], [])  # a restore is not a replay
        self.assertEqual([(request.title, request.reason) for request in self.written], [(shown, "repair")])
        # The chat takes no letter again:  the assigner is not called at all.
        self.assertEqual(calls.ops(), [])
        self.assertIsNone(self.lookup("s-0400", platform="faux"))
        note = self.note("s-0400")
        self.assertEqual((note["state"], note["label"]), ("closed", ""))
        self.assertEqual((note["shown"], note["want"]), (shown, shown))
        self.assertFalse(note.get("pending"))

    def test_the_words_lose_the_no_letter_mark_and_any_letter_that_is_not_their_own(self) -> None:
        # The identity put back is the one the note keeps, whatever is on the title now:  the no-letter mark, an
        # older form of the chat's own letter, another generation of it, or another chat's whole identity all come
        # off the words.  An acronym at the head of a title is the chat's own and stays.
        for bare_title, words in (
            ("??: " + self.WORDS, self.WORDS),
            ("RR: " + self.WORDS, self.WORDS),
            ("RR.3: " + self.WORDS, self.WORDS),
            ("RR.2: " + self.WORDS, self.WORDS),
            ("BB.5.M: " + self.WORDS, self.WORDS),
            ("PR: Review the Login Flow", "PR: Review the Login Flow"),
        ):
            with self.subTest(bare_title=bare_title):
                shown = self.retired("s-0401")
                self.titles["s-0401"] = bare_title
                done = self.repair("s-0401", Calls(self))
                self.assertEqual(done["repaired"], ["s-0401"])
                self.assertEqual(self.written[-1].title, "RR.3.S: " + words)
                self.assertEqual(shown, "RR.3.S: " + self.WORDS)

    def test_a_title_with_no_words_takes_the_words_the_note_keeps(self) -> None:
        # No title at all, the placeholder, or a name in another script:  the words are the chat's own, the ones the
        # note keeps of its title (every title this fleet writes is English), and the ones it wanted last.
        for title in ("", PL.PLACEHOLDER, "\u4fee\u590d\u767b\u5f55"):
            with self.subTest(title=title):
                shown = self.retired("s-0402")
                self.titles["s-0402"] = title
                done = self.repair("s-0402", Calls(self))
                self.assertEqual(done["repaired"], ["s-0402"])
                self.assertEqual(self.written[-1].title, shown)
        # A note that keeps no title of its own takes the words of the lettered title it wanted.
        shown = self.retired("s-0403", extra={"title": ""})
        self.titles["s-0403"] = ""
        done = self.repair("s-0403", Calls(self))
        self.assertEqual(done["repaired"], ["s-0403"])
        self.assertEqual(self.written[-1].title, shown)

    def test_a_chat_with_no_words_anywhere_carries_the_placeholder(self) -> None:
        self.retired("s-0404", extra={"title": "", "shown": "", "want": ""})
        self.titles["s-0404"] = ""
        done = self.repair("s-0404", Calls(self))
        self.assertEqual(done["repaired"], ["s-0404"])
        self.assertEqual(self.written[-1].title, "RR.3.S: " + PL.PLACEHOLDER)

    def test_a_title_that_already_carries_its_identity_is_left_alone(self) -> None:
        shown = self.retired("s-0405")
        self.titles["s-0405"] = shown
        before = self.note("s-0405")
        done = self.repair("s-0405", Calls(self))
        self.assertEqual(done["repaired"], [])
        self.assertEqual(done["asked"], [])
        self.assertEqual(self.written, [])
        self.assertEqual(self.note("s-0405"), before)
        self.assertEqual(self.titles["s-0405"], shown)

    def test_the_backfill_drain_restores_the_title_and_never_replays_the_chat(self) -> None:
        # The drain replays every closed note it lists (AFC-1009).  A retired chat is the one it must not:  the
        # replay would register it again.
        shown = self.retired("s-0406")
        self.titles["s-0406"] = self.WORDS
        calls = Calls(self)
        done = self.repair("s-0406", calls, backfill=True)
        self.assertEqual(done["repaired"], ["s-0406"])
        self.assertEqual(done["asked"], [])
        self.assertEqual(calls.ops(), [])
        self.assertEqual([request.title for request in self.written], [shown])
        self.assertEqual(self.note("s-0406")["state"], "closed")

    def test_a_closed_note_with_no_letter_history_is_not_restored(self) -> None:
        # Nothing is known of an identity to put back, so nothing is put back in its name:  the windowed pass
        # leaves the chat alone, and the drain replays it as it ever did.
        self.assertEqual(PL.retired_prefix({"state": "closed"}), "")
        self.assertEqual(PL.retired_prefix({"state": "closed", "labels": ["RR"]}), "")
        self.assertEqual(PL.retired_prefix({"state": "closed", "labels": ["RR"], "generation": 0}), "")
        self.write_note("s-0407", {"state": "closed", "platform": "faux", "session_id": "s-0407"})
        self.unlettered.append("s-0407")
        done = PL.repair_unlettered(
            self.spec, self.server_env(), "CODEX", "server", now=1000.0, transport=Calls(self)
        )
        self.assertEqual((done["asked"], done["repaired"]), ([], []))
        self.backfill.append("s-0407")
        done = PL.repair_unlettered(
            self.spec, self.server_env(), "CODEX", "server", now=1000.0, transport=Calls(self),
            force=True, backfill=True,
        )
        self.assertEqual(done["asked"], ["s-0407"])
        self.assertRegex(self.note("s-0407")["label"], PAIR)

    def test_the_identity_is_the_newest_letter_with_its_generation_and_host(self) -> None:
        note = {"state": "closed", "labels": ["BB", "AA"], "generation": 2, "location": "mac"}
        self.assertEqual(PL.retired_prefix(note), "BB.2.M: ")
        self.assertEqual(PL.retired_prefix(dict(note, location="server")), "BB.2.S: ")
        self.assertEqual(PL.retired_prefix(dict(note, labels=["not a letter", "AA"])), "AA.2.M: ")
        self.assertEqual(PL.retired_prefix(dict(note, labels=[])), "")
        self.assertEqual(PL.retired_prefix(dict(note, labels="BB")), "")  # a history that is not a list is none
        # A chat that holds a letter, one that ended for good, and a note another seat holds are another rule's.
        self.assertEqual(PL.retired_prefix(dict(note, state="open", label="BB")), "")
        self.assertEqual(PL.retired_prefix(dict(note, state="mismatch")), "")

    def test_a_writer_that_refuses_the_title_leaves_the_chat_alone(self) -> None:
        # The chat is not replayed either,  and the note keeps the pending stamp,  so a later pass tries again.
        def refusing(request: PL.TitleRequest) -> bool:
            self.written.append(request)
            return False

        self.spec = make_spec(
            platform="faux", source="faux-hook", display="Faux", title_writer=refusing,
            unlettered_sessions=lambda env: list(self.unlettered),
            backfill_sessions=lambda env: list(self.backfill),
            chat_payload=self.chat_payload,
            current_title=lambda data, env: str(data.get("title") or ""),
        )
        shown = self.retired("s-0408")
        self.titles["s-0408"] = self.WORDS
        calls = Calls(self)
        done = self.repair("s-0408", calls)
        self.assertEqual((done["repaired"], done["asked"]), ([], []))
        self.assertEqual(calls.ops(), [])
        self.assertEqual([request.title for request in self.written], [shown])
        note = self.note("s-0408")
        self.assertEqual((note["state"], note["label"]), ("closed", ""))
        self.assertTrue(note.get("pending"))
        self.assertEqual(note["want"], shown)

    def test_a_platform_with_no_title_writer_never_replays_a_retired_chat(self) -> None:
        # Nothing can be put back on the record the app shows, and the chat is still never registered again.
        self.spec = make_spec(
            platform="faux", source="faux-hook", display="Faux", title_writer=None,
            unlettered_sessions=lambda env: list(self.unlettered),
            backfill_sessions=lambda env: list(self.backfill),
            chat_payload=self.chat_payload,
            current_title=lambda data, env: str(data.get("title") or ""),
        )
        shown = self.retired("s-0409")
        self.titles["s-0409"] = self.WORDS
        calls = Calls(self)
        done = self.repair("s-0409", calls, backfill=True)
        self.assertEqual((done["repaired"], done["asked"]), ([], []))
        self.assertEqual(calls.ops(), [])
        self.assertEqual(self.titles["s-0409"], self.WORDS)
        self.assertEqual(self.note("s-0409")["shown"], shown)

    def test_a_retired_chat_that_prompts_again_takes_a_letter_once_more(self) -> None:
        # A restored title is history, not a registration:  a chat that is alive after all asks the assigner again
        # on its next prompt, and its title takes the new letter over the same words.
        self.retired("s-0410")
        self.titles["s-0410"] = self.WORDS
        calls = Calls(self)
        self.repair("s-0410", calls)
        self.assertEqual(self.titles["s-0410"], "RR.3.S: " + self.WORDS)
        PL.hook(self.spec, self.server_env(), io.StringIO(json.dumps(
            {"hook_event_name": "UserPromptSubmit", "session_id": "s-0410", "prompt": "go on"})), io.StringIO(),
            now=1060.0, platform="linux", transport=calls)
        note = self.note("s-0410")
        self.assertTrue(PL.lettered(note))
        self.assertNotIn("gone_at", note)
        self.assertEqual(self.titles["s-0410"], lead(note["label"]) + self.WORDS)
        self.assertEqual(calls.ops()[0], "register")
        self.assertIn("RR", note["labels"])  # the letter it held is still in its history


class GoneReportTests(Base):
    """Chats that are gone for good (a platform's app archived them) release their letters:  a chat's start reports
    them to the assigner in one `report-gone` call per host and platform, at most once a window, and nothing it does
    can fail the start.  The platform here is a made-up row of the table whose adapter names its gone chats, so nothing
    in the report is one seat's."""

    def setUp(self) -> None:
        super().setUp()
        self.gone: set[str] = set()
        self.asked: list[frozenset[str]] = []

        def gone_sessions(env, session_ids):
            self.asked.append(frozenset(session_ids))
            return self.gone

        self.spec = make_spec(platform="faux", source="faux-hook", display="Faux", gone_sessions=gone_sessions)
        patch = mock.patch.dict(PL.SPECS, {"faux": self.spec})
        patch.start()
        self.addCleanup(patch.stop)
        self.t0 = time.time() - 5 * 3600  # every time below is in the past, as a note's stamps are
        self.window = PL.GONE_REPORT_SECONDS
        # These tests report rows moments after they were registered.  The assigner keeps a row its chat touched
        # lately, so that rule is turned off here;  the tests of the rule itself turn it back on.
        self.fake.service.gone_report_live_minutes = 0

    def start(self, sid: str, at: float, *, spec=None, transport=None, source: str = "startup", **flags) -> dict:
        out, err = io.StringIO(), io.StringIO()
        flags.setdefault("platform", "darwin")
        code = PL.hook(spec or self.spec, self.env(), io.StringIO(json.dumps(
            {"hook_event_name": "SessionStart", "session_id": sid, "source": source})), out, now=at,
            transport=transport, stderr=err, **flags)
        self.assertEqual((code, err.getvalue()), (0, ""))  # nothing the report does is even an error line
        return json.loads(out.getvalue())["hookSpecificOutput"] if out.getvalue().strip() else {}

    def prompt(self, sid: str, at: float, text: str = "go on") -> dict:
        out = io.StringIO()
        PL.hook(self.spec, self.env(), io.StringIO(json.dumps(
            {"hook_event_name": "UserPromptSubmit", "session_id": sid, "prompt": text})), out, now=at,
            platform="darwin")
        return json.loads(out.getvalue())["hookSpecificOutput"] if out.getvalue().strip() else {}

    def note(self, sid: str) -> dict:
        with open(os.path.join(self.state, "CODEX", "letters", sid + ".json")) as fh:
            return json.load(fh)

    def row_state(self, sid: str, location: str = "mac") -> str:
        return self.lookup(sid, location, platform="faux")["state"]

    def stamp(self) -> dict:
        with open(PL.gone_stamp_path(self.env(), "CODEX", "faux", "mac")) as fh:
            return json.load(fh)

    @contextmanager
    def reports(self):
        """The body of every report-gone request the client makes while this is open."""
        seen: list[dict] = []
        real = registry_api._open

        def capture(request, timeout):
            if request.full_url.endswith("/report-gone"):
                seen.append(json.loads(request.data.decode("utf-8")))
            return real(request, timeout)

        with mock.patch.object(registry_api, "_open", capture):
            yield seen

    def test_the_gone_report_honours_the_platforms_own_deadline(self) -> None:
        spec = make_spec(platform="faux", source="faux-hook", display="Faux", call_timeout=2)
        self.start("s-0001", self.t0, spec=spec)  # register before enabling gone reporting
        spec = make_spec(
            platform="faux", source="faux-hook", display="Faux",
            gone_sessions=lambda env, sids: {"s-0001"}, call_timeout=2,
        )
        seen: list[int] = []
        real = registry_api._open

        def capture(request, timeout):
            if request.full_url.endswith("/report-gone"):
                seen.append(timeout)
            return real(request, timeout)

        with mock.patch.object(registry_api, "_open", capture):
            self.start("s-0002", self.t0 + 1, spec=spec)
        self.assertEqual(seen, [2])
        self.assertEqual(self.row_state("s-0001"), "closed")
        self.assertEqual(self.row_state("s-0002"), "active")

    def test_a_start_reports_this_hosts_gone_chats_in_one_call(self) -> None:
        for sid in ("s-0001", "s-0002", "s-0003"):
            self.start(sid, self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        # A fourth live row with no local note keeps the normal half-share guard from
        # refusing the two archived sessions in the pre-registration report.
        self.registry("register", "--platform", "faux", "--location", "mac", "--session-id", "s-0000",
                      "--seat", "CODEX", "--source", "faux-hook")
        self.gone = {"s-0001", "s-0002"}
        with self.reports() as sent:
            out = self.start("s-0004", self.t0 + self.window + 1)
        self.assertEqual(sent, [{"platform": "faux", "verified_host": "mac", "profile_scope": "default",
                                 "native_session_ids": ["s-0001", "s-0002"]}])
        self.assertEqual(self.asked[-1], frozenset({"s-0001", "s-0002", "s-0003"}))
        self.assertEqual([self.row_state(sid) for sid in ("s-0001", "s-0002", "s-0003", "s-0004")],
                         ["closed", "closed", "active", "active"])
        self.assertEqual(out["sessionTitle"], "%sNew Chat" % PL.note_prefix(self.note("s-0004")))
        for sid in ("s-0001", "s-0002"):
            note = self.note(sid)
            self.assertEqual((note["state"], note["gone_at"], note["touched_at"]),
                             ("closed", self.t0 + self.window + 1, 0))
            self.assertEqual(note["label"], "")
        self.assertNotIn("gone_at", self.note("s-0003"))
        self.assertEqual(self.stamp(), {"at": self.t0 + self.window + 1})

    def test_a_start_forces_a_bounded_report_inside_the_window(self) -> None:
        self.start("s-0001", self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.start("s-0002", self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.registry("register", "--platform", "faux", "--location", "mac", "--session-id", "s-0000",
                      "--seat", "CODEX", "--source", "faux-hook")
        self.gone = {"s-0001"}
        with self.reports() as sent:
            self.start("s-0003", self.t0 + self.window - 5)
            self.assertEqual([body["native_session_ids"] for body in sent], [["s-0001"]])
            self.assertEqual(self.row_state("s-0001"), "closed")
            self.gone = {"s-0002"}
            self.start("s-0004", self.t0 + self.window + 1)
            self.assertEqual([body["native_session_ids"] for body in sent], [["s-0001"], ["s-0002"]])
            self.assertEqual(self.row_state("s-0002"), "closed")

    def test_nothing_gone_makes_no_call_and_still_stamps_the_window(self) -> None:
        self.start("s-0001", self.t0)
        with self.reports() as sent:
            self.start("s-0002", self.t0 + self.window + 1)
            self.start("s-0003", self.t0 + self.window + 2)
        self.assertEqual(sent, [])
        # The adapter is asked about every lettered chat of this host and names none of them:  nothing is reported.
        self.assertEqual(self.asked, [frozenset({"s-0001"}), frozenset({"s-0001", "s-0002"})])
        self.assertEqual(self.stamp(), {"at": self.t0 + self.window + 2})

    def test_only_this_hosts_own_lettered_chats_of_the_platform_are_candidates(self) -> None:
        self.start("s-0001", self.t0)
        self.start("c-0001", self.t0, spec=make_spec())  # another platform's chat, in the same seat's notes
        self.start("s-0002", self.t0, platform="linux", location_flag="server")  # registered at another location
        self.start("s-0003", self.t0, transport=Calls(self, fail=TimeoutError("down")))  # holds no letter
        ending = make_spec(platform="faux", source="faux-hook", display="Faux")  # every end closes
        self.start("s-0004", self.t0, spec=ending)
        PL.hook(ending, self.env(), io.StringIO(json.dumps(
            {"hook_event_name": "SessionEnd", "session_id": "s-0004", "reason": "logout"})), io.StringIO(),
            now=self.t0 + 1, platform="darwin")
        self.assertEqual(self.note("s-0004")["state"], "closed")
        self.start("s-0005", self.t0)
        self.prompt("s-0005", self.t0 + self.window - 600)  # its hook ran ten minutes before the hour was up
        # The adapter names one of the chats it was asked about, and more:  only what was asked counts.
        self.gone = {"s-0001", "s-0002", "s-0003", "s-0004", "c-0001", "s-9999"}
        with self.reports() as sent:
            self.start("s-0009", self.t0 + self.window + 1)
        # The adapter is asked about every lettered chat of this host and platform:  s-0003 holds no letter,
        # s-0004 ended, s-0002 is at another location and c-0001 belongs to another platform.
        self.assertEqual(self.asked[-1], frozenset({"s-0001", "s-0005"}))
        # Only the chats the adapter names are gone for good, and the assigner closes their rows.
        self.assertEqual([body["native_session_ids"] for body in sent], [["s-0001"]])
        self.assertEqual(self.row_state("s-0001"), "closed")
        self.assertEqual(self.note("s-0001")["label"], "")  # and the retired chat holds no letter
        self.assertEqual(self.row_state("s-0005"), "active")  # a candidate the adapter did not name is left alone
        self.assertNotEqual(self.note("s-0005")["label"], "")
        self.assertEqual(self.row_state("s-0002", "server"), "active")
        self.assertEqual(self.lookup("c-0001", "mac")["state"], "active")

    def test_a_chat_archived_days_after_its_last_hook_event_is_still_reported(self) -> None:
        # A chat is usually archived well after its last prompt, and the host may see no start for days after that.
        quiet_spec = make_spec(platform="faux", source="faux-hook", display="Faux")
        self.start("s-0001", self.t0 - 30 * 86400, spec=quiet_spec)
        self.start("s-0002", self.t0 - 3 * 86400, spec=quiet_spec)
        self.start("s-0003", self.t0, spec=quiet_spec)
        self.registry("register", "--platform", "faux", "--location", "mac", "--session-id", "s-0000",
                      "--seat", "CODEX", "--source", "faux-hook")
        self.gone = {"s-0001", "s-0002"}
        with self.reports() as sent:
            self.start("s-0004", self.t0 + self.window + 1)
        # The adapter is asked about every lettered chat of this host, the chat that just started among them.
        self.assertEqual(self.asked[-1], frozenset({"s-0001", "s-0002", "s-0003"}))
        self.assertEqual([body["native_session_ids"] for body in sent], [["s-0001", "s-0002"]])  # longest quiet first
        self.assertEqual([self.row_state(sid) for sid in ("s-0001", "s-0002", "s-0003")],
                         ["closed", "closed", "active"])

    def test_the_scan_is_bounded_by_count_and_never_by_how_long_a_chat_has_been_quiet(self) -> None:
        for n in range(1, 6):
            self.start("s-%04d" % n, self.t0 - n * 86400)
        self.start("s-0006", self.t0)
        now = self.t0 + self.window + 1
        every = PL.quiet_chats(self.env(), "CODEX", "faux", "mac", now)
        self.assertEqual(sorted(every), ["s-%04d" % n for n in range(1, 7)])
        with mock.patch.object(PL, "GONE_REPORT_IDS", 2):  # the most recently quiet chats are the ones kept
            self.assertEqual(sorted(PL.quiet_chats(self.env(), "CODEX", "faux", "mac", now)), ["s-0001", "s-0006"])
        with mock.patch.object(PL, "GONE_SCAN_NOTES", 1):  # and only the newest note files are read at all
            self.assertEqual(len(PL.quiet_chats(self.env(), "CODEX", "faux", "mac", now)), 1)
        # A chat that was reported is not a candidate again, so a long-kept note costs nothing after its report.
        self.gone = {"s-0005"}
        self.start("s-0007", now)
        self.assertNotIn("s-0005", PL.quiet_chats(self.env(), "CODEX", "faux", "mac", now + 10))

    def test_an_idle_chat_the_platform_does_not_name_is_not_reported_and_keeps_its_letter(self) -> None:
        # An idle chat is not gone (owner ruling AFC-1018, December 17, 2026:  "idle chat should just keep its
        # existing letter pair and generation for all platforms").  A platform that fires no hook while a chat is
        # at work (ZCode inside one long turn) has chats that look idle for hours.  Idle is no evidence:  the
        # platform does not say these chats are archived, so a start's report names neither, neither note is
        # retired, and each keeps the lettered title it last showed.
        self.start("s-0050", self.t0 - 7200)
        self.start("s-0051", self.t0 - 30 * 86400)
        idle = ("s-0050", "s-0051")
        before = {sid: self.note(sid) for sid in idle}
        self.gone = set()
        with self.reports() as sent:
            self.start("s-0052", self.t0 + self.window + 1)
        self.assertEqual(sent, [])
        self.assertTrue(set(idle) <= self.asked[-1])  # the adapter was asked, and named nothing
        for sid in idle:
            self.assertEqual(self.note(sid), before[sid])  # the note is left exactly as it was
            self.assertEqual(self.row_state(sid), "active")
            self.assertTrue(PL.lettered(self.note(sid)))
            self.assertEqual(self.note(sid)["shown"], before[sid]["shown"])  # the lettered title it last showed

    def test_an_archived_chat_is_gone_whatever_its_quiet_time(self) -> None:
        # The platform's own word that a chat is archived is positive evidence, and it is the only evidence there
        # is:  a chat archived a minute after its hook ran is gone all the same, and a quiet time never is.
        self.spec = make_spec(
            platform="faux", source="faux-hook", display="Faux", gone_sessions=lambda env, sids: set(sids),
        )
        self.start("s-0055", self.t0 - 60)  # idle for a minute only
        gone = PL.gone_chats(self.spec, self.env(), "CODEX", "mac", self.t0)
        self.assertEqual([row["session_id"] for row in gone], ["s-0055"])

    def test_a_refused_report_changes_no_note_and_the_next_one_names_what_the_assigner_allows(self) -> None:
        for sid in ("s-0001", "s-0002", "s-0003", "s-0004"):
            self.start(sid, self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.gone = {"s-0001", "s-0002", "s-0003"}
        before = {sid: self.note(sid) for sid in self.gone}
        with self.reports() as sent:
            out = self.start("s-0005", self.t0 + self.window + 1)  # 3 of the host's 5 live rows:  over the share
        self.assertEqual(sent[0]["native_session_ids"], ["s-0001", "s-0002", "s-0003"])
        self.assertEqual(out["sessionTitle"], "%sNew Chat" % PL.note_prefix(self.note("s-0005")))
        for sid in sorted(self.gone):
            self.assertEqual(self.row_state(sid), "active", sid)
            self.assertEqual(self.note(sid), before[sid], sid)
        self.assertEqual(self.stamp(), {"at": self.t0 + self.window + 1, "allowed": 2})
        with self.reports() as sent:
            self.start("s-0006", self.t0 + self.window + 60)  # every non-compact start forces a bounded retry
            self.assertEqual([body["native_session_ids"] for body in sent], [["s-0001", "s-0002"]])
            self.start("s-0007", self.t0 + 2 * self.window + 2)
        self.assertEqual([body["native_session_ids"] for body in sent], [["s-0001", "s-0002"], ["s-0003"]])
        self.assertEqual([self.row_state(sid) for sid in ("s-0001", "s-0002", "s-0003")],
                         ["closed", "closed", "closed"])
        self.assertEqual(self.stamp(), {"at": self.t0 + 2 * self.window + 2})

    def test_noncompact_start_forces_gone_report_before_registration(self) -> None:
        self.start("s-0001", self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.gone = {"s-0001"}
        calls = Calls(self)
        out = self.start("s-0002", self.t0 + 10, transport=calls)
        self.assertEqual(calls.ops(), ["report-gone", "register"])
        self.assertEqual(self.row_state("s-0001"), "closed")
        self.assertRegex(out["sessionTitle"], r"^[A-Z]{2}\.1\.M: New Chat$")

    def test_retirement_keeps_the_generation_qualified_prefix(self) -> None:
        # The title is not written when a chat is retired (owner ruling AFC-1018, December 17, 2026:  "we don't need
        # ever strip now that we have generation number in there"):  the generation in the prefix is never issued
        # twice,  so the chat that takes the letter later never shows the same identity.
        written: list[PL.TitleRequest] = []

        def writer(request: PL.TitleRequest) -> bool:
            written.append(request)
            return True

        self.spec = make_spec(platform="faux", source="faux-hook", display="Faux", title_writer=writer)
        chat = PL.Chat(self.spec, self.env(), "mac", "s-retire", now=self.t0, transport=Calls(self), seat="CODEX")
        note = {"state": "open", "label": "AA", "generation": 4, "labels": ["AA"], "title": "Fix Login",
                "shown": "AA.4: Fix Login", "want": "AA.4: Fix Login", "pending": True}
        chat.write(note)
        retired = PL._retire(chat, note, self.t0 + 1)
        self.assertEqual(written, [])  # nothing is asked of the platform's writer
        self.assertEqual(retired["label"], "")  # the letter itself is released
        self.assertEqual(retired["state"], "closed")
        self.assertEqual(retired["labels"], ["AA"])  # the history of the letters it held is kept
        self.assertEqual(retired["generation"], 4)  # and the generation it showed
        self.assertEqual(retired["gone_at"], self.t0 + 1)
        self.assertEqual((retired["shown"], retired["want"]), ("AA.4: Fix Login", "AA.4: Fix Login"))
        self.assertFalse(retired["pending"])  # a pending write would be the lettered title:  nothing is pending
        self.assertNotIn("title_pending", retired)

    def test_retirement_keeps_the_qualified_prefix_without_a_label_history(self) -> None:
        """A note that lost its label history still releases its letter, and the title keeps the prefix it shows."""
        self.spec = make_spec(platform="faux", source="faux-hook", display="Faux", title_writer=lambda request: True)
        chat = PL.Chat(self.spec, self.env(), "mac", "s-retire", now=self.t0, transport=Calls(self), seat="CODEX")
        note = {"state": "open", "label": "AA", "generation": 4, "labels": [], "title": "Fix Login",
                "shown": "AA.4: Fix Login"}
        chat.write(note)
        retired = PL._retire(chat, note, self.t0 + 1)
        self.assertEqual(retired["label"], "")
        self.assertEqual(retired["labels"], ["AA"])  # the letter it held goes into the history
        self.assertEqual(retired["shown"], "AA.4: Fix Login")

    def test_a_start_still_succeeds_when_the_report_fails(self) -> None:
        self.start("s-0001", self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.gone = {"s-0001"}
        calls = Calls(self)

        def broken(argv):
            if argv[0] == "report-gone":
                raise RuntimeError("the report blew up")
            return calls(argv)

        out = self.start("s-0002", self.t0 + self.window + 1, transport=broken)
        self.assertEqual(out["sessionTitle"], "%sNew Chat" % PL.note_prefix(self.note("s-0002")))
        self.assertIn('"@**Faux** %s"' % self.note("s-0002")["label"], out["additionalContext"])
        self.assertEqual(self.row_state("s-0001"), "active")
        self.assertNotIn("gone_at", self.note("s-0001"))
        # The next non-compact start forces another attempt; this test's later start still sees nothing to close.
        with self.reports() as sent:
            self.start("s-0003", self.t0 + self.window + 30)
            self.assertEqual([body["native_session_ids"] for body in sent], [["s-0001"]])
            self.start("s-0004", self.t0 + 2 * self.window + 2)
        self.assertEqual([body["native_session_ids"] for body in sent], [["s-0001"]])

    def test_nothing_an_adapter_or_the_assigner_does_fails_a_start(self) -> None:
        def raises(env, session_ids):
            raise OSError("the app's store went away")

        answers = (raises, lambda env, ids: None, lambda env, ids: 7, lambda env, ids: [7, None, {"a": 1}])
        for n, accessor in enumerate(answers):
            with self.subTest(n=n):
                spec = make_spec(platform="faux", source="faux-hook", display="Faux", gone_sessions=accessor)
                self.start("a-%04d" % n, self.t0 + n * (self.window + 10), spec=spec)
                with self.reports() as sent:
                    out = self.start("b-%04d" % n, self.t0 + n * (self.window + 10) + self.window + 5, spec=spec)
                self.assertRegex(out["sessionTitle"], r"^[A-Z]{2}\.1\.M: New Chat$")
                self.assertEqual(sent, [])
        # The assigner is unreachable:  the chat is a "??" chat, and the report is one more failed call.
        self.gone = {"a-0000"}
        down = Calls(self, fail=TimeoutError("down"))
        out = self.start("s-0009", self.t0 + 4 * self.window, transport=down)
        self.assertEqual(out["sessionTitle"], "??: New Chat")
        self.assertEqual([call[0] for call in down.calls], ["report-gone", "register"])
        # A state folder that cannot hold the stamp sends nothing at all:  with no stamp there is no throttle.
        with mock.patch.object(PL, "_save_json", return_value=False), self.reports() as sent:
            self.start("s-0010", self.t0 + 4 * self.window + 2 * self.window)
        self.assertEqual(sent, [])

    def test_a_compact_start_and_a_platform_with_no_accessor_report_nothing(self) -> None:
        self.start("s-0001", self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.gone = {"s-0001"}
        with self.reports() as sent:
            self.start("s-0001", self.t0 + self.window + 1, source="compact")
            self.start("c-0001", self.t0 + self.window + 2, spec=make_spec())
        self.assertEqual(sent, [])
        # The adapter was asked about the lettered chats of this host, but a compact start reports nothing and a
        # platform with no accessor names no gone chats at all.
        self.assertEqual(self.asked, [])  # no candidate report on seed; compact start asks nothing
        self.assertFalse(os.path.exists(PL.gone_stamp_path(self.env(), "CODEX", "codex", "mac")))
        self.assertIsNone(make_spec().gone_sessions)  # no platform reports gone chats unless its adapter says how

    def test_a_chat_the_assigner_keeps_because_it_is_in_use_is_not_marked_and_is_offered_again(self) -> None:
        self.fake.service.gone_report_live_minutes = 45  # the assigner's own rule
        for sid in ("s-0001", "s-0002", "s-0003"):
            self.start(sid, self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.set_seen("s-0002", "2026-01-01T00:00:00.000Z")  # its hook has been quiet;  s-0001's ran a moment ago
        self.gone = {"s-0001", "s-0002"}
        with self.reports() as sent:
            self.start("s-0004", self.t0 + self.window + 1)
            self.assertEqual(sent[-1]["native_session_ids"], ["s-0001", "s-0002"])
            self.assertEqual((self.row_state("s-0001"), self.row_state("s-0002")), ("active", "closed"))
            self.assertNotIn("gone_at", self.note("s-0001"))  # in use:  not marked, so it is offered again
            self.assertIn("gone_at", self.note("s-0002"))
            self.start("s-0005", self.t0 + 2 * self.window + 2)
            self.assertEqual(sent[-1]["native_session_ids"], ["s-0001"])
            self.assertEqual(self.row_state("s-0001"), "active")
            self.set_seen("s-0001", "2026-01-01T00:00:00.000Z")
            self.start("s-0006", self.t0 + 3 * self.window + 3)
        self.assertEqual(self.row_state("s-0001"), "closed")
        self.assertIn("gone_at", self.note("s-0001"))
        # The verb says which chats the assigner kept.
        self.start("s-0007", self.t0 + 3 * self.window + 4)
        self.gone = {"s-0003"}
        code, out = self.verb("--platform", "faux", "--apply", at=self.t0 + 5 * self.window)
        self.assertEqual(code, 0, out)
        self.assertEqual(out.splitlines(), ["in use, kept Faux %s (s-0003, mac)" % self.note("s-0003")["label"],
                                            "Faux gone report, mac:  1 gone, 0 closed now, 1 kept (in use)"])
        # An assigner from before the rule names no kept chats:  every chat it answered for is marked, as before.
        code, answer = self.registry("report-gone", "--platform", "faux", "--location", "mac", "--gone=[]")
        self.assertEqual((code, answer), (0, {"ok": True, "gone": [], "count": 0}))
        with mock.patch.object(PL, "_call_api", return_value={"closed": [], "count": 0, "live": 3}):
            code, answer = self.registry("report-gone", "--platform", "faux", "--location", "mac",
                                         "--gone=" + json.dumps(["s-0003"]))
        self.assertEqual((code, answer["kept"]), (0, []))

    def test_a_chat_reported_gone_that_prompts_again_registers_again(self) -> None:
        self.start("s-0001", self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.start("s-0002", self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.gone = {"s-0001"}
        self.start("s-0003", self.t0 + self.window + 1)
        self.assertEqual(self.row_state("s-0001"), "closed")
        out = self.prompt("s-0001", self.t0 + self.window + 20, "fix login")  # alive after all
        note = self.note("s-0001")
        self.assertEqual((self.row_state("s-0001"), note["state"]), ("active", "open"))
        self.assertNotIn("gone_at", note)
        self.assertEqual(out["sessionTitle"], "%sFix Login" % PL.note_prefix(note))
        self.assertIn('"@**Faux** %s"' % note["label"], out["additionalContext"])  # told how it is addressed now

    # ---- `platform-letter gone`:  what would be reported, and `--apply` to report it now ----

    def verb(self, *argv: str, at: float | None = None, platform: str = "darwin") -> tuple[int, str]:
        out = io.StringIO()
        code = PL.gone_main(list(argv), self.env(), out, now=at, platform=platform)
        return code, out.getvalue()

    def test_the_dry_run_names_each_chat_by_letter_and_eight_characters_and_sends_nothing(self) -> None:
        long_id = "0123456789abcdef-long-session-id"
        self.start(long_id, self.t0)
        self.start("s-0002", self.t0)
        self.prompt(long_id, self.t0 + 1, "a secret title for this chat")
        label = self.note(long_id)["label"]
        self.gone = {long_id}
        stamp = self.stamp()
        with self.reports() as sent:
            code, out = self.verb("--platform", "faux", at=self.t0 + self.window + 5)
        self.assertEqual(code, 0, out)
        self.assertEqual(out.splitlines(), [
            "would report Faux %s (01234567, mac)" % label,
            "Faux gone report, mac:  1 gone  (dry run:  nothing sent;  --apply reports them now)",
        ])
        self.assertNotIn("Secret", out)
        self.assertEqual(sent, [])
        self.assertEqual(self.stamp(), stamp)  # a look is not a report:  the hooks' window is as it was
        self.assertEqual(self.row_state(long_id), "active")

    def test_apply_reports_now_whatever_the_stamp_says(self) -> None:
        self.start("s-0001", self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.start("s-0002", self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.start("s-0003", self.t0 + self.window + 1)  # the hooks' report for this window is spent
        self.gone = {"s-0001"}
        label = self.note("s-0001")["label"]
        with self.reports() as sent:
            code, out = self.verb("--platform", "faux", "--apply", at=self.t0 + self.window + 30)
            self.assertEqual(code, 0, out)
            self.assertEqual(out.splitlines(), ["reported Faux %s (s-0001, mac)" % label,
                                                "Faux gone report, mac:  1 gone, 1 closed now, 0 kept (in use)"])
            self.assertEqual(self.row_state("s-0001"), "closed")
            code, out = self.verb("--platform", "faux", "--apply", at=self.t0 + self.window + 40)
            self.assertEqual((code, out), (0, "Faux gone report, mac:  0 gone, 0 closed now, 0 kept (in use)\n"))
        self.assertEqual(len(sent), 1)

    def test_a_chat_the_assigner_closed_already_is_not_named_twice(self) -> None:
        self.start("s-0001", self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.start("s-0002", self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        code, answer = self.registry("close", "--platform", "faux", "--location", "mac", "--session-id", "s-0001")
        self.assertEqual(code, 0, answer)
        self.gone = {"s-0001"}
        label = self.note("s-0001")["label"]  # the letter the chat held, read before the report retires it
        code, out = self.verb("--platform", "faux", "--apply", at=self.t0 + self.window + 5)
        self.assertEqual(code, 0, out)
        self.assertIn("not open Faux %s (s-0001, mac)" % label, out)
        self.assertIn("1 gone, 0 closed now", out)
        # The report retires the chat locally:  its note holds no letter any more.
        self.assertEqual(self.note("s-0001")["label"], "")
        self.assertEqual(self.verb("--platform", "faux", at=self.t0 + self.window + 9)[1].splitlines()[0],
                         "Faux gone report, mac:  0 gone  (dry run:  nothing sent;  --apply reports them now)")

    def test_a_refused_or_failed_apply_says_so(self) -> None:
        self.fake.service.gone_report_max_share = 0.5
        for sid in ("s-0001", "s-0002", "s-0003"):
            self.start(sid, self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.gone = {"s-0001", "s-0002", "s-0003"}
        code, out = self.verb("--platform", "faux", "--apply", at=self.t0 + self.window + 5)
        self.assertEqual(code, 1, out)
        # Only the assigner's allow-listed fields are said (its code), never its message.
        self.assertIn("Faux gone report, mac:  3 gone, not reported:  the assigner did not take it (code gone_share_exceeded)", out)
        self.assertNotIn("live rows", out)
        self.assertEqual(self.row_state("s-0001"), "active")
        broken = make_spec(platform="faux", source="faux-hook", display="Faux",
                           gone_sessions=mock.Mock(side_effect=OSError("gone")))
        with mock.patch.dict(PL.SPECS, {"faux": broken}):
            for argv in (["--platform", "faux"], ["--platform", "faux", "--apply"]):
                code, out = self.verb(*argv, at=self.t0 + 2 * self.window + 9)
                self.assertEqual((code, out), (1, "Faux gone report, mac:  could not read this host's chats (OSError)\n"))

    def test_a_hostile_error_body_reaches_neither_the_returned_dict_nor_the_apply_output(self) -> None:
        hostile = "ghp_" + "A1b2C3d4" * 5  # a token-shaped string, built here
        self.assertTrue(PL.secretscan.scan(hostile))
        bodies = (
            {"error": "boom " + hostile, "code": "http_500"},
            {"error": hostile, "code": hostile},
            {"error": {"nested": hostile}, "code": ["x"], "status": "500 " + hostile},
            {"error": hostile, "status": 503, "code": "unavailable"},
            {"error": hostile, "status": 99999, "code": "Bad Code " + hostile},
            {"error": hostile, "status": True, "code": "x" * 80},
        )
        for n, body in enumerate(bodies):
            sid = "s-%04d" % n
            self.start(sid, self.t0)
            self.gone = {sid}
            window = self.t0 + (n + 1) * (self.window + 5)

            def hostile_transport(argv, body=body):
                return dict(body)

            out = io.StringIO()
            code = PL.gone_main(["--platform", "faux", "--apply"], self.env(), out, now=window, platform="darwin",
                                transport=hostile_transport)
            self.assertEqual(code, 1, out.getvalue())
            self.assertFalse(hostile in out.getvalue() or PL.secretscan.scan(out.getvalue()), body)
            self.assertIn("not reported:  the assigner did not take it", out.getvalue())
            # The library's own report call says the same, in the dict it returns.
            spec = PL.load_spec("faux")
            answer = PL.report_gone(spec, self.env(), "CODEX", "mac", now=window + 1, transport=hostile_transport, force=True)
            self.assertNotIn(hostile, json.dumps(answer), body)
            self.assertRegex(answer["error"], r"^the assigner did not take it( \((status [1-5]\d\d)?(, )?(code [a-z][a-z0-9_]{0,40})?\))?$")
            self.gone = set()
        # The allow-listed fields are said when they have the shape:  a status and a code.
        self.assertEqual(PL.gone_error({"error": hostile, "status": 503, "code": "unavailable"}),
                         "the assigner did not take it (status 503, code unavailable)")
        self.assertEqual(PL.gone_error({"error": hostile}), "the assigner did not take it")

    def test_a_report_answer_is_typed_before_it_is_used(self) -> None:
        self.start("s-0001", self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.start("s-0002", self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.registry("register", "--platform", "faux", "--location", "mac", "--session-id", "s-0000",
                      "--seat", "CODEX", "--source", "faux-hook")
        self.gone = {"s-0001", "s-0002"}
        # `gone` as a string would be read a character at a time:  it is no list, so it names no chat.
        answer = {"gone": "s-0001s-0002", "kept": {"s-0002": 1}, "closed": []}
        spec = PL.load_spec("faux")
        done = PL.report_gone(spec, self.env(), "CODEX", "mac", now=self.t0 + self.window + 5,
                              transport=lambda argv: dict(answer), force=True)
        self.assertEqual((done["closed"], done["kept"]), ([], []))
        # The registry side's own answer drops what is not a string id with a letter-shaped letter.
        args = types.SimpleNamespace(gone='["s-0001"]', platform="faux", location="mac")
        with mock.patch.object(PL, "_call_api", return_value={"closed": [{"native_session_id": "s-0001", "label": {"a": 1}},
                                                                          {"native_session_id": 7, "label": "AA"}, "x"],
                                                              "kept": "s-0002"}):
            got = PL._report_gone_api(self.env(), args)
        self.assertEqual((got["labels"], got["kept"]), ({"s-0001": ""}, []))

    def test_the_verb_checks_its_arguments(self) -> None:
        code, out = self.verb("--platform", "codex")
        self.assertEqual((code, out), (2, "gone report:  the codex adapter names no gone chats\n"))
        code, out = self.verb("--platform", "nosuch")
        self.assertEqual((code, out), (2, "gone report:  no adapter for the platform 'nosuch'\n"))
        for bad in (["--bogus"], ["--platform"], ["--apply", "extra"], ["--platform", "../x"]):
            self.assertEqual(self.verb(*bad)[0], 2, bad)
        # A host that is not the Mac must say where it is, as its hooks do.
        code, out = self.verb("--platform", "faux", platform="linux")
        self.assertEqual(code, 2)
        self.assertIn("fleet location is not stated", out)
        code, out = self.verb("--platform", "faux", "--location", "server", platform="linux")
        self.assertEqual((code, out.splitlines()[-1].split("  (")[0]), (0, "Faux gone report, server:  0 gone"))

    def test_without_a_platform_every_platform_that_names_its_gone_chats_is_shown(self) -> None:
        self.start("s-0001", self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.start("s-0002", self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        self.gone = {"s-0001"}
        label = self.note("s-0001")["label"]
        out = io.StringIO()
        # Through the entry point, under both names:  `sweep-archived` is what the verb was called before.
        for name in ("gone", "sweep-archived"):
            out = io.StringIO()
            self.assertEqual(PL.main([name, "--location", "mac"], env=self.env(), stdout=out, stderr=out), 0)
            self.assertIn("would report Faux %s (s-0001, mac)" % label, out.getvalue())
        shown = {line.split(" gone report, ")[0] for line in out.getvalue().splitlines() if " gone report, " in line}
        self.assertIn("Faux", shown)
        self.assertNotIn("Codex", shown)
        for name in PL.adapter_platforms():
            spec = PL.load_spec(name)
            if spec is not None:
                names = spec.gone_sessions is not None or spec.gone_elsewhere is not None
                self.assertEqual(spec.display in shown, names, name)
        self.assertIn("gone [--platform P] [--location L] [--apply]", PL.USAGE)

    # ---- the registry side's `report-gone` op ----

    def test_the_registry_side_reports_gone_chats_in_one_api_call(self) -> None:
        self.fake.service.gone_report_max_share = 0.5
        for sid in ("s-0001", "s-0002", "s-0003", "s-0004"):
            self.start(sid, self.t0, spec=make_spec(platform="faux", source="faux-hook", display="Faux"))
        argv = ["report-gone", "--platform", "faux", "--location", "mac"]
        with self.reports() as sent:
            code, answer = self.registry(*argv, "--gone=" + json.dumps(["s-0001", "s-0001", "s-7777"]))
        self.assertEqual((code, answer), (0, {"ok": True, "gone": ["s-0001"], "count": 1, "kept": [],
                                              "labels": {"s-0001": self.note("s-0001")["label"]}}))
        self.assertEqual(sent, [{"platform": "faux", "verified_host": "mac", "profile_scope": "default",
                                 "native_session_ids": ["s-0001", "s-7777"]}])
        self.assertEqual(self.row_state("s-0001"), "closed")
        with self.reports() as sent:
            # An empty list makes no call, and a list that is not session ids is refused whole, before any call.
            self.assertEqual(self.registry(*argv), (0, {"ok": True, "gone": [], "count": 0}))
            for bad in ("{}", "not json", '["s-0002", 7]', '["s-0002", "../x"]', '"s-0002"',
                        json.dumps(["s-%04d" % n for n in range(PL.GONE_REPORT_IDS + 1)])):
                code, answer = self.registry(*argv, "--gone=" + bad)
                self.assertEqual(code, 5, bad[:40])
                self.assertIn("error", answer)
        self.assertEqual(sent, [])
        self.assertEqual(self.row_state("s-0002"), "active")
        # The argument is bounded before it is parsed, and nested or non-list shapes are refused by field, never echoed.
        hostile = "ids-" + "q" * 20
        cases = {
            "an oversized argument": '["s-0002", "%s"]' % ("x" * (PL.GONE_JSON_BYTES + 1)),
            "a deeply nested list": "[" * 100000 + "]" * 100000,
            "a nested entry": json.dumps(["s-0002", [hostile]]),
            "an object entry": json.dumps(["s-0002", {hostile: 1}]),
            "an object": json.dumps({hostile: ["s-0002"]}),
            "a null entry": '["s-0002", null]',
            "too many repeats": json.dumps(["s-0002"] * (PL.GONE_REPORT_IDS + 1)),
        }
        for name, bad in cases.items():
            with self.subTest(name), mock.patch.object(PL.json, "loads", wraps=PL.json.loads) as parsed:
                code, answer = self.registry(*argv, "--gone=" + bad)
                self.assertEqual(code, 5)
                self.assertIn("error", answer)
                self.assertNotIn(hostile, json.dumps(answer))  # the value is never echoed
                if name == "an oversized argument":
                    self.assertFalse(any(bad == call.args[0] for call in parsed.call_args_list))  # never parsed
        # An argument at the bound's edge with 500 ids is accepted as before.
        self.assertEqual(len(json.dumps(["s-%04d" % n for n in range(PL.GONE_REPORT_IDS)])) < PL.GONE_JSON_BYTES, True)
        # The assigner's own refusal comes back as it is, with what it would take now.
        code, answer = self.registry(*argv, "--gone=" + json.dumps(["s-0002", "s-0003", "s-0004"]))
        self.assertEqual((code, answer["code"]), (5, "gone_share_exceeded"))
        self.assertIsInstance(answer["allowed_now"], int)
        # Every other op is about one chat, and still needs its session id.
        for op in ("register", "title", "touch", "close", "show", "issues"):
            code, answer = self.registry(op, "--platform", "faux", "--location", "mac", "--seat", "CODEX")
            self.assertEqual((code, answer), (2, {"error": "bad arguments"}), op)


class GoneElsewhereTests(Base):
    """A platform's app on one host can run, and archive, chats on another, whose notes this host does not hold.
    The adapter names those from its own records (`gone_elsewhere`), and they go in a report of their own for the
    location they run at, with its own stamp, through the same `report-gone` call."""

    def setUp(self) -> None:
        super().setUp()
        self.gone: set[str] = set()
        self.elsewhere: dict[str, list] = {}
        self.asked: list[str] = []

        def gone_elsewhere(env, there):
            self.asked.append(there)
            return self.elsewhere.get(there)

        self.spec = make_spec(platform="faux", source="faux-hook", display="Faux",
                              gone_sessions=lambda env, ids: self.gone, gone_elsewhere=gone_elsewhere)
        patch = mock.patch.dict(PL.SPECS, {"faux": self.spec})
        patch.start()
        self.addCleanup(patch.stop)
        self.t0 = time.time() - 5 * 3600
        self.window = PL.GONE_REPORT_SECONDS
        self.fake.service.gone_report_live_minutes = 0  # as in GoneReportTests:  on again where it is tested

    def start(self, sid: str, at: float, *, transport=None, source: str = "startup", **flags) -> dict:
        out, err = io.StringIO(), io.StringIO()
        flags.setdefault("platform", "darwin")
        code = PL.hook(self.spec, self.env(), io.StringIO(json.dumps(
            {"hook_event_name": "SessionStart", "session_id": sid, "source": source})), out, now=at,
            transport=transport, stderr=err, **flags)
        self.assertEqual((code, err.getvalue()), (0, ""))
        return json.loads(out.getvalue())["hookSpecificOutput"] if out.getvalue().strip() else {}

    def server_chat(self, sid: str) -> str:
        """A chat registered at the server, by its own hook there:  this host holds no note of it."""
        code, answer = self.registry("register", "--platform", "faux", "--location", "server", "--session-id", sid,
                                     "--seat", "CODEX", "--source", "faux-hook")
        self.assertEqual(code, 0, answer)
        return answer["label"]

    def row_state(self, sid: str, location: str) -> str:
        return self.lookup(sid, location, platform="faux")["state"]

    def stamp(self, there: str = "server") -> dict:
        with open(PL.gone_stamp_path(self.env(), "CODEX", "faux", there)) as fh:
            return json.load(fh)

    @contextmanager
    def reports(self):
        seen: list[dict] = []
        real = registry_api._open

        def capture(request, timeout):
            if request.full_url.endswith("/report-gone"):
                seen.append(json.loads(request.data.decode("utf-8")))
            return real(request, timeout)

        with mock.patch.object(registry_api, "_open", capture):
            yield seen

    def test_a_mac_start_sends_one_report_for_its_own_chats_and_one_for_the_other_location(self) -> None:
        for sid in ("m-0001", "m-0002"):
            self.start(sid, self.t0)
        for sid in ("r-0001", "r-0002", "r-0003"):
            self.server_chat(sid)
        self.gone = {"m-0001"}
        self.elsewhere = {"server": ["r-0001", "r-9999"]}  # the second is not registered anywhere
        with self.reports() as sent:
            out = self.start("m-0003", self.t0 + self.window + 1)
        self.assertEqual(sent, [
            {"platform": "faux", "verified_host": "mac", "profile_scope": "default",
             "native_session_ids": ["m-0001"]},
            {"platform": "faux", "verified_host": "server", "profile_scope": "default",
             "native_session_ids": ["r-0001", "r-9999"]},
        ])
        self.assertEqual(set(self.asked), {"server"})  # only the location that is not this host's
        self.assertEqual((self.row_state("m-0001", "mac"), self.row_state("m-0002", "mac")), ("closed", "active"))
        self.assertEqual([self.row_state(sid, "server") for sid in ("r-0001", "r-0002", "r-0003")],
                         ["closed", "active", "active"])
        self.assertIsNone(self.lookup("r-9999", "server", platform="faux"))  # an id nobody holds open costs nothing
        self.assertRegex(out["sessionTitle"], r"^[A-Z]{2}\.1\.M: New Chat$")
        # Each location has its own stamp, and the other location's keeps what was reported.
        self.assertEqual(self.stamp("mac"), {"at": self.t0 + self.window + 1})
        self.assertEqual(self.stamp("server"), {"at": self.t0 + self.window + 1, "sent": ["r-0001", "r-9999"]})

    def test_a_chat_is_named_once_while_it_stays_gone_and_again_if_it_goes_again(self) -> None:
        for n in range(1, 9):  # enough live rows that the assigner's share guard is not what is tested here
            self.server_chat("r-%04d" % n)
        self.elsewhere = {"server": ["r-0001"]}
        with self.reports() as sent:
            self.start("m-0001", self.t0)
            self.start("m-0002", self.t0 + self.window + 1)
            self.assertEqual(len(sent), 1)  # still named by the adapter:  not reported every window
            self.elsewhere = {"server": ["r-0002", "r-0001"]}
            self.start("m-0003", self.t0 + 2 * self.window + 2)
            self.assertEqual(sent[-1]["native_session_ids"], ["r-0002"])
            self.assertEqual(self.stamp()["sent"], ["r-0001", "r-0002"])
            # r-0001 is no longer named (it was unarchived and came back):  it is forgotten, and named again later.
            self.server_chat("r-0001")
            self.elsewhere = {"server": ["r-0002"]}
            self.start("m-0004", self.t0 + 3 * self.window + 3)
            self.assertEqual((len(sent), self.stamp()["sent"]), (2, ["r-0002"]))
            self.elsewhere = {"server": ["r-0001", "r-0002"]}
            self.start("m-0005", self.t0 + 4 * self.window + 4)
        self.assertEqual([body["native_session_ids"] for body in sent], [["r-0001"], ["r-0002"], ["r-0001"]])
        self.assertEqual(self.row_state("r-0001", "server"), "closed")

    def test_a_chat_elsewhere_that_is_in_use_is_kept_and_not_remembered_as_sent(self) -> None:
        self.fake.service.gone_report_live_minutes = 45  # the assigner's own rule
        for sid in ("r-0001", "r-0002", "r-0003", "r-0004"):
            self.server_chat(sid)
        self.set_seen("r-0002", "2026-01-01T00:00:00.000Z")  # quiet;  r-0001's hook ran a moment ago
        self.elsewhere = {"server": ["r-0001", "r-0002"]}
        with self.reports() as sent:
            self.start("m-0001", self.t0)
            self.assertEqual(sent[-1]["native_session_ids"], ["r-0001", "r-0002"])
            self.assertEqual((self.row_state("r-0001", "server"), self.row_state("r-0002", "server")),
                             ("active", "closed"))
            self.assertEqual(self.stamp()["sent"], ["r-0002"])  # the kept one is offered again
            self.start("m-0002", self.t0 + self.window + 1)
            self.assertEqual(sent[-1]["native_session_ids"], ["r-0001"])
            self.assertEqual(self.row_state("r-0001", "server"), "active")
            self.set_seen("r-0001", "2026-01-01T00:00:00.000Z")
            self.start("m-0003", self.t0 + 2 * self.window + 2)
        self.assertEqual(self.row_state("r-0001", "server"), "closed")
        self.assertEqual(sorted(self.stamp()["sent"]), ["r-0001", "r-0002"])

    def test_the_other_locations_report_has_its_own_window(self) -> None:
        self.server_chat("r-0001")
        self.server_chat("r-0002")
        with self.reports() as sent:
            self.start("m-0001", self.t0)
            self.elsewhere = {"server": ["r-0001"]}
            self.start("m-0002", self.t0 + self.window - 5)  # start bypasses only the time throttle
            self.assertEqual((len(sent), self.asked), (1, ["server", "server"]))
            self.start("m-0003", self.t0 + self.window + 1)
            self.assertEqual(len(sent), 1)  # the sent ID remains deduplicated
            self.elsewhere = {"server": ["r-0001", "r-0002"]}
            self.start("m-0004", self.t0 + self.window + 30)
            self.assertEqual(len(sent), 2)
        # A host that is the other location asks about this one in turn.
        self.asked.clear()
        self.start("s-0001", self.t0, platform="linux", location_flag="server")
        self.assertEqual(self.asked, ["mac"])

    def test_a_host_is_never_asked_about_its_own_location(self) -> None:
        # Its own chats are `gone_sessions`' to name, from its notes.  With no such accessor there is no stamp of
        # this host's own to hold the question back, so this is the rule itself.
        self.spec = make_spec(platform="faux", source="faux-hook", display="Faux",
                              gone_elsewhere=lambda env, there: self.asked.append(there))
        self.start("m-0001", self.t0)
        self.start("s-0001", self.t0, platform="linux", location_flag="server")
        self.assertEqual(self.asked, ["server", "mac"])

    def test_a_refused_report_keeps_nothing_as_sent_and_the_next_names_what_the_assigner_allows(self) -> None:
        self.fake.service.gone_report_max_share = 0.5
        for sid in ("r-0001", "r-0002", "r-0003", "r-0004"):
            self.server_chat(sid)
        self.elsewhere = {"server": ["r-0001", "r-0002", "r-0003"]}
        with self.reports() as sent:
            self.start("m-0001", self.t0)  # 3 of the server's 4 live rows:  over the share
            self.assertEqual(sent[0]["native_session_ids"], ["r-0001", "r-0002", "r-0003"])
            self.assertEqual([self.row_state(sid, "server") for sid in ("r-0001", "r-0002", "r-0003")],
                             ["active"] * 3)
            self.assertEqual(self.stamp(), {"at": self.t0, "sent": [], "allowed": 2})
            self.start("m-0002", self.t0 + 60)  # the forced retry uses the saved allowance
            self.assertEqual(len(sent), 2)
            self.start("m-0003", self.t0 + self.window + 1)
        self.assertEqual([body["native_session_ids"] for body in sent],
                         [["r-0001", "r-0002", "r-0003"], ["r-0001", "r-0002"], ["r-0003"]])
        # r-0003 remains active:  the registry's recent-close share window still applies to forced retries.
        self.assertEqual([self.row_state(sid, "server") for sid in ("r-0001", "r-0002", "r-0003")],
                         ["closed", "closed", "active"])
        self.assertEqual(self.stamp(), {"at": self.t0 + self.window + 1, "sent": ["r-0001", "r-0002"], "allowed": 1})

    def test_nothing_the_adapter_or_the_assigner_does_fails_a_start(self) -> None:
        self.server_chat("r-0001")
        self.server_chat("r-0002")
        for n, answer in enumerate((None, 7, [7, None, "../x", {"a": 1}], OSError("the store went away"))):
            with self.subTest(n=n):
                self.elsewhere = {"server": answer}
                if isinstance(answer, Exception):
                    self.spec = make_spec(platform="faux", source="faux-hook", display="Faux",
                                          gone_elsewhere=mock.Mock(side_effect=answer))
                with self.reports() as sent:
                    out = self.start("a-%04d" % n, self.t0 + n * (self.window + 5))
                self.assertRegex(out["sessionTitle"], r"^[A-Z]{2}\.1\.M: New Chat$")
                self.assertEqual(sent, [])
        # A report that fails changes nothing, records nothing as sent, and is tried again after the window.
        self.spec = PL.SPECS["faux"]
        self.elsewhere = {"server": ["r-0001"]}
        calls = Calls(self)

        def broken(argv):
            if argv[0] == "report-gone":
                raise RuntimeError("the report blew up")
            return calls(argv)

        at = self.t0 + 5 * self.window
        out = self.start("m-0001", at, transport=broken)
        self.assertRegex(out["sessionTitle"], r"^[A-Z]{2}\.1\.M: New Chat$")
        self.assertEqual((self.row_state("r-0001", "server"), self.stamp()), ("active", {"at": at, "sent": []}))
        with self.reports() as sent:
            self.start("m-0002", at + 30)
            self.assertEqual([body["native_session_ids"] for body in sent], [["r-0001"]])
            self.start("m-0003", at + self.window + 1)
        self.assertEqual([body["native_session_ids"] for body in sent], [["r-0001"]])

    def test_the_verb_shows_and_reports_the_other_locations_chats(self) -> None:
        label = self.server_chat("0123456789abcdef-remote")
        self.server_chat("r-0002")
        self.elsewhere = {"server": ["0123456789abcdef-remote", "r-7777"]}
        out = io.StringIO()
        with self.reports() as sent:
            code = PL.gone_main(["--platform", "faux"], self.env(), out, now=self.t0, platform="darwin")
            self.assertEqual(code, 0, out.getvalue())
            # This host does not know the letter of a chat that runs elsewhere:  a dash stands for it.
            self.assertEqual(out.getvalue().splitlines(), [
                "Faux gone report, mac:  0 gone  (dry run:  nothing sent;  --apply reports them now)",
                "would report Faux - (01234567, server)",
                "would report Faux - (r-7777, server)",
                "Faux gone report, server:  2 gone  (dry run:  nothing sent;  --apply reports them now)",
            ])
            self.assertEqual(sent, [])
            self.assertFalse(os.path.exists(PL.gone_stamp_path(self.env(), "CODEX", "faux", "server")))
            out = io.StringIO()
            code = PL.gone_main(["--platform", "faux", "--apply"], self.env(), out, now=self.t0, platform="darwin")
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(out.getvalue().splitlines(), [
            "Faux gone report, mac:  0 gone, 0 closed now, 0 kept (in use)",
            "reported Faux %s (01234567, server)" % label,  # the assigner's answer names the letter it freed
            "not open Faux - (r-7777, server)",
            "Faux gone report, server:  2 gone, 1 closed now, 0 kept (in use)",
        ])
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.row_state("0123456789abcdef-remote", "server"), "closed")
        # A platform that names only chats elsewhere is a platform the verb takes.
        only = make_spec(platform="faux", source="faux-hook", display="Faux", gone_elsewhere=lambda env, there: [])
        with mock.patch.dict(PL.SPECS, {"faux": only}):
            out = io.StringIO()
            self.assertEqual(PL.gone_main(["--platform", "faux"], self.env(), out, platform="darwin"), 0)
            self.assertEqual(out.getvalue().splitlines(), [
                "Faux gone report, server:  0 gone  (dry run:  nothing sent;  --apply reports them now)"])


class RetiredNoteTests(Base):
    """A note the seat's retired client wrote (no `platform`, earlier letters under `held_labels`) is put in this
    client's shape the first time it is read, where it lies."""

    def old_note(self, sid: str, **over) -> dict:
        """The shape the retired Claude client wrote (its `Chat.write` and `_follow_letter` on origin/main)."""
        note = {
            "ended": {"at": 1.0, "reason": "other"}, "generation": 2, "held_labels": ["QP", "QQ", "QR"],
            "inherited": "", "label": "QR", "location": "mac", "placeholder": "QR: New Chat", "prior_label": "QQ",
            "record_id": "rec-1", "session_id": sid, "state": "open", "title": "Fix Login", "titled": True,
            "touched_at": 5.0, "updated_at": 7.0,
        }
        note.update(over)
        return note

    def put(self, sid: str, note: dict, seat: str = "CODEX") -> str:
        folder = os.path.join(self.state, seat, "letters")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, sid + ".json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(note, fh)
        return path

    def on_disk(self, path: str) -> dict:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def test_the_first_read_upgrades_it_in_place(self) -> None:
        path = self.put("s-0001", self.old_note("s-0001"))
        chat = PL.Chat(self.spec, self.env(), "mac", "s-0001", now=99.0)
        note = chat.read()
        self.assertEqual((note["platform"], note["labels"]), ("codex", ["QR", "QQ", "QP"]))  # its own first, newest next
        self.assertNotIn("held_labels", note)
        self.assertNotIn("prior_label", note)
        self.assertEqual(self.on_disk(path), note)
        self.assertEqual(note["updated_at"], 7.0)  # a read is not a hook event:  the old client's stamp stays
        self.assertEqual({k: note[k] for k in ("label", "state", "title", "record_id", "generation")},
                         {"label": "QR", "state": "open", "title": "Fix Login", "record_id": "rec-1", "generation": 2})
        self.assert_mode(path, 0o600)
        # A second read changes nothing, and a note of this client is never touched.
        before = os.stat(path).st_mtime_ns
        self.assertEqual(chat.read(), note)
        self.assertEqual(os.stat(path).st_mtime_ns, before)
        self.assertIsNone(PL.upgraded_note(note, "codex"))
        self.assertIsNone(PL.upgraded_note({}, "codex"))

    def test_odd_old_notes_upgrade_without_raising(self) -> None:
        for over, want in (
            ({"held_labels": None, "prior_label": None}, ["QR"]),
            ({"held_labels": "QP", "prior_label": 7}, ["QR"]),
            ({"held_labels": ["qq", "TOOLONG", 5, "QP"]}, ["QR", "QQ", "QP"]),
            ({"label": "", "state": "failed", "held_labels": [], "prior_label": None}, []),
        ):
            note = PL.upgraded_note(self.old_note("s-0001", **over), "codex")
            self.assertEqual(note["labels"], want, over)

    def test_bare_knows_the_letters_the_old_client_remembered(self) -> None:
        # The chat still shows a title under a letter it held two letters ago:  the hook takes that letter off, where
        # a note that had lost its history would stack the new letter in front of it.  The note's own generation shows
        # in the title, so the letter it holds is the one the fleet reads.
        self.put("s-0001", self.old_note("s-0001", updated_at=time.time()))
        out = io.StringIO()
        PL.hook(self.spec, self.env(), io.StringIO(json.dumps(
            {"hook_event_name": "UserPromptSubmit", "session_id": "s-0001", "prompt": "go",
             "session_title": "QP: Fix Login"})), out, platform="darwin",
            transport=lambda argv: {"ok": True, "record_id": "rec-1"})
        self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["sessionTitle"], "QR.2.M: Fix Login")

    def test_an_old_note_becomes_a_gone_report_candidate(self) -> None:
        gone: set[str] = set()
        spec = make_spec(platform="faux", source="faux-hook", display="Faux", gone_sessions=lambda env, ids: gone)
        now = time.time()
        path = self.put("s-0001", self.old_note("s-0001", updated_at=now - 3 * 86400))
        self.assertEqual(PL.quiet_chats(self.env(), "CODEX", "faux", "mac", now), {})  # not asked to adopt it
        self.assertNotIn("platform", self.on_disk(path))
        self.assertEqual([row["session_id"] for row in PL.gone_chats(spec, self.env(), "CODEX", "mac", now)], [])
        self.assertEqual(self.on_disk(path)["platform"], "faux")  # read by the seat's own platform:  adopted
        gone.add("s-0001")
        self.assertEqual([(row["session_id"], row["label"]) for row in
                          PL.gone_chats(spec, self.env(), "CODEX", "mac", now)], [("s-0001", "QR")])
        # The dry run names such a chat too, and leaves its note exactly as the old client wrote it.
        third = self.put("s-0003", self.old_note("s-0003", updated_at=now - 86400))
        gone.add("s-0003")
        out = io.StringIO()
        with mock.patch.dict(PL.SPECS, {"faux": spec}):
            self.assertEqual(PL.gone_main(["--platform", "faux"], self.env(), out, now=now, platform="darwin"), 0)
        self.assertIn("would report Faux QR (s-0003, mac)", out.getvalue())
        self.assertNotIn("platform", self.on_disk(third))
        # A spec whose seat is read from the environment (a launcher's) adopts nobody's notes.
        other = self.put("s-0002", self.old_note("s-0002", updated_at=now - 86400))
        launcher = make_spec(platform="faux", source="faux-hook", display="Faux", gone_sessions=lambda env, ids: gone,
                             seat=PL.from_env("AGENT_LAUNCH_SEAT"))
        PL.gone_chats(launcher, self.env(), "CODEX", "mac", now)
        self.assertNotIn("platform", self.on_disk(other))


class ParentTests(Base):
    """A chat's parent is asked for once:  an adapter's lookup can cost a call to another host.  And `parent` is the
    read-only verb such a lookup runs on the host that holds the records."""

    def setUp(self) -> None:
        super().setUp()
        self.parents: dict[str, str] = {}
        self.lookups: list[dict] = []

        def parent_id(payload, env):
            self.lookups.append({"payload": dict(payload), "mac": env.get(PL.ENV_MAC_SSH, "")})
            return self.parents.get(payload.get("session_id"), "")

        self.spec = make_spec(platform="faux", source="faux-hook", display="Faux", parent_id=parent_id)
        # The gate answers about Claude chats only:  the same lookup, under the platform it is asked about.
        as_claude = make_spec(platform="claude", source="faux-hook", display="Claude", parent_id=parent_id)
        patch = mock.patch.dict(PL.SPECS, {"faux": self.spec, "claude": as_claude})
        patch.start()
        self.addCleanup(patch.stop)

    def run_hook(self, payload: dict, at: float, transport=None) -> None:
        self.assertEqual(PL.hook(self.spec, self.env(), io.StringIO(json.dumps(payload)), io.StringIO(), now=at,
                                 platform="darwin", transport=transport), 0)

    def note(self, sid: str) -> dict:
        with open(os.path.join(self.state, "CODEX", "letters", sid + ".json")) as fh:
            return json.load(fh)

    def test_a_lookup_that_found_no_parent_is_not_repeated_inside_the_window(self) -> None:
        down = Calls(self, fail=TimeoutError("down"))
        start = {"hook_event_name": "SessionStart", "session_id": "c-0001", "source": "startup"}
        prompt = {"hook_event_name": "UserPromptSubmit", "session_id": "c-0001", "prompt": "go"}
        t0 = time.time()
        self.run_hook(start, t0, transport=down)
        self.assertEqual(len(self.lookups), 1)
        self.assertEqual((self.note("c-0001")["parent"], self.note("c-0001")["parent_asked_at"]), ("", t0))
        # A chat with no letter asks for one on its prompts:  each of them would look the parent up again.
        for n in range(1, 4):
            self.run_hook(prompt, t0 + n, transport=down)
        self.run_hook(dict(start, source="resume"), t0 + 5, transport=down)
        self.assertEqual(len(self.lookups), 1)
        # After the window it is asked again, and a parent that is found then is used and kept.
        self.parents["c-0001"] = "p-0001"
        self.run_hook(prompt, t0 + PL.RETRY_SECONDS + 10)
        self.assertEqual(len(self.lookups), 2)
        self.assertEqual(self.note("c-0001")["parent"], "p-0001")
        # A parent the note knows is never asked for again.
        self.run_hook(dict(start, source="resume"), t0 + 10 * PL.RETRY_SECONDS)
        self.run_hook(prompt, t0 + 20 * PL.RETRY_SECONDS)
        self.assertEqual(len(self.lookups), 2)
        self.assertEqual(self.note("c-0001")["parent"], "p-0001")

    def test_a_parent_found_at_the_start_places_the_chat_after_it(self) -> None:
        t0 = time.time()
        self.run_hook({"hook_event_name": "SessionStart", "session_id": "p-0001", "source": "startup"}, t0)
        self.parents["c-0001"] = "p-0001"
        calls = Calls(self)
        self.run_hook({"hook_event_name": "SessionStart", "session_id": "c-0001", "source": "startup"}, t0,
                      transport=calls)
        self.assertIn("--parent-session-id=p-0001", calls.calls[0])
        parent, child = self.note("p-0001")["label"], self.note("c-0001")["label"]
        self.assertEqual((child[0], child != parent), (parent[0], True))

    def test_an_adapter_whose_lookup_raises_has_found_no_parent(self) -> None:
        spec = make_spec(parent_id=mock.Mock(side_effect=OSError("the other host is asleep")))
        chat = PL.Chat(spec, self.env(), "mac", "c-0001", now=50.0)
        note: dict = {}
        self.assertEqual(PL.parent_of(chat, note, {"session_id": "c-0001"}), "")
        self.assertEqual(note, {"parent_asked_at": 50.0})
        # A parent that is found is kept in the note at once, whether or not a registration follows now.
        found = make_spec(parent_id=lambda payload, env: "p-0001")
        note = {"parent_asked_at": 50.0 - PL.RETRY_SECONDS}
        self.assertEqual(PL.parent_of(PL.Chat(found, self.env(), "mac", "c-0001", now=50.0), note, {}), "p-0001")
        self.assertEqual(note, {"parent_asked_at": 50.0, "parent": "p-0001"})

    # ---- `platform-letter parent`:  what another host's hook asks this one ----

    def verb(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        return PL.parent_main(list(argv), self.env(), out), out.getvalue()

    def test_the_verb_prints_the_parents_session_id_and_nothing_else(self) -> None:
        self.parents["c-0001"] = "p-0001"
        self.assertEqual(self.verb("--platform", "faux", "--session-id", "c-0001", "--app-id", "local_abc-1",
                                   "--source", "clear"), (0, "p-0001\n"))
        # The adapter is asked about a start payload made from the arguments, marked as this verb's question.
        self.assertEqual(self.lookups[-1]["payload"], {
            "hook_event_name": "SessionStart", "session_id": "c-0001", "source": "clear",
            PL.PARENT_VERB: True, PL.PARENT_APP_ID: "local_abc-1"})
        self.assertEqual(self.verb("--platform", "faux", "--session-id", "x-0001"), (0, ""))  # no parent:  no line
        self.assertEqual(self.lookups[-1]["payload"], {
            "hook_event_name": "SessionStart", "session_id": "x-0001", "source": "startup", PL.PARENT_VERB: True})
        # Through the entry point, and it reads only:  no note, no stamp, no registry call.
        before = list(self.fake.requests)
        out = io.StringIO()
        self.assertEqual(PL.main(["parent", "--platform", "faux", "--session-id", "c-0001"], env=self.env(),
                                 stdout=out, stderr=out), 0)
        self.assertEqual(out.getvalue(), "p-0001\n")
        self.assertEqual(self.fake.requests, before)
        self.assertFalse(os.path.exists(self.state))

    def test_the_verb_prints_only_what_is_a_session_id_and_not_the_chat_itself(self) -> None:
        for answer in ("c-0001", "not a session id", "../../etc", "", "x\ny-0001", 7, None):
            self.parents["c-0001"] = answer
            self.assertEqual(self.verb("--platform", "faux", "--session-id", "c-0001"), (0, ""), answer)
        spec = make_spec(platform="faux", source="faux-hook", display="Faux",
                         parent_id=mock.Mock(side_effect=RuntimeError("the store changed")))
        with mock.patch.dict(PL.SPECS, {"faux": spec}):
            self.assertEqual(self.verb("--platform", "faux", "--session-id", "c-0001"), (0, ""))

    def test_the_verb_refuses_arguments_it_cannot_check(self) -> None:
        for bad in (
            [],
            ["--platform", "faux"],
            ["--platform", "nosuch", "--session-id", "c-0001"],
            ["--platform", "../x", "--session-id", "c-0001"],
            ["--platform", "faux", "--session-id", "../x"],
            ["--platform", "faux", "--session-id", "c-0001; rm -rf /"],
            ["--platform", "faux", "--session-id", "c-0001", "--app-id", "$(id)"],
            ["--platform", "faux", "--session-id", "c-0001", "--app-id", "a b"],
            ["--platform", "faux", "--session-id", "c-0001", "--app-id", "x" * 200],
            ["--platform", "faux", "--session-id", "c-0001", "--source", "compact"],
            ["--platform", "faux", "--session-id", "c-0001", "--bogus", "1"],
        ):
            self.assertEqual(self.verb(*bad), (2, ""), bad)
        self.assertEqual(self.lookups, [])

    # ---- `platform-letter parent-ssh-gate`:  the forced command of the key that question arrives on ----

    def gate(self, command: object, **env: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        given = self.env(**env)
        if command is not None:
            given[PL.ENV_SSH_COMMAND] = command
        return PL.parent_ssh_gate_main(given, out, err), out.getvalue(), err.getvalue()

    def test_the_gate_takes_the_one_command_the_client_builds(self) -> None:
        self.parents["c-0001"] = "p-0001"
        for app_id in ("", "local_abc-1"):
            for source in ("", "startup", "resume", "clear", "fork"):
                command = PL.parent_ssh_command("claude", "c-0001", app_id, source)
                self.assertEqual(self.gate(command), (0, "p-0001\n", ""), command)
                payload = self.lookups[-1]["payload"]
                self.assertEqual((payload["session_id"], payload.get(PL.PARENT_APP_ID, ""), payload["source"]),
                                 ("c-0001", app_id, source or "startup"))
        self.assertEqual(PL.parent_ssh_command("claude", "c-0001"),
                         "platform-letter parent --platform claude --session-id c-0001")
        self.assertEqual(self.gate(PL.parent_ssh_command("claude", "x-0001")), (0, "", ""))  # no parent:  no line

    def test_the_gate_refuses_everything_else_and_no_shell_ever_reads_it(self) -> None:
        refused = (126, "", "parent-ssh-gate: that command is not allowed on this key\n")
        good = "platform-letter parent --platform claude --session-id c-0001"
        for command in (
            None, "", "true", good + ";id", good + " ; id", good + " && id", good + " | sh", good + " $(id)",
            good + " `id`", good + "\nid", good + " extra", good + " --app-id", good + " --app-id a b",
            good + " --source compact", good.replace("parent", "registry"), good.replace("parent", "gone"),
            good.replace("platform-letter", "sh -c"), "'" + good + "'", good.replace("c-0001", "c-0001;id"),
            good.replace("c-0001", "$(id)"), good.replace(" --session-id c-0001", ""), good.upper(),
        ):
            self.assertEqual(self.gate(command), refused, command)
        self.assertEqual(self.lookups, [])  # nothing was looked up for any of them
        with mock.patch.object(PL.subprocess, "run", side_effect=AssertionError("no shell")), \
                mock.patch.object(PL.os, "system", side_effect=AssertionError("no shell")):
            self.parents["c-0001"] = "p-0001"
            self.assertEqual(self.gate(good), (0, "p-0001\n", ""))
        self.assertIn("parent-ssh-gate", PL.USAGE)

    def test_the_key_line_forces_the_gate_and_restricts_the_key(self) -> None:
        script = PL.checkout_script()
        self.assertEqual(
            PL.parent_key_line(),
            'restrict,from="<server-ip>",command="%s parent-ssh-gate" <key-type> <public-key> letter-parent'
            % ("<absolute path of scripts/platform-letter>" if os.name == "nt" else script),
        )
        # It names the checkout's own script by absolute path, not the host's wrapper that sources the registry
        # settings, and that path exists and runs.
        self.assertTrue(os.path.isabs(script))
        self.assertEqual(os.path.basename(script), "platform-letter")
        self.assertTrue(os.path.isfile(script) and os.access(script, os.X_OK), script)
        self.assertNotIn(".local/bin", PL.parent_key_line())
        self.assertNotIn("$HOME", PL.parent_key_line())
        # A source is only taken as an address or a host name;  anything else keeps the placeholder.
        self.assertIn('from="203.0.113.7"', PL.parent_key_line("203.0.113.7"))
        self.assertIn('from="<server-ip>"', PL.parent_key_line('1.2.3.4",command="x'))
        # The verb prints the same line on the host that answers.
        out = io.StringIO()
        self.assertEqual(PL.main(["parent-key-line", "--from", "203.0.113.7"], stdout=out), 0)
        self.assertEqual(out.getvalue(), PL.parent_key_line("203.0.113.7") + "\n")
        self.assertEqual(PL.main(["parent-key-line", "--from", "x y"], stdout=io.StringIO()), 2)

    # ---- SESSION_LETTER_MAC_SSH:  where the Mac is, for a hook on another host ----

    def test_the_mac_destination_is_a_setting_that_is_checked(self) -> None:
        self.assertEqual(PL.mac_ssh({PL.ENV_MAC_SSH: "jay@mac.example"}), "jay@mac.example")
        self.assertEqual(PL.mac_ssh({PL.ENV_MAC_SSH: " mac-mini "}), "mac-mini")
        for bad in ("", "-oProxyCommand=evil", "mac mini", "mac;id", "$(id)", "a/b", "x" * 300):
            self.assertEqual(PL.mac_ssh({PL.ENV_MAC_SSH: bad}), "", bad)
        self.assertEqual(PL.mac_ssh({}), "")
        self.assertEqual(PL.ENV_MAC_SSH, "SESSION_LETTER_MAC_SSH")  # no platform's name is in the setting

    def test_the_hooks_flag_is_the_setting(self) -> None:
        payload = json.dumps({"hook_event_name": "SessionStart", "session_id": "c-0001", "source": "startup"})
        out = io.StringIO()
        code = PL.main(["hook", "--platform", "faux", "--location", "server", "--mac-ssh", "jay@mac"],
                       env=self.env(), stdin=io.StringIO(payload), stdout=out, stderr=out)
        self.assertEqual((code, self.lookups[-1]["mac"]), (0, "jay@mac"))
        # In the process environment it is set in place:  the registry API reads its settings from that same object.
        with mock.patch.dict(os.environ, self.env(), clear=False):
            os.environ.pop(PL.ENV_MAC_SSH, None)
            code = PL.main(["hook", "--platform", "faux", "--location", "server", "--mac-ssh=other@mac"],
                           stdin=io.StringIO(payload.replace("c-0001", "c-0002")), stdout=io.StringIO(),
                           stderr=io.StringIO())
            self.assertEqual((code, os.environ.get(PL.ENV_MAC_SSH)), (0, "other@mac"))
            self.assertEqual(self.note("c-0002")["state"], "open")  # the registry call was made, through that env
        # A flag that names no destination is not the setting, and the hook still runs.
        code = PL.main(["hook", "--platform", "faux", "--location", "server", "--mac-ssh", "-oProxyCommand=x"],
                       env=self.env(), stdin=io.StringIO(payload.replace("c-0001", "c-0003")), stdout=io.StringIO(),
                       stderr=io.StringIO())
        self.assertEqual((code, self.lookups[-1]["mac"]), (0, ""))

    def test_install_writes_the_destination_on_the_hook_command_and_keeps_it(self) -> None:
        installer = PL.JsonHookInstaller(path=os.path.join(".faux", "hooks.json"), events=PL.HOOK_TIMEOUTS)

        def install(*argv: str) -> tuple[int, dict]:
            out = io.StringIO()
            with mock.patch.object(PL, "load_adapter", return_value=SimpleNamespace(INSTALL=installer, SPEC=self.spec)):
                code = PL.install_main(["--platform", "faux", *argv], self.env(), out)
            return code, json.loads(out.getvalue())

        def commands() -> set[str]:
            with open(os.path.join(self.home, ".faux", "hooks.json"), encoding="utf-8") as fh:
                hooks = json.load(fh)["hooks"]
            return {h["command"] for groups in hooks.values() for group in groups for h in group["hooks"]}

        entry = self.launcher()
        code, answer = install("--location", "server", "--mac-ssh", "jay@mac.example")
        self.assertEqual(code, 0, answer)
        want = entry + " hook --platform faux --location server --mac-ssh jay@mac.example"
        self.assertEqual((commands(), answer["command"]), ({want}, want))
        # It prints the line the Mac's owner adds for this host's key, and edits no authorized_keys itself.
        self.assertEqual(answer["mac_authorized_keys"], PL.parent_key_line())
        self.assertIn("the Mac's owner adds it, this installer never edits that file", answer["mac_note"])
        self.assertFalse(os.path.exists(os.path.join(self.home, ".ssh")))
        code, answer = install("--check")
        self.assertEqual((code, answer["mac_authorized_keys"]), (0, PL.parent_key_line()))
        # An install that does not name it keeps the one the host has, as it keeps the location.
        code, answer = install()
        self.assertEqual((code, answer["changed"], commands()), (0, [], {want}))
        self.assertEqual(answer["mac_authorized_keys"], PL.parent_key_line())  # said again, while the flag is there
        code, answer = install("--mac-ssh", "mini")
        self.assertEqual(commands(), {entry + " hook --platform faux --location server --mac-ssh mini"})
        # Something ssh could read as an option is refused, and nothing is written.
        for bad in ("-oProxyCommand=evil", "a b", "x;y"):
            code, answer = install("--mac-ssh=" + bad)
            self.assertEqual((code, answer), (2, {"error": "--mac-ssh must name an ssh destination"}), bad)
        self.assertEqual(commands(), {entry + " hook --platform faux --location server --mac-ssh mini"})
        self.assertEqual(PL.command_for("/h", "faux", "server", "-bad"),
                         self.launcher("/h") + " hook --platform faux --location server")


class RetiredClientTests(Base):
    """The hooks a retired per-seat client installed stay in a platform's hook file until someone runs `install`,
    and the runtime under them changes first.  Its command lines go on working, its hooks are taken out wherever
    they are, and its own record of a chat it lettered is adopted."""

    def test_a_retired_command_line_is_read_as_that_client_meant_it(self) -> None:
        self.assertEqual(PL.RETIRED_HOOKS["simple-chat"], "claude")
        env = {"CLAUDE_LETTER_LOCATION": "server", "CLAUDE_LETTER_REMOTE": "jay@mac"}
        # The names the retired client read are the adapter's to state, not the library's.
        self.assertEqual(PL.load_spec("claude").retired_env, {
            "off": "CLAUDE_LETTER", "--location": "CLAUDE_LETTER_LOCATION", "--mac-ssh": "CLAUDE_LETTER_REMOTE"})
        self.assertEqual(make_spec().retired_env, {})
        for argv, want in (
            (["hook"], ["hook", "--platform", "claude"]),
            (["install", "--location", "server", "--remote", "jay@mac"],
             ["install", "--location", "server", "--mac-ssh", "jay@mac", "--platform", "claude"]),
            (["registry", "touch", "--location", "mac", "--session-id", "s-0001"],
             ["registry", "touch", "--location", "mac", "--session-id", "s-0001", "--platform", "claude"]),
        ):
            self.assertEqual(PL.retired_argv("simple-chat", list(argv), {}), want)
        # What the retired client read from the environment is the flag it means.
        self.assertEqual(PL.retired_argv("simple-chat", ["hook"], env),
                         ["hook", "--platform", "claude", "--location", "server", "--mac-ssh", "jay@mac"])
        self.assertIsNone(PL.retired_argv("simple-chat", ["hook"], {"CLAUDE_LETTER": "0"}))  # its own off switch
        # The same settings are the flags of every verb whose parser takes them, and never override one already given.
        self.assertEqual(PL.retired_argv("simple-chat", ["install"], env),
                         ["install", "--platform", "claude", "--location", "server", "--mac-ssh", "jay@mac"])
        self.assertEqual(PL.retired_argv("simple-chat", ["install", "--location", "mac"], env),
                         ["install", "--location", "mac", "--platform", "claude", "--mac-ssh", "jay@mac"])
        self.assertEqual(PL.retired_argv("simple-chat", ["install", "--remote", "other@mac"], env),
                         ["install", "--mac-ssh", "other@mac", "--platform", "claude", "--location", "server"])
        self.assertEqual(PL.retired_argv("simple-chat", ["registry", "touch", "--session-id", "s-0001"], env),
                         ["registry", "touch", "--session-id", "s-0001", "--platform", "claude", "--location", "server"])
        # `registry` has no --mac-ssh, so the destination is not forwarded to it, and its own --location wins.
        self.assertNotIn("--mac-ssh", PL.retired_argv("simple-chat", ["registry", "touch"], env))
        self.assertEqual(PL.retired_argv("simple-chat", ["registry", "touch", "--location", "mac"], env).count("--location"), 1)
        # A command line that names a platform is this client's own, and so is every other verb and program.
        for program, argv in (
            ("simple-chat", ["hook", "--platform", "codex"]),
            ("simple-chat", ["hook", "--platform=codex", "--location", "server"]),
            ("simple-chat", ["request"]),
            ("simple-chat", ["show"]),
            ("simple-chat", ["gone"]),
            ("simple-chat", []),
            ("platform-letter", ["hook"]),
            ("", ["hook"]),
        ):
            self.assertEqual(PL.retired_argv(program, list(argv), env), argv, (program, argv))

    def test_the_retired_hook_command_registers_through_the_entry_point(self) -> None:
        spec = make_spec(platform="claude", seat="CLAUDE", source="faux-hook", display="Faux",
                         retired_env={"off": "CLAUDE_LETTER", "--location": "CLAUDE_LETTER_LOCATION"})
        payload = json.dumps({"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"})
        with mock.patch.dict(PL.SPECS, {"claude": spec}):
            out, err = io.StringIO(), io.StringIO()
            # Without the program's name it is this client's own command line, with no platform:  nothing runs.
            self.assertEqual(PL.main(["hook"], env=self.env(), stdin=io.StringIO(payload), stdout=out,
                                     stderr=err), 0)
            self.assertEqual((out.getvalue(), self.lookup("s-0001", platform="claude")), ("", None))
            out = io.StringIO()
            code = PL.main(["hook"], env=self.env(CLAUDE_LETTER_LOCATION="server"), stdin=io.StringIO(payload),
                           stdout=out, stderr=err, program="simple-chat")
            self.assertEqual(code, 0)
            label = self.lookup("s-0001", platform="claude")["label"]
            self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["sessionTitle"], "%sNew Chat" % lead(label))
            # Its own off switch still turns it off.
            out = io.StringIO()
            code = PL.main(["hook"], env=self.env(CLAUDE_LETTER="0", CLAUDE_LETTER_LOCATION="server"),
                           stdin=io.StringIO(payload.replace("s-0001", "s-0002")), stdout=out, stderr=err,
                           program="simple-chat")
            self.assertEqual((code, out.getvalue(), self.lookup("s-0002", platform="claude")), (0, "", None))

    # ---- the installer:  the retired client's hooks and wrappers ----

    def minimax(self) -> tuple[PL.JsonHookInstaller, PL.PlatformSpec]:
        spec = make_spec(platform="minimax", seat="MM", source="faux-hook", display="Faux",
                         retired_files=(".local/bin/mm-session-letter", ".local/bin/mm-registry-env"))
        return PL.JsonHookInstaller(path=os.path.join(".minimax", "hooks.json"),
                                    events={"SessionStart": 20, "Stop": 15}), spec

    def install(self, *argv: str) -> tuple[int, dict]:
        installer, spec = self.minimax()
        out = io.StringIO()
        with mock.patch.object(PL, "load_adapter", return_value=SimpleNamespace(INSTALL=installer, SPEC=spec)), \
                mock.patch.dict(PL.SPECS, {"minimax": spec}):
            code = PL.install_main(["--platform", "minimax", *argv], self.env(), out)
        return code, json.loads(out.getvalue())

    def hooks(self) -> dict:
        with open(os.path.join(self.home, ".minimax", "hooks.json"), encoding="utf-8") as fh:
            return json.load(fh)["hooks"]

    def old_hooks(self) -> dict:
        """~/.minimax/hooks.json as the retired MiniMax client left it, beside another tool's hooks."""
        def entry(command: str, **extra) -> dict:
            return {"hooks": [{"type": "command", "command": command, **extra}]}

        hooks = {
            "SessionStart": [entry("mm-session-letter hook-session-start", timeout=20)],
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "other-tool check"}]},
                {"matcher": "Bash", "description": "Letter In Posts",
                 "hooks": [{"type": "command", "command": "mm-session-letter hook-pre-tool-use"}]},
            ],
            "Stop": [entry("/Users/x/.local/bin/mm-session-letter hook-stop"), entry("other-tool stop")],
        }
        os.makedirs(os.path.join(self.home, ".minimax"))
        with open(os.path.join(self.home, ".minimax", "hooks.json"), "w", encoding="utf-8") as fh:
            json.dump({"hooks": hooks}, fh)
        return hooks

    def test_install_takes_out_every_hook_of_the_retired_client(self) -> None:
        self.old_hooks()
        code, answer = self.install("--check")
        self.assertEqual((code, answer["retired"]), (1, {"hooks": ["PreToolUse"], "files": []}))
        self.assertEqual(answer["current"], {"SessionStart": False, "Stop": False})
        code, answer = self.install()
        self.assertEqual((code, sorted(answer["changed"])), (0, ["PreToolUse", "SessionStart", "Stop"]))
        hooks = self.hooks()
        text = json.dumps(hooks)
        self.assertNotIn("mm-session-letter", text)
        # The other tool's hooks are where they were, and the retired entry's whole group went with it.
        self.assertEqual(hooks["PreToolUse"], [{"matcher": "Bash", "hooks": [{"type": "command",
                                                                             "command": "other-tool check"}]}])
        self.assertEqual(text.count("other-tool stop"), 1)
        launcher = self.launcher() + " hook --platform minimax"
        self.assertEqual(sum(cmd.startswith(launcher) for cmd in PL._strings(hooks)), 2)
        self.assertEqual(self.install("--check"), (0, {
            "platform": "minimax", "path": os.path.join(self.home, ".minimax", "hooks.json"),
            "installed": {"SessionStart": True, "Stop": True}, "current": {"SessionStart": True, "Stop": True},
            "registry": {"configured": True}}))
        self.assertEqual(self.install()[1]["changed"], [])  # and it is idempotent

    def test_the_claude_hook_of_the_retired_client_is_named_by_check_and_replaced_by_install(self) -> None:
        # `simple-chat letter hook` (no --platform) is the retired Claude client's hook, as `mm-session-letter hook-...`
        # is MiniMax's:  both are matched by the same rule, in place under a hooked event and removed under any other.
        self.assertTrue(PL._is_retired({"command": "/h/.local/bin/simple-chat letter hook"}, "claude"))
        self.assertTrue(PL._is_retired({"command": "/h/.local/bin/mm-session-letter hook-stop"}, "minimax"))
        self.assertFalse(PL._is_retired({"command": ["simple-chat", "letter", "hook"]}, "claude"))  # words, not a line
        self.assertFalse(PL._is_retired({"command": "simple-chat letter hook --platform codex"}, "claude"))
        self.assertFalse(PL._is_retired({"command": "simple-chat letter request"}, "claude"))
        self.assertFalse(PL._is_retired({"command": "simple-chat letter hook"}, "minimax"))  # another platform's row
        self.assertFalse(PL._is_retired({"matcher": "simple-chat letter hook", "command": "other-tool"}, "claude"))
        bin_dir = os.path.join(self.home, ".local", "bin")
        os.makedirs(bin_dir)
        for name in ("platform-letter",):
            with open(os.path.join(bin_dir, name), "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\n")
            os.chmod(os.path.join(bin_dir, name), 0o755)
        old = shlex.quote(Path(bin_dir, "simple-chat").as_posix()) + " letter hook"
        entry = lambda command: [{"hooks": [{"type": "command", "command": command}]}]  # noqa: E731
        settings = {"env": {"CLAUDE_LETTER_LOCATION": "server", "CLAUDE_LETTER_REMOTE": "fixture@mac"},
                    "hooks": {"SessionStart": entry(old), "UserPromptSubmit": entry(old), "SessionEnd": entry(old),
                              "PreToolUse": entry(old), "Stop": entry("other-tool stop")}}
        path = os.path.join(self.home, ".claude", "settings.json")
        os.makedirs(os.path.dirname(path))
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(settings, fh)

        def run(*argv: str) -> tuple[int, dict]:
            out = io.StringIO()
            code = PL.install_main(["--platform", "claude", *argv], self.env(), out)
            return code, json.loads(out.getvalue())

        code, answer = run("--check")
        self.assertEqual(code, 1)
        self.assertEqual(answer["retired"]["hooks"], ["PreToolUse"])  # named, where this row hooks nothing
        self.assertFalse(any(answer["current"].values()))
        code, answer = run()
        self.assertEqual(code, 0, answer)
        with open(path, encoding="utf-8") as fh:
            hooks = json.load(fh)["hooks"]
        self.assertNotIn("simple-chat letter hook", json.dumps(hooks))  # replaced in place, and the stray one gone
        self.assertNotIn("PreToolUse", hooks)
        launcher = self.launcher() + " hook --platform claude"
        self.assertEqual(sum(cmd.startswith(launcher) for cmd in PL._strings(hooks)), 4)
        for event in ("SessionStart", "UserPromptSubmit", "SessionEnd"):
            command = PL.installed_command(hooks[event][0], "claude")
            self.assertEqual(PL._flag(command, "--location"), "server")
            self.assertEqual(PL._flag(command, "--mac-ssh"), "fixture@mac")
        self.assertEqual(run("--check")[0], 0)
        self.assertEqual(run()[1]["changed"], [])

    def test_remove_takes_them_out_too_and_an_event_left_empty_goes(self) -> None:
        hooks = self.old_hooks()
        hooks["PreToolUse"] = hooks["PreToolUse"][1:]  # the retired entry is the event's only one
        with open(os.path.join(self.home, ".minimax", "hooks.json"), "w", encoding="utf-8") as fh:
            json.dump({"hooks": hooks}, fh)
        code, answer = self.install("--remove")
        self.assertEqual((code, sorted(answer["changed"])), (0, ["PreToolUse", "SessionStart", "Stop"]))
        self.assertEqual(self.hooks(), {"Stop": [{"hooks": [{"type": "command", "command": "other-tool stop"}]}]})

    def test_check_names_a_wrapper_the_retired_client_left_and_no_install_deletes_it(self) -> None:
        self.assertEqual(self.install()[0], 0)
        self.assertEqual(self.install("--check")[0], 0)
        bin_dir = os.path.join(self.home, ".local", "bin")
        os.makedirs(bin_dir)
        wrappers = [os.path.join(bin_dir, name) for name in ("mm-session-letter", "mm-registry-env")]
        for wrapper in wrappers:
            with open(wrapper, "w") as fh:
                fh.write("#!/bin/sh\n")
        code, answer = self.install("--check")
        retired = [os.path.normpath(name) for name in answer["retired"]["files"]]
        self.assertEqual((code, answer["retired"]["hooks"], retired), (1, [], wrappers))
        code, answer = self.install()
        self.assertEqual((code, answer["changed"], list(map(os.path.normpath, answer["retired_files"]))),
                         (0, [], wrappers))
        self.assertTrue(all(os.path.exists(wrapper) for wrapper in wrappers))  # the owner retires them, not this
        for wrapper in wrappers:
            os.remove(wrapper)
        self.assertEqual(self.install("--check")[0], 0)
        # Which files those are is each adapter's to state.
        self.assertEqual({name: PL.load_spec(name).retired_files for name in ("minimax", "zcode", "codex")}, {
            "minimax": (".local/bin/mm-session-letter", ".local/bin/mm-registry-env"),
            "zcode": (".local/bin/zc-letter",),
            "codex": (),
        })

    def test_another_platforms_install_leaves_the_retired_hooks_alone(self) -> None:
        self.old_hooks()
        installer = PL.JsonHookInstaller(path=os.path.join(".minimax", "hooks.json"), events={"SessionStart": 20})
        out = io.StringIO()
        with mock.patch.object(PL, "load_adapter", return_value=SimpleNamespace(INSTALL=installer, SPEC=self.spec)):
            self.assertEqual(PL.install_main(["--platform", "codex"], self.env(), out), 0)
        self.assertEqual(json.dumps(self.hooks()).count("mm-session-letter"), 3)

    # ---- a chat the retired client lettered, in a place of its own ----

    def test_a_chat_the_retired_client_lettered_gets_its_note_from_that_clients_record(self) -> None:
        held = {"s-0001": {"label": "QQ", "location": "mac", "title": "Fix the build", "seen": 12.5}}
        asked: list[str] = []

        def retired_note(env, sid):
            asked.append(sid)
            return held.get(sid)

        spec = make_spec(events={**PL.DEFAULT_EVENTS, "Stop": "turn"}, retired_note=retired_note)
        chat = PL.Chat(spec, self.env(), "mac", "s-0001", now=99.0)
        note = chat.read()
        self.assertEqual(note, {
            "session_id": "s-0001", "platform": "codex", "state": "open", "label": "QQ", "labels": ["QQ"],
            "location": "mac", "title": "Fix the build", "titled": True, "placeholder": "QQ.1.M: New Chat",
            "touched_at": 0, "updated_at": 12.5})
        with open(chat.path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), note)  # saved, so the record is asked once
        self.assertEqual((chat.read(), asked), (note, ["s-0001"]))
        # Nothing to adopt, or something that is not a letter at a fleet location, adopts nothing.
        for sid, old in (("s-0002", None), ("s-0003", {"label": "qq", "location": "mac"}),
                         ("s-0004", {"label": "QQ", "location": "laptop"}), ("s-0005", "QQ"),
                         ("s-0006", {"label": 7})):
            held[sid] = old
            self.assertEqual(PL.Chat(spec, self.env(), "mac", sid, now=99.0).read(), {}, sid)
        held["s-0007"] = {"label": "QR"}  # no location in the record:  the chat's own
        self.assertEqual(PL.Chat(spec, self.env(), "server", "s-0007", now=99.0).read()["location"], "server")
        broken = make_spec(retired_note=mock.Mock(side_effect=OSError("gone")))
        self.assertEqual(PL.Chat(broken, self.env(), "mac", "s-0008", now=99.0).read(), {})
        # A chat that has a note is never asked about, and a spec with no such record never asks.
        asked.clear()
        chat.write(dict(note, title="Other words"))
        self.assertEqual((chat.read()["title"], asked), ("Other words", []))
        self.assertEqual(PL.Chat(self.spec, self.env(), "mac", "s-0009", now=99.0).read(), {})

    def test_an_adopted_chat_is_attached_at_its_next_turn_end(self) -> None:
        # The chat was open when this client took over:  no start event will come for it, only the end of a turn.
        written: list[str] = []
        spec = make_spec(platform="faux", source="faux-hook", display="Faux",
                         events={**PL.DEFAULT_EVENTS, "Stop": "turn"},
                         title_writer=lambda request: written.append(request.title) or True, title_in_output=False,
                         current_title=lambda payload, env=None: "Fix the build",  # the app dropped the letter
                         retired_note=lambda env, sid: {"label": label, "location": "mac", "title": "Fix the build"})
        code, answer = self.registry("register", "--platform", "faux", "--location", "mac", "--session-id", "s-0001",
                                     "--seat", "CODEX", "--source", "old-client")
        self.assertEqual(code, 0, answer)
        label = answer["label"]  # the retired client's record holds the letter the registry gave the chat
        out = io.StringIO()
        PL.hook(spec, self.env(), io.StringIO(json.dumps({"hook_event_name": "Stop", "session_id": "s-0001"})),
                out, platform="darwin")
        with open(os.path.join(self.state, "CODEX", "letters", "s-0001.json")) as fh:
            note = json.load(fh)
        self.assertEqual((note["state"], note["label"], note["platform"]), ("open", label, "faux"))
        self.assertEqual(written, ["%sFix the build" % lead(label, location="mac")])  # the letter is back on its title
        # Without the retired client's record the same turn end does nothing:  the chat never started here.
        bare = make_spec(platform="faux", source="faux-hook", display="Faux",
                         events={**PL.DEFAULT_EVENTS, "Stop": "turn"})
        PL.hook(bare, self.env(), io.StringIO(json.dumps({"hook_event_name": "Stop", "session_id": "s-0002"})),
                out, platform="darwin")
        self.assertFalse(os.path.exists(os.path.join(self.state, "CODEX", "letters", "s-0002.json")))


class ShowTests(Base):
    """`simple-chat letter show` with no flags prints the note of the chat this shell runs in, found the way
    `request` finds it:  by the spec's own reader, then its session id variables."""

    def setUp(self) -> None:
        super().setUp()
        self.spec = make_spec(platform="faux", source="faux-hook", display="Faux",
                              session_env=("FAUX_SESSION_ID",))
        patch = mock.patch.dict(PL.SPECS, {"faux": self.spec})
        patch.start()
        self.addCleanup(patch.stop)
        PL.hook(self.spec, self.env(), io.StringIO(json.dumps(
            {"hook_event_name": "SessionStart", "session_id": "s-0001", "source": "startup"})), io.StringIO(),
            platform="darwin")

    def show(self, *argv: str, **env: str) -> tuple[int, dict]:
        out = io.StringIO()
        code = PL.main(["show", *argv], env=self.env(**env), stdout=out, stderr=out)
        return code, json.loads(out.getvalue())

    def test_no_flags_finds_this_shells_chat(self) -> None:
        code, note = self.show(FAUX_SESSION_ID="s-0001")
        self.assertEqual((code, note["session_id"], note["platform"], note["state"]), (0, "s-0001", "faux", "open"))
        self.assertRegex(note["label"], PAIR)
        self.assertEqual(self.show(AGENT_SESSION="s-0001")[1], note)  # the fleet's own name for it works too
        self.assertEqual(self.show("--session-id", "s-0001")[1], note)  # and a chat named by its id, on any platform
        self.assertEqual(self.fake.requests[1:], [])  # no network:  the note alone

    def test_a_platform_named_without_a_session_id_uses_the_same_variables(self) -> None:
        code, note = self.show("--platform", "faux", FAUX_SESSION_ID="s-0001")
        self.assertEqual((code, note["session_id"]), (0, "s-0001"))
        self.assertEqual(self.show("--platform", "faux", AGENT_SESSION="s-0001")[0], 0)
        self.assertEqual(self.show("--platform", "faux", "--session-id", "s-0001")[1], note)

    def test_no_chat_here_says_so(self) -> None:
        code, answer = self.show()
        self.assertEqual(code, 1)
        self.assertIn("no chat with a letter note runs in this shell", answer["error"])
        code, answer = self.show(FAUX_SESSION_ID="s-0404")  # a stray variable names no note
        self.assertEqual(code, 1)
        code, answer = self.show("--session-id", "s-0404")
        self.assertEqual((code, "no chat with the session id s-0404" in answer["error"]), (1, True))
        self.assertEqual(self.show("--platform", "faux")[0], 2)  # a platform named, and no session id anywhere
        self.assertEqual(self.show("--platform", "faux", "--session-id", "s-0404"),
                         (1, {"session_id": "s-0404", "letter": None}))
        self.assertEqual(self.show("--platform", "nosuch", "--session-id", "s-0001")[0], 2)


class DurableWriteTests(Base):
    """Flush file content before replacing a note, stamp or hook file.  On POSIX, also flush the directory."""

    @contextmanager
    def writes(self):
        """What happens to files while this is open, in order:  ("file", None) and ("folder", its (device, inode))
        for an fsync, ("replace", the destination) for a rename."""
        seen: list[tuple[str, object]] = []
        real_fsync, real_replace = os.fsync, os.replace

        def fsync(fd):
            info = os.fstat(fd)
            is_folder = stat.S_ISDIR(info.st_mode)
            seen.append(("folder", (info.st_dev, info.st_ino)) if is_folder else ("file", None))
            return real_fsync(fd)

        def replace(src, dst):
            seen.append(("replace", dst))
            return real_replace(src, dst)

        with mock.patch.object(PL.os, "fsync", fsync), mock.patch.object(PL.os, "replace", replace):
            yield seen

    def folder_id(self, path: str) -> tuple[int, int]:
        info = os.stat(os.path.dirname(path))
        return info.st_dev, info.st_ino

    def write_events(self, path: str) -> list[tuple[str, object]]:
        events: list[tuple[str, object]] = [("file", None), ("replace", path)]
        if os.name != "nt":  # Windows cannot open a directory for fsync.
            events.append(("folder", self.folder_id(path)))
        return events

    def test_a_note_is_fsynced_renamed_and_then_its_folder_is_fsynced(self) -> None:
        chat = PL.Chat(self.spec, self.env(), "mac", "s-0001", now=1.0)
        with self.writes() as seen:
            self.assertTrue(chat.write({"state": "open", "label": "AA"}))
        self.assertEqual(seen, self.write_events(chat.path))
        self.assertEqual(chat.read()["label"], "AA")

    def test_a_note_is_not_written_through_a_link_in_its_folder_path(self) -> None:
        outside = os.path.join(self.tmp.name, "outside")
        os.makedirs(outside)
        chat = PL.Chat(self.spec, self.env(), "mac", "s-0001", now=1.0)
        folder = os.path.dirname(chat.path)
        os.makedirs(os.path.dirname(folder))
        os.symlink(outside, folder)  # the `letters` folder is a link
        self.assertFalse(chat.write({"state": "open", "label": "AA"}))
        self.assertEqual(os.listdir(outside), [])  # nothing went through the link
        os.unlink(folder)
        seat_dir = os.path.dirname(folder)
        os.rmdir(seat_dir)
        os.symlink(outside, seat_dir)  # the seat's folder above it is a link
        self.assertFalse(chat.write({"state": "open", "label": "AA"}))
        self.assertEqual(os.listdir(outside), [])
        os.unlink(seat_dir)
        self.assertTrue(chat.write({"state": "open", "label": "AA"}))  # a real folder is written as before

    def test_a_note_whose_folder_cannot_be_flushed_is_not_called_saved(self) -> None:
        chat = PL.Chat(self.spec, self.env(), "mac", "s-0001", now=1.0)
        with mock.patch.object(PL, "_sync_folder", side_effect=OSError("no fsync here")):
            self.assertFalse(chat.write({"state": "open", "label": "AA"}))  # and nothing is raised into the hook
        self.assertEqual(os.listdir(os.path.dirname(chat.path)), ["s-0001.json"])  # no temporary file is left

    def test_the_gone_stamp_is_written_the_same_way(self) -> None:
        path = PL.gone_stamp_path(self.env(), "CODEX", "codex", "mac")
        with self.writes() as seen:
            self.assertTrue(PL._save_json(path, {"at": 1.0}))
        self.assertEqual(seen, self.write_events(path))

    def test_a_hook_file_is_fsynced_renamed_and_then_its_folder_is_fsynced(self) -> None:
        # The file is written where the path really leads (a link in the way is written through).
        path = os.path.realpath(os.path.join(self.home, ".claude", "settings.json"))
        out = io.StringIO()
        with self.writes() as seen:
            self.assertEqual(PL.install_main(["--platform", "claude"], self.env(), out), 0)
        expected = self.write_events(path)
        self.assertEqual(seen[-len(expected):], expected)
        # The same holds when the file is there already (it is backed up first, then replaced).
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"hooks": {}}, fh)
        with self.writes() as seen:
            self.assertEqual(PL.install_main(["--platform", "claude"], self.env(), out), 0)
        self.assertEqual(seen[-len(expected):], expected)
        # A folder that cannot be flushed is an install that failed, not one reported as done.
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"hooks": {}}, fh)
        with mock.patch.object(PL, "_sync_folder", side_effect=OSError("no fsync here")), self.assertRaises(OSError):
            PL.install_main(["--platform", "claude"], self.env(), out)


class InstallTests(Base):
    def installer(self, **over) -> PL.JsonHookInstaller:
        args = dict(path=".codex/hooks.json", events={"SessionStart": 20, "UserPromptSubmit": 15, "SessionEnd": 15},
                    trust="re-trust the new hook entries")
        args.update(over)
        return PL.JsonHookInstaller(**args)

    def run_install(self, installer=None, **opts) -> tuple[int, dict]:
        out = io.StringIO()
        options = PL.InstallOptions(**dict({"platform": "codex"}, **opts))
        code = PL.install_json_hooks(installer or self.installer(), options, {"HOME": self.home}, out)
        return code, json.loads(out.getvalue())

    def hooks_path(self) -> str:
        return os.path.join(self.home, ".codex", "hooks.json")

    def load(self) -> dict:
        with open(self.hooks_path()) as fh:
            return json.load(fh)

    def seed(self, doc: dict, mode: int = 0o640) -> None:
        os.makedirs(os.path.dirname(self.hooks_path()), exist_ok=True)
        with open(self.hooks_path(), "w") as fh:
            json.dump(doc, fh)
        os.chmod(self.hooks_path(), mode)

    def test_legacy_metadata_is_adapter_declared_and_the_migrated_hook_registers(self) -> None:
        spec = make_spec(retired_env={"--location": "OLD_LOCATION", "--mac-ssh": "OLD_DESTINATION"})
        foreign = {"hooks": [{"type": "command", "command": "simple-chat letter hook"}]}
        legacy = {"OLD_LOCATION": "server", "OLD_DESTINATION": "fixture@mac",
                  "CLAUDE_LETTER_LOCATION": "mac", "CLAUDE_LETTER_REMOTE": "other@mac"}
        self.seed({"env": legacy, "hooks": {"SessionStart": [foreign]}})
        with mock.patch.dict(PL.SPECS, {"codex": spec}):
            self.assertEqual(self.run_install()[0], 0)
            doc = self.load()
            self.assertEqual(doc["env"], legacy)
            self.assertEqual(doc["hooks"]["SessionStart"][0], foreign)
            command = PL.installed_command(doc["hooks"]["SessionStart"][1], "codex")
            self.assertEqual(PL._flag(command, "--location"), "server")
            self.assertEqual(PL._flag(command, "--mac-ssh"), "fixture@mac")
            self.assertEqual(self.run_install()[1]["changed"], [])
            out, err = io.StringIO(), io.StringIO()
            transport = Calls(self)
            self.assertEqual(PL.main(command[1:], env=self.env(SESSION_LETTER_RECONCILE="0"),
                                     stdin=io.StringIO(json.dumps({"hook_event_name": "SessionStart",
                                                                  "session_id": "migrated", "source": "startup"})),
                                     stdout=out, stderr=err, transport=transport), 0)
            self.assertEqual(err.getvalue(), "")
            self.assertIsNotNone(self.lookup("migrated", location="server"))
            self.assertIsNone(self.lookup("migrated", location="mac"))
            self.assertTrue(self.fake.requests)

    def test_explicit_and_installed_flags_win_over_legacy_metadata(self) -> None:
        spec = make_spec(retired_env={"--location": "OLD_LOCATION", "--mac-ssh": "OLD_DESTINATION"})
        self.seed({"env": {"OLD_LOCATION": "mac", "OLD_DESTINATION": "old@mac"}})
        with mock.patch.dict(PL.SPECS, {"codex": spec}):
            self.assertEqual(self.run_install(location="server", mac_ssh="current@mac")[0], 0)
            self.assertEqual(self.run_install()[1]["changed"], [])
            command = PL.installed_command(self.load()["hooks"]["SessionStart"][0], "codex")
            self.assertEqual(PL._flag(command, "--location"), "server")
            self.assertEqual(PL._flag(command, "--mac-ssh"), "current@mac")

    def test_invalid_or_other_adapter_legacy_metadata_is_not_migrated(self) -> None:
        declared = make_spec(retired_env={"--location": "OLD_LOCATION", "--mac-ssh": "OLD_DESTINATION"})
        for index, (spec, legacy) in enumerate((
            (declared, {"OLD_LOCATION": "elsewhere", "OLD_DESTINATION": "-oProxyCommand=bad"}),
            (declared, {"OLD_LOCATION": ["server"], "OLD_DESTINATION": {"host": "mac"}}),
            (declared, {"OLD_LOCATION": "SERVER", "OLD_DESTINATION": "one two"}),
            (declared, {"CLAUDE_LETTER_LOCATION": "server", "CLAUDE_LETTER_REMOTE": "other@mac"}),
            (make_spec(), {"OLD_LOCATION": "server", "OLD_DESTINATION": "other@mac", "": "server"}),
        )):
            with self.subTest(case=index), mock.patch.dict(PL.SPECS, {"codex": spec}):
                self.seed({"env": legacy})
                self.assertEqual(self.run_install()[0], 0)
                command = PL.installed_command(self.load()["hooks"]["SessionStart"][0], "codex")
                self.assertEqual(PL._flag(command, "--location"), "")
                self.assertEqual(PL._flag(command, "--mac-ssh"), "")


    def test_windows_aws_reserve_respects_the_cap_and_the_inherited_location(self) -> None:
        installer = self.installer(timeout_cap=22)
        with mock.patch.object(PL.sys, "platform", "win32"), mock.patch.object(
            PL.sys, "executable", "C:/Python/python.exe"
        ), mock.patch.object(
            PL, "checkout_script", return_value="C:/Fleet Tools/scripts/platform-letter"
        ):
            for where in ("", "mac", "server"):
                self.assertIs(installer.for_host("codex", where), installer)
            self.assertEqual(self.installer().for_host("codex", "aws").events["SessionStart"], 25)
            self.assertEqual(self.run_install(installer, location="aws", registry_ssh="user@operator.test")[0], 0)
            entry = self.load()["hooks"]["SessionStart"][0]["hooks"][0]
            self.assertEqual(entry["timeout"], 22)
            self.assertEqual(self.run_install(installer)[1]["changed"], [])
            self.assertEqual(self.run_install(installer, check=True)[0], 0)

    def test_the_installer_refuses_a_timeout_the_runtime_would_reject(self) -> None:
        # A runtime that refuses the timeout never runs the hook, so the installer writes nothing at all.
        code, out = self.run_install(self.installer(events={"SessionStart": 20}, timeout_cap=10), platform="faux")
        self.assertEqual(code, 1)
        self.assertEqual(out["refused"], "timeout_over_cap")
        self.assertEqual((out["cap"], out["timeouts"]), (10, {"SessionStart": 20}))
        self.assertFalse(os.path.exists(self.hooks_path()))

    def test_check_names_a_longer_installed_timeout_and_the_entry_is_not_current(self) -> None:
        # The entry is installed and reads as right, and the runtime refuses its timeout:  it is not current, and the
        # answer says which timeout the runtime would not take.
        installer = self.installer(events={"SessionStart": 10}, timeout_cap=10)
        self.assertEqual(self.run_install(installer, platform="faux")[0], 0)
        doc = self.load()
        for group in doc["hooks"]["SessionStart"]:
            for hook in group["hooks"]:
                hook["timeout"] = 20
        self.seed(doc)
        code, out = self.run_install(installer, platform="faux", check=True)
        self.assertEqual(code, 1)
        self.assertEqual(out["over_cap"], {"SessionStart": [20]})
        self.assertFalse(out["current"]["SessionStart"])

    def test_an_install_replaces_a_longer_installed_timeout(self) -> None:
        # The entry the runtime refuses is replaced in place by one it runs.
        installer = self.installer(events={"SessionStart": 10}, timeout_cap=10)
        self.assertEqual(self.run_install(installer, platform="faux")[0], 0)
        doc = self.load()
        for group in doc["hooks"]["SessionStart"]:
            for hook in group["hooks"]:
                hook["timeout"] = 20
        self.seed(doc)
        code, out = self.run_install(installer, platform="faux")
        self.assertEqual((code, out["changed"]), (0, ["SessionStart"]))
        self.assertEqual(self.run_install(installer, platform="faux", check=True)[0], 0)
        for group in self.load()["hooks"]["SessionStart"]:
            for hook in group["hooks"]:
                self.assertEqual(hook["timeout"], 10)

    def test_install_is_idempotent_keeps_other_hooks_and_removes_cleanly(self) -> None:
        other = {"hooks": [{"type": "command", "command": "/x/guard.py", "timeout": 5}]}
        self.seed({"features": {"hooks": True}, "hooks": {"SessionStart": [other]}})
        code, out = self.run_install(location="server")
        self.assertEqual((code, sorted(out["changed"])), (0, ["SessionEnd", "SessionStart", "UserPromptSubmit"]))
        self.assertEqual(out["trust"], "re-trust the new hook entries")
        self.assert_mode(out["backup"], 0o600)  # a backup is private whatever the source
        self.assert_mode(self.hooks_path(), 0o640)  # the file keeps its own mode
        doc = self.load()
        self.assertEqual(doc["features"], {"hooks": True})
        self.assertEqual(doc["hooks"]["SessionStart"][0], other)
        entry = doc["hooks"]["SessionEnd"][0]["hooks"][0]
        self.assertEqual(
            entry["command"],
            self.launcher() + " hook --platform codex --location server",
        )
        self.assertEqual(entry["timeout"], 15)
        again = self.run_install(location="server")[1]
        self.assertEqual((again["changed"], "trust" in again), ([], False))
        bare_again = self.run_install()[1]  # no flags: the installed ones are kept
        self.assertEqual(bare_again["changed"], [])
        code, check = self.run_install(check=True)
        self.assertEqual((code, all(check["installed"].values()), all(check["current"].values())), (0, True, True))
        self.run_install(remove=True)
        self.assertEqual(self.load()["hooks"], {"SessionStart": [other]})
        self.assertEqual(self.run_install(check=True)[0], 1)
        self.assertEqual(self.run_install(remove=True)[1]["changed"], [])

    def test_a_new_hook_added_after_ours_is_not_reordered(self) -> None:
        self.run_install()
        doc = self.load()
        later = {"hooks": [{"type": "command", "command": "/x/later.py"}]}
        doc["hooks"]["SessionStart"].append(later)
        self.seed(doc)
        self.assertEqual(self.run_install()[1]["changed"], [])
        self.assertEqual(self.load()["hooks"]["SessionStart"][1], later)

    def test_an_outdated_entry_is_replaced_in_place(self) -> None:
        self.run_install()
        doc = self.load()
        first = {"hooks": [{"type": "command", "command": "/x/first.py"}]}
        doc["hooks"]["SessionStart"].insert(0, first)
        doc["hooks"]["SessionStart"][1]["hooks"][0]["timeout"] = 1
        self.seed(doc)
        code, check = self.run_install(check=True)
        self.assertEqual((code, check["installed"]["SessionStart"], check["current"]["SessionStart"]), (1, True, False))
        self.assertEqual(self.run_install()[1]["changed"], ["SessionStart"])
        entries = self.load()["hooks"]["SessionStart"]
        self.assertEqual(entries[0], first)
        self.assertEqual(entries[1]["hooks"][0]["timeout"], 20)
        self.assertEqual(len(entries), 2)

    def test_only_this_platforms_entries_are_ours(self) -> None:
        self.run_install(platform="opencode", installer=self.installer(path=".codex/hooks.json"))
        self.run_install()
        self.assertEqual(len(self.load()["hooks"]["SessionStart"]), 2)
        self.run_install(remove=True)
        entries = self.load()["hooks"]["SessionStart"]
        self.assertEqual(len(entries), 1)
        self.assertIn("--platform opencode", entries[0]["hooks"][0]["command"])
        self.assertIsNone(PL.installed_command({"command": "platform-letter hook --platform codexx"}, "codex"))
        self.assertIsNone(PL.installed_command({"command": "platform-letter registry --platform codex"}, "codex"))
        self.assertIsNone(PL.installed_command({"command": "'unclosed"}, "codex"))
        self.assertIsNotNone(PL.installed_command({"deep": [{"command": "/p/platform-letter hook --platform=codex"}]}, "codex"))
        # Only a hook's own `command` is a command:  any other text of an entry, a matcher or a description, is not.
        self.assertIsNone(PL.installed_command({"deep": [{"cmd": "/p/platform-letter hook --platform=codex"}]}, "codex"))
        self.assertIsNone(PL.installed_command({"matcher": "platform-letter hook --platform codex", "hooks": []}, "codex"))

    def test_a_hook_file_that_is_a_link_is_written_through_and_stays_a_link(self) -> None:
        elsewhere = os.path.join(self.home, "dotfiles")
        os.makedirs(elsewhere)
        real = os.path.join(elsewhere, "hooks.json")
        with open(real, "w", encoding="utf-8") as fh:
            json.dump({"features": {"hooks": True}, "hooks": {}}, fh)
        os.chmod(real, 0o640)
        os.makedirs(os.path.dirname(self.hooks_path()), exist_ok=True)
        os.symlink(real, self.hooks_path())
        code, out = self.run_install(location="server")
        self.assertEqual(code, 0, out)
        self.assertTrue(os.path.islink(self.hooks_path()))  # still a link, to the same file
        self.assertEqual(os.path.realpath(self.hooks_path()), os.path.realpath(real))
        with open(real, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(doc["features"], {"hooks": True})
        self.assertIn("SessionStart", doc["hooks"])  # the real file holds the new entries
        self.assert_mode(real, 0o640)  # and keeps its mode
        self.assertEqual(sorted(n for n in os.listdir(elsewhere) if n.startswith(".letter-")), [])
        code, out = self.run_install(location="server", remove=True)
        self.assertEqual(code, 0, out)
        self.assertTrue(os.path.islink(self.hooks_path()))
        with open(real, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["hooks"], {})

    def test_a_matcher_or_description_that_names_our_command_never_gets_another_tools_hook_deleted(self) -> None:
        mine = "platform-letter hook --platform minimax"
        retired = "mm-session-letter hook-pre-tool-use"
        theirs = {"type": "command", "command": "/x/other-tool.py", "timeout": 5}
        groups = {
            "SessionStart": [{"matcher": mine, "description": mine, "hooks": [dict(theirs)]}],
            "PreToolUse": [{"matcher": retired, "description": retired, "hooks": [dict(theirs, note=retired)]}],
            "Stop": [dict(theirs, description=mine)],
        }
        installer = self.installer(path=".minimax/hooks.json", events={"SessionStart": 20, "Stop": 15})
        path = os.path.join(self.home, ".minimax", "hooks.json")
        os.makedirs(os.path.dirname(path))
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"hooks": groups}, fh)

        def theirs_left() -> list[str]:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)["hooks"]
            return sorted(
                "%s:%s" % (event, hook["command"])
                for event, entries in doc.items()
                for group in entries
                for hook in (group.get("hooks") or [group])
                if hook["command"] == "/x/other-tool.py"
            )

        want = ["PreToolUse:/x/other-tool.py", "SessionStart:/x/other-tool.py", "Stop:/x/other-tool.py"]
        out = io.StringIO()
        self.assertEqual(PL.install_json_hooks(installer, PL.InstallOptions("minimax"), {"HOME": self.home}, out), 0)
        self.assertEqual(theirs_left(), want)  # the install added its own entries and took nothing of theirs
        out = io.StringIO()
        self.assertEqual(PL.install_json_hooks(installer, PL.InstallOptions("minimax", remove=True), {"HOME": self.home}, out), 0)
        self.assertEqual(theirs_left(), want)  # and a remove took only its own

    def test_a_file_the_installer_does_not_understand_is_refused_untouched(self) -> None:
        for bad in ({"hooks": ["x"]}, {"hooks": {"SessionStart": "x"}}, ["x"]):
            self.seed(bad)
            for opts in ({"location": "server"}, {"check": True}, {"remove": True}):
                code, out = self.run_install(**opts)
                self.assertEqual(code, 2, (bad, opts))
                self.assertIn("error", out)
            self.assertEqual(self.load(), bad)
        with open(self.hooks_path(), "w") as fh:
            fh.write("{not json")
        self.assertEqual(self.run_install()[0], 2)
        for opts in ({"location": "cloud"},):
            self.assertEqual(self.run_install(**opts)[0], 2, opts)

    def test_a_null_hooks_field_reads_as_empty(self) -> None:
        self.seed({"hooks": None})
        self.assertEqual(self.run_install()[0], 0)

    def test_install_creates_a_private_folder_and_file(self) -> None:
        fresh = os.path.join(self.tmp.name, "fresh-home")
        out = io.StringIO()
        self.assertEqual(
            PL.install_json_hooks(self.installer(), PL.InstallOptions("codex", "mac"), {"HOME": fresh}, out), 0
        )
        path = os.path.join(fresh, ".codex", "hooks.json")
        self.assert_mode(os.path.dirname(path), 0o700)
        self.assert_mode(path, 0o600)
        self.assertEqual(json.loads(out.getvalue())["backup"], "")  # nothing to back up

    def test_the_hook_file_is_never_written_through_a_planted_symlink(self) -> None:
        victim = os.path.join(self.tmp.name, "victim")
        with open(victim, "w") as fh:
            fh.write("keep me")
        fresh = os.path.join(self.tmp.name, "planted-home")
        path = os.path.join(fresh, ".codex", "hooks.json")
        os.makedirs(os.path.dirname(path))
        os.symlink(victim, path + ".letter.tmp")  # the fixed name the installer used to write through
        out = io.StringIO()
        self.assertEqual(
            PL.install_json_hooks(self.installer(), PL.InstallOptions("codex", "mac"), {"HOME": fresh}, out), 0
        )
        with open(victim) as fh:
            self.assertEqual(fh.read(), "keep me")
        self.assertTrue(os.path.exists(path))
        self.assert_mode(path, 0o600)

    def test_check_and_remove_on_an_absent_file_write_nothing(self) -> None:
        self.assertEqual(self.run_install(check=True)[0], 1)
        code, result = self.run_install(remove=True)
        self.assertEqual(Path(result.pop("path")), Path(self.hooks_path()))
        self.assertEqual((code, result), (0, {"platform": "codex", "changed": []}))
        self.assertFalse(os.path.exists(self.hooks_path()))

    def test_a_file_of_named_groups(self) -> None:
        installer = PL.JsonHookInstaller(
            path=".gemini/config/hooks.json", events={"SessionStart": 20, "SessionEnd": 15},
            locate=PL.named_group("session-letter", enabled=True),
            build=lambda command, timeout, event: {"command": command, "timeout_ms": timeout * 1000},
        )
        path = os.path.join(self.home, ".gemini", "config", "hooks.json")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as fh:
            json.dump({"lane-guard": {"enabled": True, "PreToolUse": [{"command": "/x"}]}}, fh)
        self.assertEqual(self.run_install(installer, platform="antigravity")[0], 0)
        with open(path) as fh:
            doc = json.load(fh)
        self.assertEqual(doc["lane-guard"], {"enabled": True, "PreToolUse": [{"command": "/x"}]})
        self.assertTrue(doc["session-letter"]["enabled"])
        self.assertEqual(doc["session-letter"]["SessionEnd"][0]["timeout_ms"], 15000)
        self.assertEqual(self.run_install(installer, platform="antigravity")[1]["changed"], [])
        self.run_install(installer, platform="antigravity", remove=True)
        with open(path) as fh:
            self.assertEqual(json.load(fh)["lane-guard"]["PreToolUse"], [{"command": "/x"}])

    def test_a_file_that_is_all_ours_goes_when_the_last_hook_does(self) -> None:
        installer = self.installer(path=".grok/hooks/session-letter.json", whole_file=True)
        path = os.path.join(self.home, ".grok", "hooks", "session-letter.json")
        self.assertEqual(self.run_install(installer, platform="grok")[0], 0)
        self.assertTrue(os.path.exists(path))
        out = self.run_install(installer, platform="grok", remove=True)[1]
        self.assertTrue(out["removed_file"])
        self.assertFalse(os.path.exists(path))
        self.assert_mode(out["backup"], 0o600)

    def ours(self, timeout: int = 1, platform: str = "codex") -> dict:
        command = "%s hook --platform %s" % (self.launcher(), platform)
        return {"type": "command", "command": command, "timeout": timeout}

    def test_a_group_that_holds_another_tools_hook_keeps_it_and_its_matcher(self) -> None:
        foreign = {"type": "command", "command": "/opt/other/keep-me.sh", "timeout": 5}
        group = {"matcher": "startup|resume", "hooks": [foreign, self.ours()]}
        self.seed({"hooks": {"SessionStart": [group]}})
        check = self.run_install(check=True)[1]
        self.assertEqual((check["installed"]["SessionStart"], check["current"]["SessionStart"]), (True, False))
        self.assertEqual(self.run_install(location="server")[0], 0)
        entries = self.load()["hooks"]["SessionStart"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["matcher"], "startup|resume")  # the owner's matcher stays
        self.assertEqual(entries[0]["hooks"][0], foreign)  # and so does the other tool's hook, first
        self.assertEqual(entries[0]["hooks"][1]["timeout"], 20)  # ours is replaced where it stood
        self.assertTrue(entries[0]["hooks"][1]["command"].endswith("--location server"))
        self.assertEqual(self.run_install()[1]["changed"], [])
        code, check = self.run_install(check=True)
        self.assertEqual((code, check["current"]["SessionStart"]), (0, True))
        self.run_install(remove=True)
        self.assertEqual(self.load()["hooks"], {"SessionStart": [{"matcher": "startup|resume", "hooks": [foreign]}]})

    def test_a_group_with_only_our_hook_under_the_owners_matcher_keeps_the_matcher(self) -> None:
        self.seed({"hooks": {"SessionStart": [{"matcher": "startup", "hooks": [self.ours()]}]}})
        self.run_install()
        self.assertEqual(self.load()["hooks"]["SessionStart"][0]["matcher"], "startup")
        self.run_install(remove=True)
        self.assertNotIn("SessionStart", self.load()["hooks"])  # a group with no hook left is dropped

    def test_a_second_copy_of_our_hook_in_another_group_goes_and_the_foreign_hook_there_stays(self) -> None:
        foreign = {"type": "command", "command": "/opt/other/keep-me.sh"}
        self.seed({"hooks": {"SessionStart": [{"hooks": [self.ours()]}, {"hooks": [self.ours(), foreign]}]}})
        self.run_install()
        self.assertEqual(
            [[h["command"] for h in g["hooks"]] for g in self.load()["hooks"]["SessionStart"]],
            [[self.launcher() + " hook --platform codex"], ["/opt/other/keep-me.sh"]],
        )

    def test_a_whole_file_adapter_keeps_a_file_that_still_holds_other_hooks(self) -> None:
        installer = self.installer(path=".grok/hooks/session-letter.json", whole_file=True)
        path = os.path.join(self.home, ".grok", "hooks", "session-letter.json")
        os.makedirs(os.path.dirname(path))
        foreign = {"hooks": [{"type": "command", "command": "/opt/other/keep-me.sh"}]}
        with open(path, "w") as fh:
            json.dump({"hooks": {"PreToolUse": [foreign]}}, fh)
        self.assertEqual(self.run_install(installer, platform="grok")[0], 0)
        out = self.run_install(installer, platform="grok", remove=True)[1]
        self.assertNotIn("removed_file", out)
        with open(path) as fh:
            self.assertEqual(json.load(fh), {"hooks": {"PreToolUse": [foreign]}})

    def test_two_rewrites_in_one_moment_keep_the_original_backup(self) -> None:
        foreign = {"hooks": [{"type": "command", "command": "/opt/other/keep-me.sh"}]}
        self.seed({"features": {"hooks": True}, "hooks": {"SessionStart": [foreign]}})
        with open(self.hooks_path(), "rb") as fh:
            original = fh.read()
        real = PL.datetime
        frozen = types.SimpleNamespace(now=lambda tz=None: real(2026, 10, 29, 12, 0, 0, 123456, tzinfo=PL.UTC))
        with mock.patch.object(PL, "datetime", frozen):
            first = self.run_install()[1]["backup"]
            second = self.run_install(remove=True)[1]["backup"]  # the same microsecond
            third = self.run_install(location="server")[1]["backup"]
        self.assertEqual(len({first, second, third}), 3)
        with open(first, "rb") as fh:
            self.assertEqual(fh.read(), original)  # the first still holds the file as the owner left it
        with open(second, "rb") as fh:
            self.assertIn(b"platform-letter", fh.read())
        for name in (first, second, third):
            self.assert_mode(name, 0o600)

    def test_the_command_names_this_hosts_own_script(self) -> None:
        self.assertEqual(PL.command_for("/h", "codex"), self.launcher("/h") + " hook --platform codex")
        self.assertEqual(
            PL.command_for("/my home", "codex", "server"),
            self.launcher("/my home") + " hook --platform codex --location server",
        )

    def test_install_main_finds_the_adapter(self) -> None:
        module = types.SimpleNamespace(SPEC=make_spec(platform="faux", seat="FAUX"), INSTALL=self.installer())
        out = io.StringIO()
        with mock.patch.dict(sys.modules, {"simple_tools.platform_letter_faux": module}):
            code = PL.install_main(["--platform", "faux", "--location", "server"],
                                   {"HOME": self.home}, out)
        self.assertEqual(code, 0)
        self.assertIn("--platform faux --location server", json.dumps(self.load()))
        # An adapter with an installer of its own is called with the parsed options.
        seen = []
        own = types.SimpleNamespace(SPEC=make_spec(platform="faux", seat="FAUX"),
                                    install=lambda opts, env, stdout: seen.append(opts) or 7)
        with mock.patch.dict(sys.modules, {"simple_tools.platform_letter_faux": own}):
            code = PL.install_main(["--platform", "faux", "--check"], {"HOME": self.home}, io.StringIO())
        self.assertEqual((code, seen[0].check, seen[0].platform), (7, True, "faux"))
        bare = types.SimpleNamespace(SPEC=make_spec(platform="faux", seat="FAUX"))
        with mock.patch.dict(sys.modules, {"simple_tools.platform_letter_faux": bare}):
            self.assertEqual(PL.install_main(["--platform", "faux"], {"HOME": self.home}, io.StringIO()), 2)
        self.assertEqual(PL.install_main(["--platform", "nosuch"], {"HOME": self.home}, io.StringIO()), 2)


class EntryScriptTests(unittest.TestCase):
    def run_entry(self, *argv: str, stdin: str = "") -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-I", "-B", str(ENTRY), *argv], input=stdin, capture_output=True, text=True,
            timeout=60, env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        )

    def test_the_script_is_executable_and_valid_python_3_9(self) -> None:
        self.assertTrue(os.access(ENTRY, os.X_OK))
        source = ENTRY.read_text()
        self.assertTrue(source.startswith("#!/usr/bin/env python3"))
        ast.parse(source, feature_version=(3, 9))  # the part that runs first must parse on the system Python

    def test_a_hook_that_cannot_run_says_nothing_and_exits_0(self) -> None:
        for argv in (["hook"], ["hook", "--platform", "nosuch"], ["hook", "--platform", "claude"]):
            result = self.run_entry(*argv, stdin="{}")
            self.assertEqual((result.returncode, result.stdout), (0, ""), argv)

    def test_usage(self) -> None:
        result = self.run_entry("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("platform-letter", result.stdout)
        self.assertEqual(self.run_entry().returncode, 2)
        self.assertEqual(self.run_entry("nonsense").returncode, 2)

    def test_the_registry_side_on_a_host_with_no_registry_api_is_not_configured(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [sys.executable, "-I", "-B", str(ENTRY), "registry", "touch", "--platform", "codex",
                 "--location", "server", "--session-id", "s-0001"],
                capture_output=True, text=True, timeout=60,
                env={**{k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ},
                     "HOME": tmp, "USERPROFILE": tmp, "SIMPLE_TOOLS_STATE_DIR": tmp},
            )
            self.assertEqual(result.returncode, 5)
            self.assertIn("not_configured", result.stdout)
            self.assertEqual(os.listdir(tmp), [])


class HostWrapperTests(Base):
    """A hook launches without a shell profile.  Require the host wrapper on POSIX and the isolated
    interpreter and installed script on Windows, including when replacing a retired command."""

    def setUp(self) -> None:
        super().setUp()
        self.spec = make_spec(platform="faux", source="faux-hook", display="Faux")
        patch = mock.patch.dict(PL.SPECS, {"faux": self.spec})
        patch.start()
        self.addCleanup(patch.stop)

    def wrapper_path(self) -> str:
        return os.path.join(self.home, ".local", "bin", "platform-letter")

    def test_every_platforms_install_writes_the_hosts_wrapper_and_no_other_command(self) -> None:
        names = sorted(
            p.stem[len("platform_letter_") :] for p in Path(PL.__file__).parent.glob("platform_letter_*.py")
        )
        installed = []
        for name in names:
            platform = name.replace("_", "-")
            if PL.load_spec(platform) is None:
                continue
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as home:
                mine = os.path.join(home, ".local", "bin", "platform-letter")
                os.makedirs(os.path.dirname(mine))
                with open(mine, "w", encoding="utf-8") as fh:  # an install refuses a command that is not there
                    fh.write("#!/bin/sh\n")
                os.chmod(mine, 0o755)
                os.makedirs(os.path.join(home, ".config", "opencode"))  # OpenCode installs into its own folder
                os.makedirs(os.path.join(home, ".grok"))  # and Grok into its own
                env = {"HOME": home}
                if platform == "opencode":
                    from simple_tools import platform_letter_opencode as OC

                    plug = os.path.join(home, "plugin")
                    os.makedirs(plug, exist_ok=True)
                    with open(os.path.join(plug, "index.js"), "w", encoding="utf-8") as pf:
                        pf.write("//\n")
                    env[OC.ENV_PLUGIN_DIR] = plug
                for where in ("server", "mac"):
                    out = io.StringIO()
                    code = PL.install_main(["--platform", platform, "--location", where], env, out)
                    if code == 0:
                        break
                if platform == "fx":  # fx has no hook file at all:  it registers from its session store
                    self.assertEqual(code, 2)
                    continue
                self.assertEqual(code, 0, out.getvalue())
                found = []
                for folder, _, files in os.walk(home):
                    for file in files:
                        with open(os.path.join(folder, file), encoding="utf-8", errors="replace") as fh:
                            text = fh.read()
                        if os.path.basename(file).startswith("hooks.json.bak"):
                            continue
                        for old in ("zc-letter", "mm-session-letter", "operator-registry-env", "mm-registry-env"):
                            self.assertNotIn(old, text, (file, old))
                        # JSON escapes quoted launcher paths, which can include spaces.
                        plain = text.replace("\\/", "/").replace('\\"', '"')
                        for match in re.finditer(r"""platform-letter['"]?(?= hook)""", plain):
                            self.assertTrue(plain[:match.end()].endswith(self.launcher(home)), platform)
                            found.append(file)
                if found:
                    installed.append(platform)
        # The hook-file platforms are all among them, Claude, MiniMax and ZCode included.
        for platform in ("claude", "minimax", "zcode", "codex"):
            self.assertIn(platform, installed)

    def test_an_entry_that_does_not_go_through_the_wrapper_is_not_current_and_is_replaced(self) -> None:
        installer = PL.JsonHookInstaller(path=os.path.join(".faux", "hooks.json"), events={"SessionStart": 20, "Stop": 15})
        path = os.path.join(self.home, ".faux", "hooks.json")
        want = "%s hook --platform faux --location server" % self.launcher()
        os.makedirs(os.path.dirname(self.wrapper_path()), exist_ok=True)
        with open(self.wrapper_path(), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\n")
        os.chmod(self.wrapper_path(), 0o755)
        retired = (
            "/runtime/scripts/platform-letter hook --platform faux --location server",
            "python3 -I -B /runtime/scripts/platform-letter hook --platform faux --location server",
            "%s hook --platform faux --location server" % shlex.quote(
                Path(self.home, ".local", "bin", "zc-letter", "platform-letter").as_posix()),
            "/opt/homebrew/bin/python3 /runtime/scripts/platform-letter hook --platform faux",
        )

        def run(*argv: str) -> tuple[int, dict]:
            out = io.StringIO()
            with mock.patch.object(PL, "load_adapter", return_value=SimpleNamespace(INSTALL=installer, SPEC=self.spec)):
                code = PL.install_main(["--platform", "faux", *argv], {"HOME": self.home}, out)
            return code, json.loads(out.getvalue())

        def commands() -> list[str]:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)["hooks"]
            return [h["command"] for groups in doc.values() for group in groups for h in group["hooks"]]

        for command in retired:
            with self.subTest(command=command):
                os.makedirs(os.path.dirname(path), exist_ok=True)
                entry = lambda: [{"hooks": [{"type": "command", "command": command, "timeout": 20}]}]  # noqa: E731
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump({"hooks": {"SessionStart": entry(), "Stop": entry()}}, fh)
                code, answer = run("--check", "--location", "server")
                self.assertEqual(code, 1)  # an entry is installed but not current:  that is not a pass
                self.assertEqual(answer["installed"], {"SessionStart": True, "Stop": True})
                self.assertEqual(answer["current"], {"SessionStart": False, "Stop": False})
                code, answer = run("--location", "server")
                self.assertEqual(sorted(answer["changed"]), ["SessionStart", "Stop"])
                self.assertEqual(commands(), [want, want])  # replaced in place, never a second set beside it
                code, answer = run("--check", "--location", "server")
                self.assertEqual(answer["current"], {"SessionStart": True, "Stop": True})
                self.assertEqual(run("--location", "server")[1]["changed"], [])

    def run_retired(self, argv, *, wrapper: bool = True, **settings: str):
        """`simple-chat letter <argv>` as the process it is, with a fake replacement of the process."""
        calls = []

        def fake_exec(path, args, env):
            calls.append((path, args, dict(env)))
            raise SystemExit("exec")

        env = {"HOME": self.home, "PATH": "/usr/bin:/bin", **settings}
        if wrapper:
            os.makedirs(os.path.dirname(self.wrapper_path()), exist_ok=True)
            with open(self.wrapper_path(), "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\nexit 0\n")
            os.chmod(self.wrapper_path(), 0o755)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(PL, "_exec", fake_exec), \
                mock.patch.object(registry_api, "_knob_value", return_value=""):  # no test reaches Infisical
            try:
                code = PL.main(list(argv), program="simple-chat", stdin=io.StringIO(""), stdout=out, stderr=err)
            except SystemExit:
                code = "exec"
        return code, calls, out.getvalue()

    def test_the_retired_command_line_is_re_run_once_through_the_hosts_wrapper(self) -> None:
        code, calls, _ = self.run_retired(["hook"], CLAUDE_LETTER_LOCATION="server")
        self.assertEqual(code, "exec")
        (path, args, env), = calls
        self.assertEqual(path, self.wrapper_path())
        # The retired client's own words, as this client reads them:  its platform and its location flag.
        self.assertEqual(args, [self.wrapper_path(), "hook", "--platform", "claude", "--location", "server"])
        self.assertEqual(env[PL.ENV_WRAPPED], "1")
        # The same for every verb, with the arguments as given.
        code, calls, _ = self.run_retired(["gone", "--platform", "claude"])
        self.assertEqual((code, calls[0][1]), ("exec", [self.wrapper_path(), "gone", "--platform", "claude"]))
        # Once:  the process the wrapper ran says so in its environment, and is not re-run again.
        code, calls, _ = self.run_retired(["hook"], **{PL.ENV_WRAPPED: "1"})
        self.assertEqual((code, calls), (0, []))

    def test_the_retired_command_line_runs_in_this_process_without_a_wrapper_or_with_the_settings(self) -> None:
        code, calls, _ = self.run_retired(["hook"], wrapper=False)
        self.assertEqual((code, calls), (0, []))  # no wrapper on the host:  it runs as it did
        settings = {registry_api.URL_ENV: "https://registry.invalid", registry_api.KEY_VAR: "k" * 8}
        code, calls, _ = self.run_retired(["hook"], **settings)
        self.assertEqual((code, calls), (0, []))  # the environment already holds them
        # Either one missing is a hook without the settings:  the wrapper supplies both.
        code, calls, _ = self.run_retired(["hook"], **{registry_api.URL_ENV: "https://registry.invalid"})
        self.assertEqual(code, "exec")
        # The retired off switch ends it before anything is run, and a platform's own command line is not retired.
        code, calls, _ = self.run_retired(["hook"], CLAUDE_LETTER="0")
        self.assertEqual((code, calls), (0, []))
        with mock.patch.object(PL, "_exec", side_effect=OSError("cannot run")):
            code, calls, _ = self.run_retired(["--help"])
        self.assertEqual(code, 0)

    def test_a_wrapper_that_is_a_link_to_this_checkouts_own_script_is_not_re_run(self) -> None:
        # install.sh used to link ~/.local/bin/platform-letter straight at the checkout's script, which sets nothing.
        os.makedirs(os.path.dirname(self.wrapper_path()))
        os.symlink(PL.checkout_script(), self.wrapper_path())
        calls = []
        with mock.patch.dict(os.environ, {"HOME": self.home}, clear=True), \
                mock.patch.object(PL, "_exec", lambda *a: calls.append(a)), \
                mock.patch.object(registry_api, "_knob_value", return_value=""):
            code = PL.main(["hook"], program="simple-chat", stdin=io.StringIO(""), stdout=io.StringIO(), stderr=io.StringIO())
        self.assertEqual((code, calls), (0, []))
        # A link to a different script (the host's own wrapper, in a libexec folder) is the wrapper:  it is run.
        os.unlink(self.wrapper_path())
        other = os.path.join(self.home, "libexec", "platform-letter")
        os.makedirs(os.path.dirname(other))
        with open(other, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\n")
        os.chmod(other, 0o755)
        os.symlink(other, self.wrapper_path())
        with mock.patch.dict(os.environ, {"HOME": self.home}, clear=True), \
                mock.patch.object(PL, "_exec", lambda *a: calls.append(a)), \
                mock.patch.object(registry_api, "_knob_value", return_value=""):
            PL.main(["hook"], program="simple-chat", stdin=io.StringIO(""), stdout=io.StringIO(), stderr=io.StringIO())
        self.assertEqual(len(calls), 1)

    def test_a_wrapper_that_cannot_be_run_leaves_the_command_in_this_process(self) -> None:
        os.makedirs(os.path.dirname(self.wrapper_path()), exist_ok=True)
        with open(self.wrapper_path(), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\n")
        os.chmod(self.wrapper_path(), 0o755)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"HOME": self.home}, clear=True), mock.patch.object(
            PL, "_exec", side_effect=OSError("exec format error")
        ), mock.patch.object(registry_api, "_knob_value", return_value=""):
            code = PL.main(["hook"], program="simple-chat", stdin=io.StringIO(""), stdout=out, stderr=io.StringIO())
        self.assertEqual(code, 0)

    def test_a_hook_environment_without_the_settings_names_the_reason_and_no_value(self) -> None:
        url, key = "https://" + "u" * 12 + ".invalid", "k" * 24
        bare = {"HOME": self.home}
        reason = registry_api.configuration(bare)
        self.assertEqual(reason["configured"], False)
        self.assertIn("no URL", reason["reason"])
        self.assertIn(registry_api.URL_ENV, reason["reason"])
        only_url = registry_api.configuration({**bare, registry_api.URL_ENV: url})
        self.assertIn("no key", only_url["reason"])
        self.assertIn(registry_api.KEY_VAR, only_url["reason"])
        for answer in (reason, only_url):
            self.assertNotIn(url, json.dumps(answer))
            self.assertNotIn(key, json.dumps(answer))
        self.assertEqual(registry_api.configuration({registry_api.URL_ENV: url, registry_api.KEY_VAR: key}), {"configured": True})
        # `install --check` prints the same reason class, and the chat's context line carries it too.
        os.makedirs(os.path.join(self.home, ".local", "bin"))
        with open(self.wrapper_path(), "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\n")
        os.chmod(self.wrapper_path(), 0o755)
        installer = PL.JsonHookInstaller(path=os.path.join(".faux", "hooks.json"), events={"SessionStart": 20})
        out = io.StringIO()
        with mock.patch.object(PL, "load_adapter", return_value=SimpleNamespace(INSTALL=installer, SPEC=self.spec)):
            PL.install_main(["--platform", "faux", "--check"], {"HOME": self.home, registry_api.URL_ENV: url}, out)
        shown = json.loads(out.getvalue())["registry"]
        self.assertEqual(shown, only_url)
        self.assertNotIn(url, out.getvalue())
        start = {"hook_event_name": "SessionStart", "source": "startup", "session_id": "s-0009"}
        hook_out = io.StringIO()
        # The location is stated (a host states it, or a Mac defaults to it):  no assumption about the host's OS.
        PL.main(["hook", "--platform", "claude", "--location", "server"],
                env={**bare, "CLAUDE_CODE_ENTRYPOINT": "claude-desktop",
                                                         "SIMPLE_TOOLS_STATE_DIR": self.state, registry_api.KEY_VAR: key},
                stdin=io.StringIO(json.dumps(start)), stdout=hook_out, stderr=io.StringIO())
        context = json.loads(hook_out.getvalue())["hookSpecificOutput"]["additionalContext"]
        self.assertIn("no registry API URL is configured", context)
        self.assertIn(registry_api.URL_ENV, context)
        self.assertNotIn(key, context)


class TitleIdentityTest(unittest.TestCase):
    """AFC-974:  a chat's title always carries its whole identity, `LL.G.H: Title`, for every generation (1 included)
    and every host (M Mac, S Server, C Cloud);  the older forms ("AA: ", "AA.4: ") still read as the letter, are
    replaced and never nested, and a chat with no letter stays "??: Title"."""

    def test_generation_one_is_written(self) -> None:
        self.assertEqual(PL.compose("AA", "Fix Login", location="mac"), "AA.1.M: Fix Login")
        self.assertEqual(PL.compose("AA", "Fix Login", generation=1, location="server"), "AA.1.S: Fix Login")
        self.assertEqual(PL.label_prefix("AA"), "AA.1: ")

    def test_every_host_code(self) -> None:
        for location, host in (("mac", "M"), ("server", "S"), ("cloud", "C"), ("aws", "A")):
            with self.subTest(location=location):
                self.assertEqual(PL.compose("PP", "Words", generation=2, location=location), "PP.2.%s: Words" % host)
                note = {"state": "open", "label": "CC", "generation": 3, "location": location}
                self.assertEqual(PL.compose_note(note, "CC", ""), "CC.3.%s: New Chat" % host)
                self.assertEqual(PL.note_prefix(note), "CC.3.%s: " % host)

    def test_an_unknown_host_is_never_guessed(self) -> None:
        self.assertEqual(PL.compose("PP", "Words", generation=2), "PP.2: Words")
        self.assertEqual(PL.compose("PP", "Words", generation=2, location="moon"), "PP.2: Words")
        self.assertEqual(PL.compose_note({"label": "PP", "generation": 2}, "PP", "Words"), "PP.2: Words")
        # A generation that is not a positive whole number is generation 1, never a bare pair.
        for bad in (None, 0, -1, True, "2"):
            with self.subTest(generation=bad):
                self.assertEqual(PL.label_prefix("PP", bad, "server"), "PP.1.S: ")

    def test_old_forms_are_replaced_without_nesting(self) -> None:
        note = {"state": "open", "label": "AA", "generation": 4, "location": "server"}
        for old in ("AA: X", "AA.4: X", "AA.1: X", "AA.4.S: X", "AA.2.M: X", "AA.2.A: X"):
            with self.subTest(old=old):
                words = PL.bare(old, ("AA",))
                self.assertEqual(words, "X")
                once = PL.compose_note(note, "AA", words)
                self.assertEqual(once, "AA.4.S: X")
                self.assertEqual(PL.compose_note(note, "AA", PL.bare(once, ("AA",))), once)  # idempotent
        # A bare letter in any form is no words at all.
        for empty in ("AA:", "AA.4:", "AA.4.S:"):
            with self.subTest(empty=empty):
                self.assertEqual(PL.bare(empty, ("AA",)), "")
                self.assertEqual(PL.bare(empty), "")
        # An owner's acronym is still kept whole when the chat's letters are known.
        self.assertEqual(PL.bare("AA.4.S: PR: Review", ("AA",)), "PR: Review")
        self.assertEqual(PL.bare("PR: Review", ("AA",)), "PR: Review")
        self.assertEqual(PL.bare("AA.0.S: X", ("AA",)), "AA.0.S: X")  # generation 0 is no letter form

    def test_no_letter_is_unchanged(self) -> None:
        self.assertEqual(PL.label_prefix(PL.UNLETTERED, 3, "server"), "??: ")
        self.assertEqual(PL.compose_note({"label": "??", "generation": 2, "location": "server"}, "??", "Fix"), "??: Fix")
        self.assertEqual(PL.note_prefix({"label": "", "location": "mac"}), "??: ")

    def test_every_form_carries_the_letter(self) -> None:
        note = {"state": "open", "label": "AA", "generation": 2, "location": "server"}
        # The whole identity finishes the title (AFC-974);  an older form still carries the letter but is
        # lost to the restore, which brings it up even on a chat nobody prompts again (AFC-1009).
        for title in ("AA.2.S: Fix", "AA.7.M: Fix", "AA.2.S:"):
            with self.subTest(title=title):
                self.assertFalse(PL.letter_lost(note, title))
                self.assertTrue(PL.carries_letter(title, ("AA",)))
        for title in ("AA: Fix", "AA.2: Fix", "AA:"):
            with self.subTest(title=title):
                self.assertTrue(PL.letter_lost(note, title))
                self.assertTrue(PL.carries_letter(title, ("AA",)))
        for title in ("Fix", "AB.2.S: Fix", "AAA: Fix", "AA.2.X: Fix", "AA.0: Fix", "AA.0.S: Fix"):
            with self.subTest(title=title):
                self.assertTrue(PL.letter_lost(note, title))
                self.assertFalse(PL.carries_letter(title, ("AA",)))
        self.assertEqual(PL.title_prefix("PP.2.S: Fix"), "PP.2.S: ")
        self.assertEqual(PL.title_prefix("PP: Fix"), "PP: ")
        self.assertEqual(PL.title_prefix("??: Fix"), "??: ")
        self.assertEqual(PL.title_prefix("Fix"), "")

    def test_context_names_the_whole_prefix(self) -> None:
        spec = make_spec(platform="codex", seat="CODEX", display="Codex")
        note = {"state": "open", "label": "PP", "generation": 2, "location": "server"}
        text = PL.reminder(spec, note)
        self.assertIn('its title starts with "PP.2.S: "', text)
        self.assertNotIn('starts with "PP: "', text)
        with tempfile.TemporaryDirectory() as root:
            env = {"HOME": root}
            with mock.patch.object(PL.L, "state_root", return_value=root):
                path = PL.note_path(env, "CURSOR", "sid-1")
                os.makedirs(os.path.dirname(path))
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(note, fh)
                text = PL.untitled_context(
                    {"context": "Operator session letter: x", "label": "PP"}, env, "CURSOR", "sid-1", "Cursor", "Cursor"
                )
        self.assertIn('should start with "PP.2.S: "', text)


if __name__ == "__main__":
    unittest.main()


class LetterlessSeenTests(Base):
    """The name a platform kept over the "??" title of a chat with no letter is its own note key (`unlettered_seen`),
    not `seen`:  `seen` is read as "a rename already handled" once the chat holds a letter, and the letterless name
    must not swallow a rename to that very name."""

    def test_the_name_kept_while_letterless_is_not_a_handled_rename_once_the_chat_has_a_letter(self) -> None:
        chat = PL.Chat(self.spec, self.env(), "mac", "s-0001", now=1.0)
        note = {"state": "failed", "label": "", "title": "Gamma"}
        # A letterless chat that the platform still shows as "Alpha" is tried once for that name, in its own key.
        shown = PL.unlettered(chat, note, "Alpha", "Alpha", {"hook_event_name": "UserPromptSubmit"}, "prompt")
        self.assertEqual(note.get("unlettered_seen"), "Alpha", shown)
        self.assertNotIn("seen", note)
        answer = {"outcome": "registered", "label": "AB", "generation": 1, "record_id": "r1"}
        note = PL._apply(chat, answer, note)
        self.assertEqual((note["state"], note["label"]), ("open", "AB"))
        self.assertNotIn("unlettered_seen", note)
        # The Operator holds "Gamma";  a user who names the chat "Alpha" has renamed it:  the Operator must get the words.
        note["shown"], note["title"] = "AB: Gamma", "Gamma"
        self.assertEqual(PL._renamed(note, "Alpha")[0], "Alpha")
        # Had the name been kept in `seen`, that rename was swallowed (what the separate key prevents).
        self.assertEqual(PL._renamed(dict(note, seen="Alpha"), "Alpha"), ("", ""))
        # A name a chat started with (`seen`, set at its start) is untouched by the letter.
        kept = PL._apply(chat, answer, {"state": "failed", "label": "", "seen": "Inherited"})
        self.assertEqual(kept["seen"], "Inherited")


class EnglishTitleTests(HookTests):
    """The words a chat carries under its letter are the ones the whole fleet reads, so they are English (owner,
    Nov 18, 2026:  a Chinese title in the app is the same violation as a Chinese chat name, and a title with no
    letter prefix is invisible to the owner's scan).  A chat with no letter keeps its own name in whatever script
    its owner wrote it in, and the client stays script-neutral there."""

    # A title in a script that is not Latin, mixed with the Latin words a real chat title carries.
    FOREIGN = "排查 Zulip 到 Linear 转发内容截断"

    def titled_spec(self) -> PL.PlatformSpec:
        """A spec whose chat carries the title in the payload, the way a platform hands it over."""
        return make_spec(current_title=PL.from_payload("session_title"))

    def start_foreign(self, spec: PL.PlatformSpec, sid: str = "s-0001") -> dict | None:
        return self.hook(
            {
                "hook_event_name": "SessionStart",
                "session_id": sid,
                "source": "startup",
                "session_title": self.FOREIGN,
            },
            spec=spec,
        )

    def test_the_words_under_a_letter_are_english(self) -> None:
        self.assertEqual(PL.lettered_topic("Fix Relay Truncation"), "Fix Relay Truncation")
        self.assertEqual(PL.lettered_topic(self.FOREIGN), "")
        self.assertEqual(PL.lettered_topic("Исправь страницу входа"), "")
        self.assertEqual(PL.lettered_topic(""), "")
        # A title with no letters at all carries no language, and passes.
        self.assertEqual(PL.lettered_topic("AFC-564"), "AFC-564")

    def test_a_name_in_another_language_is_never_adopted_as_the_topic(self) -> None:
        note = {"label": "SS", "generation": 1, "location": "server", "title": "Fix Relay Truncation",
                "shown": "SS.1.S: Fix Relay Truncation"}
        self.assertEqual(PL._renamed(note, self.FOREIGN), ("", "SS.1.S: Fix Relay Truncation"))
        # A chat with no words of its own keeps its letter over the placeholder, and waits to be named, in
        # English, rather than take the foreign name.
        waiting = {"label": "SS", "generation": 1, "location": "server", "title": "", "shown": "SS.1.S: New Chat"}
        self.assertEqual(PL._renamed(waiting, self.FOREIGN), ("", "SS.1.S: New Chat"))

    def test_a_chat_that_started_in_another_language_carries_no_such_topic(self) -> None:
        spec = self.titled_spec()
        out = self.start_foreign(spec)
        label = self.label("s-0001")
        self.assertNotIn(self.FOREIGN, out["sessionTitle"])
        self.assertEqual(out["sessionTitle"], "%sNew Chat" % lead(label))
        self.assertEqual(self.note("s-0001").get("title") or "", "")
        # The registry carries no foreign title either:  it is the sheet the owner reads.
        self.assertEqual(self.lookup("s-0001").get("title") or "", "")

    def test_a_prompt_in_another_language_never_names_the_chat(self) -> None:
        spec = self.titled_spec()
        self.start_foreign(spec)
        out = self.hook(
            {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "s-0001",
                "prompt": self.FOREIGN,
                "session_title": self.FOREIGN,
            },
            spec=spec,
        )
        label = self.label("s-0001")
        self.assertNotIn(self.FOREIGN, out["sessionTitle"])
        self.assertEqual(out["sessionTitle"], "%sNew Chat" % lead(label))
        self.assertEqual(self.note("s-0001").get("title") or "", "")
        # An English prompt names the chat, under the same letter.
        out = self.hook(
            {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "s-0001",
                "prompt": "fix the zulip relay truncation",
                "session_title": self.FOREIGN,
            },
            spec=spec,
        )
        self.assertEqual(out["sessionTitle"], "%sFix the Zulip Relay Truncation" % lead(label))

    def test_a_chat_with_no_letter_keeps_its_own_name_in_its_own_script(self) -> None:
        # The client stays script-neutral for a chat that holds no letter:  the words are the owner's own.
        self.assertEqual(PL.title_from_prompt(self.FOREIGN), self.FOREIGN)

    def test_a_letterless_chat_keeps_its_own_name_on_the_chat_and_out_of_the_registry(self) -> None:
        # The hook itself, not the helper:  a chat that gets no letter shows its own name in its own
        # script, and the registry holds no title for it.
        spec = self.titled_spec()
        sent = []

        def capture(chat_self, op, title="", parent="", issues="", project="", timeout=0):
            sent.append(list(chat_self.argv(op, title, parent, issues, project)))
            return {"outcome": "failed", "state": "failed", "error": "no letter"}

        with mock.patch.object(PL.Chat, "registry", capture):
            out = self.start_foreign(spec)
        # The chat keeps its own name in its own script, under the mark a chat with no letter carries.
        self.assertEqual(out["sessionTitle"], "??: " + self.FOREIGN)
        # The registry was asked to register the chat, and every title it was given is English:  a name in
        # another script is never registered.
        self.assertTrue(sent)
        for argv in sent:
            title = next((a.split("=", 1)[1] for a in argv if a.startswith("--title=")), "")
            self.assertNotEqual(title, self.FOREIGN)
            self.assertTrue(PL.english_words(title))


class SecretTitleTests(HookTests):
    """A chat's own name is the owner's, and the app shows it;  the client keeps it in its private note and
    relays it to the registry, and neither may hold a credential (owner rule:  user-supplied text is
    secret-scanned before it is persisted or relayed)."""

    def test_a_credential_in_a_chats_own_name_is_neither_kept_nor_relayed(self) -> None:
        secret = secret_word()  # built at run time, so the source holds no key-looking literal
        spec = make_spec(current_title=PL.from_payload("session_title"))
        sent = []

        def capture(chat_self, op, title="", parent="", issues="", project="", timeout=0):
            sent.append(list(chat_self.argv(op, title, parent, issues, project)))
            return {"outcome": "failed", "state": "failed", "error": "no letter"}

        with mock.patch.object(PL.Chat, "registry", capture):
            out = self.hook(
                {
                    "hook_event_name": "SessionStart",
                    "session_id": "s-0001",
                    "source": "startup",
                    "session_title": secret,
                },
                spec=spec,
            )
        # The registry was asked to register the chat, and no title it was given carries the credential.
        self.assertTrue(sent)
        for argv in sent:
            self.assertNotIn(secret, json.dumps(argv))
            title = next((a.split("=", 1)[1] for a in argv if a.startswith("--title=")), "")
            self.assertTrue(PL.english_words(title))
        # The private note holds no credential either:  the chat waits to be named.
        note = self.note("s-0001")
        self.assertNotIn(secret, json.dumps(note))
        self.assertEqual(note.get("title") or "", "")
        # And the chat is not named after the credential.
        self.assertNotIn(secret, out["sessionTitle"])

    def test_a_stored_credential_is_refused_with_a_code(self) -> None:
        # A note that carries a credential (written before the scan, or by a path that missed it) is refused
        # at the registry write:  the registry holds no title, and the note keeps the code and not the words.
        secret = secret_word()
        spec = make_spec(current_title=PL.from_payload("session_title"))
        with mock.patch.object(PL, "_enroll", return_value={"outcome": "failed", "state": "failed"}):
            self.hook(
                {
                    "hook_event_name": "SessionStart",
                    "session_id": "s-0001",
                    "source": "startup",
                    "session_title": "Fix the relay",
                },
                spec=spec,
            )
        note = self.note("s-0001")
        note["title"] = secret
        with open(os.path.join(self.state, "CODEX", "letters", "s-0001.json"), "w") as fh:
            json.dump(note, fh)
        with mock.patch.dict(PL.SPECS, {"codex": self.spec}):
            out = io.StringIO()
            code = PL.request_main(
                ["--session-id", "s-0001"], self.server_env(), out, now=1000.0, platform="linux"
            )
        self.assertEqual(code, 0)
        note = self.note("s-0001")
        # The code names the field and says nothing about the value.
        self.assertEqual(note.get("title_refused"), "title_secret")
        self.assertNotIn(secret, json.dumps(note))
        row = self.lookup("s-0001")
        self.assertIsNotNone(row)
        self.assertEqual(row.get("title") or "", "")

    def test_a_chat_name_with_a_control_character_is_scrubbed(self) -> None:
        # The live title is compared with what the platform shows and its words are derived from it, so it is
        # scrubbed of the control characters and lone surrogates a title cannot carry.
        spec = make_spec(current_title=PL.from_payload("session_title"))
        self.hook(
            {
                "hook_event_name": "SessionStart",
                "session_id": "s-0001",
                "source": "startup",
                "session_title": "Fix the relay\x00 now",
            },
            spec=spec,
        )
        note = self.note("s-0001")
        self.assertNotIn("\x00", json.dumps(note))
        self.assertEqual(note.get("title"), "Fix the relay now")

    def test_a_refusal_names_the_field_it_came_from(self) -> None:
        # A field that holds a credential is dropped whole, and the refusal says which field it was, so a
        # consumer can tell `title` from `want`, `shown` or `inherited`.
        secret = secret_word()
        note = {"title": "Fix the relay", "want": "AA: " + secret, "shown": "AA: Fix the relay", "inherited": ""}
        safe = PL._safe_note(note)
        # The credential word goes and the rest of the field stays.
        self.assertEqual(safe.get("want"), "AA:")
        self.assertEqual(safe.get("title"), "Fix the relay")
        self.assertEqual(safe.get("title_refused"), "want_secret")
        self.assertNotIn(secret, json.dumps(safe))
        # A field that is one credential whole is recorded and cleared too.
        whole = PL._safe_note({"title": secret, "want": "", "shown": "", "inherited": ""})
        self.assertEqual(whole.get("title"), "")
        self.assertEqual(whole.get("title_refused"), "title_secret")
        self.assertNotIn(secret, json.dumps(whole))
        # A field that holds a credential among other words keeps the rest of its words.
        mixed = PL._safe_note({"title": "Fix deploy: " + secret, "want": "", "shown": "", "inherited": ""})
        self.assertEqual(mixed.get("title"), "Fix deploy:")
        self.assertEqual(mixed.get("title_refused"), "title_secret")
        self.assertNotIn(secret, json.dumps(mixed))

    def test_a_chats_own_name_is_not_cut_short(self) -> None:
        # The live title is compared with what the platform shows, so a name cut at the title limit would
        # rename the chat back to the cut name.  The name survives whole.
        name = "Fix " + " ".join(["Relay"] * 30)
        spec = make_spec(current_title=PL.from_payload("session_title"))
        self.hook(
            {
                "hook_event_name": "SessionStart",
                "session_id": "s-0001",
                "source": "startup",
                "session_title": name,
            },
            spec=spec,
        )
        self.assertEqual(self.note("s-0001").get("title"), name)


class EnglishRegistryTests(HookTests):
    """The registry is the sheet the whole fleet reads, so a name in another script never reaches it (owner,
    Nov 18, 2026:  every title this fleet writes is English).  Which path asks for the letter does not matter:
    the prompt, the rename, the turn end, an explicit ask, or a parent's own registration."""

    # A title in a script that is not Latin, mixed with the Latin words a real chat title carries.
    FOREIGN = "排查 Zulip 到 Linear 转发内容截断"

    def letterless_chat(self) -> None:
        """A chat that holds no letter, keeping its own name in its own script, the way a chat named by its
        owner in that script does."""
        spec = make_spec(current_title=PL.from_payload("session_title"))
        with mock.patch.object(PL, "_enroll", return_value={"outcome": "failed", "state": "failed"}):
            self.hook(
                {
                    "hook_event_name": "SessionStart",
                    "session_id": "s-0001",
                    "source": "startup",
                    "session_title": self.FOREIGN,
                },
                spec=spec,
            )
        self.assertEqual(self.note("s-0001").get("title"), self.FOREIGN)

    def test_the_explicit_ask_never_registers_a_name_in_another_script(self) -> None:
        # `simple-chat letter request` asks now, whatever the stamp says, and registers the chat's words.
        self.letterless_chat()
        with mock.patch.dict(PL.SPECS, {"codex": self.spec}):
            out = io.StringIO()
            code = PL.request_main(
                ["--session-id", "s-0001"], self.server_env(), out, now=1000.0, platform="linux"
            )
        self.assertEqual(code, 0)
        row = self.lookup("s-0001")
        self.assertIsNotNone(row)
        self.assertNotEqual(row.get("title"), self.FOREIGN)
        self.assertEqual(row.get("title") or "", "")
        # The chat holds a letter now, and its topic is English.
        note = self.note("s-0001")
        self.assertEqual(note.get("label"), row["label"])
        self.assertNotEqual(note.get("title"), self.FOREIGN)

    def test_a_turn_end_never_registers_a_name_in_another_script(self) -> None:
        # The end of a turn asks again for a letter, with the words the note holds.
        self.letterless_chat()
        spec = make_spec(events={**PL.DEFAULT_EVENTS, "Stop": "turn"})
        later = time.time() + PL.RETRY_SECONDS + 5  # past the stamp the failed start left
        self.hook(
            {"hook_event_name": "Stop", "session_id": "s-0001", "reason": "end_turn"},
            spec=spec,
            now=later,
        )
        row = self.lookup("s-0001")
        self.assertIsNotNone(row)
        self.assertNotEqual(row.get("title"), self.FOREIGN)
        self.assertEqual(row.get("title") or "", "")

    def test_a_parent_is_never_registered_with_a_name_in_another_script(self) -> None:
        # The parent is registered before its sub-thread, on the same sheet, with the words its note holds.
        spec = self.parent_spec()
        chat = PL.Chat(spec, self.server_env(), "server", "p-0001", now=0.0)
        self.assertTrue(chat.write({"state": "failed", "label": "", "title": self.FOREIGN}))
        self.child_start("c-0001", "p-0001", spec)
        row = self.lookup("p-0001")
        self.assertIsNotNone(row)
        self.assertNotEqual(row.get("title"), self.FOREIGN)
        self.assertEqual(row.get("title") or "", "")

    def test_a_chat_that_takes_a_letter_carries_an_english_topic(self) -> None:
        # A chat that held no letter keeps its own name in its own script;  once it holds a letter, the topic
        # it carries under that letter is English.
        self.letterless_chat()
        with mock.patch.dict(PL.SPECS, {"codex": self.spec}):
            out = io.StringIO()
            PL.request_main(["--session-id", "s-0001"], self.server_env(), out, now=1000.0, platform="linux")
        note = self.note("s-0001")
        self.assertTrue(note.get("label"))
        self.assertNotEqual(note.get("title"), self.FOREIGN)
        self.assertEqual(note.get("title") or "", "")
        # The next prompt names it, in English, under that letter.
        label = note["label"]
        out = self.hook(
            {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "s-0001",
                "prompt": "fix the zulip relay truncation",
                "session_title": "%sNew Chat" % lead(label),
            }
        )
        self.assertEqual(out["sessionTitle"], "%sFix the Zulip Relay Truncation" % lead(label))


class ReconcileHookFileTests(Base):
    """A row that gains an event leaves the host's hook file stale, and a stale file is a chat the hook never
    hears about:  the MiniMax Code host ran no UserPromptSubmit hook, so no chat was ever named under its letter
    and no sub-thread ever took a letter of its own.  The hook brings the file current itself."""

    def seed(self, events: list[str]) -> str:
        path = os.path.join(self.home, ".minimax", "hooks.json")
        folder = os.path.dirname(path)
        # The hooks directory is private:  it is made owner-only, and a parent that is a link never
        # redirects the file out of it.
        if os.path.islink(folder):
            raise AssertionError("the hooks directory is a link")
        os.makedirs(folder, mode=0o700, exist_ok=True)
        self.assertFalse(os.path.islink(folder))
        self.assert_mode(folder, 0o700)
        command = "%s hook --platform minimax" % self.launcher()
        doc = {
            "enabled": True,
            "hooks": {
                ev: [{"hooks": [{"type": "command", "command": command, "timeout": 10}]}] for ev in events
            },
        }
        with open(path, "w") as fh:
            json.dump(doc, fh)
        return path

    def load(self, path: str) -> dict:
        with open(path) as fh:
            return json.load(fh)

    def test_a_missing_event_is_added_to_the_hosts_hook_file(self) -> None:
        path = self.seed(["SessionStart", "Stop"])
        answer = PL.reconcile_hooks("minimax", {"HOME": self.home})
        self.assertEqual(
            sorted(answer["missing"]), ["SubagentStart", "SubagentStop", "UserPromptSubmit"]
        )
        doc = self.load(path)
        for ev in ("SessionStart", "Stop", "UserPromptSubmit", "SubagentStart", "SubagentStop"):
            self.assertIn(ev, doc["hooks"], ev)
        # The entries that were there keep their own timeout.
        self.assertEqual(doc["hooks"]["SessionStart"][0]["hooks"][0]["timeout"], 10)
        # A second pass finds nothing missing and leaves the file exactly as it is.
        with open(path) as fh:
            before = fh.read()
        self.assertEqual(PL.reconcile_hooks("minimax", {"HOME": self.home}), {})
        with open(path) as fh:
            self.assertEqual(fh.read(), before)

    def test_a_host_that_never_installed_the_platform_is_left_alone(self) -> None:
        self.assertEqual(PL.reconcile_hooks("minimax", {"HOME": self.home}), {})
        self.assertFalse(os.path.exists(os.path.join(self.home, ".minimax", "hooks.json")))

    def test_a_file_that_is_not_the_installers_is_left_alone(self) -> None:
        path = os.path.join(self.home, ".minimax", "hooks.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write("not json at all")
        self.assertEqual(PL.reconcile_hooks("minimax", {"HOME": self.home}), {})
        with open(path) as fh:
            self.assertEqual(fh.read(), "not json at all")

    def test_the_hook_brings_the_hosts_file_current_itself(self) -> None:
        path = self.seed(["SessionStart", "Stop"])
        PL.main(
            ["hook", "--platform", "minimax"],
            env={"HOME": self.home},
            stdin=io.StringIO(json.dumps({"hook_event_name": "SessionStart", "session_id": "s-0001"})),
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        self.assertIn("UserPromptSubmit", self.load(path)["hooks"])

    def test_a_stale_entry_is_brought_current_as_well(self) -> None:
        # An entry that is there but points at an old command looks installed and does nothing:  the
        # reconcile brings it current, the way an install does.
        path = self.seed(["SessionStart", "Stop"])
        doc = self.load(path)
        doc["hooks"]["SessionStart"][0]["hooks"][0]["command"] = (
            "/old/path/platform-letter hook --platform minimax"
        )
        with open(path, "w") as fh:
            json.dump(doc, fh)
        answer = PL.reconcile_hooks("minimax", {"HOME": self.home})
        self.assertEqual(answer["stale"], ["SessionStart"])
        # The events the file never had are missing as well, and they are added in the same pass.
        self.assertEqual(
            sorted(answer["missing"]), ["SubagentStart", "SubagentStop", "UserPromptSubmit"]
        )
        doc = self.load(path)
        self.assertEqual(
            doc["hooks"]["SessionStart"][0]["hooks"][0]["command"],
            "%s hook --platform minimax" % self.launcher(),
        )
        # Nothing is left to do, and a second pass leaves the file exactly as it is.
        with open(path) as fh:
            before = fh.read()
        self.assertEqual(PL.reconcile_hooks("minimax", {"HOME": self.home}), {})
        with open(path) as fh:
            self.assertEqual(fh.read(), before)

    def test_a_symlinked_hooks_folder_is_refused(self) -> None:
        # A host whose hooks folder is a link must not have the file written through it:  the reconcile
        # refuses the symlinked path, and the file the link points at is left exactly as it is.
        real = tempfile.mkdtemp(dir=self.tmp.name)
        self.addCleanup(shutil.rmtree, real, True)
        link = os.path.join(self.home, ".minimax")
        os.symlink(real, link)
        path = os.path.join(real, "hooks.json")
        command = "%s hook --platform minimax" % os.path.join(self.home, ".local", "bin", "platform-letter")
        doc = {
            "enabled": True,
            "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": command, "timeout": 10}]}]},
        }
        with open(path, "w") as fh:
            json.dump(doc, fh)
        answer = PL.reconcile_hooks("minimax", {"HOME": self.home})
        self.assertEqual(answer.get("refused"), "the hooks folder is a link")
        self.assertEqual(self.load(path), doc)
        # The installer refuses it as well, so a person running it by hand is told why.
        out = io.StringIO()
        code = PL.install_main(["--platform", "minimax"], {"HOME": self.home}, out)
        self.assertEqual(code, 2)
        self.assertIn("link", out.getvalue())
        self.assertEqual(self.load(path), doc)

    def test_the_reconcile_keeps_only_a_few_backups(self) -> None:
        # The reconcile runs on every hook event, and every pass that rewrites the file leaves a backup of it
        # beside it, so the copies would grow without bound.  The newest few are kept.
        path = self.seed(["SessionStart"])
        folder = os.path.dirname(path)
        for n in range(6):
            with open(os.path.join(folder, "hooks.json.bak-letter-2026111%s000000Z" % n), "w") as fh:
                fh.write("{}")
        PL.reconcile_hooks("minimax", {"HOME": self.home})
        left = sorted(n for n in os.listdir(folder) if n.startswith("hooks.json.bak-letter-"))
        self.assertLessEqual(len(left), 3)
        self.assertIn("UserPromptSubmit", self.load(path)["hooks"])

    def test_the_trust_step_is_pending_from_the_first_pass_that_writes_it(self) -> None:
        # A platform whose runtime trusts an entry by hash:  the step is the owner's, and the answer says
        # it is still pending from the first pass that wrote the marker.
        path = self.seed(["SessionStart"])
        adapter = types.SimpleNamespace(
            INSTALL=PL.JsonHookInstaller(
                path=os.path.join(".minimax", "hooks.json"),
                events={"SessionStart": 20},
                trust="run the trust step",
            )
        )
        with mock.patch.object(PL, "load_adapter", return_value=adapter):
            answer = PL.reconcile_hooks("minimax", {"HOME": self.home})
        self.assertTrue(answer["trust_pending"])
        self.assertEqual(answer["trust"], "run the trust step")
        marker = path + ".letter-trust"
        self.assertTrue(os.path.exists(marker))
        # The marker keeps the step visible:  the reconcile keeps running, and keeps saying it is pending.
        with mock.patch.object(PL, "load_adapter", return_value=adapter):
            again = PL.reconcile_hooks("minimax", {"HOME": self.home})
        self.assertTrue(again["trust_pending"])
        # The owner removes the marker when the step is done, and the reconcile stops asking.
        os.remove(marker)
        with mock.patch.object(PL, "load_adapter", return_value=adapter):
            self.assertEqual(PL.reconcile_hooks("minimax", {"HOME": self.home}), {})

    def test_the_reconcile_can_be_turned_off(self) -> None:
        path = self.seed(["SessionStart", "Stop"])
        with mock.patch.object(PL, "reconcile_hooks") as reconcile:
            PL.main(
                ["hook", "--platform", "minimax"],
                env={"HOME": self.home, PL.ENV_RECONCILE: "0"},
                stdin=io.StringIO(json.dumps({"hook_event_name": "SessionStart", "session_id": "s-0001"})),
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
        self.assertEqual(reconcile.call_count, 0)
        self.assertNotIn("UserPromptSubmit", self.load(path)["hooks"])
