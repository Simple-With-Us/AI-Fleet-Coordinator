"""Native Codex thread queue transport for a host that runs the Codex app-server daemon.

The server has no Codex Desktop app.  Its live chats live in the long-lived app-server
daemon, and the daemon is the only process on this host that knows which thread is loaded
right now:  a one-shot app-server of our own reports every thread as `notLoaded`, the live
one included, so its own status proves nothing.  The queue is a shared store, so the queue
calls still go through a one-shot app-server, exactly as they do on the Mac.

Only the live daemon can steer a running turn.  The one-shot server still handles
the durable queue for idle threads and clients without active input support.

A thread the daemon calls `notLoaded` (a chat the owner closed) counts as deliverable while a
wake is checked, and is loaded into the daemon with `thread/resume` only at the last check, after
the router's permit and just before the queue add (AFC-1115), so a wake that names a closed chat
reaches it and a wake that never goes loads nothing.  The daemon runs a loaded idle thread's
queue by itself.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from typing import Any

from . import codex_chat_transport as CT
from . import platform_letter_codex as PLC

#: How long one daemon answer stands for the next caller.  A fresh probe skips the cache.
STATUS_TTL = 5.0
#: How many thread answers the cache holds at once, so a long-lived router does not grow
#: one permanent entry per thread it has ever been asked about.
STATUS_MAX_ENTRIES = 512
#: The whole daemon conversation, connect and answer together.
DEADLINE = 5.0
#: Loading a closed thread reads its rollout from disk, so it gets longer than a status read.
RESUME_DEADLINE = 30.0
#: JSON-RPC answers to `thread/resume` the daemon repeats on every try (invalid request, no such
#: method, invalid params):  the wake is held with the reason instead of retried.
PERMANENT_RESUME_REFUSALS = frozenset({-32600, -32601, -32602})
#: The status the daemon reports for a thread no live owner holds.
NOT_LOADED = "notLoaded"


def daemon_status(
    env: Mapping[str, str],
    thread_id: str,
    *,
    deadline: float = DEADLINE,
    opener: Callable[..., Any] | None = None,
) -> str:
    """The daemon's own status for one thread (`idle`, `notLoaded`, ...), or "" for no answer.

    A host with no daemon, a daemon that cannot be reached, and an answer that names no
    status all leave "" here:  the proof is absent, never a guess.
    """
    if not isinstance(thread_id, str) or not thread_id:
        return ""
    if not PLC.daemon_socket(env):
        # No daemon on this host, so there is no live owner to know about:  ask nothing.
        return ""
    open_rpc = opener or PLC.open_rpc
    try:
        with open_rpc(env, time.monotonic() + deadline, daemon=True) as rpc:
            result = rpc.call("thread/read", {"threadId": thread_id, "includeTurns": False})
    except Exception:  # noqa: BLE001 - an unreadable daemon is no proof either way
        return ""
    thread = result.get("thread") if isinstance(result, Mapping) else None
    if not isinstance(thread, Mapping) or thread.get("id") != thread_id:
        return ""
    status = thread.get("status")
    kind = status.get("type") if isinstance(status, Mapping) else None
    return kind if isinstance(kind, str) else ""


class DaemonStatus:
    """The daemon's answer about which thread is loaded right now, kept for a few seconds.

    One answer serves every caller for `ttl` seconds, so a delivery attempt does not spend
    a daemon conversation per check.  A failed probe is cached as no answer for the same
    time, so a broken daemon is asked once and not once per caller, and it never
    authorizes a delivery.  Expired answers are dropped when the next one is stored, and
    the cache holds at most `max_entries` threads.
    """

    def __init__(
        self,
        env: Mapping[str, str],
        *,
        ttl: float = STATUS_TTL,
        opener: Callable[..., Any] | None = None,
        max_entries: int = STATUS_MAX_ENTRIES,
    ):
        self.env = env
        self.ttl = ttl
        self.opener = opener
        self._max_entries = max(1, max_entries)
        self._cache: dict[str, tuple[float, str]] = {}

    def status(self, thread_id: str, *, fresh: bool = False) -> str:
        """The daemon's status for one thread, or "" when it cannot say."""
        now = time.monotonic()
        if not fresh:
            cached = self._cache.get(thread_id)
            if cached is not None and now < cached[0]:
                return cached[1]
        answer = daemon_status(self.env, thread_id, opener=self.opener)
        now = time.monotonic()
        # An expired answer proves nothing, so it goes first.  What is left is bounded, so a
        # long-lived router holds the newest answers and not one entry per thread ever asked.
        for key in [key for key, kept in self._cache.items() if now >= kept[0]]:
            del self._cache[key]
        self._cache.pop(thread_id, None)
        while len(self._cache) >= self._max_entries:
            self._cache.pop(next(iter(self._cache)))
        self._cache[thread_id] = (now + self.ttl, answer)
        return answer

    def loaded(self, thread_id: str, *, fresh: bool = False) -> bool:
        """Whether the daemon says this thread has a live owner right now."""
        answer = self.status(thread_id, fresh=fresh)
        return bool(answer) and answer != NOT_LOADED


