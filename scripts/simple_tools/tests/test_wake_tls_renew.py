"""Offline tests for the wake router's root certificate renewer (AFC-1111).

Everything runs in a temporary folder as the test user:  the folder chain check starts at that
folder, the test user stands in for root, and tailscale, systemctl and `openssl s_client` are
fakes.  The certificate checks run the real openssl on throwaway self-signed certificates for a
reserved name (front.example.test), so no real host name or key is ever involved.
"""

from __future__ import annotations

import grp
import importlib.util
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[1]
RENEWER = SCRIPTS / "simple_tools" / "server" / "wake_tls_renew.py"
FRONT_TEMPLATE = SCRIPTS / "simple_tools" / "server" / "afc-wake-tls.service"
UNIT = SCRIPTS / "systemd" / "afc-wake-tls-renew.service"
TIMER = SCRIPTS / "systemd" / "afc-wake-tls-renew.timer"
NAME = "front.example.test"
OPENSSL = shutil.which("openssl")


def load():
    spec = importlib.util.spec_from_file_location("wake_tls_renew", RENEWER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


R = load()


def make_pair(folder: Path, label: str, name: str = NAME, days: int = 90) -> tuple[bytes, bytes]:
    cert, key = folder / (label + ".crt"), folder / (label + ".key")
    subprocess.run([OPENSSL, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                    "-nodes", "-days", str(days), "-subj", "/CN=" + name,
                    "-addext", "subjectAltName=DNS:" + name, "-keyout", str(key), "-out", str(cert)],
                   check=True, capture_output=True)
    return cert.read_bytes(), key.read_bytes()


@unittest.skipUnless(OPENSSL, "openssl is not installed")
class RenewerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pairs_dir = Path(tempfile.mkdtemp(prefix="tls-renew-pairs-"))
        cls.a = make_pair(cls.pairs_dir, "a")
        cls.b = make_pair(cls.pairs_dir, "b")
        cls.short = make_pair(cls.pairs_dir, "short", days=5)
        cls.other = make_pair(cls.pairs_dir, "other", name="other.example.test")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.pairs_dir, True)

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="tls-renew-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        os.chmod(self.root, 0o755)
        self.etc = self.root / "etc" / "afc-wake-router"
        self.tls = self.etc / "tls"
        self.state = self.root / "var" / "lib" / "afc-wake-tls-renew"
        for folder, mode in ((self.root / "etc", 0o755), (self.etc, 0o755), (self.tls, 0o750),
                             (self.root / "var", 0o755), (self.root / "var" / "lib", 0o755),
                             (self.state, 0o700)):
            folder.mkdir(exist_ok=True)
            os.chmod(folder, mode)
        self.name_file = self.etc / "cert-name"
        self.name_file.write_text("# the front's tailnet name\n%s\n" % NAME)
        os.chmod(self.name_file, 0o600)
        self.issued = self.a      # what `tailscale cert` hands back
        self.served = None        # what the running front serves
        self.active = True
        self.is_active_answer = None  # (exit, output) to override the active/inactive answer
        self.restart_code = 0
        self.serves_new = True    # a restart makes the front serve the installed pair
        self.calls = []
        self.said = []

    # ---------------------------------------------------------------- fakes

    def fake_run(self, argv, stdin=b""):
        self.calls.append(list(argv))
        if argv[0] == R.TAILSCALE and argv[1] == "cert":
            cert_path, key_path = argv[argv.index("--cert-file") + 1], argv[argv.index("--key-file") + 1]
            Path(cert_path).write_bytes(self.issued[0])
            Path(key_path).write_bytes(self.issued[1])
            return 0, b""
        if argv[0] == R.TAILSCALE and argv[1] == "ip":
            return 0, b"192.0.2.10\n"
        if argv[0] == R.SYSTEMCTL:
            self.assertEqual(argv[1:3], ["--user", "--machine=jay@.host"])
            if argv[3] == "is-active":
                if self.is_active_answer is not None:
                    return self.is_active_answer
                return (0, b"active\n") if self.active else (3, b"inactive\n")
            if argv[3] == "try-restart":
                if self.restart_code == 0 and self.serves_new:
                    self.served = (self.tls / "cert.pem").read_bytes()
                return self.restart_code, b""
        if argv[0] == R.OPENSSL and argv[1] == "s_client":
            return 0, b"CONNECTED\n" + (self.served or b"") + b"\nsubject=CN=x\n"
        if argv[0] == R.OPENSSL:
            done = subprocess.run([OPENSSL, *argv[1:]], input=stdin, capture_output=True)
            return done.returncode, done.stdout
        raise AssertionError("unexpected command %r" % argv)

    def renewer(self, **overrides):
        options = dict(etc_dir=str(self.etc), state_dir=str(self.state), owner_uid=os.getuid(),
                       front_gid=os.getgid(), run=self.fake_run, sleep=lambda _s: None,
                       say=self.said.append, chain_root=str(self.root))
        options.update(overrides)
        return R.Renewer(**options)

    def renew(self):
        try:
            return self.renewer().renew()
        except R.Refused as exc:
            self.said.append("refused:  %s" % exc)
            return "refused"

    def restarts(self):
        return [c for c in self.calls if c[0] == R.SYSTEMCTL and c[3] == "try-restart"]

    # ---------------------------------------------------------------- behaviour

    def test_first_run_installs_the_pair_with_exact_modes_and_restarts_once(self):
        self.assertEqual(self.renew(), 0, self.said)
        self.assertEqual((self.tls / "cert.pem").read_bytes(), self.a[0])
        self.assertEqual((self.tls / "key.pem").read_bytes(), self.a[1])
        cert, key = os.stat(self.tls / "cert.pem"), os.stat(self.tls / "key.pem")
        self.assertEqual(cert.st_mode & 0o777, 0o644)
        self.assertEqual(key.st_mode & 0o777, 0o640)
        self.assertEqual((key.st_uid, key.st_gid), (os.getuid(), os.getgid()))
        self.assertEqual(len(self.restarts()), 1)
        self.assertFalse((self.state / "restart-pending").exists())
        self.assertEqual(os.listdir(self.state / "stage"), [], "the staged key is removed")
        self.assertEqual(sorted(os.listdir(self.tls)), ["cert.pem", "key.pem"])

    def test_unchanged_certificate_never_restarts_the_front(self):
        self.assertEqual(self.renew(), 0)
        self.calls.clear()
        self.assertEqual(self.renew(), 0, self.said)
        self.assertEqual(self.restarts(), [])
        self.assertIn("unchanged", " ".join(self.said))

    def test_a_renewed_certificate_is_installed_and_served(self):
        self.assertEqual(self.renew(), 0)
        self.issued = self.b
        self.calls.clear()
        self.assertEqual(self.renew(), 0, self.said)
        self.assertEqual((self.tls / "cert.pem").read_bytes(), self.b[0])
        self.assertEqual(self.served, self.b[0])
        self.assertEqual(len(self.restarts()), 1)

    def test_a_failure_staging_the_certificate_leaves_the_old_pair_whole(self):
        # Both new files are staged before either is renamed, so a failure writing the second
        # never leaves the new key beside the old certificate.
        self.assertEqual(self.renew(), 0)
        self.issued = self.b
        renewer = self.renewer()
        real_stage = renewer.stage_at

        def stage(dir_fd, name, data, mode):
            if name == R.CERT:
                raise OSError("disk full")
            return real_stage(dir_fd, name, data, mode)

        renewer.stage_at = stage
        with self.assertRaises(OSError):
            renewer.renew()
        self.assertEqual((self.tls / "cert.pem").read_bytes(), self.a[0])
        self.assertEqual((self.tls / "key.pem").read_bytes(), self.a[1])
        self.assertEqual(sorted(os.listdir(self.tls)), ["cert.pem", "key.pem"])

    def test_a_failed_restart_is_owed_until_it_succeeds(self):
        self.restart_code = 1
        self.assertEqual(self.renew(), 1)
        self.assertTrue((self.state / "restart-pending").exists())
        # The next run sees an unchanged pair, but still owes the restart.
        self.restart_code = 0
        self.calls.clear()
        self.assertEqual(self.renew(), 0, self.said)
        self.assertEqual(len(self.restarts()), 1)
        self.assertFalse((self.state / "restart-pending").exists())

    def test_a_front_that_keeps_the_old_certificate_fails_the_run(self):
        self.serves_new = False
        self.served = self.b[0]
        self.assertEqual(self.renew(), 1)
        self.assertIn("does not serve the installed certificate", " ".join(self.said))
        self.assertTrue((self.state / "restart-pending").exists())

    def test_a_stopped_front_is_not_started(self):
        self.active = False
        self.assertEqual(self.renew(), 0, self.said)
        self.assertEqual(self.restarts(), [])
        self.assertFalse((self.state / "restart-pending").exists())

    def test_an_unreadable_front_state_keeps_the_restart_owed(self):
        # The --machine route failing, or a unit mid-start, is not proof the front is stopped.
        # A crashed front (`failed`) is down, not deliberately stopped:  owed too.
        for answer in ((1, b""), (0, b"activating\n"), (3, b"activating\n"), (4, b""), (3, b"failed\n")):
            with self.subTest(answer=answer):
                self.setUp()
                self.is_active_answer = answer
                self.assertEqual(self.renew(), 1, self.said)
                self.assertEqual(self.restarts(), [])
                self.assertTrue((self.state / "restart-pending").exists())
                self.assertIn("the restart stays owed", " ".join(self.said))

    def test_a_certificate_close_to_expiry_fails_the_run(self):
        self.issued = self.short
        self.assertEqual(self.renew(), 1)
        self.assertIn("renewal is not keeping up", " ".join(self.said))

    def test_wrong_name_and_foreign_key_are_never_installed(self):
        for issued, words in ((self.other, "does not name the configured host"),
                              ((self.a[0], self.b[1]), "does not belong")):
            with self.subTest(words=words):
                self.issued = issued
                self.said.clear()
                self.assertEqual(self.renew(), "refused")
                self.assertIn(words, " ".join(self.said))
                self.assertFalse((self.tls / "key.pem").exists())
                self.assertEqual(os.listdir(self.state / "stage"), [], "a refused key is not kept")

    def test_a_link_planted_at_the_key_is_replaced_never_followed(self):
        outside = self.root / "outside"
        outside.write_text("untouched\n")
        os.symlink(outside, self.tls / "key.pem")
        self.assertEqual(self.renew(), 0, self.said)
        self.assertEqual(outside.read_text(), "untouched\n")
        self.assertFalse((self.tls / "key.pem").is_symlink())

    def test_leftover_temporary_files_are_removed(self):
        (self.tls / ".key.pem.new-0123abcd").write_bytes(b"half\n")
        self.assertEqual(self.renew(), 0, self.said)
        self.assertEqual(sorted(os.listdir(self.tls)), ["cert.pem", "key.pem"])

    def test_wrong_modes_on_installed_files_are_repaired(self):
        self.assertEqual(self.renew(), 0)
        os.chmod(self.tls / "key.pem", 0o644)
        self.assertEqual(self.renew(), 0, self.said)
        self.assertEqual(os.stat(self.tls / "key.pem").st_mode & 0o777, 0o640)

    def test_unsafe_folders_and_configuration_are_refused(self):
        cases = [
            (lambda: os.chmod(self.tls, 0o770), "must have mode 750"),
            (lambda: os.chmod(self.etc, 0o775), "must not be writable by group or others"),
            (lambda: os.chmod(self.root / "var" / "lib", 0o777), "must not be writable by group or others"),
            (lambda: os.chmod(self.state, 0o755), "must have mode 700"),
            (lambda: os.chmod(self.name_file, 0o666), "nobody else can write"),
            (lambda: self.name_file.write_text("Front Example\n"), "exactly one lower-case DNS name"),
            (lambda: self.name_file.write_text("a.example.test\nb.example.test\n"), "exactly one"),
        ]
        for spoil, words in cases:
            with self.subTest(words=words):
                self.setUp()
                spoil()
                self.assertEqual(self.renew(), "refused")
                self.assertIn(words, " ".join(self.said))
                self.assertFalse([c for c in self.calls if c[:2] == [R.TAILSCALE, "cert"]],
                                 "nothing is fetched before the paths are proven safe")

    def test_a_linked_folder_is_refused(self):
        real = self.root / "real-tls"
        self.tls.rename(real)
        os.symlink(real, self.tls)
        self.assertEqual(self.renew(), "refused")
        self.assertIn("must be a real folder, not a link", " ".join(self.said))

    def test_the_folder_check_never_leaves_its_root(self):
        renewer = self.renewer()
        with self.assertRaises(R.Refused):
            renewer.check_folder_chain("/etc")

    def test_a_missing_group_is_refused_not_a_traceback(self):
        gids = {g.gr_gid for g in grp.getgrall()}
        missing = max(gids) + 12345
        renewer = self.renewer(front_gid=missing)
        with self.assertRaisesRegex(R.Refused, "the front's group does not exist"):
            renewer.renew()

    def test_the_serve_check_fits_the_unit_timeout(self):
        # tailscale cert, then the restart and up to SERVE_ATTEMPTS serve checks (a 1 s pause,
        # `tailscale ip` and `openssl s_client`, each with the quick limit), with room to spare for
        # the local openssl checks, so the job always ends with its own message.
        budget = int(dict(UnitAndTemplateTests.pairs(UNIT))["TimeoutStartSec"])
        serve = R.SERVE_ATTEMPTS * (1 + 2 * R.QUICK_TIMEOUT)
        self.assertLess(2 * R.COMMAND_TIMEOUT + serve, budget)
        self.assertEqual(R.run_command.__defaults__, (b"",))

    def test_run_command_reports_a_hang_as_124_and_a_missing_binary_as_127(self):
        with mock.patch.object(
            R.subprocess, "run", side_effect=subprocess.TimeoutExpired(["x"], 1)
        ):
            self.assertEqual(R.run_command([R.TAILSCALE, "ip", "-4"]), (124, b""))
        with mock.patch.object(R.subprocess, "run", side_effect=FileNotFoundError("gone")):
            self.assertEqual(R.run_command([R.TAILSCALE, "ip", "-4"]), (127, b""))

    def test_a_slow_address_lookup_is_retried_not_fatal(self):
        lookups = []
        real_fake = self.fake_run

        def flaky(argv, stdin=b""):
            if argv[0] == R.TAILSCALE and argv[1] == "ip":
                lookups.append(1)
                if len(lookups) == 1:
                    return 124, b""
            return real_fake(argv, stdin)

        renewer = self.renewer(run=flaky)
        try:
            outcome = renewer.renew()
        except R.Refused as exc:
            self.said.append("refused:  %s" % exc)
            outcome = "refused"
        self.assertEqual(outcome, 0, self.said)
        self.assertGreaterEqual(len(lookups), 2)

    def test_main_refuses_anyone_but_root(self):
        self.assertEqual(R.main([], euid=1000), 2)

    def test_messages_never_name_the_host(self):
        self.issued = self.b
        self.renew()
        self.restart_code = 1
        self.issued = self.a
        self.renew()
        for line in self.said:
            self.assertNotIn(NAME, line)
            self.assertNotIn("192.0.2.10", line)
            self.assertNotIn("PRIVATE KEY", line)


