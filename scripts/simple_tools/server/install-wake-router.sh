#!/usr/bin/env bash
# Install the one wake router and its TLS front as systemd --user units (OPS-1048, AFC-694).
#
#   bash scripts/simple_tools/server/install-wake-router.sh --dry-run --tailnet-addr 100.x.y.z
#   bash scripts/simple_tools/server/install-wake-router.sh --tailnet-addr 100.x.y.z
#   bash scripts/simple_tools/server/install-wake-router.sh --start
#   bash scripts/simple_tools/server/install-wake-router.sh --uninstall
#
# Run it on the server as the jay user.  It refuses to run as root and never uses sudo:  the
# router serves every seat from one process (afc-wake-router.service, loopback 127.0.0.1:8794),
# and its TLS front (afc-wake-tls.service, socat on the tailnet address, port 8795) is the
# router's only door from the tailnet.
#
# What it does.  It checks everything first and changes nothing until every check passes;  a
# real run that finds a problem lists them all and stops.  Then it:
#   1. fetches origin/main through the installed seat's simple-git in the checkout this script
#      came from (or --repo) and installs a clean
#      `git archive` of origin/main's scripts/ into ~/.local/share/afc-wake-router/releases/<sha>,
#      with ~/.local/share/afc-wake-router/current pointing at it.  Nothing is imported or run from
#      a working checkout;  the knob check below runs the archive's code.  The router's ExecStart
#      names its release folder, so its running process shows which release it uses:  a release
#      is removed only when it is neither the newest nor the one that process runs from, and
#      never when this script did not create it or when a unit names it;
#   2. writes ~/.config/systemd/user/afc-wake-router.service and afc-wake-tls.service from the
#      archive's templates, with the router's ExecStart pointing at the installed release.  A unit
#      already there that this script did not write is never overwritten;
#   3. moves the staged token (~/.config/infisical-staging/afc-wake-router.env, or --staged) into
#      ~/.config/afc-wake-router/env, mode 0600.  That file may hold only
#      FLEET_KNOBS_INFISICAL_TOKEN (the read-only token afc-wake-router-ro, scoped prod:/wake-router),
#      comments and blank lines;  an "export " prefix or any other name is refused;
#   4. runs `systemctl --user daemon-reload` and enables both units.
# The front serves the certificate and key the root timer afc-wake-tls-renew (AFC-1111) keeps in
# /etc/afc-wake-router/tls;  this script never writes them.  It refuses until that folder is a
# real folder owned by root, group this user's primary group, mode 0750, holding a certificate
# 0644 and a key 0640, both of them regular files this user can read.
# It checks that lingering is on for the user, that no root unit named *wake-router* is left in
# /etc/systemd/system, and that /wake-router holds WAKE_ROUTER_DELIVERY_ENABLED, WAKE_ROUTER_KEY
# and WAKE_ROUTER_MAC_SSH (which must be mac-wake), by name through fleet_knobs:  presence only, no
# value is ever printed.
#
# Options:
#   --dry-run          check and print the plan, change nothing (any user;  exit 3 when a real
#                      run would refuse, listing every reason)
#   --start            also start both units, or restart a unit that is running stale code.
#                      Refused while delivery is armed (WAKE_ROUTER_DELIVERY_ENABLED true)
#   --replace-running-program   allow --start to replace a running router process that is not
#                      this installer's own release entry point (another seat's qualification
#                      launcher, say).  The
#                      process is named and the refusal is explicit;  without this the install
#                      refuses rather than swap the running program silently
#   --uninstall        stop, disable and remove exactly what this script installed, and move the
#                      token back to the staging file
#   --controlled-upgrade   with --start and the installed token and certificate:  replace the running
#                      router, starting the new release quiesced until its health is checked.  A failure
#                      after the verified stop and before activation, with custody unchanged, starts
#                      the old service again and says whether it is healthy;  a failure before any stop
#                      changes nothing;  any other failure starts nothing and needs a person.  The exit is
#                      nonzero either way.  Once a failure after a stop is being handled, SIGHUP and
#                      SIGTERM are ignored until the outcome is said.  See docs/operator-wake-canary.md.
#   --tailnet-addr A   the server's tailnet IPv4 address (Tailscale's CGNAT /10);  default: `tailscale ip -4`
#   --tls-cert F, --tls-key F   retired (refused):  the root timer renews the certificate
#   --staged F         the staged token file (default ~/.config/infisical-staging/afc-wake-router.env)
#   --repo DIR         the git checkout to read origin/main from (default: the one holding this file)
#   --expected-sha SHA refuse before archiving if fetched origin/main differs from this full commit ID
#   --bind A, --port N, --front-port N   defaults 127.0.0.1, 8794, 8795.  The router binds
#                      loopback only;  ports are plain decimal, 1025-65535, never 8793
#
# Offline tests set WAKE_ROUTER_TEST_ROOT:  home and /etc move under it and its bin/ comes first
# on PATH.  It is ignored when the caller is root.
set -euo pipefail

for arg in "$@"; do
  if [[ "$arg" == "-h" || "$arg" == "--help" ]]; then
    awk 'NR == 1 { next } /^#/ { sub(/^# ?/, ""); print; next } { exit }' "$0"
    exit 0
  fi
done

HERE="$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$(command -v python3 || true)"
[[ -n "$PYTHON" ]] || { echo "install-wake-router: python3 is missing" >&2; exit 1; }
export WAKE_ROUTER_INSTALLER_HERE="$HERE"
exec "$PYTHON" -I - "$@" <<'PY'
import argparse
import hashlib
import io
import ipaddress
import json
import os
import pwd
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

