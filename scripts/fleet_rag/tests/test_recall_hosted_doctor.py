"""Hosted-first `recall doctor` and the seat-bearer-needed messages.

Run:  cd scripts && python3 -m unittest fleet_rag.tests.test_recall_hosted_doctor
"""

from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from fleet_rag import core, doctor_setup
from fleet_rag.core import FleetRagError

SCRIPT = Path(__file__).resolve().parents[2] / "recall"
_loader = importlib.machinery.SourceFileLoader("recall_hosted_doctor_under_test", str(SCRIPT))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
recall = importlib.util.module_from_spec(_spec)
_loader.exec_module(recall)

BEARER = "sbt_test_" + "C" * 43


def rows(rep):
    return {r["check"]: r for r in rep["rows"]}


class HostedReport(unittest.TestCase):
    def test_no_bearer_fails_and_says_a_seat_bearer_is_needed(self):
        with mock.patch.dict(os.environ, {"HOME": "/nonexistent-home"}, clear=True):
            rep = doctor_setup.hosted_report()
        self.assertFalse(rep["ok"])
        row = rows(rep)["hosted:seat-bearer"]
        self.assertEqual(row["status"], "FAIL")
        self.assertIn("seat bearer is needed", row["hint"])
        self.assertIn("SIMPLE_TOOLS_BEARER", row["detail"])  # visible without --json
        self.assertIn("SIMPLE_TOOLS_BEARER", row["hint"])

    def test_bearer_present_ok_and_writes_hint(self):
        rep = doctor_setup.hosted_report({"SIMPLE_TOOLS_BEARER": BEARER})
        self.assertTrue(rep["ok"])
        r = rows(rep)
        self.assertEqual(r["hosted:seat-bearer"]["status"], "OK")
        self.assertEqual(r["hosted:contribute"]["status"], "WARN")
        self.assertIn("SIMPLE_RECALL_REMOTE_WRITES=1", r["hosted:contribute"]["hint"])
        self.assertIn("SIMPLE_RECALL_REMOTE_WRITES=1", r["hosted:contribute"]["detail"])
        self.assertIn("not needed by agents", r["local:infisical-qdrant-tei"]["detail"])

    def test_remote_switched_off_does_not_claim_hosted_works(self):
        rep = doctor_setup.hosted_report({"SIMPLE_TOOLS_BEARER": BEARER, "SIMPLE_RECALL_REMOTE": "0"})
        row = rows(rep)["hosted:seat-bearer"]
        self.assertEqual(row["status"], "WARN")
        self.assertIn("direct route", row["detail"])

    def test_any_non_one_remote_value_is_direct_route(self):
        for val in ("true", "yes", "false", "0"):
            rep = doctor_setup.hosted_report({"SIMPLE_TOOLS_BEARER": BEARER, "SIMPLE_RECALL_REMOTE": val})
            self.assertEqual(rows(rep)["hosted:seat-bearer"]["status"], "WARN", val)

    def test_verify_accepts_and_names_the_seat(self):
        rep = doctor_setup.hosted_report({"SIMPLE_TOOLS_BEARER": BEARER}, verify=lambda: "WISE")
        row = rows(rep)["hosted:seat-bearer"]
        self.assertEqual(row["status"], "OK")
        self.assertIn("seat WISE", row["detail"])

    def test_verify_rejection_fails(self):
        def reject():
            raise FleetRagError("hosted server answered 401")

        rep = doctor_setup.hosted_report({"SIMPLE_TOOLS_BEARER": BEARER}, verify=reject)
        self.assertFalse(rep["ok"])
        self.assertIn("hosted verification failed", rows(rep)["hosted:seat-bearer"]["detail"])
        self.assertNotIn("did not accept", rows(rep)["hosted:seat-bearer"]["detail"])

    def test_unverified_row_does_not_claim_hosted_works(self):
        row = rows(doctor_setup.hosted_report({"SIMPLE_TOOLS_BEARER": BEARER}))["hosted:seat-bearer"]
        self.assertIn("not verified", row["detail"])
        self.assertNotIn("work", row["detail"])

    def test_writes_enabled(self):
        env = {"SIMPLE_TOOLS_BEARER": BEARER, "SIMPLE_RECALL_REMOTE": "1", "SIMPLE_RECALL_REMOTE_WRITES": "1"}
        self.assertEqual(rows(doctor_setup.hosted_report(env))["hosted:contribute"]["status"], "OK")

    def test_malformed_bearer_fails(self):
        rep = doctor_setup.hosted_report({"SIMPLE_TOOLS_BEARER": "short!"})
        self.assertEqual(rows(rep)["hosted:seat-bearer"]["status"], "FAIL")

    def test_report_never_prints_the_bearer(self):
        text = json.dumps(doctor_setup.hosted_report({"SIMPLE_TOOLS_BEARER": BEARER}))
        self.assertNotIn(BEARER, text)


