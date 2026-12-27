"""Offline controlled-upgrade custody regressions. No real units, credentials or delivery."""

import http.client
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from simple_tools import router_upgrade as U
from simple_tools import wake_pending, wake_router
from simple_tools.router_upgrade import (
    TOPIC_BINDINGS_BYTES,
    UpgradeRefused,
    census,
    compare,
    compare_stopped,
    stopped,
)


class Custody(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "done").mkdir()
        (self.root / "pending").mkdir()
        self.roots = {"SEATX": str(self.root)}

    def write(self, name="a", **over):
        row = {"wake_id": name, "status": "completed", "delivered": True, "code": ""}
        row.update(over)
        (self.root / "done" / (name + ".json")).write_text(json.dumps(row))
        return row

    def test_historical_terminal_unknown_is_not_new_uncertainty(self):
        self.write(delivered=None, status="unknown", code="interrupted")
        before = census(self.roots)
        compare(before, census(self.roots))
        self.write("b")
        compare(before, census(self.roots))

    def test_new_or_changed_unknown_holds(self):
        before = census(self.roots)
        self.write(delivered=None, status="unknown")
        with self.assertRaises(UpgradeRefused):
            compare(before, census(self.roots))
        before = census(self.roots)
        self.write(delivered=None, status="unknown", code="changed")
        with self.assertRaises(UpgradeRefused):
            compare(before, census(self.roots))

    def test_exact_delivered_null_ack_unknown_is_baseline_relative(self):
        self.write(delivered=None, status="delivered", ack="unknown")
        historical = census(self.roots)
        compare(historical, census(self.roots))
        self.write("b", delivered=None, status="delivered", ack="unknown")
        with self.assertRaisesRegex(UpgradeRefused, "new delivery uncertainty"):
            compare(historical, census(self.roots))
        fresh = census(self.roots)
        compare(fresh, census(self.roots))
        self.assertIsNone(fresh["receipts"]["SEATX/b"]["delivered"])
        self.assertEqual(fresh["receipts"]["SEATX/b"]["ack"], "unknown")
        self.assertEqual(fresh["receipts"]["SEATX/b"]["status"], "delivered")

    def test_unreadable_pending_or_log_holds_before_stop(self):
        for path in (self.root / "pending" / "a.json", self.root / "wakes.jsonl"):
            path.write_text("{broken")
            with self.assertRaises(UpgradeRefused):
                census(self.roots)
            path.unlink()

    def test_conflicting_log_and_done_hold(self):
        self.write()
        (self.root / "wakes.jsonl").write_text(
            json.dumps({"wake_id": "a", "delivered": None})
        )
        with self.assertRaises(UpgradeRefused):
            census(self.roots)

    def test_symlink_or_missing_state_holds(self):
        link = self.root / "other"
        link.symlink_to(self.root, target_is_directory=True)
        for path in (link, self.root / "missing"):
            with self.assertRaises(UpgradeRefused):
                census({"S": str(path)})

    def test_stop_success_alone_is_not_process_proof(self):
        class Host:
            calls = 0

            def systemctl(self, *args):
                if args[0] == "show":
                    self.calls += 1
                    return 0, "123" if self.calls == 1 else "0", ""
                return (3, "inactive", "") if args[0] == "is-active" else (0, "", "")

        (self.root / "123").mkdir()
        with self.assertRaises(UpgradeRefused):
            stopped(Host(), "unit", self.root)
        (self.root / "123").rmdir()
        stopped(Host(), "unit", self.root)


class StrictFlags(Custody):
    def test_numeric_delivered_is_not_a_boolean(self):
        for value in (0, 1):
            self.write(delivered=value)
            with self.assertRaises(UpgradeRefused): census(self.roots)

    def test_numeric_test_flag_cannot_hide_receipt(self):
        row = {"wake_id": "log-only", "status": "delivered", "delivered": None, "test": 1}
        (self.root / "wakes.jsonl").write_text(json.dumps(row))
        self.assertIn("SEATX/log-only", census(self.roots)["receipts"])
        row["test"] = True
        (self.root / "wakes.jsonl").write_text(json.dumps(row))
        self.assertNotIn("SEATX/log-only", census(self.roots)["receipts"])


class NativeSpoolCustody(unittest.TestCase):
    session = "00000000-0000-4000-8000-000000000001"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.spool = Path(wake_pending.state_dir(temporary.name))
        self.parked = self.spool / "pending" / self.session / "wake-a.json"
        wake_pending.park(str(self.spool), self.session, "wake-a", "private fixture prompt")
        wake_pending.mark_consumed(str(self.spool), "wake-past")
        self.roots = {"MC": str(self.spool)}

    def read(self):
        return census(self.roots, muse_spool_root=self.spool)

    def test_real_parked_wake_and_empty_session_directory_share_router_state(self):
        empty = self.parked.parent.with_name("00000000-0000-4000-8000-000000000002")
        empty.mkdir(mode=0o700)
        done = self.spool / "done"
        done.mkdir(mode=0o700)
        receipt = {"wake_id": "wake-a", "status": "unknown", "delivered": None}
        (done / "wake-a.json").write_text(json.dumps(receipt))
        with self.assertRaisesRegex(UpgradeRefused, "non-regular custody record"):
            census(self.roots)
        before = self.read()
        native = before["native_spools"]["MC/parked-wakes"]
        self.assertIn("pending/" + empty.name, native)
        self.assertIn("pending/" + self.session + "/wake-a.json", native)
        self.assertIn("consumed.json", native)
        self.assertIn("consumed.lock", native)
        self.assertEqual(before["receipts"], {"MC/wake-a": receipt})
        self.assertEqual(before["pending"], {})
        self.assertNotIn("private fixture prompt", json.dumps(before))
        compare(before, self.read())
        compare_stopped(before, self.read())

    def test_separate_native_and_router_state_remain_in_custody(self):
        router = self.home / "router"
        router.mkdir()
        self.roots["MC"] = str(router)
        before = self.read()
        self.assertIn("consumed.json", before["native_spools"]["MC/parked-wakes"])
        compare_stopped(before, self.read())
        wake_router.atomic_write(self.spool / "topics.json", {})
        with self.assertRaisesRegex(UpgradeRefused, "unknown native spool path"):
            self.read()

    def test_topic_bindings_are_held_in_shared_and_split_router_state(self):
        separate_router = self.home / "router"
        separate_router.mkdir()
        for root in (self.spool, separate_router):
            with self.subTest(shared=root == self.spool):
                self.roots["MC"] = str(root)
                path = root / "topics.json"
                binding = {
                    "session_id": self.session,
                    "letter": "AA",
                    "generation": 1,
                    "host": "mac",
                    "at": 123.0,
                }
                absent = self.read()
                wake_router.atomic_write(path, {"private fixture topic": binding})
                before = self.read()
                self.assertIn("MC", before["topic_bindings"])
                self.assertNotIn("private fixture topic", json.dumps(before))
                compare(before, self.read())
                compare_stopped(before, self.read())

                binding["generation"] = 2
                wake_router.atomic_write(path, {"private fixture topic": binding})
                changed = self.read()
                path.unlink()
                removed = self.read()
                for check in (compare, compare_stopped):
                    with self.assertRaisesRegex(UpgradeRefused, "topic bindings custody changed"):
                        check(absent, before)
                    for after in (changed, removed):
                        with self.assertRaisesRegex(UpgradeRefused, "topic bindings custody changed"):
                            check(before, after)

    def test_skipped_chats_in_shared_state_are_not_custody(self):
        """AFC-1122:  the router's skip memory may sit in the folder it shares with the parked
        wakes, and it may change across the stop without refusing the upgrade."""
        before = self.read()
        wake_router.atomic_write(self.spool / wake_router.SKIPPED_TARGETS_FILE, [])
        compare(before, self.read())
        compare_stopped(before, self.read())

    def test_topic_bindings_must_be_private_regular_and_bounded(self):
        path = self.spool / "topics.json"
        wake_router.atomic_write(path, {})
        path.chmod(0o644)
        with self.assertRaisesRegex(UpgradeRefused, "invalid topic bindings path"):
            self.read()
        path.unlink()
        path.symlink_to(self.spool / "consumed.json")
        with self.assertRaisesRegex(UpgradeRefused, "invalid topic bindings path"):
            self.read()
        path.unlink()
        wake_router.atomic_write(path, {})
        with path.open("r+b") as handle:
            handle.truncate(TOPIC_BINDINGS_BYTES + 1)
        with self.assertRaisesRegex(UpgradeRefused, "oversized topic bindings record"):
            self.read()

    def test_topic_bindings_refuse_malformed_records(self):
        path = self.spool / "topics.json"
        valid = {"session_id": self.session, "letter": "A", "generation": 1, "host": "", "at": 0}
        wake_router.atomic_write(path, {"topic": valid})
        self.assertIn("MC", self.read()["topic_bindings"])
        # AFC-1132:  a binding the router only guessed carries `guessed`, always true.
        wake_router.atomic_write(path, {"topic": {**valid, "guessed": True}})
        self.assertIn("MC", self.read()["topic_bindings"])
        malformed = (
            [],
            {"topic": {"session_id": self.session}},
            {"topic": {**valid, "extra": True}},
            {"topic": {**valid, "guessed": False}},
            {"topic": {**valid, "guessed": 1}},
            {"topic": {**valid, "guessed": True, "extra": True}},
            {"topic": {**valid, "generation": True}},
            {"topic": {**valid, "letter": "aaa"}},
            {"topic": {**valid, "session_id": "invalid session"}},
            {"topic": {**valid, "host": ["mac"]}},
            {"topic": {**valid, "at": float("inf")}},
            {" ": valid},
            {"x" * (wake_router.NAME_CHARS + 1): valid},
            {f"topic-{n}": valid for n in range(wake_router.TOPIC_BINDINGS_MAX + 1)},
        )
        for index, value in enumerate(malformed):
            with self.subTest(case=index):
                wake_router.atomic_write(path, value)
                with self.assertRaisesRegex(UpgradeRefused, "malformed topic bindings record"):
                    self.read()

    def test_refuses_changes_to_parked_queue_and_ledger_at_each_boundary(self):
        edits = {
            "modified wake": lambda: wake_pending.park(
                str(self.spool), self.session, "wake-a", "modified"
            ),
            "new ledger entry": lambda: wake_pending.mark_consumed(str(self.spool), "wake-b"),
            "removed ledger": lambda: (self.spool / "consumed.json").unlink(),
            "removed wake": self.parked.unlink,
            "removed lock": lambda: (self.spool / "consumed.lock").unlink(),
            "session removed": lambda: self.parked.parent.rmdir(),
            "added wake": lambda: wake_pending.park(
                str(self.spool), self.session, "wake-b", "added"
            ),
        }
        for label, edit in edits.items():
            with self.subTest(label=label):
                before = self.read()
                edit()
                after = self.read()
                for check in (compare, compare_stopped):
                    with self.assertRaisesRegex(UpgradeRefused, "native spool custody changed"):
                        check(before, after)

    def test_unknown_entries_and_symlinks_refuse_without_consuming(self):
        unexpected = self.parked.parent / ".tmp-native"
        unexpected.touch(mode=0o600)
        with self.assertRaisesRegex(UpgradeRefused, "unknown native spool path"):
            self.read()
        self.assertTrue(unexpected.exists())
        unexpected.unlink()
        symlink = self.parked.with_name("wake-b.json")
        symlink.symlink_to(self.parked)
        with self.assertRaisesRegex(UpgradeRefused, "invalid native spool path"):
            self.read()
        self.assertTrue(symlink.is_symlink())
        self.assertTrue(self.parked.exists())
        symlink.unlink()
        self.parked.write_text(json.dumps({"wake_id": "wrong", "text": "prompt"}))
        with self.assertRaisesRegex(UpgradeRefused, "malformed native spool record"):
            self.read()


