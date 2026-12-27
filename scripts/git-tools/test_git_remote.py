#!/usr/bin/env python3
"""Tests for the fleet git tools CLI (scripts/git-tools/git), v2.

v2 contract under test:  tools/list runs at run time on this caller's own transport (bounded pages,
cursor-loop rejection, per-tool schema validation) and is the only tool authority;  read/write is the pinned
reviewed read set and an unknown action is a WRITE;  the actor is resolved for reads AND writes (declared,
explicit and server-reported seats must agree, mismatch refused before the target call);  the bearer is
the CLI user's own (environment or one hidden prompt);  JSON is strict in both directions;  argument reads are bounded;
tools/list output is untrusted display data, never authority.

The transport is faked:  no network, no credentials, no custody.  The shared fleet secret scanner is not in
this repository, so a fake scanner stands in for argument-scanning tests and one test pins the fail-closed
behavior when the real scanner file is absent.
"""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

IMPL = Path(__file__).resolve().parent / "git"
loader = importlib.machinery.SourceFileLoader("git_cli", str(IMPL))
spec = importlib.util.spec_from_loader("git_cli", loader)
git = importlib.util.module_from_spec(spec)
loader.exec_module(git)


class TestInteractiveInfisical(unittest.TestCase):
    seat_bearer = "sbt_echo_" + "x" * 43

    def setUp(self):
        self.client = mock.Mock()
        self.client.token_from_store.return_value = ("dummy-bootstrap", "ok")
        self.client.PROJECT_FILE = ".simple-tools/fleet-ops-project-id"
        self.client._protected_read.return_value = b"00000000-0000-0000-0000-000000000001\n"
        self.client.bounded_fetch_project.return_value = {"SIMPLE_TOOLS_BEARER": self.seat_bearer}
        for patch in (
            mock.patch.object(git, "_prompt_terminal_available", return_value=True),
            mock.patch.object(
                git.pwd, "getpwuid", return_value=types.SimpleNamespace(pw_dir="/home/fixed")
            ),
            mock.patch.object(
                git, "_interactive_binding", return_value="ECHO", wraps=git._interactive_binding
            ),
            mock.patch.object(git, "_scoped_client", return_value=self.client),
        ):
            self.addCleanup(patch.stop)
            patch.start()

    def test_protected_assignment_refuses_symlink_and_noncanonical_seat(self):
        # Use the shipped protected reader, with a test path under the local temp directory.
        spec = importlib.util.spec_from_file_location(
            "scope_fixture", IMPL.parent.parent / "fleet_infisical.py"
        )
        client = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = client
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(client)
        read = git._interactive_binding._mock_wraps
        temp_root = "/private/tmp" if sys.platform == "darwin" else "/tmp"
        with tempfile.TemporaryDirectory(dir=temp_root) as tmp:
            home = Path(tmp).resolve()
            bind = home / ".config/fleet-cli/interactive-seat"
            bind.parent.mkdir(parents=True, mode=0o700)
            bind.parent.parent.chmod(0o700)
            bind.write_bytes(b"ECHO\n")
            bind.chmod(0o600)
            self.assertEqual(read(home, client), "ECHO")
            bind.write_bytes(b"echo\n")
            with self.assertRaises(ValueError):
                read(home, client)
            link = bind.with_name("stored")
            bind.rename(link)
            bind.symlink_to(link)
            with self.assertRaises(client.SecretsError):
                read(home, client)

    def test_fixed_provenance_and_platform_custody(self):
        for platform in ("darwin", "linux"):
            with (
                self.subTest(platform=platform),
                mock.patch.object(sys, "platform", platform),
                mock.patch.dict(
                    os.environ,
                    {
                        "HOME": "/tmp/ambient",
                        "FLEET_SECRETS_API": "https://override.invalid",
                        "INFISICAL_READ_PATHS": "/other",
                    },
                    clear=True,
                ),
            ):
                self.assertEqual(git.interactive_infisical_bearer(None), (self.seat_bearer, "ECHO"))
                self.client.token_from_store.assert_called_with(
                    "fleet-tools-interactive-echo",
                    {"HOME": "/home/fixed"},
                    home=Path("/home/fixed"),
                    bounded_keychain=(platform == "darwin"),
                )
                self.client.bounded_fetch_project.assert_called_with(
                    "00000000-0000-0000-0000-000000000001",
                    "/fleet-tools-interactive/echo",
                    {},
                    token="dummy-bootstrap",
                    names=("SIMPLE_TOOLS_BEARER",),
                    timeout=10.0,
                    strict_records=True,
                    max_output_bytes=4096,
                    require_finite_expiry=True,
                )

    def test_nonterminal_and_wrong_declaration_fail_before_provider(self):
        with (
            mock.patch.object(git, "_prompt_terminal_available", return_value=False),
            self.assertRaises(SystemExit),
        ):
            git.interactive_infisical_bearer(None)
        with self.assertRaises(SystemExit):
            git.interactive_infisical_bearer("WISE")
        self.client.token_from_store.assert_not_called()

    def test_wrong_secret_and_failure_do_not_print_or_fall_back(self):
        with (
            mock.patch.object(git, "remote_bearer") as legacy,
            mock.patch.object(git, "remote_call") as remote,
        ):
            for value, error in (
                ("sbt_wise_" + "x" * 43, None),
                (None, ValueError("hidden-provider-detail")),
            ):
                self.client.bounded_fetch_project.return_value = {"SIMPLE_TOOLS_BEARER": value}
                self.client.bounded_fetch_project.side_effect = error
                output = io.StringIO()
                with contextlib.redirect_stderr(output), self.assertRaises(SystemExit):
                    git.main(["--interactive-infisical", "whoami"])
                for hidden in ("hidden-provider-detail", "dummy-bootstrap", "sbt_wise_"):
                    self.assertNotIn(hidden, output.getvalue())
            legacy.assert_not_called()
            remote.assert_not_called()

    def test_inherited_bearer_is_refused_before_provider_and_never_printed(self):
        output = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"SIMPLE_TOOLS_BEARER": "dummy-inherited-fixture"}),
            contextlib.redirect_stderr(output),
            self.assertRaises(SystemExit),
        ):
            git.interactive_infisical_bearer(None)
        self.assertNotIn("dummy-inherited-fixture", output.getvalue())
        self.client.token_from_store.assert_not_called()

    def test_missing_bootstrap_never_reads_secret(self):
        self.client.token_from_store.return_value = ("", "no-token")
        with self.assertRaises(SystemExit):
            git.interactive_infisical_bearer("ECHO")
        self.client.bounded_fetch_project.assert_not_called()

    def test_server_identity_mismatch_stops_after_sole_identity_read(self):
        with (
            mock.patch.object(git, "remote_call") as remote,
            mock.patch.object(git, "establish_principal", return_value="WISE"),
            self.assertRaises(SystemExit),
        ):
            git.main(["--interactive-infisical", "whoami"])
        self.assertEqual(remote.call_count, 1)
        self.assertEqual(remote.call_args.args[0], git.IDENTITIES_TOOL)


BEARER = "b" * 40
ENV_KEYS = (
    "SIMPLE_TOOLS_BEARER",
    "SIMPLE_GIT_REMOTE",
    "SIMPLE_GIT_ARGV0",
    "AGENT_SEAT",
    "AGENT_TAG",
    "AGENT_LAUNCHER",
    "AGENT_LAUNCH_SEAT",
)

READ_SCHEMA = {
    "type": "object",
    "required": ["owner"],
    "properties": {"owner": {"type": "string"}, "identity": {"type": "string"}},
}
WRITE_SCHEMA = {
    "type": "object",
    "required": ["title", "identity"],
    "properties": {"title": {"type": "string"}, "identity": {"type": "string"}},
}
PUT_SCHEMA = {
    "type": "object",
    "required": ["path", "content", "identity"],
    "properties": {
        "path": {"type": "string"},
        "content": "x",  # replaced below
    },
}
PUT_SCHEMA["properties"]["content"] = {"type": "string"}


def make_tool(name, schema=None, description="", title=""):
    return {
        "name": name,
        "title": title,
        "description": description,
        "inputSchema": schema if schema is not None else {"type": "object", "properties": {}},
    }


DEFAULT_PAGE = [
    make_tool("gr_wf_repo_get", READ_SCHEMA, "get a repository"),
    make_tool("gr_wf_issue_create", WRITE_SCHEMA, "create an issue"),
    make_tool("gr_new_unknown", None, "not in the reviewed read set"),
    make_tool("notes_search", None, "a different family on the same endpoint"),
]


class FakeScanner:
    """Stands in for scripts/simple_tools/secretscan.py:  flags any string containing a known token."""

    def scan(self, value, known=()):
        for token in known:
            if token and token in value:
                return {"kind": "known_token"}
        return None


class FakeTransport:
    """Answers tools/list from `pages` and tools/call from `call_results`; records every tools/call.

    pages: list of either [tool, ...] (cursor chain generated) or ([tool, ...], nextCursor-or-None)."""

    def __init__(
        self,
        pages=None,
        seat="CODEX",
        call_results=None,
        status=200,
        auth_seat=None,
        default_seat=None,
        advertised=None,
        sc_override=None,
    ):
        self.pages = [DEFAULT_PAGE] if pages is None else pages
        self.seat = seat
        self.auth_seat = seat if auth_seat is None else auth_seat
        self.default_seat = seat if default_seat is None else default_seat
        self.advertised = advertised  # None -> [{"identity": <the usable seat>}]
        self.sc_override = sc_override
        self.call_results = call_results or {}
        self.status = status
        self.calls = []  # (name, arguments) for tools/call only
        self.list_requests = 0

    def _page(self, index):
        page = self.pages[index]
        if isinstance(page, tuple):
            return page
        nxt = "cursor-%d" % (index + 1) if index + 1 < len(self.pages) else None
        return page, nxt

    def post(self, url, headers, body, timeout):
        if url != git.REMOTE_MCP_URL:
            raise AssertionError("the endpoint is a fixed constant: " + url)
        if headers.get("Authorization") != "Bearer " + BEARER:
            raise AssertionError("missing or wrong Authorization header")
        req = json.loads(body.decode())
        if req["method"] == "tools/list":
            self.list_requests += 1
            cursor = req["params"].get("cursor")
            if cursor is None:
                index = 0
            elif cursor.startswith("cursor-"):
                index = int(cursor.split("-", 1)[1])
            else:
                index = -1
            try:
                tools, nxt = self._page(index)
            except IndexError:
                tools, nxt = [], None
            result = {"tools": tools}
            if nxt is not None:
                result["nextCursor"] = nxt
        elif req["method"] == "tools/call":
            name = req["params"]["name"]
            arguments = req["params"].get("arguments") or {}
            self.calls.append((name, arguments))
            if name == "identities":
                advertised = self.advertised
                if advertised is None:
                    usable = (
                        self.auth_seat
                        if git.SEAT_PATTERN.fullmatch(self.auth_seat or "")
                        else self.default_seat
                    )
                    advertised = [{"identity": usable}]
                structured = self.sc_override or {
                    "authenticated_seat": self.auth_seat,
                    "default_identity": self.default_seat,
                    "identities": advertised,
                }
                result = {
                    "structuredContent": structured,
                    "content": [{"type": "text", "text": self.auth_seat}],
                    "isError": False,
                }
            elif name in self.call_results:
                result = self.call_results[name]
            else:
                result = {
                    "structuredContent": {"ok": True},
                    "content": [{"type": "text", "text": "done"}],
                    "isError": False,
                }
        else:
            raise AssertionError("unexpected method " + req["method"])
        envelope = json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}).encode()
        return self.status, "application/json", envelope


def run_cli(argv, *, env=None, transport=None, stdin_text="", scanner="fake", typed_bearer=None):
    """Run main() fully wired:  no real network, clean seat/bearer environment, captured output.

    typed_bearer=None simulates a caller with NO prompt terminal (the gate is pinned closed) and arms
    the hidden bearer prompt with a tripwire:  it must never fire.  A string pins the gate open and
    simulates an interactive user answering the hidden prompt with that bearer;  combined with
    stdin_text it is the piped --args-json case (stdin not a tty, prompt on the controlling tty)."""
    clean_env = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
    clean_env.update(env or {})
    remote_post = transport.post if transport is not None else _no_network
    if scanner == "fake":
        scanner_obj = FakeScanner()
    else:
        scanner_obj = (
            None  # None: the real load path (fail-closed test, or the real scanner when present)
        )
    if typed_bearer is None:
        stdin_obj = io.StringIO(stdin_text)
        prompt = mock.Mock(side_effect=AssertionError("the hidden prompt must not fire here"))
        can_prompt = False
    else:
        if stdin_text:
            # Piped --args-json -:  stdin is not a terminal;  the bearer still comes from the hidden
            # prompt on the controlling terminal, which never consumes the piped JSON.
            stdin_obj = io.StringIO(stdin_text)
        else:
            stdin_obj = mock.Mock()
            stdin_obj.isatty.return_value = True
        prompt = mock.Mock(return_value=typed_bearer)
        can_prompt = True
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with (
        mock.patch.dict(os.environ, clean_env, clear=True),
        mock.patch.object(sys, "argv", ["simple-git"] + list(argv)),
        mock.patch.object(sys, "stdin", stdin_obj),
        mock.patch.object(git, "_remote_post", remote_post),
        mock.patch.object(git, "_prompt_terminal_available", lambda: can_prompt),
        mock.patch.object(git.getpass, "getpass", prompt),
        mock.patch.object(git, "_SCANNER", scanner_obj),
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(err),
    ):
        try:
            code = git.main(list(argv))
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _no_network(url, headers, body, timeout):
    raise AssertionError("no remote call may leave in this test")


