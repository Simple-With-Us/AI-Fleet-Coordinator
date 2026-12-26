"""Tests for scripts/fleet-tools-doctor.py:  python3 scripts/test_fleet_tools_doctor.py"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import http.server
import importlib.util
import io
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import uuid
from datetime import UTC
from pathlib import Path
from unittest import mock

from fleet_knobs import source

HERE = Path(__file__).resolve().parent


def synthetic_grant() -> str:
    """A service-token-shaped value, made up and assembled here so no token-shaped literal sits.

    The client checks the shape, never the value:  the "st." prefix, the length and the
    absence of whitespace.
    """
    return ".".join(["st", "synthetic", "notarealvalue", "notarealvalue"])


def fixture_project_id() -> str:
    """The synthetic Infisical project id,  built at run time.

    No project id,  UUID or hostname is committed to source,  not even a synthetic
    one,  so the value a reader is asked for is assembled here instead.
    """
    return str(uuid.uuid5(uuid.NAMESPACE_OID, "fleet-tools-doctor-fixture"))


spec = importlib.util.spec_from_file_location("doctor", HERE / "fleet-tools-doctor.py")
doctor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(doctor)


class FakeClient:
    """The shared client's surface the doctor uses, recorded and scripted.

    The doctor reads names through the shared client now:  its own store first,  its own
    account for the project and folder,  and a names-only listing with the client's grant
    check in front of it.  Every call is recorded,  so a test says what was asked for.
    """

    ENV_READ_PATHS = "INFISICAL_READ_PATHS"

    class SecretsError(RuntimeError):
        pass

    def __init__(self, grant=None, names=("CLAUDE_ZULIP_KEY",), failure=None):
        self.grant = synthetic_grant() if grant is None else grant
        self.names = names
        self.failure = failure
        self.calls = []

    def token_from_store(self, account, env, home):
        self.calls.append(("token_from_store", account, dict(env), str(home)))
        return (self.grant, "ok") if self.grant else ("", "no-token")

    def resolve_token(self, env, project_name="fleet-ops"):
        self.calls.append(("resolve_token", project_name))
        if self.grant:
            return self.grant
        raise self.SecretsError("service-token-required:  INFISICAL_TOKEN is not set")

    def infisical_project_id(self, env, home, project="fleet-ops"):
        self.calls.append(("infisical_project_id", project))
        return fixture_project_id()

    def list_project_names(self, project_id, folder, env, *, token=None, timeout=60):
        self.calls.append(("list_project_names", project_id, folder, token, timeout))
        if self.failure is not None:
            raise self.failure
        return self.names


class CredentialLifecycleTests(unittest.TestCase):
    now = 1_800_000_000

    def receipt(self, **changes):
        return {
            "activeGrantVerified": True,
            "bindingStatus": "matched",
            "checkedAt": self.now,
            "expiryKind": "finite",
            "expiresAt": self.now + 90 * 86400,
            "lastUse": "ok",
            "lastUseAt": self.now,
        } | changes

    def test_evidence_requires_active_binding_freshness_and_typed_expiry(self):
        for row in (
            None,
            self.receipt(activeGrantVerified=False),
            self.receipt(checkedAt=self.now - doctor.LIFECYCLE_MAX_AGE - 1),
            self.receipt(expiresAt=None),
            self.receipt(lastUse="unknown"),
            self.receipt(lastUseAt=self.now - doctor.LIFECYCLE_MAX_AGE - 1),
            self.receipt(expiryKind="no_expiry", expiresAt=False),
        ):
            self.assertEqual(doctor.evaluate_credential_lifecycle(row, self.now)[0], "WARN")
        self.assertEqual(doctor.evaluate_credential_lifecycle(self.receipt(), self.now)[0], "OK")
        self.assertEqual(
            doctor.evaluate_credential_lifecycle(
                self.receipt(expiryKind="no_expiry", expiresAt=None), self.now
            )[0],
            "OK",
        )

    def test_expiry_and_use_failure_are_distinct_from_early_warning(self):
        for row in (self.receipt(expiresAt=self.now), self.receipt(lastUse="failed")):
            status, state, _ = doctor.evaluate_credential_lifecycle(row, self.now)
            self.assertEqual((status, state), ("FAIL", "stale"))
        warning = self.receipt(expiresAt=self.now + doctor.LIFECYCLE_WARN_BEFORE)
        self.assertEqual(
            doctor.evaluate_credential_lifecycle(warning, self.now)[:2], ("WARN", "stale")
        )

    def test_missing_binding_and_wrong_scope_are_separate_failures(self):
        missing = self.receipt(bindingStatus="missing", activeGrantVerified=False)
        wrong_scope = self.receipt(bindingStatus="wrong_scope")
        self.assertEqual(
            doctor.evaluate_credential_lifecycle(missing, self.now),
            ("FAIL", "stale", "expected binding missing"),
        )
        self.assertEqual(
            doctor.evaluate_credential_lifecycle(wrong_scope, self.now),
            ("FAIL", "stale", "verified grant scope does not match binding"),
        )

    def test_lifecycle_findings_never_enter_post_or_recovery_state(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "post.json"
            report = doctor.Report()
            report.add("credential-lifecycle:fleet-share-reader", "FAIL", "expired")
            runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, '{"id":5}', ""))
            with mock.patch.object(doctor, "STATE", state):
                self.assertFalse(report.failed)
                self.assertFalse(doctor.post_changes(report, runner))
                self.assertFalse(state.exists())
                self.assertFalse(doctor.post_changes(doctor.Report(), runner))
                runner.assert_not_called()
                report.add("tool:example", "FAIL", "fixture failure")
                self.assertTrue(doctor.post_changes(report, runner))
                self.assertEqual(json.loads(state.read_text())["checks"], ["tool:example"])
                self.assertNotIn("credential-lifecycle", runner.call_args.args[0][-1])
                default = doctor.Report()
                default.add("tool:example", "FAIL", "fixture failure")
                self.assertFalse(doctor.post_changes(default, runner))
                self.assertEqual(runner.call_count, 1)
                self.assertTrue(doctor.post_changes(doctor.Report(), runner))
                self.assertIn("every check passes again", runner.call_args.args[0][-1])

    def test_unpinned_writer_reports_unknown_without_reading(self):
        report = doctor.Report()
        with mock.patch.object(doctor, "read_private_metadata") as read:
            doctor.check_credential_lifecycle(report, "mac", Path("/fixture.json"), now=self.now)
        read.assert_not_called()
        self.assertEqual(report.rows[0]["state"], "unknown")

    def test_protected_receipt_and_value_free_output(self):
        with tempfile.TemporaryDirectory(dir=Path.home().resolve()) as directory:
            root = Path(directory)
            uid = os.geteuid()
            folder = root / "protected"
            folder.mkdir(mode=0o700)
            path = folder / "credential-lifecycle.json"
            path.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "hostRole": "mac",
                        "checks": {
                            "fleet-share-reader": self.receipt(privateField="never propagate this"),
                            "unexpected name": self.receipt(),
                        },
                    }
                )
            )
            path.chmod(0o600)
            report = doctor.Report()
            with mock.patch.dict(doctor.LIFECYCLE_WRITER_UIDS, {"mac": uid, "server": uid}):
                doctor.check_credential_lifecycle(report, "mac", path, now=self.now)
                wrong_host = doctor.Report()
                doctor.check_credential_lifecycle(wrong_host, "server", path, now=self.now)
            self.assertEqual(
                [r["check"] for r in report.rows], ["credential-lifecycle:fleet-share-reader"]
            )
            self.assertEqual(report.rows[0]["status"], "OK")
            self.assertNotIn("never propagate this", json.dumps(report.rows))
            self.assertTrue(all(row["state"] == "unknown" for row in wrong_host.rows))
            # Both the file and any ancestor may be replaced by a link or made writable.
            alias = root / "alias"
            alias.symlink_to(folder, target_is_directory=True)
            self.assertIsNone(doctor.read_private_metadata(alias / path.name, uid))
            link = folder / "link"
            link.symlink_to(path)
            self.assertIsNone(doctor.read_private_metadata(link, uid))
            folder.chmod(0o770)
            self.assertIsNone(doctor.read_private_metadata(path, uid))
            folder.chmod(0o700)
            path.chmod(0o644)
            self.assertIsNone(doctor.read_private_metadata(path, uid))
            path.chmod(0o600)
            self.assertIsNone(doctor.read_private_metadata(path, uid + 1))
            path.write_text('{"schemaVersion": 1, "schemaVersion": 1}')
            self.assertIsNone(doctor.read_private_metadata(path, uid))
            path.write_text(" " * (doctor.LIFECYCLE_MAX_BYTES + 1))
            self.assertIsNone(doctor.read_private_metadata(path, uid))


class ScheduledProbeSnapshotTests(unittest.TestCase):
    def test_private_snapshot_round_trip_and_stale_results(self):
        with tempfile.TemporaryDirectory(dir=Path.home().resolve()) as directory:
            path = Path(directory) / doctor.PROBE_SNAPSHOT_RELATIVE
            with mock.patch.object(doctor, "HOME", Path(directory)):
                missing = doctor.Report()
                doctor.read_scheduled_probe_snapshot(missing)
                self.assertEqual(missing.rows[0]["state"], "absent")
                report = doctor.Report()
                name = "probe:CODEX:eavesdropper"
                report.add(
                    name,
                    "FAIL",
                    "fixture output held only in the original report",
                    state="stale",
                    code="not_configured",
                )
                report.add("runtime", "OK", "unrelated check")
                doctor.keep_scheduled_probe_snapshot(report)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                saved = json.loads(path.read_text())
                self.assertEqual(saved["rows"], [[name, "FAIL", "stale", "not_configured"]])
                fresh = doctor.Report()
                doctor.read_scheduled_probe_snapshot(fresh)
                self.assertEqual(fresh.row("probe:snapshot")["state"], "current")
                self.assertEqual(fresh.row(name)["code"], "not_configured")
                self.assertTrue(fresh.failed)
                old = doctor.Report()
                doctor.read_scheduled_probe_snapshot(
                    old, now=lambda: time.time() + doctor.PROBE_SNAPSHOT_MAX_AGE + 1
                )
                self.assertEqual(old.rows[0]["state"], "stale")
                self.assertIsNone(old.row(name))

    def test_invalid_snapshot_cannot_add_arbitrary_rows(self):
        with tempfile.TemporaryDirectory(dir=Path.home().resolve()) as directory:
            path = Path(directory) / doctor.PROBE_SNAPSHOT_RELATIVE
            payload = {
                "schemaVersion": 1,
                "generatedAt": doctor.utc_now(),
                "rows": [["probe:CODEX:invalidtool", "OK", "current", ""]],
            }
            doctor.write_report(path, payload)
            report = doctor.Report()
            with mock.patch.object(doctor, "HOME", Path(directory)):
                doctor.read_scheduled_probe_snapshot(report)
            self.assertEqual(
                [(row["check"], row["state"]) for row in report.rows],
                [("probe:snapshot", "unknown")],
            )


class CanonicalNamesTests(unittest.TestCase):
    def setUp(self):
        doctor._names_cache.clear()
        doctor._names_reason_cache.clear()
        self.addCleanup(doctor._names_cache.clear)
        self.addCleanup(doctor._names_reason_cache.clear)

    def test_the_read_asks_for_the_exact_project_folder_and_account(self):
        env = {"HOME": "/test-home"}
        client = FakeClient()
        with mock.patch.object(doctor, "shared_client", return_value=client):
            first = doctor.infisical_names("/zulip", env, "fleet-ops")
            second = doctor.infisical_names("/zulip", env, "fleet-ops")
        self.assertEqual(first, frozenset({"CLAUDE_ZULIP_KEY"}))
        self.assertEqual(second, first)
        listings = [c for c in client.calls if c[0] == "list_project_names"]
        self.assertEqual(len(listings), 1)  # the second call is the cache
        _, project_id, folder, token, timeout = listings[0]
        self.assertEqual(folder, "/zulip")
        self.assertEqual(project_id, fixture_project_id())
        self.assertEqual(token, synthetic_grant())
        self.assertGreater(timeout, 0)
        # The account is the doctor's own for that project and folder,  and the folder is
        # the one the client reads.
        store = [c for c in client.calls if c[0] == "token_from_store"][0]
        self.assertEqual(store[1], "fleet-doctor-zulip-ro")
        self.assertEqual(store[2][client.ENV_READ_PATHS], "/zulip")
        resolved = [c for c in client.calls if c[0] == "infisical_project_id"][0]
        self.assertEqual(resolved[1], "fleet-ops")

    def test_unavailable_source_or_provider_is_unknown_and_cached(self):
        # No token in the store and none bound in the environment:  the listing is unknown.
        client = FakeClient(grant="")
        with mock.patch.object(doctor, "shared_client", return_value=client):
            self.assertIsNone(doctor.infisical_names("/zulip", {}))
            self.assertIsNone(doctor.infisical_names("/zulip", {}))
        self.assertEqual([c for c in client.calls if c[0] == "list_project_names"], [])
        self.assertIn("fleet-doctor-zulip-ro", doctor.infisical_names_reason("/zulip"))
        # A provider that refuses:  unknown as well,  and the reason says so.
        doctor._names_cache.clear()
        doctor._names_reason_cache.clear()
        refused = FakeClient(failure=FakeClient.SecretsError("token-verification-failed"))
        with mock.patch.object(doctor, "shared_client", return_value=refused):
            self.assertIsNone(doctor.infisical_names("/zulip", {}))
        self.assertEqual(doctor.infisical_names_reason("/zulip"), "the scoped read was refused")

    def test_a_hung_listing_is_a_timeout_and_not_a_refusal(self):
        # A transient timeout keeps its retry signal:  the reason says so,  so a
        # report sends the reader to retry instead of to the grant.
        doctor._names_cache.clear()
        doctor._names_reason_cache.clear()
        hung = FakeClient(failure=TimeoutError("the read timed out"))
        with mock.patch.object(doctor, "shared_client", return_value=hung):
            self.assertIsNone(doctor.infisical_names("/zulip", {}))
        self.assertEqual(doctor.infisical_names_reason("/zulip"), "the scoped read timed out")


class CanonicalConsumerTransportTests(unittest.TestCase):
    """Exercise real isolated children with synthetic loopback responses and no installed CLI."""

    PROJECT = fixture_project_id()
    BINDING = "st.synthetic-command-consumer-test-only"
    VALUE = "synthetic-consumer-value-never-output"

    def test_tracked_launchagent_sources_are_valid_plists_with_the_system_interpreter_on_path(self):
        for label in ("com.jay.fleet-tools-doctor", "com.jays.weekly-fleet-mode-digest"):
            with self.subTest(label=label):
                data = plistlib.loads((HERE / "launchd" / (label + ".plist")).read_bytes())
                self.assertTrue(data["ProgramArguments"])
                self.assertIn("/usr/bin", data["EnvironmentVariables"]["PATH"].split(":"))

    @contextlib.contextmanager
    def source(self, folder="/zulip", project=None, include_values=False):
        project = project or self.PROJECT
        requests = []
        fixture = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.headers.get("Authorization") != "Bearer " + fixture.BINDING:
                    self.send_error(401)
                    return
                parsed = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(parsed.query)
                requests.append((parsed.path, query))
                if parsed.path == "/api/v2/service-token":
                    body = {
                        "workspace": project,
                        "permissions": ["read"],
                        "expiresAt": None,
                        "scopes": [{"environment": "prod", "secretPath": folder}],
                    }
                else:
                    name = parsed.path.rsplit("/", 1)[-1]
                    row = {
                        "workspace": project,
                        "environment": "prod",
                        "secretPath": folder,
                        "type": "shared",
                        "secretKey": name,
                        "secretValueHidden": False,
                    }
                    if parsed.path == "/api/v3/secrets/raw":
                        row["secretKey"] = "CLAUDE_ZULIP_KEY"
                        if include_values:
                            row["secretValue"] = fixture.VALUE
                        body = {"secrets": [row]}
                    else:
                        row["secretValue"] = fixture.VALUE
                        body = {"secret": row}
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            empty = root / "empty-bin"
            empty.mkdir()
            hostile = root / "hostile"
            hostile.mkdir()
            (hostile / "fleet_infisical.py").write_text("raise AssertionError('foreign reader')\n")
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            env = {
                "HOME": directory,
                "PATH": str(empty),
                "PYTHONPATH": str(hostile),
                "INFISICAL_TOKEN": self.BINDING,
                "INFISICAL_AI_FLEET_COORDINATOR_TOKEN": self.BINDING,
                "INFISICAL_FLEET_OPS_PROJECT_ID": project,
                "INFISICAL_AI_FLEET_COORDINATOR_PROJECT_ID": project,
                "INFISICAL_READ_PATHS": folder,
                "FLEET_SECRETS_API": "http://127.0.0.1:%d/api" % server.server_port,
            }
            try:
                yield root, env, requests
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_doctor_staged_source_and_config_use_only_value_disabled_names_reads(self):
        from datetime import datetime

        from fleet_config.checks import CheckContext
        from fleet_config.checks_permissions import _secret_store_names

        with self.source() as (root, env, requests):
            staged = root / "runtime/scripts"
            staged.mkdir(parents=True)
            for name in ("fleet-tools-doctor.py", "fleet_infisical_cli.py", "fleet_infisical.py"):
                shutil.copyfile(HERE / name, staged / name)
            staged_spec = importlib.util.spec_from_file_location(
                "staged_doctor", staged / "fleet-tools-doctor.py"
            )
            staged_doctor = importlib.util.module_from_spec(staged_spec)
            staged_spec.loader.exec_module(staged_doctor)
            # The doctor's own store is under its home:  point it at the temporary one,  so a
            # test never reads the host's own credential store.
            staged_doctor.HOME = root
            # The doctor's own grant comes from its own store,  and the store is the
            # only source the read may use:  the general ambient binding is a wider
            # grant than this one,  so it never stands in for it.  The store read is
            # stubbed here,  so a test never reads the host's own credential store.
            client = staged_doctor.shared_client()
            store = mock.patch.object(client, "token_from_store", return_value=(self.BINDING, "ok"))
            store.start()
            self.addCleanup(store.stop)
            self.assertEqual(
                staged_doctor.infisical_names("/zulip", env), frozenset({"CLAUDE_ZULIP_KEY"})
            )
            ctx = CheckContext(home=root, now=datetime.now(UTC), env=env)
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(
                    _secret_store_names(ctx, "/zulip"), frozenset({"CLAUDE_ZULIP_KEY"})
                )
            listings = [
                (path, query) for path, query in requests if path != "/api/v2/service-token"
            ]
            self.assertEqual(len(listings), 2)
            for path, query in listings:
                self.assertEqual(path, "/api/v3/secrets/raw")
                self.assertEqual(query["viewSecretValue"], ["false"])
                self.assertEqual(query["workspaceId"], [self.PROJECT])
                self.assertEqual(query["secretPath"], ["/zulip"])
                self.assertEqual(query["environment"], ["prod"])

    def test_names_consumers_refuse_a_value_bearing_metadata_listing(self):
        from datetime import datetime

        from fleet_config.checks import CheckContext, CheckError
        from fleet_config.checks_permissions import _secret_store_names

        with self.source(include_values=True) as (root, env, requests):
            doctor._names_cache.clear()
            self.addCleanup(doctor._names_cache.clear)
            # The grant comes from the doctor's own store;  the store read is stubbed
            # here,  so a test never reads the host's own credential store.
            client = doctor.shared_client()
            store = mock.patch.object(client, "token_from_store", return_value=(self.BINDING, "ok"))
            store.start()
            self.addCleanup(store.stop)
            self.assertIsNone(doctor.infisical_names("/zulip", env))
            ctx = CheckContext(home=root, now=datetime.now(UTC), env=env)
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                self.assertRaises(CheckError) as error,
            ):
                _secret_store_names(ctx, "/zulip")
            self.assertNotIn(self.VALUE, str(error.exception))
            self.assertTrue(requests)

    def run_weekly(self, root, env):
        node = shutil.which("node")
        self.assertIsNotNone(node, "the weekly digest requires the existing Node runtime")
        marker = root / "feeds-called"
        preload = root / "feeds.mjs"
        authorization = json.dumps("Bearer " + self.VALUE)
        marker_path = json.dumps(str(marker))
        preload.write_text(
            f"""import {{ appendFileSync }} from 'node:fs';