class ReadinessAndDurability(unittest.TestCase):
    def test_refused_readiness_polls_but_never_accepts_numeric_flags(self):
        from unittest import mock
        from simple_tools import router_upgrade as U
        ready = {"healthy": True, "upgrade_quiesced": True}
        with mock.patch.object(U, "health", side_effect=[UpgradeRefused("not-ready"), ready]), mock.patch.object(U.time, "sleep"), mock.patch.object(U.time, "monotonic", side_effect=[0, 1]):
            self.assertIs(U.wait_health(1, True), ready)
        for response in (UpgradeRefused("not-ready"), {"healthy": 1, "upgrade_quiesced": True}, {"healthy": True, "upgrade_quiesced": 1}):
            options = {"side_effect": response} if isinstance(response, Exception) else {"return_value": response}
            with mock.patch.object(U, "health", **options), mock.patch.object(U.time, "monotonic", side_effect=[0, U.RATE_LIMIT_HEALTH_WAIT_SECONDS + 1]):
                with self.assertRaisesRegex(UpgradeRefused, "timed out"): U.wait_health(1, True)

    def test_only_silence_or_a_rate_limit_is_waited_on_for_longer(self):
        import io
        import urllib.error
        from unittest import mock
        from simple_tools import router_upgrade as U

        def unhealthy(reason):
            body = {"healthy": False, "seats": {"ZC": {"healthy": False, "reason": reason}}}
            return urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(json.dumps(body).encode()))

        ready = {"healthy": True, "upgrade_quiesced": True}
        past = U.HEALTH_WAIT_SECONDS + 1
        limited = unhealthy("routine-key-unavailable:unreachable:scoped-read-failed-http-429")
        for first in (OSError("refused"), limited):
            with self.subTest(first=type(first).__name__), \
                    mock.patch.object(U, "health", side_effect=[first, ready]), \
                    mock.patch.object(U.time, "sleep"), \
                    mock.patch.object(U.time, "monotonic", side_effect=[0, past]):
                self.assertIs(U.wait_health(1, True), ready)
        for first in (unhealthy("seat-not-served:start-error"), UpgradeRefused("malformed"), ValueError("not json")):
            with self.subTest(answered=type(first).__name__), \
                    mock.patch.object(U, "health", side_effect=[first, ready]), \
                    mock.patch.object(U.time, "monotonic", side_effect=[0, past]), \
                    self.assertRaisesRegex(UpgradeRefused, "timed out"):
                U.wait_health(1, True)

    def test_atomic_binary_write_mode_cleanup_and_failed_replace(self):
        import os
        from unittest import mock
        from simple_tools import router_upgrade as U
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "unit"
            value = b"unit-bytes\x00\xff\r\n"
            U.durable_write(path, value, 0o600)
            self.assertEqual(path.read_bytes(), value)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with mock.patch.object(U.os, "replace", side_effect=OSError("replace-failed")):
                with self.assertRaises(OSError): U.durable_write(path, b"replacement", 0o600)
            self.assertEqual(path.read_bytes(), value)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["unit"])

    def test_snapshot_parent_fsync_failure_is_before_stop(self):
        from unittest import mock
        from simple_tools import router_upgrade as U
        with tempfile.TemporaryDirectory() as tmp:
            upgrade = U.ControlledUpgrade.__new__(U.ControlledUpgrade)
            upgrade.snapshot = Path(tmp) / "snapshot"
            with mock.patch.object(U.os, "fsync", side_effect=OSError("parent-sync")), mock.patch.object(U, "stopped") as stop:
                with self.assertRaises(OSError): upgrade.quiesce()
            stop.assert_not_called()
            self.assertFalse(getattr(upgrade, "stop_attempted", False))

    def test_all_snapshot_artifacts_use_atomic_write_and_stop_boundary(self):
        from unittest import mock
        from simple_tools import router_upgrade as U
        for failure in (None, "front", "router", "custody.json", "stopped-census.json"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                upgrade = U.ControlledUpgrade.__new__(U.ControlledUpgrade)
                upgrade.snapshot = Path(tmp) / "snapshot"
                upgrade.units = {"front": b"front\xff", "router": b"router\x00"}
                upgrade.current = "old"
                upgrade.roots = {}
                upgrade.before = {"pending": {}, "receipts": {}, "logs": {}}
                upgrade.old_manifest = {}; upgrade.candidate_manifest = {}; upgrade.qualified = {"qualified": True}
                upgrade.verify_old = lambda: None
                # The running unit already spares the group (AFC-1122), so no drop-in is written here.
                upgrade.host = mock.Mock(**{"systemctl.return_value": (0, "process\n", "")})
                upgrade.front = "front"; upgrade.router = "router"; upgrade.proc_root = Path(tmp)
                actual = U.durable_write; writes = []
                def write(path, data, mode):
                    writes.append(path.name)
                    if path.name == failure: raise OSError("injected-artifact-write")
                    return actual(path, data, mode)
                with mock.patch.object(U, "durable_write", side_effect=write), mock.patch.object(U, "census", return_value=upgrade.before), mock.patch.object(U, "stopped", side_effect=stop_runs) as stop:
                    if failure:
                        with self.assertRaises(OSError): upgrade.quiesce()
                    else:
                        upgrade.quiesce()
                if failure in ("front", "router", "custody.json"):
                    stop.assert_not_called(); self.assertFalse(getattr(upgrade, "stop_attempted", False))
                else:
                    self.assertEqual(stop.call_count, 2)
                    self.assertTrue(upgrade.stop_attempted)
                if failure is None:
                    self.assertEqual(writes, ["front", "router", "custody.json", "stopped-census.json"])
                    for name, value in upgrade.units.items(): self.assertEqual((upgrade.snapshot / name).read_bytes(), value)


_UNLINK = Path.unlink


def refuse_drop_in_removal(path, *args, **kwargs):
    """`Path.unlink`, refused for the upgrade's own drop-in alone:  durable_write unlinks too."""
    if path.name == "zz-upgrade-spare-woken-work.conf":
        raise PermissionError("fixture")
    return _UNLINK(path, *args, **kwargs)


def stop_runs(host, unit, proc_root, before_stop=lambda: None):
    """A `stopped` that goes as far as its stop command."""
    before_stop()


class Dropped(io.StringIO):
    """stdout after the ssh session has gone:  every write from the failure report on fails."""

    gone = False

    def write(self, text):
        if self.gone or "controlled upgrade failed" in text:
            self.gone = True
            raise BrokenPipeError("fixture")
        return super().write(text)


class CompleteCensus(Custody):
    def test_historic_unknown_disappearance_refused(self):
        self.write(delivered=None, status="unknown")
        before = census(self.roots)
        (self.root / "done" / "a.json").unlink()
        with self.assertRaises(UpgradeRefused):
            compare(before, census(self.roots))

    def test_pending_disappearance_and_pending_done_conflict_refused(self):
        import re

        from simple_tools import wake_router as WR

        platform = WR.Platform(
            "CLAUDE", "claude", "@claude", re.compile(".*"), lambda *a: None
        )
        router = WR.Router(platform, {}, {}, self.root, lambda: ("x" * 48, ""))
        self.assertEqual(router.accept(WR.Wake("one", seat="CLAUDE"))[0], 202)
        before = census(self.roots)
        pending = self.root / "pending" / "one.json"
        value = json.loads(pending.read_text())
        pending.unlink()
        with self.assertRaises(UpgradeRefused):
            compare(before, census(self.roots))
        value["receipt"] = {"wake_id": "one", "status": "completed", "delivered": True}
        pending.write_text(json.dumps(value))
        self.write("one", delivered=False)
        with self.assertRaises(UpgradeRefused):
            census(self.roots)

    def test_inflight_pending_holds_before_outage(self):
        import re

        from simple_tools import wake_router as WR

        platform = WR.Platform(
            "CLAUDE", "claude", "@claude", re.compile(".*"), lambda *a: None
        )
        router = WR.Router(platform, {}, {}, self.root, lambda: ("x" * 48, ""))
        router.accept(WR.Wake("one", seat="CLAUDE"))
        pending = self.root / "pending" / "one.json"
        value = json.loads(pending.read_text())
        value["in_flight"] = True
        pending.write_text(json.dumps(value))
        with self.assertRaises(UpgradeRefused):
            census(self.roots)


class AddedSeats(unittest.TestCase):
    """A release may add a seat;  it may never move or drop one (AFC-1096)."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve() / "home"
        self.state = self.home / ".local" / "state"
        self.root = self.state / "wake-router"
        self.running = {
            "CLAUDE": str(self.state / "claude-wake"),
            "ZC": str(self.root / "zc"),
        }
        for path in self.running.values():
            (Path(path) / "pending").mkdir(parents=True)
        self.env = {"HOME": str(self.home)}

    def added(self, path, **more):
        from simple_tools.router_upgrade import added_seats

        candidate = {**self.running, "NEWSEAT": str(path), **more}
        return added_seats(self.running, candidate, self.env)

    def test_an_unchanged_map_adds_nothing(self):
        from simple_tools.router_upgrade import added_seats

        self.assertEqual(added_seats(self.running, dict(self.running), self.env), frozenset())

    def test_a_new_seat_with_its_own_folder_is_accepted(self):
        self.assertEqual(self.added(self.root / "cursor"), {"NEWSEAT"})
        (self.root / "cursor").mkdir()
        self.assertEqual(self.added(self.root / "cursor"), {"NEWSEAT"})

    def test_a_changed_or_removed_seat_is_refused(self):
        from simple_tools.router_upgrade import added_seats

        moved = {**self.running, "ZC": str(self.root / "zcode")}
        removed = {"CLAUDE": self.running["CLAUDE"], "NEWSEAT": str(self.root / "new")}
        for candidate in (moved, removed):
            with self.assertRaisesRegex(UpgradeRefused, "changed or removed: ZC"):
                added_seats(self.running, candidate, self.env)
        with self.assertRaisesRegex(UpgradeRefused, "changes configured seat state"):
            added_seats({}, self.running, self.env)

    def test_an_unsafe_new_folder_is_refused(self):
        (self.root / "afile").write_text("x")
        (self.root / "link").symlink_to(self.root / "elsewhere")
        for path, why in (
            ("relative/cursor", "relative state location"),
            (str(self.root) + "/cursor/../zc", "not a plain folder"),
            (self.root / "afile", "not a plain folder"),
            (self.root / "link", "not a plain folder"),
            (self.home.parent / "outside", "outside the service home"),
            (self.home, "outside the service home"),
        ):
            with self.subTest(path=str(path)), self.assertRaisesRegex(UpgradeRefused, why):
                self.added(path)
        self.env = {"HOME": "relative"}
        with self.assertRaisesRegex(UpgradeRefused, "absolute service home"):
            self.added(self.root / "cursor")

    def test_a_new_folder_that_overlaps_a_router_folder_is_refused(self):
        (self.state / "alias").symlink_to(self.root / "zc", target_is_directory=True)
        for path in (
            self.root / "zc",  # another seat's folder
            self.root / "zc" / "cursor",  # inside it
            self.state / "claude-wake" / "pending",
            self.state / "alias" / "cursor",  # inside it through a link
            self.state,  # around it
            self.root,  # the service's own state root
            self.root / "held-takes",
            self.root / "held-takes" / "cursor",
        ):
            with self.subTest(path=str(path)), self.assertRaisesRegex(UpgradeRefused, "overlaps"):
                self.added(path)

    def test_the_folders_behind_the_takes_folder_and_the_native_spool_are_refused(self):
        behind = self.state / "takes-target"
        behind.mkdir()
        (self.root / "held-takes").symlink_to(behind, target_is_directory=True)
        with self.assertRaisesRegex(UpgradeRefused, "overlaps"):
            self.added(behind / "cursor")
        # Muse Code's queue may be set elsewhere;  its spool stays where its hook writes.
        self.running = {**self.running, "MC": str(self.state / "moved-muse")}
        spool = Path(wake_pending.state_dir(str(self.home)))
        for path in (spool, spool / "cursor"):
            with self.assertRaisesRegex(UpgradeRefused, "overlaps"):
                self.added(path)

    def test_muse_added_as_a_seat_keeps_its_spool_as_its_queue(self):
        from simple_tools.router_upgrade import added_seats

        spool = wake_pending.state_dir(str(self.home))
        candidate = {**self.running, "MC": spool}
        self.assertEqual(added_seats(self.running, candidate, self.env), {"MC"})

    def test_a_file_or_broken_link_above_a_new_folder_is_refused(self):
        (self.root / "afile").write_text("x")
        (self.root / "broken").symlink_to(self.root / "nowhere", target_is_directory=True)
        for parent in ("afile", "broken"):
            with self.subTest(parent=parent), self.assertRaisesRegex(
                UpgradeRefused, "not a plain folder"
            ):
                self.added(self.root / parent / "cursor")

    def test_two_new_seats_may_not_share_a_folder(self):
        shared = self.root / "shared"
        for other in (shared, shared / "inner"):
            with self.assertRaisesRegex(UpgradeRefused, "overlaps"):
                self.added(shared, SECOND=str(other))
        self.assertEqual(
            self.added(shared, SECOND=str(self.root / "second")), {"NEWSEAT", "SECOND"}
        )

    def test_census_reads_an_absent_new_seat_as_empty(self):
        roots = {**self.running, "NEWSEAT": str(self.root / "cursor")}
        absent = census(roots, new_seats={"NEWSEAT"})
        self.assertEqual(absent["logs"]["NEWSEAT"], [])
        (self.root / "cursor").mkdir()
        self.assertEqual(census(roots, new_seats={"NEWSEAT"}), absent)
        # What a new seat's folder already holds is custody like any other seat's.
        (self.root / "cursor" / "pending").mkdir()
        (self.root / "cursor" / "pending" / "a.json").write_text("{broken")
        with self.assertRaises(UpgradeRefused):
            census(roots, new_seats={"NEWSEAT"})

    def test_a_started_router_has_a_state_folder_the_next_upgrade_can_count(self):
        import re

        from simple_tools import wake_router as WR

        folder = self.root / "cursor"
        platform = WR.Platform("CURSOR", "cursor", "Cursor", re.compile(".*"), lambda *a: None)
        router = WR.Router(platform, {}, {"workers": 0}, folder, lambda: ("x" * 48, ""))
        router.start()
        self.addCleanup(router.stop, 0.0)
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        # To the next upgrade it is a seat the running release already serves.
        census({**self.running, "CURSOR": str(folder)})

    def test_census_still_refuses_a_missing_or_redirected_seat(self):
        roots = {**self.running, "NEWSEAT": str(self.root / "cursor")}
        with self.assertRaisesRegex(UpgradeRefused, "missing or redirected"):
            census(roots)
        (self.root / "cursor").symlink_to(self.root / "zc", target_is_directory=True)
        with self.assertRaisesRegex(UpgradeRefused, "missing or redirected"):
            census(roots, new_seats={"NEWSEAT"})
        missing = {**self.running, "ZC": str(self.root / "gone")}
        with self.assertRaisesRegex(UpgradeRefused, "missing or redirected"):
            census(missing, new_seats={"NEWSEAT"})


class Orchestration(unittest.TestCase):
    def run_flow(self, failure=None, *, add_seat=False, move_seat=False, swap_parent=None):
        from unittest import mock

        from simple_tools import router_upgrade as U

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            base = root / "release"
            base.mkdir()
            units = root / "units"
            units.mkdir()
            proc = root / "proc"
            proc.mkdir()
            old = "releases/" + "a" * 40
            new = "releases/" + "b" * 40
            for name in (old, new):
                scripts = base / name / "scripts"
                scripts.mkdir(parents=True)
                (scripts / "simple-chat").write_text("fixture")
            (base / "current").symlink_to(old)
            routerunit = "afc-wake-router.service"
            frontunit = "afc-wake-tls.service"
            (units / routerunit).write_text(
                "ExecStart=python "
                + str(base / old / "scripts/simple-chat")
                + " wake-router serve --port 8794\n"
            )
            (units / frontunit).write_text("fixture front")
            process = proc / "123"
            process.mkdir()
            (process / "cmdline").write_bytes(
                str(base / old / "scripts/simple-chat").encode() + b"\0"
            )
            home = str(root.resolve()) if add_seat or move_seat else "/synthetic"
            (process / "environ").write_bytes(b"HOME=" + home.encode() + b"\0")
            state = root / "state"
            state.mkdir()
            new_state = root.resolve() / "wake-router" / "cursor"
            running_seats = {"CLAUDE": str(state)}
            candidate_seats = dict(running_seats)
            if add_seat:
                candidate_seats["CURSOR"] = str(new_state)
            if move_seat:
                candidate_seats["CLAUDE"] = str(new_state)
            events = []

            class Host:
                running = True
                promotion = False
                failed = False

                def run(self, argv, stdin=None, **kw):
                    if "qualify_candidate" in argv[3]:
                        events.append("qualify_no_effect")
                        return (
                            0,
                            json.dumps(
                                {
                                    "qualified": True,
                                    "health": {"healthy": True, "seats": {}},
                                    "seats": [],
                                }
                            ),
                            "",
                        )
                    tree = argv[4]
                    seats = candidate_seats if "b" * 40 in tree else running_seats
                    return 0, json.dumps(seats), ""

                def systemctl(self, *args):
                    events.append(tuple(args))
                    if (
                        self.promotion
                        and not self.failed
                        and (
                            (failure == "reload" and args[0] == "daemon-reload")
                            or (
                                failure == "router-start"
                                and args == ("start", routerunit)
                            )
                            or (
                                failure == "front-start"
                                and args == ("start", frontunit)
                            )
                        )
                    ):
                        self.failed = True
                        return 1, "", "fixture failure"
                    if args[0] == "show":
                        return (
                            0,
                            ("123" if self.running and args[-1] == routerunit else "0"),
                            "",
                        )
                    if args[0] == "is-active":
                        return 3, "inactive", ""
                    if args[0] == "stop" and args[1] == routerunit:
                        self.running = False
                        import shutil

                        shutil.rmtree(process, ignore_errors=True)
                    if args[0] == "start" and args[1] == routerunit:
                        self.running = True
                        process.mkdir()
                        (process / "cmdline").write_bytes(
                            str(base / new / "scripts/simple-chat").encode()
                            + b"\0--start-quiesced\0"
                        )
                    return 0, "", ""

            host = Host()
            with (
                mock.patch.object(
                    U, "health", return_value={"healthy": True, "seats": {}}
                ),
                mock.patch.object(
                    U,
                    "wait_health",
                    side_effect=[
                        {"healthy": True, "seats": {}, "upgrade_quiesced": True},
                        {"healthy": True, "seats": {}, "upgrade_quiesced": False},
                    ],
                ),
            ):
                if move_seat:
                    with self.assertRaisesRegex(UpgradeRefused, "changed or removed: CLAUDE"):
                        U.ControlledUpgrade(
                            host, base, units, proc, base / new / "scripts", "python", 8794
                        )
                    self.assertFalse(
                        any(isinstance(x, tuple) and x[0] == "stop" for x in events)
                    )
                    return
                upgrade = U.ControlledUpgrade(
                    host, base, units, proc, base / new / "scripts", "python", 8794
                )
                self.assertFalse(
                    any(isinstance(x, tuple) and x[0] == "stop" for x in events)
                )
                self.assertEqual(upgrade.new_seats, {"CURSOR"} if add_seat else set())
                if swap_parent in ("before-stop", "before-start"):
                    elsewhere = root / "elsewhere"
                    elsewhere.mkdir()
                if swap_parent == "before-stop":
                    new_state.parent.symlink_to(elsewhere, target_is_directory=True)
                    with self.assertRaisesRegex(UpgradeRefused, "new seat state location"):
                        upgrade.quiesce()
                    self.assertFalse(
                        any(isinstance(x, tuple) and x[0] == "stop" for x in events)
                    )
                    return
                upgrade.quiesce()
                custody = json.loads((upgrade.snapshot / "custody.json").read_text())
                self.assertEqual(custody["states"], candidate_seats)
                self.assertTrue((upgrade.snapshot / "custody.json").is_file())
                self.assertIn(
                    "baseline",
                    json.loads((upgrade.snapshot / "custody.json").read_text()),
                )
                (base / "current").unlink()
                (base / "current").symlink_to(new)
                (units / routerunit).write_text(
                    "ExecStart=python "
                    + str(base / new / "scripts/simple-chat")
                    + " wake-router serve --port 8794\n"
                )
                host.promotion = True
                if swap_parent == "before-start":
                    new_state.parent.symlink_to(elsewhere, target_is_directory=True)
                    with self.assertRaisesRegex(UpgradeRefused, "new seat state location"):
                        upgrade.promote()
                    self.assertNotIn(("start", routerunit), events)
                    self.assertFalse((elsewhere / "cursor").exists())
                    return
                if failure:
                    with self.assertRaises(UpgradeRefused):
                        upgrade.promote()
                    activated = any(
                        isinstance(event, tuple) and event[0] == "kill"
                        for event in events
                    )
                    if failure != "front-start":
                        self.assertFalse(activated)
                        upgrade.recover_stopped()
                    else:
                        self.assertTrue(activated)
                        with self.assertRaisesRegex(
                            UpgradeRefused, "post-activation recovery"
                        ):
                            upgrade.recover_stopped()
                    self.assertTrue(
                        (upgrade.snapshot / "recovery-census.json").is_file()
                    )
                    return
                upgrade.promote()
                if add_seat:
                    self.assertFalse(new_state.exists())  # the router makes it when it writes
                self.assertNotIn("--start-quiesced", (units / routerunit).read_text())
                self.assertLess(
                    events.index(("stop", frontunit)),
                    events.index(("stop", routerunit)),
                )
                self.assertLess(
                    events.index(("start", routerunit)),
                    events.index(
                        ("kill", "--kill-whom=main", "--signal=USR1", routerunit)
                    ),
                )
                self.assertLess(
                    events.index(
                        ("kill", "--kill-whom=main", "--signal=USR1", routerunit)
                    ),
                    events.index(("start", frontunit)),
                )
                with self.assertRaisesRegex(UpgradeRefused, "post-activation recovery"):
                    upgrade.recover_stopped()
                self.assertEqual(
                    [
                        event
                        for event in events
                        if isinstance(event, tuple) and event[0] == "stop"
                    ][-2:],
                    [("stop", frontunit), ("stop", routerunit)],
                )

    def test_actual_preflight_quiesce_promote_orders_no_effect_start_then_activation(
        self,
    ):
        self.run_flow()

    def test_an_added_seat_passes_preflight_and_promotes(self):
        self.run_flow(add_seat=True)

    def test_a_parent_swapped_after_the_preflight_is_refused_before_any_stop(self):
        self.run_flow(add_seat=True, swap_parent="before-stop")

    def test_a_parent_swapped_during_the_outage_is_refused_before_the_start(self):
        self.run_flow(add_seat=True, swap_parent="before-start")

    def test_an_added_seat_survives_a_recovered_start_failure(self):
        self.run_flow("router-start", add_seat=True)

    def test_a_moved_seat_is_refused_before_any_stop(self):
        self.run_flow(move_seat=True)

    def test_injected_reload_failure_stops_without_activation(self):
        self.run_flow("reload")

    def test_injected_router_start_failure_stops_without_activation(self):
        self.run_flow("router-start")

    def test_injected_front_start_failure_preserves_postactivation_census(self):
        self.run_flow("front-start")


class RestoreOld(unittest.TestCase):
    """AFC-1107:  a controlled upgrade that fails before activation starts the old service again itself.
    The host, its units and its processes are fakes, and `health` is always mocked:  nothing here reaches
    a real router or systemd."""

    ROUTER, FRONT = "afc-wake-router.service", "afc-wake-tls.service"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.base, self.units, self.proc = root / "release", root / "units", root / "proc"
        self.state = root / "state"
        (self.state / "done").mkdir(parents=True)
        self.old, self.new = "releases/" + "a" * 40, "releases/" + "b" * 40
        for name in (self.old, self.new):
            (self.base / name / "scripts").mkdir(parents=True)
            (self.base / name / "scripts" / "simple-chat").write_text("fixture")
        (self.base / "current").symlink_to(self.old)
        self.units.mkdir()
        (self.units / self.ROUTER).write_text(self.unit_text(self.old))
        (self.units / self.FRONT).write_text("fixture front")
        self.proc.mkdir()
        self.events = []
        self.failing = set()  # ("start", unit) or ("daemon-reload",):  answered with exit 1
        self.on_stop = None
        self.argv_of_started_router = None
        self.unit_kill_mode = "process"  # the installed unit's;  a router from before AFC-1122 says mixed
        self.loaded_kill_mode, self.drop_in_is_taken, self.kill_mode_at_stop = "process", True, None
        self.start_process(self.old_argv())
        # `health` is mocked for every test in the class:  port 8794 may hold the live router.
        patcher = mock.patch.object(U, "health", return_value={"healthy": True, "seats": {}})
        self.health = patcher.start()
        self.addCleanup(patcher.stop)

    def unit_text(self, release):
        return "ExecStart=python %s wake-router serve --port 8794\n" % (
            self.base / release / "scripts/simple-chat"
        )

    def old_argv(self):
        return ["python", str(self.base / self.old / "scripts/simple-chat"), "wake-router", "serve"]

    def start_process(self, argv):
        process = self.proc / "123"
        process.mkdir(exist_ok=True)
        (process / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        (process / "environ").write_bytes(b"HOME=/synthetic\0")

    def host(self):
        test = self

        class Host:
            def run(self, argv, stdin=None, **kw):
                if "qualify_candidate" in argv[3]:
                    answer = {"qualified": True, "health": {"healthy": True, "seats": {}}}
                    return 0, json.dumps(answer), ""
                return 0, json.dumps({"CLAUDE": str(test.state)}), ""

            def systemctl(self, *args):
                test.events.append(args)
                if args in test.failing:
                    return 1, "", "fixture failure"
                running = (test.proc / "123").exists()
                drop_in = test.units / (test.ROUTER + ".d") / U.SPARE_WOKEN_WORK_DROP_IN
                if args == ("daemon-reload",):
                    # What systemd has loaded is what it read at the last reload.
                    test.loaded_kill_mode = (
                        "process" if drop_in.exists() and test.drop_in_is_taken else test.unit_kill_mode
                    )
                if args[:2] == ("show", "--property=KillMode"):
                    return 0, test.loaded_kill_mode + "\n", ""
                if args[0] == "stop" and args[1] == test.ROUTER:
                    test.kill_mode_at_stop = test.loaded_kill_mode
                if args[0] == "show":
                    return 0, "123" if running and args[-1] == test.ROUTER else "0", ""
                if args[0] == "is-active":
                    return 3, "inactive", ""
                if args[0] == "stop":
                    if test.on_stop:
                        test.on_stop(args[1])
                    if args[1] == test.ROUTER:
                        shutil.rmtree(test.proc / "123", ignore_errors=True)
                if args == ("start", test.ROUTER):
                    unit = (test.units / test.ROUTER).read_text()
                    argv = unit.partition("ExecStart=")[2].split()
                    test.start_process(test.argv_of_started_router or argv)
                return 0, "", ""

        return Host()

    def upgrade(self):
        return U.ControlledUpgrade(
            self.host(), self.base, self.units, self.proc, self.base / self.new / "scripts", "python", 8794
        )

    def install_candidate(self):
        """What the installer writes between the stop and the start of the candidate."""
        (self.base / "current").unlink()
        (self.base / "current").symlink_to(self.new)
        (self.units / self.ROUTER).write_text(self.unit_text(self.new))
        (self.units / self.FRONT).write_text("candidate front")

    def failed_readiness(self, upgrade, meanwhile=None):
        """The incident:  the candidate starts quiesced and never answers healthy."""
        def never_ready(*_args):
            if meanwhile:
                meanwhile()
            raise UpgradeRefused("candidate readiness/quiescence acknowledgement timed out")

        with mock.patch.object(U, "wait_health", side_effect=never_ready):
            with self.assertRaisesRegex(UpgradeRefused, "timed out"):
                upgrade.promote()

    def recovered_after_a_failed_readiness(self, meanwhile=None):
        upgrade = self.upgrade()
        upgrade.quiesce()
        self.install_candidate()
        self.failed_readiness(upgrade, meanwhile)
        upgrade.recover_stopped()
        self.events.clear()
        return upgrade

    def keyless_until_reloaded(self, port):
        """An old router that skipped its own read because the failed candidate's marker was fresh."""
        if ("reload", self.ROUTER) in self.events:
            return {"healthy": True, "seats": {}}
        raise self.unhealthy()

    def unhealthy(self, *_args, reason="routine-key-unavailable:unreachable:recent-scoped-read-failed"):
        body = {"healthy": False, "seats": {"CLAUDE": {"healthy": False, "reason": reason}}}
        return urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(json.dumps(body).encode()))

    def verbs(self):
        return [event for event in self.events if event[0] in ("daemon-reload", "start", "reload", "kill")]

    def assert_old_release_on_disk(self):
        self.assertEqual(os.readlink(self.base / "current"), self.old)
        self.assertEqual((self.units / self.ROUTER).read_text(), self.unit_text(self.old))
        self.assertEqual((self.units / self.FRONT).read_text(), "fixture front")

    def assert_refused_and_nothing_started(self, upgrade, words):
        self.events.clear()
        with self.assertRaisesRegex(UpgradeRefused, words):
            upgrade.restore_old()
        self.assertEqual(self.verbs(), [])

    def installed_unit_kills_the_group(self, mode="mixed"):
        self.unit_kill_mode = self.loaded_kill_mode = mode

    def spare_drop_in(self):
        return self.units / (self.ROUTER + ".d") / U.SPARE_WOKEN_WORK_DROP_IN

    def test_a_router_whose_unit_kills_the_group_is_stopped_without_killing_it(self):
        for mode in ("mixed", "control-group"):
            with self.subTest(mode=mode):
                self.installed_unit_kills_the_group(mode)
                self.start_process(self.old_argv())
                upgrade = self.upgrade()
                self.events.clear()
                upgrade.quiesce()
                self.assertEqual(self.kill_mode_at_stop, "process")
                stops = [n for n, event in enumerate(self.events) if event[0] == "stop"]
                reloads = [n for n, event in enumerate(self.events) if event[0] == "daemon-reload"]
                self.assertLess(reloads[0], stops[0])
                self.assertGreater(reloads[-1], stops[-1])
                self.assertFalse(self.spare_drop_in().exists())
                self.assertEqual(self.loaded_kill_mode, mode)

    def test_a_drop_in_a_person_put_under_that_name_is_never_touched(self):
        self.installed_unit_kills_the_group()
        self.spare_drop_in().parent.mkdir()
        ours = b"[Service]\nKillMode=process\n"
        for label, content, mode in (
            ("other settings", b"[Service]\nNice=10\n", 0o644),
            ("ours and more", ours + b"Nice=10\n", 0o644),
            ("not text", b"\xff\xfe", 0o644),
            ("unreadable", ours, 0o000),
        ):
            with self.subTest(label):
                self.spare_drop_in().write_bytes(content)
                self.spare_drop_in().chmod(mode)
                self.start_process(self.old_argv())
                upgrade = self.upgrade()
                self.events.clear()
                if mode or os.geteuid():  # root reads a file of any mode
                    with self.assertRaisesRegex(UpgradeRefused, "did not write is in the way"):
                        upgrade.quiesce()
                    self.assertFalse([event for event in self.events if event[0] == "stop"])
                self.spare_drop_in().chmod(0o644)
                self.assertEqual(self.spare_drop_in().read_bytes(), content)
                self.spare_drop_in().unlink()

    def test_one_an_interrupted_upgrade_left_is_used_and_removed(self):
        self.installed_unit_kills_the_group()
        upgrade = self.upgrade()
        self.spare_drop_in().parent.mkdir()
        self.spare_drop_in().write_text("[Service]\nKillMode=process\n")
        upgrade.quiesce()
        self.assertEqual(self.kill_mode_at_stop, "process")
        self.assertFalse(self.spare_drop_in().exists())

    def test_a_drop_in_that_cannot_be_removed_does_not_hide_the_refusal(self):
        self.installed_unit_kills_the_group()
        self.drop_in_is_taken = False
        upgrade = self.upgrade()
        with mock.patch.object(Path, "unlink", autospec=True, side_effect=refuse_drop_in_removal):
            with self.assertRaisesRegex(UpgradeRefused, "would kill what its woken chats"):
                upgrade.quiesce()

    def test_a_failure_between_the_stops_still_spares_the_group_at_recovery(self):
        self.installed_unit_kills_the_group()

        def bindings_move(unit):
            if unit == self.FRONT:
                binding = {"session_id": "00000000-0000-4000-8000-000000000001", "letter": "AA"}
                binding.update(generation=1, host="", at=0)
                wake_router.atomic_write(self.state / "topics.json", {"topic": binding})

        self.on_stop = bindings_move
        upgrade = self.upgrade()
        with self.assertRaisesRegex(UpgradeRefused, "topic bindings custody changed"):
            upgrade.quiesce()
        self.assertTrue(self.spare_drop_in().exists())
        self.assertIsNone(self.kill_mode_at_stop)  # the router is still running
        with self.assertRaises(UpgradeRefused):  # custody moved, so a person recovers
            upgrade.recover_stopped()
        self.assertEqual(self.kill_mode_at_stop, "process")
        self.assertFalse(self.spare_drop_in().exists())

    def test_a_unit_that_already_spares_the_group_gets_no_drop_in(self):
        upgrade = self.upgrade()
        self.events.clear()
        upgrade.quiesce()
        self.assertNotIn(("daemon-reload",), self.events)
        self.assertFalse(self.spare_drop_in().parent.exists())

    def test_nothing_is_stopped_when_systemd_does_not_take_the_change(self):
        for label, broken in (
            ("the mode did not change", lambda: setattr(self, "drop_in_is_taken", False)),
            ("the reload failed", lambda: self.failing.add(("daemon-reload",))),
        ):
            with self.subTest(label):
                self.installed_unit_kills_the_group()
                self.drop_in_is_taken, self.failing = True, set()
                broken()
                upgrade = self.upgrade()
                self.events.clear()
                with self.assertRaisesRegex(UpgradeRefused, "would kill what its woken chats"):
                    upgrade.quiesce()
                self.assertFalse([event for event in self.events if event[0] == "stop"])
                self.assertFalse(getattr(upgrade, "stop_attempted", False))
                self.assertFalse(self.spare_drop_in().exists())

    def test_a_readiness_timeout_ends_with_the_old_router_healthy_and_the_front_up(self):
        upgrade = self.recovered_after_a_failed_readiness()
        self.health.side_effect = self.keyless_until_reloaded
        upgrade.restore_old()
        self.assert_old_release_on_disk()
        self.assertEqual(
            self.verbs(),
            [
                ("daemon-reload",),
                ("start", self.ROUTER),
                ("reload", self.ROUTER),
                ("start", self.FRONT),
            ],
        )
        argv = (self.proc / "123/cmdline").read_bytes().split(b"\0")
        self.assertNotIn(b"--start-quiesced", argv)

    def test_a_stop_boundary_that_was_not_verified_stays_stopped(self):
        # The recovery itself returns normally here, so only the unfinished quiesce holds it.
        upgrade = self.upgrade()

        def uncertain(unit):
            if unit == self.ROUTER:
                row = {"wake_id": "u", "status": "unknown", "delivered": None}
                (self.state / "done/u.json").write_text(json.dumps(row))

        self.on_stop = uncertain
        with self.assertRaisesRegex(UpgradeRefused, "new delivery uncertainty"):
            upgrade.quiesce()
        upgrade.recover_stopped()
        self.assert_refused_and_nothing_started(upgrade, "stop boundary was not fully verified")

    def test_an_activation_request_is_never_rolled_back(self):
        upgrade = self.upgrade()
        upgrade.quiesce()
        self.install_candidate()
        self.failing = {("start", self.FRONT)}
        ready = {"healthy": True, "seats": {}}
        answers = [dict(ready, upgrade_quiesced=True), dict(ready, upgrade_quiesced=False)]
        with mock.patch.object(U, "wait_health", side_effect=answers):
            with self.assertRaisesRegex(UpgradeRefused, "TLS intake start failed"):
                upgrade.promote()
        with self.assertRaisesRegex(UpgradeRefused, "post-activation recovery"):
            upgrade.recover_stopped()
        self.assert_refused_and_nothing_started(upgrade, "activation was requested")

    def test_custody_that_moved_while_the_candidate_was_up_stays_stopped(self):
        # A test row is not intake, so the recovery passes;  custody is still not what it was at the stop.
        def row():
            (self.state / "wakes.jsonl").write_text('{"wake_id": "probe", "test": true}\n')

        upgrade = self.recovered_after_a_failed_readiness(row)
        self.assert_refused_and_nothing_started(upgrade, "not verified unchanged")

    def test_a_unit_that_would_not_stop_leaves_everything_stopped(self):
        upgrade = self.upgrade()
        upgrade.quiesce()
        self.install_candidate()
        self.failed_readiness(upgrade)
        self.failing = {("stop", self.ROUTER)}
        with self.assertRaisesRegex(UpgradeRefused, "unverified"):
            upgrade.recover_stopped()
        self.assert_refused_and_nothing_started(upgrade, "not verified unchanged")

    def test_a_failed_reload_of_the_units_starts_nothing(self):
        upgrade = self.recovered_after_a_failed_readiness()
        self.failing = {("daemon-reload",)}
        with self.assertRaisesRegex(UpgradeRefused, "daemon-reload failed"):
            upgrade.restore_old()
        self.assertEqual(self.verbs(), [("daemon-reload",)])

    def test_a_router_that_does_not_start_is_reported_and_the_front_stays_down(self):
        upgrade = self.recovered_after_a_failed_readiness()
        self.failing = {("start", self.ROUTER)}
        with self.assertRaisesRegex(UpgradeRefused, "old router did not start"):
            upgrade.restore_old()
        self.assertNotIn(("start", self.FRONT), self.events)

    def test_a_process_that_is_not_the_old_release_gets_no_front(self):
        upgrade = self.recovered_after_a_failed_readiness()
        self.argv_of_started_router = [*self.old_argv(), "--start-quiesced"]
        with self.assertRaisesRegex(UpgradeRefused, "not proven to be the old release"):
            upgrade.restore_old()
        self.assertNotIn(("start", self.FRONT), self.events)

    def stays_unhealthy(self, health):
        """Run the restore on a fake clock against a router that never becomes healthy."""
        upgrade = self.recovered_after_a_failed_readiness()
        now = [0.0]

        def sleep(seconds):
            now[0] += seconds

        self.health.side_effect = health
        with (
            mock.patch.object(U.time, "monotonic", lambda: now[0]),
            mock.patch.object(U.time, "sleep", sleep),
            self.assertRaises(UpgradeRefused) as refused,
        ):
            upgrade.restore_old()
        self.assertGreaterEqual(now[0], U.RESTORE_WAIT_SECONDS)
        return str(refused.exception)

    def test_an_old_router_that_stays_unhealthy_is_left_running_and_reported(self):
        def always(_port):
            raise self.unhealthy()

        words = self.stays_unhealthy(always)
        self.assertIn("did not answer healthy", words)
        self.assertIn("CLAUDE: routine-key-unavailable", words)
        self.assert_old_release_on_disk()
        # Keyless, the front waits for the key, and is opened when the wait ends:  nothing else would open it.
        self.assertEqual(self.verbs()[-1], ("start", self.FRONT))
        self.assertEqual(self.verbs().count(("start", self.FRONT)), 1)
        self.assertNotIn("stop", [event[0] for event in self.events])
        reloads = self.events.count(("reload", self.ROUTER))
        most = U.RESTORE_WAIT_SECONDS // U.RESTORE_RELOAD_SECONDS + 1
        self.assertTrue(1 < reloads <= most, reloads)

    def test_a_router_that_never_answers_is_never_sent_a_reload(self):
        # Before its handler is installed, SIGHUP ends the router.
        words = self.stays_unhealthy(ConnectionRefusedError("fixture"))
        self.assertIn("no health answer", words)
        self.assertNotIn(("reload", self.ROUTER), self.events)

    def test_a_seat_down_for_another_reason_does_not_keep_the_front_closed(self):
        def always(_port):
            raise self.unhealthy(reason="registry-not-configured")

        words = self.stays_unhealthy(always)
        self.assertIn("did not answer healthy (CLAUDE: registry-not-configured)", words)
        verbs = self.verbs()
        # Opened on the first answer, with the reloads going on behind it.
        self.assertEqual(
            verbs[:4],
            [("daemon-reload",), ("start", self.ROUTER), ("start", self.FRONT), ("reload", self.ROUTER)],
        )
        self.assertEqual(verbs.count(("start", self.FRONT)), 1)
        self.assertGreater(verbs.count(("reload", self.ROUTER)), 1)

    def test_a_router_that_exits_during_the_wait_is_reported_as_not_running(self):
        def exits(_port):
            shutil.rmtree(self.proc / "123", ignore_errors=True)
            raise ConnectionRefusedError("fixture")

        words = self.stays_unhealthy(exits)
        self.assertIn("the old router is not running", words)
        self.assertIn("no health answer", words)
        self.assertNotIn(("start", self.FRONT), self.events)

    def test_an_interrupt_during_the_wait_still_opens_the_front(self):
        upgrade = self.recovered_after_a_failed_readiness()
        self.health.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            upgrade.restore_old()
        self.assertIn(("start", self.FRONT), self.events)
        self.assertTrue(upgrade.front_started)

    def test_an_interrupt_is_not_replaced_by_the_refusal_to_open_the_front(self):
        upgrade = self.recovered_after_a_failed_readiness()
        self.argv_of_started_router = [*self.old_argv(), "--start-quiesced"]
        self.health.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            upgrade.restore_old()
        self.assertNotIn(("start", self.FRONT), self.events)
        self.assertFalse(upgrade.front_started)

    def test_a_reply_cut_short_is_waited_through(self):
        class Cut(io.BytesIO):
            def read(self, *_args):
                raise http.client.IncompleteRead(b"")

        upgrade = self.recovered_after_a_failed_readiness()
        replies = [
            http.client.IncompleteRead(b""),
            http.client.BadStatusLine("fixture"),
            urllib.error.HTTPError("u", 503, "x", {}, Cut()),
            {"healthy": True, "seats": {}},
        ]

        def health(_port):
            self.events.append(("health",))
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        self.health.side_effect = health
        upgrade.restore_old()
        # A 503 whose body cannot be read names no seat, so it does not open the front early.
        order = [e for e in self.events if e in (("health",), ("start", self.FRONT))]
        self.assertEqual(order, [("health",)] * 4 + [("start", self.FRONT)])

    def test_only_a_healthy_answer_out_of_quiescence_ends_the_wait(self):
        upgrade = self.recovered_after_a_failed_readiness()
        self.health.reset_mock()
        self.health.side_effect = [
            {"healthy": False, "seats": {}},
            {"healthy": True, "upgrade_quiesced": True, "seats": {}},
            {"healthy": True, "upgrade_quiesced": False, "seats": {}},
        ]
        upgrade.restore_old()
        self.assertEqual(self.health.call_count, 3)

    def test_a_leftover_candidate_gets_no_front(self):
        upgrade = self.recovered_after_a_failed_readiness()
        program = str(self.base / self.new / "scripts/simple-chat")
        self.argv_of_started_router = ["python", program, "wake-router", "serve"]
        with self.assertRaisesRegex(UpgradeRefused, "not proven to be the old release"):
            upgrade.restore_old()
        self.assertNotIn(("start", self.FRONT), self.events)

    def test_a_front_that_does_not_start_is_reported(self):
        upgrade = self.recovered_after_a_failed_readiness()
        self.failing = {("start", self.FRONT)}
        with self.assertRaisesRegex(UpgradeRefused, "TLS front did not start"):
            upgrade.restore_old()
        self.assertFalse(upgrade.front_started)

    def test_old_release_bytes_that_changed_start_nothing(self):
        upgrade = self.recovered_after_a_failed_readiness()
        (self.base / self.old / "scripts" / "simple-chat").write_text("changed")
        self.assert_refused_and_nothing_started(upgrade, "installed release changed")
        self.assertEqual(os.readlink(self.base / "current"), self.new)

    def test_a_process_read_that_fails_before_any_stop_leaves_the_units_alone(self):
        upgrade = self.upgrade()
        self.events.clear()
        self.failing = {("show", "--property=MainPID", "--value", self.FRONT)}
        with self.assertRaisesRegex(UpgradeRefused, "cannot establish prior unit process"):
            upgrade.quiesce()
        self.assertFalse(getattr(upgrade, "stop_attempted", False))
        self.assertNotIn("stop", [event[0] for event in self.events])

    def test_a_stop_command_that_fails_counts_as_attempted(self):
        upgrade = self.upgrade()
        self.failing = {("stop", self.FRONT)}
        with self.assertRaisesRegex(UpgradeRefused, "unit stop failed"):
            upgrade.quiesce()
        self.assertTrue(upgrade.stop_attempted)

    def test_the_failed_reads_marker_is_gone_before_the_old_router_starts(self):
        home = self.base.parent / "home"
        state = home / ".local" / "state" / "fleet-knobs"
        state.mkdir(parents=True)
        marker = state / "fetch-failed-wake-router.json"
        marker.write_text("{}")
        other = state / "fetch-failed.json"
        other.write_text("{}")
        upgrade = self.recovered_after_a_failed_readiness()
        upgrade.service_home = home
        seen = []
        real = self.start_process

        def start_process(argv):
            seen.append(marker.exists())
            real(argv)

        self.start_process = start_process
        upgrade.restore_old()
        self.assertEqual(seen, [False])
        self.assertTrue(other.exists(), "only the router's folder is forgotten")

    def test_a_later_reload_that_works_is_not_reported_as_failed(self):
        self.failing = {("reload", self.ROUTER)}

        def fails_once(_port):
            if ("reload", self.ROUTER) in self.events:
                self.failing = set()
            raise self.unhealthy()

        words = self.stays_unhealthy(fails_once)
        self.assertGreater(self.events.count(("reload", self.ROUTER)), 1)
        self.assertNotIn("a reload, which reads", words)

    def test_a_reload_that_fails_is_said(self):
        upgrade = self.recovered_after_a_failed_readiness()
        self.failing = {("reload", self.ROUTER)}

        def never_healthy(port):
            raise self.unhealthy()

        self.health.side_effect = never_healthy
        with mock.patch.object(U, "RESTORE_WAIT_SECONDS", 0):
            with self.assertRaisesRegex(UpgradeRefused, "a reload, which reads"):
                upgrade.restore_old()


