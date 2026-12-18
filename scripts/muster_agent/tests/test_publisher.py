"""One publisher run: spool to sealed readings to the upload adapter, and the heartbeat
that doubles as the acknowledgement.  The seal is exercised by round trip: the spec has
no fixed seal vectors, so the shared vectors arrive with MusterKit (design, Readings And
Projections), and this build pins the suite's shape instead."""

import copy
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

_HERE = os.path.dirname(os.path.abspath(__file__))
for _path in (os.path.dirname(_HERE), _HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import _vectors
import muster_pub
import muster_spool
from cryptography.hazmat.primitives.asymmetric import ec
from test_projection import fleet_view_status

FIXED_TIME = 1765968000.0  # one fixed instant, so every wire time in a run is stable

ROOTS = {
    "/home/jay": "~",
    "/mnt/" + "fleet-extra/apps/lanes": "$LANES",
    "/mnt/" + "fleet-extra/Code": "$CHECKOUT",
}
VOLUME_LABELS = {"/": "System Volume"}

SERVER_STATUS = {
    "schemaVersion": 1,
    "tool": "fleet-server-status",
    "generatedAt": "2026-12-17T12:00:00Z",
    "host": "server",
    "hostMetrics": {
        "loadAverage": 1,
        "cpuCount": 8,
        "bootedAt": "2026-12-01T09:00:00Z",
        "rebootRequired": False,
        "uptimeSeconds": 1000,
        "memory": {"totalBytes": 100, "availableBytes": 40},
        "swap": {"totalBytes": 50, "freeBytes": 10},
        "disks": [{"mount": "/", "totalBytes": 1, "usedBytes": 0, "freeBytes": 1}],
    },
    "services": [
        {"unit": "a.service", "scope": "user", "activeState": "active", "subState": "running"}
    ],
    "coolify": [
        {"uuid": "wk0g8cs8kokcko4c", "name": "hub", "state": "running", "cpu": 2, "memory": 100}
    ],
    "processes": [{"name": "python3", "cpuPercent": 1, "memoryBytes": 9}],
    "files": [{"path": "/home/jay/.config/fleet/x.json", "drift": "missing"}],
}


class Hpke(unittest.TestCase):
    def setUp(self):
        self.recipient = ec.generate_private_key(ec.SECP256R1())
        self.aad = b"header bytes"

    def test_round_trip(self):
        enc, ct = muster_pub.hpke_seal(self.recipient.public_key(), b"plain text", self.aad)
        self.assertEqual(len(enc), 65)
        self.assertEqual(enc[0], 0x04)
        self.assertEqual(len(ct), len(b"plain text") + 16)
        opened = muster_pub.hpke_open(self.recipient, enc, ct, self.aad)
        self.assertEqual(opened, b"plain text")

    def test_wrong_recipient_gets_nothing(self):
        stranger = ec.generate_private_key(ec.SECP256R1())
        enc, ct = muster_pub.hpke_seal(self.recipient.public_key(), b"secret", self.aad)
        self.assertIsNone(muster_pub.hpke_open(stranger, enc, ct, self.aad))

    def test_tampered_ciphertext_and_aad_refused(self):
        enc, ct = muster_pub.hpke_seal(self.recipient.public_key(), b"secret", self.aad)
        bad_ct = bytes([ct[0] ^ 1]) + ct[1:]
        self.assertIsNone(muster_pub.hpke_open(self.recipient, enc, bad_ct, self.aad))
        self.assertIsNone(muster_pub.hpke_open(self.recipient, enc, ct, b"other aad"))

    def test_info_binding(self):
        enc, ct = muster_pub.hpke_seal(
            self.recipient.public_key(), b"secret", self.aad, info=b"muster-reading/1"
        )
        self.assertIsNotNone(
            muster_pub.hpke_open(self.recipient, enc, ct, self.aad, info=b"muster-reading/1")
        )
        self.assertIsNone(muster_pub.hpke_open(self.recipient, enc, ct, self.aad, info=b""))

    def test_deterministic_with_a_fixed_ephemeral_key(self):
        fixed = ec.generate_private_key(ec.SECP256R1())
        first = muster_pub.hpke_seal(
            self.recipient.public_key(), b"same", self.aad, ephemeral_key=fixed
        )
        second = muster_pub.hpke_seal(
            self.recipient.public_key(), b"same", self.aad, ephemeral_key=fixed
        )
        self.assertEqual(first, second)


class ReadingAuthentication(unittest.TestCase):
    def setUp(self):
        self.signer = ec.generate_private_key(ec.SECP256R1())
        self.publisher_key = self.signer.public_key()
        self.devices = [ec.generate_private_key(ec.SECP256R1()) for _ in range(2)]
        self.ids = ["d-" + char * 24 for char in "ab"]
        self.plaintext = b'{"schemaVersion":1}'
        self.envelope = muster_pub.seal_reading(
            [(name, key.public_key()) for name, key in zip(self.ids, self.devices)],
            self.plaintext,
            self.signer,
            "server-status",
            1,
            "2026-12-17T12:00:00Z",
            "2026-12-17T12:01:00Z",
            1,
        )

    def open(self, envelope, index=0, publisher_key=None):
        return muster_pub.open_reading(
            envelope,
            self.ids[index],
            self.devices[index],
            publisher_key=publisher_key or self.publisher_key,
        )

    def assert_rejected(self, envelope):
        self.assertFalse(muster_pub.envelope_verify(envelope, self.publisher_key))
        with patch.object(muster_pub, "hpke_open") as decrypt:
            self.assertIsNone(self.open(envelope))
            decrypt.assert_not_called()

    def test_signature_covers_completed_envelope_and_aad_stays_the_header(self):
        body = copy.deepcopy(self.envelope)
        signature = body.pop("signature")
        signed = muster_pub.READING_PREFIX + muster_pub.canonical_encode(body)
        self.assertTrue(muster_pub.verify_signed(self.publisher_key, signature, signed))
        blobs = body["ciphertext"]
        body["ciphertext"] = None
        aad = muster_pub.READING_PREFIX + muster_pub.canonical_encode(body)
        for index, blob in enumerate(blobs):
            self.assertEqual(self.open(self.envelope, index), self.plaintext)
            self.assertEqual(
                muster_pub.hpke_open(
                    self.devices[index],
                    muster_pub.b64url_decode_strict(blob["enc"]),
                    muster_pub.b64url_decode_strict(blob["ct"]),
                    aad,
                    info=muster_pub.SEAL_INFO,
                ),
                self.plaintext,
            )
        legacy = dict(self.envelope, signature=muster_pub.sign_bytes(self.signer, aad))
        self.assert_rejected(legacy)

    def test_changes_to_any_recipient_or_blob_fail_before_decryption(self):
        for index in range(2):
            for field in ("enc", "ct"):
                with self.subTest(index=index, field=field):
                    changed = copy.deepcopy(self.envelope)
                    changed["ciphertext"][index][field] = "AA"
                    self.assert_rejected(changed)
        for field in ("recipients", "ciphertext"):
            self.assert_rejected(dict(self.envelope, **{field: self.envelope[field][::-1]}))
        self.assert_rejected(dict(self.envelope, source="doctor-report"))

    def test_missing_signature_and_wrong_publisher_are_refused(self):
        unsigned = dict(self.envelope)
        del unsigned["signature"]
        self.assert_rejected(unsigned)
        self.assert_rejected(dict(self.envelope, signature="invalid="))
        other = self.devices[0].public_key()
        self.assertFalse(muster_pub.envelope_verify(self.envelope, None))
        self.assertFalse(muster_pub.envelope_verify(self.envelope, other))
        self.assertIsNone(self.open(self.envelope, publisher_key=other))

    def test_even_signed_malformed_envelopes_fail_closed(self):
        for change in (
            {"ciphertext": None},
            {"ciphertext": []},
            {"ciphertext": self.envelope["ciphertext"][:1]},
            {"ciphertext": [None, None]},
            {"recipients": [self.ids[0], self.ids[0]]},
            {"keyId": muster_pub.key_id(self.devices[0])},
            {"contract": "muster-reading/2"},
        ):
            with self.subTest(field=next(iter(change))):
                body = dict(self.envelope, **change)
                del body["signature"]
                signed = muster_pub.READING_PREFIX + muster_pub.canonical_encode(body)
                body["signature"] = muster_pub.sign_bytes(self.signer, signed)
                self.assert_rejected(body)


class PublisherRun(unittest.TestCase):
    def setUp(self):
        self._cleanup = tempfile.TemporaryDirectory()
        self.root = self._cleanup.name
        self.spool_dir = os.path.join(self.root, "spool")
        self.home = os.path.join(self.root, "home")
        os.mkdir(self.spool_dir, 0o750)
        os.mkdir(self.home)
        self.stored_list_path = os.path.join(self.home, "muster-trust.json")
        self.tree = _vectors.TempTree()
        self.etc_dir = self.tree.etc_dir
        self.signing_key = _vectors.test_private_key("server publisher")
        self.uploads = []

        def upload(kind, payload):
            self.uploads.append((kind, payload))

        self.upload = upload

    def tearDown(self):
        self.tree.close()
        self._cleanup.cleanup()

    def publisher(self, **overrides):
        options = {
            "spool_dir": self.spool_dir,
            "etc_dir": self.etc_dir,
            "stored_list_path": self.stored_list_path,
            "signing_key": self.signing_key,
            "upload": self.upload,
            "roots": ROOTS,
            "volume_labels": VOLUME_LABELS,
            "trust_root_uid": os.getuid(),
            "clock": lambda: FIXED_TIME,
        }
        options.update(overrides)
        return muster_pub.Publisher(**options)

    def write_spool(self, name, data):
        if type(data) is str:
            data = data.encode("ascii")
        with muster_spool.Spool(self.spool_dir) as spool:
            spool.write_bytes(name, data)

    def wire_time(self):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(FIXED_TIME))

    def raw(self, name):
        return _vectors.json_text_block(f"**{name}**").strip().encode("ascii")

    def device_entry(self):
        return muster_pub.parse_signed_entry(self.raw("Version 1"))

    def test_nothing_held_heartbeat_only(self):
        self.write_spool(
            "server-status", muster_pub.canonical_encode(SERVER_STATUS).decode("ascii")
        )
        report = self.publisher().run()
        self.assertEqual([kind for kind, _payload in self.uploads], ["heartbeat"])
        self.assertEqual([reading["source"] for reading in report.readings], ["server-status"])
        self.assertEqual(
            sorted(report.missing_sources),
            sorted(
                [
                    muster_spool.SERVER_OPS_AUDIT_TAIL,
                    muster_spool.RESOURCE_POLICY_AUDIT_TAIL,
                    muster_spool.RESOURCE_STATUS,
                    muster_spool.DOCTOR_REPORT,
                    muster_spool.FLEET_VIEW_LANES,
                    muster_spool.EAVESDROPPER_STATUS,
                    muster_spool.OPS_ALLOWLIST,
                ]
            ),
        )
        body = report.heartbeat["body"]
        self.assertEqual(
            body,
            {
                "contract": "muster-signed-ack/1",
                "helperTrustListVersion": None,
                "closed": False,
                "signedByCurrentKey": False,
                "trustListSHA256": None,
                "finalRefusals": [],
                "at": self.wire_time(),
            },
        )
        self.assertTrue(
            muster_pub.heartbeat_verify(report.heartbeat, self.signing_key.public_key())
        )
        other = _vectors.test_private_key("owner").public_key()
        self.assertFalse(muster_pub.heartbeat_verify(report.heartbeat, other))
        # The uploaded bytes are canonical, and only the interface was used.
        _kind, payload = self.uploads[0]
        parsed = muster_pub.canonical_parse(payload)
        self.assertEqual(muster_pub.canonical_encode(parsed), payload)
        self.assertEqual(parsed["body"]["helperTrustListVersion"], None)

    def test_held_list_seals_readings_to_device_a(self):
        entry = self.publisher().apply_chain([self.raw("Version 1")])
        device_id = entry["body"]["devices"][0]["deviceId"]
        self.write_spool(
            "server-status", muster_pub.canonical_encode(SERVER_STATUS).decode("ascii")
        )
        self.publisher().run()
        kinds = [kind for kind, _payload in self.uploads]
        self.assertEqual(kinds, ["reading", "heartbeat"])
        envelope = muster_pub.canonical_parse(self.uploads[0][1])
        self.assertEqual(envelope["source"], "server-status")
        self.assertEqual(envelope["recipients"], [device_id])
        self.assertEqual(envelope["schema"], 1)
        self.assertEqual(envelope["collectedAt"], "2026-12-17T12:00:00Z")
        self.assertEqual(envelope["publishedAt"], self.wire_time())
        self.assertEqual(envelope["trustListVersion"], 1)
        self.assertTrue(muster_pub.envelope_verify(envelope, self.signing_key.public_key()))

    def test_sealed_plaintext_is_the_projection_and_keeps_the_uuid(self):
        self.publisher().apply_chain([self.raw("Version 1")])
        self.write_spool(
            "server-status", muster_pub.canonical_encode(SERVER_STATUS).decode("ascii")
        )
        self.publisher().run()
        envelope = muster_pub.canonical_parse(self.uploads[0][1])
        device_a = _vectors.test_private_key("device A reading")
        publisher_key = self.signing_key.public_key()
        plaintext = muster_pub.open_reading(
            envelope, "d-" + "0" * 24, device_a, publisher_key=publisher_key
        )
        self.assertIsNone(plaintext)  # a device id that is not a recipient
        entry = self.device_entry()
        device_id = entry["body"]["devices"][0]["deviceId"]
        plaintext = muster_pub.open_reading(
            envelope, device_id, device_a, publisher_key=publisher_key
        )
        projected, _stats = muster_pub.project_source(
            "server-status", 1, SERVER_STATUS, ROOTS, VOLUME_LABELS
        )
        self.assertEqual(plaintext, muster_pub.canonical_encode(projected))
        # The Coolify uuid survives only inside the seal; the rooted path is a name.
        text = plaintext.decode("ascii")
        self.assertIn("wk0g8cs8kokcko4c", text)
        self.assertIn("~/.config/fleet/x.json", text)
        self.assertNotIn("/home/jay", text)

    def test_collection_time_survives_projection_sealing_and_opening(self):
        self.publisher().apply_chain([self.raw("Version 1")])
        device_id = self.device_entry()["body"]["devices"][0]["deviceId"]
        report = {
            "contract": "muster-resource-status/1",
            "generatedAt": "2026-12-17T06:00:00.123456-06:00",
            "fields": [],
        }
        self.write_spool("resource-status", muster_pub.canonical_encode(report))
        self.publisher(clock=lambda: 1797508800.75).run()
        envelope = muster_pub.canonical_parse(self.uploads[0][1])
        self.assertEqual(envelope["collectedAt"], "2026-12-17T12:00:00.123456Z")
        self.assertEqual(envelope["publishedAt"], "2026-12-17T12:00:00.750000Z")
        opened = muster_pub.open_reading(
            envelope,
            device_id,
            _vectors.test_private_key("device A reading"),
            publisher_key=self.signing_key.public_key(),
        )
        self.assertEqual(muster_pub.canonical_parse(opened), report)

    def test_raw_fleet_view_spool_is_sealed_with_its_precise_collection_time(self):
        self.publisher().apply_chain([self.raw("Version 1")])
        raw = fleet_view_status()
        self.write_spool("fleet-view-lanes", json.dumps(raw, indent=1) + "\n")
        report = self.publisher(clock=lambda: 1797508800.75).run()
        self.assertEqual(report.refused_sources, [])
        self.assertEqual([kind for kind, _payload in self.uploads], ["reading", "heartbeat"])
        envelope = muster_pub.canonical_parse(self.uploads[0][1])
        self.assertEqual(envelope["collectedAt"], "2026-12-17T12:00:00.123456Z")
        opened = muster_pub.open_reading(
            envelope,
            self.device_entry()["body"]["devices"][0]["deviceId"],
            _vectors.test_private_key("device A reading"),
            publisher_key=self.signing_key.public_key(),
        )
        self.assertEqual(opened, muster_pub.canonical_encode(report.readings[0]["reading"]))
        self.assertNotIn(b"private", opened)
        self.assertEqual(muster_pub.canonical_parse(opened)["generatedAt"], raw["generatedAt"])

    def test_bad_fleet_view_spool_keeps_the_heartbeat_and_other_sources(self):
        self.publisher().apply_chain([self.raw("Version 1")])
        self.write_spool("server-status", muster_pub.canonical_encode(SERVER_STATUS))
        valid = json.dumps(fleet_view_status())
        invalid = (
            valid.replace('"durationSeconds": 0.1', '"durationSeconds": 1e9999'),
            valid.replace('"dirtyFiles": 2', '"dirtyFiles": NaN'),
            valid.replace('"dirtyFiles": 2', '"dirtyFiles": 2.0'),
            valid.replace('"dirtyFiles": 2', '"dirtyFiles": 2, "dirtyFiles": 0'),
            valid.replace('"durationSeconds": 0.1', '"durationSeconds": 0.1, "lanes": []'),
            valid.replace('"generatedAt":', '"missingTime":'),
            '{"generatedAt":"2026-12-17T12:00:00Z","durationSeconds":0.1,"lanes":[]}',
        )
        for data in invalid:
            with self.subTest(data=data):
                self.uploads.clear()
                self.write_spool("fleet-view-lanes", data)
                result = self.publisher(clock=lambda: 1797508800.75).run()
                self.assertEqual(
                    [reading["source"] for reading in result.readings], ["server-status"]
                )
                self.assertEqual(len(result.refused_sources), 1)
                self.assertTrue(result.refused_sources[0].startswith("fleet-view-lanes:"))
                self.assertEqual(
                    [kind for kind, _payload in self.uploads], ["reading", "heartbeat"]
                )

    def test_bad_report_time_cannot_gain_freshness_or_stop_heartbeats(self):
        self.publisher().apply_chain([self.raw("Version 1")])
        for value in (
            None,
            "2026-02-29T12:00:00Z",
            "2026-12-17T12:00:00.1234567Z",
            "2026-12-17T12:00:00-0000",
            "2026-12-17T12:00:00+00:60",
        ):
            with self.subTest(value=value):
                self.uploads.clear()
                report = dict(SERVER_STATUS, generatedAt=value)
                self.write_spool("server-status", muster_pub.canonical_encode(report))
                result = self.publisher().run()
                self.assertEqual(len(result.refused_sources), 1)
                self.assertEqual([kind for kind, _ in self.uploads], ["heartbeat"])

    def test_unmapped_paths_are_omitted_but_drift_survives(self):
        self.publisher().apply_chain([self.raw("Version 1")])
        report = dict(
            SERVER_STATUS,
            files=[
                {"path": path, "drift": "changed"}
                for path in (
                    "/unmapped/private.json",
                    "/fixture-account-other/private.json",
                    "/fixture-account/../private.json",
                    "$CODE/../private.json",
                    "/fixture-account/config/visible.json",
                )
            ],
        )
        self.write_spool("server-status", muster_pub.canonical_encode(report))
        result = self.publisher(roots={"/fixture-account": "~"}).run()
        self.assertEqual(result.dropped, 4)
        self.assertNotIn("private.json", str(result.dropped_fields))
        envelope = muster_pub.canonical_parse(self.uploads[0][1])
        opened = muster_pub.open_reading(
            envelope,
            self.device_entry()["body"]["devices"][0]["deviceId"],
            _vectors.test_private_key("device A reading"),
            publisher_key=self.signing_key.public_key(),
        )
        rows = muster_pub.canonical_parse(opened)["files"]
        self.assertEqual(rows[:4], [{"drift": "changed"}] * 4)
        self.assertEqual(rows[4], {"path": "~/config/visible.json", "drift": "changed"})

    def test_heartbeat_names_the_held_list(self):
        held = self.publisher().apply_chain([self.raw("Version 1")])
        report = self.publisher().run()
        body = report.heartbeat["body"]
        self.assertEqual(body["helperTrustListVersion"], 1)
        self.assertEqual(body["trustListSHA256"], muster_pub.body_hash(held))
        self.assertFalse(body["closed"])
        self.assertTrue(body["signedByCurrentKey"])
        self.assertEqual(self.uploads[-1][0], "heartbeat")

    def test_apply_chain_refuses_the_whole_history_and_stores_nothing_new(self):
        publisher = self.publisher()
        publisher.apply_chain(
            [
                self.raw("Version 1"),
                self.raw("Version 2 (rule A)"),
                self.raw("Version 3 (rule B, closed)"),
            ]
        )
        with self.assertRaises(muster_pub.ChainRefused) as caught:
            publisher.apply_chain([self.raw("Version 4 (rule C, reopened)")])
        self.assertEqual(caught.exception.reason, "reopen_unavailable")
        stored = muster_pub.read_stored_list(self.stored_list_path)
        self.assertEqual(stored["body"]["version"], 3)

    def test_corrupt_source_refused_and_run_continues(self):
        self.publisher().apply_chain([self.raw("Version 1")])
        self.write_spool("doctor-report", b"{not json at all")
        self.write_spool(
            "resource-status",
            b'{"contract":"muster-resource-status/1",'
            b'"host":"coding","generatedAt":'
            b'"2026-12-17T12:00:00Z","revision":1,'
            b'"fields":[]}',
        )
        report = self.publisher().run()
        self.assertEqual(len(report.refused_sources), 1)
        self.assertIn("doctor-report", report.refused_sources[0])
        self.assertEqual([reading["source"] for reading in report.readings], ["resource-status"])
        self.assertEqual(self.uploads[-1][0], "heartbeat")

    def test_unknown_spool_file_is_never_published(self):
        self.write_spool("not-a-source", b'{"schemaVersion":1,"secret":"value"}')
        report = self.publisher().run()
        self.assertEqual(report.readings, [])
        for _kind, payload in self.uploads:
            self.assertNotIn(b"secret", payload)

    def test_unknown_schema_version_refuses_that_source(self):
        bad = copy.deepcopy(SERVER_STATUS)
        bad["schemaVersion"] = 7
        self.write_spool("server-status", muster_pub.canonical_encode(bad).decode("ascii"))
        self.write_spool(
            "ops-allowlist",
            b'{"schemaVersion":1,"mac":{"agents":[],'
            b'"pm2Apps":[]},"server":{"units":[],'
            b'"updates":[],"watch":[],"coolify":'
            b'{"redeploy":false}}}',
        )
        report = self.publisher().run()
        self.assertEqual(len(report.refused_sources), 1)
        self.assertIn("server-status", report.refused_sources[0])
        self.assertEqual([reading["source"] for reading in report.readings], ["ops-allowlist"])

    def test_eavesdropper_schema_field_names_the_version(self):
        payload = {
            "schema": 1,
            "generated_at": "2026-12-17T12:00:00Z",
            "instance": "server",
            "operator_voice": {"available": None, "code": None, "since": None},
            "pause": {"paused": False, "since": None},
            "seats": [],
        }
        self.write_spool(
            "eavesdropper-status", muster_pub.canonical_encode(payload).decode("ascii")
        )
        report = self.publisher().run()
        reading = report.readings[0]
        self.assertEqual(reading["schema"], 1)
        bad = copy.deepcopy(payload)
        bad["schema"] = 9
        self.write_spool("eavesdropper-status", muster_pub.canonical_encode(bad).decode("ascii"))
        report = self.publisher().run()
        self.assertIn("eavesdropper-status", report.refused_sources[0])

    def test_audit_tail_that_does_not_end_with_a_line_feed_is_refused(self):
        self.write_spool("server-ops-audit-tail", b'{"row":1}\n{"row":2}')
        report = self.publisher().run()
        self.assertEqual(len(report.refused_sources), 1)
        self.assertIn("server-ops-audit-tail", report.refused_sources[0])

    def test_pin_unsafe_stops_publishing_and_reports_in_the_heartbeat(self):
        # A stored list exists from an earlier run, but with /etc/muster unreadable
        # nothing is held: publishing stops and the heartbeat says so.
        self.publisher().apply_chain([self.raw("Version 1")])
        self.write_spool(
            "server-status", muster_pub.canonical_encode(SERVER_STATUS).decode("ascii")
        )
        empty = os.path.join(self.root, "empty-etc")
        os.mkdir(empty)
        report = self.publisher(etc_dir=empty).run()
        self.assertTrue(report.pin_unsafe)
        body = report.heartbeat["body"]
        self.assertEqual(body["helperTrustListVersion"], None)
        self.assertEqual([kind for kind, _payload in self.uploads], ["heartbeat"])

    def test_missing_spool_directory_stops_readings_not_the_ack(self):
        report = self.publisher(spool_dir=os.path.join(self.root, "absent")).run()
        self.assertEqual(len(report.refused_sources), 1)
        self.assertIn("spool:", report.refused_sources[0])
        self.assertEqual(self.uploads[-1][0], "heartbeat")

    def test_missing_sources_are_counted(self):
        report = self.publisher().run()
        self.assertEqual(
            sorted(report.missing_sources),
            sorted(
                [
                    muster_spool.SERVER_STATUS,
                    muster_spool.SERVER_OPS_AUDIT_TAIL,
                    muster_spool.RESOURCE_POLICY_AUDIT_TAIL,
                    muster_spool.RESOURCE_STATUS,
                    muster_spool.DOCTOR_REPORT,
                    muster_spool.FLEET_VIEW_LANES,
                    muster_spool.EAVESDROPPER_STATUS,
                    muster_spool.OPS_ALLOWLIST,
                ]
            ),
        )


