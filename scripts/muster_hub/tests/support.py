"""Shared support for the Muster Hub test suite.

Every test binds 127.0.0.1 on an ephemeral port and uses a throwaway
SQLite file; nothing here reaches beyond loopback.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import shutil
import tempfile
import threading
import unittest

from muster_hub import app as hub_app
from muster_hub import config as hub_config
from muster_hub import db as hub_db

_PREFERRED_TMP_ROOT = os.environ.get("MUSTER_HUB_TEST_TMP", "")


def make_tmpdir() -> str:
    if os.path.isdir(_PREFERRED_TMP_ROOT):
        return tempfile.mkdtemp(prefix="muster-hub-tests-", dir=_PREFERRED_TMP_ROOT)
    return tempfile.mkdtemp(prefix="muster-hub-tests-")


def remove_tmpdir(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)


def base_env(tmpdir: str, **overrides) -> dict:
    env = {
        "MUSTER_HUB_BIND": "127.0.0.1",
        "MUSTER_HUB_PORT": "46700",
        "MUSTER_HUB_DB": os.path.join(tmpdir, "hub.sqlite3"),
        "MUSTER_HUB_READ_TOKEN": "test-hub-token",
    }
    env.update(overrides)
    return env


def device_id(seed: str) -> str:
    """A design-shaped device id: d- plus 24 hex characters."""
    return "d-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class HubHarness:
    """A hub server on loopback with its own throwaway database."""

    def __init__(self, **env_overrides):
        self.tmpdir = make_tmpdir()
        self.env = base_env(self.tmpdir, **env_overrides)
        self.config = hub_config.from_env(self.env)
        self.db = hub_db.Database(self.config.db_path)
        self.server = hub_app.make_server(self.config, db=self.db, bind_override=("127.0.0.1", 0))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, name="muster-hub-test-server", daemon=True
        )
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=10)
        self.db.close()
        remove_tmpdir(self.tmpdir)

    def request(
        self, method: str, path: str, body: bytes | None = None, headers: dict | None = None
    ):
        send_headers = dict(headers or {})
        if not any(key.lower() == "authorization" for key in send_headers):
            send_headers["Authorization"] = "Bearer " + self.env["MUSTER_HUB_READ_TOKEN"]
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.request(method, path, body=body, headers=send_headers)
            response = conn.getresponse()
            data = response.read()
            return response.status, dict(response.getheaders()), data
        finally:
            conn.close()

    def raw_request(
        self, method: str, path: str, body: bytes | None = None, headers: dict | None = None
    ):
        """Send a raw byte body and parse the JSON response, if any."""
        status, response_headers, data = self.request(method, path, body=body, headers=headers)
        return status, response_headers, self._parse_json(data)

    def _parse_json(self, data: bytes):
        parsed = None
        if data:
            try:
                parsed = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                parsed = None
        return parsed

    def json_request(self, method: str, path: str, payload=None, headers: dict | None = None):
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        send_headers = {"Content-Type": "application/json"}
        if headers:
            send_headers.update(headers)
        status, response_headers, data = self.request(method, path, body=body, headers=send_headers)
        return status, response_headers, self._parse_json(data)

    def raw_request_no_length(self, method: str, path: str):
        """Send an authenticated request that carries no Content-Length header."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.putrequest(method, path)
            conn.putheader("Host", f"127.0.0.1:{self.port}")
            conn.putheader("Authorization", "Bearer " + self.env["MUSTER_HUB_READ_TOKEN"])
            conn.endheaders(message_body=b"")
            response = conn.getresponse()
            data = response.read()
            return response.status, dict(response.getheaders()), self._parse_json(data)
        finally:
            conn.close()

    def register_device(self, seed: str = "primary") -> str:
        dev = device_id(seed)
        status, _, parsed = self.json_request(
            "POST", "/v1/devices", {"id": dev, "public_key_fingerprint": f"fp-{seed}"}
        )
        assert status == 200, (status, parsed)
        return dev

    def revoke_device(self, dev: str) -> None:
        assert self.db.set_device_revoked(dev, True)


class HubTestCase(unittest.TestCase):
    """Base case that starts one hub per test and stops it afterwards."""

    ENV: dict = {}

    def setUp(self) -> None:
        self.harness = HubHarness(**self.ENV)
        self.addCleanup(self.harness.stop)