class CodexServerChatTransport(CT.CodexChatTransport):
    """The queue transport for a host whose live chats live in the app-server daemon.

    The daemon owns active turns.  Queue calls use the same store as the Mac transport.
    """

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        home: str | None = None,
        rpc_factory: Callable[[], Any] | None = None,
        status: DaemonStatus | None = None,
    ):
        self.env = dict(env if env is not None else os.environ)
        super().__init__(
            home=home or self.env.get("HOME") or None,
            binary=PLC.codex_binary(self.env),
            rpc_factory=rpc_factory,
        )
        if rpc_factory is None:
            # The one-shot app-server of our own, with the profile this seat reads.
            child_env = {**self.env}
            home_path = self.home

            def factory() -> Any:
                return CT.RPC(
                    self.binary, env={**child_env, "CODEX_HOME": str(home_path / ".codex")}
                )

            self.rpc_factory = factory
        self.status = status or DaemonStatus(self.env)

    def _active_delivery(self, thread, submission, permit):
        """Use a fresh daemon proof after permission and bind the write to its current turn."""
        if permit is None or not permit():
            return "deferred"
        sid = thread["id"]
        attempted = False
        try:
            opener = self.status.opener or PLC.open_rpc
            with opener(self.env, time.monotonic() + DEADLINE, daemon=True) as rpc:
                live = rpc.call("thread/read", {"threadId": sid, "includeTurns": False}).get(
                    "thread"
                )
                if not isinstance(live, dict) or any(
                    live.get(key) != thread[key] for key in ("id", "cwd", "path")
                ):
                    return "deferred"
                if live.get("archived") or live.get("readOnly"):
                    return "deferred"
                status = live.get("status")
                if not isinstance(status, dict):
                    return "deferred"
                if status.get("type") in ("idle", NOT_LOADED):
                    # No turn to steer:  the queue path, which loads a closed thread (AFC-1115).
                    return None
                if status.get("type") != "active":
                    return "deferred"
                if status.get("activeFlags") != [] or live.get("canAcceptDirectInput") is not True:
                    # Approval or input waits and older clients retain their ordinary queue.
                    return None
                turns = rpc.call(
                    "thread/turns/list",
                    {
                        "threadId": sid,
                        "limit": 1,
                        "sortDirection": "desc",
                        "itemsView": "notLoaded",
                    },
                ).get("data")
                if not isinstance(turns, list) or len(turns) != 1 or not isinstance(turns[0], dict):
                    return "deferred"
                turn_id = turns[0].get("id")
                if (
                    turns[0].get("status") != "inProgress"
                    or not isinstance(turn_id, str)
                    or not turn_id
                ):
                    return "deferred"
                attempted = True
                reply = rpc.call("turn/steer", {**submission, "expectedTurnId": turn_id})
                return "steered" if reply.get("turnId") == turn_id else "unknown"
        except PLC.RpcRejected as error:
            # Only a correlated rejection of the optional API permits the queue fallback.
            if error.method in ("thread/turns/list", "turn/steer") and error.code in (
                -32601,
                -32602,
            ):
                return None
            return "unknown" if attempted else "deferred"
        except (PLC.RpcError, OSError, ValueError):
            return "unknown" if attempted else "deferred"

    def _is_loaded(self, thread: Any, *, fresh: bool = False) -> bool:
        """Whether a wake can be queued for this thread.

        Loaded in the daemon, yes.  `notLoaded` in the daemon's own word, yes while a wake is
        only being checked;  at the last check (`fresh`, after the permit, just before the add)
        the thread is loaded first (`_resume`), and the answer is whether that worked.  No
        answer at all ("") proves nothing, so it is no and it never starts a resume."""
        thread_id = thread.get("id") if isinstance(thread, Mapping) else None
        if not isinstance(thread_id, str) or not thread_id:
            return False
        if self.status.loaded(thread_id, fresh=fresh):
            return True
        if self.status.status(thread_id) != NOT_LOADED:
            return False
        return self._resume(thread) if fresh else True

    def _resume(self, thread: Mapping[str, Any]) -> bool:
        """Load a thread no one holds into the daemon, so a wake that names it can reach it.

        A chat the owner closed is `notLoaded` in the daemon, and a queued wake for it waited
        until he opened it again, so naming an idle chat's letter did not wake it (AFC-1115;
        owner, December 24, 2026:  "Naming an idle chat that was marked closed should wake that
        chat").  `thread/resume` loads it from its own rollout with its own saved settings, as
        the owner's client does when he opens it, and starts no turn;  a loaded thread stays
        loaded after this conversation closes, and the daemon runs the wake it is then queued
        by itself.  The daemon's live record must still be the same thread (id, cwd, rollout)
        and writable, or nothing is loaded.  The resume's own answer, naming the thread, is the
        proof;  a thread someone else loaded meanwhile is checked again after this conversation
        has closed, never on a second one beside it."""
        sid = thread["id"]
        try:
            opener = self.status.opener or PLC.open_rpc
            with opener(self.env, time.monotonic() + RESUME_DEADLINE, daemon=True) as rpc:
                live = rpc.call("thread/read", {"threadId": sid, "includeTurns": False}).get(
                    "thread"
                )
                if not isinstance(live, Mapping) or any(
                    live.get(key) != thread.get(key) for key in ("id", "cwd", "path")
                ):
                    return False
                if live.get("archived") or live.get("readOnly"):
                    return False
                status = live.get("status")
                if isinstance(status, Mapping) and status.get("type") == NOT_LOADED:
                    resumed = rpc.call("thread/resume", {"threadId": sid, "excludeTurns": True})
                    again = resumed.get("thread") if isinstance(resumed, Mapping) else None
                    return isinstance(again, Mapping) and again.get("id") == sid
        except PLC.RpcRejected as error:
            if error.method == "thread/resume" and error.code in PERMANENT_RESUME_REFUSALS:
                # The daemon will refuse it the same way every time:  held with the reason, so
                # the wake stops retrying and the refusal is visible.
                raise CT.InvalidThread(f"Thread resume was refused ({error.code})") from None
            return False
        except (PLC.RpcError, OSError, ValueError):
            return False
        # Someone else loaded it meanwhile:  asked again, now that this conversation is closed.
        return self.status.loaded(sid, fresh=True)
