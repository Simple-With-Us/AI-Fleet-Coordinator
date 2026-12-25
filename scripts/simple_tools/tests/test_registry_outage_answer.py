"""One answer for every platform when the registry cannot be read (AFC-809).

The answer is built once, in the shared router, and every platform module asks for it, so no
platform can drift from the others.  These tests call each platform's own check with a
registry that is down, and with a registry that has no key, and compare the answers.
"""

from __future__ import annotations

import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

import os
import pathlib

from simple_tools import antigravity_wake as AGW
from simple_tools import claude_wake as CW
from simple_tools import codex_wake as CXW
from simple_tools import grok_wake as GW
from simple_tools import listener_api as LA
from simple_tools import minimax_wake as MMW
from simple_tools import muse_wake as MW
from simple_tools import platform_letter as PL
from simple_tools import wake_router as WR
from simple_tools import zcode_wake as ZCW

SID = "sess_0123456789abcdef0123456789abcdef"
LETTER = "AA"


class RegistryOutageAnswer(unittest.TestCase):
    """Every platform answers a registry fault the same way."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="afc809", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # A host that is configured to reach the registry:  a call that raises is an outage.
        self.env = {
            "HOME": self.tmp,
            WR.registry_api.URL_ENV: "https://registry.example/api",
            WR.registry_api.KEY_VAR: "registry-" + "0" * 16,
        }
        # A host with no registry address and no key:  a deployment fault, not an outage.
        self.bare_env = {"HOME": self.tmp}
        self.target = WR.Target(session_id=SID, letter=LETTER, host="mac", generation=1)

    def _answers(self, answer, env=None):
        """What each platform answers when the registry answers `answer`.

        `None` is a registry that does not answer at all;  a mapping is what it answered.
        `env` is the host's environment:  the default one is configured to reach the registry.
        """
        env = self.env if env is None else env
        if answer is None:

            def lookup(env, op, params=None, *, timeout=25):
                raise OSError("the registry did not answer")

        else:

            def lookup(env, op, params=None, *, timeout=25):
                return answer

        def codex_lookup(env, letter, generation=None):
            if answer is None:
                raise OSError("the registry did not answer")
            return answer

        def muse_lookup(env, letter, generation=None):
            if answer is None:
                raise OSError("the registry did not answer")
            return answer

        codex = CXW.CodexDelivery(transport=None, env=env, registry_lookup=codex_lookup)
        with mock.patch.object(WR.registry_api, "call", lookup):
            return {
                "claude": CW._recheck(env, self.target),
                "antigravity": AGW._recheck(env, self.target),
                "grok": GW._recheck(env, self.target),
                "minimax": MMW._recheck(env, self.target),
                "muse": MW._recheck(env, self.target, muse_lookup),
                "zcode": ZCW._recheck(env, self.target),
                "codex": codex._still_registered(self.target),
            }

    def test_every_platform_answers_an_outage_the_same_way(self) -> None:
        """An outage is `busy` with the outage code, in every platform."""
        answers = self._answers(None)
        self.assertEqual(len(answers), 7)
        for name, delivery in answers.items():
            with self.subTest(platform=name):
                self.assertIsNotNone(delivery)
                self.assertEqual(
                    (delivery.outcome, delivery.code),
                    ("busy", WR.REGISTRY_UNAVAILABLE),
                )

    def test_every_platform_answers_a_missing_key_the_same_way(self) -> None:
        """A host with no registry address or key is a deployment fault:  `failed`, with the
        house code, in every platform, and the note names the variable that is missing."""
        answers = self._answers(
            {
                "error": "the registry key is not set (SIMPLE_TOOLS_OPERATOR_REGISTRY_KEY)",
                "code": "not_configured",
            }
        )
        self.assertEqual(len(answers), 7)
        for name, delivery in answers.items():
            with self.subTest(platform=name):
                self.assertIsNotNone(delivery)
                self.assertEqual((delivery.outcome, delivery.code), ("failed", WR.NOT_CONFIGURED))
                self.assertIn("SIMPLE_TOOLS_OPERATOR_REGISTRY_KEY", delivery.note)

    def test_a_raised_call_on_an_unconfigured_host_fails_closed(self) -> None:
        """A host with no registry address or key cannot be retried into working, so every
        platform answers `failed` with the house code, and the note names the variable."""
        answers = self._answers(None, env=self.bare_env)
        self.assertEqual(len(answers), 7)
        for name, delivery in answers.items():
            with self.subTest(platform=name):
                self.assertIsNotNone(delivery)
                self.assertEqual((delivery.outcome, delivery.code), ("failed", WR.NOT_CONFIGURED))
                self.assertIn(WR.registry_api.URL_ENV, delivery.note)

    def test_an_unreadable_registry_env_is_answered_on_the_hosts_configuration(self) -> None:
        """A registry env that cannot be read is answered on the host's own configuration:
        a host that is configured answers the outage and spends no attempt, and a host with
        no address or key fails closed and names the variable.  The classification uses the
        same mapping the call uses, so a host that reads its settings from the knobs or the
        shared file is judged on them."""
        def boom(*_args, **_kwargs):
            raise OSError("the env file cannot be read")

        def no_registry(*_args, **_kwargs):
            raise OSError("the registry did not answer")

        with mock.patch.object(PL, "with_registry_env", side_effect=boom):
            with mock.patch.object(WR.registry_api, "call", side_effect=no_registry):
                claude = CW._recheck(self.env, self.target)
        with mock.patch.object(PL, "with_registry_env", side_effect=boom):
            muse = MW._recheck(self.env, self.target, no_registry)
        for name, delivery in (("claude", claude), ("muse", muse)):
            with self.subTest(platform=name, env="configured"):
                self.assertIsNotNone(delivery)
                self.assertEqual((delivery.outcome, delivery.code), ("busy", WR.REGISTRY_UNAVAILABLE))
        with mock.patch.object(PL, "with_registry_env", side_effect=boom):
            with mock.patch.object(WR.registry_api, "call", side_effect=no_registry):
                bare = CW._recheck(self.bare_env, self.target)
        with mock.patch.object(PL, "with_registry_env", side_effect=boom):
            muse_bare = MW._recheck(self.bare_env, self.target, no_registry)
        for name, delivery in (("claude", bare), ("muse", muse_bare)):
            with self.subTest(platform=name, env="unconfigured"):
                self.assertIsNotNone(delivery)
                self.assertEqual((delivery.outcome, delivery.code), ("failed", WR.NOT_CONFIGURED))
                self.assertIn(WR.registry_api.URL_ENV, delivery.note)

    def test_the_classification_uses_the_registry_environment_the_call_used(self) -> None:
        """A host that reads its registry settings from the shared loader is judged on
        them:  the loader's values are the configuration, and a call that raises on them is
        an outage, not a deployment fault."""
        loaded = {
            "HOME": self.tmp,
            WR.registry_api.URL_ENV: "https://registry.example/api",
            WR.registry_api.KEY_VAR: "registry-" + "0" * 16,
        }

        def no_registry(*_args, **_kwargs):
            raise OSError("the registry did not answer")

        with mock.patch.object(PL, "with_registry_env", return_value=loaded):
            with mock.patch.object(WR.registry_api, "call", side_effect=no_registry):
                claude = CW._recheck(self.bare_env, self.target)
                muse = MW._recheck(self.bare_env, self.target, no_registry)
        for name, delivery in (("claude", claude), ("muse", muse)):
            with self.subTest(platform=name):
                self.assertIsNotNone(delivery)
                self.assertEqual((delivery.outcome, delivery.code), ("busy", WR.REGISTRY_UNAVAILABLE))

    def test_a_loader_that_could_not_be_read_fails_closed(self) -> None:
        """The loader holds the registry's address and the mapping lost it:  the read failed,
        so the registry's identity is unverifiable here, the delivery fails closed and the
        note names the source that could not be read.  A registry that was configured and
        later became unreachable is the outage, and it is `busy`."""
        home = pathlib.Path(self.tmp) / "home"
        if home.is_symlink():
            raise RuntimeError("refusing a symlinked directory: %s" % home)
        home.mkdir(mode=0o700, exist_ok=True)
        path = home / os.path.join(".local", "bin", "operator-registry-env")
        for directory in (path.parent.parent, path.parent):
            if directory.is_symlink():
                raise RuntimeError("refusing a symlinked directory: %s" % directory)
            directory.mkdir(mode=0o700, exist_ok=True)
        path.write_text("export %s=https://registry.example/api\n" % WR.registry_api.URL_ENV)
        env = {"HOME": str(home)}

        def no_registry(*_args, **_kwargs):
            raise OSError("the registry did not answer")

        with mock.patch.object(WR, "REGISTRY_LOADER_HOST", True):
            with mock.patch.object(PL, "with_registry_env", side_effect=no_registry):
                with mock.patch.object(WR.registry_api, "call", side_effect=no_registry):
                    claude = CW._recheck(env, self.target)
                    muse = MW._recheck(env, self.target, no_registry)
        for name, delivery in (("claude", claude), ("muse", muse)):
            with self.subTest(platform=name):
                self.assertIsNotNone(delivery)
                self.assertEqual((delivery.outcome, delivery.code), ("failed", WR.NOT_CONFIGURED))
                self.assertIn(WR.REGISTRY_LOADER_SOURCE, delivery.note)
                self.assertRegex(delivery.note, r"^[A-Za-z0-9:_-]{0,80}$")

    def test_a_loader_that_holds_no_address_names_the_variable_that_is_missing(self) -> None:
        """The loader was read and holds no address:  the host is not configured, and the note
        names the variable that is missing, not the source that could not be read."""
        home = pathlib.Path(self.tmp) / "home"
        if home.is_symlink():
            raise RuntimeError("refusing a symlinked directory: %s" % home)
        home.mkdir(mode=0o700, exist_ok=True)
        path = home / os.path.join(".local", "bin", "operator-registry-env")
        for directory in (path.parent.parent, path.parent):
            if directory.is_symlink():
                raise RuntimeError("refusing a symlinked directory: %s" % directory)
            directory.mkdir(mode=0o700, exist_ok=True)
        path.write_text("# a loader with nothing of the registry in it\n")
        env = {"HOME": str(home)}

        def no_registry(*_args, **_kwargs):
            raise OSError("the registry did not answer")

        with mock.patch.object(WR, "REGISTRY_LOADER_HOST", True):
            with mock.patch.object(PL, "with_registry_env", side_effect=no_registry):
                with mock.patch.object(WR.registry_api, "call", side_effect=no_registry):
                    claude = CW._recheck(env, self.target)
                    muse = MW._recheck(env, self.target, no_registry)
        for name, delivery in (("claude", claude), ("muse", muse)):
            with self.subTest(platform=name):
                self.assertIsNotNone(delivery)
                self.assertEqual((delivery.outcome, delivery.code), ("failed", WR.NOT_CONFIGURED))
                self.assertIn(WR.registry_api.URL_ENV, delivery.note)
                self.assertNotIn(WR.REGISTRY_LOADER_SOURCE, delivery.note)

    def test_a_loader_that_cannot_be_read_names_the_source_that_could_not_be_read(self) -> None:
        """The loader is there and cannot be read:  the read lost the registry's identity, so
        the delivery fails closed with the source named.  A host with no loader at all is not
        configured, and the variable that is missing is named instead."""
        home = pathlib.Path(self.tmp) / "home"
        if home.is_symlink():
            raise RuntimeError("refusing a symlinked directory: %s" % home)
        home.mkdir(mode=0o700, exist_ok=True)
        path = home / os.path.join(".local", "bin", "operator-registry-env")
        for directory in (path.parent.parent, path.parent):
            if directory.is_symlink():
                raise RuntimeError("refusing a symlinked directory: %s" % directory)
            directory.mkdir(mode=0o700, exist_ok=True)
        # A directory in the loader's place:  the file is there and cannot be read.
        path.mkdir(mode=0o700, exist_ok=True)
        env = {"HOME": str(home)}

        def no_registry(*_args, **_kwargs):
            raise OSError("the registry did not answer")

        with mock.patch.object(WR, "REGISTRY_LOADER_HOST", True):
            with mock.patch.object(PL, "with_registry_env", side_effect=no_registry):
                with mock.patch.object(WR.registry_api, "call", side_effect=no_registry):
                    claude = CW._recheck(env, self.target)
                    muse = MW._recheck(env, self.target, no_registry)
        for name, delivery in (("claude", claude), ("muse", muse)):
            with self.subTest(platform=name):
                self.assertIsNotNone(delivery)
                self.assertEqual((delivery.outcome, delivery.code), ("failed", WR.NOT_CONFIGURED))
                self.assertIn(WR.REGISTRY_LOADER_SOURCE, delivery.note)
                self.assertRegex(delivery.note, r"^[A-Za-z0-9:_-]{0,80}$")

    def test_every_platform_names_an_odd_answer_the_same_way(self) -> None:
        """An answer that is not a mapping is malformed data:  `failed`, with the house code,
        in every platform."""
        answers = self._answers([])
        for name, delivery in answers.items():
            with self.subTest(platform=name):
                self.assertIsNotNone(delivery)
                self.assertEqual(
                    (delivery.outcome, delivery.code),
                    ("failed", WR.UNREADABLE_ANSWER),
                )


class RegistrySlots(unittest.TestCase):
    """The router never opens more registry reads at once than REGISTRY_SLOTS (AFC-1071).

    At a start every worker of every seat asks in the same instant.  The registry's front door
    closes a connection over its own limit without an answer, so the router read its own burst as
    a registry outage and held the wakes back for minutes."""

    WORKERS = 32  # eight seats with the default four workers each

    def burst(self, call) -> list:
        """What WORKERS threads get when they all read at once through the router's reader."""
        start = threading.Barrier(self.WORKERS)
        answers: list = []
        lock = threading.Lock()

        def ask() -> None:
            start.wait(timeout=10)
            answer = call()
            with lock:
                answers.append(answer)

        threads = [threading.Thread(target=ask) for _ in range(self.WORKERS)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(len(answers), self.WORKERS)
        return answers

    def test_a_burst_of_workers_never_opens_more_than_the_slots(self) -> None:
        lock = threading.Lock()
        now, most = 0, 0

        def slow(env, op, params=None, *, timeout=25):
            nonlocal now, most
            with lock:
                now += 1
                most = max(most, now)
            time.sleep(0.01)
            with lock:
                now -= 1
            return {"items": []}

        with mock.patch.object(WR.registry_api, "call", slow):
            answers = self.burst(lambda: WR.registry_read({}, "history", {}, timeout=15))
        self.assertEqual(answers, [{"items": []}] * self.WORKERS)
        self.assertEqual(most, WR.REGISTRY_SLOTS)

    def test_the_real_front_door_answers_every_read_of_a_start(self) -> None:
        """The listener's own HTTP server and the real client, over loopback."""

        class Registry:
            def handle(self, method, path, headers, body):
                time.sleep(0.02)
                return 200, {"items": []}

        root = tempfile.mkdtemp(prefix="afc1071", dir="/tmp")
        self.addCleanup(shutil.rmtree, root, True)
        api = LA.ListenerReadApi("127.0.0.1", 0, root, {}, registry=Registry())
        api.thread.start()
        self.addCleanup(api.server.server_close)
        self.addCleanup(api.server.shutdown)
        env = {
            WR.registry_api.URL_ENV: "http://127.0.0.1:%d" % api.address[1],
            WR.registry_api.KEY_VAR: "registry-" + "0" * 32,
        }
        answers = self.burst(lambda: WR.registry_read(env, "history", {}, timeout=15))
        self.assertEqual(answers, [{"items": []}] * self.WORKERS)
        self.assertLess(WR.REGISTRY_SLOTS, 8)  # the door's own limit, with room for other callers

    def test_the_platforms_that_deliver_in_this_process_share_the_same_slots(self) -> None:
        """Review of PR 3257, finding 1:  Codex, Grok and Muse Code look at the registry again before
        they deliver to a server chat, in the router's own process.  All of them and the router ask
        at once here, through the listener's real front door, and the open connections are counted."""

        class Registry:
            def handle(self, method, path, headers, body):
                time.sleep(0.02)
                return 200, {"found": False}

        root = tempfile.mkdtemp(prefix="afc1071", dir="/tmp")
        self.addCleanup(shutil.rmtree, root, True)
        api = LA.ListenerReadApi("127.0.0.1", 0, root, {}, registry=Registry())
        api.thread.start()
        self.addCleanup(api.server.server_close)
        self.addCleanup(api.server.shutdown)
        env = {
            "HOME": root,
            WR.registry_api.URL_ENV: "http://127.0.0.1:%d" % api.address[1],
            WR.registry_api.KEY_VAR: "registry-" + "0" * 32,
        }
        target = WR.Target(session_id=SID, letter=LETTER, host="server", generation=1)
        reads = {
            "router": lambda: WR.registry_read(env, "resolve", {"letter": LETTER}, timeout=15),
            "codex": lambda: CXW.resolve_registry_target(env, LETTER, target.generation),
            "grok": lambda: GW._recheck(env, target),
            "muse": lambda: MW._recheck(env, target, MW._resolve),
        }
        turns = list(reads) * (self.WORKERS // len(reads))
        lock = threading.Lock()
        now, most = 0, 0
        real = WR.registry_api._open

        def counted(request, timeout):
            nonlocal now, most
            with lock:
                now += 1
                most = max(most, now)
            try:
                return real(request, timeout)
            finally:
                with lock:
                    now -= 1

        def ask():
            with lock:
                name = turns.pop()
            return name, reads[name]()

        with mock.patch.object(WR.registry_api, "_open", counted):
            answers = self.burst(ask)
        self.assertEqual(most, WR.REGISTRY_SLOTS)
        for name, answer in answers:
            with self.subTest(reader=name):
                if name in ("router", "codex"):
                    self.assertEqual(answer, {"found": False})
                else:  # a letter nobody holds:  the registry was read, and it is no outage
                    self.assertEqual((answer.outcome, answer.code), ("refused", WR.RELEASED))

    def test_a_read_with_no_budget_left_after_its_wait_is_never_sent(self) -> None:
        """Review of PR 3257, finding 3:  a slot that comes once the time is spent is given back."""

        class Late:
            released = 0

            def acquire(self, blocking=True, timeout=None):
                if not blocking:
                    return False
                time.sleep(timeout + 0.01)
                return True

            def release(self):
                self.released += 1

        gate = Late()
        with (
            mock.patch.object(WR, "_REGISTRY_GATE", gate),
            mock.patch.object(WR.registry_api, "call") as call,
        ):
            answer = WR.registry_read({}, "history", {}, timeout=0.05)
        call.assert_not_called()
        self.assertEqual(WR.registry_trouble(answer), WR.REGISTRY_UNAVAILABLE)
        self.assertEqual(gate.released, 1)

    def test_a_read_that_gets_no_slot_in_time_is_an_outage_and_is_never_sent(self) -> None:
        gate = threading.BoundedSemaphore(1)
        gate.acquire()
        with (
            mock.patch.object(WR, "_REGISTRY_GATE", gate),
            mock.patch.object(WR.registry_api, "call") as call,
        ):
            answer = WR.registry_read({}, "history", {}, timeout=0.05)
        call.assert_not_called()
        self.assertEqual(WR.registry_trouble(answer), WR.REGISTRY_UNAVAILABLE)

    def test_a_read_gives_its_slot_back_when_the_call_raises(self) -> None:
        with mock.patch.object(WR.registry_api, "call", side_effect=OSError("down")):
            for _ in range(WR.REGISTRY_SLOTS + 1):
                with self.assertRaises(OSError):
                    WR.registry_read({}, "history", {}, timeout=1)

    def test_the_wait_for_a_slot_comes_out_of_the_reads_own_timeout(self) -> None:
        gate = threading.BoundedSemaphore(1)
        gate.acquire()
        threading.Timer(0.2, gate.release).start()
        with (
            mock.patch.object(WR, "_REGISTRY_GATE", gate),
            mock.patch.object(WR.registry_api, "call", return_value={}) as call,
        ):
            WR.registry_read({}, "history", {}, timeout=6)
            WR.registry_read({}, "history", {}, timeout=6)
        waited, free = (c.kwargs["timeout"] for c in call.call_args_list)
        self.assertLess(waited, 5.9)
        self.assertEqual(free, 6)

    def test_the_router_reads_the_registry_only_through_the_slots(self) -> None:
        source = pathlib.Path(WR.__file__).read_text(encoding="utf-8")
        self.assertEqual(source.count("registry_api.call("), 1)
        for module in (CXW, GW, MW):  # the platforms that read it in the router's process
            with self.subTest(module=module.__name__):
                text = pathlib.Path(module.__file__).read_text(encoding="utf-8")
                self.assertNotIn("registry_api.call(", text)


if __name__ == "__main__":
    unittest.main()
