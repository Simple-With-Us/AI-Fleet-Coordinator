"""Offline checks for the one wake router's installer and canary (OPS-1048, AFC-694).

Everything runs under a temporary test root with synthetic paths:  no real home, no /etc, no
systemctl, no Infisical and no network beyond loopback.  The installer runs with
WAKE_ROUTER_TEST_ROOT set, against a synthetic git origin whose main branch carries the real unit
templates and a stub fleet_knobs, with systemctl, loginctl, tailscale and socat as recording
stubs.  The canary runs against a scripted fake router on a loopback port.  Fixture tokens and
keys are built in parts at run time, so no credential-shaped literal sits in this file.

Run:  cd scripts && python3 -m unittest simple_tools.tests.test_wake_router_install -v
"""

from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

SERVER = Path(__file__).resolve().parents[1] / "server"
INSTALL = SERVER / "install-wake-router.sh"
CANARY = SERVER / "wake-router-canary.sh"
ROUTER_TEMPLATE = SERVER / "afc-wake-router.service"
ROUTER_UNIT_NAME = "afc-wake-router.service"
FRONT_TEMPLATE = SERVER / "afc-wake-tls.service"
FAKE_TOKEN = "st" + "." + "fixture" + "-not-a-real-token-" + "0123456789"
FAKE_KEY = "fixture" + "-router-" + "key-" + "0123456789abcdef"
TAILNET = ".".join(("100", "101", "102", "103"))  # a synthetic tailnet address, built in parts
# A synthetic path, never a real home:  committed fixtures are indexed.
FOREIGN_LAUNCHER = (
    "/tmp/fixture-home/.local/share/afc-wake-router/releases/"
    "echo-native-protocol-2550-b04bcbaa-20261125/scripts/simple_tools/native_candidate/"
    "native_qualification_launch.py"
)
SEAT = "SEATX"

KNOBS_STUB = '''
import json, os


class SecretUnavailable(Exception):
    def __init__(self, name, reason):
        super().__init__(reason)
        self.reason = reason


class Knob:
    def __init__(self, value, source, reason=""):
        self.value, self.source, self.reason = value, source, reason


_STATUS = {}


def _data():
    with open(os.path.join(os.environ["HOME"], "knobs.json")) as handle:
        return json.load(handle)


def resolve(name):
    from .registry import BY_NAME
    data = _data()
    secret = BY_NAME[name].secret
    if os.environ.get("FLEET_KNOBS_INFISICAL_TOKEN") != data["token"]:
        _STATUS["fetch"] = "failed"
        if secret:
            raise SecretUnavailable(name, "unreachable:unauthorized")
        return Knob(None, "default", "unreachable:unauthorized")
    _STATUS["fetch"] = "ok"
    raw = data["values"].get(name)
    if raw is None:
        if secret:
            raise SecretUnavailable(name, "unset")
        return Knob(None, "default", "unset")
    if name == "WAKE_ROUTER_DELIVERY_ENABLED":
        raw = raw == "true"
    return Knob(raw, "infisical")


def folder_status(path):
    return {"fetch": _STATUS.get("fetch", "not-attempted")}


def refresh():
    _STATUS.clear()
'''
REGISTRY_STUB = '''
class Spec:
    def __init__(self, folder, secret):
        self.folder, self.secret = folder, secret


SECRETS = {"WAKE_ROUTER_KEY", "SIMPLE_TOOLS_OPERATOR_REGISTRY_KEY"}
NAMES = ["WAKE_ROUTER_DELIVERY_ENABLED", "WAKE_ROUTER_DELIVERY_SEATS", "WAKE_ROUTER_MAC_SSH",
         "WAKE_ROUTER_KEY", "SIMPLE_TOOLS_OPERATOR_REGISTRY_URL", "SIMPLE_TOOLS_OPERATOR_REGISTRY_KEY"]
BY_NAME = {name: Spec("/wake-router", name in SECRETS) for name in NAMES}
'''
SYSTEMCTL_STUB = """#!/bin/sh
here="$(dirname "$0")/.."
echo "systemctl $*" >> "$here/systemctl.log"
# Like the real one:  without XDG_RUNTIME_DIR the user manager cannot be reached.
if [ -z "$XDG_RUNTIME_DIR" ]; then echo "Failed to connect to user scope bus" >&2; exit 1; fi
echo "$XDG_RUNTIME_DIR" > "$here/xdg.seen"
if [ -f "$here/fail-$2" ]; then exit 1; fi
if [ "$2" = "is-active" ]; then
  if [ -f "$here/sleep-is-active" ]; then sleep 5; fi
  # A scripted answer:  is-active-code holds the exit code, is-active-out the printed text.
  if [ -f "$here/is-active-code" ]; then
    cat "$here/is-active-out" 2>/dev/null; exit "$(cat "$here/is-active-code")"
  fi
  if [ -f "$here/active-$3" ]; then echo active; exit 0; fi
  echo inactive; exit 3
fi
if [ "$2" = "show" ] && [ "$3" = "--property=MainPID" ]; then
  if [ -f "$here/mainpid-$5" ]; then cat "$here/mainpid-$5"; else echo 0; fi
  exit 0
fi
if [ "$2" = "show" ]; then echo no; fi
exit 0
"""
LOGINCTL_STUB = """#!/bin/sh
cat "$(dirname "$0")/../linger"
"""
TAILSCALE_STUB = """#!/bin/sh
echo %s
""" % TAILNET
SOCAT_STUB = "#!/bin/sh\nexit 0\n"


def program(script: Path) -> dict:
    """The Python program a script runs, loaded as a module (its __main__ guard stays off)."""
    text = script.read_text()
    body = text.split("<<'PY'\n", 1)[1].rsplit("\nPY\n", 1)[0]
    namespace = {"__name__": "wake_router_script_under_test"}
    exec(compile(body, str(script), "exec"), namespace)  # noqa: S102 - our own file
    return namespace


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main", *args],
                   cwd=cwd, env=env, check=True, capture_output=True)


