"""Offline synthetic tests. No credentials, network or live writes; files only in temp folders."""

import base64
import contextlib
import http.client
import http.server
import importlib.util
import io
import json
import os
import secrets
import socket
import stat
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "adapter", Path(__file__).with_name("assigned-hosted-stdio.py")
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
TOKEN = "sbt_echo_" + "A" * 43


class Response(io.BytesIO):
    def __init__(self, data, status=200, kind="application/json", session=None):
        super().__init__(data)
        self.status = status
        self.headers = {"Content-Type": kind}
        if session is not None:
            self.headers["Mcp-Session-Id"] = session


class AdapterTests(unittest.TestCase):
    def message(self, method="tools/call", identity="ECHO"):
        return {
            "jsonrpc": "2.0",
            "id": 7,
            "method": method,
            "params": {"name": "gr_merge_pr", "arguments": {"identity": identity}},
        }

    def reply(self, result=None):
        return {"jsonrpc": "2.0", "id": 7, "result": result or {"content": []}}

    def test_only_assigned_bearer_formats_no_generic_oauth(self):
        for invalid in ("", "oauth-token", TOKEN + "\nprivate", "gbb_role_short"):
            with self.assertRaises(mod.TransportFailure):
                mod.Adapter(invalid)
        self.assertEqual(mod.Adapter(TOKEN).identity, "ECHO")
        self.assertEqual(mod.Adapter("gbb_fixer_" + "B" * 43).identity, "GB-FIXER")

    def test_cross_seat_refused_before_transport(self):
        def never(*args, **kw):
            self.fail("cross-seat reached network")

        result = mod.Adapter(TOKEN, never).call(self.message(identity="WISE"))
        self.assertEqual(
            json.loads(result["result"]["content"][0]["text"])["code"], "identity_not_allowed"
        )

    def test_fixed_https_endpoint_bearer_only_and_transparent_tool_payload(self):
        expected = self.reply(
            {"isError": True, "structuredContent": {"outcome": "unknown"}, "content": []}
        )
        seen = []

        def opener(request, timeout):
            seen.append(request)
            self.assertEqual(timeout, 120)
            self.assertEqual(request.full_url, mod.ENDPOINT)
            self.assertEqual(request.headers["Authorization"], "Bearer " + TOKEN)
            self.assertFalse(any("cf-access" in k.lower() for k in request.headers))
            return Response(json.dumps(expected).encode())

        self.assertEqual(mod.Adapter(TOKEN, opener).call(self.message()), expected)
        self.assertEqual(len(seen), 1)

    def test_session_and_protocol_follow_initialize(self):
        calls = []

        def opener(request, timeout):
            calls.append(request)
            if len(calls) == 1:
                return Response(
                    json.dumps(self.reply({"protocolVersion": "2025-03-26"})).encode(),
                    session="session-1",
                )
            self.assertEqual(request.headers["Mcp-session-id"], "session-1")
            self.assertEqual(request.headers["Mcp-protocol-version"], "2025-03-26")
            return Response(json.dumps(self.reply()).encode())

        adapter = mod.Adapter(TOKEN, opener)
        adapter.call(self.message("initialize"))
        adapter.call(self.message("tools/list"))

    def test_sse_multiline_data_ignores_heartbeat_and_matches_id(self):
        raw = b': heartbeat\n\nevent: message\ndata: {"jsonrpc":"2.0",\ndata: "id":7,"result":{"tools":[{"name":"gr_merge_pr"}]}}\n\n'
        result = mod.Adapter(TOKEN, lambda *a, **kw: Response(raw, kind="text/event-stream")).call(
            self.message("tools/list")
        )
        self.assertEqual(result["result"]["tools"][0]["name"], "gr_merge_pr")

    def test_notifications_stay_local_with_no_stdio_response(self):
        def never(*args, **kw):
            self.fail("a notification reached the network")

        adapter = mod.Adapter(TOKEN, never)
        for method in (
            "notifications/initialized",
            "notifications/cancelled",
            "notifications/roots/list_changed",
        ):
            self.assertIsNone(adapter.call({"jsonrpc": "2.0", "method": method}))

    def test_bare_tool_call_sends_a_protocol_version_without_initialize(self):
        seen = []

        def opener(request, timeout):
            seen.append(request)
            return Response(json.dumps(self.reply()).encode())

        mod.Adapter(TOKEN, opener).call(self.message())
        self.assertEqual(seen[0].headers["Mcp-protocol-version"], mod.DEFAULT_PROTOCOL)
        self.assertNotIn("Mcp-session-id", seen[0].headers)

    def test_first_initialize_names_no_protocol_version(self):
        seen = []

        def opener(request, timeout):
            seen.append(request)
            return Response(json.dumps(self.reply({"protocolVersion": "2025-06-18"})).encode())

        mod.Adapter(TOKEN, opener).call(self.message("initialize"))
        self.assertNotIn("Mcp-protocol-version", seen[0].headers)

    def test_http_transport_parse_loss_are_unknown_no_prose_no_retry(self):
        cases = [
            OSError(TOKEN),
            urllib.error.HTTPError("u", 403, TOKEN, {}, io.BytesIO(TOKEN.encode())),
            urllib.error.HTTPError("u", 409, "pending", {}, io.BytesIO(b"not-json")),
            urllib.error.HTTPError("u", 302, "redirect", {}, io.BytesIO(b"provider-prose")),
        ]
        for exc in cases:
            calls = []

            def opener(*a, calls=calls, exc=exc, **kw):
                calls.append(1)
                raise exc

            result = mod.Adapter(TOKEN, opener).call(self.message())
            self.assertEqual(
                json.loads(result["result"]["content"][0]["text"])["code"], "outcome_unknown"
            )
            self.assertNotIn(TOKEN, json.dumps(result))
            self.assertEqual(len(calls), 1)

    def test_malformed_oversized_secret_wrongid_or_duplicate_response_unknown(self):
        cases = [
            b"not-json",
            b"[]",
            b"x" * (mod.MAX_BYTES + 1),
            json.dumps(self.reply({"private": TOKEN})).encode(),
            b'{"jsonrpc":"2.0","id":8,"result":{}}',
        ]
        for raw in cases:
            result = mod.Adapter(TOKEN, lambda *a, raw=raw, **kw: Response(raw)).call(
                self.message()
            )
            self.assertTrue(result["result"]["isError"])
            self.assertNotIn(TOKEN, json.dumps(result))
        raw = b'data: {"jsonrpc":"2.0","id":7,"result":{}}\n\n' * 2
        result = mod.Adapter(TOKEN, lambda *a, **kw: Response(raw, kind="text/event-stream")).call(
            self.message()
        )
        self.assertTrue(result["result"]["isError"])

    def test_all_family_calls_receive_only_credential_assigned_identity(self):
        names = [
            "whoami",
            "zulip_inbox",
            "linear_whoami",
            "notes_list",
            "recall_stats",
            "fleetlink_whoami",
            "eavesdropper_status",
            "gr_open_pr",
            "gr_edit_pr",
            "gr_reply_thread",
            "gr_comment_pr",
            "gr_merge_pr",
            "gr_workflow_dispatch",
            "gr_resolve_thread",
        ]

        def opener(request, timeout):
            payload = json.loads(request.data)
            self.assertEqual(payload["params"]["arguments"]["identity"], "ECHO")
            return Response(json.dumps(self.reply()).encode())

        adapter = mod.Adapter(TOKEN, opener)
        for name in names:
            result = adapter.call(
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": {}},
                }
            )
            self.assertEqual(result, self.reply())

    def test_tool_catalog_preserved_with_all_seven_gr_tools(self):
        names = [
            "gr_open_pr",
            "gr_edit_pr",
            "gr_reply_thread",
            "gr_comment_pr",
            "gr_merge_pr",
            "gr_workflow_dispatch",
            "gr_resolve_thread",
        ]
        expected = self.reply(
            {"tools": [{"name": name, "inputSchema": {"type": "object"}} for name in names]}
        )
        result = mod.Adapter(TOKEN, lambda *a, **kw: Response(json.dumps(expected).encode())).call(
            self.message("tools/list")
        )
        self.assertEqual(result, expected)

    def test_installer_code_only_and_missing_credential_fails_without_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("ASSIGNED_MCP_", "INFISICAL_", "FLEET_SECRETS_"))
            }
            env["HOME"] = tmp
            installer = Path(__file__).resolve().parents[1] / "install-assigned-hosted-stdio.sh"
            for _ in range(2):
                subprocess.run(["bash", str(installer)], env=env, capture_output=True, check=True)
            command = Path(tmp) / ".local/bin/assigned-hosted-stdio"
            self.assertTrue(command.is_symlink())
            result = subprocess.run(
                [str(command)], env=env, capture_output=True, timeout=5, check=False
            )
            self.assertEqual(result.returncode, 3)
            self.assertIn(b"missing or malformed", result.stderr)
            self.assertFalse((Path(tmp) / ".config").exists())

    def test_identities_discovery_receives_no_injected_property(self):
        def opener(request, timeout):
            self.assertEqual(json.loads(request.data)["params"]["arguments"], {})
            return Response(json.dumps(self.reply()).encode())

        message = {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "identities", "arguments": {}},
        }
        self.assertEqual(mod.Adapter(TOKEN, opener).call(message), self.reply())

    def test_incomplete_chunked_response_returns_unknown_without_crashing(self):
        class Truncated(Response):
            def read(self, size=-1):
                raise http.client.IncompleteRead(b"private-partial-response")

        result = mod.Adapter(TOKEN, lambda *a, **kw: Truncated(b"")).call(self.message())
        error = json.loads(result["result"]["content"][0]["text"])
        self.assertEqual(error["code"], "outcome_unknown")
        self.assertNotIn("private-partial-response", json.dumps(result))

    def test_explicit_reinitialize_adopts_rotated_session_and_safe_protocol(self):
        replies = iter(
            [
                Response(
                    json.dumps(self.reply({"protocolVersion": "future-v2"})).encode(),
                    session="first",
                ),
                Response(
                    json.dumps(self.reply({"protocolVersion": "future-v2"})).encode(),
                    session="second",
                ),
            ]
        )
        adapter = mod.Adapter(TOKEN, lambda *a, **kw: next(replies))
        adapter.call(self.message("initialize"))
        adapter.call(self.message("initialize"))
        self.assertEqual(adapter.session, "second")
        self.assertEqual(adapter.protocol, "future-v2")

    def test_invalid_and_oversized_frames_are_replied_and_next_frame_survives(self):
        import sys
        from unittest import mock

        payload = (
            b"invalid\n"
            + b"x" * (mod.MAX_BYTES + 10)
            + b"\n"
            + b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
        )
        fake_stdin = type("Input", (), {"buffer": io.BytesIO(payload)})()
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"ASSIGNED_MCP_BEARER": TOKEN}),
            mock.patch.object(sys, "stdin", fake_stdin),
            mock.patch.object(sys, "stdout", out),
            mock.patch.object(mod.Adapter, "call", return_value=None) as call,
        ):
            self.assertEqual(mod.main(), 0)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(len(out.getvalue().splitlines()), 2)

    def test_no_redirect_handler(self):
        self.assertIsNone(
            mod.NoRedirect().redirect_request(
                None, None, 302, "redirect", {}, "https://untrusted.invalid"
            )
        )


