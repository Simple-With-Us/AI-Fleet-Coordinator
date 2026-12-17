"""Configuration fail-closed behaviour."""

import os
import unittest

from muster_hub import config

from . import support


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = support.make_tmpdir()
        self.addCleanup(support.remove_tmpdir, self.tmpdir)

    def test_success_with_defaults(self) -> None:
        env = support.base_env(self.tmpdir)
        cfg = config.from_env(env)
        self.assertEqual(cfg.bind_host, "127.0.0.1")
        self.assertEqual(cfg.bind_port, 46700)
        self.assertEqual(cfg.db_path, env["MUSTER_HUB_DB"])
        self.assertEqual(cfg.max_body_bytes, config.DEFAULT_MAX_BODY_BYTES)
        self.assertEqual(cfg.wait_cap_seconds, 25.0)

    def test_missing_bind_refuses(self) -> None:
        env = support.base_env(self.tmpdir)
        del env["MUSTER_HUB_BIND"]
        with self.assertRaises(config.ConfigError) as ctx:
            config.from_env(env)
        self.assertIn("MUSTER_HUB_BIND", str(ctx.exception))

    def test_empty_bind_refuses(self) -> None:
        env = support.base_env(self.tmpdir, MUSTER_HUB_BIND="   ")
        with self.assertRaises(config.ConfigError) as ctx:
            config.from_env(env)
        self.assertIn("MUSTER_HUB_BIND", str(ctx.exception))

    def test_missing_db_refuses(self) -> None:
        env = support.base_env(self.tmpdir)
        del env["MUSTER_HUB_DB"]
        with self.assertRaises(config.ConfigError) as ctx:
            config.from_env(env)
        self.assertIn("MUSTER_HUB_DB", str(ctx.exception))

    def test_relative_db_refuses(self) -> None:
        env = support.base_env(self.tmpdir, MUSTER_HUB_DB="hub.sqlite3")
        with self.assertRaises(config.ConfigError):
            config.from_env(env)

    def test_memory_db_refuses(self) -> None:
        env = support.base_env(self.tmpdir, MUSTER_HUB_DB=":memory:")
        with self.assertRaises(config.ConfigError):
            config.from_env(env)

    def test_missing_parent_directory_refuses(self) -> None:
        env = support.base_env(
            self.tmpdir, MUSTER_HUB_DB=os.path.join(self.tmpdir, "nope", "hub.sqlite3")
        )
        with self.assertRaises(config.ConfigError):
            config.from_env(env)

    def test_db_only_env_skips_bind(self) -> None:
        env = support.base_env(self.tmpdir)
        del env["MUSTER_HUB_BIND"]
        del env["MUSTER_HUB_PORT"]
        cfg = config.from_env(env, need_bind=False)
        self.assertIsNone(cfg.bind_host)
        self.assertIsNone(cfg.bind_port)

    def test_bad_port_refuses(self) -> None:
        for bad in ("0", "70000", "-1", "abc"):
            env = support.base_env(self.tmpdir, MUSTER_HUB_PORT=bad)
            with self.assertRaises(config.ConfigError):
                config.from_env(env)

    def test_body_cap_bounds(self) -> None:
        env = support.base_env(self.tmpdir, MUSTER_HUB_MAX_BODY_BYTES="1024")
        self.assertEqual(config.from_env(env).max_body_bytes, 1024)
        for bad in ("0", "-5", str(config.MAX_BODY_BYTES_HARD_LIMIT + 1), "abc"):
            env = support.base_env(self.tmpdir, MUSTER_HUB_MAX_BODY_BYTES=bad)
            with self.assertRaises(config.ConfigError):
                config.from_env(env)

    def test_wait_cap_bounds(self) -> None:
        env = support.base_env(self.tmpdir, MUSTER_HUB_WAIT_CAP_SECONDS="1")
        self.assertEqual(config.from_env(env).wait_cap_seconds, 1.0)
        env = support.base_env(self.tmpdir, MUSTER_HUB_WAIT_CAP_SECONDS="25")
        self.assertEqual(config.from_env(env).wait_cap_seconds, 25.0)
        for bad in ("0", "-1", "25.5", "999", "abc"):
            env = support.base_env(self.tmpdir, MUSTER_HUB_WAIT_CAP_SECONDS=bad)
            with self.assertRaises(config.ConfigError):
                config.from_env(env)


if __name__ == "__main__":
    unittest.main()
