"""muster_spool: the spool producers for the Muster server route.

`docs/muster-ios/design.md` section 2, The Spool.  The spool is `/var/lib/muster/spool/`
(root:root, mode 0770, a POSIX ACL giving jay rw and muster-pub r).  The producers run as
jay from the installed timer (`muster-spool.timer`, plus the `ExecStartPost=-` on jay's
`fleet-server-status.service`) and write raw files; projection happens in `muster-pub`
(`muster_pub.py`).  The producers write every file through a temporary file with a random
name, created `O_CREAT | O_EXCL | O_NOFOLLOW` and then `fchmod`ed to 0640, fsynced and
renamed over the target; they never copy with `cp` and never open an existing name for
writing.  The spool directory is opened `O_DIRECTORY | O_NOFOLLOW` and checked with `fstat`:
a directory, nothing for others, and root-owned when the producer runs as root (the
ownership assert is skipped otherwise, so tests can use their own directories).

No producer shells out to the real commands in this build.  Each producer takes the bytes
it publishes from an injected reader callable; the installed timer wires the real commands
(`fleet-server-status.py`, the helper's `--plan` reads, the doctor, `fleet-view`,
the Operator's folder and the helper's allowlist) to those callables in a later,
owner-approved installation step.

Dependencies: the standard library only.
"""

from __future__ import annotations

import os
import secrets
import stat

SPOOL_DIR_DEFAULT = "/var/lib/muster/spool"
SPOOL_DIR_ENV = "MUSTER_SPOOL_DIR"

SERVER_STATUS = "server-status"
SERVER_OPS_AUDIT_TAIL = "server-ops-audit-tail"
RESOURCE_POLICY_AUDIT_TAIL = "resource-policy-audit-tail"
RESOURCE_STATUS = "resource-status"
DOCTOR_REPORT = "doctor-report"
FLEET_VIEW_LANES = "fleet-view-lanes"
EAVESDROPPER_STATUS = "eavesdropper-status"
OPS_ALLOWLIST = "ops-allowlist"
SEAT_INVENTORY_DIR = "server-seat-inventory"

TEMP_PREFIX = ".muster-spool."
TEMP_SUFFIX = ".tmp"

DEFAULT_TAIL_ROWS = 50

_OPEN_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_PLATFORM_FIRST = "abcdefghijklmnopqrstuvwxyz"


class SpoolUnsafe(Exception):
    """The spool directory or one of its names is not what the design describes."""


class SpoolWriteFailed(Exception):
    """A producer could not write its file; the spool is unchanged."""


def spool_root(override=None):
    """The spool root directory: the argument, else MUSTER_SPOOL_DIR, else the default."""
    if override is not None:
        return override
    from_env = os.environ.get(SPOOL_DIR_ENV)
    if from_env:
        return from_env
    return SPOOL_DIR_DEFAULT


def _check_directory_fd(fd, what, euid=None):
    """fstat checks every opened spool directory must pass, or SpoolUnsafe."""
    if euid is None:
        euid = os.geteuid()
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode):
        raise SpoolUnsafe(f"{what} is not a directory")
    # Design: mode 0770 for the spool root, nothing for others.  The POSIX ACL lives in
    # the group class, so the group bits are not checked here; the other bits must be empty.
    if info.st_mode & 0o007:
        raise SpoolUnsafe(f"{what} grants access to others")
    if euid == 0 and info.st_uid != 0:
        # The ownership assert applies only when the producer runs as root; tests run as
        # an ordinary user and use their own directories.
        raise SpoolUnsafe(f"{what} is not root-owned")
    return info


def _open_directory(path, what="the spool directory"):
    try:
        fd = os.open(str(path), _OPEN_DIR_FLAGS)
    except OSError:
        raise SpoolUnsafe(f"{what} cannot be opened") from None
    try:
        _check_directory_fd(fd, what)
    except BaseException:
        os.close(fd)
        raise
    return fd


def platform_name_ok(platform):
    """A platform file name: lowercase letters first, then letters, digits or hyphens."""
    if type(platform) is not str or not (1 <= len(platform) <= 32):
        return False
    if platform[0] not in _PLATFORM_FIRST:
        return False
    return all(ch in _PLATFORM_FIRST or ch in "0123456789-" for ch in platform[1:])


