"""End-to-end integration test for the local Muster server pipeline.

Exercises every default-off component together inside an isolated temporary directory:
1. Live loopback `scripts/muster_hub/app.py` backed by a temp SQLite database.
2. `muster_agent_cli.install_owner_pin` writing isolated `owner.pub` + `owner-history.jsonl`.
3. `muster_spool.Spool` writing a synthetic `server-status` report -> `muster_pub_cli.run_once`
   projecting, signing, HPKE-sealing, and uploading to the live Hub -> device fetching
   `/v1/envelopes/<device_id>` and verifying + decrypting the reading envelope.
4. `muster_exec.seal_exec_request` -> opt-in recoverable job on the live Hub ->
   `muster_exec_cli.run_once` with `SubprocessHelperRunner` executing a strict subprocess ->
   sealed `muster-exec-answer/1` returned through `/v1/recoverable-jobs/<req>/result` and
   opened by the requesting device.
5. Direct `SubprocessHelperRunner` invocation of `scripts/fleet-ops-control.py --from-muster`
   verifying clean `SSH_ORIGINAL_COMMAND` isolation and JSON refusal output without mutating
   any host state.
6. Hardening contract checks on the reference systemd unit templates.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import secrets
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from cryptography.hazmat.primitives import serialization

from scripts.muster_hub import app as hub_app
from scripts.muster_hub import config as hub_config
from scripts.muster_hub import db as hub_db

from .. import (
    hub_transport,
    muster_agent_cli,
    muster_exec,
    muster_exec_cli,
    muster_pub,
    muster_pub_cli,
    muster_spool,
    muster_spool_cli,
)
from ._vectors import test_private_key

_FIXTURE_HUB_TOKEN = "fixture-e2e-hub-bearer-token-0123456789"
_FIXTURE_PAIRING_TOKEN = secrets.token_urlsafe(32)
_FIXTURE_PUBLISHER_TOKEN = secrets.token_urlsafe(32)


def _write_pem_0600(path: str, key) -> None:
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, pem)
    finally:
        os.close(fd)


def _pub_b64url(pub_key) -> str:
    der = pub_key.public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return muster_pub.b64url_encode(der)


def _signed_trust_list_v1(
    *,
    owner_key,
    server_pub_key,
    server_exec_agreement_key,
    server_helper_key,
    device_id: str,
    device_approval_key,
    device_request_key,
    device_reading_key,
    device_notification_key,
) -> dict:
    body = {
        "closed": False,
        "contract": "muster-trust-list/1",
        "devices": [
            {
                "approvalKey": _pub_b64url(device_approval_key.public_key()),
                "deviceId": device_id,
                "name": "Fixture Phone",
                "notificationKey": _pub_b64url(device_notification_key.public_key()),
                "readingKey": _pub_b64url(device_reading_key.public_key()),
                "requestKey": _pub_b64url(device_request_key.public_key()),
            }
        ],
        "issuedAt": "2026-12-19T05:00:00Z",
        "ownerKey": _pub_b64url(owner_key.public_key()),
        "previousSHA256": None,
        "reopenTag": None,
        "services": {
            "macAgreement": None,
            "macExecutor": None,
            "macPublisher": None,
            "serverExecutor": None,
            "serverExecutorAgreement": _pub_b64url(server_exec_agreement_key.public_key()),
            "serverHelper": _pub_b64url(server_helper_key.public_key()),
            "serverPublisher": _pub_b64url(server_pub_key.public_key()),
        },
        "version": 1,
    }
    sig = muster_pub.sign_bytes(
        owner_key, muster_pub.OWNER_PREFIX + muster_pub.canonical_encode(body)
    )
    return {"body": body, "countersignatures": [], "ownerSignature": sig}


class EndToEndPipelineTests(unittest.TestCase):
    def test_scoped_pairing_and_unattended_publisher_bootstrap_from_owner_chain(self) -> None:
        owner = test_private_key("read bridge owner")
        publisher = test_private_key("read bridge publisher")
        approval, request, reading, notification = [
            test_private_key(f"read bridge phone {role}")
            for role in ("approval", "request", "reading", "notification")
        ]
        device_id = "d-" + muster_pub.key_fingerprint(approval.public_key())[:24]
        entry = _signed_trust_list_v1(
            owner_key=owner,
            server_pub_key=publisher,
            server_exec_agreement_key=publisher,
            server_helper_key=publisher,
            device_id=device_id,
            device_approval_key=approval,
            device_request_key=request,
            device_reading_key=reading,
            device_notification_key=notification,
        )
        read_token = muster_pub.b64url_encode(os.urandom(32))
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = hub_config.Config(
                db_path=os.path.join(tmpdir, "hub.sqlite3"),
                read_token=_FIXTURE_HUB_TOKEN,
                bind_host="127.0.0.1",
                bind_port=0,
                pairing_token=_FIXTURE_PAIRING_TOKEN,
                publisher_token=_FIXTURE_PUBLISHER_TOKEN,
            )
            database = hub_db.Database(cfg.db_path)
            self.addCleanup(database.close)
            server = hub_app.make_server(cfg, db=database)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(thread.join, 5)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            url = f"http://127.0.0.1:{server.server_address[1]}"

            def json_http(path, token, payload=None):
                request = urllib.request.Request(
                    url + path,
                    data=None if payload is None else json.dumps(payload).encode(),
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                )
                with urllib.request.urlopen(request, timeout=5) as response:
                    return json.load(response)

            owner_transport = hub_transport.HubTransport(
                url, lambda: _FIXTURE_PAIRING_TOKEN, allow_loopback_http=True
            )
            invite = json_http("/v1/pairings/invites", _FIXTURE_PAIRING_TOKEN, {})
            paired = json_http(
                "/v1/pairings/redeem",
                invite["pairingToken"],
                {
                    "device": entry["body"]["devices"][0],
                    "readTokenSHA256": hashlib.sha256(read_token.encode()).hexdigest(),
                },
            )
            self.assertEqual(paired, {"ok": True, "deviceId": device_id})
            mailbox = f"/v1/envelopes/{device_id}"
            self.assertEqual(json_http(mailbox, read_token)["envelopes"], [])
            with self.assertRaises(urllib.error.HTTPError) as missing:
                json_http("/v1/trust-chains/latest", read_token)
            with missing.exception as error:
                self.assertEqual(error.code, 404)

            etc_dir = os.path.join(tmpdir, "etc")
            os.mkdir(etc_dir, 0o755)
            muster_agent_cli.install_pin(
                etc_dir, _pub_b64url(owner.public_key()), root_uid=os.getuid()
            )
            spool_dir = os.path.join(tmpdir, "spool")
            os.mkdir(spool_dir, 0o770)
            os.chmod(spool_dir, 0o770)
            status_path = pathlib.Path(tmpdir) / "server-status.json"
            status_path.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "tool": "fleet-server-status",
                        "generatedAt": "2026-12-19T05:10:00Z",
                        "durationSeconds": 1.25,
                        "hostMetrics": {"loadAverage": [1.25, 2.5, 3.75]},
                        "processes": [
                            {"name": "fixture", "cpuPercent": 5.2, "command": "private command"}
                        ],
                        "files": [{"path": "/private/config", "drift": "unknown"}],
                        "services": [
                            {"unit": "fixture.service", "scope": "user", "activeState": "active"}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            status_path.chmod(0o600)
            reduced_path = pathlib.Path(tmpdir) / "eavesdropper.json"
            reduced_path.write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "generated_at": "2026-12-19T05:10:00Z",
                        "instance": "server",
                        "seats": [
                            {"seat": "CODEX", "connected": True, "message": "private chat text"}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            reduced_path.chmod(0o600)
            muster_spool_cli.stage_readings(spool_dir, str(status_path), str(reduced_path))
            with muster_spool.Spool(spool_dir) as spool:
                self.assertNotIn(b"private command", spool.read_bytes(muster_spool.SERVER_STATUS))
                self.assertNotIn(
                    b"private chat text", spool.read_bytes(muster_spool.EAVESDROPPER_STATUS)
                )
                spool.write_bytes(muster_spool.OPS_ALLOWLIST, b'{"rows":[]}')

            pem = os.path.join(tmpdir, "publisher.pem")
            _write_pem_0600(pem, publisher)
            held = os.path.join(tmpdir, "held.json")
            config = muster_pub_cli.PubCLIConfig(
                url,
                _FIXTURE_PUBLISHER_TOKEN,
                "fixture-publisher",
                spool_dir,
                etc_dir,
                held,
                pem,
                allow_loopback_http=True,
                trust_root_uid=os.getuid(),
            )
            self.assertEqual(muster_pub_cli.run_once(config, read_bridge=True).readings, [])
            self.assertFalse(os.path.exists(held))

            chain = muster_pub.canonical_encode({"chain": [entry]})
            owner_transport.store_trust_chain(chain)
            self.assertEqual(
                base64.b64decode(json_http("/v1/trust-chains/latest", read_token)["blob"]), chain
            )
            report = muster_pub_cli.run_once(config, read_bridge=True)
            self.assertEqual(
                [row["source"] for row in report.readings], ["server-status", "eavesdropper-status"]
            )
            self.assertEqual(muster_pub.read_stored_list(held), entry)
            envelopes = json_http(mailbox, read_token)
            actual = {}
            for row in envelopes["envelopes"]:
                envelope = muster_pub.canonical_parse(base64.b64decode(row["blob"]))
                clear = muster_pub.open_reading(
                    envelope, device_id, reading, publisher_key=publisher.public_key()
                )
                actual[envelope["source"]] = muster_pub.canonical_parse(clear)
            self.assertEqual(actual["server-status"]["hostMetrics"]["loadAverage"], "1.25")
            self.assertEqual(actual["server-status"]["processes"][0]["cpuPercent"], "5.2")
            self.assertNotIn("files", actual["server-status"])
            self.assertEqual(
                actual["eavesdropper-status"]["seats"], [{"seat": "CODEX", "connected": True}]
            )

            wrong_entry = {**entry, "ownerSignature": "bad"}
            owner_transport.store_trust_chain(muster_pub.canonical_encode({"chain": [wrong_entry]}))
            with self.assertRaises(muster_pub.ChainRefused):
                muster_pub_cli.run_once(config, read_bridge=True)
            self.assertEqual(muster_pub.read_stored_list(held), entry)
            self.assertEqual(
                json_http(f"{mailbox}?since={envelopes['cursor']}", read_token)["envelopes"], []
            )

    def test_spool_to_pub_to_hub_to_exec_roundtrip(self) -> None:
        owner_key = test_private_key("e2e owner")
        server_pub_key = test_private_key("e2e server publisher")
        server_exec_agree = test_private_key("e2e server executor agreement")
        server_helper_key = test_private_key("e2e server helper")
        dev_approval = test_private_key("e2e device approval")
        dev_request = test_private_key("e2e device request")
        dev_reading = test_private_key("e2e device reading")
        dev_notif = test_private_key("e2e device notification")
        device_id = "d-" + muster_pub.key_fingerprint(dev_approval.public_key())[:24]

        with tempfile.TemporaryDirectory() as tmpdir:
            # 1. Start live loopback Muster Hub.
            hub_db_path = os.path.join(tmpdir, "hub.sqlite3")
            database = hub_db.Database(hub_db_path)
            cfg = hub_config.Config(
                db_path=hub_db_path,
                read_token=_FIXTURE_HUB_TOKEN,
                bind_host="127.0.0.1",
                bind_port=0,
            )
            server = hub_app.make_server(cfg, db=database)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base_url = f"http://127.0.0.1:{port}"
                transport = hub_transport.HubTransport(
                    base_url,
                    lambda: _FIXTURE_HUB_TOKEN,
                    allow_loopback_http=True,
                )
                self.assertTrue(transport.healthz()["ok"])

                # 2. Install isolated trust files and stored trust list v1.
                etc_dir = os.path.join(tmpdir, "etc-muster")
                os.makedirs(etc_dir, mode=0o755)
                muster_agent_cli.install_pin(
                    etc_dir,
                    _pub_b64url(owner_key.public_key()),
                    root_uid=os.getuid(),
                )
                trust_entry = _signed_trust_list_v1(
                    owner_key=owner_key,
                    server_pub_key=server_pub_key,
                    server_exec_agreement_key=server_exec_agree,
                    server_helper_key=server_helper_key,
                    device_id=device_id,
                    device_approval_key=dev_approval,
                    device_request_key=dev_request,
                    device_reading_key=dev_reading,
                    device_notification_key=dev_notif,
                )
                pub_list_path = os.path.join(tmpdir, "pub-trust-list.json")
                exec_list_path = os.path.join(tmpdir, "exec-trust-list.json")
                muster_pub.store_list(pub_list_path, trust_entry)
                muster_pub.store_list(exec_list_path, trust_entry)

                # Register device on the Hub.
                transport.register_device(
                    device_id,
                    muster_pub.key_fingerprint(dev_approval.public_key()),
                )

                # 3. Write synthetic server-status to isolated spool & run muster_pub_cli.run_once.
                spool_dir = os.path.join(tmpdir, "spool")
                os.makedirs(spool_dir, mode=0o770)
                os.chmod(spool_dir, 0o770)
                server_status_doc = {
                    "schemaVersion": 1,
                    "tool": "fleet-server-status",
                    "generatedAt": "2026-12-19T05:10:00Z",
                    "services": [
                        {
                            "unit": "fixture-worker.service",
                            "scope": "user",
                            "activeState": "active",
                            "subState": "running",
                        }
                    ],
                }
                with muster_spool.Spool(spool_dir) as sp:
                    sp.write_bytes(
                        muster_spool.SERVER_STATUS,
                        muster_pub.canonical_encode(server_status_doc),
                    )

                pub_key_pem = os.path.join(tmpdir, "pub.pem")
                _write_pem_0600(pub_key_pem, server_pub_key)
                pub_cfg = muster_pub_cli.PubCLIConfig(
                    hub_url=base_url,
                    hub_bearer_token=_FIXTURE_HUB_TOKEN,
                    publisher_id="fixture-pub-1",
                    spool_dir=spool_dir,
                    etc_dir=etc_dir,
                    stored_list_path=pub_list_path,
                    signing_key_path=pub_key_pem,
                    allow_loopback_http=True,
                    trust_root_uid=os.getuid(),
                )
                pub_report = muster_pub_cli.run_once(pub_cfg)
                self.assertFalse(pub_report.pin_unsafe)
                self.assertEqual(len(pub_report.readings), 1)
                self.assertIsNotNone(pub_report.heartbeat)

                # Device pulls envelopes from the live Hub and opens the reading.
                env_req = urllib.request.Request(
                    f"{base_url}/v1/envelopes/{device_id}?since=0",
                    headers={"Authorization": f"Bearer {_FIXTURE_HUB_TOKEN}"},
                )
                with urllib.request.urlopen(env_req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    fetched = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(len(fetched["envelopes"]), 1)
                env_bytes = base64.b64decode(fetched["envelopes"][0]["blob"])
                env_obj = muster_pub.canonical_parse(env_bytes)
                opened_reading = muster_pub.open_reading(
                    env_obj,
                    device_id,
                    dev_reading,
                    publisher_key=server_pub_key.public_key(),
                )
                self.assertIsNotNone(opened_reading)
                assert opened_reading is not None
                parsed_reading = muster_pub.canonical_parse(opened_reading)
                self.assertEqual(parsed_reading["services"][0]["unit"], "fixture-worker.service")

                # 4. Submit recoverable job to live Hub and execute via muster_exec_cli + subprocess.
                helper_stub = os.path.join(tmpdir, "fixture-helper.py")
                with open(helper_stub, "w", encoding="utf-8") as fh:
                    fh.write(
                        "import json, os, sys\n"
                        "cmd = os.environ.get('SSH_ORIGINAL_COMMAND', '')\n"
                        "raw = sys.stdin.read()\n"
                        "sys.stdout.write(json.dumps({'kind': 'ack', 'command': cmd, 'stdinLen': len(raw)}, sort_keys=True))\n"
                    )
                exec_key_pem = os.path.join(tmpdir, "exec.pem")
                _write_pem_0600(exec_key_pem, server_exec_agree)
                ledger_db = os.path.join(tmpdir, "ledger.sqlite3")

                req_id = "ab" * 16
                result_token = "cd" * 32
                sealed_req = muster_exec.seal_exec_request(
                    device_id=device_id,
                    executor_agreement_public_key=server_exec_agree.public_key(),
                    command="muster trust-list current --plan",
                    stdin_doc={"protocol": "muster-helper/1"},
                )
                transport.submit_recoverable_job(
                    device_id=device_id,
                    request_id=req_id,
                    executor_id="fixture-exec-1",
                    job_class="read job",
                    blob=sealed_req,
                    result_token=result_token,
                )

                exec_cfg = muster_exec_cli.ExecCLIConfig(
                    hub_url=base_url,
                    hub_bearer_token=_FIXTURE_HUB_TOKEN,
                    executor_id="fixture-exec-1",
                    etc_dir=etc_dir,
                    stored_list_path=exec_list_path,
                    ledger_db_path=ledger_db,
                    agreement_key_path=exec_key_pem,
                    helper_script=helper_stub,
                    allow_loopback_http=True,
                    trust_root_uid=os.getuid(),
                )
                step = muster_exec_cli.run_once(
                    exec_cfg,
                    helper_runner=muster_exec_cli.SubprocessHelperRunner(
                        [sys.executable, "-I", helper_stub]
                    ),
                )
                self.assertIsNotNone(step)
                assert step is not None
                self.assertEqual(step.status, "acknowledged")

                # Device fetches the sealed result from the live Hub and opens it.
                delivery = transport.fetch_recoverable_result(
                    request_id=req_id,
                    device_id=device_id,
                    result_token=result_token,
                )
                self.assertEqual(delivery["delivery"], "available")
                sealed_ans = base64.b64decode(delivery["result_blob"])
                opened_ans = muster_exec.open_exec_answer(
                    sealed_ans,
                    device_id=device_id,
                    device_reading_private_key=dev_reading,
                )
                self.assertIsNotNone(opened_ans)
                assert opened_ans is not None
                ans_obj = json.loads(opened_ans.decode("utf-8"))
                self.assertEqual(ans_obj["kind"], "ack")
                self.assertEqual(ans_obj["command"], "muster trust-list current --plan")
            finally:
                server.shutdown()
                server.server_close()
                database.close()
                thread.join(timeout=3)

    def test_subprocess_runner_invokes_real_fleet_ops_control_from_muster(self) -> None:
        repo_root = pathlib.Path(__file__).resolve().parents[3]
        helper_path = str(repo_root / "scripts" / "fleet-ops-control.py")
        runner = muster_exec_cli.SubprocessHelperRunner.for_local_helper(
            helper_path,
            timeout_seconds=15.0,
        )
        raw = runner("muster trust-list current --plan", b'{"protocol":"muster-helper/1"}')
        parsed = json.loads(raw.decode("utf-8"))
        self.assertIn(parsed.get("kind"), ("ack", "refusal"))

    def test_subprocess_runner_rejects_bad_commands_and_unsafe_key_permissions(self) -> None:
        for bad_cmd in (
            "",
            "server restart unit;rm -rf / --yes",
            "other verb target --plan",
            "server verb target --execute",
            "server only three",
        ):
            with self.assertRaises(muster_exec_cli.HelperRunnerError):
                muster_exec_cli.validate_helper_command(bad_cmd)

        with tempfile.TemporaryDirectory() as tmpdir:
            bad_perm = os.path.join(tmpdir, "world-readable.pem")
            with open(bad_perm, "wb") as fh:
                fh.write(b"dummy")
            os.chmod(bad_perm, 0o644)
            with self.assertRaisesRegex(ValueError, "0600"):
                muster_exec_cli.load_p256_private_key_file(bad_perm)

    def test_systemd_unit_templates_enforce_hardening(self) -> None:
        systemd_dir = pathlib.Path(__file__).resolve().parents[1] / "systemd"
        for unit_name, expected_user in (
            ("muster-pub.service", "User=muster-pub"),
            ("muster-exec.service", "User=muster-exec"),
        ):
            text = (systemd_dir / unit_name).read_text(encoding="utf-8")
            self.assertIn(expected_user, text)
            self.assertIn("NoNewPrivileges=yes", text)
            self.assertIn("ProtectSystem=strict", text)
            self.assertIn("ProtectHome=yes", text)
            self.assertIn("PrivateTmp=yes", text)
            self.assertIn("UMask=0077", text)
            self.assertNotIn("User=root", text)


if __name__ == "__main__":
    unittest.main()
