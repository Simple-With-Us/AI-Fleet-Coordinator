import json
import os
import stat
import tempfile
import time
import unittest

import refresh as R
import run as U


def fake_post(url, data, headers):
    if url == R.TOKEN_URL:
        return {"access_token": "tok-new", "token_type": "Bearer", "expires_in": 2591999,
                "scope": "read write app:assignable app:mentionable"}
    return {"data": {"viewer": {"name": "Bot"}}}


def fetch_ok(project, folder, env):
    assert project == "proj" and folder == "/linear"
    return {"LINEAR_AG_CLIENT_ID": "id-ag", "LINEAR_AG_CLIENT_SECRET": "sec-ag",
            "LINEAR_BF_TRADER_CLIENT_ID": "id-bf", "LINEAR_BF_TRADER_CLIENT_SECRET": "sec-bf"}


class RunTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cache = os.path.join(self.d, "cache")
        self.status = os.path.join(self.d, "state", "status.json")
        self.env = {U.PROJECT_ENV: "proj"}
        old = {"access_token": "old", "scope": "read write", "expires_at": time.time() + 1 * 86400}
        fresh = {"access_token": "fresh", "scope": "read write", "expires_at": time.time() + 25 * 86400}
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
        self.assertEqual(U.run(self.args("--apply"), env=self.env, post=fake_post, fetch=fetch_ok), 0)
        self.assertEqual(R.read_cached(self.cache, "AG")["access_token"], "tok-new")
        self.assertEqual(R.read_cached(self.cache, "BF-TRADER")["access_token"], "fresh")
        rep = json.load(open(self.status))
        self.assertEqual(rep["results"]["AG"], "refreshed")
        self.assertEqual(rep["results"]["BF-TRADER"], "kept")

    def test_apply_without_project_refuses_before_any_work(self):
        self.assertEqual(U.run(self.args("--apply"), env={}, post=fake_post, fetch=fetch_ok), 2)
        self.assertEqual(R.read_cached(self.cache, "AG")["access_token"], "old")
        self.assertIn("refused", json.load(open(self.status))["results"])

    def test_infisical_failure_reports_type_only(self):
        def bad(project, folder, env):
            raise RuntimeError("secret-value-in-message")
        code = U.run(self.args("--apply"), env=self.env, post=fake_post, fetch=bad)
        self.assertEqual(code, 2)
        text = open(self.status).read()
        self.assertIn("RuntimeError", text)
        self.assertNotIn("secret-value-in-message", text)

    def test_missing_pair_for_a_seat_is_a_failure_not_a_crash(self):
        def partial(project, folder, env):
            return {"LINEAR_BF_TRADER_CLIENT_ID": "x", "LINEAR_BF_TRADER_CLIENT_SECRET": "y"}
        code = U.run(self.args("--apply"), env=self.env, post=fake_post, fetch=partial)
        self.assertEqual(code, 1)
        self.assertTrue(json.load(open(self.status))["results"]["AG"].startswith("failed"))


if __name__ == "__main__":
    unittest.main()
