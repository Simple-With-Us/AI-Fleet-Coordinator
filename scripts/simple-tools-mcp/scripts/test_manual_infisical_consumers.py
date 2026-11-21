"""Isolated checks for manual readers that use the shared Infisical CLI."""

import http.server
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock


SCRIPTS = pathlib.Path(__file__).resolve().parents[2]
CLI = SCRIPTS / "fleet_infisical_cli.py"
PROJECT_ID = "00000000-0000-4000-8000-000000000001"
TEST_TOKEN = "st.test-only-grok-key"
TEST_VALUE = "fixture-only-hcloud-token"


class FixtureInfisical(http.server.BaseHTTPRequestHandler):
    requests = []

    def do_GET(self):
        type(self).requests.append(
            (self.path, self.headers.get("Authorization"), self.command)
        )
        if self.path == "/api/v2/service-token":
            payload = {
                "id": "fixture-only",
                "workspace": PROJECT_ID,
                "projectId": PROJECT_ID,
                "permissions": ["read"],
                "scopes": [{"environment": "prod", "secretPath": "/"}],
                "expiresAt": "2099-01-01T00:00:00Z",
            }
        elif self.path.startswith("/api/v3/secrets/raw/HCLOUD_TOKEN?"):
            payload = {
                "secret": {
                    "secretKey": "HCLOUD_TOKEN",
                    "secretPath": "/",
                    "workspace": PROJECT_ID,
                    "environment": "prod",
                    "type": "shared",
                    "secretValueHidden": False,
                    "secretValue": TEST_VALUE,
                }
            }
        else:
            self.send_error(404)
            return
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class ManualInfisicalConsumerTests(unittest.TestCase):
    def test_canonical_cli_named_read_uses_loopback_fixture(self):
        FixtureInfisical.requests = []
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FixtureInfisical)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as home:
                env = {
                    "PATH": os.defpath,
                    "HOME": home,
                    "INFISICAL_TOKEN": TEST_TOKEN,
                    "INFISICAL_FLEET_OPS_PROJECT_ID": PROJECT_ID,
                    "INFISICAL_READ_PATHS": "/",
                    "FLEET_SECRETS_API": f"http://127.0.0.1:{server.server_port}/api",
                }
                result = subprocess.run(
                    [
                        sys.executable,
                        "-I",
                        str(CLI),
                        "get",
                        "HCLOUD_TOKEN",
                        "--path",
                        "/",
                        "--project",
                        "fleet-ops",
                    ],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=15,
                    check=False,
                )
            self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
            self.assertEqual(result.stdout.decode(), TEST_VALUE)
            self.assertEqual(len(FixtureInfisical.requests), 2)
            self.assertTrue(all(row[1:] == (f"Bearer {TEST_TOKEN}", "GET") for row in FixtureInfisical.requests))
            self.assertTrue(any("secretPath=%2F" in path for path, *_ in FixtureInfisical.requests))
            self.assertNotIn(TEST_TOKEN.encode(), result.stdout + result.stderr)
        finally:
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()

    def test_cloudflare_manual_loader_uses_isolated_root_read(self):
        source = SCRIPTS / "simple-tools-mcp" / "infra_phase0.py"
        spec = importlib.util.spec_from_file_location("infra_phase0_manual_test", source)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        expected_cli = source.resolve().parents[1] / "fleet_infisical_cli.py"
        with mock.patch.dict(os.environ, {"CLOUDFLARE_JAY_API_KEY": ""}, clear=False):
            with mock.patch.object(
                module.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 0, "fixture-only-value", ""),
            ) as run:
                self.assertEqual(module._load("CLOUDFLARE_JAY_API_KEY"), "fixture-only-value")
        argv = run.call_args.args[0]
        self.assertEqual(argv, [sys.executable, "-I", str(expected_cli), "get", "CLOUDFLARE_JAY_API_KEY", "--path", "/", "--project", "fleet-ops"])
        self.assertTrue(run.call_args.kwargs["capture_output"])
        self.assertEqual(run.call_args.kwargs["timeout"], 60)


if __name__ == "__main__":
    unittest.main()
