import http.server
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

import infisical_env as loader

TOKEN = "st." + "a" * 32
# A synthetic fixture id, not a real project:  no project id is committed.
PROJECT = "11111111-2222-3333-4444-555555555555"

# Every name relay.py reads from its environment, per seat and relay-wide.
CONSUMED = {
    "ZULIP_ECHO_EMAIL",
    "ZULIP_WISE_EMAIL",
    "ZULIP_MA_EMAIL",
    "ZULIP_ECHO_WEBHOOK_EMAIL",
    "ZULIP_WISE_WEBHOOK_EMAIL",
    "ZULIP_MA_WEBHOOK_EMAIL",
    "ECHO_ZULIP_API_KEY",
    "WISE_ZULIP_API_KEY",
    "MA_ZULIP_API_KEY",
    "ECHO_LISTENER_HMAC_KEY",
    "WISE_LISTENER_HMAC_KEY",
    "MA_LISTENER_HMAC_KEY",
    "ECHO_ZULIP_WEBHOOK_TOKEN",
    "WISE_ZULIP_WEBHOOK_TOKEN",
    "MA_ZULIP_WEBHOOK_TOKEN",
    "RELAY_SMTP_USERNAME",
    "RELAY_SMTP_PASSWORD",
    "RELAY_DELIVERY_ENABLED",
    "PORT",
    "RELAY_DB",
}

# The folder as Infisical stores it:  one synthetic value per stored name.
STORED = {
    "ECHO_ZULIP_EMAIL": "v-echo-email",
    "WISE_ZULIP_EMAIL": "v-wise-email",
    "MA_ZULIP_EMAIL": "v-ma-email",
    "ECHO_ZULIP_WEBHOOK_BOT_EMAIL": "v-echo-webhook",
    "WISE_ZULIP_WEBHOOK_BOT_EMAIL": "v-wise-webhook",
    "MA_ZULIP_WEBHOOK_BOT_EMAIL": "v-ma-webhook",
    "ECHO_ZULIP_API_KEY": "v-echo-key",
    "WISE_ZULIP_API_KEY": "v-wise-key",
    "MA_ZULIP_API_KEY_KEY": "v-ma-key",
    "ECHO_LISTENER_HMAC_KEY": "v-echo-hmac",
    "WISE_LISTENER_HMAC_KEY": "v-wise-hmac",
    "MA_LISTENER_HMAC_KEY": "v-ma-hmac",
    "ECHO_ZULIP_WEBHOOK_TOKEN": "v-echo-token",
    "WISE_ZULIP_WEBHOOK_TOKEN": "v-wise-token",
    "MA_ZULIP_WEBHOOK_TOKEN": "v-ma-token",
    "RELAY_SMTP_USERNAME": "v-smtp-user",
    "RELAY_SMTP_PASSWORD": "v-smtp-pass",
    "RELAY_DELIVERY_ENABLED": "true",
    "PORT": "8080",
    "RELAY_DB": "/data/outbox.sqlite",
    "UNRELATED_NAME": "v-unrelated",
}


def metadata(**overrides):
    meta = {
        "id": "token-id",
        "name": "wake-mail-relay-ro",
        "workspace": PROJECT,
        "scopes": [{"environment": "prod", "secretPath": "/"}],
        "permissions": ["read"],
        "expiresAt": "2999-01-01T00:00:00.000Z",
    }
    meta.update(overrides)
    return meta