globalThis.fetch = async (url, options) => {{
  if (options.headers.authorization !== {authorization})
    throw new Error('unexpected synthetic authorization');
  appendFileSync({marker_path}, String(url) + '\\n');
  return {{ok: true, text: async () => JSON.stringify({{rows: [], data: []}})}};
}};
"""
        )
        staged = root / "runtime/scripts"
        staged.mkdir(parents=True)
        for name in (
            "weekly-fleet-mode-digest.mjs",
            "fleet_infisical_cli.py",
            "fleet_infisical.py",
        ):
            shutil.copyfile(HERE / name, staged / name)
        result = subprocess.run(
            [
                node,
                "--import",
                str(preload),
                str(staged / "weekly-fleet-mode-digest.mjs"),
                "--dry-run",
            ],
            env=env,
            cwd=root / "hostile",
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(self.VALUE, result.stdout + result.stderr)
        self.assertNotIn(self.BINDING, result.stdout + result.stderr)
        self.assertNotIn("foreign reader", result.stdout + result.stderr)
        return result, marker

    def test_weekly_actual_named_reads_need_no_installed_secret_command(self):
        with self.source(folder="/") as (root, env, requests):
            result, marker = self.run_weekly(root, env)
            self.assertEqual(len(marker.read_text().splitlines()), 2)
            self.assertNotIn("not found", result.stdout)
            leaves = [path for path, query in requests if path != "/api/v2/service-token"]
            self.assertEqual(
                sorted(leaves),
                [
                    "/api/v3/secrets/raw/SENTRY_AUTH_TOKEN_FULLSCOPE",
                    "/api/v3/secrets/raw/USAGE_READ_TOKEN",
                ],
            )

    def test_weekly_wrong_grant_refuses_before_value_or_feed_reads(self):
        with self.source(folder="/other-purpose") as (root, env, requests):
            env["INFISICAL_READ_PATHS"] = "/"
            result, marker = self.run_weekly(root, env)
            self.assertFalse(marker.exists())
            self.assertIn("USAGE_READ_TOKEN not found", result.stdout)
            self.assertTrue(requests)
            self.assertTrue(all(path == "/api/v2/service-token" for path, query in requests))

    def test_weekly_missing_binding_is_unavailable_without_any_provider_read(self):
        with self.source(folder="/") as (root, env, requests):
            env.pop("INFISICAL_TOKEN")
            result, marker = self.run_weekly(root, env)
            self.assertFalse(marker.exists())
            self.assertIn("USAGE_READ_TOKEN not found", result.stdout)
            self.assertEqual(requests, [])


class RootSearchPathTests(unittest.TestCase):
    """As root, the doctor never searches a directory another user can write."""

    def test_root_skips_a_directory_not_owned_by_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            planted = Path(tmp) / "bin"
            planted.mkdir()
            fake = mock.Mock(st_uid=1000, st_mode=stat.S_IFDIR | 0o755)
            real_stat = os.stat
            with (
                mock.patch.object(doctor, "TOOL_PATH_DIRS", (str(planted), "/usr/bin")),
                mock.patch.dict(os.environ, {"PATH": ""}),
                mock.patch.object(
                    doctor.os,
                    "stat",
                    side_effect=lambda p, *a, **k: (
                        fake if p == str(planted) else real_stat(p, *a, **k)
                    ),
                ),
            ):
                self.assertNotIn(str(planted), doctor.tool_path_dirs(euid=0))
                # Not root:  the caller's own directories are searched as before.
                self.assertIn(str(planted), doctor.tool_path_dirs(euid=1000))

    def test_root_skips_a_group_or_world_writable_root_directory(self):
        for mode in (0o775, 0o757):
            fake = mock.Mock(st_uid=0, st_mode=stat.S_IFDIR | mode)
            with mock.patch.object(doctor.os, "stat", return_value=fake):
                self.assertFalse(doctor.dir_is_root_safe("/some/dir"))
        safe = mock.Mock(st_uid=0, st_mode=stat.S_IFDIR | 0o755)
        with mock.patch.object(doctor.os, "stat", return_value=safe):
            self.assertTrue(doctor.dir_is_root_safe("/usr/bin"))

    def test_a_missing_directory_is_kept(self):
        self.assertTrue(doctor.dir_is_root_safe("/no/such/dir/for/the/doctor"))


class SeatAndMcpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.patch = mock.patch.multiple(
            doctor,
            HOME=self.home,
            RUNTIME=self.home / "rt",
            STATE=self.home / "state.json",
            # The published runtime and the host's hook wrappers live under the real HOME unless they
            # are patched here.  The doctor's layout rule reads them, so a test must never see the
            # machine it runs on.
            MAC_RUNTIME=self.home / "published",
            MAC_HOOKS_DIR=self.home / ".local/libexec/simple-tools-hooks",
        )
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def touch(self, rel: str, text: str = "x") -> None:
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_seat_needs_zulip_linear_and_fleetlink(self):
        names: dict[str, frozenset[str] | None] = {
            "/zulip": frozenset({"OWNER_ACCOUNT_ZULIP_KEY"}),
            "/linear": frozenset(),
            "/fleetlink": None,
        }
        # AFC-359:  the mock must honour `project`, so this test actually asserts
        # check_seat queries AI Fleet Coordinator (not Fleet-OPS) for /fleetlink.
        projects = {
            "/zulip": "fleet-ops",
            "/linear": "fleet-ops",
            "/fleetlink": "ai-fleet-coordinator",
        }

        def fake_names(folder, env, project="fleet-ops"):
            self.assertEqual(project, projects[folder], f"wrong Infisical project for {folder}")
            return names[folder]

        with mock.patch.object(doctor, "infisical_names", fake_names):
            report = doctor.Report()
            doctor.check_seat(report, "GROK-WEB", {}, False)
            self.assertEqual(report.rows[0]["status"], "FAIL")
            self.assertIn("zulip bot, linear app, fleetlink token", report.rows[0]["detail"])
            # AFC-359:  files in the retired credentials folder no longer count.
            self.touch(".secrets/Zulip/Grok-Web-zuliprc")
            report = doctor.Report()
            doctor.check_seat(report, "GROK-WEB", {}, False)
            self.assertIn("zulip bot", report.rows[0]["detail"])
            names["/zulip"] = frozenset(
                {"GROK_WEB_ZULIP_EMAIL", "GROK_WEB_ZULIP_KEY", "GROK_WEB_ZULIP_SITE"}
            )
            names["/linear"] = frozenset(
                {"GROK_WEB_LINEAR_CLIENT_ID", "GROK_WEB_LINEAR_CLIENT_SECRET"}
            )
            report = doctor.Report()
            doctor.check_seat(report, "GROK-WEB", {"FLEETLINK_TOKEN_GROK_WEB": "t"}, True)
            self.assertEqual(report.rows[0]["status"], "OK")
            names["/zulip"] = frozenset(
                {"GROK_BUILD_ZULIP_EMAIL", "GROK_BUILD_ZULIP_KEY", "GROK_BUILD_ZULIP_SITE"}
            )
            report = doctor.Report()
            doctor.check_seat(report, "GROK", {}, False)
            self.assertNotIn("zulip bot", report.rows[0]["detail"])
            names["/zulip"] = None
            report = doctor.Report()
            doctor.check_seat(report, "GROK", {}, False)
            self.assertEqual(report.rows[0]["status"], "WARN")

    def test_unreadable_fleetlink_token_names_warns_instead_of_missing(self):
        names: dict[str, frozenset[str] | None] = {
            "/zulip": frozenset(
                {"GROK_WEB_ZULIP_EMAIL", "GROK_WEB_ZULIP_KEY", "GROK_WEB_ZULIP_SITE"}
            ),
            "/linear": frozenset({"GROK_WEB_LINEAR_CLIENT_ID", "GROK_WEB_LINEAR_CLIENT_SECRET"}),
            "/fleetlink": None,
        }

        def fake_names(folder, env, project="fleet-ops"):
            return names[folder]

        with mock.patch.object(doctor, "infisical_names", fake_names):
            report = doctor.Report()
            doctor.check_seat(report, "GROK-WEB", {}, None)
            self.assertEqual(report.rows[0]["status"], "WARN")
            self.assertIn("fleetlink token names", report.rows[0]["detail"])
            self.assertNotIn("missing fleetlink", report.rows[0]["detail"])
            # An unreadable listing still reports a missing Zulip bot or Linear app.
            names["/zulip"] = frozenset()
            names["/linear"] = frozenset()
            report = doctor.Report()
            doctor.check_seat(report, "GROK-WEB", {}, None)
            self.assertEqual(report.rows[0]["status"], "FAIL")
            self.assertIn("missing zulip bot, linear app", report.rows[0]["detail"])
            self.assertIn("fleetlink token names", report.rows[0]["detail"])
            self.assertNotIn("missing zulip bot, linear app, fleetlink", report.rows[0]["detail"])

    def mcp_rows(self, fleetlink_tokens=frozenset(), readable=True):
        """Run check_mcp with a fixed FleetLink token reading for the two seats.

        The reading is passed in, the way run() does it, so the check never shells out to
        fleet-secrets and the suite stays hermetic.
        """
        tokens = {
            seat: (f"FLEETLINK_TOKEN_{seat}" in fleetlink_tokens) if readable else None
            for seat in ("CODEX", "CLAUDE")
        }
        report = doctor.Report()
        doctor.check_mcp(report, tokens)
        return {r["check"]: r for r in report.rows}

    def test_mcp_registrations(self):
        self.touch(
            ".codex/config.toml",
            "[mcp_servers.simple-chat]\ncommand = 'x'\n[mcp_servers.fleetlink]\nurl = 'y'\n",
        )
        self.touch(".claude.json", json.dumps({"mcpServers": {"simple-chat": {}}}))
        rows = self.mcp_rows({"FLEETLINK_TOKEN_CLAUDE"})
        self.assertEqual(rows["mcp:codex"]["status"], "OK")
        self.assertEqual(rows["mcp:claude"]["status"], "WARN")
        self.assertIn("missing fleetlink", rows["mcp:claude"]["detail"])

    def test_mcp_registrations_report_the_canonical_name_as_the_missing_one(self):
        self.touch(".codex/config.toml", "[mcp_servers.coolify]\ncommand = 'x'\n")
        self.touch(".claude.json", json.dumps({"mcpServers": {}}))
        rows = self.mcp_rows({"FLEETLINK_TOKEN_CLAUDE", "FLEETLINK_TOKEN_CODEX"})
        self.assertEqual(rows["mcp:codex"]["status"], "WARN")
        missing = rows["mcp:codex"]["detail"].split("missing ", 1)[1]
        self.assertEqual(
            {name.strip() for name in missing.split(",")}, {"simple-chat", "fleetlink"}
        )

    def test_an_unreadable_token_listing_is_reported_as_unknown(self):
        self.touch(".codex/config.toml", "[mcp_servers.simple-chat]\ncommand = 'x'\n")
        self.touch(".claude.json", json.dumps({"mcpServers": {"simple-chat": {}}}))
        rows = self.mcp_rows(readable=False)
        for seat in ("mcp:codex", "mcp:claude"):
            self.assertEqual(rows[seat]["status"], "WARN")
            self.assertIn("token names could not be read", rows[seat]["detail"])

    def test_mcp_requires_codex_and_claude_in_the_token_map(self):
        report = doctor.Report()
        doctor.check_mcp(report, {"CODEX": False})
        rows = {r["check"]: r for r in report.rows}
        self.assertEqual(rows["mcp:claude"]["status"], "FAIL")
        self.assertIn("missing CLAUDE", rows["mcp:claude"]["detail"])

    def test_a_seat_without_a_fleetlink_token_is_not_asked_to_register_it(self):
        self.touch(".codex/config.toml", "[mcp_servers.simple-chat]\ncommand = 'x'\n")
        self.touch(".claude.json", json.dumps({"mcpServers": {"simple-chat": {}}}))
        rows = self.mcp_rows()
        self.assertEqual(rows["mcp:codex"]["status"], "OK")
        self.assertEqual(rows["mcp:claude"]["status"], "OK")

    def test_a_seat_with_a_fleetlink_token_is_asked_to_register_it(self):
        self.touch(".codex/config.toml", "[mcp_servers.simple-chat]\ncommand = 'x'\n")
        self.touch(".claude.json", json.dumps({"mcpServers": {"simple-chat": {}}}))
        rows = self.mcp_rows({"FLEETLINK_TOKEN_CLAUDE"})
        self.assertEqual(rows["mcp:codex"]["status"], "OK")
        self.assertEqual(rows["mcp:claude"]["status"], "WARN")
        self.assertIn("missing fleetlink", rows["mcp:claude"]["detail"])

    def test_registered_env_reads_the_server_registration(self):
        self.touch(
            ".codex/config.toml",
            "[mcp_servers.simple-chat]\ncommand = 'x'\n"
            "[mcp_servers.simple-chat.env]\nLC_ALL = 'C.UTF-8'\n",
        )
        self.assertEqual(doctor.registered_env("CODEX", home=self.home), {"LC_ALL": "C.UTF-8"})

    def test_post_only_when_the_failing_set_changes(self):
        calls = []

        def runner(argv, **kw):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")

        report = doctor.Report()
        report.add("seat:CLAUDE", "FAIL", "missing fleetlink token")
        self.assertTrue(doctor.post_changes(report, runner))
        self.assertFalse(doctor.post_changes(report, runner))
        self.assertEqual(
            calls[0][:5],
            [sys.executable, str(HERE / "service_zulip.py"), "--service", "doctor", "post"],
        )
        self.assertIn("seat:CLAUDE: missing fleetlink token", calls[0][-1])
        self.assertTrue(doctor.post_changes(doctor.Report(), runner))
        self.assertIn("every check passes again", calls[1][-1])

    # AFC-461:  the owner asked (Oct 22) that an unchanged recurring status post be edited, not reposted.
    @staticmethod
    def chat_runner(calls, posted_ids=None, edit_code=0, edit_err="Invalid message(s)"):
        ids = iter(posted_ids or [])

        def runner(argv, **kw):
            calls.append(argv)
            if argv[4] == "post":
                out = json.dumps({"id": next(ids), "channel": "x", "topic": "y"}) + "\n"
                return subprocess.CompletedProcess(argv, 0, out, "")
            if argv[4] == "edit":
                return subprocess.CompletedProcess(
                    argv, edit_code, "", "" if edit_code == 0 else edit_err
                )
            raise AssertionError(argv)

        return runner

    @staticmethod
    def failing_report(*rows):
        report = doctor.Report()
        for check, detail in rows:
            report.add(check, "FAIL", detail)
        return report

    def state(self):
        return json.loads((self.home / "state.json").read_text())

    def test_first_post_stores_the_message_id(self):
        calls = []
        runner = self.chat_runner(calls, [4101])
        report = self.failing_report(("tool:gitleaks", "not installed"))
        self.assertTrue(doctor.post_changes(report, runner))
        self.assertEqual(calls[0][4], "post")
        self.assertNotIn("--as", calls[0])
        self.assertEqual(self.state()["message_id"], 4101)
        self.assertEqual(self.state()["checks"], ["tool:gitleaks"])

    def test_same_checks_with_changed_text_edit_the_stored_message(self):
        calls = []
        runner = self.chat_runner(calls, [4101])
        self.assertTrue(
            doctor.post_changes(self.failing_report(("tool:gh", "2.60.0, latest 2.61.0")), runner)
        )
        self.assertTrue(
            doctor.post_changes(self.failing_report(("tool:gh", "2.60.0, latest 2.62.0")), runner)
        )
        self.assertEqual([c[4] for c in calls], ["post", "edit"])
        self.assertEqual(calls[1][5:7], ["--id", "4101"])
        self.assertIn("tool:gh: 2.60.0, latest 2.62.0", calls[1][-1])
        self.assertEqual(self.state()["message_id"], 4101)
        self.assertEqual(self.state()["failing"], ["tool:gh: 2.60.0, latest 2.62.0"])
        # Nothing changed at all:  no edit and no post.
        self.assertFalse(
            doctor.post_changes(self.failing_report(("tool:gh", "2.60.0, latest 2.62.0")), runner)
        )
        self.assertEqual(len(calls), 2)

    def test_a_changed_set_of_checks_posts_a_new_message(self):
        calls = []
        runner = self.chat_runner(calls, [4101, 4102, 4103])
        doctor.post_changes(self.failing_report(("tool:gh", "behind")), runner)
        added = self.failing_report(("tool:gh", "behind"), ("tool:gitleaks", "not installed"))
        self.assertTrue(doctor.post_changes(added, runner))
        self.assertEqual([c[4] for c in calls], ["post", "post"])
        self.assertEqual(self.state()["message_id"], 4102)
        cleared = self.failing_report(("tool:gitleaks", "not installed"))
        self.assertTrue(doctor.post_changes(cleared, runner))
        self.assertEqual([c[4] for c in calls], ["post", "post", "post"])
        self.assertEqual(self.state()["message_id"], 4103)

    def test_a_failed_edit_falls_back_to_a_new_post(self):
        # Exit 5 is Zulip answering with an error (here the message is gone):  the edit was not applied.
        calls = []
        runner = self.chat_runner(calls, [4101, 4102], edit_code=5)
        doctor.post_changes(self.failing_report(("tool:gh", "behind by 1")), runner)
        self.assertTrue(
            doctor.post_changes(self.failing_report(("tool:gh", "behind by 2")), runner)
        )
        self.assertEqual([c[4] for c in calls], ["post", "edit", "post"])
        self.assertEqual(self.state()["message_id"], 4102)
        self.assertEqual(self.state()["failing"], ["tool:gh: behind by 2"])

    def test_an_edit_with_simple_chat_missing_falls_back_to_a_new_post(self):
        calls = []
        ids = iter([4102])

        def runner(argv, **kw):
            calls.append(argv)
            if argv[4] == "edit":
                raise FileNotFoundError(argv[0])
            return subprocess.CompletedProcess(argv, 0, json.dumps({"id": next(ids)}), "")

        (self.home / "state.json").write_text(
            json.dumps({"failing": ["tool:gh: a"], "checks": ["tool:gh"], "message_id": 4101})
        )
        self.assertTrue(doctor.post_changes(self.failing_report(("tool:gh", "b")), runner))
        self.assertEqual([c[4] for c in calls], ["edit", "post"])
        self.assertEqual(self.state()["message_id"], 4102)

    def test_an_edit_that_may_have_landed_posts_nothing_and_retries_next_run(self):
        # A timeout, a network error (exit 6), an internal error (exit 1) or a gateway status may
        # each have applied the edit, so a new post would repeat the same text in the topic.
        old = {"failing": ["tool:gh: a"], "checks": ["tool:gh"], "message_id": 4101}

        def timing_out(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 60)

        cases = [
            ("timeout", timing_out),
            ("network", self.chat_runner([], [9999], edit_code=6, edit_err="timed out")),
            ("internal", self.chat_runner([], [9999], edit_code=1, edit_err="internal error")),
            ("gateway", self.chat_runner([], [9999], edit_code=5, edit_err="HTTP 504")),
        ]
        for name, inner in cases:
            with self.subTest(name):
                calls = []

                def runner(argv, inner=inner, calls=calls, **kw):
                    calls.append(argv)
                    return inner(argv, **kw)

                (self.home / "state.json").write_text(json.dumps(old))
                self.assertFalse(doctor.post_changes(self.failing_report(("tool:gh", "b")), runner))
                self.assertEqual([c[4] for c in calls], ["edit"])
                self.assertEqual(self.state(), old)
                # The next run edits the same message again.
                retry = []
                self.assertTrue(
                    doctor.post_changes(
                        self.failing_report(("tool:gh", "b")), self.chat_runner(retry, [])
                    )
                )
                self.assertEqual([c[4] for c in retry], ["edit"])
                self.assertEqual(retry[0][5:7], ["--id", "4101"])
                self.assertEqual(self.state()["message_id"], 4101)

    def test_an_old_state_without_an_id_posts_as_before(self):
        calls = []
        runner = self.chat_runner(calls, [4101])
        (self.home / "state.json").write_text(json.dumps({"failing": ["tool:gh: behind by 1"]}))
        self.assertTrue(
            doctor.post_changes(self.failing_report(("tool:gh", "behind by 2")), runner)
        )
        self.assertEqual([c[4] for c in calls], ["post"])
        self.assertEqual(self.state()["message_id"], 4101)
        # An unchanged set against the old state is still silent.
        (self.home / "state.json").write_text(json.dumps({"failing": ["tool:gh: behind by 2"]}))
        self.assertFalse(
            doctor.post_changes(self.failing_report(("tool:gh", "behind by 2")), runner)
        )
        self.assertEqual(len(calls), 1)

    def test_a_post_without_json_output_keeps_no_id(self):
        calls = []

        def runner(argv, **kw):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "posted id 9 to #x\n", "")

        doctor.post_changes(self.failing_report(("tool:gh", "behind by 1")), runner)
        self.assertNotIn("message_id", self.state())
        doctor.post_changes(self.failing_report(("tool:gh", "behind by 2")), runner)
        self.assertEqual([c[4] for c in calls], ["post", "post"])

    def test_a_post_that_may_have_landed_is_not_posted_again(self):
        # Kody on PR 1467:  a post that timed out, or failed with a network or internal error, may
        # already be on Zulip.  Its set is remembered without an id, so the next run posts nothing.
        def timing_out(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 60)

        def exiting(code, err):
            return lambda argv, **kw: subprocess.CompletedProcess(argv, code, "", err)

        for name, runner in [
            ("timeout", timing_out),
            ("network", exiting(6, "timed out")),
            ("internal", exiting(1, "internal error")),
            ("gateway", exiting(5, "HTTP 502")),
        ]:
            with self.subTest(name):
                (self.home / "state.json").unlink(missing_ok=True)
                report = self.failing_report(("tool:gh", "behind by 1"))
                self.assertFalse(doctor.post_changes(report, runner))
                self.assertEqual(
                    self.state(), {"failing": ["tool:gh: behind by 1"], "checks": ["tool:gh"]}
                )
                calls = []
                self.assertFalse(doctor.post_changes(report, self.chat_runner(calls, [4101])))
                self.assertEqual(calls, [])
                # A later text change posts a new message, because there is no id to edit.
                self.assertTrue(
                    doctor.post_changes(
                        self.failing_report(("tool:gh", "behind by 2")),
                        self.chat_runner(calls, [4101]),
                    )
                )
                self.assertEqual([c[4] for c in calls], ["post"])

    def test_a_refused_or_impossible_post_is_tried_again_next_run(self):
        # Zulip refused it (exit 3), or simple-chat is missing:  nothing was posted, so nothing is
        # remembered and the next run posts.
        def missing(argv, **kw):
            raise FileNotFoundError(argv[0])

        refused = lambda argv, **kw: subprocess.CompletedProcess(argv, 3, "", "refused")
        for name, runner in [("refused", refused), ("missing", missing)]:
            with self.subTest(name):
                (self.home / "state.json").unlink(missing_ok=True)
                report = self.failing_report(("tool:gh", "behind by 1"))
                self.assertFalse(doctor.post_changes(report, runner))
                self.assertFalse((self.home / "state.json").exists())
                calls = []
                self.assertTrue(doctor.post_changes(report, self.chat_runner(calls, [4101])))
                self.assertEqual([c[4] for c in calls], ["post"])

    def test_posted_message_id_reads_only_a_positive_integer_id(self):
        self.assertEqual(doctor.posted_message_id('{"id": 7, "channel": "c"}\n'), 7)
        self.assertEqual(doctor.posted_message_id('noise\n{"id": 8}\n'), 8)
        # Kody on PR 1467:  a pretty-printed object over several lines.
        self.assertEqual(doctor.posted_message_id('{\n  "id": 9,\n  "channel": "c"\n}\n'), 9)
        self.assertIsNone(doctor.posted_message_id('{"id": "7"}'))
        self.assertIsNone(doctor.posted_message_id('{"id": true}'))
        self.assertIsNone(doctor.posted_message_id("posted id 7"))
        self.assertIsNone(doctor.posted_message_id(None))

    def test_runtime_reads_the_live_release_not_the_stale_receipt(self):
        self.touch("rt/status.json", json.dumps({"source_commit": "b" * 40, "status": "activated"}))
        self.touch("rt/current/release.json", json.dumps({"source_commit": "a" * 40}))
        self.touch("rt/paused", "paused by operator")

        def runner(argv, **kw):
            if "ls-remote" in argv or "rev-parse" in argv:
                return subprocess.CompletedProcess(argv, 0, "b" * 40 + "\trefs/heads/main", "")
            if "diff" in argv:
                return subprocess.CompletedProcess(
                    argv, 0, "scripts/simple_tools/mcp/eavesdropper-tools.json", ""
                )
            return subprocess.CompletedProcess(argv, 1, "", "")

        with mock.patch.object(doctor, "find_repo", return_value=self.home):
            report = doctor.Report()
            doctor.check_runtime(report, True, runner)
        rows = {r["check"]: r for r in report.rows}
        self.assertEqual(rows["runtime:updates"]["status"], "WARN")
        self.assertIn("aaaaaaa", rows["runtime"]["detail"])

    def test_runtime_ok_when_no_shipped_file_changed(self):
        self.touch("rt/status.json", json.dumps({"source_commit": "a" * 40, "status": "activated"}))

        def runner(argv, **kw):
            if "ls-remote" in argv or "rev-parse" in argv:
                return subprocess.CompletedProcess(argv, 0, "b" * 40 + "\trefs/heads/main", "")
            if "diff" in argv:
                return subprocess.CompletedProcess(argv, 0, "", "")
            return subprocess.CompletedProcess(argv, 1, "", "")

        with mock.patch.object(doctor, "find_repo", return_value=self.home):
            report = doctor.Report()
            doctor.check_runtime(report, True, runner)
            self.assertEqual(report.rows[0]["status"], "OK")

            def changed(argv, **kw):
                if "diff" in argv:
                    return subprocess.CompletedProcess(
                        argv, 0, "scripts/simple_tools/cli.py\nscripts/linear-board/board", ""
                    )
                return runner(argv, **kw)

            report = doctor.Report()
            doctor.check_runtime(report, True, changed)
            self.assertEqual(report.rows[0]["status"], "FAIL")
            self.assertIn("2 shipped files changed", report.rows[0]["detail"])

    def test_runtime_ignores_tests_and_docs_under_shipped_folders(self):
        self.touch("rt/status.json", json.dumps({"source_commit": "a" * 40, "status": "activated"}))

        def runner(argv, **kw):
            if "diff" in argv:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    "scripts/simple_tools/tests/test_x.py\nscripts/linear-board/README.md",
                    "",
                )
            return subprocess.CompletedProcess(argv, 0, "b" * 40 + "\trefs/heads/main", "")

        with mock.patch.object(doctor, "find_repo", return_value=self.home):
            report = doctor.Report()
            doctor.check_runtime(report, True, runner)
            self.assertEqual(report.rows[0]["status"], "OK")

    def test_runtime_warns_when_the_diff_itself_fails(self):
        self.touch("rt/status.json", json.dumps({"source_commit": "a" * 40, "status": "activated"}))

        def runner(argv, **kw):
            if "diff" in argv:
                return subprocess.CompletedProcess(argv, 128, "", "bad object")
            return subprocess.CompletedProcess(argv, 0, "b" * 40 + "\trefs/heads/main", "")

        with mock.patch.object(doctor, "find_repo", return_value=self.home):
            report = doctor.Report()
            doctor.check_runtime(report, True, runner)
            self.assertEqual(report.rows[0]["status"], "WARN")

    def test_runtime_asks_github_when_there_is_no_checkout(self):
        self.touch("rt/status.json", json.dumps({"source_commit": "a" * 40, "status": "activated"}))

        def runner(argv, **kw):
            return subprocess.CompletedProcess(argv, 0, "a" * 40 + "\trefs/heads/main", "")

        with mock.patch.object(doctor, "find_repo", return_value=None):
            report = doctor.Report()
            doctor.check_runtime(report, True, runner)
            self.assertEqual(report.rows[0]["status"], "OK")

    def test_shipped_files_equal_the_receiver_allowlist(self):
        # The doctor's drift test must not disagree with what the receiver ships (AFC-331).
        rel = importlib.util.spec_from_file_location("release", HERE / "fleet-cli-release.py")
        receiver = importlib.util.module_from_spec(rel)
        rel.loader.exec_module(receiver)
        shipped = receiver.EXACT - receiver.REPO_ONLY
        self.assertEqual(doctor.SHIPPED_EXACT, shipped)
        self.assertEqual(doctor.SHIPPED_REPO_ONLY, receiver.REPO_ONLY)
        doctor._RELEASE_POLICY.clear()
        doctor._RELEASE_POLICY.append(receiver)
        try:
            for path in shipped:
                self.assertTrue(doctor.is_shipped(path), path)
                self.assertTrue(any(path == p or path.startswith(p) for p in doctor.SHIPPED), path)
            for path in receiver.REPO_ONLY:
                self.assertFalse(doctor.is_shipped(path), path)
            for path in (
                "scripts/fleet_rag/eval.py",
                "scripts/fleet_lanes/tests/test_lane.py",
                "scripts/fleet_rag/tests/x.py",
            ):
                self.assertFalse(doctor.is_shipped(path), path)
        finally:
            doctor._RELEASE_POLICY.clear()

    def test_the_same_seven_tools_on_both_hosts(self):
        self.assertEqual(
            doctor.FLEET_TOOLS,
            (
                "simple-chat",
                "simple-notes",
                "simple-board",
                "recall",
                "lane",
                "fleet-mode",
                "platform-letter",
            ),
        )
        self.assertTrue(set(doctor.FLEET_TOOLS) <= set(doctor.COMMANDS))
        # AFC-564: the Mac links platform-letter only when install.sh is rerun, and the server hooks depend on it, so
        # both hosts check it.
        self.assertIn(("platform-letter", "platform-letter"), doctor.MAC_SIMPLE_TOOLS)
        self.assertEqual(doctor.SERVER_WRAPPERS["platform-letter"], "scripts/platform-letter")

    def test_commands_accept_the_macs_apps_folder_but_not_a_missing_tool(self):
        apps = self.home / "apps"
        apps.mkdir()
        (apps / "lane").write_text("#!/bin/sh\n")
        (apps / "lane").chmod(0o755)
        (apps / "fleet-mode").write_text("#!/bin/sh\n")  # not executable
        with (
            mock.patch.object(doctor, "COMMAND_FALLBACK_DIRS", (apps,)),
            mock.patch.object(doctor.shutil, "which", return_value=None),
        ):
            report = doctor.Report()
            doctor.check_commands(report)
        rows = {r["check"]: r for r in report.rows}
        self.assertEqual(rows["command:lane"]["status"], "OK")
        self.assertIn("not on PATH", rows["command:lane"]["detail"])
        self.assertEqual(rows["command:fleet-mode"]["status"], "FAIL")
        self.assertEqual(rows["command:recall"]["status"], "FAIL")

    def test_tool_files_must_ship_with_the_release(self):
        for rel in doctor.TOOL_FILES[:-1]:
            self.touch(f"rt/current/{rel}")
        report = doctor.Report()
        doctor.check_tool_files(report)
        rows = {r["check"]: r["status"] for r in report.rows}
        self.assertEqual(rows["tool-file:scripts/recall"], "OK")
        self.assertEqual(rows["tool-file:docs/FLEET-MODE.md"], "FAIL")

    def test_partial_release_without_recall_presentation_is_missing(self):
        helper = "scripts/fleet_rag/recall_presentation.py"
        self.assertIn(helper, doctor.TOOL_FILES)
        for rel in doctor.TOOL_FILES:
            if rel != helper:
                self.touch(f"rt/current/{rel}")
        report = doctor.Report()
        doctor.check_tool_files(report)
        row = report.row(f"tool-file:{helper}")
        self.assertEqual(row["status"], "FAIL")
        self.assertEqual(row["state"], "missing")
        self.assertEqual(report.row("tool-file:scripts/recall")["status"], "OK")

    def test_fleet_mode_doc_warns_when_the_mac_copy_differs(self):
        doc = self.home / "apps/FLEET-MODE.md"
        with (
            mock.patch.object(doctor, "MAC_FLEET_MODE_DOC", doc),
            mock.patch.object(doctor, "MAC_RUNTIME", self.home / "published"),
        ):
            report = doctor.Report()
            doctor.check_fleet_mode_doc(report)
            self.assertEqual(report.rows, [])  # no Mac copy (the server):  nothing to compare
            self.touch("apps/FLEET-MODE.md", "mac\n")
            self.touch("published/docs/FLEET-MODE.md", "repo\n")
            doctor.check_fleet_mode_doc(report)
            self.assertEqual(report.rows[-1]["status"], "WARN")
            self.assertIn("differs", report.rows[-1]["detail"])
            self.touch("apps/FLEET-MODE.md", "repo\n")
            doctor.check_fleet_mode_doc(report)
            self.assertEqual(report.rows[-1]["status"], "OK")

    def test_elapsed_minutes_do_not_repost_a_standing_failure(self):
        # Sentry 4339724488:  a timer row's "last fired N minutes ago" ticks every run.
        calls = []

        def runner(argv, **kw):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")

        def report_at(minutes):
            report = doctor.Report()
            report.add(
                "updater:fleet-cli-git-update.timer",
                "FAIL",
                f"fleet-cli-git-update.timer last fired {minutes} minutes ago",
            )
            return report

        self.assertTrue(doctor.post_changes(report_at(80), runner))
        self.assertFalse(doctor.post_changes(report_at(140), runner))
        self.assertEqual(len(calls), 1)
        report = report_at(200)
        report.add("tool:gitleaks", "FAIL", "not installed;  required on the server")
        self.assertTrue(doctor.post_changes(report, runner))  # a real change still posts

    def test_post_survives_a_missing_simple_tools(self):
        def runner(argv, **kw):
            raise FileNotFoundError("simple-chat")

        report = doctor.Report()
        report.add("seat:CLAUDE", "FAIL", "x")
        self.assertFalse(doctor.post_changes(report, runner))

    def test_codex_toml_quoted_and_subtables(self):
        names = doctor.codex_mcp_names(
            '[mcp_servers."simple-chat"]\ncommand = "x"\n[mcp_servers.fleetlink.env]\nA = "b"\n'
        )
        self.assertEqual(sorted(names), ["fleetlink", "simple-chat"])


class ShippedListTests(unittest.TestCase):
    def test_the_fallback_list_is_the_release_exact_list(self):
        rspec = importlib.util.spec_from_file_location(
            "release_for_doctor", HERE / "fleet-cli-release.py"
        )
        release = importlib.util.module_from_spec(rspec)
        rspec.loader.exec_module(release)
        shipped = release.EXACT - release.REPO_ONLY
        self.assertEqual(doctor.SHIPPED_EXACT, shipped)
        self.assertEqual(doctor.SHIPPED_REPO_ONLY, release.REPO_ONLY)
        doctor._RELEASE_POLICY.clear()
        doctor._RELEASE_POLICY.append(release)
        try:
            for path in shipped:
                self.assertTrue(doctor.is_shipped(path), path)
            for path in release.REPO_ONLY:
                self.assertFalse(doctor.is_shipped(path), path)
        finally:
            doctor._RELEASE_POLICY.clear()
        # The no-checkout fallback must exclude the same repo-only paths.
        doctor._RELEASE_POLICY.append(None)
        try:
            for path in shipped:
                self.assertTrue(doctor.is_shipped(path), path)
            for path in release.REPO_ONLY:
                self.assertFalse(doctor.is_shipped(path), path)
        finally:
            doctor._RELEASE_POLICY.clear()

    def test_the_fallback_repo_only_list_is_the_release_list(self):
        rspec = importlib.util.spec_from_file_location(
            "release_for_doctor_repo_only", HERE / "fleet-cli-release.py"
        )
        release = importlib.util.module_from_spec(rspec)
        rspec.loader.exec_module(release)
        self.assertEqual(doctor.SHIPPED_REPO_ONLY, release.REPO_ONLY)
        # With no checkout the fallback must agree with the release:  a repo-only module is not drift.
        with mock.patch.object(doctor, "release_policy", return_value=None):
            for path in release.REPO_ONLY:
                self.assertFalse(doctor.is_shipped(path), path)
            self.assertTrue(doctor.is_shipped("scripts/simple_tools/notes_cli.py"))


class McpStartupTests(unittest.TestCase):
    def test_a_release_that_cannot_list_its_tools_fails(self):
        def broken(argv, **kw):
            return subprocess.CompletedProcess(
                argv,
                1,
                b"",
                b"simple-chat: internal error: FileNotFoundError: eavesdropper-tools.json\n",
            )

        def working(argv, **kw):
            reply = {
                "jsonrpc": "2.0",
                "id": 2,
                "result": {"tools": [{"name": "whoami"}, {"name": "post"}]},
            }
            return subprocess.CompletedProcess(argv, 0, json.dumps(reply).encode() + b"\n", b"")

        with mock.patch.object(doctor.shutil, "which", return_value="/usr/bin/simple-chat"):
            report = doctor.Report()
            doctor.check_mcp_startup(report, "CLAUDE", broken)
            self.assertEqual(report.rows[0]["status"], "FAIL")
            self.assertIn("FileNotFoundError", report.rows[0]["detail"])
            report = doctor.Report()
            doctor.check_mcp_startup(report, "CLAUDE", working)
            self.assertEqual(
                (report.rows[0]["status"], report.rows[0]["detail"]),
                ("OK", "simple-chat mcp serves 2 tools"),
            )


class RegisteredEnvTests(unittest.TestCase):
    def test_the_probe_reads_each_clients_registered_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".claude.json").write_text(
                json.dumps({"mcpServers": {"simple-chat": {"env": {"ZULIP_RC": "/c"}}}})
            )
            (home / ".codex").mkdir()
            (home / ".codex/config.toml").write_text(
                '[mcp_servers.simple-chat]\ncommand = "x"\n\n[mcp_servers.simple-chat.env]\nZULIP_RC = "/x"\n'
            )
            self.assertEqual(doctor.registered_env("CLAUDE", home), {})
            self.assertEqual(doctor.registered_env("CODEX", home), {})
            self.assertEqual(doctor.registered_env("CURSOR", home), {})
            self.assertEqual(doctor.registered_env("CLAUDE", home / "missing"), {})
            for bad in (
                [],
                {"mcpServers": []},
                {"mcpServers": {"simple-chat": "x"}},
                {"mcpServers": {"simple-chat": {"env": "x"}}},
            ):
                (home / ".claude.json").write_text(json.dumps(bad))
                with self.assertRaises(doctor.ClientConfigError):
                    doctor.registered_env("CLAUDE", home)

    def test_codex_config_without_tomllib_falls_back_to_table_headers(self):
        # Python < 3.11 has no tomllib:  names come from the headers, env is never read, nothing fails.
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".codex").mkdir()
            (home / ".codex/config.toml").write_text(
                '[mcp_servers.simple-chat]\ncommand = "x"\n\n[mcp_servers.simple-chat.env]\nLANG = "C"\n\n'
                '[mcp_servers."fleetlink"]\ncommand = "y"\n'
            )
            with mock.patch.dict(sys.modules, {"tomllib": None}):
                self.assertEqual(
                    sorted(doctor.client_servers("CODEX", home)), ["fleetlink", "simple-chat"]
                )
                self.assertEqual(doctor.registered_env("CODEX", home), {})
                report = doctor.Report()
                with mock.patch.object(doctor, "HOME", home):
                    doctor.check_mcp(report, {"CODEX": False, "CLAUDE": False})
        codex = [row for row in report.rows if row["check"] == "mcp:codex"]
        self.assertEqual(codex[0]["status"], "OK")

    def test_client_secrets_and_lookup_redirects_are_never_forwarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".claude.json").write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "simple-chat": {
                                "env": {
                                    "INFISICAL_TOKEN": "synthetic-file-token",
                                    "ZULIP_KEY": "synthetic-key",
                                    "ZULIP_RC": "/synthetic/alternate",
                                    "AGENT_SEAT": "OTHER",
                                    "LANG": "C",
                                }
                            }
                        }
                    }
                )
            )
            self.assertEqual(doctor.registered_env("CLAUDE", home), {"LANG": "C"})

    def test_malformed_source_fails_without_starting_probe_or_leaking_contents(self):
        runner = mock.Mock()
        with (
            mock.patch.object(
                doctor,
                "registered_env",
                side_effect=doctor.ClientConfigError("Claude client JSON unavailable or malformed"),
            ),
            mock.patch.object(doctor.shutil, "which", return_value="simple-chat"),
        ):
            report = doctor.Report()
            doctor.check_mcp_startup(report, "CLAUDE", runner)
        runner.assert_not_called()
        self.assertEqual(report.rows[0]["status"], "FAIL")
        self.assertIn("Claude client JSON", report.rows[0]["detail"])

    def test_the_probe_passes_the_registered_env(self):
        seen = {}

        def runner(argv, **kw):
            seen.update(kw.get("env") or {})
            return subprocess.CompletedProcess(argv, 1, b"", b"x\n")

        with (
            mock.patch.object(doctor, "registered_env", return_value={"LANG": "file-locale"}),
            mock.patch.object(doctor.shutil, "which", return_value="/usr/bin/simple-chat"),
            mock.patch.dict(
                os.environ, {"LANG": "process-locale", "INFISICAL_TOKEN": "synthetic-process-token"}
            ),
        ):
            doctor.check_mcp_startup(doctor.Report(), "CLAUDE", runner)
        self.assertEqual(seen.get("LANG"), "process-locale")
        self.assertEqual(seen.get("INFISICAL_TOKEN"), "synthetic-process-token")


# --- AFC-461:  per-host install and currency -----------------------------------------------------

TIP = "c" * 40
OLD = "a" * 40


def fake_runner(rules, calls=None):
    """A subprocess.run stand-in:  the first rule whose words all appear in argv answers.  An answer is
    (returncode, stdout[, stderr]) or an exception to raise."""

    def runner(argv, **kw):
        if calls is not None:
            calls.append(list(argv))
        for words, answer in rules:
            if all(w in argv for w in words):
                if isinstance(answer, BaseException):
                    raise answer
                err = answer[2] if len(answer) > 2 else ""
                return subprocess.CompletedProcess(argv, answer[0], answer[1], err)
        return subprocess.CompletedProcess(argv, 1, "", "no rule")

    return runner


class HomeCase(unittest.TestCase):
    """A temporary HOME with the doctor's paths pointed into it.  PATH is emptied so the registry
    finds only the fake tools in HOME/bin;  a case that runs real git keeps it."""

    BLANK_PATH = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.rt_dir = self.home / "apps/lanes/_managed/fleet/simple-tools-runtime"
        self.patch = mock.patch.multiple(
            doctor,
            HOME=self.home,
            RUNTIME=self.home / ".local/share/fleet-cli",
            STATE=self.home / "state.json",
            MAC_RUNTIME=self.rt_dir,
            MAC_FLEET_MODE_DOC=self.home / "apps/FLEET-MODE.md",
            COMMAND_FALLBACK_DIRS=(self.home / "apps",),
            TOOL_PATH_DIRS=(str(self.home / "bin"),),
        )
        self.patch.start()
        self.env = mock.patch.dict(os.environ, {"PATH": ""} if self.BLANK_PATH else {})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.patch.stop()
        self.tmp.cleanup()

    def touch(self, rel, text="x", mode=None):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if mode is not None:
            path.chmod(mode)
        return path


# --- AFC-1011:  one harmless real call per tool family ---------------------------------------------

STDIO, HOSTED = doctor.ROUTE_STDIO, doctor.ROUTE_HOSTED
FAMILIES = [family for family, *_ in doctor.FAMILY_PROBES]
TOOLS_ROW = "probe:CLAUDE:tools"


def tool_error(code, **extra):
    """A tool error the way the fleet's servers write it (mcp/tools.py error_result)."""
    obj = {"code": code, "message": "synthetic message", "retryable": False}
    obj.update(extra)
    return {
        "content": [{"type": "text", "text": json.dumps(obj)}],
        "isError": True,
        "_meta": {doctor.TOOL_ERROR_META: obj},
    }