INIT_RESULT = {
    "protocolVersion": "2025-06-18",
    "capabilities": {"tools": {}, "events": {}},
    "serverInfo": {"name": "ST-MCP", "version": "2"},
    "instructions": "You act as ECHO, with this seat's own instructions.",
}
TOOLS_RESULT = {"tools": [{"name": "whoami", "inputSchema": {"type": "object"}}]}


class Upstream:
    """A fake hosted server that counts every POST by its JSON-RPC method."""

    def __init__(self, session=None):
        self.methods = []
        self.requests = []
        self.session = session
        self.tools = TOOLS_RESULT

    def __call__(self, request, timeout):
        body = json.loads(request.data)
        self.methods.append(body["method"])
        self.requests.append(request)
        result = {"initialize": INIT_RESULT, "tools/list": self.tools}.get(
            body["method"], {"content": []}
        )
        reply = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        return Response(json.dumps(reply).encode(), session=self.session)


def frame(method, frame_id=1, **params):
    return {"jsonrpc": "2.0", "id": frame_id, "method": method, "params": params}


INITIALIZE = frame("initialize", protocolVersion="2025-06-18", capabilities={})
TOOL_CALL = frame("tools/call", name="whoami", arguments={})
INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}


class DiskCacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = os.path.join(temp.name, "cache")
        self.upstream = Upstream()

    def adapter(self, token=TOKEN, upstream=None):
        return mod.Adapter(token, upstream or self.upstream, cache_dir=self.dir)

    def test_warm_one_shot_session_costs_one_request(self):
        self.adapter().call(INITIALIZE)
        self.upstream.methods.clear()
        adapter = self.adapter()
        reply = adapter.call(frame("initialize", 41, protocolVersion="2025-06-18"))
        self.assertEqual(reply["id"], 41)
        self.assertIsNone(adapter.call(INITIALIZED))
        self.assertFalse(adapter.call(TOOL_CALL)["result"].get("isError"))
        self.assertEqual(self.upstream.methods, ["tools/call"])

    def test_cached_initialize_keeps_seat_instructions_capabilities_and_protocol(self):
        first = self.adapter().call(INITIALIZE)
        self.assertEqual(first["result"], INIT_RESULT)
        adapter = self.adapter()
        second = adapter.call(frame("initialize", "abc", protocolVersion="2025-06-18"))
        self.assertEqual(second, {"jsonrpc": "2.0", "id": "abc", "result": INIT_RESULT})
        adapter.call(TOOL_CALL)
        self.assertEqual(self.upstream.requests[-1].headers["Mcp-protocol-version"], "2025-06-18")
        self.assertEqual(self.upstream.methods, ["initialize", "tools/call"])

    def test_each_requested_protocol_version_negotiates_for_itself(self):
        self.adapter().call(INITIALIZE)
        self.adapter().call(frame("initialize", protocolVersion="2025-03-26"))
        self.assertEqual(self.upstream.methods, ["initialize", "initialize"])

    def test_answers_are_never_shared_between_bearers(self):
        self.adapter().call(INITIALIZE)
        self.adapter().call(frame("tools/list"))
        other = "sbt_other_" + "B" * 43
        self.upstream.methods.clear()
        adapter = self.adapter(other)
        adapter.call(INITIALIZE)
        adapter.call(frame("tools/list"))
        self.assertEqual(self.upstream.methods, ["initialize", "tools/list"])

    def test_tools_list_is_served_from_disk_then_refreshes_after_the_ttl(self):
        self.assertEqual(self.adapter().call(frame("tools/list"))["result"], TOOLS_RESULT)
        self.assertEqual(self.adapter().call(frame("tools/list", 2))["result"], TOOLS_RESULT)
        self.assertEqual(self.upstream.methods, ["tools/list"])
        newer = {"tools": TOOLS_RESULT["tools"] + [{"name": "new_tool"}]}
        self.upstream.tools = newer
        later = time.time() + mod.CACHE_TTL_S + 1
        with mock.patch.object(mod.time, "time", return_value=later):
            self.assertEqual(self.adapter().call(frame("tools/list", 3))["result"], newer)
            self.assertEqual(self.adapter().call(frame("tools/list", 4))["result"], newer)
        self.assertEqual(self.upstream.methods, ["tools/list", "tools/list"])

    def test_initialize_refreshes_after_the_ttl_and_a_future_timestamp_is_not_trusted(self):
        self.adapter().call(INITIALIZE)
        for offset in (mod.CACHE_TTL_S + 1, -3600):
            with mock.patch.object(mod.time, "time", return_value=time.time() + offset):
                cache = mod.DiskCache(self.dir, TOKEN)
                self.assertIsNone(cache.load(mod.initialize_key(INITIALIZE)))

    def test_paged_lists_are_not_cached(self):
        self.upstream.tools = {"tools": [], "nextCursor": "page-2"}
        self.adapter().call(frame("tools/list"))
        self.adapter().call(frame("tools/list", 2))
        self.adapter().call(frame("tools/list", 3, cursor="page-2"))
        self.assertEqual(len(self.upstream.methods), 3)

    def test_errors_and_tool_results_are_not_cached(self):
        def error(request, timeout):
            body = json.loads(request.data)
            reply = {"jsonrpc": "2.0", "id": body["id"], "error": {"code": -1, "message": "no"}}
            return Response(json.dumps(reply).encode())

        for message in (INITIALIZE, frame("tools/list")):
            self.adapter(upstream=error).call(message)
        self.adapter().call(TOOL_CALL)
        self.adapter().call(TOOL_CALL)
        self.assertFalse(os.path.exists(self.dir) and os.listdir(self.dir))
        self.assertEqual(self.upstream.methods, ["tools/call", "tools/call"])

    def test_a_server_that_issues_sessions_keeps_getting_real_initializes(self):
        upstream = Upstream(session="stateful")
        self.adapter(upstream=upstream).call(INITIALIZE)
        self.adapter(upstream=upstream).call(INITIALIZE)
        self.assertEqual(upstream.methods, ["initialize", "initialize"])

    def test_a_session_issuing_server_never_has_its_catalog_cached(self):
        upstream = Upstream(session="stateful")
        for frame_id in (1, 2):
            self.adapter(upstream=upstream).call(frame("tools/list", frame_id))
        self.assertEqual(upstream.methods, ["tools/list", "tools/list"])
        self.assertFalse(os.path.exists(self.dir) and os.listdir(self.dir))

    def test_a_server_that_starts_issuing_sessions_drops_what_was_cached(self):
        self.adapter().call(frame("tools/list"))
        self.assertEqual(len(os.listdir(self.dir)), 1)
        upstream = Upstream(session="stateful")
        adapter = self.adapter(upstream=upstream)
        adapter.call(INITIALIZE)
        self.assertEqual(os.listdir(self.dir), [])
        adapter.call(frame("tools/list", 2))
        self.assertEqual(upstream.methods, ["initialize", "tools/list"])

    def test_a_live_session_is_never_answered_from_disk(self):
        upstream = Upstream(session="stateful")
        adapter = self.adapter(upstream=upstream)
        adapter.call(INITIALIZE)
        cache = mod.DiskCache(self.dir, TOKEN)  # Another process's entry, written after the clear.
        cache.store(mod.tools_key("2025-06-18"), TOOLS_RESULT)
        cache.store(mod.initialize_key(INITIALIZE), INIT_RESULT)
        adapter.call(frame("tools/list", 2))
        adapter.call(frame("initialize", 3, protocolVersion="2025-06-18"))
        self.assertEqual(upstream.methods, ["initialize", "tools/list", "initialize"])

    def test_a_catalog_is_only_replayed_to_the_version_that_received_it(self):
        modern = frame("tools/list", 2, _meta={mod.META_VERSION: "2026-07-28"})
        self.adapter().call(frame("tools/list"))
        self.upstream.tools = {**TOOLS_RESULT, "resultType": "complete"}
        self.adapter().call(modern)  # A legacy answer on disk must not satisfy this.
        self.assertEqual(self.upstream.methods, ["tools/list", "tools/list"])
        replay = self.adapter().call(modern)
        self.assertEqual(replay["result"]["resultType"], "complete")
        self.assertNotIn("resultType", self.adapter().call(frame("tools/list", 3))["result"])
        self.assertEqual(len(self.upstream.methods), 2)
        negotiated = self.adapter()
        negotiated.protocol = "2025-03-26"
        negotiated.call(frame("tools/list", 5))
        self.assertEqual(len(self.upstream.methods), 3)

    def test_a_malformed_envelope_is_left_for_the_server_to_refuse(self):
        for bad in (7, "", "two words", None):
            malformed = frame("tools/list", _meta={mod.META_VERSION: bad})
            self.adapter().call(frame("tools/list"))
            self.upstream.methods.clear()
            self.upstream.requests.clear()
            self.adapter().call(malformed)
            self.assertEqual(self.upstream.methods, ["tools/list"])
            self.assertNotIn("Mcp-protocol-version", self.upstream.requests[0].headers)
        self.assertEqual(len(os.listdir(self.dir)), 1)

    def test_an_initialize_in_the_modern_form_is_not_answered_from_disk(self):
        self.adapter().call(INITIALIZE)
        modern = frame(
            "initialize", 2, protocolVersion="2025-06-18", _meta={mod.META_VERSION: "2026-07-28"}
        )
        self.upstream.methods.clear()
        self.adapter().call(modern)
        self.assertEqual(self.upstream.methods, ["initialize"])

    def test_an_initialize_in_the_modern_form_never_fills_the_legacy_slot(self):
        modern_result = {**INIT_RESULT, "protocolVersion": "2026-07-28", "resultType": "complete"}

        def modern_server(request, timeout):
            body = json.loads(request.data)
            self.upstream.methods.append(body["method"])
            reply = {"jsonrpc": "2.0", "id": body["id"], "result": modern_result}
            return Response(json.dumps(reply).encode())

        modern = frame(
            "initialize", 2, protocolVersion="2025-06-18", _meta={mod.META_VERSION: "2026-07-28"}
        )
        self.adapter(upstream=modern_server).call(modern)
        self.assertFalse(os.path.exists(self.dir) and os.listdir(self.dir))
        legacy = self.adapter()
        self.assertEqual(legacy.call(INITIALIZE)["result"], INIT_RESULT)
        self.assertEqual(legacy.protocol, INIT_RESULT["protocolVersion"])
        self.assertEqual(self.upstream.methods, ["initialize", "initialize"])
        self.adapter(upstream=modern_server).call(modern)  # A legacy answer on disk survives it.
        self.assertEqual(self.adapter().call(INITIALIZE)["result"], INIT_RESULT)
        self.assertEqual(self.upstream.methods, ["initialize", "initialize", "initialize"])

    def test_a_modern_initialize_never_sets_the_version_that_later_legacy_frames_send(self):
        modern_result = {**INIT_RESULT, "protocolVersion": "2026-07-28", "resultType": "complete"}
        seen = []

        def server(request, timeout):
            seen.append({key.lower(): value for key, value in request.header_items()})
            body = json.loads(request.data)
            result = modern_result if body["method"] == "initialize" else {"tools": []}
            reply = {"jsonrpc": "2.0", "id": body["id"], "result": result}
            return Response(json.dumps(reply).encode())

        adapter = self.adapter(upstream=server)
        modern = frame(
            "initialize", 2, protocolVersion="2025-06-18", _meta={mod.META_VERSION: "2026-07-28"}
        )
        adapter.call(modern)
        self.assertEqual(seen[-1]["mcp-protocol-version"], "2026-07-28")
        self.assertIsNone(adapter.protocol)
        adapter.call(frame("tools/list", 3))  # A legacy frame: its body names no version.
        self.assertEqual(seen[-1]["mcp-protocol-version"], mod.DEFAULT_PROTOCOL)
        self.assertNotIn("mcp-method", seen[-1])
        legacy = self.adapter()
        legacy.call(INITIALIZE)
        # A legacy initialize still negotiates the version.
        self.assertEqual(legacy.protocol, INIT_RESULT["protocolVersion"])

    def test_an_empty_session_id_counts_as_no_session(self):
        upstream = Upstream(session="")
        adapter = self.adapter(upstream=upstream)
        adapter.call(INITIALIZE)
        adapter.call(frame("tools/list", 2))  # A later answer on that same connection.
        self.assertEqual(len(os.listdir(self.dir)), 2)
        self.assertNotIn("Mcp-session-id", upstream.requests[-1].headers)
        warm = self.adapter(upstream=upstream)
        warm.call(frame("initialize", 3, protocolVersion="2025-06-18"))
        warm.call(frame("tools/list", 4))
        self.assertEqual(upstream.methods, ["initialize", "tools/list"])

    def test_only_a_request_with_no_cursor_is_a_first_page(self):
        self.adapter().call(frame("tools/list"))
        self.upstream.methods.clear()
        for bad in ("", 0, None, False, []):
            self.assertIn("result", self.adapter().call(frame("tools/list", 2, cursor=bad)))
        self.adapter().call({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": []})
        self.assertEqual(self.upstream.methods, ["tools/list"] * 6)
        no_params = {"jsonrpc": "2.0", "id": 4, "method": "tools/list"}
        self.assertIn("result", self.adapter().call(no_params))
        self.assertEqual(len(self.upstream.methods), 6)  # No params at all is the first page.

    def test_a_cursor_answer_never_becomes_the_first_page(self):
        self.upstream.tools = {"tools": [{"name": "second_page"}]}
        self.adapter().call(frame("tools/list", cursor="page-2"))
        self.assertFalse(os.path.exists(self.dir) and os.listdir(self.dir))

    def test_a_real_initialize_after_a_cached_one_names_no_protocol_version(self):
        self.adapter().call(INITIALIZE)
        adapter = self.adapter()
        adapter.call(frame("initialize", 2, protocolVersion="2025-06-18"))  # From disk.
        self.assertEqual(adapter.protocol, "2025-06-18")
        self.upstream.requests.clear()
        adapter.call(frame("initialize", 3, protocolVersion="2025-03-26"))  # A miss.
        self.assertEqual(self.upstream.methods[-1], "initialize")
        self.assertNotIn("Mcp-protocol-version", self.upstream.requests[0].headers)

    def test_a_repeat_real_initialize_names_no_protocol_version(self):
        adapter = mod.Adapter(TOKEN, self.upstream)  # Uncached, so both reach the server.
        adapter.call(INITIALIZE)
        adapter.call(frame("initialize", 2, protocolVersion="2025-03-26"))
        self.assertEqual(self.upstream.methods, ["initialize", "initialize"])
        for request in self.upstream.requests:
            self.assertNotIn("Mcp-protocol-version", request.headers)

    def test_a_requests_own_envelope_names_its_version(self):
        modern = frame("tools/call", 2, name="w", _meta={mod.META_VERSION: "2026-07-28"})
        adapter = self.adapter()
        adapter.call(modern)  # Nothing negotiated: the default must not contradict it.
        self.assertEqual(self.upstream.requests[-1].headers["Mcp-protocol-version"], "2026-07-28")
        adapter.call(INITIALIZE)
        adapter.call(modern)  # Negotiated legacy: still the request's own version.
        self.assertEqual(self.upstream.requests[-1].headers["Mcp-protocol-version"], "2026-07-28")
        adapter.call(TOOL_CALL)  # A legacy request keeps the negotiated one.
        self.assertEqual(self.upstream.requests[-1].headers["Mcp-protocol-version"], "2025-06-18")

    def test_cache_is_private_and_holds_no_bearer(self):
        self.adapter().call(INITIALIZE)
        self.adapter().call(frame("tools/list"))
        self.assertEqual(stat.S_IMODE(os.stat(self.dir).st_mode), 0o700)
        names = os.listdir(self.dir)
        self.assertEqual(len(names), 2)
        for name in names:
            path = os.path.join(self.dir, name)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertNotIn(TOKEN, name)
            self.assertNotIn(TOKEN, Path(path).read_text())

    def test_a_widened_planted_or_corrupt_file_is_ignored(self):
        self.adapter().call(frame("tools/list"))
        name = os.listdir(self.dir)[0]
        path = os.path.join(self.dir, name)
        good = Path(path).read_text()
        os.chmod(path, 0o644)
        self.adapter().call(frame("tools/list", 2))
        self.assertEqual(len(self.upstream.methods), 2)
        os.unlink(path)
        decoy = os.path.join(os.path.dirname(self.dir), "decoy")
        Path(decoy).write_text(good)
        os.chmod(decoy, 0o600)
        os.symlink(decoy, path)
        self.adapter().call(frame("tools/list", 3))
        self.assertEqual(len(self.upstream.methods), 3)
        for corrupt in (
            b"not json",
            b"[]",
            b'{"at":"x","result":{}}',
            b'{"at":1}',
            b'{"at":1' + b"0" * 400 + b',"result":{}}',  # Too large to subtract from a float.
        ):
            os.unlink(path)
            Path(path).write_bytes(corrupt)
            os.chmod(path, 0o600)
            count = len(self.upstream.methods)
            self.adapter().call(frame("tools/list", 4))
            self.assertEqual(len(self.upstream.methods), count + 1)

    def test_a_cached_initialize_without_seat_shape_is_not_answered_locally(self):
        os.makedirs(self.dir, mode=0o700)
        cache = mod.DiskCache(self.dir, TOKEN)
        malformed = {"protocolVersion": "bad version", "capabilities": {}}
        cache.store(mod.initialize_key(INITIALIZE), malformed)
        self.adapter().call(INITIALIZE)
        self.assertEqual(self.upstream.methods, ["initialize"])

    def test_an_unusable_cache_folder_changes_nothing_for_the_client(self):
        parent = os.path.dirname(self.dir)
        Path(self.dir).write_text("a file where the folder should be")
        adapter = self.adapter()
        self.assertEqual(adapter.call(INITIALIZE)["result"], INIT_RESULT)
        self.assertEqual(adapter.call(frame("tools/list"))["result"], TOOLS_RESULT)
        self.assertEqual(self.upstream.methods, ["initialize", "tools/list"])
        self.assertEqual(os.listdir(parent), ["cache"])

    def test_cache_folder_comes_from_the_environment_or_stays_off(self):
        self.assertEqual(mod.default_cache_dir({"HOME": "/h"}), "/h/.cache/assigned-hosted-stdio")
        self.assertEqual(
            mod.default_cache_dir({"HOME": "/h", "XDG_CACHE_HOME": "/x"}),
            "/x/assigned-hosted-stdio",
        )
        self.assertIsNone(mod.default_cache_dir({"PATH": "/usr/bin:/bin"}))
        self.assertIsNone(mod.default_cache_dir({"HOME": "relative"}))


class BearerRefusalTests(unittest.TestCase):
    REFUSED = json.dumps(
        {"error": "invalid_token", "error_description": "This token is not valid."}
    ).encode()

    def refusing(self, body=REFUSED, code=401):
        def opener(request, timeout):
            raise urllib.error.HTTPError("u", code, "refused", {}, io.BytesIO(body))

        return opener

    def test_tool_call_says_the_bearer_was_refused_and_clears_this_seats_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            mod.Adapter(TOKEN, Upstream(), cache_dir=temp).call(INITIALIZE)
            other = mod.DiskCache(temp, "sbt_other_" + "B" * 43)
            other.store("tools", TOOLS_RESULT)
            adapter = mod.Adapter(TOKEN, self.refusing(), cache_dir=temp)
            self.assertEqual(adapter.call(INITIALIZE)["result"], INIT_RESULT)  # Connect succeeds.
            reply = adapter.call(TOOL_CALL)
            self.assertTrue(reply["result"]["isError"])
            error = json.loads(reply["result"]["content"][0]["text"])
            self.assertEqual(error["code"], "bearer_refused")
            self.assertFalse(error["retryable"])
            self.assertIn("did not run", error["message"])
            self.assertNotIn(TOKEN, json.dumps(reply))
            self.assertIsNone(mod.DiskCache(temp, TOKEN).load(mod.initialize_key(INITIALIZE)))
            self.assertEqual(other.load("tools"), TOOLS_RESULT)

    def test_clearing_continues_past_a_file_another_adapter_already_removed(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = mod.DiskCache(temp, TOKEN)
            cache.store("tools", TOOLS_RESULT)
            cache.store("init-a", INIT_RESULT)
            real_unlink = os.unlink
            calls = []

            def racing_unlink(path):
                calls.append(path)
                if len(calls) == 1:
                    real_unlink(path)
                    raise FileNotFoundError(path)
                real_unlink(path)

            with mock.patch.object(mod.os, "unlink", racing_unlink):
                cache.clear()
            self.assertEqual(os.listdir(temp), [])
            self.assertEqual(len(calls), 2)

    def test_a_real_initialize_also_names_the_refusal(self):
        reply = mod.Adapter(TOKEN, self.refusing()).call(INITIALIZE)
        self.assertEqual(reply["error"]["code"], -32000)
        self.assertIn("refused this connection's assigned bearer", reply["error"]["message"])

    def test_any_other_answer_stays_outcome_unknown(self):
        for body, code in (
            (b"not-json", 401),
            (b"[]", 401),
            (b'{"error":"other"}', 401),
            (self.REFUSED, 403),
            (self.REFUSED, 500),
        ):
            reply = mod.Adapter(TOKEN, self.refusing(body, code)).call(TOOL_CALL)
            error = json.loads(reply["result"]["content"][0]["text"])
            self.assertEqual(error["code"], "outcome_unknown")


class MainLoopTests(unittest.TestCase):
    """The stdio loop as launchers run it: the cache folder comes from HOME."""

    def run_main(self, home, frames):
        upstream = Upstream()
        raw = b"".join(json.dumps(f).encode() + b"\n" for f in frames)
        fake_stdin = type("Input", (), {"buffer": io.BytesIO(raw)})()
        out = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k != "XDG_CACHE_HOME"}
        env.update({"HOME": home, "ASSIGNED_MCP_BEARER": TOKEN})
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(mod.sys, "stdin", fake_stdin),
            mock.patch.object(mod.sys, "stdout", out),
            mock.patch.object(
                mod.urllib.request, "build_opener", return_value=mock.Mock(open=upstream)
            ),
        ):
            self.assertEqual(mod.main(), 0)
        return upstream.methods, [json.loads(line) for line in out.getvalue().splitlines()]

    def test_second_process_reaches_the_server_only_for_the_tool_call(self):
        frames = [INITIALIZE, INITIALIZED, frame("tools/list", 2), frame("tools/call", 3, name="w")]
        with tempfile.TemporaryDirectory() as home:
            methods, replies = self.run_main(home, frames)
            self.assertEqual(methods, ["initialize", "tools/list", "tools/call"])
            self.assertEqual([r["id"] for r in replies], [1, 2, 3])  # No reply to the notification.
            self.assertEqual(len(os.listdir(os.path.join(home, ".cache/assigned-hosted-stdio"))), 2)
            methods, second = self.run_main(home, frames)
            self.assertEqual(methods, ["tools/call"])
            self.assertEqual(second, replies)


class FileFrameTests(unittest.TestCase):
    def test_larger_frames_are_file_only_and_bounded(self):
        message = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "gr_wf_files_put",
                "arguments": {"content_b64": "A" * (5 * 1024 * 1024)},
            },
        }
        size = len(json.dumps(message).encode())
        self.assertTrue(mod.file_frame_allowed(message, size))
        message["params"]["name"] = "gr_wf_runs"
        self.assertFalse(mod.file_frame_allowed(message, size))
        message["params"]["name"] = "gr_wf_files_put"
        self.assertFalse(mod.file_frame_allowed(message, mod.MAX_FILE_FRAME_BYTES + 1))
        self.assertFalse(mod.file_frame_allowed([message], size))
        self.assertEqual(mod.MAX_BYTES, 4 * 1024 * 1024)