class StoreUnsafe(unittest.TestCase):
    def setUp(self):
        self._cleanup = tempfile.TemporaryDirectory()
        self.root = self._cleanup.name
        self.path = os.path.join(self.root, "muster-trust.json")

    def tearDown(self):
        self._cleanup.cleanup()

    def raw(self, name):
        return _vectors.json_text_block(f"**{name}**").strip().encode("ascii")

    def test_group_readable_stored_list_refused(self):
        entry = muster_pub.parse_signed_entry(self.raw("Version 1"))
        muster_pub.store_list(self.path, entry)
        os.chmod(self.path, 0o640)
        with self.assertRaises(muster_pub.StateUnsafe):
            muster_pub.read_stored_list(self.path)

    def test_symlinked_stored_list_refused(self):
        outside = os.path.join(self.root, "outside")
        with open(outside, "w") as handle:
            handle.write("{}")
        os.symlink(outside, self.path)
        with self.assertRaises(muster_pub.StateUnsafe):
            muster_pub.read_stored_list(self.path)

    def test_empty_stored_list_refused(self):
        with open(self.path, "w") as handle:
            handle.write("")
        with self.assertRaises(muster_pub.StateUnsafe):
            muster_pub.read_stored_list(self.path)

    def test_absent_stored_list_is_none(self):
        self.assertIsNone(muster_pub.read_stored_list(self.path))


if __name__ == "__main__":
    unittest.main()
