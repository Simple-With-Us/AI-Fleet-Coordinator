"""The Mac wake helper (AFC-1088):  one process in the owner's login session that runs the fixed
wake delivery for the platforms that need that session, for every seat.

    simple-chat wake-helper serve       the LaunchAgent's own command
    simple-chat wake-helper install     write the LaunchAgent's plist and print the launchctl lines
    simple-chat wake-helper uninstall   remove the plist and print the launchctl line that unloads
    simple-chat wake-helper status      whether it is installed, listening and answering

Like every installer in this package it writes files and never runs launchctl:  the owner, or an
agent on the owner's account, runs the lines it prints (`launchctl bootstrap gui/<uid> <plist>`).

Why it exists.  The router reaches the Mac over ssh, and macOS starts every ssh process in the
Background launch session, where the login Keychain answers `User interaction is not allowed`
(`security` exits 36).  A platform whose login lives in that Keychain cannot run a headless turn
from there.  Measured on Dec 24, 2026:  Claude Code's own login item is unreadable from the ssh
session and readable from a job in the login session (Aqua).  ZCode's store is keyed from the
same Keychain, so its deliveries run here too (`zcode_wake`, `zcode_data_dir`), but that alone
does not make a chat on its Z.AI account provider wakeable:  the provider also needs the account
identity that only the CLI's own sign-in writes, and without it a resume ends on
`cli-no-model-selected` from this session as well (measured Dec 25, 2026;
docs/protocols/zcode-wakes.md).

What it may run.  Nothing but the fixed `simple-chat wake-deliver`, the same delivery the
router's ssh key runs, started as a child of the helper so it inherits the login session, for a platform
whose table entry says it needs that session (`wake_service.Builder.login_session`).  The socket
carries one JSON delivery request, the same envelope the router sends, and never a command:  the
child looks the platform up in the one platform table and runs that platform's own handler, with
every check it always makes (the registry recheck, the session pattern, the per-session lock).
A request for a platform that does not need the login session is refused here
(`helper-not-for-platform`), so the helper cannot become a second route for the others.  The
child is marked (`CHILD_FLAG`) so it delivers itself and never asks the helper again.

Who may talk to it.  The socket is `~/.local/state/wake-helper/helper.sock`, in a 0700 folder,
itself 0600, and every connection's peer is checked against this account's uid (LOCAL_PEERCRED on
macOS, SO_PEERCRED on Linux);  a peer that cannot be identified, or another uid, is closed with
nothing read.  A peer that passes is told `ready` before it sends anything.

The ssh side (`forward`).  `wake-deliver` asks the helper first for such a platform.  No socket,
a socket nobody answers, or no `ready` (the owner is logged out, the helper is not installed or is
restarting, or it turned the caller away):  `forward` says so before anything is sent, and the
delivery runs over ssh exactly as it did before this helper existed, so the router falls back by
itself.  Once the request has gone to the helper, every unclear end (a dropped connection, a
timeout, an answer that is not one) is final, `refused` with `helper-lost`, never a second run,
because the turn may have started:  the same rule as a post-start `ssh-timeout`.  An answer the
helper gave carries its route as `login:<route>`, so a receipt says the delivery ran in the login
session.

It writes nothing to the fleet.  The registry recheck is the one call a delivery makes, the same
one the ssh path makes today.  Receipts stay on the server's ledger, written by the router from
the answer.

Its life.  The LaunchAgent is loaded in the Aqua session only, at every login (RunAtLoad), and
KeepAlive restarts it.  `serve` refuses to run unless launchd started it as this LaunchAgent
(`XPC_SERVICE_NAME` is the label, and the plist loads only in the Aqua session), and refuses while
another helper answers on the socket, so a hand-run copy can neither steal the socket nor label a
Background delivery `login:`.  At logout it ends with the session and the socket file stays
behind;  `forward` sees no listener there and falls back, and the next start removes the stale
file.  Each delivery is a fresh child on the checkout's current code;  when the helper's own code
changes in the managed checkout, it exits once it is idle and launchd starts it again.

Python 3.11+, standard library only.
"""

from __future__ import annotations

import json
import os
import plistlib
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TextIO

from . import wake_router as WR

