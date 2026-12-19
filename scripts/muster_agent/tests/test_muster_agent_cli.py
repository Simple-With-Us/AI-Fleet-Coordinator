"""Tests for `muster_agent_cli.py`: install, repin, repin --resume, and trust-status."""

from __future__ import annotations

import os
import tempfile
import unittest

from .. import muster_agent_cli, muster_pub, muster_trust_files
from ._vectors import test_private_key, test_public_b64url


def _write_list(path: str, owner_key, version: int = 1, previous_sha256: str | None = None) -> dict:
    dev_id = (
        "d-" + muster_pub.key_fingerprint(test_private_key("device A approval").public_key())[:24]
    )
    body = {
        "closed": False,
        "contract": "muster-trust-list/1",
        "devices": [
            {
                "approvalKey": test_public_b64url("device A approval"),
                "deviceId": dev_id,
                "name": "iPhone A",
                "notificationKey": test_public_b64url("device A notification"),
                "readingKey": test_public_b64url("device A reading"),
                "requestKey": test_public_b64url("device A request"),
            }
        ],
        "issuedAt": "2026-12-18T12:00:00Z",
        "ownerKey": muster_pub.b64url_encode(muster_pub.key_spki_der(owner_key.public_key())),
        "previousSHA256": previous_sha256,
        "reopenTag": None,
        "services": {
            "macAgreement": None,
            "macExecutor": None,
            "macPublisher": None,
            "serverExecutor": None,
            "serverExecutorAgreement": None,
            "serverHelper": None,
            "serverPublisher": test_public_b64url("server publisher"),
        },
        "version": version,
    }
    sig = muster_pub.sign_bytes(
        owner_key, muster_pub.OWNER_PREFIX + muster_pub.canonical_encode(body)
    )
    entry = {"body": body, "countersignatures": [], "ownerSignature": sig}
    with open(path, "wb") as handle:
        handle.write(muster_pub.canonical_encode(entry))
    os.chmod(path, 0o600)
    return entry


class MusterAgentCliTests(unittest.TestCase):
    def test_install_status_repin_and_interrupted_repin_resume(self) -> None:
        uid = os.getuid()
        owner1 = test_private_key("owner")
        owner2 = test_private_key("owner after rotation (T24 only)")
        owner1_b64 = test_public_b64url("owner")
        owner2_b64 = test_public_b64url("owner after rotation (T24 only)")

        with tempfile.TemporaryDirectory() as root:
            etc_dir = os.path.join(root, "etc-muster")
            pub_list = os.path.join(root, "pub-trust.json")
            helper_list = os.path.join(root, "helper-trust.json")

            # 1. Install version 1 pin and refuse duplicate install.
            installed = muster_agent_cli.install_pin(etc_dir, owner1_b64, root_uid=uid)
            self.assertEqual(installed["fromVersion"], 1)
            self.assertEqual(len(installed["ownerFingerprint"]), 64)
            with self.assertRaises(muster_agent_cli.TrustCliError):
                muster_agent_cli.install_pin(etc_dir, owner1_b64, root_uid=uid)

            # 2. trust-status reports unheld lists before delivery.
            status0 = muster_agent_cli.trust_status(etc_dir, [pub_list, helper_list], root_uid=uid)
            self.assertFalse(status0["lists"][0]["held"])

            # 3. Repin fails if stored lists disagree or are missing.
            entry_v1 = _write_list(pub_list, owner1, version=1)
            with self.assertRaisesRegex(muster_agent_cli.TrustCliError, "stored list missing"):
                muster_agent_cli.repin_owner_key(
                    etc_dir,
                    owner2_b64,
                    from_version=2,
                    stored_list_paths=[pub_list, helper_list],
                    root_uid=uid,
                )

            # Divergent lists (different signed bytes) are refused.
            _write_list(helper_list, owner1, version=1)
            with self.assertRaisesRegex(muster_agent_cli.TrustCliError, "stored lists disagree"):
                muster_agent_cli.repin_owner_key(
                    etc_dir,
                    owner2_b64,
                    from_version=2,
                    stored_list_paths=[pub_list, helper_list],
                    root_uid=uid,
                )

            # Deliver the identical signed trust-list entry to both consumers.
            with open(helper_list, "wb") as handle:
                handle.write(muster_pub.canonical_encode(entry_v1))
            os.chmod(helper_list, 0o600)
            status1 = muster_agent_cli.trust_status(etc_dir, [pub_list, helper_list], root_uid=uid)
            self.assertTrue(
                all(item["held"] and item["signedByCurrentKey"] for item in status1["lists"])
            )

            # Wrong from_version refused.
            with self.assertRaisesRegex(muster_agent_cli.TrustCliError, "from-version must equal"):
                muster_agent_cli.repin_owner_key(
                    etc_dir,
                    owner2_b64,
                    from_version=3,
                    stored_list_paths=[pub_list, helper_list],
                    root_uid=uid,
                )

            # 4. Simulate crash between history write and owner.pub write, then recover with --resume.
            with self.assertRaisesRegex(
                muster_agent_cli.TrustCliError, "interrupted after writing"
            ):
                muster_agent_cli.repin_owner_key(
                    etc_dir,
                    owner2_b64,
                    from_version=2,
                    stored_list_paths=[pub_list, helper_list],
                    root_uid=uid,
                    simulate_crash_after_history=True,
                )
            # While interrupted, P1 refuses the mismatching owner.pub vs open history entry.
            with self.assertRaises(muster_trust_files.TrustFilesUnsafe):
                muster_trust_files.read_trust_files(etc_dir, root_uid=uid)

            resumed = muster_agent_cli.repin_resume(etc_dir, root_uid=uid)
            self.assertTrue(resumed["resumed"])
            self.assertEqual(resumed["fromVersion"], 2)

            # After resume, trust_status succeeds and lists at v1 show signedByCurrentKey=False
            # (proving repin ran, per design section 2 Rotation and recovery).
            status2 = muster_agent_cli.trust_status(etc_dir, [pub_list, helper_list], root_uid=uid)
            self.assertEqual(status2["ownerFingerprint"], resumed["newOwnerFingerprint"])
            self.assertTrue(
                all(item["held"] and not item["signedByCurrentKey"] for item in status2["lists"])
            )

    def test_verify_identical_trust_module_catches_drift(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            src = os.path.join(root, "src.py")
            copy_ok = os.path.join(root, "ok.py")
            copy_bad = os.path.join(root, "bad.py")
            for p, content in ((src, b"same\n"), (copy_ok, b"same\n"), (copy_bad, b"drifted\n")):
                with open(p, "wb") as handle:
                    handle.write(content)
            muster_agent_cli.verify_identical_trust_module(src, [copy_ok])
            with self.assertRaises(muster_agent_cli.TrustCliError):
                muster_agent_cli.verify_identical_trust_module(src, [copy_ok, copy_bad])


if __name__ == "__main__":
    unittest.main()