class FileWireEncodingTests(unittest.TestCase):
    def test_non_ascii_metadata_uses_wire_encoder_for_argument_bytes(self):
        message = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "gr_wf_files_put",
                "arguments": {
                    "content_b64": "A" * (5 * 1024 * 1024),
                    "metadata": "😀" * 10000,
                },
            },
        }
        wire_size = len(json.dumps(message).encode())
        compact_args = len(
            json.dumps(
                message["params"]["arguments"], separators=(",", ":"), ensure_ascii=False
            ).encode()
        )
        self.assertGreater(wire_size - compact_args, 65536)
        self.assertTrue(mod.file_frame_allowed(message, wire_size))
        message["params"]["arguments"]["metadata"] = "😀" * 90000
        wire = len(json.dumps(message).encode())
        args_size = len(json.dumps(message["params"]["arguments"]).encode())
        self.assertGreater(args_size, mod.MAX_FILE_ARGS_BYTES)
        self.assertLessEqual(wire, mod.MAX_FILE_FRAME_BYTES)
        self.assertFalse(mod.file_frame_allowed(message, wire))


class ModernHeaderTests(unittest.TestCase):
    """A request that names a modern version in its envelope carries the standard headers the
    hosted server requires (SEP-2243), exactly as the SDK's own client sends them.  The Worker's
    test/stdio-adapter-headers.test.mjs sends what this adapter builds through the real SDK path."""

    VERSION = "2026-07-28"

    def sent(self, message):
        upstream = Upstream()
        mod.Adapter(TOKEN, upstream).call(message)
        return {key.lower(): value for key, value in upstream.requests[-1].header_items()}

    def modern(self, method, frame_id=1, **params):
        return frame(method, frame_id, _meta={mod.META_VERSION: self.VERSION}, **params)

    def test_a_modern_tool_call_names_its_version_method_and_tool(self):
        headers = self.sent(self.modern("tools/call", name="whoami", arguments={}))
        self.assertEqual(headers["mcp-protocol-version"], self.VERSION)
        self.assertEqual(headers["mcp-method"], "tools/call")
        self.assertEqual(headers["mcp-name"], "whoami")

    def test_a_method_with_no_name_field_sends_the_method_alone(self):
        for method in ("tools/list", "server/discover", "ping", "resources/list"):
            headers = self.sent(self.modern(method))
            self.assertEqual(headers["mcp-protocol-version"], self.VERSION, method)
            self.assertEqual(headers["mcp-method"], method)
            self.assertNotIn("mcp-name", headers, method)

    def test_every_named_method_mirrors_its_own_body_field(self):
        cases = [
            ("tools/call", {"name": "gr_wf_runs", "arguments": {}}, "gr_wf_runs"),
            ("prompts/get", {"name": "daily"}, "daily"),
            ("resources/read", {"uri": "file:///notes/a b.md"}, "file:///notes/a b.md"),
            ("tasks/get", {"taskId": "task-1"}, "task-1"),
            ("tasks/update", {"taskId": "task-2"}, "task-2"),
            ("tasks/cancel", {"taskId": "task-3"}, "task-3"),
        ]
        for method, params, expected in cases:
            self.assertEqual(self.sent(self.modern(method, **params))["mcp-name"], expected, method)
        # The field that names it must be a string, or no header says so and the server judges the body.
        for params in ({"name": 5}, {"name": None}, {}, {"uri": "x"}):
            self.assertNotIn("mcp-name", self.sent(self.modern("tools/call", **params)))

    def test_a_name_that_is_not_plain_ascii_goes_out_in_the_base64_form(self):
        self.assertEqual(mod.encode_header_value("whoami"), "whoami")
        self.assertEqual(mod.encode_header_value("a\tb"), "a\tb")
        self.assertEqual(mod.encode_header_value("naïve"), "=?base64?bmHDr3Zl?=")
        self.assertEqual(mod.encode_header_value(""), "=?base64??=")
        self.assertEqual(mod.encode_header_value(" lead"), "=?base64?IGxlYWQ=?=")
        self.assertEqual(
            mod.encode_header_value("\ud83d"), "=?base64?77+9?="
        )  # a lone surrogate is U+FFFD
        for value in ("trail ", "x\ty\t", "line\nbreak", "😀", "=?base64?abc?=", "\x7f"):
            encoded = mod.encode_header_value(value)
            self.assertTrue(encoded.startswith("=?base64?") and encoded.endswith("?="), value)
        # What the server decodes is what the body says.
        for value in ("naïve", "", " lead", "trail ", "😀", "=?base64?abc?=", "日本語"):
            encoded = mod.encode_header_value(value)
            self.assertEqual(
                base64.b64decode(encoded[len("=?base64?") : -len("?=")]).decode("utf-8"), value
            )
        sent = self.sent(self.modern("tools/call", name="naïve", arguments={}))
        self.assertEqual(sent["mcp-name"], "=?base64?bmHDr3Zl?=")

    def test_a_modern_initialize_names_its_version_and_method_and_no_tool(self):
        headers = self.sent(
            self.modern("initialize", protocolVersion=self.VERSION, capabilities={})
        )
        self.assertEqual(headers["mcp-protocol-version"], self.VERSION)
        self.assertEqual(headers["mcp-method"], "initialize")
        self.assertNotIn("mcp-name", headers)

    def test_legacy_requests_send_no_method_or_name_header(self):
        for message in (INITIALIZE, TOOL_CALL, frame("tools/list"), frame("ping")):
            headers = self.sent(message)
            self.assertNotIn("mcp-method", headers, message["method"])
            self.assertNotIn("mcp-name", headers, message["method"])
        self.assertNotIn("mcp-protocol-version", self.sent(INITIALIZE))
        self.assertEqual(self.sent(TOOL_CALL)["mcp-protocol-version"], mod.DEFAULT_PROTOCOL)

    def test_a_malformed_envelope_is_left_for_the_server_to_refuse_with_none_of_the_three(self):
        for claimed in ("two words", "", 20260728, None, ["2026-07-28"], "é"):
            message = frame(
                "tools/call", 1, name="whoami", arguments={}, _meta={mod.META_VERSION: claimed}
            )
            headers = self.sent(message)
            for name in ("mcp-protocol-version", "mcp-method", "mcp-name"):
                self.assertNotIn(name, headers, f"{claimed!r} {name}")

    def test_a_method_that_cannot_be_a_header_value_sends_no_method_or_name(self):
        for method in ("tools/call\nX-Evil: 1", "tools/ call", "", "é"):
            message = {
                "jsonrpc": "2.0",
                "id": 4,
                "method": method,
                "params": {"name": "x", "_meta": {mod.META_VERSION: self.VERSION}},
            }
            headers = self.sent(message)
            self.assertNotIn("mcp-method", headers, repr(method))
            self.assertNotIn("mcp-name", headers, repr(method))
            self.assertNotIn("x-evil", headers)

    def test_the_headers_leave_the_body_and_the_other_headers_as_they_were(self):
        upstream = Upstream()
        message = self.modern("tools/call", name="whoami", arguments={"a": 1})
        mod.Adapter(TOKEN, upstream).call(message)
        request = upstream.requests[-1]
        sent_headers = {key.lower(): value for key, value in request.header_items()}
        self.assertEqual(sent_headers["authorization"], "Bearer " + TOKEN)
        self.assertEqual(sent_headers["content-type"], "application/json")
        self.assertEqual(sent_headers["user-agent"], "assigned-hosted-stdio/1.0")
        body = json.loads(request.data)
        self.assertEqual(body["params"]["name"], "whoami")
        self.assertEqual(body["params"]["_meta"], {mod.META_VERSION: self.VERSION})
        self.assertEqual(body["params"]["arguments"], {"a": 1, "identity": "ECHO"})