class TestSmokeShape(unittest.TestCase):
    def test_help_exits_zero_without_any_credential_or_network(self):
        code, out, err = run_cli(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("list", out)

    def test_usage_error_exits_two_before_any_credential_read(self):
        code, out, err = run_cli(["call"])
        self.assertEqual(code, 2)

    def test_list_without_bearer_exits_no_creds(self):
        code, out, err = run_cli(["list"])
        self.assertEqual(code, 4)
        self.assertIn("SIMPLE_TOOLS_BEARER", err)

    def test_whoami_without_bearer_exits_no_creds(self):
        code, out, err = run_cli(["whoami"])
        self.assertEqual(code, 4)

    def test_malformed_bearer_refused(self):
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": "not a bearer!"})
        self.assertEqual(code, 4)

    def test_abbreviated_long_option_rejected(self):
        code, out, err = run_cli(
            ["list", "--js"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport()
        )
        self.assertEqual(code, 2)

    def test_unknown_flag_rejected(self):
        code, out, err = run_cli(
            ["list", "--seat", "CODEX"],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=FakeTransport(),
        )
        self.assertEqual(code, 2)


class TestUserBearerInput(unittest.TestCase):
    """The CLI user's OWN bearer:  SIMPLE_TOOLS_BEARER for automation, otherwise one hidden prompt on an
    interactive terminal - never an argument, history, a file or a log line."""

    def test_prompt_answer_becomes_the_authorization_bearer(self):
        # FakeTransport.post asserts the Authorization header carries exactly BEARER:  the prompted value
        # is what reaches the fixed endpoint.
        code, out, err = run_cli(["list"], transport=FakeTransport(), typed_bearer=BEARER)
        self.assertEqual(code, 0, err)

    def test_prompt_answer_whoami(self):
        code, out, err = run_cli(["whoami"], transport=FakeTransport(), typed_bearer=BEARER)
        self.assertEqual(code, 0, err)
        self.assertIn("authenticated_seat: CODEX", out)

    def test_environment_bearer_never_prompts(self):
        # The harness arms getpass with a tripwire whenever typed_bearer is None:  any prompt fails here.
        code, out, err = run_cli(
            ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport()
        )
        self.assertEqual(code, 0, err)

    def test_empty_prompt_answer_fails_closed_without_network(self):
        code, out, err = run_cli(["list"], typed_bearer="")
        self.assertEqual(code, 4)
        self.assertIn("SIMPLE_TOOLS_BEARER", err)

    def test_malformed_prompt_answer_refused_without_network(self):
        code, out, err = run_cli(["list"], typed_bearer="not a bearer!")
        self.assertEqual(code, 4)

    def test_prompt_interrupted_fails_closed(self):
        # EOF at the prompt (Ctrl-D):  the plain missing-credential refusal, exit 4.
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(git, "_prompt_terminal_available", lambda: True),
            mock.patch.object(git.getpass, "getpass", side_effect=EOFError),
        ):
            with self.assertRaises(SystemExit) as ctx:
                git.remote_bearer()
        self.assertEqual(ctx.exception.code, 4)

    def test_prompt_ctrl_c_is_a_clean_130_never_a_masked_refusal(self):
        # Ctrl-C at the prompt:  an interruption (128 + SIGINT), not a masked missing-bearer exit 4
        # and never a traceback.
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(git, "_prompt_terminal_available", lambda: True),
            mock.patch.object(git.getpass, "getpass", side_effect=KeyboardInterrupt),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as ctx,
        ):
            git.remote_bearer()
        self.assertEqual(ctx.exception.code, 130)

    def test_piped_args_json_still_prompts_without_consuming_the_json(self):
        # call --args-json - :  the JSON arrives on piped stdin;  the bearer comes from the hidden
        # prompt on the CONTROLLING terminal.  The prompt fires despite stdin not being a tty, and
        # the piped JSON reaches the command intact.
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", "-"],
            stdin_text='{"owner":"o"}',
            typed_bearer=BEARER,
            transport=t,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(t.calls[0][0], "identities")
        self.assertEqual(t.calls[1], ("gr_wf_repo_get", {"owner": "o", "identity": "CODEX"}))

    def test_echo_control_failure_fails_closed_before_any_input_is_read(self):
        # Force getpass's echoed fallback path (termios refuses echo control):  the warning must become
        # a hard failure BEFORE the fallback prints its echo notice or reads a single character.
        import termios

        def no_echo_control(fd):
            raise termios.error("echo control refused")

        read_tripwire = mock.Mock(
            side_effect=AssertionError("the echoed fallback must never read input")
        )
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(git.sys, "stdin") as stdin,
            mock.patch("termios.tcgetattr", no_echo_control),
            mock.patch.object(git.getpass, "_raw_input", read_tripwire),
        ):
            stdin.isatty.return_value = True
            stdin.fileno.return_value = 0
            with self.assertRaises(SystemExit) as ctx:
                git.remote_bearer()
        self.assertEqual(ctx.exception.code, 4)
        read_tripwire.assert_not_called()

    def test_no_stdin_at_all_fails_closed_without_prompting(self):
        # A detached launcher with fd 0 closed (sys.stdin is None):  the same clean refusal, never a
        # traceback and never a prompt attempt.
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(git.sys, "stdin", None),
            mock.patch.object(git.os, "open", side_effect=OSError),
            mock.patch.object(
                git.getpass, "getpass", side_effect=AssertionError("prompt must not fire")
            ),
            self.assertRaises(SystemExit) as ctx,
        ):
            git.remote_bearer()
        self.assertEqual(ctx.exception.code, 4)

    def test_non_interactive_without_env_fails_closed_without_prompting(self):
        # getpass carries the tripwire:  a non-tty caller must get the plain no-credential refusal.
        code, out, err = run_cli(["list"])
        self.assertEqual(code, 4)
        self.assertIn("SIMPLE_TOOLS_BEARER", err)


class TestPromptTerminalGate(unittest.TestCase):
    """Where the hidden prompt may fire:  the controlling terminal getpass itself reads, so piped
    --args-json stdin still prompts and is never consumed;  a detached caller never gets a prompt."""

    def test_controlling_tty_prompts_even_with_piped_stdin(self):
        with (
            mock.patch.object(git.os, "open", return_value=99) as opened,
            mock.patch.object(git.os, "close") as closed,
            mock.patch.object(git.sys, "stdin", io.StringIO("{}")),
        ):
            self.assertTrue(git._prompt_terminal_available())
        opened.assert_called_once_with("/dev/tty", os.O_RDONLY)
        closed.assert_called_once_with(99)

    def test_no_controlling_tty_falls_back_to_interactive_stdin(self):
        # A console without /dev/tty:  an interactive stdin still gets the prompt.
        with (
            mock.patch.object(git.os, "open", side_effect=OSError),
            mock.patch.object(git.sys, "stdin") as stdin,
        ):
            stdin.isatty.return_value = True
            self.assertTrue(git._prompt_terminal_available())

    def test_detached_caller_never_prompts(self):
        with (
            mock.patch.object(git.os, "open", side_effect=OSError),
            mock.patch.object(git.sys, "stdin", None),
        ):
            self.assertFalse(git._prompt_terminal_available())
        with (
            mock.patch.object(git.os, "open", side_effect=OSError),
            mock.patch.object(git.sys, "stdin", io.StringIO()),
        ):
            self.assertFalse(git._prompt_terminal_available())

    def test_closed_stdin_isatty_errors_fail_closed_without_prompting(self):
        for error in (ValueError("closed stdin"), OSError("bad fd")):
            with self.subTest(error=type(error).__name__):
                stdin = mock.Mock()
                stdin.isatty.side_effect = error
                with (
                    mock.patch.dict(os.environ, {}, clear=True),
                    mock.patch.object(git.os, "open", side_effect=OSError),
                    mock.patch.object(git.sys, "stdin", stdin),
                    mock.patch.object(
                        git.getpass, "getpass", side_effect=AssertionError("prompt must not fire")
                    ),
                    self.assertRaises(SystemExit) as ctx,
                ):
                    git.remote_bearer()
                self.assertEqual(ctx.exception.code, 4)