NAME = "install-wake-router"
ROUTER_UNIT = "afc-wake-router.service"
FRONT_UNIT = "afc-wake-tls.service"
UNITS = (ROUTER_UNIT, FRONT_UNIT)
MARKER = "# Installed by install-wake-router.sh"
TEMPLATE_DIR = "scripts/simple_tools/server"
TEMPLATE_EXEC = "%h/.local/share/fleet-cli/current/scripts/simple-chat"
INSTALLED_EXEC = "%h/.local/share/afc-wake-router/releases/{sha}/scripts/simple-chat"
# systemctl is-active's own answers for a unit that is not running:  exit 3 (not active) or 4 (no
# such unit), with exactly one of these words.  Anything else, an empty answer included, is not
# proof that the unit stopped.
STOPPED_STATES = frozenset({"inactive", "failed"})
STOPPED_CODES = frozenset({3, 4})
# Longer than the router's TimeoutStopSec (1030), so a slow clean stop is waited for, not cut off.
SYSTEMCTL_TIMEOUT = 1100
TEMPLATE_BIND = "--bind 127.0.0.1 --port 8794"
TEMPLATE_ENV = "EnvironmentFile=-%h/.config/afc-wake-router/env"
KNOBS_BINDING_NAME = "FLEET_KNOBS_INFISICAL_TOKEN"
STAGED_NAME = "afc-wake-router.env"
REQUIRED = ("WAKE_ROUTER_DELIVERY_ENABLED", "WAKE_ROUTER_KEY", "WAKE_ROUTER_MAC_SSH")
REPORTED = (
    "WAKE_ROUTER_DELIVERY_SEATS",
    "SIMPLE_TOOLS_OPERATOR_REGISTRY_URL",
    "SIMPLE_TOOLS_OPERATOR_REGISTRY_KEY",
)
MAC_SSH = "mac-wake"
RESERVED_PORTS = frozenset({8791, 8793})  # in use by other services;  8793 is zc-wake-tls.service
LOOPBACK_ALLOWED = frozenset({"127.0.0.1"})
TAILNET = ipaddress.ip_network((0x64400000, 10))  # Tailscale's CGNAT range, the /10 at 100.64
PORT_RE = re.compile(r"[1-9][0-9]{3,4}")
TEST_ROOT_ENV = "WAKE_ROUTER_TEST_ROOT"
# Relative to /etc:  the folder the root timer afc-wake-tls-renew renews and the front reads.
SYSTEM_TLS_DIR = "afc-wake-router/tls"
# The copy older installs made in the home;  --uninstall still removes it.
LEGACY_TLS_DIR = ".local/state/afc-wake-router/tls"
SEAT_DECLARATIONS = ("AGENT_LAUNCHER", "AGENT_LAUNCH_SEAT", "AGENT_SEAT", "AGENT_TAG")
AFC_ORIGINS = ("https://github.com/Simple-With-Us/AI-Fleet-Coordinator",
               "git@github.com:Simple-With-Us/AI-Fleet-Coordinator")
MAIN_REFSPEC = "refs/heads/main:refs/remotes/origin/main"
RELEASE_SHA = re.compile(r"[0-9a-f]{40}")

# Runs in a child Python with the archive's scripts/ first on sys.path.  The token comes in on
# stdin and goes only into this process's environment, the way fleet_knobs reads it.  It prints
# names, booleans and reason tokens:  never a value.
KNOB_CHECK = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])
os.environ["FLEET_KNOBS_INFISICAL_TOKEN"] = sys.stdin.readline().strip()
from fleet_knobs import knobs
from fleet_knobs.registry import BY_NAME
from simple_tools import wake_settings
knobs.refresh()  # a deliberate read:  a running router's failed reads must not skip it (AFC-1107)
wake_settings.preflight()  # a failed or rate-limited read is tried again, as at router start (AFC-1129)
out = {"names": {}, "armed": None, "mac_ssh": "missing", "folder": "/wake-router"}
for name in json.loads(sys.argv[2]):
    spec = BY_NAME.get(name)
    if spec is None:
        out["names"][name] = {"present": False, "reason": "not-registered"}
        continue
    if spec.folder != "/wake-router":
        out["names"][name] = {"present": False, "reason": "wrong-folder"}
        continue
    try:
        knob = knobs.resolve(name)
    except knobs.SecretUnavailable as exc:
        out["names"][name] = {"present": False, "reason": str(getattr(exc, "reason", "unavailable"))}
        continue
    except Exception as exc:
        out["names"][name] = {"present": False, "reason": "error-" + type(exc).__name__}
        continue
    present = knob.source == "infisical"
    out["names"][name] = {"present": present, "reason": "" if present else str(knob.reason or "unset")}
    if name == "WAKE_ROUTER_DELIVERY_ENABLED" and present:
        out["armed"] = knob.value is True
    if name == "WAKE_ROUTER_MAC_SSH" and present:
        out["mac_ssh"] = "ok" if knob.value == "mac-wake" else "other"
    knob = None
out["fetch"] = knobs.folder_status("/wake-router").get("fetch", "not-attempted")
print(json.dumps(out))
"""


def say(message):
    print("%s: %s" % (NAME, message))


def say_now(message):
    """`say`, flushed at once, for a failed upgrade:  a report that cannot be written, as after a dropped
    remote session, must not stop the restore."""
    try:
        say(message)
        sys.stdout.flush()
    except (OSError, ValueError):
        pass


def refusal_words(exc):
    """An UpgradeRefused says why in fixed words and seat tags;  any other error may quote a value,
    so only its type is said."""
    name = type(exc).__name__
    return "%s (%s)" % (name, exc) if name == "UpgradeRefused" else name


class Plan:
    """Every refusal is collected first, so a dry run lists them all and a real run changes
    nothing unless there are none."""

    def __init__(self, dry):
        self.dry = dry
        self.refusals = []

    def refuse(self, message):
        self.refusals.append(message)
        say(("a real run would refuse: " if self.dry else "refused: ") + message)


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="install-wake-router.sh", add_help=False)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--start", action="store_true")
    parser.add_argument("--controlled-upgrade", action="store_true")
    parser.add_argument("--replace-running-program", action="store_true")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--tailnet-addr", default="")
    parser.add_argument("--tls-cert", default="")
    parser.add_argument("--tls-key", default="")
    parser.add_argument("--staged", default="")
    parser.add_argument("--repo", default="")
    parser.add_argument("--expected-sha")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", default="8794")
    parser.add_argument("--front-port", default="8795")
    try:
        return parser.parse_args(argv)
    except SystemExit as exc:
        raise SystemExit(2 if exc.code else 0)


def check_port(text, label):
    """A plain decimal port above 1024:  no sign, no leading zero, no hex, octal or spaces."""
    if not isinstance(text, str) or not PORT_RE.fullmatch(text):
        return None, "%s must be a plain decimal port (no leading zero), got %r" % (label, text)
    port = int(text, 10)
    if not 1025 <= port <= 65535:
        return None, "%s must be between 1025 and 65535" % label
    if port in RESERVED_PORTS:
        return None, "%s %d is reserved for another service (8793 is zc-wake-tls.service)" % (label, port)
    return port, ""


def check_bind(text):
    """The router's bind address must be on the loopback allowlist, written canonically."""
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return "--bind %r is not an IP address" % text
    if str(address) != text or text not in LOOPBACK_ALLOWED:
        return "--bind must be one of %s (the router is loopback only;  the front serves the tailnet)" % (
            ", ".join(sorted(LOOPBACK_ALLOWED)))
    return ""