def text_only_error(code, **extra):
    """The same tool error written only as JSON text, with no `_meta` envelope."""
    obj = {"code": code, "message": "synthetic message", "retryable": False}
    obj.update(extra)
    return {"content": [{"type": "text", "text": json.dumps(obj)}], "isError": True}


def launcher_refusal(cause):
    """What the assigned adapter's launcher answers every request when it refuses to start."""
    return {
        "error": {
            "code": doctor.LAUNCHER_REFUSAL,
            "message": "The claude simple-tools launcher refused to start.  No request reached the hosted server.",
            "data": {"cause": cause, "seat": "CLAUDE"},
        }
    }


def reply(request_id, result):
    return json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}).encode() + b"\n"


class SeatServers:
    """A subprocess.run stand-in for the two servers a seat's probe starts.

    It speaks the probe's own stdio JSON-RPC.  `initialize` is answered;  `tools/list` answers
    `listed[route]` tools (None:  no reply;  an error object:  that error);  and each tools/call
    answers what `answers` holds for its tool name:  a result object, an error object, "silent" (no
    reply) or (code, message), a JSON-RPC error.  `ends[route]` is how that route's server ends,
    (exit code, stderr).  A route in `dead` exits before it serves anything.  `timeouts` maps a
    route to the stdout that arrived before it timed out.  Nothing here reaches a network, a
    credential or a real seat.

    Each start records its route, argv, payload and timeout, and of the environment only a summary:
    which seat hints it held, and its LANG and PATH.  Never the environment itself:  that is the
    real process's, and an assertion that printed it would print whatever credential it carries.
    """

    def __init__(self, listed=None, answers=None, ends=None, dead=(), timeouts=None):
        self.listed = {STDIO: 278, HOSTED: 245}
        self.listed.update(listed or {})
        self.answers = answers or {}
        self.ends = {STDIO: (0, b""), HOSTED: (0, b"")}
        self.ends.update(ends or {})
        self.dead = set(dead)
        self.timeouts = timeouts or {}
        self.lock = threading.Lock()
        self.starts = []  # (route, argv, payload, env summary, timeout), in the order started

    @staticmethod
    def route(argv):
        return STDIO if "mcp" in argv else HOSTED

    @staticmethod
    def summary(env):
        """What a test may safely print about an environment."""
        return {
            "hints": sorted(name for name in doctor.SEAT_HINTS if name in env),
            "LANG": env.get("LANG"),
            "PATH": env.get("PATH"),
        }

    def __call__(self, argv, **kw):
        route = self.route(argv)
        with self.lock:
            self.starts.append(
                (
                    route,
                    list(argv),
                    kw.get("input"),
                    self.summary(kw.get("env") or {}),
                    kw.get("timeout"),
                )
            )
        exit_code, stderr = self.ends[route]
        if route in self.dead:
            return subprocess.CompletedProcess(argv, exit_code, b"", stderr)
        out = []
        for line in kw["input"].splitlines():
            message = json.loads(line)
            if "id" not in message:
                continue  # notifications/initialized
            method = message.get("method")
            if method == "tools/list":
                count = self.listed[route]
                if count is None:
                    continue
                if isinstance(count, dict):  # a launcher that refuses answers even tools/list so
                    out.append({"jsonrpc": "2.0", "id": message["id"], **count})
                    continue
                answer = {"tools": [{"name": "tool-%d" % i} for i in range(count)]}
            elif method == "tools/call":
                answer = self.answers.get(
                    message["params"]["name"], {"content": [{"type": "text", "text": "ok"}]}
                )
                if answer == "silent":
                    continue
                if isinstance(answer, tuple):
                    out.append(
                        {
                            "jsonrpc": "2.0",
                            "id": message["id"],
                            "error": {"code": answer[0], "message": answer[1]},
                        }
                    )
                    continue
                if "error" in answer:
                    out.append({"jsonrpc": "2.0", "id": message["id"], **answer})
                    continue
            else:  # initialize
                answer = {"protocolVersion": "2025-06-18", "capabilities": {}}
            out.append({"jsonrpc": "2.0", "id": message["id"], "result": answer})
        stdout = b"".join(json.dumps(item).encode() + b"\n" for item in out)
        if route in self.timeouts:
            raise subprocess.TimeoutExpired(
                argv, kw.get("timeout"), output=self.timeouts[route], stderr=stderr
            )
        return subprocess.CompletedProcess(argv, exit_code, stdout, stderr)


class FamilyProbeTests(HomeCase):
    """--probe-families against scripted servers:  no network, no credential, no real seat."""

    def setUp(self):
        super().setUp()
        self.adapter = self.touch(".local/libexec/claude-simple-tools", "#!/bin/sh\n", mode=0o700)
        which = mock.patch.object(doctor.shutil, "which", return_value="/usr/bin/simple-chat")
        which.start()
        self.addCleanup(which.stop)

    def rows(self, servers, seats=("CLAUDE",), **kw):
        report = doctor.Report()
        doctor.check_families(report, list(seats), servers, **kw)
        return {row["check"]: row for row in report.rows}, report

    def start(self, servers, route):
        """The one start on `route`:  (argv, payload, env, timeout)."""
        starts = [start[1:] for start in servers.starts if start[0] == route]
        self.assertEqual(len(starts), 1, starts)
        return starts[0]

    @staticmethod
    def calls(payload):
        """[(id, tool, arguments)] of the tools/call lines in a payload."""
        sent = []
        for line in payload.splitlines():
            message = json.loads(line)
            if message.get("method") == "tools/call":
                params = message["params"]
                sent.append((message["id"], params["name"], params["arguments"]))
        return sent

    def no_adapter(self):
        """The seat has no assigned hosted adapter, so the stdio server is its route."""
        self.adapter.unlink()

    def test_the_probe_only_ever_makes_these_seven_reads(self):
        # A guard on the table itself:  seven reads, each with no argument but a limit or the probe's
        # own pull request, so nothing added here can post, write or wake.
        self.assertEqual(
            [(tool, arguments) for _, tool, arguments in doctor.FAMILY_PROBES],
            [
                ("whoami", {}),
                ("linear_whoami", {}),
                ("notes_list", {"limit": 1}),
                ("recall_stats", {}),
                ("fleetlink_whoami", {}),
                ("eavesdropper_status", {}),
                ("gr_wf_pr_get", {"repo": "Simple-With-Us/AI-Fleet-Coordinator", "number": 3111}),
            ],
        )
        self.assertEqual(doctor.HOSTED_ONLY, frozenset({"gr_wf_pr_get"}))

    def test_a_seat_with_an_adapter_sends_all_seven_families_through_the_adapter(self):
        # The adapter is the seat's bearer route, and the route to check:  one process, seven calls.
        servers = SeatServers(
            answers={"whoami": {"content": [], "structuredContent": {"seat": "CLAUDE"}}}
        )
        rows, report = self.rows(servers)
        self.assertEqual(
            [row["check"] for row in report.rows],
            [TOOLS_ROW, *("probe:CLAUDE:" + family for family in FAMILIES)],
        )
        for row in report.rows:
            self.assertEqual(
                (row["status"], row["state"], row["probe"]), ("OK", "current", "ok"), row
            )
            self.assertEqual((row["category"], row["seat"]), ("fleet-tool", "CLAUDE"))
            self.assertEqual(row["reason"], row["detail"])
        self.assertFalse(report.failed)
        self.assertEqual([start[0] for start in servers.starts], [HOSTED])  # once, never the stdio
        argv, payload, env, timeout = self.start(servers, HOSTED)
        self.assertEqual(argv, [str(self.adapter)])
        self.assertEqual(timeout, doctor.FAMILY_HOSTED_TIMEOUT)
        self.assertTrue(
            payload.startswith(doctor.MCP_PROBE)
        )  # its handshake and tools/list, as they are
        self.assertEqual(
            self.calls(payload),
            [
                (doctor.PROBE_FIRST_ID + index, tool, {**arguments, "identity": "CLAUDE"})
                for index, (_, tool, arguments) in enumerate(doctor.FAMILY_PROBES)
            ],
        )
        zulip = rows["probe:CLAUDE:zulip"]
        self.assertEqual(zulip["detail"], "ok: answered as CLAUDE")
        self.assertIsNone(zulip["code"])
        self.assertEqual(rows["probe:CLAUDE:linear"]["detail"], "ok: answered")
        tools = rows[TOOLS_ROW]
        self.assertEqual(tools["detail"], "ok: tools/list the assigned hosted adapter: 245 tools")
        self.assertEqual((tools["stdioTools"], tools["hostedTools"]), (None, 245))
        for family in FAMILIES:
            row = rows["probe:CLAUDE:" + family]
            self.assertEqual((row["route"], row["toolsListed"]), (HOSTED, 245), family)
        # simple-chat need not even be installed for a seat that has an adapter.
        servers = SeatServers()
        with mock.patch.object(doctor.shutil, "which", return_value=None):
            rows, report = self.rows(servers)
        self.assertEqual([start[0] for start in servers.starts], [HOSTED])
        self.assertFalse(report.failed)

    def test_a_seat_with_no_adapter_gets_git_as_dispatch_and_the_other_six_through_stdio(self):
        self.no_adapter()
        servers = SeatServers()
        rows, report = self.rows(servers)
        self.assertEqual([start[0] for start in servers.starts], [STDIO])  # the stdio server, once
        argv, payload, env, timeout = self.start(servers, STDIO)
        self.assertEqual(argv, ["simple-chat", "mcp", "--default-seat=CLAUDE"])
        self.assertEqual(timeout, doctor.FAMILY_STDIO_TIMEOUT)
        self.assertTrue(
            payload.startswith(doctor.MCP_PROBE)
        )  # started as check_mcp_startup starts it
        self.assertEqual(
            self.calls(payload),
            [
                (doctor.PROBE_FIRST_ID + index, tool, {**arguments, "identity": "CLAUDE"})
                for index, (_, tool, arguments) in enumerate(doctor.FAMILY_PROBES)
                if tool not in doctor.HOSTED_ONLY
            ],
        )
        git = rows["probe:CLAUDE:git"]
        self.assertEqual(
            (git["probe"], git["code"], git["status"], git["state"]),
            ("dispatch", "no_route", "FAIL", "missing"),
        )
        self.assertEqual(
            git["detail"],
            "dispatch: no_route;  no assigned hosted adapter at ~/.local/libexec/claude-simple-tools on this host",
        )
        self.assertEqual((git["route"], git["toolsListed"]), (None, None))
        for family in FAMILIES[:6]:
            row = rows["probe:CLAUDE:" + family]
            self.assertEqual(
                (row["probe"], row["status"], row["state"], row["route"], row["toolsListed"]),
                ("ok", "OK", "current", STDIO, 278),
                family,
            )
        tools = rows[TOOLS_ROW]
        self.assertEqual(
            (tools["probe"], tools["detail"]), ("ok", "ok: tools/list simple-chat mcp: 278 tools")
        )
        self.assertEqual((tools["stdioTools"], tools["hostedTools"]), (278, None))
        self.assertTrue(report.failed)  # the seat has no route for the Git relay
        # The moment the seat has an adapter, every call goes through it instead.
        self.touch(".local/libexec/claude-simple-tools", "#!/bin/sh\n", mode=0o700)
        servers = SeatServers()
        rows, report = self.rows(servers)
        self.assertEqual([start[0] for start in servers.starts], [HOSTED])
        self.assertEqual(len(self.calls(servers.starts[0][2])), 7)
        self.assertFalse(report.failed)

    def test_scheduled_probe_reads_only_enrollment_and_runs_only_approved_adapters(self):
        self.touch(".local/libexec/codex-simple-tools", "#!/bin/sh\n", mode=0o700)
        name = doctor.PROBE_ENROLLMENT_KNOB
        read = mock.Mock(return_value={name: "CLAUDE,CLAUDE"})
        servers = SeatServers(answers={"eavesdropper_status": tool_error("not_configured")})
        report = doctor.Report()
        with (
            mock.patch.object(source, "fetch_named", read),
            mock.patch.dict(os.environ, {"FLEET_KNOBS_INFISICAL_TOKEN": "fixture-only"}),
        ):
            seats = doctor.read_probe_enrollment(report)
            self.assertNotIn("FLEET_KNOBS_INFISICAL_TOKEN", os.environ)
            doctor.check_families(report, seats, servers, assigned_only=True)
        read.assert_called_once()
        self.assertEqual(list(read.call_args.args[0]), [name])
        self.assertEqual(read.call_args.kwargs["project_id"], source.PROJECT_ID)
        self.assertEqual(read.call_args.kwargs["path"], "/fleet-tools-doctor")
        self.assertEqual([start[0] for start in servers.starts], [HOSTED])
        argv, payload, env, _ = self.start(servers, HOSTED)
        self.assertEqual(argv, [str(self.adapter)])
        self.assertEqual({args["identity"] for _, _, args in self.calls(payload)}, {"CLAUDE"})
        self.assertNotIn("FLEET_KNOBS_INFISICAL_TOKEN", env)
        row = next(row for row in report.rows if row["check"] == "probe:CLAUDE:eavesdropper")
        self.assertEqual((row["code"], row["status"]), ("not_configured", "FAIL"))

    def test_scheduled_probe_never_falls_back_when_adapter_is_missing_or_writable(self):
        for mode, code in ((0o770, "adapter_custody"), (None, "no_route")):
            with self.subTest(code=code):
                if mode is None:
                    self.no_adapter()
                else:
                    self.adapter.chmod(mode)
                servers = SeatServers()
                rows, report = self.rows(servers, assigned_only=True)
                self.assertEqual(servers.starts, [])
                self.assertTrue(report.failed)
                self.assertEqual(rows["probe:CLAUDE:zulip"]["code"], code)

    def test_scheduled_enrollment_refuses_unavailable_or_invalid_values(self):
        name = doctor.PROBE_ENROLLMENT_KNOB
        for answer, expected, code in (
            (source.FetchFailed("timeout"), "FAIL", "enrollment_unavailable"),
            ({name: '["CLAUDE"'}, "FAIL", "enrollment_invalid"),
            ({name: "CLAUDE,../CODEX"}, "FAIL", "enrollment_invalid"),
            ({name: "[]"}, "OK", "no_enrollment"),
            ({}, "OK", "no_enrollment"),
        ):
            with self.subTest(value=answer, expected=expected):
                report = doctor.Report()
                read = mock.Mock(side_effect=[answer])
                with (
                    mock.patch.object(source, "fetch_named", read),
                    mock.patch.dict(os.environ, {doctor.PROBE_ENROLLMENT_TOKEN: "fixture-only"}),
                ):
                    self.assertEqual(doctor.read_probe_enrollment(report), ())
                    self.assertNotIn(doctor.PROBE_ENROLLMENT_TOKEN, os.environ)
                self.assertEqual(report.rows[0]["check"], "probe:enrollment")
                self.assertEqual(report.rows[0]["status"], expected)
                self.assertEqual(report.rows[0]["code"], code)

    def test_unbound_scheduled_enrollment_is_absent_and_never_uses_the_reader(self):
        report = doctor.Report()
        with (
            mock.patch.dict(os.environ, clear=True),
            mock.patch.object(source, "fetch_named") as read,
        ):
            self.assertEqual(doctor.read_probe_enrollment(report), ())
        read.assert_not_called()
        self.assertEqual((report.rows[0]["status"], report.rows[0]["state"]), ("OK", "absent"))

    def test_scheduled_probe_enrollment_can_span_multiple_waves(self):
        seats = tuple(f"SEAT-{n}" for n in range(9))
        value = {doctor.PROBE_ENROLLMENT_KNOB: json.dumps(seats)}
        report = doctor.Report()
        with (
            mock.patch.object(source, "fetch_named", return_value=value),
            mock.patch.dict(os.environ, {doctor.PROBE_ENROLLMENT_TOKEN: "fixture-only"}),
        ):
            self.assertEqual(doctor.read_probe_enrollment(report), seats)
        self.assertEqual(report.rows, [])
        self.assertEqual(doctor.scheduled_probe_timeout(1), doctor.FAMILY_HOSTED_TIMEOUT)
        self.assertEqual(
            doctor.scheduled_probe_timeout(len(seats)), doctor.SCHEDULED_PROBE_BUDGET // 3
        )

    def test_not_authorized_on_the_seats_route_is_red_with_state_config(self):
        # A refused credential on the route the seat uses is the gap Muster must show.
        servers = SeatServers(answers={"linear_whoami": tool_error("not_authorized")})
        rows, report = self.rows(servers)
        self.assertEqual([start[0] for start in servers.starts], [HOSTED])
        linear = rows["probe:CLAUDE:linear"]
        self.assertEqual(
            (linear["probe"], linear["code"], linear["status"], linear["state"]),
            ("config", "not_authorized", "FAIL", "stale"),
        )
        self.assertEqual(linear["detail"], "config: not_authorized")
        self.assertEqual(linear["route"], HOSTED)
        self.assertTrue(report.failed)

    def test_every_credential_or_installation_gap_on_the_route_is_config(self):
        for tool, answer, code in (
            ("whoami", tool_error("not_configured"), "not_configured"),
            ("recall_stats", text_only_error("not_authorized"), "not_authorized"),
            ("fleetlink_whoami", tool_error("bearer_refused"), "bearer_refused"),
            ("notes_list", launcher_refusal("bearer_custody"), "bearer_custody"),
            (
                "eavesdropper_status",
                tool_error("relay_refused", reason="bearer_rejected"),
                "relay_refused/bearer_rejected",
            ),
            (
                "gr_wf_pr_get",
                tool_error("relay_refused", reason="no_app_credential"),
                "relay_refused/no_app_credential",
            ),
        ):
            with self.subTest(code=code):
                rows, report = self.rows(SeatServers(answers={tool: answer}))
                row = next(row for row in rows.values() if row["tool"] == tool)
                self.assertEqual(
                    (row["probe"], row["code"], row["status"], row["state"]),
                    ("config", code, "FAIL", "stale"),
                )
                self.assertTrue(report.failed)
        # An adapter with no usable bearer file answers every request so, tools/list included.
        servers = SeatServers(
            listed={HOSTED: launcher_refusal("bearer_missing")},
            answers={"gr_wf_pr_get": launcher_refusal("bearer_missing")},
        )
        rows, report = self.rows(servers)
        git = rows["probe:CLAUDE:git"]
        self.assertEqual((git["probe"], git["code"]), ("config", "bearer_missing"))
        self.assertIn("no bearer file for this seat", git["detail"])
        tools = rows[TOOLS_ROW]
        self.assertEqual(
            (tools["status"], tools["state"], tools["probe"]), ("FAIL", "stale", "config")
        )
        self.assertEqual(
            tools["detail"],
            "config: tools/list the assigned hosted adapter: not answered (bearer_missing)",
        )
        # A server that refuses the seat before serving anything names its reason.
        line = b"assigned-hosted-stdio: CLAUDE's own bearer was not accepted (not_authorized)\n"
        rows, report = self.rows(SeatServers(dead={HOSTED}, ends={HOSTED: (3, line)}))
        for family in FAMILIES:
            row = rows["probe:CLAUDE:" + family]
            self.assertEqual(
                (row["probe"], row["code"], row["status"], row["state"]),
                ("config", "not_authorized", "FAIL", "stale"),
                family,
            )

    def test_only_a_deliberate_exclusion_is_policy(self):
        # The vocabulary is pinned:  these, and nothing else, are information rather than a gap.
        self.assertEqual(
            doctor.POLICY_CODES,
            frozenset(
                {
                    "forbidden",
                    "seat_policy",
                    "seat_not_in_policy",
                    "paused",
                    "identity_not_allowed",
                    "fleetlink_seat_disabled",
                }
            ),
        )
        self.assertEqual(
            doctor.CONFIG_CODES,
            frozenset(
                {
                    "not_authorized",
                    "not_configured",
                    "bearer_refused",
                    "bearer_rejected",
                    "no_app_credential",
                    "bearer_missing",
                    "bearer_custody",
                    "bearer_format",
                    "bearer_mismatch",
                    "fleetlink_refused",
                    "fleetlink_expired",
                }
            ),
        )
        self.assertFalse(doctor.POLICY_CODES & doctor.CONFIG_CODES)
        for code in sorted(doctor.POLICY_CODES):
            with self.subTest(code=code):
                rows, report = self.rows(SeatServers(answers={"linear_whoami": tool_error(code)}))
                linear = rows["probe:CLAUDE:linear"]
                self.assertEqual(
                    (linear["probe"], linear["code"], linear["status"], linear["state"]),
                    ("policy", code, "OK", "absent"),
                )
                self.assertEqual(linear["detail"], "policy: " + code)
                self.assertFalse(report.failed)

    def test_a_relay_refusal_splits_by_its_reason(self):
        for reason, expected, status, state in (
            ("seat_policy", "policy", "OK", "absent"),
            ("seat_not_in_policy", "policy", "OK", "absent"),
            ("bearer_rejected", "config", "FAIL", "stale"),
            ("no_app_credential", "config", "FAIL", "stale"),
            ("verifier_unavailable", "dispatch", "FAIL", "missing"),
        ):
            with self.subTest(reason=reason):
                servers = SeatServers(
                    answers={"gr_wf_pr_get": tool_error("relay_refused", reason=reason)}
                )
                rows, report = self.rows(servers)
                git = rows["probe:CLAUDE:git"]
                self.assertEqual(
                    (git["probe"], git["code"], git["status"], git["state"]),
                    (expected, "relay_refused/" + reason, status, state),
                )
                self.assertEqual(report.failed, expected != "policy")

    def test_the_stdio_servers_own_bearer_guard_is_read_from_its_text(self):
        # call_guard (simple_tools/mcp/stdio.py) answers in plain text, with no code object.  It is
        # the stdio server's, so the seat has no adapter.
        self.no_adapter()
        for text, expected, code in (
            (
                "bearer check failed:  CLAUDE's own bearer was not accepted (not_authorized);  nothing ran",
                "config",
                "not_authorized",
            ),
            (
                "bearer check failed:  the gateway's identity answer did not match CLAUDE's own bearer;  nothing ran",
                "config",
                "bearer_mismatch",
            ),
            (
                "bearer check failed:  could not reach the gateway;  nothing ran",
                "dispatch",
                "bearer_check",
            ),
        ):
            with self.subTest(text=text):
                guard = {"content": [{"type": "text", "text": text}], "isError": True}
                rows, report = self.rows(SeatServers(answers={"whoami": guard}))
                zulip = rows["probe:CLAUDE:zulip"]
                self.assertEqual((zulip["probe"], zulip["code"]), (expected, code))
                self.assertEqual(zulip["status"], "FAIL")  # a bearer that no longer passes is red
                self.assertTrue(report.failed)

    def test_a_broken_route_is_dispatch_and_red(self):
        servers = SeatServers(
            answers={
                "gr_wf_pr_get": (-32602, "Unknown tool: gr_wf_pr_get"),
                "recall_stats": "silent",
                "notes_list": tool_error("upstream_error"),
                "eavesdropper_status": (-32603, "internal error"),
            },
            ends={
                HOSTED: (
                    1,
                    b"assigned-hosted-stdio: internal error: FileNotFoundError: x.json\nsecond line\n",
                )
            },
        )
        rows, report = self.rows(servers)
        expected = {
            "git": ("unknown_tool", "dispatch: unknown_tool"),
            "recall": (
                "no_reply",
                "dispatch: no_reply;  the server exited 1:  assigned-hosted-stdio: internal error: FileNotFoundError: x.json",
            ),
            "notes": ("upstream_error", "dispatch: upstream_error"),
            "eavesdropper": (
                "protocol_error",
                "dispatch: protocol_error;  a protocol error -32603:  internal error",
            ),
        }
        for family, (code, detail) in expected.items():
            row = rows["probe:CLAUDE:" + family]
            self.assertEqual(
                (row["probe"], row["code"], row["status"], row["state"]),
                ("dispatch", code, "FAIL", "missing"),
                family,
            )
            self.assertEqual(row["detail"], detail)
        self.assertTrue(report.failed)
        # A route that fails one call can still have answered the others.
        for family in ("zulip", "linear", "fleetlink"):
            self.assertEqual(rows["probe:CLAUDE:" + family]["probe"], "ok", family)
        self.assertEqual((rows[TOOLS_ROW]["probe"], rows[TOOLS_ROW]["hostedTools"]), ("ok", 245))

    def test_no_server_at_all_is_dispatch(self):
        which = mock.patch.object(doctor.shutil, "which", return_value=None)
        self.no_adapter()
        servers = SeatServers()
        with which:
            rows, report = self.rows(servers)
        self.assertEqual(servers.starts, [])  # nothing was started
        for family in FAMILIES[:6]:
            row = rows["probe:CLAUDE:" + family]
            self.assertEqual(
                (row["probe"], row["status"], row["state"]), ("dispatch", "FAIL", "missing"), family
            )
        self.assertEqual(
            rows["probe:CLAUDE:zulip"]["detail"],
            "dispatch: not_on_path;  simple-chat is not on PATH",
        )
        self.assertEqual(rows["probe:CLAUDE:git"]["code"], "no_route")
        self.assertEqual(
            rows[TOOLS_ROW]["detail"],
            "dispatch: tools/list simple-chat mcp: not answered (not_on_path)",
        )
        self.assertTrue(report.failed)

    def test_a_startup_refusal_is_config_and_any_other_exit_is_dispatch(self):
        # simple-chat exits 3 when it refuses the seat's own identity, credential or bearer:  a gap
        # on the route, and the server names its own reason.
        self.no_adapter()
        line = b"simple-chat mcp: CLAUDE's own bearer was not accepted (not_configured)\n"
        rows, report = self.rows(SeatServers(dead={STDIO}, ends={STDIO: (3, line)}))
        for family in FAMILIES[:6]:
            row = rows["probe:CLAUDE:" + family]
            self.assertEqual(
                (row["probe"], row["code"], row["status"], row["state"]),
                ("config", "not_configured", "FAIL", "stale"),
                family,
            )
        self.assertEqual(
            rows["probe:CLAUDE:zulip"]["detail"],
            "config: not_configured;  the server exited 3 before serving:  simple-chat mcp: CLAUDE's own bearer was not accepted (not_configured)",
        )
        tools = rows[TOOLS_ROW]
        self.assertEqual(
            (tools["status"], tools["state"], tools["probe"]), ("FAIL", "stale", "config")
        )
        self.assertEqual(
            tools["detail"], "config: tools/list simple-chat mcp: not answered (not_configured)"
        )
        self.assertTrue(report.failed)

        # An unreachable gateway (exit 6), a name that is not a seat (exit 2) and a server that
        # closes without a word are no route;  an unnamed refusal is still the seat's gap.
        for code, stderr, expected in (
            (6, b"simple-chat mcp: could not reach the gateway\n", ("dispatch", "no_reply")),
            (2, b"simple-chat mcp: not a seat name\n", ("dispatch", "no_reply")),
            (0, b"", ("dispatch", "no_reply")),
            (3, b"simple-chat mcp: refused\n", ("config", "exit_3")),
        ):
            with self.subTest(exit=code):
                servers = SeatServers(dead={STDIO}, ends={STDIO: (code, stderr)})
                rows, report = self.rows(servers)
                zulip = rows["probe:CLAUDE:zulip"]
                self.assertEqual((zulip["probe"], zulip["code"]), expected)
                self.assertEqual(zulip["status"], "FAIL")
                if code == 6:
                    self.assertEqual(
                        zulip["detail"],
                        "dispatch: no_reply;  the server exited 6:  simple-chat mcp: could not reach the gateway",
                    )

        # Exit 3 after the server has served is no startup refusal.
        rows, report = self.rows(
            SeatServers(answers={"recall_stats": "silent"}, ends={STDIO: (3, b"x\n")})
        )
        recall = rows["probe:CLAUDE:recall"]
        self.assertEqual((recall["probe"], recall["code"]), ("dispatch", "no_reply"))
        self.assertEqual(recall["detail"], "dispatch: no_reply;  the server exited 3:  x")

    def test_a_timeout_keeps_the_answers_already_given(self):
        partial = (
            reply(2, {"tools": [{"name": "whoami"}]})
            + reply(doctor.PROBE_FIRST_ID, {"structuredContent": {"seat": "CLAUDE"}})
            + b'{"jsonrpc": "2.0", "id": 101, "res'
        )  # cut short by the timeout
        servers = SeatServers(timeouts={HOSTED: partial})
        rows, report = self.rows(servers)
        self.assertEqual(rows["probe:CLAUDE:zulip"]["detail"], "ok: answered as CLAUDE")
        self.assertEqual((rows[TOOLS_ROW]["hostedTools"], rows[TOOLS_ROW]["stdioTools"]), (1, None))
        for family in FAMILIES[1:]:
            row = rows["probe:CLAUDE:" + family]
            self.assertEqual(
                (row["probe"], row["code"], row["status"]), ("dispatch", "timeout", "FAIL"), family
            )
            self.assertEqual(
                row["detail"],
                f"dispatch: timeout;  no reply before the {doctor.FAMILY_HOSTED_TIMEOUT}-second timeout",
            )
        self.assertTrue(report.failed)

    def test_zero_tools_is_recorded_per_seat_and_is_red(self):
        # An events-only seat advertises none, and a client with a cached list then fails every call.
        servers = SeatServers(
            listed={HOSTED: 0}, answers={"gr_wf_pr_get": (-32602, "Unknown tool")}
        )
        rows, report = self.rows(servers)
        tools = rows[TOOLS_ROW]
        self.assertEqual(
            (tools["status"], tools["state"], tools["probe"]), ("FAIL", "missing", "dispatch")
        )
        self.assertEqual((tools["stdioTools"], tools["hostedTools"]), (None, 0))
        self.assertEqual(
            tools["detail"],
            "dispatch: tools/list the assigned hosted adapter: zero tools, so a client with a cached list fails every call",
        )
        git = rows["probe:CLAUDE:git"]
        self.assertEqual((git["probe"], git["toolsListed"]), ("dispatch", 0))
        self.assertEqual(
            git["detail"],
            "dispatch: unknown_tool;  tools/list returned zero tools on the assigned hosted adapter",
        )
        self.assertTrue(report.failed)

        # The stdio server, for a seat with no adapter, is read the same way.
        self.no_adapter()
        rows, report = self.rows(SeatServers(listed={STDIO: 0}))
        self.assertEqual((rows[TOOLS_ROW]["probe"], rows[TOOLS_ROW]["stdioTools"]), ("dispatch", 0))
        self.assertIsNone(rows[TOOLS_ROW]["hostedTools"])
        self.assertIn("simple-chat mcp: zero tools", rows[TOOLS_ROW]["detail"])

    def test_an_answer_from_another_seat_is_not_ok(self):
        # The one call whose answer names the seat proves the route acted as the seat that was named.
        for key in ("seat", "authenticated_seat"):
            with self.subTest(key=key):
                servers = SeatServers(answers={"whoami": {"structuredContent": {key: "CODEX"}}})
                rows, report = self.rows(servers)
                zulip = rows["probe:CLAUDE:zulip"]
                self.assertEqual(
                    (zulip["probe"], zulip["code"], zulip["status"], zulip["state"]),
                    ("dispatch", "seat_mismatch", "FAIL", "missing"),
                )
                self.assertEqual(
                    zulip["detail"], "dispatch: seat_mismatch;  answered as CODEX, not CLAUDE"
                )
                self.assertTrue(report.failed)

    def test_rows_carry_the_probe_fields_and_are_still_rows_like_every_other(self):
        rows, report = self.rows(SeatServers())
        git = rows["probe:CLAUDE:git"]
        self.assertEqual(
            (
                git["probe"],
                git["seat"],
                git["family"],
                git["route"],
                git["tool"],
                git["toolsListed"],
            ),
            ("ok", "CLAUDE", "git", HOSTED, "gr_wf_pr_get", 245),
        )
        self.assertEqual(rows["probe:CLAUDE:zulip"]["toolsListed"], 245)
        # Muster reads only the fields every row has, so these must not stand in their way.
        doctor.finalize_rows(report, "mac")
        doc = json.loads(json.dumps(doctor.host_document(report, "mac", {}, False, None)))
        self.assertTrue(doctor.remote_rows_valid(doc["checks"]))
        self.assertEqual(len({row["check"] for row in doc["checks"]}), len(doc["checks"]))
        for row in doc["checks"]:
            for field in doctor.ROW_FIELDS:
                self.assertIn(field, row)
            self.assertNotEqual(
                row["category"], "harness"
            )  # which Muster leaves out of its verdict
        # Every probe word has a row state Muster already knows how to colour.
        self.assertEqual(
            doctor.PROBE_ROW_STATE,
            {
                "ok": ("OK", "current"),
                "policy": ("OK", "absent"),
                "config": ("FAIL", "stale"),
                "dispatch": ("FAIL", "missing"),
            },
        )
        for status, state in doctor.PROBE_ROW_STATE.values():
            self.assertIn(state, ("current", "stale", "missing", "absent"))
            self.assertEqual(doctor.STATUS_FOR_STATE[state], status)

    def test_the_probe_carries_no_seat_hint_of_the_doctors_own_session(self):
        # An AGENT_SEAT left in the doctor's shell outranks --default-seat (simple_tools/identity.py),
        # and the bearer gate refuses a bearer that disagrees with it (fleet_bearer.py):  either way
        # the probe would start another seat's server, so none of them is passed on.
        ambient = {
            "AGENT_SEAT": "OPENCODE",
            "AGENT_TAG": "OPENCODE",
            "AGENT_LAUNCHER": "botfleet",
            "AGENT_LAUNCH_SEAT": "GB-ONE",
            "LANG": "C",
            "PATH": "/usr/bin:/bin",
        }
        servers = SeatServers()
        with mock.patch.dict(os.environ, ambient, clear=True):
            self.rows(servers)
        self.assertEqual(
            self.start(servers, HOSTED)[2], {"hints": [], "LANG": "C", "PATH": "/usr/bin:/bin"}
        )
        self.no_adapter()
        servers = SeatServers()
        with mock.patch.dict(os.environ, {"AGENT_SEAT": "OPENCODE", "PATH": "/x"}, clear=True):
            self.rows(servers)
        self.assertEqual(self.start(servers, STDIO)[2], {"hints": [], "LANG": None, "PATH": "/x"})

    def test_the_registered_locale_reaches_the_stdio_server_as_it_always_did(self):
        # check_mcp_startup's own rule, unchanged:  a client file may add a locale, nothing else.
        self.no_adapter()
        self.touch(
            ".claude.json",
            json.dumps(
                {"mcpServers": {"simple-chat": {"env": {"LANG": "file-locale", "ZULIP_RC": "/x"}}}}
            ),
        )
        servers = SeatServers()
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}, clear=True):
            self.rows(servers)
        self.assertEqual(
            self.start(servers, STDIO)[2],
            {"hints": [], "LANG": "file-locale", "PATH": "/usr/bin:/bin"},
        )

    def test_a_client_config_that_cannot_be_read_starts_nothing_on_the_stdio_route(self):
        self.no_adapter()
        self.touch(".claude.json", "{not json")
        servers = SeatServers()
        rows, report = self.rows(servers)
        self.assertEqual(servers.starts, [])
        for family in FAMILIES[:6]:
            row = rows["probe:CLAUDE:" + family]
            self.assertEqual(
                (row["probe"], row["code"], row["status"]),
                ("dispatch", "client_config", "FAIL"),
                family,
            )
        self.assertIn("Claude client JSON", rows["probe:CLAUDE:zulip"]["detail"])
        self.assertEqual(rows["probe:CLAUDE:git"]["code"], "no_route")
        self.assertTrue(report.failed)

    def test_no_credential_reaches_a_row(self):
        # A server's own stderr is quoted in at most one cleaned line, and never as it was written.
        token = "sbt_claude_" + "a" * 43
        stderr = f"server: refused {token} and Bearer {'b' * 40}\n".encode()
        silent = {tool: "silent" for _, tool, _ in doctor.FAMILY_PROBES}
        rows, report = self.rows(SeatServers(answers=silent, ends={HOSTED: (3, stderr)}))
        self.assertIn("[omitted]", rows["probe:CLAUDE:zulip"]["detail"])
        both = list(report.rows)
        self.no_adapter()
        rows, report = self.rows(SeatServers(dead={STDIO}, ends={STDIO: (3, stderr)}))
        self.assertIn("[omitted]", rows["probe:CLAUDE:zulip"]["detail"])
        both += report.rows
        self.assertEqual(len(both), 16)  # every row of both routes
        for row in both:
            shown = json.dumps(row)
            self.assertNotIn(token, shown)
            self.assertNotIn("b" * 40, shown)
            self.assertNotIn("sbt_", shown)

    def test_a_probe_that_cannot_run_is_a_red_row_and_not_a_dead_doctor(self):
        def broken(argv, **kw):
            raise TypeError("synthetic")

        rows, report = self.rows(broken)
        self.assertEqual(len(report.rows), 8)
        for row in report.rows:
            self.assertEqual(
                (row["probe"], row["code"], row["status"]), ("dispatch", "probe_error", "FAIL")
            )
            self.assertEqual(
                row["detail"], "dispatch: probe_error;  the probe could not run (TypeError)"
            )
        self.assertTrue(report.failed)

    def test_an_adapter_that_will_not_execute_is_no_adapter(self):
        self.adapter.chmod(0o600)
        servers = SeatServers()
        rows, report = self.rows(servers)
        self.assertEqual([start[0] for start in servers.starts], [STDIO])  # it was never started
        self.assertEqual(rows["probe:CLAUDE:git"]["code"], "no_route")
        self.assertEqual(rows["probe:CLAUDE:zulip"]["probe"], "ok")

    def test_an_adapter_that_is_a_symlink_is_no_adapter(self):
        # The installer writes a regular file;  a link is not one, and it is not followed.
        real = self.touch("elsewhere/adapter", "#!/bin/sh\n", mode=0o700)
        self.adapter.unlink()
        self.adapter.symlink_to(real)
        servers = SeatServers()
        rows, report = self.rows(servers)
        self.assertEqual(
            (rows["probe:CLAUDE:git"]["probe"], rows["probe:CLAUDE:git"]["code"]),
            ("dispatch", "no_route"),
        )
        self.assertEqual([start[0] for start in servers.starts], [STDIO])

    def test_a_seat_name_can_never_point_the_doctor_at_a_file_to_run(self):
        # The name becomes ~/.local/libexec/<name>-simple-tools:  "../evil" would land beside it.
        self.touch(".local/evil-simple-tools", "#!/bin/sh\n", mode=0o700)
        self.touch(".local/libexec/other-simple-tools", "#!/bin/sh\n", mode=0o700)
        for name in ("../evil", "a/b", "CLAUDE/../other", "claude simple-tools"):
            with self.subTest(name=name):
                servers = SeatServers()
                rows, report = self.rows(servers, seats=(name,))
                self.assertEqual(
                    [start[0] for start in servers.starts], [STDIO]
                )  # nothing else ran
                git = rows[f"probe:{name.strip().upper()}:git"]
                self.assertEqual((git["probe"], git["code"]), ("dispatch", "not_a_seat"))
        # No seat at all is no row at all.
        self.assertEqual(self.rows(SeatServers(), seats=("", "  "))[1].rows, [])
        # A seat tag with a hyphen or an underscore is a name, and GB-* bots keep theirs.
        for name in ("GROK-WEB", "GB_BUILDER", "GB-COMPILER"):
            with self.subTest(name=name):
                servers = SeatServers()
                rows, report = self.rows(servers, seats=(name,))
                self.assertEqual(
                    rows[f"probe:{name}:git"]["code"], "no_route"
                )  # looked for, not there
                self.assertEqual([start[0] for start in servers.starts], [STDIO])
        # A plain tag is looked for where the installer puts it, and found when it is there.
        servers = SeatServers()
        self.rows(servers, seats=("other",))
        self.assertEqual([start[0] for start in servers.starts], [HOSTED])
        self.assertEqual(
            servers.starts[0][1], [str(self.home / ".local/libexec/other-simple-tools")]
        )
        self.assertEqual(len(self.calls(servers.starts[0][2])), 7)

    def test_a_seat_named_twice_is_probed_once(self):
        servers = SeatServers()
        rows, report = self.rows(servers, seats=("CLAUDE", "claude", " CLAUDE "))
        self.assertEqual(len(report.rows), 8)
        self.assertEqual(len({row["check"] for row in report.rows}), 8)
        self.assertEqual([start[0] for start in servers.starts], [HOSTED])

    def test_rows_come_out_in_seat_order_however_the_probes_finish(self):
        self.touch(".local/libexec/codex-simple-tools", "#!/bin/sh\n", mode=0o700)
        servers = SeatServers()
        second_started = threading.Event()

        def runner(argv, **kw):
            if str(self.adapter) in argv:  # CLAUDE finishes only once CODEX has started
                self.assertTrue(second_started.wait(10))
            else:
                second_started.set()
            return servers(argv, **kw)

        rows, report = self.rows(runner, seats=("CLAUDE", "CODEX"))
        self.assertEqual(
            [row["check"] for row in report.rows],
            [TOOLS_ROW, *("probe:CLAUDE:" + family for family in FAMILIES)]
            + ["probe:CODEX:tools", *("probe:CODEX:" + family for family in FAMILIES)],
        )
        self.assertEqual(
            [start[1] for start in servers.starts],
            [[str(self.home / ".local/libexec/codex-simple-tools")], [str(self.adapter)]],
        )
        self.assertEqual(rows["probe:CODEX:zulip"]["detail"], "ok: answered")  # no seat was named
        self.assertFalse(report.failed)