LABEL = "com.jay.wake-helper"
FOLDER_PARTS = (".local", "state", "wake-helper")
SOCKET_NAME = "helper.sock"
LOG_NAME = "helper.log"
CONNECT_TIMEOUT = 2.0
ACK_TIMEOUT = 5.0
READY = b"ready\n"
READ_LIMIT = 64 * 1024
DEFAULT_WAIT_SECONDS = 900
WAIT_MARGIN_SECONDS = 30
RELOAD_CHECK_SECONDS = 30.0
PING = {"helper": "ping"}
HELPER_LOST = "helper-lost"
NOT_FOR_PLATFORM = "helper-not-for-platform"
ROUTE_PREFIX = "login:"
# The helper's child gets this much less than the ssh side waits, so the child's own timeout
# answer reaches the ssh side before its read gives up.
CHILD_SLACK_SECONDS = 10
#: Set in the delivery child's environment:  it delivers itself and never asks the helper again.
CHILD_FLAG = "SIMPLE_TOOLS_WAKE_HELPER_CHILD"
LOGIN_SESSION = "Aqua"
# The helper's own files:  a change means the managed checkout moved, and it reloads when idle.
WATCHED = ("wake_login_helper.py", "claude_wake.py", "wake_service.py", "wake_router.py")
# The PATH the LaunchAgent gives the helper:  the user's own bin first, then Homebrew's.
AGENT_PATH = "{home}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
# macOS:  SOL_LOCAL is 0 and LOCAL_PEERCRED is 1;  the answer is a struct xucred, whose second
# 32-bit field is the uid.  Linux:  SO_PEERCRED gives a struct ucred (pid, uid, gid).
SOL_LOCAL = 0
LOCAL_PEERCRED = 1
XUCRED_SIZE = 76

Runner = Callable[[dict[str, Any], Mapping[str, str], float], dict[str, Any]]


def folder(env: Mapping[str, str]) -> Path:
    home = str(env.get("HOME") or os.path.expanduser("~"))
    return Path(home).joinpath(*FOLDER_PARTS)


def socket_path(env: Mapping[str, str]) -> Path:
    return folder(env) / SOCKET_NAME


def plist_path(env: Mapping[str, str]) -> Path:
    home = str(env.get("HOME") or os.path.expanduser("~"))
    return Path(home) / "Library" / "LaunchAgents" / (LABEL + ".plist")


def peer_uid(conn: socket.socket) -> int | None:
    """The uid of the process at the other end of a Unix socket, or None when it cannot be read."""
    try:
        if sys.platform == "darwin":
            raw = conn.getsockopt(SOL_LOCAL, LOCAL_PEERCRED, XUCRED_SIZE)
            return struct.unpack_from("=II", raw, 0)[1]
        so_peercred = getattr(socket, "SO_PEERCRED", None)
        if so_peercred is None:
            return None
        raw = conn.getsockopt(socket.SOL_SOCKET, so_peercred, struct.calcsize("3i"))
        return struct.unpack("3i", raw)[1]
    except (OSError, struct.error):
        return None


def _read_all(conn: socket.socket, limit: int = READ_LIMIT) -> bytes | None:
    """Everything the other end sends until it shuts its side, or None past `limit`."""
    chunks: list[bytes] = []
    size = 0
    while True:
        chunk = conn.recv(65536)
        if not chunk:
            return b"".join(chunks)
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)


def _read_ready(conn: socket.socket) -> bool:
    """Whether the helper said `ready`:  read one short line, byte by byte, so nothing after it
    is taken."""
    got = b""
    while len(got) < len(READY):
        byte = conn.recv(1)
        if not byte:
            return False
        got += byte
    return got == READY


def _connect(env: Mapping[str, str]) -> socket.socket | None:
    """A connection the helper has said `ready` on, or None when no helper took it.  Nothing has
    been sent on it either way."""
    path = socket_path(env)
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        return None
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        conn.settimeout(CONNECT_TIMEOUT)
        conn.connect(str(path))
        conn.settimeout(ACK_TIMEOUT)
        if _read_ready(conn):
            return conn
    except OSError:
        pass
    conn.close()
    return None


def _wait_seconds(env: Mapping[str, str], request: Mapping[str, Any]) -> float:
    """How long the ssh side waits for the helper's answer:  the resume limit once per wake the
    request carries, plus a margin, which stays under the router's own ssh wait."""
    seconds = DEFAULT_WAIT_SECONDS
    try:
        seconds = _resume_seconds(env, request)
    except (Exception, SystemExit):  # noqa: BLE001 - a bad local file keeps the default
        pass
    turn = request.get("turn")
    riders = turn.get("riders") if isinstance(turn, Mapping) else None
    members = 1 + (len(riders) if isinstance(riders, list) else 0)
    return float(seconds * members + WAIT_MARGIN_SECONDS)