def check_tailnet(text):
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return "the tailnet address %r is not an IPv4 address" % text
    if address.version != 4 or str(address) != text or address not in TAILNET:
        return "the tailnet address must be a canonical IPv4 address in %s" % TAILNET
    return ""


def check_system_tls(etc, test_root, gid):
    """[problem] for the renewal job's TLS folder, which the front's template names
    (/etc/afc-wake-router/tls).  It holds the same rules the root timer afc-wake-tls-renew
    enforces on every run, so an install that passes here never meets a renewal that refuses:
    a real folder owned by root, group the installing user's primary group, mode 0750;  the
    certificate 0644 and the key 0640, both regular files with that owner and group.  A front
    pointed at a folder the root timer has not filled yet would have no certificate, so this
    refuses first.  The test root cannot hold root-owned files and its folders may carry an
    inherited group, so there the owner and group are not checked and only the group and other
    bits of each mode are."""
    folder = etc / SYSTEM_TLS_DIR
    try:
        info = os.lstat(folder)
    except FileNotFoundError:
        return ["no renewed TLS certificate:  %s is missing;  install the root timer "
                "afc-wake-tls-renew first (docs/operator-wake-canary.md, The Tailnet Certificate "
                "And Its Renewal)" % folder]
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return ["%s must be a real folder, not a link" % folder]
    problems = []

    def owner_group_mode(path, item, mode):
        if not test_root and item.st_uid != 0:
            problems.append("%s must be owned by root" % path)
        if not test_root and item.st_gid != gid:
            problems.append("%s must belong to the installing user's primary group" % path)
        have = stat.S_IMODE(item.st_mode)
        if (have if not test_root else have & 0o077) != (mode if not test_root else mode & 0o077):
            problems.append("%s must have mode %04o (it has %04o)" % (path, mode, have))

    owner_group_mode(folder, info, 0o750)
    if os.access(folder, os.W_OK) or info.st_mode & 0o002:
        problems.append("%s must not be writable by this user" % folder)
    for name, mode in (("cert.pem", 0o644), ("key.pem", 0o640)):
        path = folder / name
        try:
            file_info = os.lstat(path)
        except OSError:
            problems.append("%s is missing or cannot be read;  run the root timer afc-wake-tls-renew" % path)
            continue
        if stat.S_ISLNK(file_info.st_mode) or not stat.S_ISREG(file_info.st_mode):
            problems.append("%s must be a regular file" % path)
            continue
        if not os.access(path, os.R_OK):
            problems.append("%s cannot be read by this user" % path)
        if name == "key.pem" and file_info.st_mode & 0o007:
            problems.append("%s must not be readable by others" % path)
        owner_group_mode(path, file_info, mode)
    return problems


def paths_for(uid, environ):
    """(home, etc, test_root, refusal).  The test root is honoured only for a caller that is not
    root;  root is refused before any path is used."""
    test_root = "" if uid == 0 else environ.get(TEST_ROOT_ENV, "")
    if test_root:
        root = Path(test_root)
        if not root.is_absolute() or root.is_symlink() or not root.is_dir():
            return None, None, "", "%s must be an existing absolute directory" % TEST_ROOT_ENV
        return root / "home", root / "etc", test_root, ""
    try:
        home = Path(pwd.getpwuid(uid).pw_dir)
    except KeyError:
        return None, None, "", "the caller has no passwd entry"
    return home, Path("/etc"), "", ""


def read_token_file(path, uid, allow_bare):
    """(token, problem).  A regular file, not a link, owned by the caller, no group or other
    access, holding exactly one FLEET_KNOBS_INFISICAL_TOKEN line plus comments and blank lines.
    The token is never printed;  only the problem is."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None, "missing"
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return None, "%s must be a regular file, not a link" % path
    if info.st_uid != uid:
        return None, "%s must be owned by the installing user" % path
    if info.st_mode & 0o077:
        return None, "%s must have no group or other access (mode 0600)" % path
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None, "%s cannot be read as text" % path
    token = None
    lines = [line.strip() for line in text.splitlines()]
    body = [line for line in lines if line and not line.startswith("#")]
    for number, line in enumerate(body, 1):
        if line.startswith("export ") or line.startswith("export\t"):
            return None, "%s: an \"export \" prefix is not allowed (systemd ignores the line)" % path
        name, sep, value = line.partition("=")
        if not sep:
            if allow_bare and len(body) == 1 and re.fullmatch(r"[^\s=\"']{16,}", line):
                return line, ""
            return None, "%s: line %d is not NAME=value" % (path, number)
        if name != KNOBS_BINDING_NAME:
            return None, "%s may hold only %s;  it also names %s" % (path, KNOBS_BINDING_NAME, name or "(blank)")
        if token is not None:
            return None, "%s names %s twice" % (path, KNOBS_BINDING_NAME)
        if not re.fullmatch(r"[^\s\"']{16,}", value):
            return None, "%s: the %s value is empty, short, quoted or has spaces" % (path, KNOBS_BINDING_NAME)
        token = value
    if token is None:
        return None, "%s holds no %s line" % (path, KNOBS_BINDING_NAME)
    return token, ""


def ours(path):
    """Whether a unit file is one this script wrote (its marker line is near the top)."""
    try:
        with open(path, encoding="utf-8") as handle:
            head = [handle.readline() for _ in range(3)]
    except (OSError, UnicodeDecodeError):
        return False
    return any(line.startswith(MARKER) for line in head)


class Host:
    """Runs tools with a small, explicit environment:  PATH, HOME, LANG, and what
    `systemctl --user` needs to reach the user manager (XDG_RUNTIME_DIR, and the session bus
    address when the caller has one).  Without XDG_RUNTIME_DIR it fails with "Failed to connect to
    user scope bus"."""

    def __init__(self, path_env, home, runtime_dir, bus="", timeout=300,
                 systemctl_timeout=SYSTEMCTL_TIMEOUT):
        self.path_env = path_env
        self.timeout = timeout
        self.systemctl_timeout = systemctl_timeout
        self.home = str(home)
        self.base_env = {"PATH": path_env, "HOME": self.home, "LANG": "C.UTF-8",
                         "XDG_RUNTIME_DIR": runtime_dir}
        if bus:
            self.base_env["DBUS_SESSION_BUS_ADDRESS"] = bus

    def which(self, tool):
        return shutil.which(tool, path=self.path_env)

    def run(self, argv, check=False, stdin=None, env=None, binary=False, timeout=None):
        exe = self.which(argv[0]) if "/" not in argv[0] else argv[0]
        if not exe:
            return 127, "" if not binary else b"", "%s not found" % argv[0]
        try:
            result = subprocess.run(
                [exe] + list(argv[1:]),
                input=stdin,
                capture_output=True,
                text=not binary,
                env=env if env is not None else dict(self.base_env),
                timeout=timeout or self.timeout,
            )
        except subprocess.TimeoutExpired:
            if check:
                raise SystemExit("%s: %s timed out" % (NAME, " ".join(argv[:3])))
            return 124, b"" if binary else "", "timed out"
        except OSError as exc:
            return 126, b"" if binary else "", "could not run %s (%s)" % (argv[0], type(exc).__name__)
        if check and result.returncode != 0:
            raise SystemExit("%s: %s failed (%d)" % (NAME, " ".join(argv[:3]), result.returncode))
        return result.returncode, result.stdout, result.stderr

    def systemctl(self, *args):
        return self.run(["systemctl", "--user"] + list(args), timeout=self.systemctl_timeout)


