"""Audit rows carry exactly the design's allowed fields, nothing more."""

import json
import unittest

from muster_hub import audit as hub_audit

from . import support
from .support import HubTestCase, b64


def _exercise_all_classes(harness) -> None:
    dev = harness.register_device("audit")
    harness.json_request(
        "POST",
        "/v1/read-requests",
        {"executor_id": "mac-publisher", "blob": b64(b"rr"), "device_id": dev},
    )
    harness.json_request("GET", "/v1/jobs/next?executor-id=mac-publisher")
    harness.json_request(
        "POST",
        "/v1/jobs",
        {"executor_id": "muster-exec", "class": "read job", "blob": b64(b"rj")},
    )
    harness.json_request(
        "POST",
        "/v1/jobs",
        {"executor_id": "muster-exec", "class": "change job", "blob": b64(b"cj")},
    )
    harness.json_request("GET", "/v1/jobs/next?executor-id=muster-exec")
    harness.json_request("GET", "/v1/jobs/next?executor-id=muster-exec")
    harness.request("POST", "/v1/trust-chains", body=b64(b"chain").encode())


class AuditFieldTests(HubTestCase):
    def test_table_columns_exact(self) -> None:
        with self.harness.db._lock:
            rows = self.harness.db._conn.execute("PRAGMA table_info(audit)").fetchall()
        columns = [row[1] for row in rows]
        self.assertEqual(columns, list(hub_audit.ALLOWED_FIELDS))

    def test_rows_only_allowed_fields(self) -> None:
        _exercise_all_classes(self.harness)
        rows = self.harness.db.audit_rows()
        self.assertGreaterEqual(len(rows), 7)
        forbidden = set(hub_audit.FORBIDDEN_FIELDS)
        for row in rows:
            self.assertEqual(set(row.keys()), set(hub_audit.ALLOWED_FIELDS))
            self.assertFalse(set(row.keys()) & forbidden)
            self.assertIn(row["class"], hub_audit.CLASSES)
            self.assertIn(row["state"], hub_audit.STATES)
            if row["durations"] is not None:
                durations = json.loads(row["durations"])
                self.assertIsInstance(durations, dict)
                for name, value in durations.items():
                    self.assertNotIn(name, forbidden)
                    self.assertNotIn(name.split("_")[0], forbidden)
                    self.assertIsInstance(value, int)
                    self.assertGreaterEqual(value, 0)

    def test_all_four_classes_and_transitions_present(self) -> None:
        _exercise_all_classes(self.harness)
        rows = self.harness.db.audit_rows()
        classes = {row["class"] for row in rows}
        self.assertEqual(classes, set(hub_audit.CLASSES))
        queued = {(row["class"], row["state"]) for row in rows if row["state"] == "queued"}
        self.assertEqual(
            queued, {("read request", "queued"), ("read job", "queued"), ("change job", "queued")}
        )
        claimed = {(row["class"], row["state"]) for row in rows if row["state"] == "claimed"}
        self.assertEqual(
            claimed,
            {("read request", "claimed"), ("read job", "claimed"), ("change job", "claimed")},
        )
        self.assertIn(("trust list", "stored"), {(r["class"], r["state"]) for r in rows})

    def test_envelope_traffic_not_audited(self) -> None:
        dev = self.harness.register_device("quiet")
        before = len(self.harness.db.audit_rows())
        self.harness.request("POST", f"/v1/envelopes?to={dev}", body=b64(b"opaque").encode())
        self.harness.json_request("GET", f"/v1/envelopes/{dev}")
        self.harness.json_request("GET", "/v1/healthz")
        self.harness.json_request("POST", "/v1/heartbeats", {"publisher_id": "muster-pub"})
        self.assertEqual(len(self.harness.db.audit_rows()), before)

    def test_record_refuses_out_of_contract_rows(self) -> None:
        db = self.harness.db
        with self.assertRaises(hub_audit.AuditError):
            hub_audit.record(db, klass="envelope", state="queued")
        with self.assertRaises(hub_audit.AuditError):
            hub_audit.record(db, klass="read request", state="warp")
        with self.assertRaises(hub_audit.AuditError):
            hub_audit.record(db, klass="read request", state="queued", durations={"plan_ms": 5})
        with self.assertRaises(hub_audit.AuditError):
            hub_audit.record(db, klass="read request", state="queued", durations={"wait_ms": -1})
        with self.assertRaises(hub_audit.AuditError):
            hub_audit.record(db, klass="read request", state="queued", durations={"wait_ms": 1.5})
        with self.assertRaises(ValueError):
            db.record_audit(
                {
                    "time": "t",
                    "device_id": None,
                    "request_or_job_id": None,
                    "host": None,
                    "class": "read request",
                    "state": "queued",
                    "durations": None,
                    "action": "restart",
                }
            )


if __name__ == "__main__":
    unittest.main()