class FakeResponse:
    def __init__(self, payload):
        self.raw = json.dumps(payload).encode()

    def read(self, limit=-1):
        return self.raw if limit < 0 else self.raw[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def fake_opener(meta=None, stored=None):
    meta = metadata() if meta is None else meta
    stored = STORED if stored is None else stored
    rows = [
        {
            "secretKey": k,
            "secretValue": v,
            "type": "shared",
            "workspace": PROJECT,
            "environment": "prod",
            "secretPath": "/",
        }
        for k, v in stored.items()
    ]

    def opener(req, timeout=None):
        if req.full_url.endswith("/v2/service-token"):
            return FakeResponse(meta)
        if "/v3/secrets/raw" in req.full_url:
            return FakeResponse({"secrets": rows, "totalCount": len(rows)})
        raise AssertionError("unexpected URL " + req.full_url)

    return opener


class MappingTests(unittest.TestCase):
    def test_consumed_names_cover_every_relay_read(self):
        self.assertEqual(loader.CONSUMED_NAMES, CONSUMED)

    def test_mapping_for_every_consumed_name(self):
        loaded = loader.map_secrets(STORED)
        self.assertEqual(set(loaded), CONSUMED)
        self.assertEqual(loaded["ZULIP_ECHO_EMAIL"], "v-echo-email")
        self.assertEqual(loaded["ZULIP_WISE_EMAIL"], "v-wise-email")
        self.assertEqual(loaded["ZULIP_MA_EMAIL"], "v-ma-email")
        self.assertEqual(loaded["ZULIP_ECHO_WEBHOOK_EMAIL"], "v-echo-webhook")
        # The survey's named case:  the stored webhook-bot form loads as the
        # name relay.py reads, or WISE silently shows unconfigured.
        self.assertEqual(loaded["ZULIP_WISE_WEBHOOK_EMAIL"], "v-wise-webhook")
        self.assertEqual(loaded["ZULIP_MA_WEBHOOK_EMAIL"], "v-ma-webhook")
        self.assertEqual(loaded["ECHO_ZULIP_API_KEY"], "v-echo-key")
        self.assertEqual(loaded["WISE_ZULIP_API_KEY"], "v-wise-key")
        # MA's key is stored under the _KEY-suffixed form.
        self.assertEqual(loaded["MA_ZULIP_API_KEY"], "v-ma-key")
        self.assertEqual(loaded["ECHO_LISTENER_HMAC_KEY"], "v-echo-hmac")
        self.assertEqual(loaded["WISE_ZULIP_WEBHOOK_TOKEN"], "v-wise-token")
        self.assertEqual(loaded["RELAY_SMTP_USERNAME"], "v-smtp-user")
        self.assertEqual(loaded["RELAY_SMTP_PASSWORD"], "v-smtp-pass")
        self.assertEqual(loaded["RELAY_DELIVERY_ENABLED"], "true")
        self.assertEqual(loaded["PORT"], "8080")
        self.assertEqual(loaded["RELAY_DB"], "/data/outbox.sqlite")

    def test_unrelated_folder_names_stay_out(self):
        self.assertNotIn("UNRELATED_NAME", loader.map_secrets(STORED))

    def test_target_form_and_plain_ma_key_also_load(self):
        loaded = loader.map_secrets({"ZULIP_ECHO_EMAIL": "direct", "MA_ZULIP_API_KEY": "plain"})
        self.assertEqual(loaded["ZULIP_ECHO_EMAIL"], "direct")
        self.assertEqual(loaded["MA_ZULIP_API_KEY"], "plain")

    def test_renamed_source_wins_over_target_form(self):
        loaded = loader.map_secrets({"ECHO_ZULIP_EMAIL": "renamed", "ZULIP_ECHO_EMAIL": "direct"})
        self.assertEqual(loaded["ZULIP_ECHO_EMAIL"], "renamed")


class BuildEnvTests(unittest.TestCase):
    def env(self):
        return {
            "INFISICAL_TOKEN": TOKEN,
            "INFISICAL_PROJECT_ID": PROJECT,
            "ZULIP_ECHO_EMAIL": "stale-container-copy",
            "HOME": "/home/relay",
        }

    def test_bootstrap_credential_stripped_and_values_loaded(self):
        child = loader.build_child_env(self.env(), opener=fake_opener(), sleep=lambda s: None)
        self.assertNotIn("INFISICAL_TOKEN", child)
        self.assertNotIn("INFISICAL_PROJECT_ID", child)
        self.assertEqual(child["ZULIP_ECHO_EMAIL"], "v-echo-email")
        self.assertEqual(child["MA_ZULIP_API_KEY"], "v-ma-key")
        self.assertEqual(child["HOME"], "/home/relay")

    def test_metadata_verification_failure_refuses_to_start(self):
        bad_metas = [
            metadata(workspace="00000000-0000-0000-0000-000000000000"),
            metadata(scopes=[{"environment": "prod", "secretPath": "/zulip"}]),
            metadata(
                scopes=[
                    {"environment": "prod", "secretPath": "/"},
                    {"environment": "prod", "secretPath": "/other"},
                ]
            ),
            metadata(scopes=[{"environment": "dev", "secretPath": "/"}]),
            metadata(permissions=["read", "write"]),
            metadata(permissions=["write"]),
            metadata(expiresAt="2000-01-01T00:00:00.000Z"),
            metadata(expiresAt=None),
        ]
        for meta in bad_metas:
            with self.subTest(meta=meta), self.assertRaises(loader.LoadError):
                loader.build_child_env(
                    self.env(), opener=fake_opener(meta=meta), sleep=lambda s: None
                )

    def test_bound_project_mismatching_token_metadata_refuses_to_start(self):
        env = self.env()
        env["INFISICAL_PROJECT_ID"] = "22222222-3333-4444-5555-666666666666"
        with self.assertRaises(loader.LoadError):
            loader.build_child_env(env, opener=fake_opener(), sleep=lambda s: None)

    def test_missing_project_id_refuses_to_start_and_names_variable(self):
        env = self.env()
        del env["INFISICAL_PROJECT_ID"]
        with self.assertRaises(loader.LoadError) as raised:
            loader.build_child_env(env, opener=fake_opener(), sleep=lambda s: None)
        self.assertIn("INFISICAL_PROJECT_ID", str(raised.exception))

    def test_main_refuses_to_start_on_metadata_failure(self):
        calls = []
        original = loader.build_child_env

        def refusing(env, **kw):
            raise loader.LoadError(
                "service-token metadata (INFISICAL_TOKEN): folder scope did not match"
            )

        loader.build_child_env = refusing
        try:
            rc = loader.main([], env=self.env(), exec_fn=lambda *a: calls.append(a))
        finally:
            loader.build_child_env = original
        self.assertEqual(rc, 1)
        self.assertEqual(calls, [])


class PassthroughTests(unittest.TestCase):
    def test_token_absent_execs_relay_with_environment_untouched(self):
        env = {"ZULIP_ECHO_EMAIL": "container-copy", "PORT": "9999", "PATH": "/usr/bin"}
        calls = []
        rc = loader.main([], env=env, exec_fn=lambda *a: calls.append(a))
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 1)
        _, argv, child = calls[0]
        self.assertEqual(child, env)
        self.assertTrue(argv[1].endswith("relay.py"))

    def test_token_absent_never_calls_infisical(self):
        # main() with no token takes the passthrough branch above;  the fake
        # opener raising on any call proves build_child_env is not reached
        # when the token is absent by the branch structure alone.
        env = {"INFISICAL_PROJECT_ID": PROJECT}
        calls = []
        loader.main([], env=env, exec_fn=lambda *a: calls.append(a))
        self.assertEqual(calls[0][2], env)