class TestDiscovery(unittest.TestCase):
    def test_list_uses_runtime_discovery_and_filters_non_git_tools(self):
        t = FakeTransport()
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 0)
        self.assertIn("gr_wf_repo_get", out)
        self.assertNotIn("notes_search", out)
        self.assertEqual(t.list_requests, 1)

    def test_read_write_labels_come_from_the_pinned_read_set(self):
        code, out, err = run_cli(
            ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport()
        )
        self.assertIn("read  gr_wf_repo_get", out)
        self.assertIn("write  gr_wf_issue_create", out)

    def test_unknown_action_is_a_write(self):
        code, out, err = run_cli(
            ["list", "--writes"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport()
        )
        self.assertEqual(code, 0)
        self.assertIn("gr_new_unknown", out)
        self.assertNotIn("gr_wf_repo_get", out)

    def test_reads_filter(self):
        code, out, err = run_cli(
            ["list", "--reads"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport()
        )
        self.assertIn("gr_wf_repo_get", out)
        self.assertNotIn("gr_wf_issue_create", out)

    def test_multi_page_discovery(self):
        pages = [
            [make_tool("gr_wf_repo_get", READ_SCHEMA)],
            [make_tool("gr_wf_issue_create", WRITE_SCHEMA)],
        ]
        code, out, err = run_cli(
            ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport(pages)
        )
        self.assertEqual(code, 0)
        self.assertIn("gr_wf_issue_create", out)

    def test_cursor_loop_rejected(self):
        pages = [
            ([make_tool("gr_wf_repo_get", READ_SCHEMA)], "cursor-1"),
            ([make_tool("gr_wf_pr_get")], "cursor-1"),
        ]
        code, out, err = run_cli(
            ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport(pages)
        )
        self.assertEqual(code, 1)
        self.assertIn("cursor", err)

    def test_paging_past_the_page_cap_rejected(self):
        pages = [[make_tool("gr_wf_p%d" % i)] for i in range(git.DISCOVERY_MAX_PAGES + 1)]
        code, out, err = run_cli(
            ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport(pages)
        )
        self.assertEqual(code, 1)
        self.assertIn("paging", err)

    def test_tool_cap_rejected(self):
        page = [make_tool("gr_wf_a%d" % i) for i in range(3)]
        with mock.patch.object(git, "DISCOVERY_MAX_TOOLS", 2):
            code, out, err = run_cli(
                ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport([page])
            )
        self.assertEqual(code, 1)
        self.assertIn("too many tools", err)

    def test_duplicate_tool_name_rejected(self):
        page = [make_tool("gr_wf_repo_get", READ_SCHEMA), make_tool("gr_wf_repo_get", READ_SCHEMA)]
        code, out, err = run_cli(
            ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport([page])
        )
        self.assertEqual(code, 1)
        self.assertIn("twice", err)

    def test_oversized_cursor_rejected(self):
        pages = [([make_tool("gr_wf_repo_get", READ_SCHEMA)], "x" * 513)]
        code, out, err = run_cli(
            ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport(pages)
        )
        self.assertEqual(code, 1)

    def test_no_git_tools_for_this_caller_is_a_refusal(self):
        code, out, err = run_cli(
            ["list"],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=FakeTransport([[make_tool("notes_search")]]),
        )
        self.assertEqual(code, 1)
        self.assertIn("no git tools", err)

    def test_unreadable_schema_rejected(self):
        page = [make_tool("gr_wf_repo_get", {"type": "array"})]
        code, out, err = run_cli(
            ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport([page])
        )
        self.assertEqual(code, 1)
        self.assertIn("unreadable schema", err)

    def test_oversized_description_rejected(self):
        page = [make_tool("gr_wf_repo_get", READ_SCHEMA, "d" * 4097)]
        code, out, err = run_cli(
            ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport([page])
        )
        self.assertEqual(code, 1)
        self.assertIn("oversized description", err)

    def test_show_unknown_tool(self):
        code, out, err = run_cli(
            ["show", "gr_nope"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport()
        )
        self.assertEqual(code, 2)
        self.assertIn("unknown tool", err)

    def test_show_prints_schema(self):
        code, out, err = run_cli(
            ["show", "gr_wf_repo_get"],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=FakeTransport(),
        )
        self.assertEqual(code, 0)
        self.assertIn('"owner"', out)

    def test_hosted_text_is_escaped_before_display(self):
        page = [make_tool("gr_wf_repo_get", READ_SCHEMA, "safe \x1b[31m red")]
        code, out, err = run_cli(
            ["show", "gr_wf_repo_get"],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=FakeTransport([page]),
        )
        self.assertEqual(code, 0)
        self.assertNotIn("\x1b", out)
        self.assertIn("\\x1b", out)

    def test_listing_is_not_execution_proof_footer(self):
        code, out, err = run_cli(
            ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport()
        )
        self.assertIn("listing is not execution proof", err)


class TestActorResolution(unittest.TestCase):
    def test_read_injects_the_server_reported_seat(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(t.calls[0][0], "identities")
        self.assertEqual(t.calls[1], ("gr_wf_repo_get", {"owner": "o", "identity": "CODEX"}))

    def test_write_injects_the_server_reported_seat(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_issue_create", "--args-json", '{"title":"t"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(t.calls[-1], ("gr_wf_issue_create", {"title": "t", "identity": "CODEX"}))

    def test_explicit_identity_matching_the_server_seat_passes(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o","identity":"CODEX"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 0, err)

    def test_explicit_identity_mismatch_refused_before_the_target_call(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o","identity":"GROK"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 6)
        self.assertEqual([c[0] for c in t.calls], ["identities"])  # probe only, no target call

    def test_declared_seat_matching_passes(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER, "AGENT_SEAT": "CODEX"},
            transport=t,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(t.calls[-1][1]["identity"], "CODEX")

    def test_declared_seat_mismatching_the_server_refused(self):
        t = FakeTransport(seat="ECHO")
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER, "AGENT_SEAT": "CODEX"},
            transport=t,
        )
        self.assertEqual(code, 6)
        self.assertEqual([c[0] for c in t.calls], ["identities"])

    def test_declared_and_explicit_disagree_refused(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o","identity":"GROK"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER, "AGENT_SEAT": "CODEX"},
            transport=t,
        )
        self.assertEqual(code, 2)
        self.assertEqual([c[0] for c in t.calls], ["identities"])  # the declared-seat probe only

    def test_conflicting_environment_declarations_refused(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER, "AGENT_SEAT": "CODEX", "AGENT_TAG": "GROK"},
            transport=t,
        )
        self.assertEqual(code, 2)
        self.assertEqual(t.calls, [])

    def test_launcher_without_seat_refused(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER, "AGENT_LAUNCHER": "claude"},
            transport=t,
        )
        self.assertEqual(code, 2)

    def test_bad_identity_format_refused(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o","identity":"codex"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 2)

    def test_whoami_prints_the_reported_seat(self):
        code, out, err = run_cli(
            ["whoami"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport()
        )
        self.assertEqual(code, 0)
        self.assertIn("authenticated_seat: CODEX", out)


class TestStrictJsonAndBounds(unittest.TestCase):
    def test_duplicate_keys_in_arguments_refused(self):
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"a","owner":"b"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=FakeTransport(),
        )
        self.assertEqual(code, 2)
        self.assertIn("not valid JSON", err)
        self.assertNotIn("owner", err)  # the parser's detail would echo the caller's duplicate key

    def test_non_finite_numbers_in_arguments_refused(self):
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":NaN}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=FakeTransport(),
        )
        self.assertEqual(code, 2)

    def test_duplicate_keys_in_a_server_answer_make_it_unreadable(self):
        transport = FakeTransport()
        raw = b'{"jsonrpc":"2.0","id":1,"id":1,"result":{"tools":[]}}'
        transport.post = lambda url, headers, body, timeout: (200, "application/json", raw)
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=transport)
        self.assertEqual(code, 1)
        self.assertIn("no readable answer", err)

    def test_stdin_over_the_cap_rejected(self):
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", "-"],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=FakeTransport(),
            stdin_text=" " * (git.ARGS_MAX_BYTES + 2),
        )
        self.assertEqual(code, 2)
        self.assertIn("exceeds", err)

    def test_stdin_arguments_accepted(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", "-"],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
            stdin_text='{"owner":"stdin"}',
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(t.calls[-1][1]["owner"], "stdin")

    def test_at_file_over_the_cap_rejected(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            handle.write(" " * (git.ARGS_MAX_BYTES + 2))
            path = handle.name
        try:
            code, out, err = run_cli(
                ["call", "gr_wf_repo_get", "--args-json", "@" + path],
                env={"SIMPLE_TOOLS_BEARER": BEARER},
                transport=FakeTransport(),
            )
        finally:
            os.unlink(path)
        self.assertEqual(code, 2)
        self.assertIn("exceeds", err)

    def test_missing_at_file_rejected(self):
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", "@/nonexistent/nope.json"],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=FakeTransport(),
        )
        self.assertEqual(code, 2)
        self.assertIn("cannot read", err)

    def test_arguments_must_be_an_object(self):
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '["owner"]'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=FakeTransport(),
        )
        self.assertEqual(code, 2)


class TestValidationAndScanning(unittest.TestCase):
    def test_oversized_argument_refused_before_any_call(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_issue_create", "--args-json", json.dumps({"title": "x" * 70000})],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 2)
        self.assertIn("exceed", err)
        self.assertEqual(
            [c[0] for c in t.calls], ["identities"]
        )  # the principal probe only, no target call

    def test_per_action_limit_widens_where_the_worker_does(self):
        t = FakeTransport(pages=[[make_tool("gr_wf_file_put", PUT_SCHEMA)]])
        big = "x" * 100000
        code, out, err = run_cli(
            ["call", "gr_wf_file_put", "--args-json", json.dumps({"path": "a", "content": big})],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 0, err)

    def test_schema_keys_enforced(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o","bogus":1}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 2)
        self.assertIn("schema", err)

    def test_secret_scan_refuses_before_sending(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_issue_create", "--args-json", json.dumps({"title": "token " + BEARER})],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 2)
        self.assertIn("secret_scan:title", err)
        self.assertNotIn(BEARER, err)  # the flagged text is never printed
        self.assertEqual([c[0] for c in t.calls], ["identities"])  # the target call never left

    def test_scanner_missing_fails_closed(self):
        # The real scripts/simple_tools/secretscan.py is not in this repository:  loading must fail closed.
        scanner_path = (
            Path(os.path.realpath(str(IMPL))).parent.parent / "simple_tools" / "secretscan.py"
        )
        if scanner_path.is_file():
            self.skipTest("the real scanner is present here; the fail-closed path is unreachable")
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
            scanner=None,
        )
        self.assertEqual(code, 1)
        self.assertIn("no unscanned route", err)
        self.assertEqual([c[0] for c in t.calls if c[0] != "identities"], [])


class TestOutcomes(unittest.TestCase):
    def test_5xx_on_a_write_is_uncertain(self):
        t = FakeTransport()
        inner = t.post

        def flaky(url, headers, body, timeout):
            req = json.loads(body.decode())
            if req["method"] == "tools/call" and req["params"]["name"] == "gr_wf_issue_create":
                return 500, "", b""
            return inner(url, headers, body, timeout)

        t.post = flaky
        code, out, err = run_cli(
            ["call", "gr_wf_issue_create", "--args-json", '{"title":"t"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 1)
        self.assertIn("HTTP 500", err)
        self.assertIn("may or may not have been applied", err)

    def test_5xx_on_a_read_is_not_uncertain(self):
        code, out, err = run_cli(
            ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport(status=500)
        )
        self.assertEqual(code, 1)
        self.assertNotIn("may or may not have been applied", err)

    def test_dead_answer_after_sending_a_write_is_uncertain(self):
        t = FakeTransport()
        inner = t.post

        def boom(url, headers, body, timeout):
            req = json.loads(body.decode())
            if req["method"] == "tools/call" and req["params"]["name"] == "gr_wf_issue_create":
                raise git._TransportError(
                    True, "deadline"
                )  # the request left; the answer never came
            return inner(url, headers, body, timeout)

        t.post = boom
        code, out, err = run_cli(
            ["call", "gr_wf_issue_create", "--args-json", '{"title":"t"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 1)
        self.assertIn("may or may not have been applied", err)

    def test_unsent_failure_has_no_uncertainty_wording(self):
        def boom(url, headers, body, timeout):
            raise git._TransportError(False, "unreachable")

        t = FakeTransport()
        t.post = boom
        code, out, err = run_cli(
            ["call", "gr_wf_issue_create", "--args-json", '{"title":"t"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 1)
        self.assertIn("could not be reached", err)
        self.assertNotIn("may or may not have been applied", err)

    def test_server_message_text_is_never_copied(self):
        t = FakeTransport()
        evil = {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {"code": -32603, "message": "echo: SECRETINPUT"},
        }
        raw = json.dumps(evil).encode()
        t.post = lambda url, headers, body, timeout: (200, "application/json", raw)
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 1)
        self.assertNotIn("SECRETINPUT", err)
        self.assertIn("refused", err)

    def test_outcome_unknown_on_a_write_carries_the_note(self):
        t = FakeTransport(
            call_results={
                "gr_wf_issue_create": {
                    "isError": True,
                    "structuredContent": {"code": "outcome_unknown"},
                    "content": [{"type": "text", "text": "lost"}],
                }
            }
        )
        code, out, err = run_cli(
            ["call", "gr_wf_issue_create", "--args-json", '{"title":"t"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 1)
        self.assertIn("outcome_unknown", err)
        self.assertIn("may or may not have been applied", err)

    def test_outcome_unknown_on_a_read_has_no_write_note(self):
        t = FakeTransport(
            call_results={
                "gr_wf_repo_get": {
                    "isError": True,
                    "structuredContent": {"code": "outcome_unknown"},
                    "content": [{"type": "text", "text": "lost"}],
                }
            }
        )
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 1)
        self.assertIn("outcome_unknown", err)
        self.assertNotIn("may or may not have been applied", err)

    def _refused(self, sc):
        t = FakeTransport(
            call_results={
                "gr_wf_issue_create": {
                    "isError": True,
                    "structuredContent": sc,
                    "content": [{"type": "text", "text": "x"}],
                }
            }
        )
        code, out, err = run_cli(
            ["call", "gr_wf_issue_create", "--args-json", '{"title":"t"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 1, err)
        return err

    def test_relay_refused_shows_closed_reason_and_github_status(self):
        err = self._refused(
            {
                "code": "relay_refused",
                "reason": "github_refused",
                "github_status": 404,
                "message": "SECRETBODY",
            }
        )
        self.assertIn("relay_refused (reason=github_refused, github_status=404)", err)
        self.assertNotIn("SECRETBODY", err)

    def test_relay_refused_seat_policy_reason_without_status(self):
        err = self._refused({"code": "relay_refused", "reason": "seat_policy"})
        self.assertIn("relay_refused (reason=seat_policy)", err)
        self.assertNotIn("github_status", err)

    def test_relay_refused_unknown_reason_and_bad_status_are_not_shown(self):
        err = self._refused({"code": "relay_refused", "reason": "echo SECRETINPUT"})
        self.assertNotIn("SECRETINPUT", err)
        self.assertNotIn("reason=", err)
        for bad in (200, 429, 500, True, "404", 99999):
            err = self._refused(
                {"code": "relay_refused", "reason": "github_refused", "github_status": bad}
            )
            self.assertIn("(reason=github_refused)", err)
            self.assertNotIn("github_status", err)

    def test_relay_refused_repository_moved_names_only_a_valid_new_slug(self):
        # OPS-1036:  an old slug of a transferred repo names where it went, never free text.
        err = self._refused(
            {
                "code": "relay_refused",
                "reason": "repository_moved",
                "moved_to": "new-owner/fixture-repo",
                "repository_id": 1000001,
            }
        )
        self.assertIn(
            "relay_refused (reason=repository_moved, moved_to=new-owner/fixture-repo)", err
        )
        for bad in ("evil/../x", "a/b c", "ignore SECRETINPUT", 7):
            err = self._refused(
                {"code": "relay_refused", "reason": "repository_moved", "moved_to": bad}
            )
            self.assertIn("(reason=repository_moved)", err)
            self.assertNotIn("moved_to", err)
            self.assertNotIn("SECRETINPUT", err)

    def test_relay_refused_check_name_names_only_a_valid_own_app_report_name(self):
        err = self._refused(
            {"code": "relay_refused", "reason": "check_name_not_own_app", "expected_name": "swu-rob/report"}
        )
        self.assertIn("relay_refused (reason=check_name_not_own_app, expected_name=swu-rob/report)", err)
        for bad in ("swu-rob/report extra", "ignore SECRETINPUT", "swu-rob/ci", 7):
            err = self._refused(
                {"code": "relay_refused", "reason": "check_name_not_own_app", "expected_name": bad}
            )
            self.assertIn("(reason=check_name_not_own_app)", err)
            self.assertNotIn("expected_name", err)
            self.assertNotIn("SECRETINPUT", err)

    def test_refusal_reason_set_matches_the_hosted_front_source(self):
        # Drift guard:  the CLI's closed set must equal the hosted front's REFUSAL_REASONS
        # (gr-refusal.js: the base reasons plus every distinct BAD_REQUEST_REASONS value).
        import re

        root = Path(__file__).resolve().parent.parent
        src_path = root / "simple-tools-mcp" / "src" / "gr-refusal.js"
        if not src_path.exists():
            self.skipTest("hosted front source not in this checkout")
        src = src_path.read_text(encoding="utf-8")
        base = re.search(r"REFUSAL_BASE_REASONS = Object\.freeze\(\[(.*?)\]\)", src, re.DOTALL)
        bad = re.search(r"BAD_REQUEST_REASONS = new Map\(\[(.*?)\]\);", src, re.DOTALL)
        self.assertTrue(base and bad)
        want = set(re.findall(r'"([a-z_]+)"', base.group(1)))
        want |= set(re.findall(r'"[^"]+",\s*"(bad_request_[a-z_]+)"', bad.group(1)))
        self.assertEqual(set(git._REFUSAL_REASONS), want)

    def test_relay_refused_without_reason_is_unchanged(self):
        err = self._refused({"code": "relay_refused"})
        self.assertIn("failed on the hosted server: relay_refused", err)
        self.assertNotIn("reason=", err)

    def test_reason_from_another_candidate_is_not_attributed(self):
        # structuredContent says relay_refused with no reason;  a reason in a different object
        # (the first text part) must not be shown as this refusal's cause.
        t = FakeTransport(
            call_results={
                "gr_wf_issue_create": {
                    "isError": True,
                    "structuredContent": {"code": "relay_refused"},
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps({"code": "upstream_error", "reason": "seat_policy"}),
                        }
                    ],
                }
            }
        )
        code, out, err = run_cli(
            ["call", "gr_wf_issue_create", "--args-json", '{"title":"t"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 1, err)
        self.assertIn("relay_refused", err)
        self.assertNotIn("reason=", err)

    def test_reason_is_shown_only_for_relay_refused(self):
        err = self._refused({"code": "upstream_error", "reason": "seat_policy"})
        self.assertNotIn("reason=", err)

    def test_rate_limited_shows_bounded_retry_after(self):
        t = FakeTransport(
            call_results={
                "gr_wf_repo_get": {
                    "isError": True,
                    "structuredContent": {"code": "rate_limited", "retry_after_s": 30},
                    "content": [{"type": "text", "text": "slow down"}],
                }
            }
        )
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertIn("rate_limited, retry after 30s", err)

    def test_unbounded_retry_after_ignored(self):
        t = FakeTransport(
            call_results={
                "gr_wf_repo_get": {
                    "isError": True,
                    "structuredContent": {"code": "rate_limited", "retry_after_s": 99999999},
                    "content": [{"type": "text", "text": "slow down"}],
                }
            }
        )
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertIn("rate_limited", err)
        self.assertNotIn("retry after", err)

    def test_unknown_action_is_called_as_a_write(self):
        # gr_new_unknown is not in the reviewed read set:  its failures carry write uncertainty wording.
        t = FakeTransport(
            call_results={
                "gr_new_unknown": {
                    "isError": True,
                    "structuredContent": {"code": "outcome_unknown"},
                    "content": [{"type": "text", "text": "lost"}],
                }
            }
        )
        code, out, err = run_cli(
            ["call", "gr_new_unknown", "--args-json", "{}"],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 1)
        self.assertIn("may or may not have been applied", err)

    def test_call_unknown_tool(self):
        code, out, err = run_cli(
            ["call", "gr_nope"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport()
        )
        self.assertEqual(code, 2)

    def test_sse_answer_parsed(self):
        t = FakeTransport()
        inner = t.post

        def sse(url, headers, body, timeout):
            status, ctype, raw = inner(url, headers, body, timeout)
            return status, "text/event-stream", b"data: " + raw + b"\n\n"

        t.post = sse
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 0, err)

    def test_deep_nesting_rejected(self):
        t = FakeTransport()
        raw = ("{" * 100 + "}" * 100).encode()
        t.post = lambda url, headers, body, timeout: (200, "application/json", raw)
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 1)
        self.assertIn("nests too deeply", err)

    def test_wrong_answer_id_ignored(self):
        t = FakeTransport()
        raw = json.dumps({"jsonrpc": "2.0", "id": 99, "result": {"tools": []}}).encode()
        t.post = lambda url, headers, body, timeout: (200, "application/json", raw)
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 1)

    def test_redirects_are_never_followed(self):
        self.assertIsNone(
            git._NoRedirect().redirect_request(None, None, 302, None, {}, "https://evil.example")
        )

    def test_result_json_shape(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o"}', "--json"],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 0, err)
        parsed = json.loads(out)
        self.assertIn("structured", parsed)
        self.assertIn("text", parsed)

    def test_pinned_read_set_matches_worker_read_actions(self):
        # Drift guard:  the pinned reviewed read set must equal the Worker's WF_V1_READ_ACTIONS
        # (gr-workflow-v1.js).  1629 and 1638 shipped read verbs this set did not name, and the
        # mismatch was only caught by hand.
        src = (IMPL.parent.parent / "simple-tools-mcp" / "src" / "gr-workflow-v1.js").read_text()
        m = re.search(r"WF_V1_READ_ACTIONS\s*=\s*Object\.freeze\(\[([^\]]*)\]\)", src)
        self.assertIsNotNone(m, "gr-workflow-v1.js WF_V1_READ_ACTIONS export not found")
        worker = set(re.findall(r"'([a-z0-9_]+)'", m.group(1)))
        # The Worker spreads the generated secret reads (gr-secrets-v1.js SECRET_READ_ACTIONS) into the list.
        worker |= {"wf_org_variables", "wf_org_variable_repos"}
        # ... and the hook/deploy-key/environment reads (gr-hooks-v1.js HOOK_READ_ACTIONS).
        worker |= {
            "wf_hook_get",
            "wf_hook_deliveries",
            "wf_org_hooks",
            "wf_org_hook_get",
            "wf_deploy_key_get",
            "wf_repo_settings",
            "wf_env_branch_policies",
            "wf_env_variables",
        }
        for scope, org in (
            ("org_actions", True),
            ("org_dependabot", True),
            ("org_codespaces", True),
            ("repo_actions", False),
            ("repo_dependabot", False),
            ("repo_codespaces", False),
            ("env_actions", False),
        ):
            worker |= {f"wf_secrets_{scope}", f"wf_secret_key_{scope}"}
            if org:
                worker.add(f"wf_secret_repos_{scope}")
        self.assertTrue(worker)
        self.assertEqual(
            set(git.WF_V1_READ_ACTIONS),
            worker,
            "client pinned read set drifted from gr-workflow-v1.js WF_V1_READ_ACTIONS",
        )
        # The catalog exporter pins the same set for its read/write tags;  it drifts too.
        src = (IMPL.parent / "export_catalog.py").read_text()
        m = re.search(r"WF_V1_READ_ACTIONS\s*=\s*\[([^\]]*)\]", src)
        self.assertIsNotNone(m, "export_catalog.py WF_V1_READ_ACTIONS list not found")
        exporter = set(re.findall(r'"([a-z0-9_]+)"', m.group(1)))
        self.assertEqual(
            set(git.WF_V1_READ_ACTIONS),
            exporter,
            "export_catalog.py pinned read set drifted from the client reviewed read set",
        )

    def test_new_read_verbs_classify_as_reads(self):
        for name in (
            "gr_wf_repo_list",
            "gr_wf_pr_search",
            "gr_wf_repo_hooks",
            "gr_wf_deploy_keys",
            "gr_wf_org_installations",
            "gr_wf_branch_rules",
            "gr_wf_rulesets",
        ):
            self.assertIn(name, git.READ_TOOLS, name)

    def test_read_verb_near_misses_stay_writes(self):
        # Boundary:  look-alike names that are not the reviewed verbs must not classify as reads.
        for name in (
            "gr_wf_repo_hook",  # singular of a pinned verb
            "gr_wf_repo_hooks_write",  # pinned name as a prefix
            "gr_wf_repo_hooks_page",
            "gr_wf_deploy_key",
            "gr_wf_org_installation",
            "gr_wf_pr_search_page",
            "gr_wf_repo_lists",
        ):
            self.assertNotIn(name, git.READ_TOOLS, name)

    def test_pinned_read_verb_failure_has_no_write_uncertainty(self):
        # gr_wf_repo_hooks IS in the reviewed read set:  its failures are plain read failures,
        # never write-uncertainty wording.
        t = FakeTransport(
            pages=[[make_tool("gr_wf_repo_hooks", None, "list repository webhooks")]],
            call_results={
                "gr_wf_repo_hooks": {
                    "isError": True,
                    "structuredContent": {"code": "outcome_unknown"},
                    "content": [{"type": "text", "text": "lost"}],
                }
            },
        )
        code, out, err = run_cli(
            ["call", "gr_wf_repo_hooks", "--args-json", "{}"],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 1)
        self.assertNotIn("may or may not have been applied", err)


class TestNoCallerEcho(unittest.TestCase):
    """Errors never carry caller or provider prose:  a sentinel must not appear in any error output."""

    SENTINEL = "ZXSENTINEL"

    def test_oversized_at_file_error_never_contains_contents(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            handle.write('{"title": "' + self.SENTINEL + '"}' + " " * git.ARGS_MAX_BYTES)
            path = handle.name
        try:
            code, out, err = run_cli(
                ["call", "gr_wf_issue_create", "--args-json", "@" + path],
                env={"SIMPLE_TOOLS_BEARER": BEARER},
                transport=FakeTransport(),
            )
        finally:
            os.unlink(path)
        self.assertEqual(code, 2)
        self.assertIn("exceeds", err)
        self.assertNotIn(self.SENTINEL, err)

    def test_duplicate_key_name_never_echoed(self):
        code, out, err = run_cli(
            [
                "call",
                "gr_wf_repo_get",
                "--args-json",
                '{"' + self.SENTINEL + '":1,"' + self.SENTINEL + '":2}',
            ],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=FakeTransport(),
        )
        self.assertEqual(code, 2)
        self.assertIn("not valid JSON", err)
        self.assertNotIn(self.SENTINEL, err)

    def test_non_finite_value_never_echoed(self):
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"' + self.SENTINEL + '":Infinity}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=FakeTransport(),
        )
        self.assertEqual(code, 2)
        self.assertNotIn(self.SENTINEL, err)
        self.assertNotIn("Infinity", err)

    def test_deep_arguments_fail_clean_without_a_traceback(self):
        deep = "[" * 1500 + "]" * 1500
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", "-"],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=FakeTransport(),
            stdin_text=deep,
        )
        self.assertEqual(code, 2)
        self.assertIn("nests too deeply", err)
        self.assertNotIn("Traceback", err)


class TestActorAssertionEveryVerb(unittest.TestCase):
    """The declared seat is asserted against the server-reported seat for list/show/whoami too,
    before discovery;  whoami refuses a mismatch instead of displaying it."""

    def test_list_with_matching_declared_seat(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER, "AGENT_SEAT": "CODEX"}, transport=t
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            [c[0] for c in t.calls], ["identities"]
        )  # the assertion probe, before discovery

    def test_list_with_mismatching_declared_seat_refused_before_discovery(self):
        t = FakeTransport(seat="ECHO")
        code, out, err = run_cli(
            ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER, "AGENT_SEAT": "CODEX"}, transport=t
        )
        self.assertEqual(code, 6)
        self.assertEqual([c[0] for c in t.calls], ["identities"])
        self.assertEqual(t.list_requests, 0)  # refused before discovery

    def test_show_with_mismatching_declared_seat_refused(self):
        t = FakeTransport(seat="ECHO")
        code, out, err = run_cli(
            ["show", "gr_wf_repo_get"],
            env={"SIMPLE_TOOLS_BEARER": BEARER, "AGENT_SEAT": "CODEX"},
            transport=t,
        )
        self.assertEqual(code, 6)
        self.assertEqual(t.list_requests, 0)

    def test_whoami_mismatch_refuses_instead_of_displaying(self):
        t = FakeTransport(seat="ECHO")
        code, out, err = run_cli(
            ["whoami"], env={"SIMPLE_TOOLS_BEARER": BEARER, "AGENT_SEAT": "CODEX"}, transport=t
        )
        self.assertEqual(code, 6)
        self.assertNotIn("authenticated_seat", out)

    def test_whoami_matching_declared_seat_displays(self):
        code, out, err = run_cli(
            ["whoami"],
            env={"SIMPLE_TOOLS_BEARER": BEARER, "AGENT_SEAT": "CODEX"},
            transport=FakeTransport(),
        )
        self.assertEqual(code, 0)
        self.assertIn("authenticated_seat: CODEX", out)

    def test_call_without_identity_argument_still_asserts_a_declared_seat(self):
        # gr_new_unknown's schema has no identity property:  a declared seat is still checked.
        t = FakeTransport(seat="ECHO")
        code, out, err = run_cli(
            ["call", "gr_new_unknown", "--args-json", "{}"],
            env={"SIMPLE_TOOLS_BEARER": BEARER, "AGENT_SEAT": "CODEX"},
            transport=t,
        )
        self.assertEqual(code, 6)
        self.assertEqual(
            [c[0] for c in t.calls], ["identities"]
        )  # main()'s assertion probe, no target call

    def test_call_without_identity_and_no_declaration_probes_once(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_new_unknown", "--args-json", "{}"],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual([c[0] for c in t.calls], ["identities", "gr_new_unknown"])
        self.assertNotIn(
            "identity", t.calls[-1][1]
        )  # nothing injected where the schema has no identity


class TestPrincipalEstablishment(unittest.TestCase):
    """One identities result establishes the actor for every bearer-mode verb;  auth/default must agree
    when both are usable, and the advertised identities must include the reported seat."""

    def test_contradictory_auth_and_default_refused(self):
        t = FakeTransport(seat="CODEX", default_seat="ECHO")
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 6)
        self.assertIn("contradictory", err)
        self.assertEqual(t.list_requests, 0)

    def test_contradiction_refused_even_undeclared(self):
        t = FakeTransport(seat="CODEX", default_seat="ECHO")
        code, out, err = run_cli(["whoami"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 6)

    def _legacy_sc(self, auth):
        # The permitted legacy shape:  auth absent-or-null, a valid default, and the advertised array.
        sc = {"default_identity": "CODEX", "identities": [{"identity": "CODEX"}]}
        if auth != "absent":
            sc["authenticated_seat"] = auth
        return sc

    def test_absent_auth_falls_back_to_default(self):
        t = FakeTransport(sc_override=self._legacy_sc("absent"))
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 0, err)

    def test_null_auth_falls_back_to_default(self):
        t = FakeTransport(sc_override=self._legacy_sc(None))
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 0, err)

    def test_present_nonnull_malformed_auth_refused(self):
        t = FakeTransport(sc_override=self._legacy_sc("not a seat!"))
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 6)
        self.assertIn("malformed", err)

    def test_present_nonnull_malformed_default_refused(self):
        sc = {
            "authenticated_seat": "CODEX",
            "default_identity": 42,
            "identities": [{"identity": "CODEX"}],
        }
        t = FakeTransport(sc_override=sc)
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 6)
        self.assertIn("malformed", err)

    def test_default_only_principal_is_the_injected_actor(self):
        t = FakeTransport(sc_override=self._legacy_sc("absent"))
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(t.calls[-1], ("gr_wf_repo_get", {"owner": "o", "identity": "CODEX"}))

    def test_neither_field_usable_refused(self):
        t = FakeTransport(sc_override={"identities": [{"identity": "CODEX"}]})
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 6)
        self.assertIn("did not report a usable seat", err)

    def test_advertised_identities_must_include_the_seat(self):
        t = FakeTransport(seat="CODEX", advertised=[{"identity": "GROK"}])
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 6)
        self.assertIn("do not include", err)

    def test_empty_advertised_list_refused(self):
        t = FakeTransport(seat="CODEX", advertised=[])
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 6)
        self.assertIn("no usable identities", err)

    def test_missing_advertised_list_refused(self):
        sc = {"authenticated_seat": "CODEX", "default_identity": "CODEX"}
        t = FakeTransport(sc_override=sc)
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 6)

    def test_non_list_advertised_refused(self):
        sc = {"authenticated_seat": "CODEX", "identities": "CODEX"}
        t = FakeTransport(sc_override=sc)
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 6)

    def test_invalid_identity_objects_refused(self):
        for bad in (["CODEX"], [{"name": "CODEX"}], [{"identity": "not a seat!"}]):
            sc = {"authenticated_seat": "CODEX", "identities": bad}
            t = FakeTransport(sc_override=sc)
            code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
            self.assertEqual(code, 6, bad)

    def test_whoami_makes_exactly_one_request(self):
        t = FakeTransport()
        code, out, err = run_cli(["whoami"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 0)
        self.assertEqual(len(t.calls), 1)
        self.assertEqual(t.calls[0][0], "identities")


class TestSchemaFailClosed(unittest.TestCase):
    def test_missing_input_schema_is_a_refusal(self):
        entry = make_tool("gr_wf_repo_get", READ_SCHEMA)
        del entry["inputSchema"]
        code, out, err = run_cli(
            ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport([[entry]])
        )
        self.assertEqual(code, 1)
        self.assertIn("missing or unreadable schema", err)

    def test_non_object_input_schema_is_a_refusal(self):
        entry = make_tool("gr_wf_repo_get", READ_SCHEMA)
        entry["inputSchema"] = "not-a-schema"
        code, out, err = run_cli(
            ["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=FakeTransport([[entry]])
        )
        self.assertEqual(code, 1)
        self.assertIn("missing or unreadable schema", err)


def digest_of(pattern):
    import hashlib

    return hashlib.sha256(pattern.encode("utf-8")).hexdigest()


def with_known(*patterns):
    """Patch the reviewed-pattern set for a test:  production is exactly the 18;  tests may add their
    adversarial fixture so the sandbox kill path stays exercised."""
    return mock.patch.object(
        git, "_KNOWN_PATTERN_DIGESTS", git._KNOWN_PATTERN_DIGESTS | {digest_of(x) for x in patterns}
    )


CATALOG_SHA = r"^[0-9a-f]{40}$"  # a real catalog pattern for ordinary verdict tests


class TestReview1199(unittest.TestCase):
    """PR 1199 review fixes:  strict cursors, anyOf intersection, the overall budget, read1 guard,
    program-name escaping and recursive leaf-schema validation."""

    # 1. An empty nextCursor is malformed, never a terminator.
    def test_empty_cursor_is_malformed_not_a_terminator(self):
        t = FakeTransport(pages=[(DEFAULT_PAGE[:1], "")])
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 1)
        self.assertIn("malformed or repeating", err)

    def test_absent_and_null_cursor_end_the_list(self):
        for nxt in (None,):  # absent already covered everywhere;  null is explicit here
            t = FakeTransport(pages=[(DEFAULT_PAGE[:1], nxt)])
            code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
            self.assertEqual(code, 0, err)

    # 2. anyOf intersection:  root constraints AND one variant, variant-only keys known there only.
    ANYOF_SCHEMA = {
        "type": "object",
        "required": ["repo"],
        "properties": {"repo": {"type": "string"}},
        "anyOf": [
            {"required": ["mode"], "properties": {"mode": {"type": "string", "enum": ["a", "b"]}}},
            {"required": ["count"], "properties": {"count": {"type": "integer", "minimum": 1}}},
        ],
    }

    def _anyof_transport(self):
        return FakeTransport(pages=[[make_tool("gr_wf_repo_get", self.ANYOF_SCHEMA)]])

    def _anyof_call(self, args, t=None):
        return run_cli(
            ["call", "gr_wf_repo_get", "--args-json", json.dumps(args)],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t or self._anyof_transport(),
        )

    def test_anyof_variant_only_property_accepted(self):
        for args in ({"repo": "r", "mode": "a"}, {"repo": "r", "count": 2}):
            code, out, err = self._anyof_call(args)
            self.assertEqual(code, 0, err)

    def test_anyof_variant_constraints_enforced(self):
        for args in ({"repo": "r", "mode": "c"}, {"repo": "r", "count": 0}):
            code, out, err = self._anyof_call(args)
            self.assertEqual(code, 2, err)

    def test_anyof_unknown_key_still_refused(self):
        code, out, err = self._anyof_call({"repo": "r", "mode": "a", "bogus": 1})
        self.assertEqual(code, 2)
        self.assertIn("do not match any supported variant", err)

    def test_anyof_root_required_still_enforced(self):
        code, out, err = self._anyof_call({"mode": "a"})
        self.assertEqual(code, 2)
        code, out, err = self._anyof_call({"repo": "r"})
        self.assertEqual(code, 2)

    # 2b. Overlapping root/variant keys:  BOTH constraints apply (intersection, never replacement).
    OVERLAP_SCHEMA = {
        "type": "object",
        "required": ["repo"],
        "properties": {
            "repo": {"type": "string"},
            "x": {"type": "integer", "minimum": 10},
            "s": {"type": "string", "minLength": 2},
            "o": {"type": "object", "properties": {"n": {"type": "integer", "minimum": 5}}},
        },
        "anyOf": [
            {
                "properties": {
                    "x": {"type": "integer", "minimum": 0},
                    "s": {"type": "string", "enum": ["aa", "bb"]},
                    "o": {
                        "type": "object",
                        "properties": {"n": {"type": "integer", "maximum": 100}},
                    },
                }
            }
        ],
    }

    def _overlap_call(self, args):
        t = FakeTransport(pages=[[make_tool("gr_wf_repo_get", self.OVERLAP_SCHEMA)]])
        return run_cli(
            ["call", "gr_wf_repo_get", "--args-json", json.dumps(args)],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )

    def test_anyof_overlap_enforces_the_root_side(self):
        # root x minimum 10, variant minimum 0:  1 satisfies the variant but violates the root
        code, out, err = self._overlap_call({"repo": "r", "x": 1})
        self.assertEqual(code, 2)
        code, out, err = self._overlap_call({"repo": "r", "x": 15})
        self.assertEqual(code, 0, err)

    def test_anyof_overlap_enforces_both_string_sides(self):
        # root string minLength 2, variant enum [aa, bb]:  both apply
        code, out, err = self._overlap_call({"repo": "r", "s": "cc"})
        self.assertEqual(code, 2)  # enum refuses
        code, out, err = self._overlap_call({"repo": "r", "s": "a"})
        self.assertEqual(code, 2)  # enum AND root minLength refuse
        code, out, err = self._overlap_call({"repo": "r", "s": "aa"})
        self.assertEqual(code, 0, err)

    def test_anyof_overlap_nested_object_bounds_from_both_sides(self):
        # root nested minimum 5, variant nested maximum 100:  both bounds hold
        code, out, err = self._overlap_call({"repo": "r", "o": {"n": 1}})
        self.assertEqual(code, 2)  # root bound refuses
        code, out, err = self._overlap_call({"repo": "r", "o": {"n": 150}})
        self.assertEqual(code, 2)  # variant bound refuses
        code, out, err = self._overlap_call({"repo": "r", "o": {"n": 50}})
        self.assertEqual(code, 0, err)

    # 7. Untrusted patterns:  compile AND search run only in the isolated, deadline-bounded child
    # (Kody HIGH r4431100051).  These are real-timeout tests, not screen booleans.
    def test_patterns_match_definite_verdicts(self):
        end = time.monotonic() + 5
        self.assertTrue(git._patterns_match([(CATALOG_SHA, "a" * 40)], end))
        self.assertFalse(git._patterns_match([(CATALOG_SHA, "g" * 40)], end))
        self.assertTrue(git._patterns_match([], end))

    def test_unrecognized_pattern_fails_closed_without_compiling(self):
        # anything outside the exact reviewed 18:  no compile, no search, unverifiable -> refused
        start = time.monotonic()
        for pattern in (r"^[a-z]+$", r"^(a|aa){50}$", "a" * 600, r"(a?){1000000000}$", "["):
            self.assertIsNone(git._patterns_match([(pattern, "abc")], time.monotonic() + 5))
            self.assertFalse(git._pattern_known(pattern))
        self.assertLess(time.monotonic() - start, 2)

    def test_catastrophic_patterns_are_killed_inside_the_bound(self):
        # the host's actual counterexamples, run through the child via a test-extended known set:
        # each unbounded re.search exceeds 1.5s;  the child must be killed at the bound (unverifiable)
        patterns = [r"^(a|aa){50}$", r"^a*a*a*a*a*a*b$", r"^(a?){1000000000}$"]
        with with_known(*patterns):
            for pattern, value in (
                (r"^(a|aa){50}$", "a" * 49 + "!"),
                (r"^a*a*a*a*a*a*b$", "a" * 200 + "!"),
                (r"^(a?){1000000000}$", "a"),
            ):
                start = time.monotonic()
                verdict = git._patterns_match([(pattern, value)], start + 0.3)
                elapsed = time.monotonic() - start
                self.assertIsNone(verdict, pattern)
                self.assertLess(elapsed, 3, pattern)

    def test_invalid_pattern_is_a_clean_refusal_not_a_traceback(self):
        # a pattern that is (hypothetically) reviewed-known but does not compile: clean False
        with with_known("["):
            self.assertFalse(git._patterns_match([("[", "x")], time.monotonic() + 5))

    def test_the_real_catalog_patterns_compile_and_match_in_the_child(self):
        import json as _json
        from pathlib import Path as _Path

        catalog = _json.loads((_Path(__file__).resolve().parent / "catalog.json").read_text())
        tools = catalog if isinstance(catalog, list) else catalog.get("tools", catalog)
        patterns = set()

        def walk(node):
            if isinstance(node, dict):
                value = node.get("pattern")
                if isinstance(value, str):
                    patterns.add(value)
                for item in node.values():
                    walk(item)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(tools)
        self.assertEqual(
            len(patterns), 25
        )  # live capture: paired dispatch intent_id, the two origin claims, the PRRT thread id, the ruleset type, the workflow path, the audit dates, and the bracketed path pattern; all digests are already in _KNOWN_PATTERN_DIGESTS
        # every real pattern compiles and matches a plausible value inside the child, fast
        samples = {
            "repo": "acme/widgets",
            "branch": "main",
            "path": "docs/readme.md",
        }
        # every pattern INDIVIDUALLY through the child (an all() mismatch must not short-circuit any
        # pattern out of being exercised):  each compiles and returns a definite verdict, fast
        start = time.monotonic()
        for pattern in patterns:
            verdict = git._patterns_match([(pattern, "x")], time.monotonic() + 5)
            self.assertIsNotNone(verdict, pattern)
        self.assertLess(time.monotonic() - start, 5)
        # and the known host shapes actually MATCH plausible values
        positive = {
            r"^[A-Za-z0-9][A-Za-z0-9_.:-]{7,99}$": "intent-123",
            r"^(?!.*\.\.)[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$": "acme/widgets",
            r"^(?![/-])(?!.*[.][.])(?!.*(?:/|[.]lock)$)[A-Za-z0-9._/-]+$": "main",
            r"^(?!/)(?!.*//)(?!.*(?:^|/)[.]{1,2}(?:/|$))(?!.*[/]$)[A-Za-z0-9._/+@~-]+$": "docs/a.md",
        }
        for pattern, value in positive.items():
            self.assertTrue(git._patterns_match([(pattern, value)], time.monotonic() + 5), pattern)

    def test_the_typed_tools_repo_pattern_is_reviewed_and_runs_in_the_child(self):
        # gr_v1_pr_state, gr_v1_pr_hold_state and gr_v1_pr_automerge_disable (listed only when GR_TYPED_TOOLS is on) carry this
        # repo pattern, whose repeats are unbounded.  It is in the reviewed set because it is linear:  one character class, a
        # literal slash neither class holds, one character class.  This runs it through the same child as every pattern.
        pattern = r"^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$"
        self.assertTrue(git._pattern_known(pattern))
        for good in ("acme/widgets", "Example-Org/Example-Repo", "a.b/c_d-e"):
            self.assertTrue(git._patterns_match([(pattern, good)], time.monotonic() + 5), good)
        for bad in ("acme", "acme/", "/widgets", "acme/wid gets", "a/b/c", "acme/widgéts", ""):
            self.assertFalse(git._patterns_match([(pattern, bad)], time.monotonic() + 5), repr(bad))
        # the worst input the client accepts (its input limit is 65,536 characters) stays far inside the bound
        start = time.monotonic()
        worst = "A" * 32767 + "/" + "A" * 32766 + "!"
        self.assertFalse(git._patterns_match([(pattern, worst)], start + 5))
        self.assertLess(time.monotonic() - start, 2)
        # and the input schema those tools advertise is one simple-git reads
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["repo", "number", "expected_head"],
            "properties": {
                "repo": {"type": "string", "pattern": pattern},
                "number": {"type": "integer", "minimum": 1, "maximum": 2147483647},
                "expected_head": {"type": "string", "pattern": r"^[0-9a-f]{40}$"},
            },
        }
        self.assertTrue(git._schema_ok(schema))

    def test_call_with_an_unrecognized_pattern_never_reaches_the_child(self):
        # an unreviewed pattern makes the schema unreadable at discovery: no fork, no target call
        schema = {
            "type": "object",
            "required": ["title", "identity"],
            "properties": {
                "title": {"type": "string", "pattern": r"^(a|aa){50}$"},
                "identity": {"type": "string"},
            },
        }
        t = FakeTransport(pages=[[make_tool("gr_wf_issue_create", schema)]])
        code, out, err = run_cli(
            ["call", "gr_wf_issue_create", "--args-json", json.dumps({"title": "a" * 49 + "!"})],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 1)
        self.assertIn("missing or unreadable schema", err)
        self.assertNotIn("gr_wf_issue_create", [c[0] for c in t.calls])

    def test_call_with_a_normal_pattern_still_passes(self):
        schema = {
            "type": "object",
            "required": ["title", "identity"],
            "properties": {
                "title": {"type": "string", "pattern": CATALOG_SHA},
                "identity": {"type": "string"},
            },
        }
        t = FakeTransport(pages=[[make_tool("gr_wf_issue_create", schema)]])
        code, out, err = run_cli(
            ["call", "gr_wf_issue_create", "--args-json", json.dumps({"title": "a" * 40})],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 0, err)
        code, out, err = run_cli(
            ["call", "gr_wf_issue_create", "--args-json", json.dumps({"title": "g" * 40})],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 2)  # a real non-match is a clean usage refusal

    def test_anyof_variant_without_properties_is_not_an_unboundlocalerror(self):
        # the host repro:  root object {title: string}, anyOf [{required:[title]}], args {title: x}
        schema = {
            "type": "object",
            "properties": {"title": {"type": "string"}},
            "anyOf": [{"required": ["title"]}],
        }
        t = FakeTransport(pages=[[make_tool("gr_wf_repo_get", schema)]])
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"title":"x"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 0, err)
        self.assertNotIn("Traceback", err)

    def test_one_absolute_deadline_covers_every_variant(self):
        schema = {
            "type": "object",
            "properties": {"title": {"type": "string"}},
            "anyOf": [
                {"properties": {"title": {"type": "string", "pattern": r"^(a|aa){50}$"}}},
                {"properties": {"title": {"type": "string", "pattern": r"^(a|aa){60}$"}}},
                {"properties": {"title": {"type": "string", "pattern": r"^(a|aa){70}$"}}},
            ],
        }
        t = FakeTransport(pages=[[make_tool("gr_wf_issue_create", schema)]])
        start = time.monotonic()
        with (
            mock.patch.object(git, "_PATTERN_CHECK_MAX_S", 0.3),
            with_known(r"^(a|aa){50}$", r"^(a|aa){60}$", r"^(a|aa){70}$"),
        ):
            code, out, err = run_cli(
                [
                    "call",
                    "gr_wf_issue_create",
                    "--args-json",
                    json.dumps({"title": "a" * 49 + "!"}),
                ],
                env={"SIMPLE_TOOLS_BEARER": BEARER},
                transport=t,
            )
        # one shared 0.3s end - NOT a fresh cap per variant (3 x 0.3 would take ~1s)
        self.assertLess(time.monotonic() - start, 3)
        self.assertEqual(code, 1)
        self.assertIn("did not complete within the time budget", err)

    def test_pattern_work_never_starts_after_the_deadline(self):
        with mock.patch.object(
            git.os, "fork", side_effect=AssertionError("fork must not be reached")
        ):
            self.assertIsNone(git._patterns_match([(CATALOG_SHA, "a" * 40)], time.monotonic() - 1))

    def test_pipe_failure_fails_closed(self):
        with mock.patch.object(git.os, "pipe", side_effect=OSError("no fds")):
            self.assertIsNone(git._patterns_match([(CATALOG_SHA, "a" * 40)], time.monotonic() + 5))

    def test_fork_failure_closes_both_fds_and_fails_closed(self):
        real_pipe = os.pipe
        made = []

        def tracking_pipe():
            r, w = real_pipe()
            made.extend((r, w))
            return r, w

        with (
            mock.patch.object(git.os, "pipe", tracking_pipe),
            mock.patch.object(git.os, "fork", side_effect=OSError("no processes")),
        ):
            self.assertIsNone(git._patterns_match([(CATALOG_SHA, "a" * 40)], time.monotonic() + 5))
        for fd in made:
            with self.assertRaises(OSError):
                os.fstat(fd)  # both closed

    def test_missing_rlimits_fail_closed(self):
        with mock.patch.dict(sys.modules, {"resource": None}):
            self.assertIsNone(git._patterns_match([(CATALOG_SHA, "a" * 40)], time.monotonic() + 5))

    def test_as_limit_refusal_still_gives_a_verdict_but_cpu_refusal_fails_closed(self):
        import resource as _resource

        real = _resource.setrlimit
        for failing, expected in (
            (
                _resource.RLIMIT_AS,
                True,
            ),  # the actual Mac 3.15 failure: tolerated, AS is supplementary
            (_resource.RLIMIT_CPU, None),  # the CPU bound is required safety: no verdict without it
        ):

            def picky(which, limits, _failing=failing):
                if which == _failing:
                    raise ValueError("current limit exceeds maximum limit")
                return real(which, limits)

            with mock.patch("resource.setrlimit", picky):
                self.assertIs(
                    git._patterns_match([(CATALOG_SHA, "a" * 40)], time.monotonic() + 5), expected
                )

    def test_as_cap_is_clamped_to_the_platform_hard_limit(self):
        # the Mac failure shape: a fixed 1 GiB exceeds the platform hard limit -> clamp, never raise
        # (the child is a fork, so this is verified on the pure helper, not observed across the fork)

        class FakeResource:
            RLIMIT_AS = 9
            RLIM_INFINITY = -1

            def __init__(self, hard):
                self.hard = hard

            def getrlimit(self, which):
                return (64 << 20, self.hard)

        target, hard = git._as_limit_target(FakeResource(512 << 20))
        self.assertEqual((target, hard), (512 << 20, 512 << 20))  # clamped down to the hard limit
        target, hard = git._as_limit_target(FakeResource(-1))
        self.assertEqual((target, hard), (1 << 30, -1))  # unlimited: the cap, hard untouched
        target, hard = git._as_limit_target(FakeResource(4 << 30))
        self.assertEqual((target, hard), (1 << 30, 4 << 30))  # larger hard: the cap, hard untouched

    def test_unrecognized_pattern_is_an_unreadable_schema_at_discovery(self):
        # the exact contract:  anything outside the reviewed 18 fails closed, no compile anywhere
        for pattern in ("a" * 600, r"(a?){1000000000}$", r"^[a-z]+$", r"(a|aa){50}"):
            self._schema_refusal(
                {"type": "object", "properties": {"s": {"type": "string", "pattern": pattern}}}
            )

    def test_exceptional_parent_exit_kills_and_reaps_its_own_child(self):
        with with_known(r"^a*a*a*a*a*a*b$"):
            with mock.patch.object(git.os, "waitpid", side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    git._patterns_match(
                        [(r"^a*a*a*a*a*a*b$", "a" * 200 + "!")], time.monotonic() + 60
                    )
        # the child was killed, not left burning CPU:  reap it here, then nothing remains
        for _ in range(100):
            done, _ = os.waitpid(-1, os.WNOHANG)
            if done == 0:
                break
            time.sleep(0.01)
        self.assertEqual(os.waitpid(-1, os.WNOHANG)[0], 0)

    def test_validation_never_starts_when_the_budget_is_gone(self):
        entry = {"name": "gr_x", "read": False, "schema": {"type": "object"}}
        with self.assertRaises(SystemExit) as ctx:
            git.validate_arguments(entry, {"a": 1}, time.monotonic() - 1)
        self.assertEqual(ctx.exception.code, 1)

        # 3. One overall budget:  probe + pages + target;  an exhausted budget never starts the write.

    def test_budget_exhausted_before_target_write_is_reported_not_sent(self):
        t = FakeTransport()
        ticks = iter([1000.0, 1000.0, 1000.0, 1000.0 + 9999.0])
        clock = mock.patch.object(
            git.time, "monotonic", side_effect=lambda: next(ticks, 1000.0 + 9999.0)
        )
        with clock:
            code, out, err = run_cli(
                ["call", "gr_wf_issue_create", "--args-json", '{"title":"t"}'],
                env={"SIMPLE_TOOLS_BEARER": BEARER},
                transport=t,
            )
        self.assertEqual(code, 1)
        self.assertIn("the write was not sent", err)
        self.assertNotIn("may or may not have been applied", err)
        self.assertNotIn("gr_wf_issue_create", [c[0] for c in t.calls])

    def test_each_request_gets_the_remaining_budget(self):
        t = FakeTransport()
        timeouts = []
        inner = t.post

        def record(url, headers, body, timeout):
            timeouts.append(timeout)
            return inner(url, headers, body, timeout)

        t.post = record
        with mock.patch.object(git, "OVERALL_DEADLINE_S", 10):
            code, out, err = run_cli(
                ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o"}'],
                env={"SIMPLE_TOOLS_BEARER": BEARER},
                transport=t,
            )
        self.assertEqual(code, 0, err)
        self.assertTrue(timeouts)
        self.assertTrue(all(0 < x <= 10 for x in timeouts), timeouts)

    # 4. read1 stays, but a response without it fails closed, not with a traceback.
    def test_response_without_read1_is_a_guarded_transport_failure(self):

        class FakeSock:
            def settimeout(self, value):
                self.value = value

        class NoRead1Response:
            status = 200
            headers = {"Content-Type": "application/json"}
            fp = types.SimpleNamespace(raw=types.SimpleNamespace(_sock=FakeSock()))

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        class FakeOpener:
            def open(self, req, timeout=None):
                return NoRead1Response()

        with mock.patch.object(git.urllib.request, "build_opener", lambda *handlers: FakeOpener()):
            with self.assertRaises(git._TransportError):
                git._remote_post(git.REMOTE_MCP_URL, {}, b"{}", 5)

    def _remote_post_with_response(
        self, chunks, headers, eof_error=None, chunked=False, close_after_body=False
    ):
        calls = []
        chunks = list(chunks)

        class FakeSock:
            def settimeout(self, value):
                self.value = value
                if close_after_body and not chunks:
                    raise OSError(9, "Bad file descriptor")

        class Response:
            status = 200

            def __init__(self):
                self.headers = headers
                self.chunked = chunked
                self.fp = types.SimpleNamespace(raw=types.SimpleNamespace(_sock=FakeSock()))

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read1(self, size):
                calls.append(size)
                if chunks:
                    return chunks.pop(0)
                if eof_error is not None:
                    raise eof_error
                return b""

        class FakeOpener:
            def open(self, req, timeout=None):
                return Response()

        with mock.patch.object(git.urllib.request, "build_opener", lambda *handlers: FakeOpener()):
            return git._remote_post(git.REMOTE_MCP_URL, {}, b"{}", 5), calls

    def test_declared_content_length_completes_sse_without_a_final_closed_socket_read(self):
        body = b'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n\n'
        chunks = [body[:17], body[17:]]
        headers = {"Content-Type": "text/event-stream", "Content-Length": str(len(body))}
        (status, ctype, raw), calls = self._remote_post_with_response(
            chunks, headers, OSError(9, "Bad file descriptor")
        )
        self.assertEqual((status, ctype, raw), (200, "text/event-stream", body))
        self.assertEqual(
            len(calls), len(chunks), "the closed socket was read after the declared body"
        )

    def test_declared_content_length_truncated_at_eof_is_a_transport_failure(self):
        with self.assertRaises(git._TransportError):
            self._remote_post_with_response(
                [b"abc", b""], {"Content-Type": "application/json", "Content-Length": "4"}
            )

    def test_declared_content_length_truncated_by_socket_close_is_a_transport_failure(self):
        with self.assertRaises(git._TransportError):
            self._remote_post_with_response(
                [b"abc"],
                {"Content-Type": "application/json", "Content-Length": "4"},
                OSError(9, "Bad file descriptor"),
            )

    def test_transfer_coding_ignores_a_misleading_content_length(self):
        body = b'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{}}\n\n'
        (status, ctype, raw), calls = self._remote_post_with_response(
            [body, b""],
            {
                "Content-Type": "text/event-stream",
                "Content-Length": "1",
                "Transfer-Encoding": "chunked",
            },
            chunked=True,
        )
        self.assertEqual((status, ctype, raw), (200, "text/event-stream", body))
        self.assertEqual(len(calls), 2)

    def test_unknown_content_length_still_reads_to_eof(self):
        (status, ctype, raw), calls = self._remote_post_with_response(
            [b"abc", b""], {"Content-Type": "application/json"}
        )
        self.assertEqual((status, ctype, raw), (200, "application/json", b"abc"))
        self.assertEqual(len(calls), 2)

    def test_unknown_content_length_closed_after_body_completes_the_body(self):
        (status, ctype, raw), calls = self._remote_post_with_response(
            [b"abc"],
            {"Content-Type": "application/json"},
            OSError(9, "Bad file descriptor"),
        )
        self.assertEqual((status, ctype, raw), (200, "application/json", b"abc"))
        self.assertEqual(len(calls), 2)

    def test_unknown_content_length_post_body_settimeout_close_completes_the_body(self):
        (status, ctype, raw), calls = self._remote_post_with_response(
            [b"abc"],
            {"Content-Type": "application/json"},
            close_after_body=True,
        )
        self.assertEqual((status, ctype, raw), (200, "application/json", b"abc"))
        self.assertEqual(len(calls), 1)

    def test_unknown_content_length_timeout_after_body_is_a_transport_failure(self):
        with self.assertRaises(git._TransportError):
            self._remote_post_with_response(
                [b"abc"],
                {"Content-Type": "application/json"},
                TimeoutError("timed out"),
            )

    def test_truncated_body_failure_says_the_answer_was_cut_short(self):
        exc = git._TransportError(True, "truncated response")
        self.assertEqual(
            git._failure(exc, False),
            "the hosted endpoint closed the answer before its declared length (no direct fallback)",
        )
        self.assertIn(git._REMOTE_UNKNOWN, git._failure(exc, True))

    # AFC-638:  a response that arrived without an exposed raw socket must be
    # read, not discarded, and a sent request whose answer is lost must not be
    # reported as "could not be reached".
    def _remote_post_without_sock(self, chunks, headers, fp="raw-none"):
        chunks = list(chunks)

        class Response:
            status = 200

            def __init__(self):
                self.headers = headers
                self.chunked = False
                if fp == "raw-none":
                    self.fp = types.SimpleNamespace(raw=types.SimpleNamespace(_sock=None))
                elif fp == "no-raw":
                    self.fp = types.SimpleNamespace()
                else:
                    self.fp = None

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read1(self, size):
                if chunks:
                    return chunks.pop(0)
                return b""

        class FakeOpener:
            def open(self, req, timeout=None):
                return Response()

        with mock.patch.object(git.urllib.request, "build_opener", lambda *handlers: FakeOpener()):
            return git._remote_post(git.REMOTE_MCP_URL, {}, b"{}", 5)

    def test_response_without_a_socket_returns_its_body(self):
        body = b'{"jsonrpc":"2.0","id":1,"result":{}}'
        for fp in ("raw-none", "no-raw", "none"):
            (status, ctype, raw) = self._remote_post_without_sock(
                [body[:10], body[10:], b""],
                {
                    "Content-Type": "application/json",
                    "Content-Length": str(len(body)),
                    "Connection": "close",
                },
                fp=fp,
            )
            self.assertEqual((status, raw), (200, body), fp)

    def test_response_without_a_socket_unknown_length_reads_to_eof(self):
        (status, ctype, raw) = self._remote_post_without_sock(
            [b"abc", b""], {"Content-Type": "application/json", "Connection": "close"}
        )
        self.assertEqual((status, ctype, raw), (200, "application/json", b"abc"))

    def test_sent_failure_says_the_answer_was_lost_not_unreachable(self):
        for reason in ("transport", "deadline", "unreachable"):
            read_msg = git._failure(git._TransportError(True, reason), False)
            self.assertIn("answer was lost", read_msg, reason)
            self.assertNotIn("could not be reached", read_msg, reason)
            write_msg = git._failure(git._TransportError(True, reason), True)
            self.assertIn("answer was lost", write_msg, reason)
            self.assertIn(git._REMOTE_UNKNOWN, write_msg, reason)

    def test_unsent_failure_still_says_could_not_be_reached(self):
        msg = git._failure(git._TransportError(False, "unreachable"), True)
        self.assertIn("could not be reached", msg)
        self.assertNotIn("may or may not have been applied", msg)

    # 5. The program name cannot carry newline/tab into stderr lines.
    def test_prog_escapes_newline_and_tab(self):
        with mock.patch.dict(os.environ, {"SIMPLE_GIT_ARGV0": "evil\nname\there"}):
            self.assertEqual(git.prog(), "evil\\nname\\there")

    # 6. Malformed leaf constraints:  clean refusal at discovery, clean False in _type_ok.
    def _schema_refusal(self, schema):
        t = FakeTransport(pages=[[make_tool("gr_wf_repo_get", schema)]])
        code, out, err = run_cli(["list"], env={"SIMPLE_TOOLS_BEARER": BEARER}, transport=t)
        self.assertEqual(code, 1)
        self.assertIn("missing or unreadable schema", err)

    def test_malformed_leaf_bounds_make_the_schema_unreadable(self):
        for bad in (
            {"type": "object", "properties": {"n": {"type": "integer", "minimum": "x"}}},
            {"type": "object", "properties": {"n": {"type": "integer", "minimum": True}}},
            {"type": "object", "properties": {"s": {"type": "string", "minLength": 1.5}}},
            {"type": "object", "properties": {"s": {"type": "string", "pattern": 5}}},
            {"type": "object", "properties": {"s": {"type": "string", "enum": "abc"}}},
            {"type": "object", "properties": {"a": {"type": "array", "items": "x"}}},
            {"type": "object", "anyOf": [{"properties": {"n": {"maximum": "x"}}}]},
        ):
            self._schema_refusal(bad)

    def test_type_ok_guards_return_false_without_a_traceback(self):
        self.assertFalse(git._type_ok({"type": "integer", "minimum": "x"}, 5))
        self.assertFalse(git._type_ok({"type": "integer", "maximum": None or "x"}, 5))
        self.assertFalse(git._type_ok({"type": "string", "minLength": "x"}, "abc"))
        self.assertFalse(git._type_ok({"type": "string", "maxLength": True}, "abc"))
        self.assertFalse(git._type_ok({"type": "string", "enum": "abc"}, "a"))
        self.assertFalse(git._type_ok({"type": "string", "pattern": 5}, "abc"))
        self.assertFalse(git._type_ok({"type": "array", "minItems": "x"}, []))
        # Well-formed leaves still pass.
        self.assertTrue(git._type_ok({"type": "integer", "minimum": 1, "maximum": 9}, 5))
        self.assertTrue(git._type_ok({"type": "string", "minLength": 1, "enum": ["a"]}, "a"))
        self.assertTrue(git._type_ok({"type": "array", "minItems": 0, "maxItems": 2}, [1]))


REAL_SCANNER = Path(os.path.realpath(str(IMPL))).parent.parent / "simple_tools" / "secretscan.py"


@unittest.skipUnless(
    REAL_SCANNER.is_file(), "scripts/simple_tools/secretscan.py not available here"
)
class TestRealSharedScanner(unittest.TestCase):
    """The actual fleet scanner, loaded exactly the way the implementation loads it."""

    def _scanner(self):
        loader = importlib.machinery.SourceFileLoader("_real_secretscan", str(REAL_SCANNER))
        spec = importlib.util.spec_from_loader("_real_secretscan", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module

    def test_plain_text_passes(self):
        self.assertIsNone(self._scanner().scan("an ordinary commit message", known=[BEARER]))

    def test_known_token_is_flagged(self):
        self.assertIsNotNone(self._scanner().scan("the token is " + BEARER, known=[BEARER]))

    def test_cli_end_to_end_with_the_real_scanner(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_issue_create", "--args-json", json.dumps({"title": "token " + BEARER})],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
            scanner="real",
        )
        self.assertEqual(code, 2)
        self.assertIn("secret_scan:", err)
        self.assertNotIn(BEARER, err)
        self.assertEqual([c[0] for c in t.calls], ["identities"])

    def test_cli_clean_call_passes_with_the_real_scanner(self):
        t = FakeTransport()
        code, out, err = run_cli(
            ["call", "gr_wf_repo_get", "--args-json", '{"owner":"o"}'],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
            scanner="real",
        )
        self.assertEqual(code, 0, err)


class TestReadiness(unittest.TestCase):
    def fixture(self):
        self.head = "a" * 40
        self.base = "b" * 40
        self.calls = []
        self.data = {
            "gr_wf_pr_get": {
                "pull": {
                    "number": 1,
                    "head": {"sha": self.head},
                    "base": {"sha": self.base},
                    "state": "open",
                    "merged": False,
                    "draft": False,
                    "mergeable": True,
                    "mergeable_state": "clean",
                }
            },
            "gr_wf_review_threads": {
                "threads": {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}
            },
            "gr_wf_checks": {
                "checks": [
                    {
                        "id": 1,
                        "name": "ci",
                        "head_sha": self.head,
                        "status": "completed",
                        "conclusion": "success",
                    }
                ],
                "complete": True,
            },
            "gr_wf_commit_statuses": {"statuses": [], "complete": True},
            "gr_wf_pr_reviews_page": {
                "number": 1,
                "head_sha": self.head,
                "page": 1,
                "has_more": False,
                "reviews": [
                    {"id": 1, "author": {"id": 9}, "state": "APPROVED", "commit_id": self.head}
                ],
            },
        }

        def read(name, args):
            self.calls.append((name, args))
            value = self.data[name]
            if callable(value):
                return value(args)
            return value

        self.read = read
        return self

    def run_report(self):
        return git.collect_readiness(self.read, "Owner/Repo", 1)

    def test_clean_report_is_not_merge_authority(self):
        self.fixture()
        r = self.run_report()
        self.assertEqual(r["verdict"], "observed_checks_passed")
        self.assertTrue(r["complete"])
        self.assertFalse(r["merge_authorized"])
        self.assertEqual(r["github_block_reason"], "unknown")
        self.assertTrue(all(name in git.READ_TOOLS for name, _ in self.calls))

    def test_issue_comments_cannot_be_threads(self):
        self.fixture()
        self.data["gr_wf_review_threads"] = {"comments": []}
        r = self.run_report()
        self.assertEqual(r["verdict"], "unknown")
        self.assertNotIn("review_threads", r)

    def test_exhausts_review_thread_connection_and_counts_outdated_open(self):
        self.fixture()

        def threads(args):
            second = args.get("cursor") == "next"
            return {
                "threads": {
                    "nodes": [
                        {
                            "id": "t2" if second else "t1",
                            "isResolved": not second,
                            "isOutdated": second,
                        }
                    ],
                    "pageInfo": {
                        "hasNextPage": not second,
                        "endCursor": None if second else "next",
                    },
                }
            }

        self.data["gr_wf_review_threads"] = threads
        r = self.run_report()
        self.assertEqual(r["review_threads"]["total"], 2)
        self.assertEqual(r["review_threads"]["unresolved"][0]["id"], "t2")
        self.assertEqual(r["verdict"], "blocked")

    def test_duplicate_thread_and_cursor_fail_closed(self):
        self.fixture()
        self.data["gr_wf_review_threads"] = {
            "threads": {"nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": "loop"}}
        }
        self.assertEqual(self.run_report()["verdict"], "unknown")
        self.data["gr_wf_review_threads"]["threads"]["nodes"] = [
            {"id": "t", "isResolved": True, "isOutdated": False}
        ] * 2
        self.assertEqual(self.run_report()["verdict"], "unknown")

    def test_page_bound_fails_closed(self):
        self.fixture()

        def threads(args):
            return {
                "threads": {
                    "nodes": [],
                    "pageInfo": {
                        "hasNextPage": True,
                        "endCursor": (args.get("cursor") or "") + "x",
                    },
                }
            }

        self.data["gr_wf_review_threads"] = threads
        r = git.collect_readiness(self.read, "Owner/Repo", 1, max_pages=2)
        self.assertFalse(r["complete"])
        self.assertIn("review-thread page bound reached", r["unknowns"])

    def test_checks_incomplete_unknown_wrong_head_and_empty(self):
        for value in (False, "unknown", 1):
            self.fixture()
            self.data["gr_wf_checks"]["complete"] = value
            self.assertEqual(self.run_report()["verdict"], "unknown")
        self.fixture()
        self.data["gr_wf_checks"]["checks"][0]["head_sha"] = self.base
        self.assertEqual(self.run_report()["verdict"], "unknown")
        self.fixture()
        self.data["gr_wf_checks"]["checks"] = []
        self.assertEqual(self.run_report()["verdict"], "unknown")

    def test_pending_and_failure_checks_block(self):
        for status, conclusion in [("in_progress", None), ("completed", "failure")]:
            self.fixture()
            self.data["gr_wf_checks"]["checks"][0].update(status=status, conclusion=conclusion)
            self.assertEqual(self.run_report()["verdict"], "blocked")

    def test_head_or_base_change_requires_new_report(self):
        import copy

        for side in ("head", "base"):
            self.fixture()
            count = [0]
            original = self.data["gr_wf_pr_get"]

            def pull(args):
                count[0] += 1
                value = copy.deepcopy(original)
                if count[0] > 1:
                    value["pull"][side]["sha"] = "c" * 40
                return value

            self.data["gr_wf_pr_get"] = pull
            self.assertEqual(self.run_report()["verdict"], "unknown")

    def test_expected_head_mismatch_stops_before_threads(self):
        self.fixture()
        r = git.collect_readiness(self.read, "Owner/Repo", 1, "c" * 40)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(r["verdict"], "unknown")

    def test_reviews_paginate_and_changes_requested_block(self):
        self.fixture()

        def reviews(args):
            p = args["page"]
            return {
                "number": 1,
                "head_sha": self.head,
                "page": p,
                "has_more": p == 1,
                "reviews": [
                    {
                        "id": p,
                        "author": {"id": p},
                        "commit_id": self.head,
                        "state": "APPROVED" if p == 1 else "CHANGES_REQUESTED",
                    }
                ],
            }

        self.data["gr_wf_pr_reviews_page"] = reviews
        self.assertEqual(self.run_report()["verdict"], "blocked")

    def test_no_current_review_and_truncated_statuses_unknown(self):
        self.fixture()
        self.data["gr_wf_pr_reviews_page"]["reviews"][0]["commit_id"] = self.base
        self.assertEqual(self.run_report()["verdict"], "unknown")
        self.fixture()
        self.data["gr_wf_commit_statuses"]["complete"] = False
        self.assertEqual(self.run_report()["verdict"], "unknown")

    def test_newest_status_context_wins(self):
        self.fixture()
        self.data["gr_wf_commit_statuses"]["statuses"] = [
            {"context": "ci", "state": "success"},
            {"context": "ci", "state": "failure"},
        ]
        self.assertEqual(self.run_report()["verdict"], "observed_checks_passed")

    def test_github_blocked_does_not_invent_specific_reason(self):
        self.fixture()
        self.data["gr_wf_pr_get"]["pull"]["mergeable_state"] = "blocked"
        r = self.run_report()
        self.assertEqual(r["verdict"], "blocked")
        self.assertEqual(r["github_block_reason"], "unknown")

    def test_closed_and_draft_block(self):
        for field, value in [("state", "closed"), ("draft", True), ("merged", True)]:
            self.fixture()
            self.data["gr_wf_pr_get"]["pull"][field] = value
            self.assertEqual(self.run_report()["verdict"], "blocked")

    def test_decisive_review_uses_id_not_fetch_order(self):
        for reverse in (True, False):
            self.fixture()
            rows = [
                dict(id=10, author={"id": 9}, state="APPROVED", commit_id=self.head),
                dict(id=20, author={"id": 9}, state="CHANGES_REQUESTED", commit_id=self.head),
            ]
            self.data["gr_wf_pr_reviews_page"]["reviews"] = (
                list(reversed(rows)) if reverse else rows
            )
            self.assertEqual(self.run_report()["verdict"], "blocked")

    def test_validation_and_actor_refusals_produce_unknown_json(self):
        from types import SimpleNamespace

        for failed in ("validate_arguments", "resolve_actor", "remote_call"):
            with (
                mock.patch.object(git, "validate_arguments"),
                mock.patch.object(git, "resolve_actor", side_effect=lambda e, a, *x: a),
                mock.patch.object(git, "remote_call"),
                mock.patch.object(git, failed, side_effect=SystemExit(1)),
            ):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    status = git.cmd_readiness(
                        {"gr_wf_pr_get": {"read": True}},
                        SimpleNamespace(repo="Owner/Repo", number=1, expected_head=None),
                        "bearer",
                        "WISE",
                        None,
                    )
                self.assertEqual(status, 1)
                self.assertEqual(json.loads(output.getvalue())["verdict"], "unknown")

    def test_a_relay_refusal_is_named_instead_of_unknown(self):
        from types import SimpleNamespace

        reasons = (
            "seat_not_in_policy",
            "bearer_rejected",
            "no_app_credential",
            "verifier_unavailable",
            "unauthenticated",
        )
        for reason in reasons:
            with (
                mock.patch.object(git, "validate_arguments"),
                mock.patch.object(git, "resolve_actor", side_effect=lambda e, a, *x: a),
                mock.patch.object(
                    git,
                    "remote_call",
                    side_effect=git.HostedToolExit(1, "relay_refused", reason),
                ),
            ):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    status = git.cmd_readiness(
                        {"gr_wf_pr_get": {"read": True}},
                        SimpleNamespace(repo="Owner/Repo", number=1, expected_head=None),
                        "bearer",
                        "ZC",
                        None,
                    )
                report = json.loads(output.getvalue())
                self.assertEqual(status, 1, reason)
                self.assertEqual(report["verdict"], reason)
                self.assertEqual(report["relay_reason"], reason)
                self.assertEqual(report["unknowns"], [])

    def test_parser_report_only(self):
        a = git.build_parser().parse_args(
            ["readiness", "Owner/Repo", "1", "--expected-head", "a" * 40]
        )
        self.assertEqual(a.cmd, "readiness")


class RemoteCodeAllowList(unittest.TestCase):
    """The hosted server's error codes are recognized, so a hold is shown as a hold and not as a generic error."""

    def test_every_hosted_error_code_is_allowed(self):
        src = Path(__file__).resolve().parents[1] / "simple-tools-mcp" / "src"
        found = set()
        for path in src.glob("*.js"):
            text = path.read_text()
            found.update(re.findall(r'new ToolError\("([a-z_]+)"', text))
            found.update(re.findall(r'(?<![A-Za-z])ToolError\("([a-z_]+)"', text))
        self.assertTrue(found)
        self.assertEqual(found - set(git._REMOTE_CODES), set())

    def test_origin_held_keeps_its_code(self):
        self.assertEqual(
            git._error_code_of({"structuredContent": {"code": "origin_held"}}), "origin_held"
        )
        self.assertEqual(
            git._error_code_of({"_meta": {"simple-tools/error": {"code": "origin_held"}}}),
            "origin_held",
        )
        self.assertEqual(
            git._error_code_of({"content": [{"type": "text", "text": '{"code": "origin_held"}'}]}),
            "origin_held",
        )

    def test_a_lookalike_or_non_string_code_is_not_recognized(self):
        for code in ("origin_held_extra", "ORIGIN_HELD", "ghp_" + "A" * 40, 5, None):
            self.assertIsNone(git._error_code_of({"structuredContent": {"code": code}}))


if __name__ == "__main__":
    unittest.main()


PUBLISH_TOOLS = [
    make_tool(
        "gr_wf_files_put",
        {
            "type": "object",
            "properties": {
                "repo": {"type": "string"},
                "branch": {"type": "string"},
                "message": {"type": "string"},
                "files": {"type": "array"},
                "expected_head_sha": {"type": "string"},
                "identity": {"type": "string"},
            },
        },
        "put files",
    ),
    make_tool(
        "gr_wf_branch_get",
        {
            "type": "object",
            "properties": {
                "repo": {"type": "string"},
                "branch": {"type": "string"},
                "identity": {"type": "string"},
            },
        },
        "branch get",
    ),
    make_tool(
        "gr_wf_tree",
        {
            "type": "object",
            "properties": {
                "repo": {"type": "string"},
                "ref": {"type": "string"},
                "identity": {"type": "string"},
            },
        },
        "tree",
    ),
]

PUBLISH_HEAD = "1" * 40
PUBLISH_COMMIT = "2" * 40


def _ok_result(structured):
    return {
        "structuredContent": structured,
        "content": [{"type": "text", "text": "done"}],
        "isError": False,
    }


def _publish_setup(testcase, tree_entries, include_tree_tool=True, truncated=False):
    """A publish rerun whose outcome store already records branch + batch 1 as ok.  Returns (transport, out, err, code)."""
    tmp = tempfile.TemporaryDirectory()
    testcase.addCleanup(tmp.cleanup)
    local = Path(tmp.name) / "x.md"
    data = b"hello publish\n"
    local.write_bytes(data)
    files = [("docs/x.md", data)]
    key = git._publish_key("o/r", "feature", "main", "m", files)
    store = {key: {"batches": {"branch": "ok", "1": "ok"}}}
    (Path(tmp.name) / "publish-outcomes.json").write_text(json.dumps(store))
    tools = (
        list(PUBLISH_TOOLS)
        if include_tree_tool
        else [t for t in PUBLISH_TOOLS if t["name"] != "gr_wf_tree"]
    )
    transport = FakeTransport(
        pages=[tools],
        seat="CODEX",
        call_results={
            "gr_wf_branch_get": _ok_result({"branch": {"commit": {"sha": PUBLISH_HEAD}}}),
            "gr_wf_tree": _ok_result(
                {"sha": "3" * 40, "truncated": truncated, "entries": tree_entries}
            ),
            "gr_wf_files_put": _ok_result({"commit": PUBLISH_COMMIT}),
        },
    )
    code, out, err = run_cli(
        [
            "publish",
            "--repo",
            "o/r",
            "--branch",
            "feature",
            "--base",
            "main",
            "--message",
            "m",
            "--file",
            f"{local}=docs/x.md",
        ],
        env={"SIMPLE_TOOLS_BEARER": BEARER, "SIMPLE_GIT_STATE_DIR": tmp.name},
        transport=transport,
    )
    return transport, out, err, code


class TestPublishRerunTrustsLiveTree(unittest.TestCase):
    def test_ledger_ok_but_live_tree_missing_the_batch_recommits(self):
        # The branch was reset or rewritten after batch 1 was recorded:  the live tree lacks the file.
        transport, out, err, code = _publish_setup(self, tree_entries=[])
        self.assertEqual(code, 0, err)
        puts = [args for name, args in transport.calls if name == "gr_wf_files_put"]
        self.assertEqual(len(puts), 1, transport.calls)
        self.assertEqual(puts[0]["expected_head_sha"], PUBLISH_HEAD)
        self.assertIn("missing from the branch", out)

    def test_ledger_ok_and_live_tree_has_the_batch_skips(self):
        data = b"hello publish\n"
        tree = [{"type": "blob", "path": "docs/x.md", "sha": git._git_blob_sha(data)}]
        transport, out, err, code = _publish_setup(self, tree_entries=tree)
        self.assertEqual(code, 0, err)
        puts = [args for name, args in transport.calls if name == "gr_wf_files_put"]
        self.assertEqual(puts, [], transport.calls)
        self.assertIn("already committed by an earlier run", out)

    def test_ledger_ok_trusted_when_live_tree_unreadable(self):
        transport, out, err, code = _publish_setup(self, tree_entries=[], include_tree_tool=False)
        self.assertEqual(code, 0, err)
        puts = [args for name, args in transport.calls if name == "gr_wf_files_put"]
        self.assertEqual(puts, [], transport.calls)
        self.assertIn("already committed by an earlier run", out)

    def test_ledger_ok_trusted_when_live_tree_truncated(self):
        # A truncated tree answer cannot prove the batch's file absent:  the read is
        # unverified, so the ledger record stands and nothing is recommitted.
        transport, out, err, code = _publish_setup(self, tree_entries=[], truncated=True)
        self.assertEqual(code, 0, err)
        puts = [args for name, args in transport.calls if name == "gr_wf_files_put"]
        self.assertEqual(puts, [], transport.calls)
        self.assertIn("already committed by an earlier run", out)


DISPATCH_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["repo", "workflow", "ref", "identity"],
    "properties": {
        "repo": {"type": "string"},
        "workflow": {"type": "string"},
        "ref": {"type": "string"},
        "inputs": {
            "type": "object",
            "maxProperties": 32,
            "additionalProperties": {
                "anyOf": [
                    {"type": "string", "maxLength": 1024},
                    {"type": "number"},
                    {"type": "boolean"},
                ]
            },
        },
        "intent_id": {"type": "string", "pattern": r"^[A-Za-z0-9][A-Za-z0-9_.:-]{7,99}$"},
        "expected_head_sha": {"type": "string", "pattern": r"^[0-9a-f]{40}$"},
        "identity": {"type": "string", "enum": ["ECHO"]},
    },
}