def _read_regular_fd(fd, name):
    """The bytes of one open regular file, closed after; anything else is unsafe."""
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise SpoolUnsafe(f"{name} is not a regular file")
        chunks = []
        offset = 0
        while True:
            chunk = os.pread(fd, 65536, offset)
            if not chunk:
                break
            chunks.append(chunk)
            offset += len(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _plain_name(name):
    """True for a plain printable-ASCII file name with no path parts."""
    if type(name) is not str or not name or "/" in name or name in (".", ".."):
        return False
    return all(0x20 <= ord(char) <= 0x7E for char in name)


class Spool:
    """One open spool directory, held by descriptor; every write goes through it."""

    def __init__(self, root=None):
        self.root = spool_root(root)
        self.fd = _open_directory(self.root)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
        return False

    def _check_target(self, dir_fd, name):
        """Refuse a target name that exists and is not a plain regular file.

        A symbolic link (or directory, or anything else) at the target is refused: the
        producer would otherwise rename over something it has not looked at."""
        try:
            info = os.lstat(name, dir_fd=dir_fd)
        except FileNotFoundError:
            return
        except OSError:
            raise SpoolUnsafe(f"{name} cannot be examined") from None
        if not stat.S_ISREG(info.st_mode):
            raise SpoolUnsafe(f"{name} is not a regular file")

    def _atomic_write(self, dir_fd, name, data):
        """One temp file, 0640, fsynced, renamed over `name`; nothing else is touched."""
        self._check_target(dir_fd, name)
        temp = TEMP_PREFIX + secrets.token_hex(8) + TEMP_SUFFIX
        try:
            fd = os.open(
                temp,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o640,
                dir_fd=dir_fd,
            )
        except OSError:
            raise SpoolWriteFailed(f"{name} could not start its temporary file") from None
        try:
            os.fchmod(fd, 0o640)
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.rename(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except BaseException:
            try:
                os.unlink(temp, dir_fd=dir_fd)
            except OSError:
                pass
            raise SpoolWriteFailed(f"{name} could not be replaced") from None
        try:
            dir_fd_dir = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=dir_fd)
        except OSError:
            return
        try:
            os.fsync(dir_fd_dir)
        finally:
            os.close(dir_fd_dir)

    def write_bytes(self, name, data):
        """The bytes of one spool file, written through the temp-and-rename dance."""
        if not _plain_name(name):
            raise SpoolUnsafe(f"{name!r} is not a plain file name")
        self._atomic_write(self.fd, name, data)

    def write_inventory(self, platform, data):
        """One platform's seat inventory, inside the `server-seat-inventory` directory."""
        if not platform_name_ok(platform):
            raise SpoolUnsafe(f"{platform!r} is not a platform name")
        try:
            os.mkdir(SEAT_INVENTORY_DIR, 0o750, dir_fd=self.fd)
        except FileExistsError:
            pass
        except OSError:
            raise SpoolWriteFailed(f"{SEAT_INVENTORY_DIR} could not be created") from None
        try:
            sub_fd = os.open(SEAT_INVENTORY_DIR, _OPEN_DIR_FLAGS, dir_fd=self.fd)
        except OSError:
            raise SpoolUnsafe(f"{SEAT_INVENTORY_DIR} is not a safe directory") from None
        try:
            _check_directory_fd(sub_fd, f"{SEAT_INVENTORY_DIR}")
            self._atomic_write(sub_fd, platform, data)
        finally:
            os.close(sub_fd)

    def read_bytes(self, name):
        """The bytes of one spool file, or None when absent (a reader, not a producer)."""
        if not _plain_name(name):
            raise SpoolUnsafe(f"{name!r} is not a plain file name")
        try:
            fd = os.open(
                name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=self.fd
            )
        except FileNotFoundError:
            return None
        except OSError:
            raise SpoolUnsafe(f"{name} cannot be read") from None
        return _read_regular_fd(fd, name)

    def read_inventory(self, platform):
        """The bytes of one platform's seat-inventory file, or None when absent.

        The `server-seat-inventory` directory itself is opened `O_NOFOLLOW` and
        fstat-checked like the spool root; the file inside is read by descriptor."""
        if not platform_name_ok(platform):
            raise SpoolUnsafe(f"{platform!r} is not a platform name")
        try:
            sub_fd = os.open(SEAT_INVENTORY_DIR, _OPEN_DIR_FLAGS, dir_fd=self.fd)
        except FileNotFoundError:
            return None
        except OSError:
            raise SpoolUnsafe(f"{SEAT_INVENTORY_DIR} is not a safe directory") from None
        try:
            _check_directory_fd(sub_fd, SEAT_INVENTORY_DIR)
            try:
                fd = os.open(
                    platform,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                    dir_fd=sub_fd,
                )
            except FileNotFoundError:
                return None
            except OSError:
                raise SpoolUnsafe(f"{platform} cannot be read") from None
            return _read_regular_fd(fd, f"{SEAT_INVENTORY_DIR}/{platform}")
        finally:
            os.close(sub_fd)


def tail_rows(data, rows=DEFAULT_TAIL_ROWS):
    """The last `rows` complete lines of a JSONL audit file, each with its line feed.

    A trailing fragment without a line feed is an append that never finished, so it is
    not published; a blank line is not a row and is not published either."""
    if not data:
        return b""
    if rows < 1:
        raise ValueError("rows must be at least 1")
    lines = data.split(b"\n")
    lines.pop()  # the fragment after the last line feed, complete rows never end there
    complete = [line for line in lines if line]
    keep = complete[-rows:]
    return b"".join(line + b"\n" for line in keep)


def _writer(name):
    def produce(spool, reader):
        """Copy one reader's bytes into the spool file `name`."""
        data = reader()
        if type(data) is not bytes:
            raise SpoolWriteFailed(f"{name} reader did not return bytes")
        spool.write_bytes(name, data)

    produce.__name__ = f"produce_{name.replace('-', '_')}"
    produce.__doc__ = f"Write the `{name}` source from an injected reader callable."
    return produce


produce_server_status = _writer(SERVER_STATUS)
produce_resource_status = _writer(RESOURCE_STATUS)
produce_doctor_report = _writer(DOCTOR_REPORT)
produce_fleet_view_lanes = _writer(FLEET_VIEW_LANES)
produce_eavesdropper_status = _writer(EAVESDROPPER_STATUS)
produce_ops_allowlist = _writer(OPS_ALLOWLIST)


def produce_server_ops_audit_tail(spool, reader, rows=DEFAULT_TAIL_ROWS):
    """The last `rows` rows of `ops-audit.jsonl`, as the `server-ops-audit-tail` source."""
    data = reader()
    if type(data) is not bytes:
        raise SpoolWriteFailed(f"{SERVER_OPS_AUDIT_TAIL} reader did not return bytes")
    spool.write_bytes(SERVER_OPS_AUDIT_TAIL, tail_rows(data, rows))


def produce_resource_policy_audit_tail(spool, reader, rows=DEFAULT_TAIL_ROWS):
    """The last `rows` rows of `resource-policy-audit.jsonl`, truncated the same way."""
    data = reader()
    if type(data) is not bytes:
        raise SpoolWriteFailed(f"{RESOURCE_POLICY_AUDIT_TAIL} reader did not return bytes")
    spool.write_bytes(RESOURCE_POLICY_AUDIT_TAIL, tail_rows(data, rows))


def produce_server_seat_inventory(spool, platform, reader):
    """One platform's seat inventory inside the `server-seat-inventory` directory."""
    data = reader()
    if type(data) is not bytes:
        raise SpoolWriteFailed(f"{SEAT_INVENTORY_DIR}/{platform} reader did not return bytes")
    spool.write_inventory(platform, data)


PRODUCERS = {
    SERVER_STATUS: produce_server_status,
    SERVER_OPS_AUDIT_TAIL: produce_server_ops_audit_tail,
    RESOURCE_POLICY_AUDIT_TAIL: produce_resource_policy_audit_tail,
    RESOURCE_STATUS: produce_resource_status,
    DOCTOR_REPORT: produce_doctor_report,
    FLEET_VIEW_LANES: produce_fleet_view_lanes,
    EAVESDROPPER_STATUS: produce_eavesdropper_status,
    OPS_ALLOWLIST: produce_ops_allowlist,
}
