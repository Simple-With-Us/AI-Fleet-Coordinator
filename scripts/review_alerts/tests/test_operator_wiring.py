import contextlib
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from review_alerts import events, operator_loop, service
from review_alerts.tests.test_review_alerts import (
    REPO,
    FakeRead,
    FakeRouter,
    claimed_owner,
    kody_review,
    verified_origin,
)


class Wiring(unittest.TestCase):
    def test_binding_failure_preserves_cursor_and_retry_delivers(self):
        with tempfile.TemporaryDirectory() as d:
            router = FakeRouter()
            bind = mock.Mock(side_effect=RuntimeError("held"), return_value=verified_origin())
            runner = service.AlertService(
                events.EventStore(str(Path(d) / "events.jsonl")),
                FakeRead(reviews=[kody_review(51)]),
                router,
                "",
                {"claude": "CLAUDE"},
                {REPO},
                gate_seat="CLAUDE",
                message_poster=lambda owner, event, link: 123,
                owner_provider=lambda: [claimed_owner()],
                origin_binder=bind,
            )
            self.assertEqual(runner.cycle()["held"], 1)
            self.assertEqual(router.submitted, [])
            self.assertFalse(runner.store.has_seed(REPO, 7))
            bind.side_effect = None
            self.assertEqual(runner.cycle()["submitted"], 1)
            self.assertEqual(
                router.submitted[0]["session"], claimed_owner()["origin_session_claim"]
            )

    def test_protected_receipts_refuse_bad_census_and_wrong_repo(self):
        read = mock.Mock()
        provider = operator_loop.ProtectedReceipts(read, {REPO})
        read._read_full.return_value = {
            "body": [dict(claimed_owner(), source="open_pr")],
            "coverage": "complete",
        }
        self.assertEqual(provider.lookup(REPO, 7)["number"], 7)
        read._read_full.return_value = {
            "body": [dict(claimed_owner(), source="audit_backfill")],
            "coverage": "complete",
        }
        with self.assertRaises(Exception):
            provider.rows()
        read._read_full.return_value = {
            "body": [dict(claimed_owner(), source="open_pr", repo="other/repo")],
            "coverage": "complete",
        }
        with self.assertRaises(Exception):
            provider.rows()

    def test_case_variant_receipt_repo_spelling_accepted_and_normalized(self):
        # The protected store folds case (as does GitHub), so a receipt row
        # whose repo spelling differs only by case is the same repo:  accept
        # it, and hand downstream the configured casing so membership checks
        # against the configured repos keep working.
        read = mock.Mock()
        read._read_full.return_value = {
            "body": [dict(claimed_owner(), source="open_pr", repo=REPO.lower())],
            "coverage": "complete",
        }
        provider = operator_loop.ProtectedReceipts(read, {REPO})
        rows = provider.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["repo"], REPO)
        self.assertEqual(provider.lookup(REPO, 7)["repo"], REPO)

    def test_partial_coverage_survives_into_cycle_status_without_stopping_alerts(self):
        # A partial census still dispatches for its confirmed owners, but the
        # partial word reaches the cycle counts and the status snapshot:
        # scan status can never read as complete coverage.
        with tempfile.TemporaryDirectory() as d:
            read = mock.Mock()
            read._read_full.return_value = {
                "body": [dict(claimed_owner(), source="open_pr")],
                "coverage": "partial",
            }
            receipts = operator_loop.ProtectedReceipts(read, {REPO})
            router = FakeRouter()
            bind = mock.Mock(return_value=verified_origin())
            runner = service.AlertService(
                events.EventStore(str(Path(d) / "events.jsonl")),
                FakeRead(reviews=[kody_review(51)]),
                router,
                "",
                {"claude": "CLAUDE"},
                {REPO},
                gate_seat="CLAUDE",
                message_poster=lambda owner, event, link: 123,
                owner_provider=receipts.rows,
                coverage_provider=lambda: receipts.coverage,
                coverage_reset=receipts.begin_scan,
                origin_binder=bind,
            )
            counts = runner.cycle()
            self.assertEqual(counts["submitted"], 1)
            self.assertEqual(counts["coverage"], "partial")
            self.assertEqual(runner.status_snapshot()["coverage"], "partial")
            # The provider's own word stays partial across lookups until an
            # explicitly complete census arrives.
            self.assertEqual(receipts.coverage, "partial")
            read._read_full.return_value = {
                "body": [dict(claimed_owner(), source="open_pr")],
                "coverage": "complete",
            }
            counts = runner.cycle()
            self.assertEqual(counts["coverage"], "complete")
            self.assertEqual(runner.status_snapshot()["coverage"], "complete")

    def test_missing_or_unrecognized_coverage_marker_is_never_complete(self):
        for marker in (None, "partial", "complet", {"weird": 1}):
            with self.subTest(marker=marker):
                read = mock.Mock()
                answer = {"body": [dict(claimed_owner(), source="open_pr")]}
                if marker is not None:
                    answer["coverage"] = marker
                read._read_full.return_value = answer
                receipts = operator_loop.ProtectedReceipts(read, {REPO})
                rows = receipts.rows()
                self.assertEqual(len(rows), 1)
                self.assertEqual(receipts.coverage, "partial")
        read = mock.Mock()
        read._read_full.return_value = {
            "body": [dict(claimed_owner(), source="open_pr")],
            "coverage": "complete",
        }
        receipts = operator_loop.ProtectedReceipts(read, {REPO})
        # Conservative from construction, before the first census arrives.
        self.assertEqual(receipts.coverage, "partial")
        receipts.rows()
        self.assertEqual(receipts.coverage, "complete")

    def test_snapshot_reports_unknown_coverage_without_a_provider(self):
        # The owners_path mode has no census provider:  the status surface
        # says "unknown", never an implied complete.
        with tempfile.TemporaryDirectory() as d:
            router = FakeRouter()
            runner = service.AlertService(
                events.EventStore(str(Path(d) / "events.jsonl")),
                FakeRead(reviews=[kody_review(51)]),
                router,
                "",
                {"claude": "CLAUDE"},
                {REPO},
                gate_seat="CLAUDE",
                message_poster=lambda owner, event, link: 123,
                owner_provider=lambda: [claimed_owner()],
                origin_binder=mock.Mock(return_value=verified_origin()),
            )
            runner.cycle()
            self.assertEqual(runner.status_snapshot()["coverage"], "unknown")

    def test_operator_start_off_is_inert_and_active_requires_canonical_registry(self):
        self.assertIsNone(
            operator_loop.start(
                {},
                None,
                threading.Event(),
                mock.Mock(),
                operator_send=mock.Mock(),
                destination_for_origin=mock.Mock(),
            )
        )
        with self.assertRaises(Exception):
            operator_loop.start(
                {"RA_ENABLED": "true"},
                None,
                threading.Event(),
                mock.Mock(),
                operator_send=mock.Mock(),
                destination_for_origin=mock.Mock(),
            )

    def test_actual_thread_starts_and_stops_on_existing_operator_event(self):
        with tempfile.TemporaryDirectory() as d:
            token = Path(d) / "service"
            token.write_text("fixture-service-key")
            wake = Path(d) / "wake"
            wake.write_text("fixture-wake-key")
            env = dict(
                RA_ENABLED="true",
                RA_REPOS=REPO,
                RA_SEAT_MAP_JSON='{"claude":"CLAUDE"}',
                RA_PLATFORM_MAP_JSON='{"CLAUDE":"claude"}',
                RA_STATE_DIR=d,
                RA_SERVICE_TOKEN_FILE=str(token),
                RA_WAKE_KEY_FILE=str(wake),
                RA_SELFTEST_SEAT="CLAUDE",
            )
            stop = threading.Event()
            ran = threading.Event()
            log = mock.Mock()

            def cycle(*args):
                ran.set()
                stop.set()
                return dict(prs=0)

            with (
                mock.patch.object(service.AlertService, "cycle", cycle),
                mock.patch.object(operator_loop.wakes.WakeClient, "check_required_session_support"),
            ):
                thread = operator_loop.start(
                    env,
                    mock.Mock(),
                    stop,
                    log,
                    operator_send=mock.Mock(),
                    destination_for_origin=mock.Mock(),
                )
                self.assertTrue(ran.wait(2))
                thread.join(2)
            self.assertFalse(thread.is_alive())
            log.assert_called()

    def test_a_bad_settings_entry_is_skipped_and_shown_and_the_service_still_starts(self):
        """AFC-1078:  one bad map value used to stop every seat's alerts at the start."""
        cases = {
            "platform": (
                '{"claude":"CLAUDE","codex":"CODEX"}',
                '{"CLAUDE":"claude","CODEX":null,"ZC":["PRIVATE-VALUE"],"bad key PRIVATE":"x"}',
                ["RA_PLATFORM_MAP_JSON:" + k for k in ("CODEX", "ZC", "<invalid key>")],
            ),
            "seat": (
                '{"claude":"CLAUDE","codex":{"a":"PRIVATE-VALUE"}}',
                '{"CLAUDE":"claude"}',
                ["RA_SEAT_MAP_JSON:codex"],
            ),
            "gate by an older name": (
                '{"claude":"CLAUDE","grok":"GROK"}',
                '{"CLAUDE":"claude","GROK-BUILD":7}',
                ["RA_PLATFORM_MAP_JSON:GROK-BUILD"],
            ),
            "gate": (
                '{"claude":"CLAUDE"}',
                '{"CLAUDE":7,"CODEX":"codex"}',
                ["RA_PLATFORM_MAP_JSON:CLAUDE"],
            ),
        }
        for name, (seats, platforms, skipped) in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                for key in ("service", "wake"):
                    (Path(d) / key).write_text("fixture-%s-key" % key)
                env = dict(
                    RA_ENABLED="true",
                    RA_REPOS=REPO,
                    RA_SEAT_MAP_JSON=seats,
                    RA_PLATFORM_MAP_JSON=platforms,
                    RA_STATE_DIR=d,
                    RA_SERVICE_TOKEN_FILE=str(Path(d) / "service"),
                    RA_WAKE_KEY_FILE=str(Path(d) / "wake"),
                    RA_SELFTEST_SEAT="Grok-Build" if "older" in name else "CLAUDE",
                )
                stop, log, seen = threading.Event(), mock.Mock(), []

                def cycle(runner, stop=stop, seen=seen):
                    seen.append(runner)
                    stop.set()
                    return dict(prs=0)

                with (
                    mock.patch.object(service.AlertService, "cycle", cycle),
                    mock.patch.object(
                        operator_loop.wakes.WakeClient, "check_required_session_support"
                    ),
                ):
                    thread = operator_loop.start(
                        env,
                        mock.Mock(),
                        stop,
                        log,
                        operator_send=mock.Mock(),
                        destination_for_origin=mock.Mock(),
                    )
                    thread.join(5)
                self.assertEqual(len(seen), 1, "the service did not run a cycle")
                self.assertEqual(seen[0].status_snapshot()["skipped_settings"], skipped)
                self.assertEqual(seen[0].gate_seat, "GROK" if "older" in name else "CLAUDE")
                log.assert_any_call("review-alert-settings-skipped", entries=skipped)
                self.assertNotIn("PRIVATE", repr(log.mock_calls))

    def test_a_map_that_is_not_an_object_still_refuses(self):
        for read in (service.seat_map_from, service.platform_map_from):
            name = "RA_SEAT_MAP_JSON" if read is service.seat_map_from else "RA_PLATFORM_MAP_JSON"
            self.assertEqual(read({}), {})
            for raw in ("[1]", "null", "7", "{not json"):
                with self.assertRaises(ValueError, msg=raw):
                    read({name: raw})

    def test_a_map_that_is_not_an_object_holds_the_start_under_the_config_code(self):
        good = {
            "RA_SEAT_MAP_JSON": '{"claude":"CLAUDE"}',
            "RA_PLATFORM_MAP_JSON": '{"CLAUDE":"claude"}',
        }
        for name in good:
            for raw in ("[1]", "null", "{not json"):
                with self.subTest(name=name, raw=raw), self.assertRaises(Exception) as caught:
                    operator_loop.start(
                        {
                            **good,
                            "RA_ENABLED": "true",
                            "RA_REPOS": REPO,
                            "RA_STATE_DIR": "/x",
                            name: raw,
                        },
                        mock.Mock(),
                        threading.Event(),
                        mock.Mock(),
                        operator_send=mock.Mock(),
                        destination_for_origin=mock.Mock(),
                    )
                self.assertIsInstance(caught.exception, operator_loop.Held)
                self.assertEqual(str(caught.exception), "review-service-config-incomplete")

    def test_a_seat_tag_the_platform_map_could_not_key_is_skipped(self):
        for tag, kept in (("a" * 32, True), ("a" * 33, False), ("-A", False), ("a_b-c", True)):
            skipped = []
            table = service.seat_map_from({"RA_SEAT_MAP_JSON": json.dumps({"slug": tag})}, skipped)
            self.assertEqual(table, {"slug": tag.upper()} if kept else {}, tag)
            self.assertEqual(skipped, [] if kept else ["RA_SEAT_MAP_JSON:slug"], tag)
            if kept:
                platforms = {"RA_PLATFORM_MAP_JSON": json.dumps({tag.upper(): "x"})}
                self.assertEqual(service.platform_map_from(platforms), {tag.upper(): "x"})

    def test_the_standalone_entry_reports_skipped_settings_too(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(
                RA_OWNERS_PATH=str(Path(d) / "owners.jsonl"),
                RA_STATE_DIR=d,
                RA_SELFTEST_SEAT="CLAUDE",
                RA_SERVICE_TOKEN="fixture-service-key",
                RA_WAKE_KEY="fixture-wake-key",
                RA_REPOS=REPO,
                RA_SEAT_MAP_JSON='{"claude":"CLAUDE","codex":null}',
            )
            out, err = io.StringIO(), io.StringIO()
            with (
                mock.patch.dict(service.os.environ, env, clear=True),
                mock.patch.object(service.AlertService, "cycle", return_value={"prs": 0}),
                mock.patch.object(service.wakes.WakeClient, "check_required_session_support"),
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                self.assertEqual(service.main(["--once"]), 0)
                status = json.loads((Path(d) / "status.json").read_text())
                service.os.environ["RA_SEAT_MAP_JSON"] = "[1]"
                service.os.environ["RA_STATE_DIR"] = str(Path(d) / "second")
                self.assertEqual(service.main(["--once"]), 2)
        self.assertEqual(status["skipped_settings"], ["RA_SEAT_MAP_JSON:codex"])
        self.assertIn('{"settings_skipped": ["RA_SEAT_MAP_JSON:codex"]}', out.getvalue())
        self.assertIn("RA_SEAT_MAP_JSON must be a JSON object", err.getvalue())

    def test_retry_redrive_gated_but_delivered_reconciled_during_binding_outage(self):
        from review_alerts import wakes

        for receipt in (
            None,
            dict(status="held", delivered=False, code="required-pr-unbound"),
            dict(status="delivered", delivered=True),
        ):
            with self.subTest(receipt=receipt), tempfile.TemporaryDirectory() as d:
                router = FakeRouter()
                router.fail_submit = wakes.WakeRetryable("test")
                bind = mock.Mock(return_value=verified_origin())
                runner = service.AlertService(
                    events.EventStore(str(Path(d) / "events.jsonl")),
                    FakeRead(reviews=[kody_review(51)]),
                    router,
                    "",
                    {"claude": "CLAUDE"},
                    {REPO},
                    gate_seat="CLAUDE",
                    message_poster=lambda owner, event, link: 123,
                    owner_provider=lambda: [claimed_owner()],
                    origin_binder=bind,
                )
                runner.cycle()
                pending = runner.store.pending()[0]
                router.receipts[pending["wake_id"]] = receipt
                router.fail_submit = None
                router.submit = mock.Mock(wraps=router.submit)
                bind.side_effect = RuntimeError("private-credential-must-not-appear")
                runner.cycle()
                router.submit.assert_not_called()
                self.assertEqual(
                    runner.status_snapshot()["binding_holds"][REPO + "#7"], "RuntimeError"
                )
                if receipt and receipt.get("delivered") is True:
                    self.assertEqual(runner.store.counts(), {"delivered": 1})
                else:
                    self.assertTrue(runner.store.pending())

    def test_stop_during_bind_prevents_initial_submit(self):
        with tempfile.TemporaryDirectory() as d:
            stop = threading.Event()
            router = FakeRouter()
            runner = service.AlertService(
                events.EventStore(str(Path(d) / "events.jsonl")),
                FakeRead(reviews=[kody_review(51)]),
                router,
                "",
                {"claude": "CLAUDE"},
                {REPO},
                gate_seat="CLAUDE",
                message_poster=lambda owner, event, link: 123,
                owner_provider=lambda: [claimed_owner()],
                origin_binder=lambda *a: stop.set(),
                cancelled=stop.is_set,
            )
            runner.cycle()
            self.assertEqual(router.submitted, [])

    def test_shared_lock_blocks_duplicate_and_releases_after_stop_and_start_error(self):
        import fcntl
        import os

        with tempfile.TemporaryDirectory() as d:
            secret = Path(d) / "key"
            secret.write_text("fixture-service-key")
            env = dict(
                RA_ENABLED="true",
                RA_REPOS=REPO,
                RA_SEAT_MAP_JSON='{"claude":"CLAUDE"}',
                RA_PLATFORM_MAP_JSON='{"CLAUDE":"claude"}',
                RA_STATE_DIR=d,
                RA_SERVICE_TOKEN_FILE=str(secret),
                RA_WAKE_KEY_FILE=str(secret),
                RA_SELFTEST_SEAT="CLAUDE",
            )
            stop = threading.Event()
            entered = threading.Event()

            def cycle(*args):
                entered.set()
                return {}

            with (
                mock.patch.object(service.AlertService, "cycle", cycle),
                mock.patch.object(operator_loop.wakes.WakeClient, "check_required_session_support"),
            ):
                t = operator_loop.start(
                    env,
                    mock.Mock(),
                    stop,
                    mock.Mock(),
                    operator_send=mock.Mock(),
                    destination_for_origin=mock.Mock(),
                )
                self.assertTrue(entered.wait(2))
                with self.assertRaises(Exception):
                    operator_loop.start(
                        env,
                        mock.Mock(),
                        threading.Event(),
                        mock.Mock(),
                        operator_send=mock.Mock(),
                        destination_for_origin=mock.Mock(),
                    )
                fd = os.open(str(Path(d) / "lock"), os.O_RDWR)
                with self.assertRaises(OSError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                stop.set()
                t.join(2)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.close(fd)
            with mock.patch.object(service, "AlertService", side_effect=RuntimeError):
                with self.assertRaises(RuntimeError):
                    operator_loop.start(
                        env,
                        mock.Mock(),
                        threading.Event(),
                        mock.Mock(),
                        operator_send=mock.Mock(),
                        destination_for_origin=mock.Mock(),
                    )
            fd = os.open(str(Path(d) / "lock"), os.O_RDWR)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.close(fd)

    def test_startup_gate_retries_visibly_before_any_cycle(self):
        with tempfile.TemporaryDirectory() as d:
            key = Path(d) / "key"
            key.write_text("fixture-service-key")
            env = dict(
                RA_ENABLED="true",
                RA_REPOS=REPO,
                RA_SEAT_MAP_JSON='{"claude":"CLAUDE"}',
                RA_PLATFORM_MAP_JSON='{"CLAUDE":"claude"}',
                RA_STATE_DIR=d,
                RA_SERVICE_TOKEN_FILE=str(key),
                RA_WAKE_KEY_FILE=str(key),
                RA_SELFTEST_SEAT="CLAUDE",
            )
            stop = threading.Event()
            ran = threading.Event()
            log = mock.Mock()
            attempts = []

            def probe(*a, **kw):
                attempts.append(1)
                if len(attempts) == 1:
                    raise RuntimeError("transient")

            def wait(_):
                if len(attempts) > 1:
                    stop.set()
                return stop.is_set()

            def cycle(*a):
                ran.set()
                return {}

            with (
                mock.patch.object(stop, "wait", side_effect=wait),
                mock.patch.object(service.AlertService, "cycle", cycle),
                mock.patch.object(
                    operator_loop.wakes.WakeClient,
                    "check_required_session_support",
                    side_effect=probe,
                ),
            ):
                t = operator_loop.start(
                    env,
                    mock.Mock(),
                    stop,
                    log,
                    operator_send=mock.Mock(),
                    destination_for_origin=mock.Mock(),
                )
                t.join(2)
            self.assertFalse(t.is_alive())
            self.assertTrue(ran.is_set())
            self.assertEqual(len(attempts), 2)
            self.assertEqual(log.call_args_list[0].args[0], "review-alert-error")


class Prerequisite(unittest.TestCase):
    def test_old_registry_is_explicitly_held_before_credential_or_network(self):
        with self.assertRaisesRegex(Exception, "canonical-pr-binding-capability-required"):
            operator_loop.start(
                {"RA_ENABLED": "true"},
                object(),
                threading.Event(),
                mock.Mock(),
                operator_send=mock.Mock(),
                destination_for_origin=mock.Mock(),
            )


class HoldLabels(unittest.TestCase):
    def test_allowlisted_reason_codes_are_recorded(self):
        from review_alerts import operator_pr_origin

        for code in sorted(operator_pr_origin.HOLD_REASONS):
            with self.subTest(code=code):
                self.assertEqual(
                    operator_pr_origin.hold_label(operator_pr_origin.Held(code)),
                    "Held:" + code,
                )

    def test_unlisted_held_text_never_reaches_the_snapshot(self):
        from review_alerts import operator_pr_origin

        secret = "/private/path token=abc123"
        self.assertEqual(operator_pr_origin.hold_label(operator_pr_origin.Held(secret)), "Held")
        self.assertEqual(operator_pr_origin.hold_label(ValueError(secret)), "ValueError")

    def test_cycle_records_reason_code_for_known_hold(self):
        from review_alerts import operator_pr_origin

        with tempfile.TemporaryDirectory() as d:
            bind = mock.Mock(side_effect=operator_pr_origin.Held("registry-unavailable"))
            runner = service.AlertService(
                events.EventStore(str(Path(d) / "events.jsonl")),
                FakeRead(reviews=[kody_review(51)]),
                FakeRouter(),
                "",
                {"claude": "CLAUDE"},
                {REPO},
                gate_seat="CLAUDE",
                message_poster=lambda owner, event, link: 123,
                owner_provider=lambda: [claimed_owner()],
                origin_binder=bind,
            )
            self.assertEqual(runner.cycle()["held"], 1)
            self.assertEqual(
                runner.status_snapshot()["binding_holds"][REPO + "#7"],
                "Held:registry-unavailable",
            )

    def test_cycle_records_only_class_name_for_unknown_hold_text(self):
        from review_alerts import operator_pr_origin

        with tempfile.TemporaryDirectory() as d:
            bind = mock.Mock(side_effect=operator_pr_origin.Held("private-context-must-not-appear"))
            runner = service.AlertService(
                events.EventStore(str(Path(d) / "events.jsonl")),
                FakeRead(reviews=[kody_review(51)]),
                FakeRouter(),
                "",
                {"claude": "CLAUDE"},
                {REPO},
                gate_seat="CLAUDE",
                message_poster=lambda owner, event, link: 123,
                owner_provider=lambda: [claimed_owner()],
                origin_binder=bind,
            )
            self.assertEqual(runner.cycle()["held"], 1)
            self.assertEqual(runner.status_snapshot()["binding_holds"][REPO + "#7"], "Held")


class ScanCoverageLifecycle(unittest.TestCase):
    def _binder(self, receipts, owner):
        registry = mock.Mock(
            return_value=dict(
                found=True,
                platform="claude",
                seat="CLAUDE",
                native_session_id=owner["origin_session_claim"],
                letter=owner["origin_letter_claim"],
                generation=owner["origin_generation_claim"],
                verified_host="server",
                profile_scope="fixture",
                state="active",
            )
        )
        binder = operator_loop.RegistryOriginBinder(
            receipts,
            registry,
            {"claude": "CLAUDE"},
            {"CLAUDE": "claude"},
        )
        return registry, binder

    def _runner(self, d, receipts, binder):
        return service.AlertService(
            events.EventStore(str(Path(d) / "events.jsonl")),
            FakeRead(reviews=[kody_review(51)]),
            FakeRouter(),
            "",
            {"claude": "CLAUDE"},
            {REPO},
            gate_seat="CLAUDE",
            message_poster=mock.Mock(return_value=123),
            owner_provider=receipts.rows,
            coverage_provider=lambda: receipts.coverage,
            coverage_reset=receipts.begin_scan,
            origin_binder=binder.bind,
        )

    def test_complete_lookup_never_repairs_a_partial_enumeration(self):
        # Enumeration answers partial; the later binder lookup answers
        # complete.  Coverage belongs to the scan:  a complete read must not
        # overwrite a partial one inside the same scan.
        with tempfile.TemporaryDirectory() as d:
            owner = dict(claimed_owner(), source="open_pr", corr="fixture-create")
            read = mock.Mock()
            read._read_full.side_effect = [
                {"body": [owner], "coverage": "partial"},
                {"body": [owner], "coverage": "complete"},
            ]
            receipts = operator_loop.ProtectedReceipts(read, {REPO})
            _, binder = self._binder(receipts, owner)
            runner = self._runner(d, receipts, binder)
            counts = runner.cycle()
            self.assertEqual(counts["coverage"], "partial")
            self.assertEqual(receipts.coverage, "partial")
            self.assertEqual(runner.status_snapshot()["coverage"], "partial")
            # The next cycle opens a fresh scan, which can prove complete.
            read._read_full.side_effect = None
            read._read_full.return_value = {"body": [owner], "coverage": "complete"}
            counts = runner.cycle()
            self.assertEqual(counts["coverage"], "complete")
            self.assertEqual(runner.status_snapshot()["coverage"], "complete")

    def test_failed_lookup_marks_a_complete_enumeration_partial(self):
        # Enumeration answers complete; the later binder lookup reads
        # malformed protected data.  The failure must mark the scan partial
        # instead of leaving the earlier complete standing.
        with tempfile.TemporaryDirectory() as d:
            owner = dict(claimed_owner(), source="open_pr", corr="fixture-create")
            read = mock.Mock()
            read._read_full.side_effect = [
                {"body": [owner], "coverage": "complete"},
                {"body": {"not": "a census"}, "coverage": "complete"},
            ]
            receipts = operator_loop.ProtectedReceipts(read, {REPO})
            _, binder = self._binder(receipts, owner)
            runner = self._runner(d, receipts, binder)
            counts = runner.cycle()
            self.assertEqual(counts["held"], 1)
            self.assertEqual(counts["coverage"], "partial")
            self.assertEqual(receipts.coverage, "partial")
            self.assertEqual(runner.status_snapshot()["coverage"], "partial")
