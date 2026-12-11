"""Shared cadence and private credential binding without network or real sleeps."""
import os
import contextlib
import io
import fcntl
from pathlib import Path
import tempfile
import sys
import stat
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from fleet_lanes import code_main_sync as sync
from fleet_lanes import code_mirror_credentials as credentials


class LoopTests(unittest.TestCase):
    def test_sweep_command_forwards_remainder_without_parsing_or_logging(self):
        command = [sys.executable, "private-sentinel", "--dry-run", "--loop"]
        proc = mock.Mock(returncode=0)
        proc.communicate.return_value = (b"", b"")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sync, "run_loop", side_effect=lambda run: run()), mock.patch.object(sync.subprocess, "Popen", return_value=proc) as popen:
            self.assertEqual(sync.main(["--loop", "--sweep-command", *command], env={"FLEET_LANE_GUARD_STATE_DIR":tmp}), 0)
        self.assertEqual(popen.call_args.args[0], command)
        self.assertIs(popen.call_args.kwargs["shell"], False)
        self.assertEqual(popen.call_args.kwargs["stdout"], sync.subprocess.PIPE)
        self.assertEqual(popen.call_args.kwargs["stderr"], sync.subprocess.PIPE)
        proc.communicate.assert_called_once_with(timeout=sync.SWEEP_KILL_S)

    def test_only_strict_counter_summary_survives_malicious_adjacent_output(self):
        summary = "summary: updated=0 current=17 would_update=0 skipped=0 failed=0"
        raw = "\n".join(["private-sentinel", "2026-11-13T08:05:21+00:00 "+summary,
                          summary+" private-sentinel", "private-sentinel "+summary,
                          summary.replace("current=17", "current=1000000"),
                          summary.replace("failed=0", "failed=-1")]).encode()
        proc = mock.Mock(returncode=0)
        proc.communicate.return_value = (raw, summary.encode()+b" private-sentinel")
        with mock.patch.object(sync.subprocess, "Popen", return_value=proc), mock.patch.object(sync, "log") as log:
            self.assertEqual(sync.run_sweep_command([sys.executable]),0)
        log.assert_called_once_with(summary)

    def test_invalid_sweep_command_combinations_are_rejected(self):
        cases = [["--sweep-command", sys.executable], ["--loop", "--dry-run", "--sweep-command", sys.executable], ["--print-interval", "--sweep-command", sys.executable], ["--loop", "--sweep-command"], ["--loop", "--sweep-command", "relative-private-sentinel"]]
        for argv in cases:
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit) as raised:
                sync.main(argv)
            self.assertEqual(raised.exception.code, 2)
            self.assertNotIn("private-sentinel", error.getvalue())

    def test_sweep_failure_keeps_cadence_without_reflecting_child_output(self):
        output, error = io.StringIO(), io.StringIO()
        sleeps = []
        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 2:
                raise KeyboardInterrupt
        proc_fail = mock.Mock(returncode=-15)
        proc_fail.communicate.return_value = (b"private-sentinel", b"private-sentinel")
        proc_timeout = mock.Mock()
        proc_timeout.communicate.side_effect = sync.subprocess.TimeoutExpired(["x"], 120)
        with mock.patch.object(sync.subprocess, "Popen", side_effect=[proc_fail, OSError("private-sentinel"), proc_timeout]) as popen, contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            self.assertEqual(sync.run_sweep_command([sys.executable, "private-sentinel"]), -15)
            self.assertEqual(sync.run_sweep_command([sys.executable, "private-sentinel"]), 127)
            self.assertEqual(sync.run_sweep_command([sys.executable, "private-sentinel"]), 124)
        self.assertEqual(popen.call_count, 3)
        proc_timeout.terminate.assert_called_once()
        self.assertIn("exit=-15", error.getvalue())
        self.assertIn("exit=127", error.getvalue())
        self.assertIn("exit=124", error.getvalue())
        self.assertNotIn("private-sentinel", output.getvalue()+error.getvalue())

    def test_duplicate_loop_never_reads_or_runs_a_sweep(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_dir = Path(tmp)/"code-main-sync-scheduler.lock"
            os.mkdir(lock_dir, 0o700)
            try:
                with mock.patch.object(sync, "run_loop") as loop, mock.patch.object(sync, "process_repo") as sweep:
                    self.assertEqual(sync.main(["--loop"], env={"FLEET_LANE_GUARD_STATE_DIR":tmp}), 0)
                loop.assert_not_called()
                sweep.assert_not_called()
            finally:
                os.rmdir(lock_dir)

    def test_print_failure_has_no_stdout(self):
        output, error = io.StringIO(), io.StringIO()
        with mock.patch.object(sync, "read_interval", side_effect=ValueError("private-sentinel")), contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            self.assertEqual(sync.main(["--print-interval"]), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("read-failed", error.getvalue())
        self.assertNotIn("private-sentinel", error.getvalue())

    def test_print_interval_does_not_start_a_sweep(self):
        output = io.StringIO()
        with mock.patch.object(sync, "read_interval", return_value=300), mock.patch.object(sync, "process_repo") as run, contextlib.redirect_stdout(output):
            self.assertEqual(sync.main(["--print-interval"]), 0)
        self.assertEqual(output.getvalue(), "300\n")
        run.assert_not_called()

    def test_changes_and_outage_keep_last_accepted_interval(self):
        reads = iter([300, 600, ValueError("private-error"), 900])
        sleeps, runs = [], []
        def read():
            value = next(reads)
            if isinstance(value, Exception):
                raise value
            return value
        def sleep(value):
            sleeps.append(value)
            if len(sleeps) == 4:
                raise KeyboardInterrupt
        with mock.patch.object(sync, "log") as log:
            self.assertEqual(sync.run_loop(lambda: runs.append(True), read, sleep), 0)
        self.assertEqual(sleeps, [300, 600, 600, 900])
        self.assertEqual(len(runs), 4)
        self.assertNotIn("private-error", str(log.call_args_list))

    def test_no_first_trusted_value_means_no_sweep_or_sleep(self):
        for value in (None, 29, 86401, True):
            run, sleep = mock.Mock(), mock.Mock()
            with mock.patch.object(sync, "log"):
                self.assertEqual(sync.run_loop(run, lambda: value, sleep), 1)
            run.assert_not_called()
            sleep.assert_not_called()

    def test_the_limits_add_up(self):
        """AFC-957:  start-up, a full budget and the margin fit inside the kill, and the budget holds a git call and a reconcile."""
        self.assertGreaterEqual(sync.SWEEP_KILL_S, 2 * (sync.TIMEOUT + sync.RECONCILE_TIMEOUT_S))
        self.assertEqual(sync.SWEEP_BUDGET_S + sync.STARTUP_ALLOWANCE_S + sync.SWEEP_MARGIN_S, sync.SWEEP_KILL_S)
        self.assertGreater(sync.SWEEP_BUDGET_S, sync.TIMEOUT + sync.RECONCILE_TIMEOUT_S)
        self.assertGreaterEqual(sync.STARTUP_ALLOWANCE_S, 100)
        # Past the deadline:  a clone in flight finishes its git calls inside the grace (each later call gets one
        # second, and a clone makes about a dozen), then the Zulip post (20 seconds at most) and the files are written.
        self.assertLess(sync.GIT_GRACE_S + 15 * 1 + 20, sync.SWEEP_MARGIN_S)

    def test_the_child_gets_an_absolute_deadline_before_the_kill(self):
        proc = mock.Mock(returncode=0)
        proc.communicate.return_value = (b"", b"")
        before = time.time()
        with mock.patch.object(sync.subprocess, "Popen", return_value=proc) as popen:
            self.assertEqual(sync.run_sweep_command([sys.executable]), 0)
        after = time.time()
        env = popen.call_args.kwargs["env"]
        deadline = float(env[sync.ENV_SWEEP_DEADLINE])
        self.assertGreaterEqual(deadline, before + sync.SWEEP_KILL_S - sync.SWEEP_MARGIN_S - 1)
        self.assertLessEqual(deadline, after + sync.SWEEP_KILL_S - sync.SWEEP_MARGIN_S + 1)
        self.assertEqual(env.get("PATH"), os.environ.get("PATH"), "the host bootstrap keeps its environment")
        proc.communicate.assert_called_once_with(timeout=sync.SWEEP_KILL_S)

    def test_a_kill_is_logged_with_its_elapsed_seconds_and_never_the_command(self):
        proc = mock.Mock()
        proc.communicate.side_effect = sync.subprocess.TimeoutExpired(["private-sentinel"], sync.SWEEP_KILL_S)
        ticks = iter([1000.0, 1000.0 + sync.SWEEP_KILL_S + 4.6])
        output, error = io.StringIO(), io.StringIO()
        with mock.patch.object(sync.subprocess, "Popen", return_value=proc), \
                mock.patch.object(sync, "_clock", side_effect=lambda: next(ticks)), \
                mock.patch.object(sync, "_terminate_process_group") as terminate, \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            self.assertEqual(sync.run_sweep_command([sys.executable, "private-sentinel"]), 124)
        terminate.assert_called_once_with(proc)
        self.assertRegex(output.getvalue().strip(),
                         r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00 sweep: killed after 904s, over the 900s limit \(exit=124\)$")
        self.assertIn("exit=124", error.getvalue())
        self.assertNotIn("private-sentinel", output.getvalue() + error.getvalue())

    def test_the_summary_may_carry_an_unvisited_count(self):
        summary = "summary: updated=0 current=5 would_update=0 skipped=0 failed=0 unvisited=12"
        raw = "\n".join(["2026-12-08T18:00:00+00:00 " + summary, summary + " private-sentinel",
                         summary.replace("=12", "=-1"), summary.replace("=12", "=1000000"),
                         summary.replace(" unvisited", "unvisited")]).encode()
        proc = mock.Mock(returncode=1)
        proc.communicate.return_value = (raw, b"")
        with mock.patch.object(sync.subprocess, "Popen", return_value=proc), mock.patch.object(sync, "log") as log, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(sync.run_sweep_command([sys.executable]), 1)
        log.assert_called_once_with(summary)

    def test_the_loop_rotates_the_log_before_each_sweep(self):
        proc = mock.Mock(returncode=0)
        proc.communicate.return_value = (b"", b"")
        order = []
        with tempfile.TemporaryDirectory() as tmp:
            env = {"FLEET_LANE_GUARD_STATE_DIR": tmp, sync.ENV_KEEPER_LOG: os.path.join(tmp, "keeper.log")}
            with mock.patch.object(sync, "run_loop", side_effect=lambda run: run()), \
                    mock.patch.object(sync, "rotate_keeper_log", side_effect=lambda e: order.append("rotate")) as rotate, \
                    mock.patch.object(sync.subprocess, "Popen", side_effect=lambda *a, **k: order.append("sweep") or proc):
                self.assertEqual(sync.main(["--loop", "--sweep-command", sys.executable], env=env), 0)
        self.assertEqual(order, ["rotate", "sweep"])
        rotate.assert_called_once_with(env)

    def test_a_fallback_logs_why_without_any_value(self):
        failures = [
            credentials.SettingsCredentialUnavailable("keychain-timeout"),
            sync.IntervalUnavailable("credential:keychain-exit-44"),
            sync.IntervalUnavailable("source-default:unreachable:scoped-read-failed-unavailable,lkg-missing"),
            ValueError("private-sentinel"),
            RuntimeError("st." + "private-sentinel"),
            sync.IntervalUnavailable("Private Sentinel/with spaces"),
        ]
        reads = iter([300, *failures])
        sleeps = []

        def read():
            value = next(reads)
            if isinstance(value, Exception):
                raise value
            return value

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == len(failures) + 1:
                raise KeyboardInterrupt

        with mock.patch.object(sync, "log") as log:
            self.assertEqual(sync.run_loop(lambda: None, read, sleep), 0)
        prefix = "CODE_MIRROR_INTERVAL_SECONDS source=memory reason=refresh-unavailable cause="
        self.assertEqual([call.args[0] for call in log.call_args_list], [
            prefix + "credential:keychain-timeout",
            prefix + "credential:keychain-exit-44",
            prefix + "source-default:unreachable:scoped-read-failed-unavailable,lkg-missing",
            prefix + "error-ValueError",
            prefix + "error-RuntimeError",
            prefix + "private-sentinel-with-spaces",
        ])
        self.assertEqual(sleeps, [300] * (len(failures) + 1))
        with mock.patch.object(sync, "log") as log:
            self.assertEqual(sync.run_loop(mock.Mock(), mock.Mock(side_effect=failures[0]), mock.Mock()), 1)
        log.assert_called_once_with(
            "CODE_MIRROR_INTERVAL_SECONDS source=unavailable reason=refresh-unavailable cause=credential:keychain-timeout")

    def test_reader_reports_a_credential_failure_by_its_closed_reason(self):
        from fleet_knobs import knobs
        failure = credentials.SettingsCredentialUnavailable("keychain-timeout")
        with mock.patch.object(credentials, "settings_read_binding", side_effect=failure), \
                mock.patch.object(knobs, "refresh") as refresh:
            with self.assertRaises(sync.IntervalUnavailable) as raised:
                sync.read_interval()
        self.assertEqual(raised.exception.cause, "credential:keychain-timeout")
        self.assertEqual(str(raised.exception), "trusted-interval-unavailable")
        refresh.assert_not_called()

    def test_reader_carries_the_fetch_reason_and_never_the_value(self):
        from contextlib import nullcontext

        from fleet_knobs import knobs
        reason = "unreachable:scoped-read-failed-unavailable,lkg-missing"
        cases = (("default", 300, reason, "source-default:" + reason), ("lkg", 86401, reason, "value-out-of-range"))
        for source, value, why, cause in cases:
            knob = knobs.Knob("CODE_MIRROR_INTERVAL_SECONDS", value, source, stale=True, reason=why)
            error = io.StringIO()
            with self.subTest(source=source), mock.patch.object(credentials, "settings_read_binding", return_value=nullcontext()), \
                    mock.patch.object(knobs, "refresh"), mock.patch.object(knobs, "resolve", return_value=knob), \
                    contextlib.redirect_stderr(error):
                with self.assertRaises(sync.IntervalUnavailable) as raised:
                    sync.read_interval()
                self.assertEqual(raised.exception.cause, cause)
                self.assertIn("fetch=" + reason, error.getvalue())
                self.assertNotIn(str(value), error.getvalue())
        knob = knobs.Knob("CODE_MIRROR_INTERVAL_SECONDS", 300, "lkg", stale=True, reason="unreachable:timeout")
        error = io.StringIO()
        with mock.patch.object(credentials, "settings_read_binding", return_value=nullcontext()), \
                mock.patch.object(knobs, "refresh"), mock.patch.object(knobs, "resolve", return_value=knob), \
                contextlib.redirect_stderr(error):
            self.assertEqual(sync.read_interval(), 300)
        self.assertEqual(error.getvalue().strip(),
                         "CODE_MIRROR_INTERVAL_SECONDS source=lkg reason=accepted fetch=unreachable:timeout")

    def test_print_interval_failure_names_its_cause(self):
        error = io.StringIO()
        with mock.patch.object(sync, "read_interval", side_effect=sync.IntervalUnavailable("credential:keychain-timeout")), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(error):
            self.assertEqual(sync.main(["--print-interval"]), 1)
        self.assertIn("reason=read-failed cause=credential:keychain-timeout", error.getvalue())

    def test_reader_refuses_default_and_accepts_lkg(self):
        from fleet_knobs import knobs
        from contextlib import nullcontext
        for source, accepted in (("default", False), ("lkg", True), ("infisical", True)):
            with mock.patch.object(credentials, "settings_read_binding", return_value=nullcontext()), mock.patch.object(knobs, "refresh") as refresh, mock.patch.object(knobs, "resolve", return_value=knobs.Knob("CODE_MIRROR_INTERVAL_SECONDS", 300, source)):
                if accepted:
                    self.assertEqual(sync.read_interval(), 300)
                else:
                    with self.assertRaises(ValueError):
                        sync.read_interval()
                refresh.assert_called_once()


class BindingTests(unittest.TestCase):
    def test_systemd_acl_credential_accepts_only_protected_root_layout(self):
        directory = Path("/run/credentials/code-main-sync.service")
        def metadata(mode, uid=0, gid=0):
            return SimpleNamespace(st_mode=mode, st_uid=uid, st_gid=gid, st_size=106)
        file_info = metadata(stat.S_IFREG | 0o440)
        protected = metadata(stat.S_IFDIR | 0o550)
        def layout(path):
            return protected if path == directory else metadata(stat.S_IFDIR | 0o755)
        with mock.patch.object(Path,"lstat",autospec=True,side_effect=layout):
            self.assertTrue(credentials._credential_mode_allowed(directory,file_info))
            self.assertFalse(credentials._credential_mode_allowed(Path("/tmp/credentials/unit"),file_info))
            for mode in (0o444, 0o460, 0o442, 0o640):
                self.assertFalse(credentials._credential_mode_allowed(directory,metadata(stat.S_IFREG|mode)))
            self.assertFalse(credentials._credential_mode_allowed(directory,metadata(stat.S_IFREG|0o440,gid=1)))
            self.assertFalse(credentials._credential_mode_allowed(directory,metadata(stat.S_IFREG|0o440,uid=12345)))
        for mode in (0o555, 0o570, 0o552, 0o750):
            with mock.patch.object(Path,"lstat",return_value=metadata(stat.S_IFDIR|mode)):
                self.assertFalse(credentials._credential_mode_allowed(directory,file_info))
        for uid,gid in ((1,0),(0,1)):
            with mock.patch.object(Path,"lstat",return_value=metadata(stat.S_IFDIR|0o550,uid,gid)):
                self.assertFalse(credentials._credential_mode_allowed(directory,file_info))
        with mock.patch.object(Path,"lstat",return_value=metadata(stat.S_IFLNK|0o550)):
            self.assertFalse(credentials._credential_mode_allowed(directory,file_info))

    def test_linux_loader_accepts_systemd_root_stats_without_reading_a_real_credential(self):
        directory = Path("/run/credentials/code-main-sync.service")
        with tempfile.TemporaryFile() as fixture:
            fixture.write(("st."+"fixture-sensitive-material").encode())
            fixture.seek(0)
            fd = os.dup(fixture.fileno())
            root_file = SimpleNamespace(st_mode=stat.S_IFREG|0o440,st_uid=0,st_gid=0,st_size=106)
            root_dir = SimpleNamespace(st_mode=stat.S_IFDIR|0o550,st_uid=0,st_gid=0)
            with mock.patch.dict(os.environ,{"CREDENTIALS_DIRECTORY":str(directory)}), mock.patch.object(credentials.sys,"platform","linux"), mock.patch.object(Path,"is_symlink",return_value=False), mock.patch.object(Path,"is_dir",return_value=True), mock.patch.object(Path,"lstat",return_value=root_dir), mock.patch.object(credentials.os,"open",return_value=fd), mock.patch.object(credentials.os,"fstat",return_value=root_file):
                self.assertIsInstance(credentials._load_token(),credentials._Credential)

    def test_loaded_credential_is_redacted_in_repr_and_str(self):
        material = "st."+"fixture-sensitive-material"
        credential = credentials._Credential(material)
        self.assertNotIn(material, repr(credential))
        self.assertNotIn(material, str(credential))
        self.assertIn("redacted", repr(credential))

    def test_mac_reads_only_its_own_token_file_and_never_the_keychain(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            store = home / ".config" / "infisical" / "tokens"
            store.mkdir(parents=True)
            for private in (home / ".config", home / ".config" / "infisical", store):
                private.chmod(0o700)
            token = store / (credentials.NAME + ".token")
            token.write_text("st." + "x" * 30 + "\n")
            token.chmod(0o600)
            with mock.patch.object(credentials.sys, "platform", "darwin"), \
                    mock.patch.object(credentials.Path, "home", return_value=home):
                self.assertIsInstance(credentials._load_token(), credentials._Credential)
            # The Mac never asks the interactive store for this consumer's token.
            self.assertFalse(hasattr(credentials, "subprocess"))

    def test_mac_store_failures_carry_closed_reasons_and_no_output(self):
        material = "st." + "private-sentinel-material"
        cases = (
            (None, None, "credential-file-unavailable"),
            (0o644, material, "credential-file-not-private"),
            (0o600, "not-a-service-token", "credential-malformed"),
        )
        for mode, content, reason in cases:
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                store = home / ".config" / "infisical" / "tokens"
                store.mkdir(parents=True)
                for private in (home / ".config", home / ".config" / "infisical", store):
                    private.chmod(0o700)
                store.chmod(0o700)
                token = store / (credentials.NAME + ".token")
                if content is not None:
                    token.write_text(content)
                    token.chmod(mode)
                with mock.patch.dict(os.environ, {}, clear=True), \
                        mock.patch.object(credentials.sys, "platform", "darwin"), \
                        mock.patch.object(credentials.Path, "home", return_value=home):
                    with self.assertRaises(credentials.SettingsCredentialUnavailable) as raised:
                        with credentials.settings_read_binding():
                            self.fail("a failed read must not bind")
                    self.assertNotIn(credentials.ENV, os.environ)
                self.assertEqual(raised.exception.reason, reason)
                self.assertIsInstance(raised.exception, ValueError)
                self.assertEqual(str(raised.exception), "settings-credential-unavailable")
                self.assertIsNone(raised.exception.__cause__)
                self.assertTrue(raised.exception.__suppress_context__)
                self.assertNotIn("private-sentinel", repr(raised.exception) + str(raised.exception.args))

    def test_mac_store_directory_that_is_not_private_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            store = home / ".config" / "infisical" / "tokens"
            store.mkdir(parents=True)
            for private in (home / ".config", home / ".config" / "infisical", store):
                private.chmod(0o700)
            store.chmod(0o755)
            with mock.patch.object(credentials.sys, "platform", "darwin"), \
                    mock.patch.object(credentials.Path, "home", return_value=home):
                with self.assertRaises(credentials.SettingsCredentialUnavailable) as raised:
                    credentials._load_token()
            self.assertEqual(raised.exception.reason, "credential-directory-not-private")

    def test_authoritative_binding_replaces_existing_env_value(self):
        material = "st."+"fixture-sensitive-material"
        with mock.patch.dict(os.environ, {credentials.ENV: "existing"}), mock.patch.object(credentials, "_load_token", return_value=credentials._Credential(material)) as load:
            with credentials.settings_read_binding():
                self.assertEqual(os.environ[credentials.ENV], material)
            load.assert_called_once()
            self.assertEqual(os.environ[credentials.ENV], "existing")

    def test_binding_restored_even_after_fetch_exception(self):
        material = "st."+"fixture-sensitive-material"
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(credentials, "_load_token", return_value=credentials._Credential(material)):
            with self.assertRaises(RuntimeError):
                with credentials.settings_read_binding():
                    self.assertEqual(os.environ[credentials.ENV], material)
                    raise RuntimeError
            self.assertNotIn(credentials.ENV, os.environ)

    def test_mac_reads_only_its_own_token_file_and_never_the_keychain(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            store = home / ".config" / "infisical" / "tokens"
            store.mkdir(parents=True)
            for private in (home / ".config", home / ".config" / "infisical", store):
                private.chmod(0o700)
            token = store / (credentials.NAME + ".token")
            token.write_text("st." + "x" * 30 + "\n")
            token.chmod(0o600)
            with mock.patch.object(credentials.sys, "platform", "darwin"), \
                    mock.patch.object(credentials.Path, "home", return_value=home):
                self.assertIsInstance(credentials._load_token(), credentials._Credential)
            # The Mac never asks the interactive store for this consumer's token.
            self.assertFalse(hasattr(credentials, "subprocess"))

    def test_mac_store_failures_carry_closed_reasons_and_no_output(self):
        material = "st." + "private-sentinel-material"
        cases = (
            (None, None, "credential-file-unavailable"),
            (0o644, material, "credential-file-not-private"),
            (0o600, "not-a-service-token", "credential-malformed"),
        )
        for mode, content, reason in cases:
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                store = home / ".config" / "infisical" / "tokens"
                store.mkdir(parents=True)
                for private in (home / ".config", home / ".config" / "infisical", store):
                    private.chmod(0o700)
                store.chmod(0o700)
                token = store / (credentials.NAME + ".token")
                if content is not None:
                    token.write_text(content)
                    token.chmod(mode)
                with mock.patch.dict(os.environ, {}, clear=True), \
                        mock.patch.object(credentials.sys, "platform", "darwin"), \
                        mock.patch.object(credentials.Path, "home", return_value=home):
                    with self.assertRaises(credentials.SettingsCredentialUnavailable) as raised:
                        with credentials.settings_read_binding():
                            self.fail("a failed read must not bind")
                    self.assertNotIn(credentials.ENV, os.environ)
                self.assertEqual(raised.exception.reason, reason)
                self.assertIsInstance(raised.exception, ValueError)
                self.assertEqual(str(raised.exception), "settings-credential-unavailable")
                self.assertIsNone(raised.exception.__cause__)
                self.assertTrue(raised.exception.__suppress_context__)
                self.assertNotIn("private-sentinel", repr(raised.exception) + str(raised.exception.args))

    def test_mac_store_directory_that_is_not_private_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            store = home / ".config" / "infisical" / "tokens"
            store.mkdir(parents=True)
            for private in (home / ".config", home / ".config" / "infisical", store):
                private.chmod(0o700)
            store.chmod(0o755)
            with mock.patch.object(credentials.sys, "platform", "darwin"), \
                    mock.patch.object(credentials.Path, "home", return_value=home):
                with self.assertRaises(credentials.SettingsCredentialUnavailable) as raised:
                    credentials._load_token()
            self.assertEqual(raised.exception.reason, "credential-directory-not-private")

    def test_linux_failures_carry_closed_reasons(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(credentials.sys, "platform", "linux"):
            path = Path(tmp) / credentials.NAME
            cases = []
            cases.append(({}, None, "credentials-directory-unavailable"))
            cases.append(({"CREDENTIALS_DIRECTORY": tmp}, None, "credential-file-unavailable"))
            cases.append(({"CREDENTIALS_DIRECTORY": tmp}, (0o644, "st." + "x" * 30), "credential-file-not-private"))
            cases.append(({"CREDENTIALS_DIRECTORY": tmp}, (0o600, "not-a-service-token"), "credential-malformed"))
            for environ, content, reason in cases:
                if content is not None:
                    path.write_text(content[1])
                    path.chmod(content[0])
                with self.subTest(reason=reason), mock.patch.dict(os.environ, environ, clear=True):
                    with self.assertRaises(credentials.SettingsCredentialUnavailable) as raised:
                        with credentials.settings_read_binding():
                            self.fail("a failed read must not bind")
                    self.assertEqual(raised.exception.reason, reason)
        with mock.patch.object(credentials.sys, "platform", "win32"):
            with self.assertRaises(credentials.SettingsCredentialUnavailable) as raised:
                with credentials.settings_read_binding():
                    self.fail("a failed read must not bind")
        self.assertEqual(raised.exception.reason, "platform-unsupported")

    def test_linux_refuses_symlinks_and_public_or_large_credentials(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": tmp}), mock.patch.object(credentials.sys, "platform", "linux"):
            path = Path(tmp)/credentials.NAME
            path.write_text("st."+"x"*30)
            path.chmod(0o600)
            self.assertIsInstance(credentials._load_token(), credentials._Credential)
            path.chmod(0o644)
            with self.assertRaises(ValueError): credentials._load_token()
            path.chmod(0o600)
            path.write_text("x"*8193)
            with self.assertRaises(ValueError): credentials._load_token()
            path.unlink()
            path.symlink_to(Path(tmp)/"missing")
            with self.assertRaises(OSError): credentials._load_token()


class LogRotationTests(unittest.TestCase):
    """AFC-957:  the long-lived loop keeps the entrypoint's append-only log bounded."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.log = self.dir / "code-main-keeper.log"
        self.backup = self.dir / "code-main-keeper.log.1"
        self.env = {sync.ENV_KEEPER_LOG: str(self.log)}
        # The loop's own stdout, as the entrypoint's `>>` opens it.
        self.writer = os.open(self.log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        self.addCleanup(os.close, self.writer)

    def rotate(self, *, limit=1024, stream_fd=None, env=None):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            done = sync.rotate_keeper_log(self.env if env is None else env, limit=limit,
                                          stream_fd=self.writer if stream_fd is None else stream_fd)
        return done, output.getvalue()

    def test_an_oversized_log_is_copied_and_emptied_in_place_for_the_appending_writer(self):
        old = b"old line\n" * 200
        os.write(self.writer, old)
        done, output = self.rotate()
        self.assertTrue(done)
        self.assertIn(f"log: rotated code-main-keeper.log at {len(old)} bytes to code-main-keeper.log.1", output)
        self.assertEqual(self.backup.read_bytes(), old)
        self.assertEqual(stat.S_IMODE(self.backup.stat().st_mode), 0o600)
        self.assertEqual(self.log.stat().st_size, 0)
        os.write(self.writer, b"next\n")
        self.assertEqual(self.log.read_bytes(), b"next\n", "the long-lived writer's next line lands at offset 0, with no hole")
        self.assertEqual(sorted(path.name for path in self.dir.iterdir()), [self.log.name, self.backup.name])
        os.write(self.writer, b"newer line\n" * 200)
        self.assertTrue(self.rotate()[0])
        self.assertEqual(self.backup.read_bytes(), b"next\n" + b"newer line\n" * 200, "a later rotation replaces the copy")

    def test_a_small_log_or_a_missing_or_relative_setting_is_left_alone(self):
        os.write(self.writer, b"x" * 100)
        self.assertEqual(self.rotate(), (False, ""))
        self.assertEqual(self.rotate(env={}, limit=10), (False, ""))
        self.assertEqual(self.rotate(env={sync.ENV_KEEPER_LOG: "code-main-keeper.log"}, limit=10), (False, ""))
        self.assertEqual(self.rotate(env={sync.ENV_KEEPER_LOG: str(self.dir / "missing.log")}, limit=10), (False, ""))
        self.assertEqual(self.log.read_bytes(), b"x" * 100)
        self.assertFalse(self.backup.exists())

    def test_a_writer_that_does_not_append_or_writes_elsewhere_is_never_emptied(self):
        os.write(self.writer, b"x" * 2000)
        plain = os.open(self.log, os.O_WRONLY)
        self.addCleanup(os.close, plain)
        other = os.open(self.dir / "other.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        self.addCleanup(os.close, other)
        for fd in (plain, other):
            with self.subTest(fd=fd):
                self.assertEqual(self.rotate(stream_fd=fd), (False, ""))
        self.assertEqual(self.log.stat().st_size, 2000)
        self.assertFalse(self.backup.exists())

    def test_a_symlinked_log_is_refused(self):
        os.write(self.writer, b"x" * 2000)
        link = self.dir / "link.log"
        link.symlink_to(self.log)
        self.assertEqual(self.rotate(env={sync.ENV_KEEPER_LOG: str(link)}), (False, ""))
        self.assertEqual(self.log.stat().st_size, 2000)

    def test_a_rotation_already_under_way_is_left_to_finish(self):
        os.write(self.writer, b"x" * 2000)
        holder = os.open(self.log, os.O_RDONLY)
        self.addCleanup(os.close, holder)
        fcntl.flock(holder, fcntl.LOCK_EX)
        self.assertEqual(self.rotate(), (False, ""))
        self.assertEqual(self.log.stat().st_size, 2000)
        self.assertFalse(self.backup.exists())

    def test_a_failed_copy_empties_nothing(self):
        os.write(self.writer, b"x" * 2000)
        with mock.patch.object(sync.os, "replace", side_effect=OSError("private-sentinel")):
            done, output = self.rotate()
        self.assertFalse(done)
        self.assertIn("log: rotation failed (OSError)", output)
        self.assertNotIn("private-sentinel", output)
        self.assertEqual(self.log.stat().st_size, 2000)
        self.assertEqual(sorted(path.name for path in self.dir.iterdir()), [self.log.name])