class VersionTests(unittest.TestCase):
    def test_minisign_uses_its_short_version_switch(self):
        entry = next(e for e in doctor.TOOL_REGISTRY if e["name"] == "minisign")
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "minisign 0.12\n", ""))
        reading = doctor.probe_version(entry, "/example/bin/minisign", runner=runner)
        self.assertEqual(runner.call_args.args[0], ["/example/bin/minisign", "-v"])
        self.assertEqual(reading["version"]["text"], "0.12")
        self.assertIsNone(reading["error"])

    def test_first_version_token(self):
        cases = {
            "2.1.303 (Claude Code)": "2.1.303",
            "codex-cli 0.163.0": "0.163.0",
            "v26.11.1": "26.11.1",
            "jq-1.7.1-apple": "1.7.1",
            "0.1.5-rc.3": "0.1.5-rc.3",
            "GitHub Copilot CLI 1.0.101.\nRun 'copilot update' to check for updates.": "1.0.101",
            "cloudflared version 2026.10.0 (built 2026-10-05T15:39:13Z)": "2026.10.0",
            "1.4.11-R6667.1": "1.4.11",
            "gh version 2.102.0 (2026-09-30)\nhttps://github.com/cli/cli/releases/tag/v2.102.0": "2.102.0",
            "Docker version 29.8.2, build 7fc2dff": "29.8.2",
        }
        for text, want in cases.items():
            self.assertEqual(doctor.parse_version(text)["text"], want, text)
        for text in ("no version here", "build 7", "", None):
            self.assertIsNone(doctor.parse_version(text), text)

    def test_compare(self):
        v = doctor.parse_version
        self.assertEqual(doctor.compare_versions(v("2.1.303"), v("2.1.306")), -1)
        self.assertEqual(doctor.compare_versions(v("26.12.0"), v("26.11.1")), 1)
        self.assertEqual(doctor.compare_versions(v("1.0"), v("1.0.0")), 0)
        self.assertEqual(doctor.compare_versions(v("0.1.5-rc.3"), v("0.1.5")), -1)
        self.assertEqual(doctor.compare_versions(v("1.4.11-R6667.1"), v("1.4.11")), 0)


class RegistryRowTests(unittest.TestCase):
    TOOL = {
        "name": "claude",
        "kind": "platform-cli",
        "mac": "required",
        "server": "optional",
        "npm": "x",
    }

    def row(self, host="mac", path="/bin/claude", probe=None, latest=None):
        return doctor.registry_row(self.TOOL, host, path, probe, latest)

    def probe(self, text):
        return {"version": doctor.parse_version(text), "raw": text, "error": None}

    def test_absent_optional_is_informational_but_missing_required_fails(self):
        row = self.row(host="server", path=None)
        self.assertEqual((row["state"], row["status"]), ("absent", "OK"))
        row = self.row(host="mac", path=None)
        self.assertEqual((row["state"], row["status"]), ("missing", "FAIL"))
        self.assertTrue(row["required"])

    def test_probe_failures_are_unknown_never_a_failure(self):
        row = self.row(
            probe={
                "version": None,
                "raw": None,
                "error": "--version did not answer within 5 seconds",
            }
        )
        self.assertEqual((row["state"], row["status"]), ("unknown", "WARN"))
        row = self.row(probe={"version": None, "raw": "garbage", "error": None})
        self.assertEqual((row["state"], row["status"]), ("unknown", "WARN"))
        self.assertIn("not recognised", row["detail"])

    def test_latest_compare(self):
        latest = {"source": "npm", "version": doctor.parse_version("2.1.306"), "error": None}
        row = self.row(probe=self.probe("2.1.303"), latest=latest)
        self.assertEqual((row["state"], row["status"], row["latest"]), ("stale", "WARN", "2.1.306"))
        self.assertIn("behind npm's latest 2.1.306", row["detail"])
        row = self.row(probe=self.probe("2.1.306"), latest=latest)
        self.assertEqual((row["state"], row["basis"]), ("current", "latest"))
        row = self.row(probe=self.probe("2.2.0"), latest=latest)
        self.assertEqual(row["state"], "current")
        self.assertIn("ahead of", row["detail"])

    def test_policy_is_one_constant(self):
        latest = {"source": "npm", "version": doctor.parse_version("2.1.306"), "error": None}
        with mock.patch.object(doctor, "VENDOR_CURRENCY_POLICY", "skew"):
            row = self.row(probe=self.probe("2.1.303"), latest=latest)
        self.assertEqual((row["state"], row["basis"]), ("current", "skew"))
        self.assertIn("behind npm's latest", row["reason"])

    def test_no_source_is_presence_only_and_a_source_not_read_is_unknown(self):
        row = self.row(probe=self.probe("1.0.0"), latest=None)
        self.assertEqual((row["state"], row["basis"], row["latest"]), ("current", "presence", None))
        row = self.row(
            probe=self.probe("1.0.0"),
            latest={"source": "npm", "version": None, "error": "not read (--no-network)"},
        )
        self.assertEqual((row["state"], row["latest"]), ("unknown", None))


class RegistryCheckTests(HomeCase):
    def setUp(self):
        super().setUp()
        for name in ("claude", "gitleaks", "muse", "fx", "npm"):
            self.touch(f"bin/{name}", "#!/bin/sh\n", 0o755)
        self.registry = (
            {
                "name": "claude",
                "kind": "platform-cli",
                "mac": "required",
                "npm": "@anthropic-ai/claude-code",
            },
            {
                "name": "gitleaks",
                "kind": "dev-tool",
                "mac": "required",
                "github": "gitleaks/gitleaks",
            },
            {
                "name": "muse",
                "kind": "platform-cli",
                "mac": "required",
                "version_file": ".muse-version",
            },
            {"name": "fx", "kind": "platform-cli", "mac": "required"},
            {"name": "droid", "kind": "platform-cli", "mac": "optional"},
            {"name": "docker", "kind": "dev-tool", "server": "required"},
            {"name": "npm", "kind": "dev-tool", "mac": "optional", "npm": "npm"},
        )
        self.touch(".muse-version", "1.4.11-R6667.1\n")

    def run_registry(self, network, rules, fetch=None):
        calls = []
        runner = fake_runner(rules, calls)
        report = doctor.Report()
        with mock.patch.object(doctor, "TOOL_REGISTRY", self.registry):
            doctor.check_registry(
                report,
                "mac",
                network,
                runner,
                fetch or (lambda url, timeout=8: b'{"tag_name": "v8.30.1"}'),
            )
        return {r["check"]: r for r in report.rows}, calls

    def test_no_network_reads_no_latest_and_never_calls_a_source_row_current(self):
        rows, calls = self.run_registry(
            False,
            [(("--version",), (0, "2.1.306 (Claude Code)\n")), (("view",), (0, "9.9.9\n"))],
            fetch=lambda url, timeout=8: self.fail("GitHub read with --no-network"),
        )
        self.assertFalse([c for c in calls if "view" in c])
        for name in ("claude", "gitleaks"):
            self.assertIsNone(rows[f"tool:{name}"]["latest"])
            self.assertEqual(rows[f"tool:{name}"]["state"], "unknown", name)
        self.assertEqual(rows["tool:fx"]["state"], "current")  # no latest source:  presence only
        self.assertEqual(rows["tool:droid"]["state"], "absent")
        self.assertNotIn("tool:docker", rows)  # a server-only tool is not checked on the Mac

    def test_network_reads_npm_and_github_and_the_muse_file_without_running_muse(self):
        rows, calls = self.run_registry(
            True,
            [
                (("view", "@anthropic-ai/claude-code"), (0, "2.1.306\n")),
                (("--version",), (0, "2.1.303 (Claude Code)\n")),
            ],
        )
        self.assertEqual(rows["tool:claude"]["state"], "stale")
        self.assertEqual(rows["tool:claude"]["latest"], "2.1.306")
        self.assertEqual(rows["tool:muse"]["version"], "1.4.11")
        self.assertFalse([c for c in calls if c and c[0].endswith("/muse")])
        self.assertEqual(rows["tool:gitleaks"]["latestSource"], "github")

    def test_one_tools_unexpected_error_does_not_hide_the_others(self):
        def answer(argv, **kw):
            if Path(argv[0]).name == "fx":
                raise RuntimeError("boom")
            return subprocess.CompletedProcess(argv, 0, "1.0.0\n", "")

        report = doctor.Report()
        with mock.patch.object(doctor, "TOOL_REGISTRY", self.registry):
            doctor.check_registry(report, "mac", False, answer)
        self.assertEqual(report.row("tool:fx")["state"], "unknown")
        self.assertIn("RuntimeError", report.row("tool:fx")["detail"])
        self.assertEqual(report.row("tool:muse")["state"], "current")

    def test_a_probe_timeout_is_unknown(self):
        rows, _ = self.run_registry(
            False, [(("--version",), subprocess.TimeoutExpired(["x", "--version"], 5))]
        )
        self.assertEqual(rows["tool:fx"]["state"], "unknown")
        self.assertEqual(rows["tool:fx"]["status"], "WARN")
        self.assertIn("did not answer", rows["tool:fx"]["detail"])

    def test_a_probe_or_npm_lookup_that_timed_out_gets_one_more_try_alone(self):
        tries: dict = {}

        def answer(argv, **kw):
            key = "view" if "view" in argv else Path(argv[0]).name
            tries[key] = tries.get(key, 0) + 1
            if tries[key] == 1:
                raise subprocess.TimeoutExpired(argv, 5)
            out = "2.1.306\n" if key == "view" else "2.1.306 (Claude Code)\n"
            return subprocess.CompletedProcess(argv, 0, out, "")

        report = doctor.Report()
        with mock.patch.object(doctor, "TOOL_REGISTRY", self.registry[:1]):
            doctor.check_registry(report, "mac", True, answer)
        row = report.row("tool:claude")
        self.assertEqual(
            (row["state"], row["version"], row["latest"]), ("current", "2.1.306", "2.1.306")
        )
        self.assertEqual(tries, {"claude": 2, "view": 2})
        self.assertEqual(doctor.REGISTRY_WORKERS, 4)

    def test_brew_is_the_source_for_a_cellar_install(self):
        cellar = self.home / "opt/homebrew/Cellar/gitleaks/8.29.0/bin"
        cellar.mkdir(parents=True)
        (cellar / "gitleaks").write_text("#!/bin/sh\n")
        (cellar / "gitleaks").chmod(0o755)
        (self.home / "bin/gitleaks").unlink()
        (self.home / "bin/gitleaks").symlink_to(cellar / "gitleaks")
        self.touch("bin/brew", "#!/bin/sh\n", 0o755)
        brew = json.dumps({"formulae": [{"name": "gitleaks", "versions": {"stable": "8.30.1"}}]})
        rows, calls = self.run_registry(
            True,
            [
                (("info", "--json=v2"), (0, brew)),
                (("--version",), (0, "gitleaks version 8.29.0\n")),
            ],
            fetch=lambda url, timeout=8: self.fail("GitHub read for a brew install"),
        )
        self.assertEqual(rows["tool:gitleaks"]["latestSource"], "brew")
        self.assertEqual(rows["tool:gitleaks"]["state"], "stale")


class SkewTests(unittest.TestCase):
    def doc(self, host, version, state="current", tool="claude"):
        return {
            "host": host,
            "reachable": True,
            "checks": [
                {
                    "check": f"tool:{tool}",
                    "tool": tool,
                    "category": "platform-cli",
                    "version": version,
                    "state": state,
                    "status": "OK",
                    "detail": "d",
                }
            ],
        }

    def test_the_older_host_is_stale(self):
        mac, server = self.doc("mac", "2.1.300"), self.doc("server", "2.1.306")
        doctor.apply_skew([mac, server])
        self.assertEqual(mac["checks"][0]["state"], "stale")
        self.assertIn("older than the server", mac["checks"][0]["reason"])
        self.assertEqual(server["checks"][0]["state"], "current")

    def test_no_skew_without_both_hosts_or_for_os_tools(self):
        mac, server = self.doc("mac", "2.1.300"), self.doc("server", "2.1.306")
        server["reachable"] = False
        doctor.apply_skew([mac, server])
        self.assertEqual(mac["checks"][0]["state"], "current")
        mac, server = (
            self.doc("mac", "3.15.0", tool="python3"),
            self.doc("server", "3.12.3", tool="python3"),
        )
        doctor.apply_skew([mac, server])
        self.assertEqual(server["checks"][0]["state"], "current")


class TipTests(unittest.TestCase):
    def test_tip_comes_from_github_or_not_at_all(self):
        self.assertIsNone(doctor.read_tip(False)["rev"])
        good = fake_runner([(("ls-remote",), (0, TIP + "\trefs/heads/main\n"))])
        self.assertEqual(doctor.read_tip(True, good)["rev"], TIP)
        bad = fake_runner([(("ls-remote",), (128, "", "fatal"))])
        tip = doctor.read_tip(True, bad)
        self.assertIsNone(tip["rev"])
        self.assertIn("exit 128", tip["error"])


class MacRuntimeTests(HomeCase):
    HEALTHY = {"loaded": True, "runs": 10, "lastExit": "0", "paused": False, "advanced": True}

    def runtime(
        self, head=OLD, tip=TIP, present=True, tracked="", updater=None, previous=None, error=None
    ):
        runner = fake_runner(
            [
                (("rev-parse", "HEAD"), (0, head + "\n")),
                (("cat-file",), (0 if present else 1, "")),
                (("rev-list",), (0, "3\n")),
                (("status",), (0, tracked)),
            ]
        )
        report = doctor.Report()
        rt = doctor.check_mac_runtime(
            report, runner, {"rev": tip, "error": error}, dict(updater or self.HEALTHY), previous
        )
        return rt, report.row("runtime")

    def test_current_only_at_the_tip(self):
        rt, row = self.runtime(head=TIP)
        self.assertEqual((row["state"], row["status"]), ("current", "OK"))

    def test_behind_counts_when_the_tip_is_here_and_is_null_when_not(self):
        _, row = self.runtime()
        self.assertEqual((row["state"], row["behindCommits"], row["status"]), ("stale", 3, "WARN"))
        self.assertTrue(row["grace"])
        _, row = self.runtime(present=False)
        self.assertEqual((row["state"], row["behindCommits"]), ("stale", None))
        self.assertIn("count unknown", row["detail"])

    def test_never_current_without_a_remote_read(self):
        # The runtime HEAD equals the local origin/main ref, but GitHub was not read:  unknown, not OK.
        _, row = self.runtime(head=TIP, tip=None, error="not read (--no-network)")
        self.assertEqual((row["state"], row["status"]), ("unknown", "WARN"))

    def test_reasons(self):
        self.touch(".simple-tools/runtime-sync.pause", "")
        _, row = self.runtime(updater=dict(self.HEALTHY, paused=True))
        self.assertEqual(row["status"], "FAIL")
        self.assertIn("paused", row["reason"])
        (self.home / ".simple-tools/runtime-sync.pause").unlink()
        self.touch(".simple-tools/runtime-sync.bad-sha", TIP + "\n")
        _, row = self.runtime(updater=dict(self.HEALTHY, advanced=None))
        self.assertEqual(row["status"], "WARN")  # amber:  the updater waits for main to move
        self.assertIn("smoke test", row["reason"])
        (self.home / ".simple-tools/runtime-sync.bad-sha").unlink()
        _, row = self.runtime(tracked=" M scripts/simple-chat\n")
        self.assertEqual(row["status"], "FAIL")
        self.assertIn("tracked changes", row["reason"])
        _, row = self.runtime(updater=dict(self.HEALTHY, advanced=False))
        self.assertEqual(row["status"], "FAIL")
        self.assertIn("run counter", row["reason"])
        _, row = self.runtime(updater=dict(self.HEALTHY, loaded=False))
        self.assertEqual(row["status"], "FAIL")

    def test_behind_the_same_tip_twice_is_red(self):
        previous = {
            "hosts": [
                {
                    "host": "mac",
                    "checks": [
                        {"check": "runtime", "state": "stale", "installed": OLD, "expectedRev": TIP}
                    ],
                }
            ]
        }
        _, row = self.runtime(previous=previous)
        self.assertEqual(row["status"], "FAIL")
        self.assertIn("same tip", row["reason"])
        # A previous report too recent to judge the counter is no evidence of a stuck updater.
        _, row = self.runtime(previous=previous, updater=dict(self.HEALTHY, advanced=None))
        self.assertEqual((row["state"], row["status"], row["grace"]), ("stale", "WARN", None))

    def test_a_first_run_behind_is_amber_without_claiming_grace(self):
        # Sentry 4339724496:  no previous report (advanced is None) must not be red.
        _, row = self.runtime(updater=dict(self.HEALTHY, advanced=None))
        self.assertEqual((row["state"], row["status"], row["grace"]), ("stale", "WARN", None))
        self.assertIn("no previous report", row["reason"])


