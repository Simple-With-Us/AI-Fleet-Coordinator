"""Enrollment and mailbox capability tests against the live loopback Hub."""

import base64
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from typing import ClassVar
from unittest import mock

from muster_hub import app, db

from . import support


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _pairing_record(seed: int) -> tuple[str, dict]:
    # The opaque Hub checks the canonical SPKI framing only. The owner validates
    # the actual public keys and verifies the key-set fingerprint with the phone.
    keys = [app.P256_SPKI_PREFIX + bytes([i]) * 64 for i in range(seed, seed + 4)]
    read_token = _b64url(hashlib.sha256(bytes([seed])).digest())
    record = {
        "deviceId": "d-" + hashlib.sha256(keys[0]).hexdigest()[:24],
        "name": "Fixture Phone",
        **dict(zip(app.PAIRING_FIELDS, map(_b64url, keys), strict=True)),
    }
    return read_token, {
        "device": record,
        "readTokenSHA256": hashlib.sha256(read_token.encode()).hexdigest(),
    }


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


class PairingTests(support.HubTestCase):
    ENV: ClassVar[dict[str, str]] = {
        "MUSTER_HUB_PAIRING_TOKEN": "test-pairing-service",
        "MUSTER_HUB_PUBLISHER_TOKEN": "test-publisher-service",
    }

    def invite(self) -> str:
        status, headers, body = self.harness.json_request("POST", "/v1/pairings/invites", {})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertRegex(body["expiresAt"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        return body["pairingToken"]

    def redeem(self, invite: str, record: dict):
        return self.harness.json_request("POST", "/v1/pairings/redeem", record, _bearer(invite))

    def test_owner_pairing_and_unattended_publisher_have_separate_service_scopes(self) -> None:
        pairing = _bearer(self.ENV["MUSTER_HUB_PAIRING_TOKEN"])
        publisher = _bearer(self.ENV["MUSTER_HUB_PUBLISHER_TOKEN"])
        status, _, reply = self.harness.json_request("POST", "/v1/pairings/invites", {}, pairing)
        self.assertEqual(status, 200)
        _, record = _pairing_record(1)
        device_id = record["device"]["deviceId"]
        self.assertEqual(self.redeem(reply["pairingToken"], record)[0], 200)
        self.assertEqual(
            self.harness.json_request("GET", "/v1/pairings/pending", headers=pairing)[0], 200
        )
        self.assertEqual(
            self.harness.json_request("POST", f"/v1/pairings/{device_id}/reviewed", {}, pairing)[0],
            200,
        )
        self.assertEqual(
            self.harness.raw_request("POST", "/v1/trust-chains", b"Y2hhaW4=", pairing)[0], 200
        )
        self.assertEqual(
            self.harness.json_request(
                "POST", "/v1/heartbeats", {"publisher_id": "server"}, publisher
            )[0],
            200,
        )
        for headers in (pairing, publisher):
            self.assertEqual(
                self.harness.json_request("GET", "/v1/trust-chains/latest", headers=headers)[0], 200
            )
            self.assertEqual(
                self.harness.raw_request(
                    "POST", f"/v1/envelopes?to={device_id}", b"cmVwb3J0", headers
                )[0],
                200,
            )
            for method, route in (
                ("GET", f"/v1/envelopes/{device_id}"),
                ("POST", "/v1/pairings/redeem"),
                ("GET", "/v1/devices"),
                ("POST", "/v1/devices"),
                ("POST", "/v1/read-requests"),
                ("POST", "/v1/jobs"),
                ("GET", "/v1/jobs/next"),
                ("POST", "/v1/recoverable-jobs"),
                ("POST", "/v1/recoverable-jobs/claim"),
            ):
                self.assertEqual(self.harness.json_request(method, route, {}, headers)[0], 401)
        self.assertEqual(
            self.harness.json_request("POST", "/v1/pairings/invites", {}, publisher)[0], 401
        )
        self.assertEqual(
            self.harness.raw_request("POST", "/v1/trust-chains", b"Y2hhaW4=", publisher)[0], 401
        )
        self.assertEqual(self.harness.json_request("POST", "/v1/heartbeats", {}, pairing)[0], 401)

    def test_exact_retry_recovers_lost_response_without_returning_a_credential(self) -> None:
        token = self.invite()
        read_token, record = _pairing_record(1)
        device_id = record["device"]["deviceId"]
        status, _, first = self.redeem(token, record)
        self.assertEqual(status, 200)
        self.assertEqual(first, {"ok": True, "deviceId": device_id})
        self.assertEqual(self.redeem(token, record)[2], first)
        changed = {**record, "device": {**record["device"], "name": "Someone Else"}}
        self.assertEqual(self.redeem(token, changed)[2], {"error": "pairing_used"})
        self.assertEqual(self.redeem(token, _pairing_record(5)[1])[2], {"error": "pairing_used"})
        status, _, pending = self.harness.json_request("GET", "/v1/pairings/pending")
        self.assertEqual((status, pending), (200, {"devices": [record["device"]]}))
        reviewed = f"/v1/pairings/{device_id}/reviewed"
        self.assertEqual(
            self.harness.json_request("POST", reviewed, {}, _bearer(read_token))[0], 401
        )
        self.assertEqual(self.harness.json_request("POST", reviewed, {})[0], 200)
        self.assertEqual(
            self.harness.json_request("GET", "/v1/pairings/pending")[2], {"devices": []}
        )
        self.assertEqual(self.redeem(token, record)[2], first)
        with self.harness.db._lock:
            state = "\n".join(self.harness.db._conn.iterdump())
        self.assertNotIn(token, state)
        self.assertNotIn(read_token, state)

    def test_read_bearer_only_fetches_latest_trust_and_its_mailbox(self) -> None:
        invite = self.invite()
        read_token, record = _pairing_record(1)
        own = record["device"]["deviceId"]
        other = self.harness.register_device()
        self.assertEqual(self.redeem(invite, record)[0], 200)
        chain = base64.b64encode(b'{"chain":[]}')
        self.assertEqual(self.harness.raw_request("POST", "/v1/trust-chains", chain)[0], 200)
        headers = _bearer(read_token)
        for method, path in (
            ("GET", f"/v1/envelopes/{other}"),
            ("GET", "/v1/pairings/pending"),
            ("GET", "/v1/devices"),
            ("GET", "/v1/jobs/next"),
            ("POST", "/v1/trust-chains"),
            ("POST", f"/v1/envelopes?to={own}"),
            ("POST", "/v1/pairings/invites"),
            ("POST", "/v1/jobs"),
        ):
            with self.subTest(method=method, path=path):
                self.assertEqual(self.harness.json_request(method, path, {}, headers)[0], 401)
        self.assertEqual(
            self.harness.json_request("GET", f"/v1/envelopes/{own}", headers=_bearer(invite))[0],
            401,
        )
        status, response_headers, data = self.harness.json_request(
            "GET", "/v1/trust-chains/latest", headers=headers
        )
        self.assertEqual((status, data["blob"]), (200, chain.decode()))
        self.assertEqual(response_headers["Cache-Control"], "no-store")
        self.assertEqual(
            self.harness.json_request("GET", f"/v1/envelopes/{own}", headers=headers)[0], 200
        )
        self.harness.revoke_device(own)
        self.assertTrue(self.harness.db.set_device_revoked(own, revoked=False))
        self.assertEqual(
            self.harness.json_request("GET", "/v1/trust-chains/latest", headers=headers)[0], 401
        )
        self.assertEqual(
            self.harness.json_request("GET", f"/v1/envelopes/{own}", headers=headers)[0], 401
        )

    def test_expiry_duplicate_fields_and_competing_redemptions(self) -> None:
        with mock.patch.object(app.time, "time", return_value=1_800_000_000):
            expired = self.invite()
        with mock.patch.object(
            app.time, "time", return_value=1_800_000_000 + app.PAIRING_TTL_SECONDS
        ):
            self.assertEqual(self.redeem(expired, _pairing_record(1)[1])[0], 401)
        token = self.invite()
        record = _pairing_record(1)[1]
        body = json.dumps(record).replace('"deviceId":', '"deviceId":"duplicate","deviceId":', 1)
        self.assertEqual(
            self.harness.raw_request("POST", "/v1/pairings/redeem", body.encode(), _bearer(token))[
                0
            ],
            400,
        )
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.redeem, token, record)
            second = pool.submit(self.redeem, token, _pairing_record(6)[1])
            self.assertEqual(sorted([first.result()[0], second.result()[0]]), [200, 409])

    def test_scoped_mailbox_caps_retention_and_paginates_without_skipping(self) -> None:
        read_token, record = _pairing_record(1)
        device_id = record["device"]["deviceId"]
        self.assertEqual(self.redeem(self.invite(), record)[0], 200)
        with mock.patch.multiple(db, MAX_SCOPED_PAGE_BYTES=5, MAX_SCOPED_MAILBOX_BYTES=8):
            self.assertEqual(
                self.harness.raw_request(
                    "POST", f"/v1/envelopes?to={device_id}", support.b64(b"123456").encode()
                )[0],
                413,
            )
            for value in (b"aa", b"bbb", b"cc", b"ddd"):
                self.assertEqual(
                    self.harness.raw_request(
                        "POST", f"/v1/envelopes?to={device_id}", support.b64(value).encode()
                    )[0],
                    200,
                )
            url = f"/v1/envelopes/{device_id}"
            status, _, first = self.harness.json_request("GET", url, headers=_bearer(read_token))
            self.assertEqual(status, 200)
            self.assertEqual(
                [base64.b64decode(row["blob"]) for row in first["envelopes"]], [b"bbb", b"cc"]
            )
            status, _, second = self.harness.json_request(
                "GET", f"{url}?since={first['cursor']}", headers=_bearer(read_token)
            )
            self.assertEqual(status, 200)
            self.assertEqual(
                [base64.b64decode(row["blob"]) for row in second["envelopes"]], [b"ddd"]
            )
            self.assertEqual(second["cursor"], second["envelopes"][-1]["id"])