def dispatch_entry():
    return {
        "name": "gr_workflow_dispatch",
        "read": False,
        "input_bytes": 65536,
        "schema": json.loads(json.dumps(DISPATCH_SCHEMA)),
    }


DISPATCH_BASE = {"repo": "o/r", "workflow": "w.yml", "ref": "main", "identity": "ECHO"}


class TestLeafAnyOf(unittest.TestCase):
    """Fail-closed leaf-union semantics in _type_ok:  a recognized anyOf never falls through to a
    looser reading, a malformed union (non-list, empty, non-dict variant) refuses, and sibling
    constraints still apply to a matched variant - they intersect, never replace."""

    def test_empty_any_of_refuses(self):
        self.assertFalse(git._type_ok({"anyOf": []}, "x"))

    def test_non_list_any_of_refuses(self):
        self.assertFalse(git._type_ok({"anyOf": "string"}, "x"))

    def test_non_dict_variant_refuses(self):
        self.assertFalse(git._type_ok({"anyOf": [{"type": "string"}, 42]}, "x"))

    def test_no_matching_variant_refuses(self):
        self.assertFalse(git._type_ok({"anyOf": [{"type": "string"}]}, 5))

    def test_bool_is_not_a_number_variant(self):
        self.assertFalse(git._type_ok({"anyOf": [{"type": "number"}]}, True))

    def test_sibling_type_still_applies(self):
        self.assertFalse(git._type_ok({"type": "number", "anyOf": [{"type": "string"}]}, "abc"))
        self.assertTrue(git._type_ok({"type": "string", "anyOf": [{"type": "string"}]}, "abc"))

    def test_sibling_scalar_constraints_still_apply(self):
        schema = {"anyOf": [{"type": "string"}], "maxLength": 3}
        self.assertFalse(git._type_ok(schema, "abcd"))
        self.assertTrue(git._type_ok(schema, "abc"))

    def test_union_without_siblings_still_accepts(self):
        schema = {
            "anyOf": [
                {"type": "string", "maxLength": 1024},
                {"type": "number"},
                {"type": "boolean"},
            ]
        }
        self.assertTrue(git._type_ok(schema, "v"))
        self.assertTrue(git._type_ok(schema, 1.5))
        self.assertTrue(git._type_ok(schema, False))
        self.assertFalse(git._type_ok(schema, None))

    def test_annotation_only_siblings_add_no_check(self):
        schema = {
            "description": "an input value",
            "anyOf": [{"type": "string"}, {"type": "number"}, {"type": "boolean"}],
        }
        self.assertTrue(git._type_ok(schema, 5))
        self.assertTrue(git._type_ok(schema, True))
        self.assertTrue(git._type_ok(schema, "v"))
        self.assertFalse(git._type_ok(schema, None))

    def test_a_definite_later_variant_wins_over_a_deferred_pattern(self):
        schema = {
            "anyOf": [
                {"type": "string", "pattern": "^[0-9a-f]{40}$"},
                {"type": "string", "maxLength": 8},
            ]
        }
        checks: list = []
        self.assertTrue(git._type_ok(schema, "main", checks))
        self.assertEqual(checks, [])  # settled by the second variant;  nothing deferred

    def test_one_deferred_variant_defers_its_pattern(self):
        schema = {"anyOf": [{"type": "string", "pattern": "^[0-9a-f]{40}$"}, {"type": "number"}]}
        checks: list = []
        self.assertTrue(git._type_ok(schema, "abc", checks))
        self.assertEqual(checks, [("^[0-9a-f]{40}$", "abc")])

    def test_two_deferred_variants_refuse(self):
        schema = {
            "anyOf": [{"type": "string", "pattern": "^a"}, {"type": "string", "pattern": "^b"}]
        }
        self.assertFalse(git._type_ok(schema, "bc", []))


