"""Renew the wake router's tailnet TLS certificate (AFC-1111):  a narrow root job.

The TLS front (afc-wake-tls.service, socat as the jay user) serves a Tailscale certificate, and
`tailscale cert` refuses the jay account because the Tailscale daemon has no operator user.  The
owner asked for keys and certificates to renew by deterministic code, and giving jay the whole
tailnet client (`tailscale set --operator=jay`) is far wider than this job needs.  So one root
timer (scripts/systemd/afc-wake-tls-renew.{service,timer}) runs this file once a day.  It:

  1. reads the certificate's DNS name from /etc/afc-wake-router/cert-name.  The name lives only
     in that root-owned file on the server, never in the repo;
  2. runs `/usr/bin/tailscale cert` into its own root-only staging folder,
     /var/lib/afc-wake-tls-renew/stage.  Tailscale hands back its cached certificate until the
     certificate is due, and renews it itself when it is;
  3. checks the staged pair:  the certificate parses, names the configured host, is valid now,
     and the key belongs to it;
  4. compares the pair with the installed one in /etc/afc-wake-router/tls.  Only a difference
     is written, each file to a new temporary name in that folder and then renamed over the old
     one, so the front never reads half a file.  The folder is root:jay 0750, the certificate
     root:jay 0644 and the key root:jay 0640:  the front's user can read both, nobody else can
     read the key, and jay cannot replace or redirect anything in it;
  5. restarts the front only when the pair changed (or a restart is still owed from a failed
     run), with `systemctl --user --machine=jay@.host try-restart afc-wake-tls.service`, then
     connects to the front and checks that it serves the new certificate.  socat loads its
     certificate once at startup (measured December 25, 2026 with socat 1.8.1.1:  a swapped file
     is not served until the process restarts), so the restart is how the front picks it up.

Security rules this file keeps (all checked at run time, not assumed):
  - root runs only system binaries (/usr/bin/tailscale, /usr/bin/openssl, /usr/bin/systemctl)
    and this file, which the install copies to a root-owned path outside any folder jay can
    write;
  - every folder on the path to what it reads or writes is a real folder (never a link), owned
    by root and writable by nobody else, so jay cannot swap a link in under it;  files are
    opened relative to a checked folder descriptor with O_NOFOLLOW, new files with O_EXCL;
  - the key is never printed, logged or read into anything but the file copy and openssl;  the
    host name and tailnet address are not printed either.

Exit 0:  the installed certificate is current and, when it changed, the front serves it.
Exit 1:  something failed, a safety check refused, or the certificate is close to expiry;
`systemctl --failed` shows it.
Exit 2:  this was not run as root.
"""

from __future__ import annotations

import calendar
import errno
import grp
import os
import pwd
import re
import stat
import subprocess
import sys
import time

ETC_DIR = "/etc/afc-wake-router"
NAME_FILE = "cert-name"
TLS_SUBDIR = "tls"
STATE_DIR = "/var/lib/afc-wake-tls-renew"
STAGE_SUBDIR = "stage"
PENDING = "restart-pending"
CERT = "cert.pem"
KEY = "key.pem"
CERT_MODE = 0o644
KEY_MODE = 0o640
TLS_DIR_MODE = 0o750
FRONT_USER = "jay"
FRONT_UNIT = "afc-wake-tls.service"
FRONT_PORT = 8795
TAILSCALE = "/usr/bin/tailscale"
OPENSSL = "/usr/bin/openssl"
SYSTEMCTL = "/usr/bin/systemctl"
# Alarm when the installed certificate has less than this left after a run:  Tailscale renews at
# about a third of the lifetime left, so a healthy daily run never gets near it.
WARN_SECONDS = 14 * 24 * 3600
SERVE_ATTEMPTS = 10
# systemctl is-active's answers for a unit that is not running:  exit 3 (not active) or 4 (no such
# unit) with one of these words.  Anything else is not proof that the front is stopped.
# Only a deliberately stopped front counts:  a `failed` (crashed) front is down, so the restart
# stays owed and the run fails rather than reporting success with the door closed.
STOPPED_STATES = frozenset({"inactive"})
STOPPED_CODES = frozenset({3, 4})
# Worst case:  tailscale cert (120) + openssl checks + SERVE_ATTEMPTS x (1 + 2 x 10) = about 340
# seconds, inside the unit's TimeoutStartSec=600.
COMMAND_TIMEOUT = 120
QUICK_TIMEOUT = 10
CHILD_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
HOST_NAME = re.compile(r"%s(?:\.%s)+" % (LABEL, LABEL))
TEMP_NAME = re.compile(r"\.(?:cert|key)\.pem\.new-[0-9a-f]{8}")


