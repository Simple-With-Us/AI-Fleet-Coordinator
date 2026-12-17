"""The spool producers: temp-and-rename, 0640, O_NOFOLLOW refusals, the 50-row tails."""

import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
for _path in (os.path.dirname(_HERE), _HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import muster_spool


class SpoolBase(unittest.TestCase):
    def setUp(self):
        self._cleanup = tempfile.TemporaryDirectory()
        self.root = self._cleanup.name

    def tearDown(self):
        self._cleanup.cleanup()

    def spool(self):
        return muster_spool.Spool(self.root)

    def path(self, *names):
        return os.path.join(self.root, *names)


class DirectoryChecks(SpoolBase):
    def test_open_and_close(self):
        with self.spool() as spool:
            self.assertGreaterEqual(spool.fd, 0)
        self.assertIsNone(spool.fd)

    def test_missing_directory_refused(self):
        with self.assertRaises(muster_spool.SpoolUnsafe):
            muster_spool.Spool(self.path("absent"))

    def test_symlinked_spool_directory_refused(self):
        real = self.path("real")
        os.mkdir(real)
        link = self.path("link")
        os.symlink(real, link)
        with self.assertRaises(muster_spool.SpoolUnsafe):
            muster_spool.Spool(link)

    def test_file_as_spool_directory_refused(self):
        target = self.path("plain")
        with open(target, "w") as handle:
            handle.write("x")
        with self.assertRaises(muster_spool.SpoolUnsafe):
            muster_spool.Spool(target)

    def test_world_accessible_directory_refused(self):
        loose = self.path("loose")
        os.mkdir(loose, 0o755)
        with self.assertRaises(muster_spool.SpoolUnsafe):
            muster_spool.Spool(loose)

    def test_root_ownership_assert_applies_only_as_root(self):
        # Running as an ordinary user, a directory we own is fine; the same directory
        # checked as if root were running is refused.
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            if os.geteuid() == 0:
                muster_spool._check_directory_fd(fd, "spool")
            else:
                muster_spool._check_directory_fd(fd, "spool")
                with self.assertRaises(muster_spool.SpoolUnsafe):
                    muster_spool._check_directory_fd(fd, "spool", euid=0)
        finally:
            os.close(fd)

    def test_environment_override_and_precedence(self):
        with mock.patch.dict(os.environ, {muster_spool.SPOOL_DIR_ENV: self.root}):
            self.assertEqual(muster_spool.spool_root(), self.root)
            self.assertEqual(muster_spool.spool_root("/other"), "/other")
        self.assertEqual(muster_spool.spool_root(), muster_spool.SPOOL_DIR_DEFAULT)


class Writes(SpoolBase):
    BYTES = b"report bytes\n"

    def test_bytes_written_exactly(self):
        with self.spool() as spool:
            spool.write_bytes("server-status", self.BYTES)
        with open(self.path(muster_spool.SERVER_STATUS), "rb") as handle:
            self.assertEqual(handle.read(), self.BYTES)

    def test_mode_is_0640(self):
        with self.spool() as spool:
            spool.write_bytes("server-status", self.BYTES)
        info = os.stat(self.path(muster_spool.SERVER_STATUS))
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o640)

    def test_replace_over_an_existing_file(self):
        # The producer cadence replaces every run; the rename covers the old file.
        with self.spool() as spool:
            spool.write_bytes("resource-status", b"one\n")
            spool.write_bytes("resource-status", b"two\n")
        with open(self.path(muster_spool.RESOURCE_STATUS), "rb") as handle:
            self.assertEqual(handle.read(), b"two\n")

    def test_no_temporary_file_left_behind(self):
        with self.spool() as spool:
            spool.write_bytes("doctor-report", self.BYTES)
        self.assertEqual(os.listdir(self.root), [muster_spool.DOCTOR_REPORT])

    def test_read_bytes_round_trip_and_absent_none(self):
        with self.spool() as spool:
            spool.write_bytes("ops-allowlist", self.BYTES)
            self.assertEqual(spool.read_bytes("ops-allowlist"), self.BYTES)
            self.assertIsNone(spool.read_bytes("absent"))

    def test_bad_names_refused(self):
        with self.spool() as spool:
            for bad in ("a/b", ".", "..", "", "x\n"):
                with self.assertRaises(muster_spool.SpoolUnsafe):
                    spool.write_bytes(bad, self.BYTES)

    def test_symlinked_target_refused_and_untouched(self):
        # O_NOFOLLOW, fail closed: a link at the target is never renamed over, and the
        # bytes it points at outside the spool are never touched.
        outside = self.path("outside")
        with open(outside, "w") as handle:
            handle.write("do not touch")
        link = self.path(muster_spool.SERVER_STATUS)
        os.symlink(outside, link)
        with self.spool() as spool:
            with self.assertRaises(muster_spool.SpoolUnsafe):
                spool.write_bytes(muster_spool.SERVER_STATUS, self.BYTES)
        self.assertTrue(os.path.islink(link))
        with open(outside) as handle:
            self.assertEqual(handle.read(), "do not touch")
        self.assertEqual(os.listdir(self.root).count("outside"), 1)
        leftovers = [n for n in os.listdir(self.root) if n.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_directory_at_the_target_refused(self):
        os.mkdir(self.path(muster_spool.FLEET_VIEW_LANES))
        with self.spool() as spool:
            with self.assertRaises(muster_spool.SpoolUnsafe):
                spool.write_bytes(muster_spool.FLEET_VIEW_LANES, self.BYTES)


class Producers(SpoolBase):
    def test_plain_producers_copy_reader_bytes(self):
        reader = lambda: b"status\n"  # noqa: E731 - the injected reader of this build
        with self.spool() as spool:
            for name, produce in muster_spool.PRODUCERS.items():
                if produce is muster_spool.produce_server_ops_audit_tail:
                    continue
                if produce is muster_spool.produce_resource_policy_audit_tail:
                    continue
                produce(spool, reader)
                self.assertEqual(spool.read_bytes(name), b"status\n")

    def test_reader_must_return_bytes(self):
        with self.spool() as spool:
            with self.assertRaises(muster_spool.SpoolWriteFailed):
                muster_spool.produce_server_status(spool, lambda: "text")

    def test_audit_tail_truncates_to_50_rows(self):
        rows = [b'{"row":%d}' % n for n in range(60)]
        data = b"\n".join(rows) + b"\n"
        with self.spool() as spool:
            muster_spool.produce_server_ops_audit_tail(spool, lambda: data)
            written = spool.read_bytes(muster_spool.SERVER_OPS_AUDIT_TAIL)
        lines = written.split(b"\n")[:-1]
        self.assertEqual(len(lines), 50)
        self.assertEqual(lines[0], b'{"row":10}')
        self.assertEqual(lines[-1], b'{"row":59}')

    def test_audit_tail_default_matches_tail_rows(self):
        rows = [b'{"row":%d}' % n for n in range(55)]
        with self.spool() as spool:
            muster_spool.produce_resource_policy_audit_tail(spool, lambda: b"\n".join(rows))
            written = spool.read_bytes(muster_spool.RESOURCE_POLICY_AUDIT_TAIL)
        self.assertEqual(written, muster_spool.tail_rows(b"\n".join(rows)))

    def test_audit_tail_fewer_rows_than_50(self):
        rows = [b'{"row":%d}' % n for n in range(3)]
        with self.spool() as spool:
            muster_spool.produce_server_ops_audit_tail(spool,
                                                       lambda: b"\n".join(rows) + b"\n")
            written = spool.read_bytes(muster_spool.SERVER_OPS_AUDIT_TAIL)
        self.assertEqual(written, b"\n".join(rows) + b"\n")


class TailRows(unittest.TestCase):
    def test_last_50_complete_rows(self):
        rows = [b"r%d" % n for n in range(52)]
        data = b"\n".join(rows) + b"\n"
        kept = muster_spool.tail_rows(data)
        self.assertEqual(kept, b"".join(row + b"\n" for row in rows[2:]))

    def test_trailing_fragment_never_published(self):
        data = b"a\nb\nc"  # an append that never finished
        self.assertEqual(muster_spool.tail_rows(data), b"a\nb\n")

    def test_blank_lines_are_not_rows(self):
        self.assertEqual(muster_spool.tail_rows(b"a\n\n\nb\n"), b"a\nb\n")

    def test_empty_and_explicit_counts(self):
        self.assertEqual(muster_spool.tail_rows(b""), b"")
        self.assertEqual(muster_spool.tail_rows(b"a\nb\n", rows=1), b"b\n")
        with self.assertRaises(ValueError):
            muster_spool.tail_rows(b"a\n", rows=0)


class Inventory(SpoolBase):
    def test_write_and_read_one_platform(self):
        with self.spool() as spool:
            spool.write_inventory("mac", b'{"contract":"muster-seat-inventory/1"}')
            data = spool.read_inventory("mac")
        self.assertEqual(data, b'{"contract":"muster-seat-inventory/1"}')
        info = os.stat(self.path("server-seat-inventory", "mac"))
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o640)

    def test_inventory_absent_when_no_directory(self):
        with self.spool() as spool:
            self.assertIsNone(spool.read_inventory("mac"))

    def test_producer_writes_the_platform_file(self):
        with self.spool() as spool:
            muster_spool.produce_server_seat_inventory(spool, "linux", lambda: b"inv\n")
            self.assertEqual(spool.read_inventory("linux"), b"inv\n")

    def test_mode_of_the_inventory_directory(self):
        with self.spool() as spool:
            spool.write_inventory("mac", b"x")
        info = os.stat(self.path("server-seat-inventory"))
        self.assertFalse(stat.S_IMODE(info.st_mode) & 0o007)

    def test_bad_platform_names_refused(self):
        with self.spool() as spool:
            for bad in ("Mac", "1mac", "a/b", "", "x" * 33, "a_b"):
                with self.assertRaises(muster_spool.SpoolUnsafe):
                    spool.write_inventory(bad, b"x")

    def test_symlink_at_platform_target_refused(self):
        outside = self.path("outside-inv")
        with open(outside, "w") as handle:
            handle.write("keep")
        inventory = self.path(muster_spool.SEAT_INVENTORY_DIR)
        os.mkdir(inventory, 0o750)
        os.symlink(outside, os.path.join(inventory, "mac"))
        with self.spool() as spool:
            with self.assertRaises(muster_spool.SpoolUnsafe):
                spool.write_inventory("mac", b"x")
        with open(outside) as handle:
            self.assertEqual(handle.read(), "keep")

    def test_symlinked_inventory_directory_refused(self):
        real = self.path("elsewhere")
        os.mkdir(real)
        inventory = self.path(muster_spool.SEAT_INVENTORY_DIR)
        os.mkdir(inventory, 0o750)
        os.rmdir(inventory)
        os.symlink(real, inventory)
        with self.spool() as spool:
            with self.assertRaises(muster_spool.SpoolUnsafe):
                spool.write_inventory("mac", b"x")
            with self.assertRaises(muster_spool.SpoolUnsafe):
                spool.read_inventory("mac")

    def test_platform_name_ok(self):
        self.assertTrue(muster_spool.platform_name_ok("mac"))
        self.assertTrue(muster_spool.platform_name_ok("linux"))
        self.assertTrue(muster_spool.platform_name_ok("ipad-os-1"))
        for bad in ("Mac", "", "x" * 33, "1mac", "a_b", "a.b", "-mac"):
            self.assertFalse(muster_spool.platform_name_ok(bad), bad)


class ReaderRefusals(SpoolBase):
    def test_read_refuses_a_symlink(self):
        outside = self.path("secret")
        with open(outside, "w") as handle:
            handle.write("secret")
        os.symlink(outside, self.path(muster_spool.SERVER_STATUS))
        with self.spool() as spool:
            with self.assertRaises(muster_spool.SpoolUnsafe):
                spool.read_bytes(muster_spool.SERVER_STATUS)

    def test_read_refuses_a_directory(self):
        os.mkdir(self.path(muster_spool.DOCTOR_REPORT))
        with self.spool() as spool:
            with self.assertRaises(muster_spool.SpoolUnsafe):
                spool.read_bytes(muster_spool.DOCTOR_REPORT)


if __name__ == "__main__":
    unittest.main()
