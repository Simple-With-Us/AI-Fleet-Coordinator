"""End-to-end tests for `muster_exec.py` over local `muster_hub` + `DeliveryLedger`."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from .. import hub_transport, muster_delivery, muster_exec, muster_pub
from ._vectors import TempTree, test_private_key, test_public_b64url
from .test_hub_transport import _LocalHubServer


def _make_v1_trust_list(owner_key, device_id: str) -> dict:
    body = {
        "closed": False,
        "contract": "muster-trust-list/1",
        "devices": [
            {
                "approvalKey": test_public_b64url("device A approval"),
                "deviceId": device_id,
                "name": "iPhone A",
                "notificationKey": test_public_b64url("device A notification"),
                "readingKey": test_public_b64url("device A reading"),
                "requestKey": test_public_b64url("device A request"),
            }
        ],
        "issuedAt": "2026-12-18T12:00:00Z",
        "ownerKey": muster_pub.b64url_encode(muster_pub.key_spki_der(owner_key.public_key())),
        "previousSHA256": None,
        "reopenTag": None,
        "services": {
            "macAgreement": None,
            "macExecutor": None,
            "macPublisher": None,
            "serverExecutor": None,
            "serverExecutorAgreement": test_public_b64url("server exec agreement"),
            "serverHelper": test_public_b64url("server helper"),
            "serverPublisher": test_public_b64url("server publisher"),
        },
        "version": 1,
    }
    sig = muster_pub.sign_bytes(
        owner_key, muster_pub.OWNER_PREFIX + muster_pub.canonical_encode(body)
    )
    return {"body": body, "countersignatures": [], "ownerSignature": sig}


class MusterExecutorTests(unittest.TestCase):
    def test_end_to_end_plan_yes_dedup_unreadable_and_revocation(self) -> None:
        owner_key = test_private_key("owner")
        exec_agree_key = test_private_key("server exec agreement")
        dev_read_key = test_private_key("device A reading")
        dev_approval_pub = test_private_key("device A approval").public_key()
        device_id = "d-" + muster_pub.key_fingerprint(dev_approval_pub)[:24]
        token = "exec-test-bearer-token"

        with (
            TempTree() as tree,
            _LocalHubServer(token) as hub,
            tempfile.TemporaryDirectory() as ledger_dir,
        ):
            os.chmod(ledger_dir, 0o700)
            stored_list_path = tree.path("muster-trust.json")
            trust_list = _make_v1_trust_list(owner_key, device_id)
            with open(stored_list_path, "wb") as handle:
                handle.write(muster_pub.canonical_encode(trust_list))
            os.chmod(stored_list_path, 0o600)

            ledger = muster_delivery.DeliveryLedger(Path(ledger_dir))
            ledger.initialize()

            transport = hub_transport.HubTransport(
                hub.base_url, lambda: token, allow_loopback_http=True
            )
            transport.register_device(device_id, muster_pub.key_fingerprint(dev_approval_pub))

            calls: list[tuple[str, bytes]] = []

            def fake_helper(command: str, stdin_bytes: bytes) -> bytes:
                calls.append((command, stdin_bytes))
                if command.endswith("--plan"):
                    return json.dumps(
                        {
                            "protocol": "muster-helper/1",
                            "kind": "plan",
                            "body": {"contract": "muster-signed-plan/1", "planSHA256": "c" * 64},
                        }
                    ).encode("utf-8")
                return json.dumps(
                    {
                        "protocol": "muster-helper/1",
                        "kind": "result",
                        "body": {"contract": "muster-signed-result/1", "outcome": "done"},
                    }
                ).encode("utf-8")

            executor = muster_exec.MusterExecutor(
                executor_id="server-exec",
                transport=transport,
                ledger=ledger,
                etc_dir=tree.etc_dir,
                stored_list_path=stored_list_path,
                agreement_private_key=exec_agree_key,
                helper_runner=fake_helper,
                trust_root_uid=os.getuid(),
            )

            # 1. Plan request round-trip.
            plan_blob = muster_exec.seal_exec_request(
                device_id=device_id,
                executor_agreement_public_key=exec_agree_key.public_key(),
                command="server restart fleet-status.timer --plan",
                stdin_doc={
                    "protocol": "muster-helper/1",
                    "job": {"deviceId": device_id, "jobId": "job1", "jobNonce": "1" * 32},
                },
            )
            transport.submit_recoverable_job(
                device_id=device_id,
                request_id="10" * 16,
                executor_id="server-exec",
                job_class="read job",
                blob=plan_blob,
                result_token="1" * 64,
            )
            step = executor.process_one()
            assert step is not None
            self.assertEqual(step.status, "acknowledged")
            res = transport.fetch_recoverable_result(
                request_id="10" * 16, device_id=device_id, result_token="1" * 64
            )
            self.assertEqual(res["delivery"], "available")
            opened = muster_exec.open_exec_answer(
                res["result_blob_bytes"],
                device_id=device_id,
                device_reading_private_key=dev_read_key,
            )
            assert opened is not None
            self.assertEqual(json.loads(opened.decode("utf-8"))["kind"], "plan")

            # 2. Approval-bearing `--yes` job runs through DeliveryLedger and deduplicates replay.
            yes_blob = muster_exec.seal_exec_request(
                device_id=device_id,
                executor_agreement_public_key=exec_agree_key.public_key(),
                command="server restart fleet-status.timer --yes",
                stdin_doc={
                    "protocol": "muster-helper/1",
                    "approval": {
                        "action": "restart",
                        "approvalNonce": "2" * 32,
                        "deviceId": device_id,
                        "expiresAt": "2030-12-18T12:05:00Z",
                        "host": "server",
                        "issuedAt": "2026-12-18T12:00:00Z",
                        "jobId": "job2",
                        "jobNonce": "3" * 32,
                        "planSHA256": "c" * 64,
                        "signature": "sig",
                        "target": "fleet-status.timer",
                    },
                },
            )
            transport.submit_recoverable_job(
                device_id=device_id,
                request_id="20" * 16,
                executor_id="server-exec",
                job_class="change job",
                blob=yes_blob,
                result_token="2" * 64,
            )
            step2 = executor.process_one()
            assert step2 is not None
            self.assertEqual(step2.status, "acknowledged")
            self.assertEqual(len(calls), 2)

            # Resubmitting the exact same sealed approval under a new transport request_id
            # must return the cached sealed result without invoking the helper a second time.
            transport.submit_recoverable_job(
                device_id=device_id,
                request_id="21" * 16,
                executor_id="server-exec",
                job_class="change job",
                blob=yes_blob,
                result_token="3" * 64,
            )
            step2_dup = executor.process_one()
            assert step2_dup is not None
            self.assertEqual(step2_dup.status, "acknowledged")
            self.assertEqual(len(calls), 2)

            # 3. Unreadable ciphertext is refused on the Hub (stops redelivery).
            transport.submit_recoverable_job(
                device_id=device_id,
                request_id="30" * 16,
                executor_id="server-exec",
                job_class="change job",
                blob=b"corrupt-non-hpke-bytes",
                result_token="4" * 64,
            )
            step3 = executor.process_one()
            assert step3 is not None
            self.assertEqual(step3.status, "refused_unreadable")
            cancelled = transport.fetch_recoverable_result(
                request_id="30" * 16, device_id=device_id, result_token="4" * 64
            )
            self.assertEqual(cancelled["delivery"], "cancelled")

            # 4. Unauthorized device job is refused on the Hub (stops redelivery).
            rogue_pub = test_private_key("device B approval").public_key()
            rogue_device_id = "d-" + muster_pub.key_fingerprint(rogue_pub)[:24]
            transport.register_device(rogue_device_id, muster_pub.key_fingerprint(rogue_pub))
            transport.submit_recoverable_job(
                device_id=rogue_device_id,
                request_id="40" * 16,
                executor_id="server-exec",
                job_class="change job",
                blob=b"rogue-payload",
                result_token="5" * 64,
            )
            step4 = executor.process_one()
            assert step4 is not None
            self.assertEqual(step4.status, "unauthorized_device")
            refused = transport.fetch_recoverable_result(
                request_id="40" * 16, device_id=rogue_device_id, result_token="5" * 64
            )
            self.assertEqual(refused["delivery"], "cancelled")


if __name__ == "__main__":
    unittest.main()