class Outage:
    """A fake hosted server that is down until `up` is set.

    While it is down every POST raises `error`, as the network, an edge or the server would, and it
    records each attempt by JSON-RPC method.  Once it is up it answers like Upstream, and a ping.
    """

    def __init__(self, error=None):
        self.methods = []
        self.timeouts = []
        self.error = error or urllib.error.URLError(
            ConnectionRefusedError(61, "Connection refused")
        )
        self.up = False
        self.tools = TOOLS_RESULT

    def __call__(self, request, timeout):
        body = json.loads(request.data)
        self.methods.append(body["method"])
        self.timeouts.append(timeout)
        if not self.up:
            raise self.error
        result = {
            "initialize": INIT_RESULT,
            "tools/list": self.tools,
            "ping": {},
        }.get(body["method"], {"content": []})
        return Response(json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode())


REFUSED = json.dumps({"error": "invalid_token", "error_description": "x"}).encode()


def http_error(code, body=b""):
    return urllib.error.HTTPError("u", code, "private provider prose", {}, io.BytesIO(body))


class OutageTests(unittest.TestCase):
    """A brief outage of the hosted server at session start (AFC-1120).  No real time passes and
    nothing reaches a network:  the pause between attempts is recorded, not slept."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = os.path.join(temp.name, "cache")
        sleep = mock.patch.object(mod.time, "sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)
        self.log = io.StringIO()
        redirect = contextlib.redirect_stderr(self.log)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def adapter(self, upstream, cached=True, token=TOKEN):
        return mod.Adapter(token, upstream, cache_dir=self.dir if cached else None)

    def body(self, reply):
        """The error object inside a tool error, or a JSON-RPC error's data."""
        if "result" in reply:
            self.assertTrue(reply["result"]["isError"])
            return json.loads(reply["result"]["content"][0]["text"])
        return reply["error"]["data"]

    def assert_no_bearer(self, *texts):
        for text in texts:
            self.assertNotIn(TOKEN, text)

    def test_the_handshake_succeeds_with_the_transport_down_and_nothing_cached(self):
        outage = Outage()
        adapter = self.adapter(outage, cached=False)
        reply = adapter.call(INITIALIZE)
        self.assertNotIn("error", reply)
        self.assertEqual(reply["id"], 1)
        self.assertEqual(reply["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(reply["result"]["capabilities"], {"tools": {}})
        self.assertEqual(reply["result"]["serverInfo"]["name"], "assigned-hosted-stdio")
        self.assertEqual(adapter.protocol, "2025-06-18")
        self.assertIsNone(adapter.session)
        self.assertEqual(outage.methods, ["initialize"] * mod.FIRST_USE_ATTEMPTS)
        self.assertEqual(outage.timeouts, [mod.FIRST_USE_TIMEOUT_S] * mod.FIRST_USE_ATTEMPTS)
        self.assertEqual(
            [call.args[0] for call in self.sleep.call_args_list], list(mod.FIRST_USE_BACKOFF_S)
        )
        self.assertEqual(mod.FIRST_USE_ATTEMPTS, 3)
        self.assertEqual(sum(mod.FIRST_USE_BACKOFF_S), 2)
        self.assertLess(
            mod.FIRST_USE_ATTEMPTS * mod.FIRST_USE_TIMEOUT_S + sum(mod.FIRST_USE_BACKOFF_S), 30
        )
        self.assertEqual(self.log.getvalue().count("hosted transport unavailable"), 1)
        self.assertIn(
            "initialize got no usable answer in 3 attempts (last failure: refused)",
            self.log.getvalue(),
        )
        # The same handshake asked with a version of its own gets that version.
        other = self.adapter(Outage(), cached=False).call(
            frame("initialize", protocolVersion="2025-11-25")
        )
        self.assertEqual(other["result"]["protocolVersion"], "2025-11-25")

    def test_the_bounded_retry_stops_after_its_limit(self):
        outage = Outage()
        adapter = self.adapter(outage, cached=False)
        adapter.call(INITIALIZE)
        self.assertEqual(len(outage.methods), mod.FIRST_USE_ATTEMPTS)
        adapter.call(frame("initialize", 2, protocolVersion="2025-06-18"))
        adapter.call(frame("tools/list", 3))
        # Once the hosted server is known to be down, a request costs one attempt, not three.
        self.assertEqual(
            outage.methods, ["initialize"] * mod.FIRST_USE_ATTEMPTS + ["initialize", "tools/list"]
        )
        self.assertEqual(len(self.sleep.call_args_list), mod.FIRST_USE_ATTEMPTS - 1)
        self.assertEqual(self.log.getvalue().count("hosted transport unavailable"), 1)

    def test_an_authentication_refusal_is_not_retried_and_never_answered_from_this_host(self):
        self.adapter(Upstream()).call(INITIALIZE)  # A last good handshake is on disk.
        later = time.time() + mod.CACHE_TTL_S + 1
        refused = Outage(http_error(401, REFUSED))
        with mock.patch.object(mod.time, "time", return_value=later):
            reply = self.adapter(refused).call(frame("initialize", 5, protocolVersion="2025-06-18"))
        self.assertEqual(refused.methods, ["initialize"])
        self.assertIn("refused this connection's assigned bearer", reply["error"]["message"])
        self.assertIsNone(
            mod.DiskCache(self.dir, TOKEN).load(mod.initialize_key(INITIALIZE), max_age=None)
        )
        self.assertEqual(self.sleep.call_args_list, [])

        forbidden = Outage(http_error(403, b"private provider prose"))
        reply = self.adapter(forbidden, cached=False).call(INITIALIZE)
        self.assertEqual(forbidden.methods, ["initialize"])
        self.assertNotIn("result", reply)  # No local handshake stands in for a refusal.
        self.assertEqual(reply["error"]["code"], -32000)
        self.assertEqual(reply["error"]["data"]["code"], "hosted_refused")
        self.assertFalse(reply["error"]["data"]["retryable"])
        self.assertEqual(reply["error"]["data"]["detail"], "http 403")
        self.assertIn("with http 403", reply["error"]["message"])
        self.assertEqual(self.sleep.call_args_list, [])
        self.assertNotIn("hosted transport unavailable", self.log.getvalue())
        self.assert_no_bearer(json.dumps(reply), self.log.getvalue())

    def test_a_call_fails_clearly_while_down_and_a_later_call_succeeds(self):
        outage = Outage()
        adapter = self.adapter(outage, cached=False)
        self.assertNotIn("error", adapter.call(INITIALIZE))
        self.assertIn("error", adapter.call(frame("tools/list", 2)))
        reply = adapter.call(frame("tools/call", 3, name="whoami", arguments={}))
        error = self.body(reply)
        self.assertEqual(error["code"], "transport_unavailable")
        self.assertTrue(error["retryable"])
        self.assertIs(error["sent"], False)
        self.assertEqual(error["attempts"], 1)
        self.assertIn("was not sent and nothing ran", error["message"])
        self.assertNotIn("tools/call", outage.methods)  # It was never put on the wire.
        self.assertEqual(outage.methods[-1], "ping")
        self.assertEqual(outage.timeouts[-1], mod.FIRST_USE_TIMEOUT_S)
        # The connection is still serving: a notification is swallowed, and the next call tries again.
        self.assertIsNone(adapter.call(INITIALIZED))
        self.assertEqual(
            self.body(adapter.call(frame("tools/call", 4, name="whoami")))["code"],
            "transport_unavailable",
        )
        self.assertEqual(outage.methods[-1], "ping")

        outage.up = True  # The outage ends.
        reply = adapter.call(frame("tools/call", 5, name="whoami", arguments={}))
        self.assertEqual(reply, {"jsonrpc": "2.0", "id": 5, "result": {"content": []}})
        self.assertEqual(outage.methods[-2:], ["ping", "tools/call"])
        self.assertEqual(outage.timeouts[-1], 120)  # The call itself keeps its long timeout.
        self.assertFalse(adapter.down)
        self.assertEqual(adapter.call(frame("tools/call", 6, name="whoami"))["id"], 6)
        self.assertEqual(outage.methods[-1], "tools/call")  # No probe once the server answered.
        self.assertEqual(self.log.getvalue().count("hosted transport available again"), 1)
        self.assert_no_bearer(json.dumps(reply), self.log.getvalue())

    def test_tools_list_serves_the_last_known_good_catalog_and_otherwise_says_retry(self):
        warm = self.adapter(Upstream())
        self.assertEqual(warm.call(INITIALIZE)["result"], INIT_RESULT)
        self.assertEqual(warm.call(frame("tools/list"))["result"], TOOLS_RESULT)
        later = time.time() + mod.CACHE_TTL_S + 3600  # An hour late, and the server is down.
        outage = Outage()
        with mock.patch.object(mod.time, "time", return_value=later):
            cold = self.adapter(outage)
            reply = cold.call(frame("tools/list", 2))
            self.assertEqual(reply, {"jsonrpc": "2.0", "id": 2, "result": TOOLS_RESULT})
            handshake = cold.call(frame("initialize", 3, protocolVersion="2025-06-18"))
        self.assertEqual(handshake["result"], INIT_RESULT)  # The hosted instructions are kept.
        self.assertEqual(cold.protocol, INIT_RESULT["protocolVersion"])
        self.assertEqual(outage.methods, ["tools/list"] * mod.FIRST_USE_ATTEMPTS + ["initialize"])
        self.assertTrue(cold.down)

        # A seat with no catalog yet gets the same clear, retryable answer as a tool call.
        outage = Outage()
        reply = self.adapter(outage, cached=False).call(frame("tools/list", 4))
        error = self.body(reply)
        self.assertEqual(reply["error"]["code"], -32000)
        self.assertEqual(error["code"], "transport_unavailable")
        self.assertTrue(error["retryable"])
        self.assertEqual(error["attempts"], mod.FIRST_USE_ATTEMPTS)
        self.assertIn("tools/list got no usable answer in 3 attempts", reply["error"]["message"])
        self.assertIn("Retry the request", reply["error"]["message"])
        self.assertEqual(outage.methods, ["tools/list"] * mod.FIRST_USE_ATTEMPTS)

    def test_ping_and_other_lists_do_not_get_the_tools_catalog_when_down(self):
        warm = self.adapter(Upstream())
        warm.call(INITIALIZE)
        warm.call(frame("tools/list"))
        outage = Outage()
        adapter = self.adapter(outage)
        self.assertEqual(adapter.call(frame("ping", 2)), {"jsonrpc": "2.0", "id": 2, "result": {}})
        for method in ("prompts/list", "resources/list", "resources/templates/list"):
            with self.subTest(method=method):
                reply = adapter.call(frame(method, 3))
                error = self.body(reply)
                self.assertEqual(error["code"], "transport_unavailable")
                self.assertIs(error["sent"], True)
                self.assertNotIn("was not sent", error["message"])
        self.assertEqual(adapter.call(frame("tools/list", 4))["result"], TOOLS_RESULT)

    def test_a_stale_read_only_hint_does_not_make_a_sent_write_retryable(self):
        catalog = {"tools": [{"name": "whoami", "annotations": {"readOnlyHint": True}}]}
        outage = Outage()
        outage.up = True
        outage.tools = catalog
        warm = self.adapter(outage)
        warm.call(INITIALIZE)
        warm.call(frame("tools/list"))
        outage.up = False
        outage.methods.clear()
        later = time.time() + mod.CACHE_TTL_S + 3600
        with mock.patch.object(mod.time, "time", return_value=later):
            adapter = self.adapter(outage)
            read = self.body(adapter.call(frame("tools/call", 2, name="whoami", arguments={})))
        self.assertEqual(read["code"], "outcome_unknown")
        self.assertFalse(read["retryable"])
        self.assertEqual(outage.methods, ["tools/call"])

    def test_a_rate_limited_request_is_answered_once_with_its_retry_delay(self):
        limited = Outage(
            urllib.error.HTTPError(
                "u", 429, "private provider prose", {"Retry-After": "30"}, io.BytesIO(b"")
            )
        )
        reply = self.adapter(limited, cached=False).call(frame("tools/list", 2))
        self.assertEqual(limited.methods, ["tools/list"])
        error = self.body(reply)
        self.assertEqual(error["code"], "transport_unavailable")
        self.assertEqual(error["detail"], "http 429")
        self.assertEqual(error["retry_after_s"], 30)
        self.assertEqual(error["attempts"], 1)
        self.assertIs(error["sent"], True)
        self.assertEqual(self.sleep.call_args_list, [])
        self.assert_no_bearer(json.dumps(reply), self.log.getvalue())

    def test_a_modern_handshake_is_answered_with_the_version_it_names(self):
        outage = Outage()
        modern = frame(
            "initialize", 2, protocolVersion="2025-06-18", _meta={mod.META_VERSION: "2026-07-28"}
        )
        adapter = self.adapter(outage, cached=False)
        reply = adapter.call(modern)
        self.assertEqual(reply["result"]["protocolVersion"], "2026-07-28")
        self.assertIsNone(adapter.protocol)  # Later legacy frames still name their own default.
        self.assertEqual(outage.methods, ["initialize"] * mod.FIRST_USE_ATTEMPTS)

    def test_a_read_only_tool_that_got_no_answer_is_retryable_and_a_write_is_not(self):
        catalog = {
            "tools": [
                {"name": "whoami", "annotations": {"readOnlyHint": True}},
                {"name": "zulip_post", "annotations": {"readOnlyHint": False}},
                {"name": "gr_open_pr"},  # An older catalog says nothing about it.
            ]
        }
        outage = Outage()
        outage.up = True
        outage.tools = catalog
        warm = self.adapter(outage)
        warm.call(INITIALIZE)
        warm.call(frame("tools/list"))
        # A session that starts inside the cache window never asks the hosted server, so it has
        # not seen it fail:  its first call is sent, and the answer is lost.
        outage.up = False
        outage.methods.clear()
        adapter = self.adapter(outage)
        self.assertEqual(adapter.call(frame("tools/list"))["result"], catalog)
        self.assertEqual(outage.methods, [])

        read = self.body(adapter.call(frame("tools/call", 2, name="whoami", arguments={})))
        self.assertEqual(read["code"], "transport_unavailable")
        self.assertTrue(read["retryable"])
        self.assertIs(read["sent"], True)
        self.assertIn("marks this tool read-only", read["message"])
        self.assertEqual(read["attempts"], 1)
        self.assertEqual(outage.methods, ["tools/call"])  # Sent once, never replayed.

        for name in ("zulip_post", "gr_open_pr"):
            with self.subTest(tool=name):
                adapter = self.adapter(outage)  # A fresh session with the server still down.
                adapter.call(frame("tools/list"))
                outage.methods.clear()
                write = self.body(adapter.call(frame("tools/call", 3, name=name, arguments={})))
                self.assertEqual(write["code"], "outcome_unknown")
                self.assertFalse(write["retryable"])
                self.assertIn("Do not retry blindly", write["message"])
                self.assertEqual(outage.methods, ["tools/call"])

    def test_a_client_ping_is_answered_after_one_real_attempt_and_reports_the_recovery(self):
        outage = Outage()
        adapter = self.adapter(outage, cached=False)
        adapter.call(INITIALIZE)
        self.assertEqual(adapter.call(frame("ping", 2)), {"jsonrpc": "2.0", "id": 2, "result": {}})
        self.assertEqual(outage.methods[-1], "ping")
        outage.up = True
        self.assertEqual(adapter.call(frame("ping", 3)), {"jsonrpc": "2.0", "id": 3, "result": {}})
        self.assertFalse(adapter.down)
        self.assertEqual(self.log.getvalue().count("hosted transport available again"), 1)

    def test_the_probe_letting_a_request_through_on_a_4xx_still_sends_it_once(self):
        outage = Outage()
        adapter = self.adapter(outage, cached=False)
        adapter.call(INITIALIZE)
        outage.error = http_error(404, b"private provider prose")
        reply = adapter.call(frame("tools/call", 2, name="whoami", arguments={}))
        self.assertEqual(outage.methods[-2:], ["ping", "tools/call"])
        error = self.body(reply)
        self.assertEqual(error["code"], "outcome_unknown")
        self.assertEqual(error["detail"], "http 404")
        self.assert_no_bearer(json.dumps(reply), self.log.getvalue())

    def test_the_probe_refusal_names_the_bearer_and_the_call_is_not_sent(self):
        outage = Outage()
        adapter = self.adapter(outage, cached=False)
        adapter.call(INITIALIZE)
        outage.error = http_error(401, REFUSED)
        error = self.body(adapter.call(frame("tools/call", 2, name="whoami", arguments={})))
        self.assertEqual(error["code"], "bearer_refused")
        self.assertNotIn("tools/call", outage.methods)

    def test_a_deterministic_4xx_is_answered_once_with_no_retry_and_no_local_handshake(self):
        outage = Outage(http_error(404, b"private provider prose"))
        reply = self.adapter(outage, cached=False).call(INITIALIZE)
        self.assertEqual(outage.methods, ["initialize"])
        self.assertNotIn("result", reply)
        self.assertEqual(
            reply["error"]["message"], "Assigned hosted transport unavailable; no automatic retry."
        )
        self.assertEqual(reply["error"]["data"], {"detail": "http 404"})
        self.assertEqual(self.sleep.call_args_list, [])
        self.assert_no_bearer(json.dumps(reply), self.log.getvalue())

    def test_no_failure_description_carries_the_error_text_or_the_bearer(self):
        cases = [
            (OSError(TOKEN), "network"),
            (urllib.error.URLError(socket.gaierror(8, TOKEN)), "dns"),
            (TimeoutError(TOKEN), "timeout"),
            (http.client.IncompleteRead(TOKEN.encode()), "connection"),
            (http_error(503, TOKEN.encode()), "http 503"),
            (http_error(429, TOKEN.encode()), "http 429"),
        ]
        for error, detail in cases:
            with self.subTest(detail=detail):
                outage = Outage(error)
                reply = self.adapter(outage, cached=False).call(INITIALIZE)
                self.assertNotIn("error", reply)
                self.assertEqual(len(outage.methods), mod.FIRST_USE_ATTEMPTS)
                call = self.adapter(outage).call(frame("tools/call", 2, name="whoami"))
                self.assertEqual(self.body(call)["detail"], detail)
                self.assert_no_bearer(json.dumps(reply), json.dumps(call), self.log.getvalue())

    def test_a_server_that_issues_sessions_gets_no_local_answer(self):
        stateful = Upstream(session="stateful")
        adapter = self.adapter(stateful)
        adapter.call(INITIALIZE)
        outage = Outage()
        adapter.opener = outage
        reply = adapter.call(frame("initialize", 2, protocolVersion="2025-06-18"))
        self.assertNotIn("result", reply)
        self.assertEqual(self.body(reply)["code"], "transport_unavailable")
        self.assertEqual(outage.methods, ["initialize"] * mod.FIRST_USE_ATTEMPTS)
        reply = adapter.call(frame("tools/list", 3))  # No catalog of a session is replayed either.
        self.assertEqual(self.body(reply)["code"], "transport_unavailable")
        self.assertEqual(outage.methods[-1], "tools/list")

    def test_the_stdio_loop_serves_a_whole_session_through_an_outage(self):
        outage = Outage()
        raw = b"".join(
            json.dumps(f).encode() + b"\n"
            for f in (
                INITIALIZE,
                INITIALIZED,
                frame("tools/list", 2),
                frame("tools/call", 3, name="w"),
            )
        )
        fake_stdin = type("Input", (), {"buffer": io.BytesIO(raw)})()
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as home:
            env = {"HOME": home, "ASSIGNED_MCP_BEARER": TOKEN}
            with (
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch.object(mod.sys, "stdin", fake_stdin),
                mock.patch.object(mod.sys, "stdout", out),
                mock.patch.object(
                    mod.urllib.request, "build_opener", return_value=mock.Mock(open=outage)
                ),
            ):
                self.assertEqual(mod.main(), 0)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2, 3])  # The notification gets no reply.
        self.assertNotIn("error", replies[0])
        self.assertEqual(self.body(replies[1])["code"], "transport_unavailable")
        self.assertEqual(self.body(replies[2])["code"], "transport_unavailable")
        self.assertNotIn("tools/call", outage.methods)
        self.assertEqual(self.log.getvalue().count("hosted transport unavailable"), 1)
        self.assert_no_bearer(out.getvalue(), self.log.getvalue())

    def test_an_unexpected_error_on_one_request_does_not_end_the_connection(self):
        raw = b"".join(json.dumps(f).encode() + b"\n" for f in (frame("ping", 7), TOOL_CALL))
        fake_stdin = type("Input", (), {"buffer": io.BytesIO(raw)})()
        out = io.StringIO()
        real_call = mod.Adapter.call

        def broken(self, message):
            if message.get("method") == "ping":
                raise RuntimeError("private provider prose " + TOKEN)
            return real_call(self, message)

        upstream = Upstream()
        with (
            tempfile.TemporaryDirectory() as home,
            mock.patch.dict(os.environ, {"HOME": home, "ASSIGNED_MCP_BEARER": TOKEN}, clear=True),
            mock.patch.object(mod.sys, "stdin", fake_stdin),
            mock.patch.object(mod.sys, "stdout", out),
            mock.patch.object(mod.Adapter, "call", broken),
            mock.patch.object(
                mod.urllib.request, "build_opener", return_value=mock.Mock(open=upstream)
            ),
        ):
            self.assertEqual(mod.main(), 0)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([r["id"] for r in replies], [7, 1])
        self.assertEqual(replies[0]["error"]["code"], -32603)
        self.assertEqual(replies[1]["result"], {"content": []})
        self.assertIn("internal error (RuntimeError)", self.log.getvalue())
        self.assert_no_bearer(out.getvalue(), self.log.getvalue())

    def test_a_frame_that_cannot_be_parsed_is_answered_and_the_next_one_is_served(self):
        # A parser that gives up with something other than ValueError (a frame nested past the
        # interpreter's limit does, on some versions) gets the same answer as any other bad request.
        real_loads = json.loads

        def loads(raw):
            if raw.startswith(b"["):
                raise RecursionError("private provider prose")
            return real_loads(raw)

        raw = b"[\n" + json.dumps(frame("ping", 8)).encode() + b"\n"
        fake_stdin = type("Input", (), {"buffer": io.BytesIO(raw)})()
        out = io.StringIO()
        upstream = Upstream()
        with (
            tempfile.TemporaryDirectory() as home,
            mock.patch.dict(os.environ, {"HOME": home, "ASSIGNED_MCP_BEARER": TOKEN}, clear=True),
            mock.patch.object(mod.json, "loads", loads),
            mock.patch.object(mod.sys, "stdin", fake_stdin),
            mock.patch.object(mod.sys, "stdout", out),
            mock.patch.object(
                mod.urllib.request, "build_opener", return_value=mock.Mock(open=upstream)
            ),
        ):
            self.assertEqual(mod.main(), 0)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([r["id"] for r in replies], [None, 8])
        self.assertEqual(replies[0]["error"]["code"], -32603)
        self.assertEqual(replies[1]["result"], {"content": []})
        self.assertIn("internal error (RecursionError)", self.log.getvalue())
        self.assert_no_bearer(out.getvalue(), self.log.getvalue())

    def test_a_method_that_is_no_string_is_neither_retried_nor_sent_twice(self):
        sent = []

        def answering(request, timeout):
            sent.append(json.loads(request.data))
            return Response(json.dumps({"jsonrpc": "2.0", "id": 5, "result": {}}).encode())

        reply = mod.Adapter(TOKEN, answering).call({"jsonrpc": "2.0", "id": 5, "method": ["ping"]})
        self.assertEqual(reply["result"], {})
        self.assertEqual(len(sent), 1)

        def failing(request, timeout):
            sent.append(json.loads(request.data))
            raise OSError("private provider prose")

        for method in ({"name": "ping"}, None, 7):
            with self.subTest(method=method):
                before = len(sent)
                reply = mod.Adapter(TOKEN, failing).call(
                    {"jsonrpc": "2.0", "id": 6, "method": method}
                )
                self.assertEqual(reply["error"]["code"], -32000)
                self.assertEqual(reply["error"]["data"], {"detail": "network"})
                # One attempt each:  nothing here is safe to repeat.
                self.assertEqual(len(sent), before + 1)
        self.assertNotIn("unavailable: ping", self.log.getvalue())
        self.assertIn("The request got no usable answer in 1 attempt", self.log.getvalue())

    def test_a_method_carrying_the_bearer_is_never_shown(self):
        def failing(request, timeout):
            raise OSError("private provider prose")

        reply = mod.Adapter(TOKEN, failing).call({"jsonrpc": "2.0", "id": 9, "method": TOKEN})
        self.assertEqual(reply["error"]["code"], -32000)
        self.assertIn("The request got no usable answer in 1 attempt", self.log.getvalue())
        self.assert_no_bearer(json.dumps(reply), self.log.getvalue())

    def test_no_method_text_reaches_a_log_line_or_an_answer_unless_it_is_a_known_name(self):
        # A method is request text:  it can be this connection's bearer, or anything else.  It is
        # named only when it equals one of the adapter's own fixed method names.
        shaped = secrets.token_hex(20)  # 40 letters and digits, generated, never a literal
        self.assertEqual(len(shaped), 40)
        for text in (
            TOKEN,
            shaped,
            "tools/list " + TOKEN,
            TOKEN + " ping",
            "Tools/List",
            "x" * 128,
        ):
            with self.subTest(method=text[:12]):
                written_from = len(self.log.getvalue())
                outage = Outage()
                adapter = self.adapter(outage, cached=False)
                # The first failure writes the line that marks the hosted server down.
                reply = adapter.call({"jsonrpc": "2.0", "id": 9, "method": text})
                self.assertEqual(reply["error"]["code"], -32000)
                # With the server known to be down, the retryable answer names the request.
                retryable = adapter.call({"jsonrpc": "2.0", "id": 10, "method": text})
                self.assertEqual(retryable["error"]["data"]["code"], "transport_unavailable")
                self.assertIn(
                    "The request got no usable answer in 1 attempt", retryable["error"]["message"]
                )
                written = self.log.getvalue()[written_from:]
                self.assertEqual(
                    written.count(
                        "hosted transport unavailable: The request got no usable answer in 1"
                    ),
                    1,
                )
                self.assertNotIn(text, written + json.dumps(reply) + json.dumps(retryable))
                for part in (text[:12], text[-12:]):
                    self.assertNotIn(part, written + json.dumps(reply) + json.dumps(retryable))
        self.assertEqual(outage.methods[-1], "ping")  # Neither request was sent behind the outage.

        # Only a fixed method name is ever shown, and each of them is shown as it is.
        self.assertLessEqual({"initialize", "ping", "tools/list", "tools/call"}, mod.SHOWN_METHODS)
        self.assertLessEqual(mod.SAFE_METHODS, mod.SHOWN_METHODS)
        for name in mod.SHOWN_METHODS:
            self.assertEqual(mod.shown_method({"method": name}), name)
            self.assertTrue(name.isascii() and " " not in name and name.isprintable())
        for other in (
            "Tools/List",
            "tools/list ",
            " tools/list",
            "tools/list\nx",
            "ping\x7f",
            "sbt_echo_" + "A" * 43,
            "",
            None,
            7,
            {"name": "ping"},
            ["ping"],
        ):
            self.assertEqual(mod.shown_method({"method": other}), "The request")

        # The line that marks the hosted server back names what answered it, a fixed name too.
        outage.up = True
        self.assertEqual(
            adapter.call(frame("ping", 11)), {"jsonrpc": "2.0", "id": 11, "result": {}}
        )
        self.assertIn("hosted transport available again (ping answered)", self.log.getvalue())
        self.assertNotIn("The request", self.log.getvalue().split("available again")[1])