class Cli(unittest.TestCase):
    def test_doctor_hosted_does_not_probe_tailscale(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"SIMPLE_TOOLS_BEARER": BEARER}, clear=True), \
                mock.patch.object(recall, "remote_call", return_value={}), \
                mock.patch.object(recall, "_remote_principal", return_value="WISE"), \
                mock.patch.object(recall.public_fallback, "tailscale_status_text",
                                  side_effect=AssertionError("probed tailscale")), \
                contextlib.redirect_stdout(out):
            rc = recall.main(["doctor", "--json"])
        self.assertEqual(rc, 0)
        self.assertIn("seat WISE", out.getvalue())

    def test_doctor_defaults_to_hosted(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"SIMPLE_TOOLS_BEARER": BEARER}, clear=True), \
                mock.patch.object(recall, "remote_call", return_value={}), \
                mock.patch.object(recall, "_remote_principal", return_value="WISE"), \
                mock.patch.object(doctor_setup, "setup_report", side_effect=AssertionError("local used")), \
                contextlib.redirect_stdout(out):
            rc = recall.main(["doctor", "--json"])
        self.assertEqual(rc, 0)
        self.assertIn("hosted:seat-bearer", out.getvalue())

    def test_doctor_runs_with_remote_selected(self):
        out = io.StringIO()
        env = {"SIMPLE_TOOLS_BEARER": BEARER, "SIMPLE_RECALL_REMOTE": "1"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(recall, "remote_call", return_value={}), \
                mock.patch.object(recall, "_remote_principal", return_value="WISE"), \
                mock.patch.object(recall, "remote_main", side_effect=AssertionError("sent to hosted")), \
                contextlib.redirect_stdout(out):
            rc = recall.main(["doctor", "--json"])
        self.assertEqual(rc, 0)
        self.assertIn("hosted:seat-bearer", out.getvalue())

    def test_doctor_local_flag_uses_local_report(self):
        sentinel = {"rows": [], "ok": True, "counts": {}}
        out = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(doctor_setup, "setup_report", return_value=sentinel) as local, \
                contextlib.redirect_stdout(out):
            rc = recall.main(["doctor", "--local", "--json"])
        self.assertEqual(rc, 0)
        local.assert_called_once()

    def test_remote_call_without_bearer_says_seat_bearer_needed(self):
        with mock.patch.dict(os.environ, {"HOME": "/nonexistent-home"}, clear=True):
            with self.assertRaises(FleetRagError) as ctx:
                recall.remote_call("recall_stats", {})
        msg = str(ctx.exception)
        self.assertIn("seat bearer is needed", msg)
        self.assertIn("no Infisical, Qdrant or embedder keys", msg)

    def test_new_text_does_not_point_agents_at_the_secrets_tree(self):
        rep = doctor_setup.hosted_report({"HOME": "/nonexistent-home"})
        self.assertNotIn(".secrets", json.dumps(rep))
        self.assertNotIn(".secrets", recall.__doc__)
        with mock.patch.dict(os.environ, {"HOME": "/nonexistent-home"}, clear=True):
            with self.assertRaises(FleetRagError) as ctx:
                recall.remote_call("recall_stats", {})
        self.assertNotIn(".secrets", str(ctx.exception))

    def test_help_header_states_seat_bearer_is_enough(self):
        doc = recall.__doc__
        self.assertIn("seat bearer is the ONLY credential", doc)
        self.assertIn("SIMPLE_RECALL_REMOTE_WRITES=1", doc)
        self.assertIn("NOT needed by agents", doc)
        self.assertIn("Optional local mode", doc)


class CoreMessage(unittest.TestCase):
    def test_missing_credentials_names_the_seat_bearer(self):
        with mock.patch.dict(os.environ, {"HOME": "/nonexistent-home"}, clear=True), \
                mock.patch.object(core, "infisical_login", return_value=None):
            with self.assertRaises(FleetRagError) as ctx:
                core.load_config(need_write=False)
        self.assertIn("seat bearer is needed", str(ctx.exception))
        self.assertIn("missing credentials", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
