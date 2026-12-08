"""Tests for fleet-ops-control.py:  the allowlist, the ssh gate, the plans and the audit.

Nothing here runs launchctl, systemctl, fleet-secrets, docker or Coolify.  Control runners are
fake; credential tests use only a loopback provider and the actual isolated canonical worker.
The bounded status reader also runs small Python children and a stand-in `docker` script.

  python3 scripts/test_fleet_ops_control.py
"""

import contextlib
import datetime
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from fleet_knobs.tests._fake import ScopedReadAPI

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = importlib.util.spec_from_file_location("foc", os.path.join(HERE, "fleet-ops-control.py"))
foc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(foc)

UUID = "abc123def456"
TOKEN = "tok-" + "z" * 40
NOW = 1_800_000_000.0
# US Central time as a POSIX rule, and a summer epoch (2026-07-15T12:00:00Z, 7:00 AM CDT); with NOW,
# which is in January (CST), both offsets from UTC are tried.
CENTRAL_TZ = "CST6CDT,M3.2.0,M11.1.0"
JULY_NOON_UTC = 1_784_116_800


def stamp(epoch):
    return datetime.datetime.fromtimestamp(epoch, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


CONFIG = {
    "schemaVersion": 1,
    "mac": {
        "agents": [
            {"label": "com.jay.fleet-tools-doctor", "actions": ["start", "stop", "restart"]},
            {"label": "com.jay.only-start", "actions": ["start"]},
        ],
        "pm2Apps": [
            {"name": "shellular", "actions": ["start", "stop", "restart"]},
            {"name": "only-start-app", "actions": ["start"]},
        ],
    },
    "server": {
        "units": [
            {
                "unit": "fleet-server-status.timer",
                "scope": "user",
                "actions": ["start", "stop", "restart"],
            },
            {"unit": "fleet-cli-git-update.timer", "scope": "system", "actions": ["restart"]},
        ],
        "updates": [
            {"name": "fleet-cli", "unit": "fleet-cli-git-update.service", "scope": "system"}
        ],
        "coolify": {"redeploy": True},
    },
}


def update_state(**changes):
    state = {
        "LoadState": "loaded",
        "ActiveState": "inactive",
        "SubState": "dead",
        "Job": "",
        "Type": "oneshot",
        "InvocationID": "a" * 32,
        "Result": "success",
        "ExecMainCode": "1",
        "ExecMainStatus": "0",
        "ExecMainStartTimestampMonotonic": "100",
        "ExecMainExitTimestampMonotonic": "110",
    }
    state.update(changes)
    return "".join(f"{key}={value}\n" for key, value in state.items()).encode()


class FakeRunner:
    """Records every argv;  answers `launchctl print` with `loaded` and the rest with `status`."""

    def __init__(
        self,
        loaded=True,
        status=0,
        secret=TOKEN,
        log_bytes=b"line one\nline two\n",
        jlist=None,
        launchd_output=b"\tstate = running\n\tpid = 42\n",
    ):
        self.calls = []
        self.loaded = loaded
        self.status = status
        self.secret = secret
        self.log_bytes = log_bytes
        self.jlist = jlist
        self.launchd_output = launchd_output
        self.max_bytes_seen = []

    def __call__(
        self,
        argv,
        timeout=None,
        env=None,
        want_stdout=False,
        max_bytes=None,
        combine_stderr=False,
    ):
        assert isinstance(argv, list) and all(isinstance(a, str) for a in argv)
        self.calls.append((list(argv), dict(env or {})))
        self.max_bytes_seen.append(max_bytes)
        if "show" in argv and "fleet-cli-git-update.service" in argv:
            return 0, update_state()
        if argv[1:2] == ["print"]:
            return (0 if self.loaded else 113), (self.launchd_output if want_stdout else b"")
        if argv[-1:] == ["jlist"]:
            return self.status, (self.jlist if want_stdout and self.jlist is not None else b"")
        if "journalctl" in argv[0]:
            return self.status, (self.log_bytes if want_stdout else b"")
        return self.status, b""


class Base(unittest.TestCase):
    fake_credential_read = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # Resolve the temp home: on macOS the default temp root is under /var, a symlink to
        # /private/var, and the production audit-capture walk opens each component with
        # O_NOFOLLOW, so an unresolved home is refused before any update-status logic runs.
        # The resolved path is the same directory; symlinks a test plants below it are still
        # refused exactly as in production.
        self.home = Path(self.tmp.name).resolve()
        self.config_path = self.home / "fleet-ops-control.json"
        self.config_path.write_text(json.dumps(CONFIG))
        self.state = self.home / ".local" / "state" / "fleet-tools"
        self.state.mkdir(parents=True, mode=0o700)
        for directory in (self.home / ".local", self.home / ".local/state"):
            directory.chmod(0o700)
        self.http_calls = []
        self.http_methods = []
        self.http_body = ""
        # Every test gets the shared client faked:  no test reaches Infisical.
        self.client = FakeInfisical()
        patcher = mock.patch.object(foc, "_load_infisical_reader", return_value=self.client)
        patcher.start()
        self.addCleanup(patcher.stop)
        # The linux update tests fake systemctl/sudo through the runner, but update_command
        # first checks the pinned executables on the real filesystem, and /usr/bin/systemctl
        # does not exist on macOS.  Present exactly those two pinned paths as executable
        # files (every other path keeps the real answer) so the fake runner is reached; the
        # production check itself is untouched, and the missing/non-executable refusal tests
        # override this fake for one pinned path at a time.
        pinned = {foc.UPDATE_SYSTEMCTL, foc.SUDO}
        real_isfile = os.path.isfile
        real_access = os.access

        def fake_isfile(path):
            return True if str(path) in pinned else real_isfile(path)

        def fake_access(path, mode, *args, **kwargs):
            return True if str(path) in pinned else real_access(path, mode, *args, **kwargs)

        for patcher in (
            mock.patch.object(foc.os.path, "isfile", side_effect=fake_isfile),
            mock.patch.object(foc.os, "access", side_effect=fake_access),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def http(self, url, headers, method="GET"):
        self.http_calls.append((url, dict(headers)))
        self.http_methods.append(method)
        return self.http_status, self.http_body

    def http_post(self, url, headers, body=None, timeout=None):
        self.http_calls.append((url, dict(headers)))
        self.http_methods.append("POST")
        return self.http_status, self.http_body

    def ctx(self, platform="linux", runner=None, environ=None, http_status=200, http_body=""):
        self.runner = runner or FakeRunner()
        self.http_status = http_status
        self.http_body = http_body
        return foc.Context(
            platform=platform,
            uid=os.getuid(),
            home=self.home,
            environ=environ or {"PATH": "/usr/bin:/bin", "SECRET_THING": "x" * 20},
            runner=self.runner,
            http=self.http,
            http_post=self.http_post,
            now=lambda: NOW,
            config_path=self.config_path,
            pm2_node="/fake/bin/node",
            pm2_script="/fake/lib/pm2",
            sleep=lambda _: None,
        )

    def run_main(self, argv, ctx):
        out = io.StringIO()

        def fixture_token(_ctx):
            value = getattr(_ctx.runner, "secret", TOKEN)
            if not value:
                raise foc.Failed(
                    "the Coolify token is missing: set FLEET_OPS_CONTROL_INFISICAL_TOKEN "
                    "in the process environment or in $HOME/.config/fleet-tools/ops-control.env"
                )
            return value

        # Pure control-flow tests retain their explicit synthetic credential seam.  The
        # CredentialTests subclass disables it and crosses the actual provider/worker path.
        isolated = (
            mock.patch.object(foc, "read_coolify_token", side_effect=fixture_token)
            if self.fake_credential_read
            else contextlib.nullcontext()
        )
        with isolated:
            code = foc.main(argv, ctx=ctx, out=out)
        text = out.getvalue()
        return code, (json.loads(text) if text.startswith("{") else text)

    def audit_rows(self):
        path = self.state / "ops-audit.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def write_status(self, rows, age=60, mode=0o600, tool="fleet-server-status"):
        path = self.state / "server-status.json"
        path.write_text(
            json.dumps(
                {"schemaVersion": 1, "tool": tool, "generatedAt": stamp(NOW - age), "coolify": rows}
            )
        )
        os.chmod(path, mode)
        return path


class AllowlistTests(Base):
    def test_repo_allowlist_is_valid_and_covers_every_plist(self):
        config = foc.load_config()
        plists = Path(HERE, "launchd").glob("*.plist")
        for plist in plists:
            text = plist.read_text()
            label = (
                text.split("<key>Label</key>", 1)[1]
                .split("<string>", 1)[1]
                .split("</string>", 1)[0]
            ).strip()
            self.assertIn(label, config["agents"], plist.name)
        self.assertIn("com.jay.fleet-worker-health", config["agents"])
        self.assertIn("com.jay.fleet-mac-services", config["agents"])
        self.assertEqual(config["units"]["fleet-server-status.timer"]["scope"], "user")
        self.assertEqual(config["updates"]["fleet-cli"]["unit"], "fleet-cli-git-update.service")
        self.assertTrue(config["redeploy"])

    def test_the_allowlist_names_the_runtime_sync_job(self):
        config = foc.load_config()
        self.assertEqual(
            config["agents"]["com.jay.simple-tools-runtime-sync"], ("start", "stop", "restart")
        )

    def test_the_repo_allowlist_plans_the_runtime_sync_job(self):
        for label, expected in (("com.jay.simple-tools-runtime-sync", (0, "planned")),):
            with self.subTest(label=label):
                context = self.ctx("darwin")
                context.config_path = foc.CONFIG_PATH
                code, answer = self.run_main(["mac", "restart", label, "--plan", "--json"], context)
                self.assertEqual((code, answer["result"]), expected)
                if expected[1] == "planned":
                    self.assertEqual(
                        answer["commands"],
                        [[foc.LAUNCHCTL, "kickstart", "-k", f"gui/{os.getuid()}/{label}"]],
                    )
                self.assertEqual(self.audit_rows(), [])

    def test_malformed_entries_refuse_the_whole_file(self):
        bad_docs = [
            {"schemaVersion": 2},
            {
                "schemaVersion": 1,
                "mac": {"agents": [{"label": "com.jay.x; rm -rf /", "actions": ["start"]}]},
            },
            {
                "schemaVersion": 1,
                "mac": {"agents": [{"label": "com.jay.x", "actions": ["delete"]}]},
            },
            {"schemaVersion": 1, "mac": {"agents": [{"label": "com.jay.x", "actions": []}]}},
            {
                "schemaVersion": 1,
                "server": {
                    "units": [{"unit": "../etc.service", "scope": "user", "actions": ["start"]}]
                },
            },
            {
                "schemaVersion": 1,
                "server": {"units": [{"unit": "x.mount", "scope": "user", "actions": ["start"]}]},
            },
            {
                "schemaVersion": 1,
                "server": {
                    "units": [{"unit": "x@y.service", "scope": "user", "actions": ["start"]}]
                },
            },
            {
                "schemaVersion": 1,
                "server": {"units": [{"unit": "x.service", "scope": "root", "actions": ["start"]}]},
            },
            {
                "schemaVersion": 1,
                "server": {"updates": [{"name": "x", "unit": "x.timer", "scope": "system"}]},
            },
            {"schemaVersion": 1, "server": {"coolify": {"redeploy": "yes"}}},
            {
                "schemaVersion": 1,
                "mac": {"agents": [{"label": "com.jay.x\n", "actions": ["start"]}]},
            },
            {
                "schemaVersion": 1,
                "server": {
                    "units": [{"unit": "x.service\n", "scope": "user", "actions": ["start"]}]
                },
            },
            {
                "schemaVersion": 1,
                "server": {"updates": [{"name": "x\n", "unit": "x.service", "scope": "system"}]},
            },
        ]
        for doc in bad_docs:
            with self.assertRaises(foc.Refused, msg=json.dumps(doc)):
                foc.validate_config(doc)


class AllowlistListShapeTests(Base):
    """Each list of the allowlist must be a list.  A number, a flag, a string or an object in its
    place is a refused file, never a traceback that takes every verb down with it."""

    LISTS = (
        ("mac", "agents"),
        ("mac", "pm2Apps"),
        ("server", "units"),
        ("server", "watch"),
        ("server", "updates"),
    )
    NOT_LISTS = (5, -1, True, 5.5, "docker.service", {"unit": "docker.service"})
    # Python's truth rule, as every `or` default of the loader reads it and as Muster's reader does.
    EMPTY = (None, 0, 0.0, False, "", {}, [])

    @staticmethod
    def document(section, key, value):
        return {"schemaVersion": 1, section: {key: value}}

    def test_a_list_given_as_anything_else_is_a_refusal_naming_the_list(self):
        for section, key in self.LISTS:
            for value in self.NOT_LISTS:
                with self.subTest(key=key, value=value), self.assertRaises(foc.Refused) as caught:
                    foc.validate_config(self.document(section, key, value))
                self.assertIn(f"{section}.{key} is not a list", str(caught.exception))

    def test_an_absent_or_empty_list_is_an_empty_list(self):
        empty = {"agents": {}, "pm2": {}, "units": {}, "watch": {}, "updates": {}}
        parsed = foc.validate_config({"schemaVersion": 1})
        self.assertEqual({name: parsed[name] for name in empty}, empty)
        for section, key in self.LISTS:
            for value in self.EMPTY:
                with self.subTest(key=key, value=value):
                    parsed = foc.validate_config(self.document(section, key, value))
                    self.assertEqual({name: parsed[name] for name in empty}, empty)
        parsed = foc.validate_config({"schemaVersion": 1, "mac": {}, "server": {}})
        self.assertEqual({name: parsed[name] for name in empty}, empty)

    def test_a_list_that_is_a_list_of_entries_still_loads(self):
        foc.validate_config(
            {
                "schemaVersion": 1,
                "mac": {
                    "agents": [{"label": "com.jay.x", "actions": ["stop"]}],
                    "pm2Apps": [{"name": "x-app", "actions": ["stop"]}],
                },
                "server": {
                    "units": [{"unit": "a.timer", "scope": "user", "actions": ["stop"]}],
                    "watch": [{"unit": "docker.service", "scope": "system"}],
                    "updates": [{"name": "x", "unit": "x.service", "scope": "system"}],
                },
            }
        )

    def test_through_the_helper_a_bad_list_is_a_json_refusal_for_every_verb(self):
        for section, key in self.LISTS:
            for value in self.NOT_LISTS:
                document = json.loads(json.dumps(CONFIG))
                document.setdefault(section, {})[key] = value
                self.config_path.write_text(json.dumps(document))
                for argv in (
                    ["server", "restart", "fleet-server-status.timer", "--plan", "--json"],
                    ["server", "unit-status", "fleet-server-status.timer", "--plan", "--json"],
                    ["server", "logs", "fleet-server-status.timer", "--plan", "--json"],
                ):
                    with self.subTest(key=key, value=value, verb=argv[1]):
                        code, answer = self.run_main(argv, self.ctx())
                        self.assertEqual((code, answer["result"]), (2, "refused"))
                        self.assertIn("is not a list", answer["detail"])
                        self.assertEqual(self.runner.calls, [])
        # The same over the forced command, which prints JSON and no traceback.
        document = json.loads(json.dumps(CONFIG))
        document["server"]["watch"] = 5
        self.config_path.write_text(json.dumps(document))
        context = self.ctx(
            environ={
                "PATH": "/usr/bin:/bin",
                "SSH_ORIGINAL_COMMAND": "server restart fleet-server-status.timer --plan --json",
            }
        )
        code, answer = self.run_main(["--from-ssh"], context)
        self.assertEqual((code, answer["result"]), (2, "refused"))
        self.assertIn("server.watch is not a list", answer["detail"])


class AllowlistNotesTests(Base):
    """The owner copy an entry may carry (`role`, `stopConsequence`), `logsUnit` and the `watch` list."""

    # The Mac agents that carry owner copy, as the repo allowlist words it.  The notes runner
    # and the RAG mirror have no role: neither word the allowlist uses (`reporting`, `updater`)
    # describes them.
    MAC_NOTES = {
        "com.jay.code-main-keeper": (
            "updater",
            "Stopping this stops the Mac keeping ~/Code caught up with origin/main, so the Code clones fall behind until it starts again.",
        ),
        "com.jay.fleet-rag-mirror": (
            None,
            "Stopping this stops the Mac push of skill and memory files, so the server nightly "
            "keeps the last mirror.",
        ),
        "com.jay.fleet-bearer-status": (
            "reporting",
            "Stopping this stops the bearer status report and its alarms, so Muster's Bearers panel goes out of date and then reads as not known.",
        ),
        "com.jay.fleet-api-health": (
            "reporting",
            "Stopping this stops the ST and CT health report, so Muster's API health rows go out "
            "of date and then read as not known.",
        ),
        "com.jay.fleet-mac-services": (
            "reporting",
            "Stopping this stops the Mac's agent report, so Muster's Services panel goes out of "
            "date and the Mac's jobs read as not known.",
        ),
        "com.jay.fleet-tools-doctor": (
            "reporting",
            "Stopping this stops the fleet tools report, so Muster's Fleet Tools rows go out of "
            "date and then read as not known.",
        ),
        "com.jay.fleet-worker-health": (
            "reporting",
            "Stopping this stops the worker health report, so Muster's worker card goes out of "
            "date.",
        ),
        "com.jay.simple-tools-runtime-sync": (
            "updater",
            "Stopping this stops the Mac's fleet tools updating from main, and the Operator "
            "listener is no longer restarted when its code changes.",
        ),
        "com.jay.operator-notes-runner": (
            None,
            "Stopping this stops the Mac answering Apple Notes requests from the server and "
            "cloud seats, and they wait in the Operator's queue for up to 24 hours.",
        ),
    }
    BAD_ROLES = ("boss", "", "Reporting", "reporting ", "reporting\n", 7, None, True, ["reporting"])
    BAD_CONSEQUENCES = (
        "",
        " leading space",
        "trailing space ",
        "x" * 201,
        "two\nlines",
        "Stopping this stops it.\n",
        "\nStopping this stops it.",
        "tab\there",
        "café",
        "no\u00a0break",
        "bell\x07",
        "del\x7f",
        7,
        None,
        True,
        ["Stopping this stops it."],
    )

    @staticmethod
    def document(kind, **extra):
        if kind == "agents":
            row = {"label": "com.jay.x", "actions": ["stop"]}
            return {"schemaVersion": 1, "mac": {"agents": [dict(row, **extra)]}}
        if kind == "pm2Apps":
            row = {"name": "x-app", "actions": ["stop"]}
            return {"schemaVersion": 1, "mac": {"pm2Apps": [dict(row, **extra)]}}
        row = {"unit": "x.timer", "scope": "user", "actions": ["stop"]}
        return {"schemaVersion": 1, "server": {"units": [dict(row, **extra)]}}

    def raw_agents(self):
        document = json.loads(Path(HERE, "fleet-ops-control.json").read_text())
        return {row["label"]: row for row in document["mac"]["agents"]}

    def test_the_mac_agents_carry_their_owner_copy_and_keep_every_action(self):
        agents = self.raw_agents()
        config = foc.load_config()
        for label, (role, text) in self.MAC_NOTES.items():
            with self.subTest(label=label):
                row = agents[label]
                self.assertEqual(row.get("role"), role)
                if role is None:
                    self.assertNotIn("role", row)
                self.assertEqual(row["stopConsequence"], text)
                self.assertEqual(row["actions"], ["start", "stop", "restart"])
                self.assertEqual(config["agents"][label], ("start", "stop", "restart"))
                # One sentence of owner copy, within the length the collector carries.
                self.assertTrue(text.startswith("Stopping this "))
                self.assertEqual(text.count("."), 1, text)
                self.assertTrue(text.endswith("."))
                self.assertLessEqual(len(text), 200)
                self.assertTrue(text.isascii())

    def test_only_those_mac_agents_carry_owner_copy_and_no_agent_lost_an_action(self):
        agents = self.raw_agents()
        carrying = {label for label, row in agents.items() if "stopConsequence" in row}
        self.assertEqual(carrying, set(self.MAC_NOTES))
        for label, row in agents.items():
            self.assertEqual(row["actions"], ["start", "stop", "restart"], label)
            self.assertLessEqual(set(row), {"label", "actions", "role", "stopConsequence"}, label)

    def test_the_roles_the_repo_allowlist_uses_are_words_the_validator_knows(self):
        document = json.loads(Path(HERE, "fleet-ops-control.json").read_text())
        rows = document["mac"]["agents"] + document["mac"]["pm2Apps"] + document["server"]["units"]
        used = {row["role"] for row in rows if "role" in row}
        self.assertEqual(used, {"reporting", "updater"})
        self.assertEqual(set(foc.UNIT_ROLES), used)

    def test_the_collectors_role_words_and_length_limit_are_the_helpers(self):
        # The collector (fleet-server-status.py) carries these two values for the report;
        # the helper checks the same file, so the two must not drift apart.
        spec = importlib.util.spec_from_file_location(
            "collector", os.path.join(HERE, "fleet-server-status.py")
        )
        collector = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(collector)
        self.assertEqual(tuple(collector.UNIT_ROLES), foc.UNIT_ROLES)
        self.assertEqual(collector.STOP_CONSEQUENCE_LIMIT, 200)

    def test_good_owner_copy_is_accepted_on_every_kind_of_entry(self):
        for kind in ("agents", "pm2Apps", "units"):
            for role in foc.UNIT_ROLES:
                with self.subTest(kind=kind, role=role):
                    foc.validate_config(self.document(kind, role=role))
            for text in ("x", "x" * 200, "Stopping this stops it.", 'It\'s "a" (b), c; d: e/f'):
                with self.subTest(kind=kind, text=text):
                    foc.validate_config(self.document(kind, stopConsequence=text))
            foc.validate_config(self.document(kind, role="updater", stopConsequence="Stops it."))

    def test_a_bad_role_refuses_the_whole_file_on_every_kind_of_entry(self):
        for kind in ("agents", "pm2Apps", "units"):
            for role in self.BAD_ROLES:
                with self.subTest(kind=kind, role=role), self.assertRaises(foc.Refused) as caught:
                    foc.validate_config(self.document(kind, role=role))
                self.assertIn("role", str(caught.exception))

    def test_a_bad_stop_consequence_refuses_the_whole_file_on_every_kind_of_entry(self):
        for kind in ("agents", "pm2Apps", "units"):
            for text in self.BAD_CONSEQUENCES:
                with self.subTest(kind=kind, text=text), self.assertRaises(foc.Refused) as caught:
                    foc.validate_config(self.document(kind, stopConsequence=text))
                self.assertIn("stopConsequence", str(caught.exception))

    def test_a_bad_note_on_one_mac_agent_leaves_no_label_usable(self):
        document = json.loads(Path(HERE, "fleet-ops-control.json").read_text())
        document["mac"]["agents"][0]["stopConsequence"] = "x" * 201
        self.config_path.write_text(json.dumps(document))
        ctx = self.ctx("darwin")
        code, answer = self.run_main(
            ["mac", "restart", "com.jay.fleet-tools-doctor", "--plan", "--json"], ctx
        )
        self.assertEqual((code, answer["result"]), (2, "refused"))
        self.assertEqual(self.runner.calls, [])

    def test_the_length_limit_is_exactly_200_characters(self):
        foc.validate_config(self.document("agents", stopConsequence="a" * 200))
        with self.assertRaises(foc.Refused):
            foc.validate_config(self.document("agents", stopConsequence="a" * 201))
        with self.assertRaises(foc.Refused):
            foc.validate_config(self.document("agents", stopConsequence="a" * 199 + " "))

    def test_the_notes_are_not_kept_in_what_the_helper_acts_on(self):
        config = foc.validate_config(
            self.document("agents", role="reporting", stopConsequence="Stopping this stops it.")
        )
        self.assertEqual(config["agents"], {"com.jay.x": ("stop",)})


class ServerVerbTests(Base):
    def test_plan_prints_argv_and_runs_nothing(self):
        code, ans = self.run_main(
            ["server", "restart", "fleet-server-status.timer", "--plan", "--json"], self.ctx()
        )
        self.assertEqual(code, 0)
        self.assertEqual(ans["result"], "planned")
        self.assertEqual(ans["commands"][0][1:], ["--user", "restart", "fleet-server-status.timer"])
        self.assertEqual(set(ans), {"ok", "verb", "target", "commands", "result", "detail"})
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.audit_rows(), [])

    def test_yes_runs_the_argv_with_a_trimmed_env_and_audits(self):
        code, ans = self.run_main(
            ["server", "stop", "fleet-server-status.timer", "--yes", "--json"], self.ctx()
        )
        self.assertEqual((code, ans["result"]), (0, "done"))
        ((argv, env),) = self.runner.calls
        self.assertEqual(argv[1:], ["--user", "stop", "fleet-server-status.timer"])
        self.assertNotIn("SECRET_THING", env)
        rows = self.audit_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            {k: rows[0][k] for k in ("host", "verb", "target", "result")},
            {
                "host": "server",
                "verb": "server stop",
                "target": "fleet-server-status.timer",
                "result": "done",
            },
        )
        mode = stat.S_IMODE(os.stat(self.state / "ops-audit.jsonl").st_mode)
        self.assertEqual(mode, 0o600)

    def test_system_scope_has_no_user_flag(self):
        code, ans = self.run_main(
            ["server", "restart", "fleet-cli-git-update.timer", "--plan", "--json"], self.ctx()
        )
        self.assertEqual(code, 0)
        self.assertEqual(ans["commands"][0][1:], ["restart", "fleet-cli-git-update.timer"])

    def test_refuses_without_plan_or_yes(self):
        code, ans = self.run_main(
            ["server", "start", "fleet-server-status.timer", "--json"], self.ctx()
        )
        self.assertEqual((code, ans["result"]), (2, "refused"))
        self.assertEqual(self.runner.calls, [])

    def test_refuses_unknown_unit_and_disallowed_action(self):
        for argv in (
            ["server", "start", "sshd.service", "--yes", "--json"],
            ["server", "stop", "fleet-cli-git-update.timer", "--yes", "--json"],
            ["server", "start", "../../x.service", "--yes", "--json"],
            ["server", "kill", "fleet-server-status.timer", "--yes", "--json"],
            ["server", "start", "fleet-server-status.timer\n", "--yes", "--json"],
            ["server", "update", "fleet-cli\n", "--yes", "--json"],
        ):
            code, ans = self.run_main(argv, self.ctx())
            self.assertEqual((code, ans["result"]), (2, "refused"), argv)
            self.assertEqual(self.runner.calls, [], argv)

    def test_failed_command_is_failed_and_carries_no_output(self):
        code, ans = self.run_main(
            ["server", "start", "fleet-server-status.timer", "--yes", "--json"],
            self.ctx(runner=FakeRunner(status=5)),
        )
        self.assertEqual((code, ans["result"]), (1, "failed"))
        self.assertEqual(ans["detail"], "systemctl start exited 5")
        self.assertEqual(self.audit_rows()[0]["result"], "failed")

    def test_update_starts_the_update_unit(self):
        code, ans = self.run_main(["server", "update", "fleet-cli", "--yes", "--json"], self.ctx())
        self.assertEqual(code, 0)
        argv = next(
            argv for argv, _ in self.runner.calls if "--no-block" in argv and "-l" not in argv
        )
        self.assertEqual(argv[-3:], ["start", "--no-block", "fleet-cli-git-update.service"])
        self.assertEqual(ans["result"], "submitted")
        self.assertFalse(ans["verified"])
        code, _ = self.run_main(["server", "update", "everything", "--yes", "--json"], self.ctx())
        self.assertEqual(code, 2)

    def test_server_verbs_refused_on_the_mac(self):
        code, ans = self.run_main(
            ["server", "start", "fleet-server-status.timer", "--plan", "--json"], self.ctx("darwin")
        )
        self.assertEqual(code, 2)

    def test_human_output(self):
        code, text = self.run_main(
            ["server", "start", "fleet-server-status.timer", "--plan"], self.ctx()
        )
        self.assertEqual(code, 0)
        self.assertTrue(text.startswith("planned: server start"))


class UpdateReceiptTests(Base):
    def update(self, states=None, submit=(0, b""), permission=0, uid=None):
        sequence = list(states or [update_state()])
        self.update_calls = []

        def runner(argv, **kwargs):
            self.update_calls.append((argv, kwargs))
            if "show" in argv:
                return 0, sequence.pop(0) if len(sequence) > 1 else sequence[0]
            if argv[:4] == [foc.SUDO, "-n", "-l", "--"]:
                return permission, b""
            return submit

        ctx = self.ctx(runner=runner)
        # Default to the real non-root uid: a hardcoded server uid (1001) is not the owner of
        # the test's audit file on a Mac (501), so the production audit writer would refuse
        # its own row.  Any non-zero uid exercises the sudo route; root is passed explicitly.
        ctx.uid = uid if uid is not None else (1001 if ctx.uid == 0 else ctx.uid)
        return self.run_main(["server", "update", "fleet-cli", "--yes", "--json"], ctx)

    def test_old_success_is_never_completion(self):
        code, answer = self.update()
        self.assertEqual((code, answer["result"], answer["verified"]), (0, "submitted", False))
        self.assertNotIn("invocationID", answer)
        audit = self.audit_rows()[0]
        self.assertEqual(audit["route"], "sudo-system-update")
        self.assertFalse(audit["verified"])
        self.assertEqual(audit["baselineStartMonotonic"], 100)

    def test_new_success_is_verified(self):
        old = update_state()
        new = update_state(
            InvocationID="b" * 32,
            ExecMainStartTimestampMonotonic="200",
            ExecMainExitTimestampMonotonic="210",
        )
        code, answer = self.update([old, old, new])
        self.assertEqual((code, answer["result"], answer["verified"]), (0, "done", True))
        self.assertEqual(answer["invocationID"], "b" * 32)
        self.assertEqual(answer["executionState"], "completed")
        audit = self.audit_rows()[0]
        self.assertEqual(audit["invocationID"], "b" * 32)
        self.assertTrue(audit["verified"])

    def test_new_invocation_with_old_process_times_is_not_completion(self):
        code, answer = self.update(
            [update_state(), update_state(), update_state(InvocationID="b" * 32)]
        )
        self.assertEqual((code, answer["result"]), (0, "submitted"))
        self.assertEqual(answer["baselineStartMonotonic"], 100)
        original_id = answer["invocationID"]

        def status_runner(argv, **kwargs):
            self.assertIn("show", argv)
            return 0, update_state(InvocationID=original_id)

        later, later_code = foc.update_status(
            self.ctx(runner=status_runner),
            foc.validate_config(CONFIG),
            "fleet-cli." + original_id + "." + str(answer["baselineStartMonotonic"]),
            "plan",
        )
        self.assertEqual((later_code, later["result"], later["verified"]), (0, "submitted", False))
        self.assertEqual(later["baselineStartMonotonic"], answer["baselineStartMonotonic"])

    def test_busy_update_is_refused_without_submission(self):
        for changes in ({"ActiveState": "activating"}, {"Job": "7"}):
            code, answer = self.update([update_state(**changes)])
            self.assertEqual((code, answer["errorCode"]), (2, "update_busy"))
            self.assertTrue(all("show" in argv for argv, _ in self.update_calls))

    def test_busy_recheck_refuses_race_after_plan(self):
        code, answer = self.update([update_state(), update_state(ActiveState="activating")])
        self.assertEqual((code, answer["errorCode"]), (2, "update_busy"))
        self.assertFalse(
            any("--no-block" in argv and "-l" not in argv for argv, _ in self.update_calls)
        )

    def test_missing_unit_is_refused_without_sudo(self):
        code, answer = self.update([b"LoadState=not-found\n"])
        self.assertEqual((code, answer["errorCode"]), (2, "unit_unavailable"))
        self.assertEqual(len(self.update_calls), 1)

    def test_missing_authorization_is_refused_without_submission(self):
        code, answer = self.update(permission=1)
        self.assertEqual((code, answer["errorCode"]), (2, "authorization_unavailable"))
        self.assertEqual(len(self.update_calls), 2)

    def test_execution_rechecks_permission_and_refuses_revocation(self):
        count = 0

        def runner(argv, **kwargs):
            nonlocal count
            if "show" in argv:
                return 0, update_state()
            if "-l" in argv:
                count += 1
                return (0 if count == 1 else 1), b""
            self.fail("no mutation is allowed after permission revocation")

        code, answer = self.run_main(
            ["server", "update", "fleet-cli", "--yes", "--json"],
            self.ctx(runner=runner),
        )
        self.assertEqual((code, answer["errorCode"], count), (2, "authorization_unavailable", 2))

    def test_sudo_wraps_only_exact_systemctl_argv(self):
        self.update()
        commands = [argv for argv, _ in self.update_calls if "--no-block" in argv]
        self.assertEqual(
            commands,
            [
                [
                    foc.SUDO,
                    "-n",
                    "-l",
                    "--",
                    foc._systemctl(),
                    "start",
                    "--no-block",
                    "fleet-cli-git-update.service",
                ],
                [
                    foc.SUDO,
                    "-n",
                    "-l",
                    "--",
                    foc._systemctl(),
                    "start",
                    "--no-block",
                    "fleet-cli-git-update.service",
                ],
                [
                    foc.SUDO,
                    "-n",
                    foc._systemctl(),
                    "start",
                    "--no-block",
                    "fleet-cli-git-update.service",
                ],
            ],
        )

    def test_config_cannot_select_another_privileged_update(self):
        for name, unit in (
            ("other", "fleet-cli-git-update.service"),
            ("fleet-cli", "sshd.service"),
        ):
            ctx = self.ctx()
            with self.assertRaises(foc.Refused) as raised:
                foc.update_command(ctx, name, {"scope": "system", "unit": unit})
            self.assertEqual(raised.exception.error_code, "update_route_unavailable")
            self.assertEqual(self.runner.calls, [])

    def test_other_system_controls_never_gain_sudo_fallback(self):
        ctx = self.ctx()
        config = foc.validate_config(CONFIG)
        commands, _ = foc.server_unit_commands(ctx, config, "restart", "fleet-cli-git-update.timer")
        self.assertEqual(commands, [[foc._systemctl(), "restart", "fleet-cli-git-update.timer"]])
        self.assertEqual(self.runner.calls, [])

    def test_privileged_executable_is_not_selected_from_candidates(self):
        with mock.patch.object(foc, "_systemctl", return_value="/untrusted/systemctl"):
            command = foc.update_command(
                self.ctx(), "fleet-cli", {"scope": "system", "unit": foc.FLEET_CLI_UPDATE_UNIT}
            )
        self.assertEqual(
            command,
            [
                foc.SUDO,
                "-n",
                "/usr/bin/systemctl",
                "start",
                "--no-block",
                foc.FLEET_CLI_UPDATE_UNIT,
            ],
        )

    def test_missing_pinned_executables_refuse_before_sudo_query(self):
        for missing, expected in (
            (foc.UPDATE_SYSTEMCTL, "update_executable_unavailable"),
            (foc.SUDO, "authorization_unavailable"),
        ):
            ctx = self.ctx()
            with mock.patch.object(foc.os.path, "isfile", side_effect=lambda path: path != missing):
                with self.assertRaises(foc.Refused) as raised:
                    foc.update_command(
                        ctx, "fleet-cli", {"scope": "system", "unit": foc.FLEET_CLI_UPDATE_UNIT}
                    )
            self.assertEqual(raised.exception.error_code, expected)
            self.assertEqual(self.runner.calls, [])

    def test_non_executable_pinned_executables_refuse_before_sudo_query(self):
        for missing, expected in (
            (foc.UPDATE_SYSTEMCTL, "update_executable_unavailable"),
            (foc.SUDO, "authorization_unavailable"),
        ):
            ctx = self.ctx()
            with (
                mock.patch.object(
                    foc.os, "access", side_effect=lambda path, *args, **kwargs: str(path) != missing
                ),
                self.assertRaises(foc.Refused) as raised,
            ):
                foc.update_command(
                    ctx, "fleet-cli", {"scope": "system", "unit": foc.FLEET_CLI_UPDATE_UNIT}
                )
            self.assertEqual(raised.exception.error_code, expected)
            self.assertEqual(self.runner.calls, [])

    def test_invalid_probe_cannot_verify_completion(self):
        code, answer = self.update([update_state(), update_state(), b"LoadState=loaded\n"])
        self.assertEqual((code, answer["result"], answer["verified"]), (0, "submitted", False))

    def test_plan_checks_permission_without_mutation(self):
        code, answer = self.run_main(
            ["server", "update", "fleet-cli", "--plan", "--json"],
            self.ctx(),
        )
        self.assertEqual((code, answer["result"]), (0, "planned"))
        self.assertEqual(answer["commands"][0][:3], [foc.SUDO, "-n", "/usr/bin/systemctl"])
        self.assertFalse(
            any("--no-block" in argv and "-l" not in argv for argv, _ in self.runner.calls)
        )
        self.assertEqual(self.audit_rows(), [])

    def test_root_uses_direct_systemctl(self):
        with mock.patch.object(foc, "audit", return_value=True) as audit:
            self.update(uid=0)
        self.assertFalse(any(argv[0] == foc.SUDO for argv, _ in self.update_calls))
        self.assertEqual(audit.call_args.kwargs["route"], "root-system-update")

    def test_private_stderr_is_classified_and_never_returned(self):
        marker = b"Access denied SECRET_HOST_AND_TOKEN"
        code, answer = self.update(submit=(1, marker))
        self.assertEqual((code, answer["errorCode"]), (1, "authorization_unavailable"))
        self.assertNotIn("SECRET", json.dumps(answer))
        self.assertNotIn("SECRET", (self.state / "ops-audit.jsonl").read_text())

    def test_submission_timeout_and_missing_executable_have_fixed_codes(self):
        for status, expected in (
            (124, "update_submit_timeout"),
            (127, "update_executable_unavailable"),
        ):
            code, answer = self.update(submit=(status, b"private detail"))
            self.assertEqual((code, answer["errorCode"]), (1, expected))

    def test_new_failed_invocation_is_reported(self):
        old = update_state()
        failed = update_state(
            InvocationID="b" * 32, ActiveState="failed", Result="exit-code", ExecMainStatus="1"
        )
        code, answer = self.update([old, old, failed])
        self.assertEqual((code, answer["result"], answer["verified"]), (1, "failed", True))
        self.assertEqual(answer["errorCode"], "update_invocation_failed")

    def test_running_invocation_remains_submitted(self):
        old = update_state()
        code, answer = self.update(
            [old, old, update_state(InvocationID="b" * 32, ActiveState="activating")]
        )
        self.assertEqual((code, answer["result"], answer["verified"]), (0, "submitted", False))

    def test_replaced_invocation_is_not_credited(self):
        old = update_state()
        running = update_state(InvocationID="b" * 32, ActiveState="activating")
        replaced = update_state(
            InvocationID="c" * 32,
            ExecMainStartTimestampMonotonic="200",
            ExecMainExitTimestampMonotonic="210",
        )
        code, answer = self.update([old, old, running, replaced])
        self.assertEqual((code, answer["result"], answer["verified"]), (0, "submitted", False))
        self.assertNotIn("invocationID", answer)
        self.assertEqual(answer["executionState"], "expired")
        self.assertEqual(answer["errorCode"], "invocation_replaced")

    def test_verification_has_a_monotonic_deadline(self):
        clock = [0.0]
        waits = []

        def runner(argv, **kwargs):
            if "show" in argv:
                clock[0] += kwargs["timeout"]
                return 0, update_state()
            return 0, b""

        def sleep(seconds):
            waits.append(seconds)
            clock[0] += seconds

        ctx = self.ctx(runner=runner)
        ctx.monotonic = lambda: clock[0]
        ctx.sleep = sleep
        code, answer = self.run_main(["server", "update", "fleet-cli", "--yes", "--json"], ctx)
        self.assertEqual((code, answer["result"]), (0, "submitted"))
        # Two pre-submission probes consume six seconds; observation has its own 12s bound.
        self.assertLessEqual(clock[0], 2 * foc.UPDATE_PROBE_TIMEOUT + foc.UPDATE_VERIFY_SECONDS)
        self.assertTrue(waits)

    def test_update_longer_than_old_window_can_complete(self):
        clock = [0.0]
        probes = [0]

        def runner(argv, **kwargs):
            if "show" not in argv:
                return 0, b""
            probes[0] += 1
            if probes[0] <= 2:
                return 0, update_state()
            return 0, update_state(
                InvocationID="b" * 32,
                ActiveState="inactive" if clock[0] >= 5 else "activating",
                ExecMainStartTimestampMonotonic="200",
                ExecMainExitTimestampMonotonic="210",
            )

        ctx = self.ctx(runner=runner)
        ctx.monotonic = lambda: clock[0]
        ctx.sleep = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
        code, answer = self.run_main(["server", "update", "fleet-cli", "--yes", "--json"], ctx)
        self.assertEqual((code, answer["result"], answer["verified"]), (0, "done", True))
        self.assertGreater(clock[0], 3.5)


class UpdateStatusTests(Base):
    def status(self, state=None, target=None, mode="--plan", config=None, capture=True):
        if config is not None:
            self.config_path.write_text(json.dumps(config))
        self.status_calls = []
        if capture:
            self.write_capture()

        def runner(argv, **kwargs):
            self.status_calls.append(argv)
            self.assertNotIn(foc.SUDO, argv)
            self.assertIn("show", argv)
            return 0, state or update_state(
                InvocationID="b" * 32,
                ExecMainStartTimestampMonotonic="200",
                ExecMainExitTimestampMonotonic="210",
            )

        return self.run_main(
            [
                "server",
                "update-status",
                target or ("fleet-cli." + "b" * 32 + ".100"),
                mode,
                "--json",
            ],
            self.ctx(runner=runner),
        )

    def write_capture(self, **changes):
        row = {
            "host": "server",
            "verb": "server update",
            "target": "fleet-cli",
            "route": "sudo-system-update",
            "result": "submitted",
            "invocationID": "b" * 32,
            "baselineStartMonotonic": 100,
            "verified": False,
        }
        row.update(changes)
        self.capture_text = json.dumps(row) + "\n"
        path = self.state / "ops-audit.jsonl"
        path.write_text(self.capture_text)
        path.chmod(0o600)

    def test_exact_captured_success_is_read_only(self):
        code, answer = self.status()
        self.assertEqual((code, answer["result"], answer["verified"]), (0, "done", True))
        self.assertEqual(answer["invocationID"], "b" * 32)
        self.assertEqual((self.state / "ops-audit.jsonl").read_text(), self.capture_text)
        self.assertEqual(len(self.status_calls), 1)

    def test_running_invocation_remains_submitted(self):
        code, answer = self.status(update_state(InvocationID="b" * 32, ActiveState="activating"))
        self.assertEqual((code, answer["result"], answer["verified"]), (0, "submitted", False))

    def test_failed_invocation_reports_verified_failure(self):
        code, answer = self.status(
            update_state(InvocationID="b" * 32, ActiveState="failed", Result="exit-code")
        )
        self.assertEqual((code, answer["result"], answer["verified"]), (1, "failed", True))

    def test_old_or_replaced_success_never_verifies_requested_id(self):
        for other in ("a" * 32, "c" * 32, ""):
            code, answer = self.status(update_state(InvocationID=other))
            self.assertEqual((code, answer["result"], answer["verified"]), (0, "submitted", False))
            self.assertEqual(answer["invocationID"], "b" * 32)
            self.assertEqual(answer["errorCode"], "invocation_not_current")
            self.assertEqual(answer["executionState"], "expired")

    def test_no_captured_or_malformed_id_refused_before_probe(self):
        for target in (
            "fleet-cli",
            "fleet-cli.",
            "fleet-cli." + "B" * 32 + ".0",
            "other." + "b" * 32 + ".0",
            "fleet-cli." + "b" * 32 + ".extra",
            "fleet-cli." + "b" * 32,
            "fleet-cli." + "b" * 32 + ".00",
            "fleet-cli." + "b" * 32 + ".-1",
            "fleet-cli." + "b" * 32 + ".18446744073709551616",
        ):
            code, answer = self.status(target=target)
            self.assertEqual((code, answer["errorCode"]), (2, "invocation_id_invalid"))
            self.assertEqual(self.status_calls, [])

    def test_yes_is_refused_without_mutation_or_audit(self):
        code, answer = self.status(mode="--yes")
        self.assertEqual((code, answer["errorCode"]), (2, "read_only_required"))
        self.assertEqual(self.status_calls, [])
        self.assertEqual((self.state / "ops-audit.jsonl").read_text(), self.capture_text)

    def test_config_cannot_retarget_the_status_unit(self):
        config = json.loads(json.dumps(CONFIG))
        config["server"]["updates"][0]["unit"] = "sshd.service"
        code, answer = self.status(config=config)
        self.assertEqual((code, answer["errorCode"]), (2, "update_route_unavailable"))
        self.assertEqual(self.status_calls, [])

    def test_ssh_gate_accepts_typed_read_only_receipt(self):
        words = foc.parse_ssh_command(
            "server update-status fleet-cli." + "b" * 32 + ".0 --plan --json"
        )
        self.assertEqual(words[1], "update-status")

    def test_invalid_process_status_cannot_verify(self):
        code, answer = self.status(update_state(InvocationID="b" * 32, ExecMainCode="0"))
        self.assertEqual((code, answer["result"], answer["verified"]), (0, "submitted", False))

    def test_recheck_preserves_the_captured_freshness_baseline(self):
        current = update_state(InvocationID="b" * 32)
        for baseline, expected in (
            ("100", "submitted"),
            ("110", "refused"),
            ("99", "refused"),
            ("0", "refused"),
        ):
            code, answer = self.status(current, target="fleet-cli." + "b" * 32 + "." + baseline)
            self.assertEqual(answer["result"], expected)
            if expected == "refused":
                self.assertEqual((code, answer["errorCode"]), (2, "receipt_context_mismatch"))
                self.assertEqual(self.status_calls, [])
            else:
                self.assertEqual((code, answer["baselineStartMonotonic"]), (0, 100))

    def test_missing_or_rotated_context_cannot_verify_current_success(self):
        code, answer = self.status(capture=False)
        self.assertEqual((code, answer["errorCode"]), (2, "receipt_context_unavailable"))
        self.assertEqual(self.status_calls, [])
        self.write_capture(invocationID="a" * 32)
        code, answer = self.status(capture=False)
        self.assertEqual((code, answer["errorCode"]), (2, "receipt_context_unavailable"))

    def test_capture_rows_require_exact_action_target_route_and_integer(self):
        for changes in (
            {"host": "mac"},
            {"verb": "server restart"},
            {"target": "other"},
            {"route": "other"},
            {"baselineStartMonotonic": True},
            {"baselineStartMonotonic": "100"},
            {"baselineStartMonotonic": -1},
        ):
            self.write_capture(**changes)
            code, answer = self.status(capture=False)
            self.assertEqual((code, answer["errorCode"]), (2, "receipt_context_unavailable"))
            self.assertEqual(self.status_calls, [])

    def test_symlink_and_nonprivate_audit_are_refused(self):
        self.write_capture()
        path = self.state / "ops-audit.jsonl"
        path.chmod(0o644)
        code, answer = self.status(capture=False)
        self.assertEqual((code, answer["errorCode"]), (2, "receipt_context_unavailable"))
        path.chmod(0o600)
        other = self.state / "capture.jsonl"
        path.rename(other)
        path.symlink_to(other)
        code, answer = self.status(capture=False)
        self.assertEqual((code, answer["errorCode"]), (2, "receipt_context_unavailable"))
        self.assertEqual(self.status_calls, [])

    def test_symlink_audit_parent_is_refused(self):
        self.write_capture()
        renamed = self.state.with_name("saved-fleet-tools")
        self.state.rename(renamed)
        self.state.symlink_to(renamed, target_is_directory=True)
        code, answer = self.status(capture=False)
        self.assertEqual((code, answer["errorCode"]), (2, "receipt_context_unavailable"))

    def test_foreign_owner_and_writable_directory_are_refused(self):
        self.write_capture()
        ctx = self.ctx()
        ctx.uid = os.getuid() + 123
        with self.assertRaises(foc.Refused):
            foc.captured_update_baseline(ctx, "b" * 32)
        self.state.chmod(0o777)
        code, answer = self.status(capture=False)
        self.assertEqual((code, answer["errorCode"]), (2, "receipt_context_unavailable"))

    def test_old_context_outside_bounded_tail_is_unavailable(self):
        self.write_capture()
        with (self.state / "ops-audit.jsonl").open("a") as stream:
            stream.write("x" * (foc.AUDIT_CONTEXT_MAX_BYTES + 1) + "\n")
        code, answer = self.status(capture=False)
        self.assertEqual((code, answer["errorCode"]), (2, "receipt_context_unavailable"))

    def test_recent_context_is_read_from_large_audit_tail(self):
        self.write_capture()
        (self.state / "ops-audit.jsonl").write_text(
            "x" * (foc.AUDIT_CONTEXT_MAX_BYTES + 1) + "\n" + self.capture_text,
        )
        code, answer = self.status(capture=False)
        self.assertEqual((code, answer["result"]), (0, "done"))

    def test_short_reads_still_recover_the_complete_capture(self):
        self.write_capture()
        original_read = os.read
        reads = []

        def short_read(fd, size):
            reads.append(size)
            return original_read(fd, min(size, 7))

        with mock.patch.object(foc.os, "read", side_effect=short_read):
            code, answer = self.status(capture=False)
        self.assertEqual((code, answer["result"]), (0, "done"))
        self.assertGreater(len(reads), 1)

    def test_close_error_preserves_outcome_and_attempts_every_descriptor(self):
        original_open, original_close = os.open, os.close
        for capture, expected in ((True, "done"), (False, "refused")):
            if capture:
                self.write_capture()
            else:
                (self.state / "ops-audit.jsonl").unlink()
            opened, closed = [], []

            def record_open(*args, **kwargs):
                fd = original_open(*args, **kwargs)
                opened.append(fd)
                return fd

            def flaky_close(fd):
                closed.append(fd)
                original_close(fd)
                if len(closed) == 1:
                    raise OSError("simulated close failure")

            with (
                mock.patch.object(foc.os, "open", side_effect=record_open),
                mock.patch.object(foc.os, "close", side_effect=flaky_close),
            ):
                code, answer = self.status(capture=False)
            self.assertEqual(answer["result"], expected)
            if not capture:
                self.assertEqual((code, answer["errorCode"]), (2, "receipt_context_unavailable"))
            self.assertEqual(closed, list(reversed(opened)))
            self.assertGreater(len(closed), 1)


class WatchListTests(Base):
    """The allowlist's `watch` list: read by `server unit-status`, validated, granted nothing."""

    def test_the_watch_list_is_read_and_grants_nothing(self):
        document = {
            "schemaVersion": 1,
            "server": {
                "units": [{"unit": "a.timer", "scope": "user", "actions": ["stop"]}],
                "watch": [
                    {"unit": "docker.service", "scope": "system"},
                    {"unit": "w.timer", "scope": "user", "actions": ["stop"], "role": "boss"},
                    {"unit": "docker.service", "scope": "system"},
                    {"unit": "a.timer", "scope": "user"},
                ],
            },
        }
        config = foc.validate_config(document)
        self.assertEqual(
            config["watch"], {"docker.service": {"scope": "system"}, "w.timer": {"scope": "user"}}
        )
        self.assertEqual(set(config["units"]), {"a.timer"})
        self.assertEqual(foc.validate_config({"schemaVersion": 1})["watch"], {})

    def test_a_malformed_watch_entry_refuses_the_whole_file(self):
        base = {"unit": "docker.service", "scope": "system"}
        for watch in (
            "docker.service",
            {"docker.service": "system"},
            ["docker.service"],
            [None],
            [{"scope": "system"}],
            [{"unit": 7, "scope": "system"}],
            [{"unit": "docker.service"}],
            [dict(base, scope="root")],
            [dict(base, scope=None)],
            [dict(base, unit="docker")],
            [dict(base, unit="--now")],
            [dict(base, unit="docker.service\n")],
            [dict(base, unit="x@y.service")],
            [dict(base, unit="x.mount")],
            [base, dict(base, scope="user")],
        ):
            with self.subTest(watch=watch), self.assertRaises(foc.Refused):
                foc.validate_config({"schemaVersion": 1, "server": {"watch": watch}})

    def test_a_watched_name_in_two_scopes_across_the_lists_refuses_the_file(self):
        document = {
            "schemaVersion": 1,
            "server": {
                "units": [{"unit": "a.timer", "scope": "user", "actions": ["stop"]}],
                "watch": [{"unit": "a.timer", "scope": "system"}],
            },
        }
        with self.assertRaises(foc.Refused):
            foc.validate_config(document)


class ShowRunner:
    """A fake `systemctl show`: answers every call with `status` and `out`, and records the calls."""

    def __init__(self, out=b"", status=0):
        self.out = out
        self.status = status
        self.calls = []

    def __call__(
        self,
        argv,
        timeout=None,
        env=None,
        want_stdout=False,
        max_bytes=None,
        combine_stderr=False,
    ):
        assert isinstance(argv, list) and all(isinstance(a, str) for a in argv)
        assert "sudo" not in " ".join(argv)
        self.calls.append(
            {
                "argv": list(argv),
                "timeout": timeout,
                "env": dict(env or {}),
                "want_stdout": want_stdout,
                "max_bytes": max_bytes,
            }
        )
        return self.status, (self.out if want_stdout else b"")


def show_text(*lines):
    return "".join(line + "\n" for line in lines).encode()


# What `systemctl show --timestamp=unix` printed on the server, in the order systemd printed it
# (not the order the properties were asked for): a timer, a service that ran, a service that is
# running and has never exited, and a timer that fires by a monotonic clock and so has no
# realtime elapse.
TIMER_SHOW = show_text(
    "LoadState=loaded",
    "ActiveState=active",
    "SubState=waiting",
    "NextElapseUSecRealtime=@1794127500",
    "LastTriggerUSec=@1794126600",
    "Result=success",
)
SERVICE_SHOW = show_text(
    "LoadState=loaded",
    "ActiveState=inactive",
    "SubState=dead",
    "Result=success",
    "ExecMainExitTimestamp=@1794126615",
)
RUNNING_SHOW = show_text(
    "LoadState=loaded",
    "ActiveState=active",
    "SubState=running",
    "Result=success",
    "ExecMainExitTimestamp=",
)
MONOTONIC_TIMER_SHOW = show_text(
    "LoadState=loaded",
    "ActiveState=active",
    "SubState=waiting",
    "NextElapseUSecRealtime=",
    "LastTriggerUSec=@1794099048",
    "Result=success",
)
# A timer that has not fired since systemd loaded it: both times are empty.
NEVER_FIRED_TIMER_SHOW = show_text(
    "LoadState=loaded",
    "ActiveState=active",
    "SubState=waiting",
    "NextElapseUSecRealtime=",
    "LastTriggerUSec=",
    "Result=success",
)


class UnitStatusTests(Base):
    """`server unit-status UNIT --plan`: a read of one listed unit's state."""

    TIMER_ARGV = [
        "--user",
        "show",
        "--timestamp=unix",
        "--property=LoadState,ActiveState,SubState,Result,NextElapseUSecRealtime,LastTriggerUSec",
        "fleet-server-status.timer",
    ]

    def setUp(self):
        super().setUp()
        # The server's own zone is US Central, and a runner's may be UTC, so the zone is pinned so that a
        # time converted in local time instead of UTC is wrong here whatever the machine's zone is.
        # The POSIX rule is America/Chicago (CST, and CDT from the second Sunday of March to the
        # first of November) and needs no zone database on the runner.
        previous = os.environ.get("TZ")
        os.environ["TZ"] = CENTRAL_TZ
        time.tzset()
        self.addCleanup(self.restore_zone, previous)
        self.assertEqual(time.strftime("%Z", time.localtime(NOW)), "CST")
        self.assertEqual(time.strftime("%Z", time.localtime(JULY_NOON_UTC)), "CDT")
        config = json.loads(json.dumps(CONFIG))
        config["server"]["watch"] = [
            {"unit": "docker.service", "scope": "system"},
            {"unit": "code-main-sync.timer", "scope": "system"},
            {"unit": "user-watched.service", "scope": "user"},
        ]
        self.config_path.write_text(json.dumps(config))

    @staticmethod
    def restore_zone(previous):
        if previous is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous
        time.tzset()

    def read(self, unit, out=b"", status=0, mode="--plan", platform="linux", environ=None):
        runner = ShowRunner(out, status)
        context = self.ctx(platform=platform, runner=runner, environ=environ)
        code, answer = self.run_main(["server", "unit-status", unit, mode, "--json"], context)
        return code, answer, runner

    def assert_refused_with(self, unit, out, code_word, status=0):
        code, answer, _ = self.read(unit, out, status)
        self.assertEqual((code, answer["result"], answer["ok"]), (2, "refused", False), out)
        self.assertEqual(answer["errorCode"], code_word, out)
        # The answer is the envelope and a fixed sentence: none of the output reaches it.
        self.assertEqual(
            set(answer), {"ok", "verb", "target", "commands", "result", "detail", "errorCode"}
        )
        self.assertEqual(answer["commands"], [])
        self.assertEqual(self.audit_rows(), [])
        return answer

    def test_a_user_timer_is_read_in_the_user_manager_with_one_fixed_argv(self):
        code, answer, runner = self.read("fleet-server-status.timer", TIMER_SHOW)
        self.assertEqual(code, 0)
        (call,) = runner.calls
        self.assertTrue(call["argv"][0].endswith("systemctl"))
        self.assertEqual(call["argv"][1:], self.TIMER_ARGV)
        self.assertEqual(
            answer,
            {
                "ok": True,
                "verb": "server unit-status",
                "target": "fleet-server-status.timer",
                "commands": [],
                "result": "planned",
                "detail": "read-only status of a listed unit",
                "unit": "fleet-server-status.timer",
                "scope": "user",
                "activeState": "active",
                "subState": "waiting",
                "unitResult": "success",
                "lastExitAt": None,
                "nextElapseAt": "2026-11-08T08:45:00Z",
                "lastTriggerAt": "2026-11-08T08:30:00Z",
                "checkedAt": "2027-01-15T08:00:00Z",
            },
        )

    def test_a_system_timer_has_no_user_flag_and_a_monotonic_timer_has_no_next_elapse(self):
        code, answer, runner = self.read("fleet-cli-git-update.timer", MONOTONIC_TIMER_SHOW)
        self.assertEqual(code, 0)
        (call,) = runner.calls
        self.assertEqual(call["argv"][1], "show")
        self.assertNotIn("--user", call["argv"])
        self.assertEqual((answer["scope"], answer["nextElapseAt"]), ("system", None))
        self.assertIn("nextElapseAt", answer)
        # It has no next realtime elapse but did fire: the last trigger is the live one.
        self.assertEqual(answer["lastTriggerAt"], "2026-11-08T00:50:48Z")

    def test_a_timer_that_has_not_fired_has_both_times_null_and_both_keys(self):
        code, answer, _ = self.read("code-main-sync.timer", NEVER_FIRED_TIMER_SHOW)
        self.assertEqual(code, 0)
        self.assertEqual((answer["nextElapseAt"], answer["lastTriggerAt"]), (None, None))
        self.assertIn("lastTriggerAt", answer)
        self.assertIn("nextElapseAt", answer)

    def test_a_timer_is_asked_for_its_last_trigger_and_a_service_never_is(self):
        code, answer, runner = self.read("fleet-server-status.timer", TIMER_SHOW)
        self.assertEqual((code, answer["lastTriggerAt"]), (0, "2026-11-08T08:30:00Z"))
        self.assertIn("LastTriggerUSec", runner.calls[0]["argv"][-2])
        code, answer, runner = self.read("docker.service", SERVICE_SHOW)
        self.assertNotIn("lastTriggerAt", answer)
        self.assertNotIn("LastTriggerUSec", " ".join(runner.calls[0]["argv"]))
        code, answer, runner = self.read("docker.service", RUNNING_SHOW)
        self.assertNotIn("lastTriggerAt", answer)
        # The key is the timer's alone, whatever the scope, and sits with nextElapseAt.
        for unit, out in (
            ("fleet-server-status.timer", TIMER_SHOW),
            ("fleet-cli-git-update.timer", MONOTONIC_TIMER_SHOW),
            ("code-main-sync.timer", NEVER_FIRED_TIMER_SHOW),
        ):
            code, answer, _ = self.read(unit, out)
            self.assertEqual(code, 0)
            self.assertIn("lastTriggerAt", answer)
            self.assertEqual("lastTriggerAt" in answer, "nextElapseAt" in answer)

    def test_a_service_is_asked_for_a_last_exit_and_never_for_a_next_elapse(self):
        code, answer, runner = self.read("docker.service", SERVICE_SHOW)
        self.assertEqual(code, 0)
        (call,) = runner.calls
        self.assertEqual(
            call["argv"][1:],
            [
                "show",
                "--timestamp=unix",
                "--property=LoadState,ActiveState,SubState,Result,ExecMainExitTimestamp",
                "docker.service",
            ],
        )
        self.assertEqual(
            (answer["activeState"], answer["subState"], answer["unitResult"]),
            ("inactive", "dead", "success"),
        )
        self.assertEqual(answer["lastExitAt"], "2026-11-08T08:30:15Z")
        self.assertNotIn("nextElapseAt", answer)
        self.assertNotIn("lastTriggerAt", answer)

    def test_a_timer_has_no_main_process_so_its_last_exit_is_always_null(self):
        # systemd prints no ExecMainExitTimestamp for a timer, and the reader does not ask for one.
        code, answer, runner = self.read("fleet-server-status.timer", TIMER_SHOW)
        self.assertEqual((code, answer["lastExitAt"]), (0, None))
        self.assertIn("lastExitAt", answer)
        self.assertNotIn("ExecMainExitTimestamp", " ".join(runner.calls[0]["argv"]))

    def test_the_scope_comes_from_the_entry_and_a_user_watch_is_read_with_user(self):
        for unit, scope, user in (
            ("fleet-server-status.timer", "user", True),
            ("fleet-cli-git-update.timer", "system", False),
            ("code-main-sync.timer", "system", False),
            ("user-watched.service", "user", True),
            ("docker.service", "system", False),
        ):
            with self.subTest(unit=unit):
                out = TIMER_SHOW if unit.endswith(".timer") else SERVICE_SHOW
                code, answer, runner = self.read(unit, out)
                self.assertEqual((code, answer["scope"], answer["unit"]), (0, scope, unit))
                self.assertEqual("--user" in runner.calls[0]["argv"], user)

    def test_a_watched_unit_is_read_and_granted_nothing(self):
        code, _, _ = self.read("docker.service", RUNNING_SHOW)
        self.assertEqual(code, 0)
        for verb in ("start", "stop", "restart", "logs"):
            code, answer = self.run_main(
                ["server", verb, "docker.service", "--plan", "--json"], self.ctx()
            )
            self.assertEqual((code, answer["result"]), (2, "refused"), verb)
            self.assertEqual(self.runner.calls, [], verb)

    def test_a_unit_in_both_lists_is_read_in_the_scope_of_its_units_entry(self):
        config = json.loads(self.config_path.read_text())
        config["server"]["watch"].append({"unit": "fleet-server-status.timer", "scope": "user"})
        self.config_path.write_text(json.dumps(config))
        code, answer, _ = self.read("fleet-server-status.timer", TIMER_SHOW)
        self.assertEqual((code, answer["scope"]), (0, "user"))
        watch = foc.load_config(self.config_path)["watch"]
        self.assertEqual(watch["docker.service"], {"scope": "system"})
        self.assertNotIn("fleet-server-status.timer", watch)

    def test_a_unit_that_never_exited_or_never_elapses_has_null_times(self):
        for value in ("", "n/a", "0", "@0"):
            with self.subTest(value=value):
                running = show_text(
                    "LoadState=loaded",
                    "ActiveState=active",
                    "SubState=running",
                    "Result=success",
                    "ExecMainExitTimestamp=" + value,
                )
                code, answer, _ = self.read("docker.service", running)
                self.assertEqual((code, answer["lastExitAt"]), (0, None))
                timer = show_text(
                    "LoadState=loaded",
                    "ActiveState=active",
                    "SubState=waiting",
                    "NextElapseUSecRealtime=" + value,
                    "LastTriggerUSec=@1794126600",
                    "Result=success",
                )
                code, answer, _ = self.read("code-main-sync.timer", timer)
                self.assertEqual(
                    (code, answer["nextElapseAt"], answer["lastTriggerAt"]),
                    (0, None, "2026-11-08T08:30:00Z"),
                )
                fired_never = show_text(
                    "LoadState=loaded",
                    "ActiveState=active",
                    "SubState=waiting",
                    "NextElapseUSecRealtime=@1794127500",
                    "LastTriggerUSec=" + value,
                    "Result=success",
                )
                code, answer, _ = self.read("code-main-sync.timer", fired_never)
                self.assertEqual(
                    (code, answer["nextElapseAt"], answer["lastTriggerAt"]),
                    (0, "2026-11-08T08:45:00Z", None),
                )

    def test_the_properties_may_come_in_any_order_and_the_last_newline_is_optional(self):
        lines = TIMER_SHOW.decode().splitlines()
        for order in (lines, lines[::-1]):
            for end in ("\n", ""):
                with self.subTest(order=order[0], end=end):
                    code, answer, _ = self.read(
                        "fleet-server-status.timer", ("\n".join(order) + end).encode()
                    )
                    self.assertEqual((code, answer["nextElapseAt"]), (0, "2026-11-08T08:45:00Z"))
                    self.assertEqual(answer["lastTriggerAt"], "2026-11-08T08:30:00Z")

    def test_a_result_that_is_empty_is_null_and_a_failed_unit_says_why(self):
        empty = show_text(
            "LoadState=loaded",
            "ActiveState=inactive",
            "SubState=dead",
            "Result=",
            "ExecMainExitTimestamp=@1794126615",
        )
        code, answer, _ = self.read("docker.service", empty)
        self.assertEqual((code, answer["unitResult"]), (0, None))
        failed = show_text(
            "LoadState=loaded",
            "ActiveState=failed",
            "SubState=failed",
            "Result=start-limit-hit",
            "ExecMainExitTimestamp=@1794126615",
        )
        code, answer, _ = self.read("docker.service", failed)
        self.assertEqual(
            (code, answer["activeState"], answer["subState"], answer["unitResult"]),
            (0, "failed", "failed", "start-limit-hit"),
        )

    def test_the_runner_gets_the_pinned_environment_a_time_limit_and_a_byte_cap(self):
        environ = {
            "PATH": "/usr/bin:/bin",
            "XDG_RUNTIME_DIR": "/run/user/1000",
            "SECRET_THING": "x" * 20,
        }
        _, _, runner = self.read("fleet-server-status.timer", TIMER_SHOW, environ=environ)
        (call,) = runner.calls
        self.assertEqual(call["env"]["XDG_RUNTIME_DIR"], "/run/user/1000")
        self.assertNotIn("SECRET_THING", call["env"])
        self.assertEqual(call["timeout"], foc.UNIT_STATUS_TIMEOUT)
        self.assertTrue(call["want_stdout"])
        self.assertEqual(call["max_bytes"], foc.UNIT_STATUS_MAX_BYTES + 1)

    def test_the_limits_are_the_documented_ones(self):
        # The rollout note says 4096 bytes and 10 seconds; the tests above use the constants, so
        # this is what ties them to the note.
        self.assertEqual((foc.UNIT_STATUS_MAX_BYTES, foc.UNIT_STATUS_TIMEOUT), (4096, 10))

    def test_it_takes_no_lock_asks_for_no_sudo_and_writes_no_audit_row(self):
        code, _, runner = self.read("fleet-server-status.timer", TIMER_SHOW)
        self.assertEqual(code, 0)
        self.assertEqual(self.audit_rows(), [])
        self.assertFalse((self.state / "ops-control.lock").exists())
        self.assertEqual(len(runner.calls), 1)

    def test_it_needs_nothing_from_the_status_report_or_credentials(self):
        self.assertEqual(list(self.state.iterdir()), [])
        code, _, _ = self.read("fleet-server-status.timer", TIMER_SHOW)
        self.assertEqual((code, self.http_calls), (0, []))

    def test_yes_is_refused_and_audited_and_runs_nothing(self):
        code, answer, runner = self.read("fleet-server-status.timer", TIMER_SHOW, mode="--yes")
        self.assertEqual(
            (code, answer["result"], answer["errorCode"]), (2, "refused", "read_only_required")
        )
        self.assertEqual(runner.calls, [])
        # Like every refused `--yes`, the attempt is audited, and nothing else is.
        rows = self.audit_rows()
        self.assertEqual(
            [(r["verb"], r["target"], r["result"]) for r in rows],
            [("server unit-status", "fleet-server-status.timer", "refused")],
        )
        self.assertEqual(answer["auditID"], rows[0]["id"])
        self.assertFalse((self.state / "ops-control.lock").exists())

    def test_without_plan_or_yes_it_is_refused_and_runs_nothing(self):
        runner = ShowRunner(TIMER_SHOW)
        code, answer = self.run_main(
            ["server", "unit-status", "fleet-server-status.timer", "--json"],
            self.ctx(runner=runner),
        )
        self.assertEqual((code, answer["result"]), (2, "refused"))
        self.assertEqual(runner.calls, [])

    def test_a_unit_outside_the_allowlist_is_refused_like_any_other_unlisted_target(self):
        for unit in ("sshd.service", "fleet-server-status.service", "docker.timer", "cron.timer"):
            with self.subTest(unit=unit):
                code, answer, runner = self.read(unit, SERVICE_SHOW)
                self.assertEqual((code, answer["result"]), (2, "refused"))
                self.assertEqual(answer["detail"], "the unit is not in the allowlist")
                self.assertNotIn("errorCode", answer)
                self.assertEqual(runner.calls, [])
        _, restart = self.run_main(
            ["server", "restart", "sshd.service", "--plan", "--json"], self.ctx()
        )
        _, status, _ = self.read("sshd.service", SERVICE_SHOW)
        self.assertEqual(status["detail"], restart["detail"])

    def test_a_name_that_is_not_a_unit_name_is_refused_before_any_read(self):
        for unit in (
            "../etc.service",
            "x.mount",
            "x@y.service",
            "docker.service\n",
            "docker.service ",
            "docker",
            "DOCKER.service;id",
            "",
        ):
            with self.subTest(unit=unit):
                code, answer, runner = self.read(unit, SERVICE_SHOW)
                self.assertEqual((code, answer["result"]), (2, "refused"))
                # Refused for its shape, not for being unlisted.
                self.assertEqual(answer["detail"], "the unit is not a valid unit name")
                self.assertEqual(runner.calls, [])
        # A name that starts with a dash never gets that far: the command line refuses it.
        for unit in ("-docker.service", "--now"):
            with self.subTest(unit=unit):
                code, answer, runner = self.read(unit, SERVICE_SHOW)
                self.assertEqual((code, answer["result"]), (2, "refused"))
                self.assertEqual(runner.calls, [])

    def test_the_allowlist_is_checked_first_so_a_bad_file_refuses_this_verb_too(self):
        self.config_path.write_text(json.dumps({"schemaVersion": 2}))
        code, answer, runner = self.read("docker.service", SERVICE_SHOW)
        self.assertEqual((code, answer["result"]), (2, "refused"))
        self.assertEqual(runner.calls, [])

    def test_a_systemctl_that_fails_is_a_fixed_code_and_never_systemds_text(self):
        for status in (1, 3, 124, 127, -9):
            with self.subTest(status=status):
                text = b"Failed to connect to bus: No medium found /home/owner/secret-place\n"
                answer = self.assert_refused_with(
                    "fleet-server-status.timer", text, "unit_status_unavailable", status
                )
                self.assertEqual(answer["detail"], "the unit status is unavailable")
                self.assertNotIn("bus", json.dumps(answer))

    def test_a_unit_that_is_not_there_is_unit_unavailable(self):
        for state in ("not-found", "masked", "error", "bad-setting"):
            with self.subTest(state=state):
                out = show_text(
                    "LoadState=" + state,
                    "ActiveState=inactive",
                    "SubState=dead",
                    "Result=success",
                    "ExecMainExitTimestamp=",
                )
                answer = self.assert_refused_with("docker.service", out, "unit_unavailable")
                self.assertEqual(answer["detail"], "the unit is missing or unavailable")
        # Whatever else the output says, a unit that is not loaded is that, not "invalid".
        self.assert_refused_with(
            "docker.service", show_text("LoadState=not-found"), "unit_unavailable"
        )
        # But an output that is not the asked shape is invalid even for a unit that is not there.
        for lines in (
            ("LoadState=not-found", "Description=x"),
            ("LoadState=not-found", "LoadState=not-found"),
            ("LoadState=not-found", "garbage"),
        ):
            self.assert_refused_with("docker.service", show_text(*lines), "unit_status_invalid")

    def test_a_load_state_that_is_not_loaded_is_invalid(self):
        for state in ("stub", "merged", "", "Loaded", "loaded "):
            with self.subTest(state=state):
                out = show_text(
                    "LoadState=" + state,
                    "ActiveState=active",
                    "SubState=running",
                    "Result=success",
                    "ExecMainExitTimestamp=",
                )
                self.assert_refused_with("docker.service", out, "unit_status_invalid")

    def test_hostile_output_is_refused_and_none_of_it_reaches_the_answer(self):
        good = SERVICE_SHOW.decode().splitlines()
        long_value = "a" * 5000
        cases = {
            "an unexpected key": good + ["Description=" + "x" * 20],
            "an unexpected key that looks like a command": good + ["ExecStart=/bin/rm"],
            "a duplicate key": good + ["ActiveState=failed"],
            "a duplicate key with the same value": good + ["Result=success"],
            "a key with no equals sign": good + ["ActiveState"],
            "a blank line in the middle": good[:2] + [""] + good[2:],
            "a value that is 5000 bytes": [
                "LoadState=loaded",
                "ActiveState=active",
                "SubState=" + long_value,
                "Result=success",
                "ExecMainExitTimestamp=",
            ],
            "a state word 33 characters long": [
                "LoadState=loaded",
                "ActiveState=" + "a" * 33,
                "SubState=dead",
                "Result=success",
                "ExecMainExitTimestamp=",
            ],
            "a missing property": good[:-1],
            "no property at all": [],
            "two units' blocks": good + [""] + good,
            "a capital letter": ["LoadState=loaded"] + ["ActiveState=Active"] + good[2:],
            "a space in a value": ["LoadState=loaded", "ActiveState=in active"] + good[2:],
            "a path as a value": ["LoadState=loaded", "ActiveState=/etc/passwd"] + good[2:],
            "a value that starts with a digit": ["LoadState=loaded", "ActiveState=1a"] + good[2:],
            "a value that starts with a dash": ["LoadState=loaded", "ActiveState=-x"] + good[2:],
            "a result that is not a word": good[:3] + ["Result=ok!", good[4]],
            "a lowercase key": good + ["activestate=active"],
            "a key with a space": good + [" ActiveState=active"],
        }
        for label, lines in cases.items():
            with self.subTest(label):
                out = "\n".join(lines).encode() + b"\n"
                answer = self.assert_refused_with("docker.service", out, "unit_status_invalid")
                self.assertEqual(answer["detail"], "the unit status is invalid")
                text = json.dumps(answer)
                for needle in ("/bin/rm", "passwd", "aaaa", "xxxx"):
                    self.assertNotIn(needle, text)

    def test_output_with_carriage_returns_or_non_ascii_or_nul_is_refused(self):
        crlf = SERVICE_SHOW.replace(b"\n", b"\r\n")
        outputs = {
            "crlf": crlf,
            "a carriage return inside a value": SERVICE_SHOW.replace(b"dead", b"de\rad"),
            "a lone carriage return line break": SERVICE_SHOW.replace(b"\n", b"\r"),
            "utf-8 in a value": SERVICE_SHOW.replace(b"dead", "déad".encode()),
            "bytes that are not utf-8": SERVICE_SHOW.replace(b"dead", b"d\xe9\xffad"),
            "a nul": SERVICE_SHOW.replace(b"dead", b"de\x00ad"),
            "a unicode line separator": SERVICE_SHOW.replace(b"dead", "d\u2028ead".encode()),
            "a vertical tab": SERVICE_SHOW.replace(b"dead", b"d\x0bead"),
            "an escape sequence": SERVICE_SHOW.replace(b"dead", b"d\x1b[31mead"),
            "a non-ascii key": SERVICE_SHOW + "ÄctiveState=active\n".encode(),
            "a byte order mark": b"\xef\xbb\xbf" + SERVICE_SHOW,
            "one blank line at the end": SERVICE_SHOW + b"\n",
            "two blank lines at the end": SERVICE_SHOW + b"\n\n",
            "a blank line at the start": b"\n" + SERVICE_SHOW,
        }
        for label, out in outputs.items():
            with self.subTest(label):
                self.assert_refused_with("docker.service", out, "unit_status_invalid")

    def test_output_past_the_byte_cap_is_refused_whatever_it_says(self):
        # A well formed answer is far smaller than the cap, so the cap is tried by lowering it: one
        # byte under the answer's length refuses it, and its exact length reads it.
        with mock.patch.object(foc, "UNIT_STATUS_MAX_BYTES", len(SERVICE_SHOW) - 1):
            self.assert_refused_with("docker.service", SERVICE_SHOW, "unit_status_invalid")
        with mock.patch.object(foc, "UNIT_STATUS_MAX_BYTES", len(SERVICE_SHOW)):
            code, _, runner = self.read("docker.service", SERVICE_SHOW)
            self.assertEqual(code, 0)
            self.assertEqual(runner.calls[0]["max_bytes"], len(SERVICE_SHOW) + 1)

    def test_a_megabyte_of_output_is_refused(self):
        huge = SERVICE_SHOW * 20000
        self.assertGreater(len(huge), 1 << 20)
        self.assert_refused_with("docker.service", huge, "unit_status_invalid")

    def test_a_time_that_is_not_a_unix_second_count_is_refused(self):
        for value in (
            "Sat 2026-11-07 17:05:07 CST",
            "2026-11-08T08:30:15Z",
            "yesterday",
            "@-1",
            "@1.5",
            "@12abc",
            "@ 5",
            " @5",
            "@",
            "5",
            "1794126615",
            "@" + "9" * 21,
            "@99999999999999",
            "@253402300800",
            "infinity",
            "N/A",
            "-",
        ):
            with self.subTest(value=value):
                out = SERVICE_SHOW.replace(b"@1794126615", value.encode())
                self.assert_refused_with("docker.service", out, "unit_status_invalid")
                timer = TIMER_SHOW.replace(b"@1794127500", value.encode())
                self.assert_refused_with("code-main-sync.timer", timer, "unit_status_invalid")
                # The last trigger is read by the same rule as the next elapse.
                trigger = TIMER_SHOW.replace(b"@1794126600", value.encode())
                self.assert_refused_with("code-main-sync.timer", trigger, "unit_status_invalid")

    def test_the_last_trigger_in_systemds_other_timestamp_styles_is_refused_not_guessed(self):
        # What this server's systemd prints for the same timer without `--timestamp=unix` (in the
        # server's zone) and with `--timestamp=utc`: the reader always asks for unix, so these
        # cannot come from it, and are refused rather than parsed in a zone it does not know.
        for value in ("Sat 2026-11-07 18:50:48 CST", "Sun 2026-11-08 00:50:48 UTC", "1d 2h ago"):
            with self.subTest(value=value):
                trigger = TIMER_SHOW.replace(b"@1794126600", value.encode())
                self.assert_refused_with("code-main-sync.timer", trigger, "unit_status_invalid")

    def test_the_last_trigger_hostile_output_is_refused(self):
        lines = TIMER_SHOW.decode().splitlines()
        trigger = "LastTriggerUSec=@1794126600"
        cases = {
            "the last trigger twice": lines + [trigger],
            "the last trigger twice, once empty": lines + ["LastTriggerUSec="],
            "the last trigger missing": [line for line in lines if line != trigger],
            "the last trigger and the next elapse both missing": [
                line for line in lines if "USec" not in line
            ],
            "the last trigger on its own line twice with a blank": lines + ["", trigger],
            "a lower-case key": [
                line.replace("LastTriggerUSec", "lasttriggerusec") for line in lines
            ],
            "the monotonic twin instead": [
                line.replace("LastTriggerUSec", "LastTriggerUSecMonotonic") for line in lines
            ],
            "a very long value": [
                "LastTriggerUSec=@" + "9" * 5000 if line == trigger else line for line in lines
            ],
            "a non-numeric value": [
                "LastTriggerUSec=@soon" if line == trigger else line for line in lines
            ],
            "a negative value": [
                "LastTriggerUSec=@-1" if line == trigger else line for line in lines
            ],
            "a value past the year 9999": [
                "LastTriggerUSec=@253402300800" if line == trigger else line for line in lines
            ],
            "a carriage return": [
                "LastTriggerUSec=@1794126600\r" if line == trigger else line for line in lines
            ],
            "a non-ascii digit": [
                "LastTriggerUSec=@١٢" if line == trigger else line for line in lines
            ],
        }
        for label, shown in cases.items():
            with self.subTest(label):
                out = "\n".join(shown).encode("utf-8") + b"\n"
                answer = self.assert_refused_with(
                    "code-main-sync.timer", out, "unit_status_invalid"
                )
                self.assertNotIn("9999", json.dumps(answer))
        # A service is never asked for it, so an output that carries it is not the asked shape.
        service = SERVICE_SHOW + b"LastTriggerUSec=@1794126600\n"
        self.assert_refused_with("docker.service", service, "unit_status_invalid")
        # And a timer's output that carries a last exit (a service property) is not either.
        timer = TIMER_SHOW + b"ExecMainExitTimestamp=@1794126615\n"
        self.assert_refused_with("code-main-sync.timer", timer, "unit_status_invalid")

    def test_the_time_converter_on_its_own(self):
        for value, expected in (
            ("@1794126615", "2026-11-08T08:30:15Z"),
            ("@1", "1970-01-01T00:00:01Z"),
            ("@253402300799", "9999-12-31T23:59:59Z"),
            ("@0", None),
            ("0", None),
            ("", None),
            ("n/a", None),
        ):
            self.assertEqual(foc.unit_status_time(value), expected, value)
        with self.assertRaises(foc.Refused):
            foc.unit_status_time("@253402300800")

    def test_the_server_verb_refuses_on_the_mac(self):
        code, answer, runner = self.read("docker.service", SERVICE_SHOW, platform="darwin")
        self.assertEqual((code, answer["result"]), (2, "refused"))
        self.assertEqual(runner.calls, [])

    def test_checked_at_is_the_helpers_own_clock(self):
        runner = ShowRunner(TIMER_SHOW)
        context = self.ctx(runner=runner)
        context.now = lambda: 1_794_127_500.9
        code, answer = self.run_main(
            ["server", "unit-status", "fleet-server-status.timer", "--plan", "--json"], context
        )
        self.assertEqual((code, answer["checkedAt"]), (0, "2026-11-08T08:45:00Z"))

    def test_every_time_is_utc_in_a_summer_zone_and_a_winter_one(self):
        # July is CDT (UTC-5) and January CST (UTC-6) here: a time converted in the local zone is
        # off by the zone's offset in either, and the offset differs, so both are tried.
        summer = "2026-07-15T12:00:00Z"
        self.assertEqual(foc.unit_status_time(f"@{JULY_NOON_UTC}"), summer)
        service = SERVICE_SHOW.replace(b"@1794126615", f"@{JULY_NOON_UTC}".encode())
        code, answer, _ = self.read("docker.service", service)
        self.assertEqual((code, answer["lastExitAt"]), (0, summer))
        timer = TIMER_SHOW.replace(b"@1794127500", f"@{JULY_NOON_UTC}".encode())
        code, answer, _ = self.read("code-main-sync.timer", timer)
        self.assertEqual((code, answer["nextElapseAt"]), (0, summer))
        trigger = TIMER_SHOW.replace(b"@1794126600", f"@{JULY_NOON_UTC}".encode())
        code, answer, _ = self.read("code-main-sync.timer", trigger)
        self.assertEqual((code, answer["lastTriggerAt"]), (0, summer))
        # And in January, the winter side of the same check.
        winter = TIMER_SHOW.replace(b"@1794126600", f"@{int(NOW)}".encode())
        code, answer, _ = self.read("code-main-sync.timer", winter)
        self.assertEqual((code, answer["lastTriggerAt"]), (0, "2027-01-15T08:00:00Z"))
        context = self.ctx(runner=ShowRunner(SERVICE_SHOW))
        context.now = lambda: JULY_NOON_UTC + 0.5
        code, answer = self.run_main(
            ["server", "unit-status", "docker.service", "--plan", "--json"], context
        )
        self.assertEqual((code, answer["checkedAt"]), (0, summer))
        # And the January clock of the other tests, 8:00 AM UTC and 2:00 AM CST.
        self.assertEqual(foc.unit_status_time(f"@{int(NOW)}"), "2027-01-15T08:00:00Z")

    def test_the_ssh_gate_accepts_the_verb_and_rejects_shell_or_extra_arguments(self):
        words = foc.parse_ssh_command("server unit-status fleet-server-status.timer --plan --json")
        self.assertEqual(words[:3], ["server", "unit-status", "fleet-server-status.timer"])
        for suffix in (
            " --plan;id",
            " --plan --json extra",
            " --plan --yes",
            " --plan --user",
            " --plan\n",
        ):
            with self.subTest(suffix=suffix), self.assertRaises(foc.Refused):
                foc.parse_ssh_command("server unit-status docker.service" + suffix)
        for line in (
            "server unit-status --plan",
            "server unit-status a.service b.service --plan",
            "mac unit-status docker.service --plan",
            "server unit_status docker.service --plan",
        ):
            with self.subTest(line=line), self.assertRaises(foc.Refused):
                foc.parse_ssh_command(line)

    def test_over_ssh_the_answer_is_json(self):
        runner = ShowRunner(TIMER_SHOW)
        context = self.ctx(
            runner=runner,
            environ={
                "PATH": "/usr/bin:/bin",
                "SSH_ORIGINAL_COMMAND": "server unit-status fleet-server-status.timer --plan --json",
            },
        )
        code, answer = self.run_main(["--from-ssh"], context)
        self.assertEqual((code, answer["result"], answer["scope"]), (0, "planned", "user"))
        self.assertEqual(len(runner.calls), 1)

    def test_over_ssh_a_yes_is_refused_at_the_gate_and_runs_nothing(self):
        runner = ShowRunner(TIMER_SHOW)
        context = self.ctx(
            runner=runner,
            environ={
                "PATH": "/usr/bin:/bin",
                "SSH_ORIGINAL_COMMAND": "server unit-status docker.service --yes --json",
            },
        )
        code, answer = self.run_main(["--from-ssh"], context)
        self.assertEqual(
            (code, answer["result"], answer["errorCode"]), (2, "refused", "read_only_required")
        )
        self.assertEqual(runner.calls, [])

    def test_the_repo_allowlist_lists_the_units_the_server_status_report_rows_name(self):
        config = foc.load_config()
        listed = set(config["units"]) | set(config["watch"])
        self.assertLessEqual(
            {
                "fleet-server-status.timer",
                "fleet-cli-git-update.timer",
                "code-main-sync.timer",
                "fleet-tools-doctor.timer",
                "fleet-housekeep.timer",
                "box-disk-hygiene.timer",
                "docker.service",
                "tailscaled.service",
            },
            listed,
        )
        self.assertEqual(config["units"]["fleet-server-status.timer"]["scope"], "user")
        self.assertEqual(config["watch"]["docker.service"], {"scope": "system"})
        # A watch entry never reaches the controllable list.
        self.assertFalse(set(config["watch"]) & set(config["units"]))

    def test_every_repo_allowlist_unit_can_be_read_with_the_scope_the_entry_names(self):
        config = foc.load_config()
        for unit in sorted(set(config["units"]) | set(config["watch"])):
            with self.subTest(unit=unit):
                entry = config["units"].get(unit) or config["watch"][unit]
                context = self.ctx(
                    runner=ShowRunner(TIMER_SHOW if unit.endswith(".timer") else SERVICE_SHOW)
                )
                context.config_path = foc.CONFIG_PATH
                code, answer = self.run_main(
                    ["server", "unit-status", unit, "--plan", "--json"], context
                )
                self.assertEqual(
                    (code, answer["result"], answer["scope"]), (0, "planned", entry["scope"])
                )
                self.assertEqual("--user" in self.runner.calls[0]["argv"], entry["scope"] == "user")


class MacVerbTests(Base):
    def plist(self, label, mode=0o600):
        folder = self.home / "Library" / "LaunchAgents"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{label}.plist"
        path.write_text("<plist/>")
        os.chmod(path, mode)
        return path

    def test_restart_loaded_uses_kickstart_k(self):
        code, ans = self.run_main(
            ["mac", "restart", "com.jay.fleet-tools-doctor", "--yes", "--json"], self.ctx("darwin")
        )
        self.assertEqual(code, 0)
        uid = os.getuid()
        self.assertEqual(
            [c[0] for c in self.runner.calls],
            [
                ["/bin/launchctl", "print", f"gui/{uid}/com.jay.fleet-tools-doctor"],
                ["/bin/launchctl", "kickstart", "-k", f"gui/{uid}/com.jay.fleet-tools-doctor"],
            ],
        )
        self.assertEqual(self.audit_rows()[0]["host"], "mac")

    def test_restart_requires_current_running_label_evidence(self):
        label = "com.jay.fleet-tools-doctor"
        self.plist(label)
        for runner in (
            FakeRunner(loaded=False),
            FakeRunner(launchd_output=b"\tstate = waiting\n"),
            FakeRunner(launchd_output=b"\tstate = running\n\tpid = 0\n"),
            FakeRunner(launchd_output=b"\t\tstate = running\n\t\tpid = 42\n"),
            FakeRunner(launchd_output=b"\tstate = running\n\tpid = 42\n\tpid = 43\n"),
        ):
            with self.subTest(loaded=runner.loaded, output=runner.launchd_output):
                code, answer = self.run_main(
                    ["mac", "restart", label, "--plan", "--json"], self.ctx("darwin", runner)
                )
                self.assertEqual(
                    (code, answer["detail"]), (2, "launchd could not confirm this agent is running")
                )
                self.assertEqual([argv[1] for argv, _ in runner.calls], ["print"])

    def test_restart_checks_the_label_again_after_a_running_plan(self):
        label = "com.jay.fleet-tools-doctor"
        runner = FakeRunner()
        context = self.ctx("darwin", runner)
        code, _ = self.run_main(["mac", "restart", label, "--plan", "--json"], context)
        self.assertEqual(code, 0)
        runner.launchd_output = b"\tstate = waiting\n"
        code, answer = self.run_main(["mac", "restart", label, "--yes", "--json"], context)
        self.assertEqual(
            (code, answer["detail"]), (2, "launchd could not confirm this agent is running")
        )
        self.assertEqual([argv[1] for argv, _ in runner.calls], ["print", "print"])

    def test_start_unloaded_bootstraps_the_installed_plist(self):
        plist = self.plist("com.jay.fleet-tools-doctor")
        code, ans = self.run_main(
            ["mac", "start", "com.jay.fleet-tools-doctor", "--plan", "--json"],
            self.ctx("darwin", FakeRunner(loaded=False)),
        )
        self.assertEqual(code, 0)
        uid = os.getuid()
        self.assertEqual(
            ans["commands"],
            [
                ["/bin/launchctl", "bootstrap", f"gui/{uid}", str(plist)],
                ["/bin/launchctl", "kickstart", f"gui/{uid}/com.jay.fleet-tools-doctor"],
            ],
        )

    def test_start_unloaded_refuses_missing_or_shared_plist(self):
        ctx = self.ctx("darwin", FakeRunner(loaded=False))
        code, ans = self.run_main(
            ["mac", "start", "com.jay.fleet-tools-doctor", "--plan", "--json"], ctx
        )
        self.assertEqual((code, ans["detail"]), (2, "the agent is not installed"))
        self.plist("com.jay.fleet-tools-doctor", mode=0o666)
        code, _ = self.run_main(
            ["mac", "start", "com.jay.fleet-tools-doctor", "--plan", "--json"], ctx
        )
        self.assertEqual(code, 2)

    def test_stop_loaded_boots_out_and_unloaded_does_nothing(self):
        code, ans = self.run_main(
            ["mac", "stop", "com.jay.fleet-tools-doctor", "--plan", "--json"], self.ctx("darwin")
        )
        self.assertEqual(ans["commands"][0][:2], ["/bin/launchctl", "bootout"])
        code, ans = self.run_main(
            ["mac", "stop", "com.jay.fleet-tools-doctor", "--yes", "--json"],
            self.ctx("darwin", FakeRunner(loaded=False)),
        )
        self.assertEqual((code, ans["commands"], ans["detail"]), (0, [], "nothing to do"))

    def test_refuses_unlisted_label_action_and_bad_label(self):
        for argv in (
            ["mac", "start", "com.apple.Finder", "--yes", "--json"],
            ["mac", "stop", "com.jay.only-start", "--yes", "--json"],
            ["mac", "start", "com.jay.x;id", "--yes", "--json"],
            ["mac", "start", "com.jay.fleet-tools-doctor\n", "--yes", "--json"],
            ["mac", "update", "com.jay.fleet-tools-doctor", "--yes", "--json"],
        ):
            code, ans = self.run_main(argv, self.ctx("darwin"))
            self.assertEqual((code, ans["result"]), (2, "refused"), argv)
            self.assertEqual(self.runner.calls, [], argv)

    def test_mac_verbs_refused_on_linux(self):
        code, _ = self.run_main(
            ["mac", "start", "com.jay.fleet-tools-doctor", "--plan", "--json"], self.ctx("linux")
        )
        self.assertEqual(code, 2)


class OneActionAndAuditLinkTests(Base):
    """One `--yes` at a time on a machine, the row id the caller can store, and how far a
    chain got before it stopped."""

    def hold_lock(self):
        fd = os.open(self.state / "ops-control.lock", os.O_RDWR | os.O_CREAT, 0o600)
        foc.fcntl.flock(fd, foc.fcntl.LOCK_EX | foc.fcntl.LOCK_NB)
        self.addCleanup(os.close, fd)

    def test_a_second_run_while_one_holds_the_lock_is_refused_and_runs_nothing(self):
        self.hold_lock()
        code, ans = self.run_main(
            ["server", "restart", "fleet-server-status.timer", "--yes", "--json"], self.ctx()
        )
        self.assertEqual((code, ans["result"], ans["errorCode"]), (2, "refused", "action_busy"))
        self.assertEqual(ans["detail"], "another action is still running on this machine")
        self.assertEqual(ans["commands"], [])
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.audit_rows()[0]["result"], "refused")

    def test_a_journal_read_takes_no_lock_and_is_still_audited(self):
        self.hold_lock()
        code, ans = self.run_main(
            ["server", "logs", "fleet-server-status.timer", "--yes", "--json"], self.ctx()
        )
        self.assertEqual((code, ans["result"]), (0, "done"))
        self.assertEqual(self.audit_rows()[0]["verb"], "server logs")

    def test_a_resource_policy_write_holds_the_same_lock(self):
        config = json.loads(self.config_path.read_text())
        config["server"]["resourcePolicy"] = True
        self.config_path.write_text(json.dumps(config))
        target = "cpu-weight.50." + "a" * 64
        reply = {"ok": True, "result": "done", "commands": []}
        with mock.patch("fleet_resource_control.handle", return_value=(reply, 0)) as handler:
            self.hold_lock()
            code, ans = self.run_main(
                ["server", "resource-policy", target, "--yes", "--json"], self.ctx()
            )
            self.assertEqual((code, ans["errorCode"]), (2, "action_busy"))
            handler.assert_not_called()

    def test_a_plan_takes_no_lock(self):
        self.hold_lock()
        code, ans = self.run_main(
            ["server", "restart", "fleet-server-status.timer", "--plan", "--json"], self.ctx()
        )
        self.assertEqual((code, ans["result"]), (0, "planned"))

    def test_the_lock_is_released_after_a_run(self):
        for _ in range(2):
            code, ans = self.run_main(
                ["server", "restart", "fleet-server-status.timer", "--yes", "--json"], self.ctx()
            )
            self.assertEqual((code, ans["result"]), (0, "done"))

    def test_a_shared_lock_directory_is_refused(self):
        self.state.chmod(0o777)
        try:
            code, ans = self.run_main(
                ["server", "restart", "fleet-server-status.timer", "--yes", "--json"], self.ctx()
            )
        finally:
            self.state.chmod(0o700)
        self.assertEqual((code, ans["errorCode"]), (2, "action_lock_unavailable"))
        self.assertEqual(self.runner.calls, [])

    def test_a_run_names_the_row_it_wrote(self):
        code, ans = self.run_main(
            ["server", "stop", "fleet-server-status.timer", "--yes", "--json"], self.ctx()
        )
        self.assertEqual(code, 0)
        row = self.audit_rows()[0]
        self.assertRegex(ans["auditID"], r"^[0-9a-f]{12}$")
        self.assertEqual(row["id"], ans["auditID"])
        self.assertEqual(ans["auditTarget"], row["target"])
        self.assertEqual(ans["completedCommands"], 1)

    def test_a_refused_redeploy_names_the_target_the_row_holds(self):
        code, ans = self.run_main(["server", "redeploy", UUID, "--yes", "--json"], self.ctx())
        self.assertEqual(code, 2)
        self.assertEqual(ans["auditTarget"], "coolify resource")
        self.assertEqual(self.audit_rows()[0]["id"], ans["auditID"])

    def test_a_plan_writes_no_row_and_names_none(self):
        _, ans = self.run_main(
            ["server", "stop", "fleet-server-status.timer", "--plan", "--json"], self.ctx()
        )
        self.assertNotIn("auditID", ans)
        self.assertNotIn("completedCommands", ans)

    def test_a_row_that_could_not_be_written_is_not_named(self):
        with mock.patch.object(foc, "audit", return_value=False):
            _, ans = self.run_main(
                ["server", "stop", "fleet-server-status.timer", "--yes", "--json"], self.ctx()
            )
        self.assertNotIn("auditID", ans)
        self.assertNotIn("auditTarget", ans)

    def test_a_chain_that_stops_says_how_many_commands_finished(self):
        folder = self.home / "Library" / "LaunchAgents"
        folder.mkdir(parents=True, exist_ok=True)
        plist = folder / "com.jay.fleet-tools-doctor.plist"
        plist.write_text("<plist/>")
        os.chmod(plist, 0o600)

        class KickstartFails(FakeRunner):
            def __call__(self, argv, **kwargs):
                if argv[1:2] == ["kickstart"]:
                    self.calls.append((list(argv), dict(kwargs.get("env") or {})))
                    return 5, b""
                return super().__call__(argv, **kwargs)

        code, ans = self.run_main(
            ["mac", "start", "com.jay.fleet-tools-doctor", "--yes", "--json"],
            self.ctx("darwin", KickstartFails(loaded=False)),
        )
        self.assertEqual((code, ans["result"]), (1, "failed"))
        self.assertEqual(len(ans["commands"]), 2)
        self.assertEqual(ans["completedCommands"], 1)


GOLDEN = Path(HERE).parent / "muster" / "MusterTests" / "Fixtures" / "ops_wire_golden.json"
GOLDEN_ACTIONS = {
    "serverUnit": None,
    "logs": "logs",
    "serverUpdate": "update",
    "coolifyRedeploy": "redeploy",
    "resourceStatus": "resource-status",
    "eavesdropperStatus": "eavesdropper-status",
    # Inert until Muster's fixture has a line for it (that line belongs to the Muster change).
    "unitStatus": "unit-status",
    "serverListenerSettings": "eavesdropper-settings",
    "testWake": "test-wake",
    # `server pause|pause-wakes|resume`:  the line's own verb word.
    "eavesdropperPause": None,
}


class WireContractTests(Base):
    """The lines Muster sends and the answers it reads, from the file its own tests read."""

    def setUp(self):
        super().setUp()
        self.golden = json.loads(GOLDEN.read_text())

    def from_ssh(self, line):
        ctx = self.ctx(environ={"PATH": "/usr/bin:/bin", "SSH_ORIGINAL_COMMAND": line})
        return self.run_main(["--from-ssh"], ctx)

    @staticmethod
    def normalized(answer):
        """The answer with what differs by machine or by run put in the golden file's form."""
        answer = json.loads(json.dumps(answer))
        for argv in answer.get("commands", []):
            if argv and os.path.basename(argv[0]) == "systemctl":
                argv[0] = "/usr/bin/systemctl"
        if "auditID" in answer:
            answer["auditID"] = "0123456789ab"
        return answer

    def test_every_line_muster_sends_passes_the_gate_as_the_verb_it_names(self):
        self.assertTrue(self.golden["accepted"])
        for entry in self.golden["accepted"]:
            line = entry["line"]
            words = foc.parse_ssh_command(line)
            self.assertEqual(words, line.split(), line)
            scope, action, target, mode, as_json = foc.parse_request(words)
            expected = GOLDEN_ACTIONS[entry["action"]] or entry["verb"]
            self.assertEqual(
                (scope, action, target, mode, as_json),
                ("server", expected, entry["target"], entry["mode"], True),
                line,
            )

    def test_every_line_the_gate_refuses_runs_nothing(self):
        for line in self.golden["refusedAtGate"]:
            with self.assertRaises(foc.Refused, msg=line):
                foc.parse_ssh_command(line)
            code, ans = self.from_ssh(line)
            self.assertEqual((code, ans["result"]), (2, "refused"), line)
            self.assertEqual(self.runner.calls, [], line)

    def test_every_line_the_helper_refuses_passes_the_gate_and_runs_nothing(self):
        for line in self.golden["refusedByHelper"]:
            foc.parse_ssh_command(line)
            code, ans = self.from_ssh(line)
            self.assertEqual((code, ans["result"]), (2, "refused"), line)
            self.assertEqual(self.runner.calls, [], line)

    def test_the_server_still_gives_the_answers_muster_reads(self):
        answers = self.golden["answers"]
        _, planned = self.from_ssh("server restart fleet-server-status.timer --plan --json")
        self.assertEqual(self.normalized(planned), answers["planned"])
        _, not_listed = self.from_ssh("server restart sshd.service --plan --json")
        self.assertEqual(not_listed, answers["notListed"])
        _, done = self.from_ssh("server stop fleet-server-status.timer --yes --json")
        self.assertEqual(self.normalized(done), answers["done"])
        fd = os.open(self.state / "ops-control.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            foc.fcntl.flock(fd, foc.fcntl.LOCK_EX | foc.fcntl.LOCK_NB)
            _, busy = self.from_ssh("server stop fleet-server-status.timer --yes --json")
        finally:
            os.close(fd)
        self.assertEqual(self.normalized(busy), answers["busy"])


class RedeployTests(Base):
    ROWS = [
        {"uuid": UUID, "name": "fleet-recall", "type": "application", "status": "running"},
        {
            "uuid": "standalone-box",
            "name": "standalone-box",
            "type": "standalone",
            "status": "running",
        },
    ]

    def test_plan_checks_the_live_report(self):
        self.write_status(self.ROWS)
        code, ans = self.run_main(["server", "redeploy", UUID, "--plan", "--json"], self.ctx())
        self.assertEqual(code, 0)
        self.assertEqual(ans["commands"], [["coolify", "POST", f"/api/v1/deploy?uuid={UUID}"]])
        self.assertEqual(self.http_calls, [])
        self.assertEqual(self.runner.calls, [])

    def test_yes_sends_the_token_only_in_a_header_and_audits_the_name(self):
        self.write_status(self.ROWS)
        code, ans = self.run_main(["server", "redeploy", UUID, "--yes", "--json"], self.ctx())
        self.assertEqual((code, ans["result"]), (0, "submitted"), ans)
        self.assertFalse(ans["verified"])
        ((url, headers),) = self.http_calls
        self.assertEqual(url, f"http://127.0.0.1:8000/api/v1/deploy?uuid={UUID}")
        self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
        self.assertEqual(self.http_methods, ["POST"])
        for argv, _env in self.runner.calls:
            self.assertNotIn(TOKEN, " ".join(argv))
        self.assertNotIn(TOKEN, json.dumps(ans))
        audit_text = (self.state / "ops-audit.jsonl").read_text()
        self.assertNotIn(TOKEN, audit_text)
        self.assertNotIn(UUID, audit_text)
        self.assertEqual(self.audit_rows()[0]["target"], "fleet-recall")

    def test_refuses_uuid_not_in_report_standalone_stale_or_unsafe_report(self):
        cases = [
            (self.ROWS, 60, 0o600, "fleet-server-status", "zzzzzzzzzz"),
            (self.ROWS, 60, 0o600, "fleet-server-status", "standalone-box"),
            (self.ROWS, 60, 0o600, "fleet-server-status", "standalonebox"),
            (self.ROWS, 3 * 3600, 0o600, "fleet-server-status", UUID),
            (self.ROWS, 60, 0o666, "fleet-server-status", UUID),
            (self.ROWS, 60, 0o600, "something-else", UUID),
        ]
        for rows, age, mode, tool, uuid in cases:
            self.write_status(rows, age=age, mode=mode, tool=tool)
            code, ans = self.run_main(["server", "redeploy", uuid, "--yes", "--json"], self.ctx())
            self.assertEqual((code, ans["result"]), (2, "refused"), (age, mode, tool, uuid))
            self.assertEqual(self.http_calls, [])
        self.assertNotIn(UUID, (self.state / "ops-audit.jsonl").read_text())

    def test_refuses_an_application_that_is_not_on_the_host_now(self):
        for status in ("absent", "unknown"):
            rows = [
                {
                    "uuid": UUID,
                    "name": "fleet-recall",
                    "type": "application",
                    "uuidSource": "label",
                    "status": status,
                }
            ]
            self.write_status(rows)
            code, ans = self.run_main(["server", "redeploy", UUID, "--yes", "--json"], self.ctx())
            self.assertEqual((code, ans["result"]), (2, "refused"), status)
        self.assertEqual(self.http_calls, [])

    def test_a_live_row_ahead_of_a_leftover_with_its_uuid_is_redeployed(self):
        rows = [
            {
                "uuid": UUID,
                "name": "fleet-recall",
                "type": "application",
                "uuidSource": "label",
                "status": "exited",
            },
            {
                "uuid": UUID,
                "name": "fleet-recall (old)",
                "type": "application",
                "uuidSource": "label",
                "status": "absent",
            },
        ]
        self.write_status(rows)
        code, ans = self.run_main(["server", "redeploy", UUID, "--plan", "--json"], self.ctx())
        self.assertEqual(code, 0, ans)

    def test_the_audit_names_the_application_and_not_one_service(self):
        rows = [
            {
                "uuid": UUID,
                "name": "fleet-recall (worker)",
                "service": "worker",
                "type": "application",
                "uuidSource": "label",
                "status": "running",
            }
        ]
        self.write_status(rows)
        code, ans = self.run_main(["server", "redeploy", UUID, "--yes", "--json"], self.ctx())
        self.assertEqual((code, ans["result"]), (0, "submitted"), ans)
        self.assertEqual(self.audit_rows()[0]["target"], "fleet-recall")

    def test_refuses_rows_whose_uuid_is_not_a_coolify_uuid(self):
        # A service, a database, or an application without a uuid label:  the collector put
        # a name in `uuid`, and a name must never reach Coolify.
        rows = [
            {"uuid": "qdrantst", "name": "qdrantst", "type": "service", "status": "running"},
            {"uuid": "svcuuid123456", "name": "recall-api", "type": "service", "status": "running"},
            {"uuid": "postgres16", "name": "postgres16", "type": "database", "status": "running"},
            {"uuid": "echomail", "name": "echomail", "type": "application", "status": "running"},
            {
                "uuid": "echomail2",
                "name": "echomail2 (relay)",
                "type": "application",
                "status": "running",
            },
            {"uuid": "labelled123", "name": "x", "type": "application", "uuidSource": "name"},
        ]
        self.write_status(rows)
        for row in rows:
            code, ans = self.run_main(
                ["server", "redeploy", row["uuid"], "--yes", "--json"], self.ctx()
            )
            self.assertEqual((code, ans["result"]), (2, "refused"), row)
        self.assertEqual(self.http_calls, [])
        self.assertEqual(self.runner.calls, [])
        self.assertTrue(all(r["target"] == "coolify resource" for r in self.audit_rows()))

    def test_uuid_from_label(self):
        self.assertTrue(foc.uuid_from_label({"uuid": UUID, "name": "fleet-recall"}))
        self.assertTrue(foc.uuid_from_label({"uuid": UUID, "name": UUID + "-123456"}))
        self.assertTrue(
            foc.uuid_from_label({"uuid": "same", "name": "same", "uuidSource": "label"})
        )
        self.assertFalse(foc.uuid_from_label({"uuid": "same", "name": "same"}))
        self.assertFalse(foc.uuid_from_label({"uuid": "same", "name": "same (web)"}))
        self.assertFalse(foc.uuid_from_label({"uuid": UUID, "name": "x", "uuidSource": "resource"}))
        self.assertFalse(foc.uuid_from_label({"uuid": UUID}))

    def test_refuses_a_uuid_with_a_trailing_newline(self):
        self.write_status(self.ROWS)
        code, ans = self.run_main(
            ["server", "redeploy", UUID + "\n", "--plan", "--json"], self.ctx()
        )
        self.assertEqual((code, ans["detail"]), (2, "the uuid is not valid"))

    def test_refuses_without_a_report(self):
        code, ans = self.run_main(["server", "redeploy", UUID, "--plan", "--json"], self.ctx())
        self.assertEqual(ans["detail"], "there is no server status report")

    def test_missing_token_and_bad_answer_fail(self):
        self.write_status(self.ROWS)
        self.client.value = ""  # the read answers no token
        code, ans = self.run_main(
            ["server", "redeploy", UUID, "--yes", "--json"], self.ctx(runner=FakeRunner(secret=""))
        )
        self.assertEqual((code, ans["result"]), (1, "failed"))
        self.assertEqual(self.http_calls, [])

    def test_base_url_must_be_a_loopback_origin(self):
        # The token never leaves this host,  whatever the environment names.
        for base, ok in (
            ("http://localhost:8000", True),
            ("http://127.0.0.1:8000", True),
            ("https://[::1]:8443", True),
            ("https://coolify.example.test", False),
            ("http://coolify.example.test", False),
            ("https://127.0.0.1.example.test", False),
            ("http://localhost:8000/api", False),
            ("http://user@localhost:8000", False),
            ("http://@127.0.0.1:8000", False),
            ("http://127.0.0.1:8000#", False),
            ("http://127.0.0.1:8000?", False),
            ("http://[::1:8000", False),
            ("http://localhost:notaport", False),
            ("file:///etc/passwd", False),
        ):
            ctx = self.ctx(environ={"COOLIFY_BASE_URL": base})
            if ok:
                self.assertEqual(foc.coolify_base(ctx), base)
            else:
                with self.assertRaises(foc.Refused, msg=base):
                    foc.coolify_base(ctx)


class RedeployResourceNameTests(Base):
    """`resourceName`: the application's name as the planner resolved it, in the ssh answer."""

    def row(self, name, **extra):
        return dict(
            {
                "uuid": UUID,
                "name": name,
                "type": "application",
                "uuidSource": "label",
                "status": "running",
            },
            **extra,
        )

    def redeploy(self, name, mode="--plan", **extra):
        row = self.row(name, **extra)
        if name is None:
            del row["name"]
        self.write_status([row])
        return self.run_main(["server", "redeploy", UUID, mode, "--json"], self.ctx())

    def test_the_plan_and_the_yes_answer_both_name_the_application(self):
        code, plan = self.redeploy("fleet-recall")
        self.assertEqual((code, plan["resourceName"]), (0, "fleet-recall"))
        code, done = self.redeploy("fleet-recall", "--yes")
        self.assertEqual(
            (code, done["result"], done["resourceName"]), (0, "submitted", "fleet-recall")
        )
        self.assertEqual(self.audit_rows()[0]["target"], "fleet-recall")
        self.assertEqual(done["auditTarget"], done["resourceName"])

    def test_a_trailing_service_is_removed_only_when_the_row_names_that_service(self):
        code, answer = self.redeploy("fleet-recall (worker)", service="worker")
        self.assertEqual((code, answer["resourceName"]), (0, "fleet-recall"))
        for name, extra in (
            ("fleet-recall (worker)", {"service": "web"}),
            ("fleet-recall (worker)", {}),
            ("fleet-recall (worker)", {"service": 7}),
            ("fleet-recall", {"service": "worker"}),
        ):
            with self.subTest(name=name, extra=extra):
                code, answer = self.redeploy(name, **extra)
                self.assertEqual((code, answer["resourceName"]), (0, name))

    def test_a_name_with_characters_outside_printable_ascii_is_made_printable(self):
        for name, shown in (
            ("Café App", "Caf? App"),
            ("tab\there", "tab?here"),
            ("new\nline", "new?line"),
            ("emoji \U0001f600 x", "emoji ? x"),
            ("two\u00a0\u00a0spaces", "two??spaces"),
            ("\u202eevil", "?evil"),
            ("del\x7f", "del?"),
            ("ééé", "???"),
            ("a" * 5 + "\u0000", "aaaaa?"),
        ):
            with self.subTest(name=name):
                code, answer = self.redeploy(name)
                self.assertEqual((code, answer["resourceName"]), (0, shown))
                self.assertEqual(len(answer["resourceName"]), len(name))
        # The audit row keeps the real name: only what the phone reads is made printable.
        self.redeploy("Café App", "--yes")
        self.assertEqual(self.audit_rows()[-1]["target"], "Café App")

    def test_a_name_over_120_characters_is_cut_first_and_then_made_printable(self):
        code, answer = self.redeploy("n" * 130)
        self.assertEqual((code, answer["resourceName"]), (0, "n" * 120))
        code, answer = self.redeploy("a" * 119 + "é" + "zzz")
        self.assertEqual((code, answer["resourceName"]), (0, "a" * 119 + "?"))
        code, answer = self.redeploy("é" * 130)
        self.assertEqual((code, answer["resourceName"]), (0, "?" * 120))
        code, answer = self.redeploy("m" * 120)
        self.assertEqual(answer["resourceName"], "m" * 120)
        code, answer = self.redeploy("m" * 121)
        self.assertEqual(answer["resourceName"], "m" * 120)
        # The service is taken off first and the cap applies to what is left.
        code, answer = self.redeploy("s" * 125 + " (worker)", service="worker")
        self.assertEqual(answer["resourceName"], "s" * 120)

    def test_it_is_the_name_the_audit_row_and_the_signed_plan_use(self):
        for name in ("fleet-recall", "Café App", "z" * 130, "\U0001f600"):
            with self.subTest(name=name):
                self.write_status([self.row(name)])
                ctx = self.ctx()
                config = foc.load_config(ctx.config_path)
                commands, _note, audit_target = foc.plan_request(
                    ctx, config, "server", "redeploy", UUID
                )
                plan = foc.plan_object("server", "redeploy", UUID, commands, audit_target)
                _, answer = self.run_main(["server", "redeploy", UUID, "--plan", "--json"], ctx)
                self.assertEqual(answer["resourceName"], plan["auditTarget"])
                self.assertEqual(audit_target, name[:120])

    def test_a_row_without_a_name_is_the_placeholder_the_audit_uses(self):
        code, answer = self.redeploy(None)
        self.assertEqual((code, answer["resourceName"]), (0, "coolify resource"))
        code, answer = self.redeploy(None, "--yes")
        self.assertEqual(answer["resourceName"], "coolify resource")
        self.assertEqual(self.audit_rows()[-1]["target"], "coolify resource")
        code, answer = self.redeploy(12345)
        self.assertEqual((code, answer["resourceName"]), (0, "coolify resource"))

    def test_a_name_that_is_not_a_name_is_the_placeholder_in_the_answer_and_the_audit(self):
        for label, name, extra in (
            ("equal to the uuid", UUID, {}),
            ("empty", "", {}),
            ("blank", "   ", {}),
            ("tabs and a newline", "\t \n", {}),
            ("only a no-break space", "\u00a0", {}),
            ("service-only", " (worker)", {"service": "worker"}),
        ):
            with self.subTest(label):
                code, plan = self.redeploy(name, **extra)
                self.assertEqual((code, plan["resourceName"]), (0, "coolify resource"))
                code, done = self.redeploy(name, "--yes", **extra)
                self.assertEqual((code, done["resourceName"]), (0, "coolify resource"))
                self.assertEqual(self.audit_rows()[-1]["target"], "coolify resource")
                self.assertEqual(done["auditTarget"], done["resourceName"])
                self.assertNotIn(UUID, json.dumps(done["resourceName"]))

    def test_a_name_that_only_contains_the_uuid_or_a_service_is_still_a_name(self):
        for name, extra in (
            (UUID + "-app", {}),
            ("app-" + UUID, {}),
            ("(worker)", {"service": "worker"}),
            ("a (worker)", {"service": "worker"}),
            (" x ", {}),
        ):
            with self.subTest(name=name):
                expected = "a" if name == "a (worker)" else name
                code, answer = self.redeploy(name, **extra)
                self.assertEqual((code, answer["resourceName"]), (0, expected))

    def test_the_answer_is_always_the_printable_form_of_what_the_audit_records(self):
        for name in (
            "fleet-recall",
            "Café App",
            "z" * 130,
            "\U0001f600",
            UUID,
            "",
            "   ",
            "m" * 119 + "é" + "tail",
        ):
            with self.subTest(name=name):
                code, done = self.redeploy(name, "--yes")
                self.assertEqual(code, 0)
                recorded = self.audit_rows()[-1]["target"]
                self.assertEqual(done["resourceName"], foc.printable_ascii(recorded))
                self.assertEqual(done["auditTarget"], recorded)
        # The audit row keeps the real name and the answer carries the printable form.
        self.redeploy("Café App", "--yes")
        self.assertEqual(self.audit_rows()[-1]["target"], "Café App")

    def test_the_audit_target_function_on_its_own(self):
        placeholder = "coolify resource"
        for given in (None, UUID, "", " ", "\t\n", "\u00a0\u2003"):
            self.assertEqual(
                foc.redeploy_audit_target("server", "redeploy", UUID, given), placeholder, given
            )
        for given in ("fleet-recall", "Café", " x ", UUID + "x", "0"):
            self.assertEqual(foc.redeploy_audit_target("server", "redeploy", UUID, given), given)
        # Every other verb keeps its own target, blank or not.
        self.assertEqual(foc.redeploy_audit_target("server", "restart", "a.timer", None), "a.timer")
        self.assertEqual(foc.redeploy_audit_target("server", "restart", "a.timer", ""), "")
        self.assertEqual(foc.redeploy_audit_target("mac", "redeploy", UUID, ""), "")

    def test_the_signed_plan_keeps_what_the_planner_returned_for_a_blank_or_uuid_name(self):
        # The signed `--from-muster` plan is not changed by this answer field: its `auditTarget`
        # is still the planner's own value, so it can differ from `resourceName` for these names.
        for name, planned in ((UUID, UUID), ("", ""), ("   ", "   ")):
            with self.subTest(name=name):
                self.write_status([self.row(name)])
                ctx = self.ctx()
                config = foc.load_config(ctx.config_path)
                _commands, _note, audit_target = foc.plan_request(
                    ctx, config, "server", "redeploy", UUID
                )
                self.assertEqual(audit_target, planned)

    def test_the_name_never_carries_the_uuid(self):
        code, answer = self.redeploy("fleet-recall")
        self.assertNotIn(UUID, answer["resourceName"])
        self.assertEqual(answer["commands"], [["coolify", "POST", f"/api/v1/deploy?uuid={UUID}"]])

    def test_a_refused_redeploy_has_no_resource_name(self):
        self.write_status([self.row("fleet-recall", status="absent")])
        code, answer = self.run_main(["server", "redeploy", UUID, "--plan", "--json"], self.ctx())
        self.assertEqual((code, answer["result"]), (2, "refused"))
        self.assertNotIn("resourceName", answer)
        code, answer = self.run_main(
            ["server", "redeploy", "zzzzzzzzzz", "--plan", "--json"], self.ctx()
        )
        self.assertNotIn("resourceName", answer)

    def test_a_redeploy_with_a_server_error_is_unknown_and_names_the_application(self):
        """A redeploy POST answered with a server error may have been applied (section 13)."""
        self.write_status([self.row("fleet-recall")])
        code, answer = self.run_main(
            ["server", "redeploy", UUID, "--yes", "--json"], self.ctx(http_status=500)
        )
        self.assertEqual((code, answer["result"]), (1, "unknown"))
        self.assertEqual(answer["resourceName"], "fleet-recall")
        rows = self.audit_rows()
        self.assertEqual(rows[-1]["result"], "unknown")

    def test_a_redeploy_refused_before_the_deploy_is_failed(self):
        """A 4xx refused the request before anything began,  so it is a definite failure."""
        self.write_status([self.row("fleet-recall")])
        code, answer = self.run_main(
            ["server", "redeploy", UUID, "--yes", "--json"], self.ctx(http_status=403)
        )
        self.assertEqual((code, answer["result"]), (1, "failed"))
        self.assertEqual(answer["resourceName"], "fleet-recall")
        self.assertEqual(self.audit_rows()[-1]["result"], "failed")

    def test_no_other_verb_carries_a_resource_name_or_a_logs_unit(self):
        for argv in (
            ["server", "restart", "fleet-server-status.timer", "--plan", "--json"],
            ["server", "stop", "fleet-server-status.timer", "--yes", "--json"],
            ["server", "update", "fleet-cli", "--plan", "--json"],
        ):
            with self.subTest(argv=argv):
                code, answer = self.run_main(argv, self.ctx())
                self.assertEqual(code, 0, answer)
                self.assertNotIn("resourceName", answer)
                self.assertNotIn("logsUnit", answer)

    def test_the_signed_plan_object_has_no_new_field(self):
        self.write_status([self.row("Café App")])
        ctx = self.ctx()
        config = foc.load_config(ctx.config_path)
        commands, _note, audit_target = foc.plan_request(ctx, config, "server", "redeploy", UUID)
        plan = foc.plan_object("server", "redeploy", UUID, commands, audit_target)
        self.assertEqual(
            set(plan), {"contract", "scope", "action", "target", "commands", "auditTarget"}
        )
        self.assertEqual(plan["auditTarget"], "Caf? App")


class FakeInfisical:
    """The shared Infisical client, faked:  one read, and the grant it was given."""

    ENV_READ_PATHS = "INFISICAL_READ_PATHS"

    class SecretsError(Exception):
        """The shared client's error:  `code` is the exit code,  `provider_status` the HTTP status."""

        def __init__(self, message, code=4, *, provider_status=None):
            super().__init__(message)
            self.code = code
            self.provider_status = provider_status

    class SecretsTimeout(TimeoutError):
        """A hung read:  a timeout,  not a refusal."""

    def __init__(self, value=TOKEN):
        self.value = value
        self.calls = []
        self.timeouts = []
        self.refuse_empty_token = False
        self.refuse_scope = False
        self.refuse_status = None
        self.hang = False

    def fetch_verified(self, name, path, env, token=None, timeout=None):
        self.calls.append((name, path, dict(env), token))
        self.timeouts.append(timeout)
        if self.hang:
            raise self.SecretsTimeout("fetch-failed: timeout")
        if self.refuse_scope:
            raise self.SecretsError("token-scope-mismatch")
        if self.refuse_status is not None:
            # The message names no scope,  so only the provider status can route this.
            raise self.SecretsError("token-verification-failed", provider_status=self.refuse_status)
        if self.refuse_empty_token and not token:
            raise self.SecretsError("service-token-required")
        return self.value


class CredentialTests(Base):
    """A caller-scoped service token reaches only the one Infisical read."""

    # This class crosses the real read, so the harness fixture seam is off here.
    fake_credential_read = False
    ROWS = RedeployTests.ROWS
    TOKEN_NAME = "FLEET_OPS_CONTROL_INFISICAL_TOKEN"
    VALUE = "st." + "scoped-fleet-ops-control-token"
    # The second token is assembled at runtime from a prefix and a suffix, so no
    # credential-shaped literal sits in the source, and it stays distinct from the
    # file-scoped token above.
    PROCESS_VALUE = "st." + "different-process-reader" + "-token"
    SHARED_AUTH = {
        name: "synthetic-unrelated-credential"
        for name in (
            "INFISICAL_TOKEN",
            "INFISICAL_AI_FLEET_COORDINATOR_TOKEN",
            "INFISICAL_WRITE_TOKEN",
            "INFISICAL_CLIENT_ID",
            "INFISICAL_CLIENT_SECRET",
            "INFISICAL_AUTOMATION_CLIENT_ID",
            "INFISICAL_AUTOMATION_CLIENT_SECRET",
            "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID",
            "INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET",
            "INFISICAL_SHARED_CLIENT_ID",
            "INFISICAL_SHARED_CLIENT_SECRET",
            "WISE_RELAY_INFISICAL_TOKEN",
        )
    }
    COORDINATES = {
        "INFISICAL_PROJECT_ID": "preserved-project",
        "INFISICAL_READ_PATHS": foc.COOLIFY_TOKEN_PATH,
    }

    def credentials(self, text, mode=0o600):
        folder = self.home / ".config" / "fleet-tools"
        if folder.is_symlink():
            raise ValueError(f"refusing symlink: {folder}")
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = folder / "ops-control.env"
        path.write_text(text)
        os.chmod(path, mode)
        return path

    def pair_text(self):
        return "# fleet-ops-control\n" + f"{self.TOKEN_NAME}={self.VALUE}\n"

    def redeploy(self, environ=None):
        self.write_status(self.ROWS)
        environ = environ or {"PATH": "/usr/bin", "INFISICAL_TOKEN": "stale-token-from-env"}
        return self.run_main(
            ["server", "redeploy", UUID, "--yes", "--json"], self.ctx(environ=environ)
        )

    def read_call(self):
        return self.client.calls[-1]

    def test_file_scoped_token_reaches_only_the_read(self):
        self.credentials(self.pair_text())
        inherited = {
            "PATH": "/usr/bin",
            **self.SHARED_AUTH,
            **self.COORDINATES,
            self.TOKEN_NAME: self.PROCESS_VALUE,
        }
        code, ans = self.redeploy(inherited)
        # A server redeploy is submitted rather than run inline:  the merged code answers
        # "submitted" for that action, so the expectation follows the code.
        self.assertEqual((code, ans["result"]), (0, "submitted"), ans)
        name, path, env, token = self.read_call()
        self.assertEqual((name, path), (foc.COOLIFY_TOKEN_NAME, foc.COOLIFY_TOKEN_PATH))
        self.assertEqual(token, self.VALUE)
        self.assertNotIn(self.TOKEN_NAME, env)
        self.assertFalse(self.SHARED_AUTH.keys() & env.keys())
        text = json.dumps(ans) + (self.state / "ops-audit.jsonl").read_text()
        self.assertNotIn(self.VALUE, text)
        for argv, _env in self.runner.calls:
            self.assertNotIn(self.VALUE, " ".join(argv))
        # A systemctl child never sees it.
        self.runner.calls.clear()
        self.run_main(
            ["server", "stop", "fleet-server-status.timer", "--yes", "--json"],
            self.ctx(environ=inherited),
        )
        ((argv, env),) = self.runner.calls
        self.assertNotIn(self.TOKEN_NAME, env)
        self.assertFalse(self.SHARED_AUTH.keys() & env.keys())

    def test_a_hung_read_is_a_timeout_and_not_a_missing_token(self):
        """A hung Coolify read keeps its own signal:  it is not a broken credential."""
        self.client.hang = True
        inherited = {
            "PATH": "/usr/bin",
            **self.SHARED_AUTH,
            **self.COORDINATES,
            self.TOKEN_NAME: self.VALUE,
        }
        code, ans = self.redeploy(inherited)
        self.assertNotEqual(code, 0)
        self.assertEqual(ans.get("result"), "failed")
        self.assertIn("timed out", ans.get("detail", ""))
        self.assertEqual(ans.get("errorCode"), "timeout")
        self.assertNotIn("not available", ans.get("detail", ""))

    def test_the_read_carries_its_own_deadline(self):
        """The Coolify read is bounded:  the client gets the reader's timeout (Kody, PR #2308)."""
        inherited = {
            "PATH": "/usr/bin",
            **self.SHARED_AUTH,
            **self.COORDINATES,
            self.TOKEN_NAME: self.VALUE,
        }
        code, _ = self.redeploy(inherited)
        self.assertEqual(code, 0)
        self.assertEqual(self.client.timeouts[-1], foc.SECRET_TIMEOUT)

    def test_process_scoped_token_is_used_when_there_is_no_file(self):
        inherited = {
            "PATH": "/usr/bin",
            **self.SHARED_AUTH,
            **self.COORDINATES,
            self.TOKEN_NAME: self.VALUE,
        }
        code, _ = self.redeploy(inherited)
        self.assertEqual(code, 0)
        _name, _path, env, token = self.read_call()
        self.assertEqual(token, self.VALUE)
        self.assertNotIn(self.TOKEN_NAME, env)
        self.assertFalse(self.SHARED_AUTH.keys() & env.keys())
        self.runner.calls.clear()
        self.run_main(
            ["server", "stop", "fleet-server-status.timer", "--yes", "--json"],
            self.ctx(environ=inherited),
        )
        ((argv, env),) = self.runner.calls
        self.assertNotIn(self.TOKEN_NAME, env)
        self.assertFalse(self.SHARED_AUTH.keys() & env.keys())

    def test_no_file_and_no_process_token_fails_closed(self):
        self.client.refuse_empty_token = True
        code, ans = self.redeploy({"PATH": "/usr/bin", **self.SHARED_AUTH})
        self.assertNotEqual(code, 0)
        self.assertNotIn("synthetic-unrelated-credential", json.dumps(ans))

    def test_a_missing_binding_names_the_variable_and_the_file(self):
        code, ans = self.redeploy({"PATH": "/usr/bin", **self.SHARED_AUTH})
        self.assertEqual(code, 1)
        self.assertEqual(
            ans["detail"],
            "the Coolify token is missing: set FLEET_OPS_CONTROL_INFISICAL_TOKEN "
            "in the process environment or in $HOME/.config/fleet-tools/ops-control.env",
        )
        self.assertEqual(self.client.calls, [])  # the read never runs
        self.assertEqual(self.http_calls, [])

    def test_a_refused_grant_names_the_folder_the_operator_needs(self):
        self.client.refuse_scope = True
        inherited = {
            "PATH": "/usr/bin",
            **self.SHARED_AUTH,
            **self.COORDINATES,
            self.TOKEN_NAME: self.VALUE,
        }
        code, ans = self.redeploy(inherited)
        self.assertEqual(code, 1)
        self.assertTrue(
            ans["detail"].startswith("the Infisical reader refused the token"), ans["detail"]
        )
        self.assertEqual(self.http_calls, [])

    def test_a_status_that_is_an_int_subclass_keeps_its_meaning(self):
        """`http.HTTPStatus` is an int subclass,  so it keeps its own handling."""
        import http

        self.credentials(self.pair_text())
        code, ans = self.run_main(
            ["--check-token"], self.ctx(http_status=http.HTTPStatus.FORBIDDEN)
        )
        self.assertEqual((code, ans["result"]), (1, "failed"))
        self.assertIn("COOLIFY_DEPLOY_ONLY", ans["detail"])
        # The message carries the number an operator greps for,  not the enum name.
        self.assertIn("HTTP 403", ans["detail"])
        self.assertNotIn("HTTPStatus", ans["detail"])
        code, ans = self.run_main(
            ["--check-token"], self.ctx(http_status=http.HTTPStatus.TOO_MANY_REQUESTS)
        )
        self.assertEqual((code, ans["result"]), (1, "failed"))
        self.assertEqual(ans["errorCode"], "retryable")

    def test_a_status_that_is_not_a_status_is_a_no_answer(self):
        """An unexpected value from the HTTP seam must not crash the helper (Kody)."""
        self.credentials(self.pair_text())
        for status in (None, "oops", object()):
            with self.subTest(status=type(status).__name__):
                code, ans = self.run_main(["--check-token"], self.ctx(http_status=status))
                self.assertEqual((code, ans["result"]), (1, "failed"))
                self.assertEqual(ans["detail"], "Coolify did not answer")

    def test_a_truncated_error_body_still_answers_its_status(self):
        """A cut error body must not escape the request helper:  the status is what it needs."""
        import http.client
        import urllib.error

        class Cut(urllib.error.HTTPError):
            def read(self, *args):
                raise http.client.IncompleteRead(b"")

        error = Cut("http://127.0.0.1:8000/api/v1/deploy?uuid=x", 500, "Server Error", {}, None)
        try:
            with mock.patch("urllib.request.build_opener") as opener:
                opener.return_value.open.side_effect = error
                status, body = foc.http_request("http://127.0.0.1:8000/x", {}, "POST", 1)
        finally:
            error.close()
        self.assertEqual((status, body), (500, ""))

    def test_a_transient_coolify_answer_is_retryable_and_not_terminal(self):
        """A 408 or a 429 refused the deploy before it was applied,  so the run may be retried."""
        self.write_status(self.ROWS)
        for status in (408, 429):
            with self.subTest(status=status):
                code, ans = self.run_main(
                    ["server", "redeploy", UUID, "--yes", "--json"],
                    self.ctx(
                        environ={
                            "PATH": "/usr/bin",
                            **self.SHARED_AUTH,
                            **self.COORDINATES,
                            self.TOKEN_NAME: self.VALUE,
                        },
                        http_status=status,
                    ),
                )
                self.assertEqual((code, ans["result"]), (1, "failed"), ans)
                self.assertEqual(ans["errorCode"], "retryable")

    def test_a_provider_403_is_the_scope_remedy_and_not_the_generic_one(self):
        """The reader's exit code is not an HTTP status;  the provider status is."""
        self.client.refuse_status = 403
        inherited = {
            "PATH": "/usr/bin",
            **self.SHARED_AUTH,
            **self.COORDINATES,
            self.TOKEN_NAME: self.VALUE,
        }
        code, ans = self.redeploy(inherited)
        self.assertEqual(code, 1)
        self.assertTrue(
            ans["detail"].startswith("the Infisical reader refused the token"), ans["detail"]
        )
        self.assertEqual(self.http_calls, [])

    def test_the_reason_mapper_reads_the_provider_status_before_the_exit_code(self):
        refusal = FakeInfisical.SecretsError("token-verification-failed", provider_status=403)
        self.assertIn("refused the token", foc._infisical_coolify_read_reason(refusal))
        unavailable = FakeInfisical.SecretsError("token-verification-failed", provider_status=503)
        self.assertIn("failed", foc._infisical_coolify_read_reason(unavailable))
        # The exit code alone is not a status:  it must not read as a scope refusal.
        exit_code = FakeInfisical.SecretsError("token-verification-failed", code=4)
        self.assertNotIn("refused the token", foc._infisical_coolify_read_reason(exit_code))

    def test_a_shared_or_malformed_file_fails_before_the_read(self):
        cases = [
            (self.pair_text(), 0o640),
            (self.pair_text(), 0o604),
            ("INFISICAL_AUTOMATION_CLIENT_ID=only-half\n", 0o600),
            ('FLEET_OPS_CONTROL_INFISICAL_TOKEN="quoted"\n', 0o600),
            ("PATH=/tmp/evil\n", 0o600),
            ("FLEET_OPS_CONTROL_INFISICAL_TOKEN=a b\n", 0o600),
            (
                "FLEET_OPS_CONTROL_INFISICAL_TOKEN=st."
                + "x" * 20
                + "\nFLEET_OPS_CONTROL_INFISICAL_TOKEN=st."
                + "y" * 20
                + "\n",
                0o600,
            ),
            ("export FLEET_OPS_CONTROL_INFISICAL_TOKEN=st." + "x" * 25 + "\n", 0o600),
            ("# nothing\n", 0o600),
        ]
        for text, mode in cases:
            self.credentials(text, mode)
            self.client.calls.clear()
            code, _ans = self.redeploy()
            self.assertNotEqual(code, 0)
            self.assertEqual(self.client.calls, [])  # the read never runs
            self.assertEqual(self.http_calls, [])

    def test_a_symlinked_file_is_refused(self):
        real = self.home / "elsewhere.env"
        real.write_text(self.pair_text())
        os.chmod(real, 0o600)
        folder = self.home / ".config" / "fleet-tools"
        if folder.is_symlink():
            raise ValueError(f"refusing symlink: {folder}")
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        (folder / "ops-control.env").symlink_to(real)
        code, ans = self.redeploy()
        self.assertEqual((code, ans["detail"]), (1, "the Infisical credential file cannot be read"))

    def test_check_token_reads_the_token_and_asks_coolify_about_a_deploy(self):
        self.credentials(self.pair_text())
        code, ans = self.run_main(["--check-token"], self.ctx())
        self.assertEqual((code, ans["result"]), (0, "done"), ans)
        ((url, headers),) = self.http_calls
        self.assertEqual(
            url,
            f"http://127.0.0.1:8000/api/v1/deploy?uuid={foc.COOLIFY_CHECK_UUID}",
        )
        self.assertEqual(headers["Authorization"], "Bearer " + self.client.value)
        self.assertEqual(self.http_methods, ["POST"])
        self.assertNotIn(self.VALUE, json.dumps(ans))
        self.assertEqual(self.audit_rows(), [])
        self.assertEqual(self.read_call()[3], self.VALUE)

    def test_check_token_accepts_only_coolifys_own_not_found(self):
        # The nil uuid names no resource:  Coolify's own answer is the proof that the
        # token is accepted for a deploy.  Another not-found is not that proof.
        self.credentials(self.pair_text())
        code, ans = self.run_main(
            ["--check-token"], self.ctx(http_status=404, http_body="No resources found")
        )
        self.assertEqual((code, ans["result"]), (0, "done"), ans)
        code, ans = self.run_main(
            ["--check-token"], self.ctx(http_status=404, http_body="Not Found")
        )
        self.assertEqual((code, ans["detail"]), (1, "Coolify answered HTTP 404"))
        self.assertEqual(len(self.http_calls), 2)  # both probes reached the deploy route

    def test_check_token_failures(self):
        self.credentials(self.pair_text())
        self.client.value = ""
        code, ans = self.run_main(["--check-token"], self.ctx())
        self.assertEqual(
            (code, ans["detail"]),
            (
                1,
                (
                    "the Infisical read returned no usable COOLIFY_DEPLOY_ONLY; "
                    "check the secret name and the /coolify-deploy-only-token folder grant"
                ),
            ),
        )
        self.assertEqual(self.http_calls, [])
        self.client.value = TOKEN
        code, ans = self.run_main(["--check-token"], self.ctx(http_status=401))
        self.assertEqual(
            (code, ans["detail"]),
            (
                1,
                "Coolify refused the COOLIFY_DEPLOY_ONLY token (HTTP 401); "
                "rotate it in the /coolify-deploy-only-token folder",
            ),
        )
        code, ans = self.run_main(["--check-token"], self.ctx(http_status=429))
        self.assertEqual((code, ans["result"]), (1, "failed"))
        self.assertEqual(ans["errorCode"], "retryable")
        code, ans = self.run_main(["--check-token"], self.ctx("darwin"))
        self.assertEqual((code, ans["result"]), (2, "refused"))
        code, ans = self.run_main(["--check-token", "--json"], self.ctx())
        self.assertEqual((code, ans["result"]), (2, "refused"))


class SshGateTests(Base):
    def ssh(self, command, argv=("--from-ssh",)):
        environ = {"PATH": "/usr/bin"}
        if command is not None:
            environ["SSH_ORIGINAL_COMMAND"] = command
        return self.run_main(list(argv), self.ctx(environ=environ))

    def test_accepts_a_server_verb(self):
        code, ans = self.ssh("server restart fleet-server-status.timer --plan --json")
        self.assertEqual((code, ans["result"]), (0, "planned"))
        code, ans = self.ssh("server update fleet-cli --yes")
        self.assertEqual((code, ans["result"]), (0, "submitted"))

    def test_rejects_everything_else(self):
        for command in (
            None,
            "",
            "server restart fleet-server-status.timer --plan; id",
            "server restart fleet-server-status.timer --plan && id",
            "server restart fleet-server-status.timer --plan | sh",
            "server restart $(id).timer --plan",
            "server restart `id` --plan",
            "server restart 'fleet-server-status.timer' --plan",
            "server restart fleet-server-status.timer\n--plan",
            "server restart fleet-server-status.timer --plan\n",
            "server restart fleet-server-status.timer\n --plan",
            "--check-token",
            "server redeploy abc123def456 --check-token",
            "server restart fleet-server-status.timer",
            "server restart fleet-server-status.timer --plan --yes",
            "server restart fleet-server-status.timer --plan --plan",
            "server restart fleet-server-status.timer extra --plan",
            "server restart fleet-server-status.timer --plan --config=/tmp/x",
            "--plan server restart fleet-server-status.timer",
            "mac restart com.jay.fleet-tools-doctor --plan",
            "server restart sshd.service --plan",
            "server shell bash --plan",
            "x" * 300,
        ):
            code, ans = self.ssh(command)
            self.assertEqual((code, ans["result"]), (2, "refused"), command)
        self.assertEqual(self.runner.calls, [])

    def test_from_ssh_takes_no_other_arguments(self):
        code, ans = self.ssh("server update fleet-cli --plan", argv=("--from-ssh", "--json"))
        self.assertEqual(code, 2)
        code, ans = self.ssh(
            "server update fleet-cli --plan", argv=("server", "update", "fleet-cli", "--from-ssh")
        )
        self.assertEqual(code, 2)


class ResourceDispatchTests(Base):
    def enable(self):
        config = json.loads(self.config_path.read_text())
        config["server"]["resourcePolicy"] = True
        self.config_path.write_text(json.dumps(config))

    def test_resource_controls_require_explicit_allowlist(self):
        code, answer = self.run_main(
            ["server", "resource-status", "coding", "--plan", "--json"], self.ctx()
        )
        self.assertEqual((code, answer["result"]), (2, "refused"))
        self.assertEqual(self.runner.calls, [])

    def test_resource_allowlist_is_a_boolean(self):
        for value in (1, "true", [], None):
            config = json.loads(self.config_path.read_text())
            config["server"]["resourcePolicy"] = value
            with self.subTest(value=value), self.assertRaises(foc.Refused):
                foc.validate_config(config)

    def test_ssh_resource_dispatch_uses_the_bounded_handler(self):
        self.enable()
        target = "cpu-weight.50." + "a" * 64
        command = "server resource-policy " + target + " --plan --json"
        context = self.ctx(environ={"SSH_ORIGINAL_COMMAND": command})
        reply = {
            "ok": True,
            "verb": "server resource-policy",
            "target": target,
            "commands": [],
            "result": "planned",
            "detail": "bounded test",
        }
        with mock.patch("fleet_resource_control.handle", return_value=(reply, 0)) as handler:
            code, answer = self.run_main(["--from-ssh"], context)
        self.assertEqual((code, answer["result"]), (0, "planned"))
        handler.assert_called_once_with(context, "resource-policy", target, "plan")
        self.assertEqual(self.runner.calls, [])

    def test_resource_status_yes_is_refused_and_status_needs_no_writer(self):
        self.enable()
        context = self.ctx()
        context.resource_snapshot = dict
        with mock.patch(
            "fleet_resource_control.InfisicalStore",
            side_effect=__import__("fleet_resource_control").Refused("no writer"),
        ):
            code, answer = self.run_main(
                ["server", "resource-status", "coding", "--plan", "--json"], context
            )
            self.assertEqual(
                (code, answer["result"], answer["resourcePolicy"]["status"]),
                (0, "planned", "unavailable"),
            )
        code, answer = self.run_main(
            ["server", "resource-status", "coding", "--yes", "--json"], context
        )
        self.assertEqual((code, answer["result"]), (2, "refused"))
        self.assertEqual(self.runner.calls, [])

    def test_resource_ssh_rejects_shell_or_extra_arguments(self):
        target = "cpu-weight.50." + "a" * 64
        for suffix in (
            " --plan;id",
            " --plan --json extra",
            " --plan\n",
            " --plan --yes",
            " --plan --config=x",
        ):
            with self.subTest(suffix=suffix), self.assertRaises(foc.Refused):
                foc.parse_ssh_command("server resource-policy " + target + suffix)


class SeatInventoryDispatchTests(Base):
    """`server seat-inventory PLATFORM --plan`:  a read of what a platform has installed."""

    # Made up and assembled here so no token-shaped literal sits in the file.
    VALUE = "-".join(["not", "a", "real", "value", "must", "not", "appear"])

    def write_cursor_mcp(self):
        path = self.home / ".cursor" / "mcp.json"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "fleet-tools": {"command": "/bin/run", "env": {"T": self.VALUE}},
                        "hosted": {"url": "https://example.invalid/" + self.VALUE},
                    }
                }
            )
        )

    def test_the_plan_answers_with_names_and_counts_from_this_accounts_home(self):
        self.write_cursor_mcp()
        code, answer = self.run_main(
            ["server", "seat-inventory", "cursor", "--plan", "--json"], self.ctx()
        )
        self.assertEqual((code, answer["ok"], answer["result"]), (0, True, "planned"))
        self.assertEqual(answer["inventory"]["platform"], "cursor")
        mcp = [s for s in answer["inventory"]["sections"] if s["title"] == "MCP Servers"][0]
        self.assertEqual(
            [(i["name"], i["detail"]) for i in mcp["items"]],
            [("fleet-tools", "local command"), ("hosted", "remote")],
        )

    def test_no_value_from_a_config_file_reaches_the_answer(self):
        self.write_cursor_mcp()
        out = io.StringIO()
        foc.main(
            ["server", "seat-inventory", "cursor", "--plan", "--json"], ctx=self.ctx(), out=out
        )
        self.assertNotIn(self.VALUE, out.getvalue())

    def test_it_runs_no_command_takes_no_lock_and_writes_no_audit_row(self):
        code, _ = self.run_main(
            ["server", "seat-inventory", "claude", "--plan", "--json"], self.ctx()
        )
        self.assertEqual(code, 0)
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.audit_rows(), [])

    def test_it_needs_no_allowlist_entry(self):
        config = json.loads(self.config_path.read_text())
        config["server"] = {key: type(value)() for key, value in config["server"].items()}
        self.config_path.write_text(json.dumps(config))
        code, answer = self.run_main(
            ["server", "seat-inventory", "fx", "--plan", "--json"], self.ctx()
        )
        self.assertEqual((code, answer["result"]), (0, "planned"))

    def test_yes_is_refused_because_there_is_nothing_to_run(self):
        code, answer = self.run_main(
            ["server", "seat-inventory", "claude", "--yes", "--json"], self.ctx()
        )
        self.assertEqual((code, answer["result"]), (2, "refused"))
        self.assertEqual(self.runner.calls, [])
        # Like every refused `--yes`, the attempt is audited, and nothing else is.
        rows = self.audit_rows()
        self.assertEqual(
            [(r["verb"], r["result"]) for r in rows], [("server seat-inventory", "refused")]
        )

    def test_it_runs_on_the_server_only_like_every_server_verb(self):
        self.write_cursor_mcp()
        code, answer = self.run_main(
            ["server", "seat-inventory", "cursor", "--plan", "--json"], self.ctx(platform="darwin")
        )
        self.assertEqual((code, answer["result"]), (2, "refused"))
        self.assertNotIn("inventory", answer)

    def test_a_platform_that_is_not_known_is_refused(self):
        for target in ("nope", "CLAUDE", "..", "claude.x", "a" * 40):
            with self.subTest(target=target):
                code, answer = self.run_main(
                    ["server", "seat-inventory", target, "--plan", "--json"], self.ctx()
                )
                self.assertEqual((code, answer["result"]), (2, "refused"))

    def test_ssh_accepts_the_verb_and_rejects_shell_or_extra_arguments(self):
        words = foc.parse_ssh_command("server seat-inventory claude --plan --json")
        self.assertEqual(words[:3], ["server", "seat-inventory", "claude"])
        for suffix in (" --plan;id", " --plan --json extra", " --plan --yes", " --plan --home=/x"):
            with self.subTest(suffix=suffix), self.assertRaises(foc.Refused):
                foc.parse_ssh_command("server seat-inventory claude" + suffix)

    def test_over_ssh_the_answer_is_json_and_reads_the_account_home(self):
        self.write_cursor_mcp()
        context = self.ctx(
            environ={"SSH_ORIGINAL_COMMAND": "server seat-inventory cursor --plan --json"}
        )
        code, answer = self.run_main(["--from-ssh"], context)
        self.assertEqual((code, answer["result"]), (0, "planned"))
        self.assertEqual(answer["inventory"]["host"], "server")


class StatusReader:
    """Stands in for `run_bounded_read`: answers the one `docker exec` read of
    `server eavesdropper-status` the way the real reader would, and records what it was asked."""

    def __init__(self, status=0, out=b"", err=b""):
        self.status = status
        self.out = out
        self.err = err
        self.calls = []

    def __call__(self, argv, timeout=None, env=None, max_bytes=None):
        assert isinstance(argv, list) and all(isinstance(a, str) for a in argv)
        config = (env or {}).get("DOCKER_CONFIG", "")
        self.calls.append(
            {
                "argv": list(argv),
                "env": dict(env or {}),
                "timeout": timeout,
                "max_bytes": max_bytes,
                "config_dir": config,
                "config_is_empty_and_private": (
                    os.path.isdir(config)
                    and os.listdir(config) == []
                    and stat.S_IMODE(os.stat(config).st_mode) == 0o700
                ),
            }
        )
        over = max_bytes is not None and len(self.out) > max_bytes
        return self.status, (b"" if over else self.out), self.err, over


GOOD_MODULE = (
    "FROM = 'good'\n"
    "\n"
    "\n"
    "def reduce_status(status, now, instance):\n"
    "    return {'schema': 1, 'from': FROM}\n"
)


class EavesdropperStatusDispatchTests(Base):
    """`server eavesdropper-status server --plan`: a read-only reading of the eavesdropper."""

    # Made up and assembled here so no token-shaped literal sits in the file.
    VALUE = "".join(["aB3dE6g", "H9jK2mN", "5pQ8sT1", "vW4yZ7b", "C0eF"])
    PATH = "/" + "/".join(["home", "owner", "private", "place"])
    EMAIL = "owner" + "@" + "example.invalid"
    USER_ID = 918273645
    SESSION = "-".join(["0123abcd", "4567", "89ab", "cdef", "0123456789ab"])
    ARGV = [
        "docker",
        "exec",
        "--user",
        "simpletools",
        "eavesdropper",
        "/bin/cat",
        "/data/listener/status.json",
    ]
    VERB = ["server", "eavesdropper-status", "server", "--plan", "--json"]

    def setUp(self):
        super().setUp()
        # A copy of the real reducer beside a pretend helper, with modes the loader trusts,
        # whatever the modes of this working tree are (a lane on the server is group-writable).
        scripts = self.home / "scripts"
        scripts.mkdir()
        real = Path(HERE) / "reduced_status.py"
        (scripts / "reduced_status.py").write_bytes(real.read_bytes())
        (scripts / "reduced_status.py").chmod(0o644)
        scripts.chmod(0o755)
        self.enterContext(mock.patch.object(foc, "HELPER_DIR", scripts))

    def document(self, **changes):
        """What Daemon.status() emits, in the fields the reducer reads and some it must not."""
        seat = {
            "bot": "MA",
            "creds": "env",
            "connected": True,
            "cursor": self.USER_ID,
            "last_event": NOW - 30,
            "wake": "inbox",
            "routine": None,
            "pin": None,
            "claude": None,
            "provider": None,
            "quota": None,
            "wakes_24h": 3,
            "budget": {"wakes_per_day": 40},
            "jobs": 1,
            "running": None,
            "paused": False,
            "wakes_paused": False,
            "held_back": {"count": 2, "reasons": {"wakes_per_hour": 2}},
            "leases": [],
            "red": [],
        }
        document = {
            "pid": 7,
            "version": "1.2.3",
            "updated": NOW - 2,
            "instance": "server",
            "disabled": ["GROK"],
            "skipped_seats": {},
            "config_errors": [],
            "partition_file": self.PATH,
            "owner_user_id": self.USER_ID,
            "loop_guard": [],
            "pause": {},
            "seats": {"MA": seat},
        }
        document.update(changes)
        return document

    def reader(self, **kwargs):
        kwargs.setdefault("out", json.dumps(self.document()).encode())
        return StatusReader(**kwargs)

    def plan(self, reader=None, **ctx_args):
        context = self.ctx(**ctx_args)
        context.reader = reader or self.reader()
        return self.run_main(self.VERB, context)

    def test_the_plan_answers_with_the_reduced_status_after_one_fixed_read(self):
        reader = self.reader()
        code, answer = self.plan(reader)
        self.assertEqual(
            (code, answer["ok"], answer["result"], answer["verb"]),
            (0, True, "planned", "server eavesdropper-status"),
        )
        status = answer["status"]
        self.assertEqual((status["schema"], status["instance"]), (1, "server"))
        self.assertEqual(status["generated_at"], stamp(NOW))
        self.assertEqual(status["status_updated"], stamp(NOW - 2))
        self.assertEqual([seat["seat"] for seat in status["seats"]], ["MA"])
        self.assertEqual(status["seats"][0]["running"], "running")
        self.assertEqual(status["disabled"], ["GROK"])
        (call,) = reader.calls
        self.assertTrue(call["argv"][0].endswith("/docker"), call["argv"])
        self.assertEqual(call["argv"][1:], self.ARGV[1:])
        # The capture and the wait are bounded.
        self.assertEqual(call["max_bytes"], foc.EAVESDROPPER_STATUS_MAX_BYTES)
        self.assertEqual(call["timeout"], foc.EAVESDROPPER_READ_TIMEOUT)

    def test_the_docker_environment_is_pinned_with_an_empty_private_config(self):
        reader = self.reader()
        self.plan(reader)
        (call,) = reader.calls
        config = call["config_dir"]
        self.assertEqual(
            call["env"],
            {
                "PATH": "/usr/bin:/bin",
                "DOCKER_HOST": "unix:///var/run/docker.sock",
                "DOCKER_CONFIG": config,
                "HOME": config,
            },
        )
        self.assertTrue(call["config_is_empty_and_private"])
        self.assertFalse(os.path.exists(config), "the temporary config is removed afterwards")

    def test_nothing_from_the_callers_environment_reaches_docker(self):
        hostile = {
            "PATH": "/evil/bin",
            "DOCKER_HOST": "tcp://evil.invalid:2375",
            "DOCKER_CONFIG": "/evil/config",
            "DOCKER_CONTEXT": "evil",
            "DOCKER_TLS_VERIFY": "1",
            "DOCKER_CERT_PATH": "/evil/certs",
            "HOME": "/home/evil",
            "HTTP_PROXY": "http://evil.invalid",
            "SECRET_THING": "x" * 20,
        }
        reader = self.reader()
        code, answer = self.plan(reader, environ=hostile)
        self.assertEqual((code, answer["result"]), (0, "planned"))
        (call,) = reader.calls
        self.assertEqual(
            set(call["env"]), {"PATH", "DOCKER_HOST", "DOCKER_CONFIG", "HOME"}, call["env"]
        )
        self.assertEqual(call["env"]["PATH"], "/usr/bin:/bin")
        self.assertEqual(call["env"]["DOCKER_HOST"], "unix:///var/run/docker.sock")
        self.assertNotIn("evil", json.dumps(call["env"]))

    def test_the_answer_has_only_the_known_keys_and_no_sudo(self):
        reader = self.reader()
        _, answer = self.plan(reader)
        self.assertEqual(
            set(answer), {"ok", "verb", "target", "commands", "result", "detail", "status"}
        )
        self.assertEqual(answer["commands"], [])
        self.assertNotIn(foc.SUDO, [word for call in reader.calls for word in call["argv"]])

    def test_no_value_from_the_document_outside_the_reduced_fields_reaches_the_answer(self):
        seat = self.document()["seats"]["MA"]
        seat.update(
            bot=self.VALUE,
            creds=self.PATH,
            quota={"known": True, "exhausted": True, "reason": self.PATH + " " + self.EMAIL},
            leases=[
                {
                    "lease_id": self.SESSION,
                    "session_id": self.SESSION,
                    "platform": "claude-code",
                    "alive": True,
                    "why": self.PATH,
                    "letter": "A",
                    "title": "Letters Work: " + self.PATH + " for " + self.EMAIL + " " + self.VALUE,
                }
            ],
            red=[self.PATH, self.EMAIL, self.VALUE],
        )
        document = self.document(
            seats={"MA": seat},
            config_errors=[self.PATH, self.VALUE],
            skipped_seats={"X": [self.PATH + " " + self.VALUE]},
            pause={"*": {"by": self.EMAIL, "ts": NOW - 10, "wakes_only": False, "message_id": 5}},
        )
        out = io.StringIO()
        context = self.ctx()
        context.reader = StatusReader(out=json.dumps(document).encode())
        foc.main(self.VERB, ctx=context, out=out)
        text = out.getvalue()
        self.assertIn('"result": "planned"', text)
        for hidden in (self.VALUE, self.PATH, self.EMAIL, self.SESSION, str(self.USER_ID)):
            self.assertNotIn(hidden, text)
        self.assertNotIn("/data/listener", text)
        # Lease titles are never emitted, a plain one included, and there is no title key.
        self.assertNotIn("Letters Work", text)
        self.assertNotIn('"title"', text)
        (lease,) = json.loads(text)["status"]["seats"][0]["leases"]
        self.assertEqual(lease["letter"], "A")
        self.assertNotIn("title", lease)

    def test_the_operator_voice_block_is_read_and_a_bad_one_is_null(self):
        block = {
            "available": False,
            "code": "operator_credential_rejected",
            "since": "2026-11-07T20:00:00Z",
        }
        reader = self.reader(out=json.dumps(self.document(operator_voice=block)).encode())
        code, answer = self.plan(reader)
        self.assertEqual((code, answer["status"]["operator_voice"]), (0, block))
        hostile = {"available": self.PATH, "code": self.PATH, "since": self.EMAIL}
        reader = self.reader(out=json.dumps(self.document(operator_voice=hostile)).encode())
        code, answer = self.plan(reader)
        self.assertEqual(
            (code, answer["status"]["operator_voice"]),
            (0, {"available": None, "code": None, "since": None}),
        )
        self.assertNotIn(self.PATH, json.dumps(answer))
        # An older listener has no block at all, which reads as all null.
        code, answer = self.plan()
        self.assertEqual(
            answer["status"]["operator_voice"], {"available": None, "code": None, "since": None}
        )

    def test_it_takes_no_lock_and_writes_no_audit_row_for_a_plan(self):
        with mock.patch.object(foc, "action_lock", side_effect=AssertionError("lock taken")):
            code, answer = self.plan()
        self.assertEqual((code, answer["result"]), (0, "planned"))
        self.assertEqual(self.audit_rows(), [])
        self.assertFalse((self.state / "ops-control.lock").exists())

    def test_it_needs_no_allowlist_entry(self):
        config = json.loads(self.config_path.read_text())
        config["server"] = {key: type(value)() for key, value in config["server"].items()}
        self.config_path.write_text(json.dumps(config))
        code, answer = self.plan()
        self.assertEqual((code, answer["result"]), (0, "planned"))

    def test_a_missing_allowlist_refuses_it_like_every_other_verb(self):
        # The helper loads the allowlist before it dispatches any verb, so the file itself is
        # needed even though this verb reads no entry from it.
        self.config_path.unlink()
        reader = self.reader()
        code, answer = self.plan(reader)
        self.assertEqual((code, answer["result"]), (2, "refused"))
        self.assertNotIn("status", answer)
        self.assertEqual(reader.calls, [])

    def test_yes_is_refused_and_audited_and_runs_nothing(self):
        reader = self.reader()
        context = self.ctx()
        context.reader = reader
        code, answer = self.run_main(
            ["server", "eavesdropper-status", "server", "--yes", "--json"], context
        )
        self.assertEqual((code, answer["result"]), (2, "refused"))
        self.assertNotIn("status", answer)
        self.assertEqual(reader.calls, [])
        rows = self.audit_rows()
        self.assertEqual(
            [(r["verb"], r["result"]) for r in rows], [("server eavesdropper-status", "refused")]
        )

    def test_it_runs_on_the_server_only_like_every_server_verb(self):
        reader = self.reader()
        code, answer = self.plan(reader, platform="darwin")
        self.assertEqual((code, answer["result"]), (2, "refused"))
        self.assertNotIn("status", answer)
        self.assertEqual(reader.calls, [])

    def test_a_target_other_than_server_is_refused_and_runs_nothing(self):
        for target in ("nope", "mac", "SERVER", "..", "server.x", "a" * 40, "eavesdropper"):
            with self.subTest(target=target):
                reader = self.reader()
                context = self.ctx()
                context.reader = reader
                code, answer = self.run_main(
                    ["server", "eavesdropper-status", target, "--plan", "--json"], context
                )
                self.assertEqual((code, answer["result"]), (2, "refused"))
                self.assertEqual(reader.calls, [])

    def test_a_status_that_cannot_be_read_is_unavailable_with_a_reason_word_only(self):
        limit = foc.EAVESDROPPER_STATUS_MAX_BYTES
        daemon = b"Error response from daemon: "
        cases = (
            ("docker_unavailable", StatusReader(status=127)),
            ("timeout", StatusReader(status=124)),
            (
                "container_not_running",
                StatusReader(status=1, err=daemon + b"No such container: eavesdropper"),
            ),
            (
                "container_not_running",
                StatusReader(status=1, err=daemon + b"container 0123abcd is not running"),
            ),
            (
                "container_not_running",
                StatusReader(
                    status=1,
                    err=daemon + b"Container 0123abcd is restarting, wait until it is running",
                ),
            ),
            (
                "container_not_running",
                StatusReader(
                    status=1, err=b"ERROR RESPONSE FROM DAEMON: CONTAINER X IS NOT RUNNING"
                ),
            ),
            (
                "read_failed",
                StatusReader(status=1, err=b"cat: /data/listener/status.json: No such file"),
            ),
            (
                "read_failed",
                StatusReader(status=1, err=b"permission denied connecting to the docker socket"),
            ),
            ("read_failed", StatusReader(status=1, out=self.PATH.encode())),
            # A phrase after the bounded start of stderr is not looked for.
            ("read_failed", StatusReader(status=1, err=b"x" * 5000 + b" is not running")),
            ("too_large", StatusReader(out=b" " * (limit + 1))),
            ("not_json", StatusReader(out=b"not json " + self.PATH.encode())),
            ("not_json", StatusReader(out=b"[1, 2]")),
            ("not_json", StatusReader(out=b"")),
            ("not_json", StatusReader(out=b"\xff\xfe")),
            ("not_json", StatusReader(out=b"[" * 100000)),
        )
        for reason, reader in cases:
            with self.subTest(reason=reason, out=reader.out[:12], err=reader.err[:24]):
                code, answer = self.plan(reader)
                self.assertEqual(
                    (code, answer["ok"], answer["result"], answer["errorCode"]),
                    (1, False, "unavailable", reason),
                )
                self.assertEqual(answer["detail"], foc.EAVESDROPPER_UNAVAILABLE[reason])
                self.assertNotIn("status", answer)
                text = json.dumps(answer)
                for hidden in ("/data", self.PATH, "daemon", "0123abcd", "container: "):
                    self.assertNotIn(hidden, text)
                self.assertEqual(self.audit_rows(), [])

    def test_docker_failure_is_classified_from_known_phrases_only(self):
        for stderr, expected in (
            (b"Error response from daemon: No such container: x", "container_not_running"),
            (b"error response from daemon: container abc is not running", "container_not_running"),
            (
                b"Container abc is restarting, wait until the container is running",
                "container_not_running",
            ),
            (b"", "read_failed"),
            (None, "read_failed"),
            (b"\xff\xfe is not running", "container_not_running"),
            (b"something else entirely", "read_failed"),
            (b"x" * foc.DOCKER_STDERR_MAX + b"is not running", "read_failed"),
        ):
            with self.subTest(stderr=(stderr or b"")[:30]):
                self.assertEqual(foc._docker_failure(stderr), expected)

    def test_a_file_of_exactly_the_limit_is_read_and_one_byte_more_is_not(self):
        limit = foc.EAVESDROPPER_STATUS_MAX_BYTES
        base = json.dumps({"updated": NOW, "seats": {}, "pad": ""})
        exact = json.dumps({"updated": NOW, "seats": {}, "pad": "x" * (limit - len(base))})
        self.assertEqual(len(exact), limit)
        code, answer = self.plan(StatusReader(out=exact.encode()))
        self.assertEqual((code, answer["result"]), (0, "planned"))
        code, answer = self.plan(StatusReader(out=exact.encode() + b" "))
        self.assertEqual((code, answer["errorCode"]), (1, "too_large"))

    def with_module(self, text, mode=0o644, dir_mode=0o755):
        """The verb's plan with HELPER_DIR a folder holding `text` as the installed module."""
        folder = self.home / "installed"
        folder.mkdir(exist_ok=True)
        (folder / "reduced_status.py").write_text(text)
        (folder / "reduced_status.py").chmod(mode)
        folder.chmod(dir_mode)
        reader = self.reader()
        with (
            mock.patch.object(foc, "HELPER_DIR", folder),
            mock.patch.object(foc, "TRUSTED_MODULE_UID", os.getuid()),
        ):
            code, answer = self.plan(reader)
        return code, answer, reader

    def test_the_trusted_installed_module_is_the_one_that_reduces(self):
        code, answer, reader = self.with_module(GOOD_MODULE)
        self.assertEqual((code, answer["status"]), (0, {"schema": 1, "from": "good"}))
        self.assertEqual(len(reader.calls), 1)

    def test_a_missing_reduction_module_is_unavailable_and_runs_no_docker(self):
        empty = self.home / "empty"
        empty.mkdir()
        reader = self.reader()
        with mock.patch.object(foc, "HELPER_DIR", empty):
            code, answer = self.plan(reader)
        self.assertEqual(
            (code, answer["result"], answer["errorCode"]),
            (1, "unavailable", "module_unavailable"),
        )
        self.assertEqual(reader.calls, [])

    def test_an_untrusted_module_is_unavailable_and_runs_no_docker(self):
        for kind, kwargs in (
            ("file writable by others", {"mode": 0o666}),
            ("file writable by group", {"mode": 0o664}),
            ("folder writable by others", {"dir_mode": 0o757}),
            ("folder writable by group", {"dir_mode": 0o775}),
        ):
            with self.subTest(kind=kind):
                code, answer, reader = self.with_module(GOOD_MODULE, **kwargs)
                self.assertEqual(
                    (code, answer["result"], answer["errorCode"]),
                    (1, "unavailable", "module_unavailable"),
                )
                self.assertEqual(reader.calls, [])

    def test_a_module_that_cannot_load_or_raises_is_unavailable_not_an_exception(self):
        for text in (
            "def reduce_status(status, now, instance):\n    raise RuntimeError('boom')\n",
            "raise RuntimeError('does not load')\n",
            "raise SystemExit(3)\n",
            "x = 1\n",
            "def (:\n",
            "reduce_status = 5\n",
        ):
            with self.subTest(text=text):
                code, answer, _ = self.with_module(text)
                self.assertEqual(
                    (code, answer["result"], answer["errorCode"]),
                    (1, "unavailable", "module_unavailable"),
                )

    def test_ssh_accepts_the_verb_and_rejects_shell_or_extra_arguments(self):
        words = foc.parse_ssh_command("server eavesdropper-status server --plan --json")
        self.assertEqual(words[:3], ["server", "eavesdropper-status", "server"])
        for suffix in (" --plan;id", " --plan --json extra", " --plan --yes", " --path=/data"):
            with self.subTest(suffix=suffix), self.assertRaises(foc.Refused):
                foc.parse_ssh_command("server eavesdropper-status server" + suffix)
        for line in (
            "server eavesdropper-status server extra --plan --json",
            "server eavesdropper-status --plan --json",
            "mac eavesdropper-status server --plan --json",
        ):
            with self.subTest(line=line), self.assertRaises(foc.Refused):
                foc.parse_ssh_command(line)

    def test_over_ssh_the_answer_is_json_and_reads_the_servers_status(self):
        reader = self.reader()
        context = self.ctx(
            environ={"SSH_ORIGINAL_COMMAND": "server eavesdropper-status server --plan --json"},
        )
        context.reader = reader
        code, answer = self.run_main(["--from-ssh"], context)
        self.assertEqual((code, answer["result"]), (0, "planned"))
        self.assertEqual(answer["status"]["instance"], "server")
        self.assertEqual(len(reader.calls), 1)

    def test_over_ssh_a_yes_is_refused_before_anything_runs(self):
        reader = self.reader()
        context = self.ctx(
            environ={"SSH_ORIGINAL_COMMAND": "server eavesdropper-status server --yes --json"},
        )
        context.reader = reader
        code, answer = self.run_main(["--from-ssh"], context)
        self.assertEqual((code, answer["result"]), (2, "refused"))
        self.assertEqual(reader.calls, [])

    def test_the_default_reader_is_the_bounded_one(self):
        self.assertIs(foc.Context().reader, foc.run_bounded_read)

    def fake_docker(self, body):
        """An executable stand-in for docker, written as a Python script."""
        script = self.home / "docker"
        script.write_text("#!" + sys.executable + "\n" + body)
        script.chmod(0o755)
        return script

    def run_real(self, script, **patches):
        """The verb with the REAL reader, `script` as the docker binary, and the caller's
        environment full of things docker must not see."""
        environ = {"PATH": "/evil/bin", "DOCKER_HOST": "tcp://evil.invalid:1", "SECRET_THING": "s"}
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(foc, "DOCKER_CANDIDATES", (str(script),)))
            for name, value in patches.items():
                stack.enter_context(mock.patch.object(foc, name, value))
            return self.run_main(self.VERB, self.ctx(environ=environ))

    def test_with_the_real_reader_the_fake_docker_sees_the_pinned_argv_and_environment(self):
        record = self.home / "record.json"
        script = self.fake_docker(
            "import json, os, sys\n"
            "with open(%r, 'w') as handle:\n"
            "    json.dump({'argv': sys.argv[1:], 'env': dict(os.environ), 'cwd': os.getcwd(),\n"
            "               'config_entries': os.listdir(os.environ['DOCKER_CONFIG'])}, handle)\n"
            "sys.stdout.write(%r)\n" % (str(record), json.dumps(self.document()))
        )
        code, answer = self.run_real(script)
        self.assertEqual((code, answer["result"]), (0, "planned"), answer)
        seen = json.loads(record.read_text())
        self.assertEqual(seen["argv"], self.ARGV[1:])
        self.assertEqual(seen["cwd"], "/")
        self.assertEqual(seen["config_entries"], [])
        env = seen["env"]
        self.assertEqual(env["PATH"], "/usr/bin:/bin")
        self.assertEqual(env["DOCKER_HOST"], "unix:///var/run/docker.sock")
        self.assertEqual(env["HOME"], env["DOCKER_CONFIG"])
        self.assertNotIn("SECRET_THING", env)
        self.assertNotIn("evil", json.dumps(env))
        self.assertFalse(os.path.exists(env["DOCKER_CONFIG"]))

    def test_with_the_real_reader_a_huge_file_is_too_large_at_once_and_the_child_is_gone(self):
        pid_file = self.home / "pid"
        script = self.fake_docker(
            "import os, sys, time\n"
            "open(%r, 'w').write(str(os.getpid()))\n"
            "time.sleep(0.3)\n"
            "sys.stdout.buffer.write(b' ' * 3000000)\n"
            "sys.stdout.flush()\n"
            "time.sleep(60)\n" % str(pid_file)
        )
        started = time.monotonic()
        code, answer = self.run_real(script)
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual((code, answer["errorCode"]), (1, "too_large"))
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pid_file.read_text()), 0)

    def test_with_the_real_reader_a_hung_docker_times_out_and_the_child_is_gone(self):
        pid_file = self.home / "pid"
        script = self.fake_docker(
            "import os, time\nopen(%r, 'w').write(str(os.getpid()))\ntime.sleep(60)\n"
            % str(pid_file)
        )
        started = time.monotonic()
        code, answer = self.run_real(script, EAVESDROPPER_READ_TIMEOUT=1)
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual((code, answer["errorCode"]), (1, "timeout"))
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pid_file.read_text()), 0)

    def test_with_the_real_reader_a_stopped_container_is_told_apart_from_a_failed_read(self):
        for stderr, reason in (
            ("Error response from daemon: container abc is not running", "container_not_running"),
            (
                "Error response from daemon: No such container: eavesdropper",
                "container_not_running",
            ),
            ("cat: /data/listener/status.json: No such file or directory", "read_failed"),
        ):
            with self.subTest(reason=reason, stderr=stderr[:30]):
                script = self.fake_docker(
                    "import sys\nsys.stderr.write(%r)\nsys.exit(1)\n" % stderr
                )
                code, answer = self.run_real(script)
                self.assertEqual((code, answer["errorCode"]), (1, reason))
                self.assertNotIn("abc", json.dumps(answer))


class LocalStoreReader:
    """Stands in for `run_bounded_read` and for the container: checks the fixed `docker exec`
    argv of an Operator read, then runs the very program it carries with this interpreter
    (`-I`, as in the container) against fixture places instead of the container's own."""

    def __init__(self, places, rewrite=None):
        self.places = [str(place) for place in places]
        self.rewrite = rewrite
        self.calls = []

    def __call__(self, argv, timeout=None, env=None, max_bytes=None):
        self.calls.append(list(argv))
        assert argv[1:8] == [
            "exec",
            "--user",
            "simpletools",
            "eavesdropper",
            "/usr/local/bin/python3",
            "-I",
            "-c",
        ], argv
        program = argv[8]
        if self.rewrite is not None:
            old, new = self.rewrite
            assert program.count(old) == 1, old
            program = program.replace(old, new)
        done = subprocess.run(
            [sys.executable, "-I", "-c", program] + self.places,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
            check=False,
            cwd="/",
            env={"PATH": "/usr/bin:/bin"},
        )
        over = max_bytes is not None and len(done.stdout) > max_bytes
        return done.returncode, (b"" if over else done.stdout), done.stderr, over


class OperatorReadTests(Base):
    """`server operator-sessions server --plan` and `server operator-wakes server --plan`:
    read-only readings of the server Operator's session registry and wake records."""

    # Made up and assembled here so no token-shaped literal sits in the file.
    VALUE = "".join(["aB3dE6g", "H9jK2mN", "5pQ8sT1", "vW4yZ7b", "C0eF"])
    PATH = "/" + "/".join(["home", "owner", "private", "place"])
    EMAIL = "owner" + "@" + "example.invalid"
    SESSION = "-".join(["0123abcd", "4567", "89ab", "cdef", "0123456789ab"])
    BODY = "please read this private message body"
    VERBS = ("operator-sessions", "operator-wakes")
    KEYS = {"operator-sessions": "sessions", "operator-wakes": "wakes"}
    PLACES = {
        "operator-sessions": ["/data/operator/registry.sqlite3"],
        "operator-wakes": ["/data", "/app/scripts"],
    }
    HIDDEN = (VALUE, PATH, EMAIL, SESSION, BODY)
    ISO = "2026-11-11T18:00:00.123Z"

    def sessions_document(self):
        """What the sessions program prints: the counts and one list per live session."""
        issues = json.dumps([{"id": "AFC-704", "seen_at": self.ISO}, {"id": "OPS-1048"}])
        return {
            "counts": [["active", 2], ["closed", 5]],
            "rows": [
                [
                    "CLAUDE",
                    "claude",
                    "mac",
                    "active",
                    "none",
                    self.ISO,
                    self.ISO,
                    "II",
                    2,
                    "Port naming follow-ups",
                    "ai-fleet",
                    issues,
                ],
                ["CODEX", "codex", "server", "active", "code-supported", self.ISO, self.ISO]
                + [None, None, None, None, None],
            ],
        }

    def wakes_document(self):
        """What the wakes program prints for one seat, plus one seat it could not read."""
        return {
            "seat_count": 2,
            "seats": [
                {
                    "seat": "CLAUDE",
                    "recent": {
                        "total": 3,
                        "by_state": {"done": 2, "held_back": 1},
                        "rows": [
                            {
                                "wake_id": "w-1",
                                "state": "held_back",
                                "ts": NOW - 60,
                                "dm": False,
                                "owner": True,
                                "catch_up": False,
                                "reason": "wakes_per_hour",
                                "trigger_ids": [639558944],
                            }
                        ],
                    },
                    "held_back": {
                        "count": 1,
                        "lost": 0,
                        "reasons": {"wakes_per_hour": 1},
                        "rows": [
                            {
                                "message_id": 639558944,
                                "at": NOW - 60,
                                "reason": "wakes_per_hour",
                                "dm": False,
                            }
                        ],
                    },
                    "owner_queue": {
                        "pending": 1,
                        "rows": [{"seq": 4, "ts": NOW - 30, "kind": "question", "risk": "high"}],
                    },
                }
            ],
            "unreadable": ["GROK"],
        }

    def document(self, verb):
        return self.sessions_document() if verb == "operator-sessions" else self.wakes_document()

    def plan(self, verb, reader=None, argv=None, **ctx_args):
        context = self.ctx(**ctx_args)
        context.reader = reader or StatusReader(out=json.dumps(self.document(verb)).encode())
        return self.run_main(argv or ["server", verb, "server", "--plan", "--json"], context)

    def each(self):
        for verb in self.VERBS:
            with self.subTest(verb=verb):
                yield verb, StatusReader(out=json.dumps(self.document(verb)).encode())

    def test_the_plan_reads_once_with_one_fixed_argv_and_bounds(self):
        for verb, reader in self.each():
            code, answer = self.plan(verb, reader)
            self.assertEqual(
                (code, answer["ok"], answer["result"], answer["verb"], answer["target"]),
                (0, True, "planned", f"server {verb}", "server"),
            )
            (call,) = reader.calls
            argv = call["argv"]
            self.assertTrue(argv[0].endswith("/docker"), argv)
            self.assertEqual(
                argv[1:8],
                [
                    "exec",
                    "--user",
                    "simpletools",
                    "eavesdropper",
                    "/usr/local/bin/python3",
                    "-I",
                    "-c",
                ],
            )
            self.assertEqual(argv[8], foc.OPERATOR_READS[verb][0])
            self.assertEqual(argv[9:], self.PLACES[verb])
            self.assertEqual(call["max_bytes"], foc.OPERATOR_READ_MAX_BYTES)
            self.assertEqual(call["timeout"], foc.OPERATOR_READ_TIMEOUT)
            self.assertNotIn(foc.SUDO, argv)

    def test_the_programs_are_constants_that_compile_and_name_no_secret_column(self):
        for verb in self.VERBS:
            with self.subTest(verb=verb):
                program = foc.OPERATOR_READS[verb][0]
                compile(program, verb, "exec")
                self.assertNotIn("__", program.replace("__name__", ""))
        sessions = foc.OPERATOR_SESSIONS_PROGRAM
        for column in ("native_session_id", "thread_link", "apple_note_link"):
            self.assertNotIn(column, sessions)
        self.assertIn("mode=ro", sessions)
        # The seat folders sit directly under the daemon's state root, beside `listener/`.
        self.assertEqual(
            foc.OPERATOR_STATE_ROOT,
            os.path.dirname(foc.EAVESDROPPER_STATUS_PATH)[: -len("/listener")],
        )
        self.assertEqual(
            foc.OPERATOR_REGISTRY_PATH, foc.OPERATOR_STATE_ROOT + "/operator/registry.sqlite3"
        )
        wakes = foc.OPERATOR_WAKES_PROGRAM
        for key in ('"body"', '"title"', '"topic"', '"channel"', "sender", "zulip_link", '"note"'):
            self.assertNotIn(key, wakes)

    def test_the_docker_environment_is_pinned_and_nothing_of_the_callers_reaches_it(self):
        hostile = {
            "PATH": "/evil/bin",
            "DOCKER_HOST": "tcp://evil.invalid:2375",
            "DOCKER_CONFIG": "/evil/config",
            "DOCKER_CONTEXT": "evil",
            "HOME": "/home/evil",
            "PYTHONPATH": "/evil/python",
            "SECRET_THING": "x" * 20,
        }
        for verb, reader in self.each():
            code, answer = self.plan(verb, reader, environ=hostile)
            self.assertEqual((code, answer["result"]), (0, "planned"))
            (call,) = reader.calls
            config = call["config_dir"]
            self.assertEqual(
                call["env"],
                {
                    "PATH": "/usr/bin:/bin",
                    "DOCKER_HOST": "unix:///var/run/docker.sock",
                    "DOCKER_CONFIG": config,
                    "HOME": config,
                },
            )
            self.assertTrue(call["config_is_empty_and_private"])
            self.assertFalse(os.path.exists(config), "the temporary config is removed afterwards")
            self.assertNotIn("evil", json.dumps(call["argv"]))

    def test_it_refuses_without_plan_and_runs_nothing(self):
        for verb, reader in self.each():
            code, answer = self.plan(verb, reader, argv=["server", verb, "server", "--json"])
            self.assertEqual((code, answer["result"]), (2, "refused"))
            self.assertNotIn(self.KEYS[verb], answer)
            self.assertEqual(reader.calls, [])
            self.assertEqual(self.audit_rows(), [])

    def test_yes_is_refused_and_audited_and_runs_nothing(self):
        for verb, reader in self.each():
            code, answer = self.plan(
                verb, reader, argv=["server", verb, "server", "--yes", "--json"]
            )
            self.assertEqual((code, answer["result"]), (2, "refused"))
            self.assertNotIn(self.KEYS[verb], answer)
            self.assertEqual(reader.calls, [])
            rows = self.audit_rows()
            self.assertEqual((rows[-1]["verb"], rows[-1]["result"]), (f"server {verb}", "refused"))

    def test_any_extra_argument_is_refused_and_runs_nothing(self):
        for verb, reader in self.each():
            for extra in (
                ["server", verb, "server", "extra", "--plan", "--json"],
                ["server", verb, "server", "--plan", "--json", "--limit=5"],
                ["server", verb, "server", "--plan", "--json", "--db", "/tmp/x"],
                ["server", verb, "server", "--plan", "--yes", "--json"],
                ["server", verb, "--plan", "--json"],
            ):
                code, answer = self.plan(verb, reader, argv=extra)
                self.assertEqual((code, answer["result"]), (2, "refused"), extra)
            self.assertEqual(reader.calls, [])

    def test_a_target_other_than_server_is_refused_and_runs_nothing(self):
        for verb, reader in self.each():
            for target in ("nope", "mac", "SERVER", "..", "server.x", "a" * 40, self.PATH):
                code, answer = self.plan(
                    verb, reader, argv=["server", verb, target, "--plan", "--json"]
                )
                self.assertEqual((code, answer["result"]), (2, "refused"), target)
            self.assertEqual(reader.calls, [])

    def test_it_runs_on_the_server_only_like_every_server_verb(self):
        for verb, reader in self.each():
            code, answer = self.plan(verb, reader, platform="darwin")
            self.assertEqual((code, answer["result"]), (2, "refused"))
            self.assertEqual(reader.calls, [])

    def test_the_ssh_gate_accepts_the_plan_and_refuses_anything_more(self):
        for verb, reader in self.each():
            good = f"server {verb} server --plan --json"
            code, answer = self.plan(
                verb,
                reader,
                argv=["--from-ssh"],
                environ={"PATH": "/usr/bin", "SSH_ORIGINAL_COMMAND": good},
            )
            self.assertEqual((code, answer["result"]), (0, "planned"))
            self.assertEqual(len(reader.calls), 1)
            for bad in (
                f"server {verb} server extra --plan",
                f"server {verb} server --plan --db=/tmp/x",
                f"server {verb} server --plan; id",
                f"server {verb} server",
                f"server {verb} server --yes",
                f"server {verb} mac --plan",
            ):
                code, answer = self.plan(
                    verb,
                    reader,
                    argv=["--from-ssh"],
                    environ={"PATH": "/usr/bin", "SSH_ORIGINAL_COMMAND": bad},
                )
                self.assertEqual((code, answer["result"]), (2, "refused"), bad)
            self.assertEqual(len(reader.calls), 1)

    def test_the_muster_route_does_not_offer_them(self):
        backend = foc._MusterBackend(self.ctx(), None)
        for verb in self.VERBS:
            self.assertFalse(backend.target_ok(verb, "server"))

    def test_it_takes_no_lock_writes_no_audit_row_and_needs_no_allowlist_entry(self):
        config = json.loads(self.config_path.read_text())
        config["server"] = {key: type(value)() for key, value in config["server"].items()}
        self.config_path.write_text(json.dumps(config))
        for verb, reader in self.each():
            with mock.patch.object(foc, "action_lock", side_effect=AssertionError("lock taken")):
                code, answer = self.plan(verb, reader)
            self.assertEqual((code, answer["result"]), (0, "planned"))
            self.assertEqual(self.audit_rows(), [])
            self.assertFalse((self.state / "ops-control.lock").exists())

    def test_a_missing_allowlist_refuses_them_like_every_other_verb(self):
        self.config_path.unlink()
        for verb, reader in self.each():
            code, answer = self.plan(verb, reader)
            self.assertEqual((code, answer["result"]), (2, "refused"))
            self.assertEqual(reader.calls, [])

    def test_the_answer_has_only_the_known_keys(self):
        for verb, reader in self.each():
            _, answer = self.plan(verb, reader)
            self.assertEqual(
                set(answer),
                {"ok", "verb", "target", "commands", "result", "detail", self.KEYS[verb]},
            )
            self.assertEqual(answer["commands"], [])

    def test_a_store_that_cannot_be_read_is_unavailable_with_a_reason_word_only(self):
        daemon = b"Error response from daemon: "
        big = b"x" * (foc.OPERATOR_READ_MAX_BYTES + 1)
        cases = (
            ("docker_unavailable", StatusReader(status=127)),
            ("timeout", StatusReader(status=124)),
            (
                "container_not_running",
                StatusReader(status=1, err=daemon + b"No such container: eavesdropper"),
            ),
            ("read_failed", StatusReader(status=1, err=b"Traceback " + self.PATH.encode())),
            ("read_failed", StatusReader(status=126, err=b"executable file not found")),
            ("too_large", StatusReader(out=big)),
            ("not_json", StatusReader(out=b"not json " + self.PATH.encode())),
            ("not_json", StatusReader(out=b"[1, 2]")),
            ("not_json", StatusReader(out=b"")),
            ("store_missing", StatusReader(out=b'{"error": "store_missing"}')),
            ("store_busy", StatusReader(out=b'{"error": "store_busy"}')),
            ("store_recovering", StatusReader(out=b'{"error": "store_recovering"}')),
            ("timeout", StatusReader(out=b'{"error": "timeout"}')),
            ("reader_failed", StatusReader(out=b'{"error": "reader_failed"}')),
            ("reader_failed", StatusReader(out=b'{"error": ["store_busy"]}')),
            ("reader_failed", StatusReader(out=json.dumps({"error": self.PATH}).encode())),
        )
        for verb in self.VERBS:
            for word, reader in cases:
                with self.subTest(verb=verb, word=word):
                    out = io.StringIO()
                    context = self.ctx()
                    context.reader = reader
                    code = foc.main(["server", verb, "server", "--plan", "--json"], context, out)
                    text = out.getvalue()
                    answer = json.loads(text)
                    self.assertEqual(
                        (code, answer["ok"], answer["result"], answer["errorCode"]),
                        (1, False, "unavailable", word),
                    )
                    self.assertEqual(answer["detail"], foc.OPERATOR_UNAVAILABLE[word])
                    self.assertNotIn(self.KEYS[verb], answer)
                    for hidden in (self.PATH, "/data/", "Traceback", "daemon", "sqlite"):
                        self.assertNotIn(hidden, text)
        self.assertEqual(self.audit_rows(), [])

    def test_the_sessions_answer_has_the_documented_shape(self):
        code, answer = self.plan("operator-sessions")
        self.assertEqual(code, 0)
        self.assertEqual(
            answer["sessions"],
            {
                "schema": 1,
                "generated_at": stamp(NOW),
                "instance": "server",
                "counts": {"active": 2, "closed": 5},
                "truncated": False,
                "dropped": 0,
                "sessions": [
                    {
                        "letter": "II",
                        "generation": 2,
                        "seat": "CLAUDE",
                        "platform": "claude",
                        "host": "mac",
                        "host_code": "M",
                        "status": "active",
                        "wake": "none",
                        "registered_at": "2026-11-11T18:00:00Z",
                        "last_seen_at": "2026-11-11T18:00:00Z",
                        "title": "Port naming follow-ups",
                        "project": "ai-fleet",
                        "issues": ["AFC-704", "OPS-1048"],
                    },
                    {
                        "letter": None,
                        "generation": None,
                        "seat": "CODEX",
                        "platform": "codex",
                        "host": "server",
                        "host_code": "S",
                        "status": "active",
                        "wake": "code-supported",
                        "registered_at": "2026-11-11T18:00:00Z",
                        "last_seen_at": "2026-11-11T18:00:00Z",
                        "title": None,
                        "project": None,
                        "issues": [],
                    },
                ],
            },
        )

    def test_the_wakes_answer_has_the_documented_shape(self):
        code, answer = self.plan("operator-wakes")
        self.assertEqual(code, 0)
        self.assertEqual(
            answer["wakes"],
            {
                "schema": 1,
                "generated_at": stamp(NOW),
                "instance": "server",
                "window_hours": 24,
                "totals": {"recent": 3, "held_back": 1, "held_back_lost": 0, "owner_queue": 1},
                "truncated": False,
                "seats": [
                    {
                        "seat": "CLAUDE",
                        "recent": {
                            "total": 3,
                            "by_state": {"done": 2, "held_back": 1},
                            "rows": [
                                {
                                    "wake_id": "w-1",
                                    "state": "held_back",
                                    "at": stamp(NOW - 60),
                                    "reason": "wakes_per_hour",
                                    "dm": False,
                                    "owner": True,
                                    "catch_up": False,
                                    "delivered": None,
                                    "receipt_status": None,
                                    "receipt_at": None,
                                    "message_ids": [639558944],
                                }
                            ],
                        },
                        "held_back": {
                            "count": 1,
                            "lost": 0,
                            "reasons": {"wakes_per_hour": 1},
                            "rows": [
                                {
                                    "message_id": 639558944,
                                    "at": stamp(NOW - 60),
                                    "reason": "wakes_per_hour",
                                    "dm": False,
                                }
                            ],
                        },
                        "owner_queue": {
                            "pending": 1,
                            "rows": [
                                {
                                    "seq": 4,
                                    "at": stamp(NOW - 30),
                                    "kind": "question",
                                    "risk": "high",
                                }
                            ],
                        },
                    }
                ],
                "unreadable": ["GROK"],
            },
        )

    # The reducer allowlist: every key an answer may hold, and the shape every string must have.
    ALLOWED_KEYS = {
        "sessions": {
            "schema", "generated_at", "instance", "counts", "active", "closed", "truncated",
            "dropped", "sessions", "letter", "generation", "seat", "platform", "host",
            "host_code", "status", "wake", "registered_at", "last_seen_at", "title", "project",
            "issues",
        },
        "wakes": {
            "schema", "generated_at", "instance", "window_hours", "totals", "recent",
            "held_back", "held_back_lost", "owner_queue", "truncated", "seats", "seat", "total",
            "by_state", "rows", "wake_id", "state", "at", "reason", "dm", "owner", "catch_up",
            "delivered", "receipt_status", "receipt_at",
            "message_ids", "count", "lost", "reasons", "message_id", "pending", "seq", "kind",
            "risk", "unreadable",
        },
    }  # fmt: skip
    STRING_SHAPES = (
        foc.OPERATOR_SEAT_RE,
        foc.OPERATOR_PLATFORM_RE,
        foc.OPERATOR_ISSUE_RE,
        foc.OPERATOR_WORD_RE,
        foc.OPERATOR_WAKE_ID_RE,
        foc.re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"),
        foc.re.compile(r"code-supported"),
    )

    def assert_allowlisted(self, value, keys, free_keys=False, free_text=False):
        """Every key is a known one (or, under a counts object, a code word), every string has
        one of the known shapes (a title or a project is free text, only capped), and every
        other value is a bool, an int or null."""
        if isinstance(value, dict):
            for key, inner in value.items():
                if free_keys:
                    self.assertRegex(key, r"\A[a-z][a-z0-9_]{0,39}\Z")
                else:
                    self.assertIn(key, keys)
                self.assert_allowlisted(
                    inner, keys, key in ("by_state", "reasons"), key in ("title", "project")
                )
        elif isinstance(value, list):
            for inner in value:
                self.assert_allowlisted(inner, keys)
        elif isinstance(value, str):
            if free_text:
                self.assertLessEqual(len(value), 200)
            else:
                self.assertTrue(any(shape.fullmatch(value) for shape in self.STRING_SHAPES), value)
                self.assertLessEqual(len(value), 80)
        else:
            self.assertTrue(value is None or isinstance(value, (bool, int)), value)

    def hostile(self, value):
        """`value` with every string replaced by one that carries a path, an email, a key-shaped
        run, a session id and a message body, and with keys no answer may hold added to every
        object."""
        bad = " ".join(self.HIDDEN)
        if isinstance(value, dict):
            changed = {key: self.hostile(inner) for key, inner in value.items()}
            changed.update(
                title=bad, body=bad, topic=bad, native_session_id=self.SESSION, zulip_link=bad
            )
            changed[bad] = 1
            return changed
        if isinstance(value, list):
            return [self.hostile(inner) for inner in value] + [bad, {"seat": bad, "id": bad}]
        if isinstance(value, str):
            return bad
        return value

    def test_the_output_passes_the_reducer_allowlist(self):
        for verb in self.VERBS:
            for name, document in (
                ("real", self.document(verb)),
                ("hostile", self.hostile(self.document(verb))),
            ):
                with self.subTest(verb=verb, document=name):
                    out = io.StringIO()
                    context = self.ctx()
                    context.reader = StatusReader(out=json.dumps(document).encode())
                    code = foc.main(["server", verb, "server", "--plan", "--json"], context, out)
                    text = out.getvalue()
                    self.assertEqual(code, 0)
                    key = self.KEYS[verb]
                    payload = json.loads(text)[key]
                    self.assert_allowlisted(payload, self.ALLOWED_KEYS[key])
                    stripped = text
                    if verb == "operator-sessions" and name == "hostile":
                        # A title or a project is free text, passed through only sanitized:
                        # hidden strings may survive inside it, and nowhere else.
                        for session in payload["sessions"]:
                            for free in ("title", "project"):
                                if session.get(free):
                                    stripped = stripped.replace(json.dumps(session[free]), "null")
                    for hidden in self.HIDDEN + ("/data/", '"body"', '"topic"'):
                        self.assertNotIn(hidden, stripped)

    def test_a_hostile_value_is_dropped_and_never_repaired(self):
        document = self.sessions_document()
        row = document["rows"][0]
        row[1] = self.PATH  # platform
        row[2] = "laptop"  # host
        row[3] = "active; " + self.BODY
        row[5] = "yesterday"
        row[7] = "II " + self.SESSION
        row[8] = True
        row[11] = json.dumps([{"id": self.PATH}, {"id": "AFC-704"}, {"id": "AFC-704"}, 7])
        document["rows"].append([self.EMAIL] + row[1:])  # a seat that is not a seat name
        document["rows"].append(["CLAUDE"])  # a short row
        document["counts"] = [["active", "many"], [self.PATH, 3], ["closed", True]]
        _, answer = self.plan("operator-sessions", StatusReader(out=json.dumps(document).encode()))
        sessions = answer["sessions"]
        self.assertEqual(sessions["counts"], {"active": None, "closed": None})
        self.assertEqual((len(sessions["sessions"]), sessions["dropped"]), (2, 2))
        first = sessions["sessions"][0]
        self.assertEqual(
            [first[k] for k in ("platform", "host", "host_code", "status", "registered_at")],
            [None] * 5,
        )
        self.assertEqual((first["letter"], first["generation"]), (None, None))
        self.assertEqual(first["issues"], ["AFC-704"])

    def test_a_failed_wakes_free_text_reason_is_never_answered(self):
        document = self.wakes_document()
        row = document["seats"][0]["recent"]["rows"][0]
        row.update(state="failed", reason="timeout")
        _, answer = self.plan("operator-wakes", StatusReader(out=json.dumps(document).encode()))
        (kept,) = answer["wakes"]["seats"][0]["recent"]["rows"]
        self.assertEqual((kept["state"], kept["reason"]), ("failed", None))

    def test_a_wakes_outcome_fields_are_passed_through(self):
        document = self.wakes_document()
        row = document["seats"][0]["recent"]["rows"][0]
        row.update(delivered=False, receipt_status="unconfirmed", receipt_at=1700000000)
        _, answer = self.plan("operator-wakes", StatusReader(out=json.dumps(document).encode()))
        (kept,) = answer["wakes"]["seats"][0]["recent"]["rows"]
        self.assertEqual(
            (kept["delivered"], kept["receipt_status"], kept["receipt_at"]),
            (False, "unconfirmed", stamp(1700000000)),
        )

    def test_the_lists_are_capped(self):
        document = self.sessions_document()
        document["rows"] = [document["rows"][0]] * (foc.OPERATOR_MAX_SESSIONS + 50)
        document["counts"] = [["active", foc.OPERATOR_MAX_SESSIONS + 50]]
        _, answer = self.plan("operator-sessions", StatusReader(out=json.dumps(document).encode()))
        self.assertEqual(len(answer["sessions"]["sessions"]), foc.OPERATOR_MAX_SESSIONS)
        self.assertTrue(answer["sessions"]["truncated"])
        document = self.wakes_document()
        seat = document["seats"][0]
        seat["recent"]["rows"] = seat["recent"]["rows"] * 12
        seat["recent"]["rows"][0]["trigger_ids"] = list(range(1, 31))
        document["seats"] = [dict(seat, seat="S%d" % n) for n in range(foc.OPERATOR_MAX_SEATS + 9)]
        document["seat_count"] = foc.OPERATOR_MAX_SEATS + 9
        _, answer = self.plan("operator-wakes", StatusReader(out=json.dumps(document).encode()))
        wakes = answer["wakes"]
        self.assertEqual(len(wakes["seats"]), foc.OPERATOR_MAX_SEATS)
        self.assertTrue(wakes["truncated"])
        rows = wakes["seats"][0]["recent"]["rows"]
        self.assertEqual(len(rows), foc.OPERATOR_MAX_ROWS)
        self.assertEqual(len(rows[0]["message_ids"]), foc.OPERATOR_MAX_MESSAGE_IDS)

    def test_the_reducers_never_raise_on_a_document_of_the_wrong_shape(self):
        junk = (
            {},
            {"rows": 7, "counts": "x", "seats": {"a": 1}, "unreadable": 3, "seat_count": "9"},
            {"rows": [None, 5, "x", [], [None] * 10], "counts": [None, [1], ["active"]]},
            {"seats": [None, 5, [], {"seat": 5}, {"seat": "MA", "recent": 3, "held_back": []}]},
            {"seats": [{"seat": "MA", "recent": {"rows": [None, 1, {"wake_id": 5}, {}]}}]},
            {"seats": [{"seat": "MA", "recent": {"total": float("inf"), "by_state": [1]}}]},
            {"rows": [["MA", 1, 2, 3, 4, 5, 6, 7, 8, "[" * 5000]]},
            {"rows": [["MA", None, None, None, None, None, None, None, 1e400, "{"]]},
        )
        for verb in self.VERBS:
            for document in junk:
                with self.subTest(verb=verb, document=str(document)[:60]):
                    reduced = foc.OPERATOR_REDUCERS[verb](document, NOW)
                    self.assertEqual(reduced["schema"], 1)
                    key = self.KEYS[verb]
                    self.assert_allowlisted(reduced, self.ALLOWED_KEYS[key])
                    json.dumps(reduced)

    def test_a_time_outside_2000_to_2100_or_not_a_number_is_null(self):
        for value in (0, -5, 1e12, float("nan"), float("inf"), "1800000000", True, None, [NOW]):
            self.assertIsNone(foc._operator_epoch(value), value)
        self.assertEqual(foc._operator_epoch(NOW), stamp(NOW))
        for value in ("2026-11-11", "2026-11-11T18:00:00", "2026-11-11T18:00:00+05:00", 7):
            self.assertIsNone(foc._operator_iso(value), value)
        self.assertEqual(foc._operator_iso("2026-11-11T18:00:00+00:00"), "2026-11-11T18:00:00Z")


@unittest.skipUnless(sys.version_info >= (3, 11), "the Operator's own modules need Python 3.11")
class OperatorFixtureStoreTests(Base):
    """The two verbs against a fixture store: the helper's own constant programs are run for
    real (by `LocalStoreReader`) on a registry made with the registry's own schema and on a
    seat folder laid out as the listener writes it."""

    VALUE = OperatorReadTests.VALUE
    PATH = OperatorReadTests.PATH
    EMAIL = OperatorReadTests.EMAIL
    SESSION = OperatorReadTests.SESSION
    BODY = OperatorReadTests.BODY

    def run_verb(self, verb, places, rewrite=None):
        context = self.ctx()
        context.reader = LocalStoreReader(places, rewrite)
        out = io.StringIO()
        code = foc.main(["server", verb, "server", "--plan", "--json"], ctx=context, out=out)
        return code, out.getvalue(), context.reader

    def registry(self, issues_table=True):
        import sqlite3

        spec = importlib.util.spec_from_file_location(
            "operator_registry_schema",
            os.path.join(HERE, "simple_tools", "operator_registry_schema.py"),
        )
        schema = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(schema)
        path = self.home / "registry.sqlite3"
        conn = sqlite3.connect(str(path))
        conn.executescript(schema.DDL)
        secret = " ".join((self.PATH, self.EMAIL, self.VALUE, self.BODY))
        # Titles and projects are ordinary free text (they cross the boundary, sanitized);  the
        # secret soup stays in the columns that must never cross.
        titles = {
            "R1": "Port naming follow-ups",
            "R2": "Exporter minimization",
            "R3": "",
            "R4": "A closed chat",
        }
        projects = {"R1": "ai-fleet", "R2": "", "R3": "personal", "R4": "ai-fleet"}
        sessions = (
            # record, seat, platform, host, state, wake, registered, last seen, closed
            ("R1", "CLAUDE", "claude", "mac", "active", "none", "2026-11-11T17:00:00.000Z",
             "2026-11-11T19:30:00.500Z", None),
            ("R2", "CODEX", "codex", "server", "active", "code-supported",
             "2026-11-10T08:00:00.000Z", "2026-11-11T19:45:00.000Z", None),
            ("R3", "MM", "minimax", "cloud", "active", "unknown", "2026-11-09T08:00:00.000Z",
             "2026-11-09T09:00:00.000Z", None),
            ("R4", "CLAUDE", "claude", "mac", "closed", "none", "2026-11-01T08:00:00.000Z",
             "2026-11-02T08:00:00.000Z", "2026-11-02T09:00:00.000Z"),
        )  # fmt: skip
        for record, seat, platform, host, state, wake, registered, seen, closed in sessions:
            conn.execute(
                "INSERT INTO sessions(record_id, seat, platform, verified_host, profile_scope,"
                " native_session_id, title, project, thread_link, apple_note_link, state,"
                " wake_capability, registered_at, last_seen_at, closed_at, source)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (record, seat, platform, host, self.PATH, self.SESSION + record, titles[record],
                 projects[record], "https://example.invalid/" + self.VALUE, secret, state, wake,
                 registered, seen, closed, "fixture"),
            )  # fmt: skip
        aliases = (
            ("claude", "II", 2, "R1", None),
            ("claude", "II", 1, "R4", "2026-11-02T09:00:00.000Z"),
            ("codex", "B", 1, "R2", None),
        )
        for platform, letter, generation, record, retired in aliases:
            conn.execute(
                "INSERT INTO alias_assignments(platform, letter, generation, record_id,"
                " assigned_at, retired_at) VALUES (?, ?, ?, ?, ?, ?)",
                (platform, letter, generation, record, "2026-11-01T08:00:00.000Z", retired),
            )
        if issues_table:
            conn.execute(
                "INSERT INTO session_issues(record_id, issues, updated_at) VALUES (?, ?, ?)",
                (
                    "R1",
                    json.dumps(
                        [
                            {"id": "AFC-704", "seen_at": "2026-11-11T19:30:00Z"},
                            {"id": "AFC-616", "seen_at": "2026-11-11T18:30:00Z"},
                        ]
                    ),
                    "2026-11-11T19:30:00.000Z",
                ),
            )
        else:
            conn.execute("DROP TABLE session_issues")
        conn.commit()
        conn.close()
        return path

    def session(
        self,
        letter,
        generation,
        seat,
        platform,
        host,
        wake,
        registered,
        seen,
        issues,
        title=None,
        project=None,
    ):
        return {
            "letter": letter,
            "generation": generation,
            "seat": seat,
            "platform": platform,
            "host": host,
            "host_code": {"mac": "M", "server": "S", "cloud": "C"}[host],
            "status": "active",
            "wake": wake,
            "registered_at": registered,
            "last_seen_at": seen,
            "title": title,
            "project": project,
            "issues": issues,
        }

    def expected_sessions(self, issues):
        return {
            "schema": 1,
            "generated_at": stamp(NOW),
            "instance": "server",
            "counts": {"active": 3, "closed": 1},
            "truncated": False,
            "dropped": 0,
            "sessions": [
                self.session("B", 1, "CODEX", "codex", "server", "code-supported",
                             "2026-11-10T08:00:00Z", "2026-11-11T19:45:00Z", [],
                             title="Exporter minimization"),
                self.session("II", 2, "CLAUDE", "claude", "mac", "none",
                             "2026-11-11T17:00:00Z", "2026-11-11T19:30:00Z", issues,
                             title="Port naming follow-ups", project="ai-fleet"),
                self.session(None, None, "MM", "minimax", "cloud", "unknown",
                             "2026-11-09T08:00:00Z", "2026-11-09T09:00:00Z", [],
                             project="personal"),
            ],
        }  # fmt: skip

    def assert_nothing_private(self, text):
        for hidden in (self.VALUE, self.PATH, self.EMAIL, self.SESSION, self.BODY, "R1", "R2"):
            self.assertNotIn(hidden, text)
        for key in ('"body"', '"topic"', '"channel"', "example.invalid", "fixture"):
            self.assertNotIn(key, text)
        self.assertNotIn(str(self.home), text)

    def test_operator_sessions_returns_the_documented_shape_from_a_fixture_registry(self):
        code, text, reader = self.run_verb("operator-sessions", [self.registry()])
        answer = json.loads(text)
        self.assertEqual((code, answer["ok"], answer["result"]), (0, True, "planned"))
        self.assertEqual(answer["sessions"], self.expected_sessions(["AFC-704", "AFC-616"]))
        self.assert_nothing_private(text)
        self.assertEqual(len(reader.calls), 1)

    def test_a_registry_from_before_the_issues_table_has_no_issues(self):
        code, text, _ = self.run_verb("operator-sessions", [self.registry(issues_table=False)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)["sessions"], self.expected_sessions([]))

    def assert_unavailable(self, code, text, word):
        answer = json.loads(text)
        self.assertEqual(
            (code, answer["ok"], answer["result"], answer["errorCode"]),
            (1, False, "unavailable", word),
        )
        self.assertEqual(answer["detail"], foc.OPERATOR_UNAVAILABLE[word])
        self.assertNotIn("sessions", answer)
        self.assertNotIn("wakes", answer)
        self.assertNotIn(str(self.home), text)

    def test_a_locked_registry_is_store_busy_and_never_sessions_without_issues(self):
        import sqlite3

        path = self.registry()
        writer = sqlite3.connect(str(path), isolation_level=None)
        try:
            writer.execute("BEGIN EXCLUSIVE")
            code, text, _ = self.run_verb("operator-sessions", [path])
        finally:
            writer.close()
        self.assert_unavailable(code, text, "store_busy")
        # The fallback without issues is chosen by asking for the table, not by a failed query.
        self.assertNotIn("except sqlite3.OperationalError", foc.OPERATOR_SESSIONS_PROGRAM)
        self.assertIn("sqlite_master", foc.OPERATOR_SESSIONS_PROGRAM)

    def test_a_journal_left_by_a_dead_writer_is_store_recovering_and_is_left_alone(self):
        import sqlite3

        path = self.registry()
        # A writer that dies mid-transaction, after its pages spilled to the file.
        died = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "import os, sqlite3, sys\n"
                "c = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
                "c.execute('PRAGMA cache_size = 1')\n"
                "c.execute('CREATE TABLE filler(a)')\n"
                "c.executemany('INSERT INTO filler VALUES (?)', [('x' * 500,)] * 2000)\n"
                "c.execute('BEGIN IMMEDIATE')\n"
                "c.execute(\"UPDATE filler SET a = a || 'y'\")\n"
                "os._exit(0)\n",
                str(path),
            ],
            check=False,
            timeout=60,
        )
        self.assertEqual(died.returncode, 0)
        journal = path.with_name(path.name + "-journal")
        self.assertTrue(journal.exists())
        before = (path.read_bytes(), journal.read_bytes())
        code, text, _ = self.run_verb("operator-sessions", [path])
        self.assert_unavailable(code, text, "store_recovering")
        self.assertEqual(before, (path.read_bytes(), journal.read_bytes()))
        # The next read-write open recovers it, and the read then answers.
        with contextlib.closing(sqlite3.connect(str(path))) as recovering:
            recovering.execute("SELECT COUNT(*) FROM sessions").fetchall()
        code, text, _ = self.run_verb("operator-sessions", [path])
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(text)["sessions"], self.expected_sessions(["AFC-704", "AFC-616"])
        )

    def test_a_program_stops_itself_before_the_reads_own_limit(self):
        import sqlite3

        self.assertLess(foc.OPERATOR_PROGRAM_SECONDS, foc.OPERATOR_READ_TIMEOUT)
        for program in (foc.OPERATOR_SESSIONS_PROGRAM, foc.OPERATOR_WAKES_PROGRAM):
            self.assertIn(str(foc.OPERATOR_PROGRAM_SECONDS), program)
            self.assertNotIn("__SECONDS__", program)
        path = self.registry()
        writer = sqlite3.connect(str(path), isolation_level=None)
        started = time.monotonic()
        try:
            # The lock makes the read wait five seconds;  a one-second limit ends it first.
            writer.execute("BEGIN EXCLUSIVE")
            code, text, _ = self.run_verb(
                "operator-sessions", [path], rewrite=("SECONDS = 15", "SECONDS = 1")
            )
        finally:
            writer.close()
        self.assertLess(time.monotonic() - started, 4)
        self.assert_unavailable(code, text, "timeout")
        code, text, _ = self.run_verb(
            "operator-wakes",
            [self.listener()[0], HERE],
            rewrite=("SECONDS = 64, 10, 24, 15", "SECONDS = 64, 10, 24, 0"),
        )
        self.assert_unavailable(code, text, "timeout")

    def test_a_program_past_its_limit_exits_even_when_nobody_reads_its_answer(self):
        import sqlite3

        path = self.registry()
        program = foc.OPERATOR_SESSIONS_PROGRAM.replace("SECONDS = 15", "SECONDS = 1")
        self.assertNotEqual(program, foc.OPERATOR_SESSIONS_PROGRAM)
        writer = sqlite3.connect(str(path), isolation_level=None)
        try:
            writer.execute("BEGIN EXCLUSIVE")
            child = subprocess.Popen(
                [sys.executable, "-I", "-c", program, str(path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd="/",
                env={"PATH": "/usr/bin:/bin"},
            )
            try:
                # The reader goes away, as a killed `docker exec` does:  the write of the
                # timeout word then fails, and the program must still stop.
                child.stdout.close()
                child.wait(timeout=4)
            finally:
                child.kill()
                child.wait()
        finally:
            writer.close()
        for program in (foc.OPERATOR_SESSIONS_PROGRAM, foc.OPERATOR_WAKES_PROGRAM):
            self.assertIn("        finally:\n            os._exit(0)\n", program)

    def test_the_read_does_not_change_the_registry(self):
        path = self.registry()
        before = (path.read_bytes(), sorted(p.name for p in self.home.iterdir()))
        path.chmod(0o400)
        code, _, _ = self.run_verb("operator-sessions", [path])
        self.assertEqual(code, 0)
        path.chmod(0o600)
        self.assertEqual(before, (path.read_bytes(), sorted(p.name for p in self.home.iterdir())))

    def test_a_missing_or_unreadable_store_is_unavailable(self):
        cases = (
            ("operator-sessions", [self.home / "absent.sqlite3"], "store_missing"),
            ("operator-wakes", [self.home / "absent", HERE], "store_missing"),
            ("operator-wakes", [self.listener()[0], self.home / "no-package"], "reader_failed"),
            # A state root with no seat folder is not an Operator with zero wakes.
            ("operator-wakes", [self.empty_root(), HERE], "store_missing"),
        )
        garbage = self.home / "garbage.sqlite3"
        garbage.write_bytes(b"this is not a database " * 64)
        cases += (("operator-sessions", [garbage], "reader_failed"),)
        for verb, places, word in cases:
            with self.subTest(verb=verb, word=word):
                code, text, _ = self.run_verb(verb, places)
                answer = json.loads(text)
                self.assertEqual(
                    (code, answer["ok"], answer["result"], answer["errorCode"]),
                    (1, False, "unavailable", word),
                )
                self.assertNotIn("sessions", answer)
                self.assertNotIn("wakes", answer)
                self.assertNotIn(str(self.home), text)

    def empty_root(self):
        """A state root that has the daemon's own folders and no seat folder."""
        root = self.home / "empty-state"
        for name in ("listener", "logs", "operator"):
            (root / name).mkdir(parents=True, exist_ok=True)
        (root / "listener" / "status.json").write_text("{}")
        return root

    def listener(self):
        """The daemon's state root as it lays it out: its own `listener`, `logs` and `operator`
        folders, one seat folder beside them the way the daemon writes it (700 folders, 600
        files), and one seat whose folder is open to others."""
        now = time.time()
        root = self.home / "state"
        root.mkdir(mode=0o700, exist_ok=True)
        for name in ("listener", "logs", "operator"):
            (root / name).mkdir(exist_ok=True)
        (root / "listener" / "status.json").write_text("{}")
        (root / "listener.toml").write_text("")
        seat = root / "CLAUDE"
        seat.mkdir(mode=0o700, exist_ok=True)
        secret = " ".join((self.PATH, self.EMAIL, self.VALUE, self.BODY))
        common = {"type": "stream", "channel": secret, "topic": secret, "by": self.EMAIL}
        ledger = [
            dict(common, wake_id="w-old", state="done", ts=now - 90000, trigger_ids=[11]),
            dict(common, wake_id="w-1", state="queued", ts=now - 600, trigger_ids=[101, 102]),
            dict(common, wake_id="w-1", state="done", ts=now - 590, adapter="claude"),
            dict(common, wake_id="w-2", state="failed", ts=now - 300, reason=secret,
                 trigger_ids=[103], owner=True),
            dict(common, wake_id="w-3", state="held_back", ts=now - 120,
                 reason="wakes_per_hour", trigger_ids=[104], catch_up=True, type="private"),
        ]  # fmt: skip
        held = {
            "records": [
                {"message_id": 104, "at": int(now - 120), "reason": "wakes_per_hour",
                 "dm": True, "channel": secret, "topic": secret, "sender_full_name": secret,
                 "zulip_link": "https://example.invalid/" + self.VALUE, "wake_ids": ["w-3"]},
            ],
            "overflow": [{"message_id": 90, "at": int(now - 4000), "reason": "pin_stale",
                          "overflow": True}],
            "lost": 2,
        }  # fmt: skip
        owner = [
            {"seq": 1, "kind": "question", "title": secret, "text": secret, "risk": "low",
             "note": secret, "ts": now - 5000, "trigger_ids": [80], "sender_id": 918273645},
            {"seq": 2, "kind": "decision", "title": secret, "text": secret, "risk": "high",
             "note": secret, "ts": now - 200, "trigger_ids": [103], "sender_id": 918273645},
        ]  # fmt: skip
        files = {
            "wakes.jsonl": "".join(json.dumps(row) + "\n" for row in ledger),
            "held-back.json": json.dumps(held),
            "owner-queue.jsonl": "".join(json.dumps(row) + "\n" for row in owner),
            "owner-queue.meta.json": json.dumps({"surfaced": 1}),
        }
        for name, text in files.items():
            (seat / name).write_text(text)
            (seat / name).chmod(0o600)
        seat.chmod(0o700)
        loose = root / "GROK"
        loose.mkdir(exist_ok=True)
        loose.chmod(0o755)
        return root, now

    def test_operator_wakes_returns_the_documented_shape_from_a_fixture_listener(self):
        root, now = self.listener()
        code, text, reader = self.run_verb("operator-wakes", [root, HERE])
        answer = json.loads(text)
        self.assertEqual((code, answer["ok"], answer["result"]), (0, True, "planned"))
        wakes = answer["wakes"]
        self.assertEqual(
            {k: wakes[k] for k in ("schema", "instance", "window_hours", "truncated")},
            {"schema": 1, "instance": "server", "window_hours": 24, "truncated": False},
        )
        self.assertEqual(wakes["generated_at"], stamp(NOW))
        self.assertEqual(
            wakes["totals"], {"recent": 3, "held_back": 2, "held_back_lost": 2, "owner_queue": 1}
        )
        # A seat folder open to other users is not the daemon's: named, never read.
        self.assertEqual(wakes["unreadable"], ["GROK"])
        (seat,) = wakes["seats"]
        self.assertEqual(seat["seat"], "CLAUDE")
        self.assertEqual(
            seat["recent"],
            {
                "total": 3,
                "by_state": {"done": 1, "failed": 1, "held_back": 1},
                "rows": [
                    {"wake_id": "w-1", "state": "done", "at": stamp(now - 590), "reason": None,
                     "dm": False, "owner": False, "catch_up": False, "delivered": None,
                     "receipt_status": None, "receipt_at": None,
                     "message_ids": [101, 102]},
                    {"wake_id": "w-2", "state": "failed", "at": stamp(now - 300), "reason": None,
                     "dm": False, "owner": True, "catch_up": False, "delivered": None,
                     "receipt_status": None, "receipt_at": None, "message_ids": [103]},
                    {"wake_id": "w-3", "state": "held_back", "at": stamp(now - 120),
                     "reason": "wakes_per_hour", "dm": True, "owner": False, "catch_up": True,
                     "delivered": None, "receipt_status": None, "receipt_at": None,
                     "message_ids": [104]},
                ],
            },
        )  # fmt: skip
        self.assertEqual(
            seat["held_back"],
            {
                "count": 2,
                "lost": 2,
                "reasons": {"pin_stale": 1, "wakes_per_hour": 1},
                "rows": [
                    {"message_id": 90, "at": stamp(int(now - 4000)), "reason": "pin_stale",
                     "dm": False},
                    {"message_id": 104, "at": stamp(int(now - 120)),
                     "reason": "wakes_per_hour", "dm": True},
                ],
            },
        )  # fmt: skip
        self.assertEqual(
            seat["owner_queue"],
            {
                "pending": 1,
                "rows": [{"seq": 2, "at": stamp(now - 200), "kind": "decision", "risk": "high"}],
            },
        )
        self.assert_nothing_private(text)
        self.assertNotIn("918273645", text)
        OperatorReadTests.assert_allowlisted(self, wakes, OperatorReadTests.ALLOWED_KEYS["wakes"])
        self.assertEqual(len(reader.calls), 1)

    STRING_SHAPES = OperatorReadTests.STRING_SHAPES
    assert_allowlisted = OperatorReadTests.assert_allowlisted


class ReducerModuleTests(Base):
    """The module the verb runs is read through descriptors and judged by fstat, never imported.

    It sits beside the helper, and the layout is read from who owns that folder.  A folder owned
    by TRUSTED_MODULE_UID (root, in production) is the installed layout.  These tests stand in for
    it by naming this account the trusted one (`installed`); a folder owned by the calling
    account while root is the trusted one is a checkout (`checkout`)."""

    def build(self, dir_mode=0o755, file_mode=0o644, text=GOOD_MODULE):
        folder = self.home / "helper"
        folder.mkdir()
        path = folder / "reduced_status.py"
        path.write_text(text, encoding="utf-8")
        path.chmod(file_mode)
        folder.chmod(dir_mode)
        return folder, path

    def load(self, folder, uid=None, trusted=0):
        context = self.ctx()
        if uid is not None:
            context.uid = uid
        with (
            mock.patch.object(foc, "HELPER_DIR", folder),
            mock.patch.object(foc, "TRUSTED_MODULE_UID", trusted),
        ):
            return foc._load_reduced_status(context)

    def installed(self, folder, **kwargs):
        return self.load(folder, trusted=os.getuid(), **kwargs)

    def checkout(self, folder, **kwargs):
        return self.load(folder, trusted=0, **kwargs)

    def not_root(self):
        if os.getuid() == 0:
            self.skipTest("running as root, so every file here is the trusted owner's")

    def test_a_trusted_module_is_compiled_in_memory(self):
        folder, _ = self.build()
        module = self.installed(folder)
        self.assertEqual(module.reduce_status(None, 0, "server"), {"schema": 1, "from": "good"})
        self.assertEqual(module.__name__, "reduced_status")
        self.assertNotIn("reduced_status", sys.modules)
        self.assertFalse((folder / "__pycache__").exists())
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["reduced_status.py"])

    def test_the_installed_layout_refuses_a_file_that_group_or_others_can_write(self):
        for mode in (0o666, 0o664, 0o646, 0o626, 0o622):
            with self.subTest(mode=oct(mode)):
                folder, _ = self.build(file_mode=mode)
                self.assertIsNone(self.installed(folder))
                shutil.rmtree(folder)

    def test_the_installed_layout_refuses_a_folder_that_group_or_others_can_write(self):
        for mode in (0o777, 0o775, 0o757, 0o722, 0o702):
            with self.subTest(mode=oct(mode)):
                folder, _ = self.build(dir_mode=mode)
                self.assertIsNone(self.installed(folder))
                shutil.rmtree(folder)

    def fake_file_owner(self, uid):
        """os.fstat answering `uid` as the owner of every regular file (folders unchanged)."""
        real = os.fstat

        def fstat(fd):
            info = real(fd)
            if not stat.S_ISREG(info.st_mode):
                return info
            fields = tuple(info)
            return os.stat_result(fields[:4] + (uid,) + fields[5:])

        return mock.patch.object(foc.os, "fstat", fstat)

    def test_the_installed_layout_needs_the_trusted_owner_not_the_calling_account(self):
        folder, _ = self.build()
        other = os.getuid() + 1000
        # The folder is the trusted owner's, so this is the installed layout, and the file is
        # the calling account's: refused, although the account may own a checkout's file.
        with self.fake_file_owner(other):
            self.assertIsNone(self.installed(folder, uid=other))
            self.assertIsNone(self.installed(folder))
        self.assertIsNotNone(self.installed(folder))

    def test_a_folder_owned_by_neither_the_trusted_owner_nor_the_calling_account_is_refused(self):
        self.not_root()
        folder, _ = self.build()
        self.assertIsNone(self.checkout(folder, uid=os.getuid() + 1000))
        self.assertIsNone(self.load(folder, uid=os.getuid() + 1000, trusted=os.getuid() + 1001))
        self.assertIsNotNone(self.checkout(folder))

    def test_a_symlinked_module_is_refused(self):
        folder = self.home / "helper"
        folder.mkdir()
        elsewhere = self.home / "elsewhere.py"
        elsewhere.write_text(GOOD_MODULE)
        elsewhere.chmod(0o644)
        (folder / "reduced_status.py").symlink_to(elsewhere)
        folder.chmod(0o755)
        self.assertIsNone(self.installed(folder))
        self.not_root()
        self.assertIsNone(self.checkout(folder))

    def test_a_symlinked_folder_is_refused(self):
        folder, _ = self.build()
        link = self.home / "link"
        link.symlink_to(folder, target_is_directory=True)
        self.assertIsNotNone(self.installed(folder))
        self.assertIsNone(self.installed(link))
        self.not_root()
        self.assertIsNone(self.checkout(link))

    def test_a_pipe_in_place_of_the_module_is_refused_without_waiting(self):
        folder = self.home / "helper"
        folder.mkdir()
        os.mkfifo(folder / "reduced_status.py", 0o644)
        folder.chmod(0o755)
        self.assertIsNone(self.installed(folder))

    def test_a_missing_module_and_an_oversized_module_are_refused(self):
        empty = self.home / "empty"
        empty.mkdir()
        empty.chmod(0o755)
        self.assertIsNone(self.installed(empty))
        folder, _ = self.build(text=GOOD_MODULE + "#" * (foc.REDUCED_STATUS_MAX_BYTES + 1) + "\n")
        self.assertIsNone(self.installed(folder))

    def swap(self, folder, path, before, text):
        """Run the loader while the module file is replaced by an evil one `before` the open
        of it or after it.  Returns (module, whether the evil code ran)."""
        marker = self.home / "evil-ran"
        evil = self.home / "evil.py"
        evil.write_text("open(%r, 'w').write('ran')\n%s" % (str(marker), text))
        evil.chmod(0o666 if before else 0o644)
        real_open = os.open

        def hook(name, flags, *args, **kwargs):
            module_open = name == "reduced_status.py" and kwargs.get("dir_fd") is not None
            if module_open and before:
                os.replace(evil, path)
            descriptor = real_open(name, flags, *args, **kwargs)
            if module_open and not before:
                os.replace(evil, path)
            return descriptor

        with mock.patch.object(foc.os, "open", hook):
            module = self.installed(folder)
        return module, marker.exists()

    def test_a_file_swapped_in_before_the_open_is_judged_by_what_was_opened(self):
        folder, path = self.build()
        module, ran = self.swap(folder, path, before=True, text=GOOD_MODULE)
        self.assertIsNone(module)
        self.assertFalse(ran)

    def test_a_file_swapped_in_after_the_open_is_never_read(self):
        folder, path = self.build()
        module, ran = self.swap(
            folder, path, before=False, text=GOOD_MODULE.replace("good", "evil")
        )
        self.assertEqual(module.reduce_status(None, 0, "x")["from"], "good")
        self.assertFalse(ran)
        self.assertIn("evil", path.read_text(), "the swap did happen")

    def test_a_checkout_accepts_the_calling_accounts_files_and_still_no_group_or_other_write(self):
        self.not_root()
        folder, path = self.build()
        self.assertIsNotNone(self.checkout(folder))
        for file_mode, dir_mode in ((0o664, 0o755), (0o646, 0o755), (0o644, 0o775), (0o644, 0o757)):
            with self.subTest(file=oct(file_mode), folder=oct(dir_mode)):
                path.chmod(file_mode)
                folder.chmod(dir_mode)
                self.assertIsNone(self.checkout(folder))
        path.chmod(0o644)
        folder.chmod(0o755)
        self.assertIsNotNone(self.checkout(folder))

    def test_the_real_module_loads_through_the_loader(self):
        real = Path(HERE) / "reduced_status.py"
        folder, path = self.build(text=real.read_text(encoding="utf-8"))
        module = self.installed(folder)
        out = module.reduce_status(
            {"updated": NOW, "instance": "server", "seats": {}}, NOW, "server"
        )
        self.assertEqual((out["schema"], out["instance"], out["seats"]), (1, "server", []))
        self.assertFalse((folder / "__pycache__").exists())

    def test_the_reducer_sits_beside_the_helper_and_there_is_one_place(self):
        self.assertTrue((foc.HELPER_DIR / foc.REDUCED_STATUS_NAME).is_file())
        self.assertFalse((foc.HELPER_DIR / "simple_tools" / foc.REDUCED_STATUS_NAME).exists())
        self.assertFalse(hasattr(foc, "REDUCED_STATUS_LAYOUTS"))
        self.assertEqual(foc.TRUSTED_MODULE_UID, 0)


class BoundedReadTests(unittest.TestCase):
    """`run_bounded_read` against real child processes (small Python scripts of their own)."""

    def child(self, body):
        return [sys.executable, "-c", body]

    ENV = {"PATH": "/usr/bin:/bin"}

    def run_child(self, body, timeout=20, max_bytes=1024, **kwargs):
        return foc.run_bounded_read(self.child(body), timeout, self.ENV, max_bytes, **kwargs)

    def test_it_returns_status_stdout_and_stderr(self):
        body = "import sys; sys.stdout.write('ok'); sys.stderr.write('warn'); sys.exit(3)"
        self.assertEqual(self.run_child(body), (3, b"ok", b"warn", False))

    def test_stdout_of_exactly_the_limit_is_kept_and_one_byte_more_is_over(self):
        body = "import sys; sys.stdout.buffer.write(b'x' * %d)"
        status, out, err, over = self.run_child(body % 1024, max_bytes=1024)
        self.assertEqual((status, len(out), over), (0, 1024, False))
        status, out, err, over = self.run_child(body % 1025, max_bytes=1024)
        self.assertEqual((out, over), (b"", True))

    def test_going_over_the_limit_kills_the_child_at_once(self):
        body = (
            "import os, sys, time\n"
            "sys.stderr.write(str(os.getpid())); sys.stderr.flush()\n"
            "time.sleep(0.3)\n"
            "sys.stdout.buffer.write(b'x' * 3000000); sys.stdout.flush()\n"
            "time.sleep(60)\n"
        )
        started = time.monotonic()
        status, out, err, over = self.run_child(body, timeout=30)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual((out, over), (b"", True))
        with self.assertRaises(ProcessLookupError):
            os.kill(int(err), 0)

    def test_a_timeout_is_124_and_kills_the_child(self):
        body = (
            "import os, sys, time\n"
            "sys.stderr.write(str(os.getpid())); sys.stderr.flush()\n"
            "time.sleep(60)\n"
        )
        started = time.monotonic()
        status, out, err, over = self.run_child(body, timeout=1)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual((status, out, over), (124, b"", False))
        with self.assertRaises(ProcessLookupError):
            os.kill(int(err), 0)

    def test_a_child_that_closes_its_pipes_but_keeps_running_still_times_out(self):
        body = "import os, time; os.close(1); os.close(2); time.sleep(60)"
        started = time.monotonic()
        status, out, err, over = self.run_child(body, timeout=1)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual((status, over), (124, False))

    def test_stderr_is_read_alongside_and_only_its_start_is_kept(self):
        body = "import sys; sys.stderr.write('e' * 1000000); sys.exit(1)"
        started = time.monotonic()
        status, out, err, over = self.run_child(body)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual((status, out, over), (1, b"", False))
        self.assertEqual(err, b"e" * foc.DOCKER_STDERR_MAX)

    def test_a_program_that_cannot_start_is_127(self):
        argv = [str(Path(tempfile.gettempdir()) / "no-such-program-for-this-test")]
        self.assertEqual(foc.run_bounded_read(argv, 5, self.ENV, 10), (127, b"", b"", False))

    def test_the_environment_the_directory_and_the_arguments_are_exact(self):
        body = (
            "import json, os, sys\n"
            "print(json.dumps({'a': os.environ.get('A_ONE'), 'secret': os.environ.get('SECRET_X'),\n"
            "                  'cwd': os.getcwd(), 'argv': sys.argv[1:]}))\n"
        )
        argv = self.child(body) + ["a; echo injected", "$(id)"]
        with mock.patch.dict(os.environ, {"SECRET_X": "from-the-parent"}):
            status, out, err, over = foc.run_bounded_read(argv, 20, {"A_ONE": "1"}, 4096)
        seen = json.loads(out)
        self.assertEqual(
            seen,
            {"a": "1", "secret": None, "cwd": "/", "argv": ["a; echo injected", "$(id)"]},
        )

    def test_a_non_argv_is_refused(self):
        for argv in ("echo hi", [], [1], None):
            with self.assertRaises(foc.Refused):
                foc.run_bounded_read(argv, 1, {}, 1)

    def stubborn(self):
        """A child that never answers and never dies: wait() with no timeout would hang."""
        read_out, write_out = os.pipe()
        read_err, write_err = os.pipe()

        class Stubborn:
            returncode = None
            stdout = os.fdopen(read_out, "rb", buffering=0)
            stderr = os.fdopen(read_err, "rb", buffering=0)
            killed = False
            waits = []

            def kill(self):
                self.killed = True

            def poll(self):
                return None

            def wait(self, timeout=None):
                self.waits.append(timeout)
                if timeout is None:
                    raise AssertionError("wait() without a timeout")
                raise foc.subprocess.TimeoutExpired("stubborn", timeout)

        proc = Stubborn()
        self.addCleanup(os.close, write_out)
        self.addCleanup(os.close, write_err)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.stderr.close)
        return proc

    def test_the_wait_after_a_kill_is_bounded_in_the_bounded_reader(self):
        proc = self.stubborn()
        with mock.patch.object(foc.subprocess, "Popen", lambda *a, **k: proc):
            result = foc.run_bounded_read(["x"], 0.2, {}, 10)
        self.assertEqual(result, (124, b"", b"", False))
        self.assertTrue(proc.killed)
        self.assertTrue(proc.waits and all(t is not None for t in proc.waits), proc.waits)

    def test_the_wait_after_a_kill_is_bounded_in_the_capped_runner_too(self):
        proc = self.stubborn()
        with mock.patch.object(foc.subprocess, "Popen", lambda *a, **k: proc):
            result = foc._run_capped(["x"], 0.2, {}, 10)
        self.assertEqual(result, (124, b""))
        self.assertTrue(proc.killed)
        self.assertTrue(proc.waits and all(t is not None for t in proc.waits), proc.waits)

    def test_an_interrupt_kills_the_child_with_a_bounded_wait_and_propagates(self):
        class Interrupting:
            def register(self, *args, **kwargs):
                pass

            def get_map(self):
                return {"open": True}

            def select(self, timeout=None):
                raise KeyboardInterrupt

            def close(self):
                pass

        for call in (
            lambda: foc.run_bounded_read(["x"], 5, {}, 10),
            lambda: foc._run_capped(["x"], 5, {}, 10),
        ):
            proc = self.stubborn()
            with (
                mock.patch.object(foc.subprocess, "Popen", lambda *a, **k: proc),
                mock.patch.object(foc.selectors, "DefaultSelector", Interrupting),
                self.assertRaises(KeyboardInterrupt),
            ):
                call()
            self.assertTrue(proc.killed)
            self.assertTrue(proc.waits and all(t is not None for t in proc.waits), proc.waits)


class LogsAndPm2Tests(Base):
    def test_logs_plan_refuses_non_allowlisted_unit_and_carries_no_log_text(self):
        code, ans = self.run_main(
            ["server", "logs", "sshd.service", "--plan", "--json"], self.ctx()
        )
        self.assertEqual((code, ans["result"]), (2, "refused"))
        self.assertEqual(self.runner.calls, [])
        code, ans = self.run_main(
            ["server", "logs", "fleet-server-status.timer", "--plan", "--json"], self.ctx()
        )
        self.assertEqual((code, ans["result"]), (0, "planned"))
        self.assertNotIn("output", ans)
        self.assertNotIn("line one", json.dumps(ans))
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.audit_rows(), [])

    def test_logs_yes_argv_is_bounded_journalctl_and_audit_has_no_log_text(self):
        code, ans = self.run_main(
            ["server", "logs", "fleet-server-status.timer", "--yes", "--json"], self.ctx()
        )
        self.assertEqual((code, ans["result"]), (0, "done"), ans)
        ((argv, _env),) = self.runner.calls
        self.assertTrue(argv[0].endswith("journalctl"), argv)
        # A timer's own journal holds only Started and Stopped, so the service it starts is read.
        self.assertEqual(
            argv[1:],
            ["--user", "-u", "fleet-server-status.service", "-n", "200", "--no-pager"],
        )
        self.assertEqual(ans["output"], "line one\nline two\n")
        self.assertEqual(ans["lines"], 2)
        rows = self.audit_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["verb"], "server logs")
        self.assertEqual(rows[0]["lines"], 2)
        audit_text = (self.state / "ops-audit.jsonl").read_text()
        self.assertNotIn("line one", audit_text)
        self.assertNotIn("line two", audit_text)

    def test_logs_system_scope_has_no_user_flag_and_truncates(self):
        many = b"".join(b"row %d\n" % i for i in range(250))
        code, ans = self.run_main(
            ["server", "logs", "fleet-cli-git-update.timer", "--yes", "--json"],
            self.ctx(runner=FakeRunner(log_bytes=many)),
        )
        self.assertEqual(code, 0, ans)
        ((argv, _env),) = self.runner.calls
        self.assertEqual(
            argv[1:], ["-u", "fleet-cli-git-update.service", "-n", "200", "--no-pager"]
        )
        self.assertIn("truncated", ans["output"])
        self.assertLessEqual(ans["lines"], 200)
        self.assertNotIn("row 0\n", ans["output"])

    def test_logs_refused_for_mac_scope_and_bad_unit(self):
        for argv in (
            ["mac", "logs", "com.jay.fleet-tools-doctor", "--plan", "--json"],
            ["server", "logs", "../x.service", "--yes", "--json"],
            ["server", "logs", "fleet-server-status.timer\n", "--yes", "--json"],
        ):
            platform = "darwin" if argv[0] == "mac" else "linux"
            code, ans = self.run_main(argv, self.ctx(platform))
            self.assertEqual((code, ans["result"]), (2, "refused"), argv)

    def test_pm2_plan_and_yes_argv_for_allowlisted_app(self):
        code, ans = self.run_main(
            ["pm2", "restart", "shellular", "--plan", "--json"], self.ctx("darwin")
        )
        self.assertEqual((code, ans["result"]), (0, "planned"), ans)
        self.assertEqual(
            ans["commands"], [["/fake/bin/node", "/fake/lib/pm2", "restart", "shellular"]]
        )
        self.assertEqual(self.runner.calls, [])
        code, ans = self.run_main(
            ["pm2", "stop", "shellular", "--yes", "--json"], self.ctx("darwin")
        )
        self.assertEqual((code, ans["result"]), (0, "done"), ans)
        ((argv, env),) = self.runner.calls
        self.assertEqual(argv, ["/fake/bin/node", "/fake/lib/pm2", "stop", "shellular"])
        self.assertIn("PM2_HOME", env)
        self.assertNotIn("SECRET_THING", env)
        self.assertEqual(self.audit_rows()[0]["verb"], "pm2 stop")

    def test_pm2_bad_token_unlisted_and_disallowed_action_refused(self):
        for argv in (
            ["pm2", "start", "not-listed", "--yes", "--json"],
            ["pm2", "stop", "only-start-app", "--yes", "--json"],
            ["pm2", "start", "shellular;id", "--yes", "--json"],
            ["pm2", "start", "-oProxyCommand=x", "--yes", "--json"],
            ["pm2", "start", "shellular\n", "--yes", "--json"],
            ["pm2", "delete", "shellular", "--yes", "--json"],
        ):
            code, ans = self.run_main(argv, self.ctx("darwin"))
            self.assertEqual((code, ans["result"]), (2, "refused"), argv)
            self.assertEqual(self.runner.calls, [], argv)

    def test_pm2_refused_on_linux_and_malformed_allowlist_entry(self):
        code, _ = self.run_main(
            ["pm2", "start", "shellular", "--plan", "--json"], self.ctx("linux")
        )
        self.assertEqual(code, 2)
        with self.assertRaises(foc.Refused):
            foc.validate_config(
                {
                    "schemaVersion": 1,
                    "mac": {"pm2Apps": [{"name": "Bad Name", "actions": ["start"]}]},
                }
            )

    def test_repo_allowlist_pm2_names_match_the_swift_registry(self):
        config = foc.load_config()
        swift = Path(HERE, "..", "muster", "Muster", "FleetServices", "FleetServices.swift")
        mcp = Path(HERE, "..", "muster", "Muster", "FleetServices", "McpServerControl.swift")
        text = swift.read_text() + mcp.read_text()
        for name in config["pm2"]:
            self.assertIn('"%s"' % name, text, name)

    def pm2_listing(self, status="stopped", pid=0, name="shellular"):
        return json.dumps(
            [{"name": name, "pid": pid, "pm2_env": {"status": status, "pid": pid}}]
        ).encode()

    def test_pm2_start_on_a_stale_record_plans_a_restart(self):
        runner = FakeRunner(jlist=self.pm2_listing(status="online", pid=0))
        code, ans = self.run_main(
            ["pm2", "start", "shellular", "--plan", "--json"], self.ctx("darwin", runner=runner)
        )
        self.assertEqual((code, ans["result"]), (0, "planned"), ans)
        self.assertEqual(
            ans["commands"], [["/fake/bin/node", "/fake/lib/pm2", "restart", "shellular"]]
        )
        self.assertIn("stale", ans["detail"])
        ((argv, env),) = self.runner.calls
        self.assertEqual(argv, ["/fake/bin/node", "/fake/lib/pm2", "jlist"])
        self.assertIn("PM2_HOME", env)

    def test_pm2_start_on_stopped_and_healthy_records_plans_a_plain_start(self):
        for listing in (
            self.pm2_listing(status="stopped", pid=0),
            self.pm2_listing(status="online", pid=4242),
            self.pm2_listing(status="errored", pid=0),
            b"not json at all",
        ):
            runner = FakeRunner(jlist=listing)
            code, ans = self.run_main(
                ["pm2", "start", "shellular", "--plan", "--json"],
                self.ctx("darwin", runner=runner),
            )
            self.assertEqual((code, ans["result"]), (0, "planned"), listing)
            self.assertEqual(
                ans["commands"],
                [["/fake/bin/node", "/fake/lib/pm2", "start", "shellular"]],
                listing,
            )

    def test_pm2_start_refuses_when_pm2_no_longer_remembers_the_app(self):
        runner = FakeRunner(jlist=b"[]")
        code, ans = self.run_main(
            ["pm2", "start", "shellular", "--yes", "--json"], self.ctx("darwin", runner=runner)
        )
        self.assertEqual((code, ans["result"]), (2, "refused"), ans)
        self.assertIn("no longer remembers", ans["detail"])
        ((argv, _env),) = self.runner.calls
        self.assertEqual(argv[-1], "jlist")

    def test_pm2_failure_names_the_verb_and_not_the_script_path(self):
        code, ans = self.run_main(
            ["pm2", "stop", "shellular", "--yes", "--json"],
            self.ctx("darwin", runner=FakeRunner(status=3)),
        )
        self.assertEqual((code, ans["result"]), (1, "failed"), ans)
        self.assertEqual(ans["detail"], "node stop exited 3")

    def test_logs_yes_asks_the_runner_to_cap_what_it_captures(self):
        code, ans = self.run_main(
            ["server", "logs", "fleet-server-status.timer", "--yes", "--json"], self.ctx()
        )
        self.assertEqual(code, 0, ans)
        self.assertEqual(self.runner.max_bytes_seen, [foc.LOG_MAX_BYTES * 4])

    def test_capped_capture_keeps_only_the_tail(self):
        import sys

        status, out = foc.run_command(
            [
                sys.executable,
                "-c",
                "import sys; sys.stdout.write('x' * 300000 + 'TAILMARK')",
            ],
            timeout=30,
            want_stdout=True,
            max_bytes=1000,
        )
        self.assertEqual(status, 0)
        self.assertEqual(len(out), 1000)
        self.assertTrue(out.endswith(b"TAILMARK"))

    def test_private_stderr_capture_is_bounded(self):
        import sys

        status, out = foc.run_command(
            [sys.executable, "-c", "import sys; sys.stderr.write('x' * 300000 + 'TAILMARK')"],
            timeout=30,
            want_stdout=True,
            max_bytes=1000,
            combine_stderr=True,
        )
        self.assertEqual(status, 0)
        self.assertEqual(len(out), 1000)
        self.assertTrue(out.endswith(b"TAILMARK"))

    def _assert_capped_capture_interrupt_cleans_up(self, stage):
        class Pipe:
            def __init__(self):
                self.closed = False

            def fileno(self):
                return 42

            def close(self):
                self.closed = True

        class Process:
            def __init__(self):
                self.stdout = Pipe()
                self.killed = False
                self.wait_calls = 0

            def poll(self):
                return None if not self.killed else -9

            def kill(self):
                self.killed = True

            def wait(self, timeout=None):
                self.wait_calls += 1
                if stage == "wait" and not self.killed:
                    raise KeyboardInterrupt
                return -9

        class Selector:
            def __init__(self):
                self.closed = False

            def register(self, fd, events):
                return None

            def select(self, timeout):
                if stage == "selector":
                    raise KeyboardInterrupt
                return [object()]

            def close(self):
                self.closed = True

        process = Process()
        selector = Selector()
        with (
            mock.patch.object(foc.subprocess, "Popen", return_value=process),
            mock.patch.object(foc.selectors, "DefaultSelector", return_value=selector),
            mock.patch.object(
                foc.os,
                "read",
                side_effect=KeyboardInterrupt if stage == "read" else None,
                return_value=b"",
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            foc._run_capped(["journalctl"], 30, None, 100)

        self.assertTrue(process.killed)
        self.assertEqual(process.wait_calls, 2 if stage == "wait" else 1)
        self.assertTrue(process.stdout.closed)
        self.assertTrue(selector.closed)

    def test_capped_capture_selector_interrupt_kills_and_reaps_child(self):
        self._assert_capped_capture_interrupt_cleans_up("selector")

    def test_capped_capture_read_interrupt_kills_and_reaps_child(self):
        self._assert_capped_capture_interrupt_cleans_up("read")

    def test_capped_capture_wait_interrupt_kills_and_reaps_child(self):
        self._assert_capped_capture_interrupt_cleans_up("wait")

    def test_text_output_strips_terminal_escapes_but_json_keeps_the_field(self):
        dirty = "a\x1b[31mred\x1b[0m\x07b\x1b]0;title\x07c\nd\te\x7f\x85f"
        answer = {
            "ok": True,
            "verb": "server logs",
            "target": "x.service",
            "commands": [],
            "result": "done",
            "detail": "1 journal lines",
            "output": dirty,
        }
        text_out = io.StringIO()
        foc.emit(answer, False, text_out)
        shown = text_out.getvalue()
        self.assertNotIn("\x1b", shown)
        self.assertNotIn("\x07", shown)
        self.assertNotIn("\x7f", shown)
        self.assertNotIn("\x85", shown)
        self.assertIn("aredbc\nd\tef", shown)
        json_out = io.StringIO()
        foc.emit(answer, True, json_out)
        self.assertEqual(json.loads(json_out.getvalue())["output"], dirty)


class LogsUnitTests(Base):
    """`server logs` reads the journal of the entry's `logsUnit`: a timer's own journal holds only
    Started and Stopped, so a timer reads the service it starts unless the entry says otherwise."""

    @staticmethod
    def document(**extra):
        row = {"unit": "x.timer", "scope": "user", "actions": ["stop"]}
        return {"schemaVersion": 1, "server": {"units": [dict(row, **extra)]}}

    def test_a_logs_unit_defaults_to_the_service_a_timer_starts_and_otherwise_to_itself(self):
        def entry(unit, scope, **extra):
            return dict({"unit": unit, "scope": scope, "actions": ["stop"]}, **extra)

        document = {
            "schemaVersion": 1,
            "server": {
                "units": [
                    entry("a.timer", "user"),
                    entry("b.service", "system"),
                    entry("c.timer", "system", logsUnit="other.service"),
                    entry("d.service", "user", logsUnit="d-worker.service"),
                    entry("e.timer", "user", logsUnit="e.timer"),
                    entry("x.y.timer", "user"),
                    entry("f" * 121 + ".timer", "user"),
                ]
            },
        }
        units = foc.validate_config(document)["units"]
        self.assertEqual(
            {name: row["logsUnit"] for name, row in units.items()},
            {
                "a.timer": "a.service",
                "b.service": "b.service",
                "c.timer": "other.service",
                "d.service": "d-worker.service",
                "e.timer": "e.timer",
                "x.y.timer": "x.y.service",
                "f" * 121 + ".timer": "f" * 121 + ".service",
            },
        )
        self.assertEqual(units["a.timer"]["scope"], "user")
        self.assertEqual(units["a.timer"]["actions"], ("stop",))

    def test_a_bad_logs_unit_refuses_the_whole_file(self):
        for value in (
            1,
            None,
            True,
            [],
            ["a.service"],
            {},
            "",
            " ",
            "../x.service",
            "/etc/x.service",
            "x.mount",
            "x.target",
            "x.socket",
            "x@y.service",
            "x.service\n",
            "x.service ",
            "-x.service",
            "a b.service",
            "x;id.service",
            "café.service",
            "x" * 122 + ".service",
            "service",
        ):
            with self.subTest(value=value), self.assertRaises(foc.Refused) as caught:
                foc.validate_config(self.document(logsUnit=value))
            self.assertIn("logsUnit", str(caught.exception))

    def test_the_repo_allowlists_timers_read_the_service_each_one_starts(self):
        config = foc.load_config()
        timers = [unit for unit in config["units"] if unit.endswith(".timer")]
        self.assertEqual(
            set(timers),
            {
                "fleet-server-status.timer",
                "fleet-cli-git-update.timer",
                "ct-deploy-guard.timer",
                "lane-auto-retire.timer",
            },
        )
        document = json.loads(Path(HERE, "fleet-ops-control.json").read_text())
        self.assertFalse([row for row in document["server"]["units"] if "logsUnit" in row])
        # Two of the timers are tracked in this repo, so their shipped files pin the service
        # each one starts.  The other two are host-only units (deploy/hetzner/manifest.toml
        # gaps SRV-S10 and SRV-S11):  no unit file is tracked for them, and the derivation
        # rests on the same-name service each one starts on the host, verified there on
        # 2026-12-02.
        tracked = {"fleet-server-status.timer", "fleet-cli-git-update.timer"}
        for unit in timers:
            with self.subTest(unit=unit):
                expected = unit[: -len(".timer")] + ".service"
                self.assertEqual(config["units"][unit]["logsUnit"], expected)
                if unit in tracked:
                    shipped = Path(HERE, "systemd", unit).read_text()
                    # The service a timer starts is the one of its name unless it says `Unit=`.
                    self.assertNotIn("Unit=", shipped)
                    self.assertTrue(Path(HERE, "systemd", expected).is_file())
        self.assertEqual(
            config["units"]["fleet-server-status.timer"]["logsUnit"], "fleet-server-status.service"
        )
        self.assertEqual(
            config["units"]["fleet-cli-git-update.timer"]["logsUnit"],
            "fleet-cli-git-update.service",
        )

    def configure(self, *units):
        rows = [dict({"actions": ["restart"]}, **unit) for unit in units]
        self.config_path.write_text(json.dumps({"schemaVersion": 1, "server": {"units": rows}}))

    def logs(self, unit, mode="--plan", runner=None):
        return self.run_main(["server", "logs", unit, mode, "--json"], self.ctx(runner=runner))

    def test_a_timer_plans_the_journal_of_its_service_in_both_scopes(self):
        self.configure({"unit": "a.timer", "scope": "user"}, {"unit": "b.timer", "scope": "system"})
        for unit, user in (("a.timer", True), ("b.timer", False)):
            with self.subTest(unit=unit):
                code, answer = self.logs(unit)
                self.assertEqual((code, answer["result"]), (0, "planned"))
                (argv,) = answer["commands"]
                self.assertTrue(argv[0].endswith("journalctl"))
                expected = unit.replace(".timer", ".service")
                self.assertEqual(
                    argv[1:],
                    (["--user"] if user else []) + ["-u", expected, "-n", "200", "--no-pager"],
                )
                self.assertEqual(answer["logsUnit"], expected)
                self.assertEqual(answer["target"], unit)
                self.assertEqual(self.runner.calls, [])
                self.assertEqual(self.audit_rows(), [])

    def test_a_service_reads_its_own_journal(self):
        self.configure({"unit": "docker.service", "scope": "system"})
        code, answer = self.logs("docker.service")
        self.assertEqual(code, 0)
        self.assertEqual(
            answer["commands"][0][1:], ["-u", "docker.service", "-n", "200", "--no-pager"]
        )
        self.assertEqual(answer["logsUnit"], "docker.service")

    def test_an_entry_may_name_another_unit_and_the_scope_stays_the_entrys(self):
        self.configure(
            {"unit": "a.timer", "scope": "user", "logsUnit": "a-worker.service"},
            {"unit": "b.service", "scope": "system", "logsUnit": "b-helper.service"},
        )
        code, answer = self.logs("a.timer")
        self.assertEqual(
            answer["commands"][0][1:],
            ["--user", "-u", "a-worker.service", "-n", "200", "--no-pager"],
        )
        self.assertEqual(answer["logsUnit"], "a-worker.service")
        code, answer = self.logs("b.service")
        self.assertEqual(
            answer["commands"][0][1:], ["-u", "b-helper.service", "-n", "200", "--no-pager"]
        )

    def test_the_yes_run_reads_that_journal_and_the_audit_names_the_requested_unit(self):
        self.configure({"unit": "a.timer", "scope": "user"})
        runner = FakeRunner()
        code, answer = self.logs("a.timer", "--yes", runner)
        self.assertEqual((code, answer["result"]), (0, "done"))
        ((argv, _env),) = runner.calls
        self.assertEqual(argv[1:], ["--user", "-u", "a.service", "-n", "200", "--no-pager"])
        self.assertEqual(answer["logsUnit"], "a.service")
        self.assertEqual(answer["output"], "line one\nline two\n")
        (row,) = self.audit_rows()
        self.assertEqual((row["verb"], row["target"], row["lines"]), ("server logs", "a.timer", 2))
        self.assertNotIn("a.service", json.dumps(row))

    def test_a_failed_read_still_names_the_unit_it_tried(self):
        self.configure({"unit": "a.timer", "scope": "user"})
        code, answer = self.logs("a.timer", "--yes", FakeRunner(status=1))
        self.assertEqual((code, answer["result"], answer["logsUnit"]), (1, "failed", "a.service"))

    def test_a_refused_logs_request_has_no_logs_unit(self):
        self.configure({"unit": "a.timer", "scope": "user"})
        for unit in ("b.timer", "a.service", "../x.service", "a.timer\n"):
            code, answer = self.logs(unit)
            self.assertEqual((code, answer["result"]), (2, "refused"), unit)
            self.assertNotIn("logsUnit", answer)

    def test_the_other_verbs_are_not_changed_by_a_logs_unit(self):
        self.configure({"unit": "a.timer", "scope": "user", "logsUnit": "other.service"})
        code, answer = self.run_main(
            ["server", "restart", "a.timer", "--plan", "--json"], self.ctx()
        )
        self.assertEqual(code, 0)
        self.assertEqual(answer["commands"][0][1:], ["--user", "restart", "a.timer"])
        self.assertEqual(set(answer), {"ok", "verb", "target", "commands", "result", "detail"})

    def test_the_signed_plan_of_logs_changes_only_in_its_commands(self):
        ctx = self.ctx()
        config = foc.load_config(ctx.config_path)
        commands, _note, audit_target = foc.plan_request(
            ctx, config, "server", "logs", "fleet-server-status.timer"
        )
        self.assertEqual(audit_target, "fleet-server-status.timer")
        plan = foc.plan_object(
            "server", "logs", "fleet-server-status.timer", commands, audit_target
        )
        self.assertEqual(
            set(plan), {"contract", "scope", "action", "target", "commands", "auditTarget"}
        )
        self.assertEqual(plan["target"], "fleet-server-status.timer")
        self.assertEqual(plan["auditTarget"], "fleet-server-status.timer")
        (argv,) = plan["commands"]
        self.assertEqual(
            argv[1:], ["--user", "-u", "fleet-server-status.service", "-n", "200", "--no-pager"]
        )

    def test_the_logs_unit_of_a_timer_is_not_the_timer_so_the_plan_hash_moved(self):
        # Before this change a timer's plan read `-u <timer>`; the old argv is no longer planned
        # for either repo timer, so a plan signed before the helper was replaced cannot be run.
        ctx = self.ctx()
        for timer in ("fleet-server-status.timer", "fleet-cli-git-update.timer"):
            commands, _, _ = foc.plan_request(
                ctx, foc.load_config(ctx.config_path), "server", "logs", timer
            )
            self.assertNotIn(timer, commands[0], timer)


class RouterHealthTests(Base):
    """`server router-health server --plan`: read-only reduction of loopback 8794 `/health`."""

    SECRET_URL = "https://" + "secret-host.example/hook/123"
    SECRET_WORD = "private-router-detail-not-shown"

    def health_document(self):
        return {
            "healthy": False,
            "seats": {
                "CLAUDE": {"healthy": True, "delivery": True, "mac_route": "configured"},
                "AG": {"healthy": True, "delivery": False},
                "CODEX": {
                    "healthy": False,
                    "delivery": True,
                    "reason": "registry-not-configured",
                },
                "GROK": {
                    "healthy": False,
                    "delivery": False,
                    "reason": "routine-key-unavailable:missing",
                },
                "MC": {"healthy": False, "reason": "not-installed"},
                "ZC": {
                    "healthy": False,
                    "reason": "seat-not-served:start-error-OSError",
                },
            },
        }

    def plan_health(self, doc=None, reason=None, argv=None, **ctx_args):
        context = self.ctx(**ctx_args)
        if doc is None and reason is None:
            doc = self.health_document()
        context.router_health = lambda: (doc, reason)
        return self.run_main(
            argv or ["server", "router-health", "server", "--plan", "--json"], context
        )

    def test_the_router_health_answer_has_the_documented_shape(self):
        code, answer = self.plan_health()
        self.assertEqual(
            (code, answer["ok"], answer["result"], answer["verb"], answer["target"]),
            (0, True, "planned", "server router-health", "server"),
        )
        self.assertEqual(
            answer["routerHealth"],
            {
                "schema": 1,
                "generated_at": stamp(NOW),
                "instance": "server",
                "healthy": False,
                "counts": {
                    "total": 6,
                    "installed": 5,
                    "not_installed": 1,
                    "healthy": 2,
                    "delivery_on": 2,
                    "registry_configured": 2,
                },
                "truncated": False,
                "dropped": 0,
                "seats": [
                    {
                        "seat": "AG",
                        "installed": True,
                        "healthy": True,
                        "delivery": False,
                        "registry_configured": True,
                        "mac_route": None,
                        "reason": None,
                    },
                    {
                        "seat": "CLAUDE",
                        "installed": True,
                        "healthy": True,
                        "delivery": True,
                        "registry_configured": True,
                        "mac_route": "configured",
                        "reason": None,
                    },
                    {
                        "seat": "CODEX",
                        "installed": True,
                        "healthy": False,
                        "delivery": True,
                        "registry_configured": False,
                        "mac_route": None,
                        "reason": "registry_not_configured",
                    },
                    {
                        "seat": "GROK",
                        "installed": True,
                        "healthy": False,
                        "delivery": False,
                        "registry_configured": None,
                        "mac_route": None,
                        "reason": "routine_key_unavailable",
                    },
                    {
                        "seat": "MC",
                        "installed": False,
                        "healthy": False,
                        "delivery": None,
                        "registry_configured": None,
                        "mac_route": None,
                        "reason": "not_installed",
                    },
                    {
                        "seat": "ZC",
                        "installed": True,
                        "healthy": False,
                        "delivery": None,
                        "registry_configured": None,
                        "mac_route": None,
                        "reason": "seat_not_served",
                    },
                ],
            },
        )
        self.assertEqual(self.audit_rows(), [])

    def test_hostile_values_and_seat_cap_are_bounded_without_leaks(self):
        seats = {
            f"SEAT{i:02d}": {"healthy": True, "delivery": True}
            for i in range(foc.OPERATOR_MAX_SEATS + 3)
        }
        seats["AG"] = {
            "healthy": False,
            "delivery": False,
            "reason": f"{self.SECRET_URL} {self.SECRET_WORD}",
        }
        code, answer = self.plan_health(doc={"healthy": "yes", "seats": seats})
        self.assertEqual(code, 0)
        rh = answer["routerHealth"]
        self.assertIsNone(rh["healthy"])
        self.assertTrue(rh["truncated"])
        self.assertEqual(rh["dropped"], 0)
        by_seat = {row["seat"]: row for row in rh["seats"]}
        self.assertEqual(
            by_seat["AG"],
            {
                "seat": "AG",
                "installed": True,
                "healthy": False,
                "delivery": False,
                "registry_configured": None,
                "mac_route": None,
                "reason": "other",
            },
        )
        text = json.dumps(answer)
        self.assertNotIn(self.SECRET_URL, text)
        self.assertNotIn(self.SECRET_WORD, text)
        for bad_seats in (
            {"!BAD": {"healthy": True, "delivery": True}},
            {"AG": "not-a-dict"},
            {"AG": {"healthy": 1, "delivery": True}},
            {"AG": {"healthy": True, "delivery": "yes"}},
            {"AG": {"healthy": True, "delivery": False, "reason": 123}},
        ):
            with self.subTest(bad_seats=bad_seats):
                bad_code, bad_ans = self.plan_health(doc={"healthy": True, "seats": bad_seats})
                self.assertEqual(
                    (bad_code, bad_ans["ok"], bad_ans["result"], bad_ans["errorCode"]),
                    (1, False, "unavailable", "not_json"),
                )

    def test_refusals_and_unavailable_states(self):
        code, mac_target = self.plan_health(
            argv=["server", "router-health", "mac", "--plan", "--json"]
        )
        self.assertEqual((code, mac_target["result"]), (2, "refused"))
        code, darwin_ans = self.plan_health(platform="darwin")
        self.assertEqual((code, darwin_ans["result"]), (2, "refused"))
        for err_code in foc.ROUTER_HEALTH_UNAVAILABLE:
            with self.subTest(errorCode=err_code):
                code, ans = self.plan_health(doc=None, reason=err_code)
                self.assertEqual(
                    (code, ans["ok"], ans["result"], ans["errorCode"]),
                    (1, False, "unavailable", err_code),
                )
        code, bad_doc = self.plan_health(doc={"healthy": True, "seats": "not-a-dict"})
        self.assertEqual(
            (code, bad_doc["ok"], bad_doc["result"], bad_doc["errorCode"]),
            (1, False, "unavailable", "not_json"),
        )
        self.assertEqual(self.audit_rows(), [])
        code, yes_ans = self.plan_health(
            argv=["server", "router-health", "server", "--yes", "--json"]
        )
        self.assertEqual((code, yes_ans["result"]), (2, "refused"))
        rows = self.audit_rows()
        self.assertEqual(
            [(r["verb"], r["result"]) for r in rows], [("server router-health", "refused")]
        )

    def test_ssh_forced_command_accepts_router_health(self):
        words = foc.parse_ssh_command("server router-health server --plan --json")
        self.assertEqual(words, ["server", "router-health", "server", "--plan", "--json"])
        ctx = self.ctx(
            environ={"SSH_ORIGINAL_COMMAND": "server router-health server --plan --json"}
        )
        ctx.router_health = lambda: (self.health_document(), None)
        out = io.StringIO()
        code = foc.main(["--from-ssh"], ctx=ctx, out=out)
        answer = json.loads(out.getvalue())
        self.assertEqual((code, answer["ok"], answer["result"]), (0, True, "planned"))
        self.assertIn("routerHealth", answer)

    def test_read_router_health_http_handles_200_503_errors_redirects_and_limits(self):
        import http.server
        import socketserver
        import threading

        state = {
            "status": 200,
            "body": b'{"healthy": true, "seats": {"CLAUDE": {"healthy": true, "delivery": true}}}',
            "headers": {},
        }

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(state["status"])
                for k, v in state["headers"].items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(state["body"])

            def log_message(self, format, *args):
                pass

        class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True

        with Server(("127.0.0.1", 0), Handler) as srv:
            port = srv.server_address[1]
            url = f"http://127.0.0.1:{port}/health"
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                old_proxy = os.environ.get("HTTP_PROXY")
                os.environ["HTTP_PROXY"] = "http://127.0.0.1:9"
                try:
                    doc, err = foc.read_router_health_http(url=url)
                    self.assertIsNone(err)
                    self.assertEqual(doc["healthy"], True)
                    # The real router sends a Content-Length:  http.client closes the response,
                    # and its socket, as soon as that many bytes are read.  The reader must stop
                    # there, not set a timeout on the closed socket (read_failed on the server).
                    state["headers"] = {"Content-Length": str(len(state["body"]))}
                    doc, err = foc.read_router_health_http(url=url)
                    self.assertIsNone(err)
                    self.assertEqual(doc["healthy"], True)
                    state["headers"] = {}
                    state.update(
                        status=503,
                        body=b'{"healthy": false, "seats": {"MC": {"healthy": false, "reason": "not-installed"}}}',
                    )
                    doc, err = foc.read_router_health_http(url=url)
                    self.assertIsNone(err)
                    self.assertEqual(doc["healthy"], False)
                    state.update(status=500, body=b"{}")
                    self.assertEqual(foc.read_router_health_http(url=url), (None, "bad_status"))
                    state.update(
                        status=302, body=b"{}", headers={"Location": "https://example.invalid/"}
                    )
                    self.assertEqual(foc.read_router_health_http(url=url), (None, "bad_status"))
                    state.update(status=200, headers={}, body=b"not-json")
                    self.assertEqual(foc.read_router_health_http(url=url), (None, "not_json"))
                    state.update(status=200, body=b'{"healthy": true}')
                    self.assertEqual(foc.read_router_health_http(url=url), (None, "not_json"))
                    state.update(status=200, body=b'{"healthy": true, "seats": {}}')
                    self.assertEqual(
                        foc.read_router_health_http(url=url, max_bytes=8), (None, "too_large")
                    )
                    deep_body = (b"[" * 20) + b"0" + (b"]" * 20)
                    state.update(
                        status=200,
                        body=b'{"healthy": true, "seats": {}, "deep": ' + deep_body + b"}",
                    )
                    self.assertEqual(foc.read_router_health_http(url=url), (None, "not_json"))
                    wide_body = (
                        b'{"healthy": true, "seats": {}, "extra": ['
                        + b",".join([b"0"] * 10050)
                        + b"]}"
                    )
                    state.update(status=200, body=wide_body)
                    self.assertEqual(foc.read_router_health_http(url=url), (None, "not_json"))
                finally:
                    if old_proxy is None:
                        os.environ.pop("HTTP_PROXY", None)
                    else:
                        os.environ["HTTP_PROXY"] = old_proxy
            finally:
                srv.shutdown()
        self.assertEqual(foc.read_router_health_http(url=url), (None, "router_not_running"))

    def test_a_known_length_body_is_complete_without_another_read(self):
        # Python 3.9's HTTPResponse.read1 neither counts a known length down nor closes the
        # response, so isclosed() stays false:  the reader must stop on the Content-Length
        # instead of reading again and waiting on the kept-alive socket.
        body = b'{"healthy": true, "seats": {}}'

        class Headers(dict):
            pass

        class KeptAlive:
            headers = Headers({"Content-Length": str(len(body))})

            def __init__(self):
                self.sent = False
                self.reads = 0

            def isclosed(self):
                return False

            def read1(self, size):
                self.reads += 1
                if self.sent:
                    raise AssertionError("read again after the declared length")
                self.sent = True
                return body[:size]

        response = KeptAlive()
        deadline = foc.time.monotonic() + 5
        self.assertEqual(foc._read_router_health_body(response, 1024, deadline), body)
        self.assertEqual(response.reads, 1)
        # A declared length above the cap still reads only the cap plus one byte, which the
        # caller answers as too_large.
        response = KeptAlive()
        response.headers = Headers({"Content-Length": "999999"})
        self.assertEqual(len(foc._read_router_health_body(response, 8, deadline)), 9)
        # A missing or unreadable Content-Length leaves the length undeclared.
        for headers in (Headers(), Headers({"Content-Length": "x"}), None):
            response = KeptAlive()
            response.headers = headers
            self.assertIsNone(foc._declared_length(response))

    def test_read_router_health_http_times_out_slow_trickle_peer(self):
        import http.server
        import socketserver
        import threading

        class TrickleHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "100")
                self.end_headers()
                try:
                    for _ in range(20):
                        self.wfile.write(b"{")
                        self.wfile.flush()
                        time.sleep(0.05)
                except OSError:
                    pass

            def log_message(self, format, *args):
                pass

        class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True

        with Server(("127.0.0.1", 0), TrickleHandler) as srv:
            port = srv.server_address[1]
            url = f"http://127.0.0.1:{port}/health"
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                started = time.monotonic()
                result = foc.read_router_health_http(url=url, timeout=0.25)
                elapsed = time.monotonic() - started
                self.assertEqual(result, (None, "timeout"))
                self.assertLess(elapsed, 0.9)
            finally:
                srv.shutdown()


class TestWakeReader:
    """Stands in for `run_bounded_read`:  answers the registry read (the sessions program) with
    `sessions`, and the test-wake command as the container's `simple-chat daemon test-wake --json`
    would, after checking its fixed argv."""

    def __init__(
        self,
        status=0,
        report=None,
        stderr=b"",
        over=False,
        raw=None,
        sessions=None,
        registry_status=0,
    ):
        self.status = status
        self.report = report
        self.stderr = stderr
        self.over = over
        self.raw = raw
        self.sessions = sessions
        self.registry_status = registry_status
        self.calls = []
        self.registry_calls = []

    def __call__(self, argv, timeout=None, env=None, max_bytes=None):
        if "-c" in argv:
            self.registry_calls.append(list(argv))
            assert argv[1:6] == [
                "exec",
                "--user",
                "simpletools",
                "eavesdropper",
                "/usr/local/bin/python3",
            ], argv
            body = json.dumps(self.sessions).encode() if self.sessions is not None else b""
            return self.registry_status, body, b"", False
        self.calls.append((list(argv), dict(env or {}), timeout, max_bytes))
        if self.raw is not None:
            out = self.raw
        else:
            out = json.dumps(self.report).encode() if self.report is not None else b""
        return self.status, (b"" if self.over else out), self.stderr, self.over


class TestWakeTests(Base):
    """`server test-wake SEAT.LETTER.GEN.HOST`:  one dry-run wake to one exact registry chat,
    answered as code words, never with a fallback."""

    SESSION = "-".join(["0123abcd", "4567", "89ab", "cdef", "0123456789ab"])
    LINK = "https://" + "example.invalid/#narrow/near/1"
    TOPIC = "a private topic name"
    BODY = "please read this private message body"
    HOST = "router-host.example.invalid"
    HIDDEN = (SESSION, LINK, TOPIC, BODY, HOST, "CLAUDE_ROUTINE_URL", "WAKE_ROUTER_KEY")
    WAKE_ID = "test-wake-20261118T053000Z-0a1b2c3d"
    TARGET = "CLAUDE.BB.2.S"
    ISO = "2026-11-17T18:00:00Z"

    def registry(self, *rows):
        """What the sessions program prints:  one live row per (seat, host, letter, generation)."""
        listed = rows or (("CLAUDE", "server", "BB", 2),)
        return {
            "counts": [["active", len(listed)], ["closed", 0]],
            "rows": [
                [
                    seat,
                    "claude",
                    host,
                    "active",
                    "none",
                    self.ISO,
                    self.ISO,
                    letter,
                    gen,
                    None,
                    None,
                    "[]",
                ]
                for seat, host, letter, gen in listed
            ],
        }

    def report(self, **changes):
        report = {
            "seat": "CLAUDE",
            "routine": {
                "url_env": "CLAUDE_ROUTINE_URL",
                "key_env": "WAKE_ROUTER_KEY",
                "auth": "bearer",
                "method": "POST",
                "host": self.HOST,
            },
            "router_health": {"healthy": True, "delivery": True, "reason": None},
            "request": {
                "wake_id": self.WAKE_ID,
                "topic": self.TOPIC,
                "content": self.BODY,
                "test": True,
            },
            "http_status": 200,
            "answer": {
                "test": True,
                "status": "test",
                "wake_id": self.WAKE_ID,
                "receipt_id": "0011223344556677",
                "seat": "CLAUDE",
                "letter": "BB",
                "letter_live": True,
                "picked": "letter",
                "picked_letter": "BB",
                "picked_generation": 2,
                "session_id": self.SESSION,
                "host": "server",
                "thread_link": self.LINK,
                "reason": "addressed-letter",
                "candidates": [self.SESSION, "other"],
                "link_note": self.BODY,
                "delivered": False,
            },
            "dry_run": True,
            "picked": True,
            "addressed": True,
            "passed": True,
        }
        report.update(changes)
        return report

    def go(self, mode="--yes", target=None, reader=None, **ctx_args):
        context = self.ctx(**ctx_args)
        self.reader = reader or TestWakeReader(report=self.report(), sessions=self.registry())
        if self.reader.sessions is None and self.reader.registry_status == 0:
            self.reader.sessions = self.registry()
        context.reader = self.reader
        return self.run_main(
            ["server", "test-wake", target or self.TARGET, mode, "--json"], context
        )

    def assert_nothing_hidden(self, answer):
        text = json.dumps(answer)
        for hidden in self.HIDDEN:
            self.assertNotIn(hidden, text)

    def test_a_plan_confirms_the_chat_shows_the_one_command_and_sends_nothing(self):
        code, answer = self.go(mode="--plan")
        self.assertEqual((code, answer["ok"], answer["result"]), (0, True, "planned"))
        self.assertEqual(
            answer["commands"],
            [
                [
                    answer["commands"][0][0],
                    "exec",
                    "--user",
                    "simpletools",
                    "eavesdropper",
                    "/app/scripts/simple_tools/server/entrypoint.sh",
                    "daemon",
                    "test-wake",
                    "--seat",
                    "CLAUDE",
                    "--letter",
                    "BB",
                    "--json",
                ]
            ],
        )
        self.assertEqual(
            answer["testWakeTarget"],
            {"seat": "CLAUDE", "letter": "BB", "generation": 2, "host": "server"},
        )
        self.assertIn("CLAUDE BB.2 (server)", answer["detail"])
        self.assertEqual(len(self.reader.registry_calls), 1)
        self.assertEqual(self.reader.calls, [])
        self.assertEqual(self.audit_rows(), [])

    def test_a_chat_that_is_gone_or_not_one_row_is_refused_and_nothing_is_sent(self):
        cases = {
            "target_gone": TestWakeReader(
                report=self.report(), sessions=self.registry(("CLAUDE", "server", "BB", 3))
            ),
            "target_ambiguous": TestWakeReader(
                report=self.report(),
                sessions=self.registry(
                    ("CLAUDE", "server", "BB", 2), ("CLAUDE", "server", "BB", 2)
                ),
            ),
            "registry_unavailable": TestWakeReader(report=self.report(), registry_status=1),
        }
        for word, reader in cases.items():
            for mode in ("--plan", "--yes"):
                with self.subTest(word=word, mode=mode):
                    code, answer = self.go(mode=mode, reader=reader)
                    self.assertEqual(
                        (code, answer["result"], answer.get("errorCode")), (2, "refused", word)
                    )
                    self.assertEqual(reader.calls, [], "nothing goes to the router")
        # A chat on another host, or another seat's chat with the letter, is not the target.
        for rows in ((("CLAUDE", "mac", "BB", 2),), (("CODEX", "server", "BB", 2),)):
            with self.subTest(rows=rows):
                code, answer = self.go(
                    mode="--plan", reader=TestWakeReader(sessions=self.registry(*rows))
                )
                self.assertEqual((code, answer.get("errorCode")), (2, "target_gone"))

    def test_a_passed_dry_run_is_accepted_and_never_delivered(self):
        code, answer = self.go()
        self.assertEqual((code, answer["ok"], answer["result"]), (0, True, "done"))
        self.assertEqual(
            answer["testWake"],
            {
                "target": {"seat": "CLAUDE", "letter": "BB", "generation": 2, "host": "server"},
                "mode": "dry_run",
                "passed": True,
                "accepted": True,
                "delivered": False,
                "dryRun": True,
                "picked": True,
                "wakeId": self.WAKE_ID,
                "httpStatus": 200,
                "error": None,
                "router": {"healthy": True, "delivery": True, "reason": None},
                "answer": {
                    "status": "test",
                    "pick": "letter",
                    "pickedLetter": "BB",
                    "pickedGeneration": 2,
                    "host": "server",
                    "reason": "addressed_letter",
                    "delivered": False,
                    "letterLive": True,
                    "candidates": 2,
                },
            },
        )
        self.assertIn("accepted the dry run for CLAUDE BB.2 (server)", answer["detail"])
        self.assertIn("delivers nothing", answer["detail"])
        self.assertNotIn(" delivered ", answer["detail"])
        self.assert_nothing_hidden(answer)
        argv, env, timeout, max_bytes = self.reader.calls[0]
        self.assertEqual(argv, answer["commands"][0])
        self.assertEqual(set(env), {"PATH", "DOCKER_HOST", "DOCKER_CONFIG", "HOME"})
        self.assertEqual((timeout, max_bytes), (foc.TEST_WAKE_TIMEOUT, foc.TEST_WAKE_MAX_BYTES))
        self.assertEqual(len(self.reader.registry_calls), 1, "confirmed again just before the run")
        rows = self.audit_rows()
        self.assertEqual(
            [(r["verb"], r["target"], r["result"]) for r in rows],
            [("server test-wake", self.TARGET, "done")],
        )

    def test_a_router_answer_that_says_delivered_is_still_never_delivered(self):
        report = self.report()
        report["answer"]["delivered"] = True
        code, answer = self.go(reader=TestWakeReader(status=0, report=report))
        self.assertIs(answer["testWake"]["delivered"], False)

    def test_a_pick_of_any_other_chat_fails_and_is_never_a_fallback(self):
        other_generation = self.report()
        other_generation["answer"]["picked_generation"] = 1
        other_host = self.report()
        other_host["answer"]["host"] = "mac"
        other_letter = self.report(passed=False, addressed=False)
        other_letter["answer"]["picked_letter"] = "CC"
        cases = (
            (other_generation, 0, "wrong_target"),
            (other_host, 0, "wrong_target"),
            (other_letter, 1, "letter_not_picked"),
        )
        for report, status, word in cases:
            with self.subTest(word=word, answer=report["answer"]["picked_letter"]):
                code, answer = self.go(reader=TestWakeReader(status=status, report=report))
                self.assertEqual(
                    (code, answer["ok"], answer["result"], answer["errorCode"]),
                    (1, False, "failed", word),
                )
                self.assertFalse(answer["testWake"]["passed"])
                self.assertIn("nothing was delivered", answer["detail"])

    def test_a_dry_run_that_picked_no_chat_fails_with_its_word(self):
        report = self.report(picked=False, passed=False)
        report["answer"].update(
            picked_letter="", picked_generation=0, session_id="", reason="no-live-session"
        )
        code, answer = self.go(reader=TestWakeReader(status=1, report=report))
        self.assertEqual(
            (code, answer["ok"], answer["result"], answer["errorCode"]),
            (1, False, "failed", "no_pick"),
        )
        self.assertIn("reason no_live_session", answer["detail"])
        self.assertIsNone(answer["testWake"]["answer"]["pickedLetter"])
        self.assert_nothing_hidden(answer)
        self.assertEqual([r["result"] for r in self.audit_rows()], ["failed"])

    def test_the_commands_own_error_is_kept_only_as_a_known_word(self):
        cases = {
            "not_the_router": "not_the_router",
            "router_unreachable": "router_unreachable",
            "routine_not_configured: environment variable not set: CLAUDE_ROUTINE_URL": "routine_not_configured",
            "HTTP 401 from %s" % self.HOST: "not_accepted",
            "%s said no" % self.LINK: "not_accepted",
        }
        for error, word in cases.items():
            with self.subTest(error=error[:30]):
                report = {
                    "seat": "CLAUDE",
                    "routine": {"host": self.HOST},
                    "error": error,
                    "passed": False,
                }
                code, answer = self.go(reader=TestWakeReader(status=1, report=report))
                self.assertEqual((code, answer["result"], answer["errorCode"]), (1, "failed", word))
                self.assertEqual(answer["testWake"]["error"], word)
                self.assertFalse(answer["testWake"]["accepted"])
                self.assert_nothing_hidden(answer)
                if error != word:
                    self.assertNotIn(error, json.dumps(answer))

    def test_a_report_that_says_passed_with_a_failing_exit_is_not_done(self):
        code, answer = self.go(reader=TestWakeReader(status=1, report=self.report()))
        self.assertEqual(
            (code, answer["result"], answer["errorCode"]), (1, "failed", "not_accepted")
        )
        self.assertFalse(answer["testWake"]["passed"])

    def test_usage_refusals_and_container_trouble_are_words(self):
        usage = {
            b"simple-chat: seat CODEX is not a loaded seat in /data/listener.toml": "seat_not_loaded",
            b"simple-chat: seat FX has no routine in /data/listener.toml (wake = inbox)": "no_routine",
            b"something else": "usage",
        }
        for stderr, word in usage.items():
            with self.subTest(stderr=stderr):
                code, answer = self.go(reader=TestWakeReader(status=2, stderr=stderr))
                self.assertEqual((code, answer["result"], answer["errorCode"]), (1, "failed", word))
                self.assertNotIn("listener.toml", json.dumps(answer))
        trouble = {
            "timeout": TestWakeReader(status=124),
            "docker_unavailable": TestWakeReader(status=127),
            "too_large": TestWakeReader(status=-9, over=True),
            "container_not_running": TestWakeReader(
                status=1, stderr=b"Error: container x is not running", raw=b""
            ),
            "not_json": TestWakeReader(status=0, raw=b"not json"),
        }
        for word, reader in trouble.items():
            with self.subTest(word=word):
                code, answer = self.go(reader=reader)
                self.assertEqual((code, answer["result"], answer["errorCode"]), (1, "failed", word))

    def test_a_bad_target_a_mac_and_the_muster_route_are_refused(self):
        for target in (
            "CLAUDE",
            "claude.BB.2.S",
            "CLAUDE.BB.0.S",
            "CLAUDE.BBB.2.S",
            "CLAUDE.BB.2.X",
            "CLAUDE.BB.2",
            "A" * 40 + ".BB.2.S",
            "CLAUDE;rm.BB.2.S",
        ):
            with self.subTest(target=target):
                code, answer = self.go(mode="--plan", target=target)
                self.assertEqual((code, answer["result"]), (2, "refused"))
                self.assertEqual(self.reader.registry_calls, [])
        code, answer = self.go(mode="--plan", platform="darwin")
        self.assertEqual((code, answer["result"]), (2, "refused"))
        answer, code = foc.handle(
            self.ctx(),
            "server",
            "test-wake",
            self.TARGET,
            "yes",
            require_approval=True,
            approval={},
        )
        self.assertEqual((code, answer["result"]), (2, "refused"))

    def test_an_unexpected_error_in_the_run_still_writes_its_one_audit_row(self):
        # Kody, PR 2299:  a run that raised must not leave the audit log without a row.
        reader = TestWakeReader(report=self.report(), sessions=self.registry())

        def broken(ctx, chat):
            raise RuntimeError("unexpected")

        with mock.patch.object(foc, "run_test_wake", broken):
            code, answer = self.go(reader=reader)
        self.assertEqual(
            (code, answer["result"], answer["errorCode"]), (1, "failed", "test_wake_failed")
        )
        self.assertNotIn("unexpected", json.dumps(answer))
        self.assertEqual(
            [(r["verb"], r["target"], r["result"]) for r in self.audit_rows()],
            [("server test-wake", self.TARGET, "failed")],
        )

    def test_a_run_takes_the_one_action_lock(self):
        lock = self.state / "ops-control.lock"
        fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            code, answer = self.go()
        finally:
            os.close(fd)
        self.assertEqual(
            (code, answer["result"], answer.get("errorCode")), (2, "refused", "action_busy")
        )
        self.assertEqual(self.reader.calls, [])

    def test_ssh_forced_command_accepts_test_wake(self):
        for mode in ("--plan", "--yes"):
            words = foc.parse_ssh_command(f"server test-wake {self.TARGET} {mode} --json")
            self.assertEqual(words, ["server", "test-wake", self.TARGET, mode, "--json"])
        ctx = self.ctx(
            environ={"SSH_ORIGINAL_COMMAND": f"server test-wake {self.TARGET} --yes --json"}
        )
        ctx.reader = TestWakeReader(report=self.report(), sessions=self.registry())
        out = io.StringIO()
        code = foc.main(["--from-ssh"], ctx=ctx, out=out)
        answer = json.loads(out.getvalue())
        self.assertEqual((code, answer["ok"], answer["result"]), (0, True, "done"))
        self.assertEqual(answer["testWake"]["wakeId"], self.WAKE_ID)


class PauseReader:
    """Stands in for `run_bounded_read`:  answers the status read (`cat` of status.json) with the
    next of `statuses` (the last one repeats), and the pause or resume command with `status`."""

    def __init__(self, statuses, status=0, stderr=b"", over=False, raise_on_run=False):
        self.statuses = list(statuses)
        self.status = status
        self.stderr = stderr
        self.over = over
        self.raise_on_run = raise_on_run
        self.reads = 0
        self.runs = []

    def __call__(self, argv, timeout=None, env=None, max_bytes=None):
        if argv[-1] == "/data/listener/status.json":
            index = min(self.reads, len(self.statuses) - 1)
            self.reads += 1
            document = self.statuses[index]
            if document is None:
                return (
                    1,
                    b"",
                    b"Error response from daemon: container eavesdropper is not running",
                    False,
                )
            return 0, json.dumps(document).encode(), b"", False
        assert argv[1:8] == [
            "exec",
            "--user",
            "simpletools",
            "eavesdropper",
            "/app/scripts/simple_tools/server/entrypoint.sh",
            "daemon",
            argv[7],
        ], argv
        self.runs.append((list(argv), timeout, max_bytes))
        if self.raise_on_run:
            raise RuntimeError("the reader broke after the command may have run")
        return self.status, b"paused CLAUDE (wakes and live interrupts)\n", self.stderr, self.over


class PauseTests(Base):
    """`server pause|pause-wakes|resume server|SEAT` (AFC-832):  the Eavesdropper's own kill switch,
    a deliberate previewed gesture, read back from the status and never from the command's text."""

    EMAIL = "someone@" + "example.invalid"

    def status(self, pause=None):
        # The listener publishes its pause file as read:  `{}` when nothing is paused.
        return {
            "updated": NOW,
            "seats": {"CLAUDE": {"connected": True}, "CODEX": {"connected": True}},
            "pause": {} if pause is None else pause,
        }

    def entry(self, wakes_only=False, by="cli"):
        return {"wakes_only": wakes_only, "by": by, "ts": NOW - 30, "message_id": None}

    def go(self, verb, target, mode="--yes", reader=None):
        context = self.ctx()
        clock = {"now": 1000.0}
        context.monotonic = lambda: clock["now"]
        context.sleep = lambda seconds: clock.__setitem__("now", clock["now"] + seconds)
        self.reader = reader
        context.reader = reader
        return self.run_main(["server", verb, target, mode, "--json"], context)

    def test_a_plan_shows_the_one_command_and_the_pause_in_force_and_runs_nothing(self):
        reader = PauseReader([self.status({"CODEX": self.entry(wakes_only=True)})])
        code, answer = self.go("pause", "server", mode="--plan", reader=reader)
        self.assertEqual((code, answer["ok"], answer["result"]), (0, True, "planned"))
        argv = answer["commands"][0]
        self.assertEqual(
            argv[1:],
            [
                "exec",
                "--user",
                "simpletools",
                "eavesdropper",
                "/app/scripts/simple_tools/server/entrypoint.sh",
                "daemon",
                "pause",
            ],
        )
        self.assertEqual(answer["pause"]["all"], None)
        self.assertEqual(answer["pause"]["seats"]["CODEX"]["wakesOnly"], True)
        self.assertEqual(reader.runs, [])
        self.assertEqual(self.audit_rows(), [])

    def test_the_seat_and_wakes_only_forms_name_only_the_checked_seat(self):
        reader = PauseReader([self.status()])
        code, answer = self.go("pause-wakes", "CLAUDE", mode="--plan", reader=reader)
        self.assertEqual(code, 0)
        self.assertEqual(answer["commands"][0][-4:], ["pause", "--seat", "CLAUDE", "--wakes-only"])
        reader = PauseReader([self.status({"CLAUDE": self.entry()})])
        code, answer = self.go("resume", "CLAUDE", mode="--plan", reader=reader)
        self.assertEqual(code, 0)
        self.assertEqual(answer["commands"][0][-3:], ["resume", "--seat", "CLAUDE"])

    def test_an_unknown_seat_or_an_unreadable_status_is_refused_before_anything_runs(self):
        for target, statuses, code_word in (
            ("NOSUCH", [self.status()], "seat_unknown"),
            ("claude", [self.status()], "seat_unknown"),
            ("CLAUDE", [None], "status_unavailable"),
            ("server", [None], "status_unavailable"),
        ):
            with self.subTest(target=target, code_word=code_word):
                reader = PauseReader(statuses)
                code, answer = self.go("pause", target, reader=reader)
                self.assertEqual(
                    (code, answer["result"], answer["errorCode"]), (2, "refused", code_word)
                )
                self.assertEqual(reader.runs, [])

    def test_a_resume_with_nothing_to_lift_is_refused(self):
        for target, pause in (
            ("server", None),
            ("CLAUDE", None),
            # A fleet-wide pause is not CLAUDE's own:  `resume CLAUDE` has nothing to lift.
            ("CLAUDE", {"*": self.entry()}),
        ):
            for mode in ("--plan", "--yes"):
                with self.subTest(target=target, pause=pause, mode=mode):
                    reader = PauseReader([self.status(pause)])
                    code, answer = self.go("resume", target, mode=mode, reader=reader)
                    self.assertEqual((code, answer["errorCode"]), (2, "not_paused"))
                    self.assertEqual(reader.runs, [])

    def test_a_pause_runs_once_and_is_read_back_from_the_status(self):
        reader = PauseReader(
            [
                self.status(),  # the plan-time read
                self.status(),  # the read under the lock
                self.status(),  # the first read-back:  not published yet
                self.status({"CLAUDE": self.entry(by=self.EMAIL)}),
            ]
        )
        code, answer = self.go("pause", "CLAUDE", reader=reader)
        self.assertEqual((code, answer["ok"], answer["result"]), (0, True, "done"))
        self.assertEqual(len(reader.runs), 1)
        seat = answer["pause"]["seats"]["CLAUDE"]
        self.assertEqual((seat["wakesOnly"], seat["setBy"]), (False, None))
        self.assertNotIn(self.EMAIL, json.dumps(answer))
        self.assertNotIn("wakes and live interrupts)", json.dumps(answer))
        rows = self.audit_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            (rows[0]["verb"], rows[0]["target"], rows[0]["result"]),
            ("server pause", "CLAUDE", "done"),
        )

    def test_a_change_the_status_never_shows_is_not_confirmed(self):
        reader = PauseReader([self.status()])
        code, answer = self.go("pause-wakes", "server", reader=reader)
        self.assertEqual((code, answer["ok"], answer["errorCode"]), (1, False, "not_confirmed"))
        # It may still land, so it is not a failure:  Muster reads it as "may or may not have run".
        self.assertEqual(answer["result"], "unknown")
        self.assertEqual(len(reader.runs), 1)
        self.assertEqual(len(self.audit_rows()), 1)
        # A pause of the other kind is not the asked-for change either.
        reader = PauseReader([self.status(), self.status(), self.status({"*": self.entry()})])
        code, answer = self.go("pause-wakes", "server", reader=reader)
        self.assertEqual(answer["errorCode"], "not_confirmed")

    def test_resume_server_lifts_every_pause(self):
        before = self.status({"*": self.entry(), "CLAUDE": self.entry(wakes_only=True)})
        reader = PauseReader([before, before, self.status({})])
        code, answer = self.go("resume", "server", reader=reader)
        self.assertEqual((code, answer["result"]), (0, "done"))
        self.assertEqual(answer["pause"], {"all": None, "seats": {}})

    def test_a_failed_command_says_why_in_code_words_only(self):
        for status, stderr, over, code_word, result in (
            (2, b"usage: simple-chat daemon pause", False, "usage", "failed"),
            (127, b"", False, "docker_unavailable", "failed"),
            # A timeout stops only the docker client, so its outcome is not known.
            (124, b"", False, "timeout", "unknown"),
            # An answer past the size bound is cut off, so the command may have run:  not known.
            (0, b"", True, "too_large", "unknown"),
            (
                1,
                b"Error response from daemon: container eavesdropper is not running",
                False,
                "container_not_running",
                "failed",
            ),
        ):
            with self.subTest(code_word=code_word):
                reader = PauseReader([self.status()], status=status, stderr=stderr, over=over)
                code, answer = self.go("pause", "server", reader=reader)
                self.assertEqual(
                    (code, answer["result"], answer["errorCode"]), (1, result, code_word)
                )
                self.assertNotIn("usage: simple-chat", json.dumps(answer))

    def test_a_timeout_is_read_back_before_it_is_called_failed(self):
        # A slow Infisical in the entrypoint can outlast the bound;  the docker client stops, the
        # command may still finish in the container, and a change the status shows is done.
        before = self.status()
        reader = PauseReader(
            [before, before, before, self.status({"*": self.entry(wakes_only=True)})], status=124
        )
        code, answer = self.go("pause-wakes", "server", reader=reader)
        self.assertEqual((code, answer["ok"], answer["result"]), (0, True, "done"))
        self.assertEqual(answer["pause"]["all"]["wakesOnly"], True)
        self.assertEqual(len(self.audit_rows()), 1)
        # The bound is the test wake's, which runs through the same entrypoint.
        self.assertEqual(reader.runs[0][1], foc.TEST_WAKE_TIMEOUT)
        self.assertEqual(foc.PAUSE_TIMEOUT, foc.TEST_WAKE_TIMEOUT)
        # A timeout the status never confirms keeps its own code and keeps the pause it read.
        reader = PauseReader([before], status=124)
        code, answer = self.go("pause-wakes", "server", reader=reader)
        self.assertEqual((code, answer["result"], answer["errorCode"]), (1, "unknown", "timeout"))
        self.assertIn("may still take effect", answer["detail"])
        self.assertEqual(answer["pause"], {"all": None, "seats": {}})

    def test_an_unexpected_error_in_the_run_still_writes_its_one_audit_row(self):
        reader = PauseReader([self.status()], raise_on_run=True)
        code, answer = self.go("pause", "server", reader=reader)
        self.assertEqual(
            (code, answer["result"], answer["errorCode"]), (1, "unknown", "pause_failed")
        )
        self.assertNotIn("reader broke", json.dumps(answer))
        self.assertEqual(len(self.audit_rows()), 1)

    def test_a_drain_window_refuses_every_pause_verb(self):
        # `daemon pause` would replace the `*` marker and `daemon resume` would clear it, and the
        # drain's restore puts back its saved bytes over any other change.
        drain = dict(self.entry(wakes_only=True, by="drain"), defer=True)
        for verb, target, pause in (
            ("pause", "server", {"*": drain}),
            ("pause-wakes", "CLAUDE", {"*": drain}),
            ("resume", "server", {"*": drain, "CLAUDE": self.entry()}),
            ("resume", "CLAUDE", {"*": drain, "CLAUDE": self.entry()}),
        ):
            for mode in ("--plan", "--yes"):
                with self.subTest(verb=verb, target=target, mode=mode):
                    reader = PauseReader([self.status(pause)])
                    code, answer = self.go(verb, target, mode=mode, reader=reader)
                    self.assertEqual(
                        (code, answer["result"], answer["errorCode"]),
                        (2, "refused", "drain_active"),
                    )
                    self.assertEqual(reader.runs, [])

    def test_a_wakes_only_pause_never_loosens_a_full_one(self):
        for target, pause in (
            ("CLAUDE", {"CLAUDE": self.entry()}),
            ("server", {"*": self.entry()}),
        ):
            with self.subTest(target=target):
                reader = PauseReader([self.status(pause)])
                code, answer = self.go("pause-wakes", target, mode="--plan", reader=reader)
                self.assertEqual((code, answer["errorCode"]), (2, "would_loosen"))
                self.assertEqual(reader.runs, [])
        # Tightening, repeating a wakes-only pause, and a seat's own pause under a fleet-wide one
        # all plan as usual.
        for verb, target, pause in (
            ("pause", "CLAUDE", {"CLAUDE": self.entry(wakes_only=True)}),
            ("pause-wakes", "CLAUDE", {"CLAUDE": self.entry(wakes_only=True)}),
            ("pause-wakes", "CLAUDE", {"*": self.entry()}),
        ):
            with self.subTest(verb=verb, pause=pause):
                code, answer = self.go(
                    verb, target, mode="--plan", reader=PauseReader([self.status(pause)])
                )
                self.assertEqual((code, answer["result"]), (0, "planned"))

    def test_the_read_back_trusts_only_a_pause_it_can_read(self):
        # A resume whose read-back shows the pause in another shape is never `done`.
        before = self.status({"*": self.entry()})
        after = self.status()
        after["pause"] = "cleared"
        reader = PauseReader([before, before, after])
        code, answer = self.go("resume", "server", reader=reader)
        self.assertEqual(
            (code, answer["result"], answer["errorCode"]), (1, "unknown", "pause_unreadable")
        )
        self.assertEqual(len(reader.runs), 1)
        # An answer past the size bound is read back too, and a change it shows is done.
        reader = PauseReader(
            [self.status(), self.status(), self.status({"*": self.entry()})], over=True
        )
        code, answer = self.go("pause", "server", reader=reader)
        self.assertEqual((code, answer["result"]), (0, "done"))

    def test_the_read_back_reads_a_drain_marker_as_a_pause(self):
        # In the read-back the command has already run, and a drain-active entry is a
        # well-formed pause the status shows:  it reads as a pause, so a change it shows
        # is done and the operator never sees a refusal code word on a run that happened.
        # Drain stays a refusal only in the pre-run checks (Kody, PR 2329 review round 2).
        before = self.status()
        drain = dict(self.entry(by="drain"), defer=True)
        reader = PauseReader([before, before, self.status({"*": drain})], over=True)
        code, answer = self.go("pause", "server", reader=reader)
        self.assertEqual((code, answer["result"]), (0, "done"))
        self.assertEqual(answer["pause"]["all"]["setBy"], "drain")

    def test_the_pause_map_keeps_every_seat(self):
        # `pause_done` decides from the reduced map, so no seat may be dropped from it.
        raw = {"S%02d" % n: self.entry() for n in range(70)}
        reduced = foc.reduce_pause(self.status(raw))
        self.assertEqual(len(reduced["seats"]), 70)
        self.assertFalse(foc.pause_done("resume", "S69", reduced))

    def test_a_refused_run_writes_its_one_audit_row(self):
        drain = dict(self.entry(by="drain"), defer=True)
        code, answer = self.go("resume", "server", reader=PauseReader([self.status({"*": drain})]))
        self.assertEqual((code, answer["errorCode"]), (2, "drain_active"))
        rows = self.audit_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["verb"], rows[0]["result"]), ("server resume", "refused"))
        # A plan writes none.
        self.go("resume", "server", mode="--plan", reader=PauseReader([self.status({"*": drain})]))
        self.assertEqual(len(self.audit_rows()), 1)

    def test_the_checks_run_again_under_the_lock(self):
        # The plan saw nothing paused;  by the run a full pause is in force, so nothing runs.
        reader = PauseReader([self.status(), self.status({"CLAUDE": self.entry()})])
        code, answer = self.go("pause-wakes", "CLAUDE", reader=reader)
        self.assertEqual((code, answer["errorCode"]), (2, "would_loosen"))
        self.assertEqual(reader.runs, [])

    def test_a_pause_it_cannot_read_is_never_read_as_no_pause(self):
        for pause in (
            "paused",
            {"*": "yes"},
            {"*": {"wakes_only": "yes", "by": "cli", "ts": NOW}},
            {"claude": self.entry()},
        ):
            with self.subTest(pause=pause):
                reader = PauseReader([self.status(pause)])
                code, answer = self.go("pause", "server", mode="--plan", reader=reader)
                self.assertEqual((code, answer["errorCode"]), (2, "pause_unreadable"))
        status = self.status()
        status["seats"] = ["CLAUDE"]
        code, answer = self.go("pause", "CLAUDE", mode="--plan", reader=PauseReader([status]))
        self.assertEqual((code, answer["errorCode"]), (2, "status_unavailable"))

    def test_the_ssh_gate_accepts_the_three_verbs_with_one_target_only(self):
        for line in (
            "server pause server --plan --json",
            "server pause-wakes CLAUDE --yes --json",
            "server resume server --yes",
        ):
            self.assertEqual(foc.parse_ssh_command(line), line.split())
        for line in (
            "server pause --seat CLAUDE --yes",
            "server pause server --wakes-only --yes",
            "server pause CLAUDE CODEX --yes",
        ):
            with self.assertRaises(foc.Refused, msg=line):
                foc.parse_ssh_command(line)


class SourceTests(unittest.TestCase):
    def test_no_shell_true_anywhere(self):
        text = Path(HERE, "fleet-ops-control.py").read_text()
        self.assertNotIn("shell=True", text)
        self.assertNotIn("os.system", text)
        self.assertNotIn("os.popen", text)

    def test_mac_run_scripts_import_on_python_3_9(self):
        # The Mac runs these under /usr/bin/python3 (3.9):  `datetime.UTC` is 3.11+, and an
        # automated fix once rewrote `timezone.utc` to it.
        paths = [
            Path(HERE, name)
            for name in (
                "fleet-ops-control.py",
                "fleet-mac-services.py",
                "fleet-worker-health.py",
                "fleet-tools-doctor.py",
                "fleet-server-status.py",
                "fleet-vm-status.py",
            )
        ] + sorted(Path(HERE, "fleet_knobs").glob("*.py"))
        for path in paths:
            with self.subTest(path=path.name):
                self.assertNotIn("datetime.UTC", path.read_text())


class SettingsBootstrapTests(unittest.TestCase):
    """Real fd stores and canonical grant validation; Docker alone is simulated."""

    def setUp(self):
        import pwd
        import types

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home/control"
        self.home.mkdir(parents=True, mode=0o700)
        (self.root / "home").chmod(0o755)
        self.root.chmod(0o700)
        self.uid = os.getuid()
        self.enterContext(
            mock.patch.object(
                pwd, "getpwuid", return_value=types.SimpleNamespace(pw_dir="/home/control")
            )
        )
        original_open = os.open

        def virtual_root(path, *args, **kwargs):
            return original_open(self.root if path == "/" else path, *args, **kwargs)

        self.enterContext(mock.patch.object(foc.os, "open", side_effect=virtual_root))
        self.project = str(uuid.uuid4())
        self.api = ScopedReadAPI({}, project=self.project, path="/operator-settings")
        self.api.metadata_override = {
            "permissions": ["read", "write"],
            "expiresAt": (
                datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=30)
            ).isoformat(),
        }
        self.api.__enter__()
        self.addCleanup(self.api.__exit__, None, None, None)
        self.source = self.root / "reader"
        self.source.mkdir(mode=0o700)
        (self.source / "fleet_infisical.py").write_bytes(
            Path(HERE, "fleet_infisical.py").read_bytes()
        )
        (self.source / "fleet_infisical.py").chmod(0o600)
        self.enterContext(mock.patch.object(foc, "HELPER_DIR", self.source))
        original_loader = foc._load_infisical_reader

        def local_verifier(ctx):
            reader = original_loader(ctx)
            reader.API_BASE = self.api.env["FLEET_SECRETS_API"]
            return reader

        self.enterContext(
            mock.patch.object(foc, "_load_infisical_reader", side_effect=local_verifier)
        )
        self.cid, self.image = "a" * 64, "sha256:" + "b" * 64
        self.calls = []
        self.gone = False
        self.envelope = dict(
            protocol="operator-settings-install/1",
            imageID=self.image,
            bootstrap={foc.SETTINGS_PROJECT: self.project, foc.SETTINGS_WRITER: self.api.token},
        )
        self.ctx = foc.Context(
            home=self.root / "untrusted-HOME",
            uid=self.uid,
            platform="linux",
            environ={},
            stdin=lambda: json.dumps(self.envelope).encode(),
            reader=self.docker,
        )
        self.store = self.home / ".config/fleet-tools" / foc.SETTINGS_STORE
        self.image_file = self.store.with_name(foc.SETTINGS_IMAGE)

    def docker(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if argv[1] == "inspect":
            if self.gone and argv[-1] == self.cid:
                return 1, b"", b"not running", False
            return 0, (self.cid + " " + self.image + " true\n").encode(), b"", False
        return 0, b'{"tool":"eavesdropper-settings","ok":false,"result":"failed"}', b"", False

    def install(self):
        answer, code = foc.receive_settings_bootstrap(self.ctx)
        self.assertNotIn(self.api.token, json.dumps(answer))
        return answer, code

    def test_real_grant_store_then_captured_container_pipe_and_no_foreign_module(self):
        foreign = mock.Mock()
        with mock.patch.dict(sys.modules, {"fleet_infisical": foreign}):
            self.assertEqual(self.install()[1], 0)
        self.assertEqual(foreign.mock_calls, [])
        self.assertEqual(self.api.requests, ["/api/v2/service-token"])
        self.assertEqual(stat.S_IMODE(self.store.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.store.parent.stat().st_mode), 0o700)
        self.assertEqual(self.store.stat().st_nlink, 1)
        metadata = json.loads(self.image_file.read_bytes())
        self.assertEqual(metadata["storeInode"], self.store.stat().st_ino)
        request = {
            "action": "save",
            "requestID": str(uuid.uuid4()),
            "set": {"daemon.coalesce_seconds": 3},
        }
        foc.run_eavesdropper_settings_editor_in_container(self.ctx, request)
        argv, kwargs = self.calls[-1]
        self.assertIn(self.cid, argv)
        self.assertNotIn("eavesdropper", argv)
        self.assertEqual(argv[-1], "--bootstrap-request-stdin")
        self.assertNotIn(self.api.token, repr(argv) + repr(kwargs["env"]))
        wire = json.loads(kwargs["data"])
        self.assertEqual(wire["request"], request)
        self.assertEqual(wire["bootstrap"][foc.SETTINGS_WRITER], self.api.token)
        self.assertNotIn("OPERATOR_SETTINGS_INFISICAL_READ_TOKEN", wire["bootstrap"])

    def test_old_image_refuses_before_writer_store_is_opened(self):
        self.assertEqual(self.install()[1], 0)
        self.image = "sha256:" + "c" * 64
        actual = foc._settings_read
        names = []

        def observed(parent, name, uid):
            names.append(name)
            return actual(parent, name, uid)

        with mock.patch.object(foc, "_settings_read", side_effect=observed):
            with self.assertRaises(foc.Refused):
                foc._settings_writer_request(self.ctx, {"action": "save"})
        self.assertEqual(names, [foc.SETTINGS_IMAGE])

    def test_exited_captured_container_never_switches_to_replacement_name(self):
        self.assertEqual(self.install()[1], 0)
        self.gone = True
        self.calls.clear()
        with self.assertRaises(foc.Refused):
            foc.run_eavesdropper_settings_editor_in_container(self.ctx, {"action": "save"})
        self.assertFalse(any(argv[1] == "exec" for argv, _ in self.calls))
        self.assertEqual([argv[-1] for argv, _ in self.calls], ["eavesdropper", self.cid])

    def test_invalid_grant_or_overlong_expiry_never_publishes_ready_image(self):
        for override in (
            {"permissions": ["read"]},
            {"expiresAt": "2099-01-01T00:00:00Z"},
            {"scopes": [{"environment": "prod", "secretPath": "/other"}]},
            {"expiresAt": None},
        ):
            with self.subTest(override=override):
                self.api.metadata_override = {
                    "permissions": ["read", "write"],
                    "expiresAt": (
                        datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=30)
                    ).isoformat(),
                }
                self.api.metadata_override.update(override)
                self.assertEqual(self.install()[1], 2)
                self.assertFalse(self.image_file.exists())
                self.assertTrue(self.store.exists())
                self.store.unlink()

    def test_atomic_publish_race_preserves_existing_store_without_a_provider_call(self):
        actual = os.link

        def collision(source, target, **kwargs):
            if target == foc.SETTINGS_STORE:
                fd = os.open(
                    target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=kwargs["dst_dir_fd"]
                )
                os.write(fd, b"pre-existing")
                os.close(fd)
            return actual(source, target, **kwargs)

        with mock.patch.object(foc.os, "link", side_effect=collision):
            self.assertEqual(self.install()[1], 2)
        self.assertEqual(self.store.read_bytes(), b"pre-existing")
        self.assertFalse(self.image_file.exists())
        self.assertEqual(self.api.requests, [])

    def test_existing_store_and_inode_custody_fail_closed(self):
        self.assertEqual(self.install()[1], 0)
        before = self.store.read_bytes()
        count = len(self.api.requests)
        self.assertEqual(self.install()[1], 2)
        self.assertEqual(self.store.read_bytes(), before)
        self.assertEqual(len(self.api.requests), count)
        for mode in (0o644, 0o400):
            self.store.chmod(mode)
            with self.assertRaises(foc.Refused):
                foc._settings_writer_request(self.ctx, {"action": "save"})
        self.store.chmod(0o600)
        with foc._settings_directory(self.ctx) as fd, self.assertRaises(foc.Refused):
            foc._settings_read(fd, foc.SETTINGS_STORE, self.uid + 1)
        os.link(self.store, self.store.with_name("linked"))
        with self.assertRaises(foc.Refused):
            foc._settings_writer_request(self.ctx, {"action": "save"})

    def test_symlinked_store_and_parent_are_refused(self):
        self.assertEqual(self.install()[1], 0)
        self.store.unlink()
        self.store.symlink_to(self.image_file)
        with self.assertRaises(foc.Refused):
            foc._settings_writer_request(self.ctx, {"action": "save"})
        folder = self.store.parent
        folder.rename(folder.with_name("actual"))
        folder.symlink_to(folder.with_name("actual"), target_is_directory=True)
        self.assertEqual(self.install()[1], 2)

    def test_remote_flags_and_json_cannot_select_local_receiver(self):
        with mock.patch.object(foc, "receive_settings_bootstrap") as receive:
            for argv in (
                [foc.SETTINGS_RECEIVE, "--from-muster"],
                ["--from-ssh", foc.SETTINGS_RECEIVE],
            ):
                self.assertEqual(foc.main(argv, ctx=self.ctx, out=io.StringIO()), 2)
            self.ctx.environ["SSH_ORIGINAL_COMMAND"] = foc.SETTINGS_RECEIVE
            self.assertEqual(foc.main([foc.SETTINGS_RECEIVE], ctx=self.ctx, out=io.StringIO()), 2)
            receive.assert_not_called()
        self.ctx.stdin = lambda: json.dumps({"action": "save", "bootstrap": self.envelope}).encode()
        with self.assertRaises(foc.Refused):
            foc.eavesdropper_settings_request_from_stdin(self.ctx, "yes")

    def test_malformed_receive_and_unready_store_output_never_reflect_input(self):
        for raw in (
            b"not-json",
            json.dumps({"bootstrap": self.api.token}).encode(),
            b'{"protocol":"x","protocol":"y"}',
        ):
            self.ctx.stdin = lambda: raw
            answer, code = self.install()
            self.assertEqual(code, 2)
            self.assertEqual(set(answer), {"ok", "result", "errorCode", "unavailableSource"})

    def test_bootstrap_json_depth_nodes_and_bytes_are_bounded(self):
        for value in ([[]], [0] * 1001, "x" * (foc.SETTINGS_BOOTSTRAP_MAX + 1)):
            if value == [[]]:
                for _ in range(17):
                    value = [value]
            with self.subTest(kind=type(value).__name__), self.assertRaises(foc.Refused):
                foc._settings_json(json.dumps(value).encode())

    def test_missing_bindings_and_unavailable_grant_report_only_fixed_sources(self):
        for name in (foc.SETTINGS_PROJECT, foc.SETTINGS_WRITER):
            bootstrap = self.envelope["bootstrap"]
            value = bootstrap.pop(name)
            try:
                answer, code = self.install()
                self.assertEqual(code, 2)
                self.assertEqual(answer["requiredBinding"], name)
                self.assertEqual(answer["unavailableSource"], name)
                self.assertEqual(self.api.requests, [])
                self.assertFalse(self.store.exists())
            finally:
                bootstrap[name] = value
        with mock.patch.object(foc, "_load_infisical_reader", side_effect=OSError(self.api.token)):
            answer, code = self.install()
        self.assertEqual(code, 2)
        self.assertEqual(answer["unavailableSource"], "fleet_infisical.py")
        self.assertNotIn(self.api.token, json.dumps(answer))


class CommittedPlanConsumersTests(unittest.TestCase):
    """One deploy plan, one mapping:  no committed consumer still maps it to a GET.

    The deploy route answers POST only,  so a consumer that still says GET disagrees with
    the helper about the action it takes.  A dated record keeps the mapping it recorded and
    names the live statement;  every other committed file must carry the POST mapping.
    """

    REPO = Path(HERE).parent
    LIVE = "docs/protocols/fleet-tool-parity.md"
    DATED_RECORDS = (
        "docs/plans/2026-10-28-muster-ops-control.md",
        "docs/rollouts/2026-11-08-helper-unit-status.md",
    )
    # The live spec keeps its review history,  and that history records the GET mapping of
    # the day it answered;  its normative part names POST.
    LIVE_SPEC = "docs/muster-ios/server-route-spec.md"
    SPEC_HISTORY_HEADING = "## 18.  Review Response"
    SKIP_DIRS = frozenset(
        {".git", "node_modules", "__pycache__", ".venv", "site", "build", "dist", ".mypy_cache"}
    )
    MAX_BYTES = 4 * 1024 * 1024
    # A plan command in any committed file,  with or without the escapes a JSON string
    # carries,  and the prose form a dated record uses.
    STALE = (
        re.compile(r'\[\s*"?coolify"?\s*,\s*"?GET"?\s*,'),
        re.compile(r"GET\s+/api/v1/deploy\?"),
    )

    def committed_files(self):
        for root, dirs, files in os.walk(self.REPO):
            dirs[:] = sorted(name for name in dirs if name not in self.SKIP_DIRS)
            for name in sorted(files):
                yield Path(root) / name

    def stale_lines(self, text):
        """The lines that still map the deploy to a GET, with their line numbers."""
        plain = text.replace("\\", "")
        found = []
        for number, line in enumerate(plain.splitlines(), start=1):
            if any(pattern.search(line) for pattern in self.STALE):
                found.append(number)
        return found

    def spec_history_line(self, text):
        """The first line of the spec's review history,  where a recorded GET may stand."""
        for number, line in enumerate(text.splitlines(), start=1):
            if line.startswith(self.SPEC_HISTORY_HEADING):
                return number
        raise AssertionError("the live spec has no review-response section")

    def test_no_committed_consumer_maps_the_deploy_to_a_get(self):
        offenders = []
        for path in self.committed_files():
            try:
                if path.stat().st_size > self.MAX_BYTES:
                    continue
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            lines = self.stale_lines(text)
            if not lines:
                continue
            relative = path.relative_to(self.REPO).as_posix()
            if relative in self.DATED_RECORDS:
                continue
            if relative == self.LIVE_SPEC:
                history = self.spec_history_line(text)
                offenders += [f"{relative}:{number}" for number in lines if number <= history]
                continue
            offenders += [f"{relative}:{number}" for number in lines]
        self.assertEqual(
            offenders,
            [],
            "a committed consumer still maps the deploy to a GET: " + ", ".join(offenders),
        )

    def test_the_live_spec_names_the_post_mapping_before_its_review_history(self):
        text = (self.REPO / self.LIVE_SPEC).read_text(encoding="utf-8")
        history = self.spec_history_line(text)
        normative = "\n".join(text.splitlines()[: history - 1])
        self.assertIn('"coolify", "POST"', normative)
        self.assertEqual(self.stale_lines(normative), [])

    def test_the_committed_fixture_carries_the_post_mapping(self):
        fixture = self.REPO / "scripts/fixtures/muster-vectors-v5.json"
        plain = fixture.read_text(encoding="utf-8").replace("\\", "")
        self.assertIn('"coolify","POST",', plain)
        self.assertNotIn('"coolify","GET",', plain)

    def test_the_live_protocol_states_the_post_mapping(self):
        live = (self.REPO / self.LIVE).read_text(encoding="utf-8")
        plain = re.sub(r"\s+", " ", live.replace("\\", ""))
        self.assertIn('"coolify", "POST"', plain)

    def test_each_dated_record_points_at_the_live_statement(self):
        for relative in self.DATED_RECORDS:
            text = (self.REPO / relative).read_text(encoding="utf-8")
            self.assertIn(self.LIVE, text, relative)


class StaleEditorAllowlistTests(unittest.TestCase):
    """The retry that lets a stale editor's refusal through.

    An editor image that predates a spec type the host allowlist now uses
    refuses the whole request.  The host drops that one entry and asks again.
    The entry it drops comes from the host's own allowlist and never from the
    editor's answer alone, the path shape is one the editor names, and the
    retry never repeats a side effect.
    """

    def allowlist(self):
        return {
            "applyEnabled": True,
            "seat": {
                "routine": {"type": "table", "keys": {"url_env": {"type": "seat-env"}}},
            },
            "tables": {
                "notes_queue": {
                    "enabled": {"type": "bool"},
                    "worker_seats": {"type": "seats"},
                }
            },
        }

    def editor(self, answers, calls):
        def run(ctx, request):
            calls.append(json.loads(json.dumps(request)))
            return answers[min(len(calls) - 1, len(answers) - 1)]

        return run

    def refusal(self, **extra):
        answer = {
            "ok": False,
            "result": "refused",
            "errorCode": "allowlist_invalid",
            "detail": "notes_queue.worker_seats needs a type from bool, int, number",
        }
        answer.update(extra)
        return (answer, 2)

    def ctx(self):
        return foc.Context(platform="linux", uid=os.getuid(), home=Path("/tmp"), environ={})

    def test_an_entry_of_a_newly_added_type_is_dropped_and_the_rest_stays(self):
        allowlist = self.allowlist()
        stripped = foc._strip_unknown_allowlist_entry(allowlist, "notes_queue.worker_seats")
        self.assertEqual(stripped, (("notes_queue", "worker_seats"), "notes_queue.worker_seats"))
        self.assertNotIn("worker_seats", allowlist["tables"]["notes_queue"])
        self.assertIn("enabled", allowlist["tables"]["notes_queue"])

    def test_an_entry_of_a_known_type_is_never_dropped(self):
        allowlist = self.allowlist()
        self.assertIsNone(foc._strip_unknown_allowlist_entry(allowlist, "notes_queue.enabled"))
        self.assertIn("enabled", allowlist["tables"]["notes_queue"])
        self.assertIn("worker_seats", allowlist["tables"]["notes_queue"])

    def test_a_seat_path_deeper_than_the_editor_names_drops_nothing(self):
        allowlist = self.allowlist()
        allowlist["seat"]["routine"]["keys"]["worker_seats"] = {"type": "seats"}
        self.assertIsNone(
            foc._strip_unknown_allowlist_entry(allowlist, "seat.*.routine.worker_seats.extra")
        )
        self.assertIn("worker_seats", allowlist["seat"]["routine"]["keys"])
        self.assertIn("routine", allowlist["seat"])

    def test_a_table_path_deeper_than_the_editor_names_drops_nothing(self):
        allowlist = self.allowlist()
        allowlist["tables"]["notes_queue"]["worker_seats"] = {
            "type": "table",
            "keys": {"worker_seats": {"type": "seats"}},
        }
        self.assertIsNone(
            foc._strip_unknown_allowlist_entry(allowlist, "notes_queue.worker_seats.extra")
        )
        self.assertIn("worker_seats", allowlist["tables"]["notes_queue"]["worker_seats"]["keys"])

    def test_the_retry_drops_the_entry_and_asks_again(self):
        allowlist = self.allowlist()
        calls = []
        answers = [self.refusal(), ({"ok": True, "result": "read", "settings": {}}, 0)]
        with (
            mock.patch.object(foc, "load_eavesdropper_settings_allowlist", return_value=allowlist),
            mock.patch.object(
                foc,
                "run_eavesdropper_settings_editor_in_container",
                side_effect=self.editor(answers, calls),
            ),
        ):
            fields, code = foc.eavesdropper_settings(self.ctx(), "get", None)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("worker_seats", calls[1]["allowlist"]["tables"]["notes_queue"])
        self.assertEqual(fields["skippedAllowlist"], ["notes_queue.worker_seats"])
        self.assertEqual(fields["result"], "read")

    def test_a_refusal_that_came_after_a_side_effect_is_not_asked_again(self):
        allowlist = self.allowlist()
        calls = []
        answers = [self.refusal(result="failed", replaced=True)]
        with (
            mock.patch.object(foc, "load_eavesdropper_settings_allowlist", return_value=allowlist),
            mock.patch.object(
                foc,
                "run_eavesdropper_settings_editor_in_container",
                side_effect=self.editor(answers, calls),
            ),
        ):
            fields, code = foc.eavesdropper_settings(self.ctx(), "get", None)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("skippedAllowlist", fields)
        self.assertIn("worker_seats", allowlist["tables"]["notes_queue"])

    def test_an_apply_that_would_write_the_live_file_is_not_asked_again(self):
        allowlist = self.allowlist()
        calls = []
        answers = [self.refusal()]
        with (
            mock.patch.object(foc, "load_eavesdropper_settings_allowlist", return_value=allowlist),
            mock.patch.object(
                foc,
                "run_eavesdropper_settings_editor_in_container",
                side_effect=self.editor(answers, calls),
            ),
        ):
            fields, code = foc.eavesdropper_settings(
                self.ctx(), "apply", {"notes_queue.enabled": True}
            )
        self.assertEqual(len(calls), 1)
        self.assertNotIn("skippedAllowlist", fields)
        self.assertIn("worker_seats", allowlist["tables"]["notes_queue"])


class BotFleetVmTests(Base):
    def write_vm_config(self, actions=("vm-start", "vm-stop", "vm-restart")):
        config = json.loads(json.dumps(CONFIG))
        config["server"]["botfleetVm"] = {
            "target": "botfleet",
            "container": "botfleet-computer-fixture",
            "port": 8799,
            "actions": list(actions),
        }
        self.config_path.write_text(json.dumps(config))

    def test_plan_and_yes_post_to_loopback_and_audit(self):
        self.write_vm_config()
        posted = []

        def fake_post_json(url, headers, body, timeout=60):
            posted.append((url, headers, body, timeout))
            return 200, '{"ok":true}'

        ctx = self.ctx()
        ctx.http_post_json = fake_post_json
        code, ans = self.run_main(["server", "vm-restart", "botfleet", "--plan", "--json"], ctx)
        self.assertEqual((code, ans["result"]), (0, "planned"), ans)
        self.assertEqual(
            ans["commands"],
            [["botfleet-vm", "POST", "http://127.0.0.1:8799/api/system/control/vms/restart"]],
        )
        self.assertEqual(posted, [])

        code, ans = self.run_main(["server", "vm-restart", "botfleet", "--yes", "--json"], ctx)
        self.assertEqual((code, ans["result"]), (0, "done"), ans)
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0][0], "http://127.0.0.1:8799/api/system/control/vms/restart")
        self.assertEqual(posted[0][2], b"{}")
        self.assertEqual(self.audit_rows()[0]["target"], "botfleet-vm")

    def test_refuses_when_missing_or_action_disallowed(self):
        self.write_vm_config(actions=("vm-start",))
        code, ans = self.run_main(["server", "vm-stop", "botfleet", "--plan", "--json"], self.ctx())
        self.assertEqual((code, ans["result"]), (2, "refused"), ans)
        code, ans = self.run_main(["server", "vm-start", "other", "--plan", "--json"], self.ctx())
        self.assertEqual((code, ans["result"]), (2, "refused"), ans)

    def test_timeout_or_5xx_returns_unknown_over_ssh(self):
        self.write_vm_config()
        ctx = self.ctx()
        ctx.http_post_json = lambda url, headers, body, timeout=60: (502, "bad gateway")
        code, ans = self.run_main(["server", "vm-restart", "botfleet", "--yes", "--json"], ctx)
        self.assertEqual((code, ans["result"]), (1, "unknown"), ans)
        self.assertEqual(self.audit_rows()[0]["result"], "unknown")

    def test_refuses_non_string_unhashable_vm_action(self):
        self.write_vm_config(actions=[{"action": "vm-start"}])
        code, ans = self.run_main(
            ["server", "vm-start", "botfleet", "--plan", "--json"], self.ctx()
        )
        self.assertEqual((code, ans["result"]), (2, "refused"), ans)

    def test_http_post_adapter_forwards_body_and_timeout(self):
        seen = []

        def fake_post(url, headers, body=None, timeout=None):
            seen.append((url, headers, body, timeout))
            return 200, '{"ok":true}'

        ctx = foc.Context(home=self.home, http_post=fake_post)
        status, reply = ctx.http_post_json(
            "http://127.0.0.1:8799/api/system/control/vms/restart",
            {"Content-Type": "application/json"},
            b"{}",
            timeout=foc.BOTFLEET_VM_TIMEOUT,
        )
        self.assertEqual((status, reply), (200, '{"ok":true}'))
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][2], b"{}")
        self.assertEqual(seen[0][3], foc.BOTFLEET_VM_TIMEOUT)

    def test_http_seam_forwards_body_and_timeout(self):
        seen = []

        def fake_http(url, headers, method="GET", timeout=None, body=None):
            seen.append((url, headers, method, timeout, body))
            return 200, '{"ok":true}'

        ctx = foc.Context(home=self.home, http=fake_http)
        status, reply = ctx.http_post_json(
            "http://127.0.0.1:8799/api/system/control/vms/restart",
            {"Content-Type": "application/json"},
            b"{}",
            timeout=foc.BOTFLEET_VM_TIMEOUT,
        )
        self.assertEqual((status, reply), (200, '{"ok":true}'))
        self.assertEqual(
            seen,
            [
                (
                    "http://127.0.0.1:8799/api/system/control/vms/restart",
                    {"Content-Type": "application/json"},
                    "POST",
                    foc.BOTFLEET_VM_TIMEOUT,
                    b"{}",
                )
            ],
        )

        seen.clear()
        status, reply = ctx.http_post(
            "http://127.0.0.1:8799/api/system/control/vms/restart",
            {"Content-Type": "application/json"},
            body=b"{}",
            timeout=foc.BOTFLEET_VM_TIMEOUT,
        )
        self.assertEqual((status, reply), (200, '{"ok":true}'))
        self.assertEqual(seen[0][2:], ("POST", foc.BOTFLEET_VM_TIMEOUT, b"{}"))


if __name__ == "__main__":
    unittest.main()
