import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

from main_release_plan import Refused
from main_release_receipt import client_coverage, qualify_rollback, qualify_service


class ReleaseReceiptTest(unittest.TestCase):
    def setUp(self):
        self.plan = dict(
            verdict="candidate",
            sourceCommit="a" * 40,
            candidateInventorySha256="b" * 64,
            baselineCommit="3" * 40,
            beforeInventorySha256="4" * 64,
        )
        self.proof = dict(
            sourceCommit="a" * 40,
            candidateInventorySha256="b" * 64,
            serviceGeneration="c" * 64,
            previousGeneration="d" * 64,
            outstandingWritesBefore=0,
            unverifiedWritesAfter=0,
            health=200,
            authenticatedRead=True,
        )


    def test_malformed_plan_is_refused(self):
        for plan in (None, [], {}):
            with self.subTest(plan=plan):
                with self.assertRaisesRegex(Refused, "incomplete-service-proof"):
                    qualify_service(plan, self.proof)
                with self.assertRaisesRegex(Refused, "incomplete-rollback-proof"):
                    qualify_rollback(plan, {})
        with self.assertRaisesRegex(Refused, "qualified-service-receipt-required"):
            client_coverage(None, {})

    def test_health_alone_not_sufficient(self):
        for change in (
            dict(authenticatedRead=False),
            dict(outstandingWritesBefore=1),
            dict(unverifiedWritesAfter=1),
            dict(outstandingWritesBefore=False),
        ):
            with self.subTest(change=change):
                with self.assertRaisesRegex(Refused, "service-not-qualified"):
                    qualify_service(self.plan, self.proof | change)

    def test_attestation_binding_and_new_service_generation(self):
        for change in (
            dict(sourceCommit="5" * 40),
            dict(candidateInventorySha256="5" * 64),
            dict(serviceGeneration=self.proof["previousGeneration"]),
        ):
            with self.subTest(change=change):
                with self.assertRaisesRegex(Refused, "service-proof-not-bound-to-candidate"):
                    qualify_service(self.plan, self.proof | change)

    def test_client_coverage_is_independent(self):
        service = qualify_service(self.plan, self.proof)
        keys = ("sourceCommit", "serviceGeneration", "authenticatedRead")
        client = {k: self.proof[k] for k in keys}
        self.assertEqual(
            client_coverage(service, {"hosted": client}),
            dict(verified=("hosted",), unverified=("mac", "server")),
        )
        self.assertEqual(
            client_coverage(service, dict(server=client, mac=client, hosted=client)),
            dict(verified=("hosted", "mac", "server"), unverified=()),
        )
        with self.assertRaisesRegex(Refused, "client-proof-not-bound-to-service"):
            client_coverage(service, {"hosted": client | dict(serviceGeneration="e" * 64)})

    def test_rollback_qualifies_only_exact_restored_service(self):
        restore = dict(
            baselineCommit="3" * 40,
            restoredInventorySha256="4" * 64,
            serviceGeneration="5" * 64,
            failedGeneration="c" * 64,
            unverifiedWritesAfter=0,
            health=200,
            authenticatedRead=True,
        )
        proof = qualify_rollback(self.plan, restore)
        self.assertEqual(proof["serviceState"], "restored")
        with self.assertRaisesRegex(Refused, "qualified-service-receipt-required"):
            client_coverage(proof, {})
        with self.assertRaisesRegex(Refused, "rollback-proof-not-bound-to-baseline"):
            qualify_rollback(self.plan, restore | dict(restoredInventorySha256="b" * 64))
        with self.assertRaisesRegex(Refused, "rollback-not-qualified"):
            qualify_rollback(self.plan, restore | dict(unverifiedWritesAfter=1))