class MacUpdaterTests(HomeCase):
    PRINT = "gui/501/com.jay.simple-tools-runtime-sync = {\n\tactive count = 0\n\tstate = not running\n\truns = 413\n\tlast exit code = 0\n\tevent triggers = {\n\t\tstate = active\n\t}\n}\n"

    def previous(self, runs, minutes_ago):
        return {
            "generatedAt": time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - minutes_ago * 60)
            ),
            "hosts": [{"host": "mac", "updater": {"runs": runs}}],
        }

    def updater(self, previous=None, answer=None):
        report = doctor.Report()
        runner = fake_runner([(("launchctl", "print"), answer or (0, self.PRINT))])
        info = doctor.check_mac_updater(report, runner, previous)
        return info, report.row("updater:com.jay.simple-tools-runtime-sync")

    def test_counter(self):
        info, row = self.updater(self.previous(400, 15))
        self.assertEqual((info["runs"], info["advanced"], row["state"]), (413, True, "current"))
        info, row = self.updater(self.previous(413, 15))
        self.assertEqual((info["advanced"], row["state"], row["status"]), (False, "stale", "FAIL"))
        info, row = self.updater(self.previous(413, 1))  # too soon to judge
        self.assertEqual((info["advanced"], row["state"]), (None, "unknown"))
        info, row = self.updater(None)
        self.assertEqual(row["state"], "unknown")

    def test_not_loaded_is_missing(self):
        _, row = self.updater(answer=(113, "", "Could not find service"))
        self.assertEqual((row["state"], row["status"]), ("missing", "FAIL"))


FIXTURE_UPDATER = {
    "app": "FixtureApp",
    "label": "com.example.fixture-update",
    "checkout": "apps/fixture-runtime",
    "pause": ".fixture/update.pause",
    "badSha": ".fixture/update.bad-sha",
    "log": "~/apps/logs/fixture-update.log",
    "untrackedBlocks": False,
    "modeOnlyClears": True,
}
FIXTURE_KEEPER = {
    "app": "FixtureKept",
    "label": "com.example.fixture-keeper",
    "repo": "FixtureRepo",
    "log": "~/apps/logs/fixture-keeper.log",
    "untrackedBlocks": True,
}


class AppDeploymentTests(HomeCase):
    """AFC-968:  a paused, failing or skipping app updater on the Mac is a row, and it turns red."""

    LOADED = "gui/501/x = {\n\tstate = not running\n\truns = 9\n\tlast exit code = 0\n}\n"

    def setUp(self):
        super().setUp()
        (self.home / "apps/fixture-runtime/.git").mkdir(parents=True)

    def row(
        self,
        spec=None,
        calls=None,
        ahead="0",
        head=OLD,
        main=TIP,
        launchctl=None,
        tracked="",
        listing="",
        network=True,
        previous=None,
        clock=None,
        repo=None,
    ):
        spec = spec or FIXTURE_UPDATER
        runner = fake_runner(
            [
                (("launchctl", "print"), launchctl or (0, self.LOADED)),
                (("rev-parse", "HEAD"), (0, head + "\n")),
                (("ls-remote",), (0, f"{main}\trefs/heads/main\n") if network else (2, "")),
                (("rev-parse", "origin/main"), (0, main + "\n")),
                (("cat-file",), (0, "")),
                (("rev-list", f"{main}..{head}"), (0, ahead + "\n")),
                (("rev-list",), (0, "111\n")),
                (("status", "--untracked-files=no"), (0, tracked)),
                (("status", "--untracked-files=all"), (0, listing)),
            ],
            calls,
        )
        report = doctor.Report()
        with mock.patch.multiple(
            doctor, APP_DEPLOYMENTS=(spec,), find_repo=lambda name, euid=None: repo
        ):
            doctor.check_app_deployments(
                report, network, runner, previous, clock or (lambda: 1_800_000_000.0)
            )
        return report.row(f"app-updater:{spec['app']}")

    def test_at_main_read_from_github_is_current(self):
        row = self.row(head=TIP)
        self.assertEqual(
            (row["status"], row["state"], row["category"]), ("OK", "current", "service")
        )
        row = self.row(head=TIP, network=False)  # only the local origin/main ref
        self.assertEqual((row["status"], row["state"]), ("WARN", "unknown"))

    def test_a_pause_is_amber_for_a_day_then_red(self):
        pause = self.touch(".fixture/update.pause", "")
        now = 1_800_000_000.0
        os.utime(pause, (now - 3600, now - 3600))
        row = self.row(clock=lambda: now)
        self.assertEqual((row["status"], row["state"]), ("WARN", "stale"))
        self.assertIn("paused by ~/.fixture/update.pause", row["reason"])
        os.utime(pause, (now - 48 * 86400, now - 48 * 86400))  # weeks, silently
        row = self.row(clock=lambda: now)
        self.assertEqual((row["status"], row["state"]), ("FAIL", "stale"))
        self.assertIn("48 days", row["reason"])
        self.assertIn("111 commits behind", row["detail"])
        # Paused at main is still red:  nothing moves the deployment when main does.
        row = self.row(head=TIP, clock=lambda: now)
        self.assertEqual(row["status"], "FAIL")

    def test_an_unloaded_or_failing_job_is_red(self):
        row = self.row(launchctl=(113, "", "Could not find service"))
        self.assertEqual((row["status"], row["state"]), ("FAIL", "missing"))
        failing = self.LOADED.replace("last exit code = 0", "last exit code = 1")
        row = self.row(launchctl=(0, failing))
        self.assertEqual(row["status"], "FAIL")
        self.assertIn("last exited 1", row["reason"])

    def test_a_blocker_the_updater_will_not_clear_is_red_at_once(self):
        row = self.row(tracked=" M src/web/server.ts\n")
        self.assertEqual(row["status"], "FAIL")
        self.assertIn("tracked changes", row["reason"])
        # The first updater resets mode-only drift itself, so its status ignores file modes;  the
        # kept one's does not, so its status keeps them.
        calls = []
        self.row(calls=calls)
        status = [c for c in calls if "status" in c]
        self.assertTrue(status and all("core.fileMode=false" in c for c in status))
        # An untracked file blocks only where the updater counts one (the kept one does).
        row = self.row(listing="?? notes.txt\n")
        self.assertEqual(row["status"], "WARN")
        hog = self.home / "Code/FixtureRepo"
        (hog / ".git").mkdir(parents=True)
        row = self.row(
            spec=FIXTURE_KEEPER, repo=hog, listing="?? skills/system/run-workflow/SKILL.md\n"
        )
        self.assertEqual(row["status"], "FAIL")
        self.assertIn("1 untracked file blocks the updater", row["reason"])
        self.assertIn("SKILL.md", row["reason"])
        calls = []
        self.row(spec=FIXTURE_KEEPER, repo=hog, calls=calls)
        status = [c for c in calls if "status" in c]
        self.assertTrue(status and not any("core.fileMode=false" in c for c in status))

    def test_behind_the_same_main_turns_red_after_the_window(self):
        now = 1_800_000_000.0
        row = self.row(clock=lambda: now)
        self.assertEqual((row["status"], row["state"]), ("WARN", "stale"))
        previous = {"hosts": [{"host": "mac", "checks": [row]}]}
        later = self.row(previous=previous, clock=lambda: now + 61 * 60)
        self.assertEqual(later["status"], "FAIL")
        self.assertEqual(later["behindSince"], row["behindSince"])
        self.assertIn("no blocker found", later["reason"])
        # A new main restarts the window:  the updater has not had its chance at it yet.
        moved = self.row(main="d" * 40, previous=previous, clock=lambda: now + 61 * 60)
        self.assertEqual(moved["status"], "WARN")

    def test_a_rolled_back_main_waits_amber(self):
        self.touch(".fixture/update.bad-sha", TIP + "\n")
        row = self.row(clock=lambda: 1_800_000_000.0)
        self.assertEqual(row["status"], "WARN")
        self.assertIn("rolled back", row["reason"])

    def test_ahead_or_diverged_is_its_own_blocker(self):
        # Kody on #2928:  a clone with commits main lacks is not "0 commits behind" and stuck;  no
        # fast-forward moves it, so it is red at once with its own reason.
        row = self.row(ahead="2")
        self.assertEqual(row["status"], "FAIL")
        self.assertIn("2 commits main does not", row["reason"])
        self.assertIn("ahead or diverged", row["reason"])
        self.assertNotIn("no blocker found", row["reason"])

    def test_an_unreadable_launchctl_is_unknown_never_a_pass(self):
        # Kody on #2928:  launchctl that did not answer is unknown, as on the runtime updater row.
        row = self.row(head=TIP, launchctl=OSError("launchctl"))
        self.assertEqual((row["status"], row["state"]), ("WARN", "unknown"))
        self.assertIn("launchctl print failed", row["reason"])

    def test_a_local_ref_never_judges_behind(self):
        # Kody on #2928:  without a GitHub read, a stale local origin/main is no ground for red.
        now = 1_800_000_000.0
        row = self.row(network=False, clock=lambda: now)
        previous = {"hosts": [{"host": "mac", "checks": [row]}]}
        row = self.row(network=False, previous=previous, clock=lambda: now + 3 * 3600)
        self.assertEqual((row["status"], row["state"]), ("WARN", "unknown"))
        self.assertIn("GitHub was not read", row["reason"])
        row = self.row(network=False, tracked=" M src/web/server.ts\n")
        self.assertEqual(row["status"], "WARN")

    def test_as_root_a_user_writable_checkout_is_not_read(self):
        # Kody on #2928:  the same root gate find_repo applies, before any git runs there.
        calls = []
        with (
            mock.patch.object(doctor.os, "geteuid", return_value=0),
            mock.patch.object(doctor, "dir_is_root_safe", return_value=False),
        ):
            row = self.row(calls=calls)
        self.assertEqual((row["status"], row["state"]), ("WARN", "unknown"))
        self.assertIn("not read as root", row["reason"])
        self.assertFalse([c for c in calls if c and c[0] == "git"])

    def test_no_deployment_is_unknown_not_red(self):
        row = self.row(spec=FIXTURE_KEEPER, repo=None)
        self.assertEqual((row["status"], row["state"]), ("WARN", "unknown"))


# The real PATH, taken before a case empties it:  the copy comparison reads a real repository.
GIT_PATH = os.environ.get("PATH", "/usr/bin:/bin:/opt/homebrew/bin")