class Refused(Exception):
    """A check failed;  the message never holds the key, the host name or an address."""


def run_command(argv, stdin=b""):
    """Run a system binary with a fixed environment;  (exit code, stdout bytes).  The serve check's
    commands get a short limit, so the whole run stays well inside the unit's TimeoutStartSec and
    always ends with its own message.  A hang returns 124 and a missing or unexecutable binary
    127, so the two are never confused in the journal."""
    limit = QUICK_TIMEOUT if argv[1:2] in (["s_client"], ["ip"]) else COMMAND_TIMEOUT
    try:
        done = subprocess.run(
            argv, input=stdin, capture_output=True, env=CHILD_ENV, timeout=limit, check=False
        )
    except subprocess.TimeoutExpired:
        return 124, b""
    except OSError:
        return 127, b""
    except subprocess.SubprocessError:
        return 1, b""
    return done.returncode, done.stdout


class Renewer:
    """Every path, owner and command is injectable, so the tests run in a temporary folder as an
    ordinary user;  main() builds the production one."""

    def __init__(
        self,
        etc_dir=ETC_DIR,
        state_dir=STATE_DIR,
        owner_uid=0,
        front_gid=None,
        run=run_command,
        sleep=time.sleep,
        now=time.time,
        say=None,
        chain_root=os.sep,
    ):
        self.chain_root = os.path.normpath(chain_root)
        self.etc_dir = etc_dir
        self.tls_dir = os.path.join(etc_dir, TLS_SUBDIR)
        self.state_dir = state_dir
        self.stage_dir = os.path.join(state_dir, STAGE_SUBDIR)
        self.owner_uid = owner_uid
        self.front_gid = front_gid
        self.run = run
        self.sleep = sleep
        self.now = now
        self.say = say or (lambda text: print("afc-wake-tls-renew: " + text, flush=True))

    # ---------------------------------------------------------------- path safety

    def check_folder_chain(self, path):
        """Every folder from the chain root (/ in production) down to path:  a real folder,
        owned by the owner (root), with no group or other write.  A link anywhere in the chain
        is refused, so nobody but root can swap a folder or a link in under the job."""
        path = os.path.normpath(path)
        if not os.path.isabs(path) or not (
            path == self.chain_root or path.startswith(self.chain_root.rstrip(os.sep) + os.sep)
        ):
            raise Refused("%s is outside %s" % (path, self.chain_root))
        current = self.chain_root
        rest = os.path.relpath(path, self.chain_root)
        parts = [] if rest == "." else rest.split(os.sep)
        for index in range(len(parts) + 1):
            if index:
                current = os.path.join(current, parts[index - 1])
            info = os.lstat(current)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise Refused("%s must be a real folder, not a link" % current)
            if info.st_uid != self.owner_uid:
                raise Refused("%s must be owned by root" % current)
            if info.st_mode & 0o022:
                raise Refused("%s must not be writable by group or others" % current)

    def open_folder(self, path, mode, gid=None):
        """Open a checked folder:  (descriptor).  Its exact mode, owner and group are verified on
        the open descriptor, so what is checked is what is written into."""
        self.check_folder_chain(os.path.dirname(path))
        try:
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as exc:
            raise Refused("%s must be a real folder, not a link (%s)" % (path, exc.strerror))
        info = os.fstat(fd)
        problem = None
        if info.st_uid != self.owner_uid:
            problem = "%s must be owned by root" % path
        elif stat.S_IMODE(info.st_mode) != mode:
            problem = "%s must have mode %o" % (path, mode)
        elif gid is not None and info.st_gid != gid:
            problem = "%s must belong to the front's group" % path
        if problem:
            os.close(fd)
            raise Refused(problem)
        return fd

    def read_name(self):
        self.check_folder_chain(self.etc_dir)
        try:
            fd = os.open(os.path.join(self.etc_dir, NAME_FILE), os.O_RDONLY | os.O_NOFOLLOW)
        except OSError as exc:
            raise Refused("cannot open %s/%s (%s)" % (self.etc_dir, NAME_FILE, exc.strerror))
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != self.owner_uid
                or info.st_mode & 0o022
            ):
                raise Refused(
                    "%s/%s must be a regular root-owned file nobody else can write"
                    % (self.etc_dir, NAME_FILE)
                )
            text = os.read(fd, 1024).decode("ascii", "replace")
        finally:
            os.close(fd)
        lines = [
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        if len(lines) != 1 or len(lines[0]) > 253 or not HOST_NAME.fullmatch(lines[0]):
            raise Refused(
                "%s/%s must hold exactly one lower-case DNS name" % (self.etc_dir, NAME_FILE)
            )
        return lines[0]

    @staticmethod
    def read_at(dir_fd, name):
        """The bytes of a regular file in a checked folder, or None when it is absent or is not
        a regular file (a link is never followed:  it is replaced like a missing file)."""
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                return None
            raise
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            chunks = []
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    return b"".join(chunks)
                chunks.append(chunk)
        finally:
            os.close(fd)

    def write_pair_at(self, dir_fd, key, cert):
        """Stage both new files first, then rename both, key then cert:  nothing moves until
        both are written and flushed, so a failure while writing leaves the old pair whole, and
        only the gap between two renames can split the pair."""
        staged = []
        try:
            for name, data, mode in ((KEY, key, KEY_MODE), (CERT, cert, CERT_MODE)):
                staged.append((self.stage_at(dir_fd, name, data, mode), name))
        except BaseException:
            # Try every staged file, and let the staging failure be the error that is reported;
            # a temporary this misses is removed by the next run's sweep (TEMP_NAME).
            for temp, _ in staged:
                try:
                    os.unlink(temp, dir_fd=dir_fd)
                except OSError:
                    pass
            raise
        for temp, name in staged:
            os.replace(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)

    def stage_at(self, dir_fd, name, data, mode):
        """Write a new file under a fresh name, set owner, group and mode on the descriptor and
        flush it.  Returns the fresh name;  the caller renames it over name, so readers see the
        old file or the new, never half."""
        temp = ".%s.new-%s" % (name, os.urandom(4).hex())
        fd = os.open(
            temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd
        )
        try:
            os.fchown(fd, self.owner_uid, self.front_gid)
            os.fchmod(fd, mode)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            try:
                os.unlink(temp, dir_fd=dir_fd)
            except OSError:
                pass
            raise
        os.close(fd)
        return temp

    # ---------------------------------------------------------------- openssl checks

    def openssl(self, args, stdin):
        code, out = self.run([OPENSSL, *args], stdin)
        return out.decode("ascii", "replace").strip() if code == 0 else None

    def fingerprint(self, cert):
        out = self.openssl(["x509", "-noout", "-fingerprint", "-sha256"], cert)
        if not out or "=" not in out:
            raise Refused("a certificate does not parse")
        return out.split("=", 1)[1].strip()

    def seconds_left(self, cert):
        out = self.openssl(["x509", "-noout", "-enddate"], cert)
        if not out or not out.startswith("notAfter="):
            raise Refused("a certificate has no end date")
        moment = time.strptime(" ".join(out[len("notAfter=") :].split()), "%b %d %H:%M:%S %Y %Z")
        return calendar.timegm(moment) - self.now()

    def check_pair(self, name, cert, key_path):
        """The staged pair:  parses, names the host, valid now, and the key is the cert's."""
        self.fingerprint(cert)
        if self.openssl(["x509", "-noout", "-checkend", "0"], cert) is None:
            raise Refused("the staged certificate has expired")
        # openssl answers "Hostname <name> does match certificate" or "does NOT match", exit 0
        # either way.
        matched = self.openssl(["x509", "-noout", "-checkhost", name], cert)
        if not matched or not matched.endswith("does match certificate"):
            raise Refused("the staged certificate does not name the configured host")
        cert_key = self.openssl(["x509", "-noout", "-pubkey"], cert)
        # openssl reads the key itself from the root-only staging file;  only its public half
        # comes back.
        key_pub = self.openssl(["pkey", "-pubout", "-in", key_path], b"")
        if not cert_key or not key_pub or cert_key != key_pub:
            raise Refused("the staged key does not belong to the staged certificate")

    # ---------------------------------------------------------------- the front

    def systemctl_user(self, *args):
        return self.run([SYSTEMCTL, "--user", "--machine=%s@.host" % FRONT_USER, *args], b"")

    def served_fingerprint(self, name):
        code, out = self.run([TAILSCALE, "ip", "-4"], b"")
        address = out.decode("ascii", "replace").split()[0] if code == 0 and out.split() else ""
        if not re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", address):
            # A slow or failed address lookup is one failed serve attempt, like an s_client
            # failure below:  the caller retries it, and only a front that never serves the
            # installed certificate fails the run.
            return None
        code, out = self.run(
            [OPENSSL, "s_client", "-connect", "%s:%d" % (address, FRONT_PORT), "-servername", name],
            b"",
        )
        text = out.decode("ascii", "replace")
        begin, end = "-----BEGIN CERTIFICATE-----", "-----END CERTIFICATE-----"
        if begin not in text or end not in text:
            return None
        pem = text[text.index(begin) : text.index(end) + len(end)] + "\n"
        return self.fingerprint(pem.encode("ascii"))

    def restart_front(self, name, want):
        """try-restart (a stopped front stays stopped and reads the new files when it starts),
        then check what the running front serves."""
        code, out = self.systemctl_user("is-active", FRONT_UNIT)
        state = out.decode("ascii", "replace").strip()
        if code in STOPPED_CODES and state in STOPPED_STATES:
            # systemctl's own answer for a stopped unit, the installer's rule (confirmed_stopped).
            self.say("the front is not running;  it reads the new certificate when it starts")
            return True
        if code != 0 or state != "active":
            # Anything else, the --machine route failing included, is not proof of either:  the
            # restart stays owed and the run fails, so a swapped certificate is never left unserved.
            self.say(
                "the front is not running cleanly or its state cannot be read (exit %d, %r);  "
                "the restart stays owed" % (code, state[:20])
            )
            return False
        code, _ = self.systemctl_user("try-restart", FRONT_UNIT)
        if code != 0:
            self.say("systemctl --user try-restart %s failed (exit %d)" % (FRONT_UNIT, code))
            return False
        for _ in range(SERVE_ATTEMPTS):
            self.sleep(1)
            served = self.served_fingerprint(name)
            if served == want:
                self.say(
                    "restarted the front;  it serves the new certificate (sha256 %s...)" % want[:17]
                )
                return True
        self.say("restarted the front, but it does not serve the installed certificate")
        return False

    # ---------------------------------------------------------------- one run

    def renew(self):
        name = self.read_name()
        try:
            front_gid = (
                pwd.getpwnam(FRONT_USER).pw_gid if self.front_gid is None else self.front_gid
            )
        except KeyError:
            raise Refused("the front's user does not exist")
        self.front_gid = front_gid
        try:
            grp.getgrgid(front_gid)
        except KeyError:
            raise Refused("the front's group does not exist")
        tls_fd = self.open_folder(self.tls_dir, TLS_DIR_MODE, gid=front_gid)
        state_fd = self.open_folder(self.state_dir, 0o700)
        try:
            return self.renew_in(name, tls_fd, state_fd)
        finally:
            os.close(tls_fd)
            os.close(state_fd)

    def renew_in(self, name, tls_fd, state_fd):
        try:
            os.mkdir(STAGE_SUBDIR, 0o700, dir_fd=state_fd)
        except FileExistsError:
            pass
        stage_fd = self.open_folder(self.stage_dir, 0o700)
        try:
            for leftover in os.listdir(stage_fd):
                os.unlink(leftover, dir_fd=stage_fd)
            stage_cert = os.path.join(self.stage_dir, CERT)
            stage_key = os.path.join(self.stage_dir, KEY)
            code, _ = self.run(
                [TAILSCALE, "cert", "--cert-file", stage_cert, "--key-file", stage_key, name], b""
            )
            if code != 0:
                raise Refused("tailscale cert failed (exit %d)" % code)
            new_cert = self.read_at(stage_fd, CERT)
            new_key = self.read_at(stage_fd, KEY)
            if not new_cert or not new_key:
                raise Refused("tailscale cert wrote no certificate or no key")
            self.check_pair(name, new_cert, stage_key)
            for leftover in os.listdir(tls_fd):
                if TEMP_NAME.fullmatch(leftover):  # from a run that died mid-write
                    os.unlink(leftover, dir_fd=tls_fd)
            old_cert = self.read_at(tls_fd, CERT)
            old_key = self.read_at(tls_fd, KEY)
            pending = self.read_at(state_fd, PENDING) is not None
            changed = (new_cert, new_key) != (old_cert, old_key) or not (
                self.metadata_ok(tls_fd, CERT, CERT_MODE)
                and self.metadata_ok(tls_fd, KEY, KEY_MODE)
            )
            want = self.fingerprint(new_cert)
            if changed:
                # Owe the restart before the files move, so a run that dies after the swap still
                # restarts the front next time.
                self.write_marker(state_fd)
                self.write_pair_at(tls_fd, new_key, new_cert)
                os.fsync(tls_fd)
                self.say("installed a new certificate (sha256 %s...)" % want[:17])
                pending = True
            else:
                self.say("the certificate is unchanged (sha256 %s...)" % want[:17])
        finally:
            # The staged key never outlives the run, whether it was installed or refused.
            try:
                for leftover in os.listdir(stage_fd):
                    os.unlink(leftover, dir_fd=stage_fd)
            finally:
                os.close(stage_fd)
        ok = True
        if pending:
            ok = self.restart_front(name, want)
            if ok:
                os.unlink(PENDING, dir_fd=state_fd)
        left = self.seconds_left(new_cert)
        days = int(left // 86400)
        if left < WARN_SECONDS:
            self.say("the certificate expires in %d days;  renewal is not keeping up" % days)
            return 1
        self.say("the certificate is valid for %d more days" % days)
        return 0 if ok else 1

    def metadata_ok(self, dir_fd, name, mode):
        """The installed file is a regular file with the owner, group and mode this job sets."""
        try:
            info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        return (
            stat.S_ISREG(info.st_mode)
            and info.st_uid == self.owner_uid
            and info.st_gid == self.front_gid
            and stat.S_IMODE(info.st_mode) == mode
        )

    @staticmethod
    def write_marker(state_fd):
        fd = os.open(PENDING, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=state_fd)
        os.close(fd)


def main(argv=None, euid=None):
    euid = os.geteuid() if euid is None else euid
    if euid != 0:
        print("afc-wake-tls-renew: run as root by afc-wake-tls-renew.service", file=sys.stderr)
        return 2
    os.umask(0o077)
    renewer = Renewer()
    try:
        return renewer.renew()
    except Refused as exc:
        renewer.say("refused:  %s" % exc)
        return 1
    except OSError as exc:
        renewer.say("failed:  %s (%s)" % (type(exc).__name__, exc.strerror))
        return 1


if __name__ == "__main__":
    sys.exit(main())