def _resume_seconds(env: Mapping[str, str], request: Mapping[str, Any]) -> int:
    """The resume limit of the platform the request names, from that seat's own settings file on
    this host (`<module>.state_dir`), never another seat's:  a ZCode wake is sized by the ZCode
    seat's `resume_timeout_seconds`, a Claude wake by Claude's."""
    import importlib

    from . import claude_wake as CW
    from . import wake_settings as WS

    entry = CW._platform_of(request)
    if entry is None:
        raise ValueError("unknown platform")
    module = importlib.import_module(entry.module)
    config = WS.read_once(module.SEAT, module.DEFAULTS, module.state_dir(env) / "config.json")
    return int(config["resume_timeout_seconds"])


def forward(request: Mapping[str, Any], env: Mapping[str, str]) -> dict[str, Any] | None:
    """Hand one delivery request to the helper and return its answer, or None when no helper took
    it, in which case nothing was sent and the caller runs the delivery itself."""
    try:
        text = json.dumps(request, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        return None
    conn = _connect(env)
    if conn is None:
        return None
    from . import claude_wake as CW

    def lost() -> dict[str, Any]:
        return CW._answer(request, WR.Delivery("refused", "login", code=HELPER_LOST))

    with conn:
        try:
            conn.settimeout(_wait_seconds(env, request) + CHILD_SLACK_SECONDS)
            conn.sendall(text)
            conn.shutdown(socket.SHUT_WR)
            raw = _read_all(conn)
        except OSError:
            return lost()
    try:
        answer = json.loads((raw or b"").decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return lost()
    delivery = answer.get("delivery") if isinstance(answer, dict) else None
    if not isinstance(delivery, dict) or delivery.get("outcome") not in WR.OUTCOMES:
        return lost()
    if delivery.get("outcome") == "refused" and delivery.get("code") == CW.BAD_REQUEST:
        # The helper could not read the request, so it has no ids to repeat and nothing ran.
        return CW._answer(request, WR.Delivery("refused", "login", code=CW.BAD_REQUEST))
    if not CW._same_ids(answer, CW._correlation(request)):
        return lost()
    if delivery.get("outcome") == "refused" and delivery.get("code") == NOT_FOR_PLATFORM:
        # Read only from an answer about this wake.  The helper's own table does not flag this platform (it has not reloaded since the
        # checkout moved), so it refused before running anything:  no helper took it, and the
        # caller delivers it over ssh as it would with no helper at all.
        return None
    delivery["route"] = _login_route(str(delivery.get("route") or ""))
    return answer


def _login_route(route: str) -> str:
    """`login:<route>` for a route the child chose;  the helper's own answers already say
    `login`, and keep it."""
    bare = ROUTE_PREFIX.rstrip(":")
    if not route or route == bare or route.startswith(ROUTE_PREFIX):
        return route or bare
    return ROUTE_PREFIX + route


_CHILDREN: set[subprocess.Popen[str]] = set()
_CHILDREN_LOCK = threading.Lock()
_SHUTTING_DOWN = threading.Event()


def terminate_children(grace: float = 5.0) -> int:
    """Stop every delivery child this process started, each with its whole process group:  a
    TERM to each group, up to `grace` seconds for the leaders to exit, then a KILL to each group
    for any descendant still there, and only then reap the leaders.  Nothing is reaped before
    the KILL, so each group id still belongs to its own unreaped leader when it is signalled.
    No new child starts after this begins.  One child's failure never stops the others:  every
    group is handled first, and then a RuntimeError names what failed.  Returns how many were
    signalled."""
    _SHUTTING_DOWN.set()
    with _CHILDREN_LOCK:
        children = list(_CHILDREN)
    failures: list[str] = []

    def each(step: Callable[[subprocess.Popen[str]], None]) -> None:
        for child in children:
            try:
                step(child)
            except (OSError, subprocess.SubprocessError) as exc:
                failures.append("%d:%s" % (child.pid, type(exc).__name__))

    each(lambda child: _signal_group(child, signal.SIGTERM))
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and not all(_exited(child) for child in children):
        time.sleep(0.1)
    each(lambda child: _signal_group(child, signal.SIGKILL))
    each(lambda child: child.wait(timeout=grace) and None)
    if failures:
        raise RuntimeError("delivery children not all stopped: %s" % ", ".join(failures))
    return len(children)


def _exited(child: subprocess.Popen[str]) -> bool | None:
    """Whether a child has exited, asked without reaping it (WNOWAIT) so its pid stays its own.
    None when this platform cannot answer that without reaping."""
    if child.returncode is not None:
        return True
    if not (hasattr(os, "waitid") and hasattr(os, "WNOWAIT")):
        return None
    try:
        info = os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return True
    except OSError:
        return None
    return info is not None


def _signal_group(child: subprocess.Popen[str], number: int) -> None:
    """Signal a child's whole process group, descendants included, while the child is unreaped.
    This reads `returncode` and never calls poll() or wait(), so it reaps nothing itself:  an
    unreaped leader, even one that has exited, holds its pid, which is also the group id, so the
    id cannot belong to anyone else.  A group with no member left is not an error."""
    if child.returncode is not None:
        return
    try:
        os.killpg(child.pid, number)
    except ProcessLookupError:
        pass
    except PermissionError:
        # macOS answers EPERM for a group whose only member left is the exited, unreaped
        # leader:  nothing is left to stop.  It is raised only when the leader is known to run.
        if _exited(child) is False:
            raise


def run_child(request: dict[str, Any], env: Mapping[str, str], wait: float) -> dict[str, Any]:
    """The fixed delivery, `simple-chat wake-deliver` of this checkout, as a child that inherits
    the helper's login session, in its own process group and tracked until it ends, so a helper
    that stops takes its children with it.  Every unclear end is final, because the turn may have
    started."""
    from . import claude_wake as CW

    def final(code: str) -> dict[str, Any]:
        return CW._answer(request, WR.Delivery("refused", "login", code=code))

    child_env = {**env, CHILD_FLAG: "1"}
    with _CHILDREN_LOCK:
        if _SHUTTING_DOWN.is_set():
            # Nothing has started:  the ssh side gets an answer that it may read as final, and
            # the router's own retry rules apply.
            return CW._answer(request, WR.Delivery("busy", "login", code="helper-stopping"))
        try:
            child = subprocess.Popen(
                [sys.executable, CW.gate_script(), "wake-deliver"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                env=child_env,
                cwd=str(env.get("HOME") or os.path.expanduser("~")),
                start_new_session=True,
            )
        except Exception as exc:  # noqa: BLE001 - the binary or the fork failed:  nothing ran
            return CW._answer(
                request,
                WR.Delivery("failed", "login", code="helper-child-spawn-%s" % type(exc).__name__),
            )
        _CHILDREN.add(child)
    try:
        try:
            stdout, _ = child.communicate(json.dumps(request, ensure_ascii=False), timeout=wait)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except OSError:
                pass
            child.wait()
            return final("helper-child-timeout")
        except Exception as exc:  # noqa: BLE001 - it may have started, so it is final
            return final("helper-child-error-%s" % type(exc).__name__)
    finally:
        with _CHILDREN_LOCK:
            _CHILDREN.discard(child)
    answer = CW._last_json(str(stdout or ""))
    if answer is None:
        return final("helper-child-exit-%d" % child.returncode)
    return answer


def _source_stamp() -> tuple[float, ...]:
    here = Path(__file__).resolve().parent
    stamps = []
    for name in WATCHED:
        try:
            stamps.append(os.stat(here / name).st_mtime)
        except OSError:
            stamps.append(0.0)
    return tuple(stamps)


class Helper:
    """The listening helper.  `run` is `run_child` in service, a stand-in in tests."""

    def __init__(
        self,
        env: Mapping[str, str],
        run: Runner = run_child,
        *,
        uid: int | None = None,
        log: TextIO | None = None,
    ) -> None:
        self.env = {name: value for name, value in env.items() if name != CHILD_FLAG}
        self.run = run
        self.uid = os.getuid() if uid is None else uid
        self.log = log or sys.stderr
        self.active = 0
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.server: socket.socket | None = None

    def say(self, word: str) -> None:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        self.log.write("%s wake-helper: %s\n" % (stamp, word))
        self.log.flush()

    def bind(self) -> socket.socket:
        place = folder(self.env)
        WR.private_dir(place)
        os.chmod(place, 0o700)
        path = socket_path(self.env)
        try:
            if stat.S_ISSOCK(os.lstat(path).st_mode):
                os.unlink(path)  # a stale socket from a session that ended
        except FileNotFoundError:
            pass
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            server.bind(str(path))
        finally:
            os.umask(old)
        os.chmod(path, 0o600)
        server.listen(16)
        self.server = server
        return server

    def answer(self, conn: socket.socket) -> None:
        with conn:
            if peer_uid(conn) != self.uid:
                self.say("refused a peer that is not this account")
                return
            try:
                conn.settimeout(60)
                conn.sendall(READY)
                raw = _read_all(conn)
            except OSError:
                return
            from . import claude_wake as CW

            try:
                if raw is None:
                    raise ValueError("over the limit")
                request = json.loads(raw.decode("utf-8"), object_pairs_hook=CW._unique_object)
                if not isinstance(request, dict):
                    raise ValueError("not an object")
            except (UnicodeDecodeError, ValueError, RecursionError):
                reply: dict[str, Any] = CW._answer(
                    None, WR.Delivery("refused", code=CW.BAD_REQUEST)
                )
            else:
                if request == PING:
                    reply = {"helper": "pong", "session": launch_session(self.env)}
                else:
                    reply = self.deliver(request)
            try:
                conn.settimeout(60)
                conn.sendall((json.dumps(reply) + "\n").encode("utf-8"))
            except OSError:
                self.say("answer could not be sent")

    def deliver(self, request: dict[str, Any]) -> dict[str, Any]:
        from . import claude_wake as CW

        entry = CW._platform_of(request)
        if entry is None or not getattr(entry, "login_session", False):
            return CW._answer(request, WR.Delivery("refused", "login", code=NOT_FOR_PLATFORM))
        try:
            reply = self.run(
                request, self.env, _wait_seconds(self.env, request) - CHILD_SLACK_SECONDS
            )
        except Exception as exc:  # noqa: BLE001 - it may have started, so it is final
            code = "helper-error-%s" % type(exc).__name__
            reply = CW._answer(request, WR.Delivery("refused", "login", code=code))
        delivery = reply.get("delivery") if isinstance(reply, dict) else {}
        delivery = delivery if isinstance(delivery, dict) else {}
        self.say("delivery %s %s" % (_word(delivery.get("outcome")), _word(delivery.get("code"))))
        return reply

    def serve(self, *, reload_check: float = RELOAD_CHECK_SECONDS) -> int:
        server = self.server or self.bind()
        server.settimeout(1.0)
        stamp = _source_stamp()
        checked = time.monotonic()
        self.say("listening (%s session)" % launch_session(self.env))
        while not self.stop.is_set():
            try:
                conn, _addr = server.accept()
            except TimeoutError:
                conn = None
            except OSError:
                if self.stop.is_set():
                    break
                raise
            if conn is not None:
                conn.setblocking(True)
                # Counted before the thread starts, so the reload check below never exits under
                # a request that has just been accepted.
                with self.lock:
                    self.active += 1
                threading.Thread(target=self._run, args=(conn,), daemon=True).start()
            if time.monotonic() - checked >= reload_check:
                checked = time.monotonic()
                with self.lock:
                    idle = self.active == 0
                if idle and _source_stamp() != stamp:
                    self.say("new code in the checkout:  exiting so launchd starts it again")
                    break
        server.close()
        return 0

    def _run(self, conn: socket.socket) -> None:
        try:
            self.answer(conn)
        except Exception as exc:  # noqa: BLE001 - one connection's failure never ends the helper
            self.say("connection failed: %s" % type(exc).__name__)
        finally:
            with self.lock:
                self.active -= 1


def _word(value: object) -> str:
    text = str(value or "-")
    return (
        text if all(c.isalnum() or c in ":_-" for c in text) and len(text) <= 80 else "unreadable"
    )


def launch_session(env: Mapping[str, str] | None = None) -> str:
    """`Aqua` when this process is the LaunchAgent itself, or `unknown`.  launchd names a job's
    own label in `XPC_SERVICE_NAME`, and the plist loads the job in the Aqua session only
    (`LimitLoadToSessionType`), so that label is the login session.  A copy run by hand, over ssh
    or from a terminal, carries no such label."""
    source = os.environ if env is None else env
    return LOGIN_SESSION if source.get("XPC_SERVICE_NAME") == LABEL else "unknown"


def plist(env: Mapping[str, str], program: str) -> bytes:
    """The LaunchAgent:  the login session only, at every login, kept alive, its log in its folder."""
    home = str(env.get("HOME") or os.path.expanduser("~"))
    log = str(folder(env) / LOG_NAME)
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [program, "wake-helper", "serve"],
            "LimitLoadToSessionType": "Aqua",
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 10,
            "ProcessType": "Interactive",
            "WorkingDirectory": home,
            "EnvironmentVariables": {"PATH": AGENT_PATH.format(home=home), "HOME": home},
            "StandardOutPath": log,
            "StandardErrorPath": log,
        }
    )


def ping(env: Mapping[str, str]) -> dict[str, Any] | None:
    """The helper's own answer to a ping, or None when no helper answers on the socket."""
    conn = _connect(env)
    if conn is None:
        return None
    with conn:
        try:
            conn.settimeout(10)
            conn.sendall(json.dumps(PING).encode("utf-8"))
            conn.shutdown(socket.SHUT_WR)
            raw = _read_all(conn)
            answer = json.loads((raw or b"").decode("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            return None
    return answer if isinstance(answer, dict) else None


def install(env: Mapping[str, str], stdout: TextIO) -> int:
    """Write the LaunchAgent's plist and print the launchctl lines that load it.  Like every
    installer in this package it writes files and never runs launchctl itself."""
    from . import claude_wake as CW

    program = os.path.join(
        str(env.get("HOME") or os.path.expanduser("~")), ".local", "bin", "simple-chat"
    )
    if not os.access(program, os.X_OK):
        program = CW.gate_script()
    path = plist_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    WR.private_dir(folder(env))
    data = plist(env, program)
    changed = not path.is_file() or path.read_bytes() != data
    if changed:
        tmp = path.with_suffix(".plist.tmp")
        try:
            with open(tmp, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o644)
            os.replace(tmp, path)
            place = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(place)
            finally:
                os.close(place)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    domain = "gui/%d" % os.getuid()
    stdout.write("wake-helper: plist %s\n" % ("written" if changed else "unchanged"))
    stdout.write("load it (a changed plist needs the bootout first):\n")
    stdout.write("  launchctl bootout %s/%s\n" % (domain, LABEL))
    stdout.write("  launchctl bootstrap %s %s\n" % (domain, path))
    stdout.write("then:  simple-chat wake-helper status\n")
    return 0


def uninstall(env: Mapping[str, str], stdout: TextIO) -> int:
    """Remove the plist and print the launchctl line that unloads the running helper."""
    path = plist_path(env)
    if path.is_file():
        path.unlink()
    stdout.write("wake-helper: plist removed;  unload the running helper with:\n")
    stdout.write("  launchctl bootout gui/%d/%s\n" % (os.getuid(), LABEL))
    return 0


def status(env: Mapping[str, str], stdout: TextIO) -> int:
    answer = ping(env)
    stdout.write(
        "wake-helper: plist %s | socket %s | answering %s\n"
        % (
            "present" if plist_path(env).is_file() else "absent",
            "present" if socket_path(env).exists() else "absent",
            ("yes, %s session" % _word(answer.get("session"))) if answer else "no",
        )
    )
    return 0 if answer and answer.get("session") == LOGIN_SESSION else 1


def serve(env: Mapping[str, str], stdout: TextIO) -> int:
    """The LaunchAgent's command:  only as the LaunchAgent, and only when no helper answers."""
    session = launch_session(env)
    if session != LOGIN_SESSION:
        stdout.write("wake-helper: refusing to serve outside the LaunchAgent (%s)\n" % session)
        return 2
    if ping(env) is not None:
        stdout.write("wake-helper: another helper is answering;  not serving\n")
        return 0
    helper = Helper(env)
    # launchd stops the job with a TERM (logout, bootout):  the loop ends, and every delivery
    # child still running is stopped with its whole process group.
    previous = signal.signal(signal.SIGTERM, lambda *_: helper.stop.set())
    try:
        return helper.serve()
    finally:
        try:
            terminate_children()
        finally:
            signal.signal(signal.SIGTERM, previous)


def main(argv: list[str], stdout: TextIO | None = None) -> int:
    out = stdout or sys.stdout
    env = dict(os.environ)
    verb = argv[0] if argv else ""
    if verb == "serve" and len(argv) == 1:
        return serve(env, out)
    if verb == "install" and len(argv) == 1:
        return install(env, out)
    if verb == "uninstall" and len(argv) == 1:
        return uninstall(env, out)
    if verb == "status" and len(argv) == 1:
        return status(env, out)
    out.write("usage: simple-chat wake-helper serve|install|uninstall|status\n")
    return 2