def git_repo(root: Path, commits):
    """A real repository:  `commits` is a list of {path: text} applied in order;  returns their shas."""

    def g(*args):
        return subprocess.run(
            ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout.strip()

    root.mkdir(parents=True, exist_ok=True)
    g("init", "-q", "-b", "main")
    shas = []
    for files in commits:
        for rel, text in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        g("add", "-A")
        g("commit", "-q", "-m", "c")
        shas.append(g("rev-parse", "HEAD"))
    return shas


class CopyTests(HomeCase):
    BLANK_PATH = False

    @classmethod
    def setUpClass(cls):
        cls.repo_tmp = tempfile.TemporaryDirectory()
        cls.repo = Path(cls.repo_tmp.name) / "repo"
        cls.shas = git_repo(
            cls.repo,
            [
                {
                    "scripts/recall": "r1",
                    "scripts/fleet_rag/core.py": "v1",
                    "scripts/fleet_rag/tests/test_x.py": "t",
                },
                {"scripts/fleet_rag/core.py": "v2"},
                {"scripts/fleet_rag/core.py": "v3", "scripts/other.py": "o"},
            ],
        )
        cls.tip = cls.shas[-1]

    @classmethod
    def tearDownClass(cls):
        cls.repo_tmp.cleanup()

    def install(self, core="v3", recall="r1"):
        if recall is not None:
            self.touch("apps/fleet-rag/recall", recall)
        self.touch("apps/fleet-rag/fleet_rag/core.py", core)

    def compare(self, tip="tip", head=None):
        rt = {"tip": self.tip if tip == "tip" else tip, "head": head or self.tip}
        return doctor.compare_copy("recall", doctor.COPY_SETS["recall"], self.repo, rt)

    def test_same_blob_is_current_and_tests_are_not_expected(self):
        self.install()
        row = self.compare()
        self.assertEqual((row["state"], row["status"]), ("current", "OK"), row)

    def test_an_older_blob_is_stale_with_the_later_commits(self):
        self.install(core="v1")
        row = self.compare()
        self.assertEqual((row["state"], row["status"], row["behindCommits"]), ("stale", "FAIL", 2))
        self.assertEqual(row["installed"], self.shas[0][:7])

    def test_a_blob_main_never_had_is_a_local_edit(self):
        self.install(core="mine")
        row = self.compare()
        self.assertEqual(
            (row["state"], row["installed"], row["behindCommits"]), ("stale", "local edit", None)
        )

    def test_a_missing_entry_is_missing_and_an_extra_file_is_stale(self):
        self.install(recall=None)
        self.assertEqual(self.compare()["state"], "missing")
        self.install()
        self.touch("apps/fleet-rag/fleet_rag/old.py", "gone")
        row = self.compare()
        self.assertEqual(row["state"], "stale")
        self.assertIn("extra", row["detail"])

    def test_equal_to_the_runtime_without_the_tip_is_unknown(self):
        self.install()
        row = self.compare(tip=None)
        self.assertEqual((row["state"], row["status"]), ("unknown", "WARN"))


class LaneTests(HomeCase):
    PLAN = (
        "plan (read-only)  home=/h  stable=/h/apps/lane-tools  source=/s  sha={sha}\n\n"
        "== tools  stable dir /h/apps/lane-tools  [{state}]\n{lines}"
        "   25 file(s) already identical; the whole dir is replaced atomically (stage, probe, swap)\n"
        "   shim /h/apps/lane [same]:\n"
    )

    def setUp(self):
        super().setUp()
        self.touch(
            "apps/lanes/_managed/fleet/simple-tools-runtime/scripts/fleet_lanes/install_tools.py"
        )
        self.touch("apps/lane-tools/VERSION", f"sha={OLD}\npackage=0.1.0\n")

    def lane(self, state, lines="", rc=0, rt_state="current", text=None):
        out = text if text is not None else self.PLAN.format(sha=TIP, state=state, lines=lines)
        runner = fake_runner(
            [(("plan", "tools"), (rc, out)), (("cat-file",), (0, "")), (("rev-list",), (0, "27\n"))]
        )
        report = doctor.Report()
        rt = {
            "state": rt_state,
            "status": doctor.STATUS_FOR_STATE[rt_state],
            "tip": TIP,
            "head": TIP,
        }
        doctor.check_lane_tools(report, rt, runner)
        return report.row("tool:lane")

    def test_plan_states(self):
        row = self.lane("stale", "   changed  VERSION\n   changed  fleet_lanes/lane.py\n")
        self.assertEqual((row["state"], row["status"], row["behindCommits"]), ("stale", "FAIL", 27))
        self.assertEqual(row["installed"], OLD[:7])
        self.assertEqual(self.lane("current")["state"], "current")
        self.assertEqual(self.lane("current", rt_state="unknown")["state"], "unknown")
        self.assertEqual(self.lane("missing")["state"], "missing")

    def test_only_version_changed_is_as_current_as_the_runtime(self):
        self.assertEqual(self.lane("stale", "   changed  VERSION\n")["state"], "current")

    def test_unrecognised_text_or_an_exit_is_unknown(self):
        self.assertEqual(self.lane("", text="something else entirely\n")["state"], "unknown")
        self.assertEqual(self.lane("current", rc=2)["state"], "unknown")
        self.assertEqual(self.lane("foreign")["state"], "unknown")


class ServerTests(HomeCase):
    def setUp(self):
        super().setUp()
        self.fleet_cli = self.home / ".local/share/fleet-cli"
        (self.fleet_cli / "repo/.git").mkdir(parents=True)
        self.fleet_cli.chmod(0o700)
        (self.fleet_cli / "current").symlink_to(self.fleet_cli / "repo")
        self.update_lock = self.fleet_cli / "update.lock"
        self.update_lock.touch(mode=0o600)

    def timer(self, active="active", minutes=10, load="loaded"):
        last = f"@{int(time.time()) - minutes * 60}" if minutes is not None else "n/a"
        return (
            0,
            f"LoadState={load}\nActiveState={active}\nLastTriggerUSec={last}\nNextElapseUSecRealtime=\n",
        )

    def runtime(self, timer, *, head=OLD, status=(0, "")):
        runner = fake_runner(
            [
                (("rev-parse", "HEAD"), (0, head + "\n")),
                (("--no-optional-locks", "status", "--porcelain", "--untracked-files=no"), status),
                (("cat-file",), (0, "")),
                (("rev-list",), (0, "2\n")),
                (("systemctl",), timer),
            ]
        )
        report = doctor.Report()
        doctor.check_runtime(report, True, runner, {"rev": TIP})
        return report.row("runtime")

    def test_grace_window(self):
        row = self.runtime(self.timer(minutes=10))
        self.assertEqual((row["state"], row["status"], row["behindCommits"]), ("stale", "WARN", 2))
        row = self.runtime(self.timer(minutes=200))
        self.assertEqual(row["status"], "FAIL")
        row = self.runtime(self.timer(active="inactive"))
        self.assertEqual(row["status"], "FAIL")
        (self.fleet_cli / "git-state.json").write_text(
            json.dumps({"bad": TIP, "bad_reason": "private test output"})
        )
        row = self.runtime(self.timer(minutes=10))
        self.assertEqual(row["status"], "FAIL")
        self.assertIn("smoke test", row["reason"])
        self.assertNotIn("private test output", row["detail"])

    def test_runtime_reads_remote_tip_before_locking_a_shared_local_snapshot(self):
        state_path = self.fleet_cli / "git-state.json"
        state_path.write_text(json.dumps({"commit": TIP}))
        read_state = doctor.read_git_runtime_state

        def verify_shared_lock():
            with self.update_lock.open("rb") as reader, self.update_lock.open("rb+") as writer:
                fcntl.flock(reader, fcntl.LOCK_SH | fcntl.LOCK_NB)
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def read_locked_state(path):
            verify_shared_lock()
            return read_state(path)

        def runner(argv, **kwargs):
            if "ls-remote" in argv:
                with self.update_lock.open("rb+") as writer:
                    fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
                output = f"{TIP}\trefs/heads/main\n"
            else:
                verify_shared_lock()
                self.assertEqual(kwargs["env"]["GIT_ALLOW_PROTOCOL"], "")
                output = f"{TIP}\n" if "rev-parse" in argv else ""
            return subprocess.CompletedProcess(argv, 0, output, "")

        report = doctor.Report()
        with mock.patch.object(doctor, "read_git_runtime_state", side_effect=read_locked_state):
            doctor.check_runtime(report, True, runner)
        row = report.row("runtime")
        self.assertEqual((row["state"], row["status"]), ("current", "OK"))
        with self.update_lock.open("rb+") as writer:
            fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_runtime_is_unknown_with_an_update_in_progress(self):
        (self.fleet_cli / "git-state.json").write_text(json.dumps({"commit": TIP}))
        runner = mock.Mock()
        report = doctor.Report()
        with self.update_lock.open("rb+") as writer:
            fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = doctor.check_runtime(report, True, runner, {"rev": TIP})
        runner.assert_not_called()
        row = report.row("runtime")
        self.assertEqual((row["state"], row["status"], result["head"]), ("unknown", "WARN", None))
        self.assertIn("updater is active", row["reason"])
        self.assertEqual(self.runtime(self.timer(), head=TIP)["status"], "OK")

    def test_runtime_is_unknown_without_a_safe_lock(self):
        real_lock = self.fleet_cli / "elsewhere"
        self.update_lock.rename(real_lock)
        for kind in ("missing", "symlink", "fifo"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    self.update_lock.symlink_to(real_lock)
                if kind == "fifo":
                    os.mkfifo(self.update_lock)
                row = self.runtime(self.timer(), head=TIP)
                self.assertEqual((row["state"], row["status"]), ("unknown", "WARN"))
                self.assertIn("lock is unavailable", row["reason"])
                if kind == "missing":
                    self.assertFalse(self.update_lock.exists())
                self.update_lock.unlink(missing_ok=True)

    def test_main_tip_requires_a_matching_validation_receipt(self):
        state_path = self.fleet_cli / "git-state.json"
        for state in (
            None,
            "{",
            "[1]",
            "{}",
            json.dumps({"commit": OLD}),
            json.dumps({"commit": []}),
            json.dumps({"commit": TIP, "previous": "invalid"}),
            json.dumps({"commit": TIP, "bad": []}),
        ):
            with self.subTest(state=state):
                if state is not None:
                    state_path.write_text(state)
                row = self.runtime(self.timer(), head=TIP)
                self.assertEqual((row["state"], row["status"]), ("stale", "FAIL"))
                self.assertIn("validation receipt", row["reason"])

        state_path.write_text(json.dumps({"commit": TIP, "previous": "b" * 64, "bad": OLD}))
        row = self.runtime(self.timer(), head=TIP)
        self.assertEqual((row["state"], row["status"]), ("current", "OK"))

    def test_validation_receipt_must_be_a_regular_file_owned_by_the_updater_user(self):
        state_path = self.fleet_cli / "git-state.json"
        valid = self.fleet_cli / "valid.json"
        valid.write_text(json.dumps({"commit": TIP}))

        state_path.symlink_to(valid)
        row = self.runtime(self.timer(), head=TIP)
        self.assertEqual((row["state"], row["status"]), ("stale", "FAIL"))
        state_path.unlink()

        os.mkfifo(state_path)
        row = self.runtime(self.timer(), head=TIP)
        self.assertEqual((row["state"], row["status"]), ("stale", "FAIL"))
        state_path.unlink()

        valid.rename(state_path)
        with mock.patch.object(doctor.os, "getuid", return_value=state_path.stat().st_uid + 1):
            self.assertEqual(doctor.read_git_runtime_state(state_path), {})

    def test_validation_receipt_read_is_bounded(self):
        state_path = self.fleet_cli / "git-state.json"
        state_path.write_text(json.dumps({"commit": TIP}) + " " * (2 * 1024 * 1024))
        row = self.runtime(self.timer(), head=TIP)
        self.assertEqual((row["state"], row["status"]), ("stale", "FAIL"))
        self.assertIn("validation receipt", row["reason"])

    def test_main_tip_marked_bad_is_stale_even_with_a_matching_receipt(self):
        (self.fleet_cli / "git-state.json").write_text(json.dumps({"commit": TIP, "bad": TIP}))
        row = self.runtime(self.timer(), head=TIP)
        self.assertEqual((row["state"], row["status"]), ("stale", "FAIL"))
        self.assertIn("marked", row["reason"])

    def test_validated_main_tip_with_tracked_changes_is_stale(self):
        (self.fleet_cli / "git-state.json").write_text(json.dumps({"commit": TIP}))
        row = self.runtime(self.timer(), head=TIP, status=(0, " M scripts/simple-chat\n"))
        self.assertEqual((row["state"], row["status"]), ("stale", "FAIL"))
        self.assertIn("tracked changes", row["reason"])

    def test_validated_main_tip_is_unknown_when_git_status_fails(self):
        (self.fleet_cli / "git-state.json").write_text(json.dumps({"commit": TIP}))
        row = self.runtime(self.timer(), head=TIP, status=(1, ""))
        self.assertEqual((row["state"], row["status"]), ("unknown", "WARN"))
        self.assertIn("git status failed", row["reason"])

    def test_current_must_point_at_repo(self):
        (self.fleet_cli / "current").unlink()
        (self.fleet_cli / "old").mkdir()
        (self.fleet_cli / "current").symlink_to(self.fleet_cli / "old")
        row = self.runtime(self.timer())
        self.assertEqual((row["state"], row["status"]), ("stale", "FAIL"))

    def test_current_must_use_the_updater_pointer_format(self):
        (self.fleet_cli / "git-state.json").write_text(json.dumps({"commit": TIP}))
        (self.fleet_cli / "alias").symlink_to("repo")
        current = self.fleet_cli / "current"
        for target, expected in (
            ("alias", ("stale", "FAIL")),
            ("./repo", ("stale", "FAIL")),
            ("repo", ("current", "OK")),
            (str(self.fleet_cli / "repo"), ("current", "OK")),
        ):
            with self.subTest(target=target):
                current.unlink()
                current.symlink_to(target)
                row = self.runtime(self.timer(), head=TIP)
                self.assertEqual((row["state"], row["status"]), expected)

    def test_runtime_checkout_must_not_be_a_symlink(self):
        (self.fleet_cli / "git-state.json").write_text(json.dumps({"commit": TIP}))
        checkout = self.fleet_cli / "repo"
        checkout.rename(self.fleet_cli / "elsewhere")
        checkout.symlink_to("elsewhere")
        row = self.runtime(self.timer(), head=TIP)
        self.assertEqual((row["state"], row["status"]), ("stale", "FAIL"))
        self.assertIn("checkout is a symlink", row["reason"])

    def test_timer_rows(self):
        for answer, want in (
            (self.timer(active="inactive"), ("stale", "FAIL")),
            (self.timer(load="not-found", active="inactive"), ("missing", "FAIL")),
            (self.timer(minutes=5), ("current", "OK")),
            (self.timer(minutes=500), ("stale", "FAIL")),
        ):
            report = doctor.Report()
            doctor.check_server_timers(report, fake_runner([(("systemctl",), answer)]))
            row = report.row("updater:fleet-cli-git-update.timer")
            self.assertEqual((row["state"], row["status"]), want, answer)

    def test_service_run_newer_than_the_timer_counts_as_a_run(self):
        now = int(time.time())
        out = (
            "LoadState=loaded\nActiveState=active\nLastTriggerUSec=@%d\n"
            "NextElapseUSecRealtime=\nExecMainStartTimestamp=\n\n"
            "LoadState=loaded\nActiveState=inactive\nLastTriggerUSec=\n"
            "NextElapseUSecRealtime=\nExecMainStartTimestamp=@%d\n"
        ) % (now - 300 * 60, now - 20 * 60)
        report = doctor.Report()
        doctor.check_server_timers(report, fake_runner([(("systemctl",), (0, out))]))
        row = report.row("updater:fleet-cli-git-update.timer")
        self.assertEqual((row["state"], row["status"]), ("current", "OK"))
        self.assertIn("fired 20 minutes ago", row["reason"])

    def test_wrappers_and_no_row_for_the_retired_reader(self):
        current = str(self.fleet_cli / "current")
        self.touch(
            ".local/bin/simple-chat",
            f"release = Path({current!r})\nargv = [str(release / 'scripts/simple-chat')]\n",
        )
        self.touch(".local/bin/simple-board", "exec /usr/bin/python3 /somewhere/else/board\n")
        # A leftover binary on the host changes nothing:  the retired reader has no row.
        self.touch("elsewhere/fleet-secrets", "#!/bin/sh\n")
        (self.home / ".local/bin/fleet-secrets").symlink_to(self.home / "elsewhere/fleet-secrets")
        report = doctor.Report()
        rt = {"state": "current", "status": "OK", "head": TIP, "tip": TIP}
        doctor.check_server_tools(report, rt, {"FleetLink": "current"}, fake_runner([]))
        self.assertEqual(report.row("tool:simple-chat")["state"], "current")
        self.assertEqual(report.row("tool:simple-board")["state"], "missing")  # points elsewhere
        self.assertEqual(report.row("tool:recall")["state"], "missing")  # absent
        self.assertIsNone(report.row("tool:fleet-secrets"))  # the retired reader is gone
        self.assertEqual(report.row("tool:fleetlink")["state"], "missing")


class RemoteTests(unittest.TestCase):
    CONFIGURED = (("ssh", "-G"), (0, "user root\nhostname 192.0.2.10\n"))

    def doc(self, **overrides):
        doc = {"ok": True, "checks": [], "schemaVersion": 1, "host": "server"}
        doc.update(overrides)
        return json.dumps(doc).encode()

    def fetch(self, *rules):
        return doctor.fetch_remote("fleet-tools-ro", fake_runner(list(rules)))

    def test_no_alias_means_no_route(self):
        doc = self.fetch((("ssh", "-G"), (0, "user jay\nhostname fleet-tools-ro\n")))
        self.assertFalse(doc["reachable"])
        self.assertIn(doctor.NO_ROUTE, doc["error"])
        rows = {r["check"]: r for r in doc["checks"]}
        self.assertTrue(
            {"runtime", "tool:simple-chat", "tool:gitleaks", "tool:claude"} <= set(rows)
        )
        self.assertTrue(all(r["state"] == "unknown" for r in rows.values()))
        self.assertTrue(rows["tool:gitleaks"]["required"])
        for key in ("path", "version", "latest", "latestSource", "basis"):
            self.assertIn(key, rows["tool:gitleaks"])  # the same shape as a reachable registry row

    def test_an_alias_that_looks_like_an_option_is_refused_before_ssh_runs(self):
        calls = []
        for alias in ("-oProxyCommand=touch /tmp/x", "", "two words"):
            doc = doctor.fetch_remote(alias, fake_runner([self.CONFIGURED], calls))
            self.assertFalse(doc["reachable"])
            self.assertIn("not a plain host alias", doc["error"])
        self.assertEqual(calls, [])

    def test_the_ssh_call_is_read_only_and_batch(self):
        calls = []
        doctor.fetch_remote(
            "fleet-tools-ro",
            fake_runner([self.CONFIGURED, (("BatchMode=yes",), (0, self.doc()))], calls),
        )
        ssh = calls[-1]
        for option in ("BatchMode=yes", "ConnectTimeout=8", "StrictHostKeyChecking=yes"):
            self.assertIn(option, ssh)
        self.assertEqual(
            ssh[-1], "fleet-tools-ro"
        )  # no remote command:  the forced command decides

    def test_answers(self):
        self.assertTrue(
            self.fetch(self.CONFIGURED, (("BatchMode=yes",), (1, self.doc(ok=False))))["reachable"]
        )
        for answer, why in (
            (subprocess.TimeoutExpired(["ssh"], 150), "did not answer"),
            ((255, b"", b"Permission denied (publickey).\n"), "refused the key"),
            ((0, b"not json"), "not JSON"),
            ((0, json.dumps({"ok": True, "checks": []}).encode()), "predates schemaVersion"),
            ((0, self.doc(schemaVersion=2)), "schemaVersion 2"),
            ((0, self.doc(host="mac")), "not the server"),
            ((0, b"[" * 50000 + b"]" * 50000), "nested too deeply"),
            (
                (0, self.doc(checks=[{"check": "x", "status": 1, "detail": "d"}])),
                "malformed check row",
            ),
            ((0, self.doc(checks=["not a row"])), "malformed check row"),
        ):
            doc = self.fetch(self.CONFIGURED, (("BatchMode=yes",), answer))
            self.assertFalse(doc["reachable"], why)
            self.assertIn(why, doc["error"])
            self.assertTrue(all(r["state"] == "unknown" for r in doc["checks"]))

    def test_ssh_error_text_never_reaches_the_report(self):
        stderr = b"ssh: connect to host 192.0.2.77 port 22: Operation timed out\n"
        doc = self.fetch(self.CONFIGURED, (("BatchMode=yes",), (255, b"", stderr)))
        self.assertEqual(doc["error"], "ssh fleet-tools-ro exited 255 (the connection timed out)")
        doc = self.fetch(self.CONFIGURED, (("BatchMode=yes",), (255, b"", b"something new\n")))
        self.assertEqual(doc["error"], "ssh fleet-tools-ro exited 255")

    def test_depth_and_node_limits(self):
        self.assertTrue(doctor.json_within_limits({"a": [1, 2, {"b": 3}]}))
        deep = []
        for _ in range(40):
            deep = [deep]
        self.assertFalse(doctor.json_within_limits(deep))
        self.assertFalse(doctor.json_within_limits(list(range(10)), max_nodes=5))


class ReportAndRunTests(HomeCase):
    def run_doctor(self, argv, rules=(), host="server"):
        out = io.StringIO()
        registry = (
            {"name": "gitleaks", "kind": "dev-tool", "mac": "required", "server": "required"},
        )
        with (
            mock.patch.object(doctor, "host_kind", return_value=host),
            mock.patch.object(doctor, "find_repo", return_value=None),
            mock.patch.object(doctor, "TOOL_REGISTRY", registry),
            mock.patch.object(doctor, "doctor_commit", return_value=TIP),
            contextlib.redirect_stdout(out),
        ):
            _, code = doctor.run(
                argv, env={}, runner=fake_runner(list(rules)), fetch=lambda u, timeout=8: b"{}"
            )
        return out.getvalue(), code

    def test_opt_in_only_reads_lifecycle_and_does_not_change_verdict(self):
        def add_failure(report, host, path):
            report.add("credential-lifecycle:example", "FAIL", "fixture failure")

        with mock.patch.object(
            doctor, "check_credential_lifecycle", side_effect=add_failure
        ) as check:
            default, default_code = self.run_doctor(["--json", "--no-network"])
            check.assert_not_called()
            opt_in, opt_in_code = self.run_doctor(
                ["--json", "--no-network", "--credential-lifecycle"]
            )
            check.assert_called_once()
        self.assertNotIn("credential-lifecycle:example", default)
        self.assertIn("credential-lifecycle:example", opt_in)
        self.assertEqual(default_code, opt_in_code)
        self.assertEqual(json.loads(default)["ok"], json.loads(opt_in)["ok"])

    def test_family_probes_are_off_unless_asked_for_and_then_need_seats(self):
        # Off, nothing is probed and no probe row exists:  the LaunchAgent's run is unchanged.
        argv = ["--json", "--no-network", "--no-registry", "--seats", "claude,codex"]
        with (
            mock.patch.object(doctor, "check_families") as probe,
            mock.patch.object(doctor, "check_seat"),
            mock.patch.object(doctor, "check_mcp_startup"),
        ):
            off, _ = self.run_doctor(argv)
            probe.assert_not_called()
            self.assertNotIn('"probe:CLAUDE', off)
            with (
                self.assertRaises(SystemExit) as raised,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                self.run_doctor(["--json", "--no-network", "--no-registry", "--probe-families"])
            self.assertEqual(raised.exception.code, 2)
            probe.assert_not_called()
        # On, each named seat is probed in the order given.  Nothing can start in this HOME:  the
        # blank PATH has no simple-chat and no seat has an adapter, so every route is red.
        with (
            mock.patch.object(doctor, "check_seat"),
            mock.patch.object(doctor, "check_mcp_startup"),
        ):
            on, code = self.run_doctor([*argv, "--probe-families"])
            text, _ = self.run_doctor(
                ["--no-network", "--no-registry", "--seats", "CLAUDE", "--probe-families"]
            )
        off_rows = json.loads(off)["checks"]
        on_rows = json.loads(on)["checks"]
        rows = {row["check"]: row for row in on_rows}
        self.assertEqual(
            [check for check in rows if check.startswith("probe:")],
            [TOOLS_ROW, *("probe:CLAUDE:" + family for family in FAMILIES)]
            + ["probe:CODEX:tools", *("probe:CODEX:" + family for family in FAMILIES)],
        )
        # Every other row is the row it was without the flag.
        others = [
            (row["check"], row["status"])
            for row in on_rows
            if not row["check"].startswith("probe:")
        ]
        self.assertEqual(
            others,
            [(row["check"], row["status"]) for row in off_rows if row["check"] != "probe:snapshot"],
        )
        zulip = rows["probe:CLAUDE:zulip"]
        self.assertEqual(
            (zulip["probe"], zulip["code"], zulip["status"], zulip["state"]),
            ("dispatch", "not_on_path", "FAIL", "missing"),
        )
        self.assertEqual(rows["probe:CODEX:git"]["code"], "no_route")
        self.assertEqual((code, json.loads(on)["ok"]), (1, False))  # a broken route fails the run
        self.assertIn(
            f"{'FAIL':<4}  {'probe:CLAUDE:zulip':<28} dispatch: not_on_path;  simple-chat is not on PATH",
            text,
        )

    def test_scheduled_probe_uses_its_own_mode_without_manual_seat_checks(self):
        with (
            mock.patch.object(doctor, "read_probe_enrollment", return_value=("CODEX",)) as enrolled,
            mock.patch.object(doctor, "check_families") as probe,
            mock.patch.object(doctor, "check_seat") as seat_check,
            mock.patch.object(doctor, "check_mcp_startup") as startup,
            mock.patch.object(doctor, "read_scheduled_probe_snapshot") as snapshot,
        ):
            self.run_doctor(["--json", "--no-network", "--no-registry"])
            enrolled.assert_not_called()
            probe.assert_not_called()
            snapshot.assert_called_once()
            self.run_doctor(["--json", "--no-network", "--no-registry", "--probe-enrolled"])
            enrolled.assert_called_once()
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[1], ("CODEX",))
            self.assertEqual(
                probe.call_args.kwargs,
                {"assigned_only": True, "timeout": doctor.FAMILY_HOSTED_TIMEOUT},
            )
            snapshot.assert_called_once()
            seat_check.assert_not_called()
            startup.assert_not_called()

    def test_hourly_mode_saves_snapshot_before_alerting(self):
        observed = mock.Mock()
        with (
            mock.patch.object(doctor, "keep_scheduled_probe_snapshot", observed.snapshot),
            mock.patch.object(doctor, "post_changes", observed.post),
            mock.patch.object(doctor, "read_probe_enrollment", return_value=()),
        ):
            self.run_doctor(["--no-network", "--no-registry", "--probe-enrolled", "--post"])
        self.assertEqual([call[0] for call in observed.mock_calls], ["snapshot", "post"])

    def test_json_keeps_the_original_contract_and_adds_fields(self):
        text, code = self.run_doctor(["--json", "--no-network"])
        doc = json.loads(text)
        self.assertIn("ok", doc)
        self.assertEqual(code, 0 if doc["ok"] else 1)
        self.assertTrue(doc["checks"])
        for row in doc["checks"]:
            for key in ("check", "status", "detail"):
                self.assertIsInstance(row[key], str, row)
            for key in doctor.ROW_FIELDS:
                self.assertIn(key, row)
        self.assertEqual((doc["schemaVersion"], doc["host"]), (1, "server"))
        agent = [row for row in doc["checks"] if row["check"] == "agent-config"]
        self.assertEqual(len(agent), 1)
        self.assertEqual(agent[0]["status"], "OK")
        self.assertEqual(agent[0]["category"], "agent-config")
        self.assertEqual(agent[0]["state"], "current")
        self.assertIsNone(doc["expected"]["rev"])
        self.assertEqual(doc["doctorCommit"], TIP)
        rows = {r["check"]: r for r in doc["checks"]}
        self.assertEqual(rows["tool:gitleaks"]["state"], "missing")  # required on both hosts
        self.assertEqual(rows["tool:gitleaks"]["status"], "FAIL")

    def test_no_network_never_calls_a_fleet_tool_current(self):
        (self.rt_dir).mkdir(parents=True)
        (self.rt_dir / ".git").write_text("gitdir: x\n")
        self.touch("apps/lanes/_managed/fleet/simple-tools-runtime/scripts/simple-chat", "x")
        (self.home / ".local/bin").mkdir(parents=True)
        (self.home / ".local/bin/simple-chat").symlink_to(self.rt_dir / "scripts/simple-chat")
        rules = [
            (("rev-parse", "HEAD"), (0, TIP + "\n")),
            (
                ("rev-parse", "origin/main"),
                (0, TIP + "\n"),
            ),  # the local ref agrees, and still is not enough
            (("launchctl",), (113, "")),
        ]
        text, _ = self.run_doctor(["--json", "--no-network"], rules, host="mac")
        rows = {r["check"]: r for r in json.loads(text)["checks"]}
        self.assertEqual(rows["runtime"]["state"], "unknown")
        self.assertEqual(rows["tool:simple-chat"]["state"], "unknown")
        current = [
            r["check"]
            for r in rows.values()
            if r["state"] == "current"
            and (
                r["check"] == "runtime"
                or r["check"].startswith(("tool:agent", "tool:lane", "tool:recall"))
            )
        ]
        self.assertEqual(current, [])

    def test_write_is_atomic_private_and_versioned(self):
        path = self.home / ".local/state/fleet-tools/report.json"
        path.parent.mkdir(parents=True)
        path.write_text("old")
        path.chmod(0o644)
        rules = [(("ssh", "-G"), (0, "hostname fleet-tools-ro\n"))]
        text, _ = self.run_doctor(
            ["--no-network", "--remote", "fleet-tools-ro", "--write", str(path)], rules, host="mac"
        )
        self.assertEqual(len(text.strip().splitlines()), 1)
        self.assertIn("server unreachable:", text)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        # AFC-576:  the app-process report is written beside it.
        self.assertEqual(
            sorted(p.name for p in path.parent.iterdir()), ["app-processes.json", "report.json"]
        )
        report = json.loads(path.read_text())
        self.assertEqual((report["schemaVersion"], report["tool"]), (1, "fleet-tools-doctor"))
        self.assertEqual([h["host"] for h in report["hosts"]], ["mac", "server"])
        self.assertTrue(report["hosts"][0]["reachable"])
        self.assertFalse(report["hosts"][1]["reachable"])
        self.assertIn(doctor.NO_ROUTE, report["hosts"][1]["error"])

    def test_write_dash_prints_the_report(self):
        text, _ = self.run_doctor(["--no-network", "--write", "-"], host="server")
        self.assertEqual(json.loads(text)["hosts"][0]["host"], "server")

    def test_a_symlinked_report_folder_is_refused(self):
        real = self.home / "elsewhere"
        real.mkdir()
        (self.home / "state").mkdir()
        (self.home / "state/fleet-tools").symlink_to(real)
        with self.assertRaises(ValueError):
            doctor.write_report(self.home / "state/fleet-tools/report.json", {"schemaVersion": 1})
        self.assertEqual(list(real.iterdir()), [])

    def test_a_folder_swapped_for_a_symlink_after_the_check_is_refused(self):
        # Kody, PR 1477:  the folder is opened with O_NOFOLLOW and used through that descriptor,
        # so passing the early check is not enough to write through a link.
        real = self.home / "elsewhere"
        real.mkdir()
        (self.home / "state").mkdir()
        (self.home / "state/fleet-tools").symlink_to(real)
        with mock.patch.object(doctor.Path, "is_symlink", return_value=False):
            with self.assertRaises(ValueError):
                doctor.write_report(
                    self.home / "state/fleet-tools/report.json", {"schemaVersion": 1}
                )
        self.assertEqual(list(real.iterdir()), [])

    def test_the_report_folder_is_fsynced_after_the_rename(self):
        # BACKEND-36:  the rename only survives a power cut once the folder itself is synced.
        synced = []
        real_fsync = os.fsync

        def record(fd):
            synced.append(os.fstat(fd).st_ino)
            return real_fsync(fd)

        target = self.home / "state/fleet-tools/report.json"
        with mock.patch.object(doctor.os, "fsync", side_effect=record):
            doctor.write_report(target, {"schemaVersion": 1})
        self.assertIn(target.parent.stat().st_ino, synced)
        self.assertIn(target.stat().st_ino, synced)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_a_folder_fsync_failure_is_raised_unless_the_file_system_lacks_it(self):
        # A file system without folder fsync says EINVAL, and the report it already renamed stands.
        # Any other failure is a real one, and the write says so.
        target = self.home / "state/fleet-tools/report.json"
        real_fsync = os.fsync

        def folder_fails(code):
            def fsync(fd):
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise OSError(code, os.strerror(code))
                return real_fsync(fd)

            return fsync

        with mock.patch.object(doctor.os, "fsync", side_effect=folder_fails(errno.EINVAL)):
            doctor.write_report(target, {"schemaVersion": 1})
        self.assertEqual(json.loads(target.read_text()), {"schemaVersion": 1})
        with mock.patch.object(doctor.os, "fsync", side_effect=folder_fails(errno.EIO)):
            with self.assertRaises(OSError):
                doctor.write_report(target, {"schemaVersion": 2})

    def test_no_registry_skips_the_version_probes(self):
        text, _ = self.run_doctor(["--json", "--no-network", "--no-registry"])
        checks = [r["check"] for r in json.loads(text)["checks"]]
        self.assertNotIn("tool:gitleaks", checks)

    def test_presence_rows_are_their_own_category_and_an_absent_checkout_is_unknown(self):
        text, _ = self.run_doctor(["--json", "--no-network"])
        rows = {r["check"]: r for r in json.loads(text)["checks"]}
        self.assertEqual(rows["command:simple-chat"]["category"], "presence")
        self.assertEqual(rows["tool-file:scripts/recall"]["category"], "presence")
        self.assertIn("presence", doctor.VERDICT_EXCLUDED)
        self.assertEqual(rows["checkout:FleetLink"]["state"], "unknown")  # find_repo finds none

    def test_the_mac_judges_its_tools_by_the_managed_runtime_even_with_a_release_receipt(self):
        self.rt_dir.mkdir(parents=True)
        (self.rt_dir / ".git").write_text("gitdir: x\n")
        self.touch(".local/share/fleet-cli/status.json", json.dumps({"source_commit": OLD}))
        rules = [(("rev-parse", "HEAD"), (0, TIP + "\n")), (("launchctl",), (113, ""))]
        text, _ = self.run_doctor(["--json", "--no-network"], rules, host="mac")
        runtime = {r["check"]: r for r in json.loads(text)["checks"]}["runtime"]
        self.assertEqual(runtime["installed"], TIP)  # the managed runtime's HEAD, not the release's
        self.assertNotIn("release", runtime["detail"])


class MacCopyRowsTests(ReportAndRunTests):
    """AFC-1052:  the Mac's installed copies are judged on every Mac, whichever runtime layout it has.

    The copy rows used to ride check_mac_tools, which only runs when the doctor judges the host
    mac-style.  A Mac that also carries a fleet-cli release checkout (it publishes the server's
    bundle from it) was judged server-style and lost every one of those rows, so a stale
    ~/apps/fleet-rag went unnoticed and `recall contribute` failed for every seat on the Mac.
    The revision the copies are judged against comes from the managed runtime itself, and the tip
    is the one read from GitHub in this run:  a local origin/main ref is never a tip.
    """

    def private_dir(self, path: Path) -> Path:
        """A new directory that is owner-only and is never reached through a symlink."""
        assert not path.parent.is_symlink(), path.parent
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.chmod(0o700)
        return path

    def managed_runtime(self, root: Path, files=None) -> str:
        """A real managed runtime:  a git repository with an origin/main the doctor can read."""
        shas = git_repo(root, files or [{"scripts/recall": "r1"}])
        subprocess.run(
            ["git", "-C", str(root), "update-ref", "refs/remotes/origin/main", shas[-1]],
            check=True,
            capture_output=True,
        )
        return shas[-1]

    def test_a_mac_with_a_release_checkout_still_reports_its_installed_copies(self):
        with mock.patch.dict(os.environ, {"PATH": GIT_PATH}):
            self.private_dir(self.home / ".local/share/fleet-cli/repo/.git")
            tip = self.managed_runtime(self.rt_dir)
        seen = {}

        def spy(name, spec, repo, rt, runner=subprocess.run, **kw):
            seen["name"] = name
            seen["repo"] = repo
            seen["rt"] = dict(rt)
            return {"status": "OK", "detail": "stub", "state": "current", "category": "fleet-tool"}

        # The tip as it is read from GitHub:  the sha, a tab, and the ref name.
        ls_remote = tip + chr(9) + "refs/heads/main" + chr(10)
        rules = [
            (("ls-remote",), (0, ls_remote)),
            (("rev-parse", "HEAD"), (0, tip + chr(10))),
        ]
        with mock.patch.object(doctor, "compare_copy", side_effect=spy):
            text, _ = self.run_doctor(["--json"], rules, host="mac")
        rows = {r["check"]: r for r in json.loads(text)["checks"]}
        self.assertIn("tool:recall", rows)
        self.assertIn("tool:fleet-mode", rows)
        self.assertEqual(rows["tool:recall"]["status"], "OK")
        # The comparison runs against the managed runtime, with the tip that was read from GitHub
        # and the head of that runtime, never a foreign checkout's revision.
        self.assertEqual(seen["repo"], doctor.MAC_RUNTIME)
        self.assertEqual(seen["rt"]["tip"], tip)
        self.assertEqual(seen["rt"]["head"], tip)

    def test_a_stale_installed_copy_is_reported_with_the_fix(self):
        # This case keeps a real git:  the comparison reads the blobs of a real repository.
        with mock.patch.dict(os.environ, {"PATH": GIT_PATH}):
            repo = Path(self.tmp.name) / "runtime"
            tip = self.managed_runtime(
                repo, [{"scripts/recall": "r1", "scripts/fleet_rag/core.py": "v1"}]
            )
            self.touch("apps/fleet-rag/recall", "r1")
            self.touch("apps/fleet-rag/fleet_rag/core.py", "v1")
            with mock.patch.object(doctor, "MAC_RUNTIME", repo):
                report = doctor.Report()
                doctor.check_mac_copies(report, tip=tip)
            rows = {r["check"]: r for r in report.rows}
            self.assertEqual(
                (rows["tool:recall"]["state"], rows["tool:recall"]["status"]), ("current", "OK")
            )
            # The row names the revision it judged the copy against.
            self.assertIn(tip[:7], rows["tool:recall"]["detail"])

            # Without the tip that was read from GitHub the row is unknown, never current:  a local
            # origin/main ref is never enough.
            with mock.patch.object(doctor, "MAC_RUNTIME", repo):
                report = doctor.Report()
                doctor.check_mac_copies(report)
            rows = {r["check"]: r for r in report.rows}
            self.assertEqual(
                (rows["tool:recall"]["state"], rows["tool:recall"]["status"]), ("unknown", "WARN")
            )

            # An older copy of one file is stale, and the row names the command that fixes it.
            self.touch("apps/fleet-rag/fleet_rag/core.py", "v0")
            with mock.patch.object(doctor, "MAC_RUNTIME", repo):
                report = doctor.Report()
                doctor.check_mac_copies(report, tip=tip)
            rows = {r["check"]: r for r in report.rows}
            self.assertEqual(
                (rows["tool:recall"]["state"], rows["tool:recall"]["status"]), ("stale", "FAIL")
            )
            self.assertIn("install-fleet-rag.sh", rows["tool:recall"]["detail"])

    def test_the_tip_is_the_one_read_from_github_and_the_head_is_the_runtime(self):
        with mock.patch.dict(os.environ, {"PATH": GIT_PATH}):
            repo = Path(self.tmp.name) / "runtime"
            tip = self.managed_runtime(repo)
            with mock.patch.object(doctor, "MAC_RUNTIME", repo):
                # The tip is the one that was read,  and the head is the managed runtime's own.
                self.assertEqual(doctor.mac_copy_revision(tip=tip), {"tip": tip, "head": tip})
                # No tip read means no tip:  a local origin/main ref is never enough.
                self.assertEqual(doctor.mac_copy_revision(), {"tip": None, "head": tip})
            # A Mac with no managed runtime has no revision at all.
            with mock.patch.object(doctor, "MAC_RUNTIME", Path(self.tmp.name) / "nothing"):
                self.assertEqual(doctor.mac_copy_revision(tip=tip), {"tip": tip, "head": None})


class MacLayoutTests(ReportAndRunTests):
    """OPS-1095:  the Mac's runtime layout is what its own commands run.

    A Mac that also carries a fleet-cli release checkout (the server's layout, retired on the Mac
    since 2026-10-19) used to be judged server-style:  the runtime row asked for systemctl, the
    Mac's own command-link rows never ran, and the catalogs were judged in the leftover checkout.
    The layout now follows the host's own commands, and the leftover earns a row of its own.
    """

    def managed(self) -> None:
        """A managed runtime on the disk:  the tree the Mac's commands run."""
        self.rt_dir.mkdir(parents=True, exist_ok=True)
        (self.rt_dir / ".git").write_text("gitdir: x\n")

    def release_checkout(self) -> Path:
        """A fleet-cli release checkout left on the Mac:  the server's layout."""
        path = self.home / ".local/share/fleet-cli/repo/.git"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def command_link(self, command: str, script: str, target: Path) -> Path:
        """A command on the Mac:  a symlink to the script that runs it."""
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("#!/bin/sh\nexit 0\n")
        link = self.home / ".local/bin" / command
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, link)
        return link

    def rules(self) -> list:
        return [(("rev-parse", "HEAD"), (0, TIP + "\n")), (("launchctl",), (113, ""))]

    def test_a_mac_with_a_release_checkout_is_judged_by_its_own_commands(self):
        self.managed()
        self.release_checkout()
        self.command_link("simple-chat", "simple-chat", self.rt_dir / "scripts/simple-chat")
        text, _ = self.run_doctor(["--json", "--no-network"], self.rules(), host="mac")
        rows = {r["check"]: r for r in json.loads(text)["checks"]}
        runtime = rows["runtime"]
        # The Mac's own runtime, never the server's systemctl instruction.
        self.assertNotIn("systemctl", runtime["detail"])
        self.assertEqual(runtime["installed"], TIP)
        # The Mac's own command rows run.
        self.assertIn("tool:simple-chat", rows)
        # And the leftover earns a row of its own instead of hijacking the report.
        leftover = rows["runtime-layout:release-checkout"]
        self.assertEqual(leftover["status"], "WARN")
        self.assertIn("unused", leftover["detail"])

    def test_the_platform_letter_link_may_run_the_hosts_hook_wrapper(self):
        # install.sh leaves the host's own wrapper alone (AFC-564):  it sets the registry settings
        # every hook needs and then runs the runtime's script, so it runs the runtime too.
        self.managed()
        self.command_link("simple-chat", "simple-chat", self.rt_dir / "scripts/simple-chat")
        wrapper = self.home / ".local/libexec/simple-tools-hooks/platform-letter"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(
            "#!/bin/sh\nexec " + str(self.rt_dir / "scripts/platform-letter") + ' "$@"\n'
        )
        wrapper.chmod(0o755)
        os.symlink(wrapper, self.home / ".local/bin/platform-letter")
        text, _ = self.run_doctor(["--json", "--no-network"], self.rules(), host="mac")
        rows = {r["check"]: r for r in json.loads(text)["checks"]}
        row = rows["tool:platform-letter"]
        self.assertNotEqual(row["status"], "FAIL")
        self.assertIn("hook wrapper", row["detail"])

    def test_the_layout_follows_the_commands_and_not_the_disk(self):
        self.managed()
        self.release_checkout()
        self.command_link("simple-chat", "simple-chat", self.rt_dir / "scripts/simple-chat")
        self.assertEqual(doctor.mac_runtime_layout(), "managed")
        # A command that runs the release checkout says the host runs the release.
        (self.home / ".local/bin/simple-chat").unlink()
        release = self.home / ".local/share/fleet-cli/current/scripts/simple-chat"
        release.parent.mkdir(parents=True, exist_ok=True)
        release.write_text("#!/bin/sh\nexit 0\n")
        os.symlink(release, self.home / ".local/bin/simple-chat")
        self.assertEqual(doctor.mac_runtime_layout(), "release")

    def test_a_managed_runtime_without_a_git_directory_is_still_managed(self):
        # A managed runtime published as a plain file copy has no .git, and its commands still point
        # at it.  The commands are the evidence, so the copy is mac-style and not a release layout.
        (self.rt_dir / "scripts").mkdir(parents=True, exist_ok=True)
        self.command_link("simple-chat", "simple-chat", self.rt_dir / "scripts/simple-chat")
        self.assertFalse((self.rt_dir / ".git").exists())
        self.assertEqual(doctor.mac_runtime_layout(), "managed")
        # With no command to answer and no managed runtime at all, the host runs the release layout.
        (self.home / ".local/bin/simple-chat").unlink()
        self.assertEqual(doctor.mac_runtime_layout(), "release")


class ServerStatusTests(HomeCase):
    """The server's doctor carries the collector's report, and the Mac keeps it beside its own."""

    run_doctor = ReportAndRunTests.run_doctor
    CONFIGURED = (("ssh", "-G"), (0, "user root\nhostname 192.0.2.10\n"))

    def status(self, **overrides):
        status = {
            "schemaVersion": 1,
            "tool": "fleet-server-status",
            "generatedAt": "2026-10-28T15:00:00Z",
            "host": "server",
            "coolify": [],
            "processes": [],
            "files": [],
            "hostMetrics": {"cpuCount": 4, "disks": []},
            "services": [],
            "filesSummary": {"found": 0, "limit": 200, "truncated": False},
        }
        status.update(overrides)
        return status

    def status_path(self):
        return self.home / doctor.SERVER_STATUS_RELATIVE

    def write_status(self, text):
        path = self.status_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if isinstance(text, str) else json.dumps(text))
        return path

    def server_answer(self, status):
        doc = {"ok": True, "checks": [], "schemaVersion": 1, "host": "server"}
        if status is not None:
            doc["serverStatus"] = status
        return (("BatchMode=yes",), (0, json.dumps(doc).encode()))

    def test_the_server_json_carries_a_valid_status(self):
        self.write_status(self.status())
        text, _ = self.run_doctor(["--json", "--no-network", "--no-registry"])
        doc = json.loads(text)
        self.assertEqual(doc["serverStatus"], self.status())
        # The doctor's own contract is unchanged beside it.
        self.assertEqual((doc["schemaVersion"], doc["host"]), (1, "server"))
        self.assertIsInstance(doc["checks"], list)

    def test_nightly_linear_status_survives_the_doctor_relay(self):
        linear = {
            "schemaVersion": 1,
            "finishedAt": 1797523200,
            "result": "ok",
            "nightlyResult": "ok",
            "observedSeat": "BF-ORACLE",
        }
        status = self.status(nightlyLinearIngest=linear)
        self.write_status(status)
        text, _ = self.run_doctor(["--json", "--no-network", "--no-registry"])
        outgoing = json.loads(text)["serverStatus"]
        self.assertEqual(outgoing["nightlyLinearIngest"], linear)
        self.status_path().unlink()
        report = self.home / ".local/state/fleet-tools/report.json"
        self.run_doctor(
            ["--no-network", "--no-registry", "--remote", "fleet-tools-ro", "--write", str(report)],
            [self.CONFIGURED, self.server_answer(outgoing)],
            host="mac",
        )
        self.assertEqual(json.loads(self.status_path().read_text()), status)
        self.assertEqual(stat.S_IMODE(self.status_path().stat().st_mode), 0o600)
        self.assertNotIn("serverStatus", json.loads(report.read_text())["hosts"][1])

    def test_the_server_json_leaves_out_a_status_that_is_not_one(self):
        too_big = self.status(files=[{"path": "x" * 1024}] * 600)
        for text in (
            None,  # no file at all
            "not json",
            "[1, 2]",
            json.dumps(self.status(tool="something-else")),
            json.dumps({"schemaVersion": 1}),
            json.dumps(too_big),
        ):
            if text is None:
                self.assertFalse(self.status_path().exists())
            else:
                self.write_status(text)
            out, _ = self.run_doctor(["--json", "--no-network", "--no-registry"])
            self.assertNotIn("serverStatus", json.loads(out), (text or "")[:40])

    def test_only_the_server_and_only_json_carry_it(self):
        self.write_status(self.status())
        text, _ = self.run_doctor(["--json", "--no-network", "--no-registry"], host="mac")
        self.assertNotIn("serverStatus", json.loads(text))
        text, _ = self.run_doctor(["--no-network", "--no-registry", "--write", "-"])
        self.assertNotIn("serverStatus", json.loads(text)["hosts"][0])

    def test_the_mac_writes_a_valid_status_privately_and_drops_it_from_the_report(self):
        report = self.home / ".local/state/fleet-tools/report.json"
        rules = [self.CONFIGURED, self.server_answer(self.status())]
        self.run_doctor(
            ["--no-network", "--no-registry", "--remote", "fleet-tools-ro", "--write", str(report)],
            rules,
            host="mac",
        )
        combined = json.loads(report.read_text())
        server = combined["hosts"][1]
        self.assertTrue(server["reachable"])
        self.assertNotIn("serverStatus", server)
        path = self.status_path()
        self.assertEqual(json.loads(path.read_text()), self.status())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        # Atomic:  no temporary file is left beside the reports (AFC-576 adds the app-process one).
        self.assertEqual(
            sorted(p.name for p in path.parent.iterdir()),
            ["app-processes.json", "report.json", "server-status.json"],
        )

    def test_the_mac_drops_an_invalid_status_and_keeps_the_previous_file(self):
        report = self.home / ".local/state/fleet-tools/report.json"
        previous = self.write_status(self.status(host="before"))
        for status in (
            self.status(tool="other"),
            ["not", "an", "object"],
            "a string",
            self.status(files=[{"path": "x" * 1024}] * 600),
        ):
            rules = [self.CONFIGURED, self.server_answer(status)]
            self.run_doctor(
                [
                    "--no-network",
                    "--no-registry",
                    "--remote",
                    "fleet-tools-ro",
                    "--write",
                    str(report),
                ],
                rules,
                host="mac",
            )
            server = json.loads(report.read_text())["hosts"][1]
            self.assertTrue(server["reachable"])
            self.assertNotIn("serverStatus", server)
            self.assertEqual(json.loads(previous.read_text())["host"], "before")

    def test_printing_the_report_strips_the_status_and_writes_nothing(self):
        rules = [self.CONFIGURED, self.server_answer(self.status())]
        text, _ = self.run_doctor(
            ["--no-network", "--no-registry", "--remote", "fleet-tools-ro", "--write", "-"],
            rules,
            host="mac",
        )
        self.assertNotIn("serverStatus", json.loads(text)["hosts"][1])
        self.assertFalse(self.status_path().exists())

    def test_an_unreachable_server_writes_nothing(self):
        server = doctor.unreachable_server("no route")
        server["serverStatus"] = self.status()
        self.assertFalse(doctor.keep_server_status(server, self.status_path()))
        self.assertNotIn("serverStatus", server)
        self.assertFalse(self.status_path().exists())
        self.assertFalse(doctor.keep_server_status(None, self.status_path()))
        self.assertFalse(doctor.keep_server_status({"reachable": True}, self.status_path()))

    def test_a_write_that_fails_never_fails_the_doctor(self):
        blocked = self.home / "blocked"
        blocked.write_text("a file where the folder should be")
        server = {"reachable": True, "serverStatus": self.status()}
        self.assertFalse(doctor.keep_server_status(server, blocked / "server-status.json"))

    def test_the_answer_bound_leaves_room_for_the_status(self):
        self.assertGreaterEqual(
            doctor.MAX_REMOTE_BYTES, 1024 * 1024 + 2 * doctor.MAX_SERVER_STATUS_BYTES
        )
        self.assertEqual(doctor.MAX_SERVER_STATUS_BYTES, 512 * 1024)

    def test_a_status_with_too_many_nodes_is_refused(self):
        many = self.status(processes=[{"pid": n} for n in range(doctor.MAX_REMOTE_NODES // 2)])
        self.assertFalse(doctor.server_status_valid(many))
        self.assertTrue(doctor.server_status_valid(self.status()))

    def test_a_deeply_nested_status_file_is_left_out_without_a_crash(self):
        # Within 512 KiB, but past the parser's recursion limit:  --json still prints a document.
        self.write_status("[" * 200000)
        out, _ = self.run_doctor(["--json", "--no-network", "--no-registry"])
        doc = json.loads(out)
        self.assertNotIn("serverStatus", doc)
        self.assertIsInstance(doc["checks"], list)
        self.assertIsNone(doctor.read_server_status(self.status_path()))

    def timer_row(self, minutes_old, linger, user="root"):
        linger_dir = self.home / "linger"
        linger_dir.mkdir(exist_ok=True)
        if linger:
            (linger_dir / user).touch()
        stamp = doctor.parse_utc(self.status()["generatedAt"])
        report = doctor.Report()
        doctor.check_server_status_timer(
            report,
            self.status_path(),
            clock=lambda: stamp + minutes_old * 60,
            user=user,
            linger_dir=linger_dir,
        )
        return report.row("updater:fleet-server-status.timer")

    def test_the_collector_timer_row(self):
        row = self.timer_row(10, linger=True)
        self.assertEqual((row["state"], row["status"]), ("absent", "OK"))
        self.write_status(self.status())
        row = self.timer_row(10, linger=True)
        self.assertEqual((row["state"], row["status"]), ("current", "OK"))
        # Fresh, but the timer stops when the last session closes.
        (self.home / "linger/root").unlink()
        row = self.timer_row(10, linger=False)
        self.assertEqual((row["state"], row["status"]), ("unknown", "WARN"))
        self.assertIn("loginctl enable-linger root", row["reason"])
        # Past Muster's window:  stale, and the linger hint when it is the likely cause.
        row = self.timer_row(60, linger=False)
        self.assertEqual((row["state"], row["status"]), ("stale", "FAIL"))
        self.assertIn("enable-linger", row["reason"])
        row = self.timer_row(60, linger=True)
        self.assertEqual((row["state"], row["status"]), ("stale", "FAIL"))
        self.assertNotIn("enable-linger", row["reason"])
        self.write_status("[" * 5000)
        row = self.timer_row(10, linger=True)
        self.assertEqual((row["state"], row["status"]), ("stale", "FAIL"))


class SentryAlertRowTests(unittest.TestCase):
    """AFC-1083:  a Sentry monitor with no alert route to Zulip is a failing row."""

    def row(self, found=None, error=None, host="server", network=True):
        def read(env):
            if error:
                raise error
            return found

        report = doctor.Report()
        doctor.check_sentry_alerts(report, host, {}, network=network, read=read)
        return next((r for r in report.rows if r["check"] == doctor.SENTRY_ALERTS_CHECK), None)

    def found(self, uncovered=(), listener=""):
        return mock.Mock(monitors=7, uncovered=tuple(uncovered), listener=listener)

    def test_full_coverage_is_ok(self):
        row = self.row(self.found())
        self.assertEqual((row["status"], row["state"]), ("OK", "current"))

    def test_an_uncovered_or_renamed_monitor_fails_by_name(self):
        row = self.row(self.found(("a", "b", "c", "d", "e", "f"), "the listener's monitor is gone"))
        self.assertEqual(row["status"], "FAIL")
        self.assertIn("the listener's monitor is gone", row["reason"])
        self.assertIn("a, b, c, d and 2 more", row["reason"])

    def test_an_unread_sentry_is_unknown_and_quotes_no_foreign_message(self):
        row = self.row(error=ValueError("response body text"))
        self.assertEqual((row["status"], row["state"]), ("WARN", "unknown"))
        self.assertNotIn("response body", row["reason"])
        said = self.row(error=doctor.SentryReadUnavailable("the store is unavailable (no-token)"))
        self.assertIn("no-token", said["reason"])

    def test_a_refused_token_fails_so_it_is_posted(self):
        for status in (401, 403):
            row = self.row(error=doctor.SentryTokenRejected(status))
            self.assertEqual((row["status"], row["state"]), ("FAIL", "missing"))
            self.assertIn(
                f"Sentry refused SENTRY_MONITOR_READ_TOKEN (HTTP {status})", row["reason"]
            )

    def test_the_read_turns_only_a_refusal_into_a_refused_token(self):
        sys.path.insert(0, str(HERE / "cron-monitor-audit"))
        self.addCleanup(sys.path.remove, str(HERE / "cron-monitor-audit"))
        from cron_monitor_audit import coverage
        from cron_monitor_audit.errors import AuditError, SentryForbidden, SentryRejected

        client = mock.Mock(ENV_READ_PATHS="PATHS")
        client.token_from_store.return_value = ("synthetic-service-token", "ok")
        client.fetch_project.return_value = {doctor.SENTRY_READ_NAME: "synthetic-read-token"}
        for raised, expected in (
            (SentryRejected("refused"), doctor.SentryTokenRejected),
            (SentryForbidden("refused"), doctor.SentryTokenRejected),
            (AuditError("Sentry monitor list timed out"), AuditError),
        ):
            with (
                mock.patch.object(doctor, "shared_client", return_value=client),
                mock.patch.object(coverage, "read", side_effect=raised),
                self.assertRaises(expected),
            ):
                doctor.sentry_monitor_coverage({})

    def test_a_refused_token_is_posted_once_across_an_unread_run(self):
        sent = []

        def runner(argv, **kwargs):
            sent.append((next(word for word in argv if word in ("post", "edit")), argv[-1]))
            return subprocess.CompletedProcess(argv, 0, json.dumps({"id": 4101}), "")

        def report(error=None):
            made = doctor.Report()

            def read(env):
                if error:
                    raise error
                return self.found()

            doctor.check_sentry_alerts(made, "server", {}, read=read)
            return made

        refused = doctor.SentryTokenRejected(401)
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.object(doctor, "STATE", Path(folder) / "state.json"),
        ):
            for run in (refused, refused, ValueError("no network"), refused, None):
                doctor.post_changes(report(run), runner)
        self.assertEqual([verb for verb, _ in sent], ["post", "edit", "edit", "post"])
        self.assertIn("every check passes again", sent[-1][1])

    def test_only_a_server_run_with_network_asks(self):
        self.assertIsNone(self.row(self.found(), host="mac"))
        self.assertIsNone(self.row(self.found(), network=False))

    def test_the_watched_listener_monitor_is_the_one_the_listener_sends(self):
        sys.path.insert(0, str(HERE / "cron-monitor-audit"))
        self.addCleanup(sys.path.remove, str(HERE / "cron-monitor-audit"))
        from cron_monitor_audit import coverage

        heartbeat = (HERE / "simple_tools/heartbeat.py").read_text(encoding="utf-8")
        prefix = heartbeat.split('MONITOR_PREFIX = "', 1)[1].split('"', 1)[0]
        self.assertEqual(coverage.LISTENER_MONITOR, prefix + "server")


class CredentialRenewalRowTests(unittest.TestCase):
    """AFC-1089:  the renewal job's failures become FAIL rows with fixed words."""

    def rows(self, doc, now=1_800_000_000, host="server"):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / doctor.RENEWAL_RELATIVE
            path.parent.mkdir(parents=True)
            if doc is not None:
                path.write_text(json.dumps(doc))
            report = doctor.Report()
            with mock.patch.object(doctor, "HOME", Path(d)):
                doctor.check_credential_renewal(report, host, now)
        return {r["check"]: (r["status"], r["detail"]) for r in report.rows}

    def test_no_status_is_a_warning_and_the_mac_has_no_rows(self):
        self.assertEqual(self.rows(None)["credential-renewal:job"][0], "WARN")
        self.assertEqual(self.rows(None, host="mac"), {})

    def test_a_stale_status_fails(self):
        rows = self.rows({"checked_at": 1_800_000_000 - 40 * 3600, "rows": []})
        self.assertEqual(rows["credential-renewal:job"][0], "FAIL")

    def test_failures_and_warnings_read_the_same_every_run(self):
        doc = {
            "checked_at": 1_800_000_000,
            "rows": [
                {"credential": "operator-linear-app-token", "renewable": True, "status": "failed"},
                {
                    "credential": "infisical-service-token:a",
                    "renewable": False,
                    "status": "failed",
                    "outcome": "expires in 3 days",
                },
                {
                    "credential": "infisical-service-token:b",
                    "renewable": False,
                    "status": "warning",
                },
                {"credential": "infisical-service-token:c", "renewable": False, "status": "ok"},
            ],
        }
        rows = self.rows(doc)
        self.assertEqual(rows["credential-renewal:job"][0], "OK")
        self.assertEqual(rows["credential-renewal:operator-linear-app-token"][0], "FAIL")
        self.assertEqual(rows["credential-renewal:infisical-service-token:a"][0], "FAIL")
        self.assertNotIn("3", rows["credential-renewal:infisical-service-token:a"][1])
        self.assertEqual(rows["credential-renewal:infisical-service-token:b"][0], "WARN")
        self.assertNotIn("credential-renewal:infisical-service-token:c", rows)

    def test_reasons_and_malformed_rows(self):
        doc = {
            "checked_at": 1_800_000_000,
            "rows": [
                {
                    "credential": "signin:codex",
                    "renewable": False,
                    "status": "failed",
                    "why": "signed_out",
                },
                {
                    "credential": "registry-token:x:1",
                    "renewable": False,
                    "status": "warning",
                    "why": "short_grant",
                },
                {
                    "credential": "signin:claude",
                    "renewable": False,
                    "status": "warning",
                    "why": "check_failed",
                },
                {
                    "credential": "registry-token:y:2",
                    "renewable": False,
                    "status": "warning",
                    "why": "unreadable_expiry",
                },
                {
                    "credential": "own-token:a-ro",
                    "renewable": False,
                    "status": "failed",
                    "why": "rejected",
                },
                {
                    "credential": "own-token:b-ro",
                    "renewable": False,
                    "status": "warning",
                    "why": "probe_unknown",
                },
                {"credential": "broken", "status": "failed"},
                "not a row",
            ],
        }
        rows = self.rows(doc)
        self.assertEqual(
            rows["credential-renewal:own-token:a-ro"],
            ("FAIL", "its service rejects it, so it must be replaced"),
        )
        self.assertEqual(
            rows["credential-renewal:own-token:b-ro"],
            ("WARN", "its check with its service did not finish"),
        )
        self.assertEqual(
            rows["credential-renewal:signin:claude"],
            ("FAIL", "its sign-in status check did not finish"),
        )
        self.assertEqual(
            rows["credential-renewal:registry-token:y:2"],
            ("WARN", "the registry calls it live but states no readable expiry"),
        )
        self.assertEqual(rows["credential-renewal:signin:codex"][0], "FAIL")
        self.assertIn("signed out", rows["credential-renewal:signin:codex"][1])
        self.assertEqual(rows["credential-renewal:registry-token:x:1"][0], "WARN")
        self.assertEqual(rows["credential-renewal:status-file"][0], "FAIL")
        self.assertNotIn("credential-renewal:broken", rows)


class ListenerRowTests(unittest.TestCase):
    """AFC-1083:  a listener that is down is named, and the owner is tagged once."""

    def row(self, *answers, host="server", confirm=True):
        """The row for these docker answers, one per reading, and how many times it waited."""
        left, waits = list(answers), []

        def runner(argv, **kwargs):
            self.assertEqual(argv[:3], ["docker", "ps", "--all"])
            answer = left.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            code, out = answer
            return subprocess.CompletedProcess(argv, code, out, "")

        report = doctor.Report()
        doctor.check_listener(report, host, runner, confirm=confirm, sleep=waits.append)
        self.assertEqual(left, [], "every answer was read")
        return report.row(doctor.LISTENER_CHECK), len(waits)

    def test_a_healthy_listener_is_read_once(self):
        row, waits = self.row((0, "running\tUp 3 hours (healthy)\n"))
        self.assertEqual((row["status"], row["state"], waits), ("OK", "current", 0))

    def test_a_crash_loop_fails_and_its_text_does_not_change(self):
        first, waits = self.row(
            (0, "restarting\tRestarting (3) 2 seconds ago\n"),
            (0, "restarting\tRestarting (3) 47 seconds ago\n"),
            (0, "restarting\tRestarting (3) 30 seconds ago\n"),
        )
        later, _ = self.row(
            (0, "restarting\tRestarting (3) 9 seconds ago\n"),
            (0, "restarting\tRestarting (3) 54 seconds ago\n"),
            (0, "restarting\tRestarting (3) 41 seconds ago\n"),
        )
        self.assertEqual((first["status"], waits), ("FAIL", 2))
        self.assertEqual(first["detail"], later["detail"])

    def test_a_missing_or_unhealthy_container_fails(self):
        self.assertEqual(self.row((0, ""), (0, ""), (0, ""))[0]["status"], "FAIL")
        sick = (0, "running\tUp 2 minutes (unhealthy)\n")
        self.assertEqual(self.row(sick, sick, sick)[0]["status"], "FAIL")

    def test_only_a_healthy_reading_clears_a_failure(self):
        down = (0, "exited\tExited (1) 4 seconds ago\n")
        starting = (0, "running\tUp 2 seconds (health: starting)\n")
        for later in ([(1, "")], [subprocess.TimeoutExpired("docker", 30)], [starting, starting]):
            row, _ = self.row(down, *later)
            self.assertEqual(
                (row["status"], row["reason"]), ("FAIL", "its container is exited"), later
            )
        healthy = (0, "running\tUp 40 seconds (healthy)\n")
        self.assertEqual(self.row(down, starting, healthy)[0]["status"], "OK")

    def test_a_deploy_is_not_a_failure(self):
        row, waits = self.row((0, ""), (0, "running\tUp 20 seconds (healthy)\n"))
        self.assertEqual((row["status"], waits), ("OK", 1))
        starting = (0, "running\tUp 5 seconds (health: starting)\n")
        self.assertEqual(self.row(starting, starting, starting)[0]["status"], "WARN")

    def test_docker_that_cannot_be_read_is_never_called_a_dead_listener(self):
        for answer in (FileNotFoundError("docker"), (1, "")):
            row, waits = self.row(answer)
            self.assertEqual((row["status"], waits), ("WARN", 0), "a second reading cannot help")

    def test_an_answer_of_another_shape_is_never_called_healthy(self):
        for out in (
            "running\n",
            "running\t\n",
            "running\tExited (1) 2 seconds ago\n",
            "asleep\tUp 3 hours\n",
            "running\tUp 3 hours (healthy)\nrunning\tUp 3 hours (healthy)\n",
        ):
            row, waits = self.row((0, out))
            self.assertEqual((row["status"], waits), ("WARN", 0), out)

    def test_a_run_that_does_not_post_never_waits(self):
        row, waits = self.row((0, "restarting\tRestarting (3) 2 seconds ago\n"), confirm=False)
        self.assertEqual((row["status"], waits), ("FAIL", 0))

    def test_only_the_server_has_the_row(self):
        self.assertEqual(self.row(host="mac"), (None, 0))

    def test_the_owner_is_tagged_when_it_goes_down_and_not_again(self):
        sent = []

        def runner(argv, **kwargs):
            sent.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps({"id": 4101}), "")

        down = doctor.Report()
        down.add(doctor.LISTENER_CHECK, "FAIL", "the Zulip listener:  its container is restarting")
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.object(doctor, "STATE", Path(folder) / "state.json"),
        ):
            self.assertTrue(doctor.post_changes(down, runner))
            self.assertFalse(doctor.post_changes(down, runner))
            self.assertTrue(doctor.post_changes(doctor.Report(), runner))
        bodies = [argv[-1] for argv in sent]
        self.assertEqual(len(bodies), 2)
        self.assertTrue(bodies[0].startswith(doctor.OWNER_MENTION))
        self.assertNotIn(doctor.OWNER_MENTION, bodies[1])

    def test_another_check_changing_during_the_outage_does_not_tag_again(self):
        sent = []

        def runner(argv, **kwargs):
            sent.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps({"id": 4101}), "")

        def report(*others):
            made = doctor.Report()
            made.add(doctor.LISTENER_CHECK, "FAIL", "the Zulip listener:  its container is exited")
            for name in others:
                made.add(name, "FAIL", "behind")
            return made

        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.object(doctor, "STATE", Path(folder) / "state.json"),
        ):
            doctor.post_changes(report(), runner)
            doctor.post_changes(report("tool:gh"), runner)
            doctor.post_changes(doctor.Report(), runner)
            doctor.post_changes(report(), runner)
        bodies = [argv[-1] for argv in sent]
        self.assertEqual(
            [doctor.OWNER_MENTION in body for body in bodies], [True, False, False, True]
        )
        self.assertEqual(
            [doctor.LISTENER_DOWN in body for body in bodies], [True, True, False, True]
        )

    def test_a_tagged_post_that_may_be_lost_is_sent_again(self):
        down = doctor.Report()
        down.add(doctor.LISTENER_CHECK, "FAIL", "the Zulip listener:  its container is exited")
        sent = []

        def runner(argv, **kwargs):
            sent.append(argv[-1])
            if len(sent) == 1:
                raise subprocess.TimeoutExpired(argv, 60)
            if len(sent) == 2:
                return subprocess.CompletedProcess(argv, 6, "", "outcome unknown")
            return subprocess.CompletedProcess(argv, 0, json.dumps({"id": 4101}), "")

        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.object(doctor, "STATE", Path(folder) / "state.json"),
        ):
            told = [doctor.post_changes(down, runner) for _ in range(4)]
        self.assertEqual(told, [False, False, True, False])
        self.assertEqual([doctor.OWNER_MENTION in body for body in sent], [True, True, True])

    def test_an_unreadable_docker_does_not_end_an_outage(self):
        sent = []

        def runner(argv, **kwargs):
            sent.append(argv[-1])
            return subprocess.CompletedProcess(argv, 0, json.dumps({"id": 4101}), "")

        def report(status):
            made = doctor.Report()
            made.add(doctor.LISTENER_CHECK, status, f"the Zulip listener:  {status}")
            return made

        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.object(doctor, "STATE", Path(folder) / "state.json"),
        ):
            self.assertFalse(doctor.post_changes(report("WARN"), runner), "no outage yet")
            for status in ("FAIL", "WARN", "OK", "WARN"):
                doctor.post_changes(report(status), runner)
        self.assertEqual(
            ["every check passes again" in body for body in sent], [False, False, True]
        )

    def test_an_edit_leaves_the_tag_as_it_was(self):
        sent = []

        def runner(argv, **kwargs):
            sent.append((next(word for word in argv if word in ("post", "edit")), argv[-1]))
            return subprocess.CompletedProcess(argv, 0, json.dumps({"id": 4101}), "")

        def report(words, *others):
            made = doctor.Report()
            made.add(
                doctor.LISTENER_CHECK, "FAIL", f"the Zulip listener:  its container is {words}"
            )
            for name in others:
                made.add(name, "FAIL", "behind")
            return made

        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.object(doctor, "STATE", Path(folder) / "state.json"),
        ):
            doctor.post_changes(report("restarting"), runner)
            doctor.post_changes(report("exited"), runner)
            doctor.post_changes(report("missing"), runner)
            doctor.post_changes(report("missing", "tool:gh"), runner)
            doctor.post_changes(report("exited", "tool:gh"), runner)
        self.assertEqual(
            [(verb, doctor.OWNER_MENTION in body) for verb, body in sent],
            [("post", True), ("edit", True), ("edit", True), ("post", False), ("edit", False)],
        )

    def test_another_failure_tags_nobody(self):
        sent = []

        def runner(argv, **kwargs):
            sent.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps({"id": 4101}), "")

        other = doctor.Report()
        other.add("tool:gh", "FAIL", "behind")
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.object(doctor, "STATE", Path(folder) / "state.json"),
        ):
            doctor.post_changes(other, runner)
        self.assertNotIn(doctor.OWNER_MENTION, sent[0][-1])