def safe_extract(blob, dest):
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:") as archive:
        for member in archive.getmembers():
            name = member.name
            if name.startswith("/") or ".." in Path(name).parts:
                raise SystemExit("%s: the archive holds an unsafe path" % NAME)
            if not (member.isfile() or member.isdir() or member.issym()):
                raise SystemExit("%s: the archive holds an unexpected entry type" % NAME)
            if member.issym():
                target = (Path(name).parent / member.linkname)
                if member.linkname.startswith("/") or ".." in Path(os.path.normpath(target)).parts:
                    raise SystemExit("%s: the archive holds a link that leaves it" % NAME)
        if hasattr(tarfile, "data_filter"):
            archive.extractall(dest, filter="data")
        else:
            archive.extractall(dest)


def local_git(host, repo, *argv, binary=False, protocols=""):
    """Run Git with hooks and lazy fetches disabled.  Only the offline fixture enables a protocol."""
    env = {**host.base_env, "GIT_ALLOW_PROTOCOL": protocols, "GIT_NO_LAZY_FETCH": "1",
           "GIT_NO_REPLACE_OBJECTS": "1"}
    git = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-C", str(repo)]
    return host.run(git + list(argv), env=env, binary=binary)


def fetch_release(host, repo, plan, *, expected_sha, test_root, seat_env):
    """Return the fetched main commit and its archive, or two None values after a refusal."""
    fixture_root = Path(test_root).resolve() if test_root else None
    if fixture_root is not None and not repo.resolve().is_relative_to(fixture_root):
        plan.refuse("the offline fixture checkout and origin must be inside the test root")
        return None, None
    code, _out, _err = local_git(host, repo, "rev-parse", "--git-dir")
    if code != 0:
        plan.refuse("%s is not a git checkout (pass --repo)" % repo)
        return None, None
    code, raw_origin, _err = local_git(host, repo, "remote", "get-url", "origin")
    if code != 0:
        plan.refuse("the checkout does not have a readable origin")
        return None, None
    origin = raw_origin.strip()
    if fixture_root is not None:
        fixture_origin = Path(origin)
        if not fixture_origin.is_absolute() or not fixture_origin.resolve().is_relative_to(fixture_root):
            plan.refuse("the offline fixture checkout and origin must be inside the test root")
            return None, None
        code, _out, _err = local_git(host, repo, "fetch", "--quiet", "--",
                                     str(fixture_origin.resolve()), MAIN_REFSPEC, protocols="file")
        route = "offline fixture"
    else:
        if origin.removesuffix(".git") not in AFC_ORIGINS:
            plan.refuse("origin must name the AI-Fleet-Coordinator GitHub repository")
            return None, None
        cli = Path(host.home) / ".local" / "bin" / "simple-git"
        code, _out, _err = host.run(
            [str(cli), "fetch", "--dir", str(repo), origin, MAIN_REFSPEC],
            env={**host.base_env, **seat_env}, binary=True,
        )
        route = "managed simple-git"
    if code != 0:
        plan.refuse("could not fetch origin main through %s (exit %d)" % (route, code))
        return None, None
    code, out, _err = local_git(host, repo, "rev-parse", "--verify", "refs/remotes/origin/main^{commit}")
    sha = out.strip()
    if code != 0 or not RELEASE_SHA.fullmatch(sha):
        plan.refuse("origin/main does not resolve to a commit in %s" % repo)
        return None, None
    if expected_sha is not None and sha != expected_sha:
        plan.refuse("origin/main does not match --expected-sha (fetched %s)" % sha)
        return None, None
    code, blob, _err = local_git(host, repo, "archive", "--format=tar", sha, "scripts", binary=True)
    if code != 0 or not blob:
        plan.refuse("git archive of origin/main failed")
        return None, None
    return sha, blob


def render_units(scripts, sha, args, tailnet, socat):
    """{unit name: text}, or raise ValueError naming what the templates lack."""
    server = scripts / "simple_tools" / "server"
    router = (server / ROUTER_UNIT).read_text(encoding="utf-8")
    front = (server / FRONT_UNIT).read_text(encoding="utf-8")
    for needle in (TEMPLATE_EXEC, TEMPLATE_BIND, TEMPLATE_ENV):
        if router.count(needle) != 1:
            raise ValueError("the router template does not hold %r exactly once" % needle)
    router = router.replace(TEMPLATE_EXEC, INSTALLED_EXEC.format(sha=sha)).replace(
        TEMPLATE_BIND, "--bind %s --port %s" % (args.bind, args.port))
    for placeholder in ("@SOCAT@", "@FRONT_PORT@", "@TAILNET_ADDR@", "@ROUTER_ADDR@", "@ROUTER_PORT@"):
        if front.count(placeholder) != 1:
            raise ValueError("the front template does not hold %s exactly once" % placeholder)
    front = (front.replace("@SOCAT@", socat).replace("@FRONT_PORT@", args.front_port)
             .replace("@TAILNET_ADDR@", tailnet).replace("@ROUTER_ADDR@", args.bind)
             .replace("@ROUTER_PORT@", args.port))
    # Only the router's text names the release (its ExecStart runs releases/<sha>), so a new release
    # restarts the router and leaves the front, whose text does not change, running.
    head = "%s;  --uninstall removes it.\n" % MARKER
    return {ROUTER_UNIT: head + "# Release:  origin/main %s\n" % sha + router, FRONT_UNIT: head + front}