class Fixture:
    """A test root:  home, etc, bin stubs, a synthetic origin and a staged token."""

    def __init__(self, case: unittest.TestCase) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="wake-router-install-")).resolve()
        case.addCleanup(shutil.rmtree, self.root, True)
        self.home = self.root / "home"
        self.home.mkdir()
        (self.root / "etc" / "systemd" / "system").mkdir(parents=True)
        bindir = self.root / "bin"
        bindir.mkdir()
        for name, body in (("systemctl", SYSTEMCTL_STUB), ("loginctl", LOGINCTL_STUB),
                           ("tailscale", TAILSCALE_STUB), ("socat", SOCAT_STUB)):
            (bindir / name).write_text(body)
            (bindir / name).chmod(0o755)
        (self.root / "linger").write_text("yes\n")
        self.knobs({"WAKE_ROUTER_DELIVERY_ENABLED": "false", "WAKE_ROUTER_KEY": FAKE_KEY,
                    "WAKE_ROUTER_MAC_SSH": "mac-wake", "WAKE_ROUTER_DELIVERY_SEATS": SEAT})
        self.src = self.root / "src"
        server = self.src / "scripts" / "simple_tools" / "server"
        server.mkdir(parents=True)
        shutil.copy(ROUTER_TEMPLATE, server / ROUTER_TEMPLATE.name)
        shutil.copy(FRONT_TEMPLATE, server / FRONT_TEMPLATE.name)
        (self.src / "scripts" / "simple-chat").write_text("#!/usr/bin/env python3\n")
        stub = self.src / "scripts" / "fleet_knobs"
        stub.mkdir()
        (stub / "__init__.py").write_text("")
        (stub / "knobs.py").write_text(KNOBS_STUB)
        (stub / "registry.py").write_text(REGISTRY_STUB)
        # The knob check's retry is the router's own start (wake_settings.preflight), tested with it.
        (server.parent / "__init__.py").write_text("")
        (server.parent / "wake_settings.py").write_text("def preflight():\n    pass\n")
        git(self.root, "init", "--bare", "-q", "origin.git")
        git(self.src, "init", "-q")
        git(self.src, "add", "-A")
        git(self.src, "commit", "-q", "-m", "fixture")
        git(self.src, "remote", "add", "origin", str(self.root / "origin.git"))
        git(self.src, "push", "-q", "origin", "HEAD:main")
        self.staged = self.home / ".config" / "infisical-staging" / "afc-wake-router.env"
        self.write(self.staged, "%s=%s\n" % ("FLEET_KNOBS_INFISICAL_TOKEN", FAKE_TOKEN))
        self.cert = self.root / "tls-in" / "cert.pem"
        self.key = self.root / "tls-in" / "key.pem"
        self.write(self.cert, "synthetic certificate\n", 0o644)
        self.write(self.key, "synthetic key\n")
        self.units = self.home / ".config" / "systemd" / "user"
        self.env_file = self.home / ".config" / "afc-wake-router" / "env"
        self.base = self.home / ".local" / "share" / "afc-wake-router"
        # The copy older installs made;  the front now reads the root timer's folder below.
        self.tls = self.home / ".local" / "state" / "afc-wake-router" / "tls"
        # The renewal job's folder (root:jay 0750 on the server).  The test user owns it, so
        # mode 0550 stands in for "this user cannot write it".
        self.system_tls = self.root / "etc" / "afc-wake-router" / "tls"
        self.write(self.system_tls / "cert.pem", "synthetic certificate\n", 0o644)
        self.write(self.system_tls / "key.pem", "synthetic key\n", 0o640)
        self.system_tls.chmod(0o550)
        case.addCleanup(lambda: self.system_tls.exists() and self.system_tls.chmod(0o750))

    @staticmethod
    def write(path: Path, text: str, mode: int = 0o600) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)

    def knobs(self, values: dict) -> None:
        (self.home / "knobs.json").write_text(json.dumps({"token": FAKE_TOKEN, "values": values}))

    def install(self, *args: str, tls: bool = False) -> subprocess.CompletedProcess:
        """tls=True passes the retired --tls-cert and --tls-key, which are refused."""
        argv = ["bash", str(INSTALL), "--repo", str(self.src), "--tailnet-addr", TAILNET, *args]
        if tls:
            argv += ["--tls-cert", str(self.cert), "--tls-key", str(self.key)]
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "WAKE_ROUTER_TEST_ROOT": str(self.root)}
        return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=120)

    def advance(self, name: str) -> None:
        """A new commit on origin/main, so the next install is a new release."""
        (self.src / "scripts" / name).write_text("")
        git(self.src, "add", "-A")
        git(self.src, "commit", "-q", "-m", name)
        git(self.src, "push", "-q", "origin", "HEAD:main")

    def releases(self) -> set:
        return {path.name for path in (self.base / "releases").iterdir()}

    def current_sha(self) -> str:
        return os.path.basename(os.readlink(self.base / "current"))

    def run_router_from(self, sha: str, pid: str = "4242") -> None:
        """A fake running router:  its MainPID, and that process's command line as systemd starts
        it from the installed unit (ExecStart with %h expanded)."""
        unit = (self.units / "afc-wake-router.service").read_text()
        exec_line = next(line for line in unit.splitlines() if line.startswith("ExecStart="))
        argv = exec_line[len("ExecStart="):].replace("%h", str(self.home)).split()
        argv = [arg.replace(self.current_sha(), sha) for arg in argv]
        (self.root / "mainpid-afc-wake-router.service").write_text(pid + "\n")
        cmdline = self.root / "proc" / pid / "cmdline"
        cmdline.parent.mkdir(parents=True, exist_ok=True)
        cmdline.write_bytes(b"\0".join(arg.encode() for arg in argv) + b"\0")

    def foreign_release(self, name: str) -> Path:
        """A release this installer did not create:  another seat's, placed in the release root."""
        path = self.base / "releases" / name
        (path / "scripts").mkdir(parents=True)
        (path / "scripts" / "simple-chat").write_text("#!/usr/bin/env python3\n")
        return path

    def drop_in(self, name: str, release: str) -> None:
        """A unit drop-in that points at a release, the way another seat's does."""
        path = self.units / (ROUTER_UNIT_NAME + ".d")
        path.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(
            "[Service]\nExecStart=\nExecStart=/usr/bin/python3 -I %h/.local/share/afc-wake-router/"
            "releases/" + release + "/scripts/simple-chat wake-router serve --bind 127.0.0.1 "
            "--port 8794\n"
        )

    def run_program(self, program: str, pid: str = "4242") -> None:
        """A fake running router whose program is an exact path, the way a unit's ExecStart
        names it."""
        (self.root / ("mainpid-" + ROUTER_UNIT_NAME)).write_text(pid + "\n")
        cmdline = self.root / "proc" / pid / "cmdline"
        cmdline.parent.mkdir(parents=True, exist_ok=True)
        cmdline.write_bytes(
            b"/usr/bin/python3\0-I\0" + program.encode() + b"\0wake-router\0serve\0"
        )

    def is_active_answers(self, code: int, out: str) -> None:
        (self.root / "is-active-code").write_text("%d\n" % code)
        (self.root / "is-active-out").write_text(out)

    def systemctl_log(self) -> str:
        path = self.root / "systemctl.log"
        return path.read_text() if path.exists() else ""


class InstallerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fx = Fixture(self)

    def assertNoSecret(self, result) -> None:
        for stream in (result.stdout, result.stderr):
            self.assertNotIn(FAKE_TOKEN, stream)
            self.assertNotIn(FAKE_KEY, stream)

    def test_dry_run_changes_nothing(self) -> None:
        result = self.fx.install("--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("a real run would install release", result.stdout)
        self.assertFalse(self.fx.units.exists())
        self.assertFalse(self.fx.base.exists())
        self.assertTrue(self.fx.staged.exists())
        # A dry run may read (the running process, the units), but it changes nothing:  no unit is
        # started, stopped, restarted, enabled or disabled, and no daemon is reloaded.
        log = self.fx.systemctl_log()
        for verb in (" start ", " stop ", " restart ", " enable ", " disable ", " daemon-reload"):
            self.assertNotIn(verb, log)
        self.assertNoSecret(result)

    def test_expected_sha_refuses_after_origin_main_moves(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        reviewed_sha = self.fx.current_sha()
        self.fx.advance("new-main")
        systemctl_before = self.fx.systemctl_log()
        result = self.fx.install("--expected-sha", reviewed_sha, "--start", tls=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("origin/main does not match --expected-sha", result.stdout)
        self.assertEqual(self.fx.current_sha(), reviewed_sha)
        self.assertEqual(self.fx.releases(), {reviewed_sha})
        systemctl_after = self.fx.systemctl_log()[len(systemctl_before):]
        for verb in (" start ", " stop ", " restart ", " enable ", " disable ", " daemon-reload"):
            self.assertNotIn(verb, systemctl_after)
        self.assertNoSecret(result)

    def test_test_root_refuses_origin_outside_the_fixture(self) -> None:
        with tempfile.TemporaryDirectory() as external:
            git(self.fx.src, "remote", "set-url", "origin", external)
            result = self.fx.install("--dry-run")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("offline fixture checkout and origin must be inside the test root", result.stdout)
        self.assertFalse(self.fx.base.exists())

    def test_dry_run_lists_every_refusal(self) -> None:
        self.fx.staged.unlink()
        (self.fx.root / "linger").write_text("no\n")
        (self.fx.root / "etc/systemd/system/afc-wake-router.service").write_text("[Unit]\n")
        result = self.fx.install("--dry-run", "--port", "08794", "--bind", "0.0.0.0")
        self.assertEqual(result.returncode, 3, result.stdout)
        for words in ("no token", "lingering is off", "root unit", "sudo systemctl disable --now",
                      "plain decimal port", "--bind must be one of"):
            self.assertIn(words, result.stdout)
        self.assertFalse(self.fx.base.exists())

    def test_install_writes_user_units_token_and_release(self) -> None:
        result = self.fx.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNoSecret(result)
        router = (self.fx.units / "afc-wake-router.service").read_text()
        front = (self.fx.units / "afc-wake-tls.service").read_text()
        self.assertTrue(router.startswith("# Installed by install-wake-router.sh"))
        self.assertIn("%%h/.local/share/afc-wake-router/releases/%s/scripts/simple-chat wake-router serve "
                      "--bind 127.0.0.1 --port 8794" % self.fx.current_sha(), router)
        self.assertNotIn("fleet-cli/current", router)
        self.assertIn("OPENSSL-LISTEN:8795,bind=%s," % TAILNET, front)
        self.assertIn("TCP:127.0.0.1:8794", front)
        self.assertNotIn("@", front.split("[Unit]", 1)[1])
        env = self.fx.env_file
        self.assertEqual(env.stat().st_mode & 0o777, 0o600)
        body = [line for line in env.read_text().splitlines() if line and not line.startswith("#")]
        self.assertEqual(body, ["FLEET_KNOBS_INFISICAL_TOKEN=" + FAKE_TOKEN])
        self.assertFalse(self.fx.staged.exists())
        self.assertTrue((self.fx.base / "current" / "scripts" / "simple-chat").is_file())
        self.assertIn("cert=/etc/afc-wake-router/tls/cert.pem,key=/etc/afc-wake-router/tls/key.pem,", front)
        self.assertFalse(self.fx.tls.exists(), "the installer no longer copies a key into the home")
        log = self.fx.systemctl_log()
        self.assertIn("systemctl --user daemon-reload", log)
        self.assertIn("systemctl --user enable afc-wake-router.service afc-wake-tls.service", log)
        self.assertNotIn(" start ", log)

    def test_install_reads_origin_main_never_the_working_tree(self) -> None:
        knobs = self.fx.src / "scripts" / "fleet_knobs" / "knobs.py"
        knobs.write_text("raise SystemExit(9)\n")  # uncommitted:  must never run
        (self.fx.src / "scripts" / "planted.py").write_text("raise SystemExit(9)\n")  # untracked
        result = self.fx.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        installed = self.fx.base / "current" / "scripts"
        self.assertFalse((installed / "planted.py").exists())
        self.assertIn("SecretUnavailable", (installed / "fleet_knobs" / "knobs.py").read_text())

    def test_missing_key_and_wrong_mac_route_are_refused(self) -> None:
        self.fx.knobs({"WAKE_ROUTER_DELIVERY_ENABLED": "false", "WAKE_ROUTER_MAC_SSH": "elsewhere"})
        result = self.fx.install("--dry-run")
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("knob WAKE_ROUTER_KEY is not set in /wake-router (unset)", result.stdout)
        self.assertIn("WAKE_ROUTER_MAC_SSH must be mac-wake", result.stdout)

    def test_wrong_token_fails_the_fetch(self) -> None:
        self.fx.write(self.fx.staged, "FLEET_KNOBS_INFISICAL_TOKEN=%s\n" % ("other" * 5))
        result = self.fx.install("--dry-run")
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("could not read /wake-router", result.stdout)

    def test_export_prefix_and_other_names_are_refused(self) -> None:
        for text, words in (
            ("export FLEET_KNOBS_INFISICAL_TOKEN=%s\n" % FAKE_TOKEN, "export"),
            ("FLEET_KNOBS_INFISICAL_TOKEN=%s\nWAKE_ROUTER_BIND=0.0.0.0\n" % FAKE_TOKEN, "may hold only"),
            ('FLEET_KNOBS_INFISICAL_TOKEN="%s"\n' % FAKE_TOKEN, "quoted"),
        ):
            with self.subTest(words=words):
                self.fx.write(self.fx.staged, text)
                result = self.fx.install("--dry-run")
                self.assertEqual(result.returncode, 3, result.stdout)
                self.assertIn(words, result.stdout)
                self.assertNoSecret(result)

    def test_group_readable_token_is_refused(self) -> None:
        self.fx.staged.chmod(0o640)
        result = self.fx.install("--dry-run")
        self.assertEqual(result.returncode, 3)
        self.assertIn("no group or other access", result.stdout)

    def test_start_refused_while_delivery_is_armed(self) -> None:
        self.fx.knobs({"WAKE_ROUTER_DELIVERY_ENABLED": "true", "WAKE_ROUTER_KEY": FAKE_KEY,
                       "WAKE_ROUTER_MAC_SSH": "mac-wake"})
        result = self.fx.install("--start")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("--start is refused while delivery is armed", result.stdout)
        self.assertFalse(self.fx.units.exists())
        self.assertTrue(self.fx.staged.exists())

    def test_start_starts_then_restarts_a_stale_unit(self) -> None:
        result = self.fx.install("--start")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        log = self.fx.systemctl_log()
        self.assertIn("systemctl --user start afc-wake-router.service", log)
        self.assertIn("systemctl --user start afc-wake-tls.service", log)
        for unit in ("afc-wake-router.service", "afc-wake-tls.service"):
            (self.fx.root / ("active-" + unit)).write_text("")
        (self.fx.root / "systemctl.log").unlink()
        # A new origin/main:  the router runs stale code and must be restarted.
        self.fx.advance("new.py")
        result = self.fx.install("--start", tls=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        log = self.fx.systemctl_log()
        self.assertIn("systemctl --user restart afc-wake-router.service", log)
        self.assertNotIn("restart afc-wake-tls.service", log)
        # Pruning runs after the restart;  the stub then reports no process on the old release.
        self.assertEqual(self.fx.releases(), {self.fx.current_sha()})

    def test_foreign_unit_is_never_overwritten(self) -> None:
        self.fx.write(self.fx.units / "afc-wake-router.service", "[Unit]\n", 0o644)
        result = self.fx.install()
        self.assertEqual(result.returncode, 1)
        self.assertIn("was not written by this script", result.stdout)
        self.assertEqual((self.fx.units / "afc-wake-router.service").read_text(), "[Unit]\n")

    def test_uninstall_removes_exactly_what_it_installed(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        keep = [self.fx.units / "other.service", self.fx.home / ".local/state/wake-router/receipt.json"]
        for path in keep:
            self.fx.write(path, "kept\n", 0o644)
        result = self.fx.install("--uninstall", tls=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.fx.units / "afc-wake-router.service").exists())
        self.assertFalse((self.fx.units / "afc-wake-tls.service").exists())
        self.assertFalse(self.fx.base.exists())
        self.assertFalse(self.fx.tls.exists())
        self.assertFalse(self.fx.env_file.exists())
        self.assertTrue(self.fx.staged.exists())
        self.assertEqual(self.fx.staged.stat().st_mode & 0o777, 0o600)
        for path in keep:
            self.assertTrue(path.exists(), path)
        self.assertIn("systemctl --user disable --now afc-wake-router.service", self.fx.systemctl_log())

    def test_uninstall_removes_a_legacy_home_key_and_never_the_root_folder(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        self.fx.write(self.fx.tls / "key.pem", "old copy\n")
        result = self.fx.install("--uninstall")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.fx.tls.exists())
        self.assertTrue((self.fx.system_tls / "key.pem").exists())

    def test_retired_tls_flags_are_refused(self) -> None:
        result = self.fx.install("--dry-run", tls=True)
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("--tls-cert and --tls-key are retired", result.stdout)

    def test_missing_renewed_certificate_is_refused(self) -> None:
        self.fx.system_tls.chmod(0o750)
        (self.fx.system_tls / "key.pem").unlink()
        result = self.fx.install("--dry-run")
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("key.pem is missing or cannot be read", result.stdout)
        shutil.rmtree(self.fx.system_tls)
        result = self.fx.install()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("install the root timer afc-wake-tls-renew first", result.stdout)
        self.assertFalse(self.fx.units.exists(), "nothing is written before the certificate exists")

    def test_writable_or_linked_certificate_folder_is_refused(self) -> None:
        self.fx.system_tls.chmod(0o750)
        result = self.fx.install("--dry-run")
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("must not be writable by this user", result.stdout)
        (self.fx.system_tls / "key.pem").chmod(0o644)
        self.fx.system_tls.chmod(0o550)
        result = self.fx.install("--dry-run")
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("must not be readable by others", result.stdout)
        # The renewer's own modes:  anything it would refuse later is refused here first.
        (self.fx.system_tls / "key.pem").chmod(0o640)
        (self.fx.system_tls / "cert.pem").chmod(0o600)
        self.fx.system_tls.chmod(0o555)
        result = self.fx.install("--dry-run")
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("tls must have mode 0750", result.stdout)
        self.assertIn("cert.pem must have mode 0644", result.stdout)
        self.fx.system_tls.chmod(0o750)
        moved = self.fx.root / "elsewhere"
        self.fx.system_tls.rename(moved)
        self.fx.system_tls.symlink_to(moved)
        result = self.fx.install("--dry-run")
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("must be a real folder, not a link", result.stdout)

    def test_systemctl_gets_the_user_runtime_dir(self) -> None:
        result = self.fx.install()  # the test env carries no XDG_RUNTIME_DIR
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.fx.root / "xdg.seen").read_text().strip(), "/run/user/%d" % os.getuid())

    def test_uninstall_keeps_everything_when_stopping_fails(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        (self.fx.root / "fail-disable").write_text("")
        result = self.fx.install("--uninstall", tls=False)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("nothing was removed", result.stdout)
        for path in (self.fx.units / "afc-wake-router.service", self.fx.units / "afc-wake-tls.service",
                     self.fx.env_file, self.fx.base / "current", self.fx.system_tls / "key.pem"):
            self.assertTrue(path.exists(), path)
        self.assertFalse(self.fx.staged.exists())

    def test_uninstall_keeps_everything_while_a_unit_still_runs(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        (self.fx.root / "active-afc-wake-tls.service").write_text("")
        result = self.fx.install("--uninstall", tls=False)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertTrue((self.fx.units / "afc-wake-router.service").exists())
        self.assertTrue(self.fx.env_file.exists())

    def test_rerun_never_rebuilds_an_installed_release(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        sentinel = self.fx.base / "current" / "scripts" / "sentinel"
        sentinel.write_text("")
        self.assertEqual(self.fx.install(tls=False).returncode, 0)  # the same release:  left alone
        self.assertTrue(sentinel.exists())

    def test_installs_a_b_c_keep_the_release_a_running_router_uses(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        a = self.fx.current_sha()
        self.fx.run_router_from(a)  # the router runs from A and is never restarted below
        self.fx.advance("b.py")
        self.assertEqual(self.fx.install(tls=False).returncode, 0)
        b = self.fx.current_sha()
        self.assertEqual(self.fx.releases(), {a, b})
        self.fx.advance("c.py")
        result = self.fx.install(tls=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        c = self.fx.current_sha()
        self.assertEqual(len({a, b, c}), 3)
        # A is what the running process runs from, C is the newest;  B is neither.
        self.assertEqual(self.fx.releases(), {a, c})
        self.assertTrue((self.fx.base / "releases" / a / "scripts" / "simple-chat").is_file())
        self.assertIn("still uses release %s" % a[:12], result.stdout)
        self.assertIn("removed release %s" % b[:12], result.stdout)
        # Once the router runs from C, the next install lets A go.
        self.fx.run_router_from(c)
        self.assertEqual(self.fx.install(tls=False).returncode, 0)
        self.assertEqual(self.fx.releases(), {c})

    def test_an_unreadable_running_router_keeps_every_release(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        a = self.fx.current_sha()
        self.fx.run_router_from(a)
        (self.fx.root / "proc" / "4242" / "cmdline").unlink()  # the process cannot be read
        self.fx.advance("b.py")
        self.assertEqual(self.fx.install(tls=False).returncode, 0)
        self.fx.advance("c.py")
        result = self.fx.install(tls=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.fx.releases()), 3)
        self.assertIn("every installed release is kept", result.stdout)
        # A process that runs something other than one installed release proves nothing either.
        cmdline = self.fx.root / "proc" / "4242" / "cmdline"
        cmdline.write_bytes(b"/usr/bin/python3\0-I\0/elsewhere/current/scripts/simple-chat\0")
        result = self.fx.install(tls=False)
        self.assertEqual(len(self.fx.releases()), 3)
        self.assertIn("does not run from one installed release", result.stdout)

    def test_prune_keeps_a_release_a_drop_in_names(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        a = self.fx.current_sha()
        named = "b" * 40
        foreign = self.fx.foreign_release(named)
        self.fx.drop_in("zzzz-echo-failure-categories2518.conf", named)
        self.fx.run_router_from(a)
        self.fx.advance("b.py")
        result = self.fx.install(tls=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # The release a drop-in names is neither the newest nor the running one, and it stays.
        self.assertTrue(foreign.is_dir())
        self.assertIn("kept release %s (a unit names it)" % named, result.stdout)

    def test_prune_keeps_a_release_this_installer_did_not_create(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        a = self.fx.current_sha()
        foreign = self.fx.foreign_release("3331d42-seat-facts-base-debcb8b")
        self.fx.run_router_from(a)
        self.fx.advance("b.py")
        result = self.fx.install(tls=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(foreign.is_dir())
        self.assertIn("kept release 3331d42-seat-facts-base-debcb8b (this installer did not create it)",
                      result.stdout)

    def test_start_refuses_to_replace_a_foreign_running_program(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        a = self.fx.current_sha()
        self.fx.run_program(FOREIGN_LAUNCHER)
        self.fx.advance("b.py")
        result = self.fx.install("--start", tls=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("not this installer's own release entry point", result.stdout)
        self.assertIn("native_qualification_launch.py", result.stdout)
        self.assertIn("--replace-running-program", result.stdout)
        # Nothing was changed:  the refusal happens before anything is written.
        self.assertEqual(self.fx.current_sha(), a)

    def test_start_replaces_a_foreign_running_program_when_asked(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        a = self.fx.current_sha()
        self.fx.run_program(FOREIGN_LAUNCHER)
        self.fx.advance("b.py")
        result = self.fx.install("--start", "--replace-running-program", tls=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("replacing it was asked for explicitly", result.stdout)
        self.assertNotEqual(self.fx.current_sha(), a)

    def test_a_dry_run_lists_a_foreign_running_program(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        self.fx.run_program(FOREIGN_LAUNCHER)
        result = self.fx.install("--dry-run", "--start", tls=False)
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("not this installer's own release entry point", result.stdout)

    def test_an_install_that_does_not_start_reports_the_foreign_program_and_goes_on(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        self.fx.run_program(FOREIGN_LAUNCHER)
        self.fx.advance("b.py")
        result = self.fx.install(tls=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("the units are not started, so nothing is replaced now", result.stdout)

    def test_a_router_running_from_another_seat_release_is_not_the_installers_own(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        a = self.fx.current_sha()
        # Another seat's named release holds a simple-chat of its own;  it is not a release this
        # installer created, so a restart would replace a program it cannot take custody of.
        named = (self.fx.base / "releases" / "echo-native-protocol-2550-b04bcbaa-20261125"
                 / "scripts" / "simple-chat")
        named.parent.mkdir(parents=True)
        named.write_text("#!/usr/bin/env python3\n")
        self.fx.run_program(str(named))
        self.fx.advance("b.py")
        result = self.fx.install("--start", tls=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("not this installer's own release entry point", result.stdout)
        self.assertIn("echo-native-protocol-2550-b04bcbaa-20261125", result.stdout)
        self.assertEqual(self.fx.current_sha(), a)

    def test_a_router_running_from_the_installers_own_release_is_the_routers_own(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        a = self.fx.current_sha()
        self.fx.run_router_from(a)  # the router runs from the release this installer created
        self.fx.advance("b.py")
        result = self.fx.install("--start", tls=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("the running router uses", result.stdout)
        self.assertNotIn("not this installer's own release entry point", result.stdout)

    def test_uninstall_removes_nothing_unless_is_active_says_stopped(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        for code, out in ((1, ""), (3, ""), (0, ""), (0, "inactive\n"), (3, "unknown\n"),
                          (3, "deactivating\n"), (1, "inactive\n"), (4, "inactive\ninactive\n")):
            with self.subTest(code=code, out=out):
                self.fx.is_active_answers(code, out)
                result = self.fx.install("--uninstall", tls=False)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("not confirmed stopped", result.stdout)
                self.assertIn("nothing was removed", result.stdout)
                for path in (self.fx.units / "afc-wake-router.service",
                             self.fx.units / "afc-wake-tls.service", self.fx.env_file,
                             self.fx.base / "current", self.fx.system_tls / "key.pem"):
                    self.assertTrue(path.exists(), path)
                self.assertFalse(self.fx.staged.exists())
        # systemctl's own answer for a unit it no longer knows (exit 4, "inactive") is stopped.
        self.fx.is_active_answers(4, "inactive\n")
        result = self.fx.install("--uninstall", tls=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.fx.base.exists())
        self.assertTrue(self.fx.staged.exists())

    def test_uninstall_removes_nothing_when_is_active_times_out(self) -> None:
        self.assertEqual(self.fx.install().returncode, 0)
        (self.fx.root / "sleep-is-active").write_text("")
        m = program(INSTALL)
        path_env = str(self.fx.root / "bin") + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin")
        host = m["Host"](path_env, self.fx.home, "/run/user/%d" % os.getuid(), systemctl_timeout=1)
        args = m["parse_args"](["--uninstall"])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = m["uninstall"](args, m["Plan"](False), host, self.fx.home, os.getuid())
        self.assertEqual(code, 1, out.getvalue())
        self.assertIn("exit 124", out.getvalue())
        self.assertTrue((self.fx.units / "afc-wake-router.service").exists())
        self.assertTrue(self.fx.env_file.exists())
        self.assertTrue((self.fx.base / "current").exists())

    def test_help_prints_only_the_header(self) -> None:
        for script in (INSTALL, CANARY):
            out = subprocess.run(["bash", str(script), "--help"], capture_output=True, text=True).stdout
            self.assertIn("Run it on the server" if script == INSTALL else "--seat SEAT", out)
            self.assertNotIn("set -euo", out)
            self.assertNotIn("import ", out)


class KnobCheckMarker(unittest.TestCase):
    """AFC-1107:  a router whose reads fail rewrites the /wake-router failure marker every 30 s, and it lasts a
    minute.  The installer's check of the staged token is a deliberate read, so it must not be skipped for it."""

    def test_the_check_reads_past_the_marker_a_failing_router_keeps_fresh(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # The installer's own child program over the real fleet_knobs, in a temporary home, with the one
        # network read faked and the marker already there.
        values = {"WAKE_ROUTER_DELIVERY_ENABLED": "false", "WAKE_ROUTER_KEY": FAKE_KEY,
                  "WAKE_ROUTER_MAC_SSH": "mac-wake"}
        prelude = (
            "import sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from fleet_knobs import lkg, source\n"
            "source._load_helper = lambda: None  # no real read can be made\n"
            "source.fetch_named = lambda names, **kwargs: %r\n"
            "lkg.record_failure('scoped-read-failed-refused-http-401', folder='/wake-router')\n" % values
        )

        class Host:
            def run(self, argv, stdin=None):
                argv = [*argv[:3], prelude + argv[3], *argv[4:]]
                done = subprocess.run(
                    argv, input=stdin, capture_output=True, text=True, timeout=60,
                    env={"HOME": temporary.name, "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
                )
                return done.returncode, done.stdout, done.stderr

        ns = program(INSTALL)
        plan = ns["Plan"](False)
        with contextlib.redirect_stdout(io.StringIO()):
            report = ns["check_knobs"](Host(), sys.executable, SERVER.parents[1], FAKE_TOKEN, plan, True)
        self.assertEqual(plan.refusals, [])
        self.assertEqual((report["fetch"], report["armed"]), ("ok", False))


class InstallerRulesTest(unittest.TestCase):
    """The pure checks, loaded from the script itself."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.m = program(INSTALL)

    def test_ports_are_plain_decimal_and_never_reserved(self) -> None:
        check = self.m["check_port"]
        self.assertEqual(check("8794", "--port"), (8794, ""))
        for bad in ("08794", "0x2262", "+8794", "8794 ", "8793", "8791", "80", "65536", "", "８７９４"):
            with self.subTest(bad=bad):
                self.assertIsNone(check(bad, "--port")[0])

    def test_bind_is_an_allowlist(self) -> None:
        check = self.m["check_bind"]
        self.assertEqual(check("127.0.0.1"), "")
        for bad in ("0.0.0.0", "0", "0x0", "127.000.000.001", "127.0.0.2", "::", "::1",
                    TAILNET, "8.8.8.8", "localhost"):
            with self.subTest(bad=bad):
                self.assertTrue(check(bad))

    def test_only_systemctls_stopped_answers_count_as_stopped(self) -> None:
        stopped = self.m["confirmed_stopped"]
        for code, out in ((3, "inactive\n"), (3, "failed\n"), (4, "inactive\n")):
            with self.subTest(code=code, out=out):
                self.assertTrue(stopped(code, out))
        for code, out in ((1, ""), (3, ""), (124, ""), (127, ""), (0, "inactive\n"), (0, "active\n"),
                          (3, "activating\n"), (3, "Inactive\n"), (3, "inactive\nactive\n")):
            with self.subTest(code=code, out=out):
                self.assertFalse(stopped(code, out))

    def test_tailnet_address_is_checked(self) -> None:
        check = self.m["check_tailnet"]
        self.assertEqual(check(TAILNET), "")
        for bad in ("100.064.1.1", "8.8.8.8", "100.128.0.1", "fd7a:115c:a1e0::1", "0"):
            with self.subTest(bad=bad):
                self.assertTrue(check(bad))

    def test_test_root_is_ignored_for_root(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="wake-router-rules-"))
        self.addCleanup(shutil.rmtree, root, True)
        home, etc, test_root, _problem = self.m["paths_for"](0, {"WAKE_ROUTER_TEST_ROOT": str(root)})
        self.assertEqual(test_root, "")
        self.assertNotEqual(home, root / "home")
        self.assertEqual(etc, Path("/etc"))
        home, etc, test_root, _problem = self.m["paths_for"](os.getuid() or 1, {"WAKE_ROUTER_TEST_ROOT": str(root)})
        self.assertEqual((home, etc), (root / "home", root / "etc"))

    def test_root_is_refused_before_anything_runs(self) -> None:
        for argv in (["--dry-run"], [], ["--uninstall"]):
            with self.subTest(argv=argv):
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    code = self.m["main"](argv, {"WAKE_ROUTER_TEST_ROOT": "/nonexistent"}, 0)
                self.assertIn("never root", out.getvalue())
                self.assertIn(code, (1, 3))

    def test_release_fetch_uses_managed_seat_cli_and_local_archive(self) -> None:
        home = Path("/fixture/home")
        repo = Path("/fixture/repo")
        host = self.m["Host"]("/usr/bin:/bin", home, "/fixture/user-runtime")
        sha = "a" * 40
        origin = "https://github.com/Simple-With-Us/AI-Fleet-Coordinator.git"
        host.run = Mock(side_effect=[
            (0, ".git\n", ""), (0, origin + "\n", ""), (0, b"", b""),
            (0, sha + "\n", ""), (0, b"fixture archive", b""),
        ])
        seat_env = {"AGENT_SEAT": SEAT}
        result = self.m["fetch_release"](
            host, repo, self.m["Plan"](False), expected_sha=sha, test_root="", seat_env=seat_env
        )
        self.assertEqual(result, (sha, b"fixture archive"))
        managed_fetch = host.run.call_args_list[2]
        self.assertEqual(managed_fetch.args[0], [
            str(home / ".local/bin/simple-git"), "fetch", "--dir", str(repo), origin,
            "refs/heads/main:refs/remotes/origin/main",
        ])
        self.assertEqual(managed_fetch.kwargs["env"], {**host.base_env, **seat_env})
        archive = host.run.call_args
        self.assertEqual(archive.args[0][-4:], ["archive", "--format=tar", sha, "scripts"])
        self.assertEqual(archive.kwargs["env"]["GIT_ALLOW_PROTOCOL"], "")
        self.assertNotIn("AGENT_SEAT", archive.kwargs["env"])

    def test_release_fetch_refusal_hides_provider_output_and_does_not_fall_back(self) -> None:
        host = self.m["Host"]("/usr/bin:/bin", Path("/fixture/home"), "/fixture/user-runtime")
        host.run = Mock(side_effect=[
            (0, ".git\n", ""), (0, "git@github.com:Simple-With-Us/AI-Fleet-Coordinator.git\n", ""),
            (1, b"provider stdout", b"provider stderr"),
        ])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            result = self.m["fetch_release"](
                host, Path("/fixture/repo"), self.m["Plan"](False), expected_sha=None,
                test_root="", seat_env={}
            )
        self.assertEqual(result, (None, None))
        self.assertEqual(host.run.call_count, 3)
        self.assertIn("managed simple-git (exit 1)", out.getvalue())
        self.assertNotIn("provider", out.getvalue())

    def test_python_versions(self) -> None:
        for script in (INSTALL, CANARY):
            text = script.read_text().split("<<'PY'\n", 1)[1].rsplit("\nPY\n", 1)[0]
            ast.parse(text, feature_version=(3, 9))
            self.assertNotIn("from datetime import UTC", text)


class FakeRouter:
    """A scripted router on a loopback port.  `script` maps a path to a list of (status, body)
    answers, the last repeated."""

    def __init__(self, case: unittest.TestCase, script: dict) -> None:
        self.script = {k: list(v) for k, v in script.items()}
        self.seen: list[tuple[str, str, str]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: D401
                pass

            def _go(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode() if length else ""
                outer.seen.append((self.command, self.path, self.headers.get("Authorization") or ""))
                outer.bodies.append(body)
                answers = outer.script.get(self.path) or [(404, {"error": "not found"})]
                status, payload = answers.pop(0) if len(answers) > 1 else answers[0]
                data = json.dumps(payload).encode()
                self.send_response(status)
                if 300 <= status < 400:
                    self.send_header("Location", payload.get("location", "/"))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = _go
            do_POST = _go

        self.bodies: list[str] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]


def receipt(wake_id, **fields):
    record = {"wake_id": wake_id, "receipt_id": "r1", "status": "delivered", "picked_letter": "QQ",
              "delivered": True, "seat": SEAT, "session_id": "0123abcd" * 4, "picked_generation": 2}
    record.update(fields)
    return record


class CanaryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="wake-router-canary-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        home = self.root / "home"
        Fixture.write(home / ".config" / "afc-wake-router" / "env",
                      "# synthetic\nFLEET_KNOBS_INFISICAL_TOKEN=%s\n" % FAKE_TOKEN)
        stub = home / ".local" / "share" / "afc-wake-router" / "current" / "scripts" / "fleet_knobs"
        stub.mkdir(parents=True)
        (stub / "__init__.py").write_text("")
        (stub / "knobs.py").write_text(KNOBS_STUB)
        (stub / "registry.py").write_text(REGISTRY_STUB)
        (home / "knobs.json").write_text(json.dumps({"token": FAKE_TOKEN,
                                                     "values": {"WAKE_ROUTER_KEY": FAKE_KEY}}))

    def run_canary(self, router, *args, wake_id="w-1", poll="0.05"):
        argv = ["bash", str(CANARY), "--seat", SEAT, "--letter", "QQ", *args,
                "--poll-seconds", poll]
        if router is not None:
            argv += ["--url", router.url]
        if "--follow" not in args:
            argv += ["--wake-id", wake_id]
            if "--message-id" not in args:
                argv += ["--message-id", "5"]
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "WAKE_ROUTER_TEST_ROOT": str(self.root)}
        result = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
        self.assertNotIn(FAKE_KEY, result.stdout + result.stderr)
        self.assertNotIn(FAKE_TOKEN, result.stdout + result.stderr)
        return result

    def healthy(self, extra):
        script = {"/health/" + SEAT: [(200, {"seat": SEAT, "healthy": True, "delivery": True})]}
        script.update(extra)
        return script

    def test_dry_run_sends_nothing(self) -> None:
        router = FakeRouter(self, self.healthy({}))
        result = self.run_canary(router, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(router.seen, [])

    def test_delivered_receipt_is_proven_with_the_bearer_in_the_header_only(self) -> None:
        router = FakeRouter(self, self.healthy({
            "/wake/" + SEAT: [(202, {"wake_id": "w-1", "receipt_id": "r1", "status": "accepted"})],
            "/receipt/%s/w-1" % SEAT: [(200, receipt("w-1"))],
        }))
        result = self.run_canary(router)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("proven:", result.stdout)
        methods = [(m, p) for m, p, _a in router.seen]
        self.assertEqual(methods[:2], [("GET", "/health/" + SEAT), ("POST", "/wake/" + SEAT)])
        self.assertEqual(router.seen[0][2], "")  # health carries no Authorization header
        self.assertEqual(router.seen[1][2], "Bearer " + FAKE_KEY)
        sent = json.loads(router.bodies[1])
        self.assertEqual((sent["seat"], sent["letter"], sent["wake_id"]), (SEAT, "QQ", "w-1"))

    def test_failures(self) -> None:
        accept = (202, {"wake_id": "w-1", "receipt_id": "r1", "status": "accepted"})
        cases = {
            "delivered null": ([accept], [(200, receipt("w-1", status="dead", delivered=None))], 4),
            "delivered false": ([accept], [(200, receipt("w-1", delivered=False))], 4),
            "held": ([accept], [(200, receipt("w-1", status="held", delivered=False))], 3),
            "wrong letter": ([accept], [(200, receipt("w-1", picked_letter="ZZ"))], 6),
            "receipt id changed": ([accept], [(200, receipt("w-1", receipt_id="r2"))], 1),
            "missing wake id": ([(202, {"receipt_id": "r1", "status": "accepted"})], [], 1),
            "other wake id": ([(202, {"wake_id": "w-9", "receipt_id": "r1"})], [], 1),
            "refused": ([(401, {"error": "bad bearer"})], [], 1),
            "dead with no pick": ([accept], [(200, receipt("w-1", status="dead", delivered=False,
                                                           picked_letter="", session_id="",
                                                           picked_generation=0))], 4),
            "no session": ([accept], [(200, receipt("w-1", session_id=""))], 1),
            "no generation": ([accept], [(200, receipt("w-1", picked_generation=0))], 1),
            "reused wake id": ([(200, receipt("w-1"))], [], 1),
        }
        for name, (post, receipts, code) in cases.items():
            with self.subTest(name=name):
                script = {"/wake/" + SEAT: post}
                if receipts:
                    script["/receipt/%s/w-1" % SEAT] = receipts
                result = self.run_canary(FakeRouter(self, self.healthy(script)))
                self.assertEqual(result.returncode, code, name + ": " + result.stdout + result.stderr)

    def test_test_mode_checks_the_letter_and_delivered_false(self) -> None:
        answer = receipt("w-1", status="test", test=True, delivered=False)
        for name, body, code in (
            ("ok", answer, 0),
            ("wrong letter", {**answer, "picked_letter": "ZZ"}, 6),
            ("delivered null", {**answer, "delivered": None}, 1),
            ("no wake id", {k: v for k, v in answer.items() if k != "wake_id"}, 1),
        ):
            with self.subTest(name=name):
                router = FakeRouter(self, self.healthy({"/wake/" + SEAT: [(200, body)]}))
                result = self.run_canary(router, "--test")
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertTrue(json.loads(router.bodies[1]).get("test"))

    def test_a_wrong_pick_shows_the_other_seat_that_holds_the_letter(self) -> None:
        answer = receipt("w-1", status="test", test=True, delivered=False, picked_letter="ZZ",
                         letter_other_seat="ZC")
        router = FakeRouter(self, self.healthy({"/wake/" + SEAT: [(200, answer)]}))
        result = self.run_canary(router, "--test")
        self.assertEqual(result.returncode, 6, result.stdout + result.stderr)
        self.assertIn('"letter_other_seat": "ZC"', result.stdout)

    def test_test_mode_addresses_and_checks_the_requested_generation(self) -> None:
        answer = receipt("w-1", status="test", test=True, delivered=False, picked_generation=3)
        for generation, code in (("3", 0), ("4", 6)):
            with self.subTest(generation=generation):
                router = FakeRouter(self, self.healthy({"/wake/" + SEAT: [(200, answer)]}))
                result = self.run_canary(router, "--test", "--generation", generation)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertIn(f"letter QQ.{generation}", result.stdout)
                sent = json.loads(router.bodies[1])
                self.assertEqual(sent["generation"], int(generation))
                self.assertEqual(sent["letter"], "QQ")

    def test_health_may_carry_the_other_seat_count(self) -> None:
        health = {"seat": SEAT, "healthy": True, "delivery": True, "other_seat_rows": 3}
        answer = receipt("w-1", status="test", test=True, delivered=False)
        router = FakeRouter(self, {"/health/" + SEAT: [(200, health)],
                                   "/wake/" + SEAT: [(200, answer)]})
        result = self.run_canary(router, "--test")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('"other_seat_rows": 3', result.stdout)

    def test_health_may_carry_the_mac_route(self) -> None:
        # AFC-836:  a token beside the answer, which the canary passes through and needs nothing for.
        health = {"seat": SEAT, "healthy": True, "delivery": True, "mac_route": "no-ssh-destination"}
        answer = receipt("w-1", status="test", test=True, delivered=False)
        router = FakeRouter(self, {"/health/" + SEAT: [(200, health)],
                                   "/wake/" + SEAT: [(200, answer)]})
        result = self.run_canary(router, "--test")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('"mac_route": "no-ssh-destination"', result.stdout)

    def test_session_prefix_must_match(self) -> None:
        accept = (202, {"wake_id": "w-1", "receipt_id": "r1", "status": "accepted"})
        for prefix, code in (("0123abcd", 0), ("ffffffff", 6)):
            with self.subTest(prefix=prefix):
                router = FakeRouter(self, self.healthy({
                    "/wake/" + SEAT: [accept], "/receipt/%s/w-1" % SEAT: [(200, receipt("w-1"))]}))
                result = self.run_canary(router, "--session", prefix)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)

    def test_redirect_is_never_followed(self) -> None:
        other = FakeRouter(self, {})
        router = FakeRouter(self, self.healthy({
            "/wake/" + SEAT: [(307, {"location": other.url + "/wake/" + SEAT})]}))
        result = self.run_canary(router)
        self.assertEqual(result.returncode, 1)
        self.assertIn("redirect", result.stderr)
        self.assertEqual(other.seen, [])

    def test_unhealthy_seat_stops_before_the_key_or_a_wake(self) -> None:
        router = FakeRouter(self, {"/health/" + SEAT: [(503, {"healthy": False, "reason": "not-installed"})]})
        result = self.run_canary(router)
        self.assertEqual(result.returncode, 1)
        self.assertEqual([m for m, _p, _a in router.seen], ["GET"])

    def test_follow_reads_an_existing_wake(self) -> None:
        router = FakeRouter(self, self.healthy({
            "/receipt/%s/w-7" % SEAT: [(404, {"error": "no such wake"}), (200, receipt("w-7"))]}))
        result = self.run_canary(router, "--follow", "w-7", "--wait", "5")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("POST", [m for m, _p, _a in router.seen])

    def test_follow_zero_wait_reads_one_receipt_and_checks_generation(self) -> None:
        path = "/receipt/%s/w-7" % SEAT
        cases = (
            (200, receipt("w-7"), 0),
            (200, receipt("w-7", picked_generation=3), 6),
            (202, receipt("w-7", status="pending"), 5),
            (404, {"error": "no such wake"}, 5),
        )
        for status, answer, code in cases:
            with self.subTest(status=status, code=code):
                router = FakeRouter(self, self.healthy({path: [(status, answer)]}))
                result = self.run_canary(router, "--follow", "w-7", "--wait", "0", "--generation", "2")
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertEqual(router.seen, [
                    ("GET", "/health/" + SEAT, ""), ("GET", path, "Bearer " + FAKE_KEY),
                ])

    def test_url_and_settings_are_validated(self) -> None:
        for args in (
            ("--url", "https://127.0.0.1:8794"),
            ("--url", "http://10.0.0.1:8794"),
            ("--url", "http://localhost:8794"),
            ("--url", "http://127.0.0.1:08794"),
            ("--url", "http://127.0.0.1:8794/x"),
            ("--url", "http://user@127.0.0.1:8794"),
            ("--seat", "bad seat"),
            ("--letter", "q"),
            ("--generation", "0"),
            ("--generation", "-1"),
            ("--generation", "01"),
            ("--generation", "1.5"),
            ("--wait", "-1"),
        ):
            with self.subTest(args=args):
                self.assertEqual(self.run_canary(None, *args).returncode, 2)
        for poll in ("abc", "0", "nan", "1e3", "61", "-1"):
            with self.subTest(poll=poll):
                self.assertEqual(self.run_canary(None, poll=poll).returncode, 2)


if __name__ == "__main__":
    unittest.main()