class NotesServiceTests(unittest.TestCase):
    """AFC-486:  the Notes rows Muster shows (category `service`)."""

    PRINT = "gui/501/com.jay.operator-notes-runner = {\n\tstate = running\n\truns = 3\n\tlast exit code = 0\n}\n"
    NOW = 1_800_000_000.0

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.state = root / "notes-runner.json"
        self.log = root / "apple-notes-actions.jsonl"
        for name, value in (("NOTES_RUNNER_STATE", self.state), ("NOTES_ACTION_LOG", self.log)):
            patcher = mock.patch.object(doctor, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def iso(self, seconds_ago):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.NOW - seconds_ago))

    def rows(self, host, answer=(0, PRINT), health=None, network=True):
        report = doctor.Report()
        doctor.check_notes(
            report,
            host,
            {},
            fake_runner([(("launchctl", "print"), answer)]),
            network=network,
            health=health or (lambda env: {}),
            clock=lambda: self.NOW,
        )
        return {row["check"]: row for row in report.rows}

    def test_a_runner_that_is_not_loaded_fails(self):
        rows = self.rows("mac", answer=(113, ""))
        self.assertEqual(
            (rows["notes:runner"]["status"], rows["notes:runner"]["category"]), ("FAIL", "service")
        )

    def test_a_loaded_runner_that_polls_is_current_and_a_silent_one_is_stale(self):
        self.state.write_text(json.dumps({"last_poll_at": self.iso(30), "handled": 4}))
        self.assertEqual(self.rows("mac")["notes:runner"]["state"], "current")
        self.state.write_text(
            json.dumps({"last_poll_at": self.iso(3600), "last_error": "unavailable: x"})
        )
        row = self.rows("mac")["notes:runner"]
        self.assertEqual((row["status"], row["state"]), ("WARN", "stale"))
        self.assertIn("last error", row["detail"])

    def test_the_action_log_row_reports_unsent_lines(self):
        self.assertEqual(self.rows("mac")["notes:action-log"]["state"], "unknown")  # no log yet
        self.log.write_text('{"id":"a","ts":"2026-10-22T10:00:00Z"}\n')
        self.state.write_text(
            json.dumps(
                {
                    "last_poll_at": self.iso(10),
                    "log": {"offset": 0},
                    "log_shipped_at": self.iso(7200),
                }
            )
        )
        self.assertEqual(self.rows("mac")["notes:action-log"]["state"], "stale")
        size = self.log.stat().st_size
        self.state.write_text(
            json.dumps(
                {
                    "last_poll_at": self.iso(10),
                    "log": {"inode": self.log.stat().st_ino, "offset": size},
                    "log_shipped_at": self.iso(60),
                }
            )
        )
        self.assertEqual(self.rows("mac")["notes:action-log"]["state"], "current")

    def test_unsent_bytes_are_counted_from_the_file_the_cursor_names(self):
        # The cursor can sit in a rotated copy (a send that failed after a rotation):  the rest of that copy and the
        # whole newer log are unsent, however small the new log is.
        rotated = self.log.with_name(self.log.name + ".1")
        rotated.write_text("x" * 3999 + "\n")
        self.log.write_text("y" * 99 + "\n")
        cursor = {"inode": rotated.stat().st_ino, "offset": 1000}
        self.state.write_text(
            json.dumps(
                {
                    "last_poll_at": self.iso(10),
                    "log": cursor,
                    "log_shipped_at": self.iso(7200),
                    "last_error": "log:  unavailable: the Operator notes API could not be reached",
                    "last_error_at": self.iso(60),
                }
            )
        )
        row = self.rows("mac")["notes:action-log"]
        self.assertEqual(row["state"], "stale")
        self.assertIn("%d bytes not yet sent" % (4000 - 1000 + 100), row["detail"])
        self.assertIn("last error (60 s ago)", row["detail"])
        # A cursor that names no kept file:  the runner sends every kept file again, so all of it counts.
        self.state.write_text(
            json.dumps({"log": {"inode": -1, "offset": 50}, "log_shipped_at": self.iso(7200)})
        )
        self.assertIn("4100 bytes not yet sent", self.rows("mac")["notes:action-log"]["detail"])
        # A file cut short in place (shorter than the cursor):  the runner finds its place again, so all of it counts.
        self.state.write_text(
            json.dumps(
                {
                    "log": {"inode": self.log.stat().st_ino, "offset": 500},
                    "log_shipped_at": self.iso(7200),
                }
            )
        )
        self.assertIn("4100 bytes not yet sent", self.rows("mac")["notes:action-log"]["detail"])

    def test_a_torn_tail_and_an_old_or_unrelated_error_are_not_reported_as_waiting(self):
        self.log.write_text(
            '{"id":"a","ts":"2026-10-22T10:00:00Z"}\n{"id":"b","ts":'
        )  # the last line torn
        whole = len('{"id":"a","ts":"2026-10-22T10:00:00Z"}\n')
        state = {
            "last_poll_at": self.iso(10),
            "log": {"inode": self.log.stat().st_ino, "offset": whole},
            "log_shipped_at": self.iso(7200),
            "last_error": "log:  unavailable: x",
            "last_error_at": self.iso(9000),  # before the last send
        }
        self.state.write_text(json.dumps(state))
        self.assertEqual(self.rows("mac")["notes:action-log"]["state"], "current")
        self.log.write_text(self.log.read_text() + "1}\n")  # finished:  now one line waits
        self.state.write_text(json.dumps(state))
        row = self.rows("mac")["notes:action-log"]
        self.assertEqual(row["state"], "stale")
        self.assertNotIn("last error", row["detail"])  # the only error is older than the last send
        self.state.write_text(
            json.dumps(dict(state, last_error="internal: a claim", last_error_at=self.iso(60)))
        )
        self.assertNotIn(
            "last error", self.rows("mac")["notes:action-log"]["detail"]
        )  # not from shipping the log
        # A torn tail longer than the doctor's first look back (64 KiB) is still left out.
        self.log.write_text('{"id":"a","ts":"2026-10-22T10:00:00Z"}\n' + "z" * 100_000)
        self.state.write_text(
            json.dumps(dict(state, log={"inode": self.log.stat().st_ino, "offset": whole}))
        )
        self.assertEqual(self.rows("mac")["notes:action-log"]["state"], "current")

    def test_a_line_written_moments_ago_is_not_late_however_long_ago_the_last_send(self):
        # A quiet Mac sends nothing for hours;  a line it writes now waits only for the runner's next pass (25 s).
        self.log.write_text('{"id":"a","ts":"2026-10-22T10:00:00Z"}\n')
        os.utime(self.log, (self.NOW - 20, self.NOW - 20))
        self.state.write_text(
            json.dumps(
                {
                    "last_poll_at": self.iso(5),
                    "log": {"offset": 0},
                    "log_shipped_at": self.iso(7200),
                }
            )
        )
        self.assertEqual(self.rows("mac")["notes:action-log"]["state"], "current")
        os.utime(
            self.log, (self.NOW - 600, self.NOW - 600)
        )  # written ten minutes ago and still not sent
        self.assertEqual(self.rows("mac")["notes:action-log"]["state"], "stale")

    def test_the_doctor_counts_the_copies_the_script_keeps(self):
        from simple_tools import notes as N

        self.assertEqual(doctor.NOTES_LOG_ROTATIONS, N.ACTION_LOG_ROTATIONS)

    def test_the_server_reads_the_queue_health(self):
        fresh = {
            "queued": 1,
            "running": 0,
            "oldest_queued_seconds": 20,
            "runner_polled_at": self.iso(10),
        }
        self.assertEqual(
            self.rows("server", health=lambda env: fresh)["notes:queue"]["status"], "OK"
        )
        silent = dict(fresh, runner_polled_at=None)
        self.assertEqual(
            self.rows("server", health=lambda env: silent)["notes:queue"]["state"], "stale"
        )
        backlog = dict(fresh, oldest_queued_seconds=4000)
        self.assertIn(
            "waited", self.rows("server", health=lambda env: backlog)["notes:queue"]["detail"]
        )

    def test_a_failed_probe_is_a_row_never_a_crash(self):
        class Refused(Exception):
            def __init__(self, code):
                super().__init__(code)
                self.code, self.message = code, "x"

        def raises(code):
            def health(env):
                raise Refused(code)

            return health

        self.assertEqual(
            self.rows("server", health=raises("not_configured"))["notes:queue"]["status"], "WARN"
        )
        self.assertEqual(
            self.rows("server", health=raises("unavailable"))["notes:queue"]["status"], "FAIL"
        )
        self.assertEqual(self.rows("server", network=False)["notes:queue"]["state"], "unknown")