def check_knobs(host, python, scripts, token, plan, start):
    names = list(REQUIRED + REPORTED)
    code, out, _err = host.run(
        [python, "-I", "-c", KNOB_CHECK, str(scripts), json.dumps(names)],
        stdin=token + "\n",
    )
    try:
        report = json.loads(out.strip().splitlines()[-1]) if code == 0 and out.strip() else None
    except ValueError:
        report = None
    if not isinstance(report, dict):
        plan.refuse("the knob check could not run (exit %d);  is fleet_knobs in origin/main?" % code)
        return None
    if report.get("fetch") != "ok":
        plan.refuse("fleet_knobs could not read /wake-router with the staged token (%s)" % report.get("fetch"))
    found = report.get("names", {})
    for name in REQUIRED:
        row = found.get(name, {})
        if row.get("present"):
            say("knob %s: present" % name)
        else:
            plan.refuse("knob %s is not set in /wake-router (%s)" % (name, row.get("reason") or "unknown"))
    for name in REPORTED:
        row = found.get(name, {})
        say("knob %s: %s" % (name, "present" if row.get("present") else
                             "not set (%s);  the router reports it in /health" % (row.get("reason") or "unknown")))
    if report.get("mac_ssh") == "other":
        plan.refuse("WAKE_ROUTER_MAC_SSH must be %s" % MAC_SSH)
    armed = report.get("armed")
    say("delivery: %s" % {True: "armed", False: "off", None: "unknown"}[armed])
    if start and armed is not False:
        plan.refuse("--start is refused while delivery is %s;  set WAKE_ROUTER_DELIVERY_ENABLED to false "
                    "first, and arm it only after the dry run and the test canary" %
                    ("armed" if armed else "not confirmed off"))
    return report


def confirmed_stopped(code, out):
    """Whether `systemctl --user is-active UNIT` positively said the unit is not running."""
    return code in STOPPED_CODES and out.strip() in STOPPED_STATES and "\n" not in out.strip()


def running_releases(host, proc_root, releases):
    """(set of release shas the router's running process uses, problem).  None means it cannot be
    told, and then nothing may be pruned.  The process is the unit's MainPID;  its command line
    names releases/<sha>/scripts/simple-chat, because that is what the installed ExecStart runs."""
    code, out, _err = host.systemctl("show", "--property=MainPID", "--value", ROUTER_UNIT)
    pid = out.strip()
    if code != 0 or not re.fullmatch(r"[0-9]{1,10}", pid):
        return None, "systemctl could not report the router's main process (exit %d)" % code
    if int(pid) == 0:
        return set(), ""
    try:
        argv = (proc_root / pid / "cmdline").read_bytes().split(b"\0")
    except OSError:
        return None, "the router's process %s cannot be read" % pid
    found = set()
    pattern = re.compile(r".*/releases/([0-9a-f]{40})/scripts/simple-chat")
    for raw in argv:
        arg = raw.decode("utf-8", "replace")
        match = pattern.fullmatch(arg)
        if match and os.path.realpath(arg) == os.path.realpath(
                str(releases / match.group(1) / "scripts" / "simple-chat")):
            found.add(match.group(1))
    if len(found) != 1:
        return None, "the router's process %s does not run from one installed release" % pid
    return found, ""


# The router's own entry point:  the program the unit's ExecStart runs, in a release this
# installer owns.  It creates every release it owns under a 40-hex name, and the path has to
# resolve under its own release root, so another seat's program in a release of another name is
# never taken for the router's own.
ROUTER_ENTRY = re.compile(r".*/releases/([0-9a-f]{40})/scripts/simple-chat$")
# An interpreter is not the program:  python, python3, python3.11, python3.12 and the like.
INTERPRETER = re.compile(r"python(\d+(\.\d+)*)?")


def running_router_program(host, proc_root, base):
    """(program, foreign).  The program the running router process runs, and whether it is
    something other than this installer's own entry point.  A process that cannot be read or
    named counts as foreign, because a program that cannot be named cannot be replaced safely."""
    code, out, _err = host.systemctl("show", "--property=MainPID", "--value", ROUTER_UNIT)
    pid = out.strip()
    if code != 0 or not re.fullmatch(r"[0-9]{1,10}", pid):
        return "a process systemctl cannot name (exit %d)" % code, True
    if int(pid) == 0:
        return "", False
    try:
        argv = [
            raw.decode("utf-8", "replace")
            for raw in (proc_root / pid / "cmdline").read_bytes().split(b"\0")
            if raw
        ]
    except OSError:
        return "the router's process %s, which cannot be read" % pid, True
    # The program is the first argument that is neither a flag nor an interpreter:  a later
    # argument that happens to name a release entry point is not the program either.
    named = [
        arg for arg in argv
        if not arg.startswith("-") and not INTERPRETER.fullmatch(os.path.basename(arg))
    ]
    if not named:
        return (" ".join(argv[:2]) if argv else "the router's process %s" % pid), True
    program = named[0]
    if ROUTER_ENTRY.fullmatch(program):
        root = os.path.realpath(str(base / "releases"))
        if os.path.realpath(program).startswith(root + os.sep):
            return program, False
    return program, True


def check_running_program(host, proc_root, base, plan, args):
    """The unit names the release the router runs;  a running process that is not this
    installer's own entry point would be replaced by a restart, so that is refused unless the
    operator says so.  This reads the process and the unit only;  it changes nothing."""
    program, foreign = running_router_program(host, proc_root, base)
    if not foreign:
        if program:
            say("the running router uses %s" % program)
        return
    if args.controlled_upgrade:
        # The controlled upgrade has its own custody preflight, which refuses a running process
        # that is not the release the unit names.
        say("the running router process runs %s, which is not this installer's own release entry "
            "point;  the controlled upgrade checks that custody itself and does not take "
            "--replace-running-program" % program)
        return
    if not args.start:
        say("the running router process runs %s, which is not this installer's own release entry "
            "point;  the units are not started, so nothing is replaced now" % program)
        return
    if args.replace_running_program:
        say("the running router process runs %s, which is not this installer's own release entry "
            "point;  replacing it was asked for explicitly" % program)
        return
    plan.refuse("the running %s process runs %s, which is not this installer's own release entry "
                "point;  a restart would replace it;  pass --replace-running-program to do that "
                "anyway" % (ROUTER_UNIT, program))


