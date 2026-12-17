"""The bearer gate: every route except /healthz needs the hub token."""

import unittest

from . import support


TEST_TOKEN = "test-hub-token"


class BearerGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.h = support.HubHarness()
        self.addCleanup(self.h.stop)

    def test_healthz_stays_open(self) -> None:
        status, _, body = self.h.request("GET", "/healthz", headers={"Authorization": ""})
        self.assertEqual(status, 200)
        self.assertIn(b"ok", body)

    def test_missing_header_refuses(self) -> None:
        status, _, body = self.h.request("GET", "/v1/devices", headers={"Authorization": ""})
        self.assertEqual(status, 401)
        self.assertIn(b"unauthorized", body)

    def test_wrong_token_refuses(self) -> None:
        status, _, body = self.h.request(
            "GET", "/v1/devices", headers={"Authorization": "Bearer nope"}
        )
        self.assertEqual(status, 401)
        self.assertIn(b"unauthorized", body)

    def test_right_token_passes(self) -> None:
        status, _, _ = self.h.request(
            "GET",
            "/v1/devices",
            headers={"Authorization": f"Bearer {TEST_TOKEN}"},
        )
        self.assertEqual(status, 200)

    def test_writes_are_gated_too(self) -> None:
        status, _, _ = self.h.request(
            "POST",
            "/v1/devices",
            body=b"{}",
            headers={"Authorization": "", "Content-Type": "application/json"},
        )
        self.assertEqual(status, 401)


class ConfigRefusals(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = support.make_tmpdir()
        self.addCleanup(support.remove_tmpdir, self.tmpdir)

    def test_missing_token_refuses(self) -> None:
        from muster_hub import config

        env = support.base_env(self.tmpdir)
        del env["MUSTER_HUB_READ_TOKEN"]
        with self.assertRaises(config.ConfigError) as ctx:
            config.from_env(env)
        self.assertIn("MUSTER_HUB_READ_TOKEN", str(ctx.exception))

    def test_whitespace_token_refuses(self) -> None:
        from muster_hub import config

        env = support.base_env(self.tmpdir, **{"MUSTER_HUB_READ_TOKEN": "two tokens"})
        with self.assertRaises(config.ConfigError) as ctx:
            config.from_env(env)
        self.assertIn("MUSTER_HUB_READ_TOKEN", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