class CodeRootTests(unittest.TestCase):
    """The doctor finds the integration checkouts through the canonical roots.

    The owner removed the /root aliases on 2026-10-25, so the doctor reads the
    roots the fleet names in the environment and keeps the copy under the home
    as the fallback.
    """

    def make_repo(self, root: Path, name: str) -> Path:
        repo = root / name
        (repo / ".git").mkdir(parents=True)
        return repo

    def test_a_configured_root_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "configured"
            repo = self.make_repo(root, "Fixture-Repo")
            with mock.patch.dict(
                os.environ, {"FLEET_CODE_ROOT": str(root), "FLEET_SERVER_VOLUME": ""}
            ):
                self.assertEqual(doctor.find_repo("Fixture-Repo"), repo)

    def test_the_volume_the_host_names_is_used_next(self):
        with tempfile.TemporaryDirectory() as tmp:
            volume = Path(tmp) / "volume"
            repo = self.make_repo(volume / "Code", "Fixture-Repo-2")
            with (
                mock.patch.dict(
                    os.environ, {"FLEET_CODE_ROOT": "", "FLEET_SERVER_VOLUME": str(volume)}
                ),
                mock.patch.object(doctor, "SERVER_CODE_ROOTS", ()),
                mock.patch.object(doctor, "HOME", Path(tmp) / "home"),
            ):
                self.assertEqual(doctor.find_repo("Fixture-Repo-2"), repo)

    def test_the_copy_under_the_home_is_the_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            repo = self.make_repo(home / "Code", "Fixture-Repo")
            with (
                mock.patch.dict(os.environ, {"FLEET_CODE_ROOT": "", "FLEET_SERVER_VOLUME": ""}),
                mock.patch.object(doctor, "SERVER_CODE_ROOTS", ()),
                mock.patch.object(doctor, "HOME", home),
            ):
                self.assertEqual(doctor.find_repo("Fixture-Repo"), repo)

    def test_a_host_with_no_root_and_no_alias_finds_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.dict(os.environ, {"FLEET_CODE_ROOT": "", "FLEET_SERVER_VOLUME": ""}),
                mock.patch.object(doctor, "SERVER_CODE_ROOTS", ()),
                mock.patch.object(doctor, "HOME", Path(tmp) / "home"),
            ):
                self.assertIsNone(doctor.find_repo("Fixture-Repo"))

    def test_a_root_named_with_a_tilde_is_expanded_against_the_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            repo = self.make_repo(home / "trees", "Fixture-Repo")
            with (
                mock.patch.dict(
                    os.environ, {"FLEET_CODE_ROOT": "~/trees", "FLEET_SERVER_VOLUME": ""}
                ),
                mock.patch.object(doctor, "SERVER_CODE_ROOTS", ()),
                mock.patch.object(doctor, "HOME", home),
            ):
                self.assertEqual(doctor.find_repo("Fixture-Repo"), repo)

    def test_a_relative_root_is_joined_onto_the_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            repo = self.make_repo(home / "trees", "Fixture-Repo")
            with (
                mock.patch.dict(
                    os.environ, {"FLEET_CODE_ROOT": "trees", "FLEET_SERVER_VOLUME": ""}
                ),
                mock.patch.object(doctor, "SERVER_CODE_ROOTS", ()),
                mock.patch.object(doctor, "HOME", home),
            ):
                self.assertEqual(doctor.find_repo("Fixture-Repo"), repo)

    def test_the_volume_may_be_named_with_a_tilde(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            repo = self.make_repo(home / "vol" / "Code", "Fixture-Repo-2")
            with (
                mock.patch.dict(
                    os.environ, {"FLEET_CODE_ROOT": "", "FLEET_SERVER_VOLUME": "~/vol"}
                ),
                mock.patch.object(doctor, "SERVER_CODE_ROOTS", ()),
                mock.patch.object(doctor, "HOME", home),
            ):
                self.assertEqual(doctor.find_repo("Fixture-Repo-2"), repo)

    def test_a_relative_volume_is_joined_onto_the_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            repo = self.make_repo(home / "vol" / "Code", "Fixture-Repo-2")
            with (
                mock.patch.dict(os.environ, {"FLEET_CODE_ROOT": "", "FLEET_SERVER_VOLUME": "vol"}),
                mock.patch.object(doctor, "SERVER_CODE_ROOTS", ()),
                mock.patch.object(doctor, "HOME", home),
            ):
                self.assertEqual(doctor.find_repo("Fixture-Repo-2"), repo)

    def test_as_root_a_root_another_user_can_write_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "planted"
            repo = self.make_repo(root, "Fixture-Repo")
            fake = mock.Mock(st_uid=1000, st_mode=stat.S_IFDIR | 0o755)
            real_stat = os.stat
            with (
                mock.patch.dict(
                    os.environ, {"FLEET_CODE_ROOT": str(root), "FLEET_SERVER_VOLUME": ""}
                ),
                mock.patch.object(doctor, "SERVER_CODE_ROOTS", ()),
                mock.patch.object(
                    doctor.os,
                    "stat",
                    side_effect=lambda p, *a, **k: (
                        fake if p == str(root) else real_stat(p, *a, **k)
                    ),
                ),
            ):
                # As root the doctor runs nothing out of a tree another user can write.
                self.assertIsNone(doctor.find_repo("Fixture-Repo", euid=0))
                # As that user, the tree is its own and is searched.
                self.assertEqual(doctor.find_repo("Fixture-Repo", euid=1000), repo)

    def test_the_warning_names_every_root_that_was_searched(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            report = doctor.Report()
            with (
                mock.patch.dict(
                    os.environ, {"FLEET_CODE_ROOT": str(home), "FLEET_SERVER_VOLUME": ""}
                ),
                mock.patch.object(doctor, "SERVER_CODE_ROOTS", ()),
                mock.patch.object(doctor, "HOME", home),
            ):
                doctor.check_checkouts(report, network=False, host="server")
            detail = report.row(f"checkout:{doctor.REPOS[0]}")["detail"]
            self.assertIn(str(home), detail)
            self.assertIn(str(home / "Code"), detail)

    def test_the_roots_are_reported_once_each(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            with (
                mock.patch.dict(
                    os.environ,
                    {"FLEET_CODE_ROOT": str(home / "Code"), "FLEET_SERVER_VOLUME": ""},
                ),
                mock.patch.object(doctor, "SERVER_CODE_ROOTS", ()),
                mock.patch.object(doctor, "HOME", home),
            ):
                roots = doctor.code_roots()
            self.assertEqual(roots, [home / "Code"])


class PlacementWatchTests(unittest.TestCase):
    def run_check(self, content: str | None, *, age: float = 0.0) -> list[dict]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "status.json"
            if content is not None:
                path.write_text(content, encoding="utf-8")
            report = doctor.Report()
            now = (path.stat().st_mtime if content is not None else time.time()) + age
            doctor.check_placement_watch(report, status_path=path, now=now)
            return report.rows

    def test_no_row_until_it_is_installed(self) -> None:
        self.assertEqual(self.run_check(None), [])

    def test_a_healthy_run_is_ok(self) -> None:
        rows = self.run_check(json.dumps({"ok": True, "findings": 3, "new": 1}))
        self.assertEqual((rows[0]["check"], rows[0]["status"]), ("placement-watch", "OK"))
        self.assertIn("3 findings", rows[0]["detail"])

    def test_a_quiet_watcher_fails(self) -> None:
        rows = self.run_check(json.dumps({"ok": True}), age=4 * 3600)
        self.assertEqual(rows[0]["status"], "FAIL")
        self.assertIn("4 hours", rows[0]["detail"])

    def test_a_failing_watcher_fails_with_its_reason(self) -> None:
        rows = self.run_check(json.dumps({"ok": False, "errors": ["simple-board file: exit 1"]}))
        self.assertEqual(rows[0]["status"], "FAIL")
        self.assertIn("simple-board", rows[0]["detail"])

    def test_garbage_is_a_warning(self) -> None:
        self.assertEqual(self.run_check("{nope")[0]["status"], "WARN")

    def test_a_watcher_held_in_dry_run_has_a_row_that_says_so(self) -> None:
        rows = self.run_check(json.dumps({"ok": True, "held": True, "findings": 34, "new": 34}))
        self.assertEqual((rows[0]["check"], rows[0]["status"]), ("placement-watch", "WARN"))
        self.assertIn("held in dry run", rows[0]["detail"])
        self.assertIn("34 findings", rows[0]["detail"])

    def test_a_held_row_says_when_the_watcher_last_acted(self) -> None:
        rows = self.run_check(
            json.dumps({"ok": True, "held": True, "last_acting_run": "2026-11-04T20:00:00+00:00"})
        )
        self.assertIn("last acting run 2026-11-04", rows[0]["detail"])

    def test_a_held_watcher_that_has_stopped_is_still_stale(self) -> None:
        rows = self.run_check(json.dumps({"ok": True, "held": True}), age=4 * 3600)
        self.assertEqual(rows[0]["status"], "FAIL")

    def test_an_unreadable_external_root_is_partial_not_clean_and_not_a_failure(self) -> None:
        rows = self.run_check(
            json.dumps(
                {
                    "ok": False,
                    "coverage": "external-unreadable",
                    "errors": [],
                    "findings": 9,
                    "held": True,
                }
            )
        )
        self.assertEqual(rows[0]["status"], "WARN")
        self.assertIn("partial", rows[0]["detail"])
        self.assertIn("held in dry run", rows[0]["detail"])

    def test_a_filing_error_outranks_an_unreadable_root(self) -> None:
        rows = self.run_check(
            json.dumps(
                {
                    "ok": False,
                    "coverage": "external-unreadable",
                    "errors": ["simple-board file: exit 1"],
                }
            )
        )
        self.assertEqual(rows[0]["status"], "FAIL")


class HoldUntilFixedTests(unittest.TestCase):
    """AFC-1103:  alerts that hold, notices told once, wake rows, the listener run and crashes."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.dir = Path(self.folder.name)
        for name, value in (
            ("STATE", self.dir / "state.json"),
            ("NOTICE_STATE", self.dir / "notices.json"),
            ("UNKNOWN_STATE", self.dir / "unknown.json"),
            ("CRASH_STATE", self.dir / "crash.json"),
            ("LISTENER_CRASH_STATE", self.dir / "listener-crash.json"),
        ):
            patcher = mock.patch.object(doctor, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sent = []

    def runner(self, argv, **kwargs):
        self.sent.append(argv[-1])
        return subprocess.CompletedProcess(argv, 0, json.dumps({"id": 4101}), "")

    def renewal(self, rows):
        path = self.dir / doctor.RENEWAL_RELATIVE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"checked_at": 1_800_000_000, "rows": rows}))
        report = doctor.Report()
        with mock.patch.object(doctor, "HOME", self.dir):
            doctor.check_credential_renewal(report, "server", 1_800_000_000)
        return report

    def test_new_reasons_have_their_own_words(self):
        report = self.renewal(
            [
                {
                    "credential": "registry-token:a:1",
                    "renewable": False,
                    "status": "failed",
                    "why": "expired_live",
                },
                {
                    "credential": "linear-mirror",
                    "renewable": False,
                    "status": "failed",
                    "why": "mirror_down",
                },
                {
                    "credential": "renewal-run",
                    "renewable": False,
                    "status": "failed",
                    "why": "crashed",
                },
                {
                    "credential": "own-token:b",
                    "renewable": False,
                    "status": "failed",
                    "why": "probe_unknown",
                    "repeated": True,
                },
                {"credential": "certificate:front", "renewable": False, "status": "warning"},
                {
                    "credential": "linear-mirror-held",
                    "renewable": False,
                    "status": "failed",
                    "why": "mirror_unreadable",
                    "held": True,
                },
            ]
        )
        rows = {r["check"]: (r["status"], r["detail"]) for r in report.rows}
        prefix = doctor.RENEWAL_PREFIX
        self.assertEqual(rows[prefix + "registry-token:a:1"][0], "FAIL")
        self.assertIn("expired", rows[prefix + "registry-token:a:1"][1])
        self.assertIn("mirror is not running", rows[prefix + "linear-mirror"][1])
        self.assertIn("crashed", rows[prefix + "renewal-run"][1])
        self.assertEqual(rows[prefix + "own-token:b"][0], "FAIL")
        self.assertEqual(rows[prefix + "certificate:front"][0], "WARN")
        # A failure held through an unfinished reading is still a FAIL, never a warning.
        self.assertEqual(rows[prefix + "linear-mirror-held"][0], "FAIL")
        self.assertIn("failing before", rows[prefix + "linear-mirror-held"][1])
        self.assertEqual(report.notices, {prefix + "certificate:front"})

    def test_the_job_is_stale_after_two_missed_runs(self):
        path = self.dir / doctor.RENEWAL_RELATIVE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"checked_at": 1_800_000_000 - 4 * 3600, "rows": []}))
        report = doctor.Report()
        with mock.patch.object(doctor, "HOME", self.dir):
            doctor.check_credential_renewal(report, "server", 1_800_000_000)
        self.assertEqual(report.row("credential-renewal:job")["status"], "FAIL")

    def test_a_notice_is_told_once_and_again_only_after_it_went_away(self):
        def report(*names):
            made = doctor.Report()
            for name in names:
                made.add(name, "WARN", "expires within 30 days and code cannot renew it")
                made.notices.add(name)
            return made

        self.assertTrue(doctor.post_notices(report("a"), self.runner))
        self.assertFalse(doctor.post_notices(report("a"), self.runner))
        self.assertTrue(doctor.post_notices(report("a", "b"), self.runner))
        self.assertFalse(doctor.post_notices(report(), self.runner))
        self.assertTrue(doctor.post_notices(report("a"), self.runner))
        self.assertEqual(len(self.sent), 3)
        self.assertNotIn(doctor.OWNER_MENTION, "".join(self.sent))
        self.assertIn("- b:", self.sent[1])
        self.assertNotIn("- a:", self.sent[1])

    def test_an_unread_sentry_check_fails_after_hours(self):
        def report():
            made = doctor.Report()
            made.add(
                doctor.SENTRY_ALERTS_CHECK, "WARN", "Sentry alert routes could not be read:  X"
            )
            return made

        now = 1_800_000_000
        for hours, expected in ((0, "WARN"), (3, "WARN"), (6, "FAIL")):
            made = report()
            doctor.escalate_unknown(made, now + hours * 3600)
            self.assertEqual(made.rows[0]["status"], expected, hours)
        ok = doctor.Report()
        ok.add(doctor.SENTRY_ALERTS_CHECK, "OK", "fine")
        doctor.escalate_unknown(ok, now + 7 * 3600)
        made = report()
        doctor.escalate_unknown(made, now + 8 * 3600)
        self.assertEqual(made.rows[0]["status"], "WARN")

    def test_the_listener_run_keeps_the_other_standing_failures(self):
        standing = doctor.Report()
        standing.add("tool:gh", "FAIL", "behind: by 2")
        standing.add("credential-renewal:registry-token:x:1", "FAIL", "expires within 7 days")
        doctor.post_changes(standing, self.runner)
        fresh = doctor.Report()
        fresh.add(doctor.LISTENER_CHECK, "OK", "the Zulip listener:  its container is running")
        merged = doctor.standing_report(fresh)
        self.assertFalse(doctor.post_changes(merged, self.runner))  # nothing changed:  no post
        self.assertEqual(len(self.sent), 1)
        down = doctor.Report()
        down.add(doctor.LISTENER_CHECK, "FAIL", "the Zulip listener:  its container is exited")
        self.assertTrue(doctor.post_changes(doctor.standing_report(down), self.runner))
        self.assertIn("tool:gh: behind: by 2", self.sent[-1])
        self.assertTrue(self.sent[-1].startswith(doctor.OWNER_MENTION))

    def test_wake_rows_name_failing_seats_and_old_holds(self):
        state = self.dir / "cl"
        (state / "pending").mkdir(parents=True)
        now = 1_800_000_000
        receipts = [{"at": now - 60 * i, "status": "dead", "delivered": False} for i in range(6)]
        receipts.append({"at": now - 3 * 86400, "status": "delivered", "delivered": True})
        (state / "wakes.jsonl").write_text("".join(json.dumps(r) + "\n" for r in receipts))
        service = mock.Mock(BUILDERS={"CLAUDE": None, "CODEX": None})
        service.seat_state = lambda seat, env: state if seat == "CLAUDE" else self.dir / "none"
        router = mock.Mock()
        router.read_held = lambda path, at: (
            [{"age_seconds": 2 * 86400}, {"age_seconds": 60}] if path == state else []
        )
        report = doctor.Report()
        with mock.patch.object(doctor, "_wake_tools", return_value=(service, router)):
            doctor.check_wake_router(report, "server", now)
            doctor.check_wake_router(doctor.Report(), "mac", now)
        rows = {r["check"]: r for r in report.rows}
        self.assertEqual(set(rows), {"wakes:CLAUDE:failing", "wakes:CLAUDE:held"})
        self.assertIn("none delivered", rows["wakes:CLAUDE:failing"]["detail"])
        self.assertEqual({r["status"] for r in rows.values()}, {"WARN"})
        self.assertEqual(report.notices, set(rows))

    def test_a_host_whose_sign_in_was_refused_is_named_at_once(self):
        # AFC-1115:  wakes held for a host's model sign-in name that host, whatever their age.
        state = self.dir / "cl"
        (state / "pending").mkdir(parents=True)
        (state / "wakes.jsonl").write_text("")
        now = 1_800_000_000
        service = mock.Mock(BUILDERS={"CLAUDE": None})
        service.seat_state = lambda seat, env: state
        held = [
            {"age_seconds": 60, "reason": "host-sign-in-needed", "host": "mac"},
            # Over a day old, and still only the sign-in row:  a person does not route it.
            {"age_seconds": 2 * 86400, "reason": "host-sign-in-needed", "host": "mac"},
            {"age_seconds": 60, "reason": "host-sign-in-needed", "host": "Not A Host"},
            {"age_seconds": 60, "reason": "chat-only-in-app"},
        ]
        router = mock.Mock(HELD_SIGN_IN="host-sign-in-needed", read_held=lambda path, at: held)
        report = doctor.Report()
        with mock.patch.object(doctor, "_wake_tools", return_value=(service, router)):
            doctor.check_wake_router(report, "server", now)
        rows = {r["check"]: r for r in report.rows}
        self.assertEqual(set(rows), {"wakes:CLAUDE:sign-in:mac", "wakes:CLAUDE:sign-in:unknown"})
        self.assertIn("refused on the mac host", rows["wakes:CLAUDE:sign-in:mac"]["detail"])
        self.assertEqual(report.notices, set(rows))

    def test_receipts_are_read_back_to_the_window_start_past_one_block(self):
        log = self.dir / "wakes.jsonl"
        now = 1_800_000_000
        pad = "x" * 200
        rows = [{"at": now - 2 * 86400, "status": "dead"}]
        rows += [{"at": now - 3600 + i, "status": "dead", "pad": pad} for i in range(400)]
        log.write_text("".join(json.dumps(r) + "\n" for r in rows))
        with mock.patch.object(doctor, "WAKE_LOG_BLOCK", 4096):
            got = doctor.recent_receipts(log, now - 86400)
        self.assertEqual(len(got), 400)

    def test_a_handover_without_proof_counts_as_delivered(self):
        state = self.dir / "cl"
        state.mkdir()
        now = 1_800_000_000
        receipts = [{"at": now - 60 * i, "status": "dead", "delivered": False} for i in range(6)]
        receipts.append({"at": now - 30, "status": "delivered", "delivered": None})
        (state / "wakes.jsonl").write_text("".join(json.dumps(r) + "\n" for r in receipts))
        service = mock.Mock(BUILDERS={"CLAUDE": None})
        service.seat_state = lambda seat, env: state
        router = mock.Mock(read_held=lambda path, at: [])
        report = doctor.Report()
        with mock.patch.object(doctor, "_wake_tools", return_value=(service, router)):
            doctor.check_wake_router(report, "server", now)
        self.assertNotIn("none delivered", report.rows[0]["detail"])

    def release(self, sha, at, unit_sha=None, made=None):
        """A router install under self.dir:  releases/<sha> made at `made` (default `at`),
        `current` pointed there at `at`, and the unit runs releases/<unit_sha or sha>."""
        base = self.dir / ".local/share/afc-wake-router"
        folder = base / "releases" / sha
        folder.mkdir(parents=True, exist_ok=True)
        os.utime(folder, (made or at, made or at))
        link = base / "current"
        if link.is_symlink():
            link.unlink()
        link.symlink_to(f"releases/{sha}")
        os.utime(link, (at, at), follow_symlinks=False)
        unit = self.dir / doctor.WAKE_ROUTER_UNIT
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(
            f"ExecStart=%h/.local/share/afc-wake-router/releases/{unit_sha or sha}"
            "/scripts/simple-chat wake-router serve\n"
        )

    def wake_rows(self, now, receipts):
        state = self.dir / "cl"
        state.mkdir(exist_ok=True)
        (state / "wakes.jsonl").write_text("".join(json.dumps(r) + "\n" for r in receipts))
        service = mock.Mock(BUILDERS={"CLAUDE": None})
        service.seat_state = lambda seat, env: state
        router = mock.Mock(read_held=lambda path, at: [])
        report = doctor.Report()
        with (
            mock.patch.object(doctor, "_wake_tools", return_value=(service, router)),
            mock.patch.object(doctor, "HOME", self.dir),
        ):
            doctor.check_wake_router(report, "server", now)
        return {r["check"]: r for r in report.rows}

    def test_dead_wakes_count_only_since_the_running_release_went_live(self):
        now = 1_800_000_000
        old_dead = [{"at": now - 7200 - 60 * i, "status": "dead"} for i in range(6)]
        new_dead = [{"at": now - 60 * i, "status": "dead"} for i in range(6)]
        sha, other = "a" * 40, "b" * 40
        # A release that went live an hour ago:  the dead wakes before it are not counted.
        self.release(sha, now - 3600)
        self.assertEqual(self.wake_rows(now, old_dead), {})
        rows = self.wake_rows(now, old_dead + new_dead)
        self.assertIn(
            "since the running wake router release went live",
            rows["wakes:CLAUDE:failing"]["detail"],
        )
        # A release older than the window, or a link the unit does not run, keeps the whole day.
        self.release(sha, now - 3 * 86400)
        self.assertIn(
            "in the last day", self.wake_rows(now, old_dead)["wakes:CLAUDE:failing"]["detail"]
        )
        self.release(sha, now - 3600, unit_sha=other)
        self.assertIn("wakes:CLAUDE:failing", self.wake_rows(now, old_dead))

    def test_a_restart_of_the_same_release_keeps_the_count(self):
        # A restart rewrites nothing the doctor reads:  the link keeps the time it was pointed.
        now = 1_800_000_000
        self.release("c" * 40, now - 3 * 86400)
        (self.dir / doctor.WAKE_ROUTER_UNIT).touch()  # a daemon-reload or a restart
        dead = [{"at": now - 7200 - 60 * i, "status": "dead"} for i in range(6)]
        self.assertIn("wakes:CLAUDE:failing", self.wake_rows(now, dead))
        self.assertIsNone(doctor.wake_release_since(self.dir / "nowhere"))

    def test_pointing_current_at_the_same_release_again_keeps_the_count(self):
        # A failed upgrade's rollback points `current` back at the release it was running:  the
        # link's time moves, the release folder's does not, so the count does not restart.
        now = 1_800_000_000
        self.release("d" * 40, at=now - 600, made=now - 3 * 86400)
        self.assertEqual(doctor.wake_release_since(self.dir), now - 3 * 86400)
        dead = [{"at": now - 7200 - 60 * i, "status": "dead"} for i in range(6)]
        self.assertIn(
            "in the last day", self.wake_rows(now, dead)["wakes:CLAUDE:failing"]["detail"]
        )

    def test_a_secret_shaped_notice_name_is_withheld_so_the_others_are_posted(self):
        made = doctor.Report()
        for name in ("credential-renewal:plain", "credential-renewal:SHAPEDLIKEASECRET"):
            made.add(name, "WARN", "expires within 30 days and code cannot renew it")
            made.notices.add(name)
        with mock.patch.object(doctor, "_looks_secret", lambda text: "SHAPEDLIKEASECRET" in text):
            self.assertTrue(doctor.post_notices(made, self.runner))
        self.assertIn("- credential-renewal:plain:", self.sent[0])
        self.assertNotIn("SHAPEDLIKEASECRET", self.sent[0])
        self.assertIn(doctor.NOTICE_WITHHELD, self.sent[0])
        told = json.loads(doctor.NOTICE_STATE.read_text())["told"]
        self.assertEqual(len(told), 2)

    def test_a_refused_post_is_sent_once_and_left_untold(self):
        # The sender's exit 3 covers every refusal (binding, preflight, API, scan), so the doctor
        # never guesses the cause:  one send, and the notices wait for the next run.
        made = doctor.Report()
        made.add(
            "credential-renewal:plain", "WARN", "expires within 30 days and code cannot renew it"
        )
        made.notices.add("credential-renewal:plain")

        def runner(argv, **kwargs):
            self.sent.append(argv[-1])
            return subprocess.CompletedProcess(argv, 3, "", "")

        with mock.patch.object(doctor, "_looks_secret", lambda text: False):
            self.assertFalse(doctor.post_notices(made, runner))
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(doctor.NOTICE_STATE.exists())

    def test_a_long_notice_list_stays_under_the_senders_limit(self):
        names = [f"credential-renewal:token-{i:04d}" for i in range(400)]
        rows = {
            name: {"detail": "expires within 30 days and code cannot renew it"} for name in names
        }
        with mock.patch.object(doctor, "_looks_secret", lambda text: False):
            lines = doctor.notice_lines(names, rows)
        self.assertLess(len("\n".join(lines)), 10000 - 200)
        self.assertTrue(lines[-1].startswith("- and "))

    def test_the_real_scanner_is_what_judges_a_line(self):
        self.assertFalse(
            doctor._looks_secret("- wakes:CLAUDE:failing: has had repeated failed wake deliveries")
        )

    def test_an_unloadable_wake_router_escalates_like_other_unread_watches(self):
        self.assertIn("wakes:router", doctor.UNKNOWN_ESCALATE)

    def test_a_standing_line_with_no_known_check_is_kept(self):
        doctor.STATE.parent.mkdir(parents=True, exist_ok=True)
        doctor.STATE.write_text(json.dumps({"failing": ["tool:gh: behind: by 2"]}))
        fresh = doctor.Report()
        fresh.add(doctor.LISTENER_CHECK, "OK", "fine")
        merged = doctor.standing_report(fresh)
        self.assertIn(("tool:gh", "FAIL"), [(r["check"], r["status"]) for r in merged.rows])

    def test_a_crash_is_posted_once_and_exits_70(self):
        with (
            mock.patch.object(doctor, "run", side_effect=KeyError("a value")),
            mock.patch.object(doctor.subprocess, "run", side_effect=self.runner),
        ):
            self.assertEqual(doctor.main(["--post"]), doctor.CRASHED)
            self.assertEqual(doctor.main(["--post"]), doctor.CRASHED)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("crashed (KeyError)", self.sent[0])
        self.assertNotIn("a value", self.sent[0])
        # The 10-minute listener run never reaches the crashed checks, so it keeps the record.
        with mock.patch.object(doctor, "run", return_value=(doctor.Report(), 0)):
            doctor.main(["--listener-only", "--post"])
        self.assertTrue(doctor.CRASH_STATE.exists())
        # A listener-run crash of the same kind is told on its own record, never hidden.
        with (
            mock.patch.object(doctor, "run", side_effect=KeyError("a value")),
            mock.patch.object(doctor.subprocess, "run", side_effect=self.runner),
        ):
            self.assertEqual(doctor.main(["--listener-only", "--post"]), doctor.CRASHED)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("(listener run)", self.sent[1])
        self.assertIn("(hourly run)", self.sent[0])
        self.assertTrue(doctor.LISTENER_CRASH_STATE.exists())
        with mock.patch.object(doctor, "run", return_value=(doctor.Report(), 0)):
            doctor.main(["--post"])
        self.assertFalse(doctor.CRASH_STATE.exists())
        self.assertTrue(doctor.LISTENER_CRASH_STATE.exists())  # a full run leaves it alone
        with mock.patch.object(doctor, "run", return_value=(doctor.Report(), 0)):
            doctor.main(["--listener-only", "--post"])
        self.assertFalse(doctor.LISTENER_CRASH_STATE.exists())
        # Cleared, so the same listener crash is told again.
        with (
            mock.patch.object(doctor, "run", side_effect=KeyError("a value")),
            mock.patch.object(doctor.subprocess, "run", side_effect=self.runner),
        ):
            doctor.main(["--listener-only", "--post"])
            doctor.main(["--listener-only", "--post"])
        self.assertEqual(len(self.sent), 3)


if __name__ == "__main__":
    unittest.main()
