import json
import os
import stat
import tempfile
import time
import unittest
import urllib.parse

import refresh as R


def fake_post(
    scope="read write app:assignable app:mentionable", viewer="Bot", expires_in=2591999, fail=None
):
    calls = []

    def post(url, data, headers):
        calls.append(url)
        if fail:
            raise R.LinearTokenError("linear refused the request", status=fail)
        if url == R.TOKEN_URL:
            return {
                "access_token": "tok-" + str(len(calls)),
                "token_type": "Bearer",
                "expires_in": expires_in,
                "scope": scope,
            }
        return {"data": {"viewer": {"name": viewer}}}

    post.calls = calls
    return post


def loader(seat):
    return ("id-" + seat, "secret-" + seat)


class SeatScopeTests(unittest.TestCase):
    def test_duet_mints_its_own_least_scope_like_the_worker(self):
        seen = {}

        def post(url, data, headers):
            if url == R.TOKEN_URL:
                seen["scope"] = urllib.parse.parse_qs(data.decode())["scope"][0]
                return {
                    "access_token": "t",
                    "expires_in": 2591999,
                    "scope": "read write app:assignable",
                }
            return {"data": {"viewer": {"name": "Bot"}}}

        R.mint("DUET", loader, post)
        self.assertEqual(seen["scope"], "read,write,app:assignable")
        R.mint("BF-TRADER", loader, post)
        self.assertEqual(seen["scope"], "read,write,app:assignable")
        R.mint("ZC", loader, post)
        self.assertEqual(seen["scope"], R.SCOPE)


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_mint_requires_read_and_write(self):
        with self.assertRaises(R.LinearTokenError):
            R.mint("WISE", loader, fake_post(scope="read"))

    def test_mint_requires_credentials(self):
        with self.assertRaises(R.LinearTokenError):
            R.mint("WISE", lambda s: ("", ""), fake_post())

    def test_mint_requires_app_user(self):
        with self.assertRaises(R.LinearTokenError):
            R.mint("WISE", loader, fake_post(viewer=None))

    def test_seat_code_rejects_junk(self):
        for bad in ("", "../x", "a b", "WISE;rm"):
            with self.assertRaises(R.LinearTokenError):
                R.seat_code(bad)

    def test_refresh_writes_private_cache_and_counts(self):
        self.assertEqual(R.refresh_seat("wise", self.dir, loader, fake_post()), "refreshed")
        p = R.cache_path(self.dir, "WISE")
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.dir).st_mode), 0o700)
        rec = json.loads(p.read_text())
        self.assertEqual(rec["mint_count"], 1)
        self.assertEqual(rec["viewer"]["name"], "Bot")

    def test_fresh_token_is_kept_and_no_call_is_made(self):
        R.refresh_seat("WISE", self.dir, loader, fake_post())
        post = fake_post()
        self.assertEqual(R.refresh_seat("WISE", self.dir, loader, post), "kept")
        self.assertEqual(post.calls, [])

    def test_token_inside_margin_is_refreshed(self):
        R.refresh_seat("WISE", self.dir, loader, fake_post(expires_in=5 * 86400))
        self.assertEqual(R.refresh_seat("WISE", self.dir, loader, fake_post()), "refreshed")
        self.assertEqual(R.read_cached(self.dir, "WISE")["mint_count"], 2)

    def test_expired_token_is_refreshed(self):
        R.refresh_seat("WISE", self.dir, loader, fake_post())
        later = time.time() + 40 * 86400
        self.assertEqual(
            R.refresh_seat("WISE", self.dir, loader, fake_post(), now=later), "refreshed"
        )

    def test_failure_keeps_old_cache_and_hides_values(self):
        R.refresh_seat("WISE", self.dir, loader, fake_post(expires_in=5 * 86400))
        before = R.cache_path(self.dir, "WISE").read_text()
        out = R.refresh_seat("WISE", self.dir, loader, fake_post(fail=400))
        self.assertTrue(out.startswith("failed:"))
        self.assertNotIn("secret", out)
        self.assertNotIn("tok-", out)
        self.assertEqual(R.cache_path(self.dir, "WISE").read_text(), before)

    def test_loader_error_does_not_abort_the_batch_or_leak(self):
        def bad_loader(seat):
            if seat == "WISE":
                raise RuntimeError("secret-leak-attempt")
            return loader(seat)

        out = R.refresh_all(["WISE", "ECHO"], self.dir, bad_loader, fake_post())
        self.assertEqual(out["WISE"], "failed:RuntimeError")
        self.assertEqual(out["ECHO"], "refreshed")

    def test_ma_is_refreshed_with_its_own_grant_scope(self):
        seen = {}

        def post(url, data, headers):
            if url == R.TOKEN_URL:
                seen["scope"] = urllib.parse.parse_qs(data.decode())["scope"][0]
                return {
                    "access_token": "t",
                    "expires_in": 2591999,
                    "scope": "comments:create issues:create read write",
                }
            return {"data": {"viewer": {"name": "Bot"}}}

        self.assertEqual(R.refresh_seat("MA", self.dir, loader, post), "refreshed")
        self.assertEqual(seen["scope"], "comments:create,issues:create,read,write")

    def test_refresh_all_reports_names_only(self):
        out = R.refresh_all(["WISE", "ECHO", "MA"], self.dir, loader, fake_post())
        self.assertEqual(out, {"WISE": "refreshed", "ECHO": "refreshed", "MA": "refreshed"})

    def test_rag_ingest_seat_is_the_accepted_pair(self):
        self.assertEqual(R.RAG_INGEST_SEAT, "GB-ORACLE")

    def test_status_states(self):
        now = time.time()
        rec = lambda d, scope="read write": {
            "access_token": "t",
            "expires_at": now + d * 86400,
            "scope": scope,
            "viewer": {"name": "B"},
        }
        self.assertEqual(R.seat_status(rec(20), now)["state"], "ok")
        self.assertEqual(R.seat_status(rec(3), now)["state"], "near_expiry")
        self.assertEqual(R.seat_status(rec(-1), now)["state"], "expired")
        self.assertEqual(R.seat_status(rec(20, "read"), now)["state"], "no_write_scope")
        self.assertEqual(R.seat_status(None, now)["state"], "missing")

    def test_status_report_alerts_and_no_values(self):
        R.refresh_seat("WISE", self.dir, loader, fake_post())
        rep = R.status_report(["WISE", "GB-ORACLE", "MA"], self.dir)
        self.assertEqual(rep["alerts"], ["GB-ORACLE", "MA"])
        self.assertEqual(rep["rag_ingest_identity"], "missing")
        self.assertNotIn("tok-", json.dumps(rep))
        self.assertIn("MA", rep["seats"])


if __name__ == "__main__":
    unittest.main()
