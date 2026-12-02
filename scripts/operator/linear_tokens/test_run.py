import json
import os
import stat
import sys
import tempfile
import time
import unittest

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
    assert "LINEAR_AG_CLIENT_ID" in names and all(n.startswith("LINEAR_") for n in names)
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
        self.assertEqual(rep["results"], {"AG": "would refresh", "BF-TRADER": "kept"})
        self.assertNotIn("MA", rep["seats"])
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