class CandidateStartup(unittest.TestCase):
    def run_case(self, mutation=False):
        import subprocess
        import sys

        code = """import os,sys,json,re
from unittest import mock
from types import SimpleNamespace
from simple_tools import router_upgrade as U,wake_router as WR,wake_service as S,wake_settings as WS
platform=WR.Platform('CLAUDE','claude','@claude',re.compile('.*'),lambda *a:(_ for _ in ()).throw(AssertionError('delivery')))
r=WR.Router(platform,{'SIMPLE_TOOLS_OPERATOR_REGISTRY_URL':'https://fixture.invalid','SIMPLE_TOOLS_OPERATOR_REGISTRY_KEY':'fixture'}, {},__import__('pathlib').Path('/must-not-write'),lambda:('r'*48,''),review_key=lambda:('s'*48,''))
seats=WR.Seats([r])
def build(env):
 if os.environ.get('MUTATION')=='1':open('/tmp/forbidden-router-upgrade-fixture','w').write('bad')
 return SimpleNamespace(seats=seats)
with mock.patch.object(WS,'preflight'),mock.patch.object(S,'build',side_effect=build),mock.patch.object(WR.Router,'pick',return_value=WR.Pick(reason='required-session-missing')):
 result=U.qualify_candidate(dict(os.environ));print(json.dumps(result))
"""
        env = dict(__import__("os").environ, MUTATION="1" if mutation else "0")
        return subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )

    def test_actual_qualification_http_canary_no_workers_no_delivery(self):
        result = self.run_case()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout.splitlines()[-1])["qualified"])

    def test_actual_build_cannot_write_real_state(self):
        result = self.run_case(True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("candidate attempted write outside isolated state", result.stderr)


class RealActivation(unittest.TestCase):
    def test_actual_serve_stays_quiesced_and_duplicate_signals_start_once(self):
        import signal
        import socket
        import subprocess
        import sys
        import time
        import urllib.request

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        code = """import sys,re
from simple_tools import wake_router as W
p=W.Platform('CLAUDE','claude','@claude',re.compile('.*'),lambda *a:None)
r=W.Router(p,{}, {},__import__('pathlib').Path('/not-used'),lambda:('r'*48,''))
s=W.Seats([r]);count=[]
def start():count.append(1)
s.start=start
s.health=lambda:(200,{'healthy':True,'seats':{},'upgrade_quiesced':getattr(s,'upgrade_quiesced',True),'starts':len(count)})
s.stop=lambda:True
raise SystemExit(W.serve(s,'127.0.0.1',int(sys.argv[1]),start_quiesced=True))
"""
        child = subprocess.Popen(
            [sys.executable, "-c", code, str(port)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:

            def read():
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/health", timeout=2
                ) as reply:
                    return json.load(reply)

            for _ in range(50):
                try:
                    answer = read()
                    break
                except OSError:
                    time.sleep(0.05)
            self.assertTrue(answer["upgrade_quiesced"])
            self.assertEqual(answer["starts"], 0)
            child.send_signal(signal.SIGUSR1)
            child.send_signal(signal.SIGUSR1)
            for _ in range(50):
                answer = read()
                if not answer["upgrade_quiesced"]:
                    break
                time.sleep(0.02)
            self.assertFalse(answer["upgrade_quiesced"])
            self.assertEqual(answer["starts"], 1)
            child.send_signal(signal.SIGUSR1)
            time.sleep(0.05)
            self.assertEqual(read()["starts"], 1)
        finally:
            child.terminate()
            _out, err = child.communicate(timeout=10)
        self.assertEqual(child.returncode, 0, err)


class SlowActivation(unittest.TestCase):
    def test_term_after_usr1_waits_for_slow_replay_then_stops_no_late_workers(self):
        import signal
        import socket
        import subprocess
        import sys

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        code = """import sys,re,time
from simple_tools import wake_router as W
p=W.Platform('CLAUDE','claude','@claude',re.compile('.*'),lambda *a:None)
r=W.Router(p,{}, {},__import__('pathlib').Path('/not-used'),lambda:('r'*48,''))
s=W.Seats([r])
def start():
 print('activation-start',flush=True);time.sleep(0.6);print('activation-end',flush=True)
def stop():print('stopped',flush=True);return True
s.start=start;s.stop=stop;s.health=lambda:(200,{'healthy':True})
raise SystemExit(W.serve(s,'127.0.0.1',int(sys.argv[1]),start_quiesced=True))
"""
        child = subprocess.Popen(
            [sys.executable, "-c", code, str(port)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertIn("listening", child.stdout.readline())
            child.send_signal(signal.SIGUSR1)
            self.assertEqual(child.stdout.readline().strip(), "activation-start")
            child.send_signal(signal.SIGTERM)
            out, err = child.communicate(timeout=10)
            self.assertEqual(child.returncode, 0, err)
            self.assertEqual(out.splitlines(), ["activation-end", "stopped"])
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=5)


class InstallerRecovery(unittest.TestCase):
    def test_actual_installer_catches_quiesce_and_promotion_failures_once(self):

        for failure in (
            "snapshot",
            "prestop-census",
            "prestop-release",
            "front-stop",
            "router-stop",
            "stopped-census",
            "new-unknown",
            "new-delivery",
        ):
            with self.subTest(failure=failure):
                self.run_installer_failure(failure)

    # The upgrades that fail the candidate's readiness:  what the restore meets afterwards differs.
    READINESS = (
        "restored",
        "unhealthy",
        "interrupted",
        "interrupted-restore",
        "front-down",
        "hung-up",
        "dropped",
        "older-release",
    )

    def test_actual_installer_starts_the_old_service_again_after_a_readiness_timeout(self):
        # AFC-1107:  the incident.  `restored` is healthy, `unhealthy` is not, `interrupted` is Ctrl-C before
        # the restore and `interrupted-restore` during it, `front-down` is Ctrl-C during it with the old
        # router gone, so the front cannot be opened, `hung-up` gets SIGHUP and SIGTERM during the recovery
        # and again during the restore, `dropped` cannot write its report, and `older-release` has no
        # restore to call.
        for failure in self.READINESS:
            with self.subTest(failure=failure):
                self.run_installer_failure(failure)

    def run_installer_failure(self, failure):
        import contextlib
        import io
        import os
        import signal
        from unittest import mock

        from simple_tools import router_upgrade as U
        from simple_tools.tests.test_wake_router_install import (
            INSTALL,
            TAILNET,
            Fixture,
            program,
        )

        f = Fixture(self)
        first = f.install("--start")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        eligible = failure in self.READINESS
        old_sha = f.current_sha()
        old_units = {path.name: path.read_bytes() for path in f.units.glob("*.service")}
        if eligible:
            f.run_router_from(old_sha)  # what the restored unit's process is checked against
            f.advance("next")
        (f.root / "systemctl.log").unlink()  # only the upgrade's own calls are checked
        state = f.root / "custody-state"
        state.mkdir()
        (state / "done").mkdir()
        (state / "pending").mkdir()
        events = []
        real_census = U.census
        real_write = U.durable_write
        phase = {"stops": 0, "failed": False}
        marker = f.home / ".local" / "state" / "fleet-knobs" / "fetch-failed-wake-router.json"
        held = []  # what SIGHUP and SIGTERM meet while the failure is handled

        def hang_up():
            # A child started now inherits only SIG_IGN:  exec puts a Python handler back to the default.
            held.extend(signal.getsignal(number) for number in (signal.SIGHUP, signal.SIGTERM))
            os.kill(os.getpid(), signal.SIGHUP)
            os.kill(os.getpid(), signal.SIGTERM)

        class Candidate(U.ControlledUpgrade):
            def __init__(
                self,
                host,
                base,
                unit_dir,
                proc_root,
                scripts,
                interpreter,
                port,
            ):
                self.host, self.base, self.unit_dir, self.proc_root = (
                    host,
                    base,
                    unit_dir,
                    proc_root,
                )
                self.front, self.router = (
                    "afc-wake-tls.service",
                    "afc-wake-router.service",
                )
                self.current = os.readlink(base / "current")
                self.old_manifest = U.tree_manifest(base / self.current / "scripts")
                self.candidate_manifest = U.tree_manifest(scripts)
                self.units = {
                    name: (unit_dir / name).read_bytes()
                    for name in (self.front, self.router)
                }
                self.roots = {"CLAUDE": str(state)}
                self.before = real_census(self.roots)
                self.qualified = {"qualified": True}
                self.snapshot = base / "upgrade-fixture-snapshot"
                self.port = port

            def verify_old(self):
                if failure == "prestop-release":
                    raise U.UpgradeRefused("injected original immutable release failure")
                return super().verify_old()

            def recover_stopped(self):
                events.append("recovery")
                if failure == "hung-up":
                    hang_up()
                return super().recover_stopped()

            def promote(self):
                if eligible:
                    events.append("candidate " + os.readlink(self.base / "current")[-40:])
                    # The candidate's own failed read leaves this behind.
                    marker.parent.mkdir(parents=True, exist_ok=True)
                    marker.write_text("{}")
                    if failure == "interrupted":
                        raise KeyboardInterrupt
                    raise U.UpgradeRefused("candidate readiness/quiescence acknowledgement timed out")
                self.activation_requested = True
                row = {
                    "wake_id": "one",
                    "status": "unknown" if failure == "new-unknown" else "completed",
                    "delivered": None if failure == "new-unknown" else True,
                }
                (state / "done/one.json").write_text(json.dumps(row))
                raise U.UpgradeRefused("injected original promotion failure")

        def stop(host, unit, proc, before_stop=lambda: None):
            before_stop()
            phase["stops"] += 1
            if not phase["failed"] and (
                (failure == "front-stop" and unit == "afc-wake-tls.service")
                or (failure == "router-stop" and unit == "afc-wake-router.service")
            ):
                phase["failed"] = True
                raise U.UpgradeRefused("injected original stop failure")

        def census_fault(roots, **kwargs):
            if failure == "prestop-census" and phase["stops"] == 0:
                raise U.UpgradeRefused("injected original pre-stop census failure")
            if (
                failure == "stopped-census"
                and phase["stops"] == 2
                and not phase["failed"]
            ):
                phase["failed"] = True
                raise U.UpgradeRefused("injected original stopped census failure")
            return real_census(roots, **kwargs)

        def write_fault(path, data, mode):
            if (
                failure == "snapshot"
                and path.parent.name == "upgrade-fixture-snapshot"
                and not phase["failed"]
            ):
                phase["failed"] = True
                raise OSError("injected original snapshot failure")
            return real_write(path, data, mode)

        if failure == "older-release":
            Candidate.restore_old = None
        ns = program(INSTALL)
        output = Dropped() if failure == "dropped" else io.StringIO()
        seen = []  # what had been reported when the restored router was first asked for its health
        signalled = []  # signals the installer let through to its caller

        def outer(number, _frame):
            signalled.append(number)

        # The test's own handlers first:  a signal the installer does not hold lands here, not on the runner.
        for number in (signal.SIGHUP, signal.SIGTERM):
            self.addCleanup(signal.signal, number, signal.signal(number, outer))

        def answer(_port):
            if not seen:
                seen.append(output.getvalue())
                if failure == "hung-up":
                    hang_up()
            if failure == "unhealthy":
                raise ConnectionRefusedError("fixture")
            if failure == "front-down":
                (f.root / "mainpid-afc-wake-router.service").unlink()  # the old router has exited
                raise KeyboardInterrupt
            if failure == "interrupted-restore":
                raise KeyboardInterrupt
            return {"healthy": True, "seats": {}}

        health = mock.Mock(side_effect=answer)
        interrupted = (
            self.assertRaises(KeyboardInterrupt)
            if failure in ("interrupted", "interrupted-restore", "front-down")
            else contextlib.nullcontext()
        )
        result = 1
        with (
            mock.patch.object(U, "ControlledUpgrade", Candidate),
            mock.patch.object(U, "stopped", stop),
            mock.patch.object(U, "census", census_fault),
            mock.patch.object(U, "durable_write", write_fault),
            # Always mocked:  port 8794 may hold the live router.
            mock.patch.object(U, "health", health),
            mock.patch.object(U, "RESTORE_WAIT_SECONDS", 0),
            contextlib.redirect_stdout(output),
            interrupted,
        ):
            result = ns["main"](
                [
                    "--repo",
                    str(f.src),
                    "--tailnet-addr",
                    TAILNET,
                    "--controlled-upgrade",
                    "--start",
                ],
                {
                    "PATH": os.environ["PATH"],
                    "WAKE_ROUTER_TEST_ROOT": str(f.root),
                },
                os.getuid(),
            )
        self.assertEqual(result, 1, output.getvalue())
        self.assertEqual(signalled, [])
        if failure == "hung-up":
            self.assertEqual(held, [signal.SIG_IGN] * 4)  # during the recovery and the restore
        for number in (signal.SIGHUP, signal.SIGTERM):
            self.assertIs(signal.getsignal(number), outer)  # put back afterwards
        if failure == "older-release":
            self.assertIn("old service: not started again: the fetched release cannot restore it", output.getvalue())
            self.assertNotIn("--user start ", (f.root / "systemctl.log").read_text())
            return
        if eligible:
            # The failure is said before the restore starts, so a session lost during it has been told.
            if failure != "dropped":
                self.assertIn("controlled upgrade failed", seen[0])
                self.assertNotIn("old service:", seen[0])
            self.assert_old_service_started(f, failure, events, output.getvalue(), old_sha, old_units)
            return
        health.assert_not_called()
        if failure not in ("snapshot", "prestop-census", "prestop-release"):
            self.assertIn("old service: not started again: UpgradeRefused", output.getvalue())
            log = f.root / "systemctl.log"
            self.assertNotIn("--user start ", log.read_text() if log.exists() else "")
        if failure in ("snapshot", "prestop-census", "prestop-release"):
            self.assertEqual(events, [], output.getvalue())
            self.assertEqual(phase["stops"], 0)
            self.assertIn("live units left unchanged", output.getvalue())
        else:
            self.assertEqual(events, ["recovery"], output.getvalue())
            self.assertIn("recovery outcome:", output.getvalue())
        if failure in ("new-unknown", "new-delivery"):
            recovered = json.loads(
                (f.base / "upgrade-fixture-snapshot/recovery-census.json").read_text()
            )
            self.assertEqual(recovered["phase"], "post-activation")
            self.assertTrue(recovered["census"]["receipts"])
            self.assertIn("original promotion failure", output.getvalue())

    def assert_old_service_started(self, f, failure, events, output, old_sha, old_units):
        # The candidate really had been installed when it failed.
        self.assertEqual(len(events), 2, output)
        self.assertNotEqual(events[0], "candidate " + old_sha)
        self.assertEqual(events[1], "recovery")
        self.assertEqual(f.current_sha(), old_sha)
        self.assertEqual({path.name: path.read_bytes() for path in f.units.glob("*.service")}, old_units)
        # The installer told the upgrade whose home it is, so the failed read's marker is gone.
        marker = f.home / ".local" / "state" / "fleet-knobs" / "fetch-failed-wake-router.json"
        self.assertFalse(marker.exists(), output)
        calls = (f.root / "systemctl.log").read_text().splitlines()
        started = [call.split()[-1] for call in calls if call.startswith("systemctl --user start ")]
        units = ["afc-wake-router.service", "afc-wake-tls.service"]
        self.assertEqual(started, units[:1] if failure == "front-down" else units, output)
        if failure == "dropped":
            return
        self.assertIn("controlled upgrade failed", output)
        if failure == "unhealthy":
            self.assertIn("old service: started, but not verified healthy: UpgradeRefused", output)
            self.assertIn("did not answer healthy (no health answer)", output)
            self.assertIn("the TLS front was started", output)
        elif failure == "front-down":
            self.assertIn(
                "old service: started, but not verified healthy: KeyboardInterrupt;  the TLS front is not "
                "confirmed started, so wakes from the tailnet may not get in",
                output,
            )
            self.assertNotIn("the TLS front was started", output)
        elif failure == "interrupted-restore":
            self.assertIn(
                "old service: started, but not verified healthy: KeyboardInterrupt;  the TLS front was started",
                output,
            )
        else:
            self.assertIn("old service: running again and healthy on release %s" % old_sha[:12], output)


class PreflightReason(unittest.TestCase):
    """The installer says why a preflight refused, not only the error's type (AFC-1096)."""

    def output_for(self, error):
        import contextlib
        import io
        import os
        from unittest import mock

        from simple_tools import router_upgrade as U
        from simple_tools.tests.test_wake_router_install import (
            INSTALL,
            TAILNET,
            Fixture,
            program,
        )

        f = Fixture(self)
        first = f.install("--start")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        output = io.StringIO()
        ns = program(INSTALL)
        with (
            mock.patch.object(U, "ControlledUpgrade", side_effect=error),
            contextlib.redirect_stdout(output),
        ):
            ns["main"](
                ["--repo", str(f.src), "--tailnet-addr", TAILNET, "--controlled-upgrade",
                 "--start", "--dry-run"],
                {"PATH": os.environ["PATH"], "WAKE_ROUTER_TEST_ROOT": str(f.root)},
                os.getuid(),
            )
        return output.getvalue()

    def test_an_activation_that_times_out_names_the_seat_that_could_not_start(self):
        import io
        import urllib.error
        from unittest import mock

        from simple_tools import router_upgrade as U

        body = {"healthy": False, "seats": {
            "AA": {"healthy": False, "reason": "not-installed"},
            "ZC": {"healthy": False, "reason": "seat-not-served:start-error-OSError"},
            "AG": {"healthy": True}}}
        error = urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(json.dumps(body).encode()))
        with (
            mock.patch.object(U, "health", side_effect=error),
            mock.patch.object(U.time, "monotonic", side_effect=[0.0, U.HEALTH_WAIT_SECONDS + 1.0]),
            self.assertRaisesRegex(UpgradeRefused, r"timed out \(ZC: seat-not-served:start-error-OSError\)"),
        ):
            U.wait_health(1, False)

    def test_the_words_a_refusal_prints(self):
        from simple_tools.tests.test_wake_router_install import INSTALL, program

        words = program(INSTALL)["refusal_words"]
        self.assertEqual(words(UpgradeRefused("fixed words")), "UpgradeRefused (fixed words)")
        self.assertEqual(words(OSError("quoted value")), "OSError")

    def test_a_refusal_names_its_reason(self):
        text = self.output_for(UpgradeRefused("fixed refusal words"))
        self.assertIn("preflight refused: UpgradeRefused (fixed refusal words)", text)

    def test_another_error_shows_only_its_type(self):
        text = self.output_for(ValueError("quoted value"))
        self.assertIn("preflight refused: ValueError", text)
        self.assertNotIn("quoted value", text)


class ProcessIdentity(Custody):
    """A pid that the kernel gave to another process is not the old unit's process."""

    def proc_stat(self, starttime):
        tokens = ["S"] + ["0"] * 49
        tokens[19] = str(starttime)
        return ("123 (router) " + " ".join(tokens)).encode()

    def test_a_reused_pid_is_not_the_old_process(self):
        class Host:
            def __init__(self, root):
                self.root = root
                self.shown = 0

            def systemctl(self, *args):
                if args[0] == "show":
                    self.shown += 1
                    return 0, "123" if self.shown == 1 else "0", ""
                if args[0] == "stop":
                    # the old process is gone and the kernel gave its pid to another one
                    (self.root / "123" / "stat").write_bytes(self.stat)
                    (self.root / "123" / "cmdline").write_bytes(b"other-process\0")
                if args[0] == "is-active":
                    return 3, "inactive", ""
                return 0, "", ""

        process = self.root / "123"
        process.mkdir()
        (process / "stat").write_bytes(self.proc_stat(100))
        (process / "cmdline").write_bytes(b"wake-router\0")
        host = Host(self.root)
        host.stat = self.proc_stat(200)
        stopped(host, "unit", self.root)

    def test_the_same_process_after_the_stop_still_refuses(self):
        class Host:
            def __init__(self, root):
                self.root = root
                self.shown = 0

            def systemctl(self, *args):
                if args[0] == "show":
                    self.shown += 1
                    return 0, "123" if self.shown == 1 else "0", ""
                if args[0] == "is-active":
                    return 3, "inactive", ""
                return 0, "", ""

        process = self.root / "123"
        process.mkdir()
        (process / "stat").write_bytes(self.proc_stat(100))
        (process / "cmdline").write_bytes(b"wake-router\0")
        with self.assertRaisesRegex(UpgradeRefused, "previous unit process still exists"):
            stopped(Host(self.root), "unit", self.root)


class StopBoundary(Custody):
    """The stop boundary: nothing may be accepted once the units are stopped."""

    def pending(self, name="one"):
        import re

        from simple_tools import wake_router as WR

        platform = WR.Platform(
            "CLAUDE", "claude", "@claude", re.compile(".*"), lambda *a: None
        )
        router = WR.Router(platform, {}, {}, self.root, lambda: ("x" * 48, ""))
        router.accept(WR.Wake(name, seat="CLAUDE"))
        return self.root / "pending" / (name + ".json")

    def test_an_in_flight_wake_is_refused_unless_it_is_the_boundary(self):
        pending = self.pending()
        value = json.loads(pending.read_text())
        value["in_flight"] = True
        pending.write_text(json.dumps(value))
        with self.assertRaisesRegex(UpgradeRefused, "unsettled current delivery"):
            census(self.roots)
        boundary = census(self.roots, allow_in_flight=True)
        self.assertIn("SEATX/one", boundary["pending"])

    def test_a_new_receipt_after_the_stop_is_refused(self):
        boundary = census(self.roots)
        self.write("b")
        with self.assertRaisesRegex(UpgradeRefused, "new receipt after stop"):
            compare_stopped(boundary, census(self.roots))

    def test_a_new_pending_wake_after_the_stop_is_refused(self):
        boundary = census(self.roots)
        self.pending("two")
        with self.assertRaisesRegex(UpgradeRefused, "new pending wake after stop"):
            compare_stopped(boundary, census(self.roots))

    def test_a_new_log_entry_after_the_stop_is_refused(self):
        boundary = census(self.roots)
        (self.root / "wakes.jsonl").write_text(
            json.dumps(
                {"wake_id": "b", "status": "completed", "delivered": True, "code": ""}
            )
        )
        with self.assertRaises(UpgradeRefused):
            compare_stopped(boundary, census(self.roots))

    def test_the_drain_of_a_wake_in_flight_at_the_boundary_is_allowed(self):
        pending = self.pending()
        value = json.loads(pending.read_text())
        value["in_flight"] = True
        pending.write_text(json.dumps(value))
        boundary = census(self.roots, allow_in_flight=True)
        # the old service settles it while it stops
        pending.unlink()
        self.write("one", delivered=True)
        compare_stopped(boundary, census(self.roots))


class AuditHook(unittest.TestCase):
    def test_the_hook_denies_the_mutations_it_could_leave_open(self):
        import subprocess
        import sys

        from simple_tools.router_upgrade import READONLY_BOOTSTRAP

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.write_text("x")
            target = root / "target"
            calls = {
                "replace": "os.replace(%r, %r)" % (str(source), str(target)),
                "utime": "os.utime(%r, None)" % str(source),
                "fork": "os.fork()",
            }
            for name, call in calls.items():
                with self.subTest(name=name):
                    result = subprocess.run(
                        [
                            sys.executable,
                            "-I",
                            "-c",
                            READONLY_BOOTSTRAP + "\nimport os\n" + call,
                        ],
                        capture_output=True,
                        text=True,
                        timeout=15,
                        check=False,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(
                        "readonly candidate attempted mutation", result.stderr
                    )
            self.assertFalse(target.exists())


class BoundedActivation(unittest.TestCase):
    def test_a_hung_activation_does_not_hold_the_shutdown(self):
        import signal
        import socket
        import subprocess
        import sys

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        code = """import sys,re,time
from simple_tools import wake_router as W
W.ACTIVATION_JOIN_TIMEOUT=0.5
p=W.Platform('CLAUDE','claude','@claude',re.compile('.*'),lambda *a:None)
r=W.Router(p,{}, {},__import__('pathlib').Path('/not-used'),lambda:('r'*48,''))
s=W.Seats([r])
def start():
 print('activation-start',flush=True);time.sleep(30);print('activation-end',flush=True)
def stop():print('stopped',flush=True);return True
s.start=start;s.stop=stop;s.health=lambda:(200,{'healthy':True})
raise SystemExit(W.serve(s,'127.0.0.1',int(sys.argv[1]),start_quiesced=True))
"""
        child = subprocess.Popen(
            [sys.executable, "-c", code, str(port)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertIn("listening", child.stdout.readline())
            child.send_signal(signal.SIGUSR1)
            self.assertEqual(child.stdout.readline().strip(), "activation-start")
            child.send_signal(signal.SIGTERM)
            out, err = child.communicate(timeout=15)
            self.assertEqual(child.returncode, 0, err)
            self.assertIn("stopped", out)
            self.assertIn("activation did not finish", err)
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=5)


class LateStart(unittest.TestCase):
    def test_a_start_after_a_stop_adds_no_worker(self):
        import re

        from simple_tools import wake_router as WR

        platform = WR.Platform(
            "CLAUDE", "claude", "@claude", re.compile(".*"), lambda *a: None
        )
        with tempfile.TemporaryDirectory() as temporary:
            router = WR.Router(platform, {}, {}, Path(temporary), lambda: ("x" * 48, ""))
            router.stop(0.0)
            router.start()
            self.assertEqual(router._threads, [])


class ImportGuard(unittest.TestCase):
    def test_bootstrap_precedes_import_and_blocks_relative_escape(self):
        import subprocess
        import sys

        from simple_tools.router_upgrade import READONLY_BOOTSTRAP

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / "simple_tools"
            package.mkdir()
            (package / "__init__.py").write_text("")
            (package / "wake_service.py").write_text(
                "open('../escaped','w').write('bad')"
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-c",
                    READONLY_BOOTSTRAP
                    + "\nimport sys;sys.path.insert(0,sys.argv[1]);from simple_tools import wake_service",
                    str(root),
                ],
                cwd=package,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / "escaped").exists())
            self.assertIn("candidate attempted write", result.stderr)
