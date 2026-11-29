"""Offline only. The owner-wide repository-list token: metadata read, exact grant, never cached."""

import re
import unittest

from git_relay.app_tokens import AppTokenError, AppTokenMinter

REPO = "Simple-With-Us/AI-Fleet-Coordinator"
INSTALL_POST = re.compile(r"/app/installations/(\d+)/[a-z_]+")


class Source:
    def secrets(self, names):
        return {n: "5380164" if n.endswith("_ID") else "mock-private-material" for n in names}


class OwnerWideMetadataTests(unittest.TestCase):
    def build(self, granted):
        calls, revoked = [], []

        def api(method, path, bearer, payload=None):
            calls.append((method, path, payload))
            if path == "/app":
                return {"id": 5380164}
            if path.endswith("/installation"):
                return {"id": 7, "suspended_at": None, "account": {"login": "Simple-With-Us"}}
            if method == "POST" and INSTALL_POST.fullmatch(path):
                return {
                    "token": "mock-owner-result",
                    "expires_at": "2099-01-01T00:00:00Z",
                    "permissions": granted,
                }
            if method == "DELETE":
                revoked.append(path)
                return {}
            raise AssertionError("unexpected endpoint")

        minter = AppTokenMinter(Source(), api, signer=lambda *a: "mock-jwt", clock=lambda: 100)
        minter.revoke_installation_token = lambda token: revoked.append(token) or True
        return minter, calls, revoked

    def test_mints_metadata_read_without_a_repository_list(self):
        minter, calls, _ = self.build({"metadata": "read"})
        token, expiry = minter.token_for_owner_metadata("swu-wise", REPO)
        self.assertEqual(token, "mock-owner-result")
        post = [c for c in calls if c[0] == "POST"][0]
        self.assertEqual(post[2], {"permissions": {"metadata": "read"}})
        self.assertGreater(expiry, 100)

    def test_an_over_grant_is_revoked_and_refused(self):
        minter, _, revoked = self.build({"metadata": "read", "contents": "write"})
        with self.assertRaises(AppTokenError):
            minter.token_for_owner_metadata("swu-wise", REPO)
        self.assertEqual(revoked, ["mock-owner-result"])

    def test_it_is_not_cached(self):
        minter, calls, _ = self.build({"metadata": "read"})
        minter.token_for_owner_metadata("swu-wise", REPO)
        minter.token_for_owner_metadata("swu-wise", REPO)
        self.assertEqual(len([c for c in calls if c[0] == "POST"]), 2)


if __name__ == "__main__":
    unittest.main()