class UnitAndTemplateTests(unittest.TestCase):
    """The root unit stays narrow, and the front reads the folder the renewer writes."""

    @staticmethod
    def pairs(path: Path) -> list[tuple[str, str]]:
        out = []
        for raw in path.read_text().splitlines():
            line = raw.strip()
            if line and not line.startswith(("#", "[")) and "=" in line:
                key, _, value = line.partition("=")
                out.append((key.strip(), value.strip()))
        return out

    def test_the_front_reads_the_renewed_files(self):
        front = FRONT_TEMPLATE.read_text()
        tls = os.path.join(R.ETC_DIR, R.TLS_SUBDIR)
        self.assertIn("cert=%s,key=%s," % (os.path.join(tls, R.CERT), os.path.join(tls, R.KEY)), front)
        self.assertIn("OPENSSL-LISTEN:@FRONT_PORT@", front)
        self.assertEqual(R.FRONT_UNIT, FRONT_TEMPLATE.name)

    def test_root_unit_runs_only_root_owned_paths(self):
        pairs = self.pairs(UNIT)
        keys = [key for key, _ in pairs]
        self.assertNotIn("User", keys, "a root unit:  the job writes root-owned files")
        starts = [value for key, value in pairs if key == "ExecStart"]
        self.assertEqual(starts, ["/usr/bin/python3 -I /usr/local/libexec/afc-wake-tls-renew.py"])
        for key, value in pairs:
            for word in value.split():
                self.assertFalse(word.startswith(("/home", "/mnt", "/tmp", "~")), (key, value))
                self.assertNotIn("%h", word)
        asserted = [value for key, value in pairs if key == "AssertPathExists"]
        self.assertEqual(asserted, ["/usr/local/libexec/afc-wake-tls-renew.py",
                                    os.path.join(R.ETC_DIR, R.NAME_FILE)])
        self.assertEqual([value for key, value in pairs if key == "ReadWritePaths"],
                         [os.path.join(R.ETC_DIR, R.TLS_SUBDIR)])
        self.assertEqual([value for key, value in pairs if key == "StateDirectory"],
                         [os.path.basename(R.STATE_DIR)])
        for key in ("NoNewPrivileges", "PrivateTmp"):
            self.assertIn((key, "yes"), pairs)
        self.assertIn(("ProtectSystem", "strict"), pairs)
        self.assertIn(("UMask", "0077"), pairs)

    def test_unit_names_never_match_the_installers_root_unit_refusal(self):
        # install-wake-router.sh refuses while any /etc/systemd/system/*wake-router* exists.
        for path in (UNIT, TIMER):
            self.assertNotIn("wake-router", path.name)
        self.assertIn('glob("*wake-router*")',
                      (SCRIPTS / "simple_tools" / "server" / "install-wake-router.sh").read_text())

    def test_renewer_uses_only_system_binaries(self):
        for binary in (R.TAILSCALE, R.OPENSSL, R.SYSTEMCTL):
            self.assertTrue(binary.startswith("/usr/bin/"), binary)
        # The unit runs it as `/usr/bin/python3 -I FILE`, so no shebang or PATH is involved.
        self.assertTrue(RENEWER.read_text().startswith('"""'))


if __name__ == "__main__":
    unittest.main()
