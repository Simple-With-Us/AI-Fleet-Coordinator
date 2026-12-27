import json
import os
import stat
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

import refresh as R
import run as U


def fake_infisical(store_token="scoped-token", store_status="ok", calls=None):
    class FakeInfisical:
        @staticmethod
        def project_name_for_id(project, env):
            return "fleet-ops"

        @staticmethod
        def project_token_name(name):
            return "INFISICAL_TOKEN"

        @staticmethod
        def token_from_store(account, env):
            calls["account"] = account
            return store_token, store_status

        @staticmethod
        def fetch_project(project, folder, env, token=None, names=None):
            calls["token"] = token
            return {
                "LINEAR_AG_CLIENT_ID": "id-ag",
                "LINEAR_AG_CLIENT_SECRET": "sec-ag",
                "LINEAR_BF_TRADER_CLIENT_ID": "id-bf",
                "LINEAR_BF_TRADER_CLIENT_SECRET": "sec-bf",
            }

    return FakeInfisical


def fake_post(url, data, headers):
    if url == R.TOKEN_URL:
        return {
            "access_token": "tok-new",
            "token_type": "Bearer",
            "expires_in": 2591999,
            "scope": "read write app:assignable app:mentionable",
        }
    return {"data": {"viewer": {"name": "Bot"}}}


def fetch_ok(project, folder, env, names=None):
    assert project == "proj" and folder == "/linear"
    assert "LINEAR_BF_TRADER_CLIENT_ID" in names and all(n.startswith("LINEAR_") for n in names)
    return {
        "LINEAR_AG_CLIENT_ID": "id-ag",
        "LINEAR_AG_CLIENT_SECRET": "sec-ag",
        "LINEAR_BF_TRADER_CLIENT_ID": "id-bf",
        "LINEAR_BF_TRADER_CLIENT_SECRET": "sec-bf",
    }


class RunTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cache = os.path.join(self.d, "cache")
        self.status = os.path.join(self.d, "state", "status.json")
        self.env = {U.PROJECT_ENV: "proj"}
        old = {"access_token": "old", "scope": "read write", "expires_at": time.time() + 1 * 86400}
        fresh = {
            "access_token": "fresh",
            "scope": "read write",
            "expires_at": time.time() + 25 * 86400,
        }
        R.write_cached(self.cache, "AG", old)
        R.write_cached(self.cache, "BF-TRADER", fresh)
        R.write_cached(self.cache, "MA", old)

    def args(self, *extra):
        return ["--cache-dir", self.cache, "--status-path", self.status, *extra]

    def test_dry_run_mints_nothing_and_writes_status(self):
        def boom(*a):
            raise AssertionError("dry run must not call Linear")

        self.assertEqual(U.run(self.args(), env={}, post=boom), 0)
        rep = json.load(open(self.status))
        self.assertEqual(rep["mode"], "dry-run")
        # MA is refreshed too since Jay's 2026-12-15 directive (refresh.py SKIP_SEATS no longer lists it).
        self.assertEqual(
            rep["results"], {"AG": "would refresh", "BF-TRADER": "kept", "MA": "would refresh"}
        )
        self.assertIn("MA", rep["seats"])
        self.assertEqual(R.read_cached(self.cache, "AG")["access_token"], "old")
        self.assertEqual(stat.S_IMODE(os.stat(self.status).st_mode), 0o600)

    def test_apply_refreshes_only_what_needs_it(self):
        self.assertEqual(
            U.run(self.args("--apply"), env=self.env, post=fake_post, fetch=fetch_ok), 0
        )
        self.assertEqual(R.read_cached(self.cache, "AG")["access_token"], "tok-new")
        self.assertEqual(R.read_cached(self.cache, "BF-TRADER")["access_token"], "fresh")
        rep = json.load(open(self.status))
        self.assertEqual(rep["results"]["AG"], "refreshed")
        self.assertEqual(rep["results"]["BF-TRADER"], "kept")

    def pilot(self):
        viewer_id, workspace_id = (str(uuid.UUID(int=n)) for n in (10, 20))
        pin = mock.patch.dict(U.REVIEWED_IDENTITIES, {U.PILOT_SEAT: (viewer_id, workspace_id)})
        pin.start()
        self.addCleanup(pin.stop)
        old = {"access_token": "old-pilot", "scope": "read write", "expires_at": time.time() + 100}
        R.write_cached(self.cache, U.PILOT_SEAT, old)
        return viewer_id, workspace_id

    def run_pilot(self, viewer, org, *, errors=None, apply=True):
        calls = []

        def post(url, data, headers):
            calls.append((url, data))
            if url == R.TOKEN_URL:
                return fake_post(url, data, headers)
            return {"data": {"viewer": viewer, "organization": org}, "errors": errors}

        args = self.args("--seats", U.PILOT_SEAT)
        if apply:
            args.append("--apply")
        code = U.run(args, env=self.env, post=post, fetch=fetch_ok)
        status = json.loads(Path(self.status).read_text())
        return code, status.get("refreshEvidence", {}).get("seats", {}).get(U.PILOT_SEAT), calls

    def test_verified_receipt_binds_committed_generation_and_contains_no_identity_values(self):
        viewer_id, workspace_id = self.pilot()
        code, evidence, calls = self.run_pilot(
            {"name": "Bot", "id": viewer_id, "app": True}, {"id": workspace_id}
        )
        self.assertEqual(code, 0)
        self.assertEqual([url for url, _ in calls], [R.TOKEN_URL, R.GRAPHQL_URL])
        self.assertEqual(set(evidence), {"state", "cacheGeneration", "verifiedAt", "expiresAt"})
        self.assertEqual(evidence["state"], "verified")
        cache = R.read_cached(self.cache, U.PILOT_SEAT)
        self.assertEqual(evidence["cacheGeneration"], cache["cache_generation"])
        self.assertEqual(evidence["expiresAt"], int(cache["expires_at"]))
        for value in (viewer_id, workspace_id, "tok-new"):
            self.assertNotIn(value, Path(self.status).read_text())
        code, kept, calls = self.run_pilot(None, None)
        self.assertEqual((code, kept, calls), (0, {"state": "unknown"}, []))

    def test_wrong_or_missing_identity_and_partial_data_do_not_replace_cache(self):
        viewer_id, workspace_id = self.pilot()
        viewer = {"name": "Bot", "id": viewer_id, "app": True}
        org = {"id": workspace_id}
        for reply, workspace, errors in (
            ({**viewer, "id": "wrong"}, org, None),
            (viewer, {"id": "wrong"}, None),
            ({**viewer, "app": False}, org, None),
            ({"name": "Bot", "app": True}, org, None),
            (viewer, None, None),
            (viewer, org, [{"message": "partial fixture"}]),
        ):
            with self.subTest(viewer=reply, workspace=workspace, errors=errors):
                code, evidence, calls = self.run_pilot(reply, workspace, errors=errors)
                self.assertEqual((code, evidence, len(calls)), (1, {"state": "unknown"}, 2))
                self.assertEqual(
                    R.read_cached(self.cache, U.PILOT_SEAT)["access_token"], "old-pilot"
                )

    def test_cache_write_failure_and_dry_run_do_not_attest_success(self):
        viewer_id, workspace_id = self.pilot()
        viewer, org = {"name": "Bot", "id": viewer_id, "app": True}, {"id": workspace_id}
        with mock.patch.object(R, "write_cached", side_effect=OSError):
            code, evidence, calls = self.run_pilot(viewer, org)
        self.assertEqual((code, evidence, len(calls)), (1, {"state": "unknown"}, 2))
        self.assertEqual(self.run_pilot(viewer, org, apply=False), (0, None, []))

    def test_replaced_cache_generation_does_not_attest_success(self):
        viewer_id, workspace_id = self.pilot()
        viewer = {"name": "Bot", "id": viewer_id, "app": True}
        original_read = R.read_cached

        def read(cache_dir, seat):
            cached = original_read(cache_dir, seat)
            return {**cached, "cache_generation": "different"} if cached else cached

        with mock.patch.object(R, "read_cached", side_effect=read):
            code, evidence, calls = self.run_pilot(viewer, {"id": workspace_id})
        self.assertEqual((code, evidence, len(calls)), (0, {"state": "unknown"}, 2))

    def test_no_trusted_expectation_leaves_receipt_unknown_on_normal_apply(self):
        self.pilot()
        U.REVIEWED_IDENTITIES.clear()
        self.env.update(
            {
                "OPERATOR_LINEAR_BF_TRADER_EXPECTED_VIEWER_ID": str(uuid.UUID(int=10)),
                "OPERATOR_LINEAR_BF_TRADER_EXPECTED_WORKSPACE_ID": str(uuid.UUID(int=20)),
            }
        )
        code, evidence, calls = self.run_pilot({"name": "Bot"}, None)
        self.assertEqual((code, evidence, len(calls)), (0, None, 2))
        self.assertNotIn("refreshEvidence", json.loads(Path(self.status).read_text()))
        self.assertEqual(json.loads(calls[-1][1])["query"], "{viewer{name}}")
        self.assertNotIn("cache_generation", R.read_cached(self.cache, U.PILOT_SEAT))

    def test_apply_without_project_refuses_before_any_work(self):
        self.assertEqual(U.run(self.args("--apply"), env={}, post=fake_post, fetch=fetch_ok), 2)
        self.assertEqual(R.read_cached(self.cache, "AG")["access_token"], "old")
        self.assertIn("refused", json.load(open(self.status))["results"])

    def swapped(self, module):
        old = sys.modules.get("fleet_infisical")
        sys.modules["fleet_infisical"] = module
        # One cleanup only:  restore the module that was there,  or drop the fake when
        # there was none.  Two cleanups would run LIFO and the pop would delete the
        # restored module.
        if old is not None:
            self.addCleanup(lambda: sys.modules.__setitem__("fleet_infisical", old))
        else:
            self.addCleanup(sys.modules.pop, "fleet_infisical", None)

    def test_apply_reads_infisical_through_the_store_when_the_env_has_no_token(self):
        calls = {}
        self.swapped(fake_infisical(calls=calls))
        code = U.run(self.args("--apply"), env=self.env, post=fake_post)
        self.assertEqual(code, 0)
        self.assertEqual(calls["account"], U.DEFAULT_ACCOUNT)
        self.assertEqual(calls["token"], "scoped-token")
        self.assertEqual(R.read_cached(self.cache, "AG")["access_token"], "tok-new")

    def test_apply_prefers_the_environment_token_over_the_store(self):
        calls = {}
        self.swapped(fake_infisical(calls=calls))
        env = dict(self.env, INFISICAL_TOKEN="env-token")
        code = U.run(self.args("--apply"), env=env, post=fake_post)
        self.assertEqual(code, 0)
        self.assertNotIn("account", calls)
        self.assertIsNone(calls["token"])

    def test_an_empty_store_is_a_refusal_not_a_crash(self):
        calls = {}
        self.swapped(fake_infisical(store_token="", store_status="keychain-locked", calls=calls))
        code = U.run(self.args("--apply"), env=self.env, post=fake_post)
        self.assertEqual(code, 2)
        text = open(self.status).read()
        self.assertIn("keychain-locked", text)
        self.assertEqual(R.read_cached(self.cache, "AG")["access_token"], "old")

    def test_infisical_failure_reports_type_only(self):
        def bad(project, folder, env, names=None):
            raise RuntimeError("secret-value-in-message")

        code = U.run(self.args("--apply"), env=self.env, post=fake_post, fetch=bad)
        self.assertEqual(code, 2)
        text = open(self.status).read()
        self.assertIn("RuntimeError", text)
        self.assertNotIn("secret-value-in-message", text)

    def test_missing_pair_for_a_seat_is_a_warning_not_a_failed_run(self):
        def partial(project, folder, env, names=None):
            return {"LINEAR_BF_TRADER_CLIENT_ID": "x", "LINEAR_BF_TRADER_CLIENT_SECRET": "y"}

        code = U.run(self.args("--apply"), env=self.env, post=fake_post, fetch=partial)
        self.assertEqual(code, 0)
        self.assertTrue(json.load(open(self.status))["results"]["AG"].startswith("warning"))

    def test_empty_cache_dir_is_refused_not_a_quiet_success(self):
        empty = os.path.join(self.d, "empty")
        os.mkdir(empty)
        for extra in ([], ["--apply"]):
            code = U.run(
                ["--cache-dir", empty, "--status-path", self.status, *extra],
                env=self.env,
                post=fake_post,
                fetch=fetch_ok,
            )
            self.assertEqual(code, 2)

    def test_no_cache_dir_is_refused(self):
        self.assertEqual(U.run(["--status-path", self.status], env={}), 2)

    def test_seats_list_with_spaces_and_a_bad_code(self):
        self.assertEqual(U.run(self.args("--seats", "AG, BF-TRADER"), env={}), 0)
        self.assertEqual(sorted(json.load(open(self.status))["results"]), ["AG", "BF-TRADER"])
        self.assertEqual(U.run(self.args("--seats", "AG,bad seat"), env={}), 2)

    def test_status_dir_symlink_is_refused(self):
        real = os.path.join(self.d, "real")
        os.mkdir(real)
        link = os.path.join(self.d, "link")
        os.symlink(real, link)
        self.assertEqual(
            U.run(
                ["--cache-dir", self.cache, "--status-path", os.path.join(link, "s.json")], env={}
            ),
            1,
        )
        self.assertEqual(os.listdir(real), [])


if __name__ == "__main__":
    unittest.main()