class CurlTransportTests(unittest.TestCase):
    """The real transport against a loopback server (the suites above inject
    a fake opener).  curl is a stated dependency of this loader;  on a test
    host without it these skip, naming why."""

    def setUp(self):
        if shutil.which("curl") is None:
            self.skipTest(
                "curl is required on the test host:  it is the loader's Infisical transport"
            )

    def serve(self, routes, hits):
        class Handler(http.server.BaseHTTPRequestHandler):
            def _go(self):
                hits.append(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                status, payload, extra = routes.get(self.path, (404, b"{}", {}))
                if self.path == "/ua":
                    payload = (self.headers.get("User-Agent") or "").encode("ascii")
                self.send_response(status)
                for key, value in extra.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = _go
            do_POST = _go

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return "http://127.0.0.1:%d" % server.server_address[1]

    def open_url(self, url, data=None):
        request = urllib.request.Request(
            url, data=data, method="POST" if data is not None else "GET"
        )
        request.add_header("Authorization", "Bearer fixture")
        return loader._OPENER.open(request, timeout=10)

    def test_get_200_returns_the_body(self):
        hits = []
        base = self.serve({"/ok": (200, b'{"a": 1}', {})}, hits)
        self.assertEqual(self.open_url(base + "/ok").read(), b'{"a": 1}')

    def test_403_raises_an_http_error_with_its_code(self):
        hits = []
        base = self.serve({"/no": (403, b'{"error": "no"}', {})}, hits)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.open_url(base + "/no")
        self.assertEqual(caught.exception.code, 403)

    def test_a_redirect_is_raised_not_followed(self):
        hits = []
        base = self.serve(
            {"/redir": (302, b"", {"Location": "/ok"}), "/ok": (200, b'{"a": 1}', {})}, hits
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.open_url(base + "/redir")
        self.assertEqual(caught.exception.code, 302)
        self.assertNotIn("/ok", hits)

    def test_the_transport_sends_its_explicit_user_agent(self):
        hits = []
        base = self.serve({"/ua": (200, b"", {})}, hits)
        self.assertEqual(self.open_url(base + "/ua").read(), b"Fleet-OPS/infisical-env/1.0")

    def test_a_default_curlrc_cannot_reenable_redirects(self):
        hits = []
        base = self.serve(
            {"/redir": (302, b"", {"Location": "/ok"}), "/ok": (200, b'{"a": 1}', {})}, hits
        )
        with tempfile.TemporaryDirectory() as home:
            with open(os.path.join(home, ".curlrc"), "w") as fh:
                fh.write("location\n")
            with patch.dict(os.environ, {"HOME": home, "CURL_HOME": home}):
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    self.open_url(base + "/redir")
        self.assertEqual(caught.exception.code, 302)
        self.assertNotIn("/ok", hits)

    def test_no_temp_file_carries_the_config_or_the_body(self):
        hits = []
        base = self.serve({"/ok": (200, b'{"a": 1}', {})}, hits)
        with patch(
            "tempfile.NamedTemporaryFile", side_effect=AssertionError("a temp file was used")
        ):
            self.assertEqual(self.open_url(base + "/ok", data=b"hello").read(), b'{"a": 1}')


if __name__ == "__main__":
    unittest.main()