class TestDispatchInputs(unittest.TestCase):
    """gr_workflow_dispatch advertises flat scalar `inputs` (additionalProperties + maxProperties):  the
    client validates representative values pre-network instead of refusing every non-empty object, and
    strictness is unchanged for schemas that do not declare additionalProperties."""

    BASE = DISPATCH_BASE

    def test_scalar_inputs_validate(self):
        args = dict(
            self.BASE,
            inputs={"expected_source_sha": "a" * 40, "dry": True, "count": 2, "ratio": 1.5},
        )
        git.validate_arguments(dispatch_entry(), args)

    def test_nested_object_value_is_refused(self):
        with self.assertRaises(SystemExit):
            git.validate_arguments(dispatch_entry(), dict(self.BASE, inputs={"bad": {"nested": 1}}))

    def test_array_and_null_values_are_refused(self):
        for bad in (["x"], None):
            with self.assertRaises(SystemExit):
                git.validate_arguments(dispatch_entry(), dict(self.BASE, inputs={"bad": bad}))

    def test_inputs_past_the_key_cap_are_refused(self):
        with self.assertRaises(SystemExit):
            git.validate_arguments(
                dispatch_entry(), dict(self.BASE, inputs={f"k{i}": "v" for i in range(33)})
            )

    def test_string_values_past_the_length_cap_are_refused(self):
        with self.assertRaises(SystemExit):
            git.validate_arguments(dispatch_entry(), dict(self.BASE, inputs={"long": "x" * 1025}))

    def test_strict_object_still_refuses_unknown_keys(self):
        entry = {"name": "gr_wf_issue_create", "read": False, "schema": dict(WRITE_SCHEMA)}
        with self.assertRaises(SystemExit):
            git.validate_arguments(entry, {"title": "t", "identity": "ECHO", "extra": 1})

    def test_bare_object_still_refuses_unknown_keys(self):
        entry = {
            "name": "gr_x",
            "read": False,
            "schema": {"type": "object", "properties": {"inputs": {"type": "object"}}},
        }
        with self.assertRaises(SystemExit):
            git.validate_arguments(entry, {"inputs": {"k": "v"}})

    def test_a_refused_inputs_write_is_never_sent(self):
        t = FakeTransport([[make_tool("gr_workflow_dispatch", DISPATCH_SCHEMA)]])
        code, _out, err = run_cli(
            [
                "call",
                "gr_workflow_dispatch",
                "--args-json",
                json.dumps(dict(self.BASE, inputs={"bad": {"nested": 1}})),
            ],
            env={"SIMPLE_TOOLS_BEARER": BEARER},
            transport=t,
        )
        self.assertEqual(code, 2)
        self.assertIn("do not match", err)
        self.assertNotIn("gr_workflow_dispatch", [c[0] for c in t.calls])