def unit_named_releases(unit_dir):
    """The release names the installer's own units and their drop-ins name.  A release one of
    them names is never pruned:  a drop-in may still point at it."""
    names = set()
    for unit in UNITS:
        paths = [unit_dir / unit]
        paths += sorted(path for path in unit_dir.glob(unit + "*") if path.is_file())
        drop_ins = unit_dir / (unit + ".d")
        if drop_ins.is_dir():
            paths += sorted(path for path in drop_ins.iterdir() if path.is_file())
        for path in paths:
            try:
                body = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for match in re.finditer(r"releases/([^/\s\"']+)/scripts/", body):
                names.add(match.group(1))
    return names


def prune_releases(host, proc_root, releases, sha, protected=()):
    """Remove every release that is neither the newest nor one the running router uses.  A
    release this installer did not create, or that a unit names, is never removed."""
    running, problem = running_releases(host, proc_root, releases)
    if running is None:
        say("%s;  every installed release is kept" % problem)
        return
    keep = {sha} | running
    for old in sorted(releases.iterdir()):
        if old.name in keep:
            continue
        if old.name in protected:
            say("kept release %s (a unit names it)" % old.name)
            continue
        if not re.fullmatch(r"[0-9a-f]{40}", old.name):
            say("kept release %s (this installer did not create it)" % old.name)
            continue
        if old.is_dir() and not old.is_symlink():
            shutil.rmtree(old)
        else:
            old.unlink()
        say("removed release %s (not running)" % old.name[:12])
    for name in sorted(running - {sha}):
        say("the running router still uses release %s;  it is kept until a later install finds it "
            "unused" % name[:12])


