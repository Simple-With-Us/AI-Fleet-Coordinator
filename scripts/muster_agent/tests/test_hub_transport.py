"""End-to-end tests for `hub_transport.py` against a real local `muster_hub` server."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from typing import Self
from unittest import mock

from scripts.muster_hub import app as hub_app
from scripts.muster_hub import config as hub_config
from scripts.muster_hub import db as hub_db

from .. import hub_transport, muster_pub
from ._vectors import test_private_key


class _LocalHubServer:
    def __init__(self, bearer_token: str) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "hub.sqlite3")
        self.bearer_token = bearer_token
        self.cfg = hub_config.Config(
            db_path=self.db_path,
            read_token=bearer_token,
            max_body_bytes=4 * 1024 * 1024,
            wait_cap_seconds=5.0,
            bind_host="127.0.0.1",
            bind_port=0,
        )
        self.database = hub_db.Database(self.db_path)
        self.server = hub_app.make_server(
            self.cfg, db=self.database, bind_override=("127.0.0.1", 0)
        )
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> bool:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=5)
        self.database.close()
        self._tmp.cleanup()
        return False


class HubTransportTests(unittest.TestCase):
    def test_enforces_https_unless_loopback_opt_in(self) -> None:
        with self.assertRaises(ValueError):
            hub_transport.HubTransport("http://hub.example.com", lambda: "tok")
        with self.assertRaises(ValueError):
            hub_transport.HubTransport("http://127.0.0.1:8080", lambda: "tok")
        client = hub_transport.HubTransport(
            "http://127.0.0.1:8080", lambda: "tok", allow_loopback_http=True
        )
        self.assertEqual(client.base_url, "http://127.0.0.1:8080")

    def test_authenticated_trust_fetch_does_not_follow_redirects(self) -> None:
        token = "fixture-publisher-bearer"
        calls = []

        def redirect(handler, name, *_args):
            calls.append(name)
            handler._send_empty(307, {"Location": "/healthz"})

        with (
            _LocalHubServer(token) as hub,
            mock.patch.object(hub_app.HubHandler, "_handle", redirect),
        ):
            client = hub_transport.HubTransport(
                hub.base_url, lambda: token, allow_loopback_http=True
            )
            with self.assertRaises(hub_transport.HubTransportError) as refused:
                client.fetch_latest_trust_chain(limit_response=True)
            self.assertEqual(refused.exception.status, 307)
            self.assertEqual(calls, ["trust_chains_latest"])

    def test_publisher_adapter_rejects_unvalidated_payloads(self) -> None:
        client = hub_transport.HubTransport("https://hub.example.com", lambda: "tok")
        uploaded: list[str] = []
        client.upload_envelope = lambda device_id, blob: uploaded.append(device_id)  # type: ignore[method-assign]
        upload = client.publisher_upload_adapter("server-pub")
        bad_payloads = [
            b"not-json",
            b"\xff\xfe{}",
            b'["not", "an", "object"]',
            b'{"recipients": "d-string-not-a-list"}',
            b'{"recipients": []}',
            b'{"recipients": [123]}',
            b'{"recipients": [""]}',
            b'{"recipients": ["d-valid", 42]}',
            b'{"other": []}',
        ]
        for payload in bad_payloads:
            with self.assertRaises(ValueError, msg=payload):
                upload("reading", payload)
        self.assertEqual(uploaded, [])
        upload("reading", b'{"recipients": ["d-one", "d-two"]}')
        self.assertEqual(uploaded, ["d-one", "d-two"])

    def test_full_roundtrip_against_live_local_muster_hub(self) -> None:
        token = "local-hub-test-bearer-value"
        device_id = "d-ae9428d695e414bcefc0ef5b"
        fingerprint = "a" * 64
        with _LocalHubServer(token) as hub:
            client = hub_transport.HubTransport(
                hub.base_url, lambda: token, allow_loopback_http=True
            )
            self.assertEqual(client.healthz(), {"ok": True})

            reg = client.register_device(device_id, fingerprint)
            self.assertEqual(reg["id"], device_id)

            # Trust chain upload + ETag 304 check.
            stored = client.store_trust_chain(b"signed-chain-bytes")
            self.assertTrue(stored["ok"])
            changed, chain_data, etag = client.fetch_latest_trust_chain()
            self.assertTrue(changed)
            assert chain_data is not None
            self.assertEqual(chain_data["blob_bytes"], b"signed-chain-bytes")
            self.assertIsNotNone(etag)

            changed2, chain_data2, etag2 = client.fetch_latest_trust_chain(if_none_match=etag)
            self.assertFalse(changed2)
            self.assertIsNone(chain_data2)
            self.assertEqual(etag2, etag)

            # Publisher adapter fans out readings and posts heartbeats.
            pub_key = test_private_key("server publisher")
            dev_read = test_private_key("device A reading")
            env = muster_pub.seal_reading(
                [(device_id, dev_read.public_key())],
                b'{"ok":true}',
                pub_key,
                source="server-status",
                schema=1,
                collected_at="2026-12-18T12:00:00Z",
                published_at="2026-12-18T12:00:01Z",
                trust_version=1,
            )
            upload = client.publisher_upload_adapter("server-pub")
            upload("reading", muster_pub.canonical_encode(env))
            upload("heartbeat", b"{}")

            rows = hub.database.envelopes_since(device_id, 0, 10)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["blob"], muster_pub.canonical_encode(env))

            # Recoverable job submit -> claim -> ack -> result lookup.
            req_id = "0123456789abcdef0123456789abcdef"
            res_tok = "b" * 64
            sub = client.submit_recoverable_job(
                device_id=device_id,
                request_id=req_id,
                executor_id="server-exec",
                job_class="change job",
                blob=b"opaque-sealed-job",
                result_token=res_tok,
            )
            self.assertEqual(sub["request_id"], req_id)

            claimed = client.claim_recoverable_job("server-exec")
            assert claimed is not None
            self.assertEqual(claimed["request_id"], req_id)
            self.assertEqual(claimed["blob_bytes"], b"opaque-sealed-job")

            client.acknowledge_recoverable_job(
                request_id=req_id,
                device_id=device_id,
                executor_id="server-exec",
                claim_token=claimed["claim_token"],
                result_blob=b"opaque-signed-result",
            )
            fetched = client.fetch_recoverable_result(
                request_id=req_id, device_id=device_id, result_token=res_tok
            )
            self.assertEqual(fetched["delivery"], "available")
            self.assertEqual(fetched["result_blob_bytes"], b"opaque-signed-result")


if __name__ == "__main__":
    unittest.main()