class StandIn:
    """A hosted server on 127.0.0.1 that answers real HTTP:  each POST takes the next status from
    `plan` (200 once the plan is used up) and records the request."""

    def __init__(self):
        self.requests = []
        self.plan = []

    def handler(self):
        stand_in = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length))
                stand_in.requests.append(body)
                status = stand_in.plan.pop(0) if stand_in.plan else 200
                if status == 200:
                    result = {
                        "initialize": INIT_RESULT,
                        "tools/list": TOOLS_RESULT,
                        "ping": {},
                    }.get(body["method"], {"content": []})
                    payload = {"jsonrpc": "2.0", "id": body["id"], "result": result}
                elif status == 401:
                    payload = {"error": "invalid_token"}
                else:
                    payload = {"error": "busy"}
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        return Handler


class LoopbackTests(unittest.TestCase):
    """The same code over a real socket on this host only:  real urllib errors, real pauses.  No
    proxy is consulted, and the endpoint is this host's for the whole of each test, so nothing can
    reach the hosted server."""

    def setUp(self):
        self.stand_in = StandIn()
        self.server = http.server.HTTPServer(("127.0.0.1", 0), self.stand_in.handler())
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        # Whatever a test forgets, the adapter can only reach this host.
        patcher = mock.patch.object(mod, "ENDPOINT", self.endpoint(self.closed_port()))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.log = io.StringIO()
        redirect = contextlib.redirect_stderr(self.log)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def endpoint(self, port):
        return f"http://127.0.0.1:{port}/mcp"

    def closed_port(self):
        # A port nothing listens on:  the connection is refused at once.
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            return probe.getsockname()[1]

    def adapter(self, port):
        with mock.patch.object(mod, "ENDPOINT", self.endpoint(port)):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), mod.NoRedirect())
        return mod.Adapter(TOKEN, opener.open)

    def test_a_refused_connection_leaves_a_session_with_its_handshake_and_clear_errors(self):
        adapter = self.adapter(self.closed_port())
        started = time.monotonic()
        reply = adapter.call(INITIALIZE)
        elapsed = time.monotonic() - started
        self.assertNotIn("error", reply)
        self.assertEqual(reply["result"]["protocolVersion"], "2025-06-18")
        self.assertGreaterEqual(elapsed, sum(mod.FIRST_USE_BACKOFF_S))
        self.assertLess(elapsed, 4)
        error = adapter.call(frame("tools/list", 2))
        self.assertEqual(error["error"]["data"]["code"], "transport_unavailable")
        self.assertEqual(error["error"]["data"]["detail"], "refused")
        self.assertIn("tools/list got no usable answer in 1 attempt", error["error"]["message"])
        call = adapter.call(TOOL_CALL)
        body = json.loads(call["result"]["content"][0]["text"])
        self.assertEqual(
            (body["code"], body["retryable"], body["sent"]),
            ("transport_unavailable", True, False),
        )
        self.assertEqual(self.log.getvalue().count("hosted transport unavailable"), 1)
        self.assertIn("(last failure: refused)", self.log.getvalue())

    def test_a_busy_server_is_retried_until_it_answers_and_a_refusal_is_not(self):
        with mock.patch.object(mod, "ENDPOINT", self.endpoint(self.server.server_address[1])):
            adapter = self.adapter(self.server.server_address[1])
            self.stand_in.plan = [503, 200]
            started = time.monotonic()
            self.assertEqual(adapter.call(INITIALIZE)["result"], INIT_RESULT)
            self.assertGreaterEqual(time.monotonic() - started, mod.FIRST_USE_BACKOFF_S[0])
            self.assertFalse(adapter.down)
            self.assertEqual(
                [r["method"] for r in self.stand_in.requests], ["initialize", "initialize"]
            )
            self.assertEqual(self.log.getvalue(), "")

            self.stand_in.requests.clear()
            self.stand_in.plan = [401]
            body = json.loads(adapter.call(TOOL_CALL)["result"]["content"][0]["text"])
            self.assertEqual(body["code"], "bearer_refused")
            self.assertEqual(len(self.stand_in.requests), 1)

            self.stand_in.requests.clear()
            self.stand_in.plan = [503, 503, 503, 503]
            body = json.loads(adapter.call(TOOL_CALL)["result"]["content"][0]["text"])
            self.assertEqual(body["code"], "outcome_unknown")  # A call is never replayed.
            self.assertEqual(body["detail"], "http 503")
            self.assertEqual(len(self.stand_in.requests), 1)
            self.assertTrue(adapter.down)
            body = json.loads(adapter.call(TOOL_CALL)["result"]["content"][0]["text"])
            self.assertEqual(body["code"], "transport_unavailable")  # Not sent behind the outage.
            self.assertEqual([r["method"] for r in self.stand_in.requests], ["tools/call", "ping"])

            self.stand_in.requests.clear()
            self.stand_in.plan = []
            self.assertEqual(adapter.call(TOOL_CALL)["result"], {"content": []})
            self.assertEqual([r["method"] for r in self.stand_in.requests], ["ping", "tools/call"])
            self.assertIn("hosted transport available again", self.log.getvalue())


if __name__ == "__main__":
    unittest.main()