def atomic_write(path, text, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / (".%s.%s.tmp" % (path.name, secrets.token_hex(4)))
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(str(tmp), mode)
        os.replace(str(tmp), str(path))
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def install(args, plan, host, home, etc, uid, here, interpreter, proc_root, *, test_root, seat_env):
    user = pwd.getpwuid(uid).pw_name
    unit_dir = home / ".config" / "systemd" / "user"
    env_path = home / ".config" / "afc-wake-router" / "env"
    staged = Path(args.staged) if args.staged else home / ".config" / "infisical-staging" / STAGED_NAME
    base = home / ".local" / "share" / "afc-wake-router"

    problem = check_bind(args.bind)
    if problem:
        plan.refuse(problem)
    router_port, problem = check_port(args.port, "--port")
    if problem:
        plan.refuse(problem)
    front_port, problem = check_port(args.front_port, "--front-port")
    if problem:
        plan.refuse(problem)
    if router_port is not None and router_port == front_port:
        plan.refuse("--port and --front-port must differ")

    for unit in sorted((etc / "systemd" / "system").glob("*wake-router*")):
        # The command is printed for the owner;  this script never runs it.
        plan.refuse("a root unit %s is still installed;  the owner removes it first:  sudo systemctl disable --now %s && sudo rm %s && sudo systemctl daemon-reload" % (unit, unit.name, unit))  # noqa: E501
    for unit in UNITS:
        if (unit_dir / unit).exists() and not ours(unit_dir / unit):
            plan.refuse("%s exists and was not written by this script;  move it aside first" % (unit_dir / unit))
    check_running_program(host, proc_root, base, plan, args)

    code, out, _err = host.run(["loginctl", "show-user", user, "--property=Linger", "--value"])
    if code != 0 or out.strip() != "yes":
        plan.refuse("lingering is off for %s, so the units would stop at logout;  the owner runs "
                    "`loginctl enable-linger %s`" % (user, user))

    tailnet = args.tailnet_addr
    if not tailnet:
        code, out, _err = host.run(["tailscale", "ip", "-4"])
        tailnet = out.strip().splitlines()[0].strip() if code == 0 and out.strip() else ""
    problem = check_tailnet(tailnet) if tailnet else "no tailnet address (pass --tailnet-addr)"
    if problem:
        plan.refuse(problem)
    socat = host.which("socat") or ""
    if not socat:
        plan.refuse("socat is not installed")
    # The knob check runs the same interpreter the router's unit runs (/usr/bin/python3), so a
    # check that passes here cannot pass on a different Python than the router will use.
    code, out, _err = host.run([interpreter, "-I", "-c", "import sys; print(sys.version_info >= (3, 11))"])
    if code != 0 or out.strip() != "True":
        plan.refuse("%s must exist and be Python 3.11 or newer (the router's unit runs it)" % interpreter)

    # The token:  already installed, or staged and about to move.  Never both, never neither.
    token, installed_problem = read_token_file(env_path, uid, allow_bare=False)
    staged_token, staged_problem = read_token_file(staged, uid, allow_bare=True)
    if installed_problem != "missing" and staged_problem != "missing":
        plan.refuse("both %s and %s exist;  keep one" % (env_path, staged))
        token = None
    elif installed_problem == "missing" and staged_problem == "missing":
        plan.refuse("no token:  stage afc-wake-router-ro in %s (0600)" % staged)
    elif installed_problem == "missing":
        if staged_problem:
            plan.refuse(staged_problem)
        token = staged_token
    elif installed_problem:
        plan.refuse(installed_problem)
        token = None
    staged_token = None

    if args.tls_cert or args.tls_key:
        plan.refuse("--tls-cert and --tls-key are retired:  the root timer afc-wake-tls-renew renews "
                    "the certificate in /etc/afc-wake-router/tls, and the front reads it there")
    for problem in check_system_tls(etc, test_root, pwd.getpwuid(uid).pw_gid):
        plan.refuse(problem)

    repo = Path(args.repo) if args.repo else Path(here).parents[2]
    sha, blob = fetch_release(host, repo, plan, expected_sha=args.expected_sha,
                              test_root=test_root, seat_env=seat_env)
    workdir = Path(tempfile.mkdtemp(prefix="wake-router-release-"))
    try:
        units = None
        scripts = workdir / "scripts"
        if blob:
            safe_extract(blob, workdir)
            if not (scripts / "simple-chat").is_file():
                plan.refuse("origin/main has no scripts/simple-chat")
            try:
                units = render_units(scripts, sha, args, tailnet or "0.0.0.0", socat or "/usr/bin/socat")
            except (OSError, ValueError) as exc:
                plan.refuse("cannot render the units from origin/main:  %s" % exc)
            if token:
                check_knobs(host, interpreter, scripts, token, plan, args.start and not args.controlled_upgrade)
            else:
                say("knobs: not checked (no usable token)")
        say("release: origin/main %s" % (sha or "unknown"))

        upgrade = None
        if args.controlled_upgrade and blob:
            try:
                sys.path.insert(0, str(scripts))
                from simple_tools.router_upgrade import ControlledUpgrade, UpgradeRefused
                upgrade = ControlledUpgrade(host, base, unit_dir, proc_root, scripts,
                                            interpreter, router_port)
                upgrade.service_home = home
                # Verify the running release against its exact git object, not its directory name.
                old_sha = upgrade.current.split("/")[1]
                status, archive, _ = local_git(host, repo, "archive", old_sha, "scripts", binary=True)
                if status:
                    raise UpgradeRefused("installed release git object unavailable")
                old_root = workdir / "old-release"
                old_root.mkdir()
                safe_extract(archive, old_root)
                from simple_tools.router_upgrade import tree_manifest
                if tree_manifest(old_root / "scripts") != upgrade.old_manifest:
                    raise UpgradeRefused("running installed bytes differ from immutable git object")
                expected_units = render_units(old_root / "scripts", old_sha, args, tailnet, socat)
                if any(upgrade.units[name] != text.encode() for name, text in expected_units.items()):
                    raise UpgradeRefused("installed units differ from immutable rendered old release")
            except Exception as exc:
                plan.refuse("controlled upgrade preflight refused: %s" % refusal_words(exc))
        if plan.refusals:
            say("%d problem(s);  nothing was changed" % len(plan.refusals))
            return 3 if plan.dry else 1
        if plan.dry:
            say("dry run:  a real run would install release %s, write %s and %s, %s, enable both units%s"
                % (sha[:12], ROUTER_UNIT, FRONT_UNIT,
                   "keep the installed token" if installed_problem == "" else "move the staged token",
                   " and start them" if args.start else ""))
            return 0

        if upgrade is not None:
            try:
                from simple_tools.router_upgrade import UpgradeRefused, tree_manifest
                existing = base / "releases" / sha / "scripts"
                if existing.exists() and tree_manifest(existing) != upgrade.candidate_manifest:
                    raise UpgradeRefused("existing release differs from fetched archive")
                upgrade.quiesce()
            except Exception as exc:
                raise RuntimeError("controlled upgrade quiesce failed: %s" % refusal_words(exc)) from exc
        # --- every check passed:  write ---------------------------------------------------------
        releases = base / "releases"
        releases.mkdir(parents=True, exist_ok=True)
        os.chmod(str(base), 0o700)
        # A release folder is never rebuilt or deleted while it may be running:  the router imports
        # lazily from releases/<sha>, so a release that is already here (the same commit) is left
        # as it is, and old releases are pruned only at the end, keeping the one the running
        # router's process runs from (prune_releases).
        target = releases / sha
        if not (target / "scripts" / "simple-chat").is_file():
            if target.exists():
                shutil.rmtree(target)
            fresh = releases / (".new-" + secrets.token_hex(4))
            fresh.mkdir()
            shutil.move(str(scripts), str(fresh / "scripts"))
            os.replace(str(fresh), str(target))
        current = base / "current"
        before = os.readlink(current) if current.is_symlink() else ""
        link = base / (".current-" + secrets.token_hex(4))
        os.symlink(os.path.join("releases", sha), str(link))
        os.replace(str(link), str(current))
        release_changed = before != os.path.join("releases", sha)
        say("installed release %s" % sha[:12])

        if installed_problem == "missing":
            env_path.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(str(env_path.parent), 0o700)
            atomic_write(env_path, "# afc-wake-router-ro:  read-only, scoped prod:/wake-router.  "
                         "Written by install-wake-router.sh.\n%s=%s\n" % (KNOBS_BINDING_NAME, token), 0o600)
            staged.unlink()
            say("moved the staged token to %s (0600)" % env_path)
        token = None

        changed = {}
        for unit, text in units.items():
            path = unit_dir / unit
            old = path.read_text(encoding="utf-8") if path.exists() else None
            changed[unit] = old != text
            if changed[unit]:
                atomic_write(path, text, 0o644)
                say("wrote %s" % path)
        host_ok = host.systemctl("daemon-reload")[0] == 0
        if not host_ok or host.systemctl("enable", *UNITS)[0] != 0:
            if upgrade is not None:
                raise RuntimeError("controlled upgrade reload/enable failed")
            say("systemctl --user could not reload or enable the units")
            return 1
        say("enabled %s" % " and ".join(UNITS))

        protected = unit_named_releases(unit_dir)
        if not args.start:
            say("not started;  run again with --start, or `systemctl --user start %s`" % " ".join(UNITS))
            prune_releases(host, proc_root, releases, sha, protected)
            return 0
        if upgrade is not None:
            upgrade.promote()
            return 0
        for unit in UNITS:
            active = host.systemctl("is-active", unit)[1].strip() == "active"
            stale = host.systemctl("show", "--property=NeedDaemonReload", "--value", unit)[1].strip() == "yes"
            stale = stale or changed[unit] or (unit == ROUTER_UNIT and release_changed)
            verb = "restart" if active and stale else ("start" if not active else None)
            if verb is None:
                say("%s is running the installed code" % unit)
                continue
            if host.systemctl(verb, unit)[0] != 0:
                say("systemctl --user %s %s failed" % (verb, unit))
                return 1
            say("%s %s" % ("restarted" if verb == "restart" else "started", unit))
        prune_releases(host, proc_root, releases, sha, protected)
        return 0
    except BaseException as original:
        if "upgrade" in locals() and upgrade is not None:
            if not getattr(upgrade, "stop_attempted", False):
                say("controlled upgrade refused before any stop (%s: %s); live units left unchanged" %
                    (type(original).__name__, original))
                if isinstance(original, (KeyboardInterrupt, SystemExit)):
                    raise
                return 1
            # AFC-1107:  a dropped ssh session or a wrapper's SIGTERM must not end this half done.  Both are
            # ignored, which the systemctl children inherit, until the outcome is said;  this run ends then.
            previous = {number: signal.signal(number, signal.SIG_IGN)
                        for number in (signal.SIGHUP, signal.SIGTERM)}
            interrupted = None
            try:
                try:
                    upgrade.recover_stopped()
                    recovery = "stop and custody verified"
                except BaseException as recovery_error:
                    recovery = "%s: %s" % (type(recovery_error).__name__, recovery_error)
                say_now("controlled upgrade failed (%s: %s); recovery outcome: %s" %
                        (type(original).__name__, original, recovery))
                say_now("starting the old service again where that is safe;  an old router that is not "
                        "healthy yet is waited for, up to two minutes")
                # When the old service may be started again is decided by restore_old, which refuses
                # otherwise.  The fetched release provides it, so an older one has none.
                try:
                    restore = getattr(upgrade, "restore_old", None)
                    if restore is None:
                        service = "not started again: the fetched release cannot restore it"
                    else:
                        restore()
                        service = ("running again and healthy on release %s" %
                                   upgrade.current.split("/")[1][:12])
                except BaseException as restore_error:
                    if isinstance(restore_error, (KeyboardInterrupt, SystemExit)):
                        interrupted = restore_error
                    if getattr(upgrade, "restarted", False):
                        service = "started, but not verified healthy: %s;  the TLS front %s" % (
                            refusal_words(restore_error),
                            "was started" if getattr(upgrade, "front_started", False)
                            else "is not confirmed started, so wakes from the tailnet may not get in")
                    else:
                        service = "not started again: %s" % refusal_words(restore_error)
                say_now("old service: %s; never blind replay; unless the old service is reported running "
                        "again, it needs an explicit verified recovery before another attempt; after "
                        "activation was requested, preserve final custody, never automatic rollback; "
                        "terminal unknown receipts do not gain a later acknowledgement" % service)
            finally:
                for number, handler in previous.items():
                    signal.signal(number, handler)
            if isinstance(original, (KeyboardInterrupt, SystemExit)):
                raise
            if interrupted is not None:
                raise interrupted
            return 1
        raise
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def uninstall(args, plan, host, home, uid):
    unit_dir = home / ".config" / "systemd" / "user"
    env_path = home / ".config" / "afc-wake-router" / "env"
    staged = Path(args.staged) if args.staged else home / ".config" / "infisical-staging" / STAGED_NAME
    base = home / ".local" / "share" / "afc-wake-router"
    tls_dir = home / LEGACY_TLS_DIR  # the copy older installs made;  the root folder is never touched
    remove_units = []
    for unit in UNITS:
        path = unit_dir / unit
        if path.exists():
            if ours(path):
                remove_units.append(unit)
            else:
                plan.refuse("%s was not written by this script;  it is left alone" % path)
    if env_path.exists() and staged.exists():
        plan.refuse("both %s and %s exist;  the token cannot move back without overwriting one" % (env_path, staged))
    if plan.refusals:
        return 3 if plan.dry else 1
    actions = ["stop, disable and remove %s" % unit for unit in remove_units]
    if env_path.exists():
        actions.append("move %s back to %s" % (env_path, staged))
    for path in (base, tls_dir):
        if path.exists():
            actions.append("remove %s" % path)
    if not actions:
        say("nothing installed")
        return 0
    if plan.dry:
        for action in actions:
            say("dry run:  would " + action)
        return 0
    # Stop and disable first, and prove each unit is down, before anything is removed:  a failure
    # here leaves every file and the token in place, so the install can still be recovered.
    for unit in remove_units:
        code, _out, err = host.systemctl("disable", "--now", unit)
        if code != 0:
            say("systemctl --user disable --now %s failed (%d);  nothing was removed" % (unit, code))
            return 1
        code, out, _err = host.systemctl("is-active", unit)
        if not confirmed_stopped(code, out):
            say("%s is not confirmed stopped (systemctl is-active answered %r, exit %d);  nothing was "
                "removed" % (unit, out.strip()[:40], code))
            return 1
    for unit in remove_units:
        (unit_dir / unit).unlink()
        say("removed %s" % unit)
    if remove_units and host.systemctl("daemon-reload")[0] != 0:
        say("systemctl --user daemon-reload failed after the unit files were removed;  the token, "
            "release and certificate are kept:  run daemon-reload, then --uninstall again")
        return 1
    if env_path.exists():
        staged.parent.mkdir(parents=True, exist_ok=True)
        os.replace(str(env_path), str(staged))
        os.chmod(str(staged), 0o600)
        say("moved the token back to %s" % staged)
    for path in (base, tls_dir):
        if path.exists():
            shutil.rmtree(path)
            say("removed %s" % path)
    for path in (env_path.parent, tls_dir.parent):
        try:
            path.rmdir()
        except OSError:
            pass
    say("the router's own state (~/.local/state/wake-router) is kept")
    return 0


def main(argv, environ, uid):
    args = parse_args(argv)
    plan = Plan(args.dry_run)
    if args.dry_run:
        say("dry run:  nothing will be changed")
    if uid == 0:
        plan.refuse("this runs as the jay user, never root (no sudo);  run it again as jay")
        return 3 if plan.dry else 1
    if args.controlled_upgrade and (not args.start or args.uninstall or args.staged or args.tls_cert or args.tls_key):
        plan.refuse("--controlled-upgrade requires --start and existing credentials/TLS, not uninstall or replacement inputs")
        return 3 if plan.dry else 2
    if args.uninstall and args.start:
        plan.refuse("--uninstall and --start cannot be combined")
        return 3 if plan.dry else 2
    if args.expected_sha is not None and (args.uninstall or not RELEASE_SHA.fullmatch(args.expected_sha)):
        plan.refuse("--expected-sha requires a full lowercase release commit ID and an install")
        return 3 if plan.dry else 2
    home, etc, test_root, problem = paths_for(uid, environ)
    if problem:
        plan.refuse(problem)
        return 3 if plan.dry else 2
    path_env = environ.get("PATH", "/usr/bin:/bin")
    if test_root:
        path_env = os.path.join(test_root, "bin") + os.pathsep + path_env
    runtime_dir = environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % uid
    host = Host(path_env, home, runtime_dir, environ.get("DBUS_SESSION_BUS_ADDRESS", ""))
    proc_root = Path(test_root) / "proc" if test_root else Path("/proc")
    if args.uninstall:
        return uninstall(args, plan, host, home, uid)
    if host.which("systemctl") is None:
        plan.refuse("systemctl is not available")
    # The router's unit runs /usr/bin/python3;  offline tests use the interpreter running them.
    interpreter = sys.executable if test_root else "/usr/bin/python3"
    seat_env = {name: environ[name] for name in SEAT_DECLARATIONS if name in environ}
    return install(args, plan, host, home, etc, uid, environ.get("WAKE_ROUTER_INSTALLER_HERE", "."),
                   interpreter, proc_root, test_root=test_root, seat_env=seat_env)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:], dict(os.environ), os.getuid()))
PY
