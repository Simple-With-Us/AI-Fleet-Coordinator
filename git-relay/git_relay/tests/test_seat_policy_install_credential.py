"""Wholesale install on a systemd-credential unit.

install() took only the EnvironmentFile input until the credential input
existed;  on a credential unit it now renders the repo policy, preserves
live-only static-token seats verbatim, refuses authority conflicts between
the file and a static-token row, and writes the credential backing file
through the same backup / atomic-write / restart / health-gate path.
Everything runs against a synthetic unit in a temp directory;  systemctl
and the health check are mocked, so nothing here touches a runtime.
"""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
RELAY = Path(__file__).resolve().parents[2]


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, DEPLOY / file)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


sp = _load("deploy_seat_policy", "seat_policy.py")

POLICY = {
    "profiles": {
        "fleet": {
            "actions": ["open_pr"],
            "mint_permissions": {"metadata": "read"},
            "repos": ["Simple-With-Us/AI-Fleet-Coordinator"],
        }
    },
    "seats": [
        {"identity": "CLAUDE", "app_slug": "swu-claude", "profile": "fleet"},
    ],
}

STATIC_ROW = {
    "actions": ["service_read"],
    "app_slug": "swu-operator",
    "auth": "token",
    "mint_permissions": {"metadata": "read"},
    "repos": ["Simple-With-Us/AI-Fleet-Coordinator"],
    "token": "fixture-token",
}


class InstallCredential(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.policy = root / "seat-policy.json"
        self.policy.write_text(json.dumps(POLICY))
        self.config = root / "config.env"
        self.config.write_text("GIT_RELAY_SEATS_CREDENTIAL=seat-policy\n")
        self.backing = root / "seats-credential.json"
        self.backing.write_text(json.dumps({"swu-operator": STATIC_ROW}) + "\n")
        os.chmod(self.backing, 0o600)
        self.unit = sp.Unit(
            name="git-relay.service",
            relay=str(RELAY),
            config=str(self.config),
            apps_token="x",
            environment={"GIT_RELAY_HOST": "127.0.0.1", "GIT_RELAY_PORT": "8471"},
            user="git-relay",
            dynamic_user=True,
            seat_credential=str(self.backing),
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _args(self, **kw):
        base = dict(
            policy=str(self.policy),
            apply=False,
            expect=None,
            allow_remove=False,
            wait=1,
        )
        base.update(kw)
        return SimpleNamespace(**base)

    def _expected_final(self):
        return {**sp.render(POLICY), "swu-operator": STATIC_ROW}

    def test_dry_run_preserves_static_token_seat_and_drops_nothing(self):
        with redirect_stdout(StringIO()) as out:
            rc = sp.install(self._args(), self.unit)
        self.assertEqual(rc, 0)
        lines = out.getvalue().splitlines()
        self.assertFalse(any(line.startswith("removed") for line in lines), lines)
        self.assertTrue(any("swu-operator" in line for line in lines), lines)
        # The backing file is untouched on a dry run.
        self.assertEqual(json.loads(self.backing.read_text()), {"swu-operator": STATIC_ROW})

    def test_static_token_clash_with_file_row_refused(self):
        policy = dict(
            POLICY,
            seats=[
                *POLICY["seats"],
                {"identity": "OPERATOR", "app_slug": "swu-operator", "profile": "fleet"},
            ],
        )
        self.policy.write_text(json.dumps(policy))
        with redirect_stdout(StringIO()) as out:
            rc = sp.install(self._args(), self.unit)
        self.assertEqual(rc, 2)
        self.assertIn("swu-operator", out.getvalue())
        self.assertEqual(json.loads(self.backing.read_text()), {"swu-operator": STATIC_ROW})

    def test_nothing_to_do_when_backing_already_matches(self):
        self.backing.write_text(json.dumps(self._expected_final()) + "\n")
        with redirect_stdout(StringIO()) as out:
            rc = sp.install(self._args(), self.unit)
        self.assertEqual(rc, 0)
        self.assertIn("nothing to do", out.getvalue())

    def test_apply_writes_backing_file_and_keeps_static_row(self):
        final = self._expected_final()
        with (
            mock.patch.object(sp.subprocess, "run") as run,
            mock.patch.object(sp, "_healthy", return_value=True),
            redirect_stdout(StringIO()) as out,
        ):
            run.return_value = SimpleNamespace(returncode=0)
            rc = sp.install(
                self._args(apply=True, expect=sp.digest(final)), self.unit
            )
        self.assertEqual(rc, 0, out.getvalue())
        self.assertEqual(json.loads(self.backing.read_text()), final)
        self.assertEqual(json.loads(self.backing.read_text())["swu-operator"], STATIC_ROW)
        # Owner/mode preservation and a backup next to the backing file.
        self.assertEqual(stat_mode(self.backing), 0o600)
        backups = list(Path(self.tmp.name).glob("seats-credential.json.backup-seat-policy-*"))
        self.assertEqual(len(backups), 1)

    def test_apply_refuses_a_stale_expect_digest(self):
        with redirect_stdout(StringIO()) as out:
            rc = sp.install(self._args(apply=True, expect="not-the-digest"), self.unit)
        self.assertEqual(rc, 2)
        self.assertIn("--expect", out.getvalue())
        self.assertEqual(json.loads(self.backing.read_text()), {"swu-operator": STATIC_ROW})


def stat_mode(path):
    return os.stat(path).st_mode & 0o777


if __name__ == "__main__":
    unittest.main()
